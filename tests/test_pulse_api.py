"""PULSE desktop bridge with a real, disposable library and a silent transport."""

import json
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.playback_session import restore_settings
from resonance.player import Player
from tests.test_player import Clock
from tests.test_pulse import RATE, transients


class PulseAPITests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        music = self.home / "music"
        music.mkdir()
        for title in ("First", "Second"):
            with wave.open(str(music / f"{title}.wav"), "wb") as wav:
                wav.setparams((1, 2, RATE, 0, "NONE", ""))
                wav.writeframes((transients(12) * 24000).astype("<i2").tobytes())
        library = Library(self.home)
        library.scan([music])
        self.one, self.two = library.query_ids({})
        for key, credit in ((self.one, "Alice / Bob"), (self.two, "Carol")):
            library.edit(key, {"artist": credit, "album": "Shared", "albumArtist": ""})

        self.enterContext(patch.object(Player, "_run", lambda player: None))
        self.enterContext(patch("resonance.player.Engine", return_value=Clock()))
        self.api = DesktopAPI(self.home, media=False)
        self.addCleanup(self.api._player.close)
        self.call = self.api._call
        self.defaults = self.call("init", {})["settings"].copy()
        self.call("config", {"labPulse": True})
        self.started = self.call("start", {"id": self.one})
        self.request = {"id": self.one, "token": "first"}

    def test_lab_defaults_validation_and_restore(self):
        defaults = {"labLiquid": False, "labPulse": False, "pulseKick": 100, "pulseSnare": 100}
        self.assertEqual({k: self.defaults[k] for k in defaults}, defaults)
        settings = self.call("config", {"labLiquid": True, "pulseKick": 0, "pulseSnare": 200})
        for key, values in (("lyricStyle", ["pulse", "liquid"]),
                            ("labLiquid", [0, 1, "true"]), ("labPulse", [0, 1, None]),
                            ("pulseKick", [False, -1, 201]), ("pulseSnare", [1.0, "5", None])):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.call("config", {key: value})
        self.assertEqual(settings["pulseKick"], 0)
        self.assertEqual(settings["pulseSnare"], 200)
        self.assertEqual(settings["lyricStyle"], "ambient")
        restored = restore_settings(dict(settings, labPulse="yes", pulseKick=201, lyricStyle="liquid"))
        self.assertFalse(restored["labPulse"])
        self.assertEqual(restored["pulseKick"], 100)
        self.assertEqual(restored["lyricStyle"], "ambient")
        self.assertTrue(restored["labLiquid"])
        self.assertEqual(restored["pulseSnare"], 200)

    def test_pure_mode_locks_labs_without_overwriting_saved_preferences(self):
        labs = {"labLiquid": True, "labPulse": True, "pulseKick": 15, "pulseSnare": 141}
        self.call("config", labs)
        quiet = self.call("config", {"pureListening": True})
        self.assertFalse(quiet["labPulse"] or quiet["labLiquid"])
        for key, value in labs.items():
            self.assertIn(key, quiet["pureLocked"])
            with self.assertRaises(ValueError):
                self.call("config", {key: value})
        self.api._player.close()
        other = DesktopAPI(self.home, media=False)
        self.addCleanup(other._player.close)
        self.assertFalse(other._call("init", {})["settings"]["labPulse"])
        restored = other._call("config", {"pureListening": False})
        self.assertEqual({k: restored[k] for k in labs}, labs)

    def test_offline_analysis_and_cache(self):
        with (
            patch("socket.socket.connect", side_effect=AssertionError) as connect,
            patch("socket.getaddrinfo", side_effect=AssertionError) as resolve,
        ):
            # A caller-supplied path must never override the selected library track.
            cues = self.call("pulse", dict(self.request, path=str(self.home / "absent.wav")))
            self.assertAlmostEqual(cues["bpm"], 120, delta=.25)
            self.assertTrue(cues["hits"])
            self.assertEqual(len(cues["envelope"]), 12 * cues["fps"])
            self.assertEqual(json.loads(json.dumps(cues, allow_nan=False)), cues)
            self.assertEqual(len(list((self.home / "pulse").glob("*.pulse"))), 1)
            with patch("resonance.pulse.open_audio", side_effect=AssertionError):
                self.assertEqual(self.call("pulse", dict(self.request, token="again")), cues)
            connect.assert_not_called()
            resolve.assert_not_called()

    def test_playing_track_carries_pin_identities(self):
        first = self.started["track"]
        self.assertEqual(first["artistNames"], ["Alice", "Bob"])
        self.assertEqual(json.loads(first["releaseKey"]), ["shared", ""])
        for state in (self.call("init", {})["state"], self.call("status", {})):
            self.assertEqual(state["track"]["releaseKey"], first["releaseKey"])
            self.assertEqual(state["track"]["artistNames"], first["artistNames"])
        second = self.call("start", {"id": self.two})["track"]
        self.assertEqual(second["artistNames"], ["Carol"])
        self.assertNotEqual(second["albumKey"], first["albumKey"])
        self.assertEqual(second["releaseKey"], first["releaseKey"])
        self.call("edit", {"id": self.two, "fields": {"artist": "Dave / Eve", "album": "Solo"}})
        current = self.call("status", {})["track"]
        self.assertEqual(current["artistNames"], ["Dave", "Eve"])
        self.assertNotEqual(current["releaseKey"], first["releaseKey"])

    def test_ineligible_requests_never_start_analysis(self):
        with patch("resonance.pulse.analyze_pulse", side_effect=AssertionError) as analyze:
            self.call("config", {"labPulse": False, "labLiquid": True})
            self.assertEqual(self.call("pulse", self.request), {})
            self.api._development = True
            self.assertEqual(self.call("pulse", self.request), {})
            self.call("config", {"labPulse": True})
            self.call("control", {"action": "pause"})
            self.assertEqual(self.call("pulse", self.request), {})
            self.call("control", {"action": "play"})
            for key in (True, float(self.one), str(self.one), 0, -1):
                self.assertEqual(self.call("pulse", dict(self.request, id=key)), {})
            for token in (None, "", 3):
                self.assertEqual(self.call("pulse", dict(self.request, token=token)), {})
            self.call("config", {"pureListening": True})
            self.assertEqual(self.call("pulse", self.request), {})
            self.call("config", {"pureListening": False})
            self.call("start", {"id": self.two})
            self.assertEqual(self.call("pulse", self.request), {})
            preview = self.api._lib.register_preview(self.home / "buffer.part", title="Stream",
                                                     artist="Alice", duration=12)
            self.api._player.play_preview(preview)
            self.assertTrue(self.call("status", {})["track"]["online"])
            self.assertEqual(self.call("pulse", {"id": preview, "token": "online"}), {})
            analyze.assert_not_called()
        self.assertFalse((self.home / "pulse").exists())

    def test_in_flight_cancellation(self):
        entered, resume = Event(), Event()

        def decode(path, active):
            self.assertTrue(active())
            entered.set()
            self.assertTrue(resume.wait(5))
            self.assertFalse(active())

        for reason in ("cancel", "skip", "pause", "disabled", "pure"):
            entered.clear()
            resume.clear()
            with (
                self.subTest(reason=reason),
                patch("resonance.pulse._decode", side_effect=decode),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                self.call("start", {"id": self.one})
                job = pool.submit(self.call, "pulse", self.request)
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(self.call("status", {})["track"]["id"], self.one)
                    if reason == "cancel":
                        self.assertEqual(self.call("pulse", dict(self.request, cancel=True)), {})
                    elif reason == "pause":
                        self.call("control", {"action": "pause"})
                    elif reason == "disabled":
                        self.call("config", {"labPulse": False})
                        self.call("config", {"labPulse": True})
                    elif reason == "pure":
                        self.call("config", {"pureListening": True})
                    else:
                        self.call("start", {"id": self.two})
                finally:
                    resume.set()
                self.assertEqual(job.result(timeout=5), {})
        self.assertFalse((self.home / "pulse").exists())

    def test_late_cancel_cannot_stop_the_current_request(self):
        def analyze(path, cache_dir, *, active, defer):
            self.assertTrue(active())
            self.call("pulse", dict(self.request, token="older", cancel=True))
            self.assertTrue(active())
            return {"hits": []}

        with patch("resonance.pulse.analyze_pulse", side_effect=analyze):
            self.assertEqual(self.call("pulse", self.request), {"hits": []})

    def test_gpu_pressure_defers_new_analysis(self):
        with (
            patch.object(self.api, "_hold_analysis", return_value=True),
            patch("resonance.pulse.open_audio", side_effect=AssertionError),
        ):
            self.assertEqual(self.call("pulse", self.request), {})
        self.assertFalse((self.home / "pulse").exists())
