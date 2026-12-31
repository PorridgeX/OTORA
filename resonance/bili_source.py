"""BiliExtract's guest-only adapter for authorized, downloadable Bilibili submissions."""

import gzip
import io
import json
import math
import re
import threading
import urllib.error
import urllib.request
import zlib
from concurrent.futures import CancelledError
from dataclasses import dataclass
from http.client import HTTPException, HTTPResponse
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

from PIL import Image, ImageOps

from .bili_links import LinkError, VideoLink, parse_link

__all__ = [
    "AccessLimited", "BiliError", "LinkError", "Part", "Stream", "Tracks", "Video", "VideoLink",
    "check_cancel", "cover_bytes", "download", "get_tracks", "lookup", "parse_link",
]


class BiliError(RuntimeError):
    pass


class AccessLimited(BiliError):
    """Stop a queue instead of issuing more requests while access is restricted."""


HOME = "https://www.bilibili.com/"
AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
_HOSTS = ("bilibili.com", "bilivideo.com", "bilivideo.cn", "hdslb.com", "bilivideo.net",
          "upos-hz-mirrorakam.akamaized.net")
_NETWORK = (OSError, HTTPException, urllib.error.URLError)
_MAX_MEDIA = 512 * 1024 * 1024
_LIMITED = "B 站暂时限制了访问，请稍后重试。"
_RESTRICTED = "该投稿仅限试看或有播放限制，无法获取音频。"
_INVALID_URL = "视频地址不属于受支持的 B 站服务。"


def _https(url):
    if not isinstance(url, str) or len(url) > 16384 or re.search(r"[\x00-\x20\x7f]", url):
        raise BiliError(_INVALID_URL)
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise BiliError(_INVALID_URL) from exc
    host = parts.hostname or ""
    if (parts.scheme not in ("http", "https", "") or not re.fullmatch("[a-z0-9.-]+", host)
            or parts.netloc.lower() not in (host, host + ":443", host + ":80")
            or not any(host == base or host.endswith("." + base) for base in _HOSTS)):
        raise BiliError(_INVALID_URL)
    return urlunsplit(("https", host, parts.path, parts.query, ""))


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _https(newurl))


def _open(url, referer=HOME, timeout=12, extra=None):
    headers = {"User-Agent": AGENT, "Referer": referer, "Accept-Encoding": "identity",
               "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9"}
    headers.update(extra or {})
    req = urllib.request.Request(_https(url), headers=headers)
    return urllib.request.build_opener(_Redirect()).open(req, timeout=timeout)


def _read(url, *, referer=HOME, timeout=10, limit=6 * 1024 * 1024):
    with _open(url, referer, timeout) as resp:
        data = resp.read(limit + 1)
    if data.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
                data = compressed.read(limit + 1)
        except (EOFError, OSError, zlib.error) as exc:
            raise BiliError("读取 B 站数据失败，请稍后重试。") from exc
    if len(data) > limit:
        raise BiliError("返回的数据过大，请换一个视频试试。")
    return data


def _api(endpoint, *, referer=HOME, **params):
    url = "https://api.bilibili.com/x/" + endpoint + "?" + urlencode(params)
    try:
        reply = json.loads(_read(url, referer=referer))
    except urllib.error.HTTPError as exc:
        if exc.fp is not None:
            exc.close()
        if exc.code in (401, 403, 412, 429):
            raise AccessLimited(_LIMITED) from exc
        raise BiliError(f"B 站服务暂不可用（HTTP {exc.code}），请稍后重试。") from exc
    except _NETWORK as exc:
        raise BiliError("连接 B 站失败，请检查网络后重试。") from exc
    except (ValueError, EOFError, RecursionError) as exc:
        raise BiliError("未收到视频信息，请稍后再试。") from exc
    if not isinstance(reply, dict):
        raise BiliError("未收到视频信息，请稍后再试。")
    code = reply.get("code")
    if code in (-404, -400, 62002, 62004):
        raise BiliError("找不到这个视频，请确认链接正确且视频仍然公开。")
    if code in (-352, -412, -509, -799):
        raise AccessLimited(_LIMITED)
    if code in (-101, -403, 62012, 87007):
        raise BiliError("该视频需要登录或额外权限，目前仅支持公开的普通视频。")
    if type(code) is not int or code != 0 or not isinstance(reply.get("data"), dict):
        detail = f"（{code}）" if type(code) is int else ""
        raise BiliError(f"暂时无法读取视频{detail}，请稍后重试。")
    return reply["data"]


