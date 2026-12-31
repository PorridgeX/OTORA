'use strict';

// node tools/pulse_rhythm_check.js [build/pulse-test-radiant.json]
// Exercise real UI scripts without opening a window or playing any audio.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname, '..', 'ui', name + '.js'), 'utf8');
const create = vm.runInNewContext(read('pulse-rhythm') + '\ncreatePulseRhythm');
const rhythm = create();
const silent = Array(64).fill(0);
const play = (t, spectrum = silent, on = true) => rhythm.sample(t, spectrum, 0, on, 1/60);

for (const [start, end, name] of [[0, 16, 'kick'], [16, 44, 'snare'], [44, 64, 'hat']]) {
  rhythm.reset();
  play(0);
  const meter = silent.slice().fill(.9, start, end);
  const hit = play(.075, meter);
  for (const channel of ['kick', 'snare', 'hat']) assert.equal(hit[channel], Number(channel === name));
  assert.ok(play(.15, meter)[name] < .55);
  assert.equal(play(.16, meter).waves.length, Number(!start));
  assert.equal(play(.16, meter).snares.length, Number(name==='snare'));
}
rhythm.reset();
const plan = {hits:[[1,1,.75,.5]], drops:[[1,.25,.85]], confidence:.9, beats:[.5,1,1.5,4], bpm:120};
rhythm.setPlan(plan);
assert.equal(play(.75).phase, .5);
assert.ok(play(.86).build > .6);
assert.ok(play(.99).anticipation > .9);
const s = play(1);
assert.equal(s.drop, .85);
assert.equal(s.build, 0);
assert.equal(s.waves.length, 1);
assert.equal(s.waves[0].age, 0);
assert.equal(s.snares.length,1);
assert.equal(s.snares[0].age,0);
assert.ok(s.snares[0].strength>.75);
assert.equal(s.kick, 1);
const held = JSON.stringify(s);
assert.equal(JSON.stringify(play(1, silent, false)), held);
assert.equal(JSON.stringify(play(1)), held);
assert.equal(play(3).waves.length, 0);
assert.equal(play(3).snares.length, 0);
assert.equal(play(3.01).phase, 0);
assert.equal(play(.25).kick, 0);
assert.equal(play(1.1).drop, 0);
rhythm.setPlan({...plan, confidence:.1});
assert.equal(play(1.15).bpm, 0);
console.log('Meter, anticipatory attack, hold, release, seek and unreliable beats passed');
rhythm.reset();
rhythm.setPlan({sections:[[10,30,.9]]});
assert.equal(play(4).section,0);
assert.ok(play(9.96).rise>.85);
assert.equal(play(10).waves.length,1);
assert.ok(play(10).burst>.9);
assert.ok(play(25).section>.9);
assert.equal(play(25).waves.length,0);
assert.ok(play(31).section>0 && play(31).section<.6);
assert.equal(play(33).section,0);
assert.equal(play(5).burst,0);
console.log('Section build, impact, sustained space, release and seek passed');
rhythm.reset();
rhythm.setPlan({hits:[[.1,1,0,0],[.22,0,.8,0],[.32,1,.8,0]]});
play(0);
assert.equal(play(.1).waves[0].strength,.6);
const single=play(.22).snares[0].strength;
assert.equal(play(.32).snares[0].strength,single);
assert.equal(play(.33).snares.length,2);
console.log('Snare rolls retain their intensity over a kick');

const response = vm.runInNewContext(read('pulse-rhythm') + '\npulseResponse');
const stroke = play(.34);
const original = JSON.stringify(stroke);
const normal = response(stroke);
assert.equal(normal.kick,stroke.kick*.62);
assert.equal(normal.snare,Math.pow(stroke.snare,.76));
assert.equal(normal.waves[0].strength,.6);
assert.equal(response(stroke,0).kick,0);
assert.equal(response(stroke,0).waves.length,0);
assert.equal(response(stroke,0).snare,normal.snare);
assert.equal(response(stroke,100,0).snares.length,0);
assert.equal(response(stroke,100,0).kick,normal.kick);
assert.equal(response(stroke,0,0).beat,0);
assert.equal(response(stroke,200,200).waves[0].strength,1.2);
assert.equal(response(stroke,0,200).snares[0].strength,2*single);
assert.equal(JSON.stringify(stroke),original);
rhythm.reset();
rhythm.setPlan({...plan, sections:[[1,12,.9]]});
assert.equal(response(play(.95),0,0).anticipation,0);
const quietDrums = response(play(1),0,0);
assert.equal(quietDrums.waves.length,1);
assert.equal(quietDrums.waves[0].strength,quietDrums.burst);
assert.equal(quietDrums.drop,.85);
console.log('Independent drum gains, held fronts and section overrides passed');

// Entering the field before 1.6 s used to write a negative history index
// and switch every later scene to the software fallback.
const createField = vm.runInNewContext(read('pulse-field') + '\ncreatePulseField');
const history = [];
const gl = new Proxy({
  texSubImage2D(...args) { history.push(args.at(-1).slice()); },
}, {get:(target,key) => target[key] ?? (() => {})});
const drawField = createField(gl, () => ({}), '', []);
for (const [trackId,time] of [[1,0],[1,1.53],[1,23],[2,0],[2,2],[2,.02]]) {
  const value = trackId*40;
  const frame = {...normal, trackId, bands:new Float32Array(64).fill(value/255)};
  drawField(() => ({}),540,frame,time);
  assert.equal(history.at(-1).length,4096);
  assert.ok(history.at(-1).every(x => x === value));
}
console.log('Field history pre-roll, track switch and seek to zero passed');

