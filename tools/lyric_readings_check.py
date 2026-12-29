"""Offline WebView rendering checks for independent Japanese readings and translations."""

from lyrics_check import BRIDGE, ROOT, click_tool, sync_playwright

TEXT = '今日は窓辺に光が差す'
READING = {
    "romaji": "kyou wa madobe ni hikari ga sasu",
    "units": [
        {"start": start, "end": end, "text": text} for start, end, text in [
            (0, 2, "kyou"), (2, 3, " wa"), (3, 5, " madobe"), (5, 6, " ni"),
            (6, 7, " hikari"), (7, 8, " ga"), (8, 9, " sa"), (9, 10, "su")
        ]
    ],
    "ruby": [
        {"start": start, "end": end, "text": text} for start, end, text in [
            (0, 2, "きょう"), (3, 5, "まどべ"), (6, 7, "ひかり"), (8, 9, "さ")
        ]
    ],
}


def fixture():
    lines = [{"text": "作詞", "start": 0, "end": 8, "words": []}]
    for i in range(1, 25):
        start = i * 8
        lines.append({"text": TEXT, "start": start, "end": start + 8,
                      "words": [{"text": c, "start": start + j * .5, "end": start + (j + 1) * .5}
                                for j, c in enumerate(TEXT)],
                      "translations": ["今天，阳光照进窗边。"]})
    return {"duration": 200, "initial": 67.25,
            "lyrics": {"lines": lines, "synced": True, "timingKey": "first", "creditLines": [0]}}


def launch(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, fixture())
    page.evaluate("""reading => {
        const api = pywebview.api, invoke = api.invoke;
        lyricTest.calls = [];
        lyricTest.translationCalls = [];
        lyricTest.installed = true;
        const installedTranslations = ['japaneseTranslationPack', 'englishTranslationPack'];
        api.invoke = async (op,p) => {
          if (installedTranslations.includes(op)) return {data:{installed:true}};
          if (op === 'localTranslations') {
            lyricTest.translationCalls.push(p);
            if (p.key === 'pending-ja') await new Promise(resolve => lyricTest.finishJa = resolve);
            if (p.key === 'credits') return {data:{translations:['', '自动日译']}};
            if (p.key === 'return-ja' && !lyricTest.cancelJa) {
              await new Promise(resolve => lyricTest.cancelJa = resolve);
              return {data:null};
            }
            if (p.key === 'english') return {data:{translations:['自动英译', '请勿覆盖']}};
            return {data:{translations:['自动日译']}};
          }
          if (op === 'japaneseReadings') {
            lyricTest.calls.push(p);
            const installed = lyricTest.installed;
            if (p.key === 'delayed') await new Promise(resolve => lyricTest.reply = resolve);
            if (p.key === 'punct') return {data:{installed, japanese:true, readings:[{
              romaji:'sora.', units:[{start:0,end:1,text:'sora'}], ruby:[{start:0,end:1,text:'そら'}]
            }]}};
            return {data:{installed, japanese:true, readings:[null, ...Array(24).fill(reading)]}};
          }
          if (op === 'japanesePack') return {data:{installed:lyricTest.installed}};
          const reply = await invoke(op,p);
          if (op === 'init') {
            Object.assign(reply.data.settings, {japaneseReading:'off', japaneseTranslation:true,
                englishTranslation:true,japaneseTiming:false,hideLyricCredits:true});
            reply.data.installedTranslations = installedTranslations;
          }
          return reply;
        };
    }""", READING)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.timingKey")
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function("view==='immersive' && !transition && $('#verses .at .word.lit')")


