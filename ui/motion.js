'use strict';

// The chrome always stays live. Only the current content moves, so another
// click can retarget both the indicator and the page in the same event.
// WebView2 also reports "reduce" when Windows window animations are off.
// The explicit player switch controls motion independently of the shell.
const canMove = () => !!cfg.motion && !document.hidden && window.getActivityLevel?.() !== 'hidden';
const portraitWindow = matchMedia('(aspect-ratio < 1/1)');
const coverTiming = { duration: 595, easing: 'cubic-bezier(.24,.73,.19,1)' };
document.body.style.setProperty('--chrome-time', coverTiming.duration + 'ms ' + coverTiming.easing);
let pageMotions = [], flight, transition, skinChange, titleFlight;
let coldCover = true, releaseIntro;

// WebView2 may spend several frame intervals rasterizing the first score.
// Keep the first part of the reveal on one clock until those layers are live.
// Playback and word highlighting stay on the audio clock throughout.
function startCoverIntro() {
  const layers = [flight, transition, ...(titleFlight?.motions || [])];
  for (const node of $$('.stage, .scorePaper, .shelf, #focus, #listening, #listenTools, #sleeve > :not(.seat), #verses', main)) {
    // The jacket edge lives on ::before and ::after. getAnimations() alone
    // skips both, so they would run ahead of the cover during a cold open.
    const jacket = node.matches('.stage, .scorePaper');
    for (const effect of node.getAnimations({subtree:jacket})) {
      if (jacket && effect.effect.target !== node && !effect.effect.target.matches('.slope, #meter, #press, .cueLink')) continue;
      if (effect instanceof CSSTransition) layers.push(effect);
    }
  }
  for (const effect of layers) effect.pause();
  let elapsed = 0, previous, frameId;
  const release = releaseIntro = () => {
    cancelAnimationFrame(frameId);
    releaseIntro = null;
    for (const effect of layers) {
      if (effect.playState === 'paused') effect.play();
    }
  };
  function step(now) {
    elapsed += previous == null ? 0 : Math.min(now - previous, 32);
    previous = now;
    for (const effect of layers) {
      if (effect.playState === 'paused') effect.currentTime = elapsed;
    }
    if (elapsed >= 160) release();
    else frameId = requestAnimationFrame(step);
  }
  frameId = requestAnimationFrame(step);
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) releaseIntro?.();
});
function indicate() {
  const chosen = $('.chosen', nav);
  if (!chosen) return;
  const {offsetLeft, offsetWidth} = chosen;
  nav.style.setProperty('--cursor-x', offsetLeft + 5 + 'px');
  nav.style.setProperty('--cursor-w', offsetWidth - 10 + 'px');
}
const lyricIdleDelay = 3000;
let lyricIdleTimer, keyboardNavigation = false, deckHiddenAt = Infinity;
function hideLyricControls() {
  // Wait until a drag, keyboard interaction or popover has finished.
  if (scrub || browsingLyrics ||
      $('#search:focus, #mask:not([hidden]), #menu:not([hidden]), #drawer:not([hidden]), #dropping:not([hidden])') ||
      $('#lyricToolZone:hover, #karaokePanel, #volumeControl.open, :is(#bar, #deck, #listenTools, .liquidLyrics #sleeve) :active') ||
      (keyboardNavigation && $(':is(#bar, #deck, #listenTools, .liquidLyrics #sleeve) :focus-visible'))) {
    lyricIdleTimer = setTimeout(hideLyricControls, 500);
    return;
  }
  document.body.classList.add('lyricsIdle');
  deckHiddenAt = performance.now() + 320;
}
function revealLyricControls(event) {
  if (view !== 'immersive' || cfg.lyricStyle === 'classic' || !cfg.autoHideLyrics) return;
  if (event?.type === 'keydown') keyboardNavigation = event.key === 'Tab';
  if (event?.type.startsWith('pointer')) keyboardNavigation = false;
  if (deckHiddenAt !== Infinity) {
    deckHiddenAt = Infinity;
    document.body.classList.remove('lyricsIdle');
    waveDirty = canvasDirty = true;
  }
  clearTimeout(lyricIdleTimer);
  lyricIdleTimer = setTimeout(hideLyricControls, lyricIdleDelay);
}
// Drive the canvas and volume fill from one reversible glass transition.
let chromeMotion, glassStart;
function glassAmount() {
  const target = Number(document.body.classList.contains('ambientView'));
  if (!chromeMotion) return target;
  // Use the same eased timeline as the volume fill without resolving its
  // computed styles on every waveform paint.
  const progress = chromeMotion.effect.getComputedTiming().progress ?? 1;
  return glassStart + (target - glassStart) * progress;
}
function setChrome(ambient) {
  const {classList} = document.body;
  const changed = ambient !== classList.contains('ambientView');
  if (!changed && (!chromeMotion || canMove())) return;
  const animate = changed && canMove();
  const from = glassAmount();
  chromeMotion?.cancel();
  chromeMotion = null;
  classList.toggle('chromeMotion', animate);
  classList.toggle('ambientView', ambient);
  if (!ambient) seekGlow = paintedFill = hoverPreview = null;
  const drawer = $('#drawer');
  if (!drawer.hidden) drawer.classList.toggle('glass', ambient);
  if (!animate) return;
  glassStart = from;
  const motion = chromeMotion = $('#volume').animate(
    [{ '--glass-mix': from }, { '--glass-mix': Number(ambient) }],
    { ...coverTiming, id: 'glassMix' },
  );
  motion.onfinish = () => {
    if (motion !== chromeMotion) return;
    chromeMotion = null;
    waveDirty = true;
    classList.remove('chromeMotion');
  };
}
function syncLyricControls(keepIdle = false) {
  const idle = keepIdle && cfg.autoHideLyrics && cfg.lyricStyle !== 'classic' &&
    document.body.classList.contains('lyricsIdle');
  keyboardNavigation = false;
  listening.classList.toggle('hoverTools', !!cfg.autoHideLyrics);
  LiquidGlass.activate(view === 'immersive' && cfg.lyricStyle === 'liquid');
  Pulse.activate(view === 'immersive' && cfg.lyricStyle === 'pulse');
  setChrome(view === 'immersive' && cfg.lyricStyle !== 'classic');
  waveDirty = true;
  clearTimeout(lyricIdleTimer);
  if (idle) return;
  deckHiddenAt = Infinity;
  document.body.classList.remove('lyricsIdle');
  revealLyricControls();
}
for (const event of ['pointermove', 'pointerdown', 'pointerup', 'wheel', 'keydown', 'focusin']) {
  document.addEventListener(event, revealLyricControls, { capture: true, passive: true });
}
function navSection(route, state) {
  return route === 'favorites' || state.playlist ? 'playlists' : route;
}
function selectView() {
  main.className = document.body.dataset.view = view;
  syncAccent();
  syncLyricControls();
  $('#deckTrack')?.setAttribute('aria-expanded', String(view === 'immersive'));
  const active = restoringHome ? 'home' : navSection(view === 'immersive' ? surface.className : view, page);
  if ($('.chosen', nav)?.dataset.act === active) return;
  for (const b of $$('button', nav)) {
    b.classList.toggle('chosen', b.dataset.act === active);
    if (b.dataset.act === active) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  }
  indicate();
}
function stopPageMotion() {
  for (const motion of pageMotions) motion.cancel();
  pageMotions = [];
}
function slidePage(previous, before, push, ready) {
  stopPageMotion();
  if (!canMove()) return;
  const motions = pageMotions;
  function enter(node, distance, opacity, duration, delay = 0) {
    if (!node || !distance) return;
    motions.push(node.animate(
      [{ translate: distance + 'px 0', opacity }, { translate: '0 0', opacity: 1 }],
      { duration, delay, fill: 'backwards', easing: 'cubic-bezier(.18,.85,.22,1)' },
    ));
  }
  // Sorting and filtering keep the same group. Opening another artist or
  // album adds a level even when both views have the same navigation tab.
  const playlistStep = previous === 'playlists' && (view === 'favorites' || page.playlist) ? 1 :
    view === 'playlists' && (previous === 'favorites' || before.playlist) ? -1 : 0;
  const detail = !!playlistStep || (view === 'library' && before.opts !== page.opts);
  const tabs = Object.keys(libraryTabs);
  const tabStep = previous === view && view === 'library'
    ? tabs.indexOf(page.tab || 'songs') - tabs.indexOf(before.tab || 'songs') : 0;
  if (detail || tabStep) {
    const direction = playlistStep || (detail ? (push && page.opts ? 1 : -1) : Math.sign(tabStep));
    if (detail) {
      enter($('.heading', surface), direction * 26, .22, 300);
      enter($('.bar2', surface), direction * 30, .18, 315, 22);
    }
    enter($('.columns', surface), direction * 30, .12, 300, detail ? 38 : 0);
    // Reveal the list when its data lands. A second click, a redraw or an
    // opening lyric overlay invalidates this entrance before it can run.
    const results = $('#results, #groups', surface);
    ready.then(() => {
      if (motions !== pageMotions || !results?.isConnected || !canMove()) return;
      enter(results, direction * (detail ? 36 : 24), 0, detail ? 335 : 270, detail ? 52 : 12);
    });
    return;
  }
  const navItems = $$('button', nav).map(b => b.dataset.act);
  const direction = Math.sign(navItems.indexOf(navSection(view, page)) - navItems.indexOf(navSection(previous, before)));
  if (!page.search) enter(surface, direction * 16, .74, 245);
}

