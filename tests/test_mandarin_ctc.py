"""Offline timing tests. Synthetic activations avoid a model or music download."""

import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from resonance import mandarin_ctc as ctc
from resonance.lyric_timing import LyricTiming
from resonance.lyric_words import _consonants


def piece(ch):
    return "▁" + "".join(ctc._byte(b) for b in ch.encode())


VOCAB = {piece(c): i for i, c in enumerate("甲乙丙丁", 1)}


def scores(*peaks):
    result = np.full((100, 5), -12, dtype=np.float16)
    result[:, 0] = 0
    for frame, col in peaks:
        result[frame, 0] = -5
        result[frame, col] = -0.02
    return result


class MandarinTimingTests(unittest.TestCase):
    def test_karaoke_reference_never_supplies_word_or_end_times(self):
        from tools.mandarin_check import karaoke, measure

        track = dict(path="local.wav", duration=4., id=1)
        case = karaoke(track, "[00:00.00]<00:00.00>甲<00:00.42>乙<00:00.80>\n"
                              "[00:02.00]<00:02.00>丙<00:02.35>丁<00:03.00>")
        with (patch("resonance.lyric_alignment.audio_features", return_value=np.zeros((200, 32))),
              patch("resonance.lyric_alignment.align_audio", return_value=[.2, 2.15]),
              patch("resonance.lyric_words.align_words", return_value=[[], []]) as estimate):
            trial = measure(*case)
        self.assertEqual(trial["reference"], 2)
        with_starts, no_starts = [call.args[0] for call in estimate.call_args_list]
        self.assertEqual(with_starts[0], dict(text="甲乙", start=0., end=2.))
        self.assertEqual(no_starts[0], dict(text="甲乙", start=.2, end=2.15))

    def test_homophones_can_differ_for_the_same_character(self):
        vocab = {piece("长"): 1, piece("掌"): 2, piece("常"): 3}
        times, quality = ctc._trace(scores((5, 2), (10, 2), (15, 3)), "长长", ["zhang", "chang"],
                                    vocab, {"zhang": [2], "chang": [3]})
        self.assertEqual(times.tolist(), [5, 15])
        self.assertTrue(ctc._credible(quality))
        self.assertTrue((quality < -1).all())

    def test_split_token_retains_first_frame(self):
        prefix, suffix = piece("甲")[:2], piece("甲")[2:]
        vocab = {prefix: 1, suffix: 2, piece("乙"): 3}
        times, quality = ctc._trace(scores((4, 1), (8, 2), (17, 3)), "甲乙", ["jia", "yi"],
                                    vocab, {"jia": [4]})
        self.assertEqual(times.tolist(), [4, 17])
        self.assertTrue(ctc._credible(quality))
        self.assertIsNone(ctc._trace(scores(), "丁", [""], vocab, {}))

    def test_full_syllable_can_replace_a_whole_split_character_only(self):
        prefix, suffix = piece("甲")[:2], piece("甲")[2:]
        vocab = {prefix: 1, suffix: 2, piece("乙"): 3, piece("假"): 4}
        # The middle event uses the homophone. Requiring a second byte there
        # would consume the next character's only available frame.
        times, quality = ctc._trace(scores((0, 3), (1, 4), (2, 3))[:3], "乙甲乙",
                                    ["yi", "jia", "yi"], vocab, {"jia": [4]})
        self.assertEqual(times.tolist(), [0, 1, 2])
        self.assertTrue(ctc._credible(quality))
        self.assertAlmostEqual(quality[1], -1.37, places=3)

    def test_no_fake_match_in_silence(self):
        self.assertEqual(ctc.locate(scores(), VOCAB, [{"text": "甲乙"}], 4), (None, {}))
        rows = [dict(text="甲乙", start=0, end=2)]
        _, traces = ctc.locate(scores(), VOCAB, rows, 4, offset=0)
        self.assertEqual(ctc.overlay(rows, traces, [[]], 4), ([[]], 0))

    def test_global_and_local_clocks(self):
        rows = [dict(text="署名"), dict(text="甲，乙。"), dict(text="丙丁")]
        peaks = scores((8, 1), (25, 2), (64, 3), (78, 4))
        starts, traces = ctc.locate(peaks, VOCAB, rows, 4, skip={0})
        self.assertEqual(starts, [0, .4, 2.64])
        self.assertEqual(set(traces), {1, 2})
        rows[1].update(start=.6, end=2.4)
        rows[2].update(start=2.8, end=4, words=[dict(text="丙丁", start=2.8, end=4)])
        starts, traces = ctc.locate(peaks, VOCAB, rows, 4, offset=.2, skip={0})
        self.assertIsNone(starts)
        self.assertEqual(set(traces), {1})
        words, count = ctc.overlay(rows, traces, [[], [], []], 4, offset=.2)
        self.assertEqual(count, 1)
        self.assertEqual("".join(w["text"] for w in words[1]), rows[1]["text"])
        self.assertEqual(words[1][0]["start"], .6)
        self.assertAlmostEqual(words[1][1]["start"], 1.28)
        self.assertLessEqual(words[1][1]["end"], 2.4)
        self.assertFalse(words[2])

    def test_only_consistent_onsets_calibrate_internal_times(self):
        rows = [dict(start=i + .12) for i in range(10)]
        traces = {i: (i + np.array([.04, .45, .76]), np.zeros(3)) for i in range(10)}
        traces[0] = (np.array([.6, .7, .9]), np.zeros(3))  # One late pickup
        calibrated = ctc._calibrate(rows, traces)
        self.assertAlmostEqual(calibrated[1][0][1], 1.53)
        self.assertAlmostEqual(traces[1][0][1], 1.45)
        self.assertEqual(rows[1]["start"], 1.12)
        for i in range(5):
            rows[i]["start"] -= .27
        self.assertIs(ctc._calibrate(rows, traces), traces)
        self.assertIs(ctc._calibrate([dict(start=i + .5) for i in range(10)], traces), traces)

    def test_interpolation_and_rest_do_not_cross_phrase_bounds(self):
        rows = [dict(text="甲乙丙丁", start=1, end=12), dict(text="乙", start=9, end=12)]
        traces = {0: (np.array([.93, 1.11, 2.0, 8.6]), np.array([0, -9, 0, 0]))}
        pred, matched = ctc.overlay(rows, traces, [[], []], 12)
        self.assertEqual(matched, 1)
        self.assertEqual([w["start"] for w in pred[0]], [1, 1.5, 2, 8.6])
        self.assertLess(pred[0][2]["end"], 6)
        self.assertEqual(pred[0][-1]["end"], 9)

    def test_weak_suffix_is_not_distributed_over_an_interlude(self):
        row = dict(text="甲乙丙丁戊己", start=1, end=10)
        trace = np.array([1, 1.3, 1.6, 1.9, 5., 7.5])
        fallback = [[dict(start=a, end=a + .45) for a in trace]]
        quality = np.array([0, 0, 0, 0, -8, -8])
        pred, matched = ctc.overlay([row], {0: (trace, quality)}, fallback, 10)
        self.assertEqual(matched, 1)
        np.testing.assert_allclose([w["start"] for w in pred[0]], 1 + np.arange(6) * .3)
        self.assertTrue(2.7 < pred[0][-1]["end"] < 3.1)
        self.assertEqual(row["end"], 10)
        self.assertEqual(trace[-1], 7.5)

    def test_unrelated_fallback_word_cannot_supply_the_release(self):
        row = dict(text="甲乙丙", start=1, end=12)
        trace = np.array([1, 1.3, 1.6])
        fallback = [[dict(start=a, end=a + .35) for a in (1, 1.3, 3.9)]]
        pred, _ = ctc.overlay([row], {0: (trace, np.zeros(3))}, fallback, 12)
        self.assertLess(pred[0][-1]["end"], 2.2)

    def test_release_tracks_a_sustained_vowel_not_the_loud_backing(self):
        row = dict(text="甲乙丙", start=2, end=10)
        trace = np.array([2, 2.4, 2.8])
        for held in (.32, 2.2):
            with self.subTest(held=held):
                bands = np.zeros((500, 32))
                # The lyric clock leads playback by one second.
                release = round((1.8 + held) * 50)
                bands[90:release, 3] = 1
                bands[release:, 21] = 1
                bands[release + 1:release + 3, 3] = .8
                pred, _ = ctc.overlay([row], {0: (trace, np.zeros(3))}, [[]], 10, 1, bands=bands)
                self.assertAlmostEqual(pred[0][-1]["end"], 2.8 + held, delta=.065)

    def test_final_vowel_outlasts_timing_fallback_and_changes_timbre(self):
        row = dict(text="甲乙丙", start=1, end=10)
        trace = np.array([1, 1.3, 1.6])
        fallback = [[dict(start=a, end=a + .28) for a in trace]]
        bands = np.zeros((500, 32))
        # A five-second note with changing harmonics and a brief dip.
        angle = np.linspace(0, 1.1, 250)
        bands[80:330, 3] = np.cos(angle)
        bands[80:330, 6] = np.sin(angle)
        bands[153:156] = 0
        bands[330:, 23] = 1
        pred, _ = ctc.overlay([row], {0: (trace, np.zeros(3))}, fallback, 10, bands=bands)
        self.assertAlmostEqual(pred[0][-1]["end"], 6.6, delta=.06)
        self.assertEqual(pred[0][-1]["start"], 1.6)
        self.assertLess(fallback[0][-1]["end"], 2)

    def test_long_hold_up_to_next_cue_is_not_subtracted_as_background(self):
        rows = [dict(text="甲乙丙", start=1, end=12), dict(text="丁", start=7, end=12)]
        trace = np.array([1, 1.3, 1.6])
        bands = np.zeros((600, 32))
        bands[:, 1] = .9
        bands[80:, 4] = .7
        pred, _ = ctc.overlay(rows, {0: (trace, np.zeros(3))}, [[], []], 12, bands=bands)
        self.assertEqual(pred[0][-1]["end"], 7)

    def test_crowded_opening_keeps_the_reliable_tail(self):
        row = dict(text="甲乙丙丁", start=2, end=12)
        trace = np.array([1.85, 2.01, 2.4, 2.75])
        pred, matched = ctc.overlay([row], {0: (trace, np.zeros(4))}, [[]], 12)
        self.assertEqual(matched, 1)
        self.assertEqual([w["start"] for w in pred[0]], [2, 2.2, 2.4, 2.75])
        self.assertLess(pred[0][-1]["end"], 3.5)

    def test_constant_accompaniment_cannot_extend_a_vowel_or_hide_a_fricative(self):
        row = dict(text="甲乙沙", start=1, end=10)
        trace = np.array([1, 1.3, 1.6])
        for hiss, held in ((0, .32), (7, 2.)):
            with self.subTest(hiss=hiss, held=held):
                bands = np.zeros((500, 32))
                bands[:, 5] = 1
                bands[80:80 + hiss, 22:26] = .8
                bands[80 + hiss:80 + round(held * 50), 3] = 1
                pred, _ = ctc.overlay([row], {0: (trace, np.zeros(3))}, [[]], 10, bands=bands)
                self.assertAlmostEqual(pred[0][-1]["end"], 1.6 + held, delta=.05)

    def test_fricative_needs_broadband_evidence(self):
        for sound, width, expected in (("shi", 16, .34), ("shi", 1, .4), ("ba", 16, .4)):
            bands = np.zeros((50, 32))
            bands[17:20, 16:16 + width] = .1
            bands[20:23, 0] = 1
            words = [dict(text="甲", start=.1, end=.4), dict(text="乙", start=.4, end=.6)]
            with patch("resonance.lyric_words.readings", return_value=["jia", sound]):
                _consonants(words, bands, 0)
            self.assertEqual(words[1]["start"], expected)
            self.assertEqual(words[0]["end"], expected)

    def test_audio_tail_keeps_all_frames_and_cancels(self):
        with TemporaryDirectory() as folder, patch.object(ctc, "_session") as make:
            make.return_value.run.return_value = np.zeros((1, 173, 1000), np.float32), None
            path = Path(folder) / "silence.wav"
            for seconds in (5.96, 11.92):
                with wave.open(str(path), "wb") as audio:
                    audio.setparams((1, 2, 16000, 0, "NONE", ""))
                    audio.writeframes(bytes(round(seconds * 16000) * 2))
                actual = ctc.infer(None, path, seconds)
                self.assertEqual(actual.shape, (round(seconds / .04), 1000))
            progress = []
            self.assertIsNone(ctc.infer(None, path, seconds, lambda: not progress, progress.append))
            self.assertEqual(len(progress), 1)

    def test_cache_stores_only_numeric_alignment_and_rejects_damage(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        key = "a" * 64
        track = dict(path="check.wav", duration=4, title="", artist="", album="")
        rows = [dict(text="甲乙"), dict(text="丙丁")]
        pack = Mock()
        pack.files.return_value = ("model", "vocab")
        args = folder, key, pack, track, rows, None, lambda: True, lambda _: None
        with patch.object(ctc, "vocabulary", return_value=VOCAB), patch.object(
                ctc, "infer", return_value=scores((8, 1), (25, 2), (64, 3), (78, 4))) as infer:
            found, _ = ctc.recognize(*args)
            file = folder / (key + ".json")
            self.assertEqual(found, [.4, 2.64])
            self.assertNotIn("check", file.read_text())
            self.assertNotIn("\\u", file.read_text())
            self.assertEqual(ctc.recognize(*args)[0], found)
            infer.assert_called_once()
            file.write_text("[[2,1],{}]")
            self.assertEqual(ctc.recognize(*args)[0], found)
            self.assertEqual(infer.call_count, 2)

    def test_editor_and_playback_respect_native_and_manual_timings(self):
        folder = self.enterContext(TemporaryDirectory())
        timing = LyricTiming(folder)
        timing.pack.status = Mock(return_value={"installed": True})
        track = dict(path="fake.wav", duration=4, id=123, size=2)
        native = [dict(text="甲乙", start=.5, end=1)]
        rows = [dict(text="甲乙", start=.5, end=1, words=native), dict(text="丙丁", start=2, end=4)]
        doc = dict(synced=True, source="test", lines=rows)
        timing_key = timing.apply(track, doc, None)["timingKey"]
        with patch("resonance.lyric_timing.resolve_source", return_value=(doc, False)), patch.object(
                ctc, "recognize", return_value=(None, {1: (np.array([2.6, 3.3]), np.zeros(2))})) as run, patch(
                "resonance.lyric_alignment.audio_features", return_value=np.zeros((200, 32))):
            timing.edit(track, None, None, dict(key=timing_key, action="save", starts=[.5, 2.6]))
            pending = timing.apply(track, doc, None)
            disabled = timing.apply(track, doc, None, dict(mandarinTiming=False))
            self.assertNotEqual(pending["analysisKey"], disabled["analysisKey"])
            timing.analyze(track, None, None, pending["analysisKey"], {}, lambda: True)
            self.assertEqual(run.call_args.args[4][1]["start"], 2.6)
            result = timing.apply(track, doc, None)
            self.assertEqual(result["lines"][0]["words"], native)
            self.assertEqual(result["lines"][1]["start"], 2.6)
            self.assertEqual(result["lines"][1]["estimatedWords"][1]["start"], 3.3)
            timing.analyze(track, None, None, disabled["analysisKey"], dict(mandarinTiming=False), lambda: True)
            run.assert_called_once()
