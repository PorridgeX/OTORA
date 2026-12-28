"""Edge integration checks using a disposable profile and the nine test signals."""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright

from resonance.api import DesktopAPI


def check_seek_hint(page):
    # Listen for the actual transitions instead of timing a single frame.
    hint = page.locator("#wave output")
    hint.evaluate("""el => {
        function observe(e) {
            if (e.propertyName !== 'opacity') return;
            el.dataset[el.hidden ? 'exit' : 'enter'] = 'yes';
            if (el.hidden) el.removeEventListener('transitionrun', observe);
        }
        el.addEventListener('transitionrun', observe);
    }""")
    wave = page.locator("#wave")
    wave.hover()
    page.wait_for_function(
        "!waveHint.hidden && getComputedStyle(waveHint).opacity === '1'"
    )
    assert hint.get_attribute("data-enter") == "yes"
    bounds = wave.bounding_box()
    x = bounds["x"] + bounds["width"] * 0.75
    page.mouse.move(x, bounds["y"] + bounds["height"] / 2)
    page.wait_for_function("Math.abs(hoverPos - .75) < .005 && !waveDirty")
    box = hint.bounding_box()
    assert abs(box["x"] + box["width"] / 2 - x) < 1
    assert hint.inner_text() == page.evaluate("clock(hoverPos * trackDuration())")
    page.mouse.move(x, bounds["y"] - 70)
    hint.wait_for(state="hidden")
    assert hint.get_attribute("data-exit") == "yes"