// Composite the previous decoded layer over the arriving one. The next
// switch only ever takes the first (current) image, even during a dissolve.
function dissolve(previous, holder, duration) {
  if (!previous || !holder || previous === holder || previous.parentNode === holder) return;
  const prior = previous.querySelector(':scope > img') || previous;
  const next = holder.querySelector('img,canvas');
  if (prior.src && prior.src === next?.src) return;
  // Keep only the decoded outgoing layer, never a chain of past transitions
  // or a live data-art binding that could be updated by a late cover reply.
  previous.querySelector('.departingArt')?.remove();
  previous.removeAttribute('data-art');
  if (holder.matches('.art')) {
    previous.className = 'departingArt';
    for (const prop of ['left', 'top', 'width']) previous.style.removeProperty(prop);
  }
  else previous.classList.add('departingArt');
  previous.setAttribute('aria-hidden', 'true');
  holder.append(previous);
  const opacity = previous.animate([{ opacity: getComputedStyle(previous).opacity }, { opacity: 0 }],
    { duration, easing: 'cubic-bezier(.33,0,.25,1)', fill: 'forwards' });
  opacity.oncancel = opacity.onfinish = () => previous.remove();
}
function revealTrackInfo(...nodes) {
  nodes.forEach((node, i) => node?.animate(
    [{ opacity: 0, translate: '0 4px' }, { opacity: 1, translate: '0 0' }],
    { duration: 340, delay: 38 * i, easing: 'cubic-bezier(.22,.72,.25,1)', fill: 'backwards' }
  ));
}

