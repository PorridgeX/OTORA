"""Offline visualizer checks with generated meter readings and no audio stream."""

from colorsys import rgb_to_hsv
from io import BytesIO
from itertools import pairwise

from lyrics_check import BRIDGE, ROOT, fixture, point, sync_playwright
from PIL import Image

# Only the test bridge provides the meter. The app runs its own animation frame,
# including the pause decay. Capture after that frame, before WebGL discards it.
METERS = """fallback => {
  if (fallback) {
    const get = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function(type, ...args) {
      return type === 'webgl2' ? null : get.call(this, type, ...args);
    };
  }
  const api = window.pywebview.api, invoke = api.invoke;
  let meter = {}, gpuBusy = false;
  window.driveGpu = active => { gpuBusy = active; };
  api.invoke = async (op, args) => {
    const result = await invoke(op, args);
    if (op === 'status') Object.assign(result.data, meter, {foreground:true, gpuBusy});
    return result;
  };
  window.drive = band => {
    const spectrum = Array(64).fill(0);
    if (band === 'bass') spectrum.fill(.85, 0, 16);
    if (band === 'air') spectrum.fill(.85, 40);
    meter = {spectrum, peak:band ? .6 : 0};
    lyricTest.set(36, !!band);
    Object.assign(state, meter);
    return visual.light.phase;
  };
  const image = document.createElement('canvas');
  image.width = 20;
  image.height = 12;
  const ctx = image.getContext('2d', {willReadFrequently:true});
  ctx.globalCompositeOperation = 'copy';
  window.readLight = () => {
    ctx.drawImage(lightCanvas, 0, 0, 20, 12);
    const pixels = ctx.getImageData(0, 0, 20, 12).data;
    return Array.from(pixels).filter((_, i) => i % 4 !== 3);
  };
  window.sampleLight = () => new Promise(resolve => {
    canvasDirty = true;
    requestAnimationFrame(() => resolve(readLight()));
  });
  window.pulseFrames = (pixels, phase = 0) => {
    const light = visual.light, meter = Array(64).fill(.75);
    light.phase = phase;
    light.render(0, null, 0, pixels);
    const idle = readLight();
    for (let n = 1; n <= 6; ++n) light.render(n / 30, meter, .6, pixels);
    return [idle, readLight()];
  };
  window.coverTone = async (id, color) => {
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    await Artwork.select(id, async () => canvas.toDataURL());
  };
}"""


def verify_entry(page):
    # Pause with a known colour. Only the whole page should fade; never
    # reveal a second, delayed brightness change after the cover has landed.
    page.evaluate("configure({autoHideLyrics:false, spectrum:true})")
    for source in ("coverTone(101, '#135682')", "coverTone(102, '#f75c45')", "Artwork.select(103, () => null)"):
        page.evaluate(source)
        result = page.evaluate("""async () => {
          go('immersive');
          const light = visual.light;
          if (!transition || !light || light.samples !== Artwork.pixels)
            throw Error('Missing current artwork during opening');
          const reads = [];
          do {
            reads.push(+getComputedStyle(lightCanvas).opacity);
            if (light.colors.some((v,i) => Math.abs(v - light.target[i]) > .001))
              throw Error('Stale canvas colour during opening');
            await new Promise(requestAnimationFrame);
          } while (transition || flight);
          reads.push(+getComputedStyle(lightCanvas).opacity);
          return {min:Math.min(...reads), max:Math.max(...reads), frames:reads.length};
        }""")
        assert result["frames"] > 2 and .89 <= result["min"] <= result["max"] <= .91, result
        if source.startswith("coverTone"):
            page.evaluate("back()")
            page.wait_for_function("view==='home' && !transition && !flight && !lightCanvas.isConnected")


