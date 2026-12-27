"""Exercise the lyrics UI offline. Only the temporary in-memory bridge returns matches."""

from lyrics_check import BRIDGE, ROOT, click_tool, fixture, sync_playwright


# Hold responses until the test releases them. This makes the two races deterministic
# and lets the real player schedule its own searches after the playback delay.
MOCK = """data => {
  const bridge = window.pywebview.api, original = bridge.invoke;
  const test = window.matchTest = {
    id: 1, playing: false, calls: [], pending: [], delays: [], selected: [],
    fades: [], flashes: 0,
    reply(result) { this.pending.shift()({data:result}); }
  };
  const animate = Element.prototype.animate;
  Element.prototype.animate = function (frames, options) {
    if (this.id === 'verses' && frames[0]?.opacity != null)
      test.fades.push(frames.at(-1).opacity);
    return animate.call(this, frames, options);
  };
  new MutationObserver(records => {
    for (const record of records) for (const node of record.addedNodes)
      if (node.matches?.('.blankLrc') || node.querySelector?.('.blankLrc')) test.flashes++;
  }).observe(document.querySelector('#listening'), {subtree:true, childList:true});
  function status(s) {
    return {...s, playing:test.playing, track:{...s.track, id:test.id, title:'测试曲目 ' + test.id}};
  }
  bridge.invoke = async (op,p) => {
    if (op === 'init') {
      const r = await original(op,p);
      Object.assign(r.data.settings,{onlineLyrics:true, autoHideLyrics:false, motion:true});
      r.data.state = status(r.data.state);
      return r;
    }
    if (op === 'control') {
      if (p.action === 'toggle') test.playing = !test.playing;
      else if (p.action === 'next') test.id++;
      else throw Error('Unexpected control: ' + p.action);
      test.started = performance.now();
      return bridge.invoke('status',{});
    }
    if (op === 'status') return {data:status((await original(op,p)).data)};
    if (op === 'lyrics') {
      if (p.select) {
        test.selected.push(p.id);
        return {data:structuredClone(data.manual)};
      }
      if (p.id === 3) await new Promise(resolve => test.readCache = resolve);
      return {data:structuredClone(data.docs[p.id] || data.empty)};
    }
    if (op === 'onlineLyrics') {
      test.calls.push(p);
      test.delays.push(performance.now() - test.started);
      return new Promise(resolve => test.pending.push(resolve));
    }
    return original(op,p);
  };
}"""


def document(text, source, can_search=True):
    doc = fixture()
    line = dict(doc["lines"][0], text=text, words=[], translations=[])
    return dict(doc, lines=[line], source=source, canSearch=can_search)


