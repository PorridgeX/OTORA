"""Stereo karaoke, sample clocks, cancellation and offline separation tests."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from resonance import engine, karaoke, vocal_windows
from resonance.api import DesktopAPI
from tests.test_audio_render import _append, _pcm, _render, _session
from tests.test_engine import _DEVICE, _Sink, signal, wait_for


def _attach(session, voice, level=0, second=0):
    track = session.current
    job = karaoke.Karaoke(lambda: session, None, None)
    job.level = level
    job.cache = (job._output(session), ((second, voice),))
    track.karaoke = job
    return job


class MixTests(unittest.TestCase):
    def test_only_voice_changes_and_original_is_exact(self):
        voice = np.full((15000, 2), .2, dtype="f")
        backing = _pcm(15000, .35)
        original = backing + voice
        session = _session(original)
        job = _attach(session, voice)
        _render(session, 1500)
        np.testing.assert_allclose(_render(session, 1500), backing[1500:3000])
        job.level = 35
        _render(session, 1500)
        np.testing.assert_allclose(_render(session, 2000), backing[4500:6500] + .07, atol=1e-7)
        job.level = 100
        _render(session, 1500)
        np.testing.assert_array_equal(_render(session, 5000), original[8000:13000])
        self.assertEqual(session.current.consumed, 13000)
        self.assertEqual(session.underruns, 0)

    def test_slew_and_reversal_are_continuous_in_small_host_packets(self):
        session = _session(_pcm(7000))
        job = _attach(session, _pcm(9000, .25))
        parts = [_render(session, n) for n in (1, 73, 512)]
        job.level = 100
        parts.extend(_render(session, n) for n in (3, 677))
        job.level = 0
        parts.extend(_render(session, n) for n in (2, 63, 4444))
        wave = np.concatenate(parts)[:, 0]
        self.assertLess(np.abs(np.diff(wave)).max(), .00017)
        self.assertAlmostEqual(wave[1200], .5)
        self.assertAlmostEqual(wave[-1], .25)

    def test_uncovered_or_wrong_output_data_is_not_subtracted(self):
        pcm = _pcm(4000)
        session = _session(pcm)
        job = _attach(session, _pcm(5000, .3), second=15)
        np.testing.assert_array_equal(_render(session, 2000), pcm[:2000])
        job.cache = ((96000, 2, (0,) * 10), ((0, _pcm(5000)),))
        np.testing.assert_array_equal(_render(session, 2000), pcm[2000:])

    def test_adjacent_chunks_do_not_double_subtract_in_the_overlap(self):
        session = _session(_pcm(5000))
        session.current.start = 5 - 400 / session.rate
        left, right = _pcm(242400, .3), _pcm(6000, .2)
        job = _attach(session, left)
        job.cache = (job._output(session), ((0, left), (5, karaoke._join(left, right, session.rate))))
        session.current.vocal_cut = 1.
        out = _render(session, 3500)[:, 0]
        self.assertAlmostEqual(out[400], .2, places=6)
        self.assertAlmostEqual(out[-1], .3, places=6)
        self.assertLess(np.max(np.abs(np.diff(out))), .00005)

    def test_gapless_successor_does_not_inherit_suppression(self):
        session = _session(_pcm(1000))
        _attach(session, _pcm(7000, .3))
        track = session.current
        track.vocal_cut, track.eof = 1., True
        following = engine._Track("other")
        _append(following, _pcm(1000))
        track.next_request, track.following = (("other", 0.), 3), following
        out = _render(session, 1500)
        np.testing.assert_allclose(out[:1000], _pcm(1000, .2), atol=1e-7)
        np.testing.assert_array_equal(out[1000:], _pcm(500))
        self.assertIsNone(session.current.karaoke)

    def test_seek_starts_fully_separated_even_inside_cached_pcm(self):
        pcm = _pcm(32000)
        session = _session(pcm)
        job = _attach(session, pcm.copy())
        job.prime(session)
        self.assertEqual(session.current.vocal_cut, 1.)
        self.assertFalse(_render(session, 4096).any())

    def test_cancelled_prime_does_not_move_the_clock(self):
        session = _session(_pcm(600))
        job = _attach(session, _pcm(600), second=40)
        worker = threading.Thread(target=job.prime, args=(session,), daemon=True)
        worker.start()
        self.assertTrue(job._wake.wait(1))
        self.assertTrue(worker.is_alive())
        session.cancelled = True
        job.reposition()
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(session.current.consumed, 0)

    def test_removed_peaks_stay_bounded_and_preserve_stereo_balance(self):
        session = _session(_pcm(6000, .9))
        _attach(session, _pcm(7000, -.4))
        session.current.vocal_cut = 1.
        out = _render(session, 5500)
        self.assertLess(np.max(out), 1.)
        np.testing.assert_array_equal(out[:, 0], -2 * out[:, 1])


class SeparationTests(unittest.TestCase):
    def test_enhances_the_leading_consonant_without_changing_sides_or_kick(self):
        voice = np.zeros((2, 256, 30), dtype=np.complex64)
        voice[:, 8, :] = .8
        voice[:, 50:90, 8:10] = .24
        voice[:, 50:90, 10:15] = .92
        mix = np.ones_like(voice)
        mix[0, 80:90] += 2
        mix[1, 80:90] -= 2
        original = voice.copy()
        result = vocal_windows._clean_attacks(mix, voice)
        self.assertGreater(result[0, 64, 8].real, .29)
        np.testing.assert_array_equal(result[:, :15], original[:, :15])
        np.testing.assert_array_equal(result[:, 80:90], original[:, 80:90])
        np.testing.assert_array_equal(result[:, :, -4:], original[:, :, -4:])

    def test_stereo_src_phase_and_equalizer_match_the_dry_path(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "tones.wav"
        signal(path, rate=48000, length=8., frequency=1395)
        w = karaoke._window(path, 2, lambda: True)
        v = vocal_windows.stereo_vocals(None, w, lambda a: a / 1.03, context=karaoke._CONTEXT)
        for rate in (22050, 44100, 48000, 96000):
            eq = (0, 0, 0, 0, 0, 3, 0, 0, 0, 0)
            stem = karaoke._project(v, (rate, 2, eq))
            session = _session(_pcm(10), eq=eq)
            session.rate = rate
            src = np.vstack([chunk for chunk in engine._decode(engine._Track(path, start=2.), session)
                             if chunk is not None])
            self.assertEqual(stem.shape, (5 * rate + rate // 20, 2))
            np.testing.assert_allclose(stem, src[:len(stem)], atol=5e-5)


class TransportTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "source.wav"
        signal(self.path, rate=44100, length=35., frequency=850)
        self.sinks = []

        def open_output(*args):
            result = _Sink(*args)
            self.sinks.append(result)
            return result

        self.enterContext(patch.object(engine, "_open_stream", open_output))
        self.enterContext(patch.object(engine, "_outputs", return_value=[_DEVICE]))
        self.enterContext(patch.object(vocal_windows, "_session", return_value=object()))
        self.pack = Mock()
        self.pack.files.return_value = [self.path]
        self.audio = engine.Engine()
        self.addCleanup(self.audio.close)
        self.audio.load(self.path)
        wait_for(lambda: self.audio.status()["playing"])

    def test_slow_model_seek_never_emits_dry_pcm_and_rapid_seeks_cancel(self):
        stall, started, release = (threading.Event() for _ in range(3))
        self.addCleanup(release.set)

        def separate(_, stereo, *, context):
            if stall.is_set():
                started.set()
                release.wait(3)
            left = vocal_windows._EDGE - context
            return stereo[:, left:left + vocal_windows._CORE + 2 * context].copy()

        self.enterContext(patch.object(vocal_windows, "stereo_vocals", separate))
        self.audio.set_vocals(self.path, 0, self.pack)
        job = self.audio._session.current.karaoke
        wait_for(lambda: len(job.cache[1]) >= 2)
        self.assertEqual(len(self.sinks), 1)
        self.audio.seek(2.28)
        wait_for(lambda: self.audio.status()["playing"])
        self.assertLess(np.abs(self.sinks[-1].render(4096)).max(), .00005)
        stall.set()
        self.audio.seek(14.)
        self.assertTrue(started.wait(1))
        self.audio.seek(21.384)
        self.audio.seek(28.255)
        wait_for(lambda: self.audio._session.current.produced > 0)
        self.assertTrue(self.audio.status()["loading"])
        self.assertFalse(self.audio.status()["playing"])
        self.assertEqual(self.audio.status()["position"], 28.255)
        self.assertEqual(self.audio._session.current.consumed, 0)
        release.set()
        wait_for(lambda: self.audio.status()["playing"])
        self.assertLess(np.abs(self.sinks[-1].render(4096)).max(), .00005)
        self.assertIs(self.audio._session.current.karaoke, job)
        self.audio.configure({"pureListening": True})
        wait_for(lambda: not job._running)
        self.assertNotIn("karaoke", self.audio.status())
        self.assertEqual(job.cache, (None, ()))

    def test_turning_off_while_waiting_resumes_without_waiting_for_inference(self):
        release, started = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def separate(*args, **kwargs):
            started.set()
            release.wait(3)
            return np.zeros((2, vocal_windows._CORE + 2 * karaoke._CONTEXT), dtype="f")

        self.enterContext(patch.object(vocal_windows, "stereo_vocals", separate))
        self.audio.set_vocals(self.path, 0, self.pack)
        self.assertTrue(started.wait(1))
        self.audio.seek(20.)
        wait_for(lambda: self.audio._session.current.produced > 0)
        self.audio.set_vocals(self.path, 100, self.pack)
        wait_for(lambda: self.audio.status()["playing"], 1)
        self.assertGreater(np.abs(self.sinks[-1].render(512)).max(), .05)
        release.set()

    def test_invalid_or_stale_commands_are_rejected_before_loading_weights(self):
        for level in (-1, True, "20", 51.2, 101):
            with self.assertRaises(ValueError):
                self.audio.set_vocals(self.path, level, self.pack)
        with self.assertRaises(ValueError):
            self.audio.set_vocals("an old track", 0, self.pack)
        self.pack.files.assert_not_called()

    def test_bridge_checks_song_and_pure_mode(self):
        api = DesktopAPI.__new__(DesktopAPI)
        api._lib = None
        api._player = SimpleNamespace(lock=threading.Lock(), cur={"id": 1, "path": str(self.path)},
                                      settings={}, engine=self.audio, _sync=Mock())
        api._timing = SimpleNamespace(english_pack=SimpleNamespace(vocals=self.pack))
        self.pack.status.return_value = {"installed": True}
        with self.assertRaises(ValueError):
            api._call("vocals", {"id": 2, "level": 0})
        api._player.settings["pureListening"] = True
        with self.assertRaises(ValueError):
            api._call("vocals", {"id": 1, "level": 0})
        with self.assertRaises(ValueError):
            api._call("vocalPack", {"action": "install"})
        api._player.settings["pureListening"] = False
        self.assertIsNone(api._call("vocals", {"id": 1, "level": 100}))
        self.pack.files.assert_not_called()
