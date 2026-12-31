"""Measure hover and click-to-seek feedback with real pointer events in muted, offline Edge."""

from datetime import UTC, datetime, timedelta

from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright

# Sample outside the playhead, thin line and quiet waveform. Only their
# light reaches this strip. Read the actual frame, never force a redraw.
PIXELS = """() => {
  const c = wc.getContext('2d'), w = wave.clientWidth;
  const alpha = fraction => {
    const x = Math.round((wc.width-w)/2 + fraction*w);
    const p = c.getImageData(x-14, Math.round(wc.height/2)+5, 28, 8).data;
    let total = 0;
    for (let i=3; i<p.length; i+=4) total += p[i];
    return total;
  };
  // Aim at physical bar centers, not the transparent gaps between them.
  const n = Math.floor(w/4);
  const body = fraction => {
    const x = (wc.width-w)/2 + Math.round(Math.floor(fraction*n)*w/n) + 1;
    return Array.from(c.getImageData(x, Math.floor(wc.height/2), 1, 1).data);
  };
  return [[.25,.5,.75].map(alpha), [.1,.35,.5,.65,.9].map(body)];
}"""


def hover(page, target):
    bounds = page.locator("#wave").bounding_box()
    x, y = bounds["x"] + target * bounds["width"], bounds["y"] + bounds["height"] / 2
    page.mouse.move(x, y)
    return x, y


def press(page, target=.75):
    x, y = hover(page, target)
    page.mouse.down()
    assert page.evaluate("t => !!scrub && Math.abs(currentTime()/trackDuration()-t)<.005", target)
    return x, y


def moving_span(rows):
    played, *span, unplayed = zip(*rows)
    for stable in (played, unplayed):
        # Readback may round premultiplied RGB channels differently by one.
        assert all(max(channel) - min(channel) <= 2 for channel in zip(*stable)), stable
    for column in span:
        yield [color[3] for color in column]


def check_hover(page, style):
    page.mouse.move(0, 0)
    page.evaluate("s => configure({progressStyle:s})", style)
    page.evaluate("lyricTest.set(72)")
    page.clock.fast_forward(1600)
    assert page.evaluate("linePhase") == int(style == "line")
    seeks = page.evaluate("lyricTest.seeks.length")
    samples = [page.evaluate(PIXELS)]
    for entering in (True, False):
        if entering:
            hover(page, .75)
        else:
            page.mouse.move(0, 0)
        # Sample at 16, 80, 200 and 350 ms with the pointer completely still.
        for step in (16, 64, 120, 150):
            page.clock.fast_forward(step)
            assert page.evaluate("!scrub && !seekGlow && !state.playing && currentTime()===72")
            samples.append(page.evaluate(PIXELS))
    assert page.evaluate("lyricTest.seeks.length") == seeks
    halos, rows = zip(*samples)
    old, middle, point = zip(*halos)
    print(style, "hover", [row[2][3] for row in rows], "halo", point)
    assert not any(old + middle) and point[0] == point[-1] == 0, halos
    assert point[1] < point[2] < point[3] == point[4] >= point[5] > point[6] > point[7] >= 0, point
    for levels in moving_span(rows):
        base, start, rise, peak, held, leave, fall, tail, end = levels
        assert base <= start < rise < peak == held < rows[0][0][3], levels
        assert held >= leave > fall > tail >= end == base, levels
        assert start - base <= 5 and held - leave <= 5, levels


def check_fill(rows, backward):
    for levels in moving_span(rows):
        assert levels == sorted(levels, reverse=backward), levels
        assert abs(levels[1] - levels[0]) <= 8, levels
        assert len(set(levels[1:6])) >= 4, levels
        assert levels[-1] == levels[-2] == rows[0][-1 if backward else 0][3], levels


def check_reverse(page):
    # Reverse halfway through the first click. Exit the slider between
    # clicks so normal hover trails cannot obscure the fill underneath.
    def level():
        return page.evaluate(PIXELS)[1][2][3]

    page.mouse.move(0, 0)
    page.evaluate("lyricTest.set(72)")
    page.clock.fast_forward(1000)
    low = level()
    press(page)
    page.mouse.up()
    page.clock.fast_forward(180)
    partial = level()
    page.mouse.move(0, 0)
    press(page, .25)
    page.mouse.up()
    page.clock.fast_forward(16)
    start = level()
    page.clock.fast_forward(180)
    retreat = level()
    page.clock.fast_forward(450)
    assert abs(start - partial) <= 8 and start > retreat > low == level(), (low, partial, start, retreat)


