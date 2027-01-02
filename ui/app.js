'use strict';
const $ = (q, scope = document) => scope.querySelector(q),
  $$ = (q, scope = document) => [...scope.querySelectorAll(q)];
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const pad = (n, d = 2) => String(n).padStart(d, '0');
const clock = (s) => {
  s = Math.max(0, Math.floor(s || 0));
  return (s >= 3600 ? Math.floor(s / 3600) + ':' : '') + pad(Math.floor(s / 60) % 60) + ':' + pad(s % 60);
};
const spanTime = (s) =>
  s >= 3600
    ? `${Math.floor(s / 3600)} 小时 ${Math.floor((s % 3600) / 60)} 分${''}`
    : s >= 60
      ? `${Math.floor(s / 60)} 分 ${Math.floor(s % 60)} 秒`
      : `${Math.floor(s)} 秒`;
const clamp = (v, min = 0, max = 1) => Math.max(min, Math.min(max, v));
const icon = (name, size = 18, filled = false) =>
  `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${filled ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icons[name] || ''}</svg>`;
const btn = (act, ico, title, cls = '', size = 18, fill = false) =>
  `<button type="button" class="ib ${cls}" data-act="${act}" title="${esc(title)}" aria-label="${esc(title)}">${icon(ico, size, fill)}</button>`;
const label = (act, ico, title, cls = 'line') =>
  `<button type="button" data-act="${act}" class="action ${cls}">${ico ? icon(ico, 17) : ''}${esc(title)}</button>`;
const hide = (q) => ($(q).hidden = true),
  show = (q) => ($(q).hidden = false);
let cfg,
  summary,
  state,
  track,
  view = 'home',
  homeLyrics = false,
  page = {},
  historyStack = [],
  viewSeq = 0,
  lyrics = {},
  arts = new Map(),
  tracks = new Map(),
  visual = {},
  samples = [],
  scanDone = -1;
let list = null,
  playingTime = 0,
  stamp = 0,
  clockFloor = 0,
  scrub = null,
  pendingSeek = null,
  timerMsg,
  searchTimer,
  pendingCommand = 0,
  canvasDirty = true;
const actions = {},
  main = $('#screen'),
  surface = $('#surface'),
  listening = $('#listening'),
  nav = $('#nav'),
  finder = $('#finder'),
  searchInput = $('#search'),
  searchToggle = $('#searchToggle');
function notify(message, ms = 2700) {
  clearTimeout(timerMsg);
  $('#notice').textContent = message;
  show('#notice');
  timerMsg = setTimeout(() => hide('#notice'), ms);
}
async function api(op, params = {}) {
  const r = await window.pywebview.api.invoke(op, params);
  if (r.error) {
    notify(r.error, 4700);
    throw Error(r.error);
  }
  return r.data;
}
const remember = (t) => {
  if (t) tracks.set(t.id, t);
  return t;
};
const trackDuration = () => track?.duration || state?.duration || 0;
// Buffering after a seek stops the audio clock without changing the next
// button action. Conversely a pause fade advances the clock after the click.
const playRequested = s => s?.playRequested ?? !!s?.playing;
const clockRunning = s => !!(s?.playing || s?.fadingOut);
const reduceGraphics = () => cfg.adaptiveGpu !== false && !!state?.gpuBusy;
const visualsPaused = () => !!cfg.pauseVisuals && !!state?.gpuBusy;
const analysisPaused = () => !!cfg.deferAnalysis && !!state?.gpuBusy;
const playbackTime = (now) =>
  Math.min(
    trackDuration() || 1e9,
    Math.max(clockFloor, playingTime + (clockRunning(state) ? clamp((now - stamp) / 1000, 0, 0.55) : 0)),
  );
const currentTime = () => scrub?.position ?? pendingSeek?.position ?? playbackTime(performance.now());
const digits = (n) => pad(n, 3);
// true is reserved for full-resolution sleeves and their animated counterparts.
// Browsers supply a width hint so a cached grid can paint before layout is known.
const artSizes = {S: 128, M: 320, H: 480, L: 760};
const artTier = px => px <= 128 ? 'S' : px <= 320 ? 'M' : px <= 480 ? 'H' : 'L';
const artQueue = new Map(); // live element -> requested id + tier
let artTimer, artHidden = false, artGeneration = 0, artPixels = 0;
function cachedArt(key) {
  const url = arts.get(key);
  if (url) {
    arts.delete(key);
    arts.set(key, url);
  }
  return url;
}
function cacheArt(key, url) {
  // Retain only URLs. Bound the working set by rendition cost as well as count.
  const pixels = k => arts.get(k) ? artSizes[k.at(-1)] ** 2 : 0;
  artPixels -= pixels(key);
  arts.delete(key);
  arts.set(key, url || null);
  artPixels += pixels(key);
  for (const old of arts.keys()) {
    if (arts.size <= 512 && artPixels <= 24 * 1024 * 1024) break;
    if (old === track?.id + 'L') continue;
    artPixels -= pixels(old);
    arts.delete(old);
  }
}
function img(id, cls = '', side = 0) {
  const key = id + (side === true ? 'L' : artTier(side * devicePixelRatio));
  const url = !artHidden || side === true ? cachedArt(key) : null;
  return `<span class="art ${cls}" data-art="${key}"${side === true ? '' : ' data-fit-art'}>${icon('audio-lines', 27)}${url ? `<img draggable="false" src="${esc(url)}">` : ''}</span>`;
}
function requestArt(el, key) {
  if (artQueue.get(el) === key) return;
  artQueue.delete(el);
  if (el.dataset.art !== key) el.dataset.art = key;
  // Re-entering the viewport need not reload a retained virtual row, even
  // after its URL has been evicted or its size changed within the same tier.
  if (el.renderedArt === key && el.artGeneration === artGeneration) return;
  if (arts.has(key)) applyArt(key, el);
  else if (key === track?.id + 'L') warmCover(track.id);
  else {
    artQueue.set(el, key);
    if (!artTimer) artTimer = setTimeout(loadArts, 12);
  }
}
const artWatch = (() => {
  // Only measure thumbnails in or just outside the viewport. Device pixels
  // track per-monitor DPI changes without forcing a layout on each scroll.
  const sizes = new ResizeObserver(entries => {
    for (const e of entries) {
      const el = e.target, key = el.dataset.art;
      if (artHidden || !el.isConnected || !key) continue;
      // Some hosts expose the outer display's scale in devicePixelContentBoxSize
      // even when the WebView itself is zoomed. Use the page's CSS pixel ratio.
      const px = Math.max(e.contentRect.width, e.contentRect.height) * devicePixelRatio;
      if (px > 0) requestArt(el, key.slice(0, -1) + artTier(px));
    }
  });
  const observer = new IntersectionObserver(entries => {
    for (const {target: el, isIntersecting} of entries) {
      if (artHidden || !el.isConnected || !isIntersecting || !el.dataset.art) {
        artQueue.delete(el);
        sizes.unobserve(el);
        if (!el.isConnected || !el.dataset.art) observer.unobserve(el);
      } else if (el.hasAttribute('data-fit-art')) {
        sizes.observe(el, {box: 'device-pixel-content-box'});
      } else {
        requestArt(el, el.dataset.art);
      }
    }
  }, {rootMargin: '96px', scrollMargin: '96px'});
  return {
    observe(el) { observer.observe(el); },
    unobserve(el) {
      artQueue.delete(el);
      observer.unobserve(el);
      sizes.unobserve(el);
    },
    disconnect() {
      observer.disconnect();
      sizes.disconnect();
      artQueue.clear();
      for (const el of $$('[data-art][data-seen]')) delete el.dataset.seen;
    },
  };
})();
function setArtActivityLevel(level) {
  const hidden = level === 'hidden';
  if (artHidden === hidden) return;
  artHidden = hidden;
  if (hidden) artWatch.disconnect();
  else mountArts();
  Artwork.syncPrint();
}
function mountArts(scope = document) {
  if (artHidden) return;
  for (const el of $$('[data-art]:not([data-seen])', scope)) {
    el.dataset.seen = 1;
    const key = el.dataset.art;
    if (!el.hasAttribute('data-fit-art') && (arts.has(key) || key === track?.id + 'L'))
      requestArt(el, key);
    else artWatch.observe(el);
  }
}
function applyArt(k, el) {
  el.renderedArt = k;
  el.artGeneration = artGeneration;
  const u = cachedArt(k);
  if (u) {
    const current = el.querySelector(':scope > img:not(.printHD,.mixIncoming)');
    if (!current) el.insertAdjacentHTML('afterbegin', `<img src="${esc(u)}" draggable="false">`);
    else if (current.getAttribute('src') !== u) current.src = u;
  }
  const scene = summary.scenes.indexOf(parseInt(k));
  if (!u && scene >= 0) {
    el.style.backgroundImage = 'url(covers.png)';
    el.style.backgroundSize = '302%';
    el.style.backgroundPosition = `${(scene % 3) * 50}% ${~~(scene / 3) * 50}%`;
    el.replaceChildren();
  }
  const header = el.closest('.collection.album');
  if (!header || !el.closest('.collectionArt') || header.coverKey === k) return;
  header.coverKey = k;
  header.accent = null;
  syncAccent();
  const image = $('img', el);
  const accept = color => {
    if (!header.isConnected || !el.isConnected || header.coverKey !== k) return;
    header.accent = color;
    syncAccent();
  };
  if (image) {
    const sample = () => accept(OtoraPalette.extract(image));
    if (image.complete) sample();
    else image.addEventListener('load', sample, {once: true});
  } else if (scene >= 0) {
    Artwork.readColors(null, scene).then(colors => accept(colors[0])).catch(() => {});
  }
}
async function loadArts() {
  const generation = artGeneration;
  const keys = new Set();
  try {
    // A small in-flight batch lets a fast scrollbar jump over the old requests.
    // Keep pending elements registered until the reply so duplicate covers join it.
    let tier;
    for (const [el, key] of artQueue) {
      if (!el.isConnected || el.dataset.art !== key) {
        artQueue.delete(el);
        continue;
      }
      tier ??= key.at(-1);
      if (key.endsWith(tier)) keys.add(key);
      if (keys.size >= (tier === 'S' ? 24 : 12)) break;
    }
    if (!keys.size || artHidden) return;
    const result = await api('covers', {size: artSizes[tier], ids: [...keys].map(k => parseInt(k))});
    if (generation !== artGeneration || artHidden) return;
    for (const [el, key] of artQueue) {
      if (!keys.has(key)) continue;
      artQueue.delete(el);
      if (!el.isConnected || el.dataset.art !== key) continue;
      if (!arts.has(key)) cacheArt(key, result[parseInt(key)]);
      applyArt(key, el);
    }
  } catch (err) {
    console.warn('Cover batch unavailable', err);
    for (const [el, key] of artQueue) if (keys.has(key)) artQueue.delete(el);
  } finally {
    artTimer = artQueue.size && !artHidden ? setTimeout(loadArts, 8) : null;
  }
}
// Portraits are keyed by the artist, never by a representative song. Keep
// their network-backed lookups off the local artwork queue.
function portrait(name, big = false) {
  const label = (name || '').trim();
  const known = label && !/^(未知艺术家|未知歌手|群星|<?unknown(?: artist)?>?|various artists)$/i.test(label);
  const initial = known && label.match(/[\p{L}\p{N}]/u)?.[0];
  const key = known ? `data-portrait="${esc(name)}"${big ? ' data-large' : ''}` : '';
  return `<span class="art artistPortrait" aria-hidden="true" ${key}>${
    initial ? `<b>${esc(initial)}</b>` : icon('user-round', 32)
  }</span>`;
}
const portraitCache = new Map(), visiblePortraits = new Set();
const portraitKey = el => (el.hasAttribute('data-large') ? 'L' : 'S') + el.dataset.portrait;
let portraitTimer, portraitLoading = false;
let artistPortraitsAvailable = true;
const usePortraits = kind => kind === 'artist' && artistPortraitsAvailable;
const portraitWatch = new IntersectionObserver(entries => {
  for (const {target, isIntersecting} of entries) {
    if (isIntersecting && target.isConnected) visiblePortraits.add(target);
    else visiblePortraits.delete(target);
  }
  schedulePortraits();
});
function unmountPortrait(el) {
  portraitWatch.unobserve(el);
  visiblePortraits.delete(el);
}
function showPortrait(el, key, url, fade) {
  unmountPortrait(el);
  const photo = new Image();
  photo.alt = '';
  photo.draggable = false;
  photo.hidden = true;
  if (fade) photo.className = 'reveal';
  photo.onload = () => {
    photo.hidden = false;
    // Sample the detail portrait once, never the banner duplicate or grid thumbnails.
    if (!el.isConnected || !el.closest('.collectionArt')) return;
    const entry = portraitCache.get(key);
    if (entry?.url !== url || 'accent' in entry) return;
    entry.accent = OtoraPalette.extract(photo);
    syncAccent();
  };
  photo.onerror = () => {
    photo.remove();
    if (portraitCache.get(key)?.url === url) {
      portraitCache.set(key, {after: Date.now() + 60000});
      if (el.isConnected && el.closest('.collectionArt')) syncAccent();
    }
  };
  photo.src = url;
  el.append(photo);
}
function mountPortraits(scope) {
  for (const el of $$('[data-portrait]', scope)) {
    if ($('img', el)) continue;
    const key = portraitKey(el);
    const url = portraitCache.get(key)?.url;
    if (url) showPortrait(el, key, url, false);
    else portraitWatch.observe(el);
  }
}
function refreshPortraits() {
  for (const [key, result] of portraitCache) if (!result.url) portraitCache.delete(key);
  schedulePortraits();
}
function schedulePortraits(delay = 32) {
  clearTimeout(portraitTimer);
  if (!portraitLoading && visiblePortraits.size && !artHidden && !document.hidden && view !== 'immersive')
    portraitTimer = setTimeout(loadPortraits, delay);
}
// Opening lyrics keeps the library mounted underneath it.
new MutationObserver(() => schedulePortraits()).observe(surface, {attributes: true, attributeFilter: ['inert']});
document.addEventListener('visibilitychange', () => schedulePortraits());
async function loadPortraits() {
  const now = Date.now(), names = new Set();
  let size, retry = Infinity;
  for (const el of visiblePortraits) {
    if (!el.isConnected) {
      unmountPortrait(el);
      continue;
    }
    const key = portraitKey(el);
    const item = portraitCache.get(key);
    if (item?.url) {
      showPortrait(el, key, item.url, true);
    } else if (item?.after > now) {
      if (item.pending) retry = Math.min(retry, item.after - now);
    } else {
      size ??= key[0];
      if (size === key[0] && names.size < 12) names.add(el.dataset.portrait);
    }
  }
  if (!names.size) {
    if (Number.isFinite(retry)) schedulePortraits(retry);
    return;
  }
  portraitLoading = true;
  const online = cfg.artistPhotos !== false;
  try {
    const data = await api('artistPortraits', {names: [...names], big: size === 'L', online}).catch(() => null);
    for (const name of names) {
      const key = size + name;
      const value = data?.[name];
      if (typeof value === 'string' && /^(?:file:\/\/\/|data:image\/jpeg;base64,)/i.test(value)) {
        portraitCache.set(key, {url: value});
      } else if (online === (cfg.artistPhotos !== false)) {
        const attempts = (portraitCache.get(key)?.attempts || 0) + 1;
        const pending = online && value === 'pending' && attempts <= 20;
        portraitCache.set(key, pending ?
          {attempts, pending, after: Date.now() + 1500} : {after: Date.now() + 300000});
      }
    }
    while (portraitCache.size > 300) portraitCache.delete(portraitCache.keys().next().value);
  } finally {
    // Re-evaluate live elements after every reply. Rows may have been
    // recycled or the user may already have moved to a different artist.
    portraitLoading = false;
    schedulePortraits(0);
  }
}
let swapNo = 0;
async function largeCoverURL(id) {
  const key = id + 'L', generation = artGeneration;
  if (!arts.has(key)) {
    const data = await api('covers', { big: true, ids: [id] });
    if ((track?.id !== id && visual.mix?.to !== id) || artGeneration !== generation) return null;
    cacheArt(key, data[id]);
    $$('[data-art="' + key + '"]').forEach((el) => applyArt(key, el));
  }
  return cachedArt(key);
}
function warmCover(id, handoff) {
  return Artwork.select(id, () => largeCoverURL(id), summary.scenes.indexOf(id), handoff);
}
async function changeTrack(id, ready, localLyrics) {
  const seq = ++swapNo;
  // Let a fast local/cache read land with the cover. A slow read never
  // extends the artwork deadline, and online matching stays independent.
  if (id && view === 'immersive') ready = Promise.allSettled([ready, localLyrics, fadeLyricsOut()]);
  if (id) await Promise.race([ready, new Promise((r) => setTimeout(r, 190))]);
  if (seq !== swapNo || track?.id !== id) return;
  const full = view === 'immersive';
  if (!full) matchLyricStyle();
  if (!full && view !== 'home') return;
  const mixed = !!$('#focus .mixOutgoing');
  const previous = $('#backprint > .mixIncoming') || $('#backprint > .printHD') || $('#backprint > :first-child');
  previous?.classList.remove('printHD');
  const prints = full && $$('.listenPrint > .printSource:first-child', listening);
  const photo = flight?.effect.target || (full ? $('#sleeve .large') : $('.albumHero .large'));
  stopFlight();
  if (surface.className === 'home') home(viewSeq, true);
  if (full) {
    // Retarget the skin when the new cover and score are ready, before paint.
    immersive(false, true);
    matchLyricStyle();
  }
  updateButtons();
  mountArts();
  canvasDirty = true;
  const cover = full ? $('#sleeve .large') : $('.albumHero .large');
  if (cover && canMove()) {
    dissolve(previous, $('#backprint'), 680);
    if (full) $$('.listenPrint', listening).forEach((holder, i) => dissolve(prints[i], holder, 680));
    dissolve(photo, cover, 460);
    if (full) revealTrackInfo($('#sleeve h1'), $('#sleeve p'), $('#sleeve .recordLabel'));
    else if (mixed) revealTrackInfo($('#focus h1'), $('#focus .credit'), $('#focus .format'), $('.cueLink'));
  }
}
const quality = (t) =>
  t?.online ? '<b>在线</b>' : t
    ? `<b>${esc(t.format)}</b>${t.bitDepth ? ' ' + t.bitDepth + ' bit' : ''} <em>/</em> ${+(t.sampleRate / 1000).toFixed(2)} kHz`
    : '';
