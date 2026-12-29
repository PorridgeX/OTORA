'use strict';

function cuePage(title, html, cls, submit = null) {
  const panel = $('#modal');
  const resizing = canMove() && !$('#mask').hidden && panel.matches('.cueSettings,.cueSources,.lyricEditor');
  const from = resizing && panel.offsetHeight;
  modal(title, html, '', submit, cls);
  const form = $('#form');
  if (from) queueMicrotask(() => {
    if (!form.isConnected || $('#mask').hidden) return;
    const height = form.offsetHeight;
    const start = height + from - panel.offsetHeight;
    if (start > 0 && start !== height)
      form.animate([{height:start + 'px'}, {height:height + 'px'}],
        {duration:230, easing:'cubic-bezier(.2,.75,.2,1)'});
  });
}
function cueLink(action, symbol, name, detail = '') {
  return `<button type="button" class="cueSetting" data-act="${action}">
    ${icon(symbol)}<strong>${name}</strong><small>${esc(detail)}</small>${icon('chevron-right', 16)}
  </button>`;
}
function cuePageBack(name, goBack, id = 'cueBack') {
  const head = $('#modal .dialogHead');
  $('.slashes', head).outerHTML = `<button type="button" id="${id}" class="ib" title="返回${name}" aria-label="返回${name}">
    ${icon('arrow-left', 19)}</button>`;
  $('#' + id).onclick = goBack;
}
function canEditLyrics() {
  return lyrics.timingKey && lyrics.lines?.length && !lyrics.rematching &&
    (lyrics.synced || !lyrics.analysisKey) && lyrics.status !== 'loading';
}

// Keep a stable settings page during reads, version comparisons and audio
// analysis. Only operations that need the missing timeline are unavailable.
function syncCueSettings() {
  const panel = $('#mask:not([hidden]) :is(.cueSettings,.cueSources)');
  if (!track || !panel || $('#cuePicker')) return;
  const loaded = !!lyrics.lines?.length;
  const ready = loaded && lyrics.synced && lyrics.status !== 'loading' && !lyrics.rematching;
  let message = lyrics.synced ? (lyrics.autoAligned ? '自动逐行对齐' : lyrics.timedLocally ? '已校正' :
    lyrics.lines.every(row => row.words?.length) ? '自带逐字时间' : '逐行同步') : '纯文本';
  if (!loaded || lyrics.status === 'loading') message = onlineHints[lyrics.status] || '未找到歌词，请选择歌词来源';
  else if (lyrics.cached === false) message = '歌词未能缓存，请检查磁盘空间后重新选择版本';
  else if (!lyrics.timingKey && !lyrics.analysisKey)
    message = trackDuration() ? '未读取到歌词版本信息，请从托盘退出 OTORA 后重新启动' : '未读取到时长，请刷新曲库';
  else if (lyrics.analysisKey) message = lyrics.synced ? '正在匹配逐字时间…' : '正在匹配句首…';
  else if (timingAdvice()) message = '歌词自动对齐未成功';
  else if (lyrics.synced && !lyrics.timedLocally && lyrics.lines.some(row => row.estimatedWords?.length))
    message = '已匹配逐字时间';
  if (panel.classList.contains('cueSources')) {
    $('#cueStatus').textContent = lyricSource();
    $('[data-act="searchLyrics"]', panel).disabled = !(lyrics.canSearchOnline ?? lyrics.canSearch);
    const local = $('[data-act="useLocal"],[data-act="resetLrc"]', panel);
    const useLocal = lyrics.preferOnline && !lyrics.canSearch;
    local.dataset.act = useLocal ? 'useLocal' : 'resetLrc';
    $('strong', local).textContent = useLocal ? '切回本地' : '本地匹配';
    $('small', local).textContent = useLocal ? '恢复之前的本地歌词' : '查找同名文件和内嵌歌词';
    return;
  }
  $('#cueStatus').textContent = lyrics.activity || message;
  $('[data-act="cueSources"] small', panel).textContent = lyrics.source || '关联文件或联网搜索';
  $('[data-act="editCues"]', panel).disabled = !canEditLyrics();
  $('[data-act="pickCue"]', panel).disabled = !ready;
  $('#cueSyncHint', panel).textContent = ready ? '听到句首时，点一下这句歌词' : '需要带时间轴的歌词';
  $('#offset').textContent = ready ? offsetText(lyrics.offset) : '—';
  for (const button of $$('#cueShift button', panel))
    button.disabled = !ready || (button.dataset.act === 'resetOffset' && !lyrics.offset);
}

