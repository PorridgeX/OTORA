"""Offline timing edits through the desktop bridge and a disposable player profile."""

import json
import unittest
import wave
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import ANY, patch

import numpy as np

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.lyric_cache import read_timings, write_timings
from resonance.player import Player

_LINES = ["红砖塔", "风铃", "夜灯"]
_PLAIN = "\n".join(_LINES)
_TIMED = "[00:01]红砖塔\n[00:05]风铃\n[00:09]夜灯"


class LyricTimingTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(TemporaryDirectory()))
        folder = self.home / "clips"
        folder.mkdir()
        for name in ("a.wav", "b.wav"):
            with wave.open(str(folder / name), "wb") as output:
                output.setparams((1, 2, 8000, 0, "NONE", ""))
                output.writeframes(bytes(16000 * 12))
        library = Library(str(self.home))
        library.scan([folder])
        self.current, self.other = library.query_ids()
        self.track = library.get(self.current)
        self.wav = Path(self.track["path"])
        self.txt = self.wav.with_suffix(".txt")
        stack.enter_context(patch.object(Player, "_run", lambda player: None))
        engine = stack.enter_context(patch("resonance.player.Engine")).return_value
        engine.status.return_value = {
            "playing": False,
            "ended": False,
            "position": 0,
            "transitions": 0,
        }
        network = stack.enter_context(
            patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError)
        )
        stack.callback(network.assert_not_called)
        self.audio = stack.enter_context(
            patch("resonance.lyric_alignment.align_audio", return_value=[2, 4, 8])
        )
        self.api = DesktopAPI(self.home, media=False)
        stack.callback(lambda: self.api._player.close())

    def reopen(self):
        self.api._player.close()
        self.api = DesktopAPI(self.home, media=False)

    def lyrics(self, **params):
        return self.api._call("lyrics", {"id": self.current, **params})

    def edit(self, action, key, **params):
        return self.api._call(
            "lyricTiming", {"id": self.current, "action": action, "key": key, **params}
        )

    def cache(self, text, version=17):
        path = self.api._online._file(self.track)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"source": "LRCLIB", "text": text, "versionId": version}
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def word_overlay(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        starts = [2, 4, 8]
        words = [[{"text": text, "start": t, "end": t + .5}] for text, t in zip(_LINES, starts)]
        return self.lyrics()["analysisKey"], {"starts": starts, "words": words, "offset": 0}

    def test_pure_listening_releases_saved_words_and_restores_without_analysis(self):
        key, entry = self.word_overlay()
        timing = self.api._timing
        timing._remember(key, entry, persist=True)
        original = self.lyrics()
        for _ in range(2):  # Cover both a new estimate and a disk cache hit.
            self.assertIn(key, timing.results)
            self.api._call("config", {"pureListening": True})
            quiet = self.lyrics()
            self.assertEqual([row["start"] for row in quiet["lines"]], entry["starts"])
            self.assertNotIn("estimatedWords", quiet["lines"][0])
            self.assertNotIn(key, timing.results)
            self.api._call("config", {"pureListening": False})
            self.assertEqual(self.lyrics(), original)
        self.audio.assert_not_called()

    def test_pure_listening_keeps_unsaved_estimates_on_disk_failure(self):
        key, entry = self.word_overlay()
        with patch("resonance.lyric_cache.NamedTemporaryFile", side_effect=PermissionError):
            self.api._timing._remember(key, entry, persist=True)
        self.api._call("config", {"pureListening": True})
        self.assertEqual([row["start"] for row in self.lyrics()["lines"]], entry["starts"])
        self.api._call("config", {"pureListening": False})
        self.assertEqual([row["estimatedWords"] for row in self.lyrics()["lines"]], entry["words"])

    def test_pure_listening_keeps_line_only_estimates_and_active_rematch_cooldowns(self):
        key, entry = self.word_overlay()
        timing = self.api._timing
        timing._remember(key, {"starts": entry["starts"], "lineCount": 3, "offset": 0}, persist=True)
        timing._remember("other", dict(entry, retryAfter=float("inf")), from_disk=True)
        self.api._call("config", {"pureListening": True})
        self.assertIn(key, timing.results)
        self.assertIn("retryAfter", timing.results["other"])
        self.assertEqual([row["start"] for row in self.lyrics()["lines"]], entry["starts"])

    def test_switch_during_overlay_io_cannot_refill_pure_listening_cache(self):
        key, entry = self.word_overlay()
        timing = self.api._timing

        def switch_during_write(*args):
            self.api._call("config", {"pureListening": True})
            return write_timings(*args)

        with patch("resonance.lyric_timing.write_timings", side_effect=switch_during_write):
            timing._remember(key, entry, persist=True)
        self.assertNotIn(key, timing.results)
        self.api._call("config", {"pureListening": False})

        def switch_during_read(*args, **kwargs):
            self.api._call("config", {"pureListening": True})
            return read_timings(*args, **kwargs)

        with patch("resonance.lyric_timing.read_timings", side_effect=switch_during_read):
            self.lyrics()
        self.assertNotIn(key, timing.results)
        self.reopen()
        self.assertTrue(self.api._player.settings["pureListening"])
        self.api._timing._remember(key, entry, from_disk=True)
        self.assertNotIn(key, self.api._timing.results)

    def test_pure_listening_save_moves_phrases_without_changing_per_song_word_opt_in(self):
        self.wav.with_suffix(".lrc").write_text(_TIMED, encoding="utf-8")
        self.api._call("config", {"audioWordTiming": False})
        key = self.lyrics()["timingKey"]
        self.edit("save", key, starts=[1, 5, 9], forceWords=True)
        self.api._call("config", {"pureListening": True})
        self.assertNotIn("forceWords", self.lyrics())
        self.edit("save", key, starts=[1, 5.1, 9], forceWords=False)
        self.assertNotIn("analysisKey", self.lyrics())
        self.api._call("config", {"pureListening": False})
        restored = self.lyrics()
        self.assertTrue(restored.get("forceWords"))
        self.assertIn("analysisKey", restored)
        self.assertEqual(restored["lines"][1]["start"], 5.1)
        self.assertFalse(self.api._player.settings["audioWordTiming"])

    def test_automatic_application_is_optional_and_manual_edits_win(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        self.api._call("config", {"audioWordTiming": False})
        self.api._call("note", {"id": self.current, "offset": 0.3})
        pending = self.lyrics()
        revision = self.api._lyric_revision
        result = self.edit("auto", pending["analysisKey"])
        self.assertGreater(self.api._lyric_revision, revision)
        self.assertTrue(result["autoAligned"])
        self.assertEqual(result["offset"], 0.3)
        self.assertEqual([line["start"] for line in result["lines"]], [2, 4, 8])
        self.assertNotIn("analysisKey", result)
        self.assertEqual(self.lyrics(), result)
        self.api._call("config", {"autoAlignLyrics": False})
        self.assertFalse(self.lyrics()["synced"])
        self.assertNotIn("analysisKey", self.lyrics())
        self.api._call("config", {"autoAlignLyrics": True})
        self.assertEqual(self.lyrics(), result)
        self.audio.assert_called_once()
        self.edit("save", result["timingKey"], starts=[1, 5, 9])
        self.api._call("config", {"autoAlignLyrics": False})
        self.assertEqual([line["start"] for line in self.lyrics()["lines"]], [1, 5, 9])
        self.assertNotIn("autoAligned", self.lyrics())

    def test_mixed_native_and_estimated_words_use_independent_preferences(self):
        self.wav.with_suffix(".lrc").write_text(
            "[00:01]<00:01>红砖<00:03>塔\n[00:05]风铃\n[00:09]夜灯", encoding="utf-8"
        )
        self.api._call("config", {"autoAlignLyrics": False})
        doc = self.lyrics()
        native = doc["lines"][0]
        self.assertTrue(native["words"])
        self.assertTrue(doc["timingKey"])
        self.assertTrue(doc["sourceSynced"])
        words = [{"text": "风", "start": 5.3, "end": 5.7}, {"text": "铃", "start": 6.1, "end": 7}]
        with patch("resonance.lyric_words.align_words", return_value=[[], words, []]) as align:
            result = self.edit("auto", doc["analysisKey"])
            self.assertEqual(result["lines"][0], native)
            self.assertEqual(result["lines"][1]["estimatedWords"], words)
            self.assertEqual(result["lines"][2], doc["lines"][2])
            self.api._call("config", {"audioWordTiming": False})
            self.assertEqual(self.lyrics()["lines"], doc["lines"])
            self.api._call("config", {"audioWordTiming": True})
            self.assertEqual(self.lyrics(), result)
            align.assert_called_once()
        self.audio.assert_not_called()

    def test_automatic_failure_and_explicit_text_only_remain_plain(self):
        path = self.cache(_PLAIN)
        self.audio.side_effect = ValueError("没有清晰起音")
        result = self.edit("auto", self.lyrics()["analysisKey"])
        self.assertFalse(result["synced"])
        self.assertTrue(result["alignmentFailed"])
        self.assertNotIn("analysisKey", result)
        data = {"source": "LRCLIB", "text": _TIMED, "versionId": 18, "plain": True}
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(self.lyrics()["manualPlain"])
        self.assertNotIn("analysisKey", self.lyrics())

    def test_stale_automatic_requests_follow_new_version_or_track(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        key = self.lyrics()["analysisKey"]
        self.txt.write_text(_PLAIN + "\n另一行", encoding="utf-8")
        new = self.edit("auto", key)
        self.assertNotEqual(new["analysisKey"], key)
        self.api._call("start", {"id": self.other})
        self.assertIsNone(self.edit("auto", new["analysisKey"]))
        self.audio.assert_not_called()

    def test_manual_change_during_analysis_is_preserved(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        doc = self.lyrics()

        def edit_during_decode(*args, **kwargs):
            self.edit("save", doc["timingKey"], starts=[1, 5, 9])
            return [2, 4, 8]

        self.audio.side_effect = edit_during_decode
        result = self.edit("auto", doc["analysisKey"])
        self.assertEqual([line["start"] for line in result["lines"]], [1, 5, 9])
        self.assertNotIn("autoAligned", result)

    def test_shared_audio_decode_and_changed_timing_invalidation(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        doc = self.lyrics()

        def find_lines(*args, features, active):
            self.assertTrue(active())
            features()
            return [2, 4, 8]

        self.audio.side_effect = find_lines
        with patch("resonance.lyric_alignment.audio_features") as decode, \
                patch("resonance.lyric_words.align_words", return_value=[[], [], []]):
            self.edit("auto", doc["analysisKey"])
            self.assertNotIn("analysisKey", self.lyrics())
            decode.assert_called_once()
        self.edit("save", doc["timingKey"], starts=[1, 4, 9])
        key = self.lyrics()["analysisKey"]
        self.edit("save", doc["timingKey"], starts=[1, 4.5, 9])
        self.assertNotEqual(self.lyrics()["analysisKey"], key)

    def test_word_estimates_follow_saved_lines_and_calibrated_clock(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        self.edit("save", self.lyrics()["timingKey"], starts=[1.5, 5.7, 9])
        self.api._call("note", {"id": self.current, "offset": 0.25})
        with patch("resonance.lyric_words.align_words", return_value=[[], [], []]) as words:
            result = self.edit("auto", self.lyrics()["analysisKey"])
        self.audio.assert_not_called()
        self.assertEqual([r["start"] for r in words.call_args.args[0]], [1.5, 5.7, 9])
        self.assertEqual(words.call_args.kwargs["offset"], 0.25)
        self.assertNotIn("rematchKey", result)
        self.assertNotIn("analysisKey", result)
        self.api._call("note", {"id": self.current, "offset": 0.15})
        self.assertIn("analysisKey", self.lyrics())

    def test_rematch_only_when_automatic_unedited_and_online(self):
        text = "\n".join(f"[00:{i:02}]测试行{i}" for i in range(1, 15))
        cache = self.cache(text)
        doc = self.edit("auto", self.lyrics()["analysisKey"])
        key = doc["rematchKey"]
        with patch.object(self.api._online, "rematch", return_value=None) as search:
            self.api._call("note", {"id": self.current, "offset": 0.1})
            self.assertIsNone(self.edit("rematch", key))
            self.api._call("note", {"id": self.current, "offset": 0})
            self.api._call("config", {"onlineLyrics": False})
            self.assertIsNone(self.edit("rematch", key))
            self.api._call("config", {"onlineLyrics": True})
            payload = json.loads(cache.read_text(encoding="utf-8"))
            payload["manualChoice"] = True
            cache.write_text(json.dumps(payload), encoding="utf-8")
            self.assertIsNone(self.edit("rematch", key))
            search.assert_not_called()
            self.cache(text)
            self.assertIsNone(self.edit("rematch", key))
            search.assert_called_once()
        self.assertNotIn("rematchKey", self.lyrics())
        self.assertEqual(self.lyrics()["versionId"], 17)

    def test_rematch_rejects_the_first_candidate_and_verifies_the_next(self):
        from resonance.online_lyrics import _Hit, _parse

        starts = [0.2 + i * 1.5 for i in range(8)]
        bands = np.zeros((600, 32))
        for start in starts:
            frame = round(start * 50)
            bands[frame:frame + 15, 4] = 1

        def timed(delay):
            return "\n".join(f"[00:{s + delay:05.2f}]测试行" for s in starts)

        self.cache(timed(2.5))
        tried = []

        def candidates(*args):
            for version, delay in [(18, 0.6), (19, 0), (20, 0.1)]:
                tried.append(version)
                text = timed(delay)
                yield _Hit({"source": "LRCLIB", "id": version}, text, (3,)), _parse(text, 12, "LRCLIB")

        with (
            patch("resonance.lyric_alignment.audio_features", return_value=bands),
            patch.object(self.api._online, "_alternatives", side_effect=candidates),
        ):
            old = self.edit("auto", self.lyrics()["analysisKey"])
            updated = self.edit("rematch", old["rematchKey"])
            self.assertEqual(tried, [18, 19])
            self.assertEqual(updated["versionId"], 19)
            verified = self.edit("auto", updated["analysisKey"])
            self.assertNotIn("rematchKey", verified)
            self.assertEqual(self.lyrics()["versionId"], 19)

    def test_saving_during_a_rematch_cancels_the_replacement(self):
        self.cache("\n".join(f"[00:{i:02}]测试行{i}" for i in range(1, 15)))
        doc = self.edit("auto", self.lyrics()["analysisKey"])
        starts = [i * 0.75 for i in range(14)]

        def pending_search(track, previous, accept, active):
            self.assertTrue(active())
            self.edit("save", doc["timingKey"], starts=starts)
            self.assertFalse(active())

        with patch.object(self.api._online, "rematch", side_effect=pending_search) as search:
            self.assertIsNone(self.edit("rematch", doc["rematchKey"]))
            search.assert_called_once()
        saved = self.lyrics()
        self.assertNotIn("rematchKey", saved)
        self.assertEqual([row["start"] for row in saved["lines"]], starts)

    def test_cross_track_word_preview_is_discarded(self):
        self.wav.with_suffix(".lrc").write_text(_TIMED, encoding="utf-8")
        doc = self.lyrics()

        def change_track(*args, active):
            self.api._call("start", {"id": self.other})
            self.assertFalse(active())
            return [[], [], []]

        with patch("resonance.lyric_words.align_words", side_effect=change_track), self.assertRaises(ValueError):
            self.edit("words", doc["timingKey"], starts=[2, 6, 10])
        self.assertEqual(self.lyrics(), doc)

    def test_save_restart_reset_preserve_originals_and_translations(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        translation = self.wav.with_suffix(".en.txt")
        translation.write_text("Brick tower\nChimes\nLamp", encoding="utf-8")
        files = self.wav, self.txt, translation
        originals = [file.read_bytes() for file in files]
        plain = self.lyrics()
        self.assertFalse(plain["synced"])
        self.assertEqual(
            [row["translations"] for row in plain["lines"]],
            [["Brick tower"], ["Chimes"], ["Lamp"]],
        )
        self.api._call("note", {"id": self.current, "offset": 0.3})
        self.edit("save", plain["timingKey"], starts=[1.23456, 4, 8])
        self.reopen()
        saved = self.lyrics()
        self.assertTrue(saved["synced"])
        self.assertTrue(saved["timedLocally"])
        self.assertNotIn("offset", saved)
        expected = [
            {**row, "start": start, "end": end}
            for row, start, end in zip(plain["lines"], [1.235, 4, 8], [4, 8, 12])
        ]
        self.assertEqual(saved["lines"], expected)
        self.assertEqual([file.read_bytes() for file in files], originals)
        self.edit("reset", saved["timingKey"])
        self.reopen()
        restored = self.lyrics()
        self.assertTrue(restored["manualPlain"])
        self.assertNotIn("analysisKey", restored)
        self.assertEqual(restored["lines"], plain["lines"])
        self.assertEqual([file.read_bytes() for file in files], originals)

    def test_empty_sources_and_stale_keys_cannot_be_retimed(self):
        for text in ("", _TIMED):
            self.wav.with_suffix(".lrc").write_text(text, encoding="utf-8")
            self.assertEqual(bool(self.lyrics().get("timingKey")), bool(text))
            for action in ("estimate", "words", "save", "reset"):
                with (
                    self.subTest(action=action, text=text),
                    self.assertRaises(ValueError),
                ):
                    self.edit(action, "stale", starts=[0, 3, 7])
        self.audio.assert_not_called()

    def test_synced_cache_can_be_retimed_and_restored_without_reusing_its_own_starts(self):
        cache = self.cache(_TIMED.replace("[00:05]", "[00:03]\n[00:05]"))
        original = cache.read_bytes()
        self.api._call("config", {"audioWordTiming": False, "onlineLyrics": False})
        doc = self.lyrics()
        key = doc["timingKey"]
        self.assertTrue(doc["sourceSynced"])
        self.assertNotIn("analysisKey", doc)
        estimate = self.edit("estimate", key)
        self.assertEqual(estimate, {"method": "audio", "starts": [2, 4, 8]})
        self.assertEqual(self.lyrics(), doc)
        self.edit("save", key, starts=[1.5, 5, 10])
        self.reopen()
        edited = self.lyrics()
        self.assertTrue(edited["timedLocally"])
        self.assertTrue(edited["sourceSynced"])
        self.assertEqual(edited["timingKey"], key)
        self.assertEqual([(r["start"], r["end"]) for r in edited["lines"]], [(1.5, 3.5), (5, 10), (10, 12)])
        self.api._call("config", {"onlineLyrics": True})
        self.assertNotIn("analysisKey", self.lyrics())
        self.assertNotIn("rematchKey", self.lyrics())
        self.api._call("config", {"onlineLyrics": False})
        self.edit("reset", key)
        self.assertEqual(self.lyrics(), doc)
        self.assertEqual(original, cache.read_bytes())

    def test_missing_word_ends_keep_old_calibrations_and_only_compress_sung_time(self):
        from resonance.lyric_timing import _key
        from resonance.lyrics import load_lyrics

        text = "[00:01]<00:01>红<00:01.4>砖<00:01.8>塔\n[00:08]<00:08>风<00:08.5>铃"
        self.wav.with_suffix(".lrc").write_text(text, encoding="utf-8")
        legacy = load_lyrics(str(self.wav), None, 12)
        for row in legacy["lines"]:
            row.pop("inferredWordEnd", None)
            row["words"][-1]["end"] = row["end"]
        key = _key(self.track, legacy, None)
        self.assertEqual(self.lyrics()["timingKey"], key)
        self.edit("save", key, starts=[2, 5])
        first, second = self.lyrics()["lines"]
        self.assertEqual([word["start"] for word in first["words"]], [2, 2.4, 2.8])
        self.assertLess(first["words"][-1]["end"], 3.5)
        self.assertEqual(second["start"], 5)

    def test_only_missing_native_release_follows_sustained_audio_across_restart(self):
        text = "[00:01]<00:01>甲<00:01.30>乙\n[00:08]<00:08>丙<00:08.50>丁<00:09>"
        self.wav.with_suffix(".lrc").write_text(text, encoding="utf-8")
        doc = self.lyrics()
        bands = np.zeros((600, 32), dtype=np.float32)
        bands[65:285, 4] = 1
        bands[425:550, 4] = 1
        with patch("resonance.lyric_alignment.audio_features", return_value=bands) as decode:
            result = self.edit("auto", doc["analysisKey"])
            self.reopen()
            self.assertEqual(self.lyrics(), result)
            decode.assert_called_once()
        first, second = result["lines"]
        self.assertEqual(result["timingKey"], doc["timingKey"])
        self.assertEqual(first["words"][-1]["start"], 1.3)
        self.assertAlmostEqual(first["words"][-1]["end"], 5.7, delta=.05)
        self.assertEqual(second, doc["lines"][1])
        self.assertEqual(second["words"][-1]["end"], 9)

    def test_native_times_move_and_compress_only_to_fit_the_next_cue(self):
        path = self.wav.with_suffix(".lrc")
        text = "[00:01]<00:01>红砖<00:03>塔<00:04>\n[00:01]Tower\n[00:05]<00:05>风<00:06>铃<00:07>"
        path.write_text(text, encoding="utf-8")
        doc = self.lyrics()
        self.assertNotIn("analysisKey", doc)
        key = doc["timingKey"]
        starts = [3, 4.5]
        with patch("resonance.lyric_alignment.audio_features") as decode:
            preview = self.edit("words", key, starts=starts)
            self.assertEqual(self.lyrics(), doc)
            self.edit("save", key, starts=starts)
            first, second = self.lyrics()["lines"]
            self.assertEqual(first["translations"], ["Tower"])
            self.assertEqual(first["words"], [
                {"text": "红砖", "start": 3, "end": 4}, {"text": "塔", "start": 4, "end": 4.5}
            ])
            self.assertEqual(second["words"], [
                {"text": "风", "start": 4.5, "end": 5.5}, {"text": "铃", "start": 5.5, "end": 6.5}
            ])
            self.assertEqual(preview["words"], [first["words"], second["words"]])
            decode.assert_not_called()
        for before, after in (("00:01", "00:00"), ("00:03", "00:02"), ("00:07", "00:08")):
            path.write_text(text.replace(before, after), encoding="utf-8")
            self.assertNotEqual(self.lyrics()["timingKey"], key)
            self.assertNotIn("timedLocally", self.lyrics())
            with self.assertRaises(ValueError):
                self.edit("save", key, starts=starts)
        path.write_text(text, encoding="utf-8")
        self.edit("reset", key)
        self.assertEqual(self.lyrics(), doc)

    def test_word_preview_uses_draft_clock_and_forces_estimates_only_for_saved_version(self):
        self.wav.with_suffix(".lrc").write_text(
            "[00:01]<00:01>红砖<00:03>塔\n[00:05]风铃\n[00:09]夜灯", encoding="utf-8"
        )
        self.api._call("config", {"audioWordTiming": False})
        self.api._call("note", {"id": self.current, "offset": 0.5})
        doc = self.lyrics()
        key = doc["timingKey"]
        starts = [0.5, 4, 8]
        tokens = [{"text": "风", "start": 4.1, "end": 4.4}, {"text": "铃", "start": 5, "end": 5.8}]
        with patch("resonance.lyric_words.align_words", return_value=[[], tokens, []]) as align:
            preview = self.edit("words", key, starts=starts)
            self.assertEqual([r["start"] for r in align.call_args.args[0]], starts)
            self.assertEqual(align.call_args.kwargs.get("offset", 0), 0)
            self.assertEqual(self.lyrics(), doc)
            self.edit("save", key, starts=starts, forceWords=True)
            saved = self.lyrics()
            self.assertTrue(saved["forceWords"])
            self.assertNotIn("offset", saved)
            self.assertNotIn("analysisKey", saved)
            self.assertEqual(preview["words"], [saved["lines"][0]["words"], tokens, []])
            self.assertEqual(saved["lines"][1]["estimatedWords"], tokens)
            align.assert_called_once()
            self.reopen()
            self.assertEqual(self.lyrics(), saved)
            align.assert_called_once()
        self.assertFalse(self.api._player.settings["audioWordTiming"])
        self.edit("reset", key)
        self.assertNotIn("forceWords", self.lyrics())
        self.assertNotIn("analysisKey", self.lyrics())
        self.assertEqual(self.lyrics()["lines"], doc["lines"])

    def test_original_outliers_do_not_block_other_lines_or_word_preview(self):
        self.txt.write_text("[00:00]制作：甲\n[00:04]纸桥\n[00:09]风铃\n[00:14]录音：乙", encoding="utf-8")
        self.api._call("note", {"id": self.current, "offset": 1.5})
        key = self.lyrics()["timingKey"]
        starts = [-1.5, 2.75, 7.5, 12.5]
        with patch("resonance.lyric_alignment.audio_features", return_value=np.zeros((600, 32))):
            preview = self.edit("words", key, starts=starts)
        self.assertEqual(len(preview["words"]), 4)
        for invalid in ([-1.6, 2.75, 7.5, 12.5], [-1.5, 2.75, 7.5, 13]):
            with self.assertRaises(ValueError):
                self.edit("save", key, starts=invalid)
        self.edit("save", key, starts=starts)
        self.reopen()
        saved = self.lyrics()
        self.assertEqual([line["start"] for line in saved["lines"]], starts)
        self.assertTrue(all(line["end"] > line["start"] for line in saved["lines"]))
        self.assertNotIn("offset", saved)
        self.edit("reset", key)
        self.assertEqual([line["start"] for line in self.lyrics()["lines"]], [0, 4, 9, 14])

    def test_preview_rejects_missing_or_duplicate_cues_before_decoding(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        doc = self.lyrics()
        with patch("resonance.lyric_alignment.audio_features") as decode:
            for times in ([1, None, 7], [2, 2, 8], [1, 5], [1, 2, 12]):
                with self.assertRaises(ValueError):
                    self.edit("words", doc["timingKey"], starts=times)
            decode.assert_not_called()
        self.assertEqual(self.lyrics(), doc)

    def test_reject_invalid_times_without_overwriting_previous_save(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        key = self.lyrics()["timingKey"]
        self.edit("save", key, starts=[0, 3, 7])
        saved = self.lyrics()
        for starts in (
            None,
            [1, 2],
            [1, 2, 3, 4],
            [-1, 2, 3],
            [0, 3, 3],
            [0, 2.0002, 2.0001],
            [0, 1, 1.0001],
            [0, 4, 12],
            [1, 2, 11.9999],
            [1, 2, float("nan")],
            [1, 2, float("inf")],
            [True, 2, 3],
            ["0", 2, 3],
        ):
            with self.subTest(starts=starts), self.assertRaises(ValueError):
                self.edit("save", key, starts=starts)
        self.assertEqual(self.lyrics(), saved)

    def test_saving_does_not_clear_a_new_offset_changed_during_write(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        key = self.lyrics()["timingKey"]
        edit = self.api._timing.edit

        def concurrent_edit(*args):
            result = edit(*args)
            self.api._call("note", {"id": self.current, "offset": 0.3})
            return result

        with patch.object(self.api._timing, "edit", side_effect=concurrent_edit):
            self.edit("save", key, starts=[1, 3, 7])
        self.assertEqual(self.lyrics()["offset"], 0.3)

    def test_replaced_text_and_switched_track_reject_stale_edits(self):
        self.txt.write_text(_PLAIN, encoding="utf-8")
        key = self.lyrics()["timingKey"]
        self.edit("save", key, starts=[1, 3, 7])
        saved = self.lyrics()
        self.txt.write_text(_PLAIN.replace("夜灯", "星图"), encoding="utf-8")
        self.assertFalse(self.lyrics()["synced"])
        self.assertNotEqual(self.lyrics()["timingKey"], key)
        for action in ("estimate", "save", "reset"):
            with self.assertRaises(ValueError):
                self.edit(action, key, starts=[2, 4, 6])
        self.txt.write_text(_PLAIN, encoding="utf-8")
        self.assertEqual(self.lyrics(), saved)
        self.api._call("start", {"id": self.other})
        for action in ("estimate", "save", "reset"):
            with self.assertRaises(ValueError):
                self.edit(action, key, starts=[2, 4, 6])
        self.assertEqual(self.lyrics(), saved)
        self.audio.assert_not_called()

    def test_selected_text_reuses_local_reference_before_cache_or_audio(self):
        self.cache(_TIMED.replace("00:01", "00:02"))
        self.wav.with_suffix(".lrc").write_text(
            "[00:01]红砖塔\n[00:09]夜灯", encoding="utf-8"
        )
        chosen = self.home / "chosen.txt"
        chosen.write_text(_PLAIN, encoding="utf-8")
        with patch.object(self.api, "_dialog", return_value=[str(chosen)]):
            plain = self.lyrics(select=True)
        estimate = self.edit("estimate", plain["timingKey"])
        self.assertEqual(estimate["method"], "reference")
        self.assertEqual(estimate["starts"], [1, 5, 9])
        self.assertEqual(estimate["matched"], [True, False, True])
        self.assertEqual(self.lyrics(), plain)
        self.audio.assert_not_called()

    def test_timed_cache_works_offline_and_bad_match_falls_back_to_audio(self):
        self.api._call("config", {"onlineLyrics": False})
        self.txt.write_text(_PLAIN, encoding="utf-8")
        key = self.lyrics()["timingKey"]
        cache = self.cache(_TIMED)
        original = cache.read_bytes()
        estimate = self.edit("estimate", key)
        self.assertEqual(estimate["method"], "reference")
        self.assertEqual(estimate["starts"], [1, 5, 9])
        self.assertEqual(cache.read_bytes(), original)
        self.audio.assert_not_called()
        self.cache("[00:01]不同版本\n[00:09]其他文字")
        fallback = self.edit("estimate", key)
        self.assertEqual(fallback["method"], "audio")
        self.assertEqual(fallback["starts"], [2, 4, 8])
        self.audio.assert_called_once_with(str(self.wav), _LINES, 12, active=ANY)
        self.assertFalse(self.lyrics()["synced"])

    def test_cached_plain_lyrics_are_editable_offline_and_version_specific(self):
        self.api._call("config", {"onlineLyrics": False})
        cache = self.cache(_PLAIN)
        original = cache.read_bytes()
        plain = self.lyrics()
        key = plain["timingKey"]
        self.assertEqual(plain["source"], "LRCLIB")
        preview = self.edit("estimate", key)
        self.assertEqual(self.lyrics(), plain)
        self.edit("save", key, starts=preview["starts"])
        self.reopen()
        self.assertTrue(self.lyrics()["timedLocally"])
        self.assertEqual(cache.read_bytes(), original)
        self.cache(_PLAIN, version=18)
        self.assertFalse(self.lyrics()["synced"])
        with self.assertRaises(ValueError):
            self.edit("reset", key)
        self.edit("save", self.lyrics()["timingKey"], starts=[1, 3, 9])
        self.cache(_PLAIN, version=17)
        self.assertEqual([line["start"] for line in self.lyrics()["lines"]], [2, 4, 8])


if __name__ == "__main__":
    unittest.main()
