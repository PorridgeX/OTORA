"""Offline 4K regressions for editor drafts, virtual lists and window activity."""

import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from layouts_check import LIBRARY
from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright

sys.path.insert(0, str(ROOT))
from resonance.listening_mode import effective


def setup(tab, *, pure=False):
    tab.goto((ROOT / "ui/index.html").as_uri())
    tab.evaluate(BRIDGE, {"lyrics": fixture(), "initial": 12, "duration": 288})
    tab.evaluate(LIBRARY)
    tab.evaluate("""({quiet,pure}) => {
      const api = pywebview.api, invoke = api.invoke;
      window.test = {id:1, key:'test-synced', saves:[], foreground:true, polls:0, pending:0, peak:0, pages:[],
                     waves:0, normal:null, pure};
      api.invoke = async (op,p) => {
        if (op === 'lyricTiming') { test.saves.push(p); return {data:{}}; }
        if (op === 'wave') test.waves++;
        if (op === 'config' && 'pureListening' in p) {
          if (p.pureListening) test.normal = structuredClone(cfg);
          test.pure = p.pureListening;
          return {data: test.pure ? {...test.normal, ...quiet} : structuredClone(test.normal)};
        }
        if (op === 'tracks' && test.delay) {
          test.pages.push(p);
          test.peak = Math.max(++test.pending, test.peak);
          await new Promise(resolve => setTimeout(resolve, p.offset === test.target ? 1 : 350));
          test.pending--;
        }
        const reply = await invoke(op,p);
        if (op === 'init') {
          Object.assign(reply.data.settings, {pureListening:false, ambientPulse:135, ambientRichness:105,
            adaptiveGpu:true, adaptiveFps:45, artistPhotos:true, tray:false});
          test.normal = structuredClone(reply.data.settings);
          if (test.pure) Object.assign(reply.data.settings, quiet);
        }
        if (op === 'status') {
          test.polls++;
          reply.data = {...reply.data, foreground:test.foreground, hidden:test.hidden,
            track:{...reply.data.track, id:test.id}};
        }
        if (op === 'lyrics') {
          reply.data.timingKey = test.key;
          if (test.pure) reply.data.lines.forEach(row => delete row.words);
        }
        if (op === 'selectedTracks' && test.reordered)
          reply.data = reply.data.map(id => id === 1 ? 2 : id === 2 ? 1 : id);
        return reply;
      };
      return boot();
    }""", {"quiet": effective({"pureListening": True}), "pure": pure})
    tab.wait_for_function("window.otoraReady && canEditLyrics()")


def verify_drafts(tab):
    def reopen(song, key="test-synced"):
        tab.evaluate("""async ([id,key]) => {
          test.id=id; test.key=key;
          applyStatus(await api('status'));
        }""", [song, key])
        tab.wait_for_function("canEditLyrics() && track.id===test.id && lyrics.timingKey===test.key")
        tab.evaluate("actions.editCues()")

    tab.evaluate("actions.editCues()")
    field = tab.locator('.cueRow[data-row="12"] input')
    before = field.input_value()
    field.fill("00:36.630")
    field.press("Enter")
    reopen(2)
    assert field.input_value() == before and not tab.evaluate("test.saves")
    reopen(1, "other-score")
    assert field.input_value() == before
    reopen(2)
    reopen(1)
    assert field.input_value() == "00:36.630", ("lost interrupted draft", field.input_value())
    tab.locator('[data-edit="undo"]').click()
    assert field.input_value() == before
    tab.locator('[data-edit="redo"]').click()
    assert field.input_value() == "00:36.630"
    tab.locator('[data-edit="cancel"]').click()
    tab.evaluate("actions.editCues()")
    assert field.input_value() == before and not tab.evaluate("test.saves")
    # Even a valid, focused field should survive when a song ends mid-edit.
    field.fill("00:36.750")
    reopen(2)
    reopen(1)
    assert field.input_value() == "00:36.750" and not tab.evaluate("test.saves")
    tab.locator('[data-edit="save"]').click()
    tab.wait_for_function("test.saves.length===1")
    assert tab.evaluate("test.saves[0].starts[12]") == 36.75


def library(tab):
    tab.locator('[data-act="library"]:visible').first.click()
    tab.wait_for_function("list?.key==='songs' && list.pages.has(0)")


