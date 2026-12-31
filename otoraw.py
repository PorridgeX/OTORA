"""OTORA Windows entry point for the local UI and Explorer file opens."""

import ctypes
import logging
import os
import sys
from contextlib import ExitStack
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
import webview

from resonance import APP_NAME, LEGACY_NAME, profile_home
from resonance.api import ROOT, DesktopAPI
from resonance.mini import MiniPlayer

DEVELOPMENT = not getattr(sys, "frozen", False) and os.environ.get("OTORA_DEV") == "1"
TITLE = f"{APP_NAME} · 开发版" if DEVELOPMENT else APP_NAME


def tray_asset():
    """Use the taskbar's contrast, independent of the player's skin."""
    try:
        import winreg

        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            light, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
    except (ImportError, OSError):
        return ROOT / "ui" / "app.ico"
    return ROOT / "ui" / ("tray-light.png" if light else "tray-dark.png")


def reveal_window(hwnd):
    # SW_RESTORE also unmaximizes a visible window. Only use it for a
    # minimized instance; SW_SHOW preserves both expanded modes.
    user32 = ctypes.windll.user32
    handle = ctypes.c_void_p(hwnd)
    user32.ShowWindow(handle, 9 if user32.IsIconic(handle) else 5)
    user32.SetForegroundWindow(handle)


def launch(profile=None, paths=(), hook=None, *, render_cache=None, open_files=()):
    # Use each monitor's native work-area coordinates before creating any HWND.
    # Older Windows builds fall back to pywebview's process DPI setting.
    user32 = ctypes.windll.user32
    if hasattr(user32, "SetProcessDpiAwarenessContext"):
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    home = profile_home(profile)
    home.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(home / "otora.log"), level=logging.WARNING, encoding="utf-8")
    api = DesktopAPI(home, media=not hook)
    api._development = DEVELOPMENT
    if open_files:
        api._open_files(open_files)
    elif paths:
        api._scan(paths)
    webview.settings["SHOW_DEFAULT_MENUS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
    from ctypes.wintypes import RECT

    work = RECT()
    width, height = 1440, 880
    if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0):
        scale = ctypes.windll.user32.GetDpiForSystem() / 96
        width = max(940, min(width, int((work.right - work.left) / scale) - 40))
        height = max(620, min(height, int((work.bottom - work.top) / scale) - 28))
    win = webview.create_window(
        TITLE,
        (ROOT / "ui" / "index.html").as_uri(),
        js_api=api,
        width=width,
        height=height,
        # WinForms sizes the custom client area. WindowController supplies
        # the native resize and caption styles required by the desktop shell.
        min_size=(480, 420),
        frameless=True,
        easy_drag=False,
        background_color="#141617",
        shadow=True,
        resizable=True,
        hidden=bool(hook),
    )
    api._bind(win)
    if hook:
        # Disposable diagnostic windows must never accept real Explorer requests.
        api._placement.on_open_files = None
    api._mini = MiniPlayer(
        api, home, win, ROOT / "ui" / "mini.html", reveal_window, auto_restore=not hook
    )

    def tray_ready(icon):
        try:
            if not win.events.closing.is_set():
                icon.visible = True
                api._tray = icon
                # Closing can race the tray thread's first notification.
                if not win.events.closing.is_set():
                    return
        except Exception:
            logging.getLogger(__name__).exception("Showing tray icon")
        icon.stop()

    def start_tray():
        try:
            import pystray
            from PIL import Image

            asset = tray_asset()
            item = pystray.MenuItem
            tray = pystray.Icon(
                APP_NAME,
                Image.open(asset),
                APP_NAME,
                pystray.Menu(
                    item(f"打开 {APP_NAME}", lambda: api._mini.action({"action": "restore"}), default=True),
                    item("播放 / 暂停", lambda: api._player.command("toggle")),
                    item("上一首", lambda: api._player.command("previous")),
                    item("下一首", lambda: api._player.command("next")),
                    pystray.Menu.SEPARATOR,
                    item("显示 / 隐藏迷你播放条", lambda: api._mini.action({"action": "toggle"})),
                    item("取消迷你条鼠标穿透", lambda: api._mini.action({"action": "settings", "passthrough": False})),
                    pystray.Menu.SEPARATOR,
                    item("退出", lambda: win.destroy()),
                ),
            )

            def refresh_tray():
                nonlocal asset
                current = tray_asset()
                if current != asset and api._tray is tray:
                    tray.icon = Image.open(current)
                    asset = current

            api._placement.on_settings_change = refresh_tray
            tray.run(tray_ready)
        except Exception:
            logging.getLogger(__name__).exception("Tray")
        finally:
            api._placement.on_settings_change = None
            api._tray = None

    def stop_tray():
        tray = api._tray
        if tray:
            tray.stop()

    # pywebview's startup callback runs before the main HWND is available.
    # The shown event runs on a worker and only fires on the form's first show.
    if not hook:
        api._prefetch.start()
        win.events.shown += start_tray
    win.events.closed += stop_tray
    # The development UI loads local files only. Give WebView2 its own data
    # directory so Skia can reuse compiled shaders between launches. Never
    # use a browser profile, the library directory or the release profile.
    # Automated checks stay ephemeral unless a benchmark opts in explicitly.
    if DEVELOPMENT and not hook and profile is None:
        render_cache = ROOT / "build" / "webview2-dev"
    if render_cache:
        try:
            Path(render_cache).mkdir(parents=True, exist_ok=True)
        except OSError:
            logging.getLogger(__name__).warning("Cannot create the WebView2 cache; using a temporary profile")
            render_cache = None
    try:
        webview.start((lambda: hook(win, api)) if hook else None, gui="edgechromium",
                      private_mode=not render_cache, storage_path=str(render_cache) if render_cache else None,
                      icon=str(ROOT / "ui" / "app.ico"))
    finally:
        api._bili.stop()
        with ExitStack() as shutdown:
            shutdown.callback(api._bili.close)
            shutdown.callback(api._timing.mandarin_sessions.clear, wait=True)
            api._player.close()


