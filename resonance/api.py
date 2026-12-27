"""Narrow native bridge. The renderer names tracks by database ID."""

import logging
import random
import shutil
import subprocess
import sys
import threading
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from .library import EXTENSIONS, Library
from .lyrics import load_lyrics
from .online_lyrics import OnlineLyrics
from .player import Player
from .portraits import ArtistPortraits
from .waveform import waveform

ROOT = Path(__file__).resolve().parents[1]
SCENES = ROOT / "assets" / "scenes"


class DesktopAPI:
    def __init__(self, home, media=True):
        self._home = Path(home)
        new = not (self._home / "library.sqlite3").exists()
        self._lib = Library(str(home))
        self._online = OnlineLyrics(self._home)
        self._window = None
        self._development = False
        self._task = {"serial": 0, "busy": False}
        self._gate = threading.Lock()
        self._wave = threading.Semaphore(1)
        self._placement = None
        self._tray = None
        self._mini = None
        self._lyric_revision = 0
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
        self._portraits = ArtistPortraits(self._home, self._player.settings.get("artistPhotos", False))

    def _bind(self, window):
        from .window import WindowController

        self._window = window
        self._placement = WindowController(window)

        def drop(event):
            paths = [
                item.get("pywebviewFullPath") for item in event.get("dataTransfer", {}).get("files", [])
            ]
            self._scan([path for path in paths if path])

        def ready():
            window.dom.document.on("drop", drop)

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

    def _scan(self, paths, *, cache_scenes=False):
        if not paths:
            return False
        if not self._gate.acquire(False):
            raise ValueError("上一次扫描仍在进行")
        serial = self._task["serial"] + 1
        self._task = dict(busy=True, serial=serial, scanned=0)

        def work():
            def progress(info):
                self._task = dict(info, serial=serial, busy=True)

            try:
                if cache_scenes:
                    self._cache_scenes()
                report = self._lib.scan(paths, progress)
                with self._mix_lock:
                    self._mixed = None
                self._player.reconcile()
                self._task = dict(report, serial=serial, busy=False)
            except Exception as exc:
                logging.exception("Import")
                self._task = dict(serial=serial, busy=False, failed=1, errors=[str(exc)])
            finally:
                self._gate.release()

        threading.Thread(target=work, name="Index media", daemon=True).start()
        return True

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
        if action == "create":
            return lib.create_playlist(p["name"], p.get("rules"), track_ids=ids)
        if action == "saveQueue":
            with self._player.lock:
                if type(p.get("version")) is not int or self._player.queue_version != p["version"]:
                    raise ValueError("播放队列已变化，请重新保存")
                ids = self._player.queue[:]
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

    def _window_state(self):
        if self._placement:
            return self._placement.status()
        return {"maximized": False, "fullscreen": False}

    def _summary(self):
        lib = self._lib
        lists = lib.playlists()
        for row in lists:
            first = lib.query({"playlist": row["id"], "limit": 1})["items"]
            row["coverId"] = first[0]["id"] if first else 0
        return dict(
            playlists=lists,
            stats=lib.stats(),
            folders=lib.folders(),
            excludedFolders=lib.excluded_folders(),
            scenes=lib.indexed_folder_ids(self._scenes),
        )

    def _status(self):
        return dict(self._player.status(), scan=self._task, masterVolume=self._player.settings.get("volume"),
                    mini=self._mini.status() if self._mini else None, **self._window_state())

    def _call(self, op, p):
        lib, player = self._lib, self._player
        id = p.get("id")
        if op == "init":
            return dict(
                summary=self._summary(),
                settings=player.settings,
                albumAccents=lib.album_accents(),
                artistPortraits=True,
                state=self._status(),
                development=self._development,
            )
        if op == "summary":
            return self._summary()
        if op == "status":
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
            state = player.status()
            settings = player.settings
            return dict(track=state["track"], playing=state["playing"], position=state["position"],
                        fadingOut=state.get("fadingOut", False),
                        volume=settings["volume"], motion=settings["motion"], accent=settings["accent"],
                        coverAccent=settings["coverAccent"],
                        mini=self._mini.status() if self._mini else None, lyricRevision=self._lyric_revision)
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
                items=[t for i in order[start : start + p["limit"]] if (t := lib.get(i))],
            )
        if op == "groups":
            return lib.groups(p["kind"], p.get("search", ""), artists=p.get("artists"),
                              lossless=p.get("lossless"), alpha=p.get("alpha", False))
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
            res = {}
            for i in p["ids"][:60]:
                path = lib.cover(i, 760 if p.get("big") else 128)
                res[i] = Path(path).as_uri() if path else None
            return res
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
            ids = lib.query_ids(dict(album=p["album"], sort="album", missing=False))
            if not ids:
                raise ValueError("专辑中没有可播放的曲目")
            player.insert_album(ids, p.get("version"))
        elif op == "playArtist":
            player.play_artist(p.get("opts"), id, p.get("random", False))
        elif op == "playAlbum":
            player.play_album(p.get("opts"), id, p.get("random", False))
        elif op == "start":
            player.start(p.get("opts", {}), id, p.get("random", False))
        elif op == "config":
            player.update(p)
            if "artistPhotos" in p:
                self._portraits.enable(player.settings["artistPhotos"])
            return player.settings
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
            with self._wave:
                track = lib.get(id)
                if track and player.cur and player.cur["id"] == id:
                    return waveform(track["path"], str(self._home / "wave"), rms=True)
                return []
        elif op == "onlineLyrics":
            track = lib.get(id)
            refresh = p.get("refresh") is True
            choice = p.get("choice")
            with player.lock:
                if not track or not player.cur or player.cur["id"] != id or track["missing"] or Path(track["path"]).parent == self._scenes:
                    return {"status": "unavailable"}
                if not refresh and choice is None and not player.settings["onlineLyrics"]:
                    return {"status": "disabled"}
                override = player.notes.get(str(id), {}).get("file")
            # Disk and network reads must never hold the audio player's lock.
            local = load_lyrics(track["path"], override, track["duration"])
            if local["lines"]:
                return {"status": "local", "lyrics": local}

            def active():
                # A search can span several providers. Do not start the next
                # request after a track change, manual association or opt-out.
                with player.lock:
                    return (player.cur and player.cur["id"] == id
                            and player.notes.get(str(id), {}).get("file") == override
                            and (refresh or choice is not None or player.settings["onlineLyrics"]))

            result = self._online.lookup(track, refresh=refresh, choice=choice,
                                         plain=p.get("plain") is True, query=p.get("query") if refresh else None,
                                         active=active)
            if result.get("lyrics"):
                self._lyric_revision += 1
            return result
        elif op in ("lyrics", "note"):
            track = lib.get(id)
            if not track:
                raise ValueError("曲目已移除")
            path = self._dialog(lyric=True) if p.get("select") else None
            with player.lock:
                note = self._note(id)
                if path:
                    note["file"] = path[0]
                if p.get("reset"):
                    note.pop("file", None)
                if "offset" in p:
                    note["offset"] = p["offset"]
                if op == "note" or path or p.get("reset"):
                    self._lyric_revision += 1
                    player._schedule()
                settings = {k: note[k] for k in ("file", "offset") if k in note}
            if op == "note":
                return settings
            local = load_lyrics(track["path"], settings.get("file"), track["duration"])
            can_search = not local["lines"] and not track["missing"] and Path(track["path"]).parent != self._scenes
            if can_search:
                local = self._online.cached(track) or local
            return dict(local, canSearch=can_search, **settings)
        elif op == "window":
            return self._window_action(p["action"])
        else:
            raise ValueError("不支持的请求")
        return self._status()

    def invoke(self, op, params=None):
        try:
            return {"data": self._call(op, params or {})}
        except Exception as exc:
            logging.exception("Command %s", op)
            return {"error": str(exc)}
