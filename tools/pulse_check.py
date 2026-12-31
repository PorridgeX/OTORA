"""Exercise PULSE, lyric style pins and track changes in isolated, silent Edge."""

from liquid_check import DESKTOP, LAYOUT, PROBE
from lyrics_check import (
    BRIDGE,
    INTERVAL,
    ROOT,
    ROWS,
    click_tool,
    expect_words,
    fixture,
    hover_tools,
    point,
    sync_playwright,
)

# Keep the clock stopped at the same word. Changes originate in the status
# stream, never the transport controls or the app's internal style setters.
MOCK = """([fallback, development, labs]) => {
  const bridge = window.pywebview.api, invoke = bridge.invoke;
  const test = Object.assign(lyricTest, {writes:[], forbidden:[], plans:[]});
  if (fallback) {
    const get = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function(type,...args) {
      return type==='webgl2' ? null : get.call(this,type,...args);
    };
  }
  const pins = {track:{1:'pulse',5:'pulse',6:'pulse'}, album:{first:'classic'}, artist:{paper:'liquid'}};
  let id = 1;
  function status(s) {
    const artistNames = id===4 ? ['Ink'] : ['Ink','Paper'];
    return {...s, index:id-1, count:6, peak:.75, spectrum:Array(64).fill(.42),
      track:{...s.track,id,title:'纸桥 '+id,artistNames,artist:artistNames.join(' / '),
        releaseKey:id<=2?'first':'second',albumKey:'same-title'}};
  }
  test.switchTo = async next => {
    id = next;
    applyStatus((await bridge.invoke('status')).data);
  };
  bridge.invoke = async(op,p) => {
    if (op==='lyricPin') {
      test.writes.push(structuredClone(p));
      return {data:true};
    }
    if (op==='pulse') {
      if (p.cancel) {
        if (test.held && test.held===p.token) test.cancelled = true;
        return {data:true};
      }
      test.plans.push(p.id);
      if (p.id===test.holdNext) {
        test.holdNext = null;
        test.held = p.token;
        await new Promise(resolve => test.resume = resolve);
      }
      return {data:{fps:1,bpm:120+p.id,confidence:.94,beats:[36,36.5,37],
        envelope:Array(42).fill([180,150,105,162])}};
    }
    if (op==='queue') return {data:{items:[],total:6}};
    if (op==='covers') return {data:{}};
    if (!['init','status','lyrics','wave','discover','tracks'].includes(op)) test.forbidden.push([op,p]);
    const result = await invoke(op,p);
    if (op==='init') {
      const data = result.data;
      data.lyricPins = pins;
      data.development = development;
      data.summary.scenes = [1,2,3,4,5,6];
      data.state = status(data.state);
      Object.assign(data.settings,{labPulse:labs,labLiquid:labs,
        lyricStyle:'ambient',japaneseReading:'off',autoHideLyrics:false,spectrum:true});
    }
    if (op==='status') result.data = status(result.data);
    return result;
  };
}"""


def boot(page, *, fallback=False, development=False, labs=True):
    page.goto((ROOT / "ui/index.html").as_uri())
    score = fixture()
    score["lines"][0]["text"] = "あおい紙の橋"
    page.evaluate(
        BRIDGE,
        {"lyrics": score, "initial": point(12, 0.75), "duration": ROWS * INTERVAL},
    )
    page.evaluate(MOCK, [fallback, development, labs])
    if labs and not fallback:
        # Reuse the canvas probe before WebGL discards the drawing buffer.
        page.evaluate(PROBE.replace("liquidCanvas", "pulseCanvas"))
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced && !!Artwork.source")
    assert page.evaluate("lyricTest.plans") == []
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function(
        "view==='immersive' && !transition && !flight && !chromeMotion"
    )
    page.evaluate("document.fonts.ready.then(() => true)")


def expect_style(page, song, style, locked):
    page.wait_for_function(
        "id=>+listening.dataset.track===id && !skinChange && !chromeMotion && lyrics.synced",
        arg=song,
    )
    actual = page.evaluate("""() => [
      track.id, cfg.lyricStyle, +listening.dataset.track, defaultLyricStyle,
      $$('.lyricModes [aria-pressed=true]').map(b=>b.dataset.act),
      $('[data-act=pinLyricStyle]').ariaPressed,
      document.body.classList.contains('pulseView'),
      document.body.classList.contains('liquidView'), lyricTest.forbidden,
      localStorage.getItem('otora.dev.pulse'), localStorage.getItem('otora.dev.liquidLyrics')
    ]""")
    assert actual == [
        song,
        style,
        song,
        "ambient",
        ["lyricStyle." + style],
        str(locked).lower(),
        style == "pulse",
        style == "liquid",
        [],
        None,
        None,
    ], actual
    expect_words(page, 12, 0.75)
    if style == "pulse":
        page.wait_for_function(
            "id => $('.pulseCaption b')?.textContent === (120+id)+' BPM'", arg=song
        )


