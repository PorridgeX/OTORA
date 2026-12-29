"""Conservative, offline tempo estimate from the existing waveform pass."""

import numpy as np


def estimate_bpm(rms, fps) -> float | None:
    """Return a stable pulse in beats per minute, or abstain for ambiguous audio."""
    x = np.asarray(rms, dtype=float)
    if (x.ndim != 1 or not np.isfinite(fps) or fps < 20 or x.size < 8 * fps
            or not np.isfinite(x).all() or x.min() < 0 or x.max() < 1e-6):
        return None
    # Pool energy, never decimate short percussion spikes. Keep the time base
    # exact even when the waveform has a non-integral analysis rate.
    stride = max(1, round(fps / 100))
    fps /= stride
    if stride > 1:
        x = np.sqrt(np.square(x[:x.size // stride * stride].reshape(-1, stride)).mean(axis=1))
    scale = np.percentile(x, 99.5)
    if scale < 1e-6:
        return None
    level = np.log1p(x * (5 / scale))
    step = max(1, round(.035 * fps))
    attacks = np.maximum(level[step:] - level[:-step], 0)
    # A small blur tolerates both human timing and fractional sample offsets.
    width = max(2, round(.025 * fps))
    kernel = np.hanning(2 * width + 3)[1:-1]
    attacks = np.convolve(attacks, kernel / kernel.sum(), mode="same")

    # Compare separate passages: a single global autocorrelation can invent
    # a common subharmonic across sections played at different tempos.
    count = max(1, round(len(attacks) / (12 * fps)))
    n = len(attacks) // count
    blocks = attacks[:count * n].reshape(count, n)
    blocks = blocks[blocks.std(axis=1) > .018]
    if len(blocks) < count * .5:
        return None
    blocks -= blocks.mean(axis=1, keepdims=True)
    power = np.abs(np.fft.rfft(blocks, n=1 << (2 * n - 1).bit_length())) ** 2
    # Oversample the correlation so 17.5-frame pulses aren't mistaken for
    # a much stronger 35-frame period on long tracks with coarse waveforms.
    corr = np.fft.irfft(power, n=8 * (power.shape[1] - 1))[:, :4 * n]
    corr /= corr[:, :1]

    # Score four successive periods so isolated coincidences carry little
    # weight. Interpolate lags rather than rounding the tempo to a frame.
    bpm = np.arange(48, 211, .25)
    score = np.zeros((len(blocks), len(bpm)))
    for multiple, weight in enumerate((.4, .25, .2, .15), 1):
        lag = multiple * 60 * fps * 4 / bpm
        left = lag.astype(int)
        score += weight * (corr[:, left] + (lag - left) * (corr[:, left + 1] - corr[:, left]))
    strength = score.max(axis=1)
    reliable = strength > .15
    if reliable.sum() < len(blocks) * .5:
        return None
    centre = bpm[score[reliable].mean(axis=0).argmax()]
    ratio = np.log2(bpm[score[reliable].argmax(axis=1)] / centre)
    # Accompaniment can emphasize every other beat or its subdivisions.
    # Require direct agreement for distinctly articulated tempo changes.
    if np.mean(np.abs(ratio - np.rint(ratio)) < .055) < .75:
        return None
    if np.mean(np.abs(ratio) < .055) < .7:
        if np.median(strength[reliable]) > .55:
            return None
        centre *= 2.0 ** round(np.log2(110 / centre))
    return float(centre)
