"""Optional lyrics from NetEase Cloud Music and LRCLIB. No media or file uploads."""

from __future__ import annotations

from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
import json
import math
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode

from .lyric_match import chinese, clean_title, norm, quality, short_artist
from .lyrics import parse_lyrics


_MAX_RESPONSE = 2 * 1024 * 1024
_MAX_TEXT = 128 * 1024
_PATH = re.compile(r"\\|://|[a-z]:/|^(?:/|\.{1,2}/|~/|file:)", re.I)
_NETEASE = "网易云音乐"
_LRCLIB = "LRCLIB"
_UNAVAILABLE = (OSError, HTTPException, ValueError, RecursionError)


class _Limited(Exception):
    pass


def _retry_after(value):
    try:
        seconds = int(value) if value.isdecimal() else parsedate_to_datetime(value).timestamp() - time.time()
        return max(1, min(86400, math.ceil(seconds)))
    except (ValueError, TypeError, OverflowError, OSError):
        return 60


def _request(host, path, params):
    # Call sites supply fixed hosts and paths. Never follow redirects.
    conn = HTTPSConnection(host, timeout=6 if host == "lrclib.net" else 3)
    try:
        conn.request("GET", path + "?" + urlencode(params), headers={
            "User-Agent": "OTORA/0.1.0 (Windows; local desktop music player)",
            "Accept": "application/json",
        })
        response = conn.getresponse()
        if response.status == 429:
            raise _Limited(_retry_after(response.getheader("Retry-After") or ""))
        if response.status == 404:
            return []
        if response.status != 200:
            raise OSError("Lyric provider unavailable")
        body = response.read(_MAX_RESPONSE + 1)
        if len(body) > _MAX_RESPONSE:
            raise ValueError("Lyrics response too large")
        return json.loads(body.decode("utf-8"))
    finally:
        conn.close()


def _search(title, artist):
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    rows = _request("lrclib.net", "/api/search", params)
    if not isinstance(rows, list):
        raise ValueError("Expected an array of lyric records")
    return rows[:32]


def _netease_search(query):
    data = _request("music.163.com", "/api/search/get/web",
                    dict(s=query, type=1, limit=30, offset=0))
    if not isinstance(data, dict) or data.get("code") != 200:
        raise ValueError("NetEase search unavailable")
    result = data.get("result")
    songs = result.get("songs") if isinstance(result, dict) else None
    rows = []
    for song in songs[:30] if isinstance(songs, list) else ():
        if not isinstance(song, dict) or type(song.get("id")) is not int:
            continue
        artists, album = song.get("artists"), song.get("album")
        credit = ""
        if isinstance(artists, list):
            credit = "/".join(_string(a.get("name")) for a in artists if isinstance(a, dict))
        ms = song.get("duration")
        rows.append(dict(id=song["id"], trackName=song.get("name"), artistName=credit,
                         albumName=album.get("name") if isinstance(album, dict) else "",
                         duration=ms/1000 if type(ms) in (float, int) and 0 < ms < 86400000 else 0))
    return rows


def _netease_lyrics(key):
    data = _request("music.163.com", "/api/song/lyric", dict(id=key, lv=-1))
    if not isinstance(data, dict) or data.get("code") != 200 or data.get("nolyric") or data.get("uncollected"):
        return ""
    lrc = data.get("lrc")
    return _string(lrc.get("lyric"), _MAX_TEXT) if isinstance(lrc, dict) else ""


def _string(value, limit=256):
    if not isinstance(value, str) or len(value) > limit or re.search(r"[\x00\ud800-\udfff]", value):
        return ""
    return value.strip()


def _duration(row):
    n = row.get("duration")
    return float(n) if type(n) in (int, float) and 0 < n < 86400 else 0


def _parse(text, duration, source, plain=False):
    if not text:
        return None
    doc = parse_lyrics(text, duration)
    if not doc["lines"]:
        return None
    if len(doc["lines"]) == 1 and re.search(r"纯音乐[，, ]*请欣赏|暂无歌词|暂无滚动歌词|^instrumental$",
                                           doc["lines"][0]["text"], re.I):
        return None
    if plain and doc["synced"]:
        doc["synced"] = False
        for line in doc["lines"]:
            line.update(start=0, end=0, words=[])
    doc["source"] = source
    return doc