def verify_controls(page, fallback):
    webgl = not fallback and page.evaluate("lyricTest.gl")
    if not webgl:
        page.locator("#pulseCanvas").wait_for(state="hidden")
        canvas = page.locator(".pulseSurface canvas:not(#pulseCanvas)")
        canvas.wait_for()
        assert canvas.evaluate("""canvas => {
          const strip = canvas.getContext('2d').getImageData(0,canvas.height>>1,canvas.width,1);
          return new Set(new Uint32Array(strip.data.buffer)).size > 8;
        }""")
        print("Canvas fallback rendered", flush=True)
    else:
        page.wait_for_function("lyricTest.drawn()")
        print("WebGL 2 scene rendered", flush=True)

    scenes = set()
    for _ in range(4):
        before = page.locator(".pulseSurface").get_attribute("data-scene")
        scenes.add(before)
        click_tool(page, "pulseScene")
        page.wait_for_function(
            "scene=>$('.pulseSurface').dataset.scene!==scene", arg=before
        )
        if webgl:
            assert page.locator("#pulseCanvas").is_visible()
    assert scenes == {"space", "field", "rotor", "rift"}
    click_tool(page, "pulsePanorama")
    page.locator("#verses").wait_for(state="hidden")
    click_tool(page, "pulsePanorama")
    page.locator("#verses").wait_for()
    expect_words(page, 12, 0.75)


def verify_layout(page):
    # Both translation and Japanese reading controls must fit.
    required = {
        "pinLyricStyle",
        "lyricStyle.pulse",
        "pulseScene",
        "pulsePanorama",
        "readingMenu",
        "translate",
        "alignLyrics",
        "lyricOptions",
        "line.12",
    }
    for width, height in (
        (1344, 810),
        (480, 880),
        (480, 420),
        (516, 480),
        (690, 670),
        (936, 650),
    ):
        page.set_viewport_size({"width": width, "height": height})
        hover_tools(page)
        page.wait_for_function("""() => !$$('#transport,#nav,#verses,#sleeve,#listenTools')
            .some(el => el.getAnimations().length)""")
        controls = page.evaluate(LAYOUT)
        assert required.issubset(controls), (width, height, controls)
    page.set_viewport_size(DESKTOP)
    print("Desktop, narrow and portrait controls fit and respond", flush=True)


def verify_pins(page):
    # The current song already has a pin. Changing modes updates only this
    # pin. Clearing it reveals the album's preference immediately.
    click_tool(page, "lyricStyle.ambient")
    expect_style(page, 1, "ambient", True)
    click_tool(page, "pinLyricStyle")
    expect_style(page, 1, "classic", False)
    click_tool(page, "pinLyricStyle")
    expect_style(page, 1, "classic", True)
    click_tool(page, "lyricStyle.pulse")
    expect_style(page, 1, "pulse", True)

    # Track 3 shares the album title but belongs to a different release.
    # Its second credited artist has a style. Track 4 has no matching pins.
    for song, style in (
        (2, "classic"),
        (3, "liquid"),
        (4, "ambient"),
        (5, "pulse"),
        (6, "pulse"),
    ):
        page.evaluate("id=>lyricTest.switchTo(id)", song)
        expect_style(page, song, style, song in (5, 6))
    click_tool(page, "pinLyricStyle")
    expect_style(page, 6, "liquid", False)

    # A stale worker result must not replace the next song's tempo.
    page.evaluate("lyricTest.holdNext = 5")
    page.evaluate("lyricTest.switchTo(5)")
    page.wait_for_function("!!lyricTest.held")
    page.evaluate("lyricTest.switchTo(1)")
    expect_style(page, 1, "pulse", True)
    assert page.evaluate("lyricTest.cancelled")
    page.evaluate("lyricTest.resume()")
    page.evaluate(
        "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))"
    )
    expect_style(page, 1, "pulse", True)

    # Interrupt a skin transition, then skip two tracks before their covers
    # can finish. Only the final song's tempo should appear.
    page.evaluate("lyricTest.switchTo(2)")
    page.wait_for_function("listening.dataset.track==='2'")
    page.evaluate("""async () => {
      for (const id of [3,4,1]) {
        await lyricTest.switchTo(id);
        await new Promise(requestAnimationFrame);
      }
    }""")
    expect_style(page, 1, "pulse", True)
    writes = page.evaluate("lyricTest.writes")
    assert writes == [
        {"kind": "track", "key": str(song), "style": style}
        for song, style in (
            (1, "ambient"),
            (1, ""),
            (1, "classic"),
            (1, "pulse"),
            (6, ""),
        )
    ], writes
    print(
        "Saved pins, precedence, fast track changes and unchanged transport/default passed",
        flush=True,
    )


