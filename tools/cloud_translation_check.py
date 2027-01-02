"""Exercise the real lyrics UI in offline Edge with a fake DeepSeek bridge."""

from lyrics_check import BRIDGE, ROOT, click_tool, sync_playwright


def launch(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"duration": 30, "initial": 2, "lyrics": {
        "synced": True, "timingKey": "morning", "creditLines": [2], "lines": [
            {"text": "A window at home", "start": 0, "end": 8, "words": [], "translations": []},
            {"text": "Morning light", "start": 8, "end": 16, "words": [], "translations": ["自带译文"]},
            {"text": "Words by Example", "start": 16, "end": 18, "words": [], "translations": []},
            {"text": "字幕协力：晨光", "start": 18, "end": 21, "words": [], "translations": []},
            {"text": "The <morning> breeze by the window " * 3, "start": 21, "end": 30,
             "words": [], "translations": []},
        ],
    }})
    page.evaluate("""() => {
      const test = lyricTest, api = pywebview.api, invoke = api.invoke;
      test.changes = [];
      test.requests = [];
      test.reviews = [];
      test.reviewCache = {};
      test.pendingReviews = {};
      test.leaked = false;
      test.submits = 0;
      document.addEventListener('submit', () => test.submits++, true);
      api.invoke = async (op, p) => {
        if (op === 'translationKey') {
          const {action, key} = p;
          test.changes.push(action);
          if (action === 'save') {
            if (key === 'sk-ui-rejected-000000') return {error:'密钥验证失败'};
            if (!['sk-ui-example-000000', 'sk-ui-renewed-000000'].includes(key)) return {error:'意外密钥'};
            if (!test.verified) await new Promise(resolve => test.verified = resolve);
          } else if ('key' in p) test.leaked = true;
          return {data:{hasKey:action !== 'clear', enabled:['save','enable'].includes(action), translations:true}};
        }
        if (JSON.stringify(p).includes('sk-ui-')) test.leaked = true;
        if (op === 'lyricCredits') {
          test.reviews.push(p);
          const reviewedCredits = await new Promise(resolve => test.pendingReviews[p.key] = resolve);
          test.reviewCache[p.key] = reviewedCredits;
          return {data:{reviewedCredits}};
        }
        if (op === 'translateLyrics') {
          test.requests.push(p);
          if (test.holdNext) {
            test.holdNext = false;
            await new Promise(resolve => test.finishOld = resolve);
            return {data:{translations:['过期译文', '', '', '', '过期译文']}};
          }
          if (p.refresh && test.fail) return {error:'重译失败，已保留原译文'};
          if (p.refresh && !test.finished) await new Promise(resolve => test.finished = resolve);
          return {data:{translations:[p.refresh ? '故乡的窗' : '家里的窗', '不应覆盖', '', '', '微风']}};
        }
        if (op === 'japaneseTranslationPack' || op === 'englishTranslationPack')
          return {data:{installed:false}};
        const reply = await invoke(op,p);
        if (op === 'init') {
          Object.assign(reply.data.settings, {translations:false, deepseekTranslation:false, hideLyricCredits:true,
            deepseekCredits:false, deepseekEffort:'high',
            japaneseTranslation:true, englishTranslation:true, motion:false});
          reply.data.deepseekKeySet = false;
        }
        if (op === 'lyrics' && cfg.deepseekTranslation && cfg.deepseekCredits && cfg.hideLyricCredits) {
          const doc = reply.data;
          if (doc.timingKey in test.reviewCache) doc.reviewedCredits = test.reviewCache[doc.timingKey];
          else doc.reviewCredits = true;
        }
        return reply;
      };
    }""")
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.timingKey")
    page.locator('#utility [data-act=lyrics]').click()
    page.wait_for_function("view === 'immersive' && !transition && !!$('#verses .at')")


def action(page, name):
    return page.locator(f'#cueDeepseek [data-deepseek={name}]')