def verify_restore(page):
    # Keep a standby request in flight across a restore. Releasing its old
    # reply must not undo the wake-up or delay the first paint.
    result = page.evaluate("""async () => {
      const bridge = window.pywebview.api, invoke = bridge.invoke;
      onVisibility(true);
      while (busy) await new Promise(requestAnimationFrame);
      clearTimeout(pollTimer);
      const old = visual.light;
      releaseLyricBuffers();
      const preview = lightCanvas;
      const frozen = readLight();
      let release;
      bridge.invoke = (op, args) => op === 'status'
        ? new Promise(resolve => { release = resolve; }) : invoke(op, args);
      const pending = poll();
      onVisibility(false);
      const painted = visual.light && lightCanvas !== preview && +lightCanvas.style.opacity > .8;
      const live = readLight();
      bridge.invoke = invoke;
      release({data:{...state, minimized:true}});
      await pending;
      return {retired:!old.canvas, painted, hidden:getActivityLevel()==='hidden',
              size:Math.max(preview.width, preview.height), peak:Math.max(...frozen),
              delta:live.reduce((d,c,i)=>d+Math.abs(c-frozen[i]),0)/live.length};
    }""")
    assert result["retired"] and result["painted"] and not result["hidden"], result
    assert result["size"] <= 192 and result["peak"] > 0 and result["delta"] < 5, result


def verify_cover_palette(page):
    # Use the active renderer with motion disabled. A yellow UI accent should
    # never supply missing colours in these synthetic 48 × 48 cover samples.
    palettes = page.evaluate("""() => {
      const light = visual.light;
      const {samples} = light;
      function sample(...stripes) {
        const pixels = stripes.length ? new Uint8ClampedArray(48 * 48 * 4) : null;
        let pos = 0;
        for (const [rows, r, g, b] of stripes) {
          for (let i = 0; i < rows * 48; i++, pos += 4) pixels.set([r, g, b, 255], pos);
        }
        light.render(0, null, 0, pixels);
        return Array.from(light.target);
      }
      try {
        return {
          absent: sample(),
          gray: sample([16, 31, 31, 31], [20, 134, 134, 134], [12, 244, 244, 244]),
          sky: sample([23, 169, 211, 239], [14, 138, 181, 220], [11, 238, 244, 248]),
          night: sample([26, 17, 29, 51], [16, 39, 64, 98], [4, 79, 110, 146], [2, 225, 80, 58]),
        };
      } finally {
        light.render(0, null, 0, samples);
      }
    }""")
    swatches = {}
    for name, channels in palettes.items():
        assert channels and len(channels) % 3 == 0 and all(0 <= v <= 1 for v in channels), (name, channels)
        swatches[name] = [channels[i:i+3] for i in range(0, len(channels), 3)]
    assert max(palettes["absent"]) < .3, palettes["absent"]
    for name in ("absent", "gray"):
        assert all(max(rgb) - min(rgb) < .10 for rgb in swatches[name]), (name, swatches[name])

    # Ignore nearly neutral highlights. Do not depend on swatch order or
    # exact RGB values after lightness adjustment and colour blending.
    def blue_share(name):
        hues = [rgb_to_hsv(*rgb)[0] * 360 for rgb in swatches[name] if max(rgb) - min(rgb) > .065]
        assert hues, (name, swatches[name])
        return sum(176 <= hue <= 243 for hue in hues) / len(hues)

    assert blue_share("sky") == 1, swatches["sky"]
    assert blue_share("night") > .5, swatches["night"]
    assert sum(palettes["night"]) < sum(palettes["sky"]), swatches


def verify_envelope(page):
    # Drive the common WebGL/2D envelope on a fixed clock. No audio, drawing
    # or wall-clock waits, even on slow software renderers.
    readings = page.evaluate("""() => [24, 30, 60].map(hz => {
      const light = new window.AmbientLight({getContext: type => type === '2d' ? {} : null});
      const loud = Array(64).fill(.85), quiet = Array(64).fill(0);
      function step(hit) {
        light.advance(1 / hz, hit ? loud : quiet, hit ? .6 : 0, 1);
        return light.energy[0];
      }
      let attack = 0, release = 0;
      for (let i = 0; i < hz; ++i) if (step(true) < .9) ++attack;
      for (let i = 0; i < 2 * hz; ++i) if (step(false) > .5) ++release;
      // Alternate strong and weak meter reports, then return to 120 BPM.
      function excursion(hit) {
        let min = Infinity, max = -Infinity;
        for (let i = 0; i < 5 * hz; ++i) {
          step(hit(i));
          if (i < hz) continue;
          const swell = .32 * light.energy[0] + .68 * light.energy[3];
          min = Math.min(swell, min);
          max = Math.max(swell, max);
        }
        return max - min;
      }
      return {hz, attack:(attack + 1) / hz, release:(release + 1) / hz,
              dense:excursion(i => Math.floor((i + .5) / (.075 * hz)) % 2),
              beats:excursion(i => i % (hz / 2) < .075 * hz)};
    })""")
    for result in readings:
        assert result["attack"] <= .2 and .32 <= result["release"] < .6, result
        assert result["dense"] < .13 and result["beats"] > .3, result


