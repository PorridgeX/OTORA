'use strict';

// Only the section offsets cross the bridge. The browser owns row geometry,
// lazy pages and the current layout, so a jump cannot change the play queue.
function mountAlphabet(root, starts, descending = false) {
  const letters = [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ#'];
  if (descending) letters.reverse();
  const available = letters.filter(key => Number.isInteger(starts[key]));
  if (!available.length) return;

  const content = root.parentElement;
  content.classList.add('hasAlpha');
  const rail = document.createElement('div');
  rail.className = 'alphaRail';
  rail.setAttribute('role', 'group');
  rail.setAttribute('aria-label', '按首字母跳转');
  rail.innerHTML = letters.map(key =>
    `<button type="button" tabindex="-1" data-letter="${key}" aria-controls="${root.id}"
      aria-label="跳至${key === '#' ? '数字和其他符号' : key}"
      ${available.includes(key) ? '' : 'disabled'}>${key}</button>`
  ).join('') + '<output class="alphaPreview" aria-hidden="true"></output>';
  const preview = $('.alphaPreview', rail);
  const buttons = new Map($$('button', rail).map(button => [button.dataset.letter, button]));
  content.append(rail);
  let current, pointer, timer, flashTimer, pinnedTop, keys, rows;

  function unmark() {
    if (list?.root !== root) return;
    list.alphaTarget = null;
    $('.alphaTarget', root)?.classList.remove('alphaTarget');
  }

  function highlight(key) {
    if (current === key) return;
    if (current) {
      buttons.get(current).removeAttribute('aria-current');
      buttons.get(current).tabIndex = -1;
    }
    current = key;
    buttons.get(key).setAttribute('aria-current', 'true');
    buttons.get(key).tabIndex = 0;
  }
  function sync() {
    if (pointer != null || !root.isConnected) return;
    const top = browserTopIndex();
    if (top === pinnedTop) return;
    if (pinnedTop != null) unmark();
    pinnedTop = null;
    highlight(available.findLast(key => starts[key] <= top) || available[0]);
  }
  function layout() {
    if (!root.isConnected) return;
    const room = Math.max(1, content.clientHeight - root.offsetTop - 10);
    // On short windows omit empty sections before splitting the index
    // into columns. Keep the buttons large enough to select individually.
    keys = room < letters.length * 13 ? available : letters;
    rail.classList.toggle('compact', keys === available);
    const columns = Math.min(3, Math.ceil(keys.length / Math.max(1, Math.floor(room / 13))));
    rows = Math.ceil(keys.length / columns);
    const height = Math.min(rows * 21, room);
    rail.style.height = height + 'px';
    rail.style.top = root.offsetTop + (room - height) / 2 + 5 + 'px';
    rail.style.gridTemplateRows = `repeat(${rows}, 1fr)`;
    content.style.setProperty('--alpha-width', columns * (columns === 1 ? 25 : 19) + 'px');
  }
  function jump(key, keyboard = false) {
    const button = buttons.get(key);
    if (!button || button.disabled) return;
    scrollBrowserTo(starts[key]);
    clearTimeout(flashTimer);
    flashTimer = setTimeout(unmark, 1350);
    pinnedTop = browserTopIndex();
    highlight(key);
    if (keyboard) button.focus({preventScroll:true});
    preview.textContent = key;
    const pad = Math.min(24, rail.clientHeight / 2);
    preview.style.top = clamp(button.offsetTop + button.offsetHeight / 2, pad, rail.clientHeight - pad) + 'px';
    rail.classList.add('previewing');
    clearTimeout(timer);
    if (pointer == null) timer = setTimeout(() => rail.classList.remove('previewing'), 560);
  }
  function hit(e) {
    const box = rail.getBoundingClientRect();
    const column = Math.floor(clamp((e.clientX - box.left) / box.width, 0, .9999) * Math.ceil(keys.length / rows));
    const row = Math.floor(clamp((e.clientY - box.top) / box.height, 0, .9999) * rows);
    return keys[Math.min(keys.length - 1, column * rows + row)];
  }
  rail.onpointerdown = e => {
    if (pointer != null || e.button !== 0) return;
    e.preventDefault();
    pointer = e.pointerId;
    rail.setPointerCapture(pointer);
    jump(hit(e));
  };
  rail.onpointermove = e => {
    if (e.pointerId !== pointer) return;
    const key = hit(e);
    if (key !== current) jump(key);
  };
  rail.onlostpointercapture = e => {
    if (e.pointerId !== pointer) return;
    pointer = null;
    clearTimeout(timer);
    timer = setTimeout(() => rail.classList.remove('previewing'), 460);
  };
  rail.onclick = e => {
    // Keyboard and assistive-technology activations have no pointerdown.
    if (!e.detail) jump(e.target.dataset.letter, true);
  };
  rail.onkeydown = e => {
    if (e.altKey || e.metaKey || e.ctrlKey) return;
    const index = available.indexOf(e.target.dataset.letter);
    const step = { ArrowUp:-1, ArrowDown:1, ArrowLeft:-1, ArrowRight:1 };
    let key = e.key.toUpperCase();
    if (step[e.key]) key = available[clamp(index + step[e.key], 0, available.length - 1)];
    if (e.key === 'Home') key = available[0];
    if (e.key === 'End') key = available.at(-1);
    if (e.key === 'Enter' || e.key === ' ') return e.stopPropagation();
    if (!letters.includes(key)) return;
    e.stopPropagation();
    e.preventDefault();
    jump(key, true);
  };
  root.addEventListener('scroll', sync, {passive:true});
  const observer = new ResizeObserver(() => {
    if (!root.isConnected) return observer.disconnect();
    layout();
    sync();
  });
  highlight(available[0]);
  layout();
  observer.observe(root);
}
