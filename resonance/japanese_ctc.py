"""Offline timing from Japanese HuBERT phoneme peaks, never free transcription."""

from __future__ import annotations

import numpy as np

from . import mandarin_ctc as ctc
from .japanese_text import open_dictionary, phonemes
from .lyric_words import _tokens

_STEP = 0.02
# prj-beatrice/japanese-hubert-base-phoneme-ctc, vocab.json at 1ec4eb3.
_PHONES = ("PAD", "UNK", "SOS", "EOS", "a", "i", "u", "e", "o", "I", "U", "k", "g", "s", "z", "t", "d",
           "n", "h", "b", "p", "m", "y", "r", "w", "f", "j", "v", "N", "cl", "sh", "ch", "ts", "ky",
           "gy", "hy", "by", "py", "my", "ny", "ry", "fy", "dy", "kw", "gw", "pau", "sil")
_ID = {symbol: i for i, symbol in enumerate(_PHONES)}


def acoustic_scores(file, track, active, progress=lambda _: None, *, gpu=None, session=None):
    args = file, track["path"], track["duration"], active, progress
    if gpu:
        scores = gpu.try_infer(lambda predict, _: infer(*args, predict=predict), active)
        if scores is not None:
            return scores
        if session is not None:
            session["gpu_fallback"] = True
    return infer(*args) if active() else None


def infer(file, path, duration, active=lambda: True, progress=lambda _: None, *, predict=None, windows=None):
    """16 kHz mono, original amplitude. Discard one second of context on each side."""
    if not 0 < duration <= 1200 or not active():
        return None
    session = None if predict else ctc._session(file)
    tolerance = max(.5, .02 * duration)
    scores = np.empty((round((duration + tolerance) / _STEP) + 1, len(_ID)), np.float32)
    written = 0
    for index, (wave, count) in enumerate(ctc.audio_windows(path, active, hop=320)):
        if written + count > len(scores):
            return None
        if windows is not None and index not in windows:
            scores[written:written + count] = 0
            written += count
            continue
        raw = predict(wave[None]) if predict else session.run(["logits"], {"input_values": wave[None]})[0]
        logits = raw[0, 50:50 + count]
        if logits.shape != (count, len(_ID)) or not np.isfinite(logits).all():
            return None
        logits = logits - logits.max(axis=1, keepdims=True)
        scores[written:written + count] = logits - np.log(np.exp(logits).sum(axis=1, keepdims=True))
        written += count
        progress(f"japanese:{min(99, round(written * _STEP * 100 / duration))}")
    if not written or not active() or abs(written * _STEP - duration) > tolerance:
        return None
    return scores[:written]


def _targets(text, lexicon, overrides=None):
    """Map phones back to display units, including compound kanji and small kana."""
    tokens = _tokens(text)
    if not 1 <= len(tokens) <= 64:
        return None
    phones = phonemes(text, lexicon, overrides)
    if not phones:
        return None
    stops = np.cumsum(list(map(len, tokens)))
    owners = np.searchsorted(stops, [p for _, p in phones], side="right")
    unique, first = np.unique(owners, return_index=True)
    # Don't spread a handful of Japanese syllables across an English verse.
    if len(unique) < .65 * len(tokens) or unique[0] > 1:
        return None
    return [_ID[phone] for phone, _ in phones], first, unique, len(tokens)


def _trace(scores, ids, active):
    """Ordered CTC peaks. Allow rests of arbitrary length between phone attacks."""
    # The same vowel may devoice in speech but stay voiced in singing.
    emissions = scores.copy()
    for vowel in ("i", "u"):
        emissions[:, _ID[vowel]] = np.maximum(scores[:, _ID[vowel]], scores[:, _ID[vowel.upper()]])
    blank = np.maximum(scores[:, 0], -2.)
    return ctc.ordered_peaks(emissions, ids, blank, active)


