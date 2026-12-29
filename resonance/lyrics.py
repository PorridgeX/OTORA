"""Read local lyrics. All public times are absolute seconds in the audio timeline."""

from __future__ import annotations

import codecs
import html
import math
import os
import re
import xml.etree.ElementTree as ET
from bisect import bisect_left
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from statistics import median


_EXTS = (".ttml", ".yrc", ".qrc", ".lrc", ".txt")
_MAX_SIZE = 2 * 1024 * 1024
_MAX_LINES = 10000
_MAX_WORDS = 100000
_LANG = re.compile(r"(?:[a-z]{2,3}(?:[-_][a-z0-9]{2,8}){0,3}|translation|romaji|pinyin)", re.I)
_LEGACY = {
    "zh-hant": "big5",
    "zh-tw": "big5",
    "zh-hk": "big5hkscs",
    "ja": "cp932",
    "ko": "cp949",
    "ru": "cp1251",
    "fr": "cp1252",
    "de": "cp1252",
    "es": "cp1252",
    "pt": "cp1252",
}
_STAMP = r"(?:\d{1,3}:)?\d{1,4}:\d{1,2}(?:[.,:]\d{1,6})?"
_LINE = re.compile(rf"\[({_STAMP})\]")
_WORD = re.compile(rf"<({_STAMP})>|\[({_STAMP})\]")
_OFFSET = re.compile(r"\[offset\s*[:：]\s*([+-]?\d{1,9})\s*\]", re.I)
_HEAD = re.compile(
    r"\[(?:ar|ti|al|by|au|re|ve|length|la|lang|id|tool|kana|offset)\s*[:：][^\]]*(?:\]\s*|$)", re.I
)
_LYRIC_TAG = re.compile(
    r"©lyr|wm/lyrics|歌词|歌詞|(?:(?:un)?(?:sync|synced|synchroni[sz]ed)[\s_-]*)?lyrics?"
)
_MILLI_LINE = re.compile(r"\[(\d{1,10}),(\d{1,10})\]")
_MILLI_WORD = re.compile(r"\((\d{1,10}),(\d{1,10})(?:,(-?\d{1,5}))?\)")
_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")
_HAN = re.compile(r"[\u3400-\u9fff]")
# A single shared kanji (的, 在, 和, ...) is not evidence of a language change.
_MANDARIN = re.compile(
    r"[你她它们們这這吗嗎呢吧啊没还过么麼让说对该见爱听开样时风给从为连门边经将]"
    r"|我們|不是|還是|為了|沒有|我的|忘了"
)


@dataclass(slots=True)
class _Token:
    start: float
    text: str
    end: float | None = None


@dataclass(slots=True)
class _Cue(_Token):
    words: list[_Token] = field(default_factory=list)
    translations: list[str] = field(default_factory=list)


def _empty() -> dict:
    return {"source": "", "synced": False, "lines": []}


def _plain(lines: list[str]) -> dict:
    return {
        "source": "",
        "synced": False,
        "lines": [
            {"start": 0, "end": 0, "text": line.strip(), "words": [], "translations": []}
            for line in lines[:_MAX_LINES]
            if line.strip()
        ],
    }


def _append_unique(target: list[str], text: str, original: str) -> None:
    text = text.strip()
    if text and text != original and len(target) < 12 and text not in target:
        target.append(text)


def _infer_release(words):
    """Estimate only a missing note-off. One timed fragment can be a whole phrase."""
    last = words[-1]
    remaining = last["end"] - last["start"]
    if remaining <= 1.1:
        return False
    from .lyric_words import _tokens

    lengths = [(w["end"] - w["start"]) / max(1, len(_tokens(w["text"]))) for w in words[-6:-1]]
    pace = min(.85, max(.14, median(lengths))) if lengths else .4
    units = max(1, len(_tokens(last["text"])))
    span = (units - 1) * pace
    if remaining <= span + max(1.1, pace * 2.2):
        return False
    last["end"] = round(last["start"] + span + max(.35, pace * 1.35), 6)
    return True


