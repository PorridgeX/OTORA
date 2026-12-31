'use strict';

// Keep layout preferences separate from query options and playback order.
function browseLayoutKey(tab, grouped) {
  if (page.playlist) return 'playlist';
  if (grouped) return tab;
  if (page.opts?.artist) return 'artistDetail';
  if (page.opts?.album) return 'albumDetail';
  if (page.opts?.folder) return 'folderDetail';
  if (page.search) return 'search';
  return view === 'library' ? 'songs' : view;
}
function layoutChoice(key, grouped) {
  return cfg.browseLayouts?.[key] || (grouped ? 'grid' : 'list');
}
function layoutSwitch(key, grouped) {
  const mode = layoutChoice(key, grouped);
  return `<div class="layoutSwitch" role="group" aria-label="显示方式">
    ${[['list', 'list', '列表'], ['grid', 'layout-grid', '大封面']].map(([value, glyph, name]) =>
      `<button type="button" data-act="layout.${value}" aria-pressed="${mode === value}"
        aria-label="${name}" title="${name}" disabled>${icon(glyph, 17)}</button>`).join('')}
  </div>`;
}

const browserResize = new ResizeObserver(() => {
  if (list?.root.isConnected && list.root.clientWidth) sizeBrowser(list);
});
function startBrowser(key, data) {
  browserResize.disconnect();
  const root = $(data.kind ? '#groups' : '#results');
  const layout = layoutChoice(key, !!data.kind);
  const buttons = $$('.layoutSwitch button', surface);
  buttons.forEach(b => b.disabled = false);
  root.innerHTML = data.total ? '<div id="space"></div>' : emptyView();
  list = {key, root, buttons, layout, seq: viewSeq, hover: 0, first: -1, ...data};
  if (!data.kind) list.selection = createSongSelection();
  sizeBrowser(list);
  root.onscroll = () => { if (list?.root === root) renderRows(); };
  browserResize.observe(root);
  root.dispatchEvent(new Event('scroll'));
}

let layoutSave = Promise.resolve();
actions.layout = (el, _track, layout) => {
  const l = list;
  if (!l || l.layout === layout) return;
  const anchor = browseAnchor(l);
  l.buttons.forEach(b => b.setAttribute('aria-pressed', String(b === el)));
  l.layout = layout;
  sizeBrowser(l, anchor);
  if (canMove()) {
    const space = $('#space', l.root) || l.root;
    space.getAnimations().forEach(a => a.cancel());
    space.animate([{opacity: .32, translate: '0 10px'}, {opacity: 1, translate: '0 0'}],
      {duration: 240, easing: 'cubic-bezier(.19,1,.22,1)'});
  }
  l.root.dispatchEvent(new Event('scroll'));
  // The bridge may complete writes out of order. Keep the UI immediate and
  // serialize snapshots so a rapid second switch wins on the next launch.
  const browseLayouts = {...cfg.browseLayouts, [l.key]: layout};
  cfg.browseLayouts = browseLayouts;
  layoutSave = layoutSave.then(() => api('config', {browseLayouts})).catch(() => {});
};

function browserTopIndex() {
  return list?.h ? Math.floor(list.root.scrollTop / list.h) * list.cols : 0;
}
function browseAnchor(l) {
  const first = browserTopIndex();
  // A grid row holds several items. Switching back should restore the same
  // item that was at the top of the list, even if it's in column three.
  return l.anchor >= first && l.anchor < first + l.cols ? l.anchor : first;
}
function scrollBrowserTo(index) {
  const l = list;
  if (!l?.total || !Number.isInteger(index) || index < 0 || index >= l.total) return;
  l.anchor = l.alphaTarget = l.hover = index;
  l.keyboard = false;
  l.root.scrollTop = Math.floor(index / l.cols) * l.h;
  renderRows();
  $$('.alphaTarget, .selected', l.root).forEach(el => el.classList.remove('alphaTarget', 'selected'));
  $(`[data-row="${index}"]`, l.root)?.classList.add('alphaTarget');
}

// Song and grouping views use the same scroll geometry in both modes.
// Reflow on resize and mode switches without requeries or jumping to the top.
function sizeBrowser(l, anchor) {
  const {root, total} = l;
  const grid = l.layout === 'grid';
  const columns = $('.columns', surface);
  if (columns) columns.hidden = grid;
  root.dataset.layout = l.layout;
  if (!total) return;
  const width = root.clientWidth;
  const height = root.clientHeight;
  if (anchor == null && l.width === width && l.height === height) return;
  const previous = l.h ? browseAnchor(l) : page.scroll ? page.topItem : 0;
  const gap = width < 760 ? 14 : 22;
  const minSize = portraitWindow.matches ? 164 : width < 600 && height < 220 ? 113 : width < 760 ? 137 : 173;
  const cols = grid ? Math.max(1, Math.floor((width + gap) / (minSize + gap))) : 1;
  const side = (width + gap) / cols - gap;
  const h = grid ? Math.ceil(side) + 78 : parseFloat(getComputedStyle(root).getPropertyValue('--row'));
  Object.assign(l, {width, height, cols, side, h, grid, pitch:side + gap});
  const space = $('#space', root);
  space.style.height = Math.ceil(total / cols) * h + 'px';
  space.style.setProperty('--cover-size', side + 'px');
  const index = l.anchor = anchor ?? previous;
  root.scrollTop = index == null ? page.scroll || 0 : Math.floor(index / cols) * h;
  renderRows(true);
}

