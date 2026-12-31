"""Silent, deterministic transport and DSP checks, independent of decoder timing."""

import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from resonance import engine as audio


def _pcm(n, level=.5, channels=2):
    pcm = np.full((n, channels), level, dtype=np.float32)
    if channels == 2:
        pcm[:, 1] *= -.5
    return pcm


def _append(track, samples):
    track.queue.append(samples)
    track.produced += len(samples)


def _session(samples, **options):
    current = audio._Track("a")
    _append(current, samples)
    session = audio._Session(current, False, audio._Settings(volume=1).changed(options))
    session.channels, session.rate = samples.shape[1], 48000
    session.loading = False
    return session


def _render(session, count, underflow=False):
    out = np.empty((count, session.channels), dtype="f")
    timing = SimpleNamespace(currentTime=0., outputBufferDacTime=.01)
    session.callback(out, count, timing, SimpleNamespace(output_underflow=underflow))
    return out


def _overlap(session, start=256, length=4800, level=.5, gain_db=0.):
    track = session.current
    following = audio._Track("b", gain_db=gain_db, transitions=1)
    track.following = following
    track.next_request = ((following.path, gain_db), 77)
    track.mix_plan = SimpleNamespace(gain_db=0., start=start / session.rate)
    pcm = _pcm(length + 256, level, session.channels)
    _append(following, pcm)
    track.mix = audio._Overlap(track.mix_plan, following, track.next_request,
                               start, pcm[:length], deque([pcm[length:]]), 0)
    return following


