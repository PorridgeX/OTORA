'use strict';

// One dictionary pass provides both scripts. Keep the original row indices
// until after any credit lines have been filtered from the displayed score.
const readingChoices = {off:'关闭', romaji:'整句罗马音', hiragana:'汉字上方平假名'};
let readingRequest, activeAnnotations;
const readingOn = () => cfg.japaneseReading === 'romaji' || cfg.japaneseReading === 'hiragana';
const readingCurrent = request => request && request.id === track?.id && request.key === lyrics?.timingKey;
function currentReadings() {
  return readingCurrent(readingRequest) ? readingRequest.result : null;
}
function readingPreferences() {
  if (!Object.hasOwn(readingChoices, cfg.japaneseReading)) return '';
  return `<div class="lyricInkChoice">
    ${select('japaneseReading', '日语读音', readingChoices, cfg.japaneseReading)}
    <small class="lyricPolicy">读音在原文上方，译文在下方。逐字播放时，读音跟随原字，译文按整句进度高亮。</small>
    <button type="button" class="action line" data-act="readingPack" hidden>
      ${icon('download', 15)}前往歌词调整下载日语包</button>
  </div>`;
}
function syncReadingTools() {
  const btn = $('[data-act="readingMenu"]');
  const result = currentReadings();
  const japanese = Object.hasOwn(readingChoices, cfg.japaneseReading) && lyrics?.timingKey && lyrics.lines?.length &&
    (result?.japanese ?? lyrics.lines.some(row => /[\p{Script=Hiragana}\p{Script=Katakana}]/u.test(row.text)));
  if (btn) {
    btn.hidden = cfg.pureListening || !japanese;
    btn.classList.toggle('engaged', readingOn());
    btn.title = '日语读音 · ' + readingChoices[cfg.japaneseReading];
  }
  const link = $('[data-act="readingPack"]');
  if (link) link.hidden = !readingOn() || result?.installed !== false;
  const edit = $('[data-act="editReadings"]');
  if (edit) edit.hidden = !japanese || !(result?.installed || recognitionPacks.find(p => p.field === 'japaneseTiming').installed) ||
    !lyrics.lines.some(row => /\p{Script=Han}/u.test(row.text));
}
function openReadingPack(el) {
  actions.alignLyrics(el);
  $('#cueJapanese')?.scrollIntoView({block:'center', behavior: canMove() ? 'smooth' : 'instant'});
}
function showReadingMenu(el) {
  const items = Object.entries(readingChoices).map(([value, title]) =>
    [value === 'off' ? 'x' : 'captions', value === 'off' ? '关闭读音' : title,
      () => setJapaneseReading(value, true), cfg.japaneseReading === value]);
  if (currentReadings()?.installed === false)
    items.push([], ['download', '前往歌词调整下载日语包', () => openReadingPack(el)]);
  pop(el, items);
}
function readingPackInstalled() {
  if (currentReadings()?.installed) return;
  readingRequest = null;
  requestReadings();
}
function checkReadingVoice(request) {
  if (!readingOn() || !cfg.japaneseTiming || !request.result?.checkVoice ||
      request.voiceChecked || request.loading) return;
  request.voiceChecked = true;
  // Native word cues bypass the normal alignment pass. Show the dictionary
  // result immediately and refine it only while the same request owns it.
  api('japaneseVoices', {id:request.id, key:request.key}).then(result => {
    if (readingRequest !== request || !readingCurrent(request)) return;
    if (!result?.installed) {
      if (!readingOn() || !cfg.japaneseTiming) request.voiceChecked = false;
      return;
    }
    request.result = result;
    if (readingOn()) refreshAnnotations();
    syncReadingTools();
  }).catch(() => {});
}
function requestReadings(forEditor = false) {
  if (cfg.pureListening) return;
  if ((!readingOn() && !forEditor) || !track || !lyrics.timingKey || !lyrics.lines?.length) return;
  const same = readingCurrent(readingRequest);
  if (same && (!cfg.japaneseTiming || readingRequest.voiceEnabled) &&
      (lyrics.readingRevision == null || readingRequest.revision === lyrics.readingRevision)) {
    checkReadingVoice(readingRequest);
    return readingRequest.pending;
  }
  // Keep the prior layer visible while the updated pronunciation is loading.
  const request = readingRequest = {id:track.id, key:lyrics.timingKey, revision:lyrics.readingRevision,
    loading:true, voiceEnabled:cfg.japaneseTiming,
    result:same ? readingRequest.result : null};
  request.pending = api('japaneseReadings', {id:request.id, key:request.key}).then(result => {
    if (request !== readingRequest || !readingCurrent(request)) return;
    if (!result) {
      readingRequest = null;
      return;
    }
    request.result = result;
    request.loading = false;
    if (readingOn()) refreshAnnotations();
    syncReadingTools();
    checkReadingVoice(request);
  }).catch(() => {
    if (request === readingRequest) readingRequest = null;
  });
  return request.pending;
}
async function setJapaneseReading(value, shortcut = false) {
  const id = track?.id;
  const save = configure({japaneseReading:value});
  refreshAnnotations();
  syncReadingTools();
  // The native voice pass verifies the saved opt-in before starting.
  await save;
  if (id !== track?.id || value !== cfg.japaneseReading) return;
  await requestReadings();
  if (shortcut && id === track?.id && value === cfg.japaneseReading && readingOn() && currentReadings()?.installed === false) {
    notify('日语读音需要本机词典，请在歌词调整中下载日语包。', 4000);
    if (!$('#mask:not([hidden])') && view === 'immersive') showReadingMenu($('[data-act="readingMenu"]'));
  }
}
async function setTranslations(show) {
  const save = configure({translations:show});
  const btn = $('[data-act="translate"]');
  btn?.classList.toggle('engaged', show);
  btn?.setAttribute('aria-pressed', String(show));
  refreshAnnotations();
  await save;
  requestLocalTranslations();
}
function hasLineTranslation(row) {
  return !!(row.translations?.length || row.localTranslation);
}
function translationMarkup(row) {
  const texts = row.translations?.length ? row.translations : row.localTranslation ? [row.localTranslation] : [];
  return texts.map((t, i) => {
    const lang = lyricLanguage(t);
    return `<small class="lyricExtra" lang="${lang}" data-extra="translation${i}">${lyricTextMarkup(t, lang)}</small>`;
  }).join('');
}
function readingMap() {
  const data = readingOn() && currentReadings();
  const source = lyrics.allLines || lyrics.lines;
  if (!data?.installed || !data.japanese || data.readings?.length !== source.length) return null;
  return new Map(source.map((line, i) => [line, data.readings[i]]));
}
function mountReadings(el) {
  el.translationMode = cfg.translations;
  el.readingMode = 'off';
  el.readingData = null;
  const map = readingMap();
  if (!map) return;
  el.readingMode = cfg.japaneseReading;
  el.readingData = currentReadings();
  lyrics.lines.forEach((line, i) => decorateLine(el.children[i], line, map.get(line)));
}
function decorateLine(row, line, reading) {
  row.reading = reading;
  row.querySelector('.romanLine')?.remove();
  if (row.kana || (reading?.ruby?.length && cfg.japaneseReading === 'hiragana')) {
    row.kana = cfg.japaneseReading === 'hiragana' ? reading?.ruby : null;
    setLyricText(row, line, row.mountedWords);
  }
  if (!reading?.romaji || cfg.japaneseReading !== 'romaji') return;
  const text = document.createElement('span');
  text.className = 'lyricExtra romanLine';
  text.dataset.extra = 'romaji';
  text.lang = 'ja-Latn';
  text.textContent = reading.romaji;
  text.units = reading.units;
  row.prepend(text);
}

