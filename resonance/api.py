"""Narrow native bridge. The renderer names tracks by database ID."""

import logging
import random
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from .backup import Backup
from .bili_buffer import is_buffering
from .bili_online import BiliOnline
from .cloud_lyrics import CloudLyrics, translation_error
from .credit_review import CreditReview, enabled as review_enabled
from .library import EXTENSIONS, Library
from .listening_mode import LOCKED, LOCK_MESSAGE, effective
from .lyric_credits import credit_indices
from .lyric_pins import load_pins, save_pin
from .lyric_prefetch import TIMING_OPTIONS, LyricPrefetch
from .lyric_timing import LyricTiming, resolve_source
from .lyric_translation import LyricTranslation
from .lyrics import load_lyrics
from .online_lyrics import OnlineLyrics
from .player import Player
from .portraits import ArtistPortraits
from .waveform import waveform, waveform_with_bpm
from .windows_gpu import GpuMonitor

ROOT = Path(__file__).resolve().parents[1]
SCENES = ROOT / "assets" / "scenes"
_RECOGNITION_PACKS = {"mandarinPack": "pack", "japanesePack": "japanese_pack", "englishPack": "english_pack",
                      "mandarinGpuPack": "mandarin_gpu", "japaneseGpuPack": "japanese_gpu",
                      "englishGpuPack": "english_gpu"}
_TRANSLATION_FIELDS = {"japaneseTranslation": "ja_pack", "englishTranslation": "en_pack"}
_TRANSLATION_PACKS = {field + "Pack": name for field, name in _TRANSLATION_FIELDS.items()}


_BROWSE_OPS = frozenset({
    "selectedTracks", "tracks", "excludeFolder", "discover", "groups", "favoriteArtist",
    "albumAccent", "track", "artistPortraits", "covers",
})


