"""Native file selection and a single, progress-reporting profile job per player."""

from datetime import datetime
from hashlib import sha256
import sqlite3
import threading
from zipfile import BadZipFile, ZipFile

from . import profile_archive as archive, profile_restore as restore


class Backup:
    def __init__(self, api):
        self.api = api
        self.home = api._home
        self.lock = threading.Lock()
        self.status = {}
        self.source = None
        self.folders = set()
        restore.on_startup(self.home)

    def _progress(self, label, progress):
        self.status = dict(label=label, progress=progress)

    def _dialog(self, action):
        from webview import FileDialog
        dialog = self.api._window.create_file_dialog
        types = ("OTORA 备份 (*.otora)",)
        if action == "folder":
            choice = dialog(FileDialog.FOLDER, allow_multiple=False)
        elif action == "inspect":
            choice = dialog(FileDialog.OPEN, allow_multiple=False, file_types=types)
        else:
            name = datetime.now().strftime("OTORA-%Y%m%d-%H%M%S.otora")
            choice = dialog(FileDialog.SAVE, save_filename=name, file_types=types)
        if not choice:
            return None
        path = archive.local_path(choice if isinstance(choice, str) else choice[0])
        if action == "export" and path.suffix.lower() != ".otora":
            path = path.with_name(path.name + ".otora")
            if path.exists():
                raise ValueError("同名备份已存在，请重新选择文件名。")
        return path

    def invoke(self, request):
        action = request.get("action")
        if action == "progress":
            return self.status
        if not self.lock.acquire(blocking=False):
            raise ValueError("正在处理另一个备份或迁移任务。")
        try:
            self.status = {}
            return self._run(action, request)
        except (BadZipFile, sqlite3.DatabaseError, EOFError, NotImplementedError) as exc:
            raise ValueError("备份或数据库无效，请检查文件是否完整。") from exc
        finally:
            self.lock.release()

    def _run(self, action, request):
        if action == "info":
            return {**archive.inventory(self.home), **restore.state(self.home)}
        if action == "cancel":
            if request.get("confirmed") is not True:
                raise ValueError("请确认撤销。")
            restore.cancel(self.home)
            return dict(restart=False)
        if action in ("inspect", "folder", "export"):
            path = self._dialog(action)
            if not path:
                return None
            if action == "folder":
                self.folders.add(path)
                return str(path)
            if action == "inspect":
                with ZipFile(path) as z:
                    meta = archive.inspect(z)
                    self.source = path, sha256(z.read("otora.json")).digest()
                del meta["files"]
                return dict(meta, name=path.name)
        if action in ("export", "relocate"):
            if not self.api._gate.acquire(blocking=False):
                raise ValueError("曲库正在更新，请稍后重试。")
            try:
                player = self.api._player
                with player.lock:
                    if not player._session.writable:
                        raise ValueError("无法保存当前播放记录，请检查数据目录后重试。")
                    player._sync()
                    player._store_time()
                    player._save()
                if action == "export":
                    return archive.export(self.home, path, request.get("groups"), self._progress)
                return restore.stage(self.home, request, None, self.folders, self._progress)
            finally:
                self.api._gate.release()
        if action in ("restore", "rollback"):
            return restore.stage(self.home, request, self.source, self.folders, self._progress)
        raise ValueError("未知的备份操作")