const rank = (t) =>
  t?.lossless ? (t.bitDepth >= 24 && t.sampleRate >= 88200 ? 'Hi-Res' : '无损') : '标准';
let windowPending = false, windowRevision = 0;
function syncWindow(mode) {
  const full = !!mode.fullscreen;
  const max = !!mode.maximized && !full;
  const body = document.body;
  const key = full ? 'full' : max ? 'max' : 'normal';
  if (body.dataset.window === key) return;
  body.dataset.window = key;
  body.classList.toggle('fullscreen', full);
  body.classList.toggle('maximized', max);
  const control = (action, glyph, label, size) => {
    const button = $('[data-act="win.' + action + '"]');
    button.innerHTML = icon(glyph, size);
    button.setAttribute('aria-label', label);
    button.title = label;
    return button;
  };
  control('maximize', max ? 'copy' : 'square', max ? '向下还原' : '最大化', 14).hidden = full;
  control('fullscreen', full ? 'minimize' : 'maximize', (full ? '退出全屏' : '进入全屏') + ' · F11', 17)
    .setAttribute('aria-pressed', String(full));
  if (full && $('#bar').contains(document.activeElement)) document.activeElement.blur();
}
async function windowAction(action) {
  if (!['maximize', 'fullscreen', 'exitFullscreen'].includes(action)) return api('window', {action});
  if (windowPending || (action === 'maximize' && document.body.classList.contains('fullscreen'))) return;
  windowPending = true;
  try {
    const mode = await api('window', {action});
    if (mode) {
      // Ignore the window fields of audio polls sent before this response.
      windowRevision++;
      Object.assign(state, mode);
      syncWindow(mode);
    }
  } finally {
    windowPending = false;
  }
}
function setSearchOpen(open) {
  finder.classList.toggle('open', open);
  searchToggle.setAttribute('aria-expanded', String(open));
  const label = open ? '收起搜索' : searchInput.value ? '编辑搜索「' + searchInput.value + '」' : '搜索音乐';
  searchToggle.setAttribute('aria-label', label);
  searchToggle.title = label + (open ? ' · Esc' : ' · Ctrl + K');
  if (open) {
    searchInput.focus({ preventScroll: true });
    searchInput.select();
  }
}
function applySearch() {
  clearTimeout(searchTimer);
  const s = searchInput.value.trim();
  const keep = view === 'library' && !page.title && !page.playlist ? {tab: page.tab, quality: page.quality} : {};
  if (s) go('library', { ...keep, search: s }, view !== 'library' || !page.search);
  else if (page.search) go('library', keep, false);
}
function collapseSearch() {
  // Keep the applied filter available for editing, discarding any unfinished input.
  clearTimeout(searchTimer);
  searchInput.value = page.search || '';
  searchToggle.focus({ preventScroll: true });
  setSearchOpen(false);
}
let volumePending = false;
async function adjustVolume(volume, immediate = false) {
  cfg.volume = volume;
  updateVolume();
  // Coalesce frequent inputs but keep sending while scrolling. A mute click
  // during a write must win over previously queued wheel or slider changes.
  if (volumePending) return;
  volumePending = true;
  try {
    do {
      if (!immediate) await new Promise(resolve => setTimeout(resolve, 35));
      volume = cfg.volume;
      await api('config', {volume});
    } while (volume !== cfg.volume);
  } catch (err) {
    console.warn('Volume', err);
  } finally {
    volumePending = false;
  }
}
// Matching quadrilaterals let the two halves of the play triangle separate
// into pause bars. Keep the path mounted so a second click can reverse it.
const transportGlyph = {
  play: 'M5.8 3.5 L11.8 6.9 L11.8 17.1 L5.8 20.5 Z M11.8 6.9 L20.8 12 L20.8 12 L11.8 17.1 Z',
  pause: 'M5.4 3.5 L9.5 3.5 L9.5 20.5 L5.4 20.5 Z M14.5 3.5 L18.6 3.5 L18.6 20.5 L14.5 20.5 Z',
};
function buildChrome() {
  const tabs = [
    ['home', '播放台'],
    ['library', '音乐库'],
    ['online', '在线'],
    ['playlists', '歌单'],
    ['history', '最近播放'],
    ['stats', '统计'],
  ];
  new ResizeObserver(indicate).observe(nav);
  nav.innerHTML = tabs.map(([id, n]) => `<button data-act="${id}">${n}</button>`).join('');
  $('#tools').innerHTML =
    btn('miniToggle', 'picture-in-picture-2', '桌面迷你播放条') +
    btn('eq', 'sliders-vertical', '音频控制台') + btn('settings', 'settings', '偏好设置');
  $('#system').innerHTML =
    btn('win.fullscreen', 'maximize', '进入全屏 · F11', '', 17) +
    btn('win.minimize', 'minus', '最小化', '', 16) +
    btn('win.maximize', 'square', '最大化', '', 14) +
    btn('win.close', 'x', '关闭', '', 17);
  $('#sizing').innerHTML = ['w', 'e', 'n', 'nw', 'ne', 's', 'sw', 'se']
    .map((d, i) => `<b data-size="${i + 1}" class="${d}" style="cursor:${d}-resize">` + '</b>')
    .join('');
  searchToggle.innerHTML = icon('search', 19);
  searchToggle.onclick = () => finder.classList.contains('open') ? collapseSearch() : setSearchOpen(true);
  $('#searchClear').innerHTML = icon('x', 16);
  $('#searchClear').onclick = () => {
    searchInput.focus({ preventScroll: true });
    searchInput.value = '';
    applySearch();
  };
  finder.addEventListener('focusout', e => {
    if (!finder.contains(e.relatedTarget) && !searchInput.value.trim()) {
      searchInput.value = '';
      setSearchOpen(false);
    }
  });
  setSearchOpen(false);
  $('#transport').innerHTML =
    btn('shuffle', 'shuffle', '随机播放', '', 19) +
    btn('previous', 'skip-back', '上一首', '', 21, true) +
    '<button type="button" class="ib primary cut" data-act="toggle" aria-keyshortcuts="Space">' +
      '<svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="currentColor" ' +
        'stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path/></svg></button>' +
    btn('next', 'skip-forward', '下一首', '', 21, true) +
    btn('repeat', 'repeat', '列表循环');
  $('#utility').innerHTML =
    '<div id="volumeControl">' + btn('mute', 'volume-2', '静音', '', 19) +
      '<div id="volumePop"><span aria-hidden="true"></span>' +
      '<div class="volumeRail"><input id="volume" aria-label="音量" type="range" min="0" max="100">' +
      '<canvas aria-hidden="true" hidden></canvas></div></div></div>' +
    '<i class="vline"></i>' +
    btn('lyrics', 'captions', '沉浸歌词 · L / F', '', 21) +
    btn('queue', 'list-music', '播放队列 · Q', '', 21);
  bindDeckVolume();
  $('#volume').oninput = e => adjustVolume(e.target.valueAsNumber / 100);
  searchInput.oninput = (e) => {
    clearTimeout(searchTimer);
    if (!e.isComposing) searchTimer = setTimeout(applySearch, 180);
  };
  searchInput.addEventListener('compositionend', searchInput.oninput);
  const bar = $('#bar');
  const caption = e => !document.body.classList.contains('fullscreen') &&
    (e.target === bar || e.target.matches('#bar > .spacer, #nav, #tools, #system, #bar > .vline'));
  // Preserve clicks and double-clicks. After the initial movement, hand off
  // once to the shell so it owns the drag, monitor transitions and Snap.
  let drag;
  document.addEventListener('pointerdown', e => {
    if (!e.isPrimary) return;
    drag = e.button === 0 && caption(e) ? {id:e.pointerId, x:e.clientX, y:e.clientY} : null;
  });
  document.addEventListener('pointermove', e => {
    if (drag?.id !== e.pointerId) return;
    if (!(e.buttons & 1)) { drag = null; return; }
    if (Math.max(Math.abs(e.clientX - drag.x), Math.abs(e.clientY - drag.y)) < 3) return;
    drag = null;
    windowAction('drag');
  });
  for (const name of ['pointercancel', 'pointerup', 'blur'])
    window.addEventListener(name, () => { drag = null; });
  bar.ondblclick = e => { if (caption(e)) windowAction('maximize'); };
  $('#sizing').onpointerdown = (e) => {
    if (e.target.dataset.size) api('window', { action: 'size' + e.target.dataset.size });
  };
  syncWindow(state);
}
const timers = {};
function later(k, fn, ms = 80) {
  clearTimeout(timers[k]);
  timers[k] = setTimeout(fn, ms);
}
const channels = hex => hex.slice(1).match(/../g).map(c => parseInt(c, 16));
const mixChannels = (from, dest, t) => '#' + from.map((v, i) =>
  Math.round(v + (dest[i] - v) * t).toString(16).padStart(2, '0')).join('');
