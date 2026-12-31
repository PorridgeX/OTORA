"""One user-initiated online operation at a time, independent of library playback."""

import logging
import subprocess
import threading
from concurrent.futures import CancelledError
from pathlib import Path
from tempfile import TemporaryDirectory

from . import bili_export as export
from . import bili_source as src
from .bili_buffer import GrowingFile

log = logging.getLogger(__name__)


class BiliOnline:
    def __init__(self, home, lib, player, index):
        self.lib, self.player, self.index = lib, player, index
        self._preference = Path(home) / "online-folder.txt"
        self._root = None
        self._lock = threading.Lock()
        self._worker = None
        self._cancel = threading.Event()
        self._closed = False
        self._job = dict(serial=0, busy=False)
        self._video = self._cover = self._saved = self._temp = None
        self._token = 0
        self._cache = {}
        self._previews = {}

    @property
    def root(self):
        if self._root is None:
            try:
                folder = Path(self._preference.read_text(encoding="utf8").strip())
                if folder.is_absolute():
                    self._root = folder
            except (OSError, ValueError):
                pass
            if not self._root:
                roots = self.lib.folders()
                self._root = Path(roots[0]) if len(roots) == 1 else Path.home() / "Music" / "OTORA"
        return self._root

    def target(self, artist):
        name = export.safe_name(artist)
        return self.root if self.root.name.casefold() == name.casefold() else self.root / name

    def choose(self, folders):
        with self._lock:
            if folders:
                if self._job["busy"]:
                    raise ValueError("请先等待当前任务结束")
                root = Path(folders[0]).resolve(strict=True)
                if not root.is_dir():
                    raise ValueError("请选择有效的音乐目录")
                self._preference.write_text(str(root), encoding="utf8")
                self._root = root
            return str(self.root)

    def command(self, params):
        action = params.get("action")
        with self._lock:
            if action == "target":
                artist = params.get("artist", "")
                target = self.target(artist) if artist else self.root
                title = params.get("title")
                if artist and title and params.get("format") in ("m4a", "mp3"):
                    return str(target / (export.file_stem(target, title) + "." + params["format"]))
                return str(target)
            if action == "reveal":
                if not self._saved or not self._saved.is_file():
                    raise ValueError("找不到刚才保存的文件")
                subprocess.Popen(["explorer.exe", "/select,", str(self._saved)])
                return
            if action in ("status", "cancel"):
                if params.get("serial") != self._job["serial"]:
                    raise ValueError("该任务已结束")
                if action == "cancel" and self._job["busy"]:
                    self._cancel.set()
                return self._job.copy()
            if action not in ("lookup", "listen", "audio", "cover"):
                raise ValueError("未知在线操作")
            if self._closed or self._job["busy"]:
                raise ValueError("请等待当前任务完成，或先取消")
            if action != "lookup" and (not self._video or params.get("token") != self._token):
                raise ValueError("请重新解析链接")
            self._cancel = threading.Event()
            self._job = dict(serial=self._job["serial"] + 1, busy=True, phase="正在准备", progress=None)
            self._worker = threading.Thread(
                target=self._work, args=(action, params.copy()), daemon=True, name="Online audio"
            )
            self._worker.start()
            return self._job.copy()

    def _report(self, phase, progress=None):
        with self._lock:
            self._job.update(phase=phase, progress=progress)

    def _work(self, action, params):
        try:
            src.check_cancel(self._cancel)
            if not self._temp:
                self._temp = TemporaryDirectory(prefix="OTORA-online-", ignore_cleanup_errors=True)
            result = self._lookup(params) if action == "lookup" else self._process(action, params)
        except CancelledError:
            result = dict(cancelled=True, phase="已取消")
        except (src.BiliError, src.LinkError, export.ExportError) as exc:
            result = dict(error=str(exc), limited=isinstance(exc, src.AccessLimited))
        except OSError:
            log.exception("Online file operation")
            result = dict(error="无法读写文件，请检查磁盘空间和保存目录的权限。")
        except Exception:
            log.exception("Online operation")
            result = dict(error="操作失败，请检查链接或重试。")
        with self._lock:
            self._job.update(busy=False, **result)
            cleanup = self._closed
        if cleanup and self._temp:
            self._temp.cleanup()

    def _lookup(self, p):
        self._report("正在解析 B 站链接")
        link = src.parse_link(p.get("link", ""))
        src.check_cancel(self._cancel)
        video = src.lookup(link)
        video.part(link.page)
        src.check_cancel(self._cancel)
        self._report("正在读取封面")
        cover = src.cover_bytes(video.image)
        src.check_cancel(self._cancel)
        self._token += 1
        image = Path(self._temp.name, f"art-{self._token}.jpg")
        if cover:
            image.write_bytes(cover)
        self._video, self._cover = video, image if cover else None
        self._prune()
        return dict(phase="解析完成", video=dict(
            token=self._token, title=video.title, artist=video.author, bvid=video.bvid,
            cover=image.as_uri() if cover else "", page=link.page,
            parts=[dict(name=part.name, seconds=part.seconds) for part in video.parts],
        ))

    def _prune(self, keep=None):
        # Keep only the playing file and the most recently requested part.
        with self.player.lock:
            active = set(self.player.queue)
        files = {self._cover, keep}
        for tid, pair in list(self._previews.items()):
            if tid in active:
                files.update(pair)
            else:
                self.lib.forget_preview(tid)
                del self._previews[tid]
        self._cache = {k: v for k, v in self._cache.items() if v[0] in files}
        for path in Path(self._temp.name).iterdir():
            if path not in files and path.is_file():
                try:
                    path.unlink()
                except OSError:
                    pass  # WebView or the outgoing decoder may still be reading it.

    def _process(self, action, p):
        page = p.get("page", 1)
        self._video.part(page)
        title, artist = (str(p.get(k) or "").strip()[:256] for k in ("title", "artist"))
        if not title or not artist:
            raise src.BiliError("请填写曲名和歌手")
        src.check_cancel(self._cancel)
        if action == "listen":
            _, preview = self._media(page, title, artist, True)
            return dict(phase="已在底栏播放", preview=preview)
        folder = self.target(artist)
        if not folder.resolve().is_relative_to(self.root.resolve()):
            raise src.BiliError("歌手目录指向保存位置之外，请更换目录")
        cover = self._cover.read_bytes() if self._cover else b""
        if action == "cover":
            self._saved = export.save_cover(cover, folder, title)
            return dict(phase="封面已保存", file=self._saved.name)
        fmt = p.get("format", "m4a")
        if fmt not in ("m4a", "mp3"):
            raise src.BiliError("请选择 M4A 或 MP3 格式")
        export.file_stem(folder, title)  # Check the destination before requesting media.
        path, _ = self._media(page, title, artist, False)
        self._report("正在写入音频", 0.75)
        self._saved = export.save_audio(
            path, folder, title=title, artist=artist, cover=cover,
            fmt=fmt, cancel=self._cancel, report=lambda value: self._report("正在写入音频", .75 + .24 * value),
        )
        self._report("正在添加到音乐库", .99)
        try:
            track_id = self.index(self._saved)
        except Exception:
            log.exception("Index saved audio")
            track_id = None
        return dict(phase="已保存到音乐库" if track_id else "已保存文件，请手动导入音乐库",
                    file=self._saved.name, trackId=track_id, progress=1)

    def _media(self, page, title, artist, listen):
        key = self._video.bvid, self._video.part(page).cid
        preview = None
        with self.player.lock:
            previous = self.player.cur

        def play():
            nonlocal preview
            src.check_cancel(self._cancel)
            with self.player.lock:
                if self.player.cur is not previous:
                    raise CancelledError  # The user already selected another song.
                preview = self.lib.register_preview(
                    path, title=title, artist=artist, duration=duration, cover=self._cover,
                )
                self._previews[preview] = (path, self._cover)
                self.player.play_preview(preview)

        if key in self._cache:
            path, duration = self._cache[key]
            if listen:
                play()
            self._prune(path)
            return path, preview

        self._prune()
        self._report("正在获取音轨")
        tracks = src.get_tracks(self._video, page)
        duration = tracks.duration
        src.check_cancel(self._cancel)
        path = Path(self._temp.name, f"media-{self._job['serial']}.mp4")
        buffer = GrowingFile(path, duration=duration) if listen and tracks.audio else None

        def progress(done, total):
            if buffer:
                buffer.advance(done, total)
                # Prime roughly three seconds at the actual bitrate. A fixed
                # 192 KiB costs twelve seconds of data on common 128 kbps AAC.
                prime = 192 * 1024
                if total and duration > 0:
                    prime = min(prime, max(64 * 1024, 3 * total / duration))
                if preview is None and done >= prime and (not total or done < total):
                    play()
            phase = "正在播放 · 继续缓冲" if preview else ("正在缓冲" if listen else "正在下载")
            self._report(phase, (done / total) * (1 if listen else .75) if total else None)

        try:
            src.download(tracks.audio or tracks.combined, path, tracks.referer, self._cancel, progress)
            src.check_cancel(self._cancel)
            if buffer:
                buffer.finish()
                buffer = None
            if listen and preview is None:
                play()
        except Exception:
            if buffer:
                buffer.finish(failed=True)
            if preview is not None and not self._closed:
                self.player.cancel_preview(preview)
            self._prune()
            raise
        self._cache[key] = path, duration
        self._prune(path)
        return path, preview

    def stop(self):
        with self._lock:
            self._closed = True
            self._cancel.set()

    def close(self):
        self.stop()
        if self._worker:
            self._worker.join(timeout=2)
            if self._worker.is_alive():
                return  # The worker will clean up after the outstanding read returns.
        if self._temp:
            self._temp.cleanup()
