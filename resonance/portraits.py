"""Local artist portrait cache. Profile photos never replace track artwork."""

import json
import re
import threading
import time
import unicodedata
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image, ImageOps

from . import __version__

_PLACEHOLDERS = {
    "unknown",
    "unknown artist",
    "<unknown>",
    "various artists",
    "群星",
    "未知艺术家",
    "未知歌手",
    "otora lab",
    "佚名",
    "不详",
}
_QQ_DEFAULT = "6c7eed40eff38b308104fcefb29349c01c1c563d28f1dacda2cd6a95d9edf608"
_FAILURES = (
    OSError,
    HTTPException,
    ValueError,
    RecursionError,
    SyntaxError,
    Image.DecompressionBombError,
)


def _key(name):
    return unicodedata.normalize("NFKC", name).strip().lower()


def _read(host, path, limit):
    # The bridge accepts names, never URLs. No redirects, cookies or local file uploads.
    conn = HTTPSConnection(host, timeout=4)
    try:
        conn.request(
            "GET", path, headers={"User-Agent": f"OTORA/{__version__} (Windows desktop player)"}
        )
        res = conn.getresponse()
        if res.status != 200 or (res.length or 0) > limit:
            raise OSError("Artist profile unavailable")
        data = res.read(limit + 1)
        if not data or len(data) > limit:
            raise ValueError("Invalid portrait response")
        return data
    finally:
        conn.close()


def _profile(name, qq):
    if qq:
        raw = _read(
            "c.y.qq.com",
            "/splcloud/fcgi-bin/smartbox_new.fcg?"
            + urlencode({"key": name, "format": "json"}),
            256 * 1024,
        )
        keys = ("data", "singer", "itemlist")
    else:
        raw = _read(
            "music.163.com",
            "/api/search/get/web?"
            + urlencode({"s": name, "type": 100, "limit": 8, "offset": 0}),
            256 * 1024,
        )
        keys = ("result", "artists")
    rows = json.loads(raw.decode("utf-8"))
    for key in keys:
        if not isinstance(rows, dict):
            return None
        rows = rows.get(key)
    if not isinstance(rows, list):
        return None
    matches = []
    for row in rows[:8]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("name"), str)
            or _key(row["name"]) != _key(name)
        ):
            continue
        if qq:
            # A placeholder points at an unrelated default id, even on a named profile.
            match = re.fullmatch(
                r"https?://y\.gtimg\.cn/music/photo_new/T001R\d+x\d+M000([A-Za-z0-9]{14})(_\d+)?\.jpg",
                str(row.get("pic")),
            )
            if match and match[1] == row.get("mid"):
                matches.append(
                    (
                        "y.gtimg.cn",
                        f"/music/photo_new/T001R800x800M000{match[1]}{match[2] or ''}.jpg",
                    )
                )
        else:
            for field in ("img1v1Url", "picUrl"):
                match = re.fullmatch(
                    r"https?://(p[1-9]\.music\.126\.net)(/[\w=-]{8,80}/\d+\.(?:jpg|jpeg|png))",
                    str(row.get(field)),
                    re.ASCII,
                )
                if match and not match[2].endswith("/5639395138885805.jpg"):
                    matches.append(match.groups())
                    break
    # Ambiguous names are safer left blank than matched to another artist.
    return matches[0] if len(set(matches)) == 1 else None


def _decode(data):
    if sha256(data).hexdigest() == _QQ_DEFAULT:
        raise ValueError("Provider placeholder")
    with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
        w, h = image.size
        if min(w, h) < 200 or w * h > 20_000_000 or max(w, h) > min(w, h) * 3:
            raise ValueError("Invalid portrait size")
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            frame = Image.new("RGB", image.size, "#eeefef")
            frame.paste(rgba, mask=rgba.getchannel("A"))
            return frame
        return ImageOps.exif_transpose(image).convert("RGB")


class ArtistPortraits:
    """Serve cached images immediately and resolve visible misses on bounded workers."""

    def __init__(self, home, enabled=True):
        self.folder = Path(home) / "artist-portraits"
        self.enabled = enabled
        self._lock = threading.Lock()
        self._todo = {}
        self._active = set()
        self._retry = {}
        self._workers = 0

    def enable(self, enabled):
        with self._lock:
            self.enabled = enabled
            if not enabled:
                self._todo.clear()

    @staticmethod
    def names(names):
        if not isinstance(names, list):
            raise ValueError("艺术家名称无效")  # noqa: TRY004 - the bridge uses ValueError for invalid input
        return list(
            dict.fromkeys(
                n
                for n in names[:12]
                if isinstance(n, str)
                and 0 < len(n) <= 120
                and _key(n)
                and _key(n) not in _PLACEHOLDERS
                and not re.search(
                    r"[/\\\x00-\x1f\ud800-\udfff]|^[a-z]:|^file:", n, re.IGNORECASE
                )
            )
        )

    def path(self, name, big=True):
        key = sha256(_key(name).encode("utf-8")).hexdigest()
        return self.folder / (key + (".jpg" if big else "-small.jpg"))

    def store(self, name, data, source, *, crop=None):
        frame = _decode(data)
        if crop:
            frame = frame.crop(crop)
        edge = min(720, *frame.size)
        large = ImageOps.fit(frame, (edge, edge), method=Image.Resampling.LANCZOS)
        self.folder.mkdir(exist_ok=True, parents=True)
        for big, size in ((False, 144), (True, edge)):
            dst = self.path(name, big)
            tmp = dst.with_suffix(".part")
            thumb = (
                large if big else large.resize((size, size), Image.Resampling.LANCZOS)
            )
            thumb.save(tmp, format="JPEG", quality=92, optimize=True)
            tmp.replace(dst)
        self.path(name).with_suffix(".json").write_text(
            json.dumps({"name": name, "source": source}, ensure_ascii=False),
            encoding="utf-8",
        )

    def get(self, names, big, online):
        result = {}
        for name in names:
            path = self.path(name, big)
            if path.is_file():
                result[name] = path.resolve().as_uri()
                continue
            key = _key(name)
            result[name] = None
            with self._lock:
                if (
                    not online
                    or not self.enabled
                    or time.monotonic() < self._retry.get(key, 0)
                ):
                    continue
                if key not in self._active and len(self._todo) < 48:
                    self._todo[key] = name
                result[name] = "pending"
                if self._todo and self._workers < 2:
                    self._workers += 1
                    threading.Thread(
                        target=self._work, name="Artist portraits", daemon=True
                    ).start()
        return result

    def _work(self):
        while True:
            with self._lock:
                if not self._todo or not self.enabled:
                    self._workers -= 1
                    return
                key = next(iter(self._todo))
                name = self._todo.pop(key)
                self._active.add(key)
            try:
                if self.path(name).is_file() and self.path(name, False).is_file():
                    continue
                for qq in (True, False):
                    if not self.enabled:
                        break
                    try:
                        profile = _profile(name, qq)
                        if not profile or not self.enabled:
                            continue
                        data = _read(*profile, 8 * 1024 * 1024)
                        if self.enabled:
                            self.store(name, data, "https://" + "".join(profile))
                        break
                    except _FAILURES:
                        continue
            finally:
                with self._lock:
                    self._active.discard(key)
                    if self.enabled and not (self.path(name).is_file() and self.path(name, False).is_file()):
                        self._retry[key] = time.monotonic() + 600
                        if len(self._retry) > 1024:
                            self._retry.pop(next(iter(self._retry)))
