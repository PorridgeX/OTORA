'use strict';

// Preserve the existing WebView's glass tuning while the lab is disabled.
const LiquidGlass = (() => {
  const preference = 'otora.dev.liquidLyrics';
  const settingsKey = 'otora.dev.liquidAppearance';
  const controls = {
    clarity: ['曲绘占比', 0, 100],
    brightness: ['背景亮度', 50, 130],
    refraction: ['边缘折射', 0, 180],
    shine: ['玻璃高光', 0, 180],
    motion: ['动态幅度', 0, 150],
  };
  const tuning = {};
  let settingsRevision = 0;
  function tune(values, save = true) {
    for (const [key, [, low, high]] of Object.entries(controls)) {
      tuning[key] = Number.isFinite(values?.[key]) ? clamp(values[key], low, high) : 100;
    }
    tuning.hideTrackInfo = values?.hideTrackInfo === true;
    document.body.classList.toggle('liquidHideTrackInfo', tuning.hideTrackInfo);
    changed = true;
    settingsRevision++;
    if (save) {
      try { localStorage.setItem(settingsKey, JSON.stringify(tuning)); } catch {}
    }
  }
  let active = false, surface, canvas, sleeve, bar, deck, events, cleanup;
  let poster, request, fallback;
  let time = 0, last = 0, speed = 0, energy = 0, pressed = false;
  let lastPalette, changed = true, barOpacity;
  const rest = [.34, .35], target = [...rest];
  const spring = value => ({value, velocity: 0});
  const x = spring(rest[0]), y = spring(rest[1]), force = spring(0);
  const roll = spring(0), pitch = spring(0);
  const empty = [];

  function restore() {
    if (cfg.lyricStyle === 'liquid') cfg.lyricStyle = 'ambient';
    if (!cfg.labLiquid) return;
    let settings;
    try {
      if (localStorage.getItem(preference) === '1') cfg.lyricStyle = 'liquid';
      settings = JSON.parse(localStorage.getItem(settingsKey));
    } catch { /* A temporary WebView profile can deny storage. */ }
    tune(settings, false);
  }
  function remember(style) {
    try {
      if (style !== 'liquid') localStorage.removeItem(preference);
      else if (cfg.labLiquid) localStorage.setItem(preference, '1');
    } catch {}
  }
  function trackTools(t) {
    const heart = t.online ? '' : btn('heart', 'heart', t.favorite ? '取消喜欢' : '我喜欢',
      'nowlike' + (t.favorite ? ' liked' : ''), 19, t.favorite);
    return '<div class="liquidTrackTools">' + heart + btn('trackMenu', 'ellipsis', '曲目选项', '', 21) + '</div>';
  }
  // The normal cover is available first. Upgrade only the current poster
  // without disturbing the shared thumbnail, color sampler or playback.
  function updatePoster(source) {
    if (request && request.source === source && request.generation === artGeneration) return;
    poster = source;
    changed = true;
    const ticket = request = {source, generation: artGeneration};
    const id = track?.id;
    if (!(id > 0) || !(source instanceof HTMLImageElement)) return;
    const current = () => request === ticket && track?.id === id && ticket.generation === artGeneration;
    later('liquidPoster', async () => {
      if (!current()) return;
      try {
        const data = await api('covers', {ids:[id], big:true, liquid:true});
        if (!current() || !data[id] || source.currentSrc === data[id]) return;
        const full = await Artwork.decode(data[id]);
        if (current()) {
          poster = full;
          changed = true;
        }
      } catch { /* Leave the already decoded cover in place. */ }
    }, 260);
  }
  function fallbackPoster(art) {
    if (!art || fallback?.source === art) return;
    const image = document.createElement('canvas');
    image.width = art.naturalWidth || art.width;
    image.height = art.naturalHeight || art.height;
    image.className = 'liquidPoster';
    image.getContext('2d').drawImage(art, 0, 0);
    fallback?.remove();
    fallback = image;
    fallback.source = art;
    surface.prepend(image);
  }
  function mount(changingTrack = false) {
    if (!surface) {
      surface = document.createElement('div');
      surface.className = 'liquidSurface';
      canvas = document.createElement('canvas');
      canvas.id = 'liquidCanvas';
      surface.append(canvas);
      canvas.addEventListener('webglcontextlost', () => { changed = true; });
      canvas.addEventListener('webglcontextrestored', () => { changed = true; });
    }
    // Reuse the optical field across track changes, including a gapless mix.
    $('.lightLayer', listening).append(surface);
    sleeve = $('#sleeve');
    changed = true;
    if (changingTrack && canMove() && !document.body.classList.contains('lyricsIdle')) {
      $('.liquidTrackTools', sleeve)?.animate([{opacity: 0, translate:'0 9px'}, {opacity: 1, translate:'none'}], coverTiming);
    }
  }
  function suspend() {
    if (!canvas) return;
    clearTimeout(timers.liquidPoster);
    poster = request = null;
    fallback?.remove();
    fallback = null;
    LiquidScene.release();
    canvas.width = canvas.height = 1;
    canvas.hidden = true;
    document.body.classList.remove('liquidOptics');
    changed = true;
  }
  function point(event) {
    if (!event.isPrimary) return;
    target[0] = clamp(event.clientX / innerWidth);
    target[1] = clamp(event.clientY / innerHeight);
    if (event.type === 'pointerdown' && event.button === 0) {
      pressed = true;
      // Even a tap shorter than a frame imparts momentum.
      if (canMove()) force.velocity = 14;
    }
  }
  // One moving pool of light per control group. Retarget the same highlight
  // between adjacent buttons so the light keeps moving across the gap.
  function highlight(event) {
    const button = event.target.closest?.('#nav button, #transport button, .lyricActions button');
    if (!button || !canMove()) return;
    const row = button.parentElement;
    row.style.setProperty('--shine-x', (button.offsetLeft + button.offsetWidth / 2) + 'px');
    row.style.setProperty('--shine-width', button.offsetWidth + 'px');
  }
  function release() { pressed = false; }
  function leave() {
    release();
    [target[0], target[1]] = rest;
  }
  function activate(on) {
    if (active === on) return;
    active = on;
    clearTimeout(cleanup);
    const body = document.body;
    body.classList.toggle('liquidMorph', canMove());
    body.classList.toggle('liquidView', on);
    if (on) {
      bar = $('#bar');
      deck = $('#deck');
      mount();
      events = new AbortController();
      const opts = {capture: true, passive: true, signal: events.signal};
      for (const name of ['pointermove', 'pointerdown']) window.addEventListener(name, point, opts);
      window.addEventListener('pointerover', highlight, opts);
      for (const name of ['pointerup', 'pointercancel']) window.addEventListener(name, release, opts);
      window.addEventListener('blur', leave, opts);
      document.documentElement.addEventListener('pointerleave', leave, opts);
      last = 0;
    } else {
      events.abort();
      request = null;
      clearTimeout(timers.liquidPoster);
      leave();
    }
    // Leave the last frame in place through an exit or an interrupted
    // transition. A reversal can reuse both its texture and momentum.
    cleanup = setTimeout(() => {
      body.classList.remove('liquidMorph');
      if (!active) {
        suspend();
        surface.remove();
        sleeve = null;
      }
      indicate();
      waveDirty = true;
    }, canMove() ? 650 : 0);
  }

  // Damped, sub-stepped springs retain velocity when the pointer reverses.
  function chase(s, goal, dt, stiffness, damping) {
    for (let t = dt; t > 0; t -= 1/120) {
      const h = Math.min(t, 1/120);
      s.velocity += ((goal - s.value) * stiffness - damping * s.velocity) * h;
      s.value += s.velocity * h;
    }
    if (Math.abs(goal - s.value) < .0002 && Math.abs(s.velocity) < .001) {
      s.value = goal;
      s.velocity = 0;
    }
    return s.value;
  }
  function lens(el) {
    const r = el.getBoundingClientRect();
    return [r.left, r.top, r.width, r.height, Math.min(r.height/2, parseFloat(getComputedStyle(el).borderRadius))];
  }
  function tilt(dt, still) {
    const r = $('.seat', sleeve).getBoundingClientRect();
    const u = (target[0] * innerWidth - r.left) / r.width - .5;
    const v = (target[1] * innerHeight - r.top) / r.width - .5;
    const strength = !r.width || still ? 0 : clamp(2 - Math.hypot(u, v) * 2) * tuning.motion / 100;
    const rx = chase(roll, strength ? 9 * u * strength : 0, dt, 175, 19);
    const ry = chase(pitch, strength ? -9 * v * strength : 0, dt, 175, 19);
    sleeve.style.setProperty('--tilt-x', ry.toFixed(3) + 'deg');
    sleeve.style.setProperty('--tilt-y', rx.toFixed(3) + 'deg');
    sleeve.style.setProperty('--glint-x', (34 + rx * 10).toFixed(2) + '%');
    sleeve.style.setProperty('--glint-y', (26 - ry * 9).toFixed(2) + '%');
  }
  function paint(now) {
    if (cfg.pureListening || !canvas?.isConnected) return;
    const dt = last ? clamp((now - last) / 1000, 0, .075) : 1/60;
    last = now;
    const still = !canMove() || visualsPaused();
    const live = !still && cfg.spectrum && playRequested(state);
    const level = live ? clamp(state.peak || 0) * tuning.motion / 100 : 0;
    speed += (Number(live) - speed) * (1 - Math.exp(-dt * (live ? 3.2 : 2.6)));
    energy += (level - energy) * (1 - Math.exp(-dt * (level > energy ? 9 : 3)));
    if (!still && speed > .001) time += dt * speed * tuning.motion / 100;
    const pointer = [chase(x, still ? rest[0] : target[0], dt, 145, 19),
      chase(y, still ? rest[1] : target[1], dt, 145, 19)];
    const pressure = clamp(chase(force, Number(pressed && !still), dt, 320, 23));
    const mix = visual.mix;
    const incoming = mix?.amount > .45 && mix.source;
    if (!Artwork.pending && !incoming) updatePoster(Artwork.source);
    const colors = incoming && mix.sample ? mix.sample.colors : Artwork.colors;
    if (!Artwork.pending || colors?.length) lastPalette = colors?.length ? colors : empty;
    const moving = !still && ((speed > .001 && tuning.motion) || energy > .001 ||
      x.velocity || y.velocity || force.velocity || pitch.velocity || roll.velocity);
    const opacity = Number(getComputedStyle(deck).opacity);
    if (!moving && !changed && !canvasDirty && !LiquidScene.transitioning &&
        barOpacity === opacity && !document.body.classList.contains('liquidMorph')) return;
    barOpacity = opacity;
    changed = false;
    const top = lens(bar), bottom = lens(deck);
    const art = incoming || poster;
    const ok = LiquidScene.render(canvas, {
      time, energy, pointer, pressure, palette: lastPalette, top, bottom, still, tuning, artwork: art,
      width: innerWidth, height: innerHeight, visibility: opacity,
    });
    canvas.hidden = !ok;
    if (ok || !art) {
      fallback?.remove();
      fallback = null;
    } else {
      fallbackPoster(art);
      fallback.style.opacity = tuning.clarity / 100;
      fallback.style.filter = 'brightness(' + tuning.brightness + '%)';
    }
    document.body.classList.toggle('liquidOptics', ok);
    tilt(dt, still);
    surface.style.setProperty('--rest-dim', cfg.ambientDimming && cfg.spectrum && !still ? .18 * (1 - speed) : 0);
  }
  // The preferences panel can sit over a live score. Its miniature has a
  // private context, allocated only when this section scrolls into view.
  let disposePreview;
  function stopPreview() {
    disposePreview?.();
    disposePreview = null;
  }
  function preview(panel) {
    stopPreview();
    const holder = $('#liquidPreview', panel);
    if (!holder || cfg.pureListening) return;
    holder.hidden = false;
    const notice = $('#liquidFallback', panel);
    notice.hidden = true;
    const scene = createLiquidScene(), sample = $('canvas', holder);
    const mask = $('#mask');
    let frame, visible = false, lastDraw = 0, revision, artwork, example, stationary;
    let cursor = null, seconds = 0;
    const observer = new IntersectionObserver(entries => {
      visible = entries.at(-1).isIntersecting;
      lastDraw = 0;
    }, {root: panel});
    observer.observe(holder);
    sample.onpointermove = e => { cursor = [e.offsetX/sample.clientWidth, e.offsetY/sample.clientHeight]; };
    sample.onpointerleave = () => { cursor = null; };
    if (!Artwork.source) Artwork.decode(null, 1).then(image => { example = image; }).catch(() => {});
    function tick(now) {
      if (!holder.isConnected || panel.hidden || mask.hidden || document.hidden) return stopPreview();
      frame = requestAnimationFrame(tick);
      if (!visible) return;
      const still = !canMove() || visualsPaused();
      const image = Artwork.source || example;
      if (lastDraw && revision === settingsRevision && image === artwork && still === stationary &&
          (still || now - lastDraw < 32)) return;
      const w = sample.clientWidth, h = sample.clientHeight;
      if (!w || !h) return;
      if (!still && lastDraw) seconds += Math.min(now - lastDraw, 80) * tuning.motion / 100000;
      lastDraw = now;
      revision = settingsRevision;
      artwork = image;
      stationary = still;
      const pointer = still ? [.3,.78] : cursor || [.5 + .38*Math.sin(seconds), .8];
      const ok = scene.render(sample, {
        time:seconds, energy:.15, pointer, pressure:Number(!still && sample.matches(':active')),
        palette:Artwork.colors, artwork, tuning, still, width:w, height:h,
        top:[0,0,0,0,0], bottom:[10,h-38,w-20,30,14],
      });
      if (!ok) {
        holder.hidden = true;
        notice.hidden = false;
        stopPreview();
      }
    }
    disposePreview = () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      sample.onpointermove = sample.onpointerleave = null;
      scene.release();
    };
    frame = requestAnimationFrame(tick);
  }

  return {restore, remember, trackTools, activate, mount, suspend, paint, tune, controls, tuning, preview, stopPreview,
    get active() {return active;}};
})();
