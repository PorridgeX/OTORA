"""Offline transition tests using gated test oscillators, no music or devices."""

import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from resonance import smart_mix as sm


class SmartMixTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def signal(self, name, bpm=None, phase=0., amplitude=.2, lead=0., tail=0., harmonics=False):
        path = self.folder / f"{name}.wav"
        rate = 8000
        t = np.arange(30 * rate) / rate
        tone = np.sin(2 * np.pi * 220 * t)
        if harmonics:
            tone += .86 * np.sin(2 * np.pi * 440 * t) + .74 * np.sin(2 * np.pi * 660 * t)
        if bpm:
            tone *= .18 + .82 * np.exp(-((t - phase) % (60 / bpm)) * 21)
        tone[(t < lead) | (t >= 30 - tail)] = 0
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, rate, 0, "NONE", ""))
            f.writeframes((tone * amplitude * 32767).astype("<i2").tobytes())
        return dict(path=str(path), duration=30.)

    def test_aligned_pulses_follow_phase_and_conflicting_tempos_are_rejected(self):
        first = self.signal("A", bpm=120)
        for phase in (0., .12, .33):
            second = self.signal("B", bpm=120, phase=phase)
            plan = sm.plan_mix(first, second)
            self.assertAlmostEqual(plan.start + plan.length, 30)
            self.assertLess(abs(np.remainder(plan.start + phase + .25, .5) - .25), .03)
            self.assertGreater(plan.length, 3.)
        self.assertIsNone(sm.plan_mix(first, self.signal("B", bpm=95)))

    def test_edges_trim_silence_only_and_account_for_replaygain(self):
        first = self.signal("A", tail=2.1)
        second = self.signal("B", lead=1.25)
        plan = sm.plan_mix(first, second)
        self.assertAlmostEqual(plan.start + plan.length, 28., delta=.03)
        self.assertAlmostEqual(plan.skip, 1.15, delta=.03)
        for gain in (-6, 6):
            result = sm.plan_mix(first, dict(second, _mixGainDb=gain))
            self.assertEqual(result.gain_db, -np.sign(gain) * 4)
        self.assertIsNone(sm.plan_mix(first, dict(second, _mixGainDb=24)))
        self.assertIsNone(sm.plan_mix(first, self.signal("B", lead=5)))
        self.assertIsNone(sm.plan_mix(first, self.signal("B", amplitude=0)))

    def test_lyrics_protect_onsets_and_sustained_final_words(self):
        first = self.signal("A")
        second = self.signal("B")
        first["_mixLyrics"] = dict(synced=True, lines=[dict(start=25., end=30., words=[dict(end=29.)])])
        self.assertIsNone(sm.plan_mix(first, second))
        first["_mixOffset"] = 2.4
        second["_mixLyrics"] = dict(synced=True, creditLines=[0], lines=[dict(start=0), dict(start=2.2)])
        plan = sm.plan_mix(first, second)
        self.assertGreater(plan.start, 27.)
        self.assertLess(plan.skip + plan.length, 2.)
        second["_mixOffset"] = 1.
        self.assertIsNone(sm.plan_mix(first, second))

    def test_without_lyrics_sustained_central_harmonics_are_protected(self):
        clean, voiced = self.signal("A"), self.signal("B", harmonics=True)
        self.assertIsNone(sm.plan_mix(clean, voiced))
        self.assertIsNone(sm.plan_mix(voiced, clean))

    def test_repeats_short_tracks_previews_and_consecutive_album_slots_do_not_decode(self):
        a = dict(path="a", duration=120., releaseKey="release", trackNumber=5)
        b = dict(a, path="b", trackNumber=6)
        with patch.object(sm, "_decode") as decode:
            for item in [a, b, dict(path="b", duration=7.), dict(path="b", duration=90., online=True)]:
                self.assertIsNone(sm.plan_mix(a, item))
            decode.assert_not_called()

    def test_cancellation_and_stale_or_broken_media_decline_cleanly(self):
        first, second = self.signal("A"), self.signal("B")
        ticks = iter([True] * 3)
        self.assertIsNone(sm.plan_mix(first, second, lambda: next(ticks, False)))
        self.assertIsNone(sm.plan_mix(dict(first, duration=33.), second))
        Path(second["path"]).write_bytes(b"broken")
        self.assertIsNone(sm.plan_mix(first, second))
