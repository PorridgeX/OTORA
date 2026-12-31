"""Per-track, release and artist lyric views live with the library snapshot."""

_LABS = {"liquid": "labLiquid", "pulse": "labPulse"}
_STYLES = ("classic", "ambient", *_LABS)
_TABLE = """
CREATE TABLE IF NOT EXISTS lyric_pins (
    kind TEXT NOT NULL,
    identity TEXT NOT NULL,
    style TEXT NOT NULL,
    trackId INTEGER REFERENCES tracks(id) ON DELETE CASCADE,
    PRIMARY KEY (kind, identity)
)
"""


def load_pins(lib):
    # Optional table. Older library archives remain valid and need no rewrite.
    # Disabled modes stay pinned so the UI can re-enable them without a reload.
    result = {"track": {}, "album": {}, "artist": {}}
    with lib._db() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lyric_pins'").fetchone():
            for kind, key, style in db.execute("SELECT kind, identity, style FROM lyric_pins"):
                if kind in result and style in _STYLES:
                    result[kind][key] = style
    return result


def save_pin(lib, payload, settings):
    kind, key, style = (payload.get(field) for field in ("kind", "key", "style"))
    if kind not in ("track", "album", "artist") or not isinstance(key, str) or not key:
        raise ValueError("无效的歌词模式范围")
    if style != "" and style not in _STYLES:
        raise ValueError("未知的歌词模式")
    if style in _LABS and settings.get(_LABS[style]) is not True:
        raise ValueError("请先在实验室中启用此歌词模式")
    with lib._db() as db:
        db.execute(_TABLE)
        # Mirror track_artists' SQLite NOCASE matching, even for an old
        # credit that has since been renamed and is now being unpinned.
        if kind == "artist":
            key = db.execute("SELECT lower(?)", (key,)).fetchone()[0]
        if not style:
            db.execute("DELETE FROM lyric_pins WHERE kind=? AND identity=?", (kind, key))
            return True
        track_id = None
        if kind == "track" or (kind == "album" and key.startswith("track:")):
            # Untagged albums have a per-track release key, not a shared
            # "unknown album" identity. Cascade removal in both cases.
            value = key if kind == "track" else key[6:]
            row = db.execute("SELECT id, releaseKey FROM tracks WHERE id=?", (value,)).fetchone()
            if not row or str(row["id"]) != value or (kind == "album" and row["releaseKey"]):
                raise ValueError("曲目信息已变更，请刷新后再试")
            track_id = row["id"]
        elif kind == "album":
            if not db.execute("SELECT 1 FROM tracks WHERE releaseKey=? LIMIT 1", (key,)).fetchone():
                raise ValueError("专辑信息已变更，请刷新后再试")
        elif not db.execute("SELECT 1 FROM track_artists WHERE name=? LIMIT 1", (key,)).fetchone():
            raise ValueError("艺术家信息已变更，请刷新后再试")
        db.execute(
            """INSERT INTO lyric_pins(kind, identity, style, trackId) VALUES (?,?,?,?)
               ON CONFLICT(kind, identity) DO UPDATE SET style=excluded.style""",
            (kind, key, style, track_id),
        )
    return True
