"""Exercise the desktop lyrics bridge with isolated data, no device and no network."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.player import Player


class OnlineBridgeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(TemporaryDirectory()))
        self.folder = self.home / "clips"
        self.folder.mkdir()
        for name in ("a", "b"):
            with wave.open(str(self.folder / f"{name}.wav"), "wb") as output:
                output.setparams((1, 2, 8000, 0, "NONE", ""))
                output.writeframes(bytes(16000))
        library = Library(str(self.home))
        library.scan([self.folder])
        self.current, self.other = library.query_ids()
        self.song = library.edit(self.current, {"title": "虚构样本", "artist": "测试组"})
        # Keep the real coordinator and session file, without starting its poll loop or audio engine.
        stack.enter_context(patch.object(Player, "_run", lambda player: None))
        engine = stack.enter_context(patch("resonance.player.Engine")).return_value
        engine.status.side_effect = lambda: dict(playing=False, ended=False, position=0, transitions=0)
        stack.enter_context(patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError))
        stack.enter_context(patch("resonance.online_lyrics._netease_search", return_value=[]))
        self.search = stack.enter_context(patch("resonance.online_lyrics._search"))
        self.search.return_value = [dict(id=75, trackName="虚构样本", artistName="测试组",
                                         duration=1, syncedLyrics="[00:00.2]模拟行")]
        self.api = DesktopAPI(self.home, media=False)
        stack.callback(lambda: self.api._player.close())

    def reopen(self):
        self.api._player.close()
        self.api = DesktopAPI(self.home, media=False)

    def call(self, op, **params):
        reply = self.api.invoke(op, params)
        self.assertNotIn("error", reply)
        return reply["data"]

    def test_auto_setting_validated_and_saved_across_restarts(self):
        self.assertIs(self.call("init")["settings"]["onlineLyrics"], True)
        self.call("config", onlineLyrics=False)
        self.reopen()
        self.assertIs(self.call("init")["settings"]["onlineLyrics"], False)
        with self.assertRaises(ValueError):
            self.api._call("config", {"onlineLyrics": "false"})
        for extra in ({}, {"refresh": "true"}, {"refresh": 1}):
            self.assertEqual(self.call("onlineLyrics", id=self.current, **extra)["status"], "disabled")
        self.search.assert_not_called()
        self.call("config", onlineLyrics=True)
        self.reopen()
        self.assertIs(self.call("init")["settings"]["onlineLyrics"], True)

    def test_local_probe_never_fetches_and_auto_lookup_uses_library_metadata(self):
        empty = self.call("lyrics", id=self.current)
        self.assertTrue(empty["canSearch"])
        self.assertEqual(empty["lines"], [])
        self.search.assert_not_called()
        reply = self.call("onlineLyrics", id=self.current, title="外部传来的标题", artist="其它")
        self.assertEqual(reply["status"], "matched")
        self.assertEqual(reply["lyrics"]["source"], "LRCLIB")
        self.assertTrue(reply["lyrics"]["synced"])
        self.search.assert_called_once_with("虚构样本", "测试组")
        self.call("onlineLyrics", id=self.current)
        self.assertEqual(self.search.call_count, 1)

    def test_manual_refresh_and_selection_while_auto_off_then_read_offline(self):
        self.call("config", onlineLyrics=False)
        listing = self.call("onlineLyrics", id=self.current, refresh=True)
        self.assertEqual(listing["status"], "choices")
        self.assertEqual(listing["candidates"][0]["id"], 75)
        self.assertFalse(self.call("lyrics", id=self.current)["lines"])
        chosen = self.call("onlineLyrics", id=self.current, choice=75)
        self.assertEqual(chosen["status"], "matched")
        self.call("note", id=self.current, offset=0.137)
        self.reopen()
        saved = self.call("lyrics", id=self.current)
        self.assertEqual(saved["lines"], chosen["lyrics"]["lines"])
        self.assertEqual(saved["source"], "LRCLIB")
        self.assertEqual(saved["versionId"], 75)
        self.assertEqual(saved["offset"], 0.137)
        self.assertEqual(self.search.call_count, 1)

    def test_per_song_millisecond_offsets_and_reset_preserve_offline_lyrics(self):
        matched = self.call("onlineLyrics", id=self.current)["lyrics"]
        other = Path(self.api._lib.get(self.other)["path"])
        other.with_suffix(".lrc").write_text("[00:00.4]另一行", encoding="utf-8")
        self.call("config", onlineLyrics=False)
        self.search.reset_mock()
        self.call("note", id=self.other, offset=0.157)
        for offset in (-0.283, 0):
            self.call("note", id=self.current, offset=offset)
            self.reopen()
            saved = self.call("lyrics", id=self.current)
            self.assertEqual(saved["offset"], offset)
            self.assertEqual(saved["versionId"], matched["versionId"])
            self.assertEqual(saved["lines"], matched["lines"])
            self.assertEqual(self.call("lyrics", id=self.other)["offset"], 0.157)
        self.search.assert_not_called()

    def test_automatic_first_version_and_user_correction_survive_restart(self):
        self.search.return_value = [
            dict(id=37, trackName="虚构样本", artistName="甲", duration=3, plainLyrics="第二个候选"),
            dict(id=42, trackName="虚构样本", artistName="乙", duration=2, plainLyrics="第一个候选"),
        ]
        automatic = self.call("onlineLyrics", id=self.current)
        self.assertEqual(automatic["status"], "matched")
        self.assertEqual(automatic["lyrics"]["lines"][0]["text"], "第一个候选")
        self.assertEqual(automatic["lyrics"]["versionId"], 42)
        self.assertFalse(automatic["lyrics"]["synced"])
        listing = self.call("onlineLyrics", id=self.current, refresh=True)
        self.assertEqual(listing["status"], "choices")
        self.assertEqual([item["id"] for item in listing["candidates"]], [42, 37])
        self.assertEqual(self.call("lyrics", id=self.current)["lines"], automatic["lyrics"]["lines"])
        self.call("onlineLyrics", id=self.current, choice=37)
        self.search.reset_mock()
        self.reopen()
        saved = self.call("onlineLyrics", id=self.current)
        self.assertEqual(saved["lyrics"]["lines"][0]["text"], "第二个候选")
        self.assertEqual(saved["lyrics"]["versionId"], 37)
        self.search.assert_not_called()

    def test_sidecar_and_manual_override_take_priority_even_over_cached_lyrics(self):
        self.call("onlineLyrics", id=self.current)
        self.search.reset_mock()
        Path(self.song["path"]).with_suffix(".lrc").write_text("[00:00]本地行", encoding="utf-8")
        local = self.call("lyrics", id=self.current)
        self.assertFalse(local["canSearch"])
        self.assertEqual(local["lines"][0]["text"], "本地行")
        self.assertEqual(self.call("onlineLyrics", id=self.current)["status"], "local")
        custom = self.home / "chosen.txt"
        custom.write_text("手动行", encoding="utf-8")
        with patch.object(self.api, "_dialog", return_value=[str(custom)]):
            chosen = self.call("lyrics", id=self.current, select=True)
        self.assertFalse(chosen["canSearch"])
        result = self.call("onlineLyrics", id=self.current, refresh=True)
        self.assertEqual(result["status"], "local")
        self.assertEqual(result["lyrics"]["lines"][0]["text"], "手动行")
        self.search.assert_not_called()

    def test_manual_search_is_separate_from_library_tags_and_automatic_metadata(self):
        self.search.return_value = [dict(id=23, trackName="正确曲名", artistName="演示",
                                         duration=2, syncedLyrics="[00:00.1]手动测试")]
        original = self.api._lib.get(self.current)
        self.call("onlineLyrics", id=self.current, refresh=True, query=dict(title="正确曲名", artist=""))
        self.search.assert_called_once_with("正确曲名", "")
        chosen = self.call("onlineLyrics", id=self.current, choice=23, plain=True)
        self.assertFalse(chosen["lyrics"]["synced"])
        self.assertEqual(self.api._lib.get(self.current)["title"], original["title"])
        self.assertEqual(self.call("lyrics", id=self.current)["lines"][0]["text"], "手动测试")

    def test_stale_missing_and_fixture_ids_are_not_searched(self):
        for refresh in (False, True):
            for key in (self.other, 99999):
                result = self.call("onlineLyrics", id=key, refresh=refresh)
                self.assertEqual(result["status"], "unavailable")
        for guard in (
            patch("resonance.api.SCENES", self.folder),
            patch.object(self.api._lib, "get", return_value=dict(self.song, missing=True)),
        ):
            with guard:
                self.assertFalse(self.call("lyrics", id=self.current)["canSearch"])
                result = self.call("onlineLyrics", id=self.current, refresh=True)
                self.assertEqual(result["status"], "unavailable")
        self.search.assert_not_called()

    def test_waiting_for_lookup_does_not_block_player(self):
        started, release = Event(), Event()

        def wait_for_reply(*args):
            started.set()
            release.wait(3)
            return []

        self.search.side_effect = wait_for_reply
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.call, "onlineLyrics", id=self.current)
            try:
                self.assertTrue(started.wait(3))
                self.assertTrue(self.api._player.lock.acquire(timeout=0.5))
                self.api._player.lock.release()
            finally:
                release.set()
            self.assertEqual(future.result()["status"], "none")

    def test_disabling_auto_stops_further_sources_during_lookup(self):
        def disable(_query):
            self.call("config", onlineLyrics=False)
            return []

        with patch("resonance.online_lyrics._netease_search", side_effect=disable) as first:
            response = self.call("onlineLyrics", id=self.current)
        self.assertEqual(response["status"], "unavailable")
        first.assert_called_once()
        self.search.assert_not_called()
        self.call("config", onlineLyrics=True)
        self.assertEqual(self.call("onlineLyrics", id=self.current)["status"], "matched")

    def test_unsuccessful_manual_query_does_not_suppress_next_playback(self):
        self.search.side_effect = lambda title, artist: [] if title == "失配" else [
            dict(id=1, trackName=title, artistName=artist, duration=1, plainLyrics="模拟文本")]
        missing = self.call("onlineLyrics", id=self.current, refresh=True,
                            query=dict(title="失配", artist=""))
        self.assertEqual(missing["status"], "none")
        self.assertEqual(self.call("onlineLyrics", id=self.current)["status"], "matched")
