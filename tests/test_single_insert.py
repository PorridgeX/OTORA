"""Single-result playback uses actual library filters and a silent transport."""

import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.player import Player
from tests.test_player import Clock


class SingleInsertTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.home / "music"
        self.folder.mkdir()
        for suffix in "abcdef":
            with wave.open(str(self.folder / f"sample{suffix}.wav"), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", ""))
                audio.writeframes(bytes(16000))
        self.lib = Library(self.home)
        self.lib.scan([self.folder])
        self.ids = self.lib.query_ids()
        self.a, self.b, self.c, self.d, self.e, self.f = self.ids
        self.enterContext(patch.object(Player, "_run", lambda p: None))
        self.clock = Clock()
        self.p = Player(self.lib, self.home, engine=self.clock, media=False)
        self.addCleanup(lambda: self.p.close())
        self.p.start({}, self.b)

    def scope(self, track):
        return {"search": self.lib.get(track)["title"]}

    def advance(self, track):
        self.assertEqual(self.clock.upcoming, self.lib.get(track)["path"])
        self.clock.splice(0.1)
        self.assertEqual(self.p.status()["track"]["id"], track)

    def test_search_plays_now_and_resumes_exact_occurrence_without_reloading(self):
        p = self.p
        p.change_queue("appendMany", [self.b, self.c])
        p.change_queue("jump", 6)
        original = p._entries[:]
        p.start(self.scope(self.e), self.e)
        self.assertTrue(p.status()["playing"])
        self.assertEqual((p.index, p.cur["id"]), (7, self.e))
        self.assertTrue(p.is_interlude(7))
        self.assertEqual(p.queue.count(self.e), 2)
        loads = self.clock.loads
        self.advance(self.c)
        self.assertEqual((p._entries, p.index, self.clock.loads), (original, 7, loads))

    def test_current_next_and_repeated_clicks_do_not_stack_duplicates(self):
        p = self.p
        self.clock.seek(0.6)
        p.start(self.scope(self.b))
        self.assertEqual((p.index, p.queue, p.status()["position"]), (1, self.ids, 0))
        for song in (self.e, self.e, self.f, self.a):
            p.start(self.scope(song))
            self.assertEqual((p.index, p.queue), (2, self.ids[:2] + [song] + self.ids[2:]))
        p.start(self.scope(self.c))
        self.assertEqual((p.index, p.queue), (2, self.ids))
        p.start(self.scope(self.d))
        self.assertEqual((p.index, p.queue), (3, self.ids))

    def test_preserves_shuffle_and_repeat_one_even_after_session_restore(self):
        p = self.p
        with patch("resonance.player.random.shuffle", lambda rows: rows.reverse()):
            p.update({"shuffle": True, "repeat": "one"})
        shuffled = p.queue[:]
        p.start(self.scope(self.c), ordered=True)
        self.assertTrue(p.status()["shuffle"])
        p.close()
        self.p = p = Player(self.lib, self.home, engine=self.clock, media=False)
        p.command("play")
        self.advance(shuffled[1])
        self.assertEqual((p.queue, p.index, p.base), (shuffled, 1, self.ids))
        self.advance(shuffled[1])
        self.assertEqual(p.settings["repeat"], "one")

    def test_single_inside_artist_inside_album_rejoins_each_original_run(self):
        p = self.p
        for i in (self.d, self.e):
            self.lib.edit(i, {"album": "双曲"})
        for i in (self.c, self.d):
            self.lib.edit(i, {"artist": "合唱"})
        p.start({}, self.a)
        p.play_album({"album": "双曲"}, self.d)
        album = p._entries[:]
        p.play_artist({"artist": "合唱"}, self.c)
        artist = p._entries[:]
        p.start(self.scope(self.f))
        self.advance(self.d)
        self.assertEqual(p._entries, artist)
        self.advance(self.e)
        self.assertEqual(p._entries, album)
        self.advance(self.b)
        self.assertEqual(p.queue, self.ids)

    def test_clicking_album_from_same_single_still_starts_the_album(self):
        for song in (self.d, self.e):
            self.lib.edit(song, {"album": "双曲"})
        self.p.start(self.scope(self.d))
        self.p.play_album({"album": "双曲"}, self.d)
        self.assertEqual(self.p.cur["id"], self.d)
        self.advance(self.e)
        self.advance(self.c)
        self.assertEqual(self.p.queue, self.ids)

    def test_only_playable_song_of_playlist_preserves_queue_even_on_random(self):
        opts = {"playlist": self.lib.create_playlist("两首", track_ids=[self.e, self.f])["id"]}
        Path(self.lib.get(self.f)["path"]).unlink()
        self.lib.scan([self.folder])
        self.p.reconcile()
        before = self.p.queue[:]
        self.assertEqual(len(self.lib.query_ids(opts)), 2)
        self.p.start(opts, randomize=True)
        self.assertFalse(self.p.status()["shuffle"])
        self.assertTrue(self.p.is_interlude(self.p.index))
        self.assertEqual(self.p.cur["id"], self.e)
        self.advance(self.c)
        self.assertEqual(self.p.queue, before)

    def test_empty_queue_and_end_of_queue_follow_repeat_policy(self):
        p = self.p
        p.start({}, self.f)
        p.start(self.scope(self.a))
        self.assertEqual((p.index, p.queue), (0, self.ids))
        p.update({"repeat": "off"})
        p.start({}, self.f)
        p.start(self.scope(self.d))
        self.assertIsNone(self.clock.upcoming)
        self.clock.end(1)
        p._tick()
        self.assertEqual((p.queue, p.index, p.status()["playing"]), (self.ids, 5, False))
        p.change_queue("clear")
        p.start(self.scope(self.e))
        self.assertEqual((p.queue, p.is_interlude(0), p.status()["playing"]), ([self.e], False, True))

    def test_stale_selection_and_no_result_leave_current_playback_alone(self):
        before = self.p.queue_version, self.clock.loads
        for scope, song in [(self.scope(self.d), self.f), ({"search": "无结果"}, None)]:
            with self.assertRaises(ValueError):
                self.p.start(scope, song, True)
        self.assertEqual((self.p.queue_version, self.clock.loads), before)
        self.assertFalse(self.p.status()["shuffle"])

    def test_single_replaces_online_preview_then_returns_to_local_queue(self):
        preview = self.lib.register_preview(self.home / "buffer.part", title="试听", artist="测试", duration=90)
        self.p.play_preview(preview)
        self.p.start(self.scope(self.e))
        self.assertNotIn(preview, self.p.queue)
        self.advance(self.c)
        self.assertEqual(self.p.queue, self.ids)

    def test_bridge_applies_ordered_only_to_multi_song_results(self):
        self.p.close()
        with patch("resonance.player.Engine", return_value=self.clock):
            api = DesktopAPI(self.home, media=False)
        self.p = api._player
        self.addCleanup(api._bili.close)
        self.assertTrue(api._call("start", {"opts": {}, "random": True, "id": self.b})["shuffle"])
        before = self.p.queue[:]
        song = before[-1]
        state = api._call("start", {"opts": self.scope(song), "ordered": True})
        self.assertTrue(state["shuffle"])
        self.assertEqual(state["track"]["id"], song)
        self.assertEqual(api._call("queue", {})["interludes"], [1])
        state = api._call("start", {"opts": {"limit": 1}, "ordered": True})
        self.assertFalse(state["shuffle"])
        self.assertEqual(self.p.queue, self.ids)
