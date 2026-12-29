"""Import the 拾音 template entirely offline, including short links."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from resonance import bili_csv

_BV = "BV123456789a"
_HEADER = "曲名,投稿人,投稿链接\n"


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        network = patch(
            "resonance.bili_links.HTTPSConnection", side_effect=AssertionError
        )
        network.start()
        self.addCleanup(network.stop)

    def csv(self, text, name="清单.csv", encoding="utf-8-sig"):
        path = self.root / name
        path.write_text(text, encoding=encoding, newline="")
        return str(path)

    def test_multiple_files_and_encodings(self):
        paths = [
            self.csv(_HEADER + f'"歌, 标题",甲,{_BV}\n'),
            self.csv("歌手\t标题\tBV号\n乙\t第二首\tav00023?p=2\n", "乙.CSV", "utf-16"),
            self.csv(
                "\r\nsep=;\r\n歌名;UP主;B站链接\r\n第三首;丙;b23.tv/Xyz\r\n",
                "丙.csv",
                "gb18030",
            ),
        ]
        self.assertEqual(
            bili_csv.read_catalog(paths),
            [
                {
                    "title": "歌, 标题",
                    "artist": "甲",
                    "link": f"https://www.bilibili.com/video/{_BV}/?p=1",
                    "error": "",
                },
                {
                    "title": "第二首",
                    "artist": "乙",
                    "link": "https://www.bilibili.com/video/av23/?p=2",
                    "error": "",
                },
                {
                    "title": "第三首",
                    "artist": "丙",
                    "link": "https://b23.tv/Xyz",
                    "error": "",
                },
            ],
        )

    def test_short_links_keep_explicit_page_without_tracking(self):
        path = self.csv(
            _HEADER
            + "甲,乙,【测试】 http://B23.TV/aBc-42_/?share_source=app&p=03&tracking=token#z。\n"
            + "甲,乙,b23.tv/aBc-42_?p=3\n甲,乙,b23.tv/aBc-42_?p=1\n"
            + "甲,乙,b23.tv/aBc-42_\n甲,乙,//www.bilibili.tv/AbC?x=private\n"
        )
        self.assertEqual(
            [row["link"] for row in bili_csv.read_catalog([path])],
            [
                "https://b23.tv/aBc-42_?p=3",
                "https://b23.tv/aBc-42_?p=1",
                "https://b23.tv/aBc-42_",
                "https://www.bilibili.tv/AbC",
            ],
        )

    def test_deduplication_preserves_artist_and_part(self):
        first = self.csv(_HEADER + f"歌,甲,{_BV}\n歌,乙,{_BV}\n")
        second = self.csv(
            "标题,歌手,视频链接,本地文件\n"
            + f"歌,甲,https://m.bilibili.com/video/{_BV}?p=01&x=42,../../private.mp3\n"
            + f"歌,甲,{_BV}?p=2,\\\\server\\private.wav\n",
            "新清单.csv",
        )
        data = bili_csv.read_catalog([first, second])
        self.assertEqual([item["artist"] for item in data], ["甲", "乙", "甲"])
        self.assertTrue(data[-1]["link"].endswith("?p=2"))
        self.assertNotIn("private", str(data))

    def test_invalid_links_are_reported_without_the_raw_value(self):
        bad = (
            "",
            "file:///private",
            "http://private.com/video/av1",
            "b23.tv/private?p=0",
            "b23.tv/private?p=2&p=3",
        )
        path = self.csv(
            "曲名,投稿人,URL\n有效,甲,av1\n"
            + "".join(f"坏链接{i},甲,{s}\n" for i, s in enumerate(bad))
        )
        items = bili_csv.read_catalog([path])
        self.assertEqual(len(items), 1 + len(bad))
        self.assertTrue(all(item["error"] and not item["link"] for item in items[1:]))
        self.assertNotIn("private", str(items))

    def test_reject_nonlocal_or_wrong_extension_before_reading(self):
        with patch.object(Path, "lstat", side_effect=AssertionError):
            for path in (r"\\server\share\private.csv", "private.txt"):
                with self.assertRaisesRegex(ValueError, "CSV") as caught:
                    bili_csv.read_catalog([path])
                self.assertNotIn("private", str(caught.exception))

    def test_bad_files_do_not_leak_paths_or_block_valid_ones(self):
        missing = str(self.root / "private.csv")
        with self.assertRaisesRegex(ValueError, "CSV") as caught:
            bili_csv.read_catalog([missing])
        self.assertNotIn("private", str(caught.exception))
        valid = self.csv(_HEADER + "甲,乙,av123\n")
        self.assertEqual(
            bili_csv.read_catalog([missing, valid]), bili_csv.read_catalog([valid])
        )

    def test_explain_why_no_rows_can_be_used(self):
        for text, message in [
            ("", "空"),
            ("标题,歌手\n", "投稿链接"),
            ("标题,歌手,歌手,链接\n", "重复"),
            (_HEADER, "没有可导入"),
            (_HEADER + "甲,乙,b23.tv/a?p=0\n", "有效"),
            (_HEADER + '"甲,乙,b23.tv/a\n', "格式"),
        ]:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                bili_csv.read_catalog([self.csv(text)])

    def test_limits_count_rows_across_files_even_if_duplicated(self):
        path = self.csv(_HEADER + "甲,乙,av1\n")
        for field, message in [
            ("_MAX_BYTES", "MB"),
            ("_MAX_FILES", "最多"),
            ("_MAX_ROWS", "最多"),
        ]:
            with (
                patch.object(bili_csv, field, 1),
                self.assertRaisesRegex(ValueError, message),
            ):
                bili_csv.read_catalog([path, path])
