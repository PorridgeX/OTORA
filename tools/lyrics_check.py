"""Run python tools/lyrics_check.py with Playwright and Edge installed.

Exercise the real offline UI with an in-memory clock, original test text and a
temporary browser profile. No native app, audio stream or user library is opened.
"""

import sys
import tempfile
from itertools import pairwise
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.append(str(Path(sys.base_prefix) / "Lib" / "site-packages"))

from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ROWS = 96
INTERVAL = 3
OFFSET = 0.125
START = 0.25


def fixture():
    lines = []
    for i in range(ROWS):
        start = i * INTERVAL + START
        bits = (
            ["纸", "桥", "微", "光"] if i % 2 == 0 else ["Blue ", "ink ", "& ", "mist"]
        )
        words = [
            {"text": bit, "start": start + j / 2, "end": start + (j + 1) / 2}
            for j, bit in enumerate(bits)
        ]
        text = "".join(bits)
        if i % 5 == 0:
            text = f"第{i + 1}段，折起地图，沿着午后的水线寻找一座小小的纸桥。"
            words = []
        translations = [f"Paper bridge {i + 1}"] if i % 3 != 1 else []
        if i % 12 == 0:
            translations.append(f"紙の地図 · {i + 1}")
        lines.append(
            {
                "text": text,
                "words": words,
                "start": start,
                "end": start + 2.75,
                "translations": translations,
            }
        )
    return {
        "lines": lines,
        "marks": [],
        "offset": OFFSET,
        "source": "test.ttml",
        "synced": True,
        "sourceSynced": True,
        "timingKey": "test-synced",
    }


# The bridge only owns test inputs. All rendering, scrolling, timing and
# pointer/click handlers come directly from ui/index.html and its scripts.
BRIDGE = """data => {
  const track = {id:1, title:'纸桥', artist:'歌词演示', album:'离线测试', duration:data.duration,
                 format:'FLAC', sampleRate:48000, bitDepth:24, lossless:true, channels:2};
  const settings = {volume:0, theme:'dark', accent:'#ffe334', motion:true, coverAccent:false,
                    translations:true, lyricCountIn:true, font:'auto', lyricSize:29, spectrum:false, repeat:'off'};
  let base = data.initial, since = performance.now(), playing = false, fullscreen = false;
  const status = () => ({
    track, playing, fullscreen, position:base+(playing ? (performance.now()-since)/1000 : 0),
    duration:track.duration, count:1, index:0, loading:false, loop:null, error:'',
    scan:{busy:false,serial:0}, peak:0, spectrum:Array(64).fill(0)
  });
  const jump = (seconds, live=false) => {
    base=seconds;
    since=performance.now();
    playing=live;
    return status();
  };
  const test = window.lyricTest = {
    seeks:[], notes:[], lyricReads:0,
    setScore(score) { data.lyrics = structuredClone(score); },
    set(seconds, live=false) { applyStatus(jump(seconds,live)); },
    inspect() {
      const el = document.querySelector('#verses');
      const active = el.querySelectorAll(':scope > button.at');
      const line = active[0], r = el.getBoundingClientRect(), b = line?.getBoundingClientRect();
      const css = line && getComputedStyle(line);
      // Measure against the classic reading area, independent of the larger
      // scrolling surface behind the glass in immersive mode.
      const body = document.querySelector('#screen').getBoundingClientRect();
      const head = document.querySelector('#lyricToolZone').getBoundingClientRect().height;
      // Both scrollers anchor the active row against the full reading area.
      const readingTop = body.top + head, readingHeight = body.height;
      const padding = innerHeight < 540 ? 7 : Math.min(26, Math.max(10, body.height * .021));
      const words = line ? [...line.querySelectorAll('span.word')] : [];
      return {index:line?.dataset.act ? Number(line.dataset.act.split('.')[1]) : -1, active:active.length,
              center:b ? (b.y + b.height/2 - r.y) / r.height : null,
              scroll:el.scrollTop, height:r.height, top:b?.y, size:css && parseFloat(css.fontSize),
              screenY:b ? b.y + b.height/2 : null, baseline:readingTop + .48 * readingHeight,
              pitch:css && parseFloat(css.fontSize) * 1.44 + 2 * padding,
              textTop:line?.querySelector('.original')?.getBoundingClientRect().top,
              fadeEnd:readingTop + .15 * readingHeight,
              block:line?.offsetHeight,
              progress:words.map(w => parseFloat(getComputedStyle(w).getPropertyValue('--word')) || 0)};
    }
  };
  window.pywebview = {api:{invoke:async (op, p) => {
    switch(op) {
      case 'init': return {data:{settings, state:status(),
          summary:{stats:{tracks:1},scenes:[],playlists:[],folders:[]}}};
      case 'status': return {data:status()};
      case 'window':
        fullscreen = p.action === 'fullscreen' && !fullscreen;
        return {data:{fullscreen, maximized:false}};
      case 'config': return {data:Object.assign(settings,p)};
      case 'lyrics':
        test.lyricReads++;
        if (p.select) test.selected = p.id;
        return {data:structuredClone(data.lyrics)};
      case 'note':
        test.notes.push(p);
        data.lyrics.offset = p.offset;
        return {data:p};
      case 'wave': {
        const samples = Array(640).fill(.5);
        return {data:p?.withTempo ? {samples, bpm:test.bpm ?? null} : samples};
      }
      case 'covers': return {data:{1:null}};
      case 'discover': case 'tracks': return {data:{items:[track],total:1,duration:track.duration}};
      case 'control':
        if(p.action==='seek') {
          test.seeks.push(p.value);
          return {data:jump(p.value)};
        }
    }
    throw Error('Unexpected bridge call: ' + op);
  }}};
}"""


def point(row, delta=0):
    return row * INTERVAL + START - OFFSET + delta


def anchored(page, index):
    """Anchor the line at the reading position, clear of the top fade."""
    page.evaluate("lyricTest.anchor=null")
    try:
        page.wait_for_function(
            """i => {
          const s=lyricTest.inspect(), now=performance.now(), a=lyricTest.anchor;
          const lift = s.baseline - s.screenY;
          const room = s.textTop - s.fadeEnd;
          if(s.active!==1 || s.index!==i || !Number.isFinite(s.pitch) ||
             room < -2 || lift > 1.4 * s.pitch + 2 || (room > 2 && lift < 1.4 * s.pitch - 2) ||
             s.center * s.height < s.block / 2 - 2) {
            lyricTest.anchor=null;
            return false;
          }
          if(!a || Math.abs(a.y-s.top)>.4 || Math.abs(a.scroll-s.scroll)>.4)
            lyricTest.anchor={y:s.top,scroll:s.scroll,t:now};
          return now-lyricTest.anchor.t>=200;
        }""",
            arg=index,
            timeout=3200,
        )
    except BrowserTimeout as exc:
        raise AssertionError(
            f"Line {index} did not settle at its reading position: {page.evaluate('lyricTest.inspect()')}"
        ) from exc
    return page.evaluate("lyricTest.inspect()")


