"""Pinning, installation and reuse of the optional Mandarin model, all offline."""

import hashlib
import io
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch
from urllib.request import Request

from resonance import mandarin_pack as m

_MODEL = b"test graph"
_VOCAB = b"test tokens"


class PackTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.home = root / "local"
        self.dev = root / "build"
        self.enterContext(patch.object(m, "_DEV", self.dev))
        self.enterContext(patch.object(m, "profile_home", return_value=self.home))
        self.enterContext(patch.object(sys, "frozen", False, create=True))
        self.enterContext(patch.object(m, "_FILES", tuple(
            (name, len(data), hashlib.sha256(data).hexdigest())
            for (name, *_), data in zip(m._FILES, [_MODEL, _VOCAB])
        )))
        self.network = self.enterContext(patch.object(m, "build_opener"))
        self.download = self.network.return_value.open
        self.pack = m.MandarinPack(self.home)
        self.folder = self.home / "models" / "urktv-cmn-v2"

    def write(self, folder):
        folder.mkdir(parents=True)
        files = tuple(folder / name for name, *_ in m._FILES)
        for path, data in zip(files, [_MODEL, _VOCAB]):
            path.write_bytes(data)
        return files

    def wait(self):
        deadline = time.monotonic() + 3
        while (status := self.pack.status())["busy"]:
            if time.monotonic() >= deadline:
                self.fail("Installer did not finish")
            time.sleep(0.005)
        return status

    def test_no_implicit_network_or_disk_writes(self):
        self.assertEqual(self.pack.status(), {"installed": False, "busy": False, "progress": 0.0, "error": ""})
        self.assertIsNone(self.pack.files())
        self.assertFalse(self.home.exists())
        self.network.assert_not_called()

    def test_dev_only_for_unfrozen_real_profile(self):
        paths = self.write(self.dev)
        self.assertTrue(self.pack.status()["installed"])
        self.assertEqual(self.pack.files(), paths)
        self.assertIsNone(m.MandarinPack(self.home / "test").files())
        with patch.object(sys, "frozen", True):
            self.assertIsNone(m.MandarinPack(self.home).files())
        local = self.write(self.folder)
        self.assertEqual(self.pack.files(), local)
        self.network.assert_not_called()

    def test_preflight_is_cheap_and_digest_is_cached_until_files_change(self):
        graph, vocab = self.write(self.folder)
        with patch.object(m, "_verify", wraps=m._verify) as verify:
            self.assertTrue(self.pack.status()["installed"])
            verify.assert_not_called()
            with ThreadPoolExecutor(max_workers=4) as pool:
                actual = list(pool.map(lambda _: self.pack.files(), range(8)))
            self.assertEqual(actual, [(graph, vocab)] * 8)
            verify.assert_called_once()
            other = self.home / "different.onnx"
            other.write_bytes(_MODEL[::-1])
            other.replace(graph)
            self.assertIsNone(self.pack.files())
            self.assertFalse(self.pack.status()["installed"])
            self.assertEqual(self.pack.status()["error"], m._CORRUPT)
            self.assertIsNone(self.pack.files())
            self.assertEqual(verify.call_count, 2)
        self.network.assert_not_called()

    def test_async_atomic_install_and_duplicate_requests(self):
        waiting = threading.Event()
        finish = threading.Event()

        def response(url, timeout):
            if url.endswith("tokens.txt"):
                waiting.set()
                finish.wait(timeout=3)
                return io.BytesIO(_VOCAB)
            return io.BytesIO(_MODEL)

        self.download.side_effect = response
        try:
            self.assertTrue(self.pack.install()["busy"])
            self.assertTrue(waiting.wait(2))
            self.assertTrue(self.pack.install()["busy"])
            self.assertAlmostEqual(self.pack.status()["progress"], len(_MODEL) / (len(_MODEL) + len(_VOCAB)))
            self.assertFalse(self.folder.exists())
            self.assertIsNone(self.pack.files())
        finally:
            finish.set()
            state = self.wait()
        self.assertEqual(state, {"installed": True, "busy": False, "progress": 1.0, "error": ""})
        self.assertEqual(tuple(p.read_bytes() for p in self.pack.files()), (_MODEL, _VOCAB))
        self.assertEqual(self.pack.install(), state)
        self.assertEqual(self.download.call_args_list, [call(m._BASE + f, timeout=25) for f, *_ in m._FILES])

    def test_bad_download_keeps_prior_files_and_retry_repairs_only_model(self):
        graph, vocab = self.write(self.folder)
        graph.write_bytes(b"partial")
        sibling = self.folder / "note.txt"
        sibling.write_bytes(b"keep")
        for bad in (_VOCAB[::-1], _VOCAB[:-1], _VOCAB + b"!"):
            self.download.side_effect = [io.BytesIO(_MODEL), io.BytesIO(bad), OSError("Mirror offline")]
            self.pack.install()
            self.assertEqual(self.wait()["error"], m._CORRUPT)
            self.assertEqual(graph.read_bytes(), b"partial")
            self.assertEqual(vocab.read_bytes(), _VOCAB)
            self.assertEqual(list(self.folder.parent.iterdir()), [self.folder])
        self.download.side_effect = OSError("private signed URL")
        self.pack.install()
        state = self.wait()
        self.assertTrue(state["error"])
        self.assertNotIn("private", state["error"])
        self.download.side_effect = [io.BytesIO(_MODEL), io.BytesIO(_VOCAB)]
        self.pack.install()
        self.assertTrue(self.wait()["installed"])
        self.assertEqual(self.pack.files(), (graph, vocab))
        self.assertEqual(sibling.read_bytes(), b"keep")

    def test_https_hub_redirects_only(self):
        handler = m._Redirect()

        def follow(url):
            return handler.redirect_request(Request(m._BASE), None, 302, "", {}, url)

        url = "https://cas-bridge.xethub.hf.co/model"
        self.assertEqual(follow(url).full_url, url)
        for invalid in ("http://huggingface.co/file", "https://nothf.co/file", "https://user@hf.co/file",
                        "https://hf.co.example.org/model", "file:///C:/path"):
            with self.assertRaises(ValueError):
                follow(invalid)
