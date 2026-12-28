"""Offline provider integration tests. All returned text is synthetic."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from resonance.online_lyrics import OnlineLyrics


TITLE = "晚夜微雨问海棠"
ARTIST = "兰音Reine"
QUERY = TITLE + " 兰音"
NETEASE_ID = 12012
TEXT = ["虚构测试行甲", "虚构测试行乙"]
TIMED = f"[00:01]{TEXT[0]}\n[00:03]{TEXT[1]}"


class LyricsSourcesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.track = dict(id=1, title=TITLE + " 【兰音】", artist=ARTIST,
                          album="合成测试专辑", duration=282.7)
        self.mode = "synced"
        self.songs = None
        self.lyrics_by_id = {}
        self.fallback_text = "[00:02]备用来源测试行"
        self.queries = []
        self.details = []
        self.fallbacks = []
        stub = patch("resonance.online_lyrics.HTTPSConnection", side_effect=self.connect)
        self.https = stub.start()
        self.addCleanup(stub.stop)
        self.service = OnlineLyrics(self.home)

    def connect(self, host, timeout):
        self.assertGreater(timeout, 0)
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = 200

        def request(method, path, **kwargs):
            self.assertEqual(method, "GET")
            url = urlsplit(path)
            params = parse_qs(url.query)
            if host == "lrclib.net":
                self.assertEqual(url.path, "/api/search")
                self.fallbacks.append(params)
                payload = [] if self.mode in ("synced", "plain") else [
                    dict(id=45, trackName=self.track["title"], artistName=ARTIST,
                         albumName=self.track["album"], duration=282.7,
                         syncedLyrics=self.fallback_text)
                ]
            else:
                self.assertEqual(host, "music.163.com")
                if url.path == "/api/search/get/web":
                    query, = params["s"]
                    self.queries.append(query)
                    self.assertEqual(params["type"], ["1"])
                    self.assertEqual(params["limit"], ["30"])
                    self.assertEqual(params["offset"], ["0"])
                    if self.mode == "offline":
                        raise TimeoutError("fixture timeout")
                    if self.mode == "limited":
                        response.status = 429
                        response.getheader.return_value = "30"
                    # The first eleven hits also match the title and duration.
                    # Only the shorter query surfaces the actual recording.
                    songs = self.songs or [
                        dict(id=i, name=TITLE, duration=282708, album={"name": self.track["album"]},
                             artists=[{"name": ARTIST if i == NETEASE_ID else f"测试歌手{i}"}])
                        for i in range(NETEASE_ID - 11, NETEASE_ID + int(query == QUERY))
                    ]
                    payload = dict(code=200, result={"songs": songs})
                else:
                    self.assertEqual(url.path, "/api/song/lyric")
                    self.assertEqual(params["lv"], ["-1"])
                    key = int(params["id"][0])
                    self.details.append(key)
                    text = "\n".join(TEXT) if self.mode == "plain" else TIMED
                    if key != NETEASE_ID:
                        text = self.lyrics_by_id.get(key, "[00:01]错误候选测试行")
                    payload = dict(code=200) if self.mode == "missing" else dict(code=200, lrc={"lyric": text})
            response.read.return_value = json.dumps(payload, ensure_ascii=False).encode()

        conn.request.side_effect = request
        return conn

    def check_match(self, result, synced):
        self.assertEqual(result["status"], "matched")
        doc = result["lyrics"]
        self.assertEqual(doc["source"], "网易云音乐")
        self.assertIs(doc["synced"], synced)
        self.assertEqual([row["text"] for row in doc["lines"]], TEXT)
        self.assertEqual([row["start"] for row in doc["lines"]], [1, 3] if synced else [0, 0])
        self.assertIn(QUERY, self.queries)
        self.assertIn(NETEASE_ID, self.details)
        previous = self.https.call_count
        reopened = OnlineLyrics(self.home)
        self.assertEqual(reopened.cached(self.track), doc)
        self.assertEqual(reopened.lookup(self.track)["lyrics"], doc)
        self.assertEqual(self.https.call_count, previous)

    def test_cleaned_query_finds_twelfth_recording_and_preserves_source(self):
        self.check_match(self.service.lookup(self.track), synced=True)
        self.assertEqual(self.details, [NETEASE_ID])
        self.assertEqual(self.fallbacks, [])

    def test_cover_duration_ranked_before_requesting_netease_lyrics(self):
        # A compilation tag matches 29 unrelated recordings of a short title.
        # The useful cover has a different artist and album and appears last.
        self.track["title"] = "潮汐"
        self.songs = [
            {"id": i, "name": "潮汐", "duration": 340000 + i * 1000,
             "album": {"name": self.track["album"]}, "artists": [{"name": f"测试歌手{i}"}]}
            for i in range(1, 30)
        ]
        self.songs.append({"id": NETEASE_ID, "name": "潮汐", "duration": 282708,
                           "album": {"name": "另一张专辑"}, "artists": [{"name": "翻唱歌手"}]})
        result = self.service.lookup(self.track)
        self.assertEqual(self.details[0], NETEASE_ID)
        self.assertLess(len(self.details), len(self.songs))
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["versionId"], -NETEASE_ID)
        self.assertEqual(result["candidates"][0]["id"], -NETEASE_ID)

    def test_cover_with_timing_wins_over_equally_close_plain_version(self):
        self.track["title"] = "潮汐"
        self.mode = "plain"
        self.lyrics_by_id[NETEASE_ID + 1] = TIMED
        self.songs = [
            {"id": key, "name": "潮汐", "duration": 282700, "artists": [{"name": artist}]}
            for key, artist in ((NETEASE_ID, "测试歌手甲"), (NETEASE_ID + 1, "测试歌手乙"))
        ]
        result = self.service.lookup(self.track)
        self.assertEqual(result["status"], "matched")
        winner = result["candidates"][0]
        self.assertTrue(winner["synced"])
        self.assertEqual(winner["id"], -(NETEASE_ID + 1))
        self.assertEqual(result["lyrics"]["versionId"], winner["id"])
        listing = self.service.lookup(self.track, refresh=True)
        self.assertEqual(listing["candidates"][0], winner)
        self.assertFalse(listing["candidates"][1]["synced"])

    def test_closer_timed_cover_from_second_provider_beats_same_artist(self):
        self.track.update(title="潮汐", artist="翻唱歌手")
        self.mode = "both"
        self.songs = [
            {"id": NETEASE_ID, "name": "潮汐", "duration": 279700,
             "album": {"name": self.track["album"]}, "artists": [{"name": "翻唱歌手"}]}
        ]
        self.fallback_text = "[00:02]备用来源测试行\n[00:05]备用来源第二行"
        result = self.service.lookup(self.track)
        self.assertEqual(self.details, [NETEASE_ID])
        self.assertTrue(self.fallbacks)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["source"], "LRCLIB")
        self.assertEqual(result["lyrics"]["versionId"], 45)
        self.assertEqual([hit["id"] for hit in result["candidates"]], [45, -NETEASE_ID])

    def test_quick_match_and_full_manual_list_agree_on_top_recording(self):
        # The second provider also has a strong match, with different timing.
        self.mode = "both"
        result = self.service.lookup(self.track)
        self.assertEqual(result["candidates"][0]["id"], -NETEASE_ID)
        self.assertEqual(self.fallbacks, [])
        listing = self.service.lookup(self.track, refresh=True)
        self.assertEqual(listing["status"], "choices")
        self.assertEqual(listing["candidates"][0], result["candidates"][0])
        self.assertIn(45, [hit["id"] for hit in listing["candidates"]])
        self.assertEqual(self.service.cached(self.track), result["lyrics"])
        selected = self.service.lookup(self.track, choice=45)
        self.assertEqual(selected["lyrics"]["source"], "LRCLIB")
        self.assertEqual(OnlineLyrics(self.home).lookup(self.track)["lyrics"], selected["lyrics"])

    def test_native_plain_text_is_kept(self):
        self.mode = "plain"
        self.check_match(self.service.lookup(self.track), synced=False)

    def test_manual_plain_selection_replaces_synced_cache(self):
        self.check_match(self.service.lookup(self.track), synced=True)
        listing = self.service.lookup(self.track, refresh=True)
        self.assertEqual(listing["status"], "choices")
        selected = next(hit for hit in listing["candidates"] if hit["artist"] == ARTIST)
        result = self.service.lookup(self.track, choice=selected["id"], plain=True)
        self.check_match(result, synced=False)

    def test_lrclib_can_fill_a_provider_failure(self):
        for mode in ("offline", "limited", "missing"):
            with self.subTest(mode=mode):
                self.mode = mode
                self.queries.clear()
                self.fallbacks.clear()
                self.details.clear()
                service = OnlineLyrics(self.home / mode)
                result = service.lookup(self.track)
                self.assertTrue(self.queries)
                self.assertTrue(self.fallbacks)
                if mode == "missing":
                    self.assertIn(NETEASE_ID, self.details)
                self.assertEqual(result["status"], "matched")
                doc = result["lyrics"]
                self.assertEqual(doc["source"], "LRCLIB")
                self.assertEqual(doc["lines"][0]["text"], "备用来源测试行")
                self.assertEqual(service.cached(self.track), doc)
