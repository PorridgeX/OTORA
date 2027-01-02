"""Offline interaction check for the lyrics karaoke controls."""
from lyrics_check import BRIDGE, INTERVAL, ROOT, ROWS, fixture, point, sync_playwright

VOCALS = """installed => {
  const api = pywebview.api, original = api.invoke;
  const test = window.singing = {installed, calls:[], levels:[], ready:false};
  api.invoke = async (op, p) => {
    if (op === 'vocalPack') {
      test.calls.push(p.action);
      if (p.action === 'install') {
        test.installed = true;
        return {data:{busy:true, progress:.3}};
      }
      return {data:{installed:test.installed}};
    }
    if (op === 'vocals') {
      if (p.id !== 1 || !test.installed) throw Error('Unexpected song or missing model');
      test.levels.push(p.level);
      await new Promise(resolve=>setTimeout(resolve, 40));
      return {data:test.mix={level:p.level,ready:test.ready,backend:'GPU'}};
    }
    const response = await original(op, p);
    if (op === 'init') Object.assign(response.data.settings, {labLiquid:true,labPulse:true});
    if (op === 'status' && test.mix) response.data.karaoke = {...test.mix, ready:test.ready};
    return response;
  };
}"""


def check(page, installed=True):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"lyrics": fixture(), "initial": point(6, .2), "duration": ROWS * INTERVAL})
    page.evaluate(VOCALS, installed)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && !!lyrics.lines")
    page.keyboard.press("l")
    page.wait_for_function("view==='immersive' && !transition && !flight && !releaseIntro")
    mic = page.locator("[data-act=karaoke]")
    panel = page.locator("#karaokePanel")
    assert page.evaluate("!singing.calls.length && !singing.levels.length")
    # The lyrics toolbar fades away until the pointer enters its top strip.
    def reveal():
        bounds = mic.bounding_box()
        page.mouse.move(bounds["x"] + 6, bounds["y"] + 6)

    reveal()
    mic.click()
    if not installed:
        panel.locator(".vocalInstall").click()
        assert page.evaluate("singing.calls.includes('install') && !singing.levels.length")
    page.wait_for_function("singing.mix?.level === 0")
    assert "正在准备" in panel.locator(".vocalNote").inner_text()
    page.evaluate("singing.ready=true")
    page.wait_for_function("document.querySelector('.vocalNote').textContent.includes('伴奏已开启')")
    page.locator("#vocalLevel").evaluate("""el=>{
      for (const level of [32,15,14,56,37]) {
        el.value = level;
        el.dispatchEvent(new Event('input', {bubbles:true}));
      }
    }""")
    page.wait_for_function("singing.mix.level === 37")
    assert page.evaluate("singing.levels.join(',')") == "0,32,37"
    page.keyboard.press("Escape")
    assert not panel.count() and page.evaluate("view === 'immersive'")
    reveal()
    mic.click(button="right")
    assert panel.locator("output").inner_text() == "37%"
    page.locator("#vocalLevel").press("ArrowRight")
    page.wait_for_function("singing.mix.level === 38")
    assert not page.evaluate("lyricTest.seeks.length")
    mic.click()
    assert not panel.count()
    page.wait_for_function("singing.mix.level === 100")
    assert not panel.count()
    mic.click()
    page.wait_for_function("singing.mix.level === 0")
    panel.locator(".vocalClose").click()
    assert not panel.count() and mic.get_attribute("aria-pressed") == "true"
    reveal()
    mic.click()
    page.wait_for_function("singing.mix.level === 100")
    assert not panel.count()
    mic.click()
    page.wait_for_function("singing.mix.level === 0")
    panel.locator('[data-level="100"]').click()
    page.wait_for_function("singing.mix.level === 100")
    assert not panel.count()
    reveal()
    mic.click()
    page.wait_for_function("singing.mix.level === 0")
    page.mouse.click(4, 4)
    assert not panel.count()
    reveal()
    mic.click(button="right")
    page.evaluate("Karaoke.sync({...state,track:{id:2},karaoke:null},false)")
    assert not panel.count() and mic.get_attribute("aria-pressed") == "false"
    page.evaluate("cfg.pureListening=true; Karaoke.sync(state,false)")
    assert mic.is_disabled()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                    args=["--allow-file-access-from-files", "--mute-audio"])
        errors = []
        try:
            for installed, width in ((True, 1280), (False, 860)):
                tab = browser.new_page(viewport={"width": width, "height": 700}, offline=True)
                tab.on("pageerror", lambda error: errors.append(str(error)))
                tab.set_default_timeout(6000)
                check(tab, installed)
                tab.close()
        finally:
            browser.close()
            assert not errors, errors
        print("Karaoke controls and model installation flow passed.")
