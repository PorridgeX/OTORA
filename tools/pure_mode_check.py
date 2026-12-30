"""Exercise the real DesktopAPI and two independent offline Edge sessions."""

import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright

from resonance.api import DesktopAPI
from tests.test_lyric_prefetch import PrefetchTests
from tests.test_player import Clock


class MeterClock(Clock):
    def status(self):
        return dict(super().status(), spectrum=[0.] * 64, peak=0.)


def open_player(browser, api, issues, calls):
    page = browser.new_page(offline=True, viewport={"width": 1520, "height": 900})
    page.set_default_timeout(6500)
    page.on("pageerror", lambda e: issues.append(str(e)))

    def invoke(operation, params):
        calls.append(operation)
        reply = api.invoke(operation, params)
        if "error" in reply:
            issues.append((operation, reply["error"]))
        return reply

    page.expose_function("invoke", invoke)
    page.add_init_script("window.pywebview={api:{invoke:window.invoke}}")
    page.goto((ROOT / "ui/index.html").as_uri())
    page.wait_for_function("window.otoraReady && track && lyrics.synced")
    return page


def verify(browser, case):
    prefs = dict(motion=True, spectrum=True, artistPhotos=False, progressStyle="wave",
                 onlineLyrics=True, audioWordTiming=True, ambientPulse=135, adaptiveFps=45,
                 ambientRichness=115, lyricGlow=150, japaneseReading="romaji", englishTiming=False)
    assert "data" in case.api.invoke("config", prefs)
    issues, calls = [], []
    settings = '#tools [data-act=settings]'
    switch = '#pref-general label:has([name=pureListening])'
    # Drive only the external counter. Use the actual bridge, playback clock,
    # waveform cache and automatic scheduling, including one skip under load.
    placement = Mock()
    placement.status.return_value = {"foreground": True}
    with (patch.object(case.api, "_placement", placement),
          patch.object(case.api._gpu, "status", return_value=True) as pressure):
        page = open_player(browser, case.api, issues, calls)
        page.wait_for_function("visualsPaused() && analysisPaused() && renderInterval === 1000/45")
        page.locator('#deck [data-act=next]').click()
        page.wait_for_function("id=>track.id===id && lyrics.synced && !lyrics.analysisKey", arg=case.b)
        assert not case.align.called and "lyricTiming" not in calls
        pressure.return_value = False
        page.wait_for_function("!visualsPaused() && !analysisPaused() && visual.buffered === track.id && "
                               "lyrics.lines.some(row => row.estimatedWords?.length)")
        assert case.align.call_count == 1
        page.locator('#deck [data-act=previous]').click()
        page.wait_for_function("id=>track.id===id && lyrics.synced", arg=case.a)
    page.locator(settings).click()
    page.locator(switch).click()
    page.wait_for_function("cfg.pureListening && $('#pref-general [name=pureListening]').checked")
    assert page.locator("#pref-visual [name=ambientPulse]").is_disabled()
    for option in ("deferAnalysis", "pauseVisuals"):
        assert page.locator(f"#pref-general [name={option}]").is_disabled()
    assert not case.api.invoke("init")["data"]["settings"]["motion"]
    page.keyboard.press("Escape")
    calls.clear()
    case.align.reset_mock()
    page.locator('#deck [data-act=next]').click()
    page.wait_for_function("id=>track.id===id && lyrics.synced && linePhase===1", arg=case.b)
    case.run_steps()
    case.align.assert_not_called()
    assert "wave" not in calls and "lyricTiming" not in calls, calls
    assert page.evaluate("!cfg.spectrum && !cfg.onlineLyrics && !lyrics.lines.some(l=>l.words?.length)")
    page.close()
    case.player.close()

    # New Python and browser state, retaining only the temporary profile files.
    with patch("resonance.player.Engine", return_value=MeterClock()):
        api = DesktopAPI(case.home, media=False)
    case.addCleanup(api._player.close)
    calls.clear()
    page = open_player(browser, api, issues, calls)
    assert page.evaluate("id=>track.id===id && cfg.pureListening && !cfg.motion && !cfg.spectrum", case.b)
    assert "wave" not in calls and "lyricTiming" not in calls, calls
    page.locator(settings).click()
    assert page.locator("#pref-general [name=pureListening]").is_checked()
    page.locator(switch).click()
    page.wait_for_function("!cfg.pureListening && visual.buffered===track.id && cfg.motion && cfg.spectrum")
    assert page.evaluate("p=>Object.keys(p).every(k=>cfg[k]===p[k])", prefs)
    assert not page.locator("#pref-visual [name=ambientPulse]").is_disabled()
    assert "wave" in calls
    page.keyboard.press("Escape")
    page.locator('#deck [data-act=toggle]').click()
    page.wait_for_function("state.playing && lyrics.synced && !localRequest")
    case.align.reset_mock()
    for _ in range(5):
        api._prefetch.step()
    assert case.align.called, "The prefetch worker did not resume after restoring normal playback"
    assert case.network.call_count == 0 and not issues, issues
    page.close()
    print("Pure mode, track skip, restart, restored motion/waveform/preferences and lyric prefetch passed")


if __name__ == "__main__":
    with sync_playwright() as pw, patch("resonance.engine._outputs", return_value=[]), \
            patch("tests.test_lyric_prefetch.Clock", MeterClock):
        test = PrefetchTests()
        try:
            test.setUp()
            browser = pw.chromium.launch(channel="msedge", headless=True, args=[
                "--allow-file-access-from-files", "--disable-background-networking", "--mute-audio",
                "--enable-unsafe-swiftshader",
            ])
            try:
                verify(browser, test)
            finally:
                browser.close()
        finally:
            test.doCleanups()