// Hiragana occupies the same inline grid as the characters it annotates.
// Even a long reading reserves its own width instead of covering its neighbour.
// Split native tokens only at annotation boundaries, preserving their time span.
function setLyricText(row, line, words = null) {
  const text = row.querySelector('.original');
  row.mountedWords = words;
  row.displayWords = null;
  text.classList.toggle('kanaLine', !!row.kana?.length);
  if (!row.kana?.length) {
    if (words) text.innerHTML = words.map((word, i) => lyricWordMarkup(word, i === words.length - 1, false, row.lang)).join('');
    else text.innerHTML = lyricTextMarkup(line.text, row.lang);
    return;
  }
  const chars = Array.from(line.text), slots = [];
  let i = 0, k = 0, pos = 0, end = 0;
  const bounds = words?.map(word => end += Array.from(word.text).length);
  if (words && end !== chars.length) {
    // A malformed source must never change the timing or original text.
    row.kana = null;
    return setLyricText(row, line, words);
  }
  // Punctuation in the last timed token must not take half a sustained
  // vowel's duration just because its annotation ends before the stop.
  const tail = words && chars.slice(row.kana.at(-1).end).join('');
  const ending = tail && finalWordParts(words.at(-1).text)?.[2] === tail;
  if (ending) {
    chars.length = row.kana.at(-1).end;
    bounds[bounds.length - 1] = chars.length;
  }
  function run(stop) {
    let html = '';
    while (pos < stop) {
      if (!words) {
        const char = chars[pos++];
        html += `<span class="kanaPlain"${lyricLatin.test(char) ? ' lang="en"' : ''}>${esc(char)}</span>`;
        continue;
      }
      while (bounds[k] <= pos) k++;
      const word = words[k], start = bounds[k - 1] || 0;
      const to = Math.min(stop, bounds[k]);
      const at = index => word.start + (word.end - word.start) * (index - start) / (bounds[k] - start);
      const part = {text:chars.slice(pos, to).join(''), start:at(pos), end:at(to)};
      slots.push(part);
      html += lyricWordMarkup(part, to === chars.length, false, row.lang);
      pos = to;
    }
    return html;
  }
  let html = '';
  for (const {start, end, text:hint} of row.kana) {
    if (start < pos || end <= start || end > chars.length) continue;
    html += run(start) + `<span class="kanaGroup"><span aria-hidden="true" lang="ja" class="kanaHint lyricInk"
      data-extra="kana${i++}" data-start="${start}" data-end="${end}" data-hint="${esc(hint)}"></span>` +
      `<span class="kanaBase">${run(end)}</span></span>`;
  }
  text.innerHTML = html + run(chars.length);
  if (ending) text.insertAdjacentHTML('beforeend', `<span class="wordSlot wordTail kanaTail">${esc(tail)}</span>`);
  if (words) row.displayWords = slots;
}

