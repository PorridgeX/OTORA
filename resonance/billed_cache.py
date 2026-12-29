"""Protect paid responses across SQLite lock conflicts without retrying the API."""

from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from .lyric_translation import CacheUnavailable, _load, _store


class BilledCache:
    def __init__(self, path):
        self.path = path
        self._lock = Lock()
        self._last = None
        self._unsaved = None

    def _pending(self, key):
        # Only the response goes here, never credentials, feedback or source text.
        return self.path.with_suffix(".pending") / (key.hex() + ".json")

    def read(self, key):
        """Return the latest response and any persistence warning."""
        with self._lock:
            # When even the fallback directory is unwritable, keep one response
            # in memory and do not risk another bill until it can be saved.
            if self._unsaved:
                previous, value = self._unsaved
                warning = self._save(previous, value)
                if previous == key:
                    return value, warning
                if self._unsaved:
                    raise CacheUnavailable
            if self._last and self._last[0] == key:
                return self._last[1], ""
            path = self._pending(key)
            try:
                value = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                value = _load(self.path, [key], strict=True).get(key)
                if value is not None:
                    self._last = key, value
                return value, ""
            except (OSError, UnicodeError):
                raise CacheUnavailable from None
            # A previous process may have exited while the database was locked.
            return value, self._save(key, value, staged=True)

    def save(self, key, value):
        with self._lock:
            return self._save(key, value)

    def _save(self, key, value, *, staged=False):
        path = self._pending(key)
        self._last = self._unsaved = None
        if _store(self.path, {key: value}):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # A stale pending file must not shadow this revision on restart.
                pass
            else:
                self._last = key, value
                return ""
        if not staged:
            temp = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=path.parent, delete=False) as file:
                    temp = Path(file.name)
                    file.write(value.encode("utf-8"))
                temp.replace(path)
            except OSError:
                if temp:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass
                self._unsaved = key, value
                return "译文仅保存在本次会话中，请检查磁盘空间或目录权限。"
        return "译文已暂存在本机，下次读取时将重试写入缓存。"
