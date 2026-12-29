"""Store the DeepSeek API key separately from preferences and disposable caches."""

import ctypes as ct
import re
from functools import cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

_KEY = re.compile(r"sk-[A-Za-z0-9_-]{12,256}")
_MAX_BYTES = 64 * 1024
_LOCK = Lock()
_UI_FORBIDDEN = 1


class _Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]


@cache
def _functions(decrypt: bool):
    # Load only system DLLs, and only when the optional feature is used.
    crypt = ct.WinDLL("crypt32.dll", winmode=0x800)
    free = ct.WinDLL("kernel32.dll", winmode=0x800).LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [ct.POINTER(_Blob), ct.c_void_p, ct.c_void_p, ct.c_void_p,
                          ct.c_void_p, ct.c_uint32, ct.POINTER(_Blob)]
    operation.restype = ct.c_int
    return operation, free


def _dpapi(data: bytes, *, decrypt: bool) -> bytes:
    operation, free = _functions(decrypt)
    buffer = ct.create_string_buffer(data)
    source = _Blob(len(data), ct.addressof(buffer))
    result = _Blob()
    try:
        # No CRYPTPROTECT_LOCAL_MACHINE flag. Protection belongs to the current user.
        if not operation(ct.byref(source), None, None, None, None, _UI_FORBIDDEN, ct.byref(result)):
            raise OSError
        if not result.data or not 0 < result.size <= _MAX_BYTES:
            raise OSError
        return ct.string_at(result.data, result.size)
    finally:
        ct.memset(source.data, 0, source.size)
        if result.data:
            ct.memset(result.data, 0, result.size)
            free(result.data)


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        temp.replace(path)
    except OSError:
        if temp is not None:
            temp.unlink(missing_ok=True)
        raise


def validate_key(key: str) -> str:
    key = key.strip(" ") if isinstance(key, str) else ""
    if not _KEY.fullmatch(key):
        raise ValueError("请输入有效的 DeepSeek API Key（以 sk- 开头）")
    return key


class TranslationSecret:
    def __init__(self, home):
        self.path = Path(home) / "deepseek.dpapi"

    def exists(self) -> bool:
        try:
            return self.path.is_file()
        except OSError:
            return False

    def read(self) -> str:
        try:
            with _LOCK, self.path.open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return ""
        except OSError:
            raise ValueError("无法读取 DeepSeek API Key，请检查文件权限") from None
        try:
            if not 0 < len(data) <= _MAX_BYTES:
                raise ValueError
            key = _dpapi(data, decrypt=True).decode("ascii")
            if not _KEY.fullmatch(key):
                raise ValueError
            return key
        except (OSError, AttributeError, ct.ArgumentError, ValueError):
            raise ValueError("当前 Windows 账户无法解密 DeepSeek API Key，请重新填写") from None

    def save(self, key: str) -> None:
        key = validate_key(key)
        try:
            data = _dpapi(key.encode("ascii"), decrypt=False)
        except (OSError, AttributeError, ct.ArgumentError, ValueError):
            raise ValueError("Windows 无法加密 DeepSeek API Key，未保存") from None
        try:
            with _LOCK:
                _write(self.path, data)
        except OSError:
            raise ValueError("无法保存 DeepSeek API Key，请检查文件权限或磁盘空间") from None

    def clear(self) -> None:
        try:
            with _LOCK:
                self.path.unlink(missing_ok=True)
        except OSError:
            raise ValueError("无法清除 DeepSeek API Key，请检查文件权限") from None
