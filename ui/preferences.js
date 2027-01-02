'use strict';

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
  if (name === 'autoAlignLyrics' || name === 'audioWordTiming' || [...recognitionPacks, ...gpuPacks].some(p => p.field === name)) {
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
    const defaultWeight = !lyrics.synced ? 600 : cfg.lyricStyle === 'classic' ? 790 : 740;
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
    if (reflow) {
      restore?.();
      reflowLyrics();
    }
  };
  populate();
  appearance.oninput = ({target}) => {
    displayLyricRange(target);
    preview({[target.name]: target.valueAsNumber});
  };
  $('#resetAppearance').onclick = () => {
    for (const name of Object.keys(defaults)) if (pureLocked(name)) delete defaults[name];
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

function fadeSettings() {
  if (cfg.fadeInMs == null || cfg.fadeOutMs == null) return '';
  const slider = (key, title) => `<label class="lyricRange">${title}
    <input type="range" name="${key}" min="0" max="5000" step="100" value="${cfg[key]}" data-fade>
    <output></output></label>`;
  return `<div class="subhead">音乐淡入淡出</div>
    ${slider('fadeInMs', '淡入') + slider('fadeOutMs', '淡出')}
    <small class="lyricPolicy">暂停时淡出，继续播放时淡入。设为 0 可关闭对应效果。普通自动切歌沿用这两个时长，手动切歌时淡出最多 0.15 秒。</small>`;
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
  return `<div class="subhead">播放模式</div>
  ${toggle('pureListening', '纯净听歌模式')}
  <small class="lyricPolicy">停用动效、频谱、自动搜词、对齐和翻译。已有时间轴的歌词仍逐行显示，关闭后恢复原设置。</small>
  <div class="subhead">窗口行为</div>
  ${toggle('tray', '点击关闭时收起到系统托盘')}
  ${miniSettings()}
  <div class="subhead">性能</div>
  ${toggle('adaptiveGpu', '高负载时限制帧率')}
  <div class="lyricInkChoice">
    ${select('adaptiveFps', '高负载时帧率上限', {30:'30 FPS',45:'45 FPS',60:'60 FPS'}, cfg.adaptiveFps)}
  </div>
  <small class="lyricPolicy">游戏等应用持续占用 GPU 时生效，播放器在前台或副屏也适用。负载回落后自动恢复。</small>
  ${toggle('deferAnalysis', '高负载时暂停自动分析')}
  <small class="lyricPolicy">暂缓歌词匹配、CPU 和 GPU 对齐、离线翻译、波形与节拍分析，以及接下来几首歌的预处理。已有歌词和缓存照常使用。</small>
  ${toggle('pauseVisuals', '高负载时暂停动态背景和频谱')}
  <small class="lyricPolicy">保留封面和静态背景，歌词与播放进度继续同步。</small>
  <small class="lyricPolicy" id="gpuPolicy" role="status" hidden></small>
  <div class="subhead">文件关联<span class="spacer"></span>${label('defaultPlayer', 'file-audio', '设为默认播放器')}</div>
  <small class="lyricPolicy">在 Windows「默认应用」中选择用 OTORA 打开 MP3、FLAC、WAV 等格式。双击歌曲即可插播，播完接回原队列。</small>
  <div class="subhead">音乐库<span class="spacer"></span>${label('import', 'folder', '曲库管理')}</div>
  ${artistPortraitsAvailable ? toggle('artistPhotos', '自动获取艺术家图片') +
    '<small class="lyricPolicy">浏览时仅用艺术家名称查询 QQ 音乐和网易云音乐。关闭后仍可显示本机缓存。</small>' : ''}
  <div class="subhead">数据备份与迁移<span class="spacer"></span>${label('backup', 'hard-drive', '管理数据')}</div>
  <small class="lyricPolicy">备份或恢复个人数据，也可以重新指定移动后的音乐目录。全程离线，无需登录。</small>
  <details><summary>${icon('keyboard', 17)}快捷键</summary>
    <p>空格 播放或暂停　 ← / → 快进退 5 秒　 Ctrl + ← / → 切歌<br>Ctrl + K 搜索　Ctrl + O 导入　L / F 展开或收起歌词　Q 队列<br>A 选段循环　M 静音　F11 切换全屏　Esc 退出全屏或返回</p>
  </details>
  <div class="subhead">实验室</div>
  ${toggle('labLiquid', '液态玻璃')}
  <small class="lyricPolicy">开发中 · GPU 占用较高。用高清曲绘、折射与动态高光呈现歌词。</small>
  ${toggle('labPulse', 'PULSE 脉冲')}
  <small class="lyricPolicy">开发中 · CPU 和 GPU 占用较高。离线分析鼓点，驱动实时光影。可在「外观设置」单独调节底鼓与军鼓。</small>
  <small class="version">OTORA　/　0.8.0　 ·　 音乐播放器</small>`;
}

function playbackPreferences() {
  return `<div class="subhead">播放行为</div>
    ${toggle('resume', '启动时恢复上次进度')}
    ${toggle('smartMix', '智能无缝混音')}
    <small class="lyricPolicy">自动连播本地歌曲时，离线分析节拍、响度和人声，选择合适的时机交叉淡入淡出。手动切歌或不适合混音时按普通方式切换。</small>
    ${fadeSettings()}
    <div class="subhead">播放工具</div>
    <div class="inline">${label('eq', 'sliders-vertical', '音频控制台') + label('sleepMenu', 'timer', '睡眠定时')}</div>`;
}

function liquidPreferences() {
  const sliders = Object.entries(LiquidGlass.controls).map(([key, [label, min, max]]) =>
    preferenceRange('liquid' + key[0].toUpperCase() + key.slice(1), label, min, max, 5)).join('');
  return `<section id="liquidSettings" aria-label="液态玻璃">
    <div class="subhead">液态玻璃<span class="spacer"></span>
      <button type="button" id="resetLiquid">${icon('rotate-ccw',14)}恢复默认</button>
    </div>
    <small class="lyricPolicy">${cfg.pureListening ? pureHint :
      '仅影响液态玻璃歌词。调低曲绘占比，背景会渐渐过渡到封面配色。'}</small>
    <div class="previewStrip" aria-hidden="true" ${cfg.pureListening ? 'hidden' : ''}>
      <div id="liquidPreview"><canvas></canvas><span>${icon('skip-back',13,true)}${icon('play',15,true)}${icon('skip-forward',13,true)}</span></div>
    </div>
    <small id="liquidFallback" class="lyricPolicy" hidden>未能启用 WebGL 2，当前显示静态曲绘。折射和高光设置已保留。</small>
    ${sliders}
    <small class="lyricPolicy" id="liquidHelp"></small>
    <label class="switch">歌曲信息随控件隐藏
      <input type="checkbox" id="liquidHideTrackInfo" name="liquidHideTrackInfo" aria-describedby="liquidTrackHelp"><i></i>
    </label>
    <small class="lyricPolicy" id="liquidTrackHelp"></small>
  </section>`;
}

function bindLiquidPreferences(panel) {
  const group = $('#liquidSettings', panel);
  if (!group) return;
  const ranges = $$('input[type="range"]', group);
  const hideInfo = $('#liquidHideTrackInfo', group);
  const syncTrackInfo = enabled => {
    hideInfo.checked = !!LiquidGlass.tuning.hideTrackInfo;
    hideInfo.disabled = cfg.pureListening || !enabled;
    $('#liquidTrackHelp', group).textContent = cfg.pureListening ? pureHint : enabled ?
      '3 秒无操作后，歌曲信息随播放栏一起隐藏。移动鼠标即可重新显示。' :
      '请先在「歌词设置」中开启「自动隐藏歌词控件」。';
  };
  hideInfo.form.elements.autoHideLyrics.onchange = e => syncTrackInfo(e.target.checked);
  const sync = () => {
    syncTrackInfo(cfg.autoHideLyrics);
    for (const el of ranges) {
      const key = el.name.slice('liquid'.length).toLowerCase();
      el.value = LiquidGlass.tuning[key];
      displayLyricRange(el);
    }
    $('#liquidHelp', group).textContent = !cfg.motion ? '开启界面动效后，动态幅度生效。' :
      '沿预览图中的玻璃边缘移动鼠标或按下，查看折射和高光的变化。';
  };
  if (cfg.pureListening) {
    for (const el of $$('input,button', group)) el.disabled = true;
    group.classList.add('pureDisabled');
    $('#liquidHelp', group).hidden = true;
  }
  group.oninput = ({target}) => {
    if (target === hideInfo) return LiquidGlass.tune({...LiquidGlass.tuning, hideTrackInfo:target.checked});
    const key = target.name.slice('liquid'.length).toLowerCase();
    LiquidGlass.tune({...LiquidGlass.tuning, [key]:target.valueAsNumber});
    displayLyricRange(target);
  };
  // Experimental values aren't part of the shared settings schema.
  group.onchange = event => event.stopPropagation();
  $('#resetLiquid', group).onclick = () => {
    LiquidGlass.tune({});
    sync();
  };
  return sync;
}

function pulsePreferences() {
  return `<section id="pulseSettings" aria-label="PULSE 脉冲">
    <div class="subhead">PULSE 脉冲<span class="spacer"></span>
      <button type="button" id="resetPulseDrums">${icon('rotate-ccw',14)}恢复默认</button>
    </div>
    <small class="lyricPolicy">只调节鼓点的视觉强度，音量不变。暂停时用示例节拍预览。</small>
    <div class="previewStrip" aria-hidden="true"><canvas id="pulsePreview"></canvas></div>
    ${preferenceRange('pulseKick', '底鼓强度', 0, 200, 5)}
    ${preferenceRange('pulseSnare', '军鼓强度', 0, 200, 5)}
  </section>`;
}

function visualPreferences() {
  return `${interfacePreferences()}
    <div class="subhead">${toggle('spectrum', '音乐可视化')}</div>
    <small class="lyricPolicy">播放台和经典歌词显示频谱，沉浸歌词的背景随音乐起伏。</small>
    <section>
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
    <small id="pulseStatus" role="status" hidden></small>
    </section>
    ${cfg.labLiquid ? liquidPreferences() : ''}
    ${cfg.labPulse ? pulsePreferences() : ''}`;
}

// A short grace period keeps switching preference tabs instant.
function stopAmbientPreview() {
  LiquidGlass.stopPreview();
  Pulse.stopPreview();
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
  if (cfg.pureListening) return;
  if (lyricActivityLevel === 'hidden') return;
  clearTimeout(timers.previewRetire);
  const holder = $('#ambientPreview', panel), caption = $('span', holder);
  if (cfg.labLiquid) LiquidGlass.preview(panel);
  if (cfg.labPulse) Pulse.preview(panel);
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
    const live = !visualsPaused() && !!cfg.motion && !!cfg.spectrum && playRequested(state);
    const limited = reduceGraphics();
    if (pixels === light.samples && richness === cfg.ambientRichness && strength === pulse &&
        reduced === limited && wasLive === live &&
        (visualsPaused() || (settled && ambientAtRest(light, live, pulse)) || now - last < (limited ? 125 : 45))) return;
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
  const syncLiquid = bindLiquidPreferences(panel);
  const brightness = $('#lyricBrightness', panel);
  const ranges = $$('#ambientPulse, #ambientRichness, #pulseKick, #pulseSnare', panel);
  const status = $('#pulseStatus');
  const sync = () => {
    syncLiquid?.();
    status.textContent = !cfg.spectrum ? '开启「音乐可视化」后，色彩丰富度和呼吸幅度会应用到沉浸背景。' :
      !cfg.motion ? '开启「界面动效」后，背景会随音乐变化。' : '';
    status.hidden = !!cfg.pureListening || !status.textContent;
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
  const resetDrums = $('#resetPulseDrums', panel);
  if (resetDrums) resetDrums.onclick = () => {
    configure({pulseKick: 100, pulseSnare: 100});
    sync();
  };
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
    if (el.name === 'font') {
      fitTitle();
      if (view === 'immersive') reflowLyrics();
    }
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
  const visualPanel = $('#pref-visual');
  let syncVisual = bindVisualPreferences(visualPanel);
  bindPreferenceTabs(initial, () => syncVisual());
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
  syncGpuPolicy();
  lockListeningSettings($('#form'));
  $('#pref-general').onchange = async ({target: el}) => {
    if (el.name === 'labLiquid' || el.name === 'labPulse') {
      el.disabled = true;
      try {
        await api('config', {[el.name]: el.checked});
      } catch {
        el.checked = !!cfg[el.name];
        return;
      } finally {
        el.disabled = false;
      }
      cfg[el.name] = el.checked;
      refreshLyricLabs();
      if (!visualPanel.isConnected) return;
      stopAmbientPreview();
      el.form.elements.autoHideLyrics.onchange = null;
      visualPanel.innerHTML = visualPreferences();
      syncVisual = bindVisualPreferences(visualPanel);
      AlbumColors.refresh();
      if (!visualPanel.hidden) syncVisual();
      return;
    }
    if (el.name === 'pureListening') return setPureListening(el);
    if (el === cap) return configure({adaptiveFps: Number(el.value)});
    if (el.name === 'adaptiveGpu') cap.disabled = !el.checked;
    if (el.dataset.mini === 'visible') return changeMini(el.checked ? 'show' : 'hide', el);
    if (el.name === 'artistPhotos') return configure({artistPhotos: el.checked}).then(refreshPortraits);
    configure({[el.name]: el.checked});
  };
}
