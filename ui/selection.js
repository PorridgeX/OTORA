'use strict';

// Slots describe the range and its display order. Queue edits use versioned
// slots (duplicates are legal); library edits use the songs selected below.
const createSongSelection = () => ({items: new Set(), anchor: null});
const orderedSlots = owner => [...owner.selection.items].sort((a,b) => a - b);
const activeSongs = () => queueView || (view !== 'immersive' && list?.selection ? list : null);
function updateSelection(owner) {
  const isQueue = owner === queueView;
  const count = owner.selection.items.size;
  for (const el of $$(isQueue ? '.qrow' : '.song', owner.root)) {
    const picked = owner.selection.items.has(+(el.dataset.slot ?? el.dataset.row));
    el.classList.toggle('picked', picked);
    el.toggleAttribute('data-picked', picked);
  }
  if (isQueue) {
    $('.queueActions').innerHTML = count
      ? `<strong>已选 ${count} 首</strong><span class="spacer"></span>` +
        label('removeSelection', 'minus', '移出队列') + btn('deselect', 'x', '取消选择')
      : '';
    return;
  }
  const bar = $('.bar2', surface);
  $('.selectionActions', bar)?.remove();
  if (count) bar.insertAdjacentHTML('beforeend',
    `<div class="selectionActions"><strong>已选 ${count} 首</strong><span class="spacer"></span>` +
    label('batch.insertMany', 'list-start', '下一首播放', 'ink cut') +
    label('batch.appendMany', 'list-end', '加入队列') +
    label('batch.playlist', 'list-plus', '加入歌单') + btn('deselect', 'x', '取消选择') + '</div>');
  for (const button of $$('.selectionActions .action', bar)) button.title = button.textContent;
}
function clearSongSelection(owner = activeSongs()) {
  if (!owner) return false;
  if (owner.cancelDrag?.()) return true;
  if (!owner.selection.items.size) return false;
  owner.selection = createSongSelection();
  updateSelection(owner);
  return true;
}
function selectedRow(e) {
  const row = e.target.closest('.qrow,#results .song');
  if (!row) return [];
  const owner = row.classList.contains('qrow') ? queueView : list;
  if (!owner?.selection || !owner.root.contains(row)) return [];
  return [owner, +(row.dataset.slot ?? row.dataset.row)];
}
function invalidateSelection(owner) {
  clearSongSelection(owner);
  notify('列表顺序已更新，请重新选择曲目');
}
function captureSelection(owner) {
  if (owner === queueView) return;
  const s = owner.selection;
  const ids = new Map();
  for (const i of s.items) {
    const id = s.ids?.get(i) ?? owner.pages.get(Math.floor(i / 100))?.[i % 100]?.id;
    if (id != null) ids.set(i, id);
  }
  s.ids = ids;
  s.pending = null;
  if (ids.size === s.items.size) return;

  // An unloaded Shift range or Select All needs one ordered snapshot at the
  // time of the gesture. Do not resolve row numbers when applying it later.
  const indices = orderedSlots(owner);
  const current = () => owner === list && owner.selection === s && s.ids === ids;
  s.pending = api('selectedTracks', {opts:owner.opts, total:owner.total, indices}).then(found => {
    if (!current()) return;
    for (const [pos, index] of indices.entries()) {
      const observed = ids.get(index) ?? owner.pages.get(Math.floor(index / 100))?.[index % 100]?.id;
      if (!found[pos] || (observed != null && observed !== found[pos])) return invalidateSelection(owner);
      ids.set(index, found[pos]);
    }
  }, () => {
    if (current()) clearSongSelection(owner); // The bridge reports the error.
  });
}
function selectSongClick(e) {
  const [owner, i] = selectedRow(e);
  if (!owner) return false;
  const s = owner.selection;
  if (!e.ctrlKey && !e.shiftKey) {
    if (s.items.size && e.target.closest('[data-act=more]') && s.items.has(i)) return selectionMenu(e);
    clearSongSelection(owner);
    owner.selection.anchor = i;
    if (owner !== queueView) owner.selection.ids = new Map([[i, +e.target.closest('.song').dataset.id]]);
    return false;
  }
  e.preventDefault();
  if (e.shiftKey) {
    const from = s.anchor ?? i;
    if (!e.ctrlKey) s.items.clear();
    for (let n = Math.min(i, from); n <= Math.max(i, from); n++) s.items.add(n);
    s.anchor = from;
  } else {
    if (s.items.has(i)) s.items.delete(i);
    else s.items.add(i);
    s.anchor = i;
  }
  captureSelection(owner);
  updateSelection(owner);
  return true;
}
function songSelectionKey(e) {
  const owner = activeSongs();
  if (!owner?.total) return false;
  if (e.ctrlKey && e.code === 'KeyA') {
    e.preventDefault();
    owner.selection.items = new Set(Array.from({length:owner.total}, (_,i) => i));
    owner.selection.anchor = 0;
    captureSelection(owner);
    updateSelection(owner);
    return true;
  }
  if (owner === queueView && owner.selection.items.size && ['Delete','Backspace'].includes(e.key)) {
    e.preventDefault();
    if (!e.repeat) actions.removeSelection();
    return true;
  }
  return false;
}
function selectionMenu(e) {
  const [owner, i] = selectedRow(e);
  if (!owner?.selection.items.has(i)) return false;
  const count = owner.selection.items.size;
  const options = owner === queueView ? [
    ['minus', '移出队列（' + count + ' 首）', actions.removeSelection],
  ] : [
    ['list-start', '下一首播放（' + count + ' 首）', () => batchTracks('insertMany')],
    ['list-end', '加入队列', () => batchTracks('appendMany')],
    ['list-plus', '添加到歌单', () => batchTracks('playlist')],
  ];
  pop(null, [...options, ['x', '取消选择', () => clearSongSelection(owner)]], e);
  return true;
}
async function batchTracks(action) {
  const owner = list;
  const s = owner?.selection;
  if (!s?.items.size) return;
  const snapshot = s.ids;
  if (s.pending) await s.pending;
  if (owner !== list || owner.selection !== s || s.ids !== snapshot || view === 'immersive') return;
  const ids = orderedSlots(owner).map(i => snapshot.get(i));
  if (action === 'playlist') return pickPlaylist(ids);
  await command('changeQueue', {action, value:ids});
  if (owner === list && owner.selection === s && s.ids === snapshot) clearSongSelection(owner);
  notify(action === 'insertMany' ? `接下来播放 ${ids.length} 首` : `已加入队列 · ${ids.length} 首`);
}
async function insertAlbum(album, releaseKey) {
  const empty = !state.count;
  await command('insertAlbum', {album, ...(releaseKey ? {releaseKey} : {}), version: state.queueVersion});
  notify(empty ? '已载入专辑 · ' + album : '当前曲目播完后插播《' + album + '》');
}

