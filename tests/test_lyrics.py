"""Synthetic fixtures only; no network, media library, or audio output needed."""

import json
from pathlib import Path
import tempfile
import unittest
import wave

from mutagen.id3 import SYLT, TXXX, USLT
from mutagen.wave import WAVE

from resonance.lyrics import load_lyrics, parse_lyrics


class ParseTests(unittest.TestCase):
    def test_inline_translations_preserve_word_cues_and_explicit_translations(self):
        doc = parse_lyrics(
            "[00:01]朝の駅で きみを待つ 早上在车站 等你\n"
            "[00:05]風の中で\t在风中\n"
            "[00:08]地図を開く　打开地图\n"
            "[00:10]<00:10>帰る <00:11>回家\n"
            "[00:13]ただいま 我回来了\n[00:13]另一种译文\n"
            "[00:16]駅の名前は 東京です"
        )
        a, b, c, timed, explicit, last = doc["lines"]
        self.assertEqual(("朝の駅で きみを待つ", ["早上在车站 等你"]), (a["text"], a["translations"]))
        self.assertEqual((1, 5, []), (a["start"], a["end"], a["words"]))
        self.assertEqual(["在风中"], b["translations"])
        self.assertEqual(["打开地图"], c["translations"])
        self.assertEqual(("帰る 回家", []), (timed["text"], timed["translations"]))
        self.assertEqual(["帰る ", "回家"], [w["text"] for w in timed["words"]])
        self.assertEqual(("ただいま 我回来了", ["另一种译文"]), (explicit["text"], explicit["translations"]))
        self.assertEqual("駅の名前は 東京です", last["text"])

    def test_inline_english_and_chinese_requires_a_consistent_pattern(self):
        lines = [
            "Here is a map 这是一张地图",
            "I’m at the station 我在车站",
            "Find the exit 寻找出口",
            "I see you 我看到你了",
            "Hey 记得带上车票",
        ]
        plain = parse_lyrics("\n".join(lines))
        self.assertEqual(lines, [r["text"] for r in plain["lines"]])
        rows = parse_lyrics("\n".join(f"[00:0{i}]{s}" for i, s in enumerate(lines)))["lines"]
        self.assertEqual(
            ["Here is a map", "I’m at the station", "Find the exit", "I see you", lines[-1]],
            [r["text"] for r in rows],
        )
        self.assertEqual(["寻找出口"], rows[2]["translations"])
        self.assertEqual([], rows[-1]["translations"])

    def test_single_language_code_switching_and_repeated_phrases_remain_intact(self):
        for lines in (
            ["目指す 目的地", "ここは 在来線", "この町は 大和国", "どこへ 行くの"],
            ["Hey 这是哪里", "我在这里 Waiting for you", "Hello 你还好吗", "街角的 cafe 开门了"],
            ["Take a walk 你和我 together", "Have a look 这张图 please", "Find the shop 哪里有 coffee"],
            ["今日も 待っている 还在等你"] * 5,
            ["街を歩く 走在街上", "海が見える 看见大海", "次の駅", "帰り道"],
        ):
            with self.subTest(lines=lines):
                doc = parse_lyrics("\n".join(f"[00:0{i}]{s}" for i, s in enumerate(lines)))
                self.assertEqual(lines, [r["text"] for r in doc["lines"]])
                self.assertFalse(any(r["translations"] for r in doc["lines"]))

    def test_unsynced_text_and_metadata(self):
        doc = parse_lyrics("\ufeff[ti:段落]\r\n\r\n甲\r\n乙\n[Verse 2]\n桥", 12.0)
        self.assertFalse(doc["synced"])
        self.assertEqual(["甲", "乙", "[Verse 2]", "桥"], [l["text"] for l in doc["lines"]])
        self.assertEqual(0, doc["lines"][0]["end"])
        self.assertEqual([], parse_lyrics("[ar:作者]\n[al:专辑]")["lines"])

    def test_empty_timestamps_cannot_hide_plain_text(self):
        doc = parse_lyrics("[ti:示例]\n[00:00]\n第一行\n第二行\n[00:10]")
        self.assertEqual(parse_lyrics("第一行\n第二行"), doc)
        timed = parse_lyrics("[00:00]首句\n说明文字\n[00:03]\n[00:08]末句", 12)
        self.assertTrue(timed["synced"])
        self.assertEqual([("首句", 3), ("末句", 12)], [(r["text"], r["end"]) for r in timed["lines"]])

    def test_inline_headers_keep_their_cues_and_offsets(self):
        text = "[ti:标题] [ar：演示] [offset:+250][00:01][00:06]重复\n[by:示例][00:09]结束"
        self.assertEqual(parse_lyrics("[offset:+250]\n[00:01][00:06]重复\n[00:09]结束"), parse_lyrics(text))
        self.assertEqual(parse_lyrics("[1200,800]测试"), parse_lyrics("[ar:作者][1200,800]测试"))
        self.assertEqual([], parse_lyrics("[ti:曲名]标签备注\n[ar:未闭合")["lines"])

    def test_lrc_offset_interlude_and_repeat(self):
        doc = parse_lyrics(
            "[ar:作者]\n[00:03.5][00:09.10]纸桥\n"
            "[0:03.500]Paper bridge\n[00:04:825]\n"
            "[00:07]中段\n[offset:+250]\n",
            duration=14,
        )
        self.assertTrue(doc["synced"])
        a, b, c = doc["lines"]
        self.assertEqual([3.25, 6.75, 8.85], [l["start"] for l in doc["lines"]])
        self.assertEqual(4.575, a["end"])
        self.assertEqual(["Paper bridge"], a["translations"])
        self.assertEqual([], c["translations"])
        self.assertEqual("中段", b["text"])
        self.assertEqual(14, c["end"])
        self.assertEqual(0.1, parse_lyrics("[offset:-100]\n[00:00]门")["lines"][0]["start"])

    def test_word_space_and_terminal_boundary(self):
        text = "[00:01][00:11]<00:01.02>Paper  <00:01.50>bridge<00:02.125>\n[00:15]河"
        a, b, _ = parse_lyrics(text)["lines"]
        self.assertEqual("Paper  bridge", a["text"])
        self.assertEqual(a["text"], "".join(w["text"] for w in a["words"]))
        self.assertEqual({"text": "Paper  ", "start": 1.02, "end": 1.5}, a["words"][0])
        self.assertEqual(12.125, b["words"][1]["end"])
        self.assertEqual(12.125, b["end"])

    def test_bracket_timing(self):
        doc = parse_lyrics("[00:03.2]石[00:03.4]阶[00:03.9]\n[00:10.0]石梯")
        self.assertEqual(["石", "阶"], [w["text"] for w in doc["lines"][0]["words"]])

    def test_missing_word_release_is_not_the_next_line_or_end_of_track(self):
        text = "[00:01]<00:01>甲<00:01.30>乙\n[00:10]<00:10>丙<00:10.5>丁"
        first, last = parse_lyrics(text, duration=30)["lines"]
        self.assertEqual((first["end"], last["end"]), (10, 30))
        self.assertTrue(1.6 <= first["words"][-1]["end"] < 2)
        self.assertTrue(11 <= last["words"][-1]["end"] < 11.5)

    def test_explicit_held_note_and_empty_end_cue_are_preserved(self):
        text = "[00:01]<00:01>甲<00:01.30>乙<00:05>\n[00:09]<00:09>丙<00:09.5>丁\n[00:14]"
        first, last = parse_lyrics(text, duration=30)["lines"]
        self.assertEqual(first["words"][-1]["end"], 5)
        self.assertEqual(last["words"][-1]["end"], 14)

    def test_missing_end_for_a_multi_character_fragment_uses_its_whole_length(self):
        text = "[00:01]<00:01>甲<00:01.3>乙<00:01.6>丙丁戊己庚辛\n[00:12]<00:12>甲乙丙丁戊己"
        first, second = parse_lyrics(text, duration=25)["lines"]
        self.assertTrue(3.4 < first["words"][-1]["end"] < 4)
        self.assertTrue(14 < second["words"][-1]["end"] < 15)

    def test_plain_qrc_and_yrc(self):
        qrc = (
            '<?xml version="1.0"?><QrcInfos><Lyric_1 LyricContent="[ti:甲]\n'
            '[2050,1250]甲(2050,480)乙(2550,750)&#10;[4100,50]丙(4100,50)"/></QrcInfos>'
        )
        yrc = '{"t":0,"c":[]}\n[2050,1250](2050,480,0)甲(2550,750,0)乙\n[4100,50](4100,50,0)丙'
        self.assertEqual(parse_lyrics(qrc), parse_lyrics(yrc))
        first = parse_lyrics(qrc)["lines"][0]
        self.assertEqual("甲乙", first["text"])
        self.assertEqual(3.3, first["end"])
        self.assertEqual(2.53, first["words"][0]["end"])

    def test_ttml_and_translations(self):
        xml = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:meta="urn:meta">
          <head><metadata><translations><text for="L1">纸桥</text></translations></metadata></head>
          <body><div><p meta:key="L1" begin="0:00:01.250" end="03.0s">
            <span begin="1250ms" dur="0.50s">Paper</span> <span begin="00:02.10" end="2.9s">bridge</span>
            <span meta:role="x-roman">音译</span>
          </p><p begin="00:05.000" dur="2s">单行</p></div></body>
        </tt>"""
        first, second = parse_lyrics(xml)["lines"]
        self.assertEqual(["音译", "纸桥"], first["translations"])
        self.assertEqual("Paper bridge", first["text"])
        self.assertEqual("Paper ", first["words"][0]["text"])
        self.assertEqual(1.75, first["words"][0]["end"])
        self.assertEqual(2.9, first["words"][1]["end"])
        self.assertEqual(7.0, second["end"])
        self.assertEqual([], second["words"])

    def test_parse_unsafe_or_bad_data(self):
        for doc in (
            "",
            "\x00\x01binary",
            "<tt><body>broken",
            '<!DOCTYPE tt [<!ENTITY nope "x">]><tt><p>&nope;</p></tt>',
            "x" * (2 * 1024 * 1024 + 1),
            "[ti:原创]\n[00:01.500]",
        ):
            self.assertEqual([], parse_lyrics(doc)["lines"])
        data = parse_lyrics("[00:03]<00:03>甲<00:02>乙<00:04>\n[00:10]尾")
        for line in data["lines"]:
            for word in line["words"]:
                self.assertLess(word["start"], word["end"])
                self.assertLessEqual(word["end"], line["end"])
        json.dumps(data, allow_nan=False)


class LoadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.audio = self.folder / "01.轨道 [1].wav"

    def _tags(self, *tags):
        with wave.open(str(self.audio), "wb") as stream:
            stream.setparams((1, 2, 44100, 0, "NONE", ""))
            stream.writeframes(bytes(44100 * 2))
        media = WAVE(self.audio)
        media.add_tags()
        for tag in tags:
            media.tags.add(tag)
        media.save()

    def test_local_languages_and_encodings(self):
        self.audio.with_suffix(".lrc").write_text("[00:01.50]集市\n[00:02.9]夜空", encoding="gbk")
        self.audio.with_suffix(".en.lrc").write_text(
            "[00:01.4]Market\n[00:09]unrelated", encoding="utf-16"
        )
        self.audio.with_suffix(".ja-JP.txt").write_text("市場\n夜空", encoding="utf-8-sig")
        self.audio.with_suffix(".demo.lrc").write_text("[00:01.50]demo", encoding="utf-8")
        doc = load_lyrics(str(self.audio), duration=7)
        self.assertEqual("01.轨道 [1].lrc", doc["source"])
        self.assertEqual("集市", doc["lines"][0]["text"])
        self.assertEqual(["Market", "市場"], doc["lines"][0]["translations"])
        self.assertEqual([], doc["lines"][1]["translations"])
        self.assertEqual(7, doc["lines"][1]["end"])

    def test_explicit_language_companion_takes_precedence_over_inline_inference(self):
        lines = ["朝だよ 这是清晨", "いつ帰る 你何时回来", "どこに行く 你要去哪"]
        self.audio.with_suffix(".lrc").write_text(
            "\n".join(f"[00:0{i}]{s}" for i, s in enumerate(lines)), encoding="utf-8"
        )
        self.audio.with_suffix(".zh.txt").write_text("甲\n乙\n丙", encoding="utf-8")
        rows = load_lyrics(str(self.audio))["lines"]
        self.assertEqual(lines, [r["text"] for r in rows])
        self.assertEqual([["甲"], ["乙"], ["丙"]], [r["translations"] for r in rows])

    def test_legacy_language_companions(self):
        self.audio.with_suffix(".lrc").write_text("[00:00]集市", encoding="utf-16-le")
        self.audio.with_suffix(".ja.lrc").write_text("[00:00]始まり", encoding="cp932")
        self.audio.with_suffix(".zh-TW.lrc").write_text("[00:00]市集", encoding="big5")
        self.audio.with_suffix(".ru.lrc").write_text("[00:00]Снег", encoding="cp1251")
        row = load_lyrics(str(self.audio))["lines"][0]
        self.assertEqual(["始まり", "Снег", "市集"], row["translations"])

    def test_specified_file_and_fallback(self):
        self.audio.with_suffix(".lrc").write_text("[00:01]原文", encoding="utf-8")
        self.audio.with_suffix(".qrc").write_bytes(b"\x00\xff\xfe\x07")
        self.audio.with_suffix(".ttml").write_text("<tt>bad", encoding="utf-8")
        other = self.folder / "指定.txt"
        other.write_text("另选版本", encoding="utf-8")
        self.assertEqual("指定.txt", load_lyrics(str(self.audio), str(other))["source"])
        other.unlink()
        self.assertEqual("原文", load_lyrics(str(self.audio), str(other))["lines"][0]["text"])

    def test_embedded_uslt(self):
        self._tags(USLT(encoding=3, lang="zho", text="[00:00.120]第一条"))
        doc = load_lyrics(str(self.audio))
        self.assertEqual("内嵌歌词", doc["source"])
        self.assertEqual("第一条", doc["lines"][0]["text"])
        self.assertEqual(0.12, doc["lines"][0]["start"])

    def test_embedded_lyrics_tag_variants_and_unrelated_metadata(self):
        for tag in (
            "UNSYNCED LYRICS", "UNSYNCED_LYRICS", "Unsynchronized-Lyrics",
            "Unsynchronised Lyrics", "歌词", "歌詞",
        ):
            with self.subTest(tag=tag):
                self._tags(TXXX(encoding=3, desc=tag, text=["正文甲\n正文乙"]))
                doc = load_lyrics(str(self.audio))
                self.assertEqual("内嵌歌词", doc["source"])
                self.assertFalse(doc["synced"])
                self.assertEqual(["正文甲", "正文乙"], [r["text"] for r in doc["lines"]])
        unrelated = ("LYRICS_URL", "LYRICIST", "LYRICS_PROVIDER", "歌词作者", "歌词来源")
        self._tags(*(TXXX(encoding=3, desc=tag, text=["忽略"]) for tag in unrelated))
        self.assertEqual([], load_lyrics(str(self.audio))["lines"])

    def test_embedded_sylt_plus_translation(self):
        self._tags(
            SYLT(
                encoding=3,
                lang="eng",
                format=2,
                type=1,
                text=[("Paper ", 40), ("bridge", 160), ("\nMoon", 800)],
            ),
            USLT(encoding=3, lang="zho", text="纸桥\n月亮"),
        )
        doc = load_lyrics(str(self.audio), duration=1.0)
        self.assertTrue(doc["synced"])
        first, second = doc["lines"]
        self.assertEqual("Paper bridge", first["text"])
        self.assertEqual(0.16, first["words"][0]["end"])
        self.assertEqual(["月亮"], second["translations"])

    def test_empty_and_damaged(self):
        self.assertEqual([], load_lyrics("")["lines"])
        self.assertEqual([], load_lyrics(str(self.audio))["lines"])
        self.audio.write_bytes(bytes(128))
        self.assertFalse(load_lyrics(str(self.audio))["synced"])


if __name__ == "__main__":
    unittest.main()
