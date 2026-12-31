"""Reversible phrase and word timings. Never edit the song or sidecar."""

import json
import logging
import math
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic

from . import development_timing_cache
from .english_pack import EnglishPack
from .gpu_pack import DirectMLPack, GpuPack, MandarinGpuPack
from .japanese_pack import JapanesePack
from .japanese_text import is_japanese
from .lyric_cache import read_timings, write_timings
from .lyric_credits import credit_indices
from .lyric_language import english_rows
from .lyrics import load_lyrics
from .mandarin import is_mandarin
from .mandarin_pack import MandarinPack
from .mandarin_session import MandarinSessions
from .online_lyrics import automatic_version
from .reading_store import ReadingStore

logger = logging.getLogger(__name__)

# The same acoustic pass supplies timings and pronunciation choices. Invalidate
# them together on upgrades, independently of the user's saved corrections.
_JAPANESE_REVISION = "ja-hubert-ipadic-v2"


def resolve_source(track, override, online, prefer_online=False):
    """Use the same source in both windows, the editor and audio analysis."""
    local = load_lyrics(track["path"], override, track["duration"])
    has_local = bool(local["lines"])
    if online and (prefer_online or not has_local):
        cached = online.cached(track)
        # A stale preference must never promote an automatic match above a
        # local file (e.g. after an edit to the recording's identifying tags).
        if cached and prefer_online and cached.get("manualChoice"):
            return dict(cached, preferOnline=True), has_local
        if cached and not has_local:
            return cached, False
    return local, has_local


def _source_words(row):
    # Corrections saved before inferred word releases used the whole cue
    # as the last word's span. Keep those files addressable across upgrades.
    words = row.get("words")
    if words and row.get("inferredWordEnd"):
        return [*words[:-1], dict(words[-1], end=row["end"])]
    return words


def _key(track, doc, override):
    # Replacing the audio, switching versions or changing the text must not
    # silently apply the previous version's corrections to the wrong lines.
    if doc.get("preferOnline"):
        override = None  # A dormant local association is unrelated to the selected online version.
    source = [track["path"], track["duration"], track["size"], override, doc["source"], doc.get("versionId"),
              [row["text"] for row in doc["lines"]]]
    if doc["synced"]:
        # A replacement LRC can have identical text but corrected timestamps.
        # Keep the old key format for existing plain-text corrections.
        source.append([(row["start"], row["end"], _source_words(row)) for row in doc["lines"]])
    return sha256(json.dumps(source, ensure_ascii=False).encode()).hexdigest()


def _complete_words(rows):
    return all(row.get("words") and not row.get("inferredWordEnd") for row in rows)


def _movable(doc):
    """Never shift hand-corrected clocks, automatic estimates or native word cues."""
    return (doc["synced"] and not doc.get("timedLocally") and not doc.get("autoAligned")
            and not any(row.get("words") for row in doc["lines"]))


def _analysis_key(track, doc, offset, model=None, *, repair=None):
    # Keep the portable correction key separate from audio-dependent estimates.
    # repair=None identifies shared acoustic traces, independent of UI options.
    try:
        stamp = Path(track["path"]).stat().st_mtime_ns
    except OSError:
        stamp = None
    bounds = [(row["start"], row["end"]) for row in doc["lines"]] if doc["synced"] else None
    source = [doc["timingKey"], stamp, bounds, bool(doc.get("timedLocally")), offset if bounds else 0]
    if model:
        if model in ("japanese", "mandarin", True):
            source.append(_JAPANESE_REVISION if model == "japanese" else "urktv-cmn-v2.2")
        else:
            source.append([model, "en-words-v2"])
            if model == "japanese+english":
                source.append(_JAPANESE_REVISION)
        if repair is False and bounds and not doc.get("timedLocally"):
            source.append("keep-source-lines")
        elif repair is True and model == "english" and _movable(doc):
            # Invalidate only final overlays affected by stale English shift checks.
            source.append("english-shift-v2")
    return sha256(json.dumps(source).encode()).hexdigest()


def _starts(values, count, duration, *, retained=None):
    if not isinstance(values, list) or len(values) != count:
        raise ValueError("请为每一句标记时间")
    times = []
    for i, value in enumerate(values):
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError(f"第 {i + 1} 句的时间超出歌曲范围")
        t = round(value, 3)
        if not (0 <= value < duration and t < duration) and (retained is None or value != retained[i]):
            raise ValueError(f"第 {i + 1} 句的时间超出歌曲范围")
        if times and t <= times[-1]:
            raise ValueError(f"第 {i + 1} 句必须晚于上一句")
        times.append(t)
    return times


