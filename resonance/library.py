"""Local media index. Nothing in this module writes to a source file."""

from __future__ import annotations

import base64
from bisect import bisect_right
from contextlib import contextmanager
import datetime as dt
from functools import lru_cache
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import unicodedata

import mutagen
from PIL import Image, ImageOps

from .audio_source import open_audio


EXTENSIONS = frozenset(
    (
        ".wav .wave .aif .aiff .aifc .flac .alac .m4a .m4b .mp4 .mp2 .mp3 .mpga .aac .opus "
        ".oga .ogg .wma .wv .ape .tta .tak .mpc .dsf .dff .mka .ac3 .dts .caf .webm"
    ).split()
)
_TEXT = ("title", "artist", "album", "albumArtist", "genre")
_NUMERIC = ("year", "trackNumber", "discNumber")
_LABELS = (*_TEXT, *_NUMERIC)
_MEDIA = ("duration", "format", "sampleRate", "bitDepth", "bitrate", "channels", "lossless", "gainDb")
_VISIBLE = (
    "id",
    "path",
    "folder",
    *_LABELS,
    *_MEDIA,
    "favorite",
    "rating",
    "plays",
    "lastPlayed",
    "added",
    "listened",
    "missing",
    "size",
    "releaseKey",
)
_SORT = frozenset((*_VISIBLE, "playlist"))
_COVER_ID = "coalesce(min(CASE WHEN t.missing=0 THEN t.id END),min(t.id)) AS coverId"
_RELEASE_TITLE = "coalesce(json_extract(nullif(t.releaseKey,''),'$[0]'),t.album)"
_ALBUM_CREDIT = """CASE WHEN min(t.releaseKey)=max(t.releaseKey) AND min(t.releaseKey)<>''
                            AND min(t.albumArtist)<>''
                        THEN min(t.albumArtist)
                     WHEN COUNT(DISTINCT COALESCE(NULLIF(t.albumArtist,''),t.artist))>1
                     THEN '群星' ELSE MIN(COALESCE(NULLIF(t.albumArtist,''),t.artist)) END"""
