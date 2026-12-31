'use strict';

// Software path for WebViews without WebGL 2. Use the same musical clock,
// optical centre and cue sheet so context loss never restarts an effect.
function createPulseFallback(canvas) {
  const ctx = canvas.getContext('2d', {alpha:false});
  if (!ctx) return null;
  const tau = 2 * Math.PI;
  const sparks = Array.from({length:132}, (_, i) => [
    (i * .618034) % 1, (i * .41421) % 1, .5 + .5 * Math.sin(i * 142.7),
  ]);
  const defaults = [[1,.49,.23], [.55,.71,.88], [1,.72,.48]];
  let drawSpace;
  const tint = (rgb, gain = 1) => 'rgb(' + Array.from(rgb, c => Math.round(c * 255 * gain)).join(' ') + ')';
  function render(s, time, shade, rest) {
    const w = canvas.width, h = canvas.height;
    if (!w || !h) return;
    const tall = w < h;
    const x = w * (tall ? .5 : .5 - .178 * shade);
    const y = h * (tall ? .44 - .19 * shade : .405);
    const size = tall ? Math.min(.88 * h, 1.42 * w) * (1 - .25 * shade) : h;
    const tension = Math.max(s.build,s.rise||0) + .12 * s.anticipation;
    const impact = s.kick + .7 * Math.max(s.drop,s.burst||0);
    const [fire, steel, hot] = s.colors || defaults;
    if (s.space) {
      drawSpace ??= createSpace();
      drawSpace(s, time, w, h, tension, impact, fire, hot, steel);
    } else if (s.field) field(s, time, w, h, x, tension, impact, fire, hot, steel);
    else if (s.rift) rift(s, time, w, h, x, tension, impact, fire, hot, steel);
    else rotor(s, time, w, h, x, y, size, tension, impact, fire, hot, steel);

    // Leave negative space for the score in either orientation.
    const mask = tall ? ctx.createLinearGradient(0, y, 0, h * .62)
                      : ctx.createLinearGradient(x, 0, w * .64, 0);
    mask.addColorStop(0, '#05091400');
    mask.addColorStop(1, '#050914');
    ctx.globalAlpha = .8 * shade;
    ctx.fillStyle = mask;
    ctx.fillRect(0, 0, w, h);
    ctx.globalAlpha = .26 * rest + .13*(1-(s.section||0)) + .18*(s.rise||0);
    ctx.fillStyle = '#03070f';
    ctx.fillRect(0, 0, w, h);
    ctx.globalAlpha = 1;
  }
  // Sample a flowing density field at a lower resolution than the dust.
  // Only allocate the noise lattice and the fog surface when this scene runs.
  function createSpace() {
    const mist = canvas.ownerDocument.createElement('canvas');
    const fog = mist.getContext('2d', {alpha:false});
    let seed = 247, pixels, previous, flight = 0;
    const grid = Float32Array.from({length:65536}, () => {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed / 2147483648 - 1;
    });
    function noise(u, v) {
      const i = Math.floor(u), j = Math.floor(v);
      const x = i & 255, y = (j & 255) << 8, right = (i+1) & 255, bottom = ((j+1) & 255) << 8;
      let a = u-i, b = v-j;
      a *= a*(3-2*a);
      b *= b*(3-2*b);
      return (grid[y+x]*(1-a) + grid[y+right]*a)*(1-b) +
        (grid[bottom+x]*(1-a) + grid[bottom+right]*a)*b;
    }
    return function space(s, time, w, h, tension, impact, fire, hot, steel) {
      const scale = Math.min(1, 320 / Math.max(w,h));
      const width = Math.max(1, Math.round(w*scale)), height = Math.max(1, Math.round(h*scale));
      if (!pixels || width !== mist.width || height !== mist.height) {
        mist.width = width;
        mist.height = height;
        pixels = fog.createImageData(width, height);
      }
      const burst = s.burst || 0, section = s.section || 0;
      const dt = time - previous;
      if (dt >= 0 && dt < .4) flight += dt * (1 + 1.7*section + 4*burst);
      else flight = time;
      previous = time;
      const breath = .56 + .44*s.bass + .34*section + .46*burst - .21*tension;
      const scaleZ = 1 + .049*s.bass + .012*impact + .14*burst - .06*tension;
      const size = Math.hypot(width,height)*.64;
      const swirl = .12*flight, angle = .69 + .53*Math.sin(.32*swirl);
      const sin = Math.sin(angle), cos = Math.cos(angle);
      const drift = .18*Math.sin(.71*swirl);
      const waves = s.waves.map(({age,strength}) => ({
        x: .32*Math.sin((time-age)*.86), y: .22*Math.cos((time-age)*.53),
        radius: .68*age, power: strength*(1-age/1.45)**2,
      }));
      function pressure(u, v) {
        let force = 0;
        for (const wave of waves) {
          const d = (Math.sqrt((u-wave.x)**2+(v-wave.y)**2) - wave.radius)*12;
          force += wave.power / (1 + d*d);
        }
        return force;
      }
      const data = pixels.data;
      for (let row = 0, index = 0; row < height; row++) {
        const y = (row - .5*height)/size;
        for (let col = 0; col < width; col++) {
          const x = (col - .5*width)/size;
          const pulse = pressure(x,y);
          const u = (cos*x - sin*y)/scaleZ + .045*pulse;
          const v = (sin*x + cos*y)/scaleZ - .075*pulse;
          const broad = noise(2*u + .44*swirl, 2*v - .29*swirl);
          const eddy = noise(4*u - .42*swirl, 3*v + broad + .36*swirl);
          const dust = noise(10*u + 1.5*eddy, 12*v + 2*broad + swirl);
          const thread = noise(26*u + 2*dust, 26*v - 3*eddy + .5*swirl);
          const depth = .48 + .33*broad + .19*eddy + .11*dust + .046*thread;
          const band = s.bands[16 + Math.floor(27*col/width)];
          const path = v + drift + .21*Math.sin(4*u + swirl) + .034*eddy + .064*broad;
          const strand = path + .065*Math.sin(7*u - swirl) + .024*eddy;
          const ribbon = (.05 + .7*s.mid + .5*band) *
            (42/(1+(path*23)**2) + 53/(1+(path*136)**2) + 36/(1+(strand*102)**2));
          const volume = Math.max(0,depth)**2 * breath;
          const cold = (12 + 114*volume) * (.8 + .4*eddy);
          const warm = volume*(55 + 76*dust + 51*broad + 126*pulse);
          const light = (.46 + volume)*breath*ribbon + volume*(28*thread + 68*pulse);
          for (let k = 0; k < 3; k++) {
            data[index++] = 3 + 2*k + cold*steel[k] + Math.max(0,warm)*fire[k] + Math.max(0,light)*hot[k];
          }
          data[index++] = 255;
        }
      }
      fog.putImageData(pixels, 0, 0);
      ctx.drawImage(mist, 0, 0, w, h);
      // Layers of dust drift with the fog. Pressure bends the
      // trajectories, while upper-band attacks pick out individual motes.
      ctx.save();
      ctx.globalCompositeOperation = 'lighter';
      const colors = [tint(steel), tint(hot), '#fff9ee'];
      const unit = Math.hypot(w,h)*.64;
      for (const {age,strength} of s.snares || []) {
        const stamp = time-age;
        const cx = (.48+.18*Math.sin(stamp*3.75))*w;
        const cy = (.48+.2*Math.cos(stamp*2.1))*h;
        for (const [a,b,c] of sparks) {
          const dx = (a-.5)*unit*(.35+age*3.8);
          const dy = (b-.5)*unit*(.035+age*.8);
          ctx.globalAlpha = Math.min(1,strength*Math.exp(-6*age)*(.54+.46*c));
          ctx.fillStyle = colors[b<.32 ? 2 : 1];
          ctx.fillRect(cx+dx,cy+dy+dx*Math.sin(stamp)*.36,1+unit*.004*c,1+unit*.0014*c);
        }
      }
      for (let layer = 0; layer < 6; layer++) {
        for (const [a,b,c] of sparks) {
          const z = (c + layer/6 + .039*flight) % 1;
          const u = ((a + .23*layer + .01*flight) % 1 - .5) * 1.97;
          const v = ((b + .53*layer + .007*flight) % 1 - .5) * 1.67;
          const pulse = pressure(u,v), zoom = (.91 + z*z*.38) * scaleZ;
          const x = .5*w + unit*(u*zoom + pulse*.045);
          const y = .5*h + unit*(v*zoom - pulse*.038);
          const radius = unit*(.00053 + .0018*z*z);
          const flash = s.hat*s.bands[44+Math.floor(a*19)];
          ctx.globalAlpha = Math.min(1, Math.sin(z*Math.PI)*(.16 + .48*s.high + .74*flash + .4*pulse + .22*burst));
          ctx.fillStyle = colors[layer % 3];
          ctx.beginPath();
          ctx.arc(x,y,radius,0,tau);
          ctx.fill();
          ctx.globalAlpha *= .093;
          ctx.beginPath();
          ctx.arc(x,y,radius*2.7,0,tau);
          ctx.fill();
        }
      }
      ctx.restore();
    };
  }
  // Sweep the field along depth, so each frequency is a physical fin
  // receding in perspective, with a dark wall and a narrow polished bevel.
  function field(s, time, w, h, x, tension, impact, fire, hot, steel) {
    const opening = Math.min(1,.12+.3*s.energy+.75*s.section+.48*s.burst);
    const sky = ctx.createRadialGradient(x,.43*h,0,x,.43*h,.71*h);
    sky.addColorStop(0,tint(hot,.44+.33*impact));
    sky.addColorStop(.32,tint(steel,.22+.14*opening));
    sky.addColorStop(.74,'#101724');
    sky.addColorStop(1,'#050810');
    ctx.fillStyle = sky;
    ctx.fillRect(0,0,w,h);
    const half = Math.min(154,Math.ceil(74*w/h)+18), step = w/(2*half);
    const span = Math.max(w*.53,h*.68), power = 1-.42*tension;
    const cold = tint(steel,.87);
    const side = ctx.createLinearGradient(0,.24*h,0,h);
    ['#0c141c',tint(steel,.19),'#050608','#0c131e','#030507']
      .forEach((c,i)=>side.addColorStop(i/4,c));
    ctx.save();
    ctx.lineJoin = 'round';
    const ridge = n => 1/(1+n*n);
    for (let i=-Math.ceil(half*.6); i<=half*2.6; i++) {
      const lane = (i*step-x)/span;
      const grain = (i*.61803399+128)%1;
      const note = s.bands[Math.min(63,Math.floor(Math.abs(lane)*38))];
      const air = s.bands[44+Math.floor(grain*19)];
      const fin = new Path2D();
      const drift = .093*h*Math.sin(lane*6-time*.48);
      const metal = ctx.createLinearGradient(0,drift,0,h+drift);
      let peak = 0, lightY = 0;
      const gleam = .55+.26*grain+.22*s.snare+.15*air;
      metal.addColorStop(0,tint(steel,.3));
      metal.addColorStop(.36,tint(hot,.42+.3*opening+.2*impact));
      metal.addColorStop(.52,tint(steel,.2));
      metal.addColorStop(.75,cold);
      metal.addColorStop(1,tint(steel,.2));
      for (let j=0; j<=76; j++) {
        const z = j/76, p = .54 + .36*z + .81*z*z;
        const u = lane/p;
        const flex = Math.sin(5*u - 4*z + time*.65);
        const slope = Math.cos(3*u + 7*z - time*.48);
        const crest = ridge(10*(z-.26+.09*u-.076*flex));
        const roll = ridge(11*(z-.61-.12*u+.07*slope));
        const d = z-.23+.14*u*u-.08*u;
        let lift = 0;
        for (const wave of s.waves) {
          const delta = (d-.94*wave.age)*17;
          lift += wave.strength*(1-wave.age/1.45)*(ridge(delta)-.38*ridge(delta+1.36));
        }
        const y = .476+.92*z*z-.06*p*(note+.6*flex+.25*slope+.22*grain*air) -
          power*(.63+.38*opening)*(crest*(.141+.055*flex+.045*slope+.06*note+.024*impact)+
          roll*(.132+.09*slope+.036*note))-.138*lift;
        const dx = .052*flex+.028*slope+.038*opening*(1-z)+.017*lift;
        const px = x + span*(lane*(.7+.74*z)+dx);
        const py = h*(y - .025*grain*(s.snare+air));
        fin.lineTo(px,py);
        if (lift>peak) { peak=lift; lightY=y-drift/h; }
      }
      if (peak > .01) {
        const glow = Math.min(1,.65*peak+.28*opening);
        const color = fire.map((v,k)=>glow*v+(1-glow)*steel[k]);
        metal.addColorStop(Math.min(1,Math.max(0,lightY)),tint(color,.5+peak));
      }
      ctx.strokeStyle = side;
      ctx.lineWidth = step*1.75;
      ctx.stroke(fin);
      ctx.strokeStyle = metal;
      ctx.globalAlpha = Math.min(1,gleam);
      ctx.lineWidth = step*(.48+.22*grain+.16*impact);
      ctx.stroke(fin);
      ctx.globalAlpha = 1;
    }
    ctx.restore();
  }
  function rotor(s, time, w, h, x, y, size, tension, impact, fire, hot, steel) {
    const scale = size * (.168 + .009 * impact - .013 * tension);
    const accent = tint(fire), highlight = tint(hot), edge = tint(steel, .61);
    const sky = ctx.createRadialGradient(x, y, 0, x, y, size * .73);
    sky.addColorStop(0, tint(steel, .75));
    sky.addColorStop(.23, tint(steel, .4));
    sky.addColorStop(.56, tint(steel, .15));
    sky.addColorStop(1, '#070c13');
    ctx.fillStyle = sky;
    ctx.fillRect(0, 0, w, h);

    // Draw opaque ridges from far to near. Passing impulses physically lift
    // the terrain, and their narrow crests catch a copper reflection.
    const count = 116, rows = 32;
    const reflection = ctx.createLinearGradient(x - size * .47, 0, x + size * .47, 0);
    reflection.addColorStop(0, edge);
    reflection.addColorStop(.5, highlight);
    reflection.addColorStop(1, edge);
    for (let j = 0; j <= rows; j++) {
      const depth = j / rows, z = (depth - .38) * 1.95;
      const base = y + size * .09 + depth ** 1.76 * (h - y + size * .13);
      const step = w / count;
      ctx.beginPath();
      ctx.moveTo(0, h);
      for (let i = 0; i <= count; i++) {
        const u = (i * step - x) / size / (.68 + depth * .89);
        const bin = s.bands[Math.floor(63 * Math.abs(Math.sin(u * 1.65 + z * .6)))];
        const roll = .48 + .26 * Math.sin(15*u + 5*z - time*.6) + .24 * Math.cos(23*z - 7*u + time*.8);
        const ridge = (.06 + .085 * bin) * roll * Math.min(1, Math.abs(u) * 4);
        const distance = Math.hypot(u, z);
        let lift = 0;
        for (const wave of s.waves) {
          const d = 17 * (distance - .73 * wave.age);
          lift += wave.strength * Math.exp(-d*d - 1.24 * wave.age);
        }
        ctx.lineTo(i * step, base - size * (ridge + .062 * lift + .025 * bin));
      }
      ctx.lineTo(w, h);
      ctx.fillStyle = 'hsl(214 30% ' + (15 - depth * 10) + '%)';
      ctx.fill();
      ctx.globalAlpha = .25 + .23 * s.mid + .32 * (1 - depth);
      ctx.lineWidth = Math.max(.65, size * .00135);
      ctx.strokeStyle = reflection;
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    for (const {age, strength} of s.waves) {
      ctx.beginPath();
      ctx.ellipse(x, y + size * .217, size * age * .74, size * age * .18, 0, 0, tau);
      ctx.strokeStyle = accent;
      ctx.globalAlpha = Math.min(1, strength * Math.exp(-2.1 * age));
      ctx.lineWidth = size * .004;
      ctx.stroke();
    }

    ctx.fillStyle = highlight;
    for (const [u, seed, speed] of sparks) {
      const v = (seed + time * (.043 + speed * .085)) % 1;
      const dx = (u - .5) * (.37 + v * .6) + Math.sin(v * 6 + seed * tau) * .018;
      const r = size * (.001 + speed * .0012);
      ctx.globalAlpha = Math.sin(v * Math.PI) * (.29 + .35*s.high + .32*s.hat);
      ctx.fillRect(x + dx * size, y + (.23 - .65 * v) * size, r, r * (1 + .82 * s.hat));
    }
    // Machined rotor with a dark bevel, two lit seams and moving radial vanes.
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(.18 + .035 * Math.sin(time * .35));
    ctx.scale(scale * (.85 - .055 * tension), scale);
    const metal = ctx.createLinearGradient(-.65, -.75, .65, .75);
    ['#8799a8','#1c2a38','#485968','#101925','#3c4d60'].forEach((c, i) => metal.addColorStop(i/4, c));
    function ring(radius, width, color, opacity = 1) {
      ctx.globalAlpha = Math.min(1,opacity);
      ctx.lineWidth = width;
      ctx.strokeStyle = color;
      ctx.beginPath();
      ctx.arc(0, 0, radius, 0, tau);
      ctx.stroke();
    }
    ring(.8, .44, '#101720');
    ring(.8, .385, metal);
    ring(.82, .234, '#101822');
    ring(.82, .196, metal);
    ring(.68, .022 + .018 * s.beat, highlight, .7 + .29 * s.beat);
    ring(.96, .012, accent, .6 + .22 * tension);
    ctx.rotate(time * .072);
    for (let i = 0; i < 144; i++) {
      const band = s.bands[Math.floor(Math.abs(Math.sin(Math.PI * i / 144)) * 63)];
      const end = 1.036 + .195 * band + .055 * s.snare * (i % 3);
      ctx.globalAlpha = .9;
      ctx.fillStyle = i % 6 ? '#8494a3' : highlight;
      ctx.fillRect(-.011, 1, .022, end - 1);
      ctx.fillStyle = accent;
      ctx.fillRect(-.014, end, .028, .012 + .016 * s.hat);
      if (!(i % 4)) ctx.fillRect(-.008, .742, .016, .04 + .077 * band);
      ctx.rotate(tau / 144);
    }
    ctx.restore();
  }
  // One world unit is the viewport height. Keep the fracture and the
  // point where it meets the ground fixed as the lyrics slide in and out.
  function rift(s, time, w, h, x, tension, impact, fire, hot, steel) {
    ctx.save();
    ctx.translate(x, 0);
    ctx.scale(h, h);
    const accent = tint(fire), light = tint(hot), rock = tint(steel, .2);
    const facet = tint(fire, .56 + .38*s.hat);
    const aperture = .006 + .012*s.bass + .018*impact + .008*s.mid - .004*tension;
    const left = -x / h, width = w / h, foot = -.045;
    function haze(u, v, rx, ry, color, alpha) {
      ctx.save();
      ctx.translate(u, v);
      ctx.scale(rx, ry);
      const glow = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
      glow.addColorStop(0, color);
      glow.addColorStop(1, 'transparent');
      ctx.fillStyle = glow;
      ctx.globalAlpha = Math.min(1, alpha);
      ctx.fillRect(-1, -1, 2, 2);
      ctx.restore();
    }
    ctx.fillStyle = '#05080d';
    ctx.fillRect(left, 0, width, 1);
    ctx.globalCompositeOperation = 'lighter';
    haze(0, .39, .64, .55, tint(steel, .2), .6);
    haze(0, .38, .17 + aperture, .34, accent, .2 + .15*tension + .16*impact);
    haze(foot, .62, .72, .059, tint(steel, .5), .35 + .19*s.energy);
    ctx.globalCompositeOperation = 'source-over';

    // Curves of equal depth in perspective. The moving crest displaces
    // the surface before its light fades into the distance.
    const reflection = ctx.createLinearGradient(foot - .28, 0, foot + .28, 0);
    reflection.addColorStop(0, tint(steel, .38));
    reflection.addColorStop(.5, light);
    reflection.addColorStop(1, tint(steel, .38));
    for (let j = 0; j <= 30; j++) {
      const depth = (j/30) ** 2, v = .603 + .43*depth;
      const pitch = .24 + 2*depth;
      ctx.beginPath();
      ctx.moveTo(left, 1);
      for (let i = 0; i <= 100; i++) {
        const u = left + i*width/100, z = (u - foot)/pitch;
        const d = Math.hypot(z, depth*1.4 - .17);
        const bin = s.bands[Math.floor(63 * Math.abs(Math.sin(1.6*z + depth)))];
        let lift = 0;
        for (const wave of s.waves) {
          const dist = 18 * (d - wave.age*.98);
          lift += wave.strength * Math.exp(-dist*dist - wave.age*1.25);
        }
        const ripple = Math.sin(28*z + 7*depth - time*.28) * Math.cos(9*z + j*.9);
        ctx.lineTo(u, v - (.004 + .019*bin)*ripple*pitch - .041 * lift);
      }
      ctx.lineTo(left + width, 1);
      ctx.fillStyle = tint(steel, .048 + .07*(1-depth));
      ctx.fill();
      ctx.strokeStyle = reflection;
      ctx.lineWidth = .0012 * pitch;
      ctx.globalAlpha = .45 + .23*s.bass;
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    ctx.globalCompositeOperation = 'lighter';
    ctx.beginPath();
    for (let i = -38; i <= 38; i++) {
      ctx.moveTo(foot + .002*i, .603);
      ctx.lineTo(foot + .128*i, 1);
    }
    ctx.lineWidth = .00065;
    ctx.strokeStyle = tint(steel, .075);
    ctx.stroke();
    haze(foot, .65, .102, .31, accent, .23 + .16*impact);
    for (const wave of s.waves) {
      const radius = wave.age * .83;
      ctx.globalAlpha = Math.min(1,wave.strength * Math.exp(-wave.age*2.7));
      ctx.strokeStyle = accent;
      ctx.lineWidth = .004;
      ctx.beginPath();
      ctx.ellipse(foot, .66 + radius*.13, radius, radius*.177, 0, 0, tau);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    haze(foot, .648, .23, .011, light, .23 + .65*impact);
    haze(foot, .608, .005 + .01*impact, .066, light, .15 + .8*s.kick);

    // Nest progressively hotter cuts inside the same irregular silhouette.
    const cuts = [new Path2D(), new Path2D(), new Path2D()];
    for (const side of [-1, 1]) for (let i = 0; i <= 112; i++) {
      const u = side === 1 ? 1 - i/112 : i/112;
      const edge = Math.sin(Math.PI*u) ** .71;
      const bend = .01*Math.sin(13*u + time*.3) + .004*Math.cos(37*u) + .002*Math.sin(121*u);
      const cx = (1-2*u)*.045 + edge*bend;
      const notch = .16*Math.sin(135*u + side*2 + 2*Math.sin(16*u)) + .12*Math.cos(284*u + side*4);
      const width = .62 + .23*Math.cos(26*u + side + time*.6) + notch
        + .27*s.bands[Math.min(63, Math.floor(u*64))];
      const radius = edge * side * aperture * width;
      cuts[0].lineTo(cx + radius, .12 + u*.5);
      cuts[1].lineTo(cx + radius * (.67 + notch), .12 + u*.5);
      cuts[2].lineTo(cx + radius * (.35 + .18*Math.cos(37*u + time*1.2)), .12 + u*.5);
    }
    ctx.lineJoin = 'round';
    for (const [index, color, alpha] of [[0,accent,.62],[1,light,.57],[2,'white',1]]) {
      ctx.fillStyle = color;
      ctx.globalAlpha = alpha;
      ctx.fill(cuts[index]);
    }
    haze(.016, .30, .054, .146, accent, .22 + .27*s.high);
    haze(-.018, .45, .065, .124, light, .26 + .34*s.snare);

    // Angular fragments orbit with an illuminated, inward-facing facet.
    ctx.globalCompositeOperation = 'source-over';
    for (const [seed, initial, spin] of sparks) {
      const phase = (initial + time * (.018 + .022*spin)) % 1;
      const direction = seed > .5 ? 1 : -1;
      const distance = .042 + (seed - .5)**2 * 1.58 + .04*impact - .019*tension;
      const v = .69 - .65*phase;
      const u = direction*distance + (.37-v)*.18 + .016*Math.sin(phase*tau + seed*7);
      const r = .0012 + .014 * spin**5 * (.45 + .55*seed);
      ctx.globalAlpha = Math.sin(phase * Math.PI) * Math.min(1, 1.3 - distance*2);
      ctx.fillStyle = spin < .25 ? light : rock;
      const edge = u-direction*r*(.63 + .33*Math.sin(time*.85 + seed*75));
      ctx.beginPath();
      ctx.moveTo(edge, v-r*.27);
      ctx.lineTo(u+direction*r*seed, v-r);
      ctx.lineTo(u+direction*r, v+r*.32);
      ctx.lineTo(u-direction*r*.55, v+r*.8);
      ctx.fill();
      ctx.beginPath();
      ctx.moveTo(u-direction*r*.55, v+r*.8);
      ctx.lineTo(edge, v-r*.27);
      ctx.lineTo(u+direction*r*seed, v-r);
      ctx.lineTo(u+direction*r*.13, v-r*.09);
      ctx.fillStyle = spin < .43 ? light : facet;
      ctx.fill();
    }
    ctx.restore();
  }
  return {render, release() { drawSpace = null; canvas.width = canvas.height = 1; }};
}
