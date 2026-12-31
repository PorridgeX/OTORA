"""Exercise native-session ownership without loading a model or using a GPU."""

import unittest
import weakref
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import Mock, patch

from resonance.mandarin_session import MandarinSessions


class MandarinSessionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.files = tuple(Path(folder.name, name) for name in ("weights", "graph", "library"))
        for file in self.files:
            file.write_bytes(b"model")
        self.pool = MandarinSessions()
        self.addCleanup(self.pool.clear, wait=True)
        self.closed = []

    @contextmanager
    def gpu(self):
        runner = object()
        try:
            yield runner
        finally:
            self.closed.append(runner)

    def test_cpu_reuse_and_automatic_expiry(self):
        expired = Event()
        pool = MandarinSessions(idle_seconds=.1)
        make = Mock(side_effect=lambda _: Event())
        with pool.acquire(self.files[0], make) as session:
            weakref.finalize(session, expired.set)
        with pool.acquire(self.files[0], make) as same:
            self.assertIs(same, session)
        make.assert_called_once_with(self.files[0])
        del session, same
        self.assertTrue(expired.wait(2))

    def test_cpu_and_gpu_share_only_one_idle_slot(self):
        with self.pool.acquire_context(self.files, self.gpu) as run:
            pass
        with self.pool.acquire_context(self.files, self.gpu) as again:
            self.assertIs(run, again)
        with self.pool.acquire(self.files[0], lambda _: object()) as cpu:
            self.assertEqual(self.closed, [run])
        with self.pool.acquire_context(self.files, self.gpu) as new:
            self.assertIsNot(new, run)
            self.assertIsNot(new, cpu)
        self.pool.clear(wait=True)
        self.pool.clear(wait=True)
        self.assertEqual(self.closed, [run, new])

    def test_replacement_of_any_dependency_invalidates_native_context(self):
        with self.pool.acquire_context(self.files, self.gpu) as previous:
            pass
        for path in self.files:
            path.write_bytes(b"new model")
            with self.pool.acquire_context(self.files, self.gpu) as new:
                self.assertIsNot(new, previous)
                self.assertIn(previous, self.closed)
                previous = new
        self.assertEqual(len(self.closed), 3)

    def test_failures_and_cancellation_never_return_a_session(self):
        with self.assertRaises(ValueError), self.pool.acquire_context(self.files, self.gpu) as failed:
            raise ValueError("bad output")
        with self.pool.acquire_context(self.files, self.gpu, active=lambda: False) as cancelled:
            self.assertIsNot(failed, cancelled)
        with self.pool.acquire_context(self.files, self.gpu) as replaced:
            self.files[-1].unlink()
        self.assertEqual(self.closed, [failed, cancelled, replaced])

    def test_clear_during_inference_invalidates_without_closing_in_use(self):
        with self.pool.acquire_context(self.files, self.gpu) as running:
            self.pool.clear()
            self.assertFalse(self.closed)
        self.assertEqual(self.closed, [running])
        with self.pool.acquire_context(self.files, self.gpu) as after:
            self.assertIsNot(after, running)

    def test_overlapping_requests_never_share_a_native_handle(self):
        with (
            self.pool.acquire_context(self.files, self.gpu) as earlier,
            self.pool.acquire_context(self.files, self.gpu) as latest,
        ):
            self.assertIsNot(earlier, latest)
        self.assertEqual(self.closed, [earlier])
        with self.pool.acquire_context(self.files, self.gpu) as current:
            self.assertIs(current, latest)

    def test_idle_cleanup_is_asynchronous_and_shutdown_can_join_it(self):
        started, release, done = Event(), Event(), Event()

        @contextmanager
        def blocking_close():
            yield object()
            started.set()
            release.wait(2)
            done.set()

        with self.pool.acquire_context(self.files, blocking_close):
            pass
        try:
            self.pool.clear()
            self.assertTrue(started.wait(1))
            self.assertFalse(done.is_set())
        finally:
            release.set()
        self.pool.clear(wait=True)
        self.assertTrue(done.is_set())

    def test_worker_unavailable_releases_native_context(self):
        with (
            patch("resonance.mandarin_session.Thread.start", side_effect=RuntimeError),
            self.pool.acquire_context(self.files, self.gpu) as run,
        ):
            pass
        self.assertEqual(self.closed, [run])

    def test_shutdown_waits_for_construction_without_forcing_native_exit(self):
        building, allow, closing, disposed = Event(), Event(), Event(), Event()

        @contextmanager
        def build():
            building.set()
            allow.wait(2)
            yield object()
            disposed.set()

        def borrow():
            with self.pool.acquire_context(self.files, build):
                pass

        def shutdown():
            closing.set()
            self.pool.clear(wait=True)

        worker, closer = Thread(target=borrow), Thread(target=shutdown)
        worker.start()
        self.assertTrue(building.wait(1))
        closer.start()
        try:
            self.assertTrue(closing.wait(1))
            closer.join(.05)
            self.assertTrue(closer.is_alive())
            self.assertFalse(disposed.is_set())
        finally:
            allow.set()
            worker.join(2)
            closer.join(2)
        self.assertFalse(closer.is_alive())
        self.assertTrue(disposed.is_set())
