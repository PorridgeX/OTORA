'use strict';

// Bind to the collection being browsed, never to the currently playing song.
function mountLyricPinPicker(kind, item) {
  const spacer = $('.collection + .bar2 > .spacer', surface);
  if (!spacer || !item) return;
  const label = kind === 'artist' ? '为这位艺术家固定歌词模式' : '为这张专辑固定歌词模式';
  const modes = [['', '不固定'], ['classic', '经典'], ['ambient', '沉浸']];
  if (cfg.labLiquid) modes.push(['liquid', '液态玻璃']);
  if (cfg.labPulse) modes.push(['pulse', 'PULSE']);
  const picker = document.createElement('label');
  picker.className = 'lyricPinPicker ib boxed';
  const select = document.createElement('select');
  select.setAttribute('aria-label', label);
  for (const [style, title] of modes) select.add(new Option(title, style));
  const caption = document.createElement('span');
  caption.setAttribute('aria-hidden', 'true');
  picker.append(caption, select);
  function sync() {
    const style = LyricPins.get(kind, item);
    select.value = modes.some(([key]) => key === style) ? style : '';
    const active = !!select.value;
    const title = select.selectedOptions[0].text;
    picker.title = label + ' · ' + title;
    picker.classList.toggle('on', active);
    caption.innerHTML = icon(active ? 'pin' : 'captions', 17) +
      '<span>' + (active ? title : '歌词模式') + '</span>' + icon('chevron-down', 14);
  }
  picker.syncPin = sync;
  picker.refreshModes = () => {
    picker.remove();
    mountLyricPinPicker(kind, item);
  };
  select.onchange = () => LyricPins.set(kind, item, select.value);
  sync();
  spacer.before(picker);
}

document.addEventListener('lyricpinschange', () => $('.lyricPinPicker', surface)?.syncPin());
