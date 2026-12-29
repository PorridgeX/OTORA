"""Test reversible immersive lighting in a muted, offline Edge profile."""

from io import BytesIO
from itertools import pairwise

from lyrics_check import BRIDGE, ROOT, fixture, point, sync_playwright
from PIL import Image

# Keep the decoder clock stationary mid-word, as during a buffered seek.
# Only the requested transport state changes. This makes the very same
# glyph, translation and playhead pixels comparable throughout each fade.
PROBE = """() => {
  const bridge = window.pywebview.api, invoke = bridge.invoke;
  let requested = false;
  bridge.invoke = async (op, args) => {
    if (op === 'control' && args.action === 'toggle') {
      requested = !requested;
      op = 'status';
    }
    const result = await invoke(op, args);
    if (op === 'status') Object.assign(result.data, {playRequested:requested, loading:requested});
    return result;
  };
  const css = (selector, pseudo) => getComputedStyle($(selector), pseudo);
  // The first shadow is the light. The second on the transport button is
  // a cast shadow that should survive even when the light is off.
  const alpha = value => Number(value.match(/(?:, |\\/ )([.0-9e+-]+)\\)/)?.[1]);
  window.readHalos = () => {
    const word = !!$('#verses .at .word.lit');
    const x = (wc.width-wave.clientWidth)/2 + wave.clientWidth * currentTime()/trackDuration();
    const ctx = wc.getContext('2d');
    const halo = ctx.getImageData(Math.floor(x), Math.floor(wc.height/2)-7, 1, 1).data[3];
    return {
      main: alpha(word ? css('.at .word.lit').filter : css('.at .original').textShadow),
      extra: alpha(word ? css('.at .lyricInk.lit').filter : css('.at .lyricExtra').textShadow),
      title: alpha(css('#sleeve h1').textShadow),
      nav: alpha(css('#nav .chosen').textShadow),
      underline: alpha(css('#nav', '::after').boxShadow),
      transport: alpha(css('#transport .primary').boxShadow),
      elapsed: alpha(css('#elapsed').textShadow),
      playhead: halo
    };
  };
  window.fadeUntil = async target => {
    const start = performance.now(), values = [playLight];
    let midway;
    await control('toggle');
    do {
      await new Promise(requestAnimationFrame);
      values.push(playLight);
      if (!midway && playLight >= .4 && playLight <= .6) midway = readHalos();
      if (performance.now() - start > 3000) throw Error('Light did not reach ' + target);
    } while (requested ? playLight < target : playLight > target);
    return {values, midway, elapsed:performance.now()-start};
  };
}"""


def fade(page, target, seconds=None):
    result = page.evaluate("t => fadeUntil(t)", target)
    values = result["values"]
    direction = 1 if target > values[0] else -1
    assert all(0 <= (b - a) * direction <= .35 for a, b in pairwise(values)), result
    if seconds is not None:
        assert seconds * .75 < result["elapsed"] / 1000 < seconds * 1.6, result
    return result


def volume_light(page):
    # Edge doesn't expose the native range thumb's shadow to getComputedStyle.
    # Sample just above its white core against the stationary backdrop.
    image = Image.open(BytesIO(page.locator("#volume").screenshot())).convert("L")
    x, y = image.width // 2, image.height // 2
    return sum(image.getpixel((x, y - d)) for d in (6, 7, 8))


def verify(page):
    page.set_default_timeout(5000)
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"lyrics": fixture(), "initial": point(12, .25), "duration": 288})
    page.evaluate(PROBE)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced && samples.length")
    page.evaluate("configure({autoHideLyrics:false, ambientDimming:false, volume:.5})")
    page.evaluate("go('immersive')")
    page.wait_for_function("!transition && !flight && !chromeMotion && glassAmount()===1")
    for row, style in ((12, "wave"), (15, "line")):
        page.evaluate("s => configure({progressStyle:s})", style)
        page.evaluate("t => lyricTest.set(t)", point(row, .25))
        page.wait_for_function("""i => lyricTest.inspect().index===i && linePhase===lineTarget &&
            playLight===0 && !!$('.at .word.lit')===(i===12)""", arg=row)
        before = page.evaluate("lyricTest.inspect().progress")
        off = volume_light(page)
        rising = fade(page, 1, .75)
        assert volume_light(page) > off + 15
        lit = page.evaluate("readHalos()")
        falling = fade(page, 0, 1.3)
        dark = page.evaluate("readHalos()")
        assert all(v == 0 for v in dark.values()), dark
        for halfway in (rising["midway"], falling["midway"]):
            assert all(0 < halfway[key] < lit[key] for key in lit), (halfway, lit)
        assert page.evaluate("lyricTest.inspect().progress") == before
        print(f"{style} fade: {rising['elapsed']:.0f} ms on, {falling['elapsed']:.0f} ms off")

    # Reverse twice before reaching either endpoint.
    assert .45 <= fade(page, .45)["values"][-1] < .8
    assert .01 < fade(page, .24)["values"][-1] <= .24
    fade(page, 1)
    page.evaluate("configure({motion:false})")
    page.evaluate("control('toggle')")
    page.wait_for_function("playLight===0", timeout=400)
    assert all(v == 0 for v in page.evaluate("readHalos()").values())
    page.evaluate("control('toggle')")
    page.wait_for_function("playLight===1", timeout=400)
    assert all(v > 0 for v in page.evaluate("readHalos()").values())
    page.evaluate("changeLyricStyle('classic')")
    page.wait_for_function("!chromeMotion && glassAmount()===0")
    classic = page.evaluate("readHalos().main")
    page.evaluate("control('toggle')")
    page.wait_for_function("playLight===0", timeout=400)
    assert classic > 0 and page.evaluate("readHalos().main") == classic
    assert page.evaluate("getComputedStyle($('#elapsed')).textShadow==='none'")
    print("Immersive word, line, translation, controls and playhead fades passed, including reversals and still mode")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        try:
            tab = browser.new_page(offline=True, viewport={"width": 1280, "height": 720})
            errors = []
            tab.on("pageerror", lambda e: errors.append(str(e)))
            verify(tab)
            assert not errors, errors
        finally:
            browser.close()
