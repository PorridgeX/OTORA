"""Reproduce common library layouts with silence and synthetic labels only."""

from pathlib import Path
import struct
import tempfile
import unittest
import wave

import av
from mutagen.id3 import TALB, TIT2, TPE1, TRCK
from mutagen.wave import WAVE
from PIL import Image

from resonance.library import Library


def _silence(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, 16000, 0, "NONE", ""))
        file.writeframes(bytes(32000))
    return path


def _chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data + bytes(len(data) % 2)


class FormatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.library = Library(str(root / "database"))
        self.music = root / "Music"
        self.music.mkdir()

    def scan_one(self):
        result = self.library.scan([self.music])
        self.assertEqual([], result["errors"])
        rows = self.library.query()["items"]
        self.assertEqual(1, len(rows))
        return rows[0]

    def test_mpga_is_mpeg_layer_three(self):
        path = self.music / "测试样本.mpga"
        with av.open(str(path), "w", format="mp3") as container:
            stream = container.add_stream("mp3", rate=48000)
            stream.layout = "stereo"
            for i in range(10):
                frame = av.AudioFrame(
                    format=stream.codec_context.format.name, layout="stereo", samples=1152
                )
                for plane in frame.planes:
                    plane.update(bytes(plane.buffer_size))
                frame.sample_rate = 48000
                frame.pts = i * 1152
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        row = self.scan_one()
        self.assertEqual(("MP3", 48000, False), (row["format"], row["sampleRate"], row["lossless"]))

    def test_wav_riff_info_without_id3(self):
        path = _silence(self.music / "01. File.wav")
        info = _chunk(
            b"LIST",
            b"INFO"
            + _chunk(b"INAM", b"First\0")
            + _chunk(b"IART", b"Sample Artist\0")
            + _chunk(b"IPRD", b"Sample Album\0")
            + _chunk(b"ICRD", b"2024\0"),
        )
        raw = path.read_bytes() + info
        raw = raw[:4] + struct.pack("<I", len(raw) - 8) + raw[8:]
        path.write_bytes(raw)
        row = self.scan_one()
        self.assertEqual(
            ("First", "Sample Artist", "Sample Album", 2024),
            (row["title"], row["artist"], row["album"], row["year"]),
        )
        self.assertEqual(raw, path.read_bytes())

    def test_wav_disc_layout_and_named_art(self):
        path = _silence(self.music / "临时演奏者" / "纸桥" / "Disc 2" / "03. 风声.wav")
        Image.new("RGB", (64, 64), "snow").save(path.parent / "临时演奏者 - 纸桥 (Disc 2).jpg")
        row = self.scan_one()
        self.assertEqual(
            ("风声", "临时演奏者", "纸桥", 2, 3),
            (row["title"], row["artist"], row["album"], row["discNumber"], row["trackNumber"]),
        )
        self.assertTrue(self.library.cover(row["id"]))

    def test_wav_quoted_album_and_backing_track(self):
        _silence(
            self.music
            / "艺人甲"
            / "2024.《试音集》.测试"
            / "伴奏"
            / "试音集"
            / "05.《静音》.伴奏.2024.艺人甲.16bits.16khz.wav"
        )
        row = self.scan_one()
        self.assertEqual(
            ("静音（伴奏）", "艺人甲", "试音集", 5),
            (row["title"], row["artist"], row["album"], row["trackNumber"]),
        )

    def test_keep_tagged_data_and_skip_ambiguous_art(self):
        path = _silence(self.music / "Artist Folder" / "Album Folder" / "02. File.wav")
        wav = WAVE(path)
        wav.add_tags()
        for frame, label in [
            (TIT2, "Actual title"),
            (TPE1, "Guest"),
            (TALB, "Actual album"),
            (TRCK, "7"),
        ]:
            wav.tags.add(frame(encoding=3, text=[label]))
        wav.save()
        for filename in ("封面.jpg", "2048x2048bb.jpg"):
            Image.new("RGB", (64, 64), "white").save(path.parent / filename)
        row = self.scan_one()
        self.assertEqual(
            ("Actual title", "Guest", "Actual album", 7),
            (row["title"], row["artist"], row["album"], row["trackNumber"]),
        )
        self.assertIsNone(self.library.cover(row["id"]))

    def test_no_guess_for_loose_recordings(self):
        _silence(self.music / "未分类" / "01. 演示.wav")
        Image.new("RGB", (64, 64), "white").save(self.music / "未分类" / "photo.jpg")
        row = self.scan_one()
        self.assertEqual(
            ("01. 演示", "未知艺术家", "未知专辑"), (row["title"], row["artist"], row["album"])
        )
        self.assertIsNone(self.library.cover(row["id"]))

    def test_cd_and_bonus_subdirectory_keep_the_same_artist(self):
        parent = self.music / "纸鸢" / "清晨CD"
        _silence(parent / "10 雾.wav")
        _silence(parent / "语音" / "01 - 录音.wav")
        self.library.scan([self.music])
        rows = self.library.query()["items"]
        self.assertEqual(
            [("雾", "纸鸢", "清晨", 10), ("录音", "纸鸢", "清晨", 1)],
            [(t["title"], t["artist"], t["album"], t["trackNumber"]) for t in rows],
        )

    def test_exact_folder_groups_and_search(self):
        parent = self.music / "现场录音"
        child = parent / "Session"
        _silence(parent / "check.wav")
        _silence(child / "recording.wav")
        _silence(parent / "draft.wav")
        self.library.scan([self.music])
        groups = self.library.groups("folder")
        self.assertEqual([(str(parent), 2), (str(child), 1)], [(g["name"], g["count"]) for g in groups])
        for group in groups:
            self.assertEqual({"name", "count", "artist", "year", "coverId"}, set(group))
            ids = self.library.query_ids({"folder": group["name"], "recursive": False})
            self.assertIn(group["coverId"], ids)
            self.assertEqual(group["count"], len(ids))
        self.assertEqual(3, len(self.library.query_ids({"folder": str(parent)})))
        self.assertEqual(groups[1:], self.library.groups("folder", "现场录音 session"))
        self.assertEqual(1, self.library.groups("folder", "draft")[0]["count"])

    def test_rename_and_smart_rule_edits_preserve_membership_type(self):
        _silence(self.music / "a.wav")
        _silence(self.music / "b.wav")
        self.library.scan([self.music])
        self.library.favorite(1, True)
        normal = self.library.create_playlist("原名")["id"]
        self.library.add_to_playlist(normal, [2, 1])
        renamed = self.library.edit_playlist(normal, " 新名 ")
        self.assertEqual(dict(id=normal, name="新名", count=2, rules=None), renamed)
        with self.assertRaises(ValueError):
            self.library.edit_playlist(normal, "转换", {})
        self.assertEqual([2, 1], self.library.query_ids({"playlist": normal}))
        smart = self.library.create_playlist("收藏", {"favorite": True})["id"]
        self.assertEqual({"favorite": True}, self.library.edit_playlist(smart, "改名")["rules"])
        self.assertEqual([1], self.library.query_ids({"playlist": smart}))
        changed = self.library.edit_playlist(smart, "未收藏", {"favorite": False})
        self.assertEqual(dict(id=smart, name="未收藏", count=1, rules={"favorite": False}), changed)
        self.assertEqual([2], self.library.query_ids({"playlist": smart}))
        for name, invalid in (("空", {"playlist": normal}), (" ", None), ("出错", {"minPlays": "bad"})):
            with self.assertRaises(ValueError):
                self.library.edit_playlist(smart, name, invalid)
        self.assertEqual([renamed, changed], self.library.playlists())
        self.assertEqual(2, self.library.edit_playlist(smart, "全部", {})["count"])
        with self.assertRaises(ValueError):
            self.library.add_to_playlist(smart, [1])
        with self.assertRaises(ValueError):
            self.library.edit_playlist(999, "不存在")
