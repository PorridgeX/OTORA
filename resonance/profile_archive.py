"""Portable OTORA data archives. Only explicitly known profile files travel."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import sqlite3
import stat
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from . import __version__, development_timing_cache
from .library import EXTENSIONS, _BACKING, _SCHEMA, _album_art
from .lyrics import _EXTS, _siblings
from .playback_session import DEFAULTS

TIMING = ("lyric-timing", "mandarin-timing", "japanese-timing", "english-timing", "japanese-readings")
WAITING = "waiting-queue.json"
PARTS = {
    "library": ("library.sqlite3", WAITING, "lyric-readings", "lyric-timing", "online-lyrics"),
    "settings": ("mini.json", "online-folder.txt"),
    "translations": ("cache/lyric-translation",),
    "cache": ("covers", "artist-portraits", "wave", *("cache/" + key for key in TIMING)),
    "models": ("models",),
    "music": (),
}
SESSION = {"library": "listening.json", "settings": "preferences.json"}
QUEUE_KEYS = ("queue", "index", "position", "naturalOrder", "base", "interlude", "artistRuns",
              "albumRuns", "notes", "awaitingFirstImport")
_IMAGES = (".jpg", ".jpeg", ".png", ".webp")
_MANIFEST = "otora.json"
_FORMAT = "otora-local-1"
_BLOCK = 1024 * 1024
_LIMITS = {"preferences.json": 8 * _BLOCK, "listening.json": 64 * _BLOCK, WAITING: 64 * _BLOCK,
           "mini.json": _BLOCK, "online-folder.txt": 128 * 1024}


def _model_packs(base):
    from .english_pack import EnglishPack, VocalPack
    from .gpu_pack import DirectMLPack, GpuPack
    from .japanese_pack import JapanesePack
    from .mandarin_pack import MandarinPack
    from .translation_pack import TranslationPack
    runtime = DirectMLPack(base)
    return [MandarinPack(base), EnglishPack(base), VocalPack(base), JapanesePack(base), runtime,
            *(TranslationPack(base, lang) for lang in ("ja", "en")),
            *(GpuPack(base, lang, runtime) for lang in ("ja", "en"))]


_MODELS = {f"models/{pack._folder.name}/{name}": (size, digest)
           for pack in _model_packs(Path(".")) for name, size, digest in pack._files}
MODEL_DIRS = {key.rsplit("/", 1)[0] for key in _MODELS}


def _installed_models(home):
    # Development builds can use the same packs from build/gpu-dev.
    for pack in _model_packs(home):
        for src in pack._sources:
            if not all(_plain(src / name) for name, _, _ in pack._files):
                continue
            for path in src.iterdir():
                rel = f"models/{pack._folder.name}/{path.name}"
                if component(rel) == "models" and _plain(path):
                    yield rel, path
            break


def selection(groups, available=PARTS):
    if (not isinstance(groups, list) or not groups or any(not isinstance(k, str) or k not in available for k in groups)
            or len(set(groups)) != len(groups) or ("music" in groups and "library" not in groups)):
        raise ValueError("请选择备份内容。音乐文件需要和曲库一同迁移。")
    return groups


def local_path(value):
    if not isinstance(value, (str, Path)):
        raise ValueError("不是有效的本地路径。")
    path = Path(value)
    if (not path.is_absolute() or str(path).startswith(("\\\\", "//")) or ".." in path.parts
            or any(":" in part or "\0" in part for part in path.parts[1:])):
        raise ValueError("请选择本机目录或可移动硬盘。")
    return path


def _safe_name(name):
    if not isinstance(name, str) or not name or len(name) > 4096:
        return False
    for part in name.split("/"):
        if (not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                or any(c in '<>:"\\|?*' or ord(c) < 32 for c in part)):
            return False
    return True


def component(name):
    if not _safe_name(name):
        return None
    suffix = Path(name).suffix.lower()
    if name in SESSION.values():
        return next(k for k, v in SESSION.items() if v == name)
    if name in ("mini.json", "online-folder.txt"):
        return "settings"
    if name in ("library.sqlite3", WAITING):
        return "library"
    if name in _MODELS or name in ("models/directml-v1.24.4/LICENSE", "models/directml-v1.24.4/ThirdPartyNotices.txt"):
        return "models"
    parts = name.split("/")
    if parts[0] == "music" and len(parts) >= 3 and suffix in (*EXTENSIONS, *_EXTS, *_IMAGES):
        return "music"
    if len(parts) == 2:
        if parts[0] == "online-lyrics" and suffix == ".txt":
            return "library"
        if parts[0] in PARTS["library"][2:] and suffix == ".json":
            return "library"
        if ((parts[0] == "covers" and suffix in (".jpg", ".none"))
                or (parts[0] == "artist-portraits" and suffix in (".jpg", ".json"))
                or (parts[0] == "wave" and suffix == ".wfp")):
            return "cache"
    if parts[:2] == ["cache", "lyric-translation"]:
        if ((len(parts) == 3 and parts[2] in ("lines.sqlite3", "deepseek.sqlite3", "credits.sqlite3"))
                or (len(parts) == 4 and parts[2] in ("deepseek.pending", "credits.pending") and suffix == ".json")):
            return "translations"
    if len(parts) in (3, 4) and parts[0] == "cache" and parts[1] in TIMING and suffix == ".json":
        return "cache"
    return None


def read_object(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("个人数据格式无效")
    return value


def write_object(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def snapshot(db_path, target):
    # Include committed WAL pages, never copy a live DB or its locks as ordinary files.
    target.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(db_path.absolute().as_uri()+"?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(target)) as db:
        source.backup(db, pages=256)
        db.execute("PRAGMA journal_mode=DELETE")


def verify_db(path):
    if not path.is_file():
        raise ValueError("缺少数据库文件。")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("数据库完整性检查失败")
        if path.name == "library.sqlite3":
            # quick_check alone accepts a valid SQLite file with the wrong schema.
            with closing(sqlite3.connect(":memory:")) as reference:
                reference.executescript(_SCHEMA)
                for table, kind in reference.execute("SELECT name,type FROM sqlite_master WHERE type IN ('table','view')"):
                    columns = {r[1] for r in reference.execute(f"PRAGMA table_info({table})")}
                    actual = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                    if not columns <= actual or not db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type=? AND name=?", (kind, table)).fetchone():
                        raise ValueError("曲库数据结构不完整或版本不兼容。")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("曲库记录之间的关联不完整。")
        else:
            db.execute("SELECT key, value FROM translations LIMIT 0")
        db.execute("PRAGMA journal_mode=DELETE")


def _plain(path):
    return path.is_file() and not path.is_symlink() and not (
        getattr(path.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def files(home, groups):
    for group in groups:
        if group == "models":
            yield from _installed_models(home)
            continue
        for name in PARTS[group]:
            src = home / name
            if not src.exists() or src.is_symlink():
                continue
            paths = [src] if src.is_file() else src.rglob("*")
            for path in paths:
                rel = path.relative_to(home).as_posix()
                if component(rel) == group and _plain(path) and path.resolve().is_relative_to(home.resolve()):
                    yield rel, path
    if "cache" in groups and (cache := development_timing_cache(home)):
        for folder in TIMING:
            for path in (cache / folder).rglob("*.json"):
                rel = "cache/" + path.relative_to(cache).as_posix()
                if component(rel) == "cache" and _plain(path) and path.resolve().is_relative_to(cache.resolve()):
                    yield rel, path


def _songs(home):
    with closing(sqlite3.connect((home / "library.sqlite3").absolute().as_uri() + "?mode=ro", uri=True)) as db:
        return [Path(row[0]) for row in db.execute("SELECT path FROM tracks ORDER BY id")]


def _media(home, roots, session):
    # Never zip a music directory wholesale. Include matching covers and lyric variants only.
    folders = [Path(root) for root in roots]
    result = {}
    missing = 0
    songs = _songs(home)
    linked = [Path(n["file"]) for n in session.get("notes", {}).values()
              if isinstance(n, dict) and n.get("file")]
    for index, anchor in enumerate([*songs, *linked]):
        song = index < len(songs)
        if not anchor.is_absolute() or str(anchor).startswith(("\\\\", "//")):
            missing += int(song)
            continue
        i = next((i for i, root in enumerate(folders) if anchor.is_relative_to(root)), None)
        if i is None:
            raise ValueError("无法确定所属音乐目录，请刷新曲库重试。")
        if song and not _plain(anchor):
            missing += 1
        if not song and anchor.suffix.lower() not in _EXTS:
            continue
        paths = [anchor, *(anchor.with_suffix(ext) for ext in _EXTS)]
        if anchor.parent.is_dir():
            paths.extend(_siblings(anchor.parent, anchor.parent.stat().st_mtime_ns).get(anchor.stem.casefold(), ()))
        if anchor.suffix.lower() in EXTENSIONS:
            covers = [anchor.with_name(stem + ext) for ext in _IMAGES
                      for stem in (anchor.stem, "cover", "folder", "front", "album")]
            covers = [p for p in covers if _plain(p)]
            if not covers:
                folder = anchor.parent
                if folder.name.casefold() in _BACKING:
                    folder = folder.parent
                if folder.is_relative_to(folders[i]) and folder.is_dir():
                    fallback = _album_art(folder, folder.stat().st_mtime_ns)
                    if fallback:
                        covers.append(fallback)
            paths.extend(covers)
        for path in paths:
            name = f"music/{i}/" + path.relative_to(folders[i]).as_posix()
            if component(name) == "music" and _plain(path):
                result[path] = name
    return {v: k for k, v in result.items()}, len(songs), missing


def _session(home):
    path = home / "session.json"
    return read_object(path) if path.exists() else {}


def inventory(home):
    from .relocate import get_roots
    roots = get_roots(home)
    sizes = dict.fromkeys(PARTS, 0)
    for name, path in dict(files(home, PARTS)).items():
        sizes[component(name)] += path.stat().st_size
    state = _session(home)
    sizes["settings"] += len(json.dumps(state.get("settings", {})).encode("utf-8"))
    sizes["library"] += len(json.dumps({k: state[k] for k in QUEUE_KEYS if k in state}).encode("utf-8"))
    songs = _songs(home)
    missing = 0
    for audio in songs:
        try:
            sizes["music"] += local_path(audio).stat().st_size
        except (ValueError, OSError):
            missing += 1
    return dict(roots=roots, sizes=sizes, count=len(songs), missing=missing, groups=list(PARTS))


def _copy(source, dest, tick):
    h = sha256()
    while chunk := source.read(_BLOCK):
        dest.write(chunk)
        h.update(chunk)
        tick(len(chunk))
    return h.hexdigest()


def _ticker(size, progress, label):
    done = 0

    def tick(n):
        nonlocal done
        done += n
        progress(label, min(.99, done / max(1, size)))
    return tick


def export(home, target, groups, progress):
    from .relocate import get_roots
    selection(groups)
    target = local_path(target)
    if target.resolve().is_relative_to(home.resolve()) or target.suffix.lower() != ".otora":
        raise ValueError("请将 .otora 备份保存到用户数据目录之外。")
    progress("正在创建数据快照", 0)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".otora-") as temp:
        work = Path(temp)
        session = _session(home)
        paths = {}
        for name, path in files(home, groups):
            if name.endswith(".sqlite3"):
                snapshot(path, work / name)
                path = work / name
            paths[name] = path
        for group, name in SESSION.items():
            if group in groups:
                keys = QUEUE_KEYS if group == "library" else DEFAULTS
                data = session if group == "library" else session.get("settings", {})
                paths[name] = work / name
                write_object(paths[name], {k: data[k] for k in keys if k in data})
        roots, count, missing = [], 0, 0
        if "library" in groups:
            if "library.sqlite3" not in paths:
                raise ValueError("曲库不存在")
            write_object(work / "session.json", read_object(work / SESSION["library"]))
            roots = get_roots(work)
            if "music" in groups:
                media, count, missing = _media(work, roots, session)
                paths.update(media)
            else:
                songs = _songs(work)
                count = len(songs)
                missing = sum(str(p).startswith("\\\\") or not p.is_file() for p in songs)
        present = {component(name) for name in paths}
        groups = [group for group in groups if group in present]
        sizes = dict.fromkeys(groups, 0)
        manifest = dict(format=_FORMAT, version=__version__, date=datetime.now().astimezone().isoformat(timespec="seconds"),
                        count=count, missing=missing, roots=roots, groups=groups, files={}, sizes=sizes)
        if not paths:
            raise ValueError("所选项目暂无可备份的数据。")
        tick = _ticker(sum(p.stat().st_size for p in paths.values()), progress, "正在写入备份")
        archive = work / "snapshot.zip"
        with ZipFile(archive, "x", allowZip64=True) as z:
            for name, path in paths.items():
                before = path.stat()
                group = component(name)
                z.compression = ZIP_STORED if group in ("music", "models", "cache") else ZIP_DEFLATED
                with path.open("rb") as f, z.open(name, "w", force_zip64=True) as out:
                    digest = _copy(f, out, tick)
                if name in _MODELS and (before.st_size, digest) != _MODELS[name]:
                    raise ValueError("模型校验失败，请修复模型后重试或取消勾选模型。")
                if before.st_mtime_ns != path.stat().st_mtime_ns or z.getinfo(name).file_size != before.st_size:
                    raise ValueError("备份期间文件发生变化，请重试")
                sizes[group] += before.st_size
                manifest["files"][name] = [digest, before.st_mtime_ns]
            z.writestr(_MANIFEST, json.dumps(manifest, ensure_ascii=False).encode("utf8"), ZIP_DEFLATED)
        with ZipFile(archive) as z:
            inspect(z)
        os.replace(archive, target)
    return dict(path=str(target), count=count, missing=missing, restart=False)


def inspect(z):
    invalid = ValueError("备份格式不支持、文件损坏或目录不安全。")
    if _MANIFEST not in z.namelist() or z.getinfo(_MANIFEST).file_size > 64 * 1024**2:
        raise invalid
    meta = json.loads(z.read(_MANIFEST))
    if not isinstance(meta, dict) or meta.get("format") != _FORMAT:
        raise invalid
    groups = selection(meta.get("groups"))
    if (not isinstance(meta.get("files"), dict) or not isinstance(meta.get("roots"), list)
            or not all(isinstance(k, str) and k and len(k) < 32768 for k in meta["roots"])
            or any(type(meta.get(k)) is not int or meta[k] < 0 for k in ("count", "missing"))
            or any(not isinstance(meta.get(k), str) for k in ("date", "version"))):
        raise invalid
    entries = meta["files"]
    if not entries or len(z.infolist()) != len(entries) + 1 or _MANIFEST in entries:
        raise invalid
    sizes = dict.fromkeys(groups, 0)
    seen = set()
    present = set()
    indices = {str(i) for i in range(len(meta["roots"]))}
    for item in z.infolist():
        name = item.filename
        if name.casefold() in seen or item.orig_filename != name:
            raise invalid
        seen.add(name.casefold())
        if name == _MANIFEST:
            continue
        group = component(name)
        if (group not in groups or name not in entries or stat.S_ISLNK(item.external_attr >> 16)
                or item.flag_bits & 1 or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or name in _LIMITS and item.file_size > _LIMITS[name]):
            raise invalid
        if group == "music" and name.split("/")[1] not in indices:
            raise invalid
        present.add(group)
        data = entries[name]
        if (not isinstance(data, list) or len(data) != 2 or type(data[1]) is not int
                or not isinstance(data[0], str) or len(data[0]) != 64):
            raise invalid
        if name in _MODELS and (item.file_size, data[0]) != _MODELS[name]:
            raise invalid
        sizes[group] += item.file_size
    if present != set(groups):
        raise invalid
    for folder in {n.rsplit("/", 1)[0] for n in entries if n.startswith("models/")}:
        if any(n not in entries for n in _MODELS if n.startswith(folder + "/")):
            raise invalid
    for group, name in SESSION.items():
        if group in groups and name not in entries:
            raise invalid
    if "library" in groups and "library.sqlite3" not in entries:
        raise invalid
    meta["sizes"] = sizes
    return meta


def extract(z, meta, groups, work, music, progress):
    selection(groups, meta["groups"])
    total = sum(meta["sizes"][k] for k in groups)
    audio = meta["sizes"].get("music", 0) if music else 0
    if (shutil.disk_usage(work).free < total - audio + (audio if music and work.drive == music.drive else 0)
            or music and shutil.disk_usage(music).free < audio):
        raise ValueError("目标磁盘可用空间不足，未修改原数据。")
    tick = _ticker(total, progress, "正在解压并校验")
    for name, (expected, stamp) in meta["files"].items():
        if component(name) not in groups:
            continue
        path = music / name[6:] if name.startswith("music/") else work / name
        path.parent.mkdir(exist_ok=True, parents=True)
        with z.open(name) as f, path.open("xb") as out:
            if _copy(f, out, tick) != expected:
                raise ValueError("文件校验失败，原数据未修改。")
        os.utime(path, ns=(stamp, stamp))
        if name.endswith(".sqlite3"):
            verify_db(path)
    if "library" in groups:
        state = read_object(work / SESSION["library"])
        if (state.keys() - set(QUEUE_KEYS) or not isinstance(state.get("notes", {}), dict)
                or not isinstance(state.get("queue", []), list)):
            raise ValueError("队列数据格式不正确")
        for note in state.get("notes", {}).values():
            if (not isinstance(note, dict)
                    or note.get("file") and (not isinstance(note["file"], str)
                                             or Path(note["file"]).suffix.lower() not in _EXTS)
                    or type(note.get("offset", 0)) not in (int, float)):
                raise ValueError("歌词关联格式不正确。")
        write_object(work / "session.json", state)
    if "settings" in groups:
        if read_object(work / SESSION["settings"]).keys() - DEFAULTS.keys():
            raise ValueError("设置格式不正确")
        if (work / "mini.json").exists():
            read_object(work / "mini.json")
