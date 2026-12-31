"""Profile-local lyric view preferences, including migration of old libraries."""

import tempfile
import unittest
import wave
from pathlib import Path

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.lyric_pins import load_pins, save_pin
from resonance.profile_archive import snapshot, verify_db


class LyricPinTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.lib = Library(str(self.root / "profile"))
        audio = self.root / "audio"
        audio.mkdir()
        for name in ("a", "b"):
            with wave.open(str(audio / (name + ".wav")), "wb") as f:
                f.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                f.writeframes(bytes(16000))
        self.lib.scan([audio])

    def pin(self, kind, key, style, **settings):
        return save_pin(self.lib, {"kind": kind, "key": key, "style": style}, settings)

    def test_portable_release_credit_and_artist(self):
        # Archives created before pins existed still pass the same schema check.
        target = self.root / "restored" / "library.sqlite3"
        snapshot(self.lib.database, target)
        verify_db(target)
        self.assertEqual(load_pins(self.lib), {"artist": {}, "track": {}, "album": {}})
        for track_id, artist in [(1, "Alice"), (2, "Bob")]:
            self.lib.edit(track_id, {"artist": artist, "album": "Spring", "albumArtist": ""})
        one, two = self.lib.get_many([1, 2])
        self.assertEqual(one["releaseKey"], two["releaseKey"])
        self.assertNotEqual(one["albumKey"], two["albumKey"])
        self.pin("artist", "Alice", "classic")
        self.pin("album", one["releaseKey"], "pulse", labPulse=True)
        self.pin("track", "1", "liquid", labLiquid=True)
        snapshot(self.lib.database, target)
        verify_db(target)
        restored = Library(str(target.parent))
        expected = {"artist": {"alice": "classic"}, "album": {two["releaseKey"]: "pulse"}, "track": {"1": "liquid"}}
        self.assertEqual(load_pins(restored), expected)

    def test_track_deletion_and_validation(self):
        self.pin("track", "1", "classic")
        self.pin("album", "track:1", "ambient")
        self.pin("track", "2", "liquid", labLiquid=True)
        self.pin("track", "2", "")
        with self.lib._db() as db:
            db.execute("DELETE FROM tracks WHERE id=1")
        self.assertFalse(any(load_pins(self.lib).values()))
        for kind, key, style in (
            ("track", "2", "pulse"),
            ("track", "2", "liquid"),
            ("track", "2", "unknown"),
            ("track", "-1", "ambient"),
            ("track", 2, "classic"),
            ("album", "unknown", "classic"),
            ("artist", "unknown", "classic"),
            ("invalid", "2", "ambient"),
        ):
            with self.subTest(kind=kind, key=key), self.assertRaises(ValueError):
                self.pin(kind, key, style)

    def test_disabled_modes_keep_existing_pins_but_block_new_ones(self):
        api = DesktopAPI(self.lib.database.parent, media=False)
        self.addCleanup(api._player.close)
        query = {"kind": "track", "key": "1", "style": "pulse"}
        glass = dict(query, key="2", style="liquid")
        api._call("config", {"labLiquid": True})
        with self.assertRaises(ValueError):
            api._call("lyricPin", query)
        self.assertTrue(api._call("lyricPin", glass))
        api._call("config", {"labLiquid": False, "labPulse": True})
        self.assertTrue(api._call("lyricPin", query))
        with self.assertRaises(ValueError):
            api._call("lyricPin", glass)
        api._call("config", {"pureListening": True})
        with self.assertRaises(ValueError):
            api._call("lyricPin", query)
        api._call("config", {"pureListening": False})
        api._call("config", {"labPulse": False})
        api._development = True
        with self.assertRaises(ValueError):
            api._call("lyricPin", query)
        self.assertEqual(api._call("init", {})["lyricPins"]["track"], {"1": "pulse", "2": "liquid"})
        self.assertTrue(api._call("lyricPin", dict(glass, style="")))
        api._call("config", {"labPulse": True})
        self.assertEqual(api._call("init", {})["lyricPins"]["track"], {"1": "pulse"})
