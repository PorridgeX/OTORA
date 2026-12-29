"""Exercise recovery and controlled gapless transitions without opening audio hardware."""

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from resonance import engine as audio
from resonance.library import Library
from resonance.player import Player
from tests import test_player as fixtures


class PlaybackRecovery(unittest.TestCase):
    setUp = fixtures.PlayerTests.setUp
    reopen = fixtures.PlayerTests.reopen

    def load_session(self, contents, *, engine=None):
        self.player.close()
        self.player.config.write_text(json.dumps(contents), encoding="utf-8")
        self.player = Player(self.lib, self.root, engine=engine or fixtures.Clock(), media=False)
        return self.player

    def test_temporary_read_failure_does_not_overwrite_queue_notes_or_opt_out(self):
        p = self.player
        p.notes[str(self.b)] = {"offset": .55, "file": "saved.lrc"}
        p.update({"artistPhotos": False, "onlineLyrics": False})
        p.change_queue("jump", 2)
        p.close()
        old = json.loads(p.config.read_text(encoding="utf-8"))
        with patch.object(Path, "read_text", side_effect=PermissionError("busy")):
            self.player = Player(self.lib, self.root, engine=fixtures.Clock(), media=False)
            self.assertFalse(self.player.settings["onlineLyrics"])
            self.assertFalse(self.player.settings["artistPhotos"])
        p = self.reopen()
        self.assertEqual(p.notes, old["notes"])
        self.assertEqual(p.index, 2)
        self.assertFalse(p.settings["onlineLyrics"])
        self.assertFalse(p.settings["artistPhotos"])

    def test_one_off_error_is_retried_before_starting(self):
        self.player.update({"volume": .21, "onlineLyrics": False})
        self.player.close()
        original = self.player.config.read_text(encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=[PermissionError("busy"), original]):
            self.player = Player(self.lib, self.root, engine=fixtures.Clock(), media=False)
        self.assertEqual(self.player.settings["volume"], .21)
        self.assertFalse(self.player.settings["onlineLyrics"])

    def test_invalid_json_is_preserved_for_recovery(self):
        self.player.close()
        data = b'{"notes":{"1":{"offset":0.123}},'
        path = self.player.config
        path.write_bytes(data)
        self.player = Player(self.lib, self.root, engine=fixtures.Clock(), media=False)
        self.player.close()
        self.assertTrue(any(p.read_bytes() == data for p in self.root.glob("session*")))

    def test_damaged_eq_does_not_reset_unrelated_settings(self):
        with patch.object(audio.Engine, "_loop", lambda _: None):
            p = self.load_session({"settings": dict(eq=[], volume=.2, preamp=-1, onlineLyrics=False,
                                                    artistPhotos=False, fadeInMs=620)}, engine=audio.Engine())
        self.assertEqual(p.settings["eq"], [0] * 10)
        self.assertEqual(p.settings["volume"], .2)
        self.assertEqual(p.settings["preamp"], -1)
        self.assertEqual(p.settings["fadeInMs"], 620)
        self.assertFalse(p.settings["onlineLyrics"])
        self.assertFalse(p.settings["artistPhotos"])

    def test_pure_listening_persists_separately_from_user_preferences(self):
        self.assertFalse(self.player.settings["pureListening"])
        self.player.update({"pureListening": True})
        p = self.reopen()
        self.assertTrue(p.settings["pureListening"])
        self.assertTrue(p.settings["motion"])
        self.assertTrue(p.settings["audioWordTiming"])
        with self.assertRaises(ValueError):
            p.update({"pureListening": 1})
        p = self.load_session({"settings": {"pureListening": "false", "onlineLyrics": False}})
        self.assertFalse(p.settings["pureListening"])
        self.assertFalse(p.settings["onlineLyrics"])

    def test_audio_commands_skip_fft_outside_display_reads(self):
        with (
            patch.object(self.clock, "transport_status", create=True, wraps=self.clock.status),
            patch.object(self.clock, "status", wraps=self.clock.status) as display,
        ):
            self.player.update({"pureListening": True})
            self.player.command("play")
            self.player.command("seek", .1)
            self.player.command("pause")
            display.assert_not_called()

    def test_clear_survives_refresh_and_reopen(self):
        self.player.change_queue("clear")
        self.player.reconcile()
        self.assertEqual(self.player.queue, [])
        self.reopen().reconcile()
        self.assertEqual(self.player.queue, [])

    def test_keyed_album_replaces_only_the_legacy_interlude_after_reopen(self):
        for song in (self.a, self.b):
            self.lib.edit(song, {"album": "同名", "albumArtist": "甲"})
        p = self.load_session(dict(queue=[self.a, self.a, self.b, self.a, self.b],
                                   index=2, interlude=[1, 2], albumRuns={"同名": [1, 2]},
                                   settings={"shuffle": True}, naturalOrder=[3, 0, 1, 2, 4]))
        options = dict(album="同名", releaseKey=self.lib.get(self.a)["releaseKey"])
        p.play_album(options, self.b)
        self.assertEqual((p.queue, p.index), ([self.a, self.b, self.a, self.a, self.b], 1))
        self.assertEqual(p.base, [self.a, self.a, self.b, self.a, self.b])
        p = self.reopen()
        p.play_album(options, self.a)
        self.assertEqual(p.queue, [self.a, self.a, self.b, self.a, self.b])

    def test_keyed_album_preserves_ambiguous_legacy_run_across_two_releases(self):
        for song in self.ids:
            self.lib.edit(song, {"album": "同名", "albumArtist": "甲" if song in self.ids[:2] else "乙"})
        p = self.load_session(dict(queue=[self.d, self.a, self.c, self.b], index=1,
                                   interlude=[1, 2], albumRuns={"同名": [1, 2]}))
        p.play_album(dict(album="同名", releaseKey=self.lib.get(self.a)["releaseKey"]))
        self.assertEqual(p.queue, [self.d, self.a, self.a, self.b, self.c, self.b])

    def test_legacy_album_as_regular_queue_rotates_without_duplicate_insertion(self):
        for song in (self.a, self.b):
            self.lib.edit(song, {"album": "同名", "albumArtist": "甲"})
        p = self.load_session(dict(queue=[self.a, self.b], index=0, albumRuns={"同名": [0, 1]}))
        p.play_album(dict(album="同名", releaseKey=self.lib.get(self.a)["releaseKey"]), self.b)
        self.assertEqual((p.queue, p.index), ([self.b, self.a], 0))

    def test_initial_scan_after_restart_still_populates_queue(self):
        self.player.close()
        self.lib = Library(self.root / "fresh")
        self.player = Player(self.lib, self.root / "fresh", engine=fixtures.Clock(), media=False)
        self.player.close()
        self.player = Player(self.lib, self.root / "fresh", engine=fixtures.Clock(), media=False)
        self.lib.scan([self.root / "tracks"])
        self.player.reconcile()
        self.assertEqual(self.player.queue, self.lib.query_ids())
        self.assertEqual(self.player.index, 0)

    def test_first_import_from_legacy_empty_library(self):
        self.lib.remove(self.ids)
        p = self.load_session({"queue": [], "index": -1})
        self.lib.scan([self.root / "tracks"])
        p.reconcile()
        self.assertEqual(p.queue, self.lib.query_ids())

    def test_explicitly_empty_queue_survives_remove_all_then_reimport(self):
        self.player.change_queue("clear")
        self.lib.remove(self.ids)
        self.reopen()
        self.lib.scan([self.root / "tracks"])
        self.player.reconcile()
        self.assertEqual(self.player.queue, [])

    def test_unavailable_current_preserves_remaining_order_and_shuffle_identity(self):
        self.lib.remove([self.b])
        p = self.load_session(dict(queue=[self.c, self.b, self.d, self.c], index=1, position=.12,
                                   settings={"shuffle": True}, naturalOrder=[3, 0, 1, 2]))
        self.assertEqual(p.queue, [self.c, self.d, self.c])
        self.assertEqual(p.base, [self.c, self.c, self.d])
        self.assertEqual((p.index, p.cur["id"], p.status()["position"]), (1, self.d, 0))
        self.assertFalse(p.status()["playing"])
        p.change_queue("jump", 2)
        p.update({"shuffle": False})
        self.assertEqual(p.index, 0)

    def start_splice(self):
        with patch.object(audio.Engine, "_loop", lambda _: None):
            p = self.reopen(audio.Engine())
        p.command("play")
        session = p.engine._session
        session.rate, session.channels = 48000, 2
        session.loading = False
        producer = audio._Producer(session)
        self.addCleanup(producer.close)
        next(producer.decoder)  # read stream metadata
        # The real decoder preloads a successor after the last frames of A.
        for _ in range(100):
            producer.fill()
            session.current.consumed = session.current.produced
            session.current.queue.clear()
            if session.current.following:
                break
        self.assertIsNotNone(session.current.following)
        return session

    def splice_during_edit(self, session, edit):
        get = self.lib.get
        original = session.current

        def finish_at_lookup(track):
            if session.current is original:
                session.callback(np.empty((256, 2), dtype=np.float32), 256,
                                 SimpleNamespace(outputBufferDacTime=0, currentTime=0),
                                 SimpleNamespace(output_underflow=False))
            return get(track)

        with patch.object(self.lib, "get", side_effect=finish_at_lookup):
            edit()
        self.assertIsNot(session.current, original)
        state = self.player.status()
        self.assertEqual(state["path"], state["track"]["path"])
        self.assertEqual(state["path"], self.player.engine.status()["path"])
        json.dumps(state)

    def test_splice_between_sync_and_prepare_keeps_insert_next(self):
        session = self.start_splice()
        p = self.player
        self.splice_during_edit(session, lambda: p.change_queue("insert", self.d))
        self.assertEqual(p.cur["id"], self.b)
        self.assertEqual(p.queue, [self.a, self.b, self.d, self.c, self.d])
        self.assertEqual(session.current.request[0], self.lib.get(self.d)["path"])
        self.assertAlmostEqual(self.lib.stats()["listened"], 1, places=2)

    def test_splice_and_insert_same_file_keep_distinct_occurrences(self):
        session = self.start_splice()
        p = self.player
        old = p._entries[1]
        self.splice_during_edit(session, lambda: p.change_queue("insert", self.b))
        self.assertIs(p._entries[p.index], old)
        self.assertEqual(p.queue[p.index + 1], self.b)

    def test_splice_during_publish_can_accept_new_copy_of_same_track(self):
        session = self.start_splice()
        p = self.player
        old = p._entries[1]
        publish = p.engine.prepare_slot
        original = session.current

        def commit_on_publish(*args):
            success = publish(*args)
            if session.current is original:
                session.callback(np.empty((256, 2), dtype=np.float32), 256,
                                 SimpleNamespace(outputBufferDacTime=0, currentTime=0),
                                 SimpleNamespace(output_underflow=False))
                return False
            return success

        with patch.object(p.engine, "prepare_slot", side_effect=commit_on_publish):
            p.change_queue("insert", self.b)
        self.assertEqual(p.index, 1)
        self.assertEqual(p.cur["id"], self.b)
        self.assertIs(p._entries[2], old)

    def test_splice_and_move_follow_actual_occurrence(self):
        session = self.start_splice()
        p = self.player
        move = {"indices": [1], "to": 3}
        self.splice_during_edit(session, lambda: p.change_queue("move", move, p.queue_version))
        self.assertEqual(p.queue, [self.a, self.c, self.b, self.d])
        self.assertEqual((p.index, p.cur["id"]), (2, self.b))
        self.assertEqual(session.current.request[0], self.lib.get(self.d)["path"])

    def test_splice_and_remove_do_not_keep_playing_removed_slot(self):
        session = self.start_splice()
        p = self.player
        self.splice_during_edit(session, lambda: p.change_queue("remove", 1))
        self.assertEqual(p.queue, [self.a, self.c, self.d])
        self.assertEqual((p.index, p.cur["id"]), (1, self.c))
        self.assertEqual(p.engine._session.current.request[0], self.lib.get(self.d)["path"])
