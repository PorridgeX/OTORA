"""Offline Japanese lyric readings with source character positions.

Only the UTF-8 IPADIC data is needed. A song shares two read-only mappings
and a small per-character reading table. No native tokenizer or subprocess.
"""

from __future__ import annotations

import re
import unicodedata
from contextlib import contextmanager
from functools import lru_cache
from itertools import pairwise
from mmap import ACCESS_READ, mmap
from pathlib import Path
from struct import Struct

from .lyrics import _MANDARIN

_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
_HAN = re.compile(r"[\u3400-\u9fff々〇]")
_RUN = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u3400-\u9fff々〇ー]+")
_DISPLAY_RUN = re.compile(r"[\u3041-\u3096\u3099\u309a\u30a1-\u30fa\u3400-\u9fff々〇ー\uff66-\uff9f]+")
_HAN_GROUP = re.compile(r"[\u3400-\u9fff々〇]+")
_CREDIT = re.compile(r"^\s*(?:作詞|作曲|編曲|歌唱|歌手|歌|唄|作词|编曲|vocal|lyrics|music)\s*[:：]", re.IGNORECASE)
_WHEN = re.compile(r"何時(?!間|代|計|限|差|点)")
_CLOCK = re.compile(r"(?:今|現在|ただいま)(?:は|って)?$")

# Alternative readings used in songs, including semantic ruby (e.g.
# 地球 read as ほし). These only nominate hypotheses for acoustic scoring.
_LYRIC_READINGS = {
    "明日": ("アス", "アシタ"), "私": ("アタシ", "ワタシ"), "君": ("アナタ",),
    "何": ("ナニ", "ナン"), "永遠": ("トワ",), "瞬間": ("トキ",),
    "未来": ("アス", "アシタ"), "現在": ("イマ",), "時間": ("トキ",),
    "運命": ("サダメ",), "理由": ("ワケ",), "世界": ("ココ",),
    "地球": ("ホシ",), "宇宙": ("ソラ",), "心": ("ハート",),
    "生命": ("イノチ",), "瞳": ("メ",), "故郷": ("フルサト",),
    "孤独": ("ヒトリ",), "現実": ("リアル",),
}


def is_japanese(rows: list[str]) -> bool:
    """Han alone, a prolonged sound mark or a name in credits is not evidence."""
    kana = native = other = 0
    for line in rows:
        if not line or _CREDIT.match(line):
            continue
        text = unicodedata.normalize("NFKC", line)
        n = len(_KANA.findall(text))
        if n:
            kana += n
            native += 1
        elif _HAN.search(text) or re.search(r"[\uac00-\ud7af]", text):
            other += 1
    return kana >= 2 and native >= other


# MeCab 102 UTF-8 dictionary layout. A terminal in the byte trie contains
# the first token number in its high bits and the homograph count below it.
_HEADER = Struct("<10I32s")
_NODE = Struct("<iI")
_TOKEN = Struct("<HHHhI4x")
_SHAPE = Struct("<HH")
_COST = Struct("<h")


@contextmanager
def open_dictionary(directory: Path):
    """Hold these mappings only for the duration of one recognition job."""
    with (
        (directory / "sys.dic").open("rb") as lex,
        (directory / "matrix.bin").open("rb") as costs,
        mmap(lex.fileno(), 0, access=ACCESS_READ) as data,
        mmap(costs.fileno(), 0, access=ACCESS_READ) as matrix,
    ):
        yield _Dictionary(data, matrix)


