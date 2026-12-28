"""Synthetic, non-musical signals for the offline lyric timing estimator."""

import tempfile
import unittest
import wave
from itertools import pairwise
from pathlib import Path

import numpy as np

from resonance.lyric_alignment import align_audio


class LyricAlignmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "合成信号.wav"

    def write(self, data, rate=8000):
        with wave.open(str(self.file), "wb") as stream:
            stream.setparams((1 if data.ndim == 1 else data.shape[1], 2, rate, 0, "NONE", ""))
            stream.writeframes((data * 16000).astype("<i2").tobytes())

    def align(self, lines, duration=0):
        return align_audio(str(self.file), lines, duration)

    def test_title_and_credits_do_not_consume_onsets(self):
        t = np.arange(8000 * 16) / 8000
        carrier = np.sin(2 * np.pi * 337 * t)
        credits = ["测试标题", "词：甲", "曲: 乙", "原唱：丙", "翻唱：丁"]
        for start in (0, 7):
            self.write(carrier * (((t >= start) & (t < start + 2)) | ((t >= 12) & (t < 14))))
            times = self.align(credits + ["第一行", "第二行"])
            self.assertEqual(len(times), 7)
            self.assertTrue(all(a < b for a, b in pairwise(times)))
            np.testing.assert_allclose(times[-2:], [start, 12], atol=0.08)

    def test_regular_phrases_with_secondary_attacks_and_a_long_break(self):
        t = np.arange(8000 * 62) / 8000
        starts = [4 + i * 3.2 + (10 if i >= 7 else 0) for i in range(14)]
        envelope = np.zeros_like(t)
        for start in starts:
            envelope[(t >= start) & (t < start + 1.3)] = 1
            envelope[(t >= start + 1.6) & (t < start + 2.45)] = 0.55
        self.write(np.sin(2 * np.pi * 293 * t) * envelope)
        lines = ["段落甲", "短句", "长一些的测试文本", "甲", "第一段", "第二段", "收尾"]
        times = self.align(lines + lines)
        np.testing.assert_allclose(times, starts, atol=0.08)

    def test_uneven_phrases_with_intro_interlude_and_outro(self):
        # Include a long interlude, a quiet last phrase and a click in the intro.
        t = np.arange(8000 * 20) / 8000
        y = np.zeros_like(t)
        y[3000] = 0.95
        for start, end, level in [(2.1, 2.9, 0.8), (3.6, 7.7, 1), (15.35, 17.4, 0.25)]:
            y += level * np.sin(2 * np.pi * 287 * t) * ((start <= t) & (t < end))
        self.write(y)
        times = self.align(["好", "这是一句比较长的测试文本", "おやすみ"], 20)
        np.testing.assert_allclose(times, [2.1, 3.6, 15.35], atol=0.08)
        self.assertTrue(all(type(time) is float for time in times))

    def test_stereo_with_continuous_accompaniment(self):
        rate = 44100
        t = np.arange(rate * 12) / rate
        # Constant in-band carrier and louder, changing side signal. Only
        # the centre signal has sustained phrases after 2.7 and 8.6 s.
        side = 0.75 * np.sin(2 * np.pi * 1070 * t) * (t % 1 < 0.5)
        centre = 0.4 * np.sin(2 * np.pi * 630 * t)
        for start, end in [(2.7, 5.5), (8.6, 10.5)]:
            centre += 0.55 * np.sin(2 * np.pi * 270 * t) * ((start <= t) & (t < end))
        self.write(np.column_stack((centre + side, centre - side)), rate)
        np.testing.assert_allclose(self.align(["안녕", "hello"]), [2.7, 8.6], atol=0.08)

    def test_spectral_changes_without_silence(self):
        t = np.arange(8000 * 7) / 8000
        frequency = np.select([t < 2.2, t < 3.1], [225, 475], 925)
        self.write(np.sin(2 * np.pi * frequency * t))
        np.testing.assert_allclose(self.align(["one", "two", "three"]), [0, 2.2, 3.1], atol=0.08)

    def test_quiet_instrumental_attacks_before_louder_phrases(self):
        t = np.arange(8000 * 10) / 8000
        lead = np.sin(2 * np.pi * 501 * t) * (((2 <= t) & (t < 3)) | ((6 <= t) & (t < 7)))
        backing = 0.3 * np.sin(2 * np.pi * 263 * t) * (t % 2 > 1)
        self.write(lead + backing)
        np.testing.assert_allclose(self.align(["重复", "重复"]), [2, 6], atol=0.08)
        self.write(lead + np.random.default_rng(42).normal(0, 0.05, len(t)))
        np.testing.assert_allclose(self.align(["重复", "重复"]), [2, 6], atol=0.08)

    def test_short_pause_on_decoder_block_boundary_and_single_line(self):
        t = np.arange(8000 * 10) / 8000
        carrier = np.sin(2 * np.pi * 540 * t)
        # The 5.12 s onset sits at the first resampler block boundary.
        self.write(carrier * ((t < 4.92) | (t >= 5.12)))
        np.testing.assert_allclose(self.align(["一", "二"]), [0, 5.12], atol=0.08)
        self.write(carrier * (t >= 5.12))
        np.testing.assert_allclose(self.align(["一"]), [5.12], atol=0.08)

    def test_length_and_order_resolve_ambiguous_boundary(self):
        t = np.arange(8000 * 8) / 8000
        self.write(np.sin(2 * np.pi * 310 * t) * (t % 2 < 1.45))
        for short, long in [("我", "一二三四五六七八"), ("I", "several separate test words")]:
            with self.subTest(short=short):
                np.testing.assert_allclose(self.align([short, long]), [0, 2], atol=0.08)
                np.testing.assert_allclose(self.align([long, short]), [0, 6], atol=0.08)

    def test_rejects_silence_noise_and_no_distinct_onsets(self):
        t = np.arange(8000 * 4) / 8000
        for signal in [
            np.zeros_like(t),
            np.random.default_rng(41).normal(0, 0.1, len(t)),
            np.sin(2 * np.pi * 315 * t),
            np.sin(2 * np.pi * 60 * t) * (0.6 + 0.4 * np.cos(4 * np.pi * t)),
        ]:
            self.write(signal)
            with self.assertRaisesRegex(ValueError, "乐句"):
                self.align(["first", "second"])

    def test_reports_bad_files_times_and_lyrics(self):
        with self.assertRaisesRegex(ValueError, "音频"):
            self.align(["测试"])
        self.file.write_bytes(b"not audio")
        with self.assertRaisesRegex(ValueError, "音频"):
            self.align(["测试"])
        self.write(np.zeros(24000))
        for duration in (float("nan"), float("inf"), -2, True, 10, 1201):
            with self.assertRaisesRegex(ValueError, "时长|分钟"):
                self.align(["测试"], duration)
        for lines in ([], ["  "], ["a", None], ["一"] * 50):
            with self.assertRaisesRegex(ValueError, "歌词"):
                self.align(lines, 3)