def expect_words(page, index, delta):
    expected = [min(100, max(0, (delta - j / 2) * 200)) for j in range(4)]
    try:
        page.wait_for_function(
            """([i, expected]) => {
          const s=lyricTest.inspect();
          return s.index===i && s.active===1 && s.progress.length===4 &&
                 expected.every((v,k)=>Math.abs(v-s.progress[k])<2);
        }""",
            arg=[index, expected],
            timeout=1200,
        )
    except BrowserTimeout as exc:
        raise AssertionError(
            f"Line {index} expected {expected}, got {page.evaluate('lyricTest.inspect()')}"
        ) from exc


def verify_word_rests(page):
    # Reuse the mixed score. The estimate ends at 4.8, the explicit sustained
    # word at 16. Both stay highlighted through the rest, even past row.end.
    page.evaluate("""() => {
      const [estimate, plain, native] = lyrics.lines;
      lyrics = {...lyrics, offset:.25, lines:[
        {...estimate, end:12}, native, {...plain, start:24, end:30}
      ]};
      writeLines();
    }""")
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        for cue, index, progress in (
            (4.81, 0, [100] * 4),
            (11.999, 0, [100] * 4),
            (12, 1, [0, 0]),
            (14.5, 1, [100, 50]),
            (16, 1, [100, 100]),
            (23.999, 1, [100, 100]),
            (24, 2, []),
            (20, 1, [100, 100]),
            (3.55, 0, [100, 100, 100, 50]),
        ):
            position = cue - .25
            page.evaluate("t => lyricTest.set(t)", position)
            page.wait_for_function("t => prevTime === t", arg=position)
            result = page.evaluate("lyricTest.inspect()")
            assert (result["active"], result["index"], result["progress"]) == (1, index, progress), (
                style, cue, result
            )
            assert page.locator("#verses .at .word.done").count() == progress.count(100)
            assert page.locator("#verses .at .word.lit").count() == progress.count(50)
    print("Estimated and native words held through rests, offsets and reverse seeks in both skins", flush=True)


def verify_sustained_punctuation(page):
    # An ellipsis sharing one cue can be twice as wide as the sung Han glyph.
    # Measure the painted box as well as the numerical clock.
    page.evaluate("""() => {
      lyricTest.set(2.5);
      lyrics = {synced:true,offset:0,lines:[
        {start:0,end:8,text:'微光……',words:[],translations:[],estimatedWords:[
          {text:'微',start:0,end:.5},{text:'光……',start:.5,end:4.5}
        ]},
        {start:8,end:14,text:'mist…',translations:[],words:[{text:'mist…',start:8,end:12}]}
      ]};
      writeLines();
    }""")
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        colors = []
        for t, progress in ((2.5, 50), (4.3, 95), (6, 100), (2.5, 50)):
            page.evaluate("t => lyricTest.set(t)", t)
            page.wait_for_function("t => prevTime === t", arg=t)
            assert page.evaluate("lyricTest.inspect().progress") == [100, progress]
            glyph = page.locator("#verses .at .word").last
            assert glyph.evaluate("""el => {
              const r = new Range();
              r.setStart(el.firstChild, 0);
              r.setEnd(el.firstChild, 1);
              return el.parentElement.textContent === '光……' &&
                Math.abs(el.getBoundingClientRect().width - r.getBoundingClientRect().width) < 1;
            }""")
            colors.append(page.locator("#verses .at .wordTail").evaluate("el => getComputedStyle(el).color"))
        assert len(set(colors)) == 3 and colors[0] == colors[-1]
        assert page.locator("#verses .word").last.text_content() == "mist…"
    print("Held syllables filled over the full cue without counting punctuation width", flush=True)