// Isolated midrange peaks, broadband percussion, and pitch changes.
const note = (i, level = .85) => {
  const bins = silent.slice();
  bins[i] = level;
  return bins;
};
for (const rate of [30, 60, 144]) {
  rhythm.reset();
  let frame = 0;
  function sustain(seconds, bins, playing = true) {
    let state;
    for (let i = 0; i < Math.round(rate * seconds); i++) {
      state = rhythm.sample(frame / rate, bins, 1, playing, 1 / rate);
      if (playing) frame++;
    }
    return state;
  }
  const noise = silent.slice().fill(.89, 20);
  const quiet = sustain(.35, noise);
  assert.equal(quiet.singing, 0);
  assert.equal(quiet.melody, .5);
  const soft = sustain(.6, note(22, .5)).singing;
  const {melody, singing} = sustain(.55, note(22));
  assert.ok(melody < .22 && singing > .85 && soft > .2 && soft < .55);
  const crash = noise.slice();
  crash[41] = 1;
  assert.ok(Math.abs(sustain(.075, crash).melody - melody) < .03);
  const high = sustain(.65, note(40)).melody;
  assert.ok(high > .8);
  assert.equal(sustain(.5, note(22), false).melody, high);
  assert.ok(sustain(1.4, silent).singing < .01);
  sustain(.5, note(22));
  const seek = rhythm.sample(50, note(40), 1, true, 1 / rate);
  assert.equal(seek.melody, .5);
  assert.equal(seek.singing, 0);
}
console.log('Melodic contour, tonal strength, percussion rejection, pause and seek passed');

if (process.argv[2]) {
  const actual = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
  for (const rate of [30, 60, 144]) {
    rhythm.reset();
    rhythm.setPlan(actual);
    let drops = 0, maxBuild = 0;
    for (let i = 0; i < rate * actual.envelope.length / actual.fps; i++) {
      const t = i / rate;
      const state = rhythm.sample(t, silent, 0, true, 1/rate);
      assert.ok(state.bands.length === 64 && state.waves.length <= 4);
      assert.ok(state.waves.every(({age}, j) => age >= 0 && (!j || age > state.waves[j-1].age)));
      for (const [key, value] of Object.entries(state)) {
        if (typeof value === 'number' && key !== 'bpm') assert.ok(value >= 0 && value <= 1, key);
      }
      const drop = actual.drops[drops];
      maxBuild = Math.max(maxBuild, state.build);
      if (drop && t >= drop[0]) {
        assert.ok(maxBuild > drop[2] * .97);
        assert.ok(state.drop >= drop[2] * .92);
        assert.ok(state.waves.length);
        drops++;
        maxBuild = 0;
      }
    }
    assert.equal(drops, actual.drops.length);
    console.log(rate, 'fps, timed releases:', drops, 'BPM:', actual.bpm);
  }
}

async function checkPins() {
  const events = [];
  const cfg = {labPulse:true,labLiquid:true};
  const pins = vm.runInNewContext(read('lyric-pins') + '\nLyricPins', {
    cfg, document:{dispatchEvent:e => events.push(e.detail)}, CustomEvent,
    api:async (op, {style}) => {
      assert.equal(op, 'lyricPin');
      if (style === 'classic') throw Error('test failed persistence');
      return true;
    },
  });
  const track = {id:1, releaseKey:'release', albumKey:'guest', artistNames:['Bob', 'Alice']};
  const data = {track:{1:'pulse'}, album:{release:'liquid'}, artist:{alice:'ambient', bob:'classic'}};
  pins.load(data);
  assert.equal(pins.resolve(track, 'ambient'), 'pulse');
  assert.ok(await pins.set('track', track, ''));
  assert.equal(pins.resolve(track, 'ambient'), 'liquid');
  assert.ok(await pins.set('album', track, ''));
  assert.equal(pins.resolve(track, 'ambient'), 'classic');
  assert.ok(await pins.set('artist', 'BOB', ''));
  assert.equal(pins.resolve(track, 'classic'), 'ambient');
  assert.ok(await pins.set('artist', 'Alice', ''));
  assert.equal(pins.resolve(track, 'liquid'), 'liquid');
  const a = pins.set('track', track, 'pulse');
  const b = pins.set('track', track, 'classic');
  assert.equal(pins.get('track', track), 'classic');
  assert.ok(await a);
  assert.equal(await b, false);
  assert.equal(pins.get('track', track), 'pulse');
  assert.equal(events.at(-1).style, 'pulse');
  cfg.labPulse = cfg.labLiquid = false;
  pins.load(data);
  assert.equal(pins.resolve(track, 'ambient'), 'classic');
  assert.equal(await pins.set('track', track, 'pulse'), false);
  cfg.labPulse = true;
  assert.equal(pins.resolve(track,'ambient'),'pulse');
  console.log('Pin precedence, collaboration, release group, failed writes and dormant labs passed');
}
checkPins().catch(error => { console.error(error); process.exitCode = 1; });
