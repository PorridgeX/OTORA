"""Closed-profile path migration. All media are disposable silent WAVs."""

import json
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resonance.library import Library
from resonance.lyric_cache import write_timings
from resonance.lyric_timing import LyricTiming, _analysis_key, _key, resolve_source
from resonance.online_lyrics import OnlineLyrics
from resonance.relocate import get_roots, refresh_missing, relocate


def _audio(folder, name="a"):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / (name + ".wav")
    with wave.open(str(file), "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", ""))
        out.writeframes(bytes(16000 * 6))
    return file


class RelocateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home, self.old, self.new = root / "profile", root / "歌曲 [%]_", root / "新目录"
        self.wav = _audio(self.old)
        self.library = Library(str(self.home))
        self.library.scan([self.old])
        self.id = self.library.id_for_path(self.wav)
        self.session = self.home / "session.json"
        self.mapping = [{"old": str(self.old), "new": str(self.new)}]
        self.t = LyricTiming(self.home)
        self.online = OnlineLyrics(self.home)
        network = patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError)
        self.addCleanup(network.stop)
        self.addCleanup(network.start().assert_not_called)

    def test_relinks_index_rules_exclusions_without_changing_identity_or_siblings(self):
        hidden = self.old / "隐藏"
        hidden_file = _audio(hidden)
        sibling = _audio(self.old.with_name(self.old.name + "2"))
        lib = self.library
        lib.scan([self.old, sibling])
        hidden_id, sibling_id = lib.id_for_path(hidden_file), lib.id_for_path(sibling)
        lib.exclude_folder(hidden, True)
        lib.favorite(self.id, True)
        lib.record(self.id, 5, True)
        lib.edit(self.id, {"title": str(self.old), "rating": 4})
        lib.create_playlist("普通歌单", track_ids=[self.id, sibling_id])
        smart = lib.create_playlist("智能歌单", rules={"folder": str(self.old), "recursive": True})
        before = lib.get(self.id)
        preference = self.home / "online-folder.txt"
        preference.write_text(str(self.old / "下载"), encoding="utf-8")
        self.old.rename(self.new)
        preview = relocate(self.home, self.mapping, dry_run=True)
        self.assertEqual(lib.get(self.id), before)
        self.assertEqual(lib.excluded_folders(), [str(hidden)])
        self.assertEqual(relocate(self.home, self.mapping), preview)
        self.assertEqual(preview["tracks"], 2)
        self.assertEqual(preview["playlists"], 1)
        self.assertEqual(lib.get(self.id), dict(before, path=str(self.new / self.wav.name), folder=str(self.new)))
        self.assertEqual(lib.id_for_path(self.new / self.wav.name), self.id)
        self.assertEqual(lib.id_for_path(sibling), sibling_id)
        self.assertEqual(lib.folders(), [str(self.new)])
        self.assertEqual(lib.excluded_folders(), [str(self.new / hidden.name)])
        self.assertNotIn(hidden_id, lib.query_ids())
        self.assertEqual(lib.query_ids({"playlist": smart["id"]}), [self.id])
        self.assertEqual(preference.read_text(encoding="utf-8"), str(self.new / "下载"))
        lib.scan(lib.folders())
        self.assertEqual(lib.id_for_path(self.new / hidden.name / hidden_file.name), hidden_id)
        self.assertEqual(lib.get(self.id), dict(before, path=str(self.new / self.wav.name), folder=str(self.new)))

    def test_roots_include_loose_files_and_associations(self):
        extra = _audio(self.old.parent / "extra")
        self.library.scan([extra, _audio(self.old / "disc")])
        override = self.old.parent / "歌词" / "song.txt"
        notes = {str(self.id): {"file": str(override)}}
        self.session.write_text(json.dumps(dict(notes=notes)), encoding="utf-8")
        self.assertCountEqual(get_roots(self.home), list(map(str, (self.old, extra.parent, override.parent))))

    def _edit(self, override=None, prefer=False):
        old = self.library.get(self.id)
        doc, _ = resolve_source(old, override, self.online, prefer)
        key = _key(old, doc, override)
        self.t.edit(old, override, self.online, dict(action="save", starts=[1, 3], key=key,
                                                     preferOnline=prefer, forceWords=True))
        return key

    def test_external_override_moves_alone_with_manual_cues_and_kana_no_cache(self):
        folder = self.old.parent / "external"
        folder.mkdir()
        override = folder / "user.lrc"
        override.write_text("[00:00]風\n[00:02]夜", encoding="utf-8")
        note = dict(file=str(override), offset=.25)
        state = dict(notes={str(self.id): note}, queue=[self.id], settings={"label": str(override)})
        self.session.write_text(json.dumps(state), encoding="utf-8")
        key = self._edit(str(override))
        self.t.reading_store.save_manual(key, [dict(line=0, start=0, end=1, text="かぜ")],
                                         [dict(ruby=[dict(start=0, end=1)])])
        folder.rename(self.new)
        result = relocate(self.home, {folder: self.new})
        self.assertEqual((result["timings"], result["readings"], result["lyrics"], result["tracks"]), (1, 1, 1, 0))
        note["file"] = str(self.new / override.name)
        self.assertEqual(json.loads(self.session.read_text(encoding="utf-8")), state)
        track = self.library.get(self.id)
        doc = self.t.apply(track, resolve_source(track, note["file"], self.online)[0], note["file"])
        self.assertEqual([row["start"] for row in doc["lines"]], [1, 3])
        self.assertTrue(doc["forceWords"])
        self.assertTrue(self.t.reading_store.manual(doc["timingKey"]))

    def test_cached_online_lyrics_remain_linked_and_manual_timing_survives(self):
        track = self.library.get(self.id)
        hit = self.online._file(track)
        hit.parent.mkdir()
        hit.write_text(json.dumps(dict(source="LRCLIB", text="晨光\n树影", manualChoice=True, versionId=15)))
        self._edit(prefer=True)
        self.old.rename(self.new)
        report = relocate(self.home, {self.old: self.new})
        self.assertEqual(report["timings"], 1)
        track = self.library.get(self.id)
        doc = self.t.apply(track, resolve_source(track, None, self.online, True)[0], None)
        self.assertEqual(doc["versionId"], 15)
        self.assertEqual([row["start"] for row in doc["lines"]], [1, 3])

    def test_auto_overlay_and_cpu_gpu_traces_get_correct_new_hash(self):
        self.wav.with_suffix(".txt").write_text("風\n夜", encoding="utf-8")
        old = self.library.get(self.id)
        source = resolve_source(old, None, self.online)[0]
        doc = self.t.apply(old, source, None)
        key = doc["analysisKey"]
        words = [[dict(text=text, start=i, end=i + .5)] for text, i in zip(["風", "夜"], [1, 3])]
        self.assertTrue(write_timings(self.t._overlays, key, dict(starts=[1, 3], offset=0, words=words)))
        gpu = dict(japaneseGpu=True, pureListening=True)
        old_cpu = _analysis_key(old, doc, 0, "japanese")
        old_gpu = self.t._accelerated_key(old_cpu, "japanese", gpu)
        self.t._ja_cache.mkdir()
        for name in (old_cpu, old_gpu):
            (self.t._ja_cache / f"{name}.json").write_text("[[1,3],{}]", encoding="ascii")
        self.t.reading_store.save_auto(self.t._reading_key(old, doc, 0), {})
        self.old.rename(self.new)
        self.assertEqual(relocate(self.home, self.mapping)["caches"], 4)
        track = self.library.get(self.id)
        doc = self.t.apply(track, source, None)
        self.assertEqual([line["estimatedWords"] for line in doc["lines"]], words)
        self.assertIsNotNone(self.t.reading_store.auto(self.t._reading_key(track, doc, 0)))
        raw = dict(source, timingKey=doc["timingKey"])
        cpu = _analysis_key(track, raw, 0, "japanese")
        for name in (cpu, self.t._accelerated_key(cpu, "japanese", gpu)):
            self.assertTrue((self.t._ja_cache / f"{name}.json").is_file())

    def test_changed_lyric_version_does_not_inherit_wrong_corrections(self):
        self.wav.with_suffix(".txt").write_text("朝\n夕", encoding="utf-8")
        key = self._edit()
        self.old.rename(self.new)
        (self.new / "a.txt").write_text("昼\n夜", encoding="utf-8")
        report = relocate(self.home, self.mapping)
        self.assertEqual(report["timings"], 0)
        self.assertTrue(self.t._file(self.library.get(self.id), key).is_file())

    def test_missing_file_can_reappear_without_losing_the_track(self):
        self.library.favorite(self.id, True)
        self.assertEqual(relocate(self.home, self.mapping)["missing"], 1)
        self.assertTrue(self.library.get(self.id)["missing"])
        self.old.rename(self.new)
        self.library.scan([self.new])
        self.assertEqual(self.library.id_for_path(self.new / self.wav.name), self.id)
        self.assertTrue(self.library.get(self.id)["favorite"])

    def test_refresh_missing_rechecks_unmapped_tracks_in_both_directions(self):
        self.old.rename(self.new)
        self.assertEqual(refresh_missing(self.home), 1)
        self.assertTrue(self.library.get(self.id)["missing"])
        self.new.rename(self.old)
        self.assertEqual(refresh_missing(self.home), 0)
        self.assertEqual(self.library.id_for_path(self.wav), self.id)

    def test_path_or_folder_conflict_aborts_without_partial_writes(self):
        other = _audio(self.new)
        self.library.scan([other])
        before = self.library.get(self.id)
        with self.assertRaises(ValueError):
            relocate(self.home, self.mapping)
        self.assertEqual(self.library.get(self.id), before)
        self.assertEqual(self.library.folders(), [str(self.old)])

    def test_invalid_mapping_and_wrong_size_collision_are_rejected(self):
        self.new.mkdir()
        (self.new / self.wav.name).write_bytes(b"unrelated")
        for mappings in [self.mapping, {self.old: "relative"}, {self.old: self.new / ".." / "other"},
                         [*self.mapping, dict(old=self.old, new=self.old.parent)],
                         {self.old: self.new, self.home: self.new}]:
            with self.subTest(mappings=mappings), self.assertRaises(ValueError):
                relocate(self.home, mappings)
            self.assertEqual(self.library.folders(), [str(self.old)])

    def test_file_publish_failure_rolls_back_paths_and_manual_edits(self):
        self.wav.with_suffix(".txt").write_text("朝\n夕", encoding="utf-8")
        key = self._edit()
        old = self.library.get(self.id)
        preference = self.home / "online-folder.txt"
        preference.write_text(str(self.old), encoding="utf-8")
        self.old.rename(self.new)
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            relocate(self.home, self.mapping)
        self.assertEqual(self.library.get(self.id), old)
        self.assertEqual(list(self.t.folder.glob("*.json")), [self.t._file(old, key)])
        self.assertEqual(preference.read_text(encoding="utf-8"), str(self.old))


if __name__ == "__main__":
    unittest.main()
