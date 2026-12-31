"""Exercise the experimental lyric skin in offline, muted Edge. Use --preview for PNGs."""

import sys

from lyrics_check import (
    BRIDGE,
    INTERVAL,
    ROOT,
    ROWS,
    click_tool,
    expect_words,
    fixture,
    point,
    sync_playwright,
)

DESKTOP = {"width": 1344, "height": 810}
LIQUID = "body.liquidView #listening.liquidLyrics"
SLIDERS = (
    "liquidClarity",
    "liquidBrightness",
    "liquidRefraction",
    "liquidShine",
    "liquidMotion",
)

# Use the bundled cover sheet and the same synthetic clock as lyrics_check.
MOCK = """([lab, fallback]) => {
  if (fallback) {
    const get = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function(type, ...args) {
      return type === 'webgl2' ? null : get.call(this, type, ...args);
    };
  }
  const bridge = window.pywebview.api, invoke = bridge.invoke;
  lyricTest.writes = [];
  bridge.invoke = async (op, p) => {
    if (op === 'config') lyricTest.writes.push(structuredClone(p));
    if (op === 'favorite') {
      const {data} = await invoke('status');
      return {data:Object.assign(data.track, {favorite:p.value})};
    }
    if (op === 'control' && p.action === 'toggle') {
      const {data} = await invoke('status');
      lyricTest.set(data.position, !data.playing);
      return invoke('status');
    }
    const result = await invoke(op, p);
    if (op === 'init') {
      result.data.development = false;
      result.data.summary.scenes = [1];
      if (fallback) result.data.state.track.artist = 'A very long artist credit for the narrow sleeve';
      Object.assign(result.data.settings, {labLiquid:lab, autoHideLyrics:false, spectrum:true});
    }
    return result;
  };
}"""

# Sample the displayed pass once per canvas size, before Edge discards it.
# Do not change context settings or ask the renderer to draw extra frames.
PROBE = """() => {
  lyricTest.gl = !!document.createElement('canvas').getContext('webgl2');
  if (!lyricTest.gl) return;
  const tile = document.createElement('canvas');
  tile.width = 32;
  tile.height = 20;
  const ctx = tile.getContext('2d', {willReadFrequently:true});
  const proto = WebGL2RenderingContext.prototype, draw = proto.drawArrays;
  let sampled;
  proto.drawArrays = function(...args) {
    draw.apply(this, args);
    const canvas = this.canvas;
    if (canvas.id !== 'liquidCanvas' || this.getParameter(this.FRAMEBUFFER_BINDING)) return;
    const {width, height} = canvas;
    if (sampled?.canvas === canvas && sampled.width === width && sampled.height === height) return;
    ctx.globalCompositeOperation = 'copy';
    ctx.drawImage(canvas, 0, 0, 32, 20);
    const rgba = ctx.getImageData(0, 0, 32, 20).data;
    if (new Set(new Uint32Array(rgba.buffer)).size > 8) sampled = {canvas, width, height};
  };
  lyricTest.drawn = () => {
    const canvas = document.querySelector('#liquidCanvas');
    if (!canvas || sampled?.canvas !== canvas || !canvas.checkVisibility({opacityProperty:true}))
      return false;
    const r = canvas.getBoundingClientRect();
    return r.left <= 1 && r.top <= 1 && r.right >= innerWidth-1 && r.bottom >= innerHeight-1 &&
      Math.abs(sampled.width / sampled.height - innerWidth / innerHeight) < .01;
  };
}"""

# Test actual rendered controls. The scroll mask can intentionally extend
# behind the bars, but the active words must stay clear and clickable.
LAYOUT = """() => {
  const boxes = [];
  const bar = $('#bar').getBoundingClientRect(), deck = $('#deck').getBoundingClientRect();
  const items = $$('#bar button, #listenTools button, #deck button, #wave, #sleeve button, #verses .at');
  for (const el of items) {
    if (!el.checkVisibility({opacityProperty:true, visibilityProperty:true})) continue;
    const name = el.matches('.brand') ? 'brand' : el.dataset.act || el.id;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0 || r.left < -1 || r.top < -1 ||
        r.right > innerWidth+1 || r.bottom > innerHeight+1)
      throw Error('Offscreen control: ' + name);
    if (el.closest('#listening') && (r.top < bar.bottom-1 || r.bottom > deck.top+1))
      throw Error('Overlaps player bars: ' + name);
    const hit = document.elementFromPoint(r.left+r.width/2, r.top+r.height/2);
    if (!el.contains(hit)) throw Error(name + ' covered by ' + hit?.outerHTML.slice(0,80));
    for (const [label, other] of boxes)
      if (Math.min(r.right,other.right)-Math.max(r.left,other.left)>1 &&
          Math.min(r.bottom,other.bottom)-Math.max(r.top,other.top)>1)
        throw Error('Overlap: ' + label + ' and ' + name);
    boxes.push([name,r]);
  }
  return boxes.map(([name]) => name);
}"""


