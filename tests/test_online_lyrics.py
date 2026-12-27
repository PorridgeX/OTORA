"""Synthetic tracks and stubbed HTTPS connections only."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from resonance.online_lyrics import OnlineLyrics


def song(key=7, **fields):
    return {
        "id": key, "trackName": "虹桥 + １２", "artistName": "North & TEST",
        "duration": 180, "albumName": "纸上坐标", "syncedLyrics": "[00:01.20]测试甲\n[00:04.10]测试乙",
        "plainLyrics": "测试甲\n测试乙", **fields,
    }


class LookupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.service = OnlineLyrics(self.home)
        # Isolate the LRCLIB transport in these tests. The dual-provider
        # flow is exercised separately in test_lyrics_sources.py.
        netease = patch("resonance.online_lyrics._netease_search", return_value=[])
        netease.start()
        self.addCleanup(netease.stop)
        self.track = dict(id=1, title="虹桥 + 12", artist="North & Test", album="纸上坐标",
                          duration=181.25, path=r"C:\Private\music\fake.flac")
        stub = patch("resonance.online_lyrics.HTTPSConnection")
        self.https = stub.start()
        self.addCleanup(stub.stop)
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.rows(song())

    def rows(self, *rows):
        self.response.read.return_value = json.dumps(rows, ensure_ascii=False).encode()

    def test_search_only_sends_encoded_metadata_and_persists_synced_match(self):
        self.rows(song(10, syncedLyrics=None, duration=181.25), song())
        result = self.service.lookup(self.track)
        self.assertEqual(result["status"], "matched")
        doc = result["lyrics"]
        self.assertTrue(doc["synced"])
        self.assertEqual(doc["source"], "LRCLIB")
        self.assertEqual(doc["lines"][0]["start"], 1.2)
        self.assertEqual(doc["lines"][-1]["end"], 181.25)
        self.https.assert_called_once_with("lrclib.net", timeout=6)
        method, path = self.connection.request.call_args.args
        self.assertEqual((method, urlsplit(path).path), ("GET", "/api/search"))
        self.assertEqual(parse_qs(urlsplit(path).query),
                         {"track_name": ["虹桥 + 12"], "artist_name": ["North & Test"]})
        self.assertIn("OTORA/", self.connection.request.call_args.kwargs["headers"]["User-Agent"])
        self.connection.close.assert_called_once()
        reopened = OnlineLyrics(self.home)
        self.assertEqual(reopened.cached(self.track), doc)
        self.assertEqual(reopened.lookup(self.track)["lyrics"], doc)
        self.assertIsNone(reopened.cached({**self.track, "artist": "Another"}))
        self.assertEqual(self.https.call_count, 1)

    def test_different_recordings_choose_first_ranked_version_and_allow_correction(self):
        self.rows(song(1, artistName="Other"), song(2, trackName="虹桥 + 12 (Live)", syncedLyrics="[00:01]现场版"),
                  song(3, albumName="Remix"), song(4, duration=205, syncedLyrics="[00:03]排序第一项"),
                  song(5, trackName="另一首歌"), song(6, duration=None))
        result = self.service.lookup(self.track)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["candidates"][0]["id"], 4)
        self.assertEqual(result["lyrics"]["lines"][0]["text"], "排序第一项")
        self.assertTrue(result["lyrics"]["synced"])
        self.assertEqual({r["id"] for r in result["candidates"]}, {1, 2, 3, 4, 6})
        self.assertEqual(set(result["candidates"][0]), {"id", "source", "title", "artist", "album", "duration", "synced"})
        self.assertEqual(self.service.cached(self.track), result["lyrics"])
        self.assertEqual(self.service.lookup(self.track)["lyrics"], result["lyrics"])
        for invalid in [True, "2", 5, 99]:
            self.assertEqual(self.service.lookup(self.track, choice=invalid)["status"], "none")
        self.assertEqual(self.service.lookup({**self.track, "id": 2}, choice=2)["status"], "none")
        chosen = self.service.lookup(self.track, choice=2)
        self.assertEqual(chosen["status"], "matched")
        self.assertEqual(chosen["lyrics"]["lines"][0]["text"], "现场版")
        self.assertEqual(OnlineLyrics(self.home).lookup(self.track)["lyrics"], chosen["lyrics"])
        # Inconclusive results trigger one title-only pass, never a new
        # network call when the user chooses a previously offered record.
        self.assertEqual(self.https.call_count, 2)
        self.assertEqual(parse_qs(urlsplit(self.connection.request.call_args.args[1]).query),
                         {"track_name": ["虹桥 + 12"]})

    def test_refresh_replaces_candidates_without_losing_selected_copy(self):
        original = self.service.lookup(self.track)["lyrics"]
        self.rows(song(8, syncedLyrics=None, plainLyrics="另一个版本"))
        self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "choices")
        self.assertEqual(self.service.cached(self.track), original)
        self.rows(song(9, syncedLyrics="", plainLyrics="新版本"))
        self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "choices")
        self.assertEqual(self.service.lookup(self.track, choice=8)["status"], "none")
        doc = self.service.lookup(self.track, choice=9)["lyrics"]
        self.assertFalse(doc["synced"])
        self.assertEqual(doc["lines"][0]["text"], "新版本")
        self.assertEqual(self.service.cached(self.track), doc)
        self.assertEqual(self.https.call_count, 3)

    def test_no_paths_or_placeholder_artists_in_request(self):
        for bad in [r"D:\test\file", "/private/folder/file", "file:///folder/file"]:
            self.assertEqual(self.service.lookup({**self.track, "title": bad})["status"], "none")
            self.assertEqual(self.service.lookup({**self.track, "artist": bad})["status"], "none")
        self.https.assert_not_called()
        result = self.service.lookup({**self.track, "artist": "未知艺术家"})
        self.assertEqual(result["status"], "matched")
        path = self.connection.request.call_args.args[1]
        self.assertEqual(parse_qs(urlsplit(path).query), {"track_name": ["虹桥 + 12"]})

    def test_negative_cache_and_instrumental(self):
        self.rows(None, {}, song(3, syncedLyrics="[ti:标签]", plainLyrics=None))
        self.assertEqual(self.service.lookup(self.track)["status"], "none")
        self.assertEqual(self.service.lookup(self.track)["status"], "none")
        self.assertEqual(self.https.call_count, 1)
        self.rows(song(instrumental=True, syncedLyrics=None, plainLyrics=None))
        self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "instrumental")
        self.assertIsNone(self.service.cached(self.track))

    def test_malformed_sync_falls_back_to_plain_and_broken_cache_can_recover(self):
        self.rows(song(syncedLyrics="invalid cue", plainLyrics="文本行"))
        doc = self.service.lookup(self.track)["lyrics"]
        self.assertFalse(doc["synced"])
        self.assertEqual(doc["lines"][0]["text"], "文本行")
        stored, = self.home.rglob("*.json")
        stored.write_bytes(b"\xff")
        self.assertIsNone(self.service.cached(self.track))
        self.assertEqual(self.service.lookup(self.track)["lyrics"], doc)
        self.assertEqual(self.https.call_count, 2)

    def test_choice_ids_are_internal_and_expire_without_any_request(self):
        with patch("resonance.online_lyrics.time.monotonic", return_value=100) as clock:
            listing = self.service.lookup(self.track, refresh=True)
            listing["candidates"][0]["id"] = 41
            self.assertEqual(self.service.lookup(self.track, choice=41)["status"], "none")
            clock.return_value = 1100
            self.assertEqual(self.service.lookup(self.track, choice=7)["status"], "none")
        self.assertEqual(self.https.call_count, 1)

    def test_cover_uses_first_matched_timing_until_manually_replaced(self):
        track = {**self.track, "title": "01. 【演示】等一封来自北岸的信", "artist": "远方Reine"}
        other = song(17, trackName="等一封来自北岸的信", artistName="海岸")
        self.rows(other)
        result = self.service.lookup(track)
        self.assertEqual(result["status"], "matched")
        doc = result["lyrics"]
        self.assertEqual(result["candidates"][0]["artist"], "海岸")
        self.assertTrue(doc["synced"])
        self.assertEqual(doc["lines"][0]["start"], 1.2)
        self.assertEqual(self.service.cached(track), doc)
        self.rows(other, {**other, "id": 19, "artistName": "远方", "syncedLyrics": "[00:07]新版本"})
        refreshed = self.service.lookup(track, refresh=True)
        self.assertEqual(refreshed["status"], "choices")
        self.assertEqual(refreshed["candidates"][0]["id"], 19)
        self.assertEqual(self.service.cached(track), doc)
        self.assertEqual(self.service.lookup(track, choice=19)["lyrics"]["lines"][0]["start"], 7)

    def test_broad_search_loads_even_a_live_or_short_title_if_it_is_first(self):
        for title, name in [("雨", "雨"), ("等一封来自北岸的信", "等一封来自北岸的信 (Live)")]:
            self.rows(song(18, trackName=name, artistName="其它表演者"))
            result = self.service.lookup({**self.track, "title": title})
            self.assertEqual(result["status"], "matched")
            self.assertEqual(result["candidates"][0]["source"], "LRCLIB")
            self.assertTrue(result["lyrics"]["synced"])

    def test_mismatched_timing_and_plain_in_sync_field_keep_the_full_text(self):
        self.rows(song(duration=175))
        self.assertTrue(self.service.lookup(self.track)["lyrics"]["synced"])
        self.rows(song(syncedLyrics="[00:00]\n测试甲\n测试乙", plainLyrics=None))
        doc = self.service.lookup({**self.track, "id": 4})["lyrics"]
        self.assertFalse(doc["synced"])
        self.assertEqual([row["text"] for row in doc["lines"]], ["测试甲", "测试乙"])

    def test_legacy_text_cache_stays_readable_offline(self):
        old = self.service._file(self.track).with_suffix(".txt")
        old.parent.mkdir()
        old.write_text("[00:00.1]原有缓存", encoding="utf-8")
        doc = self.service.lookup(self.track)["lyrics"]
        self.assertEqual(doc["source"], "LRCLIB")
        self.assertTrue(doc["synced"])
        self.https.assert_not_called()

    def test_failures_do_not_poison_cache_or_follow_redirects(self):
        self.response.status = 302
        self.assertEqual(self.service.lookup(self.track)["status"], "offline")
        self.assertEqual(self.https.call_count, 1)
        self.response.status = 200
        for payload in [b"{not json", b"{}", b"x" * (2 * 1024 * 1024 + 1)]:
            self.response.read.return_value = payload
            self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "offline")
        self.assertLessEqual(self.response.read.call_args.args[0], 2 * 1024 * 1024 + 1)
        self.connection.request.side_effect = TimeoutError
        self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "offline")
        self.assertIsNone(self.service.cached(self.track))
        self.assertEqual(self.connection.close.call_count, 5)

    def test_rate_limit_applies_across_tracks_and_refresh(self):
        self.response.status = 429
        self.response.getheader.return_value = "50"
        with patch("resonance.online_lyrics.time.monotonic", return_value=10) as clock:
            result = self.service.lookup(self.track)
            self.assertEqual(result, dict(status="limited", retryAfter=50))
            clock.return_value = 30
            result = self.service.lookup({**self.track, "id": 2}, refresh=True)
            self.assertEqual(result, dict(status="limited", retryAfter=30))
            self.assertEqual(self.https.call_count, 1)
            self.response.status = 200
            clock.return_value = 62
            self.assertEqual(self.service.lookup(self.track)["status"], "matched")

    def test_simultaneous_requests_only_start_one_search(self):
        started, resume = threading.Event(), threading.Event()

        def read(limit):
            started.set()
            resume.wait(3)
            return json.dumps([song()]).encode()

        self.response.read.side_effect = read
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(self.service.lookup, self.track)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.service.lookup(self.track)["status"], "busy")
                self.assertIsNone(self.service.cached(self.track))
            finally:
                resume.set()
            self.assertEqual(first.result()["status"], "matched")
        self.assertEqual(self.https.call_count, 1)