function cueSongHeading() {
  return `<div class="cueHeading"><strong>${esc(track.title)}</strong><small id="cueStatus" role="status"></small></div>`;
}
function cueSwitch(name, label, note) {
  return toggle(name, `<span><strong>${label}</strong><small>${note}</small></span>`);
}
// The download belongs to the player, not a particular track or dialog.
const mandarinPack = (() => {
  let pack, pending = false;
  const name = '普通话歌声识别';
  const supported = () => typeof cfg.mandarinTiming === 'boolean';
  const percent = () => Math.floor(clamp(pack?.progress || 0) * 100);
  function setting() {
    const detail = '适用于普通话歌曲。没有时间轴的纯文本歌词也能自动逐行、逐字对齐。已有时间轴明显错位时，会尝试重新匹配。';
    const privacy = '对齐全程在本机离线完成，不上传音频或歌词。';
    if (pack?.installed)
      return cueSwitch('mandarinTiming', name, detail + '保留手动校正。' + privacy);
    const hint = detail + '首次需下载约 60 MiB 的识别包。' + privacy + (pack?.error || '');
    const disabled = pack?.busy || !pack;
    return `<div class="switch cuePack">
      <span><strong>${name}</strong><small id="cuePackInfo">${esc(hint)}</small></span>
      <button type="button" class="action line" data-act="downloadMandarin" aria-describedby="cuePackInfo"
        ${disabled ? 'disabled' : ''} ${pack?.busy ? `aria-busy="true" style="--progress:${percent()}%"` : ''}>
        ${pack?.busy ? `下载中 ${percent()}%` : icon('download', 15) + (pack?.error ? '重试' : '下载')}
      </button></div>`;
  }
  async function read(action = 'status') {
    if (!supported() || pending) return;
    pending = true;
    clearTimeout(timers.mandarinPack);
    const downloading = action === 'install' || pack?.busy;
    try {
      pack = await api('mandarinPack', {action});
    } catch {
      pack = {error: '暂时无法读取识别包，仍可使用基础对齐'};
    } finally {
      pending = false;
    }
    const row = $('#mask:not([hidden]) #cueMandarin');
    const meter = row?.querySelector('[aria-busy=true]');
    if (meter && pack?.busy) {
      const value = percent() + '%';
      if (meter.style.getPropertyValue('--progress') !== value) {
        meter.style.setProperty('--progress', value);
        meter.textContent = '下载中 ' + value;
      }
    } else if (row && !(pack?.installed && row.querySelector('input'))) row.innerHTML = setting();
    if (pack?.busy) later('mandarinPack', () => read(), 650);
    else if (downloading && pack?.installed && cfg.mandarinTiming && !lyricPickerOpen() &&
        !$('#mask:not([hidden]) .lyricEditor')) await refreshAutomaticLyrics();
  }
  return {
    row: () => supported() ? `<div id="cueMandarin" aria-live="polite">${setting()}</div>` : '',
    read,
  };
})();
actions.downloadMandarin = button => {
  button.disabled = true;
  return mandarinPack.read('install');
};
actions.alignLyrics = opener => {
  dismissTimingPrompt();
  const prefs = opener?.closest?.('#pref-lyrics');
  if (prefs) opener = {scrollTop:prefs.scrollTop, fromLyrics:!!prefs.closest('.fromLyrics')};
  const song = track ? `
    ${cueSongHeading()}
    <section aria-label="当前歌曲">
      <button type="button" class="cueSync solid cut" data-act="pickCue"
        aria-labelledby="cueSyncTitle" aria-describedby="cueSyncHint">
        ${icon('scan-line', 24)}
        <span><strong id="cueSyncTitle">点句同步整首</strong><small id="cueSyncHint"></small></span>
        ${icon('arrow-right', 20)}
      </button>
      <div class="cueSetting" id="cueShift">
        ${icon('clock')}<strong>整首偏移</strong>
        <div>${btn('earlier', 'minus', '延后 0.1 秒', '', 16)}
          <output id="offset"></output>${btn('later', 'plus', '提前 0.1 秒', '', 16)}</div>
        ${btn('resetOffset', 'rotate-ccw', '清除整首偏移', '', 16)}
      </div>
      ${cueLink('editCues', 'list-music', '逐句校正', '试听和编辑时间轴')}
      ${cueLink('cueSources', 'file-music', '歌词来源')}
    </section>` : '';
  cuePage('歌词调整', `
    ${song}
    <section aria-label="全部歌曲">
      <h3>全部歌曲</h3>
      ${cueSwitch('onlineLyrics', '缺少歌词时自动联网匹配', '用曲名和艺术家查询网易云音乐、LRCLIB，含接下来 3 首')}
      ${cueSwitch('autoAlignLyrics', '自动逐行对齐', '让没有时间轴的纯文本歌词随歌滚动。启用普通话识别后，也会检查已有时间轴。')}
      ${cueSwitch('audioWordTiming', '自动逐字对齐', '保留自带的逐字时间，按发音补齐缺失部分。提前为接下来 3 首歌对齐并缓存结果。')}
      ${mandarinPack.row()}
      ${cueSwitch('hideLyricCredits', '自动隐藏非演唱信息', '跟唱时略过署名、制作名单等内容')}
    </section>`, 'cueSettings');
  const form = $('#form');
  form.opener = opener;
  form.onchange = event => changeLyricPreference(event.target);
  mandarinPack.read();
  syncCueSettings();
  if (opener?.fromLyrics !== undefined) {
    cuePageBack('歌词设置', () => {
      preferences('lyrics', opener.fromLyrics);
      $('#pref-lyrics').scrollTop = opener.scrollTop;
      $('#lyricTrack button').focus({preventScroll:true});
    });
  }
  ($('#cueBack') || $('#modal [data-act="cancel"]')).focus({preventScroll:true});
};