def verify_count_in(page):
    # A sustained note leaves only two seconds of silence before the second
    # cue. The next gap is exactly four seconds, measured from the final word.
    page.evaluate("""() => {
      lyricTest.set(3.25);
      lyrics = {synced:true, timingKey:'beats', offset:.25, lines:[
        [6,12,'纸桥'], [14,18,'微光'], [22,27,'弦声'], [30,33,'渐远']
      ].map(([start, end, text]) => ({
        start, end:start+8, text, translations:[], words:[
          {text:text[0],start,end:start+1}, {text:text[1],start:start+1,end}
        ]
      }))};
      writeLines();
    }""")
    cues = page.locator("#verses > button.countIn")
    active = page.locator("#verses > button.at")
    assert not cues.count()
    # Even a late tempo result must not move a visible line in a single
    # frame. A later interlude should not take any space until it nears.
    assert page.evaluate("""async () => {
      const row = $('#verses [data-act="line.0"]'), top = row.getBoundingClientRect().top;
      lyricTest.bpm = 120;
      await loadTrackWave(track.id);
      return scrollingRows.has(row) && Math.abs(row.getBoundingClientRect().top - top) < 2 &&
        getComputedStyle($('#verses .countIn span')).opacity === '0';
    }""")
    page.wait_for_function("!scrollingRows.size")
    assert cues.count() == 1
    assert cues.evaluate_all("""rows => rows.every(el => el.inert &&
        !el.hasAttribute('data-act') && el.querySelectorAll('i').length === 4)""")
    assert page.locator('#verses > button[data-act]').evaluate_all(
        "rows => rows.map(el => el.dataset.act)"
    ) == [f"line.{i}" for i in range(4)]

    def check(cue, expected):
        position = cue - .25
        page.evaluate("t => lyricTest.set(t)", position)
        page.wait_for_function("t => prevTime === t", arg=position)
        assert active.count() == 1
        if isinstance(expected, int):
            assert active.evaluate("el => el.classList.contains('countIn')")
            lit = active.locator("i").evaluate_all("dots => dots.map(el => el.classList.contains('beatLit'))")
            assert lit == [i < expected for i in range(4)], (cue, lit)
        else:
            assert active.get_attribute("data-act") == expected, cue

    for cue, expected in (
        (3.95, 0), (4, 1), (4.5, 2), (5, 3), (5.5, 4), (6, "line.0"),
        (11.5, "line.0"), (13.95, "line.0"), (14, "line.1"), (19.3, "line.1"),
    ):
        check(cue, expected)
    page.wait_for_function("!scrollingRows.size")
    assert cues.count() == 1
    assert page.evaluate("""async () => {
      const row = $('#verses [data-act="line.2"]'), start = row.getBoundingClientRect().top;
      const playing = $('#verses .at'), held = playing.getBoundingClientRect().top;
      lyricTest.set(19.15);
      syncLines(19.15);
      const motion = scrollingRows.get(row);
      if (!motion || Math.abs(row.getBoundingClientRect().top - start) >= 2) return false;
      const dots = row.previousElementSibling.firstElementChild;
      const fade = dots.getAnimations()[0];
      if (!fade) return false;
      motion.currentTime = fade.currentTime = 160;
      const mid = row.getBoundingClientRect().top, opacity = Number(getComputedStyle(dots).opacity);
      await motion.finished;
      return start < mid && mid < row.getBoundingClientRect().top && opacity > 0 && opacity < 1 &&
        Math.abs(playing.getBoundingClientRect().top - held) < 2;
    }""")
    assert cues.count() == 2
    for cue, expected in (
        (19.95, "line.1"),
        (20, 1), (21.9, 4), (22, "line.2"), (29.95, "line.2"), (30, "line.3"),
        (20.6, 2),
    ):
        check(cue, expected)

    # A paused countdown must survive a skin change without restarting.
    row = active.element_handle()
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        assert row.evaluate("""el => el === $('#verses > button.at') &&
            el.querySelectorAll('i.beatLit').length === 2 && [...el.querySelectorAll('i')].every(dot => {
              const r = dot.getBoundingClientRect();
              const style = getComputedStyle(dot), ink = getComputedStyle(el).color;
              return r.width > 0 && r.height > 0 && r.top > 0 && r.bottom < innerHeight &&
                style.color === ink && style.backgroundImage.includes('radial-gradient') &&
                style.backgroundColor === 'rgba(0, 0, 0, 0)';
            })""")
        # At hand-off the previous core stays lit right through the last
        # frame of its glow, without a shadow/scale change or a dark fill.
        page.wait_for_function("""getComputedStyle($('#verses .at .beatPulse'), '::before').opacity === '1'""")
        assert row.evaluate("""async el => {
          const dot = el.querySelector('.beatPulse');
          lyricTest.set(20.95);
          syncLines(20.95);
          let glow = 1;
          const until = performance.now() + 400;
          do {
            await new Promise(requestAnimationFrame);
            const core = getComputedStyle(dot);
            const next = Number(getComputedStyle(dot, '::before').opacity);
            if (next > glow || core.opacity !== '1' || core.boxShadow !== 'none' ||
                core.transform !== 'none' || !dot.isConnected) return false;
            glow = next;
          } while (performance.now() < until);
          return glow === 0;
        }""")
        check(20.6, 2)

    # Recalculating a different gap mid-pulse must not replace the current
    # dots. Removing and restoring the intro also changes the active index.
    assert row.evaluate("""el => {
      const dot = el.querySelector('.beatLit');
      for (const offset of [4.01, .25]) {
        lyrics.offset = offset;
        lyricTest.set(20.6 - offset);
        refreshCountIns();
        if ($('#verses .at') !== el || el.querySelector('.beatLit') !== dot ||
            getComputedStyle(dot).opacity !== '1') return false;
      }
      return true;
    }""")
    click_tool(page, "lyricOptions")
    glow = page.locator("#lyricGlow")
    pulse = active.locator("i.beatPulse")
    glow.fill("0")
    page.wait_for_function("getComputedStyle($('#verses .at .beatPulse'), '::before').opacity === '0'")
    assert pulse.evaluate("dot => getComputedStyle(dot).opacity === '1'")
    glow.fill("200")
    page.wait_for_function("getComputedStyle($('#verses .at .beatPulse'), '::before').opacity === '1'")
    bright = pulse.evaluate("dot => getComputedStyle(dot, '::before').backgroundImage")
    glow.fill("100")
    assert pulse.evaluate("dot => getComputedStyle(dot, '::before').backgroundImage") != bright
    switch = page.locator('label:has([name="lyricCountIn"])')
    switch.click()
    assert not cues.count() and active.get_attribute("data-act") == "line.1"
    switch.click()
    assert cues.count() == 2 and active.locator("i.beatLit").count() == 2
    page.locator('#modal [data-act="cancel"]').click()

    # At 60 BPM a four-second gap is too short. A late word overlay reveals
    # six seconds of silence and must preserve the ongoing calibration.
    page.evaluate("setLyricTempo(60)")
    assert cues.count() == 1 and active.get_attribute("data-act") == "line.1"
    page.evaluate("""() => {
      lyrics = {...lyrics, cached:false, lines:lyrics.lines.map((line, i) =>
        i === 1 ? {...line, words:[]} : line)};
      writeLines();
    }""")
    click_tool(page, "alignLyrics")
    page.locator('[data-act="pickCue"]').click()
    page.locator("#verses.calibrating").wait_for()
    assert page.evaluate("""() => {
      const original = $('#verses [data-act="line.2"]');
      const lines = lyrics.lines.map((line, i) => i === 1 ? {...line, estimatedWords:[
        {text:'微',start:14,end:15}, {text:'光',start:15,end:16}
      ]} : line);
      return applyWordOverlay({...lyrics, lines}) &&
          original === $('#verses.calibrating [data-act="line.2"]');
    }""")
    assert cues.count() == 2
    check(20.6, 3)

    # The synthetic row must never be a calibration target. Clicking a real
    # cue still uses the original timestamp, both for alignment and for seeks.
    before = page.evaluate("[lyricTest.notes.length, lyricTest.seeks.length]")
    dot = active.locator("i").first.bounding_box()
    page.mouse.click(dot["x"] + dot["width"] / 2, dot["y"] + dot["height"] / 2)
    assert page.evaluate("[lyricTest.notes.length, lyricTest.seeks.length]") == before
    page.locator('#verses [data-act="line.2"]').click()
    page.wait_for_function("!browsingLyrics && lyricTest.notes.at(-1)?.offset === 1.65")
    assert active.get_attribute("data-act") == "line.2"
    page.locator('#verses [data-act="line.1"]').click()
    page.wait_for_function("!pendingCommand && lyricTest.seeks.at(-1) === 12.35")
    # A correction can shorten the intro beyond the four-beat boundary
    # without affecting any later gap or requiring a lyrics reload.
    page.evaluate("setLyricOffset(2.01)")
    assert not cues.count()
    page.evaluate("setLyricOffset(2)")
    assert cues.count() == 1
    page.evaluate("setLyricOffset(1.65)")
    page.evaluate("setLyricTempo(null)")
    assert not cues.count() and active.get_attribute("data-act") == "line.1"
    print("Four-beat intro and rest cues, holds, reverse seeks, skins, toggle and calibration passed", flush=True)


def verify_word_underline(page, style):
    # The glyph rises, but the adjacent segments must share a stationary baseline.
    assert page.evaluate("""style => {
      const lit = $('#verses .at .word.lit');
      const current = lit.parentElement, previous = current.previousElementSibling;
      const line = el => getComputedStyle(el, '::after');
      if (style === 'ambient') return line(current).content === 'none';
      const a = previous.getBoundingClientRect(), b = current.getBoundingClientRect();
      return line(current).content !== 'none' && line(current).opacity === line(previous).opacity &&
        lit.getBoundingClientRect().top < b.top && Math.abs(a.bottom - b.bottom) < .1 &&
        Math.abs(a.right - b.left) < .1 && [current, previous].every(el =>
          getComputedStyle(el).transform === 'none' && getComputedStyle(el).filter === 'none');
    }""", style)


def hover_tools(page, fraction=.5):
    y = page.locator("#listenTools").evaluate("""el => {
      const r = el.getBoundingClientRect();
      return r.top + r.height / 2;
    }""")
    page.mouse.move(page.viewport_size["width"] * fraction, y)


def click_tool(page, action):
    hover_tools(page)
    button = page.locator(f'#listenTools [data-act="{action}"]')
    button.click()
    if action.startswith("lyricStyle."):
        page.wait_for_function("!skinChange && !chromeMotion")
    return button


