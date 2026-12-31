"""Exercise both music browsing layouts against an offline in-memory library."""

import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright


LIBRARY = """() => {
  const api = window.pywebview.api, invoke = api.invoke;
  const total = 12345;
  const summary = {stats:{tracks:total,favorites:101}, scenes:[], playlists:[
    {id:51,name:'短歌',count:31,coverId:1}, {id:52,name:'最近收藏',rules:{},count:49}
  ],folders:[]};
  const track = i => ({id:i+1,title:'纸桥微光 '+(i+1), artist:'蓝色水面', artistNames:['蓝色水面'],
    album:'午后的散步', duration:220, format:'FLAC', sampleRate:48000, lossless:true, favorite:i===2});
  window.layoutSaved = {};
  window.starts = [];
  window.layoutOps = [];
  let version = 41;
  const initials = {A:0, D:220, S:10003, Z:12200};
  api.invoke = async (op,p) => {
    if (op === 'init') {
      const {data} = await invoke(op,p);
      data.state.queueVersion = version;
      return {data:{...data,summary,settings:{...data.settings,theme:'light'}}};
    }
    if (op === 'selectedTracks') {
      layoutOps.push({op, ...structuredClone(p)});
      return {data:p.indices.map(index => track(index).id)};
    }
    if (op === 'queue') return {data:{items:[track(0)], total:1, version}};
    if (['status', 'changeQueue', 'insertAlbum', 'playArtist', 'playAlbum'].includes(op)) {
      if (op !== 'status') {
        layoutOps.push({op, ...structuredClone(p)});
        version++;
      }
      const {data} = await invoke('status',{});
      return {data:{...data,queueVersion:version}};
    }
    if (op === 'summary') return {data:window.emptyLists
      ? {...summary,playlists:[],stats:{tracks:total,favorites:0}} : summary};
    if (op === 'config' && p.browseLayouts) {
      layoutSaved = structuredClone(p.browseLayouts);
      return {data:p};
    }
    if (op === 'tracks') {
      const count=p.favorite ? (window.emptyLists ? 0 : summary.stats.favorites) : total;
      const offset=p.offset||0;
      if (offset) await new Promise(r => setTimeout(r, 25));
      const items = Array.from({length:Math.min(count-offset,p.limit||100)}, (_,i)=>track(i+offset));
      if (p.favorite) items.forEach(t => t.favorite = true);
      return {data:{items,total:count,initials,duration:count*220,coverId:1}};
    }
    if (op === 'groups') return {data:Array.from({length:p.kind==='album' && window.emptyAlbums ? 0 : 2500}, (_,i) =>
      ({name:p.kind+' '+(i+1), releaseKey:'release-'+i, artist:'午后',count:i+(p.kind==='album'?2:1),coverId:(i%9)+1,initial:i<1555?'A':'Z'}))};
    if (op === 'start') {
      starts.push(p);
      const result = await api.invoke('status', {});
      result.data.shuffle = p.ordered ? false : p.random || cfg.shuffle;
      return result;
    }
    if (op === 'favoriteArtist') return {data:p.value};
    if (op === 'favorite') return {data:{...track(p.id-1),favorite:p.value}};
    return invoke(op,p);
  };
}"""


