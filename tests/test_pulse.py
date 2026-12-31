"""Offline PULSE timing and cache tests, using only synthetic signals."""

import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from resonance.pulse import analyze_pulse

RATE = 16_000


def transients(seconds, frequency=65, bpm=120):
    pcm = np.zeros(seconds * RATE)
    t = np.arange(RATE // 10) / RATE
    burst = np.sin(2 * np.pi * frequency * t) * np.exp(-20 * t)
    for onset in np.arange(.17, seconds, 60 / bpm):
        i = round(onset * RATE)
        dest = pcm[i:i + len(burst)]
        dest[:] = burst[:len(dest)]
    return pcm


class PulseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.wav"
        self.cache = Path(temp.name) / "cache"

    def write(self, data):
        with wave.open(str(self.path), "wb") as stream:
            stream.setnchannels(1 if data.ndim == 1 else 2)
            stream.setsampwidth(2)
            stream.setframerate(RATE)
            stream.writeframes((data * 24_000).astype("<i2").tobytes())

    def analyze(self, **kwargs):
        return analyze_pulse(self.path, self.cache, **kwargs)

    def test_anti_phase_preserves_beats_and_timestamps(self):
        signal = transients(20)
        self.write(np.column_stack((signal, -signal)))
        data = self.analyze()
        self.assertAlmostEqual(120, data["bpm"], delta=.2)
        self.assertGreater(data["confidence"], .8)
        np.testing.assert_allclose(data["beats"], np.arange(.17, 20, .5), atol=.015)
        self.assertEqual(data["fps"], 25)
        levels = np.asarray(data["envelope"])
        self.assertEqual(levels.shape, (500, 4))
        self.assertTrue(np.all((levels >= 0) & (levels <= 255)))
        self.assertFalse(data["drops"])
        json.dumps(data, allow_nan=False)

    def test_frequency_selective_attacks(self):
        self.write(np.concatenate([transients(3, f) for f in (65, 600, 6300)]))
        times, *bands = np.asarray(self.analyze()["hits"]).T
        np.testing.assert_allclose(times, np.arange(.17, 9, .5), atol=.015)
        for i, curve in enumerate(bands):
            active = times // 3 == i
            self.assertGreater(curve[active].min(), .7)
            self.assertLess(curve[~active].max(), .25)

    def test_local_beats_follow_tempo_changes_and_skip_rests(self):
        self.write(np.concatenate((transients(16), np.zeros(8 * RATE), transients(16, bpm=150))))
        beats = np.asarray(self.analyze()["beats"])
        self.assertFalse(np.any((beats > 17) & (beats < 23)))
        np.testing.assert_allclose(np.diff(beats[beats < 14]), .5, atol=.02)
        np.testing.assert_allclose(np.diff(beats[beats > 26]), .4, atol=.02)

    def test_drop_has_lead_in_and_sustained_release(self):
        hits = np.concatenate((.2 * transients(12), transients(12)))
        bed = np.sin(np.arange(len(hits)) * 2 * np.pi * 55 / RATE)
        bed[:12 * RATE] *= .01
        self.write(.8 * hits + .4 * bed)
        data = self.analyze()
        (drop, start, strength), = data["drops"]
        self.assertAlmostEqual(drop, 12.17, delta=.03)
        self.assertAlmostEqual(drop - start, 4, delta=.05)
        self.assertTrue(0 < strength <= 1)
        self.assertEqual(data["sections"][0][:2], [drop, 24.])

    def test_sustained_sections_without_drums(self):
        t = np.arange(40 * RATE) / RATE
        loud = ((8 <= t) & (t < 19)) | ((27 <= t) & (t < 36))
        self.write((.05 + .68 * loud) * np.sin(2 * np.pi * 440 * t))
        data = self.analyze()
        self.assertFalse(data["beats"] or data["drops"])
        sections = np.asarray(data["sections"])
        np.testing.assert_allclose(sections[:, :2], [[8, 19], [27, 36]], atol=.05)
        self.assertTrue(np.all((sections[:, 2] > 0) & (sections[:, 2] <= 1)))

    def test_no_sections_for_short_crash_or_gap(self):
        t = np.arange(25 * RATE) / RATE
        burst = (t >= 11) & (t < 13)
        for loud in (burst, ~burst):
            self.write((.05 + .68 * loud) * np.sin(2 * np.pi * 440 * t))
            self.assertEqual(self.analyze()["sections"], [])

    def test_silence_and_short_tail(self):
        self.write(np.zeros(10 * RATE + 1))
        data = self.analyze()
        self.assertIsNone(data["bpm"])
        self.assertEqual(data["confidence"], 0)
        self.assertFalse(data["beats"] or data["hits"] or data["drops"] or data["sections"])
        self.assertEqual(data["envelope"], [[0, 0, 0, 0]] * 251)

    def test_cancel_and_defer_do_not_publish(self):
        self.write(transients(12))
        with patch("resonance.pulse.open_audio", side_effect=AssertionError):
            self.assertEqual(self.analyze(active=lambda: False), {})
            self.assertEqual(self.analyze(defer=lambda: True), {})
        checks = iter([True] * 5 + [False])
        self.assertEqual(self.analyze(active=lambda: next(checks, False)), {})
        self.assertFalse(self.cache.exists())

    def test_cache_integrity_and_invalidation(self):
        self.write(transients(12))
        expected = self.analyze()
        self.assertTrue(expected["beats"])
        with patch("resonance.pulse.open_audio", side_effect=AssertionError):
            self.assertEqual(self.analyze(defer=lambda: True), expected)
            self.assertFalse(self.analyze(active=lambda: False))
        cache, = self.cache.glob("*.pulse")
        original = cache.read_bytes()
        for corrupt in (b"PLS2" + original[4:], original[:-1], b""):
            cache.write_bytes(corrupt)
            self.assertEqual(self.analyze(), expected)
            self.assertEqual(cache.read_bytes(), original)
        stamp = self.path.stat().st_mtime_ns + 2_000_000_000
        self.write(np.zeros(12 * RATE))
        os.utime(self.path, ns=(stamp, stamp))
        self.assertFalse(self.analyze()["hits"])

    def test_absent_or_damaged_source_and_unavailable_cache(self):
        self.assertEqual(self.analyze(), {})
        self.path.write_bytes(b"invalid media")
        self.assertEqual(self.analyze(), {})
        self.cache.touch()
        self.write(transients(12))
        self.assertTrue(self.analyze()["hits"])