_RULES = frozenset(
    (
        "search",
        "favorite",
        "lossless",
        "missing",
        "artist",
        "album",
        "genre",
        "format",
        "recent",
        "addedDays",
        "folder",
        "recursive",
        "minPlays",
        "maxPlays",
        "minYear",
        "maxYear",
        "minRating",
        "sort",
        "desc",
        "match",
        "maxTracks",
        "maxDuration",
    )
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL, pathKey TEXT NOT NULL UNIQUE, folder TEXT NOT NULL,
    mtime INTEGER NOT NULL, size INTEGER NOT NULL, added INTEGER NOT NULL,
    title TEXT NOT NULL, artist TEXT NOT NULL, album TEXT NOT NULL, albumArtist TEXT NOT NULL,
    genre TEXT NOT NULL, year INTEGER NOT NULL, trackNumber INTEGER NOT NULL, discNumber INTEGER NOT NULL,
    duration REAL NOT NULL, format TEXT NOT NULL, sampleRate INTEGER NOT NULL, bitDepth INTEGER NOT NULL,
    bitrate INTEGER NOT NULL, channels INTEGER NOT NULL, lossless INTEGER NOT NULL, gainDb REAL NOT NULL,
    favorite INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0, plays INTEGER NOT NULL DEFAULT 0,
    lastPlayed INTEGER NOT NULL DEFAULT 0, listened REAL NOT NULL DEFAULT 0, missing INTEGER NOT NULL DEFAULT 0,
    tags TEXT NOT NULL, edits TEXT NOT NULL DEFAULT '{}', terms TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS track_album ON tracks(album COLLATE NOCASE,discNumber,trackNumber);
CREATE INDEX IF NOT EXISTS track_artist ON tracks(artist COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS track_folder ON tracks(folder COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS track_title ON tracks(title COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS track_recent ON tracks(lastPlayed);
CREATE INDEX IF NOT EXISTS track_added ON tracks(added);
CREATE INDEX IF NOT EXISTS track_fav ON tracks(favorite);
CREATE TABLE IF NOT EXISTS favorite_artists (name TEXT PRIMARY KEY COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS album_accents (identity TEXT PRIMARY KEY, color TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS excluded_folders (prefix TEXT PRIMARY KEY, stop TEXT NOT NULL, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS excluded_tracks (trackId INTEGER PRIMARY KEY REFERENCES tracks ON DELETE CASCADE);
CREATE TRIGGER IF NOT EXISTS exclude_new_track AFTER INSERT ON tracks
WHEN EXISTS (SELECT 1 FROM excluded_folders WHERE NEW.pathKey >= prefix AND NEW.pathKey < stop)
BEGIN
    INSERT INTO excluded_tracks(trackId) VALUES(NEW.id);
END;
CREATE VIEW IF NOT EXISTS visible_tracks AS
    SELECT * FROM tracks WHERE id NOT IN (SELECT trackId FROM excluded_tracks);
CREATE TABLE IF NOT EXISTS track_artists (
    trackId INTEGER NOT NULL REFERENCES tracks ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY(trackId, name)
);
CREATE INDEX IF NOT EXISTS artist_tracks ON track_artists(name, trackId);
CREATE TABLE IF NOT EXISTS roots (pathKey TEXT PRIMARY KEY, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lists (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, rules TEXT);
CREATE TABLE IF NOT EXISTS entries (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    listId INTEGER NOT NULL REFERENCES lists ON DELETE CASCADE,
    trackId INTEGER NOT NULL REFERENCES tracks ON DELETE CASCADE, UNIQUE(listId,trackId)
);
CREATE INDEX IF NOT EXISTS entry_order ON entries(listId,seq);
CREATE INDEX IF NOT EXISTS entry_track ON entries(trackId);
CREATE TABLE IF NOT EXISTS days (
    day TEXT PRIMARY KEY, seconds REAL NOT NULL DEFAULT 0, plays INTEGER NOT NULL DEFAULT 0
);
"""


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def _prefix(folder):
    return os.path.join(_key(folder), "")


def _folder_bounds(folder):
    # The trailing separator distinguishes siblings such as Music and Music2.
    # A half-open range lets SQLite use the binary pathKey index even for
    # names containing LIKE/GLOB metacharacters.
    prefix = _prefix(folder)
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _fold(text):
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


# The last bucket holds digits, symbols and scripts without a Latin initial.
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ#"
_PINYIN = "ABCDEFGHJKLMNOPQRSTWXYZ"


@lru_cache(maxsize=1)
def _phonetic_order():
    # Use Windows' simplified Chinese collation, including traditional and
    # non-GB2312 characters. Never persist OS-specific collation keys.
    if os.name == "nt":
        import ctypes as ct

        mapping = ct.WinDLL("kernel32").LCMapStringEx
        mapping.argtypes = [ct.c_wchar_p, ct.c_uint32, ct.c_wchar_p, ct.c_int, ct.c_void_p,
                            ct.c_int, ct.c_void_p, ct.c_void_p, ct.c_ssize_t]
        mapping.restype = ct.c_int

        def key(char):
            buf = ct.create_string_buffer(64)
            size = mapping("zh-CN", 0x400, char, 1, buf, len(buf), None, None, 0)  # LCMAP_SORTKEY
            return buf.raw[:size]

        # The first syllable for each pinyin initial, in Windows sort order.
        bounds = tuple(map(key, "吖八攃咑妸发旮哈丌咔垃妈拏噢帊七冄仨他屲夕丫帀"))
        if all(bounds) and all(a < b for a, b in zip(bounds, bounds[1:])):
            return key, bounds

    # Portable fallback. Only the first level of GB2312 is ordered by pinyin.
    def gb_key(char):
        data = char.encode("gb2312", errors="ignore")
        return data if b"\xb0\xa1" <= data <= b"\xd7\xf9" else b""

    return gb_key, tuple(map(gb_key, "啊芭擦搭蛾发噶哈击喀垃妈拿哦啪期然撒塌挖昔压匝"))


@lru_cache(maxsize=8192)
def _letter(char):
    if "\u4e00" <= char <= "\u9fff":
        key, bounds = _phonetic_order()
        pos = bisect_right(bounds, key(char)) - 1
        if pos >= 0:
            return _PINYIN[pos]
    first = _fold(char).upper()[:1]
    return first if "A" <= first <= "Z" else "#"


def _initial(name):
    name = name.lstrip()
    # Frequent exceptions to the single-character reading in music titles.
    if name.startswith(("重庆", "重逢", "重新", "重来", "重复", "重生", "长安", "长城", "长夜", "长江")):
        return "C"
    return _letter(name[:1])


def _terms(labels, path):
    return _fold(" ".join([*(labels[k] for k in _TEXT), str(labels["year"]), os.path.basename(path)]))


_CREDIT_PARTS = re.compile(
    r"\([^)]*\)|（[^）]*）|\[[^\]]*\]|【[^】]*】|\bAC/DC\b|"
    r"(?P<separator>[/／,，、;；]|\s+(?:feat(?:uring)?\.?|ft\.?|[&＆×])\s+)", re.I
)


@lru_cache(maxsize=4096)
def _artist_names(credit):
    """Split a display credit without breaking punctuation in role annotations."""
    parts, start = [], 0
    for match in _CREDIT_PARTS.finditer(credit):
        if match.lastgroup == "separator":
            parts.append(credit[start:match.start()].strip())
            start = match.end()
    parts.append(credit[start:].strip())
    unique = {}
    for part in parts:
        if part:
            unique.setdefault(part.casefold(), part)
    return tuple(unique.values()) or (credit,)


def _index_artists(db, track_id, credit):
    db.execute("DELETE FROM track_artists WHERE trackId=?", (track_id,))
    db.executemany("INSERT INTO track_artists(trackId,name) VALUES(?,?)",
                   ((track_id, name) for name in _artist_names(credit)))


def _integer(value):
    match = re.search(r"[0-9]{1,9}", str(value))
    return int(match.group()) if match else 0


def _gain(value):
    match = re.search(r"[-+]?[0-9]+(?:\.[0-9]+)?", str(value))
    return max(-60.0, min(60.0, float(match.group()))) if match else 0.0


def _text(value):
    while isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return str(value).strip().replace("\0", "")[:2048]


_DISC = re.compile(r"(?:disc|disk|cd)\s*[-_. ]?(\d{1,2})", re.I)
_TRACK = re.compile(r"^(\d{1,3})(?:\s*[._-]\s*|\s+)(.+)$")
_BACKING = {"伴奏", "instrumental", "instrumentals", "karaoke"}
_GENERIC = {
    "",
    "音乐",
    "歌曲",
    "杂",
    "单曲",
    "未分类",
    "下载",
    "专辑",
    "music",
    "albums",
    "audio",
    "downloads",
    "singles",
    "misc",
    "wav",
    "cd",
}


def _wav_labels(path, root, labels, has_title):
    """Use explicit track/disc conventions only, and never read above a selected root."""
    folder = path.parent
    disc = _DISC.fullmatch(folder.name)
    if disc:
        folder = folder.parent
        labels["discNumber"] = labels["discNumber"] or int(disc[1])
    bonus = folder.parent.name.casefold().endswith("cd") and folder.name.casefold().endswith(
        ("音声", "语音", "bonus")
    )
    if bonus:
        folder = folder.parent
    backing = folder.name.casefold() in _BACKING
    if backing:
        folder = folder.parent
    elif folder.parent.name.casefold() in _BACKING and folder.name in folder.parent.parent.name:
        folder = folder.parent.parent
        backing = True
    match = _TRACK.match(path.stem)
    album_cd = re.search(r"(?<=[^\x00-\x7f])cd$", folder.name, re.I)
    if (
        not disc
        and not bonus
        and not (match and (album_cd or match[1].startswith("0") or path.stem[len(match[1])] in "._-"))
    ):
        return
    # A selected folder containing a loose track has no reliable artist context.
    if not root or not folder.is_relative_to(root) or folder.name.casefold() in _GENERIC:
        return
    if folder == root and not disc and "《" not in folder.name:
        return
    album = re.search(r"《([^》]+)》", folder.name)
    name = album[1] if album else re.sub(r"(?<=[^\x00-\x7f])cd$", "", folder.name, flags=re.I)
    if labels["album"] == "未知专辑":
        labels["album"] = name.strip() or labels["album"]
    artist = folder.parent
    if (
        labels["artist"] == "未知艺术家"
        and artist != root
        and artist.is_relative_to(root)
        and artist.name.casefold() not in _GENERIC | _BACKING
        and not _DISC.fullmatch(artist.name)
        and not re.fullmatch(r"\d{4}", artist.name)
    ):
        labels["artist"] = artist.name
    if match:
        labels["trackNumber"] = labels["trackNumber"] or int(match[1])
        if not has_title:
            name = match[2].strip()
            quoted = re.match(r"《([^》]+)》(?:$|\.(?:伴奏\.|(?:19|20)\d{2}\.))", name)
            if quoted:
                name = quoted[1] + ("（伴奏）" if backing or ".伴奏." in name else "")
            labels["title"] = name or labels["title"]


def _probe(path: Path, size: int, root=None):
    """Read tag headers only. Use the decoder's demuxer where Mutagen lacks support."""
    ext = path.suffix[1:].lower()
    tags = {}
    try:
        file = mutagen.File(path)
    except (mutagen.MutagenError, ValueError, TypeError):
        file = None
    info = getattr(file, "info", None)
    if file is not None and file.tags:
        tags = {k.casefold(): v for k, v in file.tags.items()}
    rate = int(getattr(info, "sample_rate", 0) or 0)
    bits = int(getattr(info, "bits_per_sample", 0) or 0)
    channels = int(getattr(info, "channels", 0) or 0)
    duration = float(getattr(info, "length", 0) or 0)
    bitrate = int(getattr(info, "bitrate", 0) or 0)
    codec = str(getattr(info, "codec", "")).lower()
    if not codec:
        codec = {"oggopus": "opus", "oggflac": "flac", "oggvorbis": "vorbis"}.get(
            type(file).__name__.lower(), ext
        )
    if ext == "mpga" and getattr(info, "layer", None) in (1, 2, 3):
        codec = f"mp{info.layer}"
    inspect_media = not (duration > 0 and rate and channels) or ext in {"wma", "mka", "caf", "webm"}
    # Mutagen's WAVE reader exposes ID3 but omits RIFF INFO. Supplement missing
    # text fields without allowing container metadata to override existing tags.
    wav = ext in {"wav", "wave"}
    extra = {}
    if inspect_media or (wav and not {"tit2", "tpe1", "talb"} <= tags.keys()):
        import av

        try:
            with (
                open_audio(path) as handle,
                av.open(
                    handle, options={"protocol_whitelist": "pipe,fd"}, metadata_errors="replace"
                ) as container,
            ):
                if not container.streams.audio:
                    raise ValueError("无音轨")
                stream = container.streams.audio[0]
                if inspect_media:
                    ctx = stream.codec_context
                    codec = ctx.name
                    rate, channels = ctx.sample_rate, ctx.channels
                    duration = float(
                        stream.duration * stream.time_base
                        if stream.duration and stream.time_base
                        else (container.duration or 0) / av.time_base
                    )
                    bitrate = ctx.bit_rate or container.bit_rate or 0
                    if not bits and codec.startswith("pcm_"):
                        bits = _integer(codec)
                for source in (container.metadata, stream.metadata):
                    for k, v in source.items():
                        if "\ufffd" not in v:
                            extra.setdefault(k.casefold(), v)
        except (OSError, ValueError, av.FFmpegError):
            if inspect_media:
                raise
    if not (math.isfinite(duration) and 0 < duration and rate and channels):
        raise ValueError("音频参数无效")

    def tag(*names, multiple=False):
        value = next((source[k] for source in (tags, extra) for k in names if k in source), "")
        if multiple:
            values = getattr(value, "text", value)
            if isinstance(values, (list, tuple)):
                return "; ".join(filter(None, map(_text, values)))[:2048]
        return _text(value)

    title = tag("title", "tit2", "©nam", "inam")
    artist = tag("artist", "tpe1", "©art", "author", "iart", multiple=True)
    album_artist = tag("albumartist", "album artist", "album_artist", "tpe2", "aart", "wm/albumartist")
    if not title and not artist and " - " in path.stem and not (wav and _TRACK.match(path.stem)):
        artist, title = map(str.strip, path.stem.split(" - ", 1))
    labels = dict(
        title=title or path.stem,
        artist=artist or album_artist or "未知艺术家",
        album=tag("album", "talb", "©alb", "wm/albumtitle", "iprd") or "未知专辑",
        albumArtist=album_artist,
        genre=tag("genre", "tcon", "©gen", "wm/genre", "ignr"),
        year=_integer(tag("date", "year", "tdrc", "tyer", "©day", "wm/year", "icrd")),
        trackNumber=_integer(tag("tracknumber", "track", "trck", "trkn", "wm/tracknumber")),
        discNumber=_integer(tag("discnumber", "disc", "tpos", "disk", "wm/partofset")),
    )
    if wav:
        _wav_labels(path, root, labels, bool(title))
    gain = tag(
        "replaygain_track_gain",
        "txxx:replaygain_track_gain",
        "----:com.apple.itunes:replaygain_track_gain",
    )
    gain_db = _gain(gain) if gain else float(getattr(info, "track_gain", 0) or 0)
    lossless = codec.startswith(("pcm_", "alac", "dsd_")) or codec in {
        "wav",
        "wave",
        "flac",
        "wavpack",
        "wv",
        "ape",
        "tta",
        "tak",
        "aif",
        "aiff",
        "dsf",
        "dff",
        "wmalossless",
    }
    fmt = {"wavpack": "wv", "mp4a": "aac", "vorbis": "ogg", "aif": "aiff"}.get(codec.split(".")[0], codec)
    if codec.startswith(("pcm_", "dsd_")):
        fmt = ext
    return labels, dict(
        duration=duration,
        format=fmt.upper(),
        sampleRate=rate,
        bitDepth=bits if lossless else 0,
        bitrate=round((bitrate or size * 8 / duration) / 1000),
        channels=channels,
        lossless=lossless,
        gainDb=gain_db if math.isfinite(gain_db) else 0,
    )


def _normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

def _release_key(row, *, color=False):
    """Group by the release credit, never by individual guests on a compilation."""
    title = _normalized(row["album"])
    if title in ("", "未知专辑", "unknown album"):
        return ""
    artist = _normalized(row["albumArtist"])
    # Keep existing per-artist colour choices for releases without an album artist.
    if color and not artist:
        artist = _normalized(_artist_names(row["artist"])[0])
    return json.dumps([title, artist], ensure_ascii=False, separators=(",", ":"))


def _album_key(row):
    return _release_key(row, color=True) or f"track:{row['id']}"


def _track(row):
    if row is None:
        return None
    result = {field: row[field] for field in _VISIBLE}
    result["artistNames"] = list(_artist_names(row["artist"]))
    result["albumKey"] = _album_key(row)
    result["releaseKey"] = result["releaseKey"] or f"track:{row['id']}"
    for key in ("lossless", "favorite", "missing"):
        result[key] = bool(result[key])
    return result


def _embedded(path):
    file = mutagen.File(path)
    if file is None:
        return None
    pictures = getattr(file, "pictures", None)
    tags = file.tags or {}
    if not pictures and hasattr(tags, "getall"):
        pictures = tags.getall("APIC")
    if pictures:
        return next((p for p in pictures if p.type == 3), pictures[0]).data
    if "covr" in tags:
        return bytes(tags["covr"][0])
    if "metadata_block_picture" in tags:
        from mutagen.flac import Picture

        return Picture(base64.b64decode(tags["metadata_block_picture"][0])).data
    if "coverart" in tags:
        return base64.b64decode(tags["coverart"][0])
    if "WM/Picture" in tags:
        raw = tags["WM/Picture"][0].value
        size = int.from_bytes(raw[1:5], "little")
        if 0 < size <= len(raw):
            return raw[-size:]
    return None


@lru_cache(maxsize=128)
def _album_art(folder, modified_ns):
    """Accept a single clearly labelled cover. Ignore unrelated pictures."""
    disc = _DISC.fullmatch(folder.name)
    album = folder.parent.name.casefold() if disc else ""
    candidates = []
    with os.scandir(folder) as entries:
        for entry in entries:
            stem, suffix = os.path.splitext(entry.name.casefold())
            if suffix not in {".jpg", ".jpeg", ".webp", ".png"}:
                continue
            if (
                "专辑封面" in stem
                or stem in ("封面", "ジャケット")
                or re.fullmatch(r"(\d{3,5})x\1bb", stem)
                or (album and album in stem and re.search(r"\b(?:disc|cd)\s*\d+\b", stem))
            ):
                candidates.append(folder / entry.name)
                if len(candidates) > 1:
                    return None
    return candidates[0] if candidates else None


class Library:
    def __init__(self, data_dir: str):
        root = Path(data_dir)
        self.covers = root / "covers"
        self.covers.mkdir(exist_ok=True, parents=True)
        self.database = root / "library.sqlite3"
        self._lock = threading.Lock()
        self._preview_lock = threading.Lock()
        self._previews: dict[int, tuple[dict, str | None]] = {}
        self._next_preview = -1
        self._cover_locks = [threading.Lock() for _ in range(8)]
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            # Derive identity once from stored tags. No audio reads on upgrade.
            if not any(r["name"] == "releaseKey" for r in db.execute("PRAGMA table_info(tracks)")):
                db.execute("ALTER TABLE tracks ADD COLUMN releaseKey TEXT")
            missing_keys = db.execute("SELECT id,album,albumArtist FROM tracks WHERE releaseKey IS NULL")
            db.executemany("UPDATE tracks SET releaseKey=? WHERE id=?",
                           ((_release_key(r), r["id"]) for r in missing_keys))
            db.execute("CREATE INDEX IF NOT EXISTS track_release ON tracks(releaseKey,discNumber,trackNumber)")
            # Virtual pages use an ordinary covering index. Existing tracks
            # need only their stored title, never a file read or a rescan.
            if not any(r["name"] == "titleInitial" for r in db.execute("PRAGMA table_info(tracks)")):
                db.execute("ALTER TABLE tracks ADD COLUMN titleInitial INTEGER")
            pending = db.execute("SELECT id,title FROM tracks WHERE titleInitial IS NULL")
            db.executemany("UPDATE tracks SET titleInitial=? WHERE id=?",
                           ((_ALPHABET.index(_initial(r["title"])), r["id"]) for r in pending))
            db.execute("CREATE INDEX IF NOT EXISTS title_initial ON tracks(titleInitial, title COLLATE NOCASE)")
            # Existing libraries already contain the display credits. No audio rescan required.
            for row in db.execute("""SELECT id, artist FROM tracks t WHERE NOT EXISTS
                                   (SELECT 1 FROM track_artists a WHERE a.trackId=t.id)"""):
                _index_artists(db, row["id"], row["artist"])
            # Indexed substring search with a fallback for SQLite builds without FTS5.
            self._fts = False
            try:
                existing = db.execute("SELECT 1 FROM sqlite_master WHERE name='terms_index'").fetchone()
                db.executescript("""
                CREATE VIRTUAL TABLE IF NOT EXISTS terms_index USING fts5(
                    terms, content='tracks', content_rowid='id', tokenize='trigram');
                CREATE TRIGGER IF NOT EXISTS terms_ins AFTER INSERT ON tracks BEGIN
                    INSERT INTO terms_index(rowid,terms) VALUES(new.id,new.terms);
                END;
                CREATE TRIGGER IF NOT EXISTS terms_del AFTER DELETE ON tracks BEGIN
                    INSERT INTO terms_index(terms_index,rowid,terms) VALUES('delete',old.id,old.terms);
                END;
                CREATE TRIGGER IF NOT EXISTS terms_up AFTER UPDATE OF terms ON tracks BEGIN
                    INSERT INTO terms_index(terms_index,rowid,terms) VALUES('delete',old.id,old.terms);
                    INSERT INTO terms_index(rowid,terms) VALUES(new.id,new.terms);
                END;
                """)
                if not existing:
                    db.execute("INSERT INTO terms_index(terms_index) VALUES('rebuild')")
                self._fts = True
            except sqlite3.OperationalError as exc:
                if not any(k in str(exc) for k in ("tokenizer", "no such module")):
                    raise

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.database, timeout=12)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=NORMAL")
            with db:
                yield db
        finally:
            db.close()

    def folders(self):
        with self._db() as db:
            return [r[0] for r in db.execute("SELECT path FROM roots ORDER BY path COLLATE NOCASE")]

    def excluded_folders(self):
        with self._db() as db:
            return [row[0] for row in db.execute("SELECT path FROM excluded_folders ORDER BY prefix")]

    def exclude_folder(self, path, exclude):
        """Change library visibility without touching tracks, queues or user tags."""
        if isinstance(path, Path):
            path = str(path)
        if not isinstance(path, str) or "\0" in path or not os.path.isabs(path) or not isinstance(exclude, bool):
            raise ValueError("文件夹或排除状态无效")
        path = os.path.abspath(path)
        prefix, stop = _folder_bounds(path)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if exclude:
                root = db.execute("SELECT path FROM roots WHERE pathKey=?", (_key(path),)).fetchone()
                if not root:
                    # A folder may contain only subfolders, or it may be the
                    # parent of individually imported files with no root.
                    within_root = any(prefix.startswith(_prefix(r[0])) for r in db.execute("SELECT path FROM roots"))
                    if within_root:
                        match = db.execute(
                            "SELECT 1 FROM tracks WHERE pathKey>=? AND pathKey<? LIMIT 1", (prefix, stop)
                        ).fetchone()
                    else:
                        match = db.execute(
                            "SELECT 1 FROM tracks WHERE folder=? COLLATE NOCASE LIMIT 1", (path,)
                        ).fetchone()
                    if not match:
                        raise ValueError("请从已导入的文件夹中选择")
                added = db.execute(
                    "INSERT OR IGNORE INTO excluded_folders(prefix,stop,path) VALUES(?,?,?)",
                    (prefix, stop, root[0] if root else path),
                )
                if added.rowcount:
                    db.execute(
                        "INSERT OR IGNORE INTO excluded_tracks SELECT id FROM tracks WHERE pathKey>=? AND pathKey<?",
                        (prefix, stop),
                    )
            elif db.execute("DELETE FROM excluded_folders WHERE prefix=?", (prefix,)).rowcount:
                # An excluded parent still covers this whole range. Otherwise,
                # update just this branch and retain any nested exclusions.
                parent = db.execute(
                    "SELECT 1 FROM excluded_folders WHERE prefix<=? AND stop>? LIMIT 1", (prefix, prefix)
                ).fetchone()
                if not parent:
                    db.execute("""DELETE FROM excluded_tracks WHERE trackId IN
                        (SELECT id FROM tracks WHERE pathKey>=? AND pathKey<?)""", (prefix, stop))
                    db.execute("""INSERT OR IGNORE INTO excluded_tracks
                        SELECT t.id FROM excluded_folders f CROSS JOIN tracks t
                        WHERE f.prefix>=? AND f.prefix<? AND t.pathKey>=f.prefix AND t.pathKey<f.stop""",
                               (prefix, stop))
            return [row[0] for row in db.execute("SELECT path FROM excluded_folders ORDER BY prefix")]

    def present_ids(self):
        """An existing queue only loses files that were removed or went missing."""
        with self._db() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM tracks WHERE missing=0")]
        with self._preview_lock:
            ids.extend(self._previews)
        return ids

    def id_for_path(self, path: Path) -> int | None:
        """Look up a scanned file by the same normalized key used during import."""
        with self._db() as db:
            row = db.execute("SELECT id FROM tracks WHERE pathKey=? AND missing=0", (_key(path),)).fetchone()
        return row[0] if row else None

    def indexed_folder_ids(self, path):
        """Management and test artwork also need tracks hidden from browsing."""
        with self._db() as db:
            return [r[0] for r in db.execute(
                "SELECT id FROM tracks WHERE pathKey>=? AND pathKey<? ORDER BY id", _folder_bounds(path)
            )]

    def scan(self, paths: list[str], progress=None, *, files_only=False):
        """Probe outside write transactions, then commit batches so playback stays responsive."""
        with self._lock, self._db() as db:
            result = dict(
                scanned=0, added=0, updated=0, unchanged=0, failed=0, missing=0, current="", errors=[]
            )
            pending = []
            seen = set()
            unreadable = set()
            last_progress = 0.0

            def report(force=False):
                nonlocal last_progress
                if progress and (force or time.monotonic() - last_progress >= 0.15):
                    last_progress = time.monotonic()
                    progress({**result, "errors": result["errors"].copy()})

            def failure(path, exc):
                result["failed"] += 1
                if len(result["errors"]) < 20:
                    result["errors"].append(f"{path} · {str(exc)[:240]}")

            def commit_batch():
                if not pending:
                    return
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for entry in pending:
                        if isinstance(entry, int):
                            db.execute("UPDATE tracks SET missing=0 WHERE id=?", (entry,))
                            continue
                        path, key, stat, labels, media = entry
                        old = db.execute(
                            "SELECT id, edits FROM tracks WHERE pathKey=?", (key,)
                        ).fetchone()
                        tags = json.dumps(labels, ensure_ascii=False)
                        if old:
                            labels.update(json.loads(old["edits"]))
                        data = dict(
                            path=str(path),
                            folder=str(path.parent),
                            pathKey=key,
                            mtime=stat.st_mtime_ns,
                            size=stat.st_size,
                            **labels,
                            **media,
                            tags=tags,
                            releaseKey=_release_key(labels),
                            titleInitial=_ALPHABET.index(_initial(labels["title"])),
                            terms=_terms(labels, str(path)),
                            missing=0,
                        )
                        if old:
                            sql = ",".join(f"{k}=?" for k in data)
                            db.execute(f"UPDATE tracks SET {sql} WHERE id=?", [*data.values(), old["id"]])
                            track_id = old["id"]
                            result["updated"] += 1
                        else:
                            data["added"] = int(time.time())
                            inserted = db.execute(
                                f"INSERT INTO tracks ({','.join(data)}) VALUES ({','.join('?' * len(data))})",
                                list(data.values()),
                            )
                            track_id = inserted.lastrowid
                            result["added"] += 1
                        _index_artists(db, track_id, labels["artist"])
                pending.clear()

            def visit(path, scan_root=None):
                if path.suffix.lower() not in EXTENSIONS:
                    return
                key = _key(path)
                if key in seen:
                    return
                seen.add(key)
                result["scanned"] += 1
                result["current"] = str(path)
                try:
                    stat = path.stat()
                    row = db.execute(
                        "SELECT id,size,mtime,missing FROM tracks WHERE pathKey=?", (key,)
                    ).fetchone()
                    if row and row["size"] == stat.st_size and row["mtime"] == stat.st_mtime_ns:
                        result["unchanged"] += 1
                        if row["missing"]:
                            pending.append(row["id"])
                    else:
                        labels, media = _probe(path, stat.st_size, scan_root)
                        pending.append((path, key, stat, labels, media))
                except Exception as exc:
                    failure(path, exc)
                    # A directory entry was present even if stat or tag reading
                    # failed. Only a successful probe can enter an Explorer queue.
                    unreadable.add(key)
                if len(pending) >= 64:
                    commit_batch()
                report()

            for raw in paths:
                if not raw:
                    continue
                root = Path(os.path.abspath(raw))
                if root.is_file():
                    visit(root)
                    continue
                if files_only or not root.is_dir():
                    failure(root, "找不到文件或目录")
                    continue
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO roots(pathKey,path) VALUES(?,?)", (_key(root), str(root))
                    )
                errors = []
                for base, dirs, files in os.walk(root, onerror=errors.append):
                    # Windows junctions can create cycles even with followlinks=False.
                    dirs[:] = sorted(d for d in dirs if not _is_link(os.path.join(base, d)))
                    for name in sorted(files):
                        visit(Path(base) / name, root)
                commit_batch()
                if errors:
                    for error in errors[:20]:
                        failure(error.filename, error)
                    continue
                prefix = _prefix(root)
                stale = [
                    (row[0],)
                    for row in db.execute(
                        "SELECT id,pathKey FROM tracks WHERE missing=0 AND substr(pathKey,1,?)=?",
                        (len(prefix), prefix),
                    )
                    if row[1] not in seen
                ]
                with db:
                    db.executemany("UPDATE tracks SET missing=1 WHERE id=?", stale)
                result["missing"] += len(stale)
            commit_batch()
            result["current"] = ""
            if files_only:
                # Explorer selections are ordered. A failed probe must not
                # resurrect stale metadata for a file that has been replaced.
                keys = list(dict.fromkeys(_key(path) for path in paths if path))
                result["ids"] = [row[0] for row in db.execute(
                    "SELECT tracks.id FROM json_each(?) AS files "
                    "JOIN tracks ON tracks.pathKey=files.value WHERE tracks.missing=0 ORDER BY files.key",
                    (json.dumps([key for key in keys if key in seen and key not in unreadable]),),
                )]
            report(True)
            return result

    def remove(self, ids):
        with self._lock, self._db() as db:
            return db.executemany("DELETE FROM tracks WHERE id=?", ((int(i),) for i in ids)).rowcount

    def remove_folder(self, path):
        prefix = _prefix(path)
        with self._lock, self._db() as db:
            db.execute(
                "DELETE FROM roots WHERE pathKey=? OR substr(pathKey,1,?)=?",
                (_key(path), len(prefix), prefix),
            )
            db.execute("DELETE FROM excluded_folders WHERE prefix>=? AND prefix<?", _folder_bounds(path))
            return db.execute(
                "DELETE FROM tracks WHERE substr(pathKey,1,?)=?", (len(prefix), prefix)
            ).rowcount

    def _smart_members(self, db, rules):
        """Resolve the ordered prefix before view filters, playback checks and pagination."""
        # A saved list without an explicit sort has always used insertion order,
        # including a "recent" condition that normally implies a different sort.
        source, args, order = self._select(db, {"sort": "id", **rules}, match_any=rules.get("match") == "any")
        columns = "t.id"
        if "maxDuration" in rules:
            columns += f", sum(t.duration) OVER ({order} ROWS UNBOUNDED PRECEDING) AS elapsed"
        sql = "SELECT " + columns + source
        if "maxTracks" in rules:
            sql += order + " LIMIT ?"
            args.append(rules["maxTracks"])
        if "maxDuration" in rules:
            # Keep whole songs. Discard floating-point noise at a full-second boundary.
            sql = f"SELECT id FROM ({sql}) WHERE round(elapsed, 6) <= ?"
            args.append(rules["maxDuration"])
        return sql, args

    def _select(self, db, opts, folder_search=False, artist_groups=False, *, match_any=False):
        opts = dict(opts or {})
        source, where, values = " FROM visible_tracks t", [], []
        if artist_groups:
            source += " JOIN track_artists a ON a.trackId=t.id"
        default_order = "id"
        if opts.get("playlist"):
            pid = int(opts["playlist"])
            row = db.execute("SELECT rules FROM lists WHERE id=?", (pid,)).fetchone()
            if not row:
                where.append("0")
            elif row["rules"] is not None:
                # A view's search and filters must narrow, never replace, the saved criteria.
                rules = json.loads(row["rules"])
                members, rule_args = self._smart_members(db, rules)
                where.append("t.id IN (" + members + ")")
                values.extend(rule_args)
                if not opts.get("sort"):
                    opts["sort"] = rules.get("sort", "id")
                    opts.setdefault("desc", rules.get("desc", False))
            else:
                source += " JOIN entries e ON e.trackId=t.id"
                where.append("e.listId=?")
                values.append(pid)
                default_order = "playlist"
        terms = str(opts.get("search") or "").replace("\0", "")[:512].split()[:32]
        # The text box is one criterion: even in "any" mode all its words
        # must match, including queries split between FTS and short tokens.
        indexed, search = [], []
        for word in terms:
            term = _fold(word)
            if folder_search or opts.get("folder"):
                search.append("(instr(t.terms,?)>0 OR instr(lower(t.folder),?)>0)")
                values.extend((term, word.lower()))
            elif self._fts and len(term) >= 3:
                indexed.append('"' + term.replace('"', '""') + '"')
            else:
                search.append("instr(t.terms,?)>0")
                values.append(term)
        if indexed:
            search.append("t.id IN (SELECT rowid FROM terms_index WHERE terms_index MATCH ?)")
            values.append(" AND ".join(indexed))
        if search:
            where.append("(" + " AND ".join(search) + ")")
        release = opts.get("releaseKey")
        if release is not None:
            if not isinstance(release, str) or not release:
                raise ValueError("无效的专辑标识")
            if release.startswith("track:"):
                where.append("t.releaseKey='' AND t.id=?")
                values.append(release[6:])
            else:
                where.append("t.releaseKey=?")
                values.append(release)
        for key in ("genre", "format") if release is not None else ("album", "genre", "format"):
            if opts.get(key):
                where.append(f"t.{key}=? COLLATE NOCASE")
                values.append(str(opts[key]))
        # Expand credits only for artist tiles. The track query must count each duet once.
        artist_conditions = []
        if opts.get("artist"):
            # A collaborator's detail page can intersect the current scope on a duet.
            where.append("t.id IN (SELECT trackId FROM track_artists WHERE name=?)")
            values.append(str(opts["artist"]))
            if opts.get("albumGroups"):
                # The artist header counts all named releases, including singles.
                where.append("t.releaseKey<>''")
        artists = opts.get("artists")
        if artists == "liked":
            artist_conditions.append("a.name IN (SELECT name FROM favorite_artists)")
        elif artists == "fromFavorites":
            artist_conditions.append("a.name IN (SELECT f.name FROM track_artists f "
                                     "JOIN visible_tracks song ON song.id=f.trackId WHERE song.favorite=1)")
        elif artists is not None:
            if not isinstance(artists, list) or not all(isinstance(name, str) for name in artists):
                raise ValueError("艺术家筛选条件无效")
            # Bind one parameter even when thousands of artists are selected.
            artist_conditions.append("a.name IN (SELECT value FROM json_each(?))")
            values.append(json.dumps(artists, ensure_ascii=False))
        if artist_conditions:
            condition = " AND ".join(artist_conditions)
            where.append(condition if artist_groups else
                         f"t.id IN (SELECT a.trackId FROM track_artists a WHERE {condition})")
        for key in ("favorite", "lossless", "missing"):
            if opts.get(key) is not None:
                where.append(f"t.{key}=?")
                values.append(int(bool(opts[key])))
        if opts.get("folder"):
            if opts.get("recursive", True):
                prefix = _prefix(opts["folder"])
                where.append("substr(t.pathKey,1,?)=?")
                values.extend((len(prefix), prefix))
            else:
                where.append("t.folder=? COLLATE NOCASE")
                values.append(os.path.abspath(opts["folder"]))
        if opts.get("recent"):
            recent = opts["recent"]
            where.append("t.lastPlayed>0" if recent is True else "t.lastPlayed>=?")
            if recent is not True:
                values.append(int(time.time()) - max(0, int(recent)) * 86400)
            if not opts.get("sort"):
                opts["sort"] = "lastPlayed"
                opts.setdefault("desc", True)
        if opts.get("addedDays"):
            where.append("t.added>=?")
            values.append(int(time.time()) - max(0, int(opts["addedDays"])) * 86400)
        # The two ends of a range are also a single criterion.
        for column, bounds in (
            ("year", (("minYear", ">="), ("maxYear", "<="))),
            ("plays", (("minPlays", ">="), ("maxPlays", "<="))),
            ("rating", (("minRating", ">="),)),
        ):
            parts = []
            for key, op in bounds:
                if opts.get(key) not in (None, ""):
                    parts.append(f"t.{column}{op}?")
                    values.append(int(opts[key]))
            if parts:
                where.append("(" + " AND ".join(parts) + ")")
        if where:
            source += " WHERE " + (" OR " if match_any else " AND ").join(where)
        sort = opts.get("sort") or default_order
        if sort not in _SORT or sort == "playlist" and default_order != "playlist":
            sort = default_order
        order = "e.seq" if sort == "playlist" else "t." + sort
        if sort in (*_TEXT, "format", "folder", "path"):
            order += " COLLATE NOCASE"
        if opts.get("desc"):
            order += " DESC"
        if sort == "artist":
            order += ", t.album COLLATE NOCASE"
        if sort == "album":
            # Sort by title before the serialized key ("A" precedes "A Part 2").
            direction = " DESC" if opts.get("desc") else ""
            order = f"{_RELEASE_TITLE}{direction}, t.releaseKey{direction}"
        if sort in ("artist", "album"):
            order += ", t.discNumber, t.trackNumber"
        if sort != "id":
            order += ", t.id" + (" DESC" if opts.get("desc") else "")
        if opts.get("alpha"):
            direction = " DESC" if opts.get("desc") else ""
            order = f"t.titleInitial{direction}, t.title COLLATE NOCASE{direction}, t.id{direction}"
        return source, values, " ORDER BY " + order

    def query(self, opts=None):
        opts = opts or {}
        limit = max(0, min(int(opts.get("limit", 200)), 10000))
        offset = max(0, int(opts.get("offset", 0)))
        with self._db() as db:
            db.execute("BEGIN")
            source, args, order = self._select(db, opts)
            # Header metadata covers the entire filtered set, not just the first
            # 100 tracks. Keep subsequent virtual-scroll reads on the cheap path.
            fields = "count(*) AS total, total(t.duration) AS duration"
            if not offset and opts.get("detail") and (opts.get("artist") or opts.get("album")):
                fields += f", {_COVER_ID}, min(nullif(t.year,0)) AS firstYear, max(t.year) AS lastYear"
                if opts.get("artist"):
                    fields += ", count(DISTINCT nullif(t.releaseKey,'')) AS albumCount"
                else:
                    fields += f", {_ALBUM_CREDIT} AS credit"
            summary = {} if opts.get("pageOnly") is True else db.execute("SELECT " + fields + source, args).fetchone()
            sql = (
                "SELECT "
                + ",".join("t." + name for name in _VISIBLE)
                + source
                + order
                + " LIMIT ? OFFSET ?"
            )
            tracks = [_track(row) for row in db.execute(sql, args + [limit, offset])]
            result = dict(summary, items=tracks)
            if opts.get("alpha") and not offset:
                counts = db.execute("SELECT t.titleInitial, count(*)" + source + " GROUP BY t.titleInitial"
                                    " ORDER BY t.titleInitial" + (" DESC" if opts.get("desc") else ""), args)
                starts = {}
                index = 0
                for bucket, count in counts:
                    starts[_ALPHABET[bucket]] = index
                    index += count
                result["initials"] = starts
            return result

    def query_ids(self, opts=None):
        with self._db() as db:
            if opts and opts.get("albumGroups") and not opts.get("artist"):
                # Match the album browser before omitting missing files for
                # playback. Only IDs and album names go through the window.
                scope = {key: opts.get(key) for key in ("search", "artists", "lossless", "sort", "desc")}
                source, args, order = self._select(db, scope)
                source = (
                    " FROM tracks t WHERE t.id IN (SELECT id FROM ("
                    "SELECT t.id,t.releaseKey,count(*) OVER (PARTITION BY t.releaseKey) AS albumSize"
                    + source + ") WHERE releaseKey<>'' AND albumSize >= 2)"
                )
                if opts.get("missing") is not None:
                    source += " AND t.missing=?"
                    args.append(int(bool(opts["missing"])))
            else:
                source, args, order = self._select(db, opts)
            return [r[0] for r in db.execute("SELECT t.id" + source + order, args)]

    def groups(self, kind: str, search="", *, artist=None, artists=None, lossless=None, alpha=False,
               include_release=False):
        if kind not in ("artist", "album", "folder"):
            raise ValueError("仅支持按专辑、艺术家或文件夹分组")
        with self._db() as db:
            opts = dict(search=search, artists=artists, lossless=lossless)
            if kind == "album" and artist:
                opts.update(artist=artist, albumGroups=True)
            source, args, _ = self._select(db, opts, folder_search=kind == "folder", artist_groups=kind == "artist")
            key = "a.name" if kind == "artist" else f"t.{kind}"
            group = "t.releaseKey" if kind == "album" else f"{key} COLLATE NOCASE"
            credit = "a.name" if kind == "artist" else _ALBUM_CREDIT
            flags = (
                ", a.name IN (SELECT name FROM favorite_artists) AS liked, "
                "max(t.favorite) AS fromFavorites, "
                "group_concat(CASE WHEN t.artist<>a.name THEN t.id END) AS sharedIds"
                if kind == "artist" else ""
            )
            sql = (
                f"SELECT {key} AS name, {credit} AS artist, COUNT(*) AS count, "
                f"{_COVER_ID}, max(t.year) AS year"
                + flags
                + (", t.releaseKey" if kind == "album" and include_release else "")
                + source
                + f" GROUP BY {group}"
                + (" HAVING t.releaseKey<>'' AND count(*) >= 2" if kind == "album" and not artist else "")
                + (f" ORDER BY {_RELEASE_TITLE}, t.releaseKey" if kind == "album" else " ORDER BY name COLLATE NOCASE")
            )
            rows = [dict(row) for row in db.execute(sql, args)]
            if alpha and kind != "folder":
                for row in rows:
                    row["initial"] = _initial(row["name"])
                rows.sort(key=lambda r: _ALPHABET.index(r["initial"]))
            return rows

    def visible_artists(self, names):
        """Resolve portrait requests against the visible library, never arbitrary search terms."""
        with self._db() as db:
            return [name for name in names if db.execute(
                """SELECT 1 FROM track_artists a JOIN visible_tracks v ON v.id=a.trackId
                   WHERE a.name=? LIMIT 1""", (name,)
            ).fetchone()]

    def favorite_artist(self, name, value):
        if not isinstance(name, str) or not name or not isinstance(value, bool):
            raise ValueError("艺术家或收藏状态无效")
        with self._db() as db:
            if value:
                db.execute("INSERT OR IGNORE INTO favorite_artists(name) VALUES(?)", (name,))
            else:
                db.execute("DELETE FROM favorite_artists WHERE name=?", (name,))
        return value

    def album_accents(self):
        with self._db() as db:
            return dict(db.execute("SELECT identity, color FROM album_accents"))

    def set_album_accent(self, id, album_key, color):
        if type(id) is not int or not 0 < id < 2**63:
            raise ValueError("曲目编号无效")
        if color is not None:
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError("专辑强调色应为六位十六进制颜色")
            color = color.lower()
        with self._db() as db:
            # Keep the metadata check and write in one transaction. A stale
            # picker must not change an unrelated album after a tag edit.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,album,albumArtist,artist FROM tracks WHERE id=?", (id,)).fetchone()
            if row is None:
                raise ValueError("曲目不存在")
            identity = _album_key(row)
            if album_key != identity:
                raise ValueError("专辑信息已变化，请重新选择颜色")
            if color is None:
                db.execute("DELETE FROM album_accents WHERE identity=?", (identity,))
            else:
                db.execute("INSERT OR REPLACE INTO album_accents(identity,color) VALUES(?,?)", (identity, color))
        return color

    def register_preview(self, path: Path, *, title: str, artist: str, duration: float,
                         cover: Path | None = None) -> int:
        """Expose an in-progress local stream to the player without probing or indexing it."""
        duration = float(duration)
        if not math.isfinite(duration) or duration < 0:
            raise ValueError("无效的试听时长")
        row = dict.fromkeys(_VISIBLE, 0)
        row.update(path=str(path), folder="", title=title, artist=artist, album="", albumArtist="",
                   genre="", duration=duration, format="在线")
        with self._preview_lock:
            track_id = self._next_preview
            self._next_preview -= 1
            row["id"] = track_id
            self._previews[track_id] = (row, str(cover) if cover else None)
            return track_id

    def forget_preview(self, id):
        with self._preview_lock:
            self._previews.pop(int(id), None)

    def get(self, id):
        if int(id) < 0:
            with self._preview_lock:
                preview = self._previews.get(int(id))
            return dict(_track(preview[0]), online=True) if preview else None
        with self._db() as db:
            return _track(db.execute("SELECT * FROM tracks WHERE id=?", (int(id),)).fetchone())

    def get_many(self, ids):
        """Fetch a queue window in one read, retaining order, duplicates and missing slots."""
        if not ids:
            return []
        columns = ",".join(_VISIBLE)
        with self._db() as db:
            rows = db.execute(f"SELECT {columns} FROM tracks WHERE id IN (SELECT value FROM json_each(?))",
                              (json.dumps(ids),))
            by_id = {row["id"]: _track(row) for row in rows}
        return [self.get(i) if type(i) is int and i < 0 else by_id.get(i) for i in ids]

    def edit(self, id, fields: dict):
        """Store overrides separately. Passing null for a field restores its scanned value."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tracks WHERE id=?", (int(id),)).fetchone()
            if row is None:
                return None
            edits = json.loads(row["edits"])
            rating = row["rating"]
            for key, value in fields.items():
                if key == "rating":
                    rating = max(0, min(5, int(value or 0)))
                elif key not in _LABELS:
                    raise ValueError(f"该字段不可编辑 · {key}")
                elif value is None:
                    edits.pop(key, None)
                elif key in _NUMERIC:
                    edits[key] = max(0, min(9999, int(value or 0)))
                else:
                    edits[key] = _text(value)
                    if not edits[key] and key in ("title", "artist", "album"):
                        edits.pop(key)
            labels = {**json.loads(row["tags"]), **edits}
            updates = dict(
                **labels,
                edits=json.dumps(edits, ensure_ascii=False),
                releaseKey=_release_key(labels),
                titleInitial=_ALPHABET.index(_initial(labels["title"])),
                rating=rating,
                terms=_terms(labels, row["path"]),
            )
            sql = "UPDATE tracks SET " + ",".join(f"{k}=?" for k in updates) + " WHERE id=?"
            db.execute(sql, [*updates.values(), int(id)])
            if labels["artist"] != row["artist"]:
                _index_artists(db, int(id), labels["artist"])
            return _track(db.execute("SELECT * FROM tracks WHERE id=?", (int(id),)).fetchone())

    def favorite(self, id, value: bool):
        with self._db() as db:
            db.execute("UPDATE tracks SET favorite=? WHERE id=?", (int(bool(value)), int(id)))
            return _track(db.execute("SELECT * FROM tracks WHERE id=?", (int(id),)).fetchone())

    def record(self, id, seconds, played: bool):
        seconds, count = float(seconds), int(bool(played))
        if not math.isfinite(seconds) or seconds < 0 or (not count and not seconds):
            return
        with self._db() as db:
            result = db.execute(
                "UPDATE tracks SET listened=listened+?, plays=plays+?, lastPlayed=? WHERE id=?",
                (seconds, count, int(time.time()), int(id)),
            )
            if result.rowcount:
                db.execute(
                    """INSERT INTO days(day,seconds,plays) VALUES(?,?,?) ON CONFLICT(day)
                    DO UPDATE SET seconds=seconds+excluded.seconds, plays=plays+excluded.plays""",
                    (dt.date.today().isoformat(), seconds, count),
                )

    def stats(self):
        today = dt.date.today()
        week = [(today - dt.timedelta(days=i)).isoformat() for i in reversed(range(7))]
        with self._db() as db:
            db.execute("BEGIN")
            data = dict(
                db.execute("""
                SELECT count(*) AS tracks, count(DISTINCT nullif(releaseKey,'')) AS albums,
                    (SELECT count(DISTINCT a.name) FROM track_artists a
                     JOIN visible_tracks v ON v.id=a.trackId) AS artists, coalesce(sum(favorite),0) AS favorites,
                    total(duration) AS duration, coalesce(sum(lossless),0) AS lossless,
                    coalesce(sum(missing),0) AS missing FROM visible_tracks
            """).fetchone()
            )
            data.update(
                dict(
                    db.execute(
                        "SELECT total(seconds) AS listened, coalesce(sum(plays),0) AS plays FROM days"
                    ).fetchone()
                )
            )
            days = {
                row[0]: dict(row)
                for row in db.execute(
                    "SELECT day AS date, seconds, plays FROM days WHERE day BETWEEN ? AND ?",
                    (week[0], week[-1]),
                )
            }
            data["week"] = [days.get(date, dict(date=date, seconds=0, plays=0)) for date in week]
            data["today"] = data["week"][-1]["seconds"]
            data["topArtists"] = [
                dict(r)
                for r in db.execute("""
                SELECT a.name AS artist, total(listened) AS seconds, sum(plays) AS plays FROM visible_tracks t
                JOIN track_artists a ON a.trackId=t.id
                WHERE listened>0 OR plays>0 GROUP BY a.name ORDER BY seconds DESC, plays DESC LIMIT 10
            """)
            ]
            return data

    def playlists(self, *, covers=False):
        with self._db() as db:
            db.execute("BEGIN")
            # SQLite takes trackId from the minimum-seq row when min() is
            # the only min/max aggregate. seq is unique, including after edits.
            regular = {
                r["listId"]: (r["n"], r["trackId"])
                for r in db.execute(
                    "SELECT e.listId,count(*) AS n,min(e.seq),e.trackId "
                    "FROM entries e JOIN visible_tracks t ON t.id=e.trackId GROUP BY e.listId"
                )
            }
            result = []
            for row in db.execute("SELECT * FROM lists ORDER BY id"):
                if row["rules"] is None:
                    count, first = regular.get(row["id"], (0, 0))
                    item = dict(id=row["id"], name=row["name"], count=count, rules=None)
                elif not covers:
                    result.append(self._playlist(db, row))
                    continue
                else:
                    rules = json.loads(row["rules"])
                    members, args = self._smart_members(db, rules)
                    # Apply the same order as the smart list view, including
                    # limits on the ordered prefix, without a second connection.
                    _, _, order = self._select(db, {"sort": rules.get("sort", "id"), "desc": rules.get("desc")})
                    count, first = db.execute(
                        "WITH members AS MATERIALIZED (" + members + ") "
                        "SELECT (SELECT count(*) FROM members), coalesce(("
                        "SELECT t.id FROM members m JOIN tracks t ON t.id=m.id" + order + " LIMIT 1),0)", args
                    ).fetchone()
                    item = dict(id=row["id"], name=row["name"], count=count, rules=rules)
                if covers:
                    item["coverId"] = first
                result.append(item)
            return result

    def _playlist(self, db, row):
        rules = None
        if row["rules"] is None:
            count = db.execute("SELECT count(*) FROM entries e JOIN visible_tracks t ON t.id=e.trackId "
                               "WHERE e.listId=?", (row["id"],)).fetchone()[0]
        else:
            rules = json.loads(row["rules"])
            members, args = self._smart_members(db, rules)
            count = db.execute("SELECT count(*) FROM (" + members + ")", args).fetchone()[0]
        return dict(id=row["id"], name=row["name"], count=count, rules=rules)

    @staticmethod
    def _playlist_values(name, rules):
        name = str(name or "").strip()
        if not name:
            raise ValueError("请填写歌单名")
        if rules is not None:
            if (not isinstance(rules, dict) or set(rules) - _RULES or
                    rules.get("match", "all") not in ("all", "any")):
                raise ValueError("智能歌单规则无效")
            for key in ("maxTracks", "maxDuration"):
                if key in rules and (type(rules[key]) is not int or not 0 < rules[key] < 2**63):
                    raise ValueError("歌单首数和时长上限应为正整数")
        return name[:128], json.dumps(
            rules, ensure_ascii=False, allow_nan=False
        ) if rules is not None else None

    def create_playlist(self, name, rules=None, track_ids=None):
        """Commit the name and an optional ordered queue snapshot together."""
        values = self._playlist_values(name, rules)
        if rules is not None and track_ids:
            raise ValueError("智能歌单由规则自动更新")
        with self._db() as db:
            pid = db.execute("INSERT INTO lists(name,rules) VALUES(?,?)", values).lastrowid
            if track_ids:
                self._insert_entries(db, pid, track_ids)
            return self._playlist(db, db.execute("SELECT * FROM lists WHERE id=?", (pid,)).fetchone())

    def edit_playlist(self, id, name, rules=None):
        """Rename a playlist, optionally replacing an existing smart query atomically."""
        pid = int(id)
        label, new_rules = self._playlist_values(name, rules)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT rules FROM lists WHERE id=?", (pid,)).fetchone()
            if previous is None:
                raise ValueError("找不到歌单")
            if previous["rules"] is None and new_rules is not None:
                raise ValueError("普通歌单不接受智能规则")
            if new_rules is None:
                new_rules = previous["rules"]
            db.execute("UPDATE lists SET name=?,rules=? WHERE id=?", (label, new_rules, pid))
            return self._playlist(db, db.execute("SELECT * FROM lists WHERE id=?", (pid,)).fetchone())

    def delete_playlist(self, id):
        with self._db() as db:
            return db.execute("DELETE FROM lists WHERE id=?", (int(id),)).rowcount

    def add_to_playlist(self, playlist_id, track_ids):
        return self._change_entries(playlist_id, track_ids, add=True)

    def remove_from_playlist(self, playlist_id, track_ids):
        return self._change_entries(playlist_id, track_ids, add=False)

    @staticmethod
    def _insert_entries(db, pid, track_ids):
        return db.executemany(
            "INSERT OR IGNORE INTO entries(listId,trackId) SELECT ?,id FROM tracks WHERE id=?",
            ((pid, int(i)) for i in track_ids),
        ).rowcount

    def _change_entries(self, playlist_id, track_ids, add):
        pid = int(playlist_id)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT rules FROM lists WHERE id=?", (pid,)).fetchone()
            if row is None:
                raise ValueError("找不到歌单")
            if row["rules"] is not None:
                raise ValueError("智能歌单由规则自动更新")
            if add:
                return self._insert_entries(db, pid, track_ids)
            return db.executemany("DELETE FROM entries WHERE listId=? AND trackId=?",
                                  ((pid, int(i)) for i in track_ids)).rowcount

    def cover(self, id, size=512, *, poster=False):
        """Create a disk thumbnail lazily. Never accept arbitrary paths from the UI."""
        if int(id) < 0:
            with self._preview_lock:
                preview = self._previews.get(int(id))
            return preview[1] if preview else None
        # A square cover fills about 1.15 screen heights on the glass layer.
        # Keep a separate, lossless rendition for that layer only.
        size = 3072 if poster else max(32, min(2048, int(size)))
        with self._db() as db:
            row = db.execute("SELECT path,mtime,size FROM tracks WHERE id=?", (int(id),)).fetchone()
        if not row:
            return None
        path = Path(row["path"])
        with self._cover_locks[int(id) % len(self._cover_locks)]:
            artwork, stamp = [], [str(path), row["mtime"], row["size"]]
            for stem in (path.stem, "cover", "folder", "front", "album"):
                for ext in ("jpg", "png", "jpeg", "webp"):
                    image = path.with_name(f"{stem}.{ext}")
                    try:
                        stat = image.stat()
                    except OSError:
                        continue
                    if 0 < stat.st_size <= 32 * 1024 * 1024:
                        artwork.append(image)
                        stamp.extend([str(image), stat.st_mtime_ns, stat.st_size])
            if not artwork:
                folder = path.parent
                if folder.name.casefold() in _BACKING:
                    folder = folder.parent
                try:
                    image = _album_art(folder, folder.stat().st_mtime_ns)
                    if image:
                        stat = image.stat()
                        if 0 < stat.st_size <= 32 * 1024 * 1024:
                            artwork.append(image)
                            stamp.extend([str(image), stat.st_mtime_ns, stat.st_size])
                except OSError:
                    pass
            digest = hashlib.blake2s(repr(stamp).encode(), digest_size=10).hexdigest()
            if poster:
                dest = self.covers / "liquid" / f"{int(id)}-{digest}-{size}.png"
            else:
                dest = self.covers / f"{int(id)}-{digest}-{size}.jpg"
            if dest.is_file():
                return str(dest)
            # Never store a negative cache if the underlying media is unavailable.
            empty = self.covers / f"{int(id)}-{digest}.none"
            if empty.is_file():
                return None
            try:
                content = _embedded(path)
            except Exception:
                content = None
            if content and len(content) <= 32 * 1024 * 1024:
                artwork.insert(0, io.BytesIO(content))
            for source in artwork:
                try:
                    with Image.open(source) as image:
                        if image.width * image.height > 40_000_000:
                            continue
                        image.draft("RGB", (size, size))
                        image.thumbnail((size, size), Image.Resampling.LANCZOS, reducing_gap=2)
                        rgb = ImageOps.exif_transpose(image).convert("RGB")
                    if poster:
                        dest.parent.mkdir(exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                        temp_path = Path(tmp.name)
                    try:
                        if poster:
                            rgb.info.clear()
                            rgb.save(temp_path, "PNG", compress_level=1)
                        else:
                            rgb.save(temp_path, "JPEG", quality=90)
                        os.replace(temp_path, dest)
                    finally:
                        temp_path.unlink(missing_ok=True)
                    if poster:
                        _trim_posters(dest)
                    return str(dest)
                except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
                    continue
            if not artwork and path.is_file():
                empty.touch(exist_ok=True)
            return None


def _trim_posters(current):
    """Bound the disposable full-screen cache independently of library thumbnails."""
    try:
        budget = 128 * 1024 * 1024 - current.stat().st_size
        others = (p for p in current.parent.iterdir()
                  if p != current and re.fullmatch(r"\d+-[0-9a-f]{20}-3072\.png", p.name))
        for path in sorted(others, key=lambda p: p.stat().st_mtime_ns, reverse=True):
            budget -= path.stat().st_size
            if budget < 0:
                path.unlink(missing_ok=True)
    except OSError:
        # Another request may have pruned a file or WebView may still be reading it.
        pass


def _is_link(path):
    try:
        stat = os.lstat(path)
        return bool(getattr(stat, "st_file_attributes", 0) & 0x400) or os.path.islink(path)
    except OSError:
        return True
