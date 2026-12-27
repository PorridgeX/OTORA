"""Isolated portrait lookup, cache and bridge tests. No media or network."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from resonance import portraits
from resonance.api import DesktopAPI


NAME = "纸桥 Studio"
MID = "Aa1234567890Bb"
QQ = f"https://y.gtimg.cn/music/photo_new/T001R150x150M000{MID}_2.jpg"
NET = "https://p3.music.126.net/ABcd_ef-123=/45678.jpg"


def response(qq, *rows):
    result = (
        {"data": {"singer": {"itemlist": rows}}}
        if qq
        else {"result": {"artists": rows}}
    )
    return json.dumps(result).encode()


def image(size=(360, 280), color="navy"):
    data = BytesIO()
    Image.new("RGBA", size, color).save(data, "PNG")
    return data.getvalue()


class PortraitTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.read = stack.enter_context(
            patch.object(portraits, "_read", return_value=b"{}")
        )
        self.cache = portraits.ArtistPortraits(self.home)
        stack.callback(self.wait_idle)

    def wait_idle(self):
        # Finish all workers before removing the network mock or temp folder.
        end = time.monotonic() + 4
        while self.cache._workers:
            if time.monotonic() >= end:
                self.fail("Portrait worker did not stop")
            time.sleep(0.005)

    def test_names_skip_placeholders_paths_and_bad_types_and_limit_batch(self):
        for invalid in (None, NAME, {NAME: True}):
            with self.assertRaises(ValueError):
                self.cache.names(invalid)
        names = [
            "",
            "  ",
            "未知艺术家",
            " UnKNown Artist ",
            "群星",
            "佚名",
            "a" * 121,
            r"C:\sample",
            "file:local",
            "https://example.invalid",
            "../x",
            "x\0y",
            "x\ny",
            "\ud800",
            None,
            42,
            {},
            [],
        ]
        for value in names:
            with self.subTest(value=value):
                self.assertEqual(self.cache.names([value, NAME, NAME]), [NAME])
        many = [str(i) for i in range(20)]
        self.assertEqual(self.cache.names(many), many[:12])

    def test_profiles_use_only_exact_normalized_artist_and_allowlisted_image(self):
        for qq, row, url in (
            (True, dict(mid=MID, pic=QQ), QQ.replace("150x150", "800x800")),
            (False, dict(img1v1Url=NET), NET),
        ):
            with self.subTest(qq=qq):
                self.read.return_value = response(
                    qq,
                    None,
                    dict(row, name=NAME + " Live"),
                    dict(row, name="  纸桥 Ｓtudio "),
                )
                host, path = portraits._profile(NAME, qq)
                self.assertEqual("https://" + host + path, url)
                provider, query, limit = self.read.call_args.args
                self.assertEqual(provider, "c.y.qq.com" if qq else "music.163.com")
                self.assertEqual(
                    parse_qs(urlsplit(query).query)["key" if qq else "s"], [NAME]
                )
                self.assertLessEqual(limit, 256 * 1024)
                self.read.return_value = response(qq, dict(row, name=NAME + " Live"))
                self.assertIsNone(portraits._profile(NAME, qq))

    def test_reject_untrusted_urls_default_ids_and_ambiguous_names(self):
        qq = dict(name=NAME, mid=MID, pic=QQ)
        other = "Bb9876543210Aa"
        net = dict(name=NAME, img1v1Url=NET)
        for provider, rows in (
            (True, [dict(qq, pic=QQ.replace("cn/", "cn.invalid/"))]),
            (True, [dict(qq, mid=other)]),
            (True, [dict(qq, pic=QQ + "?redirect=1")]),
            (True, [qq, dict(qq, mid=other, pic=QQ.replace(MID, other))]),
            (False, [dict(net, img1v1Url=NET.replace("net/", "net.invalid/"))]),
            (False, [dict(net, img1v1Url="file:///tmp/image.jpg")]),
            (False, [dict(net, img1v1Url=NET.replace("45678", "5639395138885805"))]),
            (False, [net, dict(net, img1v1Url=NET.replace("45678", "1234"))]),
        ):
            with self.subTest(rows=rows):
                self.read.return_value = response(provider, *rows)
                self.assertIsNone(portraits._profile(NAME, provider))

    def test_offline_cache_survives_restart_for_both_sizes(self):
        self.cache.store(NAME, image((840, 960), (1, 2, 3, 0)), NET)
        cache = portraits.ArtistPortraits(self.home, enabled=False)
        for big, size in ((True, 720), (False, 144)):
            path = cache.path(NAME, big)
            alias = "  纸桥 ＳTUDIO "
            self.assertEqual(cache.get([alias], big, True), {alias: path.as_uri()})
            with Image.open(path) as photo:
                self.assertEqual(
                    (photo.format, photo.mode, photo.size),
                    ("JPEG", "RGB", (size, size)),
                )
                self.assertGreater(min(photo.getpixel((0, 0))), 230)
        details = json.loads(
            cache.path(NAME).with_suffix(".json").read_text(encoding="utf-8")
        )
        self.assertEqual(details, {"name": NAME, "source": NET})
        self.assertFalse(list(cache.folder.glob("*.part")))
        self.read.assert_not_called()

    def test_invalid_images_do_not_overwrite_cache(self):
        good = image()
        self.cache.store(NAME, good, NET)
        original = {p: p.read_bytes() for p in self.cache.folder.iterdir()}
        for bad in (b"not a photo", image((199, 320)), image((601, 200))):
            with self.assertRaises((ValueError, OSError)):
                self.cache.store(NAME, bad, QQ)
        with patch.object(portraits, "_QQ_DEFAULT", sha256(good).hexdigest()):
            with self.assertRaises(ValueError):
                self.cache.store(NAME, good, QQ)
        self.assertEqual(
            {p: p.read_bytes() for p in self.cache.folder.iterdir()}, original
        )

    def test_fallback_on_invalid_image_then_offline_hit(self):
        self.read.side_effect = [
            response(True, dict(name=NAME, pic=QQ, mid=MID)),
            b"bad image",
            response(False, dict(name=NAME, picUrl=NET)),
            image(),
        ]
        self.assertEqual(self.cache.get([NAME], False, True), {NAME: "pending"})
        self.wait_idle()
        path = self.cache.path(NAME)
        self.assertEqual(self.cache.get([NAME], True, False), {NAME: path.as_uri()})
        with Image.open(path) as photo:
            self.assertEqual(photo.size, (280, 280))
        self.assertEqual(
            [c.args[0] for c in self.read.call_args_list],
            ["c.y.qq.com", "y.gtimg.cn", "music.163.com", "p3.music.126.net"],
        )

    def test_disable_while_searching_drops_pending_work_and_prevents_download(self):
        started, release = Event(), Event()

        def slow(*args):
            started.set()
            release.wait(3)
            return response(True, dict(name=NAME, mid=MID, pic=QQ))

        self.read.side_effect = slow
        try:
            self.cache.get([NAME], True, True)
            self.assertTrue(started.wait(2))
            self.cache.enable(False)
            self.assertEqual(self.cache.get(["小组"], True, True), {"小组": None})
        finally:
            release.set()
        self.wait_idle()
        self.read.assert_called_once()
        self.assertFalse(self.cache.folder.exists())

    def test_misses_are_throttled_after_both_providers_fail(self):
        self.read.side_effect = OSError("offline")
        with patch.object(portraits, "time") as clock:
            clock.monotonic.return_value = 100
            self.cache.get([NAME], False, True)
            self.wait_idle()
            self.assertEqual(self.read.call_count, 2)
            self.assertEqual(
                self.cache.get([NAME.lower()], True, True), {NAME.lower(): None}
            )
            self.assertEqual(self.read.call_count, 2)
            clock.monotonic.return_value += 601
            self.assertEqual(self.cache.get([NAME], True, True)[NAME], "pending")
            self.wait_idle()
            self.assertEqual(self.read.call_count, 4)

    def make_api(self):
        # Index synthetic metadata only. Never construct a player or probe audio.
        with patch("resonance.api.Player") as player:
            player.return_value.settings = {"artistPhotos": True}
            player.return_value.update.side_effect = player.return_value.settings.update
            api = DesktopAPI(self.home, media=False)
        self.cache = api._portraits
        self.folder = self.home / "test-folder"
        self.folder.mkdir()
        (self.folder / "test.flac").touch()
        labels = dict(
            title="测试",
            artist=NAME,
            album="测试专辑",
            albumArtist=NAME,
            genre="",
            year=0,
            trackNumber=1,
            discNumber=1,
        )
        media = dict(
            duration=5,
            format="FLAC",
            sampleRate=48000,
            channels=2,
            bitDepth=16,
            bitrate=0,
            lossless=1,
            gainDb=0,
        )
        with patch("resonance.library._probe", return_value=(labels, media)):
            self.assertEqual(api._lib.scan([self.folder])["added"], 1)
        return api

    def test_bridge_requires_online_permission_and_visible_artist(self):
        api = self.make_api()
        request = {"names": [NAME, "不存在", "https://example.invalid"]}
        for opt in ({}, {"online": "true"}, {"online": 1}, {"online": False}):
            self.assertEqual(
                api._call("artistPortraits", {**request, **opt}), {NAME: None}
            )
        request["online"] = True
        api._call("config", {"artistPhotos": False})
        self.assertFalse(self.cache.enabled)
        self.assertEqual(api._call("artistPortraits", request), {NAME: None})
        api._call("config", {"artistPhotos": True})
        self.assertTrue(self.cache.enabled)
        api._lib.exclude_folder(self.folder, True)
        self.assertEqual(api._call("artistPortraits", request), {})
        self.read.assert_not_called()

    def test_duplicate_requests_do_not_block_reads_or_replace_album_art(self):
        api = self.make_api()
        self.cache.store("缓存", image(), NET)
        (self.folder / "cover.png").write_bytes(image(color="red"))
        started, release = Event(), Event()

        def slow(host, path, limit):
            if host == "c.y.qq.com":
                started.set()
                release.wait(4)
                return response(True, dict(name=NAME, mid=MID, pic=QQ))
            return image()

        self.read.side_effect = slow
        request = {"names": [NAME], "online": True}
        album = {"ids": api._lib.query_ids(), "big": True}
        with (
            ThreadPoolExecutor(max_workers=4) as pool,
            patch("resonance.library._embedded", return_value=None),
        ):
            try:
                first = pool.submit(api._call, "artistPortraits", request)
                self.assertTrue(started.wait(2))
                self.assertEqual(first.result(timeout=1), {NAME: "pending"})
                duplicates = [
                    pool.submit(self.cache.get, [NAME.lower()], bool(i % 2), True)
                    for i in range(8)
                ]
                covers = pool.submit(api._call, "covers", album).result(timeout=1)
                cached = pool.submit(self.cache.get, ["缓存"], False, True).result(
                    timeout=1
                )
                self.assertEqual(
                    cached["缓存"], self.cache.path("缓存", False).as_uri()
                )
                for duplicate in duplicates:
                    self.assertEqual(
                        duplicate.result(timeout=1), {NAME.lower(): "pending"}
                    )
                original = {p: p.read_bytes() for p in api._lib.covers.iterdir()}
                self.assertTrue(original)
                self.read.assert_called_once()
            finally:
                release.set()
            self.wait_idle()
            self.assertEqual(api._call("covers", album), covers)
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(
            api._call("artistPortraits", request)[NAME],
            self.cache.path(NAME, False).as_uri(),
        )
        self.assertEqual(
            {p: p.read_bytes() for p in api._lib.covers.iterdir()}, original
        )
