'use strict';
let abStart = null;
let fetchSeq = 0;
// Browsing online versions doesn't replace the playing score. Its analysis
// (or a pending rematch) must still be allowed to settle behind the picker.
let versionSearch;
function lyricSearchState() {
  return versionSearch?.seq === fetchSeq && versionSearch.id === track?.id ? versionSearch : lyrics;
}
const lyricPickerOpen = () => !!$('#mask:not([hidden]) #lyricMatches');
async function fetchLyrics(p = {}) {
  const run = ++fetchSeq;
  const id = track?.id;
  if (!id) return;
  clearTimeout(timers.autoLyrics);
  if ($('#lyricMatches') && !$('#cuePicker')) hide('#mask');
  let l;
  try {
    l = await api('lyrics', { id, ...p });
  } catch {
    if (lyrics.status !== 'reading') return;
    l = {lines: [], synced: false};
  }
  if (id !== track?.id || run !== fetchSeq) return;
  lyrics = displayLyrics(l);
  refreshLyricView();
  scheduleLyricAlignment();
  scheduleOnlineLyrics();
}
async function refreshAutomaticLyrics() {
  if (!track || !lyrics.lines?.length) return;
  if (lyrics.cached === false) {
    lyrics = {...lyrics};
    refreshLyricView();
    return;
  }
  await fetchLyrics();
}
const recognitionLanguages = {mandarin:'普通话', japanese:'日语', english:'英语'};
function showLyricProgress(job) {
  if (track?.id !== job.id || (job.key ? lyrics.analysisKey !== job.key : lyrics.status !== 'loading')) return;
  const speech = /^([a-z]+)(?::(\d+))?$/.exec(job.phase);
  const message = speech && Object.hasOwn(recognitionLanguages, speech[1]) ?
    `正在识别${recognitionLanguages[speech[1]]}歌声` +
    (speech[2] ? ` ${clamp(+speech[2], 0, 100)}%` : '') + '…' : {
    comparing:'正在比较相近版本的逐行时间…', lines:'正在匹配逐行时间…',
    checking:'正在核对逐行时间…', words:'正在匹配逐字时间…',
  }[job.phase];
  if (message && message !== lyrics.activity) {
    lyrics.activity = message;
    syncLyricActivity();
    syncCueSettings();
  }
}
function finishLyricMatch(doc) {
  if (!doc.approximate || doc.analysisKey || doc.rematching || doc.status || !doc.lines?.length) return;
  delete doc.approximate;
  if (doc.timingWarning) return;
  const words = doc.lines.some(row => row.words?.length || row.estimatedWords?.length);
  doc.activity = '已自动应用相近歌词 · ' + (words ? '逐行与逐字同步' : doc.synced ? '逐行同步' : '纯文本');
  doc.offerVersions = true;
  const dismiss = () => {
    if (doc !== lyrics || !doc.offerVersions) return;
    if ($('#lyricActivity:is(:hover,:focus-within)')) return later('lyricMatchNotice', dismiss, 500);
    delete doc.activity;
    delete doc.offerVersions;
    syncLyricActivity();
  };
  later('lyricMatchNotice', dismiss, 3100);
}
function scheduleLyricAlignment() {
  const doc = lyrics, id = track?.id, seq = fetchSeq;
  const key = doc.analysisKey;
  if (!key || !id) {
    scheduleLyricRematch();
    return finishLyricMatch(doc);
  }
  // The initial read is enough to show the page. A skip or version change
  // during the brief delay should not start another full audio decode.
  const current = () => seq === fetchSeq && track?.id === id && doc === lyrics && doc.analysisKey === key;
  later('lyricAlignment', async () => {
    if (!current()) return;
    const words = cfg.audioWordTiming || doc.forceWords;
    doc.activity = !doc.synced ? (words ? '正在对齐歌词和逐字时间…' : '正在匹配每句起点…') :
      words ? '正在匹配逐字时间…' : '正在核对歌词时间…';
    syncLyricActivity();
    const result = await api('lyricTiming', {action: 'auto', id, key}).catch(() => null);
    if (!current()) return;
    delete doc.activity;
    delete doc.analysisKey;
    delete doc.prefetching;
    if (result && result.analysisKey !== key) {
      // A sidecar can be replaced during a decode. Schedule the new version,
      // but never repeatedly submit a rejected request for the same key.
      const next = displayLyrics({...result, offset: doc.offset, cached: doc.cached,
        status: doc.status, candidates: doc.candidates, approximate:doc.approximate});
      if (!applyWordOverlay(next)) lyrics = next;
      else doc.rematchKey = next.rematchKey;
      scheduleLyricAlignment();
    } else finishLyricMatch(doc);
    refreshLyricView();
  }, 180);
}
function scheduleLyricRematch() {
  const doc = lyrics, id = track?.id, seq = fetchSeq, key = doc.rematchKey;
  if (!key || !id || doc.analysisKey || !doc.canSearch || !cfg.onlineLyrics ||
      doc.status || doc.offset || doc.file || !state.playing || $('#mask:not([hidden]) .lyricEditor')) return;
  delete doc.rematchKey;
  doc.rematching = true;
  doc.activity = '歌词时间不符，正在查找其他版本…';
  syncLyricActivity();
  api('lyricTiming', {action: 'rematch', id, key}).catch(() => null).then(next => {
    if (seq !== fetchSeq || track?.id !== id || doc !== lyrics) return;
    delete doc.rematching;
    delete doc.activity;
    if (next && cfg.onlineLyrics && !doc.offset) {
      lyrics = displayLyrics({...next, approximate:doc.approximate});
      scheduleLyricAlignment();
    } else if (doc.approximate) {
      finishLyricMatch(doc);
    } else if (cfg.onlineLyrics && !doc.offset && !doc.timingWarning) {
      doc.activity = '未找到更合适的版本，已保留当前歌词';
      later('lyricFitNotice', () => {
        if (lyrics === doc && fetchSeq === seq) {
          delete doc.activity;
          syncLyricActivity();
        }
      }, 3200);
    }
    refreshLyricView();
  });
}
function refreshLyricView() {
  canvasDirty = true;
  requestCreditReview();
  requestReadings();
  requestLocalTranslations();
  if (view === 'immersive' && listening.dataset.track === String(track?.id) && !$('#verses')?.inert &&
      (!lyrics.lines?.length || renderedLyrics !== lyrics)) writeLines();
  else if (lyrics.lines?.length) scheduleLyricPrep();
  syncCueSettings();
  if (lyricPickerOpen()) renderLyricMatches();
  syncLyricActivity();
}
function scheduleOnlineLyrics() {
  if (lyrics.rematchKey) return scheduleLyricRematch();
  if (!cfg.onlineLyrics || !lyrics.canSearch || lyrics.lines?.length || lyrics.status || !state.playing) return;
  const seq = fetchSeq;
  later('autoLyrics', () => {
    if (seq !== fetchSeq || !cfg.onlineLyrics || !state.playing || !track) return;
    // Manual searches use the same provider candidate IDs. Wait until the
    // picker and its in-flight query have both finished before replacing them.
    if (lyricPickerOpen() || lyricSearchState().status === 'loading') return scheduleOnlineLyrics();
    lookupLyrics();
  }, 850);
}
const onlineHints = {
  reading: '正在读取本机歌词…',
  loading: '正在查找同步歌词和纯文本…',
  none: '没有找到匹配的歌词',
  offline: '暂时无法连接歌词服务',
  busy: '歌词服务繁忙，请稍后重试',
  limited: '请求较多，请稍后再试',
  instrumental: '此版本标记为纯音乐',
  unavailable: '当前曲目无法联网匹配',
};
function lyricSource() {
  if (!lyrics.lines?.length) return onlineHints[lyrics.status] || '未找到本地歌词';
  const saved = lyrics.versionId != null && lyrics.cached !== false;
  const mode = lyrics.autoAligned ? '自动逐行对齐' : lyrics.timedLocally ? '本机逐行对齐' :
    lyrics.synced ? '时间同步' : lyrics.analysisKey ? '正在分析句首…' :
    lyrics.alignmentFailed ? '未找到可靠句首，可手动对齐' : '纯文本，可手动滚动';
  return lyrics.source + ' · ' + mode +
    (saved ? ' · 已缓存到本机' : '');
}
function offsetText(value = 0) {
  if (!value) return '未偏移';
  return (value > 0 ? '提前 ' : '延后 ') + Number(Math.abs(value).toFixed(3)) + ' 秒';
}
async function lookupLyrics(params = {}) {
  const automatic = !params.refresh && params.choice == null;
  if (!track || lyricSearchState().status === 'loading' ||
      !(automatic ? lyrics.canSearch : lyrics.canSearchOnline ?? lyrics.canSearch)) return;
  if (params.refresh) {
    const search = versionSearch = {seq:fetchSeq, id:track.id, status:'loading', searchQuery:params.query};
    syncLyricActivity();
    renderLyricMatches();
    const result = await api('onlineLyrics', {id:search.id, manual:true, ...params}).catch(() => ({status:'offline'}));
    if (lyricSearchState() !== search) return;
    search.status = result.status;
    search.candidates = result.candidates || [];
    syncLyricActivity();
    if (lyricPickerOpen()) renderLyricMatches();
    return;
  }
  const id = track.id, run = ++fetchSeq;
  clearTimeout(timers.autoLyrics);
  delete lyrics.rematching;
  delete lyrics.offerVersions;
  delete lyrics.activity;
  lyrics.status = 'loading';
  refreshLyricView();
  let result;
  try {
    result = await api('onlineLyrics', automatic ? {id} : {id, manual:true, ...params});
  } catch {
    result = {status: 'offline'};
  }
  if (id !== track?.id || run !== fetchSeq) return;
  delete lyrics.activity;
  const pickerOpen = lyricPickerOpen();
  if (automatic && !cfg.onlineLyrics) {
    delete lyrics.status;
  } else if (result.lyrics?.lines?.length) {
    lyrics = displayLyrics({offset: params.choice == null ? lyrics.offset || 0 : 0,
      canSearch: result.status !== 'local', ...result.lyrics, cached: result.cached,
      approximate:automatic && result.approximate, candidates:result.candidates});
    if (result.cached === false) notify('歌词已载入，未能写入本地缓存');
    // If the picker was opened mid-search, keep it available for corrections.
    if (automatic && pickerOpen && lyrics.canSearch) {
      if (lyrics.candidates?.length)
        versionSearch = {id, seq:run, status:'choices', candidates:lyrics.candidates};
      else lookupLyrics({refresh:true});
    } else if (pickerOpen) {
      if ($('#cuePicker')) actions.alignLyrics($('#form').opener);
      else hide('#mask');
    }
  } else if (lyrics.lines?.length) {
    delete lyrics.status;
    versionSearch = {id, seq:run, status:result.status, candidates:result.candidates || []};
  } else {
    lyrics.status = result.status;
    lyrics.candidates = result.candidates || [];
  }
  scheduleLyricAlignment();
  refreshLyricView();
}
function renderLyricMatches() {
  const box = $('#lyricMatches');
  const search = lyricSearchState();
  const busy = search.status === 'loading';
  const choices = search.status === 'choices' ? search.candidates : [];
  $('.lyricQuery button').disabled = busy;
  const hint = choices.length
    ? '应用后自动同步。时间不准时，可在「歌词调整」里选择「点句同步整首」或「逐句校正」。'
    : onlineHints[search.status] || '查询网易云音乐和 LRCLIB';
  box.innerHTML = `<p role="status">${esc(hint)}</p>
    ${choices.map((item, i) => `<div class="lyricResult" aria-current="${item.id === lyrics.versionId}">
      <span><strong>${item.id === lyrics.versionId ? '<em>当前</em>' : ''}${esc(item.title)}</strong>
        <small>${esc([item.artist, item.album].filter(Boolean).join(' · '))}</small></span>
      <small class="provider">${esc(item.source || 'LRCLIB')}</small>
      <time>${item.duration ? clock(item.duration) : '—'}</time>
      <button type="button" class="action cut" data-act="chooseLyrics.${i}"
        aria-label="应用 ${esc(item.title)} · ${esc(item.artist)}">${icon('check', 15)}应用</button>
    </div>`).join('')}
    <div class="inline">${label('loadLrc','file-plus-2','关联本地文件')}</div>`;
}
function showLyricMatches(opener = $('#mask:not([hidden]) .cueSources #form')?.opener) {
  const state = lyricSearchState();
  const query = state.searchQuery || track;
  const search = `<div class="lyricQuery">
    ${field('title', '曲名', query.title, 'text', 'required maxlength="256"')}
    ${field('artist', '艺术家（可留空）', query.artist, 'text', 'maxlength="256"')}
    <button class="action solid cut" type="submit">${icon('search', 16)}搜索</button>
  </div><div id="lyricMatches"></div>`;
  const submit = data => {
    if (lyricSearchState().status !== 'loading' && data.title.trim()) {
      const query = {title:data.title.trim(), artist:data.artist.trim()};
      lookupLyrics({refresh:true, query});
    }
    return false;
  };
  if (opener) {
    cuePage('联网搜索', `<div id="cuePicker">${search}</div>`, 'cueSources cueSearch', submit);
    $('#form').opener = opener;
    cuePageBack('歌词来源', actions.cueSources, 'backToCues');
    $('.lyricQuery input').focus();
  } else modal('选择歌词', search, '', submit, 'wide');
  renderLyricMatches();
  if (state.status !== 'choices')
    lookupLyrics(state.searchQuery ? {refresh:true, query:state.searchQuery} : {refresh:true});
}
async function setLyricNetwork(enabled) {
  await configure({onlineLyrics: enabled});
  if (enabled) scheduleOnlineLyrics();
  else clearTimeout(timers.autoLyrics);
  if (!lyrics.lines?.length) refreshLyricView();
}
// Across a long absence keep only the pulse state and a thumbnail of the
// light field. The GL context and its drawing buffers can be retired.
let lyricActivityLevel = 'active', lyricRetired = false, suspendedPulse;
let lightCanvas = document.createElement('canvas');
lightCanvas.id = 'light';
function replaceLightCanvas(next) {
  next.id = 'light';
  if (lightCanvas.isConnected) lightCanvas.replaceWith(next);
  lightCanvas = next;
}
function prepareLight() {
  if (lyricActivityLevel === 'hidden' || !cfg.spectrum || !window.AmbientLight || visual.light || visual.fault) return;
  try {
    // Swap the small 2D still and prime the live canvas in the same turn.
    if (suspendedPulse?.still) replaceLightCanvas(document.createElement('canvas'));
    visual.light = new AmbientLight(lightCanvas, () => { canvasDirty = true; });
    if (suspendedPulse && suspendedPulse.id === track?.id) Object.assign(visual.light, suspendedPulse.motion);
    suspendedPulse = null;
  } catch {
    visual.fault = true;
  }
}
function releaseLyricBuffers() {
  if (visual.warming != null) cancelIdleCallback(visual.warming);
  visual.warming = null;
  if (view !== 'immersive') {
    discardStagedScore();
    if (lyrics?.lines) preparedScores.delete(lyrics.lines);
  }
  const field = $('#field', listening);
  if (field) field.width = field.height = 1;
  if (!visual.light) return;
  const next = document.createElement('canvas');
  if (view === 'immersive' && track) {
    const {phase, bass, loudness, energy, envelope, rest, silence} = visual.light;
    suspendedPulse = {id: track.id, motion: {phase, bass, loudness, energy, envelope, rest, silence}};
    if (cfg.lyricStyle === 'ambient' && cfg.spectrum && !Artwork.pending && lightCanvas.style.opacity === '0.9') {
      try {
        if (visual.light.freezeInto(next)) next.style.opacity = .9;
      } catch (error) {
        console.warn('Ambient still', error);
      }
      suspendedPulse.still = true;
    }
  }
  visual.light.dispose();
  visual.light = visual.lightPrimed = null;
  replaceLightCanvas(next);
}
function scheduleLyricRetirement() {
  if (view === 'immersive' || lyricRetired || timers.lyricRetire || lyricActivityLevel === 'hidden') return;
  // Track changes outside the score must not keep restarting this timer.
  timers.lyricRetire = setTimeout(() => {
    timers.lyricRetire = 0;
    if (view === 'immersive') return;
    if (transition) return scheduleLyricRetirement();
    lyricRetired = true;
    releaseLyricBuffers();
  }, 60000);
}
function setLyricActivityLevel(level) {
  const previous = lyricActivityLevel;
  if (level === previous) return;
  lyricActivityLevel = level;
  if (level !== 'active' && visual.warming != null) {
    cancelIdleCallback(visual.warming);
    visual.warming = null;
  }
  if (level === 'hidden') {
    stopAmbientPreview();
    later('lyricSuspend', releaseLyricBuffers, 6000);
    return;
  }
  if (previous === 'hidden') {
    clearTimeout(timers.lyricSuspend);
    if (view === 'immersive' && track && state) syncSpectrum(true);
    const panel = $('#mask:not([hidden]) #pref-visual:not([hidden])');
    if (panel) previewAmbient(panel, true);
  }
  if (level === 'active') scheduleLyricPrep();
}
// Prepare the first score in its real, inert scroller. This gets font shaping
// and line wrapping out of the first click without painting a hidden view or
// running a second word clock. Drop it if the user navigates or changes song.
let stagedScore, scoreOpened = false;
function discardStagedScore() {
  if (!stagedScore) return;
  stagedScore = null;
  disposeLines();
  listening.replaceChildren();
  delete listening.dataset.track;
}
function stageScore() {
  if (scoreOpened || stagedScore || !canMove() || view !== 'home' || !listening.inert ||
      !lyrics.synced || !lyrics.lines?.length || lyrics.lines.length > 240 ||
      !$('.albumHero .large') || listening.childElementCount || !$('#mask').hidden) return;
  stagedScore = prepareLyricRows(lyrics);
  immersive(true);
}
function scheduleLyricPrep() {
  if (!track || lyricActivityLevel !== 'active' || lyricRetired ||
      visual.warming != null || document.hidden || !window.requestIdleCallback) return;
  scheduleLyricRetirement();
  if (reduceGraphics()) return;
  visual.warming = requestIdleCallback(() => {
    visual.warming = null;
    if (!track || document.hidden || lyricActivityLevel !== 'active' || reduceGraphics()) return;
    if (lyrics.lines?.length && renderedLyrics !== lyrics) prepareLyricRows(lyrics);
    Artwork.backdrop();
    if (cfg.spectrum && !visual.fault && !(view === 'immersive' && cfg.lyricStyle === 'ambient')) {
      prepareLight();
      visual.light?.prepare(Artwork.pixels);
    }
    stageScore();
  });
}
function syncSpectrum(opening = false) {
  if (!cfg.spectrum) syncAmbientShade(lightCanvas, 0);
  if (view === 'immersive') {
    // An already staged or restored score may open without calling writeLines.
    if (opening && lyrics.timingWarning) syncLyricActivity();
    clearTimeout(timers.lyricRetire);
    timers.lyricRetire = 0;
    if (lyricRetired) {
      lyricRetired = false;
      scheduleLyricPrep();
    }
  }
  canvasDirty = true;
  visual.settled = false;
  const button = $('#listenTools [data-act="spectrum"]');
  button?.classList.toggle('engaged', !!cfg.spectrum);
  button?.setAttribute('aria-pressed', String(!!cfg.spectrum));
  // When leaving ambient, the parent layer carries the fade. Keep the
  // last rendered frame intact for the whole motion, including reversals.
  if (cfg.spectrum && cfg.lyricStyle !== 'ambient' && listening.classList.contains('skinMotion')) return;
  // A late cover can arrive after the page has already faded in.
  lightCanvas.classList.toggle('switching', !opening || Artwork.pending);
  if (suspendedPulse?.still && suspendedPulse.id !== track?.id) lightCanvas.style.opacity = 0;
  if (!cfg.spectrum || cfg.lyricStyle !== 'ambient') lightCanvas.style.opacity = 0;
  else if (lightCanvas.isConnected && lyricActivityLevel !== 'hidden') {
    prepareLight();
    if (opening) {
      // The page itself supplies the fade. Repaint the reattached canvas
      // before the first visible frame, including when playback is paused.
      visual.primeLight = true;
      if (Artwork.pending) lightCanvas.style.opacity = 0;
      else paintLight(performance.now());
    }
  }
}
// Darken only the backdrop, preserving the chosen lyric ink and the original
// brightness. The renderer's rest envelope is shared by the live preview.
function syncAmbientShade(canvas, rest) {
  const shade = canvas.parentElement?.querySelector('.ambientShade');
  if (!shade) return;
  const level = cfg.ambientDimming && cfg.spectrum && cfg.motion ? rest : 0;
  if (shade.level !== level) {
    shade.level = level;
    shade.style.opacity = level;
  }
}
function displayLyricRange(input) {
  const fraction = (input.valueAsNumber - input.min) / (input.max - input.min);
  input.style.setProperty('--at', fraction * 100 + '%');
  const percent = ['lyricBrightness', 'ambientPulse', 'ambientRichness', 'lyricBlur', 'lyricGlow'].includes(input.name);
  const text = input.value + (percent ? '%' : '');
  input.nextElementSibling.value = text;
  input.setAttribute('aria-valuetext', text);
}
function lyricBrightnessLevel() {
  if (!cfg.autoBrightness) return cfg.lyricBrightness;
  const luma = Artwork.brightness;
  const pale = cfg.lyricInk === 'black' || (cfg.lyricInk === 'auto' && luma >= .74);
  return Math.round(pale ? 75 + 10 * luma : 50 - 19 * luma);
}
function syncLyricTone() {
  scheduleLyricPrep();
  if (track && listening.dataset.track === String(track.id)) {
    const holder = $('.lightLayer .printSource:first-child', listening);
    const backdrop = Artwork.backdrop();
    if (holder && backdrop && holder.firstChild !== backdrop) holder.replaceChildren(backdrop);
    if (holder && !backdrop && !Artwork.pending) holder.replaceChildren();
  }
  listening.classList.toggle('noCover', !Artwork.source);
  applyLyricTone();
}
function applyLyricTone() {
  const level = lyricBrightnessLevel();
  const light = clamp((level - 44) / 64);
  const dark = clamp((44 - level) / 46);
  // Only a fixed ink choice needs local contrast protection. Automatic ink
  // follows the background, never changing the brightness underneath it.
  let readingLight = light;
  if (cfg.lyricInk === 'black') readingLight = .55 + .33 * level / 100;
  if (cfg.lyricInk === 'white') readingLight *= .34;
  const wash = alpha => alpha ? `rgba(249,250,255,${alpha})` : `rgba(3,5,13,${dark})`;
  const darkInk = cfg.lyricInk === 'black' || (cfg.lyricInk === 'auto' && light >= .4);
  const preview = $('#mask:not([hidden]) #ambientPreview');
  for (const surface of preview ? [listening, preview] : [listening]) {
    surface.style.setProperty('--wash', wash(light));
    surface.style.setProperty('--reading-wash', wash(readingLight));
    surface.classList.toggle('darkInk', darkInk);
  }
  // The glass spans both areas and always has white controls.
  document.body.style.setProperty('--ambient-light', Math.max(light, readingLight));
  if (preview) {
    const range = $('#lyricBrightness');
    range.value = level;
    displayLyricRange(range);
  }
}
function syncLyricStyle() {
  listening.classList.toggle('ambientLyrics', cfg.lyricStyle === 'ambient');
  syncLyricTone();
  for (const button of $$('.lyricModes button', listening)) {
    button.setAttribute('aria-pressed', String(button.dataset.act === 'lyricStyle.' + cfg.lyricStyle));
  }
}
function changeLyricStyle(style) {
  if (view !== 'immersive' || style === cfg.lyricStyle) return;
  releaseIntro?.();
  return changeSkin(() => {
    const restore = rememberReadingPosition();
    // The skin owns its own transition. Rebuilding all transport icons and
    // refreshing typography here invalidates the measurements for the move.
    cfg.lyricStyle = style;
    const saved = api('config', { lyricStyle: style });
    syncLyricStyle();
    syncLyricControls();
    if (restore) restore();
    else if (!browsingLyrics) scrollLine(true);
    syncSpectrum(true);
    return saved;
  });
}
const titleWords = new Intl.Segmenter('zh', { granularity: 'word' });
function sleeveTitle(title) {
  // Let the two balanced lines break between words, including in titles
  // without spaces. A <wbr> preserves the original text and tooltip.
  if (!/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(title)) return esc(title);
  const words = Array.from(titleWords.segment(title));
  return words.map(({segment, isWordLike}, i) =>
    (isWordLike && words[i - 1]?.isWordLike ? '<wbr>' : '') + esc(segment)
  ).join('');
}
function immersive(shared, changingTrack = false) {
  stopSkinChange();
  listening.dataset.track = String(track.id);
  const artists = track.artistNames?.length ? track.artistNames : [track.artist];
  listening.innerHTML = `
  <div class="scorePaper" aria-hidden="true">
    <div class="slope">
      <div class="listenPrint">${img(track.id, 'printSource', true)}</div>
      <canvas id="field"></canvas>
    </div>
  </div>
  <div class="lightLayer" aria-hidden="true">
    <div class="listenPrint"><span class="printSource"></span></div>
    <i class="ambientShade"></i>
  </div>
  <div id="lyricToolZone">
    <div id="listenTools">
      <button class="collapse" data-act="back" title="收起歌词 · L / F">${icon('chevron-down', 21)}收起</button>
      <div class="lyricModes" role="group" aria-label="歌词样式">
        <button data-act="lyricStyle.classic">${icon('panel-left', 15)}经典</button>
        <button data-act="lyricStyle.ambient">${icon('sparkles', 15)}沉浸</button>
      </div>
      <div class="lyricActions" role="group" aria-label="歌词工具">
        ${btn('spectrum', 'audio-lines', '切换音乐可视化')}
        <button data-act="translate" class="ib translationSwitch" title="显示或隐藏译文" hidden>译</button>
        <button data-act="readingMenu" class="ib" title="日语读音" aria-label="日语读音" aria-haspopup="true" hidden>音</button>
        ${btn('audioInfo', 'info', '音频信息') + btn('alignLyrics', 'wand-sparkles', '歌词调整') + btn('lyricOptions', 'settings-2', '歌词设置')}
      </div>
    </div>
  </div>
  <div class="listenBody">
    <article id="sleeve">
      <button class="seat" data-act="back" title="收起歌词 · L / F" aria-label="收起歌词"></button>
      <h1 title="${esc(track.title)}">${sleeveTitle(track.title)}</h1>
      <p>${artists.map(name =>
        `<button data-act="lyricArtist" title="查看艺术家 · ${esc(name)}"><span>${esc(name)}</span></button>`
      ).join('')}</p>
    </article>
    <div id="verses" aria-label="歌词" tabindex="0"></div>
    <div id="lyricCue" role="group" aria-label="按句校准歌词" hidden>
      ${icon('scan-line',17)}<span id="cueText">唱到哪句，就点哪句同步</span>
      <button data-act="cancelCue" title="恢复跟唱，不调整时间 · Esc">${icon('x',16)}取消校准</button>
    </div>
  </div>`;
  syncLyricStyle();
  $('.lightLayer', listening).append(lightCanvas);
  if (!shared) {
    const seat = $('#sleeve .seat');
    const art = $('.albumHero .large');
    if (art?.dataset.art === track.id + 'L') seat.append(art);
    else seat.innerHTML = img(track.id, 'large', true);
  }
  // Navigation primes the light after switching views. In-place track
  // changes retain the renderer's normal palette interpolation instead.
  if (view === 'immersive') syncSpectrum();
  writeLines(changingTrack);
  mountArts(listening);
}
function pop(el, items, e) {
  const menu = $('#menu');
  menu.replaceChildren();
  for (const [ico, n, fn, marked] of items) {
    if (!n) {
      menu.insertAdjacentHTML('beforeend', '<hr>');
      continue;
    }
    const b = document.createElement('button');
    b.innerHTML = icon(ico, 16) + esc(n) + (marked ? icon('check', 15) : '');
    b.onclick = () => {
      hide('#menu');
      fn();
    };
    menu.appendChild(b);
  }
  show('#menu');
  const r = el?.getBoundingClientRect();
  const x = e?.clientX ?? r.left,
    y = e?.clientY ?? r.bottom + 6;
  menu.style.left = clamp(x, 8, innerWidth - menu.offsetWidth - 8) + 'px';
  menu.style.top =
    (r && y + menu.offsetHeight > innerHeight - 8
      ? Math.max(8, r.top - 5 - menu.offsetHeight)
      : clamp(y, 8, innerHeight - menu.offsetHeight - 8)) + 'px';
}
function modal(title, html, submit = '', fn = null, cls = '') {
  const el = $('#modal');
  el.className = cls;
  el.innerHTML = `<div class="dialogHead"><i class="slashes"></i><h2 id="modalTitle">${esc(title)}</h2><span class="spacer"></span>${btn('cancel', 'x', '关闭')}</div><form id="form"><div id="fields">${html}</div>${submit ? `<div class="formEnd">${label('cancel', '', '取消')}<button class="action solid cut" type="submit">${esc(submit)}</button></div>` : ''}</form>`;
  show('#mask');
  mountArts();
  const form = $('#form');
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (!fn) return;
    const data = Object.fromEntries(new FormData(form));
    if ((await fn(data)) !== false && form.isConnected) hide('#mask');
  };
  setTimeout(() => $('input[autofocus]', el)?.focus(), 30);
}
const ask = (title, text, confirm, go) => modal(title, `<p>${esc(text)}</p>`, confirm, go, 'narrow');
const field = (name, label, val = '', type = 'text', extra = '') =>
  `<label class="field"><span>${label}</span><input name="${name}" type="${type}" value="${esc(val)}" ${extra}></label>`;
