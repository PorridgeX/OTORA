"""Offline tests for peak-preserving overview generation and its file cache."""

import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave
from zlib import crc32

import av
import numpy as np

from resonance.audio_source import open_audio
from resonance.lyric_beats import estimate_bpm
from resonance.waveform import waveform, waveform_with_bpm


class WaveformTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.file = self.folder / "波形.wav"
        self.cache = self.folder / "cache"

    def write(self, data, rate=8000):
        with wave.open(str(self.file), "wb") as stream:
            stream.setparams((data.shape[1], 2, rate, 0, "NONE", ""))
            stream.writeframes(data.astype("<i2").tobytes())

    def read(self):
        return waveform(str(self.file), str(self.cache))

    def rms(self):
        return waveform(str(self.file), str(self.cache), rms=True)

    def tempo(self):
        return waveform_with_bpm(str(self.file), str(self.cache))

    def test_cancel_before_decode_and_on_cache_hit(self):
        self.write(np.zeros((8000, 1)))
        with patch("resonance.waveform.open_audio", side_effect=AssertionError("started decode")):
            self.assertEqual([], waveform(self.file, self.cache, active=lambda: False))
        before = self.tempo()
        self.assertEqual(([], None), waveform_with_bpm(self.file, self.cache, active=lambda: False))
        self.assertEqual(before, self.tempo())

    def test_cancel_while_decoding_skips_tempo_and_cache(self):
        self.write(np.zeros((480000, 2)), rate=48000)
        checks = 0

        def active():
            nonlocal checks
            checks += 1
            return checks < 8

        with patch("resonance.waveform._tempo", side_effect=AssertionError("cancelled tempo estimate")):
            self.assertEqual(([], None), waveform_with_bpm(self.file, self.cache, active=active))
        self.assertGreaterEqual(checks, 8)
        self.assertFalse(self.cache.exists())
        self.assertEqual([0.0] * 640, self.rms())

    def test_cancel_after_analysis_does_not_publish_cache(self):
        self.write(np.zeros((8000, 1)))
        enabled = True

        def cancel(*args):
            nonlocal enabled
            enabled = False

        with patch("resonance.waveform._tempo", side_effect=cancel):
            self.assertEqual([], waveform(self.file, self.cache, rms=True, active=lambda: enabled))
        self.assertFalse(self.cache.exists())

    def test_bpm_uses_full_resolution_rms_and_one_decode(self):
        # Opposite-phase pulses at 120 BPM. A mono downmix would be silent.
        data = np.zeros((20 * 44100, 2), dtype=np.int16)
        data.reshape(-1, 22050, 2)[:, :1102, :] = (16384, -16384)
        self.write(data, 44100)
        with (
            patch("resonance.waveform.av.open", wraps=av.open) as decode,
            patch("resonance.lyric_beats.estimate_bpm", wraps=estimate_bpm) as estimate,
        ):
            values = self.rms()
            cached, bpm = self.tempo()
            self.assertEqual(1, decode.call_count)
            estimate.assert_called_once()
            rms, fps = estimate.call_args.args
            self.assertEqual(55125, len(rms))
            self.assertEqual(44100 / 16, fps)
            self.assertAlmostEqual(0.5, rms.max())
            self.assertAlmostEqual(120, bpm, delta=1)
            self.assertEqual(cached, values)
            self.read()
            estimate.assert_called_once()  # Peak-only requests skip tempo.

    def test_missing_bpm_is_cached_even_if_estimation_fails(self):
        self.assertEqual(([], None), self.tempo())
        self.write(np.full((8000, 1), 8192))
        expected = ([1.0] * 640, None)
        with patch("resonance.lyric_beats.estimate_bpm", side_effect=RuntimeError("unavailable")):
            self.assertEqual(expected, self.tempo())
        with patch("resonance.waveform._overview", side_effect=AssertionError("cache miss")):
            self.assertEqual(expected, self.tempo())
            self.assertEqual(expected[0], self.rms())
        self.write(np.zeros((64000, 1)))
        self.assertEqual(([0.0] * 640, None), self.tempo())

    def test_rms_cache_migration_and_bpm_integrity(self):
        self.write(np.full((8000, 1), 8192))
        self.read()
        (peak,) = self.cache.glob("*.wfp")
        old = peak.read_bytes()
        cached = peak.with_suffix(".rms.wfp")
        cached.write_bytes(old)  # Pre-BPM RMS files used the peak cache format.
        with patch("resonance.lyric_beats.estimate_bpm", return_value=97.5) as estimate:
            expected = ([1.0] * 640, 97.5)
            self.assertEqual(expected, self.tempo())
            valid = cached.read_bytes()
            self.assertEqual(expected, self.tempo())
            estimate.assert_called_once()
            # A plausible tempo with a stale CRC still requires a fresh decode.
            cached.write_bytes(valid[:-8] + struct.pack("<d", 120))
            self.assertEqual(expected, self.tempo())
            # Also reject impossible tempos even when the CRC matches.
            header = struct.Struct("<4sqqI")
            version, stamp, size, _ = header.unpack_from(valid)
            for invalid in (float("nan"), 999):
                payload = valid[header.size:-8] + struct.pack("<d", invalid)
                cached.write_bytes(header.pack(version, stamp, size, crc32(payload)) + payload)
                self.assertEqual(expected, self.tempo())
            self.assertEqual(4, estimate.call_count)
            self.assertEqual(old, peak.read_bytes())
            self.assertEqual(valid, cached.read_bytes())

    def test_rms_preserves_energy_and_independent_disk_cache(self):
        data = np.zeros((64000, 2))
        data[:100] = (16384, -16384)  # Opposite phases do not cancel.
        data[100:200] = (16384, 0)  # Half of the channels contain energy.
        data[200:225] = (16384, 16384)  # Same peak, one quarter of the time.
        self.write(data)
        peaks = self.read()
        with patch("resonance.waveform.av.open", wraps=av.open) as decode:
            values = self.rms()
            self.assertEqual(1, decode.call_count)
        self.assertEqual([0.5, 0.5, 0.5], peaks[:3])
        self.assertEqual(640, len(values))
        self.assertEqual(1, values[0])
        self.assertAlmostEqual(2**-0.5, values[1])
        self.assertEqual(0.5, values[2])
        self.assertEqual([0.0] * 637, values[3:])
        self.assertEqual(2, len(list(self.cache.glob("*.wfp"))))
        with patch("resonance.waveform._overview", side_effect=AssertionError("cache miss")):
            self.assertEqual(values, self.rms())
            self.assertEqual(peaks, self.read())
        self.write(np.zeros((8000, 1)))
        self.assertEqual([0.0] * 640, self.rms())
        self.assertEqual([0.0] * 640, self.read())

    def test_rms_compaction_and_partial_tail(self):
        # A constant level stays constant even when the last reduction group
        # contains just a few samples rather than a complete decoder block.
        self.write(np.full((1_000_007, 1), 8192), rate=44100)
        self.assertEqual([1.0] * 640, self.rms())
        # 640 equally long sections, each with a single peak and a distinct
        # background level. Peak-only rendering would draw a flat line.
        data = np.repeat(np.arange(640)[:, None] * 24, 1600, axis=1)
        data[:, 0] = 16384
        self.write(data.reshape(-1, 1), rate=44100)
        expected = np.sqrt(np.mean(np.square(data, dtype=np.float64), axis=1))
        np.testing.assert_allclose(self.rms(), expected / expected.max(), rtol=1e-6)

    def test_rms_short_silent_and_unavailable(self):
        self.assertEqual([], self.rms())
        self.write(np.zeros((16, 2)))
        self.assertEqual([0.0] * 640, self.rms())
        self.write(np.ones((16, 1)))
        self.assertEqual([1.0] * 640, self.rms())

    def test_stereo_opposite_phase_and_pulses(self):
        data = np.zeros((64000, 2))
        data[100:200] = (16384, -16384)
        data[22000, 0] = -32768
        data[-1, 1] = 8192
        self.write(data)
        peaks = self.read()
        self.assertEqual(640, len(peaks))
        self.assertTrue(all(0 <= p <= 1 for p in peaks))
        self.assertEqual((0.5, 1, 0.25), (peaks[1], peaks[220], peaks[-1]))
        self.assertEqual(1.75, sum(peaks))

    def test_very_short_and_silent(self):
        self.write(np.zeros((32, 1)))
        self.assertEqual([0.0] * 640, self.read())

    def test_compacted_envelope_and_partial_tail(self):
        data = np.zeros((1_000_007, 1))
        data[500_002, 0] = -32768
        data[-1, 0] = 4096
        self.write(data, 44100)
        peaks = self.read()
        self.assertEqual(640, len(peaks))
        self.assertEqual(1, max(peaks[319:321]))
        self.assertEqual(0.125, peaks[-1])
        self.assertEqual(1.125, sum(peaks))

    def test_flac_decoding(self):
        self.file = self.folder / "无损.flac"
        with av.open(str(self.file), "w") as container:
            stream = container.add_stream("flac", rate=44100)
            stream.layout = "stereo"
            data = np.zeros((1, 88200), dtype=np.int16)
            data[0, 2777] = 16384
            frame = av.AudioFrame.from_ndarray(data, format="s16", layout="stereo")
            frame.sample_rate = 44100
            for packet in stream.encode(frame):
                container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        peaks = self.read()
        self.assertEqual(640, len(peaks))
        self.assertEqual(0.5, sum(peaks))
        self.assertEqual(1, sum(self.rms()))

        # Simulate a tag writer forgetting the end-of-metadata flag. The
        # decoder must still see every sample, including after a backward seek.
        good = self.file.read_bytes()
        pos = 4
        while not good[pos] & 0x80:
            pos += 4 + int.from_bytes(good[pos + 1:pos + 4], "big")
        broken = good[:pos] + bytes([good[pos] & 0x7f]) + good[pos + 1:]
        self.file = self.folder / "缺少结束标记.flac"
        self.file.write_bytes(broken)
        with open_audio(self.file) as source:
            self.assertEqual(source.read(), good)
            source.seek(pos)
            self.assertEqual(source.read(1), good[pos:pos + 1])
        self.assertEqual(self.read(), peaks)
        self.assertEqual(self.file.read_bytes(), broken)

    def test_cache_hit_repair_and_invalidation(self):
        self.write(np.zeros((8000, 1)))
        expected = self.read()
        (cached,) = self.cache.glob("*.wfp")
        with patch("resonance.waveform._overview", side_effect=AssertionError("cache miss")):
            self.assertEqual(expected, self.read())
        cached.write_bytes(cached.read_bytes()[:-4] + bytes([1, 2, 3, 4]))
        self.assertEqual(expected, self.read())
        stamp = self.file.stat().st_mtime_ns + 2_000_000_000
        self.write(np.full((8000, 1), 8192))
        os.utime(self.file, ns=(stamp, stamp))
        self.assertEqual([0.25] * 640, self.read())
        self.write(np.full((9000, 1), 16384))
        os.utime(self.file, ns=(stamp, stamp))
        self.assertEqual([0.5] * 640, self.read())
        self.assertEqual([cached], list(self.cache.iterdir()))

    def test_long_file_budget_and_readonly_cache(self):
        self.write(np.full((16000, 2), 16384))
        with patch("resonance.waveform._MAX_SECONDS", 1):
            self.assertEqual([], self.read())
        with patch("resonance.waveform._DEADLINE", -1):
            self.assertEqual([], self.read())
        self.cache.touch()
        self.assertEqual([0.5] * 640, self.read())

    def test_corrupt_and_missing(self):
        self.assertEqual([], self.read())
        self.file.write_bytes(b"bad input")
        self.assertEqual([], self.read())
        self.assertFalse(self.cache.exists())