def verify_plain(page):
    lines = [dict(text=f"手选乙版，第 {i} 段", words=[], translations=[]) for i in range(1, 61)]
    lines[15]["text"] += "MixedScript测试" * 15
    doc = dict(source="LRCLIB", synced=False, lines=lines)
    page.evaluate("lyrics => matchTest.reply({status:'matched', lyrics})", doc)
    verses = page.locator("#verses.plain")
    verses.wait_for()
    assert page.locator("#mask").is_hidden()
    assert verses.locator("p").all_text_contents() == [row["text"] for row in lines]
    assert not verses.locator("button, .word, .at").count()

    page.set_viewport_size({"width": 940, "height": 620})
    assert verses.evaluate("el => el.scrollHeight > el.clientHeight && el.scrollWidth <= el.clientWidth")
    assert verses.evaluate("""el => el.firstElementChild.getBoundingClientRect().top >
      document.querySelector('#listenTools').getBoundingClientRect().bottom""")
    verses.hover()
    page.mouse.wheel(0, 210)
    page.wait_for_function("document.querySelector('#verses').scrollTop > 120")
    verses.press("End")
    page.wait_for_function("""() => {
      const el = document.querySelector('#verses');
      return el.scrollHeight - el.scrollTop - el.clientHeight < 1;
    }""")
    assert verses.evaluate("""el => {
      const last = el.lastElementChild.getBoundingClientRect();
      return last.top > document.querySelector('#listenTools').getBoundingClientRect().bottom &&
        last.bottom < document.querySelector('#deck').getBoundingClientRect().top;
    }""")
    verses.press("Home")
    page.wait_for_function("document.querySelector('#verses').scrollTop===0")
    verses.press("PageDown")
    page.wait_for_function("document.querySelector('#verses').scrollTop>0")
    visible = page.evaluate("""() => document.querySelector('#deck').getBoundingClientRect().top -
      document.querySelector('#listenTools').getBoundingClientRect().bottom""")
    assert verses.evaluate("el => el.scrollTop") < visible

    # Preserve the paragraph, not a scroll offset specific to one layout.
    anchor = verses.evaluate("""el => [...el.children].findIndex(
      row => row.getBoundingClientRect().bottom > innerHeight / 2)""")
    paragraph = verses.locator("p").nth(anchor)
    top = paragraph.bounding_box()["y"]
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        assert abs(paragraph.bounding_box()["y"] - top) < 2
    click_tool(page, "lyricOptions")
    page.locator('#modal [name="lyricSize"]').fill("40")
    assert abs(paragraph.bounding_box()["y"] - top) < 2
    page.locator('#modal [data-act="searchLyrics"]').click()
    page.wait_for_function("matchTest.pending.length===1")
    assert page.evaluate("matchTest.calls.at(-1)") == dict(id=4, refresh=True)
    page.evaluate("matchTest.reply({status:'offline'})")
    page.wait_for_function("lyrics.status==='offline'")
    page.locator('.lyricQuery [name="title"]').fill("测试曲名")
    page.locator('.lyricQuery [name="artist"]').fill("")
    page.locator('.lyricQuery [name="artist"]').press("Enter")
    page.wait_for_function("matchTest.pending.length===1")
    assert page.evaluate("matchTest.calls.at(-1)") == dict(
        id=4, refresh=True, query=dict(title="测试曲名", artist=""))
    candidate = dict(id=-20, title="测试曲名", artist="演示", source="网易云音乐", synced=True, duration=190)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:[c]})", candidate)
    page.locator("#lyricMatches .provider", has_text="网易云音乐").wait_for()
    page.locator('#lyricMatches .textOnly').click()
    page.wait_for_function("matchTest.pending.length===1")
    assert page.evaluate("matchTest.calls.at(-1)") == dict(id=4, choice=-20, plain=True)
    page.evaluate("matchTest.reply({status:'none'})")
    page.wait_for_function("lyrics.status==='none'")
    page.locator('#modal [data-act="cancel"]').click()
    assert abs(paragraph.bounding_box()["y"] - top) < 2
    assert verses.locator("p").all_text_contents() == [row["text"] for row in lines]
    click_tool(page, "lyricOptions")
    page.locator('#modal label:has([name="autoHideLyrics"])').click()
    page.locator('#modal [data-act="cancel"]').click()
    # At this window height the close button sits in the tool strip.
    page.mouse.move(690, 310)
    page.wait_for_function("document.body.classList.contains('lyricsIdle')")
    assert abs(paragraph.bounding_box()["y"] - top) < 2
    page.mouse.move(720, 290)
    page.wait_for_function("!document.body.classList.contains('lyricsIdle')")
    assert page.evaluate("!lyricTest.seeks.length")
    print("Untimed online text, scrolling, layout switches and offline retry passed", flush=True)


