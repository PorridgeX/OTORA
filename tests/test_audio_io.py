"""Offline audio I/O checks with synthetic AAC packets and an in-memory HTTP socket."""

import io
import math
import threading
import unittest
from concurrent.futures import CancelledError
from contextlib import closing
from fractions import Fraction
from http.client import HTTPResponse
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import av
import numpy as np

from resonance import bili_source, engine
from resonance.audio_source import decode_progressive, open_audio
from resonance.bili_buffer import GrowingFile
from resonance.bili_online import BiliOnline


def make_dash(path, seconds=16):
    """Repeat one second of encoded noise to build a long indexed DASH fixture quickly."""
    rate = 48000
    with av.open(str(path), "w", options={"movflags": "dash", "frag_duration": "1000000"}) as out:
        stream = out.add_stream("aac", rate=rate)
        stream.layout = "stereo"
        noise = np.random.default_rng(112).normal(0, .1, (2, rate)).astype(np.float32)
        frame = av.AudioFrame.from_ndarray(noise, format="fltp", layout="stereo")
        frame.sample_rate = rate
        data = [bytes(p) for p in list(stream.encode(frame)) + list(stream.encode())]
        for i in range(math.ceil(seconds * rate / 1024)):
            packet = av.Packet(data[i % len(data)])
            packet.pts = packet.dts = i * 1024
            packet.duration = 1024
            packet.stream = stream
            packet.is_keyframe = True
            out.mux(packet)


def first_blocks(path, start, count=14):
    track = SimpleNamespace(path=path, start=start)
    session = SimpleNamespace(rate=44100, channels=2, cancelled=False, settings=engine._Settings())
    with closing(engine._decode(track, session)) as blocks:
        next(blocks)
        return np.vstack([next(blocks) for _ in range(count)])


class AudioIOTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "试听.mp4"

    def growing(self, size, duration=0):
        source = GrowingFile(self.path, duration)
        self.addCleanup(source.finish, failed=True)
        source.advance(size, self.path.stat().st_size)
        return source

    def test_buffered_dash_seek_matches_indexed_local_seek_after_resampling(self):
        full = self.root / "原片.mp4"
        make_dash(full)
        raw = full.read_bytes()
        self.path.write_bytes(raw[:-48000])
        buffer = GrowingFile(self.path, 16)
        self.addCleanup(buffer.finish, failed=True)
        buffer.advance(self.path.stat().st_size, len(raw))
        with patch("resonance.bili_buffer._READ_TIMEOUT", .2):
            for offset in (2.115, 7.873, 10.373):
                np.testing.assert_array_equal(first_blocks(self.path, offset), first_blocks(full, offset))
        self.assertFalse(buffer.finished)

    def test_preroll_retains_crossing_packet_and_does_not_skip_without_pts(self):
        stream = SimpleNamespace(start_time=800, time_base=Fraction(1, 1000),
                                 codec_context=SimpleNamespace(name="aac", profile="LC"))
        media = SimpleNamespace(format=SimpleNamespace(name="mov,mp4"))
        packets = [SimpleNamespace(pts=800 + i * 100, duration=100, is_keyframe=True,
                                   decode=Mock(return_value=[i])) for i in range(10)]
        media.demux = lambda s: iter(packets)
        self.assertEqual(list(decode_progressive(media, stream, 1.15)), [6, 7, 8, 9])
        packets[5].decode.assert_not_called()
        packets[0].pts = None
        self.assertEqual(list(decode_progressive(media, stream, 1.15)), list(range(10)))

    def test_far_seek_uses_stall_timeout_not_total_transfer_time(self):
        self.path.write_bytes(b"abcdef")
        buffer = self.growing(1)
        clock = SimpleNamespace(now=0.0)
        clock.monotonic = lambda: clock.now

        def wait(seconds):
            clock.now += min(10., seconds)
            if seconds >= 10.:
                buffer.advance(buffer.done + 1, 6)

        with (patch("resonance.bili_buffer.time", clock),
              patch.object(buffer._changed, "wait", wait), open_audio(self.path) as reader):
            reader.seek(4)
            self.assertEqual(reader.read(1), b"e")
            self.assertEqual(clock.now, 40.)
            reader.seek(5)
            with (patch.object(buffer._changed, "wait", lambda t: setattr(clock, "now", clock.now + t)),
                  self.assertRaises(TimeoutError)):
                reader.read(1)

    def test_detects_truncated_published_data_immediately(self):
        self.path.write_bytes(b"abc")
        buffer = self.growing(1)
        buffer.advance(3, 3)
        self.path.write_bytes(b"a")
        with open_audio(self.path) as reader, self.assertRaisesRegex(OSError, "不完整"):
            reader.read(3)

    def test_http_chunks_visible_and_cancellable_without_a_full_64k_read(self):
        class Fragmented(io.BytesIO):
            def read1(self, n=-1):
                return super().read(min(1024, n))

        body = Fragmented(b"HTTP/1.1 200 OK\r\nContent-Length: 65536\r\nContent-Type: audio/mp4\r\n\r\n" +
                          b"x" * 65536)
        response = HTTPResponse(SimpleNamespace(makefile=lambda *_: body))
        response.begin()
        stop = threading.Event()

        def report(done, total):
            self.assertEqual((done, total), (1024, 65536))
            self.assertEqual(self.path.read_bytes(), b"x" * done)
            stop.set()

        stream = bili_source.Stream(("mock://media",), 0, 0)
        with patch.object(bili_source, "_open", return_value=response), self.assertRaises(CancelledError):
            bili_source.download(stream, self.path, "test", stop, report)
        self.assertTrue(response.closed)

    def test_preview_starts_at_bitrate_based_watermark(self):
        player = SimpleNamespace(cur=None, lock=threading.Lock(), queue=[-1])
        lib = SimpleNamespace(register_preview=lambda *args, **kwargs: -1)
        preview = BiliOnline(self.root, lib, player, None)
        preview._temp = TemporaryDirectory()
        self.addCleanup(preview._temp.cleanup)
        preview._video = SimpleNamespace(bvid="test", part=lambda _: SimpleNamespace(cid=1))
        tracks = SimpleNamespace(audio=True, duration=60, referer="")
        started = []

        def download(_, path, ref, cancel, progress):
            player.play_preview = lambda tid: started.append(path.stat().st_size)
            chunk = bytes(16 * 1024)
            with path.open("wb") as out:
                for _ in range(60):
                    out.write(chunk)
                    out.flush()
                    progress(out.tell(), 60 * len(chunk))

        with (patch.object(bili_source, "get_tracks", return_value=tracks),
              patch.object(bili_source, "download", download)):
            preview._media(1, "title", "artist", True)
        self.assertEqual(started, [64 * 1024])