actions.cueSources = () => {
  const opener = $('#form').opener;
  cuePage('歌词来源', `
    ${cueSongHeading()}
    <section aria-label="选择歌词来源">
      ${cueLink('searchLyrics', 'search', '联网搜索', '按曲名和艺术家选择版本')}
      ${cueLink('loadLrc', 'file-plus-2', '关联文件', '从电脑选择歌词文件')}
      ${cueLink('resetLrc', 'undo-2', '本地匹配')}
    </section>`, 'cueSources');
  $('#form').opener = opener;
  cuePageBack('歌词调整', () => actions.alignLyrics(opener));
  syncCueSettings();
  $('#cueBack').focus({preventScroll:true});
};
async function changeLyricFile(params) {
  const form = $('#mask:not([hidden]) .cueSources #form');
  const id = track?.id;
  if (!form) hide('#mask');
  await fetchLyrics(params);
  if (form?.isConnected && track?.id === id && !$('#mask').hidden) actions.alignLyrics(form.opener);
}
async function nudgeLyrics(amount) {
  if (!lyrics.synced) return;
  const saved = setLyricOffset(amount ? (lyrics.offset || 0) + amount : 0);
  syncCueSettings();
  await saved;
  syncCueSettings();
}
actions.earlier = () => nudgeLyrics(-.1);
actions.later = () => nudgeLyrics(.1);
actions.resetOffset = () => nudgeLyrics(0);

