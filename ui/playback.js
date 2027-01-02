'use strict';

let commandNo = 0;
async function command(op, p = {}, replaceQueue = op === 'start' || op === 'playArtist' || op === 'playAlbum') {
  const n = ++commandNo, revision = windowRevision, activity = activityRevision;
  pendingCommand++;
  try {
    const s = await api(op, p);
    if (s && n === commandNo) {
      // A new selection can replace the rest of the queue without changing its size or cursor.
      const sameSlot = s.index === state.index && s.count === state.count && s.track?.id === track?.id;
      applyStatus(s, revision, replaceQueue, activity);
      if (op === 'start' && sameSlot) renderDeskQueue();
    }
  } finally {
    pendingCommand--;
  }
}
function control(action, value) {
  if (!track && !summary.stats.tracks) return openImport();
  if (!track && ['play', 'toggle'].includes(action)) return play();
  return command('control', { action, value });
}
// Only detail views have a singular scope. The artists filter and album
// overview (albumGroups) still start regular queues.
function playbackCollection(opts) {
  return opts?.artist ? 'artist' : opts?.album ? 'album' : '';
}
function play(id, opts = {}, random = false, ordered = false) {
  if (id && tracks.get(id)?.missing) return notify('文件不在原位置，请检查所在磁盘');
  const collection = playbackCollection(opts);
  if (collection) {
    const op = collection === 'artist' ? 'playArtist' : 'playAlbum';
    return command(op, random ? { id, opts, random } : { id, opts });
  }
  // The backend knows how many results are actually playable. A single
  // result keeps both the original queue and its shuffle setting.
  return command('start', { id, opts, random, ordered });
}
let simplePlayback = false;
function syncListeningMode() {
  if (simplePlayback === !!cfg.pureListening) return;
  simplePlayback = !!cfg.pureListening;
  if (simplePlayback) {
    scrubTrail = hoverTrail = seekGlow = paintedFill = hoverPreview = null;
    waveLights.clear();
    visual.waveFrom = samples = [];
    visual.buffered = null;
    setLyricTempo(null);
    // Clear the last live spectrum once, including the hidden player.
    for (const canvas of $$('#meter, #field')) {
      canvas.width = canvas.height = 1;
      meterRows.delete(canvas);
    }
  } else if (track) {
    loadTrackWave(track.id);
  }
}
async function loadTrackWave(id, previousWave = samples) {
  if (cfg.pureListening) return;
  const wave = await api('wave', { id, withTempo: true });
  if (cfg.pureListening) return;
  const a = Array.isArray(wave) ? wave : wave.samples;
  if (track?.id !== id || (id < 0 && !a.length && samples.length && visual.buffered === id)) return;
  setLyricTempo(wave.bpm);
  visual.buffered = a.length ? id : null;
  visual.waveFrom = canMove() ? previousWave : [];
  samples = a;
  canvasDirty = true;
  visual.settled = false;
  visual.waveStart = performance.now();
}

// The queue and lyric clock still belong to the outgoing song. Stage a
// single local cover without changing Artwork, selecting a row or seeking.
async function stageMixCover(mix) {
  try {
    const url = await largeCoverURL(mix.to);
    if (visual.mix !== mix) return;
    const source = await Artwork.decode(url, summary.scenes.indexOf(mix.to));
    if (visual.mix !== mix || !source) return;
    mix.source = source;
    syncSmartMix();
  } catch { /* A missing cover must not interrupt playback. */ }
}

function mixLayer(holder, source, amount) {
  if (!holder || !source) return;
  let layer = $(':scope > .mixIncoming', holder);
  if (!layer) {
    layer = source.cloneNode();
    if (source instanceof HTMLCanvasElement) layer.getContext('2d').drawImage(source, 0, 0);
    layer.className = 'mixIncoming';
    layer.setAttribute('aria-hidden', 'true');
    layer.draggable = false;
    holder.append(layer);
  }
  layer.style.setProperty('--mix-opacity', amount);
}

