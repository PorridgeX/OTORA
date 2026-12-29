import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from resonance import japanese_ctc as ja
from resonance.japanese_voice import review
from resonance.lyric_timing import LyricTiming
from tests.test_japanese_text import _fixture


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        _fixture(self.home, {"明日": [(1, 8, "アシタ", "アシタ"), (1, 150, "アス", "アス")]})
        self.timing = LyricTiming(self.home)
        pack = self.timing.japanese_pack
        pack.status = lambda: {"installed": True}
        pack.files = lambda: (self.home / "stub.onnx",)
        self.track = {"path": str(self.home / "sample.wav"), "duration": 4.}
        self.doc = {"timingKey": "f" * 64, "synced": True, "lines": [
            {"text": "明日も", "start": 0., "end": 2.},
            {"text": "明日も", "start": 2., "end": 4.},
        ]}
        self.scores = np.full((200, len(ja._ID)), -12., dtype=np.float32)
        self.scores[:, 0] = 0.
        for start, sounds in [(8, ["a", "s", "u", "m", "o"]), (108, ["a", "sh", "i", "t", "a", "m", "o"])]:
            for j, phone in enumerate(sounds):
                frame = start + j * 8
                self.scores[frame, 0] = -8
                self.scores[frame, ja._ID[phone]] = 0

    def test_one_decode_updates_both_guides_and_estimated_times_without_changing_the_score(self):
        timing, doc = self.timing, self.doc
        initial = timing.readings(doc)
        self.assertTrue(initial["readings"][0]["romaji"].startswith("ashita"))
        with patch.object(ja, "infer", return_value=self.scores) as infer:
            _, traces = timing._recognize(self.track, doc, {})
            timing.reading_revision(self.track, doc, 0)
            result = timing.readings(doc)
            self.assertEqual(result["readings"][0]["ruby"][0]["text"], "あす")
            self.assertTrue(result["readings"][0]["ruby"][0]["detected"])
            self.assertEqual(result["readings"][1]["ruby"][0]["text"], "あした")
            self.assertTrue(result["readings"][0]["romaji"].startswith("asu"))
            self.assertTrue(result["readings"][1]["romaji"].startswith("ashita"))
            self.assertEqual(timing.check_voices(self.track, doc, lambda: True), result)
            infer.assert_called_once()
        self.assertAlmostEqual(traces[0][0][1], .3325)
        self.assertEqual([row["start"] for row in doc["lines"]], [0., 2.])
        edits = [{"line": 0, "start": 0, "end": 2, "text": "あした"}]
        timing.reading_store.save_manual(doc["timingKey"], edits, result["readings"])
        override = timing.readings(doc)["readings"][0]
        self.assertTrue(override["ruby"][0]["manual"])
        self.assertTrue(override["romaji"].startswith("ashita"))
        edits[0]["text"] = ""
        timing.reading_store.save_manual(doc["timingKey"], edits, result["readings"])
        self.assertEqual(timing.readings(doc), result)

    def test_unambiguous_native_lyrics_skip_inference_and_cache_the_empty_choice(self):
        doc = self.doc
        doc["creditLines"] = [0]
        doc["lines"][1]["text"] = "あしたも"
        with patch.object(ja, "infer") as infer:
            result = self.timing.check_voices(self.track, doc, lambda: True)
            infer.assert_not_called()
        self.assertTrue(result["japanese"])
        self.timing.reading_revision(self.track, doc, 0)
        self.assertEqual(self.timing.reading_store.auto(doc["readingRevision"]), {})

    def test_native_words_are_immutable_and_uncertain_noisy_or_cancelled_audio_never_forces_a_guess(self):
        doc = self.doc
        doc["lines"][0]["words"] = [{"text": "明日も", "start": .1, "end": 1.5}]
        with patch.object(ja, "infer", return_value=self.scores):
            guide = self.timing.check_voices(self.track, doc, lambda: True)
        self.assertEqual(guide["readings"][0]["ruby"][0]["text"], "あす")
        self.assertEqual(doc["lines"][0]["words"], [{"text": "明日も", "start": .1, "end": 1.5}])
        self.assertIsNone(review(self.scores, self.home, doc["lines"], 4, 0, None, {}, set(), lambda: False))
        self.assertEqual(review(self.scores, self.home, doc["lines"], 4, 0, None, {}, {0}, lambda: True), {})
        self.scores[:, 1:] = -15.
        self.assertEqual(review(self.scores, self.home, doc["lines"], 4, 0, None, {}, set(), lambda: True), {})
