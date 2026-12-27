"""Measure OTORA's visible Windows WebView2 in a disposable profile.

Runs fullscreen for several seconds. Real UI, real native window and bridge,
synthetic meter + lyrics. No device, files from the library, tray or playback.
"""

import argparse
import itertools
import json
import logging
import math
import os
import sys
import tempfile
import time
from pathlib import Path

from lyrics_check import INTERVAL, ROOT, ROWS, fixture, point

sys.path.insert(0, str(ROOT))
os.environ["OTORA_DEV"] = "1"
from perf_check import SAMPLE

import otoraw


class TestAPI(otoraw.DesktopAPI):
    initial_skin = "ambient"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.song = {
            "id": 1,
            "title": "纸桥",
            "artist": "歌词演示",
            "album": "离线测试",
            "duration": ROWS * INTERVAL,
            "format": "FLAC",
            "sampleRate": 48000,
            "bitDepth": 24,
            "lossless": True,
            "channels": 2,
        }
        self.start = time.monotonic()

    def _status(self):
        s = super()._status()
        t = time.monotonic() - self.start
        s.update(
            track=self.song,
            playing=True,
            playRequested=True,
            loading=False,
            count=1,
            index=0,
            queueVersion=1,
            duration=self.song["duration"],
            position=point(12) + t,
            peak=0.55 + 0.35 * math.sin(7 * t),
            spectrum=[0.48 + 0.43 * math.sin(8 * t + i * 0.33) for i in range(64)],
        )
        return s

    def _call(self, op, p):
        if op == "init":
            data = super()._call(op, p)
            data["summary"]["scenes"] = [1]
            data["settings"] = dict(
                data["settings"],
                motion=True,
                lyricStyle=self.initial_skin,
                spectrum=True,
                coverAccent=True,
                autoHideLyrics=False,
                onlineLyrics=False,
                volume=0,
            )
            return data
        if op in ("discover", "tracks", "queue"):
            return {
                "items": [self.song],
                "total": 1,
                "version": 1,
                "duration": self.song["duration"],
            }
        if op == "lyrics":
            return fixture()
        if op == "wave":
            return [
                0.2 + 0.58 * abs(math.cos(i * 0.021)) + 0.16 * abs(math.sin(i * 0.135))
                for i in range(640)
            ]
        if op == "covers":
            return {"1": None}
        if op in ("window", "config", "status", "summary"):
            return super()._call(op, p)
        raise ValueError("No external operations in the benchmark: " + op)


def measure(win, api):
    js = win.evaluate_js

    def until(expr):
        for _ in range(120):
            if js(expr):
                return
            time.sleep(0.05)
        raise RuntimeError(expr)

    if not win.events.loaded.wait(15):
        raise TimeoutError("loading")
    until("!!window.otoraReady")
    win.show()
    js("void windowAction('fullscreen')")
    until("state.fullscreen && !!lyrics.synced && !Artwork.pending && !document.hidden")
    time.sleep(0.65)
    from System import Action
    from System.Windows.Forms import Screen

    fullscreen = False

    def check_size():
        nonlocal fullscreen
        size = win.native.ClientSize
        screen = Screen.FromControl(win.native).Bounds
        if size != screen.Size or not win.native.Visible:
            return
        print(f"WebView2 fullscreen {size.Width}x{size.Height}", flush=True)
        fullscreen = True

    win.native.Invoke(Action(check_size))
    if not fullscreen:
        raise RuntimeError("The client is not fullscreen")
    print(js("`${innerWidth}x${innerHeight} CSS, DPR ${devicePixelRatio}`"), flush=True)
    js("window.runScene=" + SAMPLE + "; void 0")
    print("First score laid out before click:", js("!!stagedScore"), flush=True)
    first = api.initial_skin
    other = "classic" if first == "ambient" else "ambient"
    for name, action, skin in (
        ("open", "lyrics", first),
        (other, "lyricStyle." + other, other),
        (first, "lyricStyle." + first, first),
        (other + "2", "lyricStyle." + other, other),
        (first + "2", "lyricStyle." + first, first),
        ("steady", None, first),
    ):
        duration = 900 if action else 1800
        params = json.dumps(
            {"action": action, "skin": skin, "ms": duration, "marker": "otora-" + name}
        )
        js(f"""window.result=null;
          void runScene({params}).then(x=>{{window.result=x}},e=>{{window.result=e.message}})""")
        time.sleep(duration / 1000)
        until("window.result!==null")
        gaps = js("window.result")
        if isinstance(gaps, str):
            raise TypeError(gaps)
        print(
            f"{name:10} rAF {1000 * len(gaps) / sum(gaps):5.1f} fps"
            f" p95 {sorted(gaps)[int(0.95 * len(gaps))]:5.1f} max {max(gaps):5.1f} ms"
            f"  first: {[round(x, 1) for x in gaps[:9]]}",
            flush=True,
        )