class _Dictionary:
    def __init__(self, data, matrix):
        if len(data) < _HEADER.size or len(matrix) < _SHAPE.size:
            raise ValueError("Incomplete Japanese dictionary")
        magic, version, kind, count, left, right, trie, tokens, features, _, encoding = _HEADER.unpack_from(data)
        if (magic ^ 0xEF718F77 != len(data) or version != 102 or kind or encoding.rstrip(b"\0") != b"utf8"
                or _HEADER.size + trie + tokens + features != len(data) or not trie or trie % _NODE.size
                or count * _TOKEN.size != tokens or not left or left != right
                or _SHAPE.unpack_from(matrix) != (left, right) or len(matrix) != 4 + left * right * 2):
            raise ValueError("Incompatible Japanese dictionary")
        self.data = data
        self.matrix = matrix
        self.width = left
        self.tokens = _HEADER.size + trie
        self.features = self.tokens + tokens
        self.kanji = {}

    def prefixes(self, text, start):
        state = _NODE.unpack_from(self.data, _HEADER.size)[0]
        for i in range(start, len(text)):
            for byte in text[i].encode("utf8"):
                pos = _HEADER.size + (state + byte + 1) * _NODE.size
                if state <= 0 or pos >= self.tokens:
                    return
                child, parent = _NODE.unpack_from(self.data, pos)
                if parent != state:
                    return
                state = child
            pos = _HEADER.size + state * _NODE.size
            if state <= 0 or pos >= self.tokens:
                return
            leaf, parent = _NODE.unpack_from(self.data, pos)
            if parent != state or leaf >= 0:
                continue
            packed = -1 - leaf
            for k in range(packed & 255):
                off = self.tokens + ((packed >> 8) + k) * _TOKEN.size
                if off >= self.features:
                    raise ValueError("Invalid Japanese token index")
                left, right, _, cost, feature = _TOKEN.unpack_from(self.data, off)
                if max(left, right) >= self.width:
                    raise ValueError("Invalid Japanese context")
                yield i + 1, left, right, cost, self.features + feature

    def fields(self, feature):
        if feature is None:
            return "", "", ""
        end = self.data.find(b"\0", feature, feature + 1024)
        if end < 0:
            raise ValueError("Invalid Japanese reading")
        # Reading retains spelling for matching okurigana. Pronunciation
        # includes changes such as particle は → ワ, へ → エ, and トウ → トー.
        return self.data[feature:end].decode("utf8").rsplit(",", 2)

    def reading(self, feature):
        fields, spelling, sound = self.fields(feature)
        return spelling, sound, fields.partition(",")[0]

    def character_readings(self, ch):
        if ch not in self.kanji:
            self.kanji[ch] = {self.reading(entry[-1])[0] for entry in self.prefixes(ch, 0)}
        return self.kanji[ch]

    def best_path(self, text):
        # Keep the cheapest path per right context. A dictionary entry's
        # cost alone cannot distinguish a particle from a word stem.
        paths = [{} for _ in range(len(text) + 1)]
        paths[0][0] = (0, None)

        def previous(index, left):
            base = 4 + 2 * self.width * left
            return min(((cost + _COST.unpack_from(self.matrix, base + 2 * right)[0], link)
                        for right, (cost, link) in paths[index].items()), key=lambda item: item[0])

        for i in range(len(text)):
            if not paths[i]:
                continue
            choices = list(self.prefixes(text, i))
            # Unknown names and loanwords must not consume the rest of a
            # line. Use a high-cost one-character escape to resume matching.
            if _WHEN.match(text, i):
                # Keep a single span for both いつ and なんじ. Otherwise
                # IPADIC may choose 何 + 時 or even 何 + 時の間.
                choices = [c for c in choices if c[0] == i + 2] or [(i + 2, 0, 0, 0, None)]
            elif not choices or choices[0][0] != i + 1:
                choices.append((i + 1, 0, 0, 18000, None))
            costs = {}
            for end, left, right, cost, feature in choices:
                if left not in costs:
                    costs[left] = previous(i, left)
                before, link = costs[left]
                best = paths[end].get(right)
                if best is None or cost + before < best[0]:
                    paths[end][right] = (cost + before, (link, (i, end, left, right, cost, feature)))
        _, link = previous(len(text), 0)
        words = []
        while link:
            link, word = link
            words.append(word)
        words.reverse()
        return words

    def alternatives(self, surface, path, index):
        """Rank same-span homographs against the two selected neighbours."""
        _, _, left, right, cost, feature = path[index]
        fields, _, default = self.fields(feature)
        tag = fields.split(",")
        if tag[0] not in ("名詞", "動詞", "形容詞", "副詞", "*") or (
                len(tag) > 1 and tag[1] in ("固有名詞", "接尾", "数")):
            return
        prev = path[index - 1][3] if index else 0
        following = path[index + 1][2] if index + 1 < len(path) else 0

        def connected(l, r, weight):
            before = _COST.unpack_from(self.matrix, 4 + 2 * (self.width * l + prev))[0]
            after = _COST.unpack_from(self.matrix, 4 + 2 * (self.width * following + r))[0]
            return weight + before + after

        base = connected(left, right, cost)
        ranked = []
        for end, l, r, weight, other in self.prefixes(surface, 0):
            if end != len(surface) or other == feature or weight > 13000:
                continue
            penalty = connected(l, r, weight) - base
            if penalty > 5200:
                continue
            fields, spelling, sound = self.fields(other)
            form = fields.split(",")
            if form[:2] != tag[:2] or form[5:6] != tag[5:6] or "*" in (spelling, sound):
                continue
            # A single voicing error should not introduce a rare historical
            # form (誰: だれ → たれ) or an out-of-context compound reading.
            if (penalty > 2500 and unicodedata.normalize("NFD", sound).replace("\u3099", "") ==
                    unicodedata.normalize("NFD", default).replace("\u3099", "")):
                continue
            ranked.append((penalty, spelling, sound))
        for _, spelling, sound in sorted(ranked):
            yield spelling, sound
        for spelling in _LYRIC_READINGS.get(surface, ()):
            yield spelling, spelling


