"""Prepare local audio for playback and publish authorized downloads without overwrites."""

import os
import re
import stat
import tempfile
from concurrent.futures import CancelledError
from contextlib import contextmanager
from fractions import Fraction
from io import BytesIO
from itertools import chain
from pathlib import Path

import av
from mutagen import MutagenError
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image


class ExportError(RuntimeError):
    """An export failure suitable for showing in the online page."""


def _check(cancel):
    if cancel.is_set():
        raise CancelledError()


def _tag(text):
    return re.sub(r"[\x00-\x1f\ud800-\udfff]", " ", text).strip()[:2048]


def safe_name(text: str) -> str:
    """A title or artist from a remote response must remain one Windows path component."""
    text = re.sub(r'[<>:"/\\|?*\u202a-\u202e\u2066-\u2069]', " ", _tag(text))
    name = " ".join(text.split()).strip(". ")
    if re.fullmatch(
        r"con|conin\$|conout\$|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]",
        name.partition(".")[0].strip(),
        re.IGNORECASE,
    ):
        name = "_" + name
    # Count UTF-16 code units, allowing room for a duplicate suffix and extension.
    return (
        name.encode("utf-16-le")[:310].decode("utf-16-le", "ignore").rstrip(". ")
        or "B站视频"
    )


def _jpeg(cover):
    # bili_source supplies sanitized JPEGs. An unavailable cover is optional for audio.
    if cover:
        try:
            with Image.open(BytesIO(cover), formats=["JPEG"]) as image:
                image.verify()
                return cover
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return b""


def _encode(container, stream, output, mp3, tick):
    codec = "libmp3lame" if mp3 else "aac"
    rate = min(av.Codec(codec, "w").audio_rates, key=lambda hz: abs(hz - stream.rate))
    layout = "mono" if stream.channels == 1 else "stereo"
    audio = output.add_stream(codec, rate=rate, layout=layout, format="fltp")
    if mp3:
        audio.codec_context.flags |= av.codec.context.Flags.qscale
        audio.codec_context.global_quality = 1
    else:
        audio.bit_rate = 128000 if layout == "mono" else 256000
    converter = av.AudioResampler(format="fltp", layout=layout, rate=rate, threads=1)
    cursor = 0
    clock = Fraction(1, rate)
    for frame in chain(container.decode(stream), (None,)):
        if frame is not None:
            tick(frame.pts)
            # Generate a continuous audio clock even if a video had a nonzero origin.
            frame.pts = None
        for converted in converter.resample(frame):
            # An explicit clock lets the MP4 muxer signal AAC encoder delay.
            converted.pts = cursor
            converted.time_base = clock
            cursor += converted.samples
            yield from audio.encode(converted)
    yield from audio.encode(None)


def _remux(container, stream, output, tick):
    audio = output.add_stream_from_template(stream)
    origin = stream.start_time or 0
    for packet in container.demux(stream):
        if not packet.size:
            continue
        tick(packet.pts)
        if packet.pts is not None:
            packet.pts -= origin
        if packet.dts is not None:
            packet.dts -= origin
        packet.stream = audio
        yield packet


def _write(source, handle, mp3, title, artist, cancel, report):
    # FFmpeg only receives file objects. Do not resolve any nested URLs or paths.
    with (
        source.open("rb") as src,
        av.open(
            src, options={"protocol_whitelist": "pipe,fd"}, metadata_errors="replace"
        ) as container,
    ):
        if not container.streams.audio:
            raise ExportError("这个分 P 没有可播放的音轨。")
        stream = container.streams.audio[0]
        if not stream.time_base or not stream.rate or not stream.channels:
            raise ExportError("音频参数不完整，无法读取这一分 P。")
        total = (
            stream.duration
            or (container.duration or 0) / av.time_base / stream.time_base
        )
        last = 0

        def tick(pts):
            nonlocal last
            _check(cancel)
            if pts is not None and total > 0:
                fraction = min(0.98, (pts - (stream.start_time or 0)) / total)
                if fraction >= last + 0.005:
                    last = fraction
                    report(fraction)

        with av.open(handle, mode="w", format="mp3" if mp3 else "ipod") as output:
            output.metadata.update(title=_tag(title), artist=_tag(artist))
            if not mp3 and stream.codec_context.name == "aac":
                packets = _remux(container, stream, output, tick)
            else:
                packets = _encode(container, stream, output, mp3, tick)
            count = 0
            for count, packet in enumerate(packets, 1):
                _check(cancel)
                output.mux(packet)
            if not count:
                raise ExportError("没有读到有效音频，请换一个分 P。")


