'use strict';
const $ = (s) => document.querySelector(s);
const root = document.documentElement;
function svg(name, size = 16) {
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icons[name]}</svg>`;
}
function button(cmd, icon, name, cls = '') {
  return `<button type="button" class="${cls}" data-cmd="${cmd}" title="${name}" aria-label="${name}">${svg(icon)}</button>`;
}
$('#shortcuts').innerHTML =
  button('preferences', 'settings', '迷你条设置') + button('hide', 'x', '收起迷你播放条');
$('#controls').innerHTML =
  button('favorite', 'heart', '我喜欢') + '<div class="transport">' +
  button('previous', 'skip-back', '上一首') + button('toggle', 'play', '播放') +
  button('next', 'skip-forward', '下一首') + '</div>' +
  '<div class="level">' + svg('volume-2') +
  '<div class="volumeRail"><input type="range" min="0" max="100" id="volume" aria-label="音量">' +
  '<canvas aria-hidden="true" hidden></canvas></div></div>';

const volume = $('#volume'), controls = $('#controls');
const control = name => $(`[data-cmd="${name}"]`);
let snapshot, lyrics, coverColor, timer, messageTimer, pending, rerun, volumeTimer, writing, queued;
let parked = false, refreshOnWake = false, coverRequest = 0, lyricRequest = 0;
async function api(op, p = {}) {
  const response = await window.pywebview.api.invoke(op, p);
  if (response.error) throw Error(response.error);
  return response.data;
}
function warn(error) {
  const output = $('output');
  output.textContent = error.message;
  output.hidden = false;
  clearTimeout(messageTimer);
  messageTimer = setTimeout(() => { output.hidden = true; }, 2600);
}
function syncColor() {
  const accent = snapshot.coverAccent && coverColor || snapshot.accent;
  if (accent) root.style.setProperty('--signal', accent);
}
async function loadCover(id) {
  const request = ++coverRequest;
  const cover = $('#cover');
  const url = id && (await api('covers', {ids:[id]}))[id];
  if (request !== coverRequest) return;
  const img = new Image();
  if (url) {
    img.alt = '';
    img.src = url;
    await img.decode().catch(() => {});
  }
  if (request !== coverRequest) return;
  const haze = $('#haze');
  const oldCover = cover.querySelector('img'), oldWash = haze.querySelector('img');
  coverColor = null;
  if (img.naturalWidth) {
    cover.replaceChildren(img);
    haze.replaceChildren(img.cloneNode());
    coverColor = OtoraPalette.extract(img);
  } else {
    cover.innerHTML = svg('audio-lines', 24);
    haze.replaceChildren();
  }
  syncColor();
  for (const [layer, old] of [[cover, oldCover], [haze, oldWash]]) {
    if (!old || old.src === url || !snapshot.motion) continue;
    layer.append(old);
    const fade = old.animate([{opacity:1}, {opacity:0}], {duration:390, easing:'ease-out'});
    fade.oncancel = fade.onfinish = () => old.remove();
  }
}
function currentLine() {
  if (!lyrics?.synced) return null;
  const time = snapshot.position + (lyrics.offset || 0) + .0005;
  const rows = lyrics.lines;
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (rows[mid].start <= time) lo = mid + 1;
    else hi = mid;
  }
  return rows[lo - 1];
}
function put(key, value) {
  const el = $(key);
  if (el.textContent !== value) el.textContent = el.title = value;
}
function lines() {
  const line = currentLine();
  put('#line', line?.text || snapshot.track?.artist || '');
  put('#translation', !snapshot.pureListening && snapshot.mini.bilingual ? line?.translations?.[0] || line?.localTranslation || '' : '');
}
async function loadLyrics(id, revision) {
  const request = ++lyricRequest;
  const result = await api('lyrics', {id});
  if (request !== lyricRequest || snapshot.track?.id !== id || snapshot.lyricRevision !== revision) return;
  const source = result.lines;
  if (result.hideLyricCredits && (result.creditLines?.length || result.reviewedCredits?.length)) {
    const hidden = new Set([...(result.creditLines || []), ...(result.reviewedCredits || [])]);
    result.lines = result.lines.filter((_, i) => !hidden.has(i));
  }
  lyrics = result;
  lines();
  // Completion updates miniStatus.lyricRevision; the next read uses the cache.
  if (!snapshot.pureListening && result.reviewCredits && result.timingKey)
    api('lyricCredits', {id, key:result.timingKey}).catch(warn);
  if (!snapshot.pureListening && snapshot.mini.bilingual && result.timingKey && source.some(row => !row.translations?.length)) {
    const op = snapshot.deepseekTranslation ? 'translateLyrics' : 'localTranslations';
    const translated = await api(op, {id, key:result.timingKey});
    if (request !== lyricRequest || lyrics !== result || snapshot.lyricRevision !== revision ||
        translated?.translations?.length !== source.length) return;
    source.forEach((row, i) => { row.localTranslation = translated.translations[i]; });
    lines();
  }
}
function volumeLevel() {
  volume.style.setProperty('--at', volume.value + '%');
  volume.setAttribute('aria-valuetext', volume.value + '%');
  volume.title = '音量 ' + volume.value + '%';
}
function paint(state) {
  const prev = snapshot;
  snapshot = state;
  const {mini, track, playing} = state;
  root.classList.toggle('still', !state.motion);
  root.classList.toggle('pureListening', !!state.pureListening);
  root.classList.toggle('passthrough', mini.passthrough);
  root.classList.toggle('ambient', mini.skin === 'ambient');
  if (!resizeDrag && !resizing) setHeight(mini.height ?? 78);
  if (!mini.visible) return parkStrip();
  if (mini.passthrough) resetHover();
  const opening = shown || !prev?.mini.visible;
  if (opening || prev.mini.passthrough !== mini.passthrough) {
    if (opening && state.motion) intro();
    shown = false;
    if (root.matches(':hover')) enterStrip();
  }
  // A native move can defer a resize until the primary button is released.
  if (!expanding && typeof mini.expanded === 'boolean' && mini.expanded !== expanded) {
    nativeExpanded = mini.expanded;
    syncExpansion();
  }
  const changed = opening || refreshOnWake || prev.track?.id !== track?.id;
  refreshOnWake = false;
  if (changed) {
    loadCover(track?.id).catch(warn);
    if (!opening && prev.track?.id !== track?.id && state.motion) {
      $('#copy').animate([{opacity:.1,translate:'0 3px'}, {opacity:1,translate:'none'}],
        {duration:285,easing:'ease-out'});
    }
  }
  if (changed || prev.lyricRevision !== state.lyricRevision || prev.mini.bilingual !== mini.bilingual ||
      prev.pureListening !== state.pureListening) {
    if (changed) lyrics = null;
    if (track) loadLyrics(track.id, state.lyricRevision).catch(warn);
  }
  syncColor();
  put('#song', track?.title || 'OTORA');
  lines();
  if (prev?.playing !== playing || changed) {
    const toggle = control('toggle');
    toggle.innerHTML = svg(playing ? 'pause' : 'play');
    toggle.title = playing ? '暂停' : '播放';
    toggle.setAttribute('aria-label', toggle.title);
  }
  control('favorite').disabled = !track || !!track.online;
  control('favorite').setAttribute('aria-pressed', String(!!track?.favorite));
  if (!writing && queued == null) {
    volume.value = Math.round(state.volume * 100);
    volumeLevel();
  }
}
// A hidden form may not deliver visibilitychange. A native hidden status
// parks the same timer and invalidates replies still in flight on the bridge.
function parkStrip() {
  parked = refreshOnWake = true;
  clearTimeout(timer);
  resetHover();
  ++coverRequest;
  ++lyricRequest;
  lyrics = null;
}
async function poll() {
  clearTimeout(timer);
  if (parked || document.hidden || !window.pywebview?.api?.invoke) return;
  if (pending) { rerun = true; return; }
  pending = true;
  try {
    const state = await api('miniStatus');
    if (!rerun && !parked && !document.hidden) paint(state);
  } catch (error) {
    if (!snapshot) warn(error);
  } finally {
    pending = false;
    if (!parked && !document.hidden) {
      const delay = !snapshot?.mini.visible ? 800 :
        snapshot.pureListening ? (snapshot.playing ? 250 : 500) :
        snapshot.playing || snapshot.fadingOut ? 140 : 260;
      timer = setTimeout(poll, rerun ? 0 : delay);
    }
    rerun = false;
  }
}
async function sendVolume() {
  if (writing || queued == null) return;
  writing = true;
  const value = queued;
  queued = null;
  try {
    await api('config', {volume: value});
  } catch (e) { warn(e); }
  finally {
    writing = false;
    if (queued != null) sendVolume();
    else poll();
  }
}
bindVolumeRange($('.level'), volume);
volume.oninput = () => {
  volumeLevel();
  queued = +volume.value / 100;
  volumeTimer ??= setTimeout(() => {
    volumeTimer = null;
    sendVolume();
  }, 35);
};
// Expand the native client area only while the controls are in use.
let hoverTimer, fitTimer, expanded = false, nativeExpanded = false, expanding = false, shown = false;
const controlHeight = 42;
let displayHeight = 78;
// A successful native resize request can precede the WebView resize, or
// leave the viewport unchanged entirely. Keep the same controls reachable.
function fitControls() {
  if (fitTimer || resizeDrag || resizing || !root.classList.contains('expanded')) return;
  root.classList.toggle('compact', innerHeight + 1 < displayHeight + controlHeight);
}
window.addEventListener('resize', fitControls);
function setHeight(px) {
  displayHeight = px;
  root.style.setProperty('--height', px + 'px');
  fitControls();
}
function intro() {
  $('#cover').animate([{opacity:.35, transform:'scale(.92)'}, {opacity:1, transform:'none'}],
    {duration:300, easing:'cubic-bezier(.2,.8,.2,1)'});
  $('#copy').animate([{opacity:0, translate:'9px 0'}, {opacity:1, translate:'0 0'}],
    {duration:280, delay:35, fill:'backwards', easing:'ease-out'});
}
async function syncExpansion() {
  if (expanding) return;
  expanding = true;
  try {
    while (nativeExpanded !== expanded) {
      const next = expanded;
      await api('mini', {action:'expand', expanded:next});
      nativeExpanded = next;
    }
  } catch (e) { warn(e); }
  finally { expanding = false; }
}
function resetHover() {
  clearTimeout(hoverTimer);
  clearTimeout(fitTimer);
  hoverTimer = fitTimer = null;
  expanded = nativeExpanded = false;
  controls.style.top = '';
  root.classList.remove('expanded', 'compact');
}
function enterStrip() {
  if (!snapshot?.mini.visible || snapshot.mini.passthrough || document.hidden) return;
  clearTimeout(hoverTimer);
  hoverTimer = null;
  if (!expanded) {
    fitTimer = setTimeout(() => {
      fitTimer = null;
      fitControls();
    }, 150);
  }
  expanded = true;
  root.classList.add('expanded');
  fitControls();
  syncExpansion();
}
function leaveStrip() {
  if (hoverTimer || resizeDrag || volume.matches(':active') || !expanded) return;
  hoverTimer = setTimeout(() => {
    root.classList.remove('expanded');
    controls.style.top = '';
    hoverTimer = setTimeout(() => {
      hoverTimer = null;
      clearTimeout(fitTimer);
      fitTimer = null;
      root.classList.remove('compact');
      expanded = false;
      syncExpansion();
    }, snapshot.motion ? 160 : 0);
  }, 105);
}
root.addEventListener('pointerenter', enterStrip);
root.addEventListener('pointermove', e => {
  if ((!expanded || hoverTimer) && !e.buttons) enterStrip();
});
root.addEventListener('pointerleave', leaveStrip);
// A delayed WebView resize can move the compact row between down and up.
// Hold its position for this press, without capturing a drag off a button.
controls.addEventListener('pointerdown', e => {
  if (e.isPrimary && e.button === 0 && root.classList.contains('compact')) {
    controls.style.top = controls.offsetTop + 'px';
  }
});
for (const event of ['pointerup', 'pointercancel']) {
  window.addEventListener(event, e => {
    if (e.isPrimary) controls.style.top = '';
    requestAnimationFrame(() => {
      if (!root.matches(':hover')) leaveStrip();
    });
  });
}
let moveStart;
const display = $('#display'), grip = $('#resize');
display.onpointerdown = e => {
  if (!e.isPrimary || e.button !== 0 || snapshot?.mini.passthrough) return;
  moveStart = {x:e.clientX, y:e.clientY};
  display.setPointerCapture(e.pointerId);
};
display.onpointermove = e => {
  if (!moveStart || !(e.buttons & 1)) return;
  if (Math.hypot(e.clientX - moveStart.x, e.clientY - moveStart.y) < 3) return;
  const origin = moveStart;
  moveStart = null;
  display.releasePointerCapture(e.pointerId);
  api('mini', {action:'drag', ...origin}).catch(warn);
};
display.onpointerup = display.onlostpointercapture = () => { moveStart = null; };
display.ondblclick = () => api('mini', {action:'restore'}).catch(warn);

// Use screen coordinates so moving the far corner doesn't change the start
// position. Coalesce bridge calls but always deliver the final dimensions.
let resizeDrag, resizing = false, nextSize, resizeTimer;
async function flushSize() {
  if (resizing || !nextSize) return;
  resizing = true;
  try {
    const size = nextSize;
    nextSize = null;
    await api('mini', {action:'settings', ...size});
  } catch (error) { warn(error); }
  finally {
    resizing = false;
    if (nextSize) flushSize();
    else if (!resizeDrag) poll();
  }
}
grip.onpointerdown = e => {
  if (!e.isPrimary || e.button !== 0 || snapshot?.mini.passthrough) return;
  grip.setPointerCapture(e.pointerId);
  resizeDrag = {x:e.screenX, y:e.screenY, width:innerWidth, height:displayHeight};
};
grip.onpointermove = e => {
  if (!resizeDrag) return;
  const {x,y,width,height} = resizeDrag;
  nextSize = {
    width:Math.max(340, Math.min(920, Math.round(width + e.screenX - x))),
    height:Math.max(68, Math.min(136, Math.round(height + e.screenY - y))),
  };
  setHeight(nextSize.height);
  resizeTimer ??= setTimeout(() => { resizeTimer = null; flushSize(); }, 40);
};
grip.onlostpointercapture = () => {
  resizeDrag = null;
  flushSize();
  if (!root.matches(':hover')) leaveStrip();
};
$('#mini').onclick = async e => {
  const cmd = e.target.closest('button')?.dataset.cmd;
  if (!cmd || !snapshot || snapshot.mini.passthrough) return;
  try {
    const {track} = snapshot;
    if (['previous', 'toggle', 'next'].includes(cmd)) await api('control', {action:cmd});
    else if (cmd === 'favorite' && track && !track.online) await api('favorite', {id:track.id, value:!track.favorite});
    else if (cmd === 'hide' || cmd === 'preferences') await api('mini', {action:cmd});
    poll();
  } catch (error) { warn(error); }
};
window.addEventListener('miniShown', () => {
  resetHover();
  parked = false;
  shown = true;
  poll();
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) parkStrip();
  else {
    parked = false;
    poll();
  }
});
if (window.pywebview?.api?.invoke) poll();
else window.addEventListener('pywebviewready', poll, {once:true});