def verify_selection(tab):
    def pick(index, *keys):
        tab.locator(f'#results [data-row="{index}"] .rowTitle').click(modifiers=list(keys))

    def selected(count):
        assert tab.locator(".selectionActions strong").inner_text() == f"已选 {count} 首"
        assert tab.evaluate("!starts.length && document.querySelectorAll('#space > *').length < 100")

    def batch(action, indices, *, unloaded=False):
        tab.wait_for_function("layoutOps.at(-1)?.op==='changeQueue' && !document.querySelector('.selectionActions')")
        *requests, change = tab.evaluate("layoutOps.splice(0)")
        expected = dict(op="selectedTracks", opts=tab.evaluate("list.opts"), total=12345, indices=indices)
        assert requests == ([expected] if unloaded else []), requests
        assert change == dict(op="changeQueue", action=action, value=[i + 1 for i in indices]), change

    pick(3, "Control")
    pick(1, "Control")
    selected(2)
    pick(3, "Control")
    selected(1)
    pick(3, "Control")
    pick(5, "Control", "Shift")
    selected(4)
    tab.locator('[data-act="batch.appendMany"]').click()
    batch("appendMany", [1, 3, 4, 5])

    # The middle hundred rows are never scrolled into view. Range selection
    # must still resolve their IDs in library order without starting playback.
    pick(4, "Control")
    tab.locator('[data-letter="D"]').click()
    pick(220, "Shift")
    selected(217)
    tab.locator('#results [data-row="220"].picked .rowTitle').click(button="right")
    tab.locator('#menu button').filter(has_text="下一首播放").click()
    batch("insertMany", list(range(4, 221)), unloaded=True)
    tab.keyboard.press("Control+a")
    selected(12345)
    tab.keyboard.press("Escape")
    assert tab.evaluate("layoutOps.splice(0).map(o => [o.op, o.indices.length])") == [["selectedTracks", 12345]]
    assert not tab.locator(".selectionActions, #results .picked").count()

    tab.locator('[data-act="layout.grid"]').click()
    for index, modifier in ((220, "Control"), (222, "Shift")):
        tab.locator(f'#results [data-row="{index}"] .cardCover').click(modifiers=[modifier])
    selected(3)
    assert tab.locator("#results .picked").count() == 3
    tab.locator('[data-act="batch.insertMany"]').click()
    batch("insertMany", [220, 221, 222])
    tab.locator('[data-act="layout.list"]').click()
    tab.wait_for_function("list.layout==='list' && !starts.length")


def verify_collection_playback(tab, kind):
    tab.set_viewport_size({"width": 1344, "height": 810})
    tab.evaluate("cfg.shuffle = true")
    if kind == "album":
        op = "playAlbum"
        opts = {"album": "午后的散步", "sort": "album"}
        tab.evaluate("openGroup('album', '午后的散步')")
    else:
        op = "playArtist"
        opts = {"artist": "蓝色水面", "lossless": True, "sort": "duration", "desc": True}
        tab.evaluate("""go('library', {title:'蓝色水面', opts:{artist:'蓝色水面',sort:'id'},
                                      quality:true, sort:'duration',desc:true})""")
    tab.wait_for_function("key => list?.key===key && list.layout==='grid' && !!$('#results .song')",
                          arg=kind + "Detail")
    assert tab.evaluate("list.opts") == opts
    starts = tab.evaluate("starts.length")

    def song(i, selector):
        return tab.locator(f'#results [data-row="{i}"] {selector}')

    def expect(track_id, random=False, shuffle=True):
        tab.wait_for_function("!pendingCommand && !!layoutOps.length")
        expected = {"op": op, "id": track_id, "opts": opts}
        if random:
            expected["random"] = True
        assert tab.evaluate("layoutOps.splice(0)") == [expected]
        assert tab.evaluate("[cfg.shuffle, starts.length]") == [shuffle, starts]

    # The song already playing from a different queue still starts a run.
    song(0, ".cardCover").click()
    expect(1)
    song(2, ".cardTitle").click()
    expect(3)
    song(3, ".cardCover").click(button="right")
    tab.locator("#menu button", has_text="从这首开始").click()
    expect(4)
    tab.locator('[data-act="layout.list"]').click()
    song(1, ".rowIndex").click()
    expect(2)
    song(2, '[data-act="more"]').click()
    tab.locator("#menu button", has_text="从这首开始").click()
    expect(3)
    if kind == "album":
        # Explicitly scheduling the whole album still waits for the current track.
        version = tab.evaluate("state.queueVersion")
        song(2, '[data-act="more"]').click()
        tab.locator("#menu button", has_text="插播整张专辑").click()
        tab.wait_for_function("v => !pendingCommand && state.queueVersion===v+1", arg=version)
        assert tab.evaluate("layoutOps.splice(0)") == [
            dict(op="insertAlbum", album=opts["album"], version=version)
        ]
    tab.locator("#results").focus()
    tab.keyboard.press("ArrowDown")
    tab.keyboard.press("Enter")
    expect(2)
    tab.evaluate("scrollBrowserTo(10003)")
    song(10003, ".rowTitle").click()
    expect(10004)
    tab.locator('[data-act="playAll"]').click()
    expect(None)
    tab.locator('[data-act="playRandom"]').click()
    expect(None, random=True)
    tab.evaluate("cfg.shuffle = false")
    tab.locator('[data-act="playRandom"]').click()
    expect(None, random=True, shuffle=False)
    # The queue sits over the same page, but has its own track commands.
    tab.keyboard.press("q")
    tab.locator("#drawer .qrow .qinfo").click(button="right")
    assert tab.locator("#menu button", has_text="下一首播放").is_visible()
    assert not tab.locator("#menu button", has_text="从这首开始").count()
    tab.keyboard.press("Escape")
    tab.keyboard.press("Escape")
    tab.locator("#drawer").wait_for(state="hidden")
    print(f"{kind.title()} playback, current song, keyboard, context menus, virtual page and local shuffle passed")


