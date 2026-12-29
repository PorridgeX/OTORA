"""Optional second pass over ambiguous credit labels, never over the whole song."""

import json
import re
import unicodedata
from collections import Counter
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic

from . import deepseek_translation as client
from .billed_cache import BilledCache
from .lyric_match import norm
from .lyric_translation import CacheUnavailable

_LABEL = re.compile(r"^(.{1,32}?)(?:\s*[:：]\s*|\s+[-–—]\s+|\s+by\s+)(.{1,80})$", re.IGNORECASE)
_PART = re.compile(r"^(?:男|女|合|男女|男声|女声|独白|旁白|对白|合唱|齐唱|领唱|和声|主歌|副歌|"
                   r"rap|vocal[s]?|all|chorus|verse|[a-z])\s*\d*$", re.IGNORECASE)
_ROLE = re.compile(r"制作|录制|发行|策划|设计|推广|统筹|企划|助理|监制|封面|工程|宣发|宣传|"
                   r"母带|混音|演奏|配唱|版权|录音|和音|乐团|乐队|工作室|出品|鸣谢|联合|"
                   r"字幕|翻译|译者|歌词|校对|音源|调校|制谱|曲绘|调音|海报|原著|底图|修对|"
                   r"演唱|和声编|调声|[原翻]唱|^(?:调|绘|影)$|"
                   r"production|engineer|guitars?|studio|arrang|director|producer|"
                   r"vocals?|lyric|composer|credit|publish|recording|mastering|mixing", re.IGNORECASE)
_BANNER = re.compile(r"独家发行|音乐平台|版权归|本歌曲|未经授权|仅供试听|禁止转载|歌词制作|"
                     r"出品公司|发行公司|lrc\s*by|translated by|powered by|provided by", re.IGNORECASE)


def candidates(lines, credits):
    """Bound both disclosure and mistakes. No prose, native timings or repeated phrases."""
    known = set(credits)
    text = [row["text"].strip() for row in lines]
    counts = Counter(norm(t) for t in text if len(t) <= 120)
    result = {}
    available = 2400
    for i, raw in enumerate(text):
        if (i in known or len(raw) > min(120, available) or lines[i].get("words")
                or lines[i].get("translations") or counts[norm(raw)] != 1 or not client.sendable(raw)):
            continue
        value = unicodedata.normalize("NFKC", raw).strip("【】[]() ")
        adjacent = i - 1 in known or i + 1 in known
        if not adjacent and 5 <= i < len(lines) - 5:
            continue
        match = _LABEL.match(value)
        if match:
            label, name = match[1].strip(), match[2].strip()
            if _PART.fullmatch(label) or re.search(r"[。!?！？,，]|[你我的他她吗呢]", name):
                continue
            if len(label) == 1 and not adjacent:
                continue
            if not (_ROLE.search(label) or _BANNER.search(value)
                    or (i == 0 and adjacent and re.search(r"\s[-–—]\s", value))):
                continue
        elif not _BANNER.search(value):
            continue
        result[i] = raw
        available -= len(raw)
        if len(result) == 32:
            break
    return result if len(result) + len(known) < len(lines) else {}


def enabled(settings):
    return all(settings.get(k) is True for k in ("hideLyricCredits", "deepseekCredits", "deepseekTranslation"))


class CreditReview:
    def __init__(self, home):
        self._path = Path(home) / "cache" / "lyric-translation" / "credits.sqlite3"
        self._worker = Lock()
        self._responses = BilledCache(self._path)
        self._failure = None
        self.revision = 0

    def _read(self, digest, rows):
        try:
            raw, _ = self._responses.read(digest)
            if raw is not None:
                values = json.loads(raw)
                if isinstance(values, list) and all(type(i) is int and i in rows for i in values):
                    return sorted(set(values))
                return []
        except (CacheUnavailable, TypeError, ValueError, RecursionError):
            # Only an actual miss authorizes a billable review. A later read
            # can retry the cache without treating this as a persisted decision.
            return []
        return None

    @staticmethod
    def _input(track, doc):
        rows = candidates(doc["lines"], doc["creditLines"])
        metadata = client.clean_metadata(track)
        digest = sha256(json.dumps([1, client.MODEL, metadata, rows], ensure_ascii=False).encode()).digest()
        return rows, metadata, digest

    def annotate(self, track, doc, settings):
        """The lyrics read path only consults the local cache, never the API."""
        if not enabled(settings) or not doc.get("timingKey"):
            return
        rows, _, digest = self._input(track, doc)
        if not rows:
            return
        cached = self._read(digest, rows)
        if cached is None:
            doc["reviewCredits"] = True
        else:
            doc["reviewedCredits"] = cached

    def review(self, track, doc, cloud, active):
        rows, metadata, digest = self._input(track, doc)
        if not rows:
            return []
        # The mini player and lyrics view may ask about the same file together.
        with self._worker:
            cached = self._read(digest, rows)
            if cached is not None:
                return cached
            failure = self._failure
            if failure and failure[:2] == (digest, cloud.revision) and monotonic() < failure[2]:
                return []
            try:
                if not active():
                    return []
                key = cloud.secret.read()
                if not key or not active():
                    return []
                result = client.classify_credits(key, rows, metadata)
            except (ValueError, OSError):
                self._failure = (digest, cloud.revision, monotonic() + 90)
                return []
            if not active():
                return []
            self._responses.save(digest, json.dumps(result))
            if result:
                self.revision += 1
            return result
