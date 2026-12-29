"""In-memory registry and shell only. Never change the test user's defaults."""

import ctypes
import os
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from resonance import file_associations as associations
from resonance.library import EXTENSIONS


class FileAssociationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "OTORA 测试"
        self.root.mkdir()
        self.registry = {}
        hkcu = object()

        def create_key(hive, path, reserved, access):
            self.assertIs(hive, hkcu)
            self.assertEqual((reserved, access), (0, 2))
            return nullcontext(path)

        def set_value(path, name, reserved, kind, value):
            self.assertEqual(reserved, 0)
            self.registry[path, name] = (kind, value)

        self.reg = SimpleNamespace(
            HKEY_CURRENT_USER=hkcu, KEY_SET_VALUE=2, REG_SZ=1, REG_NONE=0,
            CreateKeyEx=create_key, SetValueEx=set_value,
        )
        self.enterContext(patch.dict(sys.modules, {"winreg": self.reg}))
        self.shell = Mock()
        self.enterContext(patch.object(ctypes, "windll", SimpleNamespace(shell32=self.shell), create=True))
        self.open_page = self.enterContext(patch.object(os, "startfile", create=True))
        self.enterContext(patch.object(sys, "platform", "win32"))
        self.windows = SimpleNamespace(build=22631)
        self.enterContext(patch.object(sys, "getwindowsversion", return_value=self.windows, create=True))
        self.executable = self.root / "OTORA.exe"
        self.enterContext(patch.object(sys, "executable", str(self.executable)))
        self.enterContext(patch.object(sys, "frozen", True, create=True))
        self.enterContext(patch.object(associations, "_ROOT", self.root))

    def test_frozen_user_candidates_do_not_replace_other_apps_or_defaults(self):
        self.assertEqual(associations.AUDIO_EXTENSIONS, EXTENSIONS - {".mp4", ".webm"})
        self.assertTrue({".m4a", ".m4b", ".mp3", ".flac"} <= associations.AUDIO_EXTENSIONS)
        keys = self.registry
        keys[r"Software\Classes\.mp3", ""] = (1, "OldApp")
        keys[r"Software\Classes\.mp3\OpenWithProgids", "OldApp"] = (0, b"")
        previous = keys.copy()
        associations.configure_default_player()
        self.assertEqual(keys, keys | previous)
        caps = r"Software\OTORA\Capabilities"
        self.assertEqual(keys[r"Software\RegisteredApplications", "OTORA"], (1, caps))
        self.assertEqual(keys[caps, "ApplicationName"], (1, "OTORA"))
        self.assertEqual(keys[caps, "ApplicationIcon"], (1, f'"{self.executable}",0'))
        prog = r"Software\Classes\OTORA.Audio"
        self.assertEqual(keys[prog + r"\shell\open\command", ""], (1, f'"{self.executable}" --open "%1"'))
        self.assertEqual(keys[prog + r"\DefaultIcon", ""], (1, f'"{self.executable}",0'))
        extension_keys = {(key, name) for key, name in keys.keys() - previous.keys()
                          if key.startswith("Software\\Classes\\.") or key.endswith("FileAssociations")}
        for ext in associations.AUDIO_EXTENSIONS:
            assoc = (caps + r"\FileAssociations", ext)
            choice = (rf"Software\Classes\{ext}\OpenWithProgids", "OTORA.Audio")
            self.assertEqual(keys[assoc], (1, "OTORA.Audio"))
            self.assertEqual(keys[choice], (0, b""))
            extension_keys.difference_update([assoc, choice])
        self.assertEqual(extension_keys, set())
        self.assertFalse(any("userchoice" in key.lower() for key, _ in keys))
        self.shell.SHChangeNotify.assert_called_once_with(0x08000000, 0, None, None)
        self.open_page.assert_called_once_with("ms-settings:defaultapps?registeredAppUser=OTORA")

    def test_development_registers_pythonw_script_and_icon_in_place(self):
        sys.frozen = False
        pythonw = self.root / "虚拟 环境" / "Scripts" / "pythonw.exe"
        pythonw.parent.mkdir(parents=True)
        pythonw.touch()
        sys.executable = str(pythonw.with_name("python.exe"))
        script = self.root / "otoraw.py"
        script.touch()
        self.windows.build = 19045
        associations.configure_default_player()
        keys = self.registry
        command = r"Software\Classes\OTORA.Audio\shell\open\command"
        self.assertEqual(keys[command, ""], (1, f'"{pythonw}" "{script}" --open "%1"'))
        icon = self.root / "ui" / "app.ico"
        self.assertEqual(keys[r"Software\Classes\OTORA.Audio\DefaultIcon", ""], (1, f'"{icon}",0'))
        self.assertFalse(any("pythonw" in key.lower() for key, _ in keys))
        self.open_page.assert_called_once_with("ms-settings:defaultapps")

    def test_unavailable_deep_link_falls_back_to_default_apps(self):
        self.open_page.side_effect = [OSError("unsupported"), None]
        associations.configure_default_player()
        self.assertEqual(self.open_page.call_args_list, [
            call("ms-settings:defaultapps?registeredAppUser=OTORA"), call("ms-settings:defaultapps")
        ])

    def test_failed_registration_does_not_publish_or_open_settings(self):
        self.reg.SetValueEx = Mock(side_effect=PermissionError)
        with self.assertRaises(PermissionError):
            associations.configure_default_player()
        self.assertFalse(self.registry)
        self.open_page.assert_not_called()
        self.shell.SHChangeNotify.assert_not_called()

    def test_missing_development_launcher_fails_before_writing(self):
        sys.frozen = False
        with self.assertRaises(FileNotFoundError):
            associations.configure_default_player()
        self.assertFalse(self.registry)
        self.open_page.assert_not_called()