def _timed(doc, times, duration):
    rows = []
    lines = doc["lines"]
    for i, (line, start, end) in enumerate(zip(lines, times, times[1:] + [duration])):
        if start >= end:  # Trailing metadata can be timestamped past the audio.
            end = start + max(.001, line["end"] - line["start"])
        row = dict(line, start=start, end=end)
        if doc["synced"]:
            boundary = lines[i + 1]["start"] if i + 1 < len(lines) else duration
            span = line["end"] - line["start"]
            # Move explicit rests and native syllables with their phrase. Only
            # compress them when the next corrected cue leaves too little room.
            if line.get("words") or line["end"] < boundary:
                row["end"] = min(end, round(start + span, 6))
            if line.get("words"):
                if line.get("inferredWordEnd"):
                    span = line["words"][-1]["end"] - line["start"]
                scale = min(1, (row["end"] - start) / span)
                row["words"] = [
                    dict(word, start=round(start + (word["start"] - line["start"]) * scale, 6),
                         end=round(start + (word["end"] - line["start"]) * scale, 6))
                    for word in line["words"]
                ]
        rows.append(row)
    return dict(doc, synced=True, timedLocally=True, lines=rows)


def _repaired(doc, starts, duration):
    # A wrong line may have a wrong explicit release as well. Keep the text,
    # translations and version, but use the next recovered onset as its limit.
    timed = _timed(dict(doc, synced=False), starts, duration)
    return dict(timed, timedLocally=False, autoAligned=True, repaired=True)


def _can_release_words(result):
    # An unsaved estimate or a provider cooldown only exists in this process.
    return result.get("_on_disk") and "words" in result and result.get("retryAfter", 0) <= monotonic()


