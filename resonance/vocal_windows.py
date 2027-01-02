"""In-memory URKTV fast-v2 vocal extraction for selected CTC windows."""

from itertools import chain

import av
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .audio_source import open_audio
from .mandarin_ctc import _session

_N, _H, _BINS = 6144, 1024, 2048
_SIZE = 255 * _H  # 256 centred STFT frames
_CORE = 5 * 44100
_EDGE = (_SIZE - _CORE) // 2
_WINDOW = np.hanning(_N + 1)[:-1].astype(np.float32)
_RATE = 16000


def _vocal_spectrum(session, stereo, isolate=None, *, playback=False):
    padded = np.pad(stereo, ((0, 0), (_N // 2, _N // 2)), mode="reflect")
    frames = sliding_window_view(padded, _N, axis=1)[:, ::_H]
    spectra = np.fft.rfft(frames * _WINDOW, axis=-1)[:, :, :_BINS]
    inputs = np.empty((1, 4, _BINS, 256), np.float32)
    inputs[0, ::2] = spectra.real.swapaxes(1, 2)
    inputs[0, 1::2] = spectra.imag.swapaxes(1, 2)
    del spectra
    estimate = isolate(inputs)[0] if isolate else session.run(None, {"input": inputs})[0][0]
    return (inputs[0], estimate) if playback else estimate


def _synthesis(spectrum, context=0):
    blocks = np.fft.irfft(spectrum.T, n=_N, axis=-1) * _WINDOW
    wave = np.zeros(_SIZE + _N, np.float32)
    for i, block in enumerate(blocks):
        wave[i * _H:i * _H + _N] += block
    # Six overlapping periodic Hann windows squared sum to 6 * 3 / 8
    # everywhere inside the retained middle five seconds.
    pos = _EDGE + _N // 2
    return wave[pos - context:pos + _CORE + context] / 2.25


def _clean_attacks(mix, voice):
    """Refine the common (mid) component only, leaving side and bass intact."""
    mid = (voice[0] + voice[1]) * .5
    residual = mix - voice
    centre = (residual[0] + residual[1]) * .5
    side = np.abs(residual[0] - centre)
    amplitude = np.abs(mid)
    remaining = np.abs(centre)
    total = amplitude + remaining
    confidence = amplitude / (total + 1e-6)

    # The model sometimes leaves a consonant just before it recognises the
    # vowel. Look ahead 3-4 hops (70-93 ms), in the same frequency bin.
    # No lyric timestamps are needed. Never wrap a new onset around an edge.
    power = np.mean(amplitude[26:1200] ** 2, axis=0)
    upcoming = power.copy()
    nearby = confidence.copy()
    for step in range(1, 5):
        np.maximum(upcoming[:-step], power[step:], out=upcoming[:-step])
        if step < 4:
            np.maximum(nearby[:, :-step], confidence[:, step:], out=nearby[:, :-step])
    attack = np.clip((upcoming - 1.3 * power) / (upcoming + .05), 0, 1)
    hint = .55 * attack * np.maximum(nearby - .15, 0)
    weight = np.clip((confidence + hint - .31) * 2.15, 0, 1)
    weight *= np.clip(2 * total / (total + side + 1e-6) - .89, 0, 1)
    # A wide residual often belongs to the backing even in a bin dominated
    # by singing. Protect it, especially if the voice estimate is weak.
    weight *= np.clip((remaining / (remaining + side + 1e-6) - .34) * 1.65, 0, 1)
    weight *= 1 - .55 * np.clip((remaining / (amplitude + 1e-6) - .18) * 1.8, 0, 1)
    # Leave <108 Hz alone, smoothly bring the correction in up to 200 Hz.
    weight[:28] *= np.clip((np.arange(28, dtype="f") - 15) / 13, 0, 1)[:, None]
    voice += centre * (.86 * weight)
    return voice


def stereo_vocals(session, stereo, isolate=None, *, context=0):
    """Keep both channels and extra edge context for playback SRC, EQ and overlap."""
    x, y = _vocal_spectrum(session, stereo, isolate, playback=True)
    voice = _clean_attacks(x[::2] + 1j * x[1::2], (y[::2] + 1j * y[1::2]) * 1.03)
    return np.stack([_synthesis(channel, context) for channel in voice])


def _extract(session, stereo, isolate=None):
    y = _vocal_spectrum(session, stereo, isolate)
    # The output is a complex vocal spectrum. Downmix before inverse STFT.
    mono = ((y[0] + y[2]) + 1j * (y[1] + y[3])) * (0.5 * 1.03)
    return _synthesis(mono)


def _pieces(path, active):
    """Yield five-second stereo pieces with symmetric context and a valid sample count."""
    with open_audio(path, cancelled=lambda: not active()) as source, av.open(
        source, options={"protocol_whitelist": "pipe,fd"}, metadata_errors="replace"
    ) as audio:
        stream = audio.streams.audio[0]
        stream.codec_context.thread_count = 1
        stereo = av.AudioResampler(format="fltp", layout="stereo", rate=44100, frame_size=44100, threads=1)
        buf = np.zeros((2, _EDGE), dtype=np.float32)
        for frame in chain(audio.decode(stream), (None,)):
            for block in stereo.resample(frame):
                if not active():
                    return
                buf = np.concatenate((buf, block.to_ndarray()), axis=1)
                if buf.shape[1] >= _SIZE:
                    yield buf[:, :_SIZE], _CORE
                    buf = buf[:, _CORE:].copy()
        while buf.shape[1] > _EDGE and active():
            size = min(_CORE, buf.shape[1] - _EDGE)
            yield np.pad(buf, ((0, 0), (0, _SIZE - buf.shape[1]))), size
            buf = buf[:, _CORE:]


def _vocals(model_path, path, active, windows, isolate):
    # The CTC context needs the adjacent chunks. Advance the same resampler
    # through skipped sections with silence so fractional phases never drift.
    session = None
    for index, (stereo, size) in enumerate(_pieces(path, active)):
        if not active():
            return
        if windows is not None and not any(i in windows for i in (index - 1, index, index + 1)):
            yield np.zeros(size, np.float32)
            continue
        if session is None and isolate is None:
            session = _session(model_path)
            if not active():
                return
        chunk = _extract(session, stereo, isolate) if isolate else _extract(session, stereo)
        yield chunk[:size]


def vocal_windows(model_path, audio_path, active, *, hop=320, windows=None, isolate=None):
    """Yield (7 s mono float32 or None, valid 5 s centre frame count), in order.

    windows selects zero-based 5 s centres. None selects all. Every centre
    advances the CTC clock, even when no inference is needed for it.
    """
    if not active():
        return
    resample = av.AudioResampler(format="fltp", layout="mono", rate=_RATE, threads=1)
    wave = np.zeros(_RATE, np.float32)
    index = 0
    for part in chain(_vocals(model_path, audio_path, active, windows, isolate), (None,)):
        if not active():
            return
        frame = None
        if part is not None:
            frame = av.AudioFrame.from_ndarray(part[None], format="fltp", layout="mono")
            frame.sample_rate = 44100
        for block in resample.resample(frame):
            wave = np.concatenate((wave, block.to_ndarray()[0]))
            while len(wave) >= 7 * _RATE:
                selected = windows is None or index in windows
                yield (wave[:7 * _RATE] if selected else None), 5 * _RATE // hop
                if not active():
                    return
                index += 1
                wave = wave[5 * _RATE:].copy()
    while len(wave) > _RATE and active():
        count = min(5 * _RATE // hop, round((len(wave) - _RATE) / hop))
        if not count:
            break
        selected = windows is None or index in windows
        yield (np.pad(wave, (0, 7 * _RATE - len(wave))) if selected else None), count
        index += 1
        wave = wave[5 * _RATE:]