def verify_selection(tab):
    library(tab)
    tab.locator('#results [data-row="0"] .rowTitle').click(modifiers=["Control"])
    for n in range(1, 10):
        tab.evaluate("n => { list.root.scrollTop=(n*100+10)*list.h; renderRows(); }", n)
        tab.wait_for_function("n=>list.pages.has(n)", arg=n)
    assert not tab.evaluate("list.pages.has(0)")
    tab.locator('#results [data-row="910"] .rowTitle').click(modifiers=["Control"])
    tab.evaluate("test.reordered=true")
    tab.locator('[data-act="batch.appendMany"]').click()
    tab.wait_for_function("layoutOps.some(o => o.op==='changeQueue')")
    ids = tab.evaluate("layoutOps.find(o => o.op==='changeQueue').value")
    assert ids == [1, 911], ("wrong offscreen selection", ids)
    # A range may cross unloaded pages. Snapshot it before subsequent reorders.
    tab.evaluate("test.reordered=false; layoutOps.length=0")
    tab.keyboard.press("Control+a")
    tab.wait_for_function("layoutOps.some(o=>o.op==='selectedTracks')")
    tab.locator('#results [data-row="910"] .rowTitle').click(modifiers=["Control"])
    tab.evaluate("test.reordered=true")
    tab.locator('[data-act="batch.appendMany"]').click()
    tab.wait_for_function("layoutOps.some(o => o.op==='changeQueue')")
    ids = tab.evaluate("layoutOps.find(o => o.op==='changeQueue').value")
    assert ids == [i for i in range(1, 12346) if i != 911]
    # An already-visible row disagrees with the snapshot, even though the
    # count has not changed. Refuse a range rather than acting on new IDs.
    tab.evaluate("layoutOps.length=0; list.root.scrollTop=0; renderRows()")
    tab.locator('#results [data-row="0"] .rowTitle').click(modifiers=["Control"])
    tab.keyboard.press("Control+a")
    tab.wait_for_function("layoutOps.length && !list.selection.items.size")
    assert tab.evaluate("layoutOps.length===1 && layoutOps[0].op==='selectedTracks'")
    assert "重新选择" in tab.locator('#notice').inner_text()


def verify_paging(tab):
    library(tab)
    tab.evaluate("""async () => {
      test.target=2000; test.delay=true;
      for (let n=1; n<=20; n++) {
        list.root.scrollTop=(100*n+10)*list.h;
        renderRows();
        await new Promise(requestAnimationFrame);
      }
    }""")
    tab.wait_for_function("test.pages.some(p=>p.offset===test.target) && !list.loading.size")
    result = tab.evaluate("""() => {
      renderRows(true);
      return {peak:test.peak, pages:test.pages.map(p=>p.offset),
        cheap:test.pages.every(p=>p.pageOnly), cached:list.pages.size,
        present:!!document.querySelector('#results [data-row="2010"]')};
    }""")
    print("Rapid scroll", result)
    assert result["peak"] <= 2 and result["cached"] <= 8 and result["present"]
    assert result["cheap"] and result["pages"].count(2000) == 1


def verify_activity(tab):
    tab.evaluate("""() => {
      toggleLyrics(true);
      lyricTest.set(12,true);
      const sync = syncLines;
      syncLines = t => { test.syncs++; return sync(t); };
    }""")
    tab.wait_for_function("view==='immersive' && !!$('#verses') && state.playing")

    def sample(foreground, hidden=False):
        tab.evaluate("""async ([fg,hidden]) => {
          test.foreground=fg; test.hidden=hidden;
          applyStatus(await api('status'));
          test.syncs=test.polls=0;
        }""", [foreground, hidden])
        tab.wait_for_timeout(1500)
        return tab.evaluate("[test.syncs,test.polls]")

    active, background, hidden = sample(True), sample(False), sample(False, True)
    print("4K callbacks and status polls in 1.5s", active, background, hidden)
    assert 0 < background[0] <= 95 and 0 < background[1] <= 12 and hidden[0] == 0
    tab.evaluate("test.hidden=false; test.foreground=true; onVisibility(false)")
    tab.wait_for_function("activityLevel==='active' && test.syncs>0 && !renderInterval")