function songCover(t) {
  const title = esc(t.title), artist = esc(t.artist);
  return `<button class="cardCover" data-act="song" title="播放 ${title}">
      ${img(t.id, '', list.side)}<time>${clock(t.duration)}</time>
      <i class="levels"><b></b><b></b><b></b><b></b></i>
      <i class="playCard cut">${icon('play', 17, true)}</i>
    </button>
    <div class="cardDetails">
      <button data-act="audioInfo" title="音频信息 · ${esc(t.format)}">${t.missing ? '失效' : rank(t)}</button>
      <button data-act="album" title="查看专辑 · ${esc(t.album)}">${icon('disc-3', 16)}</button>
    </div>
    <div class="cardCaption">
      <button class="cardTitle" data-act="song" title="${title}">${title}</button>
      <button class="jump" data-act="artist" title="${artist}">${artist}</button>
      ${btn('fav', 'heart', t.favorite ? '取消喜欢' : '喜欢', t.favorite ? 'liked' : '', 16, t.favorite)}
      ${btn('more', 'ellipsis', '更多操作', '', 16)}
    </div>`;
}
function groupArt(g, kind, grid = false) {
  if (g.system === 'favorites') return `<span class="art favoriteArt">${icon('heart', 24, true)}</span>`;
  if (usePortraits(kind)) return portrait(g.name, grid);
  if (g.coverId) return img(g.coverId, '', grid ? list.side : 0);
  const fallback = !grid && kind === 'folder' ? 'folder' : 'list-music';
  return `<span class="art">${icon(fallback, grid ? 40 : 20)}</span>`;
}
function groupRow(g, kind, index, action) {
  const name = esc(g.name);
  const type = kind === 'album' ? g.artist : kind === 'playlist'
    ? (g.system ? '系统歌单' : g.rules ? '智能歌单' : '歌单') : '';
  return `<button class="groupRow ${kind}" data-act="${action}" title="${name}">
    <small>${digits(index + 1)}</small>
    ${groupArt(g, kind)}
    <strong>${name}</strong>
    ${type ? `<span class="groupType">${esc(type)}</span>` : ''}
    <span class="groupTotal">${g.count} 首</span>
    ${kind !== 'artist' ? icon('chevron-right', 16) : ''}
  </button>${kind === 'artist' ? artistHeart(g, index) : ''}`;
}

