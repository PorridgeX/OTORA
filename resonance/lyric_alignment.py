"""Estimate line starts from local audio. This does not transcribe the singer."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from itertools import chain
from pathlib import Path

import av
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .audio_source import open_audio

_RATE = 8000
_FPS = 50
_HOP = _RATE // _FPS
_WINDOW = np.hanning(2 * _HOP).astype(np.float32)
_MAX_SECONDS = 20 * 60
_UNCLEAR = "没有找到足够清晰的乐句起点，请检查歌词是否匹配，或手动校准。"


def _weight(line: str) -> float:
    # A Han character, kana or Hangul syllable is typically a whole sound.
    # Group alphabetic scripts into words, giving longer words more time.
    units = 0.0
    letters = []
    for ch in unicodedata.normalize("NFKC", line):
        if ch.isalnum() and unicodedata.east_asian_width(ch) in ("W", "F"):
            units += 1
            letters.append(" ")
        else:
            letters.append(ch)
    for word in re.findall(r"[^\W_]+", "".join(letters)):
        units += 0.6 + len(word) / 5
    # Allow for held notes, particularly on short lines.
    return (1 + units) ** 0.8


def _bands(samples: np.ndarray) -> np.ndarray:
    # 40 ms overlapping frames. Vocals are often mixed in the centre. Attenuate
    # side energy per frequency so panned instruments obscure fewer onsets.
    frames = sliding_window_view(samples, _WINDOW.size, axis=1)[:, ::_HOP]
    left, right = np.fft.rfft(frames * _WINDOW, axis=-1)[:, :, :134]
    centre, side = np.abs(left + right), np.abs(left - right)
    spectrum = centre * (centre / (centre + 4 * side + 0.01)) ** 4
    # Keep 100 Hz bands from 150 to 3325 Hz, not the decoded PCM or full FFT.
    bands = np.sqrt(np.square(spectrum[:, 6:]).reshape(-1, 32, 4).sum(axis=2))
    # Ignore leakage from isolated bass pulses into the first band.
    bands[bands.max(axis=1) < 0.04 * spectrum[:, :6].max(axis=1)] = 0
    return bands


def _decode(path: str, active=None) -> tuple[np.ndarray, float]:
    with (
        open_audio(path) as source,
        av.open(source, options={"protocol_whitelist": "pipe,fd"}, metadata_errors="replace") as audio,
    ):
        if not audio.streams.audio:
            raise ValueError("文件中没有音轨。")
        stream = audio.streams.audio[0]
        stream.codec_context.thread_count = 1
        converter = av.AudioResampler(
            format="fltp", layout="stereo", rate=_RATE, frame_size=256 * _HOP, threads=1
        )
        total = 0
        chunks = []
        tail = np.zeros((2, _HOP), dtype=np.float32)
        for frame in chain(audio.decode(stream), (None,)):
            for block in converter.resample(frame):
                if active is not None and not active():
                    raise ValueError("歌词分析已取消。")
                total += block.samples
                if total > _RATE * _MAX_SECONDS:
                    raise ValueError("歌曲超过 20 分钟，请手动校准。")
                samples = np.concatenate((tail, block.to_ndarray()), axis=1)
                count = samples.shape[1] // _HOP - 1
                if count:
                    chunks.append(_bands(samples))
                tail = samples[:, count * _HOP :].copy()
        if total < _RATE // 4:
            raise ValueError("音频太短，无法估算歌词时间。")
        return np.concatenate(chunks), total / _RATE


def _onsets(bands: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return frame indices, onset rewards and cumulative active singing time."""
    if not np.isfinite(bands).all():
        raise ValueError("音频数据异常，无法估算歌词时间。")
    # Broad, flat noise can produce a large flux without any voiced sounds.
    # The L1/L2 ratio approaches sqrt(32) for a flat spectrum. Test the louder
    # passages so long stretches of background hiss don't hide clear phrases.
    energy = np.linalg.norm(bands, axis=1)
    reference = np.percentile(energy, 97)
    loud = energy > max(1e-5, 0.3 * reference)
    if not loud.any() or np.median(bands.sum(axis=1)[loud] / energy[loud]) > 4.75:
        raise ValueError(_UNCLEAR)
    # Suppress sustained accompaniment independently in each band. Estimate
    # levels relative to the louder frames so long rests don't set the scale.
    floor = np.percentile(bands, 1, axis=0).astype(np.float32)
    bands = np.maximum(bands - floor, 0)
    volume = np.linalg.norm(bands, axis=1)
    audible = volume[volume > max(1e-5, 0.015 * reference)]
    if len(audible) < 8:
        raise ValueError(_UNCLEAR)
    scale = np.percentile(audible, 90)
    level = np.minimum(volume / scale, 1)
    envelope = np.convolve(level, np.ones(5) / 5, mode="same")
    active = envelope > 0.12
    changes = np.diff(np.r_[False, active, False].astype(np.int8))
    starts, ends = np.flatnonzero(changes > 0), np.flatnonzero(changes < 0)
    # Discard short clicks. Preserve the start of each remaining phrase even
    # when there are no sharp attacks (e.g. a soft fade into a vowel).
    keep = ends - starts >= 8
    starts, ends = starts[keep], ends[keep]
    if not starts.size:
        raise ValueError(_UNCLEAR)
    active[:] = False
    for start, end in zip(starts, ends):
        active[start:end] = True

    # Spectral flux catches transitions in continuous singing at similar RMS.
    padded = np.pad(bands, ((3, 3), (0, 0)), mode="edge")
    flux = np.linalg.norm(np.maximum(padded[6:] - padded[:-6], 0), axis=1)
    attack = np.convolve(np.minimum(flux / scale, 1), np.ones(5) / 5, mode="same")
    # Prefer a pronounced increase in level to changes in an already loud
    # backing track. A quiet instrumental lead-in may also contain rests.
    padded_level = np.pad(envelope, 5)
    after = padded_level[10:]
    score = attack + np.maximum(after - padded_level[:-10], 0)
    gaps = starts - np.r_[0, ends[:-1]]
    score[starts] += after[starts] * (0.9 + 0.8 * np.minimum(gaps / (_FPS * 0.45), 1))
    # A song starting with vocals has no preceding silence to earn this reward.
    score[starts[0]] = max(score[starts[0]], 3.4 * after[starts[0]])
    score[~active] = 0
    nearby = sliding_window_view(np.pad(score, 7), 15)
    candidates = np.flatnonzero((score > 0.12) & (nearby.argmax(axis=1) == 7))
    # Count the voiced part of a phrase, not the rest before the next one.
    progress = np.r_[0, np.cumsum(active * envelope**0.75)] / _FPS
    return candidates, score[candidates], progress