@dataclass(frozen=True)
class Part:
    cid: int
    name: str
    seconds: int


@dataclass(frozen=True)
class Video:
    bvid: str
    title: str
    author: str
    image: str
    parts: tuple[Part, ...]

    def part(self, page):
        if type(page) is not int or not 1 <= page <= len(self.parts):
            raise BiliError(f"这个视频只有 {len(self.parts)} 个分 P，请检查链接中的 p 参数。")
        return self.parts[page - 1]

    def label(self, page):
        if len(self.parts) == 1:
            return self.title
        return f"{self.title[:62]} - P{page} {self.part(page).name}"


def lookup(link: VideoLink) -> Video:
    key = link.identifier
    data = _api("web-interface/view", **({"bvid": key} if key.startswith("BV") else {"aid": key[2:]}))
    rights = data.get("rights")
    if not isinstance(rights, dict):
        raise BiliError("未能确认该投稿的下载权限。")
    if rights.get("is_stein_gate") or data.get("redirect_url"):
        raise BiliError("仅支持普通投稿视频，暂不支持互动视频、番剧或课程。")
    if any(rights.get(k) for k in ("pay", "ugc_pay", "arc_pay")):
        raise BiliError("这个视频包含付费内容，请使用 B 站官方客户端查看。")
    if data.get("is_preview") or data.get("is_drm") or rights.get("is_drm"):
        raise BiliError(_RESTRICTED)
    if rights.get("download") != 1:
        raise BiliError("该视频未开放下载，请选择其他已获授权的视频。")
    try:
        pages = data.get("pages") or [data]
        if not isinstance(pages, list) or len(pages) > 2000:
            raise ValueError
        parts = tuple(Part(int(p["cid"]), _label(p.get("part")), int(p.get("duration") or 0))
                      for p in pages)
        title = _label(data["title"])
        if not title or not re.fullmatch(r"BV[0-9A-Za-z]{10}", data["bvid"]):
            raise ValueError
        if any(not 0 < part.cid < 2**63 or not 0 <= part.seconds <= 86400 for part in parts):
            raise ValueError
        try:
            image = _https(data.get("pic"))
        except BiliError:
            image = ""
        video = Video(data["bvid"], title, _label((data.get("owner") or {}).get("name")), image, parts)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise BiliError("视频信息不完整，暂时无法解析。") from exc
    video.part(link.page)
    return video


def _label(value):
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f\x7f\ud800-\udfff]", "", value[:512]).strip()


def cover_bytes(url: str) -> bytes:
    """A missing or malformed optional cover should never block extraction."""
    if not url:
        return b""
    try:
        raw = _read(url, timeout=5)
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 25_000_000:
                return b""
            image.thumbnail((1024, 1024))
            out = io.BytesIO()
            ImageOps.exif_transpose(image).convert("RGB").save(out, "JPEG", quality=90)
            return out.getvalue()
    except (OSError, EOFError, ValueError, SyntaxError, HTTPException, BiliError,
            Image.DecompressionBombError):
        return b""


@dataclass(frozen=True)
class Stream:
    urls: tuple[str, ...]
    bitrate: int
    resolution: int


@dataclass(frozen=True)
class Tracks:
    audio: Stream | None
    video: Stream | None
    combined: Stream | None
    duration: float
    referer: str


def _stream(raw):
    urls = [raw.get("baseUrl") or raw.get("base_url") or raw.get("url")]
    backups = raw.get("backupUrl") or raw.get("backup_url")
    if isinstance(backups, list):
        urls.extend(backups[:4])
    valid = []
    for url in urls:
        try:
            valid.append(_https(url))
        except BiliError:
            continue
    if not valid:
        return None
    rate = raw.get("bandwidth")
    return Stream(tuple(dict.fromkeys(valid)), rate if type(rate) is int and rate > 0 else 0, 0)