# The acoustic model uses Open JTalk phones. Each item is one mora, not
# necessarily one displayed character. Small kana can modify the onset.
_SOUNDS = {"ン": ("N",), "ッ": ("cl",), "ヲ": ("o",), "ワ": ("w", "a"), "ヴ": ("v", "u"),
           "ヰ": ("i",), "ヱ": ("e",), "ヵ": ("k", "a"), "ヶ": ("k", "e")}
for _row, _prefix in (
    ("アイウエオ", ""), ("ァィゥェォ", ""), ("カキクケコ", "k"), ("ガギグゲゴ", "g"),
    ("サシスセソ", "s"), ("ザジズゼゾ", "z"), ("タチツテト", "t"), ("ダヂヅデド", "d"),
    ("ナニヌネノ", "n"), ("ハヒフヘホ", "h"), ("バビブベボ", "b"), ("パピプペポ", "p"),
    ("マミムメモ", "m"), ("ラリルレロ", "r"), ("ヤ ユ ヨ", "y"), ("ャ ュ ョ", "y"),
):
    for _letter, _vowel in zip(_row, "aiueo"):
        if _letter != " ":
            _SOUNDS[_letter] = (_prefix, _vowel) if _prefix else (_vowel,)
_SOUNDS.update({"シ": ("sh", "i"), "チ": ("ch", "i"), "ツ": ("ts", "u"), "ジ": ("j", "i"),
                "ヂ": ("j", "i"), "ヅ": ("z", "u"), "フ": ("f", "u"), "ヮ": ("w", "a")})
for _base, _prefix in zip("キギシジチヂニヒビピミリデフ",
                         ("ky", "gy", "sh", "j", "ch", "j", "ny", "hy", "by", "py", "my", "ry", "dy", "fy")):
    for _small, _vowel in zip("ャュョェ", "auoe"):
        _SOUNDS[_base + _small] = (_prefix, _vowel)
for _base, _prefix in (("フ", "f"), ("ヴ", "v"), ("ウ", "w"), ("ク", "kw"), ("グ", "gw"), ("ツ", "ts")):
    for _small, _vowel in zip("ァィェォ", "aieo"):
        _SOUNDS[_base + _small] = (_prefix, _vowel)
_SOUNDS.update({"ティ": ("t", "i"), "ディ": ("d", "i"), "トゥ": ("t", "u"), "ドゥ": ("d", "u"),
                "スィ": ("s", "i"), "ズィ": ("z", "i"), "イェ": ("y", "e"), "テュ": ("ch", "u"),
                "クヮ": ("kw", "a"), "グヮ": ("gw", "a")})


def _moras(text):
    i = 0
    while i < len(text):
        unit = text[i:i + 2] if text[i:i + 2] in _SOUNDS else text[i]
        yield unit, i
        i += len(unit)


def _katakana(text):
    return "".join(chr(ord(c) + 96) if "ぁ" <= c <= "ゖ" else c for c in text)


def _hiragana(text):
    # Decompose voiced kana first, including ヷ and ヸ which have no single
    # hiragana code point. The original IPADIC spelling still drives alignment.
    base = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFC", "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c for c in base))


