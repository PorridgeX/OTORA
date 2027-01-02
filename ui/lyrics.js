'use strict';

// Native and audio-aligned words share the source timebase. Neither changes
// the line cues used for seeking or calibration.
let lineIndex = -1, rowTimings = [], activeWords = [], renderedLyrics;
let scoreRows = [], lyricBpm = null, beatPlan;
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
  syncLines(currentTime(), false, true);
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
// Follow the sleeve edge with horizontal offsets only. Read
// layout in one pass, including one viewport of overscan for rolling cues.
// The word playback clock never needs to measure or reposition the column.
function projectLyrics(el) {
  if (!el?.isConnected || el.classList.contains('emptyLyrics')) return;
  if (listening.classList.contains('ambientLyrics') || innerWidth < innerHeight) {
    el.rowSlope = 0;
    return;
  }
  const height = el.clientHeight;
  if (!height) return;
  const rows = el.children, top = el.scrollTop;
  el.projectedTop = top;
  const origin = el.offsetTop - top;
  const slope = el.rowSlope = .098 * innerWidth / el.parentElement.clientHeight;
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const i = (lo + hi) >>> 1;
    if (rows[i].offsetTop + rows[i].offsetHeight < top - height) lo = i + 1;
    else hi = i;
  }
  const insets = [];
  for (let i = lo; i < rows.length && rows[i].offsetTop < top + 2 * height; i++) {
    insets.push(slope * (origin + rows[i].offsetTop + rows[i].offsetHeight / 2));
  }
  insets.forEach((x, i) => rows[lo + i].style.setProperty('--row-inset', x + 'px'));
}
const lyricColumnSize = new ResizeObserver(([entry]) => projectLyrics(entry.target));
function reflowLyrics() {
  prepareCueRail();
  if (lyrics?.synced && !browsingLyrics) scrollLine(true);
  else projectLyrics($('#verses'));
}
function bindLyricScroll(el) {
  lyricColumnSize.observe(el);
  // Programmatic rolls already projected their destination before paint.
  el.onscroll = () => {
    if (el.projectedTop !== el.scrollTop) projectLyrics(el);
  };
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
  lyricColumnSize.disconnect();
  releaseLyrics();
  stopRoll();
  scheduleLyricRetirement();
  lineIndex = -1;
  scoreRows = [];
  beatPlan = null;
  activeWords = [];
  activeAnnotations = null;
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
  // The previous score can still be painted during the cover transition.
  if (timingPrompt) clearTimingPrompt();
  const hint = $('#lyricActivity');
  if (hint) setLyricActivityPhase(hint, '');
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
function creditSet(doc) {
  const hidden = new Set(doc.creditLines);
  if (cfg.deepseekCredits && cloudEnabled())
    for (const i of doc.reviewedCredits || []) hidden.add(i);
  return hidden;
}
function displayLyrics(doc) {
  const allLines = doc.allLines || doc.lines;
  if (!allLines?.length || (!doc.allLines && !doc.creditLines?.length && !doc.reviewedCredits?.length)) return doc;
  const hidden = creditSet(doc);
  const lines = cfg.hideLyricCredits && hidden.size ? allLines.filter((_, i) => !hidden.has(i)) : allLines;
  return {...doc, allLines, lines:lines.length ? lines : allLines};
}
function redrawCredits() {
  if (!lyrics.lines?.length) return;
  const next = displayLyrics(lyrics);
  if (next.lines.length === lyrics.lines.length && next.lines.every((row, i) => row === lyrics.lines[i])) return;
  // Keep the document identity for in-flight timing and pronunciation work.
  Object.assign(lyrics, next);
  $('#cueRows')?.syncCredits?.();
  if (view === 'immersive') writeLines();
  else {
    renderedLyrics = null;
    scheduleLyricPrep();
  }
}
let creditRequest;
function syncCreditSwitch() {
  const input = $('#modal [name=deepseekCredits]');
  if (!input) return;
  input.disabled = !cfg.hideLyricCredits || !cloudEnabled();
  input.checked = !input.disabled && cfg.deepseekCredits;
}
async function requestCreditReview(force = false) {
  const id = track?.id, key = lyrics.timingKey;
  if (!id || !key || !cfg.hideLyricCredits || !cfg.deepseekCredits || !cloudEnabled()) {
    creditRequest = null;
    return;
  }
  if ((!force && !lyrics.reviewCredits) || lyrics.reviewedCredits ||
      (creditRequest?.id === id && creditRequest.key === key)) return;
  const request = creditRequest = {id,key};
  try {
    const result = await translationAction('lyricCredits', request);
    if (creditRequest !== request || track?.id !== id || lyrics.timingKey !== key ||
        !cfg.hideLyricCredits || !cfg.deepseekCredits || !cloudEnabled() ||
        !Array.isArray(result?.reviewedCredits)) return;
    lyrics.reviewedCredits = result.reviewedCredits;
    delete lyrics.reviewCredits;
    redrawCredits();
  } catch {
    // The local filter remains available offline.
  } finally {
    if (creditRequest === request) creditRequest = null;
  }
}
async function toggleCredits(checked, name = 'hideLyricCredits') {
  const change = configure({[name]:checked});
  syncCreditSwitch();
  redrawCredits();
  await change;
  requestCreditReview(true);
}
// Count-ins belong to the reading column only. Source indices in the
// editor, click-to-sync actions and the mini window never include them.
function countIns(timings) {
  const cues = [];
  if (!lyricBpm || cfg.lyricCountIn === false || !lyrics.synced) return cues;
  const beat = 60 / lyricBpm;
  const credits = cfg.hideLyricCredits ? new Set() : creditSet(lyrics);
  let lastEnd = null;
  lyrics.lines.forEach((line, index, rows) => {
    if (credits.has(index) || !/[\p{L}\p{N}]/u.test(line.text)) return;
    const start = line.start - 4 * beat;
    const enoughRest = lastEnd == null || line.start - lastEnd >= Math.max(4, 6 * beat);
    if (enoughRest && start >= (lyrics.offset || 0) && (!index || start > rows[index - 1].start)) {
      cues.push({index, start, end:line.start, beat});
    }
    // LRC line ends often mean "until the next line". Prefer a sung
    // release and leave room for the words when only starts are available.
    const next = rows[index + 1]?.start;
    const release = timings[index].at(-1)?.end;
    const units = line.text.match(/[a-zA-Z0-9]+|[\p{L}\p{N}]/gu);
    const end = release ?? (line.end < next - .05 ? line.end :
      line.start + Math.max(2.5, (units?.length || 1) * .38));
    lastEnd = Math.max(lastEnd ?? 0, end);
  });
  return cues;
}
function setLyricTempo(value) {
  const bpm = Number.isFinite(value) && value >= 30 && value <= 260 ? value : null;
  if (bpm === lyricBpm) return;
  lyricBpm = bpm;
  refreshCountIns();
}
function refreshCountIns() {
  if (lyrics !== renderedLyrics || !lyrics?.synced || !lyrics.lines?.length) return;
  planCountIns(prepareLyricRows(lyrics).timings);
  syncLines(currentTime());
}
function planCountIns(timings) {
  beatPlan = {timings, cues:countIns(timings), shown:-1};
}
// Make room just before the first beat, even if the tempo was cached.
// The audio clock also handles pausing and seeking back across a rest.
function arrangeScore(el, time) {
  const {timings, cues, shown} = beatPlan;
  const ahead = time + .65;
  let count = Math.max(0, shown);
  while (count < cues.length && cues[count].start <= ahead) count++;
  while (count > 0 && cues[count - 1].start > ahead) count--;
  if (count === shown) return;
  beatPlan.shown = count;
  const old = el.querySelectorAll(':scope > .countIn');
  rowTimings = timings;
  scoreRows = lyrics.lines;
  if (!count && !old.length) return;
  const visible = cues.slice(0, count);
  const existing = new Map(Array.from(old, row => [row.nextElementSibling.dataset.act, row]));
  scoreRows = [...lyrics.lines];
  rowTimings = [...timings];
  for (const cue of visible.reverse()) {
    scoreRows.splice(cue.index, 0, cue);
    rowTimings.splice(cue.index, 0, []);
  }
  if (count === old.length && visible.every(cue => existing.has('line.' + cue.index))) return;
  // The waveform or word boundaries can arrive while someone is reading
  // or calibrating. Keep the real buttons and their focus in place.
  const buttons = el.querySelectorAll(':scope > [data-act^="line."]');
  const anchor = browsingLyrics && Array.from(buttons).find(row => row.offsetTop >= el.scrollTop);
  const top = anchor && anchor.offsetTop;
  const current = el.children[lineIndex];
  const before = current && !browsingLyrics && !scrub && !listening.inert &&
    view === 'immersive' && canMove() ? visibleRowPositions(el) : null;
  if (current) stopRoll();
  for (const cue of visible) {
    if (existing.delete('line.' + cue.index)) continue;
    const row = document.createElement('button');
    row.type = 'button';
    row.inert = true;
    row.tabIndex = -1;
    row.setAttribute('aria-hidden', 'true');
    row.className = 'countIn';
    row.innerHTML = '<span><i></i><i></i><i></i><i></i></span>';
    buttons[cue.index].before(row);
    if (before) before.set(row, null);
  }
  for (const row of existing.values()) row.remove();
  // A cue elsewhere may have shifted the index of the current line.
  // Keep its focus, word nodes and lit discs intact if it still exists.
  if (current) lineIndex = Array.prototype.indexOf.call(el.children, current);
  if (anchor) el.scrollTop += anchor.offsetTop - top;
  return {before};
}
function lightBeats(row, cue, time) {
  const lit = clamp(1 + Math.floor((time + .0005 - cue.start) / cue.beat), 0, 4);
  if (row.lit === lit) return;
  row.lit = lit;
  const dots = row.firstElementChild.children;
  for (let i = 0; i < 4; i++) {
    dots[i].classList.toggle('beatLit', i < lit);
    dots[i].classList.toggle('beatPulse', i === lit - 1);
  }
}
const lyricKana = /[\p{Script=Hiragana}\p{Script=Katakana}]/u;
const lyricHan = /\p{Script=Han}/u;
const lyricLatin = /\p{Script=Latin}/u;
// A kanji-only cue can be part of a Japanese song. Only the original score
// supplies this context, never a translation, romaji or the active model.
function scoreLanguage(rows) {
  let japanese = 0, otherHan = 0;
  for (const row of rows) {
    if (lyricKana.test(row.text)) japanese++;
    else if (lyricHan.test(row.text)) otherHan++;
  }
  return japanese && japanese >= otherHan ? 'ja' : 'zh';
}
function lyricLanguage(text, context = 'zh') {
  if (lyricKana.test(text)) return 'ja';
  if (!lyricHan.test(text)) return lyricLatin.test(text) ? 'en' : context;
  // Unambiguous Chinese cues in an otherwise Japanese score.
  return context === 'ja' && !/[你她它们們这這吗嗎呢吧没还过么麼让说对该见爱听开样时风给从为连门边经将]/u.test(text) ? 'ja' : 'zh';
}
function lyricTextMarkup(text, lang) {
  if (lang === 'en' || !lyricLatin.test(text)) return esc(text);
  // Wrap just the Latin runs, never split time cells or mark up escaped HTML.
  let html = '', cursor = 0;
  for (const match of text.matchAll(/\p{Script=Latin}[\p{Script=Latin}\p{M}\d’'-]*/gu)) {
    html += esc(text.slice(cursor, match.index)) + '<span lang="en">' + esc(match[0]) + '</span>';
    cursor = match.index + match[0].length;
  }
  return html + esc(text.slice(cursor));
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
  const hasTranslations = rows.some(hasLineTranslation);
  const context = scoreLanguage(rows);
  const html = rows.map((line, i) => {
    const lang = lyricLanguage(line.text, context);
    const translation = translations ? translationMarkup(line) : '';
    // Off-screen rows only need text and their native scroll geometry.
    // Keep word boundaries and whitespace from the synchronized source.
    const text = synced && timings[i].length ? timings[i].map(w => w.text).join('') : line.text;
    const body = '<span class="original">' + lyricTextMarkup(text, lang) + '</span>' + translation;
    if (!synced) return `<p lang="${lang}">${body}</p>`;
    return `<button type="button" lang="${lang}" data-act="line.${i}" aria-label="${esc(line.text)}">${body}</button>`;
  }).join('');
  const result = {synced, translations, audioWordTiming, timings, mode, hasTranslations, html};
  preparedScores.set(rows, result);
  return result;
}
// The first score is sometimes rendered off screen. Start the notice only
// once the listener can see it, and never restart it on a skin or font change.
const timingNoticesSeen = new Set();
let timingPrompt;
function timingAdvice() {
  if (!lyrics.timingWarning || lyrics.analysisKey || lyrics.rematching || lyrics.rematchKey || !canEditLyrics()) return '';
  const {checked, suspect} = lyrics.timingWarning;
  const detail = checked > 0 && suspect > 0 ? `已检查 ${checked} 句，${suspect} 句可能错位。` : '';
  return detail + '请尝试手动逐句校正' + (lyrics.canSearchOnline ? '，或重新选择在线歌词' : '');
}
function clearTimingPrompt() {
  clearTimeout(timers.timingPrompt);
  timingPrompt = null;
  $('#listenTools .timingHint')?.classList.remove('timingHint');
}
function dismissTimingPrompt() {
  if (!timingPrompt) return;
  clearTimingPrompt();
  syncLyricActivity();
}
function syncTimingPrompt(available) {
  const advice = available && lyrics.timingWarning && view === 'immersive' && !listening.inert &&
    lyricActivityLevel !== 'hidden' && !lyrics.offerVersions &&
    !lyrics.status && $('#mask').hidden && timingAdvice();
  const key = advice && track.id + ':' + lyrics.timingKey;
  if (timingPrompt && timingPrompt !== key) clearTimingPrompt();
  if (!key) return '';
  if (!timingPrompt) {
    if (timingNoticesSeen.has(key)) return '';
    timingNoticesSeen.add(key);
    timingPrompt = key;
    const expire = () => {
      if (timingPrompt !== key) return;
      if ($('#lyricActivity:is(:hover,:focus-within)')) return later('timingPrompt', expire, 500);
      dismissTimingPrompt();
    };
    later('timingPrompt', expire, 8000);
  }
  $('#listenTools [data-act="alignLyrics"]')?.classList.add('timingHint');
  return advice;
}
const reduceNoticeMotion = matchMedia('(prefers-reduced-motion: reduce)');
function setLyricActivityPhase(hint, phase) {
  const move = canMove() && !cfg.pureListening && !reduceGraphics() && !visualsPaused() &&
    !reduceNoticeMotion.matches && view === 'immersive' && !listening.inert;
  if (!move) {
    hint.arrival?.cancel();
    hint.outgoing?.remove();
  }
  if (hint.phase === phase) return;
  // The live region and its actions change immediately. Leave at most one
  // inert, non-announcing copy in the old position for the short crossfade.
  const progress = hint.arrival?.playState === 'running'
    ? hint.arrival.effect.getComputedTiming().progress || 0 : 1;
  if (move && !hint.hidden && progress > .05) {
    hint.outgoing?.remove();
    const out = hint.outgoing = hint.cloneNode(true);
    out.removeAttribute('id');
    out.removeAttribute('role');
    out.setAttribute('aria-hidden', 'true');
    out.inert = true;
    out.classList.add('lyricActivityOut');
    for (const button of $$('button', out)) button.removeAttribute('data-act');
    hint.after(out);
    const alpha = out.matches('.matched, .timingWarning') ? 1 : .84;
    const done = () => {
      out.remove();
      if (hint.outgoing === out) hint.outgoing = null;
    };
    out.animate([
      { opacity: alpha * progress, translate: `0 ${3 * (1 - progress)}px` },
      { opacity: 0, translate: '0 -3px' },
    ], {duration: 145, easing: 'ease-out', fill: 'forwards'}).finished.then(done, done);
  }
  hint.arrival?.cancel();
  hint.phase = phase;
  hint.hidden = !phase;
  if (move && phase) {
    hint.arrival = hint.animate([{offset: 0, opacity: 0, translate: '0 3px'}], {
      duration: 220, delay: hint.outgoing ? 65 : 0, fill: 'backwards', easing: 'ease-out',
    });
  }
}
function syncLyricActivity() {
  const el = $('#verses');
  if (!el || el.inert || listening.dataset.track !== String(track?.id)) return;
  const compact = !!lyrics.lines?.length;
  const reading = lyrics.status === 'reading' || lyricSearchState().status === 'loading';
  const pending = !compact && !lyrics.status && cfg.onlineLyrics && lyrics.canSearch;
  // In-progress messages use an ellipsis. A short outcome notice stays still.
  let busy = lyrics.activity ? lyrics.activity.endsWith('…')
    : !!(reading || lyrics.analysisKey || (pending && state.playing));
  let message = track?.online ? '在线试听 · 保存到音乐库后可匹配歌词' : lyrics.activity;
  if (!message && reading) message = onlineHints[lyricSearchState().status];
  if (!message && lyrics.analysisKey) message = lyrics.synced ? '正在匹配逐字时间…' : '正在对齐歌词…';
  if (!message && !compact) message = pending
    ? (state.playing ? '正在准备查找歌词…' : '播放后自动查找歌词')
    : onlineHints[lyrics.status] || '未找到本地歌词';

  // The scroller is indexed by cue number. Keep even temporary status text
  // outside it so that a refresh never displaces a line or steals a click.
  let hint = $('#lyricActivity');
  // A skip caught up with the background worker. Keep the already usable
  // timeline visible while its remaining syllables arrive without a badge.
  if (compact && lyrics.synced && lyrics.prefetching && lyrics.analysisKey && !reading)
    message = '';
  if (!message && compact && cfg.translations && localRequest?.message &&
      localRequest.id === track?.id && localRequest.key === lyrics.timingKey) {
    message = localRequest.message;
    busy = localRequest.loading;
  }
  const advice = syncTimingPrompt(compact && !busy && !message);
  if (advice) message = '逐行、逐字对齐未成功';
  if (!message) {
    if (hint) setLyricActivityPhase(hint, '');
    return;
  }
  if (!hint) {
    el.insertAdjacentHTML('afterend', '<div id="lyricActivity" class="lyricActivity" role="status" aria-atomic="true" hidden>' +
      '<span aria-hidden="true"><i></i><i></i><i></i><i></i></span><span></span></div>');
    hint = $('#lyricActivity');
  }
  const kind = advice ? 'timing' : lyrics.offerVersions ? 'version' : '';
  // Percentages are updates to the running phase, not new notices.
  const percent = /\s+(\d{1,3}%)(?=…?$)/.exec(message);
  const phase = percent ? message.slice(0, percent.index) + message.slice(percent.index + percent[0].length) : message;
  const next = [compact, busy, kind, phase].join(':');
  const continuing = hint.phase === next;
  setLyricActivityPhase(hint, next);
  hint.classList.toggle('compact', compact);
  hint.classList.toggle('busy', busy);
  const text = hint.children[1];
  if (text.textContent !== message) {
    if (percent && continuing && text.firstElementChild) {
      text.firstElementChild.textContent = percent[1];
    } else if (percent) {
      const value = document.createElement('span');
      value.className = 'lyricPercent';
      value.textContent = percent[1];
      text.replaceChildren(message.slice(0, percent.index) + ' ', value, message.slice(percent.index + percent[0].length));
    } else text.textContent = message;
  }
  if (text.title !== advice) {
    text.title = advice;
    if (advice) hint.setAttribute('aria-label', message + '。' + advice);
    else hint.removeAttribute('aria-label');
  }
  // Keep keyboard focus and hover stable while the same message is visible.
  if (hint.dataset.kind !== kind) {
    hint.dataset.kind = kind;
    while (hint.childElementCount > 2) hint.lastElementChild.remove();
    if (advice) hint.insertAdjacentHTML('beforeend',
      '<button type="button" class="reviewTiming" data-act="reviewTiming">' + icon('wand-sparkles', 14) + '逐句校正</button>' +
      '<button type="button" data-act="retryTimingLyrics">换在线歌词</button>' +
      '<button type="button" class="dismissTiming" data-act="dismissTiming" aria-label="关闭提示">' + icon('x', 15) + '</button>');
    else if (lyrics.offerVersions) hint.insertAdjacentHTML('beforeend',
      '<button type="button" data-act="changeLyricVersion">换版本</button>');
  }
  if (advice) $('[data-act="retryTimingLyrics"]', hint).hidden = !lyrics.canSearchOnline;
  hint.classList.toggle('timingWarning', !!advice);
  hint.classList.toggle('matched', !!lyrics.offerVersions);
}
// A compact index of the score. The gaps are the rests between phrases.
// Work in the original cue times so that a global offset never moves the marks.
function prepareCueRail() {
  const rail = $('.cueRail', listening);
  if (!rail) return;
  const rows = renderedLyrics?.synced && renderedLyrics.lines;
  if (!rows?.length || !widePoster.matches || cfg.lyricStyle !== 'classic' ||
      rows.at(-1).start <= rows[0].start) {
    rail.hidden = true;
    return;
  }
  if (!rail.hidden && rail.rows === rows) return;
  rail.rows = rows;
  rail.hidden = false;
  const origin = rows[0].start, span = rows.at(-1).start - origin;
  const fraction = index => (rows[index].start - origin) / span;
  const ticks = [];
  const stride = Math.ceil(rows.length / 240);
  for (let i = 0; i < rows.length; i += stride) {
    const length = clamp(rows[i].text.trim().length, 3, 26);
    ticks.push(`M32 ${(1000 * fraction(i)).toFixed(2)}h-${5 + length * .84}`);
  }
  $('path', rail).setAttribute('d', ticks.join(''));
  rail.follow = row => {
    const index = row?.beat ? row.index : cueIndex(rows, row?.start ?? origin);
    $('i', rail).style.top = 100 * fraction(Math.max(0, index)) + '%';
  };
  rail.follow(scoreRows[lineIndex]);
  let preview;
  function show(index) {
    preview = index;
    const time = clock(Math.max(0, rows[index].start - (lyrics.offset || 0)));
    $('time', rail).textContent = time;
    $('b', rail).textContent = rows[index].text;
    $('span', rail).style.top = 100 * fraction(index) + '%';
    rail.setAttribute('aria-description', time + ' ' + rows[index].text);
  }
  function nearest(e) {
    const rect = rail.getBoundingClientRect();
    const t = origin + span * clamp((e.clientY - rect.top) / rect.height);
    const i = Math.max(0, cueIndex(rows, t));
    return rows[i + 1] && rows[i + 1].start - t < t - rows[i].start ? i + 1 : i;
  }
  rail.onpointermove = e => {
    const index = nearest(e);
    if (preview !== index) show(index);
  };
  const current = () => Math.max(0, cueIndex(rows, currentTime() + (lyrics.offset || 0)));
  rail.onfocus = () => show(current());
  if (document.activeElement === rail) rail.onfocus();
  rail.onkeydown = e => {
    if (e.code === 'Space') e.stopPropagation();
    if (!['ArrowUp','ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    show(clamp(preview + (e.key === 'ArrowDown' ? 1 : -1), 0, rows.length - 1));
  };
  rail.onclick = e => {
    const el = $('#verses.timed:not(.calibrating)');
    const index = e.detail ? nearest(e) : preview ?? current();
    // Reuse the real lyric button. Count-in rows are not song lines.
    if (el && view === 'immersive' && !rail.hidden) {
      show(index);
      $(`[data-act="line.${index}"]`, el)?.click();
    }
  };
}

function writeLines(changingTrack = false) {
  const el = $('#verses');
  if (!el) return;
  const reveal = changingTrack || el.classList.contains('waitingLyrics');
  const restore = rememberReadingPosition();
  disposeLines();
  requestReadings();
  // A cached translation can populate the new score synchronously. The old
  // rows still in the scroller must not receive its annotation updates.
  requestLocalTranslations();
  renderedLyrics = lyrics;
  prepareCueRail();
  const prepared = prepareLyricRows(lyrics);
  rowTimings = prepared.timings;
  el.setAttribute('aria-description', prepared.mode);
  const toggle = $('[data-act="translate"]');
  toggle.hidden = !prepared.hasTranslations && !canTranslateLyrics();
  toggle.classList.toggle('engaged', !!cfg.translations);
  toggle.setAttribute('aria-pressed', String(!!cfg.translations));
  syncReadingTools();
  syncLyricActivity();
  // A fresh scroller already starts at zero. Writing to it now would force
  // layout once with an empty column and again with the finished score.
  if (el.childElementCount) el.scrollTop = 0;
  if (!rowTimings.length) {
    if (track?.online) {
      el.className = 'emptyLyrics';
      el.innerHTML = '<div class="blankLrc inline">' + label('online', 'radio', '返回在线', '') + '</div>';
      return;
    }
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
  mountReadings(el);
  if (lyrics.synced) planCountIns(prepared.timings);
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
  if (!lyrics.synced) projectLyrics(el);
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
// Capture only the neighbourhood that can move into or out of view.
// Account for an unfinished lyric roll before interrupting it.
function visibleRowPositions(el) {
  const rows = el.children, top = el.scrollTop, height = el.clientHeight;
  const positions = new Map();
  let first = lineIndex;
  while (first > 0 && rows[first].offsetTop > top - height * .5) first--;
  for (let i = first; i < rows.length && rows[i].offsetTop < top + height * 1.5; i++) {
    const row = rows[i];
    positions.set(row, row.offsetTop - top + rowOffset(row));
  }
  return positions;
}
function rollRow(row, shift, duration, delay) {
  if (Math.abs(shift) < .5) return;
  const slope = listening.classList.contains('diagonalLyrics') ? row.parentElement.rowSlope : 0;
  const anim = row.animate([{translate: `${-shift * (slope || 0)}px ${shift}px`}, {translate: '0 0'}], {
    duration, delay, fill:'backwards', easing:'cubic-bezier(.21,.76,.19,1)',
  });
  scrollingRows.set(row, anim);
  anim.onfinish = () => {
    if (scrollingRows.get(row) === anim) scrollingRows.delete(row);
  };
}
function scrollLine(force = false, before = null) {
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
  projectLyrics(el);
  const delta = landed - from;
  if (immediate || !height) return;
  if (before) {
    // The new anchor and the extra row both change the final layout. Move
    // the lyrics from their last painted positions, then reveal the dots
    // inside the opening gap. Never animate height or reflow on each frame.
    let delay = 0;
    for (const [row, y] of before) {
      if (row.parentElement !== el) continue;
      const top = row.offsetTop - landed;
      if (y === null) {
        if (top < height && top + row.offsetHeight > 0) {
          row.firstElementChild.animate([{opacity:0}, {opacity:1}], {
            duration:350, delay:70, fill:'backwards', easing:'cubic-bezier(.2,.65,.3,1)',
          });
        }
      } else if (Math.abs(y - top) < height) {
        rollRow(row, y - top, 530, delay);
        if (Math.abs(y - top) >= .5) delay = Math.min(76, delay + 19);
      }
    }
    return;
  }
  if (!delta && !offsets.size) return;
  const jump = Math.abs(delta) > height * 0.82;
  const stride = jump ? Math.sign(delta) * 25 : delta;
  const order = Math.sign(stride) || 1;
  const seconds = scoreRows[lineIndex].end - scoreRows[lineIndex].start;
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
    rollRow(row, shift, duration, delay);
  }
}
// A final Han or kana syllable can include a full-width stop or ellipsis. Leaving
// it in the gradient box would finish the sung glyph well before its end.
function finalWordParts(text) {
  return /^([\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}ー]+)([\s\p{P}~～]+)$/u.exec(text);
}
function lyricWordMarkup({text}, last, preview = false, lang) {
  const parts = last ? finalWordParts(text) : null;
  const ink = preview ? esc(parts?.[1] ?? text) : lyricTextMarkup(parts?.[1] ?? text, lang);
  const glyph = '<span class="' + (preview ? 'cueWord' : 'word') + '">' + ink + '</span>';
  if (!parts) return preview ? glyph : '<span class="wordSlot">' + glyph + '</span>';
  const mark = esc(parts[2]);
  if (preview) return '<span class="cueEnding">' + glyph + '<span class="cuePunctuation">' + mark + '</span></span>';
  return '<span class="wordSlot wordEnding">' + glyph +
    '<span class="wordSlot wordTail">' + mark + '</span></span>';
}

// Only expand word spans near the playing line. Prepare neighbouring cues
// before they enter the reading area, and keep the DOM bounded after seeks.
function mountWordWindow(rows, index) {
  const radius = 8;
  if (lineIndex >= 0) {
    for (let i = Math.max(0, lineIndex - radius); i <= Math.min(rowTimings.length - 1, lineIndex + radius); i++) {
      if (Math.abs(i - index) <= radius || !rowTimings[i].length) continue;
      setLyricText(rows[i], scoreRows[i]);
      const roman = $('.romanLine', rows[i]);
      if (roman?.childElementCount) roman.textContent = roman.textContent;
    }
  }
  for (let i = Math.max(0, index - radius); i <= Math.min(rowTimings.length - 1, index + radius); i++) {
    if (scoreRows[i].beat) continue;
    const words = rowTimings[i].length ? rowTimings[i] : null;
    if ((rows[i].mountedWords || null) !== words) setLyricText(rows[i], scoreRows[i], words);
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
  if (!el || el.inert || lineIndex < 0 || el.children.length !== scoreRows.length) return false;
  const unchanged = next.lines.every((row, i) => {
    const old = lyrics.lines[i];
    return row.start === old.start && row.end === old.end && row.text === old.text &&
      JSON.stringify(row.translations) === JSON.stringify(old.translations) &&
      JSON.stringify(row.words) === JSON.stringify(old.words);
  });
  if (!unchanged) return false;
  next.lines.forEach((row, i) => {
    // The bridge serializes native cues again. Reuse the verified equal
    // objects so mountWordWindow leaves existing words and ruby untouched.
    if (row.words) row.words = lyrics.lines[i].words;
    if (lyrics.lines[i].localTranslation && !hasLineTranslation(row))
      row.localTranslation = lyrics.lines[i].localTranslation;
  });
  lyrics.lines = next.lines;
  lyrics.allLines = next.allLines;
  lyrics.creditLines = next.creditLines;
  lyrics.reviewedCredits = next.reviewedCredits;
  lyrics.reviewCredits = next.reviewCredits;
  lyrics.timingWarning = next.timingWarning;
  if (next.readingRevision != null) {
    lyrics.readingRevision = next.readingRevision;
    requestReadings();
  }
  const prepared = prepareLyricRows(lyrics);
  planCountIns(prepared.timings);
  el.setAttribute('aria-description', prepared.mode);
  syncLines(currentTime(), true);
  return true;
}
function wordCells(line, index) {
  const words = line.displayWords || rowTimings[index];
  const annotated = line.kana || line.querySelector('.lyricExtra');
  const cells = $$('.word', line).map((span, k) => ({
    span, word:words[k], length:annotated ? Array.from(span.textContent).length : 0, last:-1,
  }));
  activeAnnotations = annotated && annotationCells(line, cells.reduce((total, cell) => total + cell.length, 0));
  if (line.kana && cells.length) cells.at(-1).tail = $('.kanaTail', line);
  return cells;
}
function cueIndex(rows, time) {
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    // A saved correction rounds to the nearest millisecond, even on pause.
    if (rows[mid].start <= time + .0005) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}
function syncLines(position, refreshWords = false, resume = false) {
  if (!lyrics?.synced || !lyrics.lines?.length || !rowTimings.length || !beatPlan) return;
  const el = $('#verses');
  if (!el || listening.dataset.track !== String(track?.id)) return;
  const time = position + (lyrics.offset || 0);
  const layout = arrangeScore(el, time);
  const i = Math.max(0, cueIndex(scoreRows, time));
  if (!el.children[i]) return;
  if (scrub && browsingLyrics) {
    releaseLyrics();
    scrollLine(true);
  }
  if (scrub && scrollingRows.size) scrollLine(true);
  const changed = lineIndex !== i, first = lineIndex < 0;
  if (changed) {
    const rail = $('.cueRail', listening);
    if (rail && !rail.hidden) rail.follow(scoreRows[i]);
    const previous = el.children[lineIndex];
    previous?.classList.remove('at');
    previous?.removeAttribute('aria-current');
    if (previous && activeAnnotations) {
      for (const label of $$('small', previous)) label.innerHTML = lyricTextMarkup(label.textContent, label.lang);
    }
    mountWordWindow(el.children, i);
    lineIndex = i;
    const line = el.children[i];
    line.classList.add('at');
    line.setAttribute('aria-current', 'true');
    activeWords = wordCells(line, i);
  } else if (refreshWords || layout) {
    mountWordWindow(el.children, i);
    activeWords = wordCells(el.children[i], i);
  }
  if (scoreRows[i].beat) lightBeats(el.children[i], scoreRows[i], time);
  // Fill follows the audio clock, including reverse seeks and pauses. Only
  // tokens whose progress changed since the previous frame incur a style write.
  let sung = 0, glow = 0;
  for (const cell of activeWords) {
    const {span, word} = cell;
    const length = word.end - word.start;
    const p = clamp((time - word.start) / (length || 0.001));
    sung += p * cell.length;
    const moving = !!cfg.motion && !scrub && p > 0 && p < 1;
    if (p === cell.last && moving === cell.moving) {
      if (moving) glow = cell.heat;
      continue;
    }
    cell.last = p;
    cell.moving = moving;
    const heat = !moving ? 0 :
      Math.sin(Math.PI * p) ** 0.8 * clamp(length * 1.35, 0.2, 1);
    if (moving) glow = cell.heat = heat;
    // Share the clock, but keep the underline on the stationary slot.
    span.parentElement.style.setProperty('--word', (100 * p).toFixed(2) + '%');
    if (cell.tail) cell.tail.style.setProperty('--tail-fill', (100 * clamp((p - .9) * 10)).toFixed(2) + '%');
    span.style.setProperty('--heat', heat.toFixed(3));
    span.classList.toggle('lit', p > 0 && p < 1);
    span.classList.toggle('done', p >= 1);
  }
  if (activeAnnotations) lightAnnotations(sung, glow);
  // The scroll measurement flushes styles. Commit the word clock first,
  // including when revisiting a row that still has its old completed cells.
  if (!browsingLyrics && (changed || layout || resume))
    scrollLine((first && !layout?.before) || listening.inert, layout?.before);
  else if (layout) projectLyrics(el);
}
