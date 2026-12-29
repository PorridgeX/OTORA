"""Floating strip tests. All WinForms, WebView and Win32 calls are fakes."""

import json
import os
import sys
import unittest
from contextlib import nullcontext
from ctypes.wintypes import RECT
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from resonance.mini import MiniPlayer, _bounds


class _Event(list):
    fired = False

    def is_set(self):
        return self.fired

    def __iadd__(self, handler):
        self.append(handler)
        return self

    def __isub__(self, handler):
        self.remove(handler)
        return self

    def fire(self, *args):
        for handler in list(self):
            handler(*args)
        self.fired = True


class _Timer:
    def __init__(self):
        self.Tick = _Event()
        self.running = False
        self.disposed = False

    def Start(self):
        self.running = True

    def Stop(self):
        self.running = False

    def Dispose(self):
        self.disposed = True

    def tick(self):
        self.Tick.fire(self, None)


class MiniTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.home / "mini.json"
        self.api = SimpleNamespace(_player=SimpleNamespace(settings={"motion": False}))
        self.reveal = Mock()
        self.main = SimpleNamespace(native=Mock(InvokeRequired=True),
                                    events=SimpleNamespace(loaded=_Event(), closing=_Event()))
        self.main.native.Handle.ToInt64.return_value = 101
        self.main.native.Invoke.side_effect = lambda fn: fn()
        self.form = Mock(_scale=1, IsDisposed=False, FormClosing=_Event(), Region=None)
        self.form.Handle.ToInt64.return_value = 202
        self.form.BeginInvoke.side_effect = lambda fn: fn()

        def set_bounds(x, y, width, height):
            self.form.Left, self.form.Top = x, y
            self.form.Width, self.form.Height = width, height

        self.form.SetBounds.side_effect = set_bounds
        self.create = Mock(return_value=SimpleNamespace(native=self.form))
        self.screen = SimpleNamespace(work=RECT(-1920, 0, 0, 1040))
        self.user = Mock()
        self.user.GetWindowLongW.return_value = 0x40002  # app window and an unrelated bit

        def set_style(hwnd, index, style):
            previous = self.user.GetWindowLongW.return_value
            self.user.GetWindowLongW.return_value = style
            return previous

        self.user.SetWindowLongW.side_effect = set_style
        self.round_rect = self.enterContext(patch("resonance.mini._rounded_region", side_effect=lambda *a: a))
        self.user.GetClassLongW.return_value = 8
        self.enterContext(patch.dict(sys.modules, {
            "webview": SimpleNamespace(create_window=self.create),
            "System": SimpleNamespace(Action=lambda fn: fn),
            "System.Windows.Forms": SimpleNamespace(
                FormStartPosition=SimpleNamespace(Manual=1), CloseReason=SimpleNamespace(UserClosing=3), Timer=_Timer,
            ),
            "resonance.window": SimpleNamespace(
                _monitor=lambda *args: self.screen, _user=self.user, WM_NCLBUTTONDOWN=161, HTCAPTION=2
            ),
        }))
        self.enterContext(patch("ctypes.set_last_error", create=True))

    def controller(self, **options):
        return MiniPlayer(self.api, self.home, self.main, self.home / "mini.html", self.reveal, **options)

    def test_independent_window_and_shared_bridge(self):
        strip = self.controller()
        self.main.events.loaded.fire()
        self.assertFalse(strip.action({})["visible"])
        self.create.assert_not_called()
        self.assertTrue(strip.action({"action": "toggle"})["visible"])
        params = self.create.call_args.kwargs
        self.assertIs(params["js_api"], self.api)
        self.assertTrue(params["hidden"] and params["frameless"])
        self.assertFalse(params["focus"] or params["easy_drag"] or params["shadow"])
        self.assertEqual((params["width"], params["height"]), (460, 78))
        self.assertEqual(self.form.Height, 78)
        self.assertEqual(params["background_color"], "#17191b")
        self.assertIsNone(self.form.Region)
        self.assertTrue(self.form.TopMost)
        self.main.native.Visible = False
        self.assertTrue(strip.action({"action": "restore"})["visible"])
        self.main.native.Show.assert_called_once()
        self.reveal.assert_called_once_with(101)
        self.assertFalse(strip.action({"action": "toggle"})["visible"])
        self.form.Hide.assert_called_once()
        strip.action({"action": "show"})
        self.create.assert_called_once()
        self.assertEqual(self.form.Show.call_count, 2)
        self.assertIn('miniShown', self.form.webview.CoreWebView2.ExecuteScriptAsync.call_args.args[0])
        self.main.native.SetBounds.assert_not_called()
        self.main.native.Hide.assert_not_called()
        self.main.native.Close.assert_not_called()

    def test_tray_lifecycle_and_bridge_isolation(self):
        # Import the real entrypoint only after replacing every OS and player
        # dependency. The two WebViews use one bridge and distinct handles.
        api = Mock(_tray=None)
        api._player.settings = {"motion": False}
        tray, commands, win32 = Mock(), {}, Mock()
        theme = Mock(return_value=(0, 4))
        win32.user32.SystemParametersInfoW.return_value = False
        win32.user32.IsIconic.return_value = False
        self.create.side_effect = [self.main, SimpleNamespace(native=self.form)]
        self.main.events.shown, self.main.events.closed = _Event(), _Event()
        self.enterContext(patch.dict(os.environ))
        self.enterContext(patch("ctypes.windll", win32, create=True))
        self.enterContext(patch("logging.basicConfig"))
        self.enterContext(patch.dict(sys.modules, {
            "resonance.api": SimpleNamespace(ROOT=self.home, DesktopAPI=Mock(return_value=api)),
            "pystray": SimpleNamespace(Menu=Mock(), Icon=Mock(return_value=tray),
                                       MenuItem=lambda name, run, **kw: commands.update({name: run})),
            "PIL": SimpleNamespace(Image=Mock()),
            "winreg": SimpleNamespace(
                HKEY_CURRENT_USER=0, OpenKey=lambda *_: nullcontext(), QueryValueEx=theme,
            ),
        }))
        sys.modules.pop("otoraw", None)
        import otoraw

        self.assertIn(otoraw.TITLE, ("OTORA", "OTORA · 开发版"))
        win32.kernel32.GetLastError.side_effect = (0, 183)
        self.assertTrue(otoraw.already_running())
        self.assertEqual(
            [call.args[-1] for call in win32.kernel32.CreateMutexW.call_args_list],
            [rf"Local\{name}Desktop_v1" for name in (otoraw.APP_NAME, otoraw.LEGACY_NAME)],
        )

        def simulate_tray(ready):
            ready(tray)
            self.assertIs(api._tray, tray)
            image_open = sys.modules["PIL"].Image.open
            self.assertEqual(image_open.call_args.args[0].name, "tray-dark.png")
            theme.return_value = (1, 4)
            api._placement.on_settings_change()
            self.assertEqual(image_open.call_args.args[0].name, "tray-light.png")
            self.assertIs(tray.icon, image_open.return_value)
            commands["显示 / 隐藏迷你播放条"]()
            api._mini.action({"action": "settings", "passthrough": True})
            commands["取消迷你条鼠标穿透"]()
            self.assertFalse(api._mini.status()["passthrough"])
            commands["打开 OTORA"]()
            handle = win32.user32.SetForegroundWindow.call_args.args[0]
            self.assertEqual(handle.value, 101)
            self.main.events.closing.fire()
            self.main.events.closed.fire()
            commands["显示 / 隐藏迷你播放条"]()
            self.form.Show.assert_called_once()

        def simulate_start(callback, **kwargs):
            self.assertIsNone(callback)
            tray.run.assert_not_called()
            self.main.events.shown.fire()

        tray.run.side_effect = simulate_tray
        otoraw.webview.start, otoraw.webview.settings = simulate_start, {}
        otoraw.launch(profile=self.home)
        self.assertEqual([c.kwargs["js_api"] for c in self.create.call_args_list], [api, api])
        self.form.Close.assert_called_once()
        self.main.native.Close.assert_not_called()
        api._player.close.assert_called_once()
        tray.stop.assert_called_once()
        self.assertIsNone(api._tray)
        self.assertIsNone(api._placement.on_settings_change)

        # A very fast exit before pystray finishes setup must not leave a
        # running, hidden tray thread or recreate the secondary window.
        tray.run.side_effect = lambda ready: ready(tray)
        self.main.events.shown.fire()
        self.assertEqual(tray.stop.call_count, 2)
        self.assertEqual(self.create.call_count, 2)

    def test_old_transparency_key_is_ignored_and_removed_on_save(self):
        self.file.write_text('{"transparent":true,"skin":"ambient","opacity":75}')
        strip = self.controller()
        self.assertNotIn("transparent", strip.action({"action": "show"}))
        self.assertEqual(strip.status()["skin"], "ambient")
        self.assertEqual(strip._opacity, .75)
        self.assertNotIn("transparent", json.loads(self.file.read_text()))
        with self.assertRaises(ValueError):
            strip.action({"action": "settings", "transparent": True})

    def test_ambient_shadow_restores_shared_form_class_even_on_show_failure(self):
        strip = self.controller()
        strip.action({"action": "settings", "skin": "ambient"})
        self.form.Show.side_effect = RuntimeError("failed show")
        with self.assertRaises(RuntimeError):
            strip.action({"action": "show"})
        self.user.SetClassLongW.assert_called_with(202, -26, 8)

    def test_ambient_region_tracks_dpi_size_hover_and_skin_changes(self):
        self.form._scale = 1.75
        strip = self.controller()
        strip.action({"action": "settings", "skin": "ambient", "height": 94})
        strip.action({"action": "show"})
        self.assertEqual(self.form.Region, (805, 164, 28))
        changes = self.user.SetClassLongW.call_args_list
        self.assertEqual([call.args for call in changes], [(202, -26, 0x20008), (202, -26, 8)])
        strip.action({"action": "settings", "opacity": 70})
        self.round_rect.assert_called_once()
        strip.action({"action": "expand", "expanded": True})
        self.assertEqual(self.form.Region, (805, 238, 28))
        strip.action({"action": "settings", "width": 360})
        self.assertEqual(self.form.Region, (630, 238, 28))
        self.form._scale = 1.25
        strip.action({"action": "expand", "expanded": False})
        self.assertEqual(self.form.Region, (450, 118, 20))
        self.user.SetWindowPos.assert_not_called()
        strip.action({"action": "settings", "skin": "classic"})
        self.assertIsNone(self.form.Region)
        self.assertEqual(len(changes), 2)
        self.assertEqual([call.args[-1] for call in self.user.SetWindowPos.call_args_list], [0x97, 0x57])
        strip.action({"action": "settings", "skin": "ambient"})
        self.assertEqual(self.form.Region, (450, 118, 20))
        self.assertEqual([call.args[-1] for call in changes], [0x20008, 8] * 2)
        strip.action({"action": "hide"})
        strip.action({"action": "show"})
        self.assertEqual([call.args[-1] for call in changes], [0x20008, 8] * 3)
        self.create.assert_called_once()

    def test_opacity_cannot_drop_tool_window_or_click_through(self):
        strip = self.controller()
        strip.action({"action": "show"})
        for passthrough in (True, False):
            for opacity in (100, 60, 100):
                strip.action({"action": "settings", "passthrough": passthrough, "opacity": opacity})
                style = self.user.GetWindowLongW.return_value
                self.assertEqual(style & 0x08000080, 0x08000080)
                self.assertFalse(style & 0x40000)
                self.assertIs(bool(style & 0x20), passthrough)
                self.assertIs(bool(style & 0x80000), passthrough or opacity < 100)
                if style & 0x80000:
                    self.user.SetLayeredWindowAttributes.assert_called_with(202, 0, round(255 * opacity / 100), 2)

    def test_passthrough_and_tray_recovery(self):
        strip = self.controller()
        strip.action({"action": "show"})
        strip.action(dict(action="settings", passthrough=True, topmost=False, bilingual=False))
        self.assertFalse(self.form.TopMost)
        hwnd, index, style = self.user.SetWindowLongW.call_args.args
        self.assertEqual((hwnd, index), (202, -20))
        self.assertTrue(style & 0x80000 and style & 0x20 and style & 2)
        self.assertFalse(style & 0x40000)
        strip.action({"action": "drag"})
        self.form.BeginInvoke.assert_not_called()
        self.user.GetWindowLongW.return_value = style
        state = strip.action(dict(action="settings", passthrough=False))
        self.assertFalse(self.user.SetWindowLongW.call_args.args[-1] & 0x20)
        strip.action({"action": "expand", "expanded": True})
        self.assertEqual(state, dict(visible=True, passthrough=False, topmost=False, bilingual=False,
                                     skin="classic", width=460, height=78, opacity=100, expanded=False))
        self.assertEqual(self.controller().status(), dict(state, visible=False))

    def test_drag_uses_only_the_mini_handle_and_saves_physical_coordinates(self):
        strip = self.controller()
        strip.action({"action": "show"})
        self.user.GetSystemMetrics.return_value = 0
        self.user.GetAsyncKeyState.return_value = 0
        strip.action({"action": "drag"})
        self.assertIsNone(strip._drag_timer)
        self.user.GetAsyncKeyState.return_value = -32768

        def move(ptr):
            ptr._obj.x, ptr._obj.y = -712, 65
            return True

        self.user.GetCursorPos.side_effect = move
        strip.action({"action": "expand", "expanded": True})
        strip.action({"action": "drag", "x": 30.0, "y": 15})
        timer = strip._drag_timer
        timer.tick()
        self.form.SetBounds.assert_called_with(-742, 50, 460, 120)
        self.assertTrue(strip.action({"action": "expand", "expanded": False})["expanded"])
        self.user.GetAsyncKeyState.return_value = 0
        timer.tick()
        self.assertTrue(timer.disposed)
        self.assertFalse(strip.status()["expanded"])
        self.form.SetBounds.assert_called_with(-742, 50, 460, 78)
        self.user.SendMessageW.assert_not_called()
        self.main.events.closing.fire()
        self.form.Close.assert_called_once()
        saved = json.loads(self.file.read_text())
        self.assertEqual((saved["x"], saved["y"]), (-742, 50))
        self.assertTrue(saved["visible"])
        reopened = self.controller()
        self.main.events.loaded.fire()
        self.assertTrue(reopened.status()["visible"])
        self.form.SetBounds.assert_called_with(-742, 50, 460, 78)
        event = SimpleNamespace(CloseReason=3, Cancel=False)
        self.form.FormClosing.fire(self.form, event)
        self.assertTrue(event.Cancel)
        self.assertFalse(reopened.status()["visible"])
        self.main.events.loaded.fire()
        self.assertFalse(reopened.status()["visible"])
        self.main.native.Close.assert_not_called()

    def test_drag_across_dpi_rebases_grab_and_passthrough_cancels_timer(self):
        strip = self.controller()
        strip.action(dict(action="show"))
        self.user.GetSystemMetrics.return_value = 1  # swapped primary and secondary
        self.user.GetAsyncKeyState.return_value = -32768

        def move(ptr):
            ptr._obj.x, ptr._obj.y = -900, 300
            return True

        def cross_monitor(x, y, width, height):
            self.form.Left, self.form.Top = x, y
            self.form._scale = 1.75

        self.user.GetCursorPos.side_effect = move
        self.form.SetBounds.side_effect = cross_monitor
        strip.action(dict(action="drag", x=100, y=20))
        timer = strip._drag_timer
        timer.tick()
        self.user.GetAsyncKeyState.assert_called_with(2)
        self.form.SetBounds.assert_called_with(-1075, 265, 805, 136)
        strip.action(dict(action="settings", passthrough=True))
        self.assertTrue(timer.disposed)
        self.assertFalse(timer.Tick)
        self.assertEqual(json.loads(self.file.read_text())["x"], -1075)
        strip.action(dict(action="settings", passthrough=False))
        strip.action(dict(action="drag"))
        timer = strip._drag_timer
        self.main.events.closing.fire()
        self.assertTrue(timer.disposed)

    def test_invalid_settings_and_corrupt_positions(self):
        self.file.write_text('{"topmost": 0, "visible": "yes", "x": 3, "y": null}')
        strip = self.controller()
        self.assertTrue(strip.status()["topmost"])
        for invalid in ({"passthrough": 1}, {"visible": True}, {"bilingual": "false"}, {"x": 5},
                        {"expanded": True}, {"width": 339}, {"width": 921}, {"height": 67},
                        {"height": 137}, {"opacity": 29}, {"opacity": 101}, {"opacity": 88.5},
                        {"skin": "pink"}, {"skin": []}):
            with self.assertRaises(ValueError):
                strip.action(dict(action="settings", **invalid))
        with self.assertRaises(ValueError):
            strip.action(dict(action="expand", expanded=1))
        self.main.events.loaded.fire()
        self.create.assert_not_called()
        self.file.write_text("{")
        self.assertTrue(self.controller().status()["bilingual"])
        self.file.write_text('{"visible": true, "x": -5000, "y": 2000}')
        suppressed = self.controller(auto_restore=False)
        self.main.events.loaded.fire()
        self.assertFalse(suppressed.status()["visible"])

    def test_dpi_and_monitor_limits(self):
        work = RECT(-2560, -220, 0, 1180)
        self.assertEqual(_bounds(work, 1.5, (-4500, 1900)), (-2560, 1063, 690, 117))
        self.assertEqual(_bounds(work, 2, None), (-968, 892, 920, 156))
        self.assertEqual(_bounds(RECT(20, 50, 420, 200), 2, (0, -1)), (20, 50, 400, 150))

    def test_hover_near_bottom_keeps_the_resting_anchor_and_never_persists_expansion(self):
        self.file.write_text('{"x": -500, "y": 962, "expanded": true}')
        strip = self.controller()
        self.assertFalse(strip.action(dict(action="expand", expanded=True))["expanded"])
        strip.action({"action": "show"})
        self.form.SetBounds.assert_called_with(-500, 962, 460, 78)
        before = self.file.read_bytes()
        self.assertTrue(strip.action(dict(action="expand", expanded=True))["expanded"])
        self.form.SetBounds.assert_called_with(-500, 920, 460, 120)
        self.assertEqual(self.file.read_bytes(), before)
        strip.action(dict(action="settings", opacity=72, skin="ambient"))
        self.assertEqual(strip._opacity, .72)
        saved = json.loads(self.file.read_bytes())
        self.assertEqual(saved["y"], 962)
        self.assertNotIn("expanded", saved)
        self.assertFalse(strip.action(dict(action="expand", expanded=False))["expanded"])
        self.form.SetBounds.assert_called_with(-500, 962, 460, 78)
        strip.action(dict(action="expand", expanded=True))
        self.assertFalse(strip.action(dict(action="settings", passthrough=True))["expanded"])
        self.form.SetBounds.assert_called_with(-500, 962, 460, 78)
        self.assertFalse(strip.action(dict(action="expand", expanded=True))["expanded"])

    def test_dimensions_skin_and_opacity_apply_while_open_and_on_restart(self):
        strip = self.controller()
        strip.action(dict(action="settings", width=340, height=68, skin="ambient", opacity=30))
        self.create.assert_not_called()
        strip.action(dict(action="show"))
        self.assertEqual(self.create.call_args.kwargs["width"], 340)
        self.assertEqual(self.create.call_args.kwargs["height"], 68)
        self.assertEqual(strip._opacity, .3)
        anchor = self.form.Left, self.form.Top
        strip.action(dict(action="expand", expanded=True))
        self.form.SetBounds.assert_called_with(*anchor, 340, 110)
        state = strip.action(dict(action="settings", width=920, height=136, opacity=83))
        self.assertTrue(state["expanded"])
        self.form.SetBounds.assert_called_with(-920, 862, 920, 178)
        self.assertEqual(strip._opacity, .83)
        self.main.events.closing.fire()
        restored = self.controller()
        self.main.events.loaded.fire()
        self.assertEqual(restored.status(), dict(state, expanded=False))
        self.assertEqual(restored._opacity, .83)
        self.assertEqual((self.form.Width, self.form.Height), (920, 136))

    def test_wake_observes_visible_state_across_pure_listening_switches(self):
        settings = self.api._player.settings
        settings.update(motion=True, pureListening=True)
        strip = self.controller()
        wakes = []
        notify = self.form.webview.CoreWebView2.ExecuteScriptAsync
        notify.side_effect = lambda script: wakes.append(("miniShown" in script, strip.status()["visible"]))
        strip.action({"action": "show"})
        self.assertIsNone(strip._fade_timer)
        strip.action({"action": "hide"})
        self.form.Hide.assert_called_once()
        settings["pureListening"] = False
        strip.action({"action": "show"})
        fade = strip._fade_timer
        self.assertTrue(fade.running)
        settings["pureListening"] = True
        strip.action({"action": "hide"})
        self.assertTrue(fade.disposed)
        self.assertIsNone(strip._fade_timer)
        self.assertEqual(wakes, [(True, True), (True, True)])
        self.main.events.closing.fire()
        self.assertFalse(json.loads(self.file.read_text())["visible"])

    def test_rapid_hide_reopen_reverses_fade_and_disposes_timers(self):
        self.api._player.settings["motion"] = True
        strip = self.controller()
        strip.action(dict(action="settings", opacity=80))
        clock = self.enterContext(patch("resonance.mini.monotonic", return_value=0))
        strip.action(dict(action="show"))
        self.assertEqual(strip._opacity, 0)
        first = strip._fade_timer
        clock.return_value = .11
        first.tick()
        self.assertAlmostEqual(strip._opacity, .40)
        strip.action(dict(action="hide"))
        second = strip._fade_timer
        self.assertTrue(first.disposed)
        clock.return_value = .19
        second.tick()
        self.assertAlmostEqual(strip._opacity, .20)
        strip.action(dict(action="show"))
        third = strip._fade_timer
        self.assertTrue(second.disposed)
        self.assertAlmostEqual(strip._opacity, .20)
        clock.return_value = .5
        second.tick()  # a late callback from the previous animation
        third.tick()
        self.assertTrue(third.disposed)
        self.form.Hide.assert_not_called()
        self.assertAlmostEqual(strip._opacity, .80)
        strip.action(dict(action="hide"))
        self.form.Hide.assert_not_called()
        clock.return_value = .7
        strip._fade_timer.tick()
        self.form.Hide.assert_called_once()
        self.assertFalse(json.loads(self.file.read_text())["visible"])
        strip.action(dict(action="show"))
        final = strip._fade_timer
        self.main.events.closing.fire()
        self.assertTrue(final.disposed)
        self.form.Close.assert_called_once()
        self.assertTrue(json.loads(self.file.read_text())["visible"])

    def test_restore_across_dpi_boundaries_rechecks_the_actual_monitor(self):
        self.file.write_text('{"x": -510, "y": 900}')

        def cross_monitor(x, y, width, height):
            self.form.Left, self.form.Top = x, y
            self.form._scale = 1.5

        self.form.SetBounds.side_effect = cross_monitor
        self.controller().action({"action": "show"})
        self.assertEqual(self.form.SetBounds.call_count, 2)
        self.form.SetBounds.assert_called_with(-690, 900, 690, 117)
        self.main.native.SetBounds.assert_not_called()