def _pulse(bands, frames, line_count):
    """Find a stable phrase period, in frames. Ignore long instrumental breaks."""
    if line_count < 12:
        return None
    level = np.linalg.norm(bands[:, 1:], axis=1)
    scale = np.percentile(level, 95)
    if scale < 1e-5:
        return None
    level = np.minimum(level / scale, 1)
    quiet = np.convolve(level, np.ones(25) / 25, mode="same") < 0.13
    changes = np.diff(np.r_[0, quiet, 0])
    rests = np.zeros(len(level), bool)
    for start, end in zip(np.flatnonzero(changes > 0), np.flatnonzero(changes < 0)):
        if end - start >= 3.1 * _FPS or not start or end == len(level):
            rests[start:end] = True
    elapsed = np.cumsum(~rests)
    expected = elapsed[-1] / line_count
    if not 1.5 * _FPS <= expected <= 10 * _FPS or (~rests[frames]).sum() < line_count:
        return None

    # Autocorrelation of centre energy, zero-padded to avoid wrapping the song.
    size = 1 << (2 * len(level) - 1).bit_length()
    power = np.abs(np.fft.rfft(level - level.mean(), size)) ** 2
    corr = np.fft.irfft(power)[:len(level)]
    if corr[0] < 1e-6:
        return None
    corr /= corr[0]
    lo, hi = int(expected * 0.75), int(expected * 1.33)
    peak = lo + corr[lo:hi].argmax()
    if corr[peak] < 0.1 or corr[peak] - corr[lo:hi].mean() < 0.08:
        return None
    # Estimate sub-frame periods over multiple cycles to avoid gradual drift.
    period = peak
    for cycles in (2, 4, 8, 16):
        start = peak * cycles - cycles
        end = start + 2 * cycles + 1
        if end >= len(level) // 2:
            break
        best = start + corr[start:end].argmax()
        if corr[best] >= 0.08:
            period = best / cycles

    # Prefer a rise after a breath over attacks in the middle of a loud phrase.
    energy = np.r_[0, np.cumsum(level)]
    before = (energy[frames] - energy[np.maximum(0, frames - 20)]) / 20
    after = (energy[np.minimum(len(level), frames + 20)] - energy[frames]) / 20
    rise = np.clip((after - before) / (0.14 + after + before), 0, 0.65)
    return period, corr, elapsed, ~rests[frames], rise


