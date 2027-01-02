"""Opt-in, per-song lyric translation shared by the main and mini players."""

import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic

from . import deepseek_translation as client
from .billed_cache import BilledCache
from .listening_mode import LOCK_MESSAGE
from .lyric_credits import credit_indices
from .lyric_translation import CacheUnavailable, _clean
from .translation_secret import TranslationSecret, validate_key

_FOREIGN = re.compile(r"[a-zA-ZＡ-Ｚａ-ｚぁ-ヿｦ-ﾟ가-힣\u00c0-\u02af\u0370-\u052f]")
_VERSION = 2


def _digest(metadata, rows, version=_VERSION, *, effort="off"):
    # Timing, credentials and user feedback are never part of the cache identity.
    identity = [version, client.MODEL, metadata, rows]
    if effort != "off":  # Keep the original key for existing instant translations.
        identity.append(effort)
    source = json.dumps(identity, ensure_ascii=False)
    return sha256(source.encode()).digest()


def translation_error(exc):
    """Only propagate safe validation errors. Never echo transport details."""
    if isinstance(exc, ValueError) and not re.search(r"sk-[a-zA-Z0-9_-]+", str(exc)):
        return str(exc)
    return "DeepSeek 未能完成请求，请检查密钥或网络后重试。"


def _rows(doc):
    lines = doc["lines"]
    credits = set(doc["creditLines"] if "creditLines" in doc else credit_indices({}, lines))
    rows = {}
    for i, line in enumerate(lines):
        text = line["text"].strip()
        if i in credits or any(t.strip() for t in line.get("translations", ())):
            continue
        if _FOREIGN.search(text) and client.sendable(text):
            rows[i] = text
    return rows


def _cached(cache, digest, rows):
    raw, warning = cache.read(digest)
    if raw is None:
        return {}, ""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            values = {i: value for i, text in rows.items() if (value := _clean(data.get(str(i)), text))}
            if values:
                return values, warning
    except (TypeError, ValueError, RecursionError):
        pass
    raise CacheUnavailable


