"""Conservative, offline transition planning. Run off the playback thread."""

from dataclasses import dataclass
from itertools import chain
import math
from pathlib import Path
import time

import av
import numpy as np

from .audio_source import open_audio
from .lyric_beats import estimate_bpm

_RATE, _FPS, _SPAN = 8000, 50, 12
_HOP = _RATE // _FPS


@dataclass(frozen=True)
class MixPlan:
    start: float  # Absolute seconds on the outgoing song's clock.
    length: float
    skip: float = 0.0  # Leading silence on the incoming song.
    gain_db: float = 0.0  # Incoming level adjustment, tapered out by the engine.


def _decode(track, tail, active):
    """Read a bounded stereo excerpt and reject imprecise/incomplete seeks."""
    path = Path(track["path"])
    if not path.is_file():
        return None
    with (
        open_audio(path, cancelled=lambda: not active()) as source,
        av.open(source, options={"protocol_whitelist": "pipe,fd"}, metadata_errors="replace") as audio,
    ):
        if getattr(source, "progressive", False) or not audio.streams.audio:
            return None
        stream = audio.streams.audio[0]
        stream.codec_context.thread_count = 1
        if stream.duration and abs(float(stream.duration * stream.time_base) - track["duration"]) > .2:
            return None
        if tail:
            origin = stream.start_time or 0
            audio.seek(origin + int((track["duration"] - _SPAN - .5) / stream.time_base), stream=stream)
        converter = av.AudioResampler(format="fltp", layout="stereo", rate=_RATE, threads=1)
        chunks, count = [], 0
        for frame in chain(audio.decode(stream), (None,)):
            if not active():
                return None
            for block in converter.resample(frame):
                count += block.samples
                chunks.append(block.to_ndarray())
            if count >= _SPAN * _RATE and not tail:
                break
            if count > (_SPAN + 4) * _RATE:
                return None
    if count < _SPAN * _RATE:
        return None
    pcm = np.concatenate(chunks, axis=1)
    return pcm[:, -_SPAN * _RATE:] if tail else pcm[:, :_SPAN * _RATE]


def _vocals(track, tail, pcm, rms):
    """Bound the instrumental intro/outro. Never fetch lyrics or run a model."""
    doc = track.get("_mixLyrics") or {}
    offset = track.get("_mixOffset") or 0
    credits = set(doc.get("creditLines", ()))
    if doc.get("synced"):
        lines = [r for i, r in enumerate(doc["lines"]) if i not in credits]
        if lines:
            if not tail:
                return lines[0]["start"] - offset - .35
            row = lines[-1]
            words = row.get("words") or row.get("estimatedWords")
            # Many LRCs hold the last line on screen all the way to EOF.
            end = words[-1]["end"] if words else min(row["end"], row["start"] + 8)
            return track["duration"] - (end - offset) - .5

    # Without timestamps, avoid coincident centre-heavy, sustained harmonic
    # sounds in the vocal range. Percussive attacks alone are not singing.
    frames = pcm.reshape(2, -1, 2 * _HOP)
    left, right = np.fft.rfft(frames * np.hanning(2 * _HOP), axis=-1)
    mid, side = np.abs(left + right), np.abs(left - right)
    power = np.square(mid[:, 5:126])
    total = np.square(mid).sum(axis=1) + np.square(side).sum(axis=1)
    # A single sustained instrument can occupy several adjacent FFT bins.
    # Require more than one distinct peak before treating it as voice-like.
    peaks = power[:, 1:-1]
    peaks = np.where((peaks > power[:, :-2]) & (peaks >= power[:, 2:]), peaks, 0.)
    harmonic = np.partition(peaks, -5, axis=1)[:, -5:].sum(axis=1)
    voiced = ((harmonic > .22 * total) & (peaks.max(axis=1) < harmonic * .84)
              & (rms.reshape(-1, 2).max(axis=1) > rms.max() * .12))
    sustained = np.flatnonzero(np.convolve(voiced, np.ones(10), mode="same") >= 7)
    if not sustained.size:
        return _SPAN
    margin = (len(voiced) - 1 - sustained[-1]) if tail else sustained[0]
    return margin * 2 / _FPS - .3


def _beat(rms, tail):
    """Find the prominent attack phase relative to the start of this excerpt."""
    bpm = estimate_bpm(rms, _FPS)
    if not bpm:
        return None
    period = 60 / bpm
    attacks = np.maximum(np.diff(rms, prepend=0), 0)
    # Favour transients near the splice over the rest of the excerpt.
    weights = np.linspace(.15, 1, len(rms))
    attacks *= weights if tail else weights[::-1]
    phase = np.arange(len(rms)) / (_FPS * period)
    mean = (attacks * np.exp(2j * np.pi * phase)).sum()
    if abs(mean) <= .15 * attacks.sum():
        return None
    return period, np.angle(mean) * period / (2 * np.pi)