class RenderTests(unittest.TestCase):
    def test_unprocessed_full_scale_and_small_signals_are_bit_exact(self):
        for channels in (1, 2):
            signal = np.random.default_rng(31).uniform(-1, 1, (10001, channels)).astype("f")
            signal[0:4, 0] = (1, -1, 1e-20, -1e-20)
            session = _session(signal)
            actual = np.vstack([_render(session, n) for n in (17, 64, 4097, 5823)])
            np.testing.assert_array_equal(actual, signal)
            self.assertEqual(session.underruns, 0)

    def test_volume_slew_is_independent_of_partial_buffers_and_reversals(self):
        def run(sizes):
            session = _session(_pcm(512))
            _render(session, 1)
            session.settings = session.settings.changed({"volume": 0})
            release = np.vstack([_render(session, size) for size in sizes])
            session.settings = session.settings.changed({"volume": 1})
            attack = np.vstack([_render(session, size) for size in (17, 23, 32, 80)])
            return np.vstack((release, attack))[:, 0]

        expected = run([73])
        signal = run([1, 8, 32, 32])
        np.testing.assert_array_equal(signal, expected)
        self.assertEqual(signal[0], .5)
        self.assertTrue(0 < signal[73] < .5)
        self.assertLess(np.max(np.abs(np.diff(signal))), .005)
        self.assertTrue((signal[73 + 127:] == .5).all())

    def test_automation_survives_both_mix_boundaries_and_replaygain(self):
        for at in (256, 256 + 4800):
            session = _session(_pcm(6000), replaygain=True)
            _overlap(session, gain_db=-6)
            _render(session, at - 24)
            session.settings = session.settings.changed({"volume": 0})
            envelope = _render(session, 200)[:, 0]
            self.assertGreater(envelope[80], .07)
            self.assertLess(np.max(np.abs(np.diff(envelope))), .006)
            self.assertFalse(envelope[128:].any())

    def test_boosted_peak_protection_preserves_relative_channel_levels(self):
        pcm = _pcm(10301)
        pcm[:, 0] = np.linspace(-1., 1., len(pcm))
        pcm[:, 1] = -.5 * pcm[:, 0]
        session = _session(pcm, preamp=12)
        out = _render(session, len(pcm))
        self.assertLess(np.abs(out).max(), 1.)
        self.assertGreater(np.abs(out).max(), .98)
        np.testing.assert_array_equal(out[:, 0], -2 * out[:, 1])
        self.assertTrue(np.all(np.diff(out[:, 0]) > 0))
        quiet = np.abs(pcm[:, 0]) < .22
        np.testing.assert_allclose(out[quiet], pcm[quiet] * 10 ** .6, atol=1e-7)

    def test_correlated_peaks_have_no_level_steps_at_mix_boundaries(self):
        session = _session(_pcm(6000, 1.))
        _overlap(session, level=1.)
        signal = np.vstack([_render(session, n) for n in (257, 1050, 3800)])[:, 0]
        self.assertEqual(signal[255], 1.)
        self.assertEqual(signal[5056], 1.)
        self.assertLess(np.max(np.abs(np.diff(signal))), .001)
        self.assertLess(signal[2400], 1.)

    def test_boost_automation_is_smooth_at_full_scale(self):
        session = _session(_pcm(1000, 1.))
        frames = [_render(session, 128)]
        for db in (6, 0):
            session.settings = session.settings.changed({"preamp": db})
            frames.extend(_render(session, n) for n in (29, 41, 128))
        signal = np.vstack(frames)[:, 0]
        self.assertEqual(signal[0], 1.)
        self.assertEqual(signal[-1], 1.)
        self.assertLess(np.max(np.abs(np.diff(signal))), .001)

    def test_starvation_and_short_recovery_do_not_move_the_media_clock_over_padding(self):
        for channels in (1, 2):
            session = _session(_pcm(250, channels=channels))
            out = _render(session, 256)
            self.assertEqual(out[0, 0], .5)
            self.assertFalse(out[249:].any())
            self.assertLess(np.max(np.abs(np.diff(out[:, 0]))), .012)
            self.assertFalse(_render(session, 32).any())
            self.assertEqual(session.clock[1], 250)
            _append(session.current, _pcm(128, channels=channels))
            signal = np.vstack([_render(session, count) for count in (1, 23, 36, 68)])
            self.assertEqual(signal[0, 0], 0)
            self.assertEqual(signal[-1, 0], .5)
            self.assertLess(np.max(np.abs(np.diff(signal[:, 0]))), .012)
            self.assertEqual(session.clock[1], 378)
            self.assertEqual(session.underruns, 2)

    def test_empty_packet_releases_last_sample_once_and_host_underrun_fades_in(self):
        session = _session(_pcm(128))
        _render(session, 128)
        tail = _render(session, 128)
        self.assertEqual(tail[0, 0], .5)
        self.assertEqual(tail[-1, 0], 0)
        self.assertFalse(_render(session, 128).any())
        self.assertEqual(session.clock[1], 128)
        _append(session.current, _pcm(256))
        _render(session, 128)
        resumed = _render(session, 128, underflow=True)
        self.assertEqual(resumed[0, 0], 0)
        self.assertEqual(resumed[-1, 0], .5)
        self.assertEqual(session.underruns, 3)

    def test_one_sample_before_starvation_does_not_click_or_extend_the_dac_deadline(self):
        session = _session(_pcm(129))
        _render(session, 128)
        tail = _render(session, 128)
        self.assertEqual(tail[0, 0], .5)
        self.assertEqual(tail[-1, 0], 0)
        self.assertLess(np.abs(np.diff(tail[:, 0])).max(), .012)
        before = session.clock
        self.assertFalse(_render(session, 128).any())
        self.assertEqual(session.clock, before)

    def test_pause_completion_cannot_silence_the_last_release_block(self):
        session = _session(_pcm(2048), fadeOutMs=20)
        _render(session, 200)
        session.suspend()
        release = session.transport

        def stop_if_complete(_):
            # Let the decoder observe the transition while NumPy is still
            # filling the meter, as can happen when it releases the GIL.
            if release.done == release.length:
                session.transport = None

        with patch.object(session.meter, "write", side_effect=stop_if_complete):
            tail = _render(session, 1024)
        self.assertEqual(release.done, 960)
        self.assertEqual(tail[0, 0], .5)
        self.assertGreater(tail[480, 0], .24)
        self.assertFalse(tail[959:].any())
        self.assertEqual(session.clock[1], 1160)

    def test_dac_clock_commits_only_after_entire_splice(self):
        session = _session(_pcm(6000))
        first, next_track = session.current, _overlap(session)
        _render(session, 100)
        prior = session.clock
        self.assertEqual(prior[:2], (first, 100))

        def inspect(_):
            self.assertIs(session.current, next_track)
            self.assertIs(session.clock, prior)

        with patch.object(session.meter, "write", side_effect=inspect):
            _render(session, 5000)
        self.assertEqual(session.clock[:2], (next_track, 4844))
        self.assertGreater(session.dac_until, prior[2])
        session.dac_until = 0
        self.assertEqual(session.clock, (next_track, 4844, 0))

    def test_wrapping_meter_matches_stereo_reference_even_for_mono_and_large_writes(self):
        rng = np.random.default_rng(32)
        for channels in (1, 2):
            meter = audio._Meter()
            raw = np.zeros_like(meter.buffer)
            for count in (17, 4096, 3600, 620, 9407, 5):
                data = rng.normal(0., .05, (count, channels)).astype("f")
                meter.write(data)
                raw = np.vstack((raw, np.broadcast_to(data, (count, 2))))[-4096:]
                peaks, levels = meter.read(48000)
                np.testing.assert_array_equal(peaks, np.abs(raw).max(axis=0))
                mag = np.abs(np.fft.rfft(raw * audio._WINDOW, axis=0)).max(axis=1)
                amp = np.maximum.reduceat(mag, audio._bins(48000))[:-1] * 4 / len(raw)
                expected = np.clip(1 + 20 * np.log10(np.maximum(amp, 1e-6)) / 78, 0, 1)
                np.testing.assert_allclose(levels, expected, atol=2e-5)
