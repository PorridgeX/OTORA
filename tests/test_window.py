"""Window geometry regressions without opening or moving a real window."""

import sys
import unittest
from ctypes.wintypes import POINT, RECT
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

if sys.platform == "win32":
    from resonance.window import (
        HTCAPTION,
        WM_COPYDATA,
        WM_NCDESTROY,
        WM_NCLBUTTONDOWN,
        WM_REVEAL_FILES,
        WM_SHOWWINDOW,
        WM_SIZE,
        WM_WINDOWPOSCHANGED,
        WM_WINDOWPOSCHANGING,
        WindowController,
        _inset_maximized,
        _max_bounds,
        _MinMaxInfo,
        _MonitorInfo,
    )


@unittest.skipUnless(sys.platform == "win32", "Win32 main-window visibility")
class WindowMemoryTests(unittest.TestCase):
    def setUp(self):
        self.user = self.enterContext(patch("resonance.window._user"))
        self.controls = self.enterContext(patch("resonance.window._controls"))
        self.user.IsIconic.return_value = False
        self.user.IsWindowVisible.return_value = True
        self.user.GetForegroundWindow.return_value = 123
        sdk = SimpleNamespace(CoreWebView2MemoryUsageTargetLevel=SimpleNamespace(Low="low", Normal="normal"))
        self.enterContext(patch.dict(sys.modules, {"Microsoft.Web.WebView2.Core": sdk}))
        self.window = MagicMock()
        self.webview = self.window.native.webview
        self.webview.Visible = True
        self.core = self.webview.CoreWebView2 = SimpleNamespace(
            MemoryUsageTargetLevel="normal", PostWebMessageAsString=MagicMock()
        )
        self.controller = WindowController(self.window)
        self.controller._hwnd = 123
        self.timer = self.controller._memory_timer = MagicMock(Enabled=False)
        self.timer.Start.side_effect = lambda: setattr(self.timer, "Enabled", True)
        self.timer.Stop.side_effect = lambda: setattr(self.timer, "Enabled", False)
        self.controller._record = MagicMock()

    def dispatch(self, msg):
        self.controller._dispatch(123, msg, 0, 0, 1, 0)

    def tick(self):
        self.controller._memory_tick(self.timer, None)

    def test_handoff_acknowledges_then_reveals_on_owner_thread(self):
        receiver = self.controller._handoff = MagicMock()
        receiver.receive.return_value = True
        self.assertEqual(self.controller._dispatch(123, WM_COPYDATA, 0, 456, 1, 0), 1)
        receiver.receive.assert_called_once_with(456)
        self.user.ShowWindow.assert_not_called()
        self.window.native.Visible = False
        self.dispatch(WM_REVEAL_FILES)
        self.window.native.Show.assert_called_once()
        self.window.native.Visible = True
        self.user.ShowWindow.assert_called_once_with(123, 5)
        self.user.IsIconic.return_value = True
        self.dispatch(WM_REVEAL_FILES)
        self.user.ShowWindow.assert_called_with(123, 9)
        self.user.SetForegroundWindow.assert_called_with(123)
        self.dispatch(WM_NCDESTROY)
        receiver.close.assert_called_once()
        self.assertIsNone(self.controller._handoff)

    def test_audio_poll_only_reads_window_state_and_never_changes_memory(self):
        self.controller._mode = "fullscreen"
        self.assertEqual(self.controller.status(), {
            "maximized": False, "fullscreen": True, "foreground": True, "minimized": False, "hidden": False,
        })
        self.user.GetForegroundWindow.return_value = 456
        self.assertFalse(self.controller.status()["foreground"])
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.timer.Start.assert_not_called()
        self.user.GetForegroundWindow.return_value = 123
        self.user.IsIconic.return_value = True
        self.assertTrue(self.controller.status()["minimized"])
        self.assertFalse(self.controller.status()["foreground"])
        self.user.IsWindowVisible.return_value = False
        self.assertTrue(self.controller.status()["hidden"])
        self.assertTrue(self.controller.status()["fullscreen"])
        self.timer.Start.assert_not_called()
        self.window.native.Invoke.assert_not_called()

    def test_pure_mode_keeps_content_visible_and_restores_without_changing_mode(self):
        self.enterContext(patch.dict(sys.modules, {"System": SimpleNamespace(Action=lambda f: f)}))
        self.window.native.BeginInvoke.side_effect = lambda fn: fn()
        self.controller.listening_mode(True)
        self.assertEqual(self.core.MemoryUsageTargetLevel, "low")
        self.assertTrue(self.webview.Visible)
        self.user.IsIconic.return_value = True
        self.dispatch(WM_SIZE)
        self.assertTrue(self.webview.Visible)
        self.tick()
        self.assertFalse(self.webview.Visible)
        self.user.IsIconic.return_value = False
        self.dispatch(WM_SIZE)
        self.assertTrue(self.webview.Visible)
        self.assertEqual(self.core.MemoryUsageTargetLevel, "low")
        self.controller.listening_mode(False)
        self.assertEqual(self.core.MemoryUsageTargetLevel, "normal")

    def test_minimize_grace_period_and_immediate_restore(self):
        self.user.IsIconic.return_value = True
        self.dispatch(WM_WINDOWPOSCHANGING)
        self.dispatch(WM_SIZE)
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.assertIs(self.webview.Visible, True)
        self.window.native.SuspendLayout.assert_called_once()
        self.window.native.ResumeLayout.assert_not_called()
        self.core.PostWebMessageAsString.assert_called_once_with("otora:hidden")
        self.timer.Start.assert_called_once()
        self.assertEqual(self.core.MemoryUsageTargetLevel, "normal")
        self.user.IsIconic.return_value = False
        self.dispatch(WM_WINDOWPOSCHANGING)
        self.window.native.ResumeLayout.assert_not_called()
        self.core.PostWebMessageAsString.assert_called_with("otora:visible")
        self.dispatch(WM_SIZE)
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.window.native.ResumeLayout.assert_called_once_with(True)
        self.assertEqual(self.core.PostWebMessageAsString.call_count, 2)
        self.assertIs(self.webview.Visible, True)
        self.assertFalse(self.timer.Enabled)
        self.tick()
        self.assertEqual(self.core.MemoryUsageTargetLevel, "normal")
        self.user.IsIconic.return_value = True
        self.dispatch(WM_SIZE)
        self.tick()
        self.assertEqual(self.core.MemoryUsageTargetLevel, "low")
        self.assertIs(self.webview.Visible, False)
        self.assertFalse(self.timer.Enabled)
        self.user.IsIconic.return_value = False
        self.dispatch(WM_SIZE)
        self.assertIs(self.webview.Visible, True)
        self.assertEqual(self.core.MemoryUsageTargetLevel, "normal")

    def test_restore_wakes_webview_before_native_resize(self):
        # Even without WM_WINDOWPOSCHANGING, hold the dock layout through
        # the native bounds change. A duplicate event must not pause twice.
        self.user.IsIconic.return_value = True
        order = []
        self.controls.DefSubclassProc.side_effect = lambda *_: order.append(
            (self.controller._layout_paused, self.core.MemoryUsageTargetLevel)
        )
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.tick()
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.user.IsIconic.return_value = False
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.assertEqual(order, [(True, "normal"), (True, "low"), (True, "normal")])
        self.window.native.SuspendLayout.assert_called_once()
        self.window.native.ResumeLayout.assert_called_once_with(True)
        self.assertFalse(self.controller._layout_paused)

    def test_tray_without_resize_retries_initializing_webview(self):
        self.dispatch(WM_SHOWWINDOW)
        self.assertIs(self.webview.Visible, False)
        self.user.IsWindowVisible.return_value = False
        self.webview.CoreWebView2 = None
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.tick()
        self.assertTrue(self.timer.Enabled)
        self.webview.CoreWebView2 = self.core
        self.tick()
        self.assertEqual(self.core.MemoryUsageTargetLevel, "low")
        self.user.IsWindowVisible.return_value = True
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.window.native.SuspendLayout.assert_not_called()
        self.core.PostWebMessageAsString.assert_called_once_with("otora:visible")
        self.assertIs(self.webview.Visible, True)
        self.assertEqual(self.core.MemoryUsageTargetLevel, "normal")

    def test_missing_sdk_and_shutdown_disarm_timer(self):
        self.user.IsIconic.return_value = True
        self.dispatch(WM_SIZE)
        self.webview.CoreWebView2 = object()  # No memory target property.
        self.tick()
        self.timer.Dispose.assert_called_once()
        self.webview.CoreWebView2 = self.core
        self.user.IsIconic.return_value = False
        self.dispatch(WM_WINDOWPOSCHANGED)
        self.assertIs(self.webview.Visible, True)
        self.dispatch(WM_NCDESTROY)
        self.timer.Dispose.assert_called_once()
        self.assertTrue(self.controller.status()["hidden"])
        self.assertFalse(self.controller.status()["foreground"])

    def test_destroy_cancels_pending_timer(self):
        self.user.IsIconic.return_value = True
        self.dispatch(WM_SIZE)
        self.dispatch(WM_NCDESTROY)
        self.tick()
        self.timer.Dispose.assert_called_once()
        self.assertEqual(self.core.MemoryUsageTargetLevel, "normal")


