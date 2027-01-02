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
    syncPrint();
  }

  // Keep the palette sampler and the flying square small. Upgrade only the
  // large, visible print, after the user has settled on a song. An old host
  // may just return the original thumbnail, which is already on screen.
  function syncPrint() {
    const entry = current;
    if (!cfg || !entry) return;
    const needsPoster = () => widePoster.matches && !artHidden && !cfg.pureListening &&
      (view === 'home' || (view === 'immersive' && cfg.lyricStyle === 'classic')) &&
      Math.max(innerWidth * .66, innerHeight * .82) * devicePixelRatio > 760;
    if (!needsPoster()) {
      const release = () => {
        entry.print = null;
        for (const layer of $$('.printHD', main)) layer.remove();
      };
      clearTimeout(timers.printCover);
      // Keep the outgoing print intact through the page or mode dissolve.
      if (!artHidden && widePoster.matches && !cfg.pureListening) later('printCover', release, 620);
      else release();
      return;
    }
    clearTimeout(timers.printCover);
    if (!(entry.id > 0) || !(entry.source instanceof HTMLImageElement) ||
        Math.max(entry.source.naturalWidth, entry.source.naturalHeight) < 760) return;
    const active = () => current === entry && entry.id === track?.id && needsPoster();
    const show = request => request.then(poster => {
      if (!poster || entry.print !== request || !active()) return;
      const holders = [target, $('.scorePaper .printSource', listening)];
      for (const holder of holders) {
        if (!holder?.isConnected || holder.querySelector('.printHD') ||
            (holder === target ? holder.dataset.id !== String(entry.id) :
              listening.dataset.track !== String(entry.id))) continue;
        const layer = poster.cloneNode();
        layer.className = 'printHD';
        holder.insertBefore(layer, holder.querySelector(':scope > :is(.departingArt,.mixIncoming)'));
      }
    });
    if (entry.print) {
      show(entry.print);
      return;
    }
    later('printCover', () => {
      if (!active() || reduceGraphics() || visualsPaused()) return;
      entry.print = (async () => {
        const data = await api('covers', {ids:[entry.id], big:true, poster:true});
        const url = data[entry.id];
        if (!url || url === entry.source.src || current !== entry) return;
        const poster = await decode(url);
        if (poster.naturalWidth > entry.source.naturalWidth || poster.naturalHeight > entry.source.naturalHeight)
          return poster;
      })().catch(() => null);
      show(entry.print);
    }, 430);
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
    select, mount, syncPrint, backdrop, decode,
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
