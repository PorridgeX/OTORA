"""Stage profile changes, then switch them before the next library open."""

from hashlib import sha256
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from contextlib import closing
from zipfile import ZipFile

from . import profile_archive as archive
from .profile_archive import PARTS, SESSION, read_object, write_object
from .relocate import get_roots, refresh_missing, relocate

_CONTROL = "restore-state"
_DATABASE = ("library.sqlite3", "library.sqlite3-wal", "library.sqlite3-shm", "library.sqlite3-journal")
_KNOWN = {part for parts in PARTS.values() for part in parts} | set(_DATABASE) | {"session.json"} | archive.MODEL_DIRS


def _root(home):
    folder = home / _CONTROL
    if folder.resolve() != home.resolve() / _CONTROL:
        raise ValueError("恢复目录无效")
    return folder


def _targets(groups, move=False, models=()):
    targets = set()
    for group in groups:
        if group == "models":
            if not models or set(models) - archive.MODEL_DIRS:
                raise ValueError("待恢复的模型目录无效。")
            targets.update(models)
        else:
            targets.update(PARTS[group])
    if "library" in groups:
        targets.update(_DATABASE)
    if set(SESSION).intersection(groups):
        targets.add("session.json")
    if move:
        targets.update(("online-folder.txt", "wave", *("cache/" + name for name in archive.TIMING)))
    return sorted(targets)


def _publish(folder, name, value):
    temp = folder / (name + ".tmp")
    write_object(temp, value)
    os.replace(temp, folder / name)


