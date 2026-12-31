"""One short-lived CPU or DirectML session for consecutive Mandarin tracks."""

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, Thread, current_thread


def _identity(files):
    # The pack has already verified the file. Never cross a model replacement.
    signature = []
    try:
        for file in files:
            path = Path(file)
            info = path.stat()
            signature.append((path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    except OSError:
        return None
    return tuple(signature)


@dataclass
class _Idle:
    key: tuple
    session: object
    scope: ExitStack
    wake: Event = field(default_factory=Event)
    claimed: bool = False


class MandarinSessions:
    """Keep at most one idle session. Never close a session another thread is using."""

    def __init__(self, idle_seconds=4.0):
        self._idle_seconds = idle_seconds
        self._lock = Lock()
        self._generation = 0
        self._idle = None
        self._workers = set()
        self._borrowers = {}

    def _take_locked(self, *, claim):
        self._generation += 1
        idle, self._idle = self._idle, None
        if idle:
            idle.claimed = claim
            idle.wake.set()
        return self._generation, idle

    def clear(self, wait=False):
        """Invalidate even active loans. Only shutdown should wait for native cleanup."""
        with self._lock:
            self._take_locked(claim=False)
            if not wait:
                return
            workers = self._workers.copy()
            pending = [done for done, owner in self._borrowers.items() if owner is not current_thread()]
        for worker in workers:
            if worker is not current_thread():
                worker.join()
        for done in pending:
            done.wait()

    @contextmanager
    def _loan(self):
        # The user may close the player while a native graph is still compiling.
        done = Event()
        with self._lock:
            lease = self._take_locked(claim=True)
            self._borrowers[done] = current_thread()
        try:
            yield lease
        finally:
            with self._lock:
                del self._borrowers[done]
                done.set()

    def _expire(self, idle):
        try:
            idle.wake.wait(self._idle_seconds)
            with self._lock:
                if idle.claimed:
                    return
                if self._idle is idle:
                    self._idle = None
            idle.scope.close()
        finally:
            with self._lock:
                self._workers.discard(current_thread())

    def acquire(self, file, create, active=lambda: True):
        return self._borrow("cpu", (file,), lambda: nullcontext(create(file)), active)

    def acquire_context(self, files, create, active=lambda: True):
        """Keep the native handles alive only while the serial callable is owned."""
        return self._borrow("gpu", tuple(files), create, active)

    @contextmanager
    def _borrow(self, kind, files, create, active):
        """Borrow exclusively. A cancellation, failed run or model change evicts it."""
        # Never call native constructors, shutdown routines or player callbacks
        # under the pool lock. Transfer the cleanup stack only after success.
        with self._loan() as (generation, idle), (idle.scope if idle else ExitStack()) as scope:
            signature = _identity(files)
            key = kind, signature
            if idle and idle.key != key:
                scope.close()
                idle.session = None
                idle = None
            session = idle.session if idle else scope.enter_context(create())
            yield session
            if not signature or not active() or signature != _identity(files):
                return
            entry = _Idle(key, session, scope)
            worker = Thread(target=self._expire, args=(entry,), name="Mandarin session expiry", daemon=True)
            with self._lock:
                if self._generation != generation:
                    return
                try:
                    worker.start()
                except RuntimeError:
                    return  # Interpreter shutdown. Release in the calling thread.
                entry.scope = scope.pop_all()
                self._workers.add(worker)
                self._idle = entry
