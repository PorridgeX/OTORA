"""Offline Japanese pronunciation checks, with a tiny original test dictionary."""

import tempfile
import unittest
from pathlib import Path
from struct import pack, pack_into

from resonance.japanese_text import (
    is_japanese,
    open_dictionary,
    phonemes,
    pronunciation_options,
    reading,
)


def _fixture(root, extras=None):
    # Give each prefix its own 257-slot block instead of packing the trie.
    entries = {
        "私": [(1, 5, "ワタシ", "ワタシ")],
        "は": [(0, 1, "ハ", "ハ"), (1, 8, "ハ", "ワ")],
        "東京": [(1, 4, "トウキョウ", "トーキョー")],
        "へ": [(1, 5, "ヘ", "エ")],
        "行っ": [(1, 5, "イッ", "イッ")],
        "未来": [(1, 1, "ミライ", "ミライ")],
        "未": [(1, 70, "ミ", "ミ")],
        "来": [(1, 70, "ライ", "ライ")],
        "青": [(1, 30, "アオ", "アオ")],
        "空": [(1, 30, "ソラ", "ソラ")],
        "青空": [(1, 4, "アオゾラ", "アオゾラ")],
        "食べ": [(1, 5, "タベ", "タベ")],
        "新しい": [(1, 3, "アタラシイ", "アタラシイ")],
        "思う": [(1, 5, "オモウ", "オモウ")],
    }
    entries.update(extras or {})
    nodes, tokens, features = bytearray(8 * 258), bytearray(), bytearray()
    pack_into("<iI", nodes, 0, 1, 0)
    states = {b"": 1}
    for word, readings in entries.items():
        prefix = b""
        for byte in word.encode("utf8"):
            base = states[prefix]
            prefix += bytes([byte])
            if prefix not in states:
                states[prefix] = len(nodes) // 8
                nodes.extend(bytes(8 * 257))
                pack_into("<iI", nodes, (base + 1 + byte) * 8, states[prefix], base)
        leaf = states[prefix]
        value = (len(tokens) // 16) * 256 + len(readings)
        pack_into("<iI", nodes, leaf * 8, -value - 1, leaf)
        for context, cost, spelling, sound, *tags in readings:
            tokens += pack("<HHHhII", context, context, 0, cost, len(features), 0)
            features += f"{tags[0] if tags else '*'},{spelling},{sound}\0".encode()
    data = nodes + tokens + features
    header = pack("<10I32s", (72 + len(data)) ^ 0xEF718F77, 102, 0, len(tokens) // 16,
                  2, 2, len(nodes), len(tokens), len(features), 0, b"utf8")
    (root / "sys.dic").write_bytes(header + data)
    (root / "matrix.bin").write_bytes(pack("<HH4h", 2, 2, 0, 0, 0, -10))


class JapaneseTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.path = Path(temp.name)
        _fixture(cls.path)

    def test_script_gate_ignores_credits_and_symbols(self):
        for rows in (["雨が降る"], ["ｽｰﾊﾟｰ"], ["君と僕", "夜の道", "hello"], ["ここだよ", "我在这里"]):
            self.assertTrue(is_japanese(rows), rows)
        for rows in ([], ["東京"], ["风吹过", "あ"], ["歌手：ツバメ", "星光"], ["ー・―"], ["하늘", "clouds"]):
            self.assertFalse(is_japanese(rows), rows)

    def test_connections_select_particle_and_contextual_kanji(self):
        with open_dictionary(self.path) as lex:
            self.assertEqual(phonemes("は", lex), [("h", 0), ("a", 0)])
            phones = phonemes("私は東京へ行った！", lex)
            self.assertEqual(" ".join(p for p, _ in phones), "w a t a sh i w a t o o ky o o e i cl t a")
            self.assertEqual([i for _, i in phones], [0] * 6 + [1] * 2 + [2] * 3 + [3] * 3 + [4, 5, 6, 7, 7])
            self.assertEqual(phonemes("青空", lex), [("a", 0), ("o", 0), ("z", 1), ("o", 1), ("r", 1), ("a", 1)])
        # The mapping must be released so the data pack can be replaced on Windows.
        self.assertTrue(lex.data.closed and lex.matrix.closed)

    def test_character_reading_and_okurigana_anchor_the_display_text(self):
        self.assertEqual(phonemes("未来", self.path), [("m", 0), ("i", 0), ("r", 1), ("a", 1), ("i", 1)])
        self.assertEqual(phonemes("食べ", self.path), [("t", 0), ("a", 0), ("b", 1), ("e", 1)])
        self.assertEqual(phonemes("新しい", self.path)[-3:], [("sh", 1), ("i", 1), ("i", 2)])

    def test_unknown_kana_glides_gemination_and_length(self):
        with open_dictionary(self.path) as lex:
            self.assertEqual(phonemes("ぎゅっと", lex), [("gy", 0), ("u", 0), ("cl", 2), ("t", 3), ("o", 3)])
            self.assertEqual(phonemes("シャーン", lex), [("sh", 0), ("a", 0), ("a", 2), ("N", 3)])
            self.assertEqual(phonemes("キューティー", lex), [("ky", 0), ("u", 0), ("u", 2),
                                                        ("t", 3), ("i", 3), ("i", 5)])
            self.assertEqual(phonemes("うたおう", lex)[-1], ("o", 3))
            self.assertEqual(phonemes("思う", lex)[-1], ("u", 1))
            self.assertEqual(phonemes("一人", lex), [("h", 0), ("i", 0), ("t", 0), ("o", 0), ("r", 1), ("i", 1)])

    def test_original_offsets_survive_halfwidth_dakuten_and_mixed_scripts(self):
        text = "✨ Hey! ﾀﾞﾝｽ、き\u3099ゃ。 你好吗"
        result = phonemes(text, self.path)
        self.assertEqual(" ".join(p for p, _ in result), "d a N s u gy a")
        self.assertEqual("".join(text[i] for _, i in result), "ﾀﾀﾝｽｽきき")
        self.assertEqual(phonemes("私を見て 让我听见你", self.path), phonemes("私を見て", self.path))
        for value in ("…", "作曲：サンプル", "hello!", "你好吗", "かな" * 121):
            self.assertEqual(phonemes(value, self.path), [])

    def test_reject_corrupt_or_wrong_dictionary(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _fixture(root)
            (root / "matrix.bin").write_bytes(bytes(12))
            with self.assertRaises(ValueError):
                phonemes("新しい", root)

    def test_display_reading_uses_pronunciation_but_hiragana_keeps_spelling(self):
        with open_dictionary(self.path) as lex:
            guide = reading("私は東京へ行った！", lex)
            self.assertEqual(guide["romaji"], "watashi wa toukyou e itta！")
            self.assertEqual(guide["ruby"], [
                {"start": 0, "end": 1, "text": "わたし"},
                {"start": 2, "end": 4, "text": "とうきょう"},
                {"start": 5, "end": 6, "text": "い"},
            ])
            self.assertEqual(guide["units"][2:4], [
                {"start": 2, "end": 3, "text": " tou"},
                {"start": 3, "end": 4, "text": "kyou"},
            ])
            self.assertEqual(guide["romaji"], "".join(u["text"] for u in guide["units"]))
            self.assertEqual(reading("一人", lex)["romaji"], "hitori")
            self.assertEqual(reading("二人", lex)["romaji"], "futari")

    def test_display_anchors_okurigana_and_mixed_width_source(self):
        text = "🌙 Hey, ﾀﾞﾝｽ！き\u3099ゃ 新しい青空"
        with open_dictionary(self.path) as lex:
            guide = reading(text, lex)
        self.assertEqual(guide["romaji"], "🌙 Hey, dansu！gya atarashii aozora")
        self.assertEqual([(text[r["start"]:r["end"]], r["text"]) for r in guide["ruby"]],
                         [("新", "あたら"), ("青空", "あおぞら")])
        parts = [(text[u["start"]:u["end"]], u["text"]) for u in guide["units"]]
        self.assertIn(("ﾀﾞ", "da"), parts)
        self.assertIn(("き\u3099ゃ", "gya"), parts)
        self.assertEqual("".join(source for source, _ in parts), text)
        self.assertEqual("".join(value for _, value in parts), guide["romaji"])

    def test_kana_guide_without_pack_and_no_fabricated_readings(self):
        for text, expected in [("ぎゅっと", "gyutto"), ("シャーン", "shaan"), ("キューティー", "kyuutii"),
                               ("うんよう", "un'you"), ("きっちゃう", "kitchau"), ("星 きらり", "星 kirari")]:
            with self.subTest(text=text):
                guide = reading(text, None)
                self.assertEqual(guide["romaji"], expected)
                self.assertEqual(guide["ruby"], [])
        for text in ("", "東京", "Good night!", "作曲：かな", "あ" * 241):
            self.assertEqual(reading(text, None), {"romaji": "", "ruby": [], "units": []})

    def test_uncomposable_marks_do_not_generate_zero_width_units(self):
        text = "あ\u3099っ！"
        parts = reading(text, None)["units"]
        self.assertTrue(all(u["start"] < u["end"] for u in parts))
        self.assertEqual("".join(text[u["start"]:u["end"]] for u in parts), text)

    def test_when_stays_one_span_even_if_a_clock_split_is_cheaper(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _fixture(root, {"何": [(1, 2, "ナン", "ナン")], "時": [(1, 2, "ジ", "ジ")],
                            "何時": [(1, 100, "イツ", "イツ")], "今": [(1, 1, "イマ", "イマ")],
                            "時間": [(1, 2, "ジカン", "ジカン")]})
            with open_dictionary(root) as lex:
                for suffix in ("まで", "も", "か", "でも", "から", "の間"):
                    text = "ああ何時" + suffix
                    choices = pronunciation_options(text, lex)[2, 4]
                    self.assertEqual(choices, [("イツ", "イツ"), ("ナンジ", "ナンジ")])
                    self.assertEqual(reading(text, lex)["ruby"], [{"start": 2, "end": 4, "text": "いつ"}])
                    self.assertEqual(phonemes(text, lex)[2:5], [("i", 2), ("ts", 3), ("u", 3)])
                for text in ("今何時", "今は何時", "何時ですか", "何時何分"):
                    start = text.index("何時")
                    self.assertEqual(pronunciation_options(text, lex)[start, start + 2][0], ("ナンジ", "ナンジ"))
                self.assertNotIn((0, 2), pronunciation_options("何時間", lex))

    def test_context_cost_inflection_and_name_guards_limit_candidates(self):
        verb = "動詞,自立,*,*,五段,基本形,開く"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _fixture(root, {
                "開く": [(1, 10, "ヒラク", "ヒラク", verb), (1, 80, "アク", "アク", verb),
                         (1, 90, "アケ", "アケ", verb.replace("基本形", "連用形")),
                         (1, 7000, "カイク", "カイク", verb)],
                "今日": [(1, 5, "キョウ", "キョー", "名詞,副詞可能"),
                         (1, 9, "コンニチ", "コンニチ", "名詞,副詞可能"),
                         (1, 12, "ヒナ", "ヒナ", "名詞,固有名詞,人名")],
                "明日": [(1, 3114, "アシタ", "アシタ", "名詞,副詞可能"),
                         (1, 6891, "アス", "アス", "名詞,副詞可能")],
                "誰": [(1, 3226, "ダレ", "ダレ", "名詞,代名詞"),
                       (1, 6294, "タレ", "タレ", "名詞,代名詞")],
                "生": [(1, i, spelling, spelling, "名詞,一般")
                      for i, spelling in enumerate(("ナマ", "セイ", "ショウ", "キ", "ウブ", "オイ"))],
            })
            self.assertEqual(pronunciation_options("開く", root), {(0, 2): [("ヒラク", "ヒラク"), ("アク", "アク")]})
            self.assertEqual(pronunciation_options("今日", root)[0, 2],
                             [("キョウ", "キョー"), ("コンニチ", "コンニチ")])
            self.assertEqual(pronunciation_options("明日も", root)[0, 2],
                             [("アシタ", "アシタ"), ("アス", "アス")])
            self.assertEqual(pronunciation_options("誰", root), {})
            self.assertEqual(len(pronunciation_options("生", root)[0, 1]), 5)
        for text in ("歌：未来", "未来" * 130, "は", "ひらがな", "English"):
            self.assertEqual(pronunciation_options(text, self.path), {})
        self.assertEqual(pronunciation_options("未来", None), {})

    def test_overrides_share_character_offsets_with_guide_and_phones(self):
        text = "🎵 ﾀﾞ、未来へ"
        start = text.index("未")
        with open_dictionary(self.path) as lex:
            options = pronunciation_options(text, lex)
            self.assertEqual(options[start, start + 2][:2], [("ミライ", "ミライ"), ("アス", "アス")])
            selected = {(start, start + 2): options[start, start + 2][1]}
            guide = reading(text, lex, selected)
            self.assertEqual(guide["romaji"], "🎵 da、asu e")
            self.assertEqual(guide["ruby"], [{"start": start, "end": start + 2, "text": "あす"}])
            self.assertEqual(phonemes(text, self.path, selected)[-4:],
                             [("a", start), ("s", start + 1), ("u", start + 1), ("e", start + 2)])
            self.assertEqual(reading(text, lex)["ruby"][0]["text"], "みらい")
            long_vowel = {(0, 2): ("キョウ", "キョー")}
            self.assertEqual(reading("未来", lex, long_vowel)["romaji"], "kyou")
            self.assertEqual(phonemes("未来", lex, long_vowel), [("ky", 0), ("o", 0), ("o", 1)])

    def test_manual_ruby_changes_keep_printed_endings_and_other_kanji(self):
        with open_dictionary(self.path) as lex:
            selected = {(0, 1): ("アラ", "アラ")}
            guide = reading("新しい", lex, selected)
            self.assertEqual(guide["romaji"], "arashii")
            self.assertEqual(guide["ruby"], [{"start": 0, "end": 1, "text": "あら"}])
            self.assertEqual(phonemes("新しい", lex, selected),
                             [("a", 0), ("r", 0), ("a", 0), ("sh", 1), ("i", 1), ("i", 2)])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _fixture(root, {"思い出す": [(1, 1, "オモイダス", "オモイダス")]})
            with open_dictionary(root) as lex:
                guide = reading("思い出す", lex, {(2, 3): ("カエ", "カエ")})
                self.assertEqual(guide["romaji"], "omoikaesu")
                self.assertEqual(guide["ruby"], [{"start": 0, "end": 1, "text": "おも"},
                                                {"start": 2, "end": 3, "text": "かえ"}])


if __name__ == "__main__":
    unittest.main()