def _repeat_offset(corr, period, distance):
    """Trust a repeated lyric only if there's also a distinctive audio repeat."""
    radius = round(period * 0.55)
    if distance <= radius:
        return None
    start = max(1, distance - radius)
    section = corr[start:distance + radius]
    if section.size and section.max() > max(0.05, section.mean() + 3 * section.std()):
        return start + section.argmax()
    return None


def _vocal_motion(bands: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray] | None:
    """Find sustained changes in spectral shape, not just changes in loudness."""
    if len(bands) < 2 * _FPS or not np.isfinite(bands).all():
        return None
    energy = np.linalg.norm(bands, axis=1)
    scale = np.percentile(energy, 95)
    if scale < 1e-5:
        return None
    shape = bands / np.maximum(energy, 1e-5)[:, None]
    spread = shape.sum(axis=1)
    # A held instrument often occupies one narrow band. Percussion can
    # occupy almost every band, but rarely sustains changing formants.
    audible = energy > max(0.025 * scale, 1e-5)
    varied = (spread > 1.65) & (spread < 4.4) & (np.linalg.norm(shape[:, 10:], axis=1) > 0.08)
    similarity = np.einsum("ij,ij->i", shape[3:], shape[:-3])
    changing = np.clip((0.985 - similarity) / 0.085, 0, 1)
    moving = np.r_[0., 0., 0., changing * varied[3:] * audible[3:] * audible[:-3]]
    motion = np.convolve(moving, np.ones(23) / 23, mode="same")
    level = np.minimum(energy / scale, 1)
    # Require evidence over a full phrase, with extra room for soft initial
    # consonants and a held final. Do not edit the bands shared with word cues.
    confidence = np.convolve(motion * (level > 0.1), np.ones(61) / 61, mode="same")
    voiced = np.flatnonzero(confidence >= max(0.06, np.percentile(confidence, 85) * 0.37))
    if len(voiced) < max(count * 6, 0.07 * len(bands)):
        return None
    left, right = max(0, voiced[0] - 25), min(len(bands), voiced[-1] + 32)
    trimmed = np.zeros_like(bands)
    trimmed[left:right] = bands[left:right]
    return trimmed, motion * np.sqrt(level)


