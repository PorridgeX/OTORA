"""Pass local audio files from Explorer to the existing Windows player."""

import ctypes as c
import logging
import os
import re
import stat
import threading
import time
from ctypes.wintypes import DWORD, HANDLE, HWND, LPARAM, LPCWSTR, UINT, WPARAM
from pathlib import PureWindowsPath
from queue import Full, Queue

from . import APP_NAME
from .file_associations import AUDIO_EXTENSIONS

WM_COPYDATA = 0x004A
WM_REVEAL_FILES = 0x8000 + 392
_TITLES = (APP_NAME, f"{APP_NAME} · 开发版")
_PROPERTY = "OTORA.Desktop.Player.OpenAudio.v1"
_MAGIC = 0x4F544F31  # OTO1
_MAX_BYTES = 64 * 1024
_MAX_FILES = 128
_MAX_PATH = 4096
_INVALID = re.compile(r'[\x00-\x1f:*?"<>|]')
_log = logging.getLogger(__name__)


class _CopyData(c.Structure):
    _fields_ = [("kind", c.c_size_t), ("size", DWORD), ("data", c.c_void_p)]


_user = c.WinDLL("user32", use_last_error=True)
_kernel = c.WinDLL("kernel32", use_last_error=True)
_kernel.GetDriveTypeW.argtypes = [LPCWSTR]
_user.FindWindowExW.argtypes = [HWND, HWND, LPCWSTR, LPCWSTR]
_user.FindWindowExW.restype = HWND
_user.SetPropW.argtypes = [HWND, LPCWSTR, HANDLE]
_user.GetPropW.argtypes = _user.RemovePropW.argtypes = [HWND, LPCWSTR]
_user.GetPropW.restype = _user.RemovePropW.restype = HANDLE
_user.GetWindowThreadProcessId.argtypes = [HWND, c.POINTER(DWORD)]
_user.AllowSetForegroundWindow.argtypes = [DWORD]
_user.SendMessageTimeoutW.argtypes = [HWND, UINT, WPARAM, LPARAM, UINT, UINT, c.POINTER(c.c_size_t)]
_user.SendMessageTimeoutW.restype = LPARAM
_user.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]


def _valid_name(path):
    if not 3 < len(path) <= _MAX_PATH or not re.match(r"^[a-zA-Z]:\\", path):
        return False
    # No UNC / device namespace, alternate streams, traversal or DOS aliases.
    if _INVALID.search(path[3:]) or PureWindowsPath(path).suffix.lower() not in AUDIO_EXTENSIONS:
        return False
    return all(part and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved()
               for part in path[3:].split("\\"))


def local_audio_paths(paths: list[str]) -> list[str]:
    """Validate the entire batch outside the UI thread, including mapped drives and links."""
    if not isinstance(paths, list) or not 0 < len(paths) <= _MAX_FILES:
        return []
    result = []
    try:
        for raw in paths:
            if not isinstance(raw, str):
                return []
            path = raw.replace("/", "\\")
            if not _valid_name(path) or _kernel.GetDriveTypeW(path[:3]) not in (2, 3, 5, 6):
                return []
            # Check each component without following a junction or symlink to a share.
            prefix = path[:2]
            for part in path[3:].split("\\"):
                prefix += "\\" + part
                info = os.lstat(prefix)
                if info.st_reparse_tag & 0x20000000:  # IO_REPARSE_TAG name surrogate
                    return []
            if not stat.S_ISREG(info.st_mode):
                return []
            result.append(path)
    except (OSError, ValueError):
        return []
    return result


def _find_receiver(title):
    # Development and installed builds share the same single-instance mutex.
    for name in sorted(_TITLES, key=lambda candidate: candidate != title):
        hwnd = None
        while hwnd := _user.FindWindowExW(None, hwnd, None, name):
            pid = DWORD()
            _user.GetWindowThreadProcessId(hwnd, c.byref(pid))
            if pid.value and _user.GetPropW(hwnd, _PROPERTY) == pid.value:
                return hwnd, pid.value
    return None


def send_files(paths: list[str], title: str) -> bool:
    """Wait briefly for a starting instance, then send exactly once with a bounded timeout."""
    paths = local_audio_paths(paths)
    if not paths:
        return False
    payload = "\n".join(paths).encode("utf-8")
    if len(payload) > _MAX_BYTES:
        return False
    buffer = c.create_string_buffer(payload)
    packet = _CopyData(_MAGIC, len(payload), c.addressof(buffer))
    deadline = time.monotonic() + 2.0
    while not (target := _find_receiver(title)):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    hwnd, pid = target
    _user.AllowSetForegroundWindow(pid)
    result = c.c_size_t()
    # SMTO_BLOCK | SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT
    sent = _user.SendMessageTimeoutW(hwnd, WM_COPYDATA, 0, c.addressof(packet), 0x23, 1500, c.byref(result))
    return bool(sent and result.value == 1)


class FileHandoff:
    """Copy WM_COPYDATA while valid. One bounded FIFO does disk I/O and playback off the STA."""

    def __init__(self, hwnd, callback):
        self._hwnd = hwnd
        self._callback = callback
        self._pending = Queue(maxsize=16)
        self._worker = None
        if not _user.SetPropW(hwnd, _PROPERTY, os.getpid()):
            raise c.WinError(c.get_last_error())

    def receive(self, address):
        if not address or not self._callback:
            return False
        packet = _CopyData.from_address(address)
        if packet.kind != _MAGIC or not packet.data or not 0 < packet.size <= _MAX_BYTES:
            return False
        try:
            paths = c.string_at(packet.data, packet.size).decode("utf-8").split("\n")
            if len(paths) > _MAX_FILES or not all(_valid_name(p) for p in paths):
                return False
            self._pending.put_nowait(paths)
        except (UnicodeError, Full):
            return False
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, daemon=True, name="Open audio files")
            self._worker.start()
        return True

    def _run(self):
        while self._callback:
            paths = self._pending.get()
            if paths is None:
                return
            try:
                verified = local_audio_paths(paths)
                callback = self._callback
                if verified and callback:
                    _user.PostMessageW(self._hwnd, WM_REVEAL_FILES, 0, 0)
                    callback(verified)
            except Exception:  # noqa: BLE001 - keep processing subsequent opens if a callback fails.
                _log.exception("Opening audio from Explorer")

    def close(self):
        _user.RemovePropW(self._hwnd, _PROPERTY)
        self._callback = None
        try:
            self._pending.put_nowait(None)
        except Full:
            pass  # The worker will already wake up and see the closed receiver.