def verify(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, dict(initial=1, duration=200))
    page.evaluate(MOCK, dict(
        empty=dict(lines=[], synced=False, canSearch=True, offset=0.125),
        docs={
            2: document("本地文件", "local.lrc", False),
            3: document("缓存命中", "LRCLIB"),
            7: document("新曲目文本", "new.lrc", False),
        },
        manual=document("手动关联文本", "manual.lrc", False),
    ))
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.canSearch")
    page.locator('#utility [data-act="lyrics"]').click()
    def quiet():
        page.locator("#verses.waitingLyrics").wait_for()
        assert not page.locator("#verses").text_content()

    quiet()

    def next_track(index):
        page.locator('#transport [data-act="next"]').click()
        page.wait_for_function("id => track.id===id && listening.dataset.track===String(id)", arg=index)

    def switch(enabled):
        click_tool(page, "lyricOptions")
        page.locator('#modal label:has([name="onlineLyrics"])').click()
        page.wait_for_function("enabled => cfg.onlineLyrics===enabled", arg=enabled)
        page.locator('#modal [data-act="cancel"]').click()

    def expect_request(index, **params):
        page.wait_for_function("matchTest.pending.length===1")
        assert page.evaluate("matchTest.calls.at(-1)") == dict(id=index, **params)

    def reply(text):
        result = dict(status="matched", lyrics=document(text, "LRCLIB"))
        page.evaluate("r => matchTest.reply(r)", result)
        # Flush the bridge continuation before checking for stale overwrites.
        page.evaluate("new Promise(resolve => requestAnimationFrame(() => resolve(true)))")

    def displayed(text):
        page.locator("#verses.timed .original", has_text=text).wait_for()
        assert page.locator("#verses.timed .original").all_text_contents() == [text]

    def no_more_calls(count):
        page.wait_for_timeout(1100)
        assert page.evaluate("matchTest.calls.length") == count

    no_more_calls(0)
    page.locator('#transport [data-act="toggle"]').click()
    expect_request(1)
    quiet()
    assert page.evaluate("matchTest.delays[0]") >= 700
    reply("自动匹配文本")
    displayed("自动匹配文本")
    assert page.evaluate("lyrics.offset") == 0.125
    next_track(2)
    displayed("本地文件")
    no_more_calls(1)
    next_track(3)
    # Block the saved result beyond the cover deadline. No old words,
    # placeholder or search panel should appear between songs.
    quiet()
    page.evaluate("matchTest.readCache()")
    displayed("缓存命中")
    no_more_calls(1)
    assert page.evaluate("matchTest.flashes") == 0
    assert page.evaluate("matchTest.fades") == [1, 0, 1, 0, 1]
    page.evaluate("configure({motion:false})")
    print("Silent local/cache and online reads, enter and exit fades passed", flush=True)

    switch(False)
    next_track(4)
    page.locator("#verses.emptyLyrics").wait_for()
    no_more_calls(1)
    switch(True)
    expect_request(4)
    quiet()
    candidates = [dict(id=n, title=title, artist="测试", album="示例", duration=200, synced=n == 43)
                  for n, title in [(43, "测试甲版"), (81, "测试乙版")]]
    chosen = dict(document("第一项已载入", "LRCLIB"), versionId=43)
    page.evaluate("r => matchTest.reply(r)", dict(status="matched", lyrics=chosen, candidates=candidates))
    displayed("第一项已载入")
    assert page.locator("#mask").is_hidden()
    click_tool(page, "lyricOptions")
    assert "已缓存到本机" in page.locator("#lyricSource").inner_text()
    page.locator('#modal [data-act="searchLyrics"]').click()
    expect_request(4, refresh=True)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
    assert "测试甲版" in page.locator('#lyricMatches [aria-current="true"]').inner_text()
    page.locator("#lyricMatches button", has_text="测试乙版").click()
    expect_request(4, choice=81)
    verify_plain(page)
    print("Disabled lookup, re-enable and manual version selection passed", flush=True)

    next_track(5)
    expect_request(5)
    quiet()
    click_tool(page, "lyricOptions")
    page.locator('#modal [data-act="loadLrc"]').click()
    displayed("手动关联文本")
    assert page.evaluate("matchTest.selected") == [5]
    reply("过期自动匹配")
    displayed("手动关联文本")

    next_track(6)
    expect_request(6)
    next_track(7)
    displayed("新曲目文本")
    reply("上一曲的延迟回包")
    displayed("新曲目文本")
    assert page.evaluate("matchTest.calls.length") == 9
    print("Manual association and track changes both beat delayed results", flush=True)

    switch(False)
    next_track(8)
    page.locator('#verses [data-act="searchLyrics"]').click()
    expect_request(8, refresh=True)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
    expect_request(8, choice=43)
    reply("首次手动搜索也采用第一项")
    displayed("首次手动搜索也采用第一项")
    assert page.locator("#mask").is_hidden()
    print("First result applied without confirmation and manual corrections available", flush=True)
    switch(True)
    next_track(9)
    expect_request(9)
    quiet()
    page.evaluate("matchTest.reply({status:'none'})")
    page.locator('#verses [data-act="loadLrc"]').wait_for()
    assert page.locator('#verses [data-act="searchLyrics"]').is_visible()
    assert not page.locator("#verses h2, #verses [role=status]").count()
    assert page.evaluate("matchTest.fades.length") == 5
    print("Quiet manual options after no match and disabled transitions passed", flush=True)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--mute-audio", "--disable-background-networking", "--allow-file-access-from-files"],
        )
        try:
            page = browser.new_page(offline=True, viewport={"width": 1344, "height": 810})
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("http://**/*", lambda route: route.abort())
            page.route("https://**/*", lambda route: route.abort())
            verify(page)
            assert not errors, errors
        finally:
            browser.close()
