'use strict';

// Engine light, reflected light and sparks. Keep the existing OKLab cover
// ranking, but redistribute brightness for additive lighting on dark metal.
window.PulsePalette = (() => {
  const distance = (a, b) => Math.abs((a - b + 540) % 360 - 180);
  function hue(hex) {
    const rgb = parseInt(hex.slice(1), 16);
    const r = rgb >> 16, g = rgb >> 8 & 255, b = rgb & 255;
    const top = Math.max(r, g, b), range = top - Math.min(r, g, b);
    if (range < 10) return NaN;
    const sector = top === r ? (g-b)/range : top === g ? (b-r)/range + 2 : (r-g)/range + 4;
    return (360 + 60*sector) % 360;
  }
  // Stable, subtle variation between cuts on one record. Rescanning the
  // library or moving a file must not change its light.
  function seed(text) {
    let h = 2166136261;
    for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
    return (h ^ h >>> 16) >>> 0;
  }
  function light(h, saturation, value, floor) {
    const rgb = [0, 240, 120].map(offset => {
      const d = Math.abs((h + offset + 360) % 360 - 180);
      return 1 - saturation + saturation * Math.max(0, Math.min(1, d/60 - 1));
    });
    // Deep violet and blue need a little white to survive the dark passes,
    // while yellow and lime should retain some headroom for the impact.
    const y = .213*rgb[0] + .715*rgb[1] + .072*rgb[2];
    const lift = Math.max(0, (floor - y)/(1 - y));
    const gain = value * (1 - .19 * Math.max(0, y - .48));
    return rgb.map(c => (c + lift*(1-c)) * gain);
  }

  function from(image, track) {
    const sample = image && (typeof Artwork !== 'undefined' && image === Artwork.source
      ? Artwork : window.OtoraPalette?.analyze(image));
    const hues = (sample?.colors || []).map(hue).filter(Number.isFinite);
    const album = track?.releaseKey || track?.albumKey || track?.album || '';
    const key = seed([track?.artist, track?.title || track?.id, track?.discNumber, track?.trackNumber].join('/'));
    const tint = (key & 255) / 127.5 - 1;
    const shift = (key >>> 8 & 255) / 127.5 - 1;
    // A sparse sleeve often has two related inks. Reserve that second ink
    // for the bright edge, and look for a contrasting metal reflection.
    const group = sample?.pixels && Number.isFinite(sample.brightness)
      ? Math.round(sample.brightness * 7) : (album ? seed(album) : key) % 8;
    const base = hues[0] ?? [207, 19, 194, 342, 217, 32, 166, 272][group];
    const other = hues.filter(h => distance(base, h) >= 15);
    // Prefer a real third ink even with a narrow family of hues. Never
    // invent a complementary primary on artwork with an analogous palette.
    const contrast = other.find(h => distance(base, h) >= 55) ??
      (other.length > 1 ? other.reduce((a, b) => distance(base, a) > distance(base, b) ? a : b) : null);
    const accent = other.find(h => contrast == null || distance(contrast, h) >= 17);
    const warm = base < 80 || base > 305;
    const side = contrast ?? base + (warm ? -142 : 92);
    const edge = accent ?? base + (distance(base + 36, side) > distance(base - 36, side) ? 36 : -36);
    const muted = !hues.length;
    return [
      light(base + 4*tint, muted ? .72 : .87 - .08*Math.max(0, 1-distance(base, 120)/55), 1, .405),
      light(side + 7*shift, contrast == null ? .38 : .53, .86, .61),
      light(edge - 6*tint, .57 + .05*shift, 1, .66),
    ];
  }
  return Object.freeze({from});
})();
