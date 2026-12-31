"""Relink a closed OTORA profile, normally the staging copy of a restore.

Changes are confined to the profile. Audio and sidecars stay read-only.
Mappings are simultaneous and preserve track identities.
"""

import json
import os
import sqlite3
from contextlib import closing, suppress
from hashlib import blake2s
from pathlib import Path
from tempfile import TemporaryDirectory

from .library import _folder_bounds, _key
from .lyric_cache import read_timings
from .lyric_timing import LyricTiming, _analysis_key, _key as lyric_key
from .lyrics import load_lyrics
from .online_lyrics import OnlineLyrics


def _open(home, readonly):
    file = home.absolute() / "library.sqlite3"
    uri = file.as_uri() + ("?mode=ro" if readonly else "?mode=rw")
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _session(home):
    try:
        state = json.loads((home / "session.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict) or not isinstance(state.get("notes", {}), dict):
        raise ValueError("播放记录格式无效，无法安全迁移歌词关联。")
    return state


def _absolute(value):
    if not isinstance(value, (str, Path)) or "\0" in str(value):
        raise ValueError("请使用完整的文件夹路径。")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("\\\\?\\", "\\\\.\\")):
        raise ValueError(f"无效的绝对路径：{path}")
    if os.name == "nt" and any(":" in part or part.endswith((" ", ".")) or Path(part).is_reserved()
                               for part in path.parts[1:]):
        raise ValueError(f"无效的文件路径：{path}")
    return path


def get_roots(home) -> list[str]:
    """Minimal directory choices for remapping, not a list to archive recursively."""
    home = Path(home)
    folders = set()
    with closing(_open(home, True)) as db:
        for row in db.execute("SELECT path FROM roots"):
            folders.add(_absolute(row[0]))
        for row in db.execute("SELECT path FROM tracks"):
            folders.add(_absolute(row[0]).parent)
    for note in _session(home).get("notes", {}).values():
        if isinstance(note, dict) and note.get("file"):
            folders.add(_absolute(note["file"]).parent)
    return sorted((str(p) for p in folders if folders.isdisjoint(p.parents)), key=str.casefold)


def refresh_missing(home) -> int:
    """Recheck every track after a restore, including paths without mappings."""
    changes = []
    count = 0
    with closing(_open(Path(home), False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT id,path,missing FROM tracks"):
            path = _absolute(row["path"])
            # A backup must never initiate a network connection to an old share.
            try:
                missing = str(path).startswith("\\\\") or not path.is_file()
            except OSError:
                missing = True
            count += int(missing)
            if row["missing"] != missing:
                changes.append((int(missing), row["id"]))
        db.executemany("UPDATE tracks SET missing=? WHERE id=?", changes)
    return count


class _Mappings:
    def __init__(self, mappings):
        if isinstance(mappings, dict):
            mappings = [dict(old=k, new=v) for k, v in mappings.items()]
        if not isinstance(mappings, (list, tuple)):
            raise ValueError("目录对应关系无效。")
        self.pairs = {}
        targets = {}
        for item in mappings:
            if not isinstance(item, dict):
                raise ValueError("请为旧文件夹指定对应的新文件夹。")
            old, new = (_absolute(item.get(k)) for k in ("old", "new"))
            if str(new).startswith("\\\\"):
                raise ValueError("请选择本机目录或可移动硬盘。")
            if old == new:
                continue
            if self.pairs.setdefault(old, new) != new or targets.setdefault(new, old) != old:
                raise ValueError(f"目录对应关系有冲突：{old} → {new}")

    def replace(self, value, *, file=False):
        if not value:
            return value
        path = _absolute(value)
        # Components, never string prefixes or LIKE patterns. The most
        # specific explicit mapping wins, including on a volume root.
        for parent in (path.parents if file else (path, *path.parents)):
            target = self.pairs.get(parent)
            if target is not None:
                return str(target / path.relative_to(parent))
        return value


class _Files:
    """Plan side-file changes first. Publish them alongside the SQLite transaction."""

    def __init__(self, home, counts):
        self.home = home
        self.counts = counts
        self.additions = {}
        self.settings = {}

    def carry(self, source, destination, kind="caches", *, data=None):
        if source == destination or not source.is_file() or destination in self.additions:
            return
        if destination.exists():
            if kind != "caches" and source.read_bytes() != destination.read_bytes():
                raise ValueError(f"目标曲目已有另一份手动校正，无法合并：{destination.name}")
            return
        self.additions[destination] = source, data
        self.counts[kind] += 1

    def commit(self, db):
        # No destructive operations on the original keyed data until all
        # new keys, the session, and the path index have been published.
        with TemporaryDirectory(dir=self.home) as stage:
            created, previous = [], {}
            try:
                for target, (source, data) in self.additions.items():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as f:
                        created.append(target)
                        f.write(source.read_bytes() if data is None else data)
                for target, text in self.settings.items():
                    backup = Path(stage) / target.name
                    backup.write_bytes(target.read_bytes())
                    update = backup.with_suffix(".tmp")
                    update.write_text(text, encoding="utf-8")
                    update.replace(target)
                    previous[target] = backup
                db.commit()
            except BaseException:
                for target, backup in previous.items():
                    backup.replace(target)
                for target in created:
                    target.unlink(missing_ok=True)
                raise
            for source, _ in self.additions.values():
                with suppress(OSError):
                    source.unlink()


_MODELS = (None, "mandarin", "japanese", "english", "mandarin+english", "japanese+english", "basic+english")


def _variants(model):
    # Reuse the real CPU/DirectML key scheme without checking out a model.
    for cjk in range(2 if model and model.startswith(("mandarin", "japanese")) else 1):
        for en in range(2 if model and "english" in model else 1):
            yield dict(pureListening=True, mandarinGpu=cjk, japaneseGpu=cjk, englishGpu=en)


class _Lyrics:
    """Recompute old and new identities from the *same* lyrics, never filenames alone."""

    def __init__(self, files):
        self.files = files
        self.timing = t = LyricTiming(files.home)
        self.online = OnlineLyrics(files.home)
        self.traces = (t._cache, t._ja_cache, t._en_cache)
        self.manual = {p.name.split("-", 1)[0] for p in t.folder.glob("*.json")}
        self.readings = t.reading_store.folder.is_dir()
        self.models = {p.stem for folder in self.traces for p in folder.glob("*.json")}
        self.overlays = {p.stem for p in t._overlays.glob("?/*.json")}
        self.voices = t.reading_store.cache.is_dir()

    def _automatic(self, track, doc, new_key, offset):
        t = self.timing
        updated = dict(doc, timingKey=new_key)
        if self.voices:
            folder = t.reading_store.cache
            self.files.carry(folder / (t._reading_key(track, doc, offset) + ".json"),
                             folder / (t._reading_key(track, updated, offset) + ".json"))
        for model in _MODELS:
            # repair=None denotes the acoustic traces shared by both overlay settings.
            repairs = {True, False} if self.overlays else set()
            if self.models and model:
                repairs.add(None)
            checked = set()
            for repair in repairs:
                old = _analysis_key(track, doc, offset, model, repair=repair)
                if old in checked:
                    continue
                checked.add(old)
                for options in _variants(model):
                    key = t._accelerated_key(old, model, options)
                    if key not in self.overlays and key not in self.models:
                        continue
                    new = _analysis_key(track, updated, offset, model, repair=repair)
                    new = t._accelerated_key(new, model, options)
                    if key in self.models:
                        for folder in self.traces:
                            self.files.carry(folder / f"{key}.json", folder / f"{new}.json")
                    if key in self.overlays and read_timings(t._overlays, key, doc, track["duration"]):
                        source = t._overlays / key[0] / f"{key}.json"
                        target = t._overlays / new[0] / f"{new}.json"
                        # Unlike the acoustic cache, an overlay authenticates
                        # its own identity as well as using it as its name.
                        data = source.read_bytes().replace(key.encode(), new.encode(), 1)
                        self.files.carry(source, target, data=data)

    def migrate(self, track, path, override, new_override, offset):
        key_id = str(track["id"])
        if not (key_id in self.manual or self.readings or self.overlays or self.models or self.voices):
            return
        if str(path).startswith("\\\\") or str(new_override).startswith("\\\\"):
            return
        t, updated = self.timing, dict(track, path=path)
        # The song may already have moved. Its lyrics, not its former
        # directory, prove that a saved edit belongs to this exact version.
        sources = [(load_lyrics(path, new_override, track["duration"]), override, new_override)]
        if new_override:
            sources.append((load_lyrics(path, duration=track["duration"]), None, None))
        cached = self.online.cached(track)
        if cached:
            sources.append((cached, None, None))
            if override:
                sources.append((cached, override, new_override))
        for source, before, after in sources:
            if not source["lines"]:
                continue
            old, new = lyric_key(track, source, before), lyric_key(updated, source, after)
            if old == new:
                continue
            self.files.carry(t._file(track, old), t._file(updated, new), "timings")
            readings = t.reading_store.folder
            self.files.carry(readings / f"{old}.json", readings / f"{new}.json", "readings")
            if self.overlays or self.models or self.voices:
                doc = t._manual(track, dict(source, timingKey=old), old)
                # _analysis_key reads only the file stamp from the track.
                # Looking up the old key with the restored stamp naturally
                # discards estimates for modified audio, even without models.
                self._automatic(updated, doc, new, offset or 0)
                if offset:
                    self._automatic(updated, doc, new, 0)


def _directory_changes(db, mapping, counts, dry_run):
    for table, field in (("roots", "roots"), ("excluded_folders", "excluded")):
        rows = list(db.execute(f"SELECT path FROM {table}"))
        occupied = {_key(r[0]) for r in rows}
        for (old,) in rows:
            new = mapping.replace(old)
            if new == old:
                continue
            if _key(new) in occupied:
                raise ValueError(f"目录重复，无法安全合并：{new}")
            occupied.add(_key(new))
            counts[field] += 1
            if not dry_run:
                if table == "roots":
                    db.execute("UPDATE roots SET pathKey=?,path=? WHERE path=?", (_key(new), new, old))
                else:
                    db.execute("UPDATE excluded_folders SET prefix=?,stop=?,path=? WHERE path=?",
                               (*_folder_bounds(new), new, old))
    for pid, raw in list(db.execute("SELECT id,rules FROM lists WHERE rules IS NOT NULL")):
        rules = json.loads(raw)
        old = rules.get("folder")
        new = mapping.replace(old)
        if new != old:
            counts["playlists"] += 1
            rules["folder"] = new
            if not dry_run:
                db.execute("UPDATE lists SET rules=? WHERE id=?", (json.dumps(rules, ensure_ascii=False), pid))


def _settings(files, mapping):
    state = _session(files.home)
    notes, previous = state.get("notes", {}), {}
    for key, note in notes.items():
        if not isinstance(note, dict) or not note.get("file"):
            continue
        old = note["file"]
        new = mapping.replace(old, file=True)
        if new != old:
            previous[key] = old
            note["file"] = new
    if previous:
        files.counts["lyrics"] = len(previous)
        files.settings[files.home / "session.json"] = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    preference = files.home / "online-folder.txt"
    if preference.is_file():
        old = preference.read_text(encoding="utf-8").strip()
        new = mapping.replace(old)
        if old != new:
            files.settings[preference] = new
            files.counts["downloadFolder"] = 1
    return notes, previous


def _tracks(db, mapping, files, dry_run):
    notes, previous = _settings(files, mapping)
    lyrics = _Lyrics(files)
    wave = files.home / "wave"
    occupied = {r[0] for r in db.execute("SELECT pathKey FROM tracks")}
    changes = []
    for track in db.execute("SELECT id,path,title,artist,album,size,duration FROM tracks"):
        if type(track["id"]) is not int or track["id"] <= 0:
            raise ValueError("备份含有无效曲目编号。")
        key = str(track["id"])
        old = track["path"]
        new = mapping.replace(old, file=True)
        if old != new:
            new_key = _key(new)
            if new_key in occupied:
                raise ValueError(f"目标曲目路径重复，无法安全合并：{new}")
            occupied.add(new_key)
            target = Path(new)
            try:
                size = target.stat().st_size
            except FileNotFoundError:
                size = None
                files.counts["missing"] += 1
            if size is not None and (size != track["size"] or not target.is_file()):
                raise ValueError(f"目标有同名但不同的文件，请确认目录：{new}")
            changes.append((new, new_key, str(target.parent), int(size is None), track["id"]))
            if wave.is_dir():
                before, after = (blake2s(os.fsencode(_key(p)), digest_size=16).hexdigest() for p in (old, new))
                for suffix in (".wfp", ".rms.wfp"):
                    files.carry(wave / (before + suffix), wave / (after + suffix))
        elif key not in previous:
            continue
        note = notes.get(key, {})
        override = note.get("file")
        lyrics.migrate(dict(track), new, previous.get(key, override), override, note.get("offset"))
    files.counts["tracks"] = len(changes)
    if dry_run:
        return
    db.executemany("UPDATE tracks SET path=?,pathKey=?,folder=?,missing=? WHERE id=?", changes)
    if changes or files.counts["excluded"]:
        db.execute("DELETE FROM excluded_tracks")
        db.execute("""INSERT OR IGNORE INTO excluded_tracks
                      SELECT t.id FROM excluded_folders f CROSS JOIN tracks t
                      WHERE t.pathKey>=f.prefix AND t.pathKey<f.stop""")


def relocate(home, mappings, *, dry_run=False) -> dict:
    """Apply {old: new} or [{old, new}, ...] to a closed profile or temporary copy.

    Call after restoring the audio and sidecars so content-derived keys can be
    checked. Missing tracks retain their IDs and can be rediscovered by rescan.
    """
    mapping = _Mappings(mappings)
    counts = dict(tracks=0, roots=0, excluded=0, playlists=0, lyrics=0, timings=0,
                  readings=0, caches=0, missing=0, downloadFolder=0)
    if not mapping.pairs:
        return counts
    files = _Files(Path(home), counts)
    with closing(_open(files.home, dry_run)) as db:
        db.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        _directory_changes(db, mapping, counts, dry_run)
        _tracks(db, mapping, files, dry_run)
        if not dry_run:
            files.commit(db)
    return counts
