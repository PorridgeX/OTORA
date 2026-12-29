"""Explorer-to-player integration with a temporary index and a silent media clock."""

import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from resonance.api import DesktopAPI
from resonance.player import Player
from tests.test_player import Clock


class FilePlaybackTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Player, "_run", lambda p: None))
        self.clock = Clock()
        self.enterContext(patch("resonance.player.Engine", return_value=self.clock))
        self.enterContext(patch("resonance.player.migrate_device", return_value=None))
        self.configure = self.enterContext(patch("resonance.file_associations.configure_default_player"))
        self.api = DesktopAPI(self.home, media=False)
        self.player = self.api._player
        self.addCleanup(self.api._bili.close)
        self.addCleanup(self.player.close)

    def audio(self, name):
        path = self.home / f"{name}.wav"
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", ""))
            output.writeframes(bytes(16000))
        return str(path)

    def call(self, op, **params):
        response = self.api.invoke(op, params)
        self.assertNotIn("error", response)
        return response["data"]

    def open_files(self, *paths):
        self.api._open_files(list(paths))
        with self.api._gate:
            pass  # Wait for the real SQLite indexer and queue update.
        state = self.call("status")
        self.assertFalse(state["scan"]["busy"])
        self.assertTrue(state["playing"])
        self.assertEqual(state["track"]["path"], paths[0])
        self.assertEqual(self.clock.state["path"], paths[0])
        return state["track"]["id"]

    def test_first_launch_indexes_only_the_requested_song_and_plays_it(self):
        self.audio("同目录未选中的音频")
        song = self.audio("首次打开 ①")
        track_id = self.open_files(song)
        self.assertEqual(self.player.queue, [track_id])
        self.assertEqual(self.api._lib.query_ids(), [track_id])
        self.configure.assert_not_called()

    def test_requested_order_splices_into_queue_and_returns_to_next_original_track(self):
        self.api._lib.scan([self.audio("原曲一"), self.audio("原曲二")])
        self.player.start({})
        original = self.player.queue[:]
        self.assertEqual(len(original), 2)
        first, second = self.audio("Z 外部曲目"), self.audio("A 外部曲目")
        first_id = self.open_files(first, second)
        second_id = self.api._lib.id_for_path(Path(second))
        self.assertEqual(self.player.queue, [original[0], first_id, second_id, original[1]])
        self.assertEqual(self.clock.upcoming, second)
        for expected in (second_id, original[1]):
            self.clock.splice()
            state = self.call("status")
            self.assertEqual(state["track"]["id"], expected)
            self.assertTrue(state["playing"])
        self.assertEqual(self.player.queue, original)

    def test_reopening_current_file_does_not_duplicate_the_index_or_queue(self):
        song = self.audio("重复打开")
        track_id = self.open_files(song)
        self.player.command("pause")
        self.assertEqual(self.open_files(song), track_id)
        self.assertEqual(self.player.queue, [track_id])
        self.assertEqual(self.api._lib.query_ids(), [track_id])
        other = self.audio("临时插播")
        other_id = self.open_files(other)
        before = self.player.queue[:]
        self.assertEqual(self.open_files(other), other_id)
        self.assertEqual(self.player.queue, before)
        self.assertEqual(self.player.queue.count(other_id), 1)

    def test_failed_probe_skips_stale_entry_and_duplicate_paths(self):
        broken = self.audio("已损坏")
        self.api._lib.scan([broken])
        Path(broken).write_bytes(b"broken")
        valid = self.audio("可播放")
        self.api._open_files([broken, valid, valid])
        with self.api._gate:
            self.assertEqual(self.api._task["failed"], 1)
            self.assertEqual(self.clock.state["path"], valid)
            self.assertEqual(len(self.player.queue), 1)

    def test_standby_is_opt_in_and_only_short_circuits_when_hidden_or_minimized(self):
        for hidden, minimized, foreground in (
            (False, False, True), (False, False, False), (True, False, False), (False, True, False)
        ):
            mode = {"hidden": hidden, "minimized": minimized, "foreground": foreground}
            with self.subTest(**mode), patch.object(self.api, "_window_state", return_value=mode):
                self.assertIn("track", self.call("status"))
                with patch.object(self.player, "status", wraps=self.player.status) as read:
                    state = self.call("status", standby=True)
                    if hidden or minimized:
                        self.assertEqual(state, {"standby": True})
                        read.assert_not_called()
                    else:
                        self.assertIn("track", state)
                        read.assert_called_once()

    def test_hidden_main_window_tracks_lyrics_for_visible_mini_without_meters(self):
        track_id = self.open_files(self.audio("迷你条"))
        self.api._mini = Mock()
        self.api._mini.status.return_value = {"visible": True}
        with patch.object(self.api, "_window_state", return_value={"hidden": True}), \
                patch.object(self.player, "status", wraps=self.player.status) as read:
            current = self.call("status", standby=True, trackId=None, playing=True)
            self.assertEqual(current["track"]["id"], track_id)
            read.assert_called_once_with(meters=False)
            same = self.call("status", standby=True, trackId=track_id, playing=True)
            self.assertEqual(same, {"standby": True})
            self.player.command("pause")
            paused = self.call("status", standby=True, trackId=track_id, playing=True)
            self.assertFalse(paused["playing"])

    def test_default_player_action_is_explicit_and_calls_only_the_mocked_handler(self):
        self.call("init")
        self.configure.assert_not_called()
        self.call("defaultPlayer")
        self.configure.assert_called_once_with()


@unittest.skipUnless(sys.platform == "win32", "Windows entry point")
class ExplorerLaunchTests(unittest.TestCase):
    def setUp(self):
        import otoraw
        self.app = otoraw
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "带空格 song.MP3"
        self.path.touch()
        self.running = self.enterContext(patch.object(otoraw, "already_running", return_value=False))
        self.launch = self.enterContext(patch.object(otoraw, "launch"))
        self.send = self.enterContext(patch("resonance.file_handoff.send_files", return_value=True))
        self.enterContext(patch("ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID"))
        self.message = self.enterContext(patch("ctypes.windll.user32.MessageBoxW"))

    def test_open_with_or_dragged_file_autoplays_but_folder_still_imports(self):
        for args in (["--open", str(self.path)], [str(self.path)]):
            self.assertEqual(self.app.main(args), 0)
            self.launch.assert_called_once_with(open_files=[str(self.path)])
            self.launch.reset_mock()
        self.app.main([str(self.folder)])
        self.launch.assert_called_once_with(paths=[str(self.folder)])
        self.send.assert_not_called()

    def test_running_player_gets_the_request_instead_of_opening_another_window(self):
        self.running.return_value = True
        self.assertEqual(self.app.main(["--open", str(self.path)]), 0)
        self.send.assert_called_once_with([str(self.path)], self.app.TITLE)
        self.launch.assert_not_called()

    def test_association_never_falls_back_to_importing_a_folder_or_uri(self):
        for value in [str(self.folder), "https://example.com/test.mp3", "--check-release"]:
            self.assertEqual(self.app.main(["--open", value]), 1)
        self.assertEqual(self.message.call_count, 3)
        self.launch.assert_not_called()
        self.send.assert_not_called()
