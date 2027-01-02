"""Exercise the optional English pack without a network or model dependency."""

import hashlib
import io
import time
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import numpy as np

from resonance import english_pack as en
from resonance import vocal_windows as vocals
from resonance.mandarin_ctc import audio_windows

_GRAPH = b"alignment model"
_VOCAB = b'{"<pad>":0,"|":4,"A":7}'
_VOCALS = b"vocal separator"


class EnglishPackTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "profile"
        self.enterContext(patch.object(en, "_FILES", tuple(
            (entry[0], len(data), hashlib.sha256(data).hexdigest())
            for entry, data in zip(en._FILES, (_GRAPH, _VOCAB, _VOCALS), strict=True)
        )))
        self.network = self.enterContext(patch("resonance.mandarin_pack.build_opener"))
        self.pack = en.EnglishPack(self.home)

    def install(self, graph=_GRAPH, vocab=_VOCAB, vocals=_VOCALS):
        responses = dict(zip((url for url, _ in self.pack._downloads), (graph, vocab, vocals), strict=True))

        def response(url, timeout):
            if url not in responses:
                raise OSError("Mirror offline")
            return io.BytesIO(responses[url])

        self.network.return_value.open.side_effect = response
        self.assertTrue(self.pack.install()["busy"])
        deadline = time.monotonic() + 3
        while (state := self.pack.status())["busy"]:
            if time.monotonic() > deadline:
                self.fail("Installer did not finish")
            time.sleep(.005)
        return state

    def test_explicit_install_and_resume_offline(self):
        self.assertFalse(self.pack.status()["installed"])
        self.assertIsNone(self.pack.files())
        self.assertFalse(self.home.exists())
        self.network.assert_not_called()
        state = self.install()
        self.assertTrue(state["installed"])
        self.assertEqual(self.pack.revision, 1)
        files = self.pack.files()
        self.assertEqual([p.name for p in files], ["model.int8.onnx", "vocab.json", "urktv-sep-fast-v2.onnx"])
        self.assertEqual([p.read_bytes() for p in files], [_GRAPH, _VOCAB, _VOCALS])
        fresh = en.EnglishPack(self.home)
        self.assertEqual(fresh.files(), files)
        self.assertEqual(fresh.install(), state)
        self.assertEqual(self.network.return_value.open.call_args_list, [
            call(en._BASE + "model.int8.onnx?download=true", timeout=25),
            call(en._BASE + "vocab.json?download=true", timeout=25),
            call(en._VOCALS + "urktv-sep-fast-v2.onnx?download=true", timeout=25),
        ])

    def test_karaoke_can_install_only_the_separator(self):
        solo = self.pack.vocals
        self.network.return_value.open.side_effect = lambda *a, **k: io.BytesIO(_VOCALS)
        self.assertTrue(solo.install()["busy"])
        deadline = time.monotonic() + 3
        while solo.status()["busy"] and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(solo.files()[0].read_bytes(), _VOCALS)
        self.assertFalse(self.pack.status()["installed"])
        self.assertTrue(en.EnglishPack(self.home).vocals.status()["installed"])
        self.network.return_value.open.assert_called_once_with(
            en._VOCALS + "urktv-sep-fast-v2.onnx?download=true", timeout=25)

    def test_karaoke_reuses_english_model_and_checks_its_digest(self):
        self.install()
        solo = self.pack.vocals
        self.network.reset_mock()
        self.assertTrue(solo.install()["installed"])
        self.network.return_value.open.assert_not_called()
        self.assertEqual(solo.files(), self.pack.files()[2:])
        solo.files()[0].write_bytes(_VOCALS[::-1])
        self.assertIsNone(solo.files())
        self.assertFalse(solo.status()["installed"])

    def test_bad_files_and_local_repair(self):
        for change in ({"graph": _GRAPH[::-1]}, {"vocab": _VOCAB[:-1]}, {"vocab": _VOCAB[::-1]},
                       {"vocals": _VOCALS[::-1]}, {"vocals": _VOCALS + b"!"}):
            self.assertIn("校验失败", self.install(**change)["error"])
            self.assertEqual(self.pack.revision, 0)
            self.assertIsNone(self.pack.files())
            self.assertFalse(list((self.home / "models").iterdir()))
        self.assertTrue(self.install()["installed"])
        _, _, vocals = self.pack.files()
        vocals.write_bytes(_VOCALS[::-1])
        self.assertIsNone(self.pack.files())
        self.assertFalse(self.pack.status()["installed"])
        self.assertTrue(self.install()["installed"])
        self.assertEqual(self.pack.revision, 2)
        self.assertEqual(vocals.read_bytes(), _VOCALS)


class VocalWindowTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.wav"
        with wave.open(str(self.path), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            out.writeframes(bytes(2 * (5 * 80000 + 24000)))  # Five full centres and 1.5 seconds.
        self.session = self.enterContext(patch.object(vocals, "_session"))

    def test_selected_centres_keep_context_and_partial_tail(self):
        def separate(_, chunk):
            self.assertEqual(chunk.shape, (2, vocals._SIZE))
            return np.ones(vocals._CORE, np.float32)

        with patch.object(vocals, "_extract", side_effect=separate) as extract:
            full = list(vocals.vocal_windows("model", self.path, lambda: True))
            self.assertEqual(extract.call_count, 6)
            extract.reset_mock()
            chosen = list(vocals.vocal_windows("model", self.path, lambda: True, windows={0, 5}))
            self.assertEqual(extract.call_count, 4)  # Centres 0, 5 and their neighbours 1, 4.
        self.assertEqual([n for _, n in chosen], [250] * 5 + [75])
        self.assertEqual([i for i, (data, _) in enumerate(chosen) if data is not None], [0, 5])
        for i in (0, 5):
            data = chosen[i][0]
            self.assertEqual((data.shape, data.dtype), ((112000,), np.float32))
            np.testing.assert_array_equal(data, full[i][0])
        self.assertFalse(chosen[0][0][:16000].any())
        self.assertAlmostEqual(float(chosen[0][0][-100]), 1, places=4)
        self.assertAlmostEqual(float(chosen[5][0][100]), 1, places=4)
        self.assertFalse(chosen[5][0][40000:].any())

    def test_skipped_windows_preserve_clock_without_loading_model(self):
        counts = [n for _, n in audio_windows(self.path, lambda: True, hop=640)]
        result = list(vocals.vocal_windows("model", self.path, lambda: True, hop=640, windows=set()))
        self.assertEqual(result, [(None, n) for n in counts])
        self.session.assert_not_called()

    def test_cancellation_stops_before_next_inference(self):
        active = True
        with patch.object(vocals, "_extract", return_value=np.zeros(vocals._CORE, np.float32)) as extract:
            stream = vocals.vocal_windows("model", self.path, lambda: active)
            next(stream)
            active = False
            self.assertEqual(list(stream), [])
            self.assertEqual(extract.call_count, 2)

    def test_complex_vocal_spectrum_keeps_sample_positions(self):
        stereo = np.zeros((2, vocals._SIZE), np.float32)
        stereo[0, vocals._EDGE + 10000] = 1
        stereo[1, vocals._EDGE + 100000] = .2
        session = Mock()
        session.run.side_effect = lambda _, feed: [feed["input"]]
        data = vocals._extract(session, stereo)
        self.assertEqual(session.run.call_args.args[1]["input"].shape, (1, 4, 2048, 256))
        self.assertEqual((data.size, data.dtype), (vocals._CORE, np.float32))
        self.assertEqual(np.argmax(data[:50000]), 10000)
        self.assertEqual(np.argmax(data[50000:]) + 50000, 100000)