def _finish(cues: list[_Cue], duration: float, offset: float = 0) -> dict:
    """Coalesce simultaneous lines before inferring missing ends from the next cue."""
    if not cues:
        return _empty()
    duration = duration if math.isfinite(duration) and duration > 0 else 0
    ordered: dict[float, _Cue] = {}
    for cue in sorted(cues, key=lambda line: line.start):
        cue.text = cue.text.strip()
        key = round(cue.start, 6)
        existing = ordered.get(key)
        if existing is None or not existing.text:
            ordered[key] = cue
        else:
            _append_unique(existing.translations, cue.text, existing.text)
            for translation in cue.translations:
                _append_unique(existing.translations, translation, existing.text)
            if cue.text == existing.text and not existing.words and cue.words:
                existing.words = cue.words
                existing.end = cue.end

    timeline = list(ordered.values())
    lines = []
    for i, cue in enumerate(timeline):
        # An empty LRC time marker terminates the preceding lyric during a rest.
        if not cue.text:
            continue
        fallback = duration - offset if duration > cue.start + offset else cue.start + 5
        boundary = timeline[i + 1].start if i + 1 < len(timeline) else fallback
        end = cue.end if cue.end is not None and cue.end > cue.start else boundary
        if cue.words and end <= cue.words[-1].start:
            end = cue.words[-1].end or cue.words[-1].start + 0.5
        if end + offset <= 0:
            continue
        start = max(0.0, cue.start + offset)
        end = max(start + 0.001, end + offset)
        words = []
        for j, token in enumerate(cue.words):
            nxt = cue.words[j + 1].start + offset if j + 1 < len(cue.words) else end
            left = max(start, min(token.start + offset, end - 0.001))
            right = token.end + offset if token.end is not None else nxt
            words.append(
                {
                    "start": round(left, 6),
                    "end": round(min(end, max(left + 0.001, right)), 6),
                    "text": token.text,
                }
            )
        lines.append(
            {
                "start": round(start, 6),
                "end": round(end, 6),
                "text": cue.text,
                "words": words,
                "translations": cue.translations,
            }
        )
        # Enhanced LRC and SYLT can give only the last word's start. A
        # following lyric or EOF is a display boundary, not a note-off.
        # Respect explicit ends, including empty markers that close a cue.
        if (words and cue.words[-1].end is None and cue.end is None
                and (i + 1 == len(timeline) or timeline[i + 1].text) and _infer_release(words)):
            lines[-1]["inferredWordEnd"] = True
    return {"source": "", "synced": bool(lines), "lines": lines}


def _clock(raw: str) -> float:
    raw = raw.replace(",", ".")
    parts = raw.split(":")
    if len(parts) == 3 and "." not in parts[2]:
        # Common LRC variant mm:ss:fff, unlike the full clock used by TTML.
        parts = [parts[0], parts[1] + "." + parts[2]]
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


def _lrc_row(row: str) -> list[_Cue]:
    stamps = []
    cursor = 0
    while marker := _LINE.match(row, cursor):
        if len(stamps) >= 256:
            return []
        stamps.append(_clock(marker[1]))
        cursor = marker.end()
        while cursor < len(row) and row[cursor].isspace():
            cursor += 1
    if not stamps:
        return []
    body = row[cursor:].strip()
    # Avoid expanding a malformed line containing thousands of repeated stamps.
    if len(stamps) * len(body) > _MAX_SIZE:
        return []
    markers = list(_WORD.finditer(body))
    if len(stamps) * len(markers) > _MAX_WORDS:
        return []
    if not markers:
        return [_Cue(start, body) for start in stamps]
    words = []
    start = stamps[0]
    cursor = 0
    for marker in markers:
        tick = _clock(marker[1] or marker[2])
        if marker.start() > cursor:
            words.append(_Token(start, body[cursor : marker.start()], tick))
        start, cursor = tick, marker.end()
    if cursor < len(body):
        words.append(_Token(start, body[cursor:]))
    text = "".join(word.text for word in words)
    results = []
    for stamp in stamps:
        delta = stamp - stamps[0]
        tokens = [
            _Token(t.start + delta, t.text, t.end + delta if t.end is not None else None) for t in words
        ]
        results.append(_Cue(stamp, text, start + delta if cursor == len(body) else None, tokens))
    return results