const select = (name, label, values, val) =>
  `<label class="field"><span>${label}</span><select name="${name}">${Object.entries(values)
    .map(([k, v]) => `<option value="${esc(k)}" ${String(val) === k ? 'selected' : ''}>${esc(v)}</option>`)
    .join('')}</select></label>`;
const toggle = (name, title) =>
  `<label class="switch">${title}<input type="checkbox" name="${name}" ${cfg[name] ? 'checked' : ''}><i></i></label>`;
const folderMinus = `<svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none"
  stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round">
  <path d="M2 6a2 2 0 0 1 2-2h5l2.5 3H20a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2Z M8.5 13.5h7"/></svg>`;
function folderManagerButton() {
  const count = summary.excludedFolders?.length || 0;
  return `<button type="button" class="action line" data-act="excludedFolders" title="管理已排除的文件夹">
    ${folderMinus}已排除 <b>${count}</b></button>`;
}
async function changeFolderVisibility(path, exclude, button) {
  button.disabled = true;
  try {
    summary.excludedFolders = await api('excludeFolder', {path, exclude});
    await refresh(true);
    return true;
  } catch {
    return false;
  } finally {
    button.disabled = false;
  }
}
function excludeFolder(path) {
  modal('排除文件夹', `<div class="folderPath">${folderMinus}<strong>${esc(path)}</strong></div>
    <p>此文件夹及子文件夹里的曲目将从曲库隐藏。原文件、收藏、歌单和当前播放队列都会保留。</p>
    <p>可在「文件夹 → 已排除」中恢复。</p>`, '排除', async () => {
      const ok = await changeFolderVisibility(path, true, $('#form [type=submit]'));
      if (ok) notify('已隐藏该文件夹及其子文件夹的曲目');
      return ok;
    }, 'narrow');
}
function excludedFolders() {
  modal('已排除的文件夹', '<div id="excludedList"></div>');
  renderExcludedFolders();
}
function renderExcludedFolders() {
  const box = $('#excludedList');
  if (!box) return;
  const paths = summary.excludedFolders || [];
  box.innerHTML = paths.length ? paths.map((path, i) =>
    `<div class="folderPath">${folderMinus}<strong>${esc(path)}</strong>
      ${label('restoreFolder.' + i, 'undo-2', '恢复')}</div>`).join('') +
    '<p>恢复后无需重新扫描。若上级文件夹仍被排除，曲目会继续隐藏。</p>'
    : '<p>暂无排除项。点击文件夹旁的排除按钮，即可隐藏该文件夹和子文件夹中的曲目。</p>';
  $$('#excludedList button').forEach((b, i) => b.folderPath = paths[i]);
}
async function restoreFolder(el) {
  const box = $('#excludedList');
  for (const button of $$('button', box)) button.disabled = true;
  const ok = await changeFolderVisibility(el.folderPath, false, el);
  if (box.isConnected) {
    if (ok && !summary.excludedFolders.length) hide('#mask');
    else renderExcludedFolders();
  }
  if (ok) notify('已取消排除');
}
function openImport() {
  modal(
    '导入本地音乐',
    `<div class="imports">${label('folder', 'folder-plus', '选择文件夹', 'solid cut') + label('file', 'file-audio', '选择音频文件')}</div>
 <p>支持直接拖入文件或文件夹。扫描会包含子文件夹，并跳过已收录的文件。</p>
 <div class="subhead">曲库目录<span class="spacer"></span>${btn('rescan', 'refresh-cw', '重新扫描')}</div>
 ${summary.folders.map((f, i) => `<div class="folderRow"><span title="${esc(f)}">${esc(f)}</span>${btn('unindex.' + i, 'x', '从曲库中移除')}</div>`).join('') || '<p>还没有添加文件夹</p>'}
 <div class="subhead">声场测试</div><p>9 段低音量立体声测试信号，供检查左右声道、频段和动态。</p>${summary.scenes.length ? label('removeScenes', 'minus', '移除测试音') : label('scenes', 'headphones', '添加测试音')}`,
  );
}
async function scan(mode) {
  hide('#mask');
  if (await api('scan', { mode })) notify('正在扫描音频文件…', 1200);
}
async function remove(p) {
  await command('remove', p);
  await refresh(true);
  notify('已从曲库移除，原文件保留');
}
async function fav(t) {
  if (!t) return;
  const next = await api('favorite', { id: t.id, value: !t.favorite });
  Object.assign(t, next);
  if (track?.id === t.id) track = next;
  remember(t);
  updateButtons();
  showFavorite(next);
}
function showFavorite(t) {
  if (view === 'favorites' || (canFilterArtists() && artistScope === 'fromFavorites')) return draw();
  if (view === 'playlists') return refresh(true);
  list?.pages?.forEach(rows => {
    const cached = rows.find(row => row.id === t.id);
    if (cached) cached.favorite = t.favorite;
  });
  if (list?.pages) renderRows(true);
}
function artistHeart(g, i) {
  const title = (g.liked ? '取消收藏艺术家' : '收藏艺术家') + ' · ' + g.name;
  return `<button type="button" class="ib artistHeart" data-act="artistHeart.${i}"
    aria-label="${esc(title)}" title="${esc(title)}" aria-pressed="${!!g.liked}">${icon('heart', 17, g.liked)}</button>`;
}
async function toggleArtistHeart(el, g, i) {
  el.disabled = true;
  try {
    g.liked = await api('favoriteArtist', { name: g.name, value: !g.liked });
    el.outerHTML = artistHeart(g, i);
    if (artistScope === 'liked') await draw();
    else if ($('#groups .artistTile')) {
      const j = window.groups.findIndex(row => row.name === g.name);
      if (j >= 0) {
        window.groups[j].liked = g.liked;
        const heart = $('#groups [data-act="artistHeart.' + j + '"]');
        if (heart) heart.outerHTML = artistHeart(g, j);
      }
    }
  } finally {
    el.disabled = false;
  }
}
async function artistFilter() {
  const seq = viewSeq;
  const artists = await api('groups', {kind: 'artist'});
  if (seq !== viewSeq) return;
  const initial = new Set(Array.isArray(artistScope) ? artistScope : []);
  let preset = typeof artistScope === 'string' ? artistScope : null;
  const selected = new Set(artists.filter(g => artistScope === null || (preset ? g[preset] : initial.has(g.name))));
  modal('筛选艺术家', `
    <label class="artistSearch">${icon('search', 18)}
      <input autofocus type="search" placeholder="搜索艺术家" aria-label="搜索艺术家" autocomplete="off">
      <small id="artistMatches"></small>
    </label>
    <div class="artistBatch">
      <button type="button" data-batch="all">全选</button>
      <button type="button" data-batch="none">全不选</button>
      <button type="button" data-batch="invert">反选</button>
      <span class="spacer"></span>
      <button type="button" data-batch="liked" title="选中所有已收藏的艺术家">${icon('heart',15,true)}红心艺术家</button>
      <button type="button" data-batch="fromFavorites" title="选中至少有一首红心歌曲的艺术家">${icon('music',15)}有红心歌曲</button>
    </div>
    <div id="artistList"></div>
    <small class="artistHint">勾选可临时筛选曲库，点爱心可单独收藏艺术家。</small>`,
    '应用筛选', () => {
      const names = [...selected].map(g => g.name);
      return applyArtistScope(preset ?? (names.length === artists.length ? null : names));
    }, 'artistPicker');
  const form = $('#form'), input = $('.artistSearch input', form), box = $('#artistList', form);
  $('.formEnd', form).insertAdjacentHTML('afterbegin', '<strong id="artistTotals" aria-live="polite"></strong><span class="spacer"></span>');
  let matches = [], shown = 0;
  const update = () => {
    const total = groupTrackCount(selected);
    $('#artistTotals', form).textContent = `已选 ${selected.size} 位 · ${total.toLocaleString()} 首`;
    for (const b of $$('[data-batch]', form)) b.classList.toggle('chosen', b.dataset.batch === preset);
    for (const c of $$('input', box)) c.checked = selected.has(artists[c.value]);
  };
  const more = () => {
    const chunk = matches.slice(shown, shown + 100);
    shown += chunk.length;
    box.insertAdjacentHTML('beforeend', chunk.map(i => {
      const g = artists[i];
      return `<div class="artistChoice"><label>
        <input type="checkbox" value="${i}" ${selected.has(g) ? 'checked' : ''}>
        <span title="${esc(g.name)}">${esc(g.name)}</span><small>${g.count} 首</small>
        </label>${artistHeart(g, i)}</div>`;
    }).join(''));
  };
  const render = () => {
    const q = input.value.trim().normalize('NFKC').toLowerCase();
    matches = [];
    artists.forEach((g, i) => {
      if (g.name.normalize('NFKC').toLowerCase().includes(q)) matches.push(i);
    });
    $('#artistMatches', form).textContent = q ? `匹配 ${matches.length} 位` : `共 ${artists.length} 位`;
    $('.artistHint', form).textContent = q ? '全选、全不选和反选仅作用于搜索结果。' : '勾选可临时筛选曲库，点爱心可单独收藏艺术家。';
    shown = 0;
    box.innerHTML = matches.length ? '' : '<p>没有匹配的艺术家</p>';
    box.scrollTop = 0;
    more();
    update();
  };
  box.onscroll = () => {
    if (shown < matches.length && box.scrollTop + box.clientHeight > box.scrollHeight - 240) more();
  };
  input.oninput = render;
  box.onchange = e => {
    preset = null;
    const g = artists[e.target.value];
    if (e.target.checked) selected.add(g);
    else selected.delete(g);
    update();
  };
  box.onclick = async e => {
    const button = e.target.closest('.artistHeart');
    if (!button) return;
    e.stopPropagation();
    const i = +button.dataset.act.split('.')[1], g = artists[i];
    await toggleArtistHeart(button, g, i);
    if (preset === 'liked') {
      if (g.liked) selected.add(g);
      else selected.delete(g);
    }
    if (form.isConnected) update();
  };
  $('.artistBatch', form).onclick = e => {
    const action = e.target.closest('button')?.dataset.batch;
    if (!action) return;
    if (action === 'liked' || action === 'fromFavorites') {
      preset = action;
      input.value = '';
      selected.clear();
      for (const g of artists) if (g[preset]) selected.add(g);
      render();
      return;
    }
    preset = null;
    for (const i of matches) {
      const g = artists[i];
      if (action === 'all' || (action === 'invert' && !selected.has(g))) selected.add(g);
      else selected.delete(g);
    }
    update();
  };
  render();
}
function trackMenu(t, e, el) {
  if (t.online) return pop(el, [
    ['radio', '返回在线', () => go('online')],
    ['timer', '睡眠定时', sleepMenu],
  ], e);
  const p = summary.playlists.find((p) => p.id === page.playlist);
  // Right-clicking a queue entry over a detail page must not play the page.
  const detail = playbackCollection(list?.opts) && (el || e?.target)?.closest('#results .song') && list.opts;
  const options = [
    ...(detail ? [['play', '从这首开始插播当前列表', () => play(t.id, detail)]] : []),
    ['list-start', '下一首播放', () => enqueue('insert', t)],
    ['list-end', '加入队列', () => enqueue('append', t)],
    ...(portraitWindow.matches && t.album ? [['album', '查看专辑', () => openGroup('album', t.album)]] : []),
    ...(t.album ? [['disc-3', '插播整张专辑', () => insertAlbum(t.album)]] : []),
    ['list-plus', '添加到歌单', () => pickPlaylist([t.id])],
    ['info', '音频信息', () => audioInfo(t)],
    ...(t.albumKey ? [['palette', '专辑配色', () => AlbumColors.open(t)]] : []),
    ['pencil', '曲目信息与编辑', () => editTrack(t)],
    ['folder-open', '在资源管理器中显示', () => api('reveal', { id: t.id })],
  ];
  if (track?.id === t.id) options.push(['timer', '睡眠定时', sleepMenu]);
  if (p && !p.rules)
    options.push([
      'minus',
      '从歌单移除',
      async () => {
        await api('playlist', { action: 'remove', id: p.id, ids: [t.id] });
        refresh(true);
      },
    ]);
  options.push(
    [],
    [
      'trash-2',
      '从曲库移除',
      () =>
        ask('从曲库移除', `将移除《${t.title}》的本地索引和歌单记录。原文件会保留。`, '移除', () =>
          remove({ id: t.id }),
        ),
    ],
  );
  pop(el, options, e);
}
async function enqueue(action, t) {
  await command('changeQueue', { action, value: t.id });
  notify(action === 'insert' ? '已设为下一首' : '已加入播放队列');
}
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
const rateText = hz => hz ? hz / 1000 + ' kHz' : '—';
const dbText = db => Number.isFinite(db) ? (db > 0 ? '+' : '') + db.toFixed(2) + ' dB' : '—';
function audioInfo(t) {
  if (!t) return;
  const channels = { 1: '单声道', 2: '立体声' }[t.channels] || (t.channels ? t.channels + ' 声道' : '—');
  const metric = (name, value) => `<div><dt>${name}</dt><dd>${esc(value)}</dd></div>`;
  const size = t.size ? (t.size / 1048576).toFixed(2) + ' MiB' : '—';
  const ms = Math.round(t.duration * 1000);
  modal('音频信息', `
    <div class="audioIdentity">${img(t.id)}
      <div><strong>${esc(t.title)}</strong><span>${esc(t.artist)}</span></div>
      <b class="cut">${t.missing ? '文件失效' : rank(t)}</b>
    </div>
    <dl class="audioSpecs">
      ${metric('音频格式', t.format || '—')}
      ${metric('采样率', rateText(t.sampleRate))}
      ${metric('位深', t.bitDepth ? t.bitDepth + ' bit' : '—')}
      ${metric('码率', t.bitrate ? t.bitrate + ' kbps' : '—')}
    </dl>
    <dl class="audioDetails">
      ${metric('专辑', t.album || '—')}${metric('声道', channels)}
      ${metric('时长', ms ? clock(ms / 1000) + '.' + pad(ms % 1000, 3) : '—')}${metric('文件大小', size)}
      ${metric('文件路径', t.path || '—')}
    </dl>
    ${routePanel(t.id)}`, '', null, 'audioInfo');
  updateAudioRoute();
}
function routePanel(source) {
  return `<section id="audioRoute" data-source="${source}" hidden>
    <div><strong>播放链路</strong><span class="spacer"></span>
      ${label('eq', 'sliders-vertical', '音频控制台', '')}</div>
    <div class="routeSteps"></div><small></small>
  </section>`;
}
function updateAudioRoute() {
  if ($('#mask').hidden) return;
  const waiting = state.outputWaiting;
  const ready = !waiting && state.sampleRate > 0 && !state.error && !state.loading && state.outputFormat !== '';
  const source = state.sourceRate || track?.sampleRate;
  const mix = $('#mixRate');
  if (mix) {
    const rate = ready && state.device === mix.dataset.output ? state.sampleRate : +mix.dataset.rate;
    const message = waiting ? '等待输出设备 · 自动重试中' : !rate ? '设备不可用' :
      [source && '音源 ' + rateText(source), '系统混音 ' + rateText(rate)].filter(Boolean).join('  →  ');
    if (mix.textContent !== message) mix.textContent = message;
    const problem = $('#deviceError');
    if (problem.textContent !== (state.error || '')) {
      problem.hidden = !state.error;
      problem.textContent = state.error || '';
    }
    return;
  }
  const route = $('#audioRoute');
  if (!route) return;
  route.hidden = +route.dataset.source !== track?.id;
  if (route.hidden) return;
  const output = ready ? rateText(state.sampleRate) : waiting ? '等待设备' : state.error ? '输出异常' : state.loading ? '载入中' : '待机';
  const converted = ready && source && source !== state.sampleRate;
  const steps = [
    [[track?.format || '音源', track?.bitDepth && track.bitDepth + ' bit'].filter(Boolean).join(' · '), rateText(source)],
    [converted ? '解码与重采样' : '解码', ready ? 'PCM Float32' : '—'],
    ['系统混音', output],
  ];
  const description = state.error || (waiting ? '正在等待可用的输出设备，连接后会自动重试。' : ready
    ? [state.device, state.outputChannels && state.outputChannels + ' 声道',
       cfg.eq?.some(v => v !== 0) ? 'EQ 已调节' : 'EQ 平直',
       '前级与曲目增益 ' + dbText(state.effectiveGain)].filter(Boolean).join(' · ')
    : '播放时显示设备和增益。');
  const key = JSON.stringify([steps, description]);
  if (route.dataset.key === key) return;
  route.dataset.key = key;
  $('.routeSteps', route).innerHTML = steps.map(([name, value]) =>
    `<span>${esc(name)}<b>${esc(value)}</b></span>`).join(icon('arrow-right', 17));
  $('small', route).textContent = description;
}
function editTrack(t) {
  const fields = [
    'title',
    'artist',
    'album',
    'albumArtist',
    'genre',
    'year',
    'trackNumber',
    'discNumber',
    'rating',
  ];
  modal(
    '曲目信息',
    `<div class="fileInfo">${img(t.id)}<span>${quality(t)}　·　${t.bitrate} kbps　·　${t.channels} 声道<small>${esc(t.path)}</small></span></div>
 <div class="formGrid">${fields.map((k, i) => field(k, ['曲名', '艺术家', '专辑', '专辑艺术家', '曲风', '年份', '曲序', '碟序', '评分 0–5'][i], t[k] || '', i > 4 ? 'number' : 'text', i > 4 ? `min="0" max="${i === 8 ? 5 : 9999}"` : 'maxlength="250"')).join('')}</div>
 <p>变更只保存在本地曲库。清空文字可恢复原标签。</p>`,
    '保存更改',
    async (values) => {
      const fields = Object.fromEntries(
        Object.entries(values)
          .filter(([k, v]) => v !== String(t[k] || ''))
          .map(([k, v]) => [k, v || null]),
      );
      await api('edit', { id: t.id, fields });
      await command('status');
      await refresh(true);
      notify('已保存到本地曲库');
    },
  );
}
function pickPlaylist(ids) {
  const lists = summary.playlists.filter((p) => !p.rules);
  modal(
    '添加到歌单',
    `<div class="choices">${label('newForSelection', 'plus', '新建歌单', 'solid cut')}${lists.map((p) => label('put.' + p.id, 'list-music', p.name)).join('')}</div>`,
    '',
    null,
    'narrow',
  );
  actions.newForSelection = () => playlistEditor(null, ids || []);
  actions.put = async (el, t, key) => {
    const n = await api('playlist', { action: 'add', id: +key, ids, opts: libraryOptions() });
    hide('#mask');
    notify(`已加入 ${n} 首，重复曲目已跳过`);
    refresh(false);
  };
}
function playlistEditor(p = null, ids = null) {
  const r = p?.rules || {};
  modal(
    p ? '编辑歌单' : '新建歌单',
    `${field('name', '歌单名称', p?.name, 'text', 'autofocus required maxlength="80"')}
 ${!p && !ids ? select('kind', '类型', { normal: '手动添加', smart: '按条件自动更新' }, 'normal') : ''}
 <section id="rules" ${p?.rules ? '' : 'hidden'}>
 ${select('match', '匹配方式', {all: '满足全部条件', any: '满足任意条件'}, r.match || 'all')}
 <div class="formGrid">${
   field('search', '匹配关键词', r.search) +
   select(
     'lossless',
     '音质',
     { '': '不限', yes: '无损', no: '有损' },
     r.lossless == null ? '' : r.lossless ? 'yes' : 'no',
   ) +
   select(
     'favorite',
     '喜欢状态',
     { '': '不限', yes: '已喜欢', no: '未喜欢' },
     r.favorite == null ? '' : r.favorite ? 'yes' : 'no',
   ) +
   [
     ['minYear', '起始年份'],
     ['maxYear', '截止年份'],
     ['minRating', '最低评分'],
     ['minPlays', '最少播放次数'],
     ['maxPlays', '最多播放次数'],
     ['addedDays', '最近几天添加'],
   ]
     .map(([k, n]) => field(k, n, r[k], 'number', 'min="0"'))
     .join('')
 }</div>
 <div class="subhead">歌单上限</div>
 <div class="formGrid">${field('maxTracks', '最多曲目（首）', r.maxTracks, 'number', 'min="1" step="1" placeholder="不限"') +
 field('maxMinutes', '总时长（分钟）', r.maxDuration ? r.maxDuration / 60 : '', 'number',
   'min="0.016" step="any" placeholder="不限"')}</div>
 <p>留空表示不限。按歌单顺序加入，达到首数或下一首会超时即停止。</p></section>`,
    p ? '保存' : '创建',
    async (data) => {
      const smart = p ? !!p.rules : data.kind === 'smart';
      const rules = smart ? { ...r } : null;
      for (let [k, v] of Object.entries(data))
        if (smart && !['kind', 'name'].includes(k)) {
          if (k === 'maxMinutes') {
            if (v === '') delete rules.maxDuration;
            else rules.maxDuration = Math.round(+v * 60);
          } else if (k === 'match') rules.match = v;
          else if (v === '') delete rules[k];
          else rules[k] = k === 'search' ? v : ['favorite', 'lossless'].includes(k) ? v === 'yes' : +v;
        }
      const row = await api('playlist', {
        action: p ? 'edit' : 'create',
        name: data.name,
        id: p?.id,
        rules,
        ids,
      });
      if (Array.isArray(ids) && ids.length === 0)
        await api('playlist', { action: 'add', id: row.id, opts: libraryOptions() });
      await refresh(false);
      if (p && page.playlist === row.id) {
        page.scroll = page.topItem = 0;
        await draw();
      } else go('library', { playlist: row.id });
    },
  );
  const kind = $('[name=kind]');
  if (kind) kind.onchange = () => ($('#rules').hidden = kind.value !== 'smart');
}

