"""OTORA window regression on Windows. Run .venv/Scripts/python.exe tools/window_check.py.

The child starts hidden on an unselected private Win32 desktop. For real
WM_SIZE and maximization, its form is then laid out with Opacity=0 there.
No keyboard or mouse events are sent to Windows or to another process.
"""

import ctypes as ct
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from contextlib import redirect_stderr, redirect_stdout
from ctypes import wintypes as wt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def wait(probe, message, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := probe():
            return value
        time.sleep(0.06)
    raise TimeoutError(message)


def winapi(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def desktop_guard():
    """Verify the calling thread actually belongs to the private test desktop."""
    k, u = ct.windll.kernel32, ct.windll.user32
    desktop = winapi(u, "GetThreadDesktop", wt.HANDLE, wt.DWORD)(k.GetCurrentThreadId())
    info = winapi(
        u,
        "GetUserObjectInformationW",
        wt.BOOL,
        wt.HANDLE,
        ct.c_int,
        ct.c_void_p,
        wt.DWORD,
        ct.POINTER(wt.DWORD),
    )
    name, count = ct.create_unicode_buffer(128), wt.DWORD()
    require(
        info(desktop, 2, name, ct.sizeof(name), ct.byref(count)),
        "Cannot identify test desktop",
    )
    require(
        name.value.startswith("OTORAWinTest-")
        and name.value == os.getenv("OTORA_TEST_DESKTOP"),
        "Refusing to run outside the private test desktop",
    )


SNAPSHOT = """(() => {
  const full = document.querySelector('#system [data-act="win.fullscreen"]');
  const max = document.querySelector('#system [data-act="win.maximize"]');
  const bar = document.querySelector('#bar');
  return {
    view:document.body.dataset.view,
    fullscreen:document.body.classList.contains('fullscreen'),
    maximized:document.body.classList.contains('maximized'),
    fullCount:document.querySelectorAll('[data-act="win.fullscreen"],[data-act="fullscreen"]').length,
    fullLabel:full?.getAttribute('aria-label'), fullPressed:full?.getAttribute('aria-pressed'),
    maxLabel:max?.getAttribute('aria-label'), maxHidden:max?.hidden,
    manualMove:!!document.querySelector('.pywebview-drag-region'),
    barBottom:bar.getBoundingClientRect().bottom,
    viewport:[innerWidth,innerHeight], errors:window.windowErrors
  };
})()"""


def exercise(win, api):
    from System import Action
    from System.Windows.Forms import Screen

    from otoraw import reveal_window

    api.invoke("config", {"volume": 0})
    require(win.events.loaded.wait(20), "WebView2 did not load")
    require(
        win.gui.renderer == "edgechromium" and win.hidden, "Expected a hidden WebView2"
    )
    js, form = win.evaluate_js, win.native

    def ui(fn):
        values, errors = [], []

        def run():
            try:
                values.append(fn())
            except Exception as exc:  # noqa: BLE001 - re-raised on the Python caller thread.
                errors.append(exc)

        form.Invoke(Action(run))
        if errors:
            raise errors[0]
        return values[0]

    def bounds(rect):
        return (rect.X, rect.Y, rect.Width, rect.Height)

    def native():
        monitor = Screen.FromControl(form)
        zoomed = winapi(ct.windll.user32, "IsZoomed", wt.BOOL, wt.HWND)(
            form.Handle.ToInt64()
        )
        return {
            "rect": bounds(form.Bounds),
            "client": bounds(form.RectangleToScreen(form.ClientRectangle)),
            "work": bounds(monitor.WorkingArea),
            "screen": bounds(monitor.Bounds),
            "state": str(form.WindowState),
            "zoomed": bool(zoomed),
            "dpi": form._scale,
            "invisible": not form.Visible or form.Opacity == 0,
        }

    def prepare():
        desktop_guard()
        require(not form.Visible, "Startup form was not hidden")
        form.Opacity = 0
        require(form.Opacity == 0, "Could not make the test form transparent")
        # A fully hidden WinForms form stores WindowState without letting
        # Windows apply the corresponding monitor geometry. Keep the HWND.
        form.Show()
        return native()

    wait(
        lambda: js("!!window.otoraReady && track?.id === 1 && !state.scan.busy"),
        "App not ready",
        15,
    )
    require(
        js("!!window.chrome?.webview && location.protocol==='file:'"),
        "No local WebView2 bridge",
    )
    js("""window.windowErrors=[];
        addEventListener('error',e=>windowErrors.push(e.message||e.target.tagName),true);
        addEventListener('unhandledrejection',e=>windowErrors.push(String(e.reason)));
        true""")
    initial = ui(prepare)
    hwnd = ui(lambda: form.Handle.ToInt64())
    get_style = winapi(ct.windll.user32, "GetWindowLongW", wt.LONG, wt.HWND, ct.c_int)
    overlapped = 0x00CF0000  # WS_OVERLAPPEDWINDOW, including resize and maximize
    print("Initial geometry", initial, flush=True)
    normal_box = initial["rect"]
    expected = (win.initial_width, win.initial_height)

    def status():
        current = api.invoke("status")["data"]
        require(
            not current["playing"]
            and current["peak"] == 0
            and api._player.settings["volume"] == 0,
            "Expected silent and paused test playback",
        )
        require(
            all(type(current.get(k)) is bool for k in ("maximized", "fullscreen")),
            "Status is missing maximized/fullscreen booleans",
        )
        return current

    def mode(label, maximized=False, fullscreen=False):
        def match():
            state, dom = status(), js(SNAPSHOT)
            if not all(
                o["maximized"] == maximized and o["fullscreen"] == fullscreen
                for o in (state, dom)
            ):
                return False
            return dom

        try:
            dom = wait(match, "Window state did not settle: " + label)
        except TimeoutError:
            print("Mismatch", ui(native), js(SNAPSHOT), flush=True)
            raise
        frame = ui(native)
        # WebView2's resized viewport can arrive a frame after the HWND.
        expected_box = (
            frame["screen"]
            if fullscreen
            else frame["work"]
            if maximized
            else normal_box
        )

        def resized():
            viewport = js("[innerWidth, innerHeight]")
            if all(
                abs(value * frame["dpi"] - pixels) <= 2
                for value, pixels in zip(viewport, expected_box[2:])
            ):
                return viewport

        try:
            viewport = wait(resized, "WebView2 viewport did not resize for " + label)
        except TimeoutError:
            print("Frame mismatch", ui(native), js(SNAPSHOT), ui(lambda: (
                form.ClientSize.Width, form.ClientSize.Height, form.webview.Width, form.webview.Height
            )), flush=True)
            raise
        print(label, frame["rect"], frame["state"], viewport, flush=True)
        require(frame["invisible"], "Form is no longer transparent")
        if not fullscreen:
            require(get_style(hwnd, -16) & overlapped == overlapped, f"{label}: Snap styles missing")
        expanded = fullscreen or maximized
        require(
            frame["zoomed"] == expanded and (frame["state"] == "Maximized") == expanded,
            f"{label}: IsZoomed and WinForms disagree with application state",
        )
        # Maximized sizable Windows forms may extend their invisible frame
        # past the work area. The entire client must still match it exactly.
        for region in (("client",) if expanded else ("client", "rect")):
            require(
                all(abs(a - b) <= 2 for a, b in zip(frame[region], expected_box)),
                f"{label}: {region} {frame[region]} differs from expected {expected_box}",
            )
        require(
            dom["fullCount"] == 1
            and dom.get("fullLabel")
            and "F11" in dom["fullLabel"],
            f"{label}: expected one full-screen button in the top bar",
        )
        require(
            dom["fullPressed"] == str(fullscreen).lower()
            and dom["maxHidden"] == fullscreen,
            f"{label}: wrong control state",
        )
        require(
            ("退出全屏" if fullscreen else "进入全屏") in dom["fullLabel"],
            "Wrong full-screen label",
        )
        require(
            ("还原" if maximized else "最大化") in dom["maxLabel"],
            "Wrong maximize label",
        )
        require(not dom["manualMove"], "WebView movement would interfere with Snap")
        require(not dom["errors"], f"{label}: unhandled UI errors {dom['errors']}")
        return dom

    def click(selector, count=1):
        query = "document.querySelector(" + json.dumps(selector) + ")"
        wait(lambda: js("!!" + query), "Missing " + selector)
        x, y = js(
            f"(() => {{const r={query}.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()"
        )
        embedded_input("dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for n in range(1, count + 1):
            for event in ("mousePressed", "mouseReleased"):
                embedded_input(
                    "dispatchMouseEvent",
                    type=event,
                    x=x,
                    y=y,
                    button="left",
                    clickCount=n,
                )

    def embedded_input(kind, **params):
        # Dispatch inside this test form's WebView2 only. This can trigger CSS
        # :hover, unlike dispatchEvent, without moving the system pointer.
        task = ui(
            lambda: form.browser.webview.CoreWebView2.CallDevToolsProtocolMethodAsync(
                "Input." + kind, json.dumps(params)
            )
        )
        wait(lambda: task.IsCompleted, "WebView2 input timed out")
        require(not task.IsFaulted, str(task.Exception))

    def key(name):
        vk = {"F11": 122, "Escape": 27}[name]
        for event in ("rawKeyDown", "keyUp"):
            embedded_input(
                "dispatchKeyEvent",
                type=event,
                key=name,
                code=name,
                windowsVirtualKeyCode=vk,
                nativeVirtualKeyCode=vk,
            )

    def hover(y):
        embedded_input("dispatchMouseEvent", type="mouseMoved", x=250, y=y)

    def check_drag():
        # Mock only the physical mouse, then stop Windows at SC_MOVE before
        # its interactive move loop. All messages target the private HWND.
        from unittest.mock import patch

        from resonance.window import SC_MOVE, WM_SYSCOMMAND, _controls, _proc, _user

        moves = []

        @_proc
        def intercept(handle, msg, wp, lp, subclass, ref):
            if msg == WM_SYSCOMMAND and wp & 0xFFF0 == SC_MOVE:
                moves.append(wp)
                return 0
            return _controls.DefSubclassProc(handle, msg, wp, lp)

        def cursor(out):
            point = ct.cast(out, ct.POINTER(wt.POINT)).contents
            point.x, point.y = round(x * form._scale), round(y * form._scale)
            return _user.ClientToScreen(hwnd, out)

        x, y = js("""(() => {
          const r = document.querySelector('#bar > .spacer').getBoundingClientRect();
          return [r.x + r.width / 2, r.y + r.height / 2];
        })()""")
        require(ui(lambda: _controls.SetWindowSubclass(hwnd, intercept, 2, 0)), "No move guard")
        try:
            with patch.object(_user, "GetAsyncKeyState", return_value=-32768), \
                    patch.object(_user, "GetCursorPos", cursor):
                embedded_input("dispatchMouseEvent", type="mouseMoved", x=x, y=y)
                embedded_input("dispatchMouseEvent", type="mousePressed", x=x, y=y,
                               buttons=1, button="left", clickCount=1)
                for d in (1, 12, 21):
                    embedded_input("dispatchMouseEvent", type="mouseMoved", x=x+d, y=y+3*d, buttons=1)
                embedded_input("dispatchMouseEvent", type="mouseReleased", x=x+21, y=y+63,
                               button="left", clickCount=1)
                wait(lambda: moves, "Windows did not request SC_MOVE")
                require(len(moves) == 1, "Drag requested more than once")
        finally:
            ui(lambda: _controls.RemoveWindowSubclass(hwnd, intercept, 2))

    def action(name, maximized=False, fullscreen=False):
        result = api.invoke("window", {"action": name})
        data = result.get("data") or {}
        require(
            data.get("maximized") is maximized and data.get("fullscreen") is fullscreen
            and data.get("minimized") is (name == "minimize"),
            f"Unexpected {name} response: {result}",
        )

    def minimize_restore(fullscreen):
        iconic = winapi(ct.windll.user32, "IsIconic", wt.BOOL, wt.HWND)
        show = winapi(ct.windll.user32, "ShowWindow", wt.BOOL, wt.HWND, ct.c_int)
        hwnd = ui(lambda: form.Handle.ToInt64())
        viewport = ui(lambda: form.webview.Size)
        action("minimize", maximized=not fullscreen, fullscreen=fullscreen)
        wait(lambda: iconic(hwnd), "Minimize did not set IsIconic")
        require(ui(lambda: form.webview.Size == viewport), "WebView collapsed while minimized")
        require(
            ui(lambda: form.Opacity == 0), "Expected the form to remain transparent"
        )
        ui(lambda: show(hwnd, 9))  # SW_RESTORE on the form's STA
        wait(lambda: not iconic(hwnd), "SW_RESTORE did not clear IsIconic")
        require(ui(lambda: form.webview.Size == viewport), "Restore resized the viewport")
        mode(
            "Restore minimized " + ("fullscreen" if fullscreen else "maximized"),
            maximized=not fullscreen,
            fullscreen=fullscreen,
        )

    maximize = '#system [data-act="win.maximize"]'
    full = '#system [data-act="win.fullscreen"]'
    mode("Normal")
    check_drag()
    action("exitFullscreen")
    hover(200)
    click(maximize)
    mode("Maximize", maximized=True)
    check_drag()
    reveal_window(hwnd)
    mode("Reopen retains maximization", maximized=True)
    minimize_restore(fullscreen=False)
    click(full)
    mode("Maximized to fullscreen", fullscreen=True)
    win.hide()
    reveal_window(hwnd)
    mode("Reopen retains fullscreen", fullscreen=True)
    action("maximize", fullscreen=True)
    action("size1", fullscreen=True)
    mode("Fullscreen ignored maximize and border resize", fullscreen=True)
    minimize_restore(fullscreen=True)
    hover(200)
    wait(
        lambda: js(
            "document.querySelector('#bar').getBoundingClientRect().bottom < 12"
        ),
        "Fullscreen did not retract the titlebar",
    )
    hover(1)
    wait(
        lambda: js(
            "document.querySelector('#bar').getBoundingClientRect().bottom > 30"
        ),
        "Moving to the upper edge did not reveal the titlebar",
    )
    hover(200)
    wait(
        lambda: js(
            "document.querySelector('#bar').getBoundingClientRect().bottom < 12"
        ),
        "Leaving the upper edge did not retract the titlebar",
    )
    print("Top edge revealed and retracted titlebar", flush=True)
    key("Escape")
    mode("Escape restores maximized", maximized=True)
    click(maximize)
    mode("Restore normal")
    click("#bar > .spacer", 2)
    mode("Double-click maximizes", maximized=True)
    click("#bar > .spacer", 2)
    mode("Double-click restores")
    original = normal_box
    left, top, width, height = initial["work"]
    minimum = ui(lambda: (form.MinimumSize.Width, form.MinimumSize.Height))
    require(all(value <= round(limit * initial["dpi"]) for value, limit in zip(minimum, (480, 420))),
            f"Window minimum too large for Snap: {minimum}")
    ui(lambda: form.SetBounds(left, top, width // 2, height))
    normal_box = ui(native)["rect"]
    require(normal_box[2] == max(width // 2, minimum[0]),
            "Minimum width prevented a half-screen window")
    mode("Half-screen bounds")
    ui(lambda: form.SetBounds(left, top, *minimum))
    normal_box = ui(native)["rect"]
    mode("Minimum bounds")
    wait(lambda: js("""['#bar > .spacer', '#system [data-act="win.close"]',
                          '#transport .primary', '#volume'].every(selector => {
        const el = document.querySelector(selector);
        if (!el) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.left >= 0 && r.right <= innerWidth &&
          r.top >= 0 && r.bottom <= innerHeight &&
          el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
    })"""), "Minimum window clips or covers titlebar or playback controls")
    check_drag()
    ui(lambda: form.SetBounds(*original))
    normal_box = original
    # A controller that always resets to startup geometry would pass the
    # preceding cycle. Resize and move the test form before the next one.
    x, y, w, h = normal_box
    left, top, width, height = initial["work"]
    ui(
        lambda: form.SetBounds(
            left + (width - w) // 3, top + (height - h) // 4, w - 59, h - 37
        )
    )
    normal_box = ui(native)["rect"]
    mode("Custom placement")
    key("F11")
    mode("F11 enters fullscreen", fullscreen=True)
    key("F11")
    mode("F11 restores normal")
    click(full)
    mode("Button enters fullscreen", fullscreen=True)
    hover(1)
    wait(
        lambda: js(
            "document.querySelector('#bar').getBoundingClientRect().top >= -0.5"
        ),
        "Titlebar did not finish revealing",
    )
    click(full)
    mode("Button restores normal")
    click("#utility [data-act=lyrics]")
    wait(lambda: js("!!document.querySelector('#listenTools')"), "Lyrics did not open")
    mode("Lyrics, one fullscreen button")
    click(full)
    mode("Lyrics fullscreen", fullscreen=True)
    key("Escape")
    require(
        mode("Escape retains lyrics")["view"] == "immersive",
        "Escape also closed lyrics",
    )
    key("Escape")
    wait(
        lambda: js("document.body.dataset.view==='home'"),
        "Second Escape did not return home",
    )
    mode("Finished")
    # Drain any pending bridge reply before tearing down the test WebView.
    js("pendingCommand++; true")
    wait(
        lambda: js("!busy && !windowPending && !flight && !transition"),
        "The final return animation or bridge call did not settle",
    )
    require(
        all(
            abs(p - min(limit, l * initial["dpi"])) <= 2
            for p, l, limit in zip(initial["rect"][2:], expected, initial["work"][2:])
        ),
        f"Initial native size does not match requested logical size {expected}",
    )
    require(
        all(
            size <= work + 2
            for size, work in zip(initial["rect"][2:], initial["work"][2:])
        ),
        "The initial window exceeds the monitor work area",
    )
    x, y, w, h = initial["rect"]
    left, top, width, height = initial["work"]
    require(
        abs(x - left - (width - w) / 2) <= 2 and abs(y - top - (height - h) / 2) <= 2,
        "Initial window is not centered on the monitor work area",
    )
    print(
        "PASS: window placement, maximize, fullscreen, minimize, titlebar, F11 and Escape"
    )


def worker():
    desktop_guard()
    import otoraw

    success = []

    def hook(win, api):
        try:
            exercise(win, api)
            success.append(True)
        except Exception:  # noqa: BLE001 - catch at the WebView setup-thread boundary.
            traceback.print_exc()
        finally:
            win.destroy()

    otoraw.launch(
        profile=os.environ["TEMP"],
        paths=[str(ROOT / "assets/scenes/09.flac")],
        hook=hook,
    )
    return 0 if success else 1


def isolated(folder):
    """Use STARTUPINFO.lpDesktop, which Python 3.11's subprocess API omits."""

    class Startup(ct.Structure):
        _fields_ = [
            ("size", wt.DWORD),
            ("reserved", wt.LPWSTR),
            ("desktop", wt.LPWSTR),
            ("title", wt.LPWSTR),
            ("dimensions", wt.DWORD * 7),
            ("flags", wt.DWORD),
            ("show", wt.WORD),
            ("cb", wt.WORD),
            ("extra", ct.c_void_p),
            ("handles", wt.HANDLE * 3),
        ]

    class Process(ct.Structure):
        _fields_ = [
            ("process", wt.HANDLE),
            ("thread", wt.HANDLE),
            ("pid", wt.DWORD),
            ("tid", wt.DWORD),
        ]

    k, u = (
        ct.WinDLL("kernel32", use_last_error=True),
        ct.WinDLL("user32", use_last_error=True),
    )
    create = winapi(
        u,
        "CreateDesktopW",
        wt.HANDLE,
        wt.LPCWSTR,
        ct.c_void_p,
        ct.c_void_p,
        wt.DWORD,
        wt.DWORD,
        ct.c_void_p,
    )
    close_desktop = winapi(u, "CloseDesktop", wt.BOOL, wt.HANDLE)
    start = winapi(
        k,
        "CreateProcessW",
        wt.BOOL,
        wt.LPCWSTR,
        wt.LPWSTR,
        ct.c_void_p,
        ct.c_void_p,
        wt.BOOL,
        wt.DWORD,
        ct.c_void_p,
        wt.LPCWSTR,
        ct.POINTER(Startup),
        ct.POINTER(Process),
    )
    wait_for = winapi(k, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
    stop = winapi(k, "TerminateProcess", wt.BOOL, wt.HANDLE, wt.UINT)
    close = winapi(k, "CloseHandle", wt.BOOL, wt.HANDLE)
    exit_code = winapi(
        k, "GetExitCodeProcess", wt.BOOL, wt.HANDLE, ct.POINTER(wt.DWORD)
    )
    name = "OTORAWinTest-" + uuid.uuid4().hex
    env = dict(
        os.environ,
        TEMP=folder,
        TMP=folder,
        LOCALAPPDATA=folder,
        APPDATA=folder,
        OTORA_TEST_DESKTOP=name,
        PYTHONUTF8="1",
        OTORA_DEV="0",
    )
    env.pop("WEBVIEW2_USER_DATA_FOLDER", None)
    block = ct.create_unicode_buffer(
        "\0".join(f"{k}={v}" for k, v in sorted(env.items())) + "\0"
    )
    command = ct.create_unicode_buffer(
        subprocess.list2cmdline(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--worker"]
        )
    )
    si, pi = Startup(), Process()
    si.size, si.desktop, si.flags, si.show = (
        ct.sizeof(si),
        name,
        subprocess.STARTF_USESHOWWINDOW,
        0,
    )
    desktop = create(name, None, None, 0, 0x10000000, None)
    if not desktop:
        raise ct.WinError(ct.get_last_error())
    try:
        if not start(
            sys.executable,
            command,
            None,
            None,
            False,
            subprocess.CREATE_NO_WINDOW | 0x400,
            block,
            str(ROOT),
            ct.byref(si),
            ct.byref(pi),
        ):
            raise ct.WinError(ct.get_last_error())
        close(pi.thread)
        if wait_for(pi.process, 70000) != 0:
            stop(pi.process, 124)
            wait_for(pi.process, 2000)
            print("Window test timed out")
        result = wt.DWORD()
        require(
            exit_code(pi.process, ct.byref(result)),
            "Cannot obtain test process exit code",
        )
        return result.value
    finally:
        if pi.process:
            close(pi.process)
        close_desktop(desktop)
        output = Path(folder) / "result.txt"
        if output.is_file():
            print(output.read_text(encoding="utf-8"), end="")


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("The native window test requires Windows.")
    if "--worker" in sys.argv:
        desktop_guard()
        with (
            (Path(os.environ["TEMP"]) / "result.txt").open(
                "w", encoding="utf-8"
            ) as stream,
            redirect_stdout(stream),
            redirect_stderr(stream),
        ):
            try:
                raise SystemExit(worker())
            except Exception:
                traceback.print_exc()
                raise
    with tempfile.TemporaryDirectory(
        prefix="otora-win-", ignore_cleanup_errors=True
    ) as temp:
        raise SystemExit(isolated(temp))
