"""Exercise the lyrics UI offline. Only the temporary in-memory bridge returns matches."""

from lyrics_check import BRIDGE, ROOT, click_tool, fixture, sync_playwright

# Hold responses until the test releases them. This makes the races deterministic
# and lets the real player schedule its own searches after the playback delay.
MOCK = """data => {
  const bridge = window.pywebview.api, original = bridge.invoke;
  const test = window.matchTest = {
    id: 1, playing: false, calls: [], pending: [], delays: [], selected: [], resets: [],
    fades: [], flashes: 0, timing: [],
    finishTiming(doc) { this.timing.shift().resolve({data:doc}); },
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
    if (test.id == null) return {...s, playing:false, track:null, count:0, index:-1, position:0, duration:0};
    return {...s, playing:test.playing, position:test.position ?? s.position,
      track:{...s.track, id:test.id, title:'测试曲目 ' + test.id}};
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
      if (p.useLocal) test.resets.push(p);
      if (p.id === 3) await new Promise(resolve => test.readCache = resolve);
      const result = structuredClone(data.docs[p.id] || data.empty);
      if (p.offset != null) result.offset = p.offset;
      return {data:result};
    }
    if (op === 'onlineLyrics') {
      test.calls.push(p);
      test.delays.push(performance.now() - test.started);
      return new Promise(resolve => test.pending.push(resolve));
    }
    // No real audio in this fixture. A plain lyric can still be edited by hand.
    if (op === 'lyricTiming' && p.action === 'estimate')
      return {data:{method:'manual', reason:'请手动标记句首'}};
    if (op === 'lyricTiming')
      return new Promise(resolve => test.timing.push({request:p, resolve}));
    return original(op,p);
  };
}"""


def document(text, source, can_search=True):
    doc = fixture()
    line = dict(doc["lines"][0], text=text, words=[], translations=[])
    return dict(doc, lines=[line], source=source, canSearch=can_search, canSearchOnline=True,
                timingKey=f"{source}-{text}", sourceSynced=True)


GLOBAL_SWITCHES = ("hideLyricCredits", "autoAlignLyrics", "audioWordTiming", "onlineLyrics")


def cue_settings(page, *, editable=True, selected=True):
    panel = page.locator("#modal.cueSettings")
    panel.wait_for()
    for name in GLOBAL_SWITCHES:
        assert panel.locator(f"[name={name}]").is_enabled()
    if not selected:
        for action in ("editCues", "pickCue", "earlier", "later", "resetOffset", "cueSources"):
            assert panel.locator(f"[data-act={action}]").is_hidden()
        return panel
    panel.locator("#cueStatus").wait_for()
    assert panel.locator("[data-act=editCues]").is_enabled() == editable
    if not editable:
        assert panel.locator("[data-act=pickCue]").is_disabled()
        for action in ("earlier", "later", "resetOffset"):
            assert panel.locator(f"[data-act={action}]").is_disabled()
    return panel


def preferences_entry(page):
    prefs = page.locator("#modal.preferences #pref-lyrics")
    prefs.wait_for()
    assert not prefs.locator("#lyricSource").count()
    for name in GLOBAL_SWITCHES:
        assert not prefs.locator(f"[name={name}]").count()
    entry = prefs.locator('#lyricTrack [data-act="alignLyrics"]')
    assert entry.is_visible() and entry.is_enabled()
    return entry


def open_sources(page, *, editable=True):
    cue_settings(page, editable=editable).locator("[data-act=cueSources]").click()
    panel = page.locator("#modal.cueSources")
    panel.locator("[data-act=loadLrc]").wait_for()
    for name in GLOBAL_SWITCHES:
        assert not panel.locator(f"[name={name}]").count()
    return panel


def open_search(page, *, editable=True, cached=False):
    sources = open_sources(page, editable=editable)
    if cached:
        assert "已缓存到本机" in sources.locator("#cueStatus").inner_text()
    sources.locator("[data-act=searchLyrics]").click()
    sources.locator("#cuePicker #lyricMatches").wait_for()


