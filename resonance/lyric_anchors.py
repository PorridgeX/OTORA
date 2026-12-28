"""Transfer absolute timestamps from a transcript without changing the user's text."""

import math
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from itertools import pairwise
from statistics import median

# Bound both storage and the number of candidate pairs in repetitive transcripts.
_MAX_CHARS = 24_000
_MAX_PAIRS = 500_000


def _normalize(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum()
    )


def _timeline(reference: list[dict], duration: float) -> tuple[str, list[float]]:
    cues = []
    size = 0
    for row in reference:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            continue
        size += len(row["text"])
        if size > _MAX_CHARS * 4:
            return "", []
        try:
            start = float(row.get("start"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not 0 <= start < duration:
            continue
        try:
            end = float(row.get("end"))
        except (TypeError, ValueError, OverflowError):
            end = duration
        if text := _normalize(row["text"]):
            cues.append((start, end if end > start else duration, text))

    cues.sort(key=lambda cue: cue[0])
    transcript = "".join(text for _, _, text in cues)
    if len(transcript) > _MAX_CHARS or (len(cues) > 1 and cues[0][0] == cues[-1][0]):
        return "", []
    times = []
    for index, (start, end, text) in enumerate(cues):
        limit = cues[index + 1][0] if index + 1 < len(cues) else duration
        step = (min(end, limit) - start) / len(text)
        times.extend(start + step * i for i in range(len(text)))
    return transcript, times


def _correspondence(lines: list[str], target: str) -> list[int] | None:
    """Sparse longest common subsequence of character pairs.

    A pair is a stronger cue than an isolated letter. The shortest prefix of
    target that can hold each subsequence length is kept in tails. Processing
    each list backwards prevents reusing the same source position twice.
    """
    source = "".join(lines)
    if source == target:
        return list(range(len(source)))
    # A pair straddling two user lines could give a missing line false support
    # from its neighbours. Reference boundaries, on the other hand, are free.
    singles = {line for line in lines if len(line) == 1}
    positions = defaultdict(list)
    for j, char in enumerate(target):
        if j + 1 < len(target):
            positions[target[j : j + 2]].append(j)
        if char in singles:
            positions[char].append(j)
    tails, paths = [], []
    budget = _MAX_PAIRS
    offset = 0
    for line in lines:
        for local in range(1 if len(line) == 1 else len(line) - 1):
            pair = line[local : local + 2]
            candidates = positions.get(pair, ())
            budget -= len(candidates)
            if budget < 0:
                return None
            for j in reversed(candidates):
                k = bisect_left(tails, j)
                if k < len(tails) and tails[k] == j:
                    continue
                node = (offset + local, j, len(pair), paths[k - 1] if k else None)
                if k == len(tails):
                    tails.append(j)
                    paths.append(node)
                else:
                    tails[k], paths[k] = j, node
        offset += len(line)
    if not paths:
        return None
    result = [-1] * len(source)
    node = paths[-1]
    while node:
        i, j, width, node = node
        result[i] = j
        if width == 2 and result[i + 1] == -1:
            result[i + 1] = j + 1
    return result


def _anchor(
    line: str, positions: list[int], target: str, minimum: int
) -> tuple[int, int, int] | None:
    offsets = Counter(j - i for i, j in enumerate(positions) if j >= minimum)
    if not offsets:
        return None
    # Ignore stray matches in distant verses, allowing local insertions and
    # omissions. Infer a missing first syllable from the nearest reliable pair.
    center = offsets.most_common(1)[0][0]
    tolerance = max(1, len(line) // 4)
    hits = [
        (i, j)
        for i, j in enumerate(positions)
        if j >= minimum and abs(j - i - center) <= tolerance
    ]
    first, location = hits[0]
    start = max(minimum, location - first)
    exact = sum(a == b for a, b in zip(line, target[start : start + len(line)]))
    covered = max(len({j for _, j in hits}), exact)
    if covered < len(line) * 0.65 or (len(line) <= 3 and exact < len(line)):
        return None
    return start, covered, hits[-1][1] + 1


def _interpolate(
    anchors: list[tuple[int, float]], count: int, duration: float
) -> list[float]:
    # Reserve room for leading/trailing unmatched lines even at a zero-time cue.
    step = min(0.001, duration / (count + 1))
    points = []
    previous, left = -1, -step
    for index, time in anchors:
        time = min(
            max(time, left + (index - previous) * step),
            duration - (count - index) * step,
        )
        points.append((index, time))
        previous, left = index, time

    # Limit extrapolation into a long instrumental intro/outro.
    pace = median((b - a) / (j - i) for (i, a), (j, b) in pairwise(points))
    first, start = points[0]
    if first:
        points.insert(0, (0, max(0.0, start - pace * first)))
    last, end = points[-1]
    points.append((count, min(duration, end + pace * (count - last))))
    starts = []
    for (i, a), (j, b) in pairwise(points):
        starts.extend(a + (b - a) * ((k - i) / (j - i)) for k in range(i, j))
    return starts


def align_reference(
    lines: list[str], reference: list[dict], duration: float
) -> dict | None:
    """Return one start and text-match flag per input line, or None on low confidence."""
    if not lines or not reference or len(lines) > 4096 or len(reference) > _MAX_CHARS:
        return None
    if not math.isfinite(duration) or duration <= 0:
        return None
    if (
        not all(isinstance(s, str) for s in lines)
        or sum(map(len, lines)) > _MAX_CHARS * 4
    ):
        return None
    normalized = [_normalize(s) for s in lines]
    size = sum(map(len, normalized))
    if not size or size > _MAX_CHARS:
        return None
    target, times = _timeline(reference, duration)
    if not target:
        return None
    positions = _correspondence(normalized, target)
    if positions is None:
        return None

    anchors = []
    matched = [False] * len(lines)
    offset = coverage = minimum = 0
    for index, line in enumerate(normalized):
        anchor = _anchor(line, positions[offset : offset + len(line)], target, minimum)
        offset += len(line)
        if anchor is None:
            continue
        position, support, next_minimum = anchor
        if anchors and times[position] <= anchors[-1][1]:
            continue
        matched[index] = True
        anchors.append((index, times[position]))
        coverage += support
        minimum = next_minimum

    # A common chorus or a few generic words alone cannot establish a timeline.
    meaningful = sum(bool(s) for s in normalized)
    if len(anchors) < max(2, meaningful * 0.5) or coverage < max(
        size / 3, len(target) * 0.4
    ):
        return None
    starts = _interpolate(anchors, len(lines), duration)
    if not starts[-1] < duration or any(a >= b for a, b in pairwise(starts)):
        return None
    return {"starts": starts, "matched": matched}
