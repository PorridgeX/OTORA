"""Synthetic tracks and stubbed HTTPS connections only."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import numpy as np

from resonance.lyric_fit import TimingFit
from resonance.online_lyrics import OnlineLyrics, _Limited


def song(key=7, **fields):
    return {
        "id": key, "trackName": "虹桥 + １２", "artistName": "North & TEST",
        "duration": 180, "albumName": "纸上坐标", "syncedLyrics": "[00:01.20]测试甲\n[00:04.10]测试乙",
        "plainLyrics": "测试甲\n测试乙", **fields,
    }


_ATTACKS = (1, 7.1, 12.32, 19.6, 23.36, 28.94, 34.26, 39.26, 46.08, 50.74, 54.34)


def timeline(delay=0):
    return "\n".join(f"[00:{start + delay:05.2f}]模拟歌词{i}" for i, start in enumerate(_ATTACKS))


def features():
    bands = np.zeros((9100, 32))
    for start in _ATTACKS:
        i = round(start * 50)
        bands[i:i + 18, 4] = 1
    return bands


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

    def test_same_length_cover_beats_same_artist_with_25_second_gap_and_allows_switching(self):
        duration = self.track["duration"]
        self.rows(song(1, artistName="Other", duration=duration),
                  song(2, trackName="虹桥 + 12 (Live)", syncedLyrics="[00:01]现场版"),
                  song(3, albumName="Remix"), song(4, duration=duration + 25),
                  song(5, trackName="另一首歌", duration=duration), song(6, duration=None))
        result = self.service.lookup(self.track)
        self.assertEqual(result["status"], "matched")
        self.assertTrue(result["approximate"])
        self.assertEqual(result["candidates"][0]["id"], 1)
        doc = result["lyrics"]
        self.assertEqual(doc["versionId"], 1)
        self.assertFalse(doc["synced"])
        self.assertTrue(doc["autoPlain"])
        self.assertFalse(doc["manualChoice"])
        self.assertNotIn("manualPlain", doc)
        self.assertEqual({r["id"] for r in result["candidates"]}, {1, 2, 3, 4, 6})
        self.assertEqual(set(result["candidates"][0]), {"id", "source", "title", "artist", "album", "duration", "synced"})
        self.assertEqual(self.service.cached(self.track), doc)
        replay = self.service.lookup(self.track)
        self.assertEqual(replay["status"], "matched")
        self.assertEqual(replay["lyrics"], doc)
        for invalid in [True, "2", 5, 99]:
            self.assertEqual(self.service.lookup(self.track, choice=invalid)["status"], "none")
        self.assertEqual(self.service.lookup({**self.track, "id": 2}, choice=2)["status"], "none")
        chosen = self.service.lookup(self.track, choice=2)
        self.assertEqual(chosen["status"], "matched")
        self.assertTrue(chosen["lyrics"]["manualChoice"])
        self.assertTrue(chosen["lyrics"]["synced"])
        self.assertEqual(chosen["lyrics"]["lines"][0]["text"], "现场版")
        self.assertEqual(OnlineLyrics(self.home).lookup(self.track)["lyrics"], chosen["lyrics"])
        # Inconclusive results trigger one title-only pass, never a new
        # network call when the user chooses a previously offered record.
        self.assertEqual(self.https.call_count, 2)
        self.assertEqual(parse_qs(urlsplit(self.connection.request.call_args.args[1]).query),
                         {"track_name": ["虹桥 + 12"]})

    def test_timed_cover_at_four_seconds_beats_exact_duration_plain_text(self):
        duration = self.track["duration"]
        self.rows(song(1, duration=duration, syncedLyrics=None),
                  song(2, duration=duration - 4, artistName="Cover", albumName="Other"),
                  song(3, duration=duration, trackName="不同曲目"))
        result = self.service.lookup(self.track)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["versionId"], 2)
        self.assertEqual([(hit["id"], hit["synced"]) for hit in result["candidates"]], [(2, True), (1, False)])
        listing = self.service.lookup(self.track, refresh=True)
        self.assertEqual(listing["status"], "choices")
        self.assertEqual([hit["id"] for hit in listing["candidates"]], [2, 1])
        self.assertEqual(self.service.cached(self.track), result["lyrics"])

    def test_title_only_retry_finds_closer_cover_when_artist_search_is_far_off(self):
        duration = self.track["duration"]
        self.response.read.side_effect = [
            json.dumps([song(1, duration=duration + 25)]).encode(),
            json.dumps([song(2, artistName="Cover", duration=duration)]).encode(),
        ]
        result = self.service.lookup(self.track)
        queries = [parse_qs(urlsplit(call.args[1]).query) for call in self.connection.request.call_args_list]
        self.assertEqual(queries, [{"track_name": [self.track["title"]], "artist_name": [self.track["artist"]]},
                                   {"track_name": [self.track["title"]]}])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["versionId"], 2)
        self.assertEqual([hit["id"] for hit in result["candidates"]], [2, 1])

    def test_title_only_retry_finds_scrollable_cover_when_artist_has_only_text_or_a_title(self):
        for key, text in enumerate((None, "[00:01]标题"), start=1):
            with self.subTest(text=text):
                self.response.read.side_effect = [
                    json.dumps([song(1, duration=181.25, syncedLyrics=text)]).encode(),
                    json.dumps([song(2, artistName="Cover", duration=181.5)]).encode(),
                ]
                result = self.service.lookup(dict(self.track, id=key, title=f"0{key}. 虹桥 + 12"))
                self.assertEqual(result["lyrics"]["versionId"], 2)
                self.assertEqual([hit["id"] for hit in result["candidates"]], [2, 1])
                self.assertNotIn("artist_name", self.connection.request.call_args.args[1])

    def test_duration_orders_close_timelines_before_artist_and_album_tiebreakers(self):
        duration = self.track["duration"]
        self.rows(song(1, duration=duration + 2, artistName="Other", albumName="Other"),
                  song(2, duration=duration + 2, albumName="Other"),
                  song(3, duration=duration + 2),
                  song(4, duration=duration - .25, artistName="Cover", albumName="Other"))
        result = self.service.lookup(self.track)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["versionId"], 4)
        self.assertEqual([hit["id"] for hit in result["candidates"]], [4, 3, 2, 1])

    def test_close_plain_cover_beats_far_longer_timed_recording(self):
        duration = self.track["duration"]
        self.rows(song(1, duration=duration + 70, syncedLyrics=timeline()),
                  song(2, duration=duration + .25, artistName="Cover", albumName="Other", syncedLyrics=None))
        with patch("resonance.lyric_alignment.audio_features", return_value=features()) as decode:
            result = self.service.lookup(self.track)
        decode.assert_not_called()
        self.assertEqual(result["status"], "matched")
        self.assertEqual([hit["id"] for hit in result["candidates"]], [2, 1])
        self.assertEqual(result["lyrics"]["versionId"], 2)
        self.assertFalse(result["lyrics"]["synced"])
        self.assertNotIn("manualPlain", result["lyrics"])

    def test_verified_cover_can_win_over_a_closer_same_artist_recording(self):
        duration = self.track["duration"]
        self.rows(song(1, duration=duration, syncedLyrics=timeline(1.5)),
                  song(2, duration=duration + 3, artistName="Cover", albumName="Other", syncedLyrics=timeline()))
        with patch("resonance.lyric_alignment.audio_features", return_value=features()) as decode:
            result = self.service.lookup(self.track)
        decode.assert_called_once()
        self.assertEqual(result["status"], "matched")
        self.assertEqual([hit["id"] for hit in result["candidates"]], [2, 1])
        self.assertEqual(result["lyrics"]["versionId"], 2)
        self.assertTrue(result["lyrics"]["synced"])
        self.assertNotIn("autoPlain", result["lyrics"])

    def test_close_cover_retains_full_timeline_unless_audio_contradicts_it(self):
        text = "\n".join(f"[{i // 6:02}:{(i % 6) * 10:02}]测试{i}" for i in range(16))
        self.rows(song(1, duration=181, artistName="Cover", syncedLyrics=text))
        for key, (fit, keep) in enumerate((
                (TimingFit(.56, .08, 0, 16), True),
                (TimingFit(.17, -.01, 0, 16), False),
                (TimingFit(0, 0, 0, 16, audible=False), True))):
            with self.subTest(fit=fit), patch("resonance.lyric_alignment.audio_features", return_value=features()), \
                    patch("resonance.lyric_fit.timing_fit", return_value=fit):
                result = self.service.lookup(dict(self.track, id=key))
                self.assertEqual(result["status"], "matched")
                self.assertEqual(result["lyrics"]["synced"], keep)
                self.assertEqual(result["lyrics"]["lines"][-1]["start"], 150 if keep else 0)

    def test_short_ambiguous_title_uses_best_local_timing_and_keeps_other_choices(self):
        # Neither artist matches. The longer copy aligns even though its
        # duration is a worse match than the other singer's.
        target = dict(self.track, title="雨")
        self.rows(song(1, trackName="雨", artistName="甲", duration=181, syncedLyrics=timeline(1.5)),
                  song(2, trackName="雨", artistName="乙", duration=184, syncedLyrics=timeline()))
        events = []
        with patch("resonance.lyric_alignment.audio_features", return_value=features()) as decode:
            result = self.service.lookup(target, progress=events.append)
            self.assertEqual(events, ["comparing"])
            decode.assert_called_once_with(target["path"], target["duration"])
            self.assertEqual(result["status"], "matched")
            self.assertTrue(result["approximate"])
            self.assertEqual([h["id"] for h in result["candidates"]], [2, 1])
            doc = result["lyrics"]
            self.assertEqual(doc["versionId"], 2)
            self.assertTrue(doc["synced"])
            self.assertFalse(doc["manualChoice"])
            self.assertEqual(self.service.cached(target), doc)
            # Switching during the notice needs neither a new query nor a decode.
            requests = self.https.call_count
            chosen = self.service.lookup(target, choice=1, progress=events.append)["lyrics"]
            self.assertEqual(chosen["versionId"], 1)
            self.assertTrue(chosen["manualChoice"])
            self.assertEqual(OnlineLyrics(self.home).lookup(target)["lyrics"], chosen)
            self.assertEqual(self.https.call_count, requests)
            self.assertEqual(decode.call_count, 1)
            self.assertEqual(events, ["comparing"])

    def test_best_weak_timeline_selects_the_text_but_not_its_timestamps(self):
        # Neither timeline clears the trust threshold. The second has
        # stronger audio evidence despite a worse duration match.
        target = dict(self.track, title="雨")
        self.rows(song(1, trackName="雨", artistName="甲", duration=181, syncedLyrics=timeline(1)),
                  song(2, trackName="雨", artistName="乙", duration=184, syncedLyrics=timeline(2)))
        fits = [TimingFit(.35, .07, 0, 11), TimingFit(.48, .14, 0, 11)]
        with patch("resonance.lyric_alignment.audio_features", return_value=features()) as decode, \
                patch("resonance.lyric_fit.timing_fit", side_effect=fits) as compare:
            result = self.service.lookup(target)
        decode.assert_called_once()
        self.assertEqual(compare.call_count, 2)
        self.assertEqual(result["status"], "matched")
        self.assertTrue(result["approximate"])
        self.assertEqual([item["id"] for item in result["candidates"]], [2, 1])
        doc = result["lyrics"]
        self.assertEqual(doc["versionId"], 2)
        self.assertTrue(doc["autoPlain"])
        self.assertFalse(doc["synced"])
        self.assertTrue(all((row["start"], row["end"], row["words"]) == (0, 0, []) for row in doc["lines"]))
        self.assertEqual(OnlineLyrics(self.home).cached(target), doc)
        chosen = self.service.lookup(target, choice=2)["lyrics"]
        self.assertTrue(chosen["manualChoice"])
        self.assertEqual(chosen["lines"][0]["start"], _ATTACKS[0] + 2)

    def test_trusted_timeline_beats_higher_raw_scores_below_either_threshold(self):
        self.rows(*(song(i, duration=174 - i, syncedLyrics=timeline(i)) for i in range(1, 4)))
        # High coverage without contrast can come from dense percussion.
        # Only the third clears both thresholds, including coverage exactly .53.
        fits = [TimingFit(.88, .10, 0, 11), TimingFit(.52, .35, 0, 11), TimingFit(.53, .11, 0, 11)]
        with patch("resonance.lyric_alignment.audio_features", return_value=features()), \
                patch("resonance.lyric_fit.timing_fit", side_effect=fits):
            result = self.service.lookup(self.track)
        self.assertTrue(result["approximate"])
        doc = result["lyrics"]
        self.assertEqual(doc["versionId"], 3)
        self.assertTrue(doc["synced"])
        self.assertNotIn("autoPlain", doc)
        self.assertEqual(doc["lines"][0]["start"], _ATTACKS[0] + 3)

    def test_approximate_selection_deduplicates_and_bounds_comparisons(self):
        from resonance.lyric_fit import timing_fit

        rows = [song(i, duration=173, syncedLyrics=timeline(i / 2)) for i in range(1, 9)]
        rows.insert(0, song(12, duration=174, syncedLyrics=rows[0]["syncedLyrics"]))
        self.rows(*rows)
        with patch("resonance.lyric_alignment.audio_features", return_value=features()) as decode, \
                patch("resonance.lyric_fit.timing_fit", wraps=timing_fit) as fit:
            result = self.service.lookup(self.track)
            decode.assert_called_once()
            self.assertEqual(fit.call_count, 6)
            self.assertEqual([call.args[0][0]["start"] for call in fit.call_args_list],
                             [_ATTACKS[0] + i / 2 for i in range(1, 7)])
            self.assertTrue(result["approximate"])
            # ID 12 wins on metadata and duplicates ID 1. Only ID 6 has
            # a nonzero timing score, too weak to keep its timestamps.
            self.assertEqual(result["lyrics"]["versionId"], 6)
            self.assertEqual(result["candidates"][0]["id"], 6)
            self.assertTrue(result["lyrics"]["autoPlain"])
            self.assertFalse(result["lyrics"]["synced"])
            self.assertEqual(len(result["candidates"]), 9)

    def test_silent_audio_uses_best_metadata_without_trusting_its_timeline(self):
        self.rows(song(1, duration=173, syncedLyrics=timeline(1)),
                  song(2, duration=175, syncedLyrics=timeline(2)))
        with patch("resonance.lyric_alignment.audio_features", return_value=np.zeros_like(features())) as decode:
            result = self.service.lookup(self.track)
        decode.assert_called_once()
        self.assertEqual(result["status"], "matched")
        self.assertTrue(result["approximate"])
        self.assertEqual(result["lyrics"]["versionId"], 2)
        self.assertTrue(result["lyrics"]["autoPlain"])
        self.assertFalse(result["lyrics"]["synced"])

    def test_refresh_and_cancellation_do_not_install_an_automatic_version(self):
        self.rows(song(1, duration=173, syncedLyrics=timeline()))
        cancelled = threading.Event()

        def stop(*args):
            cancelled.set()
            return features()

        with patch("resonance.lyric_alignment.audio_features", side_effect=stop) as decode:
            listing = self.service.lookup(self.track, refresh=True)
            self.assertEqual(listing["status"], "choices")
            decode.assert_not_called()
            result = self.service.lookup(self.track, active=lambda: not cancelled.is_set())
            self.assertEqual(result["status"], "unavailable")
            decode.assert_called_once()
            self.assertIsNone(self.service.cached(self.track))

    def test_conflicts_and_large_duration_gaps_fall_back_to_top_metadata(self):
        self.rows(song(3, albumName="Remix", syncedLyrics=timeline()),
                  song(4, duration=310, syncedLyrics=timeline()))
        with patch("resonance.lyric_alignment.audio_features") as decode:
            result = self.service.lookup(self.track)
        decode.assert_not_called()
        self.assertEqual(result["status"], "matched")
        self.assertTrue(result["approximate"])
        self.assertEqual([item["id"] for item in result["candidates"]], [4, 3])
        self.assertEqual(result["lyrics"]["versionId"], 4)
        self.assertTrue(result["lyrics"]["autoPlain"])
        self.assertEqual(self.service.cached(self.track), result["lyrics"])

    def test_auto_retry_after_uncached_match_never_replays_manual_choices(self):
        self.rows(song(3, albumName="Remix"))
        listing = self.service.lookup(self.track, refresh=True)
        self.assertEqual(listing["status"], "choices")
        self.assertIsNone(self.service.cached(self.track))
        # Simulate a prior inconclusive automatic lookup still inside its TTL.
        path = self.service._file(self.track)
        expires, _, hits = self.service._recent[path]
        self.service._recent[path] = (expires, "choices", hits)
        with patch.object(Path, "replace", side_effect=PermissionError):
            first = self.service.lookup(self.track)
        self.assertEqual(first["status"], "matched")
        self.assertFalse(first["cached"])
        self.assertIsNone(self.service.cached(self.track))
        retry = self.service.lookup(self.track)
        self.assertEqual(retry["status"], "matched")
        self.assertTrue(retry["approximate"])
        self.assertEqual(retry["lyrics"], first["lyrics"])
        self.assertEqual(self.service.cached(self.track), retry["lyrics"])

    def test_unavailable_audio_falls_back_to_similar_metadata_and_local_alignment(self):
        self.rows(song(1, duration=170, syncedLyrics=timeline(1)),
                  song(2, duration=169.5, syncedLyrics=timeline(2)))
        with patch("resonance.lyric_alignment.audio_features", side_effect=ValueError) as decode:
            result = self.service.lookup(self.track)
            decode.assert_called_once()
        self.assertTrue(result["approximate"])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["versionId"], 1)
        self.assertTrue(result["lyrics"]["autoPlain"])
        self.assertFalse(result["lyrics"]["synced"])
        self.assertNotIn("manualPlain", result["lyrics"])

    def test_approximate_lookup_does_not_replace_an_intervening_manual_selection(self):
        self.rows(song(1, duration=173, syncedLyrics=timeline()))
        second = OnlineLyrics(self.home)
        self.assertEqual(second.lookup(self.track, refresh=True)["status"], "choices")

        def choose(*args):
            second.lookup(self.track, choice=1, plain=True)
            return features()

        with patch("resonance.lyric_alignment.audio_features", side_effect=choose):
            result = self.service.lookup(self.track)
        self.assertNotIn("approximate", result)
        self.assertTrue(result["lyrics"]["manualPlain"])
        self.assertTrue(result["lyrics"]["manualChoice"])
        self.assertEqual(result["lyrics"], second.cached(self.track))

    def test_same_artist_comparison_preserves_other_windows_manual_selection(self):
        duration = self.track["duration"]
        self.rows(song(1, duration=duration, syncedLyrics=timeline()),
                  song(2, duration=duration + 1, syncedLyrics=timeline(1.5)))
        second = OnlineLyrics(self.home)
        self.assertEqual(second.lookup(self.track, refresh=True)["status"], "choices")

        def choose_during_decode(*args):
            # ID 1 matches both duration and audio, but the user chose ID 2.
            selected = second.lookup(self.track, choice=2)["lyrics"]
            self.assertTrue(selected["manualChoice"])
            self.assertEqual(selected["versionId"], 2)
            return features()

        with patch("resonance.lyric_alignment.audio_features", side_effect=choose_during_decode) as decode:
            result = self.service.lookup(self.track)
        decode.assert_called_once()
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["lyrics"]["versionId"], 2)
        self.assertTrue(result["lyrics"]["manualChoice"])
        self.assertEqual(OnlineLyrics(self.home).cached(self.track), result["lyrics"])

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
        self.assertTrue(result["approximate"])
        self.assertTrue(result["lyrics"]["autoPlain"])
        path = self.connection.request.call_args.args[1]
        self.assertEqual(parse_qs(urlsplit(path).query), {"track_name": ["虹桥 + 12"]})

    def test_negative_cache_and_instrumental(self):
        self.rows(None, {}, song(3, syncedLyrics="[ti:标签]", plainLyrics=None))
        self.assertEqual(self.service.lookup(self.track)["status"], "none")
        self.assertEqual(self.https.call_count, 2)  # artist query, then title only
        self.assertEqual(self.service.lookup(self.track)["status"], "none")
        self.assertEqual(self.https.call_count, 2)
        self.rows(song(instrumental=True, syncedLyrics=None, plainLyrics=None))
        self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "instrumental")
        self.assertIsNone(self.service.cached(self.track))

    def test_malformed_sync_falls_back_to_plain_and_broken_cache_can_recover(self):
        self.rows(song(syncedLyrics="invalid cue", plainLyrics="文本行"))
        doc = self.service.lookup(self.track)["lyrics"]
        self.assertFalse(doc["synced"])
        self.assertEqual(doc["lines"][0]["text"], "文本行")
        self.assertEqual(self.https.call_count, 2)
        stored, = self.home.rglob("*.json")
        stored.write_bytes(b"\xff")
        self.assertIsNone(self.service.cached(self.track))
        self.assertEqual(self.service.lookup(self.track)["lyrics"], doc)
        self.assertEqual(self.https.call_count, 4)

    def test_choice_ids_are_internal_and_expire_without_any_request(self):
        with patch("resonance.online_lyrics.time.monotonic", return_value=100) as clock:
            listing = self.service.lookup(self.track, refresh=True)
            listing["candidates"][0]["id"] = 41
            self.assertEqual(self.service.lookup(self.track, choice=41)["status"], "none")
            clock.return_value = 1100
            self.assertEqual(self.service.lookup(self.track, choice=7)["status"], "none")
        self.assertEqual(self.https.call_count, 1)

    def test_distinctive_cover_uses_text_without_imposing_other_singers_timing(self):
        track = {**self.track, "title": "01. 【演示】等一封来自北岸的信", "artist": "远方Reine"}
        other = song(17, trackName="等一封来自北岸的信", artistName="海岸")
        self.rows(other)
        result = self.service.lookup(track)
        self.assertEqual(result["status"], "matched")
        doc = result["lyrics"]
        self.assertEqual(result["candidates"][0]["artist"], "海岸")
        self.assertFalse(doc["synced"])
        self.assertNotIn("manualPlain", doc)
        self.assertTrue(doc["autoPlain"])
        self.assertFalse(doc["manualChoice"])
        self.assertEqual(doc["lines"][0]["start"], 0)
        self.assertTrue(result["candidates"][0]["synced"])
        self.assertEqual(self.service.cached(track), doc)
        self.rows(other, {**other, "id": 19, "artistName": "远方", "syncedLyrics": "[00:07]新版本\n[00:10]下一句"})
        refreshed = self.service.lookup(track, refresh=True)
        self.assertEqual(refreshed["status"], "choices")
        self.assertEqual(refreshed["candidates"][0]["id"], 19)
        self.assertEqual(self.service.cached(track), doc)
        self.assertEqual(self.service.lookup(track, choice=19)["lyrics"]["lines"][0]["start"], 7)

    def test_broad_search_applies_live_or_ambiguous_title_as_text_until_manual_choice(self):
        for title, name in [("雨", "雨"), ("等一封来自北岸的信", "等一封来自北岸的信 (Live)")]:
            self.rows(song(18, trackName=name, artistName="其它表演者"))
            track = {**self.track, "title": title}
            result = self.service.lookup(track)
            self.assertEqual(result["status"], "matched")
            self.assertTrue(result["approximate"])
            self.assertEqual(result["candidates"][0]["source"], "LRCLIB")
            self.assertEqual(result["lyrics"]["versionId"], 18)
            self.assertTrue(result["lyrics"]["autoPlain"])
            self.assertFalse(result["lyrics"]["synced"])
            self.assertEqual(self.service.cached(track), result["lyrics"])
            self.assertTrue(self.service.lookup(track, choice=18)["lyrics"]["synced"])

    def test_unreliable_timing_is_stripped_until_user_selects_the_version(self):
        self.rows(song(duration=175, syncedLyrics="[00:01]<00:01>示<00:02>例\n[00:04]测试乙"))
        doc = self.service.lookup(self.track)["lyrics"]
        self.assertFalse(doc["synced"])
        self.assertNotIn("manualPlain", doc)
        self.assertEqual([row["text"] for row in doc["lines"]], ["示例", "测试乙"])
        for row in doc["lines"]:
            self.assertEqual((row["start"], row["end"], row["words"]), (0, 0, []))
        self.assertEqual(OnlineLyrics(self.home).cached(self.track), doc)
        chosen = self.service.lookup(self.track, choice=7)["lyrics"]
        self.assertTrue(chosen["synced"])
        self.assertTrue(chosen["manualChoice"])
        self.assertTrue(chosen["lines"][0]["words"])
        self.assertEqual(OnlineLyrics(self.home).cached(self.track), chosen)
        manual = self.service.lookup(self.track, choice=7, plain=True)["lyrics"]
        self.assertTrue(manual["manualPlain"])
        self.assertEqual(OnlineLyrics(self.home).cached(self.track), manual)

    def test_plain_in_sync_field_keeps_the_full_text(self):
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

    def test_existing_json_cache_without_selection_evidence_keeps_original_timing(self):
        path = self.service._file(self.track)
        path.parent.mkdir()
        original = json.dumps(dict(text="[00:01.23]测试", source="LRCLIB", plain=False, versionId=21))
        path.write_text(original, encoding="utf-8")
        doc = self.service.lookup(self.track)["lyrics"]
        self.assertTrue(doc["synced"])
        self.assertEqual(doc["lines"][0]["start"], 1.23)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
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


class RematchTests(unittest.TestCase):
    """Automatic repairs use the same fixed providers, never live requests."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.service = OnlineLyrics(self.home)
        self.track = dict(id=1, title="虹桥 + 12", artist="North & Test", album="纸上坐标", duration=180)
        self.path = self.service._file(self.track)

        def stub(name, **kwargs):
            mock = patch("resonance.online_lyrics." + name, **kwargs)
            self.addCleanup(mock.stop)
            return mock.start()

        stub("HTTPSConnection", side_effect=AssertionError)
        stub("time.sleep")
        self.first = stub("_netease_search", return_value=[song(1), song(2), song(3)])
        self.second = stub("_search", return_value=[song(4, syncedLyrics="[00:04]示例")])
        self.details = stub("_netease_lyrics", side_effect=lambda n: f"[00:{n:02}]示例\n[01:00]下一句")

    def rematch(self, previous, accept=lambda doc: True, active=lambda: True, **kwargs):
        return self.service.rematch(self.track, previous, accept, active, **kwargs)

    def test_netease_continues_to_title_search_after_same_artist_returns_only_text(self):
        self.first.side_effect = [[song(1)], [song(1), song(2, duration=180.4, artistName="Cover")]]
        self.details.side_effect = ["整句文本", "[00:01]示例\n[01:00]下一句"]
        self.second.return_value = []
        result = self.service.lookup(self.track)
        self.assertEqual(result["lyrics"]["versionId"], -2)
        self.assertEqual([call.args[0] for call in self.details.call_args_list], [1, 2])
        self.assertEqual(self.first.call_args.args, ("虹桥 + 12",))

    def test_first_verified_timeline_wins_without_repeating_search_or_earlier_ids(self):
        old = self.service.lookup(self.track)["lyrics"]
        self.assertIs(old["manualChoice"], False)
        checked = []

        def accept(doc):
            self.assertEqual(self.service.cached(self.track), old)
            self.assertIs(doc["synced"], True)
            checked.append(doc["versionId"])
            return doc["versionId"] == 4

        new = self.rematch(old, accept, skip_ids=[-2])
        self.assertEqual(checked, [-3, 4])
        self.assertEqual(new["versionId"], 4)
        self.assertIs(new["manualChoice"], False)
        self.assertEqual(OnlineLyrics(self.home).cached(self.track), new)
        self.first.assert_called_once()
        self.second.assert_called_once()
        self.assertEqual([call.args[0] for call in self.details.call_args_list], [1, 3])
        self.assertIsNone(self.rematch(old))  # stale analysis must not overwrite the new version

    def test_manual_selection_of_same_id_during_check_wins_even_after_restart(self):
        old = self.service.lookup(self.track)["lyrics"]

        def user_picks_old(doc):
            selected = self.service.lookup(self.track, choice=old["versionId"])["lyrics"]
            self.assertTrue(selected["manualChoice"])
            return True

        self.assertIsNone(self.rematch(old, user_picks_old))
        self.service = OnlineLyrics(self.home)
        stored = self.service.cached(self.track)
        self.assertEqual(stored["versionId"], old["versionId"])
        self.assertTrue(stored["manualChoice"])
        self.assertIsNone(self.rematch(stored))
        self.assertIsNone(self.rematch(old))
        self.first.assert_called_once()
        self.second.assert_not_called()

    def test_legacy_synced_version_eligible_but_plain_and_corrections_protected(self):
        self.path.parent.mkdir()
        original = dict(source="LRCLIB", versionId=7, text="测试", plain=False)
        self.path.write_text(json.dumps(original), encoding="utf-8")
        self.assertIsNone(self.rematch(self.service.cached(self.track)))
        original["text"] = "[00:10]示例"
        self.path.write_text(json.dumps(original), encoding="utf-8")
        old = self.service.cached(self.track)
        for flag in ("manualPlain", "timedLocally", "offset", "manualChoice"):
            self.assertIsNone(self.rematch(dict(old, **{flag: True})))
        self.first.assert_not_called()
        self.assertEqual(self.rematch(old)["versionId"], -1)
        self.second.assert_not_called()
        self.details.assert_called_once_with(1)

    def test_auto_plain_can_be_repaired_if_local_timing_fails(self):
        self.details.side_effect = lambda n: "测试" if n == 1 else f"[00:0{n}]示例"
        self.first.return_value = [song(1)]
        self.second.return_value = []
        old = self.service.lookup(self.track)["lyrics"]
        self.assertFalse(old["synced"])
        self.assertFalse(old["manualChoice"])
        self.first.return_value = [song(1), song(2)]
        # Both artist and title queries were cached during the initial lookup.
        with patch("resonance.online_lyrics.time.monotonic", return_value=time.monotonic() + 901):
            self.assertEqual(self.rematch(old)["versionId"], -2)

    def test_only_distinct_valid_synced_alternatives_are_checked_and_failure_is_throttled(self):
        old = self.service.lookup(self.track)["lyrics"]
        contents = self.path.read_bytes()
        self.details.side_effect = lambda n: "[00:01]重复时间\n[01:00]下一句" if n == 2 else "[00:03]测试"
        self.second.return_value = [
            song(1, syncedLyrics="[00:03]另一来源"), song(2, syncedLyrics="普通文本"),
            song(3, syncedLyrics="[05:00]越界"), song(4, syncedLyrics="[00:04]示例"),
            song(5, trackName="虹桥 + 12 (Live)"), song(6, duration=175),
        ]
        checked = []
        self.assertIsNone(self.rematch(old, lambda doc: checked.append(doc["versionId"])))
        self.assertEqual(checked, [-3, 4])
        self.assertIsNone(self.rematch(old))
        self.first.assert_called_once()
        self.second.assert_called_once()
        self.assertEqual(self.path.read_bytes(), contents)

    def test_cancelled_or_failed_check_preserves_previous_cache(self):
        old = self.service.lookup(self.track)["lyrics"]
        active = threading.Event()
        active.set()

        def cancel(doc):
            active.clear()
            return True

        self.assertIsNone(self.rematch(old, cancel, active.is_set))
        self.assertEqual(self.service.cached(self.track), old)
        self.second.assert_not_called()
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertIsNone(self.rematch(old))
        self.assertEqual(self.service.cached(self.track), old)

    def test_rate_limit_and_timeout_never_evict_previous_match(self):
        old = self.service.lookup(self.track)["lyrics"]
        self.details.side_effect = _Limited(70)
        self.second.side_effect = TimeoutError
        self.assertIsNone(self.rematch(old))
        self.assertEqual(self.service.cached(self.track), old)
        self.assertEqual(self.details.call_count, 2)
        self.second.assert_called_once()
        self.service.lookup(dict(self.track, id=2), refresh=True)
        self.first.assert_called_once()  # rate limit also applies to regular searches

    def test_requests_are_bounded_and_both_sources_are_considered(self):
        self.first.return_value = [song(i) for i in range(1, 25)]
        self.second.return_value = [song(i, syncedLyrics=f"[00:{i:02}]示例") for i in range(31, 49)]
        old = self.service.lookup(self.track)["lyrics"]
        checked = []
        self.assertIsNone(self.rematch(old, lambda doc: checked.append(doc["versionId"])))
        self.assertEqual(checked, [-2, -3, -4, 31, 32, 33])
        self.assertEqual(self.details.call_count, 4)