let signal, accentAnimation, accentTarget;
function syncAccent() {
  const root = document.documentElement;
  syncLyricTone();
  const artist = view === 'library' && page.opts?.artist;
  const portraitAccent = artist && portraitCache.get('L' + artist)?.accent;
  const album = view === 'library' && page.opts?.album;
  const header = album && $('.collection.album', surface);
  const temporary = portraitAccent || (header && header.albumName === album && header.accent);
  const to = temporary || (cfg.coverAccent && (AlbumColors.choice(track) || Artwork.accent)) || cfg.accent;
  AlbumColors.refresh();
  root.toggleAttribute('data-adaptive', !!(temporary || cfg.coverAccent));
  if (to === accentTarget && canMove()) return;
  accentTarget = to;
  cancelAnimationFrame(accentAnimation);
  function paint(value) {
    signal = value;
    root.style.setProperty('--signal', signal);
    canvasDirty = true;
  }
  if (!signal || !canMove() || to === signal) return paint(to);
  const from = channels(signal), dest = channels(to), start = performance.now();
  function animate(now) {
    if (!renderDue(now)) {
      accentAnimation = requestAnimationFrame(animate);
      return;
    }
    const progress = clamp((now - start) / 560);
    const t = progress * progress * (3 - 2 * progress);
    paint(mixChannels(from, dest, t));
    if (t < 1) accentAnimation = requestAnimationFrame(animate);
  }
  accentAnimation = requestAnimationFrame(animate);
}
function syncTheme() {
  const root = document.documentElement;
  root.classList.toggle('pureListening', !!cfg.pureListening);
  syncAccent();
  syncLyricTypography();
  root.dataset.theme = cfg.theme;
  root.dataset.font = cfg.font;
  root.dataset.density = cfg.density;
  root.classList.toggle('still', !cfg.motion);
  syncSmartMix();
  syncProgressStyle();
  if (!cfg.motion) {
    stopSkinChange();
    stopPageMotion();
  }
  canvasDirty = true;
  updateButtons();
}
async function configure(p) {
  if (Object.keys(p).some(pureLocked)) return;
  Object.assign(cfg, p);
  if (['adaptiveGpu','adaptiveFps','pauseVisuals','deferAnalysis','pureListening'].some(k => k in p)) syncRenderBudget();
  syncTheme();
  await api('config', p);
  if ('shuffle' in p) {
    if (!$('#drawer').hidden) await command('status', {}, true);
    renderDeskQueue();
  }
}
function updateButtons() {
  const set = (id, flag) => $$(`[data-act="${id}"]`).forEach((el) => el.classList.toggle('active', !!flag));
  set('shuffle', cfg.shuffle);
  set('repeat', cfg.repeat !== 'off');
  set('lyrics', view === 'immersive');
  set('queue', !$('#drawer').hidden);
  const rep = $('[data-act="repeat"]');
  rep.innerHTML = icon(cfg.repeat === 'one' ? 'repeat-1' : 'repeat', 18);
  rep.title = { off: '顺序播放', one: '单曲循环', all: '列表循环' }[cfg.repeat];
  updateVolume();
  const willPause = playRequested(state);
  const toggleTitle = willPause ? '暂停 · 空格' : '播放 · 空格';
  $$('[data-act="toggle"]:not(.action)').forEach((el) => {
    if (el.title === toggleTitle) return;
    const glyph = willPause ? 'pause' : 'play';
    el.title = toggleTitle;
    if (el.classList.contains('heroPlay')) {
      el.innerHTML = icon(glyph, 17, true) + (willPause ? '暂停播放' : '播放音乐') + icon('arrow-right', 19);
    } else {
      $('path', el).setAttribute('d', transportGlyph[glyph]);
      el.ariaLabel = toggleTitle;
    }
  });
  $$('.nowlike').forEach((el) => {
    el.hidden = !!track?.online;
    el.innerHTML = icon('heart', 20, track?.favorite);
    el.classList.toggle('liked', !!track?.favorite);
    el.title = track?.favorite ? '取消喜欢' : '我喜欢';
  });
  document.body.classList.toggle('playing', willPause);
  if (surface.className === 'online') OnlinePage.syncPlayback();
}
function updateVolume() {
  const v = $('#volume');
  v.value = Math.round(cfg.volume * 100);
  v.style.setProperty('--at', v.value + '%');
  $('#volumePop').style.setProperty('--level', v.value + '%');
  $('#volumePop span').textContent = v.value + '%';
  v.setAttribute('aria-valuetext', v.value + '%');
  const speaker = $('[data-act="mute"]');
  speaker.ariaLabel = cfg.volume > 0 ? '静音' : '取消静音';
  speaker.title = portraitWindow.matches ? '' : speaker.ariaLabel;
  const glyph = cfg.volume > 0 ? (cfg.volume > 0.5 ? 'volume-2' : 'volume-1') : 'volume-x';
  if (speaker.dataset.glyph !== glyph) {
    speaker.dataset.glyph = glyph;
    speaker.innerHTML = icon(glyph, 19);
  }
}
let refreshNo = 0;
async function refresh(redraw = false) {
  const serial = ++refreshNo;
  const data = await api('summary');
  if (serial !== refreshNo) return;
  summary = data;
  if (redraw) draw();
}
let restoringHome = null;
function rememberPage(route) {
  historyStack.push([route, page]);
  if (historyStack.length > 30) historyStack.shift();
}
function finishHomeRestore() {
  if (!restoringHome) return;
  const {params, push} = restoringHome;
  restoringHome = null;
  if (push) rememberPage(surface.className);
  page = params;
  view = 'home';
  draw(true);
}
function go(v, p = {}, push = true) {
  clearTimeout(searchTimer);
  hide('#menu');
  closeQueue();
  hide('#mask');
  if (v === 'immersive') {
    if (view !== v && track) toggleLyrics(true);
    return;
  }
  // The logo always lands on the desk. The navigation tab can still
  // restore a score the user left open when visiting the library.
  if (v === 'desk') {
    v = 'home';
    homeLyrics = false;
  } else if (surface.className === 'home') {
    homeLyrics = view === 'immersive' && !!track;
    if (v === 'home' && homeLyrics) return;
  }
  if (!track) homeLyrics = false;
  if (searchInput.value.trim() !== (p.search || '')) searchInput.value = p.search || '';
  if (!finder.classList.contains('open') || (!p.search && document.activeElement !== searchInput)) setSearchOpen(false);
  if (v === 'home' && homeLyrics) {
    // Keep the outgoing page and its cover in place until the score is opaque.
    // A reversal can still return to the same list, including its scroll position.
    restoringHome = {params: p, push};
    if (view !== 'immersive') toggleLyrics(true);
    else if (transition) selectView();
    else finishHomeRestore();
    return;
  }
  if (view === 'immersive') {
    // The home player has no thumbnail. Mount the destination before measuring
    // the flight so a tab click can also shrink the sleeve into the footer.
    if (v !== 'home' && surface.className === 'home') deckTrack(false);
    toggleLyrics(false, v !== 'home' || surface.className === 'home');
  }
  const previous = view, previousPage = page;
  const unchanged = v === view && JSON.stringify(p) === JSON.stringify(page);
  if (unchanged && surface.childElementCount && (v === 'home' || v === 'library')) {
    updateButtons();
    return;
  }
  if (push && !unchanged) rememberPage(view);
  view = v;
  page = p;
  const ready = draw();
  slidePage(previous, previousPage, push, ready);
  if (v === 'stats' || v === 'playlists') {
    // Show the last snapshot immediately. A late reply must never reclaim focus.
    const seq = viewSeq;
    const old = summary;
    refresh().then(() => {
      if (seq !== viewSeq || v !== view) return;
      if (v === 'stats' && JSON.stringify(old.stats) !== JSON.stringify(summary.stats)) statsPage();
      if (v === 'playlists' && (old.stats.favorites !== summary.stats.favorites ||
          JSON.stringify(old.playlists) !== JSON.stringify(summary.playlists))) {
        playlistPage();
        mountArts();
      }
    });
  }
}
function back() {
  if (view === 'immersive') return toggleLyrics(false);
  const target = historyStack.pop() || ['home', {}];
  go(...target, false);
}
// Measure both the fixed viewport and the unwrapped title. Changing the
// width, typeface or motion preference must also update a paused song.
let titlePan;
const deckTitleSize = new ResizeObserver(() => {
  titlePan?.cancel();
  titlePan = null;
  const title = $('#deckTrack strong > span');
  if (!title || !cfg.motion) return;
  const windowWidth = title.parentElement.clientWidth;
  const distance = title.offsetWidth - windowWidth;
  if (windowWidth <= 0 || distance <= 1) return;
  const pause = 1200, duration = Math.max(1100, distance * 1000 / 24) + pause * 2;
  const end = 'translateX(-' + distance + 'px)';
  titlePan = title.animate([
    {transform:'none'}, {transform:'none', offset:pause / duration},
    {transform:end, offset:1 - pause / duration}, {transform:end},
  ], {duration, direction:'alternate', iterations:Infinity});
  if (reduceGraphics()) titlePan.pause();
});
function deckTrack(onHome = surface.className === 'home') {
  let box = $('#deckTrack');
  const key = track && JSON.stringify([track.id, track.title, track.artist]);
  if (track && !onHome && box?.dataset.key === key) return;
  // A skip during collapse must not land the old cover on a new thumbnail.
  if (view !== 'immersive' && flight && flight.effect.target.dataset.art !== track?.id + 'L') stopFlight();
  deckTitleSize.disconnect();
  titlePan?.cancel();
  titlePan = null;
  if (!track || onHome) return box?.remove();
  if (!box) {
    $('#deck').insertAdjacentHTML('afterbegin',
      '<button id="deckTrack" data-act="lyrics" aria-controls="listening"></button>');
    box = $('#deckTrack');
  }
  const previous = $('.art', box);
  box.dataset.key = key;
  box.setAttribute('aria-expanded', String(view === 'immersive'));
  box.title = ['切换歌词', track.title, track.artist].filter(Boolean).join(' · ');
  box.setAttribute('aria-label', box.title);
  box.innerHTML = img(track.id, '', true) +
    `<span><strong><span>${esc(track.title)}</span></strong><small>${esc(track.artist)}</small></span>`;
  deckTitleSize.observe($('strong', box));
  deckTitleSize.observe($('strong > span', box));
  // A thumbnail mounted ahead of a browser draw will be observed by draw()
  // after it disconnects the outgoing page's artwork observer.
  if (surface.className !== 'home') mountArts(box);
  if (previous && canMove()) {
    dissolve(previous, $('.art', box), 410);
    revealTrackInfo($('strong', box), $('small', box));
  }
}
async function draw(keepLyrics = false) {
  discardStagedScore();
  const overlay = view === 'immersive' && !!track;
  if (view === 'immersive') view = surface.className || 'home';
  const seq = ++viewSeq;
  browserResize.disconnect();
  list = null;
  // A browser-bound flight lives above the footer, independent of #surface.
  const returning = view !== 'home' && listening.inert && flight?.effect.target.parentNode === document.body;
  if (!keepLyrics && !returning) stopFlight();
  Artwork.mount(null);
  artWatch?.disconnect();
  portraitWatch.disconnect();
  visiblePortraits.clear();
  clearTimeout(portraitTimer);
  if (!$('#drawer').hidden) openQueue(false);
  surface.className = view;
  if (!keepLyrics && !overlay) selectView();
  deckTrack();
  let ready;
  if (view === 'home') ready = home(seq);
  else if (view === 'online') OnlinePage.mount();
  else if (view === 'stats') statsPage();
  else if (view === 'playlists') playlistPage();
  else ready = library(seq);
  if (overlay || keepLyrics) {
    view = 'immersive';
    selectView();
    if (keepLyrics) $('.albumHero .large')?.remove();
    else immersive(false);
  }
  canvasDirty = true;
  updateButtons();
  mountArts();
  if (ready) await ready;
}
let shelfJob = 0, deskQueueJob = 0,
  shelfPage = 0,
  shelfTab = 'discover',
  shelfOpts = {},
  shelfData = [];