def verify_labs(page):
    # Flip each gate without reloading the page or unlocking the current song.
    page.evaluate("""() => {
      const bridge = window.pywebview.api, invoke = bridge.invoke;
      lyricTest.saves = [];
      bridge.invoke = async (op,p) => {
        if (op !== 'config') return invoke(op,p);
        lyricTest.saves.push(structuredClone(p));
        return {data:p};
      };
    }""")
    click_tool(page, "lyricOptions")
    general = page.locator("#tab-general")
    general.click()
    assert not page.locator("#pulseSettings,#liquidSettings").count()

    def toggle(name, enabled):
        page.locator(f'#pref-general label:has(input[name="{name}"])').click()
        page.wait_for_function("([name,v])=>cfg[name]===v", arg=[name, enabled])

    toggle("labPulse", True)
    expect_style(page, 1, "pulse", True)
    assert page.locator(".lyricModes button").count() == 3
    assert not page.locator("#liquidSettings").count()
    page.locator("#tab-visual").click()
    page.locator("#pulseSettings").scroll_into_view_if_needed()
    page.wait_for_function("""() => {
      const c = document.querySelector('#pulsePreview');
      return c.width > 1 && new Set(new Uint32Array(
        c.getContext('2d').getImageData(0,c.height>>1,c.width,1).data.buffer)).size>8;
    }""")
    for key, value in (("pulseKick", 0), ("pulseSnare", 185)):
        control = page.locator("#" + key)
        assert control.input_value() == "100"
        count = page.evaluate("lyricTest.saves.length")
        control.evaluate("""(el,v) => {
          el.value = v;
          el.dispatchEvent(new Event('input',{bubbles:true}));
        }""", value)
        assert page.evaluate("key => cfg[key]", key) == value
        assert page.evaluate("lyricTest.saves.length") == count
        assert page.locator(f'output[for="{key}"]').inner_text() == f"{value}%"
        control.dispatch_event("change")
        assert page.evaluate("lyricTest.saves.at(-1)") == {key: value}
    assert page.evaluate("[cfg.pulseKick,cfg.pulseSnare]") == [0, 185]
    page.locator("#resetPulseDrums").click()
    assert page.evaluate("lyricTest.saves.at(-1)") == {"pulseKick": 100, "pulseSnare": 100}
    general.click()
    toggle("labLiquid", True)
    assert page.locator(".lyricModes button").count() == 4
    toggle("labPulse", False)
    expect_style(page, 1, "classic", False)
    assert not page.locator("#pulseSettings,[data-act=pulseScene]").count()
    assert page.locator("#liquidSettings").count() == 1
    toggle("labLiquid", False)
    assert page.locator(".lyricModes button").count() == 2
    assert not page.evaluate("lyricTest.writes")
    print("Live lab switches, dormant pins, drum preview and independent sliders passed", flush=True)


def run(page):
    boot(page)
    expect_style(page, 1, "pulse", True)
    verify_controls(page, False)
    verify_pins(page)
    boot(page, fallback=True)
    expect_style(page, 1, "pulse", True)
    verify_controls(page, True)
    verify_layout(page)
    # Disabled labs hide experimental pins and honor the remaining album pin.
    boot(page, labs=False)
    expect_style(page, 1, "classic", False)
    assert page.locator(".lyricModes button").count() == 2
    assert not page.locator("#pulseCanvas").count()
    assert not page.evaluate("lyricTest.plans")
    print("Disabled labs ignore experimental pins", flush=True)
    verify_labs(page)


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
            tab.on(
                "console",
                lambda m: errors.append(m.text) if "GL_INVALID" in m.text else None,
            )
            run(tab)
        finally:
            browser.close()
        assert not errors, errors[:3]
