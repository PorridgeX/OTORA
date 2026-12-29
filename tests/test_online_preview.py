"""Online transport and persistence with an incomplete local buffer and no network or DAC."""

from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from resonance.library import Library
from resonance.player import Player
from tests.test_player import Clock


class PreviewTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.lib = Library(self.root)
        folder = self.root / "music"
        folder.mkdir()
        for name in ("a", "b", "c"):
            with wave.open(str(folder / f"{name}.wav"), "wb") as output:
                output.setparams((1, 2, 8000, 0, "NONE", ""))
                output.writeframes(bytes(16000))
        self.lib.scan([folder])
        self.ids = self.lib.query_ids()
        self.a, self.b, self.c = self.ids
        self.buffer = self.root / "stream.part"
        self.buffer.write_bytes(b"incomplete")
        self.cover = self.root / "cover.jpg"
        self.preview = self.lib.register_preview(self.buffer, title="试听", artist="测试", duration=90,
                                                 cover=self.cover)
        stack.enter_context(patch.object(Player, "_run", lambda p: None))
        self.clock = Clock()
        self.p = Player(self.lib, self.root, engine=self.clock, media=False)
        stack.callback(lambda: self.p.close())

    def reopen(self):
        self.p.close()
        self.p = Player(self.lib, self.root, engine=self.clock, media=False)
        return self.p

    def test_preview_is_visible_only_for_transport_and_queue(self):
        lib, i = self.lib, self.preview
        self.assertLess(i, 0)
        track = lib.get(i)
        self.assertTrue(track["online"])
        self.assertEqual((track["path"], track["duration"]), (str(self.buffer), 90))
        self.assertEqual(lib.cover(i), str(self.cover))
        self.assertIn(i, lib.present_ids())
        self.assertEqual(lib.get_many([i, self.b, i, -99]), [track, lib.get(self.b), track, None])
        self.assertEqual(lib.query_ids(), self.ids)
        self.assertIsNone(lib.id_for_path(self.buffer))
        self.assertEqual(lib.id_for_path(self.root / "music" / "a.wav"), self.a)
        playlist = lib.create_playlist("测试", track_ids=[self.a, i, self.b])
        self.assertEqual(lib.query_ids(dict(playlist=playlist["id"])), [self.a, self.b])
        lib.forget_preview(i)
        self.assertNotIn(i, lib.present_ids())
        self.assertIsNone(lib.get(i))
        self.assertIsNone(lib.cover(i))
        for invalid in (i, self.a, None):
            with self.assertRaises(ValueError):
                self.p.play_preview(invalid)

    def test_replacing_preview_preserves_clock_and_does_not_log_listens(self):
        p = self.p
        p.start({}, self.b)
        self.clock.seek(0.4)
        p.play_preview(self.preview)
        self.assertEqual(p.queue, [self.a, self.b, self.preview, self.c])
        self.clock.seek(60)
        p.command("pause")
        self.assertFalse(p.status()["playing"])
        p.command("seek", 22)
        p.command("toggle")
        self.assertEqual(p.status()["position"], 22)
        second = self.lib.register_preview(self.root / "second.part", title="换歌", artist="测试", duration=25)
        p.play_preview(second)
        self.assertEqual(p.queue, [self.a, self.b, second, self.c])
        self.assertTrue(p.status()["playing"])
        p.command("previous")
        self.assertEqual(p.queue, self.ids)
        self.assertEqual(p.cur["id"], self.b)
        self.assertAlmostEqual(p.status()["position"], 0.4)
        self.assertAlmostEqual(self.lib.stats()["listened"], 0.4)

    def test_gapless_transition_and_manual_skip_restore_queue(self):
        p = self.p
        p.play_preview(self.preview)
        p.reconcile()
        self.assertEqual(p.cur["id"], self.preview)
        loads = self.clock.loads
        self.clock.splice(0.2)
        self.assertEqual(p.status()["track"]["id"], self.b)
        self.assertEqual(p.queue, self.ids)
        self.assertEqual(self.clock.loads, loads)
        p.play_preview(self.preview)
        p.command("next")
        self.assertEqual(p.cur["id"], self.c)
        self.assertEqual(p.queue, self.ids)

    def test_late_cancel_cannot_delete_new_preview_or_preloaded_successor(self):
        p = self.p
        p.play_preview(self.preview)
        second = self.lib.register_preview(self.buffer, title="第二首", artist="测试", duration=25)
        p.play_preview(second)
        p.cancel_preview(self.preview)
        self.assertEqual(p.cur["id"], second)
        self.assertEqual(self.clock.upcoming, self.lib.get(self.b)["path"])
        self.clock.splice(0.25)
        p.cancel_preview(second)
        self.assertEqual(p.queue, self.ids)
        self.assertEqual(p.cur["id"], self.b)
        self.assertEqual(p.status()["position"], 0.25)
        self.assertEqual(self.clock.upcoming, self.lib.get(self.c)["path"])

    def test_failed_stream_and_queue_removal_roll_back_to_same_slot(self):
        p = self.p
        p.insert_album([self.c, self.c])
        p.command("next")
        p.command("next")
        p.command("seek", 0.45)
        before, index = p.queue[:], p.index
        p.play_preview(self.preview)
        self.clock.state["error"] = "下载中断"
        p.cancel_preview(self.preview)
        self.assertEqual((p.queue, p.index), (before, index))
        self.assertTrue(p.status()["playing"])
        self.assertAlmostEqual(p.status()["position"], 0.45)
        p.command("pause")
        p.play_preview(self.preview)
        p.change_queue("remove", p.index)
        self.assertEqual((p.queue, p.index), (before, index))
        self.assertFalse(p.status()["playing"])
        self.assertAlmostEqual(p.status()["position"], 0.45)

    def test_shuffled_preview_follows_repeat_settings(self):
        p = self.p
        p.start({}, self.b)
        p.update(dict(shuffle=True, repeat="one"))
        before = p.queue[:]
        p.play_preview(self.preview)
        self.assertEqual(self.clock.upcoming, self.lib.get(self.b)["path"])
        self.clock.splice()
        p._tick()
        self.assertEqual((p.queue, p.index, p.base), (before, 0, self.ids))
        p.update(dict(repeat="off"))
        p.change_queue("jump", 2)
        p.command("seek", 0.3)
        p.play_preview(self.preview)
        self.assertIsNone(self.clock.upcoming)
        self.clock.end(90)
        p._tick()
        self.assertEqual((p.queue, p.index, p.base), (before, 2, self.ids))
        self.assertFalse(p.status()["playing"])
        self.assertAlmostEqual(p.status()["position"], 0.3)

    def test_new_preview_survives_scan_that_started_before_its_registration(self):
        p = self.p
        p.play_preview(self.preview)
        with patch.object(self.lib, "present_ids", return_value=self.ids):
            p.reconcile()
        self.assertEqual(p.cur["id"], self.preview)

    def test_restart_restores_exact_duplicate_occurrence_and_shuffle_order(self):
        p = self.p
        p.change_queue("insert", self.a)
        p.command("next")
        p.update(dict(shuffle=True))
        self.clock.seek(0.3)
        queue, index, base = p.queue[:], p.index, p.base
        p.play_preview(self.preview)
        p.command("seek", 70)
        p.notes[str(self.preview)] = dict(offset=3)
        p = self.reopen()
        self.assertEqual((p.queue, p.index, p.base), (queue, index, base))
        self.assertNotIn(str(self.preview), p.notes)
        self.assertAlmostEqual(p.status()["position"], 0.3)
        p.update(dict(shuffle=False))
        self.assertEqual(p.index, 1)

    def test_nested_interlude_survives_audition(self):
        p = self.p
        p.insert_album([self.c, self.a])
        p.command("next")
        p.play_preview(self.preview)
        p.update(dict(shuffle=True))
        p.update(dict(shuffle=False))
        self.clock.end(90)
        p._tick()
        self.assertEqual(p.queue, [self.a, self.c, self.a, self.b, self.c])
        self.assertEqual(p.index, 2)
        p.command("next")
        self.assertEqual(p.queue, self.ids)
        self.assertEqual(p.cur["id"], self.b)

    def test_empty_queue_does_not_gain_a_permanent_item(self):
        p = self.p
        p.change_queue("clear")
        p.play_preview(self.preview)
        p.cancel_preview(self.preview)
        self.assertEqual(p.queue, [])
        self.assertIsNone(p.cur)
        p.play_preview(self.preview)
        self.assertEqual(p.queue, [self.preview])
        self.assertTrue(p.status()["playing"])
        p = self.reopen()
        self.assertEqual(p.queue, [])
        self.assertIsNone(p.cur)
        p.play_preview(self.preview)
        p.change_queue("append", self.a)
        p.change_queue("remove", p.index)
        self.assertEqual(p.queue, [self.a])
        self.assertEqual(p.cur["id"], self.a)

    def test_starting_an_album_retires_preview(self):
        p = self.p
        self.lib.edit(self.b, dict(album="新专辑"))
        p.play_preview(self.preview)
        p.play_album(dict(album="新专辑"))
        self.assertEqual(p.queue, [self.a, self.b, self.b, self.c])
        self.assertEqual(p.index, 1)
        p.play_preview(self.preview)
        p._save()
        state = json.loads(p.config.read_text(encoding="utf-8"))
        self.assertEqual(state["albumRuns"], {"新专辑": [1]})
        self.assertEqual(state["interlude"], [1])
        self.assertEqual(state["index"], 1)
        p.command("next")
        self.assertEqual(p.queue, self.ids)
