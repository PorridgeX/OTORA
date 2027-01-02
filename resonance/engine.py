"""Offline PCM engine. One producer thread owns both FFmpeg and PortAudio.

Only the output callback advances the media clock. Public methods publish commands
by replacing a session or its immutable settings. They never open files/devices.
"""

from __future__ import annotations

from collections import deque
from contextlib import ExitStack, closing, contextmanager
import ctypes
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache
from itertools import chain
import math
import os
import threading
import time

import av
import numpy as np

from . import windows_outputs
from .audio_source import decode_progressive, open_audio, probe_options

try:
    import sounddevice as sd
except (ImportError, OSError):
    sd = None


_BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
_WINDOW = np.hanning(4096).astype("f")[:, None]
_RAMP = np.linspace(0, 1, 128, dtype="f")[:, None]
_FRAME_INDEX = np.arange(4096, dtype="f")[:, None]
FADE_FIELDS = ("fadeInMs", "fadeOutMs")
_OUTPUT_POLL = 0.65
_CALLBACK_TIMEOUT = 2.0
_pa_lock = threading.RLock()
_pa_users = 0


def valid_fade_ms(value):
    return type(value) is int and 0 <= value <= 5000


def validate_fades(options):
    for key in FADE_FIELDS:
        if key in options and not valid_fade_ms(options[key]):
            raise ValueError("淡入淡出时间应为 0 到 5000 的整数毫秒")


def _clamp(value, low, high):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("参数必须是有限数值")
    return min(max(value, low), high)


@dataclass(frozen=True)
class _Settings:
    volume: float = 0.7
    preamp: float = 0
    replaygain: bool = False
    eq: tuple = (0,) * 10
    device: int | str = -1
    fadeInMs: int = 0
    fadeOutMs: int = 0

    def changed(self, options):
        validate_fades(options)
        changes = {k: options[k] for k in FADE_FIELDS if k in options}
        for field, lo, hi in [("volume", 0, 1), ("preamp", -24, 12)]:
            if field in options:
                changes[field] = _clamp(options[field], lo, hi)
        if "device" in options:
            device = options["device"]
            if ((isinstance(device, str) and 0 < len(device) <= 1024)
                    or (type(device) is int and -1 <= device <= 65535)):
                changes["device"] = device
            else:
                raise ValueError("输出设备标识无效")
        if "eq" in options:
            if len(options["eq"]) != 10:
                raise ValueError("均衡器需要 10 个增益值")
            changes["eq"] = tuple(_clamp(x, -12, 12) for x in options["eq"])
        if "replaygain" in options:
            changes["replaygain"] = bool(options["replaygain"])
        return replace(self, **changes)

    def gain_db(self, track):
        return self.preamp + (track.gain_db if track and self.replaygain else 0)


def normalize_audio_option(key, value):
    """Apply the decoder's bounds to one saved or edited audio preference."""
    if key == "eq" and not isinstance(value, (list, tuple)):
        raise ValueError("均衡器需要 10 个增益值")
    try:
        result = getattr(_Settings().changed({key: value}), key)
    except (TypeError, OverflowError):
        raise ValueError("音频参数无效") from None
    return list(result) if key == "eq" else result


def _portaudio_outputs():
    if sd is None:
        return []
    try:
        apis = sd.query_hostapis()
        devices = sd.query_devices()
    except (sd.PortAudioError, OSError):
        return []
    result = []
    for index, dev in enumerate(devices):
        if not dev["max_output_channels"]:
            continue
        api = apis[dev["hostapi"]]
        result.append(
            dict(
                id=index,
                name=dev["name"],
                api=api["name"],
                default=api["default_output_device"] == index,
                channels=min(2, dev["max_output_channels"]),
                sampleRate=round(dev["default_samplerate"]),
            )
        )
    # Prefer one entry per Windows endpoint. If WASAPI is unavailable, only
    # offer system mixer backends, never driver-level KS or ASIO endpoints.
    wasapi = [d for d in result if "WASAPI" in d["api"]]
    if wasapi or os.name != "nt":
        return wasapi or result
    return [d for d in result if d["api"] in ("MME", "Windows DirectSound")]


def _outputs():
    # Controls read Windows directly. PortAudio indexes are a snapshot and
    # must never be refreshed from a WebView thread or during a callback.
    if os.name == "nt" and sd is not None:
        try:
            return windows_outputs.endpoints()
        except OSError as exc:
            # An endpoint may disappear between EnumAudioEndpoints and
            # GetValue. Never route to a stale PortAudio index on that race.
            raise _ProbeFailed("正在重新检测音频设备") from exc
    with _pa_lock:
        return _portaudio_outputs()


def migrate_device(device):
    """Translate an older session's numeric WASAPI preference once at startup."""
    if os.name != "nt" or sd is None or type(device) is not int or device < 0:
        return device
    with _pa_lock:
        for item in _portaudio_outputs():
            if item["id"] == device and "WASAPI" in item["api"]:
                try:
                    return windows_outputs.endpoint_id(sd, device)
                except OSError:
                    break
    return -1


class _OutputUnavailable(RuntimeError):
    """The audio route failed. Keep the user's play request pending."""


class _ProbeFailed(_OutputUnavailable):
    """The system list is inconclusive. Leave a healthy stream alone."""


class _RouteChanged(Exception):
    """Rebuild the decoder after closing the current stream."""


def _select(settings):
    devices = _outputs()
    if not devices:
        raise _OutputUnavailable("正在等待可用的播放设备，连接后将自动继续")
    if settings.device != -1:
        match = next((d for d in devices if d["id"] == settings.device), None)
        if match:
            return match
        if isinstance(settings.device, int):
            raise _OutputUnavailable("所选播放设备不可用，请在音频设置中切换设备")
    # Retain the pinned endpoint in the settings so it wins again on replug.
    return next((d for d in devices if d["default"]), devices[0])


def _route(device):
    return device["id"], device["sampleRate"], device["channels"]


def _find_portaudio_device(endpoint):
    for item in _portaudio_outputs():
        if "WASAPI" not in item["api"]:
            continue
        try:
            if windows_outputs.endpoint_id(sd, item["id"]) == endpoint:
                return item
        except OSError:
            continue  # an endpoint may disappear while enumerating
    return None


@contextmanager
def _claim_output(device, refresh=False):
    """Only the decoder may renew PortAudio's process-wide device snapshot."""
    global _pa_users
    with _pa_lock:
        if isinstance(device["id"], str):
            item = None if refresh else _find_portaudio_device(device["id"])
            if not item or _route(item)[1:] != _route(device)[1:]:
                if _pa_users or sd is None or sd._initialized > 1:
                    raise _OutputUnavailable("正在等待音频设备刷新")
                # sounddevice 0.5.6's bundled PortAudio doesn't support live
                # WASAPI list updates. Close the last stream *before* this.
                if sd._initialized:
                    sd._terminate()
                sd._initialize()
                item = _find_portaudio_device(device["id"])
                if not item:
                    raise _OutputUnavailable("音频设备正在连接，将自动重试")
            device = item
        _pa_users += 1
    try:
        yield device
    finally:
        with _pa_lock:
            _pa_users -= 1


