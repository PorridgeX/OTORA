"""Mandarin inference and shared CTC timing, confidence checks and numeric cache."""

from __future__ import annotations

import json
import re
from contextlib import nullcontext
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile

import av
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .audio_source import open_audio
from .mandarin import readings

_RATE = 16000
_STEP = 0.04
_WINDOW = np.hanning(400).astype(np.float32) ** 0.85


def _filters():
    mel = np.log1p(np.arange(257) * (_RATE / 512 / 700))
    edges = np.linspace(np.log1p(20 / 700), np.log1p(7600 / 700), 82)
    weights = 1 - abs(mel[:, None] - edges[None, 1:-1]) / (edges[1] - edges[0])
    return np.maximum(weights, 0).astype(np.float32)


_MEL = _filters()


def _features(wave):
    # Kaldi fbank, 25 ms window, 10 ms frame shift, reflected boundaries.
    padded = np.pad(wave, (120, 200), mode="symmetric")
    frames = sliding_window_view(padded, 400)[::160]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 0.03
    spectrum = np.fft.rfft(frames * _WINDOW, n=512)
    power = spectrum.real ** 2 + spectrum.imag ** 2
    return np.log(np.maximum(power @ _MEL, 1.192093e-7)).astype(np.float32)


def audio_windows(path, active, *, hop):
    # A little context on both sides, bounded even for long FLAC files.
    with open_audio(path) as source, av.open(source, options={"protocol_whitelist": "pipe,fd"},
                                            metadata_errors="replace") as audio:
        stream = audio.streams.audio[0]
        stream.codec_context.thread_count = 1
        converter = av.AudioResampler(format="fltp", layout="mono", rate=_RATE, frame_size=_RATE, threads=1)
        wave = np.zeros(_RATE, dtype=np.float32)
        for frame in chain(audio.decode(stream), (None,)):
            for block in converter.resample(frame):
                if not active():
                    return
                wave = np.concatenate((wave, block.to_ndarray()[0]))
                if len(wave) >= 7 * _RATE:
                    yield wave[:7 * _RATE], 5 * _RATE // hop
                    wave = wave[5 * _RATE:].copy()
        while len(wave) > _RATE:
            count = min(5 * _RATE // hop, round((len(wave) - _RATE) / hop))
            if not count or not active():
                break
            yield np.pad(wave, (0, 7 * _RATE - len(wave))), count
            wave = wave[5 * _RATE:]


def _session(file):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(file), sess_options=options, providers=["CPUExecutionProvider"])


def infer(file, path, duration, active=lambda: True, progress=lambda _: None, *, sessions=None, predict=None):
    """Both providers use the same 7-second windows and 5-second center crop."""
    if not 0 < duration <= 1200 or not active():
        return None
    if predict is not None:
        return _scores(path, duration, active, progress, predict)
    with (sessions.acquire(file, _session, active) if sessions else nullcontext(_session(file))) as cpu:
        def run(x):
            return cpu.run(None, {"x": x, "x_lens": np.array([x.shape[1]], dtype=np.int64)})[0]

        return _scores(path, duration, active, progress, run) if active() else None


def _scores(path, duration, active, progress, predict):
    tolerance = max(0.5, 0.02 * duration)
    # Keep one bounded buffer. The full 1000-bin output is needed only
    # until the word anchors have been selected.
    scores = np.empty((round((duration + tolerance) / _STEP) + 1, 1000), np.float16)
    written = 0
    for wave, size in audio_windows(path, active, hop=640):
        if written + size > len(scores):
            return None
        x = _features(wave * 32768)
        probs = predict(x[None])
        part = probs[0, 25:25 + size]
        if not np.isfinite(part).all():
            return None
        scores[written:written + size] = part
        written += size
        progress(f"mandarin:{min(99, round(written * _STEP * 100 / duration))}")
    if not written or not active() or abs(written * _STEP - duration) > tolerance:
        return None
    return scores[:written]


def _byte(b):
    # Icefall's printable byte alphabet, restricted to 3-byte CJK characters.
    return chr(b + 161 + 2 * (b >= 145) + 2 * (b >= 156) + (b >= 164) + (b >= 217))


