"""Check cover corner continuity in an offline browser with a mock player."""

from lyrics_check import BRIDGE, ROOT, fixture, point, sync_playwright


# Seek the real Web Animations effect in one task so the samples are not tied
# to machine load. Measure the displayed radius after the cover's scale.
TRACE = """reverse => {
  const art = window.testCover;
  const measure = () => {
    const style = getComputedStyle(art);
    return parseFloat(style.borderTopLeftRadius) * art.getBoundingClientRect().width /
      parseFloat(style.width);
  };
  const toggle = () => {
    document.querySelector('#utility [data-act=lyrics]').click();
    releaseIntro?.();
    flight?.pause();
    transition?.pause();
  };
  const sample = fraction => {
    if (flight) {
      if (art.parentElement !== main) throw Error('Original cover is not in transit');
      flight.currentTime = fraction * flight.effect.getTiming().duration;
      transition.currentTime = fraction * transition.effect.getTiming().duration;
    }
    return measure();
  };
  const start = measure(), turns = [];
  toggle();
  if (reverse) {
    for (const fraction of [.26, .18]) {
      const before = sample(fraction);
      toggle();
      turns.push([before, sample(0)]);
    }
  }
  const radii = [0,.12,.25,.45,.7,.99,1].map(sample);
  const animated = !!flight;
  flight?.finish();
  transition?.finish();
  return {start, turns, radii, animated};
}"""


def check(page, *, rounded, opening, reverse=False, motion=True):
    sample = page.evaluate(TRACE, reverse)
    page.wait_for_function("!flight && !transition && !releaseIntro")
    target = "#sleeve .art.large" if opening else ".albumHero .art.large"
    assert page.evaluate("s => document.querySelector(s) === testCover", target)
    assert page.locator(".art.large").count() == 1
    end = page.evaluate("parseFloat(getComputedStyle(testCover).borderTopLeftRadius)")
    start, radii = sample["start"], sample["radii"]
    assert sample["animated"] == motion, sample
    assert (end > 5 if opening and rounded else end == 0), (target, end)
    assert abs(radii[-1] - end) < .1, (sample, end)
    for before, after in sample["turns"]:
        assert before > .5 and abs(before - after) < .1, sample
    if not motion:
        assert all(abs(r - end) < .1 for r in radii), sample
    elif not rounded:
        assert not any(radii), sample
    else:
        if not reverse:
            assert abs(start - radii[0]) < .1, sample
        assert radii == sorted(radii, reverse=not opening), sample
        assert len({round(r, 1) for r in radii[1:-1]}) >= 3, sample
    print(target, [round(r, 2) for r in radii], "landed", end)


def verify(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE.replace("scenes:[]", "scenes:[1]"),
                  dict(lyrics=fixture(), initial=point(12), duration=300))
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && view === 'home' && lyrics.synced && Artwork.source")
    page.evaluate("document.fonts.ready.then(() => true)")
    page.evaluate("() => { window.testCover = document.querySelector('.albumHero .art.large'); }")
    for style, motion in (("ambient", True), ("classic", True), ("ambient", False)):
        page.evaluate("settings => configure(settings)", dict(lyricStyle=style, motion=motion))
        for opening in (True, False):
            check(page, rounded=style == "ambient", opening=opening, motion=motion)
        if style == "ambient" and motion:
            for opening in (True, False):
                check(page, rounded=True, opening=opening, reverse=True)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        try:
            tab = browser.new_page(offline=True, viewport={"width": 1344, "height": 810})
            tab.set_default_timeout(5000)
            errors = []
            tab.on("pageerror", lambda e: errors.append(str(e)))
            verify(tab)
            assert not errors, errors
        finally:
            browser.close()
