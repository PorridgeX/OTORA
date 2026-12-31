"""Drive the real player surfaces with an offline, synthetic mix clock."""

from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright
from track_transition_check import LIBRARY, TRANSITIONS, settled


MIX_CLOCK = """() => {
  const api = window.pywebview.api, invoke = api.invoke;
  let mix = null, busy = false;
  api.invoke = async (op, params) => {
    const result = await invoke(op, params);
    if (op === 'init') Object.assign(result.data.settings, {
      smartMix:false, spectrum:true, pauseVisuals:true,
    });
    if (op === 'status') Object.assign(result.data, {mix, gpuBusy:busy});
    return result;
  };
  window.sampleMix = async (progress, id = 2, loaded = false) => {
    mix = progress == null ? null : {next:{id}, progress};
    busy = loaded;
    await command('status');
  };
  window.advanceMix = async () => { mix = null; await control('next'); };
}"""


def verify(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"lyrics": fixture(), "initial": 12, "duration": 288})
    for script in (LIBRARY, TRANSITIONS, MIX_CLOCK):
        page.evaluate(script)
    page.evaluate("boot()")
    wait = page.wait_for_function
    wait("window.otoraReady && lyrics.synced")
    settled(page, 1, False)
    page.evaluate("preferences('playback')")
    switch = page.locator("#pref-playback input[name=smartMix]")
    assert not switch.is_checked()
    page.locator("#pref-playback label:has(input[name=smartMix])").click()
    assert page.evaluate("trackTest.changes.at(-1)") == {"smartMix": True}
    page.keyboard.press("Escape")

    # An obsolete decode must never mount after the next queue slot changes.
    page.evaluate("trackTest.hold = true; sampleMix(.15)")
    wait("!!trackTest.pending.length")
    page.evaluate("sampleMix(.45, 3)")
    wait("$('.albumHero .mixIncoming')?.src === trackTest.covers[3]")
    page.evaluate("trackTest.release()")
    page.evaluate("sampleMix(.5, 3)")
    wait("Math.abs(+getComputedStyle($('.albumHero .mixIncoming')).opacity - .5) < .02")
    assert page.evaluate("track.id === 1 && Artwork.source.src === trackTest.covers[1]")
    page.evaluate("sampleMix(null)")
    assert page.evaluate("!visual.mix && !$('.mixIncoming,.mixOutgoing')")

    page.locator(".albumHero").click()
    settled(page, 1, True)
    reads = page.evaluate("lyricTest.lyricReads")
    page.evaluate("sampleMix(.5)")
    wait("visual.mix?.palette && $('#sleeve .mixIncoming')?.src === trackTest.covers[2]")
    baseline = page.evaluate("Array.from(visual.light.colors)")
    page.evaluate("sampleMix(.9)")
    wait("getComputedStyle($('#verses')).opacity < .3 && getComputedStyle($('#sleeve h1')).opacity < .3")
    wait("old => old.some((v,i) => Math.abs(v - visual.light.colors[i]) > .03)", arg=baseline)
    assert page.evaluate("lyricTest.lyricReads") == reads
    assert page.evaluate("track.id === 1 && state.position === 12 && !lyricTest.seeks.length")
    page.evaluate("trackTest.staged = visual.mix.source")
    page.evaluate("advanceMix()")
    settled(page, 2, True)
    wait("!visual.mix && !$('.mixIncoming,.mixOutgoing') && getComputedStyle($('#verses')).opacity === '1'")
    assert page.evaluate("Artwork.source === trackTest.staged")

    page.evaluate("sampleMix(.68, 3, true)")
    assert page.evaluate("!visual.mix && !$('.mixIncoming,.mixOutgoing')")
    page.evaluate("sampleMix(.68, 3)")
    wait("!!$('#sleeve .mixIncoming')")
    page.evaluate("configure({motion:false})")
    assert page.evaluate("!visual.mix && !$('.mixIncoming,.mixOutgoing')")
    page.evaluate("sampleMix(null)")
    page.evaluate("configure({motion:true})")
    page.locator('#nav [data-act="library"]').click()
    wait("view === 'library' && !transition && !!$('#deckTrack .art')")
    page.evaluate("sampleMix(.8, 3)")
    wait("$('#deckTrack .mixIncoming')?.src === trackTest.covers[3]")
    page.evaluate("advanceMix()")
    wait("track.id === 3 && !$('.mixIncoming,.mixOutgoing') && $('#deckTrack strong').textContent === track.title")
    page.locator('#nav [data-act="home"]').click()
    if page.evaluate("view === 'immersive'"):
        settled(page, 3, True)
        page.keyboard.press("Escape")
    settled(page, 3, False)
    page.evaluate("sampleMix(.85, 4)")
    wait("$('#backprint .mixIncoming')?.src === trackTest.covers[4] && getComputedStyle($('#focus h1')).opacity < .3")
    page.evaluate("advanceMix()")
    settled(page, 4, False)
    wait("!$('.mixIncoming,.mixOutgoing') && getComputedStyle($('#focus h1')).opacity === '1'")
    page.evaluate("configure({smartMix:false})")
    page.evaluate("sampleMix(.8, 1)")
    assert page.evaluate("!visual.mix && !$('.mixIncoming,.mixOutgoing')")
    page.evaluate("cfg.pureListening = true; cfg.pureLocked = ['smartMix']; preferences('playback')")
    assert switch.is_disabled()
    assert "纯净听歌模式" in page.locator("#pref-playback .lyricPolicy").first.inner_text()
    print("Smart mix settings, cover retargeting, lyric clock, ambient colours and cancellation passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                     args=["--allow-file-access-from-files", "--mute-audio"])
        page = browser.new_page(offline=True, viewport={"width": 1344, "height": 810})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        verify(page)
        assert not errors, errors
        browser.close()
