"""Local English word alignment. Run vocal isolation only near the selected lines."""

import json
import math
import unicodedata

import numpy as np

from . import mandarin_ctc as ctc
from .lyric_credits import credit_indices
from .lyric_words import _tokens
from .vocal_windows import vocal_windows

_STEP = .02
_ALPHABET = "_|abcdefghijklmnopqrstuvwxyz'"
_ID = {c: i for i, c in enumerate(_ALPHABET)}


class Traces(dict):
    """Mark word-indexed rows without changing the existing CJK trace format."""

    def __init__(self, primary, english):
        super().__init__(primary)
        self.update(english)
        self.english = frozenset(english)


def infer(files, path, duration, active, progress, windows, *, predict=None, isolate=None):
    if not 0 < duration <= 1200 or not active():
        return None
    model, dictionary, separator = files
    vocab = json.loads(dictionary.read_text(encoding="utf-8"))
    cols = [vocab["<pad>"], *(vocab[c.upper()] for c in _ALPHABET[1:])]
    session = None if predict else ctc._session(model)
    tolerance = max(.5, .02 * duration)
    scores = np.full((round((duration + tolerance) / _STEP) + 1, len(cols)), -24., np.float32)
    scores[:, 0] = 0
    written = 0
    for wave, count in vocal_windows(separator, path, active, windows=windows, isolate=isolate):
        if not active() or written + count > len(scores):
            return None
        if wave is not None and wave.var() > 1.e-10:
            # Normalize after isolating vocals. Drop the 1 s receptive-field context.
            x = (wave - wave.mean()) / np.sqrt(wave.var() + 1.e-7)
            raw = predict(x[None]) if predict else session.run(None, {"input_values": x[None]})[0]
            logits = raw[0, 50:50 + count]
            if logits.shape != (count, len(vocab)) or not np.isfinite(logits).all():
                return None
            logits = logits - logits.max(axis=1, keepdims=True)
            scores[written:written + count] = logits[:, cols] - np.log(np.exp(logits).sum(axis=1, keepdims=True))
        written += count
        progress(f"english:{min(99, round(written * _STEP * 100 / duration))}")
    if not written or not active() or abs(written * _STEP - duration) > tolerance:
        return None
    return scores[:written]


def _target(text):
    tokens = _tokens(text)
    if not 1 <= len(tokens) <= 64:
        return None
    words = []
    owners = []
    for i, token in enumerate(tokens):
        normal = unicodedata.normalize("NFKC", token).lower().replace("’", "'")
        word = "".join(c for c in normal if c in _ALPHABET[2:]).strip("'")
        if word:
            owners.append(i)
            words.append(word)
    if len(words) < .65 * len(tokens):
        return None
    return words, owners, len(tokens)


def _spans(rows, items, duration, offset, base):
    """Manual/LRC boundaries win. Untimed English verses share a search between CJK anchors."""
    if offset is not None:
        for i in items:
            start = rows[i]["start"] - offset
            end = min(duration, rows[i]["end"] - offset, start + 30)
            if i + 1 < len(rows):
                end = min(end, rows[i + 1]["start"] - offset)
            if max(0, start) < end:
                yield [i], max(0., start - .24), end
        return
    starts, primary = base
    if starts is None:
        yield list(items), 0., duration
        return
    left, group = 0., []
    for i in range(len(rows)):
        if i in items:
            group.append(i)
        elif i in primary:
            if group and left < starts[i]:
                yield group, left, starts[i]
            group = []
            left = max(starts[i], primary[i][0][-1]) + .10
    if group and left < duration:
        yield group, left, duration


def locate(scores, items, spans, rows, duration, offset, base, active):
    starts = list(base[0]) if base[0] else None
    traces = {}
    for group, start, end in spans:
        if not active():
            return base[0], {}
        a, b = round(start / _STEP), round(end / _STEP)
        words = [word for i in group for word in items[i][0]]
        ids = np.array([_ID[c] for c in "|".join(words)])
        region = scores[a:b]
        # Instrumental breaks belong between words. Otherwise a stray consonant
        # in an intro can pull just the first letter many seconds out of place.
        rest = None
        if offset is None:
            rest = np.zeros(len(ids), np.float32)
            rest[:-1] = .20 * ((ids[:-1] != _ID["|"]) & (ids[1:] != _ID["|"]))
        path = ctc.ordered_peaks(region, ids, .8 * region[:, 0], active, rest_cost=rest)
        if path is None:
            continue
        at, likelihood = path
        letters = ids != _ID["|"]
        # Word separators are frequent even in the wrong language. Demand
        # independent support for the actual letters before creating a clock.
        if offset is None and np.mean(likelihood[letters] > -1.) < .32:
            continue
        first = np.cumsum([0] + [len(w) + 1 for w in words[:-1]])
        times = (a + at[first]) * _STEP + .01 + (offset or 0)
        quality = 1.35 * np.add.reduceat(likelihood * letters, first) / list(map(len, words))
        pos = 0
        found = {}
        for i in group:
            part, owners, count = items[i]
            span = slice(pos, pos + len(part))
            found[i] = ctc.display_units(times[span], quality[span], owners, count)
            pos += len(part)
        if offset is None:
            anchors = ctc._line_starts(found)
            if not anchors:
                continue
            if starts is None:
                starts = ctc._fill(anchors, len(rows), duration)
                if not starts:
                    continue
            else:
                # A rejected English anchor must never shift a neighbouring
                # Chinese/Japanese line, or invert the order of two subtitles.
                candidate = starts.copy()
                for i, t in anchors.items():
                    candidate[i] = round(float(t), 3)
                if candidate[0] < 0 or candidate[-1] >= duration or (np.diff(candidate) < .02).any():
                    continue
                starts = candidate
        traces.update(found)
    return starts, ctc._calibrate(rows, traces) if offset is not None else traces


