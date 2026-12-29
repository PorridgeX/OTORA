"""Sample external graphics load without blocking playback or WebView status polls."""

import ctypes as c
import os
import re
import threading
import time
from contextlib import contextmanager

_INTERVAL = 1.0
_HIGH, _LOW = 70, 50
_ENGINE = re.compile(r"pid_(\d+)_(luid_.+?_phys_\d+_eng_\d+)_engtype_(?:3D|Graphics|Compute|VR)", re.IGNORECASE)
_DWORD, _HANDLE = c.c_uint32, c.c_void_p


class _Process(c.Structure):
    # PROCESSENTRY32W. Only parent and child IDs are read.
    _fields_ = [
        ("size", _DWORD), ("usage", _DWORD), ("pid", _DWORD), ("heap", c.c_size_t),
        ("module", _DWORD), ("threads", _DWORD), ("parent", _DWORD), ("priority", c.c_int32),
        ("flags", _DWORD), ("exe", c.c_wchar * 260),
    ]


def _player_processes():
    # The browser, renderer and GPU service may be grandchildren of the host.
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [_DWORD, _DWORD]
    kernel.CreateToolhelp32Snapshot.restype = _HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [_HANDLE, c.POINTER(_Process)]
    kernel.CloseHandle.argtypes = [_HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == _HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    children = {}
    try:
        item = _Process(size=c.sizeof(_Process))
        found = kernel.Process32FirstW(snapshot, c.byref(item))
        while found:
            children.setdefault(item.parent, []).append(item.pid)
            found = kernel.Process32NextW(snapshot, c.byref(item))
        if c.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise c.WinError(c.get_last_error())
    finally:
        kernel.CloseHandle(snapshot)
    pending = [os.getpid()]
    ids = set()
    while pending:
        pid = pending.pop()
        if pid not in ids:
            ids.add(pid)
            pending.extend(children.get(pid, ()))
    return ids


def _external_load(rows):
    # Engine time is shared by processes, but engines and adapters run in
    # parallel. A dedicated video decoder also needn't starve our rendering.
    engines = {}
    for name, usage in rows:
        if 0 < usage <= 100 and (match := _ENGINE.match(name)):
            pid, engine = match.groups()
            engines.setdefault(engine, []).append((int(pid), usage))
    # Don't enumerate processes at all unless the machine might be under load.
    candidates = [users for users in engines.values() if sum(v for _, v in users) >= _LOW]
    if not candidates:
        return 0
    own = _player_processes()
    return max(sum(v for pid, v in users if pid not in own) for users in candidates)


class _CounterItem(c.Structure):
    # PDH_FMT_COUNTERVALUE_ITEM_W with the 8-byte aligned double union.
    _fields_ = [("name", c.c_wchar_p), ("status", _DWORD), ("percent", c.c_double)]


def _check(code):
    if code:
        raise OSError(code, "GPU counters unavailable")


@contextmanager
def _query():
    pdh = c.WinDLL("pdh")
    pdh.PdhOpenQueryW.argtypes = [c.c_wchar_p, c.c_size_t, c.POINTER(_HANDLE)]
    pdh.PdhAddEnglishCounterW.argtypes = [_HANDLE, c.c_wchar_p, c.c_size_t, c.POINTER(_HANDLE)]
    pdh.PdhCollectQueryData.argtypes = pdh.PdhCloseQuery.argtypes = [_HANDLE]
    array = pdh.PdhGetFormattedCounterArrayW
    array.argtypes = [_HANDLE, _DWORD, c.POINTER(_DWORD), c.POINTER(_DWORD), c.c_void_p]
    query, counter = _HANDLE(), _HANDLE()
    _check(pdh.PdhOpenQueryW(None, 0, c.byref(query)))
    try:
        path = r"\GPU Engine(*)\Utilization Percentage"
        _check(pdh.PdhAddEnglishCounterW(query, path, 0, c.byref(counter)))
        _check(pdh.PdhCollectQueryData(query))  # A utilization rate needs two readings.

        def sample():
            _check(pdh.PdhCollectQueryData(query))
            size, count = _DWORD(), _DWORD()
            fmt = 0x200  # PDH_FMT_DOUBLE
            code = array(counter, fmt, c.byref(size), c.byref(count), None)
            if code & 0xffffffff != 0x800007D2:  # PDH_MORE_DATA
                _check(code)
                return 0
            data = c.create_string_buffer(size.value)
            _check(array(counter, fmt, c.byref(size), c.byref(count), data))
            rows = (_CounterItem * count.value).from_buffer(data)
            return _external_load((r.name, r.percent) for r in rows if r.status in (0, 1) and r.percent > 0)

        yield sample
    finally:
        pdh.PdhCloseQuery(query)


class GpuMonitor:
    """One query while visible, with hysteresis and a cooldown on unsupported drivers."""

    def __init__(self, shutdown):
        self._shutdown = shutdown
        self._lock = threading.Lock()
        self._stop = None
        self._busy = False
        self._retry = 0
        self._last_poll = 0

    def status(self, enabled):
        with self._lock:
            self._last_poll = time.monotonic()
            if not enabled or self._shutdown.is_set() or os.name != "nt":
                if self._stop:
                    self._stop.set()
                    self._stop = None
                self._busy = False
            elif self._stop is None and self._last_poll >= self._retry:
                self._stop = threading.Event()
                threading.Thread(target=self._run, args=(self._stop,), name="GPU load", daemon=True).start()
            return self._busy

    def _run(self, stop):
        try:
            with _query() as sample:
                busy, streak = False, 0
                while not stop.wait(_INTERVAL) and not self._shutdown.is_set():
                    # A suspended WebView may stop polling before its first
                    # standby request. Let the next visible poll reopen PDH.
                    if time.monotonic() - self._last_poll > 4:
                        break
                    load = sample()
                    crossed = load < _LOW if busy else load >= _HIGH
                    streak = streak + 1 if crossed else 0
                    if streak >= (4 if busy else 2):
                        busy, streak = not busy, 0
                        with self._lock:
                            if self._stop is stop:
                                self._busy = busy
        except (OSError, AttributeError, ValueError):
            # Windows can lack the GPU Engine counters. Preserve normal rendering.
            with self._lock:
                if self._stop is stop:
                    self._retry = time.monotonic() + 60
        finally:
            with self._lock:
                if self._stop is stop:
                    self._busy, self._stop = False, None