@dataclass
class _Hit:
    meta: dict
    text: str
    score: tuple

    @property
    def priority(self):
        confidence, *rest = self.score
        # Each provider is already sorted by metadata. Keep its first reliable
        # synced version on top even when a manual search adds more sources.
        if confidence == 3 and self.meta["synced"]:
            return (3, True)
        return (confidence, self.meta["synced"], *rest)


def _rank(rows, source, target):
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("id")
        if type(key) is not int or not 0 < key < 2**53:
            continue
        name = _string(row.get("trackName")) or _string(row.get("name"))
        credit = _string(row.get("artistName"))
        release = _string(row.get("albumName"))
        length = _duration(row)
        score = quality(*target, name, credit, release, length)
        if score is None:
            continue
        # The two services use independent numeric IDs. Selection is restricted
        # to the candidates already resolved for this local track.
        meta = dict(id=-key if source == _NETEASE else key, source=source, title=name,
                    artist=credit, album=release, duration=length)
        matches.append((score, meta, row))
    return sorted(matches, key=lambda item: item[0], reverse=True)


def _content(row, duration, source):
    # Some records contain ordinary text in the nominally synced field.
    timed = _string(row.get("syncedLyrics"), _MAX_TEXT)
    plain = _string(row.get("plainLyrics"), _MAX_TEXT)
    doc = _parse(timed, duration, source)
    if doc and doc["synced"]:
        return timed, True
    if other := _parse(plain, duration, source):
        return plain, other["synced"]
    return (timed if doc else ""), False


