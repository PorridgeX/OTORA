"""Optional Mandarin pronunciation hints from Windows' offline ICU tables."""

from __future__ import annotations

import ctypes as ct
import os
import re
import unicodedata
from functools import lru_cache
from threading import Lock

_HAN = re.compile(r"[\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ee5f\U00030000-\U000323af]")
_KANA_HANGUL = re.compile(r"[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\u31f0-\u31ff\uff66-\uff9f"
                          r"\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


def is_mandarin(lines: list[str]) -> bool:
    """Conservative script gate for Chinese lyrics. Han alone cannot identify a dialect."""
    han = letters = 0
    for line in lines:
        if _KANA_HANGUL.search(line):
            return False
        han += len(_HAN.findall(line))
        letters += sum(c.isalpha() for c in line)
    return han >= 2 and 2 * han >= letters


@lru_cache(maxsize=1)
def _icu():
    if os.name != "nt":
        return None
    try:
        # LOAD_LIBRARY_SEARCH_SYSTEM32 excludes the current directory, which
        # can be a music folder when a file is opened from Explorer.
        lib = ct.CDLL("icu.dll", winmode=0x800)
        int_ptr = ct.POINTER(ct.c_int32)
        lib.utrans_openU.argtypes = [
            ct.c_wchar_p, ct.c_int32, ct.c_int32, ct.c_wchar_p, ct.c_int32, ct.c_void_p, int_ptr
        ]
        lib.utrans_openU.restype = ct.c_void_p
        lib.utrans_transUChars.argtypes = [
            ct.c_void_p, ct.c_wchar_p, int_ptr, ct.c_int32, ct.c_int32, int_ptr, int_ptr
        ]
        lib.utrans_transUChars.restype = None
        lib.utrans_close.argtypes = [ct.c_void_p]
        lib.utrans_close.restype = None
        return lib
    except (OSError, AttributeError):
        return None


def _toneless(syllable: str) -> str:
    # Keep the diaeresis in lǜ/nǚ. Folding directly to ASCII changes the vowel.
    parts = unicodedata.normalize("NFD", syllable.lower())
    plain = "".join(c for c in parts if c == "\u0308" or not unicodedata.combining(c))
    value = unicodedata.normalize("NFC", plain)
    return value if re.fullmatch("[a-zü]{1,6}", value) else ""


def _convert(lib, chars: list[str]) -> list[str]:
    # Separators keep unknown characters from shifting later syllables. ICU
    # takes lengths in UTF-16 units, including surrogate pairs for rare Han.
    text = "|".join(chars)
    units = len(text.encode("utf-16-le")) // 2
    buf = ct.create_unicode_buffer(text, units * 12 + 1)
    length, limit, status = ct.c_int32(units), ct.c_int32(units), ct.c_int32()
    handle = lib.utrans_openU("Han-Latin", -1, 0, None, 0, None, ct.byref(status))
    if not handle:
        return []
    try:
        if status.value > 0:
            return []
        lib.utrans_transUChars(handle, buf, ct.byref(length), len(buf), 0, ct.byref(limit), ct.byref(status))
        if status.value > 0 or not 0 < length.value < len(buf):
            return []
        parts = buf.value.split("|")
        return [_toneless(s) for s in parts] if len(parts) == len(chars) else []
    finally:
        lib.utrans_close(handle)


# ICU's isolated-character defaults include zhǎng for 长 and lè for 乐.
# Override the ambiguous character only. Avoid guessing the sung tone.
_CONTEXT = [
    (re.compile(pattern), sound)
    for sound, pattern in (
        ("yue", r"(?<=音)[乐樂]|(?<!快)[乐樂](?=[器曲队隊章谱譜团團声聲符])"),
        ("chang", r"[长長](?=[江城安夜路久空河街风風相发髮歌亭梦夢虹年剑劍度远遠明眠])"),
        ("chang", r"(?<=[漫悠绵綿修细細深更多久很太延擅特])[长長](?![大高])"),
        ("chong", r"重(?=[新复複来來逢生叠疊庆慶回温溫现現播演聚游遊返圆圓头頭燃])"),
        ("hang", r"(?<=[银銀一两兩几幾双雙])行(?![走动動人])"),
        ("liao", r"了(?=[解结結断斷却卻然无無])|(?<=不)了"),
        ("di", r"(?<=[天大土原各落此异異遍雪])地|地(?=[上面球方平下图圖狱獄点點久铁鐵心])"),
        ("tiao", r"[调調](?=[整节節音色和])"),
        ("tan", r"[弹彈](?=[琴唱奏起出指])"),
        ("jiao", r"(?<=[睡午])[觉覺]"),
        ("huan", r"[还還](?=[给給债債清原])|(?<=[归歸偿償交奉送退])[还還]"),
        ("zhao", r"朝(?=[阳陽霞夕暮露气氣晖暉])|[着著](?=[急迷火凉涼])"),
        ("mo", r"(?<=[淹沉吞出])[没沒]"),
    )
]


def _han_char(token: str) -> str:
    text = "".join(c for c in token if not c.isspace() and not unicodedata.category(c).startswith("P"))
    return text if _HAN.fullmatch(text) else ""


_cache: dict[str, str] = {}
_lock = Lock()


def readings(tokens: list[str], *, context: bool = True) -> list[str]:
    """Return aligned syllables. Disable context for unordered vocabulary lists."""
    chars = [_han_char(token) for token in tokens]
    unique = dict.fromkeys(filter(None, chars))
    if not unique or (lib := _icu()) is None:
        return [""] * len(tokens)
    # Keep only individual character readings, never entire lyrics or native
    # handles. The first line usually needs a batch, later lines can reuse it.
    with _lock:
        known = {c: _cache[c] for c in unique if c in _cache}
        missing = [c for c in unique if c not in known]
        for i in range(0, len(missing), 128):
            batch = missing[i:i + 128]
            try:
                known.update(zip(batch, _convert(lib, batch)))
            except OSError:
                break
        if missing:
            if len(_cache) + len(missing) > 4096:
                _cache.clear()
            if len(known) <= 4096:
                _cache.update(known)
    result = [known.get(c, "") for c in chars]
    if not context:
        return result
    phrase = "".join(c or " " for c in chars)
    for pattern, sound in _CONTEXT:
        for match in pattern.finditer(phrase):
            index = match.start()
            if result[index]:
                result[index] = sound
    return result
