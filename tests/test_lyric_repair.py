"""Deterministic model emissions and feature bursts. No downloads or real playback."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from resonance import mandarin_ctc as ctc
from resonance.lyric_timing import LyricTiming
from tests.test_mandarin_ctc import VOCAB


class MandarinRepairTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.track = {"id": 3, "path": str(self.home / "song.wav"), "duration": 50, "size": 1}
        self.doc = {"source": "song.lrc", "synced": True, "lines": [
            {"text": "甲乙丙丁", "start": 1 + i * 4, "end": 5 + i * 4, "translations": ["line"]}
            for i in range(12)
        ]}
        self.enterContext(patch("resonance.lyric_timing.resolve_source", return_value=(self.doc, True)))
        self.enterContext(patch("resonance.mandarin_pack.MandarinPack.status", return_value={"installed": True}))
        self.enterContext(patch("resonance.mandarin_pack.MandarinPack.files", return_value=("model", "vocab")))
        self.enterContext(patch.object(ctc, "vocabulary", return_value=VOCAB))
        bands = np.zeros((2500, 32))
        scores = np.full((1250, 5), -12, dtype=np.float16)
        scores[:, 0] = 0
        for row in self.doc["lines"]:
            at = (row["start"] + 1) * 25
            for j in range(4):
                scores[at + 9*j - 2, 0] = -5
                scores[at + 9*j - 2, j+1] = -.02
            bands[2*at:2*at+48, 4] = 1
        self.decode = self.enterContext(patch("resonance.lyric_alignment.audio_features", return_value=bands))
        self.infer = self.enterContext(patch.object(ctc, "infer", return_value=scores))
        self.timing = LyricTiming(self.home)

    def auto(self, **options):
        pending = self.timing.apply(self.track, self.doc, None, options)
        self.timing.analyze(self.track, None, None, pending["analysisKey"], options, lambda: True)
        return self.timing.apply(self.track, self.doc, None, options)

    def test_recovers_lines_then_words_from_single_inference_and_reopens(self):
        result = self.auto()
        self.assertTrue(result["repaired"])
        self.assertTrue(result["autoAligned"])
        self.assertFalse(result["timedLocally"])
        self.assertNotIn("timingWarning", result)
        for i, row in enumerate(result["lines"]):
            start = 2 + 4*i
            self.assertEqual(row["start"], start)
            self.assertEqual(row["translations"], ["line"])
            self.assertEqual(row["estimatedWords"][0]["start"], start)
            self.assertAlmostEqual(row["estimatedWords"][2]["start"], start + .72)
        self.assertEqual(self.doc["lines"][0]["start"], 1)
        self.timing = LyricTiming(self.home)
        self.assertEqual(self.timing.apply(self.track, self.doc, None), result)
        self.infer.assert_called_once()
        self.decode.assert_called_once()
        # If the listener fine-tunes a recovered version, retain its new lines.
        adjusted = self.auto(offset=.08)
        self.assertTrue(adjusted["repaired"])
        self.assertEqual(adjusted["lines"][0]["start"], 2)
        self.assertEqual(LyricTiming(self.home).apply(self.track, self.doc, None, {"offset": .08}), adjusted)

    def test_disabling_line_repair_and_saving_manual_cues_both_take_precedence(self):
        doc = self.auto(autoAlignLyrics=False)
        self.assertNotIn("repaired", doc)
        self.assertEqual(doc["lines"][0]["start"], 1)
        self.assertTrue(self.auto()["repaired"])
        self.timing.edit(self.track, None, None, {
            "key": doc["timingKey"], "action": "save", "starts": [1.2 + 4*i for i in range(12)]
        })
        saved = self.auto()
        self.assertTrue(saved["timedLocally"])
        self.assertNotIn("timingWarning", saved)
        self.assertNotIn("repaired", saved)
        self.assertEqual(saved["lines"][0]["start"], 1.2)

    def test_disabling_words_keeps_corrected_lines_even_after_restart(self):
        original = self.auto()
        line_only = {"autoAlignLyrics": True, "audioWordTiming": False}
        for reader in (self.timing, LyricTiming(self.home)):
            doc = reader.apply(self.track, self.doc, None, line_only)
            self.assertTrue(doc.get("repaired"))
            self.assertEqual(doc["lines"][0]["start"], 2)
            self.assertFalse(any("estimatedWords" in row for row in doc["lines"]))
            self.assertNotIn("analysisKey", doc)
            self.assertEqual(reader.apply(self.track, self.doc, None), original)
        self.infer.assert_called_once()

    def test_lines_only_correct_and_persist_without_generating_words(self):
        options = {"audioWordTiming": False}
        with patch("resonance.lyric_words.align_words", side_effect=AssertionError):
            doc = self.auto(**options)
            self.assertEqual(doc["lines"][0]["start"], 2)
            self.assertTrue(doc["repaired"])
            self.assertNotIn("analysisKey", doc)
            self.timing = LyricTiming(self.home)
            self.assertEqual(self.timing.apply(self.track, self.doc, None, options), doc)
        result = self.auto(audioWordTiming=True)
        self.assertEqual(result["lines"][0]["estimatedWords"][0]["start"], 2)
        self.assertEqual(self.timing.apply(self.track, self.doc, None, options), doc)
        self.infer.assert_called_once()

    def test_no_line_analysis_with_both_off_manual_cues_or_missing_model(self):
        for options in ({"audioWordTiming": False, "autoAlignLyrics": False},
                        {"audioWordTiming": False, "mandarinTiming": False}):
            doc = self.timing.apply(self.track, self.doc, None, options)
            self.assertNotIn("analysisKey", doc)
            self.assertEqual(doc["lines"], self.doc["lines"])
        self.timing.edit(self.track, None, None, {
            "key": doc["timingKey"], "action": "save", "starts": [1.2 + 4*i for i in range(12)]
        })
        saved = self.timing.apply(self.track, self.doc, None, {"audioWordTiming": False})
        self.assertNotIn("analysisKey", saved)
        self.assertEqual(saved["lines"][0]["start"], 1.2)
        self.infer.assert_not_called()

    def test_pure_listening_only_reads_saved_line_times(self):
        options = {"pureListening": True, "audioWordTiming": True, "onlineLyrics": True}
        pending = self.timing.apply(self.track, self.doc, None, options)
        self.assertNotIn("analysisKey", pending)
        self.assertEqual(pending["lines"][0]["start"], 1)
        self.auto()
        self.timing = LyricTiming(self.home)
        repaired = self.timing.apply(self.track, self.doc, None, options)
        self.assertEqual(repaired["lines"][0]["start"], 2)
        self.assertNotIn("estimatedWords", repaired["lines"][0])
        self.assertNotIn("analysisKey", repaired)
        self.assertNotIn("rematchKey", repaired)
        normal = self.timing.apply(self.track, self.doc, None)
        self.assertTrue(normal["lines"][0]["estimatedWords"])
        self.timing.edit(self.track, None, None, {
            "key": repaired["timingKey"], "action": "save", "starts": [1.2 + 4*i for i in range(12)],
            "forceWords": True,
        })
        manual = self.timing.apply(self.track, self.doc, None, options)
        self.assertTrue(manual["timedLocally"])
        self.assertEqual(manual["lines"][0]["start"], 1.2)
        self.assertNotIn("forceWords", manual)
        self.assertNotIn("analysisKey", manual)
        self.infer.assert_called_once()

    def test_pure_listening_does_not_mutate_native_words_or_start_untimed_analysis(self):
        options = {"pureListening": True}
        raw = dict(self.doc, synced=False, lines=[{"text": "测试"}])
        self.assertNotIn("analysisKey", self.timing.apply(self.track, raw, None, options))
        row = self.doc["lines"][0]
        row["words"] = [{"text": row["text"], "start": 1, "end": 3}]
        basic = self.timing.apply(self.track, self.doc, None, options)
        self.assertFalse(basic["lines"][0].get("words"))
        self.assertTrue(row["words"])
        self.assertNotIn("analysisKey", basic)
        self.infer.assert_not_called()

    def test_cancel_while_matching_does_not_publish_partial_word_or_phrase_results(self):
        from resonance.lyric_words import align_words

        rows = self.doc["lines"]
        scores = self.infer.return_value
        with patch.object(ctc, "_trace", side_effect=AssertionError):
            self.assertEqual(ctc.locate(scores, VOCAB, rows, 50, active=lambda: False), (None, {}))
        with patch("resonance.lyric_words._line", side_effect=AssertionError):
            self.assertEqual(align_words(rows, self.decode.return_value, 50, active=lambda: False),
                             [[] for _ in rows])

    def test_unusable_replacement_retains_original_and_gives_one_warning(self):
        original = ctc.locate

        def fail_global(*args, **kwargs):
            if kwargs["offset"] is None:
                return None, {}
            return original(*args, **kwargs)

        with patch.object(ctc, "locate", side_effect=fail_global):
            result = self.auto()
        self.assertEqual(result["lines"][0]["start"], 1)
        self.assertNotIn("repaired", result)
        self.assertEqual(result["timingWarning"], {"checked": 12, "suspect": 12})
        self.assertEqual(LyricTiming(self.home).apply(self.track, self.doc, None), result)
        self.infer.assert_called_once()

    def test_untimed_chinese_recovers_globally_and_unusable_audio_is_editable(self):
        self.doc.update(synced=False, lines=[{"text": row["text"]} for row in self.doc["lines"]])
        result = self.auto()
        self.assertTrue(result["autoAligned"])
        self.assertEqual(result["lines"][0]["estimatedWords"][0]["start"], 2)
        self.assertNotIn("timingWarning", result)
        self.infer.assert_called_once()
        self.track["size"] += 1
        self.infer.return_value[:] = -12
        with patch("resonance.lyric_alignment.align_audio", side_effect=ValueError("no anchors")):
            failed = self.auto()
        self.assertFalse(failed["synced"])
        self.assertTrue(failed["alignmentFailed"])
        self.assertEqual(failed["timingWarning"], {"checked": 0, "suspect": 0})
        self.assertNotIn("analysisKey", failed)