def _equalizer(rate, layout, bands):
    """FFmpeg biquads. A flat curve bypasses libavfilter completely."""
    if not any(bands):
        return None
    graph = av.filter.Graph()
    graph.threads = 1
    tail = graph.add_abuffer(
        sample_rate=rate, format="flt", layout=layout, time_base=Fraction(1, rate)
    )
    for freq, db in zip(_BANDS, bands):
        if db and freq < rate / 2:
            stage = graph.add("equalizer", f"f={freq}:t=q:w=1.41:g={db}:r=f64")
            tail.link_to(stage)
            tail = stage
    fmt = graph.add("aformat", "sample_fmts=flt")
    tail.link_to(fmt)
    fmt.link_to(graph.add("abuffersink"))
    graph.configure()
    return graph


def _aac_frames(frames):
    """Respect MP4's final AAC packet duration instead of playing codec padding."""
    pending = None
    for frame in frames:
        if pending is not None:
            yield pending  # Midstream timestamp changes must not remove audio.
            pending = None
        if (0 < frame.duration < frame.samples and frame.time_base
                and frame.time_base * frame.sample_rate == 1):
            pending = frame
        else:
            yield frame
    if pending is not None:
        stride = 1 if pending.format.is_planar else pending.layout.nb_channels
        data = pending.to_ndarray()[:, : pending.duration * stride]
        tail = av.AudioFrame.from_ndarray(data, format=pending.format, layout=pending.layout)
        tail.sample_rate = pending.sample_rate
        tail.time_base = pending.time_base
        tail.pts = pending.pts
        yield tail


def _edge_frame(frame, count, *, first=False):
    """Extend an edge without converting the source's packed or planar PCM."""
    edge = av.AudioFrame(format=frame.format, layout=frame.layout, samples=count)
    edge.sample_rate = frame.sample_rate
    edge.time_base = frame.time_base or Fraction(1, frame.sample_rate)
    stride = frame.format.bytes * (1 if frame.format.is_planar else frame.layout.nb_channels)
    index = 0 if first else (frame.samples - 1) * stride
    for source, dest in zip(frame.planes, edge.planes):
        dest.update(bytes(memoryview(source)[index : index + stride]) * count)
    return edge


def _clean_float_input(frame):
    """A single NaN can poison every following sample in an IIR filter."""
    if frame.format.name not in ("flt", "fltp", "dbl", "dblp"):
        return
    dtype = "f" if frame.format.bytes == 4 else "d"
    count = frame.samples * (1 if frame.format.is_planar else frame.layout.nb_channels)
    if not all(np.isfinite(np.frombuffer(p, dtype, count)).all() for p in frame.planes):
        frame.make_writable()
        for plane in frame.planes:
            pcm = np.frombuffer(plane, dtype, count)
            np.nan_to_num(pcm, copy=False, nan=0.0, posinf=0.0, neginf=0.0)


def _resampler(source_rate, rate, layout):
    # Both stems must use the same filter phase and channel mapping.
    options = None
    if source_rate != rate:
        options = {"filter_size": 192, "cutoff": 0.956, "kaiser_beta": 14, "tsf": "dblp"}
    return av.AudioResampler(format="flt", layout=layout, rate=rate, threads=1, options=options)


