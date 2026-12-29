"""Conservative word cues from the centre-band frames used for line timing."""

from __future__ import annotations

import math
import re
import unicodedata

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .lyric_alignment import _FPS, _MAX_SECONDS, _intro
from .mandarin import is_mandarin, readings


def _tokens(text: str) -> list[str]:
    """Attach separators to their neighbours. Never normalize the displayed text."""
    if (len(text) > 240 or re.match(r"^.{1,12}[:：]", text.strip())
            or re.fullmatch(r"纯音乐(?:[，, ]*请欣赏)?|暂无(?:滚动)?歌词|instrumental", text.strip(), re.IGNORECASE)):
        return []
    starts = []
    in_word = False
    for i, ch in enumerate(text):
        if unicodedata.category(ch).startswith("M"):
            continue  # combining accents, variation selectors
        if ch in "'’" and in_word and text[i + 1:i + 2].isalpha():
            continue
        if not ch.isalnum():
            in_word = False
            continue
        # Keep alphabetic words and numbers intact. A smaller kana following
        # a full-sized kana modifies the syllable rather than adding an attack.
        word = ch.isdigit() or unicodedata.east_asian_width(ch) not in ("W", "F")
        if starts and ch in "ゃゅょぁぃぅぇぉャュョァィゥェォー":
            continue
        if not (in_word and word):
            starts.append(i if starts else 0)
        in_word = word
    return [text[i:j] for i, j in zip(starts, starts[1:] + [len(text)])]