def verify_editor(page):
    page.evaluate("""() => {
        const api = pywebview.api, invoke = api.invoke;
        lyricTest.saves = [];
        lyricTest.voices = 0;
        lyricTest.voiceReplies = [];
        api.invoke = async (op, p) => {
          if (op === 'japaneseVoices') {
            lyricTest.voices++;
            await new Promise(resolve => lyricTest.voiceReplies.push(resolve));
          }
          if (op === 'saveJapaneseReadings') {
            lyricTest.saves.push(p);
            lyricTest.manual = p.edits[0].text;
          }
          if (!['japaneseVoices','saveJapaneseReadings','japaneseReadings'].includes(op)) return invoke(op,p);
          const reply = await invoke('japaneseReadings', {id:p.id, key:p.key});
          reply.data.readings = reply.data.readings.map(row => structuredClone(row));
          if (op === 'japaneseReadings') reply.data.checkVoice = true;
          const entry = reply.data.readings[8];
          if (op !== 'japaneseReadings' || lyricTest.detected) {
            const manual = op !== 'japaneseVoices' && !!lyricTest.manual;
            Object.assign(entry.ruby[0], manual ? {manual:true, text:lyricTest.manual} : {detected:true, text:'こんにち'});
            entry.units[0].text = manual ? 'kyo-' : 'konnichi';
            entry.romaji = entry.units.map(u => u.text).join('');
          }
          return reply;
        };
        cfg.japaneseTiming = true;
    }""")
    click_tool(page, "alignLyrics")
    edit = page.locator("#modal [data-act=editReadings]")
    edit.wait_for()
    assert not page.evaluate("lyricTest.calls.length")
    edit.click()
    assert page.locator("#readingRows details[open]").get_attribute("data-line") == '8'
    assert page.evaluate("lyricTest.voices") == 0
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.evaluate("setJapaneseReading('hiragana')")
    label = page.locator('#verses .at .kanaHint').first
    assert label.get_attribute("data-hint") == 'きょう'
    page.evaluate("""async () => {
        await setJapaneseReading('romaji');
        await setJapaneseReading('hiragana');
        lyricTest.active = $('#verses .at');
        lyricTest.neighbour = lyricTest.active.nextElementSibling.querySelector('.kanaHint');
        lyricTest.voiceReplies.shift()();
    }""")
    page.wait_for_function("$('#verses .at .kanaHint').dataset.hint === 'こんにち'")
    assert page.evaluate("lyricTest.voices") == 1
    page.evaluate("""() => {
        const next = {...structuredClone(lyrics),readingRevision:'revised'};
        if (!applyWordOverlay(next)) throw Error('Word overlay rejected');
        refreshLyricView();
    }""")
    page.wait_for_function("lyricTest.voices===2 && $('#verses .at .kanaHint').dataset.hint==='きょう'")
    assert page.evaluate("""lyricTest.active === $('#verses .at') &&
        lyricTest.neighbour === lyricTest.active.nextElementSibling.querySelector('.kanaHint')""")
    assert active_style(page, '.kanaHint.lit:not(.lyricGhost)')[-1] == '50.00%'
    page.set_viewport_size({"width": 375, "height": 680})
    click_tool(page, "alignLyrics")
    edit.click()
    page.wait_for_function("!$('#form').getAnimations().length")
    assert page.evaluate("""() => {
        const row = $('#readingRows details[open]').getBoundingClientRect();
        const list = $('#readingRows').getBoundingClientRect();
        return row.top >= list.top-1 && row.bottom <= list.bottom+1 &&
          $('#readingRows').scrollWidth <= $('#readingRows').clientWidth;
    }""")
    current = page.locator('#readingRows details[open] input').first
    save = page.locator('.readingEditor [type=submit]')
    assert current.input_value() == 'きょう'
    assert not page.locator('#readingRows [data-line="0"]').count()
    current.fill('abc')
    assert save.is_disabled() and current.get_attribute('aria-invalid') == 'true'
    current.fill('きょー')
    page.locator('#readingRows [data-line="9"] summary').click()
    page.locator('#currentReading').click()
    assert current.input_value() == 'きょー'
    expected = {"line": 8, "start": 0, "end": 2, "text": "きょー"}
    save.click()
    edit.wait_for()
    assert page.evaluate("lyricTest.saves") == [{"id": 1, "key": "first", "edits": [expected]}]
    page.evaluate("lyricTest.voiceReplies.shift()()")
    page.wait_for_timeout(480)
    assert label.get_attribute("data-hint") == 'きょー'
    assert page.locator("#verses .at .kanaHint").count() == 4
    assert not page.locator("#verses .lyricGhost").count()
    page.evaluate("setJapaneseReading('romaji')")
    assert page.locator('#verses .at .romanLine').text_content().startswith('kyo-')
    edit.click()
    item = page.locator('#readingRows details[open] .readingPair').first
    assert item.locator("small").inner_text() == "手动"
    item.locator('button').click()
    save.click()
    edit.wait_for()
    assert page.evaluate("lyricTest.saves[1].edits") == [dict(expected, text='')]
    page.wait_for_function("$('#verses .at .romanLine').textContent.startsWith('konnichi')")
    edit.click()
    assert item.locator("small").inner_text() == "听辨"
    current.fill('あした')
    page.evaluate("lyrics.timingKey = 'stale'")
    save.click()
    assert page.evaluate("lyricTest.saves.length") == 2
    print("Reading editor, source indices, native voice pass, revisions, race, manual override and reset passed")