@dataclass(frozen=True)
class _Edge:
    rms: np.ndarray
    quiet: float
    room: float
    beat: tuple | None


def _edge(track, tail, active):
    pcm = _decode(track, tail, active)
    if pcm is None or not active() or not np.isfinite(pcm).all():
        return None
    rms = np.sqrt(np.mean(np.square(pcm.reshape(2, -1, _HOP)), axis=(0, 2)))
    reference = np.percentile(rms, 95)
    if reference < .002:
        return None
    audible = np.flatnonzero(rms > max(.0005, reference * .006))
    margin = (len(rms) - 1 - audible[-1]) if tail else audible[0]
    # Leave a guard for reverb, encoder delay and the first consonant.
    quiet = max(0., float(margin) / _FPS - .10)
    room = _vocals(track, tail, pcm, rms)
    if room - quiet < 1.2:
        return None
    level = rms * 10 ** (track.get("_mixGainDb", 0) / 20)
    if not np.isfinite(level).all():
        return None
    return _Edge(level, quiet, room, _beat(rms, tail))


def _choose(duration, a, b):
    skip = min(2., b.quiet)
    limit = min(7., a.room - a.quiet, b.room - skip, 11.9 - a.quiet)
    if limit < 1.2 or b.quiet - skip > .4:
        return None
    if a.beat and b.beat:
        # Treat a half/double time pulse as the same grid. No time stretching.
        ta, pa = a.beat
        tb, pb = b.beat
        ratio = math.log2(ta / tb)
        if abs(ratio - round(ratio)) > .07:
            return None
        # Align near the equal-power midpoint; reject pairs that drift apart.
        ta /= 2 ** max(0, round(ratio))
        tb /= 2 ** max(0, -round(ratio))
        period = 2 * ta * tb / (ta + tb)
        phase = ((_SPAN - a.quiet - pa) / ta - (skip - pb) / tb) * period
        lengths = phase % period + np.arange(math.ceil(limit / period)) * period
        target = min(5., 8 * period)
        limit = min(limit, .15 / max(.001, abs(ta / tb - 1)))
    else:
        # With no reliable shared beat, use a short blend over a gentle edge.
        target = 2.6
        lengths = np.arange(1.2, 4.31, .20)
    best, result = math.inf, None
    stop = len(a.rms) - round(a.quiet * _FPS)
    intro = round(skip * _FPS)
    for length in lengths:
        if not 1.2 <= length <= limit:
            continue
        n = round(length * _FPS)
        left, right = a.rms[stop - n:stop], b.rms[intro:intro + n]
        # Compare the body of the overlap rather than the silent endpoints.
        levels = np.percentile([left, right], 85, axis=1)
        if min(levels) < .001:
            continue
        mismatch = 20 * math.log10(levels[0] / levels[1])
        if abs(mismatch) > 13:
            continue
        gain = min(4., max(-4., mismatch))
        phase = np.linspace(0, np.pi / 2, n)
        outgoing = np.cos(phase)
        incoming = np.sin(phase) * (1 + (10 ** (gain / 20) - 1) * outgoing**2)
        # Score the predicted equal-power mix in broad time bins. Prefer a
        # smooth level profile and avoid two opposing fades leaving a hole.
        power = (left * outgoing)**2 + (right * incoming)**2
        bins = np.array([np.mean(x) for x in np.array_split(power, 5)])
        db = 10 * np.log10(1e-10 + bins)
        if np.max(np.abs(np.diff(db))) > 12:
            continue
        cost = abs(length - target) + .21 * abs(mismatch) + .33 * np.std(db)
        if cost < best:
            best = cost
            result = MixPlan(duration - a.quiet - float(length), float(length), skip, gain)
    return result


def plan_mix(current, following, active=lambda: True) -> MixPlan | None:
    """Select one overlap or leave the engine's normal gapless handoff intact."""
    deadline = time.monotonic() + 3

    def live():
        return time.monotonic() < deadline and active()

    try:
        if (not live() or current["path"] == following["path"]
                or any(t.get("online") or t.get("missing") or not 25 <= t["duration"] <= 3600
                       for t in (current, following))):
            return None
        # Consecutive tracks of a continuous release may already be seamless.
        number = current.get("trackNumber")
        if (number and current.get("releaseKey") and current["releaseKey"] == following.get("releaseKey")
                and current.get("discNumber") == following.get("discNumber")
                and following.get("trackNumber") == number + 1):
            return None
        a = _edge(current, True, live)
        b = _edge(following, False, live) if a and live() else None
        if b and live():
            return _choose(current["duration"], a, b)
    except (av.FFmpegError, OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError):
        return None
    return None
