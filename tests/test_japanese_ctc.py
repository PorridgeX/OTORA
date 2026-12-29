"""Japanese timing with synthetic peaks, no downloadable assets or music."""

import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from resonance import japanese_ctc as ja
from resonance import mandarin_ctc as ctc
from resonance.lyric_timing import LyricTiming
from tests.test_japanese_text import _fixture


def peaks():
    scores = np.full((200, len(ja._ID)), -12., np.float32)
    scores[:, 0] = 0.
    for at, phone in zip([25, 27, 41, 43, 49, 120, 122, 138, 154, 156],
                         ["m", "I", "r", "a", "i", "gy", "U", "cl", "t", "o"], strict=True):
        scores[at, 0] = -5
        scores[at, ja._ID[phone]] = -.02
    return scores


class JapaneseCTCTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        _fixture(self.home)
        self.track = {"path": "example.wav", "duration": 4., "size": 1, "id": 4}
        self.doc = {"synced": False, "source": "test", "lines": [
            {"text": "未来！", "translations": ["tomorrow"]}, {"text": "ぎゅっと"},
        ]}

    def test_non_normalized_mono_inference_context_tail_and_cancel(self):
        audio = self.home / "test.wav"
        with wave.open(str(audio), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            f.writeframes(np.full(16000 * 6, 8192, np.int16).tobytes())
        with patch.object(ctc, "_session") as session:
            logits = np.zeros((1, 349, 47), np.float32)
            logits[0, 50, 10] = 50
            run = session.return_value.run
            run.return_value = [logits]
            progress = []
            scores = ja.infer(None, audio, 6., progress=progress.append)
            self.assertEqual(scores.shape, (300, 47))
            self.assertEqual(np.flatnonzero(scores[:, 10] > -.1).tolist(), [0, 250])
            wave0 = run.call_args_list[0].args[1]["input_values"]
            self.assertEqual(wave0.shape, (1, 112000))
            np.testing.assert_allclose(wave0[0, 16000:32000], .25, atol=.001)
            self.assertEqual(progress, ["japanese:83", "japanese:99"])
            progress.clear()
            self.assertIsNone(ja.infer(None, audio, 6., lambda: not progress, progress.append))
            self.assertEqual(len(progress), 1)
            logits[0, 50, 0] = np.nan
            self.assertIsNone(ja.infer(None, audio, 6.))

    def test_plain_text_with_credit_and_devoiced_peaks(self):
        rows = [{"text": "作詞：テスト"}, *self.doc["lines"]]
        starts, traces = ja.locate(peaks(), self.home, rows, 4., skip={0})
        np.testing.assert_allclose(starts, [0., .5125, 2.4125], atol=.001)
        self.assertEqual(list(traces), [1, 2])
        rows = [dict(row, start=a, end=b) for row, a, b in zip(rows, starts, starts[1:] + [4.])]
        words, matched = ctc.overlay(rows, traces, [[], [], []], 4.)
        self.assertEqual(matched, 2)
        self.assertEqual([[w["text"] for w in line] for line in words], [[], ["未", "来！"], ["ぎゅ", "っ", "と"]])
        self.assertAlmostEqual(words[1][1]["start"], .8325)

    def test_weak_or_disconnected_phones_cannot_retime_the_song(self):
        scores = np.full_like(peaks(), -12)
        scores[:, 0] = 0
        self.assertEqual(ja.locate(scores, self.home, self.doc["lines"], 4.), (None, {}))
        ids = [ja._ID["k"], ja._ID["a"]] * 12
        self.assertFalse(ja._supports_score(ids, np.arange(24) * 20, np.zeros(24)))
        self.assertIsNone(ja._trace(peaks(), ids, lambda: False))
        self.assertEqual(ja.locate(peaks(), self.home, self.doc["lines"], 4., active=lambda: False), (None, {}))

    def test_existing_clock_offset_and_native_words_win(self):
        rows = [{"text": "未来！", "start": .8, "end": 2.5, "words": [{"text": "未来！", "start": .8, "end": 2.5}]},
                {"text": "ぎゅっと", "start": 2.67, "end": 4.}]
        starts, traces = ja.locate(peaks(), self.home, rows, 4., offset=.25)
        self.assertIsNone(starts)
        self.assertEqual(list(traces), [1])
        words, matched = ctc.overlay(rows, traces, [[], []], 4., offset=.25)
        self.assertEqual(matched, 1)
        self.assertEqual(words[0], [])
        self.assertEqual(words[1][0]["start"], 2.67)
        self.assertAlmostEqual(words[1][-1]["start"], 3.3425)

    def test_upgrade_refreshes_voice_and_timing_once_but_keeps_the_correction_key(self):
        def player():
            obj = LyricTiming(self.home)
            obj.japanese_pack.status = lambda: {"installed": True}
            obj.japanese_pack.files = lambda: (self.home / "model.onnx",)
            return obj

        track, doc = self.track, self.doc

        def play(settings):
            timing = player()
            pending = timing.apply(track, doc, None, settings)
            if pending.get("analysisKey"):
                timing.analyze(track, None, None, pending["analysisKey"], settings, lambda: True)
            result = timing.apply(track, doc, None, settings)
            timing.reading_revision(track, result, 0)
            self.assertTrue(result["autoAligned"])
            return result["timingKey"], result["readingRevision"]

        with (patch("resonance.lyric_timing.resolve_source", return_value=(doc, True)),
              patch.object(ja, "infer", return_value=peaks()) as run,
              patch("resonance.lyric_alignment.audio_features", return_value=np.zeros((200, 32)))):
            with patch("resonance.lyric_timing._JAPANESE_REVISION", "ja-hubert-ipadic-v1"):
                previous = play({})
            current = play({})
            self.assertEqual(previous[0], current[0])
            self.assertNotEqual(previous[1], current[1])
            self.assertEqual(run.call_count, 2)
            self.assertEqual(play({"lyricWeightJa": 480, "lyricWeightEn": 650}), current)
            self.assertEqual(run.call_count, 2)

    def test_independent_language_selection_editor_cache_and_manual_override(self):
        def player():
            obj = LyricTiming(self.home)
            obj.pack.status = obj.japanese_pack.status = lambda: {"installed": True}
            obj.japanese_pack.files = lambda: (self.home / "model.onnx",)
            return obj

        timing = player()
        track, doc = self.track, self.doc
        self.assertIsNone(LyricTiming(self.home)._enhanced(doc, {}))
        self.assertEqual(timing._enhanced(doc, {"mandarinTiming": False}), "japanese")
        self.assertIsNone(timing._enhanced(doc, {"japaneseTiming": False}))
        chinese = dict(doc, lines=[{"text": "你好", "translations": ["こんにちは"]}])
        self.assertEqual(timing._enhanced(chinese, {}), "mandarin")
        auto = timing.apply(track, doc, None)
        basic = timing.apply(track, doc, None, {"japaneseTiming": False})
        self.assertEqual(auto["timingKey"], basic["timingKey"])
        self.assertNotEqual(auto["analysisKey"], basic["analysisKey"])
        with (patch("resonance.lyric_timing.resolve_source", return_value=(doc, True)),
              patch.object(ja, "infer", return_value=peaks()) as run,
              patch.object(ctc, "infer", side_effect=AssertionError("wrong model")),
              patch("resonance.lyric_alignment.audio_features", return_value=np.zeros((200, 32)))):
            timing.analyze(track, None, None, auto["analysisKey"], {}, lambda: True, background=True)
            result = player().apply(track, doc, None)
            self.assertTrue(result["autoAligned"])
            self.assertTrue(all(row["estimatedWords"] for row in result["lines"]))
            self.assertEqual(result["lines"][0]["translations"], ["tomorrow"])
            request = {"key": auto["timingKey"], "action": "estimate"}
            estimate = player().edit(track, None, None, request)
            self.assertEqual(estimate["method"], "japanese")
            run.assert_called_once()
            self.assertFalse(timing._cache.exists())
            self.assertNotIn("未来", next(timing._ja_cache.glob("*.json")).read_text())
            timing.edit(track, None, None, dict(request, action="save", starts=[.6, 2.45]))
            pending = timing.apply(track, doc, None)
            timing.analyze(track, None, None, pending["analysisKey"], {}, lambda: True)
            revised = player().apply(track, doc, None)
            self.assertTrue(revised["timedLocally"])
            self.assertEqual([row["start"] for row in revised["lines"]], [.6, 2.45])
            self.assertEqual(run.call_count, 2)
