/* OTORA · diffuse light behind the immersive player.
 * Only the extracted colour swatches reach the shader, never the cover itself.
 */
(() => {
  'use strict';
  const vertex = `#version 300 es
  out vec2 uv;
  void main() {
    vec2 p = vec2(float((gl_VertexID<<1)&2), float(gl_VertexID&2));
    uv = vec2(p.x, 1.-p.y);
    gl_Position = vec4(p*2.-1., 0., 1.);
  }`;

  const fragment = `#version 300 es
  precision highp float;
  precision highp int;
  in vec2 uv;
  out vec4 pixel;
  uniform vec3 paint[5];
  uniform vec4 energy;
  uniform float clock, aspect;
  uniform sampler2D drift;

  // Cubic interpolation across the cells of a periodic two-channel noise map.
  vec2 mist(vec2 p) {
    vec2 t = fract(p);
    return texture(drift, (floor(p)+t*t*(3.-2.*t)+.5)/64.).rg*2.-1.;
  }
  float diffuse(vec2 p, vec2 focus, vec2 stretch, float slant) {
    vec2 q = p-focus;
    q.x += slant*q.y;
    q *= stretch;
    return exp2(-dot(q,q));
  }
  float dither8() {
    // This canvas is upscaled on large displays. Distribute rounding errors
    // between adjacent texels without magnifying random clusters or flicker.
    float phase = dot(gl_FragCoord.xy, vec2(.06711056, .00583715));
    return (fract(52.9829189 * fract(phase)) - .5) / 255.;
  }
  // Flow through four broad colour fields. Bass pushes the boundaries out
  // from the sleeve. The higher bands bend and light the opposite edges.
  vec3 flow(vec2 lens, vec2 a, vec2 b, vec2 depth, vec2 middle) {
    float low = energy.x, mid = energy.y, air = energy.z, beat = energy.w;
    float swell = .32*low + .68*beat;
    vec2 q = lens - vec2(.26, .48);
    q *= 1. - .20*swell*exp2(-dot(q,q)*2.);
    q += vec2(.26,.48) + (.032+.074*mid)*depth + (.018+.036*air)*middle;
    float bloom = diffuse(q,vec2(.14,.25)+vec2(.11,.15)*a,
                          vec2(4.6,4.2)/(1.+.44*swell),.23);
    float sky = diffuse(q,vec2(.63,.15)+vec2(.21,.14)*b,
                        vec2(3.28,4.15)/(1.+.23*mid),-.56);
    float tide = diffuse(q,vec2(.34,.91-.08*beat)-vec2(.23,.145)*b,
                         vec2(4.2,3.9)/(1.+.32*swell),-.4);
    float edge = diffuse(q,vec2(.92,.62)-vec2(.11,.25)*a,
                         vec2(4.6,3.6)/(1.+.29*air),.18);
    vec4 weights = vec4(bloom,sky,tide,edge);
    // Leave soft tails on each light. Normalise the colour separately
    // from its intensity so a gap between lights never fades to black.
    weights *= .25 + .75*weights;
    float density = dot(weights, vec4(1.));
    vec3 base = mix(mix(paint[0], paint[1], uv.x), mix(paint[2], paint[3], uv.x), uv.y);
    vec3 hue = (weights.x*paint[0] + weights.y*paint[1] +
                weights.z*paint[2] + weights.w*paint[3] + .11*base) / (density+.11);
    // Carry a smaller colour detail from the artwork through the gaps.
    float accent = diffuse(q,vec2(.52,.54)+vec2(.17,.21)*vec2(a.y,b.y),
                           vec2(5.3,3.7)/(1.+.19*mid),-.46);
    hue = mix(hue, paint[4], accent*.79);
    float glow = dot(weights, vec4(.39+.52*swell, .36+.46*mid, .34+.42*beat, .31+.39*air));
    vec3 dye = vec3(.03,.036,.046) + .045*base + hue*(.285+glow/(.85+.45*density)+accent*(.13+.14*air));
    dye *= 1.+.108*depth.x+.068*middle.y+.045*middle.x+.058*depth.y;
    // A single soft highlight roll-off keeps white text readable anywhere.
    // Layout-shaped masks would leave a seam where caption and lyrics meet.
    float power = dot(dye*dye,vec3(.23,.64,.13))/(.40*.40);
    return dye * inversesqrt(sqrt(1.+power*power));
  }
  void main() {
    float t = clock;
    vec2 scale = vec2(clamp(aspect*.56, .74, 1.48), 1.);
    vec2 a = vec2(sin(t),cos(t*.73));
    vec2 b = vec2(cos(.56*t+.3),sin(.89*t-.9));
    vec2 p = uv*scale;
    vec2 depth = mist(p*1.64 + .43*a + 12.72);
    vec2 middle = mist(p*3.26 - .38*depth + .52*b + 28.32);
    vec2 soft = mist(p*5.87 + .49*middle - .51*a - 7.5);
    vec2 lens = uv + (.112*depth+.049*middle+.014*soft)/scale;
    pixel = vec4(flow(lens,a,b,depth,middle) + dither8(),1.);
  }`;

  function program(gl) {
    const pipeline = gl.createProgram();
    try {
      for (const [type, source] of [
        [gl.VERTEX_SHADER, vertex],
        [gl.FRAGMENT_SHADER, fragment],
      ]) {
        const shader = gl.createShader(type);
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        gl.attachShader(pipeline, shader);
        gl.deleteShader(shader);
      }
      gl.linkProgram(pipeline);
      if (!gl.getProgramParameter(pipeline, gl.LINK_STATUS)) {
        throw new Error(gl.getProgramInfoLog(pipeline));
      }
      return pipeline;
    } catch (error) {
      gl.deleteProgram(pipeline);
      throw error;
    }
  }


  const saturate = (x) => Math.min(1, Math.max(0, Number(x) || 0));
  const silenceHold = .55;
  const graphite = [
    .20, .21, .21,
    .11, .12, .13,
    .13, .14, .14,
    .16, .17, .18,
    .17, .17, .19,
  ];
  // Match the four moving lights to broad regions of the square cover sample.
  // A local colour can light its own corner without recolouring the whole room.
  const lights = [[.07, .09], [.54, .22], [.36, .83], [.86, .64]];
  function palette(data) {
    if (!data) return graphite;
    const side = Math.sqrt(data.length / 4);
    const pixels = [];
    for (let i = 0; i < data.length; i += 4) {
      if (!data[i + 3]) continue;
      const r = data[i] / 255, g = data[i + 1] / 255, b = data[i + 2] / 255;
      const chroma = Math.max(r, g, b) - Math.min(r, g, b);
      // Give coloured areas a modest advantage over lettering and black borders.
      // Cap the bonus early so a small bright accent cannot dominate the image.
      const weight = data[i + 3] * (.32 + .68 * saturate(chroma / .14));
      const x = (i / 4 % side + .5) / side, y = (Math.floor(i / 4 / side) + .5) / side;
      pixels.push({r, g, b, weight, x, y});
    }
    if (!pixels.length) return graphite;
    const corners = lights.flatMap(([x, y]) => {
      const weights = pixels.map(p => p.weight * Math.exp(-16 * ((p.x - x) ** 2 + (p.y - y) ** 2)));
      // Refine the local average toward the most common shades. Outliers
      // (small logos, glare) fade out without quantising the result to a hue.
      let r = 0, g = 0, b = 0;
      for (let pass = 0; pass < 3; pass++) {
        let red = 0, green = 0, blue = 0, total = 0;
        for (let i = 0; i < pixels.length; i++) {
          const p = pixels[i];
          const d = (p.r - r) ** 2 + (p.g - g) ** 2 + (p.b - b) ** 2;
          const w = pass ? weights[i] / (.055 + d) : weights[i];
          red += p.r * w;
          green += p.g * w;
          blue += p.b * w;
          total += w;
        }
        r = red / total;
        g = green / total;
        b = blue / total;
      }
      // Lift shadows for the dark backdrop, keeping the original hue and
      // differences in saturation. A neutral sample stays neutral.
      const high = Math.max(r, g, b);
      const lift = 1 / Math.sqrt(Math.max(.05, high));
      const gain = Math.min(1.85, high / Math.max(.001, high - Math.min(r, g, b)));
      return [r, g, b].map(v => saturate((high - (high - v) * gain) * lift));
    });
    // The artwork sampler already rejects stray pixels and merges nearby
    // hues. Retain its most distinct secondary hue even on a small subject.
    const picks = window.OtoraPalette?.swatches(data) ?? [];
    const rgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
    let accent = [0, 1, 2].map(i => (corners[i] + corners[i + 3] + corners[i + 6] + corners[i + 9]) / 4);
    if (picks.length > 1) {
      const main = rgb(picks[0]);
      let best = 0;
      for (const hex of picks.slice(1)) {
        const color = rgb(hex);
        const distance = color.reduce((sum, v, i) => sum + (v - main[i]) ** 2, 0);
        if (distance <= best) continue;
        best = distance;
        const high = Math.max(...color);
        accent = color.map(v => saturate(high - (high - v) * 2.2));
      }
    }
    return corners.concat(accent);
  }

  // Change saturation and the separation between the five hues without
  // changing their light levels or the animation's phase. Work on the
  // swatches, not every pixel, and never feed the adjustment into a fade.
  function enrich(colors, amount, out) {
    if (amount === 1) return colors;
    const mean = c => (colors[c] + colors[c+3] + colors[c+6] + colors[c+9]) * .25;
    const r = mean(0), g = mean(1), b = mean(2);
    const base = .23*r + .64*g + .13*b;
    const tint = .45 * (1 - amount);
    for (let i = 0; i < colors.length; i += 3) {
      const gray = .23*colors[i] + .64*colors[i+1] + .13*colors[i+2];
      const mix = gray * (1 - amount);
      out[i] = saturate(mix + colors[i]*amount + (r - base)*tint);
      out[i+1] = saturate(mix + colors[i+1]*amount + (g - base)*tint);
      out[i+2] = saturate(mix + colors[i+2]*amount + (b - base)*tint);
    }
    return out;
  }

  class AmbientLight {
    static palette = palette;

    constructor(canvas, onRestore) {
      const gl = canvas.getContext('webgl2', {
        alpha: true,
        antialias: false,
        depth: false,
        stencil: false,
        preserveDrawingBuffer: false,
        powerPreference: 'low-power',
      });
      this.gl = gl;
      this.canvas = canvas;
      this.adjusted = new Float32Array(graphite.length);
      this.energy = new Float32Array(4);
      this.envelope = new Float32Array(4);
      this.bass = 0;
      this.loudness = 0;
      this.phase = 0;
      this.rest = 0;
      this.silence = 0;
      this.last = null;
      if (!gl) {
        this.ctx = canvas.getContext('2d');
        if (!this.ctx) throw new Error('No canvas renderer');
        return;
      }
      this.init();
      this.onLoss = (event) => {
        event.preventDefault();
        this.lost = true;
      };
      this.onRestore = () => {
        this.init();
        this.lost = false;
        onRestore?.();
      };
      canvas.addEventListener('webglcontextlost', this.onLoss);
      canvas.addEventListener('webglcontextrestored', this.onRestore);
    }

    init() {
      const gl = this.gl;
      const pass = (this.pass = program(gl));
      gl.useProgram(pass);
      this.uniform = {};
      for (const name of ['aspect', 'clock', 'energy', 'paint[0]', 'drift']) {
        this.uniform[name] = gl.getUniformLocation(pass, name);
      }
      this.noise = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this.noise);
      const bytes = new Uint8Array(64 * 64 * 2);
      let seed = 0x52bc47;
      for (let i = 0; i < bytes.length; ++i) {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        bytes[i] = seed >>> 24;
      }
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RG8, 64, 64, 0, gl.RG, gl.UNSIGNED_BYTE, bytes);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.uniform1i(this.uniform.drift, 0);
      this.warmed = false;
    }

    prepare(pixels) {
      if (pixels !== this.samples || !this.target) {
        this.samples = pixels;
        this.target = palette(pixels);
        if (!this.colors) this.colors = new Float32Array(this.target);
      }
      // ANGLE may defer pipeline creation until the first draw. A tiny
      // detached draw issues that work without advancing the audio clock.
      if (this.gl && !this.lost && !this.warmed && !this.canvas.isConnected) {
        const gl = this.gl;
        gl.viewport(0, 0, 4, 4);
        gl.uniform3fv(this.uniform['paint[0]'], this.colors);
        gl.uniform1f(this.uniform.aspect, 1);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        gl.flush();
        this.warmed = true;
      }
    }

    // Capture a new peak immediately, then let it relax across several 75 ms
    // meter reports. Ease the visible light towards that envelope so a second
    // hit during the release doesn't produce a hard corner in the brightness.
    follow(band, target, rise, decay) {
      const held = target + Math.max(0, this.envelope[band] - target) * decay;
      this.envelope[band] = held;
      this.energy[band] += (held - this.energy[band]) * rise;
    }

    // Match the meter's linear peak and 78 dB FFT scales. Require both to
    // fall below about -70 dBFS; leave a small noise margin before waking.
    static isSilent(spectrum, peak, resting = false) {
      return !spectrum || (saturate(peak) <= (resting ? .00063 : .00032) &&
        !spectrum.some(value => value > (resting ? .18 : .10)));
    }

    respond(dt, spectrum, peak, strength) {
      const rise = 1 - Math.exp(-dt / .07), decay = Math.exp(-dt / .48);
      let bass = 0;
      for (let band = 0; band < 3; band++) {
        const start = band === 0 ? 0 : band === 1 ? 16 : 40;
        const end = band === 0 ? 16 : band === 1 ? 40 : 64;
        let power = 0, max = 0;
        for (let i = start; i < end; i++) {
          const value = saturate(spectrum[i]);
          power += value * value;
          max = Math.max(max, value);
        }
        const level = Math.sqrt(power / (end - start)) + .18 * max;
        if (!band) bass = level;
        const target = Math.min(1.25, strength * level);
        this.follow(band, target, rise, decay);
      }
      const volume = Math.sqrt(saturate(peak));
      // Compare the raw attack to a rolling floor *before* smoothing. The
      // FFT arrives on a log scale, so even a small difference can be a kick.
      const baseline = 1 - Math.exp(-dt * 2.6);
      this.bass += (bass - this.bass) * baseline;
      this.loudness += (volume - this.loudness) * baseline;
      const attack = 5.8 * Math.max(0, bass - this.bass) +
        2.4 * Math.max(0, volume - this.loudness);
      const pulse = Math.min(1.4, strength * saturate(attack));
      this.follow(3, pulse, rise, decay);
    }

    advance(dt, spectrum, peak, strength) {
      // Pause immediately starts coasting. Brief rests between notes do not.
      if (!spectrum) this.silence = silenceHold;
      else if (AmbientLight.isSilent(spectrum, peak, this.silence >= silenceHold)) {
        this.silence = Math.min(silenceHold, this.silence + dt);
      } else this.silence = 0;
      const resting = this.silence >= silenceHold;
      this.rest = saturate(this.rest + (resting ? dt / 1.6 : -dt / 1.05));
      const speed = 1 - this.rest * this.rest * (3 - 2 * this.rest);
      const levels = this.energy;
      if (!strength || resting) {
        // Decay from the displayed frame, even on a transient. Clear the
        // residual energy exactly once the moving field comes to a stop.
        const fade = strength && speed ? Math.exp(-dt / .28) : 0;
        for (let i = 0; i < levels.length; ++i) levels[i] *= fade;
        this.envelope.fill(0);
        this.bass = this.loudness = 0;
      } else this.respond(dt, spectrum, peak, strength * speed);
      // Integrate speed, never the absolute playback clock. Both pausing
      // and resuming can reverse mid-ramp without shifting the pattern.
      this.phase += dt * speed * (.14 * strength + .23 * levels[0] + .13 * levels[1] + .48 * levels[3]);
    }

    render(time, spectrum, peak, pixels, opening = false, strength = 1, richness = 1, reduced = false, mix = null) {
      if (!this.canvas || this.lost) return true;
      const { gl, canvas, uniform: u } = this;
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return true;
      const budget = gl ? (reduced ? 135000 : 420000) : (reduced ? 40000 : 80000);
      const scale = Math.min(window.devicePixelRatio || 1, 1.35, Math.sqrt(budget / (w * h)));
      const width = Math.max(1, Math.round(w * scale)), height = Math.max(1, Math.round(h * scale));
      if (width !== canvas.width) canvas.width = width;
      if (height !== canvas.height) canvas.height = height;
      // A new paused canvas opens already at rest. Never reset a restored
      // phase or count elapsed time from a long sleep as a single wake step.
      if (opening && !spectrum && this.last == null && !this.phase && !this.rest) this.rest = 1;
      const elapsed = this.last ? Math.max(0, time - this.last) : 1 / 60;
      const dt = !time ? 0 : this.rest === 1 && elapsed > .25 ? 1 / 60 : Math.min(.15, elapsed);
      this.last = time;
      this.prepare(pixels);
      let settled = true;
      // Reopening after a track change elsewhere must not blend the last
      // visited song back into the current artwork.
      const blend = dt && !opening ? 1 - Math.exp(-dt * 3.5) : 1;
      for (let i = 0; i < this.target.length; ++i) {
        const color = this.target[i];
        const target = mix?.palette ? color + (mix.palette[i] - color) * mix.amount : color;
        const delta = target - this.colors[i];
        this.colors[i] += delta * blend;
        if (Math.abs(delta) > .003) settled = false;
      }
      if (time === 0) {
        this.energy.fill(0);
        this.envelope.fill(0);
        this.bass = this.loudness = 0;
        this.rest = this.silence = 0;
      } else {
        // The low-load preview draws at ~8 Hz. Integrate the same short
        // envelope steps as the live score but paint only the final frame.
        const steps = Math.max(1, Math.round(dt * 30));
        for (let i = 0; i < steps; i++) this.advance(dt / steps, spectrum, peak, strength);
      }
      const colors = enrich(this.colors, richness, this.adjusted);
      if (!gl) this.paintFallback(width, height, colors);
      else {
        gl.viewport(0, 0, width, height);
        gl.bindTexture(gl.TEXTURE_2D, this.noise);
        gl.uniform3fv(u['paint[0]'], colors);
        gl.uniform4fv(u.energy, this.energy);
        gl.uniform1f(u.aspect, w / h);
        gl.uniform1f(u.clock, this.phase);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        this.warmed = true;
      }
      return settled && (time === 0 || (this.rest === 1 && this.silence === silenceHold) ||
        (!strength && !this.rest && !this.silence));
    }

    // Keep the same palette and musical timing on devices without WebGL 2.
    paintFallback(w, h, colors) {
      const ctx = this.ctx, t = this.phase;
      const [low, mid, air, beat] = this.energy;
      ctx.setTransform(w, 0, 0, h, 0, 0);
      // Use the same highlight curve on the gradient stops as in WebGL.
      // Interpolating these bounded colours keeps overlapping lights legible.
      const tint = (index, gain) => {
        const i = index * 3;
        const r = .03 + gain * colors[i], g = .036 + gain * colors[i + 1], b = .046 + gain * colors[i + 2];
        const power = (.23 * r*r + .64 * g*g + .13 * b*b) / (.40 * .40);
        const scale = 255 / Math.sqrt(Math.sqrt(1 + power * power));
        return `${r * scale},${g * scale},${b * scale}`;
      };
      const base = ctx.createLinearGradient(0, 0, 1, 1);
      base.addColorStop(0, `rgb(${tint(0, .31)})`);
      base.addColorStop(1, `rgb(${tint(3, .31)})`);
      ctx.fillStyle = base;
      ctx.fillRect(0, 0, 1, 1);
      const glow = (index, x, y, strength) => {
        const gradient = ctx.createRadialGradient(x,y,0,x,y,(index === 4 ? .38 : .57)+.19*strength);
        const rgb = tint(index, .58 + strength * .34);
        gradient.addColorStop(0, `rgba(${rgb},.83)`);
        gradient.addColorStop(.25, `rgba(${rgb},.70)`);
        gradient.addColorStop(.75, `rgba(${rgb},.13)`);
        gradient.addColorStop(1, `rgba(${rgb},0)`);
        ctx.fillStyle = gradient;
        ctx.fillRect(0,0,1,1);
      };
      glow(0, .13+.10*Math.sin(t), .225+.14*Math.cos(.73*t), .32*low+.68*beat);
      glow(1, .61+.25*Math.cos(.56*t), .08+.14*Math.sin(.89*t), mid);
      glow(2, .27-.22*Math.cos(.56*t), .94-.16*Math.sin(.89*t)-.08*beat, .45*low+.55*beat);
      glow(3, .99-.12*Math.sin(t), .62-.31*Math.cos(.73*t), air);
      glow(4, .52+.17*Math.cos(t*.73), .54+.21*Math.sin(t*.89-.9), .5*mid);
    }

    // Only on retirement. Preserve the light field (no UI or artwork) at
    // thumbnail size, then release the entire WebGL context as usual.
    freezeInto(still) {
      const {canvas, gl} = this;
      if (!canvas || this.lost || !this.colors || !canvas.width || !canvas.height) return false;
      const scale = Math.min(1, 192 / Math.max(canvas.width, canvas.height));
      still.width = Math.max(1, Math.round(canvas.width * scale));
      still.height = Math.max(1, Math.round(canvas.height * scale));
      const ctx = still.getContext('2d', {willReadFrequently: true});
      if (!ctx) return false;
      // preserveDrawingBuffer is off. Re-issue the last draw with the same
      // uniforms before copying, without advancing the pulse or music clock.
      if (gl) gl.drawArrays(gl.TRIANGLES, 0, 3);
      ctx.drawImage(canvas, 0, 0, still.width, still.height);
      return true;
    }

    dispose() {
      if (!this.canvas) return;
      this.canvas.removeEventListener('webglcontextlost', this.onLoss);
      this.canvas.removeEventListener('webglcontextrestored', this.onRestore);
      // A detached canvas still owns its swap chain. This renderer and its
      // canvas are retired together, so no listener should restore this one.
      this.canvas.width = this.canvas.height = 1;
      if (this.gl) {
        this.gl.useProgram(null);
        this.gl.bindTexture(this.gl.TEXTURE_2D, null);
        this.gl.deleteTexture(this.noise);
        this.gl.deleteProgram(this.pass);
        this.gl.getExtension('WEBGL_lose_context')?.loseContext();
      }
      this.gl = this.canvas = this.pass = this.noise = this.uniform = this.samples = null;
      this.ctx = null;
    }
  }
  window.AmbientLight = AmbientLight;
})();
