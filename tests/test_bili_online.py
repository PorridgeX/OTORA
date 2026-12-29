"""Offline bridge integration with real files, isolated SQLite and silent transport."""

import json
import threading
import unittest
from contextlib import closing
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import av
import numpy as np
from mutagen.mp4 import MP4
from PIL import Image

from resonance import engine
from resonance.api import DesktopAPI
from resonance.bili_buffer import is_buffering
from resonance.player import Player
from tests.test_player import Clock

LINK = "https://www.bilibili.com/video/BV1234567890?p=2"
IMAGE = "https://example.hdslb.com/cover.jpg"
MEDIA = "https://example.bilivideo.com/audio.m4s"


def _audio():
    output = BytesIO()
    with av.open(
        output,
        "w",
        format="mp4",
        options={"movflags": "dash", "frag_duration": "1000000"},
    ) as mp4:
        stream = mp4.add_stream("aac", rate=44100)
        stream.layout = "stereo"
        rng = np.random.default_rng(0)
        for _ in range(16):
            data = rng.normal(0, 0.1, (2, 44100)).astype("float32")
            frame = av.AudioFrame.from_ndarray(data, format="fltp", layout="stereo")
            frame.sample_rate = 44100
            for packet in stream.encode(frame):
                mp4.mux(packet)
        for packet in stream.encode():
            mp4.mux(packet)
    return output.getvalue()


class BiliOnlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audio = _audio()
        cover = BytesIO()
        Image.new("RGB", (128, 128), "#dc5721").save(cover, "JPEG")
        cls.cover = cover.getvalue()

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "测试曲库"
        self.root.mkdir()
        self.enterContext(patch.object(Player, "_run", lambda p: None))
        self.clock = Clock()
        self.enterContext(patch("resonance.player.Engine", return_value=self.clock))
        self.enterContext(patch("resonance.player.migrate_device", return_value=None))
        self.enterContext(
            patch("resonance.bili_source._open", side_effect=self.response)
        )
        self.api = DesktopAPI(self.home, media=False)
        self.addCleanup(self.api._bili.close)
        self.addCleanup(self.api._player.close)
        self.api._bili.choose([self.root])
        self.video = {
            "bvid": "BV1234567890",
            "title": "测试投稿",
            "owner": {"name": "测试作者"},
            "rights": {"download": 1},
            "pic": IMAGE,
            "pages": [{"cid": i, "part": f"分段 {i}", "duration": 16} for i in (1, 2)],
        }
        self.view_code = 0
        self.requested = []
        self.transfers = 0
        self.hold_at = 192 * 1024
        self.buffering = threading.Event()
        self.resume = threading.Event()
        self.resume.set()
        self.addCleanup(self.resume.set)

    def response(self, url, *args, **kwargs):
        if url == IMAGE:
            return BytesIO(self.cover)
        if url == MEDIA:
            self.transfers += 1
            response = BytesIO(self.audio)
            response.status = 200
            response.headers = Message()
            response.headers["Content-Type"] = "audio/mp4"
            response.headers["Content-Length"] = str(len(self.audio))
            read = response.read

            def receive(n):
                if response.tell() >= self.hold_at:
                    self.buffering.set()
                    if not self.resume.wait(5):
                        raise TimeoutError("test stalled")
                return read(n)

            response.read = receive
            return response
        parts = urlsplit(url)
        if parts.path == "/x/web-interface/view":
            reply = {"code": self.view_code, "data": self.video}
        elif parts.path == "/x/player/playurl":
            self.requested.append(parse_qs(parts.query)["cid"][0])
            reply = {
                "code": 0,
                "data": {"dash": {"audio": [{"baseUrl": MEDIA, "codecs": "mp4a"}]}},
            }
        else:
            raise AssertionError(url)
        return BytesIO(json.dumps(reply).encode())

    def call(self, op, **params):
        result = self.api.invoke(op, params)
        self.assertNotIn("error", result)
        return result["data"]

    def start(self, action, **params):
        job = self.call("bili", action=action, **params)
        self.assertTrue(job["busy"])
        return job["serial"]

    def wait(self, serial):
        self.api._bili._worker.join(5)
        job = self.call("bili", action="status", serial=serial)
        self.assertFalse(job["busy"], job)
        return job

    def run_job(self, action, **params):
        job = self.wait(self.start(action, **params))
        self.assertNotIn("error", job)
        return job

    def lookup(self):
        info = self.run_job("lookup", link=LINK)["video"]
        self.assertEqual((info["artist"], info["page"]), ("测试作者", 2))
        self.assertEqual(info["parts"][1]["seconds"], 16)
        self.assertTrue(info["cover"].startswith("file:"))
        return {
            "token": info["token"],
            "page": info["page"],
            "title": "测试片段",
            "artist": "新歌手",
        }

    def test_listen_then_save_reuses_buffer_indexes_audio_and_preserves_artwork(self):
        params = self.lookup()
        self.assertEqual(self.call("discover", limit=4)["total"], 0)
        self.resume.clear()
        serial = self.start("listen", **params)
        self.assertTrue(self.buffering.wait(3))
        state = self.call("status")
        self.assertTrue(state["playing"])
        track = state["track"]
        self.assertTrue(track["online"])
        tid = track["id"]
        self.assertLess(tid, 0)
        self.assertTrue(is_buffering(track["path"]))
        # Exercise the actual playback decoder without opening an output device.
        active = engine._Track(track["path"], start=1.25)
        session = engine._Session(active, False, engine._Settings())
        session.rate, session.channels = 48000, 2
        with closing(engine._decode(active, session)) as decoder:
            self.assertIsNone(next(decoder))
            self.assertEqual(active.duration, 16)
            self.assertGreater(len(next(decoder)), 0)
        self.assertEqual(self.call("wave", id=tid), [])
        self.assertFalse(self.call("lyrics", id=tid)["canSearchOnline"])
        self.assertEqual(self.call("tracks")["total"], 0)
        self.assertTrue(self.call("covers", ids=[tid])[tid].startswith("file:"))
        with self.assertRaises(ValueError):
            self.api._call("favorite", {"id": tid, "value": True})
        self.resume.set()
        self.assertEqual(self.wait(serial)["preview"], tid)
        self.assertFalse(is_buffering(track["path"]))
        self.assertGreater(len(self.call("wave", id=tid)), 0)
        saved = self.run_job("audio", **params)
        self.assertGreater(saved["trackId"], 0)
        self.assertEqual(self.call("discover", limit=4)["total"], 1)
        local = self.call("track", id=saved["trackId"])
        self.assertEqual((local["title"], local["artist"]), ("测试片段", "新歌手"))
        folder = self.root / "新歌手"
        self.assertEqual(Path(local["path"]), folder / "测试片段.m4a")
        self.assertGreater(local["duration"], 15)
        art = self.run_job("cover", **params)
        self.assertEqual(
            (folder / art["file"]).read_bytes(), MP4(local["path"])["covr"][0]
        )
        self.assertEqual(self.requested, ["2"])
        self.assertEqual(self.transfers, 1)
        self.assertEqual(self.call("status")["track"]["id"], tid)
        self.assertEqual(self.clock.loads, 1)

    def test_cancel_after_playback_starts_unregisters_and_removes_preview(self):
        params = self.lookup()
        self.resume.clear()
        serial = self.start("listen", **params)
        self.assertTrue(self.buffering.wait(3))
        track = self.call("status")["track"]
        with self.assertRaises(ValueError):
            self.api._call("bili", dict(action="audio", **params))
        self.call("bili", action="cancel", serial=serial)
        self.resume.set()
        self.assertTrue(self.wait(serial)["cancelled"])
        self.assertFalse(is_buffering(track["path"]))
        self.assertFalse(Path(track["path"]).exists())
        self.assertIsNone(self.call("track", id=track["id"]))
        self.assertEqual(self.call("queue")["total"], 0)
        self.assertEqual(self.call("tracks")["total"], 0)
        self.assertLess(self.run_job("listen", **params)["preview"], 0)
        self.assertEqual(self.transfers, 2)

    def test_stale_token_invalid_page_and_format_never_start_download(self):
        stale = self.lookup()
        current = self.lookup()
        for request in [
            dict(action="listen", **stale),
            {"action": "cancel", "serial": 1},
        ]:
            with self.assertRaises(ValueError):
                self.api._call("bili", request)
        for bad in [{"page": 3}, {"format": "wav"}, {"artist": "  "}]:
            result = self.wait(self.start("audio", **(current | bad)))
            self.assertTrue(result["error"])
        self.assertEqual(self.requested, [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_switching_to_local_track_before_buffer_is_ready_keeps_local_playback(self):
        params = self.lookup()
        path = self.root / "本地.mp4"
        path.write_bytes(self.audio)
        tid = self.api._index_download(path)
        self.assertTrue(tid)
        self.hold_at = 0
        self.resume.clear()
        serial = self.start("listen", **params)
        self.assertTrue(self.buffering.wait(3))
        self.call("start", id=tid)
        self.resume.set()
        self.assertTrue(self.wait(serial)["cancelled"])
        self.assertEqual(self.call("status")["track"]["id"], tid)
        self.assertEqual(self.call("queue")["total"], 1)
        self.assertEqual(self.clock.loads, 1)

    def test_change_part_does_not_reuse_another_parts_bytes(self):
        params = self.lookup()
        first = self.run_job("listen", **params)["preview"]
        params["page"] = 1
        second = self.run_job("listen", **params)["preview"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.requested, ["2", "1"])
        self.assertEqual(self.call("status")["track"]["id"], second)
        self.assertEqual(self.call("queue")["total"], 1)
        self.assertIsNone(self.call("track", id=first))

    def test_denied_lookup_does_not_fetch_media(self):
        self.view_code = -412
        job = self.wait(self.start("lookup", link=LINK))
        self.assertTrue(job["limited"])
        self.view_code = 0
        self.video["rights"]["download"] = 0
        job = self.wait(self.start("lookup", link=LINK))
        self.assertIn("未开放下载", job["error"])
        self.assertEqual(self.transfers, 0)
        self.assertEqual(self.clock.loads, 0)

    def test_unsafe_names_stay_inside_selected_root_without_overwriting(self):
        params = self.lookup() | {"artist": r"..\..\越界", "title": "../NUL"}
        folder = Path(self.call("bili", action="target", artist=params["artist"]))
        self.assertEqual(folder.resolve().parent, self.root)
        first = self.run_job("cover", **params)["file"]
        second = self.run_job("cover", **params)["file"]
        self.assertNotEqual(first, second)
        for name in [first, second]:
            self.assertEqual((folder / name).resolve(strict=True).parent, folder)
        self.assertEqual(self.transfers, 0)
