"""Offer OTORA as a per-user audio player. Windows owns the default choice."""

import ctypes
import os
import sys
from pathlib import Path

from . import APP_NAME
from .library import EXTENSIONS

AUDIO_EXTENSIONS = EXTENSIONS - {".mp4", ".webm"}
_ROOT = Path(__file__).resolve().parents[1]
_PROG_ID = f"{APP_NAME}.Audio"
_CAPABILITIES = rf"Software\{APP_NAME}\Capabilities"
_DEFAULT_APPS = "ms-settings:defaultapps"


def _launch_info():
    # A one-file build extracts its assets to a transient directory. The
    # original executable remains valid and already embeds the application icon.
    executable = Path(sys.executable).absolute()
    if getattr(sys, "frozen", False):
        return f'"{executable}" --open "%1"', f'"{executable}",0'

    # Keep the active venv (including a symlinked interpreter) and never claim
    # Applications\pythonw.exe, which may be shared with other Python programs.
    pythonw = executable.with_name("pythonw.exe")
    script = _ROOT / "otoraw.py"
    if not pythonw.is_file() or not script.is_file():
        raise FileNotFoundError("找不到开发版启动程序，请先检查 OTORA 安装目录。")
    return f'"{pythonw}" "{script}" --open "%1"', f'"{_ROOT / "ui" / "app.ico"}",0'


def configure_default_player() -> None:
    """Called only from the explicit default-player action in preferences."""
    if sys.platform != "win32":
        raise OSError("仅支持在 Windows 上设置默认播放器。")
    import winreg

    command, icon = _launch_info()

    def write(path, values, kind=winreg.REG_SZ):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            for name, value in values.items():
                winreg.SetValueEx(key, name, 0, kind, value)

    prog = rf"Software\Classes\{_PROG_ID}"
    application = {"ApplicationName": APP_NAME, "ApplicationIcon": icon}
    write(prog, {"": f"{APP_NAME} 音频文件"})
    write(prog + r"\DefaultIcon", {"": icon})
    write(prog + r"\shell\open\command", {"": command})
    write(prog + r"\Application", application)
    write(_CAPABILITIES, {**application, "ApplicationDescription": "使用 OTORA 播放本地音乐。"})
    extensions = sorted(AUDIO_EXTENSIONS)
    write(_CAPABILITIES + r"\FileAssociations", dict.fromkeys(extensions, _PROG_ID))
    # Add a candidate only. Never set an extension's default or edit UserChoice.
    for ext in extensions:
        write(rf"Software\Classes\{ext}\OpenWithProgids", {_PROG_ID: b""}, winreg.REG_NONE)
    write(r"Software\RegisteredApplications", {APP_NAME: _CAPABILITIES})
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED

    if sys.getwindowsversion().build >= 22000:
        try:
            os.startfile(f"{_DEFAULT_APPS}?registeredAppUser={APP_NAME}")
            return
        except OSError:
            pass  # Older Windows 11 builds may only accept the general page.
    os.startfile(_DEFAULT_APPS)
