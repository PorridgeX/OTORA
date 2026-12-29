"""Exercise the opt-in Japanese download with a small, fully offline archive."""

import hashlib
import io
import tarfile
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch
from urllib.request import Request

from resonance import japanese_pack as ja
from resonance import mandarin_pack as packs

_DATA = (b"graph", b"dictionary", b"matrix", b"license")
_PREFIX = "ipadic-1.0.0/ipadic/dicdir/"


def spec(name, data):
    return name, len(data), hashlib.sha256(data).hexdigest()


def archive(**overrides):
    members = {"sys.dic": _DATA[1], "matrix.bin": _DATA[2], "COPYING": _DATA[3]}
    members.update(overrides)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as bundle:
        for name, contents in members.items():
            if contents is None:
                continue
            item = tarfile.TarInfo(_PREFIX + name)
            if contents == "link":
                item.type = tarfile.SYMTYPE
                item.linkname = "sys.dic"
                bundle.addfile(item)
            else:
                item.size = len(contents)
                bundle.addfile(item, io.BytesIO(contents))
    return buf.getvalue()


class JapanesePackTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "profile"
        self.enterContext(patch.object(ja, "_FILES", tuple(
            spec(item[0], data) for item, data in zip(ja._FILES, _DATA, strict=True)
        )))
        self.network = self.enterContext(patch.object(packs, "build_opener"))
        self.download = self.network.return_value.open

    def make_pack(self, payload):
        self.enterContext(patch.object(ja, "_ARCHIVE", spec("ipadic.tar.gz", payload)))
        self.download.side_effect = [io.BytesIO(_DATA[0]), io.BytesIO(payload), OSError("Mirror offline")]
        return ja.JapanesePack(self.home)

    def wait(self, pack):
        deadline = time.monotonic() + 3
        while (state := pack.status())["busy"]:
            if time.monotonic() >= deadline:
                self.fail("Japanese installer did not finish")
            time.sleep(.005)
        return state

    def test_explicit_install_only_and_reuse_after_restart(self):
        data = archive(**{"../other.txt": b"skip", "unused.dic": b"skip"})
        pack = self.make_pack(data)
        self.assertFalse(pack.status()["installed"])
        self.assertIsNone(pack.files())
        self.assertFalse(self.home.exists())
        self.network.assert_not_called()
        waiting, finish = threading.Event(), threading.Event()

        def response(url, timeout):
            if url == ja._IPADIC_URL:
                waiting.set()
                finish.wait(3)
                return io.BytesIO(data)
            return io.BytesIO(_DATA[0])

        self.download.side_effect = response
        try:
            self.assertTrue(pack.install()["busy"])
            self.assertTrue(waiting.wait(2))
            self.assertTrue(pack.install()["busy"])
            self.assertGreater(pack.status()["progress"], 0)
            self.assertIsNone(pack.files())
            self.assertEqual(pack.revision, 0)
        finally:
            finish.set()
            state = self.wait(pack)
        self.assertTrue(state["installed"], state)
        self.assertEqual(pack.revision, 1)
        paths = pack.files()
        self.assertEqual([p.name for p in paths], ["model_quantized.onnx", "sys.dic", "matrix.bin", "COPYING"])
        self.assertEqual(set(paths[0].parent.iterdir()), set(paths))
        self.assertEqual(tuple(p.read_bytes() for p in paths), _DATA)
        fresh = ja.JapanesePack(self.home)
        self.assertEqual(fresh.files(), paths)
        self.assertEqual(fresh.install(), state)
        self.assertEqual(self.download.call_args_list, [
            call(ja._MODEL_URL, timeout=25), call(ja._IPADIC_URL, timeout=25),
        ])

    def test_invalid_archive_or_dictionary_never_published(self):
        for payload in (b"invalid", archive(COPYING=None), archive(COPYING=b"License"),
                        archive(**{"matrix.bin": b"too long"}), archive(**{"sys.dic": "link"})):
            with self.subTest(size=len(payload)):
                pack = self.make_pack(payload)
                pack.install()
                self.assertIn("校验失败", self.wait(pack)["error"])
                self.assertEqual(pack.revision, 0)
                self.assertIsNone(pack.files())
                self.assertFalse(list((self.home / "models").iterdir()))

    def test_archive_digest_before_unpack_and_retry_after_corruption(self):
        data = archive()
        pack = self.make_pack(data)
        self.download.side_effect = [io.BytesIO(_DATA[0]), io.BytesIO(data[::-1]), OSError("Mirror offline")]
        with patch.object(tarfile, "open") as unpack:
            pack.install()
            self.assertIn("校验失败", self.wait(pack)["error"])
            unpack.assert_not_called()
        self.download.side_effect = [io.BytesIO(_DATA[0]), io.BytesIO(data)]
        pack.install()
        self.assertTrue(self.wait(pack)["installed"])
        paths = pack.files()
        paths[2].write_bytes(_DATA[2][::-1])
        self.assertIsNone(pack.files())
        self.assertFalse(pack.status()["installed"])
        self.download.side_effect = OSError("signed URL")
        pack.install()
        self.assertNotIn("signed", self.wait(pack)["error"])
        self.assertEqual(paths[2].read_bytes(), _DATA[2][::-1])
        self.download.side_effect = [io.BytesIO(_DATA[0]), io.BytesIO(data)]
        pack.install()
        self.assertTrue(self.wait(pack)["installed"])
        self.assertEqual(pack.revision, 2)
        self.assertEqual(tuple(p.read_bytes() for p in pack.files()), _DATA)

    def test_redirects_remain_on_the_respective_download_host(self):
        handler = packs._Redirect()
        for origin, target in ((ja._IPADIC_URL, ja._MODEL_URL), (ja._MODEL_URL, ja._IPADIC_URL),
                               (ja._IPADIC_URL, "http://files.pythonhosted.org/package")):
            with self.assertRaises(ValueError):
                handler.redirect_request(Request(origin), None, 302, "", {}, target)
