'use strict';

// One scroll surface. Only the visible slots and a few neighbours own DOM nodes.
const queueHeight = 62, queueBatch = 64;
let queueView;
const queueResize = new ResizeObserver(() => paintQueue());

function releaseQueue() {
  if (!queueView) return;
  queueView.cancelDrag?.();
  queueResize.disconnect();
  queueView.root.onscroll = null;
  for (const art of $$('.art', queueView.root)) artWatch?.unobserve(art);
  queueView = null;
}
function closeQueue() {
  releaseQueue();
  hide('#drawer');
}
function openQueue(center = true) {
  const scroll = queueView?.root.scrollTop || 0, total = state.count;
  releaseQueue();
  const drawer = $('#drawer');
  // Keep the outgoing skin until the drawer has slid offscreen, even on navigation.
  drawer.classList.toggle('glass', document.body.classList.contains('ambientView'));
  drawer.innerHTML = `<div class="dialogHead"><i class="slashes"></i><h2>播放队列</h2><small>${total}</small>
    <span class="spacer"></span>${total ? btn('saveQueue', 'save', '队列保存为歌单') + btn('locateQueue', 'list-restart', '定位当前曲目') + btn('clearQueue', 'trash-2', '清空队列') : ''}
    ${btn('queue', 'x', '关闭')}</div>
    ${total ? '<div class="queueActions"></div>' : ''}
    <div class="queueList" tabindex="0" aria-label="播放队列">
      ${total ? `<div class="queueSpace" role="list" style="height:${total * queueHeight}px;--queue-row:${queueHeight}px;--queue-index:${String(total).length}ch"></div>` : '<p>队列为空</p>'}
    </div>`;
  show('#drawer');
  const root = $('.queueList', drawer);
  queueView = {
    root, space: $('.queueSpace', root), total, index: state.index, version: state.queueVersion,
    selection: createSongSelection(), interludes: new Set(),
    pages: new Map(), pending: new Set(), rows: new Map(),
  };
  if (total) setupQueueActions(queueView);
  if (center) locateQueue();
  else root.scrollTop = scroll;
  root.onscroll = () => paintQueue();
  queueResize.observe(root);
  paintQueue();
}
function locateQueue() {
  const { root } = queueView;
  root.scrollTop = (state.index + .5) * queueHeight - root.clientHeight / 2;
}
function syncQueue(replaced) {
  const q = queueView;
  if (!q) return;
  // Follow playback only if the user was still looking at the old selection.
  const top = q.root.scrollTop, bottom = top + q.root.clientHeight;
  const visible = i => i * queueHeight >= top && (i + 1) * queueHeight <= bottom;
  const dragging = q.root.classList.contains('dragging');
  const follow = !dragging && visible(q.index) && !visible(state.index);
  if (replaced || q.total !== state.count || q.version !== state.queueVersion || q.index === state.index) {
    // Retiring a long interlude can move the next original slot far above
    // the viewport. A user browsing elsewhere keeps their scroll position.
    const retired = q.interludes.has(q.index) && state.count < q.total;
    return openQueue((replaced && !dragging) || (retired && follow));
  }
  if (follow) locateQueue();
  q.index = state.index;
  paintQueue(true);
}
async function loadQueueBatch(q, page) {
  if (q.pages.has(page) || q.pending.has(page) || q.pending.size >= 2) return;
  q.pending.add(page);
  try {
    const res = await api('queue', { offset: page * queueBatch, limit: queueBatch });
    if (q !== queueView || q.total !== res.total || q.version !== res.version) return;
    for (const i of res.interludes || []) q.interludes.add(i);
    q.pages.set(page, res.items);
    // Evict by distance, so a delayed response cannot displace visible slots.
    if (q.pages.size > 5) {
      const here = Math.floor(q.first / queueBatch);
      const farthest = [...q.pages.keys()].sort((a, b) => Math.abs(b - here) - Math.abs(a - here))[0];
      q.pages.delete(farthest);
    }
  } catch {
    return; // api() reports the failure. Retry on the next scroll, not in a loop.
  } finally {
    q.pending.delete(page);
  }
  paintQueue(true);
}
function paintQueue(force = false) {
  const q = queueView;
  if (!q?.total) return;
  const top = Math.floor(q.root.scrollTop / queueHeight);
  const first = Math.max(0, top - 5);
  const end = Math.min(q.total, top + Math.ceil(q.root.clientHeight / queueHeight) + 6);
  if (!force && q.first === first && q.end === end) return;
  q.first = first;
  q.end = end;
  loadQueueBatch(q, Math.floor(top / queueBatch));
  const last = Math.floor(Math.min(q.total - 1, end + 8) / queueBatch);
  for (let page = Math.floor(Math.max(0, first - 8) / queueBatch); page <= last; page++)
    loadQueueBatch(q, page);

  for (const [i, row] of q.rows) {
    if (i >= first && i < end) continue;
    const art = $('.art', row);
    if (art) artWatch?.unobserve(art);
    row.remove();
    q.rows.delete(i);
  }
  let next = null;
  for (let i = end - 1; i >= first; i--) {
    let row = q.rows.get(i);
    if (!row) {
      row = document.createElement('div');
      row.className = 'qrow';
      row.dataset.slot = i;
      row.style.top = i * queueHeight + 'px';
      row.setAttribute('role', 'listitem');
      row.setAttribute('aria-posinset', i + 1);
      row.setAttribute('aria-setsize', q.total);
      q.space.insertBefore(row, next);
      q.rows.set(i, row);
    }
    next = row;
    row.classList.toggle('qcur', i === q.index);
    row.classList.toggle('picked', q.selection.items.has(i));
    row.setAttribute('aria-current', String(i === q.index));
    const batch = q.pages.get(Math.floor(i / queueBatch));
    if (!batch || row.hasChildNodes()) continue;
    // Store the context-menu track on the mounted row, not in the global track cache.
    const t = row.queueTrack = batch[i % queueBatch];
    if (t) row.dataset.id = t.id;
    row.innerHTML = `<button data-act="jump.${i}" ${t ? '' : 'disabled'}>
      <small class="qnum">${pad(i + 1)}</small>
      ${q.interludes.has(i) ? '<b class="interlude">插播</b>' : ''}
      ${t ? img(t.id) : ''}<span class="qinfo"><strong>${esc(t?.title ?? '曲目已失效')}</strong>
      <small>${esc(t?.artist)}</small></span></button>
      <span class="dragGrip" title="拖动调整顺序">${icon('grip-vertical', 16)}</span>
      ${btn('dequeue.' + i, 'x', '移出队列', '', 15)}`;
  }
  mountArts(q.space);
}