def _milliseconds(row: str, marker: re.Match) -> _Cue:
    start = int(marker[1]) / 1000
    end = start + int(marker[2]) / 1000
    body = row[marker.end() :].strip()
    marks = list(_MILLI_WORD.finditer(body))
    if not marks:
        return _Cue(start, body, end)
    # YRC prefixes text with (time,duration,flag); plaintext QRC suffixes it.
    yrc = marks[0][3] is not None
    words = []
    for i, mark in enumerate(marks):
        if yrc:
            right = marks[i + 1].start() if i + 1 < len(marks) else len(body)
            fragment = body[mark.end() : right]
        else:
            left = marks[i - 1].end() if i else 0
            fragment = body[left : mark.start()]
        if fragment:
            tick = int(mark[1]) / 1000
            words.append(_Token(tick, fragment, tick + int(mark[2]) / 1000))
    if words and yrc:
        words[0].text = body[: marks[0].start()] + words[0].text
    elif words:
        words[-1].text += body[marks[-1].end() :]
    return _Cue(start, "".join(w.text for w in words), end, words)


def _tt_clock(raw: str | None) -> float | None:
    if not raw:
        return None
    if re.fullmatch(r"(?:\d{1,4}:){0,2}\d{1,6}(?:\.\d{1,9})?", raw):
        value = 0
        for part in raw.split(":"):
            value = value * 60 + float(part)
        return value
    if match := re.fullmatch(r"(\d{1,9}(?:\.\d{1,9})?)(h|m|s|ms)", raw):
        return float(match[1]) * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}[match[2]]
    return None


def _attr(node: ET.Element, key: str) -> str:
    return next((v for name, v in node.attrib.items() if name.rsplit("}", 1)[-1] == key), "")


def _tt_end(node: ET.Element, start: float | None) -> float | None:
    end = _tt_clock(node.get("end"))
    length = _tt_clock(node.get("dur"))
    if end is None and start is not None and length is not None:
        return start + length
    return end


def _ttml(text: str, duration: float) -> dict:
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        return _empty()
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, LookupError):
        return _empty()
    metadata: dict[str, list[str]] = {}
    for item in root.findall(".//{*}head//{*}text"):
        key = _attr(item, "for")
        if key:
            metadata.setdefault(key, []).append("".join(item.itertext()).strip())
    cues, plain = [], []
    nwords = 0
    for p in root.iterfind(".//{*}p"):
        start = _tt_clock(p.get("begin"))
        translations = []
        words = []
        prefix = (p.text or "").lstrip()
        for child in p:
            role = _attr(child, "role").lower()
            piece = "".join(child.itertext())
            if role in ("x-translation", "x-roman", "x-romanization", "x-bg", "x-transliteration"):
                _append_unique(translations, piece, "")
            elif child.tag.rsplit("}", 1)[-1] == "br":
                if words:
                    words[-1].text += "\n"
                else:
                    prefix += "\n"
            elif (tick := _tt_clock(child.get("begin"))) is not None:
                words.append(_Token(tick, piece, _tt_end(child, tick)))
            elif words:
                words[-1].text += piece
            else:
                prefix += piece
            # A literal separator can belong to the previous word's tail in XML.
            tail = child.tail or ""
            if "\n" in tail and not tail.strip():
                tail = ""
            if words:
                words[-1].text += tail
            else:
                prefix += tail
        if words:
            words[0].text = (prefix + words[0].text).lstrip()
            words[-1].text = words[-1].text.rstrip()
            if start is None:
                start = words[0].start
            body = "".join(w.text for w in words)
        else:
            body = prefix.strip()
        if not body:
            continue
        for t in metadata.get(_attr(p, "key"), []):
            _append_unique(translations, t, body)
        if start is None:
            plain.append(body)
        else:
            end = _tt_end(p, start)
            if end is None and words:
                end = words[-1].end
            cues.append(_Cue(start, body, end, words, translations))
        nwords += len(words)
        if nwords > _MAX_WORDS or len(plain) + len(cues) >= _MAX_LINES:
            break
    return _finish(cues, duration) if cues else _plain(plain)


