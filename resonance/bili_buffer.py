"""Expose flushed bytes of an in-progress local download to PyAV."""

import os
import threading
import time
from pathlib import Path

_registry = {}
_lock = threading.Lock()
_READ_TIMEOUT = 15.0


def buffer_for(path: Path):
    with _lock:
        # The common local playback/analysis path has no downloads at all.
        return _registry.get(Path(path).absolute()) if _registry else None


def is_buffering(path: Path) -> bool:
    return buffer_for(path) is not None


class GrowingFile:
    """One writer publishes a contiguous prefix to independent readers."""

    def __init__(self, path: Path, duration=0.0):
        self.path = Path(path).absolute()
        self.duration = duration
        self._changed = threading.Condition()
        self.done = self.total = 0
        self.finished = self.failed = False
        with _lock:
            if self.path in _registry:
                raise ValueError("该文件已在缓冲")
            _registry[self.path] = self

    def advance(self, done: int, total: int):
        with self._changed:
            if self.finished:
                return
            if done < self.done or (total and done > total) or (self.total and total != self.total):
                raise ValueError("缓冲文件长度不一致")
            self.done, self.total = done, total
            self._changed.notify_all()

    def finish(self, failed=False):
        with self._changed:
            if self.finished:
                return
            self.failed = failed or (self.total > self.done)
            self.total = self.done
            self.finished = True
            self._changed.notify_all()
        with _lock:
            del _registry[self.path]

    def _available(self, position, cancelled):
        # A distant seek may take longer than the stall timeout. Count idle
        # time only, and never reset the deadline for a spurious notification.
        observed = -1
        with self._changed:
            while True:
                if self.failed or (cancelled and cancelled()):
                    raise OSError("在线音频缓冲已中止")
                if position < self.done:
                    return self.done - position
                if self.finished or (self.total and position >= self.total):
                    return 0
                now = time.monotonic()
                if self.done != observed:
                    observed = self.done
                    deadline = now + _READ_TIMEOUT
                remaining = deadline - now
                if remaining <= 0:
                    raise TimeoutError("等待在线音频缓冲超时")
                self._changed.wait(min(remaining, 0.01) if cancelled else remaining)

    def reader(self, cancelled=None):
        # Registration may precede creation of the destination file.
        self._available(0, cancelled)
        return _Reader(self, cancelled)


class _Reader:
    progressive = True

    def __init__(self, buffer, cancelled):
        self._buffer = buffer
        self._cancelled = cancelled
        self.duration = buffer.duration
        self._file = buffer.path.open("rb")
        self.name = self._file.name
        self.tell = self._file.tell
        self.close = self._file.close

    def seekable(self):
        # Even with Content-Length, a seekable DASH stream makes FFmpeg
        # probe the final fragment index before decoding its first frame.
        return self._buffer.finished

    def seek(self, offset, whence=os.SEEK_SET):
        if whence == os.SEEK_END:
            total = self._buffer.total
            if not total:
                raise OSError("缓冲文件总长度未知")
            return self._file.seek(total + offset)
        return self._file.seek(offset, whence)

    def read(self, size=-1):
        if size == 0:
            return b""
        available = self._buffer._available(self.tell(), self._cancelled)
        if not available:
            return b""
        requested = available if size < 0 else min(size, available)
        data = self._file.read(requested)
        if len(data) != requested:
            raise OSError("在线音频缓冲文件不完整")
        return data