// Keep only requests for the current viewport waiting. Existing bridge calls
// cannot be cancelled, but their replies must not evict the destination page.
function requestBrowserPages(l, from, to) {
  l.wanted = [];
  for (let n = Math.floor(from / 100); n * 100 < to; n++) l.wanted.push(n);
  const here = Math.floor(browserTopIndex() / 100);
  l.wanted.sort((a, b) => Math.abs(a - here) - Math.abs(b - here));
  l.pending = l.wanted.filter(n => !l.pages.has(n) && !l.loading.has(n));
  pumpBrowserPages(l);
}
function pumpBrowserPages(l) {
  if (l !== list || l.seq !== viewSeq) return;
  while (l.pending.length && l.loading.size < 2) {
    const n = l.pending.shift();
    l.loading.add(n);
    api('tracks', {...l.opts, offset:n * 100, limit:100, pageOnly:true}).then(({items}) => {
      if (l !== list || l.seq !== viewSeq || !l.wanted.includes(n)) return;
      const ids = l.selection.ids;
      if (ids && l.selection.items.size &&
          items.some((t, i) => ids.has(n * 100 + i) && ids.get(n * 100 + i) !== t.id)) {
        invalidateSelection(l);
      }
      l.pages.set(n, items);
      if (l.pages.size > Math.max(8, l.wanted.length)) {
        const here = l.wanted[0];
        const spare = [...l.pages.keys()].filter(page => !l.wanted.includes(page));
        spare.sort((a, b) => Math.abs(b - here) - Math.abs(a - here));
        l.pages.delete(spare[0]);
      }
      l.first = -1;
      renderRows();
    }, () => {
      // The bridge reports the error. Retry on a later scroll.
    }).finally(() => {
      l.loading.delete(n);
      pumpBrowserPages(l);
    });
  }
}
function browserItem(l, i) {
  const row = document.createElement('div');
  if (l.groups) {
    const g = l.groups[i];
    row.className = 'groupItem' + (!l.grid && l.kind === 'artist' ? ' artistTile' : '');
    const action = g.system || 'group.' + (l.kind === 'playlist' ? i - 1 : i);
    row.innerHTML = l.grid ? tile(g, l.kind, i, action) : groupRow(g, l.kind, i, action);
    if (l.kind === 'folder') {
      row.classList.add('folderItem');
      row.insertAdjacentHTML('beforeend', `<button type="button" class="excludeFolder" data-act="excludeFolder.${i}"
        aria-label="排除文件夹 ${esc(g.name)}" title="排除文件夹">${folderMinus}<span>排除</span></button>`);
    }
  } else {
    const n = Math.floor(i / 100);
    if (!l.pages.has(n)) return null;
    const t = remember(l.pages.get(n)[i % 100]);
    if (!t) return null;
    row.className = 'song' + (t.id === track?.id ? ' current' : '');
    row.dataset.id = t.id;
    row.innerHTML = l.grid ? songCover(t) : songRow(t, i);
    if (playbackCollection(l.opts)) {
      const hint = `从《${t.title}》开始，按顺序播完当前列表后继续原队列`;
      for (const button of $$('[data-act="song"]', row)) button.title = button.ariaLabel = hint;
    }
  }
  row.dataset.row = i;
  row.classList.toggle('picked', !!l.selection?.items.has(i));
  row.classList.toggle('selected', !!l.keyboard && l.hover === i);
  row.classList.toggle('alphaTarget', l.alphaTarget === i);
  row.style.top = Math.floor(i / l.cols) * l.h + 'px';
  if (l.grid) row.style.left = (i % l.cols) * l.pitch + 'px';
  return row;
}

function renderRows(force = false) {
  const l = list;
  if (!l?.total || l.seq !== viewSeq) return;
  const {root, total, h, cols} = l;
  const top = Math.floor(root.scrollTop / h);
  page.scroll = root.scrollTop;
  page.topItem = l.anchor = browseAnchor(l);
  const extra = l.grid ? 1 : 6;
  const from = Math.max(0, top - extra) * cols;
  if (!force && l.first === from) return;
  l.first = from;
  const to = Math.min(total, from + (Math.ceil(root.clientHeight / h) + 2 * extra + 1) * cols);
  if (l.pages) requestBrowserPages(l, from, to);
  const space = $('#space', root);
  // Retain visible DOM nodes while scrolling, including decoded artwork and focus.
  for (const el of [...space.children]) {
    const i = +el.dataset.row;
    if (!force && i >= from && i < to) continue;
    const art = $('.art', el);
    if (art?.hasAttribute('data-portrait')) unmountPortrait(art);
    else if (art) artWatch?.unobserve(art);
    el.remove();
  }
  let next = space.firstElementChild;
  for (let i = from; i < to; i++) {
    if (next && +next.dataset.row === i) {
      next = next.nextElementSibling;
      continue;
    }
    const item = browserItem(l, i);
    if (item) space.insertBefore(item, next);
  }
  if (usePortraits(l.kind)) mountPortraits(space);
  else mountArts(space);
  if (l.pages && tracks.size > 2200) {
    tracks.clear();
    l.pages.forEach(rows => rows.forEach(remember));
    shelfData.forEach(remember);
    remember(track);
  }
}

function browseKey(e) {
  const l = list;
  if (!l.total || e.ctrlKey || e.altKey || e.metaKey) return false;
  const step = {ArrowUp:-l.cols, ArrowDown:l.cols, ArrowLeft:-1, ArrowRight:1}[e.key];
  if (e.key === 'Enter' && l.keyboard && e.target === l.root) {
    e.preventDefault();
    const item = $(`[data-row="${l.hover}"] [data-act]`, l.root);
    item?.click();
    return true;
  }
  if (!step || (['ArrowLeft', 'ArrowRight'].includes(e.key) && (!l.grid || !l.keyboard))) return false;
  e.preventDefault();
  const topIndex = browserTopIndex();
  if (l.hover < topIndex || l.hover >= topIndex + l.cols * Math.ceil(l.root.clientHeight / l.h))
    l.hover = topIndex;
  l.hover = clamp(l.hover + step, 0, l.total - 1);
  l.keyboard = true;
  l.root.focus({preventScroll:true});
  const top = Math.floor(l.hover / l.cols) * l.h;
  l.root.scrollTop = clamp(l.root.scrollTop, Math.min(top, top - l.root.clientHeight + l.h), top);
  renderRows();
  $$('.selected', l.root).forEach(el => el.classList.remove('selected'));
  $(`[data-row="${l.hover}"]`, l.root)?.classList.add('selected');
  return true;
}