def check_glow(page, style, playing, backward):
    destination = .25 if backward else .75
    page.mouse.move(0, 0)
    page.evaluate("s => configure({progressStyle:s})", style)
    page.evaluate("([t,live]) => lyricTest.set(t,live)", [216 if backward else 72, playing])
    page.clock.fast_forward(1600)
    assert page.evaluate("[linePhase,playLight]") == [int(style == "line"), int(playing)]
    # Cover both a visible hover preview and a move/click in the same frame.
    if playing:
        hover(page, destination)
        page.clock.fast_forward(80)
    rows = [page.evaluate(PIXELS)[1]]
    if playing and not backward:
        assert rows[0][-1][3] < rows[0][2][3] < rows[0][0][3], rows[0]
    press(page, destination)
    frames = []
    previous = 0
    for age in (16, 80, 165, 260, 340, 420, 640):
        page.clock.fast_forward(age - previous)
        previous = age
        halos, colors = page.evaluate(PIXELS)
        frames.append(halos[::-1] if backward else halos)
        rows.append(colors)
        if age == 80:
            page.mouse.up()
    old, middle, target = zip(*frames)
    print(style, "playing" if playing else "paused", destination, "fill", [row[2][3] for row in rows])
    check_fill(rows, backward)
    assert page.evaluate("t => Math.abs(currentTime()/trackDuration()-t)<.01", destination)
    assert page.evaluate("state.playing") is playing
    assert not any(middle) and not page.evaluate("!!seekGlow"), frames
    assert target[0] < target[1] < target[2] > target[3] > target[4] > target[5] > target[6], frames
    assert (target[-1] > 0) == playing, frames
    if playing:
        assert old[0] > old[1] > old[2] > 0 and not any(old[4:]), frames
    else:
        assert not any(old), frames


def verify(page):
    start = datetime.now(UTC)
    page.clock.install(time=start)
    page.goto((ROOT / "ui/index.html").as_uri())
    # A seek preserves transport state in the player.
    page.evaluate(BRIDGE.replace("jump(p.value)", "jump(p.value, playing)"),
                  {"lyrics": fixture(), "initial": 72, "duration": 288})
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced && samples.length")
    page.evaluate("configure({autoHideLyrics:false})")
    page.evaluate("go('immersive')")
    page.wait_for_function("!transition && !flight && !chromeMotion && glassAmount()===1")
    page.clock.pause_at(start + timedelta(minutes=1))
    page.evaluate("samples.fill(.15)")
    for style in ("wave", "line"):
        check_hover(page, style)
        for playing in (True, False):
            for backward in (False, True):
                check_glow(page, style, playing, backward)
        check_reverse(page)
    page.evaluate("lyricTest.set(72)")
    x, y = press(page)
    page.mouse.move(x + 3, y)
    assert page.evaluate("!!seekGlow")
    page.mouse.move(x + 6, y)
    assert page.evaluate("!!scrub && !seekGlow")
    page.mouse.up()
    for mode in ("disabled motion", "pure listening", "classic"):
        page.mouse.move(0, 0)
        if mode == "disabled motion":
            page.evaluate("configure({motion:false})")
        elif mode == "pure listening":
            page.evaluate("configure({motion:true,pureListening:true})")
        else:
            # Finish the skin swap without advancing the native CSS timeline.
            page.evaluate("configure({pureListening:false, motion:false})")
            page.evaluate("changeLyricStyle('classic')")
            page.evaluate("configure({motion:true})")
            assert page.evaluate("!chromeMotion && glassAmount()===0")
        page.evaluate("lyricTest.set(72)")
        page.clock.fast_forward(1000)
        press(page)
        assert not page.evaluate("!!seekGlow"), mode
        page.clock.fast_forward(16)
        before = page.evaluate(PIXELS)
        page.mouse.up()
        page.clock.fast_forward(149)
        assert page.evaluate(PIXELS) == before, mode
    print("Drag cancellation, disabled motion, pure listening and classic passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        try:
            tab = browser.new_page(offline=True, viewport={"width": 1440, "height": 860})
            errors = []
            tab.on("pageerror", lambda e: errors.append(str(e)))
            verify(tab)
            assert not errors, errors
        finally:
            browser.close()