def verify_pulse(page):
    # Compare the rendered pixels for the same attack, starting each run at
    # the same phase and with the same cover. Read before WebGL discards it.
    result = page.evaluate("""async () => {
      await coverTone(106, '#4572c1');
      if (!Artwork.pixels) throw Error('Missing synthetic pulse cover');
      await configure({motion:true});
      lyricTest.set(36, true);
      state.spectrum = Array(64).fill(.11).fill(.06, 0, 16).fill(.19, 16, 40);
      state.peak = .018;
      const light = visual.light;
      const difference = (a, b) => a.reduce((sum, v, i) => sum + Math.abs(v - b[i]), 0) / a.length;
      const changes = [];
      for (const ambientPulse of [0, 100, 200]) {
        await configure({ambientPulse});
        light.phase = 0;
        light.render(0, null, 0, Artwork.pixels, true);
        const base = readLight();
        visual.primeLight = true;
        for (let t = 1000; t <= 1200; t += 50) visual.settled = paintLight(t);
        changes.push(difference(base, readLight()));
      }
      // Disable the effect mid-beat. Even a forced repaint with a much
      // louder spectrum should preserve the new static background.
      await configure({ambientPulse:0});
      const stopped = paintLight(1300);
      const phase = light.phase, still = readLight();
      state.spectrum = Array(64).fill(.9);
      state.peak = 1;
      canvasDirty = true;
      const settled = paintLight(1600);
      return {changes, staticDelta:difference(still, readLight()),
              stopped:stopped && settled && light.phase === phase && light.energy.every(v => v === 0)};
    }""")
    off, normal, strong = result["changes"]
    assert off < .1 and normal > 1 and strong > normal + .5, result
    assert result["stopped"] and result["staticDelta"] < .1, result
    return f"0/100/200% pulse RGB deltas {off:.2f}/{normal:.2f}/{strong:.2f}"


def verify_light_balance(page):
    # A uniform cover isolates the renderer from any shadows in the artwork.
    # Check a moving frame too, when the old caption/lyrics seam was strongest.
    frames = page.evaluate("""() => {
      const pixels = new Uint8ClampedArray(48 * 48 * 4).fill(195);
      for (let i = 3; i < pixels.length; i += 4) pixels[i] = 255;
      return pulseFrames(pixels);
    }""")
    spreads = []
    for channels in frames:
        values = [sum(channels[i:i + 3]) / 3 for i in range(0, len(channels), 3)]
        # Allow gentle movement but no large dark regions or sharp changes
        # over one cell of readLight's 20 × 12 grid.
        spread = max(values) - min(values)
        assert 60 < min(values) <= max(values) < 115 and spread < 38, (min(values), max(values))
        for i, value in enumerate(values):
            if i % 20:
                assert abs(value - values[i - 1]) < 16, (i, value, values[i - 1])
            if i >= 20:
                assert abs(value - values[i - 20]) < 16, (i, value, values[i - 20])
        spreads.append(spread)
    return f"idle/peak light spread {spreads[0]:.1f}/{spreads[1]:.1f}"


