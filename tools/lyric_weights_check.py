"""Check the rendered text in both skins with an offline, temporary Edge profile."""

from lyrics_check import BRIDGE, ROOT, click_tool, sync_playwright


def launch(page):
    lines = []
    for i, parts in enumerate((
        ["你听 Blue"], ["Don't ", "wait"], ["空を", "Blue", "に"], ["雲が流れる"],
        ["夏空"], ["这片Blue", "天"], ["青い Blue 空"],
    )):
        start = 4 * i
        words = [{"text": text, "start": start + j, "end": start + j + 1}
                 for j, text in enumerate(parts)] if len(parts) > 1 else []
        lines.append({"text": "".join(parts), "start": start, "end": start + 4, "words": words})
    lines[2]["translations"] = ["天空 Blue", "Blue sky"]
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"initial": 9.5, "duration": 28,
                           "lyrics": {"synced": True, "timingKey": "mixed", "lines": lines}})
    page.evaluate("""async () => {
        const api = pywebview.api, invoke = api.invoke;
        api.invoke = async (op, p) => {
          if (op === 'japaneseReadings') {
            const readings = Array(7).fill(null);
            readings[2] = {romaji:'sora wo Blue ni', ruby:[{start:0,end:1,text:'そら'}]};
            return {data:{installed:true,japanese:true,readings}};
          }
          const reply = await invoke(op, p);
          if (op === 'init') Object.assign(reply.data.settings, {japaneseReading:'off', lyricStyle:'classic'});
          return reply;
        };
        await boot();
    }""")
    page.wait_for_function("window.otoraReady && lyrics.timingKey")
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function("view==='immersive' && !transition && $('#verses .at .word.lit')")


def weights(page, zh, en, ja, translation):
    # Read each text node's immediate parent. Checking just the button would
    # miss a mixed-script word or an inherited weight on the translation.
    actual = page.evaluate("""() => Array.from($('#verses').children, row => {
      const weights = el => {
        const nodes = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const result = {};
        while (nodes.nextNode()) {
          const node = nodes.currentNode;
          for (const char of node.data.trim())
            result[char] = Number(getComputedStyle(node.parentElement).fontWeight);
        }
        return result;
      };
      return [weights(row.querySelector('.original')),
        ...Array.from(row.querySelectorAll('small:not(.lyricGhost)'), weights)];
    })""")
    for index, zh_char, en_char, ja_char in (
        (0, "你", "B", ""), (1, "", "D", ""), (2, "", "B", "空をに"), (3, "", "", "雲"),
        (4, "", "", "夏空"), (5, "这天", "B", ""), (6, "", "B", "青"),
    ):
        for chars, expected in [(zh_char, zh), (en_char, en), (ja_char, ja)]:
            for char in chars:
                assert actual[index][0][char] == expected, (index, char, expected, actual[index])
    chinese, english = actual[2][1:]
    assert (chinese["天"], chinese["B"], english["B"]) == translation, (actual[2], translation)


def verify(page):
    click_tool(page, "lyricOptions")
    sliders = [page.locator("#lyricWeight" + suffix) for suffix in ("", "En", "Ja")]
    for slider in sliders:
        assert slider.evaluate("s => [s.min, s.max, s.step, s.value]") == ["300", "900", "10", "790"]
    sliders[0].fill("410")
    weights(page, 410, 790, 790, (410, 550, 550))
    sliders[1].fill("620")
    weights(page, 410, 620, 790, (410, 620, 620))
    sliders[2].fill("830")
    weights(page, 410, 620, 830, (410, 620, 620))
    assert page.locator('#verses [data-act="line.5"] .word').all_text_contents() == ["这片Blue", "天"]
    page.locator('#modal [data-act="cancel"]').click()

    for skin in ("classic", "ambient"):
        if skin == "ambient":
            click_tool(page, "lyricStyle.ambient")
        for mode, selector in (("romaji", ".romanLine .lyricInk"), ("hiragana", ".kanaHint")):
            page.evaluate("mode => setJapaneseReading(mode)", mode)
            hint = page.locator("#verses .at " + selector + ":not(.lyricGhost)").first
            assert hint.evaluate("el => getComputedStyle(el).fontWeight") == "830"
            weights(page, 410, 620, 830, (410, 620, 620))
            assert page.locator("#verses .at .word.lit").text_content() == "Blue"
    click_tool(page, "lyricOptions")
    assert [s.input_value() for s in sliders] == ["410", "620", "830"]
    page.locator("#resetAppearance").click()
    weights(page, 740, 740, 740, (500, 500, 500))
    assert page.locator("#verses .at .kanaHint").evaluate("el => getComputedStyle(el).fontWeight") == "600"
    page.locator('#modal [data-act="cancel"]').click()

    page.evaluate("""async () => {
        const lines = lyrics.lines.map(({text, translations}) => ({text, translations}));
        lyricTest.setScore({timingKey:'untimed',synced:false,lines});
        await fetchLyrics();
    }""")
    page.locator("#verses.plain p .kanaHint").first.wait_for()
    weights(page, 600, 600, 600, (500, 500, 500))
    click_tool(page, "lyricOptions")
    for slider, value in zip(sliders, ("390", "510", "720")):
        slider.fill(value)
    weights(page, 390, 510, 720, (390, 510, 510))
    print("Live weights, mixed lines and words, translations, readings, skin defaults and untimed lyrics passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                     args=["--allow-file-access-from-files", "--mute-audio"])
        page = browser.new_page(offline=True, viewport={"width": 1280, "height": 800})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            launch(page)
            verify(page)
        finally:
            browser.close()
            assert not errors, errors