function sleepMenu() {
  modal(
    '睡眠定时',
    `<p>${state.sleep ? '剩余 ' + clock(state.sleep) : '到时自动暂停播放'}</p><div class="choices">${[15, 30, 45, 60, 90, 0].map((m) => label('sleep.' + m, 'timer', m ? m + ' 分钟' : '取消定时')).join('')}</div>`,
    '',
    null,
    'narrow',
  );
}
function syncLyricTypography() {
  listening.classList.toggle('diagonalLyrics', cfg.lyricLayout === 'diagonal');
  listening.style.setProperty('--lyric', cfg.lyricSize + 'px');
  listening.style.setProperty('--lyric-zh', cfg.lyricWeight ?? '');
  listening.style.setProperty('--lyric-en', cfg.lyricWeightEn ?? '');
  listening.style.setProperty('--lyric-ja', cfg.lyricWeightJa ?? '');
  listening.style.setProperty('--lyric-blur', cfg.lyricBlur / 100);
  listening.style.setProperty('--lyric-glow', cfg.lyricGlow / 100);
  listening.classList.toggle('glowingLyrics', cfg.lyricGlow > 0);
  listening.classList.toggle('clearLyrics', !cfg.lyricBlur);
}
function preferenceRange(key, title, min, max, step) {
  return `<label class="lyricRange">${title}
    <input type="range" id="${key}" name="${key}" min="${min}" max="${max}" step="${step}">
    <output for="${key}"></output></label>`;
}
function lyricPreferences() {
  return `<div id="lyricAppearance">
    <div class="subhead">歌词外观<span class="spacer"></span>
      <button id="resetAppearance" type="button">${icon('rotate-ccw', 14)}恢复默认</button>
    </div>
    ${preferenceRange('lyricSize', '歌词字号', 16, 48, 1)}
    ${preferenceRange('lyricWeight', '中文粗细', 300, 900, 10)}
    ${preferenceRange('lyricWeightEn', '英文粗细', 300, 900, 10)}
    ${preferenceRange('lyricWeightJa', '日语粗细', 300, 900, 10)}
    ${preferenceRange('lyricBlur', '远句模糊', 0, 200, 5)}
    ${preferenceRange('lyricGlow', '高亮流光', 0, 200, 5)}
  </div>
  <div class="lyricInkChoice">
    ${select('lyricLayout', '经典歌词排列', {diagonal:'沿斜线',vertical:'竖直'}, cfg.lyricLayout)}
  </div>
  ${toggle('autoHideLyrics', '自动隐藏歌词控件')}
  ${toggle('lyricCountIn', '前奏和长间奏结束前倒数四拍')}
  ${toggle('translations', '显示译文和音译')}
  ${readingPreferences()}
  <section id="lyricTrack">
    ${cueLink('alignLyrics', 'wand-sparkles', '歌词调整', '时间校正、歌词来源与自动对齐')}
    ${typeof cfg.deepseekTranslation === 'boolean' ? cueLink('translationPacks', 'captions', '歌词翻译', 'DeepSeek · 离线翻译') :
      typeof cfg.japaneseTranslation === 'boolean' ? cueLink('translationPacks', 'captions', '离线翻译', '日译中与英译中模型') : ''}
    ${typeof cfg.deepseekTranslation === 'boolean' ? cueLink('retranslateLyrics', 'rotate-ccw', '重新翻译', '向 DeepSeek 提交翻译建议') : ''}
  </section>`;
}
async function changeLyricPreference({name, checked}) {
  if (name === 'onlineLyrics') return setLyricNetwork(checked);
  if (name === 'hideLyricCredits' || name === 'deepseekCredits') return toggleCredits(checked, name);
  if (translationPacks.some(p => p.field === name)) {
    await configure({[name]:checked});
    if (cfg[name] === checked) await refreshLocalTranslations();
    return;
  }
  if (name === 'autoAlignLyrics' || name === 'audioWordTiming' || recognitionPacks.some(p => p.field === name)) {
    await configure({[name]: checked});
    if (cfg[name] === checked) await refreshAutomaticLyrics();
  }
}
function bindLyricPreferences(panel) {
  syncReadingTools();
  syncRetranslateTools();
  const appearance = $('#lyricAppearance');
  const defaults = {lyricSize: 29, lyricWeight: null, lyricWeightEn: null, lyricWeightJa: null,
    lyricBlur: 100, lyricGlow: 100};
  const populate = () => {
    const defaultWeight = !lyrics.synced ? 600 : cfg.lyricStyle === 'ambient' ? 740 : 790;
    for (const input of $$('input', appearance)) {
      input.value = cfg[input.name] ?? defaults[input.name] ?? defaultWeight;
      displayLyricRange(input);
    }
  };
  const preview = values => {
    const reflow = view === 'immersive' &&
      Object.keys(values).some(key => key === 'lyricSize' || key.startsWith('lyricWeight'));
    const restore = reflow && rememberReadingPosition();
    Object.assign(cfg, values);
    syncLyricTypography();
    if (restore) restore();
    else if (reflow && !browsingLyrics) scrollLine(true);
  };
  populate();
  appearance.oninput = ({target}) => {
    displayLyricRange(target);
    preview({[target.name]: target.valueAsNumber});
  };
  $('#resetAppearance').onclick = () => {
    preview(defaults);
    populate();
    configure(defaults);
  };
  panel.onchange = ({target: el}) => {
    if (appearance.contains(el)) return configure({[el.name]: el.valueAsNumber});
    if (el.name === 'lyricLayout') return configure({ [el.name]: el.value });
    if (el.name === 'japaneseReading') return setJapaneseReading(el.value);
    if (el.name === 'translations') return setTranslations(el.checked).then(syncRetranslateTools);
    const restore = rememberReadingPosition();
    configure({ [el.name]: el.checked });
    if (el.name === 'autoHideLyrics') return syncLyricControls();
    if (el.name === 'lyricCountIn') return refreshCountIns();
    if (view === 'immersive') writeLines();
    restore?.();
  };
}
function lyricOptions() {
  preferences('lyrics');
}
async function setLyricOffset(value, confirm = false) {
  const id = track?.id, doc = lyrics;
  if (!id || !doc.synced) return;
  if (view === 'immersive' && (doc !== renderedLyrics || listening.dataset.track !== String(id))) return;
  const previous = doc.offset || 0;
  const offset = Math.round(value * 1000) / 1000;
  const applyOffset = seconds => {
    doc.offset = seconds;
    if (lyricBpm && renderedLyrics === doc && $('#verses')) {
      planCountIns(prepareLyricRows(doc).timings);
    }
    followLine();
    canvasDirty = true;
  };
  applyOffset(offset);
  try {
    await api('note', { id, offset });
  } catch {
    if (doc === lyrics && doc.offset === offset) applyOffset(previous);
    return;
  }
  if (confirm && doc === lyrics && doc.offset === offset) notify('已同步整首歌词 · ' + offsetText(offset));
  if (doc === lyrics && (cfg.audioWordTiming || doc.forceWords) &&
      doc.lines.some(row => !row.words?.length || row.inferredWordEnd)) {
    // Apply the shift immediately. Recheck the audio only once after nudging.
    later('recheckLyricOffset', async () => {
      const current = () => doc === lyrics && doc.offset === offset && !doc.status &&
        track?.id === id && doc.cached !== false && !lyricPickerOpen();
      if (!current()) return;
      // Avoid replacing the scroller while the next calibration is in progress.
      const next = await api('lyrics', {id}).catch(() => null);
      if (!next?.synced || !current()) return;
      if (next.analysisKey) {
        doc.analysisKey = next.analysisKey;
        scheduleLyricAlignment();
      } else if (applyWordOverlay(displayLyrics(next))) syncLyricActivity();
    }, 650);
  }
  return true;
}
async function loop() {
  if (!track) return;
  hide('#mask');
  if (state.loop) {
    await control('loop', null);
    notify('已取消 A–B 循环');
    return;
  }
  const pos = currentTime();
  if (abStart == null) {
    abStart = pos;
    notify('A 点 ' + clock(pos) + '　再次按 A 设置循环终点');
    return;
  }
  if (pos <= abStart + 0.3) {
    abStart = null;
    notify('选段过短，已清除起点');
    return;
  }
  const a = abStart;
  abStart = null;
  await control('loop', [a, pos]);
  notify('循环　' + clock(a) + ' – ' + clock(pos));
}
const miniDefaults = {
  width:460, height:78, opacity:100, skin:'classic',
  topmost:true, bilingual:true, passthrough:false,
};
let miniSending = null, miniDraft = {}, miniTimer;

