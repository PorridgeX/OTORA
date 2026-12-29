"""Measure bright flashes on restore of an isolated, silent WebView2 window.

Windows 10 1903+ x64. Example: python -B tools/restore_check.py --view ambient
--delays 0.5 10. The benchmark window is visible, with a system capture border.
Windows Graphics Capture targets only this host's HWND, never the monitor.
No screenshots are written. The OS taskbar animation itself is not captured.
"""

import argparse
import ctypes as c
import json
import logging
import os
import statistics
import tempfile
import time
from contextlib import ExitStack, contextmanager
from uuid import UUID

import numpy as np
from native_perf_check import TestAPI, otoraw

P = c.c_void_p
BGRA = 87  # DXGI_FORMAT_B8G8R8A8_UNORM
ROWS = 9


class Size(c.Structure):
    _fields_ = [("w", c.c_int), ("h", c.c_int)]


class Mapped(c.Structure):
    _fields_ = [("data", P), ("pitch", c.c_uint), ("depth", c.c_uint)]


def guid(value):
    return c.c_char_p(UUID(value).bytes_le)


def check(hr):
    if hr < 0:
        raise OSError(f"Windows capture failed: HRESULT 0x{hr & 0xffffffff:08X}")


def call(obj, slot, *args, returns=c.c_long):
    # COM vtable indices from the Windows SDK (including IUnknown/IInspectable).
    address = c.cast(obj, c.POINTER(c.POINTER(P))).contents[slot]
    types = [c.c_int if isinstance(a, int) else Size if isinstance(a, Size) else P for a in args]
    result = c.WINFUNCTYPE(returns, P, *types)(address)(obj, *args)
    if returns == c.c_long:
        check(result)


def release(obj, close):
    if not obj:
        return
    try:
        if close:
            with ExitStack() as stack:
                closable = output(stack)
                call(obj, 0, guid("30d5a829-7fa4-4026-83bb-d75bae4ea99e"), c.byref(closable))
                call(closable, 6)  # IClosable.Close
    finally:
        call(obj, 2, returns=c.c_uint)


def output(stack, close=False):
    pointer = P()
    stack.callback(release, pointer, close)
    return pointer


def factory(stack, name, iid):
    name = "Windows.Graphics.Capture." + name
    string = P()
    runtime = c.windll.combase
    check(runtime.WindowsCreateString(c.c_wchar_p(name), len(name), c.byref(string)))
    try:
        obj = output(stack)
        check(runtime.RoGetActivationFactory(string, guid(iid), c.byref(obj)))
        return obj
    finally:
        runtime.WindowsDeleteString(string)


def ticks():
    count = c.c_longlong()
    c.windll.kernel32.QueryPerformanceCounter(c.byref(count))
    return count.value


@contextmanager
def capture(hwnd):
    """CreateForWindow bound to the test window, with no desktop fallback."""
    owner = c.c_uint()
    c.windll.user32.GetWindowThreadProcessId(P(hwnd), c.byref(owner))
    if not hwnd or owner.value != os.getpid():
        raise RuntimeError("Refusing to sample a foreign window")
    with ExitStack() as stack:
        hr = c.windll.combase.RoInitialize(1)
        if hr != -2147417850:  # RPC_E_CHANGED_MODE: hook already has an STA
            check(hr)
            stack.callback(c.windll.combase.RoUninitialize)
        device, context = output(stack), output(stack)
        check(c.windll.d3d11.D3D11CreateDevice(
            None, 1, None, 0x20, None, 0, 7, c.byref(device), None, c.byref(context)
        ))
        dxgi, wrapped = output(stack), output(stack)
        call(device, 0, guid("54ec77fa-1377-44e6-8c32-88fd5f44c84c"), c.byref(dxgi))
        check(c.windll.d3d11.CreateDirect3D11DeviceFromDXGIDevice(dxgi, c.byref(wrapped)))
        interop = factory(stack, "GraphicsCaptureItem", "3628e81b-3cac-4c60-b7f4-23ce0e0c3356")
        item, size = output(stack), Size()
        call(interop, 3, P(hwnd), guid("79c3f95b-31f7-4ec2-a464-632ef5d30760"), c.byref(item))
        call(item, 7, c.byref(size))
        if size.w < 320 or size.h < 240:
            raise RuntimeError("Test window too small to sample")
        pools = factory(stack, "Direct3D11CaptureFramePool", "589b103f-6bbc-5df5-a991-02e28b3b66d5")
        pool, session = output(stack, True), output(stack, True)
        call(pools, 6, wrapped, BGRA, 3, size, c.byref(pool))  # CreateFreeThreaded
        call(pool, 10, item, c.byref(session))
        # Stage nine scanlines instead of copying a 4K frame to the CPU.
        desc = (c.c_uint * 11)(size.w, ROWS, 1, 1, BGRA, 1, 0, 3, 0, 0x20000, 0)
        staging = output(stack)
        call(device, 5, c.byref(desc), None, c.byref(staging))
        call(session, 6)  # StartCapture
        yield pool, context, size, staging


