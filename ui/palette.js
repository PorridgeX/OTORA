/* One small, local cover sample. The caller owns theme state and rendering. */
(() => {
  'use strict';
  const SIZE = 48;
  const BINS = 48;
  const NEUTRAL = 0.016;
  const cache = new WeakMap();
  const sampledColors = new WeakMap();
  const clamp = (x) => Math.min(1, Math.max(0, x));
  const linear = Float64Array.from({ length: 256 }, (_, i) => {
    const v = i / 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });

  function channel(x) {
    const v = x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055;
    return Math.round(clamp(v) * 255).toString(16).padStart(2, '0');
  }

  // Preserve the sampled OKLab hue. Bring its lightness into the range of the
  // manual accent colours, then find the strongest in-gamut chroma by bisection.
  // The same colour is used as ink on the dark transport and under dark labels.
  function accent(a, b, chroma) {
    const light = 0.784 + 0.087 * clamp((b - 0.53) / 0.47);
    let low = 0;
    // Keep muted covers softer than highly saturated artwork.
    let high = Math.min(0.21, 0.024 + 1.15 * chroma);
    let result = null;
    for (let i = 0; i < 12; i++) {
      const c = (low + high) / 2;
      const l = (light + c * (0.39633778 * a + 0.21580376 * b)) ** 3;
      const m = (light - c * (0.10556135 * a + 0.06385417 * b)) ** 3;
      const s = (light - c * (0.08948418 * a + 1.29148555 * b)) ** 3;
      const r = 4.07674166 * l - 3.30771159 * m + 0.23096993 * s;
      const g = -1.268438 * l + 2.6097574 * m - 0.3413194 * s;
      const blue = -0.00419609 * l - 0.70341861 * m + 1.7076147 * s;
      if (Math.min(r, g, blue) < 0 || Math.max(r, g, blue) > 1) {
        high = c;
      } else {
        low = c;
        result = [r, g, blue];
      }
    }
    return result && { color: '#' + result.map(channel).join(''), light, a: a * low, b: b * low };
  }

  function swatches(pixels) {
    if (sampledColors.has(pixels)) return sampledColors.get(pixels);
    const bins = Array.from({ length: BINS }, () => ({ support: 0, weight: 0, a: 0, b: 0, chroma: 0 }));
    for (let i = 0; i < pixels.length; i += 4) {
      if (pixels[i + 3] < 96) continue;
      const r = linear[pixels[i]];
      const g = linear[pixels[i + 1]];
      const blue = linear[pixels[i + 2]];
      // Ignore near-black noise without discarding deep blues or pale yellows.
      if (Math.max(r, g, blue) < linear[16]) continue;
      const l = Math.cbrt(0.41222147 * r + 0.53633254 * g + 0.05144599 * blue);
      const m = Math.cbrt(0.2119035 * r + 0.68069955 * g + 0.10739696 * blue);
      const s = Math.cbrt(0.08830246 * r + 0.28171884 * g + 0.6299787 * blue);
      const light = 0.21045426 * l + 0.79361779 * m - 0.00407205 * s;
      const a = 1.9779985 * l - 2.42859221 * m + 0.45059371 * s;
      const b = 0.02590404 * l + 0.78277177 * m - 0.80867577 * s;
      const chroma = Math.hypot(a, b);
      if (chroma <= NEUTRAL) continue;
      const alpha = pixels[i + 3] / 255;
      // Count coloured area first. Once a pixel clearly carries a hue, extra
      // saturation gets only a small bonus, so a bright stripe can't dominate.
      const support = clamp((chroma - NEUTRAL) / 0.04) * alpha;
      const vivid = clamp((chroma - NEUTRAL) / 0.14);
      const x = (i / 4) % SIZE + .5, y = Math.floor(i / 4 / SIZE) + .5;
      const edge = Math.min(x, y, SIZE - x, SIZE - y);
      // The outer margin often contains a frame or lettering. Ease its
      // contribution back to full weight as we move into the image.
      const position = .45 + .55 * clamp((edge / SIZE - .08) / .14);
      const weight = support * (.7 + .3 * vivid) * clamp(light / .30) * position;
      const id = Math.round((Math.atan2(b, a) / (2 * Math.PI) + 1) * BINS) % BINS;
      const bin = bins[id];
      // Keep the minimum area independent of position. Sparse colour on a
      // mostly monochrome cover still qualifies, including at the edges.
      bin.support += support;
      bin.weight += weight;
      bin.a += (a / chroma) * weight;
      bin.b += (b / chroma) * weight;
      bin.chroma += chroma * weight;
    }

    // Vote across the hue seam. Unlike a global RGB average, this retains
    // a distinct accent when a cover contains two complementary colours.
    const minSupport = SIZE * SIZE * 0.004;
    const candidates = [];
    for (let i = 0; i < BINS; i++) {
      let support = 0;
      let score = 0;
      let a = 0;
      let b = 0;
      let chroma = 0;
      for (let k = -3; k <= 3; k++) {
        const bin = bins[(i + k + BINS) % BINS];
        const falloff = 1 - Math.abs(k) / 4;
        support += bin.support * falloff;
        score += bin.weight * falloff;
        a += bin.a * falloff;
        b += bin.b * falloff;
        chroma += bin.chroma * falloff;
      }
      if (support >= minSupport && score > 0) {
        const length = Math.hypot(a, b);
        candidates.push({ score, a: a / length, b: b / length, chroma: chroma / score });
      }
    }
    // Stable order preserves the automatic pick, including tied votes. Skip
    // neighbouring hues and colours which look alike after gamut mapping.
    const picks = [];
    const sameHue = Math.cos(Math.PI / 6);
    for (const { a, b, chroma } of candidates.sort((x, y) => y.score - x.score)) {
      if (picks.some(p => p.a * a + p.b * b > sameHue)) continue;
      const swatch = accent(a, b, chroma);
      if (!swatch || picks.some(({swatch: s}) =>
        Math.hypot(s.light - swatch.light, s.a - swatch.a, s.b - swatch.b) < .055)) continue;
      picks.push({a, b, swatch});
      if (picks.length === 5) break;
    }
    const colors = picks.map(p => p.swatch.color);
    sampledColors.set(pixels, colors);
    return colors;
  }

  // Weight the middle of the lyric column more than the outer edges.
  // One decision per cover avoids flickering text when a beat hits.
  function brightness(pixels) {
    if (!pixels) return .4;
    let weight = 0, sum = 0;
    for (let i = 0; i < pixels.length; i += 4) {
      const x = (i / 4 % SIZE) / SIZE;
      const y = Math.floor(i / 4 / SIZE) / SIZE;
      const w = pixels[i+3] * (x > .43 && x < .94 && y > .2 && y < .8 ? 3 : 1);
      weight += w;
      sum += w * (.2126 * pixels[i] + .7152 * pixels[i+1] + .0722 * pixels[i+2]);
    }
    return weight ? sum / (weight * 255) : .4;
  }

  function analyze(img) {
    // A canvas may hold a new crop on every call, so only cache decoded images.
    const canvas = typeof img?.getContext === 'function';
    if (canvas ? !img.width || !img.height : !img?.complete || !img.naturalWidth || !img.naturalHeight)
      return null;
    const src = !canvas && (img.currentSrc || img.src);
    const previous = cache.get(img);
    if (src && previous?.src === src) return previous;
    let pixels = null;
    try {
      const sample = document.createElement('canvas');
      sample.width = sample.height = SIZE;
      const ctx = sample.getContext('2d', { willReadFrequently: true });
      if (!ctx) return null;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(img, 0, 0, SIZE, SIZE);
      pixels = ctx.getImageData(0, 0, SIZE, SIZE).data;
    } catch {
      // Local file access can be restricted by the host. Discard the tainted
      // canvas and let the caller keep its saved manual colour.
    }
    const colors = pixels ? swatches(pixels) : [];
    const sample = { src, pixels, colors, color: colors[0] ?? null, brightness: brightness(pixels) };
    if (src) cache.set(img, sample);
    return sample;
  }

  window.OtoraPalette = Object.freeze({ analyze, swatches, extract: img => analyze(img)?.color ?? null });
})();
