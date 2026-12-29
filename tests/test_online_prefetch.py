"""No network or audio. Simulate the foreground taking over the next song."""

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from resonance.online_lyrics import OnlineLyrics, _Limited


def song(key=42):
    return {"id": key, "trackName": "Prefetch test", "artistName": "Test artist",
            "duration": 91, "syncedLyrics": "[00:01]test one\n[00:03]test two"}


class OnlinePrefetchTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.service = OnlineLyrics(self.home)
        self.track = {"id": 7, "title": "Prefetch test", "artist": "Test artist", "duration": 91,
                      "path": r"C:\private\never-send-this.flac"}
        self.enterContext(patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError))
        self.search = self.enterContext(patch("resonance.online_lyrics._search", return_value=[song()]))
        self.other = self.enterContext(patch("resonance.online_lyrics._netease_search", return_value=[]))

    def test_warms_disk_without_touching_choices_and_reuses_it_on_reopen(self):
        result = self.service.lookup(self.track, background=True)
        self.assertEqual(result["status"], "matched")
        self.assertFalse(result["lyrics"]["manualChoice"])
        self.assertEqual(self.service._recent, {})
        self.assertEqual(OnlineLyrics(self.home).lookup(self.track)["lyrics"], result["lyrics"])
        self.search.assert_called_once_with("Prefetch test", "Test artist")

    def test_background_ignores_manual_requests_and_keeps_existing_choices(self):
        self.service.lookup(self.track, background=True, active=lambda: False)
        self.service.lookup(self.track, background=True, refresh=True)
        self.service.lookup(self.track, background=True, choice=42)
        self.service.lookup(dict(self.track, title=self.track["path"]), background=True)
        self.search.assert_not_called()
        self.service.lookup(self.track, refresh=True)
        self.service.lookup(self.track, background=True)
        self.assertIsNone(self.service.cached(self.track))
        chosen = self.service.lookup(self.track, choice=42)["lyrics"]
        self.assertTrue(chosen["manualChoice"])
        self.assertEqual(self.service.lookup(self.track, background=True)["lyrics"], chosen)
        self.search.assert_called_once()

    def test_blocked_prefetch_is_deduplicated_and_yields_to_manual_search(self):
        started, release = threading.Event(), threading.Event()

        def delayed(*_):
            if not started.is_set():
                started.set()
                self.assertTrue(release.wait(3))
                return [song(17)]
            return [song(99)]

        self.search.side_effect = delayed
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.service.lookup, self.track, background=True)
            try:
                self.assertTrue(started.wait(3))
                self.assertFalse(self.service._pending)
                self.assertEqual(self.service.lookup(self.track, background=True)["status"], "busy")
                self.assertEqual(self.service.lookup(self.track, refresh=True)["status"], "choices")
            finally:
                release.set()
            self.assertEqual(job.result()["status"], "unavailable")
        self.assertIsNone(self.service.cached(self.track))
        self.assertTrue(self.service.lookup(self.track, choice=99)["lyrics"]["manualChoice"])
        self.assertEqual(self.search.call_count, 2)

    def test_other_window_wins_even_at_publish_time(self):
        other = OnlineLyrics(self.home)
        self.search.return_value = [song(25)]
        other.lookup(self.track, refresh=True)
        self.search.return_value = [song(42)]
        publish = self.service._match

        def intervene(*args, **kwargs):
            other.lookup(self.track, choice=25)
            return publish(*args, **kwargs)

        with patch.object(self.service, "_match", side_effect=intervene):
            self.service.lookup(self.track, background=True)
        saved = self.service.cached(self.track)
        self.assertTrue(saved["manualChoice"])
        self.assertEqual(saved["versionId"], 25)
        self.assertEqual(len(list(self.service.folder.iterdir())), 1)

    def test_cancelled_before_commit_is_silent_and_can_retry(self):
        stop = threading.Event()

        def change(*_):
            stop.set()
            return [song()]

        self.search.side_effect = change
        result = self.service.lookup(self.track, background=True, active=lambda: not stop.is_set())
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(self.service.cached(self.track))
        self.search.side_effect = None
        self.assertEqual(self.service.lookup(self.track, background=True)["status"], "matched")

    def test_approximate_audio_comparison_honors_cancellation_without_progress(self):
        self.search.return_value = [
            dict(song(), syncedLyrics="\n".join(f"[00:{i:02d}]cue {i}" for i in range(10))),
            song(22),
        ]
        stop = threading.Event()

        def cancel(path, duration, *, active):
            self.assertTrue(active())
            stop.set()
            self.assertFalse(active())
            raise ValueError("cancelled")

        with patch("resonance.lyric_alignment.audio_features", side_effect=cancel) as decode:
            result = self.service.lookup(self.track, background=True, active=lambda: not stop.is_set(),
                                         progress=lambda _: self.fail("Background work must stay silent"))
        decode.assert_called_once()
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(self.service.cached(self.track))

    def test_provider_limits_shared_but_background_misses_do_not_block_foreground(self):
        self.search.side_effect = _Limited(60)
        self.assertEqual(self.service.lookup(self.track, background=True)["status"], "limited")
        self.assertEqual(self.service.lookup(self.track)["status"], "limited")
        self.search.assert_called_once()
        self.search.side_effect = OSError
        with patch("resonance.online_lyrics.time.monotonic", return_value=1e12):
            self.assertEqual(self.service.lookup(self.track, background=True)["status"], "offline")
            self.search.side_effect = None
            self.assertEqual(self.service.lookup(self.track, background=True)["status"], "offline")
            self.assertEqual(self.service.lookup(self.track)["status"], "matched")
        self.assertEqual(self.search.call_count, 3)