const widePoster = matchMedia('(min-width: 940px) and (min-height: 620px) and (aspect-ratio >= 1/1)');
function printTitle(title, format = esc) {
  // Keep a trailing edition or credit readable, but give the song top billing.
  const match = /^(.+?)(\s*(?:\([^()]+\)|（[^（）]+）|\[[^\[\]]+\]|【[^【】]+】))$/u.exec(title);
  return match ? format(match[1]) + '<span class="edition">' + format(match[2]) + '</span>' : format(title);
}
// Follow the same clock as the lyric sheet without mounting its word renderer.
function syncDeskCue(position) {
  if (!widePoster.matches || !track) return;
  const label = $('.cueLink strong', surface);
  if (!label) return;
  const time = position + (lyrics.offset || 0);
  const row = lyrics.synced && lyrics.lines?.[cueIndex(lyrics.lines, time)];
  const text = row?.text?.trim() || '展开歌词';
  if (label.textContent === text) return;
  if (label.textContent && canMove() && !scrub && !cfg.pureListening)
    label.animate([{opacity:.12, translate:'0 5px'}, {opacity:1, translate:'0 0'}],
      {duration:260, easing:'cubic-bezier(.2,.75,.2,1)'});
  label.textContent = text;
}
function home(seq, keepShelf = false) {
  const t = track,
    empty = !t,
    hasMusic = summary.stats.tracks > 0;
  const stage = `<div class="stage"${t ? ' data-act="immersive"' : ''}>
  <div class="slope" aria-hidden="true"><div id="backprint" data-id="${t?.id || ''}"></div></div>
  <div id="press"><button class="albumHero" data-act="${t ? 'immersive' : 'import'}" aria-label="${t ? '展开歌词' : '导入音乐'}" title="${t ? '展开歌词 · L / F' : '导入音乐'}">${t ? img(t.id, 'large', true) : '<span class="art large emptyMark">' + icon('audio-lines', 96) + '</span>'}<i>${icon(t ? 'captions' : 'folder-open', 18)}</i></button></div>
  ${t ? `<button class="cueLink" data-act="immersive" title="展开歌词 · L / F" aria-label="展开歌词">
    <span>${icon('captions', 16)}歌词</span><strong></strong>${icon('arrow-right', 18)}
  </button>` : ''}
  <canvas id="meter"></canvas>
  <section id="focus">
    <div class="eyebrow"><i class="slashes"></i>${t ? 'NOW PLAYING' : 'LOCAL MUSIC'}<span></span><strong class="indexRead">${t ? digits(state.index + 1) + ' / ' + digits(state.count) : ''}</strong></div>
    <h1 title="${esc(t?.title || 'OTORA')}"><b>${printTitle(t?.title || 'OTORA')}</b></h1>
    ${
      empty
        ? '<div class="credit">' +
          (hasMusic ? '播放队列已清空' : '拖入音乐文件或文件夹，开始聆听') +
          '</div>'
        : `<div class="credit"><button data-act="thisArtist" title="${esc(t.artist)}">${esc(t.artist)}</button><em>/</em><button data-act="thisAlbum" title="${esc(t.album)}">${esc(t.album)}</button></div>
    <button class="format" data-act="audioInfo" title="音频信息"><span>${rank(t)}</span>${quality(t)}${icon('chevron-right', 14)}</button>`
    }
    <div class="heroButtons">${empty ? (hasMusic ? label('library', 'library-big', '进入曲库', 'solid cut') + label('toggle', 'play', '播放全部') : label('import', 'folder-plus', '导入音乐', 'solid cut') + label('scenes', 'headphones', '声场测试')) : `<button class="heroPlay cut" data-act="toggle"></button>${btn('heart', 'heart', '我喜欢', 'nowlike boxed', 20)}${btn('trackMenu', 'ellipsis', '曲目选项', 'boxed', 22)}`}</div>
  </section>
 </div>
 `;
  const replace = keepShelf && $('.stage', surface);
  if (replace) replace.outerHTML = stage;
  else surface.innerHTML = stage + `<section class="shelf">
  <div class="discovery">
  <div class="shelfHeader"><button data-act="discover" class="${shelfTab === 'discover' ? 'under' : ''}">${icon('shuffle', 18)}随心听</button><button data-act="shelfRecent" class="${shelfTab === 'recent' ? 'under' : ''}">最近播放</button>
    <span class="spacer"></span>${btn('prevShelf', 'chevron-left', '上一组', 'mini', 15)}<small id="shelfNumber"></small>${btn('nextShelf', 'chevron-right', '下一组', 'mini', 15)}
  </div><div id="picks"></div></div>
  <aside class="deskQueue">
    <div class="queueHeading"><h2>${icon('list-music', 19)}播放队列</h2><span class="spacer"></span>
    <button data-act="queue">查看全部${icon('chevron-right', 15)}</button></div>
    <div id="queuePreview"></div>
  </aside>
 </section>`;
  if (!replace) portraitShelf();
  Artwork.mount($('#backprint'));
  const hero = $('.albumHero');
  hero.onpointermove = (e) => {
    if (!cfg.motion) return;
    const r = hero.getBoundingClientRect(),
      x = (e.clientX - r.left) / r.width,
      y = (e.clientY - r.top) / r.height;
    hero.style.setProperty('--az', (x - 0.5) * 8 + 'deg');
    hero.style.setProperty('--el', (0.5 - y) * 8 + 'deg');
  };
  fitTitle();
  syncDeskCue(currentTime());
  if (!replace) renderDeskQueue();
  if (!replace || shelfTab === 'recent') return renderShelf(seq);
}
// Anchor the preview at the current slot, sliding back near the end of the queue.
// Positions, not track IDs, distinguish repeated entries.
async function renderDeskQueue() {
  const box = $('#queuePreview');
  if (!box) return;
  const job = ++deskQueueJob;
  const { index, count } = state;
  const rows = widePoster.matches
    ? clamp(Math.round(box.clientHeight / clamp(innerHeight * .084, 54, 106)), 3, 10)
    : clamp(Math.round(box.clientHeight / 62), 3, 9);
  const offset = Math.max(0, Math.min(index, count - rows));
  const items = count > 1 ? (await api('queue', { offset, limit: rows })).items : track ? [track] : [];
  if (job !== deskQueueJob || !box.isConnected) return;
  box.style.setProperty('--rows', rows);
  box.innerHTML = items.slice(0, rows).map((t, i) => {
    const slot = offset + i, current = slot === index;
    if (!t) return '';
    remember(t);
    return `<button class="deskRow${current ? ' current' : ''}" data-id="${t.id}"
      data-act="${current ? 'song' : 'jump.' + slot}" title="${esc(t.title + ' · ' + t.artist)}">
      ${current ? '<i class="levels"><b></b><b></b><b></b><b></b></i>' : '<span>' + pad(slot + 1) + '</span>'}
      ${img(t.id)}<span class="qinfo"><strong>${esc(t.title)}</strong><small>${esc(t.artist)}</small></span>
      <time>${clock(t.duration)}</time></button>`;
  }).join('') || '<div class="emptyShelf">播放队列为空</div>';
  mountArts();
}
function fitTitle() {
  const t = $('#focus h1 b');
  if (!t) return;
  t.style.fontSize = '';
  t.classList.remove('wrapTitle');
  // Measure the actual ink before ellipsis and fractional glyph rounding.
  t.style.maxWidth = 'none';
  const size = parseFloat(getComputedStyle(t).fontSize);
  const width = t.parentElement.clientWidth - 3;
  if (t.offsetWidth > width)
    t.style.fontSize = Math.max(clamp(innerHeight * .029, 19, 28), Math.floor((size * width) / t.offsetWidth)) + 'px';
  const wrap = t.offsetWidth > width + 2;
  t.style.maxWidth = '';
  t.classList.toggle('wrapTitle', wrap);
}
async function renderShelf(seq = viewSeq) {
  const job = ++shelfJob;
  const grid = $('#picks');
  const gap = parseFloat(getComputedStyle(grid).columnGap);
  // Reserve the two lines under each square and fit whole covers at any aspect ratio.
  const side = widePoster.matches ? Math.max(82, grid.clientHeight - clamp(innerWidth * .025, 47, 56))
    : clamp(grid.clientHeight - 56, 112, 320);
  const n = Math.max(2, Math.ceil((grid.clientWidth + gap) / (side + gap)));
  const coverWidth = (grid.clientWidth + gap) / n - gap;
  const off = shelfPage * n;
  const opts = shelfTab === 'recent' ? { recent: true } : { missing: false };
  const result = await api(shelfTab === 'recent' ? 'tracks' : 'discover', {
    ...opts,
    offset: off,
    limit: n,
  });
  if (seq !== viewSeq || job !== shelfJob || !grid.isConnected) return;
  if (!result.items.length && shelfPage > 0) {
    shelfPage = 0;
    return renderShelf(seq);
  }
  shelfData = result.items;
  shelfOpts = opts;
  const pages = Math.max(1, Math.ceil(result.total / n));
  $('#shelfNumber').textContent = pad(shelfPage + 1) + ' / ' + pad(pages);
  $('#shelfNumber').dataset.pages = pages;
  $('#picks').style.setProperty('--cards', n);
  $('#picks').innerHTML =
    shelfData
      .map((t, i) => {
        remember(t);
        return `<button class="pick" data-act="pick" data-id="${t.id}" style="--i:${i}" title="${esc(t.title + ' · ' + t.artist)}">
          <span class="jacket">${img(t.id, '', coverWidth)}<time>${clock(t.duration)}</time><i class="cut">${icon('play', 17, true)}</i></span>
          <span><strong>${esc(t.title)}</strong><small><span>${esc(t.artist)}</span><b>${esc(t.format)}</b></small></span></button>`;
      })
      .join('') ||
    `<div class="emptyShelf">${shelfTab === 'recent' ? '还没有播放记录' : '导入本地音乐后，在这里随机发现曲目'}</div>`;
  mountArts();
}