def open_score(page, lab, *, fallback=False):
    page.goto((ROOT / "ui/index.html").as_uri())
    missing = page.locator('link[rel="stylesheet"]').evaluate_all(
        "links => links.filter(link => !link.sheet).map(link => link.href)"
    )
    assert not missing, missing
    page.evaluate(
        BRIDGE,
        {"lyrics": fixture(), "initial": point(12, 0.75), "duration": ROWS * INTERVAL},
    )
    page.evaluate(MOCK, [lab, fallback])
    if lab and not fallback:
        page.evaluate(PROBE)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced && !!Artwork.source")
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function(
        "view==='immersive' && !transition && !flight && !chromeMotion"
    )
    page.evaluate("document.fonts.ready.then(() => true)")
    expect_words(page, 12, 0.75)


def verify_layout(page, preview):
    webgl = page.evaluate("lyricTest.gl")
    for width, height in ((1344, 810), (480, 880), (480, 420), (960, 640)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_function("""() => !$$('#transport,#nav,#verses,#sleeve')
            .some(el => el.getAnimations().length)""")
        expect_words(page, 12, 0.75)
        if webgl:
            page.wait_for_function("lyricTest.drawn()")
        controls = page.evaluate(LAYOUT)
        assert {"toggle", "wave", "line.12", "lyricStyle.liquid"} <= set(controls), (
            controls
        )
        if preview:
            dest = ROOT / "build" / f"liquid-{width}x{height}.png"
            dest.parent.mkdir(exist_ok=True)
            page.screenshot(path=dest)
    print(
        "Player layouts passed with", "WebGL" if webgl else "CSS fallback", flush=True
    )


def verify_controls(page):
    click_tool(page, "translate")
    assert not page.locator("#verses .at small").count()
    click_tool(page, "translate")
    assert page.locator("#verses .at small").count() == 2
    page.locator('#verses [data-act="line.13"]').click()
    page.wait_for_function("lyricTest.inspect().index===13 && !pendingCommand")
    assert page.evaluate("lyricTest.seeks") == [point(13)]
    page.keyboard.press("ArrowRight")
    page.wait_for_function("lyricTest.inspect().index===14 && !pendingCommand")
    assert page.evaluate("lyricTest.seeks") == [point(13), point(13) + 5]
    page.locator("#wave").click()
    page.wait_for_function("lyricTest.seeks.length===3 && !pendingCommand")
    assert abs(page.evaluate("lyricTest.seeks.at(-1)") - ROWS * INTERVAL / 2) < 1
    page.locator('#deck [data-act="toggle"]').click()
    page.wait_for_function("state.playing && !pendingCommand")
    page.keyboard.press("Space")
    page.wait_for_function("!state.playing && !pendingCommand")
    page.keyboard.press("F11")
    page.wait_for_function("state.fullscreen")
    page.keyboard.press("Escape")
    page.wait_for_function("!state.fullscreen && view==='immersive'")
    assert page.locator(LIQUID).is_visible()
    page.keyboard.press("Escape")
    page.wait_for_function("view==='home' && !transition && !chromeMotion && !flight")
    assert not page.locator("body.liquidView").count()
    page.keyboard.press("l")
    page.wait_for_function(
        "view==='immersive' && !transition && !chromeMotion && !flight"
    )
    assert page.locator(LIQUID).is_visible()
    click_tool(page, "back")
    page.wait_for_function("view==='home' && !transition && !chromeMotion && !flight")
    print("Translation, seeking, playback, fullscreen and return passed", flush=True)


def verify_cover_return(page):
    # The library thumbnail moves with the glass deck. Compare the last
    # flying frame with the real thumbnail after the deck has settled.
    page.locator('#nav [data-act="library"]').click()
    thumb = page.locator("#deckTrack .art")
    thumb.click()
    settled = "!flight && !transition && !document.body.classList.contains('liquidMorph')"
    page.wait_for_function("view==='immersive' && " + settled)
    assert page.locator(LIQUID).is_visible()
    source, start, end = page.evaluate("""() => {
      const frame = el => {
        const {x,y,width} = el.getBoundingClientRect();
        return [x,y,width];
      };
      const source = frame($('#sleeve .large'));
      $('#listenTools .collapse').click();
      const art = flight.effect.target, start = frame(art);
      flight.currentTime = flight.effect.getComputedTiming().endTime;
      const end = frame(art);
      flight.currentTime = 0;
      return [source,start,end];
    }""")
    page.wait_for_function("view==='library' && " + settled)
    box = thumb.bounding_box()
    target = [box["x"], box["y"], box["width"]]
    for actual, expected in ((start, source), (end, target)):
        assert all(abs(a - b) < 0.2 for a, b in zip(actual, expected)), (actual, expected)
    print("Liquid cover lands on the restored library thumbnail", flush=True)


def appearance(page):
    click_tool(page, "lyricOptions")
    page.locator("#tab-visual").click()
    page.locator("#pref-visual").wait_for()
    return page.locator("#pref-visual #liquidSettings")


def verify_line_entry(page):
    # Re-enter a previously sung cue with two translations. The unsung ink
    # must stay between its endpoints, including the very first frame.
    page.mouse.move(20, 260)
    page.evaluate("t => lyricTest.set(t)", point(11, 2.9))
    page.wait_for_function("lineIndex === 11 && !scrollingRows.size")
    levels = page.evaluate("""t => {
      const row = $('#verses [data-act="line.12"]');
      const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
      function alpha(node) {
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = getComputedStyle(node).color;
        ctx.fillRect(0, 0, 1, 1);
        return getComputedStyle(row).opacity * ctx.getImageData(0, 0, 1, 1).data[3] / 255;
      }
      const sample = () => [alpha($$('.word', row).at(-1)),
        ...$$('small', row).map(label => alpha($$('.lyricInk', label).at(-1) || label))];
      const values = [sample()];
      lyricTest.set(t);
      syncLines(t);
      values.push(sample());
      const fades = row.getAnimations().filter(a => a instanceof CSSTransition);
      for (const ms of [16, 80, 160, 300, 520]) {
        for (const fade of fades) fade.currentTime = ms;
        values.push(sample());
      }
      return values;
    }""", point(12, .004))
    assert len(levels[0]) == 3
    for start, *frames, end in zip(*levels, strict=True):
        assert abs(start - frames[0]) < .01, levels
        assert all(min(start, end) - .005 <= n <= max(start, end) + .005 for n in frames), levels
    page.evaluate("t => lyricTest.set(t)", point(12, .75))
    expect_words(page, 12, .75)


def verify_idle_info(page):
    settings = appearance(page)
    toggle = settings.locator("#liquidHideTrackInfo")
    assert toggle.is_disabled() and not toggle.is_checked()
    page.locator("#tab-lyrics").click()
    page.locator('label:has([name="autoHideLyrics"])').click()
    page.locator("#tab-visual").click()
    assert toggle.is_enabled()
    settings.locator("label:has(#liquidHideTrackInfo)").click()
    assert toggle.is_checked()
    page.keyboard.press("Escape")
    page.locator("#mask").wait_for(state="hidden")
    page.mouse.move(20, 260)
    top = page.evaluate("lyricTest.inspect().top")
    page.wait_for_function("document.body.classList.contains('lyricsIdle')", timeout=5000)
    page.wait_for_function("""['#sleeve','#bar','#deck'].every(sel =>
      getComputedStyle($(sel)).visibility === 'hidden')""")
    assert page.locator("#sleeve .seat").is_hidden()
    assert abs(page.evaluate("lyricTest.inspect().top") - top) < 1
    page.mouse.move(60, 280)
    page.wait_for_function("""['#sleeve','#bar','#deck'].every(sel =>
      getComputedStyle($(sel)).opacity === '1')""")
    page.locator("#sleeve .seat").click(trial=True)
    print("Track info hides and wakes with the glass bars without moving lyrics", flush=True)


def verify_settings(page, saved=None):
    before = page.evaluate("lyricTest.writes")
    settings = appearance(page)
    settings.wait_for()
    settings.scroll_into_view_if_needed()
    sample = settings.locator("#liquidPreview")
    if saved is not None:  # Simulated WebGL 2 failure after reopening.
        settings.locator("#liquidFallback").wait_for()
        assert not sample.is_visible()
    elif page.evaluate("lyricTest.gl"):
        page.wait_for_function("""() => {
          const c = $('#liquidPreview canvas');
          return c.clientHeight > 0 && c.height === Math.round(c.clientHeight * devicePixelRatio);
        }""")
    sliders = {name: settings.locator("#" + name) for name in SLIDERS}
    defaults = dict.fromkeys(SLIDERS, "100")

    def values():
        result = {name: slider.input_value() for name, slider in sliders.items()}
        for name, value in result.items():
            assert sliders[name].get_attribute("aria-valuetext") == value + "%"
            assert settings.locator(f'output[for="{name}"]').inner_text() == value + "%"
        return result

    assert values() == (saved or defaults)
    if saved is None:
        # Exercise the native input and change events with distinct adjustments.
        for steps, slider in enumerate(sliders.values(), 1):
            slider.click(trial=True)
            for _ in range(steps):
                slider.press("ArrowLeft")
        changed = values()
        assert all(value != "100" for value in changed.values()), changed
    else:
        assert settings.locator("#liquidHideTrackInfo").is_checked()
        settings.locator("#resetLiquid").click()
        assert not settings.locator("#liquidHideTrackInfo").is_checked()
        changed = values()
        assert changed == defaults, changed
    page.keyboard.press("Escape")
    page.locator("#mask").wait_for(state="hidden")
    assert page.evaluate("lyricTest.writes") == before
    return changed


def verify(page, preview):
    open_score(page, True)
    heart = page.locator('#sleeve [data-act="heart"]')
    for style in ("liquid", "classic", "ambient", "liquid"):
        selected = click_tool(page, "lyricStyle." + style)
        assert selected.get_attribute("aria-pressed") == "true"
        assert page.locator('.lyricModes [aria-pressed="true"]').count() == 1
        assert page.locator(LIQUID).is_visible() == (style == "liquid")
        assert heart.is_visible() == (style == "liquid")
        expect_words(page, 12, 0.75)
        verify_line_entry(page)
    assert not page.evaluate(
        "lyricTest.seeks.length || lyricTest.writes.some(p => p.lyricStyle === 'liquid')"
    )
    heart.click()
    page.wait_for_function("track.favorite")
    heart.click()
    page.wait_for_function("!track.favorite")
    page.locator('#sleeve [data-act="trackMenu"]').click()
    page.locator("#menu").wait_for()
    page.keyboard.press("Escape")
    page.locator("#menu").wait_for(state="hidden")
    page.mouse.click(20, 260)
    verify_layout(page, preview)
    saved = verify_settings(page)
    verify_idle_info(page)
    verify_controls(page)
    verify_cover_return(page)
    # Reload within this isolated profile to test the experimental preference,
    # then disable the lab without clearing browser storage.
    open_score(page, True, fallback=True)
    assert page.locator(LIQUID).is_visible()
    page.locator(".liquidPoster").wait_for()
    assert "lyricStyle.liquid" in page.evaluate(LAYOUT)
    verify_settings(page, saved)
    click_tool(page, "lyricStyle.ambient")
    click_tool(page, "lyricStyle.liquid")
    open_score(page, False)
    assert not page.locator("body.liquidView, #listening.liquidLyrics").count()
    assert not page.locator('[data-act="lyricStyle.liquid"]').is_visible()
    assert page.locator(".lyricModes button:visible").count() == 2
    assert not appearance(page).count()
    assert not page.locator('#pref-visual input[id^="liquid"], #resetLiquid').count()
    print(
        "Glass sliders, persistence, reset and lab isolation passed",
        flush=True,
    )


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=[
                "--allow-file-access-from-files",
                "--disable-background-networking",
                "--enable-unsafe-swiftshader",
                "--mute-audio",
            ],
        )
        errors = []
        try:
            tab = browser.new_page(offline=True, viewport=DESKTOP)
            tab.set_default_timeout(8000)
            tab.on("pageerror", lambda error: errors.append(str(error)))
            verify(tab, "--preview" in sys.argv)
        finally:
            browser.close()
            if errors:
                raise AssertionError(errors)
