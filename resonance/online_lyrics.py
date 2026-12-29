"""Optional lyrics from NetEase Cloud Music and LRCLIB. No media or file uploads."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from itertools import pairwise
import json
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import threading
import time
from urllib.parse import urlencode

from . import __version__
from .lyric_match import RecordingMatch, chinese, clean_title, norm, quality, short_artist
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
            "User-Agent": f"OTORA/{__version__} (Windows; local desktop music player)",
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


def _target(track, query=None):
    info = query if isinstance(query, dict) else track
    title, artist = (_string(info.get(k)) for k in ("title", "artist"))
    if not norm(title) or _PATH.search(title) or _PATH.search(artist):
        return None
    if norm(artist) in {"未知艺术家", "unknown", "unknownartist", "群星", "variousartists"}:
        artist = ""
    return title, artist, _string(track.get("album")), _duration(track)


def _sources(target):
    return (_NETEASE, _LRCLIB) if chinese(*target[:2]) else (_LRCLIB, _NETEASE)


def automatic_version(doc):
    # Older caches have no selection flag. Only consider a versioned,
    # originally timed copy in that case. Never undo an explicit correction.
    return (bool(doc) and type(doc.get("versionId")) is int
            and doc.get("source") in (_NETEASE, _LRCLIB)
            and (doc.get("manualChoice") is False or doc.get("synced") or doc.get("autoPlain"))
            and not any(doc.get(k) for k in ("manualChoice", "manualPlain", "timedLocally", "offset")))


def _parse(text, duration, source, plain=False, *, auto_plain=False):
    if not text:
        return None
    doc = parse_lyrics(text, duration)
    if not doc["lines"]:
        return None
    if len(doc["lines"]) == 1 and re.search(r"纯音乐[，, ]*请欣赏|暂无歌词|暂无滚动歌词|^instrumental$",
                                           doc["lines"][0]["text"], re.I):
        return None
    if (plain or auto_plain) and doc["synced"]:
        doc["synced"] = False
        # Only an explicit “仅文本” opts out of local timing estimation.
        if plain:
            doc["manualPlain"] = True
        for line in doc["lines"]:
            line.update(start=0, end=0, words=[])
    if auto_plain:
        doc["autoPlain"] = True
    doc["source"] = source
    return doc


@dataclass
class _Hit:
    meta: dict
    text: str
    score: RecordingMatch
    timeline: bool = False

    @property
    def priority(self):
        return self.score.priority(self.timeline)

    @property
    def exact(self):
        # Allow for providers reporting only whole seconds. A familiar
        # artist on a different cut shouldn't end the search prematurely.
        return self.timeline and self.score.same_recording and self.score.gap <= .5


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
        # Keep only the bounded fields needed to resolve another candidate.
        content = {"id": key}
        if source == _LRCLIB:
            content.update(instrumental=row.get("instrumental") is True,
                           syncedLyrics=_string(row.get("syncedLyrics"), _MAX_TEXT),
                           plainLyrics=_string(row.get("plainLyrics"), _MAX_TEXT))
        matches.append((score, meta, content))
    return sorted(matches, key=lambda item: item[0].priority(), reverse=True)


def _content(row, duration, source):
    # Some records contain ordinary text in the nominally synced field.
    timed = row.get("syncedLyrics", "")
    plain = row.get("plainLyrics", "")
    doc = _parse(timed, duration, source)
    if doc and doc["synced"]:
        return timed, doc
    if other := _parse(plain, duration, source):
        return plain, other
    return timed, doc


def _scrollable(doc, duration):
    """One timestamp on a full-length track is often just a title or credit."""
    if not doc or not doc["synced"]:
        return False
    lines = doc["lines"]
    return (lines[-1]["start"] > lines[0]["start"] or bool(lines[0]["words"])
            or 0 < duration <= 10)


def _approximate_match(track, hits, active, *, background=False):
    """Compare plausible recordings against one local decode, best timeline first."""
    from .lyric_alignment import audio_features
    from .lyric_fit import timing_fit

    duration = _duration(track)
    # _rank already excluded unrelated titles. Even if the recordings differ,
    # the highest-ranked text is a useful starting point for local alignment.
    fallback = hits[0]
    keep_timing = fallback.score.same_recording and fallback.meta["synced"]
    timelines = {}
    for hit in hits:
        if not active():
            return None, False
        # Similar titles alone cannot justify using a remix, live performance,
        # or substantially longer recording as the default version.
        if not hit.score.compatible or hit.score.gap > max(12, min(30, duration * .1)):
            continue
        if fallback.score.close and not hit.score.close:
            continue
        if not hit.timeline or not duration or len(timelines) >= 6:
            continue
        lines = _parse(hit.text, duration, hit.meta["source"])["lines"]
        starts = tuple(row["start"] for row in lines)
        if starts[-1] >= duration or any(a >= b for a, b in pairwise(starts)):
            continue
        # A near-duration cover with cues across most of the track has a
        # useful timeline even if vocal attacks are hard to isolate.
        if hit is fallback and hit.score.close and starts[-1] - starts[0] >= duration / 2:
            keep_timing = True
        if 6 <= len(lines) <= 2000:
            timelines.setdefault(starts, (hit, lines))
    if not timelines or not track.get("path"):
        return fallback, keep_timing
    try:
        bands = (audio_features(track["path"], duration, active=active) if background
                 else audio_features(track["path"], duration))
    except ValueError:
        return fallback, keep_timing
    best, winner, timed = None, fallback, keep_timing
    for hit, lines in timelines.values():
        if not active():
            return None, False
        fit = timing_fit(lines, bands, duration)
        if hit is fallback and fit.suspect:
            keep_timing = timed = False
        # Compare both nearby attacks and the advantage over shifted copies.
        # Dense percussion alone can produce high coverage on almost any text.
        if not fit.audible or fit.outside or fit.count < 6 or not fit.coverage:
            continue
        # Relative evidence can pick a version even when none of the original
        # timelines is accurate enough to reuse. Re-estimate those on device.
        reliable = fit.coverage >= .53 and fit.contrast > .10
        if keep_timing and not reliable:
            continue
        rank = (reliable, 2 * fit.coverage + fit.contrast, hit.priority)
        if best is None or rank > best:
            best, winner, timed = rank, hit, reliable
    return winner, timed


class OnlineLyrics:
    def __init__(self, home: Path):
        self.folder = Path(home) / "online-lyrics"
        self._lock = threading.Lock()
        self._pending = set()
        self._recent = {}
        # Preloading must neither reserve a foreground slot nor displace a
        # manual search's candidates. Only one speculative lookup at a time.
        self._prefetching = {}
        self._prefetch_misses = {}
        self._retry_at = {}
        self._rankings = {}
        self._rematching = set()
        self._checked = {}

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
                         data["source"], data.get("plain") is True, auto_plain=data.get("autoPlain") is True)
            if doc and type(data.get("versionId")) is int:
                doc["versionId"] = data["versionId"]
            if doc and type(data.get("manualChoice")) is bool:
                doc["manualChoice"] = data["manualChoice"]
            return doc
        except (OSError, ValueError, RecursionError):
            return None

    def _match(self, path, hit, duration, *, plain=False, auto_plain=False, manual=False, prefetch=None):
        source = hit.meta["source"]
        doc = _parse(hit.text, duration, source, plain, auto_plain=auto_plain)
        doc["versionId"] = hit.meta["id"]
        doc["manualChoice"] = manual
        tmp = None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            payload = dict(text=hit.text, source=source, plain=plain, versionId=doc["versionId"], manualChoice=manual)
            if auto_plain:
                payload["autoPlain"] = True
            with NamedTemporaryFile("w", encoding="utf-8", dir=self.folder, delete=False) as handle:
                tmp = Path(handle.name)
                json.dump(payload, handle, ensure_ascii=False)
            if prefetch is None:
                tmp.replace(path)
            else:
                # Even another instance may have published a selection since
                # the search started. Publish atomically only if still absent.
                if not prefetch() or path.with_suffix(".txt").exists():
                    return {"status": "unavailable"}
                with self._lock:
                    if self._prefetching[path].is_set():
                        return {"status": "unavailable"}
                    if os.name == "nt":
                        tmp.rename(path)  # Windows refuses to replace an existing destination.
                    else:
                        path.hardlink_to(tmp)
        except OSError:
            if prefetch is not None:
                return {"status": "unavailable"}
            return dict(status="matched", lyrics=doc, cached=False)
        finally:
            if tmp is not None:
                with suppress(OSError):
                    tmp.unlink(missing_ok=True)
        return dict(status="matched", lyrics=doc)

    def _ranked(self, source, target, active, skip=None, *, automatic=False):
        """Reuse recent searches only for automatic repairs, never a manual refresh."""
        title, artist = target[:2]
        base = clean_title(title, artist)
        query = (base + " " + short_artist(artist)).strip() if source == _NETEASE else (title, artist)
        wider = base if source == _NETEASE else (base, "")

        def search(params):
            key = (source, target, params)
            if skip is not None:
                with self._lock:
                    expires, rows = self._rankings.get(key, (0, []))
                if expires > time.monotonic():
                    return [r for r in rows if r[1]["id"] not in skip]
            rows = _netease_search(params) if source == _NETEASE else _search(*params)
            ranked = _rank(rows, source, target)
            with self._lock:
                if len(self._rankings) >= 4:
                    self._rankings.pop(next(iter(self._rankings)))
                self._rankings[key] = (time.monotonic() + 15 * 60, ranked)
            return ranked if skip is None else [r for r in ranked if r[1]["id"] not in skip]

        ranked = search(query)
        if query != wider:
            nearby = [row for score, _, row in ranked if score.same_recording and score.gap <= 2]
            if nearby:
                if not automatic or (source == _LRCLIB and any(
                        _scrollable(_parse(row["syncedLyrics"], target[3], source), target[3])
                        for row in nearby)):
                    yield from ranked
                    return
                if source == _NETEASE:
                    # NetEase search doesn't include the lyrics. Give the
                    # closest hit a chance to end the search before widening.
                    yield ranked[0]
                    ranked = ranked[1:]
            if source == _LRCLIB:
                time.sleep(.25)
            if active():
                try:
                    ranked = ranked + search(wider)
                    ranked.sort(key=lambda item: item[0].priority(), reverse=True)
                except _UNAVAILABLE:
                    # Keep useful candidates from the narrower query.
                    if not ranked:
                        raise
        yield from ranked

    def _find(self, target, refresh, active):
        duration = target[3]
        hits = {}
        limited, failed, instrumental = [], 0, False
        for source in _sources(target):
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
                ranked = self._ranked(source, target, active, automatic=not refresh)
                seen = set()
                has_timeline = False
                for score, meta, row in ranked:
                    if row["id"] in seen:
                        continue
                    seen.add(row["id"])
                    if row.get("instrumental") is True:
                        instrumental |= score.same_recording
                        continue
                    if source == _NETEASE:
                        # Allow two extra probes only if the closest few
                        # returned text or fragments instead of a timeline.
                        if len(seen) > (4 if refresh or has_timeline or not score.close else 6):
                            break
                        if not active():
                            return "unavailable", [], None
                        row["syncedLyrics"] = _netease_lyrics(row["id"])
                    text, doc = _content(row, duration, source)
                    if not doc:
                        continue
                    meta["synced"] = doc["synced"]
                    timeline = _scrollable(doc, duration)
                    has_timeline |= timeline
                    hit = _Hit(meta, text, score, timeline)
                    hits[meta["id"]] = hit
                    if not refresh and source == _NETEASE and score.same_recording and timeline:
                        # Other texts in this provider are ranked lower.
                        break
                if not refresh and hits and max(hits.values(), key=lambda h: h.priority).exact:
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

    def _alternatives(self, target, skip, seen, active):
        """Resolve a bounded number lazily so the first accepted match stops all I/O."""
        for source in _sources(target):
            if not active():
                return
            with self._lock:
                if self._retry_at.get(source, 0) > time.monotonic():
                    continue
            try:
                requests = checks = 0
                for score, meta, row in self._ranked(source, target, active, skip):
                    if checks >= 3 or not score.close:
                        break
                    key = meta["id"]
                    if key in skip or row.get("instrumental") is True:
                        continue
                    skip.add(key)
                    if not active():
                        return
                    if source == _NETEASE and "syncedLyrics" not in row:
                        if requests >= 4:
                            break
                        requests += 1
                        row["syncedLyrics"] = _netease_lyrics(row["id"])
                    text, doc = _content(row, target[3], source)
                    if not doc or not doc["synced"]:
                        continue
                    starts = tuple(line["start"] for line in doc["lines"])
                    if starts in seen or starts[-1] >= target[3] or any(a >= b for a, b in pairwise(starts)):
                        continue
                    seen.add(starts)
                    checks += 1
                    doc.update(versionId=key, manualChoice=False)
                    yield _Hit(dict(meta, synced=True), text, score), doc
            except _Limited as exc:
                with self._lock:
                    self._retry_at[source] = time.monotonic() + exc.args[0]
            except _UNAVAILABLE:
                continue

    def rematch(self, track, previous_doc, accept, active, *, skip_ids=()) -> dict | None:
        """Replace a bad automatic match only after the caller verifies a better timeline."""
        target = _target(track)
        if not target or not target[3] or not automatic_version(previous_doc) or not active():
            return None
        path = self._file(track)
        version = previous_doc["versionId"]
        now = time.monotonic()
        with self._lock:
            if (path in self._pending or path in self._rematching or len(self._rematching) >= 3
                    or self._checked.get((path, version), 0) > now):
                return None
            self._rematching.add(path)

        def unchanged():
            saved = self.cached(track)
            return (automatic_version(saved) and saved["versionId"] == version
                    and saved["source"] == previous_doc["source"])

        def running():
            return time.monotonic() < now + 20 and active()

        completed = False
        try:
            if not unchanged():
                return None
            skip = {version, *skip_ids}
            seen = {tuple(row["start"] for row in previous_doc["lines"])}
            for hit, doc in self._alternatives(target, skip, seen, running):
                if not running():
                    return None
                if not accept(doc):
                    continue
                if not active():
                    return None
                # A manual selection can finish while the network or audio
                # check is running. It must win even if it chose the same ID.
                with self._lock:
                    if path in self._pending or not unchanged():
                        return None
                    result = self._match(path, hit, target[3])
                return result["lyrics"] if result.get("cached", True) else None
            completed = active()
            return None
        finally:
            with self._lock:
                self._rematching.discard(path)
                if completed:
                    if len(self._checked) >= 128:
                        self._checked.pop(next(iter(self._checked)))
                    self._checked[path, version] = time.monotonic() + 15 * 60

    def lookup(self, track: dict, *, refresh=False, choice=None, plain=False, query=None,
               active=lambda: True, progress=None, background=False) -> dict:
        if background and (refresh or choice is not None or not active()):
            return {"status": "unavailable"}
        target = _target(track, query if refresh else None)
        if not target:
            return dict(status="none")
        path = self._file(track)
        duration = target[3]
        if choice is None and not refresh:
            saved = self.cached(track)
            if saved:
                return dict(status="matched", lyrics=saved)

        stop = None
        with self._lock:
            now = time.monotonic()
            if path in self._pending:
                return dict(status="busy")
            expires, status, hits = self._recent.get(path, (0, "none", []))
            if not background and path in self._prefetching:
                self._prefetching[path].set()
            if choice is not None:
                if type(choice) is int and expires > now:
                    for hit in hits:
                        if hit.meta["id"] == choice:
                            return self._match(path, hit, duration, plain=plain, manual=True)
                return dict(status="none")
            if not refresh and expires > now and not hits and status != "manual":
                return dict(status=status, candidates=[])
            if background:
                if self._prefetching or expires > now or path in self._rematching:
                    return {"status": "busy"}
                until, miss = self._prefetch_misses.get(path, (0, None))
                if until > now:
                    return {"status": miss}
                stop = self._prefetching[path] = threading.Event()
                progress = None
            else:
                if len(self._pending) >= 3:
                    return dict(status="busy")
                self._pending.add(path)
                self._recent.pop(path, None)

        def running():
            return (stop is None or not stop.is_set()) and active()

        try:
            status, hits, retry = self._find(target, refresh, running)
            approximate = False
            auto_plain = False
            if not refresh and hits and (not hits[0].score.same_recording or
                    any(hit.score.close and hit.meta["synced"] for hit in hits[1:])):
                if progress and running():
                    progress("comparing")
                winner, timed = _approximate_match(track, hits, running, background=background)
                if winner is None:
                    return dict(status="unavailable")
                hits = [winner, *(hit for hit in hits if hit is not winner)]
                approximate = not winner.score.same_recording
                auto_plain = winner.meta["synced"] and not timed
            if status == "unavailable" or not running():
                return dict(status="unavailable")
            if status == "limited":
                return dict(status=status, retryAfter=retry)
            ttl = 20 if status == "offline" else 15 * 60
            if background:
                if status == "matched":
                    if current := self.cached(track):
                        return {"status": "matched", "lyrics": current}
                    return self._match(path, hits[0], duration, auto_plain=auto_plain, prefetch=running)
                with self._lock:
                    if len(self._prefetch_misses) >= 32:
                        self._prefetch_misses.pop(next(iter(self._prefetch_misses)))
                    self._prefetch_misses[path] = (time.monotonic() + ttl, status)
                return {"status": status}
            with self._lock:
                if len(self._recent) >= 16:
                    self._recent.pop(next(iter(self._recent)))
                # A manual query may contain different metadata. Only reuse
                # unresolved searches made automatically for this track.
                recent = "manual" if refresh or status == "matched" else status
                self._recent[path] = (time.monotonic() + ttl, recent, hits)
            result = {"status": status}
            if status == "matched":
                # A user can choose a version in another window while the
                # automatic search compares timelines. Keep that selection.
                if current := self.cached(track):
                    return {"status": "matched", "lyrics": current}
                result = self._match(path, hits[0], duration, auto_plain=auto_plain)
                if approximate:
                    result["approximate"] = True
            return dict(result, candidates=[h.meta.copy() for h in hits])
        finally:
            with self._lock:
                if background:
                    self._prefetching.pop(path, None)
                else:
                    self._pending.discard(path)