const libraryTabs = { songs: '歌曲', album: '专辑', artist: '艺术家', folder: '文件夹' };
// Keep this scope out of saved playlists, the permanent library and the running queue.
let artistScope = null;
function groupTrackCount(groups) {
  const shared = new Set();
  let total = 0;
  for (const g of groups) {
    total += g.count;
    if (!g.sharedIds) continue;
    for (const id of g.sharedIds.split(',')) {
      if (shared.has(id)) total--;
      else shared.add(id);
    }
  }
  return total;
}
function canFilterArtists() {
  return view === 'library' && !page.playlist && !page.outsideLibrary;
}
function applyArtistScope(scope) {
  artistScope = scope;
  page.scroll = 0;
  return draw();
}
function artistTools() {
  const active = artistScope !== null;
  const text = Array.isArray(artistScope) ? `艺术家 · ${artistScope.length} 位` :
    artistScope === 'fromFavorites' ? '有红心歌曲' : '艺术家筛选';
  return `<div class="artistTools">
    <button class="action line ${active && artistScope !== 'liked' ? 'on' : ''}" data-act="artistFilter" title="${text}">
      ${icon('list-filter', 17)}${text}${icon('chevron-down', 14)}
    </button>
    <button class="action line" data-act="likedArtists" aria-pressed="${artistScope === 'liked'}"
      title="只看已收藏的艺术家">${icon('heart', 16, true)}红心艺术家</button>
    ${active ? btn('clearArtists','x','清除艺术家筛选','boxed',16) : ''}
  </div><i class="vline"></i>`;
}
function heading(name, en, actions = '', backable = false) {
  return `<div class="heading">${backable ? btn('back', 'arrow-left', '返回', 'boxed') : ''}<h1 title="${esc(name)}">${esc(name)}</h1><b>${en}</b><span class="spacer"></span>${actions}</div>`;
}
function libraryOptions() {
  const opts = { ...page.opts };
  if (view === 'library' && page.tab === 'album' && !page.opts) opts.albumGroups = true;
  if (canFilterArtists() && artistScope !== null) opts.artists = artistScope;
  if (view === 'favorites') opts.favorite = true;
  if (view === 'history') opts.recent = true;
  if (page.search) opts.search = page.search;
  if (page.playlist) opts.playlist = page.playlist;
  if (page.sort) {
    opts.sort = page.sort;
    opts.desc = page.desc;
  }
  if (page.quality != null) opts.lossless = page.quality;
  if (canFilterArtists() && !page.opts && !page.title && (!page.tab || page.tab === 'songs') &&
      (!page.sort || page.sort === 'title')) opts.alpha = true;
  return opts;
}
function collectionHeading(kind, title) {
  const photo = usePortraits(kind) ? portrait(title, true) : '';
  return `<header class="heading collection ${kind}${canMove() ? ' unfold' : ''}">
    <div class="collectionPrint" aria-hidden="true">${photo}</div>
    ${btn('back', 'arrow-left', '返回', 'boxed')}
    <div class="collectionArt" aria-hidden="true">${photo || `<span class="art">${icon('audio-lines', 28)}</span>`}</div>
    <div class="collectionInfo">
      <div class="eyebrow"><i class="slashes"></i>${kind === 'artist' ? 'ARTIST' : 'ALBUM'}<span></span>${libraryTabs[kind]}</div>
      <h1 title="${esc(title)}">${esc(title)}</h1>
      ${kind === 'artist' ? `<div class="artistTabs" role="group" aria-label="艺术家作品">
        <button type="button" data-act="artistTab.songs" title="查看全部歌曲">歌曲</button>
        <button type="button" data-act="artistTab.album" title="查看全部专辑">专辑</button>
      </div>` : '<div class="collectionMeta"></div>'}
      <small id="num"></small>
    </div>
  </header>`;
}
function populateCollection(kind, data) {
  const first = data.items[0];
  mountLyricPinPicker(kind, kind === 'artist' ? page.opts.artist : page.opts.releaseKey || first?.releaseKey || first?.albumKey);
  const year = data.firstYear || first?.year;
  const years = year && (data.lastYear > year ? `${esc(year)} – ${esc(data.lastYear)}` : esc(year));
  if (kind === 'artist') {
    $('[data-act="artistTab.songs"]').textContent = data.total.toLocaleString() + ' 首';
    $('[data-act="artistTab.album"]').textContent = (data.albumCount || 0).toLocaleString() + ' 张专辑';
    $('#num').innerHTML = spanTime(data.duration) + (years ? ' <em>/</em> ' + years : '');
  } else {
    $('.collection.album').albumName = page.opts.album;
    if (!first) $('.collectionMeta').replaceChildren();
  }
  if (!first) return;
  if (!usePortraits(kind)) {
    const cover = data.coverId || first.id;
    const key = cover + 'L';
    if ($('.collectionArt .art').dataset.art !== key || !arts.has(key)) {
      const art = img(cover, '', true);
      $('.collectionArt').innerHTML = art;
      $('.collectionPrint').innerHTML = art;
      mountArts($('.collection'));
    }
  }
  if (kind !== 'album') return;
  const meta = [];
  const credit = data.credit || first.albumArtist || first.artist;
  if (credit && credit === first.artist)
    meta.push(`<button data-act="artist" title="${esc(credit)}">${esc(credit)}</button>`);
  else if (credit) meta.push(`<span title="${esc(credit)}">${esc(credit)}</span>`);
  if (years) meta.push(years);
  $('.collectionMeta').innerHTML = meta.join('<em>/</em>');
  const artist = $('.collectionMeta button');
  if (artist) artist.artistCredit = first;
}
async function library(seq) {
  const [name, en] = {
    library: ['本地音乐', 'LIBRARY'],
    history: ['最近播放', 'HISTORY'],
    favorites: ['我喜欢', 'FAVORITES'],
  }[view];
  const p = summary.playlists.find((x) => x.id === page.playlist),
    opts = libraryOptions(),
    tab = page.tab || 'songs';
  const collection = playbackCollection(page.opts);
  const artistAlbums = collection === 'artist' && tab === 'album';
  const grouped = artistAlbums || (tab !== 'songs' && !page.opts);
  const layoutKey = browseLayoutKey(tab, grouped);
  const title = page.title || p?.name || (page.search ? '搜索结果' : name);
  const tools =
    (canFilterArtists() ? artistTools() : '') +
    (p
      ? btn('editPlaylist', 'pencil', '编辑歌单', 'boxed') +
        btn('deletePlaylist', 'trash-2', '删除歌单', 'boxed')
      : '') +
    (view === 'library' && !p
      ? btn('rescan', 'refresh-cw', '重新扫描已添加的文件夹', 'boxed') +
        label('import', 'plus', '导入音乐', 'solid cut')
      : '');
  const body = `<div class="bar2">${
    view === 'library' && !p && !page.title
      ? '<div class="browseTabs">' + Object.entries(libraryTabs)
          .map(
            ([k, n]) => `<button class="tab ${k === tab ? 'under' : ''}" data-act="tab.${k}">${n}</button>`,
          )
          .join('') + '</div>'
      : ''
  }
  ${collection ? '' : '<small id="num"></small><span class="spacer"></span>'}
  ${tab === 'folder' && grouped ? folderManagerButton() : label('playAll', 'play', '播放全部', 'ink cut') + btn('playRandom', 'shuffle', '随机播放全部', 'boxed') + btn('addAll', 'list-plus', '将此列表加入歌单', 'boxed') + '<i class="vline"></i>' + btn('filter', 'list-filter', '筛选音质', 'boxed ' + (page.quality != null ? 'on' : ''))}
  ${grouped ? '' : btn('sort', 'arrow-down-wide-narrow', '排序方式', 'boxed')}
  ${layoutSwitch(layoutKey, grouped)}
  ${collection === 'album' ? '<button class="ib boxed" data-act="insertAlbum" title="当前曲目播完后插播整张专辑，再继续原队列" aria-label="下一首插播整张专辑">' + icon('list-start', 18) + '<span>插播专辑</span></button>' : ''}
  ${btn('browseMore', 'ellipsis', '更多列表操作', 'browseMore' + (page.quality != null || (collection && artistScope !== null) ? ' on' : ''))}
  ${collection ? '<span class="spacer"></span>' + tools : ''}
  </div>
  ${
    grouped
      ? '<div class="tiles" id="groups" tabindex="0"></div>'
      : `<div class="columns"><small>#</small>${[
          ['title', '曲名'],
          ['artist', '艺术家'],
          ['album', '专辑'],
          ['format', '音质'],
          ['duration', '时长'],
        ]
          .map(
            ([k, n]) =>
              `<button data-act="sort.${k}">${n}${page.sort === k ? icon(page.desc ? 'arrow-down' : 'arrow-up', 13) : ''}</button>`,
          )
          .join('')}<small>操作</small></div><div id="results" tabindex="0"></div>`
  }`;
  // Keep the decoded sleeve and any in-progress motion when sorting or
  // filtering this same collection. Only a new destination gets an entrance.
  const current = collection && $('.collection.' + collection, surface);
  if (current && $('h1', current).title === title) {
    while (current.nextElementSibling) current.nextElementSibling.remove();
    current.insertAdjacentHTML('afterend', body);
  } else {
    const header = collection ? collectionHeading(collection, title) :
      heading(title, p ? 'PLAYLIST' : page.title ? '' : page.search ? 'SEARCH' : en, tools,
        view === 'favorites' || !!(p || page.title || page.search));
    surface.innerHTML = `<div class="content">${header}${body}</div>`;
  }
  if (usePortraits(collection)) mountPortraits($('.collection', surface));
  for (const button of $$('.artistTabs button', surface))
    button.setAttribute('aria-pressed', String(button.dataset.act === 'artistTab.' + tab));
  if (collection) {
    for (const button of $$('.bar2 :is([data-act="playAll"],[data-act="playRandom"])', surface)) {
      const order = button.dataset.act === 'playAll' ? '播放全部 · 按当前顺序' : '随机播放全部 · 仅本次随机';
      button.title = button.ariaLabel = order + '，播完继续原队列';
    }
  }
  const enablePlayback = enabled => {
    for (const button of $$('.bar2 :is([data-act="playAll"],[data-act="playRandom"],[data-act="addAll"],[data-act="insertAlbum"])'))
      button.disabled = !enabled;
  };
  enablePlayback(false);
  if (artistAlbums) {
    // Keep the artist's summary and playback scope, including standalone singles.
    const [groups, data] = await Promise.all([
      api('groups', { kind: 'album', ...opts, alpha: false }),
      api('tracks', { ...opts, limit: 1, detail: true }),
    ]);
    if (viewSeq !== seq) return;
    window.groups = groups;
    populateCollection('artist', { ...data, albumCount: groups.length });
    enablePlayback(data.total > 0);
    return startBrowser(layoutKey, { kind: tab, groups, total: groups.length, opts });
  }
  if (grouped) {
    const alpha = canFilterArtists() && (tab === 'artist' || tab === 'album');
    const a = await api('groups', { kind: tab, ...opts, alpha });
    if (viewSeq !== seq) return;
    enablePlayback(a.length > 0);
    window.groups = a;
    if (alpha) {
      const initials = {};
      a.forEach(({initial}, i) => { if (initial) initials[initial] ??= i; });
      mountAlphabet($('#groups'), initials);
    }
    $('#num').textContent = a.length + (tab === 'artist' ? ' 位' : tab === 'album' ? ' 张' : ' 项') +
      ' · ' + groupTrackCount(a).toLocaleString() + ' 首';
    return startBrowser(layoutKey, { kind: tab, groups: a, total: a.length });
  }
  const data = await api('tracks', { ...opts, limit: 100, detail: !!collection });
  if (seq !== viewSeq) return;
  enablePlayback(data.total > 0);
  if (collection !== 'artist')
    $('#num').innerHTML = `<b>${data.total.toLocaleString()}</b> 首<span> <em>/</em> ${spanTime(data.duration)}</span>`;
  if (collection) populateCollection(collection, data);
  if (opts.alpha && data.initials) mountAlphabet($('#results'), data.initials, opts.desc);
  startBrowser(layoutKey, {
    total: data.total,
    pages: new Map([[0, data.items]]),
    loading: new Set(),
    opts,
  });
}
function emptyView() {
  const none = !summary.stats.tracks;
  if (!none && view === 'favorites' && page.quality == null)
    return `<section class="empty">${icon('heart', 48)}<strong>点亮歌曲旁的红心，就能在这里找到它</strong>
      ${label('library', 'library-big', '去音乐库', 'solid cut')}</section>`;
  if (none && summary.excludedFolders?.length && view === 'library')
    return `<section class="empty">${folderMinus}<strong>当前没有可见曲目</strong>
      ${label('excludedFolders', 'folder', '管理已排除的文件夹', 'solid cut')}</section>`;
  if (!none && view === 'library' && page.tab === 'album' && page.opts?.artist)
    return `<section class="empty">${icon('disc-3', 48)}<strong>当前没有匹配的专辑</strong>
      ${label('artistTab.songs', 'audio-lines', '查看歌曲', 'solid cut')}</section>`;
  if (!none && view === 'library' && page.tab === 'album' && !page.opts)
    return `<section class="empty">${icon('disc-3', 48)}<strong>当前没有包含两首及以上歌曲的专辑</strong>
      ${label('tab.songs', 'audio-lines', '查看歌曲', 'solid cut')}</section>`;
  if (!none && canFilterArtists() && artistScope !== null) {
    const hint = artistScope === 'liked' ? '没有匹配的红心艺术家' :
      artistScope?.length === 0 ? '未选择艺术家' : '当前筛选下没有曲目';
    return `<section class="empty">${icon('list-filter',44)}<strong>${hint}</strong>
      <div class="inline">${label('artistFilter', 'user-round', '选择艺术家', 'solid cut')}${label('clearArtists', 'x', '清除艺术家筛选')}</div></section>`;
  }
  return `<section class="empty">${icon('audio-lines', 54)}<strong>${none ? '还没添加本地音乐' : page.search ? '没有找到匹配的音乐' : '这里还没有曲目'}</strong>${none ? label('import', 'folder-plus', '导入音乐', 'solid cut') : label('library', 'library-big', '返回音乐库')}</section>`;
}
function songRow(t, i) {
  return `<button class="rowIndex" data-act="song"><small>${digits(i + 1)}</small>${icon('play', 16, true)}<i class="levels"><b></b><b></b><b></b><b></b></i></button>
   <button class="rowTitle" data-act="song" title="播放 ${esc(t.title)}">${img(t.id)}<strong>${esc(t.title)}</strong></button>
   <button class="jump" data-act="artist" title="${esc(t.artist)}">${esc(t.artist)}</button><button class="jump" data-act="album" title="${esc(t.album)}">${esc(t.album)}</button>
   <button class="qual" data-act="audioInfo" title="音频信息 · ${t.sampleRate} Hz · ${t.bitrate} kbps"><b class="${rank(t) === 'Hi-Res' ? 'hi' : ''}">${t.missing ? '失效' : rank(t)}</b>${esc(t.format)}</button>
   <time>${clock(t.duration)}</time>
   <div class="rowTools">${btn('fav', 'heart', t.favorite ? '取消喜欢' : '喜欢', t.favorite ? 'liked' : '', 16, t.favorite)}${btn('more', 'ellipsis', '更多操作')}</div>`;
}
function tile(g, kind, i, action) {
  const title = kind === 'folder' ? g.name.split(/[\\/]/).pop() : g.name;
  const art = groupArt(g, kind, true);
  const card = `<button class="tile ${kind}" data-act="${action}" title="${esc(g.name)}">${art}<strong>${esc(title)}</strong><small>${esc(kind === 'album' ? g.artist + ' · ' : kind === 'playlist' && g.rules ? '智能歌单 · ' : '')}${g.count} 首</small></button>`;
  return kind === 'artist' ? `<div class="artistTile">${card}${artistHeart(g, i)}</div>` : card;
}
function playlistPage() {
  const tools = layoutSwitch('playlists', true) + label('create', 'plus', '新建歌单', 'solid cut');
  surface.innerHTML = `<div class="content">${heading('我的歌单', 'PLAYLISTS', tools)}<div class="tiles" id="groups" tabindex="0"></div></div>`;
  // Keep the built-in collection out of editable playlists and add-to menus.
  const groups = [{ system: 'favorites', name: '我喜欢', count: summary.stats.favorites ?? 0 }, ...summary.playlists];
  startBrowser('playlists', { kind: 'playlist', groups, total: groups.length });
}
function statsPage() {
  const s = summary.stats,
    peak = Math.max(1, ...s.week.map((d) => d.seconds));
  surface.innerHTML = `<div class="content">${heading('听歌统计', 'LISTENING REPORT', label('history', 'history', '最近播放'))}<div class="statScroll">
  <div class="metrics">${[
    ['累计收听', spanTime(s.listened)],
    ['今日收听', spanTime(s.today)],
    ['播放次数', s.plays],
    ['无损占比', Math.round((100 * s.lossless) / (s.tracks || 1)) + '%'],
  ]
    .map(([k, v]) => `<div><small>${k}</small><b>${v}</b></div>`)
    .join('')}</div>
  <div class="charts"><article><h2>过去七天</h2><div class="bars">${s.week.map((d) => `<div><small>${spanTime(d.seconds)}</small><i style="height:${Math.max(0.8, (74 * d.seconds) / peak)}%"></i><b>${d.date.slice(5)}</b></div>`).join('')}</div></article>
  <article><h2>常听艺术家</h2>${
    s.topArtists
      .slice(0, 5)
      .map(
        (a, i) =>
          `<button data-act="top.${i}"><b>${pad(i + 1)}</b><span>${esc(a.artist)}</span><time>${spanTime(a.seconds)}</time></button>`,
      )
      .join('') || '<p>播放后会在这里显示常听的艺术家。</p>'
  }</article></div>
  <p>${s.tracks} 首歌曲　 /　 ${s.albums} 张专辑　 /　 ${s.artists} 位艺术家　 /　 曲库总时长 ${spanTime(s.duration)}</p>
  </div></div>`;
}
function setShelf(tab) {
  shelfTab = tab;
  shelfPage = 0;
  $$('.shelfHeader button').forEach((el) =>
    el.classList.toggle('under', el.dataset.act === (tab === 'recent' ? 'shelfRecent' : 'discover')),
  );
  renderShelf();
}
function openGroup(kind, name, releaseKey) {
  go('library', {
    title: name,
    outsideLibrary: !canFilterArtists(),
    quality: canFilterArtists() ? page.quality : undefined,
    search: canFilterArtists() && kind !== 'folder' ? page.search : undefined,
    opts: {
      [kind]: name,
      ...(kind === 'album' && releaseKey ? { releaseKey } : {}),
      ...(kind === 'folder' ? { recursive: false } : {}),
      sort: kind === 'album' ? 'album' : 'id',
    },
  });
}
function openArtists(el, t) {
  const names = t.artistNames || [t.artist];
  if (names.length === 1) return openGroup('artist', names[0]);
  pop(el, names.map(name => ['user-round', name, () => openGroup('artist', name)]));
}
function playRow(t) {
  // A matching ID in the original queue is a different occurrence.
  if (t && playbackCollection(list?.opts)) return play(t.id, list.opts);
  if (t?.id === track?.id) control('toggle');
  else if (t) play(t.id, libraryOptions());
}
function useAction(el, e) {
  const [act, key] = el.dataset.act.split('.');
  const id = +el.closest('[data-id]')?.dataset.id;
  const t = tracks.get(id) || track;
  if (act === 'win') return windowAction(key);
  if (['library', 'home', 'desk', 'online', 'playlists', 'history', 'favorites', 'stats'].includes(act)) return go(act);
  if (track?.online && ['alignLyrics', 'heart', 'loadLrc'].includes(act))
    return notify('请先在「在线」页保存到音乐库');
  if (['next', 'previous', 'toggle'].includes(act)) return control(act);
  if (act === 'song') return playRow(t);
  if (act === 'pick') return play(t.id, shelfOpts);
  if (act === 'top') return openGroup('artist', summary.stats.topArtists[key].artist);
  if (act === 'group') {
    if (view === 'playlists') return go('library', { playlist: summary.playlists[key].id });
    const g = window.groups[key];
    return openGroup(page.tab, g.name, g.releaseKey);
  }
  if (act === 'artistTab' && page.opts?.artist) {
    if ((page.tab || 'songs') === key) return;
    return go('library', { ...page, tab: key, scroll: 0, topItem: 0 }, false);
  }
  if (act === 'tab') return go('library', { ...page, tab: key, scroll: 0 });
  if (act === 'sort' && key)
    return go(view, { ...page, scroll: 0, sort: key, desc: key === page.sort ? !page.desc : false }, false);
  if (act === 'artist') return openArtists(el, el.artistCredit || t);
  if (act === 'album') return openGroup(act, t.album, t.releaseKey);
  if (act === 'thisAlbum') return openGroup('album', track.album, track.releaseKey);
  if (act === 'thisArtist') return openArtists(el, track);
  if (act === 'playAll' || act === 'playRandom') {
    if (playbackCollection(list?.opts)) return play(null, list.opts, act === 'playRandom');
    return play(null, libraryOptions(), act === 'playRandom', act === 'playAll');
  }
  if (act === 'discover' || act === 'shelfRecent') return setShelf(act === 'discover' ? act : 'recent');
  if (act === 'prevShelf' || act === 'nextShelf') {
    const n = +$('#shelfNumber').dataset.pages || 1;
    shelfPage = (shelfPage + (act === 'prevShelf' ? -1 : 1) + n) % n;
    return renderShelf();
  }
  if (act === 'shuffle') return configure({ shuffle: !cfg.shuffle });
  if (act === 'repeat') {
    const r = { off: 'all', all: 'one', one: 'off' }[cfg.repeat];
    notify({ off: '顺序播放', all: '列表循环', one: '单曲循环' }[r]);
    return configure({ repeat: r });
  }
  if (act === 'mute') {
    if (cfg.volume) window.prevVol = cfg.volume;
    return adjustVolume(cfg.volume ? 0 : window.prevVol || 0.4, true);
  }
  if (act === 'back') return back();
  if (actions[act]) return actions[act](el, t, key, e);
}
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-act]');
  // A submenu can replace the clicked button before this event bubbles.
  const menuClick = e.composedPath().includes($('#menu'));
  if (!menuClick) hide('#menu');
  if (selectSongClick(e)) return;
  if (e.target === $('#mask')) hide('#mask');
  if (!menuClick && !$('#drawer').hidden && !e.target.closest('#drawer,#mask,#volumeControl,[data-act=queue]')) {
    closeQueue();
    updateButtons();
  }
  if (el && !el.disabled) useAction(el, e);
});
document.addEventListener('contextmenu', (e) => {
  e.preventDefault();
  if (e.target.closest('#wave')) {
    cancelScrub();
    if (cfg.pureListening) return;
    return pop(null, [
      ['audio-lines', '波形进度条', () => configure({progressStyle: 'wave'}), cfg.progressStyle === 'wave'],
      ['minus', '直线进度条', () => configure({progressStyle: 'line'}), cfg.progressStyle === 'line'],
    ], e);
  }
  if (selectionMenu(e)) return;
  const album = e.target.closest('.tile.album,.groupRow.album');
  if (album) {
    const group = window.groups[album.dataset.act.split('.')[1]];
    return pop(null, [['list-start', '插播整张专辑', () => insertAlbum(album.title, group?.releaseKey)]], e);
  }
  const row = e.target.closest('[data-id]');
  const t = row && (row.queueTrack || tracks.get(+row.dataset.id));
  if (t) trackMenu(t, e);
});
document.addEventListener('keydown', (e) => {
  if (e.isComposing && e.target === searchInput) return;
  if (e.key === 'F11' || e.code === 'F11') {
    e.preventDefault();
    if (!e.repeat) windowAction('fullscreen');
    return;
  }
  if (e.key === 'F5' && window.otoraDev) {
    e.preventDefault();
    if (e.repeat) return;
    try {
      sessionStorage.setItem('dev-view', JSON.stringify({ view: surface.className, overlay: view === 'immersive', homeLyrics, page, historyStack, shelfPage, shelfTab, artistScope }));
    } catch {}
    location.reload();
    return;
  }
  if (e.key === 'Escape') {
    if (scrub) return cancelScrub();
    if (Karaoke.dismiss(true)) return;
    if (!$('#menu').hidden) hide('#menu');
    else if (!$('#mask').hidden) {
      const back = $('#modal :is(#cueBack,#backToCues)');
      if (back && !e.isComposing) {
        if (!e.repeat) back.click();
      } else if (!e.isComposing) hide('#mask');
    }
    else if ($('#volumeControl.open')) {
      const group = $('#volumeControl');
      if (document.activeElement === $('#volume')) $('button', group).focus({preventScroll: true});
      group.classList.remove('open');
    } else if (clearSongSelection()) return;
    else if (!$('#drawer').hidden) {
      closeQueue();
      updateButtons();
    } else if (finder.classList.contains('open')) {
      if (!e.repeat) collapseSearch();
    } else if (view === 'immersive' && browsingLyrics) {
      followLine();
    } else if (document.body.classList.contains('fullscreen')) {
      if (!e.repeat) windowAction('exitFullscreen');
    } else if (view !== 'home' && !e.repeat) back();
    return;
  }
  if (!$('#mask').hidden || !$('#menu').hidden) return;
  if (e.ctrlKey && ['k', 'f'].includes(e.key.toLowerCase())) {
    e.preventDefault();
    setSearchOpen(true);
    return;
  }
  if (finder.contains(e.target) && (e.key === 'Enter' || e.code === 'Space')) {
    if (e.target === searchInput && e.key === 'Enter') applySearch();
    return;
  }
  if (e.code === 'Space' && e.target.closest('#karaokePanel button, [data-act=karaoke], [data-act=lyricArtist]')) return;
  if (e.code === 'Space' && e.target.closest('.online button')) return;
  if (
    e.target.matches('input:not([type=range]),textarea,select') ||
    (e.target.matches('input[type=range]') && e.key.startsWith('Arrow'))
  )
    return;
  if (e.ctrlKey && e.code === 'KeyO') {
    e.preventDefault();
    return actions.import();
  }
  if (songSelectionKey(e)) return;
  if ($('#drawer').hidden && view !== 'immersive' && list && browseKey(e)) return;
  if (e.altKey && e.key === 'ArrowLeft') return back();
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault();
    let d = e.key === 'ArrowLeft' ? -1 : 1;
    return e.ctrlKey ? control(d < 0 ? 'previous' : 'next') : control('seek', currentTime() + d * 5);
  }
  if (e.code === 'Space') {
    e.preventDefault();
    if (!e.repeat) control('toggle');
    return;
  }
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  const a = {
    KeyQ: 'queue',
    KeyL: 'lyrics',
    KeyF: 'immersive',
    KeyM: 'mute',
    KeyA: 'loop',
  }[e.code];
  if (a) {
    e.preventDefault();
    if (a === 'mute') $('[data-act=mute]').click();
    else if (!e.repeat) actions[a]?.();
  }
});
addEventListener('dragover', (e) => {
  e.preventDefault();
  if (e.dataTransfer.types.includes('Files')) show('#dropping');
});
addEventListener('dragleave', (e) => {
  if (!e.relatedTarget) hide('#dropping');
});
addEventListener('drop', (e) => {
  e.preventDefault();
  hide('#dropping');
});
addEventListener('resize', () => {
  releaseIntro?.();
  stopTitleFlight();
  stopDeckShift();
  flight?.finish();
  indicate();
  canvasDirty = true;
  if (cfg?.pureListening) requestPaint(true);
  later(
    'resize',
    () => {
      fitTitle();
      Artwork.syncPrint();
      if (surface.className === 'home') {
        renderShelf();
        renderDeskQueue();
      }
      if (view === 'immersive') reflowLyrics();
    },
    120,
  );
});

