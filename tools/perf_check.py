"""Offline 4K lyric rendering benchmark. Run python -B tools/perf_check.py.

Reports requestAnimationFrame callback cadence, not display/GPU presentation.
No native window, audio output, user profile, or network connection is used.
"""

import argparse
import math
from statistics import median
from tempfile import TemporaryDirectory

from lyrics_check import BRIDGE, INTERVAL, ROOT, ROWS, fixture, point, sync_playwright

MOCK = """() => {
  const api = pywebview.api, invoke = api.invoke;
  const start = performance.now();
  api.invoke = async (op,p) => {
    if (op==='queue') return {data:{items:[track],total:1,version:1}};
    if (op==='wave') return {data:Array.from({length:640}, (_,i) =>
      .2+.58*Math.abs(Math.cos(i*.021))+.16*Math.abs(Math.sin(i*.135)))};
    const reply = await invoke(op,p);
    if (op==='init') {
      reply.data.summary.scenes=[1]; // The application's bundled cover atlas.
      Object.assign(reply.data.settings, {motion:true, lyricStyle:'ambient',
        spectrum:true, coverAccent:true, autoHideLyrics:false, volume:0});
    }
    if (op==='init' || op==='status') {
      const s = op==='init' ? reply.data.state : reply.data, t=(performance.now()-start)/1000;
      Object.assign(s, {playing:true, playRequested:true, loading:false, queueVersion:1,
        position:s.position+t, peak:.55+.35*Math.sin(7*t),
        spectrum:Array.from({length:64},(_,i)=>.48+.43*Math.sin(8*t+i*.33))});
    }
    return reply;
  };
}"""

# Start the interaction in a frame callback. Include its synchronous cost and
# the first frame gap. Never force a layout or cross the bridge in the loop.
SAMPLE = """async ({action, ms, skin, marker}) => {
  const next = () => new Promise(resolve => requestAnimationFrame(() => resolve(performance.now())));
  const times = [await next()], start = state.position;
  if (marker) performance.mark(marker);
  if (action) document.querySelector('[data-act="'+action+'"]').click();
  do {
    times.push(await next());
    if (document.hidden || !state.playing || state.loading || state.error || !cfg.spectrum)
      throw Error('Playback or visualisation stopped during sample');
  } while (times.at(-1) - times[0] < ms);
  if (state.position <= start || !Artwork.source || !Artwork.pixels || !state.fullscreen ||
      view!=='immersive' || cfg.lyricStyle!==skin || !document.querySelector('#verses.timed .at') ||
      (skin==='ambient' && (visual.fault || !visual.light || !Number(lightCanvas.style.opacity))))
    throw Error('Incomplete lyric scene: '+JSON.stringify({view,skin:cfg.lyricStyle,cover:!!Artwork.source,
      pixels:!!Artwork.pixels,fullscreen:state.fullscreen,light:!!visual.light,fault:visual.fault}));
  return times.slice(1).map((t,i)=>t-times[i]);
}"""


def benchmark(tab):
    tab.goto((ROOT / "ui/index.html").as_uri())
    tab.evaluate(
        BRIDGE, {"lyrics": fixture(), "initial": point(12), "duration": ROWS * INTERVAL}
    )
    tab.evaluate(MOCK)
    tab.evaluate("boot()")
    tab.wait_for_function(
        "window.otoraReady && lyrics.synced && !Artwork.pending && view==='home'"
    )
    tab.evaluate("windowAction('fullscreen')")
    tab.evaluate("document.fonts.ready.then(()=>true)")
    tab.wait_for_timeout(600)
    print(
        tab.evaluate("`${innerWidth}x${innerHeight} CSS at ${devicePixelRatio}x`"),
        "4K simulated playback",
        flush=True,
    )
    print(
        "scenario             fps   p50 ms   p95 ms   max ms    >50ms  >100ms",
        flush=True,
    )

    def measure(label, skin, action=None, ms=1200):
        gaps = tab.evaluate(SAMPLE, {"action": action, "skin": skin, "ms": ms})
        fps = len(gaps) * 1000 / sum(gaps)
        p95 = sorted(gaps)[math.ceil(len(gaps) * 0.95) - 1]
        print(
            f"{label:19} {fps:5.1f} {median(gaps):8.1f} {p95:8.1f} {max(gaps):8.1f}"
            f" {sum(d > 50 for d in gaps):8} {sum(d > 100 for d in gaps):7}",
            flush=True,
        )

    measure("first open", "ambient", "lyrics")
    print(
        "Renderer:", tab.evaluate("visual.light.gl ? 'WebGL' : 'Canvas 2D'"), flush=True
    )
    for i in (1, 2):
        measure(f"to classic {i}", "classic", "lyricStyle.classic")
        if i == 2:
            measure("classic playback", "classic", ms=5000)
        measure(f"to ambient {i}", "ambient", "lyricStyle.ambient")
    measure("ambient playback", "ambient", ms=5000)
    # Hide only the controls while the simulated music and word clock run.
    tab.evaluate("() => { cfg.autoHideLyrics = true; hideLyricControls(); }")
    tab.wait_for_function("getComputedStyle($('#deck')).visibility === 'hidden'")
    before = tab.evaluate("lastPaint")
    measure("hidden controls", "ambient", ms=1000)
    assert tab.evaluate("lastPaint") == before, "Hidden waveform was repainted"
    tab.evaluate("revealLyricControls()")
    tab.wait_for_function("last => lastPaint > last", arg=before)
    assert tab.evaluate("$$('#verses .original:has(.word)').length <= 17")
    print("Hidden waveform slept and resumed. Word spans stayed near the active line.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--default-renderer",
        action="store_true",
        help="Use Edge defaults instead of the development launcher's raster setting.",
    )
    parser.add_argument(
        "--scale",
        type=float,
        choices=[1, 1.25, 1.5, 1.75, 2, 2.5, 3],
        default=2,
        help="Windows display scale factor (e.g. 1.75 for 175%%).",
    )
    options = parser.parse_args()
    default_renderer = options.default_renderer
    print(
        "Edge default raster"
        if default_renderer
        else "Development raster (--disable-skia-graphite)"
    )
    with TemporaryDirectory(prefix="otora-perf-") as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            profile,
            channel="msedge",
            headless=True,
            offline=True,
            viewport={
                "width": math.ceil(3840 / options.scale),
                "height": math.ceil(2160 / options.scale),
            },
            device_scale_factor=options.scale,
            args=[
                "--allow-file-access-from-files",
                "--disable-background-networking",
                "--mute-audio",
                *([] if default_renderer else ["--disable-skia-graphite"]),
            ],
        )
        try:
            tab = browser.new_page()
            tab.set_default_timeout(8000)
            errors = []
            tab.on("pageerror", lambda error: errors.append(str(error)))
            benchmark(tab)
            if errors:
                raise AssertionError(errors)
        finally:
            browser.close()