function syncMini(options) {
  const button = $('#tools [data-act=miniToggle]');
  button?.classList.toggle('active', options.visible);
  button?.setAttribute('aria-pressed', String(options.visible));
  if (button) button.title = '桌面迷你播放条 · 右键打开设置';
  if ($('#mask').hidden || !$('#form [data-mini]')) return;
  // Never let a status poll or the previous resize reply replace a live drag.
  const live = {...miniDefaults, ...options, ...miniSending, ...miniDraft};
  for (const input of $$('#form [data-mini]')) {
    if (!input.disabled) input.checked = live[input.dataset.mini];
  }
  const sample = $('#miniSample');
  if (!sample) return;
  for (const radio of $$('#form [name=miniSkin]')) radio.checked = radio.value === live.skin;
  for (const input of $$('#form [data-mini-range]')) {
    const key = input.dataset.miniRange;
    if (!input.matches(':active') && input.valueAsNumber !== live[key]) input.value = live[key];
    const value = input.valueAsNumber;
    const text = value + (key === 'opacity' ? '%' : ' px');
    if (input.nextElementSibling.value === text) continue;
    input.style.setProperty('--at', 100 * (value - input.min) / (input.max - input.min) + '%');
    input.nextElementSibling.value = text;
    input.setAttribute('aria-valuetext', text);
    sample.style.setProperty('--mini-' + key, value);
  }
  sample.classList.toggle('glass', live.skin === 'ambient');
  const song = state.track;
  const id = String(song?.id ?? '');
  if (sample.dataset.track !== id) {
    sample.dataset.track = id;
    const art = song ? img(song.id) : '<span class="art">' + icon('audio-lines') + '</span>';
    sample.innerHTML = '<div class="miniWash">' + art + '</div>' + art + '<section><strong></strong><b></b><small></small></section>';
    mountArts(sample);
  }
  const time = state.position + (lyrics?.offset || 0) + .0005;
  const line = song && song.id === track?.id && lyrics?.synced && lyrics.lines.findLast(row => row.start <= time);
  const put = (sel, text) => {
    const node = $(sel, sample);
    if (node.textContent !== text) node.textContent = text;
  };
  put('strong', song?.title || 'OTORA');
  put('b', line?.text || (song ? song.artist || '' : '夜色轻落在窗前'));
  put('small', live.bilingual ? line?.translations?.[0] || line?.localTranslation || (!song ? 'Night falls by the window' : '') : '');
}