// The footer has no track label on the main deck. Interpolate the resulting
// space change while the cover travels, without remounting the controls.
const deckShifts = new Set();
function stopDeckShift() {
  for (const motion of deckShifts) motion.cancel();
  deckShifts.clear();
}
function shiftDeck(change) {
  if (!canMove()) {
    stopDeckShift();
    return change();
  }
  const nodes = $$('#transport, #wave, #elapsed, #duration, #utility');
  const from = nodes.map(el => el.getBoundingClientRect());
  stopDeckShift();
  change();
  const targets = nodes.map(el => el.getBoundingClientRect());
  nodes.forEach((el, i) => {
    const to = targets[i], before = from[i];
    const dx = before.x - to.x, dy = before.y - to.y;
    if (!to.width || !before.width) return;
    const scale = el.id === 'wave' ? before.width / to.width : 1;
    if (Math.abs(dx) < .1 && Math.abs(dy) < .1 && Math.abs(scale - 1) < .001) return;
    const motion = el.animate([
      {transformOrigin:'left center', transform:`translate(${dx}px, ${dy}px) scaleX(${scale})`},
      {transformOrigin:'left center', transform:'none'},
    ], {id:'deckShift', ...coverTiming});
    deckShifts.add(motion);
    motion.oncancel = motion.onfinish = () => deckShifts.delete(motion);
  });
  if (view !== 'immersive') revealTrackInfo($('#deckTrack > span:last-child'));
}

// Measure the *current* frame even during reversal. Use the real cover above
// both surfaces so neither the opacity mix nor a new image decode can dim it.
function coverFrame(art) {
  const { x, y, width } = art.getBoundingClientRect();
  // Read the current curvature before cancelling an in-flight reversal. The
  // transform scales the radius too, so transfer its ratio to the new width.
  const style = getComputedStyle(art);
  return { x, y, width, curvature: parseFloat(style.borderTopLeftRadius) / parseFloat(style.width) || 0 };
}
function thumbnailLanding(thumb) {
  // The floating deck is still returning to its full width and position.
  // Sample its final layout, then restore the live frame before painting.
  // This also works when a reversal shortens the individual transitions.
  const geometry = /^(margin-|padding-|transform|scale|height|column-gap|row-gap)/;
  const motions = $('#deck').getAnimations()
    .filter(a => a instanceof CSSTransition && geometry.test(a.transitionProperty))
    .map(a => [a, a.currentTime]);
  try {
    for (const [motion] of motions) motion.currentTime = motion.effect.getComputedTiming().endTime;
    return coverFrame(thumb);
  } finally {
    for (const [motion, time] of motions) motion.currentTime = time;
  }
}
function placeCover(art, seat) {
  art.style.removeProperty('width');
  art.style.removeProperty('left');
  art.style.removeProperty('top');
  seat.prepend(art);
}

