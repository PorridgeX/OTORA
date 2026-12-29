"""Only synthetic API keys in isolated temporary profiles."""

import os
import traceback
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from resonance.translation_secret import TranslationSecret

KEY = "sk-fake-test-key-123456789"


class TranslationSecretTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "profile"
        self.store = TranslationSecret(self.home)

    def test_missing_key_does_not_create_a_profile_or_load_windows_apis(self):
        with patch("resonance.translation_secret._functions") as functions:
            self.assertFalse(self.store.exists())
            self.assertEqual(self.store.read(), "")
            self.store.clear()
            self.assertFalse(self.home.exists())
            functions.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Requires Windows DPAPI")
    def test_native_round_trip_replacement_and_clear_across_instances(self):
        self.store.save(f"  {KEY}  ")
        self.assertEqual(list(self.home.iterdir()), [self.store.path])
        encrypted = self.store.path.read_bytes()
        self.assertNotIn(KEY.encode(), encrypted)
        self.assertNotIn(KEY.encode("utf-16-le"), encrypted)
        other = TranslationSecret(self.home)
        self.assertTrue(other.exists())
        self.assertEqual(other.read(), KEY)
        other.save(KEY + "_new")
        self.assertEqual(self.store.read(), KEY + "_new")
        other.clear()
        self.assertFalse(self.store.exists())
        self.assertEqual(self.store.read(), "")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_invalid_key_is_rejected_before_looking_up_dpapi(self):
        invalid = (None, 42, {}, "", " ", "sk-short", "Bearer " + KEY, KEY + "\r\n",
                   KEY + "\x00", KEY + " a", KEY + "汉", KEY + "x" * 256)
        with patch("resonance.translation_secret._functions") as functions:
            for key in invalid:
                with self.subTest(key=key), self.assertRaises(ValueError) as error:
                    self.store.save(key)
                self.assertNotIn(KEY, str(error.exception))
            functions.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_missing_dpapi_never_writes_plaintext_or_discloses_system_errors(self):
        with patch("resonance.translation_secret._functions", side_effect=OSError(KEY)):
            with self.assertRaisesRegex(ValueError, "无法加密") as error:
                self.store.save(KEY)
            self.assertNotIn(KEY, "".join(traceback.format_exception(error.exception)))
            self.assertFalse(self.home.exists())
            self.home.mkdir()
            self.store.path.write_bytes(b"old")
            with self.assertRaisesRegex(ValueError, "无法加密"):
                self.store.save(KEY)
            with self.assertRaisesRegex(ValueError, "无法解密") as error:
                self.store.read()
            self.assertNotIn(KEY, "".join(traceback.format_exception(error.exception)))
            self.assertEqual(self.store.path.read_bytes(), b"old")
            self.store.clear()
            self.assertFalse(self.store.exists())

    def test_protection_uses_current_user_and_forbids_windows_prompts(self):
        protect = Mock(return_value=0)
        with patch("resonance.translation_secret._functions", return_value=(protect, None)) as functions:
            with self.assertRaisesRegex(ValueError, "无法加密"):
                self.store.save(KEY)
            functions.assert_called_once_with(False)
            self.assertEqual(protect.call_args.args[5], 1)  # CRYPTPROTECT_UI_FORBIDDEN only.
        self.assertFalse(self.home.exists())

    def test_failed_replace_only_stages_ciphertext_and_preserves_old_file(self):
        self.home.mkdir()
        self.store.path.write_bytes(b"old")

        def fail(temp, target):
            self.assertEqual(target, self.store.path)
            self.assertEqual(temp.parent, self.home)
            self.assertEqual(temp.read_bytes(), b"protected")
            raise PermissionError(KEY)

        with patch("resonance.translation_secret._dpapi", return_value=b"protected"), \
                patch.object(Path, "replace", fail), self.assertRaisesRegex(ValueError, "无法保存") as error:
            self.store.save(KEY)
        self.assertNotIn(KEY, "".join(traceback.format_exception(error.exception)))
        self.assertEqual(self.store.path.read_bytes(), b"old")
        self.assertEqual(list(self.home.iterdir()), [self.store.path])

    def test_corrupt_or_plaintext_file_never_supplies_a_key(self):
        self.home.mkdir()
        for content in (b"", KEY.encode(), b"x" * 65537):
            self.store.path.write_bytes(content)
            with self.assertRaisesRegex(ValueError, "无法解密") as error:
                self.store.read()
            self.assertNotIn(KEY, str(error.exception))
            self.assertEqual(self.store.path.read_bytes(), content)
        with patch("resonance.translation_secret._dpapi", return_value=KEY.encode() + b"\r\n"):
            self.store.path.write_bytes(b"protected")
            with self.assertRaisesRegex(ValueError, "无法解密"):
                self.store.read()

    def test_clear_failure_hides_system_errors_and_preserves_key(self):
        self.home.mkdir()
        self.store.path.write_bytes(b"old")
        with patch.object(Path, "unlink", side_effect=PermissionError(KEY)), \
                self.assertRaisesRegex(ValueError, "无法清除") as error:
            self.store.clear()
        self.assertNotIn(KEY, "".join(traceback.format_exception(error.exception)))
        self.assertEqual(self.store.path.read_bytes(), b"old")