class DesktopAPI:
    def __init__(self, home, media=True):
        self._home = Path(home)
        self._backup = Backup(self)
        new = not (self._home / "library.sqlite3").exists()
        self._lib = Library(str(home))
        self._online = OnlineLyrics(self._home)
        self._timing = LyricTiming(self._home)
        self._translation = LyricTranslation(self._home, defer=self._analysis_deferred)
        self._cloud = CloudLyrics(self._home)
        self._credits = CreditReview(self._home)
        self._window = None
        self._development = False
        self._task = {"serial": 0, "busy": False}
        self._gate = threading.Lock()
        self._wave = threading.Semaphore(1)
        self._pulse = threading.Semaphore(1)
        self._pulse_request = None
        self._placement = None
        self._tray = None
        self._mini = None
        self._lyric_revision = 0
        self._lyric_job = None
        self._mix_lock = threading.Lock()
        self._mixed = None
        if new:
            for name, rules in [
                ("无损精选", {"lossless": True}),
                ("最近添加", {"addedDays": 30, "sort": "added", "desc": True}),
                ("还没听过", {"maxPlays": 0}),
            ]:
                self._lib.create_playlist(name, rules)
        self._player = Player(self._lib, home, media=media)
        self._timing.sync_listening_mode(self._player.settings)
        if not self._cloud.secret.exists():
            self._player.settings["deepseekTranslation"] = False
        self._gpu = GpuMonitor(self._player.dead)
        self._analysis_waiting = threading.Event()
        self._analysis_revision = 0
        self._player.mix.deferred = self._hold_analysis
        self._player.mix.lyrics = self._mix_lyrics
        self._prefetch = LyricPrefetch(self._player, self._timing, self._online, self._scenes,
                                       defer=self._hold_analysis)
        self._bili = BiliOnline(self._home, self._lib, self._player, self._index_download)
        self._portraits = ArtistPortraits(self._home, effective(self._player.settings).get("artistPhotos", False))

    def _bind(self, window):
        from .window import WindowController

        self._window = window
        self._placement = WindowController(window)
        self._placement.on_open_files = self._open_files

        def drop(event):
            paths = [
                item.get("pywebviewFullPath") for item in event.get("dataTransfer", {}).get("files", [])
            ]
            self._scan([path for path in paths if path])

        def ready():
            window.dom.document.on("drop", drop)
            if self._pure:
                self._placement.listening_mode(True)

        window.events.loaded += ready

    @property
    def _scenes(self):
        # A one-file build gets a different extraction directory on every launch.
        if getattr(sys, "frozen", False) and ROOT != Path(sys.executable).resolve().parent / "_internal":
            return self._home.absolute() / "cache" / "scenes"
        return SCENES

    def _cache_scenes(self):
        folder = self._scenes
        folder.mkdir(parents=True, exist_ok=True)
        # Publish only complete samples and their lyric sidecars.
        with TemporaryDirectory(dir=folder) as staging:
            for source in SCENES.iterdir():
                if source.suffix.lower() not in {".flac", ".lrc"} or not source.is_file():
                    continue
                target = folder / source.name
                if target.is_file() and target.stat().st_size == source.stat().st_size:
                    continue
                staged = Path(staging, source.name)
                shutil.copyfile(source, staged)
                staged.replace(target)

    def _open_files(self, paths):
        # Only the native launcher and the verified Explorer handoff enter here.
        return self._scan(paths, play_files=True)

    def _scan(self, paths, *, cache_scenes=False, play_files=False):
        if not paths:
            return False
        if not self._gate.acquire(blocking=play_files):
            raise ValueError("上一次扫描仍在进行")
        if play_files and self._player.dead.is_set():
            self._gate.release()
            return False
        serial = self._task["serial"] + 1
        self._task = dict(busy=True, serial=serial, scanned=0)

        def work():
            def progress(info):
                self._task = dict(info, serial=serial, busy=True)

            try:
                if cache_scenes:
                    self._cache_scenes()
                report = self._lib.scan(paths, progress, files_only=play_files)
                with self._mix_lock:
                    self._mixed = None
                if play_files:
                    ids = report.pop("ids")
                    report["opened"] = True
                    if ids and not self._player.dead.is_set():
                        self._player.open_files(ids)
                else:
                    self._player.reconcile()
                self._task = dict(report, serial=serial, busy=False)
            except Exception as exc:
                logging.exception("Import")
                self._task = dict(serial=serial, busy=False, failed=1, errors=[str(exc)])
            finally:
                self._gate.release()

        threading.Thread(target=work, name="Index media", daemon=True).start()
        return True

    def _index_download(self, path):
        with self._gate:
            self._lib.scan([str(path)])
            with self._mix_lock:
                self._mixed = None
            return self._lib.id_for_path(path)

    def _online_audio(self, p):
        if p.get("action") in ("folder", "catalog"):
            from webview import FileDialog

            if p["action"] == "folder":
                return self._bili.choose(self._window.create_file_dialog(FileDialog.FOLDER, allow_multiple=False))
            from .bili_csv import read_catalog

            files = self._window.create_file_dialog(
                FileDialog.OPEN, allow_multiple=True, file_types=("拾音清单 (*.csv)",)
            )
            return read_catalog(files) if files else []
        return self._bili.command(p)

    def _dialog(self, folder=False, lyric=False):
        from webview import FileDialog

        if folder:
            return self._window.create_file_dialog(FileDialog.FOLDER, allow_multiple=True)
        pattern = (
            "歌词文件 (*.lrc;*.yrc;*.qrc;*.ttml;*.txt)"
            if lyric
            else ("音频文件 (" + ";".join("*" + ext for ext in sorted(EXTENSIONS)) + ")")
        )
        return self._window.create_file_dialog(
            FileDialog.OPEN, allow_multiple=not lyric, file_types=(pattern,)
        )

    def _note(self, id):
        return self._player.notes.setdefault(str(id), {})

    def _playlist(self, p):
        lib = self._lib
        action, pid, ids = p["action"], p.get("id"), p.get("ids")
        if ids and any(i < 0 for i in ids):
            raise ValueError("请先在「在线」页保存到音乐库")
        if action == "create":
            return lib.create_playlist(p["name"], p.get("rules"), track_ids=ids)
        if action == "saveQueue":
            with self._player.lock:
                if type(p.get("version")) is not int or self._player.queue_version != p["version"]:
                    raise ValueError("播放队列已变化，请重新保存")
                ids = [i for i in self._player.queue if i > 0]
            if not ids:
                raise ValueError("队列为空")
            return lib.create_playlist(p["name"], track_ids=ids)
        if action == "delete":
            return lib.delete_playlist(pid)
        if action == "add":
            return lib.add_to_playlist(pid, ids or lib.query_ids(p.get("opts")))
        if action == "remove":
            return lib.remove_from_playlist(pid, ids)
        if action == "edit":
            return lib.edit_playlist(pid, p["name"], p.get("rules"))

    def _window_action(self, action):
        if action == "close":
            if self._player.settings["tray"] and self._tray:
                self._window.hide()
            else:
                self._window.destroy()
            return
        if self._placement:
            return self._placement.action(action)
        return self._window_state()

    def _mix_lyrics(self, track, note, settings):
        # Read sidecars, manual corrections and already cached results only.
        override = note.get("file")
        doc, _ = resolve_source(track, override, self._online, note.get("preferOnline") is True)
        result = self._timing.apply(track, doc, override, dict(settings, offset=note.get("offset")))
        return dict(result, creditLines=credit_indices(track, result["lines"]))

    def _hold_analysis(self):
        # The prefetch thread and long decodes renew the monitor even if
        # WebView2 stops polling in the tray. status() only reads a sample.
        held = bool(self._placement and not self._pure and self._player.settings.get("deferAnalysis")
                    and self._gpu.status(True))
        if held:
            self._timing.mandarin_sessions.clear()
        return held

    def _analysis_deferred(self):
        if not self._hold_analysis():
            return False
        # The renderer may miss BOTH pressure edges while minimized. Notify
        # it once on recovery, and only when actual foreground work was held.
        self._analysis_waiting.set()
        return True

    def _window_state(self):
        if self._placement:
            mode = self._placement.status()
            visible = not (mode.get("hidden") or mode.get("minimized"))
            options = self._player.settings
            render = visible and (options.get("adaptiveGpu", True) or options.get("pauseVisuals"))
            analysis = options.get("deferAnalysis", False) and (visible or self._player._wanted or self._lyric_job)
            watch = not self._pure and bool(render or analysis)
            return dict(mode, gpuBusy=self._gpu.status(watch))
        return {"maximized": False, "fullscreen": False, "gpuBusy": False}

    def _summary(self):
        lib = self._lib
        lists = lib.playlists(covers=True)
        return dict(
            playlists=lists,
            stats=lib.stats(),
            folders=lib.folders(),
            excludedFolders=lib.excluded_folders(),
            scenes=lib.indexed_folder_ids(self._scenes),
        )

    @property
    def _pure(self):
        return self._player.settings.get("pureListening") is True

    def _status(self, *, meters=True):
        mode = self._window_state()
        options = self._player.settings
        busy = mode.get("gpuBusy", False)
        frozen = busy and options.get("pauseVisuals")
        held = busy and options.get("deferAnalysis")
        if self._analysis_waiting.is_set() and not held:
            self._analysis_waiting.clear()
            self._analysis_revision += 1
            self._lyric_revision += 1
        state = dict(self._player.status(meters=meters and not self._pure and not frozen),
                     scan=self._task, masterVolume=options.get("volume"), analysisRevision=self._analysis_revision,
                     mini=self._mini.status() if self._mini else None, **mode)
        job = self._lyric_job
        if (not self._pure and not held and job and job["phase"]
                and state["track"] and state["track"]["id"] == job["id"]):
            state["lyricJob"] = job.copy()
        return state

    @contextmanager
    def _lyric_progress(self, track_id, key=None):
        # Reuse the player's normal status updates. A late decoder can finish
        # without updating or clearing the progress of the next track.
        job = self._lyric_job = dict(id=track_id, key=key, phase=None)
        try:
            yield lambda phase: job.update(phase=phase)
        finally:
            if self._lyric_job is job:
                self._lyric_job = None

    def _translate(self, op, id, p):
        player = self._player
        if self._pure:
            return None
        # Resolve the track here, independent of model alignment. Never accept
        # source lyrics, track metadata or filenames from either webview.
        review = op == "lyricCredits"
        cloud = op != "localTranslations"
        with player.lock:
            options = {} if review else {k: player.settings[k] for k in _TRANSLATION_FIELDS}
            if cloud and not review:
                options["deepseekEffort"] = player.settings["deepseekEffort"]
            source = dict(player.notes.get(str(id), {}))
            if cloud:
                revision = self._cloud.revision
                metadata = {k: (player.cur or {}).get(k) for k in ("title", "artist", "album")}

        def selected():
            with player.lock:
                note = player.notes.get(str(id), {})
                if review and not review_enabled(player.settings):
                    return False
                return (not self._pure and not player.dead.is_set() and player.cur and player.cur["id"] == id
                        and (not cloud or (player.settings["deepseekTranslation"]
                             and (review or player.settings["translations"]) and revision == self._cloud.revision
                             and all(player.cur.get(k) == v for k, v in metadata.items())))
                        and all(player.settings[k] == v for k, v in options.items())
                        and all(note.get(k) == source.get(k) for k in ("file", "preferOnline")))

        if type(id) is not int or id < 0 or not p.get("key") or not selected():
            return None
        if not cloud and not any(options[k] and getattr(self._translation, name).status()["installed"]
                                 for k, name in _TRANSLATION_FIELDS.items()):
            return None
        doc = self._call("lyrics", {"id": id})
        if p["key"] != doc.get("timingKey"):
            return None
        if review:
            values = self._credits.review(metadata, doc, self._cloud, selected)
            return {"reviewedCredits": values} if selected() else None
        if cloud:
            refresh = p.get("refresh") is True
            result = self._cloud.apply(doc, metadata, selected, self._translation, options,
                                       refresh=refresh, feedback=p.get("feedback", "") if refresh else "",
                                       line=p.get("line") if refresh else None)
            if refresh and result and selected():
                self._lyric_revision += 1
        else:
            result = self._translation.apply(doc, options, selected)
        return result if selected() else None

    def _readings(self, op, id, p):
        player = self._player
        lib = self._lib
        if self._pure:
            return None
        # Resolve the local source ourselves. Don't accept arbitrary text,
        # file paths or translations from the renderer.
        doc = self._call("lyrics", {"id": id})
        if not p.get("key") or p["key"] != doc.get("timingKey"):
            if op == "saveJapaneseReadings":
                raise ValueError("歌词版本已变化，请重新打开读音校正")
            return None

        def current():
            with player.lock:
                return not self._pure and not player.dead.is_set() and player.cur and player.cur["id"] == id

        if op == "japaneseVoices":
            def listening():
                return (current() and not self._analysis_deferred() and player.settings["japaneseTiming"]
                        and player.settings["japaneseReading"] != "off")

            if not listening() or doc.get("analysisKey"):
                return None
            with self._prefetch.foreground():
                return self._timing.check_voices(lib.get(id), doc, listening, settings=player.settings)
        guide = self._timing.readings(doc)
        if op == "saveJapaneseReadings":
            if not current() or not guide["installed"] or not guide["japanese"]:
                raise ValueError("当前曲目或日语包已变化，请重新打开读音校正")
            self._timing.reading_store.save_manual(doc["timingKey"], p.get("edits"), guide["readings"])
            return self._timing.readings(doc)
        if (guide["installed"] and guide["japanese"] and player.settings["japaneseTiming"]
                and doc["synced"] and not doc.get("analysisKey") and not doc.get("readingRevision")):
            guide["checkVoice"] = True
        return guide

    def _timing_action(self, id, p):
        player = self._player
        lib = self._lib
        track = lib.get(id) if type(id) is int else None
        retry = p.get("action") == "rematch"
        automatic = p.get("action") == "auto" or retry
        if automatic and (self._pure or self._analysis_deferred()):
            return None
        if self._pure and p.get("action") in ("estimate", "words"):
            raise ValueError(LOCK_MESSAGE)
        with player.lock:
            if not track or not player.cur or player.cur["id"] != id:
                if automatic:
                    return
                raise ValueError("当前曲目已变化，请重新打开歌词对齐")
            note = player.notes.get(str(id), {})
            override, offset = note.get("file"), note.get("offset")
            preferred = note.get("preferOnline") is True
            revision = self._lyric_revision
            options = {k: player.settings[k] for k in (*TIMING_OPTIONS, "onlineLyrics")}
            options.update(offset=offset, preferOnline=preferred, pureListening=self._pure)

        def same_source(note):
            return note.get("file") == override and (note.get("preferOnline") is True) == preferred

        def still_current():
            with player.lock:
                current = player.notes.get(str(id), {})
                return ((not self._pure or p.get("action") in ("save", "reset"))
                        and not player.dead.is_set() and player.cur and player.cur["id"] == id
                        and (not automatic or not self._analysis_deferred())
                        and same_source(current)
                        and (current.get("offset") or 0) == (offset or 0)
                        and (not retry or (player.settings["onlineLyrics"] and not override
                                           and self._lyric_revision == revision
                                           and not current.get("offset")))
                        and all(player.settings[k] == options[k] for k in TIMING_OPTIONS))

        if automatic:
            if retry:
                if track["missing"] or Path(track["path"]).parent == self._scenes or not still_current():
                    return
                if load_lyrics(track["path"], duration=track["duration"])["lines"]:
                    return
                with self._prefetch.foreground():
                    if not self._timing.rematch(track, self._online, p.get("key"), options, still_current):
                        return
            else:
                with self._prefetch.foreground(p.get("key")), self._lyric_progress(id, p.get("key")) as progress:
                    self._timing.analyze(track, override, self._online, p.get("key"), options, still_current,
                                         progress=progress)
            if still_current():
                # Re-read corrections and preferences. Automatic work cannot
                # overwrite a manual save made while the decoder was running.
                doc = self._call("lyrics", {"id": id})
                if retry or doc.get("autoAligned"):
                    self._lyric_revision += 1
                return doc
            return
        # Audio decoding and analysis run off the UI thread without the
        # playback lock. Estimates are previews and do not change lyrics.
        with self._prefetch.foreground():
            result = self._timing.edit(track, override, self._online, dict(p, preferOnline=preferred),
                                       options, still_current)
        if p["action"] in ("estimate", "words"):
            with player.lock:
                if not player.cur or player.cur["id"] != id or not same_source(player.notes.get(str(id), {})):
                    raise ValueError("曲目或歌词已变化，请重新打开歌词对齐")
        if p["action"] in ("save", "reset"):
            with player.lock:
                note = player.notes.get(str(id), {})
                if same_source(note) and note.get("offset") == offset:
                    note.pop("offset", None)
                self._lyric_revision += 1
                player._schedule()
        return result

    def _match_online(self, id, p):
        player = self._player
        lib = self._lib
        if self._pure:
            return {"status": "disabled"}
        track = lib.get(id)
        refresh = p.get("refresh") is True
        choice = p.get("choice")
        manual = p.get("manual") is True and (refresh or type(choice) is int)
        with player.lock:
            if not track or not player.cur or player.cur["id"] != id or track["missing"] or Path(track["path"]).parent == self._scenes:
                return {"status": "unavailable"}
            if not refresh and choice is None and not player.settings["onlineLyrics"]:
                return {"status": "disabled"}
            note = player.notes.get(str(id), {})
            override = note.get("file")
            preferred = note.get("preferOnline") is True
            options = dict(player.settings, offset=note.get("offset"))
        # Disk and network reads must never hold the audio player's lock.
        local = load_lyrics(track["path"], override, track["duration"])
        if local["lines"] and not manual:
            return {"status": "local", "lyrics": self._call("lyrics", {"id": id})}

        def active():
            # A search can span several providers. Do not start the next
            # request after a track change, manual association or opt-out.
            with player.lock:
                current = player.notes.get(str(id), {})
                return (not self._pure and player.cur and player.cur["id"] == id
                        and (manual or not self._analysis_deferred())
                        and current.get("file") == override
                        and (current.get("preferOnline") is True) == preferred
                        and (refresh or choice is not None or player.settings["onlineLyrics"]))

        if not manual and self._analysis_deferred():
            return {"status": "deferred"}
        with self._prefetch.foreground(), self._lyric_progress(id) as progress:
            result = self._online.lookup(track, refresh=refresh, choice=choice,
                                         plain=p.get("plain") is True, query=p.get("query") if refresh else None,
                                         active=active, progress=progress)
        if not manual and not result.get("lyrics") and self._analysis_deferred():
            return {"status": "deferred"}
        if result.get("lyrics"):
            if manual and choice is not None and result.get("cached") is not False:
                with player.lock:
                    if not active():
                        return {"status": "unavailable"}
                    # Keep the previous local attachment for "useLocal".
                    note = self._note(id)
                    note["preferOnline"] = True
                    note.pop("offset", None)
                    player._schedule()
                result["lyrics"] = self._call("lyrics", {"id": id})
            elif result.get("cached") is not False:
                result["lyrics"] = self._timing.apply(track, result["lyrics"], override, options)
            if "creditLines" not in result["lyrics"]:
                result["lyrics"]["creditLines"] = credit_indices(track, result["lyrics"]["lines"])
                self._credits.annotate(track, result["lyrics"], player.settings)
            result["lyrics"].update(canSearchOnline=True, canSearch=not local["lines"])
            self._lyric_revision += 1
        return result

    def _lyrics(self, op, id, p):
        player = self._player
        lib = self._lib
        track = lib.get(id)
        if not track:
            raise ValueError("曲目已移除")
        path = self._dialog(lyric=True) if p.get("select") else None
        with player.lock:
            note = self._note(id)
            previous_file = note.get("file")
            if path:
                note["file"] = path[0]
            if p.get("reset"):
                note.pop("file", None)
            local_choice = path or p.get("reset") or p.get("useLocal")
            if local_choice and (note.pop("preferOnline", None) or
                                 Path(previous_file or "") != Path(note.get("file") or "")):
                note.pop("offset", None)
            if "offset" in p:
                note["offset"] = p["offset"]
            if op == "note" or local_choice:
                self._lyric_revision += 1
                player._schedule()
            settings = {k: note[k] for k in ("file", "offset") if k in note}
            preferred = note.get("preferOnline") is True
        if op == "note":
            return settings
        can_search = not track["missing"] and Path(track["path"]).parent != self._scenes
        source, has_local = resolve_source(track, settings.get("file"), self._online if can_search else None, preferred)
        options = dict(player.settings, offset=settings.get("offset"))
        doc = self._timing.apply(track, source, settings.get("file"), options)
        if not self._pure:
            self._timing.reading_revision(track, doc, settings.get("offset"))
        if (doc.get("analysisKey") or doc.get("rematchKey")) and self._analysis_deferred():
            doc.pop("analysisKey", None)
            doc.pop("rematchKey", None)
        if doc.get("analysisKey") and doc["analysisKey"] == self._prefetch.analyzing_key:
            doc["prefetching"] = True
        can_search = can_search and not self._pure
        result = dict(doc, canSearch=can_search and not has_local, canSearchOnline=can_search,
                      creditLines=credit_indices(track, doc["lines"]),
                      hideLyricCredits=options["hideLyricCredits"], **settings)
        if not self._pure:
            self._credits.annotate(track, result, options)
        return result

    def _configure(self, p):
        player = self._player
        with player.lock:
            if (self._pure or p.get("pureListening")) and LOCKED.intersection(p):
                raise ValueError(LOCK_MESSAGE)
            if "deepseekTranslation" in p:
                raise ValueError("请在歌词翻译中设置 DeepSeek")
            player.update(p)
            if p.get("pureListening") is True or p.get("labPulse") is False:
                self._pulse_request = None
            if "pureListening" in p:
                self._prefetch.invalidate()
                self._analysis_waiting.clear()
            if "pureListening" in p or p.get("translations") is False:
                self._cloud.revision += 1
            if {"pureListening", *TIMING_OPTIONS, "hideLyricCredits", "deepseekCredits",
                    "translations", "deepseekEffort", *_TRANSLATION_FIELDS} & p.keys():
                self._lyric_revision += 1
            settings = effective(player.settings)
        if "pureListening" in p:
            self._timing.sync_listening_mode(player.settings)
            if self._placement:
                self._placement.listening_mode(self._pure)
        if "artistPhotos" in p or "pureListening" in p:
            self._portraits.enable(settings["artistPhotos"])
        if {"mandarinTiming", "mandarinGpu", "autoAlignLyrics", "audioWordTiming"} & p.keys():
            self._timing.mandarin_sessions.clear()
        return settings

    def _waveform(self, id, p):
        player = self._player
        lib = self._lib

        def active():
            return not self._pure and player.cur and player.cur["id"] == id and not player.dead.is_set()

        with self._wave:
            if not active():
                return []
            track = lib.get(id)
            if track and player.cur and player.cur["id"] == id:
                if track.get("online"):
                    if is_buffering(Path(track["path"])):
                        return []
                    return waveform(track["path"], str(Path(track["path"]).parent / "wave"), rms=True, active=active,
                                    defer=self._analysis_deferred)
                samples, bpm = waveform_with_bpm(track["path"], str(self._home / "wave"), active=active,
                                                 defer=self._analysis_deferred)
                return {"samples": samples, "bpm": bpm} if p.get("withTempo") else samples
            return []

    def _pulse_analysis(self, id, p):
        # Only the current local track is eligible. A new request supersedes
        # any outstanding decode without blocking status or transport commands.
        token = p.get("token")
        if not isinstance(token, str) or not token:
            return {}
        if p.get("cancel"):
            if self._pulse_request == token:
                self._pulse_request = None
            return {}
        if type(id) is not int or id <= 0:
            return {}
        player = self._player

        def eligible():
            current = player.cur
            return (current and current["id"] == id and not current.get("online")
                    and player.settings.get("labPulse") and player._wanted
                    and not self._pure and not player.dead.is_set())

        if not eligible():
            return {}
        self._pulse_request = token

        def active():
            return self._pulse_request == token and eligible()

        with self._pulse:
            if not active():
                return {}
            track = self._lib.get(id)
            if not track or track.get("online"):
                return {}
            from .pulse import analyze_pulse

            return analyze_pulse(track["path"], str(self._home / "pulse"),
                                 active=active, defer=self._hold_analysis)

    def _browse(self, op, id, p):
        lib = self._lib
        if op == "selectedTracks":
            ids = lib.query_ids(p["opts"])
            positions = p["indices"]
            if (type(p.get("total")) is not int or len(ids) != p["total"] or
                    not isinstance(positions, list) or not positions or len(positions) > len(ids) or
                    any(type(i) is not int or not 0 <= i < len(ids) for i in positions) or
                    len(set(positions)) != len(positions)):
                raise ValueError("曲目列表已变化，请重新选择")
            return [ids[i] for i in positions]
        if op == "tracks":
            return lib.query(p)
        if op == "excludeFolder":
            folders = lib.exclude_folder(p.get("path"), p.get("exclude"))
            with self._mix_lock:
                self._mixed = None
            return folders
        if op == "discover":
            with self._mix_lock:
                if self._mixed is None:
                    order = lib.query_ids({"missing": False})
                    random.Random(date.today().isoformat()).shuffle(order)
                    self._mixed = order
                order = self._mixed
            start = max(0, p.get("offset", 0))
            return dict(
                total=len(order),
                items=[t for t in lib.get_many(order[start : start + p["limit"]]) if t],
            )
        if op == "groups":
            return lib.groups(p["kind"], p.get("search", ""), artist=p.get("artist"), artists=p.get("artists"),
                              lossless=p.get("lossless"), alpha=p.get("alpha", False), include_release=True)
        if op == "favoriteArtist":
            return lib.favorite_artist(p["name"], p["value"])
        if op == "albumAccent":
            if "color" not in p:
                raise ValueError("请选择专辑强调色或恢复自动取色")
            return lib.set_album_accent(id, p.get("albumKey"), p["color"])
        if op == "track":
            return lib.get(id)
        if op == "artistPortraits":
            names = self._portraits.names(p.get("names"))
            return self._portraits.get(lib.visible_artists(names), bool(p.get("big")),
                                       p.get("online") is True)
        if op == "covers":
            size = p.get("size", 760 if p.get("big") else 128)
            if type(size) is not int or size not in (128, 320, 480, 760):
                raise ValueError("不支持的封面尺寸")
            # Large print is only for the playing track. Grid requests always
            # use the thumbnail budget, even with a poster flag or a stale ID.
            poster = False
            if len(p["ids"]) == 1 and not self._pure:
                if p.get("poster") is True:
                    current = self._player.cur
                    poster = bool(current and current["id"] == p["ids"][0])
                elif p.get("liquid") is True:
                    poster = self._player.settings.get("labLiquid")
            res = {}
            for i in p["ids"][:60]:
                path = lib.cover(i, poster=True) if poster else lib.cover(i, size)
                res[i] = Path(path).as_uri() if path else None
            return res

    def _call(self, op, p):
        lib, player = self._lib, self._player
        id = p.get("id")
        if op == "vocalPack":
            pack = self._timing.english_pack.vocals
            if p.get("action") == "install":
                if self._pure:
                    raise ValueError(LOCK_MESSAGE)
                return pack.install()
            return pack.status()
        if op == "vocals":
            with player.lock:
                player._sync()
                track = player.cur
                if not track or type(id) is not int or id != track["id"]:
                    raise ValueError("歌曲已切换，请重新选择")
                if self._pure:
                    raise ValueError(LOCK_MESSAGE)
                if track.get("online") and is_buffering(Path(track["path"])):
                    raise ValueError("音频还在缓冲，完成后就能使用伴奏跟唱")
                pack = self._timing.english_pack.vocals
                level = p.get("level")
                if level != 100 and not pack.status()["installed"]:
                    raise ValueError("请先下载人声分离模型")
                runtime = self._timing.english_gpu.runtime if player.settings.get("englishGpu") else None
                return player.engine.set_vocals(track["path"], level, pack, runtime)
        if op == "bili":
            return self._online_audio(p)
        if op == "backup":
            return self._backup.invoke(p)
        if op == "lyricPin":
            return save_pin(lib, p, effective(player.settings))
        if op in _RECOGNITION_PACKS or op in _TRANSLATION_PACKS:
            if self._pure and p.get("action") == "install":
                raise ValueError(LOCK_MESSAGE)
            pack = (getattr(self._translation, _TRANSLATION_PACKS[op]) if op in _TRANSLATION_PACKS
                    else getattr(self._timing, _RECOGNITION_PACKS[op]))
            return pack.install() if p.get("action") == "install" else pack.status()
        if op == "translationKey":
            if self._pure:
                raise ValueError(LOCK_MESSAGE)
            result = self._cloud.configure(player, p)
            self._lyric_revision += 1
            return result
        if op in ("localTranslations", "translateLyrics", "lyricCredits"):
            return self._translate(op, id, p)
        if op in ("japaneseReadings", "saveJapaneseReadings", "japaneseVoices"):
            return self._readings(op, id, p)
        if op == "defaultPlayer":
            from .file_associations import configure_default_player

            configure_default_player()
            return True
        if type(id) is int and id < 0:
            if op == "lyrics" and not p.get("select"):
                return dict(lines=[], synced=False, source="", canSearch=False, canSearchOnline=False)
            if op in ("albumAccent", "favorite", "edit", "remove", "reveal", "note",
                      "lyrics", "onlineLyrics", "lyricTiming"):
                raise ValueError("请先在「在线」页保存到音乐库")
        if op == "init":
            return dict(
                summary=self._summary(),
                settings=effective(player.settings),
                deepseekKeySet=self._cloud.secret.exists(),
                installedTranslations=[op for op, name in _TRANSLATION_PACKS.items()
                                       if getattr(self._translation, name).status()["installed"]],
                albumAccents=lib.album_accents(),
                lyricPins=load_pins(lib),
                artistPortraits=True,
                state=self._status(),
                development=self._development,
            )
        if op == "summary":
            return self._summary()
        if op == "status":
            if p.get("standby"):
                mode = self._window_state()
                if mode.get("hidden") or mode.get("minimized"):
                    # The main renderer owns lyric matching for the mini strip.
                    # Wake it only on a track/playback change, without meters.
                    if self._mini and self._mini.status().get("visible"):
                        current = self._status(meters=False)
                        track = current.get("track") or {}
                        if track.get("id") != p.get("trackId") or current["playing"] != p.get("playing"):
                            return current
                    return {"standby": True}
            return self._status()
        if op == "mini":
            if not self._mini:
                raise ValueError("请重启客户端以启用桌面迷你播放条")
            if p.get("action") == "preferences":
                options = self._mini.action({"action": "restore"})
                self._window.run_js("void openMiniSettings()")
                return options
            return self._mini.action(p)
        if op == "miniStatus":
            state = player.status(meters=False)
            settings = effective(player.settings)
            return dict(track=state["track"], playing=state["playing"], position=state["position"],
                        fadingOut=state.get("fadingOut", False),
                        volume=settings["volume"], motion=settings["motion"], accent=settings["accent"],
                        pureListening=self._pure,
                        coverAccent=settings["coverAccent"],
                        deepseekTranslation=settings["deepseekTranslation"] and settings["translations"],
                        mini=self._mini.status() if self._mini else None,
                        lyricRevision=self._lyric_revision + self._prefetch.pack_revision + self._credits.revision
                        + self._translation.ja_pack.revision + self._translation.en_pack.revision)
        if op in _BROWSE_OPS:
            return self._browse(op, id, p)
        if op == "queue":
            with player.lock:
                start = max(0, int(p.get("offset", 0)))
                limit = min(80, max(1, int(p.get("limit", 80))))
                ids = player.queue[start : start + limit]
                total = len(player.queue)
                version = player.queue_version
                interludes = [i for i in range(start, start + len(ids)) if player.is_interlude(i)]
            return dict(total=total, items=lib.get_many(ids), version=version, interludes=interludes)
        if op == "control":
            player.command(p["action"], p.get("value"))
        elif op == "changeQueue":
            player.change_queue(p["action"], p.get("value"), p.get("version"))
        elif op == "insertAlbum":
            if not p.get("album"):
                raise ValueError("没有可插播的专辑")
            ids = lib.query_ids(dict(album=p["album"], releaseKey=p.get("releaseKey"), sort="album", missing=False))
            if not ids:
                raise ValueError("专辑中没有可播放的曲目")
            player.insert_album(ids, p.get("version"))
        elif op == "playArtist":
            player.play_artist(p.get("opts"), id, p.get("random", False))
        elif op == "playAlbum":
            player.play_album(p.get("opts"), id, p.get("random", False))
        elif op == "start":
            player.start(p.get("opts", {}), id, p.get("random", False), ordered=p.get("ordered") is True)
        elif op == "config":
            return self._configure(p)
        elif op == "devices":
            return dict(
                devices=player.engine.devices(), smtc=bool(player.media and player.media.available)
            )
        elif op == "playlist":
            return self._playlist(p)
        elif op in ("favorite", "edit"):
            track = lib.favorite(id, p["value"]) if op == "favorite" else lib.edit(id, p["fields"])
            with player.lock:
                if player.cur and player.cur["id"] == id:
                    player.cur = track
                    player._schedule()
            return track
        elif op == "remove":
            if self._task["busy"]:
                raise ValueError("请等待扫描完成")
            if "folder" in p and p["folder"] in lib.folders():
                lib.remove_folder(p["folder"])
            elif p.get("scenes"):
                lib.remove(lib.indexed_folder_ids(self._scenes))
            elif id:
                lib.remove([id])
            with self._mix_lock:
                self._mixed = None
            player.reconcile()
        elif op == "scan":
            mode = p.get("mode")
            if mode == "refresh":
                paths = lib.folders()
                if not paths:
                    raise ValueError("还没有添加文件夹")
            elif mode == "scenes":
                folder = self._scenes
                paths = [str(folder / f.name) for f in sorted(SCENES.glob("*.flac"))]
                return self._scan(paths, cache_scenes=folder != SCENES)
            else:
                paths = self._dialog(folder=mode == "folder")
            return self._scan(paths)
        elif op == "reveal":
            path = Path(lib.get(id)["path"])
            if path.is_file():
                subprocess.Popen(["explorer.exe", "/select,", str(path)])
            else:
                raise ValueError("文件不在原位置")
            return
        elif op == "wave":
            return self._waveform(id, p)
        elif op == "pulse":
            return self._pulse_analysis(id, p)
        elif op == "lyricTiming":
            return self._timing_action(id, p)
        elif op == "onlineLyrics":
            return self._match_online(id, p)
        elif op in ("lyrics", "note"):
            return self._lyrics(op, id, p)
        elif op == "window":
            return self._window_action(p["action"])
        else:
            raise ValueError("不支持的请求")
        return self._status()

    def invoke(self, op, params=None):
        try:
            return {"data": self._call(op, params or {})}
        except Exception as exc:
            if op in ("translationKey", "translateLyrics", "lyricCredits"):
                # Never log a credential or echo a raw transport exception.
                return {"error": translation_error(exc)}
            logging.exception("Command %s", op)
            return {"error": str(exc)}
