'use strict';

// Native and audio-aligned words share the source timebase. Neither changes
// the line cues used for seeking or calibration.
let lineIndex = -1, rowTimings = [], activeWords = [], renderedLyrics;
let browsingLyrics = false;
const scrollingRows = new Map();

function releaseLyrics() {
  if (!browsingLyrics) return;
  clearTimeout(timers.follow);
  const el = $('#verses');
  el?.classList.remove('browsing', 'calibrating');
  browsingLyrics = false;
  if ($('#lyricCue')) hide('#lyricCue');
}
function followLine() {
  releaseLyrics();
  if (view !== 'immersive') return;
  const old = lineIndex;
  syncLines(currentTime());
  if (old === lineIndex) scrollLine();
}
function pauseLyricFollow() {
  if (!lyrics.synced || !lyrics.lines?.length || lyrics !== renderedLyrics || scrub) return;
  const el = $('#verses');
  // Transfer the current visual offset to the real scroll container before
  // handing control to a wheel or touch gesture.
  if (scrollingRows.size) {
    const offset = rowOffset(el.children[lineIndex]);
    stopRoll();
    el.scrollTop -= offset;
  }
  browsingLyrics = true;
  el.classList.add('browsing');
  return el;
}
function browseLyrics() {
  const el = pauseLyricFollow();
  if (el && !el.classList.contains('calibrating')) later('follow', followLine, 3800);
}
// Only the explicit command in lyric settings may suspend following indefinitely.
function startLyricCalibration() {
  const el = pauseLyricFollow();
  if (!el) return;
  clearTimeout(timers.follow);
  el.classList.add('calibrating');
  show('#lyricCue');
  el.focus({preventScroll:true});
}
function bindLyricScroll(el) {
  el.onwheel = el.ontouchmove = browseLyrics;
  // Native touch panning remains available. Capture a mouse drag on the
  // container only after the threshold so a normal row click still seeks.
  let drag;
  el.onpointerdown = e => {
    if (!lyrics.synced || e.button !== 0) return;
    // Sample on the beat. Commit only on a click, after ruling out a drag.
    const row = e.target.closest('button[data-act^="line."]');
    if (row) row.cuePosition = el.classList.contains('calibrating') ? currentTime() : null;
    if (e.pointerType !== 'mouse') return;
    drag = { id: e.pointerId, y: e.clientY };
  };
  el.onpointermove = e => {
    if (drag?.id !== e.pointerId || !(e.buttons & 1)) return;
    const dy = drag.y - e.clientY;
    if (drag.top == null) {
      if (Math.abs(dy) < 5) return;
      if (!pauseLyricFollow()) return;
      clearTimeout(timers.follow);
      drag.top = el.scrollTop;
      el.setPointerCapture(e.pointerId);
      el.classList.add('dragging');
    }
    if (browsingLyrics) el.scrollTop = drag.top + dy;
  };
  el.onpointerup = el.onpointercancel = el.onlostpointercapture = e => {
    if (drag?.id !== e.pointerId) return;
    if (drag.top != null && browsingLyrics) browseLyrics();
    drag = null;
    el.classList.remove('dragging');
  };
}
function disposeLines() {
  releaseLyrics();
  stopRoll();
  lineIndex = -1;
  activeWords = [];
  rowTimings = [];
  renderedLyrics = null;
}
// Keep the same paragraph in view across a font or translation change.
// A new track or a different source should still open at the first line.
function rememberReadingPosition() {
  const el = $('#verses');
  if (renderedLyrics !== lyrics || !el || (!el.classList.contains('plain') && !browsingLyrics) || el.scrollTop < 1) return;
  if (el.scrollHeight - el.clientHeight - el.scrollTop < 1) {
    return () => { el.scrollTop = el.scrollHeight; };
  }
  const middle = innerHeight / 2;
  let lo = 0, hi = el.children.length;
  while (lo < hi) {
    const i = (lo + hi) >>> 1;
    if (el.children[i].getBoundingClientRect().bottom <= middle) lo = i + 1;
    else hi = i;
  }
  const top = el.children[lo]?.getBoundingClientRect().top;
  if (top == null) return;
  return () => {
    const row = el.children[lo];
    if (row) el.scrollTop += row.getBoundingClientRect().top - top;
  };
}
function fadeLyricsOut() {
  const el = $('#verses');
  if (!el || !el.childElementCount) return;
  releaseLyrics();
  // The outgoing words can still be seen briefly but cannot seek the new song.
  el.inert = true;
  if (!canMove()) {
    el.replaceChildren();
    return;
  }
  // Keep the reading column's projection intact during track changes.
  const style = getComputedStyle(el);
  return el.animate([
    {opacity: style.opacity, translate: style.translate},
    {opacity: 0, translate: '0 -7px'},
  ], {duration: 135, fill: 'forwards', easing: 'ease-out'}).finished;
}
// A new source or lyric version supplies a new array. Keep the markup
// and word estimates only as long as those lines are in use. Offsets are
// applied by the playback clock and don't change the original word times.
const preparedScores = new WeakMap();
// Use a compact array in every playback path, including seeking and keyboard
// navigation. The editor and the bridge always address the full document.
function displayLyrics(doc) {
  if (!doc.creditLines?.length) return doc;
  const allLines = doc.allLines || doc.lines;
  const hidden = new Set(doc.creditLines);
  const lines = cfg.hideLyricCredits ? allLines.filter((_, i) => !hidden.has(i)) : allLines;
  return {...doc, allLines, lines};
}
function toggleCredits(checked) {
  const change = configure({hideLyricCredits:checked});
  if (lyrics.creditLines?.length) {
    Object.assign(lyrics, displayLyrics(lyrics));
    if (view === 'immersive') writeLines();
    else scheduleLyricPrep();
  }
  return change;
}
function prepareLyricRows({lines: rows, synced, forceWords}) {
  if (!rows?.length) return {timings: [], mode: '', hasTranslations: false, html: ''};
  const {translations} = cfg;
  const audioWordTiming = !!(cfg.audioWordTiming || forceWords);
  const saved = preparedScores.get(rows);
  if (saved && saved.synced === synced && saved.translations === translations &&
      saved.audioWordTiming === audioWordTiming) return saved;

  // A file can mix native word cues, audio-aligned lines and lines for
  // which the audio offers no reliable timing. Keep the latter whole.
  let audioAligned = false;
  const timings = rows.map(row => {
    if (row.words?.length) return row.words;
    if (!synced || !audioWordTiming || !row.estimatedWords?.length) return [];
    audioAligned = true;
    return row.estimatedWords;
  });
  const mode = !synced ? '纯文本，可手动滚动阅读' : audioAligned ? '音频逐字对齐' :
    timings.some(row => row.length) ? '逐字同步' : '逐行同步';
  const hasTranslations = rows.some(row => row.translations?.length);
  const html = rows.map((line, i) => {
    const label = esc(line.text);
    const translation = translations
      ? (line.translations || []).map(t => '<small>' + esc(t) + '</small>').join('') : '';
    if (!synced) return '<p>' + label + translation + '</p>';
    // Off-screen rows only need text and their native scroll geometry.
    // Keep word boundaries and whitespace from the synchronized source.
    const text = timings[i].length ? esc(timings[i].map(w => w.text).join('')) : label;
    return '<button type="button" data-act="line.' + i + '" aria-label="' + label +
      '"><span class="original">' + text + '</span>' + translation + '</button>';
  }).join('');
  const result = {synced, translations, audioWordTiming, timings, mode, hasTranslations, html};
  preparedScores.set(rows, result);
  return result;
}
function syncLyricActivity() {
  const el = $('#verses');
  if (!el || el.inert || listening.dataset.track !== String(track?.id)) return;
  const compact = !!lyrics.lines?.length;
  const reading = lyrics.status === 'reading' || lyricSearchState().status === 'loading';
  const pending = !compact && !lyrics.status && cfg.onlineLyrics && lyrics.canSearch;
  // In-progress messages use an ellipsis. A short outcome notice stays still.
  const busy = lyrics.activity ? lyrics.activity.endsWith('…')
    : !!(reading || lyrics.analysisKey || (pending && state.playing));
  let message = lyrics.activity;
  if (!message && reading) message = onlineHints[lyricSearchState().status];
  if (!message && lyrics.analysisKey) message = lyrics.synced ? '正在匹配逐字时间…' : '正在对齐歌词…';
  if (!message && !compact) message = pending
    ? (state.playing ? '正在准备查找歌词…' : '播放后自动查找歌词')
    : onlineHints[lyrics.status] || '未找到本地歌词';

  // The scroller is indexed by cue number. Keep even temporary status text
  // outside it so that a refresh never displaces a line or steals a click.
  let hint = $('#lyricActivity');
  if (!message) {
    if (hint) hint.hidden = true;
    return;
  }
  if (!hint) {
    el.insertAdjacentHTML('afterend', '<div id="lyricActivity" role="status" aria-atomic="true">' +
      '<span aria-hidden="true"><i></i><i></i><i></i><i></i></span><span></span>' +
      '<button type="button" data-act="changeLyricVersion" hidden>换版本</button></div>');
    hint = $('#lyricActivity');
  }
  hint.classList.toggle('compact', compact);
  hint.classList.toggle('busy', busy);
  hint.hidden = false;
  const text = hint.children[1];
  if (text.textContent !== message) text.textContent = message;
  hint.lastElementChild.hidden = !lyrics.offerVersions;
  hint.classList.toggle('matched', !!lyrics.offerVersions);
}
function writeLines(changingTrack = false) {
  const el = $('#verses');
  if (!el) return;
  const reveal = changingTrack || el.classList.contains('waitingLyrics');
  const restore = rememberReadingPosition();
  disposeLines();
  renderedLyrics = lyrics;
  const prepared = prepareLyricRows(lyrics);
  rowTimings = prepared.timings;
  el.setAttribute('aria-description', prepared.mode);
  const toggle = $('[data-act="translate"]');
  toggle.hidden = !prepared.hasTranslations;
  toggle.classList.toggle('engaged', !!cfg.translations);
  toggle.setAttribute('aria-pressed', String(!!cfg.translations));
  syncLyricActivity();
  // A fresh scroller already starts at zero. Writing to it now would force
  // layout once with an empty column and again with the finished score.
  if (el.childElementCount) el.scrollTop = 0;
  if (!rowTimings.length) {
    // Never flash the empty-state buttons between a disk read and a lookup.
    if (lyrics.activity || lyrics.status === 'reading' || lyrics.status === 'loading' ||
        (cfg.onlineLyrics && lyrics.canSearch && !lyrics.status)) {
      el.className = 'waitingLyrics';
      el.replaceChildren();
      return;
    }
    el.className = 'emptyLyrics';
    el.innerHTML = '<div class="blankLrc inline">' +
      (lyrics.canSearch ? label('searchLyrics', 'search', '搜索歌词', '') : '') +
      label('loadLrc', 'file-plus-2', '关联歌词', '') + '</div>';
    return;
  }
  el.className = lyrics.synced ? 'timed' : 'plain';
  el.innerHTML = prepared.html;
  bindLyricScroll(el);
  el.onkeydown = (e) => {
    if (el.classList.contains('plain') && (e.key === 'PageDown' || e.key === 'PageUp')) {
      // The ambient scroll surface extends behind the controls. Paging by its
      // full height would skip text between two consecutive visible passages.
      e.preventDefault();
      const bounds = el.getBoundingClientRect();
      const top = Math.max(bounds.top, $('#listenTools').getBoundingClientRect().bottom);
      const bottom = Math.min(bounds.bottom, $('#deck').getBoundingClientRect().top);
      el.scrollBy({top: (bottom - top) * (e.key === 'PageDown' ? .8 : -.8),
        behavior: canMove() ? 'smooth' : 'auto'});
      return;
    }
    if (['PageDown','PageUp','Home','End','ArrowUp','ArrowDown'].includes(e.key)) browseLyrics();
  };
  restore?.();
  syncLines(currentTime());
  if (reveal && canMove()) el.animate([
    {opacity: 0, translate: '0 10px'}, {opacity: 1, translate: '0 0'},
  ], {duration: 320, easing: 'cubic-bezier(.19,.8,.25,1)'});
}

