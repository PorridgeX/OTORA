"""Exercise Player, the planner worker, SQLite and the real PCM callback together."""

import json
import threading
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from resonance.library import Library
from resonance.player import Player
from resonance.smart_mix import MixPlan, plan_mix
from tests import test_engine as audio


class MixQueueTests(unittest.TestCase):
    ready = audio.AudioTests.ready

    def setUp(self):
        audio.AudioTests.setUp(self)
        files = [self.root / f"{letter}.wav" for letter in "abc"]
        self.first, self.second, self.third = [
            audio.signal(path, length=2.5, frequency=tone)
            for path, tone in zip(files, (643, 725, 801))
        ]
        self.lib = Library(self.root / "db")
        self.lib.scan(files)
        with patch.object(Player, "_run", lambda player: None):
            self.p = Player(self.lib, self.root, engine=self.engine, media=False)
        self.addCleanup(self.p.close)
        self.a, self.b, self.c = self.p.queue
        self.p.update({"volume": 1, "repeat": "off"})
        self.plan = MixPlan(start=1.25, length=.75, skip=.125, gain_db=0)
        planner = patch("resonance.smart_mix.plan_mix", return_value=self.plan)
        self.planner = planner.start()
        self.addCleanup(planner.stop)

    def play(self, *, enable=True):
        if enable:
            self.p.update({"smartMix": True})
        self.p.command("play")
        self.sink = self.ready()

    def tick(self, *, wait=True):
        with self.p.lock:
            self.p._tick()
            worker = self.p.mix.worker
        if wait and worker:
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive())
        return worker

    def arm(self):
        self.tick()
        audio.wait_for(lambda: self.sink.session.current.mix is not None)

    def render(self, count):
        result = self.sink.render(count)
        # This virtual device consumes the samples immediately.
        self.sink.session.dac_until = 0
        self.engine._wake.set()
        return result

    def ordinary_splice(self):
        # No overlap plan: the decoder keeps only its normal 250ms buffer.
        parts = []
        current = self.sink.session.current
        for _ in range(19):
            audio.wait_for(lambda: current.produced - current.consumed >= 6000)
            parts.append(self.render(6000))
        audio.wait_for(lambda: current.following is not None and current.following.produced >= 1000)
        parts.append(self.render(7000))
        np.testing.assert_array_equal(np.vstack(parts), np.vstack((self.first, self.second[:1000])))
        self.assertEqual(self.p.status()["track"]["id"], self.b)
        self.assertAlmostEqual(self.lib.get(self.a)["listened"], 2.5)
        self.assertEqual(self.sink.session.underruns, 0)

    def test_offline_planner_to_dac_with_real_excerpts(self):
        # Two test oscillators with quiet edges, no music, no physical sink.
        # Run the production planner on the actual WAVs and let it choose
        # both the overlap duration and how much padding is safe to skip.
        self.planner.side_effect = plan_mix
        files = [self.root / f"probe-{i}.wav" for i in range(2)]
        t = np.arange(30 * 8000) / 8000
        envelope = np.clip(np.minimum(t - .25, 29.7 - t) * 2, 0, 1)
        for path, hz in zip(files, (75, 100)):
            samples = np.rint(np.sin(t * 2 * np.pi * hz) * envelope * 5000).astype("<i2")
            with wave.open(str(path), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", ""))
                stream.writeframes(samples.tobytes())
        self.lib.scan(files)
        self.p.change_queue("clear")
        self.p.change_queue("appendMany", [self.lib.id_for_path(path) for path in files])
        self.p.command("seek", 21.)
        self.play()
        self.tick()
        current = self.sink.session.current
        plan = current.mix_plan
        self.assertIsNotNone(plan)
        self.assertGreater(plan.skip, 0)
        while current.position(48000) < plan.start - 1.4:
            audio.wait_for(lambda: current.produced - current.consumed >= 6000)
            self.render(6000)
        audio.wait_for(lambda: current.mix is not None)
        frames = round((plan.start - current.start) * 48000) + round(plan.length * 48000) - current.consumed
        out = self.render(frames + 4800)
        state = self.p.status()
        self.assertTrue(np.isfinite(out).all())
        self.assertGreater(np.max(np.abs(out[-4800:])), .05)
        self.assertEqual((state["index"], state["transitions"], state["underruns"]), (1, 1, 0))
        self.assertAlmostEqual(state["position"], plan.skip + plan.length + .1, delta=2 / 48000)
        self.p.command("pause")
        self.assertAlmostEqual(self.lib.stats()["listened"], plan.start + plan.length + .1 - 21., delta=2 / 48000)

    def test_visual_clock_and_persistent_stats_count_the_overlap_exactly_once(self):
        self.play()
        self.p.notes[str(self.b)] = {"offset": .2}
        self.p.mix.lyrics = Mock(return_value={"lines": []})
        self.arm()
        original, upcoming, _ = self.planner.call_args.args
        self.assertEqual((original["id"], upcoming["id"]), (self.a, self.b))
        self.assertEqual(upcoming["_mixOffset"], .2)
        self.assertNotIn("_mixLyrics", self.p.cur)
        self.assertNotIn("_mixLyrics", self.p.prepared[1])
        self.render(78000)  # A at 1.625s, halfway through the transition.
        for meters in (False, True):
            state = self.p.status(meters=meters)
            self.assertEqual((state["track"]["id"], state["mix"]["next"]["id"]), (self.a, self.b))
            self.assertAlmostEqual(state["mix"]["progress"], .5)
            self.assertEqual(state["index"], 0)
        out = self.render(24000)  # B at .125s + .75s + .125s = 1s.
        np.testing.assert_array_equal(out[-6000:], self.second[42000:48000])
        state = self.p.status()
        self.assertEqual((state["index"], state["track"]["id"], state["position"]), (1, self.b, 1.))
        self.assertFalse({"mix", "mixProgress", "_mixEnd", "_mixedSeconds", "_mixSlot"} & state.keys())
        self.assertEqual(self.p.prepared[1]["id"], self.c)
        self.assertEqual(self.p.status()["transitions"], 1)
        self.p.command("pause")
        self.p._save()
        saved = json.loads(self.p.config.read_text(encoding="utf-8"))
        self.assertEqual((saved["index"], saved["position"]), (1, 1.))
        self.assertAlmostEqual(self.lib.get(self.a)["listened"], 2.)
        self.assertAlmostEqual(self.lib.get(self.b)["listened"], .125)
        self.assertEqual(self.lib.get(self.a)["plays"], 1)
        self.assertEqual(self.lib.get(self.b)["plays"], 0)
        self.assertAlmostEqual(self.lib.stats()["listened"], (78000 + 24000) / 48000)

    def test_disabled_by_default_and_turning_off_mid_overlap_restores_ordinary_playback(self):
        self.play(enable=False)
        self.tick()
        self.planner.assert_not_called()
        self.p.update({"smartMix": True})
        self.arm()
        self.render(78000)
        self.p.update({"smartMix": False})
        self.assertNotIn("mix", self.p.status())
        tail = self.render(43000)
        np.testing.assert_array_equal(tail[3840:-1000], self.first[81840:])
        np.testing.assert_array_equal(tail[-1000:], self.second[:1000])
        self.assertEqual(self.p.status()["index"], 1)
        self.assertAlmostEqual(self.lib.get(self.a)["listened"], 2.5)

    def test_queue_edit_retracts_the_old_preview_and_never_records_it(self):
        self.play()
        self.arm()
        self.render(78000)
        self.p.change_queue("remove", 1)
        self.assertNotIn("mix", self.p.status())
        audio.wait_for(lambda: (nxt := self.sink.session.current.following)
                       and nxt.path == self.lib.get(self.c)["path"] and nxt.produced >= 1000)
        tail = self.render(43000)
        np.testing.assert_array_equal(tail[-1000:], self.third[:1000])
        self.assertEqual(self.p.status()["track"]["id"], self.c)
        self.assertEqual(self.lib.get(self.b)["listened"], 0)

    def test_stale_worker_cannot_publish_to_a_new_occurrence_of_the_same_song(self):
        started, release = threading.Event(), threading.Event()

        def delayed(first, second, active):
            started.set()
            release.wait(2)
            return self.plan

        self.planner.side_effect = delayed
        self.play()
        worker = self.tick(wait=False)
        try:
            self.assertTrue(started.wait(2))
            self.p.change_queue("insert", self.b)
            self.assertEqual(self.p.queue, [self.a, self.b, self.b, self.c])
        finally:
            release.set()
            worker.join(timeout=3)
        self.assertIsNone(self.sink.session.current.mix_plan)
        self.assertIsNone(self.p.mix.request)
        self.arm()
        self.render(96001)
        self.assertEqual(self.p.status()["index"], 1)
        self.assertEqual(self.p.prepared[0], 2)

    def test_performance_hold_defers_while_pure_mode_also_clears_an_armed_plan(self):
        self.play()
        busy = threading.Event()
        busy.set()
        self.p.mix.deferred = busy.is_set
        self.tick()
        self.planner.assert_not_called()
        busy.clear()
        self.arm()
        self.p.update({"pureListening": True})
        self.tick()
        self.assertTrue(self.p.settings["smartMix"])
        self.assertIsNone(self.sink.session.current.mix_plan)
        self.planner.assert_called_once()
        self.ordinary_splice()
        self.p.update({"pureListening": False})
        self.arm()
        self.assertEqual(self.planner.call_count, 2)

    def test_repeat_one_loop_and_end_of_queue_are_ineligible(self):
        self.play()
        self.p.update({"repeat": "one"})
        self.tick()
        self.p.command("loop", [0, 1])
        self.sink = self.ready()
        self.tick()
        self.p.update({"repeat": "off"})
        self.p.change_queue("jump", 2)
        self.sink = self.ready()
        self.tick()
        self.planner.assert_not_called()

    def test_declined_plan_does_not_retry_or_interfere_with_pcm(self):
        self.planner.return_value = None
        self.play()
        self.tick()
        self.tick()
        self.planner.assert_called_once()
        self.ordinary_splice()

    def test_analysis_failure_leaves_regular_gapless_playback_intact(self):
        self.planner.side_effect = ValueError("fixture")
        self.play()
        with self.assertLogs(level="ERROR"):
            self.tick()
        self.tick()
        self.planner.assert_called_once()
        self.ordinary_splice()