async function changeMini(action, input) {
  if (input) input.disabled = true;
  try {
    const response = await api('mini', {action});
    state.mini = response;
  } finally {
    if (input) input.disabled = false;
    if (state.mini) syncMini(state.mini);
  }
}
actions.miniToggle = () => changeMini('toggle');
const miniOption = (key, text) => `<label class="switch">${text}
  <input type="checkbox" data-mini="${key}"><i></i></label>`;
function miniSettings() {
  if (!state.mini) return '';
  return `<div class="subhead">桌面迷你播放条</div>
    <div class="miniPreference">${miniOption('visible','显示迷你播放条')}
    ${label('miniSettings','settings-2','迷你条设置')}</div>`;
}
async function flushMiniSettings() {
  clearTimeout(miniTimer);
  miniTimer = null;
  if (miniSending || !Object.keys(miniDraft).length) return;
  miniSending = miniDraft;
  miniDraft = {};
  try {
    const response = await api('mini', {action:'settings', ...miniSending});
    state.mini = response;
  } catch {
    // api() already reports the error. Restore any rejected values below.
  } finally {
    miniSending = null;
    syncMini(state.mini);
    if (Object.keys(miniDraft).length) flushMiniSettings();
  }
}
function updateMiniSettings(values, dragging = false) {
  Object.assign(miniDraft, values);
  syncMini(state.mini);
  if (!dragging) flushMiniSettings();
  else miniTimer ??= setTimeout(flushMiniSettings, 50);
}
function openMiniSettings() {
  if (!state?.mini) return;
  hide('#menu');
  const skin = (key, symbol, text, note) => `<label>
    <input type="radio" name="miniSkin" value="${key}">
    ${icon(symbol,21)}<span><b>${text}</b><small>${note}</small></span>${icon('check',17)}</label>`;
  const range = (key, name, min, max) => `<label class="lyricRange"><span>${name}</span>
    <input type="range" min="${min}" max="${max}" data-mini-range="${key}"><output></output></label>`;
  modal('迷你条设置', `
    <div class="miniPreference">${miniOption('visible','显示桌面迷你播放条')}
      <button type="button" class="action" id="miniReset">${icon('rotate-ccw',15)}恢复默认</button></div>
    <div class="miniStage" aria-hidden="true"><div id="miniSample"></div></div>
    <div class="miniSkins" role="radiogroup" aria-label="迷你条皮肤">
      ${skin('classic','panel-left','经典','炭黑底色 · 主题色歌词')}
      ${skin('ambient','sparkles','沉浸','封面氛围 · 白色歌词')}
    </div>
    <div class="miniSizes">${range('width','宽度',340,920) + range('height','内容高度',68,136) +
      range('opacity','不透明度',30,100)}</div>
    <div class="formGrid">${miniOption('topmost','窗口置顶') +
      miniOption('bilingual','双语歌词') + miniOption('passthrough','鼠标穿透')}</div>
    <small class="miniHint">鼠标移入可展开控制，拖动封面或歌词可移动迷你条。开启鼠标穿透后，悬停和点击都会停用，可在这里或系统托盘菜单中恢复。</small>`,
    '', null, 'miniSettings');
  syncMini(state.mini);
  $('#miniReset').onclick = () => updateMiniSettings(miniDefaults);
  $('#form').oninput = ({target:el}) => {
    if (el.dataset.miniRange) updateMiniSettings({[el.dataset.miniRange]:el.valueAsNumber}, true);
  };
  $('#form').onchange = ({target:el}) => {
    if (el.dataset.miniRange) return flushMiniSettings();
    if (el.name === 'miniSkin') return updateMiniSettings({skin:el.value});
    if (el.dataset.mini === 'visible') return changeMini(el.checked ? 'show' : 'hide', el);
    if (el.dataset.mini) updateMiniSettings({[el.dataset.mini]:el.checked});
  };
}
actions.miniSettings = openMiniSettings;
$('#tools').addEventListener('contextmenu', e => {
  if (!e.target.closest('[data-act=miniToggle]')) return;
  e.preventDefault();
  e.stopPropagation();
  openMiniSettings();
});
function fadeSettings() {
  if (cfg.fadeInMs == null || cfg.fadeOutMs == null) return '';
  const slider = (key, title) => `<label class="lyricRange">${title}
    <input type="range" name="${key}" min="0" max="5000" step="100" value="${cfg[key]}" data-fade>
    <output></output></label>`;
  return `<div class="subhead">音乐淡入淡出</div>
    ${slider('fadeInMs', '淡入') + slider('fadeOutMs', '淡出')}
    <small class="lyricPolicy">暂停时淡出，继续播放时淡入。设为 0 可关闭对应效果。自然切歌沿用这两个时长，手动切歌时淡出最多 0.15 秒。</small>`;
}
const accentLabel = cover => cover ? '备用强调色' : '强调色';

