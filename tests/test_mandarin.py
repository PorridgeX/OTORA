"""Offline pronunciation hints. No voice pack or network access required."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from resonance import mandarin as m


class MandarinTests(unittest.TestCase):
    def test_script_gate(self):
        self.assertTrue(m.is_mandarin(["有风吹过", "夜空 2026", "hi!"]))
        self.assertTrue(m.is_mandarin(["燈火闌珊"]))
        for lines in ([], ["…"], ["a little 中文"], ["京都へ行く"], ["夢ノ夜"],
                      ["夜空ｶﾀｶﾅ"], ["서울과夜空"], ["漫天星光", "あ"]):
            self.assertFalse(m.is_mandarin(lines))

    def test_tone_removal_preserves_vowel(self):
        self.assertEqual(m._toneless("lǜ"), "lü")
        self.assertEqual(m._toneless("nu\u0308\u030c"), "nü")
        self.assertEqual(m._toneless("luó"), "luo")
        self.assertEqual(m._toneless("漢"), "")
        self.assertEqual(m._toneless("two words"), "")

    def test_no_icu_is_a_complete_fallback_even_for_phrases(self):
        with patch.object(m, "_icu", return_value=None):
            self.assertEqual(m.readings(["音", "乐", "X"]), ["", "", ""])
            self.assertEqual(m.readings([]), [])

    def test_mixed_tokens_keep_their_slots_and_never_cross_word_gaps(self):
        pronunciations = {"音": "yin", "乐": "le", "女": "nü"}

        def fake_engine(lib, chars):
            return [pronunciations.get(c, "") for c in chars]

        with (patch.object(m, "_cache", {}), patch.object(m, "_icu", return_value=object()),
              patch.object(m, "_convert", side_effect=fake_engine) as engine):
            tokens = [" 「音", "乐！」", " ", "2026", "a", "两个", "是X", "女，", "音", "and", "乐", "女"]
            expected = ["yin", "yue", "", "", "", "", "", "nü", "yin", "", "le", "nü"]
            self.assertEqual(m.readings(tokens), expected)
            self.assertEqual(m.readings(["音", "乐"], context=False), ["yin", "le"])
            self.assertEqual(m.readings(["乐", "女"]), ["le", "nü"])
            self.assertEqual(engine.call_count, 1)
            self.assertEqual(engine.call_args.args[1], ["音", "乐", "女"])

    def test_native_error_releases_handle_and_skips_context(self):
        lib = Mock()
        lib.utrans_openU.return_value = 123
        lib.utrans_transUChars.side_effect = OSError("unavailable")
        with patch.object(m, "_cache", {}), patch.object(m, "_icu", return_value=lib):
            self.assertEqual(m.readings(["重", "复"]), ["", ""])
        lib.utrans_close.assert_called_once_with(123)

    def test_native_han_readings_context_and_concurrent_use(self):
        if m._icu() is None:
            self.skipTest("No Windows ICU")
        cases = [
            ("长安长大长江", "chang an zhang da chang jiang"),
            ("音樂快樂重逢", "yin yue kuai le chong feng"),
            ("银行行走重来", "yin hang xing zou chong lai"),
            ("绿女旅行略微", "lü nü lü xing lüe wei"),
            ("睡觉了解忘了", "shui jiao liao jie wang le"),
            ("轻轻地唱地球", "qing qing de chang di qiu"),
        ]
        with ThreadPoolExecutor(max_workers=4) as workers:
            actual = workers.map(m.readings, [list(t) for t, _ in cases] * 3)
            self.assertEqual(list(actual), [p.split() for _, p in cases] * 3)
        self.assertEqual(m.readings(["汉", "𠮷", "字"])[::2], ["han", "zi"])