def _encode(ch, vocab):
    encoded = "▁" + "".join(_byte(b) for b in ch.encode("utf8"))
    ids = []
    while encoded:
        for n in range(len(encoded), 0, -1):
            if encoded[:n] in vocab:
                ids.append(vocab[encoded[:n]])
                encoded = encoded[n:]
                break
        else:
            return []
    return ids


_HAN = re.compile(r"[\u4e00-\u9fff]")
_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")


def _match_tokens(tokens, count, *, english=False):
    # Mandarin traces count Han only. Japanese traces already map readings
    # to every displayed unit, including an occasional foreign word.
    return len(tokens) == count and (english or all(_HAN.search(t) for t in tokens)
                                     or any(_KANA.search(t) for t in tokens))


def _homophones(vocab):
    # A singer may pronounce a different character with the same sound.
    # Do not apply this to partial bytes shared by unrelated characters.
    inverse = {_byte(b): b for b in range(128, 256)}
    chars = {}
    for piece, index in vocab.items():
        if len(piece) != 4 or piece[0] != "▁":
            continue
        raw = bytes(inverse[c] for c in piece[1:])
        ch = raw.decode("utf-8", errors="ignore")
        if _HAN.fullmatch(ch):
            chars[ch] = index
    groups = {}
    for index, sound in zip(chars.values(), readings(list(chars), context=False)):
        if sound:
            groups.setdefault(sound, []).append(index)
    return groups


def vocabulary(file):
    return {symbol: int(i) for symbol, i in
            (line.rsplit(" ", 1) for line in file.read_text(encoding="utf8").splitlines())}


def _trace(scores, chars, sounds, vocab, groups, *, active=lambda: True):
    """Select an ordered sequence of CTC spikes, ignoring instrumental gaps."""
    columns, boundaries, indices = {}, [], []
    alternatives, syllables = [], {}
    for ch, sound in zip(chars, sounds):
        encoded = _encode(ch, vocab)
        if not encoded:
            return None
        boundaries.append(len(indices))
        if len(encoded) > 1 and sound in groups:
            alternatives.append((len(indices), len(encoded), syllables.setdefault(sound, len(syllables))))
        # The same character may have multiple readings in one song.
        for index in encoded:
            key = index, sound if len(encoded) == 1 else ""
            indices.append(columns.setdefault(key, len(columns)))
    frames, count = len(scores), len(indices)
    if not count or len(chars) > frames or frames * count > 24_000_000:
        return None
    # Keep the real spelling as the preferred target. An alternative has to
    # be substantially clearer than it to change a character's time.
    indices = np.asarray(indices)
    emissions = scores[:, [k[0] for k in columns]].astype(np.float32, copy=False)
    for (index, sound), k in columns.items():
        if sound in groups:
            alt = np.max(scores[:, groups[sound]], axis=1).astype(np.float32)
            emissions[:, k] = np.maximum(emissions[:, k], alt - 1.35)
    if alternatives:
        # Rare and traditional characters may span several byte tokens.
        # A whole homophone can consume that character in one step, never
        # just a shared prefix or suffix of a different character.
        first, width, sound_ids = np.asarray(alternatives).T
        last = first + width - 1
        whole = np.empty((frames, len(syllables)), np.float32)
        for sound, k in syllables.items():
            whole[:, k] = np.max(scores[:, groups[sound]], axis=1).astype(np.float32) - 1.35
    # The model emits one narrow peak per token. Staying at the same
    # transcript position costs little even if the singer adds an ad-lib.
    # Only the backtrace needs a time dimension, one byte per decision.
    path = np.empty((frames, count), dtype=np.uint8)
    cost = np.full(count + 1, -np.inf, dtype=np.float32)
    cost[0] = 0
    blank = np.maximum(scores[:, 0].astype(np.float32), -2.0)
    for t in range(frames):
        if t % 256 == 0 and not active():
            return None
        advance = cost[:-1] + emissions[t, indices] - blank[t]
        path[t] = advance > cost[1:]
        if alternatives:
            other = cost[first] + whole[t, sound_ids] - blank[t]
            wins = (other > advance[last]) & (other > cost[last + 1])
            path[t, last[wins]] = width[wins]
            advance[last[wins]] = other[wins]
        np.maximum(cost[1:], advance, out=cost[1:])
    t, j = frames - 1, count - 1
    at = np.empty(count, dtype=int)
    while j >= 0:
        while t >= 0 and not path[t, j]:
            t -= 1
        if t < 0:
            return None
        span = int(path[t, j])
        at[j - span + 1:j + 1] = t
        j -= span
        t -= 1
    quality = np.add.reduceat(emissions[at, indices], boundaries) / np.diff([*boundaries, count])
    if alternatives:
        used = at[first] == at[last]
        quality[np.searchsorted(boundaries, first[used])] = whole[at[first[used]], sound_ids[used]]
    return at[boundaries], quality


