"""Final timings must survive the in-process LRU and restarts without re-decoding."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import ANY, patch

import numpy as np

from resonance import lyric_cache
from resonance.lyric_timing import LyricTiming


class LyricCacheTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.audio = self.home / "test.wav"
        self.audio.touch()
        self.track = {"id": 7, "path": str(self.audio), "size": 0, "duration": 12}
        self.doc = {
            "source": "local",
            "synced": True,
            "lines": [
                {"text": "晨风，轻", "start": 1, "end": 8},
                {"text": "云层", "start": 8, "end": 12},
            ],
        }
        self.words = [
            [
                {"text": "晨", "start": 1.3, "end": 1.5},
                {"text": "风，", "start": 1.7, "end": 1.9},
                {"text": "轻", "start": 2.1, "end": 2.6},
            ],
            [],
        ]
        self.timing = LyricTiming(self.home)
        self.enterContext(
            patch(
                "resonance.lyric_timing.resolve_source", return_value=(self.doc, True)
            )
        )
        self.decode = self.enterContext(
            patch("resonance.lyric_alignment.audio_features")
        )
        self.align = self.enterContext(
            patch("resonance.lyric_words.align_words", return_value=self.words)
        )

    def read(self, **settings):
        return self.timing.apply(self.track, self.doc, None, settings)

    def run_auto(self, active=lambda: True, **settings):
        key = self.read(**settings)["analysisKey"]
        self.timing.analyze(self.track, None, None, key, settings, active)
        return self.read(**settings)

    def reopen(self, **settings):
        self.timing = LyricTiming(self.home)
        return self.read(**settings)

    def record(self):
        (path,) = self.timing._overlays.rglob("*.json")
        return path

    def test_final_timings_survive_restart_and_lru_eviction_without_text_or_decode(
        self,
    ):
        result = self.run_auto()
        self.assertEqual(self.words[0], result["lines"][0]["estimatedWords"])
        self.assertNotIn("estimatedWords", result["lines"][1])
        raw = self.record().read_text(encoding="ascii")
        self.assertNotIn(r"\u", raw)
        self.assertNotIn("test.wav", raw)
        self.assertEqual(self.reopen(), result)
        for index in range(12):
            self.timing._remember(str(index), {})
        self.assertEqual(self.read(), result)
        self.assertNotIn("analysisKey", self.read())
        self.assertNotIn("estimatedWords", self.read(audioWordTiming=False)["lines"][0])
        self.decode.assert_called_once()
        self.align.assert_called_once()

    def test_warning_round_trip_and_invalid_counts(self):
        key = self.read()["analysisKey"]
        folder = self.timing._overlays
        warning = {"checked": 2, "suspect": 1}
        entry = {"words": self.words, "offset": 0, "timingWarning": warning}
        lyric_cache.write_timings(folder, key, entry)
        restored = lyric_cache.read_timings(folder, key, self.doc, 12)
        self.assertEqual(restored["timingWarning"], warning)
        self.assertFalse(restored["suspect"])
        warning.update(checked=0, suspect=0)
        lyric_cache.write_timings(folder, key, entry)
        restored = lyric_cache.read_timings(folder, key, self.doc, 12)
        self.assertEqual(restored["timingWarning"], warning)
        file = self.record()
        record = json.loads(file.read_bytes())
        for checked, suspect in [(2, 0), (1, 2), (3, 1), (2001, 1), (True, 1), (1, 1.0)]:
            record[-2] = {"checked": checked, "suspect": suspect}
            file.write_text(json.dumps(record))
            self.assertIsNone(lyric_cache.read_timings(folder, key, self.doc, 12))
        file.unlink()
        warning["text"] = "not numeric"
        lyric_cache.write_timings(folder, key, entry)
        self.assertFalse(file.exists())

    def test_cached_advice_follows_the_current_version_and_respects_line_edits(self):
        warning = {"checked": 12, "suspect": 10}
        rows = [{"text": "晨风轻", "start": i, "end": i + 1} for i in range(12)]
        self.doc["lines"] = rows
        traces = {i: (np.array([i + .1, i + .3, i + .5]), np.zeros(3)) for i in range(12)}
        self.align.return_value = [[] for _ in rows]
        with (
            patch.object(LyricTiming, "_enhanced", return_value=True),
            patch("resonance.mandarin_ctc.recognize", return_value=(None, traces)) as recognize,
            patch("resonance.mandarin_ctc.timing_warning", return_value=warning) as evaluate,
        ):
            original = self.run_auto()
            self.assertEqual(original["timingWarning"], warning)
            self.assertNotIn("rematchKey", original)
            self.assertEqual(self.reopen(), original)
            self.assertNotIn("timingWarning", self.read(audioWordTiming=False))
            self.decode.assert_called_once()
            # Check the old line windows, then look across the whole song.
            # The cached warning must not start a third search after restart.
            self.assertEqual([c.args[5] for c in recognize.call_args_list], [0, None])
            self.assertIs(evaluate.call_args.kwargs["bands"], self.decode.return_value)
            self.timing.edit(self.track, None, None, {
                "action": "save", "key": original["timingKey"], "starts": [i + .05 for i in range(12)]
            })
            self.assertNotIn("timingWarning", self.run_auto())
            self.assertNotIn("timingWarning", self.reopen())
            evaluate.assert_called_once()

    def test_repaired_cues_use_new_bounds_and_never_override_existing_calibration(self):
        self.doc["lines"][0]["end"] = 1.5  # Old rest ends before the repaired last word.
        key = self.read()["analysisKey"]
        folder = self.timing._overlays
        entry = {"starts": [1.1, 6], "words": self.words, "offset": 0.5, "repaired": True}
        lyric_cache.write_timings(folder, key, entry)
        restored = lyric_cache.read_timings(folder, key, self.doc, 12)
        self.assertTrue(restored["repaired"])
        self.assertEqual(restored["offset"], 0.5)
        self.assertEqual(restored["starts"], entry["starts"])
        self.assertEqual(restored["words"], self.words)
        for flags in ({"synced": False}, {"timedLocally": True}):
            changed = dict(self.doc, **flags)
            self.assertIsNone(lyric_cache.read_timings(folder, key, changed, 12))
        with patch.dict(self.doc["lines"][1], words=[{"text": "云层", "start": 8, "end": 9}]):
            self.assertIsNone(lyric_cache.read_timings(folder, key, self.doc, 12))
        file = self.record()
        record = json.loads(file.read_bytes())
        for index, value in [(5, 1), (5, False), (2, None), (2, [1]), (2, [1, 1]),
                             (2, [1, 12]), (2, [-1, 6]), (2, [1, 2]), (2, [1, float("nan")])]:
            damaged = record.copy()
            damaged[index] = value
            file.write_text(json.dumps(damaged))
            self.assertIsNone(lyric_cache.read_timings(folder, key, self.doc, 12))

    def test_plain_text_recovers_both_line_and_word_timings(self):
        self.doc.update(
            synced=False, lines=[{"text": row["text"]} for row in self.doc["lines"]]
        )
        with patch(
            "resonance.lyric_alignment.align_audio", return_value=[1, 8]
        ) as match:
            original = self.run_auto(offset=0.1)
            self.assertTrue(original["autoAligned"])
            self.assertEqual(self.reopen(offset=0.1), original)
            self.assertIn("analysisKey", self.reopen(offset=0.2))
            self.assertFalse(self.reopen(autoAlignLyrics=False)["synced"])
            match.assert_called_once()

    def test_algorithm_offset_source_audio_and_manual_change_invalidate_the_overlay(
        self,
    ):
        old = self.run_auto()
        with patch.object(lyric_cache, "VERSION", lyric_cache.VERSION + 1):
            self.assertIn("analysisKey", self.reopen())
            self.assertEqual(self.run_auto(), old)
            self.assertEqual(self.reopen(), old)
            self.align.assert_called_with(
                self.doc["lines"], self.decode.return_value, 12, offset=0, active=ANY
            )
            self.assertEqual(self.align.call_count, 2)
            self.assertIn("analysisKey", self.reopen(offset=0.3))
            with patch.dict(self.doc["lines"][1], text="新词"):
                self.assertIn("analysisKey", self.reopen())
            with patch.dict(self.doc["lines"][1], start=8.5):
                self.assertIn("analysisKey", self.reopen())
            action = {"action": "save", "key": old["timingKey"], "starts": [1.2, 8]}
            self.timing.edit(self.track, None, None, action)
            changed = self.reopen()
            self.assertTrue(changed["timedLocally"])
            self.assertIn("analysisKey", changed)
            self.timing.edit(self.track, None, None, dict(action, action="reset"))
            self.assertEqual(self.reopen(), old)
            stamp = self.audio.stat().st_mtime_ns
            os.utime(self.audio, ns=(stamp, stamp + 2_000_000_000))
            self.assertIn("analysisKey", self.reopen())

    def test_model_cache_does_not_cross_modes_or_persist_failed_inference(self):
        def enhanced(timing, doc, settings):
            return settings.get("mandarinTiming", True)

        with (
            patch.object(LyricTiming, "_enhanced", enhanced),
            patch(
                "resonance.mandarin_ctc.recognize", return_value=(None, {})
            ) as recognize,
        ):
            self.run_auto(mandarinTiming=False)
            self.assertIn("analysisKey", self.reopen())
            self.run_auto()
            self.assertIn("analysisKey", self.reopen())
            recognize.return_value = None, {0: (np.array([1.3, 1.7, 2.1]), np.zeros(3))}
            with patch("resonance.mandarin_ctc.overlay", return_value=(self.words, 1)):
                result = self.run_auto()
            self.assertEqual(self.reopen(), result)
            self.assertEqual(recognize.call_count, 2)

    def test_decode_error_and_cancelled_work_are_not_saved(self):
        self.decode.side_effect = ValueError("transient error")
        self.run_auto()
        self.assertIn("analysisKey", self.reopen())
        self.decode.side_effect = None
        self.run_auto(active=lambda: not self.align.called)
        self.assertIn("analysisKey", self.reopen())
        self.assertFalse(self.timing._overlays.exists())

    def test_invalid_or_truncated_values_are_ignored_and_repaired(self):
        original = self.run_auto()
        file = self.record()
        raw = file.read_bytes()
        for word in (
            [1, -1, 2],
            [1, 1, 9],
            [1, 1.5, 1.4],
            [1, 1.1, float("nan")],
            [20, 1, 1.2],
        ):
            damaged = json.loads(raw)
            damaged[-1][0][0] = word
            file.write_text(json.dumps(damaged))
            self.assertIn("analysisKey", self.reopen())
        file.write_bytes(raw[:20])
        self.assertIn("analysisKey", self.reopen())
        self.assertEqual(self.run_auto(), original)
        self.assertEqual(self.reopen(), original)

    def test_write_failure_and_bounded_eviction_leave_other_files_untouched(self):
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertIn("estimatedWords", self.run_auto()["lines"][0])
        self.assertFalse(list(self.timing._overlays.rglob("*.*")))
        folder = self.timing._overlays
        other = folder / "0" / "note.json"
        other.parent.mkdir(exist_ok=True)
        other.write_text("test")
        with patch.object(lyric_cache, "_BUCKET_FILES", 2):
            for index in range(5):
                lyric_cache.write_timings(
                    folder, f"{index:064x}", {"words": self.words, "offset": 0}
                )
        self.assertEqual(len(list(other.parent.glob("*.json"))), 3)
        self.assertEqual(other.read_text(), "test")


if __name__ == "__main__":
    unittest.main()
