'use strict';

// PULSE is an optional lab skin, with the same playback clock as the score.
// Only the visible stage is allowed to ask for a local analysis or host GL.
const Pulse = (() => {
  const preference = 'otora.dev.pulse';
  let active = false, surface, canvas, renderer, retiring, id, pending, rhythm;
  let panorama = false, ready = false, dirty = true;
  let retryAnalysis = 0, misses = 0, wasWanted = false;
  let retryGraphics = 0, failures = 0, lost = false;
  let fallback, software, lastKick, lastSnare, previewState;
  const scenes = {space:'深空', field:'波场', rotor:'环阵', rift:'裂隙'};
  let scene = 'space', colors, palette, art, paletteId, previousFrame;
  let last = 0, position = 0, time = 0, shade, rest = 1, lastTick, bpm, label, bars;
  function restore() {
    if (cfg.lyricStyle === 'pulse') cfg.lyricStyle = 'ambient';
    if (!cfg.labPulse) return;
    try {
      if (localStorage.getItem(preference)) cfg.lyricStyle = 'pulse';
      const saved = localStorage.getItem(preference + '.scene');
      if (Object.hasOwn(scenes,saved)) scene = saved;
    } catch {}
  }
  function remember(style) {
    try {
      if (style !== 'pulse') localStorage.removeItem(preference);
      else if (cfg.labPulse) localStorage.setItem(preference,'1');
    } catch {}
  }
  function togglePanorama() {
    panorama = !panorama;
    syncPanorama();
  }
  function nextScene() {
    const choices = Object.keys(scenes);
    return choices[(choices.indexOf(scene)+1)%choices.length];
  }
  function syncScene() {
    const button = $('[data-act="pulseScene"]', listening);
    if (!button) return;
    $('span',button).textContent = scenes[scene];
    button.title = '当前为' + scenes[scene] + ' · 切换到' + scenes[nextScene()];
    button.setAttribute('aria-label',button.title);
  }
  function toggleScene() {
    if (!active) return;
    scene = nextScene();
    retryGraphics = 0;
    try { localStorage.setItem(preference + '.scene', scene); } catch {}
    syncScene();
    dirty = true;
  }
  // Sample once per artwork. Carry the outgoing light across track changes,
  // including when the new cover arrives after the track's display deadline.
  function tint(dt) {
    if (paletteId !== id || art !== Artwork.source) {
      if (Artwork.pending && colors) return;
      paletteId = id;
      art = Artwork.source;
      palette = PulsePalette.from(art,track);
      colors ??= palette.map(c => c.slice());
      const accent = palette[0].map(v => Math.round(88+167*v)).join(' ');
      document.body.style.setProperty('--pulse-tint','rgb('+accent+')');
      dirty = true;
    }
    const blend = canMove() ? 1-Math.exp(-dt*5.4) : 1;
    for (let i=0; i<3; i++) for (let j=0; j<3; j++) {
      const delta = palette[i][j]-colors[i][j];
      if (Math.abs(delta) > .001) {
        colors[i][j] += blend*delta;
        dirty = true;
      } else colors[i][j] = palette[i][j];
    }
  }
  function syncPanorama() {
    listening.classList.toggle('pulsePanorama', active && panorama);
    const button = $('[data-act="pulsePanorama"]', listening);
    if (!button) return;
    button.title = panorama ? '显示歌词' : '全景 · 隐藏歌词';
    button.setAttribute('aria-label',button.title);
    button.setAttribute('aria-pressed', String(panorama));
    button.classList.toggle('engaged',panorama);
    dirty = true;
  }
  function cancel() {
    retryAnalysis = misses = 0;
    if (!pending) return;
    const previous = pending;
    pending = null;
    api('pulse',{...previous, cancel:true}).catch(() => {});
  }
  function analyze(now) {
    if (ready || pending || !(id > 0) || track.online || now < retryAnalysis) return;
    const request = pending = {id,token: id + '-' + performance.timeOrigin + '-' + performance.now()};
    api('pulse',request).then(plan => {
      if (request !== pending || track?.id !== request.id) return;
      if (!plan?.envelope?.length) return;
      rhythm.setPlan(plan);
      ready = true;
      dirty = true;
    }).catch(() => {}).finally(() => {
      if (request !== pending) return;
      pending = null;
      // A pause, a track switch or GPU pressure can race the host. Keep
      // metering and retry transient misses without polling a bad file.
      if (!ready) retryAnalysis = performance.now()+Math.min(60000,750*3**Math.min(misses++,4));
    });
  }
  function dissolveFrame() {
    if (!canMove() || !surface.dataset.scene || (!renderer && !software)) return;
    const frame = document.createElement('canvas');
    frame.width = canvas.width;
    frame.height = canvas.height;
    try {
      renderer?.redraw();
      frame.getContext('2d').drawImage(fallback || canvas,0,0,frame.width,frame.height);
    } catch {
      return; // Loss of the old frame must not block mounting a new track.
    }
    previousFrame?.remove();
    previousFrame = frame;
    surface.append(frame);
    frame.animate([{opacity:1},{opacity:0}],{duration:520,easing:'ease-in-out'}).onfinish = () => {
      frame.remove();
      if (previousFrame === frame) previousFrame = null;
    };
  }
  function deferGraphics() {
    renderer?.release();
    renderer = null;
    retryGraphics = performance.now() + Math.min(30000, 650 * 2**Math.min(failures++,6));
    dirty = true;
  }
  function attachCanvas() {
    canvas?.remove();
    canvas = document.createElement('canvas');
    canvas.id = 'pulseCanvas';
    surface.prepend(canvas);
    lost = false;
    canvas.addEventListener('webglcontextlost',e => {
      e.preventDefault();
      if (e.target !== canvas) return;
      lost = true;
      deferGraphics();
    });
    canvas.addEventListener('webglcontextrestored',e => {
      if (e.target !== canvas) return;
      lost = false;
      retryGraphics = 0;
      dirty = true;
    });
  }
  function mount() {
    if (!surface) {
      surface = document.createElement('div');
      surface.className = 'pulseSurface';
      attachCanvas();
    }
    $('.lightLayer',listening).append(surface);
    const sleeve = $('#sleeve');
    let caption = $('.pulseCaption',sleeve);
    if (!caption) {
      caption = document.createElement('div');
      caption.className = 'pulseCaption';
      caption.innerHTML = '<span aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>PULSE<b></b>';
      sleeve.append(caption);
    }
    label = $('b',caption);
    bars = $$('i',caption);
    lastTick = bpm = undefined;
    if (id !== track?.id) {
      if (id != null) dissolveFrame();
      cancel();
      id = track?.id;
      rhythm = createPulseRhythm();
      ready = false;
      retryGraphics = 0;
      last = 0;
    }
    syncPanorama();
    syncScene();
  }
  function releaseFallback() {
    software?.release();
    fallback?.remove();
    software = fallback = null;
  }
  function suspend() {
    cancel();
    if (cfg.pureListening || document.hidden || !cfg.labPulse) stopPreview();
    if (!canvas) return;
    renderer?.release();
    releaseFallback();
    renderer = null;
    retryGraphics = failures = 0;
    previousFrame?.remove();
    previousFrame = null;
    canvas.width = canvas.height = 1;
    canvas.hidden = true;
    if (cfg.pureListening) {
      rhythm?.reset();
      ready = false;
    }
    last = 0;
    dirty = true;
  }
  function activate(on) {
    on = !!on && !!cfg.labPulse;
    if (on === active) return;
    active = on;
    document.body.classList.toggle('pulseView',on);
    clearTimeout(retiring);
    if (on) {
      mount();
    } else {
      cancel();
      listening.classList.remove('pulsePanorama');
      retiring = setTimeout(() => {
        suspend();
        surface?.remove();
        shade = undefined;
        colors = palette = paletteId = art = label = bars = null;
        document.body.style.removeProperty('--pulse-tint');
        id = rhythm = null;
      }, canMove() ? 650 : 0);
    }
  }
  function response(raw, palette, trackId) {
    const s = pulseResponse(raw, cfg.pulseKick, cfg.pulseSnare);
    s.colors = palette;
    s.rift = scene === 'rift';
    s.field = scene === 'field';
    s.space = scene === 'space';
    s.trackId = trackId;
    return s;
  }
  function paint(now, t) {
    if (!cfg.labPulse || cfg.pureListening) {
      cancel();
      return;
    }
    if (!canvas?.isConnected || !track || id !== track.id) return;
    const disabled = !cfg.spectrum || !cfg.motion;
    const wanted = playRequested(state);
    if (wanted && !wasWanted) retryAnalysis = misses = 0;
    wasWanted = wanted;
    if (disabled || analysisPaused() || visualsPaused()) cancel();
    // A paused view may already have a cached plan. Ask once, and defer
    // all retries until playback starts if the host returns an empty sheet.
    else if (wanted || !misses) analyze(now);
    const playing = !disabled && !visualsPaused() && !scrub && clockRunning(state);
    const dt = last ? clamp((now - last)/1000,.001,.1) : 1/60;
    tint(dt);
    const target = Number(!panorama && !!lyrics?.lines?.length);
    const sleeping = Number(!playing);
    const w = Math.round(innerWidth * devicePixelRatio), h = Math.round(innerHeight * devicePixelRatio);
    if (w < 1 || h < 1) return;
    if (retryGraphics && now >= retryGraphics) dirty = true;
    if (lost && now >= retryGraphics) attachCanvas();
    const resize = canvas.width !== w || canvas.height !== h;
    if (!dirty && !resize && !playing && lastKick === cfg.pulseKick && lastSnare === cfg.pulseSnare &&
        rest === sleeping && shade === target &&
        (disabled || visualsPaused() || t === position)) return;
    if (resize) { canvas.width=w; canvas.height=h; }
    const approach = (value, goal, rate) => {
      if (value == null || !cfg.motion || Math.abs(goal-value)<.001) return goal;
      return value + (goal-value)*(1-Math.exp(-dt*rate));
    };
    shade = approach(shade,target,7);
    rest = approach(rest,sleeping,4.5);
    if (!last || Math.abs(t-position) > .34 || scrub) time = t;
    else if (playing) time += Math.max(0,t-position);
    last = now;
    position = t;
    dirty = false;
    const raw = rhythm.sample(t,state.spectrum,state.peak,playing,dt);
    lastKick = cfg.pulseKick;
    lastSnare = cfg.pulseSnare;
    const s = response(raw, colors, id);
    if (s.bpm !== bpm) {
      bpm = s.bpm;
      label.textContent = bpm ? Math.round(bpm) + ' BPM' : '';
    }
    if (lastTick == null || now-lastTick>32) {
      lastTick = now;
      const levels = [s.kick,s.bass,s.mid,s.high,s.hat];
      bars.forEach((bar,i) => bar.style.scale = '1 ' + (.18+.82*levels[i]).toFixed(2));
    }
    if (surface.dataset.scene !== scene) {
      if (!resize) dissolveFrame();
      surface.dataset.scene = scene;
    }
    if (now >= retryGraphics) {
      try {
        renderer ??= createPulseScene(canvas);
        if (renderer) {
          renderer.render(s,time,shade,rest);
          retryGraphics = failures = 0;
          if (fallback) releaseFallback();
        } else deferGraphics();
      } catch(error) {
        console.warn('PULSE',error);
        deferGraphics();
      }
    }
    canvas.hidden = !renderer;
    if (!renderer) {
      if (!fallback) {
        fallback = document.createElement('canvas');
        surface.append(fallback);
        software = createPulseFallback(fallback);
      }
      // Bound software rasterization during driver recovery, including
      // high-DPI desktops. Restore native resolution with the GL scene.
      const scale = Math.min(1,1280/Math.max(w,h));
      const fw = Math.max(1,Math.round(w*scale)), fh = Math.max(1,Math.round(h*scale));
      if (fallback.width !== fw || fallback.height !== fh) {
        fallback.width = fw;
        fallback.height = fh;
      }
      if (software) software.render(s,time,shade,rest);
      else surface.style.setProperty('--impact',s.kick.toFixed(2));
    }
    // Copy before WebGL discards its drawing buffer. Never run a second
    // scene, detector or analysis request over an active playing stage.
    if (playing) previewState?.mirror(now,fallback || canvas);
  }
  function stopPreview() {
    previewState?.dispose();
    previewState = null;
  }
  function preview(panel) {
    const sample = $('#pulsePreview',panel);
    if (!sample || !cfg.labPulse || cfg.pureListening || document.hidden) return stopPreview();
    if (previewState?.sample === sample) return;
    stopPreview();
    const ctx = sample.getContext('2d',{alpha:false});
    if (!ctx) return;
    const mask = $('#mask');
    let visible = false, frame, clock, buffer, engine, retry = 0;
    let lastDraw = 0, sourceId, artwork, artworkId, hues, revision, seconds = 0;
    const bins = new Float32Array(64);
    // Alternating visual cues only. Never touch playback or request a file
    // analysis just to show a miniature in appearance settings.
    const demo = {hits:Array.from({length:64},(_,i) =>
      [i*.25, i%4===0 ? 1 : 0, i%4===2 ? .88 : 0, i%2 ? .68 : .2])};
    function releaseEngine() {
      engine?.release();
      if (buffer) {
        // Repeated visits must not leave orphaned WebGL contexts around
        // long enough for the browser to evict the main lyrics canvas.
        const gl = buffer.getContext('webgl2');
        if (gl && !gl.isContextLost()) gl.getExtension('WEBGL_lose_context')?.loseContext();
      }
      buffer = engine = null;
      retry = 0;
    }
    function release() {
      releaseEngine();
      clock = hues = null;
      lastDraw = 0;
      revision = null;
    }
    function due(now, key, still) {
      const w = sample.clientWidth, h = sample.clientHeight;
      if (!w || !h) return false;
      const ratio = Math.min(devicePixelRatio,640/w,360/h);
      const px = Math.max(1,Math.round(w*ratio)), py = Math.max(1,Math.round(h*ratio));
      if (sample.width !== px || sample.height !== py) {
        sample.width = px;
        sample.height = py;
        lastDraw = 0;
      }
      const next = [key,track?.id,scene,cfg.pulseKick,cfg.pulseSnare,still].join('/');
      if (lastDraw && revision === next && artwork === Artwork.source &&
          (still || now-lastDraw < (reduceGraphics() ? 99 : 32))) return false;
      revision = next;
      return true;
    }
    function mirror(now, source) {
      if (!visible) return;
      if (engine) release();
      if (!due(now,'mirror',false)) return;
      ctx.drawImage(source,0,0,sample.width,sample.height);
      lastDraw = now;
      artwork = Artwork.source;
    }
    function draw(s,t,now) {
      if (!retry) {
        try {
          buffer ??= document.createElement('canvas');
          if (buffer.width !== sample.width || buffer.height !== sample.height) {
            buffer.width = sample.width;
            buffer.height = sample.height;
          }
          engine ??= createPulseScene(buffer);
          if (engine && !buffer.getContext('webgl2').isContextLost()) {
            engine.render(s,t,0,0);
            ctx.drawImage(buffer,0,0);
            return;
          }
        } catch (error) {
          console.warn('PULSE preview',error);
        }
        releaseEngine();
        retry = now + 5000;
      }
      engine ??= createPulseFallback(sample);
      engine?.render(s,t,0,0);
    }
    function tick(now) {
      if (!sample.isConnected || panel.hidden || mask?.hidden || document.hidden ||
          !cfg.labPulse || cfg.pureListening) return stopPreview();
      frame = requestAnimationFrame(tick);
      const still = !cfg.motion || !cfg.spectrum || visualsPaused();
      const live = track && clockRunning(state) && !scrub && !still;
      if (live && active && id === track.id && canvas?.isConnected) return;
      const key = live ? track.id : still ? 'still' : 'demo';
      if (retry && now >= retry && !still) releaseEngine();
      if (!due(now,key,still)) return;
      const dt = lastDraw ? clamp((now-lastDraw)/1000,.001,.15) : 1/60;
      if (!clock || key !== sourceId) {
        clock = createPulseRhythm();
        if (!live) clock.setPlan(demo);
        seconds = 0;
      } else if (!still) seconds += dt;
      if (!hues || artwork !== Artwork.source || artworkId !== track?.id) {
        artwork = Artwork.source;
        artworkId = track?.id;
        hues = PulsePalette.from(artwork,track);
      }
      sourceId = key;
      lastDraw = now;
      const t = live ? currentTime() : seconds;
      if (!live) {
        for (let i=0; i<64; i++) bins[i] = .42+.16*Math.sin(.37*i+t)+.11*Math.cos(.62*i-t*.7);
      }
      const raw = clock.sample(live?t:t%16,live?state.spectrum:bins,live?state.peak:.38,true,dt);
      draw(response(raw,hues,key),t,now);
    }
    const observer = new IntersectionObserver(entries => {
      const entry = entries.at(-1);
      if (!entry || previewState?.sample !== sample) return;
      const next = entry.isIntersecting && entry.intersectionRatio > 0;
      if (visible === next) return;
      visible = next;
      if (visible) frame = requestAnimationFrame(tick);
      else {
        cancelAnimationFrame(frame);
        release();
        sample.width = sample.height = 1;
      }
    }, {root:panel, threshold:[0,.001]});
    function dispose() {
      observer.disconnect();
      cancelAnimationFrame(frame);
      document.removeEventListener('visibilitychange',stopPreview);
      release();
      sample.width = sample.height = 1;
    }
    previewState = {sample,mirror,dispose};
    document.addEventListener('visibilitychange',stopPreview);
    observer.observe(sample);
  }
  return {restore,remember,mount,activate,suspend,paint,togglePanorama,toggleScene,preview,stopPreview,
    get active(){return active;}};
})();