def _path(lines: list[str], bands: np.ndarray, motion=None, *, is_active=None) -> tuple[list[float], bool]:
    frames, rewards, progress = _onsets(bands)
    n = len(lines)
    if len(frames) < n or progress[-1] < 0.12 * n:
        raise ValueError(_UNCLEAR)
    weights = np.array([_weight(line) for line in lines])
    pulse = _pulse(bands, frames, n)
    if pulse:
        period, corr, elapsed, keep, rise = pulse
        scores = (0.12 * np.sqrt(rewards) + 0.52 * rise)[keep]
        frames, rewards = frames[keep], rewards[keep]
        positions = elapsed[frames] / period
        length = elapsed[-1] / period
        # A very short line followed by a regular one often shares its phrase.
        ratio = weights / np.median(weights)
        expected = np.ones_like(weights)
        for i in np.flatnonzero((ratio[:-1] < 0.52) & (ratio[1:] > 0.7)):
            expected[i] = weights[i] / (weights[i] + weights[i + 1])
            expected[i + 1] = 1 - expected[i]
        counts, first, offset = Counter(lines), {}, None
    else:
        length = progress[-1]
        positions = progress[frames]
        expected = weights * (length / weights.sum())
        scores = rewards
    targets = np.r_[0, expected.cumsum()] * (length / expected.sum())
    average = length / n
    if motion is not None:
        # Prefer a new, changing sound after a breath over a louder drum hit.
        active = np.r_[0, np.cumsum(motion)]
        before = active[frames] - active[np.maximum(0, frames - 20)]
        after = active[np.minimum(len(motion), frames + 20)] - active[frames]
        scores += (0.4 if pulse else 1.2) * (after - before) / 20
        # An accompaniment period can be a beat or a subdivision rather than
        # a sung phrase. Bound accumulated drift with a second, independent
        # clock based on audible time and approximate syllable count.
        clock = np.cumsum(np.minimum(np.diff(progress) * _FPS * 2, 1))
        sung = clock[frames] * n / clock[-1]
        units = np.sqrt(weights)
        anchors = np.r_[0, units.cumsum()[:-1]] * n / units.sum()

    # Viterbi over possible line starts. Bound the search around each line's
    # expected progress so work stays linear in the number of lyric lines.
    path = []
    for i, line in enumerate(lines):
        if is_active is not None and i % 16 == 0 and not is_active():
            raise ValueError("歌词分析已取消")
        centre = np.clip(positions.searchsorted(targets[i]), i, len(frames) - n + i)
        choices = np.arange(max(i, centre - 75), min(centre + 76, len(frames) - n + i + 1))
        here = positions[choices]
        if not i:
            cost = (3 * here) ** 2 if pulse else here / average
            parent = None
        else:
            previous = path[-1][0]
            spent = here[:, None] - positions[previous]
            if pulse:
                # Reward regular timing, but allow pickups and changes of metre.
                error = spent - expected[i - 1]
                penalty = np.minimum(90 * error**2, 0.46 + 2.8 * np.abs(error))
            else:
                penalty = np.log(np.maximum(spent, 1e-6) / expected[i - 1]) ** 2
            penalty[spent < 0.08] = np.inf
            options = penalty + cost
            parent = options.argmin(axis=1)
            cost = options[np.arange(len(choices)), parent]

        if pulse:
            if counts[line] > 1 and (not i or counts[lines[i - 1]] == 1):
                cost -= 0.63 * np.minimum(rewards[choices], 3.1)
                when = frames[choices[cost.argmin()]]
                offset = _repeat_offset(corr, period, when - first[line]) if line in first else None
            elif line not in first:
                offset = None
            if offset is not None:
                distance = frames[choices] - (first[line] + offset)
                cost -= 2.4 * np.exp(-(distance / (0.5 * _FPS)) ** 2)
            first.setdefault(line, frames[choices[cost.argmin()]])
        if motion is not None:
            cost += 0.2 * np.abs(sung[choices] - anchors[i]) - scores[choices]
        else:
            cost += (0.003 if pulse else 0.08 / average) * np.abs(here - targets[i]) - scores[choices]
        path.append((choices, parent))

    if pulse:
        cost += 0.035 * (length - here - expected[-1]) ** 2
    else:
        cost += np.log((length - here) / expected[-1]) ** 2
    best = cost.argmin()
    if not np.isfinite(cost[best]):
        raise ValueError(_UNCLEAR)
    chosen = []
    for choices, parent in reversed(path):
        chosen.append(choices[best])
        if parent is not None:
            best = parent[best]
    # Keep the existing beat path when it independently explains the line
    # count, or when the selected attacks consistently follow strong breaths.
    stable = pulse is not None and (
        abs(length / n - 1) <= 0.05
        or (np.mean(rewards[chosen]) > 2 and np.mean(rise[keep][chosen]) > 0.35)
    )
    return [int(frames[i]) / _FPS for i in reversed(chosen)], bool(stable)