def ordered_peaks(emissions, ids, blank, active, *, rest_cost=None):
    """Find a monotone path through CTC spikes, with an optional rest at every step."""
    frames, count = len(emissions), len(ids)
    if not count or count > frames or frames * count > 40_000_000:
        return None
    ids = np.asarray(ids)
    path = np.empty((frames, count), dtype=bool)
    cost = np.full(count + 1, -np.inf, dtype=np.float32)
    cost[0] = 0
    for t in range(frames):
        if t % 256 == 0 and not active():
            return None
        advance = cost[:-1] + emissions[t, ids] - blank[t]
        if rest_cost is not None:
            cost[1:] -= rest_cost
        path[t] = advance > cost[1:]
        np.maximum(cost[1:], advance, out=cost[1:])
    at = np.empty(count, dtype=int)
    t = frames - 1
    for j in reversed(range(count)):
        while t >= 0 and not path[t, j]:
            t -= 1
        if t < 0:
            return None
        at[j] = t
        t -= 1
    return at, emissions[at, ids]


def display_units(times, q, owners, count):
    # Adjacent vowels and inserted morae can share one short acoustic peak.
    # Give them enough time to highlight without moving later clear attacks.
    spacing = .06 * np.arange(len(times))
    times = np.maximum.accumulate(times - spacing) + spacing
    if len(owners) == count:
        return times, q
    # An unknown character between two readings can inherit their spacing,
    # never their confidence. Give edge cases a short, bounded duration.
    interpolated = np.interp(np.arange(count), owners, times)
    interpolated[:owners[0]] = times[0] - .12 * np.arange(owners[0], 0, -1)
    interpolated[owners[-1] + 1:] = times[-1] + .12 * np.arange(1, count - owners[-1])
    confidence = np.full(count, -6.)
    confidence[owners] = q
    return interpolated, confidence


def _credible(q):
    # A few uncertain syllables are normal in a mix. Don't force a timeline
    # for a whole section with no convincing match to the transcript.
    return np.mean(q) > -4.2 and (q > -3.8).sum() >= max(1, len(q) * 0.45)


def timing_warning(track, lines, traces, *, offset=0, bands=None):
    """Flag widespread cue mismatches, never grade individual lyrics or change their timing."""
    from .lyric_credits import credit_indices
    from .lyric_fit import timing_fit
    from .lyric_words import _tokens

    if len(traces) < 8:
        return None
    skip = set(credit_indices(track, lines))
    cues = []
    suspect = displaced = evidence = severe = anchors = 0
    for i, (times, q) in traces.items():
        row = lines[i]
        if i in skip or row.get("words") or len(q) < 4:
            continue
        tokens = _tokens(row["text"])
        if not _match_tokens(tokens, len(q), english=i in getattr(traces, "english", ())):
            continue
        # Traces and captions already share a clock. Only the independent
        # comparison against audio features needs the playback offset removed.
        start = row["start"]
        cues.append({"text": row["text"], "start": start - offset})
        strong = q > -3.8
        count = int(strong.sum())
        supported = count >= 2
        anchors += count
        # A clear two-syllable entrance still supports the supplied line,
        # even if a backing vocal obscures every word after it.
        severe += int(q.mean() < -6 and not strong[:2].all())
        credible = _credible(q)
        evidence += int(supported)
        # A late entrance with convincing syllables directly contradicts the
        # cue. In the other direction a constrained path can only squeeze
        # missed opening syllables into the left edge of the search window.
        shifted = abs(times[0] - start) > .6 and supported and (strong[0] or credible)
        # One or two uncertain initials are common even on a well-timed
        # pickup. Look for a whole missing prefix followed by clear anchors.
        clipped = times[1] < start + .16 and not strong[:3].any() and supported
        weak = not credible and (strong.mean() < .35 or q.mean() < -5.5)
        displaced += int(shifted or clipped)
        suspect += int(shifted or clipped or weak)

    checked = len(cues)
    if checked < 8 or suspect < checked * .55:
        return None
    # A difficult accent or dense mix alone is not a reason to ask for
    # manual timing. Require corroboration from the audio for weak paths.
    corroborated = False
    if bands is not None:
        fit = timing_fit(cues, bands, track["duration"])
        if not fit.audible:
            return None
        # A beat can line up with the wrong verse. Require near-total
        # disagreement over many cues and independent phonetic evidence.
        if suspect >= .85 * checked and severe >= .6 * checked and anchors >= max(6, .2 * checked):
            return {"checked": checked, "suspect": suspect}
        corroborated = fit.coverage < .5 or fit.contrast < .1
    if evidence < max(3, checked * .1) or (displaced < checked * .4 and not corroborated):
        return None
    return {"checked": checked, "suspect": suspect}


