"""Synthetic transcripts for transferring local lyric and speech timestamps."""

import unittest
from itertools import pairwise

from resonance.lyric_anchors import align_reference


def cues(*rows):
    return [{"text": text, "start": start} for start, text in rows]


class LyricAnchorTests(unittest.TestCase):
    def test_repeated_chorus_uses_verse_context_and_skips_extra_speech(self):
        lines = ["玻璃巷", "雾船", "玻璃巷", "浮标", "玻璃巷"]
        reference = cues(
            (1, "报时"),
            (4, "玻璃巷"),
            (13, "雾船"),
            (20, "玻璃巷"),
            (25, "旁白"),
            (37, "浮标"),
            (48, "玻璃巷"),
        )
        self.assertEqual(
            align_reference(lines, reference, 60),
            {"starts": [4, 13, 20, 37, 48], "matched": [True] * 5},
        )

    def test_mixed_scripts_words_and_segment_boundaries(self):
        lines = ["Ｐａｐｅｒ—Boat!", "薄雲、白波", "风起", "落帆"]
        reference = cues((2, "paper"), (3, " boat"), (6, "薄雲"), (7, "白 波"))
        reference.append({"text": "风 起，落帆", "start": 10, "end": 14})
        result = align_reference(lines, reference, 27)
        self.assertEqual(result["starts"], [2, 6, 10, 12])
        self.assertEqual(result["matched"], [True] * 4)

    def test_missing_end_uses_next_start_and_overlap_is_clipped(self):
        reference = cues((20, "五六"), (8, "一二"), (12, "三四"))
        reference[-1]["end"] = 30
        result = align_reference(list("一二三四五六"), reference, 24)
        self.assertEqual(result["starts"], [8, 10, 12, 16, 20, 22])
        self.assertEqual(reference[0]["start"], 20)

    def test_transcription_errors_and_omitted_syllable(self):
        lines = ["纸桥生了花", "我找到纸船", "River lanterns", "散落三条街"]
        reference = cues(
            (4, "纸桥升了花"),
            (9, "找到纸船"),
            (14, "River lantern"),
            (22, "散落三条街"),
        )
        result = align_reference(lines, reference, 28)
        self.assertEqual(result["matched"], [True] * 4)
        self.assertEqual(result["starts"], [4, 9, 14, 22])

    def test_short_similar_lines_do_not_steal_later_anchor(self):
        for lines in (
            ["第一行", "第二行", "第三行"],
            ["foo", "bar", "baz"],
            list("甲乙丙"),
        ):
            with self.subTest(lines=lines):
                result = align_reference(lines, cues((2, lines[0]), (10, lines[2])), 20)
                self.assertEqual(result["matched"], [True, False, True])
                self.assertEqual(result["starts"], [2, 6, 10])

    def test_missing_repetition_is_interpolated_without_reusing_a_cue(self):
        lines = ["短笛", "短笛", "北站"]
        result = align_reference(lines, cues((0, "短笛"), (10, "北站")), 20)
        self.assertEqual(result, {"starts": [0, 5, 10], "matched": [True, False, True]})

    def test_unmatched_edges_and_non_lyric_lines_keep_order(self):
        lines = ["...", "桥面结冰", "间奏", "", "夜灯渐明", "！"]
        result = align_reference(lines, cues((0, "桥面结冰"), (11.999, "夜灯渐明")), 12)
        self.assertEqual(result["matched"], [False, True, False, False, True, False])
        self.assertEqual(len(result["starts"]), len(lines))
        self.assertTrue(all(a < b for a, b in pairwise(result["starts"])))
        self.assertGreaterEqual(result["starts"][0], 0)
        self.assertLess(result["starts"][-1], 12)

    def test_reject_unrelated_versions_and_scarce_evidence(self):
        lines = ["纸桥", "蓝灯", "青瓦", "明月", "木船"]
        for reference in (
            cues((0, "纸桥"), (3, "蓝灯")),
            cues(
                (1, "纸桥"),
                (4, "一段完全无关的解说"),
                (10, "青瓦"),
                (12, "明月"),
                (15, "另一段无关解说"),
            ),
            cues(*enumerate(reversed(lines))),
            cues((1, "paper"), (4, "moon")),
        ):
            with self.subTest(reference=reference):
                self.assertIsNone(align_reference(lines, reference, 22))

    def test_invalid_times_and_resource_limits(self):
        lines = ["甲方", "乙方"]
        reference = cues((0, "甲方"), (2, "乙方"))
        for duration in (0, -1, float("nan"), float("inf"), 1):
            self.assertIsNone(align_reference(lines, reference, duration))
        for bad in (
            [],
            [None],
            cues((0, "甲方"), (0, "乙方")),
            cues((float("nan"), "甲方"), (-2, "乙方")),
        ):
            self.assertIsNone(align_reference(lines, bad, 5))
        self.assertIsNone(align_reference(["甲" * 100_000, "乙"], reference, 5))
        self.assertIsNone(
            align_reference(["啊" * 800, "乙"], cues((0, "啊" * 900), (2, "乙")), 5)
        )


if __name__ == "__main__":
    unittest.main()