// A single line travels as one piece of type, measured from its actual ink.
// When the line breaks differ, only crossfade the two layouts mid-flight.
function stopTitleFlight() {
  if (!titleFlight) return;
  for (const motion of titleFlight.motions) motion.cancel();
  titleFlight.layer.remove();
  titleFlight = null;
}
function moveTitle(open) {
  const nodes = [$('#focus h1 b'), $('#sleeve h1')];
  if (!nodes.every(n => n?.offsetWidth) || nodes[0].textContent !== nodes[1].textContent)
    return stopTitleFlight();
  const root = main.getBoundingClientRect();
  const frames = nodes.map(node => {
    const {left, top, width} = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    const range = document.createRange();
    range.selectNodeContents(node);
    const ink = range.getBoundingClientRect();
    return {x:left - root.left, y:top - root.top, size:parseFloat(style.fontSize), width, style,
      inkWidth:ink.width, inset:ink.top - top, single:ink.width && node.clientHeight < parseFloat(style.lineHeight) * 1.5};
  });
  const single = frames.every(f => f.single) && !$('.edition', nodes[0]);
  const destination = open ? 1 : 0;
  const layer = document.createElement('div');
  layer.className = 'titleTransfer';
  layer.setAttribute('aria-hidden', 'true');
  const motions = [];
  for (const [i, node] of nodes.entries()) {
    if (single && i) break;
    const {width, size, style, inkWidth, inset} = frames[i];
    const copy = node.cloneNode(true);
    copy.className = '';
    copy.removeAttribute('title');
    for (const prop of ['fontSize','letterSpacing','fontWeight','textShadow','padding',
        'display','whiteSpace','overflowWrap','wordBreak','textWrap','webkitLineClamp'])
      copy.style[prop] = style[prop];
    copy.style.lineHeight = parseFloat(style.lineHeight) / size;
    if (style.webkitLineClamp !== 'none') copy.style.display = '-webkit-box';
    copy.style.width = width + 'px';
    if (!i) copy.append(document.createElement('i'));
    layer.append(copy);
    const pose = index => {
      const target = frames[index], scale = target.size / size;
      const sx = single ? target.inkWidth / inkWidth : scale;
      const y = single ? target.y + target.inset - inset * scale : target.y;
      return {transform:`translate3d(${target.x}px,${y}px,0) scale(${sx},${scale})`};
    };
    // Read the current pose before cancelling a mid-click reversal.
    const previous = titleFlight?.layer.children[i];
    const start = previous ? {transform:getComputedStyle(previous).transform} : pose(1 - destination);
    const timing = {...coverTiming, fill:'both'};
    motions.push(copy.animate([start, pose(destination)], timing));
    const fade = single ? copy.lastElementChild : copy;
    const prior = single ? previous?.lastElementChild : previous;
    const opacity = prior ? +getComputedStyle(prior).opacity : Number(i !== destination);
    motions.push(fade.animate([{opacity}, {opacity:Number(i === destination)}],
      {...timing, easing:single ? coverTiming.easing : 'cubic-bezier(.32,0,.1,1)'}));
  }
  stopTitleFlight();
  main.append(layer);
  titleFlight = {layer, motions};
  motions[0].onfinish = () => {
    if (titleFlight?.layer === layer) stopTitleFlight();
  };
}
function moveCover(art, from, seat, thumb) {
  flight?.cancel();
  const to = seat === thumb ? thumbnailLanding(thumb) : coverFrame(seat);
  // The footer sits outside the clipped screen. Fly the full-size art above
  // both layers and reuse the decoded image if the thumbnail isn't ready yet.
  const layer = thumb ? document.body : main;
  const root = layer.getBoundingClientRect();
  const land = () => {
    flight = null;
    if (seat === thumb) {
      const image = $(':scope > img', art), small = $(':scope > img', thumb);
      if (image?.naturalWidth && !small?.naturalWidth) {
        small?.remove();
        thumb.append(image);
      }
      return art.remove();
    }
    placeCover(art, seat);
  };
  if (!canMove() || !from.width || !to.width) return land();
  layer.append(art);
  const width = Math.max(from.width, to.width);
  art.style.width = width + 'px';
  art.style.left = to.x - root.x + 'px';
  art.style.top = to.y - root.y + 'px';
  const dx = from.x - to.x, dy = from.y - to.y;
  const running = flight = art.animate([
    { transform: `translate3d(${dx}px,${dy}px,0) scale(${from.width / width})`,
      borderRadius: from.curvature * width + 'px' },
    { transform: `translate3d(0,0,0) scale(${to.width / width})`,
      borderRadius: to.curvature * width + 'px' },
  ], { ...coverTiming, fill: 'both' });
  running.onfinish = () => {
    if (flight !== running) return;
    land();
    running.cancel(); // The destination now owns the radius, including on resize.
  };
}
function stopFlight() {
  releaseIntro?.();
  stopTitleFlight();
  flight?.effect.target.remove();
  flight?.cancel();
  flight = null;
}
function stopSkinChange() {
  if (!skinChange) return;
  for (const motion of skinChange) motion.cancel();
  for (const node of $$('.skinRow', listening)) node.classList.remove('skinRow');
  skinChange = null;
  listening.classList.remove('skinMotion');
}
// Only measure rows around the viewport. A long score can have thousands
// of lines, and its scroll offset differs between the two masks.
function skinFrames() {
  const el = $('#verses'), rows = el.children;
  const nodes = $$('#sleeve .seat, #sleeve h1, #sleeve p', listening);
  const top = el.scrollTop - el.clientHeight / 2, end = top + el.clientHeight * 2;
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const i = (lo + hi) >>> 1;
    if (rows[i].offsetTop + rows[i].offsetHeight <= top) lo = i + 1;
    else hi = i;
  }
  for (let i = lo; i < rows.length && rows[i].offsetTop < end; i++) nodes.push(rows[i]);
  const frames = new Map();
  for (const node of nodes) {
    const rect = node.getBoundingClientRect();
    if (!rect.width) continue;
    const style = getComputedStyle(node);
    const row = node.parentElement === el;
    const scale = parseFloat(style.scale) || 1;
    const seat = node.matches('.seat');
    const size = row || seat ? rect.width :
      parseFloat(style.fontSize) * rect.width / parseFloat(style.width);
    const curvature = seat ? parseFloat(style.borderTopLeftRadius) / parseFloat(style.width) : null;
    frames.set(node, {x: rect.left, y: rect.top, scale, size, row, curvature, color: style.color});
  }
  return frames;
}
// Retarget from the actual on-screen boxes, including unfinished motions.
// The native scroll, word clock and toolbar stay live throughout. Use a
// transform independent of the per-line translate used by automatic scrolling.
function changeSkin(apply) {
  stopTitleFlight();
  if (!canMove()) {
    flight?.finish();
    return apply();
  }
  const layer = $('.lightLayer', listening);
  const opacity = getComputedStyle(layer).opacity;
  const before = skinFrames();
  // If the user switches skins while opening lyrics, take over the actual
  // flying cover instead of snapping it into the first skin's empty seat.
  const seat = $('#sleeve .seat');
  if (flight && before.has(seat)) {
    const art = flight.effect.target;
    const {x, y, width, curvature} = coverFrame(art);
    Object.assign(before.get(seat), {x, y, size: width, curvature});
    flight.cancel();
    flight = null;
    placeCover(art, seat);
  }
  stopSkinChange();
  for (const [node, frame] of before) if (frame.row) node.classList.add('skinRow');
  listening.classList.add('skinMotion');
  const saved = apply();
  const after = skinFrames();
  const motions = skinChange = [];
  const fade = layer.animate([{opacity}, {opacity: Number(cfg.lyricStyle !== 'classic')}],
    {id: 'skinLight', ...coverTiming});
  motions.push(fade);
  for (const [node, to] of after) {
    const from = before.get(node);
    if (!from) continue;
    const x = (from.x - to.x) / to.scale, y = (from.y - to.y) / to.scale;
    const scale = to.row ? 1 : from.size / to.size;
    const offset = `translate3d(${x}px,${y}px,0) scale(${scale})`;
    motions.push(node.animate([{transform: offset}, {transform: 'translate3d(0,0,0) scale(1)'}],
      {id: to.row ? 'skinLine' : 'skinSleeve', composite: 'add', ...coverTiming}));
    if (node === seat) {
      motions.push(node.animate([
        {borderRadius: from.curvature * to.size + 'px'},
        {borderRadius: to.curvature * to.size + 'px'},
      ], coverTiming));
    }
    // Transforms add to the diagonal, but the colour must replace, not add
    // to, the destination ink or it would turn white on the very first frame.
    if (to.row && from.color !== to.color) {
      motions.push(node.animate([{'--row-ink': from.color}, {'--row-ink': to.color}],
        {id: 'skinInk', ...coverTiming}));
    }
  }
  fade.onfinish = () => {
    if (skinChange === motions) stopSkinChange();
  };
  return saved;
}

