"""Offline queue prefetch through the real player, lyric sources and desktop bridge."""

import json
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.lyric_alignment import audio_features
from resonance.player import Player
from tests.test_player import Clock

_SCORE = "[00:01]甲乙\n[00:04]丙丁"


def estimates(lines, frames, duration, *, offset, active=None):
    return [[{"text": row["text"], "start": row["start"], "end": row["start"] + .3}] for row in lines]


class PrefetchTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        folder = self.home / "songs"
        folder.mkdir()
        for name in "abcdef":
            with wave.open(str(folder / f"{name}.wav"), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", ""))
                wav.writeframes(bytes(16000 * 8))
            (folder / f"{name}.lrc").write_text(_SCORE, encoding="utf-8")
        library = Library(str(self.home))
        library.scan([folder])
        self.enterContext(patch.object(Player, "_run", lambda p: None))
        self.clock = Clock()
        self.enterContext(patch("resonance.player.Engine", return_value=self.clock))
        self.network = self.enterContext(patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError))
        self.addCleanup(self.network.assert_not_called)
        self.align = self.enterContext(patch("resonance.lyric_words.align_words", side_effect=estimates))
        self.api = DesktopAPI(self.home, media=False)
        self.player = self.api._player
        self.addCleanup(self.player.close)
        self.warm = self.api._prefetch
        self.player.start({})
        self.a, self.b, self.c, self.d, self.e, self.f = self.player.queue
        self.paths = {i: Path(library.get(i)["path"]) for i in self.player.queue}

    def read(self, i):
        return self.api._call("lyrics", {"id": i})

    def run_steps(self, n=5):
        for _ in range(n):
            self.warm.step()

    def test_gpu_pressure_holds_only_uncached_work_and_resumes_while_minimized(self):
        self.api._placement = Mock()
        self.api._placement.status.return_value = {"minimized": True}
        call = self.api._call
        call("config", {"adaptiveGpu": False, "pauseVisuals": False, "deferAnalysis": True})
        self.api._gpu.status = Mock(return_value=False)
        key = self.read(self.a)["analysisKey"]
        cached = call("wave", {"id": self.a})
        self.assertTrue(cached)
        self.api._gpu.status.side_effect = bool
        self.assertTrue(self.api._window_state()["gpuBusy"])
        with (patch.object(self.api._timing, "analyze", side_effect=AssertionError),
              patch("resonance.waveform._overview", side_effect=AssertionError)):
            self.run_steps()
            doc = self.read(self.a)
            self.assertTrue(doc["synced"] and doc["lines"])
            self.assertNotIn("analysisKey", doc)
            self.assertIsNone(call("lyricTiming", {"id": self.a, "action": "auto", "key": key}))
            self.assertEqual(call("wave", {"id": self.a}), cached)
            self.assertEqual(call("status", {})["analysisRevision"], 0)
        self.api._gpu.status.side_effect = None
        self.assertEqual(call("status", {})["analysisRevision"], 1)
        self.assertEqual(call("status", {})["analysisRevision"], 1)
        self.assertEqual(self.read(self.a)["analysisKey"], key)
        self.run_steps()
        self.assertEqual(self.align.call_count, 3)

    def test_pressure_cancels_an_active_prefetch_and_can_be_overridden(self):
        self.api._placement = Mock()
        self.api._placement.status.return_value = {"foreground": True}
        self.api._gpu.status = Mock(return_value=False)

        def interrupt(track_id, note, options, active):
            self.assertTrue(active())
            self.api._gpu.status.return_value = True
            self.assertFalse(active())

        with patch.object(self.warm, "_prepare", side_effect=interrupt) as work:
            self.run_steps()
            work.assert_called_once()
        self.assertFalse(self.warm._pending)
        self.api._call("config", {"deferAnalysis": False})
        self.run_steps()
        self.assertEqual(self.align.call_count, 3)
        with patch.object(self.player, "status", wraps=self.player.status) as status:
            self.api._status()
            status.assert_called_with(meters=False)
            self.api._call("config", {"pauseVisuals": False})
            self.api._status()
            status.assert_called_with(meters=True)

    def test_pressure_prevents_uncached_wave_and_suspends_foreground_worker(self):
        self.api._placement = Mock()
        self.api._placement.status.return_value = {"foreground": True}
        self.api._gpu.status = Mock(return_value=False)
        key = self.read(self.a)["analysisKey"]

        def interrupt(track, override, online, key, settings, active, **kwargs):
            self.assertTrue(active())
            self.api._gpu.status.return_value = True
            self.assertFalse(active())

        with patch.object(self.api._timing, "analyze", side_effect=interrupt) as work:
            self.api._call("lyricTiming", {"id": self.a, "action": "auto", "key": key})
            work.assert_called_once()
        with patch("resonance.waveform._overview", side_effect=AssertionError):
            self.assertEqual(self.api._call("wave", {"id": self.a}), [])
        self.api._call("config", {"deferAnalysis": False})
        self.assertEqual(self.api._status()["analysisRevision"], 1)
        self.assertEqual(self.read(self.a)["analysisKey"], key)

    def test_pure_listening_disables_expensive_work_without_overwriting_preferences(self):
        call = self.api._call
        prefs = {"motion": True, "spectrum": True, "onlineLyrics": True, "audioWordTiming": True,
                 "lyricGlow": 135, "ambientPulse": 75, "japaneseReading": "romaji", "englishTiming": False}
        call("config", prefs)
        self.warm.step()
        quiet = call("config", {"pureListening": True})
        self.assertFalse(quiet["motion"] or quiet["spectrum"] or quiet["audioWordTiming"] or quiet["onlineLyrics"])
        self.assertEqual(quiet["progressStyle"], "line")
        self.assertFalse(call("miniStatus", {})["motion"])
        self.assertFalse(call("init", {})["settings"]["motion"])
        self.run_steps()
        self.align.assert_not_called()
        with (patch.object(self.api._timing, "analyze", side_effect=AssertionError),
              patch.object(self.api._online, "lookup", side_effect=AssertionError),
              patch.object(self.api._cloud, "apply", side_effect=AssertionError),
              patch("resonance.api.waveform_with_bpm", side_effect=AssertionError)):
            doc = self.read(self.a)
            self.assertTrue(doc["synced"] and doc["lines"])
            self.assertNotIn("analysisKey", doc)
            self.assertIsNone(call("lyricTiming", {"id": self.a, "action": "auto"}))
            self.assertEqual(call("onlineLyrics", {"id": self.a})["status"], "disabled")
            self.assertIsNone(call("translateLyrics", {"id": self.a, "key": doc["timingKey"]}))
            self.assertEqual(call("wave", {"id": self.a}), [])
        with self.assertRaises(ValueError):
            call("config", {"motion": False})
        call("config", {"volume": .3})
        self.player.close()
        other = DesktopAPI(self.home, media=False)
        self.addCleanup(other._player.close)
        self.assertTrue(other._call("init", {})["settings"]["pureListening"])
        restored = other._call("config", {"pureListening": False})
        self.assertEqual({k: restored[k] for k in prefs}, prefs)
        self.assertEqual(restored["volume"], .3)

    def test_entering_pure_mode_drops_pending_work_even_during_decode(self):
        calls = []

        def interrupt(track_id, note, options, active):
            calls.append(track_id)
            if track_id == self.b:
                self.assertTrue(active())
                self.api._call("config", {"pureListening": True})
                self.assertFalse(active())

        with patch.object(self.warm, "_prepare", side_effect=interrupt):
            self.run_steps(7)
        self.assertEqual(calls, [self.b])
        self.assertFalse(self.warm._pending)
        self.api._call("config", {"pureListening": False})
        self.run_steps(6)
        self.assertEqual(self.align.call_count, 3)

    def test_quiet_three_track_window_slides_without_redecoding(self):
        self.warm.step()
        self.align.assert_not_called()
        self.run_steps(8)
        self.assertIsNone(self.api._lyric_job)
        self.assertFalse(self.player.notes)
        self.assertEqual(self.api._lyric_revision, 0)
        self.assertEqual(self.align.call_count, 3)
        self.assertIn("analysisKey", self.read(self.a))
        self.assertIn("analysisKey", self.read(self.e))
        self.clock.splice()
        self.player.status()
        for i in (self.b, self.c, self.d):
            doc = self.read(i)
            self.assertNotIn("analysisKey", doc)
            self.assertTrue(doc["lines"][0]["estimatedWords"])
        self.run_steps()
        self.assertEqual(self.align.call_count, 4)
        self.assertNotIn("analysisKey", self.read(self.e))
        self.assertIn("analysisKey", self.read(self.f))

    def test_pause_skip_and_queue_change_retarget_before_work(self):
        self.warm.step()
        self.player.command("next")
        self.warm.step()
        self.player.command("pause")
        self.run_steps()
        self.align.assert_not_called()
        self.player.command("play")
        self.warm.step()
        self.player.insert_album([self.f])
        self.warm.step()
        self.align.assert_not_called()
        self.warm.step()
        self.assertNotIn("analysisKey", self.read(self.f))
        self.assertIn("analysisKey", self.read(self.c))
        self.player.dead.set()
        self.run_steps()
        self.align.assert_called_once()

    def test_manual_offset_preferences_and_model_installation(self):
        self.player.notes[str(self.b)] = {"offset": .5}
        self.player.update({"audioWordTiming": False})
        self.run_steps()
        self.align.assert_not_called()
        self.player.update({"audioWordTiming": True})
        self.run_steps(2)
        self.assertEqual(self.align.call_args.kwargs["offset"], .5)
        self.assertNotIn("analysisKey", self.read(self.b))
        self.api._timing.pack.revision += 1
        with patch.object(self.api._timing.pack, "status", return_value={"installed": True}), \
                patch.object(self.api._timing, "_recognize", return_value=(None, {})) as model, \
                patch("resonance.lyric_timing.is_mandarin", return_value=True):
            self.run_steps(2)
            model.assert_called_once()

    def test_japanese_pack_and_switch_invalidate_quiet_work_and_mini(self):
        self.check_pack_invalidation("japanese", self.api._timing.japanese_pack)

    def test_english_pack_and_switch_invalidate_quiet_work_and_mini(self):
        self.check_pack_invalidation("english", self.api._timing.english_pack)

    def check_pack_invalidation(self, language, pack):
        op, switch = language + "Pack", language + "Timing"

        def mini():
            return self.api._call("miniStatus", {})["lyricRevision"]

        first = mini()
        with patch.object(pack, "install", return_value={"busy": True}) as install, \
                patch.object(pack, "status", return_value={"installed": False}):
            self.assertFalse(self.api._call(op, {})["installed"])
            install.assert_not_called()
            self.assertTrue(self.api._call(op, {"action": "install"})["busy"])
            install.assert_called_once_with()
        snapshots = []

        def prepare(track_id, note, options, active):
            self.assertTrue(active())
            snapshots.append((track_id, options[switch], options["mandarinTiming"]))
            if len(snapshots) == 1:
                pack.revision += 1
                self.assertFalse(active())
            elif len(snapshots) == 2:
                self.api._call("config", {switch: False})
                self.assertFalse(active())

        with patch.object(self.warm, "_prepare", side_effect=prepare):
            self.run_steps(2)
            second = mini()
            self.assertGreater(second, first)
            self.run_steps(4)
            self.assertGreater(mini(), second)
        self.assertEqual(snapshots, [(self.b, True, True), (self.b, True, True), (self.b, False, True)])

    def test_mixed_foreground_progress_and_cancellation(self):
        def analyze(track, override, online, key, options, active, *, progress):
            self.assertTrue(options["japaneseTiming"])
            self.assertTrue(active())
            self.assertTrue(options["englishTiming"])
            for phase in ("japanese:42", "english:65"):
                progress(phase)
                self.assertEqual(self.api._call("status", {})["lyricJob"],
                                 {"id": self.a, "key": key, "phase": phase})
            self.api._call("config", {"englishTiming": False})
            self.assertFalse(active())

        with patch.object(self.api._timing, "analyze", side_effect=analyze) as run:
            self.assertIsNone(self.api._call("lyricTiming", {"id": self.a, "action": "auto", "key": "ja-en"}))
            run.assert_called_once()
        self.assertIsNone(self.api._lyric_job)

    def test_missing_score_uses_only_enabled_automatic_lookup(self):
        self.paths[self.b].with_suffix(".lrc").unlink()
        self.player.update({"onlineLyrics": False})
        self.run_steps(2)
        self.align.assert_not_called()

        def lookup(track, *, background, active):
            self.assertTrue(active() and background)
            path = self.api._online._file(track)
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps({"text": _SCORE, "source": "LRCLIB"}), encoding="utf-8")
            return {"lyrics": self.api._online.cached(track)}

        with patch.object(self.api._online, "lookup", side_effect=lookup) as search:
            self.player.update({"onlineLyrics": True})
            self.run_steps()
            search.assert_called_once()
            self.assertNotIn("analysisKey", self.read(self.b))

    def test_cancel_mid_decode_and_retry_on_resume(self):
        def interrupt(*args, active):
            self.assertTrue(active())
            self.player.command("pause")
            self.assertFalse(active())
            self.player.command("play")
            self.assertFalse(active())
            raise ValueError("interrupted")

        with patch("resonance.lyric_alignment.audio_features", side_effect=interrupt):
            self.run_steps(2)
        self.assertIn("analysisKey", self.read(self.b))
        self.assertFalse(self.api._timing.results)
        self.run_steps(2)
        self.assertNotIn("analysisKey", self.read(self.b))
        with self.assertRaisesRegex(ValueError, "取消"):
            audio_features(str(self.paths[self.b]), 8, active=lambda: False)

    def test_editor_preempts_but_playback_reuses_running_job(self):
        self.warm.step()
        with self.warm.foreground():
            self.run_steps()
            self.align.assert_not_called()
        entered, requested = Event(), Event()

        def decode(*args, active):
            entered.set()
            self.assertTrue(requested.wait(4))
            self.assertTrue(active())
            return audio_features(*args, active=active)

        original = self.api._timing.analyze

        def incoming(*args, **kwargs):
            if "progress" in kwargs:
                requested.set()
            return original(*args, **kwargs)

        with patch.object(self.api._timing, "analyze", side_effect=incoming), \
                patch("resonance.lyric_alignment.audio_features", side_effect=decode) as features, \
                ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.warm.step)
            self.assertTrue(entered.wait(4))
            self.assertIsNone(self.api._lyric_job)
            self.player.command("next")
            first = self.read(self.b)
            self.assertTrue(first["prefetching"])
            params = {"action": "auto", "id": self.b, "key": first["analysisKey"]}
            result = self.api._call("lyricTiming", params)
            job.result(timeout=4)
            features.assert_called_once()
            self.align.assert_called_once()
            self.assertNotIn("analysisKey", result)
            self.assertNotIn("prefetching", result)
            self.assertTrue(result["lines"][0]["estimatedWords"])

    def test_priority_cancellation_cannot_publish_partial_results(self):
        def interrupt(*args, active):
            with self.warm.foreground("another track"):
                self.assertFalse(active())
            raise ValueError("interrupted")

        with patch("resonance.lyric_alignment.audio_features", side_effect=interrupt):
            self.run_steps(2)
        self.assertIn("analysisKey", self.read(self.b))
        self.run_steps(2)
        self.assertNotIn("analysisKey", self.read(self.b))