def verify_smooth_gradient(page):
    # A texel spans several physical pixels when a 4K window upscales the
    # light field. Count isolated bumps on that source grid before scaling.
    jumps = page.evaluate("""() => {
      const canvas = document.createElement('canvas');
      canvas.style.cssText = 'position:fixed;width:3840px;height:2160px;left:-4000px';
      document.body.append(canvas);
      const light = new AmbientLight(canvas, () => {});
      try {
        const gl = light.gl, result = [];
        for (const reduced of [false, true]) {
          const palette = [1,.47,.24,.8,.3,.32,.5,.3,.54,.4,.27,.6,.75,.55,.38];
          light.render(0, null, 0, null, false, 1, 1, reduced, {palette,amount:1});
          const {width:w, height:h} = canvas, rgb = new Uint8Array(4*w*h);
          gl.readPixels(0,0,w,h,gl.RGBA,gl.UNSIGNED_BYTE,rgb);
          let count = 0;
          for (let y=0; y<h; y++) for (let x=1; x<w-1; x++) {
            const i = (y*w+x)*4;
            if (Math.abs(2*rgb[i] - rgb[i-4] - rgb[i+4]) >= 4) count++;
          }
          result.push(count / (w*h));
        }
        return result;
      } finally { light.dispose(); canvas.remove(); }
    }""")
    assert max(jumps) < .001, jumps


def verify_secondary_color(page):
    # A small violet subject on a warm cover can disappear in all four
    # corner averages. Both hues should survive as the light travels.
    frames = page.evaluate("""() => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 48;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#9e5442';
      ctx.fillRect(0, 0, 48, 48);
      ctx.fillStyle = '#db7ad7';
      ctx.fillRect(21, 16, 6, 10);
      const {pixels} = OtoraPalette.analyze(canvas);
      return [0, 1.7, 4.3].flatMap(phase => pulseFrames(pixels, phase));
    }""")
    for channels in frames:
        tint = [b - g for b, g in zip(channels[2::3], channels[1::3])]
        assert sum(v > 20 for v in tint) > len(tint) * .05, "Small violet subject was lost"
        assert sum(v < -5 for v in tint) > len(tint) * .25, "Warm base was lost"


def verify_richness(page):
    # With motion and pulse off, dragging colour must repaint the real lyric
    # background immediately, without relying on a beat or a change event.
    assert page.locator("#pref-visual #ambientRichness").is_visible()
    result = page.evaluate("""async () => {
      await configure({motion:false, ambientPulse:0});
      const cover = document.createElement('canvas');
      const ctx = cover.getContext('2d');
      ctx.fillStyle = '#b29486';
      ctx.fillRect(0, 0, cover.width, cover.height);
      ctx.fillStyle = '#7e94bb';
      ctx.fillRect(cover.width / 2, 0, cover.width / 2, cover.height);
      await Artwork.select(107, async () => cover.toDataURL());
      const input = $('#ambientRichness'), light = visual.light;
      const phase = light.phase;
      const sample = value => {
        input.value = value;
        input.dispatchEvent(new Event('input', {bubbles:true}));
        if (!canvasDirty) throw Error('Colour slider did not trigger paint');
        visual.settled = paintLight(performance.now());
        canvasDirty = false;
        return readLight();
      };
      const frames = [0, 100, 200, 100].map(sample);
      return {frames, stable: phase === light.phase && cfg.ambientPulse === 0 &&
        light.energy.every(v => v === 0) && cfg.motion === false};
    }""")
    assert result["stable"]
    low, default, high, restored = result["frames"]
    assert default == restored

    def tint_range(frame):
        tint = [r - b for r, b in zip(frame[0::3], frame[2::3])]
        return max(tint) - min(tint)

    span = [tint_range(frame) for frame in (low, default, high)]
    assert span[0] < 15 and span[1] > 30 and span[2] > span[1] + 10, span
    return f"0/100/200% tint spread {span}"