def apply_button(page, candidate, index=0):
    row = page.locator("#lyricMatches .lyricResult").nth(index)
    button = row.locator(f'button[data-act="chooseLyrics.{index}"]')
    button.wait_for()
    assert row.locator("button").count() == 1 and button.inner_text().strip() == "应用"
    text = row.inner_text()
    assert candidate["title"] in text and candidate["artist"] in text
    assert candidate.get("source", "LRCLIB") in text
    minutes, seconds = divmod(candidate["duration"], 60)
    assert f"{minutes:02}:{seconds:02}" in text
    return button


def check_small_picker(page, candidates):
    viewport = page.viewport_size
    page.set_viewport_size({"width": 480, "height": 420})
    try:
        for i, candidate in enumerate(candidates):
            button = apply_button(page, candidate, i)
            button.scroll_into_view_if_needed()
            assert button.evaluate("""el => {
              const row = el.closest('.lyricResult'), fields = el.closest('#fields');
              const b = el.getBoundingClientRect(), f = fields.getBoundingClientRect();
              const target = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
              return el.contains(target) && b.left >= f.left && b.right <= f.right + 1 &&
                row.scrollWidth <= row.clientWidth + 1 && fields.scrollWidth <= fields.clientWidth + 1;
            }"""), "Apply action clipped in compact window"
    finally:
        page.set_viewport_size(viewport)


def search_from_preferences(page, *, cached=False):
    preferences_entry(page).click()
    assert cue_settings(page).locator("#cueBack").is_visible()
    open_search(page, cached=cached)


def inspect_score(page, text):
    cue_settings(page).locator("[data-act=editCues]").click()
    editor = page.locator("#modal.lyricEditor")
    editor.locator(".cueText", has_text=text).first.wait_for()
    assert not editor.locator("[data-edit=source],[data-edit=shift]").count()
    page.keyboard.press("Escape")
    cue_settings(page)


def activity(page, text, *, compact=False, busy=True):
    hint = page.locator('#lyricActivity[role="status"]', has_text=text)
    hint.wait_for()
    assert hint.evaluate("""(el, expected) =>
      el.classList.contains('compact') === expected.compact &&
      el.classList.contains('busy') === expected.busy &&
      !el.closest('#verses') && getComputedStyle(el).pointerEvents === 'none' &&
      (cfg.motion || getComputedStyle(el.querySelector('i')).animationName === 'none')
    """, {"compact": compact, "busy": busy})


def cached(text, **fields):
    # A nonzero user offset intentionally suppresses automatic version changes.
    return dict(document(text, "LRCLIB"), offset=0, **fields)


def verify_rematch(page):
    def advance(track_id):
        # Model automatic queue advancement through normal status polling,
        # without a next-button click or a direct call to fetchLyrics().
        page.evaluate("id => matchTest.id = id", track_id)
        page.wait_for_function("id => track.id === id && listening.dataset.track === String(id)", arg=track_id)

    def expect(track_id, action, key):
        page.wait_for_function("matchTest.timing.length === 1")
        assert page.evaluate("matchTest.timing[0].request") == {"id": track_id, "action": action, "key": key}

    def finish(doc):
        page.evaluate("doc => matchTest.finishTiming(doc)", doc)
        page.evaluate("new Promise(resolve => requestAnimationFrame(() => resolve(true)))")

    def displayed(text):
        page.locator("#verses.timed .original", has_text=text).wait_for()
        assert page.locator("#verses.timed .original").all_text_contents() == [text]

    advance(10)
    expect(10, "auto", "check-10")
    displayed("待核对版本")
    activity(page, "匹配逐字时间", compact=True)
    old = page.locator("#verses .at").element_handle()
    top = old.bounding_box()["y"]
    finish(cached("待核对版本", versionId=10, rematchKey="repair-10"))
    expect(10, "rematch", "repair-10")
    activity(page, "查找其他版本", compact=True)
    displayed("待核对版本")
    assert old.evaluate("el => el === document.querySelector('#verses .at')")
    assert abs(old.bounding_box()["y"] - top) < 1
    finish(cached("更合适的版本", versionId=100, analysisKey="check-100"))
    displayed("更合适的版本")
    expect(10, "auto", "check-100")
    activity(page, "匹配逐字时间", compact=True)
    finish(cached("更合适的版本", versionId=100))
    page.locator("#lyricActivity").wait_for(state="hidden")
    assert page.evaluate("lyrics.versionId === 100 && !lyrics.activity")

    advance(11)
    expect(11, "rematch", "repair-11")
    activity(page, "查找其他版本", compact=True)
    advance(12)
    displayed("新曲目保留")
    finish(cached("上一首迟到的版本", versionId=110))
    displayed("新曲目保留")
    assert page.locator("#lyricActivity").is_hidden()

    advance(13)
    expect(13, "auto", "check-13")
    activity(page, "匹配逐字时间", compact=True)
    advance(14)
    displayed("另一首保留")
    finish(cached("过期核对结果", rematchKey="must-not-run"))
    displayed("另一首保留")
    assert not page.evaluate("matchTest.timing.length")

    advance(15)
    expect(15, "rematch", "repair-15")
    finish(None)
    displayed("原版本不变")
    activity(page, "已保留当前歌词", compact=True, busy=False)
    page.locator("#lyricActivity").wait_for(state="hidden")
    displayed("原版本不变")
    print("Word analysis, automatic rematch, no improvement and late track replies passed", flush=True)


