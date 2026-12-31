"""Regression check for PULSE falling back permanently on a fresh song.

Run python tools/pulse_switch_check.py with Playwright and Edge installed.
The offline bridge changes only track/status data. Keep WebGL2 enabled.
"""

from pulse_check import boot, click_tool, sync_playwright

# Read the completed frame before presentation discards the drawing buffer.
# Match the scene, track and audio clock: neither the previous dissolve canvas
# nor a successful shader compile alone counts as a rendered frame.
PROBE = """window.addEventListener('DOMContentLoaded', () => {
  const create = createPulseScene;
  const tile = document.createElement('canvas');
  tile.width = 32;
  tile.height = 20;
  const ctx = tile.getContext('2d', {willReadFrequently:true});
  const check = window.switchTest = {lost:0, failures:0};
  createPulseScene = canvas => {
    const renderer = create(canvas);
    if (!renderer || canvas.id !== 'pulseCanvas') return renderer;
    const gl = canvas.getContext('webgl2'), render = renderer.render;
    renderer.render = function(s,t,...args) {
      if (check.interrupt === s.trackId) {
        check.interrupt = null;
        check.failures++;
        throw Error('intentional draw interruption');
      }
      render.call(this,s,t,...args);
      const wanted = check.wanted;
      if (!wanted || gl.isContextLost() || s.trackId !== wanted.song ||
          canvas.parentElement?.dataset.scene !== wanted.scene) return;
      check.time = t;
      if (!wanted.live && Math.abs(t-wanted.seconds) > .001) return;
      if (wanted.live && !(t > wanted.seconds)) return;
      ctx.globalCompositeOperation = 'copy';
      ctx.drawImage(canvas,0,0,32,20);
      const bytes = ctx.getImageData(0,0,32,20).data;
      if (new Set(new Uint32Array(bytes.buffer)).size <= 8) return;
      check.canvas = canvas;
      check.wanted = null;
    };
    return renderer;
  };
});"""

CLOCK = """() => {
  const bridge = window.pywebview.api, invoke = bridge.invoke;
  let start, base, playing;
  bridge.invoke = async (op,p) => {
    const reply = await invoke(op,p);
    if (op === 'pulse' && !p.cancel) {
      reply.data.hits = Array.from({length:16}, (_,i) => [i*.1+.075, .94, .87, .5]);
    }
    if (op === 'status' && base != null) {
      // The decoder can still be loading at the instant the song changes.
      // Hold the first presented timestamp exactly until the test advances.
      Object.assign(reply.data, {playRequested:true, playing, loading:!playing,
        position:base+(playing ? (performance.now()-start)/1000 : 0)});
    }
    return reply;
  };
  switchTest.change = async request => {
    switchTest.wanted = request;
    base = request.seconds;
    playing = request.live;
    start = performance.now();
    await lyricTest.switchTo(request.song);
  };
}"""

PRESENTED = """song => {
  const c = document.querySelector('#pulseCanvas');
  return !switchTest.wanted && switchTest.canvas === c && !c.hidden &&
    lyricTest.drawn() && !c.getContext('webgl2').isContextLost() &&
    +listening.dataset.track === song && !Artwork.pending &&
    $('.pulseCaption b')?.textContent === (120+song)+' BPM';
}"""


def change(page, scene, song, seconds, *, live=False):
    request = {"song": song, "scene": scene, "seconds": seconds, "live": live}
    page.evaluate("request=>switchTest.change(request)", request)
    page.wait_for_function(PRESENTED, arg=song)


def check(page):
    page.add_init_script(PROBE)
    boot(page)
    assert page.evaluate("lyricTest.gl"), "This check requires WebGL 2"
    page.wait_for_function("lyricTest.drawn()")
    page.evaluate(CLOCK)
    scenes = set()
    for index in range(4):
        scene = page.locator(".pulseSurface").get_attribute("data-scene")
        scenes.add(scene)
        for song, time in ((5, 0), (6, .01), (5, .4), (1, 1.575)):
            change(page, scene, song, time)
        change(page, scene, 5, 0, live=True)
        page.wait_for_function("state.position >= 1.575 && lyricTest.drawn()")
        change(page, scene, 1, 0)
        print(scene, "WebGL2 track changes passed", flush=True)
        if index < 3:
            click_tool(page, "pulseScene")
            page.wait_for_function("prev=>$('.pulseSurface').dataset.scene!==prev", arg=scene)
    assert scenes == {"space", "field", "rotor", "rift"}

    # A draw exception must recover without a song or mode change.
    page.evaluate("switchTest.interrupt = 5")
    change(page, scene, 5, .4)
    assert page.evaluate("switchTest.failures") == 1

    # Simulate device loss without forcing fallback. The app may restore the
    # original context or replace the canvas, but must draw the new track.
    page.evaluate("""() => {
      const canvas = $('#pulseCanvas');
      const ext = canvas.getContext('webgl2').getExtension('WEBGL_lose_context');
      if (!ext) throw Error('WEBGL_lose_context unavailable');
      canvas.addEventListener('webglcontextlost', () => {
        switchTest.lost++;
        setTimeout(() => { if (canvas.isConnected) ext.restoreContext(); }, 120);
      }, {once:true});
      ext.loseContext();
    }""")
    page.wait_for_function("switchTest.lost === 1")
    change(page, scene, 6, 1.575)
    change(page, scene, 1, 0, live=True)
    page.wait_for_function("$('.pulseSurface').querySelectorAll('canvas').length === 1")
    assert page.evaluate("lyricTest.drawn() && !$('#pulseCanvas').hidden")
    assert page.evaluate("lyricTest.forbidden") == []
    print("WebGL2 recovered after context loss and subsequent song change", flush=True)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking",
                  "--enable-unsafe-swiftshader", "--mute-audio"],
        )
        errors = []
        try:
            tab = browser.new_page(offline=True, viewport={"width": 960, "height": 580})
            tab.set_default_timeout(12000)
            tab.on("pageerror", lambda e: errors.append(str(e)))
            tab.on("console", lambda m: errors.append(m.text) if "GL_INVALID" in m.text or
                   (m.text.startswith("PULSE ") and "intentional draw interruption" not in m.text) else None)
            check(tab)
            assert not errors, errors[:3]
        except Exception:
            print(errors[:3], tab.evaluate("""() => ({waiting:window.switchTest?.wanted,
              time:window.switchTest?.time, hidden:document.querySelector('#pulseCanvas')?.hidden,
              bpm:document.querySelector('.pulseCaption b')?.textContent})"""))
            raise
        finally:
            browser.close()