function syncSmartMix() {
  const current = visual.mix, incoming = state?.mix;
  if (!current && !incoming) return;
  const to = cfg.smartMix && !cfg.pureListening && canMove() && !visualsPaused() && incoming?.next?.id;
  if (current && (current.from !== track?.id || current.to !== to)) {
    visual.mix = null;
    visual.settled = false;
    canvasDirty = true;
    // A normal handoff replaces these nodes in changeTrack/deckTrack.
    // Retain the final composite until that swap, avoiding a one-frame flash.
    if (track?.id === current.to) return current;
    $$('.mixIncoming').forEach(el => el.remove());
    for (const el of $$('.mixOutgoing')) {
      el.classList.remove('mixOutgoing');
      el.style.removeProperty('--mix-opacity');
    }
  }
  if (!to || !track || to === track.id) return;
  if (!visual.mix) {
    visual.mix = {from: track.id, to};
    stageMixCover(visual.mix);
  }
  const mix = visual.mix;
  const smooth = t => t * t * (3 - 2 * t);
  mix.amount = smooth(clamp(incoming.progress));
  const ink = 1 - .94 * smooth(clamp((incoming.progress - .36) / .64));
  for (const el of $$('#focus h1, #focus .credit, #focus .format, .cueLink, #sleeve h1, #sleeve p, #sleeve .recordLabel, #deckTrack > span:last-child, #verses, .cueRail')) {
    el.classList.add('mixOutgoing');
    el.style.setProperty('--mix-opacity', ink);
  }
  if (!mix.source) return;
  for (const holder of $$('.art.large, #deckTrack .art, #backprint, .scorePaper .printSource'))
    mixLayer(holder, mix.source, mix.amount);
  if (view === 'immersive' && cfg.lyricStyle !== 'classic') {
    mix.sample ??= OtoraPalette.analyze(mix.source);
    mix.palette ??= AmbientLight.palette(mix.sample?.pixels);
    mixLayer($('.lightLayer .printSource'), Artwork.backdrop(mix), mix.amount);
    visual.settled = false;
  }
}

