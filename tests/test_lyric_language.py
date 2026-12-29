"""Original, synthetic lyric cues. No songs, model or network required."""

import unittest

from resonance.lyric_language import english_rows


class EnglishRowsTests(unittest.TestCase):
    def test_source_indices_survive_language_switches(self):
        lines = ["", "窗外有微光", "Oh, Yeah!", "春の音", "I love you", "星が遠い", "Oh", "Yeah"]
        self.assertEqual(english_rows(lines), {2, 4, 6, 7})
        self.assertIsInstance(english_rows([]), frozenset)

    def test_small_cjk_fragments_are_allowed_not_whole_translations(self):
        lines = ["嘿 I love you", "Hold on 夜色", "See you ね", "今夜听见 hello",
                 "I love you 我爱你", "你 OK", "この Sky の下で", "月光 Hi"]
        self.assertEqual(english_rows(lines), {0, 1, 2})

    def test_clocks_spelling_and_contractions(self):
        for line in ["a.m.", "2:15 P.M.", "５ ＡＭ", "Ｌ．Ｏ．Ｖ．Ｅ．", "R - O - W",
                     "I’m", "won't", "youʼll", "Couldn't", "(Ooooh!)"]:
            with self.subTest(line=line):
                self.assertEqual(english_rows([line]), {0})

    def test_weak_cues_need_context_without_chaining(self):
        self.assertFalse(english_rows(["月光", "Ah", "La la", "星空", "123"]))
        self.assertEqual(english_rows(["月光", "Ah", "Come with me", "La la", "Na na", "星空"]), {1, 2, 3})
        self.assertEqual(english_rows(["We made it", "Look back", "Dawn", "Dusk", "Take my hand"]), set(range(5)))

    def test_guard_against_credits_even_in_english_song(self):
        lines = ["Hello", "I made a paper sky", "Please stay", "Tonight"]
        for label in ["作曲: I Love You", "Lyrics by Love", "Music & Lyrics: You", "Produced by Light",
                      "Artist - Hello", "[Chorus: You]", "[Verse 2]", "https://you.test", "© My Song"]:
            with self.subTest(label=label):
                self.assertEqual(english_rows([*lines, label]), set(range(4)))

    def test_do_not_confuse_transliteration_with_english(self):
        for line in ["kimi no na wa", "anata no koe ga", "boku to kimi", "watashi wa",
                     "ni hao ma", "wo ai ni", "wǒ ài nǐ", "wo bu zhi dao", "saranghae",
                     "Je suis ici", "mi amor", "Ich liebe dich", "Привет", "안녕하세요"]:
            with self.subTest(line=line):
                self.assertEqual(english_rows(["Hello", line, "Yeah"]), {0, 2})
        self.assertFalse(english_rows(["", "漢字", "今日も君と", "123", "...", "𝅘𝅥𝅮"]))