def verify_translation_runtime():
    """Load the two native CPU extensions without opening a model or profile."""
    import ctranslate2 as ct
    import sentencepiece as sp

    if ct.__version__ != "4.9.5" or sp.__version__ != "0.2.3":
        raise RuntimeError("Install the translation runtimes pinned in requirements.txt.")
    if not hasattr(ct, "Translator") or "int8" not in ct.get_supported_compute_types("cpu"):
        raise RuntimeError("CTranslate2 CPU INT8 inference is unavailable.")
    # Constructing a processor exercises the DLLs even without a downloaded tokenizer.
    sp.SentencePieceProcessor()


def verify_release():
    """Exercise the bundled CPU runtime, WebView and bridge without a live profile."""
    import tempfile
    import time

    # Exercise the native extension in the frozen build without downloading weights.
    import numpy as np
    import onnxruntime as ort

    if "CPUExecutionProvider" not in ort.get_available_providers():
        return 1
    sample = np.array([0.25], dtype=np.float32)
    if not np.array_equal(ort.OrtValue.ortvalue_from_numpy(sample).numpy(), sample):
        return 1
    verify_translation_runtime()

    passed = False

    def check(win, api):
        nonlocal passed
        try:
            deadline = time.monotonic() + 18
            while time.monotonic() < deadline:
                if win.events.loaded.is_set() and win.evaluate_js("!!window.otoraReady"):
                    passed = bool(win.evaluate_js("""
                        !!document.querySelector('#wave canvas') &&
                        typeof syncProgressStyle === 'function' &&
                        cfg.progressStyle === 'wave' && !state.playing && !state.track
                    """)) and not api._development
                    break
                time.sleep(0.1)
        finally:
            win.destroy()

    with tempfile.TemporaryDirectory(prefix="otora-release-", ignore_cleanup_errors=True) as profile:
        launch(profile=profile, hook=check)
        logging.shutdown()
    return 0 if passed else 1


def already_running():
    # Keep the handles for the lifetime of the process. An older release may
    # still be using the same library, so reserve its single-instance key too.
    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW.restype = ctypes.c_void_p
    for name in (APP_NAME, LEGACY_NAME):
        handle = kernel.CreateMutexW(None, False, rf"Local\{name}Desktop_v1")
        error = kernel.GetLastError()
        if not handle:
            raise ctypes.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS
            return True
    return False


def main(args):
    if args == ["--check-release"]:
        return verify_release()
    from resonance.file_handoff import local_audio_paths, send_files

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OTORA.Desktop.Player")
    from_shell = args[:1] == ["--open"]
    # Only plain command-line launches may still import directories.
    files = local_audio_paths(args[1:] if from_shell else [os.path.abspath(a) for a in args])
    if from_shell and not files:
        ctypes.windll.user32.MessageBoxW(
            None, "无法打开文件。请确认文件仍在本地，并且是支持的音频格式。", TITLE, 0x30
        )
        return 1
    if already_running():
        if files and send_files(files, TITLE):
            return 0
        ctypes.windll.user32.FindWindowW.restype = ctypes.c_void_p
        h = ctypes.windll.user32.FindWindowW(None, TITLE)
        if h:
            reveal_window(h)
        if files or not h:
            ctypes.windll.user32.MessageBoxW(
                None, "正在运行的 OTORA 暂时无法接收文件。请从托盘退出后重新打开文件。"
                if files else "播放器已在运行。请先从托盘退出，再启动 OTORA。", TITLE, 0x40
            )
            return 1
    elif files:
        launch(open_files=files)
    else:
        launch(paths=[a for a in args if os.path.exists(a)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