const wave = $('#wave'),
  wc = $('canvas', wave),
  waveHint = $('output', wave);
// Share one reversible fade between the lyric halos, chrome and canvas. The
// requested transport state stays stable while a seek buffers, and does not
// wait for the audio fade to finish. Keep the actual text and controls opaque.
const litSurfaces = [listening, $('#bar'), $('#deck')];
let playLight = 1, lightPhase, lightTick;
function updatePlayLight(now) {
  const target = Number(!cfg.pureListening && playRequested(state));
  if (lightPhase !== target) {
    if (lightPhase == null || !canMove() || !document.body.classList.contains('ambientView')) {
      lightPhase = target;
    } else {
      lightPhase = clamp(lightPhase + Math.max(0, now - lightTick) / (target ? 750 : -1300));
    }
  }
  lightTick = now;
  const gain = Math.round(lightPhase * lightPhase * (3 - 2 * lightPhase) * 1000) / 1000;
  if (gain === playLight) return false;
  playLight = gain;
  for (const surface of litSurfaces) surface.style.setProperty('--play-light', gain);
  return true;
}
// One expiry per waveform column. Only pointer travel writes light, so a
// seek, a new track or a delayed playback response cannot draw a streak.
let scrubTrail = null, hoverTrail = null, hoverTick;
// Keep the actual playhead on the audio clock. Only the light and the
// brightness of the changed part of the track ease into their new states.
let seekGlow = null, paintedFill = null, hoverPreview = null;
const canGlowOnSeek = () => canMove() && !cfg.pureListening && !reduceGraphics() &&
  !visualsPaused() && document.body.classList.contains('ambientView');
function lightEase(value) {
  const t = clamp(value);
  return t * t * (3 - 2 * t);
}
function barLight(distance) {
  return lightEase(1 - (distance < 0 ? -distance : distance / 4.5));
}
// Merge the boundaries of the two fills. Each changed interval can fade
// independently, so moving the mouse never restarts the rest of the strip.
function blendBands(from, target, mix) {
  const bands = [];
  for (let i = 0, j = 0; i < from.length && j < target.length;) {
    const a = from[i], b = target[j], end = Math.min(a.end, b.end);
    const level = mix(a.level, b.level);
    const last = bands.at(-1);
    if (last && Math.abs(last.level - level) < 1 / 255) last.end = end;
    else bands.push({end, level});
    if (a.end === end) i++;
    if (b.end === end) j++;
  }
  return bands;
}
function previewWave(next) {
  if (!canGlowOnSeek()) {
    hoverPreview = null;
    return;
  }
  if (next === null && !hoverPreview) return;
  const preview = hoverPreview ??= {bands: [{end: 1, level: 0}], power: 0};
  if (preview.to === next) return;
  if (!preview.moving) preview.tick = performance.now();
  preview.moving = true;
  preview.to = next;
  if (next !== null) preview.at = next;
}
function advancePreview(time) {
  const p = hoverPreview;
  if (!canGlowOnSeek()) {
    hoverPreview = null;
    return;
  }
  if (!p.moving) return;
  const dt = time - p.tick;
  // Pointer delivery can share a timestamp with the first paint. Keep
  // requesting frames until there is a measurable change to the bands.
  if (dt < 1) return;
  p.tick = time;
  const step = (v, on) => clamp(v + dt / (on ? 150 : -240));
  const target = [{end: 1, level: 0}];
  if (p.to > 0) target.unshift({end: p.to, level: 1});
  p.bands = blendBands(p.bands, target, step);
  p.power = step(p.power, p.to !== null);
  p.moving = (p.power > 0 && p.power < 1) || p.bands.some(b => b.level > 0 && b.level < 1);
  if (!p.moving && p.to === null) hoverPreview = null;
}
// A click starts from the last painted levels, including a half-finished
// preview. The actual playback position never follows the preview timer.
function progressFill(position, hover, time) {
  const target = [{end: position, level: 1}];
  if (hoverPreview) {
    for (const {end, level} of hoverPreview.bands) {
      if (end > position) target.push({end, level: .34 * lightEase(level)});
    }
  } else {
    if (hover > position) target.push({end: hover, level: .34});
    target.push({end: 1, level: 0});
  }
  const from = seekGlow?.fill;
  if (!from || time - seekGlow.start >= 400) return target;
  const t = lightEase((time - seekGlow.start) / 400);
  return blendBands(from, target, (a, b) => a + (b - a) * t);
}
const endGlowDuration = 1150;
let endGlowAt = -Infinity;
function traceWave(fraction, width) {
  const time = performance.now();
  const previous = scrub ? scrub.movedAt : hoverTick;
  const from = scrub ? scrub.position / scrub.duration : hoverPos;
  if (scrub) scrub.movedAt = time;
  else hoverTick = time;
  if (previous == null || from == null || !canMove() || !document.body.classList.contains('ambientView')) return;
  const distance = Math.abs(fraction - from) * width;
  if (!distance) return;
  const dt = clamp(time - previous, 4, 50);
  // Even a slow hover leaves a soft, short preview. A drag gets the longer,
  // brighter streak only at speed. Neither erases the other's fading tail.
  const strength = scrub ? clamp((distance / dt - .14) / .9) : .72 + .28 * clamp(distance / dt);
  if (!strength) return;
  const n = Math.max(1, Math.floor(width / 4));
  let trail = scrub ? scrubTrail : hoverTrail;
  if (!trail || trail.until.length !== n) {
    trail = {until: new Float64Array(n), start: time, advance: 0, end: 0, life: scrub ? 600 : 420};
    if (scrub) scrubTrail = trail;
    else hoverTrail = trail;
  }
  // Age very fast sweeps by distance too, keeping the light local on 4K.
  const reach = scrub ? clamp(width * .42, 140, 420) : clamp(width * .24, 90, 200);
  const span = Math.max(dt, distance * trail.life / reach);
  trail.advance += span - dt;
  const expiry = time + trail.life * strength;
  trail.end = Math.max(trail.end, expiry);
  const start = Math.min(n - 1, Math.floor(from * n));
  const end = Math.min(n - 1, Math.floor(fraction * n));
  for (let i = Math.min(start, end); i <= Math.max(start, end); i++) {
    const age = span * Math.abs(end - i) / Math.max(1, Math.abs(end - start));
    trail.until[i] = Math.max(trail.until[i], expiry + trail.advance - age);
  }
}
let hoverPos = null,
  waveDirty = true,
  prevTime = -1,
  lastFrame = 0,
  lastPaint = 0;