function interfacePreferences() {
  return `<div class="subhead">界面外观</div>
  <div class="formGrid">
    ${select('theme', '主题', { light: '亮色', dark: '深色' }, cfg.theme)}
    ${select('accent', accentLabel(cfg.coverAccent), { '#ffe334': '信号黄', '#a8f346': '青柠绿', '#70dcff': '冰川蓝', '#ff9361': '柿橙' }, cfg.accent)}
    ${select('font', '中文字体', { auto: '思源黑体 · Noto Sans SC', yahei: '微软雅黑' }, cfg.font)}
    ${select('density', '列表密度', { normal: '标准', compact: '紧凑' }, cfg.density)}
  </div>
  ${toggle('coverAccent', '强调色跟随封面') + AlbumColors.panel}
  ${toggle('motion', '界面动效')}
  <div class="progressSetting">
    进度条样式
    <div class="progressChoice" role="radiogroup" aria-label="进度条样式">
      <label><input type="radio" name="progressStyle" value="wave" ${cfg.progressStyle !== 'line' ? 'checked' : ''}>
        <span>${icon('audio-lines', 16)}波形</span></label>
      <label><input type="radio" name="progressStyle" value="line" ${cfg.progressStyle === 'line' ? 'checked' : ''}>
        <span><svg width="18" height="16" viewBox="0 0 18 16" aria-hidden="true">
          <path stroke="currentColor" stroke-width="1.6" d="M0 8H18"/><circle cx="11" cy="8" r="2.6" fill="currentColor"/>
        </svg>直线</span></label>
    </div>
  </div>`;
}

function generalPreferences() {
  return `<div class="subhead">窗口行为</div>
  ${toggle('tray', '点击关闭时收起到系统托盘')}
  ${miniSettings()}
  <div class="subhead">性能</div>
  ${toggle('adaptiveGpu', '其他应用占用大量 GPU 时降低渲染负载')}
  <div class="lyricInkChoice">
    ${select('adaptiveFps', '高负载时帧率上限', {30:'30 FPS',45:'45 FPS',60:'60 FPS'}, cfg.adaptiveFps)}
  </div>
  <small class="lyricPolicy">游戏等应用持续占用 GPU 时，即使播放器在前台也会限帧。歌词优先刷新，背景和频谱降低帧率。负载回落后自动解除限制。</small>
  <div class="subhead">文件关联<span class="spacer"></span>${label('defaultPlayer', 'file-audio', '设为默认播放器')}</div>
  <small class="lyricPolicy">在 Windows「默认应用」中选择用 OTORA 打开 MP3、FLAC、WAV 等格式。双击歌曲即可插播，播完接回原队列。</small>
  <div class="subhead">音乐库<span class="spacer"></span>${label('import', 'folder', '曲库管理')}</div>
  ${artistPortraitsAvailable ? toggle('artistPhotos', '自动获取艺术家图片') +
    '<small class="lyricPolicy">浏览时仅用艺术家名称查询 QQ 音乐和网易云音乐。关闭后仍可显示本机缓存。</small>' : ''}
  <details><summary>${icon('keyboard', 17)}快捷键</summary>
    <p>空格 播放或暂停　 ← / → 快进退 5 秒　 Ctrl + ← / → 切歌<br>Ctrl + K 搜索　Ctrl + O 导入　L / F 展开或收起歌词　Q 队列<br>A 选段循环　M 静音　F11 切换全屏　Esc 退出全屏或返回</p>
  </details>
  <small class="version">OTORA　/　0.5.0　 ·　 音乐播放器</small>`;
}

function playbackPreferences() {
  return `<div class="subhead">播放行为</div>
    ${toggle('resume', '启动时恢复上次进度')}
    ${fadeSettings()}
    <div class="subhead">播放工具</div>
    <div class="inline">${label('eq', 'sliders-vertical', '音频控制台') + label('sleepMenu', 'timer', '睡眠定时')}</div>`;
}

function visualPreferences() {
  return `${interfacePreferences()}
    <div class="subhead">${toggle('spectrum', '音乐可视化')}</div>
    <small class="lyricPolicy">播放台和经典歌词显示频谱，沉浸歌词的背景随音乐起伏。</small>
    <div class="subhead">沉浸背景与文字<span class="spacer"></span>
      <button id="resetPulse" type="button">${icon('rotate-ccw', 14)}重置色彩与呼吸</button>
    </div>
    <div class="previewStrip" aria-hidden="true">
      <div id="ambientPreview"><i class="ambientShade"></i><span></span></div>
    </div>
    <div class="lyricInkChoice">
      ${select('lyricInk', '沉浸歌词颜色', {auto:'自动',white:'白色',black:'黑色'}, cfg.lyricInk)}
    </div>
    ${toggle('autoBrightness', '根据封面自动调整背景亮度')}
    ${preferenceRange('lyricBrightness', '背景亮度', 0, 100, 1)}
    ${toggle('ambientDimming', '暂停或持续静音时调暗背景')}
    <small class="lyricPolicy">音乐可视化和界面动效开启时生效。关闭此项后，光影仍会减速停住，背景保持原有亮度。</small>
    ${preferenceRange('ambientRichness', '色彩丰富度', 0, 200, 5)}
    <small class="lyricPolicy" id="richnessHelp">调高可突出封面中的不同颜色。</small>
    ${preferenceRange('ambientPulse', '呼吸幅度', 0, 200, 5)}
    <small class="lyricPolicy" id="pulseHelp">随节拍增强，缓慢回落。设为 0% 保持静态。</small>
    <small id="pulseStatus" role="status" hidden></small>`;
}

