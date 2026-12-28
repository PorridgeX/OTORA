"""Offline checks for rejecting clearly wrong online timelines."""

import unittest

import numpy as np

from resonance.lyric_fit import timing_fit


class TimingFitTests(unittest.TestCase):
    def setUp(self):
        self.bands = np.zeros((2400, 32))
        self.times = range(1, 42, 3)
        for start in self.times:
            self.bands[start * 50:start * 50 + 18, 4] = 1

    def fit(self, delta, count=14):
        lines = [{"text": "测试行", "start": t + delta} for t in self.times[:count]]
        return timing_fit(lines, self.bands, 48)

    def test_consistent_lead_is_accepted_and_shifted_timeline_can_be_replaced(self):
        early = self.fit(-0.3)
        shifted = self.fit(1.3)
        self.assertFalse(early.suspect)
        self.assertTrue(shifted.suspect)
        self.assertTrue(early.improves(shifted))
        self.assertFalse(shifted.improves(early))

    def test_sparse_cues_and_silence_do_not_trigger_network_retries(self):
        self.assertFalse(self.fit(1.3, count=4).suspect)
        self.bands[:] = 0
        self.assertFalse(self.fit(0).suspect)
        self.assertTrue(self.fit(10).suspect)
