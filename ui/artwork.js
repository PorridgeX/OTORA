'use strict';

// Keep one decoded source for the active track. The player, background and
// colour picker all use the same crop, including the built-in 3 × 3 test sheet.
const Artwork = (() => {
  let current, target;
  async function decode(url, scene) {
    if (!url && scene < 0) return null;
    const image = new Image();
    // A hidden WebView2 may defer decode() until its next visible frame.
    // The canvas crop and palette sampler can draw as soon as load fires.
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error('Cover image failed to load'));
      image.src = url || 'covers.png';
    });
    if (url) return image;
    const tile = document.createElement('canvas');
    const w = image.naturalWidth / 3, h = image.naturalHeight / 3;
    tile.width = tile.height = Math.round(Math.min(w, h));
    tile.getContext('2d').drawImage(image, (scene % 3) * w, Math.floor(scene / 3) * h, w, h, 0, 0, tile.width, tile.height);
    return tile;
  }

  function present() {
    if (!target?.isConnected || !current?.source || target.dataset.id !== String(current.id)) return;
    if (target.firstElementChild !== current.source) target.replaceChildren(current.source);
  }
  function mount(element) {
    target = element;
    present();
  }

  // A blurred backdrop carries far less detail than a cover. Filter the
  // existing sample once instead of applying a screen-sized filter at 4K.
  function backdrop(entry = current) {
    const pixels = entry?.sample?.pixels;
    if (!pixels) return null;
    if (entry.backdrop) return entry.backdrop;
    const side = Math.sqrt(pixels.length / 4);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = side;
    const ctx = canvas.getContext('2d', {willReadFrequently: true});
    ctx.putImageData(new ImageData(pixels, side), 0, 0);
    ctx.filter = 'saturate(115%) blur(' + side * .044 + 'px)';
    ctx.globalCompositeOperation = 'copy';
    ctx.drawImage(canvas, 0, 0);
    entry.backdrop = canvas;
    return canvas;
  }

  function select(id, loadURL, scene = -1, handoff = null) {
    if (current && current.id === id && current.scene === scene) return current.ready;
    const entry = current = { id, scene, source: null, sample: null, pending: true };
    entry.ready = (async () => {
      try {
        if (id) entry.source = handoff?.source || await decode(await loadURL(), scene);
        if (current !== entry) return;
        if (entry.source) entry.sample = handoff?.sample || window.OtoraPalette.analyze(entry.source);
        if (handoff?.backdrop) entry.backdrop = handoff.backdrop;
      } catch (err) {
        console.warn('Cover unavailable', err);
      }
      if (current !== entry) return;
      entry.pending = false;
      if (canMove() && view === 'immersive') {
        listening.classList.add('changingArt');
        later('changingArt', () => listening.classList.remove('changingArt'), 700);
      }
      present();
      canvasDirty = true;
      syncAccent();
    })();
    return entry.ready;
  }
  return {
    select, mount, backdrop, decode,
    async readColors(url, scene = -1) {
      const image = await decode(url, scene);
      return window.OtoraPalette.analyze(image)?.colors ?? [];
    },
    reset() { current = null; },
    get pending() { return !!current?.pending; },
    get source() { return current?.source; },
    get accent() { return current?.sample?.color; },
    get colors() { return current?.sample?.colors ?? []; },
    get pixels() { return current?.sample?.pixels; },
    get brightness() { return current?.sample?.brightness ?? .4; },
  };
})();
