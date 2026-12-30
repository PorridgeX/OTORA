"""Persist user kana separately from disposable, numeric pronunciation choices."""

import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from .japanese_text import _katakana

_KANA = re.compile(r"[ぁ-ゖー]{1,32}")
_KEY = re.compile(r"[0-9a-fA-F]{64}")
_LIMIT = 512
_MAX_BYTES = 512 * 1024
_WRITING = Lock()


def _path(folder, key):
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("歌词版本无效，请重新打开注音调整")
    return folder / f"{key.lower()}.json"


def _span(line, start, end):
    if not (type(line) is int and 0 <= line < 2000 and type(start) is int
            and type(end) is int and 0 <= start < end <= 240):
        raise ValueError("注音位置超出歌词范围")
    return line, start, end


def _load(path, *, manual):
    try:
        with path.open("rb") as file:
            data = file.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            return None
        rows = json.loads(data)
        if not isinstance(rows, list) or (manual and len(rows) > 2000):
            return None
        result = {}
        for line, start, end, value in rows:
            span = _span(line, start, end)
            if manual:
                if not isinstance(value, str) or not _KANA.fullmatch(value):
                    return None
            elif type(value) is not int or not 1 <= value <= 8:
                return None
            result[span] = value
        return result
    except (FileNotFoundError, ValueError, TypeError, RecursionError):
        return None


def _group(rows, *, manual):
    result = {}
    for (line, start, end), value in rows.items():
        if manual:
            kana = _katakana(value)
            value = (kana, kana)
        result.setdefault(line, {})[start, end] = value
    return result


def _write(path, rows):
    data = json.dumps([[*span, value] for span, value in rows.items()],
                      ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > _MAX_BYTES:
        raise ValueError("注音数据过大")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class ReadingStore:
    def __init__(self, home, *, cache=None):
        self.folder = Path(home) / "lyric-readings"
        self.cache = (cache or Path(home) / "cache") / "japanese-readings"

    def manual(self, key):
        try:
            rows = _load(_path(self.folder, key), manual=True)
            return _group(rows or {}, manual=True)
        except (OSError, ValueError):
            return {}

    def save_manual(self, key, edits, readings):
        """Validate the full batch against current source-line ruby spans before writing."""
        path = _path(self.folder, key)
        if not isinstance(edits, list) or len(edits) > 2000 or not isinstance(readings, list):
            raise ValueError("每首歌最多可调整 2000 处注音")
        changes = {}
        for edit in edits:
            if not isinstance(edit, dict) or not {"line", "start", "end", "text"} <= edit.keys():
                raise ValueError("注音修改格式无效")
            line, start, end = _span(edit.get("line"), edit.get("start"), edit.get("end"))
            row = readings[line] if line < len(readings) else None
            ruby = row.get("ruby") if isinstance(row, dict) else None
            if not isinstance(ruby, list) or not any(
                    isinstance(item, dict) and (item.get("start"), item.get("end")) == (start, end)
                    for item in ruby):
                raise ValueError("注音位置已变化，请重新打开注音调整")
            text = edit.get("text")
            if not isinstance(text, str) or (text and not _KANA.fullmatch(text)):
                raise ValueError("请填写不超过 32 个平假名或长音符，留空可还原")
            changes[line, start, end] = text

        if not changes:
            return self.manual(key)

        with _WRITING:
            rows = _load(path, manual=True) or {}
            for span, value in changes.items():
                if value:
                    rows[span] = value
                else:
                    rows.pop(span, None)
            if len(rows) > 2000:
                raise ValueError("每首歌最多可调整 2000 处注音")
            if rows:
                _write(path, rows)
            else:
                path.unlink(missing_ok=True)
        return _group(rows, manual=True)

    def auto(self, key):
        try:
            rows = _load(_path(self.cache, key), manual=False)
            return None if rows is None else _group(rows, manual=False)
        except (OSError, ValueError):
            return None

    def save_auto(self, key, guesses):
        """A valid empty array means the dictionary already had the preferred readings."""
        try:
            path = _path(self.cache, key)
            rows = {}
            for line, choices in guesses.items():
                for (start, end), choice in choices.items():
                    if type(choice) is not int or not 0 <= choice <= 8:
                        return
                    if choice:
                        rows[_span(line, start, end)] = choice
            with _WRITING:
                _write(path, rows)
                others = [p for p in self.cache.glob("*.json") if p != path and _KEY.fullmatch(p.stem)]
                if len(others) >= _LIMIT:
                    others.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
                    for old in others[_LIMIT - 1:]:
                        old.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError, AttributeError):
            pass  # An unwritable cache must not interrupt playback.
