"""On-demand stereo singing accompaniment, separate from the audio callback."""

import logging
import math
import threading
import time
from contextlib import ExitStack, closing
from fractions import Fraction
from types import SimpleNamespace

import av
import numpy as np

from . import vocal_windows as vocals

_RATE = 44100
_SECONDS = vocals._CORE // _RATE
_CONTEXT = _RATE // 4
# Avoid stacking native inference sessions during rapid track changes.
_inference_slot = threading.Lock()
log = logging.getLogger(__name__)


class _Reader:
    """Use playback's sample-accurate seek and gapless trimming, at model rate."""
    rate = _RATE
    channels = 2
    settings = SimpleNamespace(eq=())

    def __init__(self, active):
        self.active = active

    @property
    def cancelled(self):
        return not self.active()


def _window(path, second, active):
    from .engine import _decode, _Track

    stereo = np.zeros((2, vocals._SIZE), dtype="f")
    start = second * _RATE - vocals._EDGE
    at = max(0, -start)
    track = _Track(path, start=max(0, start) / _RATE)
    with closing(_decode(track, _Reader(active))) as audio:
        next(audio)
        for pcm in audio:
            n = min(len(pcm), vocals._SIZE - at)
            stereo[:, at:at + n] = pcm[:n].T
            at += n
            if at == vocals._SIZE:
                break
    return stereo