def report(path):
    # Viz can emit several feedback events with the same presentation time
    # when GPU work backs up. Count each displayed timestamp only once.
    for _ in range(60):
        if path.is_file() and path.stat().st_size:
            try:
                events = json.loads(path.read_text(encoding="utf-8"))["traceEvents"]
                break
            except (OSError, ValueError):
                pass
        time.sleep(0.1)
    else:
        raise RuntimeError("WebView2 did not finish its trace")
    marks = {e["name"].removeprefix("otora-"): e["ts"] for e in events if e["name"].startswith("otora-")}
    frames = sorted({e["ts"] for e in events if e["name"] == "Display::FrameDisplayed"})
    if not frames or len(marks) != 6:
        raise RuntimeError("Missing WebView2 presentation feedback or scene markers")
    print("WebView2 compositor (first 500 ms of each transition, 1600 ms steady)")
    for name, start in sorted(marks.items(), key=lambda item: item[1]):
        length = 1_600_000 if name == "steady" else 500_000
        stop = start + length
        if frames[-1] < stop:
            raise RuntimeError("Trace stopped before the end of " + name)
        shown = [t for t in frames if start <= t < stop]
        times = [start, *shown, stop]
        gaps = [(b - a) / 1000 for a, b in itertools.pairwise(times)]
        print(
            f"{name:10} {len(shown) * 1e6 / length:6.1f} fps   longest gap {max(gaps):5.1f} ms"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trace", type=Path, help="Keep a detailed GPU trace at this new path"
    )
    parser.add_argument(
        "--cache",
        choices=["dev", "test"],
        help="Reuse the local dev or benchmark render cache",
    )
    parser.add_argument("--initial", choices=["classic", "ambient"], default="ambient")
    args = parser.parse_args()
    if args.trace and args.trace.exists():
        parser.error("--trace must name a new file")
    ok = False

    def hook(win, api):
        nonlocal ok
        try:
            measure(win, api)
            ok = True
        finally:
            win.destroy()

    TestAPI.initial_skin = args.initial
    otoraw.DesktopAPI = TestAPI
    otoraw.TITLE = "OTORA · 渲染测试"
    with tempfile.TemporaryDirectory(
        prefix="otora-perf-", ignore_cleanup_errors=True
    ) as profile:
        cache = ROOT / "build" / ("webview2-" + args.cache) if args.cache else None
        path = args.trace.resolve() if args.trace else Path(profile) / "frames.json"
        categories = "blink.user_timing,disabled-by-default-display.framedisplayed"
        if args.trace:
            categories += (
                ",gpu,viz,benchmark,devtools.timeline,disabled-by-default-gpu.service"
            )
        options = os.environ.get(
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--disable-skia-graphite"
        )
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            options + f" --trace-startup={categories} --trace-startup-duration=15"
            f' --trace-startup-format=json --trace-startup-file="{path}"'
        )
        otoraw.launch(profile=profile, hook=hook, render_cache=cache)
        logging.shutdown()
        if ok:
            report(path)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
