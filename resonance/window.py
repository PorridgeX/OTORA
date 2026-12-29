"""Native placement for the borderless WinForms host.

Windows owns the normal restore rectangle, including its monitor and DPI. Both
expanded modes use real OS maximization. Only the rectangle supplied to the
window manager changes, so toggling F11 never overwrites the restore position.
"""

import ctypes as c
import logging
from ctypes.wintypes import BOOL, DWORD, HWND, LPARAM, POINT, RECT, UINT, WPARAM

from .file_handoff import WM_COPYDATA, WM_REVEAL_FILES, FileHandoff


class _MonitorInfo(c.Structure):
    _fields_ = [("size", DWORD), ("bounds", RECT), ("work", RECT), ("flags", DWORD)]


class _MinMaxInfo(c.Structure):
    _fields_ = [
        ("reserved", POINT),
        ("size", POINT),
        ("position", POINT),
        ("minimum", POINT),
        ("maximum", POINT),
    ]


_user = c.WinDLL("user32", use_last_error=True)
_controls = c.WinDLL("comctl32")
_dwm = c.WinDLL("dwmapi")
_log = logging.getLogger(__name__)
_proc = c.WINFUNCTYPE(LPARAM, HWND, UINT, WPARAM, LPARAM, WPARAM, WPARAM)
_controls.SetWindowSubclass.argtypes = [HWND, _proc, WPARAM, WPARAM]
_controls.RemoveWindowSubclass.argtypes = [HWND, _proc, WPARAM]
_controls.DefSubclassProc.argtypes = [HWND, UINT, WPARAM, LPARAM]
_controls.DefSubclassProc.restype = LPARAM
_user.MonitorFromWindow.argtypes = [HWND, DWORD]
_user.MonitorFromWindow.restype = c.c_void_p
_user.MonitorFromRect.argtypes = [c.POINTER(RECT), DWORD]
_user.MonitorFromRect.restype = c.c_void_p
_user.GetMonitorInfoW.argtypes = [c.c_void_p, c.POINTER(_MonitorInfo)]
_user.GetClientRect.argtypes = [HWND, c.POINTER(RECT)]
_user.GetWindowRect.argtypes = [HWND, c.POINTER(RECT)]
_user.GetWindowLongW.argtypes = [HWND, c.c_int]
_user.SetWindowLongW.argtypes = [HWND, c.c_int, c.c_long]
_user.ClientToScreen.argtypes = [HWND, c.POINTER(POINT)]
_user.GetCursorPos.argtypes = [c.POINTER(POINT)]
_user.GetAsyncKeyState.argtypes = [c.c_int]
_user.GetAsyncKeyState.restype = c.c_short
_user.SendMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
_user.SendMessageW.restype = LPARAM
_user.SetWindowPos.argtypes = [HWND, HWND, c.c_int, c.c_int, c.c_int, c.c_int, UINT]
_user.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
_user.IsZoomed.argtypes = _user.IsIconic.argtypes = _user.IsWindowVisible.argtypes = [HWND]
_user.IsZoomed.restype = _user.IsIconic.restype = _user.IsWindowVisible.restype = BOOL
_user.GetForegroundWindow.argtypes = []
_user.GetForegroundWindow.restype = HWND
_user.ShowWindow.argtypes = [HWND, c.c_int]
_user.SetForegroundWindow.argtypes = [HWND]
_dwm.DwmSetWindowAttribute.argtypes = [HWND, DWORD, c.c_void_p, DWORD]

WM_SIZE, WM_MOVE, WM_SHOWWINDOW, WM_SETTINGCHANGE = 0x0005, 0x0003, 0x0018, 0x001A
WM_WINDOWPOSCHANGING, WM_WINDOWPOSCHANGED = 0x0046, 0x0047
WM_GETMINMAXINFO, WM_DISPLAYCHANGE, WM_NCDESTROY = 0x0024, 0x007E, 0x0082
WM_SYSCOMMAND, WM_DPICHANGED = 0x0112, 0x02E0
WM_STYLECHANGING, WM_NCCALCSIZE, WM_NCLBUTTONDOWN, HTCAPTION = 0x007C, 0x0083, 0x00A1, 2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 1, 2, 4, 16, 32
GWL_STYLE, WS_OVERLAPPEDWINDOW, WS_POPUP = -16, 0x00CF0000, 0x80000000
SC_SIZE, SC_MOVE, SC_MAXIMIZE, SC_RESTORE = 0xF000, 0xF010, 0xF030, 0xF120
WM_REFIT = 0x8000 + 391  # Private WM_APP message, after the native resize finishes.
_LOW_MEMORY_DELAY_MS = 8000


