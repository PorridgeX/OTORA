"""Reversible phrase and word timings. Never edit the song or sidecar."""

import json
import logging
import math
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic

from .lyric_cache import read_timings, write_timings
from .lyrics import load_lyrics
from .mandarin import is_mandarin
from .mandarin_pack import MandarinPack
from .online_lyrics import automatic_version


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


def _analysis_key(track, doc, offset, mandarin=False, *, repair=True):
    # Keep the portable correction key separate from audio-dependent estimates.
    try:
        stamp = Path(track["path"]).stat().st_mtime_ns
    except OSError:
        stamp = None
    bounds = [(row["start"], row["end"]) for row in doc["lines"]] if doc["synced"] else None
    source = [doc["timingKey"], stamp, bounds, bool(doc.get("timedLocally")), offset if bounds else 0]
    if mandarin:
        source.append("urktv-cmn-v2.2")
        if not repair and bounds and not doc.get("timedLocally"):
            source.append("keep-source-lines")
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


class LyricTiming:
    def __init__(self, home):
        self.folder = Path(home) / "lyric-timing"
        self.pack = MandarinPack(home)
        self._cache = Path(home) / "cache" / "mandarin-timing"
        self._overlays = Path(home) / "cache" / "lyric-timing"
        self.writing = Lock()
        self.analyzing = Lock()
        # Hot overlays include the text. The disk cache keeps only timings.
        self.results = OrderedDict()

    def _enhanced(self, doc, settings):
        return (settings.get("mandarinTiming", True) and len(doc["lines"]) <= 2000
                and not all(row.get("words") for row in doc["lines"])
                and self.pack.status()["installed"] and is_mandarin([row["text"] for row in doc["lines"]]))

    def _recognize(self, track, doc, settings, active=lambda: True, progress=lambda _: None, *, session=None):
        if not self._enhanced(doc, settings):
            return None, {}
        offset = (settings.get("offset") or 0) if doc["synced"] else None
        key = _analysis_key(track, doc, offset, True)
        try:
            from .mandarin_ctc import recognize

            return recognize(self._cache, key, self.pack, track, doc["lines"], offset, active, progress,
                             session=session)
        except Exception:
            # Unsupported runtime, unreadable media or model failure must never
            # disable the original lightweight timing path.
            logging.exception("Mandarin alignment unavailable")
            return None, {}

    def _file(self, track, key):
        return self.folder / f"{track['id']}-{key}.json"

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

    def _remember(self, key, result, *, persist=False):
        with self.writing:
            self.results[key] = result
            self.results.move_to_end(key)
            if len(self.results) > 12:
                self.results.popitem(last=False)
        if persist:
            write_timings(self._overlays, key, result)

    def _cached(self, key, doc, duration):
        with self.writing:
            result = self.results.get(key)
            if result is not None:
                self.results.move_to_end(key)
                return result
        result = read_timings(self._overlays, key, doc, duration)
        if result is not None:
            self._remember(key, result)
        return result

    def apply(self, track, doc, override, settings=None):
        """Fast read for both windows and the background worker. Never start a decoder here."""
        if not doc["lines"] or not track["duration"]:
            return doc
        settings = settings or {}
        key = _key(track, doc, override)
        doc = self._manual(track, dict(doc, timingKey=key, sourceSynced=doc["synced"]), key)
        words = doc.get("forceWords") or settings.get("audioWordTiming", True)
        offset = settings.get("offset") or 0
        check = automatic_version(doc) and settings.get("onlineLyrics", False) and not offset
        if doc["synced"]:
            if (not words and not check) or len(doc["lines"]) > 2000 or _complete_words(doc["lines"]):
                return doc
        elif doc.get("manualPlain") or not settings.get("autoAlignLyrics", True):
            return doc
        enhanced = self._enhanced(doc, settings)
        repair = settings.get("autoAlignLyrics", True)
        key = _analysis_key(track, doc, offset, enhanced, repair=repair)
        result = self._cached(key, doc, track["duration"])
        if result is None:
            # Nudging a repaired timeline must not snap back to the bad source.
            if offset and enhanced and repair and doc["synced"] and not doc.get("timedLocally"):
                base = self._cached(_analysis_key(track, doc, 0, True), doc, track["duration"])
                if base and base.get("repaired"):
                    doc = _repaired(doc, base["starts"], track["duration"])
            return dict(doc, analysisKey=key)
        if check and result.get("suspect") and monotonic() >= result.get("retryAfter", 0):
            doc = dict(doc, rematchKey=key)
        if result.get("repaired"):
            doc = _repaired(doc, result["starts"], track["duration"])
        elif not doc["synced"]:
            if not result.get("starts"):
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

            result = {}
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
                    if doc.get("forceWords") or settings.get("audioWordTiming", True):
                        if traces is None or (not traces and session.get("emissions")):
                            _, traces = self._recognize(track, doc, settings, active, progress, session=session)
                        if not active():
                            return
                        result["offset"] = settings.get("offset") or 0
                        if traces and (not doc.get("timedLocally") or result.get("starts")):
                            doc, traces = self._verify_lines(track, doc, traces, features(), result, settings,
                                                             session, active, progress)
                        session.pop("emissions", None)
                        if not active():
                            return
                        progress("words")
                        result["words"] = align_words(doc["lines"], features(), duration, offset=result["offset"])
                        if traces and active():
                            from .mandarin_ctc import overlay

                            result["words"], result["matched"] = overlay(
                                doc["lines"], traces, result["words"], duration, result["offset"], bands=features()
                            )
                        # A temporary model failure must not turn lightweight
                        # fallback timings into a permanent enhanced result.
                        persist = bool(traces) or bool(session.get("completed")) or not self._enhanced(doc, settings)
                        if background and not persist:
                            return
                except ValueError:
                    if background:
                        return
                    result["words"] = []  # No usable signal. Keep the line timing.
            if active():
                self._remember(key, result, persist=persist)

    def _verify_lines(self, track, doc, traces, bands, result, settings, session, active, progress):
        """A version can have a plausible duration yet an entirely different vocal entrance."""
        from .mandarin_ctc import improves_alignment, timing_warning

        if not settings.get("autoAlignLyrics", True) or result.get("repaired"):
            return doc, traces
        lines = doc["lines"]
        warning = timing_warning(track, lines, traces, offset=result["offset"], bands=bands)
        if not warning:
            return doc, traces
        # A listener's manual shift or native word track must not be erased by
        # a guessed global clock. An untimed score already tried whole-song CTC.
        if not result["offset"] and not result.get("starts") and not any(r.get("words") for r in lines):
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
                bands = audio_features(track["path"], duration)
            except ValueError:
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
        key = _analysis_key(track, draft, 0, self._enhanced(draft, settings))
        persist = False
        try:
            bands = audio_features(track["path"], duration)
            overlay = align_words(rows, bands, duration)
            _, traces = self._recognize(track, draft, dict(settings, offset=0), active)
            if traces:
                from .mandarin_ctc import overlay as apply_traces

                overlay, _ = apply_traces(rows, traces, overlay, duration, bands=bands)
            persist = bool(traces) or not self._enhanced(draft, settings)
        except ValueError:
            overlay = [[] for _ in rows]
        if active():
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
            current = self.apply(track, doc, override, settings)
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
                return self._estimate(track, override, online, lines, audio_only=doc["synced"],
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
                force_words = request.get("forceWords") is True
                if force_words or outside:
                    times = {"starts": times, "forceWords": force_words, "keepOutside": outside}
            else:
                raise ValueError("未知的歌词对齐操作")
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(times, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)

    @staticmethod
    def _estimate(track, override, online, lines, *, audio_only=False, recognize=None, active=lambda: True, **options):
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
                    return {"starts": _starts(starts, len(lines), duration), "method": "mandarin"}
                except ValueError:
                    pass  # Discard an invalid cache record and run the local fallback.
            if not active():
                return {}
        try:
            times = align_audio(track["path"], lines, duration, **options)
            return {"starts": _starts(times, len(lines), duration), "method": "audio"}
        except ValueError as exc:
            # No discernible phrase boundaries is an expected result. Leave
            # the editor usable without producing a late error on track change.
            return {"method": "manual", "reason": str(exc)}
