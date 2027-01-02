'use strict';

// Native visibility, document visibility and GPU pressure are independent.
// A visible second monitor keeps smooth lyrics and the original pixel ratio.
let activityLevel = 'active', activityRevision = 0, pollTimer, frameRequest, releaseMeters;
let renderInterval = 0, nextRender = 0, lastVsync, due;
function resetFrameClock() {
  const fps = reduceGraphics() ? cfg.adaptiveFps || 60 : activityLevel === 'background' ? 60 : 0;
  renderInterval = fps && !cfg.pureListening ? 1000 / fps : 0;
  nextRender = 0;
  lastVsync = undefined;
}
const effectInterval = () => reduceGraphics() ? 76 : activityLevel === 'background' ? 50 : 32;
function syncGpuPolicy() {
  const label = $('#gpuPolicy');
  if (!label) return;
  const active = [];
  if (reduceGraphics()) active.push(`限帧 ${cfg.adaptiveFps} FPS`);
  if (analysisPaused()) active.push('自动分析已暂停');
  if (visualsPaused()) active.push('背景和频谱已暂停');
  label.hidden = !active.length;
  label.textContent = active.length ? '高负载保护中 · ' + active.join(' · ') : '';
}
function syncRenderBudget() {
  syncGpuPolicy();
  const reduced = reduceGraphics();
  resetFrameClock();
  syncListeningMode();
  Artwork.syncPrint();
  requestPaint(true);
  document.documentElement.classList.toggle('gpuLimited', reduced);
  if (titlePan) {
    if (reduced || cfg.pureListening) titlePan.pause();
    else titlePan.play();
  }
  visual.settled = !!cfg.pureListening;
  canvasDirty = true;
  if (!reduced && !visualsPaused() && !cfg.pureListening) scheduleLyricPrep();
}
// Keep fractional deadlines across refreshes (e.g. 45 fps on a 144 Hz
// display). Skip missed frames, never replay them or slow the audio clock.
// All animation callbacks in the same vsync share one decision.
function renderDue(now) {
  if (!renderInterval) return true;
  if (now === lastVsync) return due;
  lastVsync = now;
  due = now + .5 >= nextRender;
  if (due) {
    if (now - nextRender >= renderInterval) nextRender = now;
    nextRender += renderInterval;
  }
  return due;
}
function getActivityLevel() { return activityLevel; }
// In pure listening mode sample the clock at 8 Hz while playing. A paused
// window has no free-running frame loop. Input can request a single paint.
let progressTimer = 0;
function requestPaint(immediate = false) {
  if (activityLevel === 'hidden' || frameRequest) return;
  if (!immediate && cfg.pureListening) {
    if (!progressTimer && clockRunning(state)) progressTimer = setTimeout(() => requestPaint(true), 125);
    return;
  }
  clearTimeout(progressTimer);
  progressTimer = 0;
  frameRequest = requestAnimationFrame(frame);
}
function syncActivity(s) {
  const level = document.hidden || s?.hidden || s?.minimized ? 'hidden'
    : s?.foreground === false ? 'background' : 'active';
  if (activityLevel === level) return;
  const waking = activityLevel === 'hidden';
  activityLevel = level;
  resetFrameClock();
  setArtActivityLevel(level);
  setLyricActivityLevel(level);
  if (level === 'hidden') {
    syncSmartMix();
    scrubTrail = hoverTrail = seekGlow = paintedFill = hoverPreview = null;
    releaseIntro?.();
    cancelAnimationFrame(frameRequest);
    clearTimeout(progressTimer);
    progressTimer = 0;
    frameRequest = 0;
    clearTimeout(portraitTimer);
    releaseMeters = setTimeout(() => {
      if (activityLevel !== 'hidden') return;
      for (const canvas of $$('#meter, #wave canvas')) {
        canvas.width = canvas.height = 1;
        meterRows.delete(canvas);
      }
      visual.waveFrom = [];
    }, 6000);
  } else if (waking) {
    clearTimeout(releaseMeters);
    canvasDirty = waveDirty = true;
    visual.settled = !!cfg.pureListening;
    schedulePortraits(0);
    requestPaint(true);
  }
}
function onVisibility(hidden = document.hidden) {
  if (!window.otoraReady) return;
  // Resume painting with the local clock. A pending standby reply must not
  // put the window back to sleep after this edge.
  activityRevision++;
  syncActivity({hidden, foreground: document.hasFocus()});
  clearTimeout(pollTimer);
  if (!busy) pollTimer = setTimeout(poll, activityLevel === 'hidden' ? 1500 : 0);
}
document.addEventListener('visibilitychange', () => onVisibility());
window.addEventListener('focus', () => onVisibility());
window.chrome?.webview?.addEventListener('message', ({data}) => {
  if (data === 'otora:hidden' || data === 'otora:visible') onVisibility(data === 'otora:hidden');
});
let busy = false;
async function poll() {
  if (busy) return;
  const activity = activityRevision;
  try {
    if (!pendingCommand) {
      busy = true;
      const serial = commandNo, revision = windowRevision;
      try {
        const r = await api('status', activityLevel === 'hidden'
          ? {standby:true, trackId:track?.id, playing:state?.playing} : {});
        if (serial === commandNo && activity === activityRevision && !r.standby) applyStatus(r, revision);
      } finally {
        busy = false;
      }
    }
  } catch (err) {
    console.warn('Status update', err);
  }
  pollTimer = setTimeout(poll, pollInterval(activity));
}
function pollInterval(activity) {
  if (activityLevel === 'hidden') return 1500;
  if (activity !== activityRevision) return 0;
  if (!clockRunning(state) && !state?.loading) return state?.scan.busy ? 300 : 650;
  if (cfg.pureListening) return 250;
  const showingPlayer = view === 'immersive' || view === 'home';
  if (activityLevel === 'background') return showingPlayer ? 150 : 250;
  return showingPlayer ? 75 : 190;
}