def active_style(page, selector):
    return page.locator("#verses .at " + selector).evaluate("""node => {
        const style = getComputedStyle(node);
        return [style.backgroundImage, style.getPropertyValue('--ink'), style.getPropertyValue('--halo'),
                style.getPropertyValue('--halo-strength'), style.getPropertyValue('--heat'),
                style.getPropertyValue('--lyric-glow'), style.getPropertyValue('--word')];
    }""")


def verify(page):
    assert page.evaluate("lyricTest.calls.length") == 0
    click_tool(page, 'readingMenu')
    page.locator('#menu button', has_text='整句罗马音').click()
    roman = page.locator('#verses .at .romanLine')
    roman.wait_for()
    assert roman.text_content() == READING["romaji"]
    assert page.locator('#verses .at small').text_content() == "今天，阳光照进窗边。"
    assert page.evaluate("lyricTest.calls") == [{"id": 1, "key": "first"}]
    assert page.evaluate("!cfg.japaneseTiming && cfg.translations")
    page.wait_for_timeout(500)
    for mode in ('romaji', 'hiragana'):
        if mode == 'hiragana':
            click_tool(page, 'lyricOptions')
            page.locator('select[name=japaneseReading]').select_option(mode)
            page.keyboard.press('Escape')
            page.wait_for_function("!!$('#verses .at .kanaHint')")
            roman.wait_for(state="detached")
        for skin in ('classic', 'ambient'):
            click_tool(page, 'lyricStyle.' + skin)
            for color in ('white', 'black') if skin == 'ambient' else ('white',):
                page.evaluate('ink => configure({lyricInk:ink})', color)
                page.wait_for_timeout(500)
                if skin == 'ambient':
                    assert page.evaluate("listening.classList.contains('darkInk')") == (color == 'black')
                source = active_style(page, '.word.lit')
                target = active_style(page, '.romanLine .lit' if mode == 'romaji' else '.kanaHint.lit')
                translation = active_style(page, 'small .lit')
                assert source == target and source[-1] == '50.00%', (source, target)
                # Seven translated glyphs share the first nine source glyphs.
                # At 6.5 the sixth one has just begun, with locally tapered glow.
                assert page.locator('#verses .at small .lit').text_content() == '进'
                assert source[1:4] == translation[1:4] and source[5] == translation[5]
                assert 0 < float(translation[4]) < float(source[4])
                assert translation[-1] == '5.56%', translation
                assert translation[0].replace('5.56%', '50%') == source[0], (translation[0], source[0])
                if skin == 'ambient':
                    assert '255, 227, 52' not in source[0], source
    assert page.evaluate("lyricTest.calls.length") == 1
    assert page.locator("#verses .at .original").text_content() == TEXT
    assert page.locator('#verses .at .kanaHint').evaluate_all(
        "nodes => nodes.map(el => el.dataset.hint)") == ['きょう', 'まどべ', 'ひかり', 'さ']
    page.evaluate("lyricTest.set(64.25)")
    page.wait_for_function("$('#verses .at .word.lit')?.textContent === '今'")
    assert active_style(page, '.kanaHint.lit')[-1] == '25.00%'
    assert active_style(page, 'small .lit')[-1] == '38.89%'
    page.evaluate("lyricTest.set(70)")
    page.wait_for_function("!$('#verses .at .word.lit')")
    assert not page.locator('#verses .at .lyricInk:is(.lit,.unlit)').count()
    page.evaluate("lyricTest.set(67.25)")
    page.wait_for_function("$('#verses .at .word.lit')?.textContent === '光'")
    page.set_viewport_size({"width": 375, "height": 780})
    page.wait_for_timeout(450)
    assert page.evaluate("""() => {
        const labels = $$('#verses .at .kanaHint').map(node => node.getBoundingClientRect());
        return $('#listenTools').getBoundingClientRect().right <= innerWidth &&
          labels.every((a, i) => a.left >= 0 && a.right <= innerWidth && labels.slice(i + 1).every(b =>
            a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top));
    }""")
    page.evaluate("lyricTest.original = $('#verses .at')")
    click_tool(page, 'translate')
    page.wait_for_function("!!$('#verses .at .lyricGhost')")
    page.evaluate("""async () => {
        await setTranslations(true);
        await setJapaneseReading('romaji');
        await setJapaneseReading('off');
        await setTranslations(false);
        await setJapaneseReading('hiragana');
        await setTranslations(true);
    }""")
    page.wait_for_timeout(650)
    assert page.evaluate("""lyricTest.original === $('#verses .at') &&
        !$('.lyricGhost,.romanLine') && $$('#verses .at .kanaHint').length === 4 &&
        $$('#verses .at small').length === 1 && lyricTest.calls.length === 1""")
    assert active_style(page, '.kanaHint.lit')[-1] == '50.00%'
    page.evaluate("""async () => {
        await configure({motion:false});
        await setJapaneseReading('romaji');
        await setTranslations(false);
    }""")
    assert page.evaluate("!$('.lyricGhost') && !scrollingRows.size && !!$('.romanLine') && !$('#verses small')")
    page.evaluate("""async () => {
        lyricTest.setScore({...lyrics, lines:lyrics.allLines, timingKey:'delayed'});
        await fetchLyrics();
        lyricTest.installed = false;
        lyricTest.setScore({...lyrics, lines:lyrics.allLines, timingKey:'new'});
        await fetchLyrics();
        lyricTest.reply();
    }""")
    page.wait_for_function("currentReadings()?.installed === false")
    assert not roman.count()
    click_tool(page, 'lyricOptions')
    page.locator("#pref-lyrics [data-act=readingPack]").click()
    page.locator('#cueJapanese [data-act=downloadJapanese]').wait_for()
    assert page.locator('#modal [data-act=editReadings]').is_hidden()
    assert not page.evaluate('cfg.japaneseTiming')
    page.evaluate("""() => {lyricTest.installed = true; readingPackInstalled();}""")
    roman.wait_for()
    page.locator('#modal [data-act=editReadings]').wait_for()
    assert page.evaluate("!cfg.japaneseTiming && currentReadings()?.installed")
    print("Readings, translation clocks, both skins and inks, interruption, narrow layout and missing pack passed")
    page.keyboard.press('Escape')
    page.keyboard.press('Escape')
    page.evaluate("""async () => {
        await setJapaneseReading('hiragana');
        lyricTest.set(3.6);
        lyricTest.setScore({timingKey:'punct',synced:true,lines:[
          {start:2,end:8,text:'空。',translations:[],words:[{start:2,end:5,text:'空。'}]}]});
        await fetchLyrics();
    }""")
    page.wait_for_function("!!$('.kanaTail') && !!$('.kanaHint.lit')")
    assert page.evaluate("lyricTest.inspect().progress") == [53.33]
    assert active_style(page, '.kanaHint.lit')[-1] == '53.33%'
    page.evaluate("""async () => {
        await setTranslations(true);
        lyrics.lines[0].localTranslation = '天空。';
        refreshAnnotations(true);
    }""")
    assert page.locator('#verses small').all_text_contents() == ['天空。']
    assert page.locator('#verses .at small .lit').text_content() == '空'
    assert active_style(page, 'small .lit')[-1] == '6.67%'
    page.evaluate("""() => {
        delete lyrics.lines[0].localTranslation;
        refreshAnnotations(true);
        writeLines();
    }""")
    assert not page.locator('#verses small').count()
    assert not page.evaluate("lyricTest.translationCalls.length")
    verify_local_translations(page)
    verify_translation_reset(page)
    page.evaluate("() => {lyrics={lines:[], status:'loading'}; writeLines();}")
    assert page.locator('[data-act=readingMenu]').is_hidden()
    print("Sustained Han syllable, punctuation, local translation insertion/removal and empty score passed")