def _attacks(bands: np.ndarray, level: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # Compare adjacent 80 ms windows. Positive spectral changes also find a
    # new vowel with no change in overall volume. A single click or a rapid
    # succession of unrelated notes has little sustained energy afterwards.
    width = 4
    windows = sliding_window_view(np.pad(bands, ((width, 0), (0, 0))), width, axis=0)
    mean = windows.mean(axis=-1)
    after = mean[width:]
    amplitude = np.linalg.norm(after, axis=1)
    flux = np.linalg.norm(np.maximum(after - mean[:-width], 0), axis=1)
    sustained = sliding_window_view(level, width).min(axis=1)
    strength = flux / (amplitude + 0.12) * np.minimum(sustained / 0.42, 1)
    # Wideband noise and busy accompaniment can have high positive flux.
    # Reject flat spectra and events that don't stand out from local changes.
    strength[after.sum(axis=1) > 3.8 * amplitude] = 0
    threshold = max(0.38, 1.85 * np.median(strength))
    nearby = sliding_window_view(np.pad(strength, 4), 9)
    peaks = np.flatnonzero((strength >= threshold) & (nearby.argmax(axis=1) == 4))
    return peaks, strength[peaks]


def _select(peaks, strengths, level, weights, pre_roll):
    """Match attacks in order, spending less of the text budget on rests."""
    count = len(weights)
    if len(peaks) * 4 < 3 * count or len(peaks) > count * 2 or np.mean(strengths) < 0.53:
        return []
    if len(peaks) == count:
        return peaks
    # Progress advances mostly during audible syllables, with a small cost
    # for a pause. No time is generated from a line's text alone.
    progress = np.r_[0, np.cumsum(0.08 + np.minimum(level, 1) ** 0.5)]
    if len(peaks) < count:
        # A legato pair may lack a clean second attack. Allow at most one
        # extra boundary between adjacent real anchors, never in the tail.
        missing = count - len(peaks)
        gaps = np.diff(progress[peaks])
        extra = []
        for index in np.argsort(-gaps):
            left, right = peaks[index:index + 2]
            if not 10 <= right - left <= 1.6 * _FPS:
                continue
            inside = np.arange(left + 5, right - 4)
            fraction = (progress[inside] - progress[left]) / gaps[index]
            # Prefer a nearby dip followed by sound to a sustained vowel.
            cost = abs(fraction - 0.5) - 0.18 * (level[inside + 2] - level[inside - 2])
            sustained = sliding_window_view(level[left + 5:right - 1], 4)
            cost[sustained.min(axis=1) < 0.14] = np.inf
            if cost.min() < 0.25:
                extra.append(inside[cost.argmin()])
                if len(extra) == missing:
                    return np.sort(np.r_[peaks, extra])
        return []

    if count <= 3:
        ranked = np.sort(strengths)
        if ranked[-count] < 1.25 * ranked[-count - 1]:
            return []  # Too short to infer a rhythm among competing attacks.
    # More attacks than words. Use a bounded shortest path to prefer strong
    # peaks and plausible spacing. Long vowels are allowed, especially last.
    positions = progress[peaks]
    expected = weights * (progress[-1] - positions[0]) / weights.sum()
    cost = (peaks - pre_roll) / (0.25 * _FPS) - 2 * strengths
    delta = positions[:, None] - positions
    parents = []
    for length in expected[:-1]:
        choices = cost + np.log(np.maximum(delta, 1e-6) / length) ** 2
        choices[delta <= 0] = np.inf
        parents.append(choices.argmin(axis=1))
        cost = choices.min(axis=1) - 2 * strengths
    cost += 0.4 * np.log((progress[-1] - positions) / expected[-1]) ** 2
    path = [cost.argmin()]
    for previous in reversed(parents):
        path.append(previous[path[-1]])
    return peaks[path[::-1]]


def _guided_starts(guide, peaks, strengths, pre_roll, length):
    """Snap a repeated phrase's rhythm to this performance, filling small gaps."""
    target = pre_roll + guide
    if not len(peaks) or target[-1] >= length or np.any(np.diff(target) < 5):
        return []
    # A peak can only compete for its nearest syllable. Boundaries without a
    # convincing local attack keep the guide time, not a random drum hit.
    edges = np.r_[pre_roll - 3, (target[1:] + target[:-1]) / 2, length]
    starts = np.rint(target).astype(int)
    matched = 0
    for i, centre in enumerate(target):
        radius = min(12, (edges[i + 1] - edges[i]) * 0.45)
        distance = abs(peaks - centre)
        eligible = (peaks >= edges[i]) & (peaks < edges[i + 1]) & (distance <= radius)
        if eligible.any():
            choice = np.argmax(np.where(eligible, strengths - 0.025 * distance, -np.inf))
            starts[i] = peaks[choice]
            matched += 1
        elif i == 0:
            return []
    if matched * 2 < len(starts) or starts[-1] + 4 > length or np.any(np.diff(starts) < 5):
        return []
    return starts


def vowel_end(bands, onset, limit):
    """Follow a vowel in centre-channel audio, returning None for an uncertain release."""
    if bands is None or onset < 0:
        return None
    first = round(onset * _FPS)
    before = max(0, first - 12)
    # Bound work even when the last lyric precedes a very long outro.
    window = bands[before:round(min(limit, onset + 24) * _FPS)]
    frames = window[first - before:]
    if len(frames) < 12:
        return None
    # A held note may fill the entire interval up to the next cue. In that
    # case only the short pre-roll shows what the backing sounded like.
    rank = len(window) // 12
    floor = np.partition(window, rank, axis=0)[rank]
    if first > before:
        floor = np.minimum(floor, window[:first - before].mean(axis=0))
    frames = np.maximum(frames - floor, 0)
    head = frames[:7].sum(axis=0)
    if len(frames) >= 20 and np.linalg.norm(head[16:]) > np.linalg.norm(head[:16]):
        frames = frames[7:]  # initial sibilant
        first += 7
    vowel = frames[2:10].mean(axis=0)
    strength = np.linalg.norm(vowel)
    if strength < 1e-5:
        return None

    # Compare adjacent 120 ms windows as well as the initial vowel. Vibrato
    # and a changing mouth shape can shift harmonics during the same note.
    # Retain an anchor to the original sound so a new instrument cannot
    # perpetually replace the reference during an interlude.
    energy = np.linalg.norm(frames, axis=1)
    shape = frames / np.maximum(energy[:, None], 1e-6)
    similarity = shape @ (vowel / strength)
    smooth = sliding_window_view(np.pad(frames, ((3, 2), (0, 0)), mode="edge"), 6, axis=0).mean(axis=-1)
    smooth /= np.maximum(np.linalg.norm(smooth, axis=1, keepdims=True), 1e-6)
    follows = np.zeros(len(frames), dtype=bool)
    follows[6:] = (smooth[6:] * smooth[:-6]).sum(axis=1) >= .72
    voiced = (energy > strength * .20) & ((similarity >= .62) | (follows & (similarity >= .34)))
    # Stop at the first persistent break. A later beat or echo must not
    # restart the sweep, while a short dip inside the note is harmless.
    gaps = np.flatnonzero(sliding_window_view(voiced, 10).sum(axis=1) <= 2)
    if not len(gaps):
        return min(limit, (first + len(frames)) / _FPS)
    until = int(gaps[0])
    if until < 4 or (until < 10 and np.median(energy[until:until + 10]) > strength * .3):
        return None
    return min(limit, (first + until + 2) / _FPS)


def _phrase_end(level, peaks, count):
    """Exclude a quieter backing track before assigning syllable boundaries."""
    if len(peaks) < 2 or len(level) < count * 5 + _FPS:
        return len(level)
    # A long instrumental tail can dominate a whole-line percentile. Use
    # several frames per syllable so a single drum hit can't set the scale.
    rank = 4 * count
    reference = np.partition(level, -rank)[-rank]
    if len(peaks) >= count:
        last = peaks[count - 1]
        # Preserve a soft last note with a real rise in volume. A spectral
        # shift exactly on a volume drop can be the backing taking over.
        onset = level[last:last + 8].max()
        if level[last - 1] < onset:
            reference = min(reference, onset)
    if reference <= 0:
        return len(level)
    # Require 80 ms of strong sound. Isolated clicks in the rest shouldn't
    # make a backing track look like a continuation of the sung phrase.
    prominent = np.flatnonzero(sliding_window_view(level, 4).min(axis=1) >= reference * 0.58) + 3
    if not len(prominent):
        return len(level)
    # A sustained drop after enough attacks marks the return to backing,
    # even when that backing contains fresh attacks. Keep internal breaths.
    stops = prominent[np.diff(np.r_[prominent, len(level)]) > _FPS] + 1
    for stop in stops:
        if level[stop:stop + 5].mean() > 0.7 * level[stop - 4:stop].mean():
            continue  # A gradually fading vowel is still part of the note.
        before = peaks.searchsorted(stop)
        if before >= count:
            return int(stop)
        # A legato phrase can have fewer attacks than syllables. Only trim
        # a trailing bed in that case, never a gap before another sung note.
        if before >= 2 and peaks[-1] <= stop and stop == prominent[-1] + 1 and stop >= count * 6:
            return int(stop)
    return len(level)


def _steady_backing(level, peaks, strengths, count):
    """A complete regular phrase followed by one extra, sustained attack."""
    if count < 3 or len(peaks) != count + 1 or strengths[:-1].min() < 0.6:
        return False
    steps = np.diff(peaks[:-1])
    pace = np.median(steps)
    tail = level[peaks[-1]:]
    if (len(tail) < max(1.6 * _FPS, 4 * pace) or peaks[-1] - peaks[-2] < 0.55 * pace
            or steps.min() < 0.6 * pace or steps.max() > 1.6 * pace):
        return False
    quiet, loud = np.percentile(tail, [10, 90])
    return quiet > 0.65 * loud


def _line(tokens: list[str], frames: np.ndarray, offset: int, start: float, end: float, guide=None) -> list[dict]:
    count = len(tokens)
    level = np.linalg.norm(frames, axis=1)
    scale = np.percentile(level, 92)
    if scale <= 1e-5:
        return []
    level = level / scale
    # A rest of over a second ends the phrase. Never stretch the last
    # syllable across an interlude or use an attack from the following verse.
    rests = np.flatnonzero(sliding_window_view(level, min(_FPS + 1, len(level))).max(axis=1) < 0.12)
    if rests.size:
        level = level[:rests[0]]
    if len(level) < count * 5:
        return []
    peaks, strengths = _attacks(frames[:len(level)] / scale, level)
    pre_roll = round(start * _FPS) - offset
    first = peaks.searchsorted(pre_roll - 3)
    peaks, strengths = peaks[first:], strengths[first:]
    stop = _phrase_end(level, peaks, count)
    # An equally loud backing note has no level drop. Require a distinct
    # extra attack, so a singer simply holding the last word keeps its time.
    if guide is None and stop == len(level) and _steady_backing(level, peaks, strengths, count):
        stop = peaks[-1]
    level = level[:stop]
    keep = peaks.searchsorted(stop)
    peaks, strengths = peaks[:keep], strengths[:keep]
    weights = np.minimum(3, np.sqrt([sum(ch.isalnum() for ch in token) for token in tokens]))
    starts = (_select(peaks, strengths, level, weights, pre_roll) if guide is None
              else _guided_starts(guide, peaks, strengths, pre_roll, len(level)))
    if not len(starts) or starts[0] - pre_roll > 0.45 * _FPS:
        return []
    result = []
    for token, weight, left, right in zip(tokens, weights, starts, [*starts[1:], len(level)]):
        # Trim breaths between words, preserving the actual length of a held
        # note. Reject implausible timing rather than slicing a note in two.
        activity = level[left:right]
        voiced = np.flatnonzero(activity > np.clip(0.33 * activity.max(), 0.14, 0.33))
        if len(voiced) < 4:
            return []
        begin = max(start, (offset + int(left)) / _FPS)
        finish = min(end, (offset + int(left + voiced[-1]) + 1) / _FPS)
        if voiced[-1] > _FPS * (2.6 + weight):
            if len(result) != count - 1:
                return []
            # A well-supported long final note needn't invalidate every word.
            release = vowel_end(frames, begin - offset / _FPS, finish - offset / _FPS)
            if release is None:
                return []
            finish = min(finish, release + offset / _FPS)
        if finish - begin < 0.07:
            return []
        result.append({"text": token, "start": begin, "end": finish})
    return result


def _soft_line(tokens, frames, start, end, seconds_per_unit):
    """Last resort for legato or rapid singing: interpolate in active sound time."""
    weights = np.minimum(3, np.sqrt([sum(ch.isalnum() for ch in t) for t in tokens]))
    weights[-1] *= 1.25
    # The next cue can be far away, particularly at a chorus or the very end.
    limit = min(22, max(2, weights.sum() * seconds_per_unit * 1.6))
    budget = round(_FPS * limit)
    # Look past the interpolation budget to detect a rest that starts just
    # inside it. Otherwise short phrases still spread out to the whole budget.
    frames = frames[:budget + _FPS]
    level = np.linalg.norm(frames, axis=1)
    reference = np.percentile(level[:budget], 90)
    if reference < 1e-5 or len(level) < 4 * len(tokens):
        return []
    active = level > reference * 0.15
    strength = np.minimum(level / reference, 1)
    peaks, attacks = _attacks(frames / reference, strength)
    if len(peaks) < 2:
        return []
    active[min(budget, _phrase_end(level, peaks, len(tokens))):] = False
    if active.sum() < 2.5 * len(tokens):
        return []
    if np.median(frames[active].sum(axis=1) / level[active]) > 4.2:
        return []
    # A sliding window gives more time to changing sounds than to quiet
    # accompaniment. Held vowels keep filling, breaths get almost no weight.
    sounding = np.flatnonzero(active)
    left, right = sounding[0], sounding[-1] + 1
    if left > _FPS * 1.3:
        return []
    gaps = np.flatnonzero(np.diff(sounding) > 0.95 * _FPS)
    if len(gaps):
        right = sounding[gaps[0]] + 1
    if right - left < 4 * len(tokens) or (peaks < right).sum() < 2:
        return []
    energy = np.where(active, 0.55 + 0.45 * strength, 0.03)
    energy[peaks] += 2 * attacks
    clock = np.cumsum(energy[left:right])
    edges = left + np.searchsorted(clock, clock[-1] * np.cumsum(weights[:-1]) / weights.sum())
    bounds = [left]
    for i, edge in enumerate(edges):
        lower = bounds[-1] + 4
        upper = right - 4 * (len(tokens) - i - 1)
        near = (peaks >= lower) & (peaks <= upper) & (abs(peaks - edge) <= 7)
        if near.any():
            edge = peaks[near][np.argmax(attacks[near] - 0.09 * abs(peaks[near] - edge))]
        bounds.append(max(lower, min(upper, edge)))
    bounds.append(right)
    result = []
    for token, a, b in zip(tokens, bounds, bounds[1:]):
        span = np.flatnonzero(active[a:b])
        if not len(span):
            return []
        first = a + int(span[0])
        last = min(b, a + int(span[-1]) + 1)
        if last - first < 3:
            first, last = a, b
        result.append({"text": token, "start": start + float(first) / _FPS,
                       "end": min(end, start + float(last) / _FPS)})
    return result


def _consonants(words, bands, start):
    """Recover unvoiced initials that precede a much louder vowel.

    Look for a short noisy high band leading into the vowel. Do not drag
    the cursor backwards through a voiced note or into a preceding phrase.
    """
    sounds = readings([w["text"] for w in words])
    for i, (word, sound) in enumerate(zip(words, sounds)):
        if not sound.startswith(("s", "sh", "z", "c", "x", "j", "q", "f", "h")):
            continue
        # Sibilants may have a longer lead than a short stop release.
        right = round(word["start"] * _FPS)
        lower = max(start, words[i - 1]["start"] + 0.09 if i else start)
        left = max(math.ceil(lower * _FPS), right - (7 if sound[0] in "sxf" else 5))
        if right - left < 2 or right + 3 > len(bands):
            continue
        head = bands[left:right]
        vowel = np.linalg.norm(bands[right:right + 3, :16], axis=1).max()
        high = np.linalg.norm(head[:, 16:], axis=1)
        low = np.linalg.norm(head[:, :16], axis=1)
        # A tonal instrument in one high bin is not a consonant.
        hiss = ((high > 0.045 * vowel) & (high > 1.45 * low) &
                (high < 0.95 * vowel) & (head[:, 16:].sum(axis=1) > high * 1.75))
        if not hiss[-1]:
            continue
        length = len(hiss) - (np.flatnonzero(~hiss)[-1] + 1 if not hiss.all() else 0)
        if length >= 2:
            word["start"] = float(right - length) / _FPS
            if i:
                words[i - 1]["end"] = min(words[i - 1]["end"], word["start"])


def align_words(lines: list[dict], bands: np.ndarray, duration: float, *, offset=0,
                active=lambda: True) -> list[list[dict]]:
    """Return one overlay per cue. An empty overlay leaves the source cue intact."""
    if (not active() or not 0 < duration <= _MAX_SECONDS or len(lines) > 2000 or bands.ndim != 2
            or not 0 < len(bands) <= _MAX_SECONDS * _FPS or bands.shape[1] != 32
            or not np.isfinite(bands).all()):
        return [[] for _ in lines]
    adjusted = lines
    if offset:
        # The playback clock adds the user's offset. Sample the corresponding
        # real audio interval, then return timestamps in the original timebase.
        adjusted = [dict(row, start=max(0, row["start"] - offset), end=row["end"] - offset)
                    for row in lines]
    result = _estimate_words(adjusted, bands, duration, active)
    if result is None:
        return [[] for _ in lines]
    if offset:
        for row, words in zip(lines, result):
            for word in words:
                word["start"] = max(row["start"], word["start"] + offset)
                word["end"] = min(row["end"], word["end"] + offset)
    # Repeated-phrase guides and soft interpolation have a time budget.
    # Extend only the last token when the recording supports a longer note.
    # Enhanced LRC can also supply a last onset without an explicit end.
    for i, row in enumerate(lines):
        if i % 16 == 0 and not active():
            return [[] for _ in lines]
        words = row.get("words") if row.get("inferredWordEnd") else result[i]
        if not words:
            continue
        last = words[-1]
        limit = min(row["end"], duration + offset)
        if i + 1 < len(lines):
            limit = min(limit, lines[i + 1]["start"])
        if limit - last["end"] < .12 or limit - last["start"] < .5:
            continue
        release = vowel_end(bands, last["start"] - offset, limit - offset)
        if release is not None and release + offset > last["end"] + .1:
            result[i] = [*words[:-1], dict(last, end=min(limit, release + offset))]
    return result


def _estimate_words(lines, bands, duration, active):
    result = [[] for _ in lines]
    # A title followed by a credit block is not a sung phrase.
    prefix = _intro([line["text"] for line in lines])
    if all(line.get("words") for line in lines[prefix:]):
        return result
    # Subtract sustained backing per frequency, without changing shared frames.
    floor = np.percentile(bands, 1, axis=0).astype(np.float32)
    rhythms = {}
    repeated = {}
    pending = []
    for index, line in enumerate(lines[prefix:], prefix):
        if index % 8 == 0 and not active():
            return None
        if line.get("words"):
            continue
        start, end = line["start"], line["end"]
        if not 0 <= start < end or not math.isfinite(end):
            continue
        if index + 1 < len(lines):
            end = min(end, lines[index + 1]["start"])
        end = min(end, duration)
        tokens = _tokens(line["text"])
        if not 2 <= len(tokens) <= 64 or end - start < len(tokens) * 0.08:
            continue
        # Retain a little pre-roll so the line timestamp itself cannot create
        # a false onset in the middle of continuous sound. Bound long outros.
        offset = max(0, round(start * _FPS) - 9)
        stop = min(round(end * _FPS), offset + 24 * _FPS)
        frames = np.maximum(bands[offset:stop] - floor, 0)
        if len(frames) >= 4 * len(tokens):
            words = result[index] = _line(tokens, frames, offset, start, end)
            if len(tokens) < 3:
                continue
            if words:
                # Use the sung duration, never the dead time up to the next cue.
                rhythm = [word["start"] - start for word in words] + [words[-1]["end"] - start]
                rhythms.setdefault(len(tokens), []).append(rhythm)
                repeated.setdefault(line["text"], []).append(rhythm)
            else:
                pending.append((index, tokens, offset, start, end))

    # Fallbacks cannot themselves seed another estimate. Repeated lyrics take
    # precedence over matching metre, even if the clearer chorus comes later.
    typical = {n: np.median(group, axis=0) for n, group in rhythms.items() if len(group) >= 2}
    rates = [seq[-1] / n for n, group in rhythms.items() for seq in group]
    pace = float(np.clip(np.median(rates), 0.23, 0.7)) if rates else 0.4
    repeats = {text: np.median(repeated[text], axis=0) for text in
               {lines[i]["text"] for i, *_ in pending} if text in repeated}
    for index, tokens, offset, start, end in pending:
        if not active():
            return None
        pattern = repeats.get(lines[index]["text"], typical.get(len(tokens)))
        if pattern is not None and pattern[-1] <= end - start + 0.4:
            # Allow a held final syllable, but don't include a long interlude.
            stop = min(end, start + pattern[-1] + 0.45)
            frames = np.maximum(bands[offset:round(stop * _FPS)] - floor, 0)
            if len(frames) >= 5 * len(tokens):
                result[index] = _line(tokens, frames, offset, start, stop, pattern[:-1] * _FPS)
        if not result[index] and len(lines) >= 3:
            frames = np.maximum(bands[round(start * _FPS):round(end * _FPS)] - floor, 0)
            result[index] = _soft_line(tokens, frames, start, end, pace)
    if is_mandarin([line["text"] for line in lines]):
        for line, words in zip(lines, result):
            if words:
                _consonants(words, bands, line["start"])
    return result