class LyricTiming:
    def __init__(self, home):
        self.folder = Path(home) / "lyric-timing"
        self.pack = MandarinPack(home)
        self.japanese_pack = JapanesePack(home)
        self.english_pack = EnglishPack(home)
        runtime = DirectMLPack(home)
        self.mandarin_sessions = MandarinSessions()
        self.mandarin_gpu = MandarinGpuPack(self.pack, runtime, self.mandarin_sessions)
        self.japanese_gpu = GpuPack(home, "ja", runtime)
        self.english_gpu = GpuPack(home, "en", runtime)
        cache = development_timing_cache(home) or Path(home) / "cache"
        self.reading_store = ReadingStore(home, cache=cache)
        self._cache = cache / "mandarin-timing"
        self._ja_cache = cache / "japanese-timing"
        self._en_cache = cache / "english-timing"
        self._overlays = cache / "lyric-timing"
        self.writing = Lock()
        self.analyzing = Lock()
        # Hot overlays include the text. The disk cache keeps only timings.
        self.results = OrderedDict()
        self._pure = False

    @staticmethod
    def _reading_key(track, doc, offset):
        # A derived auto-aligned clock arrives after the initial dictionary
        # query. Its song identity is stable. Explicit edits have their own clock.
        manual = doc.get("timedLocally") and not doc.get("autoAligned")
        clock = [r["start"] for r in doc["lines"]] if manual and doc["synced"] else None
        try:
            stamp = Path(track["path"]).stat().st_mtime_ns
        except OSError:
            stamp = None
        identity = [_JAPANESE_REVISION, doc["timingKey"], stamp, clock, float(offset or 0)]
        return sha256(json.dumps(identity).encode()).hexdigest()

    def reading_revision(self, track, doc, offset):
        if doc.get("timingKey") and self.japanese_pack.status()["installed"]:
            key = self._reading_key(track, doc, offset)
            if self.reading_store.auto(key) is not None:
                doc["readingRevision"] = key

    def check_voices(self, track, doc, active, *, settings=None):
        """Native karaoke timestamps skip the timing worker. Only infer on demand."""
        from . import japanese_ctc, japanese_voice
        from .japanese_text import open_dictionary, pronunciation_options

        offset = doc.get("offset") or 0
        key = self._reading_key(track, doc, offset)
        with self.analyzing:
            if not active() or not doc["synced"] or len(doc["lines"]) > 2000:
                return None
            if self.reading_store.auto(key) is None:
                files = self.japanese_pack.files()
                if not files or not is_japanese([row["text"] for row in doc["lines"]]):
                    return None
                skip = set(doc.get("creditLines", ()))
                guesses = {}
                # With native timing, alternative readings are the only reason
                # to run the acoustic model. A dictionary scan costs far less.
                with open_dictionary(files[0].parent) as lexicon:
                    ambiguous = any(0 < len(pronunciation_options(row["text"], lexicon)) <= 24
                                    for i, row in enumerate(doc["lines"]) if i not in skip and active())
                if ambiguous and active():
                    scores = japanese_ctc.acoustic_scores(files[0], track, active,
                                                         gpu=self._accelerator("japanese", settings or {}))
                    if scores is None or not active():
                        return None
                    guesses = japanese_voice.review(scores, files[0].parent, doc["lines"], track["duration"],
                                                    offset, None, {}, skip, active)
                if guesses is None or not active():
                    return None
                self.reading_store.save_auto(key, guesses)
        return self.readings(dict(doc, readingRevision=key)) if active() else None

    def readings(self, doc):
        """Only the opt-in display path needs the dictionary, never an ONNX session."""
        from .japanese_text import open_dictionary, pronunciation_options, reading

        rows = doc["lines"]
        credits = set(doc.get("creditLines", ()))
        japanese = len(rows) <= 2000 and is_japanese(
            [r["text"] for i, r in enumerate(rows) if i not in credits])
        result = {"installed": self.japanese_pack.status()["installed"], "japanese": japanese, "readings": []}
        if not japanese or not result["installed"]:
            return result
        files = self.japanese_pack.files()
        if not files:
            return dict(result, installed=False)
        manual = self.reading_store.manual(doc["timingKey"]) if doc.get("timingKey") else {}
        selected = (self.reading_store.auto(doc["readingRevision"]) or {}) if doc.get("readingRevision") else {}
        try:
            with open_dictionary(files[0].parent) as lexicon:
                memo = {}
                for i, row in enumerate(rows):
                    text = row["text"]
                    if i in credits or not text or len(text) > 240:
                        result["readings"].append(None)
                        continue
                    if i in manual or i in selected:
                        options = pronunciation_options(text, lexicon)
                        detected = {span: options[span][index] for span, index in selected.get(i, {}).items()
                                    if span in options and 0 < index < len(options[span])}
                        forced = manual.get(i, {})
                        guide = reading(text, lexicon, {**detected, **forced})
                        for ruby in guide["ruby"]:
                            a, b = ruby["start"], ruby["end"]
                            if (a, b) in forced:
                                ruby["manual"] = True
                            elif any(left <= a and b <= right for left, right in detected):
                                ruby["detected"] = True
                        result["readings"].append(guide)
                        continue
                    if text not in memo:
                        memo[text] = reading(text, lexicon)
                    result["readings"].append(memo[text])
        except (OSError, ValueError):
            return dict(result, installed=False, readings=[])
        return result

    def _enhanced(self, doc, settings):
        rows = doc["lines"]
        if len(rows) > 2000 or all(row.get("words") for row in rows):
            return None
        # Only the original lyrics identify the language, never the translation.
        text = [row["text"] for row in rows]
        english = english_rows(text)
        # Do not mistake the Chinese header on an English score for a verse.
        skip = set(credit_indices({}, rows)) if english else set()
        english = english - skip
        remaining = [t for i, t in enumerate(text) if i not in english and i not in skip]
        japanese = is_japanese(remaining)
        mandarin = not japanese and is_mandarin(remaining)
        primary = None
        if japanese and settings.get("japaneseTiming", True) and self.japanese_pack.status()["installed"]:
            primary = "japanese"
        elif mandarin and settings.get("mandarinTiming", True) and self.pack.status()["installed"]:
            primary = "mandarin"
        if (english and settings.get("englishTiming", True) and any(not rows[i].get("words") for i in english)
                and self.english_pack.status()["installed"]):
            if japanese or mandarin:
                return (primary or "basic") + "+english"
            return "english"
        return primary

    def _accelerator(self, language, settings):
        if settings.get("pureListening") or not settings.get(language + "Gpu"):
            return None
        pack = getattr(self, language + "_gpu")
        state = pack.status()
        return pack if state["installed"] and not state.get("fallback") else None

    def _model_key(self, track, doc, offset, model, settings, *, repair=None):
        # A different acoustic model must never replace a CPU trace or a manual edit.
        key = _analysis_key(track, doc, offset, model, repair=repair)
        return self._accelerated_key(key, model, settings)

    def _accelerated_key(self, key, model, settings):
        if not isinstance(model, str):
            return key
        # Pure mode can still read existing phrase starts. Never initialize
        # a provider or hash a checkpoint just to look up an overlay.
        pure = settings.get("pureListening")
        accelerated = [lang for lang in ("mandarin", "japanese", "english")
                       if lang in model and settings.get(lang + "Gpu") and (pure or self._accelerator(lang, settings))]
        if not accelerated:
            return key
        return sha256((key + ":fp32-v1:" + "+".join(accelerated)).encode()).hexdigest()

    def _recognize(self, track, doc, settings, active=lambda: True, progress=lambda _: None, *, session=None):
        if settings.get("pureListening") or not active():
            return None, {}
        model = self._enhanced(doc, settings)
        if not model:
            return None, {}
        offset = (settings.get("offset") or 0) if doc["synced"] else None
        rows = doc["lines"]
        if model is True:
            model = "mandarin"
        primary = model.split("+")[0]
        use_english = model.endswith("english")
        english = english_rows([r["text"] for r in rows]) if use_english else frozenset()
        base = None, {}
        try:
            from .mandarin_ctc import recognize

            if primary in ("mandarin", "japanese"):
                japanese = primary == "japanese"
                folder, pack = (self._ja_cache, self.japanese_pack) if japanese else (self._cache, self.pack)
                # The existing CJK recognizers already skip purely Latin text.
                # A mixed line that also contains Han must go to only one model.
                mixed = {i for i in english if not rows[i]["text"].isascii()}
                key = self._model_key(track, doc, offset, model if mixed else primary, settings)
                guides = (self.reading_store, self._reading_key(track, doc, offset)) if japanese else None
                base = recognize(folder, key, pack, track, rows, offset, active, progress,
                                 session=session, japanese=japanese, exclude=mixed, guides=guides,
                                 gpu=self._accelerator(primary, settings), sessions=self.mandarin_sessions)
            if use_english and active():
                from .english_ctc import recognize as recognize_english

                if primary != "english" and offset is None and base[0] is None:
                    # First let the basic estimator find the language boundaries.
                    return base
                key = self._model_key(track, doc, offset, model, settings)
                return recognize_english(self._en_cache, key, self.english_pack, track, rows, english,
                                         offset, active, progress, base, session=session,
                                         gpu=self._accelerator("english", settings),
                                         check_shift=(session is not None and not offset and _movable(doc)
                                                      and settings.get("autoAlignLyrics", True)))
            return base
        except Exception:
            # Unsupported runtime, unreadable media or model failure must never
            # disable the original lightweight timing path.
            logger.exception("%s alignment unavailable", model)
            if session is not None:
                session["failed"] = True
            return base

    def _file(self, track, key):
        return self.folder / f"{track['id']}-{key}.json"

    def _cache_phrase_anchors(self, track, doc, model, traces, settings):
        # A whole-song search just established a new clock. Keep its numeric
        # anchors addressable by that clock if word display is enabled later.
        # Mixed-language traces belong to separate models and tokenizations.
        folder = {"mandarin": self._cache, "japanese": self._ja_cache, "english": self._en_cache}.get(model)
        if folder is not None:
            from .mandarin_ctc import save_traces

            key = self._model_key(track, doc, 0, model, settings)
            save_traces(folder / f"{key}.json", None, traces)

    def _manual(self, track, doc, key):
        try:
            with self._file(track, key).open(encoding="utf-8") as saved:
                values = json.loads(saved.read(256 * 1024))
            force_words = isinstance(values, dict) and values.get("forceWords") is True
            keep_outside = isinstance(values, dict) and values.get("keepOutside") is True
            if force_words or keep_outside:
                values = values.get("starts")
            if values == []:  # Explicitly restored plain text for this version.
                return doc if doc["synced"] else dict(doc, manualPlain=True)
            times = _starts(values, len(doc["lines"]), track["duration"], retained=values if keep_outside else None)
        except (OSError, ValueError, RecursionError):
            return doc
        corrected = _timed(doc, times, track["duration"])
        if force_words:
            corrected["forceWords"] = True
        return corrected

    def sync_listening_mode(self, settings):
        if settings.get("pureListening"):
            self.mandarin_sessions.clear()
        with self.writing:
            # Read the live preference here in case two bridge calls overlapped.
            self._pure = bool(settings.get("pureListening"))
            if not self._pure:
                return
            # Release the old word lists after leaving the lock. Readers may
            # still hold individual entries, so never strip fields in place.
            old = self.results
            self.results = OrderedDict((k, r) for k, r in old.items() if not _can_release_words(r))

    def _remember(self, key, result, *, persist=False, from_disk=False):
        with self.writing:
            # A disk read may have started before the switch or a newer edit.
            if self._pure or (from_disk and key in self.results):
                return
            entry = self.results[key] = dict(result, _on_disk=from_disk)
            self.results.move_to_end(key)
            if len(self.results) > 12:
                self.results.popitem(last=False)
        if persist and write_timings(self._overlays, key, result):
            with self.writing:
                # The switch can also happen during the atomic disk write.
                entry["_on_disk"] = True
                if self._pure and self.results.get(key) is entry and _can_release_words(entry):
                    del self.results[key]

    def _cached(self, key, doc, duration, *, lines_only=False):
        with self.writing:
            result = self.results.get(key)
            if result is not None:
                self.results.move_to_end(key)
                return result
        result = read_timings(self._overlays, key, doc, duration, lines_only=lines_only)
        # A partial read must never displace the complete word overlay.
        if result is not None and not lines_only:
            self._remember(key, result, from_disk=True)
        return result

    def apply(self, track, doc, override, settings=None):
        """Fast read for both windows and the background worker. Never start a decoder here."""
        settings = settings or {}
        if doc["lines"] and track["duration"]:
            doc = self._resolved(track, doc, _key(track, doc, override), settings)
        if settings.get("pureListening"):
            # Keep original rows and the user's forced-word preference intact
            # when temporarily switching to the lightweight view.
            doc = dict(doc, lines=[{k: row[k] for k in ("text", "start", "end", "translations") if k in row}
                                   for row in doc["lines"]])
            for field in ("forceWords", "analysisKey", "rematchKey", "timingWarning", "readingRevision"):
                doc.pop(field, None)
        return doc

    def _resolved(self, track, doc, key, settings):
        """Keep per-song preferences available to the editor before view filtering."""
        manual = self._manual(track, dict(doc, timingKey=key, sourceSynced=doc["synced"]), key)
        return self._automatic(track, manual, settings)

    def _cached_analysis(self, track, doc, offset, model, settings, *, repair, lines_only):
        # Prefer completed CPU work, including corrected clocks used by a manual offset.
        key = _analysis_key(track, doc, offset, model, repair=repair)
        result = self._cached(key, doc, track["duration"], lines_only=lines_only)
        if result is None:
            accelerated = self._accelerated_key(key, model, settings)
            if accelerated != key:
                key = accelerated
                result = self._cached(key, doc, track["duration"], lines_only=lines_only)
        return key, result

    def _automatic(self, track, doc, settings):
        pure = settings.get("pureListening")
        words = not pure and (doc.get("forceWords") or settings.get("audioWordTiming", True))
        offset = settings.get("offset") or 0
        repair = settings.get("autoAlignLyrics", True)
        check = not pure and automatic_version(doc) and settings.get("onlineLyrics", False) and not offset
        if doc["synced"]:
            if len(doc["lines"]) > 2000 or _complete_words(doc["lines"]):
                return doc
            if not words and not check and not (repair and _movable(doc)):
                return doc
        elif doc.get("manualPlain") or not repair:
            return doc
        enhanced = self._enhanced(doc, settings)
        if doc["synced"] and not words and not check and not enhanced:
            return doc
        key, result = self._cached_analysis(track, doc, offset, enhanced, settings, repair=repair, lines_only=pure)
        if result is None:
            # Nudging a repaired timeline must not snap back to the bad source.
            if offset and enhanced and repair and doc["synced"] and not doc.get("timedLocally"):
                _, base = self._cached_analysis(track, doc, 0, enhanced, settings, repair=True, lines_only=True)
                if base and base.get("repaired"):
                    doc = _repaired(doc, base["starts"], track["duration"])
                if not words:
                    return doc
            return doc if pure else dict(doc, analysisKey=key)
        if check and result.get("suspect") and monotonic() >= result.get("retryAfter", 0):
            doc = dict(doc, rematchKey=key)
        if result.get("repaired"):
            doc = _repaired(doc, result["starts"], track["duration"])
        elif not doc["synced"]:
            if not result.get("starts"):
                if pure:
                    return doc
                failed = dict(doc, alignmentFailed=True)
                if enhanced:
                    failed["timingWarning"] = {"checked": 0, "suspect": 0}
                return failed
            doc = dict(_timed(doc, result["starts"], track["duration"]), autoAligned=True)
        if not words:
            return doc
        if "words" not in result or result.get("offset", 0) != offset:
            return dict(doc, analysisKey=key)
        if result.get("timingWarning"):
            doc = dict(doc, timingWarning=result["timingWarning"])
        if any(result["words"]):
            rows = [dict(row, words=items) if items and row.get("inferredWordEnd") else
                    dict(row, estimatedWords=items) if items else row
                    for row, items in zip(doc["lines"], result["words"])]
            return dict(doc, lines=rows)
        return doc

    def analyze(self, track, override, online, key, settings, active, *, progress=lambda _: None, background=False):
        """Run on the bridge worker, outside the playback lock. Serialize decoders."""
        if settings.get("pureListening"):
            return
        from .lyric_alignment import audio_features
        from .lyric_fit import timing_fit
        from .lyric_words import align_words

        with self.analyzing:
            if not active():
                return
            duration = track["duration"]
            source, _ = resolve_source(track, override, online, settings.get("preferOnline"))
            doc = self.apply(track, source, override, settings)
            if doc.get("analysisKey") != key or not key:
                # A concurrent request may have completed while we waited.
                return
            bands = None

            def features():
                nonlocal bands
                if bands is None:
                    bands = audio_features(track["path"], duration, active=active)
                return bands

            # A failed integrity check changes the installed state. Never
            # persist that fallback under the original model's cache key.
            enhanced = self._enhanced(doc, settings)
            result = {"offset": settings.get("offset") or 0}
            traces = None
            persist = False
            session = {}

            def recognize_lines():
                nonlocal traces
                starts, traces = self._recognize(track, doc, settings, active, progress, session=session)
                return starts

            if not doc["synced"]:
                progress("lines")
                lines = [row["text"] for row in doc["lines"]]
                estimate = self._estimate(track, override, online, lines, features=features,
                                          recognize=recognize_lines, active=active)
                if estimate.get("starts"):
                    result["starts"] = estimate["starts"]
                    doc = _timed(doc, estimate["starts"], duration)
                elif automatic_version(source) and bands is not None:
                    result["suspect"] = True
            elif doc.get("autoAligned"):
                result["starts"] = [row["start"] for row in doc["lines"]]
                if doc.get("repaired"):
                    result["repaired"] = True
            if doc["synced"] and active():
                try:
                    if automatic_version(doc) and not settings.get("offset"):
                        progress("checking")
                        fit = timing_fit(doc["lines"], features(), duration)
                        result["suspect"] = fit.suspect
                    words = doc.get("forceWords") or settings.get("audioWordTiming", True)
                    repair = enhanced and settings.get("autoAlignLyrics", True) and _movable(doc)
                    if words or repair:
                        if traces is None or (not traces and (session.get("emissions") or
                                                              str(enhanced).endswith("english"))):
                            _, traces = self._recognize(track, doc, settings, active, progress, session=session)
                        if not active():
                            return
                        if traces and (not doc.get("timedLocally") or result.get("starts")):
                            doc, traces = self._verify_lines(track, doc, traces, features(), result, settings,
                                                             session, active, progress)
                        session.pop("emissions", None)
                        session.pop("english_scores", None)
                        if not active():
                            return
                    if words:
                        progress("words")
                        result["words"] = align_words(doc["lines"], features(), duration,
                                                      offset=result["offset"], active=active)
                        if traces and active():
                            result["words"], result["matched"] = self._overlay(
                                track, doc["lines"], traces, result["words"], features(), result["offset"],
                                enhanced, settings, active)
                    else:
                        result["lineCount"] = len(doc["lines"])
                        if result.get("starts") and traces and not result["offset"] and active():
                            self._cache_phrase_anchors(track, doc, enhanced, traces, settings)
                    # A temporary model failure must not turn lightweight
                    # fallback timings into a permanent enhanced result.
                    persist = not session.get("failed") and (
                        bool(traces) or bool(session.get("completed")) or not enhanced or
                        (not words and bool(result.get("starts")))
                    )
                    if background and not persist:
                        return
                except ValueError:
                    if background:
                        return
                    result["words"] = []  # No usable signal. Keep the line timing.
            if active():
                # If a device/driver failed, the CPU retry already completed.
                # Return that result without another decode or a stale GPU cache.
                if session.get("gpu_fallback"):
                    key = self.apply(track, source, override, settings).get("analysisKey")
                    if not key:
                        return
                self._remember(key, result, persist=persist)

    def _verify_lines(self, track, doc, traces, bands, result, settings, session, active, progress):
        """A version can have a plausible duration yet an entirely different vocal entrance."""
        from .mandarin_ctc import improves_alignment, timing_warning

        if not settings.get("autoAlignLyrics", True) or result.get("repaired"):
            return doc, traces
        lines = doc["lines"]
        movable = not result["offset"] and not result.get("starts") and _movable(doc)
        if movable and getattr(traces, "english", ()):
            from .english_ctc import recover_shift

            corrected = recover_shift(track, lines, traces, session, active)
            if corrected:
                starts, candidate = corrected
                result.update(starts=starts, repaired=True, suspect=False)
                return _repaired(doc, starts, track["duration"]), candidate
        warning = timing_warning(track, lines, traces, offset=result["offset"], bands=bands)
        if not warning:
            return doc, traces
        # A listener's manual shift or native word track must not be erased by
        # a guessed global clock. An untimed score already tried whole-song CTC.
        if movable:
            progress("lines")
            raw = dict(doc, synced=False, lines=[{"text": row["text"]} for row in lines])
            starts, candidate = self._recognize(track, raw, settings, active, progress, session=session)
            if starts and active():
                try:
                    starts = _starts(starts, len(lines), track["duration"])
                except ValueError:
                    starts = None
                if starts and improves_alignment(lines, traces, starts, candidate, warning):
                    revised = _repaired(doc, starts, track["duration"])
                    if not timing_warning(track, revised["lines"], candidate, bands=bands):
                        # The unconstrained trace has both line and syllable
                        # anchors. Compute the word overlay only on the winner.
                        result.update(starts=starts, repaired=True, suspect=False)
                        return revised, candidate
        result["timingWarning"] = warning
        return doc, traces

    def rematch(self, track, online, key, settings, active):
        """Try another online timeline without blocking analysis of the next track."""
        from .lyric_alignment import audio_features
        from .lyric_fit import timing_fit

        previous = online.cached(track)
        if not key or not previous or not active():
            return False
        doc = self.apply(track, previous, None, settings)
        if doc.get("rematchKey") != key or not automatic_version(doc):
            return False
        duration = track["duration"]
        with self.analyzing:
            if not active():
                return False
            try:
                bands = audio_features(track["path"], duration, active=active)
            except ValueError:
                return False
        if not active():
            return False
        old = timing_fit(previous["lines"] if previous["synced"] else [], bands, duration)

        def accept(candidate):
            new = timing_fit(candidate["lines"], bands, duration)
            return new.improves(old)

        matched = online.rematch(track, previous, accept, active)
        # Mirror the provider cooldown, but allow a cancelled request to retry.
        if not matched and active():
            with self.writing:
                if key in self.results:
                    self.results[key]["retryAfter"] = monotonic() + 15 * 60
        return bool(matched)

    def _overlay(self, track, rows, traces, fallback, bands, offset, model, settings, active):
        from .mandarin_ctc import overlay, recheck

        if model in ("mandarin", "mandarin+english") and active():
            gpu = self._accelerator("mandarin", settings)
            if gpu:
                try:
                    traces.update(recheck(gpu, self.pack, track, rows, traces, offset, active))
                except (ValueError, RuntimeError, OSError, ImportError):
                    logger.warning("Mandarin GPU recheck unavailable", exc_info=True)
        words, matched = overlay(rows, traces, fallback, track["duration"], offset, bands=bands)
        if model in ("japanese", "japanese+english") and active() and self._accelerator("japanese", settings):
            from .japanese_ctc import recover_missing

            try:
                words, extra = recover_missing(self.japanese_pack, track, rows, traces, words, offset, bands, active)
                matched += extra
            except (ValueError, RuntimeError, OSError, ImportError):
                logger.warning("Japanese CPU recheck unavailable", exc_info=True)
        return words, matched

    def _preview_words(self, track, doc, times, settings, active):
        """Preview exactly the absolute song times a save would apply."""
        from .lyric_alignment import audio_features
        from .lyric_words import align_words

        duration = track["duration"]
        draft = _timed(doc, times, duration)
        rows = draft["lines"]
        if _complete_words(rows) or len(rows) > 2000:
            return {"words": [row.get("words", []) for row in rows]}
        # If accepted, this exact draft will be read back with zero offset.
        # Never take token text or timestamps from the UI as native words.
        enhanced = self._enhanced(draft, settings)
        persist = False
        try:
            bands = audio_features(track["path"], duration, active=active)
            overlay = align_words(rows, bands, duration, active=active)
            session = {}
            _, traces = self._recognize(track, draft, dict(settings, offset=0), active, session=session)
            if traces:
                overlay, _ = self._overlay(track, rows, traces, overlay, bands, 0, enhanced, settings, active)
            persist = not session.get("failed") and (bool(traces) or not enhanced)
        except ValueError:
            overlay = [[] for _ in rows]
        if active():
            key = self._model_key(track, draft, 0, enhanced, settings)
            self._remember(key, {"words": overlay, "offset": 0}, persist=persist)
        return {"words": [words or row.get("words") or [] for row, words in zip(rows, overlay)]}

    def edit(self, track, override, online, request, settings=None, active=lambda: True):
        # Resolve the original source here as well as on the initial read.
        # In particular the webview cannot supply an arbitrary filesystem path.
        duration = track["duration"]
        doc, _ = resolve_source(track, override, online, request.get("preferOnline"))
        if not doc["lines"] or not duration:
            raise ValueError("请先选择有歌词和有效时长的曲目")
        key = _key(track, doc, override)
        if request.get("key") != key:
            raise ValueError("歌词版本已变化，请重新打开歌词对齐")
        lines = [row["text"] for row in doc["lines"]]
        action = request.get("action")
        if action in ("words", "save"):
            # A global offset may move credits before zero, and some LRCs
            # include extra lines after the last sample. Only carry through
            # unmodified outliers from the actual score on the playback clock.
            current = self._resolved(track, doc, key, settings or {})
            offset = (settings or {}).get("offset") or 0
            retained = [round(row["start"] - offset, 3) for row in current["lines"]] if current["synced"] else None
            times = _starts(request.get("starts"), len(lines), duration, retained=retained)
        if action in ("estimate", "words"):
            with self.analyzing:
                if not active():
                    raise ValueError("当前曲目或设置已变化，请重新打开歌词调整")
                if action == "words":
                    return self._preview_words(track, dict(doc, timingKey=key), times, settings or {}, active)
                # An explicit request to redetect existing cues should never
                # copy the old timestamps back from the same cached recording.
                untimed = dict(doc, synced=False, timingKey=key, lines=[dict(text=t) for t in lines])
                model = self._enhanced(untimed, settings or {})
                return self._estimate(track, override, online, lines, audio_only=doc["synced"],
                                      method="mixed" if "+" in str(model) else model,
                                      recognize=lambda: self._recognize(track, untimed, settings or {}, active)[0],
                                      active=active)
        path = self._file(track, key)
        with self.writing:
            if action == "reset":
                if doc["synced"]:
                    path.unlink(missing_ok=True)
                    return
                times = []
            elif action == "save":
                outside = times[0] < 0 or times[-1] >= duration
                preferences = current if (settings or {}).get("pureListening") else request
                force_words = preferences.get("forceWords") is True
                if force_words or outside:
                    times = {"starts": times, "forceWords": force_words, "keepOutside": outside}
            else:
                raise ValueError("未知的歌词对齐操作")
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(times, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)

    @staticmethod
    def _estimate(track, override, online, lines, *, audio_only=False, recognize=None,
                  method="mandarin", active=lambda: True, **options):
        from .lyric_alignment import align_audio
        from .lyric_anchors import align_reference

        duration = track["duration"]
        # Reuse a local timed version if one exists alongside the selected
        # text. Never search the network, overwrite the cache or send audio.
        def references():
            if audio_only:
                return
            if override:
                yield load_lyrics(track["path"], duration=duration)
            if online:
                yield online.cached(track)

        for reference in references():
            if reference and reference["synced"]:
                match = align_reference(lines, reference["lines"], duration)
                if match:
                    try:
                        match["starts"] = _starts(match["starts"], len(lines), duration)
                    except ValueError:
                        continue  # mark order must survive millisecond rounding
                    return dict(match, method="reference")
        if recognize:
            starts = recognize()
            if starts:
                try:
                    return {"starts": _starts(starts, len(lines), duration), "method": method}
                except ValueError:
                    pass  # Discard an invalid cache record and run the local fallback.
            if not active():
                return {}
        try:
            times = align_audio(track["path"], lines, duration, active=active, **options)
            return {"starts": _starts(times, len(lines), duration), "method": "audio"}
        except ValueError as exc:
            # No discernible phrase boundaries is an expected result. Leave
            # the editor usable without producing a late error on track change.
            return {"method": "manual", "reason": str(exc)}
