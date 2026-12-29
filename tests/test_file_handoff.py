"""Explorer handoff with disposable files and a private, never-shown test HWND."""

import ctypes as c
import sys
import threading
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

if sys.platform == "win32":
    from ctypes.wintypes import DWORD, HANDLE, HWND, LPCWSTR

    from resonance import file_handoff as handoff
    from resonance.window import _controls, _proc


@unittest.skipUnless(sys.platform == "win32", "Win32 Explorer IPC")
class FileHandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.paths = [str(self.root / name) for name in ("春风 ①.FLAC", "second 🎵.mp3")]
        for name in self.paths:
            Path(name).touch()

    def test_accepts_only_existing_local_audio_files(self):
        self.assertEqual(handoff.local_audio_paths(self.paths), self.paths)
        folder = self.root / "folder.mp3"
        folder.mkdir()
        for invalid in [
            str(folder), str(self.root / "gone.mp3"), "./song.mp3", r"D:relative.mp3",
            r"\\server\share\a.mp3", r"\\?\C:\a.mp3", r"\\.\PhysicalDrive0\a.mp3",
            "https://example.com/a.mp3", "file:///C:/music/song.mp3",
            r"C:\user\NUL.flac", r"C:\aux\test.mp3", r"C:\file.txt:music.mp3",
            r"C:\music\..\test.mp3", r"C:\user\a.mp3.cmd", r"C:\user\a.mp4",
            self.paths[0] + "\x00.flac", "C:\\" + "a" * 4100 + ".mp3",
        ]:
            with self.subTest(invalid=invalid):
                self.assertEqual(handoff.local_audio_paths([self.paths[0], invalid]), [])
        self.assertFalse(handoff.local_audio_paths(self.paths * 65))
        with patch.object(handoff._kernel, "GetDriveTypeW", return_value=4), patch("os.lstat") as disk:
            self.assertEqual(handoff.local_audio_paths(self.paths), [])
            disk.assert_not_called()
        with patch("os.lstat", return_value=Mock(st_reparse_tag=0xA0000003)) as disk:
            self.assertEqual(handoff.local_audio_paths(self.paths), [])
            disk.assert_called_once()

    def test_title_alone_never_receives_paths_and_dev_fallback_uses_pid(self):
        with patch.object(handoff, "_user") as user:
            user.FindWindowExW.side_effect = [55, None, 88]
            user.GetWindowThreadProcessId.side_effect = lambda hwnd, out: setattr(out._obj, "value", hwnd + 1)
            user.GetPropW.side_effect = [None, 89]
            self.assertEqual(handoff._find_receiver("OTORA"), (88, 89))
            self.assertEqual(user.FindWindowExW.call_args.args[-1], "OTORA · 开发版")
            user.FindWindowExW.side_effect = [55, None, None]
            user.GetPropW.side_effect = [123]
            self.assertIsNone(handoff._find_receiver("OTORA"))

    def test_startup_retry_and_no_resend_on_timeout(self):
        with (patch.object(handoff, "_find_receiver", side_effect=[None, (33, 123)]) as find,
              patch.object(handoff, "_user") as user, patch.object(handoff.time, "sleep") as sleep):
            user.SendMessageTimeoutW.return_value = 0
            self.assertFalse(handoff.send_files(self.paths, "OTORA"))
            self.assertEqual(find.call_count, 2)
            sleep.assert_called_once()
            user.SendMessageTimeoutW.assert_called_once()
            self.assertEqual(user.SendMessageTimeoutW.call_args.args[0], 33)
            self.assertLessEqual(user.SendMessageTimeoutW.call_args.args[-2], 2000)

    def test_bad_packet_is_rejected_before_starting_any_worker(self):
        with patch.object(handoff, "_user"):
            receiver = handoff.FileHandoff(42, Mock())
            self.assertFalse(receiver.receive(0))
            for raw in [b"", b"\xff", b"C:\\file.ps1", b"\\\\server\\share\\a.mp3",
                        b"\n".join([b"C:\\x.mp3"] * 129), b"!" * (65536 + 1)]:
                buf = c.create_string_buffer(raw)
                packet = handoff._CopyData(handoff._MAGIC, len(raw), c.addressof(buf))
                self.assertFalse(receiver.receive(c.addressof(packet)))
            self.assertIsNone(receiver._worker)
            receiver.close()

    def test_hidden_window_receives_copied_paths_off_the_ui_thread(self):
        user = c.WinDLL("user32")
        user.CreateWindowExW.argtypes = [DWORD, LPCWSTR, LPCWSTR, DWORD, c.c_int, c.c_int, c.c_int,
                                         c.c_int, HWND, HANDLE, HANDLE, c.c_void_p]
        user.CreateWindowExW.restype = HWND
        user.DestroyWindow.argtypes = [HWND]
        title = "OTORA IPC " + uuid.uuid4().hex
        hwnd = user.CreateWindowExW(0, "STATIC", title, 0, 0, 0, 1, 1, None, None, None, None)
        self.assertTrue(hwnd)
        self.addCleanup(user.DestroyWindow, hwnd)
        self.enterContext(patch.object(handoff, "_TITLES", (title,)))
        self.enterContext(patch.object(handoff._user, "AllowSetForegroundWindow"))
        reveal = self.enterContext(patch.object(handoff._user, "PostMessageW"))
        self.assertIsNone(handoff._find_receiver(title))
        received, ready = [], threading.Event()

        def opened(paths):
            received.append((paths, threading.get_ident()))
            ready.set()

        receiver = handoff.FileHandoff(hwnd, opened)

        @_proc
        def on_message(handle, msg, wp, lp, subclass, ref):
            if msg == handoff.WM_COPYDATA:
                return int(receiver.receive(lp))
            return _controls.DefSubclassProc(handle, msg, wp, lp)

        self.assertTrue(_controls.SetWindowSubclass(hwnd, on_message, 1, 0))
        self.addCleanup(_controls.RemoveWindowSubclass, hwnd, on_message, 1)
        try:
            self.assertTrue(handoff.send_files(self.paths, title))
            self.assertTrue(ready.wait(2))
            self.assertEqual(received[0][0], self.paths)
            self.assertNotEqual(received[0][1], threading.get_ident())
            reveal.assert_called_once_with(hwnd, handoff.WM_REVEAL_FILES, 0, 0)
        finally:
            receiver.close()
        self.assertIsNone(handoff._find_receiver(title))
