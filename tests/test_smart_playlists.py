"""Saved playlist membership, pagination and queue snapshots in a temporary index."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from resonance.library import Library


class PlaylistTests(unittest.TestCase):
    tracks = [
        ("Amber 桥", "A / B", 2001, 12.5, True),
        ("Amber", "B", 2010, 7.5, False),
        ("桥", "C", 2016, 8, True),
        ("Dusk", "A", 2024, 50, False),
        ("Ebb", "E", 1991, 3, False),
    ]

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = Library(self.home / "db")
        folder = self.home / "files"
        self.first = folder / "a"
        self.first.mkdir(parents=True)
        (folder / "b").mkdir()
        for n in range(1, len(self.tracks) + 1):
            (folder / ("a" if n <= 2 else "b") / f"{n}.flac").touch()

        def metadata(path, *_):
            title, artist, year, duration, lossless = self.tracks[int(path.stem) - 1]
            labels = dict(title=title, artist=artist, year=year, album="Set", albumArtist="",
                          genre="", trackNumber=0, discNumber=1)
            media = dict(duration=duration, format="FLAC" if lossless else "MP3", lossless=lossless,
                         channels=2, sampleRate=44100, bitDepth=16, bitrate=128, gainDb=0)
            return labels, media

        with patch("resonance.library._probe", side_effect=metadata):
            self.assertEqual(self.db.scan([folder])["added"], len(self.tracks))
        self.db.favorite(2, True)
        self.db.favorite(3, True)
        self.db.edit(4, {"rating": 5})
        for track in (3, 4, 4):
            self.db.record(track, 1, True)

    def assert_members(self, pid, expected, **filters):
        opts = dict(playlist=pid, **filters)
        if not filters:
            counts = {item["id"]: item["count"] for item in self.db.playlists()}
            self.assertEqual(counts[pid], len(expected))
        self.assertEqual(self.db.query_ids(opts), expected)
        seconds = sum(self.tracks[i - 1][3] for i in expected)
        for offset in range(0, len(expected) + 2, 2):
            page = self.db.query(dict(opts, limit=2, offset=offset))
            self.assertEqual(page["total"], len(expected))
            self.assertAlmostEqual(page["duration"], seconds)
            self.assertEqual([t["id"] for t in page["items"]], expected[offset:offset + 2])

    def test_legacy_all_edit_any_and_dynamic_changes(self):
        filters = {"favorite": True, "lossless": True}
        saved = self.db.create_playlist("Legacy", filters)
        pid = saved["id"]
        self.assertEqual(saved["rules"], filters)
        self.assert_members(pid, [3])
        self.db.edit_playlist(pid, "All", dict(filters, match="all"))
        self.assert_members(pid, [3])
        rules = dict(filters, match="any")
        self.assertEqual(self.db.edit_playlist(pid, "Any", rules)["count"], 3)
        self.assertEqual(self.db.edit_playlist(pid, "Renamed")["rules"], rules)
        self.db = Library(self.home / "db")
        self.assert_members(pid, [1, 2, 3])
        self.assert_members(pid, [1], favorite=False)
        self.assert_members(pid, [2], lossless=False)
        self.db.favorite(5, True)
        self.assert_members(pid, [1, 2, 3, 5])

    def test_any_groups_the_search_box_and_each_range(self):
        for rules, expected in (
            (dict(search="Amber 桥", minRating=5), [1, 4]),
            (dict(minYear=2010, maxYear=2016, minPlays=2, maxPlays=2), [2, 3, 4]),
            (dict(artist="A", favorite=True), [1, 2, 3, 4]),
            (dict(lossless=False, maxPlays=0), [1, 2, 4, 5]),
            ({}, [1, 2, 3, 4, 5]),
        ):
            with self.subTest(rules=rules):
                saved = self.db.create_playlist("Any", dict(rules, match="any"))
                self.assert_members(saved["id"], expected)
        self.db._fts = False
        self.assert_members(1, [1, 4])

    def test_caps_precede_resorting_search_and_playback_filter(self):
        rules = dict(match="any", favorite=True, lossless=True, maxTracks=2, sort="duration", desc=True)
        pid = self.db.create_playlist("Top", rules)["id"]
        self.assert_members(pid, [1, 3])
        self.assert_members(pid, [3, 1], sort="year", desc=True)
        self.assert_members(pid, [1], search="Amber")
        self.assert_members(pid, [], lossless=False)
        self.assert_members(pid, [3], favorite=True)
        with self.db._db() as db:
            db.execute("UPDATE tracks SET missing=1 WHERE id=1")
        self.assert_members(pid, [3], missing=False)
        self.db.exclude_folder(self.first, True)
        self.assert_members(pid, [3])
        self.db.exclude_folder(self.first, False)
        self.assert_members(pid, [1, 3])

    def test_duration_keeps_a_whole_song_prefix_in_saved_order(self):
        pid = self.db.create_playlist("Budget", {})["id"]
        for rules, expected in (
            (dict(maxDuration=2), []),
            (dict(maxDuration=19), [1]),
            (dict(maxDuration=20), [1, 2]),
            (dict(maxDuration=28), [1, 2, 3]),
            (dict(maxDuration=28, maxTracks=2), [1, 2]),
            (dict(maxDuration=19, maxTracks=4, sort="duration"), [5, 2, 3]),
            (dict(maxDuration=57, sort="duration", desc=True), [4]),
            (dict(match="any", lossless=True, favorite=True, maxTracks=3, maxDuration=20), [1, 2]),
        ):
            with self.subTest(rules=rules):
                edited = self.db.edit_playlist(pid, "Budget", rules)
                self.assertEqual(edited["count"], len(expected))
                self.assert_members(pid, expected)
        self.assert_members(pid, [], artist="C")
        self.assert_members(pid, [2, 1], sort="year", desc=True)

    def test_invalid_limits_and_match_do_not_mutate_saved_rules(self):
        saved = self.db.create_playlist("Keep", {"maxTracks": 1})
        invalid = [{"match": "some"}, {"match": True}, {"playlist": 1}]
        invalid += [{key: value} for key in ("maxTracks", "maxDuration")
                    for value in (0, -1, 1.25, "10", None, True, 2**63)]
        for rules in invalid:
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                self.db.edit_playlist(saved["id"], "Invalid", rules)
        self.assertEqual(self.db.playlists(), [saved])

    def test_queue_creation_preserves_first_occurrence_and_rolls_back_on_error(self):
        original = [4, 1, 4, 99, 3, 1]
        saved = self.db.create_playlist("Queue", track_ids=original)
        self.assertIsNone(saved["rules"])
        self.assertEqual(saved["count"], 3)
        self.assertEqual(original, [4, 1, 4, 99, 3, 1])
        self.assert_members(saved["id"], [4, 1, 3])
        with self.assertRaises(ValueError):
            self.db.create_playlist("Broken", track_ids=[1, 2, "bad id"])
        with self.assertRaises(ValueError):
            self.db.create_playlist("Smart", {"favorite": True}, track_ids=[1])
        self.assertEqual(self.db.playlists(), [saved])
        self.assertEqual(self.db.add_to_playlist(saved["id"], [3, 2, 2]), 1)
        self.assert_members(saved["id"], [4, 1, 3, 2])
