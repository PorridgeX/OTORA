"""Sample private working sets of an isolated, silent OTORA WebView2 process tree.

Run on Windows with python -B tools/memory_check.py. The test briefly shows,
minimizes and hides its own window. No personal library or running app is used.
"""

import json
import logging
import os
import subprocess
import tempfile
import time

from native_perf_check import TestAPI, otoraw

# Include only this host and its WebView2 descendants, excluding PowerShell
# itself, other WebViews and any existing installation of OTORA.
_SAMPLE = r"""
$root = [int]$env:OTORA_TEST_PID
$web = Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'"
$roles = @{}
$roles[$root]='host'
for ($i=0; $i -lt 4; $i++) {
    foreach ($proc in $web) {
        if ($roles.ContainsKey([int]$proc.ParentProcessId)) {
            $role = [regex]::Match($proc.CommandLine,'--type=(\S+)').Groups[1].Value
            if ($role -notin 'renderer','gpu-process') { $role = 'other' }
            $roles[[int]$proc.ProcessId] = $role
        }
    }
}
$sum = @{}
Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | ForEach-Object {
    $role = $roles[[int]$_.IDProcess]
    if ($role) { $sum[$role] += [long]$_.WorkingSetPrivate }
}
$sum | ConvertTo-Json -Compress
"""


def working_sets():
    output = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SAMPLE],
        env=dict(os.environ, OTORA_TEST_PID=str(os.getpid())),
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=20,
    )
    sample = json.loads(output)
    if not sample.get("renderer") or not sample.get("host"):
        raise RuntimeError(f"Incomplete process sample: {sample}")
    sample["total"] = sum(sample.values())
    return {k: round(v / 1048576, 1) for k, v in sample.items()}


def measure(win, api):
    js = win.evaluate_js

    def until(expr):
        for _ in range(160):
            if js(expr):
                return
            time.sleep(0.06)
        raise RuntimeError(expr)

    def sample(stage, delay):
        time.sleep(delay)
        memory = working_sets()
        state = js("""[view,document.hidden,document.hasFocus(),window.getActivityLevel?.(),
          !!stagedScore,!!visual.light, ...Array.from(document.querySelectorAll("canvas"),
          el => el.width+"x"+el.height)]""")
        print(stage, json.dumps(memory), state, flush=True)

    if not win.events.loaded.wait(15):
        raise TimeoutError("loading")
    until("!!window.otoraReady")
    win.show()
    until("!!lyrics.synced && !Artwork.pending && !document.hidden")
    print(js("`${innerWidth}x${innerHeight} CSS, DPR ${devicePixelRatio}`"), flush=True)
    sample("home", 4)
    js("void toggleLyrics(true)")
    until("view==='immersive' && !transition && !flight")
    sample("ambient", 4)
    win.minimize()
    sample("minimized", 9)
    win.hide()
    sample("tray", 18)
    sample("tray-later", 15)
    win.show()
    win.restore()
    until("!document.hidden && view==='immersive' && !!$('#verses') && !!visual.light")
    sample("restored", 2)
    js("void toggleLyrics(false)")
    until("view==='home' && !transition && !flight")
    win.hide()
    sample("home-hidden", 11)


def main():
    complete = False

    def hook(win, api):
        nonlocal complete
        try:
            measure(win, api)
            complete = True
        finally:
            win.destroy()

    otoraw.DesktopAPI = TestAPI
    otoraw.TITLE = "OTORA · 内存测试"
    with tempfile.TemporaryDirectory(prefix="otora-memory-", ignore_cleanup_errors=True) as profile:
        otoraw.launch(profile=profile, hook=hook)
        logging.shutdown()
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
