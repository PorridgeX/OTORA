"""Synthetic cues only. The display filter must never modify editable lyrics."""

import unittest
from copy import deepcopy

from resonance.lyric_credits import credit_indices

_TRACK = {"title": "青瓷", "artist": "星沙/周浩"}


class CreditTests(unittest.TestCase):
    def test_intro_middle_and_tail_credits_keep_original_indices(self):
        rows = [
            "青瓷 - 星沙、周浩", "作词：小赵", "作曲 / 编曲：小吴", "演唱：星沙/周浩",
            "屋檐下", "【间奏】", "混音 Mixing：甲", "和声编写、和声：乙", "雨滴在转",
            "OP / 发行：样例公司", "未经著作权人书面许可，不得翻唱或使用",
        ]
        lines = [{"start": i, "end": i + 1, "text": s, "translations": ["说明"]} for i, s in enumerate(rows)]
        original = deepcopy(lines)
        self.assertEqual(credit_indices(_TRACK, lines), [0, 1, 2, 3, 5, 6, 7, 9, 10])
        self.assertEqual(lines, original)

    def test_japanese_korean_and_english_export_formats(self):
        lines = [
            "[Intro]", "作詞・作曲：夏井", "編曲 田中", "歌：ミサキ", "Aメロ", "测试一",
            "작사: 한빛", "작곡 김철", "편곡：김수", "간주", "测试二", "[Chorus 2]",
            "Lyrics & music by John Roe", "Produced by Lyn Doe", "Mixing Engineer: A. Test",
            "℗ 2026 Demo", "All rights reserved.",
        ]
        self.assertEqual(credit_indices({}, lines), [i for i in range(len(lines)) if i not in {5, 10}])

    def test_cover_with_original_artist_and_promotional_credits(self):
        track = {"title": "青瓷【翻唱】", "artist": "新艺人"}
        for heading in ("青瓷 - 林夏", "林夏——青瓷", "青瓷（原唱：林夏） - 另一位",
                        "新艺人-青瓷 演唱：新艺人", "《青瓷》 – Old Artist"):
            with self.subTest(heading=heading):
                text = [heading, "词：小赵", "曲：林夏", "古筝：琴心", "录音工作室：青云",
                        "封面：绘绘", "策划统筹：阿夏", "营销推广：云间文化", "出品监制：周浩",
                        "【未经许可 禁止翻唱或使用】", "风从林中来", "青瓷", "青瓷"]
                rows = [{"text": line, "start": i / 10} for i, line in enumerate(text)]
                before = deepcopy(rows)
                self.assertEqual(credit_indices(track, rows), list(range(10)))
                self.assertEqual(rows, before)

    def test_title_with_dash_needs_an_opening_credit_and_no_evidence_of_singing(self):
        title = "青瓷 - 林夏"
        for heading in ("青瓷 - 我在这里", "另一首 - 林夏", "青瓷 - 唱吗？", "合：青瓷"):
            self.assertEqual(credit_indices(_TRACK, [heading, "词：星沙", "云间"]), [1])
        self.assertEqual(credit_indices(_TRACK, [title, "云间"]), [])
        self.assertEqual(credit_indices(_TRACK, ["云间", "词：星沙", title, "云间"]), [1])
        self.assertEqual(credit_indices(_TRACK, [title, "词：星沙", title]), [1])
        native = {"text": title, "words": [{"text": "青瓷"}, {"text": "林夏"}]}
        self.assertEqual(credit_indices(_TRACK, [native, "词：星沙", "云间"]), [1])

    def test_credits_either_side_do_not_erase_unrelated_dialogue(self):
        lines = ["词：星沙", "男：好久不见", "营销推广：云间文化", "女：你好", "人声编辑：林夏",
                 "封面：我的小时候", "箫：我会再来", "混音师：林夏", "Lead vocals: I fly away",
                 "出品：青云", {"text": "伴唱：星沙", "words": [{"text": "星沙"}]}, "云间", "海报：空白"]
        self.assertEqual(credit_indices(_TRACK, lines), [0, 2, 4, 7, 9])

    def test_preserve_dialogue_sung_roles_repeated_titles_and_ambiguous_names(self):
        lines = [
            "青瓷", "作词：小赵", "和声：我在这里", "星沙：下一行由我来唱", "男：先走一步",
            "女声：等等我", "合：一起走", "【周浩】继续", "青瓷！", "周浩", "小赵", "词曲落在窗边",
            "副歌还没写完", "I was written by someone", "作曲家在微笑", "Bridge", "Bridge",
        ]
        self.assertEqual(credit_indices(_TRACK, lines), [1])

    def test_standalone_names_require_a_clear_prompt(self):
        lines = ["作词：", "李小安", "【作曲】", "林夏", "编曲", "Ann Stone", "任安", "我在这里"]
        self.assertEqual(credit_indices(_TRACK, lines), list(range(6)))
        self.assertEqual(credit_indices(_TRACK, ["李小安", "林夏", "周浩", "青瓷", "晚风"]), [2, 3])
        self.assertEqual(credit_indices(_TRACK, ["作词：", "是我的", "留在这里"]), [0])

    def test_plain_text_and_native_words_are_not_treated_as_names_without_context(self):
        self.assertEqual(credit_indices(_TRACK, ["青瓷", "叶落", "周浩"]), [])
        rows = [{"text": "作词：林夏"}, {"text": "青瓷", "words": [{"text": "青"}, {"text": "瓷"}]}]
        self.assertEqual(credit_indices(_TRACK, rows), [0])
        self.assertEqual(credit_indices(_TRACK, ["《青瓷》", "屋檐下"]), [0])
        self.assertEqual(credit_indices(_TRACK, ["星沙 — 青瓷", "屋檐下"]), [0])

    def test_never_hide_the_whole_document(self):
        for lines in ([], ["(Instrumental)"], ["作词：林夏", "作曲：任安"], ["间奏", "© 2026 Demo"]):
            with self.subTest(lines=lines):
                self.assertEqual(credit_indices(_TRACK, lines), [])
