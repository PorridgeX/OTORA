"""Optional local alignment on a shared DirectML runtime."""

import logging
import shutil
import sys
import threading
import time
from contextlib import ExitStack
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, build_opener
from zipfile import BadZipFile, ZipFile

from . import profile_home
from .mandarin_pack import _copy_verified, _ModelPack, _Redirect, _stamp, _verify, _write_verified

log = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[1]
_GRAPH = _ROOT / "assets" / "gpu"
_RUNTIME = (
    ("DirectML.dll", 18_527_776, "c07cb8c2f870f0152bfb690f64c4b048e78bbc219efad420a9758fc896cbecb0"),
    ("onnxruntime.dll", 21_111_880, "0a49bb13573807ad309aa9967a46471c07d6495bab5b279d1fad474aefd8ef4b"),
)
_WHEEL = (
    ("https://files.pythonhosted.org/packages/be/90/99566dc6398028e7691a5b12720fd85f757a0901818b84599d28abb3f085/"
     "onnxruntime_directml-1.24.4-cp311-cp311-win_amd64.whl"),
    ("runtime.whl", 25_106_000, "96642a787e5a6f33bf043521c0f06eb1eb663f6b830e5862a2026d03f9c90543"),
)
_PACKS = {
    "ja": (
        "prj-beatrice/japanese-hubert-base-phoneme-ctc/resolve/1ec4eb3c45b2a1cafb7c477d447df34ca03070f2",
        ("ja.safetensors", 377_656_852, "f958c23c16a54d9cca9fcc6e453e4f9054b47bcfe3c1d9313cbeb17975483caf"),
        ("ja.onnx", 58_087, "e805780839b12b62c0670e846543bcfcd381b8cfae6f91ea89534d2e0a55ab64"),
    ),
    "en": (
        "facebook/wav2vec2-base-960h/resolve/22aad52d435eb6dbaf354bdad9b0da84ce7d6156",
        ("en.safetensors", 377_607_901, "8aa76ab2243c81747a1f832954586bc566090c83a0ac167df6f31f0fa917d74a"),
        ("en.onnx", 58_836, "cb9c09376aeac4e84820f91c5b414c77473d96c903baa2c72a257021f9252269"),
    ),
}


def _dev_source(pack, home):
    if not getattr(sys, "frozen", False) and Path(home).absolute() == profile_home().absolute():
        pack._sources.append(_ROOT / "build" / "gpu-dev" / pack._folder.name)


class DirectMLPack(_ModelPack):
    _title = "DirectML 运行库"
    _corrupt = "GPU 运行库校验失败，请重新下载。"

    def __init__(self, home):
        super().__init__(home, "directml-v1.24.4", _RUNTIME, [_WHEEL])
        self._install_lock = threading.Lock()
        _dev_source(self, home)

    def _install(self):
        # The standalone runtime button and both language installers share it.
        with self._install_lock:
            if not self.files():
                with self._lock:
                    self._busy = True
                super()._install()

    def ensure(self):
        self._install()
        return self.files() is not None

    def _download(self, stage):
        # Never install a second Python package into the player's environment.
        # Check the entire wheel and the two exact native libraries independently.
        if not super()._download(stage):
            return False
        wheel = stage / _WHEEL[1][0]
        try:
            with ZipFile(wheel) as bundle:
                for spec in self._files:
                    with bundle.open("onnxruntime/capi/" + spec[0]) as source:
                        if not _copy_verified(source, stage, spec):
                            return False
                for name in ("LICENSE", "ThirdPartyNotices.txt"):
                    with bundle.open("onnxruntime/" + name) as src, (stage / name).open("xb") as dest:
                        shutil.copyfileobj(src, dest)
        except (BadZipFile, KeyError):
            return False
        wheel.unlink()
        return True


def _checkpoint_chunks(url, size):
    """Retry short transfers at a verified boundary, without buffering a whole model."""
    opener = build_opener(_Redirect())
    step = 8 * 1024 * 1024
    for start in range(0, size, step):
        end = min(start + step, size) - 1
        request = Request(url, headers={"Range": f"bytes={start}-{end}"})
        for attempt in range(3):
            streaming = False
            try:
                with opener.open(request, timeout=45) as source:
                    if source.status == 200 and not start:
                        # A proxy may remove Range. Stream the one full response
                        # and never append its beginning again after an error.
                        streaming = True
                        yield from iter(lambda: source.read(256 * 1024), b"")
                        return
                    expected = f"bytes {start}-{end}/{size}"
                    if source.status != 206 or source.headers.get("Content-Range") != expected:
                        raise ValueError("Unexpected model range")
                    data = source.read(end - start + 2)
                    if len(data) != end - start + 1:
                        raise OSError("Short model transfer")
                yield data
                break
            except (OSError, HTTPException):
                if streaming or attempt == 2:
                    raise
                time.sleep(1 + attempt)


