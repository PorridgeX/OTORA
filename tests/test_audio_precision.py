"""Compare the decoder's PCM directly, without opening an audio device."""

import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np

from resonance import engine


def _wav(path, data, rate):
    pcm = np.asarray(data, dtype="<i4")
    with wave.open(str(path), "wb") as output:
        output.setparams((pcm.shape[1], 3, rate, len(pcm), "NONE", ""))
        output.writeframes(pcm.view("u1").reshape(-1, 4)[:, :3].tobytes())


def _encode(path, codec, pcm, fmt="s16"):
    with av.open(str(path), "w") as container:
        stream = container.add_stream(codec, rate=48000)
        stream.layout = "stereo"
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format=fmt, layout="stereo")
        frame.sample_rate = 48000
        frame.pts = 0
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


def _decode(path, rate, start=0.0, eq=(0,) * 10, channels=2):
    session = SimpleNamespace(
        cancelled=False, rate=rate, channels=channels, settings=engine._Settings(eq=eq)
    )
    chunks = engine._decode(engine._Track(path, start=start), session)
    next(chunks)
    blocks = list(chunks)
    return np.concatenate(blocks) if blocks else np.empty((0, channels), dtype="f")


class AudioPrecisionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "测试信号.wav"

    def test_same_rate_preserves_all_24_bits_and_seek_to_end(self):
        pcm = np.random.default_rng(4).integers(-(2**23), 2**23, (48000, 2), dtype="i4")
        pcm[:2] = [[-8388608, 8388607], [1, -1]]
        _wav(self.path, pcm, 48000)
        expected = pcm.astype("f") / 8388608
        np.testing.assert_array_equal(_decode(self.path, 48000), expected)
        np.testing.assert_array_equal(_decode(self.path, 48000, 47999 / 48000), expected[-1:])
        self.assertEqual(len(_decode(self.path, 48000, 2)), 0)

    def test_passband_phase_and_rejection_above_output_nyquist(self):
        for source, dest, stop in [(48000, 44100, 23000), (96000, 48000, 25000)]:
            with self.subTest(source=source, dest=dest):
                t = np.arange(source)[:, None] / source
                pcm = np.rint(2**22 * np.sin(2 * np.pi * t * [20000, stop]))
                _wav(self.path, pcm, source)
                output = _decode(self.path, dest)
                expected = 0.5 * np.sin(2 * np.pi * 20000 * np.arange(dest) / dest)
                # Ignore only the filter's leading and trailing boundary.
                np.testing.assert_allclose(output[256:-256, 0], expected[256:-256], atol=2e-6)
                self.assertLess(np.max(np.abs(output[256:-256, 1])), 1e-6)

    def test_seek_keeps_output_phase_and_duration_across_rates(self):
        for source, dest in [(44100, 48000), (48000, 44100), (192000, 44100)]:
            with self.subTest(source=source, dest=dest):
                pcm = np.random.default_rng(12).integers(-2**22, 2**22, (2 * source + 317, 2))
                _wav(self.path, pcm, source)
                linear = _decode(self.path, dest)
                self.assertEqual(len(linear), round(len(pcm) * dest / source))
                for start in (0.046433, 0.50001, 1.234567, 1.99998):
                    resumed = _decode(self.path, dest, start)
                    np.testing.assert_array_equal(resumed, linear[round(start * dest):])

    def test_seek_prerolls_low_frequency_equalizer(self):
        t = np.arange(88200) / 44100
        pcm = np.rint(2**20 * np.sin(2 * np.pi * 31 * t))
        _wav(self.path, pcm[:, None], 44100)
        curve = (12,) + (0,) * 9
        start = 1.234567
        linear = _decode(self.path, 48000, eq=curve, channels=1)
        resumed = _decode(self.path, 48000, start, eq=curve, channels=1)
        np.testing.assert_allclose(resumed, linear[round(start * 48000):], atol=5e-7)

    def test_sub_filter_length_clips_are_not_dropped_or_padded(self):
        for source, dest, count in [(44100, 48000, 1), (48000, 44100, 96), (192000, 48000, 481)]:
            with self.subTest(source=source, count=count):
                _wav(self.path, np.tile([2**21, -2**21], (count, 1)), source)
                expected = np.tile([0.25, -0.25], (round(count * dest / source), 1))
                np.testing.assert_allclose(_decode(self.path, dest), expected, atol=2e-7)

    def test_compressed_packet_offsets_and_aac_encoder_padding(self):
        n = 48000 * 3 + 317
        value = np.rint(8192 * np.sin(2 * np.pi * 1000 * np.arange(n) / 48000))
        pcm = np.column_stack([value, -value]).astype("<i2")
        for ext, codec in [(".m4a", "aac"), (".mp3", "libmp3lame"), (".flac", "flac")]:
            if codec not in av.codecs_available:
                continue
            with self.subTest(codec=codec):
                path = self.path.with_suffix(ext)
                _encode(path, codec, pcm)
                self.assertEqual(len(_decode(path, 48000)), n)
                linear = _decode(path, 44100)
                self.assertEqual(len(linear), round(n * 44100 / 48000))
                start = 1.234567
                resumed = _decode(path, 44100, start)
                np.testing.assert_allclose(resumed, linear[round(start * 44100):], atol=2e-5)

    def test_bad_float_sample_does_not_silence_the_remaining_song(self):
        pcm = np.full((48000, 2), 0.25, dtype="f")
        pcm[1024:1026] = [[np.nan, -np.inf], [np.inf, np.nan]]
        _encode(self.path, "pcm_f32le", pcm, "flt")
        for rate in (48000, 44100):
            output = _decode(self.path, rate, eq=(0, 0, 3) + (0,) * 7)
            self.assertTrue(np.isfinite(output).all())
            np.testing.assert_allclose(output[-1000:], 0.25, atol=1e-6)