def verify(tab):
    tab.goto((ROOT / "ui/index.html").as_uri())
    tab.evaluate(BRIDGE, {"lyrics": fixture(), "initial": 12, "duration": 288})
    tab.evaluate(LIBRARY)
    tab.evaluate("boot()")
    tab.wait_for_function("window.otoraReady && lyrics.synced")

    def click(action):
        tab.locator(f'[data-act="{action}"]:visible').first.click()

    def ready(key, layout):
        tab.wait_for_function("""([k,mode]) => list?.key===k && list.layout===mode &&
            list.root.querySelector('[data-row]') && list.root.dataset.layout===mode""", arg=[key, layout])
        assert tab.evaluate("""() => {
            const b = document.querySelector('.layoutSwitch button[aria-pressed=true]');
            const line = b.closest('.bar2,.heading');
            return b.dataset.act === 'layout.'+list.layout && line.scrollWidth <= line.clientWidth+1 &&
              list.root.scrollWidth<=list.root.clientWidth+1 && document.querySelectorAll('#space > *').length<100;
        }"""), (key, layout)

    def toggle(key, layout):
        click("layout." + layout)
        ready(key, layout)
        tab.wait_for_function("([k,m])=>layoutSaved[k]===m", arg=[key, layout])

    assert not tab.locator(".layoutSwitch").count()
    click("library")
    ready("songs", "list")
    verify_selection(tab)
    tab.locator('[data-letter="S"]').click()
    first = tab.locator('#results [data-row="10003"]')
    first.wait_for()
    toggle("songs", "grid")
    assert tab.evaluate("browserTopIndex() <= 10003 && 10003 < browserTopIndex()+list.cols")
    toggle("songs", "list")
    assert tab.evaluate("browserTopIndex()===10003")
    toggle("songs", "grid")
    assert first.locator(".cardCover").is_visible()
    first.locator('[data-act="fav"]').click()
    first.locator(".liked").wait_for()
    first.locator(".cardCover").click()
    tab.wait_for_function("starts.length===1 && starts[0].id===10004")
    tab.locator('[data-letter="D"]').click()
    tab.locator('#results [data-row="220"].alphaTarget').wait_for()
    tab.set_viewport_size({"width": 480, "height": 420})
    tab.wait_for_function("list.cols===3")
    ready("songs", "grid")
    tab.evaluate("configure({motion:false})")
    for kind in ("album", "artist", "folder"):
        click("tab." + kind)
        ready(kind, "grid")
        if kind == "album":
            assert tab.evaluate("libraryOptions().albumGroups && groups.every(g => g.count >= 2)")
            click("playAll")
            tab.wait_for_function("!pendingCommand && starts.at(-1)?.opts.albumGroups")
            tab.evaluate("starts.pop()")
            version = tab.evaluate("state.queueVersion")
            tab.locator(".tile.album").first.click(button="right")
            tab.locator('#menu button').filter(has_text="插播整张专辑").click()
            tab.wait_for_function("v=>state.queueVersion===v+1", arg=version)
            assert tab.evaluate("layoutOps.splice(0)") == [
                dict(op="insertAlbum", album="album 1", releaseKey="release-0", version=version)]
        if kind != "folder":
            tab.locator('[data-letter="Z"]').click()
            tab.locator('#groups [data-row="1555"]').wait_for()
        toggle(kind, "list")
        assert not tab.evaluate("document.querySelector('#space').getAnimations().length")
        if kind == "artist":
            tab.locator(".artistHeart").first.click()
            tab.locator('.artistHeart[aria-pressed=true]').wait_for()
        tab.locator(".groupRow").first.click()
        ready(kind+"Detail", "list")
        assert tab.evaluate("!libraryOptions().albumGroups")
        if kind == "album":
            version, name, release = tab.evaluate("[state.queueVersion,page.opts.album,page.opts.releaseKey]")
            click("insertAlbum")
            tab.wait_for_function("v=>state.queueVersion===v+1", arg=version)
            assert tab.evaluate("layoutOps.splice(0)") == [
                dict(op="insertAlbum", album=name, releaseKey=release, version=version)]
        toggle(kind+"Detail", "grid")
        tab.evaluate("back()")
        ready(kind, "list")
    click("history")
    ready("history", "list")
    toggle("history", "grid")
    assert not tab.locator("#nav [data-act=favorites]").count()
    click("playlists")
    for layout in ("grid", "list"):
        if layout == "list":
            toggle("playlists", layout)
        ready("playlists", layout)
        for index, (action, title) in enumerate((
            ("favorites", "我喜欢"), ("group.0", "短歌"), ("group.1", "最近收藏"),
        )):
            button = tab.locator(f'#groups [data-row="{index}"] [data-act="{action}"]')
            assert title in button.inner_text()
            if index == 0:
                assert button.locator(".favoriteArt").is_visible() and "101" in button.inner_text()
        click("favorites")
        ready("favorites", "list" if layout == "grid" else "grid")
        assert tab.evaluate("""view==='favorites' && list.opts.favorite && list.total===101 && !page.playlist &&
            $('#nav .chosen').dataset.act==='playlists' && !$('#surface [data-act=editPlaylist]') &&
            !$('#surface [data-act=deletePlaylist]')""")
        if layout == "grid":
            toggle("favorites", "grid")
            click("playRandom")
            tab.wait_for_function("starts.length===2 && starts[1].opts.favorite && starts[1].random")
        else:
            click("playAll")
            tab.wait_for_function("starts.length===3 && starts[2].opts.favorite && !starts[2].random && !cfg.shuffle")
        click("back")
        ready("playlists", layout)
    click("group.0")
    ready("playlist", "list")
    assert tab.evaluate("page.playlist===51 && $('#nav .chosen').dataset.act==='playlists'")
    toggle("playlist", "grid")
    click("back")
    ready("playlists", "list")
    click("group.1")
    ready("playlist", "grid")
    assert tab.evaluate("page.playlist===52 && $('#nav .chosen').dataset.act==='playlists'")
    # Even without any user playlists or hearts the fixed entry remains usable.
    tab.evaluate("window.emptyLists=true")
    click("back")
    tab.wait_for_function("list?.key==='playlists' && list.total===1")
    for layout in ("list", "grid"):
        if layout == "grid":
            toggle("playlists", layout)
        ready("playlists", layout)
        assert tab.locator('#groups [data-row="0"] [data-act=favorites] .favoriteArt').is_visible()
        click("favorites")
        tab.wait_for_function("view==='favorites' && list?.total===0 && $('#results .empty')")
        assert tab.locator('#surface [data-act=playAll]').is_disabled()
        assert tab.locator('#surface [data-act=playRandom]').is_disabled()
        click("back")
        ready("playlists", layout)
    tab.evaluate("go('library', {search:'纸桥'})")
    ready("search", "list")
    toggle("search", "grid")
    click("library")
    ready("songs", "grid")
    toggle("songs", "list")
    tab.keyboard.press("ArrowDown")
    tab.keyboard.press("Enter")
    tab.wait_for_function("starts.length===4 && starts[3].id===2")
    tab.evaluate("window.emptyAlbums=true")
    click("tab.album")
    tab.wait_for_function("list?.key==='album' && !list.total && $('#groups .empty')")
    assert tab.locator("#surface [data-act=playAll]").is_disabled()
    tab.locator("#groups .empty [data-act='tab.songs']").click()
    ready("songs", "list")
    assert tab.evaluate("!libraryOptions().albumGroups")
    print("Layouts, virtual lists, cross-page selection, queue batches, album insert, keyboard and narrow window passed")
    verify_collection_playback(tab, "album")
    verify_collection_playback(tab, "artist")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="otora-layouts-") as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            profile, channel="msedge", headless=True, offline=True,
            viewport={"width": 1344, "height": 810},
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        errors = []
        try:
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            verify(page)
            assert not errors, errors
        finally:
            browser.close()
