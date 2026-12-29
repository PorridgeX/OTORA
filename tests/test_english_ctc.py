import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from resonance import english_ctc as en
from resonance import mandarin_ctc as ctc
from resonance.lyric_timing import LyricTiming, _analysis_key


def _spikes(seconds, *phrases):
    scores = np.full((50 * seconds, len(en._ALPHABET)), -15., np.float32)
    scores[:, 0] = 0
    for start, phrase in phrases:
        for j, letter in enumerate(phrase):
            frame = round(start * 50) + j * 3
            scores[frame, 0] = -10
            scores[frame, en._ID[letter]] = 0
    return scores


class EnglishTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.timing = LyricTiming(self.home)
        self.pack = self.timing.english_pack
        for pack in (self.timing.pack, self.timing.japanese_pack, self.pack):
            pack.status = lambda: {"installed": True}
        self.pack.files = lambda: ("model", "vocab", "separator")
        self.track = {"path": str(self.home / "sample.wav"), "duration": 20}
        self.active = lambda: True

    def test_language_is_decided_per_original_line(self):
        for text, expected in (("明天见", "mandarin"), ("元気ですか", "japanese")):
            doc = {"lines": [{"text": text, "translations": ["I like this"]},
                             {"text": "It's so good", "translations": ["そうですね"]}]}
            self.assertEqual(self.timing._enhanced(doc, {}), expected + "+english")
            self.assertEqual(self.timing._enhanced(doc, {"englishTiming": False}), expected)
            self.assertEqual(self.timing._enhanced(doc, {expected + "Timing": False}), "basic+english")
            doc["lines"][1]["words"] = [{"text": "It's so good"}]
            self.assertEqual(self.timing._enhanced(doc, {}), expected)
        doc = {"lines": [{"text": "作曲：作者"}, {"text": "Hello everyone"}]}
        self.assertEqual(self.timing._enhanced(doc, {}), "english")
        self.pack.status = lambda: {"installed": False}
        self.assertIsNone(self.timing._enhanced(doc, {}))

    def test_bounded_cues_use_selected_windows_and_do_not_retime_cjk_or_native_words(self):
        rows = [{"text": "明天见", "start": 0., "end": 6.},
                {"text": "Don’t stop!", "start": 6., "end": 9.},
                {"text": "We can", "start": 9., "end": 13., "words": [{"text": "We can"}]},
                {"text": "再相会", "start": 13., "end": 18.}]
        doc = {"lines": rows, "synced": True, "timingKey": "test"}
        primary = {0: (np.array([.1, .3, .7]), np.zeros(3))}
        with patch.object(ctc, "recognize", return_value=(None, primary)), \
                patch.object(en, "infer", return_value=_spikes(20, (5.6, "don't|stop"))) as infer:
            for _ in range(2):
                starts, traces = self.timing._recognize(self.track, doc, {"offset": .4})
                self.assertIsNone(starts)
                self.assertEqual(traces.english, {1})
                self.assertIs(traces[0], primary[0])
                self.assertEqual(traces.keys(), {0, 1})
                result, count = ctc.overlay(rows, traces, [[], [], [], []], 20, .4)
                self.assertEqual(count, 2)
                self.assertEqual([w["text"] for w in result[1]], ["Don’t ", "stop!"])
                self.assertEqual(result[1][0]["start"], 6.)
                self.assertAlmostEqual(result[1][1]["start"], 6.37)
            infer.assert_called_once()
            self.assertEqual(infer.call_args.args[-1], {1})
        cache, = self.timing._en_cache.glob("*.json")
        content = cache.read_text(encoding="ascii")
        self.assertNotIn("stop", content)
        self.assertEqual(list(json.loads(content)[1]), ["1"])

    def test_without_line_times_search_only_between_cjk_anchors(self):
        rows = [{"text": t} for t in ("ありがとう", "hello there", "おはよう")]
        doc = {"timingKey": "test", "synced": False, "lines": rows}
        primary = {0: (np.array([2., 3.]), np.zeros(2)), 2: (np.array([11., 12.]), np.zeros(2))}
        scores = _spikes(20, (0., "hello|there"), (7., "hello|there"), (15., "hello|there"))
        with patch.object(ctc, "recognize", return_value=([2., 6.5, 11.], primary)) as first, \
                patch.object(en, "infer", return_value=scores):
            starts, traces = self.timing._recognize(self.track, doc, {})
        self.assertTrue(first.call_args.kwargs["japanese"])
        self.assertEqual(starts, [2., 7.01, 11.])
        self.assertEqual(traces.english, {1})
        self.assertEqual(traces.keys(), {0, 1, 2})

    def test_global_clock_and_weak_or_cancelled_inference(self):
        rows = [{"text": "Hello there"}, {"text": "How are you?"}]
        doc = {"timingKey": "test", "synced": False, "lines": rows}
        session = {}
        with patch.object(en, "infer", return_value=_spikes(20, (3., "hello|there|"), (11., "how|are|you"))):
            starts, traces = self.timing._recognize(self.track, doc, {}, session=session)
        self.assertEqual(starts, [3.01, 11.01])
        self.assertEqual(traces.english, {0, 1})
        self.assertTrue(session["completed"])
        key = _analysis_key(self.track, doc, 0, "english")
        self.assertNotEqual(key, _analysis_key(self.track, doc, 0, "japanese+english"))
        (self.timing._en_cache / f"{key}.json").write_text("broken", encoding="ascii")
        with patch.object(en, "infer", return_value=_spikes(20)):
            self.assertEqual(self.timing._recognize(self.track, doc, {}), (None, {}))
        doc["timingKey"] = "cancel"
        with patch.object(en, "infer", side_effect=AssertionError):
            self.assertEqual(self.timing._recognize(self.track, doc, {}, lambda: False), (None, {}))
        with patch.object(en, "infer", return_value=None):
            failed = {}
            self.assertEqual(self.timing._recognize(self.track, doc, {}, session=failed), (None, {}))
            self.assertTrue(failed["failed"])
        self.assertEqual(len(list(self.timing._en_cache.glob("*.json"))), 1)

    def test_consistent_delay_requires_whole_song_evidence_and_never_moves_manual_cues(self):
        rows = [{"text": "Stay here", "start": 1. * i, "end": i + 1.} for i in range(12)]
        doc = {"synced": True, "timingKey": "test", "lines": rows}
        traces = en.Traces({}, {i: (np.array([i, i + .3]), np.full(2, -9.)) for i in range(12)})
        scores = _spikes(20, *((i + 2., "stay|here|") for i in range(12)))
        session = {"english_scores": ({0, 1, 2}, scores)}
        starts, corrected = en.recover_shift(self.track, rows, traces, session, self.active)
        self.assertEqual(starts[0], 2.01)
        self.assertEqual(len(corrected), 12)
        for options in ({"timedLocally": True}, {"offset": .1}, {"autoAlignLyrics": False}):
            valid = {**doc, "timedLocally": options.get("timedLocally", False)}
            with patch.object(en, "recover_shift", side_effect=AssertionError), \
                    patch.object(ctc, "timing_warning", return_value=None):
                current, _ = self.timing._verify_lines(self.track, valid, traces, None,
                                                       {"offset": options.get("offset", 0)}, options,
                                                       session, self.active, lambda _: None)
                self.assertIs(current, valid)
        mixed = [*rows[:-1], {"text": "中文歌词", "start": 11., "end": 12.}]
        self.assertIsNone(en.recover_shift(self.track, mixed, traces, session, self.active))
        scores[:] = _spikes(20)
        self.assertIsNone(en.recover_shift(self.track, rows, traces, session, self.active))

    def test_repair_after_word_only_pass_matches_fresh_analysis(self):
        phrases = ("we go", "come now", "stop here", "stay true", "hold on", "look down",
                   "turn back", "i know", "we wait", "love me", "try this", "you can")
        rows = [{"text": text, "start": float(i), "end": i + 1.} for i, text in enumerate(phrases)]
        doc = {"synced": True, "lines": rows, "source": "sample.lrc"}
        track = dict(self.track, id=1, size=1)
        scores = _spikes(20, *((i + 1.1, text.replace(" ", "|") + "|") for i, text in enumerate(phrases)))
        self.enterContext(patch("resonance.lyric_timing.resolve_source", return_value=(doc, True)))
        self.enterContext(patch("resonance.lyric_alignment.audio_features", return_value=np.zeros((1000, 32))))
        infer = self.enterContext(patch.object(en, "infer", return_value=scores))
        self.enterContext(patch("resonance.english_pack.EnglishPack.status", return_value={"installed": True}))
        self.enterContext(patch("resonance.english_pack.EnglishPack.files", return_value=self.pack.files()))

        def run(home, **options):
            timing = LyricTiming(home)
            pending = timing.apply(track, doc, None, options)
            if "analysisKey" in pending:
                timing.analyze(track, None, None, pending["analysisKey"], options, self.active)
            return timing.apply(track, doc, None, options)

        cold = run(self.home / "cold")
        self.assertEqual(cold["lines"][0]["start"], 1.11)
        first = run(self.home, autoAlignLyrics=False)
        self.assertEqual(first["lines"][0]["start"], 0.)
        self.assertEqual(run(self.home), cold)
        infer.reset_mock()
        self.assertEqual(run(self.home), cold)
        infer.assert_not_called()

        # Good, already-synchronized recordings do not need a second model run
        # just because line repair has since been enabled.
        infer.return_value = _spikes(20, *((i, text.replace(" ", "|") + "|") for i, text in enumerate(phrases)))
        first = run(self.home / "accurate", autoAlignLyrics=False)
        checked = run(self.home / "accurate")
        self.assertEqual(checked["lines"][0]["start"], first["lines"][0]["start"])
        self.assertTrue(checked["lines"][0]["estimatedWords"])
        infer.assert_called_once()

    def test_real_input_contract_context_padding_vocabulary_and_partial_tail(self):
        model = Mock()
        vocab = {"<pad>": 0, **{c.upper(): i + 1 for i, c in enumerate(en._ALPHABET[1:])}}
        file = self.home / "vocab.json"
        file.write_text(json.dumps(vocab), encoding="utf-8")
        logits = np.zeros((1, 349, len(vocab)), np.float32)
        logits[0, 50, vocab["T"]] = 20
        model.run.return_value = [logits]
        waves = [(None, 250), (np.linspace(-.5, .5, 112000, dtype=np.float32), 75)]
        phases = []
        with patch.object(ctc, "_session", return_value=model), patch.object(en, "vocal_windows", return_value=waves):
            scores = en.infer(("model", file, "sep"), "song", 6.5, self.active, phases.append, {1})
        self.assertEqual(len(scores), 325)
        self.assertEqual(scores[250].argmax(), en._ID["t"])
        self.assertFalse(scores[:250].argmax(axis=1).any())
        model.run.assert_called_once()
        self.assertAlmostEqual(model.run.call_args.args[1]["input_values"].std(), 1., places=5)
        self.assertEqual(phases[-1], "english:99")
