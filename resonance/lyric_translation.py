"""Optional, local Chinese translations. Never modify source lyrics or timestamps."""

import logging
import sqlite3
import unicodedata
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Lock

from .japanese_text import _CREDIT, _KANA
from .lyric_credits import credit_indices
from .lyric_language import english_rows
from .translation_pack import TranslationPack

_MAX_ENTRIES = 16_384
_MAX_OUTPUT = 512
logger = logging.getLogger(__name__)


def _key(language, version, text):
    # The same line can occur in different songs, edits and recording versions.
    return sha256(f"{language}\0{version}\0{text}".encode()).digest()


def _clean(value, original):
    if not isinstance(value, str) or len(value) > _MAX_OUTPUT or "\0" in value:
        return ""
    value = value.strip()
    return value if value != original else ""


class CacheUnavailable(Exception):
    """A read failure is not a cache miss for billable requests."""


def _load(path, keys, *, strict=False):
    try:
        try:
            path.stat()
        except FileNotFoundError:
            return {}
        with closing(sqlite3.connect(path, timeout=.1)) as db:
            # Read the whole song under one snapshot instead of reacquiring a
            # file lock on every line. Close it before touching either model.
            db.execute("BEGIN")
            cached = {}
            for key in keys:
                hit = db.execute("SELECT value FROM translations WHERE key = ?", (key,)).fetchone()
                if hit:
                    cached[key] = hit[0]
            return cached
    except (sqlite3.Error, OSError):
        if strict:
            raise CacheUnavailable from None
        return {}


def _store(path, pairs):
    # One short transaction per song. Row IDs provide insertion order without
    # writing on cache hits or allocating thousands of tiny files on Windows.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=.1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS translations (key BLOB PRIMARY KEY, value TEXT NOT NULL)")
            db.executemany("INSERT OR REPLACE INTO translations VALUES (?, ?)", pairs.items())
            db.execute("DELETE FROM translations WHERE rowid <= "
                       "(SELECT rowid FROM translations ORDER BY rowid DESC LIMIT 1 OFFSET ?)", (_MAX_ENTRIES,))
    except (sqlite3.Error, OSError):
        return False  # Local model results are disposable. Paid callers retry.
    return True


def _candidates(doc):
    rows = doc["lines"]
    credits = set(doc["creditLines"] if "creditLines" in doc else credit_indices({}, rows))
    lines = [row["text"].strip() if i not in credits and len(row["text"]) <= 240 else ""
             for i, row in enumerate(rows)]
    english = english_rows(lines)
    result = {"ja": {}, "en": {}}
    for i, text in enumerate(lines):
        if not text or any(t.strip() for t in rows[i].get("translations", ())):
            continue
        if i in english:
            language = "en"
        elif _KANA.search(unicodedata.normalize("NFKC", text)) and not _CREDIT.match(text):
            # One kana can distinguish a short cue like 夜の星. Do not infer
            # Japanese from Han alone, even beside a Japanese chorus.
            language = "ja"
        else:
            continue
        result[language].setdefault(text, []).append(i)
    return result


class LyricTranslation:
    def __init__(self, home, *, defer=None):
        self._defer = defer
        self.ja_pack = TranslationPack(home, "ja")
        self.en_pack = TranslationPack(home, "en")
        self._cache = Path(home) / "cache" / "lyric-translation" / "lines.sqlite3"
        self._worker = Lock()

    def apply(self, doc, settings, active):
        """Return one optional overlay per original cue, or [] after cancellation."""
        while active():
            if not self._worker.acquire(timeout=.1):
                continue
            try:
                return {"translations": self._translate(doc, settings, active)}
            finally:
                self._worker.release()
        return {"translations": []}

    def _translate(self, doc, settings, active):
        defer = self._defer
        result = [""] * len(doc["lines"])
        if not active():
            return []
        if not result or len(result) > 2000:
            return result
        packs = {"ja": self.ja_pack, "en": self.en_pack}
        enabled = [lang for lang, key in (("ja", "japaneseTranslation"), ("en", "englishTranslation"))
                   if settings.get(key, True) and packs[lang].status()["installed"]]
        if not enabled:
            return result
        candidates = _candidates(doc)
        pending = {}
        for lang in enabled:
            rows = candidates[lang]
            if not rows:
                continue
            if not active():
                return []
            pack = packs[lang]
            keys = {_key(lang, pack.VERSION, text): text for text in rows}
            saved = _load(self._cache, keys)
            missing = {}
            for key, text in keys.items():
                value = _clean(saved.get(key), text)
                if value:
                    for i in rows[text]:
                        result[i] = value
                else:
                    missing[key] = text
            if not missing or (defer and defer()):
                continue
            try:
                files = pack.files()
                if not files or not active() or (defer and defer()):
                    continue
                from .local_translator import translate

                running = (lambda: active() and not defer()) if defer else active
                values = translate(files, list(missing.values()), running)
            except (OSError, ImportError, RuntimeError, TypeError, ValueError) as exc:
                logger.warning("%s translation unavailable (%s)", lang, type(exc).__name__)
                continue
            if not active():
                return []
            if not isinstance(values, list) or len(values) != len(missing):
                continue
            for (key, text), value in zip(missing.items(), values, strict=True):
                value = _clean(value, text)
                if value:
                    pending[key] = value
                    for i in rows[text]:
                        result[i] = value
        if not active():
            return []
        if pending:
            _store(self._cache, pending)
        return result
