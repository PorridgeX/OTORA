"""Hidden, silent Windows end-to-end check.

Run: .venv/Scripts/python.exe tools/native_smoke.py [folder]
The music folder is read only. The session, index, artwork cache and WebView2
profile all live in a disposable directory. This never changes system volume.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback


ROOT = Path(__file__).resolve().parents[1]


def report(step, **data):
    print(json.dumps(dict(step=step, **data), ensure_ascii=False), flush=True)


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def wait(probe, description, timeout=9):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = probe()
        if result:
            return result
        time.sleep(0.09)
    raise TimeoutError(description)


def exercise(win, api):
    js = win.evaluate_js

    def ready(expression, description, timeout=9):
        return wait(lambda: js(expression), description, timeout)

    def click(selector):
        expr = "document.querySelector(" + json.dumps(selector) + ")"
        ready("Boolean(" + expr + ")", "Missing button " + selector)
        js(expr + ".click()")

    def state():
        current = api.invoke("status")["data"]
        check(not current["error"], current["error"])
        check(current["peak"] == 0, "Nonzero output sample during silent test")
        return current

    def volume_guard():
        check(api._player.settings["volume"] == 0, "Playback was not muted")
        check(api._player.engine._settings.volume == 0, "Audio engine was not muted")

    def search(text):
        js(
            """(() => {
          const field=document.querySelector('#search');
          field.value=%s;
          field.dispatchEvent(new Event('input',{bubbles:true}));
        })()"""
            % json.dumps(text)
        )

    # Silence the isolated session before attempting any UI action, then prove
    # that the actual volume input can submit an update through the bridge.
    api.invoke("config", {"volume": 0})
    volume_guard()
    check(win.events.loaded.wait(20), "WebView2 navigation timed out")
    check(win.hidden and not win.native.Visible, "The native test window must stay hidden")
    js("""
        window.smokeIssues=[];
        addEventListener('error', e=>smokeIssues.push(e.message || e.target.tagName), true);
        addEventListener('unhandledrejection', e=>smokeIssues.push(String(e.reason)));
        addEventListener('securitypolicyviolation', e=>smokeIssues.push('CSP '+e.violatedDirective));
        true
    """)
    env = js("""({
        webview2:!!window.chrome?.webview, protocol:location.protocol,
        bridge:typeof window.pywebview?.api?.invoke, style:!!document.styleSheets.length,
        csp:!!document.querySelector('meta[http-equiv="Content-Security-Policy"]'),
        width:innerWidth, height:innerHeight
    })""")
    report("webview", renderer=win.gui.renderer, **env)
    check(
        win.gui.renderer == "edgechromium" and env["webview2"] and env["protocol"] == "file:",
        "Expected a local WebView2 document with its native window.chrome.webview bridge",
    )
    check(env["bridge"] == "function" and env["style"] and env["csp"], "Bridge, CSS or CSP missing")
    js("""window.pywebview.api.invoke('status',{}).then(r=>window.smokePing=!!r.data)
            .catch(err=>smokeIssues.push(String(err)));true""")
    ready("!!window.otoraReady && !!window.smokePing", "Startup did not finish")
    js("""(() => {
        const input=document.querySelector('#volume');
        input.value=0; input.dispatchEvent(new Event('input',{bubbles:true}));
        window.pywebview.api.invoke('config',{volume:0})
          .then(r=>window.smokeMuted=r.data?.volume===0);
    })()""")
    ready("window.smokeMuted===true", "Muted configuration did not round-trip")
    volume_guard()
    wait(lambda: not state()["scan"]["busy"], "Native music indexing timed out", 50)
    count = api.invoke("summary")["data"]["stats"]["tracks"]
    check(count >= 2, "Provide at least two local tracks")
    home_ready = """document.body.dataset.view==='home'
        && !!document.querySelector('#screen h1') && !!document.querySelector('.pick')
        && !state.scan.busy && !!state.track && summary.stats.tracks >= 2"""
    ready(home_ready, "Home did not reflect the imported library", 12)
    check(not state()["playing"], "Scanning must not autoplay")
    # Read an actual local cover, or the test sheet, through this WebView's
    # file:// security context. Some libraries have no art for the first track.
    ready("arts.has(track.id+'L')", "Current cover request did not finish")
    if js("!!arts.get(track.id+'L') || summary.scenes.includes(track.id)"):
        ready("!!document.querySelector('#backprint > :is(img, canvas)')", "Backdrop did not render")
        accent = js("Artwork.accent")
        if accent:
            js("configure({coverAccent:true}); true")
            ready("cfg.coverAccent && signal === Artwork.accent", "Cover accent was not applied")
        report("album colour", backdrop=True, accent=accent)
    report(
        "home",
        tracks=count,
        indexed=state()["scan"].get("scanned"),
        failures=state()["scan"].get("failed"),
        cards=js("document.querySelectorAll('.pick').length"),
    )

    click("#nav [data-act=library]")
    ready("document.querySelectorAll('.song').length>=2", "No library rows")
    rows = js("""[...document.querySelectorAll('.song')].slice(0,40).map(row=>({
        id:+row.dataset.id,title:row.querySelector('.rowTitle strong').textContent
    }))""")
    # Decode an actual cached cover in the file:// document. Hidden WebView2
    # instances do not necessarily deliver IntersectionObserver callbacks.
    ids = [row["id"] for row in rows[:8]]
    js(
        """(() => {
        window.pywebview.api.invoke('covers',{ids:%s}).then(async r=>{
          if(r.error) throw new Error(r.error);
          const src=Object.values(r.data).find(Boolean);
          const picture=new Image();
          window.smokePicture=picture;
          // Match artwork.js: hidden WebView2 windows can defer decode() indefinitely.
          await new Promise((resolve,reject)=>{
            picture.onload=resolve;
            picture.onerror=()=>reject(new Error('Local artwork failed to load'));
            picture.src=src || 'covers.png';
          });
          const sample=document.createElement('canvas');
          sample.width=sample.height=1;
          sample.getContext('2d').drawImage(picture,0,0,1,1);
          window.smokeCover={embedded:!!src, local:picture.src.startsWith('file:'),
                             width:picture.naturalWidth,height:picture.naturalHeight};
        }).catch(e=>smokeIssues.push('Cover: '+String(e)));
    })()"""
        % json.dumps(ids)
    )
    cover = ready("window.smokeCover || false", "Cover did not load", 15)
    check(cover["local"] and cover["width"] and cover["height"], "Invalid local artwork")
    rendered = js("document.querySelectorAll('.song').length")
    scrollable = js("""(() => {
        const list=document.querySelector('#results');
        return list.scrollHeight>list.clientHeight && list.clientHeight>0;
    })()""")
    if count >= 150 and rendered < 100 and scrollable:
        js("""(() => {
            const list=document.querySelector('#results');
            const row=document.querySelector('.song[data-row="1"]');
            list.scrollTop=125*parseFloat(row.style.top);
            list.dispatchEvent(new Event('scroll'));
        })()""")
        ready("""!!document.querySelector('.song[data-row="125"]')""", "Virtual page did not load")
        check(js("document.querySelectorAll('.song').length") < 100, "Virtual rows were not recycled")
    report("library", rendered=rendered, scrollable=scrollable, cover=cover)

    query = next(row for row in rows if row["title"].strip())
    search(query["title"])
    ready(
        """document.querySelector('.heading b')?.textContent==='SEARCH'
        && !!document.querySelector('.song[data-id="%d"]')"""
        % query["id"],
        "Search did not return the requested song",
    )
    search("")
    ready(
        """document.querySelector('.heading b')?.textContent==='LIBRARY'
        && document.querySelectorAll('.song').length>=2""",
        "Search did not clear",
    )
    report("search", matched=True, restored=True)

    volume_guard()
    click('.song[data-row="0"] .rowTitle')
    wait(lambda: state()["playing"] and state()["position"] > 0.10, "Playback clock did not advance")
    first = state()
    check(first["track"]["id"] == rows[0]["id"], "Unexpected initial song")
    # Clicking the current track resumes the existing queue, whose order may
    # differ from the library sort. Inspect the actual next slot before clicking.
    def queued_id(index):
        return api.invoke("queue", {"offset": index, "limit": 1})["data"]["items"][0]["id"]

    check(first["count"] >= 2, "Expected multiple queued tracks")
    next_index = (first["index"] + 1) % first["count"]
    next_id = queued_id(next_index)
    click("#transport [data-act=next]")
    wait(lambda: state()["index"] == next_index and state()["playing"], "Next song did not play")
    second = state()
    check(second["track"]["id"] == next_id, "Unexpected next song")
    click("#transport [data-act=toggle]")
    wait(lambda: not state()["playing"] and not state()["loading"], "Pause failed")
    paused = state()["position"]
    js("""document.body.dispatchEvent(new KeyboardEvent('keydown',
         {key:'ArrowRight',code:'ArrowRight',bubbles:true}))""")
    wait(lambda: not state()["loading"] and state()["position"] > paused + 0.1, "Paused seek failed")
    check(not state()["playing"], "Seek unexpectedly resumed playback")
    volume_guard()
    report(
        "transport",
        sourceRate=second["sourceRate"],
        outputRate=second["sampleRate"],
        muted=True,
        seek=round(state()["position"], 2),
        underruns=second["underruns"],
    )

    # Send a queue insertion over the real JS bridge, then remove a different
    # entry using the visible action inside the queue drawer.
    previous = state()["count"]
    js(
        """command('changeQueue',{action:'insert',value:%d})
        .then(()=>window.smokeInserted=state.count);true"""
        % first["track"]["id"]
    )
    ready("window.smokeInserted===%d" % (previous + 1), "Queue insert failed")
    check(
        queued_id(second["index"] + 1) == first["track"]["id"],
        "Wrong next-up selection",
    )
    click("#utility [data-act=queue]")
    ready("!!document.querySelector('#drawer:not([hidden]) .qcur')", "Queue drawer did not open")
    before = state()["count"]
    click('#drawer .qrow:not(.qcur) [data-act^="dequeue."]')
    wait(lambda: state()["count"] == before - 1, "Queue entry was not removed")
    ready(
        "+document.querySelector('#drawer .dialogHead small').textContent===%d" % (before - 1),
        "Queue count did not refresh",
    )
    check(state()["track"]["id"] == second["track"]["id"], "Removing a different song changed selection")
    check(api.invoke("summary")["data"]["stats"]["tracks"] == count, "Queue edit changed the library")
    click("#drawer [data-act=queue]")
    click("#nav [data-act=home]")
    ready(home_ready, "Return to home failed")
    report("queue", before=before, after=state()["count"], paused=not state()["playing"])

    click("#tools [data-act=eq]")
    ready(
        "document.querySelectorAll('#mask:not([hidden]) [data-band]').length===10",
        "The ten-band equalizer did not open",
    )
    devices = js("document.querySelectorAll('#modal [name=device] option').length")
    check(devices > 1, "The output device list was empty")
    click("#modal [data-act=cancel]")
    click("#utility [data-act=lyrics]")
    ready(
        "document.body.dataset.view==='immersive' && !!document.querySelector('#verses > *')",
        "Lyrics or local lyrics fallback did not appear",
    )
    click("#listenTools [data-act=back]")
    ready(home_ready, "Return from immersive mode failed")
    volume_guard()
    check(not state()["playing"], "Opening a panel unexpectedly started playback")
    report("panels", eqBands=10, outputs=devices - 1, lyrics=True)
    issues = js("window.smokeIssues")
    check(not issues, f"Unhandled UI or CSP errors: {issues[:5]}")
    if api._development:
        position = state()["position"]
        js("""window.__initialDocument=true;
        setTimeout(()=>document.dispatchEvent(new KeyboardEvent('keydown',{key:'F5'})),100);
        true""")
        time.sleep(0.55)
        ready(
            "!window.__initialDocument && window.otoraReady && window.otoraDev",
            "Development reload did not restore the native bridge",
        )
        check(abs(state()["position"] - position) < 0.1, "Reload moved the paused transport")
        report("development reload", preserved=True)


def run_app(source):
    sys.path.insert(0, str(ROOT))
    import otoraw

    result = []

    def hook(win, api):
        try:
            exercise(win, api)
            result.append(True)
        except Exception:
            traceback.print_exc()
            if win.events.loaded.is_set():
                report(
                    "failure",
                    debug=win.evaluate_js("""({
                  ready:!!window.otoraReady, view:document.body?.dataset.view,
                  track:track?.id, active:!!Artwork.source, accent:Artwork.accent,
                  hero:document.querySelector('.albumHero .large')?.dataset?.art,
                  backdrop:document.querySelector('#backprint')?.childElementCount,
                  dims:[document.querySelector('#backprint')?.clientWidth,document.querySelector('#backprint')?.clientHeight],
                  issues:window.smokeIssues?.slice(0,5),
                  lyrics:typeof fetchLyrics, boot:typeof boot, chrome:typeof window.chrome,
                  bridgePing:!!window.smokePing,
                  coverLoaded:window.smokePicture?.complete,
                  queueAction:typeof actions!=='undefined' && typeof actions.queue,
                  drawerHidden:document.querySelector('#drawer')?.hidden,
                  rows:document.querySelectorAll('.song').length
                })"""),
                )
        finally:
            try:
                api.invoke("control", {"action": "pause"})
            finally:
                win.destroy()

    with tempfile.TemporaryDirectory(prefix="profile-", ignore_cleanup_errors=True) as profile:
        otoraw.launch(profile=profile, paths=[str(source)], hook=hook)
    check(result == [True], "Native smoke test failed")
    report("passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "folder", nargs="?", type=Path, default=ROOT / "assets/scenes"
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "win32" or not args.folder.is_dir():
        parser.error("Run on Windows and provide a local audio folder")
    if args.worker:
        run_app(args.folder)
        return 0
    # A bad WebView2 install can stall before the startup callback. The parent
    # owns the timeout and deletes only its uniquely allocated temporary files.
    with tempfile.TemporaryDirectory(prefix="otora-smoke-", ignore_cleanup_errors=True) as temp:
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(Path(__file__).resolve()),
                    "--worker",
                    str(args.folder.resolve()),
                ],
                env=dict(os.environ, TEMP=temp, TMP=temp, PYTHONUTF8="1"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                errors="replace",
                timeout=105,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            print(completed.stdout, end="")
            return completed.returncode
        except subprocess.TimeoutExpired as exc:
            if exc.stdout:
                print(exc.stdout.decode("utf-8", errors="replace"))
            report("timeout")
            return 124


if __name__ == "__main__":
    raise SystemExit(main())
