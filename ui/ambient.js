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
  uniform vec3 paint[4];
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
  float grain() {
    uvec2 pt = uvec2(gl_FragCoord.xy);
    uint s = (pt.x*1597334677u) ^ (pt.y*3812015801u);
    s = (s ^ (s >> 16u)) * 2246822519u;
    s = (s ^ (s >> 13u)) * 3266489917u;
    return float((s ^ (s >> 16u)) & 1023u)/1023.-.5;
  }
  // Flow through four broad colour fields. Bass pushes the boundaries out
  // from the sleeve. The higher bands bend and light the opposite edges.
  vec3 flow(vec2 lens, vec2 a, vec2 b, vec2 depth, vec2 middle) {
    float low = energy.x, mid = energy.y, air = energy.z, beat = energy.w;
    float swell = .32*low + .68*beat;
    vec2 q = lens - vec2(.26, .48);
    q *= 1. - .38*swell*exp2(-dot(q,q)*2.);
    q += vec2(.26,.48) + (.052+.095*mid)*depth + (.025+.052*air)*middle;
    float bloom = diffuse(q,vec2(.13,.225)+vec2(.10,.14)*a,
                          vec2(3.6,3.4)/(1.+.68*swell),.23);
    float sky = diffuse(q,vec2(.625,.105)+vec2(.235,.195)*b,
                        vec2(2.45,3.18)/(1.+.26*mid),-.56);
    float tide = diffuse(q,vec2(.38,.94-.08*beat)-vec2(.28,.164)*b,
                         vec2(3.06,3.02)/(1.+.56*swell),-.4);
    float edge = diffuse(q,vec2(.99,.59)-vec2(.12,.35)*a,
                         vec2(4.1,2.64)/(1.+.37*air),.18);
    vec4 weights = vec4(bloom,sky,tide,edge);
    weights *= weights;
    float density = dot(weights, vec4(1.));
    // Keep a little of the underlying cover between moving pools of light.
    vec3 base = mix(mix(paint[0], paint[1], uv.x), mix(paint[2], paint[3], uv.x), uv.y);
    vec3 hue = (weights.x*paint[0] + weights.y*paint[1] +
                weights.z*paint[2] + weights.w*paint[3] + .18*base) / (density+.32);
    float glow = dot(weights, vec4(.34+.66*swell, .34+.38*mid, .32+.64*beat, .28+.46*air));
    vec3 dye = vec3(.039,.043,.051) + .15*base + hue*(.35+glow);
    dye += (.045+.09*swell)*max(0.,middle.x+depth.y)*mix(paint[1],paint[2],uv.y);
    // A soft contrast floor stays behind the caption and active lyrics,
    // while light can travel along the top, lower edge and right margin.
    float lyrics = smoothstep(.31,.51,uv.x) * smoothstep(.04,.32,uv.y)
                 * (1.-smoothstep(.69,.98,uv.y));
    float caption = smoothstep(.55,.78,uv.y)*(1.-smoothstep(.36,.57,uv.x));
    float text = max(lyrics, caption);
    dye *= (.95+.09*depth.x+.05*middle.y)*(1.-.24*text);
    float limit = mix(.57,.27,text);
    float luma = dot(dye,vec3(.24,.64,.12))/limit;
    return dye * inversesqrt(sqrt(1.+luma*luma*luma*luma));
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
    pixel = vec4(flow(lens,a,b,depth,middle) + grain()*.012,1.);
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
  const graphite = [
    .20, .21, .21,
    .11, .12, .13,
    .13, .14, .14,
    .16, .17, .18,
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
    return lights.flatMap(([x, y]) => {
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
      const gain = Math.min(1.62, high / Math.max(.001, high - Math.min(r, g, b)));
      return [r, g, b].map(v => saturate((high - (high - v) * gain) * lift));
    });
  }

  class AmbientLight {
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
      this.energy = new Float32Array(4);
      this.envelope = new Float32Array(4);
      this.bass = 0;
      this.loudness = 0;
      this.phase = 0;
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

    advance(dt, spectrum, peak, strength) {
      const levels = this.energy;
      if (!spectrum) {
        // A pause stops the drift immediately. Fade from the displayed level
        // even if a recent transient hasn't reached its peak yet.
        const fade = Math.exp(-dt / .28);
        for (let i = 0; i < levels.length; ++i) levels[i] *= fade;
        this.envelope.fill(0);
        this.bass = this.loudness = 0;
        return;
      }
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
      // Integrate speed, never the absolute playback clock. A pause or seek
      // should not teleport the colour fields or restart their movement.
      this.phase += dt * (.14 * strength + .23 * levels[0] + .13 * levels[1] + .48 * levels[3]);
    }

    render(time, spectrum, peak, pixels, opening = false, strength = 1) {
      if (!this.canvas || this.lost) return true;
      const { gl, canvas, uniform: u } = this;
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return true;
      const budget = gl ? 420000 : 80000;
      const scale = Math.min(window.devicePixelRatio || 1, 1.35, Math.sqrt(budget / (w * h)));
      const width = Math.max(1, Math.round(w * scale)), height = Math.max(1, Math.round(h * scale));
      if (width !== canvas.width) canvas.width = width;
      if (height !== canvas.height) canvas.height = height;
      const dt = time === 0 ? 0 : this.last ? Math.min(.1, Math.max(0, time - this.last)) : 1 / 60;
      this.last = time;
      this.prepare(pixels);
      let settled = true;
      // Reopening after a track change elsewhere must not blend the last
      // visited song back into the current artwork.
      const blend = dt && !opening ? 1 - Math.exp(-dt * 3.5) : 1;
      for (let i = 0; i < 12; ++i) {
        const delta = this.target[i] - this.colors[i];
        this.colors[i] += delta * blend;
        if (Math.abs(delta) > .003) settled = false;
      }
      if (time === 0 || !strength || (opening && !spectrum)) {
        this.energy.fill(0);
        this.envelope.fill(0);
        this.bass = this.loudness = 0;
      } else this.advance(dt, spectrum, peak, strength);
      if (!gl) this.paintFallback(width, height);
      else {
        gl.viewport(0, 0, width, height);
        gl.bindTexture(gl.TEXTURE_2D, this.noise);
        gl.uniform3fv(u['paint[0]'], this.colors);
        gl.uniform4fv(u.energy, this.energy);
        gl.uniform1f(u.aspect, w / h);
        gl.uniform1f(u.clock, this.phase);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        this.warmed = true;
      }
      return settled && !this.energy.some(value => value > .003);
    }

    // Keep the same palette and musical timing on devices without WebGL 2.
    paintFallback(w, h) {
      const ctx = this.ctx, t = this.phase, colors = this.colors;
      const [low, mid, air, beat] = this.energy;
      ctx.setTransform(w, 0, 0, h, 0, 0);
      ctx.fillStyle = '#12151a';
      ctx.fillRect(0, 0, 1, 1);
      const glow = (index, x, y, strength) => {
        const gradient = ctx.createRadialGradient(x,y,0,x,y,.49+.42*strength);
        const rgb = colors.slice(index * 3, index * 3 + 3).map(v => Math.round(v * 220)).join(',');
        gradient.addColorStop(0, 'rgba(' + rgb + ',' + Math.min(1, .47 + strength*.48) + ')');
        gradient.addColorStop(1, 'rgba(' + rgb + ',0)');
        ctx.fillStyle = gradient;
        ctx.fillRect(0,0,1,1);
      };
      glow(0, .13+.10*Math.sin(t), .225+.14*Math.cos(.73*t), .32*low+.68*beat);
      glow(1, .61+.25*Math.cos(.56*t), .08+.14*Math.sin(.89*t), mid);
      glow(2, .27-.22*Math.cos(.56*t), .94-.16*Math.sin(.89*t)-.08*beat, .45*low+.55*beat);
      glow(3, .99-.12*Math.sin(t), .62-.31*Math.cos(.73*t), air);
      const shade = ctx.createLinearGradient(0,0,.37,.6);
      shade.addColorStop(0,'#080a1000');
      shade.addColorStop(1,'#080a1085');
      ctx.fillStyle = shade;
      ctx.fillRect(0,0,1,1);
    }

    dispose() {
      if (!this.canvas) return;
      this.canvas.removeEventListener('webglcontextlost', this.onLoss);
      this.canvas.removeEventListener('webglcontextrestored', this.onRestore);
      if (this.gl) {
        this.gl.useProgram(null);
        this.gl.bindTexture(this.gl.TEXTURE_2D, null);
        this.gl.deleteTexture(this.noise);
        this.gl.deleteProgram(this.pass);
      }
      this.gl = this.canvas = this.pass = this.noise = this.uniform = this.samples = null;
      this.ctx = null;
    }
  }
  window.AmbientLight = AmbientLight;
})();
