"""Deterministic graphics-load checks without starting a game or requiring a GPU."""

import os
import threading
import time
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

from resonance import windows_gpu as gpu
from resonance.api import DesktopAPI


def engine(pid, percent, *, card=1, phys=0, node=0, kind="3D"):
    return f"pid_{pid}_luid_0x00000000_0x{card:08X}_phys_{phys}_eng_{node}_engtype_{kind}", percent


class GpuTests(unittest.TestCase):
    def test_external_engine_load_excludes_player_and_webview(self):
        rows = [
            engine(1, 8), engine(2, 6), engine(3, 10),  # Player, browser and GPU process.
            engine(4, 65), engine(5, 7),
            engine(6, 68, card=2), engine(7, 45, phys=1), engine(8, 32, node=2),
            engine(9, 96, kind="VideoDecode", node=3), engine(10, 98, kind="Copy", node=4),
            ("malformed", 100), engine(4, float("nan")),
        ]
        with patch.object(gpu, "_player_processes", return_value={1, 2, 3}):
            self.assertEqual(gpu._external_load(rows), 72)
            self.assertEqual(gpu._external_load([engine(9, 94, kind="Compute_0")]), 94)
            self.assertEqual(gpu._external_load([engine(1, 98)]), 0)

    def test_light_or_unrelated_parallel_engines_skip_process_lookup(self):
        with patch.object(gpu, "_player_processes") as snapshot:
            rows = [engine(1, 40), engine(2, 44, card=2), engine(3, 38, node=2)]
            self.assertEqual(gpu._external_load(rows), 0)
            snapshot.assert_not_called()

    def test_busy_and_recovery_require_sustained_load(self):
        monitor = gpu.GpuMonitor(threading.Event())
        monitor._stop = stop = threading.Event()
        monitor._last_poll = time.monotonic()
        readings = iter([90, 40, 78, 73, 68, 38, 19, 56, 28, 47, 26, 8])
        states = []

        def sample():
            states.append(monitor._busy)
            value = next(readings, None)
            if value is None:
                stop.set()
                return 0
            return value

        with patch.object(gpu, "_INTERVAL", 0), patch.object(gpu, "_query", return_value=nullcontext(sample)):
            monitor._run(stop)
        self.assertEqual(states, [False] * 4 + [True] * 8 + [False])

    def test_sleeping_renderer_without_standby_poll_releases_query(self):
        monitor = gpu.GpuMonitor(threading.Event())
        monitor._stop = stop = threading.Event()
        monitor._busy = True
        monitor._last_poll = time.monotonic() - 10
        sample = Mock(side_effect=AssertionError("stale poll"))
        with patch.object(gpu, "_INTERVAL", 0), patch.object(gpu, "_query", return_value=nullcontext(sample)):
            monitor._run(stop)
        self.assertIsNone(monitor._stop)
        self.assertFalse(monitor._busy)

    def test_driver_failure_releases_mode_and_backs_off(self):
        monitor = gpu.GpuMonitor(threading.Event())
        monitor._stop = stop = threading.Event()
        monitor._busy = True
        with patch.object(gpu, "_query", side_effect=OSError("counter unsupported")) as query:
            monitor._run(stop)
            self.assertFalse(monitor._busy)
            self.assertIsNone(monitor._stop)
            self.assertFalse(monitor.status(True))
            query.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows worker")
    def test_visible_poll_and_opt_out_do_not_wait_for_driver(self):
        started, release, closed = (threading.Event() for _ in range(3))
        monitor = gpu.GpuMonitor(threading.Event())

        @contextmanager
        def slow_query():
            started.set()
            release.wait(3)
            try:
                yield lambda: 99
            finally:
                closed.set()

        with patch.object(gpu, "_query", slow_query):
            try:
                self.assertFalse(monitor.status(True))
                self.assertTrue(started.wait(2))
                self.assertFalse(monitor.status(True))
                self.assertFalse(monitor.status(False))
                self.assertFalse(closed.is_set())
            finally:
                release.set()
            self.assertTrue(closed.wait(2))
            self.assertFalse(monitor.status(False))

    def test_visible_window_checks_gpu_even_in_foreground_and_standby_stops_it(self):
        api = DesktopAPI.__new__(DesktopAPI)
        api._placement = Mock()
        api._gpu = Mock()
        api._gpu.status.side_effect = bool
        api._player = Mock(settings={})
        api._lib = api._mini = None
        for foreground in (False, True):
            api._placement.status.return_value = {"foreground": foreground}
            self.assertTrue(api._window_state()["gpuBusy"])
        api._player.settings["adaptiveGpu"] = False
        self.assertFalse(api._window_state()["gpuBusy"])
        api._player.settings["adaptiveGpu"] = True
        for key in ("minimized", "hidden"):
            api._placement.status.return_value = {key: True}
            self.assertEqual(api._call("status", {"standby": True}), {"standby": True})
            api._gpu.status.assert_called_with(False)