def _shift_rows(track, rows, traces):
    """Only weak, predominantly covered, all-English versions need global scores."""
    if (len(traces) < 10 or traces.keys() != traces.english
            or sum(ctc._credible(q) for _, q in traces.values()) > len(traces) * .25):
        return None
    skip = set(credit_indices(track, rows))
    sung = [i for i in range(len(rows)) if i not in skip]
    from .lyric_language import english_rows

    if len(traces) < len(sung) * .8 or not english_rows([r["text"] for r in rows]).issuperset(sung):
        return None
    return sung


def recover_shift(track, rows, traces, session, active):
    """Check independent agreement across the song before moving the clock."""
    saved = session.get("english_scores")
    sung = _shift_rows(track, rows, traces) if saved else None
    if not sung:
        return None
    duration = track["duration"]
    items = {i: _target(rows[i]["text"]) for i in sung if i in traces}
    if not items or not all(items.values()):
        return None
    _, candidate = locate(saved[1], items, [(list(items), 0., duration)], rows, duration,
                          None, (None, {}), active)
    deltas = [times[0] - rows[i]["start"] for i, (times, q) in candidate.items()
              if len(q) >= 2 and q[0] > -3.8 and ctc._credible(q)]
    if len(deltas) < .65 * len(sung):
        return None
    delta = float(np.median(deltas))
    if abs(delta) < .75 or np.sum(np.abs(np.asarray(deltas) - delta) < .5) < len(sung) * .6:
        return None
    # Preserve the opening credits. All later rows, including interleaved
    # credits, move together to keep the original order and intervals.
    starts = [round(row["start"] + (delta if i >= sung[0] else 0.), 3) for i, row in enumerate(rows)]
    if starts[0] < 0 or starts[-1] >= duration or (np.diff(starts) < .02).any():
        return None
    aligned = {i: (times, q) for i, (times, q) in candidate.items() if abs(times[0] - starts[i]) < .55}
    return starts, Traces({}, aligned)


def recognize(folder, key, pack, track, rows, english, offset, active, progress, base, *,
              session=None, check_shift=False, gpu=None):
    duration = track["duration"]
    if not 0 < duration <= 1200:
        return base
    skip = set(credit_indices(track, rows))
    items = {}
    for i in sorted(english - skip):
        if not rows[i].get("words") and (target := _target(rows[i]["text"])):
            items[i] = target
    if not active():
        return base
    spans = list(_spans(rows, items, duration, offset, base)) if items else []
    if not spans:
        if session is not None:
            session["completed"] = True
        return base
    file = folder / f"{key}.json"
    try:
        cached = ctc._restore(file, rows, duration, by_token=True)
        if cached is not None and cached[1].keys() <= items.keys():
            traces = Traces(base[1], cached[1])
            # A word-only pass stores local anchors, not model activations.
            # Rebuild scores only when a later line check really needs them.
            # Its final decision is persisted in the separate overlay cache.
            if not check_shift or not _shift_rows(track, rows, traces):
                if session is not None:
                    session["completed"] = True
                return cached[0], traces
    except (OSError, AttributeError, TypeError, ValueError, IndexError, OverflowError, RecursionError):
        pass
    windows = {j for _, start, end in spans for j in range(int(start // 5), math.ceil(end / 5))}
    # A repair pass might need the entire song, not just the original English windows.
    saved = session and session.get("english_scores")
    if saved and windows <= saved[0]:
        scores = saved[1]
    else:
        files = pack.files()
        if not files or not active():
            if session is not None:
                session["failed"] = True
            return base
        progress("english")
        missing = windows - saved[0] if saved else windows
        args = files, track["path"], duration, active, progress, missing
        scores = None
        if gpu:
            scores = gpu.try_infer(lambda predict, isolate: infer(*args, predict=predict, isolate=isolate),
                                   active, separator=files[2])
        if scores is None and active():
            if gpu and session is not None:
                session["gpu_fallback"] = True
            scores = infer(*args)
        if scores is None or not active():
            if session is not None:
                session["failed"] = True
            return base
        if saved:
            # Only run inference for the extra windows demanded by a repair pass.
            for i in saved[0]:
                span = slice(i * 250, (i + 1) * 250)
                scores[span] = saved[1][span]
            windows = windows | saved[0]
        if session is not None:
            session["english_scores"] = windows, scores
    starts, traces = locate(scores, items, spans, rows, duration, offset, base, active)
    if not active():
        return base
    if session is not None:
        session["completed"] = True
    if not (session and session.get("gpu_fallback")):
        ctc.save_traces(file, starts, traces)
    return starts, Traces(base[1], traces)