def verify_key(page):
    click_tool(page, "lyricOptions")
    link = page.locator('#pref-lyrics [data-act=translationPacks]')
    assert "DeepSeek" in link.inner_text()
    assert page.locator('[data-act=retranslateLyrics]').is_hidden()
    link.click()
    field = page.locator('#deepseekKey')
    assert field.evaluate("el => el.type === 'password' && !el.name && !el.form && el.autocomplete === 'off'")
    assert page.locator('#cueTranslations .cueRecognition').count() == 2
    effort = page.locator('#deepseekEffort')
    assert effort.input_value() == 'high'
    effort.select_option('off')
    page.wait_for_function("cfg.deepseekEffort==='off' && !deepseekPending")
    assert not page.evaluate("lyricTest.requests.length")
    assert action(page, 'retranslate').is_hidden()
    review = page.locator('#modal [name=deepseekCredits]')
    assert review.is_disabled() or review.locator('..').is_hidden()
    field.fill("sk-ui-example-000000")
    page.locator('#modal [data-act=cancel]').click()
    assert not field.input_value()
    click_tool(page, "lyricOptions")
    link.click()
    field.press("Space")
    field.press("Enter")
    assert page.evaluate("!lyricTest.changes.length && !state.playing && !lyricTest.requests.length")
    field.fill("sk-ui-example-000000")
    field.press("Enter")
    page.locator('#cueDeepseek[aria-busy=true]').wait_for()
    assert not field.input_value() and action(page, 'save').is_disabled()
    field.press("Enter")
    page.keyboard.press("Escape")
    link.click()
    assert action(page, 'save').is_disabled()
    assert page.evaluate("lyricTest.changes") == ['save']
    page.evaluate("lyricTest.verified()")
    page.wait_for_function("$('#verses small')?.textContent === '家里的窗'")
    assert page.locator('#verses small').all_text_contents() == ['家里的窗', '自带译文', '微风']
    assert page.evaluate("lyricTest.requests") == [{"id": 1, "key": "morning"}]
    assert page.evaluate("cfg.translations && cfg.deepseekTranslation && deepseekKeySet")
    # Switching from a slow thinking request must not clear the last good
    # translation or let its late reply replace the newly selected level.
    page.evaluate("lyricTest.holdNext = true")
    effort.select_option('low')
    page.wait_for_function("!!lyricTest.finishOld && !deepseekPending && localRequest.message?.includes('思考')")
    assert '思考' in page.locator('#deepseekStatus').text_content()
    assert page.locator('#verses small').first.text_content() == '家里的窗'
    page.evaluate("() => { lyricTest.old = localRequest.pending; }")
    for level, count in [('max', 3), ('high', 4)]:
        effort.select_option(level)
        page.wait_for_function("""([level, count]) => cfg.deepseekEffort === level &&
            !deepseekPending && lyricTest.requests.length === count && !localRequest.loading""", arg=[level, count])
        assert not page.evaluate('lyricTest.reviews.length')
    page.evaluate("() => { lyricTest.finishOld(); return lyricTest.old; }")
    assert page.locator('#verses small').all_text_contents() == ['家里的窗', '自带译文', '微风']
    assert field.is_hidden() and not field.input_value()
    page.locator('#deepseekEnabled').locator('..').click()
    page.wait_for_function("!cfg.deepseekTranslation && $$('#verses small').length === 1")
    assert page.evaluate('deepseekKeySet') and action(page, 'retranslate').is_hidden()
    action(page, 'replace').click()
    field.fill("sk-ui-rejected-000000")
    action(page, 'save').click()
    page.locator('#deepseekStatus.invalid').wait_for()
    assert not field.input_value() and page.evaluate("deepseekKeySet && !cfg.deepseekTranslation")
    action(page, 'cancel').click()
    page.locator('#deepseekEnabled').locator('..').click()
    page.wait_for_function("cfg.deepseekTranslation && $('#verses small')?.textContent === '家里的窗'")
    action(page, 'replace').click()
    field.fill("sk-ui-renewed-000000")
    action(page, 'save').click()
    action(page, 'retranslate').wait_for()
    assert page.evaluate("lyricTest.changes") == ['save', 'disable', 'save', 'enable', 'save']
    print("Password isolation, close, verification lock, lyric overlay, switches and replacement passed")