def _project(voice, output):
    """Render a stem on the exact device clock, including the same linear EQ."""
    from .engine import _equalizer, _resampler

    rate, channels, bands = output
    layout = "stereo" if channels == 2 else "mono"
    # Keep the centre exactly on an output sample even for 22.05 kHz devices.
    extra = -_CONTEXT % (_RATE // math.gcd(_RATE, rate))
    if extra:
        voice = np.pad(voice, ((0, 0), (extra, 0)))
    frame = av.AudioFrame.from_ndarray(voice, format="fltp", layout="stereo")
    frame.sample_rate = _RATE
    frame.time_base = Fraction(1, _RATE)
    frame.pts = 0
    convert = _resampler(_RATE, rate, layout)
    filters = _equalizer(rate, layout, bands)
    # The surrounding 250 ms warm up both filters. No flush padding is audible.
    parts = []
    for block in convert.resample(frame):
        if filters:
            filters.push(block)
            block = filters.pull()
        parts.append(block.to_ndarray().reshape(-1, channels))
    start = (_CONTEXT + extra) * rate // _RATE
    size = _SECONDS * rate + rate // 20
    pcm = np.concatenate(parts)[start:start + size].copy()
    if len(pcm) != size or not np.isfinite(pcm).all():
        raise ValueError("Invalid vocal stem")
    return pcm


def _join(previous, block, rate):
    # Adjacent windows estimate the same 50 ms using different context.
    # Crossfade only the stem. Never overlap or time-stretch the source.
    overlap = rate // 20
    if previous is not None and overlap:
        w = np.linspace(0., 1., overlap, dtype="f")[:, None]
        block[:overlap] += (previous[-overlap:] - block[:overlap]) * (1 - w)
    return block


class Karaoke:
    """A single queue occurrence. Seeks and device restarts keep its identity."""

    def __init__(self, current, pack, runtime):
        self.current = current
        self.pack = pack
        self.runtime = runtime
        self.level = 100
        self.cache = (None, ())
        self.error = ""
        self.backend = ""
        self._wake = threading.Event()
        self._published = threading.Event()
        self._lock = threading.Lock()
        self._running = False
        self._disabled = False
        self._last_on = 0.

    def change(self, level):
        with self._lock:
            if self._disabled:
                return
            self.level = level
            self.error = ""
            if level != 100:
                self._last_on = time.monotonic()
                if not self._running:
                    self._start()
            self._signal()

    def _signal(self):
        self._wake.set()
        self._published.set()

    def reposition(self):
        with self._lock:
            if self.level < 100 and not self._running and self._active():
                self._start()
            self._signal()

    def _start(self):
        self._running = True
        threading.Thread(target=self._run, daemon=True, name="Stereo vocals").start()

    def disable(self):
        with self._lock:
            self.level = 100
            self._disabled = True
            self._signal()

    def _active(self):
        session = self.current()
        return bool(not self._disabled and session and not session.cancelled and
                    session.current.karaoke is self and not session.error and not session.ended)

    @staticmethod
    def _output(session):
        return session.rate or _RATE, session.channels or 2, session.settings.eq

    def status(self, session, position):
        ready = False
        output, chunks = self.cache
        if output == self._output(session):
            ready = any(at <= position < at + _SECONDS for at, _ in chunks)
        return {"level": self.level, "ready": ready, "backend": self.backend, "error": self.error}

    def prime(self, session):
        """Wait on the decoder thread, never in the output callback or UI.

        A seek is a discontinuity, not a switch from original to vocals-off.
        Start fully mixed on sample zero, including when seeking inside cache.
        """
        track = session.current
        self._wake.set()
        self.error = ""
        start = round(track.start * session.rate) + track.consumed
        deadline = time.monotonic() + 15
        while (not session.cancelled and not session.paused and track.karaoke is self
               and self.level < 100 and track.queue):
            self._published.clear()
            output, chunks = self.cache
            if output == self._output(session):
                # A seek can land just short of a five-second window boundary.
                # Have some runway or the entire tail before unmuting.
                need = session.rate // 2
                if track.duration:
                    need = min(need, max(1, round(track.duration * session.rate) - start))
                if track.eof:
                    need = min(need, track.produced - track.consumed)
                end = start
                for at, _ in chunks:
                    if at * session.rate <= end:
                        end = max(end, (at + _SECONDS) * session.rate)
                if end >= start + need:
                    track.vocal_cut = 1. - self.level / 100
                    return
            if time.monotonic() >= deadline:
                # Failed drivers must not pin the transport or spontaneously
                # resume with lead vocals. The user can retry or switch off.
                session.vocal_issue = "伴奏准备超时，已暂停。请重试或关闭跟唱"
                session.paused = True
                return
            self._published.wait(.025)
        if not session.cancelled and self.error and track.karaoke is self:
            session.vocal_issue = "伴奏分离失败，已暂停。重新播放将使用原唱"
            session.paused = True

    def _run(self):
        try:
            with _inference_slot, ExitStack() as stack:
                if not self._active() or self.level == 100:
                    return
                files = self.pack.files()
                if not files:
                    raise ValueError("Missing vocal model")
                model = files[0]
                predict = cpu = None
                if self.runtime and self._active():
                    try:
                        from .directml import inference
                        libs = self.runtime.files()
                        if libs:
                            predict = stack.enter_context(inference(libs, model, "vocals"))
                    except Exception:
                        log.warning("Vocal GPU initialization failed, using CPU", exc_info=True)
                raw, rendered = {}, {}
                previous_output = None
                while self._active():
                    if self.level == 100:
                        if time.monotonic() - self._last_on > 10 or self._disabled:
                            break
                        self._wait(.2)
                        continue
                    self._last_on = time.monotonic()
                    session = self.current()
                    if not session or session.current.karaoke is not self:
                        break
                    track = session.current
                    pos = track.position(session.rate)
                    output = self._output(session)
                    if output != previous_output:
                        previous_output = output
                        rendered.clear()
                    # Always start near the playhead, even when invoked late in a long track.
                    anchor = next((s for s in raw if s <= pos < s + _SECONDS), int(pos))
                    wanted = [anchor, anchor + _SECONDS]
                    if track.eof:
                        duration = track.start + track.produced / max(session.rate, 1)
                    else:
                        duration = track.duration
                    if duration and wanted[-1] >= duration:
                        wanted.pop()
                    keep = {anchor - _SECONDS, *wanted}
                    raw = {k: v for k, v in raw.items() if k in keep}
                    rendered = {k: v for k, v in rendered.items() if k in keep}
                    second = next((s for s in wanted if s not in rendered), None)
                    if second is None:
                        self._wait(.08)
                        continue
                    if second not in raw:
                        stereo = _window(track.path, second, self._active)
                        if not self._active() or self.level == 100 or session is not self.current():
                            continue
                        if predict:
                            try:
                                raw[second] = vocals.stereo_vocals(None, stereo, predict, context=_CONTEXT)
                            except Exception:
                                log.warning("Vocal GPU inference failed, using CPU", exc_info=True)
                                predict = None
                                stack.close()
                        if not predict:
                            if cpu is None:
                                cpu = vocals._session(model)
                            raw[second] = vocals.stereo_vocals(cpu, stereo, context=_CONTEXT)
                        self.backend = "GPU" if predict else "CPU"
                    if not self._active():
                        break
                    if session is not self.current() or self.level == 100:
                        continue
                    block = _project(raw[second], output)
                    rendered[second] = _join(rendered.get(second - _SECONDS), block, output[0])
                    # Publish whole, immutable windows. The render callback never waits.
                    self.cache = (output, tuple(sorted(rendered.items())))
                    self._published.set()
        except Exception:
            if self._active() and self.level != 100:
                log.warning("Accompaniment unavailable", exc_info=True)
                with self._lock:
                    self.error = "人声分离失败，已恢复原唱"
                    self.level = 100
        finally:
            with self._lock:
                self._running = False
                self.backend = ""
                self.cache = (None, ())
                # A slider edit can arrive while an idle session is closing.
                if self.level != 100 and self._active():
                    self._start()
                self._published.set()

    def _wait(self, timeout):
        self._wake.wait(timeout)
        self._wake.clear()
