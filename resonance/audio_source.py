"""Read-only local input shared by playback and audio analysis."""

from contextlib import closing, contextmanager
from pathlib import Path

from .bili_buffer import buffer_for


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
    path = Path(path)
    buffer = buffer_for(path)
    if buffer is not None:
        with closing(buffer.reader(cancelled)) as stream:
            yield stream
        return
    with path.open("rb") as stream:
        if path.suffix.lower() == ".flac":
            position = _missing_end_flag(stream)
            stream.seek(0)
            if position is not None:
                yield _MarkedInput(stream, position)
                return
        yield stream