def verify_sleeve_title(page):
    viewport = page.viewport_size
    for size, title in [(viewport, "纸桥微光照进水面【午后限定演出版】"),
                        ({"width": 480, "height": 420}, "纸桥微光照进水面")]:
        page.set_viewport_size(size)
        assert page.locator("#sleeve h1").evaluate("""(h, medium) => {
          const box = selector => document.querySelector(selector).getBoundingClientRect();
          const original = h.innerHTML, start = box('#sleeve .seat').top;
          const lines = () => Math.round(h.clientHeight / parseFloat(getComputedStyle(h).lineHeight));
          try {
            if (lines() !== 1) return false;
            h.innerHTML = sleeveTitle(medium);
            if (h.textContent !== medium) return false;
            if (lines() !== 2 || h.scrollHeight > h.clientHeight + 1) return false;
            h.textContent = 'PaperBridge'.repeat(12);
            return lines() === 2 && h.scrollWidth <= h.clientWidth + 1 &&
              start === box('#sleeve .seat').top && start > box('.lyricModes').bottom &&
              h.getBoundingClientRect().bottom < box('#sleeve p').top &&
              box('#sleeve p').bottom < box('#deck').top;
          } finally {
            h.innerHTML = original;
          }
        }""", title), (size, title)
    page.set_viewport_size(viewport)


def verify_reading_position(page):
    """Compare the physical centre of the same cue across both layouts."""
    original = page.viewport_size
    for width, height in [(1260, 770), (720, 520)]:
        page.set_viewport_size({"width": width, "height": height})
        positions = {}
        for style in ("classic", "ambient"):
            click_tool(page, f"lyricStyle.{style}")
            # A short line and the two ends of the document exercise both
            # the ordinary position and the scroll padding for wrapped cues.
            for i in (13, 0, ROWS - 1):
                page.evaluate("t => lyricTest.set(t)", point(i, .25))
                row = anchored(page, i)
                if i == 13:
                    print(f"{width}x{height} {style} cue centre: {row['screenY']:.1f}px", flush=True)
                if style == "classic":
                    positions[i] = row
                    continue
                classic = positions[i]
                if i == 13 or min(row["textTop"], classic["textTop"]) > row["fadeEnd"] + 2:
                    assert abs(row["screenY"] - classic["screenY"]) <= 2, (classic, row)
                else:
                    # Different wrapping can force tall blocks lower.
                    assert row["textTop"] >= row["fadeEnd"] - 2, row
    page.set_viewport_size(original)
    page.evaluate("t => lyricTest.set(t)", point(12, .75))
    anchored(page, 12)


def verify_appearance(page, style, row):
    click_tool(page, "lyricOptions")
    lyrics_tab = page.locator('[data-pref-tab="lyrics"]')
    visual_tab = page.get_by_role("tab", name="外观设置", exact=True)
    assert lyrics_tab.get_attribute("aria-selected") == "true"
    # Cue 13 is in English, while its neighbours are in Chinese.
    weight = page.locator("#lyricWeightEn")
    blur = page.locator("#lyricBlur")
    glow = page.locator("#lyricGlow")
    pulse = page.locator("#ambientPulse")
    ink = page.locator("#pref-visual [name=lyricInk]")
    assert pulse.is_hidden() and ink.is_hidden()
    visual_tab.click()
    assert glow.is_hidden() and page.locator("#pref-visual #lyricBrightness").is_visible()
    original_ink = ink.input_value()
    ink.select_option("black")
    assert page.evaluate("listening.classList.contains('darkInk')")
    ink.select_option("white")
    assert not page.evaluate("listening.classList.contains('darkInk')")
    ink.select_option(original_ink)
    assert pulse.evaluate("el => [el.min, el.max, el.step, el.value]") == ["0", "200", "5", "125"]
    pulse.press("End")
    assert page.locator('[for="ambientPulse"]').inner_text() == "200%"
    pulse.press("Home")
    assert pulse.get_attribute("aria-valuetext") == "0%"
    assert page.evaluate("cfg.ambientPulse === 0")
    lyrics_tab.click()
    assert glow.evaluate("el => [el.min, el.max, el.step, el.value]") == ["0", "200", "5", "100"]
    lit = page.locator("#verses .at .word.lit")
    normal = lit.evaluate("el => getComputedStyle(el).filter")
    assert "drop-shadow(" in normal, (style, normal)
    glow.fill("0")
    page.wait_for_function("getComputedStyle($('#verses .at .word.lit')).filter==='none'")
    # Cue 15 has only a line time, even in this word-timed fixture.
    page.evaluate("t => lyricTest.set(t)", point(15, .75))
    page.wait_for_function("""() => {
      const line = $('#verses .at[data-act="line.15"] .original');
      return line && !line.querySelector('.word') && getComputedStyle(line).textShadow==='none';
    }""")
    glow.fill("200")
    page.wait_for_function("getComputedStyle($('#verses .at .original')).textShadow!=='none'")
    page.evaluate("t => lyricTest.set(t)", point(13, .75))
    expect_words(page, 13, .75)
    page.wait_for_function("""normal => {
      const filter = getComputedStyle($('#verses .at .word.lit')).filter;
      return filter.includes('drop-shadow(') && filter !== normal;
    }""", arg=normal)
    assert page.locator('[for="lyricGlow"]').inner_text() == "200%"
    default = "790" if style == "classic" else "740"
    assert weight.input_value() == default
    weight.fill("420")
    assert page.evaluate("getComputedStyle($('#verses .at')).fontWeight") == "420"
    blur.fill("0")
    page.wait_for_function("""() => {
      const far = getComputedStyle($('#verses').children[16]);
      return far.filter==='none' && far.textShadow==='none';
    }""")
    blur.fill("200")
    page.wait_for_function("""() =>
      parseFloat(getComputedStyle($('#verses').children[16]).filter.slice(5)) > 6 &&
      getComputedStyle($('#verses .at')).filter==='none'""")
    assert page.locator('[for="lyricBlur"]').inner_text() == "200%"
    page.locator('#modal [data-act="cancel"]').click()
    click_tool(page, "lyricOptions")
    assert weight.input_value() == "420" and blur.input_value() == "200"
    assert pulse.input_value() == "0"
    assert glow.input_value() == "200"
    page.locator("#resetAppearance").click()
    assert weight.input_value() == default and blur.input_value() == "100"
    assert glow.input_value() == "100" and page.evaluate("cfg.lyricGlow===100")
    assert page.evaluate("cfg.ambientPulse===0")
    visual_tab.click()
    page.locator("#resetPulse").click()
    assert pulse.input_value() == "125" and page.evaluate("cfg.ambientPulse===125")
    page.wait_for_function("normal => getComputedStyle($('#verses .at .word.lit')).filter===normal", arg=normal)
    assert page.evaluate("""cfg.lyricWeight===null && cfg.lyricWeightEn===null &&
                         cfg.lyricWeightJa===null && cfg.lyricSize===29 && cfg.lyricBlur===100""")
    page.locator('#modal [data-act="cancel"]').click()
    assert abs(anchored(page, 13)["screenY"] - row["screenY"]) < 2


def check_manual_scroll(page):
    page.wait_for_function("browsingLyrics && !!document.querySelector('#verses.browsing')", timeout=1000)
    page.wait_for_function("""() => [...$('#verses').children].every(el =>
        getComputedStyle(el).filter==='none' && getComputedStyle(el).textShadow==='none')""", timeout=1000)
    assert not page.locator('[data-act="followLine"]').count()
    assert not page.get_by_text("回到当前歌词", exact=True).count()
    assert page.locator("#lyricCue").is_hidden() and not page.locator("#verses.calibrating").count()


