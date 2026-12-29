"""Playback coordinator tests with a real SQLite library and no physical output."""

from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import numpy as np

from resonance import engine as audio
from resonance.library import Library
from resonance.player import Player


class Clock:
    """A deterministic media clock. Tests decide when a transition is observed."""

    def __init__(self):
        self.loads = 0
        self.stop()

    def configure(self, values):
        pass

    def stop(self):
        self.state = dict(
            path="", playing=False, loading=False, position=0.0, ended=False, transitions=0, error=""
        )
        self.upcoming = None
        self.paused = True

    close = stop

    def load(self, path, paused=False, position=0.0, gain_db=0.0):
        self.stop()
        self.loads += 1
        self.state.update(path=path, position=position)
        self.pause(paused)

    def pause(self, paused):
        self.paused = paused
        self.state.update(playing=not paused and not self.state["ended"] and not self.state["loading"])

    def seek(self, seconds):
        self.state.update(position=seconds, ended=False, playing=not self.paused)

    def prepare(self, path, gain_db=0.0):
        self.upcoming = path

    def splice(self, seconds=0.0):
        assert self.upcoming
        self.state.update(path=self.upcoming, position=seconds, transitions=self.state["transitions"] + 1)
        self.upcoming = None

    def end(self, duration):
        self.state.update(position=duration, playing=False, ended=True)

    def status(self):
        return dict(self.state)


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(audio, "_outputs", return_value=[]))
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        folder = self.root / "tracks"
        folder.mkdir()
        for i, seconds in enumerate([1.0, 2.0, 4.0, 0.04]):
            with wave.open(str(folder / f"{i}.wav"), "wb") as output:
                output.setparams((2, 2, 48000, 0, "NONE", ""))
                output.writeframes(bytes(round(48000 * seconds) * 4))
        self.lib = Library(self.root / "db")
        self.lib.scan([folder])
        self.ids = self.lib.query_ids({})
        self.a, self.b, self.c, self.d = self.ids
        # Pump _tick explicitly and avoid races against the UI poll period.
        self.stack.enter_context(patch.object(Player, "_run", lambda player: None))
        self.stack.callback(lambda: self.player.close())
        self.reopen()

    def reopen(self, engine=None):
        if hasattr(self, "player"):
            self.player.close()
        self.clock = engine or Clock()
        self.player = Player(self.lib, self.root, engine=self.clock, media=False)
        return self.player

    def test_monitor_skips_levels_but_ui_reads_full_status(self):
        p = self.player
        p.start({}, self.b)
        with (
            patch.object(self.clock, "transport_status", create=True, wraps=self.clock.status) as monitor,
            patch.object(self.clock, "status", wraps=self.clock.status) as display,
        ):
            p._tick()
            monitor.assert_called_once_with()
            display.assert_not_called()
            self.assertTrue(p.status()["playing"])
            display.assert_called_once_with()

    def test_output_device_change_preserves_position_and_playback_state(self):
        p = self.player
        p.start({}, self.b)
        self.clock.seek(0.5)
        for playing, device in ((True, 42), (False, 43)):
            if not playing:
                p.command("pause")
            p.update(dict(device=device))
            self.assertEqual(p.settings["device"], device)
            self.assertEqual(p.status()["playing"], playing)
            self.assertEqual(p.status()["position"], 0.5)
            self.assertEqual(p.cur["id"], self.b)

    def test_device_change_preserves_pending_queue_advance(self):
        p = self.player
        p.start({}, self.a)
        self.clock.end(1.0)
        p.update(dict(device=42))
        p._tick()
        self.assertEqual(p.cur["id"], self.b)
        self.assertTrue(p.status()["playing"])

    def test_fade_durations_are_independent_and_persist_without_reloading(self):
        p = self.player
        self.assertEqual((p.settings["fadeInMs"], p.settings["fadeOutMs"]), (0, 0))
        p.start({}, self.b)
        loads = self.clock.loads
        p.update({"fadeInMs": 125})
        p.update({"fadeOutMs": 5000})
        self.assertEqual(self.clock.loads, loads)
        p = self.reopen()
        self.assertEqual((p.settings["fadeInMs"], p.settings["fadeOutMs"]), (125, 5000))
        for key in ("fadeInMs", "fadeOutMs"):
            for value in (False, -1, 5001, 21.5, "700", None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    p.update({key: value, "volume": 0.99})
        self.assertEqual((p.settings["fadeInMs"], p.settings["fadeOutMs"]), (125, 5000))
        self.assertNotEqual(p.settings["volume"], 0.99)

    def test_pause_saves_the_audible_end_of_a_long_release(self):
        p = self.player
        p.update({"fadeOutMs": 1200})
        p.start({}, self.c)
        self.clock.seek(0.2)
        with patch("resonance.player.time.monotonic", return_value=10.0) as now:
            p.command("pause")
            self.clock.state.update(position=0.86, fadingOut=True)
            now.return_value = 10.66  # The ordinary 650 ms save deadline has elapsed.
            p._tick()
            self.assertTrue(0 < p.update_at <= now.return_value)
            self.clock.state.update(position=1.4, fadingOut=False)
            now.return_value = 11.2
            p._tick()
        self.assertEqual(p.update_at, 0)
        self.assertAlmostEqual(json.loads(p.config.read_text(encoding="utf-8"))["position"], 1.4)
        self.assertAlmostEqual(self.lib.stats()["listened"], 1.4)

    def test_bad_saved_fade_resets_only_the_corrupt_value(self):
        self.player.close()
        settings = {"volume": 0.18, "fadeInMs": 5500, "fadeOutMs": 1700}
        (self.root / "session.json").write_text(json.dumps({"settings": settings}), encoding="utf-8")
        self.player = Player(self.lib, self.root, engine=Clock(), media=False)
        saved = self.player.settings
        self.assertEqual((saved["volume"], saved["fadeInMs"], saved["fadeOutMs"]), (0.18, 0, 1700))

    def test_obsolete_output_settings_are_ignored_and_removed_on_save(self):
        options = dict(preamp=-2, volume=0.23, eq=[-1] * 10, replaygain=True, device=42)
        obsolete = {
            "exclusive": True, "direct": True, "exclusiveEvent": True,
            "exclusiveGuard": False, "exclusiveGuardDb": -40, "guardNative": True,
            "outputMode": "direct", "outputBufferFrames": 960,
        }
        self.player.start({}, self.b)
        self.player.close()
        path = self.root / "session.json"
        previous = json.loads(path.read_text(encoding="utf-8"))
        previous["settings"].update(options, **obsolete)
        path.write_text(json.dumps(previous), encoding="utf-8")
        self.clock = Clock()
        with patch.object(self.clock, "configure") as configure:
            self.player = Player(self.lib, self.root, engine=self.clock, media=False)
            self.assertFalse(self.player.status()["playing"])
            self.assertEqual(self.player.cur["id"], self.b)
            self.assertTrue(obsolete.keys().isdisjoint(self.player.settings))
            self.player.update(obsolete)
            for call in configure.call_args_list:
                self.assertTrue(obsolete.keys().isdisjoint(call.args[0]))
        settings = self.reopen().settings
        self.assertEqual({k: settings[k] for k in options}, options)
        saved = json.loads(path.read_text(encoding="utf-8"))["settings"]
        self.assertTrue(obsolete.keys().isdisjoint(saved))

    def test_browser_layouts_are_per_page_and_persistent(self):
        p = self.player
        p.start({}, self.b)
        loads = self.clock.loads
        chosen = {"songs": "grid", "artist": "list", "albumDetail": "grid", "history": "list"}
        p.update({"browseLayouts": {**chosen, "bogus": "grid", "album": "bogus"}})
        self.assertEqual(p.settings["browseLayouts"], chosen)
        self.assertEqual(self.clock.loads, loads)
        self.assertEqual(self.reopen().settings["browseLayouts"], chosen)
        self.player.update({"browseLayouts": 1})
        self.assertEqual(self.player.settings["browseLayouts"], {})

    def test_progress_style_survives_restart_without_reloading_audio(self):
        p = self.player
        self.assertEqual(p.settings["progressStyle"], "wave")
        p.start({}, self.b)
        loads = self.clock.loads
        p.update({"progressStyle": "line"})
        self.assertEqual(self.clock.loads, loads)
        self.assertEqual(self.reopen().settings["progressStyle"], "line")
        with self.assertRaises(ValueError):
            self.player.update({"progressStyle": "unsupported"})
        self.assertEqual(self.player.settings["progressStyle"], "line")

    def test_lyric_style_survives_restart_without_reloading_audio(self):
        p = self.player
        self.assertEqual(p.settings["lyricStyle"], "ambient")
        self.assertEqual(p.settings["lyricLayout"], "diagonal")
        self.assertIs(p.settings["autoHideLyrics"], True)
        self.assertIs(p.settings["lyricCountIn"], True)
        p.start({}, self.b)
        loads = self.clock.loads
        p.update({"lyricStyle": "classic", "lyricLayout": "vertical", "autoHideLyrics": False, "lyricCountIn": False})
        self.assertEqual(self.clock.loads, loads)
        self.assertEqual(self.reopen().settings["lyricStyle"], "classic")
        self.assertEqual(self.player.settings["lyricLayout"], "vertical")
        self.assertIs(self.player.settings["autoHideLyrics"], False)
        self.assertIs(self.player.settings["lyricCountIn"], False)
        with self.assertRaises(ValueError):
            self.player.update({"lyricCountIn": "false"})
        with self.assertRaises(ValueError):
            self.player.update({"autoHideLyrics": "false"})
        with self.assertRaises(ValueError):
            self.player.update({"lyricStyle": "unsupported"})
        with self.assertRaises(ValueError):
            self.player.update({"lyricLayout": "unsupported"})

    def test_legacy_text_animation_does_not_disable_audio_word_timing(self):
        self.player.close()
        settings = {"estimateWords": False, "onlineLyrics": False}
        (self.root / "session.json").write_text(json.dumps({"settings": settings}), encoding="utf-8")
        self.player = Player(self.lib, self.root, engine=Clock(), media=False)
        self.assertNotIn("estimateWords", self.player.settings)
        self.assertIs(self.player.settings["audioWordTiming"], True)
        self.assertIs(self.player.settings["onlineLyrics"], False)
        self.player.update({"audioWordTiming": False})
        self.assertIs(self.reopen().settings["audioWordTiming"], False)
        with self.assertRaises(ValueError):
            self.player.update({"audioWordTiming": 1})

    def test_automatic_lyric_alignment_is_independent_and_persistent(self):
        p = self.player
        self.assertIs(p.settings["autoAlignLyrics"], True)
        p.start({}, self.b)
        loads = self.clock.loads
        p.update({"autoAlignLyrics": False})
        self.assertEqual(self.clock.loads, loads)
        saved = self.reopen().settings
        self.assertIs(saved["autoAlignLyrics"], False)
        self.assertIs(saved["onlineLyrics"], True)
        self.assertIs(saved["audioWordTiming"], True)
        for bad in (0, 1, "false", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.player.update({"autoAlignLyrics": bad})
        self.assertIs(self.player.settings["autoAlignLyrics"], False)
        self.player.update({"onlineLyrics": False, "autoAlignLyrics": True})
        self.assertIs(self.reopen().settings["autoAlignLyrics"], True)
        self.assertIs(self.player.settings["onlineLyrics"], False)

    def test_language_timing_switches_are_independent_and_persistent(self):
        p = self.player
        switches = ("mandarinTiming", "japaneseTiming", "englishTiming")
        for language in switches:
            self.assertIs(p.settings[language], True)
            p.update({language: False})
            p = self.reopen()
            for key in (*switches, "audioWordTiming", "autoAlignLyrics"):
                self.assertIs(p.settings[key], key != language)
            for bad in (0, 1, "true", None):
                with self.subTest(language=language, bad=bad), self.assertRaises(ValueError):
                    p.update({language: bad})
            p.update({language: True})
        self.assertIs(self.reopen().settings["englishTiming"], True)

    def test_hide_credits_is_a_display_preference(self):
        self.assertIs(self.player.settings["hideLyricCredits"], True)
        self.player.update({"hideLyricCredits": False})
        self.assertIs(self.reopen().settings["hideLyricCredits"], False)
        self.assertIs(self.player.settings["audioWordTiming"], True)
        with self.assertRaises(ValueError):
            self.player.update({"hideLyricCredits": 1})

    def test_portrait_lookup_preference_survives_restart(self):
        self.assertIs(self.player.settings["artistPhotos"], True)
        self.player.update({"artistPhotos": False})
        self.assertIs(self.reopen().settings["artistPhotos"], False)
        with self.assertRaises(ValueError):
            self.player.update({"artistPhotos": "yes"})

    def test_lyric_contrast_settings(self):
        p = self.player
        self.assertIs(p.settings["autoBrightness"], True)
        self.assertEqual(p.settings["lyricInk"], "auto")
        values = {"lyricBrightness": 82, "autoBrightness": False, "lyricInk": "black"}
        p.update(values)
        saved = self.reopen().settings
        self.assertEqual({k: saved[k] for k in values}, values)
        for key, bad in [("autoBrightness", 1), ("lyricBrightness", 101), ("lyricBrightness", False),
                         ("lyricBrightness", -1), ("lyricInk", "wrong")]:
            with self.assertRaises(ValueError):
                self.player.update({key: bad})

    def test_background_dimming_and_gpu_governor_are_independent(self):
        for key in ("ambientDimming", "adaptiveGpu"):
            self.assertIs(self.player.settings[key], True)
            with self.assertRaises(ValueError):
                self.player.update({key: 1})
            self.player.update({key: False})
            self.assertIs(self.reopen().settings[key], False)
        self.assertTrue(self.player.settings["autoBrightness"])
        self.assertTrue(self.player.settings["motion"])
        self.assertTrue(self.player.settings["spectrum"])

    def test_adaptive_frame_rate_persists_independently_of_gpu_switch(self):
        self.assertEqual(self.player.settings["adaptiveFps"], 60)
        for fps in (30, 60, 45):
            self.player.update({"adaptiveFps": fps})
            self.assertEqual(self.reopen().settings["adaptiveFps"], fps)
        self.player.update({"adaptiveGpu": False})
        self.assertEqual(self.reopen().settings["adaptiveFps"], 45)
        for value in (True, None, "60", 45.0, 0, 24, 48, 120):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.player.update({"adaptiveGpu": True, "adaptiveFps": value})
        self.assertFalse(self.player.settings["adaptiveGpu"])
        self.assertEqual(self.player.settings["adaptiveFps"], 45)

    def test_missing_or_invalid_saved_frame_rate_keeps_other_preferences(self):
        for fields in ({}, {"adaptiveFps": 30.0}, {"adaptiveFps": 90}, {"adaptiveFps": "45"}):
            with self.subTest(fields=fields):
                self.player.close()
                state = {"settings": {"adaptiveGpu": False, "lyricSize": 22, **fields}}
                (self.root / "session.json").write_text(json.dumps(state), encoding="utf-8")
                self.player = Player(self.lib, self.root, engine=Clock(), media=False)
                self.assertEqual(self.player.settings["adaptiveFps"], 60)
                self.assertFalse(self.player.settings["adaptiveGpu"])
                self.assertEqual(self.player.settings["lyricSize"], 22)

    def test_ambient_pulse_persists_including_static_background(self):
        self.assertEqual(self.player.settings["ambientPulse"], 125)
        for percent in (200, 100, 5, 0):
            self.player.update({"ambientPulse": percent})
            saved = self.reopen().settings
            self.assertEqual(saved["ambientPulse"], percent)
            self.assertTrue(saved["spectrum"])
            self.assertTrue(saved["autoBrightness"])
        for bad in (True, False, None, "100", 50.5, -5, 101, 205):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.player.update({"ambientPulse": bad})
        self.assertEqual(self.player.settings["ambientPulse"], 0)

    def test_ambient_richness_is_persistent_and_independent_of_motion(self):
        self.assertEqual(self.player.settings["ambientRichness"], 100)
        self.player.update({"ambientPulse": 0, "motion": False})
        for percent in (0, 65, 100, 200):
            self.player.update({"ambientRichness": percent})
            saved = self.reopen().settings
            self.assertEqual(saved["ambientRichness"], percent)
            self.assertEqual(saved["ambientPulse"], 0)
            self.assertFalse(saved["motion"])
        for bad in (True, None, "100", 50.5, -5, 101, 205):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.player.update({"ambientRichness": bad})
        self.assertEqual(self.player.settings["ambientRichness"], 200)

    def test_lyric_type_settings_and_reset(self):
        self.assertEqual(self.player.settings["lyricSize"], 29)
        for key in ("lyricWeight", "lyricWeightEn", "lyricWeightJa"):
            self.assertIsNone(self.player.settings[key])
        for size, weight in [(16, 300), (31, 650), (48, 900), (29, None)]:
            self.player.update({"lyricSize": size, "lyricWeight": weight})
            saved = self.reopen().settings
            self.assertEqual((saved["lyricSize"], saved["lyricWeight"]), (size, weight))
        for value in (15, 49, False, None, 21.5, "22"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.player.update({"lyricSize": value})
        for key in ("lyricWeight", "lyricWeightEn", "lyricWeightJa"):
            for value in (290, 910, 611, True, 600.0, "400"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.player.update({key: value})

    def test_legacy_lyric_weight_migrates_once_then_resets_independently(self):
        self.player.close()
        state = {"settings": {"lyricWeight": 650}}
        (self.root / "session.json").write_text(json.dumps(state), encoding="utf-8")
        self.player = Player(self.lib, self.root, engine=Clock(), media=False)
        keys = ("lyricWeight", "lyricWeightEn", "lyricWeightJa")
        self.assertEqual([self.player.settings[k] for k in keys], [650, 650, 650])
        for update, expected in (
            ({"lyricWeightEn": 300, "lyricWeightJa": 900}, [650, 300, 900]),
            ({"lyricWeight": 720}, [720, 300, 900]),
            ({"lyricWeightEn": None}, [720, None, 900]),
            ({"lyricWeightJa": None}, [720, None, None]),
        ):
            self.player.update(update)
            saved = self.reopen().settings
            self.assertEqual([saved[k] for k in keys], expected)

    def test_bad_saved_lyric_type_settings_do_not_reset_other_options(self):
        self.player.close()
        state = {"settings": {"lyricSize": 50, "lyricWeight": 325, "lyricWeightEn": 480,
                              "lyricBlur": 75, "ambientPulse": 177}}
        (self.root / "session.json").write_text(json.dumps(state), encoding="utf-8")
        self.player = Player(self.lib, self.root, engine=Clock(), media=False)
        self.assertEqual(self.player.settings["lyricSize"], 29)
        self.assertIsNone(self.player.settings["lyricWeight"])
        self.assertEqual(self.player.settings["lyricWeightEn"], 480)
        self.assertIsNone(self.player.settings["lyricWeightJa"])
        self.assertEqual(self.player.settings["lyricBlur"], 75)
        self.assertEqual(self.player.settings["ambientPulse"], 125)

    def test_lyric_blur_and_glow_persist_independently(self):
        for key in ("lyricBlur", "lyricGlow"):
            self.assertEqual(self.player.settings[key], 100)
        for blur, glow in ((0, 200), (67, 43), (200, 0)):
            self.player.update({"lyricBlur": blur})
            self.player.update({"lyricGlow": glow})
            saved = self.reopen().settings
            self.assertEqual((saved["lyricBlur"], saved["lyricGlow"]), (blur, glow))
        for key in ("lyricBlur", "lyricGlow"):
            for bad in (False, True, -1, 201, 85.5, "90", None):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    self.player.update({key: bad})
        self.assertEqual(self.player.settings["lyricBlur"], 200)
        self.assertEqual(self.player.settings["lyricGlow"], 0)

    def test_bad_saved_effect_only_resets_that_effect(self):
        for key, other in (("lyricBlur", "lyricGlow"), ("lyricGlow", "lyricBlur")):
            for bad in (False, -1, 201, 20.5, "90", None):
                with self.subTest(key=key, bad=bad):
                    self.player.close()
                    state = {"settings": {"lyricBrightness": 72, key: bad, other: 125}}
                    (self.root / "session.json").write_text(json.dumps(state), encoding="utf-8")
                    self.player = Player(self.lib, self.root, engine=Clock(), media=False)
                    self.assertEqual(self.player.settings[key], 100)
                    self.assertEqual(self.player.settings[other], 125)
                    self.assertEqual(self.player.settings["lyricBrightness"], 72)

    def test_artist_filter_limits_play_all_and_random(self):
        p = self.player
        for i, artist in zip(self.ids, ["A", "B", "C / A", "A"]):
            self.lib.edit(i, {"artist": artist})
        p.start({"artists": ["A", "C"]})
        self.assertEqual(p.queue, [self.a, self.c, self.d])
        self.lib.favorite_artist("A", True)
        p.start({"artists": "liked"}, randomize=True)
        self.assertCountEqual(p.queue, [self.a, self.c, self.d])
        p.update({"shuffle": False})
        self.assertEqual(p.queue, [self.a, self.c, self.d])
        with self.assertRaises(ValueError):
            p.start({"artists": []})
        self.assertEqual(p.queue, [self.a, self.c, self.d])

    def test_shuffle_edits_preserve_unshuffled_order_and_current_track(self):
        p = self.player
        p.start({}, self.b)
        self.clock.state["position"] = 0.4
        calls = self.clock.loads
        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            p.update(dict(shuffle=True))
        self.assertEqual(p.queue, [self.b, self.d, self.c, self.a])
        p.change_queue("remove", 2)
        p.change_queue("insert", self.c)
        p.change_queue("append", self.a)
        p.update(dict(shuffle=False))
        self.assertEqual(p.queue, self.ids + [self.a])
        self.assertEqual(p.index, 1)
        self.assertEqual(self.clock.loads, calls)
        self.assertAlmostEqual(p.status()["position"], 0.4)
        p.start({}, self.d, randomize=True)
        self.assertEqual(p.index, 0)
        self.assertEqual(p.cur["id"], self.d)
        self.assertCountEqual(self.ids, p.queue)

    def test_batch_edits_keep_exact_playing_copy_and_transport(self):
        p = self.player
        p.start({}, self.b)
        p.change_queue("appendMany", [self.b, self.a])
        p.change_queue("jump", 4)
        p.command("pause")
        p.command("seek", 0.35)
        loads = self.clock.loads
        version = p.status()["queueVersion"]
        p.change_queue("move", {"indices": [4, 2], "to": 0}, version)
        self.assertEqual(p.queue, [self.c, self.b, self.a, self.b, self.d, self.a])
        self.assertEqual(p.index, 1)
        self.assertEqual(self.clock.upcoming, self.lib.get(self.a)["path"])
        p.change_queue("move", {"indices": [0, 1], "to": 6}, p.queue_version)
        self.assertEqual(p.queue, [self.a, self.b, self.d, self.a, self.c, self.b])
        self.assertEqual(p.index, 5)
        p.change_queue("removeMany", [1, 0], p.queue_version)
        self.assertEqual(p.queue, [self.d, self.a, self.c, self.b])
        self.assertEqual(p.index, 3)
        p.change_queue("insertMany", [self.c, self.a])
        self.assertEqual(p.queue, [self.d, self.a, self.c, self.b, self.c, self.a])
        self.assertEqual(self.clock.upcoming, self.lib.get(self.c)["path"])
        self.assertEqual(self.clock.loads, loads)
        self.assertAlmostEqual(p.status()["position"], 0.35)
        self.assertFalse(p.status()["playing"])
        p.change_queue("removeMany", [0, 3, 4], p.queue_version)
        self.assertEqual(p.queue, [self.a, self.c, self.a])
        self.assertEqual(p.index, 2)
        self.assertFalse(p.status()["playing"])
        self.assertEqual(self.clock.loads, loads + 1)

    def test_stale_or_invalid_queue_edits_are_atomic(self):
        p = self.player
        p.start({}, self.b)
        old = p.queue_version
        p.change_queue("insertMany", [self.c, self.d], old)
        version, queue, loads = p.queue_version, p.queue[:], self.clock.loads
        move = {"indices": [0], "to": 1}
        for action, value, supplied in [
            ("move", move, old), ("move", move, None),
            ("clear", None, old), ("jump", 2, old), ("appendMany", [self.b], old),
            ("removeMany", [2], None), ("removeMany", [2], old),
            ("removeMany", [2, 2], version), ("removeMany", [True], version),
            ("move", {"indices": [0, 6], "to": 1}, version),
            ("move", {"indices": [2], "to": 7}, version),
            ("move", {"indices": [2], "to": False}, version),
            ("insertMany", [self.b, 999], None), ("appendMany", [True], None),
        ]:
            with self.subTest(action=action, value=value), self.assertRaises(ValueError):
                p.change_queue(action, value, supplied)
        with self.assertRaises(ValueError):
            p.insert_album([self.b], old)
        self.assertEqual((p.queue_version, p.queue, self.clock.loads), (version, queue, loads))
        self.assertEqual(p.index, 1)
        self.assertTrue(p.status()["playing"])

    def artist_scope(self):
        for track, artist in zip(self.ids, ["甲", "乙", "乙 / 甲", "甲"]):
            self.lib.edit(track, {"artist": artist})
        return {"artist": "甲", "sort": "title"}

    def test_artist_starts_immediately_and_returns_to_exact_duplicate_in_original_queue(self):
        p, opts = self.player, self.artist_scope()
        p.start({}, self.b)
        p.change_queue("appendMany", [self.b, self.c])
        p.change_queue("jump", 4)
        self.clock.seek(1.2)
        before = p.queue[:]
        p.play_artist(opts, self.c)
        self.assertEqual((p.queue, p.index), (before[:5] + [self.c, self.d, self.a] + before[5:], 5))
        self.assertTrue(p.status()["playing"])
        self.assertEqual(p.status()["position"], 0)
        self.assertAlmostEqual(self.lib.get(self.b)["listened"], 1.2)
        self.assertEqual(self.lib.get(self.b)["plays"], 1)
        loads = self.clock.loads
        for track in (self.d, self.a, self.c):
            self.assertEqual(self.clock.upcoming, self.lib.get(track)["path"])
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertEqual((p.queue, p.index, self.clock.loads), (before, 5, loads))
        self.assertFalse(p.is_interlude(p.index))

    def test_artist_reselection_replaces_only_that_block_and_preserves_pending_album(self):
        p, opts = self.player, self.artist_scope()
        p.start({}, self.a)
        p.command("pause")
        p.insert_album([self.d, self.b])
        p.play_artist(opts, self.a)
        self.assertTrue(p.status()["playing"])
        p.command("next")
        self.clock.seek(0.4)
        for track in (self.c, self.d, self.d):
            p.play_artist(opts, track)
            self.assertEqual((p.cur["id"], p.status()["position"]), (track, 0))
        self.assertEqual(p.queue, [self.a, self.d, self.a, self.c, self.d, self.b, *self.ids[1:]])
        for track in (self.a, self.c, self.d, self.b, self.b):
            p.command("next")
            self.assertEqual(p.cur["id"], track)
        self.assertEqual((p.queue, p.index), (self.ids, 1))

    def test_nested_artist_returns_first_to_the_previous_artist_then_the_main_queue(self):
        p, opts = self.player, self.artist_scope()
        p.start({}, self.b)
        p.play_artist(opts)
        outer = p.queue[:]
        self.assertEqual(p.cur["id"], self.a)
        p.play_artist({"artist": "乙"}, self.c)
        self.assertEqual(p.cur["id"], self.c)
        for track in (self.b, self.c):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertEqual((p.queue, p.index), (outer, 3))
        for track in (self.d, self.c):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertEqual((p.queue, p.index), (self.ids, 2))

    def test_artist_plays_in_view_order_despite_shuffle_and_repeat_one_then_resumes_both(self):
        p, opts = self.player, self.artist_scope()
        p.start({}, self.b)
        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            p.update({"shuffle": True, "repeat": "one"})
            before = p.queue[:]
            p.play_artist(opts, self.d)
        self.assertEqual(p.queue, before[:1] + [self.d, self.a, self.c] + before[1:])
        p = self.reopen()
        p.command("play")
        for track in (self.a, self.c, before[1], before[1]):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertEqual((p.queue, p.index, p.base), (before, 1, self.ids))
        self.assertEqual((p.settings["shuffle"], p.settings["repeat"]), (True, "one"))

    def test_artist_click_after_gapless_splice_uses_new_anchor_and_wraps_in_repeat_all(self):
        p, opts = self.player, self.artist_scope()
        p.start({}, self.c)
        p.update({"repeat": "all"})
        self.clock.splice(0.01)  # The last song started before the next status poll.
        p.play_artist(opts, self.c)
        self.assertEqual((p.queue, p.index), (self.ids + [self.c, self.d, self.a], 4))
        for track in (self.d, self.a, self.a):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertEqual((p.queue, p.index), (self.ids, 0))
        self.assertEqual(self.clock.upcoming, self.lib.get(self.b)["path"])

    def test_artist_at_queue_end_stops_without_repeat_and_empty_queue_becomes_regular(self):
        p, opts = self.player, self.artist_scope()
        p.start({}, self.d)
        p.update({"repeat": "off"})
        p.play_artist(opts, self.c)
        for track in (self.d, self.a):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertIsNone(self.clock.upcoming)
        self.clock.end(1.0)
        p._tick()
        self.assertEqual((p.queue, p.index), (self.ids, 3))
        self.assertFalse(p.status()["playing"])
        p.change_queue("clear")
        p.play_artist(opts, self.c)
        self.assertEqual((p.queue, p.index), ([self.c, self.d, self.a], 0))
        self.assertFalse(any(p.is_interlude(i) for i in range(3)))
        self.assertTrue(p.status()["playing"])

    def test_artist_started_in_empty_queue_survives_append_and_reselection(self):
        p, opts = self.player, self.artist_scope()
        p.change_queue("clear")
        p.play_artist(opts, self.d)
        p.play_artist(opts, self.a)
        self.assertEqual(p.queue, [self.a, self.c, self.d])
        p.change_queue("append", self.b)
        before = p.queue[:]
        p.play_artist(opts, self.c)
        self.assertEqual(p.queue, [self.a, self.c, self.d, self.a, self.c, self.d, self.b])
        self.assertEqual([i for i in range(len(p.queue)) if p.is_interlude(i)], [1, 2, 3])
        for track in (self.d, self.a, self.c):
            self.assertEqual(self.clock.upcoming, self.lib.get(track)["path"])
            self.clock.splice()
            p._tick()
        self.assertEqual((p.queue, p.index), (before, 1))
        p.command("previous")
        self.assertEqual(p.cur["id"], self.a)

    def test_empty_queue_artist_then_another_then_first_artist_restores_both(self):
        p, opts = self.player, self.artist_scope()
        p.change_queue("clear")
        p.play_artist(opts)
        original = p.queue[:]
        p.play_artist({"artist": "乙", "sort": "title"}, self.b)
        outer = p.queue[:]
        p.play_artist(opts, self.d)
        self.assertEqual((p.queue, p.index), (outer[:2] + [self.d, self.a, self.c] + outer[2:], 2))
        p = self.reopen()
        p.command("play")
        for _ in range(3):
            p.command("next")
        self.assertEqual((p.queue, p.index), (outer, 2))
        p.command("next")
        self.assertEqual((p.queue, p.index), (original, 1))

    def album_scope(self):
        for album, songs in (("甲", (self.c, self.a)), ("乙", (self.d, self.b))):
            for number, song in enumerate(songs, 1):
                self.lib.edit(song, {"album": album, "discNumber": 1, "trackNumber": number})
        return {"album": "甲"}

    def test_play_album_restarts_clicked_song_and_reselects_only_the_temporary_copy(self):
        p, opts = self.player, self.album_scope()
        p.start({}, self.a)
        p.change_queue("appendMany", [self.a, self.b])
        p.change_queue("jump", 4)
        self.clock.seek(0.6)
        p.command("pause")
        before = p.queue[:]
        p.play_album(opts, self.a)
        self.assertEqual((p.queue, p.index), (before[:5] + [self.a, self.c] + before[5:], 5))
        self.assertTrue(p.status()["playing"])
        self.assertEqual(p.status()["position"], 0)
        p.play_album(opts, self.c)
        self.assertEqual((p.queue, p.index), (before[:5] + [self.c, self.a] + before[5:], 5))
        loads = self.clock.loads
        for song in (self.a, self.b):
            self.assertEqual(self.clock.upcoming, self.lib.get(song)["path"])
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], song)
        self.assertEqual((p.queue, p.index, self.clock.loads), (before, 5, loads))

    def test_play_album_respects_disc_order_and_restores_shuffle_and_repeat_one_on_reopen(self):
        p, opts = self.player, self.album_scope()
        p.start({}, self.b)
        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            p.update({"shuffle": True, "repeat": "one"})
            before = p.queue[:]
            p.play_album(opts)
        self.assertEqual((p.queue, p.index), (before[:1] + [self.c, self.a] + before[1:], 1))
        p = self.reopen()
        p.command("play")
        for song in (self.a, before[1], before[1]):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], song)
        self.assertEqual((p.queue, p.index, p.base), (before, 1, self.ids))
        self.assertEqual((p.settings["shuffle"], p.settings["repeat"]), (True, "one"))

    def test_nested_albums_resume_same_named_artist_and_keep_deferred_album(self):
        p, album, artist = self.player, self.album_scope(), self.artist_scope()
        p.start({}, self.a)
        p.insert_album([self.d, self.c])
        pending = p.queue[:]
        p.play_artist(artist)
        artist_queue = p.queue[:]
        p.play_album(album)
        outer = artist_queue[:2] + [self.c, self.a] + artist_queue[2:]
        self.assertEqual((p.queue, p.index), (outer, 2))
        p.play_album({"album": "乙"})
        self.assertEqual((p.queue, p.index), (outer[:3] + [self.d, self.b] + outer[3:], 3))
        p = self.reopen()
        p.command("play")
        for queue, index, songs in (
            (outer, 3, (self.b, self.a)),
            (artist_queue, 2, (self.c,)),
            (pending, 1, (self.d, self.d)),
            (self.ids, 1, (self.c, self.b)),
        ):
            for song in songs:
                self.clock.splice()
                p._tick()
                self.assertEqual(p.cur["id"], song)
            self.assertEqual((p.queue, p.index), (queue, index))

    def test_play_album_after_gapless_transition_at_end_and_from_empty_queue(self):
        p, opts = self.player, self.album_scope()
        p.start({}, self.c)
        p.update({"repeat": "off"})
        self.clock.splice(0.01)
        p.play_album(opts)
        self.assertEqual((p.queue, p.index), (self.ids + [self.c, self.a], 4))
        self.clock.splice()
        p._tick()
        self.assertIsNone(self.clock.upcoming)
        self.clock.end(1.0)
        p._tick()
        self.assertEqual((p.queue, p.index), (self.ids, 3))
        self.assertFalse(p.status()["playing"])
        p.change_queue("clear")
        p.play_album(opts, self.a)
        self.assertEqual((p.queue, p.index), ([self.a, self.c], 0))
        self.assertFalse(any(p.is_interlude(i) for i in range(2)))
        self.assertTrue(p.status()["playing"])

    def test_album_splices_in_order_then_restores_shuffled_queue(self):
        p = self.player
        p.start({}, self.b)
        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            p.update(dict(shuffle=True))
        self.clock.seek(0.35)
        before, loads = p.queue[:], self.clock.loads
        album = [self.b, self.c, self.b]
        p.insert_album(album, p.queue_version)
        version = p.queue_version
        self.assertEqual(p.queue, before[:1] + album + before[1:])
        self.assertEqual(p.index, 0)
        self.assertAlmostEqual(p.status()["position"], 0.35)
        self.assertTrue(p.status()["playing"])
        for i, track in enumerate(album + [before[1]]):
            self.assertEqual(self.clock.upcoming, self.lib.get(track)["path"])
            self.clock.splice(0.01)
            p._tick()
            self.assertEqual(p.cur["id"], track)
            self.assertEqual(p.is_interlude(p.index), i < len(album))
        self.assertEqual((p.queue, p.index, p.base), (before, 1, self.ids))
        self.assertGreater(p.queue_version, version)
        self.assertTrue(p.settings["shuffle"])
        self.assertEqual(self.clock.loads, loads)

    def test_album_restore_and_shuffle_toggle_keep_duplicate_slot(self):
        p = self.player
        p.start({}, self.b)
        p.command("pause")
        p.insert_album([self.b, self.c])
        self.assertFalse(p.status()["playing"])
        p.command("next")
        p.update(dict(shuffle=True))
        p.command("seek", 0.5)
        p = self.reopen()
        self.assertTrue(p.is_interlude(p.index))
        self.assertAlmostEqual(p.status()["position"], 0.5)
        p.update(dict(shuffle=False))
        self.assertEqual(p.index, 2)
        p.command("next")
        self.assertTrue(p.is_interlude(p.index))
        p.command("next")
        self.assertEqual((p.queue, p.index), (self.ids, 2))
        self.assertFalse(p.is_interlude(p.index))

    def test_album_ends_respect_repeat_one_off_and_empty_queue(self):
        p = self.player
        p.start({}, self.b)
        p.update(dict(repeat="one"))
        p.insert_album([self.c, self.a])
        for track in (self.c, self.a, self.b, self.b):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], track)
        self.assertEqual(p.queue, self.ids)
        p.update(dict(repeat="off"))
        p.change_queue("jump", 3)
        p.insert_album([self.a])
        self.clock.splice()
        p._tick()
        self.assertIsNone(self.clock.upcoming)
        self.clock.end(1.0)
        p._tick()
        self.assertEqual((p.queue, p.index), (self.ids, 3))
        self.assertFalse(p.status()["playing"])
        p.change_queue("clear")
        p.insert_album([self.c, self.b])
        self.assertEqual((p.queue, p.index), ([self.c, self.b], 0))
        self.assertFalse(p.is_interlude(p.index))
        self.assertTrue(p.status()["playing"])

    def test_removing_remainder_of_album_also_discards_played_prefix(self):
        p = self.player
        p.start({}, self.b)
        p.insert_album([self.b, self.b, self.c])
        p.command("next")
        p.command("next")
        p.change_queue("removeMany", [3, 4], p.queue_version)
        self.assertEqual((p.queue, p.index), (self.ids, 2))
        self.assertTrue(p.status()["playing"])
        self.assertEqual(self.clock.upcoming, self.lib.get(self.d)["path"])

    def test_shuffle_removes_only_selected_occurrence_even_across_restart(self):
        p = self.player
        p.start({}, self.b)
        p.change_queue("appendMany", [self.b, self.c])
        p.change_queue("jump", 4)
        with patch("resonance.player.random.shuffle", lambda items: items.reverse()):
            p.update(dict(shuffle=True))
        self.assertEqual(p.queue, [self.b, self.c, self.d, self.c, self.b, self.a])
        p.change_queue("removeMany", [3, 4], p.queue_version)
        p = self.reopen()
        p.update(dict(shuffle=False))
        self.assertEqual((p.queue, p.index), ([self.a, self.d, self.b, self.c], 2))

    def test_queue_finished_only_on_natural_exhaustion(self):
        p = self.player
        p.update({"repeat": "off"})
        p.start({}, self.c)
        self.clock.end(4.0)
        self.assertFalse(p.status()["queueFinished"])
        p._tick()
        self.assertEqual(p.cur["id"], self.d)
        self.assertFalse(p.status()["queueFinished"])
        p.command("seek", .04)
        self.clock.end(.04)
        p._tick()
        self.assertFalse(p.status()["queueFinished"])
        p.command("play")
        self.clock.end(.04)
        p._tick()
        self.assertTrue(p.status()["queueFinished"])
        p.command("seek", .01)
        self.assertFalse(p.status()["queueFinished"])
        p.command("play")
        p.update({"repeat": "all"})
        self.clock.end(.04)
        p._tick()
        self.assertFalse(p.status()["queueFinished"])

    def test_repeat_modes_and_automatic_advance(self):
        p = self.player
        p.start({}, self.d)
        loads = self.clock.loads
        self.clock.splice(0.02)
        p._tick()
        self.assertEqual(p.cur["id"], self.a)
        self.assertEqual(self.clock.loads, loads)
        p.update(dict(repeat="one"))
        self.clock.splice(0.03)
        p._tick()
        self.assertEqual(p.index, 0)
        self.assertEqual(self.clock.loads, loads)
        p.command("next")
        self.assertEqual(p.cur["id"], self.b)
        p.update(dict(repeat="off"))
        self.clock.end(2.0)
        p._tick()
        self.assertEqual(p.cur["id"], self.c)
        p.command("next")
        self.assertIsNone(self.clock.upcoming)
        self.clock.end(0.04)
        p._tick()
        p._tick()
        self.assertTrue(p.status()["ended"])
        self.assertEqual(p.cur["id"], self.d)
        p.command("play")
        self.assertTrue(p.status()["playing"])
        self.assertEqual(p.status()["position"], 0)

    def test_splice_immediately_followed_by_queue_edit(self):
        p = self.player
        p.command("play")
        self.clock.splice(0.01)
        p.change_queue("insert", self.d)
        self.assertEqual(p.cur["id"], self.b)
        self.assertEqual(p.queue, [self.a, self.b, self.d, self.c, self.d])
        self.assertEqual(self.clock.upcoming, self.lib.get(self.d)["path"])
        self.assertEqual(p.status()["path"], p.status()["track"]["path"])

    def test_edit_clear_and_restore_empty(self):
        p = self.player
        p.change_queue("jump", 2)
        p.change_queue("remove", 0)
        self.assertEqual((p.index, p.cur["id"]), (1, self.c))
        p.command("pause")
        p.change_queue("remove", 1)
        self.assertFalse(p.status()["playing"])
        self.assertEqual(p.cur["id"], self.d)
        p.change_queue("clear")
        p.command("pause")
        self.assertEqual(p.status()["count"], 0)
        p = self.reopen()
        self.assertEqual(p.queue, [])
        p.change_queue("append", self.c)
        self.assertEqual(p.cur["id"], self.c)
        self.assertFalse(p.status()["playing"])
        p.change_queue("remove", 0)
        self.assertIsNone(p.status()["track"])
        with self.assertRaises(ValueError):
            p.change_queue("append", 999)

    def test_resume_bookmarks_and_disabled_resume(self):
        p = self.player
        p.start({}, self.b, randomize=True)
        p.command("pause")
        p.command("seek", 0.74)
        p.notes["test"] = [0.3]
        order = p.queue[:]
        p = self.reopen()
        self.assertEqual(p.queue, order)
        self.assertEqual(p.base, self.ids)
        self.assertEqual(p.notes, {"test": [0.3]})
        self.assertAlmostEqual(p.status()["position"], 0.74)
        self.assertFalse(p.status()["playing"])
        p.update(dict(resume=False))
        self.assertEqual(self.reopen().status()["position"], 0.0)
        self.assertEqual(self.lib.stats()["listened"], 0.0)

    def test_play_time_excludes_seeks_and_counts_once_per_play(self):
        p = self.player
        p.start({}, self.b)
        self.clock.state["position"] = 0.45
        p.command("pause")
        p.command("seek", 1.95)
        p._tick()
        self.assertAlmostEqual(self.lib.stats()["listened"], 0.45)
        p.command("seek", 0.1)
        p.command("play")
        self.clock.state["position"] = 0.76
        p.command("pause")
        self.assertEqual(self.lib.stats()["plays"], 1)
        p.command("play")
        self.clock.state["position"] = 1.0
        p.command("pause")
        self.assertAlmostEqual(self.lib.stats()["listened"], 1.35)
        self.assertEqual(self.lib.stats()["plays"], 1)
        p.start({}, self.d)
        self.clock.splice(0.015)
        p.command("pause")
        self.assertAlmostEqual(self.lib.stats()["listened"], 1.405)
        self.assertEqual(self.lib.stats()["plays"], 2)

    def test_ab_limits_exit_and_stop(self):
        p = self.player
        p.command("play")
        for invalid in [[-0.1, 0.4], [0.1, 0.3], [0.5, 1.1], [0.9, 0.5]]:
            with self.assertRaises(ValueError):
                p.command("loop", invalid)
        p.command("loop", [0.2, 0.5])
        self.assertIsNone(self.clock.upcoming)
        self.clock.state["position"] = 0.53
        p._tick()
        self.assertEqual(p.status()["position"], 0.2)
        p.command("seek", 0.3)
        self.assertTrue(p.loop)
        p.command("seek", 0.5)
        self.assertIsNone(p.loop)
        self.assertTrue(self.clock.upcoming)
        p.command("loop", [0.4, 1.0])
        self.clock.end(1.0)
        p._tick()
        self.assertEqual(p.status()["position"], 0.4)
        p.command("stop")
        self.assertFalse(p.status()["playing"])
        self.assertEqual(p.status()["position"], 0.0)
        self.assertIsNone(p.loop)

    def test_seek_keeps_play_request_separate_from_the_audio_clock(self):
        p = self.player
        p.start({}, self.c)
        for paused, at in ((False, 1.25), (True, 0.75)):
            if paused:
                p.command("pause")
            p.command("seek", at)
            self.clock.state.update(loading=True, playing=False)
            state = p.status()
            self.assertIs(state["playRequested"], not paused)
            self.assertFalse(state["playing"])
            self.assertEqual(state["position"], at)
            self.clock.state.update(loading=False, playing=not paused)
            self.assertIs(p.status()["playRequested"], not paused)

    def test_toggle_during_seek_updates_intent_before_loading_finishes(self):
        p = self.player
        p.start({}, self.c)
        p.command("seek", 1.5)
        self.clock.state.update(loading=True, playing=False)
        for paused in (True, False):
            p.command("toggle")
            self.assertIs(self.clock.paused, paused)
            state = p.status()
            self.assertIs(state["playRequested"], not paused)
            self.assertTrue(state["loading"])
            self.assertFalse(state["playing"])

    def test_device_wait_keeps_intent_until_user_pauses(self):
        p = self.player
        p.start({}, self.c)
        self.clock.state.update(error="等待输出", playing=False, outputWaiting=True)
        p._tick()
        self.assertTrue(p.status()["playRequested"])
        self.assertFalse(self.clock.paused)
        p.command("toggle")
        self.assertFalse(p.status()["playRequested"])
        self.assertTrue(self.clock.paused)

    def test_play_request_clears_on_end_error_stop_or_empty_queue(self):
        p = self.player
        p.start({}, self.b)
        self.clock.end(2)
        self.assertIs(p.status()["playRequested"], False)
        p.command("toggle")
        self.assertIs(p.status()["playRequested"], True)
        self.clock.state.update(error="模拟设备异常", playing=False)
        self.assertIs(p.status()["playRequested"], False)
        self.clock.state["error"] = ""
        self.assertIs(p.status()["playRequested"], False)
        p.command("play")
        p.command("stop")
        self.assertIs(p.status()["playRequested"], False)
        p.command("play")
        p.change_queue("clear")
        self.assertIs(p.status()["playRequested"], False)

    def test_loading_toggle_and_reconcile(self):
        p = self.player
        p.start({}, self.b)
        self.clock.state.update(loading=True, playing=False)
        p.command("toggle")
        self.assertTrue(self.clock.paused)
        self.lib.remove([self.a, self.b])
        p.reconcile()
        self.assertEqual(p.queue, [self.c, self.d])
        self.assertEqual(p.cur["id"], self.c)
        self.assertFalse(p.status()["playing"])
        p.command("play")
        p.sleep_at = time.monotonic() - 0.1
        p._tick()
        self.assertFalse(p.status()["playing"])
        self.assertEqual(p.status()["sleep"], 0)

    def test_invalid_session_is_recoverable(self):
        state = dict(queue=["stale"], index="invalid", notes=[], settings=dict(eq=[]))
        self.player.close()
        (self.root / "session.json").write_text(json.dumps(state), encoding="utf-8")
        self.player = Player(self.lib, self.root, media=False)
        self.assertEqual(self.player.queue, self.ids)
        self.assertEqual(self.player.notes, {})
        self.assertEqual(self.player.settings["eq"], [0] * 10)
        self.assertFalse(self.player.status()["playing"])

    def test_real_decoder_pause_seek_and_track_shorter_than_monitor_period(self):
        output = []

        class NullStream:
            active = False

            def __init__(self, session, device):
                self.session = session
                output.append(self)

            def start(self):
                self.active = True

            def stop(self):
                self.active = False

            close = stop

            def pump(self, n):
                timing = SimpleNamespace(currentTime=0, outputBufferDacTime=0)
                flags = SimpleNamespace(output_underflow=False)
                self.session.callback(np.empty((n, 2), dtype="f"), n, timing, flags)

        def wait_for(predicate):
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(0.005)
            self.fail("Audio worker did not reach expected state")

        device = dict(id=1, default=True, api="WASAPI", channels=2, sampleRate=48000, name="Silent")
        with (
            patch.object(audio, "_outputs", return_value=[device]),
            patch.object(audio, "_open_stream", NullStream),
        ):
            p = self.reopen(audio.Engine())
            p.start({}, self.d)
            p.command("pause")
            p.command("seek", 0.01)
            wait_for(lambda: not p.status()["loading"])
            self.assertFalse(p.status()["playing"])
            self.assertAlmostEqual(p.status()["position"], 0.01)
            p.command("play")
            wait_for(lambda: p.status()["playing"] and output[-1].active)
            output[-1].pump(1920)
            p._tick()
            self.assertEqual(p.index, 0)
            self.assertEqual(p.status()["track"]["path"], p.status()["path"])
            self.assertAlmostEqual(self.lib.get(self.d)["listened"], 0.03)
            self.assertEqual(self.lib.get(self.d)["plays"], 1)
            p.command("pause")
            self.assertAlmostEqual(p.status()["position"], 0.01)


if __name__ == "__main__":
    unittest.main()
