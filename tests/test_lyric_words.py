"""Synthetic, non-musical signals for word timing."""

import unittest
from copy import deepcopy
from itertools import pairwise

import numpy as np

from resonance.lyric_alignment import _bands
from resonance.lyric_words import _guided_starts, align_words


def cue(text, start=0, end=5, **extra):
    return dict(start=start, end=end, text=text, **extra)


def bursts(*intervals):
    bands = np.zeros((250, 32), dtype=np.float32)
    for start, end in intervals:
        bands[round(start * 50):round(end * 50), 3] = 1
    return bands


class LyricWordsTests(unittest.TestCase):
    def test_calibration_uses_shifted_audio_but_keeps_source_timebase(self):
        bands = bursts((0.12, 0.32), (0.6, 1.4), (1.8, 2.36))
        words, = align_words([cue("三字句", 0.5)], bands, 5, offset=0.5)
        np.testing.assert_allclose([w["start"] for w in words], [0.62, 1.1, 2.3], atol=0.04)

    def test_rounded_guide_cannot_start_a_word_past_the_final_frame(self):
        result = _guided_starts(np.array([0, 20, 39.9]), np.array([0, 20]), np.ones(2), 0, 40)
        self.assertEqual(result, [])

    def test_dense_syllables_get_soft_timing_only_inside_active_audio(self):
        lines = [cue("甲乙丙丁戊己", end=2), cue("未唱到", 2, 4), cue("纯音乐，请欣赏", 4)]
        bands = bursts((0.1, 0.6), (0.9, 1.5), (4, 4.3), (4.4, 4.8))
        words, silent, instrumental = align_words(lines, bands, 5)
        self.assertEqual(len(words), 6)
        self.assertFalse(silent or instrumental)
        self.assertTrue(all(0.1 <= w["start"] < w["end"] <= 1.5 for w in words))
        self.assertTrue(all(w["end"] <= v["start"] for w, v in pairwise(words)))

    def test_moves_with_uneven_attacks_and_stops_at_rests(self):
        lines = [cue("三字句")]
        for middle in (0.46, 1.2):
            bands = bursts((0.12, 0.32), (middle, 1.48), (1.8, 2.36), (3.8, 4.9))
            words, = align_words(lines, bands, 5)
            np.testing.assert_allclose([w["start"] for w in words], [0.12, middle, 1.8], atol=0.04)
            np.testing.assert_allclose([w["end"] for w in words], [0.32, 1.48, 2.36], atol=0.04)

    def test_backing_after_a_phrase_does_not_pull_its_last_words_into_the_break(self):
        lines = [cue("甲乙丙丁戊己", end=7.2), cue("未唱到", 7.2, 8), cue("未唱到", 8, 10)]
        for joined in (False, True):
            with self.subTest(joined=joined):
                # Six clean attacks or three legato pairs needing soft timing.
                bands = np.zeros((500, 32), dtype=np.float32)
                for i in range(0, 6, 2 if joined else 1):
                    left = 20 * i
                    bands[left:left + (34 if joined else 14), 2 + i] = 1
                clean = align_words(lines, bands, 10)[0]
                self.assertEqual(len(clean), 6)
                self.assertAlmostEqual(clean[-1]["end"], 2.28)
                # The interlude is still audible and includes percussive clicks.
                bands[114:360, 21] = 0.35
                bands[122:360:22, 24] = 1
                self.assertEqual(align_words(lines, bands, 10)[0], clean)
                self.assertEqual(lines[0]["end"], 7.2)

    def test_equal_level_backing_needs_an_extra_attack_after_the_last_word(self):
        lines = [cue("甲乙丙丁戊己", end=7.2), cue("未唱到", 7.2, 8), cue("未唱到", 8, 10)]
        bands = np.zeros((500, 32), dtype=np.float32)
        for i in range(6):
            left = i * 20
            bands[left:left + 14, 2 + i] = 1
        clean = align_words(lines, bands, 10)[0]
        self.assertEqual(len(clean), 6)
        bands[114:360, 21] = 1  # New sustained tone, no intervening silence.
        self.assertEqual(align_words(lines, bands, 10)[0], clean)
        bands[114:360, 21] = 0
        bands[114:240, 7] = 1  # The last syllable itself is held instead.
        held = align_words(lines, bands, 10)[0]
        self.assertEqual(held[:-1], clean[:-1])
        self.assertAlmostEqual(held[-1]["end"], 4.8)

    def test_soft_timing_checks_beyond_its_budget_for_a_late_drop(self):
        # With three characters the fallback budget is just over two seconds,
        # leaving less than a second to detect the trailing accompaniment.
        lines = [cue("甲乙丙", end=4), cue("未唱到", 4, 4.5), cue("未唱到", 4.5, 5)]
        bands = bursts((0, 0.7))
        bands[35:75, 7] = 1
        bands[75:200, 21] = 0.35
        words = align_words(lines, bands, 5)[0]
        self.assertEqual(len(words), 3)
        self.assertAlmostEqual(words[-1]["end"], 1.5)

    def test_held_final_vowel_and_quiet_last_attack_survive_a_long_gap(self):
        bands = bursts((0, 0.3), (0.5, 0.78), (1, 3.1))
        for quiet in (False, True):
            with self.subTest(quiet=quiet):
                if quiet:
                    bands[50:155, 3] = 0.45
                bands[155:, 21] = 0.22
                words, = align_words([cue("甲乙丙")], bands, 5)
                self.assertEqual([w["start"] for w in words], [0, 0.5, 1])
                self.assertAlmostEqual(words[-1]["end"], 3.1)

    def test_long_final_note_keeps_earlier_attacks_and_stops_before_outro(self):
        bands = np.zeros((500, 32), dtype=np.float32)
        bands[:15, 2] = 1
        bands[25:42, 5] = 1
        bands[50:315, 3] = 1
        bands[315:, 20] = .25
        words, = align_words([cue("甲乙丙", end=10)], bands, 10)
        np.testing.assert_allclose([w["start"] for w in words], [0, .5, 1], atol=.04)
        self.assertAlmostEqual(words[-1]["end"], 6.3, delta=.06)

    def test_continuous_spectral_changes_over_a_stereo_bed(self):
        t = np.arange(5 * 8000) / 8000
        centre = 0.25 * np.sin(2 * np.pi * 1060 * t)
        for start, end, freq in [(0.6, 0.9, 280), (0.9, 2.1, 470), (2.1, 2.6, 730)]:
            centre += 0.5 * np.sin(2 * np.pi * freq * t) * ((start <= t) & (t < end))
        side = 0.8 * np.sin(2 * np.pi * 1550 * t) * (t % 0.3 < 0.15)
        bands = _bands(np.array([centre + side, centre - side]))
        words, = align_words([cue("one two three", 0.55)], bands, 5)
        np.testing.assert_allclose([w["start"] for w in words], [0.6, 0.9, 2.1], atol=0.04)
        self.assertAlmostEqual(words[-1]["end"], 2.6, delta=0.04)

    def test_exact_display_text_and_joined_characters(self):
        bands = bursts((0, 0.3), (0.52, 1), (1.12, 1.78), (2, 2.34))
        text = "「甲，きょ  don't  cafe\u0301！」"
        words, = align_words([cue(text)], bands, 5)
        self.assertEqual([w["text"] for w in words], ["「甲，", "きょ  ", "don't  ", "cafe\u0301！」"])
        self.assertEqual("".join(w["text"] for w in words), text)

    def test_only_interpolates_within_neighbouring_attacks(self):
        bands = bursts((0, 0.84), (1.4, 1.6), (1.82, 2.44))
        words, = align_words([cue("甲乙丙丁")], bands, 5)
        self.assertEqual(len(words), 4)
        self.assertTrue(0.2 < words[1]["start"] < 0.7)
        self.assertEqual(words[1]["end"], 0.84)
        self.assertEqual([word["start"] for word in words[2:]], [1.4, 1.82])
        self.assertEqual(align_words([cue("甲乙丙丁戊")], bands, 5), [[]])

    def test_extra_weak_attack_does_not_displace_strong_onsets(self):
        bands = bursts((0, 0.28), (0.5, 0.88), (1, 1.32), (1.5, 1.9))
        bands[16:22, 12] = 0.32
        words, = align_words([cue("甲乙丙丁")], bands, 5)
        self.assertEqual([word["start"] for word in words], [0, 0.5, 1, 1.5])

    def test_later_repeat_guides_an_ambiguous_line_but_never_silence(self):
        # The first rendition joins two syllables. Use the later, clearer
        # rendition for the missing attack and keep the two local anchors.
        bands = bursts((0.12, 0.8), (1.12, 1.55), (3.08, 3.36), (3.56, 3.84), (4.08, 4.6))
        text = "三字句"
        first, silent, last = align_words([cue(text, 0, 1.6), cue(text, 1.6, 3), cue(text, 3)], bands, 5)
        self.assertFalse(silent)
        self.assertEqual(len(last), 3)
        np.testing.assert_allclose([w["start"] for w in first], [0.12, 0.56, 1.12], atol=0.04)

    def test_similar_metre_stops_before_interlude(self):
        samples = bursts((0.12, 0.3), (0.48, 0.72), (1, 1.5))
        bands = np.concatenate([samples[:100], samples[:100], bursts((0.1, 0.8), (1, 1.5), (3.6, 4.6))])
        lines = [cue("甲乙丙", 0, 2), cue("丁戊己", 2, 4), cue("庚辛壬", 4, 9)]
        words = align_words(lines, bands, 9)[-1]
        self.assertEqual("".join(w["text"] for w in words), "庚辛壬")
        self.assertLess(words[-1]["end"], 6)

    def test_skips_ambiguous_lines_and_preserves_source_words(self):
        bands = bursts((0, 0.3), (0.42, 0.8), (1.1, 1.4), (2, 2.3),
                       (2.42, 2.8), (3, 3.4), (3.6, 4.2))
        lines = [cue("甲乙"), cue("丙丁", 1), cue("A B", 2, words=[{"text": "source"}]),
                 cue("左右", 3.003)]
        original = deepcopy(lines)
        untouched = bands.copy()
        rows = align_words(lines, bands, 3.92)
        self.assertEqual([len(row) for row in rows], [2, 0, 0, 2])
        self.assertGreaterEqual(rows[-1][0]["start"], 3.003)
        self.assertEqual(rows[-1][-1]["end"], 3.92)
        self.assertEqual(lines, original)
        np.testing.assert_array_equal(bands, untouched)

    def test_no_text_only_fallback_or_artificial_onset_at_cue_start(self):
        rng = np.random.default_rng(13)
        for bands in (
            bursts(), bursts((0, 2.6)), bursts((0, 0.02), (1, 1.02)),
            bursts((0, 0.3), (0.6, 1), (1.2, 1.5)),
            bursts((0.9, 1.2), (1.4, 2)),
            bursts(*[(i * 0.2, i * 0.2 + 0.12) for i in range(25)]),
            rng.random((250, 32)), np.full((250, 32), np.nan),
        ):
            self.assertEqual(align_words([cue("甲乙")], bands, 5), [[]])
        sustained = bursts((0, 1.2), (1.42, 2.7))
        self.assertEqual(align_words([cue("甲乙", 0.6)], sustained, 5), [[]])

    def test_credits_and_out_of_range_cues(self):
        bands = bursts((0, 0.3), (0.6, 1.12))
        for row in (cue("作曲：乙"), cue("…"), cue("甲" * 250), cue("甲乙", end=0.12),
                    cue("甲乙", start=6), cue("甲乙", end=float("nan"))):
            self.assertEqual(align_words([row], bands, 5), [[]])
