'use strict';

// The same native range is always inline in landscape. In portrait, the
// button, the gap and the flyout share a single pointer boundary.
function bindDeckVolume() {
  const group = $('#volumeControl'), volume = $('#volume');
  bindVolumeRange(group, volume, renderDue);
  const open = () => {
    if (portraitWindow.matches) group.classList.add('open');
  };
  const leave = () => {
    if (!group.matches(':hover') && !volume.matches(':active')) group.classList.remove('open');
  };
  group.addEventListener('pointerenter', open);
  group.addEventListener('pointerleave', leave);
  group.addEventListener('focusin', e => {
    if (e.target.matches(':focus-visible')) open();
  });
  group.addEventListener('focusout', e => {
    if (!group.contains(e.relatedTarget)) leave();
  });
  volume.addEventListener('keydown', e => {
    if (e.key.startsWith('Arrow') || ['Home','End','PageUp','PageDown'].includes(e.key)) open();
  });
  for (const event of ['pointerup', 'pointercancel'])
    volume.addEventListener(event, () => requestAnimationFrame(leave));
  portraitWindow.addEventListener('change', () => {
    group.classList.remove('open');
    updateButtons();
  });
}

(() => {
  // Use the original commands, including their current fullscreen action.
  $('#tools').insertAdjacentHTML('afterend', btn('portraitTools', 'ellipsis', '更多工具', '', 21));
  const more = $('[data-act=portraitTools]'), menu = $('#menu');
  more.setAttribute('aria-controls', 'menu');
  more.ariaExpanded = 'false';
  const dismissed = new MutationObserver(() => {
    more.ariaExpanded = 'false';
    dismissed.disconnect();
  });
  actions.portraitTools = (button, _track, _key, event) => {
    if (more.ariaExpanded === 'true') return;
    const tools = [['eq', 'sliders-vertical'], ['settings', 'settings'],
      ['win.fullscreen', state.fullscreen ? 'minimize' : 'maximize']];
    pop(button, tools.map(([action, glyph]) => {
      const target = $('#bar [data-act="' + action + '"]');
      return [glyph, target.title, () => target.click()];
    }));
    more.ariaExpanded = 'true';
    dismissed.observe(menu, {attributes: true, attributeFilter: ['hidden'], childList: true});
    if (!event?.detail) $('button', menu).focus({preventScroll: true});
  };

  // Reflow once at the aspect-ratio boundary. Keep the controls mounted,
  // and use distances from the bottom to bound travel during a Windows snap.
  let portrait = portraitWindow.matches;
  let anchors = new Map();
  const motions = new Set();
  function enter(node, x, y, delay = 0) {
    if (!node?.offsetWidth) return;
    const effect = node.animate([
      {translate: x + 'px ' + y + 'px', opacity: .12},
      {translate: '0 0', opacity: 1},
    ], {duration: 340, easing: 'cubic-bezier(.2,.77,.2,1)', delay, fill: 'backwards'});
    motions.add(effect);
    effect.onfinish = effect.oncancel = () => motions.delete(effect);
  }
  const layout = new ResizeObserver(() => {
    if (more.ariaExpanded === 'true' && !more.offsetWidth) hide('#menu');
    const changed = portrait !== portraitWindow.matches;
    portrait = portraitWindow.matches;
    if (changed) {
      for (const motion of motions) motion.cancel();
      if (view === 'immersive' && !browsingLyrics) scrollLine(true);
    }
    const animate = changed && window.otoraReady && canMove();
    const next = new Map();
    for (const node of $$('#deckTrack, #transport, #seek, #utility button')) {
      if (!node.offsetParent) continue;
      const x = (node.offsetLeft + node.offsetWidth / 2) / innerWidth;
      const y = node.offsetTop + node.offsetHeight / 2 - node.offsetParent.clientHeight;
      next.set(node, {x, y});
      const old = anchors.get(node);
      if (animate && old) {
        const dx = clamp((old.x - x) * innerWidth, -36, 36);
        const dy = clamp(old.y - y, -28, 28);
        enter(node, dx, dy, node.id === 'transport' ? 0 : 32);
      }
    }
    anchors = next;
    if (!animate) return;
    enter(nav, 0, portrait ? -10 : 10);
    if (view === 'immersive' && !transition) {
      enter($('#verses'), portrait ? 24 : -24, 0);
      if (!portrait) enter($('#sleeve'), -18, 0, 32);
    } else if (view !== 'immersive') enter($('.content', surface), 0, portrait ? 12 : -12);
  });
  for (const node of $$('#deck, #seek, #transport')) layout.observe(node);
})();