// A short grace period keeps switching preference tabs instant.
function stopAmbientPreview() {
  if (!visual.preview) return;
  cancelAnimationFrame(visual.previewFrame);
  visual.previewObserver?.disconnect();
  visual.previewObserver = null;
  if (lyricActivityLevel !== 'hidden') visual.preview.canvas.remove();
  later('previewRetire', () => {
    visual.preview.canvas.remove();
    visual.preview.dispose();
    visual.preview = null;
  }, 6000);
}
function previewAmbient(panel, restoring = false) {
  if (lyricActivityLevel === 'hidden') return;
  clearTimeout(timers.previewRetire);
  const holder = $('#ambientPreview', panel), caption = $('span', holder);
  const mask = $('#mask');
  const sample = new Uint8ClampedArray([
    74, 100, 192, 255, 204, 99, 69, 255, 122, 66, 136, 255, 62, 160, 166, 255,
  ]);
  try {
    visual.preview ??= new AmbientLight(document.createElement('canvas'));
  } catch {
    holder.hidden = true;
    return;
  }
  const light = visual.preview;
  cancelAnimationFrame(visual.previewFrame);
  holder.prepend(light.canvas);
  // The appearance controls can fill the whole viewport above the sample.
  // Don't keep drawing a second animated background while it is offscreen.
  let visible = restoring;
  visual.previewObserver?.disconnect();
  const observer = new IntersectionObserver(entries => {
    visible = entries.at(-1).isIntersecting;
  }, {root: panel});
  visual.previewObserver = observer;
  observer.observe(holder);
  let settled = false, last = 0, richness, strength, reduced, wasLive;
  function tick(now) {
    if (!panel.isConnected || panel.hidden || mask.hidden || light.canvas.parentNode !== holder) {
      stopAmbientPreview();
      return;
    }
    visual.previewFrame = requestAnimationFrame(tick);
    if (!visible || (last && !renderDue(now))) return;
    const pixels = Artwork.pixels || sample;
    const pulse = cfg.motion && cfg.spectrum ? cfg.ambientPulse / 100 : 0;
    const live = !!cfg.motion && !!cfg.spectrum && playRequested(state);
    const limited = reduceGraphics();
    if (pixels === light.samples && richness === cfg.ambientRichness && strength === pulse &&
        reduced === limited && wasLive === live &&
        ((settled && ambientAtRest(light, live, pulse)) || now - last < (limited ? 125 : 45))) return;
    if (!last || pixels !== light.samples) caption.textContent = Artwork.pixels ? '封面预览' : '示例配色';
    strength = pulse;
    reduced = limited;
    wasLive = live;
    richness = cfg.ambientRichness;
    settled = light.render(cfg.motion ? now / 1000 : 0, live ? state.spectrum : null,
      live ? state.peak : 0, pixels, !last, strength, richness / 100, reduced);
    syncAmbientShade(light.canvas, light.rest);
    last = now;
  }
  tick(performance.now());
}

function bindVisualPreferences(panel) {
  const brightness = $('#lyricBrightness', panel);
  const ranges = [$('#ambientPulse', panel), $('#ambientRichness', panel)];
  const status = $('#pulseStatus');
  const sync = () => {
    status.textContent = !cfg.spectrum ? '开启「音乐可视化」后，色彩丰富度和呼吸幅度会应用到沉浸背景。' :
      !cfg.motion ? '开启「界面动效」后，背景会随音乐变化。' : '';
    status.hidden = !status.textContent;
    for (const input of ranges) {
      input.value = cfg[input.name];
      displayLyricRange(input);
    }
  };
  $('#ambientPulse').setAttribute('aria-describedby', 'pulseHelp pulseStatus');
  $('#ambientRichness').setAttribute('aria-describedby', 'richnessHelp pulseStatus');
  brightness.oninput = () => {
    cfg.autoBrightness = false;
    cfg.lyricBrightness = brightness.valueAsNumber;
    brightness.form.elements.autoBrightness.checked = false;
    applyLyricTone();
  };
  for (const input of ranges) {
    input.oninput = () => {
      cfg[input.name] = input.valueAsNumber;
      displayLyricRange(input);
      canvasDirty = true;
      visual.settled = false;
    };
  }
  $('#resetPulse').onclick = () => {
    configure({ambientPulse: 125, ambientRichness: 100});
    visual.settled = false;
    sync();
  };
  panel.onchange = ({target: el}) => {
    if (el === brightness) return configure({autoBrightness: false, lyricBrightness: el.valueAsNumber});
    if (el.type === 'range') return configure({[el.name]: el.valueAsNumber});
    configure({[el.name]: el.type === 'checkbox' ? el.checked : el.value});
    if (el.name === 'coverAccent')
      el.form.elements.accent.previousElementSibling.textContent = accentLabel(el.checked);
    if (el.name === 'density') draw();
    if (el.name === 'font') fitTitle();
    if (el.name === 'spectrum') syncSpectrum();
    if (['motion', 'ambientDimming', 'spectrum'].includes(el.name)) {
      syncAmbientShade(lightCanvas, visual.light?.rest || 0);
      if (visual.preview) syncAmbientShade(visual.preview.canvas, visual.preview.rest);
    }
    if (el.name === 'spectrum' || el.name === 'motion') sync();
  };
  applyLyricTone();
  sync();
  return () => { sync(); previewAmbient(panel); };
}

function bindPreferenceTabs(initial, syncVisual) {
  const opener = document.activeElement;
  const form = $('#form');
  const tabs = $$('[data-pref-tab]');
  let resize;
  function activate(tab) {
    if (tab.getAttribute('aria-selected') === 'true') return;
    const animate = canMove() && tabs.some(t => t.getAttribute('aria-selected') === 'true');
    const height = animate && form.offsetHeight;
    resize?.cancel();
    for (const button of tabs) {
      const current = tab === button;
      button.setAttribute('aria-selected', current);
      button.tabIndex = current ? 0 : -1;
      document.getElementById(button.getAttribute('aria-controls')).hidden = !current;
    }
    if (tab.dataset.prefTab === 'visual') syncVisual();
    if (animate && height !== form.offsetHeight) {
      // Read the current height before retargeting so a rapid second click
      // can reverse an unfinished expansion without moving the tab strip.
      resize = form.animate([{height: height + 'px'}, {height: form.offsetHeight + 'px'}],
        {duration: 240, easing: 'cubic-bezier(.2,.75,.2,1)'});
    }
    tab.focus({preventScroll:true});
  }
  tabs.forEach((tab, i) => {
    tab.onclick = () => activate(tab);
    tab.onkeydown = e => {
      const to = {ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: tabs.length - 1}[e.key];
      if (to == null) return;
      e.preventDefault();
      activate(tabs[(to + tabs.length) % tabs.length]);
    };
  });
  // Both nodes are replaced when another dialog opens. A subsequent
  // dialog (e.g. the lyric picker) must not inherit this focus loop.
  $('.preferences .dialogHead').onkeydown = form.onkeydown = e => {
    if (e.key === 'Escape') {
      setTimeout(() => {
        if ($('#mask').hidden && opener?.isConnected) opener.focus({preventScroll:true});
      });
      return;
    }
    if (e.key !== 'Tab' || e.ctrlKey || e.altKey || e.metaKey) return;
    const controls = $$('.preferences :is(button, input, select, summary)').filter(el =>
      !el.disabled && el.tabIndex >= 0 && el.offsetParent && (el.type !== 'radio' || el.checked));
    const first = controls[0], last = controls.at(-1);
    if (e.target !== (e.shiftKey ? first : last)) return;
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  };
  activate(tabs.find(tab => tab.dataset.prefTab === initial));
}