class CloudLyrics:
    def __init__(self, home):
        self.secret = TranslationSecret(home)
        self.revision = 0
        self._key_lock = Lock()
        self._worker = Lock()
        self._cache = Path(home) / "cache" / "lyric-translation" / "deepseek.sqlite3"
        self._responses = BilledCache(self._cache)
        self._failure = None

    def configure(self, player, params):
        # Key verification must never block playback or hold the player lock.
        with self._key_lock:
            with player.lock:
                if player.settings.get("pureListening"):
                    raise ValueError(LOCK_MESSAGE)
                revision = self.revision
            action = params.get("action")
            if action == "save":
                key = validate_key(params.get("key"))
                client.verify_key(key)
            elif action == "enable":
                if not self.secret.read():
                    raise ValueError("请先填写 DeepSeek API Key")
            elif action not in ("disable", "clear"):
                raise ValueError("未知的翻译设置")
            enabled = action in ("enable", "save")
            with player.lock:
                # A mode change invalidates the request even if the listener
                # has already switched back by the time verification finishes.
                if player.settings.get("pureListening"):
                    raise ValueError(LOCK_MESSAGE)
                if self.revision != revision or player.dead.is_set():
                    raise ValueError("设置已变化，未应用本次翻译设置。")
                if action == "save":
                    self.secret.save(key)
                elif action == "clear":
                    self.secret.clear()
                self.revision += 1
                player.update({"deepseekTranslation": True, "translations": True} if enabled
                              else {"deepseekTranslation": False})
                return {"enabled": enabled, "hasKey": self.secret.exists(),
                        "translations": player.settings["translations"]}

    def _translate(self, rows, metadata, active, refresh, feedback, line, effort):
        digest = _digest(metadata, rows, effort=effort)
        try:
            previous, warning = _cached(self._responses, digest, rows)
            if previous and not refresh:
                return previous, warning
            # Another level can fill gaps on failure, but never count as a hit
            # or bias the automatic first pass for the selected level.
            for alternative in ("high", "max", "low", "off"):
                if previous:
                    break
                if alternative != effort:
                    other = _digest(metadata, rows, effort=alternative)
                    previous, _ = _cached(self._responses, other, rows)
            if not previous:
                previous, _ = _cached(self._responses, _digest(metadata, rows, version=1), rows)
        except CacheUnavailable:
            message = "暂时无法读取翻译缓存，未向 DeepSeek 发送请求。"
            if refresh:
                raise ValueError(message) from None
            return {}, message
        revision = self.revision
        if (not refresh and self._failure and self._failure[:2] == (digest, revision)
                and monotonic() < self._failure[2]):
            return previous, self._failure[3]
        try:
            # One billable call maximum per song. Never silently split a file
            # into an unbounded series of requests.
            if len(rows) > 200 or sum(map(len, rows.values())) > 6000:
                raise ValueError("歌词过长，未发送到 DeepSeek。")
            key = self.secret.read()
            if not key:
                raise ValueError("请重新填写 DeepSeek API Key。")
            if not active():
                return {}, ""
            if refresh and line is not None:
                if type(line) is not int or line not in rows:
                    raise ValueError("请重新选择要翻译的歌词。")
                update = client.translate(key, rows, metadata, effort=effort, feedback=feedback,
                                          previous=previous, line=line)
                if not update.get(line):
                    raise ValueError("未返回所选句子的译文，已保留原译文。")
                # Enforce the selection even if the model rewrote other lines.
                values = {**previous, line: update[line]}
            elif refresh:
                values = client.translate(key, rows, metadata, effort=effort, feedback=feedback, previous=previous)
                if values.keys() != rows.keys():
                    raise ValueError("重译结果不完整，已保留原译文。")
            else:
                values = client.translate(key, rows, metadata, effort=effort)
                if previous:
                    # Preserve usable lines if a reply omitted a cue.
                    values = {**previous, **values}
        except (ValueError, OSError) as exc:
            message = translation_error(exc)
            if refresh:
                raise ValueError(message) from None
            if previous:
                message += "已保留原译文。"
            self._failure = (digest, revision, monotonic() + 60, message)
            return previous, message
        # A completed first translation is still useful after skipping ahead:
        # cache it under the *original* song, never display it on the next one.
        # A manual revision must still belong to the active editor.
        if active() or (not refresh and revision == self.revision):
            self._failure = None
            return values, self._responses.save(digest, json.dumps(values, ensure_ascii=False))
        return values, ""

    def apply(self, doc, metadata, active, offline, options, *, refresh=False, feedback="", line=None):
        rows = _rows(doc)
        if not rows:
            if refresh:
                raise ValueError("当前歌曲没有需要翻译的外语歌词。")
            return offline.apply(doc, options, active)
        if not isinstance(feedback, str) or len(feedback) > 500:
            raise ValueError("翻译建议请控制在 500 字以内。")
        # Recheck the cache inside the lock: the other window may have just
        # completed this song. A stale request can cancel while waiting.
        while active():
            if self._worker.acquire(timeout=.1):
                break
        else:
            return None
        try:
            effort = options.get("deepseekEffort", client.DEFAULT_EFFORT)
            values, warning = self._translate(rows, client.clean_metadata(metadata), active, refresh, feedback, line,
                                              effort)
        finally:
            self._worker.release()
        if not active():
            return None
        result = [values.get(i, "") for i in range(len(doc["lines"]))]
        if rows.keys() - values.keys():
            # Let installed packs fill gaps without altering the original score.
            lines = [dict(line, translations=[result[i]]) if result[i] else line
                     for i, line in enumerate(doc["lines"])]
            local = offline.apply(dict(doc, lines=lines), options, active)["translations"]
            for i, value in enumerate(local):
                if value and not result[i]:
                    result[i] = value
            if warning and any(local):
                warning += "已使用离线翻译。"
        return {"translations": result, "warning": warning}
