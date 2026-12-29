'use strict';

// Keep the display overlay separate from the user-authored score and editor.
let installedTranslations = [], localRequest, translationRevision = 0;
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
  if (localRequest && (localRequest.id !== track?.id || localRequest.key !== lyrics?.timingKey))
    localRequest = null;
  if (!cfg.translations || !track || !canTranslateLocally()) return;
  const id = track.id, key = lyrics.timingKey;
  if (localRequest?.id === id && localRequest.key === key) {
    // A completed word-alignment pass can replace the rows under the same key.
    if (localRequest.values) applyLocalTranslations(localRequest.values);
    return localRequest.pending;
  }
  const request = localRequest = {id, key};
  request.pending = api('localTranslations', {id, key}).then(result => {
    if (localRequest !== request) return;
    if (track?.id !== id || lyrics.timingKey !== key || !result?.translations?.length) {
      localRequest = null;
      return;
    }
    request.values = result.translations;
    applyLocalTranslations(request.values);
  }).catch(() => {
    if (localRequest === request) localRequest = null;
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
  if (!cfg.translations || !canTranslateLocally()) {
    if (lyrics.lines) applyLocalTranslations(null);
    return;
  }
  return requestLocalTranslations();
}
function openTranslationPacks(el) {
  actions.alignLyrics(el);
  $('#cueTranslations')?.scrollIntoView({block:'start', behavior:canMove() ? 'smooth' : 'instant'});
}