_ZH_GRAPH = ("zh.onnx", 472_553, "34ca3eeae1769f49e0f7dc72e875ab52ffd45158b4e3a408789e782c22790b47")


class MandarinGpuPack:
    """Use the verified Mandarin weights in place. Only DirectML needs installing."""

    def __init__(self, speech, runtime, sessions):
        self.speech = speech
        self.runtime = runtime
        self.sessions = sessions
        self._failed = False

    @property
    def revision(self):
        return self.runtime.revision

    def status(self):
        state = self.runtime.status()
        if self._failed:
            state["fallback"] = True
        return state

    def install(self):
        return self.runtime.install()

    def _graph(self, folder):
        # External data is relative to the graph. Never move or rewrite the
        # user's CPU model, including when upgrading a previous graph.
        target = folder / _ZH_GRAPH[0]
        specs = (_ZH_GRAPH,)
        if not _stamp(folder, specs) or not _verify(folder, specs):
            with TemporaryDirectory(dir=folder, prefix=".graph-") as tmp:
                with (_GRAPH / target.name).open("rb") as src:
                    if not _copy_verified(src, Path(tmp), _ZH_GRAPH):
                        raise ValueError("Invalid Mandarin GPU graph")
                (Path(tmp) / target.name).replace(target)
        return target

    def try_infer(self, run, active, *, optional=False):
        if self._failed or not active():
            return None
        try:
            from .directml import inference

            libs, files = self.runtime.files(), self.speech.files()
            if not libs or not files or not active():
                return None
            weights = files[0]
            graph = self._graph(weights.parent)
            with self.sessions.acquire_context((weights, graph, *libs),
                                               lambda: inference(libs, graph, "zh"), active) as predict:
                return run(predict) if active() else None
        except (OSError, RuntimeError, ValueError, AttributeError, ImportError, MemoryError):
            if optional:
                # The full GPU pass succeeded. Keep its provider and cache key
                # even if a second read of an uncertain phrase fails.
                log.warning("Skipping optional Mandarin recheck", exc_info=True)
                return None
            self._failed = True
            log.warning("DirectML zh unavailable, using CPU for this session", exc_info=True)
            return None


class GpuPack(_ModelPack):
    _corrupt = "GPU 模型或运行库校验失败，请检查网络和磁盘空间后重试。"

    def __init__(self, home, language, runtime):
        repo, weights, graph = _PACKS[language]
        self.language = language
        self.runtime = runtime
        self._title = ("日语" if language == "ja" else "英语") + " GPU 加速包"
        url = f"https://huggingface.co/{repo}/model.safetensors?download=true"
        super().__init__(home, f"gpu-{language}-fp32-v1", (weights, graph), [(url, weights)])
        _dev_source(self, home)
        self._failed = False

    def _status(self):
        state = super()._status()
        state["installed"] = state["installed"] and self.runtime.status()["installed"]
        if self._failed:
            state["fallback"] = True
        return state

    def _download(self, stage):
        if not self.runtime.ensure():
            return False
        graph = self._files[1]
        with (_GRAPH / graph[0]).open("rb") as source:
            if not _copy_verified(source, stage, graph):
                return False
        url, weights = self._downloads[0]

        def progress(count):
            with self._lock:
                self._progress = min(.99, count / weights[1])

        return _write_verified(_checkpoint_chunks(url, weights[1]), stage, weights, progress)

    def try_infer(self, run, active, separator=None):
        """Any failure discards the entire GPU pass. The caller retries on CPU."""
        if self._failed or not active():
            return None
        try:
            from .directml import inference

            libs = self.runtime.files()
            files = self.files()
            if not libs or not files or not active():
                return None
            with ExitStack() as stack:
                predict = stack.enter_context(inference(libs, files[1], self.language))
                if not active():
                    return None
                isolate = stack.enter_context(inference(libs, separator, "vocals")) if separator else None
                return run(predict, isolate) if active() else None
        except (OSError, RuntimeError, ValueError, AttributeError, ImportError, MemoryError):
            self._failed = True
            log.warning("DirectML %s unavailable, using CPU for this session", self.language, exc_info=True)
            return None
