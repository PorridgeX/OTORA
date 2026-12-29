"""Compare alternative readings with the existing Japanese acoustic emissions."""

import numpy as np

from . import japanese_ctc as ja
from . import mandarin_ctc as ctc
from .japanese_text import open_dictionary, phonemes, pronunciation_options


def _match(region, phones, active):
    ids = [ja._ID[p] for p, _ in phones]
    path = ja._trace(region, ids, active)
    if path is None:
        return None
    at, q = path
    # Score complete paths. Keeping the neighbouring phones in the comparison
    # prevents an alternative from borrowing the next word's consonant.
    score = (q - np.maximum(-2., region[at, 0]) + .65).sum()
    return float(score), at, q


def _select(text, lexicon, region, options, active):
    original = phonemes(text, lexicon)
    best = _match(region, original, active)
    if best is None or np.mean(best[2] > -1.5) < .32:
        return {}, {}
    chosen, changes = {}, {}
    for span, variants in options.items():
        # The text is the prior. A tie, a weak vowel or an indistinct
        # consonant by itself is not enough to override the dictionary.
        start, end = span
        alternate = []
        for index, pair in enumerate(variants[1:], 1):
            if not active():
                return {}, {}
            phones = phonemes(text, lexicon, {**changes, span: pair})
            match = _match(region, phones, active)
            if match is None:
                continue
            indices = [i for i, (_, pos) in enumerate(phones) if start <= pos < end]
            if len(indices) < 2:
                continue
            score, at, q = match
            heard = q[indices]
            strong = heard > -1.5
            # A short word stretched across an instrumental gap is spurious.
            if (strong.sum() < max(2, .6 * len(indices)) or np.mean(heard) < -2.25
                    or np.max(np.diff(at[indices])) > 36):
                continue
            alternate.append((score, index, match))
        if not alternate:
            continue
        alternate.sort(reverse=True)
        score, index, winner = alternate[0]
        if score - best[0] < 4.5 or len(alternate) > 1 and score - alternate[1][0] < 2.5:
            continue
        best = winner
        chosen[span] = index
        changes[span] = variants[index]
    return chosen, changes


def review(scores, directory, rows, duration, offset, starts, traces, skip, active):
    """Keep native times. Refine estimated timings only inside accepted line boundaries."""
    if offset is None and not starts:
        return None
    offset = offset or 0.
    guesses = {}
    with open_dictionary(directory) as lexicon:
        for i, row in enumerate(rows):
            if not active():
                return None
            if i in skip:
                continue
            text = row["text"]
            candidates = pronunciation_options(text, lexicon)
            if not candidates or len(candidates) > 24:
                continue
            start = (starts[i] if starts else row["start"]) - offset
            end = duration if starts else min(duration, row["end"] - offset)
            if i + 1 < len(rows):
                end = min(end, (starts[i + 1] if starts else rows[i + 1]["start"]) - offset)
            if not max(0., start) < end:
                continue
            a = max(0, round((start - .20) / ja._STEP))
            b = round(min(end, start + 30) / ja._STEP)
            region = scores[a:b]
            selected, changes = _select(text, lexicon, region, candidates, active)
            if not selected:
                continue
            guesses[i] = selected
            if i not in traces or row.get("words"):
                continue
            target = ja._targets(text, lexicon, changes)
            if target and (path := ja._trace(region, target[0], active)) is not None:
                refined = ja._units(target, *path, a * ja._STEP + .0125 + offset)
                if ctc._credible(refined[1]):
                    traces[i] = refined
    return guesses if active() else None
