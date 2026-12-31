"""Drive shared WASAPI session changes without touching a physical device."""

import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import patch

import numpy as np

from resonance import engine as audio
from resonance.audio_source import open_audio, probe_options
from tests.test_engine import _DEVICE, _Sink, signal, wait_for


class OutputReuseTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "probe.wav"
        self.data = signal(self.path, frequency=1279)
        self.streams = []
        self.hints = []
        self.fail = False

        def open_stream(target, device):
            self.hints.append(target.latency_hint)
            if self.fail:
                self.fail = False
                raise audio._OutputUnavailable("reopen")
            stream = _Sink(target, device)
            self.streams.append(stream)
            return stream

        stack.enter_context(patch.object(audio, "_outputs", return_value=[dict(_DEVICE, id="shared")]))
        stack.enter_context(patch.object(audio, "_claim_output", side_effect=lambda *args: nullcontext(_DEVICE)))
        stack.enter_context(patch.object(audio, "_open_stream", open_stream))
        stack.enter_context(patch.object(audio, "_OUTPUT_POLL", 3))
        self.engine = audio.Engine()
        stack.callback(self.engine.close)
        self.engine.configure({"volume": 1})

    def ready(self):
        wait_for(lambda: self.engine.transport_status()["playing"] and self.streams[-1].active
                 and self.streams[-1].session.session is self.engine._session)
        return self.streams[-1]

    def test_reuse_primed_audio_only_and_release_on_pause(self):
        self.engine.load(self.path)
        first = self.ready()
        np.testing.assert_array_equal(first.render(767), self.data[:767])
        for time in (.375, .15, .625):
            self.engine.seek(time)
            self.assertIs(first, self.ready())
            start = round(48000 * time)
            np.testing.assert_array_equal(first.render(515), self.data[start:start + 515])
        self.engine.load(self.path)
        self.assertIs(first, self.ready())
        np.testing.assert_array_equal(first.render(2048), self.data[:2048])
        self.engine.pause(True)
        wait_for(lambda: not first.active)
        self.engine.pause(False)
        second = self.ready()
        self.assertIsNot(first, second)
        np.testing.assert_array_equal(second.render(256), self.data[2048:2304])
        self.engine.stop()
        wait_for(lambda: not second.active)

    def test_new_policy_and_dead_stream_cannot_reuse(self):
        self.engine.load(self.path)
        first = self.ready()
        self.engine.configure({"device": "shared"})
        second = self.ready()
        self.assertIsNot(first, second)
        self.assertFalse(first.active)
        self.engine._output.check_at = 0
        self.assertFalse(self.engine._output.reusable(self.engine._session))
        self.engine.stop()
        wait_for(lambda: not second.active)

    def test_low_latency_failure_and_repeated_underrun_get_more_headroom(self):
        with patch.object(audio, "_OUTPUT_POLL", .025):
            self.fail = True
            self.engine.load(self.path)
            self.ready()
            self.assertEqual(self.hints, [.02, .05])
        self.engine.stop()
        wait_for(lambda: not self.streams[-1].active)
        self.engine._output.safe_route = None
        self.engine.load(self.path)
        stream = self.ready()
        self.engine._session.underruns = 2
        self.engine.seek(.25)
        self.assertIsNot(stream, self.ready())
        self.assertEqual(self.hints[-2:], [.02, .05])

    def test_output_restart_uses_last_committed_block(self):
        self.engine.load(self.path)
        stream = self.ready()
        stream.render(480)
        session = self.engine._session
        session.dac_until = 0
        # Model the point during rendering before the callback publishes its clock.
        session.current.consumed += 480
        self.assertAlmostEqual(self.engine.transport_status()["position"], .01)
        self.engine.configure({"device": "shared"})
        np.testing.assert_array_equal(self.ready().render(128), self.data[480:608])

    def test_probe_only_shortcuts_known_wave_headers_without_advancing(self):
        data = self.path.read_bytes()
        padding = b"JUNK\x03\x00\x00\x00abc\x00"
        for content, quick in [(data, True), (data[:12] + padding + data[12:], True),
                               (data[:20] + b"\x03\x00" + data[22:], True),
                               (data[:20] + b"\x06\x00" + data[22:], False),
                               (data[:21], False), (b"RIFF", False)]:
            self.path.write_bytes(content)
            with open_audio(self.path) as stream:
                opts = probe_options(stream)
                self.assertEqual(opts["protocol_whitelist"], "pipe,fd")
                self.assertEqual("probesize" in opts, quick)
                self.assertEqual(stream.tell(), 0)
