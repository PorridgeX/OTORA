"""Offline queue regression test with a large, in-memory, silent mock library."""

from pathlib import Path

from playwright.sync_api import sync_playwright


PAGE = (Path(__file__).resolve().parents[1] / "ui" / "index.html").as_uri()
SETUP = """() => {
  const ids = Array.from({length: 12345}, (_,i) => i + 1);
  ids[80] = ids[79]; // The same track can occupy consecutive queue slots.
  let index = 6172, version = 7;
  const item = id => id ? {id, title:'曲目 ' + id, artist:'Test', duration:150} : null;
  const status = () => ({
    track:item(ids[index]), index, count:ids.length, queueVersion:version, playing:false, position:0,
    scan:{busy:false,serial:0}, peak:0, spectrum:Array(64).fill(0)
  });
  const test = window.queueTest = {
    ids, edits:[], queries:[], covers:[], active:0, peak:0, delayed:[],
    jump(i) { index = i; applyStatus(status()); },
    valid() {
      const root = $('.queueList');
      return $$('.qrow', root).every(row => Number(row.dataset.id) === ids[row.dataset.slot]) &&
        $$('.qrow', root).length <= Math.ceil(root.clientHeight / queueHeight) + 11;
    }
  };
  window.pywebview = {api:{invoke:async (op, p) => {
    switch(op) {
      case 'status': return {data:status()};
      case 'queue': {
        const {offset, limit} = p;
        const data = {items:ids.slice(offset, offset + limit).map(item),total:ids.length,version};
        test.queries.push([offset,limit]);
        test.peak = Math.max(test.peak, ++test.active);
        if (test.hold) await new Promise(resolve => test.delayed.push(resolve));
        --test.active;
        return {data};
      }
      case 'changeQueue': {
        test.edits.push(p);
        if (p.action !== 'clear' && p.version !== version) throw Error('Stale queue edit');
        if (p.action === 'jump') index = p.value;
        else if (p.action === 'clear') { ids.length = 0; index = -1; ++version; }
        else {
          const slots = ids.map((id,i) => i);
          const selected = new Set(p.action === 'move' ? p.value.indices :
            p.action === 'remove' ? [p.value] : p.value);
          const keep = slots.filter(i => !selected.has(i));
          if (p.action === 'move') {
            const at = keep.filter(i => i < p.value.to).length;
            keep.splice(at, 0, ...slots.filter(i => selected.has(i)));
          }
          const next = keep.indexOf(index);
          index = next >= 0 ? next : Math.min(keep.filter(i => i < index).length, keep.length - 1);
          ids.splice(0, ids.length, ...keep.map(i => ids[i]));
          ++version;
        }
        return {data:status()};
      }
      case 'playlist': {
        if (p.action !== 'saveQueue' || p.version !== version) throw Error('Invalid save request');
        test.saved = p;
        return {data:{name:p.name, count:new Set(ids).size}};
      }
      case 'summary': return {data:summary};
      case 'config': case 'start': {
        // Replace the rest of the order without moving the current slot.
        const [cur] = ids.splice(index, 1);
        ids.reverse();
        ids.splice(index, 0, cur);
        ++version;
        return {data:op === 'start' ? status() : p};
      }
      case 'covers': test.covers.push(...p.ids); return {data:{}};
      case 'wave': return {data:[]};
      case 'lyrics': return {data:{lines:[]}};
      default: throw Error(op);
    }
  }}};
  cfg = {volume:0, repeat:'off', theme:'light', motion:false, spectrum:false,
         lyricSize:29, accent:'#ffe334'};
  state = status();
  track = state.track;
  summary = {stats:{tracks:ids.length}, scenes:[]};
  buildChrome();
  syncTheme();
}"""


