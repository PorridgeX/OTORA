'use strict';

// The scene and the glass share one WebGL context. Draw the moving light
// into a texture first so the lenses bend exactly what's behind them.
function createLiquidScene() {
  const vertex = `#version 300 es
    out vec2 uv;
    void main() {
      uv = vec2((gl_VertexID<<1)&2, gl_VertexID&2);
      gl_Position = vec4(uv*2.-1., 0., 1.);
    }`;

  const fragment = `#version 300 es
    precision highp float;
    in vec2 uv;
    out vec4 pixel;
    uniform vec2 size, pointer;
    uniform float motion;
    float sq(float v) { return v*v; }
    float bell(float x) { return exp2(-sq(x)); }
    float glow(vec2 p) { return exp2(-dot(p,p)); }
  `;

  const lightField = fragment + `
    uniform vec3 dye[4];
    uniform sampler2D cover, previous;
    uniform float clock, energy, aspect, reveal, clarity, brightness;

    void main() {
      float t = .115*clock;
      vec2 a = vec2(sin(t),cos(t*.78));
      vec2 b = vec2(sin(.69*t+.3),cos(t*.91+1.));
      vec2 parallax = motion*(pointer-.5);
      vec2 p = uv + .027*parallax;
      p += vec2(.073,.068)*sin(3.9*p.yx + 1.75*a + p*1.74);
      p += .031*sin(5.8*p.yx - 1.5*b - 2.8*p);

      // Separate the sleeve light from its reflection on the far edge.
      // Their soft tails leave the lyric column quieter than the cover.
      float bloom = glow((p-vec2(.13,.19)-.11*a)*vec2(2.8,2.61));
      float lower = glow((p-vec2(.39,.95)+.15*b)*vec2(2.9,4.2));
      float right = glow((p-vec2(.96,.38)-.10*b)*vec2(4.64,3.42));
      float halo = glow((p-vec2(.61,.04)+.14*a)*vec2(3.48,3.52));
      vec2 sleeve = p-vec2(.22,.38)-.082*b;
      sleeve.x += .29*sleeve.y;
      float glimmer = glow(sleeve*vec2(4.6,3.93));
      vec3 base = mix(dye[0],dye[2],smoothstep(.18,.76,p.x));
      vec3 c = vec3(.05,.058,.08) + .115*base
             + bloom*.32*dye[0] + lower*.185*dye[0]
             + right*.36*dye[2] + halo*.22*dye[3];
      c = mix(c,c*.33+.72*dye[1],.95*glimmer);
      c *= 1.+.07*energy-.15*smoothstep(.47,1.,uv.y);
      float luma = dot(c*c,vec3(.23,.66,.11));
      c *= inversesqrt(sqrt(1.+sq(luma/sq(.47))));
      float subject = 0.;
      if (aspect>0. && clarity>0.) {
        vec3 diffuse = c;
        // The cover is a full-height image, with its subject a quarter of
        // the way along the landscape frame. Preserve the original aspect
        // across the subject and fade before reaching the texture boundary.
        float wide = smoothstep(.89,1.12,size.x/size.y);
        vec2 anchor = mix(vec2(.5),vec2(.262,.456),wide);
        float height = max(1.15*size.y,(1.06-.45*wide)*size.x/aspect);
        vec2 position = uv - anchor + .013*parallax + .008*a;
        vec2 art = .5 + position*size/vec2(height*aspect,height);
        vec4 ink = texture(cover,art);
        // A wider natural crop carries faint, undistorted texture into
        // the opposite edge without repeating or stretching the last texel.
        float distant = max(1.16*size.y,1.56*size.x/aspect);
        vec2 farUV = .5 + (position+anchor-vec2(.266,.5))*size/vec2(distant*aspect,distant);
        vec4 trace = texture(cover,farUV);
        float fade = smoothstep(.77,.995,art.x);

        // Shape the exposure around the controls, title and lyrics while
        // keeping the fine structure of the image behind the glass.
        float left = 1.-smoothstep(.332,.601,uv.x+.04*(p.y-.44)+.016*a.y);
        float top = smoothstep(.082,.309,uv.y);
        float bottom = 1.-smoothstep(.49,.765,uv.y);
        float light = wide*left*top*bottom;
        float portrait = 1.-glow((uv-vec2(.5,.50))*vec2(1.32,4.2));
        light += (1.-wide)*portrait*.27;
        vec3 shade = c*.38 + ink.rgb*(.23+.095*wide*left);
        vec3 image = mix(shade,ink.rgb*.96+.034*c,light);
        c = mix(mix(c,image,ink.a),c*.68+.073*trace.rgb*trace.a,fade);
        float power = dot(c*c,vec3(.23,.66,.11));
        float rolloff = inversesqrt(sqrt(1.+sq(power/sq(.418))));
        subject = wide*smoothstep(.055,.81,light);
        c = mix(diffuse,c*mix(rolloff,1.,subject),clarity);
      }
      // Extra light can reach the cover directly. Ease it out behind white
      // text as the original colour approaches the readable brightness limit.
      float gain = brightness;
      if (brightness>1.) {
        float level = sqrt(dot(c*c,vec3(.23,.66,.11)));
        float room = max(0.,.44-level);
        float increase = brightness-1.;
        float limited = increase*room/(room+increase*level);
        gain = 1.+mix(limited,increase,subject);
      }
      c *= gain;
      if (reveal<1.) c = mix(texture(previous,uv).rgb,c,reveal);
      pixel = vec4(c,1.);
    }`;

  const glass = fragment + `
    uniform sampler2D scene;
    uniform vec4 boxes[2];   // x, y, width, height
    uniform vec2 shapes[2];  // radius, visibility
    uniform float aa, refraction, shine, pressure;

    // The xy components are the outward-facing gradient, z is signed
    // distance. Both are measured against the actual CSS corner radius.
    vec3 surface(vec2 p, vec2 halfSize, float r) {
      vec2 q = abs(p) - halfSize + r;
      vec2 outside = max(q,0.);
      float len = length(outside);
      vec2 normal = len>0. ? outside/len : (q.x>q.y ? vec2(1.,0.) : vec2(0.,1.));
      return vec3(sign(p)*normal, len+min(max(q.x,q.y),0.)-r);
    }

    vec3 lens(vec2 p, vec2 halfSize, vec3 field, vec2 pos, vec2 shape) {
      float d = -field.z;
      vec2 local = p/halfSize;
      vec2 view = motion*(pointer-.5);
      vec2 delta = pos - pointer*size;
      vec2 contact = delta/clamp(min(halfSize.x/300.,halfSize.y/30.),.42,1.);
      float falloff = glow(contact/vec2(104.,74.));
      float hit = motion*falloff;
      float press = pressure*hit*smoothstep(.03,.18,falloff);

      // Roll the normal from vertical to grazing across the entire shoulder.
      // Flatten it before the corner's inner radius reaches zero so adjacent
      // sides meet without creases, including on the small settings preview.
      float bevel = min(min(shape.x,21.),.66*halfSize.y)*(.85+.10*press);
      float u = clamp(1.-d/max(bevel,.001),0.,1.);
      float slope = smoothstep(0.,1.,u);
      float facing = sqrt(max(0.,1.-sq(slope)));
      vec3 normal = vec3(field.xy*slope,facing);
      vec3 ray = refract(vec3(0.,0.,-1.),normal,1./1.48);
      float thickness = (1.95+.55*facing)*bevel + 5.*press;
      float strength = shape.y*refraction;
      vec2 bend = ray.xy*thickness*strength/(-ray.z);

      // The viewing angle also shifts rays along the rim. Limit the shift
      // on ultrawide displays and leave the shallow convex centre sharp.
      vec2 focus = 6.*view - vec2(.019,.078)*p - delta*(.018*hit+.093*press);
      focus += slope*(14.*view - vec2(min(22.,.023*halfSize.x),3.)*local);
      vec2 sampleUV = (pos+strength*focus+bend)/size;
      vec3 c = texture(scene,sampleUV).rgb;
      if (slope*strength>0.) {
        vec2 split = bend*.021/size;
        c.r = texture(scene,sampleUV-split).r;
        c.b = texture(scene,sampleUV+split).b;
      }

      // Keep the face transparent. Allow brighter, more saturated detail
      // around the edge where it cannot compete with control labels.
      vec3 light = vec3(.92,.96,1.);
      c = mix(c,light,.038-.012*local.y);
      float power = dot(c*c,vec3(.23,.66,.11));
      float edge = slope*min(1.,strength);
      c *= (1.+.095*edge)*inversesqrt(sqrt(1.+sq(power/sq(.424+.16*edge))));

      // Two opposite soft lights catch the curved ends. The moving specular
      // reflection rides the lip while the return from the far surface sits
      // further in. Vary both along the length of the bars, even at rest.
      float specular = .043*hit + .026*press;
      if (u>0. && shine>0.) {
        vec2 axis = normalize(vec2(.68,.75)-.18*view);
        float alignment = dot(field.xy,axis);
        float arc = pow(abs(alignment),10.)*(.19+.81*sq(local.x));
        float strip = bell((local.x-.67*field.y-.58*view.x)/.29);
        float fill = bell((local.x+.63*field.y+.43*view.x)/.25);
        float key = .57*arc + .275*strip*abs(field.y);
        float glint = motion*glow(contact/vec2(60.,54.));
        float lip = bell((d-.52)/max(.46,aa*.62));
        float fresnel = pow(1.-facing,5.);
        specular += (.84*lip+.42*fresnel)*(key+.42*glint);
        specular += bell((u-.78)/.09)*(.009+.17*key+.046*fill+.066*hit);
      }
      return mix(c,light,min(.90,shine*specular));
    }

    void main() {
      vec2 coord = vec2(uv.x,1.-uv.y);
      vec2 pos = coord*size;
      vec3 c = texture(scene,coord).rgb;
      int i = coord.y < .5 ? 0 : 1;
      vec2 halfSize = .5*boxes[i].zw;
      vec2 p = pos-boxes[i].xy-halfSize;
      float vis = shapes[i].y;
      if (vis>0. && abs(p.y)<halfSize.y+48.) {
        vec3 field = surface(p,halfSize,shapes[i].x);
        float shadow = exp2(-max(field.z-4.*field.y,0.)*.112);
        c *= 1.-.095*shadow*vis;
        if (field.z < .5*aa) {
          float cover = smoothstep(-.5*aa,.5*aa,-field.z);
          c = mix(c,lens(p,halfSize,field,pos,shapes[i]),cover*vis);
        }
      }
      float noise = fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(.06711056,.00583715))));
      pixel = vec4(c+(noise-.5)/255.,1.);
    }`;

  // Cover swatches are already lightness-matched. Keep their hues, adding
  // neighbouring tints for one-colour sleeves and a cool, clear edge light.
  function palette(colors) {
    const hues = (colors || []).map(hex => {
      const [r,g,b] = [1,3,5].map(i => parseInt(hex.slice(i,i+2),16));
      const hi = Math.max(r,g,b), chroma = hi-Math.min(r,g,b);
      if (chroma < 8) return NaN;
      const h = hi === r ? (g-b)/chroma : hi === g ? (b-r)/chroma+2 : (r-g)/chroma+4;
      return (360+60*h)%360;
    }).filter(Number.isFinite);
    const distance = (a,b) => Math.abs((a-b+540)%360-180);
    const hue = hues[0] ?? 219;
    const other = hues.slice(1).sort((a,b) => distance(b,hue)-distance(a,hue));
    // Pair warm artwork with the peach / gold in its highlights. For a
    // monochromatic cover, leave just a little hue separation at the edge.
    const warm = hue < 60;
    const blue = hue > 174 && hue < 263;
    const companion = (warm ? other.at(-1) : other[0]) ?? hue + (blue ? -30 : 24);
    const rose = hue > 282 && hue < 333;
    const accent = other.length > 1 && !rose ? other[warm ? 0 : 1] : hue+(hue>90 && hue<260 ? 19 : -32);
    const tint = (h,s) => [0,240,120].map(n =>
      1-s + s*Math.max(0,Math.min(1,Math.abs((h+n+360)%360-180)/60-1)));
    return [...tint(hue,.68),...tint(companion,.44),...tint(accent,.56),...tint(hue,.37)];
  }

  function compile(gl, source, names) {
    const program = gl.createProgram();
    for (const [type, code] of [[gl.VERTEX_SHADER,vertex],[gl.FRAGMENT_SHADER,source]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader,code);
      gl.compileShader(shader);
      gl.attachShader(program,shader);
      gl.deleteShader(shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program,gl.LINK_STATUS)) {
      const message = gl.getProgramInfoLog(program);
      gl.deleteProgram(program);
      throw new Error(message);
    }
    const uniforms = {};
    for (const name of ['size','pointer','motion',...names]) {
      uniforms[name] = gl.getUniformLocation(program,name);
    }
    return {program,uniforms};
  }

  let state;
  function release() {
    if (!state) return;
    const {canvas,gl,restore,lost} = state;
    if (gl) {
      canvas.removeEventListener('webglcontextlost',lost);
      canvas.removeEventListener('webglcontextrestored',restore);
      // Resource handles from a lost context are invalid after restoration.
      if (!state.invalid) {
        gl.useProgram(null);
        gl.bindTexture(gl.TEXTURE_2D,null);
        gl.bindFramebuffer(gl.FRAMEBUFFER,null);
        gl.deleteFramebuffer(state.fbo);
        gl.deleteTexture(state.texture);
        gl.deleteTexture(state.cover);
        gl.deleteTexture(state.previous);
        gl.deleteProgram(state.lightField?.program);
        gl.deleteProgram(state.glass?.program);
      }
      canvas.width = canvas.height = 1;
    }
    state = null;
  }

  function prepare(canvas) {
    release();
    const gl = canvas.getContext('webgl2',{
      alpha:true, antialias:false, depth:false, stencil:false, powerPreference:'low-power',
    });
    state = {canvas,gl,ready:false};
    if (!gl) return;
    state.lost = event => {
      event.preventDefault();
      state.invalid = true;
      state.ready = false;
      state.transitioning = false;
    };
    // The host requests a fresh frame after restoration. Rebuild lazily
    // on that frame, using the same fallback path as on first activation.
    state.restore = release;
    canvas.addEventListener('webglcontextlost',state.lost);
    canvas.addEventListener('webglcontextrestored',state.restore);
    if (gl.isContextLost()) {
      state.invalid = true;
      return;
    }
    state.maxTexture = gl.getParameter(gl.MAX_TEXTURE_SIZE);
    state.lightField = compile(gl,lightField,[
      'dye[0]', 'cover', 'previous', 'aspect', 'reveal', 'clarity', 'brightness', 'clock', 'energy',
    ]);
    state.glass = compile(gl,glass,['scene','boxes[0]','shapes[0]','aa','refraction','shine','pressure']);
    state.boxes = new Float32Array(8);
    state.shapes = new Float32Array(4);
    state.fbo = gl.createFramebuffer();
    state.texture = texture(gl);
    gl.bindFramebuffer(gl.FRAMEBUFFER,state.fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,state.texture,0);
    state.ready = true;
  }

  function texture(gl) {
    const handle = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D,handle);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    return handle;
  }

  function artwork(source, now, still) {
    const {gl} = state;
    if (source !== state.source) {
      // Snapshot the current colour pass, never the controls. Even a skip
      // halfway through a crossfade starts from the image actually on screen.
      if (!still && state.fw) {
        gl.bindFramebuffer(gl.FRAMEBUFFER,state.fbo);
        state.previous ??= texture(gl);
        gl.bindTexture(gl.TEXTURE_2D,state.previous);
        gl.copyTexImage2D(gl.TEXTURE_2D,0,gl.RGBA,0,0,state.fw,state.fh,0);
        state.appeared = now;
      }
      state.source = source;
      gl.deleteTexture(state.cover);
      state.cover = texture(gl);
      const w = source?.naturalWidth || source?.width, h = source?.naturalHeight || source?.height;
      state.aspect = 0;
      if (w && h && Math.max(w,h) <= state.maxTexture) {
        try {
          gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,source);
          state.aspect = w/h;
        } catch { /* Tainted images retain the palette-based background. */ }
      }
      if (!state.aspect) gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,1,1,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
    }
    if (!state.previous) return 1;
    const t = still ? 1 : Math.min(1,(now-state.appeared)/780);
    if (t === 1) {
      gl.deleteTexture(state.previous);
      state.previous = null;
    }
    return t*t*(3-2*t);
  }

  function percent(value, low, high) {
    return Number.isFinite(value) ? Math.min(high, Math.max(low, value)) / 100 : 1;
  }

  function render(canvas,options) {
    if (state?.canvas !== canvas) {
      try {
        prepare(canvas);
      } catch (error) {
        console.warn('Liquid scene unavailable',error);
        release();
        state = {canvas,ready:false};
      }
    }
    if (!state.ready) return false;
    const {width:w,height:h,top,bottom,time,energy,pressure,pointer} = options;
    if (!w || !h) return false;
    const {gl,texture,fbo} = state;
    const tuning = options.tuning || {};
    const clarity = percent(tuning.clarity, 0, 100);
    const motion = percent(tuning.motion, 0, 150);
    // Use the same full-resolution pixel grid for the artwork and lenses.
    // A high-DPI preview still fits under the 4K target without a DPR cap.
    const scale = Math.min(Math.max(1, window.devicePixelRatio || 1),
      Math.sqrt(8400000/(w*h)), state.maxTexture/Math.max(w,h));
    const width = Math.max(1,Math.round(w*scale)), height = Math.max(1,Math.round(h*scale));
    const now = performance.now();
    const reveal = artwork(options.artwork ?? null,now,options.still || !clarity);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    if (width !== state.fw || height !== state.fh) {
      gl.bindTexture(gl.TEXTURE_2D,texture);
      gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,width,height,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
      state.fw = width;
      state.fh = height;
    }
    // The music clock can be stopped between tracks. Fade the light on a
    // separate wall clock and tell the owner when it can stop requesting frames.
    const swatches = options.palette?.length ? options.palette : null;
    if (state.swatches !== swatches) {
      state.swatches = swatches;
      state.target = palette(swatches);
      state.from = new Float32Array(state.dye || state.target);
      state.change = state.dye ? now : now-920;
      state.dye ??= new Float32Array(state.target);
    }
    const progress = options.still ? 1 : Math.min(1,(now-state.change)/920);
    if (options.still) state.change = now-920;
    state.transitioning = reveal < 1 || progress < 1;
    const blend = progress*progress*(3-2*progress);
    for (let i=0;i<state.dye.length;i++) {
      state.dye[i] = state.from[i] + blend*(state.target[i]-state.from[i]);
    }

    for (const pass of [state.lightField,state.glass]) {
      const u = pass.uniforms;
      gl.useProgram(pass.program);
      gl.uniform2f(u.size,w,h);
      gl.uniform2f(u.pointer,pointer[0],pointer[1]);
      gl.uniform1f(u.motion,motion);
      if (pass === state.lightField) {
        gl.uniform1f(u.clock,time);
        gl.uniform1f(u.energy,energy);
        gl.bindFramebuffer(gl.FRAMEBUFFER,fbo);
        gl.viewport(0,0,width,height);
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D,state.previous || state.cover);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D,state.cover);
        gl.uniform1i(u.cover,0);
        gl.uniform1i(u.previous,1);
        gl.uniform1f(u.aspect,state.aspect);
        gl.uniform1f(u.reveal,reveal);
        gl.uniform1f(u.clarity,clarity);
        gl.uniform1f(u.brightness,percent(tuning.brightness, 50, 130));
        gl.uniform3fv(u['dye[0]'],state.dye);
      } else {
        gl.uniform1f(u.pressure,pressure);
        gl.bindFramebuffer(gl.FRAMEBUFFER,null);
        gl.viewport(0,0,width,height);
        gl.bindTexture(gl.TEXTURE_2D,texture);
        gl.uniform1i(u.scene,0);
        const {boxes,shapes} = state;
        for (let i=0;i<2;i++) {
          const rect = i === 0 ? top : bottom;
          shapes[2*i+1] = rect?.[2] && rect?.[3] ? (options.visibility ?? 1) : 0;
          if (!shapes[2*i+1]) continue;
          for (let k=0;k<4;k++) boxes[4*i+k] = rect[k];
          shapes[2*i] = Math.min(rect[4],rect[2]/2,rect[3]/2);
        }
        gl.uniform4fv(u['boxes[0]'],boxes);
        gl.uniform2fv(u['shapes[0]'],shapes);
        gl.uniform1f(u.aa,1/scale);
        gl.uniform1f(u.refraction,percent(tuning.refraction, 0, 180));
        gl.uniform1f(u.shine,percent(tuning.shine, 0, 180));
      }
      gl.drawArrays(gl.TRIANGLES,0,3);
    }
    return true;
  }

  return {render,release,get transitioning() { return !!state?.transitioning; }};
}

const LiquidScene = createLiquidScene();
