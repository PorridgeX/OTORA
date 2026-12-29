"""Parse Bilibili video links without forwarding share tokens or following arbitrary URLs."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from urllib.parse import parse_qs, urljoin, urlsplit


class LinkError(ValueError):
    """An invalid or unavailable video link, formatted for display."""


@dataclass(frozen=True)
class VideoLink:
    identifier: str
    page: int = 1

    @property
    def url(self) -> str:
        return f"https://www.bilibili.com/video/{self.identifier}/?p={self.page}"


_VIDEO_HOSTS = {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}
_SHORT_HOSTS = {"b23.tv", "www.b23.tv", "bilibili.tv", "www.bilibili.tv"}
_ID = r"(?:BV[0-9A-Za-z]{10}|av[0-9]{1,19})"
_VIDEO_PATH = re.compile(rf"/video/({_ID})/?", re.IGNORECASE | re.ASCII)
_BARE_ID = re.compile(
    rf"(?<![\w./@=-])({_ID})(?![\w./-])(?:\?([!-~]*))?", re.IGNORECASE | re.ASCII
)
# Capture the entire URL before inspecting its host. A BV number inside a
# different site's path or query must never be treated as a standalone ID.
_URL = re.compile(
    r"(?:(?:[a-z][\w+.-]*:)?//|(?<![\w./@-])(?:[\w-]+\.)+[a-z]{2,}/)[!-~]+",
    re.IGNORECASE | re.ASCII,
)
_INVALID = "请粘贴 B 站视频链接、b23.tv 短链接或 BV / av 号。"
_SHORT_ERROR = "无法展开短链接，请检查网络或粘贴完整的 B 站视频链接。"


def _page(query: str) -> int | None:
    try:
        values = parse_qs(query, keep_blank_values=True, max_num_fields=128).get("p")
    except ValueError as exc:
        raise LinkError(_INVALID) from exc
    if values is None:
        return None
    if len(values) != 1 or not re.fullmatch(r"[0-9]{1,6}", values[0]) or not int(values[0]):
        raise LinkError("分 P 编号无效，请检查链接中的 p 参数。")
    return int(values[0])


def _video(code: str, page: int | None) -> VideoLink:
    if code[:2].lower() == "av":
        number = int(code[2:])
        if not number:
            raise LinkError(_INVALID)
        return VideoLink(f"av{number}", page or 1)
    return VideoLink("BV" + code[2:], page or 1)


def _redirect(url: str) -> str:
    # Read just the response headers. http.client never follows a redirect.
    target = urlsplit(url)
    conn = HTTPSConnection(target.netloc, timeout=8)
    try:
        conn.request("GET", target.path, headers={"User-Agent": "Mozilla/5.0"})
        with conn.getresponse() as response:
            location = response.getheader("Location")
            if response.status not in (301, 302, 303, 307, 308) or not location:
                raise LinkError(_SHORT_ERROR)
            return location
    finally:
        conn.close()


def parse_link(text: str, *, resolve_short: Callable[[str], str] | None = None) -> VideoLink:
    """Accept a share message, URL or ID. A resolver returns one Location per call."""
    if not isinstance(text, str) or len(text) > 16384:
        raise LinkError(_INVALID)
    text = text.strip()
    match = _URL.search(text)
    if not match:
        bare = _BARE_ID.search(text)
        if not bare:
            raise LinkError(_INVALID)
        return _video(bare[1], _page((bare[2] or "").partition("#")[0]))

    url = match[0].rstrip(".,;!)]}>\"'")
    if url.startswith("//"):
        url = "https:" + url
    elif "://" not in url:
        url = "https://" + url
    seen = set()
    page = None
    while True:
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise LinkError(_INVALID) from exc
        host = parts.netloc.lower()
        if parts.scheme not in {"http", "https"} or host not in _VIDEO_HOSTS | _SHORT_HOSTS:
            raise LinkError(_INVALID)
        page = page or _page(parts.query)
        video = _VIDEO_PATH.fullmatch(parts.path)
        if video:
            return _video(video[1], page)
        if host not in _SHORT_HOSTS or not re.fullmatch(r"/[A-Za-z0-9_-]{1,64}/?", parts.path):
            raise LinkError("请使用单个视频的分享链接，暂不支持主页、直播或番剧链接。")
        short = f"https://{host}{parts.path}"
        if short in seen or len(seen) >= 3:
            raise LinkError(_SHORT_ERROR)
        seen.add(short)
        try:
            location = (resolve_short or _redirect)(short)
            url = urljoin(short, location)
        except LinkError:
            raise
        except (OSError, HTTPException, ValueError) as exc:
            raise LinkError(_SHORT_ERROR) from exc
