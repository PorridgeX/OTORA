"""Drive the real overlap path with temporary PCM test signals, no sound card."""

import unittest
from types import SimpleNamespace

import numpy as np

from tests import test_engine as fixtures


class OverlapTests(unittest.TestCase):
    setUp = fixtures.AudioTests.setUp
    ready = fixtures.AudioTests.ready

    def prepare(self, *, length=.4, start=.5, skip=.05, second_length=1.4, gain=0, rate=48000):
        self.next = self.root / "second.wav"
        self.other = fixtures.signal(self.next, frequency=730, length=second_length, rate=rate)
        self.engine.load(self.path, paused=True)
        self.assertTrue(self.engine.prepare_slot(self.next, 0, 51, 0))
        self.plan = SimpleNamespace(start=start, length=length, skip=skip, gain_db=gain)
        self.assertTrue(self.engine.set_mix_plan(self.plan, 0, 51))
        self.engine.pause(False)
        return self.ready()

    def test_render_crosses_both_boundaries_and_continues_the_second_fifo_once(self):
        stream = self.prepare()
        old = stream.session.current
        self.assertIsNotNone(old.mix)
        count = 19200
        t = np.linspace(0, np.pi / 2, count)[:, None]
        head = self.other[2400:21600]
        overlap = self.data[24000:43200] * np.cos(t) + head * np.sin(t)
        expected = np.vstack((self.data[:24000], overlap, self.other[21600:22400]))
        out = np.vstack([stream.render(n) for n in (23937, 25, 8352, 2000, 9686)])
        np.testing.assert_allclose(out, expected, atol=2e-7)
        stream.session.dac_until = 0
        state = self.engine.transport_status()
        self.assertEqual((state["transitions"], state["_slot"]), (1, 51))
        self.assertAlmostEqual(state["position"], 22400 / 48000)
        self.assertAlmostEqual(state["_mixEnd"], .9)
        self.assertAlmostEqual(state["_mixedSeconds"], .45)
        self.assertNotIn("mixProgress", state)
        np.testing.assert_array_equal(stream.render(1024), self.other[22400:23424])
        self.assertEqual(state["underruns"], 0)
        self.engine.seek(.6)
        self.assertNotIn("_mixedSeconds", self.engine.transport_status())

    def test_overlap_clock_tracks_pause_and_seek_drops_an_inflight_transition(self):
        stream = self.prepare()
        stream.render(33600)
        stream.session.dac_until = 0
        state = self.engine.status()
        self.assertEqual((state["transitions"], state["_mixSlot"]), (0, 51))
        self.assertAlmostEqual(state["mixProgress"], .5)
        self.engine.pause(True)
        fixtures.wait_for(lambda: not stream.active)
        self.assertFalse(stream.render(128).any())
        self.assertAlmostEqual(self.engine.transport_status()["mixProgress"], .5)
        self.engine.pause(False)
        self.ready().render(480)
        self.engine.seek(.75)
        resumed = self.ready()
        self.assertNotIn("mixProgress", self.engine.status())
        np.testing.assert_array_equal(resumed.render(1000), self.data[36000:37000])

    def test_disabling_mid_mix_preserves_the_entire_next_intro(self):
        stream = self.prepare()
        stream.render(33600)
        self.assertTrue(self.engine.set_mix_plan(None, 0, None))
        self.assertNotIn("mixProgress", self.engine.transport_status())
        tail = stream.render(15400)
        np.testing.assert_array_equal(tail[3840:14400], self.data[37440:])
        np.testing.assert_array_equal(tail[14400:], self.other[:1000])
        self.assertEqual(self.engine.transport_status()["_slot"], 51)

    def test_stale_slot_and_short_successor_return_to_ordinary_splice(self):
        stream = self.prepare(second_length=.1)
        self.assertIsNone(stream.session.current.mix)
        self.assertFalse(self.engine.set_mix_plan(self.plan, 4, 51))
        self.assertTrue(self.engine.prepare_slot(self.next, 0, 52, 0))
        self.assertFalse(self.engine.set_mix_plan(self.plan, 0, 51))
        np.testing.assert_array_equal(stream.render(48300), np.vstack([self.data, self.other[:300]]))
        self.assertEqual(self.engine.transport_status()["_slot"], 52)

    def test_different_sample_rates_and_song_fades_share_one_output_clock(self):
        self.engine.configure({"fadeInMs": 200, "fadeOutMs": 350})
        stream = self.prepare(rate=44100)
        out = stream.render(43500)
        self.assertLess(np.max(np.abs(out[:32])), .001)
        state = self.engine.transport_status()
        self.assertEqual((state["sourceRate"], state["sampleRate"]), (44100, 48000))
        self.assertGreater(np.max(np.abs(out[-400:])), .1)
        self.assertEqual(state["transitions"], 1)
        self.assertFalse(state["error"])

    def test_pause_release_stops_at_handoff_and_resume_fades_in_the_next_song(self):
        self.engine.configure({"fadeInMs": 100, "fadeOutMs": 150})
        stream = self.prepare()
        stream.render(42000)
        self.engine.pause(True)
        out = stream.render(1440)
        self.assertFalse(out[1200:].any())
        self.assertEqual(self.engine.status()["transitions"], 0)
        fixtures.wait_for(lambda: not stream.active)
        self.engine.pause(False)
        resumed = self.ready().render(5000)
        self.assertEqual(self.engine.status()["transitions"], 1)
        self.assertAlmostEqual(float(resumed[0, 0]), 0)
        np.testing.assert_array_equal(resumed[-128:], self.other[26472:26600])

    def test_peak_control_and_level_correction_do_not_leak_into_the_next_song(self):
        stream = self.prepare(gain=-4)
        mix = stream.session.current.mix
        # Exercise the actual callback on correlated full-scale stereo peaks.
        for block in stream.session.current.queue:
            block[:] = (.97, -.485)
        mix.head[:] = (.97, -.485)
        out = stream.render(44000)
        self.assertGreater(out[33600, 0], .97)
        self.assertLess(out[24000:43200, 0].max(), 1)
        np.testing.assert_array_equal(out[24000:43200, 0], -2 * out[24000:43200, 1])
        np.testing.assert_array_equal(out[-800:], self.other[21600:22400])

    def test_queue_edit_during_overlap_never_commits_the_discarded_successor(self):
        stream = self.prepare()
        stream.render(33600)
        replacement = self.root / "third.wav"
        samples = fixtures.signal(replacement, frequency=333, length=.4)
        self.assertTrue(self.engine.prepare_slot(replacement, 0, 52, 0))
        fixtures.wait_for(lambda: (nxt := stream.session.current.following) and nxt.path == str(replacement)
                          and nxt.produced > 1000)
        tail = stream.render(15400)
        self.assertEqual(self.engine.status()["_slot"], 52)
        self.assertEqual(self.engine.status()["transitions"], 1)
        np.testing.assert_array_equal(tail[-1000:], samples[:1000])

    def test_read_ahead_grows_only_near_transition_and_recovers_afterwards(self):
        self.data = fixtures.signal(self.path, length=5)
        stream = self.prepare(start=4, length=.95, second_length=5)
        current = stream.session.current
        self.assertIsNone(current.following)
        self.assertLessEqual(current.produced, 48000 // 4 + 4095)
        for _ in range(15):
            fixtures.wait_for(lambda: current.produced - current.consumed >= 8000)
            stream.render(8000)
        fixtures.wait_for(lambda: current.mix is not None)
        self.assertTrue(current.eof)
        self.assertLessEqual(current.following.produced, 60000 + 4095)
        stream.render(117600)
        self.assertEqual(self.engine.status()["transitions"], 1)
        new = stream.session.current
        self.assertEqual(new.consumed, 48000)
        self.assertLessEqual(new.produced - new.consumed, 48000 // 4 + 4095)
        self.assertFalse(stream.session.underruns)