function toggleLyrics(open, returnCover = true) {
  if (!open) Karaoke.dismiss();
  releaseIntro?.();
  stopPageMotion();
  if (!open) restoringHome = null;
  if (flight && flight.effect.target.dataset.art !== track?.id + 'L') stopFlight();
  const art = flight?.effect.target || $('.albumHero .large') || $('#sleeve .large');
  const thumb = returnCover && $('#deckTrack .art');
  const shared = returnCover && !thumb && surface.className === 'home' && art?.dataset.art === track?.id + 'L';
  // Only the classic score shares the desk's diagonal. A clipped ambient
  // canvas would expose a dark rectangle above and beside the cover.
  const joined = shared && cfg.lyricStyle === 'classic' && !portraitWindow.matches;
  main.toggleAttribute('data-joined', joined);
  if (open) {
    scoreOpened = true;
    if (stagedScore && (renderedLyrics !== lyrics || stagedScore !== prepareLyricRows(lyrics)))
      discardStagedScore();
    if (stagedScore) {
      stagedScore = null;
      // Playback may have crossed several lines since the idle layout.
      syncLines(currentTime());
    }
    const carrying = shared || !!(thumb && flight);
    if (listening.dataset.track !== String(track.id) || (!carrying && !$('#sleeve .large'))) immersive(carrying);
    else if (renderedLyrics !== lyrics) writeLines();
    else scrollLine(true);
    if (shared && art !== $('#sleeve .large')) $('#sleeve .large')?.remove();
  }
  if (!open) releaseLyrics();
  if (joined && widePoster.matches && canMove()) moveTitle(open);
  else stopTitleFlight();
  const cover = shared || flight ? art : $('#sleeve .large');
  const moving = shared || (thumb && cover?.dataset.art === track?.id + 'L');
  // Measure before switching glass styles so the first frame starts square.
  const from = moving && coverFrame(open && thumb && !flight ? thumb : cover);
  if (open) stopSkinChange();
  const start = Number(getComputedStyle(listening).opacity);
  transition?.cancel();
  view = open ? 'immersive' : surface.className;
  if (thumb) shiftDeck(selectView);
  else selectView();
  listening.inert = !open;
  surface.inert = open;
  if (open) syncSpectrum(true);
  // With the sleeve hidden there is no flight. Keep the outgoing artwork
  // under the fade while the real cover moves into place for a later resize.
  let still;
  if (open && shared && portraitWindow.matches && canMove() && cover.closest('.albumHero')) {
    still = cover.cloneNode(true);
    still.classList.remove('large');
    still.setAttribute('aria-hidden', 'true');
    cover.after(still);
  }
  if (moving) moveCover(cover, from, open ? $('#sleeve .seat') : thumb || $('.albumHero'), thumb);
  const settle = () => {
    transition = null;
    if (!open) {
      stopSkinChange();
      main.removeAttribute('data-joined');
      disposeLines();
      lightCanvas.style.opacity = 0;
      listening.replaceChildren();
      delete listening.dataset.track;
    } else {
      finishHomeRestore();
    }
  };
  if (canMove()) {
    const running = transition = listening.animate([{ opacity: start }, { opacity: +open }],
      { duration: returnCover ? 170 + 285 * Math.abs(+open - start) : 170,
        easing: open ? 'cubic-bezier(.2,.14,.16,1)' : 'cubic-bezier(.32,.28,.38,1)' });
    if (still) running.finished.then(() => still.remove(), () => still.remove());
    running.onfinish = () => { if (transition === running) settle(); };
    if (coldCover && open && joined && flight) {
      coldCover = false;
      startCoverIntro();
    }
  } else settle();
  canvasDirty = true;
  for (const button of $$('[data-act="lyrics"]')) button.classList.toggle('active', open);
}
