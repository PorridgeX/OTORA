'use strict';

// The engine owns the mix. Closing the tool, navigating or changing lyric
// styles does not change the sound. A new queue occurrence starts dry.
const Karaoke = (() => {
  let button, panel, observer, poll, song, pack;
  const original = { level: 100, ready: false };
  function dismiss(refocus = false) {
    if (!panel) return false;
    clearTimeout(poll);
    observer.disconnect();
    panel.remove();
    panel = null;
    button.setAttribute('aria-expanded', 'false');
    if (refocus) button.focus({ preventScroll: true });
    return true;
  }

  function position() {
    if (!panel) return;
    const r = button.getBoundingClientRect(), z = panel.parentNode.getBoundingClientRect();
    panel.style.left = clamp(r.left + r.width / 2 - panel.offsetWidth / 2, 10, innerWidth - panel.offsetWidth - 10) - z.left + 'px';
    panel.style.top = r.bottom - z.top + 9 + 'px';
  }
  function draw() {
    if (!button || !song) return;
    const { level, ready, backend, error } = song.mix;
    const active = level < 100, busy = active && !ready, locked = !!cfg.pureListening;
    const hint = locked ? '纯净听歌模式下无法使用伴奏跟唱' :
      `伴奏跟唱 · ${busy ? '正在分离人声' : active ? '人声 ' + level + '%' : '原唱'}\n点击切换${active ? '原唱' : '伴奏'}，右键调节人声音量`;
    if (button.title !== hint) {
      button.disabled = locked;
      button.title = hint;
      button.setAttribute('aria-label', hint);
      button.setAttribute('aria-pressed', String(active));
      button.classList.toggle('engaged', active);
      button.classList.toggle('preparing', busy);
    }
    if (!panel) return;

    const hasPack = !!pack?.installed;
    const controls = $('.vocalMix', panel), install = $('.vocalInstall', panel);
    controls.hidden = !hasPack;
    install.hidden = hasPack || !pack;
    install.disabled = !!pack?.busy;
    install.textContent = pack?.busy ? '下载中 ' + Math.round(pack.progress * 100) + '%' : '下载并开启 · 23 MiB';
    const slider = $('input', panel);
    if (slider.valueAsNumber !== level) slider.value = level;
    slider.style.setProperty('--at', level + '%');
    slider.setAttribute('aria-valuetext', level + '%');
    $('output', panel).textContent = level + '%';
    $$('[data-level]', panel).forEach(b => b.setAttribute('aria-pressed', String(+b.dataset.level === level)));
    const detail = busy ? '正在准备当前位置的伴奏…' :
      active ? (level === 0 ? '伴奏已开启' : '跟唱中') + (backend ? ' · ' + backend : '') : '原唱模式';
    const message = $('.vocalNote', panel);
    const text = song.warning || error || (hasPack ? detail : pack?.error ||
      (pack ? '需要人声分离模型。下载后在本机处理，音乐不会上传。' : '正在检查人声分离模型…'));
    if (message.textContent !== text) message.textContent = text;
  }

  function sync(s, sameTrack) {
    const mix = s.karaoke || original;
    if (!song || !sameTrack || song.id !== s.track?.id) {
      dismiss();
      song = { id: s.track?.id, mix, pending: null };
      if (s.karaoke) pack = { installed: true };
    } else if (!song.sending) {
      // A status poll started before the last slider edit can arrive after it.
      if (mix.level !== song.mix.level && !mix.error && performance.now() < song.hold) return;
      if (mix.error && mix.error !== song.mix.error && !panel) notify(mix.error);
      if (mix.level === song.mix.level && mix.ready === song.mix.ready &&
          mix.error === song.mix.error && mix.backend === song.mix.backend &&
          button?.disabled === !!cfg.pureListening) return;
      song.mix = mix;
    }
    if (cfg.pureListening) dismiss();
    draw();
  }

  // Coalesce slider updates so the last requested level always wins, even
  // with a slow webview bridge. Never send a queued edit to the next song.
  async function setLevel(level) {
    const current = song;
    current.warning = '';
    current.pending = level;
    current.mix = { ...current.mix, level, error: '' };
    draw();
    if (current.sending) return;
    current.sending = true;
    try {
      while (current === song && current.pending !== null) {
        const value = current.pending;
        current.pending = null;
        const result = await api('vocals', { id: current.id, level: value });
        if (current.pending === null) {
          current.mix = result || original;
          current.hold = performance.now() + 350;
        }
      }
    } catch (err) {
      current.pending = null;
      current.mix = state.karaoke || original;
      current.warning = err.message;
      pack = null;
    } finally {
      current.sending = false;
      if (current === song) draw();
    }
  }

  async function checkPack(opened, enable, install = false) {
    clearTimeout(poll);
    try {
      const status = await api('vocalPack', { action: install ? 'install' : 'status' });
      if (opened !== panel) return;
      pack = status;
      song.warning = '';
      if (pack.installed && enable) return setLevel(0);
      if (pack.busy) poll = setTimeout(() => checkPack(opened, enable), 550);
    } catch (err) {
      if (opened !== panel) return;
      song.warning = err.message;
      pack = { installed: false };
    }
    draw();
  }

  function restoreOriginal() {
    dismiss();
    return setLevel(100);
  }

  function open(toggle) {
    if (!song || cfg.pureListening || !song.id) return;
    if (toggle && song.mix.level < 100) return restoreOriginal();
    if (toggle && panel && !pack?.installed) return dismiss();
    if (!panel) {
      panel = document.createElement('section');
      panel.id = 'karaokePanel';
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-label', '伴奏跟唱');
      panel.innerHTML = `<div class="vocalTitle"><strong>伴奏跟唱</strong><span>仅本曲</span>
        <button type="button" aria-label="关闭" class="vocalClose">${icon('x', 17)}</button></div>
        <div class="vocalMix" hidden>
          <div class="vocalPresets">
            <button type="button" data-level="0">${icon('audio-lines', 16)}伴奏</button>
            <button type="button" data-level="100">${icon('mic-vocal', 16)}原唱</button>
          </div>
          <label for="vocalLevel">人声音量<output for="vocalLevel"></output></label>
          <input id="vocalLevel" type="range" min="0" max="100" step="1">
        </div>
        <p class="vocalNote" role="status"></p><button type="button" class="vocalInstall" hidden></button>`;
      $('#lyricToolZone').append(panel);
      button.setAttribute('aria-expanded', 'true');
      $('.vocalClose', panel).onclick = () => dismiss(true);
      $('.vocalInstall', panel).onclick = e => {
        e.currentTarget.disabled = true;
        checkPack(panel, true, true);
      };
      $('[data-level="0"]', panel).onclick = () => setLevel(0);
      $('[data-level="100"]', panel).onclick = restoreOriginal;
      $('input', panel).oninput = e => setLevel(e.target.valueAsNumber);
      observer = new ResizeObserver(position);
      observer.observe($('#listenTools'));
      observer.observe(panel);
      position();
    }
    if (pack?.installed) {
      if (toggle) return setLevel(0);
    } else checkPack(panel, toggle);
    draw();
  }
  function mount() {
    dismiss();
    button = $('[data-act=karaoke]', listening);
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-expanded', 'false');
    button.oncontextmenu = e => {
      e.preventDefault();
      open(false);
    };
    draw();
  }
  actions.karaoke = () => open(true);
  window.addEventListener('resize', position);
  function outside(e) {
    if (panel && !panel.contains(e.target) && !button.contains(e.target)) dismiss();
  }
  document.addEventListener('pointerdown', outside, true);
  document.addEventListener('focusin', outside, true);
  return { mount, dismiss, sync };
})();