def prepare(
    source: Path, dest: Path, *, title: str, artist: str, cover: bytes, cancel, report
) -> None:
    """Create a fresh audio-only file. Do not copy old tags, chapters or album art."""
    _check(cancel)
    suffix = dest.suffix.lower()
    if suffix not in (".m4a", ".mp3"):
        raise ExportError("请选择 M4A 或 MP3 格式。")
    created = complete = False
    try:
        report(0.0)
        _check(cancel)
        with dest.open("xb") as handle:
            created = True
            _write(source, handle, suffix == ".mp3", title, artist, cancel, report)
        _check(cancel)
        if image := _jpeg(cover):
            if suffix == ".mp3":
                tags = ID3(dest)
                tags.add(APIC(mime="image/jpeg", type=3, data=image))
                tags.save(dest, v2_version=3)
            else:
                tags = MP4(dest)
                tags["covr"] = [MP4Cover(image, imageformat=MP4Cover.FORMAT_JPEG)]
                tags.save()
        report(1.0)
        _check(cancel)
        complete = True
    except FileExistsError as exc:
        raise ExportError("目标文件已存在，请更换文件名。") from exc
    except (av.FFmpegError, MutagenError, ValueError, OverflowError, OSError) as exc:
        _check(cancel)
        raise ExportError(
            "无法生成音频，请检查音轨是否完整、目录权限和剩余空间。"
        ) from exc
    finally:
        if created and not complete:
            dest.unlink(missing_ok=True)


@contextmanager
def _staging(folder):
    if (
        not folder.is_absolute()
        or folder.drive.startswith("\\\\")
        or ".." in folder.parts
    ):
        raise ExportError("请选择本机保存目录。")
    try:
        if len(str(folder).encode("utf-16-le")) // 2 > 230:
            raise ExportError("保存路径过长，请更换较短的目录。")
        folder.mkdir(parents=True, exist_ok=True)
        attrs = getattr(folder.lstat(), "st_file_attributes", 0)
        if folder.is_symlink() or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ExportError("歌手文件夹为链接或挂载点，请更换保存位置。")
        with tempfile.TemporaryDirectory(
            dir=folder, prefix=".otora-", ignore_cleanup_errors=True
        ) as tmp:
            yield Path(tmp)
    except OSError as exc:
        raise ExportError("无法保存文件，请检查目录权限和剩余空间。") from exc


def file_stem(folder, title):
    limit = 240 - len(str(folder).encode("utf-16-le")) // 2
    if limit < 10:
        raise ExportError("保存路径过长，请更换较短的目录。")
    return (
        safe_name(title)
        .encode("utf-16-le")[: limit * 2]
        .decode("utf-16-le", "ignore")
        .rstrip(". ")
    )


def _publish(src, folder, title):
    stem = file_stem(folder, title)
    for n in range(1, 10001):
        dest = folder / (stem + (f" ({n})" if n > 1 else "") + src.suffix)
        try:
            if os.name == "nt":
                src.rename(dest)  # Windows rename fails on collision.
            else:
                os.link(src, dest)
            return dest
        except FileExistsError:
            continue
    raise ExportError("重名文件过多，请更换保存目录。")


def save_audio(
    source: Path,
    folder: Path,
    *,
    title: str,
    artist: str,
    cover: bytes,
    fmt: str,
    cancel,
    report,
) -> Path:
    _check(cancel)
    if fmt not in ("m4a", "mp3"):
        raise ExportError("请选择 M4A 或 MP3 格式。")
    with _staging(folder) as tmp:
        out = tmp / f"track.{fmt}"
        prepare(
            source,
            out,
            title=title,
            artist=artist,
            cover=cover,
            cancel=cancel,
            report=report,
        )
        _check(cancel)
        return _publish(out, folder, title)


def save_cover(cover: bytes, folder: Path, title: str) -> Path:
    if not _jpeg(cover):
        raise ExportError("这个投稿暂时没有可用封面。")
    with _staging(folder) as tmp:
        out = tmp / "cover.jpg"
        out.write_bytes(cover)
        return _publish(out, folder, title)
