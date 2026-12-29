"""Disposable, numeric-only final lyric timings, separate from manual edits and CTC traces."""

import json
import math
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

# Bump when changing phrase or word estimation. A new release algorithm can
# reuse the expensive model onsets without reusing an old final overlay.
VERSION = 4
_MAX_FILE = 512 * 1024
_BUCKET_BYTES = 4 * 1024 * 1024
_BUCKET_FILES = 256


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _valid_warning(value, count):
    if value is None:
        return True
    if not isinstance(value, dict) or value.keys() != {"checked", "suspect"}:
        return False
    checked, suspect = value["checked"], value["suspect"]
    # No usable line alignment at all is distinct from a few suspect cues.
    return (type(checked) is int and type(suspect) is int
            and (checked == suspect == 0 or 0 < suspect <= checked <= min(count, 2000)))


def read_timings(folder, key, doc, duration, *, lines_only=False):
    """Rebuild the overlay from the current source, without a decoder or a tokenizer."""
    path = folder / key[0] / f"{key}.json"
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_FILE + 1)
        if len(raw) > _MAX_FILE:
            return None
        version, identity, starts, offset, suspect, repaired, warning, rows = json.loads(raw)
        lines = doc["lines"]
        # A row count in place of word timings means phrase analysis only.
        # Empty arrays instead mean a completed word pass found no anchors.
        line_only = type(rows) is int and rows == len(lines)
        if (version != VERSION or identity != key or type(suspect) is not bool or type(repaired) is not bool
                or not _valid_warning(warning, len(lines))
                or not _number(offset) or not (line_only or isinstance(rows, list) and len(rows) == len(lines))):
            return None
        result = {"offset": offset, "suspect": suspect}
        if warning is not None:
            result["timingWarning"] = warning
        if repaired:
            if not doc["synced"] or doc.get("timedLocally") or any(row.get("words") for row in lines):
                return None
            result["repaired"] = True
        if doc["synced"] and not repaired:
            if starts is not None:
                return None
            limits = [(row["start"], row["end"]) for row in lines]
        else:
            if not isinstance(starts, list) or len(starts) != len(lines) or not all(map(_number, starts)):
                return None
            limits = list(zip(starts, starts[1:] + [duration]))
            if starts[0] < 0 or any(left >= right for left, right in limits):
                return None
            result["starts"] = starts
        if line_only or lines_only:
            return dict(result, lineCount=len(lines))
        words = []
        for row, times, (left, right) in zip(lines, rows, limits):
            if not isinstance(times, list) or len(times) > 64:
                return None
            text = row["text"]
            items = []
            pos = 0
            for length, start, end in times:
                if (type(length) is not int or length < 1 or not _number(start) or not _number(end)
                        or not left <= start < end <= right):
                    return None
                items.append({"text": text[pos:pos + length], "start": start, "end": end})
                pos += length
                left = end
            if times and pos != len(text):
                return None
            native = row.get("words")
            if items and native:
                # A cached note-off may extend a missing release, never alter
                # the supplied onsets, explicit ends or token boundaries.
                if (not row.get("inferredWordEnd") or items[-1]["end"] <= native[-1]["end"]
                        or [*items[:-1], dict(items[-1], end=native[-1]["end"])] != native):
                    return None
            words.append(items)
        return dict(result, words=words)
    except (OSError, ValueError, TypeError, OverflowError, IndexError, RecursionError):
        return None


def _trim(bucket):
    # Scan only a sixteenth of the cache on writes. Across all buckets this
    # caps storage at 64 MiB and 4,096 entries, with no scans on player reads.
    with os.scandir(bucket) as entries:
        sizes = [(entry.stat().st_mtime_ns, entry.name, entry.stat().st_size) for entry in entries
                 if re.fullmatch(r"[0-9a-f]{64}\.json", entry.name) and entry.is_file(follow_symlinks=False)]
    used = 0
    for index, (_, name, size) in enumerate(sorted(sizes, reverse=True)):
        used += size
        if index >= _BUCKET_FILES or used > _BUCKET_BYTES:
            (bucket / name).unlink(missing_ok=True)


def write_timings(folder, key, result) -> bool:
    """Report whether the numeric timings were saved for later reuse."""
    bucket = folder / key[0]
    warning = result.get("timingWarning")
    repaired = result.get("repaired", False)
    count = len(result["words"]) if "words" in result else result.get("lineCount")
    if type(count) is not int or type(repaired) is not bool or not _valid_warning(warning, count):
        return False
    try:
        rows = count
        if "words" in result:
            rows = [[[len(w["text"]), w["start"], w["end"]] for w in words] for words in result["words"]]
        record = (VERSION, key, result.get("starts"), result["offset"], bool(result.get("suspect")),
                  repaired, warning, rows)
        raw = json.dumps(record, separators=(",", ":"), allow_nan=False).encode("ascii")
        if len(raw) > _MAX_FILE:
            return False
        bucket.mkdir(parents=True, exist_ok=True)
        destination = bucket / f"{key}.json"
        path = None
        try:
            with NamedTemporaryFile(dir=bucket, delete=False) as temp:
                path = Path(temp.name)
                temp.write(raw)
            path.replace(destination)
        except OSError:
            if path is not None:
                path.unlink(missing_ok=True)
            return False
        _trim(bucket)
        return destination.is_file()
    except (OSError, ValueError, TypeError):
        return False  # Full, read-only or busy disks must not affect this playback.