function preferences(initial = 'general', popover = initial === 'lyrics' && view === 'immersive') {
  const sections = [
    ['general', '常规', 'settings', generalPreferences],
    ['playback', '播放', 'circle-play', playbackPreferences],
    ['visual', '外观设置', 'palette', visualPreferences],
    ['lyrics', '歌词设置', 'captions', lyricPreferences],
  ];
  const tabs = sections.map(([id, name, glyph]) =>
    `<button id="tab-${id}" type="button" role="tab" aria-controls="pref-${id}" data-pref-tab="${id}">${icon(glyph, 16)}${name}</button>`).join('');
  const panels = sections.map(([id, , , content]) =>
    `<section role="tabpanel" id="pref-${id}" aria-labelledby="tab-${id}" data-pref-panel="${id}" hidden>${content()}</section>`).join('');
  modal('偏好设置', `<div role="tablist" aria-label="设置分类">${tabs}</div>${panels}`, '', null,
    popover ? 'preferences lyricSettings fromLyrics' : 'preferences lyricSettings');
  bindLyricPreferences($('#pref-lyrics'));
  const syncVisual = bindVisualPreferences($('#pref-visual'));
  bindPreferenceTabs(initial, syncVisual);
  AlbumColors.refresh();
  if (state.mini) syncMini(state.mini);
  for (const input of $$('#form [data-fade]')) {
    input.oninput = () => {
      const ms = input.valueAsNumber;
      input.style.setProperty('--at', ms / 50 + '%');
      const text = ms ? (ms / 1000).toFixed(1) + ' 秒' : '关闭';
      input.nextElementSibling.value = text;
      input.setAttribute('aria-valuetext', text);
    };
    input.oninput();
  }
  $('#pref-playback').onchange = ({target: el}) => {
    configure({[el.name]: el.hasAttribute('data-fade') ? el.valueAsNumber : el.checked});
  };
  const cap = $('#pref-general [name="adaptiveFps"]');
  cap.disabled = !cfg.adaptiveGpu;
  $('#pref-general').onchange = ({target: el}) => {
    if (el === cap) return configure({adaptiveFps: Number(el.value)});
    if (el.name === 'adaptiveGpu') cap.disabled = !el.checked;
    if (el.dataset.mini === 'visible') return changeMini(el.checked ? 'show' : 'hide', el);
    if (el.name === 'artistPhotos') return configure({artistPhotos: el.checked}).then(refreshPortraits);
    configure({[el.name]: el.checked});
  };
}
const curves = {
  平直: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
  低频增强: [4, 3, 2, 1, 0, 0, 0, 0, 0, 0],
  人声清晰: [-2, -1, 0, 1, 2, 2, 3, 2, 0, -1],
  明亮: [0, 0, -1, -1, 0, 1, 2, 2, 3, 3],
};
async function equalizer() {
  const previous = $('#form');
  let { devices } = await api('devices');
  if (previous !== $('#form')) return;
  const presets = { ...curves, ...cfg.presets };
  const hz = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
  const band = (v, i) =>
    `<label class="band"><output></output>
      <input type="range" aria-label="${hz[i]} Hz" min="-12" max="12" step=".5" value="${v}" data-band="${i}">
      <small>${hz[i] >= 1000 ? hz[i] / 1000 + 'k' : hz[i]}</small>
    </label>`;
  const selected = Object.keys(presets).find(k => presets[k].join() === cfg.eq.join()) || '自定义';
  modal(
    '音频控制台',
    `<div class="deviceLine">
       <div class="inline"><strong>输出设备</strong><span id="mixRate"></span></div>
       <label>${icon('headphones', 18)}
         <select name="device" aria-label="输出设备" aria-describedby="mixRate"></select>
         ${icon('chevron-down', 16)}
       </label>
       <p id="deviceError" role="alert" hidden></p>
     </div>
     <section id="soundShaping">
       <div class="subhead">十段均衡器<span>Hz / dB</span><span class="spacer"></span>
         ${select('preset', '', Object.fromEntries([...Object.keys(presets), '自定义'].map(n => [n, n])), selected)}
         ${btn('saveEq', 'save', '保存为新预设') + btn('flat', 'rotate-ccw', '重置均衡器和前级增益')}
       </div>
       <div class="eqGrid">
         <div class="eqScale" aria-hidden="true"><span>+12</span><span>0</span><span>−12</span></div>
         ${cfg.eq.map(band).join('')}
       </div>
       <div class="eqTrim">
         <label class="gain">前级增益 <input name="preamp" type="range" aria-label="前级增益" min="-24" max="12" step=".5" value="${cfg.preamp}"><output></output></label>
         ${toggle('replaygain', '曲目增益 ReplayGain')}
       </div>
       <p id="headroom" hidden>部分频段的增益高于 0 dB，可调低前级增益以减少削波。</p>
     </section>`,
    '',
    null,
    'audioConsole',
  );
  const form = $('#form');
  const {device, preset, preamp} = form.elements;
  const bands = $$('[data-band]', form);
  preset.setAttribute('aria-label', '均衡器预设');
  const open = () => form.isConnected && !$('#mask').hidden;
  let selectedName = '', signature;
  function refreshOutput() {
    const key = JSON.stringify([cfg.device, devices]);
    if (key === signature && device.value === String(cfg.device)) return;
    signature = key;
    const system = devices.find(d => d.default) || devices[0];
    const selected = devices.find(d => d.id === cfg.device);
    // Only stable Windows endpoints fall back while disconnected. A legacy
    // PortAudio index may point at an unrelated device after re-enumeration.
    const output = selected || (cfg.device === -1 || typeof cfg.device === 'string' ? system : null);
    if (selected || cfg.device === -1) selectedName = selected?.name || '';
    const unavailable = cfg.device !== -1 && !selected;
    const options = [
      [-1, '跟随系统默认设备' + (system ? '  ·  ' + system.name : '')],
      ...devices.map(d => [d.id, d.name]),
    ];
    if (unavailable) {
      const missing = selectedName ? selectedName + '（已断开）' : '所选设备不可用';
      options.push([cfg.device, missing + (output ? '  ·  暂用 ' + output.name : ''), true]);
    }
    // Preserve live controls and existing option nodes across endpoint changes.
    const old = new Map([...device.options].map(o => [o.value, o]));
    for (const [id, name, disabled = false] of options) {
      const item = old.get(String(id));
      if (item) {
        if (item.textContent !== name) item.textContent = name;
        if (item.disabled !== disabled) item.disabled = disabled;
        old.delete(item.value);
      } else {
        const option = new Option(name, id);
        option.disabled = disabled;
        device.add(option);
      }
    }
    for (const item of old.values()) item.remove();
    if (device.value !== String(cfg.device)) device.value = cfg.device;
    device.title = device.selectedOptions[0].text + (unavailable ? '，重新连接后自动切回' : '');
    const mix = $('#mixRate', form);
    mix.dataset.output = output?.name || '';
    mix.dataset.rate = output?.sampleRate || '';
    updateAudioRoute();
  }
  async function pollDevices() {
    if (!open()) return;
    if (!device.disabled && !document.hidden && getActivityLevel() !== 'hidden') {
      const prior = cfg.device;
      // A transient failure should not clear the list or stop future refreshes.
      const result = await api('devices').catch(() => null);
      if (result && open() && !device.disabled && prior === cfg.device) {
        devices = result.devices;
        refreshOutput();
      }
    }
    if (open()) setTimeout(pollDevices, 1000);
  }
  const signed = n => n > 0 ? '+' + n : String(n).replace('-', '−');
  function paint() {
    bands.forEach((el, i) => {
      const v = cfg.eq[i];
      el.value = v;
      el.style.setProperty('--level', (12 - v) / 24 * 100 + '%');
      el.setAttribute('aria-valuetext', signed(v) + ' dB');
      el.previousElementSibling.textContent = signed(v);
    });
    preamp.value = cfg.preamp;
    preamp.style.setProperty('--at', (cfg.preamp + 24) / 36 * 100 + '%');
    preamp.nextElementSibling.textContent = signed(cfg.preamp) + ' dB';
    $('#headroom', form).hidden = Math.max(...cfg.eq) + cfg.preamp <= 0;
  }
  refreshOutput();
  setTimeout(pollDevices, 1000);
  paint();
  function applyCurve(name, reset = false) {
    clearTimeout(timers.eq);
    cfg.eq = [...presets[name]];
    if (reset) cfg.preamp = 0;
    preset.value = name;
    paint();
    if (canMove()) $('.eqGrid', form).animate([{opacity: .72}, {opacity: 1}], {duration: 200});
    return configure({eq:cfg.eq, preamp:cfg.preamp});
  }
  $('[data-act=flat]', form).onclick = () => applyCurve('平直', true);
  form.oninput = (e) => {
    const el = e.target;
    if (el.type !== 'range') return;
    if (el === preamp) cfg.preamp = +el.value;
    else {
      cfg.eq[+el.dataset.band] = +el.value;
      preset.value = '自定义';
    }
    paint();
    later('eq', () => configure({eq:cfg.eq, preamp:cfg.preamp}), 60);
  };
  form.onchange = async (e) => {
    const el = e.target;
    if (el === preset) {
      if (Object.hasOwn(presets, el.value)) await applyCurve(el.value);
    } else if (el === device) {
      // Native endpoint IDs are strings, legacy PortAudio indexes are numbers.
      const id = el.value === '-1' ? -1 : devices.find(d => String(d.id) === el.value)?.id;
      if (id == null) return refreshOutput();
      device.disabled = true;
      try {
        const saved = await api('config', {device:id});
        cfg.device = saved.device;
        await command('status');
      } catch {
        // The bridge reports the failure. Keep the actual selection visible.
        device.value = cfg.device;
      } finally {
        device.disabled = false;
        if (open()) refreshOutput();
      }
    } else if (el.name === 'replaygain') await configure({replaygain:el.checked});
  };
}
Object.assign(actions, {
  excludedFolders,
  excludeFolder: (el, t, i) => excludeFolder(window.groups[i].name),
  restoreFolder,
  audioInfo: (el, t) => audioInfo(t),
  lyricArtist: el => openGroup('artist', el.textContent),
  artistFilter,
  clearArtists: () => applyArtistScope(null),
  likedArtists: () => applyArtistScope(artistScope === 'liked' ? null : 'liked'),
  artistHeart: (el, t, i) => toggleArtistHeart(el, window.groups[i], +i),
  cancel: () => hide('#mask'),
  import: openImport,
  folder: () => scan('folder'),
  file: () => scan('file'),
  rescan: () => scan('refresh'),
  scenes: () => scan('scenes'),
  settings: () => preferences(),
  defaultPlayer: async el => {
    el.disabled = true;
    try {
      await api('defaultPlayer');
    } catch {
      // api() has already shown the Windows error.
    } finally {
      el.disabled = false;
    }
  },
  eq: equalizer,
  saveEq: () =>
    modal(
      '保存均衡器预设',
      field('name', '预设名称', '', 'text', 'autofocus maxlength="40" required'),
      '保存',
      async ({ name }) => {
        if (!name.trim() || name in curves || name === '自定义') {
          notify('请输入其他预设名称');
          return false;
        }
        await configure({ presets: { ...cfg.presets, [name.trim()]: cfg.eq.slice() } });
        equalizer();
      },
      'narrow',
    ),
  unindex: (el, t, k) =>
    ask('移除曲库目录', `仅移除 ${summary.folders[k]} 的索引和相关歌单条目，保留原文件。`, '移除', () =>
      remove({ folder: summary.folders[k] }),
    ),
  removeScenes: () => {
    hide('#mask');
    remove({ scenes: true });
  },
  heart: () => fav(track),
  fav: (el, t) => fav(t),
  more: (el, t) => trackMenu(t, null, el),
  trackMenu: (el) => trackMenu(track, null, el),
  queue: () => {
    if ($('#drawer').hidden) openQueue();
    else closeQueue();
    updateButtons();
  },
  jump: (el, t, k) => command('changeQueue', { action: 'jump', value: +k, version: queueView?.version }),
  dequeue: (el, t, k) => command('changeQueue', { action: 'remove', value: +k, version: queueView?.version }),
  locateQueue,
  clearQueue: () => {
    const version = queueView?.version;
    return ask('清空播放队列', '将停止当前播放，曲库和歌单不受影响。', '清空', async () => {
      await command('changeQueue', { action: 'clear', version });
      closeQueue();
      updateButtons();
    });
  },
  sleepMenu,
  sleep: (el, t, k) => {
    hide('#mask');
    control('sleep', +k);
    notify(+k ? k + ' 分钟后暂停播放' : '已取消定时');
  },
  create: () => playlistEditor(),
  editPlaylist: () => playlistEditor(summary.playlists.find((x) => x.id === page.playlist)),
  deletePlaylist: () =>
    ask('删除歌单', '只删除歌单，歌曲仍保留在曲库中。', '删除', async () => {
      await api('playlist', { action: 'delete', id: page.playlist });
      go('playlists');
    }),
  addAll: () => pickPlaylist(null),
  browseMore: (el) => {
    const items = [];
    if ($('.bar2 [data-act=filter]')) {
      items.push(['list-filter', '筛选音质', () => actions.filter(el), page.quality != null]);
      if (!$('.bar2 [data-act=addAll]').disabled) items.push(['list-plus', '将此列表加入歌单', actions.addAll]);
    }
    if ($('.bar2 .artistTools')) {
      items.push(['user-round', '艺术家筛选', actions.artistFilter, artistScope !== null],
        ['heart', '红心艺术家', actions.likedArtists, artistScope === 'liked']);
      if (artistScope !== null) items.push(['x', '清除艺术家筛选', actions.clearArtists]);
    }
    if ($('.bar2 [data-act=import]')) items.push(['plus', '导入音乐', actions.import]);
    if ($('.content [data-act=rescan]')) items.push(['refresh-cw', '重新扫描', actions.rescan]);
    pop(el, items);
  },
  filter: (el) =>
    pop(el, [
      [
        null,
        '全部音质',
        () => go(view, { ...page, scroll: 0, quality: null }, false),
        page.quality == null,
      ],
      ...['无损音频', '有损音频'].map((n, i) => [
        'audio-lines',
        n,
        () => go(view, { ...page, scroll: 0, quality: !i }, false),
        page.quality === !i,
      ]),
    ]),
  sort: (el) =>
    pop(
      el,
      [
        ['', '默认顺序'],
        ['title', '曲名'],
        ['artist', '艺术家'],
        ['album', '专辑'],
        ['format', '音质'],
        ['added', '添加时间'],
        ['lastPlayed', '最近播放'],
        ['plays', '播放次数'],
        ['rating', '评分'],
        ['sampleRate', '采样率'],
        ['duration', '时长'],
      ].map(([k, n]) => [
        page.desc ? 'arrow-down' : 'arrow-up',
        n,
        () =>
          go(
            view,
            {
              ...page,
              scroll: 0,
              sort: k,
              desc:
                k === page.sort
                  ? !page.desc
                  : ['added', 'lastPlayed', 'plays', 'rating', 'sampleRate'].includes(k),
            },
            false,
          ),
        k === (page.sort || ''),
      ]),
    ),
  immersive: () => {
    if (view === 'immersive') return back();
    if (!track) return notify('请先从曲库选择一首歌');
    go('immersive');
  },
  lyrics: () => actions.immersive(),
  spectrum: () => {
    configure({ spectrum: !cfg.spectrum });
    syncSpectrum();
  },
  lyricOptions,
  dismissTiming: () => {
    dismissTimingPrompt();
    $('#verses')?.focus({preventScroll:true});
  },
  reviewTiming: () => {
    if (!timingPrompt || !canEditLyrics()) return;
    dismissTimingPrompt();
    actions.editCues($('#listenTools [data-act="alignLyrics"]'));
  },
  retryTimingLyrics: () => {
    if (!timingPrompt || !lyrics.canSearchOnline) return;
    dismissTimingPrompt();
    showLyricMatches($('#listenTools [data-act="alignLyrics"]'));
  },
  changeLyricVersion: () => {
    if (!lyrics.offerVersions) return;
    delete lyrics.offerVersions;
    delete lyrics.activity;
    if (lyrics.candidates?.length)
      versionSearch = {id:track.id, seq:fetchSeq, status:'choices', candidates:lyrics.candidates};
    syncLyricActivity();
    showLyricMatches($('#listenTools [data-act="alignLyrics"]'));
  },
  searchLyrics: () => showLyricMatches(),
  chooseLyrics: (el, t, i) => lookupLyrics({choice: lyricSearchState().candidates[i].id}),
  lyricStyle: (el, t, style) => changeLyricStyle(style),
  loadLrc: () => changeLyricFile({select:true}),
  resetLrc: () => changeLyricFile({reset:true, offset:0}),
  useLocal: () => changeLyricFile({useLocal:true, offset:0}),
  line: async (el, t, k, event) => {
    if (!lyrics.synced || !lyrics.lines[k] || lyrics !== renderedLyrics || scrub) return;
    if (el.parentElement.classList.contains('calibrating')) {
      // Use the clicked line's original timestamp, regardless of the old offset.
      const position = event.detail && el.cuePosition != null ? el.cuePosition : currentTime();
      return setLyricOffset(lyrics.lines[k].start - position, true);
    }
    if (event.detail && el.cuePosition != null) return; // Esc during a held press
    releaseLyrics();
    await control('seek', Math.max(0, lyrics.lines[k].start - (lyrics.offset || 0)));
    if (view === 'immersive') followLine();
  },
  cancelCue: followLine,
  pickCue: () => {
    if (!track || !lyrics.synced) return;
    if (view !== 'immersive') go('immersive');
    else hide('#mask');
    startLyricCalibration();
  },
  translate: () => setTranslations(!cfg.translations),
  readingMenu: showReadingMenu,
  readingPack: openReadingPack,
  translationPacks: openTranslationPacks,
  loop,
});
