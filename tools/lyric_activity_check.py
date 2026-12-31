"""Exercise the small lyric status transitions in an offline, muted Edge tab."""

import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from lyrics_check import BRIDGE, ROOT, click_tool, fixture, point, sync_playwright

# Seek the browser's real animation timelines. Frame-rate and machine speed
# should not affect the intermediate opacity/position assertions.
PROBE = """() => {
  const hint = () => $('#lyricActivity');
  const old = () => $('.lyricActivityOut');
  function report(el) {
    if (!el) return null;
    const tracks = el.getAnimations();
    const motion = tracks.find(a => a.effect.getKeyframes().some(k => 'opacity' in k));
    if (!motion) return null;
    const snapshot = t => {
      for (const a of tracks) {
        const {delay,duration} = a.effect.getTiming();
        a.currentTime = delay + duration*t;
      }
      return [+getComputedStyle(el).opacity, el.getBoundingClientRect().top];
    };
    const samples = [0, .36, .9].map(snapshot);
    for (const a of tracks) a.currentTime = 0;
    return samples;
  }
  function progress(phase) {
    if (phase) {
      lyrics.analysisKey = 'transition-test';
      showLyricProgress({id:track.id,key:lyrics.analysisKey,phase});
    } else {
      delete lyrics.analysisKey;
      delete lyrics.activity;
      syncLyricActivity();
    }
  }
  window.hintTest = {
    progress,
    sample(phase) {
      progress(phase);
      const current = hint(), previous = old();
      return {enter:report(current), exit:report(previous), hidden:current.hidden,
        message:current.innerText, previous:previous?.innerText,
        unique:$$('#lyricActivity').length===1 && current.getAttribute('role')==='status',
        passive:!previous || (previous.getAttribute('aria-hidden')==='true' &&
          getComputedStyle(previous).pointerEvents==='none' && !previous.closest('#verses'))};
    }
  };
}"""


def transition(page, phase, text, old=None):
    state = page.evaluate("phase => hintTest.sample(phase)", phase)
    assert state["unique"] and state["passive"], state
    assert state["hidden"] == (phase is None), state
    if text:
        assert text in state["message"] and state["enter"], state
        (a, y0), (b, _), (c, y1) = state["enter"]
        assert 0 <= a < b < c and abs(y1 - y0) > .5, state
    if old:
        assert state["previous"] and old in state["previous"] and state["exit"], state
        (a, y0), (b, _), (c, y1) = state["exit"]
        assert a > b > c >= 0 and abs(y1 - y0) > .5, state
    else:
        assert not state["previous"], state
    page.wait_for_function("!$('.lyricActivityOut') && !$('#lyricActivity').getAnimations().length")


def verify(page):
    page.goto((ROOT / "ui/index.html").as_uri())
    page.evaluate(BRIDGE, {"lyrics": fixture(), "initial": point(12, .75), "duration": 288})
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced")
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function("view==='immersive' && !transition && !!$('#verses .at')")
    page.evaluate("document.fonts.ready")
    page.evaluate(PROBE)
    for style in ("classic", "ambient"):
        click_tool(page, "lyricStyle." + style)
        line = page.locator("#verses .at").element_handle()
        top = line.bounding_box()["y"]
        transition(page, "mandarin:42", "普通话歌声 42%")
        assert page.evaluate("""() => {
          for (let i = 43; i <= 75; i++) {
            hintTest.progress('mandarin:' + i);
            if ($('.lyricActivityOut') || $('#lyricActivity').getAnimations().length) return false;
          }
          return $('#lyricActivity').innerText.includes('75%');
        }""")
        transition(page, "words", "匹配逐字时间", "普通话歌声 75%")
        transition(page, None, None, "匹配逐字时间")
        assert line.evaluate("node => node === $('#verses .at')")
        assert abs(line.bounding_box()["y"] - top) < 1
        assert not page.evaluate("lyricTest.seeks.length")

    # Replacing a fading notice rapidly must leave just the latest message.
    assert page.evaluate("""() => {
      for (const phase of ['lines','checking',null,'words',null,'english:5']) {
        hintTest.progress(phase);
        if ($$('.lyricActivityOut').length > 1) return false;
      }
      showLyricProgress({id:track.id+1,key:lyrics.analysisKey,phase:'comparing'});
      showLyricProgress({id:track.id,key:'previous',phase:'comparing'});
      return true;
    }""")
    page.wait_for_function("!$('.lyricActivityOut') && !$('#lyricActivity').getAnimations().length")
    assert page.locator("#lyricActivity").inner_text().endswith("英语歌声 5%…")
    transition(page, None, None, "英语歌声 5%")

    # The fading copy of an actionable notice must not take focus or clicks.
    page.evaluate("""() => {
      lyrics.offerVersions = true;
      lyrics.activity = '已自动应用相近歌词 · 逐行同步';
      syncLyricActivity();
    }""")
    page.wait_for_function("!$('#lyricActivity').getAnimations().length")
    assert page.evaluate("""() => {
      const button = $('#lyricActivity [data-act=changeLyricVersion]');
      button.focus();
      syncLyricActivity();
      if (document.activeElement !== button) return false;
      delete lyrics.offerVersions;
      hintTest.progress(null);
      const copy = $('.lyricActivityOut');
      return copy?.inert && !copy.hasAttribute('role') && !copy.querySelector('[data-act]') &&
        copy.getAttribute('aria-hidden')==='true' && getComputedStyle(copy).pointerEvents==='none';
    }""")
    page.wait_for_function("!$('.lyricActivityOut')")

    for policy in ("motion", "pure", "gpu", "system"):
        page.emulate_media(reduced_motion="reduce" if policy == "system" else "no-preference")
        assert page.evaluate("""policy => {
          cfg.motion = policy !== 'motion' && policy !== 'pure';
          cfg.pureListening = policy === 'pure';
          state.gpuBusy = policy === 'gpu';
          syncTheme();
          syncRenderBudget();
          for (const phase of ['lines','words',null]) {
            hintTest.progress(phase);
            if ($('.lyricActivityOut') || $('#lyricActivity').getAnimations().length) return false;
          }
          return $('#lyricActivity').hidden;
        }""", policy), policy
    print("Lyric status enter, change, progress percentages, exit, re-entry and reduced-motion policies passed")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="otora-lyric-activity-") as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile, channel="msedge", headless=True, offline=True,
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
            viewport={"width": 1280, "height": 800},
        )
        try:
            tab = context.new_page()
            tab.set_default_timeout(5000)
            errors = []
            tab.on("pageerror", lambda error: errors.append(str(error)))
            verify(tab)
            assert not errors, errors
        finally:
            context.close()
