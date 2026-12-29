"""The floating playback strip shares the player's bridge, never its HWND."""

import ctypes
import json
import logging
from ctypes.wintypes import DWORD, HWND, POINT, RECT
from pathlib import Path
from time import monotonic

_log = logging.getLogger(__name__)
_CONTROLS = 42  # CSS pixels; the collapsed HWND has no hidden controls area.
_PANEL = "#17191b"  # Match the solid base of #background in mini.css.
_OPTIONS = dict(topmost=True, passthrough=False, bilingual=True,
                width=460, height=78, opacity=100, skin="classic")
_LIMITS = {"width": (340, 920), "height": (68, 136), "opacity": (30, 100)}
_GWL_EXSTYLE = -20
_TRANSPARENT, _TOOLWINDOW, _APPWINDOW = 0x20, 0x80, 0x40000
_LAYERED, _NOACTIVATE = 0x80000, 0x08000000
_GCL_STYLE, _CS_DROPSHADOW = -26, 0x20000
_RADIUS = 8  # CSS px, as in mini.css.


def _valid(key, value):
    if key in _LIMITS:
        low, high = _LIMITS[key]
        return type(value) is int and low <= value <= high
    if key == "skin":
        return value in ("classic", "ambient")
    return key in _OPTIONS and type(value) is bool


def _bounds(work, scale, point, settings=_OPTIONS, expanded=False):
    """Physical monitor coordinates, including screens left of the primary."""
    width = min(work.right - work.left, round(settings["width"] * scale))
    rows = settings["height"] + (_CONTROLS if expanded else 0)
    height = min(work.bottom - work.top, round(rows * scale))
    right, bottom = work.right - width, work.bottom - height
    gap = round(24 * scale)
    # Reserve space for the hover tray on first launch. A manually chosen
    # lower position is kept and temporarily shifted up only while expanded.
    x, y = point or (right - gap, work.bottom - round((settings["height"] + _CONTROLS) * scale) - gap)
    return max(work.left, min(x, right)), max(work.top, min(y, bottom)), width, height


def _place(form, point, settings, expanded, grab=None):
    from .window import _monitor

    hwnd = form.Handle.ToInt64()
    destination = RECT(*point, point[0] + 1, point[1] + 1) if point else None
    work = _monitor(hwnd, destination).work
    # If SetBounds crosses a DPI boundary, convert the grab offset and size
    # again at the new scale before painting or remembering the resting point.
    for _ in range(2):
        scale = form._scale or 1
        origin = point if grab is None else (
            point[0] - round(grab[0] * scale), point[1] - round(grab[1] * scale)
        )
        form.SetBounds(*_bounds(work, scale, origin, settings, expanded))
        if (form._scale or 1) == scale:
            break
    return _bounds(work, scale, origin, settings)[:2]


def _rounded_region(width, height, diameter):
    from System.Drawing import Region
    from System.Drawing.Drawing2D import GraphicsPath

    path = GraphicsPath()
    try:
        right, bottom = width - diameter, height - diameter
        for x, y, start in ((0, 0, 180), (right, 0, 270), (right, bottom, 0), (0, bottom, 90)):
            path.AddArc(x, y, diameter, diameter, start, 90)
        path.CloseFigure()
        return Region(path)
    finally:
        path.Dispose()


def _show_strip(form, ambient, switching):
    from .window import _user

    # Extending a DWM frame draws a square border outside the rounded region
    # on Windows 10. The popup shadow follows the actual window shape instead.
    # Windows samples this shared WinForms class flag at show time. Restore it
    # on the same UI thread before returning to the main window's message loop.
    hwnd = form.Handle.ToInt64()
    _user.GetClassLongW.argtypes = [HWND, ctypes.c_int]
    _user.SetClassLongW.argtypes = [HWND, ctypes.c_int, DWORD]
    original = _user.GetClassLongW(hwnd, _GCL_STYLE)
    style = original | _CS_DROPSHADOW if ambient else original & ~_CS_DROPSHADOW
    if style != original:
        _user.SetClassLongW(hwnd, _GCL_STYLE, style)
    try:
        if switching:
            # Refresh only the native popup on a skin switch. Keep the same
            # WebView, bounds, z-order and focus through both calls.
            keep = 0x01 | 0x02 | 0x04 | 0x10  # NOSIZE | NOMOVE | NOZORDER | NOACTIVATE
            _user.SetWindowPos(hwnd, None, 0, 0, 0, 0, keep | 0x80)  # SWP_HIDEWINDOW
            _user.SetWindowPos(hwnd, None, 0, 0, 0, 0, keep | 0x40)  # SWP_SHOWWINDOW
        else:
            form.Show()
    finally:
        if style != original:
            _user.SetClassLongW(hwnd, _GCL_STYLE, original)