def _rename(path, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    path.replace(dest)


def _undo(home, pending, journal):
    # Safe to repeat after a power loss midway through undoing a rename.
    for name, had_old, has_new in reversed(journal["moves"]):
        if name not in _KNOWN:
            raise ValueError("无效的恢复记录")
        original = pending / "original" / name
        incoming = pending / "data" / name
        current = home / name
        if has_new and not incoming.exists() and current.exists():
            _rename(current, incoming)
        if had_old and original.exists():
            _rename(original, current)
    (pending / "journal.json").unlink()
    retired = pending.parent / "retired"
    if retired.exists() and not (pending.parent / "previous").exists():
        retired.rename(pending.parent / "previous")


def _merge_session(home, staged, groups):
    current = archive._session(home)
    incoming = archive._session(staged)
    if "library" in groups:
        for key in archive.QUEUE_KEYS:
            current.pop(key, None)
            if key in incoming:
                current[key] = incoming[key]
    if "settings" in groups:
        current["settings"] = incoming.get("settings", {})
    _publish(staged, "session.json", current)


def _reconnect_queue(data):
    """Keep occurrence order when the music drive arrives after the profile.

    Player normally drops missing tracks on startup. Only reassemble the queue
    when the user has kept that exact filtered sequence, including duplicates.
    """
    missing = refresh_missing(data)
    session = archive._session(data)
    waiting = data / archive.WAITING
    keys = set(archive.QUEUE_KEYS) - {"notes"}
    current = session.get("queue", [])
    if waiting.is_file():
        saved = read_object(waiting)
        full, visible = saved.get("queue"), saved.get("visible")
        if not isinstance(full, list) or not isinstance(visible, list):
            raise ValueError("待重新关联的队列格式无效。")
        if current == visible:
            # Preserve a newer playhead, mapping the filtered index back to
            # the original occurrence. Keep the old position on an empty drive.
            index = session.get("index")
            if type(index) is int and 0 <= index < len(visible):
                available = set(visible)
                slots = [i for i, song in enumerate(full) if song in available]
                if [full[i] for i in slots] != visible:
                    raise ValueError("待重新关联的队列次序无效。")
                saved.update(index=slots[index], position=session.get("position", 0))
            for key in keys:
                session.pop(key, None)
                if key in saved:
                    session[key] = saved[key]
            current = full
            _publish(data, "session.json", session)
    if missing and current:
        with closing(sqlite3.connect(data / "library.sqlite3")) as db:
            absent = {r[0] for r in db.execute("SELECT id FROM tracks WHERE missing=1")}
        visible = [song for song in current if song not in absent]
        if visible != current:
            saved = {key: session[key] for key in keys if key in session}
            _publish(data, archive.WAITING, dict(saved, visible=visible))
            return missing
    waiting.unlink(missing_ok=True)
    return missing


def apply_pending(home):
    """No open database, controller or playback worker may exist during this step."""
    root = _root(home)
    pending = root / "pending"
    if not pending.is_dir():
        return False
    journal = pending / "journal.json"
    if journal.exists():
        _undo(home, pending, read_object(journal))
    plan = read_object(pending / "plan.json")
    groups = archive.selection(plan["groups"])
    targets = _targets(groups, plan.get("move"), plan.get("models"))
    data = pending / "data"
    if plan.get("mappings"):
        # A standalone move must include edits and play counts made between
        # clicking Confirm and closing the app, even when that takes hours.
        if data.exists():
            if data.resolve() != root.resolve() / "pending" / "data":
                raise ValueError("迁移目录无效。")
            shutil.rmtree(data)
        data.mkdir()
        _copy_existing(home, data)
        relocate(data, plan["mappings"])
    if "library" in groups:
        archive.verify_db(data / "library.sqlite3")
        if not plan.get("rollback"):
            _reconnect_queue(data)
    if "session.json" in targets:
        _merge_session(home, data, groups)
    moves = []
    for name in targets:
        current = home / name
        incoming = data / name
        if current.parent.resolve() != home.resolve() / Path(name).parent:
            raise ValueError("数据目录存在外部链接")
        if current.exists() or incoming.exists():
            moves.append((name, current.exists(), incoming.exists()))
    previous = root / "previous"
    retired = root / "retired"
    if retired.exists():
        shutil.rmtree(retired)
    _publish(pending, "journal.json", {"moves": moves})
    try:
        for name, had_old, has_new in moves:
            if had_old:
                _rename(home / name, pending / "original" / name)
            if has_new:
                _rename(data / name, home / name)
        if previous.exists():
            previous.rename(retired)
        pending.rename(previous)
    except Exception:
        _undo(home, pending, read_object(journal))
        raise
    if retired.exists():
        shutil.rmtree(retired, ignore_errors=True)
    (root / "error.json").unlink(missing_ok=True)
    return True


def on_startup(home):
    try:
        changed = apply_pending(home)
    except Exception:
        logging.exception("Applying pending profile changes")
        root = _root(home)
        if (root / "pending" / "journal.json").exists():
            raise  # Never open a partially switched database.
        _publish(root, "error.json", {"message": "上次恢复未完成，仍在使用原数据。请检查磁盘空间和文件占用，或撤销后重试。"})
        return
    if not changed and (home / archive.WAITING).is_file():
        # A removable disk can return with its original drive letter, without
        # needing a new mapping. Normal profiles do not pay for a rescan.
        try:
            _reconnect_queue(home)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            logging.exception("Could not recheck the restored playback queue")


def state(home):
    root = _root(home)
    result = dict(pending=(root / "pending").is_dir(), rollback=(root / "previous").is_dir())
    if (root / "error.json").exists():
        result["notice"] = read_object(root / "error.json").get("message")
    return result


def cancel(home):
    root = _root(home)
    pending = root / "pending"
    if (pending / "journal.json").exists():
        raise ValueError("恢复正在进行，请先重新启动播放器。")
    if pending.is_dir():
        if pending.resolve() != root.resolve() / "pending" or not (pending / "plan.json").is_file():
            raise ValueError("无法确认待处理的目录，未删除文件。")
        shutil.rmtree(pending)
    (root / "error.json").unlink(missing_ok=True)
    return True


def _mappings(rows, roots, allowed):
    if not isinstance(rows, list):
        raise ValueError("请选择对应的文件夹")
    result = {}
    for item in rows:
        if not isinstance(item, dict) or item.get("from") not in roots or item["from"] in result:
            raise ValueError("旧目录重复或不属于当前曲库")
        folder = archive.local_path(item.get("to", ""))
        if folder not in allowed or not folder.is_dir():
            raise ValueError("请重新选择目标目录")
        if Path(item["from"]) != folder:
            result[item["from"]] = str(folder)
    return result


def _save_pending(root, stage, groups, *, move=False, mappings=None, models=None, rollback=False):
    write_object(stage / "plan.json", dict(groups=groups, move=move, mappings=mappings, models=models,
                                           rollback=rollback))
    stage.rename(root / "pending")


def _copy_existing(home, data):
    for name, path in archive.files(home, ["library", "cache", "settings"]):
        if name not in ("library.sqlite3", archive.WAITING, "online-folder.txt") and name.split("/")[0] not in (
                "cache", "wave", "lyric-timing", "lyric-readings", "online-lyrics"):
            continue
        target = data / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == "library.sqlite3":
            archive.snapshot(path, target)
        else:
            shutil.copy2(path, target)
    write_object(data / "session.json", archive._session(home))


def _revert(root, data):
    previous = root / "previous"
    plan = read_object(previous / "plan.json")
    for name in _targets(plan["groups"], plan["move"], plan.get("models")):
        src = previous / "original" / name
        if not src.exists():
            continue
        dest = data / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        if src.is_dir():
            shutil.copytree(src, dest)
        else:
            shutil.copy2(src, dest)
    return plan


def stage(home, request, source, allowed, progress):
    if request.get("confirmed") is not True:
        raise ValueError("请确认将要替换的数据。")
    root = _root(home)
    root.mkdir(exist_ok=True)
    if (root / "pending").exists():
        raise ValueError("已有待生效的操作，请先重启或撤销。")
    progress("正在准备恢复", 0)
    job = Path(tempfile.mkdtemp(prefix="stage-", dir=root))
    data = job / "data"
    data.mkdir()
    music = None
    count = missing = 0
    action = request["action"]
    move = action == "relocate"
    mappings = models = None
    try:
        if action == "rollback":
            plan = _revert(root, data)
            groups, move = plan["groups"], plan["move"]
            models = plan.get("models")
        elif action in ("relocate", "restore"):
            if move:
                groups = ["library"]
                _copy_existing(home, data)
                roots = get_roots(data)
                count = len(archive._songs(data))
            else:
                if not source:
                    raise ValueError("请先选择备份")
                path, signature = source
                with ZipFile(path) as z:
                    meta = archive.inspect(z)
                    if sha256(z.read("otora.json")).digest() != signature:
                        raise ValueError("文件已变更，请重新选择备份。")
                    roots = meta["roots"]
                    groups = archive.selection(request.get("groups"), meta["groups"])
                    if "music" in groups:
                        folder = archive.local_path(request.get("destination", ""))
                        if folder not in allowed or folder.resolve().is_relative_to(home.resolve()):
                            raise ValueError("请选择个人数据目录之外的音乐文件夹")
                        music = Path(tempfile.mkdtemp(prefix="OTORA 音乐-", dir=folder))
                    archive.extract(z, meta, groups, data, music, progress)
                    if "models" in groups:
                        models = sorted(name for name in archive.MODEL_DIRS if (data / name).is_dir())
                    if "library" in groups:
                        count = meta["count"]
                        if get_roots(data) != roots:
                            raise ValueError("备份中的目录与曲库不一致。")
                    if "settings" in groups:
                        session = archive._session(data)
                        session["settings"] = read_object(data / SESSION["settings"])
                        write_object(data / "session.json", session)
            if "library" in groups:
                progress("正在核对目录与歌词关联", .99)
                if music:
                    mapping = {old: str(music / str(i)) for i, old in enumerate(roots)}
                    for dest in mapping.values():
                        Path(dest).mkdir(exist_ok=True)
                else:
                    mapping = _mappings(request.get("mappings", []), roots, allowed)
                if move and not mapping:
                    raise ValueError("请至少选择一个不同的新目录。")
                relocate(data, mapping)
                missing = _reconnect_queue(data)
                if action == "relocate":
                    mappings = mapping
                elif any(str(root_path).startswith("\\\\") for root_path in get_roots(data)):
                    raise ValueError("请先为网络共享目录选择对应的本地文件夹。")
            if "settings" in groups and (data / "online-folder.txt").is_file():
                directory = (data / "online-folder.txt").read_text(encoding="utf-8").strip()
                if directory:
                    archive.local_path(directory)
        else:
            raise ValueError("不支持的迁移操作")
        _save_pending(root, job, groups, move=move, mappings=mappings, models=models, rollback=action == "rollback")
    except Exception:
        if music:
            shutil.rmtree(music, ignore_errors=True)
        raise
    finally:
        if job.exists():
            shutil.rmtree(job, ignore_errors=True)
    return dict(path=str(music or ""), count=count, missing=missing, restart=True)