def resume_with_escape(page, index):
    page.keyboard.press("Escape")
    page.wait_for_function("view==='immersive' && !browsingLyrics", timeout=1000)
    anchored(page, index)


def verify_calibration(page):
    cue = page.locator("#lyricCue")
    calibrating = page.locator("#verses.calibrating")
    line = page.locator('[data-act="line.47"]')

    def drag_to_46():
        # Drag by the actual distance between two rows, including wrapped text.
        target = page.locator('[data-act="line.46"]').bounding_box()
        box = page.locator("#verses").bounding_box()
        anchor = page.evaluate("lyricTest.inspect().center")
        x = target["x"] + 40
        page.mouse.move(x, target["y"] + target["height"] / 2)
        page.mouse.down()
        page.mouse.move(x, box["y"] + box["height"] * anchor, steps=10)
        page.mouse.up()

    # The same gesture outside calibration only previews lyrics, then follows again.
    before = page.evaluate("lyricTest.inspect().center")
    drag_to_46()
    released = page.evaluate("performance.now()")
    check_manual_scroll(page)
    assert abs(page.evaluate("lyricTest.inspect().center") - before) > .1
    page.wait_for_function("!browsingLyrics && !document.querySelector('#verses.browsing')", timeout=5000)
    assert 3550 <= page.evaluate("performance.now()") - released <= 5100
    anchored(page, 44)
    assert page.evaluate("lyricTest.notes.length===0 && lyricTest.seeks.length===2")

    click_tool(page, "alignLyrics")
    page.locator('[data-act="pickCue"]').click()
    cue.wait_for(state="visible")
    drag_to_46()
    assert not page.locator('[data-act="syncPicked"]').count()
    position = page.evaluate("lyricTest.inspect().scroll")
    page.evaluate("t=>lyricTest.set(t, true)", point(44, 1.5))
    # Longer than both the normal follow timeout and the idle UI timeout.
    page.wait_for_timeout(4050)
    assert page.evaluate("lyricTest.inspect().scroll") == position
    assert calibrating.is_visible() and not page.evaluate("document.body.classList.contains('lyricsIdle')")
    assert page.evaluate("lyricTest.notes.length===0 && lyricTest.seeks.length===2")
    # Clicking an off-centre row must use its timestamp, not the central line.
    start = 47 * INTERVAL + START
    page.evaluate("t=>lyricTest.set(t)", start - 1.357)
    line.click()
    anchored(page, 47)
    assert page.evaluate("lyricTest.notes") == [{"id": 1, "offset": 1.357}]
    assert page.evaluate("currentTime()") == start - 1.357
    assert cue.is_hidden() and not calibrating.count()
    click_tool(page, "alignLyrics")
    page.locator('[data-act="later"]').click()
    assert page.locator("#offset").inner_text() == "提前 1.457 秒"
    assert page.evaluate("lyricTest.notes.length") == 2
    assert page.evaluate("lyricTest.notes.at(-1)") == {"id": 1, "offset": 1.457}
    page.locator('[data-act="pickCue"]').click()
    click_tool(page, "lyricStyle.classic")
    assert calibrating.is_visible()
    page.evaluate("t=>lyricTest.set(t)", start + .243)
    line.click()
    assert page.evaluate("lyricTest.notes.at(-1)") == {"id": 1, "offset": -.243}
    page.evaluate("fetchLyrics()")
    assert page.evaluate("lyrics.offset") == -.243
    anchored(page, 47)
    click_tool(page, "alignLyrics")
    page.locator('[data-act="resetOffset"]').click()
    assert page.evaluate("lyricTest.notes.at(-1)") == {"id": 1, "offset": 0}
    page.locator('[data-act="pickCue"]').click()
    page.keyboard.press("Escape")
    page.locator("#verses").hover()
    before = page.evaluate("lyricTest.inspect().scroll")
    page.mouse.wheel(0, -160)
    check_manual_scroll(page)
    page.wait_for_function("y=>Math.abs(lyricTest.inspect().scroll-y)>45", arg=before)
    resume_with_escape(page, 47)
    assert page.evaluate("lyricTest.notes.length===4 && lyricTest.seeks.length===2")
    # While audio is moving, measure at press and commit only on release.
    click_tool(page, "alignLyrics")
    page.locator('[data-act="pickCue"]').click()
    page.evaluate("t=>lyricTest.set(t, true)", start)
    line.hover()
    page.mouse.down()
    moment = page.evaluate("currentTime()")
    assert page.evaluate("lyricTest.notes.length") == 4
    page.wait_for_timeout(320)
    page.mouse.up()
    assert abs(page.evaluate("lyricTest.notes.at(-1).offset") - (start - moment)) < .1
    assert page.evaluate("state.playing && lyricTest.seeks.length===2")
    page.evaluate("lyricTest.set(133)")
    click_tool(page, "alignLyrics")
    page.locator('[data-act="resetOffset"]').click()
    assert page.evaluate("lyricTest.notes.at(-1)") == {"id": 1, "offset": 0}
    page.keyboard.press("Escape")
    click_tool(page, "lyricStyle.ambient")
    print("Drag, wait, click-to-align in both directions, fine tuning, reload and reset passed", flush=True)


