"""Japanese corrections are scoped to exact source spans and survive cache cleanup."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resonance.reading_store import ReadingStore

KEY = "a" * 64
FIRST = {"line": 1, "start": 0, "end": 2, "text": "あした"}
SECOND = {"line": 1, "start": 3, "end": 4, "text": "はーと"}
READINGS = [None, {"ruby": [{"start": 0, "end": 2, "text": "あす"},
                           {"start": 3, "end": 4, "text": "こころ"}]}]


class ReadingStoreTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.store = ReadingStore(self.home)

    def test_manual_merge_persistence_and_individual_reset(self):
        self.assertEqual(self.store.manual(KEY), {})
        self.assertIsNone(self.store.auto(KEY))
        self.assertFalse(list(self.home.iterdir()))
        readings = deepcopy(READINGS)
        self.store.save_manual(KEY, [FIRST], readings)
        other = ReadingStore(self.home)
        both = {1: {(0, 2): ("アシタ", "アシタ"), (3, 4): ("ハート", "ハート")}}
        self.assertEqual(other.save_manual(KEY, [SECOND], readings), both)
        self.assertEqual(self.store.manual(KEY), both)
        self.assertEqual(self.store.manual("b" * 64), {})
        self.assertEqual(readings, READINGS)
        self.store.save_manual(KEY, [dict(FIRST, text="")], readings)
        self.assertEqual(other.manual(KEY), {1: {(3, 4): ("ハート", "ハート")}})
        self.store.save_manual(KEY, [dict(SECOND, text="")], readings)
        self.assertEqual(other.manual(KEY), {})
        self.assertFalse(list((self.home / "lyric-readings").iterdir()))

    def test_invalid_edits_leave_the_entire_document_untouched(self):
        expected = self.store.save_manual(KEY, [FIRST], READINGS)
        invalid = [
            None, {}, dict(FIRST, line=True), dict(FIRST, line=-1), dict(FIRST, line=0),
            dict(FIRST, line=2), dict(FIRST, end=2.0), dict(FIRST, start=False),
            dict(FIRST, end=1), dict(FIRST, start=0, end=4), dict(FIRST, end=0),
            *(dict(FIRST, text=t) for t in (None, 1, "明日", "アシタ", "あ す", "あす\n", "a", "あ" * 33)),
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.save_manual(KEY, [SECOND, value], READINGS)
            self.assertEqual(self.store.manual(KEY), expected)
        with self.assertRaises(ValueError):
            self.store.save_manual(KEY, [FIRST] * 2001, READINGS)
        self.assertEqual(self.store.manual(KEY), expected)

    def test_combined_limit_survives_multiple_saves(self):
        readings = [READINGS[1]] * 2000
        edits = [dict(FIRST, line=i) for i in range(2000)]
        self.store.save_manual(KEY, edits, readings)
        with self.assertRaises(ValueError):
            self.store.save_manual(KEY, [SECOND], readings)
        self.assertEqual(len(self.store.manual(KEY)), 2000)
        self.store.save_manual(KEY, [dict(FIRST, text=""), SECOND], readings)
        self.assertEqual(self.store.manual(KEY)[1], {(3, 4): ("ハート", "ハート")})

    def test_manual_update_is_atomic_across_threads_and_failed_writes(self):
        def save(edit):
            ReadingStore(self.home).save_manual(KEY, [edit], READINGS)
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(save, [FIRST, SECOND]))
        expected = self.store.manual(KEY)
        self.assertEqual(len(expected[1]), 2)
        with patch.object(Path, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            save(dict(FIRST, text="あす"))
        self.assertEqual(self.store.manual(KEY), expected)
        self.assertEqual(len(list(self.store.folder.iterdir())), 1)

    def test_cache_is_numeric_and_keeps_negative_results(self):
        self.store.save_auto(KEY, {})
        self.assertEqual(ReadingStore(self.home).auto(KEY), {})
        self.assertEqual(self.store.manual(KEY), {})
        guesses = {0: {(0, 1): 0}, 1: {(0, 2): 1, (3, 4): 8}}
        self.store.save_auto(KEY, guesses)
        self.assertEqual(ReadingStore(self.home).auto(KEY), {1: guesses[1]})
        path = self.home / "cache" / "japanese-readings" / f"{KEY}.json"
        self.assertEqual(json.loads(path.read_bytes()), [[1, 0, 2, 1], [1, 3, 4, 8]])
        for value in (True, "2", -1, 9, 2.0):
            self.store.save_auto(KEY, {1: {(0, 2): value}})
            self.assertEqual(self.store.auto(KEY), {1: guesses[1]})

    def test_cache_eviction_preserves_manual_entries_and_unrelated_files(self):
        self.store.save_manual(KEY, [FIRST], READINGS)
        with patch("resonance.reading_store._LIMIT", 2):
            self.store.save_auto(KEY, {})
            unrelated = self.store.cache / "keep.json"
            unrelated.touch()
            self.store.save_auto("b" * 64, {})
            self.store.save_auto("c" * 64, {})
        self.assertEqual(len(list(self.store.cache.glob("?" * 64 + ".json"))), 2)
        self.assertEqual(self.store.auto("c" * 64), {})
        self.assertTrue(unrelated.is_file())
        self.assertTrue(self.store.manual(KEY))

    def test_invalid_keys_and_corrupt_files_fail_closed(self):
        for key in (None, "../../../", "x" * 64, KEY + "\n", KEY[:-1]):
            with self.assertRaises(ValueError):
                self.store.save_manual(key, [FIRST], READINGS)
            self.store.save_auto(key, {})
            self.assertIsNone(self.store.auto(key))
            self.assertEqual(self.store.manual(key), {})
        self.assertFalse(list(self.home.iterdir()))
        self.store.save_manual(KEY, [FIRST], READINGS)
        self.store.save_auto(KEY, {})
        for raw in (b"truncated", b'[[0,0,2,true]]', b'[[0,0,2,"invalid"]]', b'[[0,-1,2,1]]'):
            for folder in (self.store.folder, self.store.cache):
                (folder / f"{KEY}.json").write_bytes(raw)
            self.assertEqual(self.store.manual(KEY), {})
            self.assertIsNone(self.store.auto(KEY))