def _units(target, at, quality, origin):
    ids, first, owners, count = target
    # A match by chance is much easier with a small phone inventory than
    # with the Mandarin model's 1,000 symbols. Be stricter before sharing
    # its confidence gate, interpolation and cue repair.
    q = 1.45 * np.add.reduceat(quality, first) / np.diff([*first, len(ids)])
    times = at[first] * _STEP + origin
    return ctc.display_units(times, q, owners, count)


def _supports_score(ids, at, quality):
    # In a long recording, isolated vowels can match even a completely
    # different song. Look for consonant + vowel pairs heard together
    # within one mora. N and cl are independent morae, not initial sounds.
    good = quality > -1.
    if good.mean() < .30:
        return False
    phones = np.asarray(ids)
    initials = (phones >= _ID["k"]) & (phones != _ID["N"]) & (phones != _ID["cl"])
    pairs = initials[:-1] & (phones[1:] <= _ID["o"])
    if pairs.sum() < 8:
        return good.mean() >= .5
    close = np.diff(at)[pairs] <= 10
    heard = (good[:-1] & good[1:])[pairs] & close
    return heard.mean() >= .34 or (close.mean() >= .95 and heard.mean() >= .24)


def locate(scores, dictionary, lines, duration, *, offset=None, skip=(), active=lambda: True):
    """Follow the whole score for plain text, or work inside each existing cue."""
    items = {}
    with open_dictionary(dictionary) as lexicon:
        for i, row in enumerate(lines):
            if i in skip or row.get("words"):
                continue
            if not active():
                return None, {}
            target = _targets(row["text"], lexicon)
            if target:
                items[i] = target
    traces = {}
    if not items or sum(len(item[0]) for item in items.values()) > 48_000:
        return None, {}
    if offset is None:
        ids = [phone for item in items.values() for phone in item[0]]
        aligned = _trace(scores, ids, active)
        if aligned is None or not _supports_score(ids, *aligned):
            return None, {}
        pos = 0
        for i, target in items.items():
            end = pos + len(target[0])
            traces[i] = _units(target, aligned[0][pos:end], aligned[1][pos:end], .0125)
            pos = end
        anchors = ctc._line_starts(traces)
        starts = ctc._fill(anchors, len(lines), duration) if anchors else None
        return (starts, traces) if starts else (None, {})
    for i, target in items.items():
        if not active():
            return None, {}
        start = lines[i]["start"] - offset
        end = min(duration, lines[i]["end"] - offset, start + 30)
        if i + 1 < len(lines):
            end = min(end, lines[i + 1]["start"] - offset)
        if not 0 <= max(start, 0) < end:
            continue
        a = max(0, round((start - .24) / _STEP))
        b = round(end / _STEP)
        aligned = _trace(scores[a:b], target[0], active)
        if aligned is not None:
            traces[i] = _units(target, *aligned, a * _STEP + .0125 + offset)
    return None, ctc._calibrate(lines, traces)


def recover_missing(pack, track, lines, traces, words, offset, bands, active):
    """Recheck only credible Japanese cues that ended up with no word timing."""
    targets = {i for i, (times, quality) in traces.items()
               if not words[i] and not lines[i].get("words") and i not in getattr(traces, "english", ())
               and len(times) >= 2 and ctc._credible(quality)}
    if not targets or not active():
        return words, 0
    duration = track["duration"]
    windows = set()
    for i in targets:
        start = lines[i]["start"] - offset
        end = min(duration, lines[i]["end"] - offset, start + 30)
        if i + 1 < len(lines):
            end = min(end, lines[i + 1]["start"] - offset)
        windows.update(range(max(0, int((start - .24) // 5)), int(np.ceil(end / 5))))
    files = pack.files()
    if not files or not windows or not active():
        return words, 0
    scores = infer(files[0], track["path"], duration, active, windows=windows)
    if scores is None or not active():
        return words, 0
    _, retry = locate(scores, files[0].parent, lines, duration, offset=offset,
                      skip=set(range(len(lines))) - targets, active=active)
    return ctc.overlay(lines, retry, words, duration, offset, bands=bands)
