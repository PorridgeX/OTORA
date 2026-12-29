"""Queue prediction for background lyric work, with no device or network."""

import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from resonance.player import Player
from tests.test_player import Clock


class LyricLookaheadTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lib = Mock()
        self.lib.query_ids.return_value = [1, 2, 3, 4, 5]
        self.lib.get.side_effect = lambda i: {
            "id": i, "path": str(i), "duration": 180, "missing": False, "gainDb": 0,
            "title": str(i), "artist": "", "album": "",
        }
        self.lib.get_many.side_effect = lambda ids: [self.lib.get(i) for i in ids]
        self.clock = Clock()
        with patch.object(Player, "_run", lambda p: None):
            self.p = Player(self.lib, folder.name, engine=self.clock, media=False)
        self.addCleanup(self.p.close)
        self.p.command("play")

    def test_follows_materialized_shuffle_without_touching_transport_or_library(self):
        p = self.p
        with patch("resonance.player.random.shuffle", lambda groups: groups.reverse()):
            p.update({"shuffle": True})
        before = p.queue[:], p.index, p.queue_version, p.prepared, self.clock.upcoming
        self.lib.reset_mock()
        with p.lock:
            self.assertEqual(p.upcoming_ids(), (5, 4, 3))
            self.assertEqual(p.upcoming_ids(1), (5,))
        self.assertFalse(self.lib.mock_calls)
        self.assertEqual((p.queue, p.index, p.queue_version, p.prepared, self.clock.upcoming), before)
        p.change_queue("move", {"indices": [4], "to": 1}, p.queue_version)
        self.assertEqual(p.upcoming_ids(), (2, 5, 4))

    def test_distinct_local_ids_and_at_most_one_cycle(self):
        p = self.p
        p.change_queue("clear")
        self.assertEqual(p.upcoming_ids(), ())
        p.change_queue("appendMany", [4, 2, 4, 4, 1, 1])
        p.change_queue("jump", 2)
        self.assertEqual(p.upcoming_ids(), (1, 2))
        p.update({"repeat": "off"})
        self.assertEqual(p.upcoming_ids(), (1,))
        p.change_queue("jump", 5)
        self.assertEqual(p.upcoming_ids(), ())
        p.update({"repeat": "all"})
        p.command("loop", [0, 4])
        self.assertEqual(p.upcoming_ids(), ())

    def test_repeat_one_returns_to_anchor_after_deferred_album(self):
        p = self.p
        p.update({"repeat": "one"})
        self.assertEqual(p.upcoming_ids(), ())
        p.insert_album([6, 7])
        self.assertEqual(p.upcoming_ids(), (6, 7))
        p.command("next")
        self.assertEqual(p.upcoming_ids(), (7, 1))
        p.play_preview(-4)
        self.assertEqual(p.upcoming_ids(), (7, 1))
        for expected in (7, 1, 1):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], expected)

    def test_repeat_one_immediate_selection_resumes_at_next_original_slot(self):
        p = self.p
        p.update({"repeat": "one"})
        self.lib.query_ids.return_value = [6, 7]
        p.play_album({"album": "test"})
        self.lib.query_ids.return_value = [8, 9]
        p.play_artist({"artist": "test"})
        self.assertEqual(p.upcoming_ids(), (9, 7, 2))
        for expected in (9, 7, 2, 2):
            self.clock.splice()
            p._tick()
            self.assertEqual(p.cur["id"], expected)

    def test_consumed_interlude_is_not_replayed_on_wrap(self):
        p = self.p
        p.change_queue("clear")
        p.change_queue("appendMany", [1, 2])
        p.insert_album([6, 7, 8])
        p.change_queue("jump", 2)
        self.assertEqual(p.upcoming_ids(5), (8, 2, 1))
        p.play_preview(-4)
        self.assertEqual(p.upcoming_ids(5), (8, 2, 1))
        p.update({"repeat": "off"})
        self.assertEqual(p.upcoming_ids(), (8, 2))
