"""Offline tests for independent translation downloads and local inference."""

import hashlib
import io
import os
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from resonance import translation_pack as packs
from resonance.local_translator import translate


class TranslationPackTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "profile"
        self.network = self.enterContext(patch("resonance.mandarin_pack.build_opener"))
        self.content = {}
        fixtures = {}
        for lang, (revision, files) in packs._PACKS.items():
            values = self.content[lang] = [(lang + name).encode() for name, _, _ in files]
            fixtures[lang] = revision, [
                (spec[0], len(value), hashlib.sha256(value).hexdigest())
                for spec, value in zip(files, values, strict=True)
            ]
        self.enterContext(patch.object(packs, "_PACKS", fixtures))

    def install(self, pack, values):
        self.network.return_value.open.side_effect = [io.BytesIO(v) for v in values] + [OSError("Mirror offline")]
        self.assertTrue(pack.install()["busy"])
        deadline = time.monotonic() + 3
        while (state := pack.status())["busy"]:
            if time.monotonic() > deadline:
                self.fail("Installer did not finish")
            time.sleep(.005)
        return state

    def test_independent_installs_and_offline_reopen(self):
        ja, en = (packs.TranslationPack(self.home, lang) for lang in ("ja", "en"))
        self.assertIsNone(ja.files())
        self.assertFalse(en.status()["installed"])
        self.network.assert_not_called()
        self.assertFalse(self.home.exists())
        self.assertTrue(self.install(ja, self.content["ja"])["installed"])
        self.assertIsNone(en.files())
        self.assertTrue(self.install(en, self.content["en"])["installed"])
        self.assertNotEqual(ja.files()[0].parent, en.files()[0].parent)
        for lang in ("ja", "en"):
            files = packs.TranslationPack(self.home, lang).files()
            self.assertEqual([p.name for p in files],
                             ["model.bin", "config.json", "shared_vocabulary.json", "source.spm", "target.spm"])
            self.assertEqual([p.read_bytes() for p in files], self.content[lang])
        self.assertEqual(self.network.return_value.open.call_count, 10)

    def test_wrong_tokenizer_rejects_entire_pack_and_can_repair(self):
        pack = packs.TranslationPack(self.home, "ja")
        valid = self.content["ja"]
        state = self.install(pack, valid[:-1] + [self.content["en"][-1]])
        self.assertIn("校验失败", state["error"])
        self.assertFalse(list((self.home / "models").iterdir()))
        self.assertIsNone(pack.files())
        self.assertTrue(self.install(pack, valid)["installed"])
        pack.files()[1].write_bytes(valid[1][::-1])
        self.assertIsNone(pack.files())
        self.assertTrue(self.install(pack, valid)["installed"])
        self.assertEqual(pack.files()[1].read_bytes(), valid[1])


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.files = tuple(folder / name for name in ("model.bin", "config.json", "vocab", "src", "dst"))
        for file in self.files:
            file.write_bytes(b"[]")
        self.ct, self.sp = Mock(), Mock()
        self.enterContext(patch.dict(sys.modules, {"ctranslate2": self.ct, "sentencepiece": self.sp}))
        self.engine = self.ct.Translator.return_value
        processor = self.sp.SentencePieceProcessor.return_value
        processor.encode.side_effect = lambda line, out_type: line.split()
        processor.decode.side_effect = "".join

    def test_runtime_defaults_before_import_and_explicit_overrides(self):
        original = __import__
        seen = []

        def observe(name, *args, **kwargs):
            if name == "ctranslate2":
                seen.append((os.environ.get("OMP_NUM_THREADS"), os.environ.get("CT2_USE_MKL")))
            return original(name, *args, **kwargs)

        os.environ.pop("OMP_NUM_THREADS", None)
        os.environ.pop("CT2_USE_MKL", None)
        self.engine.translate_batch.return_value = [SimpleNamespace(hypotheses=[["你好"]])]
        with patch("builtins.__import__", observe):
            self.assertEqual(translate(self.files, ["Hello"], lambda: False), [])
            self.assertNotIn("OMP_NUM_THREADS", os.environ)
            self.assertNotIn("CT2_USE_MKL", os.environ)
            self.assertEqual(translate(self.files, ["Hello"], lambda: True), ["你好"])
            os.environ.update(OMP_NUM_THREADS="3", CT2_USE_MKL="1")
            self.assertEqual(translate(self.files, ["Hello"], lambda: True), ["你好"])
        self.assertEqual(seen, [("1", "0"), ("3", "1")])

    def test_english_script_eos_and_index_preservation(self):
        self.files[2].write_bytes(b'[">>cmn_Hans<<"]')
        self.engine.translate_batch.return_value = [
            SimpleNamespace(hypotheses=[["早 上", "好!"]]), SimpleNamespace(hypotheses=[["<unk>"]])]
        lines = ["Good morning!", "", "b " * 1000, "unknown"]
        self.assertEqual(translate(self.files, lines, lambda: True), ["早上好！", "", "", ""])
        self.assertEqual(self.engine.translate_batch.call_args.args[0], [
            [">>cmn_Hans<<", "Good", "morning!", "</s>"], [">>cmn_Hans<<", "unknown", "</s>"]])
        self.engine.unload_model.assert_called_once()
        self.ct.clear_cpu_allocator_cache.assert_called_once()

    def test_japanese_and_cancellation_between_batches(self):
        self.assertEqual(translate(self.files, ["会える"], lambda: False), [])
        self.ct.Translator.assert_not_called()
        active = True

        def cancel(batch, **options):
            nonlocal active
            self.assertEqual(batch, [["会える", "</s>"]] * 4)
            active = False
            return [SimpleNamespace(hypotheses=[["见面"]])] * len(batch)

        self.engine.translate_batch.side_effect = cancel
        self.assertEqual(translate(self.files, ["会える"] * 12, lambda: active), [])
        self.engine.translate_batch.assert_called_once()
        self.engine.unload_model.assert_called_once()

    def test_inference_error_still_releases_model(self):
        self.engine.translate_batch.side_effect = RuntimeError("model failed")
        with self.assertRaises(RuntimeError):
            translate(self.files, ["Hello"], lambda: True)
        self.engine.unload_model.assert_called_once()
        self.ct.clear_cpu_allocator_cache.assert_called_once()