def verify_local_translations(page):
    page.evaluate("""async () => {
        await setJapaneseReading('off');
        await setTranslations(false);
        lyricTest.score = (key, text, native = false) => {
          const lines = [{start:2,end:8,text,translations:[],words:[{start:2,end:5,text}]}];
          if (native) lines.push({start:8,end:15,text:'A street',translations:['已有译文'],words:[]});
          lyricTest.setScore({timingKey:key,synced:true,lines});
          return fetchLyrics();
        };
        await lyricTest.score('japanese', '静かな空');
    }""")
    assert page.evaluate("canTranslateLocally() && !$('[data-act=translate]').hidden && !lyricTest.translationCalls.length")
    click_tool(page, 'translate')
    page.wait_for_function("$('#verses small')?.textContent === '自动日译'")
    assert active_style(page, 'small .lit')[-1] == '13.33%'
    click_tool(page, 'lyricOptions')
    page.locator("#pref-lyrics [data-act=translationPacks]").click()
    page.locator('#cueJapaneseTranslation label').click()
    page.wait_for_function("!cfg.japaneseTranslation && !$('#verses small') && $('[data-act=translate]').hidden")
    assert page.evaluate("cfg.englishTranslation")
    page.locator('#cueJapaneseTranslation label').click()
    page.wait_for_function("$('#verses small')?.textContent === '自动日译'")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.evaluate("""async () => {
        await lyricTest.score('pending-ja', '静かな町');
        await lyricTest.score('english', 'A window', true);
        lyricTest.finishJa();
    }""")
    page.wait_for_function("$('#verses small')?.textContent === '自动英译'")
    assert page.locator('#verses small').all_text_contents() == ['自动英译', '已有译文']
    assert active_style(page, 'small .lit')[-1] == '82.86%'
    # Word analysis may replace rows under an unchanged lyric version.
    page.evaluate("""() => {
        const next = structuredClone(lyrics);
        delete next.lines[0].localTranslation;
        if (!applyWordOverlay(next) || !lyrics.lines[0].localTranslation) throw Error('Overlay removed translation');
        lyrics = structuredClone(lyrics);
        delete lyrics.lines[0].localTranslation;
        writeLines();
    }""")
    assert page.locator('#verses small').all_text_contents() == ['自动英译', '已有译文']
    assert page.evaluate("lyricTest.translationCalls.map(p => p.key)") == [
        'japanese', 'japanese', 'pending-ja', 'english']
    click_tool(page, 'alignLyrics')
    assert page.locator('#modal [data-act=editReadings]').is_hidden()
    page.keyboard.press('Escape')
    print("Offline translation display, settings shortcut, independent packs, native text and stale response passed")


