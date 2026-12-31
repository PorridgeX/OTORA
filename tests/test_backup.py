"""Offline profile transfers using disposable libraries, never the desktop profile."""

from hashlib import sha256
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import wave
from zipfile import ZipFile

from resonance.api import DesktopAPI
from resonance.library import Library
from resonance.lyric_pins import load_pins, save_pin
from resonance.lyric_translation import _store
from resonance import profile_archive as archive, profile_restore as restore


class BackupTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src, self.dest = self.root / "个人数据", self.root / "新设备"
        self.music = self.root / "歌曲"
        self.music.mkdir()
        self.song = self.music / "测试.wav"
        with wave.open(str(self.song), "wb") as out:
            out.setparams((1, 2, 8000, 0, "NONE", ""))
            out.writeframes(bytes(16000 * 3))
        self.song.with_suffix(".lrc").write_text("[00:01]test", encoding="utf8")
        (self.music / "cover.jpg").write_bytes(b"local cover")
        (self.music / "other.txt").write_bytes(b"private")
        self.lib = Library(str(self.src))
        self.lib.scan([self.music])
        self.id = self.lib.id_for_path(self.song)
        self.lib.favorite(self.id, True)
        self.lib.record(self.id, 2, True)
        self.lib.edit(self.id, {"title": "标题", "rating": 4})
        self.playlist = self.lib.create_playlist("测试", track_ids=[self.id])
        self.state = dict(settings=dict(theme="dark", smartMix=True), index=1, position=1.1,
                          queue=[self.id, self.id], notes={str(self.id): {"offset": .2}})
        archive.write_object(self.src / "session.json", self.state)
        archive.write_object(self.src / "mini.json", {"size": 1})
        (self.src / "deepseek.dpapi").write_bytes(b"secret")
        self.db = "cache/lyric-translation/deepseek.sqlite3"
        self.assertTrue(_store(self.src / self.db, {b"line": "cached"}))
        self.pkg = self.root / "data.otora"
        self.old = Library(str(self.dest))
        self.original = dict(settings=dict(theme="light"), queue=[], notes={})
        archive.write_object(self.dest / "session.json", self.original)
        (self.dest / "deepseek.dpapi").write_bytes(b"existing")
        self.progress = Mock()

    def export(self, *groups):
        archive.export(self.src, self.pkg, list(groups), self.progress)
        with ZipFile(self.pkg) as z:
            self.source = self.pkg, sha256(z.read("otora.json")).digest()
            return archive.inspect(z)

    def stage(self, groups=None, allowed=(), action="restore", **extra):
        request = dict(action=action, groups=groups, confirmed=True, **extra)
        return restore.stage(self.dest, request, getattr(self, "source", None), set(allowed), self.progress)

    def test_portable_round_trip_and_undo(self):
        meta = self.export(*archive.PARTS)
        names = meta["files"]
        self.assertNotIn("models", meta["groups"])
        self.assertNotIn("deepseek.dpapi", names)
        self.assertNotIn("music/0/other.txt", names)
        self.assertIn("music/0/cover.jpg", names)
        self.assertEqual(meta["count"], 1)
        self.music.rename(self.root / "unmounted")
        result = self.stage(meta["groups"], [self.root], destination=str(self.root))
        imported = Path(result["path"]) / "0" / self.song.name
        self.assertTrue(imported.is_file())
        self.assertTrue(imported.with_suffix(".lrc").exists())
        self.assertEqual(result["missing"], 0)
        self.assertEqual(archive._session(self.dest), self.original)
        self.assertTrue(restore.state(self.dest)["pending"])
        with self.assertRaises(ValueError):
            self.stage(["settings"])
        self.assertTrue(restore.apply_pending(self.dest))
        self.assertEqual(self.old.get(self.id), dict(self.lib.get(self.id), path=str(imported), folder=str(imported.parent)))
        self.assertEqual(self.old.query_ids({"playlist": self.playlist["id"]}), [self.id])
        self.assertEqual(archive._session(self.dest), self.state)
        self.assertEqual((self.dest / "deepseek.dpapi").read_bytes(), b"existing")
        self.assertTrue((self.dest / self.db).exists())
        self.assertTrue(restore.state(self.dest)["rollback"])
        self.stage(action="rollback")
        restore.apply_pending(self.dest)
        self.assertEqual(archive._session(self.dest), self.original)
        self.assertFalse((self.dest / self.db).exists())
        self.assertFalse(self.old.query_ids())
        self.assertTrue(imported.is_file())

    def test_selective_settings_preserve_live_queue_and_paid_translations(self):
        self.export("settings", "library", "translations")
        self.assertTrue(_store(self.dest / self.db, {b"other": "locally translated"}))
        old_content = (self.dest / self.db).read_bytes()
        self.stage(["settings"])
        live = dict(self.original, position=31)
        archive.write_object(self.dest / "session.json", live)
        restore.apply_pending(self.dest)
        self.assertEqual(archive._session(self.dest), dict(live, settings=self.state["settings"]))
        self.assertFalse(self.old.query_ids())
        self.assertEqual((self.dest / self.db).read_bytes(), old_content)
        self.assertTrue((self.dest / "mini.json").is_file())

    def test_album_cover_and_language_variant_travel_with_song(self):
        (self.music / "cover.jpg").rename(self.music / "专辑封面.jpg")
        self.song.with_suffix(".zh.lrc").write_text("[00:01]测试", encoding="utf-8")
        names = self.export("library", "music")["files"]
        self.assertIn("music/0/专辑封面.jpg", names)
        self.assertIn("music/0/测试.zh.lrc", names)

    def test_library_only_preserves_settings_and_missing_tracks(self):
        pin = {"kind": "track", "key": str(self.id), "style": "pulse"}
        save_pin(self.lib, pin, {"labPulse": True})
        self.export("library", "settings")
        self.song.unlink()
        self.assertEqual(self.stage(["library"])["missing"], 1)
        restore.apply_pending(self.dest)
        self.assertTrue(self.old.get(self.id)["missing"])
        self.assertEqual(load_pins(self.old)["track"], {str(self.id): "pulse"})
        self.assertEqual(archive._session(self.dest), dict(self.state, settings=self.original["settings"]))

    def test_folder_relink_cancel_then_apply(self):
        self.export("library")
        self.stage(["library"])
        restore.apply_pending(self.dest)
        new = self.root / "moved"
        self.music.rename(new)
        mappings = [{"from": str(self.music), "to": str(new)}]
        with self.assertRaises(ValueError):
            self.stage(action="relocate", mappings=mappings)
        self.stage(action="relocate", mappings=mappings, allowed=[new])
        restore.cancel(self.dest)
        self.assertFalse(restore.apply_pending(self.dest))
        self.assertEqual(self.old.folders(), [str(self.music)])
        self.stage(action="relocate", mappings=mappings, allowed=[new])
        self.old.favorite(self.id, False)
        self.old.record(self.id, 12, True)
        archive.write_object(self.dest / "session.json", dict(self.state, position=2.5))
        restore.apply_pending(self.dest)
        self.assertEqual(self.old.folders(), [str(new)])
        self.assertEqual(self.old.id_for_path(new / self.song.name), self.id)
        self.assertFalse(self.old.get(self.id)["favorite"])
        self.assertEqual(self.old.get(self.id)["listened"], 14)
        self.assertEqual(archive._session(self.dest)["position"], 2.5)
        self.stage(action="rollback")
        restore.apply_pending(self.dest)
        self.assertEqual(self.old.folders(), [str(self.music)])

    def test_reconnect_after_a_startup_without_music_keeps_duplicate_slots(self):
        self.export("library")
        moved = self.root / "移动硬盘"
        self.music.rename(moved)
        self.stage(["library"])
        restore.apply_pending(self.dest)
        client = DesktopAPI(self.dest, media=False)
        try:
            self.assertEqual(client._player.queue, [])
            with client._player.lock:
                client._player._save()
        finally:
            client._player.close()
        self.assertEqual(archive._session(self.dest)["queue"], [])
        self.assertTrue((self.dest / archive.WAITING).exists())
        self.stage(action="relocate", allowed=[moved], mappings=[{"from": str(self.music), "to": str(moved)}])
        restore.apply_pending(self.dest)
        saved = archive._session(self.dest)
        self.assertEqual((saved["queue"], saved["index"], saved["position"]), ([self.id, self.id], 1, 1.1))
        self.assertFalse((self.dest / archive.WAITING).exists())

    def test_drive_returning_at_its_old_location_reconnects_on_startup(self):
        self.export("library")
        offline = self.root / "断开"
        self.music.rename(offline)
        self.stage(["library"])
        restore.on_startup(self.dest)
        archive.write_object(self.dest / "session.json", self.original)
        offline.rename(self.music)
        restore.on_startup(self.dest)
        self.assertFalse(self.old.get(self.id)["missing"])
        self.assertEqual(archive._session(self.dest)["queue"], [self.id, self.id])
        self.assertFalse((self.dest / archive.WAITING).exists())

    def test_reconnect_does_not_replace_a_new_queue(self):
        self.export("library")
        moved = self.root / "移动硬盘"
        self.music.rename(moved)
        self.stage(["library"])
        restore.apply_pending(self.dest)
        other = self.root / "其他歌曲" / "extra.wav"
        other.parent.mkdir()
        other.write_bytes((moved / self.song.name).read_bytes())
        self.old.scan([other])
        replacement = [self.old.id_for_path(other)]
        archive.write_object(self.dest / "session.json", dict(queue=replacement, index=0))
        self.stage(action="relocate", allowed=[moved], mappings=[{"from": str(self.music), "to": str(moved)}])
        restore.apply_pending(self.dest)
        self.assertEqual(archive._session(self.dest)["queue"], replacement)
        self.assertFalse((self.dest / archive.WAITING).exists())

    def test_wal_snapshot_keeps_uncheckpointed_commits(self):
        with closing(sqlite3.connect(self.src / "library.sqlite3")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("UPDATE tracks SET rating=5")
            db.commit()
            self.export("library")
        self.stage(["library"])
        restore.apply_pending(self.dest)
        self.assertEqual(self.old.get(self.id)["rating"], 5)

    def test_changed_archive_and_unconfirmed_restore_rejected(self):
        self.export("library")
        with self.assertRaises(ValueError):
            restore.stage(self.dest, {"action": "restore"}, self.source, set(), self.progress)
        archive.export(self.src, self.pkg, ["settings"], self.progress)
        with self.assertRaisesRegex(ValueError, "文件已变更"):
            self.stage(["settings"])
        self.assertFalse(restore.state(self.dest)["pending"])

    def test_incompatible_table_is_not_installed(self):
        with closing(sqlite3.connect(self.src / "library.sqlite3")) as db:
            db.execute("DROP TABLE days")
        self.export("library")
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.stage(["library"])
        self.assertFalse(restore.state(self.dest)["pending"])

    def test_crash_replays_journal_before_retry(self):
        self.export("library", "settings")
        self.stage(["library", "settings"])
        rename = restore._rename

        def stop_after_replace(src, dest):
            rename(src, dest)
            if dest == self.dest / "library.sqlite3":
                raise SystemExit

        with patch.object(restore, "_rename", side_effect=stop_after_replace), self.assertRaises(SystemExit):
            restore.apply_pending(self.dest)
        with self.assertRaises(ValueError):
            restore.cancel(self.dest)
        self.assertTrue(restore.apply_pending(self.dest))
        self.assertEqual(self.old.query_ids(), [self.id])
        self.stage(action="rollback")
        restore.apply_pending(self.dest)
        self.assertFalse(self.old.query_ids())
        self.assertEqual(archive._session(self.dest), self.original)

    def test_bad_checksum_and_unsafe_name_fail_before_activation(self):
        self.export("library", "settings")
        with ZipFile(self.pkg) as z:
            content = {n: z.read(n) for n in z.namelist()}
        content["preferences.json"] = b'{"theme":"red"}'
        with ZipFile(self.pkg, "w") as z:
            for k, v in content.items():
                z.writestr(k, v)
        with self.assertRaisesRegex(ValueError, "校验"):
            self.stage(["settings"])
        self.assertFalse(restore.state(self.dest)["pending"])
        self.assertEqual(archive._session(self.dest), self.original)
        for name in ("music/0/../leak.wav", "music/1/CON.mp3", "music/2/a:stream.png",
                     "cache/../secret.json", "models/evil.dll", "models/../a.dll", "deepseek.dpapi"):
            self.assertIsNone(archive.component(name))

    def test_interrupted_switch_recovers_and_can_retry(self):
        self.export("library", "settings")
        self.stage(["library", "settings"])
        rename = restore._rename

        def fail(src, dest):
            if src.parent.name == "data" and dest.name == "session.json":
                raise PermissionError("file in use")
            rename(src, dest)

        with patch.object(restore, "_rename", side_effect=fail), self.assertRaises(PermissionError):
            restore.apply_pending(self.dest)
        self.assertEqual(archive._session(self.dest), self.original)
        self.assertFalse(self.old.query_ids())
        self.assertTrue(restore.apply_pending(self.dest))
        self.assertEqual(self.old.query_ids(), [self.id])

    def test_native_bridge_uses_dialog_and_applies_before_startup(self):
        labs = {"labLiquid": True, "labPulse": True, "pulseKick": 0, "pulseSnare": 193}
        self.state["settings"].update(labs)
        archive.write_object(self.src / "session.json", self.state)
        self.export("settings")
        client = DesktopAPI(self.dest, media=False)
        try:
            client._window = Mock()
            client._window.create_file_dialog.side_effect = [None, (str(self.pkg),), str(self.root / "copy")]
            call = lambda action, **p: client._call("backup", dict(action=action, **p))
            self.assertIsNone(call("inspect"))
            self.assertIn("settings", call("info")["groups"])
            self.assertEqual(call("inspect")["name"], self.pkg.name)
            self.assertTrue(Path(call("export", groups=["settings"])["path"]).is_file())
            self.assertTrue(call("restore", groups=["settings"], confirmed=True)["restart"])
        finally:
            client._player.close()
        client = DesktopAPI(self.dest, media=False)
        try:
            self.assertTrue(client._player.settings["smartMix"])
            self.assertEqual(client._player.settings["theme"], "dark")
            self.assertEqual({k: client._player.settings[k] for k in labs}, labs)
        finally:
            client._player.close()
