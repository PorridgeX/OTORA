# -*- mode: python ; coding: utf-8 -*-
"""Build with tools/build.ps1 from a prepared 64-bit Windows virtualenv."""
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
if sys.platform != "win32" or sys.maxsize <= 2**32:
    raise RuntimeError("This spec targets 64-bit Windows.")

# The av, numpy, sounddevice, clr, webview and winrt hooks collect their own
# native libraries, data tables and dynamic imports. Keep the original layout.
hidden = [
    "webview.platforms.winforms", "webview.platforms.edgechromium", "webview.platforms.win32",
    "pystray._win32", "clr", "clr_loader.netfx", "pythonnet", "bottle", "proxy_tools",
    "av", "numpy", "sounddevice", "_sounddevice", "_sounddevice_data", "_cffi_backend",
    "winrt.runtime", "winrt.windows.foundation", "winrt.windows.foundation.collections",
    "winrt.windows.media", "winrt.windows.media.playback", "winrt.windows.storage.streams",
]
hidden += collect_submodules("mutagen", filter=lambda name: not name.startswith("mutagen._tools"))
analysis = Analysis(
    [str(root / "otoraw.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[(str(root / folder), folder) for folder in ("ui", "assets", "licenses")],
    hiddenimports=hidden,
    excludes=[
        "scipy", "matplotlib", "pandas", "pytest", "IPython", "tkinter", "_tkinter", "PIL.ImageTk",
        "PySide6", "PySide2", "PyQt6", "PyQt5", "qtpy", "cefpython3", "gi", "objc", "AppKit",
        "webview.platforms.android", "webview.platforms.cocoa", "webview.platforms.gtk",
        "webview.platforms.cef", "webview.platforms.qt", "pystray._darwin", "pystray._gtk",
        "pystray._appindicator", "pystray._xorg",
    ],
    noarchive=False,
)


def include_file(entry):
    name = entry[0].replace("\\", "/").lower()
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
