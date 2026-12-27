"""Generate OTORA's reproducible non-musical headphone test signals.

Build-only dependencies: numpy, scipy, av and mutagen. No assets, input audio
or network access are used. Rates and durations are intentionally varied.
"""

from pathlib import Path

import av
from mutagen.flac import FLAC
import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.signal import butter, sosfilt


OUTPUT = Path(__file__).resolve().parents[1] / "assets" / "scenes"


def unit(signal):
    return signal / np.sqrt(np.mean(signal**2))


def pan(signal, x):
    """Constant-power stereo pan, -1 is left and +1 is right."""
    return np.column_stack((signal * np.sqrt(0.5 - 0.5 * x), signal * np.sqrt(0.5 + 0.5 * x)))


class Field:
    def __init__(self, seed, rate, duration):
        self.rng = np.random.default_rng(20261226 + seed)
        self.rate = rate
        self.duration = duration
        self.t = np.arange(duration * rate) / rate

    def white(self):
        return self.rng.standard_normal(len(self.t))

    def noise(self, lo, hi):
        sos = butter(3, [lo, hi], btype="bandpass", fs=self.rate, output="sos")
        return unit(sosfilt(sos, self.white()))

    def pink(self):
        # A 1/sqrt(f) amplitude response makes power constant per octave.
        f = np.fft.rfftfreq(len(self.t), d=1 / self.rate)
        spectrum = np.fft.rfft(self.white()) / np.sqrt(f.clip(20))
        spectrum[f < 15] = 0
        return unit(np.fft.irfft(spectrum, n=len(self.t)))

    def curve(self, *values):
        x = np.linspace(0, self.duration, len(values))
        return PchipInterpolator(x, values)(self.t)

    def drift(self, step):
        return self.curve(*self.rng.random(round(self.duration / step) + 1))

    def diffuse(self, lo, hi):
        return np.column_stack((self.noise(lo, hi), self.noise(lo, hi)))

    def bursts(self, rate, decay, spread):
        # Poisson arrivals, independent broadband decays and random placement.
        # No periodic triggers, oscillators or resonant notes.
        result = np.zeros((len(self.t), 2))
        count = self.rng.poisson(rate * self.duration)
        for start in self.rng.integers(0, len(result), count):
            tau = self.rng.uniform(*decay) * self.rate
            n = min(len(result) - start, int(tau * 6))
            index = np.arange(n)
            shape = np.exp(-index / tau) * np.minimum(1, index / (tau * 0.18))
            amp = self.rng.uniform(0.15, 1.0) ** 2
            result[start : start + n] += pan(
                amp * shape * self.rng.standard_normal(n),
                self.rng.uniform(-spread, spread),
            )
        lowpass = butter(2, 7500, fs=self.rate, output="sos")
        return unit(sosfilt(lowpass, result, axis=0))


def wind(f):
    x = f.curve(-0.12, -0.91, 0.47, 0.94, -0.33, -0.86, 0.16, 0.92, -0.2)
    swell = 0.52 + 0.42 * f.drift(2.8) + 0.06 * f.drift(0.4)
    gusts = f.noise(92, 480) + 0.35 * f.noise(380, 1050) + 0.11 * f.noise(1150, 3600)
    air = f.diffuse(220, 2200) * (0.06 + 0.32 * f.drift(4.5))[:, None]
    return pan(gusts * swell, x) + air


def surf(f):
    swell = np.zeros_like(f.t)
    foam = np.zeros_like(f.t)
    for peak in (2.7, 10.1, 16.0, 25.3, 33.5, 42.8):
        width = f.rng.uniform(1.1, 2.2)
        swell += np.exp(-0.5 * ((f.t - peak) / width) ** 2)
        dt = f.t - peak - 0.9
        foam += np.exp(-0.5 * (dt / np.where(dt < 0, 0.55, 2.0)) ** 2)
    low = (0.24 + swell) * (0.68 * f.noise(46, 137) + f.noise(130, 570))
    spray = f.diffuse(360, 2900) * (0.09 + 0.32 * foam)[:, None]
    return pan(low, 0.55 * f.drift(7) - 0.28) + spray


def rain(f):
    mist = f.diffuse(570, 8400) * (0.64 + 0.36 * f.drift(5.2))[:, None]
    drops = f.bursts(46, (0.009, 0.029), 1.0)
    return mist + 0.34 * drops


def pink_noise(f):
    return pan(f.pink(), 0) + 0.19 * np.column_stack((f.pink(), f.pink()))