// Keep a single reversible timeline for both skins. Reversing mid-flight
// retraces the same heights, glow and marker without replacing the canvas.
let linePhase = 0, lineTarget = 0, lineTick = 0;
function syncProgressStyle() {
  const target = Number(cfg.pureListening || cfg.progressStyle === 'line');
  if (lineTarget === target && (linePhase === target || canMove())) return;
  if (!window.otoraReady || !canMove()) linePhase = target;
  lineTarget = target;
  lineTick = performance.now();
  wave.classList.toggle('lineProgress', !!target);
  waveDirty = true;
}
function drawProgressLine(c, progress, duration, tint, amount, thickness, width, glow, fill = null) {
  const height = wc.height;
  const top = Math.floor((height - thickness) / 2), mid = top + thickness / 2;
  const position = progress * width;
  c.save();
  c.globalAlpha = amount;
  c.save();
  c.beginPath();
  c.roundRect(0, top, width, thickness, thickness / 2);
  c.clip();
  c.fillStyle = '#ffffff4d';
  c.fillRect(0, top, width, thickness);
  if (fill) {
    c.fillStyle = tint;
    let left = 0;
    for (const band of fill) {
      const right = Math.round(band.end * width);
      c.globalAlpha = amount * band.level;
      if (band.level && right > left) c.fillRect(left, top, right - left, thickness);
      left = right;
    }
  } else {
    if (hoverPos != null && hoverPos > progress) {
      c.fillStyle = '#ffffff80';
      c.fillRect(position, top, hoverPos * width - position, thickness);
    }
    c.fillStyle = tint;
    c.fillRect(0, top, position, thickness);
  }
  c.restore();
  if (duration) {
    const radius = Math.min(width / 2, 4.5 * devicePixelRatio * amount);
    const x = clamp(position, radius, width - radius);
    c.beginPath();
    c.arc(x, mid, radius, 0, 2 * Math.PI);
    c.fillStyle = '#fff';
    c.shadowColor = tint;
    c.shadowBlur = 8 * devicePixelRatio * glow;
    c.globalAlpha *= .65 + .35 * glow;
    c.fill();
  }
  c.restore();
}
// The same few bar heights pass through the playhead for the whole song.
// Reuse their small, soft-edged white highlights instead of applying a
// separate shadow filter on the full waveform canvas for every lit bar.
const waveLights = new Map();
let lightScale;
function waveHighlight(c, left, top, width, height, d) {
  if (lightScale !== d) {
    waveLights.clear();
    lightScale = d;
  }
  const key = width + 'x' + height;
  const pad = Math.ceil(8 * d);
  let stamp = waveLights.get(key);
  if (!stamp) {
    stamp = document.createElement('canvas');
    stamp.width = width + pad * 2;
    stamp.height = height + pad * 2;
    const brush = stamp.getContext('2d', {willReadFrequently: true});
    brush.fillStyle = brush.shadowColor = '#fff';
    brush.shadowBlur = 5 * d;
    brush.fillRect(pad, pad, width, height);
    if (waveLights.size >= 96) waveLights.delete(waveLights.keys().next().value);
    waveLights.set(key, stamp);
  }
  c.drawImage(stamp, left - pad, top - pad);
}
function waveform(pos, dur) {
  const w = wave.clientWidth,
    h = wc.clientHeight;
  if (!w || !h) return;
  // Only the paint surface extends beyond the slider. Keep the cursor,
  // sample columns and click targets in the same physical pixels.
  const d = devicePixelRatio,
    trackWidth = Math.round(w * d),
    bleed = Math.round((wc.clientWidth - w) * d / 2),
    canvasWidth = trackWidth + bleed * 2,
    c = wc.getContext('2d');
  if (wc.width !== canvasWidth || wc.height !== Math.round(h * d)) {
    wc.width = canvasWidth;
    wc.height = Math.round(h * d);
  }
  c.resetTransform();
  c.clearRect(0, 0, wc.width, wc.height);
  c.setTransform(trackWidth / w, 0, 0, wc.height / h, bleed, 0);
  const glass = glassAmount(),
    line = linePhase * linePhase * (3 - 2 * linePhase),
    thickness = Math.max(2, Math.round(3 * d)),
    n = Math.max(1, Math.floor(w / 4)),
    now = dur ? clamp(pos / dur) : 0,
    x = now * w,
    tint = glass === 0 ? signal : glass === 1 ? '#f5f4ff' : mixChannels(channels(signal), [245,244,255], glass);
  if (cfg.pureListening) {
    c.setTransform(1, 0, 0, 1, bleed, 0);
    drawProgressLine(c, now, dur, tint, 1, thickness, trackWidth, 0);
    return;
  }
  const time = performance.now();
  // A queue ending has its own fade in both skins. Combine the two limits
  // without double-dimming the last beat. Pointer feedback stays independent.
  const fade = state?.queueFinished && !scrub && !pendingSeek
    ? cfg.motion ? clamp((time - endGlowAt) / endGlowDuration) : 1
    : 0;
  let glow = Math.min(1 - lightEase(fade), 1 - glass * (1 - playLight));
  let pulse = 0, outgoing = 0;
  if (seekGlow) {
    const age = time - seekGlow.start;
    if (age >= 600 || !dur || !canGlowOnSeek()) seekGlow = null;
    else {
      const rise = lightEase(age / 165);
      pulse = rise * (1 - lightEase((age - 165) / 435));
      outgoing = seekGlow.source * (1 - lightEase(age / 300));
      // Brief feedback also works on pause and settles back to darkness.
      glow = seekGlow.level = glow * rise + (1 - glow) * pulse;
    }
  }
  const expired = trail => time >= trail.end || !glass || !dur || !canMove() || trail.until.length !== n;
  if (scrubTrail && expired(scrubTrail)) scrubTrail = null;
  if (hoverTrail && expired(hoverTrail)) hoverTrail = null;
  const trail = scrubTrail || hoverTrail;
  const residual = (path, i) => {
    if (!path) return 0;
    const remaining = clamp((path.until[i] - time - path.advance) / path.life);
    return remaining * remaining * (2 - remaining);
  };
  if (hoverPreview) advancePreview(time);
  const hoverLight = hoverPreview ? lightEase(hoverPreview.power)
    : seekGlow?.preview ? seekGlow.preview * (1 - lightEase((time - seekGlow.start) / 165)) : 0;
  const hoverGain = hoverTrail ? .6 * lightEase((time - hoverTrail.start) / 95) : 0;
  const afterglow = i => Math.max(residual(scrubTrail, i), hoverGain * residual(hoverTrail, i));
  const fill = paintedFill = glass ? progressFill(now, hoverPos, time) : null;
  if (glass && dur && (line < 1 || trail || seekGlow || hoverLight)) {
    // Share the playhead's soft halo with the fading path in both styles.
    c.save();
    c.translate(x, h / 2);
    c.scale(1.55, 1 - .44 * line);
    const bloom = c.createRadialGradient(0, 0, 0, 0, 0, h / 2);
    bloom.addColorStop(0, tint + '31');
    bloom.addColorStop(.32, tint + '16');
    bloom.addColorStop(1, tint + '00');
    c.fillStyle = bloom;
    if (hoverLight) {
      const at = hoverPreview?.at ?? seekGlow.to;
      c.save();
      c.globalAlpha = glass * hoverLight * .42;
      c.translate((at * w - x) / 1.55, 0);
      c.scale(.65, .86);
      c.fillRect(-h / 2, -h / 2, h, h);
      c.restore();
    }
    if (trail) {
      const step = w / trail.until.length;
      for (let i = 0; i < trail.until.length; i += 2) {
        const intensity = afterglow(i);
        if (!intensity) continue;
        c.globalAlpha = glass * intensity * .32;
        c.save();
        c.translate(((i + .5) * step - x) / 1.55, 0);
        c.fillRect(-h / 2, -h / 2, h, h);
        c.restore();
      }
    }
    if (outgoing) {
      c.save();
      c.globalAlpha = glass * outgoing;
      // Match the line marker's old shadow without leaving a second dot.
      const radius = 4.5 * line;
      const origin = clamp(seekGlow.from * w, radius, w - radius);
      c.translate((origin - x) / 1.55, 0);
      c.scale(1 - .5 * line, 1 + .06 * line);
      c.fillRect(-h / 2, -h / 2, h, h);
      c.restore();
    }
    c.globalAlpha = glass * (1 - line) * glow;
    c.fillRect(-h / 2, -h / 2, h, h);
    if (pulse) {
      c.globalAlpha = glass * pulse;
      c.scale(.58 + .22 * pulse, .84);
      c.fillRect(-h / 2, -h / 2, h, h);
    }
    c.restore();
  }
  // Interpolate in screen columns so two tracks can use different sample counts.
  const blend = cfg.motion ? clamp((time - (visual.waveStart ?? -500)) / 430) : 1;
  const smooth = blend * blend * (3 - 2 * blend);
  const before = visual.waveFrom;
  const peakAt = (data, i) => {
    const start = Math.floor(i * data.length / n), end = Math.ceil((i + 1) * data.length / n);
    let peak = 0;
    for (let j = start; j < end; j++) peak += data[j] / (end - start);
    return peak;
  };
  // Draw the flat bars on physical pixels, including at 125% and 150% scaling.
  const barWidth = Math.max(1, Math.round((2.2 - .2 * glass) * d));
  const column = fraction => clamp((fraction * trackWidth - glass * barWidth / 2) * n / trackWidth, 0, n - 1);
  const cursor = column(now), oldCursor = outgoing ? column(seekGlow.from) : 0;
  // Make one brush per visible range, not one gradient per waveform bar.
  let band = 0;
  const brushes = fill && dur && line < 1 && fill.map(({end, level}) => {
    const last = column(end);
    if (!level) return {last, ink: '#ffffff55'};
    const ink = c.createLinearGradient(0, 0, 0, wc.height);
    const color = dim => tint + Math.round(85 + level * (170 - dim * glass)).toString(16);
    const edge = color(124);
    ink.addColorStop(0, edge);
    ink.addColorStop(.5, color(51));
    ink.addColorStop(1, edge);
    return {last, ink};
  });
  c.setTransform(1, 0, 0, 1, bleed, 0);
  for (let i = 0; line < 1 && i < n; i++) {
    let peak = peakAt(samples, i);
    if (before?.length && blend < 1) peak += (1 - smooth) * (peakAt(before, i) - peak);
    // Light the actual waveform, with a short tail on the played side. Ease
    // into the next bar as it approaches the cursor instead of snapping by 4px.
    const distance = cursor - i;
    let light = glass && dur ? glow * barLight(distance) : 0;
    if (outgoing) light = Math.max(light, outgoing * barLight(oldCursor - i));
    if (pulse) light = Math.max(light, .64 * pulse * lightEase(1 - Math.abs(distance) / 4));
    if (trail) light = Math.max(light, .68 * afterglow(i));
    light *= glass;
    const height = Math.max(3 + 3 * light, Math.round(peak ** 1.65 * (h - 8 - 6 * glass)));
    c.globalAlpha = (1 - line * line) * (before?.length ? 1 : clamp(2 * blend + .25 - i / n, .12, 1));
    if (brushes) {
      while (i > brushes[band].last) band++;
      c.fillStyle = brushes[band].ink;
    } else {
      c.fillStyle = distance >= 0 ? tint : hoverPos != null && i / n < hoverPos
        ? '#ffffffbc' : '#ffffff55';
    }
    const pixels = Math.round((1 - line) * height * wc.height / h + line * thickness);
    const left = Math.round(i * trackWidth / n), top = Math.floor((wc.height - pixels) / 2);
    c.fillRect(left, top, barWidth, pixels);
    if (light > 0) {
      c.save();
      c.globalAlpha *= light;
      waveHighlight(c, left, top, barWidth, pixels, d);
      c.restore();
    }
  }
  c.globalAlpha = 1;
  if (state.loop && dur) {
    c.fillStyle = tint + '45';
    const inset = line * Math.max(0, wc.height - 10 * d) / 2;
    c.fillRect((state.loop[0] / dur) * trackWidth, inset,
      ((state.loop[1] - state.loop[0]) / dur) * trackWidth, wc.height - 2 * inset);
  }
  if (line > 0) drawProgressLine(c, now, dur, tint, line, thickness, trackWidth, glow, fill);
  if (!dur || glass === 1 || line === 1) return;
  // Retract the classic marker as its light transfers to the waveform.
  const flat = Math.max(1, Math.round(2 * d));
  const width = flat + (2.5 * d - flat) * glass;
  const left = clamp(Math.round(now * trackWidth - width / 2), 0, trackWidth - width);
  const stem = wc.height - (wc.height - Math.min(21 * d, wc.height * .68)) * glass;
  const inset = (wc.height - stem * (1 - line) - thickness * line) / 2;
  const cap = width * (1 - glass) * (1 - line);
  c.save();
  c.globalAlpha = (1 - glass) * (1 - line);
  c.fillStyle = '#fff';
  c.beginPath();
  c.roundRect(left, inset, width, wc.height - 2 * inset, width * glass / 2);
  if (cap > 0) {
    c.rect(left - cap, inset, width + cap * 2, cap);
    c.rect(left - cap, wc.height - inset - cap, width + cap * 2, cap);
  }
  c.fill();
  c.restore();
}
function frame(now) {
  frameRequest = 0;
  requestPaint();
  if (!state || document.hidden || activityLevel === 'hidden' || !renderDue(now)) return;
  const lightChanged = updatePlayLight(now);
  if (LiquidGlass.active) LiquidGlass.paint(now);
  if (linePhase !== lineTarget) {
    const step = Math.max(0, now - lineTick) / 380;
    linePhase = clamp(linePhase + (lineTarget ? step : -step));
    lineTick = now;
    waveDirty = true;
  }
  if (chromeMotion) waveDirty = true;
  const ending = cfg.motion && now < deckHiddenAt && lastPaint < endGlowAt + endGlowDuration;
  let position = currentTime(),
    duration = scrub?.duration ?? trackDuration();
  if (Pulse.active) Pulse.paint(now, position);
  if (
    !canvasDirty &&
    !waveDirty &&
    !lightChanged && !scrubTrail && !hoverTrail && !seekGlow && !hoverPreview?.moving &&
    !ending &&
    !(visual.waveStart && cfg.motion && now < visual.waveStart + 480) &&
    (cfg.pureListening || visual.settled || (view !== 'home' && view !== 'immersive')) &&
    !clockRunning(state) &&
    position === prevTime &&
    (now >= deckHiddenAt || now - lastPaint < 450)
  )
    return;
  if (view === 'immersive' && $('#verses')) syncLines(position);
  else if (view === 'home' && (canvasDirty || Math.floor(position * 12) !== Math.floor(prevTime * 12)))
    syncDeskCue(position);
  if (!cfg.pureListening && (view === 'home' || view === 'immersive') &&
      (canvasDirty || clockRunning(state) || !visual.settled)) {
    audioPaint(now, position);
  }
  if (canvasDirty || waveDirty || Math.floor(position) !== Math.floor(prevTime)) {
    if (canvasDirty || Math.floor(position) !== Math.floor(prevTime)) $('#elapsed').textContent = clock(position);
    if (canvasDirty || $('#duration').textContent !== clock(duration)) {
      $('#duration').textContent = clock(duration);
      $('#seek').classList.toggle('long', duration >= 3600);
    }
    wave.setAttribute('aria-valuenow', Math.round((100 * position) / (duration || 1)));
  }
  if (waveDirty) {
    waveHint.toggleAttribute('hidden', hoverPos === null);
    if (hoverPos !== null) {
      const label = clock(hoverPos * duration);
      if (waveHint.textContent !== label) waveHint.textContent = label;
      waveHint.style.left = hoverPos * 100 + '%';
    }
  }
  if (now < deckHiddenAt && (canvasDirty || waveDirty || lightChanged || scrubTrail || hoverTrail || seekGlow || hoverPreview?.moving ||
      now - lastPaint > (reduceGraphics() ? 75 : ending ? 16 : 35))) {
    waveform(position, duration);
    lastPaint = now;
  }
  prevTime = position;
  waveDirty = false;
  canvasDirty = false;
}
function hoverWave(e) {
  if (!track || (scrub && e.pointerId !== scrub.id)) return;
  const b = scrub?.bounds ?? wave.getBoundingClientRect();
  if (!b.width) return;
  const next = clamp((e.clientX - b.left) / b.width);
  if (scrub && seekGlow && Math.abs(next - seekGlow.to) * b.width > 4) seekGlow = null;
  if (!scrub && e.pointerType === 'mouse' && !e.buttons) previewWave(next);
  if (!cfg.pureListening && (scrub || (e.pointerType === 'mouse' && !e.buttons))) traceWave(next, b.width);
  hoverPos = next;
  if (scrub) scrub.position = hoverPos * scrub.duration;
  waveDirty = true;
  if (cfg.pureListening) requestPaint(true);
}
function cancelScrub(keepHover = false, committed = false) {
  const active = scrub;
  if (active && !committed) scrubTrail = seekGlow = null;
  scrub = null;
  if (!keepHover) {
    hoverPos = null;
    if (hoverPreview) previewWave(null);
  }
  waveDirty = true;
  if (cfg.pureListening) requestPaint(true);
  if (active && wave.hasPointerCapture(active.id)) wave.releasePointerCapture(active.id);
}
wave.onpointerdown = (e) => {
  if (!track || !trackDuration() || scrub || e.button !== 0 || !e.isPrimary) return;
  const bounds = wave.getBoundingClientRect();
  if (!bounds.width) return;
  wave.setPointerCapture(e.pointerId);
  seekGlow = canGlowOnSeek() ? {
    start: performance.now(), from: clamp(currentTime() / trackDuration()),
    to: clamp((e.clientX - bounds.left) / bounds.width),
    source: seekGlow?.level ?? playLight, level: 0, fill: paintedFill,
    preview: hoverPreview ? lightEase(hoverPreview.power) : 0,
  } : null;
  hoverPreview = null;
  scrub = { id: e.pointerId, bounds, duration: trackDuration() };
  hoverWave(e);
};
wave.onpointerenter = wave.onpointermove = hoverWave;
wave.onpointerleave = () => {
  if (!scrub) cancelScrub();
};
wave.onpointercancel = wave.onlostpointercapture = (e) => {
  if (scrub?.id === e.pointerId) cancelScrub();
};
addEventListener('blur', () => cancelScrub());
wave.onpointerup = async (e) => {
  if (scrub?.id !== e.pointerId) return;
  hoverWave(e);
  // End pointer ownership synchronously. Hover events during the bridge round
  // trip must not move the playhead or clear a later drag.
  const target = (pendingSeek = { position: scrub.position });
  // Pointer capture also delivers releases outside the timeline.
  cancelScrub(e.pointerType === 'mouse' && document.elementFromPoint(e.clientX, e.clientY) === wave, true);
  try {
    await control('seek', target.position);
  } catch (err) {
    if (pendingSeek === target && !scrub) seekGlow = null;
    console.warn('Seek', err);
  } finally {
    if (pendingSeek === target) pendingSeek = null;
    waveDirty = true;
  }
};
let hasStarted = false;
async function boot() {
  if (hasStarted || !window.pywebview?.api?.invoke) return;
  hasStarted = true;
  const init = await api('init');
  window.otoraDev = !!init.development;
  let restoreLyrics = false;
  if (window.otoraDev) {
    $('.brand').title = '返回播放台 · 开发版 F5 刷新界面';
    try {
      const saved = JSON.parse(sessionStorage.getItem('dev-view'));
      sessionStorage.removeItem('dev-view');
      if (saved) {
        ({ view, page, historyStack, shelfPage, shelfTab } = saved);
        artistScope = saved.artistScope ?? null;
        homeLyrics = !!saved.homeLyrics;
        restoreLyrics = saved.overlay || view === 'immersive';
        if (view === 'immersive') view = 'home';
        searchInput.value = page.search || '';
      }
    } catch {}
  }
  cfg = init.settings;
  installedTranslations = init.installedTranslations || [];
  deepseekKeySet = !!init.deepseekKeySet;
  // A development refresh can pair the new UI with the previous Python host.
  artistPortraitsAvailable = !window.otoraDev || !!init.artistPortraits || 'artistPhotos' in cfg;
  AlbumColors.restore(init.albumAccents);
  cfg.pulseKick ??= 100;
  cfg.pulseSnare ??= 100;
  regularLyricStyle = cfg.lyricStyle === 'classic' ? 'classic' : 'ambient';
  restoreLyricDefault();
  cfg.lyricStyle = defaultLyricStyle;
  LyricPins.load(init.lyricPins);
  cfg.lyricLayout ??= 'diagonal';
  cfg.progressStyle ??= 'wave';
  cfg.autoHideLyrics ??= true;
  cfg.lyricCountIn ??= true;
  cfg.autoBrightness ??= true;
  cfg.ambientDimming ??= true;
  cfg.adaptiveGpu ??= true;
  cfg.adaptiveFps ??= 60;
  cfg.lyricBrightness ??= 44;
  cfg.ambientPulse ??= 125;
  cfg.ambientRichness ??= 100;
  cfg.lyricSize ??= 29;
  cfg.lyricBlur ??= 100;
  cfg.lyricGlow ??= 100;
  cfg.lyricInk ??= 'auto';
  cfg.onlineLyrics ??= false;
  cfg.autoAlignLyrics ??= true;
  cfg.audioWordTiming ??= true;
  cfg.hideLyricCredits ??= true;
  summary = init.summary;
  state = init.state;
  if (cfg.pureListening || state.gpuBusy) syncRenderBudget();
  buildChrome();
  syncTheme();
  applyStatus(init.state);
  draw();
  if (restoreLyrics && track) toggleLyrics(true);
  document.fonts.ready.then(() => {
    indicate();
    fitTitle();
    if (view === 'immersive') reflowLyrics();
    canvasDirty = true;
  });
  requestPaint(true);
  poll();
  window.otoraReady = true;
}
window.addEventListener('pywebviewready', boot);
addEventListener('DOMContentLoaded', boot);

