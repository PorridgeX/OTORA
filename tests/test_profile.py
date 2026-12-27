"""Profile compatibility for the development and packaged entry points."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from resonance import LEGACY_NAME, profile_home


class ProfileTests(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.current = self.base / "OTORA"
        self.old = self.base / LEGACY_NAME

    def test_fresh_install_ignores_unrelated_folder(self):
        self.old.mkdir()
        self.assertEqual(profile_home(self.base), self.current)
        self.assertFalse(self.current.exists())

    def test_upgrade_uses_whole_profile_without_copying_or_moving(self):
        self.old.mkdir()
        (self.old / "library.sqlite3").touch()
        (self.old / "session.json").touch()
        self.current.mkdir()
        self.assertEqual(profile_home(self.base), self.old)
        self.assertTrue((self.old / "session.json").exists())
        self.assertFalse(list(self.current.iterdir()))

    def test_new_library_takes_precedence_when_both_exist(self):
        for directory in (self.old, self.current):
            directory.mkdir()
            (directory / "library.sqlite3").touch()
        self.assertEqual(profile_home(self.base), self.current)