def _parse_lyrics(text: str, duration: float) -> dict:
    if not text or len(text) > _MAX_SIZE:
        return _empty()
    text = text.lstrip("\ufeff \r\n\t").rstrip("\x00")
    if "\0" in text:
        return _empty()
    if text.startswith("<"):
        # XML parsers normalize line breaks inside attributes, losing QRC boundaries.
        qrc = re.search(r"""\bLyricContent\s*=\s*(["'])(.*?)\1""", text, re.S | re.I)
        if qrc:
            text = html.unescape(qrc[2])
        elif re.match(r"<(?:\?xml|!DOCTYPE|(?:\w+:)?tt(?:\s|>))", text, re.I):
            return _ttml(text, duration)
    offset = 0.0
    timed, plain = [], []
    word_count = total_chars = 0
    for raw in text.splitlines():
        row = raw.strip()
        if not row:
            continue
        # Some exporters put several metadata fields and the first cue on one line.
        cursor = 0
        metadata = False
        while header := _HEAD.match(row, cursor):
            if match := _OFFSET.match(row, cursor):
                # Positive LRC offset means the text appears earlier.
                offset = -int(match[1]) / 1000
            else:
                metadata = True
            cursor = header.end()
        row = row[cursor:]
        if not row:
            continue
        if match := _MILLI_LINE.match(row):
            cues = [_milliseconds(row, match)]
        else:
            cues = _lrc_row(row)
        if cues:
            timed.extend(cues)
            word_count += sum(len(c.words) for c in cues)
            total_chars += sum(len(c.text) for c in cues)
        elif not metadata and len(plain) < _MAX_LINES:
            plain.append(row)
        if len(timed) >= _MAX_LINES or word_count >= _MAX_WORDS or total_chars >= _MAX_SIZE:
            break
    # Empty time markers can end a valid cue, but cannot replace untimed text.
    result = _finish(timed, duration, offset)
    return result if result["lines"] else _plain(plain)


def _separate_translations(doc: dict) -> dict:
    """Recognize repeated original + Chinese columns after explicit translations merge."""
    if not doc["synced"]:
        return doc
    rows = [row for row in doc["lines"] if not row["words"] and not row["translations"]]
    if len(rows) < 3:
        return doc
    japanese, english = [], []
    for row in rows:
        text = row["text"]
        if len(text) > 512 or not _HAN.search(text):
            continue
        # A source or a translation may contain several space-separated phrases.
        # Start the second column at the first Han block after the last kana.
        kana = False
        cut = None
        for block in re.finditer(r"\S+", text):
            if _KANA.search(block[0]):
                kana, cut = True, None
            elif cut is None and _HAN.search(block[0]):
                cut = block.start()
        if not cut:
            continue
        original, translation = text[:cut].rstrip(), text[cut:]
        if kana:
            group = japanese
            substantial = len(_KANA.findall(original)) >= 2
        else:
            # Reject isolated English interjections and Chinese with English inserts.
            latin = original.replace("’", "'")
            if not latin.isascii() or len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)*", latin)) < 3:
                continue
            if re.search(r"[A-Za-z]", translation):
                continue
            group = english
            substantial = True
        evidence = substantial and len(_HAN.findall(translation)) >= 3 and bool(_MANDARIN.search(translation))
        group.append((row, original, translation, evidence))

    for group in (japanese, english):
        # A kanji-only ending is normal in Japanese. Require several distinct
        # Mandarin phrases and a consistent pattern across the song, not repeats.
        if len(group) * 2 <= len(rows) or len({s for _, s, _, _ in group}) < 3:
            continue
        if len({t for _, _, t, strong in group if strong}) < 2:
            continue
        for row, original, translation, _ in group:
            row["text"] = original
            row["translations"].append(translation)
    return doc


