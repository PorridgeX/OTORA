'use strict';

// PULSE. World units are shared by the terrain, rotor and ballistic debris.
// The camera looks down +Z. The principal point can slide to clear the lyrics
// without changing the perspective or the apparent weight of a kick.
function createPulseScene(canvas) {
  const gl = canvas.getContext('webgl2', {
    alpha:true, antialias:true, depth:true, powerPreference:'high-performance',
  });
  if (!gl) return null;
  const resources = [];
  const release = () => {
    // A draw can fail mid-pass. Leave the context reusable by the next
    // renderer, even when the failed pass had a framebuffer or VAO bound.
    if (!gl.isContextLost()) {
      gl.bindFramebuffer(gl.FRAMEBUFFER,null);
      gl.bindVertexArray(null);
      gl.useProgram(null);
      gl.depthMask(true);
      gl.disable(gl.BLEND);
      gl.disable(gl.DEPTH_TEST);
      gl.activeTexture(gl.TEXTURE0);
    }
    while (resources.length) resources.pop()();
  };
  const common = `#version 300 es
precision highp float;
precision highp int;
uniform vec4 frame;   // aspect, horizontal origin, horizon, focal length
uniform vec4 drums;   // kick, snare, hats, beat
uniform vec4 sound;   // bass, mids, air, level
uniform vec4 flow;    // playhead, tension, release, suspended motion
uniform vec3 passage; // sustained energy, lead-in, initial surge
uniform vec2 waves[4];
uniform float bands[64];
const float pi=3.14159265;
const float tau=6.28318531;
uniform vec3 fire;
uniform vec3 hot;
uniform vec3 steel;
const vec3 hub=vec3(0.,4.38,18.);
const float eye=4.6;
float sat(float x){return clamp(x,0.,1.);}
float sq(float x){return x*x;}
float hash(float x){return fract(sin(mod(x,817.4)*13.721)*4375.57);}
float hash2(vec2 p){
  vec3 a=fract(p.xyx*vec3(.1031,.11369,.13787));
  a+=dot(a,a.yzx+19.19);
  return fract((a.x+a.y)*a.z);
}
float noise(vec2 p){
  vec2 i=floor(p),f=fract(p);
  f=f*f*(3.-2.*f);
  return mix(mix(hash2(i),hash2(i+vec2(1,0)),f.x),
             mix(hash2(i+vec2(0,1)),hash2(i+1.),f.x),f.y);
}
float bin(float x){
  float b=sat(x)*63.;
  int i=int(b);
  return mix(bands[i],bands[min(i+1,63)],fract(b));
}
mat2 rot(float a){float c=cos(a),s=sin(a);return mat2(c,s,-s,c);}
vec4 project(vec3 p){
  return vec4((frame.y*2.-1.)*p.z+2.*p.x*frame.w/frame.x,
              (1.-2.*frame.z)*p.z+2.*(p.y-eye)*frame.w,p.z-.4,p.z);
}
`;
  const screen = `
out vec2 uv;
void main(){
  vec2 p=vec2((gl_VertexID<<1)&2, gl_VertexID&2);
  uv=p;
  gl_Position=vec4(2.*p-1.,0.,1.);
}`;
  const atmosphere = `
in vec2 uv;
out vec4 frag;
void main(){
  vec2 p=(uv-vec2(frame.y,1.-frame.z))*vec2(frame.x,1.)/frame.w;
  float r=length(p);
  float t=flow.x*.018;
  vec2 q=p*vec2(3.,7.);
  float n=noise(q+vec2(t,0.))*.52+noise(q*2.36-vec2(t,.7))*.29
         +noise(q*5.8+t)*.13+noise(q*14.-t)*.06;
  float haze=exp(-sq((p.y+.058+.055*n)*4.8));
  float bloom=exp(-sq((r-.155)*8.5));
  float column=exp(-sq((p.x+.65*p.y)*2.6))*smoothstep(-.26,.46,p.y);
  vec3 col=vec3(.022,.035,.055)+steel*(.042+.16*column*n);
  col+=steel*haze*(.1+.31*n)*(.78+.22*cos(p.x*5.));
  col+=mix(steel,hot,.14)*(.14+.19*n)*bloom;
  col+=fire*(.11+.12*drums.x+.1*flow.z)*exp(-sq((r-.14)*19.));
  col+=fire*(.14+.23*flow.y+.21*flow.z)*exp(-sq((p.y+.092)*20.))*exp(-sq(p.x*3.));
  frag=vec4(col,1.);
}`;

  // One indexed solid per spectral cell. Bevels catch the light separately
  // from the face and shafts, so neighbouring columns remain readable at rest.
  const ground = `
layout(location=0) in vec3 corner;
layout(location=1) in vec3 normal;
out vec3 color;
out float depth;
const int nx=210;
const float pitch=.195;
void main(){
  vec2 id=vec2(gl_InstanceID%nx,gl_InstanceID/nx);
  vec2 grid=(id-vec2(105.,62.))*pitch;
  vec2 xz=rot(.19)*grid;
  float z=xz.y+hub.z;
  float x=xz.x;
  float r=length(xz);
  float t=flow.x*.68;
  float grain=hash2(id);
  float slope=smoothstep(1.3,9.,abs(x)+.9*sin(.5*xz.y));
  float lo=bin(.04+abs(x)*.016);
  float mid=bin(.18+.61*abs(sin(.128*x+.054*xz.y)));
  float hi=bin(.57+.41*abs(sin(.28*x-.07*xz.y)));
  float local=bin(.06+.88*abs(sin(.055*x+.066*xz.y)));
  float curl=.47*sin(x*.68+t*.82)+.3*cos(xz.y*.64-.41*t);
  float dunes=sin(xz.y*.71+curl-.48*x+t);
  float fold=sin(x*.62+xz.y*.29+curl-t*.74);
  float ridge=pow(sat(.54+.26*dunes+.24*fold+.15*curl),2.);
  float base=.52+.23*cos(.63*r-t)+.14*dunes+.08*fold;
  float y=base+(.44+1.9*ridge+.38*curl+1.08*mid+1.5*local*ridge)*slope;
  y+=.56*smoothstep(1.,5.,abs(x))*noise(grid*.92+t*.42);
  y+=.22*hi*grain+.6*lo*exp(-.12*r)+.15*local;
  float wave=0.,crest=0.;
  for(int i=0;i<4;i++){
    float a=waves[i].x;
    float d=r-a*13.;
    float f=waves[i].y*exp(-1.2*a);
    wave+=f*(exp(-sq(d*1.24))-.34*exp(-sq((d+1.04)*1.25)));
    crest+=f*exp(-sq(d*2.7));
  }
  float charge=flow.y*exp(-sq((r-2.4-7.*(1.-flow.y))*1.3));
  float seam=exp(-sq(r*.37));
  y+=1.28*wave+.44*charge+(.96*drums.x-.52*flow.y)*seam+.68*flow.z*ridge;
  y=max(.08,y);
  vec2 lateral=rot(.19)*corner.xz*pitch;
  vec3 p=vec3(x+lateral.x,corner.y<-.5?-.55:y+corner.y,z+lateral.y);
  gl_Position=project(p);
  vec2 axis=rot(.19)*normal.xz;
  vec3 N=vec3(axis.x,normal.y,axis.y);
  vec3 V=normalize(vec3(0.,eye,0.)-p);
  vec3 key=hub-p;
  float dist=length(key);
  vec3 L=key/max(.01,dist);
  vec3 R=reflect(-V,N);
  float occ=corner.y<-.5?.04:1.;
  float diffuse=max(0.,dot(N,L));
  float skylight=max(0.,N.y)*(.56+.44*ridge);
  float spec=pow(sat(dot(R,L)),13.);
  float streak=exp(-sq(x*.52))*(.28+.72*grain);
  float radiance=(.28+drums.x*.26+flow.z*.33+sound.x*.22)*min(1.,8./dist);
  float glint=pow(sat(dot(R,normalize(vec3(-.32,.63,.89)))),9.);
  float metallic=pow(sat(dot(N,normalize(vec3(-.86,.24,.31)))),3.);
  vec3 c=vec3(.024,.031,.042)+steel*(.11*skylight+.19*metallic+.38*glint);
  c*=.67+.49*grain+.38*hi;
  c+=radiance*(fire*(.17*diffuse+.64*spec+.64*streak+.44*seam)+hot*spec*.33);
  float edge=step(.01,N.y)*step(N.y,.96);
  float flare=step(.88,grain)*hi+step(.985,grain)*.21;
  c+=edge*(steel*(.16+.21*mid+.38*glint)+hot*diffuse*radiance*.31);
  c+=steel*flare*(.23+.86*drums.z)+fire*(.36*charge+crest*.95)*(.66+grain);
  c+=hot*crest*(.29+.6*edge);
  c+=fire*step(.953,grain)*smoothstep(.21,.61,local)*(.42+drums.y);
  c=mix(vec3(.013,.018,.029),c,occ);
  float fog=smoothstep(17.,43.,z);
  color=mix(c,steel*.29+fire*.09,fog*.92);
  depth=z;
}`;
  const groundFrag = `
in vec3 color;
in float depth;
out vec4 frag;
void main(){
  frag=vec4(color*smoothstep(1.6,6.4,depth),1.);
}`;

  // Stacked annular shells. Live bins displace the vanes independently.
  const rotor = `
layout(location=0) in vec3 vertex;
layout(location=1) in vec3 normal;
uniform vec4 sector;
uniform vec4 ring;
out vec3 color;
out vec3 detail;
void main(){
  float slot=float(gl_InstanceID);
  float seed=hash(slot+ring.w*12.);
  float time=flow.x;
  float a=tau*(slot+mix(ring.y*.5,1.-ring.y*.5,vertex.z))/ring.x+ring.z*time;
  float voice=bin(.035+.92*abs(sin(slot*3.14159/ring.x)));
  float kick=drums.x;
  float kind=ring.w;
  float radius=mix(sector.x,sector.y,vertex.x);
  float axial=sector.w+vertex.y*sector.z;
  if(kind==3.){
    radius+=vertex.x*(.42*voice+.25*drums.y*seed+.19*sound.z);
    axial-=voice*.23;
  }
  if(kind==4.) axial+=.43*flow.y-.32*kick;
  float elastic=.009*sound.y*sin(4.*a+1.3*time)+.017*drums.y*cos(3.*a+time);
  radius*=1.+elastic+.043*kick+.054*flow.z-flow.y*.085;
  axial+=.18*kick+flow.y*.58*(radius-2.65);
  vec2 radial=vec2(cos(a),sin(a));
  vec3 p=vec3(radial*radius,axial);
  vec3 N=vec3(radial*normal.x+vec2(-radial.y,radial.x)*normal.z,normal.y);
  mat2 tilt=rot(-.19+.088*sin(.29*time)-.078*flow.y);
  mat2 yaw=rot(.38+.16*cos(.188*time)+.088*flow.z);
  p.yz=tilt*p.yz;
  N.yz=tilt*N.yz;
  p.xz=yaw*p.xz;
  N.xz=yaw*N.xz;
  p+=hub+vec3(0.,.093*sin(time*.89)+.11*flow.y,0.);
  gl_Position=project(p);
  vec3 V=normalize(vec3(0.,eye,0.)-p);
  vec3 R=reflect(-V,N);
  float fres=pow(1.-abs(dot(N,V)),3.);
  float face=abs(normal.y);
  float key=pow(sat(dot(R,normalize(vec3(-.51,.78,-.52)))),6.);
  float softkey=pow(sat(dot(N,normalize(vec3(-.38,.91,-.26)))),6.);
  float lamp=exp(-sq((R.y+.38)*8.));
  float rim=pow(sat(dot(R,normalize(vec3(.72,.61,.2)))),11.);
  float stripe=abs(sin(11.*a+time*.32));
  float tooth=step(.78,seed);
  vec3 c=vec3(.034,.046,.061)+steel*(.28*softkey+.56*key+.18*fres+.19*lamp+.87*rim);
  c*=.72+.42*seed;
  c+=fire*(.035+.38*pow(sat(-normal.x),3.))*(.56+.57*kick+flow.y);
  c+=hot*(.21+.24*lamp)*(1.-face)*step(.87,stripe);
  if(kind==1.) c*=.27;
  if(kind==2.){
    float power=.88+.22*sound.x+.34*kick+.45*flow.z+.4*flow.y;
    c=power*mix(fire,hot,.18+.76*pow(stripe,6.));
  }
  if(kind==3.){
    c*=.83;
    c+=mix(fire,hot,.52*tooth)*step(.994,vertex.x)*(.28+1.4*voice);
  }
  if(kind==4.) c+=fire*tooth*(.2+drums.y*.84);
  if(kind==5.) c=mix(.11*steel,hot,step(.72,seed)+.75*voice);
  color=c;
  detail=vec3(a,radius,face);
}`;
  const rotorFrag=`
in vec3 color;
in vec3 detail;
uniform vec4 ring;
out vec4 frag;
void main(){
  vec3 c=color;
  if(ring.w==0. || ring.w==4.){
    float line=abs(fract(detail.y*10.)-.5);
    float fine=1.-smoothstep(.018,.018+max(.004,fwidth(line)),line);
    c*=1.-fine*.43*detail.z;
    c+=steel*.042*noise(gl_FragCoord.xy*.6);
  }
  frag=vec4(c,1.);
}`;
  const particles=`
uniform float density;
out vec3 color;
void main(){
  float id=float(gl_VertexID);
  float a=hash(id+19.)*tau, k=hash(id*.47), speed=hash(id+1.13);
  float r=2.6+8.*k;
  float t=flow.x;
  vec3 p;
  float life;
  float scale=1.;
  if(id<2000.){
    life=fract(hash(id+11.)+t*(.04+.117*speed));
    r*=1.-.46*flow.y+.31*flow.z;
    a+=t*(.02+.12*k);
    p=vec3(cos(a)*r,.1+life*(4.+6.*k),hub.z+sin(a)*r*1.18);
    p.x+=.21*sin(p.y*1.6+t+id);
    color=mix(steel,fire,step(.32,k))*(.24+1.29*drums.z+.36*sound.z);
    scale*=.52+.47*k;
  }else{
    vec2 event=waves[(gl_VertexID-2000)/300];
    float age=event.x;
    life=sat(age/(.45+speed*.65));
    r=1.+age*(1.5+6.*k);
    float y=1.1+age*(3.+7.*speed)-8.2*age*age;
    p=vec3(cos(a)*r,y,hub.z+sin(a)*r);
    color=mix(fire,hot,speed)*event.y*(1.52+drums.y);
    scale*=.7+.68*speed;
  }
  color*=smoothstep(0.,.12,life)*(1.-smoothstep(.58,1.,life));
  gl_Position=project(p);
  gl_PointSize=clamp(density*(1.1+2.5*speed)*scale*16./max(3.,p.z),1.,9.);
}`;
  const sparks=`
in vec3 color;
out vec4 frag;
void main(){
  float d=length(gl_PointCoord-.5);
  frag=vec4(color*(1.-smoothstep(.05,.51,d)),1.);
}`;

  const composite=`
in vec2 uv;
uniform sampler2D scene;
uniform float lyricShade;
uniform float spaceView;
out vec4 frag;
void main(){
  vec3 c=textureLod(scene,uv,0.).rgb;
  vec3 fine=textureLod(scene,uv,2.2).rgb;
  vec3 wide=textureLod(scene,uv,4.7).rgb;
  vec3 air=textureLod(scene,uv,6.5).rgb;
  vec3 halo=max(vec3(0.),fine-.32)*.4+max(vec3(0.),wide-.23)*.54+air*air*.42;
  c+=halo*mix(.46+.19*drums.x+.16*flow.z,.37+.08*flow.z,spaceView);
  c=pow(max(c,vec3(0.)),vec3(1.16));
  vec2 d=uv-.5;
  c*=1.-(.97-.38*spaceView)*dot(d,d);
  c*=mix(.54+.46*smoothstep(.0,.27,uv.y),1.,spaceView);
  float veil=frame.x>=1.?smoothstep(.37,.595,uv.x):smoothstep(.34,.65,1.-uv.y);
  c*=1.-(.78-.16*spaceView)*veil*lyricShade;
  c=min(c,vec3(.74))+.26*(1.-exp(-max(c-.74,vec3(0.))*3.85));
  c*=(1.-.28*flow.w)*(.85+.15*passage.x-.21*passage.y);
  frag=vec4(c,1.);
}`;

  function program(vs, fs) {
    const p = gl.createProgram();
    resources.push(() => gl.deleteProgram(p));
    for (const [type, source] of [[gl.VERTEX_SHADER,vs],[gl.FRAGMENT_SHADER,fs]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, common + source);
      gl.compileShader(shader);
      gl.attachShader(p,shader);
      gl.deleteShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(shader));
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p,gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p));
    const uniforms = {};
    for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) {
      const {name} = gl.getActiveUniform(p,i);
      uniforms[name.split('[')[0]] = gl.getUniformLocation(p,name);
    }
    return {p,uniforms};
  }
  function mesh(make) {
    const data = [];
    const quad = (a,b,c,d,n) => {
      for (const v of [a,b,c,c,d,a]) data.push(...v,...n);
    };
    make(quad);
    const vao=gl.createVertexArray(), buffer=gl.createBuffer();
    resources.push(() => {gl.deleteVertexArray(vao); gl.deleteBuffer(buffer);});
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW);
    for (let i=0; i<2; i++) {
      gl.enableVertexAttribArray(i);
      gl.vertexAttribPointer(i,3,gl.FLOAT,false,24,12*i);
    }
    gl.bindVertexArray(null);
    return {vao,count:data.length/6};
  }
  function column(quad) {
    const rim = (s,y) => [[-s,y,-s],[s,y,-s],[s,y,s],[-s,y,s]];
    const top=rim(.424,0), edge=rim(.476,-.014), foot=rim(.476,-1);
    quad(...top,[0,1,0]);
    for (let i=0; i<4; i++) {
      const j=(i+1)%4, nx=[0,1,0,-1][i], nz=[-1,0,1,0][i];
      quad(top[i],top[j],edge[j],edge[i],[nx*.707,.707,nz*.707]);
      quad(edge[i],edge[j],foot[j],foot[i],[nx,0,nz]);
    }
  }
  function vane(quad) {
    const edge=[[0,-.4],[.09,-.5],[.91,-.5],[1,-.4],[1,.5],[0,.5]];
    const normals=[[-.707,-.707,0],[0,-1,0],[.707,-.707,0],[1,0,0],[0,1,0],[-1,0,0]];
    for (let i=0; i<edge.length; i++) {
      const a=edge[i], b=edge[(i+1)%edge.length];
      quad([...a,0],[...b,0],[...b,1],[...a,1],normals[i]);
    }
    for (const z of [0,1]) quad([0,-.4,z],[1,-.4,z],[1,.5,z],[0,.5,z],[0,0,2*z-1]);
  }
  // Radius interval, axial thickness and offset, number of segments,
  // angular gap, velocity, material index.
  const shells = [
    [2.13,3.18,.76,.12,180,0,.028,1],
    [2.23,2.94,.78,-.025,120,.04,.035,0],
    [2.06,2.18,.62,-.15,180,.008,-.09,2],
    [2.21,2.29,.19,-.453,192,.18,.095,5],
    [2.38,2.79,.22,-.47,48,.056,.035,4],
    [2.84,2.92,.12,-.466,144,.05,.035,2],
    [2.98,3.17,.54,-.125,192,.01,.046,0],
    [3.17,3.35,.23,.02,240,.21,-.038,3],
    [1.93,2.04,.59,.01,180,.026,-.08,0],
    [1.89,1.93,.14,-.17,186,.012,-.08,2],
  ];
  try {
    const rift=createPulseRift(gl,program,screen,resources);
    const lattice=createPulseField(gl,program,screen,resources);
    const space=createPulseSpace(gl,program,screen,resources);
    const sky=program(screen,atmosphere), field=program(ground,groundFrag);
    const hub=program(rotor,rotorFrag), dust=program(particles,sparks), finish=program(screen,composite);
    const tile=mesh(column), tooth=mesh(vane);
    const scene=gl.createTexture();
    resources.push(() => gl.deleteTexture(scene));
    gl.bindTexture(gl.TEXTURE_2D,scene);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR);
    const projection=new Float32Array(4), pulses=new Float32Array(8);
    let width=0, height=0, lastTime, lastTrack, tension=0, lead=0;
    function render(s,time,shade,rest) {
      // The wavefront hits exactly on the attack. Let the compressed
      // geometry and exposure unwind over the following frames.
      const step=time-lastTime;
      const tail=lastTrack===s.trackId && step>=0 && step<.22 ? Math.exp(-step/.086) : 0;
      tension=Math.max(tension*tail,Math.max(s.build,s.rise)+.12*s.anticipation);
      lead=Math.max(lead*tail,s.rise);
      lastTime=time;
      lastTrack=s.trackId;
      const w=canvas.width,h=canvas.height;
      if (w!==width || h!==height) {
        gl.viewport(0,0,w,h);
        gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA8,w,h,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
        width=w; height=h;
      }
      const tall=w<h;
      projection[0]=w/h;
      projection[1]=tall?.5:.5-.178*shade;
      projection[2]=tall?.43-.114*shade:.391;
      projection[3]=(tall?Math.min(.88,1.42*w/h)*(1.-.25*shade):1.)*(1.+s.drop*.028-.06*s.section);
      pulses.fill(0);
      s.waves.forEach(({age,strength},i) => {pulses[i*2]=age; pulses[i*2+1]=strength;});
      function use({p,uniforms:u}) {
        gl.useProgram(p);
        gl.uniform4fv(u.frame,projection);
        if (u.fire) gl.uniform3fv(u.fire,s.colors[0]);
        if (u.steel) gl.uniform3fv(u.steel,s.colors[1]);
        if (u.hot) gl.uniform3fv(u.hot,s.colors[2]);
        if(u.sound) gl.uniform4f(u.sound,s.bass,s.mid,s.high,s.energy);
        if(u.drums) gl.uniform4f(u.drums,s.kick,s.snare,s.hat,s.beat);
        if(u.flow) gl.uniform4f(u.flow,time,tension,Math.max(s.drop,s.burst),rest);
        if(u.passage) gl.uniform3f(u.passage,s.section,lead,s.burst);
        if(u.bands) gl.uniform1fv(u.bands,s.bands);
        if(u.waves) gl.uniform2fv(u.waves,pulses);
        return u;
      }
      gl.clear(gl.DEPTH_BUFFER_BIT);
      if (s.space) space(use,w,h,s,time,shade);
      else if (s.field) lattice(use,h,s,time);
      else if (s.rift) rift(use,h,s.waves.length);
      else ringScene(use,h,s.waves.length);
      gl.disable(gl.DEPTH_TEST);
      gl.copyTexSubImage2D(gl.TEXTURE_2D,0,0,0,0,0,w,h);
      gl.generateMipmap(gl.TEXTURE_2D);
      gl.uniform1f(use(finish).lyricShade,shade);
      gl.uniform1f(finish.uniforms.spaceView,s.space?1:0);
      redraw();
    }
    // Reuse the last texture for track/scene dissolves. WebGL is allowed
    // to discard its drawing buffer after presentation.
    function redraw() {
      gl.useProgram(finish.p);
      gl.drawArrays(gl.TRIANGLES,0,3);
    }
    function ringScene(use,h,count) {
      use(sky);
      gl.drawArrays(gl.TRIANGLES,0,3);
      gl.enable(gl.DEPTH_TEST);
      use(field);
      gl.bindVertexArray(tile.vao);
      gl.drawArraysInstanced(gl.TRIANGLES,0,tile.count,210*146);
      const u=use(hub);
      gl.bindVertexArray(tooth.vao);
      for(const [r0,r1,d,z,n,gap,rate,material] of shells) {
        gl.uniform4f(u.sector,r0,r1,d,z);
        gl.uniform4f(u.ring,n,gap,rate,material);
        gl.drawArraysInstanced(gl.TRIANGLES,0,tooth.count,n);
      }
      gl.bindVertexArray(null);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE,gl.ONE);
      gl.depthMask(false);
      gl.uniform1f(use(dust).density,h/1050);
      gl.drawArrays(gl.POINTS,0,2000+count*300);
      gl.depthMask(true);
      gl.disable(gl.BLEND);
    }
    return {render,release,redraw};
  } catch(err) {
    release();
    throw err;
  }
}
