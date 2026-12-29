"""Offline checks for public metadata, stream choice and CDN transfers."""

import gzip
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from resonance import bili_source as bili
from resonance.bili_source import LinkError, VideoLink, parse_link

BV = "BV1aC412c7md"
REF = VideoLink(BV, 2).url
CDN = "https://a.bilivideo.com/"
VIEW = {
    "rights": {"download": 1}, "bvid": BV, "title": "测试投稿", "owner": {"name": "测试用户"},
    "pages": [{"cid": 10, "part": "上", "duration": 15},
              {"cid": 20, "part": "下", "duration": 35}],
}


def api_reply(data):
    body = json.dumps({"code": 0, "data": data}).encode()
    return io.BytesIO(gzip.compress(body))


class LinkTests(unittest.TestCase):
    def test_ids(self):
        for source, expected in [
            ("  bv1aC412c7md  ", VideoLink("BV1aC412c7md")),
            ("AV00012?p=3", VideoLink("av12", 3)),
            ("视频:av123?p=4#reply", VideoLink("av123", 4)),
            ("视频号是 BV1aC412c7md。", VideoLink("BV1aC412c7md")),
        ]:
            with self.subTest(source=source):
                self.assertEqual(parse_link(source), expected)
        self.assertEqual(VideoLink("av12").url, "https://www.bilibili.com/video/av12/?p=1")

    def test_video_urls(self):
        for source in [
            "https://www.bilibili.com/video/BV1aC412c7md/?p=2&vd_source=123#reply",
            "【分享】哔哩哔哩 https://m.bilibili.com/video/BV1aC412c7md?p=2。请看",
            "(http://BILIBILI.com/video/BV1aC412c7md?t=30&p=2)",
            "www.bilibili.com/video/BV1aC412c7md/?p=02",
            "//m.bilibili.com/video/BV1aC412c7md?p=2",
            "视频:https://www.bilibili.com/video/BV1aC412c7md?p=2",
        ]:
            with self.subTest(source=source):
                self.assertEqual(parse_link(source).url, "https://www.bilibili.com/video/BV1aC412c7md/?p=2")

    def test_rejects_non_video_or_ambiguous_inputs(self):
        for source in [
            "", "BV12345", "BV1aC412c7md6", "av0", "av111abc",
            "https://live.bilibili.com/123", "https://www.bilibili.com/bangumi/play/ep12",
            "https://www.bilibili.com/video/BV1aC412c7md/index/av123",
            "https://evil.test/?u=https://www.bilibili.com/video/av1",
            "evil.test/video/BV1aC412c7md",
            "ftp://b23.tv/abc", "https://b23.tv:8080/abc", "https://b23.tv.evil.test/abc",
            "https://b23.tv@127.0.0.1/abc", "https://[invalid",
            "https://b23.tv/../admin",
        ]:
            with self.subTest(source=source), self.assertRaises(LinkError):
                parse_link(source, resolve_short=lambda _: self.fail("Unexpected request"))

    def test_bad_page(self):
        for value in ("", "-1", "0", "2.2", "x", "1&p=2", "1234567"):
            with self.subTest(value=value), self.assertRaisesRegex(LinkError, "分 P"):
                parse_link(f"https://www.bilibili.com/video/av12?p={value}")

    def test_short_link_chain(self):
        resolver = Mock(side_effect=["//bilibili.tv/xyz", "https://www.bilibili.com/video/av12?p=4"])
        result = parse_link("【标题】来自哔哩哔哩 http://b23.tv/a_B3?share_source=x", resolve_short=resolver)
        self.assertEqual(result, VideoLink("av12", 4))
        self.assertEqual([call.args[0] for call in resolver.call_args_list],
                         ["https://b23.tv/a_B3", "https://bilibili.tv/xyz"])

    def test_short_link_request_does_not_follow_untrusted_redirect(self):
        with patch("resonance.bili_links.HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.status = 302
            response.getheader.return_value = "https://other.test/video/av12"
            with self.assertRaises(LinkError):
                parse_link("b23.tv/AbCde")
            connection.assert_called_once_with("b23.tv", timeout=8)
            connection.return_value.close.assert_called_once()

    def test_short_link_handles_loops_network_errors_and_non_videos(self):
        for target in ("https://b23.tv/abc", "https://space.bilibili.com/12", TimeoutError()):
            resolver = Mock(side_effect=[target])
            with self.subTest(target=target), self.assertRaises(LinkError):
                parse_link("b23.tv/abc", resolve_short=resolver)
            resolver.assert_called_once()


class MetadataTests(unittest.TestCase):
    @patch("resonance.bili_source._open")
    def test_av_to_bv_and_playurl_for_second_part(self, request):
        request.side_effect = [api_reply(VIEW), api_reply({"durl": [{"url": CDN + "file"}]})]
        video = bili.lookup(VideoLink("av123", 2))
        self.assertEqual(video.author, "测试用户")
        self.assertEqual(video.label(2), "测试投稿 - P2 下")
        self.assertEqual(video.part(2), bili.Part(20, "下", 35))
        tracks = bili.get_tracks(video, 2)
        self.assertEqual(tracks.duration, 35)
        self.assertEqual(tracks.referer, REF)
        view, play = request.call_args_list
        self.assertEqual(parse_qs(urlsplit(view.args[0]).query), {"aid": ["123"]})
        query = parse_qs(urlsplit(play.args[0]).query)
        self.assertEqual(query["cid"], ["20"])
        self.assertEqual(query["bvid"], [BV])
        self.assertEqual(play.args[1], REF)

    @patch("resonance.bili_source._read")
    def test_bv_single_part_and_bad_page(self, read):
        read.return_value = json.dumps({"code": 0, "data": {
            "rights": {"download": 1}, "title": "单集", "bvid": BV, "cid": 42, "duration": 8,
        }}).encode()
        video = bili.lookup(VideoLink(BV))
        self.assertIn("bvid=" + BV, read.call_args.args[0])
        self.assertEqual(video.label(1), "单集")
        self.assertEqual(video.part(1).cid, 42)
        for page in (0, -1, 2, True, "1"):
            with self.subTest(page=page), self.assertRaises(bili.BiliError):
                bili.lookup(VideoLink(BV, page))

    @patch("resonance.bili_source._api")
    def test_paid_interactive_and_download_restrictions(self, api):
        for rights in (None, {}, {"download": 0}, {"download": "0"}, {"download": 1, "pay": 1},
                       {"download": 1, "arc_pay": 1}, {"download": 1, "ugc_pay": 1},
                       {"download": 1, "is_stein_gate": 1}):
            api.return_value = VIEW | {"rights": rights}
            with self.subTest(rights=rights), self.assertRaises(bili.BiliError):
                bili.lookup(VideoLink(BV))
        api.return_value = VIEW | {"redirect_url": "https://www.bilibili.com/bangumi/play/ep1"}
        with self.assertRaises(bili.BiliError):
            bili.lookup(VideoLink(BV))

    @patch("resonance.bili_source._read")
    def test_api_errors_become_actionable_messages(self, read):
        for source, hint in [
            (b'{"code":-404}', "找不到"), (b'{"code":-352}', "限制"),
            (b'{"code":-101}', "权限"), (b'{"code":123,"message":"unavailable"}', "123"),
            (b"<html>", "视频信息"), (TimeoutError(), "网络"),
            (HTTPError(CDN, 429, "", {}, None), "限制"),
            (HTTPError(CDN, 503, "", {}, None), "503"),
        ]:
            read.side_effect = [source]
            with self.subTest(source=source), self.assertRaisesRegex(bili.BiliError, hint):
                bili.lookup(VideoLink(BV))

    @patch("resonance.bili_source._read")
    def test_invalid_json_structure_and_incomplete_view_data(self, read):
        for reply in [
            [], None, {"code": 0, "data": None}, {"code": 0, "data": {}},
            {"code": 0, "data": {"bvid": BV, "cid": 1}},
            {"code": 0, "data": VIEW | {"pages": [{"part": "无 cid"}]}},
            {"code": 0, "data": VIEW | {"pages": [{"cid": "invalid"}]}},
        ]:
            read.return_value = json.dumps(reply).encode()
            with self.subTest(reply=reply), self.assertRaises(bili.BiliError):
                bili.lookup(VideoLink(BV))

    def test_decompression_limit_and_optional_cover_failure(self):
        with (patch("resonance.bili_source._open", return_value=io.BytesIO(gzip.compress(b"a" * 500))),
              self.assertRaises(bili.BiliError)):
            bili._read(CDN, limit=64)
        with patch("resonance.bili_source._read", side_effect=[TimeoutError(), b"invalid"]):
            self.assertEqual(bili.cover_bytes(CDN), b"")
            self.assertEqual(bili.cover_bytes(CDN), b"")

    @patch("resonance.bili_source._read")
    def test_cover_conversion_to_jpeg(self, read):
        read.return_value = (Path(__file__).resolve().parents[1] / "ui" / "tray-dark.png").read_bytes()
        self.assertTrue(bili.cover_bytes(CDN).startswith(b"\xff\xd8"))


class StreamTests(unittest.TestCase):
    def test_prefer_aac_audio_and_skip_video(self):
        audio = [
            {"baseUrl": CDN + codec, "codecs": codec, "bandwidth": rate}
            for codec, rate in [("mp4a.40.2", 192000), ("opus", 300000), ("mp4a.40.5", 96000)]
        ]
        audio += [{"baseUrl": "https://example.org/media"}, None]
        tracks = bili.select_tracks({"dash": {"audio": audio, "video": audio}, "timelength": 31250}, REF, 30)
        self.assertEqual(tracks.duration, 31.25)
        self.assertEqual(tracks.audio.urls, (CDN + "mp4a.40.2",))
        self.assertEqual(tracks.audio.bitrate, 192000)
        self.assertIsNone(tracks.video)
        self.assertIsNone(tracks.combined)

    def test_combined_and_single_tracks_keep_valid_mirrors_in_order(self):
        raw = {"url": "http://a.bilivideo.com/file?q=1#frag",
               "backup_url": [CDN + "file?q=1", "https://other.test/a", "//b.bilivideo.cn/file"]}
        combined = bili.select_tracks({"durl": [raw]}, REF, 7)
        self.assertEqual(combined.combined.urls, (CDN + "file?q=1", "https://b.bilivideo.cn/file"))

    def test_restricted_empty_and_segmented_responses(self):
        file = {"url": CDN}
        for data in ({}, {"dash": {"video": [file]}}, {"need_pay": 1, "durl": [file]},
                     {"is_drm": 1, "durl": [file]}, {"is_preview": 1, "durl": [file]},
                     {"durl": [file, file]}, {"dash": {"audio": [{"baseUrl": "https://bad.test"}]}}):
            with self.subTest(data=data), self.assertRaises(bili.BiliError):
                bili.select_tracks(data, REF, 7)

    def test_media_addresses_and_redirects(self):
        self.assertEqual(bili._https("http://i.hdslb.com:80/a"), "https://i.hdslb.com/a")
        for url in ("file:///tmp/a", "https://notbilivideo.com/a", "https://bilivideo.com.evil.test",
                    "http://127.0.0.1/a", "https://user@bilibili.com/a", "https://a.bilivideo.cn:8080/"):
            with self.subTest(url=url), self.assertRaises(bili.BiliError):
                bili._Redirect().redirect_request(None, None, 302, "", {}, url)


class Response(io.BytesIO):
    def __init__(self, body, status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for key, value in {"Content-Type": "video/mp4", **headers}.items():
            self.headers[key] = value


class DownloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "测试.tmp"
        self.cancel = threading.Event()
        self.report = Mock()
        self.request = self.enterContext(patch("resonance.bili_source._open"))

    def transfer(self, *responses):
        self.request.side_effect = responses
        urls = tuple(CDN + str(i) for i in range(len(responses)))
        bili.download(bili.Stream(urls, 0, 0), self.path, REF, self.cancel, self.report)

    def test_timeout_and_invalid_headers_retry_before_writing(self):
        complete = Response(b"done", 206, **{"Content-Range": "bytes 0-3/4"})
        invalid = Response(b"bad", **{"Content-Length": "invalid"})
        self.transfer(TimeoutError(), invalid, complete)
        self.assertEqual(self.path.read_bytes(), b"done")
        self.assertEqual(self.report.call_args.args, (4, 4))
        self.assertTrue(invalid.closed and complete.closed)
        self.request.assert_called_with(CDN + "2", REF, extra={"Range": "bytes=0-"})

    def test_started_buffer_is_visible_and_not_replaced(self):
        broken = Response(b"")
        broken.read = Mock(side_effect=[b"start", ConnectionResetError()])
        self.report.side_effect = lambda *_: self.assertEqual(self.path.read_bytes(), b"start")
        with self.assertRaisesRegex(bili.BiliError, "中断"):
            self.transfer(broken, Response(b"other"))
        self.request.assert_called_once()
        self.report.assert_called_once_with(5, 0)
        self.assertEqual(self.path.read_bytes(), b"start")

    def test_limited_does_not_request_mirrors(self):
        with self.assertRaises(bili.AccessLimited):
            self.transfer(HTTPError(CDN, 429, "", {}, None), Response(b"other"))
        self.request.assert_called_once()

    @patch("resonance.bili_source._MAX_MEDIA", 3)
    def test_reject_oversized_body_even_when_length_is_unknown(self):
        for headers in ({"Content-Length": "4"}, {}):
            with self.subTest(headers=headers), self.assertRaisesRegex(bili.BiliError, "512"):
                self.transfer(Response(b"data", **headers))
        self.report.assert_not_called()

    def test_reject_non_media_empty_and_incomplete_files(self):
        for response in [
            Response(b""), Response(b"denied", 403), Response(b"error", **{"Content-Type": "text/html"}),
            Response(b"abc", **{"Content-Length": "4"}), Response(b"abc", 206),
            Response(b"abc", 206, **{"Content-Range": "bytes 1-3/4"}),
            Response(b"abc", 206, **{"Content-Range": "bytes 0-2/8"}),
        ]:
            with self.subTest(headers=response.headers), self.assertRaises(bili.BiliError):
                self.transfer(response)
            self.assertTrue(response.closed)

    def test_cancel_before_start_and_during_transfer(self):
        self.cancel.set()
        with self.assertRaises(CancelledError):
            self.transfer(TimeoutError())
        self.request.assert_not_called()
        self.cancel.clear()
        self.report.side_effect = lambda *_: self.cancel.set()
        response = Response(b"x" * 300000)
        with self.assertRaises(CancelledError):
            self.transfer(response, TimeoutError())
        self.request.assert_called_once()
        self.assertTrue(response.closed)


if __name__ == "__main__":
    unittest.main()
