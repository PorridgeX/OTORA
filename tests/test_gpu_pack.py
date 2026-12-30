"""Offline tests for the optional DirectML path; no driver or downloads required."""

import hashlib
import os
import unittest
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from resonance import english_ctc, gpu_pack, japanese_ctc
from resonance.lyric_timing import LyricTiming
from resonance.player import Player


class AccelerationTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.timing = LyricTiming(self.home)
        self.track = {"path": str(self.home / "song.wav"), "id": 11, "duration": 10}
        self.rows = [{"text": "歌う", "start": 1., "end": 4.},
                     {"text": "今は", "start": 4., "end": 8.}]
        self.doc = {"timingKey": "abc", "synced": True, "lines": self.rows}
        self.settings = {"japaneseGpu": True}

    def test_developer_cold_run_keeps_manual_edits_and_release_caches(self):
        folder = self.home.resolve() / "build" / "gpu-dev" / "cache"
        profile = self.home / "OTORA"
        self.enterContext(patch("resonance.__file__", str(self.home / "resonance" / "__init__.py")))
        self.enterContext(patch.dict(os.environ, OTORA_DEV="1", LOCALAPPDATA=str(self.home)))
        self.enterContext(patch("sys.frozen", False, create=True))
        original = LyricTiming(profile)
        self.assertEqual(original._overlays.parent, profile / "cache")
        folder.mkdir(parents=True)
        dev = LyricTiming(profile)
        for path in (dev._overlays, dev._cache, dev._ja_cache, dev._en_cache, dev.reading_store.cache):
            self.assertEqual(path.parent, folder)
        self.assertEqual(dev.folder, original.folder)
        self.assertEqual(dev.reading_store.folder, original.reading_store.folder)
        self.assertEqual(LyricTiming(self.home)._cache, self.timing._cache)
        with patch("sys.frozen", True):
            self.assertEqual(LyricTiming(profile)._overlays, original._overlays)
        with patch.dict(os.environ, OTORA_DEV="0"):
            self.assertEqual(LyricTiming(profile)._overlays, original._overlays)

        with patch.object(Player, "_restore_queue"), patch("resonance.player.threading.Thread.start"), \
                patch("resonance.player.SessionStore.load", return_value={"settings": {"englishGpu": False}}):
            settings = Player(Mock(), profile, media=False, engine=Mock()).settings
            self.assertTrue(settings["japaneseGpu"])
            self.assertFalse(settings["englishGpu"])

    def test_pinned_graphs_have_no_bundled_checkpoint(self):
        for lang, (_, weights, graph) in gpu_pack._PACKS.items():
            data = (gpu_pack._GRAPH / graph[0]).read_bytes()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), graph[1:])
            self.assertLess(len(data), 65536)
            self.assertIn(weights[0].encode(), data)
            self.assertEqual(graph[0], lang + ".onnx")

    def test_optional_runtime_and_pure_mode(self):
        ja, en = self.timing.japanese_gpu, self.timing.english_gpu
        self.assertIs(ja.runtime, en.runtime)
        self.assertIsNone(self.timing._accelerator("japanese", self.settings))
        with patch.object(ja, "status", return_value={"installed": True}):
            self.assertIsNone(self.timing._accelerator("japanese", {}))
            self.assertIsNone(self.timing._accelerator("japanese", dict(self.settings, pureListening=True)))
            self.assertIs(self.timing._accelerator("japanese", self.settings), ja)
            self.assertIsNone(self.timing._accelerator("english", self.settings))

    def test_short_range_is_retried_before_writing_and_wrong_bounds_are_rejected(self):
        def response(data, bounds):
            stream = BytesIO(data)
            stream.status = 206
            stream.headers = {"Content-Range": bounds}
            return stream

        with patch.object(gpu_pack, "build_opener") as create, patch.object(gpu_pack.time, "sleep"):
            fetch = create.return_value.open
            fetch.side_effect = [response(b"abc", "bytes 0-3/4"), response(b"abcd", "bytes 0-3/4"),
                                 response(b"abcd", "bytes 2-5/6")]
            target = "https://huggingface.co/model"
            chunks = gpu_pack._checkpoint_chunks(target, 4)
            self.assertEqual(list(chunks), [b"abcd"])
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(fetch.call_args.args[0].get_header("Range"), "bytes=0-3")
            with self.assertRaises(ValueError):
                list(gpu_pack._checkpoint_chunks(target, 4))

    def test_wrong_digest_or_missing_runtime_cannot_enable_native_inference(self):
        pack = self.timing.english_gpu
        folder = pack._folder
        folder.mkdir(parents=True)
        pack._files = (("bad.onnx", 3, "0" * 64),)
        (folder / "bad.onnx").write_bytes(b"bad")
        self.assertFalse(pack.status()["installed"])
        with patch.object(pack.runtime, "files", return_value=(Path("dml"), Path("ort"))), \
                patch("resonance.directml.inference", side_effect=AssertionError):
            self.assertIsNone(pack.try_infer(Mock(), lambda: True))
        self.assertFalse(pack.status()["installed"])

    def test_keep_completed_cpu_timings_while_separating_new_work(self):
        with (patch.object(self.timing, "_enhanced", return_value="japanese"),
              patch.object(self.timing.japanese_gpu, "status", return_value={"installed": True})):
            cpu = self.timing._automatic(self.track, self.doc, {})["analysisKey"]
            gpu = self.timing._automatic(self.track, self.doc, self.settings)["analysisKey"]
            self.assertNotEqual(cpu, gpu)
            self.timing._remember(cpu, {"words": [[{"text": "歌", "start": 1., "end": 2.}], []]})
            result = self.timing._automatic(self.track, self.doc, self.settings)
            self.assertNotIn("analysisKey", result)
            self.assertEqual(result["lines"][0]["estimatedWords"][0]["end"], 2.)

    def test_provider_failure_falls_back_once_and_cancellation_never_runs_cpu(self):
        ja = self.timing.japanese_gpu
        ja.files = Mock(return_value=(Path("weights"), Path("graph")))
        ja.runtime.files = Mock(return_value=(Path("dml"), Path("ort")))
        with (patch("resonance.directml.inference", side_effect=OSError("no adapter")) as native,
              patch.object(japanese_ctc, "infer", return_value="cpu") as cpu,
              self.assertLogs("resonance.gpu_pack", level="WARNING")):
            session = {}
            self.assertEqual(japanese_ctc.acoustic_scores(None, self.track, lambda: True, gpu=ja, session=session), "cpu")
            self.assertTrue(session["gpu_fallback"] and ja.status()["fallback"])
            self.assertIsNone(ja.try_infer(Mock(), lambda: True))
            self.assertIsNone(japanese_ctc.acoustic_scores(None, self.track, lambda: False, gpu=ja))
            native.assert_called_once()
            cpu.assert_called_once()

    def test_pure_mode_reuses_gpu_line_clock_without_loading_any_model(self):
        plain = dict(self.doc, synced=False)
        with (patch.object(self.timing, "_enhanced", return_value="japanese"),
              patch.object(self.timing.japanese_gpu, "status", return_value={"installed": True}) as check):
            key = self.timing._automatic(self.track, plain, self.settings)["analysisKey"]
            self.timing._remember(key, {"starts": [1., 4.], "lineCount": 2, "offset": 0}, persist=True)
            self.timing.results.clear()
            check.reset_mock()
            result = self.timing._automatic(self.track, plain, dict(self.settings, pureListening=True))
            check.assert_not_called()
            self.assertTrue(result["synced"])
            self.assertEqual([row["start"] for row in result["lines"]], [1., 4.])
            self.assertNotIn("analysisKey", result)

    def test_english_separation_and_recognition_share_the_gpu_pass(self):
        pack = self.timing.english_gpu
        pack.files = Mock(return_value=(Path("weights"), Path("graph")))
        pack.runtime.files = Mock(return_value=(Path("dml"), Path("ort")))
        with patch("resonance.directml.inference",
                   side_effect=[nullcontext("predict"), nullcontext("extract")]) as native:
            self.assertEqual(pack.try_infer(lambda p, s: (p, s), lambda: True, Path("sep")),
                             ("predict", "extract"))
            self.assertEqual([call.args[-1] for call in native.call_args_list], ["en", "vocals"])

    def test_english_cancel_does_not_launch_a_cpu_pass(self):
        pack = Mock()
        pack.files.return_value = ("model", "vocab", "separator")
        busy = False

        def interrupted(*args, **kwargs):
            nonlocal busy
            busy = True

        gpu = Mock()
        gpu.try_infer.side_effect = interrupted
        with patch.object(english_ctc, "infer", side_effect=AssertionError):
            value = english_ctc.recognize(self.home, "key", pack, self.track,
                                          [dict(self.rows[0], text="The first light")],
                                          {0}, 0, lambda: not busy, lambda _: None, (None, {}), gpu=gpu)
        gpu.try_infer.assert_called_once()
        self.assertEqual(value, (None, {}))
        self.assertFalse((self.home / "key.json").exists())

    def test_cpu_recheck_is_limited_to_missing_japanese_rows(self):
        trace = (np.array([4., 4.5]), np.array([-1., -1.]))
        previous = [{"text": "歌", "start": 1., "end": 1.5}]
        words = [previous, []]
        pack = Mock()
        pack.files.return_value = (self.home / "model",)
        with (patch.object(japanese_ctc, "infer", return_value=object()) as infer,
              patch.object(japanese_ctc, "locate", return_value=(None, {1: trace})) as locate):
            merged, count = japanese_ctc.recover_missing(
                pack, self.track, self.rows, {0: trace, 1: trace}, words, 0, None, lambda: True)
        self.assertEqual(infer.call_args.kwargs["windows"], {0, 1})
        self.assertEqual(locate.call_args.kwargs["skip"], {0})
        self.assertIs(merged[0], previous)
        self.assertEqual(count, 1)
        self.assertEqual(len(merged[1]), 2)