// A filter on the whole translation pulses every completed character on a
// long note. Only expand the active translation, keeping joined glyphs and
// Latin words intact. Punctuation follows a glyph without taking its time.
const translationGraphemes = new Intl.Segmenter('zh', {granularity:'grapheme'});
function translationCells(label, total) {
  const units = [];
  for (const {segment} of translationGraphemes.segment(label.textContent)) {
    const prev = units.at(-1);
    const latin = /[\p{Script=Latin}\d]/u.test(segment);
    if (prev && /^[\s\p{P}~～]+$/u.test(segment)) prev.tail += segment;
    else if (latin && prev?.latin && !prev.tail) prev.text += segment;
    else units.push({text:segment, latin, tail:''});
  }
  // Reserve the last source character for the last translated glyph even
  // when the two lines have different lengths. A single cue spans the line.
  const count = units.length;
  const boundary = i => i === count ? total : total > 1 && count > 1
    ? i * (total - 1) / (count - 1) : i * total / count;
  label.innerHTML = units.map(({text, tail}) =>
    `<span class="lyricInk">${lyricTextMarkup(text, label.lang)}</span>` +
    (tail ? `<span class="wordTail">${esc(tail)}</span>` : '')).join('');
  return $$('.lyricInk', label).map((span, i) => ({
    span, start:boundary(i), end:boundary(i + 1), last:-1, translation:true,
    tail:units[i].tail && span.nextElementSibling,
  }));
}
// Drive annotations from the same fractional source-character position as
// the main line. Pauses, holds, backwards seeks and offsets need no own clock.
function annotationCells(row, total) {
  const roman = row.querySelector('.romanLine:not(.lyricGhost)');
  if (!total || !(roman || row.kana || row.querySelector('small'))) return null;
  if (roman && !roman.childElementCount) {
    const units = roman.units;
    if (units?.length) roman.innerHTML = units.map(unit =>
      `<span class="lyricInk" data-start="${unit.start}" data-end="${unit.end}">${esc(unit.text)}</span>`).join('');
    else roman.innerHTML = `<span class="lyricInk">${esc(roman.textContent)}</span>`;
  }
  const cells = $$('.kanaHint:not(.lyricGhost), .romanLine .lyricInk', row).map(span => ({
    span, start:Math.min(total - .1, Number(span.dataset.start) || 0),
    end:Math.min(total, Number(span.dataset.end) || total), last:-1,
  }));
  for (const label of $$('small', row)) cells.push(...translationCells(label, total));
  return cells;
}
function lightAnnotations(sung, heat) {
  for (const cell of activeAnnotations) {
    const p = clamp((sung - cell.start) / (cell.end - cell.start || 1));
    const moving = p > 0 && p < 1;
    if (cell.last === p && (!moving || cell.heat === heat)) continue;
    cell.last = p;
    const {span} = cell;
    if (moving) {
      cell.heat = heat;
      span.style.setProperty('--word', (p * 100).toFixed(2) + '%');
      // A translated glyph boundary may land in the middle of a source
      // syllable. Taper locally so a full-strength glow can't jump across it.
      const localHeat = cell.translation ? Math.min(heat, Math.sin(Math.PI * p) ** .8) : heat;
      span.style.setProperty('--heat', localHeat.toFixed(3));
    }
    if (cell.tail) cell.tail.style.setProperty('--tail-fill', (100 * clamp((p - .9) * 10)).toFixed(2) + '%');
    span.classList.toggle('unlit', p === 0);
    span.classList.toggle('lit', moving);
  }
}

