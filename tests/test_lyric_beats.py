"""Tempo tests use synthetic scalar envelopes, no recordings or decoder."""

import unittest

import numpy as np

from resonance.lyric_beats import estimate_bpm


def pulses(bpm, fps, duration=48):
    rng = np.random.default_rng(13)
    envelope = rng.uniform(.04, .10, round(fps * duration))
    decay = np.exp(-np.arange(round(fps * .15)) / (.04 * fps))
    for index, t in enumerate(np.arange(.2, duration, 60 / bpm)):
        start = round((t + rng.normal(0, .008)) * fps)
        beat = envelope[start:start + len(decay)]
        beat += decay[:len(beat)] * (1 if index % 4 == 0 else .65)
    return envelope


class BeatTests(unittest.TestCase):
    def test_stable_rhythm_at_different_frame_rates(self):
        for bpm, fps in [(60, 200), (88, 344.53), (120, 35), (128, 1400), (175, 70), (200, 43)]:
            with self.subTest(bpm=bpm, fps=fps):
                self.assertAlmostEqual(estimate_bpm(pulses(bpm, fps), fps), bpm, delta=1)

    def test_skip_unreliable_signals(self):
        rng = np.random.default_rng(7)
        for signal in (np.zeros(6000), np.ones(6000), rng.random(9000),
                       1 + .001 * pulses(120, 100), pulses(80, 100, 4), [np.nan] * 900):
            self.assertIsNone(estimate_bpm(signal, 100))

    def test_reject_tempo_changes(self):
        for sequence in [(76, 118), (80, 160), (90, 112, 138, 162), (120, 87, 140, 93)]:
            with self.subTest(tempos=sequence):
                signal = np.concatenate([pulses(b, 100, 24) for b in sequence])
                self.assertIsNone(estimate_bpm(signal, 100))


if __name__ == "__main__":
    unittest.main()