@unittest.skipUnless(sys.platform == "win32", "Win32 window geometry")
class WindowGeometryTests(unittest.TestCase):
    def test_invisible_borders_do_not_clip_the_client_on_scaled_monitors(self):
        work = RECT(-2560, -140, 0, 1260)
        for border in (0, 7, 12, 16):
            rect = RECT(-2560 - border, -140 - border, border, 1260 + border)
            _inset_maximized(rect, work)
            self.assertEqual(bytes(rect), bytes(work))
        half = RECT(-2560, -140, -1280, 1260)
        _inset_maximized(half, work)
        self.assertEqual(half.right, -1280)

    @patch("resonance.window._user")
    def test_drag_handoff_uses_physical_cursor_and_requires_held_button(self, user):
        controller = WindowController.__new__(WindowController)
        controller._hwnd = 42
        user.IsIconic.return_value = False
        user.GetSystemMetrics.return_value = 0

        def cursor(out):
            out._obj.x, out._obj.y = -1031, -56
            return True

        user.GetCursorPos.side_effect = cursor
        for full, held in ((True, True), (False, False)):
            controller._full = full
            user.GetAsyncKeyState.return_value = -32768 if held else 0
            controller._begin_drag()
        user.ReleaseCapture.assert_not_called()
        user.SendMessageW.assert_not_called()
        user.GetAsyncKeyState.return_value = -32768
        controller._begin_drag()
        user.ReleaseCapture.assert_called_once_with()
        user.SendMessageW.assert_called_once_with(42, WM_NCLBUTTONDOWN, HTCAPTION, 0xFFC8FBF9)

    def test_work_area_on_offset_displays(self):
        for left, top, right, bottom in ((58, 0, 0, 0), (0, 44, 0, 0), (0, 0, 68, 0), (0, 0, 0, 50)):
            with self.subTest(insets=(left, top, right, bottom)):
                monitor = _MonitorInfo()
                monitor.bounds = RECT(-2560, -180, 0, 1260)
                monitor.work = RECT(-2560 + left, -180 + top, -right, 1260 - bottom)
                limits = _MinMaxInfo(minimum=POINT(1175, 775))
                _max_bounds(limits, monitor, False)
                self.assertEqual((limits.position.x, limits.position.y), (left, top))
                self.assertEqual(
                    (limits.size.x, limits.size.y), (2560 - left - right, 1440 - top - bottom)
                )
                self.assertEqual((limits.minimum.x, limits.minimum.y), (1175, 775))
                _max_bounds(limits, monitor, True)
                self.assertEqual((limits.position.x, limits.position.y), (0, 0))
                self.assertEqual((limits.size.x, limits.size.y), (2560, 1440))

    def test_small_high_dpi_display_fits_the_work_area(self):
        monitor = _MonitorInfo(bounds=RECT(1920, 120, 3200, 840), work=RECT(1920, 120, 3200, 792))
        limits = _MinMaxInfo(minimum=POINT(1410, 930))
        _max_bounds(limits, monitor, False)
        self.assertEqual((limits.size.x, limits.size.y), (1280, 672))
        self.assertEqual((limits.minimum.x, limits.minimum.y), (1280, 672))
