"""Progressive decoding tests with a synthetic local DASH file."""

import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import av
import numpy as np

from resonance.audio_source import open_audio
from resonance.bili_buffer import GrowingFile, is_buffering


class BiliBufferTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "在线.m4s"
        self.buffer = GrowingFile(self.path, duration=8.0)
        self.addCleanup(self.buffer.finish, failed=True)

    def append(self, data, total=0):
        with self.path.open("ab") as writer:
            writer.write(data)
            writer.flush()
            self.buffer.advance(writer.tell(), total)

    def test_seek_and_read_across_chunks(self):
        self.append(b"abc", 6)
        self.assertTrue(is_buffering(str(self.path)))
        with open_audio(self.path) as source, ThreadPoolExecutor(1) as pool:
            self.assertEqual(source.read(99), b"abc")
            self.assertEqual(source.seek(-2, os.SEEK_END), 4)
            waiting = pool.submit(source.read, 2)
            try:
                with self.assertRaises(TimeoutError):
                    waiting.result(timeout=0.05)
                self.append(b"def", 6)
                self.assertEqual(waiting.result(timeout=1), b"ef")
                self.assertEqual(source.read(1), b"")
            finally:
                self.buffer.finish()
            self.assertEqual(source.seek(-4, os.SEEK_CUR), 2)
            self.assertEqual(source.read(), b"cdef")
        self.assertFalse(is_buffering(self.path))
        with open_audio(self.path) as local:
            self.assertFalse(getattr(local, "progressive", False))
            self.assertEqual(local.read(), b"abcdef")

    def test_unknown_length_and_clean_completion(self):
        self.append(b"abc")
        with open_audio(self.path) as source, ThreadPoolExecutor(1) as pool:
            self.assertFalse(source.seekable())
            with self.assertRaises(OSError):
                source.seek(0, os.SEEK_END)
            self.assertEqual(source.read(3), b"abc")
            waiting = pool.submit(source.read, 4)
            self.buffer.finish()
            self.assertEqual(waiting.result(timeout=1), b"")
            self.assertEqual(source.seek(0, os.SEEK_END), 3)

    def test_failure_wakes_reader_and_unregisters(self):
        self.append(b"a", 2)
        with open_audio(self.path) as source, ThreadPoolExecutor(1) as pool:
            source.read(1)
            waiting = pool.submit(source.read, 1)
            self.buffer.finish(failed=True)
            with self.assertRaisesRegex(OSError, "中止"):
                waiting.result(timeout=1)
        self.assertFalse(is_buffering(self.path))

    def test_cancel_waiting_session_does_not_cancel_other_readers(self):
        abort = threading.Event()
        self.append(b"a", 2)
        with open_audio(self.path, cancelled=abort.is_set) as source, ThreadPoolExecutor(1) as pool:
            source.read(1)
            waiting = pool.submit(source.read, 1)
            abort.set()
            with self.assertRaisesRegex(OSError, "中止"):
                waiting.result(timeout=1)
            self.append(b"b", 2)
            with open_audio(self.path) as other:
                self.assertEqual(other.read(), b"ab")

    def test_wait_before_first_write_is_bounded(self):
        with (
            patch("resonance.bili_buffer._READ_TIMEOUT", 0.01),
            self.assertRaises(TimeoutError),
            open_audio(self.path),
        ):
            self.fail("missing file opened")

    def test_dash_decodes_before_final_fragment_and_plays_through(self):
        # A seekable AVIO would probe the missing trailer and stall here.
        fixture = self.path.with_suffix(".mp4")
        options = {"movflags": "dash", "frag_duration": "1000000"}
        with av.open(str(fixture), "w", options=options) as output:
            stream = output.add_stream("aac", rate=44100)
            stream.layout = "stereo"
            rng = np.random.default_rng(123)
            for _ in range(8):
                noise = rng.normal(0, 0.1, (2, 44100)).astype("float32")
                frame = av.AudioFrame.from_ndarray(noise, format="fltp", layout="stereo")
                frame.sample_rate = 44100
                for packet in stream.encode(frame):
                    output.mux(packet)
            for packet in stream.encode():
                output.mux(packet)

        raw = fixture.read_bytes()
        prefix = 64 * 1024
        self.assertGreater(len(raw), prefix)
        self.append(raw[:prefix], len(raw))
        with patch("resonance.bili_buffer._READ_TIMEOUT", 1), open_audio(self.path) as source:
            self.assertEqual(source.duration, 8.0)
            with av.open(source, options={"protocol_whitelist": "pipe,fd"}) as player:
                frames = player.decode(audio=0)
                count = next(frames).samples
                self.assertGreater(count, 0)
                self.assertTrue(is_buffering(self.path))
                self.append(raw[prefix:], len(raw))
                self.buffer.finish()
                count += sum(frame.samples for frame in frames)
                self.assertGreaterEqual(count, 8 * 44100)