def embers(f):
    floor = pan(f.noise(77, 382), 0.15) + 0.37 * f.diffuse(350, 1600)
    floor *= (0.56 + 0.35 * f.drift(1.2) + 0.09 * f.drift(0.16))[:, None]
    return floor + 0.11 * f.bursts(8.4, (0.003, 0.024), 0.93)


def white_noise(f):
    # Vary correlation while preserving the power spectral density per ear.
    mix = f.curve(0.02, 0.82, 0.34, 0.99, 0.07)
    shared = f.white() * np.sqrt(1 - mix)
    return shared[:, None] + np.sqrt(mix)[:, None] * np.column_stack((f.white(), f.white()))


def transit(f):
    background = 0.075 * f.diffuse(90, 1150)
    for at, scale, direction in ((3.2, 1.1, 1), (10.3, 0.94, -1), (18.5, 1.65, -1), (24.8, 1.3, 1)):
        distance = (f.t - at) / scale
        proximity = 1 / np.sqrt(1 + distance**2)
        sound = 0.7 * f.noise(71, 327) + proximity * f.noise(280, 1550)
        sound += 0.24 * proximity**2 * f.noise(1100, 4000)
        background += pan(proximity**1.6 * sound, direction * np.tanh(distance))
    return background


def sweep(f):
    # Crossfade broad overlapping noise bands. There is no sine sweep.
    center = f.curve(*np.log2([90, 760, 7400, 1900, 230]))
    signal = np.zeros_like(f.t)
    for octave in np.linspace(np.log2(80), np.log2(8200), 13):
        band = f.noise(2 ** (octave - 0.47), 2 ** (octave + 0.47))
        signal += band * np.exp(-0.5 * ((center - octave) / 0.56) ** 2)
    return pan(signal, 0.36 * f.drift(6.0) - 0.18)


def channels(f):
    result = np.zeros((len(f.t), 2))
    noise = f.noise(160, 3900)
    for channel, start, end in [(0, 0, 5.0), (1, 5.6, 11.9), (0, 12.6, 17.0), (1, 17.6, 24.0)]:
        taper = np.minimum(f.t - start, end - f.t).clip(0.0, 1.0)
        result[:, channel] += noise * np.sin(np.pi * taper / 2) ** 2
    return result


# title, album, duration (seconds), sample rate, target RMS dBFS, signal
SCENES = [
    ("Afterglow", "山野回声", 51, 48000, -31, wind),
    ("Tidal Drift", "深海潮汐", 46, 44100, -31, surf),
    ("林间雨", "雨落松间", 42, 32000, -35, rain),
    ("Pink Skies", "粉色天际", 35, 48000, -34, pink_noise),
    ("Embers", "微火", 31, 32000, -33, embers),
    ("雪线之上", "白色山脊", 27, 44100, -37, white_noise),
    ("Night Transit", "城市切片", 29, 32000, -32, transit),
    ("Aurora", "极光带", 26, 48000, -34, sweep),
    ("Left & Right", "声道定位", 24, 44100, -35, channels),
]


def render(number, scene):
    title, album, duration, rate, rms, generate = scene
    field = Field(number, rate, duration)
    samples = unit(generate(field)) * 10 ** (rms / 20)
    phase = np.minimum(field.t, field.t[::-1]) / 1.5
    samples *= (np.sin(0.5 * np.pi * phase.clip(0, 1)) ** 2)[:, None]
    samples *= min(1, 10 ** (-15 / 20) / np.abs(samples).max())
    if not np.all(np.isfinite(samples)):
        raise ValueError("Non-finite samples")
    pcm = np.rint(samples * 32767).astype("<i2")
    target = OUTPUT / f"{number:02d}.flac"
    with av.open(str(target), "w") as container:
        stream = container.add_stream("flac", rate=rate)
        stream.layout = "stereo"
        for chunk in np.array_split(pcm, duration):
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="stereo")
            frame.sample_rate = rate
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    audio = FLAC(target)
    audio.update(
        title=title,
        album=album,
        artist="OTORA Lab",
        albumartist="OTORA Lab",
        genre="声场测试",
        tracknumber=str(number),
        comment="离线生成的非音乐声场测试信号",
    )
    audio.save()
    db = 20 * np.log10(np.sqrt(np.mean(samples**2)))
    peak = 20 * np.log10(np.abs(samples).max())
    print(
        f"{number:02d} {duration}s {rate} Hz {db:.1f} RMS {peak:.1f} peak dBFS "
        f"{target.stat().st_size / 1e6:.2f} MB",
        flush=True,
    )


if __name__ == "__main__":
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for i, scene in enumerate(SCENES, 1):
        render(i, scene)