actions.editCues = origin => {
  if (!track || !canEditLyrics()) return;
  const {id, title} = track;
  const opener = origin?.closest('#listenTools') ? origin : $('#form')?.opener;
  const {timingKey: key, synced, sourceSynced, timedLocally: saved, offset = 0} = lyrics;
  const lines = lyrics.allLines || lyrics.lines, credits = new Set(lyrics.creditLines);
  const duration = trackDuration();
  const time = t => {
    if (t == null) return '';
    if (t < 0) return '−' + time(-t);
    const ms = Math.round(t * 1000);
    return pad(Math.floor(ms / 60000)) + ':' + pad(Math.floor(ms / 1000) % 60) + '.' + pad(ms % 1000, 3);
  };
  const button = (name, symbol, text, style = 'line') =>
    `<button type="button" class="action ${style}" data-edit="${name}">${symbol ? icon(symbol, 17) : ''}${text}</button>`;
  const tool = (name, symbol, text) =>
    `<button type="button" class="ib" data-edit="${name}" title="${text}" aria-label="${text}">${icon(symbol)}</button>`;
  cuePage('逐句校正', `
    <div class="cuePlayer">
      <button type="button" id="cuePlay" data-edit="play" class="solid cut"></button>
      <div class="cueSong"><strong>${esc(title)}</strong><time id="cueNow"></time><small> / ${clock(duration)}</small></div>
      <div class="cueSeek">
        <svg aria-hidden="true" viewBox="0 0 160 30" preserveAspectRatio="none"><path/></svg>
        <input aria-label="试听进度" type="range" min="0" max="${duration}" step="0.01">
      </div>
    </div>
    <div class="cueTools">
      <div class="inline" role="group" aria-label="调整方式">
        ${button('estimate', 'wand-sparkles', '自动逐行', '')}
        ${button('words', 'whole-word', '自动逐字', '')}
      </div>
    </div>
    <div class="cueInfo inline">
      <span role="status" id="cueStatus"></span><small id="cueCoverage"></small>
    </div>
    <div id="cueRows" tabindex="0" role="group" aria-label="逐句对齐，方向键选择歌词，空格播放或暂停，回车标记">
      ${lines.map((row, i) => `<div class="cueRow${credits.has(i) ? ' credit' : ''}" data-row="${i}">
        <span class="cueNumber">${pad(i+1)}</span>
        <input type="text" spellcheck="false" maxlength="12" placeholder="--:--.---" aria-label="第 ${i+1} 句起点">
        <button type="button" class="cueText" data-edit="select" tabindex="-1">
          <span>${esc(row.text)}</span>${credits.has(i) ? '<small class="creditTag">非演唱信息</small>' : ''}
          ${(row.translations || []).map(t => '<small>' + esc(t) + '</small>').join('')}
        </button>
        ${tool('listen', 'play', '试听第 ' + (i+1) + ' 句')}
      </div>`).join('')}
    </div>
    <div class="cueEdit inline">
      ${tool('undo', 'undo-2', '撤销 · Ctrl + Z') + tool('redo', 'redo-2', '重做 · Ctrl + Y')}
      <label title="移动本句时，后面的时间一起平移"><input type="checkbox" id="cueLink">联动后续</label>
      <span class="spacer"></span>
      <span id="cueSelected"></span>
      ${button('earlier', '', '−0.1 秒') + button('later', '', '+0.1 秒')}
      ${button('mark', 'scan-line', '标记并下一句', 'ink cut')}
    </div>
    <div class="formEnd">
      ${saved ? button('reset', 'rotate-ccw', sourceSynced ? '恢复原时间' : '恢复纯文本', '') : ''}
      <span id="cueHelp">空格 播放 / 暂停　·　↑ ↓ 选句　·　回车 标记</span>
      <span class="spacer"></span>
      ${button('cancel', '', '取消') + button('save', 'check', '保存调整', 'solid cut')}
    </div>`, 'lyricEditor');

  const form = $('#form'), mask = $('#mask'), list = $('#cueRows'), status = $('#cueStatus');
  form.opener = opener;
  cuePageBack('歌词调整', () => actions.alignLyrics(opener));
  const current = () => track?.id === id && lyrics.timingKey === key;
  const active = () => form.isConnected && !mask.hidden && current();
  const rows = [...list.children], seek = $('.cueSeek input', form);
  const get = name => $('[data-edit="' + name + '"]', form);
  const undo = [], redo = [];
  const originalTimes = lines.map(line => synced ? +(line.start - offset).toFixed(3) : null);
  let times = originalTimes;
  let edited = false, forceWords = !!lyrics.forceWords;
  const originalPreview = rows => ({words:rows.map(row => row.words?.length ? row.words : row.estimatedWords || []), offset});
  let preview = originalPreview(lines);
  let observed = lines;
  let selected = 0, playing = -1, dragging = false, busy = false;
  let follow = true;
  const advice = timingAdvice();
  let hint = synced && (times[0] < 0 || times.at(-1) >= duration) ? '音频范围外的原有时间会保留，可正常校正其他句子' :
    advice ? advice :
    lyrics.autoAligned ? '自动对齐已生效，可试听并校正每句起点' :
    saved ? '使用本机校正时间，可继续逐行微调' :
    lines.every(row => row.words?.length) ? '歌词已自带逐字时间，调整句首时会同步移动' :
    '点击时间可逐行校正，自动逐字会沿用当前句首';
  let matched = null;
  const request = (action, extra) => api('lyricTiming', {id, key, action, ...extra});
  function select(index, scroll = true) {
    rows[selected].classList.remove('selected');
    selected = clamp(index, 0, rows.length - 1);
    const row = rows[selected];
    row.classList.add('selected');
    $('#cueSelected').textContent = '第 ' + (selected + 1) + ' 句';
    get('earlier').disabled = get('later').disabled = busy || times[selected] == null;
    if (scroll) row.scrollIntoView({block:'nearest', behavior:canMove() ? 'smooth' : 'instant'});
  }
  function render() {
    let error = '', missing = 0, previous = -Infinity;
    rows.forEach((row, i) => {
      const t = times[i], field = $('input', row);
      const outside = t != null && (t < 0 || t >= duration);
      const invalid = t != null && ((outside && t !== originalTimes[i]) || t <= previous);
      if (invalid && !error) error = '第 ' + (i+1) + ' 句' +
        (t < 0 || t >= duration ? '超出歌曲范围' : '需要晚于上一句');
      if (t == null) missing++;
      else previous = t;
      if (document.activeElement !== field) field.value = time(t);
      field.disabled = busy;
      field.setAttribute('aria-invalid', String(invalid));
      $('[data-edit="listen"]', row).disabled = outside || invalid || t == null;
      row.classList.toggle('inferred', matched?.[i] === false);
      field.title = outside ? '超出音频范围，无法试听' :
        matched?.[i] === false ? '根据相邻歌词推算，请试听确认' : '输入分:秒.毫秒或秒数';
    });
    get('mark').disabled = get('estimate').disabled = busy;
    get('words').disabled = busy || !!error || missing > 0;
    get('words').title = error || (missing ? '请先标记全部句首' : '保留原生逐字时间，按当前句首补齐其余歌词');
    const count = preview.words.filter(items => items?.length).length;
    $('#cueCoverage').textContent = count ? '逐字 ' + count + ' / ' + rows.length + ' 句' : rows.length + ' 句';
    get('undo').disabled = busy || !undo.length;
    get('redo').disabled = busy || !redo.length;
    get('save').disabled = busy || !!error || missing > 0 || (sourceSynced && !edited);
    if (saved) get('reset').disabled = busy;
    status.classList.toggle('invalid', !!error);
    status.textContent = busy ? hint : error || (missing && undo.length ? '还有 ' + missing + ' 句待标记' : hint);
    select(selected, false);
  }
  function snapshot() {
    return {times, selected, hint, matched, preview, edited, forceWords};
  }
  function change(next, index, message, matches, options = {}) {
    undo.push(snapshot());
    if (undo.length > 60) undo.shift();
    redo.length = 0;
    // A changed boundary affects the phrase on each side. Never preview
    // syllables from a previous edit against the new timing.
    preview = options.preview || {offset:preview.offset, words:preview.words.map((words, i) =>
      next[i] === times[i] && next[i+1] === times[i+1] ? words : [])};
    edited = true;
    forceWords = options.forceWords ?? forceWords;
    times = next;
    matched = matches;
    hint = message;
    select(index);
    render();
  }
  function restore(from, to) {
    if (!from.length) return;
    follow = false;
    to.push(snapshot());
    const item = from.pop();
    ({times, matched, hint, edited, preview, forceWords} = item);
    select(item.selected);
    render();
  }
  function setTime(value, advance = false) {
    follow = false;
    const next = times.slice();
    next[selected] = value == null ? null : +value.toFixed(3);
    if ($('#cueLink').checked && value != null && times[selected] != null) {
      const delta = next[selected] - times[selected];
      for (let i = selected + 1; i < next.length; i++) {
        if (next[i] != null) next[i] = +(next[i] + delta).toFixed(3);
      }
    }
    const matches = matched?.slice();
    if (matches) matches[selected] = true;
    change(next, selected + Number(advance), '已调整 · 试听确认后保存到本机', matches);
  }
  function at(t) {
    return times.findLastIndex(start => start != null && start <= t);
  }
  async function estimateWords() {
    busy = true;
    const previousHint = hint;
    hint = '正在按当前句首匹配逐字时间…';
    render();
    try {
      const {words} = await request('words', {starts:times});
      if (!active()) return;
      if (!words?.some(row => row.length)) {
        hint = '未找到可靠的逐字时间，已保留逐行同步';
        return;
      }
      hint = previousHint;
      change(times, selected, '逐字预览已就绪，播放试听后保存到这首歌', matched,
        {preview:{words, offset:0}, forceWords:true});
    } catch {
      hint = '未能匹配逐字时间，已保留当前校正';
    } finally {
      busy = false;
      if (active()) render();
    }
  }
  async function estimate() {
    busy = true;
    const previousHint = hint;
    hint = '正在本机分析乐句和停顿…';
    render();
    try {
      const result = await request('estimate');
      if (!active()) return;
      if (result.method === 'manual') {
        hint = result.reason;
        return;
      }
      const message = result.method === 'reference'
        ? '已匹配本机同步歌词' + (result.matched.includes(false) ? ' · 虚线处为推算时间' : '')
        : result.method === 'mandarin' ? '已按普通话歌声对齐 · 可试听并校正每句起点'
        : '根据音频估算 · 请试听并校正每句起点';
      if (times.some(t => t != null)) {
        hint = previousHint;
        change(result.starts, selected, message, result.matched);
      } else {
        times = result.starts;
        matched = result.matched;
        hint = message;
        select(Math.max(0, at(currentTime())));
      }
    } catch {
      if (current()) await fetchLyrics();
      hint = '未能自动对齐，可跟随播放逐句标记';
    } finally {
      busy = false;
      if (active()) render();
    }
  }
  async function commit(reset) {
    if (reset && !window.confirm(sourceSynced ? '清除这版歌词的本机校正和偏移，恢复原来的逐行、逐字时间？' :
      '清除这版歌词的对齐时间，恢复纯文本并停止自动对齐？之后可以重新估算并保存。')) return;
    busy = true;
    hint = reset ? '正在恢复原歌词…' : '正在保存…';
    render();
    try {
      await request(reset ? 'reset' : 'save', reset ? {} : {starts:times, forceWords});
      if (!current()) return;
      if (active()) hide('#mask');
      await fetchLyrics();
      if (current()) notify(reset ? '已恢复原歌词' : '已保存到本机，原歌词未改动');
    } catch {
      // A changed sidecar or cache invalidates the editor's version key.
      // Refresh it without discarding unsaved edits on transient failures.
      if (current()) await fetchLyrics();
      hint = '保存失败，请重试';
      busy = false;
      if (active()) render();
    }
  }

  const handle = {
    words:estimateWords,
    estimate, save: () => commit(false), reset: () => commit(true),
    undo: () => restore(undo, redo), redo: () => restore(redo, undo),
    mark: () => setTime(currentTime(), true),
    earlier: () => setTime(Math.max(0, times[selected] - .1)),
    later: () => setTime(times[selected] + .1),
    play: () => control('toggle'),
    cancel: () => actions.alignLyrics(opener),
    select: () => list.focus({preventScroll:true}),
    async listen() {
      follow = true;
      await control('seek', times[selected]);
      if (active() && !playRequested(state)) await control('play');
    },
  };
  form.onclick = event => {
    if (!active()) return;
    const row = event.target.closest('.cueRow');
    if (row) select(+row.dataset.row, false);
    const button = event.target.closest('[data-edit]');
    if (button && !button.disabled && active()) {
      handle[button.dataset.edit]();
      if (event.detail && active()) list.focus({preventScroll:true});
    }
  };
  list.onwheel = list.ontouchmove = () => { follow = false; };
  list.onfocusin = event => {
    const row = event.target.closest('.cueRow');
    if (row) {
      follow = false;
      select(+row.dataset.row, false);
    }
    if (event.target.matches('input')) event.target.select();
  };
  list.onchange = event => {
    const input = event.target, i = +input.parentElement.dataset.row;
    const value = input.value.trim();
    const parts = /^(?:(\d+):([0-5]?\d(?:\.\d{1,3})?)|(\d+(?:\.\d{1,3})?))$/.exec(value);
    if (value && !parts) {
      input.value = time(times[i]);
      notify('请输入分:秒.毫秒或秒数，例如 01:23.450');
      return;
    }
    select(i, false);
    const seconds = parts && (parts[3] != null ? +parts[3] : 60 * parts[1] + +parts[2]);
    setTime(seconds);
  };
  seek.oninput = () => { dragging = true; seek.style.setProperty('--at', seek.valueAsNumber / duration * 100 + '%'); };
  seek.onchange = async () => {
    try {
      follow = true;
      if (active()) await control('seek', seek.valueAsNumber);
    } finally {
      dragging = false;
      if (active()) select(Math.max(0, at(currentTime())));
    }
  };
  seek.onpointercancel = () => { dragging = false; };
  $('.lyricEditor .dialogHead').onkeydown = form.onkeydown = event => {
    if (event.isComposing || !active()) return;
    if (event.key === 'Tab') {
      const nodes = $$('#modal :is(input,button,[tabindex])').filter(n => !n.disabled && n.tabIndex >= 0 && n.offsetParent);
      if (event.target !== (event.shiftKey ? nodes[0] : nodes.at(-1))) return;
      event.preventDefault();
      (event.shiftKey ? nodes.at(-1) : nodes[0]).focus();
      return;
    }
    if (event.target.matches('input[type=text]')) {
      if (event.key === 'Enter') {
        event.preventDefault();
        list.focus({preventScroll:true});
      }
      return;
    }
    if (event.target === seek) return;
    if (event.ctrlKey && ['z','y'].includes(event.key.toLowerCase())) {
      event.preventDefault();
      get(event.key.toLowerCase() === 'y' || event.shiftKey ? 'redo' : 'undo').click();
    } else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault();
      follow = false;
      list.focus({preventScroll:true});
      select(selected + (event.key === 'ArrowDown' ? 1 : -1));
    } else if (event.target === list && (event.code === 'Space' || event.key === 'Enter')) {
      event.preventDefault();
      if (!event.repeat) get(event.code === 'Space' ? 'play' : 'mark').click();
    }
  };

  // Draw the existing cached waveform once. Only the playhead and the
  // playing-row indicator need updating while the editor is open.
  let wave, requested, visibleWords, cells = [];
  const toggle = get('play'), now = $('#cueNow');
  function tick() {
    if (!active()) {
      if (form.isConnected && !mask.hidden) hide('#mask');
      if (mask.hidden && opener?.isConnected && !browsingLyrics) opener.focus({preventScroll:true});
      if (mask.hidden && !busy && current()) scheduleLyricRematch();
      return;
    }
    const updated = lyrics.allLines || lyrics.lines;
    if (observed !== updated && !edited && !busy) {
      // Word analysis may finish while the editor has a focused time field.
      observed = updated;
      preview = originalPreview(updated);
      render();
    }
    if (wave !== samples) {
      wave = samples;
      let path = '';
      for (let i = 0; i < 160; i++) {
        const amp = Math.max(1, Math.round((wave[Math.floor(i * wave.length / 160)] || 0) * 14));
        path += 'M' + (i+.5) + ' ' + (15-amp) + 'v' + amp*2;
      }
      $('.cueSeek path', form).setAttribute('d', path);
    }
    if (requested !== playRequested(state)) {
      requested = playRequested(state);
      toggle.innerHTML = icon(requested ? 'pause' : 'play', 18, true);
      toggle.setAttribute('aria-label', requested ? '暂停' : '播放');
    }
    const t = dragging ? seek.valueAsNumber : currentTime();
    const stamp = time(t).slice(0, -1);
    if (now.textContent !== stamp) now.textContent = stamp;
    if (!dragging) {
      seek.value = t;
      seek.style.setProperty('--at', t / duration * 100 + '%');
    }
    const index = at(t);
    if (playing !== index) {
      if (playing >= 0) {
        rows[playing].classList.remove('sounding');
        if (cells.length) $('.cueText > span', rows[playing]).textContent = lines[playing].text;
      }
      visibleWords = null;
      cells = [];
      playing = index;
      rows[index]?.classList.add('sounding');
      if (follow && !dragging && playing >= 0) select(playing);
    }
    const items = preview.words[index];
    if (index >= 0 && visibleWords !== items) {
      const text = $('.cueText > span', rows[index]);
      visibleWords = items;
      text.innerHTML = items?.length ?
        items.map((w, k) => lyricWordMarkup(w, k === items.length - 1, true)).join('') : esc(lines[index].text);
      cells = [...text.children];
    }
    cells.forEach((cell, i) => {
      const word = items[i], p = clamp((t + preview.offset - word.start) / (word.end - word.start || .001));
      if (cell.progress === p) return;
      cell.progress = p;
      cell.style.setProperty('--fill', p * 100 + '%');
    });
    setTimeout(tick, 50);
  }
  if (synced || lyrics.timingWarning) {
    select(Math.max(0, at(currentTime())));
    render();
  } else estimate();
  list.focus({preventScroll:true});
  tick();
};