def improves_alignment(lines, original, starts, candidate, warning):
    """Require a clear gain in supported line starts before replacing an LRC."""
    def supported(trace, start):
        if trace is None:
            return False
        times, q = trace
        return (_credible(q) and abs(times[0] - start) <= .48
                and (q[:3] > -3.8).any() and (q > -3.8).sum() >= 2)

    # Compare the same rows, not just the subset that the new path could fit.
    # A repeated chorus alone cannot justify retiming the rest of the song.
    keys = [i for i, (_, q) in original.items() if len(q) >= 4]
    before = sum(bool(supported(original[i], lines[i]["start"])) for i in keys)
    after = sum(bool(supported(candidate.get(i), starts[i])) for i in keys)
    return (after >= max(len(keys), warning["checked"]) * .60
            and after - before >= max(3, len(keys) * .15))


def _line_starts(traces):
    anchors = {}
    for i, (times, q) in traces.items():
        if not _credible(q):
            continue
        first = times[0]
        if len(q) > 1 and q[0] < -4 and times[1] - first > 0.85:
            first = times[1] - 0.32
        anchors[i] = first
    if len(anchors) < len(traces) * 0.5 or not anchors:
        return None
    # A quiet opening line can be only partly audible. Extrapolate from
    # reliable characters instead of pinning it to the start of the intro.
    first = min(anchors)
    for i, (times, q) in reversed(list(traces.items())):
        if i >= first:
            continue
        good = np.flatnonzero(q >= -3.5)
        if len(good) >= 2:
            spacing = np.median(np.diff(times[good]) / np.diff(good))
            guess = times[good[0]] - good[0] * np.clip(spacing, 0.12, 0.65)
        else:
            guess = anchors[first] - len(times) * 0.36
        anchors[i] = max(i * 0.05, min(guess, anchors[first] - 0.1))
        first = i
    return anchors


def _fill(anchors, count, duration):
    # Credits and uncertain rows stay editable without pulling a confidently
    # matched chorus out of position. Never put a trailing credit past EOF.
    head, tail = min(anchors), max(anchors)
    if head:
        anchors[0] = 0.0
    if tail < count - 1:
        anchors[count - 1] = min(duration - 0.02, anchors[tail] + 4 * (count - tail - 1))
    indices = sorted(anchors)
    starts = np.interp(np.arange(count), indices, [anchors[i] for i in indices])
    starts = np.round(starts, 3)
    if starts[0] < 0 or starts[-1] >= duration or (np.diff(starts) < 0.02).any():
        return None
    return starts.tolist()


def _calibrate(lines, traces):
    """Estimate a small recording-wide latency from reliable *line starts* only."""
    deltas = [lines[i]["start"] - times[0] for i, (times, q) in traces.items()
              if len(times) >= 3 and q[0] > -3.8 and _credible(q)]
    if len(deltas) < 7:
        return traces
    # Ignore loose LRCs, pickups and versions with different arrangements.
    # Do not use individual word times or adjust the lines themselves.
    delta = float(np.median(deltas))
    if not 0.02 <= abs(delta) <= 0.16 or np.median(np.abs(np.asarray(deltas) - delta)) > 0.085:
        return traces
    return {i: (times + delta, q) for i, (times, q) in traces.items()}