def _positions(surface, spelling, lex):
    """Recover kanji boundaries within a compound, preserving kana anchors."""
    source = list(_moras(_katakana(surface)))
    spoken = [unit for unit, _ in _moras(spelling)]
    if len(source) == len(spoken):
        return [pos for _, pos in source]
    if len(source) == 1:
        return [0] * len(spoken)

    @lru_cache(None)
    def split(i, j):
        if i == len(source):
            return (0, ()) if j == len(spoken) else None
        key, pos = source[i]
        count = len(spoken) - j - (len(source) - i - 1)
        kanji = _HAN.fullmatch(key)
        best = None
        for n in range(1, (count if kanji else min(count, 1)) + 1):
            tail = split(i + 1, j + n)
            if tail is None:
                continue
            part = "".join(spoken[j:j + n])
            matches = part in lex.character_readings(key) if kanji else part == key
            # Prefer known readings. A change in voicing or an irregular
            # compound can still be anchored by its neighbouring kana.
            score = tail[0] + (0 if matches else 10) + n * n * .1
            if best is None or score < best[0]:
                best = score, (pos,) * n + tail[1]
        return best

    result = split(0, 0)
    if result:
        return result[1]
    return [source[i * len(source) // len(spoken)][1] for i in range(len(spoken))]


def _tokens(run, lex, path=None):
    if lex is None:
        yield 0, len(run), "", "", ""
        return
    if path is None:
        path = lex.best_path(run)
    for start, end, _, _, _, feature in path:
        spelling, sound, kind = lex.reading(feature)
        surface = run[start:end]
        if surface == "何時":
            clock = _CLOCK.search(run, 0, start) or run.startswith(("何分", "ですか", "半"), end)
            spelling = sound = "ナンジ" if clock else "イツ"
            kind = "名詞"
        # IPADIC separates these irregular counters as イチ/ニ + ニン.
        elif (surface in ("一", "二") and run[end:end + 1] == "人" and
                (not start or run[start - 1] not in "一二三四五六七八九十百千万人")):
            spelling = sound = "ヒト" if surface == "一" else "フタ"
        elif (surface == "人" and start and run[start - 1] in "一二" and
                (start < 2 or run[start - 2] not in "一二三四五六七八九十百千万人")):
            spelling = sound = "リ"
            kind = "接尾"
        # The volitional suffix is a separate auxiliary, unlike う in 思う.
        elif surface == "う" and start and run[start - 1] in "おこごそぞとどのほぼぽもよろ":
            spelling, sound = "ウ", "ー"
        yield start, end, spelling, sound, kind


def _replace_moras(surface, value, lex, spans, index):
    # Keep printed kana on either side, even with multiple Han groups,
    # long vowels, glides or a multi-codepoint source.
    anchors = _positions(surface, value, lex)
    result = [unit for unit, _ in _moras(value)]
    for a, b, replacement in reversed(spans):
        selected = [i for i, pos in enumerate(anchors) if a <= pos < b]
        if selected:
            result[selected[0]:selected[-1] + 1] = [replacement[index]]
    return "".join(result)


def _override_tokens(run, lex, tokens, positions, overrides):
    """A manual ruby span can be smaller than the scored, inflected token."""
    for start, end, spelling, sound, kind in tokens:
        surface = run[start:end]
        if _HAN.search(surface):
            spelling, sound = overrides.get((positions[start], positions[end]), (spelling, sound))
            spans = []
            for group in _HAN_GROUP.finditer(surface):
                a, b = group.span()
                if a == 0 and b == len(surface):
                    continue
                value = overrides.get((positions[start + a], positions[start + b]))
                if value:
                    spans.append((a, b, value))
            if spans and spelling and sound:
                spelling = _replace_moras(surface, spelling, lex, spans, 0)
                sound = _replace_moras(surface, sound, lex, spans, 1)
        yield start, end, spelling, sound, kind


def _word_readings(run, lex, tokens, display):
    for start, end, spelling, sound, _ in tokens:
        surface = run[start:end]
        if not sound or sound == "*":
            yield from ((ch, start + i) for ch, i in _moras(_katakana(surface)))
            continue
        units = list(_moras(sound))
        anchors = _positions(surface, spelling, lex)
        if len(anchors) != len(units):
            anchors = _positions(surface, sound, lex)
        # Keep トウ → tou in the guide, but use /too/ in acoustic alignment.
        # Particles still use their contextual pronunciation in both.
        for (unit, offset), pos in zip(units, anchors):
            if display and unit == "ー" and len(sound) == len(spelling):
                unit = spelling[offset]
            yield unit, start + pos


def _read_run(run, lex, tokens, display=False):
    # A loanword or a stylistic spelling can cross a dictionary boundary.
    # A small glide belongs to the preceding onset even in that case.
    pending = None
    for unit, pos in _word_readings(run, lex, tokens, display):
        if pending:
            pair = pending[0] + unit
            if pair in _SOUNDS:
                yield pair, pending[1]
                pending = None
                continue
            yield pending
        pending = unit, pos
    if pending:
        yield pending


def _normalized(text):
    normalized, positions = [], []
    # Half-width voiced kana can occupy two code points. Record their
    # original spans before expanding or composing any compatibility forms.
    for match in re.finditer(r".[\u3099\u309a\uff9e\uff9f]?", text, re.DOTALL):
        forms = unicodedata.normalize("NFKC", match[0])
        normalized.append(forms)
        if len(forms) == len(match[0]):  # An uncomposable voice mark keeps its own span.
            positions.extend(range(match.start(), match.end()))
        else:
            positions.extend([match.start()] * len(forms))
    positions.append(len(text))
    return "".join(normalized), positions


def _without_translation(run):
    # Secondary columns normally live in translations. Avoid treating
    # a residual Chinese translation as a long Japanese compound.
    if _MANDARIN.search(run):
        last = max((m.end() for m in _KANA.finditer(run)), default=0)
        if _MANDARIN.search(run[last:]):
            return run[:last]
    return run


def pronunciation_options(text: str, lexicon: Path | _Dictionary | None) -> dict[tuple[int, int], list[tuple[str, str]]]:
    """Ambiguous spans only. Keep the normal reading first and at most four alternatives."""
    if not text or len(text) > 240 or _CREDIT.match(text) or lexicon is None:
        return {}
    if not isinstance(lexicon, _Dictionary):
        with open_dictionary(lexicon) as lex:
            return pronunciation_options(text, lex)
    normalized, positions = _normalized(text)
    result = {}
    for part in _RUN.finditer(normalized):
        run = _without_translation(part[0])
        path = lexicon.best_path(run)
        for index, (start, end, spelling, sound, kind) in enumerate(_tokens(run, lexicon, path)):
            surface = run[start:end]
            if not _HAN.search(surface) or not sound or sound == "*" or kind == "接尾":
                continue
            if surface == "何時":
                variants = [("イツ", "イツ"), ("ナンジ", "ナンジ")]
            elif (spelling, sound) == lexicon.reading(path[index][-1])[:2]:
                variants = lexicon.alternatives(surface, path, index)
            else:  # Fixed counters such as 一人 must retain their contextual reading.
                continue
            readings = [(spelling, sound)]
            for alternative in variants:
                if all(alt_sound != alternative[1] for _, alt_sound in readings):
                    readings.append(alternative)
                    if len(readings) == 5:
                        break
            if len(readings) > 1:
                result[positions[part.start() + start], positions[part.start() + end]] = readings
    return result


def phonemes(text: str, dictionary: Path | _Dictionary, overrides=None) -> list[tuple[str, int]]:
    """Return (phone, original Python character offset) pairs. Never alter display text."""
    if not text or len(text) > 240 or _CREDIT.match(text):
        return []
    if not isinstance(dictionary, _Dictionary):
        with open_dictionary(dictionary) as lex:
            return phonemes(text, lex, overrides)
    normalized, positions = _normalized(text)
    result = []
    for part in _RUN.finditer(normalized):
        run = _without_translation(part[0])
        vowel = None
        tokens = _tokens(run, dictionary)
        if overrides:
            tokens = _override_tokens(run, dictionary, tokens, positions[part.start():], overrides)
        for unit, pos in _read_run(run, dictionary, tokens):
            phones = (vowel,) if unit == "ー" and vowel else _SOUNDS.get(unit, ())
            result.extend((phone, positions[part.start() + pos]) for phone in phones)
            vowel = phones[-1] if phones and phones[-1] in "aiueo" else None
    return result


def _word_breaks(run, tokens):
    """Keep auxiliaries, inflections and adjacent katakana with their stem."""
    for previous, token in pairwise(tokens):
        start, end, _, _, kind = token
        surface = run[start:end]
        if not previous[4] or not kind or previous[4] == "接頭詞" or kind == "接尾":
            continue
        if (run[start - 1] in "っッ" or surface[0] in "ーゃゅょャュョァィゥェォ"
                or all("ァ" <= c <= "ー" for c in run[start - 1:start + 1])):
            continue
        if kind == "助動詞" and surface not in ("だ", "です", "でしょ", "だろ"):
            continue
        if previous[4] in ("動詞", "助動詞", "形容詞") and surface in ("て", "で", "れる", "られ", "せ", "させ"):
            continue
        yield start


def _roman(unit, following, vowel):
    onset = "".join(_SOUNDS.get(following, ()))
    if unit == "ッ":
        if onset.startswith("ch"):
            return "t"
        return onset[0] if onset and onset[0] not in "aiueoN" else "'"
    if unit == "ン":
        return "n'" if onset and onset[0] in "aiueoy" else "n"
    if unit == "ー":
        return vowel or "ー"
    return "".join(_SOUNDS.get(unit, (unit,)))


def _annotations(run, tokens, lex):
    for start, end, spelling, _, _ in tokens:
        surface = run[start:end]
        if not spelling or spelling == "*" or not _HAN.search(surface):
            continue
        anchors = _positions(surface, spelling, lex)
        # A compound may have an irregular reading (今日 → きょう).
        # Only split around kana that are already printed on the line.
        for group in _HAN_GROUP.finditer(surface):
            value = "".join(unit for (unit, _), pos in zip(_moras(spelling), anchors)
                            if group.start() <= pos < group.end())
            if value and all(_KANA.fullmatch(ch) or ch == "ー" for ch in value):
                yield start + group.start(), start + group.end(), _hiragana(value)


def reading(text: str, lexicon: _Dictionary | None = None, overrides=None) -> dict:
    """Display guide, with half-open spans in the original Python string."""
    result = {"romaji": "", "ruby": [], "units": []}
    if not text or len(text) > 240 or _CREDIT.match(text):
        return result
    units = result["units"]

    def append(start, end, value):
        if start and text[start - 1].isalnum() and text[start].isalnum() and (
                text[start - 1].isascii() != text[start].isascii()):
            value = " " + value
        units.append({"start": start, "end": end, "text": value})

    def literal(start, end):
        for m in re.finditer(r"\s+|[\w’']+|.", text[start:end]):
            append(start + m.start(), start + m.end(), m[0])

    cursor = 0
    converted = False
    for match in _DISPLAY_RUN.finditer(text):
        literal(cursor, match.start())
        run, offsets = _normalized(match[0])
        run = _without_translation(run)
        cursor = match.start() + offsets[len(run)]
        if not run:
            continue
        positions = [match.start() + offset for offset in offsets]
        tokens = list(_tokens(run, lexicon))
        if overrides and lexicon:
            tokens = list(_override_tokens(run, lexicon, tokens, positions, overrides))
        breaks = set(_word_breaks(run, tokens))
        for start, end, value in _annotations(run, tokens, lexicon):
            result["ruby"].append({"start": positions[start], "end": positions[end], "text": value})
        moras = list(_read_run(run, lexicon, tokens, display=True))
        vowel = ""
        part = ""
        for i, (unit, start) in enumerate(moras):
            following, end = moras[i + 1] if i + 1 < len(moras) else ("", len(run))
            sound = _roman(unit, "" if end in breaks else following, vowel)
            vowel = sound[-1] if sound[-1] in "aiueo" else ""
            converted |= sound != unit
            part += sound
            if end != start:
                append(positions[start], positions[end], (" " if start in breaks else "") + part)
                part = ""
    if converted:
        literal(cursor, len(text))
        result["romaji"] = "".join(piece["text"] for piece in units)
    else:
        units.clear()
    return result