def verify(app):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge",
            headless=True,
            args=["--allow-file-access-from-files", "--enable-unsafe-swiftshader",
                  "--mute-audio", "--disable-background-networking"],
        )
        page = browser.new_page(offline=True, viewport={"width": 1344, "height": 810})
        page.set_default_timeout(6500)
        issues = []
        page.on("pageerror", lambda e: issues.append(str(e)))
        page.expose_function("invoke", app.invoke)
        page.add_init_script("window.pywebview={api:{invoke:(...a)=>window.invoke(...a)}}")
        page.goto((ROOT / "ui/index.html").as_uri())
        page.wait_for_function("window.otoraReady===true")

        def click(cmd):
            if page.locator(f'#listenTools [data-act="{cmd}"]:not([inert] *)').count():
                page.locator("#lyricToolZone").hover()
            page.locator('[data-act="' + cmd + '"]:not([inert] *)').first.click()

        def wait(test):
            page.wait_for_function(test)

        def settled():
            wait("!transition && !flight")

        def submit():
            page.locator("button[type=submit]").click()

        def status(label):
            print(label, flush=True)

        def verify_type(*selectors):
            page.evaluate("document.fonts.ready.then(() => true)")
            assert page.evaluate("""selectors => {
              const family = getComputedStyle(document.body).fontFamily;
              const loaded = Array.from(document.fonts).filter(face => face.status === 'loaded');
              return ['Outfit', 'Noto Sans SC'].every(name => loaded.some(face => face.family === name)) &&
                selectors.every(sel => getComputedStyle(document.querySelector(sel)).fontFamily === family);
            }""", selectors)

        click("scenes")
        wait('summary.stats.tracks===9 && track && track.id===1 && !!document.querySelector(".heroPlay")')
        settled()
        assert not app._player.status()["playing"]
        verify_type(".brand", "#nav button", "#focus h1 b", ".indexRead", "#elapsed", "#search", "kbd")
        check_seek_hint(page)
        search_button = page.locator("#searchToggle")
        assert search_button.get_attribute("aria-expanded") == "false"
        search_button.click()
        wait("document.activeElement === searchInput && finder.classList.contains('open')")
        page.keyboard.press("Escape")
        wait("!finder.classList.contains('open')")
        page.keyboard.press("Control+k")
        wait("document.activeElement === searchInput")
        page.locator("#search").blur()
        wait("!finder.classList.contains('open')")
        click("heart")
        wait("track.favorite")
        assert not page.locator("#nav [data-act=favorites]").count()
        click("playlists")
        page.locator('#groups [data-row="0"] [data-act=favorites] .favoriteArt').wait_for()
        click("favorites")
        wait("view==='favorites' && list?.opts.favorite && document.querySelectorAll('.song').length===1")
        assert page.locator("#nav .chosen").get_attribute("data-act") == "playlists"
        settled()
        click("addAll")
        click("newForSelection")
        page.locator("[name=name]").fill("Test set")
        submit()
        wait("page.playlist && document.querySelector('.song') && list.total===1")
        settled()
        assert app._lib.playlists()[-1]["count"] == 1
        click("playlists")
        click("create")
        page.locator("[name=name]").fill("All lossless")
        page.locator("[name=kind]").select_option("smart")
        page.locator("[name=lossless]").select_option("yes")
        submit()
        wait("list?.total===9 && page.playlist")
        settled()
        assert app._lib.playlists()[-1]["count"] == 9
        click("editPlaylist")
        page.locator("[name=favorite]").select_option("yes")
        submit()
        wait("list?.total===1 && page.playlist")
        settled()
        assert app._lib.playlists()[-1]["count"] == 1
        status("Favorites and editable smart playlists passed")
        click("library")
        wait("list?.total===9")
        settled()
        verify_type(".rowIndex", ".rowTitle", ".qual", ".song time", ".heading b")
        order = page.locator(".song").evaluate_all("rows => rows.map(row => +row.dataset.id)")
        assert len(order) == 9
        following = order[(order.index(9) + 1) % len(order)]
        # The same path should morph in both directions, including when playback
        # starts from the library. Seeking while playing must not restart it.
        key = page.locator("#transport .primary")
        glyph = key.locator("path").element_handle()
        initial = glyph.get_attribute("d")
        glyph.evaluate("""el => {
            el.addEventListener('transitionrun', e => {
                if (e.propertyName === 'd') el.dataset.morphs = Number(el.dataset.morphs || 0) + 1;
            });
        }""")
        page.locator('.song[data-id="9"] .rowTitle').click()
        wait("track.id===9 && state.playing && lyrics.synced")
        wait("$('#transport .primary path').dataset.morphs === '1'")
        assert glyph.get_attribute("d") != initial
        assert app._player.queue == order
        click("home")
        wait('!!document.querySelector(".albumHero")')
        settled()
        click("immersive")
        wait("document.querySelectorAll('#verses button').length===4")
        settled()
        assert page.locator("#verses button span").count() >= 12
        assert page.locator("#verses button small").count() == 4
        verify_type("#sleeve h1", "#verses button", "#verses button small")
        click("line.2")
        wait("state.position>=12.5")
        click("alignLyrics")
        page.locator("#modal.cueSettings [data-act=later]").click()
        wait("lyrics.offset===0.1 && !$('#mask').hidden")
        page.keyboard.press("Escape")
        wait("lyrics.offset===0.1 && $('#mask').hidden")
        assert not page.locator('#listenTools [data-act="mark"], #listenTools [data-act="markers"]').count()
        page.keyboard.press("b")
        assert page.evaluate("!lyrics.marks?.length")
        page.keyboard.press("a")
        page.wait_for_timeout(440)
        page.keyboard.press("a")
        wait("!!state.loop")
        page.keyboard.press("a")
        wait("state.loop===null")
        key.click()
        wait("!state.playing")
        wait("$('#transport .primary path').dataset.morphs === '2'")
        assert glyph.evaluate("el => el.isConnected") and glyph.get_attribute("d") == initial
        click("back")
        wait("view==='home'")
        settled()
        status("Timed words, translations, offset, loop and navigation passed")
        click("next")
        wait(f"track.id==={following} && state.playing")
        wait("document.querySelector('#focus h1')?.textContent===track.title")
        settled()
        click("toggle")
        wait("!state.playing")
        click("settings")
        page.locator("#tab-visual", has_text="外观设置").click()
        page.locator("#pref-visual [name=theme]").select_option("dark")
        page.locator("#pref-visual [name=density]").select_option("compact")
        wait("cfg.theme==='dark' && cfg.density==='compact'")
        click("cancel")
        click("library")
        wait("list?.h===48")
        settled()
        assert page.locator(".song").first.bounding_box()["height"] == 48
        click("queue")
        click("clearQueue")
        submit()
        wait("!track && state.count===0")
        click("home")
        wait('!!document.querySelector(".emptyMark")')
        settled()
        status("Track switch, theme, row density and queue clearing passed")
        for i, credit in enumerate(["Alpha", "Alpha,Beta", "Beta / Gamma"], 1):
            app._lib.edit(i, {"artist": credit, "album": "Shared"})
        click("library")
        wait("list?.total===9")
        settled()
        page.locator('.song[data-id="2"] .qual').click()
        assert "Tidal Drift" in page.locator(".audioIdentity").inner_text()
        assert page.locator("#audioRoute").is_hidden()
        click("cancel")
        click("artistFilter")

        def batch(cmd):
            page.locator(f'[data-batch="{cmd}"]').click()

        batch("none")
        submit()
        wait("!!document.querySelector('#results .empty') && document.querySelector('#mask').hidden")
        assert page.locator('[data-act="playAll"]').is_disabled()
        click("artistFilter")
        batch("all")
        assert "4 位 · 9 首" in page.locator("#artistTotals").inner_text()
        batch("invert")
        page.locator(".artistSearch input").fill("Alpha")
        batch("all")
        page.locator(".artistSearch input").fill("Beta")
        batch("invert")
        page.locator("#artistList .artistHeart").click()
        wait("!!document.querySelector('#artistList [aria-pressed=true]')")
        assert "2 位 · 3 首" in page.locator("#artistTotals").inner_text()
        submit()
        wait("list?.total===3")
        page.locator('.song[data-id="3"] [data-act="artist"]').click()
        page.locator('#menu button', has_text="Gamma").click()
        wait("list?.total===1 && page.title==='Gamma'")
        click("back")
        wait("list?.total===3")
        click("tab.artist")
        wait("document.querySelector('#num')?.textContent==='2 位 · 3 首'")
        assert page.locator("#groups .artistTile").count() == 2
        click("playRandom")
        wait("state.count===3 && state.playing && cfg.shuffle")
        assert sorted(app._player.queue) == [1, 2, 3]
        click("tab.album")
        wait("document.querySelector('#num')?.textContent==='1 张 · 3 首'")
        click("playAll")
        wait("state.count===3 && track?.id===1 && !cfg.shuffle")
        assert app._player.queue == [1, 2, 3]
        click("toggle")
        wait("!state.playing")
        click("likedArtists")
        wait("document.querySelector('#num')?.textContent==='1 张 · 2 首'")
        click("group.0")
        wait("list?.total===2 && page.title==='Shared'")
        assert page.locator(".song").evaluate_all("rows=>rows.map(el=>el.dataset.id)") == ["2", "3"]
        click("back")
        click("tab.songs")
        wait("list?.total===2")
        click("artistFilter")
        batch("fromFavorites")
        submit()
        wait("artistScope==='fromFavorites' && list?.total===2")
        assert page.locator(".song").evaluate_all("rows=>rows.map(el=>el.dataset.id)") == ["1", "2"]
        click("clearArtists")
        wait("list?.total===9")
        assert app._player.queue == [1, 2, 3]
        status("Shared credits, artist selection and hearts, album and artist playback passed")
        print("Issues", issues)
        assert not issues
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        app = DesktopAPI(temp, media=False)
        app._player.update({"volume": 0, "onlineLyrics": False, "artistPhotos": False})
        try:
            verify(app)
        finally:
            app._player.close()