def verify(page):
    data = {
        "lyrics": fixture(),
        "initial": point(2),
        "duration": ROWS * INTERVAL,
    }
    page.goto((ROOT / "ui/index.html").as_uri())
    # Install only after DOMContentLoaded so no real bridge can be contacted.
    page.evaluate(BRIDGE, data)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced && !!stagedScore")
    assert page.evaluate("listening.inert && getComputedStyle(listening).opacity==='0'")
    page.evaluate("lyricTest.originalColumn = $('#verses'); void 0")
    # The idle layout must follow the new clock on entry, without rebuilding
    # the column, playing through intermediate rows or seeking the song.
    page.evaluate("t => lyricTest.set(t)", point(12, 0.75))
    page.locator('#utility [data-act="lyrics"]').click()
    assert page.evaluate("""!stagedScore && $('#verses') === lyricTest.originalColumn &&
        lineIndex === 12 && !scrollingRows.size && !lyricTest.seeks.length""")
    page.wait_for_function(
        "view==='immersive' && !transition && !!document.querySelector('#verses')"
    )
    page.evaluate("document.fonts.ready.then(()=>true)")
    assert page.locator('#verses > button[data-act^="line."]').count() == ROWS
    assert page.locator(
        '#verses > button[data-act="line.12"] small'
    ).all_text_contents() == ["Paper bridge 13", "紙の地図 · 13"]
    anchored(page, 12)
    expect_words(page, 12, 0.75)
    centres = {}
    for style in ("classic", "ambient"):
        button = click_tool(page, f"lyricStyle.{style}")
        assert button.get_attribute("aria-pressed") == "true"
        assert not page.locator("#listenTools .eyebrow, #syncKind").count()
        assert page.locator('#listenTools [data-act="alignLyrics"]').is_visible()
        assert page.evaluate("listening.classList.contains('ambientLyrics')") == (style == "ambient")
        top, bottom = page.locator("#bar, #deck").evaluate_all("""bars => bars.map(el => {
          const css = getComputedStyle(el), glass = getComputedStyle(el,'::before');
          return [glass.backdropFilter, glass.maskImage, css.boxShadow];
        })""")
        if style == "ambient":
            assert top[0] == bottom[0] and "blur(" in top[0]
            assert all("linear-gradient(" in mask and shadow == "none" for _, mask, shadow in (top, bottom))
        else:
            assert top[0] == bottom[0] == "none"
        assert page.locator("#sleeve p").inner_text() == "歌词演示"
        assert not page.locator("#sleeve .recordQuality").count()
        verify_sleeve_title(page)
        # A skip into an in-progress prefetch keeps the timed rows in place.
        # The same progress remains visible for a normal cold foreground job.
        assert page.evaluate("""() => {
          Object.assign(lyrics, {analysisKey: 'pending', prefetching: true});
          showLyricProgress({id: track.id, key: 'pending', phase: 'mandarin:85'});
          const quiet = !$('#lyricActivity') || $('#lyricActivity').hidden;
          delete lyrics.prefetching;
          syncLyricActivity();
          const normal = !$('#lyricActivity').hidden && $('#lyricActivity').textContent.includes('85%');
          delete lyrics.activity;
          delete lyrics.analysisKey;
          syncLyricActivity();
          return quiet && normal && $('#lyricActivity').hidden;
        }""")
        page.mouse.move(700, 590)
        page.evaluate("""style => {
          Object.assign(lyrics, {timingKey: 'warning-' + style, canSearchOnline: true,
            timingWarning: {checked: 20, suspect: 16}, rematching: true});
          syncLyricActivity();
        }""", style)
        assert not page.locator('#lyricActivity.timingWarning:not([hidden])').count()
        page.evaluate("delete lyrics.rematching; syncLyricActivity()")
        notice = page.locator('#lyricActivity.timingWarning:not([hidden])')
        notice.wait_for()
        assert '16' in notice.get_attribute('aria-label')
        assert notice.locator('[data-act="retryTimingLyrics"]').is_visible()
        page.wait_for_function("""() => {
          const btn = $('#listenTools [data-act="alignLyrics"].timingHint');
          return btn && getComputedStyle($('#listenTools')).opacity === '1' &&
            getComputedStyle(btn, '::after').opacity === '1';
        }""")
        if style == 'classic':
            notice.locator('[data-act="dismissTiming"]').click()
        else:
            notice.locator('[data-act="reviewTiming"]').click()
            page.locator('#modal.lyricEditor [data-edit="cancel"]').click()
            page.locator('#modal.cueSettings .dialogHead [data-act="cancel"]').click()
            page.wait_for_function("$('#mask').hidden")
        page.evaluate("syncLyricActivity()")
        assert not notice.count() and not page.locator('#listenTools .timingHint').count()
        page.evaluate("""() => {
          delete lyrics.canSearchOnline;
          delete lyrics.timingWarning;
          lyrics.timingKey = 'test-synced';
        }""")
        translated = anchored(page, 12)
        expect_words(page, 12, 0.75)
        if style == "classic":
            # Opposite skews cancel geometrically but force WebView2 to
            # resample the glyphs. Check each layer, not their product.
            assert page.evaluate("""() => {
              const column = $('#verses'), line = $('.at', column);
              const upright = node => {
                const t = getComputedStyle(node).transform;
                const m = new DOMMatrix(t === 'none' ? '' : t);
                return !m.b && !m.c;
              };
              const x = row => row.getBoundingClientRect().left;
              return listening.classList.contains('diagonalLyrics') &&
                upright(column) && upright(line) && x(line) > x(line.nextElementSibling);
            }""")
        verify_word_underline(page, style)
        # A short untranslated line has an unambiguous anchor in both styles.
        page.evaluate("t=>lyricTest.set(t)", point(13, 0.75))
        row = anchored(page, 13)
        centres[style] = (translated["screenY"], row["screenY"])
        lift = row["baseline"] - row["screenY"]
        assert abs(lift - 1.4 * row["pitch"]) <= 2, row
        # Neighbours stay readable. The rows beyond them soften in both directions.
        page.wait_for_function("""() => {
          const rows = $('#verses').children;
          const blur = i => parseFloat(getComputedStyle(rows[i]).filter.slice(5)) || 0;
          return !blur(13) && [-1,1].every(d => !blur(13+d) && blur(13+2*d)>1 &&
            blur(13+2*d)<blur(13+3*d) && blur(13+3*d)<blur(13+4*d) &&
            getComputedStyle(rows[13+3*d]).textShadow!=='none');
        }""", timeout=1600)
        print(f"{style}: shifted {lift:.1f}px, pitch {row['pitch']:.1f}px", flush=True)
        verify_appearance(page, style, row)
        page.evaluate("t=>lyricTest.set(t)", point(12, 0.75))
        anchored(page, 12)
        expect_words(page, 12, 0.75)
        assert not page.evaluate("lyricTest.seeks.length")
    assert all(abs(x-y) <= 2 for x, y in zip(centres["classic"], centres["ambient"])), centres
    verify_reading_position(page)
    print("Both lyric layouts preserved the active line and word clock", flush=True)

    click_tool(page, "audioInfo")
    assert page.locator(".audioSpecs dd").all_inner_texts() == ["FLAC", "48 kHz", "24 bit", "—"]
    assert "待机" in page.locator("#audioRoute").inner_text()
    assert page.evaluate("""() => {
      Object.assign(state, {sampleRate:44100,device:'Test DAC',effectiveGain:-1});
      updateAudioRoute();
      return $('#audioRoute').innerText.includes('重采样');
    }""")
    page.locator('#modal [data-act="cancel"]').click()

    # Use the isolated bridge for F11 so the test never changes the desktop.
    bars = """([chrome, tools]) => ['#bar', '#deck', '#listenTools'].every(id => {
      const el = document.querySelector(id), css = getComputedStyle(el);
      const visible = id === '#listenTools' ? tools : chrome;
      return visible ? css.opacity === '1' && el.getBoundingClientRect().top >= 0 &&
        css.visibility === 'visible' : css.opacity === '0' &&
        (css.pointerEvents === 'none' || css.visibility === 'hidden');
    })"""

    def check_idle(*, keep_chrome):
        top = page.evaluate("lyricTest.inspect().top")
        # Enter from either end of the toolbar, then leave it for the lyrics.
        for fraction in (.07, .94):
            hover_tools(page, fraction)
            page.wait_for_function(bars, arg=[True, True], timeout=1000)
            page.mouse.move(800, 450)
            page.wait_for_function(bars, arg=[True, False], timeout=1000)
        page.wait_for_function(bars, arg=[keep_chrome, False], timeout=5500)
        assert abs(page.evaluate("lyricTest.inspect().top") - top) < 1
        # Only the mock bridge receives volume changes. Waking the deck and
        # using its slider must never bring the lyric tools back.
        volume = page.locator("#volume")
        x, y = volume.evaluate("""el => {
          const r = el.getBoundingClientRect();
          return [r.left + r.width / 2, r.top + r.height / 2];
        }""")
        page.mouse.move(x, y)
        page.wait_for_function(bars, arg=[True, False], timeout=1000)
        volume.click()
        page.locator("#wave").hover()
        page.wait_for_timeout(350)
        assert page.evaluate(bars, [True, False])
        hover_tools(page)
        page.wait_for_function(bars, arg=[True, True], timeout=1000)
        assert abs(page.evaluate("lyricTest.inspect().top") - top) < 1

    check_idle(keep_chrome=False)
    page.keyboard.press("F11")
    page.wait_for_function("state.fullscreen")
    page.evaluate("t=>lyricTest.set(t)", point(13, .75))
    full = anchored(page, 13)
    click_tool(page, "lyricStyle.classic")
    classic = anchored(page, 13)
    assert abs(full["screenY"] - classic["screenY"]) <= 2, (full, classic)
    # In classic fullscreen the navigation retracts above the lyric tools.
    page.mouse.move(690, 360)
    page.wait_for_function("$('#bar').getBoundingClientRect().bottom<1")
    click_tool(page, "lyricStyle.ambient")
    page.evaluate("t=>lyricTest.set(t)", point(12, .75))
    anchored(page, 12)
    check_idle(keep_chrome=False)
    page.keyboard.press("Escape")
    page.wait_for_function("!state.fullscreen && view==='immersive'")
    click_tool(page, "lyricStyle.classic")
    check_idle(keep_chrome=True)

    def toggle_auto_hide(enabled):
        click_tool(page, "lyricOptions")
        page.locator('label:has([name="autoHideLyrics"])').click()
        page.locator('#modal [data-act="cancel"]').click()
        assert page.evaluate("cfg.autoHideLyrics") is enabled

    toggle_auto_hide(False)
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        page.mouse.move(800, 450)
        page.wait_for_timeout(3650)
        assert page.evaluate(bars, [True, True])
    toggle_auto_hide(True)
    check_idle(keep_chrome=False)
    print("Toolbar hover, volume, idle toggle, fullscreen and classic mode passed without moving lyrics", flush=True)

    # Let the application's own requestAnimationFrame advance the text.
    page.evaluate("t=>lyricTest.set(t)", point(12, 0.025))
    expect_words(page, 12, 0.025)
    readings = page.evaluate(
        """start => new Promise(resolve => {
      const samples=[], t=performance.now();
      lyricTest.set(start,true);
      function tick() {
        const s=lyricTest.inspect();
        if(s.index===12) samples.push(s.progress[0]);
        if(performance.now()-t<355) requestAnimationFrame(tick);
        else {lyricTest.set(start); resolve(samples);}
      }
      requestAnimationFrame(tick);
    })""",
        point(12, 0.025),
    )
    assert len(set(readings)) >= 3 and readings[-1] - readings[0] > 25, readings
    assert all(a <= b + 1 for a, b in pairwise(readings)), readings
    for delta in (1.875, 0.125, 1.25):
        page.evaluate("t=>lyricTest.set(t)", point(12, delta))
        expect_words(page, 12, delta)
    print(
        f"Live word fill, reverse seeks and two translations passed ({len(readings)} frames)",
        flush=True,
    )

    page.locator('#verses > button[data-act="line.13"]').click()
    page.wait_for_function("lyricTest.seeks.length===1 && !pendingCommand")
    assert abs(page.evaluate("lyricTest.seeks[0]") - point(13)) < 0.001
    anchored(page, 13)

    # Pick an actual integer cursor coordinate near the middle of a word.
    b = page.locator("#wave").bounding_box()
    y = b["y"] + b["height"] / 2
    page.mouse.move(b["x"] + b["width"] * 0.23, y)
    page.mouse.down()
    for x in range(
        round(b["x"] + b["width"] * 0.71), round(b["x"] + b["width"] * 0.93)
    ):
        seconds = (x - b["x"]) / b["width"] * data["duration"]
        i = int((seconds - point(0)) // INTERVAL)
        delta = seconds - point(i)
        if i % 5 and delta < 2 and 0.09 < delta % 0.5 < 0.41:
            break
    else:
        raise AssertionError("No suitable drag coordinate")
    page.mouse.move(x, y, steps=5)
    expect_words(page, i, delta)
    assert page.evaluate("lyricTest.seeks.length") == 1
    page.mouse.up()
    page.wait_for_function("lyricTest.seeks.length===2 && !pendingCommand")
    assert abs(page.evaluate("lyricTest.seeks[1]") - seconds) < 0.001
    anchored(page, i)
    expect_words(page, i, delta)
    for target in (3, 93, 21, 45, 8, 57):
        page.evaluate("t => lyricTest.set(t)", point(target, 0.75))
        page.wait_for_timeout(65)
    anchored(page, 57)
    expect_words(page, 57, 0.75)
    print(
        "Click seek, live scrub preview, release and interrupted long jumps passed",
        flush=True,
    )

    page.evaluate("t=>lyricTest.set(t)", point(43, 2.93))
    before = anchored(page, 43)
    box = page.locator("#verses").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, -240)
    page.wait_for_function(
        "y=>Math.abs(lyricTest.inspect().scroll-y)>45", arg=before["scroll"]
    )
    check_manual_scroll(page)
    page.wait_for_timeout(240)
    manual = page.evaluate("lyricTest.inspect().scroll")
    page.evaluate("t=>lyricTest.set(t)", point(44, 0.04))
    page.wait_for_function("lyricTest.inspect().index===44")
    page.wait_for_timeout(340)
    paused = page.evaluate("lyricTest.inspect()")
    assert abs(paused["scroll"] - manual) < 10 and abs(paused["center"] - before["center"]) > 0.1, (
        paused
    )
    resume_with_escape(page, 44)
    assert page.evaluate("lyricTest.seeks.length") == 2
    print(
        "Wheel suspended following without a floating button and Escape resumed without seeking",
        flush=True,
    )
    verify_calibration(page)

    page.evaluate("t=>lyricTest.set(t)", point(45, 0.35))
    normal = anchored(page, 45)
    click_tool(page, "lyricOptions")
    page.locator('#lyricSize').fill("40")
    translations = page.locator('label:has([name="translations"])')
    translations.click()
    assert page.locator("#verses small").count() == 0
    translations.click()
    page.locator('#modal [data-act="cancel"]').click()
    large = anchored(page, 45)
    assert large["size"] > normal["size"] and page.locator("#verses small").count()
    for width, height in [(946, 640), (1512, 912)]:
        page.set_viewport_size({"width": width, "height": height})
        anchored(page, 45)
    print(
        "Long-line wrapping, translation visibility, font size and resize passed",
        flush=True,
    )

    assert page.locator("#verses").get_attribute("aria-description") == "逐字同步"
    page.evaluate("""() => {
      lyricTest.set(1.2);
      lyrics={synced:true,offset:0,lines:[{
        start:0,end:6,text:'纸桥微光',words:[],translations:[]
      }]};
      writeLines();
    }""")
    assert page.locator("#verses").get_attribute("aria-description") == "逐行同步"
    assert not page.locator("#verses .word").count()
    # Uneven onsets with a pause. The UI must follow the supplied times,
    # including intervals that differ from evenly distributed characters.
    assert page.evaluate("""() => {
      const estimatedWords = [
        {text:'纸',start:0,end:.5}, {text:'桥',start:.8,end:1.6},
        {text:'微',start:2,end:2.3}, {text:'光',start:2.3,end:4.8}
      ];
      const active = $('#verses .at');
      startLyricCalibration();
      const updated = applyWordOverlay({...lyrics,lines:[{...lyrics.lines[0],estimatedWords}]});
      const intact = active === $('#verses .at') && !!$('#verses.calibrating');
      releaseLyrics();
      return updated && intact;
    }""")
    assert page.locator("#verses").get_attribute("aria-description") == "音频逐字对齐"
    assert page.evaluate("lyricTest.inspect().progress") == [100, 50, 0, 0]
    assert page.locator("#verses .word.lit").inner_text() == "桥"
    # A single short line must have enough trailing scroll room in either layout.
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        anchored(page, 0)
        verify_word_underline(page, style)
    # Native cues win on a per-line basis. No estimate means a whole line,
    # even when the adjacent lines both have usable word timings.
    page.evaluate("""() => {
      const row = lyrics.lines[0];
      lyricTest.setScore({...lyrics,lines:[
        row,
        {...row,start:6,end:12,estimatedWords:[]},
        {...row,start:12,end:18,words:[
          {text:'纸桥',start:12,end:13},{text:'微光',start:13,end:16}
        ]}
      ]});
      return fetchLyrics();
    }""")
    assert page.evaluate("rowTimings.map(row => row.length)") == [4, 0, 2]
    click_tool(page, "alignLyrics")
    estimate = page.locator('label:has([name="audioWordTiming"])')
    reads = page.evaluate("lyricTest.lyricReads")
    estimate.click()
    page.wait_for_function("rowTimings[0]?.length === 0")
    assert page.locator("#verses").get_attribute("aria-description") == "逐字同步"
    assert page.evaluate("rowTimings.map(row => row.length)") == [0, 0, 2]
    assert not page.locator("#verses .at .word").count()
    estimate.click()
    page.wait_for_function("rowTimings[0]?.length === 4")
    page.locator('#modal [data-act="cancel"]').click()
    assert page.evaluate("lyricTest.lyricReads") == reads + 2
    assert page.evaluate("rowTimings.map(row => row.length)") == [4, 0, 2]
    assert page.evaluate("lyricTest.inspect().progress") == [100, 50, 0, 0]
    assert page.evaluate("lyrics.lines[0].words.length") == 0
    print(
        "Native words, optional audio timings and whole-line fallback passed",
        flush=True,
    )
    verify_word_rests(page)
    verify_sustained_punctuation(page)

    page.evaluate("""() => {
      lyrics={synced:false,offset:0,lines:Array.from({length:40},(_,i)=>({
        start:0,end:0,text:'未标时间的段落 '+(i+1),words:[],translations:[]
      }))};
      writeLines();
      syncLines(50);
    }""")
    assert "未标时间的段落 40" in page.locator("#verses").text_content()
    assert not page.locator("#verses .at, #verses .word").count()
    box = page.locator("#verses").bounding_box()
    page.mouse.move(box["x"] + 50, box["y"] + box["height"] / 2)
    before = page.evaluate("lyricTest.inspect().scroll")
    page.mouse.wheel(0, -180 if before > 200 else 180)
    page.wait_for_function("y=>Math.abs(lyricTest.inspect().scroll-y)>45", arg=before)
    page.wait_for_timeout(260)
    manual = page.evaluate("lyricTest.inspect().scroll")
    page.mouse.click(box["x"] + 50, box["y"] + box["height"] / 2)
    page.evaluate("t=>lyricTest.set(t)", point(80, 0.9))
    page.wait_for_timeout(350)
    assert page.evaluate("lyricTest.seeks.length") == 2
    assert not page.locator("#verses .at").count()
    assert page.locator("#lyricCue").is_hidden()
    assert abs(page.evaluate("lyricTest.inspect().scroll") - manual) < 2
    # The two layouts have different scroll origins. Compare the physical
    # position of the same paragraph, not the container's raw scrollTop.
    paragraph = page.evaluate_handle("""() => [...document.querySelectorAll('#verses p')]
        .find(row => row.getBoundingClientRect().bottom > innerHeight / 2)""")
    reading_y = paragraph.evaluate("row => row.getBoundingClientRect().top")
    for style in ("classic", "ambient"):
        click_tool(page, f"lyricStyle.{style}")
        assert abs(paragraph.evaluate("row => row.getBoundingClientRect().top") - reading_y) < 2
    assert abs(page.evaluate("lyricTest.inspect().scroll") - manual) < 2
    print(
        "Untimed text remained manually scrollable without highlighting or seeking",
        flush=True,
    )
    verify_count_in(page)

    # The file picker is an action, not a timed lyric line.
    page.evaluate("() => { lyrics = {lines: [], synced: false}; writeLines(); }")
    link = page.locator('#verses.emptyLyrics [data-act="loadLrc"]')
    for theme, width, height in (("dark", 940, 620), ("light", 1440, 880)):
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("theme => configure({theme})", theme)
        link.hover()
        assert link.evaluate("""el => {
          const css = getComputedStyle(el);
          return css.opacity === '1' && css.filter === 'none' &&
            el.scrollHeight <= el.clientHeight && el.scrollWidth <= el.clientWidth;
        }"""), f"Clipped or dim lyric file button in {theme} mode"
    link.click()
    page.wait_for_function("lyricTest.selected === track.id && !!document.querySelector('#verses.timed > button')")
    print("Empty lyrics button remained legible and requested lyrics for the current track", flush=True)

    # Follow the actual credit buttons through to the filtered library list.
    artists = page.locator("#sleeve p button")
    page.evaluate("lyricTest.set(60, true)")
    seeks = page.evaluate("lyricTest.seeks.length")

    def open_artist(names, index):
        assert artists.all_text_contents() == names
        artists.nth(index).click()
        page.wait_for_function("view==='library' && !transition && !!list")
        assert page.locator("#surface .heading h1").inner_text() == names[index]
        assert page.evaluate("list.opts.artist") == names[index]
        assert page.evaluate("state.playing && track.id===1 && state.index===0")
        assert page.evaluate("lyricTest.seeks.length") == seeks

    open_artist(["歌词演示"], 0)  # Ambient, with only the original artist field.
    duet = ["歌词演示", "合唱 <B>"]
    page.evaluate("names => { track.artistNames = names; track.artist = names.join('/'); }", duet)
    page.locator('#utility [data-act="lyrics"]').click()
    page.wait_for_function("view==='immersive' && !transition")
    click_tool(page, "lyricStyle.classic")
    open_artist(duet, 1)
    print("Solo and collaboration credits opened artist pages without interrupting playback", flush=True)


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory(prefix="otora-lyrics-") as profile,
        sync_playwright() as pw,
    ):
        context = pw.chromium.launch_persistent_context(
            profile,
            channel="msedge",
            headless=True,
            offline=True,
            reduced_motion="no-preference",
            viewport={"width": 1344, "height": 810},
            args=[
                "--allow-file-access-from-files",
                "--disable-background-networking",
                "--mute-audio",
            ],
        )
        errors = []
        try:
            tab = context.new_page()
            tab.set_default_timeout(5000)
            tab.on("pageerror", lambda error: errors.append(str(error)))
            verify(tab)
        finally:
            context.close()
            if errors:
                raise AssertionError(errors)