// Measure only nearby rows. Anchor each row at the original text, not the
// upper edge of a newly added reading, including any interrupted lyric roll.
function annotationFrames(el) {
  const frames = new Map(), top = el.scrollTop, h = el.clientHeight;
  for (const row of el.children) {
    const y = row.offsetTop - top + rowOffset(row);
    if (y + row.offsetHeight < -.35 * h) continue;
    if (y > 1.35 * h) break;
    const base = $('.original', row);
    const rise = base?.classList.contains('kanaLine') ? parseFloat(getComputedStyle(base).fontSize) * .59 : 0;
    const labels = new Map();
    for (const node of $$('[data-extra]', row)) {
      const style = getComputedStyle(node);
      let x = 0, y = 0;
      for (let n = node; n && n !== row; n = n.offsetParent) {
        x += n.offsetLeft;
        y += n.offsetTop;
      }
      labels.set(node.dataset.extra, {node, x, y, width:node.offsetWidth, opacity:style.opacity,
        scale:style.scale, translate:style.translate});
    }
    frames.set(row, {y, base:(base?.offsetTop || 0) + rise, labels});
  }
  return frames;
}
function moveAnnotations(before, after) {
  const timing = {duration:320, easing:'cubic-bezier(.21,.76,.19,1)'};
  for (const [row, to] of after) {
    const from = before.get(row);
    if (!from) continue;
    rollRow(row, from.y + from.base - to.y - to.base, 415, 0);
    for (const [key, target] of to.labels) {
      const source = from.labels.get(key);
      const replaced = source && (source.node.dataset.hint !== target.node.dataset.hint ||
        source.node.textContent !== target.node.textContent);
      if (!replaced) from.labels.delete(key);
      if (source?.node === target.node) continue;
      const initial = source && !replaced ? source :
        {opacity:0, scale:'1 .68', translate:key.startsWith('translation') ? '0 -5px' : '0 5px'};
      target.node.animate([{opacity:initial.opacity, scale:initial.scale, translate:initial.translate},
        {opacity:target.opacity, scale:'1 1', translate:'0 0'}], timing);
    }
    // Leaving labels have no layout footprint. Keep them only until the
    // animation ends, or sample their current opacity on a quick reversal.
    for (const [key, label] of from.labels) {
      const ghost = document.createElement('span');
      ghost.className = label.node.className + ' lyricGhost';
      ghost.lang = label.node.lang;
      ghost.dataset.extra = key;
      ghost.setAttribute('aria-hidden', 'true');
      if (label.node.dataset.hint) {
        ghost.dataset.hint = label.node.dataset.hint;
        ghost.style.setProperty('--word', label.node.style.getPropertyValue('--word'));
        ghost.style.setProperty('--heat', label.node.style.getPropertyValue('--heat'));
      } else if (key.startsWith('translation')) {
        ghost.innerHTML = lyricTextMarkup(label.node.textContent, ghost.lang);
      } else ghost.textContent = label.node.textContent;
      Object.assign(ghost.style, {left:label.x + 'px', top:label.y + to.base - from.base + 'px',
        width:label.width + 'px'});
      row.append(ghost);
      const anim = ghost.animate([{opacity:label.opacity, scale:label.scale, translate:label.translate},
        {opacity:0, scale:'1 .68', translate:key.startsWith('translation') ? '0 -5px' : '0 5px'}],
        {...timing, duration:210, fill:'forwards'});
      anim.onfinish = anim.oncancel = () => ghost.remove();
    }
  }
}
function refreshAnnotations(forceTranslations = false) {
  if (forceTranslations) {
    preparedScores.delete(lyrics.lines);
    // Hiding credits creates a filtered array sharing the same row objects.
    preparedScores.delete(lyrics.allLines);
  }
  const el = $('#verses');
  if (!el || el.inert || renderedLyrics !== lyrics || !lyrics.lines?.length) return;
  const map = readingMap(), mode = map ? cfg.japaneseReading : 'off';
  const data = map ? currentReadings() : null;
  const readingChange = el.readingMode !== mode || el.readingData !== data;
  const toggled = el.translationMode !== cfg.translations;
  const translated = forceTranslations || toggled;
  $('[data-act="translate"]').hidden = !lyrics.lines.some(hasLineTranslation) && !canTranslateLyrics();
  if (!readingChange && !translated) return;
  const animate = view === 'immersive' && !listening.inert && !scrub && canMove();
  const before = animate && annotationFrames(el);
  const restore = rememberReadingPosition();
  stopRoll();
  for (const ghost of $$('.lyricGhost', el)) ghost.remove();
  let index = 0;
  for (const row of el.children) {
    if (row.classList.contains('countIn')) continue;
    const line = lyrics.lines[index++];
    // Native translations stay in place during offline work.
    if (translated && (toggled || !line.translations?.length)) {
      const markup = cfg.translations ? translationMarkup(line) : '';
      if (markup !== row.translationMarkup) {
        for (const translation of $$('small', row)) translation.remove();
        if (markup) row.insertAdjacentHTML('beforeend', markup);
        row.translationMarkup = markup;
      }
    }
    if (readingChange) {
      const reading = map?.get(line);
      if (el.readingMode !== mode || JSON.stringify(row.reading) !== JSON.stringify(reading))
        decorateLine(row, line, reading);
    }
  }
  el.readingMode = mode;
  el.readingData = data;
  el.translationMode = cfg.translations;
  if (lyrics.synced) {
    syncLines(currentTime(), true);
    if (!browsingLyrics) scrollLine(true);
  }
  restore?.();
  if (before) moveAnnotations(before, annotationFrames(el));
}
