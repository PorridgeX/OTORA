'use strict';

// In portrait the two existing shelf panels occupy the same space. Preserve
// both the discovery page and current queue slot when switching between them.
function portraitShelf() {
  const shelf = $('.shelf', surface);
  const header = $('.shelfHeader', shelf);
  const tab = document.createElement('button');
  tab.type = 'button';
  tab.className = 'previewTab';
  tab.textContent = '播放队列';
  tab.setAttribute('aria-controls', 'queuePreview');
  tab.setAttribute('aria-pressed', 'false');
  header.insertBefore(tab, $('.spacer', header));
  header.addEventListener('click', e => {
    const target = e.target.closest('button');
    if (!target || target.classList.contains('mini')) return;
    const preview = target === tab;
    shelf.classList.toggle('showPreview', preview);
    tab.setAttribute('aria-pressed', String(preview));
  });
}

portraitWindow.addEventListener('change', e => {
  if (view !== 'home' || !canMove()) return;
  for (const node of $$('.stage #press, .stage #focus, .shelf', surface)) {
    node.animate([{opacity: .2, translate: e.matches ? '0 10px' : '-10px 0'},
                  {opacity: 1, translate: '0 0'}], {duration: 340, easing: 'cubic-bezier(.2,.77,.2,1)'});
  }
});
