"""Simulate PyInstaller relaunches with a private library and one silent FLAC."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import av
import numpy as np

from resonance import api


class SceneCacheTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.root / "profile"
        self.cache = self.home / "cache" / "scenes"
        self.enterContext(patch.object(api.Player, "_run", lambda player: None))
        engine = self.enterContext(patch("resonance.player.Engine")).return_value
        engine.status.return_value = {
            "playing": False,
            "ended": False,
            "position": 0,
            "transitions": 0,
        }

    @contextmanager
    def launch(self, bundle, frozen=True):
        scenes = bundle / "assets" / "scenes"
        scenes.mkdir(parents=True)
        with av.open(str(scenes / "09.flac"), "w") as output:
            stream = output.add_stream("flac", rate=44100)
            stream.layout = "mono"
            frame = av.AudioFrame.from_ndarray(
                np.zeros((1, 4410), dtype=np.int16), format="s16", layout="mono"
            )
            frame.sample_rate = 44100
            for packet in stream.encode(frame) + stream.encode():
                output.mux(packet)
        (scenes / "09.lrc").write_text("[00:00.00]测试", encoding="utf-8")
        (scenes / "09.en.lrc").write_text("[00:00.00]Test", encoding="utf-8")
        runtime = SimpleNamespace(
            frozen=frozen, executable=str(self.root / "OTORA.exe")
        )
        with (
            patch.object(api, "ROOT", bundle),
            patch.object(api, "SCENES", scenes),
            patch.object(api, "sys", runtime),
        ):
            app = api.DesktopAPI(self.home, media=False)
            try:
                yield app
            finally:
                app._player.close()

    def add(self, app):
        self.assertTrue(app._call("scan", {"mode": "scenes"}))
        self.assertTrue(app._gate.acquire(timeout=5))
        app._gate.release()
        self.assertEqual(app._task["failed"], 0, app._task)
        (scene,) = app._summary()["scenes"]
        return scene

    def test_onefile_only_installs_on_request_and_survives_relaunch(self):
        with (
            TemporaryDirectory(dir=self.root) as first,
            self.launch(Path(first)) as app,
        ):
            self.assertFalse(self.cache.exists())
            self.assertEqual(app._summary()["scenes"], [])
            scene = self.add(app)
            self.assertEqual(Path(app._lib.get(scene)["path"]), self.cache / "09.flac")
            self.assertEqual(app._lib.folders(), [])
        self.assertFalse(Path(first).exists())
        with self.launch(self.root / "_MEI2") as app:
            self.assertEqual(app._summary()["scenes"], [scene])
            self.assertTrue((self.cache / "09.flac").is_file())
            self.assertTrue((self.cache / "09.en.lrc").is_file())
            lyrics = app._call("lyrics", {"id": scene})
            self.assertEqual(lyrics["lines"][0]["text"], "测试")
            self.assertFalse(lyrics["canSearch"])
            with patch.object(
                api.shutil, "copyfile", side_effect=AssertionError("unnecessary copy")
            ):
                self.assertEqual(self.add(app), scene)
            app._call("remove", {"scenes": True})
            self.assertEqual(app._lib.query_ids(), [])
        with self.launch(self.root / "_MEI3") as app:
            self.assertEqual(app._summary()["scenes"], [])

    def test_directory_and_development_builds_use_the_bundled_path(self):
        for folder, frozen in (("_internal", True), ("source", False)):
            with self.launch(self.root / folder, frozen) as app:
                scene = self.add(app)
                self.assertEqual(
                    Path(app._lib.get(scene)["path"]), api.SCENES / "09.flac"
                )
                self.assertFalse(self.cache.exists())