function ambientAtRest(light, live, strength) {
  if (!live) return !cfg.motion || !cfg.spectrum || light.rest === 1;
  // Keep listening for a new signal even after the shader has stopped.
  if (light.rest === 1) return AmbientLight.isSilent(state.spectrum, state.peak, true);
  return !strength && !AmbientLight.isSilent(state.spectrum, state.peak);
}
function paintLight(now) {
  if (cfg.pureListening || !cfg.spectrum || Artwork.pending || !visual.light || visual.fault) return true;
  const strength = cfg.motion ? cfg.ambientPulse / 100 : 0;
  const richness = cfg.ambientRichness / 100;
  // A seek can temporarily stop the decoder without a pause request.
  const frozen = visualsPaused();
  // Leave the last complete image on screen. A cover swap still gets one
  // frame of its own, even if the game outlasts the entire album.
  if (frozen && !visual.primeLight && visual.light.samples === Artwork.pixels &&
      visual.lastRichness === richness && lightCanvas.style.opacity === '0.9') return true;
  const reduced = reduceGraphics(), live = !frozen && !!cfg.motion && playRequested(state);
  if (!visual.primeLight && !canvasDirty && visual.settled &&
      ambientAtRest(visual.light, live, strength)) return true;
  // Opening primes the light synchronously. The following animation frame
  // and the accent tween also dirty the controls, but the shader uses only
  // the artwork, never that animated accent.
  if (!visual.primeLight && strength === visual.lastStrength &&
      richness === visual.lastRichness && visual.lastReduced === reduced &&
      now - visual.lastLight < effectInterval()) {
    const first = visual.lightPrimed;
    if (first && first.motion === cfg.motion && first.live === live &&
        first.pixels === Artwork.pixels && lightCanvas.style.opacity === '0.9') return first.settled;
    if (!canvasDirty || (cfg.motion && signal !== visual.lightSignal)) return false;
  }
  visual.lastLight = now;
  visual.lastStrength = strength;
  visual.lastRichness = richness;
  visual.lastReduced = reduced;
  try {
    const settled = visual.light.render(cfg.motion && !frozen ? now / 1000 : 0,
      live ? state.spectrum : null, live ? state.peak : 0, Artwork.pixels, visual.primeLight, strength, richness, reduced,
      frozen ? null : visual.mix);
    syncAmbientShade(lightCanvas, visual.light.rest);
    visual.lightPrimed = visual.primeLight && { motion: cfg.motion, live, pixels: Artwork.pixels, settled };
    visual.lightSignal = signal;
    visual.primeLight = false;
    if (lightCanvas.style.opacity !== '0.9') lightCanvas.style.opacity = .9;
    return settled;
  } catch (error) {
    visual.fault = true;
    lightCanvas.style.opacity = 0;
    console.warn('Ambient light', error);
    return true;
  }
}

// Keep the last quantised extent per row on each live canvas. A moving
// front only changes the cells it crosses and its two-cell accent.
const meterRows = new WeakMap();
function paintMeter(ctx, w, h, levels, color) {
  const pitch = Math.max(4, Math.round(h / 56)),
    rows = Math.floor(h * .76 / pitch), cols = Math.floor(w * .69 / pitch),
    x1 = w - 3 * pitch, y0 = (h - rows * pitch) / 2;
  const el = ctx.canvas;
  let cache = meterRows.get(el);
  const reset = !cache || cache.w !== w || cache.h !== h || cache.color !== color;
  if (reset) {
    ctx.clearRect(0, 0, w, h);
    cache = { w, h, color, counts: new Int32Array(rows) };
    meterRows.set(el, cache);
  }
  for (let i = 0; i < rows; i++) {
    const val = levels[54 - Math.floor(i * 52 / rows)];
    const amount = Math.round(
      cols * (0.04 + 0.96 * val) * Math.pow(Math.sin(((i + 0.55) / rows) * Math.PI), 0.68),
    );
    const previous = cache.counts[i], tip = i % 7 < 3 ? 2 : 0;
    if (!reset && amount === previous && (!tip || signal === cache.signal)) continue;
    const first = reset ? 0 : Math.max(0, Math.min(amount, previous) - tip),
      end = reset ? cols : Math.max(amount, previous),
      y = y0 + i * pitch;
    if (!reset) ctx.clearRect(x1 - (end - .5) * pitch, y - pitch / 2, (end - first) * pitch, pitch);
    for (let j = first; j < end; j++) {
      ctx.globalAlpha = j < amount ? 0.18 + (1 - j / cols) * 0.45 : 0.09;
      ctx.fillStyle = j < amount && j >= amount - tip ? signal : color;
      const size = j < amount ? pitch - 2 : 1.5;
      ctx.fillRect(x1 - j * pitch - size / 2, y - size / 2, size, size);
    }
    cache.counts[i] = amount;
  }
  cache.signal = signal;
}

// Classic view keeps the bar meter. Immersive mode gives the whole surface to the light.
function audioPaint(now, position) {
  const full = view === 'immersive';
  if (full && (cfg.lyricStyle === 'liquid' || cfg.lyricStyle === 'pulse')) {
    visual.settled = true;
    return;
  }
  if (full && cfg.lyricStyle === 'ambient') {
    visual.settled = paintLight(now) || visualsPaused();
    return;
  }
  // Spectrum samples arrive every 75 ms. Smooth between them at ~30 fps,
  // even on high-refresh monitors, and leave static canvases untouched.
  const reduced = reduceGraphics();
  if (visualsPaused() && cfg.spectrum) {
    visual.settled = true;
    return;
  }
  if (!canvasDirty && (!cfg.spectrum || !cfg.motion || now - visual.last < effectInterval())) return;
  const el = full ? $('#field') : $('#meter');
  if (!el) return;
  if (!cfg.spectrum) {
    const ctx = el.getContext('2d');
    ctx.resetTransform();
    ctx.clearRect(0, 0, el.width, el.height);
    meterRows.delete(el);
    visual.settled = true;
    return;
  }
  const w = el.clientWidth,
    h = el.clientHeight,
    d = Math.min(devicePixelRatio, reduced ? 1 : 2),
    ctx = el.getContext('2d');
  if (w < 5 || h < 5) {
    visual.settled = true;
    return;
  }
  const width = Math.round(w * d), height = Math.round(h * d);
  if (el.width !== width || el.height !== height) {
    if (el.width !== width) el.width = width;
    if (el.height !== height) el.height = height;
    meterRows.delete(el);
  }
  ctx.setTransform(d, 0, 0, d, 0, 0);
  const levels = (visual.levels ??= new Float32Array(64));
  const live = clockRunning(state) && cfg.motion,
    color = full || widePoster.matches || cfg.theme === 'dark' ? '#ffffff' : '#13191d';
  const dt = clamp((now - (visual.last || now - 16)) * 0.001, 0.001, 0.12);
  const rise = cfg.motion ? 1 - Math.exp(-19 * dt) : 1,
    fall = cfg.motion ? 1 - Math.exp(-6 * dt) : 1;
  visual.last = now;
  let settled = true;
  for (let k = 0; k < 64; k++) {
    const target = live
      ? Math.min(1, (state.spectrum?.[k] || 0) * 1.35)
      : samples.length
        ? Math.pow(samples[(k * 7 + 13) % samples.length], 2.5) * 0.8
        : 0.13;
    levels[k] += (target - levels[k]) * (target > levels[k] ? rise : fall);
    if (Math.abs(target - levels[k]) > 0.002) settled = false;
  }
  visual.settled = settled;
  if (!full) {
    // One-sided stepped form, contrasting the vertical typographic axis.
    paintMeter(ctx, w, h, levels, color);
  } else {
    // Bars never reach beyond the lower 52% of the canvas.
    ctx.clearRect(0, h * .47, w, h * .53);
    const step = Math.max(6, w / 176),
      cols = Math.floor(w / step);
    for (let j = 0; j < cols; j++) {
      const val = levels[Math.floor((j / cols) * 64)],
        length = h * (0.08 + val * 0.44);
      ctx.fillStyle = j % 13 ? color : signal;
      ctx.globalAlpha = 0.07 + val * 0.1;
      ctx.fillRect(j * step, h - length, step * 0.64, length);
    }
  }
  ctx.globalAlpha = 1;
}