def verify(page):
    page.goto(PAGE)
    page.evaluate(SETUP)
    page.set_default_timeout(4000)
    wait, evaluate = page.wait_for_function, page.evaluate
    def click(action):
        page.locator(f'#drawer [data-act="{action}"]').click()

    page.keyboard.press("q")
    wait("queueTest.valid() && !!$('.qcur[data-slot=\"6172\"]')")
    assert not page.locator(".queueNav").count()
    assert page.locator(".queueActions").is_hidden()
    assert evaluate("$('.queueList').offsetTop === $('#drawer .dialogHead').offsetHeight")
    assert evaluate("Math.abs($('.qcur').offsetTop + queueHeight / 2 - queueView.root.scrollTop - queueView.root.clientHeight / 2)") <= 1
    assert evaluate("queueTest.queries.length <= 2 && queueTest.queries.every(([,n]) => n <= 80)")
    wait("queueTest.covers.length > 0")
    assert evaluate("queueTest.covers.length <= 24")

    def scroll(index):
        evaluate("i => queueView.root.scrollTop = i * queueHeight", index)
        wait(f"!!$('.qrow[data-slot=\"{index}\"] .qinfo') && queueTest.valid()")

    def select(slot, modifier="Control"):
        page.locator(f'.qrow[data-slot="{slot}"] .qinfo').click(modifiers=[modifier])

    def picked():
        return evaluate("$$('.qrow.picked').map(row => +row.dataset.slot)")

    scroll(78)
    select(79)
    select(80)
    assert page.locator(".queueActions").is_visible()
    assert evaluate("$('.queueList').offsetTop === $('#drawer .dialogHead').offsetHeight")
    assert picked() == [79, 80]
    select(82, "Shift")
    assert picked() == [80, 81, 82]
    scroll(245)
    select(247, "Shift")
    assert evaluate("queueView.selection.items.size") == 168
    page.keyboard.press("Escape")
    assert not picked() and evaluate("!$('#drawer').hidden && !queueView.selection.items.size")
    assert page.locator(".queueActions").is_hidden()
    page.keyboard.press("Control+a")
    assert evaluate("queueView.selection.items.size === 12345")
    # The selection bar changes the viewport height. ResizeObserver retires
    # the last overscan row at the next layout, after the synchronous keydown.
    wait("queueTest.valid()")
    page.keyboard.press("Escape")
    assert evaluate("state.index === 6172 && !queueTest.edits.length")
    click("saveQueue")
    page.locator('#form input[name="name"]').fill("队列快照")
    page.locator("#form button[type=submit]").click()
    wait("!!queueTest.saved && $('#mask').hidden")
    assert evaluate("queueTest.saved") == {"action": "saveQueue", "name": "队列快照", "version": 7}
    print("Duplicate slot selection, virtual Shift ranges, Esc and versioned playlist save passed")

    scroll(78)
    click("jump.80")
    wait("state.index===80 && !!$('.qcur[data-slot=\"80\"]')")
    scroll(9000)
    before = evaluate("queueView.root.scrollTop")
    evaluate("queueTest.jump(81)")
    assert evaluate("queueView.root.scrollTop") == before
    click("dequeue.9001")
    wait("state.count===12344 && queueTest.valid()")
    assert evaluate("queueView.root.scrollTop") == before
    click("locateQueue")
    wait("!!$('.qcur[data-slot=\"81\"] .qinfo')")
    click("dequeue.80")
    wait("state.index===80 && queueTest.valid()")
    assert evaluate("track.id") == 82
    for i in range(50, 12000, 930):
        scroll(i)
    scroll(12342)
    assert evaluate("queueView.pages.size <= 5 && tracks.size < 10")
    page.set_viewport_size({"width": 1152, "height": 980})
    wait("queueTest.valid() && $('.qrow:last-child').dataset.slot==='12342'")
    print("12,345 slots, lazy artwork, duplicate entries, jumps, removals and resize passed")

    evaluate("""() => {
      queueTest.hold = true;
      for (let i = 500; i < 5000; i += 150) {
        queueView.root.scrollTop = i * queueHeight;
        paintQueue();
      }
    }""")
    assert evaluate("queueTest.active === 2 && queueTest.peak <= 2")
    evaluate("queueTest.hold = false")
    evaluate("configure({shuffle:true})")
    wait("queueTest.valid() && !!$('.qcur[data-slot=\"80\"] .qinfo')")
    evaluate("queueTest.delayed.reverse().forEach(f=>f())")
    wait("queueTest.active===0 && queueTest.valid()")
    evaluate("play(null)")
    wait("queueTest.valid() && !!$('.qcur[data-slot=\"80\"] .qinfo')")

    scroll(77)
    before = evaluate("queueTest.ids.slice(77,84)")
    version = evaluate("state.queueVersion")
    select(78)
    select(80)

    def drag(handle):
        source = page.locator(f'.qrow[data-slot="80"] {handle}').bounding_box()
        target = page.locator('.qrow[data-slot="83"]').bounding_box()
        x = source["x"] + source["width"] / 2
        page.mouse.move(x, source["y"] + source["height"] / 2)
        page.mouse.down()
        page.mouse.move(x, target["y"] + target["height"] / 4, steps=8)
        assert page.locator(".dragBadge").inner_text() == "移动 2 首"
        assert page.locator(".dropGuide").is_visible()

    drag(".qinfo")
    page.keyboard.press("Escape")
    page.mouse.up()
    assert not page.locator(".dragBadge,.dropGuide").count()
    assert picked() == [78, 80] and evaluate("state.queueVersion") == version
    drag(".dragGrip")
    page.mouse.up()
    wait("state.index===82 && track.id===82 && queueTest.valid()")
    assert evaluate("queueTest.edits.at(-1)") == {
        "action": "move", "value": {"indices": [78, 80], "to": 83}, "version": version,
    }
    assert evaluate("queueTest.ids.slice(77,84)") == [before[i] for i in [0, 2, 4, 5, 1, 3, 6]]
    assert not picked() and not page.locator(".dragBadge,.dropGuide").count()
    select(79)
    select(81, "Shift")
    click("removeSelection")
    wait("state.index===79 && track.id===82 && state.count===12340 && queueTest.valid()")
    assert evaluate("queueTest.edits.at(-1)") == {
        "action": "removeMany", "value": [79, 80, 81], "version": version + 1,
    }
    assert not picked()
    print("Multi-row drag, current slot tracking and batch removal passed")

    click("clearQueue")
    page.locator("#form button[type=submit]").click()
    wait("state.count===0 && $('#drawer').hidden")
    page.keyboard.press("q")
    wait("!!$('.queueList p')")
    assert not page.locator(".qrow").count()
    print("Bounded requests, reordered responses, queue replacement and empty queue passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
        )
        try:
            errors = []
            tab = browser.new_page(offline=True, viewport={"width": 1232, "height": 760})
            tab.on("pageerror", lambda exc: errors.append(str(exc)))
            verify(tab)
            assert not errors, errors
        finally:
            browser.close()