function stopRoll() {
  for (const animation of scrollingRows.values()) animation.cancel();
  scrollingRows.clear();
}
function rowOffset(row) {
  if (!scrollingRows.has(row)) return 0;
  return parseFloat(getComputedStyle(row).translate.split(' ')[1]) || 0;
}
function scrollLine(force = false) {
  const el = $('#verses');
  const active = el?.children[lineIndex];
  if (!active || !lyrics.synced || el.classList.contains('calibrating') || (!force && browsingLyrics)) return;
  const height = el.clientHeight;
  // Use one normal row as the unit, excluding wraps and translations.
  const style = getComputedStyle(active);
  const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  const strideY = parseFloat(style.lineHeight) + padding;
  // The ambient scroller extends under the bars. Its scroll padding projects
  // the classic reading area onto it, even while the bars are hidden.
  const top = parseFloat(getComputedStyle(el).scrollPaddingTop);
  const readingHeight = el.parentElement.clientHeight;
  const fade = parseFloat(style.getPropertyValue('--follow-fade')) / 100;
  // In a short window or a tall verse, keep the first line fully visible.
  const anchor = top + Math.max(readingHeight * .48 - 1.4 * strideY,
    readingHeight * fade + (active.offsetHeight - padding) / 2);
  const target = active.offsetTop + active.offsetHeight * .5 - anchor;
  const from = el.scrollTop;
  const immediate = force || !canMove() || !!scrub;
  // Commit native scroll once. Counter-translate only the visible neighbours
  // and let the compositor settle each row, preserving interrupted positions.
  const offsets = new Map();
  if (!immediate) for (const row of scrollingRows.keys()) offsets.set(row, rowOffset(row));
  stopRoll();
  el.scrollTop = target;
  const landed = el.scrollTop;
  const delta = landed - from;
  if (immediate || !height || (!delta && !offsets.size)) return;
  const jump = Math.abs(delta) > height * 0.82;
  const stride = jump ? Math.sign(delta) * 25 : delta;
  const order = Math.sign(stride) || 1;
  const seconds = lyrics.lines[lineIndex].end - lyrics.lines[lineIndex].start;
  const duration = jump ? 320 : clamp(seconds * 710, 315, 590);
  // Measure the union of both viewports before starting any animations.
  // Include interrupted translations and a spare row for the blur at each edge.
  const rows = el.children;
  let upper = landed - Math.max(0, stride), lower = landed + height - Math.min(0, stride);
  if (!jump) for (const offset of offsets.values()) {
    upper = Math.min(upper, from - offset);
    lower = Math.max(lower, from + height - offset);
  }
  let first = lineIndex, last = lineIndex;
  while (first > 0 && rows[first].offsetTop > upper) first--;
  while (last + 1 < rows.length && rows[last + 1].offsetTop < lower) last++;
  const end = Math.min(last + 1, rows.length - 1);
  for (let i = Math.max(0, first - 1); i <= end; i++) {
    const row = rows[i];
    const shift = stride + (jump ? 0 : offsets.get(row) || 0);
    if (Math.abs(shift) < 0.5) continue;
    const delay = clamp(1 + order * (i - lineIndex), 0, 5) * (jump ? 9 : 19);
    const anim = row.animate([{translate: '0 ' + shift + 'px'}, {translate: '0 0'}], {
      duration, delay, fill:'backwards', easing:'cubic-bezier(.21,.76,.19,1)',
    });
    scrollingRows.set(row, anim);
    anim.onfinish = () => {
      if (scrollingRows.get(row) === anim) scrollingRows.delete(row);
    };
  }
}
// Only expand word spans near the playing line. Prepare neighbouring cues
// before they enter the reading area, and keep the DOM bounded after seeks.
function mountWordWindow(rows, index, added = false) {
  const radius = 8;
  if (lineIndex >= 0) {
    for (let i = Math.max(0, lineIndex - radius); i <= Math.min(rowTimings.length - 1, lineIndex + radius); i++) {
      if (Math.abs(i - index) <= radius || !rowTimings[i].length) continue;
      const text = rows[i].firstElementChild;
      text.replaceChildren(text.textContent);
    }
  }
  for (let i = Math.max(0, index - radius); i <= Math.min(rowTimings.length - 1, index + radius); i++) {
    if (!rowTimings[i].length) {
      const text = rows[i].firstElementChild;
      if (added && text.childElementCount) text.replaceChildren(text.textContent);
      continue;
    }
    if (lineIndex >= 0 && Math.abs(i - lineIndex) <= radius && !(added && lyrics.lines[i].estimatedWords))
      continue;
    rows[i].firstElementChild.innerHTML = rowTimings[i]
      .map(word => '<span class="wordSlot"><span class="word">' + esc(word.text) + '</span></span>').join('');
  }
}
// Word analysis can finish while the user is scrolling, calibrating or seeking.
// Keep the rows, scroll position and any in-flight animations on the same score.
function applyWordOverlay(next) {
  if (!lyrics.synced || !next.synced || next.analysisKey || renderedLyrics !== lyrics ||
      lyrics.versionId !== next.versionId || lyrics.source !== next.source ||
      lyrics.timingKey !== next.timingKey || lyrics.forceWords !== next.forceWords ||
      lyrics.lines.length !== next.lines.length) return false;
  const el = $('#verses');
  if (!el || el.inert || lineIndex < 0 || el.children.length !== next.lines.length) return false;
  const unchanged = next.lines.every((row, i) => {
    const old = lyrics.lines[i];
    return row.start === old.start && row.end === old.end && row.text === old.text &&
      JSON.stringify(row.translations) === JSON.stringify(old.translations) &&
      JSON.stringify(row.words) === JSON.stringify(old.words);
  });
  if (!unchanged) return false;
  lyrics.lines = next.lines;
  lyrics.allLines = next.allLines;
  const prepared = prepareLyricRows(lyrics);
  rowTimings = prepared.timings;
  el.setAttribute('aria-description', prepared.mode);
  mountWordWindow(el.children, lineIndex, true);
  activeWords = wordCells(el.children[lineIndex], lineIndex);
  syncLines(currentTime());
  return true;
}
function wordCells(line, index) {
  return $$('.word', line).map((span, k) => ({span, word:rowTimings[index][k], last:-1}));
}
function syncLines(position) {
  if (!lyrics?.synced || !lyrics.lines?.length || !rowTimings.length) return;
  const el = $('#verses');
  if (!el || listening.dataset.track !== String(track?.id)) return;
  const time = position + (lyrics.offset || 0);
  let lo = 0, hi = lyrics.lines.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    // A saved correction rounds to the nearest millisecond, even on pause.
    if (lyrics.lines[mid].start <= time + .0005) lo = mid + 1;
    else hi = mid;
  }
  const i = Math.max(0, lo - 1);
  if (!el.children[i]) return;
  if (scrub && browsingLyrics) {
    releaseLyrics();
    scrollLine(true);
  }
  if (scrub && scrollingRows.size) scrollLine(true);
  if (lineIndex !== i) {
    const first = lineIndex < 0;
    const previous = el.children[lineIndex];
    previous?.classList.remove('at');
    previous?.removeAttribute('aria-current');
    mountWordWindow(el.children, i);
    lineIndex = i;
    const line = el.children[i];
    line.classList.add('at');
    line.setAttribute('aria-current', 'true');
    activeWords = wordCells(line, i);
    scrollLine(first || listening.inert);
  }
  // Fill follows the audio clock, including reverse seeks and pauses. Only
  // tokens whose progress changed since the previous frame incur a style write.
  for (const cell of activeWords) {
    const {span, word} = cell;
    const length = word.end - word.start;
    const p = clamp((time - word.start) / (length || 0.001));
    const moving = !!cfg.motion && !scrub && p > 0 && p < 1;
    if (p === cell.last && moving === cell.moving) continue;
    cell.last = p;
    cell.moving = moving;
    const heat = !moving ? 0 :
      Math.sin(Math.PI * p) ** 0.8 * clamp(length * 1.35, 0.2, 1);
    // Share the clock, but keep the underline on the stationary slot.
    span.parentElement.style.setProperty('--word', (100 * p).toFixed(2) + '%');
    span.style.setProperty('--heat', heat.toFixed(3));
    span.classList.toggle('lit', p > 0 && p < 1);
    span.classList.toggle('done', p >= 1);
  }
}