def verify_pure_mode(tab):
    # Enter on a live score, switch tracks and restore fixture preferences.
    # Use the same preference overlay as a native session.
    tab.evaluate("""() => {
      cfg.spectrum=true;
      toggleLyrics(true);
      lyricTest.set(12,true);
    }""")
    tab.wait_for_function("view==='immersive' && !!$('#verses .at')")
    tab.evaluate("preferences()")
    switch = tab.locator('#pref-general label:has([name=pureListening])')
    switch.click()
    tab.wait_for_function("cfg.pureListening && $('#pref-general [name=pureListening]')?.checked")
    assert not tab.locator('#pref-general [name=tray]').is_disabled()
    assert "纯净" in tab.locator('#pref-general').inner_text()
    assert tab.evaluate("""() => {
      const controls = $$('#form [name]').filter(e => cfg.pureLocked.includes(e.name));
      return controls.length >= 10 && controls.every(e => e.disabled) && !cfg.motion &&
        !cfg.spectrum && !cfg.translations && !cfg.ambientPulse && cfg.progressStyle==='line';
    }""")
    tab.locator('#tab-visual').click()
    assert tab.locator('#pref-visual #ambientRichness').is_disabled()
    assert tab.locator('#pref-visual #ambientPulse').is_disabled()
    assert "当前设置无法修改" in tab.locator('#pref-visual #pulseHelp').inner_text()
    assert not tab.locator('#pref-visual [name=theme]').is_disabled()
    assert tab.locator('#pref-visual [name=progressStyle][value=line]').is_checked()
    tab.keyboard.press('Escape')
    tab.evaluate("""async () => {
      test.waves=test.paints=test.syncs=0;
      const sync=syncLines, paint=audioPaint;
      syncLines = (...args) => { test.syncs++; return sync(...args); };
      audioPaint = (...args) => { test.paints++; return paint(...args); };
      test.id=2;
      applyStatus(await api('status'));
    }""")
    tab.wait_for_function("track.id===2 && !!$('#verses .at') && cfg.pureListening")
    assert not tab.locator('#verses .word').count()
    tab.evaluate("test.syncs=0")
    tab.wait_for_timeout(1500)
    checks = tab.evaluate("""() => ({motions:test.paints, waveReads:test.waves, lyricTicks:test.syncs,
        line:linePhase, activeLight:!!visual.light, trails:!!(scrubTrail||hoverTrail)})""")
    print("Pure listening for 1.5s", checks)
    assert checks['motions'] == checks['waveReads'] == 0 and 0 < checks['lyricTicks'] <= 17
    assert checks['line'] == 1 and not checks['activeLight'] and not checks['trails']
    tab.evaluate("preferences()")
    switch.click()
    tab.wait_for_function("!cfg.pureListening && test.waves>0 && test.paints>0")
    assert tab.evaluate("""() => cfg.motion && cfg.translations && cfg.spectrum && cfg.progressStyle==='wave' &&
        cfg.ambientPulse===135 && cfg.ambientRichness===105 && cfg.adaptiveFps===45 &&
        !$('#pref-general [name=adaptiveGpu]').disabled && !$('#pref-visual #ambientPulse').disabled""")


def verify_start_pure(tab):
    assert tab.evaluate("cfg.pureListening && !test.waves && linePhase===1")
    tab.evaluate("lyricTest.set(14,true)")
    tab.wait_for_function("!!progressTimer")
    tab.evaluate("lyricTest.set(15,false)")
    tab.wait_for_function("!progressTimer && !frameRequest")
    tab.wait_for_timeout(250)
    assert tab.evaluate("!progressTimer && !frameRequest && !test.waves")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="otora-state-") as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            profile, channel="msedge", headless=True, offline=True,
            viewport={"width": 3840, "height": 2160},
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        failures = []
        try:
            for check in (verify_drafts, verify_selection, verify_paging, verify_activity,
                          verify_pure_mode, verify_start_pure):
                page = browser.new_page()
                page.set_default_timeout(5000)
                page.on("pageerror", lambda err: failures.append(str(err)))
                try:
                    setup(page, pure=check is verify_start_pure)
                    check(page)
                except AssertionError as error:
                    failures.append((check.__name__, str(error)))
                finally:
                    page.close()
        finally:
            browser.close()
        assert not failures, failures
        print("Offline 4K state regressions passed")
