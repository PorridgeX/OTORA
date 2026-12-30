"""Offline tests for the translation overlay. No downloads, audio or model runtime."""

import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from resonance.lyric_translation import LyricTranslation


def _doc(*texts):
    return {"lines": [{"text": text} for text in texts]}


class LyricTranslationTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.en = (self.home / "en" / "model.bin",)
        self.ja = (self.home / "ja" / "model.bin",)
        self.restart()
        self.active = Mock(return_value=True)
        self.translate = Mock(side_effect=self.fake)
        self.enterContext(patch.dict(sys.modules, {
            "resonance.local_translator": SimpleNamespace(translate=self.translate),
        }))

    def restart(self):
        self.worker = LyricTranslation(self.home)
        for pack, files in ((self.worker.en_pack, self.en), (self.worker.ja_pack, self.ja)):
            pack.status = Mock(return_value={"installed": True})
            pack.files = Mock(return_value=files)

    def fake(self, files, lines, active):
        self.assertTrue(active())
        return [("日" if files == self.ja else "英") + str(i) for i in range(len(lines))]

    def apply(self, doc, **settings):
        return self.worker.apply(doc, settings, self.active)["translations"]

    def test_high_load_reads_cache_but_does_not_run_missing_lines(self):
        self.assertEqual(self.apply(_doc("The first light")), ["英0"])
        self.translate.reset_mock()
        self.worker._defer = lambda: True
        doc = _doc("The first light", "Another day")
        self.assertEqual(self.apply(doc), ["英0", ""])
        self.translate.assert_not_called()
        self.worker._defer = lambda: False
        self.assertEqual(self.apply(doc), ["英0", "英0"])
        self.translate.assert_called_once()

    def test_mixed_song_preserves_indices_translations_credits_and_source_text(self):
        doc = _doc("Live with us", "  雲の向こう  ", "云后有光", "", "Oh, yeah!", "雲の向こう",
                   "I see the rain", "青い空", "Oh, yeah!", "kimi no na wa", "あ" * 241)
        doc["creditLines"] = [0]
        doc["lines"][6].update(start=4., end=7., translations=["已有译文"])
        before = deepcopy(doc)
        self.assertEqual(self.apply(doc), ["", "日0", "", "", "英0", "日0", "", "日1", "英0", "", ""])
        self.assertEqual(doc, before)
        self.translate.assert_has_calls([call(self.ja, ["雲の向こう", "青い空"], self.active),
                                         call(self.en, ["Oh, yeah!"], self.active)], any_order=True)
        self.assertEqual(self.translate.call_count, 2)

    def test_switches_and_pack_availability_guard_even_cache_hits(self):
        doc = _doc("The first light", "光がある")
        self.assertEqual(self.apply(doc, englishTranslation=False), ["", "日0"])
        self.worker.en_pack.status.assert_not_called()
        self.worker.ja_pack.status.return_value = {"installed": False}
        self.assertEqual(self.apply(doc), ["英0", ""])
        self.assertEqual(self.apply(doc, japaneseTranslation=False, englishTranslation=False), ["", ""])
        self.assertEqual(self.apply(_doc("有一条河", " ", "我也在", "彼岸")), [""] * 4)
        self.assertEqual(self.apply(_doc(*(["The song"] * 2001))), [""] * 2001)
        self.assertEqual(self.translate.call_count, 2)

    def test_restart_reuses_unique_lines_and_model_version_invalidates_old_cache(self):
        first, second = "The hidden crystal umbrella", "Bring my paper lamp"
        self.assertEqual(self.apply(_doc(first, second)), ["英0", "英1"])
        self.assertNotIn(first.encode(), self.worker._cache.read_bytes())
        self.restart()
        self.translate.reset_mock()
        self.assertEqual(self.apply(_doc(second, first, second)), ["英1", "英0", "英1"])
        self.worker.en_pack.files.assert_not_called()
        self.translate.assert_not_called()
        self.assertEqual(self.apply(_doc(second, "My empty shelf")), ["英1", "英0"])
        self.translate.assert_called_once_with(self.en, ["My empty shelf"], self.active)
        self.worker.en_pack.VERSION += 1
        self.assertEqual(self.apply(_doc(second)), ["英0"])
        self.translate.assert_called_with(self.en, [second], self.active)

    def test_bounded_cache_evicts_oldest_and_unreadable_cache_is_optional(self):
        with patch("resonance.lyric_translation._MAX_ENTRIES", 2):
            self.assertEqual(self.apply(_doc("Come", "Stay", "Wait")), ["英0", "英1", "英2"])
            self.assertEqual(self.apply(_doc("Stay", "Wait", "Come")), ["英1", "英2", "英0"])
            self.translate.assert_called_with(self.en, ["Come"], self.active)
        self.worker._cache.write_bytes(b"invalid cache")
        self.assertEqual(self.apply(_doc("Wait")), ["英0"])

    def test_incomplete_or_failed_batch_does_not_poison_later_lookups(self):
        doc = _doc("We read", "We write")
        self.translate.side_effect = [[], ["唯一结果"], ["We read", " "], ["读", "写"]]
        for _ in range(3):
            self.assertEqual(self.apply(doc), ["", ""])
        self.assertEqual(self.apply(doc), ["读", "写"])
        self.translate.side_effect = RuntimeError("unavailable")
        with self.assertLogs("resonance.lyric_translation", level="WARNING"):
            self.assertEqual(self.apply(_doc("We read", "夜の星")), ["读", ""])
        self.worker.ja_pack.files.return_value = None
        self.translate.reset_mock()
        self.assertEqual(self.apply(_doc("夜の星")), [""])
        self.translate.assert_not_called()

    def test_track_change_discards_late_results_without_storing_source_or_partial_output(self):
        doc = _doc("海と空", "We watch")

        def stale(files, _lines, _active):
            if files == self.en:
                self.active.return_value = False
            return ["过期"]

        self.translate.side_effect = stale
        self.assertEqual(self.apply(doc), [])
        self.assertFalse(self.worker._cache.exists())
        self.translate.reset_mock()
        self.assertEqual(self.apply(doc), [])
        self.translate.assert_not_called()

    def test_second_request_can_cancel_while_first_worker_finishes(self):
        entered, resume = Event(), Event()

        def blocked(*_args):
            entered.set()
            resume.wait(3)
            return ["一"]

        self.translate.side_effect = blocked
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.apply, _doc("One"))
            try:
                self.assertTrue(entered.wait(2))
                active = Mock(side_effect=[True, False])
                self.assertEqual(self.worker.apply(_doc("Two"), {}, active), {"translations": []})
                self.translate.assert_called_once()
            finally:
                resume.set()
            self.assertEqual(first.result(), ["一"])
