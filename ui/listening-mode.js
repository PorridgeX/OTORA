'use strict';

// The bridge owns saved preferences. cfg always describes the currently
// effective settings; a mode change never posts the overrides as preferences.
const pureHint = '纯净听歌模式已开启，当前设置无法修改。';
const pureLocked = name => !!cfg.pureListening && cfg.pureLocked?.includes(name);

async function setPureListening(input) {
  const enabled = input.checked;
  input.disabled = true;
  let settings;
  try {
    settings = await api('config', {pureListening: enabled});
  } catch {
    input.checked = !!cfg.pureListening;
    input.disabled = false;
    return;
  }
  delete cfg.pureLocked;
  const style = cfg.lyricStyle;
  Object.assign(cfg, settings);
  cfg.lyricStyle = style;
  ++translationRevision;
  readingRequest = localRequest = null;
  if (enabled) {
    clearTimeout(timers.autoLyrics);
    stopAmbientPreview();
    releaseLyricBuffers();
    discardStagedScore();
  }
  refreshLyricLabs();
  syncTheme();
  syncRenderBudget();
  syncSpectrum();
  if (input.isConnected && !$('#mask').hidden) {
    preferences('general', !!input.closest('.fromLyrics'));
    $('#pref-general [name=pureListening]').focus({preventScroll:true});
  }
  if (track) await fetchLyrics();
}

function lockListeningSettings(form) {
  if (!cfg.pureListening) return;
  for (const control of $$('input[name], select[name]', form)) {
    if (!pureLocked(control.name)) continue;
    control.disabled = true;
    const row = control.closest('.progressSetting, .lyricInkChoice, .subhead') || control.closest('label');
    if (!row || row.classList.contains('pureDisabled')) continue;
    row.classList.add('pureDisabled');
    const nested = $('small', row);
    const next = row.nextElementSibling;
    const hint = nested || (next?.matches('small.lyricPolicy') ? next : null);
    if (hint) hint.textContent = pureHint;
    else row.insertAdjacentHTML('afterend', '<small class="lyricPolicy pureNote">' + pureHint + '</small>');
  }
  for (const button of $$('#resetPulse,[data-act="translationPacks"],[data-act="retranslateLyrics"]', form)) {
    button.disabled = true;
    button.title = pureHint;
    const detail = $('small', button);
    if (detail) detail.textContent = pureHint;
  }
}
