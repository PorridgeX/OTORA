'use strict';

// Keep the native range for dragging, keyboard control and accessibility in
// both windows. Two percentage points per wheel notch, with small trackpad
// deltas accumulated only within the same gesture.
function bindVolumeRange(group, input, frameDue = () => true) {
  let remainder = 0, lastWheel = 0;
  group.addEventListener('wheel', event => {
    if (input.disabled || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || event.buttons ||
        !event.deltaY || Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
    event.preventDefault();
    const now = performance.now();
    if (now - lastWheel > 200 || Math.sign(remainder) !== Math.sign(event.deltaY)) remainder = 0;
    lastWheel = now;
    const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 3 :
      event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? 1 : event.deltaY % 120 === 0 ? 120 : 100;
    remainder += 2 * event.deltaY / unit;
    const step = Math.trunc(remainder);
    remainder -= step;
    if (!step) return;
    const before = input.valueAsNumber;
    input.valueAsNumber = before - step;
    if (before !== input.valueAsNumber) input.dispatchEvent(new Event('input', {bubbles:true}));
  }, {passive:false});

  // One time per percent, independent of pointer frequency. Only a local
  // edit starts a short paint loop; status polling never generates a trail.
  const glow = input.nextElementSibling;
  const until = new Float64Array(101);
  const life = 460;
  let frame, end;
  function paint(timestamp) {
    frame = 0;
    const now = performance.now();
    if (now >= end || document.hidden || document.documentElement.classList.contains('still')) {
      until.fill(0);
      glow.hidden = true;
      return;
    }
    if (!frameDue(timestamp)) {
      frame = requestAnimationFrame(paint);
      return;
    }
    const w = glow.clientWidth, h = glow.clientHeight;
    const d = devicePixelRatio, vertical = h > w;
    const width = Math.round(w * d), height = Math.round(h * d);
    if (width !== glow.width || height !== glow.height) {
      glow.width = width;
      glow.height = height;
    }
    const c = glow.getContext('2d');
    c.resetTransform();
    c.clearRect(0, 0, width, height);
    c.scale(d, d);
    if (vertical) {
      c.translate(w / 2, h);
      c.rotate(-Math.PI / 2);
    } else c.translate(0, h / 2);
    // Allow the bloom to fall off past both endpoints of the track.
    const step = ((vertical ? h : w) - 32) / 100;
    // Narrow across the 3–4 px rail while keeping its tips soft.
    const radius = 7;
    c.scale(1, 4 / radius);
    const halo = c.createRadialGradient(0, 0, 0, 0, 0, radius);
    halo.addColorStop(0, '#ffffff85');
    halo.addColorStop(.52, '#ffffff4c');
    halo.addColorStop(1, '#ffffff00');
    c.fillStyle = halo;
    c.translate(16, 0);
    for (let i = 0; i <= 100; i += 2) {
      const t = (until[i] - now) / life;
      if (t > 0) {
        c.globalAlpha = .42 * step * t * t * (2 - t);
        c.fillRect(-radius, -radius, 2 * radius, 2 * radius);
      }
      c.translate(2 * step, 0);
    }
    frame = requestAnimationFrame(paint);
  }
  input.addEventListener('input', () => {
    if (document.hidden || document.documentElement.classList.contains('still')) return;
    const from = parseInt(input.style.getPropertyValue('--at'), 10), to = input.valueAsNumber;
    if (!Number.isFinite(from) || from === to) return;
    end = performance.now() + life;
    for (let i = Math.min(from, to); i <= Math.max(from, to); i++) {
      until[i] = Math.max(until[i], end - Math.abs(to - i) * 8);
    }
    glow.hidden = false;
    frame ||= requestAnimationFrame(paint);
  });
}
