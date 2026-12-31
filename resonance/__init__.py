"""OTORA offline player."""

import os
import sys
from pathlib import Path

APP_NAME = "OTORA"
__version__ = "0.7.0"
# Compatibility with the original Sonora profile and lock.
LEGACY_NAME = "Sonora"


def profile_home(base=None):
    """Resolve the whole profile without moving live databases or splitting settings."""
    root = Path(base if base is not None else os.environ.get("LOCALAPPDATA", Path.home()))
    current, legacy = root / APP_NAME, root / LEGACY_NAME
    if not (current / "library.sqlite3").is_file() and (legacy / "library.sqlite3").is_file():
        return legacy
    return current


def development_timing_cache(home):
    """An empty local directory opts the dev launcher into a cold GPU test."""
    if getattr(sys, "frozen", False) or os.environ.get("OTORA_DEV") != "1":
        return None
    cache = Path(__file__).resolve().parents[1] / "build" / "gpu-dev" / "cache"
    return cache if cache.is_dir() and Path(home).absolute() == profile_home().absolute() else None
