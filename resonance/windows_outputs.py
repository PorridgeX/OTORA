"""Read live Windows render endpoints independently of PortAudio's startup list."""

import ctypes as c
import os
import struct
from contextlib import contextmanager
from functools import lru_cache
from uuid import UUID

_PTR = c.c_void_p
_CLSID_ENUMERATOR = UUID("bcde0395-e52f-467c-8e3d-c4579291692e").bytes_le
_IID_ENUMERATOR = UUID("a95664d2-9614-4f35-a746-de8db63617e6").bytes_le
# PROPERTYKEYs consist of a GUID followed by a DWORD.
_FRIENDLY_NAME = struct.pack("<16sI", UUID("a45c254e-df1c-4efd-8020-67d146a850e0").bytes_le, 14)
_DEVICE_FORMAT = struct.pack("<16sI", UUID("f19f064d-082c-4e27-bc73-6882a1bb8e4c").bytes_le, 0)
_RPC_E_CHANGED_MODE = -2147417850
_E_NOTFOUND = -2147023728


class _Blob(c.Structure):
    _fields_ = [("size", c.c_uint32), ("data", _PTR)]


class _Value(c.Union):
    _fields_ = [("text", c.c_wchar_p), ("blob", _Blob)]


class _PropVariant(c.Structure):
    _fields_ = [("type", c.c_ushort), ("reserved", c.c_ushort * 3), ("value", _Value)]


if os.name == "nt":
    _ole = c.WinDLL("ole32")
    _ole.CoInitializeEx.argtypes = [_PTR, c.c_uint32]
    _ole.CoUninitialize.restype = None
    _ole.CoCreateInstance.argtypes = [_PTR, _PTR, c.c_uint32, _PTR, c.POINTER(_PTR)]
    _ole.CoTaskMemFree.argtypes = [_PTR]
    _ole.CoTaskMemFree.restype = None
    _ole.PropVariantClear.argtypes = [c.POINTER(_PropVariant)]


def _check(hr):
    if hr < 0:
        raise OSError(hr, f"Windows 音频设备查询失败 (0x{hr & 0xffffffff:08x})")


@contextmanager
def _com():
    if os.name != "nt":
        raise OSError("Windows 音频设备查询仅适用于 Windows")
    hr = _ole.CoInitializeEx(None, 0)
    # WebView and PortAudio can already own an STA on the caller's thread.
    if hr != _RPC_E_CHANGED_MODE:
        _check(hr)
    try:
        yield
    finally:
        if hr >= 0:
            _ole.CoUninitialize()


def _call(obj, slot, *args):
    """Call an IMMDevice-family method with DWORD/enum and pointer arguments."""
    if not obj:
        raise OSError("Windows 音频设备接口不可用")
    table = c.cast(obj, c.POINTER(c.POINTER(_PTR))).contents
    types = [c.c_uint32 if isinstance(arg, int) else _PTR for arg in args]
    fn = c.WINFUNCTYPE(c.c_int32, _PTR, *types)(table[slot])
    hr = fn(obj, *args)
    if slot != 2:  # Release returns a reference count, not an HRESULT.
        _check(hr)


@contextmanager
def _owned():
    obj = _PTR()
    try:
        yield obj
    finally:
        if obj:
            _call(obj, 2)  # IUnknown::Release


def _id(device):
    raw = _PTR()
    _call(device, 5, c.byref(raw))  # IMMDevice::GetId
    if not raw:
        raise OSError("音频设备缺少标识符")
    try:
        return c.wstring_at(raw)
    finally:
        _ole.CoTaskMemFree(raw)


def _default(enumerator):
    for role in (1, 0):  # eMultimedia, then eConsole
        try:
            with _owned() as device:
                _call(enumerator, 4, 0, role, c.byref(device))  # GetDefaultAudioEndpoint(eRender)
                return _id(device)
        except OSError as exc:
            if exc.errno != _E_NOTFOUND:
                raise
    return None


def _property(store, key):
    prop = _PropVariant()
    try:
        _call(store, 5, key, c.byref(prop))  # IPropertyStore::GetValue
        if key == _FRIENDLY_NAME and prop.type == 31:  # VT_LPWSTR
            return prop.value.text
        if key == _DEVICE_FORMAT and prop.type == 65:  # VT_BLOB, WAVEFORMATEX
            blob = prop.value.blob
            if blob.data and blob.size >= 8:
                _, channels, rate = struct.unpack("<HHI", c.string_at(blob.data, 8))
                if channels and rate:
                    return min(2, channels), rate
    finally:
        _ole.PropVariantClear(c.byref(prop))
    return None


def endpoints() -> list[dict]:
    """Snapshot active playback endpoints. A failed query raises OSError."""
    with _com(), _owned() as enumerator, _owned() as devices:
        _check(_ole.CoCreateInstance(_CLSID_ENUMERATOR, None, 1, _IID_ENUMERATOR, c.byref(enumerator)))
        _call(enumerator, 3, 0, 1, c.byref(devices))  # EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE)
        count = c.c_uint32()
        _call(devices, 3, c.byref(count))
        if not count.value:
            return []
        default = _default(enumerator)
        result = []
        for index in range(count.value):
            with _owned() as device, _owned() as store:
                _call(devices, 4, index, c.byref(device))  # IMMDeviceCollection::Item
                key = _id(device)
                _call(device, 4, 0, c.byref(store))  # OpenPropertyStore(STGM_READ)
                name = _property(store, _FRIENDLY_NAME) or key
                channels, rate = _property(store, _DEVICE_FORMAT) or (2, 48000)
                result.append({
                    "id": key, "name": name, "api": "Windows WASAPI",
                    "default": key == default, "channels": channels, "sampleRate": rate,
                })
        return result


@lru_cache(maxsize=1)
def _get_imm_device(path):
    get_device = c.CDLL(path).PaWasapi_GetIMMDevice
    get_device.argtypes = [c.c_int, c.POINTER(_PTR)]
    get_device.restype = c.c_int
    return get_device


def endpoint_id(sd, index: int) -> str:
    """Map a WASAPI index to its live endpoint ID while PortAudio stays initialized."""
    with _com():
        try:
            if not isinstance(sd._libname, str) or type(index) is not int or not 0 <= index < 2**31:
                raise OSError("播放设备索引无效")
            get_device = _get_imm_device(sd._libname)
        except (AttributeError, TypeError) as exc:
            raise OSError("当前播放后端无法读取 Windows 音频设备标识符") from exc
        # PortAudio owns this IMMDevice. It does not AddRef it for the caller.
        device = _PTR()
        if get_device(index, c.byref(device)) or not device:
            raise OSError("无法读取播放设备标识符")
        return _id(device)
