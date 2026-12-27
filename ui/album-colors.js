'use strict';

// Only explicit choices are persisted. Automatic picks always follow the
// current artwork, even on albums with a different image on every track.
const AlbumColors = (() => {
  const panel = '<section id="albumPalette" aria-label="专辑配色" hidden></section>';
  const saved = new Map(), pending = new Map();
  const valid = color => /^#[0-9a-f]{6}$/i.test(color);
  function restore(entries) {
    for (const [key, color] of Object.entries(entries || {})) {
      if (valid(color)) saved.set(key, color);
    }
  }
  function choice(t) {
    const key = t?.albumKey;
    return pending.has(key) ? pending.get(key).color : saved.get(key);
  }
  function choose(t, color) {
    if ((choice(t) ?? null) === color) return;
    const { id, albumKey } = t;
    // Keep the last click visible while earlier writes finish. Each album
    // has its own queue, and failed writes revert to the last confirmed pick.
    const previous = pending.get(albumKey);
    const next = { color };
    pending.set(albumKey, next);
    next.done = (async () => {
      if (previous) await previous.done;
      try {
        const stored = await api('albumAccent', {id, albumKey, color});
        if (stored === null) saved.delete(albumKey);
        else if (valid(stored)) saved.set(albumKey, stored);
      } catch {
        // api() already reports database errors.
      } finally {
        if (pending.get(albumKey) === next) {
          pending.delete(albumKey);
          syncAccent();
        }
      }
    })();
    syncAccent();
  }

  function refresh() {
    const box = $('#albumPalette');
    if (!box || $('#mask').hidden) return;
    const t = box.fixedTrack || track;
    box.hidden = !t?.albumKey || (!box.fixedTrack && !cfg.coverAccent);
    if (box.hidden) return;
    const colors = box.fixedTrack ? box.colors : Artwork.pending ? null : Artwork.colors;
    const selected = choice(t);
    const single = t.albumKey.startsWith('track:');
    const name = single ? t.title : t.album;
    const options = colors ? [...colors] : [];
    if (selected && !options.includes(selected)) options.push(selected);
    const key = JSON.stringify([t.id, t.albumKey, name, options, !!colors]);
    if (box.paletteKey !== key) {
      box.paletteKey = key;
      box.innerHTML = `${img(t.id)}
        <div class="paletteDetails">
          <div class="paletteName"><strong title="${esc(name)}">${esc(name)}</strong><small role="status"></small></div>
          <div class="paletteRow" role="group" aria-label="${single ? '曲目' : '专辑'}强调色">
            <button type="button" data-color="auto" title="恢复自动取色">${icon('sparkles', 15)}自动</button>
            ${options.map(color => {
              const label = (color === colors?.[0] ? '推荐色' : colors?.includes(color) ? '封面色' : '已选色') + ' ' + color.toUpperCase();
              return `<button type="button" class="swatch" style="--swatch:${color}" data-color="${color}"
                aria-label="${label}" title="${label}">${icon('check', 17)}</button>`;
            }).join('')}
          </div>
        </div>`;
      box.onclick = e => {
        const value = e.target.closest('[data-color]')?.dataset.color;
        if (value) choose(t, value === 'auto' ? null : value);
      };
      mountArts(box);
    }
    const status = pending.has(t.albumKey) ? '保存中…' : selected
      ? single ? '已为本曲保存' : '已为专辑保存'
      : !colors ? '读取封面中…' : colors.length ? '自动推荐' : '使用备用色';
    $('.paletteName small', box).textContent = status;
    for (const b of $$('[data-color]', box)) {
      b.setAttribute('aria-pressed', String(b.dataset.color === (selected || 'auto')));
      b.classList.toggle('recommended', !selected && b.dataset.color === colors?.[0]);
    }
  }

  // A menu opened from a library row stays pinned to that track. Reading
  // another cover here must never replace the artwork of the playing song.
  async function open(t) {
    modal('专辑配色', panel + toggle('coverAccent', '强调色跟随封面'), '', null, 'albumColors');
    const box = $('#albumPalette');
    box.fixedTrack = t;
    $('#form').onchange = e => configure({coverAccent:e.target.checked});
    if (t.id === track?.id && !Artwork.pending) box.colors = Artwork.colors;
    refresh();
    if (box.colors) return;
    try {
      const url = arts.has(t.id + 'L') ? arts.get(t.id + 'L') : (await api('covers', {ids:[t.id], big:true}))[t.id];
      box.colors = await Artwork.readColors(url, summary.scenes.indexOf(t.id));
    } catch {
      box.colors = [];
    }
    if (box.isConnected) refresh();
  }
  return { panel, restore, choice, refresh, open };
})();