def _style(form, settings, opacity):
    from .window import _user

    if form.TopMost != settings["topmost"]:
        form.TopMost = settings["topmost"]
    hwnd = form.Handle.ToInt64()
    previous = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    # WinForms' Opacity and TransparencyKey setters rebuild extended styles
    # at 100%, dropping both NOACTIVATE and the independent click-through flag.
    alpha = round(opacity * 255)
    style = (previous | _TOOLWINDOW | _NOACTIVATE) & ~(_APPWINDOW | _LAYERED | _TRANSPARENT)
    if settings["passthrough"]:
        style |= _LAYERED | _TRANSPARENT
    elif alpha < 255:
        style |= _LAYERED
    if style != previous:
        ctypes.set_last_error(0)
        if not _user.SetWindowLongW(hwnd, _GWL_EXSTYLE, style) and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
    if style & _LAYERED:
        _user.SetLayeredWindowAttributes.argtypes = [HWND, DWORD, ctypes.c_ubyte, DWORD]
        if not _user.SetLayeredWindowAttributes(hwnd, 0, alpha, 2):  # LWA_ALPHA
            raise ctypes.WinError(ctypes.get_last_error())


def _on_ui(form, callback):
    from System import Action

    if form.InvokeRequired:
        form.Invoke(Action(callback))
    else:
        callback()


