"""Exercise the sleeve, live cue and classic page using an offline local bridge."""
from lyrics_check import BRIDGE, INTERVAL, ROOT, ROWS, fixture, point, sync_playwright

COVERS = """() => {
  const api = pywebview.api, original = api.invoke;
  const tile = size => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#427485';
    ctx.fillRect(0, 0, size, size);
    return canvas.toDataURL();
  };
  const thumb = tile(760), poster = tile(1200);
  window.posters = [];
  api.invoke = async (op, p) => {
    if (op === 'covers') {
      if (p.poster) posters.push(p.ids);
      return {data:{1: p.poster ? poster : thumb}};
    }
    const response = await original(op, p);
    if (op === 'init') {
      Object.assign(response.data.settings, {lyricStyle:'classic', motion:true});
      response.data.state.track.title = '纸桥 (Studio version)';
    }
    return response;
  };
}"""


def check_navigation(page):
    page.evaluate("""() => {
      discardStagedScore();
      track.title = '纸桥';
      home(viewSeq, true);
      fitTitle();
    }""")
    # The large click target must not steal clicks from the controls on top.
    assert page.locator('#focus button').evaluate_all("""buttons => buttons.length && buttons.every(b => {
      const r = b.getBoundingClientRect();
      return document.elementFromPoint(r.x+r.width/2, r.y+r.height/2)?.closest('[data-act]') === b;
    })""")
    stage = page.locator('.stage').bounding_box()
    page.mouse.click(stage['x'] + stage['width'] * .47, stage['y'] + stage['height'] * .27)
    page.wait_for_function("view==='immersive' && !transition && !flight && !titleFlight")
    # Follow the closing edge up to the queue, then reverse mid-flight.
    page.evaluate("""() => {
      $('.brand').click();
      const sheet = $('.scorePaper'), desk = $('.stage .slope'), score = $('.scorePaper .slope');
      const photos = [$('#backprint'), $('.listenPrint', score)];
      const title = $('.titleTransfer > b');
      if (!title || title.parentNode.childElementCount !== 1) throw Error('Duplicated title');
      if (!getComputedStyle(sheet).clipPath.startsWith('inset(')) throw Error('Unclipped queue');
      const edges = main.getAnimations({subtree:true}).filter(a =>
        a instanceof CSSTransition && a.transitionProperty === 'width' &&
        [desk, score, sheet].includes(a.effect.target));
      const angles = new Set(), widths = new Set();
      for (const t of [0, 90, 140, 260, 400]) {
        for (const a of [...edges, ...titleFlight.motions]) a.currentTime = t;
        const width = desk.getBoundingClientRect().width;
        widths.add(width);
        // The upper end passes behind the queue before the lower end.
        // The picture must keep moving even after the visible width is full.
        for (const photo of photos) {
          if (Math.abs(photo.getBoundingClientRect().width - width) > .1)
            throw Error('Wallpaper separated from diagonal at ' + t + 'ms');
        }
        for (const css of [getComputedStyle(desk), getComputedStyle(score),
             getComputedStyle(sheet,'::before'), getComputedStyle(sheet,'::after')]) {
          angles.add(css.clipPath);
          if (Math.abs(parseFloat(css.width) - width) > .1) throw Error('Misaligned artwork');
        }
      }
      if (angles.size !== 1 || widths.size !== 5) throw Error('Rotating or stationary seam');
      const before = title.getBoundingClientRect();
      $('.stage').click();
      const after = $('.titleTransfer > b').getBoundingClientRect();
      if (['x','y','width'].some(k => Math.abs(before[k]-after[k]) > .1))
        throw Error('Title jumped when reopening');
    }""")
    page.wait_for_function("view==='immersive' && !transition && !flight && !titleFlight")
    page.locator('#nav [data-act=history]').click()
    page.wait_for_function("view==='history' && homeLyrics && !transition && !flight")
    page.locator('.brand').click()
    page.wait_for_function("view==='home' && !homeLyrics && !surface.inert && listening.inert")
    assert not page.locator('.titleTransfer').count()