def _resample(frames, stream, start, session, layout):
    """Keep the filter phase and output frame clock anchored to media time."""
    rate = session.rate
    target = round(start * rate)
    origin = (stream.start_time or 0) * stream.time_base
    converter = short_tail = None
    cursor = 0
    for frame in chain(frames, (None,)):
        if session.cancelled:
            return
        if frame is not None and (frame.sample_rate != rate or any(session.settings.eq)):
            _clean_float_input(frame)
        if converter is None:
            if frame is None:
                return
            source_rate = frame.sample_rate
            if start > 0.5:
                if frame.pts is not None and frame.time_base:
                    cursor = round((frame.pts * frame.time_base - origin) * source_rate)
                # Keep the full decoder preroll for compressed packets. With
                # EQ off, only the FIR's short history needs rate conversion.
                history = 0.5 if any(session.settings.eq) else 256 / min(source_rate, rate)
                if cursor + frame.samples <= (start - history) * source_rate:
                    cursor += frame.samples
                    continue
            # Wide Kaiser FIR only when changing rate. Leave same-rate PCM
            # untouched and round to Float32 only at the output of the SRC.
            converter = _resampler(source_rate, rate, layout)
            # An arbitrary packet boundary is rarely an integer output sample.
            # Start at the preceding common sample, e.g. 147:160 at 44.1→48k.
            prefix = cursor % (source_rate // math.gcd(source_rate, rate))
            position = (cursor - prefix) * rate // source_rate
            if prefix:
                position += sum(o.samples for o in converter.resample(_edge_frame(frame, prefix, first=True)))
            short_tail = frame

        if frame is not None:
            cursor += frame.samples
            outputs = converter.resample(frame)
            if short_tail is not None:
                short_tail = None if outputs else frame
        else:
            # SWR may return nothing on flush if the entire clip is shorter
            # than its FIR. Extend only those clips and discard the extension.
            outputs = []
            if short_tail is not None:
                extra = math.ceil(256 * max(1, source_rate / rate))
                outputs.extend(converter.resample(_edge_frame(short_tail, extra)))
            outputs.extend(converter.resample(None))

        for out in outputs:
            first = max(0, target - position)
            stop = out.samples
            if frame is None:
                stop = min(stop, round(cursor * rate / source_rate) - position)
            # Also deliver the discarded preroll to warm up the equalizer.
            yield out, first, stop
            position += out.samples


def _decode(track, session):
    """Yield metadata readiness, then chunks of interleaved float PCM."""
    # Pass local file handles, never user text as an FFmpeg protocol/URL.
    with (
        open_audio(track.path, cancelled=lambda: session.cancelled) as source,
        av.open(
            source, options=probe_options(source), metadata_errors="replace"
        ) as container,
    ):
        if not container.streams.audio:
            raise ValueError("文件中没有音频轨道")
        stream = container.streams.audio[0]
        stream.codec_context.thread_count = 1
        track.source_rate = stream.codec_context.sample_rate
        progressive = getattr(source, "progressive", False)
        if progressive:
            # FFmpeg may report only the first fragment of a growing DASH file.
            track.duration = source.duration
        elif stream.duration is not None:
            track.duration = max(0.0, float(stream.duration * stream.time_base))
        elif container.duration:
            track.duration = max(0.0, container.duration / av.time_base)
        if track.duration:
            track.start = min(track.duration, track.start)
        yield None

        layout = "stereo" if session.channels == 2 else "mono"
        origin = stream.start_time or 0
        # Preroll gives compressed formats enough history to reconstruct a
        # frame even when the nearest indexed packet lands before the target.
        if track.start > 0.5 and not progressive:
            timestamp = origin + int((track.start - 0.5) / stream.time_base)
            try:
                container.seek(timestamp, stream=stream)
            except av.FFmpegError:
                container.seek(origin, stream=stream)
        curve = filters = None
        frames = decode_progressive(container, stream, track.start) if progressive else container.decode(stream)
        if stream.codec_context.name == "aac" and "mp4" in container.format.name.split(","):
            frames = _aac_frames(frames)
        for out, first, stop in _resample(frames, stream, track.start, session, layout):
            if curve != session.settings.eq:
                curve = session.settings.eq
                filters = _equalizer(session.rate, layout, curve)
            if filters:
                filters.push(out)
                out = filters.pull()
            if first >= stop:
                continue
            block = out.to_ndarray().reshape(-1, session.channels)[first:stop]
            if not np.isfinite(block).all():
                block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
            for i in range(0, len(block), 4096):
                yield block[i : i + 4096]


@lru_cache(maxsize=8)
def _bins(rate):
    edges = np.geomspace(28, min(20_000, rate / 2), 65)
    return np.maximum(1, np.rint(edges * len(_WINDOW) / rate).astype(int))


class _Meter:
    """Tap post-gain audio. Compute the FFT only when the UI reads it."""

    window = _WINDOW[:, 0].astype("f")

    def __init__(self):
        self.buffer = np.zeros((len(_WINDOW), 2), dtype="f")
        self.offset = 0
        self.generation = 0

    def write(self, frames):
        self.generation += 1
        end = self.offset + len(frames)
        size = len(self.buffer)
        if end <= size:
            self.buffer[self.offset:end] = frames
            self.offset = end % size
        elif len(frames) >= size:
            self.buffer[:] = frames[-size:]
            self.offset = 0
        else:
            n = size - self.offset
            self.buffer[self.offset:] = frames[:n]
            self.buffer[:end - size] = frames[n:]
            self.offset = end - size
        self.generation += 1

    def read(self, rate):
        # Snapshot into channel-major float32 scratch on the UI thread.
        # Retry a concurrent write once. Never lock the audio callback.
        samples = np.empty((2, len(self.buffer)), dtype="f")
        for _ in range(2):
            generation, offset = self.generation, self.offset
            split = len(self.buffer) - offset
            samples[:, :split] = self.buffer[offset:].T
            if offset:
                samples[:, split:] = self.buffer[:offset].T
            if generation == self.generation and not generation % 2:
                break
        peaks = np.abs(samples).max(axis=1)
        samples *= self.window
        # Take the stronger channel at each frequency to preserve anti-phase
        # stereo content which would vanish in a mono mix.
        magnitude = np.abs(np.fft.rfft(samples)).max(axis=0)
        amplitudes = np.maximum.reduceat(magnitude, _bins(rate))[:-1] * (4 / len(self.window))
        levels = 1 + 20 * np.log10(np.maximum(amplitudes, 1e-6)) / 78
        return peaks.tolist(), levels.clip(0, 1).tolist()


class _Track:
    def __init__(self, path, gain_db=0.0, start=0.0, transitions=0):
        self.path = os.fsdecode(path)
        self.gain_db = _clamp(gain_db, -40, 24)
        self.start = _clamp(start, 0, 1e9)
        self.transitions = transitions
        self.source_rate = 0
        self.duration = 0.0
        self.queue = deque()
        self.produced = self.consumed = self.offset = 0
        self.eof = False
        # Path/gain identify decoding work. A separate occurrence token lets
        # duplicate queue entries reuse those samples without sharing identity.
        self.next_request = (None, None)
        self.slot = self.following = None
        self.intro = self.outro = None
        self.mix_plan = self.mix = None
        self.mixed_from = None
        self.karaoke = None
        self.vocal_cut = 0.

    @property
    def request(self):
        return self.next_request[0]

    def position(self, rate):
        return self.start + self.consumed / (rate or 1)

    def copy_into(self, out):
        # CPython deque append/popleft are atomic. Only the output callback
        # removes blocks, and only the producer appends to this queue.
        n = 0
        while self.queue and n < len(out):
            block = self.queue[0]
            if not n and not self.offset and len(out) == len(block):
                out[:] = self.queue.popleft()
                self.consumed += len(block)
                return len(block)
            count = min(len(block) - self.offset, len(out) - n)
            out[n : n + count] = block[self.offset : self.offset + count]
            self.offset += count
            if self.offset == len(block):
                self.queue.popleft()
                self.offset = 0
            n += count
        self.consumed += n
        return n


@dataclass
class _Overlap:
    """The producer publishes both sides fully buffered, in output frames.

    Keep the successor's real FIFO untouched until the handoff. If the
    occurrence is removed or mixing is disabled, its normal intro can
    still play from frame zero without a second seek or decode.
    """

    plan: object
    track: _Track
    request: tuple
    start: int
    head: np.ndarray
    rest: deque
    skip: int
    stop: int | None = None

    def valid(self, current):
        return (current.mix_plan is self.plan and self.request == current.next_request
                and self.request[0] == (self.track.path, self.track.gain_db)
                and self.track is current.following and self.stop is None)

    def limit(self, rate):
        if self.stop is None:
            return len(self.head)
        return min(len(self.head), self.stop + round(rate * .08))


@dataclass
class _Transition:
    """A short transport ramp, independent of the song's absolute envelope."""

    length: int
    start: float
    target: float
    done: int = 0

    def level(self):
        phase = min(1.0, self.done / max(1, self.length - 1))
        return self.start + (self.target - self.start) * (0.5 - 0.5 * math.cos(phase * math.pi))


class _Session:
    _knee = _RAMP * .06

    def __init__(self, track, paused, settings):
        self.current = track
        self.paused = paused
        self.settings = settings
        self.rate = self.channels = self.underruns = 0
        self.latency = 0.0
        self.fault = ""
        self.device = self.error = ""
        self.route = None
        self.clock = (track, track.consumed, 0.0)
        self.ended = self.cancelled = self.draining = False
        self.loading = True
        self.output_issue = ""
        self.vocal_issue = ""
        self.wait_position = None
        self.refresh_output = False
        self.retry_delay = 0.0
        self.last_callback = 0.0
        self.meter = _Meter()
        self.last_gain = None
        self.boosted = self.knee_change = False
        self.gain_settings = self.gain_track = None
        self.ramp_pos = len(_RAMP)
        self.recovery = None
        self.ramp = np.empty_like(_RAMP)
        self.curve = np.empty_like(_FRAME_INDEX)
        self.weights = np.empty_like(_FRAME_INDEX)
        self.incoming = np.empty((len(_FRAME_INDEX), 2), dtype="f")
        self.transport = None
        self.release_until = 0.0
        self.resuming = False

    @property
    def dac_until(self):
        return self.clock[2]

    @dac_until.setter
    def dac_until(self, value):
        track, consumed, _ = self.clock
        self.clock = (track, consumed, value)

    def playhead(self):
        """Read one completed block, including the correct side of a handoff."""
        track, consumed, deadline = self.clock
        if self.wait_position is not None:
            return track, self.wait_position
        settled = self.ended or (self.paused and not self.transport)
        lead = max(0., deadline - time.perf_counter()) if deadline and not settled else 0.
        return track, track.start + max(0., consumed / (self.rate or 1) - lead)

    def _transport_frames(self, ms):
        # Don't carry a partial transport envelope into the next song.
        track = self.current
        frames = round(self.rate * ms / 1000)
        mix = track.mix
        if mix and mix.valid(track):
            frames = min(frames, max(0, mix.start + len(mix.head) - track.consumed))
        if track.eof:
            return min(frames, max(0, track.produced - track.consumed))
        if track.duration:
            remaining = round((track.duration - track.start) * self.rate) - track.consumed
            return min(frames, max(0, remaining))
        return frames

    def suspend(self, limit_ms=None):
        # A manual replacement drains only buffered samples. A user pause
        # keeps its decoder alive until the configured envelope is complete.
        n = self._transport_frames(self.settings.fadeOutMs)
        if limit_ms is not None:
            n = min(n, round(self.rate * limit_ms / 1000), self.current.produced - self.current.consumed)
        if (n > 1 and self.current.consumed and not
                (self.paused or self.loading or self.draining or self.ended or self.error or self.output_issue or self.fault)):
            start = self.transport.level() if self.transport else 1.0
            self.transport = _Transition(n, start, 0.0)
            # A disconnected sink may stop calling us. Bound the worker's wait.
            self.release_until = time.monotonic() + n / self.rate + 0.2
        else:
            self.transport = None
        self.paused = True

    def resume(self):
        self.vocal_issue = ""
        self.resuming = True
        n = self._transport_frames(self.settings.fadeInMs)
        # A pause release may have landed on the final mixed sample.
        # The next callback then starts directly on the successor.
        mix = self.current.mix
        if mix and mix.valid(self.current) and self.current.consumed == mix.start + len(mix.head):
            n = round(self.settings.fadeInMs * self.rate / 1000)
        start = self.transport.level() if self.transport else 0.0
        self.transport = _Transition(n, start, 1.0) if n > 1 and self.current.consumed else None
        self.paused = False

    def _fade(self, out, offset, length, start=0.0, target=1.0):
        # A raised cosine has zero slope at both boundaries. Scratch space
        # stays bounded regardless of the device rate or the selected duration.
        size = min(len(out), length - offset)
        for i in range(0, size, len(self.curve)):
            phase = self.curve[:size - i]
            np.add(_FRAME_INDEX[:len(phase)], offset + i, out=phase)
            phase *= math.pi / max(1, length - 1)
            np.cos(phase, out=phase)
            phase *= (start - target) * 0.5
            phase += (start + target) * 0.5
            np.clip(phase, 0, 1, out=phase)
            out[i:i + len(phase)] *= phase

    def _song_fade(self, track, out, cfg, *, mixing=False):
        # Use output sample positions, never UI polling time or the source
        # sample rate. Seeking into the middle doesn't restart the intro.
        if track.intro is None and not cfg.fadeInMs:
            track.intro = 0
        if track.intro == 0 and not (cfg.fadeOutMs or track.outro):
            return
        total = round(track.duration * self.rate)
        end = round(track.start * self.rate) + track.consumed
        start = end - len(out)
        outro = round(cfg.fadeOutMs * self.rate / 1000)
        if track.intro is None:
            intro = round(cfg.fadeInMs * self.rate / 1000)
            if total and intro + outro > total:
                intro = round(total * intro / (intro + outro))
            track.intro = intro
        if start < track.intro:
            self._fade(out, start, track.intro)
        if total and not mixing:
            # Lock an active tail against live slider changes. Before the
            # tail starts, the current song can still pick up a new duration.
            if track.outro is None and end > total - outro:
                # If enabled close to EOF, start at unity and use only the
                # remaining samples, rather than jumping halfway down a ramp.
                track.outro = min(outro, max(0, total - max(track.intro, start)))
            if track.outro:
                self._fade(out[::-1], max(0, total - end), track.outro)

    def _sing(self, track, block, cfg):
        """Subtract the matching stereo vocal stem before fades, mix and master gain."""
        singing = track.karaoke
        if singing is None:
            return
        target = 1. - singing.level / 100
        if not target and not track.vocal_cut:
            return
        output, chunks = singing.cache
        if output != (self.rate, self.channels, cfg.eq):
            track.vocal_cut = 0.
            return
        cursor = round(track.start * self.rate) + track.consumed - len(block)
        ramp = max(1, self.rate // 32)
        for index, (second, voice) in enumerate(chunks):
            offset = second * self.rate - cursor
            # Include the extra tail only if the next chunk hasn't arrived.
            end = offset + len(voice)
            following = index + 1 < len(chunks)
            if following:
                end = min(end, chunks[index + 1][0] * self.rate - cursor)
            stop = min(end, len(block))
            for i in range(max(0, offset), stop, len(self.curve)):
                out = block[i:min(stop, i + len(self.curve))]
                count = len(out)
                gain = self.curve[:count, 0]
                start = track.vocal_cut
                # The same slope also makes mid-ramp reversals continuous.
                if abs(start - target) < 1e-7:
                    gain.fill(target)
                else:
                    np.add(_FRAME_INDEX[:count, 0], 1., out=gain)
                    gain *= (1 if target > start else -1) / ramp
                    gain += start
                    if target > start:
                        np.minimum(gain, target, out=gain)
                    else:
                        np.maximum(gain, target, out=gain)
                if not following and end - i - count < ramp:
                    # A slow model must fade back to the untouched source, never stall playback.
                    remaining = self.weights[:count, 0]
                    np.subtract(end - i - 1, _FRAME_INDEX[:count, 0], out=remaining)
                    remaining /= ramp
                    np.minimum(gain, remaining, out=gain)
                track.vocal_cut = float(gain[-1])
                for ch in range(self.channels):
                    cut = self.incoming[:count, ch]
                    np.multiply(voice[i - offset:i - offset + count, ch], gain, out=cut)
                    out[:, ch] -= cut

    def _scale(self, track, out, cfg):
        # Both settings and per-track ReplayGain are immutable. A change may
        # coincide with a tiny host packet or a split at a splice boundary.
        if cfg is not self.gain_settings or track is not self.gain_track:
            gain = cfg.volume * 10 ** (cfg.gain_db(track) / 20)
            if self.last_gain is not None and gain != self.last_gain:
                start = self.last_gain if self.ramp_pos == len(_RAMP) else float(self.ramp[self.ramp_pos, 0])
                np.multiply(_RAMP, gain - start, out=self.ramp)
                self.ramp += start
                self.ramp[-1] = gain
                self.ramp_pos = 0
            boosted = gain > 1 or any(band > 0 for band in cfg.eq)
            if boosted != self.boosted or gain != self.last_gain:
                self.knee_change = boosted != self.boosted
                self.boosted = boosted
            self.last_gain = gain
            self.gain_track = track
            self.gain_settings = cfg
        start = self.ramp_pos
        if start < len(_RAMP):
            end = min(len(_RAMP), self.ramp_pos + len(out))
            count = end - self.ramp_pos
            out[:count] *= self.ramp[self.ramp_pos:end]
            self.ramp_pos = end
            out = out[count:]
        if self.last_gain != 1:
            out *= self.last_gain
        return start

    def _protect_solo(self, out, start, vocal_cut=0.):
        # Removing a stem can expose peaks that cancelled in the original mix.
        if vocal_cut:
            self._protect(out)
        elif self.knee_change and start < len(_RAMP):
            # When the gain ramp crosses unity, also ease the protection.
            if self.boosted:
                self._protect(out, lead=start)
            else:
                count = min(len(out), len(_RAMP) - start)
                self._protect(out[:count], tail=len(_RAMP) - start - count)
        elif self.boosted:
            self._protect(out)

    def _blend(self, track, mix, offset, out, cfg):
        # Equal-power curves on the device clock, including when the two
        # songs have different native sample rates. Apply master volume and
        # preamp once, after summing. Never normalise the songs independently.
        relative = 10 ** ((mix.track.gain_db - track.gain_db) / 20) if cfg.replaygain else 1.
        correction = 10 ** (mix.plan.gain_db / 20) - 1
        for i in range(0, len(out), len(self.curve)):
            block = out[i:i + len(self.curve)]
            phase = self.curve[:len(block)]
            weight = self.weights[:len(block)]
            other = self.incoming[:len(block), :self.channels]
            pos = offset + i
            if mix.stop is None:
                np.add(_FRAME_INDEX[:len(block)], pos, out=phase)
                phase *= (math.pi / 2) / (len(mix.head) - 1)
            else:
                # A live queue edit retracts the incoming preview smoothly.
                length = mix.limit(self.rate) - mix.stop
                np.subtract(mix.limit(self.rate) - pos - 1, _FRAME_INDEX[:len(block)], out=phase)
                phase *= math.pi / 2 * mix.stop / ((len(mix.head) - 1) * max(1, length - 1))
            np.cos(phase, out=weight)
            # Separate strided channels avoid NumPy allocating a temporary
            # stereo copy to broadcast a column of gains over the block.
            for channel in range(self.channels):
                block[:, channel] *= weight[:, 0]
            # Taper the matched level back to the next song's own level by
            # the handoff so the first solo frame cannot jump in volume.
            if correction:
                weight *= weight
                weight *= correction
                weight += 1
                np.sin(phase, out=phase)
                weight *= phase
            else:
                np.sin(phase, out=weight)
            if relative != 1:
                weight *= relative
            for channel in range(self.channels):
                np.multiply(mix.head[pos:pos + len(block), channel], weight[:, 0], out=other[:, channel])
            block += other
        self._scale(track, out, cfg)

    def _protect(self, out, lead=None, tail=None):
        # Only boosted, remixed or overlapping audio needs the soft knee.
        # Leave quieter samples alone and preserve stereo balance on peaks.
        for i in range(0, len(out), len(self.curve)):
            block = out[i:i + len(self.curve)]
            absolute = self.incoming[:len(block), :self.channels]
            np.abs(block, out=absolute)
            if absolute.max() > .94:
                peak = self.curve[:len(block)]
                np.maximum(absolute[:, :1], absolute[:, -1:], out=peak)
                gain = self.weights[:len(block)]
                # Ease the knee into and out of unprocessed PCM. A fixed
                # knee would step straight from 1.0 to .97 at a loud splice.
                left = 0 if lead is None else max(0, len(_RAMP) - lead - i)
                right = 0 if tail is None else max(0, len(_RAMP) - tail - (len(out) - i - len(block)))
                if left or right:
                    width = absolute[:, :1]
                    width.fill(.06)
                    if left:
                        width[:left] = self._knee[-left:][:len(block)]
                    if right:
                        np.minimum(width[-right:], self._knee[-right:][::-1][-len(block):], out=width[-right:])
                    np.subtract(1., width, out=gain)
                    np.maximum(peak, gain, out=peak)
                    np.subtract(peak, gain, out=gain)
                    gain += width
                    np.maximum(gain, 1e-12, out=gain)
                    width *= width
                    np.divide(width, gain, out=gain)
                    np.subtract(1., gain, out=gain)
                else:
                    np.maximum(peak, .94, out=peak)
                    np.subtract(peak, .88, out=gain)
                    np.divide(-.06 ** 2, gain, out=gain)
                    gain += 1
                gain /= peak
                for channel in range(self.channels):
                    block[:, channel] *= gain[:, 0]

    def _recover(self, out, filled, starved, underflow):
        # A real FIFO miss is different from intentional silence or EOF.
        # Taper available samples and bring back PCM over a very short ramp.
        # In particular, never advance the song clock over zero padding.
        length = max(2, round(self.rate * .0015))
        if underflow:
            self.recovery = 0
        if self.recovery is not None and filled:
            self._fade(out[:filled], self.recovery, length)
            self.recovery += filled
            if self.recovery >= length:
                self.recovery = None
        if starved:
            if filled:
                # A partial packet can end as early as frame one. Borrow
                # some of its zero padding rather than cutting to zero there.
                stop = max(filled, min(len(out), length))
                if stop > filled:
                    out[filled:stop] = out[filled - 1]
                self._fade(out[:stop][::-1], 0, min(length, stop))
            elif self.recovery is None and self.current.consumed:
                # No samples left to taper. Decay the last DAC value once.
                tail = out[:length]
                tail[:] = self.meter.buffer[self.meter.offset - 1, :self.channels]
                self._fade(tail[::-1], 0, len(tail))
            self.recovery = 0
        if starved or underflow:
            self.underruns += 1

    def callback(self, out, frames, timing, flags):
        self.last_callback = time.monotonic()
        try:
            self._render(out, frames, timing, flags)
        except Exception:
            # Never pass a partially written buffer to the audio device.
            out.fill(0)
            self.fault = "共享输出数据异常，已停止播放"
            raise sd.CallbackAbort
        if self.draining:
            raise sd.CallbackStop

    def _render(self, out, frames, timing, flags):
        paused = self.paused
        transition = self.transport
        releasing = transition and transition.target == 0
        if self.cancelled or (paused and not releasing):
            out.fill(0)
            return
        if releasing:
            frames = min(frames, transition.length - transition.done)
            if not frames:
                out.fill(0)
                return
        cfg = self.settings
        starved = False
        filled = 0
        while filled < frames:
            track = self.current
            mix = track.mix
            end = frames
            if mix:
                offset = track.consumed - mix.start
                if mix.stop is None and not mix.valid(track):
                    if offset <= 0:
                        track.mix = mix = None
                    else:
                        mix.stop = offset
                if mix:
                    end = min(frames, filled + mix.limit(self.rate) - offset)
            piece = out if not filled and end == len(out) else out[filled:end]
            count = track.copy_into(piece)
            if count:
                block = piece if count == len(piece) else piece[:count]
                if track.karaoke is not None:
                    self._sing(track, block, cfg)
                if mix:
                    before = min(count, max(0, -offset))
                    if before:
                        start = self._scale(track, block[:before], cfg)
                    if before < count:
                        self._blend(track, mix, offset + before, block[before:], cfg)
                    self._song_fade(track, block, cfg, mixing=True)
                    if before:
                        self._protect_solo(block[:before], start, track.vocal_cut)
                    if before < count:
                        remaining = mix.limit(self.rate) - offset - count
                        boosted = self.boosted
                        if remaining < len(_RAMP) and cfg.replaygain and mix.stop is None:
                            boosted = cfg.volume * 10 ** (cfg.gain_db(mix.track) / 20) > 1 or any(b > 0 for b in cfg.eq)
                        self._protect(block[before:], None if self.boosted else offset + before,
                                      None if boosted else remaining)
                else:
                    start = self._scale(track, block, cfg)
                    self._song_fade(track, block, cfg)
                    self._protect_solo(block, start, track.vocal_cut)
                filled += count
            if releasing or self.paused or self.cancelled:
                # Do not commit a prepared successor while pausing/skipping.
                break
            if mix and track.consumed >= mix.start + mix.limit(self.rate):
                if mix.valid(track):
                    nxt = mix.track
                    nxt.queue = mix.rest
                    nxt.consumed = mix.skip + len(mix.head)
                    nxt.intro = 0
                    nxt.slot = mix.request[1]
                    # Both clocks advanced together. The player credits this
                    # once, leaving out skipped silence on either side.
                    nxt.mixed_from = (track.position(self.rate), nxt.position(self.rate))
                    self.current = nxt
                    if cfg.replaygain and track.gain_db != nxt.gain_db:
                        # The incoming mix already used its own ReplayGain.
                        # Carry any *master* ramp across the handoff once.
                        self.ramp[self.ramp_pos:] *= 10 ** ((nxt.gain_db - track.gain_db) / 20)
                        self.last_gain = cfg.volume * 10 ** (cfg.gain_db(nxt) / 20)
                track.mix = None
                continue
            if filled == frames:
                break
            if track.queue:
                # The producer may have appended during NumPy's gain pass.
                continue
            if not track.eof:
                starved = True
                break
            nxt = track.following
            request, slot = track.next_request
            if nxt is None or request != (nxt.path, nxt.gain_db):
                self.draining = True
                break
            # Commit the same snapshot we checked. Never wait for the player
            # or look up the mutable queue from the output callback.
            nxt.slot = slot
            self.current = nxt
        advance = None
        if transition and transition.done < transition.length:
            self._fade(out[:filled], transition.done, transition.length, transition.start, transition.target)
            advance = min(transition.length, transition.done + filled)
            if releasing and filled < frames:
                if self.current.eof:
                    advance = transition.length
                else:
                    starved = True
        if filled < len(out):
            out[filled:].fill(0)
        if starved or flags.output_underflow or self.recovery is not None:
            self._recover(out, filled, starved, flags.output_underflow)
        # PortAudio can ask for several blocks before any sound is audible.
        # Keep the lyric clock aligned with the DAC instead of the queue head.
        delay = timing.outputBufferDacTime - timing.currentTime
        deadline = (time.perf_counter() + min(0.5, max(0.0, delay)) + filled / self.rate
                    if filled else self.dac_until)
        out.clip(-1, 1, out=out)
        self.meter.write(out)
        # Publish once after all blocks finish, including any gapless handoff.
        self.clock = (self.current, self.current.consumed, deadline)
        if self.cancelled or (self.paused and not self.transport):
            out.fill(0)
        # The worker can drop the transport as soon as a release completes.
        # Signal it only after the last block is final, or it can be silenced.
        if advance is not None:
            transition.done = advance


class _Producer:
    """Own exactly one open decoder, optionally reading ahead into the next track."""

    def __init__(self, session):
        self.session = session
        self.track = session.current
        self.decoder = _decode(self.track, session)
        self.failed = None
        self.mix_buffers = None

    def close(self):
        self.decoder.close()

    def _buffer_limit(self, current, track):
        """Read ahead only around a planned overlap. A miss stays gapless."""
        rate = self.session.rate
        normal = rate // 4
        plan = current.mix_plan
        if not plan or current.mix or current.outro or not current.duration:
            return normal
        start = round((plan.start - current.start) * rate)
        length = round(plan.length * rate)
        skip = round(getattr(plan, "skip", 0) * rate)
        # Get both windows ready before the usual song-end fade starts.
        lead = (start - current.consumed) / rate
        if (lead < .05 or lead > 1.5 + self.session.settings.fadeOutMs / 1000 or length < 2
                or current.duration - plan.start > 12):
            return normal
        if current is track:
            return 20 * rate
        if (current.produced < start + max(2, length - rate // 20)
                or track.duration and round(track.duration * rate) < skip + length + normal):
            return normal
        length = min(length, current.produced - start)
        limit = skip + length + normal
        if track.produced >= limit and not track.consumed:
            # Only the producer decodes, and the FIFO won't grow again until
            # the handoff. Keep a small buffer beyond the overlapping part.
            request = current.next_request
            split = skip + length
            data = np.concatenate(tuple(track.queue))
            preview = _Overlap(plan, track, request, start, data[skip:split], deque([data[split:].copy()]), skip)
            if (preview.valid(current) and current is self.session.current and current.consumed < start
                    and not current.outro and not track.consumed):
                # Release the two potentially large PCM buffers on the decoder
                # thread, not during the callback that hands off the queue.
                self.mix_buffers = (preview, track.queue)
                current.mix = preview
        return limit

    def fill(self):
        session = self.session
        current = session.current
        if self.mix_buffers and session.clock[0].mix is not self.mix_buffers[0]:
            self.mix_buffers = None
        request = current.request
        if self.track is not current and request != (self.track.path, self.track.gain_db):
            # A queue edit invalidated the prefetch. The callback checks the
            # request again before committing any transition.
            self.close()
            current.following = None
            self.track = current
        try:
            if self.track.eof:
                if self.track is not current or not request or self.failed == request:
                    return False
                self.track = _Track(*request, transitions=current.transitions + 1)
                self.decoder = _decode(self.track, session)
                next(self.decoder)  # metadata
            track = self.track
            if track.produced - track.consumed >= self._buffer_limit(current, track):
                return False
            block = next(self.decoder, None)
            if block is None:
                if not track.produced and not track.start and not session.cancelled:
                    raise ValueError("没有可解码的音频数据")
                if not session.cancelled:
                    track.duration = track.start + track.produced / session.rate
                track.eof = True
            else:
                track.queue.append(block)
                track.produced += len(block)
                if track is not current:
                    current.following = track
            return True
        except Exception:
            if self.track is session.current:
                raise
            # A bad look-ahead file must never truncate the current song.
            self.close()
            self.failed = request
            current.following = None
            self.track = current
            return False


class _SharedTarget:
    """One WASAPI callback. Publish a primed session in a single pointer swap."""

    def __init__(self, session, latency):
        self.rate, self.channels = session.rate, session.channels
        self.device_policy = session.settings.device
        self.session = session
        self.latency_hint = latency

    @property
    def settings(self):
        return self.session.settings

    def callback(self, out, frames, timing, flags):
        # Never acquire the transport lock, call into COM, or read the disk here.
        self.session.callback(out, frames, timing, flags)


class _Output:
    """Decoder-thread ownership of one device claim and its matching stream."""

    def __init__(self):
        self.resources = ExitStack()
        self.stream = self.target = self.device = None
        self.check_at = 0
        self.safe_route = None

    def close(self):
        self.stream = self.target = self.device = None
        self.resources.close()

    def reusable(self, session):
        if not self.target or not self.stream or session is None or session.paused or session.refresh_output:
            return False
        old = self.target.session
        if old.underruns >= 2:
            self.safe_route = old.route
        if (not old.cancelled or old.draining or old.fault or old.output_issue
                or self.target.device_policy != session.settings.device
                or (self.safe_route == old.route and self.target.latency_hint < .05)
                or time.monotonic() >= self.check_at):
            return False
        try:
            return self.stream.active
        except (OSError, sd.PortAudioError):
            return False

    def claim(self, session):
        if self.reusable(session):
            session.route = self.target.session.route
            return self.device
        self.close()
        selected = _select(session.settings)
        route = _route(selected)
        if session.route is not None and session.route != route:
            # Resuming a paused decoder with buffered PCM at a different rate.
            raise _RouteChanged
        session.route = route
        self.device = self.resources.enter_context(_claim_output(selected, session.refresh_output))
        session.refresh_output = False
        return self.device

    def start(self, session):
        if self.stream:
            self.target.session = session
            return self.stream
        # Only persistent Windows endpoint IDs are safe across session changes.
        # A legacy numeric index may point to a completely different device.
        if isinstance(session.route[0], str) and "WASAPI" in self.device["api"]:
            hint = .05 if self.safe_route == session.route else .02
            self.target = _SharedTarget(session, hint)
        try:
            self.stream = self.resources.enter_context(closing(_open_stream(self.target or session, self.device)))
            if not session.cancelled and not session.paused:
                self.stream.start()
        except (_OutputUnavailable, sd.PortAudioError):
            if self.target:
                self.safe_route = session.route
            raise
        self.check_at = time.monotonic() + _OUTPUT_POLL
        return self.stream


class Engine:
    """Non-blocking, thread-safe transport. Time is in seconds, gain is in dB."""

    def __init__(self):
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._settings = _Settings()
        self._session = None
        self._retiring = None
        self._last_devices = []
        self._output = _Output()
        self._closed = False
        self._worker = threading.Thread(target=self._loop, name="PCM decoder", daemon=True)
        self._worker.start()

    def devices(self):
        try:
            self._last_devices = _outputs()
        except _ProbeFailed:
            pass
        return self._last_devices

    def _cancel_tail(self):
        if self._retiring:
            self._retiring.cancelled = True
            self._retiring = None

    def _publish(self, session, *, manual=False):
        old = self._session
        if not manual:
            self._cancel_tail()
        if old:
            if manual and old.settings.fadeOutMs and not old.paused:
                # A manual skip must stay responsive even with a five-second
                # song ending. This release envelope never mixes two clocks.
                old.suspend(150)
                if old.transport:
                    self._cancel_tail()
                    self._retiring = old
            if self._retiring is not old:
                old.cancelled = True
        self._session = session
        if old and old.current.karaoke and (not session or old.current.karaoke is not session.current.karaoke):
            old.current.karaoke.disable()
        self._wake.set()

    def load(self, path: str, paused: bool = False, position: float = 0, gain_db: float = 0):
        with self._lock:
            if self._closed:
                raise RuntimeError("播放引擎已关闭")
            self._publish(_Session(_Track(path, gain_db, position), bool(paused), self._settings),
                          manual=not paused)

    def prepare(self, path: str | None, gain_db: float = 0):
        self.prepare_slot(path, gain_db, None, None)

    def prepare_slot(self, path, gain_db, slot, expected):
        """Publish a successor only for the track the caller observed."""
        with self._lock:
            if not self._session:
                return True
            track = self._session.current
            if expected is not None and track.transitions != expected:
                return False
            request = (os.fsdecode(path), _clamp(gain_db, -40, 24)) if path else None
            if track.next_request != (request, slot):
                track.mix_plan = None
            track.next_request = request, slot
            self._wake.set()
            return track is self._session.current

    def set_mix_plan(self, plan, expected, slot):
        """Accept a plan only for the same pair of queue occurrences."""
        with self._lock:
            if not self._session:
                return False
            track = self._session.current
            if track.transitions != expected:
                return False
            if plan is not None and (
                not track.request or slot != track.next_request[1] or not 0 <= plan.start <= 1e9
                or not .1 <= plan.length <= 8 or not 0 <= getattr(plan, "skip", 0) <= 4
                or not -12 <= plan.gain_db <= 12
            ):
                return False
            if track.mix_plan != plan:
                track.mix_plan = plan
                self._wake.set()
            return track is self._session.current

    def _restart(self, at=None, paused=None):
        old = self._session
        track, position = old.playhead()
        restarting = at is None
        if at is None:
            at = position
        new = _Track(track.path, track.gain_db, at, track.transitions)
        if not (old.ended or old.error):
            new.karaoke = track.karaoke
        new.next_request = track.next_request
        new.mix_plan = track.mix_plan
        new.slot = track.slot
        if restarting:
            new.mixed_from = track.mixed_from
        new.duration = track.duration
        new.source_rate = track.source_rate
        if paused is None:
            paused = old.paused
        self._publish(_Session(new, paused, self._settings))
        if new.karaoke:
            new.karaoke.reposition()

    def pause(self, paused: bool):
        with self._lock:
            if paused:
                self._cancel_tail()
            session = self._session
            if not session:
                return
            if session.output_issue:
                self._restart(paused=paused)
            elif not paused and (session.ended or session.draining or session.error):
                self._restart(0 if session.ended or session.draining else None, False)
            else:
                if not paused and session.paused and not session.rate:
                    session.loading = True
                if paused and not session.paused:
                    session.suspend()
                elif not paused and session.paused:
                    session.resume()
                self._wake.set()

    def seek(self, seconds):
        with self._lock:
            if self._session:
                self._restart(seconds)

    def stop(self):
        with self._lock:
            self._publish(None)

    def close(self):
        with self._lock:
            self._closed = True
            self._publish(None)
        self._worker.join(timeout=2)

    def set_vocals(self, path, level, pack, runtime=None):
        """Follow the current occurrence through seeks without replacing the output stream."""
        from .karaoke import Karaoke

        if type(level) is not int or not 0 <= level <= 100:
            raise ValueError("人声音量应在 0% 到 100% 之间")
        with self._lock:
            session = self._session
            if not session or session.current.path != os.fsdecode(path):
                raise ValueError("歌曲已切换，请重新选择")
            if session.error or session.ended or session.draining:
                raise ValueError("请重新播放歌曲后再开启伴奏跟唱")
            track = session.current
            if not track.karaoke:
                if level == 100:
                    return None
                track.karaoke = Karaoke(lambda: self._session, pack, runtime)
            track.karaoke.change(level)
            return track.karaoke.status(session, track.position(session.rate))

    def configure(self, options: dict):
        with self._lock:
            before = self._settings
            after = self._settings = before.changed(options)
            if self._retiring:
                self._retiring.settings = after
            if self._session:
                if options.get("pureListening") and self._session.current.karaoke:
                    self._session.current.karaoke.disable()
                    self._session.current.karaoke = None
                    self._session.current.vocal_cut = 0.
                if before.device != after.device and not self._session.ended:
                    self._restart()
                else:
                    self._session.settings = after

    def status(self):
        return self._status(meters=True)

    def transport_status(self):
        """Playback clock and session state without a redundant stereo FFT."""
        return self._status(meters=False)

    def _status(self, *, meters):
        with self._lock:
            session = self._session
            # Snapshot once. Frame consumption can advance while the callback
            # still owns the block, before its delivery deadline is known.
            track, position = session.playhead() if session else (None, 0.)
            active = bool(
                session
                and session.rate
                and not (session.loading or session.paused or session.ended or session.error or session.output_issue)
            )
            # The button changes immediately, but lyrics and the resume point
            # follow the audible tail until the shared stream has drained.
            fading = bool(session and session.paused and session.transport and
                          session.transport.target == 0 and not session.error)
            result = dict(
                path=track.path if track else "",
                transitions=track.transitions if track else 0,
                _slot=track.slot if track else None,
                position=position,
                duration=track.duration if track else 0.0,
                playing=active,
                fadingOut=fading,
                loading=bool(session and session.loading),
                ended=bool(session and session.ended),
                error=(session.error or session.output_issue or session.vocal_issue) if session else "",
                outputWaiting=bool(session and session.output_issue and not session.error),
                sampleRate=session.rate if session else 0,
                sourceRate=track.source_rate if track else 0,
                device=session.device if session else "",
                outputFormat="float32" if active else "",
                outputChannels=session.channels if active else 0,
                outputLatency=round(session.latency * 1000) if active else 0,
                volume=self._settings.volume,
                effectiveGain=self._settings.gain_db(track),
                underruns=session.underruns if session else 0,
            )
            mix = track.mix if track else None
            if track and track.karaoke:
                result["karaoke"] = track.karaoke.status(session, position)
            if mix and mix.valid(track) and position >= mix.plan.start:
                result.update(_mixSlot=mix.request[1],
                              mixProgress=min(1., (position - mix.plan.start) * session.rate / len(mix.head)))
            if track and track.mixed_from:
                result["_mixEnd"], result["_mixedSeconds"] = track.mixed_from
        if not meters:
            return result
        if active:
            peaks, levels = session.meter.read(session.rate)
        else:
            peaks, levels = [0.0, 0.0], [0.0] * 64
        result.update(peak=max(peaks), channelPeaks=peaks, spectrum=levels)
        return result

    def _wait(self, timeout=None):
        self._wake.wait(timeout)
        self._wake.clear()

    def _loop(self):
        # PortAudio initializes COM only on the importing thread. WASAPI
        # stream creation also needs COM on the thread calling start().
        com = os.name == "nt" and ctypes.windll.ole32.CoInitializeEx(None, 0) >= 0
        try:
            while not self._closed:
                session = self._session
                if not session or session.ended or session.error:
                    self._output.close()
                    self._wait()
                    continue
                try:
                    self._play(session)
                except _RouteChanged:
                    with self._lock:
                        if self._session is session and not session.cancelled:
                            self._restart()
                except Exception as exc:
                    if not session.fault and (isinstance(exc, _OutputUnavailable)
                                              or sd is not None and isinstance(exc, sd.PortAudioError)):
                        self._recover_output(session, exc)
                    else:
                        if session.fault:
                            session.paused = True
                        session.error = _message(exc)
                        session.loading = False
                finally:
                    with self._lock:
                        if self._retiring is session:
                            self._retiring = None
        finally:
            self._output.close()
            if com:
                ctypes.windll.ole32.CoUninitialize()

    def _recover_output(self, session, error):
        # A disappearing sink can stop callbacks before Windows publishes
        # its replacement. Keep the audible clock still, even over long gaps.
        with self._lock:
            if session is not self._session or session.cancelled:
                return
            if session.paused:
                self._restart(paused=True)
                return
            _, session.wait_position = session.playhead()
            session.output_issue = str(error) if isinstance(error, _OutputUnavailable) else "音频输出已断开，正在重连"
            session.loading = False
        # On ordinary unplug the replacement may be available immediately.
        # Don't keep rebuilding PortAudio if a driver is busy (e.g. another
        # program has exclusive access). Still notice a new route promptly.
        delay = 0.12 if session.last_callback else _OUTPUT_POLL
        retry_at = time.monotonic() + session.retry_delay
        while not session.cancelled:
            self._wait(delay)
            if session.cancelled:
                return
            delay = _OUTPUT_POLL
            try:
                device = _select(session.settings)
            except _OutputUnavailable:
                continue
            if time.monotonic() < retry_at and session.route == _route(device):
                continue
            with self._lock:
                if session is self._session and not session.cancelled:
                    self._restart()
                    self._session.refresh_output = True
                    self._session.output_issue = session.output_issue
                    self._session.retry_delay = min(5, 2 * session.retry_delay + _OUTPUT_POLL)
                return

    @contextmanager
    def _claim_stream(self, session):
        sink = self._output
        try:
            if not sink.reusable(session):
                sink.close()
            yield sink
        finally:
            if not sink.reusable(self._session):
                sink.close()

    def _play(self, session):
        with self._claim_stream(session) as sink:
            with closing(_Producer(session)) as producer:
                next(producer.decoder)  # only read metadata until playback starts
                stream = None
                while not session.cancelled:
                    if session.fault:
                        raise RuntimeError(session.fault)
                    if session.paused and not session.draining:
                        tail = session.transport
                        if (stream and tail and tail.target == 0 and tail.done < tail.length and stream.active
                                and time.monotonic() < session.release_until):
                            track = session.current
                            if (session is self._session and not track.eof
                                    and track.produced - track.consumed < tail.length - tail.done
                                    and producer.fill()):
                                continue
                            self._wait(0.005)
                            continue
                        if not session.paused:
                            continue
                        if stream:
                            stream.stop()
                            sink.close()
                            stream = None
                        with self._lock:
                            if session is not self._session:
                                return
                            session.dac_until = 0.0
                            if not session.paused:
                                continue
                            session.transport = None
                            session.loading = False
                        self._wait()
                        continue
                    if stream is None:
                        session.loading = True
                        device = sink.claim(session)
                        session.channels = device["channels"]
                        session.device = device["name"]
                        session.rate = device["sampleRate"]
                        if session.current.start and not session.current.consumed and session.settings.fadeInMs:
                            # A live seek uses a short de-click ramp. Playing
                            # from a paused seek or saved position uses the
                            # same fade-in as any other resume.
                            ms = session.settings.fadeInMs
                            length = session._transport_frames(ms if session.resuming else min(30, ms))
                            session.transport = _Transition(length, 0.0, 1.0)
                        # Prime before opening the device. A short track can
                        # finish during priming, so prefetch its successor too.
                        initial = session.current
                        prime = int(.10 * session.rate)
                        while not session.cancelled and not session.paused and producer.fill():
                            if (not initial.mix_plan and initial.produced - initial.consumed >= prime
                                    and initial.duration - initial.position(session.rate) > .35):
                                break
                        singing = initial.karaoke
                        if singing and singing.level < 100:
                            singing.prime(session)
                            if initial.vocal_cut and not session.transport and not initial.consumed:
                                session.recovery = 0
                        if session.cancelled or session.paused:
                            sink.close()
                            continue
                        started = time.monotonic()
                        stream = sink.start(session)
                        if session.cancelled or session.paused:
                            sink.close()
                            stream = None
                            continue
                        session.latency = getattr(stream, "latency", 0.0)
                        session.output_issue = ""
                        session.retry_delay = 0.0
                        session.loading = False
                    if not session.draining and producer.fill():
                        continue
                    if not stream.active:
                        if session.cancelled or (session.paused and not session.draining):
                            continue
                        if session.fault:
                            raise RuntimeError(session.fault)
                        if not session.draining:
                            raise _OutputUnavailable("音频输出已断开，正在重连")
                        break
                    now = time.monotonic()
                    if now >= sink.check_at:
                        sink.check_at = now + _OUTPUT_POLL
                        if session.underruns >= 2:
                            # Give a busy system more headroom at the next open.
                            # Never tear down a healthy stream in mid-song.
                            sink.safe_route = session.route
                        if now - max(started, session.last_callback) > _CALLBACK_TIMEOUT:
                            if session.draining:
                                break
                            raise _OutputUnavailable("音频设备无响应，正在重连")
                        if not session.draining:
                            try:
                                if _route(_select(session.settings)) != session.route:
                                    raise _RouteChanged
                            except _ProbeFailed:
                                pass
                    self._wait(0.016)
        # Publishing "ended" allows the player to start the next track.
        # Even a stalled driver must have relinquished the old stream first.
        if not session.cancelled and session.draining:
            session.ended = True


def _message(exc):
    if isinstance(exc, FileNotFoundError):
        return "找不到音频文件，请检查磁盘连接或重新扫描曲库"
    if isinstance(exc, PermissionError):
        return "无法读取音频文件，请检查访问权限"
    if isinstance(exc, av.FFmpegError):
        return "无法解码，请检查文件是否完整、格式是否受支持"
    if sd is not None and isinstance(exc, sd.PortAudioError):
        return "音频设备启动失败，请检查连接或切换输出"
    return f"无法播放 · {exc}"


def _open_stream(session, device):
    """Send interleaved Float32 PCM at the selected device's shared mix rate."""
    try:
        return sd.OutputStream(
            device=device["id"],
            channels=session.channels,
            samplerate=session.rate,
            dtype="float32",
            blocksize=0,
            latency=getattr(session, "latency_hint", .05),
            extra_settings=sd.WasapiSettings(auto_convert=True)
            if "WASAPI" in device["api"]
            else None,
            callback=session.callback,
        )
    except sd.PortAudioError as exc:
        raise _OutputUnavailable("无法打开音频设备，正在重试，可在调音台切换输出") from exc
