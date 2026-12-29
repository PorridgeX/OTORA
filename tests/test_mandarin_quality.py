"""Conservative cue mismatch diagnostics, with synthetic numeric anchors only."""

import unittest

import numpy as np

from resonance.lyric_alignment import _FPS
from resonance.mandarin_ctc import timing_warning


class TimingWarningTests(unittest.TestCase):
    def setUp(self):
        self.track = {"duration": 54}
        self.lines = [{"text": "甲乙丙丁戊己", "start": 4 * i + 4, "end": 4 * i + 8} for i in range(12)]
        self.traces = {i: (row["start"] + np.arange(6) * .36, np.full(6, -.5))
                       for i, row in enumerate(self.lines)}

    def bands(self, shift=0):
        bands = np.zeros((self.track["duration"] * _FPS, 32))
        for row in self.lines:
            onset = round((row["start"] + shift) * _FPS)
            bands[onset:onset + _FPS, 5] = 1
        return bands

    def test_widespread_misses_but_not_normal_pickups_or_few_bad_lines(self):
        for times, _ in self.traces.values():
            times += .3
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces))
        for i in range(3):
            self.traces[i][0][:] += .8
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces))
        for i in range(3, 10):
            self.traces[i][0][:] += .8
        before = self.traces[0][0].copy()
        warning = timing_warning(self.track, self.lines, self.traces, bands=self.bands(1.1))
        self.assertEqual(warning, {"checked": 12, "suspect": 10})
        np.testing.assert_array_equal(before, self.traces[0][0])

    def test_excludes_credits_non_han_native_and_short_lines(self):
        for times, _ in self.traces.values():
            times += 1
        self.lines[0]["text"] = "作词：甲乙丙丁"
        self.lines[1]["text"] = "a b c d e f"
        self.lines[2]["words"] = [{"start": 12, "end": 12.4, "text": "甲"}]
        self.lines[3]["text"] = "甲乙"
        self.traces[3] = (np.array([17., 17.5]), np.zeros(2))
        self.assertEqual(timing_warning(self.track, self.lines, self.traces), {"checked": 8, "suspect": 8})
        del self.traces[8]
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces))

    def test_weak_words_need_independent_evidence_and_respect_offsets(self):
        for _, quality in self.traces.values():
            quality[2:] = -10
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces))
        # The apparent two-second disagreement vanishes when the audio clock
        # accounts for a previously corrected whole-song offset.
        bands = self.bands(-2)
        self.assertEqual(timing_warning(self.track, self.lines, self.traces, bands=bands),
                         {"checked": 12, "suspect": 12})
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces, offset=2, bands=bands))

    def test_clipped_openings(self):
        for times, quality in self.traces.values():
            quality[:2] = -8
            times[:2] = times[0] + np.array([-.14, -.04])
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces, bands=self.bands(-.3)))
        for _, quality in self.traces.values():
            quality[2] = -8
        self.assertEqual(timing_warning(self.track, self.lines, self.traces, bands=self.bands(-1.2)),
                         {"checked": 12, "suspect": 12})

    def test_no_false_warning_for_silence_or_total_model_failure(self):
        self.assertIsNone(timing_warning(self.track, self.lines, {}))
        for times, _ in self.traces.values():
            times += 1
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces, bands=self.bands() * 0))
        for _, quality in self.traces.values():
            quality[:] = -12
        self.assertIsNone(timing_warning(self.track, self.lines, self.traces, bands=self.bands(1.5)))
