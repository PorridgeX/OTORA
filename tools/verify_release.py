"""Check a local OTORA one-file build without launching it or unpacking it to disk."""

import argparse
import hashlib
import struct
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import pefile
from PyInstaller.archive.readers import (
    PKG_ITEM_PYSOURCE,
    PKG_ITEM_PYZ,
    ArchiveReadError,
    CArchiveReader,
)

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = (
    "python311.dll",
    "base_library.zip",
    "webview/lib/Microsoft.Web.WebView2.Core.dll",
    "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
    *(
        f"webview/lib/runtimes/win-{arch}/native/WebView2Loader.dll"
        for arch in ("x64", "x86", "arm64")
    ),
    "pythonnet/runtime/Python.Runtime.dll",
    "_sounddevice_data/portaudio-binaries/libportaudio64bit.dll",
    "winrt/_winrt*.pyd",
    *(
        f"winrt/windows/{ns}/_table.pywinrt"
        for ns in (
            "foundation",
            "foundation/collections",
            "media",
            "media/playback",
            "storage/streams",
        )
    ),
    "numpy/_core/_multiarray_umath*.pyd",
    "numpy.libs/libscipy_openblas*.dll",
    "onnxruntime/capi/onnxruntime_pybind11_state*.pyd",
    "onnxruntime/capi/onnxruntime_providers_shared.dll",
    "ctranslate2/_ext*.pyd",
    "ctranslate2/ctranslate2.dll",
    "ctranslate2/libiomp5md.dll",
    "sentencepiece/_sentencepiece*.pyd",
    "sentencepiece.libs/msvcp140-*.dll",
    "sentencepiece.libs/vcomp140-*.dll",
    "av/audio/resampler*.pyd",
    *(
        f"av.libs/{name}-*.dll"
        for name in ("avcodec", "avformat", "avutil", "swresample")
    ),
)


def verify(exe: Path):
    with pefile.PE(str(exe), fast_load=True) as pe:
        if (
            pe.FILE_HEADER.Machine != pefile.MACHINE_TYPE["IMAGE_FILE_MACHINE_AMD64"]
            or pe.PE_TYPE != pefile.OPTIONAL_HEADER_MAGIC_PE_PLUS
            or pe.OPTIONAL_HEADER.Subsystem
            != pefile.SUBSYSTEM_TYPE["IMAGE_SUBSYSTEM_WINDOWS_GUI"]
        ):
            raise ValueError("Expected a 64-bit Windows GUI executable")

    archive = CArchiveReader(str(exe))
    paths = {name.replace("\\", "/").casefold(): name for name in archive.toc}
    missing = [
        pat
        for pat in RUNTIME
        if not any(fnmatchcase(path, pat.casefold()) for path in paths)
    ]
    if missing:
        raise ValueError("Missing bundled runtime files: " + ", ".join(missing))
    forbidden = {"model.bin", "shared_vocabulary.json", "onnxruntime.dll", "directml.dll"}
    # The two small topology files have external, separately downloaded FP32
    # weights. Never allow arbitrary models or optional native libraries here.
    graphs = {"assets/gpu/ja.onnx", "assets/gpu/en.onnx"}
    for name in graphs:
        expected = (Path(__file__).resolve().parents[1] / name).read_bytes()
        if len(expected) > 65536 or name not in paths or archive.extract(paths[name]) != expected:
            raise ValueError("Missing or mismatched GPU graph: " + name)
    if any(path.endswith((".onnx", ".safetensors", ".spm")) or path.rsplit("/", 1)[-1] in forbidden
           for path in paths.keys() - graphs):
        raise ValueError("Unexpected model weights or duplicate ONNX Runtime engine")
    if "otoraw" not in archive.toc or archive.toc["otoraw"][-1] != PKG_ITEM_PYSOURCE:
        raise ValueError("Missing OTORA entry point")

    # PYZ filenames can vary between build configurations. Identify it by type.
    (pyz_name,) = [
        name for name, entry in archive.toc.items() if entry[-1] == PKG_ITEM_PYZ
    ]
    pyz = archive.open_embedded_archive(pyz_name)
    modules = {
        "resonance",
        "pystray._win32",
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
        "pythonnet",
        "winrt.runtime",
        "numpy",
        "onnxruntime",
        "onnxruntime.capi.onnxruntime_inference_collection",
        "ctranslate2",
        "sentencepiece",
        "sounddevice",
        "mutagen",
        "av",
        "PIL.Image",
    }
    modules.update(
        "resonance." + p.stem
        for p in (ROOT / "resonance").glob("*.py")
        if p.stem != "__init__"
    )
    missing = sorted(modules.difference(pyz.toc))
    if missing:
        raise ValueError("Missing Python modules: " + ", ".join(missing))
    for name in pyz.toc:
        if name.startswith(("onnxruntime.tools", "onnxruntime.training", "onnxruntime.transformers",
                            "onnxruntime.quantization", "onnxruntime.datasets")):
            raise ValueError(f"Unexpected ONNX model development module: {name}")
        pyz.extract(
            name, raw=True
        )  # Check compressed modules without loading their code.

    sources = {
        p.relative_to(ROOT).as_posix().casefold(): p
        for folder in ("ui", "assets", "licenses")
        for p in (ROOT / folder).rglob("*")
        if p.is_file()
    }
    missing = sorted(sources.keys() - paths.keys())
    if missing:
        raise ValueError("Missing release assets: " + ", ".join(missing))
    for path, name in paths.items():
        data = archive.extract(name)
        if len(data) != archive.toc[name][2]:
            raise ValueError(f"Truncated payload: {name}")
        if path in sources and data != sources[path].read_bytes():
            raise ValueError(f"Bundled file differs from current source: {name}")
        if path == "base_library.zip":
            with ZipFile(BytesIO(data)) as library:
                bad = library.testzip()
                if bad:
                    raise ValueError(f"Damaged base_library.zip entry: {bad}")

    with exe.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    print(
        f"Verified x64 GUI one-file build: {len(paths)} entries, {len(pyz.toc)} modules, {len(sources)} assets"
    )
    print(f"SHA256 {digest}  {exe.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path, help="Path to the locally built OTORA.exe")
    try:
        verify(parser.parse_args().exe)
    except (
        OSError,
        ValueError,
        EOFError,
        ArchiveReadError,
        BadZipFile,
        pefile.PEFormatError,
        struct.error,
        zlib.error,
    ) as exc:
        parser.exit(1, f"Release verification failed: {exc}\n")
