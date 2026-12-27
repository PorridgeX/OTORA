"""Window geometry regressions without opening or moving a real window."""

import sys
import unittest
from unittest.mock import patch
from ctypes.wintypes import POINT, RECT

if sys.platform == "win32":
    from resonance.window import (
        HTCAPTION, WM_NCLBUTTONDOWN, WindowController, _inset_maximized, _max_bounds, _MinMaxInfo, _MonitorInfo
    )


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
