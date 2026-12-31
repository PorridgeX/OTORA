"""Read-only local input shared by playback and audio analysis."""

from contextlib import closing, contextmanager
from pathlib import Path

from .bili_buffer import buffer_for


def decode_progressive(container, stream, start):
    """Seek within a growing AAC/MP4 by demuxing past unneeded packets.

    A native seek could probe the missing trailer. Keep the stream sequential,
    but give AAC the same half-second preroll as a normal indexed local seek.
    """
    codec = stream.codec_context
    if (start <= .5 or codec.name != "aac" or codec.profile != "LC"
            or not stream.time_base or stream.start_time is None
            or "mp4" not in container.format.name.split(",")):
        yield from container.decode(stream)
        return

    cutoff = stream.start_time + int((start - .5) / stream.time_base)
    packets = container.demux(stream)
    for packet in packets:
        # Missing timing or dependent packets require ordinary decoding.
        if (packet.pts is not None and packet.is_keyframe and packet.duration
                and packet.duration > 0 and packet.pts + packet.duration <= cutoff):
            continue
        yield from packet.decode()
        break
    for packet in packets:
        yield from packet.decode()


def _missing_end_flag(stream):
    # Some tag writers leave the last metadata block unterminated. FFmpeg
    # then reads the first audio frame as a length and skips part of the song.
    if stream.read(4) != b"fLaC":
        return None
    previous = None
    for _ in range(128):
        position = stream.tell()
        header = stream.read(4)
        if len(header) != 4:
            break
        if header[0] == 0xFF and header[1] in (0xF8, 0xF9) and not header[3] & 1:
            return previous
        if header[0] & 0x80 or header[0] > 6:
            break
        size = int.from_bytes(header[1:], "big")
        if position == 4 and (header[0] != 0 or size != 34):
            break
        previous = position
        stream.seek(size, 1)
    return None


class _MarkedInput:
    """Expose the end bit to the decoder even after a seek. No file writes."""

    def __init__(self, stream, position):
        self.stream = stream
        self.position = position
        self.name = stream.name
        self.seek = stream.seek
        self.tell = stream.tell
        self.seekable = stream.seekable

    def read(self, size=-1):
        index = self.position - self.tell()
        data = self.stream.read(size)
        if 0 <= index < len(data):
            return data[:index] + bytes([data[index] | 0x80]) + data[index + 1:]
        return data


@contextmanager
def open_audio(path, *, cancelled=None):
    if not isinstance(path, Path):
        path = Path(path)
    buffer = buffer_for(path)
    if buffer is not None:
        with closing(buffer.reader(cancelled)) as stream:
            yield stream
        return
    # Group the decoder's 32 KiB requests into a few sequential disk reads.
    with path.open("rb", buffering=128 * 1024) as stream:
        if path.suffix.lower() == ".flac":
            position = _missing_end_flag(stream)
            stream.seek(0)
            if position is not None:
                yield _MarkedInput(stream, position)
                return
        yield stream


def probe_options(source):
    """PCM WAVE already declares its format, so skip FFmpeg's long codec probe."""
    options = {"protocol_whitelist": "pipe,fd"}
    if (getattr(source, "progressive", False) or not hasattr(source, "peek")
            or not str(getattr(source, "name", "")).lower().endswith(".wav")):
        return options
    buf = source.peek(44)
    if buf[:4] != b"RIFF" or buf[8:12] != b"WAVE":
        return options
    pos = 12
    # Editors often reserve a JUNK chunk before the format block.
    # Parse only the first read and leave unfamiliar files alone.
    while pos + 8 <= len(buf):
        kind = buf[pos:pos + 4]
        size = int.from_bytes(buf[pos + 4:pos + 8], "little")
        pos += 8
        if kind == b"fmt ":
            if size >= 16 and pos + 16 <= len(buf) and buf[pos:pos + 2] in (b"\x01\0", b"\x03\0"):
                options["probesize"] = "16384"
            break
        if kind not in (b"JUNK", b"PAD ", b"LIST", b"bext"):
            break
        pos += size + (size & 1)
    return options
