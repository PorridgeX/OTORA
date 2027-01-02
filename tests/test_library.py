"""Small, isolated audio fixtures. Uses only silence generated in a temp directory."""

import concurrent.futures
import io
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import av
from mutagen.id3 import APIC, TALB, TCON, TDRC, TIT2, TPE1, TRCK, TXXX
from mutagen.wave import WAVE
from PIL import Image

from resonance.api import DesktopAPI
from resonance.library import Library


def _wav(path, seconds=1, bits=16):
    with wave.open(str(path), "wb") as song:
        song.setparams((2, bits // 8, 44100, 0, "NONE", "not compressed"))
        song.writeframes(bytes(44100 * seconds * 2 * (bits // 8)))


def _tags(path):
    tag = WAVE(path)
    tag.add_tags()
    for frame, value in (
        (TPE1, "Alice"),
        (TIT2, "Brisé 心语"),
        (TALB, "北辰"),
        (TRCK, "2/11"),
        (TCON, "Folk"),
        (TDRC, "2017-01-05"),
    ):
        tag.tags.add(frame(encoding=3, text=[value]))
    tag.tags.add(TXXX(encoding=3, desc="replaygain_track_gain", text=["-3.18 dB"]))
    data = io.BytesIO()
    Image.new("RGB", (900, 600), "red").save(data, "PNG")
    tag.tags.add(APIC(encoding=3, mime="image/png", type=3, data=data.getvalue()))
    tag.save()


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.music = self.root / "音乐"
        self.music.mkdir()
        self.index = self.root / "db"
        self.db = Library(str(self.index))
        self.one = self.music / "a.wav"
        self.two = self.music / "b - 追逐星光.wav"
        _wav(self.one, bits=24)
        _tags(self.one)
        _wav(self.two, seconds=2)

    def test_queue_window_preserves_slots(self):
        self.db.scan([self.music])
        ids = [2, 1, 2, 999, 1]
        self.assertEqual(self.db.get_many(ids), [self.db.get(i) for i in ids])
        self.assertEqual(self.db.get_many([]), [])

    def test_exclusion_hides_whole_subtree_and_restores_without_rescanning(self):
        nested = self.music / "mix [%]_01"
        sibling = self.music / "mix [%]_010"
        (nested / "Disc 1").mkdir(parents=True)
        sibling.mkdir()
        _wav(nested / "a.wav")
        _wav(nested / "Disc 1" / "b.wav")
        _wav(sibling / "c.wav")
        self.db.scan([self.music])
        hidden = self.db.query_ids({"folder": nested})
        self.assertEqual(len(hidden), 2)
        kept = self.db.query_ids({"folder": sibling})
        self.assertEqual(len(kept), 1)
        self.assertEqual(self.db.exclude_folder(nested, True), [str(nested)])
        self.assertEqual(self.db.query_ids(), [1, 2, *kept])
        self.assertEqual(self.db.query_ids({"folder": nested}), [])
        self.assertEqual(self.db.query_ids({"folder": nested, "recursive": False}), [])
        self.db.exclude_folder(self.music, True)
        self.assertEqual(self.db.query_ids(), [])
        self.assertEqual(self.db.stats()["tracks"], 0)
        self.assertEqual(self.db.groups("folder"), [])
        _wav(nested / "new.wav")
        _wav(self.music / "new.wav")
        self.assertEqual(self.db.scan(self.db.folders())["added"], 2)
        self.assertEqual(self.db.query_ids(), [])
        with patch("resonance.library._probe", side_effect=AssertionError("unexpected rescan")):
            db = Library(self.index)
            self.assertEqual(db.excluded_folders(), [str(self.music), str(nested)])
            self.assertEqual(len(db.present_ids()), 7)
            self.assertEqual(db.exclude_folder(self.music, False), [str(nested)])
            self.assertEqual(len(db.query_ids()), 4)
            self.assertFalse(db.query_ids({"folder": nested}))
            db.exclude_folder(self.music, True)
            self.assertEqual(db.exclude_folder(nested, False), [str(self.music)])
            self.assertFalse(db.query_ids())
            self.assertEqual(db.exclude_folder(self.music, False), [])
            self.assertEqual(len(db.query_ids({"folder": nested})), 3)
            self.assertEqual(len(db.query_ids()), 7)

    def test_exclusions_apply_to_library_artists_favorites_playlists_and_stats(self):
        other = self.root / "音乐2"
        other.mkdir()
        _wav(other / "c.wav")
        self.db.scan([self.music, other])
        self.db.edit(1, {"title": "Hidden", "artist": "Alice / Bob", "album": "C", "rating": 5})
        self.db.edit(3, {"title": "Visible", "artist": "Bob", "album": "C"})
        self.db.record(1, 12, True)
        self.db.favorite(1, True)
        self.db.favorite_artist("Alice", True)
        pid = self.db.create_playlist("List")["id"]
        self.db.add_to_playlist(pid, [2, 3, 1])
        smart = self.db.create_playlist("Smart", {"favorite": True})["id"]
        self.db.exclude_folder(self.music, True)
        self.assertEqual(self.db.query({"alpha": True})["initials"], {"V": 0})
        self.assertEqual(self.db.query_ids({"missing": False}), [3])
        self.assertEqual(self.db.query_ids({"playlist": pid}), [3])
        self.assertEqual(self.db.query_ids({"playlist": smart}), [])
        self.assertEqual([p["count"] for p in self.db.playlists()], [1, 0])
        for opts in [{"search": "hidden"}, {"recent": True}, {"favorite": True},
                     {"artists": "liked"}, {"artists": "fromFavorites"}, {"artist": "Alice"}]:
            with self.subTest(opts=opts):
                self.assertEqual(self.db.query(opts)["total"], 0)
                self.assertEqual(self.db.query_ids(opts), [])
        self.assertEqual([g["name"] for g in self.db.groups("artist")], ["Bob"])
        self.assertEqual(self.db.groups("album"), [])
        self.assertEqual(self.db.query_ids({"albumGroups": True}), [])
        self.assertEqual(self.db.query_ids({"album": "C"}), [3])
        self.assertEqual([g["name"] for g in self.db.groups("folder")], [str(other)])
        self.assertEqual(self.db.groups("artist", artists="fromFavorites"), [])
        stats = self.db.stats()
        self.assertEqual([stats[k] for k in ("tracks", "artists", "albums", "favorites")], [1, 1, 1, 0])
        self.assertEqual(stats["topArtists"], [])
        self.assertEqual(stats["listened"], 12)
        self.assertEqual(self.db.get_many([2, 3, 1])[2]["rating"], 5)
        self.db.exclude_folder(self.music, False)
        self.assertEqual([g["name"] for g in self.db.groups("album")], ["C"])
        self.assertEqual(self.db.query_ids({"albumGroups": True}), [1, 3])
        self.assertEqual(self.db.query_ids({"playlist": pid}), [2, 3, 1])
        self.assertEqual(self.db.query_ids({"playlist": smart}), [1])
        self.assertEqual(self.db.query_ids({"recent": True, "minRating": 5}), [1])
        self.assertEqual(self.db.query_ids({"artists": "liked"}), [1])

    def test_exclusion_bridge_invalidates_discovery_without_changing_playback(self):
        self.db.scan([self.music])
        with patch("resonance.api.Player") as player:
            player.return_value.status.return_value = {}
            player.return_value.settings = {}
            api = DesktopAPI(self.index, media=False)
        self.assertEqual(api.invoke("init")["data"]["summary"]["excludedFolders"], [])
        self.assertEqual(api.invoke("discover", {"limit": 5})["data"]["total"], 2)
        params = dict(path=str(self.music), exclude=True)
        self.assertEqual(api.invoke("excludeFolder", params), {"data": [str(self.music)]})
        self.assertEqual(api.invoke("discover", {"limit": 5})["data"]["total"], 0)
        self.assertEqual(api.invoke("summary")["data"]["excludedFolders"], [str(self.music)])
        self.assertEqual(api.invoke("excludeFolder", dict(params, exclude=False)), {"data": []})
        self.assertEqual(api.invoke("discover", {"limit": 5})["data"]["total"], 2)
        player.return_value.reconcile.assert_not_called()
        for invalid in [dict(path=str(self.music)), dict(params, exclude=1), dict(params, path="../"),
                        dict(params, path=str(self.root)), dict(params, path=str(self.one))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                api._call("excludeFolder", invalid)
        self.assertEqual(self.db.excluded_folders(), [])

    def test_exclusions_and_management_of_imported_folders_and_files(self):
        self.db.scan([self.one])
        self.db.exclude_folder(self.music, True)
        self.assertEqual(self.db.indexed_folder_ids(self.music), [1])
        self.assertEqual(self.db.query_ids(), [])
        self.db.scan([self.music])
        self.assertEqual(self.db.folders(), [str(self.music)])
        self.assertEqual(self.db.query_ids(), [])
        self.assertEqual(self.db.remove_folder(self.music), 2)
        self.assertEqual(self.db.excluded_folders(), [])
        self.assertEqual(self.db.present_ids(), [])
        self.assertTrue(self.one.is_file() and self.two.is_file())
        self.db.scan([self.music])
        self.assertEqual(self.db.query()["total"], 2)

    def test_accent_uses_album_credit_or_first_performer(self):
        self.db.scan([self.music])
        one = self.db.edit(1, {"artist": "Alice", "album": "Night  Sky"})
        two = self.db.edit(2, {"artist": "ALICE / Bob", "album": "Ｎight sky"})
        self.assertEqual(one["albumKey"], two["albumKey"])
        two = self.db.edit(2, {"artist": "Bob", "album": "Night  Sky"})
        self.assertNotEqual(one["albumKey"], two["albumKey"])
        self.assertEqual(len(self.db.groups("album")), 1)
        one = self.db.edit(1, {"albumArtist": "合辑 A"})
        two = self.db.edit(2, {"albumArtist": "合辑 a", "discNumber": 2})
        self.assertEqual(one["albumKey"], two["albumKey"])
        self.assertEqual({t["albumKey"] for t in self.db.get_many([1, 2])}, {one["albumKey"]})
        self.assertEqual(self.db.query({"artist": "Bob"})["items"][0]["albumKey"], one["albumKey"])

    def test_unknown_albums_have_independent_accents(self):
        self.db.scan([self.music])
        fields = {"artist": "Alice", "album": "未知专辑"}
        one, two = [self.db.edit(i, fields) for i in (1, 2)]
        self.assertNotEqual(one["albumKey"], two["albumKey"])
        self.db.set_album_accent(1, one["albumKey"], "#123456")
        self.db.set_album_accent(2, two["albumKey"], "#89abcd")
        self.db.set_album_accent(1, one["albumKey"], None)
        self.assertEqual(self.db.album_accents(), {two["albumKey"]: "#89abcd"})

    def test_accent_bridge_reopens_old_library_and_restores_auto(self):
        self.db.scan([self.music])
        key = self.db.edit(2, {"artist": "Alice / Bob", "album": "北辰"})["albumKey"]
        with self.db._db() as db:
            db.execute("DROP TABLE album_accents")
        with patch("resonance.library._probe", side_effect=AssertionError("unexpected rescan")), \
                patch("resonance.api.Player") as player:
            player.return_value.status.return_value = {}
            player.return_value.settings = {}
            api = DesktopAPI(self.index, media=False)
            self.assertEqual(api.invoke("init")["data"]["albumAccents"], {})
            params = dict(id=1, albumKey=key, color="#AAbbcC")
            self.assertEqual(api.invoke("albumAccent", params), {"data": "#aabbcc"})
            self.assertNotIn("albumAccents", api.invoke("status")["data"])
            api = DesktopAPI(self.index, media=False)
            self.assertEqual(api.invoke("init")["data"]["albumAccents"], {key: "#aabbcc"})
            params.update(id=2, color="#012345")
            self.assertEqual(api.invoke("albumAccent", params), {"data": "#012345"})
            self.assertEqual(api._lib.album_accents(), {key: "#012345"})
            params["color"] = None
            self.assertEqual(api.invoke("albumAccent", params), {"data": None})
            self.assertEqual(DesktopAPI(self.index, media=False).invoke("init")["data"]["albumAccents"], {})

    def test_stale_or_invalid_accent_requests_keep_existing_choice(self):
        self.db.scan([self.music])
        key = self.db.get(1)["albumKey"]
        self.db.set_album_accent(1, key, "#123456")
        with patch("resonance.api.Player"):
            api = DesktopAPI(self.index, media=False)
        requests = [
            dict(id=1, albumKey=key), dict(id=1, color=None), dict(id=1, albumKey="other", color="#ffffff"),
            *(dict(id=i, albumKey=key, color=None) for i in (True, "1", 1.0, 999, 2**63)),
            *(dict(id=1, albumKey=key, color=c) for c in ("", "red", "#123", "#abcdef00", "#12345x", 3, {})),
        ]
        for params in requests:
            with self.subTest(params=params), self.assertRaises(ValueError):
                api._call("albumAccent", params)
        self.db.edit(1, {"album": "Changed"})
        with self.assertRaises(ValueError):
            api._call("albumAccent", dict(id=1, albumKey=key, color=None))
        self.assertEqual(self.db.album_accents(), {key: "#123456"})

    def test_transient_read_error_does_not_remove_a_known_track(self):
        self.db.scan([self.music])
        _wav(self.two, seconds=3)
        with patch("resonance.library._probe", side_effect=PermissionError("in use")):
            report = self.db.scan([self.music])
            self.assertEqual((report["failed"], report["missing"]), (1, 0))
            self.assertEqual(set(self.db.present_ids()), {1, 2})
            self.assertEqual(self.db.scan([self.two], files_only=True)["ids"], [])
        self.assertEqual(self.db.scan([self.music])["updated"], 1)
        self.assertEqual(self.db.get(2)["duration"], 3)
        self.two.unlink()
        self.assertEqual(self.db.scan([self.music])["missing"], 1)

    def test_release_groups_use_album_credit_and_skip_unknown_releases(self):
        self.db.scan([self.music])
        for i, credit in enumerate(("One", "Two"), 1):
            self.db.edit(i, {"album": "Same", "albumArtist": credit})
        self.assertEqual(self.db.groups("album"), [])
        self.assertEqual(self.db.query_ids({"albumGroups": True}), [])
        self.assertEqual(self.db.stats()["albums"], 2)
        one = self.db.get(1)
        two = self.db.edit(2, {"album": "ＳＡＭＥ", "albumArtist": " Ｏne "})
        self.assertEqual(one["releaseKey"], two["releaseKey"])
        self.assertEqual(self.db.query_ids({"album": "Same", "releaseKey": one["releaseKey"]}), [1, 2])
        self.assertEqual(self.db.groups("album")[0]["count"], 2)
        self.assertEqual(self.db.groups("album")[0]["artist"], "One")
        for i in (1, 2):
            self.db.edit(i, {"album": "未知专辑"})
        self.assertEqual(self.db.groups("album"), [])
        self.assertEqual(self.db.query_ids({"albumGroups": True}), [])
        self.assertEqual(self.db.query_ids({"album": "未知专辑", "releaseKey": self.db.get(2)["releaseKey"]}), [2])

    def test_album_order_matches_wall_after_legacy_migration(self):
        for name in ("c", "d"):
            _wav(self.music / (name + ".wav"))
        self.db.scan([self.music])
        for i, album in enumerate(("A", "A", "A Part 2", "A Part 2"), 1):
            self.db.edit(i, {"album": album, "trackNumber": i})
        with self.db._db() as db:
            db.execute("DROP INDEX track_release")
            db.execute("ALTER TABLE tracks DROP COLUMN releaseKey")
        with patch("resonance.library._probe", side_effect=AssertionError):
            migrated = Library(str(self.index))
        self.assertEqual([g["name"] for g in migrated.groups("album")], ["A", "A Part 2"])
        opts = dict(albumGroups=True, sort="album")
        self.assertEqual(migrated.query_ids(opts), [1, 2, 3, 4])
        self.assertEqual(migrated.query_ids(dict(opts, desc=True)), [3, 4, 1, 2])

    def test_scroll_page_skips_summary_and_keeps_order(self):
        self.db.scan([self.music])
        opts = dict(sort="title", desc=True, limit=1, offset=1)
        self.assertEqual(self.db.query(dict(opts, pageOnly=True)), {"items": self.db.query(opts)["items"]})

    def test_incremental_and_missing(self):
        (self.music / "bad.mp3").write_bytes(b"not audio")
        events = []
        result = self.db.scan([self.music, self.one], progress=events.append)
        self.assertEqual(events[-1], result)
        self.assertEqual((result["added"], result["failed"]), (2, 1))
        self.assertEqual(self.db.folders(), [str(self.music)])
        (self.music / "bad.mp3").unlink()
        with patch("resonance.library._probe", side_effect=AssertionError("already scanned")):
            self.assertEqual(self.db.scan([self.music])["unchanged"], 2)
        other = self.root / "hidden.wav"
        self.one.rename(other)
        self.assertEqual(self.db.scan([self.music])["missing"], 1)
        self.assertEqual(self.db.query_ids({"missing": True}), [1])
        self.assertEqual(self.db.query_ids({"missing": False}), [2])
        other.rename(self.one)
        self.db.scan([self.music])
        self.assertEqual(self.db.stats()["missing"], 0)
        missing = self.db.scan([self.root / "offline"])
        self.assertEqual(missing["failed"], 1)
        self.assertEqual(self.db.query_ids(), [1, 2])

    def test_tags_search_sort_and_filter(self):
        self.db.scan([self.music])
        one = self.db.get(1)
        self.assertEqual(
            (one["title"], one["album"], one["trackNumber"], one["year"]), ("Brisé 心语", "北辰", 2, 2017)
        )
        self.assertEqual((one["bitDepth"], one["channels"], one["sampleRate"]), (24, 2, 44100))
        self.assertAlmostEqual(one["gainDb"], -3.18)
        self.assertEqual(self.db.query_ids({"search": "brise 心"}), [1])
        self.assertEqual(self.db.query_ids({"search": "追逐星"}), [2])
        self.assertEqual(self.db.query_ids({"search": "x' OR 1=1 --"}), [])
        self.assertEqual(self.db.query_ids({"search": 'ffi" OR'}), [])
        self.assertEqual(self.db.query_ids({"album": "北辰", "genre": "folk", "minYear": 2017}), [1])
        self.assertEqual(self.db.query_ids({"artist": "ALIcE", "lossless": True}), [1])
        self.assertEqual(self.db.query_ids({"lossless": False}), [])
        self.assertEqual(self.db.query_ids({"sort": "duration", "desc": True, "limit": 1}), [2, 1])
        self.assertEqual(self.db.query_ids({"folder": self.music}), [1, 2])
        page = self.db.query({"limit": 1, "offset": 1})
        self.assertEqual((page["total"], page["duration"], page["items"][0]["id"]), (2, 3.0, 2))
        self.assertEqual(len(self.db.groups("artist")), 2)
        self.assertIsNone(self.db.get(3))
        self.assertEqual(self.db.groups("album", "brise"), [])
        self.db.edit(2, {"title": "Brisé II", "artist": "Alice", "album": "北辰"})
        self.assertEqual(
            self.db.groups("album", "brise"),
            [{"name": "北辰", "artist": "Alice", "count": 2, "coverId": 1, "year": 2017}],
        )

    def test_album_browser_actions_match_filtered_groups_but_other_views_keep_singles(self):
        for name in ("c.wav", "d.wav", "e.wav"):
            _wav(self.music / name)
        self.db.scan([self.music])
        self.db.edit(1, {"album": "Blue", "title": "Moon I"})
        self.db.edit(2, {"album": "blue", "trackNumber": 1, "artist": "Alice / Bob", "title": "Moon II"})
        self.db.edit(3, {"album": "Red", "artist": "Alice", "title": "Moon III"})
        self.db.edit(4, {"album": "Red", "artist": "Bob", "title": "Daylight"})
        self.db.edit(5, {"album": "Solo", "artist": "Alice", "title": "Moon IV"})
        self.db.favorite_artist("Alice", True)
        for filters, albums, expected in [
            ({}, ["blue", "red"], [2, 1, 3, 4]),
            ({"search": "moon"}, ["blue"], [2, 1]),
            ({"artists": "liked"}, ["blue"], [2, 1]),
            ({"artists": ["Alice", "Bob"]}, ["blue", "red"], [2, 1, 3, 4]),
            ({"artists": ["Bob"]}, [], []),
            ({"artists": []}, [], []),
        ]:
            with self.subTest(filters=filters):
                groups = self.db.groups("album", **filters)
                self.assertEqual([g["name"].lower() for g in groups], albums)
                self.assertTrue(all(g["count"] == 2 for g in groups))
                opts = dict(filters, albumGroups=True, sort="album", missing=False)
                self.assertEqual(self.db.query_ids(opts), expected)
        self.assertEqual(self.db.query_ids({"albumGroups": True, "sort": "id", "desc": True}), [4, 3, 2, 1])
        self.assertEqual(self.db.query_ids({"artists": "liked"}), [1, 2, 3, 5])
        self.assertEqual(self.db.query({"album": "Solo", "detail": True})["coverId"], 5)
        self.assertEqual(self.db.query({"artist": "Alice", "detail": True})["albumCount"], 3)
        self.assertEqual(self.db.stats()["albums"], 3)
        # Playlist insertion takes the visible album's full membership.
        # Playback skips unavailable files without losing their playable siblings.
        self.one.rename(self.root / "offline.wav")
        self.db.scan([self.music])
        self.assertEqual(self.db.query_ids({"albumGroups": True}), [1, 2, 3, 4])
        self.assertEqual(self.db.query_ids({"albumGroups": True, "missing": False}), [2, 3, 4])
        with patch("resonance.api.Player"):
            api = DesktopAPI(self.index, media=False)
        pid = self.db.create_playlist("专辑页选曲")["id"]
        params = {"action": "add", "id": pid, "opts": {"albumGroups": True, "sort": "album", "search": "moon"}}
        self.assertEqual(api.invoke("playlist", params), {"data": 2})
        self.assertEqual(self.db.query_ids({"playlist": pid}), [2, 1])

    def test_artist_discography_includes_singles_duets_but_not_unknown_releases(self):
        for name in ("c.wav", "d.wav", "e.wav"):
            _wav(self.music / name)
        self.db.scan([self.music])
        self.db.edit(2, {"artist": "Alice / Bob", "album": "Blue", "title": "Encore"})
        self.db.edit(3, {"artist": "Bob", "album": "Blue"})
        self.db.edit(4, {"artist": "Alice", "album": ""})
        self.db.edit(5, {"artist": "Bob", "album": "Other"})
        with patch("resonance.api.Player"):
            api = DesktopAPI(self.index, media=False)
        for filters, ids in [({}, [1, 2]), ({"search": "Encore"}, [2]), ({"artists": ["Bob"]}, [2]),
                             ({"lossless": False}, [])]:
            with self.subTest(filters=filters):
                opts = dict(filters, artist="Alice")
                header = self.db.query(dict(opts, detail=True, limit=1))
                albums = api.invoke("groups", dict(opts, kind="album"))["data"]
                self.assertEqual(len(albums), header["albumCount"])
                self.assertEqual(sorted(a["coverId"] for a in albums), ids)
                self.assertEqual(self.db.query_ids(dict(opts, albumGroups=True)), ids)
                if not filters:
                    self.assertEqual(header["total"], 3)
                    shared = next(a for a in albums if a["name"] == "Blue")
                    self.assertEqual(self.db.query_ids({"releaseKey": shared["releaseKey"]}), [2, 3])
        self.assertEqual([a["name"] for a in self.db.groups("album")], ["Blue"])

    def test_collection_header_uses_filtered_totals_not_just_the_first_page(self):
        self.db.scan([self.music])
        self.db.edit(2, {"artist": "Alice / Ben", "album": "夏夜", "year": 2022})
        opts = dict(artist="Alice", detail=True, limit=1, sort="duration", desc=True)
        data = self.db.query(opts)
        self.assertEqual([t["id"] for t in data["items"]], [2])
        self.assertEqual((data["coverId"], data["albumCount"], data["duration"]), (1, 2, 3))
        self.assertEqual((data["firstYear"], data["lastYear"]), (2017, 2022))
        self.assertNotIn("albumCount", self.db.query(dict(opts, offset=1)))
        data = self.db.query(dict(opts, artists=["Ben"]))
        self.assertEqual((data["coverId"], data["albumCount"], data["firstYear"]), (2, 1, 2022))
        self.db.edit(2, {"album": "北辰"})
        data = self.db.query(dict(album="北辰", detail=True, limit=1))
        self.assertEqual((data["credit"], data["total"], data["coverId"]), ("群星", 2, 1))
        self.assertEqual(self.db.query(dict(album="北辰", detail=True, search="brise"))["credit"], "Alice")

    def test_artist_scope_intersects_search_album_and_quality(self):
        self.db.scan([self.music])
        self.db.edit(2, {"artist": "A & B", "album": "北辰"})
        self.assertEqual(self.db.query_ids({"artists": []}), [])
        self.assertEqual(self.db.query_ids({"artists": ["alice", "A", "B"]}), [1, 2])
        self.assertEqual(self.db.query_ids({"artists": ["alice"], "album": "北辰"}), [1])
        self.assertEqual(self.db.query({"artists": ["A"], "search": "brise"})["total"], 0)
        self.assertEqual(self.db.groups("artist", artists=["B"], lossless=False), [])
        # Two matching credits on the same song are still only one track.
        self.assertEqual(self.db.groups("album", artists=["A", "B"]), [])
        self.assertEqual(self.db.query_ids({"artists": ["A", "B"], "albumGroups": True}), [])
        album, = self.db.groups("album", artists=["Alice", "A", "B"])
        self.assertEqual((album["name"], album["count"], album["coverId"]), ("北辰", 2, 1))
        self.assertEqual(self.db.query_ids({"artists": ["Alice"] + [str(i) for i in range(4000)]}), [1])
        self.assertEqual(self.db.query_ids(), [1, 2])

    def test_shared_tracks_and_existing_library_backfill(self):
        self.db.scan([self.music])
        self.db.edit(1, {"artist": "兰音Reine"})
        self.db.edit(2, {"artist": "兰音Reine,中国绊爱"})
        self.db.favorite(2, True)
        with self.db._db() as db:
            db.execute("DELETE FROM track_artists")
        lib = Library(str(self.index))
        self.assertEqual(lib.get(2)["artist"], "兰音Reine,中国绊爱")
        self.assertEqual(lib.get(2)["artistNames"], ["兰音Reine", "中国绊爱"])
        self.assertEqual(lib.stats()["artists"], 2)
        self.assertEqual({g["name"]: g["count"] for g in lib.groups("artist")},
                         {"兰音Reine": 2, "中国绊爱": 1})
        self.assertEqual(lib.query_ids({"artist": "兰音Reine"}), [1, 2])
        self.assertEqual(lib.query_ids({"artist": "中国绊爱", "artists": ["兰音Reine"]}), [2])
        self.assertEqual(lib.query_ids({"artists": "fromFavorites"}), [1, 2])
        lib.favorite_artist("中国绊爱", True)
        self.assertEqual(lib.query_ids({"artists": "liked"}), [2])
        self.assertEqual([g["name"] for g in lib.groups("artist", artists="liked")], ["中国绊爱"])
        lib.edit(2, {"artist": "国风堂/三无Marblue/Hanser、hanser"})
        self.assertEqual(lib.get(2)["artistNames"], ["国风堂", "三无Marblue", "Hanser"])
        self.assertEqual(lib.query_ids({"artists": "liked"}), [])
        lib.edit(2, {"artist": "塞壬唱片-MSR/Forts feat. AC/DC；Singer (A/B)"})
        self.assertEqual(lib.get(2)["artistNames"], ["塞壬唱片-MSR", "Forts", "AC/DC", "Singer (A/B)"])

    def test_artist_hearts_and_favorite_track_artists_are_independent(self):
        self.db.scan([self.music])
        self.db.edit(2, {"artist": "Duo"})
        self.db.favorite(1, True)
        self.db.favorite_artist("duo", True)
        db = Library(str(self.index))
        self.assertEqual(db.query_ids({"artists": "liked"}), [2])
        self.assertEqual(db.query_ids({"artists": "fromFavorites"}), [1])
        self.assertEqual(db.groups("artist", artists="liked")[0]["liked"], 1)
        db.edit(2, {"artist": "Alice"})
        self.assertEqual(db.query_ids({"artists": "fromFavorites"}), [1, 2])
        self.assertEqual(db.query_ids({"favorite": True}), [1])
        db.favorite_artist("Duo", False)
        db.edit(2, {"artist": "Duo"})
        self.assertEqual(db.query_ids({"artists": "liked"}), [])

    def test_cover_thumbnails_and_replacement(self):
        self.db.scan([self.music])
        self.assertIsNone(self.db.cover(2))
        path = self.music / "cover.jpg"
        Image.new("RGB", (70, 200), "blue").save(path)
        first = self.db.cover(1, 180)
        self.assertEqual(self.db.cover(1, 180), first)
        with Image.open(first) as image:
            self.assertEqual(image.size, (180, 120))
        second = self.db.cover(2)
        with Image.open(second) as image:
            self.assertEqual(image.size, (70, 200))
        Image.new("RGB", (1000, 2000), "yellow").save(path)
        self.assertNotEqual(self.db.cover(2), second)
        self.assertIsNone(self.db.cover(99))

    def test_desk_poster_only_upgrades_a_single_current_cover(self):
        self.db.scan([self.music])
        api = DesktopAPI.__new__(DesktopAPI)
        api._lib = self.db
        api._player = SimpleNamespace(settings={}, cur={"id": 1})
        request = {"ids": [1], "big": True, "poster": True}
        small = Path(self.db.cover(1, 760)).as_uri()
        self.assertEqual(api._browse("covers", None, request)[1], Path(self.db.cover(1, poster=True)).as_uri())
        self.assertEqual(api._browse("covers", None, dict(request, ids=[1, 2]))[1], small)
        api._player.settings.update(pureListening=True)
        self.assertEqual(api._browse("covers", None, request)[1], small)
        api._player.settings.update(pureListening=False)
        for current in (None, {"id": 2}):
            api._player.cur = current
            self.assertEqual(api._browse("covers", None, request)[1], small)

    def test_glass_poster_preserves_source_pixels_when_enabled(self):
        self.db.scan([self.music])
        # Thin colour transitions show JPEG chroma subsampling most clearly.
        path = self.music / "cover.png"
        art = Image.new("RGB", (2880, 180), "#f01234")
        art.paste("#0239ab", (1439, 0, 1440, 180))
        art.save(path)
        api = DesktopAPI.__new__(DesktopAPI)
        api._lib = self.db
        request = {"ids": [2], "big": True, "liquid": True}
        api._player = SimpleNamespace(settings={"labLiquid": False})
        api._development = True
        small = Path(self.db.cover(2, 760))
        self.assertEqual(api._browse("covers", None, request)[2], small.as_uri())
        api._development = False
        api._player.settings.update(labLiquid=True, pureListening=True)
        self.assertEqual(api._browse("covers", None, request)[2], small.as_uri())
        api._player.settings.update(pureListening=False)
        batch = api._browse("covers", None, dict(request, ids=[1, 2]))
        self.assertEqual(batch[2], small.as_uri())
        result = api._browse("covers", None, request)[2]
        poster = Path(self.db.cover(2, poster=True))
        self.assertEqual(result, poster.as_uri())
        with Image.open(poster) as full:
            self.assertEqual(full.size, art.size)
            self.assertEqual(full.tobytes(), art.tobytes())
        with Image.open(self.db.cover(1, poster=True)) as embedded:
            self.assertEqual(embedded.size, (900, 600))
        Image.new("RGB", (3200, 800)).save(path)
        with Image.open(self.db.cover(2, poster=True)) as larger:
            self.assertEqual(larger.size, (3072, 768))

    def test_non_destructive_edits_persist(self):
        before = self.one.read_bytes()
        self.db.scan([self.one])
        self.db.favorite(1, True)
        self.db.edit(1, {"artist": "Aster", "rating": 5, "year": 2025})
        self.assertEqual(self.one.read_bytes(), before)
        _wav(self.one, seconds=2)
        self.assertEqual(self.db.scan([self.one])["updated"], 1)
        reopened = Library(self.index)
        self.assertEqual(reopened.query_ids({"search": "Aster", "minRating": 5, "favorite": True}), [1])
        self.assertEqual(reopened.query_ids({"search": "alice"}), [])
        self.assertEqual(reopened.get(1)["duration"], 2)
        self.assertEqual(reopened.edit(1, {"artist": None})["artist"], "未知艺术家")
        self.assertEqual(reopened.query_ids({"search": "Aster"}), [])
        with self.assertRaises(ValueError):
            reopened.edit(1, {"path": "different.wav"})
        self.assertFalse(reopened.favorite(1, False)["favorite"])

    def test_playlist_insertion_order_duplicates_and_dynamic_rules(self):
        self.db.scan([self.music])
        pid = self.db.create_playlist("Mix")["id"]
        self.assertEqual(self.db.add_to_playlist(pid, [2, 1] * 5000), 2)
        self.assertEqual(self.db.query_ids({"playlist": pid}), [2, 1])
        self.assertEqual(self.db.remove_from_playlist(pid, [2]), 1)
        self.assertEqual(self.db.query_ids({"playlist": pid}), [1])
        smart = self.db.create_playlist("Favourites", {"lossless": True, "favorite": True})
        self.assertEqual(smart["count"], 0)
        self.db.favorite(2, True)
        self.assertEqual(self.db.playlists()[1]["count"], 1)
        self.assertEqual(self.db.query_ids({"playlist": smart["id"]}), [2])
        self.assertEqual(self.db.query_ids({"playlist": smart["id"], "favorite": False}), [])
        with self.assertRaises(ValueError):
            self.db.add_to_playlist(smart["id"], [1])
        with self.assertRaises(ValueError):
            self.db.create_playlist("Nested", {"playlist": smart["id"]})
        self.db.delete_playlist(pid)
        self.assertEqual(self.db.query_ids({"playlist": pid}), [])
        self.assertEqual(self.db.query_ids(), [1, 2])

    def test_concurrent_history_and_safe_removal(self):
        sibling = self.root / "音乐2"
        sibling.mkdir()
        _wav(sibling / "song.wav")
        self.db.scan([self.music, sibling])
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: self.db.record(1, 0.5, i == 0), range(32)))
        self.assertEqual(self.db.query_ids({"recent": 7, "minPlays": 1}), [1])
        self.assertEqual(self.db.stats()["topArtists"], [dict(artist="Alice", seconds=16.0, plays=1)])
        self.assertEqual(self.db.stats()["week"][-1]["seconds"], 16.0)
        self.assertEqual(self.db.remove_folder(self.music), 2)
        self.assertEqual(self.db.folders(), [str(sibling)])
        self.assertEqual(self.db.query_ids(), [3])
        self.assertEqual(self.db.stats()["listened"], 16.0)
        self.assertEqual(self.db.remove([3]), 1)
        self.assertTrue(self.one.is_file() and self.two.is_file())
        self.assertTrue((sibling / "song.wav").exists())

    def test_lossless_and_lossy_formats(self):
        for codec, ext in [("flac", "flac"), ("alac", "m4a"), ("aac", "m4a")]:
            name = self.music / f"{codec}.{ext}"
            with av.open(str(name), "w") as container:
                stream = container.add_stream(codec, rate=44100)
                stream.layout = "stereo"
                container.metadata["title"] = "example"
                for offset in range(10):
                    frame = av.AudioFrame(
                        format=stream.codec_context.format.name, layout="stereo", samples=1024
                    )
                    frame.sample_rate = 44100
                    frame.pts = offset * 1024
                    for plane in frame.planes:
                        plane.update(bytes(plane.buffer_size))
                    container.mux(stream.encode(frame))
                container.mux(stream.encode(None))
            self.db.scan([name])
        tracks = self.db.query()["items"]
        self.assertEqual([t["format"] for t in tracks], ["FLAC", "ALAC", "AAC"])
        self.assertEqual(self.db.query_ids({"lossless": False}), [3])
        self.assertEqual(self.db.query_ids({"lossless": True}), [1, 2])
        for track in tracks:
            self.db.edit(track["id"], {"album": "同一张专辑"})
        self.assertEqual(self.db.groups("album")[0]["count"], 3)
        self.assertEqual(self.db.query_ids({"albumGroups": True}), [1, 2, 3])
        self.assertEqual(self.db.groups("album", lossless=True)[0]["count"], 2)
        self.assertEqual(self.db.groups("album", lossless=False), [])
        self.assertEqual(self.db.query_ids({"lossless": True, "albumGroups": True}), [1, 2])
        self.assertEqual(self.db.query_ids({"lossless": False, "albumGroups": True}), [])


if __name__ == "__main__":
    unittest.main()
