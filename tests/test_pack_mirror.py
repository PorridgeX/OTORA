"""Exercise automatic fallback with tiny, fully offline GitHub Release assets."""

import errno
import hashlib
import io
import time
import unittest
import zipfile
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from resonance import japanese_pack as ja
from resonance import mandarin_pack as packs
from resonance.english_pack import EnglishPack
from resonance.translation_pack import TranslationPack

_RELEASE = "https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/"


def spec(name, data):
    return name, len(data), hashlib.sha256(data).hexdigest()


def archive(folder, files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in files.items():
            bundle.writestr(f"{folder}/{name}", data)
        bundle.writestr(f"{folder}/README.txt", b"not a model file")
    return stream.getvalue()


class PackMirrorTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "profile"
        self.download = self.enterContext(patch.object(packs, "build_opener")).return_value.open
        self.enterContext(patch.dict(packs._RELEASE_ARCHIVES))

    def install(self, pack):
        self.assertTrue(pack.install()["busy"])
        deadline = time.monotonic() + 3
        while (state := pack.status())["busy"]:
            if time.monotonic() > deadline:
                self.fail("Mirror installer did not finish")
            time.sleep(.005)
        self.assertNotIn("source", state)
        return state

    def test_all_five_packs_fall_back_to_their_own_release_asset(self):
        for pack, filename in (
            (packs.MandarinPack(self.home), "OTORA-align-zh.zip"),
            (EnglishPack(self.home), "OTORA-align-en.zip"),
            (ja.JapanesePack(self.home), "OTORA-align-ja.zip"),
            (TranslationPack(self.home, "ja"), "OTORA-translate-ja-zh.zip"),
            (TranslationPack(self.home, "en"), "OTORA-translate-en-zh.zip"),
        ):
            with self.subTest(filename=filename):
                folder = pack._folder.name
                self.assertEqual(packs._RELEASE_ARCHIVES[folder][0], filename)
                files = {name: (folder + name).encode() for name, _, _ in pack._files}
                pack._files = tuple(spec(*entry) for entry in files.items())
                data = archive(folder, files)
                packs._RELEASE_ARCHIVES[folder] = spec(filename, data)
                self.download.reset_mock()
                error = HTTPError(pack._downloads[0][0], 503, "Unavailable", {}, None)
                self.download.side_effect = [error, io.BytesIO(data)]
                state = self.install(pack)
                self.assertTrue(state["installed"], state)
                self.assertEqual([c.args[0] for c in self.download.call_args_list],
                                 [pack._downloads[0][0], _RELEASE + filename])
                self.assertEqual({p.name: p.read_bytes() for p in pack.files()}, files)
                self.assertEqual(set(pack._folder.iterdir()), set(pack.files()))
                self.assertEqual(pack.revision, 1)
                self.assertEqual(pack.install(), state)
                self.assertEqual(self.download.call_count, 2)

    def test_partial_japanese_install_replaced_by_complete_mirror(self):
        files = {name: name.encode() for name, _, _ in ja._FILES}
        with patch.object(ja, "_FILES", tuple(spec(*entry) for entry in files.items())):
            pack = ja.JapanesePack(self.home)
        folder = pack._folder.name
        data = archive(folder, files)
        packs._RELEASE_ARCHIVES[folder] = spec("OTORA-align-ja.zip", data)
        statuses = []

        def response(url, timeout):
            statuses.append(pack.status())
            if url == ja._MODEL_URL:
                return io.BytesIO(files["model_quantized.onnx"])
            if url == ja._IPADIC_URL:
                return io.BytesIO(b"truncated tarball")
            return io.BytesIO(data)

        self.download.side_effect = response
        self.assertTrue(self.install(pack)["installed"])
        self.assertEqual([c.args[0] for c in self.download.call_args_list],
                         [ja._MODEL_URL, ja._IPADIC_URL, _RELEASE + "OTORA-align-ja.zip"])
        self.assertGreater(statuses[1]["progress"], 0)
        self.assertEqual(statuses[2]["progress"], 0)
        self.assertEqual(statuses[2]["source"], "github")
        self.assertEqual({p.name: p.read_bytes() for p in pack._folder.iterdir()}, files)
        self.assertEqual(list(pack._folder.parent.iterdir()), [pack._folder])

    def test_do_not_retry_network_for_full_disk(self):
        pack = packs.MandarinPack(self.home)
        self.download.return_value = io.BytesIO(b"graph")
        with patch.object(packs, "_copy_verified", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertTrue(self.install(pack)["error"])
        self.download.assert_called_once()
        self.assertFalse(list(pack._folder.parent.iterdir()))

    def test_verify_both_zip_and_members_before_repairing_any_files(self):
        pack = packs.MandarinPack(self.home)
        folder = pack._folder.name
        graph, tokens = (entry[0] for entry in pack._files)
        files = {graph: b"graph", tokens: b"vocab"}
        pack._files = tuple(spec(*entry) for entry in files.items())
        pack._folder.mkdir(parents=True)
        prior = {graph: b"old", "user.txt": b"keep"}
        for name, data in prior.items():
            (pack._folder / name).write_bytes(data)
        good = archive(folder, files)
        for case, payload, pinned in (
            ("wrong zip digest", good, good[::-1]),
            ("wrong member digest", archive(folder, {**files, tokens: b"wrong"}), None),
            ("missing member", archive(folder, {graph: files[graph]}), None),
            ("malformed zip", b"not a zip", None),
        ):
            with self.subTest(case=case):
                packs._RELEASE_ARCHIVES[folder] = spec("OTORA-align-zh.zip", pinned or payload)
                self.download.side_effect = [OSError("private signed URL"), io.BytesIO(payload)]
                self.assertEqual(self.install(pack)["error"], pack._corrupt)
                self.assertEqual(pack.revision, 0)
                self.assertEqual({p.name: p.read_bytes() for p in pack._folder.iterdir()}, prior)
                self.assertEqual(list(pack._folder.parent.iterdir()), [pack._folder])
        packs._RELEASE_ARCHIVES[folder] = spec("OTORA-align-zh.zip", good)
        self.download.side_effect = [IncompleteRead(b"partial"), io.BytesIO(good)]
        self.assertTrue(self.install(pack)["installed"])
        self.assertEqual({p.name: p.read_bytes() for p in pack._folder.iterdir()}, {**prior, **files})
        self.assertEqual(pack.revision, 1)

    def test_release_cdn_redirects_stay_separate_from_upstream(self):
        handler = packs._Redirect()
        for host in ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"):
            url = f"https://{host}/assets/model"
            self.assertEqual(handler.redirect_request(Request(_RELEASE), None, 302, "", {}, url).full_url, url)
        for origin, target in (
            (_RELEASE, "http://release-assets.githubusercontent.com/file"),
            (_RELEASE, "https://github.com:8443/file"),
            (_RELEASE, "https://user@github.com/file"),
            (_RELEASE, "https://release-assets.githubusercontent.com.example.org/file"),
            (_RELEASE, "https://raw.githubusercontent.com/file"),
            (_RELEASE, packs._BASE), (packs._BASE, _RELEASE), (ja._IPADIC_URL, _RELEASE),
            ("https://release-assets.githubusercontent.com/file", packs._BASE),
        ):
            with self.subTest(origin=origin, target=target), self.assertRaises(ValueError):
                handler.redirect_request(Request(origin), None, 302, "", {}, target)
