"""Select English cues before routing the remaining lyrics to the CJK models."""

import re
import unicodedata

_WORD = re.compile(r"[a-z]+(?:'[a-z]+)*")
_LATIN = re.compile(r"[A-Za-zＡ-Ｚａ-ｚ]")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff가-힣]")
_CREDIT = re.compile(
    r"^(?:[©℗]|https?://|www\.|copyright\b|all rights reserved\b|feat\.|"
    r"(?:词|詞|曲|作词|作詞|作曲|编曲|編曲|演唱|翻唱|歌手|混音)[:\s]|"
    r"(?:artist|title|album|singer|vocals?|music|lyrics?|words|written|composed|"
    r"performed|mixed|arranged|produced|mastered|recorded|producer|composer|"
    r"intro|verse|chorus|outro|bridge|hook)\b[^:]{0,32}(?::|\bby\b))"
)
_SECTION = re.compile(r"(?:pre[ -]?)?(?:chorus|verse|intro|outro|instrumental|bridge|hook|solo)\s*\d*")
_CLOCK = re.compile(r"(?<![a-z])[ap]\s*\.\s*m\.?(?![a-z])|\d\s*[ap]m\b")
_EXCLAMATION = re.compile(r"o+h+|ye+a+h*|he+y+|wo+a+h*|who+a+|o{2,}|ye+p+")
_CONTRACTION = re.compile(
    r"(?:i|you|we|they|he|she|it|that|there|here|who|what|let)'(?:m|s|d|re|ve|ll)|[a-z]+n't"
)
# Small, deliberately asymmetric vocabularies. Common particles in romanized
# lyrics (no, to, wa, wo, ni, de...) are poor evidence on their own.
_ENGLISH = frozenset("""
    the and or but if than then when while where why what how which this that these those
    there here only all every everything something nothing one two three some any more most
    i my mine myself you your yours yourself we our us they them their he she his her it's
    is are was were be been being have has had will would could should can can't must don't
    not never ever always just still again even now up out down back away from with for
    into through without under over about around before after between until like very
    love know feel think want need see hear tell say get make take come let find give try
    keep stay hold leave remember forget look turn call touch live move run fly wait stop
    fall hurt break lose kiss dance sing dream shine believe wish help bring play show cry
    please sorry thank thanks yes okay ok right wrong forever tonight today tomorrow time
    day night light heart baby babe boy girl friend world life rain sky eyes smile way home
    beautiful lonely alone happy crazy true free hello bye goodbye go
    wanna gonna gotta kinda ain't cuz cause made inside outside broken
""".split())  # noqa: SIM905
_FOREIGN = frozenset("""
    watashi atashi boku bokura ore kimi anata omae desu da ga ni wa wo mo kara
    kokoro koto yume sora zutto sayonara arigatou shite iru mada nani ai zhe zhi shi bu de le
    hao mei tian shen ma zai xiang hai yao yi neoreul naega naneun saranghae
    je tu te nous mon moi toi suis une pas pour avec est que el los las mi amor amo
    eres una como por para con pero del mas muy es soy en il non sono che
    ich dich mein du bist ist das und nicht wir sie der ein mit bonjour hola gracias
""".split())  # noqa: SIM905
_SPELLING = re.compile(r"[a-z]{3,}(?:ing|ness|ed|ly|tion|ght|th|nd|sh|ck|st|ld|ng|ts|ds|ks)")
_APOSTROPHES = str.maketrans("’‘ʼ", "'''")


def _evidence(line: str) -> int:
    """2: recognizable, 1: needs English context, 0: do not route."""
    if not line or len(line) > 512 or not _LATIN.search(line):
        return 0
    text = unicodedata.normalize("NFKC", line).strip().lower().translate(_APOSTROPHES)
    if (not text or _CREDIT.match(text.lstrip("[({【"))
            or _SECTION.fullmatch(text.strip("[]() "))):
        return 0
    words = _WORD.findall(text)
    if not words or (" - " in text and any(len(w) > 1 for w in words)):
        return 0
    cjk = len(_CJK.findall(text))
    if cjk > 2 or cjk and (len(words) < 2 or sum(map(len, words)) < 3 * cjk):
        return 0
    if any(c.isalpha() and not c.isascii() and not _CJK.fullmatch(c) for c in text):
        return 0
    if _FOREIGN.intersection(words):
        return 0
    # Spelled-out hooks can be separated by full stops, spaces or hyphens.
    if _CLOCK.search(text) or (len(words) >= 3 and sum(len(w) == 1 for w in words) >= len(words) * .8):
        return 2
    hits = sum(bool(w in _ENGLISH or _CONTRACTION.fullmatch(w) or _EXCLAMATION.fullmatch(w))
               for w in words)
    if hits and (hits == len(words) or hits >= 2 or len(words) <= 3):
        return 2
    if cjk:
        return 0
    if hits + sum(bool(_SPELLING.fullmatch(w)) for w in words if w not in _ENGLISH) >= 2:
        return 2
    return 1


def english_rows(lines: list[str]) -> frozenset[int]:
    """Keep source indices. A weak cue cannot turn its neighbours into English."""
    scores = [_evidence(line) for line in lines]
    dominant = scores.count(2) >= max(3, len(lines) * .6)
    return frozenset(i for i, score in enumerate(scores) if score == 2 or (
        score == 1 and (dominant or 2 in scores[max(0, i - 1):i + 2])
    ))