def _monitor(hwnd, suggested=None):
    info = _MonitorInfo(c.sizeof(_MonitorInfo))
    nearest = (
        _user.MonitorFromRect(c.byref(suggested), 2)
        if suggested is not None
        else _user.MonitorFromWindow(hwnd, 2)
    )
    if not _user.GetMonitorInfoW(nearest, c.byref(info)):
        raise c.WinError(c.get_last_error())
    return info


def _max_bounds(limits, screen, fullscreen):
    # MINMAXINFO takes monitor-relative offsets, unlike SetWindowPos. This
    # matters for left/top taskbars as well as monitors with negative origins.
    box = screen.bounds if fullscreen else screen.work
    width, height = box.right - box.left, box.bottom - box.top
    limits.position = POINT(box.left - screen.bounds.left, box.top - screen.bounds.top)
    limits.size = POINT(width, height)
    # High DPI can make the preferred minimum larger than this display.
    limits.minimum.x = min(limits.minimum.x, width)
    limits.minimum.y = min(limits.minimum.y, height)


def _inset_maximized(rect, box):
    # The shell may extend a sizable HWND outside the monitor by its invisible
    # resize margins. Keep those margins out of the visible WebView, without
    # assuming a particular border thickness, DPI or taskbar location.
    if (rect.left <= box.left and rect.top <= box.top and
            rect.right >= box.right and rect.bottom >= box.bottom):
        rect.left, rect.top = box.left, box.top
        rect.right, rect.bottom = box.right, box.bottom


def _frame_style(style, full):
    return style & ~WS_OVERLAPPEDWINDOW if full else (style & ~WS_POPUP) | WS_OVERLAPPEDWINDOW


