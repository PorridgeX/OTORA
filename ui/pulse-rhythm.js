'use strict';

// One audio clock for the scene. The live FFT arrives about every 75 ms.
// Keep it for timbre while offline onset timestamps drive precise impacts.
function createPulseRhythm() {
  const unit = x => Math.min(1, Math.max(0, x || 0));
  const smooth = x => x * x * (3 - 2 * x);
  const bands = new Float32Array(64), previous = new Float32Array(64);
  const tones = new Float32Array(64);
  const envelope = new Float32Array(4), power = new Float32Array(3), flux = new Float32Array(3);
  const out = {bands, waves:[], snares:[]};
  let hits, drops, beats, sections, frames, fps, last, live, lastKick, lastSnare, lastHat;

  function after(array, t) {
    let lo = 0, hi = array.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if ((array[mid][0] ?? array[mid]) <= t) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }
  function setPlan(plan) {
    hits = plan?.hits || [];
    drops = plan?.drops || [];
    sections = plan?.sections || [];
    beats = plan?.beats || [];
    frames = plan?.envelope || [];
    fps = plan?.fps || 0;
    out.bpm = beats.length > 1 && plan.confidence >= .2 && plan.bpm > 0 ? plan.bpm : 0;
  }
  function clearHits() {
    out.waves.length = 0;
    out.snares.length = 0;
    out.kick = out.snare = out.hat = out.drop = out.beat = out.anticipation = 0;
    lastKick = lastSnare = lastHat = -Infinity;
    tones.fill(0);
    out.melody = .5;
    out.singing = 0;
  }
  function reset() {
    setPlan(null);
    clearHits();
    out.bass = out.mid = out.high = out.energy = out.phase = out.build = 0;
    out.section = out.rise = out.burst = 0;
    bands.fill(0);
    previous.fill(0);
    last = null;
    live = false;
  }
  function wave(age, strength, kick = false) {
    const waves = out.waves;
    // Coalesce simultaneous impulses but keep the chorus independent of
    // the kick fader, even when the two fronts start on the same sample.
    if (!waves.length || waves[0].age - age >= .095) {
      if (waves.length === 4) waves.pop();
      waves.unshift({age, kick:0, release:0});
    }
    const front = waves[0], source = kick ? 'kick' : 'release';
    front[source] = Math.max(front[source], strength);
    front.strength = Math.max(front.kick, front.release);
  }
  function strike(age, kick, snare, hat) {
    out.kick = Math.max(out.kick, kick * Math.exp(-age / .118));
    out.snare = Math.max(out.snare, snare * Math.exp(-age / .086));
    out.hat = Math.max(out.hat, hat * Math.exp(-age / .052));
    // Leave headroom for the full-strength fronts at a section entrance.
    if (kick >= .52) wave(age, kick*.60, true);
    // Keep the sharp mid-band attack independent of the sub-bass envelope.
    // A snare over a kick should still scatter dust on that same frame.
    if (snare >= .44) {
      const strength = Math.pow(snare,.72);
      if (out.snares.length === 4) out.snares.pop();
      out.snares.unshift({age, strength});
    }
  }
  function readMeter(t, spectrum, peak, dt, detect) {
    const frame = t * fps, index = Math.floor(frame);
    const a = frames[index], b = frames[index + 1] || a;
    for (let k = 0; k < 4; k++) {
      envelope[k] = a ? (a[k] + (b[k] - a[k]) * (frame - index)) / 255 : 0;
    }
    const attack = 1 - Math.exp(-dt / .024), release = 1 - Math.exp(-dt / .15);
    power.fill(0);
    flux.fill(0);
    // _Meter reports 64 logarithmic bins over 78 dB. 16 and 44 split
    // bass, body and air at roughly 145 Hz and 2.55 kHz.
    for (let i = 0; i < 64; i++) {
      const k = i < 16 ? 0 : i < 44 ? 1 : 2;
      const level = unit((spectrum?.[i] - .1) / .9);
      const amp = unit(level * level * (1.1 + .009 * i));
      power[k] += amp * amp;
      flux[k] += Math.max(0, amp - previous[i]);
      previous[i] = amp;
      const target = a ? .78 * amp + .22 * envelope[k] : amp;
      bands[i] += (target - bands[i]) * (target > bands[i] ? attack : release);
    }
    // Positive flux before smoothing. A repeated packet must never retrigger.
    if (detect && !hits.length) {
      const low = flux[0] / 16, body = flux[1] / 28, high = flux[2] / 20;
      const kick = t - lastKick > .115 ? unit((low - .036) * 5.2) : 0;
      const snare = t - lastSnare > .095 ? unit((body + .22 * Math.min(body, high) - .24 * low - .04) * 5.5) : 0;
      const hat = t - lastHat > .052 ? unit((high - .16 * body - .035) * 6.4) : 0;
      if (kick) lastKick = t;
      if (snare) lastSnare = t;
      if (hat) lastHat = t;
      strike(0, kick, snare, hat);
    }
    const blend = a ? .65 : 0;
    for (let k = 0; k < 3; k++) {
      const rms = Math.sqrt(power[k] / (k === 0 ? 16 : k === 1 ? 28 : 20));
      power[k] = unit(1.38 * rms) * (1 - blend) + envelope[k] * blend;
    }
    const overall = Math.max(Math.sqrt(unit(peak)), power[0], power[1], power[2]);
    const energy = overall * (1 - blend) + envelope[3] * blend;
    out.energy += (energy - out.energy) * (energy > out.energy ? attack : release);
    out.bass += (power[0] - out.bass) * (power[0] > out.bass ? attack : release);
    out.mid += (power[1] - out.mid) * (power[1] > out.mid ? attack : release);
    out.high += (power[2] - out.high) * (power[2] > out.high ? attack : release);
  }
  function readPlan(t, from) {
    const nextHit = after(hits, t);
    for (let i = after(hits, from); i < nextHit; i++) {
      const [time, kick, snare, hat] = hits[i];
      strike(t - time, kick, snare, hat);
    }
    out.anticipation = 0;
    for (let i = nextHit; i < hits.length && hits[i][0] < t + .115; i++) {
      const [time, kick] = hits[i];
      out.anticipation = Math.max(out.anticipation, kick * smooth(unit(1 - (time - t) / .115)));
    }
    const nextDrop = after(drops, t);
    const release = drops[nextDrop - 1], pending = drops[nextDrop];
    if (release && release[0] > from) {
      const age = t - release[0];
      out.drop = release[2] * Math.exp(-age / .46);
      wave(age, release[2]);
    }
    out.build = pending && t >= pending[1]
      ? pending[2] * smooth(unit((t - pending[1]) / (pending[0] - pending[1]))) : 0;
    // Look up sustained passages by audible time. Seeking into a chorus
    // restores its visual space without replaying the preceding impact.
    const sectionIndex = after(sections,t);
    const loud = sections[sectionIndex-1], ahead = sections[sectionIndex];
    const lead = out.bpm ? Math.min(5,480/out.bpm) : 3.5;
    out.rise = ahead ? ahead[2]*smooth(unit(1-(ahead[0]-t)/lead)) : 0;
    out.burst = 0;
    out.section = 0;
    if (loud && t < loud[1]+2) {
      const age = t-loud[0];
      const strength = .54+.46*loud[2];
      out.section = strength*smooth(unit(age/.72))*(1-smooth(unit((t-loud[1])/2)));
      out.burst = strength*Math.exp(-age/1.08);
      if (loud[0]>from) wave(age,strength);
    }
    // Missing anchors are intentional. Don't continue the grid through a rest.
    out.phase = 0;
    out.beat = Math.max(out.kick, .65 * out.snare);
    if (!out.bpm) return;
    const next = after(beats, t);
    if (!next) return;
    const age = t - beats[next - 1], period = beats[next] - beats[next - 1];
    if (Math.abs(period * out.bpm / 60 - 1) < .35) out.phase = unit(age / period);
    out.beat = Math.max(out.beat, Math.exp(-age / .096) * unit(out.energy * 3));
  }
  // A contour of sustained pitched sounds, not a vocal classifier. A bright
  // cymbal pushes a spectral centroid upwards even when the note hasn't moved.
  // Instead, follow narrow peaks above the local noise floor in log FFT space.
  function readMelody(spectrum, dt) {
    if (!dt) return;
    const impact = Math.max(out.snare, .72 * out.kick, .48 * out.hat);
    const attack = 1 - Math.exp(-dt / (.067 + .14 * impact));
    const release = 1 - Math.exp(-dt / .105);
    const center = 18 + out.melody * 26;
    let best = 0, pitch = center, strength = 0;
    for (let i = 18; i <= 44; i++) { // ~185 Hz to 2.7 kHz
      const x = unit(spectrum?.[i]);
      let tone = 0;
      if (x > .25 && x > spectrum[i-1] && x >= spectrum[i+1]) {
        const floor = Math.max(spectrum[i-3] + spectrum[i-2], spectrum[i+2] + spectrum[i+3]) * .5;
        tone = smooth(unit((x - .25) / .58)) * smooth(unit((x - floor - .022) / .14));
      }
      tones[i] += (tone - tones[i]) * (tone > tones[i] ? attack : release);
      // A nearby note wins close ties so harmonics don't swap on every frame.
      const score = tones[i] * (1 + .64 * out.singing / (1 + .2 * (i - center) ** 2));
      if (score > best) {
        best = score;
        pitch = i;
        strength = tones[i];
      }
    }
    const presence = unit(strength * (frames.length ? .65 + .49 * envelope[1] : 1));
    out.singing += (presence - out.singing) * (1 - Math.exp(-dt / (presence > out.singing ? .062 : .19)));
    const target = strength > .035 ? (pitch - 18) / 26 : .5;
    const glide = strength > .035 ? .11 + .18 * impact : .6;
    out.melody += (target - out.melody) * (1 - Math.exp(-dt / glide));
  }
  function sample(position, spectrum, peak, playing, dt) {
    const t = Math.max(0, position || 0);
    const step = Math.max(.001, Math.min(.1, dt || 1/60));
    const delta = last == null ? 0 : t - last;
    const jump = delta < -.015 || delta > (playing && live ? Math.max(.16, step * 2) : .05);
    if (jump) clearHits();
    if (playing || jump || last == null) {
      const advance = !jump && live && playing ? Math.max(0, delta) : 0;
      out.kick *= Math.exp(-advance / .118);
      out.snare *= Math.exp(-advance / .086);
      out.hat *= Math.exp(-advance / .052);
      out.drop *= Math.exp(-advance / .46);
      for (const ring of out.waves) ring.age += advance;
      for (const hit of out.snares) hit.age += advance;
      while (out.snares.length && out.snares.at(-1).age>.38) out.snares.pop();
      while (out.waves.length && out.waves.at(-1).age > 1.45) out.waves.pop();
      readMeter(t, spectrum, peak, step, advance > 0);
      // Only emit events crossed since the preceding audible frame.
      // A seek or paused cursor can skip hundreds of intervening hits.
      readPlan(t, last == null && playing ? t - step : t - advance);
      readMelody(spectrum, advance);
    }
    last = t;
    live = playing;
    return out;
  }
  reset();
  return {setPlan, sample, reset};
}

// Apply gains at presentation time. Changing either slider also changes
// fronts already in flight, without accumulating gain in the detector.
function pulseResponse(raw, kickPercent = 100, snarePercent = 100) {
  const gain = value => Number.isFinite(value) ? Math.max(0,Math.min(2,value/100)) : 1;
  const kick = gain(kickPercent), snare = gain(snarePercent);
  const s = {...raw,
    kick:raw.kick*.62*kick, anticipation:raw.anticipation*.62*kick,
    snare:Math.pow(raw.snare,.76)*snare,
    beat:Math.max(raw.beat*Math.min(kick,snare),raw.kick*kick,.65*raw.snare*snare),
  };
  if (kick !== 1) s.waves = raw.waves.map(w => ({
    age:w.age, strength:Math.max(w.release,w.kick*kick),
  })).filter(w => w.strength > 0);
  if (snare !== 1) s.snares = !snare ? [] :
    raw.snares.map(hit => ({age:hit.age, strength:hit.strength*snare}));
  return s;
}