def verify_brightness(page, level, ink):
    # Leave the actual glass and backdrop visible, sampling behind their text.
    page.add_style_tag(content=".listenBody, #bar > *, #deck > * {visibility: hidden !important}")
    height = page.viewport_size["height"]
    strip = {"x": int(page.viewport_size["width"] * .85), "y": 0, "width": 1, "height": height}
    rows = (20, height // 2, height * 3 // 4, height - 20)

    def sample(n):
        level.fill(str(n))
        pixels = Image.open(BytesIO(page.screenshot(clip=strip))).convert("L")
        return [pixels.getpixel((0, y)) for y in rows]

    for color in ("auto", "white", "black"):
        ink.select_option(color)
        # Exercise the wash midpoint and both the old and current auto-ink thresholds.
        for levels in (range(43, 46), range(61, 72)):
            samples = [sample(n) for n in levels]
            if color == "auto":
                assert samples[-1][1] > samples[0][1], f"Background stayed fixed at {levels}"
            for n, (before, after) in enumerate(pairwise(samples), levels.start):
                # Allow for rounding when multiple translucent layers are composited.
                assert all(-2 <= b - a <= 8 for a, b in zip(before, after)), (
                    f"{color} brightness {n}→{n+1}: {before}→{after}"
                )


def verify_progress_glow(page):
    # Both waveform bloom and the line marker need room to fade beyond
    # the hit target. Moving back to the middle must clear both margins.
    page.wait_for_function("!chromeMotion && glassAmount()===1 && playLight===1")
    assert page.evaluate("""() => {
      const phase = linePhase;
      const alpha = x => wc.getContext('2d').getImageData(x, Math.floor(wc.height/2), 1, 1).data[3];
      try {
        for (linePhase of [0, 1]) {
          waveform(0, 1);
          const pad = (wc.width - Math.round(wave.clientWidth * devicePixelRatio))/2;
          if (pad < 1 || !alpha(pad - 1) || alpha(0)) return false;
          waveform(1, 1);
          if (alpha(pad - 1) || !alpha(wc.width - pad) || alpha(wc.width - 1)) return false;
          waveform(.5, 1);
          if (alpha(pad - 1) || alpha(wc.width - pad)) return false;
        }
        return true;
      } finally {
        linePhase = phase;
        waveform(currentTime(), trackDuration());
      }
    }""")


def verify_gpu_budget(page):
    wait, evaluate = page.wait_for_function, page.evaluate
    normal = evaluate("lightCanvas.width * lightCanvas.height")
    evaluate("cfg.pauseVisuals = false; cfg.deferAnalysis = true; driveGpu(true)")
    wait("state.foreground && visual.lastReduced && renderInterval === 1000/60")
    assert evaluate("lightCanvas.width * lightCanvas.height") < normal * .6
    evaluate("preferences()")
    cap = page.locator("#pref-general [name=adaptiveFps]")
    switch = page.locator("#pref-general [name=adaptiveGpu]")
    assert switch.is_checked() and cap.input_value() == '60'
    for fps in (60, 45, 30):
        cap.select_option(str(fps))
        assert evaluate("cfg.adaptiveFps") == fps
        counts = evaluate("""() => [60, 120, 144, 165, 240].map(hz => {
          // Feed exact vsync timestamps, independent of host or test load.
          syncRenderBudget();
          let count = 0;
          for (let i = 0; i < 2 * hz; i++) {
            const stamp = 1000 + i * 1000 / hz;
            const due = renderDue(stamp);
            if (due !== renderDue(stamp)) throw Error('Split vsync');
            count += Number(due);
          }
          syncRenderBudget();
          return count;
        })""")
        assert counts == [fps * 2] * 5, (fps, counts)
    # Inspect actual lyric and light updates on the live player clock.
    activity = """async () => {
      const original = syncLines, light = visual.light, draw = light.render;
      let updates = 0, paints = 0;
      syncLines = (...args) => { updates++; return original(...args); };
      light.render = (...args) => { paints++; return draw.apply(light, args); };
      try {
        const start = currentTime();
        await new Promise(resolve => setTimeout(resolve, 650));
        return {updates, paints, elapsed:currentTime() - start};
      } finally {
        syncLines = original;
        light.render = draw;
      }
    }"""
    counts = evaluate(activity)
    assert 0 < counts["paints"] <= counts["updates"] and counts["elapsed"] > .4, counts
    switch.evaluate("el => el.click()")
    wait("state.gpuBusy && !visual.lastReduced && !renderInterval")
    assert cap.is_disabled() and evaluate("lightCanvas.width * lightCanvas.height") == normal
    switch.evaluate("el => el.click()")
    wait("visual.lastReduced && renderInterval === 1000/30")
    freeze = page.locator("#pref-general [name=pauseVisuals]")
    freeze.evaluate("el => el.click()")
    switch.evaluate("el => el.click()")
    wait("visualsPaused() && analysisPaused() && !renderInterval && !$('#gpuPolicy').hidden")
    counts = evaluate(activity)
    assert counts["paints"] == 0 and counts["updates"] and counts["elapsed"] > .4, counts
    switch.evaluate("el => el.click()")
    evaluate("driveGpu(false)")
    wait("!analysisPaused() && !visualsPaused() && $('#gpuPolicy').hidden")
    wait("!state.gpuBusy && !visual.lastReduced && !renderInterval")
    assert evaluate("lightCanvas.width * lightCanvas.height") == normal
    cap.select_option("60")
    evaluate("hide('#mask')")


def verify(page, fallback):
    wait, evaluate = page.wait_for_function, page.evaluate
    page.set_default_timeout(8000)
    page.goto((ROOT / "ui/index.html").as_uri())
    evaluate(BRIDGE, {"lyrics": fixture(), "initial": point(12), "duration": 400})
    evaluate(METERS, fallback)
    evaluate("boot()")
    wait("window.otoraReady && lyrics.synced")
    verify_envelope(page)
    flat_deck = """() => {
      const style = selector => getComputedStyle(document.querySelector(selector));
      return style('#deck').backgroundImage === 'none' &&
        style('#transport').backgroundImage === 'none' &&
        style('#transport .primary').backgroundImage === 'none' &&
        style('#transport .primary').boxShadow === 'none' &&
        style('#elapsed').textShadow === 'none';
    }"""
    assert evaluate(flat_deck)
    verify_entry(page)
    field = page.locator("#field")
    toggle = page.locator('#listenTools [data-act="spectrum"]')
    assert field.is_hidden()
    wait("visual.light && !visual.fault && +getComputedStyle(lightCanvas).opacity > .5")
    assert evaluate("!!visual.light.gl") is not fallback
    assert evaluate("!!visual.light.ctx") is fallback
    idle = evaluate("sampleLight()")
    assert evaluate("listening.classList.contains('noCover')")
    assert max(idle) < 100
    start = evaluate("drive('bass')")
    wait("visual.light.energy[0] > .65 && visual.light.energy[3] > .25")
    assert evaluate("visual.light.phase") > start
    live = evaluate("sampleLight()")
    assert max(idle) > 0 and max(live) > 0
    assert max(live) < 120
    assert max(max(live[i:i+3]) - min(live[i:i+3]) for i in range(0, len(live), 3)) < 26
    delta = sum(abs(a - b) for a, b in zip(idle, live)) / len(live)
    assert delta > 1, f"Canvas did not respond to bass ({delta:.2f})"
    verify_progress_glow(page)
    verify_gpu_budget(page)
    evaluate("drive('air')")
    wait("visual.light.energy[2] > .65 && visual.light.energy[0] < .3")
    coasting = evaluate("drive(null)")
    wait("visual.light.energy[2] < .55 && visual.light.energy[2] > .05")
    assert not evaluate("visual.settled")
    wait("visual.settled && visual.light.energy.every(v => v < .01)")
    paused = evaluate("visual.light.phase")
    assert paused > coasting
    wait("visual.light.rest === 1 && +getComputedStyle(document.querySelector('.lightLayer .ambientShade')).opacity > .99")
    page.wait_for_timeout(140)
    assert evaluate("visual.light.phase") == paused
    evaluate("preferences('visual')")
    dim = page.locator("#pref-visual [name=ambientDimming]")
    assert dim.is_checked()
    for level in (0, 1):
        dim.evaluate("el => el.click()")
        wait(f"+getComputedStyle(document.querySelector('.lightLayer .ambientShade')).opacity === {level}")
        assert evaluate("visual.light.phase") == paused
    evaluate("hide('#mask')")
    verify_restore(page)

    toggle.click()
    wait("!cfg.spectrum && +getComputedStyle(lightCanvas).opacity === 0")
    evaluate("drive('bass')")
    page.wait_for_timeout(220)
    assert evaluate("visual.light.phase") == paused
    toggle.click()
    wait("cfg.spectrum && visual.light.energy[0] > .4")
    evaluate("configure({motion:false})")
    wait("visual.light.energy.every(v => v === 0)")
    stopped = evaluate("visual.light.phase")
    evaluate("drive('air')")
    page.wait_for_timeout(220)
    assert evaluate("visual.light.phase") == stopped
    assert evaluate("visual.light.energy.every(v => v === 0)")
    page.locator('[data-act="lyricStyle.classic"]').click()
    assert field.is_visible()
    assert page.locator("#light").is_hidden()
    assert evaluate(flat_deck)
    page.locator('[data-act="lyricStyle.ambient"]').click()
    assert field.is_hidden()
    wait("+getComputedStyle(lightCanvas).opacity > .5")
    assert not evaluate(flat_deck)
    verify_cover_palette(page)
    evaluate("configure({autoBrightness:true, lyricInk:'auto'})")
    evaluate("coverTone(101, '#17202a')")
    assert not evaluate("listening.classList.contains('noCover')")
    assert not evaluate("listening.classList.contains('darkInk')")
    evaluate("coverTone(103, '#fa267a')")
    wait("visual.light.samples === Artwork.pixels && Math.max(...visual.light.colors) > .8")
    evaluate("Artwork.select(104, () => null)")
    wait("listening.classList.contains('noCover') && !visual.light.samples")
    assert evaluate("Math.max(...visual.light.colors) < .25")
    assert max(evaluate("sampleLight()")) < 100
    evaluate("coverTone(102, '#fff9f3')")
    assert not evaluate("listening.classList.contains('noCover')")
    assert evaluate("listening.classList.contains('darkInk')")
    page.locator('#listenTools [data-act="lyricOptions"]').click()
    for name in ("lyricInk", "autoBrightness", "lyricBrightness"):
        assert not page.locator(f"#pref-lyrics [name={name}]").count()
    page.locator("#tab-visual", has_text="外观设置").click()
    level = page.locator("#pref-visual #lyricBrightness")
    ink = page.locator('#pref-visual [name="lyricInk"]')
    auto = page.locator("#pref-visual [name=autoBrightness]")
    assert auto.is_checked()
    level.press("Home")
    wait("!cfg.autoBrightness && cfg.lyricBrightness===0 && !listening.classList.contains('darkInk')")
    assert not auto.is_checked()
    ink.select_option("black")
    wait("listening.classList.contains('darkInk')")
    level.press("End")
    wait("cfg.lyricBrightness===100")
    ink.select_option("white")
    wait("!listening.classList.contains('darkInk')")
    evaluate("Artwork.select(105, () => null)")
    wait("listening.classList.contains('noCover') && !visual.light.samples")
    verify_brightness(page, level, ink)
    pulse = verify_pulse(page)
    balance = verify_light_balance(page)
    if not fallback:
        verify_smooth_gradient(page)
    verify_secondary_color(page)
    richness = verify_richness(page)
    assert not evaluate("!!visual.fault")
    print("Canvas 2D" if fallback else "WebGL 2",
          f"passed: audio response (mean RGB change {delta:.2f}), {pulse}, {balance}, {richness}, "
          "GPU budget, 30/45/60 fps, pause, styles, cover colours, brightness and ink")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True,
            args=["--allow-file-access-from-files", "--disable-background-networking",
                  "--enable-unsafe-swiftshader", "--mute-audio"],
        )
        try:
            for fallback in (False, True):
                errors = []
                tab = browser.new_page(offline=True, viewport={"width": 1120, "height": 710})
                tab.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                try:
                    verify(tab, fallback)
                finally:
                    tab.close()
                    if errors:
                        raise AssertionError(errors)
        finally:
            browser.close()
