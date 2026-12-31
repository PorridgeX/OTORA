"""Offline artist tab navigation, layout and queue isolation in real Edge."""

import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from layouts_check import LIBRARY
from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright

ARTIST = """() => {
  const api = window.pywebview.api, invoke = api.invoke;
  const artist = '蓝色水面';
  const albums = Array.from({length:13}, (_,i) => ({
    // Identical names must still open the requested release, including guests.
    name:i < 2 ? '午后的散步' : '远行 ' + i,
    releaseKey:'press-'+i, artist, count:i===2 ? 1 : i===12 ? 13 : 8, coverId:i+1
  }));
  const calls = window.artistCalls = {groups:[], albums:[], transport:[]};
  api.invoke = async (op,p) => {
    if (['start','control','changeQueue','playAlbum','playArtist','insertAlbum'].includes(op))
      calls.transport.push([op,p]);
    if (op === 'groups') {
      if (p.kind === 'artist') return {data:[{name:artist, count:102, coverId:1}]};
      calls.groups.push(p);
      return {data:p.albumGroups ? albums.filter(a => a.count>1) : albums};
    }
    const reply = await invoke(op,p);
    if (op === 'tracks' && (p.artist || p.album)) {
      const data = reply.data;
      if (p.album) calls.albums.push(p);
      data.total = !p.album ? 102 : p.releaseKey==='press-2' ? 1 : 9;
      data.items = data.items.slice(0, Math.max(0,data.total - (p.offset||0)));
      Object.assign(data, {duration:data.total*220, albumCount:13, firstYear:2015, lastYear:2026});
      if (p.album && data.total>1) data.items.at(-1).artist = '客席歌手';
    }
    return reply;
  };
}"""


def check_tabs(tab, selected):
    target = "#results .song" if selected == "songs" else "#groups .album"
    tab.locator(target).first.wait_for()
    tab.locator(".artistTabs button").nth(1).wait_for()
    tab.mouse.move(1, 1)
    tab.wait_for_function("() => !$('.artistTabs').getAnimations({subtree:true}).length")
    result = tab.evaluate("""() => {
      const header = $('.collection.artist'), tabs = $$('.artistTabs button',header);
      const box = el => el.getBoundingClientRect();
      const within = el => {
        const r = box(el), parent = box(header);
        return r.width > 0 && r.height > 0 && r.left>=parent.left-1 && r.right<=parent.right+1 &&
          r.top>=parent.top-1 && r.bottom<=parent.bottom+1 && el.scrollWidth <= el.clientWidth+1;
      };
      const num = $('#num',header);
      return {
        counts:tabs.map(el=>el.innerText.replaceAll(' ','')),
        states:tabs.map(el=>el.getAttribute('aria-pressed')),
        active:tabs.find(el=>el.getAttribute('aria-pressed')==='true')?.dataset.act,
        sameLine:Math.abs(box(tabs[0]).y - box(tabs[1]).y)<2 && box(tabs[0]).right <= box(tabs[1]).left,
        duration:num.innerText, fit:[...tabs,num].every(within),
        colors:tabs.map(el => getComputedStyle(el).backgroundColor), total:list.total
      };
    }""")
    assert result["counts"] == ["102首", "13张专辑"], result
    assert sorted(result["states"]) == ["false", "true"] and result["active"] == "artistTab." + selected, result
    assert result["sameLine"] and result["fit"], result
    assert "6 小时 14 分" in result["duration"], result
    assert result["total"] == (102 if selected == "songs" else 13), result
    return result["colors"]


def check(tab):
    tab.goto((ROOT / "ui/index.html").as_uri())
    tab.evaluate(BRIDGE, {"lyrics": fixture(), "initial": 12, "duration": 288})
    tab.evaluate(LIBRARY)
    tab.evaluate(ARTIST)
    tab.evaluate("boot()")
    tab.wait_for_function("window.otoraReady && lyrics.synced")
    tab.evaluate("document.fonts.ready")
    tab.evaluate("lyricTest.set(12,true)")
    tab.wait_for_function("state.playing && state.queueVersion===41")

    def click(action):
        tab.locator(f'#surface [data-act="{action}"]:visible').first.click()

    tab.locator('#nav [data-act="library"]').click()
    click("tab.artist")
    click("group.0")
    before = tab.evaluate("[track.id,state.count,state.index,state.queueVersion,state.playing]")
    for width, height in ((1344, 810), (480, 880), (480, 420)):
        tab.set_viewport_size({"width": width, "height": height})
        songs = check_tabs(tab, "songs")
        click("artistTab.album")
        albums = check_tabs(tab, "album")
        # Both controls visibly change styling, even once the pointer has left.
        assert songs[0] != songs[1] and albums == songs[::-1], (songs, albums)
        assert tab.evaluate("artistCalls.groups.at(-1).artist === '蓝色水面' && "
                            "artistCalls.groups.at(-1).kind === 'album'")
        for layout, index, title, count in (("grid", 1, "午后的散步", 9), ("list", 2, "远行 2", 1)):
            click("layout." + layout)
            release = tab.locator(f'#groups[data-layout="{layout}"] [data-row="{index}"] .album')
            release.wait_for()
            if count == 1:
                assert "1 首" in release.inner_text()
            release.click()
            tab.locator(".collection.album").wait_for()
            tab.wait_for_function("count => list?.key==='albumDetail' && list.total===count", arg=count)
            request = tab.evaluate("artistCalls.albums.at(-1)")
            assert request["album"] == title and request["releaseKey"] == f"press-{index}", request
            assert not request.get("artist"), request
            click("back")
            check_tabs(tab, "album")
            assert tab.evaluate("list.layout") == layout
        click("artistTab.songs")
        check_tabs(tab, "songs")
        assert tab.evaluate("[track.id,state.count,state.index,state.queueVersion,state.playing]") == before
        assert tab.evaluate("state.position > 12")
        assert not tab.evaluate("artistCalls.transport.length || starts.length || layoutOps.length || pendingCommand")
    click("back")
    tab.locator("#groups .artist").first.wait_for()
    print("Artist song/album tabs, duration, both layouts, release navigation and unaffected playback passed")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="otora-artist-tabs-") as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            profile, channel="msedge", headless=True, offline=True,
            viewport={"width": 1344, "height": 810},
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        try:
            page = browser.new_page()
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            check(page)
            assert not errors, errors
        finally:
            browser.close()
