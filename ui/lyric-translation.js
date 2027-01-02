'use strict';

// Keep the display overlay separate from the user-authored score and editor.
let installedTranslations = [], localRequest, translationRevision = 0;
let deepseekKeySet = false;
function cloudEnabled() {
  return cfg.deepseekTranslation === true && deepseekKeySet;
}
function canTranslateLyrics() {
  return canTranslateLocally() || (cloudEnabled() && canUseDeepseek());
}
function canUseDeepseek() {
  return !!lyrics?.timingKey && retranslationLines().length > 0;
}
function retranslationLines() {
  const credits = creditSet(lyrics);
  const lines = lyrics.allLines || lyrics.lines || [];
  const eligible = [];
  lines.forEach(({text,translations}, index) => {
    if (credits.has(index) || translations?.length || /\\|:\/\/|www\.|\bfile:/i.test(text)) return;
    if (/[a-zA-ZＡ-Ｚａ-ｚぁ-ヿｦ-ﾟ가-힣\u00c0-\u02af\u0370-\u052f]/u.test(text))
      eligible.push({index, text});
  });
  return eligible;
}
function canRetranslateLyrics() {
  return !!track && cfg.translations && cloudEnabled() && canUseDeepseek();
}
// Settings errors belong next to the form. Never echo a failed bridge call
// (its exception can contain the serialized parameters).
async function translationAction(op, params) {
  let response;
  try { response = await window.pywebview.api.invoke(op, params); }
  catch { throw Error('无法连接播放器，请稍后重试。'); }
  if (response.error) throw Error(response.error);
  return response.data;
}
async function updateDeepseekEffort(effort) {
  const result = await translationAction('config', {deepseekEffort:effort});
  if (result?.deepseekEffort !== effort) throw Error('未能保存翻译思考强度，请重启播放器后重试。');
  cfg.deepseekEffort = effort;
  if (cloudEnabled()) {
    // Keep the previous text legible until the new cache lookup or request finishes.
    requestLocalTranslations();
    syncTranslationProgress();
  }
}
async function updateDeepseek(action, key) {
  const result = await translationAction('translationKey', action === 'save' ? {action,key} : {action});
  if (!result) throw Error('请重启播放器以更新翻译功能。');
  cfg.deepseekTranslation = result.enabled;
  cfg.translations = result.translations;
  deepseekKeySet = result.hasKey;
  const btn = $('[data-act="translate"]');
  btn?.classList.toggle('engaged', cfg.translations);
  btn?.setAttribute('aria-pressed', String(cfg.translations));
  ++translationRevision;
  localRequest = null;
  if (lyrics.lines) applyLocalTranslations(null);
  syncCreditSwitch();
  redrawCredits();
  requestCreditReview(true);
  syncLyricActivity();
  requestLocalTranslations();
}
async function retranslateLyrics(feedback, line) {
  if (!canRetranslateLyrics()) throw Error('请先开启译文显示并选择有外语歌词的歌曲。');
  if (localRequest?.loading) throw Error('当前歌曲正在翻译，请稍后再试。');
  const id = track.id, key = lyrics.timingKey;
  const request = localRequest = {id, key, cloud:true, context:translationContext(),
    loading:true, message:'DeepSeek 正在重新翻译…', values:localRequest?.values};
  syncLyricActivity();
  try {
    const params = {id, key, refresh:true, feedback};
    if (Number.isInteger(line)) params.line = line;
    const result = await translationAction('translateLyrics', params);
    if (localRequest !== request || track?.id !== id || lyrics.timingKey !== key ||
        !canRetranslateLyrics() || !result?.translations?.length)
      throw Error('歌曲或设置已变更，未应用重译结果。');
    request.values = result.translations;
    applyLocalTranslations(request.values);
    return result.warning || '';
  } finally {
    request.loading = false;
    request.message = '';
    syncLyricActivity();
  }
}
function translationContext() {
  return cloudEnabled() ? JSON.stringify([track?.title, track?.artist, track?.album, cfg.deepseekEffort]) : '';
}
function syncTranslationProgress() {
  $('#cueDeepseek')?.syncProgress?.();
  syncLyricActivity();
}
function canTranslateLocally() {
  if (!lyrics?.timingKey || !lyrics.lines?.length || !installedTranslations.length) return false;
  const ja = cfg.japaneseTranslation && installedTranslations.includes('japaneseTranslationPack');
  const en = cfg.englishTranslation && installedTranslations.includes('englishTranslationPack');
  return lyrics.lines.some(line => !line.translations?.length && (
    (ja && /[\p{Script=Hiragana}\p{Script=Katakana}]/u.test(line.text)) ||
    (en && /[A-Za-zＡ-Ｚａ-ｚ]/.test(line.text) && !/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]{3}/u.test(line.text))
  ));
}
function applyLocalTranslations(values) {
  const lines = lyrics.allLines || lyrics.lines;
  if (!lines || (values && lines.length !== values.length)) return;
  let changed = false;
  lines.forEach((line, i) => {
    const text = !line.translations?.length && values?.[i] || '';
    if (text === (line.localTranslation || '')) return;
    if (text) line.localTranslation = text;
    else delete line.localTranslation;
    changed = true;
  });
  if (changed || !values) refreshAnnotations(true);
}
function requestLocalTranslations() {
  const context = translationContext();
  if (localRequest && (localRequest.id !== track?.id || localRequest.key !== lyrics?.timingKey ||
      localRequest.context !== context || (localRequest.cloud && !cfg.translations)))
    localRequest = null;
  if (!cfg.translations || !track || !canTranslateLyrics()) return;
  const id = track.id, key = lyrics.timingKey;
  if (localRequest?.id === id && localRequest.key === key) {
    // A completed word-alignment pass can replace the rows under the same key.
    if (localRequest.values) applyLocalTranslations(localRequest.values);
    return localRequest.pending;
  }
  const cloud = cloudEnabled() && canUseDeepseek();
  const request = localRequest = {id, key, context, cloud, loading:true};
  // Cache hits should not flash a progress badge.
  const timer = cloud && setTimeout(() => {
    if (localRequest !== request) return;
    request.message = cfg.deepseekEffort && cfg.deepseekEffort !== 'off' ? 'DeepSeek 正在思考并翻译…' : 'DeepSeek 正在翻译…';
    syncTranslationProgress();
  }, 400);
  request.pending = api(cloud ? 'translateLyrics' : 'localTranslations', {id, key}).then(result => {
    if (localRequest !== request) return;
    if (track?.id !== id || lyrics.timingKey !== key || !result?.translations?.length) {
      localRequest = null;
      return;
    }
    request.values = result.translations;
    request.warning = result.warning;
    applyLocalTranslations(request.values);
  }).catch(() => {
    if (localRequest === request) localRequest = null;
  }).finally(() => {
    request.loading = false;
    if (!cloud) return;
    clearTimeout(timer);
    request.message = request.warning;
    syncTranslationProgress();
    if (request.warning) setTimeout(() => {
      request.message = '';
      if (localRequest === request) syncTranslationProgress();
    }, 4600);
  });
  return request.pending;
}
async function refreshLocalTranslations() {
  const revision = ++translationRevision;
  localRequest = null;
  const installed = await Promise.all(translationPacks.map(async ({field}) => {
    const op = field + 'Pack';
    const pack = await api(op, {action:'status'}).catch(() => null);
    return pack?.installed && op;
  }));
  if (revision !== translationRevision) return;
  installedTranslations = installed.filter(Boolean);
  // Swap both languages together so toggling one pack does not collapse
  // the other language's rows for a frame while the cache is being read.
  if (!cfg.translations || !canTranslateLyrics()) {
    if (lyrics.lines) applyLocalTranslations(null);
    return;
  }
  return requestLocalTranslations();
}
function openTranslationPacks(el) {
  actions.alignLyrics(el);
  $('#cueTranslations')?.scrollIntoView({block:'start', behavior:canMove() ? 'smooth' : 'instant'});
  $(deepseekKeySet ? '#deepseekEnabled' : '#deepseekKey')?.focus({preventScroll:true});
}
