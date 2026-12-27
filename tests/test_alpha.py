"""Letter offsets and ordering for the three music-library browsers."""

import sqlite3
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from resonance.library import Library, _initial


class AlphabetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lib = Library(self.root / "db")
        for i in range(5):
            with wave.open(str(self.root / f"test{i}.wav"), "wb") as out:
                out.setparams((1, 2, 44100, 0, "NONE", ""))
                out.writeframes(bytes(1024))
        self.lib.scan([self.root])
        for i, (title, artist, album) in enumerate([
            ("7", "Zebra", "晴天"),
            ("再见", "兰音Reine,北风", "海"),
            ("Apple", "兰音Reine", "海"),
            ("雾", "北风", "Écho"),
            ("À la carte", "北风", "0"),
        ], 1):
            self.lib.edit(i, {"title":title, "artist":artist, "album":album})

    def test_initials(self):
        for name, expected in [
            ("阿", "A"), ("兰音Reine", "L"), ("  Ｅlla", "E"), ("Été", "E"),
            ("龙", "L"), ("重庆", "C"), ("晚夜", "W"), ("中文", "Z"),
            ("🎵", "#"), ("1999", "#"), ("", "#"),
        ]:
            self.assertEqual(_initial(name), expected, name)

    def test_offsets_match_virtual_pages_and_order(self):
        opts = {"alpha":True, "limit":2}
        header = self.lib.query(opts)
        self.assertEqual(header["initials"], {"A":0,"W":2,"Z":3,"#":4})
        self.assertEqual(len(header["items"]), 2)
        tail = self.lib.query({**opts, "offset":2})
        self.assertNotIn("initials", tail)
        self.assertEqual([row["title"] for row in tail["items"]], ["雾","再见"])
        self.assertEqual(self.lib.query_ids(opts), [3,5,4,2,1])
        desc = self.lib.query({**opts, "desc":True})
        self.assertEqual(desc["initials"], {"#":0,"Z":1,"W":2,"A":3})
        self.assertEqual(self.lib.query_ids(), [1,2,3,4,5])
        self.assertNotIn("initials", self.lib.query({"sort":"duration"}))

    def test_filtered_groups_and_duplicates(self):
        self.lib.favorite_artist("兰音Reine", True)
        opts = {"alpha":True, "artists":"liked", "lossless":True}
        self.assertEqual(self.lib.query(opts)["initials"], {"A":0,"Z":1})
        self.assertEqual(self.lib.query({"alpha":True,"artists":[]})["initials"], {})
        self.assertEqual(self.lib.query({**opts,"search":"再见"})["initials"], {"Z":0})
        self.assertEqual([g["initial"] for g in self.lib.groups("artist", alpha=True)], ["B","L","Z"])
        self.assertEqual([g["initial"] for g in self.lib.groups("album", alpha=True)], ["H"])
        self.assertEqual(self.lib.query_ids({"albumGroups": True}), [2, 3])
        self.assertEqual([g["initial"] for g in self.lib.groups("artist", **opts)], ["L"])
        self.assertNotIn("initial", self.lib.groups("artist")[0])
        self.assertEqual(self.lib.groups("album", **opts)[0]["count"], 2)

    def test_album_initials_only_include_groups_with_two_or_more_visible_tracks(self):
        for i, album in enumerate(("晴天", "Écho", "0"), 6):
            extra = self.root / f"test{i}.wav"
            extra.write_bytes((self.root / "test0.wav").read_bytes())
            self.lib.scan([extra])
            self.lib.edit(i, {"artist": "Zebra", "album": album})
        groups = self.lib.groups("album", alpha=True)
        self.assertEqual([g["initial"] for g in groups], ["E", "H", "Q", "#"])
        self.assertEqual([g["initial"] for g in self.lib.groups("album", alpha=True, artists=["Zebra"])], ["Q"])
        self.assertEqual(self.lib.query_ids({"albumGroups": True, "artists": ["Zebra"]}), [1, 6])

    def test_existing_library_upgrade_and_title_edit(self):
        with sqlite3.connect(self.lib.database) as db:
            db.execute("DROP INDEX title_initial")
            db.execute("ALTER TABLE tracks DROP COLUMN titleInitial")
        db.close()
        with patch("resonance.library._probe", side_effect=AssertionError("unexpected file read")):
            lib = Library(self.root / "db")
            self.assertEqual(lib.query({"alpha":True})["initials"], {"A":0,"W":2,"Z":3,"#":4})
            lib.edit(1, {"title":"兰"})
            self.assertEqual(lib.query({"alpha":True})["initials"], {"A":0,"L":2,"W":3,"Z":4})