def verify_plain(page):
    lines = [{"text": f"手选乙版，第 {i} 段", "words": [], "translations": []} for i in range(1, 61)]
    lines[15]["text"] += "MixedScript测试" * 15
    doc = {"source": "LRCLIB", "synced": False, "lines": lines, "timingKey": "plain-81",
           "versionId": 81, "manualChoice": True, "canSearch": True,
           "canSearchOnline": True, "preferOnline": True}
    page.evaluate("lyrics => matchTest.reply({status:'matched', lyrics})", doc)
    verses = page.locator("#verses.plain")
    verses.wait_for()
    cue_settings(page).locator("[data-act=editCues]").click()
    editor = page.locator("#modal.lyricEditor")
    editor.wait_for()
    assert editor.locator(".cueText").first.inner_text().strip() == lines[0]["text"]
    assert editor.locator(".cueRow").count() == len(lines)
    page.keyboard.press("Escape")
    cue_settings(page)
    page.keyboard.press("Escape")
    preferences_entry(page)
    page.keyboard.press("Escape")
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
    search_from_preferences(page)
    page.wait_for_function("matchTest.pending.length===1")
    activity(page, "正在查找", compact=True)
    assert abs(paragraph.bounding_box()["y"] - top) < 2
    assert verses.locator("p").count() == len(lines)
    assert page.evaluate("matchTest.calls.at(-1)") == {"id": 4, "manual": True, "refresh": True}
    page.evaluate("matchTest.reply({status:'offline'})")
    page.locator("#lyricMatches p", has_text="暂时无法连接歌词服务").wait_for()
    assert page.evaluate("!lyrics.status")
    page.locator('.lyricQuery [name="title"]').fill("测试曲名")
    page.locator('.lyricQuery [name="artist"]').fill("")
    page.locator('.lyricQuery [name="artist"]').press("Enter")
    page.wait_for_function("matchTest.pending.length===1")
    assert page.evaluate("matchTest.calls.at(-1)") == {
        "id": 4, "manual": True, "refresh": True, "query": {"title": "测试曲名", "artist": ""}}
    candidate = {"id": -20, "title": "测试曲名", "artist": "演示", "source": "网易云音乐", "synced": True, "duration": 190}
    page.evaluate("c => matchTest.reply({status:'choices', candidates:[c]})", candidate)
    apply_button(page, candidate).click()
    page.wait_for_function("matchTest.pending.length===1")
    assert page.evaluate("matchTest.calls.at(-1)") == {"id": 4, "manual": True, "choice": -20}
    page.evaluate("matchTest.reply({status:'none'})")
    page.locator("#lyricMatches p", has_text="没有找到匹配的歌词").wait_for()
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
    page.evaluate(BRIDGE, {"initial": 1, "duration": 200})
    page.evaluate(MOCK, {
        "empty": {"lines": [], "synced": False, "canSearch": True, "canSearchOnline": True, "offset": 0.125},
        "docs": {
            2: document("本地文件", "local.lrc", False),
            3: document("缓存命中", "LRCLIB"),
            7: document("新曲目文本", "new.lrc", False),
            10: cached("待核对版本", versionId=10, analysisKey="check-10"),
            11: cached("准备重找", rematchKey="repair-11"),
            12: document("新曲目保留", "local.lrc", False),
            13: cached("准备核对", analysisKey="check-13"),
            14: document("另一首保留", "local.lrc", False),
            15: cached("原版本不变", rematchKey="repair-15"),
            16: document("本地同步版本", "track.lrc", False),
            19: cached("继续校正", versionId=19, rematchKey="retry-19"),
            20: cached("等待核对", versionId=20, rematchKey="retry-20"),
        },
        "manual": document("手动关联文本", "manual.lrc", False),
    })
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.canSearch")
    page.locator('#utility [data-act="lyrics"]').click()
    def quiet():
        page.locator("#verses.waitingLyrics").wait_for()
        assert not page.locator("#verses").text_content()

    quiet()
    activity(page, "播放后自动查找歌词", busy=False)

    def next_track(index):
        page.mouse.move(50, page.viewport_size["height"] - 20)
        page.locator('#transport [data-act="next"]').click()
        page.wait_for_function("id => track.id===id && listening.dataset.track===String(id)", arg=index)

    def switch(enabled, *, from_preferences=False):
        if from_preferences:
            click_tool(page, "lyricOptions")
            preferences_entry(page).click()
        else:
            click_tool(page, "alignLyrics")
        panel = cue_settings(page, editable=page.evaluate("!!lyrics.timingKey"))
        assert panel.locator("input[name=onlineLyrics]").is_checked() != enabled
        panel.locator('label:has([name="onlineLyrics"])').click()
        page.wait_for_function("enabled => cfg.onlineLyrics===enabled", arg=enabled)
        panel.locator('[data-act="cancel"]').click()
        assert page.locator("#mask").is_hidden()

    def expect_request(index, **params):
        page.wait_for_function("matchTest.pending.length===1")
        assert page.evaluate("matchTest.calls.at(-1)") == dict(id=index, **params)

    def reply(text):
        result = {"status": "matched", "lyrics": document(text, "LRCLIB")}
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
    activity(page, "正在查找")
    assert page.evaluate("matchTest.delays[0]") >= 700
    reply("自动匹配文本")
    displayed("自动匹配文本")
    assert page.locator("#lyricActivity").is_hidden()
    assert page.evaluate("lyrics.offset") == 0.125
    next_track(2)
    displayed("本地文件")
    no_more_calls(1)
    next_track(3)
    # A delayed local read should show progress without old words or buttons.
    quiet()
    activity(page, "读取本机歌词")
    page.evaluate("matchTest.readCache()")
    displayed("缓存命中")
    no_more_calls(1)
    assert page.evaluate("matchTest.flashes") == 0
    assert page.evaluate("matchTest.fades") == [1, 0, 1, 0, 1]
    page.evaluate("configure({motion:false})")
    print("Local/cache and online progress, enter and exit fades passed", flush=True)

    switch(False, from_preferences=True)
    next_track(4)
    page.locator("#verses.emptyLyrics").wait_for()
    no_more_calls(1)
    switch(True)
    expect_request(4)
    quiet()
    candidates = [{"id": n, "title": title, "artist": "测试", "album": "示例", "duration": 200, "synced": n == 43}
                  for n, title in [(43, "测试甲版"), (81, "测试乙版")]]
    chosen = dict(document("第一项已载入", "LRCLIB"), versionId=43)
    page.evaluate("r => matchTest.reply(r)", {"status": "matched", "lyrics": chosen, "candidates": candidates})
    displayed("第一项已载入")
    assert page.locator("#mask").is_hidden()
    click_tool(page, "lyricOptions")
    search_from_preferences(page, cached=True)
    expect_request(4, manual=True, refresh=True)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
    assert "测试甲版" in page.locator('#lyricMatches .lyricResult[aria-current="true"]').inner_text()
    check_small_picker(page, candidates)
    apply_button(page, candidates[1], 1).click()
    expect_request(4, manual=True, choice=81)
    verify_plain(page)
    print("Disabled lookup, re-enable and manual version selection passed", flush=True)

    next_track(5)
    expect_request(5)
    quiet()
    click_tool(page, "alignLyrics")
    open_sources(page, editable=False).locator("[data-act=loadLrc]").click()
    displayed("手动关联文本")
    assert page.evaluate("matchTest.selected") == [5]
    cue_settings(page)
    reply("过期自动匹配")
    displayed("手动关联文本")
    inspect_score(page, "手动关联文本")
    page.keyboard.press("Escape")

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
    expect_request(8, manual=True, refresh=True)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
    apply_button(page, candidates[0]).click()
    expect_request(8, manual=True, choice=43)
    reply("手选第一项")
    displayed("手选第一项")
    assert page.locator("#mask").is_hidden()
    print("Explicit version selection while automatic matching is disabled passed", flush=True)
    switch(True)
    next_track(9)
    expect_request(9)
    quiet()
    page.evaluate("matchTest.reply({status:'none'})")
    page.locator('#verses [data-act="loadLrc"]').wait_for()
    assert page.locator('#verses [data-act="searchLyrics"]').is_visible()
    assert not page.locator("#verses h2, #verses [role=status]").count()
    activity(page, "没有找到匹配的歌词", busy=False)
    assert page.evaluate("matchTest.fades.length") == 5
    print("Quiet manual options after no match and disabled transitions passed", flush=True)
    click_tool(page, "alignLyrics")
    open_search(page, editable=False)
    expect_request(9, manual=True, refresh=True)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
    apply_button(page, candidates[0]).click()
    expect_request(9, manual=True, choice=43)
    reply("从缺词页手选新版本")
    displayed("从缺词页手选新版本")
    inspect_score(page, "从缺词页手选新版本")
    page.keyboard.press("Escape")
    verify_rematch(page)

    # A sidecar suppresses background lookup but must not prevent an explicit
    # search. Only an accepted choice replaces the currently displayed score.
    before = page.evaluate("matchTest.calls.length")
    next_track(16)
    displayed("本地同步版本")
    no_more_calls(before)
    click_tool(page, "alignLyrics")
    open_search(page)
    expect_request(16, manual=True, refresh=True)
    page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
    apply_button(page, candidates[0])
    page.locator("#cuePicker .lyricQuery input").first.press("Escape")
    page.locator("#modal.cueSources [data-act=searchLyrics]").wait_for()
    assert page.locator("#cuePicker").count() == 0
    page.keyboard.press("Escape")
    cue_settings(page)
    displayed("本地同步版本")
    open_search(page)
    displayed("本地同步版本")
    apply_button(page, candidates[0]).click()
    expect_request(16, manual=True, choice=43)
    displayed("本地同步版本")
    assert page.evaluate("lyrics.offset === 0.125")
    picked = dict(document("校正所选新版", "LRCLIB", False), versionId=43, manualChoice=True, preferOnline=True)
    del picked["offset"]  # Selecting a different version clears the old offset.
    page.evaluate("lyrics => matchTest.reply({status:'matched', lyrics})", picked)
    displayed("校正所选新版")
    inspect_score(page, "校正所选新版")
    assert page.evaluate("lyrics.versionId === 43 && lyrics.manualChoice && !lyrics.offset && !lyrics.canSearch")
    open_sources(page).locator("[data-act=useLocal]").click()
    displayed("本地同步版本")
    inspect_score(page, "本地同步版本")
    assert page.evaluate("matchTest.resets") == [{"id": 16, "useLocal": True, "offset": 0}]
    page.keyboard.press("Escape")
    assert page.locator("#mask").is_hidden()
    assert page.evaluate("!matchTest.pending.length && !matchTest.timing.length")
    print("Manual online choice and local reset both return to the correct editor", flush=True)

    next_track(17)
    expect_request(17)
    page.evaluate("showLyricProgress({id:17, phase:'comparing'})")
    activity(page, "比较相近版本")
    nearby = cached("相近歌词", versionId=43, analysisKey="try-word")
    page.evaluate("r => matchTest.reply(r)", {"status": "matched", "approximate": True,
                                             "lyrics": nearby, "candidates": candidates})
    page.wait_for_function("matchTest.timing.length === 1")
    activity(page, "匹配逐字时间", compact=True)
    del nearby["analysisKey"]
    nearby["lines"][0]["estimatedWords"] = [{"start": .25, "end": 1, "text": "相近歌词"}]
    page.evaluate("d => matchTest.finishTiming(d)", nearby)
    message = page.locator("#lyricActivity.matched")
    message.wait_for()
    assert "逐行与逐字" in message.inner_text()
    change = message.locator("button")
    change.hover()
    page.wait_for_timeout(3300)
    assert change.is_visible()
    change.click()
    page.locator("#cuePicker #lyricMatches").wait_for()
    apply_button(page, candidates[0])
    assert not page.evaluate("matchTest.pending.length")
    page.keyboard.press("Escape")
    page.locator("#modal.cueSources [data-act=searchLyrics]").wait_for()
    page.keyboard.press("Escape")
    cue_settings(page)
    page.keyboard.press("Escape")
    next_track(18)
    expect_request(18)
    page.evaluate("r => matchTest.reply(r)", {"status": "matched", "approximate": True,
                                             "lyrics": cached("逐行版本"), "candidates": candidates})
    message.wait_for()
    assert "逐行同步" in message.inner_text()
    page.wait_for_timeout(2450)
    assert message.is_visible()
    message.wait_for(state="hidden", timeout=1400)
    displayed("逐行版本")
    print("Candidate comparison, alignment status, hover, immediate picker and dismissal passed", flush=True)

    score = fixture()
    score["lines"] = score["lines"][:9]
    score["creditLines"] = [0, 3, 8]
    page.evaluate("doc => { lyrics = displayLyrics(doc); refreshLyricView(); }", score)
    # Keep the mock's current queue ID when moving the clock.
    page.evaluate("matchTest.position = 12.55; applyStatus({...state, position:12.55})")
    page.wait_for_function("lineIndex===2")
    assert page.locator("#verses > button").count() == 6
    assert page.locator("#verses > .at").get_attribute("data-act") == "line.2"
    click_tool(page, "alignLyrics")
    cue_settings(page).locator("[data-act=editCues]").click()
    assert page.locator(".cueRow").count() == 9
    assert page.locator(".cueRow.credit").count() == 3
    page.keyboard.press("Escape")
    cue_settings(page).locator('label:has([name="hideLyricCredits"])').click()
    assert page.locator("#verses > button").count() == 9
    assert page.locator("#verses > .at").get_attribute("data-act") == "line.4"
    page.keyboard.press("Escape")
    click_tool(page, "lyricOptions")
    preferences_entry(page).click()
    panel = cue_settings(page)
    assert not panel.locator('[name="hideLyricCredits"]').is_checked()
    panel.locator('label:has([name="hideLyricCredits"])').click()
    assert page.locator("#verses > button").count() == 6
    assert page.evaluate("lyrics.allLines.length") == 9
    print("Credit filtering keeps complete editor rows and playback indices in sync", flush=True)
    panel.locator("#cueBack").click()
    preferences_entry(page)
    page.keyboard.press("Escape")

    # Search is a preview. Its request must neither cancel the current
    # timing job nor block the editor, regardless of which answer arrives first.
    for index in (19, 20):
        next_track(index)
        page.wait_for_function("matchTest.timing.length === 1 && lyrics.rematching")
        click_tool(page, "alignLyrics")
        open_search(page, editable=False)
        expect_request(index, manual=True, refresh=True)
        if index == 19:
            page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
            apply_button(page, candidates[0])
            page.locator("#backToCues").click()
            page.keyboard.press("Escape")
            assert "查找其他版本" in cue_settings(page, editable=False).locator("#cueStatus").inner_text()
            page.evaluate("matchTest.finishTiming(null)")
        else:
            page.evaluate("doc => matchTest.finishTiming(doc)", cached("核对完成", versionId=21))
            displayed("核对完成")
            page.locator("#backToCues").click()
            page.keyboard.press("Escape")
            cue_settings(page)
            page.evaluate("matchTest.reply({status:'none'})")
        page.wait_for_function("!lyrics.rematching")
        cue_settings(page).locator("[data-act=editCues]").click()
        editor = page.locator("#modal.lyricEditor")
        editor.wait_for()
        assert page.evaluate("!lyrics.rematching && !!lyrics.timingKey && !lyrics.status")
        assert editor.locator("[data-edit=words]").is_enabled()
        assert editor.locator("[data-edit=estimate]").is_enabled()
        page.keyboard.press("Escape")
        cue_settings(page)
        page.keyboard.press("Escape")
    print("Manual searches during rematch leave automatic line and word tools available", flush=True)

    # Open the picker before the delayed automatic lookup. Keep the manual
    # request separate even if its response arrives after the user closes it.
    for index, leave in enumerate(("close", "escape", "back"), 21):
        page.evaluate("() => { matchTest.playing = false; return command('status'); }")
        next_track(index)
        activity(page, "播放后自动查找歌词", busy=False)
        click_tool(page, "alignLyrics")
        sources = open_sources(page, editable=False)
        before = page.evaluate("matchTest.calls.length")
        page.evaluate("() => { matchTest.playing = true; return command('status'); }")
        sources.locator("[data-act=searchLyrics]").click()
        expect_request(index, manual=True, refresh=True)
        if leave == "close":
            page.locator('#modal [data-act="cancel"]').click()
            assert page.locator("#mask").is_hidden()
            no_more_calls(before + 1)
            page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
        else:
            page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
            apply_button(page, candidates[0])
            expected_count = before + 1
            if leave == "back":
                page.locator('.lyricQuery [name="title"]').fill("手动测试")
                page.locator('.lyricQuery [name="artist"]').fill("")
                page.locator('.lyricQuery [name="artist"]').press("Enter")
                expect_request(index, manual=True, refresh=True, query={"title": "手动测试", "artist": ""})
                page.evaluate("c => matchTest.reply({status:'choices', candidates:c})", candidates)
                apply_button(page, candidates[0])
                expected_count += 1
            no_more_calls(expected_count)
            if leave == "escape":
                page.keyboard.press("Escape")
            else:
                page.locator("#backToCues").click()
            sources.locator("[data-act=searchLyrics]").wait_for()
        expect_request(index)
        quiet()
        reply("恢复自动查询")
        displayed("恢复自动查询")
        assert page.evaluate("!lyrics.status && !matchTest.pending.length")
        assert page.locator("#cuePicker").is_hidden()
        if leave != "close":
            sources.locator('[data-act="cancel"]').click()
        assert page.locator("#mask").is_hidden()
    print("Close, Escape and back resume automatic matching after an empty-track manual search", flush=True)

    # The same picker opened while an automatic request is already running
    # must reuse its candidates without another lookup or dismissing the dialog.
    next_track(24)
    expect_request(24)
    count = page.evaluate("matchTest.calls.length")
    click_tool(page, "alignLyrics")
    open_search(page, editable=False)
    page.evaluate("r => matchTest.reply(r)", {"status": "matched", "approximate": True,
                                             "lyrics": cached("自动版本", versionId=43), "candidates": candidates})
    displayed("自动版本")
    apply_button(page, candidates[0])
    assert page.evaluate("matchTest.calls.length") == count
    page.locator('#modal [data-act="cancel"]').click()
    assert page.evaluate("!lyrics.status && !matchTest.pending.length")
    print("Opening the picker mid-lookup retains the match and its candidates", flush=True)

    # Global behavior can be configured before choosing a track. Its single
    # entry returns to the lyrics preference tab, never the general tab.
    page.evaluate("matchTest.id = null")
    page.wait_for_function("!track && view === 'home' && !transition")
    page.locator("#tools [data-act=settings]").click()
    page.locator('[data-pref-tab="lyrics"]').click()
    preferences_entry(page).click()
    globals_only = cue_settings(page, selected=False)
    globals_only.locator('label:has([name="onlineLyrics"])').click()
    page.wait_for_function("cfg.onlineLyrics === false")
    page.keyboard.press("Escape")
    preferences_entry(page).click()
    assert not cue_settings(page, selected=False).locator("[name=onlineLyrics]").is_checked()
    globals_only.locator('[data-act="cancel"]').click()
    assert page.locator("#mask").is_hidden()
    print("Shared lyric settings, preferences return and no-track global controls passed", flush=True)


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