def verify_translation_reset(page):
    # The full and credit-filtered scores cache markup separately for shared rows.
    page.evaluate("""async () => {
        await toggleCredits(false);
        lyricTest.setScore({timingKey:'credits',synced:true,creditLines:[0],lines:[
            {text:'作詞',start:0,end:2,words:[],translations:[]},
            {text:'静かな道',start:2,end:8,words:[],translations:[]}
        ]});
        await fetchLyrics();
    }""")
    page.wait_for_function("$('#verses small')?.textContent === '自动日译'")
    page.evaluate("""async () => {
        await toggleCredits(true);
        await configure({japaneseTranslation:false});
        await refreshLocalTranslations();
        await toggleCredits(false);
    }""")
    assert page.evaluate("lyrics.lines.length === 2 && $('[data-act=translate]').hidden")
    assert not page.locator('#verses small').count()
    # Going through a score with no eligible text must invalidate the pending
    # request, even if its cancellation arrives after returning to the first song.
    page.evaluate("""async () => {
        await lyricTest.score('other', '晌午');
        await configure({japaneseTranslation:true});
        await refreshLocalTranslations();
        await lyricTest.score('return-ja', '静かな町');
        const pending = localRequest.pending;
        await lyricTest.score('other', '晌午');
        await lyricTest.score('return-ja', '静かな町');
        lyricTest.cancelJa();
        await pending;
    }""")
    page.wait_for_function("$('#verses small')?.textContent === '自动日译'")
    assert page.evaluate("lyricTest.translationCalls.filter(p => p.key === 'return-ja').length") == 2
    print("Offline translation reset across credit filters and interrupted track changes passed")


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
            page.set_viewport_size({"width": 1280, "height": 800})
            launch(page)
            verify_editor(page)
        finally:
            browser.close()
            assert not errors, errors
