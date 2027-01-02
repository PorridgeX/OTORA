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
  syncRetranslateTools();
  const panel = $('#mask:not([hidden]) :is(.cueSettings,.cueSources)');
  if (!track || !panel || $('#cuePicker') || $('#readingRows')) return;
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
  syncReadingTools();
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
  return toggle(name, `<span><strong>${label}</strong><small>${pureLocked(name) ? pureHint : note}</small></span>`);
}
// Downloads outlive the dialog. Each language has its own timer and switch.
function lyricPack(language, size, detail, type = 'speech') {
  const translation = type === 'translation', gpu = type === 'gpu';
  let pack, pending = false;
  const name = translation ? (language === 'japanese' ? '日译中' : '英译中') : recognitionLanguages[language] + (gpu ? ' GPU 加速' : '歌声识别');
  const key = language + (translation ? 'Translation' : gpu ? 'Gpu' : '');
  const suffix = key[0].toUpperCase() + key.slice(1);
  const id = 'cue' + suffix, download = 'download' + suffix;
  const field = translation || gpu ? key : language + 'Timing', op = key + 'Pack';
  const supported = () => typeof cfg[field] === 'boolean';
  // The final verification can take a moment after all bytes arrive.
  const percent = () => Math.min(99, Math.round(clamp(pack?.progress || 0) * 100));
  const hint = () => pack?.busy && pack.source === 'github'
    ? `${detail}正从 GitHub 备用源下载。`
    : `${detail}下载约 ${size}。${pack?.error || ''}`;
  function setting(checking = false) {
    if (pureLocked(field)) return cueSwitch(field, name, pureHint);
    if (pack?.installed) return cueSwitch(field, name, pack.fallback ? '此次启动中 GPU 不可用，已自动改用 CPU。' : detail);
    const disabled = checking || pack?.busy || !pack;
    return `<div class="switch cuePack">
      <span><strong>${name}</strong><small id="${id}Info">${esc(hint())}</small></span>
      <button type="button" class="action line" data-act="${download}" aria-describedby="${id}Info"
        aria-label="${pack?.error ? '重试下载' : '下载'}${name}包"
        ${disabled ? 'disabled' : ''} ${pack?.busy ? `aria-busy="true" style="--progress:${percent()}%"` : ''}>
        ${pack?.busy ? `下载中 ${percent()}%` : icon('download', 15) + (pack?.error ? '重试' : '下载')}
      </button></div>`;
  }
  async function read(action = 'status') {
    if (!supported() || pending) return;
    pending = true;
    clearTimeout(timers[op]);
    const downloading = action === 'install' || pack?.busy;
    try {
      pack = await api(op, {action});
    } catch {
      pack = {error: translation ? '暂时无法读取翻译包，已保留原歌词。' : '暂时无法读取识别包，仍可使用基础对齐。'};
    } finally {
      pending = false;
    }
    const row = $('#mask:not([hidden]) #' + id);
    const meter = row?.querySelector('[aria-busy=true]');
    if (meter && pack?.busy) {
      const info = row.querySelector('small'), message = hint();
      if (info.textContent !== message) info.textContent = message;
      const value = percent() + '%';
      if (meter.style.getPropertyValue('--progress') !== value) {
        meter.style.setProperty('--progress', value);
        meter.textContent = '下载中 ' + value;
      }
    } else if (row && !(pack?.installed && row.querySelector('input'))) row.innerHTML = setting();
    if (field === 'japaneseTiming' && row) syncReadingTools();
    if (pack?.busy) later(op, () => read(), 650);
    else if (downloading && pack?.installed) {
      if (translation) return refreshLocalTranslations();
      // Japanese and English also install the runtime used by Mandarin.
      if (gpu && language !== 'mandarin' && !mandarinGpuPack.installed) mandarinGpuPack.read();
      if (field === 'japaneseTiming') readingPackInstalled();
      if (cfg[field] && !lyricPickerOpen() && !$('#mask:not([hidden]) .lyricEditor'))
        await refreshAutomaticLyrics();
    }
  }
  actions[download] = button => {
    button.disabled = true;
    return read('install');
  };
  return {
    row: () => supported() ? `<div id="${id}" class="cueRecognition" aria-live="polite">${setting(true)}</div>` : '',
    field, read,
    get installed() { return !!pack?.installed; },
  };
}
const recognitionPacks = [
  lyricPack('mandarin', '60 MiB', '按普通话发音估算每句、每个字的时间。'),
  lyricPack('japanese', '130 MiB', '对照人声逐行逐字对齐，并判断多音词的读法。关闭识别后仍可用词典显示平假名和罗马音。'),
  lyricPack('english', '139 MiB', '分离人声后对齐英文歌词，含中日歌曲中的英文句子。内含「伴奏跟唱」共用的人声分离模型，关闭英文识别不影响跟唱。'),
];
const mandarinGpuPack = lyricPack('mandarin', '24 MiB', '复用普通话歌声识别包，在显卡上对齐中文歌词。只需安装共享运行库。', 'gpu');
const gpuPacks = [
  mandarinGpuPack,
  lyricPack('japanese', '360 MiB', '配合日语歌声识别包，使用显卡对齐日语歌词。', 'gpu'),
  lyricPack('english', '360 MiB', '配合英语歌声识别包，使用显卡分离人声并对齐英文歌词。', 'gpu'),
];
const translationPacks = [
  lyricPack('japanese', '80 MiB', '把日语歌词翻译为中文。', 'translation'),
  lyricPack('english', '79 MiB', '把英语歌词翻译为中文。', 'translation'),
];
function translationSettings() {
  const packs = translationPacks.map(pack => pack.row()).join('');
  if (cfg.pureListening) return `<section id="cueTranslations"><h3>歌词翻译</h3>
    ${cueSwitch('deepseekTranslation', 'DeepSeek 翻译', pureHint)}${packs}</section>`;
  const online = typeof cfg.deepseekTranslation === 'boolean';
  if (!online && !packs) return '';
  const title = online ? '歌词翻译' : '离线翻译';
  return `<section id="cueTranslations" aria-label="${title}">
    <h3>${title}</h3>
    ${online ? `
      <p class="cuePackNote">优先显示歌曲自带的译文。DeepSeek 关闭或翻译失败时，改用已启用的离线包。</p>
      <div id="cueDeepseek">
        <div class="deepseekHead">
          <strong>DeepSeek</strong><small id="deepseekStatus" role="status"></small>
          <label class="switch"><input type="checkbox" id="deepseekEnabled" aria-label="启用 DeepSeek 翻译"><i></i></label>
        </div>
        <p class="cuePackNote" id="deepseekNotice">使用 DeepSeek V4.1 Flash，按 API 用量计费。发送歌名、歌手、专辑和待译歌词。音频留在本机，译文自动缓存。</p>
        ${cfg.deepseekEffort ? `
        <label class="field" for="deepseekEffort">翻译思考强度
          <select id="deepseekEffort" form="" aria-describedby="deepseekEffortHint">
            <option value="off">即时 · 不思考</option>
            <option value="low">低</option>
            <option value="high">高 · 推荐</option>
            <option value="max">最高</option>
          </select>
        </label>
        <p class="cuePackNote" id="deepseekEffortHint">强度越高，等待时间和费用可能越多。各档译文单独缓存。开启翻译后，当前歌曲缺少该档译文时会自动请求翻译。</p>` : ''}
        <p class="cuePackNote" id="deepseekHint">保存密钥后会开启译文显示，并自动补译当前歌曲中缺少译文的部分。</p>
        <div id="deepseekAdvice">
          <p class="cuePackNote" id="deepseekRetryNote">重译时还会向 DeepSeek 发送你的建议和已有的 AI 译文。失败时保留原译文。</p>
          <label class="field">重译范围<select id="deepseekLine" form=""></select></label>
          <label for="deepseekFeedback">翻译建议（选填）<span id="deepseekCount">0 / 500</span></label>
          <textarea id="deepseekFeedback" maxlength="500" rows="2" form="" autocomplete="off"
            aria-describedby="deepseekNotice deepseekRetryNote" placeholder="例如「这里的 home 指故乡」"></textarea>
        </div>
        <div class="deepseekActions">
          <div class="field"><input type="password" id="deepseekKey" form="" autocomplete="off"
            placeholder="DeepSeek API Key" aria-label="DeepSeek API Key" aria-describedby="deepseekNotice deepseekHint deepseekStatus"></div>
          <button type="button" class="action solid cut" data-deepseek="save">验证并启用</button>
          <button type="button" class="action solid cut" data-deepseek="retranslate">重新翻译</button>
          <button type="button" class="action solid cut" data-deepseek="send">发送并重译</button>
          <button type="button" class="action line" data-deepseek="replace">更换密钥</button>
          <button type="button" class="action" data-deepseek="remove">移除密钥</button>
          <button type="button" class="action line" data-deepseek="clear">确认移除</button>
          <button type="button" class="action" data-deepseek="cancel">取消</button>
        </div>
      </div>
      ${packs ? '<h3>离线翻译</h3>' : ''}` :
      '<p class="cuePackNote">在歌词设置中开启译文显示后，优先保留已有译文，只在本机补译缺少译文的歌词。</p>'}
    ${packs}
  </section>`;
}

