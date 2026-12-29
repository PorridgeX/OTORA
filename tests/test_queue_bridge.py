"""Queue and mini-player bridge tests with an isolated SQLite library and no output."""

import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.player import Player


class QueueBridgeTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        clips = home / "clips"
        clips.mkdir()
        for name in "abcde":
            with wave.open(str(clips / f"{name}.wav"), "wb") as clip:
                clip.setparams((1, 2, 8000, 0, "NONE", ""))
                clip.writeframes(bytes(16000))
        lib = Library(str(home))
        lib.scan([clips])
        self.a, self.b, self.c, self.d, self.e = lib.query_ids()
        for i in [self.a, self.c]:
            lib.edit(i, {"album": "主队列"})
        # The album's disc/track order intentionally differs from its database order.
        for i, disc, number in [(self.b, 2, 1), (self.d, 1, 2), (self.e, 1, 1)]:
            lib.edit(i, {"album": "双碟样本", "discNumber": disc, "trackNumber": number})
        self.enterContext(patch.object(Player, "_run", lambda player: None))
        self.engine = self.enterContext(patch("resonance.player.Engine")).return_value
        self.clock = {"playing": False, "position": 0, "ended": False, "transitions": 0, "error": ""}
        self.engine.status.side_effect = self.clock.copy
        self.engine.transport_status.side_effect = self.clock.copy
        self.api = DesktopAPI(home, media=False)
        self.addCleanup(self.api._player.close)
        self.initial = self.call("start", opts={"album": "主队列"})
        self.engine.load.reset_mock()

    def call(self, op, **params):
        result = self.api.invoke(op, params)
        self.assertNotIn("error", result)
        return result["data"]

    @staticmethod
    def ids(page):
        return [row["id"] for row in page["items"]]

    def test_wave_can_include_tempo_for_current_song_without_changing_legacy_response(self):
        samples = [.5] * 640
        with patch("resonance.api.waveform_with_bpm", return_value=(samples, 118.5)) as decode:
            self.assertEqual(self.call("wave", id=self.a, withTempo=True), {"samples": samples, "bpm": 118.5})
            self.assertEqual(self.call("wave", id=self.a), samples)
            self.assertEqual(self.call("wave", id=self.b, withTempo=True), [])
            self.assertEqual(decode.call_count, 2)

    def test_batch_uses_filtered_order_across_virtual_pages(self):
        opts = {"album": "双碟样本", "sort": "album", "offset": 1, "limit": 1}
        page = self.call("tracks", **opts)
        self.assertEqual(self.ids(page), [self.d])
        selection = {"opts": opts, "indices": [0, 2], "total": page["total"]}
        ids = self.call("selectedTracks", **selection)
        self.assertEqual(ids, [self.e, self.b])
        self.call("changeQueue", action="appendMany", value=ids)
        state = self.call("changeQueue", action="insertMany", value=ids)
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.e, self.b, self.c, self.e, self.b])
        self.assertEqual(state["index"], 0)
        self.engine.load.assert_not_called()
        for indices in ([], [-1], [3], [False], [1, 1], "0", None):
            with self.subTest(indices=indices), self.assertRaises(ValueError):
                self.api._call("selectedTracks", dict(selection, indices=indices))
        with self.assertRaises(ValueError):
            self.api._call("selectedTracks", dict(selection, total=3.0))
        self.call("edit", id=self.e, fields={"album": "其他"})
        with self.assertRaises(ValueError):
            self.api._call("selectedTracks", selection)

    def test_play_artist_rotates_the_full_filtered_view_from_the_clicked_duet(self):
        for track in (self.b, self.c, self.d, self.e):
            self.call("edit", id=track, fields={"artist": "乙 / 甲" if track == self.d else "甲"})
        opts = {"artist": "甲", "album": "双碟样本", "sort": "album", "offset": 1, "limit": 1}
        page = self.call("tracks", **opts)
        self.assertEqual((self.ids(page), page["total"]), ([self.d], 3))
        state = self.call("playArtist", opts=opts, id=self.d)
        self.assertEqual((state["track"]["id"], state["index"]), (self.d, 1))
        self.engine.load.assert_called_once()
        queue = self.call("queue")
        self.assertEqual(self.ids(queue), [self.a, self.d, self.b, self.e, self.c])
        self.assertEqual(queue["interludes"], [1, 2, 3])
        for expected in (self.b, self.e, self.c):
            self.assertEqual(self.call("control", action="next")["track"]["id"], expected)
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.c])

        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            self.call("playArtist", opts=opts, id=None, random=True)
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.c, self.b, self.d, self.e])
        self.assertFalse(self.api._player.settings["shuffle"])

    def test_play_artist_rejects_missing_scope_or_stale_selection_without_replacing_queue(self):
        self.call("edit", id=self.b, fields={"artist": "甲"})
        before = self.call("queue")
        for opts, track in (({}, self.b), ({"artist": ""}, None), ({"artist": "乙"}, None),
                            ({"artist": "甲"}, self.a), ({"artist": "甲"}, 999)):
            with self.subTest(opts=opts, track=track), self.assertRaises(ValueError):
                self.api._call("playArtist", {"opts": opts, "id": track})
        self.assertEqual(self.call("queue"), before)
        self.engine.load.assert_not_called()

    def test_play_album_starts_at_clicked_track_across_discs_and_shuffles_only_the_album(self):
        opts = {"album": "双碟样本", "offset": 1, "limit": 1}
        state = self.call("playAlbum", opts=opts, id=self.d)
        self.assertEqual((state["track"]["id"], state["index"]), (self.d, 1))
        self.engine.load.assert_called_once()
        queue = self.call("queue")
        self.assertEqual(self.ids(queue), [self.a, self.d, self.b, self.e, self.c])
        self.assertEqual(queue["interludes"], [1, 2, 3])
        for song in (self.b, self.e, self.c):
            self.assertEqual(self.call("control", action="next")["track"]["id"], song)
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.c])
        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            self.call("playAlbum", opts=opts, random=True)
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.c, self.b, self.d, self.e])
        self.assertFalse(self.api._player.settings["shuffle"])

    def test_play_album_uses_filtered_view_order_when_supplied(self):
        for song in (self.b, self.e):
            self.call("favorite", id=song, value=True)
        opts = {"album": "双碟样本", "sort": "id", "favorite": True}
        self.call("playAlbum", opts=opts)
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.b, self.e, self.c])

    def test_play_album_rejects_missing_scope_or_stale_selection_without_replacing_queue(self):
        before = self.call("queue")
        album = {"album": "双碟样本"}
        for opts, track in (({}, self.b), ({"album": " "}, None), ({"album": "不存在"}, None),
                            (album, self.a), (album, 999), (album, True)):
            with self.subTest(opts=opts, track=track), self.assertRaises(ValueError):
                self.api._call("playAlbum", {"opts": opts, "id": track})
        self.assertEqual(self.call("queue"), before)
        self.engine.load.assert_not_called()

    def test_same_title_album_uses_selected_release_for_details_and_insert(self):
        lib = self.api._lib
        for i in (self.b, self.d, self.e):
            lib.edit(i, {"albumArtist": "B" if i == self.b else "D"})
        group, = [r for r in self.call("groups", kind="album") if r["name"] == "双碟样本"]
        self.assertEqual(group["count"], 2)
        opts = dict(album=group["name"], releaseKey=group["releaseKey"], sort="album")
        self.assertEqual(self.ids(self.call("tracks", **opts)), [self.e, self.d])
        self.call("insertAlbum", **opts, version=self.initial["queueVersion"])
        self.assertEqual(self.ids(self.call("queue")), [self.a, self.e, self.d, self.c])

    def test_dashboard_reads_do_not_open_a_connection_per_item(self):
        lib = self.api._lib
        for i in range(12):
            lib.create_playlist(str(i), track_ids=[self.c, self.a])
        lib.create_playlist("空")
        lib.create_playlist("智能", {"sort": "id", "desc": True, "maxTracks": 2})
        with patch.object(lib, "_db", wraps=lib._db) as connect:
            lists = self.call("summary")["playlists"]
            self.assertLessEqual(connect.call_count, 5)
            self.assertEqual([(r["count"], r["coverId"]) for r in lists],
                             [(2, self.c)] * 12 + [(0, 0), (2, self.e)])
            connect.reset_mock()
            self.api._mixed = [self.b, self.c, self.b, 99999]
            self.assertEqual(self.ids(self.call("discover", limit=4)), [self.b, self.c, self.b])
            self.assertEqual(connect.call_count, 1)

    def test_album_crosses_window_boundary_and_returns_to_the_exact_slot(self):
        state = self.call("changeQueue", action="appendMany", value=[self.a] * 90)
        self.call("changeQueue", action="jump", value=79, version=state["queueVersion"])
        self.engine.load.reset_mock()
        album = self.call("insertAlbum", album="双碟样本", version=state["queueVersion"])
        self.engine.load.assert_not_called()
        self.assertEqual((album["index"], album["count"]), (79, 95))
        start = self.call("queue", limit=500)
        self.assertEqual(len(start["items"]), 80)
        self.assertEqual(start["interludes"], [])
        first = self.call("queue", offset=79, limit=3)
        last = self.call("queue", offset=82, limit=3)
        self.assertEqual((first["version"], last["version"]), (album["queueVersion"],) * 2)
        self.assertEqual((first["interludes"], last["interludes"]), ([80, 81], [82]))
        self.assertEqual(self.ids(first) + self.ids(last), [self.a, self.e, self.d, self.b, self.a, self.a])
        for song in (self.e, self.d, self.b, self.a):
            next_state = self.call("control", action="next")
            self.assertEqual(next_state["track"]["id"], song)
        self.assertEqual((next_state["index"], next_state["count"]), (80, 92))
        self.assertGreater(next_state["queueVersion"], album["queueVersion"])
        self.assertEqual(self.call("queue", offset=79)["interludes"], [])
        for name in ("", "不存在", "双碟样本"):
            with self.subTest(album=name), self.assertRaises(ValueError):
                self.api._call("insertAlbum", {"album": name, "version": album["queueVersion"]})

    def test_save_queue_rejects_stale_order_and_preserves_first_occurrences(self):
        queued = self.call("changeQueue", action="insertMany", value=[self.c, self.a, self.e, self.a, self.b])
        old = queued["queueVersion"]
        moved = self.call("changeQueue", action="move", value={"indices": [1, 5], "to": 0}, version=old)
        self.assertEqual(moved["count"], queued["count"])
        snapshot = {"action": "saveQueue", "name": "保存队列"}
        for version in (old, None, float(moved["queueVersion"])):
            with self.subTest(version=version), self.assertRaises(ValueError):
                self.api._call("playlist", dict(snapshot, version=version))
        with self.assertRaises(ValueError):
            self.api._call("changeQueue", {"action": "removeMany", "value": [3, 6], "version": old})
        state = self.call("changeQueue", action="removeMany", value=[3, 6], version=moved["queueVersion"])
        self.assertEqual(self.ids(self.call("queue")), [self.c, self.b, self.a, self.e, self.a])
        self.assertEqual(state["index"], 2)
        row = self.call("playlist", **snapshot, version=state["queueVersion"])
        self.assertEqual((row["name"], row["count"], row["rules"]), ("保存队列", 4, None))
        empty = self.call("changeQueue", action="clear", version=state["queueVersion"])
        with self.assertRaises(ValueError):
            self.api._call("playlist", dict(snapshot, version=empty["queueVersion"]))
        self.assertEqual(self.ids(self.call("tracks", playlist=row["id"])), [self.c, self.b, self.a, self.e])
        self.assertEqual(len(self.call("summary")["playlists"]), 1)

    def test_mini_preferences_open_in_the_main_window(self):
        self.api._mini = Mock()
        self.api._window = Mock()
        self.api._mini.action.return_value = {"visible": True}
        self.assertEqual(self.call("mini", action="preferences"), {"visible": True})
        self.api._mini.action.assert_called_once_with({"action": "restore"})
        self.api._window.run_js.assert_called_once_with("void openMiniSettings()")

    def test_mini_status_follows_queue_and_lyric_changes_without_opening_a_window(self):
        hidden = self.call("miniStatus")
        self.assertIsNone(hidden["mini"])
        self.api._mini = Mock()
        options = {"visible": True, "topmost": False, "skin": "ambient", "opacity": 75, "passthrough": False}
        self.api._mini.status.return_value = self.api._mini.action.return_value = options
        self.assertEqual(self.call("mini", action="show"), options)
        self.api._mini.action.assert_called_once_with({"action": "show"})
        self.call("config", volume=0.26, accent="#123456", motion=False)
        self.clock.update(playing=True, position=0.37)
        self.call("insertAlbum", album="双碟样本", version=self.initial["queueVersion"])
        self.call("favorite", id=self.a, value=True)
        full = self.call("status")
        mini = self.call("miniStatus")
        self.assertEqual(mini["mini"], options)
        self.assertFalse(mini["fadingOut"])
        for key in ("track", "playing", "position", "mini"):
            self.assertEqual(mini[key], full[key])
        self.assertTrue(mini["track"]["favorite"])
        self.assertEqual((mini["volume"], mini["accent"], mini["motion"]), (0.26, "#123456", False))
        self.clock.update(playing=False, fadingOut=True, position=0.55)
        tail = self.call("miniStatus")
        self.assertEqual((tail["playing"], tail["fadingOut"], tail["position"]), (False, True, 0.55))
        self.clock.update(playing=True, fadingOut=False)
        self.engine.load.assert_not_called()
        self.call("note", id=self.a, offset=0.2)
        self.assertGreater(self.call("miniStatus")["lyricRevision"], mini["lyricRevision"])
        self.call("control", action="next")
        self.assertEqual(self.call("miniStatus")["track"]["id"], self.e)