def locate(scores, vocab, lines, duration, *, offset=None, skip=(), active=lambda: True):
    """Find phrase anchors globally, or respect every supplied time boundary."""
    if not active():
        return None, {}
    groups = _homophones(vocab)
    items = {}
    for index, row in enumerate(lines):
        if index in skip or row.get("words") or len(row["text"]) > 240:
            continue
        chars = _HAN.findall(row["text"])
        if 1 <= len(chars) <= 64:
            items[index] = chars
    traces = {}
    if not items or sum(map(len, items.values())) > 24000:
        return None, traces
    # These CTC spikes slightly precede the annotated syllable in this model.
    latency = 0.08
    if offset is None:
        chars = [ch for part in items.values() for ch in part]
        sounds = [sound for part in items.values() for sound in readings(part)]
        aligned = _trace(scores, chars, sounds, vocab, groups, active=active)
        if aligned is None or not _credible(aligned[1]):
            return None, {}
        pos = 0
        for index, part in items.items():
            span = slice(pos, pos + len(part))
            traces[index] = aligned[0][span] * _STEP + latency, aligned[1][span]
            pos += len(part)
        anchors = _line_starts(traces)
        starts = _fill(anchors, len(lines), duration) if anchors else None
        return (starts, traces) if starts else (None, {})
    for index, chars in items.items():
        if not active():
            return None, {}
        row = lines[index]
        start = row["start"] - offset
        end = min(duration, row["end"] - offset, start + min(24, len(chars) * 1.1 + 3))
        if index + 1 < len(lines):
            end = min(end, lines[index + 1]["start"] - offset)
        if not 0 <= max(0, start) < end or len(chars) < 2:
            continue
        a = max(0, round((start - 0.24) / _STEP))
        b = round(end / _STEP)
        aligned = _trace(scores[a:b], chars, readings(chars), vocab, groups, active=active)
        if aligned is not None:
            traces[index] = (a + aligned[0]) * _STEP + latency + offset, aligned[1]
    return None, _calibrate(lines, traces)


