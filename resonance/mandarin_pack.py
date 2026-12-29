"""Optional, version-pinned Mandarin singing model. Only install() goes online."""

from __future__ import annotations

import hashlib
import stat
import sys
import threading
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from . import profile_home

_BASE = "https://huggingface.co/urktv/urktv-align-cmn/resolve/ee05aaa53f0c1991adf97294d6ca0dd535539dd4/"
_FILES = (
    ("urktv-align-cmn-small-v2.site.int8.onnx", 62_667_212,
     "b436acb4bd4ace2f05c1332dbbaf894240b68c537a59f3d7a69760bcfb19f02a"),
    ("tokens.txt", 13_366, "6fed8c6c248516f38e7faa19404b57413e8ce259f1cbc1fa4aebc86eac32fdfd"),
)
_DEV = Path(__file__).resolve().parents[1] / "build" / "mandarin_eval"
_CORRUPT = "普通话模型校验失败，请重新下载。"


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        host = url.hostname or ""
        if (url.scheme != "https" or url.netloc.lower() not in (host, host + ":443")
                or not any(host == domain or host.endswith("." + domain) for domain in ("huggingface.co", "hf.co"))):
            raise ValueError("Unexpected model redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _stamp(folder: Path):
    try:
        result = []
        for name, size, _ in _FILES:
            info = (folder / name).stat()
            if info.st_size != size or not stat.S_ISREG(info.st_mode):
                return None
            result.append((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
        return tuple(result)
    except OSError:
        return None


def _verify(folder: Path) -> bool:
    try:
        for name, _, expected in _FILES:
            with (folder / name).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    return False
        return True
    except OSError:
        return False


class MandarinPack:
    def __init__(self, home):
        self._folder = Path(home) / "models" / "urktv-cmn-v2"
        self._sources = [self._folder]
        if not getattr(sys, "frozen", False) and Path(home).absolute() == profile_home().absolute():
            self._sources.append(_DEV)
        self._lock = threading.Lock()
        self._checking = threading.Lock()
        self._checks = {}
        self._busy = False
        self.revision = 0
        self._progress = 0.0
        self._error = ""

    def _status(self):
        # No hashing or network on the UI path. Reject known-bad copies until
        # a new file appears in their place.
        installed = not self._busy and any(
            (stamp := _stamp(folder)) and self._checks.get(folder) != (stamp, False)
            for folder in self._sources
        )
        return {
            "installed": installed, "busy": self._busy, "progress": 1.0 if installed else self._progress,
            "error": "" if installed else self._error,
        }

    def status(self):
        with self._lock:
            return self._status()

    def files(self) -> tuple[Path, Path] | None:
        # Serialize the first digest across analysis workers, never against
        # the renderer polling status. Cache both outcomes by file identity.
        with self._checking:
            for folder in self._sources:
                stamp = _stamp(folder)
                if not stamp:
                    continue
                with self._lock:
                    if self._busy:
                        return None
                    cached = self._checks.get(folder)
                if not cached or cached[0] != stamp:
                    valid = _verify(folder)
                    with self._lock:
                        if self._busy or stamp != _stamp(folder):
                            continue
                        cached = self._checks[folder] = (stamp, valid)
                        if not valid:
                            self._error = _CORRUPT
                if cached[1]:
                    return folder / _FILES[0][0], folder / _FILES[1][0]
        return None

    def install(self):
        with self._lock:
            state = self._status()
            if state["installed"] or self._busy:
                return state
            self._busy, self._progress, self._error = True, 0.0, ""
            threading.Thread(target=self._install, name="Mandarin model", daemon=True).start()
            return self._status()

    def _download(self, stage):
        opener = build_opener(_Redirect())
        total = sum(size for _, size, _ in _FILES)
        done = 0
        for name, size, expected in _FILES:
            count, digest = 0, hashlib.sha256()
            with opener.open(_BASE + name, timeout=25) as source, (stage / name).open("xb") as dest:
                while chunk := source.read(256 * 1024):
                    count += len(chunk)
                    if count > size:
                        return False
                    dest.write(chunk)
                    digest.update(chunk)
                    with self._lock:
                        self._progress = min(0.99, (done + count) / total)
            if count != size or digest.hexdigest() != expected:
                return False
            done += count
        return True

    def _install(self):
        error = ""
        try:
            folder = self._folder
            folder.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=folder.parent, prefix=".cmn-") as temp:
                stage = Path(temp)
                if not self._download(stage):
                    error = _CORRUPT
                elif not folder.exists():
                    stage.replace(folder)
                else:
                    # Repair only these two known files, after verifying both.
                    for name, _, _ in _FILES:
                        (stage / name).replace(folder / name)
        except (OSError, ValueError, HTTPException, RuntimeError):
            # Redirect URLs can contain temporary credentials. Keep them out of
            # renderer messages and logs, and allow an explicit retry.
            error = "普通话模型安装失败，请检查网络和磁盘空间后重试。"
        finally:
            with self._lock:
                self._error, self._busy, self._progress = error, False, 0.0
                if not error:
                    self.revision += 1
