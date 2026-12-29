"""Offline Mandarin phrase estimation on synthetic centre-band envelopes."""

import unittest
from unittest.mock import patch

import numpy as np

from resonance import lyric_alignment as alignment


class ChineseLineTests(unittest.TestCase):
    def setUp(self):
        self.lines = ["这是一段测试", "检查下一句话", "查看时间位置", "测量听觉线索"]

    def fixture(self, count):
        # Four changing bands per phrase. The single-band instrumental
        # pulses before and after are louder and follow the same metre.
        cues = 250 + np.arange(count) * 140
        bands = np.zeros((cues[-1] + 350, 32), dtype=np.float32)
        for start in range(0, 200, 35):
            bands[start:start + 20, 1] = 2
            tail = start + cues[-1] + 150
            bands[tail:tail + 20, 1] = 2
        for start in cues:
            i = np.arange(start, start + 90)
            bands[i, 1 + i // 4 % 2] = 0.8
            bands[i, 7 + i // 3 % 2] = 0.5
            bands[i, 12 + i // 2 % 3] = 0.35
            bands[i, 22] = 0.3
        return bands, cues / 50

    def align(self, lines, bands):
        return alignment.align_audio("", lines, len(bands) / 50, features=lambda: bands)

    def test_loud_intro_does_not_shift_lyrics_or_change_shared_word_frames(self):
        # Exercise both the short-path and strong-period algorithms.
        for repeats in (1, 3):
            with self.subTest(repeats=repeats):
                lines = self.lines * repeats
                bands, expected = self.fixture(len(lines))
                bands.setflags(write=False)
                times = self.align(["测试", "作词：甲"] + lines, bands)
                np.testing.assert_allclose(times[2:], expected, atol=0.08)
                self.assertTrue(np.all(np.diff(times) > 0))

    def test_weak_or_static_spectrum_keeps_the_existing_estimator(self):
        bands = np.zeros((800, 32), np.float32)
        for start in (100, 280, 460, 640):
            bands[start:start + 70, 3] = 1
        self.assertIsNone(alignment._vocal_motion(bands, 4))
        np.testing.assert_allclose(self.align(self.lines, bands), [2, 5.6, 9.2, 12.8], atol=0.08)

    def test_too_few_surviving_peaks_keeps_original_result(self):
        bands, _ = self.fixture(4)
        reference = alignment._path(self.lines, bands)[0]
        with patch.object(alignment, "_vocal_motion", return_value=(np.zeros_like(bands), np.zeros(len(bands)))):
            self.assertEqual(self.align(self.lines, bands), reference)

    def test_non_chinese_lines_bypass_spectral_refinement(self):
        bands, _ = self.fixture(4)
        with patch.object(alignment, "_vocal_motion") as detector:
            for lines in (["one", "two", "three", "four"], ["漢字と仮名"] * 4):
                self.assertEqual(self.align(lines, bands), alignment._path(lines, bands)[0])
            detector.assert_not_called()