def parse_lyrics(text: str, duration: float = 0) -> dict:
    """Parse decoded lyrics without touching the filesystem. Untimed lines stay untimed."""
    return _separate_translations(_parse_lyrics(text, duration))


def _decode(raw: bytes, lang: str = "") -> str:
    if not raw or len(raw) > _MAX_SIZE:
        return ""
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return raw.decode("utf-32")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    if b"\x00" in raw:
        # BOM-less UTF-16 with ASCII timestamps or ASCII text.
        if raw.startswith((b"[\x00", b"<\x00")) or raw[1::2].count(0) > len(raw) // 4:
            return raw.decode("utf-16-le")
        if raw.startswith((b"\x00[", b"\x00<")) or raw[::2].count(0) > len(raw) // 4:
            return raw.decode("utf-16-be")
        return ""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # An explicit language suffix is a stronger hint than a few lines of text.
    lang = lang.lower().replace("_", "-")
    codec = _LEGACY.get(lang) or _LEGACY.get(lang.partition("-")[0])
    if codec:
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            pass
    # Windows Chinese libraries frequently contain short GBK lines. Statistical
    # detection is unreliable on these, especially on mostly ASCII timestamps.
    try:
        return raw.decode("gb18030")
    except UnicodeDecodeError:
        from charset_normalizer import from_bytes

        match = from_bytes(raw).best()
        return str(match) if match else ""


def _sidecar(path: Path, duration: float) -> dict:
    try:
        if path.suffix.lower() not in _EXTS or not path.is_file():
            return _empty()
        with path.open("rb") as stream:
            text = _decode(stream.read(_MAX_SIZE + 1), path.stem.rpartition(".")[2])
        if any(ord(char) < 32 and char not in "\r\n\t" for char in text[:4096]):
            return _empty()
        result = _parse_lyrics(text, duration)
        if path.suffix.lower() in (".qrc", ".yrc") and not result["synced"]:
            return _empty()
        if result["lines"]:
            result["source"] = path.name
        return result
    except (OSError, ValueError, LookupError):
        return _empty()


def _sylt(entries: list[tuple[str, int]], duration: float) -> dict:
    # ID3 SYLT strings may carry the newline before or after a word. Without
    # line separators, treat strings as whole lines to avoid inventing breaks.
    if not any("\r" in text or "\n" in text for text, _ in entries):
        return _finish([_Cue(ms / 1000, text) for text, ms in entries], duration)
    cues, words = [], []

    def flush():
        if words:
            cues.append(_Cue(words[0].start, "".join(w.text for w in words), words=words[:]))
            words.clear()

    for text, ms in entries:
        for i, token in enumerate(re.split(r"\r\n?|\n", text)):
            if i:
                flush()
            if token:
                words.append(_Token(ms / 1000, token))
    flush()
    return _finish(cues, duration)