Object.assign(actions, {
  batch: (_el, _t, key) => batchTracks(key),
  insertAlbum: () => insertAlbum(page.opts.album, page.opts.releaseKey),
  deselect: () => clearSongSelection(),
  removeSelection: () => command('changeQueue', {
    action: 'removeMany', value: orderedSlots(queueView), version: queueView.version,
  }),
  saveQueue() {
    const {version, total} = queueView;
    modal('队列保存为歌单', field('name', '歌单名称', '', 'text', 'required autofocus maxlength="80"') +
      `<p>按当前队列顺序保存 ${total} 首，重复曲目仅保留第一次出现的位置。</p>`,
      '保存', async ({name}) => {
        const row = await api('playlist', {action:'saveQueue', name, version});
        notify(`已保存到《${row.name}》 · ${row.count} 首`);
        await refresh(surface.className === 'playlists');
      }, 'narrow');
  },
});

// Capture on the scrolling surface so recycling a row never drops a drag.
function setupQueueActions(q) {
  const root = q.root;
  updateSelection(q);
  let drag, frame;
  function move() {
    const r = root.getBoundingClientRect();
    const y = drag.y - r.top;
    const velocity = y < 32 ? y - 32 : y > r.height - 32 ? y - r.height + 32 : 0;
    if (velocity) root.scrollTop += clamp(velocity * .42, -22, 22);
    drag.to = clamp(Math.round((root.scrollTop + y) / queueHeight), 0, q.total);
    drag.guide.style.top = Math.max(0, drag.to * queueHeight - 3) + 'px';
    drag.badge.style.top = clamp(drag.y - 15, r.top, r.bottom - 30) + 'px';
    drag.badge.style.left = clamp(drag.x + 12, r.left, r.right - 105) + 'px';
    if (velocity) frame = requestAnimationFrame(move);
  }
  q.cancelDrag = () => {
    if (!drag) return false;
    cancelAnimationFrame(frame);
    const {id, guide, badge} = drag;
    drag = null;
    guide?.remove();
    badge?.remove();
    root.classList.remove('dragging');
    if (root.hasPointerCapture(id)) root.releasePointerCapture(id);
    return true;
  };
  root.ondragstart = e => e.preventDefault();
  root.onpointerdown = e => {
    const row = e.target.closest('.qrow');
    if (!row || drag || e.button !== 0 || e.ctrlKey || e.shiftKey || e.target.closest('.ib')) return;
    drag = {i:+row.dataset.slot, x:e.clientX, y:e.clientY, id:e.pointerId};
  };
  root.onpointermove = e => {
    if (!drag || e.pointerId !== drag.id) return;
    if (!(e.buttons & 1)) return q.cancelDrag();
    if (!drag.guide) {
      if (Math.hypot(drag.x - e.clientX, drag.y - e.clientY) < 5) return;
      root.setPointerCapture(drag.id);
      if (!q.selection.items.has(drag.i)) {
        q.selection = {items:new Set([drag.i]), anchor:drag.i};
        updateSelection(q);
      }
      drag.indices = orderedSlots(q);
      root.classList.add('dragging');
      drag.guide = document.createElement('div');
      drag.guide.className = 'dropGuide';
      q.space.append(drag.guide);
      drag.badge = document.createElement('div');
      drag.badge.className = 'dragBadge';
      drag.badge.textContent = '移动 ' + drag.indices.length + ' 首';
      document.body.append(drag.badge);
    }
    drag.x = e.clientX;
    drag.y = e.clientY;
    cancelAnimationFrame(frame);
    move();
  };
  root.onpointerup = e => {
    if (!drag || e.pointerId !== drag.id) return;
    const {indices, to} = drag;
    q.cancelDrag();
    if (!indices) return;
    const r = root.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) return;
    command('changeQueue', {action:'move', version:q.version, value:{indices, to}});
  };
  root.onpointercancel = root.onlostpointercapture = q.cancelDrag;
  root.onpointerleave = () => { if (!drag?.guide) q.cancelDrag(); };
}