def recheck(gpu, pack, track, lines, traces, offset, active):
    """Give uncertain Mandarin cues a second context without relaxing the threshold."""
    if not active():
        return {}
    pending = []
    for i, (times, q) in traces.items():
        if (i in getattr(traces, "english", ()) or lines[i].get("words") or len(q) < 2
                or len(times) != len(q) or _credible(q)):
            continue
        chars = _HAN.findall(lines[i]["text"])
        start = lines[i]["start"] - offset
        end = min(track["duration"], lines[i]["end"] - offset)
        if i + 1 < len(lines):
            end = min(end, lines[i + 1]["start"] - offset)
        if len(chars) != len(q) or not 0 < end - start <= 6.4 or round((end - start) / _STEP) < len(q):
            continue
        # Reframe a whole phrase, leaving context on both sides. Keep the
        # 4-frame subsampling phase of the original 5 s tile at its onset.
        origin = 125 * int(start // 5) - 25
        begin = max(round((start - 1) / _STEP), int(np.ceil((end - 6.68) / _STEP)))
        begin = max(0, origin + 4 * round((begin - origin) / 4))
        pending.append((begin, i, start, end, chars))
    if not pending or not active():
        return {}
    files = pack.files()
    if not files:
        return {}
    vocab = vocabulary(files[1])
    groups = _homophones(vocab)
    pending.sort(reverse=True)

    def review(predict):
        # Only retain two adjacent windows. Decode forward up to the last
        # suspect line, and run the model solely on the requested windows.
        improved = {}
        windows = audio_windows(track["path"], active, hop=640)
        previous = None
        origin = -25
        for item in chain(windows, (None,)):
            if not active():
                return {}
            if previous is None:
                if item is None:
                    break
                previous = item[0]
                continue
            following = item[0] if item is not None else np.zeros_like(previous)
            while pending and pending[-1][0] < origin + 125:
                if not active():
                    return {}
                begin, i, start, end, chars = pending.pop()
                shift = (begin - origin) * 640
                wave = np.concatenate((previous[shift:], following[2 * _RATE:2 * _RATE + shift]))
                a = max(0, round((start - .24) / _STEP) - begin)
                b = round(end / _STEP) - begin
                scores = predict(_features(wave * 32768)[None])[0, a:b].astype(np.float16)
                candidate = _trace(scores, chars, readings(chars), vocab, groups, active=active)
                if candidate is None or not _credible(candidate[1]):
                    continue
                times, q = traces[i]
                updated = (candidate[0] + a + begin) * _STEP + .08 + offset
                diff = abs(updated - times)
                if (np.mean(candidate[1]) > np.mean(q) and np.median(diff) <= .080001
                        and np.max(diff) <= .240001):
                    improved[i] = updated, candidate[1]
            if not pending:
                break
            origin += 125
            previous = following
        return improved if active() else {}

    return gpu.try_infer(review, active, optional=True) or {}


def overlay(lines, traces, fallback, duration, offset=0, *, bands=None):
    """Keep confident attacks and infer releases independently of line changes."""
    from .lyric_words import _tokens, vowel_end

    result = list(fallback)
    matched = 0
    for i, (times, quality) in traces.items():
        row = lines[i]
        if row.get("words") or len(times) < 2 or not _credible(quality):
            continue
        tokens = _tokens(row["text"])
        if not _match_tokens(tokens, len(times), english=i in getattr(traces, "english", ())):
            continue
        start = max(row["start"], offset)
        end = min(row["end"], duration + offset)
        if i + 1 < len(lines):
            end = min(end, lines[i + 1]["start"])
        if start + len(tokens) * 0.06 > end or times[0] > start + 0.55:
            continue
        times = times.copy()
        if times[0] < start + 0.14 or quality[0] < -4.5:
            times[0] = start
        # A manual cue can land on the second syllable. Drop crowded opening
        # anchors rather than losing the rest of a well-aligned performance.
        strong = ((quality >= -4.5) & (times < end - 0.04)
                  & (times - times[0] >= .055 * np.arange(len(times))))
        strong[0] = True
        if strong.sum() < 2:
            continue
        anchors = np.flatnonzero(strong)
        intervals = np.diff(times[anchors]) / np.diff(anchors)
        if np.any(intervals < 0.055):
            continue
        local = intervals[intervals <= 1.0][-5:]
        pace = float(np.clip(np.median(local), .14, .72)) if len(local) else .38
        if not strong[-1]:
            # A low-confidence suffix must not be interpolated out to a
            # backing beat several seconds beyond the last reliable attack.
            last = anchors[-1]
            count = len(times) - 1 - last
            expected = times[last] + count * pace
            margin = max(.16, .55 * count * pace)
            tail = fallback[i][-1]["start"] if len(fallback[i]) == len(tokens) else None
            if tail is not None and abs(tail - expected) <= margin:
                times[-1] = tail
            elif count <= 3:
                if abs(times[-1] - expected) > margin:
                    times[-1] = min(expected, end - .08)
            else:
                continue
            if not times[last] + count * .06 < times[-1] < end - .04:
                continue
            anchors = np.append(anchors, len(times) - 1)
        times = np.interp(np.arange(len(times)), anchors, times[anchors])
        words = []
        for j, (token, a, b) in enumerate(zip(tokens, times, [*times[1:], end])):
            final = j == len(tokens) - 1
            long_gap = b - a > max(.78, 2.1 * pace)
            release = None
            if long_gap or (final and b - a > .45):
                limit = b if final else min(b, a + 3.6)
                release = vowel_end(bands, a - offset, limit - offset)
                if release is not None:
                    b = min(b, release + offset)
                elif long_gap:
                    b = min(b, a + max(.3, 1.35 * pace))
            # An approximate last word can end too soon on a held vowel.
            # Never re-clip a measured release to that fallback estimate.
            if not (final and release is not None) and j < len(fallback[i]):
                old = fallback[i][j]
                if abs(old["start"] - a) < 0.12 and a + 0.08 < old["end"] < b - 0.08:
                    b = old["end"]
            words.append(dict(text=token, start=float(a), end=float(b)))
        result[i] = words
        matched += 1
    return result, matched


def _restore(file, rows, duration, *, by_token=False):
    from .lyric_words import _tokens
    if file.stat().st_size > 512 * 1024:
        return None
    starts, saved = json.loads(file.read_text(encoding="ascii"))
    if starts is not None and (len(starts) != len(rows) or not 0 <= starts[0] <= starts[-1] < duration
                              or not np.all(np.diff(starts) >= 0.001)):
        return None
    traces = {}
    for key, value in saved.items():
        index = int(key)
        if not 0 <= index < len(rows):
            return None
        t, q = np.asarray(value, dtype=float)
        text = rows[index]["text"]
        count = len(_tokens(text)) if by_token else len(_HAN.findall(text))
        if not (t.ndim == 1 and 1 <= len(t) <= 64 and len(t) == count
                and np.isfinite(t).all() and np.isfinite(q).all() and (np.diff(t) > 0).all()):
            return None
        traces[index] = t, q
    return starts, traces


def recognize(folder, key, pack, track, rows, offset, active, progress, *, session=None,
              japanese=False, exclude=(), guides=None, gpu=None, sessions=None):
    """Cache just timings and confidence, never audio, text or model activations."""
    from .lyric_credits import credit_indices

    if japanese:
        from . import japanese_ctc

    file = folder / f"{key}.json"
    try:
        cached = _restore(file, rows, track["duration"], by_token=japanese)
        if cached is not None:
            if session is not None:
                session["completed"] = True
            return cached
    except (OSError, AttributeError, TypeError, ValueError, IndexError, OverflowError, RecursionError):
        pass
    # A bad line clock may need a second, unconstrained search. Both searches
    # use the same emissions. They live only for the current analysis.
    if session is not None and "emissions" in session:
        scores, vocab = session["emissions"]
    else:
        files = pack.files()
        if not files or not active():
            if session is not None:
                session["failed"] = True
            return None, {}
        progress("japanese" if japanese else "mandarin")
        if japanese:
            scores = japanese_ctc.acoustic_scores(files[0], track, active, progress, gpu=gpu, session=session)
        else:
            args = files[0], track["path"], track["duration"], active, progress
            scores = None
            if gpu:
                scores = gpu.try_infer(lambda predict: infer(*args, predict=predict), active)
                if scores is None and session is not None:
                    session["gpu_fallback"] = True
            if scores is None and active():
                scores = infer(*args, sessions=sessions)
        if scores is None or not active():
            if session is not None:
                session["failed"] = True
            return None, {}
        vocab = files[0].parent if japanese else vocabulary(files[1])
        if session is not None:
            session["emissions"] = scores, vocab
    skip = set(credit_indices(track, rows)).union(exclude)
    if japanese:
        starts, traces = japanese_ctc.locate(scores, vocab, rows, track["duration"], offset=offset,
                                             skip=skip, active=active)
        if guides and active():
            from .japanese_voice import review

            guesses = review(scores, vocab, rows, track["duration"], offset, starts, traces, skip, active)
            if guesses is not None and active():
                store, revision = guides
                store.save_auto(revision, guesses)
    else:
        starts, traces = locate(scores, vocab, rows, track["duration"], offset=offset, skip=skip, active=active)
    if active():
        if session is not None:
            session["completed"] = True
        if not (session and session.get("gpu_fallback")):
            save_traces(file, starts, traces)
    return starts, traces


def save_traces(file, starts, traces):
    folder = file.parent
    try:
        saved = {i: (t.round(4).tolist(), q.astype(float).round(3).tolist()) for i, (t, q) in traces.items()}
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=folder, delete=False) as handle:
            json.dump([starts, saved], handle, separators=(",", ":"), allow_nan=False)
        Path(handle.name).replace(file)
        entries = [f for f in folder.glob("*.json") if re.fullmatch(r"[0-9a-f]{64}\.json", f.name)]
        if len(entries) > 512:
            for old in sorted(entries, key=lambda f: f.stat().st_mtime)[:-512]:
                old.unlink(missing_ok=True)
    except OSError:
        pass  # A read-only or full disk must not discard this playback's timings.
