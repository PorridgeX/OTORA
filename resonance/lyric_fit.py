"""Conservative timing evidence for automatic online versions only."""

from dataclasses import dataclass

import numpy as np

from .lyric_alignment import _FPS, _intro, _onsets
from .lyric_words import _tokens


@dataclass(frozen=True)
class TimingFit:
    coverage: float
    contrast: float
    outside: int
    count: int
    audible: bool = True

    @property
    def suspect(self):
        # Sparse cues, credits and a weak centre channel are not proof of a
        # wrong rendition. Look for repeated misses or impossible timestamps.
        return self.count >= 6 and (self.outside > 0 or
            (self.audible and self.count >= 12 and self.coverage < 0.39 and self.contrast < 0.025))

    def improves(self, old):
        return (not self.outside and self.count >= max(6, old.count * 0.5)
                and self.coverage >= 0.53 and self.contrast > 0.10
                and self.coverage >= old.coverage + (0.025 if old.outside else 0.12))


def timing_fit(lines, bands, duration):
    """Compare line starts with local vocal attacks and a time-shifted baseline."""
    prefix = _intro([line["text"] for line in lines])
    starts = np.array([line["start"] for line in lines[prefix:] if _tokens(line["text"])])
    outside = int((starts > duration + 0.5).sum())
    count = len(starts)
    if count < 6:
        return TimingFit(0, 0, outside, count)
    try:
        peaks, strength, _ = _onsets(bands)
    except ValueError:
        return TimingFit(0, 0, outside, count, audible=False)
    if len(peaks) < count // 2:
        return TimingFit(0, 0, outside, count, audible=False)
    # Sample the strongest nearby attack for each cue. A little lead time is
    # common in LRC. Use shifted copies so busy accompaniment alone cannot win.
    points = np.zeros(len(bands))
    points[peaks] = np.minimum(1, strength / max(0.15, np.percentile(strength, 78)))
    envelope = np.zeros_like(points)
    for shift in range(-10, 16):
        weight = np.exp(-0.5 * ((shift - 2) / 6.5) ** 2)
        if shift > 0:
            target, values = envelope[:-shift], points[shift:]
        elif shift < 0:
            target, values = envelope[-shift:], points[:shift]
        else:
            target, values = envelope, points
        np.maximum(target, weight * values, out=target)
    frames = np.rint(starts * _FPS).astype(int)
    shifts = np.r_[-6, 0, 6, 12, 18, -121:-17:8, 28:132:8]
    at = frames[None, :] + shifts[:, None]
    hits = np.where((at >= 0) & (at < len(points)), envelope[at.clip(0, len(points) - 1)], 0)
    scores = hits.mean(axis=1)
    best = float(scores[:5].max())
    return TimingFit(best, float(best - np.median(scores[5:])), outside, count)
