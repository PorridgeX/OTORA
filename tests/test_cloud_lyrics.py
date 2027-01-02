"""Test the desktop translation bridge with a temporary library and no network."""

import io
import json
import logging
import sqlite3
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from resonance.api import DesktopAPI
from resonance.credit_review import candidates
from resonance.deepseek_translation import MODEL
from resonance.library import Library
from resonance.lyric_translation import _load, _store
from resonance.player import Player

KEY = "sk-fake-bridge-key-123456"
REJECTED = "sk-fake-rejected-123456"
METADATA = {"title": "Morning train", "artist": "Test singer", "album": "Sample album"}
LRC = ("[00:01]Our train arrives\n[00:02]Open the window\n"
       "[00:02]推开窗户\n[00:03]A light above the trees")
ROWS = {0: "Our train arrives", 2: "A light above the trees"}
TRANSLATED = {0: "列车到站", 2: "树梢上方的一盏灯"}


class CloudLyricsTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        clips = self.home / "clips"
        clips.mkdir()
        for name in ("first", "second"):
            with wave.open(str(clips / f"{name}.wav"), "wb") as output:
                output.setparams((1, 2, 8000, 0, "NONE", ""))
                output.writeframes(bytes(16000 * 5))
            (clips / f"{name}.lrc").write_text(LRC, encoding="utf-8")
        Library(self.home).scan([clips])
        self.enterContext(patch.object(Player, "_run", lambda player: None))
        engine = self.enterContext(patch("resonance.player.Engine")).return_value
        engine.status.return_value = {"playing": False, "ended": False, "position": 0, "transitions": 0}
        engine.transport_status.return_value = dict(engine.status.return_value)
        self.enterContext(patch("resonance.online_lyrics.HTTPSConnection", side_effect=AssertionError))
        self.enterContext(patch("resonance.deepseek_translation.HTTPSConnection", side_effect=AssertionError))
        self.verify = self.enterContext(patch("resonance.deepseek_translation.verify_key", return_value=None))
        self.translate = self.enterContext(patch("resonance.deepseek_translation.translate", return_value=TRANSLATED))

        # The real Windows encryption round trip is covered by test_translation_secret.
        blobs = {}

        def protect(data, *, decrypt):
            if decrypt:
                return blobs[data]
            token = f"protected-{len(blobs)}".encode()
            blobs[token] = data
            return token

        self.enterContext(patch("resonance.translation_secret._dpapi", side_effect=protect))
        self.api = DesktopAPI(self.home, media=False)
        self.addCleanup(lambda: self.api._player.close())
        self.track, self.other = self.api._player.queue
        self.api._call("edit", {"id": self.track, "fields": METADATA})
        self.lrc = Path(self.api._player.cur["path"]).with_suffix(".lrc")
        self.request = self.query(self.track)

    def query(self, track):
        doc = self.api._call("lyrics", {"id": track})
        return {"id": track, "key": doc["timingKey"]}

    def restart(self):
        self.api._player.close()
        self.api = DesktopAPI(self.home, media=False)
        return self.api._call("init", {})

    def action(self, action):
        params = {"action": action}
        if action == "save":
            params["key"] = KEY
        response = self.api.invoke("translationKey", params)
        self.assertNotIn(KEY, repr(response))
        self.assertIn("data", response)
        return response["data"]

    def seed_legacy_translation(self, rows, old):
        # A v1 manual revision used the same on-disk format as an automatic
        # translation, with neither feedback nor timing data in its identity.
        source = json.dumps([1, MODEL, METADATA, rows], ensure_ascii=False)
        digest = sha256(source.encode()).digest()
        path = self.home / "cache" / "lyric-translation" / "deepseek.sqlite3"
        value = json.dumps(old, ensure_ascii=False)
        _store(path, {digest: value})
        self.assertEqual(_load(path, [digest]), {digest: value})
        return path, digest, value

    def test_efforts_keep_separate_paid_results_and_reuse_existing_instant_cache(self):
        self.action("save")
        self.assertEqual(self.api._call("init", {})["settings"]["deepseekEffort"], "high")
        source = json.dumps([2, MODEL, METADATA, ROWS], ensure_ascii=False)
        _store(self.api._cloud._cache, {sha256(source.encode()).digest(): json.dumps({0: "即时译文"})})
        for effort in ("off", "high", "max", "low", "high", "off", "max"):
            self.api._call("config", {"deepseekEffort": effort})
            self.translate.return_value = {0: effort + "译文", 2: "末句"}
            result = self.api._call("translateLyrics", self.request)
            self.assertEqual(result["translations"][0], ("即时" if effort == "off" else effort) + "译文")
        self.assertEqual(self.restart()["settings"]["deepseekEffort"], "max")
        self.assertEqual(self.api._call("translateLyrics", self.request)["translations"][0], "max译文")
        self.assertEqual([call.kwargs for call in self.translate.call_args_list],
                         [{"effort": v} for v in ("high", "max", "low")])
        self.api._call("translateLyrics", dict(self.request, refresh=True, line=0))
        self.assertEqual(self.translate.call_args.kwargs["effort"], "max")
        with self.assertRaisesRegex(ValueError, "思考强度"):
            self.api._call("config", {"deepseekEffort": "bogus"})
        self.api._call("config", {"pureListening": True})
        with self.assertRaisesRegex(ValueError, "纯净听歌"):
            self.api._call("config", {"deepseekEffort": "off"})

    def test_switching_effort_during_request_never_displays_stale_result(self):
        self.action("save")

        def change(*args, **kwargs):
            self.api._call("config", {"deepseekEffort": "low"})
            return TRANSLATED

        self.translate.side_effect = change
        self.assertIsNone(self.api._call("translateLyrics", self.request))
        self.translate.side_effect = None
        self.translate.return_value = {0: "轻量译文"}
        self.assertEqual(self.api._call("translateLyrics", self.request)["translations"][0], "轻量译文")
        self.api._call("config", {"deepseekEffort": "high"})
        self.assertEqual(self.api._call("translateLyrics", self.request)["translations"][0], TRANSLATED[0])
        self.assertEqual(self.translate.call_count, 2)

    def test_upgrade_retranslates_old_revisions_from_original_once_and_preserves_native_lines(self):
        self.action("save")
        self.lrc.write_text("[00:01]小さな駅で\n[00:02]風が吹く\n[00:02]起风了\n[00:03]また会えたね", encoding="utf-8")
        rows = {0: "小さな駅で", 2: "また会えたね"}
        self.seed_legacy_translation(rows, {0: "之前改过的第一句", 2: "之前改过的末句"})
        self.translate.return_value = {0: "在小站里", 2: "又见面了"}
        expected = ["在小站里", "", "又见面了"]
        self.assertEqual(self.api._call("translateLyrics", self.query(self.track))["translations"], expected)
        self.restart()
        self.assertEqual(self.api._call("translateLyrics", self.query(self.track))["translations"], expected)
        self.translate.assert_called_once_with(KEY, rows, METADATA, effort="high")
        doc = self.api._call("lyrics", {"id": self.track})
        self.assertEqual(doc["lines"][1]["translations"], ["起风了"])

    def test_upgrade_failure_reuses_old_cache_without_marking_it_fresh(self):
        self.action("save")
        old = {0: "旧版首句", 2: "旧版末句"}
        path, digest, value = self.seed_legacy_translation(ROWS, old)
        self.translate.side_effect = OSError("offline")
        for _ in range(2):
            result = self.api._call("translateLyrics", self.request)
            self.assertEqual(result["translations"], [old[0], "", old[2]])
            self.assertTrue(result["warning"])
        self.translate.assert_called_once_with(KEY, ROWS, METADATA, effort="high")
        self.assertEqual(_load(path, [digest]), {digest: value})
        self.restart()
        self.translate.side_effect = None
        result = self.api._call("translateLyrics", self.query(self.track))
        self.assertEqual(result["translations"], [TRANSLATED[0], "", TRANSLATED[2]])
        self.assertEqual(self.translate.call_count, 2)

    def test_upgrade_incomplete_response_keeps_missing_legacy_rows(self):
        self.action("save")
        self.seed_legacy_translation(ROWS, {0: "旧版首句", 2: "旧版末句"})
        self.translate.return_value = {0: "新译首句"}
        result = self.api._call("translateLyrics", self.request)
        self.assertEqual(result["translations"], ["新译首句", "", "旧版末句"])
        self.translate.assert_called_once_with(KEY, ROWS, METADATA, effort="high")

    def test_locked_cache_never_triggers_an_extra_billable_request(self):
        self.action("save")
        first = self.api._call("translateLyrics", self.request)
        self.restart()
        with closing(sqlite3.connect(self.api._cloud._cache)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            result = self.api._call("translateLyrics", self.request)
            self.assertTrue(result["warning"])
            self.assertNotIn(KEY, repr(result))
            self.assertNotIn(str(self.home), repr(result))
        self.assertEqual(self.api._call("translateLyrics", self.request), first)
        self.translate.assert_called_once()

    def test_locked_cache_preserves_paid_revision_for_next_session(self):
        self.action("save")
        self.api._call("translateLyrics", self.request)
        revised = {0: "列车已抵达", 2: "灯在树上方"}
        self.translate.return_value = revised
        with closing(sqlite3.connect(self.api._cloud._cache)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            result = self.api._call("translateLyrics", dict(self.request, refresh=True))
            self.assertEqual(result["translations"], [revised[0], "", revised[2]])
            self.assertTrue(result["warning"])
            self.assertEqual(self.api._call("translateLyrics", self.request)["translations"], result["translations"])
        self.restart()
        restored = self.api._call("translateLyrics", self.request)
        self.assertEqual(restored, dict(result, warning=""))
        self.restart()
        self.assertEqual(self.api._call("translateLyrics", self.request), restored)
        self.assertEqual(self.translate.call_count, 2)

    def test_full_disk_keeps_response_in_memory_until_only_the_write_can_retry(self):
        self.action("save")
        with patch("resonance.billed_cache._store", return_value=False), \
                patch("resonance.billed_cache.NamedTemporaryFile", side_effect=PermissionError):
            first = self.api._call("translateLyrics", self.request)
            self.assertTrue(first["warning"])
            self.assertEqual(first["translations"], [TRANSLATED[0], "", TRANSLATED[2]])
            self.assertEqual(self.api._call("translateLyrics", self.request), first)
        self.assertEqual(self.api._call("translateLyrics", self.request), dict(first, warning=""))
        self.restart()
        self.assertEqual(self.api._call("translateLyrics", self.request), dict(first, warning=""))
        self.translate.assert_called_once()

    def test_credential_lifecycle_controls_visibility_and_persists_only_the_flag(self):
        init = self.api._call("init", {})
        self.assertIs(init["deepseekKeySet"], False)
        self.assertIs(init["settings"]["deepseekTranslation"], False)
        self.api._call("config", {"translations": False})
        enabled = {"enabled": True, "hasKey": True, "translations": True}
        self.assertEqual(self.action("save"), enabled)
        self.verify.assert_called_once_with(KEY)
        init = self.restart()
        self.assertTrue(init["deepseekKeySet"] and init["settings"]["deepseekTranslation"])
        self.assertTrue(init["settings"]["translations"])
        self.assertNotIn(KEY, repr(init))
        self.assertNotIn(KEY, (self.home / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(self.action("disable"), dict(enabled, enabled=False))
        init = self.restart()
        self.assertTrue(init["deepseekKeySet"])
        self.assertFalse(init["settings"]["deepseekTranslation"])
        self.api._call("config", {"translations": False})
        self.assertEqual(self.action("enable"), enabled)
        self.assertEqual(self.action("clear"), dict(enabled, enabled=False, hasKey=False))
        init = self.restart()
        self.assertFalse(init["deepseekKeySet"] or init["settings"]["deepseekTranslation"])
        self.translate.assert_not_called()

    def test_failed_verification_does_not_save_replace_log_or_echo_a_key(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        for previous in (False, True):
            if previous:
                self.verify.side_effect = None
                self.action("save")
            self.verify.side_effect = OSError("verification failed for " + REJECTED)
            response = self.api.invoke("translationKey", {"action": "save", "key": REJECTED})
            self.verify.assert_called_with(REJECTED)
            self.assertIn("error", response)
            self.assertNotIn(REJECTED, repr(response))
            self.assertNotIn(REJECTED, output.getvalue())
            init = self.api._call("init", {})
            self.assertIs(init["deepseekKeySet"], previous)
            self.assertIs(init["settings"]["deepseekTranslation"], previous)
        self.api._call("translateLyrics", self.request)
        self.translate.assert_called_once_with(KEY, ROWS, METADATA, effort="high")

    def test_enable_without_key_and_malformed_input_stay_offline(self):
        with self.assertRaises(ValueError):
            self.api._call("config", {"deepseekTranslation": True})
        for params in ({"action": "enable"}, {"action": "save", "key": KEY + "\nInjected"}):
            response = self.api.invoke("translationKey", params)
            self.assertIn("error", response)
            self.assertNotIn(KEY, repr(response))
        init = self.api._call("init", {})
        self.assertFalse(init["deepseekKeySet"] or init["settings"]["deepseekTranslation"])
        self.verify.assert_not_called()
        self.translate.assert_not_called()

    def test_restart_after_credential_loss_resets_opt_in(self):
        self.action("save")
        self.api._cloud.secret.clear()
        init = self.restart()
        self.assertFalse(init["deepseekKeySet"] or init["settings"]["deepseekTranslation"])
        self.api._call("translateLyrics", self.request)
        self.translate.assert_not_called()

    def test_cloud_requires_opt_in_visible_translations_and_current_song_version(self):
        self.api._call("translateLyrics", self.request)
        self.verify.assert_not_called()
        self.action("save")
        self.api._call("localTranslations", self.request)
        for request in ({"id": self.track}, dict(self.request, key="stale"),
                        dict(self.request, id=-1), self.query(self.other)):
            self.api._call("translateLyrics", request)
        self.api._call("config", {"translations": False})
        self.api._call("translateLyrics", self.request)
        self.api._call("config", {"translations": True})
        self.action("disable")
        self.api._call("translateLyrics", self.request)
        self.action("enable")
        self.lrc.write_text("[00:01]A completely different version", encoding="utf-8")
        self.api._call("translateLyrics", self.request)
        self.translate.assert_not_called()

    def test_only_library_context_and_missing_rows_are_sent_and_reused_after_restart(self):
        self.action("save")
        params = dict(self.request, lines=[{"text": "Injected text"}], path="override.lrc",
                      title="Ignored", metadata={"artist": "Ignored"}, select=True)
        response = self.api.invoke("translateLyrics", params)
        self.assertNotIn(KEY, repr(response))
        self.translate.assert_called_once_with(KEY, ROWS, METADATA, effort="high")
        expected = [TRANSLATED[0], "", TRANSLATED[2]]
        self.assertEqual(response["data"]["translations"], expected)
        self.assertEqual(self.lrc.read_text(encoding="utf-8"), LRC)
        doc = self.api._call("lyrics", {"id": self.track})
        self.assertEqual(doc["lines"][1]["translations"], ["推开窗户"])
        self.restart()
        again = self.api._call("translateLyrics", self.query(self.track))
        self.assertEqual(again["translations"], expected)
        self.translate.assert_called_once()
        self.verify.assert_called_once()
        # Identical lyrics can describe another recording when the tags change.
        self.api._call("edit", {"id": self.track, "fields": {"artist": "Another singer"}})
        self.api._call("translateLyrics", self.query(self.track))
        self.translate.assert_called_with(KEY, ROWS, dict(METADATA, artist="Another singer"), effort="high")

    def test_track_change_discards_display_but_reuses_paid_result_on_return(self):
        self.action("save")

        def change_track(*_args, **_kwargs):
            self.api._player.command("next")
            return TRANSLATED

        self.translate.side_effect = change_track
        result = self.api._call("translateLyrics", self.request)
        self.translate.assert_called_once()
        self.assertEqual(self.api._player.cur["id"], self.other)
        self.assertIsNone(result)
        self.translate.side_effect = None
        self.api._player.command("previous")
        result = self.api._call("translateLyrics", self.request)
        self.assertEqual(result["translations"], [TRANSLATED[0], "", TRANSLATED[2]])
        self.translate.assert_called_once()

    def test_disable_during_translation_does_not_apply_or_cache_result(self):
        self.action("save")

        def disable(*args, **kwargs):
            self.action("disable")
            return TRANSLATED

        self.translate.side_effect = disable
        self.assertIsNone(self.api._call("translateLyrics", self.request))
        self.translate.side_effect = None
        self.action("enable")
        self.api._call("translateLyrics", self.request)
        self.assertEqual(self.translate.call_count, 2)

    def test_pure_listening_during_key_verification_cannot_save_or_enable(self):
        self.api._call("config", {"translations": False})
        for switch_back in (False, True):
            with self.subTest(switch_back=switch_back):
                entered, release = Event(), Event()

                def verify(_key):
                    entered.set()
                    self.assertTrue(release.wait(3))

                self.verify.side_effect = verify
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(self.api.invoke, "translationKey", {"action": "save", "key": KEY})
                    try:
                        self.assertTrue(entered.wait(2))
                        self.api._call("config", {"pureListening": True})
                        if switch_back:
                            self.api._call("config", {"pureListening": False})
                    finally:
                        release.set()
                    response = future.result(timeout=4)
                self.assertIn("error", response)
                self.assertNotIn(KEY, repr(response))
                self.assertFalse(self.api._cloud.secret.exists())
                self.assertFalse(self.api._player.settings["deepseekTranslation"])
                self.assertFalse(self.api._player.settings["translations"])
                self.api._call("config", {"pureListening": False})

    def test_network_failure_uses_local_pack_and_does_not_retry_on_another_window_request(self):
        self.action("save")
        self.translate.side_effect = OSError(KEY)
        local = ["列车来了", "", "树上的灯"]
        with patch.object(self.api._translation, "apply", return_value={"translations": local}):
            for _ in range(2):
                result = self.api.invoke("translateLyrics", self.request)
                self.assertNotIn(KEY, repr(result))
                self.assertEqual(result["data"]["translations"], local)
                self.assertIn("离线", result["data"]["warning"])
        self.translate.assert_called_once_with(KEY, ROWS, METADATA, effort="high")

    def test_client_error_and_cached_warning_do_not_expose_the_secret(self):
        self.action("save")
        self.translate.side_effect = ValueError("unexpected error for " + KEY)
        for _ in range(2):
            response = self.api.invoke("translateLyrics", self.request)
            self.assertTrue(response["data"]["warning"])
            self.assertNotIn(KEY, repr(response))
        self.translate.assert_called_once()

    def test_local_pack_only_fills_gaps_left_by_the_cloud_and_original_lyrics(self):
        self.action("save")
        self.translate.return_value = {0: "列车到了"}
        local = {"translations": ["", "", "树上的灯"]}
        with patch.object(self.api._translation, "apply", return_value=local) as offline:
            result = self.api._call("translateLyrics", self.request)
        self.assertEqual(result["translations"], ["列车到了", "", "树上的灯"])
        lines = offline.call_args.args[0]["lines"]
        self.assertEqual(lines[0]["translations"], ["列车到了"])
        self.assertEqual(lines[1]["translations"], ["推开窗户"])
        self.assertEqual(lines[2]["translations"], [])

    def test_retranslation_preserves_previous_on_failure_and_reuses_complete_revision(self):
        self.action("save")
        original = self.api._call("translateLyrics", self.request)["translations"]
        feedback = "首句用更口语的表达"
        refresh = dict(self.request, refresh=True, feedback=feedback, previous={0: "忽略前端的旧译文"})
        self.translate.reset_mock()
        self.translate.return_value = {0: "不完整的结果"}
        response = self.api.invoke("translateLyrics", refresh)
        self.assertIn("不完整", response["error"])
        self.translate.assert_called_once_with(KEY, ROWS, METADATA, feedback=feedback, previous=TRANSLATED, effort="high")
        self.assertEqual(self.api._call("translateLyrics", self.request)["translations"], original)
        self.translate.return_value = {0: "车来了", 2: "树梢亮起一盏灯"}
        revised = self.api._call("translateLyrics", refresh)
        expected = ["车来了", "", "树梢亮起一盏灯"]
        self.assertEqual(revised["translations"], expected)
        self.restart()
        self.assertEqual(self.api._call("translateLyrics", self.request)["translations"], expected)
        self.assertEqual(self.translate.call_count, 2)
        self.assertEqual(self.lrc.read_text(encoding="utf-8"), LRC)

    def test_one_line_revision_cannot_replace_other_rows_even_if_model_changes_them(self):
        self.action("save")
        original = self.api._call("translateLyrics", self.request)["translations"]
        refresh = dict(self.request, refresh=True, feedback="简洁些")
        for index in (1, 99, -1, False, "0"):
            self.assertIn("error", self.api.invoke("translateLyrics", dict(refresh, line=index)))
        self.translate.assert_called_once()
        self.translate.return_value = {0: "车来了", 2: "不应该修改的译文"}
        result = self.api._call("translateLyrics", dict(refresh, line=0))
        self.translate.assert_called_with(KEY, ROWS, METADATA, feedback="简洁些", previous=TRANSLATED, line=0, effort="high")
        self.assertEqual(result["translations"], ["车来了", "", original[2]])
        self.restart()
        self.assertEqual(self.api._call("translateLyrics", self.query(self.track)), result)
        self.assertEqual(self.translate.call_count, 2)

    def test_windows_share_one_billable_request_and_metadata_invalidates_it(self):
        self.action("save")
        started, release = Event(), Event()

        def slow_translation(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return TRANSLATED

        self.translate.side_effect = slow_translation
        with ThreadPoolExecutor(2) as pool:
            main = pool.submit(self.api._call, "translateLyrics", self.request)
            self.assertTrue(started.wait(5))
            mini = pool.submit(self.api._call, "translateLyrics", self.request)
            release.set()
            self.assertEqual(main.result(timeout=5), mini.result(timeout=5))
        self.translate.assert_called_once()
        self.api._call("edit", {"id": self.track, "fields": {"title": "Midnight train"}})
        self.api._call("translateLyrics", self.query(self.track))
        self.translate.assert_called_with(KEY, ROWS, dict(METADATA, title="Midnight train"), effort="high")
        self.assertEqual(self.translate.call_count, 2)

    def test_review_requires_separate_consent_and_only_sends_ambiguous_credits(self):
        self.lrc.write_text("[00:00]作曲：小安\n[00:01]字幕协力：星沙\n[00:02]男：一起回家\n"
                            "[00:03]风吹过窗台", encoding="utf-8")
        request = self.query(self.track)
        review = self.enterContext(patch("resonance.deepseek_translation.classify_credits", return_value=[1]))
        self.action("save")
        self.assertFalse(self.api._player.settings["deepseekCredits"])
        self.assertIsNone(self.api._call("lyricCredits", request))
        self.api._call("config", {"deepseekCredits": True, "hideLyricCredits": False})
        self.assertIsNone(self.api._call("lyricCredits", request))
        self.api._call("config", {"hideLyricCredits": True, "translations": False})
        doc = self.api._call("lyrics", {"id": self.track})
        self.assertTrue(doc["reviewCredits"])
        self.assertEqual(doc["creditLines"], [0])
        self.assertIsNone(self.api._call("lyricCredits", dict(request, key="old")))
        self.assertIsNone(self.api._call("lyricCredits", self.query(self.other)))
        review.assert_not_called()
        version = self.api._call("miniStatus", {})["lyricRevision"]
        result = self.api._call("lyricCredits", dict(request, lines=["Injected"], metadata={"title": "Ignored"}))
        self.assertEqual(result, {"reviewedCredits": [1]})
        self.assertGreater(self.api._call("miniStatus", {})["lyricRevision"], version)
        self.restart()
        doc = self.api._call("lyrics", {"id": self.track})
        self.assertEqual(doc["reviewedCredits"], [1])
        self.assertEqual(doc["creditLines"], [0])
        self.assertEqual(len(doc["lines"]), 4)
        self.assertNotIn("reviewCredits", doc)
        self.assertEqual(self.api._call("lyricCredits", request), result)
        review.assert_called_once_with(KEY, {1: "字幕协力：星沙"}, METADATA)
        self.translate.assert_not_called()
        self.action("disable")
        self.assertNotIn("reviewedCredits", self.api._call("lyrics", {"id": self.track}))

    def test_review_skips_clear_lyrics_caches_empty_decision_and_falls_back_on_error(self):
        self.action("save")
        self.api._call("config", {"deepseekCredits": True})
        review = self.enterContext(patch("resonance.deepseek_translation.classify_credits", return_value=[]))
        self.assertEqual(self.api._call("lyricCredits", self.request), {"reviewedCredits": []})
        review.assert_not_called()
        self.lrc.write_text("[00:00]字幕校对：小林\n[00:01]今天好晴朗", encoding="utf-8")
        request = self.query(self.track)
        self.api._call("lyricCredits", request)
        self.restart()
        self.assertEqual(self.api._call("lyrics", {"id": self.track})["reviewedCredits"], [])
        review.assert_called_once()
        self.lrc.write_text("[00:00]字幕校对：林夏\n[00:01]今天好晴朗", encoding="utf-8")
        request = self.query(self.track)
        review.side_effect = OSError(KEY)
        for _ in range(2):
            self.assertEqual(self.api.invoke("lyricCredits", request), {"data": {"reviewedCredits": []}})
        self.assertEqual(review.call_count, 2)

    def test_locked_credit_cache_does_not_repeat_review(self):
        self.action("save")
        self.api._call("config", {"deepseekCredits": True})
        self.lrc.write_text("[00:00]字幕校对：小林\n[00:01]今天好晴朗", encoding="utf-8")
        request = self.query(self.track)
        with patch("resonance.deepseek_translation.classify_credits", return_value=[0]) as review:
            self.api._call("lyricCredits", request)
            self.restart()
            with closing(sqlite3.connect(self.api._credits._path)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                self.api._call("lyricCredits", request)
            self.assertEqual(self.api._call("lyricCredits", request), {"reviewedCredits": [0]})
            review.assert_called_once()


class CreditCandidatesTests(unittest.TestCase):
    def test_review_protects_dialogue_translation_native_words_repeats_and_links(self):
        lyrics = ["字幕监制：小安", "录音协力：林夏", "女：晴朗", "录音协力：小夏", "宣传：你是我的风",
                  "字幕：小宇", "字幕：小宇", "工程协助：https://example.com", "绘：小安", "风吹过窗台"]
        rows = [{"text": text} for text in lyrics]
        rows[1]["translations"] = ["翻译"]
        rows[3]["words"] = [{"text": "录"}]
        self.assertEqual(candidates(rows, []), {0: lyrics[0]})
        self.assertEqual(candidates(rows, [0]), {})
        self.assertEqual(candidates([rows[0]], []), {})