def verify_credit_review(page):
    review = page.locator('#modal [name=deepseekCredits]')
    hide = page.locator('#modal [name=hideLyricCredits]')
    assert not review.is_checked() and not page.evaluate('lyricTest.reviews.length')
    assert page.locator('#verses > button').count() == 4
    page.evaluate("lyricTest.set(22.5); setLyricTempo(120)")
    assert not page.evaluate('beatPlan.cues.some(cue => cue.end === 21)')
    review.locator('..').click()
    page.wait_for_function("!!lyricTest.pendingReviews.morning")
    assert page.evaluate("lyricTest.reviews") == [{"id": 1, "key": "morning"}]
    page.locator('#modal [data-act=editCues]').click()
    assert page.locator('.cueRow.credit').count() == 1
    editor = page.locator('.cueRow input').last
    editor.focus()
    before = editor.input_value()
    page.evaluate("lyricTest.pendingReviews.morning([3])")
    page.wait_for_function("$$('#verses > button:not(.countIn)').length === 3")
    assert editor.input_value() == before and editor.evaluate("el => el === document.activeElement")
    assert page.locator('.cueRow.credit').count() == 2
    page.keyboard.press('Escape')
    assert page.evaluate("lyrics.allLines.length === 5 && lyrics.lines[2] === lyrics.allLines[4]")
    # Finishing alignment rereads the full source and must keep the cached mask.
    assert page.evaluate("""async () => {
      const score = (await pywebview.api.invoke('lyrics', {id:1})).data;
      score.lines[4].estimatedWords = [{text:score.lines[4].text, start:21, end:25}];
      return applyWordOverlay(displayLyrics(score));
    }""")
    assert page.evaluate('beatPlan.cues.some(cue => cue.end === 21 && cue.index === 2)')
    page.evaluate("setLyricTempo(null)")
    assert page.locator('#verses .at').get_attribute('data-act') == 'line.2'
    assert page.locator('#verses small').all_text_contents() == ['家里的窗', '自带译文', '微风']
    page.locator('#modal [data-act=editCues]').click()
    assert page.locator('.cueRow').count() == 5
    assert page.locator('.cueRow.credit').evaluate_all('rows => rows.map(row => +row.dataset.row)') == [2, 3]
    page.keyboard.press('Escape')
    hide.locator('..').click()
    page.wait_for_function("$$('#verses > button').length === 5")
    assert page.locator('#verses .at').get_attribute('data-act') == 'line.4'
    assert review.is_disabled() or review.locator('..').is_hidden()
    hide.locator('..').click()
    page.wait_for_function("$$('#verses > button').length === 3")
    review.locator('..').click()
    page.wait_for_function("$$('#verses > button').length === 4")
    assert page.locator('#verses .at').get_attribute('data-act') == 'line.3'
    assert '字幕协力' in page.locator('#verses').text_content()
    review.locator('..').click()
    page.wait_for_function("$$('#verses > button').length === 3")
    assert page.evaluate("lyricTest.reviews.length") == 1

    # Same recording, new lyric version. An old review cannot hide the
    # replacement's first line, even when both scores have the same length.
    page.evaluate("""async () => {
      const original = (await pywebview.api.invoke('lyrics', {id:1})).data;
      lyricTest.version = key => {
        lyricTest.setScore({synced:true, lines:original.lines, creditLines:[2], timingKey:key});
        return fetchLyrics();
      };
      await lyricTest.version('pending');
    }""")
    page.wait_for_function("!!lyricTest.pendingReviews.pending")
    page.evaluate("""async () => {
      lyricTest.reviewCache.replacement = [];
      await lyricTest.version('replacement');
      lyricTest.pendingReviews.pending([0]);
      await new Promise(requestAnimationFrame);
    }""")
    assert page.evaluate("lyrics.timingKey === 'replacement' && lyrics.lines[0] === lyrics.allLines[0]")
    assert page.locator('#verses > button').count() == 4
    assert page.locator('#verses small').all_text_contents() == ['家里的窗', '自带译文', '微风']
    review.locator('..').click()
    page.evaluate("lyricTest.version('morning')")
    assert page.evaluate("lyricTest.reviews.map(r => r.key)") == ['morning', 'pending']
    print("Opt-in credit review, complete editor, cached masks, source indices and late reviews passed")


