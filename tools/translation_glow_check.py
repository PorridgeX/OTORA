"""Check sustained translation highlights with a synthetic clock in offline Edge."""

from lyrics_check import BRIDGE, ROOT, click_tool, sync_playwright

TRANSLATIONS = ["雨后天边的晴空。", "晴空！"]


def launch(page, ending):
    tokens = ["雨", "あ", "と", "の", ending]
    words = [{"text": text, "start": 2 + i / 2, "end": 2.5 + i / 2} for i, text in enumerate(tokens)]
    words[-1]["end"] = 8  # Sustain the last syllable from 4 to 8, then hold the line.
    line = {"text": "".join(tokens), "start": 2, "end": 10, "words": words, "translations": TRANSLATIONS}
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"initial": 2.25, "duration": 12, "lyrics": {"synced": True, "lines": [line]}})
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced")
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function("view==='immersive' && !transition && $('#verses .at .word.lit')")


def sample(page, position=None):
    if position is not None:
        page.evaluate("t => lyricTest.set(t)", position)
        page.wait_for_function(
            "percent => Math.abs(lyricTest.inspect().progress.at(-1) - percent) < .01",
            arg=max(0, min(100, (position - 4) * 25)),
        )
    return page.locator("#verses .at small").evaluate_all("""rows => rows.map(row => {
      const parts = [...row.querySelectorAll('.lyricInk')];
      const current = parts.filter(part => part.classList.contains('lit'));
      const still = parts.filter(part => !part.classList.contains('lit'));
      const flat = node => {
        const css = getComputedStyle(node);
        return css.filter === 'none' && css.textShadow === 'none' && css.backgroundImage === 'none';
      };
      return {
        text: row.textContent,
        lit: current.map(part => part.textContent),
        percent: current.map(part => parseFloat(getComputedStyle(part).getPropertyValue('--word'))),
        tail: parseFloat(getComputedStyle(row.querySelector('.wordTail')).getPropertyValue('--tail-fill')),
        unlit: parts.filter(part => part.classList.contains('unlit')).map(part => part.textContent).join(''),
        flat: flat(row) && still.every(flat),
        colors: still.map(part => getComputedStyle(part).color)
      };
    })""")


def verify(page, skin):
    click_tool(page, 'lyricStyle.' + skin)
    page.evaluate("lyricTest.set(4, true)")
    page.wait_for_function("lyricTest.inspect().progress.at(-1) > 24")
    middle = sample(page, 6)
    assert [row["text"] for row in middle] == TRANSLATIONS
    assert all(row["lit"] == ["空"] and row["percent"] == [50] and row["flat"] for row in middle), middle
    assert all(row["tail"] == 0 and not row["unlit"] for row in middle), middle
    # Pausing may dim the halo, but the lyric fill must stop exactly where it was.
    page.wait_for_timeout(160)
    assert sample(page) == middle
    for pos, fill, tail in ((7, 75, 0), (7.8, 95, 50)):
        later = sample(page, pos)
        for before, after in zip(middle, later, strict=True):
            assert after["flat"] and after["lit"] == ["空"], after
            assert after["percent"] == [fill] and after["tail"] == tail, after
            assert before["colors"] == after["colors"], after
    done = sample(page, 9)
    assert all(row["flat"] and not row["lit"] and not row["unlit"] and row["tail"] == 100 for row in done), done
    early = sample(page, 2.25)
    assert all(row["flat"] and "空" in row["unlit"] for row in early), early
    assert sample(page, 6) == middle
    print(f"{skin}: long and short translations, sustained final glyph, pause, hold and rewind passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                     args=["--allow-file-access-from-files", "--mute-audio"])
        page = browser.new_page(offline=True, viewport={"width": 1280, "height": 800})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            for ending in ("空。", "ら。"):
                launch(page, ending)
                for skin in ("classic", "ambient"):
                    verify(page, skin)
        finally:
            browser.close()
        assert not errors, errors
