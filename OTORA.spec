# -*- mode: python ; coding: utf-8 -*-
"""Build with tools/build.ps1 from a prepared 64-bit Windows virtualenv."""
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_delvewheel_libs_directory, collect_dynamic_libs, collect_submodules

root = Path(SPECPATH)
if sys.platform != "win32" or sys.maxsize <= 2**32:
    raise RuntimeError("This spec targets 64-bit Windows.")

# The av, numpy, sounddevice, clr, webview and winrt hooks collect their own
# native libraries, data tables and dynamic imports. Keep the original layout.
hidden = [
    "webview.platforms.winforms", "webview.platforms.edgechromium", "webview.platforms.win32",
    "pystray._win32", "clr", "clr_loader.netfx", "pythonnet", "bottle", "proxy_tools",
    "av", "numpy", "sounddevice", "_sounddevice", "_sounddevice_data", "_cffi_backend",
    "onnxruntime", "onnxruntime.capi.onnxruntime_pybind11_state",
    "winrt.runtime", "winrt.windows.foundation", "winrt.windows.foundation.collections",
    "winrt.windows.media", "winrt.windows.media.playback", "winrt.windows.storage.streams",
]
hidden += collect_submodules("mutagen", filter=lambda name: not name.startswith("mutagen._tools"))
# These native modules are imported only on an offline translation cache miss.
# Keep SentencePiece's hashed MSVC libraries beside its package and collect
# only CTranslate2's CPU runtime. Translation models live in the user profile.
sp_data, sp_libs = collect_delvewheel_libs_directory("sentencepiece")
ct_libs = collect_dynamic_libs("ctranslate2", search_patterns=["ctranslate2.dll", "libiomp5md.dll"])
analysis = Analysis(
    [str(root / "otoraw.py")],
    pathex=[str(root)],
    binaries=ct_libs + sp_libs,
    datas=sp_data + [(str(root / folder), folder) for folder in ("ui", "assets", "licenses")],
    hiddenimports=hidden,
    excludes=[
        "scipy", "matplotlib", "pandas", "pytest", "IPython", "tkinter", "_tkinter", "PIL.ImageTk",
        # We run a pre-trained model. Skip exporters, training, quantization
        # and their conversion-only dependencies in the pinned CPU wheel.
        "onnxruntime.tools", "onnxruntime.datasets", "onnxruntime.training", "onnxruntime.transformers",
        "onnxruntime.quantization", "onnxruntime.backend", "onnx", "torch", "sympy", "ml_dtypes",
        "flatbuffers", "google.protobuf", "ctranslate2.converters", "ctranslate2.specs",
        "PySide6", "PySide2", "PyQt6", "PyQt5", "qtpy", "cefpython3", "gi", "objc", "AppKit",
        "webview.platforms.android", "webview.platforms.cocoa", "webview.platforms.gtk",
        "webview.platforms.cef", "webview.platforms.qt", "pystray._darwin", "pystray._gtk",
        "pystray._appindicator", "pystray._xorg",
    ],
    noarchive=False,
)


def include_file(entry):
    name = entry[0].replace("\\", "/").lower()
    # The 1.32.0 Windows CPU .pyd already contains the inference engine.
    # Keep its providers_shared.dll but skip the duplicate standalone C API.
    if name in ("onnxruntime/capi/onnxruntime.dll", "onnxruntime.dll"):
        return False
    if name.startswith("_sounddevice_data/portaudio-binaries/libportaudio"):
        return name.endswith("/libportaudio64bit.dll")
    # EdgeChromium explicitly probes all three win-* native loader directories.
    return not name.endswith(("pywebview-android.jar", "webbrowserinterop.x86.dll"))


analysis.binaries = [entry for entry in analysis.binaries if include_file(entry)]
analysis.datas = [entry for entry in analysis.datas if include_file(entry)]
pyz = PYZ(analysis.pure)
single = "--onefile" in sys.argv
exe = EXE(
    pyz, analysis.scripts,
    *([analysis.binaries, analysis.datas] if single else []),
    [],
    exclude_binaries=not single,
    name="OTORA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(root / "ui" / "app.ico"),
    uac_admin=False,
)
if not single:
    bundle = COLLECT(
        exe, analysis.binaries, analysis.datas,
        strip=False, upx=False, name="OTORA",
    )