class MiniPlayer:
    def __init__(self, api, home, main, page, reveal, *, auto_restore=True):
        self._api, self._main, self._page, self._reveal = api, main, page, reveal
        self._file = Path(home) / "mini.json"
        self._window = None
        self._opacity = 0.0
        self._outline = None
        self._stopping = False
        self._fade_timer = self._drag_timer = None
        self._after_drag = None
        self._point = None
        self._state = dict(visible=False, expanded=False, **_OPTIONS)
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, dict):
            for key in _OPTIONS:
                if _valid(key, saved.get(key)):
                    self._state[key] = saved[key]
            point = saved.get("x"), saved.get("y")
            if all(type(v) is int and abs(v) < 1_000_000 for v in point):
                self._point = point
            if auto_restore and saved.get("visible") is True:
                main.events.loaded += self._restore_once
        main.events.closing += self._shutdown

    def _restore_once(self):
        self._main.events.loaded -= self._restore_once
        if not self._stopping:
            self.action({"action": "show"})

    def _save(self):
        data = self.status()
        del data["expanded"]
        if self._point:
            data.update(x=self._point[0], y=self._point[1])
        try:
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(self._file)
        except OSError:
            _log.exception("Saving mini player settings")

    def status(self):
        # Polling threads need no WinForms calls or locks.
        return self._state.copy()

    def _create(self):
        import webview
        from System.Windows.Forms import FormStartPosition

        # Dynamic secondary windows are created on the master's WinForms STA.
        window = webview.create_window(
            "OTORA · 迷你播放条", self._page.as_uri(), js_api=self._api,
            width=self._state["width"], height=self._state["height"], min_size=(1, 1), hidden=True,
            frameless=True, shadow=False, easy_drag=False, resizable=False, focus=False,
            on_top=self._state["topmost"], background_color=_PANEL,
        )
        form = window.native
        try:
            form.StartPosition = FormStartPosition.Manual
            form.FormClosing += self._closing
        except Exception:
            form.Close()
            raise
        self._window = window

    def _shape(self, form, state):
        # DWM corner preferences are unavailable on Windows 10. Use a real
        # window region, including for hover hit tests and fractional DPI.
        outline = None
        if state["skin"] == "ambient":
            diameter = min(form.Width, form.Height, round(2 * _RADIUS * (form._scale or 1)))
            outline = (form.Width, form.Height, diameter)
        if self._outline == outline:
            return
        # WinForms owns and disposes each region when its replacement arrives.
        form.Region = _rounded_region(*outline) if outline else None
        self._outline = outline

    def _closing(self, sender, event):
        from System.Windows.Forms import CloseReason

        if not self._stopping and event.CloseReason == CloseReason.UserClosing:
            event.Cancel = True
            self._apply("hide", {})

    def _shutdown(self):
        # Synchronous main-window closing event. pywebview only exits after its
        # last form closes. Keep the user's last visibility preference intact.
        self._stopping = True
        self._stop_fade()
        self._stop_drag()
        if self._window and not self._window.native.IsDisposed:
            self._window.native.Close()

    def _stop_fade(self):
        timer, self._fade_timer = self._fade_timer, None
        if timer is not None:
            timer.Stop()
            timer.Tick -= self._fade_tick
            self._fade_tick = None
            timer.Dispose()

    def _fade(self, state):
        """Run a reversible opacity transition entirely on the WinForms STA."""
        from System.Windows.Forms import Timer

        self._stop_fade()
        form = self._window.native
        start = self._opacity
        end = state["opacity"] / 100 if state["visible"] else 0.0
        settings = self._api._player.settings
        if settings.get("pureListening") or not settings["motion"] or start == end:
            self._opacity = end
            _style(form, state, end)
            if not end:
                form.Hide()
            return
        began = monotonic()
        duration = .22 if end else .16
        timer = self._fade_timer = Timer()
        timer.Interval = 15

        def tick(sender, event):
            if timer is not self._fade_timer:
                return
            if self._stopping or form.IsDisposed:
                self._stop_fade()
                return
            t = min(1, (monotonic() - began) / duration)
            self._opacity = start + (end - start) * (t * t * (3 - 2 * t))
            _style(form, self._state, self._opacity)
            if t >= 1:
                self._stop_fade()
                if not end:
                    form.Hide()

        self._fade_tick = tick
        timer.Tick += tick
        timer.Start()

    def _stop_drag(self):
        timer, self._drag_timer = self._drag_timer, None
        self._after_drag = None
        if timer is not None:
            timer.Stop()
            timer.Tick -= self._drag_tick
            self._drag_tick = None
            timer.Dispose()

    def _drag(self, options):
        from System.Windows.Forms import Timer

        from .window import _user

        if self._drag_timer is not None or not self._state["visible"] or self._state["passthrough"]:
            return
        primary = 2 if _user.GetSystemMetrics(23) else 1
        cursor = POINT()
        if not _user.GetAsyncKeyState(primary) & 0x8000 or not _user.GetCursorPos(ctypes.byref(cursor)):
            return
        form = self._window.native
        # Keep the grab point in CSS units across DPI changes. A timer avoids
        # a modal WM_NCLBUTTONDOWN loop on a non-activating WebView2 window.
        x, y = options.get("x"), options.get("y")
        if not (type(x) in (int, float) and 0 <= x <= self._state["width"] and
                type(y) in (int, float) and 0 <= y <= self._state["height"]):
            scale = form._scale or 1
            x, y = (cursor.x - form.Left) / scale, (cursor.y - form.Top) / scale
        timer = self._drag_timer = Timer()
        timer.Interval = 15
        last = None

        def tick(sender, event):
            nonlocal last
            if timer is not self._drag_timer:
                return
            if self._stopping or form.IsDisposed:
                self._stop_drag()
                return
            try:
                down = bool(_user.GetAsyncKeyState(primary) & 0x8000)
                pos = (cursor.x, cursor.y) if _user.GetCursorPos(ctypes.byref(cursor)) else None
                if pos and pos != last:
                    state = self._state
                    self._point = _place(form, pos, state, state["expanded"], (x, y))
                    self._shape(form, state)
                    last = pos
                if not down or not pos:
                    pending = self._after_drag
                    self._stop_drag()
                    if pending is not None:
                        self._apply("expand", {"expanded": pending})
                    self._save()
            except Exception:
                self._stop_drag()
                _log.exception("Moving mini player")

        self._drag_tick = tick
        timer.Tick += tick
        timer.Start()

    def _apply(self, name, options):
        if self._stopping:
            return
        if name == "restore":
            form = self._main.native
            # A tray close used Form.Hide(). Restore managed visibility as
            # well as the HWND so WebView2 resumes painting and can hide again.
            if not form.Visible:
                form.Show()
            self._reveal(form.Handle.ToInt64())
            return
        if name == "drag":
            self._drag(options)
            return
        previous = self._state
        state = previous.copy()
        if name == "settings":
            if any(not _valid(k, v) for k, v in options.items()):
                raise ValueError("无效的迷你播放条选项")
            state.update(options)
        elif name == "expand":
            if set(options) != {"expanded"} or type(options["expanded"]) is not bool:
                raise ValueError("无效的迷你播放条展开状态")
            if self._drag_timer is not None:
                self._after_drag = options["expanded"]
                return
            state["expanded"] = options["expanded"]
        elif name in ("show", "hide", "toggle"):
            state["visible"] = not state["visible"] if name == "toggle" else name == "show"
        else:
            raise ValueError("未知的迷你播放条操作")
        if not state["visible"] or state["passthrough"]:
            state["expanded"] = False
        if state == previous:
            return
        if not state["visible"] or state["passthrough"]:
            self._stop_drag()
        showing = state["visible"] and not previous["visible"]
        if state["visible"]:
            if not self._window:
                self._create()
            form = self._window.native
            if showing or any(state[k] != previous[k] for k in ("width", "height", "expanded")):
                self._point = _place(form, self._point, state, state["expanded"])
            self._shape(form, state)
            if showing:
                _style(form, state, self._opacity)
            if showing or state["skin"] != previous["skin"]:
                _show_strip(form, state["skin"] == "ambient", switching=not showing)
            if state["opacity"] != previous["opacity"]:
                self._stop_fade()
                self._opacity = state["opacity"] / 100
            if showing or any(state[k] != previous[k] for k in ("passthrough", "topmost", "opacity")):
                _style(form, state, self._opacity)
        if state["visible"] != previous["visible"]:
            self._fade(state)
        self._state = state
        if name != "expand":
            self._save()
        if showing:
            # Publish visibility before waking the strip. Even the first
            # navigation could have polled while still hidden. A page that
            # hasn't loaded yet will start via pywebviewready.
            try:
                core = form.webview.CoreWebView2
                if core is not None:
                    core.ExecuteScriptAsync('window.dispatchEvent(new Event("miniShown"))')
            except Exception:
                _log.exception("Notifying mini player of visibility change")

    def action(self, params):
        options = dict(params)
        name = options.pop("action", "status")
        if name != "status" and not self._stopping:
            # Serialize bridge and tray commands on the same STA.
            _on_ui(self._main.native, lambda: self._apply(name, options))
        return self.status()
