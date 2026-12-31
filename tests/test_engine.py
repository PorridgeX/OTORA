"""No music files or hardware required. All fixtures are temporary test signals."""

from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import av
import numpy as np

from resonance import engine as audio


def signal(path, *, frequency=1000, rate=48000, length=1.0, amplitude=0.125):
    indices = np.arange(round(rate * length))
    mono = np.rint(32767 * amplitude * np.sin(2 * np.pi * frequency * indices / rate))
    stereo = np.column_stack([mono, -mono]).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, rate, len(indices), "NONE", "not compressed"))
        output.writeframes(stereo.tobytes())
    return stereo.astype("f") / 32768.0


def wait_for(predicate, timeout=3.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("Timed out waiting for audio worker")


def fade(length):
    return np.sin(np.linspace(0, np.pi / 2, length))[:, None] ** 2


_DEVICE = dict(id=42, default=True, api="Windows WASAPI", channels=2, sampleRate=48000, name="Test sink")


class SharedStreamTests(unittest.TestCase):
    def test_windows_device_fallback_stays_on_the_system_mixer(self):
        names = ["Windows WDM-KS", "ASIO", "MME", "Windows DirectSound", "Windows WASAPI"]
        apis = [dict(name=name, default_output_device=i) for i, name in enumerate(names)]
        devices = [
            dict(name="Test", hostapi=i, max_output_channels=2, default_samplerate=48000)
            for i in range(len(names))
        ]
        with patch.object(audio, "sd") as sd, patch.object(audio, "os", SimpleNamespace(name="nt")):
            sd.query_hostapis.return_value = apis
            sd.query_devices.return_value = devices
            self.assertEqual([d["id"] for d in audio._portaudio_outputs()], [4])
            sd.query_devices.return_value = devices[:-1]
            self.assertEqual([d["id"] for d in audio._portaudio_outputs()], [2, 3])
            sd.query_devices.return_value = devices[:2]
            self.assertEqual(audio._portaudio_outputs(), [])

    def test_stream_uses_float_pcm_and_system_conversion(self):
        session = SimpleNamespace(rate=48000, channels=2, callback=object())
        for api in ("Windows WASAPI", "MME"):
            with self.subTest(api=api), patch.object(audio, "sd") as sd:
                stream = audio._open_stream(session, dict(_DEVICE, api=api))
                self.assertIs(stream, sd.OutputStream.return_value)
                sd.OutputStream.assert_called_once()
                params = sd.OutputStream.call_args.kwargs
                self.assertEqual(params["device"], _DEVICE["id"])
                self.assertEqual(params["samplerate"], session.rate)
                self.assertEqual(params["channels"], session.channels)
                self.assertEqual(params["dtype"], "float32")
                self.assertIs(params["callback"], session.callback)
                if api == "Windows WASAPI":
                    sd.WasapiSettings.assert_called_once_with(auto_convert=True)
                    self.assertIs(params["extra_settings"], sd.WasapiSettings.return_value)
                else:
                    sd.WasapiSettings.assert_not_called()
                    self.assertIsNone(params.get("extra_settings"))

    def test_refreshes_missing_wasapi_id_only_after_last_stream_closes(self):
        usb = dict(_DEVICE, id="endpoint-USB")
        with (
            patch.object(audio, "sd") as sd,
            patch.object(audio, "_find_portaudio_device", side_effect=[None, _DEVICE]) as find,
        ):
            sd._initialized = 1
            with audio._claim_output(_DEVICE), self.assertRaises(audio._OutputUnavailable):
                with audio._claim_output(usb, refresh=True):
                    self.fail("must not invalidate an open stream")
            sd._terminate.assert_not_called()
            with audio._claim_output(usb) as resolved:
                self.assertEqual(resolved, _DEVICE)
                self.assertEqual(find.call_count, 2)
            sd._terminate.assert_called_once()
            sd._initialize.assert_called_once()
            self.assertEqual(audio._pa_users, 0)

    def test_legacy_device_migrates_to_windows_identity(self):
        with (
            patch.object(audio, "os", SimpleNamespace(name="nt")),
            patch.object(audio, "_portaudio_outputs", return_value=[_DEVICE]),
            patch.object(audio.windows_outputs, "endpoint_id", return_value="usb-1"),
        ):
            self.assertEqual(audio.migrate_device(42), "usb-1")
            self.assertEqual(audio.migrate_device(99), -1)
            self.assertEqual(audio.migrate_device(-1), -1)
            self.assertEqual(audio.migrate_device("usb-1"), "usb-1")


class _Sink:
    """Manually advance the actual callback without opening a sound card."""

    def __init__(self, session, device):
        self.session = session
        self.active = False

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    close = abort = stop

    def render(self, count):
        output = np.empty((count, self.session.channels), dtype="f")
        timing = SimpleNamespace(currentTime=0, outputBufferDacTime=0)
        flags = SimpleNamespace(output_underflow=False)
        try:
            self.session.callback(output, count, timing, flags)
        except audio.sd.CallbackStop:
            self.stop()
        return output


class AudioTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.root / "临时信号.wav"
        self.data = signal(self.path)
        self.sinks = []

        def open_stream(*args):
            result = _Sink(*args)
            self.sinks.append(result)
            return result

        stack.enter_context(patch.object(audio, "_open_stream", open_stream))
        self.devices = stack.enter_context(patch.object(audio, "_outputs", return_value=[_DEVICE]))
        self.engine = audio.Engine()
        stack.callback(self.engine.close)
        self.engine.configure(dict(volume=1))

    def ready(self):
        wait_for(
            lambda: (
                self.engine.status()["error"]
                or (self.engine.status()["playing"] and self.sinks[-1].active)
            )
        )
        self.assertFalse(self.engine.status()["error"])
        return self.sinks[-1]

    def test_pause_seek_resume_stop(self):
        self.engine.load(self.path, paused=True)
        wait_for(lambda: not self.engine.status()["loading"])
        self.assertFalse(self.sinks)
        self.assertEqual(self.engine.status()["duration"], 1.0)
        self.engine.pause(False)
        stream = self.ready()
        np.testing.assert_array_equal(stream.render(1920), self.data[:1920])
        self.engine.pause(True)
        wait_for(lambda: not stream.active)
        self.assertAlmostEqual(self.engine.status()["position"], 0.04)
        self.engine.seek(0.666)
        wait_for(lambda: not self.engine.status()["loading"])
        self.assertFalse(self.engine.status()["playing"])
        self.engine.pause(False)
        start = round(0.666 * 48000)
        np.testing.assert_array_equal(self.ready().render(792), self.data[start : start + 792])
        self.engine.stop()
        self.assertFalse(self.engine.status()["path"])
        self.assertFalse(self.engine.status()["playing"])
        self.assertFalse(self.engine.status()["ended"])

    def test_transport_poll_skips_meters_and_does_not_cache_display_levels(self):
        self.engine.load(self.path)
        stream = self.ready()
        stream.render(4096)
        stream.session.dac_until = 0
        meter = stream.session.meter
        with patch.object(meter, "read", wraps=meter.read) as read:
            transport = self.engine.transport_status()
            read.assert_not_called()
            state = self.engine.status()
            read.assert_called_once_with(48000)
            self.assertGreater(state.pop("peak"), 0)
            self.assertTrue(all(state.pop("channelPeaks")))
            self.assertGreater(max(state.pop("spectrum")), 0)
            self.assertEqual(transport, state)
            meter.write(np.zeros_like(meter.buffer))
            silent = self.engine.status()
            self.assertEqual(silent["peak"], 0)
            self.assertEqual(silent["channelPeaks"], [0, 0])
            self.assertEqual(silent["spectrum"], [0] * 64)

    def test_eq_gain_and_stereo_spectrum(self):
        # A 1 kHz anti-phase signal would cancel if the FFT summed L+R.
        bands = [0] * 10
        bands[5] = -6
        self.engine.configure(dict(eq=bands, replaygain=True, preamp=-2))
        self.engine.load(self.path, gain_db=5)
        data = self.ready().render(8192)
        status = self.engine.status()
        json.dumps(status, allow_nan=False)
        self.assertEqual(status["effectiveGain"], 3)
        self.assertAlmostEqual(status["peak"], 0.125 * 10 ** (-3 / 20), places=4)
        self.assertEqual(len(status["spectrum"]), 64)
        self.assertGreater(max(status["spectrum"]), 0.6)
        edges = audio._bins(48000)
        self.assertLessEqual(abs(edges[np.argmax(status["spectrum"])] - 85), 10)
        self.assertTrue(np.isfinite(data).all())
        self.engine.configure(dict(volume=0))
        self.assertEqual(np.count_nonzero(self.sinks[-1].render(480)[128:]), 0)

    def test_24_bit_pcm_precision_and_bounded_read_ahead(self):
        # Include LSB-only changes that a 16-bit intermediary would discard.
        integer = np.tile(np.array([0, 1, 2, -1, -2, 1234567, -8388608, 8388607], dtype="<i4"), 48000)
        packed = integer.view("u1").reshape(-1, 4)[:, :3].tobytes()
        with wave.open(str(self.path), "wb") as target:
            target.setparams((2, 3, 48000, len(integer) // 2, "NONE", "not compressed"))
            target.writeframes(packed)
        self.engine.load(self.path)
        stream = self.ready()
        track = stream.session.current
        self.assertLessEqual(track.produced, 48000 // 4 + 4095)
        rendered = stream.render(4096)
        expected = integer[:8192].reshape(-1, 2) / 8388608
        np.testing.assert_array_equal(rendered, expected)

    def test_single_track_repeat_and_dynamic_queue_replacement(self):
        data = signal(self.path, length=0.052)
        alternate = self.root / "alternate.wav"
        signal(alternate, frequency=196, length=0.079)
        self.engine.load(self.path, paused=True)
        self.engine.prepare(alternate)
        self.engine.pause(False)
        stream = self.ready()
        self.engine.prepare(self.path)
        wait_for(
            lambda: (
                stream.session.current.following
                and stream.session.current.following.path == str(self.path)
                and stream.session.current.following.eof
            )
        )
        block = stream.render(len(data) * 2 + 128)
        np.testing.assert_array_equal(block[:-128], np.vstack([data, data]))
        self.assertFalse(block[-128:].any())
        wait_for(lambda: self.engine.status()["ended"])
        self.assertEqual(self.engine.status()["transitions"], 1)

    def test_splice_has_no_silence_dropped_or_duplicate_samples(self):
        first = signal(self.path, frequency=732, length=0.085)
        path2 = self.root / "next.wav"
        second = signal(path2, frequency=1234, length=0.11)
        self.engine.load(self.path, paused=True)
        self.engine.prepare(path2)
        self.engine.pause(False)
        stream = self.ready()
        data = stream.render(len(first) + 403)
        np.testing.assert_array_equal(data, np.vstack([first, second[:403]]))
        status = self.engine.status()
        self.assertEqual(status["path"], str(path2))
        self.assertEqual(status["transitions"], 1)
        self.assertFalse(status["ended"])
        tail = stream.render(len(second))
        np.testing.assert_array_equal(tail[:-403], second[403:])
        self.assertFalse(tail[-403:].any())
        wait_for(lambda: self.engine.status()["ended"])
        self.assertEqual(self.engine.status()["underruns"], 0)
        self.assertFalse(self.engine.status()["playing"])

    def test_prefetch_cancellation_and_failed_prefetch(self):
        first = signal(self.path, length=0.042)
        self.engine.load(self.path, paused=True)
        self.engine.prepare(self.path)
        self.engine.pause(False)
        stream = self.ready()
        self.engine.prepare(None)
        out = stream.render(len(first) + 100)
        self.assertFalse(out[len(first) :].any())
        wait_for(lambda: self.engine.status()["ended"])
        self.engine.prepare(self.root / "missing.flac")
        self.engine.pause(False)
        replay = self.ready().render(len(first) + 100)
        np.testing.assert_array_equal(replay[: len(first)], first)
        wait_for(lambda: self.engine.status()["ended"])
        self.assertFalse(self.engine.status()["error"])

    def test_fades_cross_callbacks_and_splice_without_changing_the_clock(self):
        first = signal(self.path, frequency=721, length=0.2)
        other = self.root / "next.wav"
        second = signal(other, frequency=173, length=0.2)
        self.engine.configure({"fadeInMs": 100, "fadeOutMs": 80, "volume": 0.6, "preamp": -3})
        self.engine.load(self.path, paused=True)
        self.engine.prepare(other)
        self.engine.pause(False)
        stream = self.ready()
        head = stream.render(315)
        middle = stream.render(len(first) - len(head) + 2000)
        state = self.engine.status()
        self.assertEqual((state["transitions"], state["path"]), (1, str(other)))
        self.assertEqual(stream.session.current.consumed, 2000)
        end = stream.render(len(second) - 2000 + 80)
        wait_for(lambda: self.engine.status()["ended"])
        result = np.vstack((head, middle, end))
        gain = 0.6 * 10 ** (-3 / 20)
        for i, raw in enumerate([first, second]):
            expected = raw * gain
            expected[:4800] *= fade(4800)
            expected[-3840:] *= fade(3840)[::-1]
            actual = result[i * len(raw):(i + 1) * len(raw)]
            np.testing.assert_allclose(actual, expected, atol=3e-8)
            self.assertTrue(np.all(np.abs(actual) <= np.abs(raw * gain) + 1e-8))
        self.assertFalse(result[-80:].any())
        self.assertEqual(len(self.sinks), 1)
        self.assertEqual(self.engine.status()["underruns"], 0)

    def test_short_track_scales_both_fades_and_ignores_broken_prefetch(self):
        raw = signal(self.path, length=0.05)
        self.engine.configure({"fadeInMs": 2500, "fadeOutMs": 5000})
        self.engine.load(self.path, paused=True)
        self.engine.prepare(self.root / "missing.wav")
        self.engine.pause(False)
        rendered = self.ready().render(2500)
        wait_for(lambda: self.engine.status()["ended"])
        expected = raw * np.vstack((fade(800), fade(1600)[::-1]))
        np.testing.assert_allclose(rendered[:2400], expected, atol=5e-8)
        self.assertFalse(rendered[2400:].any())
        self.assertFalse(self.engine.status()["error"])

    def test_enabling_fade_near_end_does_not_jump_or_restart_the_tail(self):
        data = signal(self.path, length=0.1)
        self.engine.load(self.path)
        stream = self.ready()
        np.testing.assert_array_equal(stream.render(3500), data[:3500])
        self.engine.configure({"fadeOutMs": 2500})
        first = stream.render(700)
        self.engine.configure({"fadeOutMs": 0})
        second = stream.render(600)
        np.testing.assert_allclose(np.vstack((first, second)), data[3500:] * fade(1300)[::-1], atol=5e-8)

    def test_stalled_sink_during_manual_fade_cannot_block_new_track(self):
        self.engine.configure({"fadeOutMs": 20})
        self.engine.load(self.path)
        old = self.ready()
        old.render(512)
        self.engine.load(self.path)
        # Don't pump the old callback again. The worker must eventually leave it.
        new = self.ready()
        self.assertFalse(old.active)
        self.assertIsNot(new, old)
        np.testing.assert_array_equal(new.render(512), self.data[:512])

    def test_manual_change_drains_only_a_bounded_tail_then_starts_at_zero(self):
        other = self.root / "next.wav"
        second = signal(other, frequency=245)
        self.engine.configure({"fadeInMs": 50, "fadeOutMs": 300})
        self.engine.load(self.path)
        old = self.ready()
        old.render(3200)
        self.engine.load(other)
        self.assertEqual(self.engine.status()["path"], str(other))
        release = np.vstack((old.render(1000), old.render(7000)))
        np.testing.assert_allclose(release[:7200], self.data[3200:10400] * fade(7200)[::-1], atol=5e-8)
        self.assertFalse(release[7200:].any())
        new = self.ready()
        self.assertFalse(old.active)
        self.assertEqual(self.engine.status()["position"], 0)
        np.testing.assert_allclose(new.render(2400), second[:2400] * fade(2400), atol=5e-8)
        self.assertEqual(new.session.current.consumed, 2400)

    def test_pause_and_resume_use_full_fades_without_replaying_audio(self):
        # Keep both transport ramps clear of the track's own intro and outro.
        data = signal(self.path, length=2, frequency=733)
        self.engine.configure({"fadeInMs": 180, "fadeOutMs": 600})
        self.engine.load(self.path)
        stream = self.ready()
        stream.render(9000)
        track = stream.session.current
        self.assertLess(track.produced - track.consumed, 28800)
        self.engine.pause(True)
        self.assertFalse(self.engine.status()["playing"])
        self.assertTrue(self.engine.status()["fadingOut"])
        # The release exceeds the 250 ms read-ahead. Give the decoder time
        # to refill between callbacks instead of depending on machine speed.
        blocks = []
        for i in range(6):
            wait_for(lambda: track.produced - track.consumed >= 4800)
            with patch.object(audio.time, "perf_counter", return_value=10 + i / 10) as clock:
                blocks.append(stream.render(4800 if i < 5 else 4937))
                self.assertEqual(track.consumed, 9000 + (i + 1) * 4800)
                if i < 5:
                    # The DAC has played half this block, not all queued PCM.
                    clock.return_value += 0.05
                    state = self.engine.status()
                    self.assertFalse(state["playing"] or state["ended"])
                    self.assertTrue(state["fadingOut"])
                    self.assertAlmostEqual(state["position"], (track.consumed - 2400) / 48000)
        release = np.vstack(blocks)
        np.testing.assert_allclose(release[:28800], data[9000:37800] * fade(28800)[::-1], atol=5e-8)
        self.assertFalse(release[28800:].any())
        wait_for(lambda: not stream.active and not self.engine.status()["fadingOut"])
        self.assertFalse(stream.render(512).any())
        self.assertAlmostEqual(self.engine.status()["position"], 37800 / 48000)
        self.engine.pause(False)
        stream = self.ready()
        resumed = np.vstack((stream.render(2400), stream.render(6600)))
        np.testing.assert_allclose(resumed[:8640], data[37800:46440] * fade(8640), atol=5e-8)
        np.testing.assert_array_equal(resumed[8640:], data[46440:46800])
        self.assertEqual(self.engine.status()["underruns"], 0)

    def test_pause_and_resume_reverse_from_the_current_gain(self):
        self.engine.configure({"fadeInMs": 100, "fadeOutMs": 80})
        self.engine.load(self.path)
        stream = self.ready()
        # These simulated callbacks consume 230 ms without real-time pacing.
        wait_for(lambda: stream.session.current.produced >= 11040)
        stream.render(5000)
        self.engine.pause(True)
        release = fade(3840)[::-1]
        np.testing.assert_allclose(stream.render(1500), self.data[5000:6500] * release[:1500], atol=5e-8)
        self.engine.pause(False)
        self.assertFalse(self.engine.status()["fadingOut"])
        attack = release[1500] + (1 - release[1500]) * fade(4800)
        np.testing.assert_allclose(stream.render(700), self.data[6500:7200] * attack[:700], atol=5e-8)
        self.engine.pause(True)
        tail = stream.render(4000)
        np.testing.assert_allclose(tail[:3840], self.data[7200:11040] * attack[700] * release, atol=5e-8)
        self.assertFalse(tail[3840:].any())
        wait_for(lambda: not stream.active and not self.engine.status()["fadingOut"])
        self.assertEqual(len(self.sinks), 1)
        self.assertAlmostEqual(self.engine.status()["position"], 11040 / 48000)

    def test_zero_fades_pause_and_resume_on_the_next_frame(self):
        self.engine.configure({"fadeInMs": 0, "fadeOutMs": 0})
        self.engine.load(self.path)
        stream = self.ready()
        np.testing.assert_array_equal(stream.render(515), self.data[:515])
        self.engine.pause(True)
        self.assertFalse(self.engine.status()["fadingOut"])
        self.assertFalse(stream.render(400).any())
        wait_for(lambda: not stream.active)
        self.assertAlmostEqual(self.engine.status()["position"], 515 / 48000)
        self.engine.pause(False)
        np.testing.assert_array_equal(self.ready().render(608), self.data[515:1123])

    def test_pause_near_end_cannot_commit_prefetched_song(self):
        data = signal(self.path, length=0.2)
        self.engine.configure({"fadeOutMs": 80})
        self.engine.load(self.path, paused=True)
        self.engine.prepare(self.path)
        self.engine.pause(False)
        stream = self.ready()
        self.assertIsNotNone(stream.session.current.following)
        stream.render(len(data) - 880)
        self.engine.pause(True)
        release = stream.render(4200)
        self.assertTrue(release[:880].any())
        self.assertFalse(release[880:].any())
        wait_for(lambda: not stream.active and not self.engine.status()["fadingOut"])
        status = self.engine.status()
        self.assertEqual(status["transitions"], 0)
        self.assertAlmostEqual(status["position"], 0.2)
        self.assertFalse(status["playing"] or status["ended"])

    def test_paused_and_playing_seek_on_96k_output_obey_fade_and_mute(self):
        self.devices.return_value = [dict(_DEVICE, sampleRate=96000)]
        data = signal(self.path, rate=96000, length=2)
        self.engine.configure({"fadeInMs": 300, "fadeOutMs": 300})
        self.engine.load(self.path, paused=True)
        self.engine.seek(0.5)
        wait_for(lambda: not self.engine.status()["loading"])
        self.assertAlmostEqual(self.engine.status()["position"], 0.5)
        self.assertFalse(self.sinks)
        self.engine.pause(False)
        stream = self.ready()
        track = stream.session.current
        first = stream.render(16000)
        wait_for(lambda: track.produced - track.consumed >= 13000)
        out = np.vstack((first, stream.render(13000)))
        np.testing.assert_allclose(out[:28800], data[48000:76800] * fade(28800), atol=5e-8)
        np.testing.assert_array_equal(out[28800:], data[76800:77000])
        # Scrubbing an already playing stream still uses the 30 ms de-click.
        self.engine.seek(1)
        stream = self.ready()
        out = stream.render(3600)
        np.testing.assert_allclose(out[:2880], data[96000:98880] * fade(2880), atol=5e-8)
        np.testing.assert_array_equal(out[2880:], data[98880:99600])
        self.engine.configure({"volume": 0})
        self.assertFalse(stream.render(512)[128:].any())
        self.engine.load(self.path)
        self.assertFalse(stream.render(4096).any())
        self.engine.stop()
        self.assertFalse(stream.render(1024).any())

    def test_fade_settings_are_atomic_and_rapid_replacements_cancel_stale_tails(self):
        for value in [False, -1, 5001, 12.5, "50", None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.engine.configure({"volume": 0, "fadeInMs": 1, "fadeOutMs": value})
        self.engine.load(self.path)
        old = self.ready()
        np.testing.assert_array_equal(old.render(512), self.data[:512])
        self.engine.configure({"fadeOutMs": 5000})
        self.engine.load(self.root / "nonexistent.wav")
        self.engine.load(self.path)
        self.engine.pause(True)
        self.assertFalse(old.render(1024).any())
        wait_for(lambda: not old.active and not self.engine.status()["loading"])
        self.assertFalse(self.engine.status()["error"])
        self.assertFalse(self.engine.status()["playing"])

    def test_no_output_and_device_recovery(self):
        self.devices.return_value = []
        self.engine.load(self.path)
        wait_for(lambda: self.engine.status()["error"])
        self.assertIn("设备", self.engine.status()["error"])
        self.devices.return_value = [_DEVICE]
        self.engine.configure(dict(device=42))
        self.ready()
        self.assertEqual(self.engine.status()["device"], _DEVICE["name"])
        self.engine.configure(dict(device=43))
        wait_for(lambda: self.engine.status()["error"])
        self.assertIn("设备", self.engine.status()["error"])

    @patch.object(audio, "_OUTPUT_POLL", 0.04)
    def test_live_default_switch_rebuilds_pcm_and_retains_position_and_next(self):
        self.engine.load(self.path)
        self.engine.prepare(self.path)
        first = self.ready()
        first.render(4800)
        # Do not interrupt for an unrelated insertion or a failed Windows probe.
        usb = dict(_DEVICE, id=43, name="USB", sampleRate=96000, default=False)
        self.devices.return_value = [_DEVICE, usb]
        polls = self.devices.call_count
        wait_for(lambda: self.devices.call_count > polls)
        self.devices.side_effect = audio._ProbeFailed()
        wait_for(lambda: self.devices.call_count > polls + 1)
        self.assertTrue(first.active)
        self.devices.return_value = [dict(usb, default=True), dict(_DEVICE, default=False)]
        self.devices.side_effect = None
        wait_for(lambda: len(self.sinks) > 1)
        second = self.ready()
        self.assertFalse(first.active)
        self.assertEqual(self.engine.status()["sampleRate"], 96000)
        self.assertAlmostEqual(self.engine.status()["position"], 0.1, delta=0.002)
        self.assertEqual(second.session.current.request, (str(self.path), 0))
        self.assertTrue(second.render(960).any())
        wait_for(lambda: self.engine.status()["position"] >= 0.109)
        self.assertAlmostEqual(self.engine.status()["position"], 0.11, delta=0.002)

    @patch.object(audio, "_OUTPUT_POLL", 0.03)
    def test_pinned_device_reconnects_after_fallback_even_if_index_changes(self):
        # Both have the same friendly name. Only the endpoint IDs are stable.
        usb = dict(_DEVICE, id="usb", default=False)
        system = dict(_DEVICE, id="system")
        self.devices.return_value = [system, usb]
        indexes = {"system": 10, "usb": 11}
        def find(endpoint):
            return dict(_DEVICE, id=indexes[endpoint])

        with patch.object(audio, "_find_portaudio_device", side_effect=find) as resolve:
            self.engine.configure({"device": "usb"})
            self.engine.load(self.path)
            self.ready()
            self.assertEqual(resolve.call_args.args, ("usb",))
            self.devices.return_value = [system]
            wait_for(lambda: len(self.sinks) == 2)
            self.assertEqual(resolve.call_args.args, ("system",))
            indexes["usb"] = 26
            self.devices.return_value = [system, usb]
            wait_for(lambda: len(self.sinks) == 3)
            self.assertEqual(resolve.call_args.args, ("usb",))
            self.assertEqual(self.ready().session.settings.device, "usb")

    @patch.object(audio, "_OUTPUT_POLL", 0.03)
    def test_wait_recover_and_cancel_without_advancing_clock(self):
        self.engine.load(self.path)
        first = self.ready()
        first.render(4800)
        self.devices.return_value = []
        first.stop()
        wait_for(lambda: self.engine.status()["outputWaiting"])
        stopped = self.engine.status()
        self.assertFalse(stopped["playing"] or stopped["ended"])
        self.devices.return_value = [_DEVICE]
        wait_for(lambda: len(self.sinks) > 1)
        second = self.ready()
        self.assertAlmostEqual(self.engine.status()["position"], stopped["position"])
        self.devices.return_value = []
        wait_for(lambda: self.engine.status()["outputWaiting"])
        self.engine.pause(True)
        self.devices.return_value = [_DEVICE]
        wait_for(lambda: not self.engine.status()["loading"])
        self.assertFalse(self.engine.status()["outputWaiting"] or second.active)
        self.assertFalse(self.engine.status()["playing"])
        self.assertEqual(len(self.sinks), 2)

    def test_paused_output_changes_before_resume(self):
        # The usual anti-phase fixture would cancel when downmixed to mono.
        with wave.open(str(self.path), "wb") as out:
            out.setparams((1, 2, 48000, len(self.data), "NONE", ""))
            out.writeframes((self.data[:, 0] * 32768).astype("<i2").tobytes())
        self.engine.load(self.path)
        stream = self.ready()
        stream.render(4800)
        self.engine.pause(True)
        wait_for(lambda: not stream.active)
        self.devices.return_value = [dict(_DEVICE, id=11, sampleRate=96000, channels=1)]
        self.engine.pause(False)
        wait_for(lambda: len(self.sinks) > 1)
        new = self.ready()
        self.assertEqual(new.session.channels, 1)
        self.assertEqual(new.session.rate, 96000)
        self.assertAlmostEqual(self.engine.status()["position"], 0.1)
        self.assertTrue(new.render(480).any())

    @patch.object(audio, "_OUTPUT_POLL", 0.025)
    @patch.object(audio, "_CALLBACK_TIMEOUT", 0.16)
    def test_stalled_output_reopens_but_drained_track_ends(self):
        self.engine.load(self.path)
        first = self.ready()
        first.render(4800)
        # Simulate a driver that stopped calling back but still reports active.
        wait_for(lambda: len(self.sinks) == 2)
        second = self.ready()
        self.assertFalse(first.active)
        self.assertAlmostEqual(self.engine.status()["position"], 0.1)
        at_close = []

        def close():
            at_close.append(second.session.ended)
            second.stop()

        with patch.object(second, "close", close):
            second.session.draining = True
            wait_for(lambda: self.engine.status()["ended"])
        self.assertEqual(at_close, [False])
        self.assertFalse(second.active)
        self.assertEqual(len(self.sinks), 2)

    @patch.object(audio, "_OUTPUT_POLL", 0.04)
    def test_new_device_temporarily_busy_uses_pending_seek(self):
        with patch.object(audio, "_open_stream", side_effect=audio._OutputUnavailable("设备忙")) as opening:
            self.engine.load(self.path, position=0.3)
            wait_for(lambda: self.engine.status()["outputWaiting"])
            self.engine.seek(0.6)
            wait_for(lambda: self.engine.status()["outputWaiting"] and opening.call_count >= 2)
        wait_for(lambda: self.engine.status()["playing"])
        self.assertFalse(self.engine.status()["outputWaiting"])
        self.assertAlmostEqual(self.engine.status()["position"], 0.6)
        self.assertTrue(self.ready().render(480).any())

    def test_shared_resamples_96_khz_and_splices_the_next_rate(self):
        original = signal(self.path, rate=96000, length=0.1)
        second = self.root / "second.wav"
        following = signal(second, rate=48000, frequency=500, length=0.15)
        self.engine.load(self.path, paused=True)
        self.engine.prepare(second)
        self.engine.pause(False)
        stream = self.ready()
        status = self.engine.status()
        self.assertEqual((status["sourceRate"], status["sampleRate"]), (96000, 48000))
        self.assertEqual((status["outputFormat"], status["outputChannels"]), ("float32", 2))
        frames = stream.render(4800 + 400)
        # Exclude the resampling filter's boundary samples when comparing amplitudes.
        np.testing.assert_allclose(frames[64:4736], original[::2][64:-64], atol=5e-5)
        np.testing.assert_array_equal(frames[4800:], following[:400])
        status = self.engine.status()
        self.assertEqual((status["sourceRate"], status["sampleRate"]), (48000, 48000))
        self.assertEqual(status["transitions"], 1)
        self.assertEqual(len(self.sinks), 1)

    def test_shared_96_khz_device_retains_volume_and_dsp(self):
        self.devices.return_value = [dict(_DEVICE, sampleRate=96000)]
        original = signal(self.path, rate=96000)
        self.engine.configure(dict(volume=0.5, preamp=-3, replaygain=True))
        self.engine.load(self.path, gain_db=-3)
        stream = self.ready()
        status = self.engine.status()
        self.assertEqual((status["sourceRate"], status["sampleRate"]), (96000, 96000))
        self.assertEqual(status["effectiveGain"], -6)
        np.testing.assert_allclose(stream.render(1024), original[:1024] * 0.5 * 10 ** (-6 / 20), atol=1e-6)

    def test_bad_input_and_rapid_replacement(self):
        bad = self.root / "corrupt.wav"
        bad.write_bytes(b"not a wave stream")
        self.engine.load(bad)
        wait_for(lambda: self.engine.status()["error"])
        self.assertFalse(self.engine.status()["playing"])
        with self.assertRaises(ValueError):
            self.engine.configure(dict(volume=float("nan")))
        for _ in range(20):
            self.engine.load(bad)
            self.engine.load(self.path)
            self.engine.seek(0.6)
        np.testing.assert_array_equal(self.ready().render(480), self.data[28800:29280])

    def test_codec_conversion_and_seeking(self):
        # Encode local test signals with the same FFmpeg build we ship.
        for ext, codec in [
            ("flac", "flac"),
            ("mp3", "libmp3lame"),
            ("m4a", "aac"),
            ("opus", "libopus"),
            ("aiff", "pcm_s16be"),
        ]:
            if codec not in av.codecs_available:
                continue
            with self.subTest(codec=codec):
                source = self.root / ("signal." + ext)
                with av.open(str(source), "w") as container:
                    stream = container.add_stream(codec, rate=48000)
                    stream.layout = "stereo"
                    pcm = np.rint(self.data * 32768).astype("<i2")
                    frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="stereo")
                    frame.sample_rate = 48000
                    for packet in stream.encode(frame):
                        container.mux(packet)
                    for packet in stream.encode(None):
                        container.mux(packet)
                track = audio._Track(source, start=0.65)
                session = audio._Session(track, False, audio._Settings())
                session.rate = 44100
                session.channels = 2
                blocks = audio._decode(track, session)
                next(blocks)
                frames = np.vstack(list(blocks))
                self.assertAlmostEqual(len(frames) / 44100, 0.35, delta=0.05)
                self.assertGreater(np.abs(frames).max(), 0.05)


if __name__ == "__main__":
    unittest.main()