def _embedded(audio: Path, duration: float) -> dict:
    import mutagen

    if not audio.is_file():
        return _empty()
    try:
        media = mutagen.File(audio)
        tags = media.tags if media is not None else None
        if not tags:
            return _empty()
        candidates = []
        for key, value in tags.items():
            key = str(key).casefold()
            if key.startswith("sylt:") and value.format == 2 and value.type in (0, 1):
                result = _sylt(value.text[:_MAX_WORDS], duration)
            elif key.startswith("uslt:") or _LYRIC_TAG.fullmatch(key.removeprefix("txxx:").strip()):
                value = getattr(value, "text", value)
                strings = value if isinstance(value, (list, tuple)) else [value]
                text = "\n".join(_decode(x) if isinstance(x, bytes) else str(x) for x in strings)
                result = _parse_lyrics(text, duration)
            else:
                continue
            if result["lines"]:
                result["source"] = "内嵌歌词"
                candidates.append(result)
                if len(candidates) >= 12:
                    break
        if not candidates:
            return _empty()
        candidates.sort(
            key=lambda item: (item["synced"], any(c["words"] for c in item["lines"])), reverse=True
        )
        for secondary in candidates[1:]:
            _merge(candidates[0], secondary)
        return candidates[0]
    except (mutagen.MutagenError, OSError, ValueError, AttributeError, TypeError, LookupError):
        return _empty()


def _merge(primary: dict, secondary: dict) -> None:
    base, alt = primary["lines"], secondary["lines"]
    if primary["synced"] and secondary["synced"]:
        starts = [line["start"] for line in base]
        matches = {}
        for line in alt:
            t = line["start"]
            idx = bisect_left(starts, t)
            pos = min(
                (i for i in (idx - 1, idx) if 0 <= i < len(starts)), key=lambda i: abs(starts[i] - t)
            )
            gap = abs(starts[pos] - t)
            if gap <= 0.45 and (pos not in matches or gap < matches[pos][0]):
                matches[pos] = (gap, line)
        pairs = ((base[i], line) for i, (_, line) in matches.items())
    elif len(base) == len(alt):
        pairs = zip(base, alt)
    else:
        return
    for original, translated in pairs:
        for text in (translated["text"], *translated["translations"]):
            _append_unique(original["translations"], text, original["text"])


@lru_cache(maxsize=6)
def _siblings(folder: Path, modified_ns: int) -> dict[str, list[Path]]:
    # Cache only matching filenames. Editing a file still refreshes its content.
    grouped: dict[str, list[Path]] = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            name, ext = os.path.splitext(entry.name)
            if ext.lower() not in _EXTS:
                continue
            original, _, lang = name.rpartition(".")
            if original and _LANG.fullmatch(lang):
                grouped.setdefault(original.casefold(), []).append(folder / entry.name)
    return grouped


def load_lyrics(audio_path: str, override: str | None = None, duration: float = 0) -> dict:
    """Prefer an explicit file, then a timed sidecar, embedded tags, or plain text."""
    audio = Path(audio_path)
    anchor = audio
    main = _empty()
    if override:
        chosen = Path(override)
        main = _sidecar(chosen, duration)
        if main["lines"]:
            anchor = chosen
    if not main["lines"]:
        if not audio.name:
            return _empty()
        for suffix in _EXTS:
            candidate = _sidecar(audio.with_suffix(suffix), duration)
            if candidate["synced"]:
                main = candidate
                break
            if not main["lines"] and candidate["lines"]:
                main = candidate
        if not main["synced"]:
            embedded = _embedded(audio, duration)
            if embedded["synced"] or not main["lines"]:
                main = embedded
    try:
        files = _siblings(anchor.parent, anchor.parent.stat().st_mtime_ns).get(anchor.stem.casefold(), [])
    except OSError:
        files = []
    seen = set()
    for file in sorted(files, key=lambda p: (_EXTS.index(p.suffix.lower()), p.name.casefold()))[:12]:
        lang = file.stem.rsplit(".", 1)[-1].casefold()
        if lang in seen:
            continue
        extra = _sidecar(file, duration)
        if not extra["lines"]:
            continue
        seen.add(lang)
        if not main["lines"]:
            main = extra
        else:
            _merge(main, extra)
    return _separate_translations(main)
