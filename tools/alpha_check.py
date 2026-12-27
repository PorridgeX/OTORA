"""Exercise letter navigation with an offline bridge and no playback engine."""

from tempfile import TemporaryDirectory

from lyrics_check import BRIDGE, ROOT, fixture, sync_playwright


COLLECTION = """() => {
  const api = window.pywebview.api, invoke = api.invoke;
  const initials = 'ABCDEFGHIJKLMNOPRSTUVWXYZ#';
  const name = k => ({L:'兰', Z:'钟', '#':'7'}[k] || k);
  const count = key => key === '#' ? 1 : key === 'Z' ? 59 : 60;
  const rows = [...initials].flatMap((key, i) => Array.from({length:count(key)}, (_, j) => ({
    initial:key, id:2 + i * 60 + j, artist:name(key) + ' · ' + j, album:name(key) + j,
    title:name(key) + ' / ' + j, format:'FLAC', duration:90, lossless:true
  })));
  window.requests = [];
  window.playback = [];
  api.invoke = async (op, opts) => {
    if (op === 'summary') return {data:{...summary,stats:{tracks:rows.length,favorites:rows.length}}};
    if (op === 'tracks' || op === 'groups') {
      const filtered = opts.artists ? rows.filter(r => r.initial === 'L') : rows;
      if (op === 'groups') return {data:filtered.map(t => ({
        initial:t.initial,name:t[opts.kind],artist:t.artist,coverId:t.id,count:opts.kind==='album' ? 2 : 1
      }))};
      const ordered = opts.desc ? filtered.slice().reverse() : filtered;
      const offset = opts.offset || 0;
      const data = {total:ordered.length,duration:ordered.length * 90,
        items:ordered.slice(offset,offset + opts.limit)};
      if (opts.alpha && !offset) {
        data.initials = {};
        ordered.forEach(({initial},i) => data.initials[initial] ??= i);
      }
      requests.push(opts);
      return {data};
    }
    if (op === 'start' || op === 'control') playback.push(op);
    return invoke(op, opts);
  };
}"""


def verify(page):
    page.goto((ROOT / "ui" / "index.html").as_uri())
    page.evaluate(BRIDGE, {"lyrics":fixture(), "initial":22, "duration":288})
    page.evaluate(COLLECTION)
    page.evaluate("boot()")
    page.wait_for_function("window.otoraReady && lyrics.synced")
    page.locator('#nav [data-act=library]').click()
    def letter(key):
        return page.locator(f'.alphaRail [data-letter="{key}"]')

    def verify_jump(key):
        letter(key).click()
        page.wait_for_function("""key => {
          const target = document.querySelector('#space .alphaTarget');
          if (!target || !target.textContent.includes(key === 'Z' ? '钟' : key === 'L' ? '兰' : '7'))
            return false;
          const row = target.getBoundingClientRect(), root = list.root.getBoundingClientRect();
          const mark = getComputedStyle(target,'::after');
          return row.top >= root.top - 1 && row.top < root.bottom &&
            parseFloat(mark.borderLeftWidth) >= 3 && (list.grid ? parseFloat(mark.borderRightWidth) >= 3 : true) &&
            document.querySelector('.alphaRail [aria-current=true]').dataset.letter === key;
        }""", arg=key)

    assert letter("Q").is_disabled()
    verify_jump("L")
    start, end = (letter(key).bounding_box() for key in ("A", "Z"))
    page.mouse.move(start["x"] + 6, start["y"] + 5)
    page.mouse.down()
    page.mouse.move(end["x"] + 6, end["y"] + 5, steps=6)
    assert page.locator(".previewing .alphaPreview").inner_text() == "Z"
    page.mouse.up()
    page.wait_for_function("!document.querySelector('.previewing')")
    letter("Z").focus()
    page.keyboard.press("ArrowDown")
    assert letter("#").get_attribute("aria-current") == "true"
    for tab in ("songs", "album", "artist"):
        if tab != "songs":
            page.locator(f'[data-act="tab.{tab}"]').click()
        page.wait_for_function("list?.total===1500 && !!document.querySelector('.alphaRail')")
        for mode in ("list", "grid"):
            page.locator(f'[data-act="layout.{mode}"]').click()
            verify_jump("L")
            verify_jump("Z")
            verify_jump("#")
            assert page.locator("#space [data-row]").count() < 100
            page.evaluate("list.root.scrollTop = 0")
            page.wait_for_function("list.alphaTarget == null && !document.querySelector('.alphaTarget')")
    page.set_viewport_size({"width":480,"height":420})
    page.wait_for_function("document.querySelector('.alphaRail').classList.contains('compact')")
    verify_jump("Z")
    assert page.evaluate("""() => {
      const r = document.querySelector('.alphaRail').getBoundingClientRect();
      const content = list.root.getBoundingClientRect();
      return r.left >= content.right && r.right <= innerWidth && r.bottom <= content.bottom;
    }""")
    page.evaluate("applyArtistScope('liked')")
    page.wait_for_function("list?.total===60 && document.querySelector('[data-letter=Z]').disabled")
    verify_jump("L")
    page.set_viewport_size({"width":1344,"height":810})
    page.locator('[data-act="tab.songs"]').click()
    page.locator('[data-act="layout.list"]').click()
    verify_jump("L")
    page.locator('[data-act="sort.duration"]').click()
    page.wait_for_function("list?.opts?.sort==='duration' && !document.querySelector('.alphaRail')")
    page.locator('[data-act="sort.title"]').click()
    verify_jump("L")
    page.locator('#nav [data-act=playlists]').click()
    page.locator('#groups [data-row="0"] [data-act=favorites]').click()
    page.wait_for_function("list?.opts?.favorite && !document.querySelector('.alphaRail')")
    assert page.evaluate("!playback.length && requests.every(q => q.limit===100)")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="otora-alpha-") as profile, sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            profile, channel="msedge", offline=True, headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking", "--mute-audio"],
            viewport={"width":1344, "height":810},
        )
        try:
            tab = ctx.new_page()
            tab.set_default_timeout(4500)
            errors = []
            tab.on("pageerror", lambda error: errors.append(str(error)))
            verify(tab)
            assert not errors, errors
            print("Alphabet passed in six layouts, with dragging, keyboard, narrow window, artist scope and sorting.")
        finally:
            ctx.close()