def verify_retry(page):
    page.keyboard.press("Escape")
    shortcut = page.locator('#pref-lyrics [data-act=retranslateLyrics]')
    display = page.locator('#pref-lyrics [name=translations]').locator('..')
    display.click()
    shortcut.wait_for(state="hidden")
    display.click()
    shortcut.wait_for()
    page.set_viewport_size({"width": 320, "height": 440})
    assert page.locator('#listenTools [data-act=lyricOptions]').evaluate(
        "el => el.getBoundingClientRect().right <= innerWidth"
    )
    shortcut.click()
    line = page.locator('#deepseekLine')
    feedback = page.locator('#deepseekFeedback')
    assert feedback.evaluate("el => el === document.activeElement && el.maxLength === 500 && !el.form")
    assert line.evaluate("el => Array.from(el.options, opt => opt.value)") == ['', '0', '4']
    assert line.input_value() == ''
    line.select_option(value='4')
    assert '<morning>' in line.evaluate("el => el.selectedOptions[0].textContent")
    assert page.evaluate("""['#modal','#fields','#cueTranslations','#cueDeepseek'].every(sel =>
        $(sel).scrollWidth <= $(sel).clientWidth + 1)""")
    feedback.fill('示' * 501)
    assert len(feedback.input_value()) == 500
    action(page, 'cancel').click()
    action(page, 'retranslate').click()
    assert not feedback.input_value() and not line.input_value()
    line.select_option(value='4')
    feedback.fill('上一版歌词')
    page.evaluate("() => { lyrics.timingKey = 'different'; syncCueSettings(); }")
    assert feedback.is_hidden() and not feedback.input_value() and not line.input_value()
    page.evaluate("() => { lyrics.timingKey = 'morning'; syncCueSettings(); }")
    action(page, 'retranslate').click()
    line.select_option(value='0')
    feedback.fill('上一首歌')
    page.evaluate("""() => {
        const original = track;
        track = {...track, id:99};
        $('[data-deepseek=send]').click();
        track = original;
    }""")
    assert feedback.is_hidden() and not feedback.input_value() and not line.input_value()
    action(page, 'retranslate').click()
    line.select_option(value='0')
    feedback.fill('第一句的 home 指故乡')
    feedback.press("Enter")
    assert not page.evaluate("lyricTest.requests.some(p => p.refresh)")
    page.evaluate("lyricTest.fail = true")
    action(page, 'send').click()
    page.locator('#deepseekStatus.invalid').wait_for()
    assert page.locator('#verses small').all_text_contents() == ['家里的窗', '自带译文', '微风']
    assert line.input_value() == '0' and feedback.input_value().strip() == '第一句的 home 指故乡'
    page.evaluate("lyricTest.fail = false")
    action(page, 'send').click()
    page.wait_for_function("!!lyricTest.finished")
    assert action(page, 'send').is_disabled() and line.is_disabled()
    page.evaluate("lyricTest.finished()")
    page.wait_for_function("$('#deepseekStatus').textContent === '已重新翻译'")
    assert page.locator('#verses small').all_text_contents() == ['故乡的窗', '自带译文', '微风']
    action(page, 'retranslate').click()
    action(page, 'send').click()
    action(page, 'retranslate').wait_for()
    retry = {"id": 1, "key": "morning", "refresh": True, "feedback": ""}
    single = dict(retry, line=0, feedback="第一句的 home 指故乡")
    assert page.evaluate("lyricTest.requests.filter(p => p.refresh)") == [single, single, retry]
    action(page, 'remove').click()
    action(page, 'cancel').click()
    assert page.evaluate("deepseekKeySet && !lyricTest.changes.includes('clear')")
    action(page, 'remove').click()
    action(page, 'clear').click()
    page.locator('#deepseekKey').wait_for()
    assert page.evaluate("!deepseekKeySet && !cfg.deepseekTranslation && !lyricTest.leaked && !lyricTest.submits")
    assert page.evaluate("""![cfg, sessionStorage, localStorage, location.href, document.body.textContent]
        .some(value => JSON.stringify(value).includes('sk-ui-'))""")
    assert page.locator('#verses small').all_text_contents() == ['自带译文']
    print("Narrow feedback editor, stale advice, failed and successful retries, confirmed removal passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True,
                                     args=["--allow-file-access-from-files", "--mute-audio"])
        page = browser.new_page(offline=True, viewport={"width": 1280, "height": 800})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append("Key in console") if "sk-ui-" in msg.text else None)
        try:
            launch(page)
            verify_key(page)
            verify_credit_review(page)
            verify_retry(page)
        finally:
            browser.close()
            assert not errors, errors