function syncRetranslateTools() {
  const link = $('#pref-lyrics [data-act=retranslateLyrics]');
  if (link) link.hidden = !canRetranslateLyrics();
  $('#cueDeepseek')?.syncSong();
}
actions.retranslateLyrics = opener => {
  actions.alignLyrics(opener);
  const button = $('[data-deepseek=retranslate]');
  if (button && !button.hidden) button.click();
  $('#cueDeepseek')?.scrollIntoView({block:'start'});
};

// Keep the lock across dialog changes. Only the action name survives a close.
let deepseekPending = '';
function bindDeepseek() {
  const root = $('#cueDeepseek');
  if (!root) return;
  const key = $('#deepseekKey'), enabled = $('#deepseekEnabled'), status = $('#deepseekStatus');
  const effort = $('#deepseekEffort', root);
  const line = $('#deepseekLine'), feedback = $('#deepseekFeedback'), count = $('#deepseekCount');
  const button = name => $(`[data-deepseek="${name}"]`, root);
  let mode = '', target;
  function resetAdvice() {
    feedback.value = '';
    count.textContent = '0 / 500';
    line.replaceChildren(new Option('全部待译歌词', ''));
    line.title = '';
  }
  // A rematch can replace the score without closing the dialog. Check again
  // on submit so advice can only be sent for the version it was written for.
  root.syncSong = () => {
    const available = canRetranslateLyrics();
    if (mode === 'retranslate' && (!available || target.id !== track?.id ||
        target.key !== lyrics?.timingKey || target.context !== translationContext())) {
      mode = '';
      resetAdvice();
      root.refresh('歌曲或歌词已变更，请重新填写建议');
      return false;
    }
    button('retranslate').hidden = !!mode || !available;
    return true;
  };
  function activeControl() {
    if (mode === 'retranslate') return feedback;
    if (mode === 'remove') return button('cancel');
    return !deepseekKeySet || mode === 'replace' ? key : enabled;
  }
  function translationStatus() {
    if (!deepseekKeySet) return '未设置密钥';
    if (!cfg.deepseekTranslation) return '已停用，密钥已保留';
    if (cfg.translations && localRequest?.id === track?.id && localRequest?.key === lyrics.timingKey &&
        localRequest?.message) return localRequest.message;
    return '已启用';
  }
  root.syncProgress = () => {
    if (!mode && !deepseekPending && !status.classList.contains('invalid'))
      status.textContent = translationStatus();
  };
  root.refresh = (error = '', success = '') => {
    const busy = !!deepseekPending, editing = !deepseekKeySet || mode === 'replace';
    if (effort) {
      effort.value = cfg.deepseekEffort;
      effort.disabled = busy || !!mode;
    }
    root.setAttribute('aria-busy', String(busy));
    enabled.parentElement.hidden = !deepseekKeySet;
    enabled.checked = cfg.deepseekTranslation;
    enabled.disabled = busy || !!mode;
    key.parentElement.hidden = $('#deepseekHint').hidden = !editing;
    key.readOnly = feedback.readOnly = line.disabled = busy;
    $('#deepseekAdvice').hidden = button('send').hidden = mode !== 'retranslate';
    button('save').hidden = !editing;
    button('replace').hidden = button('remove').hidden = !deepseekKeySet || !!mode;
    button('retranslate').hidden = !!mode || !canRetranslateLyrics();
    button('clear').hidden = mode !== 'remove';
    button('cancel').hidden = !mode;
    for (const el of $$('button', root)) el.disabled = busy;
    const waiting = {save:'正在验证密钥…', send:'正在重新翻译…'};
    const prompt = {remove:'移除密钥并停用 DeepSeek？', replace:'验证通过后替换原密钥',
      retranslate:`重译《${track?.title || '当前歌曲'}》`};
    status.classList.toggle('invalid', !!error);
    status.classList.toggle('deepseekSong', mode === 'retranslate' && !error && !busy);
    status.textContent = error || success || (busy ? waiting[deepseekPending] || '正在更新…' : prompt[mode] || translationStatus());
  };
  async function submit(action) {
    if (deepseekPending || !root.isConnected || $('#mask').hidden) return;
    if (action === 'send' && (mode !== 'retranslate' || !root.syncSong())) return;
    if (action === 'save' && !key.value.trim()) {
      root.refresh('请输入 DeepSeek API Key');
      key.focus({preventScroll:true});
      return;
    }
    const focus = document.activeElement;
    deepseekPending = action;
    root.refresh();
    let error = '';
    try {
      const task = action === 'send' ? retranslateLyrics(feedback.value.trim(), line.value === '' ? undefined : +line.value) :
        updateDeepseek(action, action === 'save' ? key.value.trim() : undefined);
      key.value = '';
      const warning = await task;
      if (action === 'send' && warning) error = warning;
      resetAdvice();
      mode = '';
    } catch (err) {
      error = err?.message || (action === 'send' ? '重译失败，已保留原译文' : '无法更新 DeepSeek 翻译设置');
    } finally {
      deepseekPending = '';
      const current = $('#mask:not([hidden]) #cueDeepseek');
      if (action === 'send' && current !== root) current?.refresh();
      else current?.refresh(error, action === 'send' ? '已重新翻译' : '');
      if (current !== root) {
        const display = $('#pref-lyrics [name=translations]');
        if (display) display.checked = cfg.translations;
        syncRetranslateTools();
      }
      if (current === root && (document.activeElement === focus || document.activeElement === document.body)) {
        activeControl().focus({preventScroll:true});
      }
    }
  }
  root.onclick = event => {
    const action = event.target.dataset.deepseek;
    if (!action || deepseekPending) return;
    if (['save','clear','send'].includes(action)) return submit(action);
    const previous = mode;
    key.value = '';
    resetAdvice();
    mode = action === 'cancel' ? '' : action;
    if (mode === 'retranslate') {
      target = {id:track?.id, key:lyrics?.timingKey, context:translationContext()};
      for (const {index, text} of retranslationLines())
        line.add(new Option(`${index + 1} · ${text}`, String(index)));
    }
    root.refresh();
    (mode ? activeControl() : button(previous)).focus({preventScroll:true});
    if (mode === 'retranslate') root.scrollIntoView({block:'nearest'});
  };
  root.onchange = event => {
    event.stopPropagation();
    if (event.target === effort && !deepseekPending && effort.value !== cfg.deepseekEffort) {
      const value = effort.value;
      deepseekPending = 'effort';
      root.refresh();
      effort.value = value;
      updateDeepseekEffort(value).then(() => finish(), error => finish(error.message));
      function finish(error) {
        deepseekPending = '';
        $('#mask:not([hidden]) #cueDeepseek')?.refresh(error);
        if (root.isConnected && !$('#mask').hidden && document.activeElement === document.body)
          effort.focus({preventScroll:true});
      }
    }
    if (event.target === line) line.title = line.selectedOptions[0]?.textContent || '';
    if (event.target === enabled) submit(enabled.checked ? 'enable' : 'disable');
  };
  line.oninput = feedback.oninput = key.oninput = () => {
    count.textContent = feedback.value.length + ' / 500';
    if (status.classList.contains('invalid')) root.refresh();
  };
  key.onkeydown = event => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    if (!event.repeat) submit('save');
  };
  // The mask can be hidden in place, or its dialog replaced by the back button.
  const closed = new MutationObserver(() => {
    if (root.isConnected && !$('#mask').hidden) return;
    key.value = '';
    resetAdvice();
    closed.disconnect();
  });
  closed.observe($('#mask'), {attributes:true, attributeFilter:['hidden']});
  closed.observe($('#modal'), {childList:true});
  root.refresh();
}
actions.alignLyrics = opener => {
  dismissTimingPrompt();
  const prefs = opener?.closest?.('#pref-lyrics');
  if (prefs) opener = {scrollTop:prefs.scrollTop, fromLyrics:!!prefs.closest('.fromLyrics'), action:opener.dataset.act};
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
      ${cueLink('editReadings', 'captions', '校正日语读音', '按句修改平假名')}
      ${cueLink('cueSources', 'file-music', '歌词来源')}
    </section>` : '';
  const packs = recognitionPacks.map(pack => pack.row()).join('');
  const acceleration = gpuPacks.map(pack => pack.row()).join('');
  cuePage('歌词调整', `
    ${song}
    <section aria-label="全部歌曲">
      <h3>全部歌曲</h3>
      ${cueSwitch('onlineLyrics', '缺少歌词时自动联网匹配', '用曲名和艺术家查询网易云音乐、LRCLIB，含接下来 3 首')}
      ${cueSwitch('autoAlignLyrics', '自动逐行对齐', '让没有时间轴的歌词随歌滚动。开启歌声识别后也会检查已有时间轴。')}
      ${cueSwitch('audioWordTiming', '自动逐字对齐', '保留自带的逐字时间，补齐缺失部分。提前缓存接下来 3 首。')}
      ${cueSwitch('hideLyricCredits', '自动隐藏非演唱信息', '跟唱时略过署名、制作名单等内容')}
      ${typeof cfg.deepseekCredits === 'boolean' ? cueSwitch('deepseekCredits', 'DeepSeek 辅助识别署名',
        '中文歌也适用，无需显示译文。需在下方启用 DeepSeek。仅发送可疑行和歌曲信息，按用量计费，结果缓存在本机。') : ''}
    </section>
    ${packs ? `<section aria-label="离线歌声识别">
      <h3>离线歌声识别</h3>
      <p class="cuePackNote">没有时间轴的纯文本歌词也能自动逐行、逐字对齐。时间轴明显错位时会尝试重新匹配，保留手动校正。</p>
      <p class="cuePackNote">下载后默认启用，可单独关闭。播放器根据歌词原文选择语言，在本机对齐，不上传音频或歌词。</p>
      ${packs}
    </section>` : ''}
    ${acceleration ? `<section aria-label="GPU 加速">
      <h3>GPU 加速</h3>
      <p class="cuePackNote">开启对应语言的歌声识别后生效。三个语言共用 DirectML 运行库，首次下载约 24 MiB。显卡不可用时自动切回 CPU。</p>
      <p class="cuePackNote">仅影响新分析的歌曲，保留已有缓存和手动校正。个别字的时间可能与 CPU 结果略有不同。</p>
      ${acceleration}
    </section>` : ''}
    ${translationSettings()}`, 'cueSettings');
  const form = $('#form');
  form.opener = opener;
  form.onchange = event => changeLyricPreference(event.target);
  bindDeepseek();
  syncCreditSwitch();
  if (cfg.pureListening) lockListeningSettings(form);
  else for (const pack of [...recognitionPacks, ...gpuPacks, ...translationPacks]) pack.read();
  syncCueSettings();
  if (opener?.fromLyrics !== undefined) {
    cuePageBack('歌词设置', () => {
      preferences('lyrics', opener.fromLyrics);
      $('#pref-lyrics').scrollTop = opener.scrollTop;
      const previous = $$('#lyricTrack button').find(el => !el.hidden && el.dataset.act === opener.action);
      (previous || $('#lyricTrack button')).focus({preventScroll:true});
    });
  }
  ($('#cueBack') || $('#modal [data-act="cancel"]')).focus({preventScroll:true});
};

actions.editReadings = async button => {
  const {id, title} = track;
  const key = lyrics.timingKey, opener = $('#form').opener;
  const current = () => id === track?.id && key === lyrics.timingKey;
  button.disabled = true;
  await requestReadings(true);
  button.disabled = false;
  if (!button.isConnected || $('#mask').hidden || !current()) return;
  const data = currentReadings(), lines = lyrics.allLines || lyrics.lines;
  if (!data?.installed || !data.japanese || data.readings?.length !== lines.length)
    return notify('未能读取当前版本的日语读音，请重新打开歌词调整。');
  // Retain source line numbers even when credits or kana-only rows are hidden.
  const visible = new Set(lyrics.lines);
  const entries = lines.map((row, i) => ({row, i, groups:data.readings[i]?.ruby}))
    .filter(entry => visible.has(entry.row) && entry.groups?.length);
  if (!entries.length) return notify('当前歌词没有可校正的汉字读音。');
  const back = () => actions.alignLyrics(opener);
  cuePage('校正日语读音', `
    <div class="cueHeading"><strong>${esc(title)}</strong>
      <button type="button" class="action line" id="currentReading" ${lyrics.synced ? '' : 'hidden'}>
        ${icon('scan-line', 15)}定位当前句</button>
      <small>点开一句，用平假名修改读音。只对本曲的这版歌词生效，罗马音也会更新。</small>
    </div>
    <div id="readingRows">${entries.map(({row, i, groups}) => `
      <details name="readingLine" data-line="${i}">
        <summary><span class="cueNumber">${pad(i+1)}</span><strong lang="ja">${esc(row.text)}</strong>
          <small>${groups.some(g => g.manual) ? '手动' : ''}</small>${icon('chevron-down', 16)}</summary>
      </details>`).join('')}
    </div>
    <div class="formEnd">
      <small role="status" id="readingStatus"></small>
      <button type="button" class="action line" id="readingCancel">取消</button>
      <button type="submit" class="action solid cut" disabled>${icon('check', 17)}保存读音</button>
    </div>`, 'cueSources readingEditor', save);
  const form = $('#form'), status = $('#readingStatus'), submit = $('[type="submit"]', form);
  const rows = $$('#readingRows details'), edits = new Map();
  cuePageBack('歌词调整', back);
  $('#readingCancel').onclick = back;
  function locate() {
    const t = currentTime() + (lyrics.offset || 0);
    const index = lyrics.synced ? Math.max(0, entries.findLastIndex(({row}) => row.start <= t + .0005)) : 0;
    const row = rows[index];
    row.open = true;
    expand(row, entries[index]);
    $('summary', row).focus({preventScroll:true});
    row.scrollIntoView({block:'center', behavior:'instant'});
  }
  function expand(row, {i, row:source, groups}) {
    if (row.childElementCount > 1) return;
    const chars = Array.from(source.text);
    for (const {start, end, text, manual, detected} of groups) {
      const word = esc(chars.slice(start, end).join('')), label = manual ? '手动' : detected ? '听辨' : '词典';
      const item = document.createElement('div');
      item.className = 'readingPair';
      item.innerHTML = `<label class="field"><b lang="ja">${word}</b>
        <input type="text" lang="ja" spellcheck="false" autocomplete="off" maxlength="32" value="${esc(text)}"
          aria-label="第 ${i + 1} 句，${word} 的平假名" placeholder="恢复自动"></label>
        <small>${label}</small>
        <button type="button" class="ib" aria-label="还原 ${word}" title="还原 ${word}" ${manual ? '' : 'disabled'}>
          ${icon('rotate-ccw', 16)}</button>`;
      const field = $('input', item), reset = $('button', item);
      const update = () => {
        const value = field.value.trim().normalize('NFC');
        const changed = value !== text && (!!value || manual);
        const invalid = value && !/^[ぁ-ゖー]{1,32}$/u.test(value);
        if (changed) edits.set(field, {line:i, start, end, text:value});
        else edits.delete(field);
        reset.disabled = !value || (!changed && !manual);
        field.setAttribute('aria-invalid', String(!!invalid));
        $('small', item).textContent = changed ? (value ? '已改' : '还原') : label;
        $('summary small', row).textContent = $('.readingPair input[aria-invalid=true]', row) ? '请检查' :
          [...edits.values()].some(edit => edit.line === i) ? '已改' : groups.some(g => g.manual) ? '手动' : '';
        const error = $('input[aria-invalid=true]', form) ? '请用平假名或长音符 ー' :
          edits.size > 2000 ? '单次最多校正 2000 处' : '';
        status.textContent = error || (edits.size ? `已改 ${edits.size} 处` : '');
        submit.disabled = !!error || !edits.size;
      };
      field.oninput = e => { if (!e.isComposing) update(); };
      field.oncompositionend = update;
      field.onblur = () => { if (!manual && !field.value.trim()) field.value = text; };
      reset.onclick = () => { field.value = manual ? '' : text; update(); };
      row.append(item);
    }
  }
  rows.forEach((row, index) => {
    row.ontoggle = () => { if (row.open) expand(row, entries[index]); };
  });
  $('#currentReading').onclick = locate;
  locate();
  async function save() {
    if (submit.disabled) return false;
    if (!current()) {
      notify('歌词版本已更换，请重新打开校正。');
      return false;
    }
    submit.disabled = true;
    form.inert = true;
    try {
      const result = await api('saveJapaneseReadings', {id, key, edits:[...edits.values()]});
      if (!current()) return false;
      if (!result?.installed || !result.japanese || result.readings?.length !== lines.length) {
        notify('未保存读音，请检查歌词版本。');
        return false;
      }
      readingRequest = {id, key, revision:lyrics.readingRevision, voiceEnabled:cfg.japaneseTiming, result};
      refreshAnnotations();
      syncReadingTools();
      if (form.isConnected && !$('#mask').hidden) back();
    } catch {
      status.textContent = '未保存，请重试';
    } finally {
      submit.disabled = false;
      form.inert = false;
    }
    return false;
  }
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

// Keep interrupted edits in memory only. A deliberate cancel drops the draft,
// and the same score on another track must never inherit these timestamps.
const cueDrafts = new Map();
actions.editCues = origin => {
  if (!track || !canEditLyrics()) return;
  const {id, title} = track;
  const opener = origin?.closest('#listenTools') ? origin : $('#form')?.opener;
  const {timingKey: key, synced, sourceSynced, timedLocally: saved, offset = 0} = lyrics;
  const draftKey = JSON.stringify([id, key]);
  const draft = cueDrafts.get(draftKey);
  cueDrafts.delete(draftKey);
  const lines = lyrics.allLines || lyrics.lines, credits = creditSet(lyrics);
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
  // A review may finish during manual alignment. Update only the badges,
  // leaving typed times, focus, playback and undo history untouched.
  list.syncCredits = () => {
    if (!active()) return;
    const reviewed = creditSet(lyrics);
    rows.forEach((row, i) => {
      const isCredit = reviewed.has(i);
      if (isCredit === row.classList.contains('credit')) return;
      row.classList.toggle('credit', isCredit);
      if (isCredit) $('.cueText > span', row).insertAdjacentHTML('afterend',
        '<small class="creditTag">非演唱信息</small>');
      else $('.creditTag', row)?.remove();
    });
  };
  const get = name => $('[data-edit="' + name + '"]', form);
  const undo = draft?.undo.slice() || [], redo = draft?.redo.slice() || [];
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
    get('mark').disabled = busy;
    get('estimate').disabled = busy || !!cfg.pureListening;
    get('words').disabled = busy || !!cfg.pureListening || !!error || missing > 0;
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
  form.parkCues = () => {
    // Include a valid time that has been typed but has not yet lost focus.
    if (list.contains(document.activeElement) && document.activeElement.matches('input'))
      document.activeElement.blur();
    if (edited || redo.length) {
      cueDrafts.set(draftKey, {...snapshot(), undo, redo, linked:$('#cueLink', form).checked});
    }
  };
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
      const language = result.method === 'mixed' ? '多语言' : recognitionLanguages[result.method];
      const message = result.method === 'reference'
        ? '已匹配本机同步歌词' + (result.matched.includes(false) ? ' · 虚线处为推算时间' : '')
        : language ? `已按${language}歌声对齐 · 可试听并校正每句起点`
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
      // A switch can occur while the backend is saving. Don't resurrect a
      // completed edit or clear a newer draft for the same score.
      if (cueDrafts.get(draftKey)?.undo === undo) cueDrafts.delete(draftKey);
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
      if (form.isConnected && !mask.hidden) {
        form.parkCues();
        hide('#mask');
      }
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
    setTimeout(tick, cfg.pureListening ? 150 : 50);
  }
  if (draft) {
    ({times, matched, edited, preview, forceWords} = draft);
    follow = false;
    hint = '已恢复上次未保存的校正，试听确认后保存到本机';
    $('#cueLink', form).checked = draft.linked;
    select(draft.selected);
    render();
  } else if (synced || lyrics.timingWarning || cfg.pureListening) {
    select(Math.max(0, at(currentTime())));
    render();
  } else estimate();
  list.focus({preventScroll:true});
  tick();
};