def select_tracks(data, referer, duration):
    if data.get("is_preview") or data.get("is_drm") or data.get("need_pay"):
        raise BiliError(_RESTRICTED)
    try:
        length = float(data.get("timelength") or 0) / 1000 or duration
        if not math.isfinite(length) or not 0 <= length <= 86400:
            raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        raise BiliError("音频时长无效，无法播放。") from exc
    dash = data.get("dash")
    audios = dash.get("audio") if isinstance(dash, dict) else None
    candidates = []
    for raw in audios[:64] if isinstance(audios, list) else ():
        if not isinstance(raw, dict) or raw.get("is_drm"):
            continue
        stream = _stream(raw)
        if stream:
            aac = str(raw.get("codecs", "")).lower().startswith("mp4a")
            candidates.append((aac, stream))
    if candidates:
        # Prefer a standalone AAC stream for lossless repackaging into M4A.
        _, audio = max(candidates, key=lambda item: (item[0], item[1].bitrate))
        return Tracks(audio, None, None, length, referer)
    files = data.get("durl") or []
    if isinstance(files, list) and len(files) == 1 and isinstance(files[0], dict):
        if files[0].get("is_drm"):
            raise BiliError(_RESTRICTED)
        combined = _stream(files[0])
        if combined:
            return Tracks(None, None, combined, length, referer)
    elif files:
        raise BiliError("暂不支持此视频使用的旧版分段格式。")
    raise BiliError("没有可用的公开音轨，请检查投稿访问权限。")


def get_tracks(video: Video, page: int) -> Tracks:
    part = video.part(page)
    ref = VideoLink(video.bvid, page).url
    data = _api("player/playurl", referer=ref, bvid=video.bvid, cid=part.cid, qn=80, fnval=4048, fourk=1)
    return select_tracks(data, ref, part.seconds)


def check_cancel(cancel):
    if cancel.is_set():
        raise CancelledError()


def _payload_size(response):
    if response.status in (401, 403, 412, 429):
        raise AccessLimited(_LIMITED)
    headers = response.headers
    mime = headers.get_content_type()
    if not (mime.startswith(("audio/", "video/")) or mime in (
            "application/octet-stream", "binary/octet-stream", "application/mp4")):
        return None
    try:
        size = int(headers.get("Content-Length") or 0)
        if response.status == 206:
            interval = re.fullmatch(r"bytes 0-(\d+)/(\d+)", headers.get("Content-Range", ""))
            if not interval or int(interval[1]) + 1 != int(interval[2]):
                return None
            if size and size != int(interval[2]):
                return None
            size = int(interval[2])
        elif response.status != 200 or size < 0:
            return None
    except ValueError:
        return None
    if size > _MAX_MEDIA:
        raise BiliError("媒体文件超过 512 MiB，请选择较短的分 P。")
    return size


def download(stream: Stream, dest: Path, referer: str, cancel: threading.Event, report):
    """Flush to the caller's private buffer before reporting new playable bytes.

    Once a reader may be consuming the file we cannot truncate it for a retry.
    The caller owns cleanup on failure or cancellation.
    """
    for url in stream.urls:
        check_cancel(cancel)
        try:
            response = _open(url, referer, extra={"Range": "bytes=0-"})
        except urllib.error.HTTPError as exc:
            if exc.fp is not None:
                exc.close()
            if exc.code in (401, 403, 412, 429):
                raise AccessLimited(_LIMITED) from exc
            continue
        except _NETWORK:
            continue
        with response:
            check_cancel(cancel)
            size = _payload_size(response)
            if size is None:
                continue
            done = 0
            # A socket read(64 KiB) can wait for many packets on a slow link.
            # Publish each available chunk and check cancellation in between.
            receive = response.read1 if isinstance(response, HTTPResponse) else response.read
            with dest.open("wb") as out:
                while True:
                    check_cancel(cancel)
                    try:
                        block = receive(64 * 1024)
                    except _NETWORK:
                        break
                    check_cancel(cancel)
                    if not block:
                        if done and (not size or done == size):
                            return
                        break
                    if done + len(block) > _MAX_MEDIA:
                        raise BiliError("媒体文件超过 512 MiB，请选择较短的分 P。")
                    if size and done + len(block) > size:
                        break
                    out.write(block)
                    out.flush()
                    done += len(block)
                    report(done, size)
                if done:
                    check_cancel(cancel)
                    raise BiliError("音频传输中断，请检查网络并重试。")
    check_cancel(cancel)
    raise BiliError("音频请求失败或地址已失效，请检查网络并重新解析。")