def _match(lines: list[str], bands: np.ndarray, *, active=None) -> list[float]:
    from .mandarin import is_mandarin

    starts, stable = _path(lines, bands, is_active=active)
    if not is_mandarin(lines):
        return starts
    estimate = _vocal_motion(bands, len(lines))
    if estimate is None:
        return starts
    trimmed, motion = estimate
    first = round(starts[0] * _FPS)
    # Even a strong beat may be the intro if the entire first phrase has
    # virtually no spectral movement. Otherwise keep a convincing beat path.
    if stable and motion[first:first + 75].max() > 0.03:
        return starts
    try:
        return _path(lines, trimmed, motion, is_active=active)[0]
    except ValueError:
        # A quiet singer can be missed by the extra spectral check.
        return starts


_CREDIT = re.compile(
    r"^(?:作?[词詞曲]|编曲|編曲|原唱|演唱|翻唱|歌手|作词作曲|词曲|制作人|混音|和声|录音|"
    r"曲名|歌名|作詩|歌|lyrics|music|vocals?|arrangement|composer|artist)\s*[:：]",
    re.IGNORECASE,
)


def _intro(lines):
    # A title before a block of credits is not a sung phrase either.
    start = 0
    if len(lines) > 1 and _CREDIT.match(lines[1].strip()):
        start = 1
    while start < len(lines) and _CREDIT.match(lines[start].strip()):
        start += 1
    return start if start < len(lines) else 0


def audio_features(path: str, duration: float, *, active=None) -> np.ndarray:
    """Decode once per analysis, shared by phrase and syllable alignment."""
    if duration > _MAX_SECONDS:
        raise ValueError("歌曲超过 20 分钟，请手动校准。")
    try:
        if not Path(path).is_file():
            raise ValueError("找不到本地音频文件。")
        bands, seconds = _decode(path, active)
    except (OSError, av.FFmpegError, TypeError, ArithmeticError, LookupError, RuntimeError) as exc:
        raise ValueError("无法读取本地音频，请检查文件是否可播放。") from exc
    if duration and abs(seconds - duration) > max(0.5, 0.02 * duration):
        raise ValueError("音频实际时长与曲库记录不符，请重新扫描歌曲。")
    if duration and duration < seconds:
        bands = bands[: math.ceil(duration * _FPS)]
    return bands


def align_audio(path: str, lines: list[str], duration: float, *, features=None, active=None) -> list[float]:
    """Estimate absolute starts in seconds. Use 0 for an unknown track duration."""
    if not isinstance(lines, list) or not lines or any(
        not isinstance(line, str) or not line.strip() for line in lines
    ):
        raise ValueError("请提供非空的歌词行。")
    if type(duration) not in (int, float) or not 0 <= duration < math.inf:
        raise ValueError("歌曲时长无效。")
    if duration > _MAX_SECONDS:
        raise ValueError("歌曲超过 20 分钟，请手动校准。")
    if len(lines) > 2000 or (duration and len(lines) * 0.12 > duration):
        raise ValueError("歌词行数太多，请检查歌词是否匹配。")
    bands = features() if features else audio_features(path, duration, active=active)
    prefix = _intro(lines)
    starts = _match(lines[prefix:], bands, active=active)
    if not prefix:
        return starts
    # Keep every original line editable, even if vocals start immediately.
    starts[0] = max(starts[0], prefix / 1000)
    if starts[0] >= (starts[1] if len(starts) > 1 else len(bands) / _FPS):
        raise ValueError(_UNCLEAR)
    return [round(i * starts[0] / prefix, 3) for i in range(prefix)] + starts
