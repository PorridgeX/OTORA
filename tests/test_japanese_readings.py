"""Offline reading guides through the player, bridge and optional dictionary."""

import json
import os
import unittest
import wave
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resonance import japanese_text
from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.lyric_timing import LyricTiming
from resonance.player import Player
from tests.test_japanese_pack import spec
from tests.test_japanese_text import _fixture


def _install(pack):
    # Exercise the real status, file checks and mmap without a model download.
    folder = pack._folder
    folder.mkdir(parents=True, exist_ok=True)
    _fixture(folder)
    (folder / "model_quantized.onnx").write_bytes(b"unused")
    (folder / "COPYING").write_bytes(b"fixture")
    pack._files = tuple(spec(name, (folder / name).read_bytes()) for name, *_ in pack._files)


class ReadingGuideTests(unittest.TestCase):
    def setUp(self):
        self.timing = LyricTiming(Path(self.enterContext(TemporaryDirectory())))
        self.pack = self.timing.japanese_pack
        self.doc = {"synced": True, "creditLines": [0], "lines": [
            {"text": "作曲：テスト"},
            {"text": "私は東京へ行った！", "start": 1., "end": 2., "translations": ["译文", "translation"],
             "words": [{"text": "私", "start": 1., "end": 1.1}]},
            {"text": "新しい青空"},
            {"text": "私は東京へ行った！", "translations": ["不同的翻译"]},
            {"text": ""}, {"text": "あ" * 241},
        ]}
        self.enterContext(patch("resonance.japanese_ctc.infer", side_effect=AssertionError))
        self.enterContext(patch.object(self.pack, "install", side_effect=AssertionError))

    def test_missing_then_installed_reuses_lines_without_touching_original(self):
        before = deepcopy(self.doc)
        self.assertEqual(self.timing.readings(self.doc), {"japanese": True, "installed": False, "readings": []})
        _install(self.pack)
        with patch.object(japanese_text, "reading", wraps=japanese_text.reading) as lookup:
            result = self.timing.readings(self.doc)
        self.assertTrue(result["installed"] and result["japanese"])
        self.assertEqual(lookup.call_count, 2)
        credit, first, second, repeat, blank, oversized = result["readings"]
        self.assertEqual((credit, blank, oversized), (None, None, None))
        self.assertEqual(first, repeat)
        self.assertEqual(first["romaji"], "watashi wa toukyou e itta！")
        self.assertEqual(second["ruby"][0], {"start": 0, "end": 1, "text": "あたら"})
        self.assertEqual(self.doc, before)

    def test_only_original_sung_text_identifies_language(self):
        _install(self.pack)
        doc = {"creditLines": [0], "lines": [{"text": "かなカナ"},
                                             {"text": "Light", "translations": ["新しい青空"]}]}
        with patch.object(self.pack, "files", side_effect=AssertionError):
            for sample in (doc, {"lines": []}, {"lines": [{"text": "テスト"}] * 2001}):
                self.assertEqual(self.timing.readings(sample), {"japanese": False, "installed": True, "readings": []})

    def test_pack_changed_or_failed_midway_drops_partial_results_and_retries(self):
        _install(self.pack)
        unavailable = {"japanese": True, "installed": False, "readings": []}
        with patch.object(self.pack, "files", return_value=None):
            self.assertEqual(self.timing.readings(self.doc), unavailable)
        # Correct length but wrong content must fail file verification, with
        # the replacement dictionary readable again on the next request.
        matrix = self.pack._folder / "matrix.bin"
        matrix.write_bytes(bytes(12))
        os.utime(matrix, (1, 1))  # Distinguish file revisions even on coarse filesystems.
        self.assertEqual(self.timing.readings(self.doc), unavailable)
        _install(self.pack)
        for error in (OSError(), ValueError()):
            with patch.object(japanese_text, "reading", side_effect=[{}, error]):
                self.assertEqual(self.timing.readings(self.doc), unavailable)
        self.assertEqual(self.timing.readings(self.doc)["readings"][2]["romaji"], "atarashii aozora")


class ReadingBridgeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        clips = self.home / "clips"
        clips.mkdir()
        with wave.open(str(clips / "demo.wav"), "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", ""))
            output.writeframes(bytes(16000 * 4))
        self.lrc = clips / "demo.lrc"
        self.lrc.write_text("[00:01]私は東京へ行った！\n[00:02]新しい青空", encoding="utf-8")
        library = Library(self.home)
        library.scan([clips])
        self.track, = library.query_ids()
        self.enterContext(patch.object(Player, "_run", lambda player: None))
        engine = self.enterContext(patch("resonance.player.Engine")).return_value
        engine.status.return_value = {"playing": False, "ended": False, "position": 0, "transitions": 0}
        self.enterContext(patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError))
        self.api = DesktopAPI(self.home, media=False)
        self.addCleanup(lambda: self.api._player.close())

    def test_bridge_resolves_current_local_version_and_ignores_renderer_text(self):
        self.api._call("config", {"japaneseTiming": False, "japaneseReading": "romaji"})
        _install(self.api._timing.japanese_pack)
        doc = self.api._call("lyrics", {"id": self.track})
        request = {"id": self.track, "key": doc["timingKey"], "lines": [{"text": "ぎゅっと"}],
                   "path": "override.lrc", "select": True}
        self.assertIsNone(self.api._call("japaneseReadings", {"id": self.track}))
        self.assertIsNone(self.api._call("japaneseReadings", {"id": -1, "key": request["key"]}))
        result = self.api.invoke("japaneseReadings", request)["data"]
        self.assertEqual([r["romaji"] for r in result["readings"]], ["watashi wa toukyou e itta！", "atarashii aozora"])
        self.lrc.write_text("[00:01]ぎゅっと", encoding="utf-8")
        self.assertIsNone(self.api._call("japaneseReadings", request))

    def test_display_modes_persist_independently_and_reject_invalid_input(self):
        player = self.api._player
        self.assertEqual(player.settings["japaneseReading"], "off")
        for mode in ("romaji", "off", "hiragana"):
            self.api._call("config", {"japaneseReading": mode, "japaneseTiming": False})
            self.assertEqual(player.settings["japaneseReading"], mode)
        for invalid in ("katakana", "yes", True, None, ["romaji"]):
            with self.assertRaises(ValueError):
                self.api._call("config", {"japaneseReading": invalid})
        player.close()
        self.api = DesktopAPI(self.home, media=False)
        self.assertEqual(self.api._player.settings["japaneseReading"], "hiragana")
        self.assertFalse(self.api._player.settings["japaneseTiming"])
        self.api._player.close()
        session = self.home / "session.json"
        saved = json.loads(session.read_text(encoding="utf-8"))
        saved["settings"]["japaneseReading"] = {"invalid": True}
        session.write_text(json.dumps(saved), encoding="utf-8")
        self.api = DesktopAPI(self.home, media=False)
        self.assertEqual(self.api._player.settings["japaneseReading"], "off")
        self.assertFalse(self.api._player.settings["japaneseTiming"])

    def test_manual_reading_persists_per_version_and_does_not_change_the_source(self):
        api = self.api
        _install(api._timing.japanese_pack)
        api._player.cur = api._lib.get(self.track)
        doc = api._call("lyrics", {"id": self.track})
        original = self.lrc.read_bytes()
        edit = {"line": 0, "start": 0, "end": 1, "text": "あたし"}
        query = {"id": self.track, "key": doc["timingKey"], "edits": [edit]}
        response = api._call("saveJapaneseReadings", query)
        self.assertTrue(response["readings"][0]["romaji"].startswith("atashi"))
        self.assertTrue(api._call("japaneseReadings", query)["readings"][0]["ruby"][0]["manual"])
        self.assertEqual(self.lrc.read_bytes(), original)
        self.assertEqual(doc["timingKey"], api._call("lyrics", {"id": self.track})["timingKey"])
        self.lrc.write_text("[00:01]新しい青空", encoding="utf8")
        with self.assertRaises(ValueError):
            api._call("saveJapaneseReadings", query)

    def test_local_translation_requires_current_version_and_never_uses_renderer_text(self):
        api = self.api
        api._player.cur = api._lib.get(self.track)
        doc = api._call("lyrics", {"id": self.track})
        params = {"id": self.track, "key": doc["timingKey"], "lines": [{"text": "Ignored"}]}
        self.assertIsNone(api._call("localTranslations", params))
        with patch.object(api._translation.ja_pack, "status", return_value={"installed": True}), \
                patch.object(api._translation, "apply", return_value={"translations": ["示例", ""]}) as apply:
            self.assertEqual(api._call("init", {})["installedTranslations"], ["japaneseTranslationPack"])
            self.assertIsNone(api._call("localTranslations", {**params, "key": "obsolete"}))
            self.assertEqual(api._call("localTranslations", params), {"translations": ["示例", ""]})
            apply.assert_called_once()
            source, settings, active = apply.call_args.args
            self.assertEqual(source["lines"], doc["lines"])
            self.assertTrue(active())
            self.assertTrue(settings["japaneseTranslation"])
            api._call("config", {"japaneseTranslation": False})
            self.assertFalse(active())
            self.assertIsNone(api._call("localTranslations", params))
            api._call("config", {"japaneseTranslation": True})
            api._player.cur = None
            self.assertIsNone(api._call("localTranslations", params))
            apply.assert_called_once()
        for key in ("japaneseTranslation", "englishTranslation"):
            with self.assertRaises(ValueError):
                api._call("config", {key: "true"})

    def test_legacy_display_setting_migrates_to_hiragana(self):
        self.api._player.close()
        session = self.home / "session.json"
        session.write_text(json.dumps({"settings": {"japaneseReading": "katakana"}}), encoding="utf-8")
        self.api = DesktopAPI(self.home, media=False)
        self.assertEqual(self.api._player.settings["japaneseReading"], "hiragana")