class WindowController:
    def __init__(self, window):
        self._window = window
        self._hwnd = None
        self._layout_paused = False
        self._shelved = False
        self._webview_visible = True
        self._memory_timer = None
        self._memory_low = False
        self._pure_listening = False
        self.on_settings_change = None
        self.on_open_files = None
        self._handoff = None
        self._mode = "normal"
        self._full = self._return_max = self._pending = False
        self._callback = _proc(self._dispatch)  # Keep alive until WM_NCDESTROY.
        window.events.before_show += self._attach

    def _attach(self):
        # pywebview fires before_show synchronously on the WinForms STA.
        from System.Windows.Forms import FormStartPosition, Timer

        window = self._window
        form = window.native
        self._hwnd = form.Handle.ToInt64()
        if not _controls.SetWindowSubclass(self._hwnd, self._callback, 1, 0):
            raise RuntimeError("无法设置原生窗口工作区")
        self._fullscreen_frame(False)
        # Recalculate the client rectangle even if the initial dimensions
        # already match. Keep WS_CAPTION and WS_THICKFRAME for Windows Snap.
        flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
        if not _user.SetWindowPos(self._hwnd, None, 0, 0, 0, 0, flags):
            raise c.WinError(c.get_last_error())
        form.StartPosition = FormStartPosition.Manual
        self._layout(form._scale)
        # All WebView2 access stays on the owner STA, even after the form is
        # hidden to the tray. The mini player has its own WebView and lifetime.
        timer = self._memory_timer = Timer()
        timer.Interval = _LOW_MEMORY_DELAY_MS
        timer.Tick += self._memory_tick
        if self.on_open_files:
            try:
                self._handoff = FileHandoff(self._hwnd, self.on_open_files)
            except OSError:
                _log.exception("Registering Explorer file handoff")

    def _layout(self, scale, suggested=None):
        from System.Drawing import Size

        window = self._window
        form = window.native
        work = _monitor(self._hwnd, suggested).work
        w, h = work.right - work.left, work.bottom - work.top
        form.MinimumSize = Size(
            min(w, round(window.min_size[0] * scale)), min(h, round(window.min_size[1] * scale))
        )
        if suggested is None:
            width = min(w, round(window.initial_width * scale))
            height = min(h, round(window.initial_height * scale))
            form.SetBounds(work.left + (w - width) // 2, work.top + (h - height) // 2, width, height)
        elif not (_user.IsZoomed(self._hwnd) or _user.IsIconic(self._hwnd)):
            # Windows suggests a new physical rectangle when crossing DPI
            # boundaries. In an expanded mode the monitor owns the dimensions.
            width = min(w, suggested.right - suggested.left)
            height = min(h, suggested.bottom - suggested.top)
            form.SetBounds(suggested.left, suggested.top, width, height)

    def status(self):
        # The frequent audio status poll must never block on the UI thread.
        mode, hwnd = self._mode, self._hwnd
        minimized = bool(hwnd and _user.IsIconic(hwnd))
        hidden = not hwnd or not _user.IsWindowVisible(hwnd)
        return {
            "maximized": mode == "maximized",
            "fullscreen": mode == "fullscreen",
            "minimized": minimized,
            "hidden": hidden,
            "foreground": not hidden and not minimized and _user.GetForegroundWindow() == hwnd,
        }

    def _dispose_memory_timer(self):
        timer, self._memory_timer = self._memory_timer, None
        if timer is not None:
            timer.Dispose()

    def _show_content(self, visible):
        if self._webview_visible == visible:
            return
        try:
            self._window.native.webview.Visible = visible
            self._webview_visible = visible
        except Exception:  # noqa: BLE001 - WinForms exceptions cannot cross the Win32 callback.
            _log.debug("WebView2 visibility unavailable", exc_info=True)

    def _window_activity(self, hwnd, *, before):
        iconic = bool(_user.IsIconic(hwnd))
        # A docked WebView otherwise shrinks to 0x0 while iconic. On restore
        # Chromium can present the bare document colour before rerasterizing
        # the page. Keep the last viewport until the form has its real bounds.
        if before and iconic and not self._layout_paused:
            self._window.native.SuspendLayout()
            self._layout_paused = True
        elif not before and not iconic and self._layout_paused:
            self._layout_paused = False
            self._window.native.ResumeLayout(True)

        shelved = iconic or not _user.IsWindowVisible(hwnd)
        if self._shelved == shelved:
            return
        self._shelved = shelved
        self._update_memory()
        if not shelved:
            self._show_content(True)
        # A retained viewport doesn't receive visibilitychange on minimize.
        # Wake before the restore paints, without waiting on JS from the STA.
        core = self._window.native.webview.CoreWebView2
        if core is not None:
            core.PostWebMessageAsString("otora:hidden" if shelved else "otora:visible")

    def _memory_tick(self, sender, event):
        if self._memory_timer is not None and sender.Enabled:
            self._update_memory(elapsed=True)

    def listening_mode(self, enabled):
        """Apply WebView's memory policy on the WinForms owner thread."""
        from System import Action

        def update():
            self._pure_listening = enabled
            self._update_memory()

        try:
            self._window.native.BeginInvoke(Action(update))
        except Exception:  # The window may already be closing.
            _log.debug("Cannot update WebView memory policy", exc_info=True)

    def _update_memory(self, *, elapsed=False):
        timer = self._memory_timer
        if timer is None:
            return
        shelved = bool(_user.IsIconic(self._hwnd) or not _user.IsWindowVisible(self._hwnd))
        # A visible low-memory view still needs the normal minimization grace
        # period before we detach its compositor surface.
        if shelved and not elapsed and self._webview_visible:
            if not timer.Enabled:
                timer.Start()
            return
        # Only hide the child after the grace period. Its dock layout stays
        # suspended, so showing it again won't rebuild a zero-sized viewport.
        if shelved:
            self._show_content(False)
        low = shelved or self._pure_listening
        if low == self._memory_low:
            if timer.Enabled:
                timer.Stop()
            return
        try:
            # A low memory hint keeps JS timers, downloads and transport alive.
            # If the SDK is still initializing, leave the timer armed to retry.
            core = self._window.native.webview.CoreWebView2
            if core is None:
                if not timer.Enabled:
                    timer.Start()
                return
            from Microsoft.Web.WebView2.Core import (
                CoreWebView2MemoryUsageTargetLevel as Level,
            )

            core.MemoryUsageTargetLevel = Level.Low if low else Level.Normal
            self._memory_low = low
            timer.Stop()
        except Exception:  # noqa: BLE001 - the installed WebView2 runtime can raise COM exceptions.
            # Older installed runtimes can lack this optional SDK interface.
            _log.debug("WebView2 memory target unavailable", exc_info=True)
            self._dispose_memory_timer()

    def _record(self, zoomed=None):
        if _user.IsIconic(self._hwnd):
            return  # Preserve the mode the shell will restore.
        if zoomed is None:
            zoomed = _user.IsZoomed(self._hwnd)
        mode = "fullscreen" if self._full else "maximized" if zoomed else "normal"
        if mode == self._mode:
            return
        self._mode = mode
        # DWMWA_WINDOW_CORNER_PREFERENCE. Windows 10 ignores this attribute.
        corners = c.c_int(0 if mode == "normal" else 1)
        _dwm.DwmSetWindowAttribute(self._hwnd, 33, c.byref(corners), c.sizeof(corners))

    def _fullscreen_frame(self, full):
        # Windows constrains an overlapped maximized frame to the work area.
        # Drop just its frame for F11, preserving HWND and restore placement.
        hwnd = self._hwnd
        style = _user.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
        previous, self._full = self._full, full
        c.set_last_error(0)
        if not _user.SetWindowLongW(hwnd, GWL_STYLE, _frame_style(style, full)) and c.get_last_error():
            self._full = previous
            raise c.WinError(c.get_last_error())

    def _fit(self):
        hwnd = self._hwnd
        if _user.IsIconic(hwnd) or not _user.IsZoomed(hwnd):
            return
        info = _monitor(hwnd)
        box = info.bounds if self._full else info.work
        current, origin = RECT(), POINT()
        if (_user.GetClientRect(hwnd, c.byref(current)) and _user.ClientToScreen(hwnd, c.byref(origin))
                and (origin.x, origin.y, current.right, current.bottom) ==
                (box.left, box.top, box.right - box.left, box.bottom - box.top)):
            return
        flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
        if not _user.SetWindowPos(
            hwnd, None, box.left, box.top, box.right - box.left, box.bottom - box.top, flags
        ):
            raise c.WinError(c.get_last_error())

    def _dispatch(self, hwnd, msg, wp, lp, subclass, ref):
        if self._handoff:
            if msg == WM_COPYDATA:
                try:
                    return int(self._handoff.receive(lp))
                except Exception:  # noqa: BLE001 - never propagate an error from the window procedure.
                    _log.exception("Receiving Explorer file handoff")
                    return 0
            if msg == WM_REVEAL_FILES:
                # The tray hides the managed form. Show it on its owner STA
                # before restoring the HWND, or the WebView can stay hidden.
                try:
                    form = self._window.native
                    if not form.Visible:
                        form.Show()
                except Exception:  # noqa: BLE001 - never propagate across the window procedure.
                    _log.exception("Showing player from Explorer")
                # SW_RESTORE only when iconic, so a maximized form stays maximized.
                _user.ShowWindow(hwnd, 9 if _user.IsIconic(hwnd) else 5)
                _user.SetForegroundWindow(hwnd)
                return 0
            if msg == WM_NCDESTROY:
                self._handoff.close()
                self._handoff = None
        if msg == WM_SHOWWINDOW and not wp:
            # A tray hide removes the form itself. Hide the child first:
            # after that WinForms reports Visible=False without notifying
            # WebView2. Taskbar minimization keeps the form visible.
            self._show_content(False)
        if msg in (WM_WINDOWPOSCHANGING, WM_WINDOWPOSCHANGED):
            try:
                self._window_activity(hwnd, before=True)
            except Exception:  # noqa: BLE001 - never propagate across the window procedure.
                _log.debug("Preparing WebView2 visibility change", exc_info=True)
        if msg == WM_STYLECHANGING and c.c_int(wp).value == GWL_STYLE and lp:
            # WinForms may reapply its borderless CreateParams when shown.
            styles = (DWORD * 2).from_address(lp)  # STYLESTRUCT { old, new }
            styles[1] = _frame_style(styles[1], self._full)
        if msg == WM_NCCALCSIZE:
            # The first RECT is the proposed window in both message variants.
            if lp and wp and _user.IsZoomed(hwnd) and not _user.IsIconic(hwnd):
                try:
                    rect = RECT.from_address(lp)
                    screen = _monitor(hwnd, rect)
                    _inset_maximized(rect, screen.bounds if self._full else screen.work)
                except OSError:
                    _log.exception("Measuring maximized client area")
            return 0
        if msg == WM_NCDESTROY:
            _controls.RemoveWindowSubclass(hwnd, self._callback, subclass)
        if msg == WM_SYSCOMMAND and self._full:
            cmd = wp & 0xFFF0
            if cmd in (SC_SIZE, SC_MOVE, SC_MAXIMIZE) or (
                cmd == SC_RESTORE and not _user.IsIconic(hwnd)
            ):
                return 0
        result = _controls.DefSubclassProc(hwnd, msg, wp, lp)
        # Let WinForms populate MINMAXINFO first, including the minimum size.
        try:
            if msg == WM_NCDESTROY:
                self._hwnd = None
                self._dispose_memory_timer()
            elif msg in (WM_SIZE, WM_WINDOWPOSCHANGED):
                # Includes ShowWindow from the tray, even without a resize.
                self._window_activity(hwnd, before=False)
            if msg == WM_GETMINMAXINFO and lp:
                _max_bounds(_MinMaxInfo.from_address(lp), _monitor(hwnd), self._full)
            elif msg == WM_REFIT:
                try:
                    self._fit()
                finally:
                    self._pending = False
            elif msg in (WM_SIZE, WM_MOVE, WM_SETTINGCHANGE, WM_DISPLAYCHANGE, WM_DPICHANGED):
                if msg == WM_SIZE:
                    self._record()
                elif msg == WM_SETTINGCHANGE and self.on_settings_change:
                    self.on_settings_change()
                elif msg == WM_DPICHANGED and lp:
                    self._layout((wp & 0xFFFF) / 96, RECT.from_address(lp))
                if self._mode != "normal" and not self._pending:
                    self._pending = bool(_user.PostMessageW(hwnd, WM_REFIT, 0, 0))
        except Exception:  # noqa: BLE001 - exceptions cannot cross the Win32 callback boundary.
            _log.exception("Updating native window bounds")
        return result

    def _begin_drag(self):
        # A delayed WebView event must never start a move after button-up.
        hwnd = self._hwnd
        primary = 2 if _user.GetSystemMetrics(23) else 1  # SM_SWAPBUTTON
        if self._full or _user.IsIconic(hwnd) or not (_user.GetAsyncKeyState(primary) & 0x8000):
            return
        point = POINT()
        if not _user.GetCursorPos(c.byref(point)):
            return
        # WM_NCLBUTTONDOWN takes signed physical screen coordinates, including
        # negative origins on displays to the left or above the primary one.
        location = (point.x & 0xFFFF) | ((point.y & 0xFFFF) << 16)
        _user.ReleaseCapture()
        _user.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, location)

    def action(self, name):
        from System import Action
        from System.Windows.Forms import FormWindowState as State

        form = self._window.native
        if name == "drag":
            # Run the modal OS move loop on the owner thread, not the bridge.
            form.BeginInvoke(Action(self._begin_drag))
            return self.status()
        result = {}

        def apply():
            hwnd = self._hwnd
            # A hidden form queues the desired state until it becomes visible.
            zoomed = form.WindowState == State.Maximized
            if name == "minimize":
                form.WindowState = State.Minimized
            elif name == "maximize" and not self._full:
                form.WindowState = State.Normal if zoomed else State.Maximized
            elif name == "fullscreen" and not self._full:
                self._return_max = zoomed
                self._fullscreen_frame(True)
                if not self._return_max:
                    form.WindowState = State.Maximized
            elif name in ("fullscreen", "exitFullscreen") and self._full:
                self._fullscreen_frame(False)
                if not self._return_max:
                    form.WindowState = State.Normal
            elif (
                len(name) == 5
                and name.startswith("size")
                and name[4] in "12345678"
                and self._mode == "normal"
            ):
                _user.ReleaseCapture()
                _user.PostMessageW(hwnd, WM_SYSCOMMAND, SC_SIZE + int(name[-1]), 0)
            if form.WindowState != State.Minimized:
                self._record(form.WindowState == State.Maximized)
            self._fit()
            result.update(self.status())

        if form.InvokeRequired:
            form.Invoke(Action(apply))
        else:
            apply()
        return result