class OnlineLyrics:
    def __init__(self, home: Path):
        self.folder = Path(home) / "online-lyrics"
        self._lock = threading.Lock()
        self._pending = set()
        self._recent = {}
        self._retry_at = {}

    def _file(self, track):
        # Metadata edits must not silently keep the previous song's lyrics.
        info = [track.get(k) for k in ("id", "title", "artist", "album", "duration")]
        return self.folder / (sha256(json.dumps(info).encode()).hexdigest() + ".json")

    def cached(self, track) -> dict | None:
        path = self._file(track)
        try:
            if not path.exists():
                # Older versions stored just the text from LRCLIB.
                with path.with_suffix(".txt").open(encoding="utf-8") as f:
                    return _parse(_string(f.read(_MAX_TEXT + 1), _MAX_TEXT), _duration(track), _LRCLIB)
            with path.open(encoding="utf-8") as f:
                data = json.loads(f.read(_MAX_TEXT * 6 + 512))
            if not isinstance(data, dict) or data.get("source") not in (_LRCLIB, _NETEASE):
                return None
            doc = _parse(_string(data.get("text"), _MAX_TEXT), _duration(track),
                         data["source"], data.get("plain") is True)
            if doc and type(data.get("versionId")) is int:
                doc["versionId"] = data["versionId"]
            return doc
        except (OSError, ValueError, RecursionError):
            return None

    def _match(self, path, hit, duration, *, plain=False):
        source = hit.meta["source"]
        doc = _parse(hit.text, duration, source, plain)
        doc["versionId"] = hit.meta["id"]
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            payload = dict(text=hit.text, source=source, plain=plain, versionId=doc["versionId"])
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8", newline="")
            tmp.replace(path)
        except OSError:
            return dict(status="matched", lyrics=doc, cached=False)
        return dict(status="matched", lyrics=doc)

    def _find(self, target, refresh, active):
        title, artist, album, duration = target
        base = clean_title(title, artist)
        first = short_artist(artist)
        is_cjk = chinese(title, artist)
        sources = (_NETEASE, _LRCLIB) if is_cjk else (_LRCLIB, _NETEASE)
        hits = {}
        limited, failed, instrumental = [], 0, False
        for source in sources:
            if not active():
                return "unavailable", [], None
            with self._lock:
                remaining = self._retry_at.get(source, 0) - time.monotonic()
            if remaining > 0:
                limited.append(math.ceil(remaining))
                continue
            try:
                # Rank every search result before requesting any lyric text.
                # A rendition can be much further down than the original.
                if source == _NETEASE:
                    query = (base + " " + first).strip()
                    ranked = _rank(_netease_search(query), source, target)
                    if query != base and (not ranked or ranked[0][0][0] < 2):
                        if not active():
                            return "unavailable", [], None
                        ranked += _rank(_netease_search(base), source, target)
                        ranked.sort(key=lambda item: item[0], reverse=True)
                else:
                    ranked = _rank(_search(title, artist), source, target)
                    if (artist or title != base) and (not ranked or ranked[0][0][0] < 2):
                        time.sleep(.25)
                        if not active():
                            return "unavailable", [], None
                        try:
                            ranked += _rank(_search(base, ""), source, target)
                        except _UNAVAILABLE:
                            # Keep useful candidates from the narrower query.
                            if not ranked:
                                raise
                seen = set()
                for score, meta, row in ranked:
                    if row["id"] in seen:
                        continue
                    seen.add(row["id"])
                    if row.get("instrumental") is True:
                        instrumental |= score[0] == 3
                        continue
                    if source == _NETEASE:
                        if len(seen) > 4:
                            break
                        if not refresh and any(h.score[0] > score[0] for h in hits.values()):
                            break
                        if not active():
                            return "unavailable", [], None
                        row["syncedLyrics"] = _netease_lyrics(row["id"])
                    text, synced = _content(row, duration, source)
                    if not text:
                        continue
                    meta["synced"] = synced
                    hits[meta["id"]] = _Hit(meta, text, score)
                    if not refresh and source == _NETEASE and score[0] == 3 and synced:
                        # Do not fetch lower ranked texts once the winner is known.
                        break
                if not refresh and any(h.score[0] == 3 and h.meta["synced"] for h in hits.values()):
                    break
            except _Limited as exc:
                delay = exc.args[0]
                limited.append(delay)
                with self._lock:
                    self._retry_at[source] = time.monotonic() + delay
            except _UNAVAILABLE:
                failed += 1

        ordered = sorted(hits.values(), key=lambda hit: hit.priority, reverse=True)[:10]
        if ordered:
            return ("choices" if refresh else "matched"), ordered, None
        if instrumental:
            return "instrumental", [], None
        if limited:
            return "limited", [], min(limited)
        return ("offline" if failed else "none"), [], None

    def lookup(self, track: dict, *, refresh=False, choice=None, plain=False, query=None,
               active=lambda: True) -> dict:
        title, artist, album = (_string(track.get(k)) for k in ("title", "artist", "album"))
        if refresh and isinstance(query, dict):
            title, artist = _string(query.get("title")), _string(query.get("artist"))
        if not norm(title) or _PATH.search(title) or _PATH.search(artist):
            return dict(status="none")
        if norm(artist) in {"未知艺术家", "unknown", "unknownartist", "群星", "variousartists"}:
            artist = ""
        path = self._file(track)
        duration = _duration(track)
        if choice is None and not refresh:
            saved = self.cached(track)
            if saved:
                return dict(status="matched", lyrics=saved)

        with self._lock:
            now = time.monotonic()
            if path in self._pending:
                return dict(status="busy")
            expires, status, hits = self._recent.get(path, (0, "none", []))
            if choice is not None:
                if type(choice) is int and expires > now:
                    for hit in hits:
                        if hit.meta["id"] == choice:
                            return self._match(path, hit, duration, plain=plain)
                return dict(status="none")
            if not refresh and expires > now and status != "manual":
                return dict(status=status, candidates=[h.meta.copy() for h in hits])
            if len(self._pending) >= 3:
                return dict(status="busy")
            self._pending.add(path)
            self._recent.pop(path, None)

        try:
            status, hits, retry = self._find((title, artist, album, duration), refresh, active)
            if status == "unavailable" or not active():
                return dict(status="unavailable")
            if status == "limited":
                return dict(status=status, retryAfter=retry)
            with self._lock:
                if len(self._recent) >= 16:
                    self._recent.pop(next(iter(self._recent)))
                ttl = 20 if status == "offline" else 15 * 60
                # Keep alternatives available for user corrections. Only a
                # negative automatic result can suppress a new uncached search.
                self._recent[path] = (time.monotonic() + ttl, "manual" if refresh or hits else status, hits)
            result = self._match(path, hits[0], duration) if status == "matched" else {"status": status}
            return dict(result, candidates=[h.meta.copy() for h in hits])
        finally:
            with self._lock:
                self._pending.discard(path)