def check(page):
    score = fixture()
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, dict(lyrics=score, initial=point(6, .2), duration=ROWS * INTERVAL))
    page.evaluate(COVERS)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && !Artwork.pending && !!lyrics.lines")
    page.wait_for_function("document.querySelector('#backprint .printHD')?.naturalWidth===1200")
    assert page.evaluate("posters") == [[1]]
    assert page.locator(".albumHero img").evaluate("e => e.naturalWidth") == 760
    assert page.locator("#focus .edition").text_content().strip() == "(Studio version)"
    assert page.locator("#focus h1").text_content() == "纸桥 (Studio version)"
    page.wait_for_function("i => $('.cueLink strong').textContent === lyrics.lines[i].text", arg=6)
    page.evaluate("t => lyricTest.set(t)", point(10, .2))
    page.wait_for_function("i => $('.cueLink strong').textContent === lyrics.lines[i].text", arg=10)
    page.locator(".cueLink").click()
    page.wait_for_function("view==='immersive' && !transition && !flight && !releaseIntro")
    page.wait_for_function("document.querySelector('.scorePaper .printHD')?.naturalWidth===1200")
    assert page.evaluate("posters") == [[1]]
    assert page.evaluate("lyricTest.inspect().index") == 10
    rail = page.locator(".cueRail")
    assert rail.is_visible()
    rect = rail.bounding_box()
    x = rect["x"] + rect["width"] / 2
    y = rect["y"] + rect["height"] * 35 / (ROWS - 1)
    page.mouse.move(x, y)
    assert rail.locator("b").text_content() == score["lines"][35]["text"]
    assert not page.evaluate("lyricTest.seeks")
    page.mouse.click(x, y)
    page.wait_for_function("lyricTest.inspect().index===35")
    assert page.evaluate("lyricTest.seeks") == [point(35)]
    page.mouse.move(20, 200)
    rail.focus()
    rail.press("ArrowDown")
    rail.press("Enter")
    page.wait_for_function("lyricTest.inspect().index===36")
    assert page.evaluate("lyricTest.seeks") == [point(35), point(36)]
    page.evaluate("startLyricCalibration()")
    assert not rail.is_visible()
    page.evaluate("followLine()")
    page.set_viewport_size({"width": 570, "height": 860})
    page.wait_for_function("!$('.printHD') && $('.cueRail').hidden")
    page.set_viewport_size({"width": 1344, "height": 768})
    page.wait_for_function("!!$('.printHD') && !$('.cueRail').hidden")
    page.evaluate("setArtActivityLevel('hidden')")
    assert page.locator(".printHD").count() == 0
    page.evaluate("setArtActivityLevel('active')")
    page.wait_for_function("!!$('.printHD')")
    page.evaluate("changeLyricStyle('ambient')")
    page.wait_for_function("!$('.printHD') && !$('.cueRail').clientWidth")
    page.evaluate("changeLyricStyle('classic')")
    page.wait_for_function("!!$('.printHD') && !!$('.cueRail').clientWidth")
    page.evaluate("lyrics = {...lyrics, synced:false}; writeLines()")
    assert not rail.is_visible()
    page.evaluate("toggleLyrics(false)")
    page.wait_for_function("view==='home' && !transition && !flight")
    page.wait_for_function("$('.cueLink strong').textContent==='展开歌词'")
    check_navigation(page)
    print("Passed: artwork, cues, seek, calibration, resize, memory release, shared title, seam and navigation")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                    args=["--allow-file-access-from-files", "--mute-audio"])
        tab = browser.new_page(viewport={"width": 1344, "height": 768}, device_scale_factor=2, offline=True)
        errors = []
        tab.on("pageerror", lambda error: errors.append(str(error)))
        tab.set_default_timeout(6000)
        try:
            check(tab)
        finally:
            browser.close()
            assert not errors, errors
