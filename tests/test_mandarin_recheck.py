"""Second-pass Mandarin CTC checks without an installed model, GPU or music."""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from resonance import mandarin_ctc as ctc
from resonance.english_ctc import Traces


class MandarinRecheckTests(unittest.TestCase):
    def setUp(self):
        self.track = {"path": "local.wav", "duration": 12.}
        self.pack = Mock()
        self.pack.files.return_value = Path("model"), Path("vocabulary")
        self.gpu = Mock()
        self.gpu.try_infer.side_effect = self.run_optional
        self.peaks = np.array([125, 140, 155])
        self.scores = np.full(3, -.5)
        self.times = self.peaks * .04 + .08
        self.weak = np.full(3, -6.)
        self.row = {"text": "甲乙丙", "start": 4.8, "end": 6.75}
        vocab = {"▁" + "".join(ctc._byte(b) for b in ch.encode()): i for i, ch in enumerate("甲乙丙", 1)}
        self.enterContext(patch.object(ctc, "vocabulary", return_value=vocab))
        self.enterContext(patch.object(ctc, "_homophones", return_value={}))
        self.enterContext(patch.object(ctc, "readings", side_effect=lambda chars: [""] * len(chars)))
        self.enterContext(patch.object(ctc, "_features", side_effect=lambda wave: wave[::640]))
        self.decode = self.enterContext(patch.object(ctc, "audio_windows", side_effect=self.windows))
        self.cpu = self.enterContext(patch.object(ctc, "_session"))
        self.addCleanup(self.cpu.assert_not_called)

    def windows(self, path, active, *, hop):
        # Each 40 ms sample carries its absolute frame number. The real decoder
        # tiles five-second segments with one second of context on each side.
        self.assertEqual(hop, 640)
        for start in range(0, 300, 125):
            frames = np.arange(start - 25, start + 150, dtype=np.float32)
            yield np.repeat(frames / 32768, hop), min(125, 300 - start)

    def run_optional(self, run, active, *, optional=False):
        self.assertTrue(optional)
        return run(self.predict)

    def predict(self, frames):
        self.assertEqual(frames.shape, (1, 175))
        scores = np.full((1, 173, 4), -12., np.float32)
        scores[0, :, 0] = 0
        for i, peak in enumerate(self.peaks):
            hit = frames[0, :173] == peak
            scores[0, hit, 0] = -5
            scores[0, hit, i + 1] = self.scores[i]
        return scores

    def check(self, *, row=None, traces=None, offset=0, active=lambda: True):
        return ctc.recheck(self.gpu, self.pack, self.track, [row or self.row],
                           traces if traces is not None else {0: (self.times, self.weak)}, offset, active)

    def test_two_tiles_and_signed_offsets_preserve_the_lyric_clock_and_input(self):
        for offset in (-.37, .37):
            with self.subTest(offset=offset):
                row = dict(self.row, start=4.8 + offset, end=6.75 + offset)
                old = self.times + offset + [.08, -.08, .24]
                original = old.copy()
                traces = {0: (old, self.weak.copy())}
                changes = self.check(row=row, traces=traces, offset=offset)
                self.assertEqual(set(changes), {0})
                np.testing.assert_allclose(changes[0][0], self.times + offset)
                np.testing.assert_allclose(changes[0][1], self.scores)
                np.testing.assert_array_equal(traces[0][0], original)
                np.testing.assert_array_equal(traces[0][1], self.weak)

    def test_short_tail_can_use_last_tile_with_no_successor(self):
        self.peaks += 140
        self.times += 5.6
        row = dict(self.row, start=10.4, end=12.)
        np.testing.assert_allclose(self.check(row=row)[0][0], self.times)

    def test_maximum_length_stops_decoding_as_soon_as_the_cue_is_complete(self):
        def limited(*args, **kwargs):
            windows = self.windows(*args, **kwargs)
            yield next(windows)
            yield next(windows)
            self.fail("read past the last requested window")

        self.decode.side_effect = limited
        result = self.check(row=dict(self.row, start=4., end=10.4))
        np.testing.assert_allclose(result[0][0], self.times)

    def test_cancel_during_inference_discards_results(self):
        current = True
        predict = self.predict

        def cancel(frames):
            nonlocal current
            current = False
            return predict(frames)

        self.predict = cancel
        self.assertEqual(self.check(active=lambda: current), {})
        self.assertFalse(current)

    def test_reject_large_median_or_single_outlier_and_weak_or_worse_scores(self):
        for delta in ([0, .12, .12], [0, 0, .28]):
            with self.subTest(delta=delta):
                self.assertEqual(self.check(traces={0: (self.times + delta, self.weak)}), {})
        self.scores[:] = -5  # higher mean, still not credible
        self.assertEqual(self.check(), {})
        self.scores[:] = [-3.5, -3.5, -5.]  # credible, but lower mean
        self.assertEqual(self.check(traces={0: (self.times, np.array([-3., -4., -4.]))}), {})

    def test_ineligible_lines_skip_the_decoder_and_provider(self):
        weak = {0: (self.times, self.weak)}
        for row, traces in (
            (self.row, Traces({}, weak)),
            (dict(self.row, words=[{"text": "甲乙丙", "start": 4.8, "end": 6.1}]), weak),
            (dict(self.row, text="one two three"), weak),
            (dict(self.row, text="甲乙"), weak),
            (dict(self.row, text="甲"), {0: (self.times[:1], self.weak[:1])}),
            (dict(self.row, end=11.21), weak),
            (dict(self.row, end=4.84), weak),
            (self.row, {0: (self.times, self.weak[:2])}),
            (self.row, {0: (self.times, self.scores)}),
        ):
            with self.subTest(row=row):
                self.assertEqual(self.check(row=row, traces=traces), {})
        self.decode.assert_not_called()
        self.gpu.try_infer.assert_not_called()

    def test_cancel_or_missing_gpu_never_retries_on_cpu(self):
        self.assertEqual(self.check(active=lambda: False), {})
        self.gpu.try_infer.assert_not_called()
        self.pack.files.assert_not_called()
        self.gpu.try_infer.side_effect = None
        self.gpu.try_infer.return_value = None
        self.assertEqual(self.check(), {})
        self.decode.assert_not_called()
        self.gpu.try_infer.side_effect = self.run_optional
        self.pack.files.return_value = None
        self.assertEqual(self.check(), {})
        self.decode.assert_not_called()
