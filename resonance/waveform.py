"""Local peak and RMS overviews. Run in a worker, never the playback callback."""

from __future__ import annotations

from hashlib import blake2s
from itertools import chain
import os
from pathlib import Path
import struct
import tempfile
import time
from zlib import crc32

import av
import numpy as np

from .audio_source import open_audio


_BINS = 640
_BUFFER = _BINS * 128  # Progressive reduction, 320 KiB for peaks or 960 KiB for RMS.
_CHUNK = 16384
_MAX_SECONDS = 20 * 60
_MAX_VALUES = 180_000_000  # Includes channels, to bound work for high-rate sources.
_DEADLINE = 8.0
_HEADER = struct.Struct("<4sqqI")
_VERSION = b"WFP1"


def _overview(path: Path, *, rms=False) -> list[float]:
    deadline = time.monotonic() + _DEADLINE
    with (
        open_audio(path) as source,
        av.open(
            source, options={"protocol_whitelist": "pipe,fd"}, metadata_errors="replace"
        ) as container,
    ):
        if not container.streams.audio:
            return []
        stream = container.streams.audio[0]
        stream.codec_context.thread_count = 1
        if stream.duration is not None and stream.time_base:
            seconds = float(stream.duration * stream.time_base)
        else:
            seconds = (container.duration or 0) / av.time_base
        expected = seconds * stream.codec_context.sample_rate * stream.codec_context.channels
        if seconds > _MAX_SECONDS or expected > _MAX_VALUES:
            return []

        # Keep the original sample rate and all channels. A stereo downmix
        # would cancel anti-phase signals and hide their peaks and energy.
        converter = av.AudioResampler(format="flt", frame_size=_CHUNK, threads=1)
        combine = np.add if rms else np.maximum
        envelope = np.empty(_BUFFER, dtype=np.float64 if rms else np.float32)
        # Energy and sample count must be reduced separately. A short final
        # block cannot be weighted like a full block, nor can RMSs be averaged.
        counts = np.empty(_BUFFER, dtype=np.int32) if rms else None
        stride, used, total = 1, 0, 0
        elapsed = 0.0
        for frame in chain(container.decode(stream), (None,)):
            if time.monotonic() > deadline:
                return []
            for block in converter.resample(frame):
                channels = len(block.layout.channels)
                total += block.samples * channels
                elapsed += block.samples / block.sample_rate
                if total > _MAX_VALUES or elapsed > _MAX_SECONDS:
                    return []
                while used + (block.samples + stride - 1) // stride > _BUFFER:
                    # Chunk sizes are powers of two, so partial groups only
                    # occur at EOF. Keep the last peak if a codec splits early.
                    if used % 2:
                        envelope[used] = 0
                        if rms:
                            counts[used] = 0
                        used += 1
                    envelope[: used // 2] = combine.reduce(envelope[:used].reshape(-1, 2), axis=1)
                    if rms:
                        counts[: used // 2] = counts[:used].reshape(-1, 2).sum(axis=1)
                    used //= 2
                    stride *= 2
                raw = block.to_ndarray().reshape(-1)
                samples = np.square(raw, dtype=np.float64) if rms else np.abs(raw)
                count, tail = divmod(block.samples, stride)
                width = stride * channels
                if count:
                    full = samples[: count * width].reshape(count, width)
                    envelope[used : used + count] = combine.reduce(full, axis=1)
                    if rms:
                        counts[used : used + count] = width
                    used += count
                if tail:
                    envelope[used] = combine.reduce(samples[count * width :])
                    if rms:
                        counts[used] = tail * channels
                    used += 1
    if not used:
        return []
    starts = np.arange(_BINS) * used // _BINS
    values = combine.reduceat(envelope[:used], starts)
    if rms:
        values = np.sqrt(values / np.add.reduceat(counts[:used], starts))
        np.nan_to_num(values, copy=False, nan=0, posinf=0)
        # Apply a single linear gain per track. Silence remains exactly zero.
        maximum = values.max()
        if maximum > 0:
            values /= maximum
    else:
        np.nan_to_num(values, copy=False, nan=0, posinf=1)
    return np.clip(values, 0, 1).astype(np.float32, copy=False).tolist()


def _read(cache: Path, signature: tuple[int, int]) -> list[float]:
    try:
        with cache.open("rb") as stream:
            version, stamp, size, checksum = _HEADER.unpack(stream.read(_HEADER.size))
            if version != _VERSION or (stamp, size) != signature:
                return []
            data = stream.read(_BINS * 4 + 1)
        if len(data) != _BINS * 4 or crc32(data) != checksum:
            return []
        peaks = np.frombuffer(data, dtype="<f4")
        if np.all((peaks >= 0) & (peaks <= 1)):
            return peaks.tolist()
    except (OSError, struct.error):
        pass
    return []


def _write(cache: Path, signature: tuple[int, int], peaks: list[float]) -> None:
    cache.parent.mkdir(exist_ok=True, parents=True)
    data = np.asarray(peaks, dtype="<f4").tobytes()
    tmp = tempfile.NamedTemporaryFile(dir=cache.parent, delete=False)
    try:
        with tmp:
            tmp.write(_HEADER.pack(_VERSION, *signature, crc32(data)))
            tmp.write(data)
        os.replace(tmp.name, cache)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _signature(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_mtime_ns, info.st_size


def waveform(path: str, cache_dir: str, *, rms=False) -> list[float]:
    """Return 640 full-scale peaks or track-normalized RMS values; [] if unavailable."""
    try:
        audio = Path(path)
        if not audio.is_file():
            return []
        signature = _signature(audio)
        key = os.fsencode(os.path.normcase(os.path.abspath(audio)))
        suffix = ".rms.wfp" if rms else ".wfp"
        cache = Path(cache_dir) / (blake2s(key, digest_size=16).hexdigest() + suffix)
        cached = _read(cache, signature)
        if cached:
            return cached
        peaks = _overview(audio, rms=rms)
        if not peaks or _signature(audio) != signature:
            return []
        try:
            _write(cache, signature, peaks)
        except (OSError, struct.error):
            pass  # A read-only cache should not prevent displaying valid peaks.
        return peaks
    except (
        OSError,
        av.FFmpegError,
        ValueError,
        TypeError,
        ArithmeticError,
        LookupError,
        AttributeError,
        RuntimeError,
    ):
        return []