def sample(pool, context, size, staging):
    with ExitStack() as stack:
        frame = output(stack, True)
        call(pool, 7, c.byref(frame))  # TryGetNextFrame
        if not frame:
            return None
        stamp, current = c.c_longlong(), Size()
        call(frame, 7, c.byref(stamp))
        call(frame, 8, c.byref(current))
        w, h = min(current.w, size.w), min(current.h, size.h)
        if w < 320 or h < 240:
            return None
        surface, access, texture = output(stack), output(stack), output(stack)
        call(frame, 6, c.byref(surface))
        call(surface, 0, guid("a9b3d012-3df2-4ee3-b8d1-8695f457d3c1"), c.byref(access))
        call(access, 3, guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c"), c.byref(texture))
        for row in range(ROWS):
            y = (2 * row + 1) * h // (2 * ROWS)
            box = (c.c_uint * 6)(0, y, 0, w, y + 1, 1)
            call(context, 46, staging, 0, 0, row, 0, texture, 0, c.byref(box), returns=None)
        mapped = Mapped()
        call(context, 14, staging, 0, 1, 0, c.byref(mapped))  # Map READ
        try:
            buf = (c.c_ubyte * (ROWS * mapped.pitch)).from_address(mapped.data)
            pixels = np.frombuffer(buf, np.uint8).reshape(ROWS, -1, 4)[:, 16:w-16:max(1, w // 96), :3]
            return (stamp.value / 1e7, float(pixels.mean()), float(pixels.std()),
                    float((pixels.min(axis=2) > 244).mean()))
        finally:
            call(context, 15, staging, 0, returns=None)  # Unmap


def collect(source, seconds, since=0):
    samples = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = sample(*source)
        if not result:
            time.sleep(.002)
        elif result[0] >= since:
            samples.append(result)
    if len(samples) < 3:
        raise RuntimeError("Insufficient composed frames. No conclusion about flashing.")
    return samples


def measure(win, api, args):
    from resonance.window import SC_RESTORE, WM_SYSCOMMAND, _user

    def until(expr):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if win.evaluate_js(expr):
                return
            time.sleep(.06)
        raise TimeoutError(expr)

    if not win.events.loaded.wait(15):
        raise TimeoutError("Loading isolated OTORA")
    until("!!window.otoraReady")
    win.show()
    until("!!lyrics.synced && !Artwork.pending && !document.hidden")
    if not api._placement.status()["maximized"]:
        win.evaluate_js("void windowAction('maximize')")
    until("state.maximized && !windowPending")
    if args.view != "home":
        win.evaluate_js("void toggleLyrics(true)")
        until("view==='immersive' && !transition && !flight")
    time.sleep(.85)
    from System import Action

    freq = c.c_longlong()
    c.windll.kernel32.QueryPerformanceFrequency(c.byref(freq))
    hwnd = api._placement._hwnd
    failed = False
    with capture(hwnd) as source:
        baseline = collect(source, .65)
        level = statistics.median(row[1] for row in baseline)
        white = statistics.median(row[3] for row in baseline)
        if statistics.median(row[2] for row in baseline) < 3:
            raise RuntimeError("No usable reference picture")
        print(f"{args.view} {source[2].w}x{source[2].h} baseline={level:.1f} white={white:.2%}", flush=True)
        for delay in args.delays:
            api._placement.action("minimize")
            if not api._placement.status()["minimized"]:
                raise RuntimeError("Window did not minimize")
            time.sleep(delay)
            low = api._placement._memory_low
            # Drop stale pre-minimize frames. The QPC timestamp filters late arrivals.
            for _ in range(3):
                sample(*source)
            start = ticks() / freq.value
            if args.system_command:
                win.native.Invoke(Action(lambda: _user.SendMessageW(hwnd, WM_SYSCOMMAND, SC_RESTORE, 0)))
            else:
                win.native.Invoke(Action(lambda: otoraw.reveal_window(hwnd)))
            frames = collect(source, args.after, start)
            until("!document.hidden && state.maximized && getActivityLevel()!=='hidden'")
            if not api._placement.status()["maximized"] or api._placement.status()["minimized"]:
                raise RuntimeError("Did not restore to maximized")
            bright = [row for row in frames if row[1] > level + 50 or row[3] > max(.92, white + .18)]
            flat = [row for row in frames if row[2] < 3]
            failed |= bool(bright or flat)
            print(json.dumps({
                "hidden_s": delay, "memory_low": low, "samples": len(frames),
                "first_ms": round(1000 * (frames[0][0] - start), 1),
                "peak": round(max(f[1] for f in frames), 1),
                "white_pct": round(max(f[3] for f in frames) * 100, 1),
                "bright": len(bright), "flat": len(flat),
                "first_means": [round(f[1]) for f in frames[:12]],
            }), flush=True)
    # Don't destroy the test WebView while a transport poll is returning.
    win.evaluate_js("pendingCommand++; true")
    until("!busy && !windowPending")
    return not failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", choices=("ambient", "classic", "home"), default="ambient")
    parser.add_argument("--delays", type=float, nargs="+", default=[.15, .5, 10])
    parser.add_argument("--after", type=float, default=1.0)
    parser.add_argument("--system-command", action="store_true", help="Use SC_RESTORE instead of ShowWindow")
    args = parser.parse_args()
    passed = False

    def hook(win, api):
        nonlocal passed
        try:
            passed = measure(win, api, args)
        finally:
            win.destroy()

    TestAPI.initial_skin = "classic" if args.view == "classic" else "ambient"
    # Mirror the development launcher, allowing overrides for renderer comparisons.
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--disable-skia-graphite")
    otoraw.DesktopAPI = TestAPI
    otoraw.TITLE = "OTORA · 恢复测试"
    os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)
    with tempfile.TemporaryDirectory(prefix="otora-restore-", ignore_cleanup_errors=True) as profile:
        otoraw.launch(profile=profile, hook=hook)
        logging.shutdown()
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
