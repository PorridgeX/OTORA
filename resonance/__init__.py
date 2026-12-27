"""OTORA offline player."""

import os
from pathlib import Path

APP_NAME = "OTORA"
# Compatibility only. The last published build still owns this profile and lock.
LEGACY_NAME = "Sonora"


def profile_home(base=None):
    """Resolve the whole profile without moving live databases or splitting settings."""
    root = Path(base if base is not None else os.environ.get("LOCALAPPDATA", Path.home()))
    current, legacy = root / APP_NAME, root / LEGACY_NAME
    if not (current / "library.sqlite3").is_file() and (legacy / "library.sqlite3").is_file():
        return legacy
    return current
