"""Offline checks with generated impulses and blank frames, no remote media."""

import tempfile
import threading
import unittest
import wave
from concurrent.futures import CancelledError
from io import BytesIO
from pathlib import Path

import av
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from PIL import Image

from resonance.bili_export import (
    ExportError,
    prepare,
    safe_name,
    save_audio,
    save_cover,
)
from resonance.library import _probe


def _cover(color):
    data = BytesIO()
    Image.new("RGB", (24, 16), color).save(data, "JPEG")
    return data.getvalue()


def _packets(path):
    with av.open(str(path)) as f:
        return [bytes(p) for p in f.demux(audio=0) if p.size]


def _video(path, audio=None):
    with av.open(str(path), "w", format="mp4") as out:
        screen = out.add_stream("mpeg4", rate=1)
        screen.width = screen.height = 16
        screen.pix_fmt = "yuv420p"
        frame = av.VideoFrame(16, 16, "yuv420p")
        frame.pts = 0
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        if audio:
            stream = out.add_stream_from_template(audio.streams.audio[0])
        out.mux(screen.encode(frame))
        out.mux(screen.encode(None))
        if audio:
            for packet in audio.demux(audio=0):
                if packet.size:
                    packet.stream = stream
                    out.mux(packet)


class BiliExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.source = self.home / "测试 信号.wav"
        self.folder = self.home / "音乐" / "示例歌手"
        self.art = _cover("blue")
        self.progress = []
        self.cancel = threading.Event()
        self.options = {
            "title": "示例标题",
            "artist": "示例歌手",
            "cover": self.art,
            "cancel": self.cancel,
            "report": self.progress.append,
        }
        with wave.open(str(self.source), "wb") as wav:
            wav.setparams((2, 2, 44100, 0, "NONE", ""))
            wav.writeframes(b"\0\x70\0\x70" + bytes(44099 * 4))

    def test_encode_m4a_and_mp3_with_embedded_tags(self):
        for fmt in ("m4a", "mp3"):
            with self.subTest(fmt=fmt):
                self.progress.clear()
                dest = save_audio(self.source, self.folder, fmt=fmt, **self.options)
                self.assertEqual(dest, self.folder / f"示例标题.{fmt}")
                labels, info = _probe(dest, dest.stat().st_size)
                self.assertEqual(
                    (labels["title"], labels["artist"]), ("示例标题", "示例歌手")
                )
                self.assertEqual((info["channels"], info["sampleRate"]), (2, 44100))
                with av.open(str(dest)) as f:
                    stream = f.streams.audio[0]
                    self.assertAlmostEqual(
                        stream.duration * stream.time_base, 1, places=3
                    )
                    self.assertGreater(
                        sum(frame.samples for frame in f.decode(stream)), 43000
                    )
                art = (
                    MP4(dest)["covr"][0]
                    if fmt == "m4a"
                    else ID3(dest).getall("APIC")[0].data
                )
                self.assertEqual(art, self.art)
                self.assertGreater(len(self.progress), 2)
                self.assertEqual(self.progress, sorted(self.progress))
                self.assertEqual((self.progress[0], self.progress[-1]), (0, 1))

    def test_cache_remux_keeps_aac_bytes_and_replaces_or_removes_cover(self):
        cached = self.home / "缓存.m4a"
        prepare(self.source, cached, **self.options)
        before = cached.read_bytes()
        original = _packets(cached)
        self.assertTrue(original)
        for image in (_cover("red"), b""):
            with self.subTest(cover=bool(image)):
                args = dict(
                    self.options, title="手动曲名", artist="演唱者", cover=image
                )
                dest = save_audio(cached, self.folder, fmt="m4a", **args)
                self.assertEqual(_packets(dest), original)
                tags = MP4(dest)
                self.assertEqual(tags.get("covr", []), [image] if image else [])
                self.assertEqual(
                    (tags["©nam"], tags["©ART"]), (["手动曲名"], ["演唱者"])
                )
                self.assertEqual(cached.read_bytes(), before)

    def test_combined_video_loses_only_image_stream(self):
        audio = self.home / "cache.m4a"
        prepare(self.source, audio, **dict(self.options, cover=b""))
        source = self.home / "source.m4s"
        with av.open(str(audio)) as container:
            _video(source, container)
        result = save_audio(
            source, self.folder, fmt="m4a", **dict(self.options, cover=b"")
        )
        self.assertEqual(_packets(result), _packets(audio))
        with av.open(str(result)) as container:
            self.assertFalse(container.streams.video)
            self.assertEqual(len(container.streams.audio), 1)

    def test_silent_video_and_invalid_media_leave_no_partial_file(self):
        path = self.home / "video.mp4"
        _video(path)
        dest = self.home / "out.mp3"
        with self.assertRaisesRegex(ExportError, "音轨"):
            prepare(path, dest, **self.options)
        self.assertFalse(dest.exists())
        path.write_bytes(b"not media")
        with self.assertRaises(ExportError):
            save_audio(path, self.folder, fmt="mp3", **self.options)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancel_before_during_and_at_completion(self):
        self.cancel.set()
        with self.assertRaises(CancelledError):
            save_audio(self.source, self.folder, fmt="mp3", **self.options)
        self.assertFalse(self.folder.exists())
        for fmt, threshold in (("mp3", 0.5), ("m4a", 1)):
            with self.subTest(fmt=fmt):
                self.cancel.clear()
                opts = dict(
                    self.options,
                    report=lambda p, end=threshold: (
                        self.cancel.set() if p >= end else None
                    ),
                )
                with self.assertRaises(CancelledError):
                    save_audio(self.source, self.folder, fmt=fmt, **opts)
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_duplicate_names_never_replace_files(self):
        self.folder.mkdir(parents=True)
        existing = self.folder / "示例标题.m4a"
        existing.write_bytes(b"keep")
        with self.assertRaises(ExportError):
            prepare(self.source, existing, **self.options)
        second = save_audio(self.source, self.folder, fmt="m4a", **self.options)
        self.assertEqual(second.name, "示例标题 (2).m4a")
        self.assertEqual(existing.read_bytes(), b"keep")
        first = save_cover(self.art, self.folder, "示例标题")
        self.assertEqual(
            save_cover(_cover("green"), self.folder, "示例标题").name,
            "示例标题 (2).jpg",
        )
        self.assertEqual(first.read_bytes(), self.art)

    def test_missing_cover_does_not_block_audio(self):
        with self.assertRaises(ExportError):
            save_cover(b"invalid", self.folder, "x")
        self.assertFalse(self.folder.exists())
        result = save_audio(
            self.source, self.folder, fmt="m4a", **dict(self.options, cover=b"invalid")
        )
        self.assertNotIn("covr", MP4(result))

    def test_safe_components_and_path_limits(self):
        self.assertEqual(safe_name('.. / 甲 :<>?"*\\| 乙\0\u202e . '), "甲 乙")
        self.assertEqual(safe_name("aux.exe"), "_aux.exe")
        self.assertEqual(safe_name("LPT²"), "_LPT²")
        self.assertEqual(safe_name(".."), "B站视频")
        self.assertEqual(safe_name("😀" * 300), "😀" * 77)
        path = save_cover(self.art, self.folder, "../../文件.jpg:bad")
        self.assertEqual(path.parent, self.folder)
        self.assertNotIn(":", path.name)
        with self.assertRaises(ExportError):
            save_cover(self.art, self.folder / "..", "x")
        with self.assertRaises(ExportError):
            save_cover(self.art, self.home / ("长" * 235), "x")
        with self.assertRaises(ExportError):
            save_audio(self.source, self.folder, fmt="../x", **self.options)
