"""Offline PULSE cues measured in seconds from decoded sample zero."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import time
from hashlib import blake2s
from itertools import chain
from pathlib import Path
from zlib import crc32

import av
import numpy as np

from .audio_source import open_audio, probe_options

_RATE = 16_000
_HZ = 100
_STEP = _RATE // _HZ
_NFFT = 1024
_MAX_SECONDS = 20 * 60
_HEADER = struct.Struct("<4sqqI")
_VERSION = b"PLS3"


def _decode(path, active):
    """Pool FFT energy by band and discard PCM as we go."""
    deadline = time.monotonic() + 20
    window = np.hanning(_NFFT).astype(np.float32) / _NFFT
    bands = []
    with (
        open_audio(path) as source,
        av.open(source, options=probe_options(source), metadata_errors="replace") as media,
    ):
        if not media.streams.audio:
            return None
        stream = media.streams.audio[0]
        stream.codec_context.thread_count = 1
        if stream.duration and stream.time_base and stream.duration * stream.time_base > _MAX_SECONDS:
            return None
        # Combine channel powers after the FFT so out-of-phase percussion survives.
        mono = stream.codec_context.channels == 1
        converter = av.AudioResampler(format="fltp", layout="mono" if mono else "stereo",
                                      rate=_RATE, frame_size=_RATE, threads=1)
        tail = np.zeros((1 if mono else 2, _NFFT // 2), dtype=np.float32)
        samples = 0
        for frame in chain(media.decode(stream), (None,)):
            if time.monotonic() > deadline or not active():
                return None
            for block in converter.resample(frame):
                samples += block.samples
                if samples > _MAX_SECONDS * _RATE:
                    return None
                tail = np.concatenate((tail, block.to_ndarray()), axis=1)
                if tail.shape[1] >= _NFFT:
                    chunk = _energies(tail, window)
                    bands.append(chunk)
                    tail = tail[:, len(chunk) * _STEP:]
        if not samples:
            return None
        bands.append(_energies(np.pad(tail, ((0, 0), (0, _NFFT // 2 + _STEP))), window))
    levels = np.vstack(bands)[:(samples + _STEP - 1) // _STEP]
    return np.nan_to_num(levels, copy=False, nan=0., posinf=0.)


def _energies(block, window):
    frames = np.lib.stride_tricks.sliding_window_view(block, _NFFT, axis=1)[:, ::_STEP]
    spectrum = np.fft.rfft(frames * window)
    power = np.square(np.abs(spectrum)).mean(axis=0)
    # Sub/kick, snare body, melodic body, attack, cymbal. Ignore DC/rumble.
    return np.add.reduceat(power, [2, 9, 22, 81, 225], axis=1)


def _events(level):
    # Compute positive flux over 20 ms at the centre of the attack.
    strength = np.sqrt(level)
    ref = np.maximum(np.percentile(strength, 99, axis=0), max(.0005, float(strength.max()) * .12))
    x = np.clip(strength / ref, 0, 2)
    padded = np.pad(x, ((1, 1), (0, 0)))
    delta = np.maximum(0, padded[2:] - padded[:-2])
    bass, body, mid, attack, top = delta.T
    voices = np.column_stack((bass, .4 * body + .25 * mid + .35 * attack, top))
    # Retain a floor so steady noise cannot produce full-intensity reactions.
    voices = np.clip(voices / np.maximum(np.percentile(voices, 99.6, axis=0), .29), 0, 1)
    # Reject leakage from a neighbouring band, especially when its own
    # percentile is tiny. A soft cymbal needs far less energy than a kick.
    magnitude = np.column_stack((level[:, 0], level[:, 1:4].sum(axis=1), level[:, 4]))
    energy = np.cumsum(np.pad(magnitude, ((1, 4), (0, 0))), axis=0, dtype=float)
    energy = np.maximum(energy[5:] - energy[:-5], 0)
    ratio = energy / np.maximum(energy.sum(axis=1, keepdims=True), 1e-8)
    voices *= np.minimum(1, ratio / [.16, .10, .01])
    mean = np.cumsum(np.pad(voices, ((40, 40), (0, 0))), axis=0, dtype=float)
    threshold = (mean[80:] - mean[:-80]) / 80 * 2.5 + [.16, .21, .14]
    voices[voices < threshold] = 0
    peaks = np.zeros_like(voices)
    for band, radius in enumerate((6, 6, 3)):
        curve = voices[:, band]
        nearby = np.lib.stride_tricks.sliding_window_view(np.pad(curve, radius), 2 * radius + 1)
        at = np.nonzero((curve > 0) & (nearby.argmax(axis=1) == radius))[0]
        peaks[at, band] = curve[at]
    hits = []
    # Coalesce the attack and the low-frequency body of the same drum.
    indices = np.flatnonzero(peaks.max(axis=1))
    while len(indices):
        count = indices.searchsorted(indices[0] + 5)
        burst = indices[:count]
        group = peaks[burst]
        # The centred window sees a transient roughly one hop before it
        # sounds. Prefer the first strong attack over its slower bass tail.
        t = burst[(group.max(axis=1) >= .9 * group.max()).argmax()]
        seconds = min(len(level) - 1, int(t) + 1) / _HZ
        hits.append([seconds, *np.round(group.max(axis=0).astype(float), 3).tolist()])
        indices = indices[count:]
    return hits


def _tempo(pulse, tempos, scores):
    # A syncopated rhythm can alternate between 1/2, 2/3 and full tempo.
    # Refine the consensus lag with the pulse train's strongest harmonic.
    centre = tempos[np.mean(scores, axis=0).argmax()]
    n = max(32768, 1 << (4 * len(pulse) - 1).bit_length())
    spectrum = np.abs(np.fft.rfft(pulse, n))
    candidates = centre + np.arange(-1.5, 1.51, .05)
    power = sum(np.interp(candidates * n * k / (60 * _HZ), np.arange(len(spectrum)), spectrum)
                for k in (1, 2, 4))
    return round(float(candidates[power.argmax()]), 2)


def _grid(hits, size, active):
    """Estimate local tempo and phase and snap beats to observed attacks."""
    if len(hits) < 6 or size < 4 * _HZ:
        return None, 0., []
    times, kick, snare, hat = np.asarray(hits).T
    pulse = np.zeros(size)
    pulse[np.rint(times * _HZ).astype(int)] = kick + .82 * snare + .35 * hat
    pulse = np.convolve(pulse, np.hanning(9), mode="same")
    tempos = np.arange(68, 190, .25)
    lags = 60 * _HZ / tempos
    span = min(size, 12 * _HZ)
    step = 4 * _HZ
    windows = []
    for start in range(0, size, step):
        if not active():
            return None, 0., []
        left = min(max(0, start + (step - span) // 2), size - span)
        part = pulse[left:left + span]
        if np.count_nonzero(part) < 30:
            continue
        centered = part - part.mean()
        corr = np.fft.irfft(abs(np.fft.rfft(centered, 4096)) ** 2)
        corr /= max(corr[0], 1e-9)
        score = sum(w * np.interp(n * lags, np.arange(400), corr[:400])
                    for n, w in enumerate((.42, .26, .19, .13), 1))
        if score.max() >= .135:
            windows.append((start, left, score))
    if not windows:
        return None, 0., []
    centre = _tempo(pulse, tempos, [score for _, _, score in windows])
    prior = .13 * np.exp(-.5 * np.square((tempos - centre) / 2))
    estimates = []
    beats = []
    for start, left, score in windows:
        if not active():
            return None, 0., []
        part = pulse[left:left + span]
        merit = score + prior
        if estimates:
            merit += .045 * np.exp(-.5 * np.square((tempos - estimates[-1][0]) / 2))
        best = merit.argmax()
        if score[best] < .135:
            continue
        tempo = centre if abs(tempos[best] - centre) < 1 else tempos[best]
        lag = 60 * _HZ / tempo
        estimates.append((tempo, score[best]))
        # Fold over the full window. A modest phase prior prevents fills
        # and syncopation from abruptly switching onto the offbeat.
        phase = np.arange(round(lag))
        grid = phase[:, None] + np.arange(0, span, lag)
        energy = np.interp(grid, np.arange(span), part, right=0).sum(axis=1)
        if beats and start - beats[-1] < 2 * lag:
            distance = (phase + left - beats[-1] + lag / 2) % lag - lag / 2
            energy += energy.max() * .27 * np.exp(-.5 * (distance / 4) ** 2)
        for beat in grid[energy.argmax()] + left:
            if beat < start or beat >= min(size, start + step):
                continue
            pos = round(beat)
            region = pulse[max(0, pos - 4):pos + 5]
            if len(region) and region.max() > .1:
                pos = max(0, pos - 4) + int(region.argmax())
            elif (pos >= size or
                  np.max(pulse[max(0, pos - round(lag)):pos + round(lag)], initial=0) < .35):
                continue
            if not beats or pos - beats[-1] > .62 * lag:
                beats.append(pos)
    if len(beats) < 6:
        return None, 0., []
    bpm, score = np.asarray(estimates).T
    order = np.argsort(bpm)
    middle = bpm[order[np.cumsum(score[order]).searchsorted(score.sum() / 2)]]
    confidence = np.mean(np.minimum(score / .5, 1)) * np.mean(abs(bpm - middle) < 3)
    return float(middle), round(float(confidence), 3), [pos / _HZ for pos in beats]


def _drops(hits, level, bpm, beats):
    """Find sustained high-energy returns and the quieter lead-in to each."""
    if not hits:
        return []
    bar = round(240 * _HZ / (bpm or 120))
    points, kick, snare, hat = np.asarray(hits).T
    frames = np.rint(points * _HZ).astype(int)
    attack = .55 * kick + .3 * snare + .15 * hat
    density = np.zeros(len(level))
    density[frames] = attack
    energy = .5 * level[:, 0] + .3 * level[:, 3] + .2 * level[:, 2]
    integral = np.cumsum(np.r_[0, energy + 4 * density])

    def mean(a, b):
        return (integral[(frames + b).clip(0, len(level))] -
                integral[(frames + a).clip(0, len(level))]) / (b - a)

    after = mean(0, bar * 2)
    lift = after - mean(-bar * 2, 0)
    impact = mean(0, bar // 2) - mean(-bar // 2, 0)
    score = (.58 * lift + .42 * impact) * (.4 + .6 * attack)
    if beats:
        # Prefer a full-band beat to a pick-up drum fill just before it.
        nearest = np.searchsorted(beats, points - .05).clip(max=len(beats) - 1)
        score *= np.where(np.abs(np.asarray(beats)[nearest] - points) < .05, 1., .62)
    drops = []
    for i in np.argsort(-score):
        if score[i] < .15:
            break
        at = points[i]
        if (at < max(5, 2 * bar / _HZ) or after[i] < .43 or lift[i] < .09 or attack[i] < .32
                or any(abs(d[0] - at) < 9 for d in drops)):
            continue
        drops.append([float(at), round(float(at - 2 * bar / _HZ), 3), round(min(1., float(score[i]) * 2), 3)])
    return sorted(drops)


def _sections(level, drops, beats):
    """Find quiet-to-loud phrase boundaries, even without percussive attacks."""
    step = _HZ // 5
    span = 6 * (_HZ // step)
    size = len(level) // step
    if size < 2 * span:
        return []
    # Broadband amplitude anchors the mix. Give extra weight to bass and
    # air, which often fill in at a chorus on tightly compressed recordings.
    density = .19 * level[:, 0] + .13 * level[:, 1] + .15 * level[:, 2] + .53 * level[:, 3]
    buckets = density[:size * step].reshape(size, step).mean(axis=1)
    total = np.cumsum(np.r_[0., buckets], dtype=float)
    phrase = (total[span:] - total[:-span]) / span
    peak = max(.18, phrase.max())
    before, after = phrase[:-span] / peak, phrase[span:] / peak
    at = np.arange(span, size - span + 1)
    # Require a six-second lift, a local edge and sustained occupancy.
    # One crash, or a short rest in an otherwise loud passage, won't fire.
    short = span // 3
    pair = (total[short:] - total[:-short]) / (short * peak)
    rise = pair[at] - pair[at - short]
    strong = np.cumsum(np.r_[0, buckets >= .56 * peak])
    lead = np.lib.stride_tricks.sliding_window_view(buckets, span)[:-span]
    quiet_lead = np.sum(lead < (after[:, None] - .15) * peak, axis=1)
    valid = ((after >= .70) & (after - before >= .22) & (quiet_lead >= .65 * span) & (rise > .10)
             & (strong[at + span] - strong[at] >= .75 * span))
    score = .68 * (after - before) + .32 * rise
    candidates = np.flatnonzero(valid)
    if not len(candidates):
        return []

    # Locate the edge at the native 10 ms resolution. Use a musical anchor
    # only close to the measured change, never synthesize an absent beat.
    window = 30
    integral = np.cumsum(np.pad(density, (window, window), mode="edge"), dtype=float)
    mean = (integral[window:] - integral[:-window]) / window
    edge = mean[window:] - mean[:-window]

    def refine(frame, direction):
        centre = frame * step
        radius = _HZ if direction < 0 else _HZ // 2
        region = np.arange(max(0, centre - radius), min(len(edge), centre + radius))
        merit = direction * edge[region] - .11 * peak * np.abs(region - centre) / radius
        seconds = (int(region[merit.argmax()]) + 1) / _HZ
        if beats:
            i = np.searchsorted(beats, seconds)
            closest = min(beats[max(0, i - 1):i + 1], key=lambda beat: abs(beat - seconds))
            if abs(closest - seconds) <= .09:
                return closest
        return seconds

    sections = []
    for group in np.split(candidates, np.flatnonzero(np.diff(candidates) > short) + 1):
        i = group[score[group].argmax()]
        frame = at[i]
        start = refine(frame, 1)
        if drops:
            anchor = min(drops, key=lambda drop: abs(drop[0] - frame * step / _HZ))[0]
            if abs(anchor - frame * step / _HZ) <= .9:
                start = anchor
        # Hysteresis over two seconds prevents flicker through drum fills.
        floor = max(.64 * after[i], before[i] + .42 * (after[i] - before[i]))
        first = frame + span - short // 2
        quiet = np.flatnonzero(pair[first:] < floor)
        end = refine(first + quiet[0] + short // 2, -1) if len(quiet) else len(level) / _HZ
        if end - start < 5 or (sections and start - sections[-1][0] < 6):
            continue
        if sections and sections[-1][1] > start:
            sections[-1][1] = start
        strength = min(1., .52 * float(after[i]) + 1.25 * float(score[i]))
        sections.append([start, end, round(strength, 3)])
    return sections


def _score(level, active):
    hits = _events(level)
    bpm, confidence, beats = _grid(hits, len(level), active)
    if not active():
        return {}
    power = np.column_stack((level[:, 0], level[:, 1:4].sum(axis=1), level[:, 4], level.sum(axis=1)))
    floor = max(1e-8, float(power.max()) * .012)
    scale = np.maximum(np.percentile(power, 99.5, axis=0), floor)
    envelope = np.sqrt(np.clip(power / scale, 0, 1))
    drops = _drops(hits, envelope, bpm, beats)
    sections = _sections(envelope, drops, beats)
    # Average four 10 ms windows per bridge value. Keep event times at 10 ms.
    indices = np.arange(0, len(envelope), 4)
    pooled = np.add.reduceat(envelope, indices, axis=0)
    pooled /= np.minimum(4, len(envelope) - indices)[:, None]
    return {"bpm": bpm, "confidence": confidence, "beats": beats, "hits": hits, "drops": drops,
            "sections": sections, "fps": _HZ // 4, "envelope": np.rint(255 * pooled).astype(np.uint8).tolist()}


def _signature(path):
    info = path.stat()
    return info.st_mtime_ns, info.st_size


def _read(cache, signature):
    try:
        with cache.open("rb") as f:
            version, mtime, size, crc = _HEADER.unpack(f.read(_HEADER.size))
            if version != _VERSION or (mtime, size) != signature:
                return None
            data = f.read(2_000_001)
        if len(data) <= 2_000_000 and crc32(data) == crc:
            return json.loads(data)
    except (OSError, ValueError, struct.error):
        pass
    return None


def _write(cache, signature, result, active):
    cache.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result, separators=(",", ":"), allow_nan=False).encode()
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as tmp:
            tmp.write(_HEADER.pack(_VERSION, *signature, crc32(payload)))
            tmp.write(payload)
        if active():
            os.replace(tmp.name, cache)
    finally:
        if tmp is not None:
            Path(tmp.name).unlink(missing_ok=True)


def analyze_pulse(path: str, cache_dir: str, *, active=None, defer=None) -> dict:
    """Return a local cue sheet or {} if unavailable, deferred or cancelled."""
    def available():
        return (active is None or active()) and (defer is None or not defer())

    try:
        audio = Path(path)
        if (active is not None and not active()) or not audio.is_file():
            return {}
        key = os.fsencode(os.path.normcase(os.path.abspath(audio)))
        cache = Path(cache_dir) / (blake2s(key, digest_size=16).hexdigest() + ".pulse")
        signature = _signature(audio)
        cached = _read(cache, signature)
        if cached is not None:
            return cached if active is None or active() else {}
        if not available():
            return {}
        levels = _decode(audio, available)
        if levels is None or not available():
            return {}
        score = _score(levels, available)
        if not score or not available() or signature != _signature(audio):
            return {}
        try:
            _write(cache, signature, score, available)
        except OSError:
            pass
        return score if available() else {}
    except (OSError, av.FFmpegError, ValueError, TypeError, ArithmeticError, LookupError, RuntimeError):
        return {}