function applyStatus(s, revision = windowRevision, replaceQueue = false, activity = activityRevision) {
  if (!s) return;
  const prev = state;
  if ((revision !== windowRevision || windowPending) && prev) {
    s.fullscreen = prev.fullscreen;
    s.maximized = prev.maximized;
  }
  const now = performance.now();
  const sameTrack = track?.id === s.track?.id && prev?.index === s.index;
  if (!sameTrack || !!prev?.queueFinished !== !!s.queueFinished) {
    endGlowAt = s.queueFinished && canMove() ? now : -Infinity;
    waveDirty = true;
  }
  if (!sameTrack) {
    cancelScrub();
    scrubTrail = hoverTrail = seekGlow = paintedFill = hoverPreview = null;
    pendingSeek = null;
  }
  // A delayed poll can trail the animation clock by a few milliseconds. Hold
  // the last frame until audio catches up, but honor explicit seeks and loops.
  clockFloor = sameTrack && clockRunning(prev) && clockRunning(s) && !pendingCommand && s.position >= prev.position
    ? playbackTime(now)
    : 0;
  state = s;
  if (activity === activityRevision) syncActivity(s);
  if (cfg.pureListening && (!clockRunning(prev) || !clockRunning(s))) requestPaint(true);
  if (!!prev?.gpuBusy !== !!s.gpuBusy) syncRenderBudget();
  if (s.mini) syncMini(s.mini);
  const heartChanged = sameTrack && track && track.favorite !== s.track.favorite;
  const albumChanged = track?.albumKey !== s.track?.albumKey;
  const changed =
    track?.id !== s.track?.id ||
    track?.title !== s.track?.title ||
    track?.artist !== s.track?.artist ||
    track?.album !== s.track?.album;
  const orderChanged = prev?.queueVersion !== s.queueVersion;
  const shuffleChanged = typeof s.shuffle === 'boolean' && cfg.shuffle !== s.shuffle;
  if (shuffleChanged) cfg.shuffle = s.shuffle;
  const volumeChanged = s.masterVolume != null && cfg.volume !== s.masterVolume && !volumePending;
  if (volumeChanged) cfg.volume = s.masterVolume;
  const switcher =
    changed || orderChanged || shuffleChanged || volumeChanged ||
    playRequested(prev) !== playRequested(s) ||
    prev?.playing !== s.playing ||
    prev?.fadingOut !== s.fadingOut ||
    track?.favorite !== s.track?.favorite ||
    prev?.count !== s.count ||
    prev?.index !== s.index;
  // Keep an interrupted edit with its song, before replacing the score.
  if (changed) $('#mask:not([hidden]) .lyricEditor #form')?.parkCues?.();
  playingTime = s.position;
  stamp = now;
  track = remember(s.track);
  Karaoke.sync(s, sameTrack);
  const handoff = syncSmartMix();
  if (s.lyricJob && !changed) showLyricProgress(s.lyricJob);
  if (heartChanged) showFavorite(track);
  if (!$('#mask').hidden) updateAudioRoute();
  if (changed) {
    discardStagedScore();
    if (view !== 'immersive') matchLyricStyle();
    const previousWave = samples;
    if (!track || !canMove() || analysisPaused()) samples = [];
    localRequest = null;
    readingRequest = null;
    lyrics = track ? {status: 'reading'} : {};
    setLyricTempo(null);
    if ($('#mask:not([hidden]) :is(.cueSettings,.cueSources,.lyricEditor)')) hide('#mask');
    let localLyrics;
    abStart = null;
    if (track) {
      loadTrackWave(track.id, previousWave);
      localLyrics = fetchLyrics();
    }
    const ready = warmCover(track?.id, handoff);
    if (!track && view === 'immersive') go('home');
    if (surface.childElementCount && ['home', 'immersive'].includes(view))
      changeTrack(track?.id, ready, localLyrics);
    $$('.song').forEach((el) => el.classList.toggle('current', +el.dataset.id === track?.id));
    if (surface.className && surface.className !== 'home') deckTrack();
  }
  if (track && !changed && !cfg.pureListening && prev?.analysisRevision !== s.analysisRevision) {
    if (visual.buffered !== track.id) loadTrackWave(track.id);
    resumeDeferredLyrics(track.id);
  }
  // A saved colour is available even before the cover has decoded. A tag
  // edit may also change the album without changing the playing track ID.
  if (albumChanged && (!Artwork.pending || AlbumColors.choice(track))) syncAccent();
  else if (changed) AlbumColors.refresh();
  if (switcher) {
    if (s.playing) scheduleOnlineLyrics();
    updateButtons();
    canvasDirty = true;
    visual.settled = false;
    $$('.indexRead').forEach((el) => (el.textContent = track ? digits(s.index + 1) + ' / ' + digits(s.count) : ''));
    if (changed || orderChanged || prev?.count !== s.count || prev?.index !== s.index) {
      renderDeskQueue();
    }
  }
  if (!$('#drawer').hidden && (orderChanged || replaceQueue || changed || prev?.count !== s.count || prev?.index !== s.index))
    syncQueue(replaceQueue);
  if (!windowPending) syncWindow(s);
  // A plug change often resolves before there is anything to act on.
  if (s.outputWaiting && !prev?.outputWaiting) {
    later('outputWaiting', () => {
      if (state?.outputWaiting && state.error) notify(state.error, 3500);
    }, 1200);
  } else if (!s.outputWaiting && s.error && s.error !== prev?.error) notify(s.error, 6500);
  if (s.scan.busy) {
    $('#scanFlag')?.remove();
    $('#nav').insertAdjacentHTML('afterend', `<small id="scanFlag">扫描中 · ${s.scan.scanned}</small>`);
  }
  if (!s.scan.busy && scanDone !== s.scan.serial) {
    if (scanDone >= 0 || s.scan.serial > 0) {
      $('#scanFlag')?.remove();
      const r = s.scan;
      if (r.serial && (!r.opened || r.failed))
        notify(
          `扫描 ${r.scanned || 0} 首  ·  新增 ${r.added || 0}  ·  更新 ${r.updated || 0}${r.failed ? '  ·  失败 ' + r.failed + ' ' + r.errors?.[0] : ''}`,
          5100,
        );
      if (!r.opened || r.added || r.updated) {
        if (!r.opened || r.updated) {
          artGeneration++;
          artPixels = 0;
          arts.clear();
          Artwork.reset();
        }
        // The updated summary supplies atlas indices on a first-time import.
        refresh(true).then(() => warmCover(track?.id));
      }
    }
    scanDone = s.scan.serial;
  }
}
