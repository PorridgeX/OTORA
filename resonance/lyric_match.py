"""Compare track labels from the library and lyric providers without editing tags."""

from dataclasses import dataclass
import math
import re
import unicodedata

from .library import _artist_names


_CJK = re.compile(r"[\u3400-\u9fff]")
_TAG = re.compile(r"【[^】]+】|\[[^\]]+\]|\([^()]+\)")
_VERSION = re.compile(
    r"\b(?:live|concert|remix|mix|acoustic|demo|unplugged|karaoke|instrumental|sped up|slowed)\b"
    r"|现场|演唱会|混音|伴奏|纯音乐|加速|降调|升调|片段|串烧|改词|清唱|翻填|dj版", re.I
)


def norm(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def short_artist(artist):
    """Mixed-script stage names often index better under the Chinese part."""
    first = _artist_names(artist)[0]
    name = re.fullmatch(r"([\u3400-\u9fff]{2,})\s*[A-Za-z][\w. -]*", first)
    return name[1] if name else first


def clean_title(title, artist):
    name = unicodedata.normalize("NFKC", title).strip()
    name = re.sub(r"^\d{1,2}(?:\.\s+|[、_-]\s*|\.(?=\D))(?=\S)", "", name)
    credit, sep, rest = name.partition(" - ")
    if sep and norm(credit) in {norm(artist), norm(short_artist(artist))}:
        name = rest
    # Keep the original for titles consisting entirely of a bracketed phrase.
    base = _TAG.sub(" ", name).strip() or name
    base = re.split(r"\s+[-–—]\s+|——|[‖丨]", base, 1)[0].strip(" 《》「」『』")
    return " ".join(base.split()) if norm(base) else title


def chinese(title, artist):
    return bool(_CJK.search(title + artist))


def _aliases(artist):
    return {norm(name) for part in _artist_names(artist)
            for name in (part, short_artist(part)) if norm(name)}


@dataclass(frozen=True)
class RecordingMatch:
    gap: float
    compatible: bool
    artist_exact: bool
    shared_artist: bool
    album_exact: bool

    @property
    def close(self):
        return self.compatible and self.gap <= 4

    @property
    def same_recording(self):
        # A fast path for a likely original. Covers can still outrank it.
        return self.close and self.shared_artist and (self.artist_exact or self.gap <= 2)

    def priority(self, timed=False):
        # Only equivalent titles reach this point. Prefer a usable timeline
        # within four seconds, then compare durations before artist tags.
        # Providers round lengths differently on the same recording.
        return (self.compatible, self.close and timed, -round(self.gap, 1), timed,
                self.artist_exact, self.shared_artist, self.album_exact)


def quality(title, artist, album, duration, name, credit, release, length):
    """Rank matching titles for both automatic selection and manual correction."""
    base = norm(clean_title(title, artist))
    full = norm(name) == norm(title)
    if not full and (not base or norm(clean_title(name, credit)) != base):
        return None
    artist_exact = bool(norm(artist)) and norm(credit) == norm(artist)
    shared = bool(_aliases(credit) & _aliases(artist))
    album_exact = bool(album) and norm(album) == norm(release)
    gap = abs(duration - length) if duration and length else math.inf
    conflict = bool((not full and (_VERSION.search(name) or _VERSION.search(title))) or
                    (not album_exact and (_VERSION.search(release) or _VERSION.search(album))))
    return RecordingMatch(gap, not conflict, artist_exact, shared, album_exact)
