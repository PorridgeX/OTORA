'use strict';

// PULSE / 深空. No world floor or centre of rotation. The volume, fibres and
// dust all move through one pressure field, in camera space (positive Z).
function createPulseSpace(gl, program, screen, resources) {
  const space = `
uniform highp sampler3D turbulence;
uniform vec4 glide;   // transport-integrated drift, breathing, depth, impact
uniform vec4 tone;    // melodic contour, phrasing, high transient, compression
uniform vec4 lens;    // optical offset, projection scale, height in px
uniform vec3 sources[4];
uniform vec4 strikes[4]; // age, strength, location on strand, strand number
float snareSweep(vec2 p){
  float flare=0.;
  for(int i=0;i<4;i++){
    vec4 hit=strikes[i];
    if(hit.y<=0.) continue;
    float angle=.39*sin(hit.z*12.+hit.w*4.);
    vec2 q=rot(-angle)*(p-vec2(hit.z,(hit.w-1.5)*.18));
    float width=.058+.31*hit.x;
    q.y+=.052*sin(6.4*q.x+hit.z*7.);
    float along=abs(q.x)-.17-1.64*hit.x;
    float light=exp(-sq(q.y/width)-sq(along/.284));
    flare+=light*hit.y*exp(-6.6*hit.x)*(1.-smoothstep(.26,.38,hit.x));
  }
  return flare;
}
float density(vec3 p){
  return textureLod(turbulence,p/48.,0.).r;
}
vec2 sight(vec3 p){
  return p.xy*lens.z/max(.16,p.z);
}
vec4 clipPosition(vec3 p){
  return vec4((sight(p)/vec2(frame.x,1.)+lens.xy)*2.-1.,0.,1.);
}
vec3 tint(float a) {
  vec3 ink=mix(fire,steel,smoothstep(-.86,.62,sin(a)));
  return mix(ink,hot,.82*smoothstep(.35,1.,cos(a+.46)));
}
// A pressure crest followed by negative displacement. The visual recoil
// is local to a moving shell. Only illuminated fog shows the passing wave.
vec3 pressure(vec3 p,out float light){
  vec3 move=vec3(0.);
  light=0.;
  for(int i=0;i<4;i++){
    if(waves[i].y<=0.)continue;
    float age=waves[i].x;
    vec3 delta=p-sources[i];
    float r=length(delta);
    float radius=.042+age*(4.17-age*.87);
    float d=(r-radius)/(.126+.25*age);
    float f=waves[i].y*exp(-2.59*age);
    float crest=f*exp(-d*d);
    float tail=f*exp(-sq(.68*d+1.32));
    float compress=f*exp(-age*19.-sq(.92*r));
    light+=crest+.12*compress;
    move+=delta/max(.05,r)*(.31*crest-.11*tail-.27*compress);
  }
  return move;
}
`;

  const volume = space + `
in vec2 uv;
out vec4 frag;
void main(){
  vec2 ray=(uv-lens.xy)*vec2(frame.x,1.)/lens.z;
  float t=glide.x;
  float spaceDepth=glide.z;
  float breath=glide.y;
  vec3 sum=vec3(.006,.009,.018);
  float transmittance=1.;
  // Integrate in scattered light, evenly spaced at the front of the lens
  // where the passing percussion fronts need the highest depth resolution.
  for(int i=0;i<34;i++){
    float u=(float(i)+.5)/34.;
    float z=.57+u*(2.56+u*1.9);
    vec3 p=vec3(ray*z,z);
    float shock;
    p-=pressure(p,shock);
    float bend=.39*sin(p.x*1.56+.58*t+p.z*1.79)+.2*sin(p.x*2.9-.19*t-p.z);
    vec3 q=p*vec3(1.06,2.88,1.64);
    q.y+=bend+.55*q.x+.73*sin(q.z+t*.66);
    q.z+=.45*sin(.69*q.x+t*.41);
    q+=vec3(-.22*t,.096*t,-.15*t);
    float large=density(q*.67);
    q.y+=1.79*large;
    float eddy=density(q*1.83);
    q.xy+=vec2(1.,1.21)*(eddy-.5);
    float fine=density(q*4.6);
    float gas=large*.5+eddy*.27+fine*.15+.08*density(q*10.4);
    float depth=exp(-sq((z-2.2)*.71));
    float veil=smoothstep(.38,.91,gas);
    float pool=.54+.46*sin(1.32*p.x+.52*t+p.z*1.83);
    vec3 ink=tint(.86*p.x+1.6*p.z+.35*t+2.*large);
    float haze=veil*depth*(.28+.93*pool);
    float scatter=(.038+.018*breath+.037*spaceDepth+.016*glide.w);
    sum+=transmittance*haze*ink*scatter;
    sum+=transmittance*shock*depth*(.025+.45*haze)*mix(ink,hot,.33);
    transmittance*=1.-.034*veil;
  }
  // Preserve detail when several compressions light the same cloud.
  float snap=snareSweep(ray);
  sum+=mix(hot,steel,.4)*snap*(vec3(.062)+sum*.87);
  frag=vec4(sum/(1.+.48*max(sum.r,max(sum.g,sum.b))),1.);
}`;
  const haze=`
uniform sampler2D fog;
in vec2 uv;
out vec4 frag;
void main(){frag=vec4(texture(fog,uv).rgb,1.);}
`;
  // Several gauzy sheets, each divided into independently twisting
  // strands. Their convergence creates caustics without drawing outlines.
  const paths=space+`
vec3 path(float u,float v,float k,float seed){
  float t=glide.x;
  float twist=1.92*u+.61*t+2.83*k;
  float note=tone.x-.5;
  float y=.214*sin(u*1.82+.54*t+k*3.12)+.117*cos(.76*u-.27*t+2.12*k);
  y+=.074*sin(u*3.31-t*.31+k*1.74)+.098*sin(t*.34+3.6*k);
  y+=note*(.17*sin(1.73*u+k+t*.37)+.14);
  float z=2.14+.54*sin(u*1.29+k*1.71-.48*t)+.19*k;
  float offset=.16*cos(t*.4+k)+.21*(k-1.45);
  float spread=(.93+.31*glide.y+.36*glide.z-.31*tone.w);
  vec3 p=vec3(u*z,(y*spread+offset)*z,z);
  p.xy=rot(.23+.32*sin(k*1.63+t*.18))*p.xy;
  float width=(.24+.11*cos(u*3.+.6*t)+.19*tone.y)*spread;
  float curl=twist+.74*v+.4*sin(t*.31+v*1.74+u*2.1)+.26*seed;
  p+=vec3(.25*cos(curl),sin(curl),cos(curl))*width*v;
  p.y+=.057*seed*sin(u*5.63+1.7*t+seed*1.7);
  return p;
}`;
  const threads=paths+`
out vec3 radiance;
out float edge;
void main(){
  int strand=gl_InstanceID%116;
  float k=float(gl_InstanceID/116);
  float index=float(gl_InstanceID);
  float u=(float(gl_VertexID/2)/448.-.5)*3.8;
  float seed=hash2(vec2(index,8.));
  float v=(float(strand)+seed)/58.-1.;
  edge=2.*float(gl_VertexID%2)-1.;
  float t=glide.x;
  vec3 p=path(u,v,k,seed);
  float snap=0.;
  for(int i=0;i<4;i++){
    vec4 hit=strikes[i];
    if(hit.y>0. && hit.w==k){
      float delta=abs(u-hit.z);
      float span=.22+.69*(1.-exp(-hit.x*12.));
      snap+=hit.y*exp(-hit.x*6.6-sq(delta/span))*(1.-smoothstep(.24,.38,hit.x));
    }
  }
  p.y+=snap*(seed-.5)*.23;
  float energy;
  p+=pressure(p,energy);
  vec2 direction=normalize(sight(path(u+.003,v,k,seed))-sight(path(u-.003,v,k,seed)));
  vec2 normal=vec2(-direction.y,direction.x);
  float wispy=hash2(vec2(index,13.));
  float filament=step(.86,wispy);
  float width=mix(.005+.012*seed,.00062+.00057*seed,filament);
  width=max(width,.93/lens.w);
  p.xy+=normal*(width*edge*p.z/lens.z);
  gl_Position=clipPosition(p);
  float flowLight=sq(.5+.5*sin(u*3.1-.78*t+2.37*k+v*.83));
  float fade=1.-smoothstep(.05,1.,abs(v));
  float size=.32+.79*flowLight+.19*sin(6.*u+v*3.+k+t*.54);
  float depth=exp(-.67*abs(p.z-1.97));
  float alpha=(.17+.105*tone.y+.052*glide.y+.155*glide.z+.24*glide.w)*fade;
  float broken=smoothstep(.13,.65,density(p*2.36+vec3(.18*t,0.,index)));
  alpha*=depth*max(.06,size)*(.24+.76*broken)*(.25+wispy);
  vec3 hue=tint(k*2.09+u*1.76+.47*t+v*.89);
  hue=mix(hue,vec3(.94,.97,1.),.12*flowLight+.41*energy);
  radiance=hue*alpha*(1.+3.8*energy)*mix(.155,1.7,filament);
  radiance+=mix(steel,vec3(1.),.65)*snap*fade*(.078+1.19*filament);
}`;
  const fibre=`
in vec3 radiance;
in float edge;
out vec4 frag;
void main(){
  frag=vec4(radiance*sq(sat(1.-abs(edge))),1.);
}`;
  const dust=paths+`
out vec3 radiance;
out float focus;
void main(){
  float i=float(gl_VertexID);
  float a=hash2(vec2(i,36.)), b=hash2(vec2(i,11.)), c=hash2(vec2(i,5.));
  float d=hash2(vec2(i,86.)), e=hash2(vec2(i,82.));
  float t=glide.x;
  float drift=fract(c-t*(.012+.016*a));
  float z=.26+4.5*drift;
  float x=(a-.5)*5.4+.21*sin(.46*t+i);
  float y=(b-.5)*3.6+.16*cos(.71*t+x+i);
  vec3 p=vec3(x,y,z);
  float opacity=smoothstep(.015,.19,drift)*(1.-smoothstep(.77,.999,drift));
  vec3 hue=tint(x+z*.89+t*.17+1.28*e);
  if(i<17400.){
    float k=mod(i,4.);
    float u=3.*fract(a+.032*t*(.5+e)) - 1.5;
    p=path(u,2.4*b-1.2,k,e);
    p+=vec3(c-.5,d-.5,e-.5)*(.43+.33*glide.z);
    hue=tint(k*2.09+u*1.76+.47*t+1.78*b-.89);
    opacity=.76*(1.-smoothstep(1.,1.48,abs(u)));
  }
  float shock;
  p+=pressure(p,shock);
  float depth=p.z;
  float defocus=smoothstep(.24,.93,1.14-depth);
  focus=1.-defocus;
  float r=.7+2.3*pow(d,6.)+.48*glide.z;
  gl_PointSize=clamp(lens.w/940.*r*(1.68/depth+11.*defocus),1.,42.);
  gl_Position=clipPosition(p);
  float twinkle=sq(.5+.5*sin(i*156.+flow.x*(1.34+7.2*e)));
  float flicker=step(.82,e)*pow(.5+.5*cos(i*3.52+flow.x*31.),5.)*tone.z;
  float shine=(.09+.24*glide.y+.25*glide.z)*(.23+1.91*twinkle)+1.47*shock+2.24*flicker;
  float sweep=snareSweep(p.xy/depth);
  shine+=sweep*(.5+1.7*twinkle);
  radiance=mix(hue,vec3(1.),.15+.36*twinkle)*shine*opacity*(.3+.96*d)*(1.-.91*defocus);
}`;
  // Snare wires spray sideways from a short section of a flowing ribbon.
  // Initial velocity is high, drag immediately takes over. Successive hits
  // retain their own positions, even through a roll or a coincident kick.
  const spray=paths+`
out vec3 radiance;
out float focus;
void main(){
  vec4 hit=strikes[gl_VertexID/2400];
  float i=float(gl_VertexID%2400);
  float a=hash2(vec2(i,12.)),b=hash2(vec2(i,11.)),c=hash2(vec2(i,29.));
  float t=hit.x;
  float angle=.39*sin(hit.z*12.+hit.w*4.);
  float signX=step(.5,a)*2.-1.;
  float span=1.-exp(-t*10.);
  vec3 p=path(hit.z+.46*(b-.5),1.2*(c-.5),hit.w,b);
  p.xy+=rot(angle)*vec2(signX*span*(.18+2.48*abs(a-.5)),(c-.5)*(.082+.61*span));
  p.z+=span*(b-.5)*.82;
  float shock;
  p+=pressure(p,shock);
  gl_Position=clipPosition(p);
  float bright=pow(b,4.);
  gl_PointSize=clamp(lens.w/900.*(1.56+3.26*bright)*2.18/p.z,1.,8.);
  focus=1.;
  float energy=hit.y*exp(-t*5.9)*(1.-smoothstep(.25,.38,t));
  radiance=mix(steel,vec3(1.),.19+.72*bright)*energy*(.28+1.1*bright+.6*shock);
}`;
  const mote=`
in vec3 radiance;
in float focus;
out vec4 frag;
void main(){
  float r=length(gl_PointCoord-.5)*2.;
  float a=mix(1.-smoothstep(.23,1.,r),exp(-sq(1.49*r)),focus);
  frag=vec4(a*radiance,1.);
}`;

  const fog=program(screen,volume), back=program(screen,haze);
  const fibres=program(threads,fibre), particles=program(dust,mote), snare=program(spray,mote);
  // Repeatable 3D noise volume; no downloaded textures or frame noise.
  const random=new Uint8Array(48**3);
  let seed=896647;
  for(let i=0;i<random.length;i++){
    seed=(Math.imul(seed,1664525)+1013904223)>>>0;
    random[i]=seed>>>24;
  }
  const noise=gl.createTexture(), cloud=gl.createTexture(), fb=gl.createFramebuffer();
  resources.push(()=>{gl.deleteTexture(noise);gl.deleteTexture(cloud);gl.deleteFramebuffer(fb);});
  gl.activeTexture(gl.TEXTURE2);
  gl.bindTexture(gl.TEXTURE_3D,noise);
  gl.texImage3D(gl.TEXTURE_3D,0,gl.R8,48,48,48,0,gl.RED,gl.UNSIGNED_BYTE,random);
  gl.texParameteri(gl.TEXTURE_3D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
  gl.activeTexture(gl.TEXTURE3);
  gl.bindTexture(gl.TEXTURE_2D,cloud);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
  gl.activeTexture(gl.TEXTURE0);
  let width,height,last,trackId,phase,breath,depth,impact,compression,air,melody,line;
  const origins=new Float32Array(12), strokes=new Float32Array(16);
  const locations=new WeakMap();
  return function draw(use,w,h,s,time,shade){
    const dt=time-last;
    const reset=trackId!==s.trackId || last==null || dt<0 || dt>.26;
    const approach=(v,to,rate)=>reset?to:v+(to-v)*(1-Math.exp(-dt*rate));
    const transient=Math.max(s.kick,.44*s.snare);
    const build=Math.max(s.rise,s.build*.55);
    const target=Math.min(1,.1+.81*s.section+.64*s.burst+.21*s.drop);
    const strike=Math.max(transient,.97*s.burst,.9*s.drop);
    breath=approach(breath,s.bass,1.65);
    depth=approach(depth,target,target>depth?5:1.3);
    impact=approach(impact,strike,strike>impact?89:9);
    compression=approach(compression,Math.max(.62*build,s.anticipation,.69*s.kick),22);
    air=approach(air,s.hat,s.hat>air?65:16);
    melody=approach(melody,s.melody,.81);
    line=approach(line,s.singing,1.57);
    const velocity=(.079+.13*breath+.49*depth+.22*impact+.62*s.burst)*(1.-.66*build);
    phase=reset?time*.26:phase+dt*velocity;
    last=time;
    trackId=s.trackId;
    for(let i=0;i<s.waves.length;i++){
      const wave=s.waves[i];
      if(!locations.has(wave)){
        const at=time-wave.age;
        locations.set(wave,[.73*Math.sin(4.32*at),.39*Math.sin(2.78*at),2.04+.54*Math.cos(2.31*at)]);
      }
      origins.set(locations.get(wave),3*i);
    }
    strokes.fill(0);
    s.snares.forEach((hit,i)=>{
      if(!locations.has(hit)){
        const at=time-hit.age;
        locations.set(hit,[.32*Math.sin(3.61*at),Math.cos(2.15*at)>0?1:2]);
      }
      const [x,k]=locations.get(hit);
      strokes[4*i]=hit.age;
      strokes[4*i+1]=hit.strength;
      strokes[4*i+2]=x;
      strokes[4*i+3]=k;
    });
    function bind(shader){
      const u=use(shader);
      if(u.turbulence) gl.uniform1i(u.turbulence,2);
      if(u.sources) gl.uniform3fv(u.sources,origins);
      if(u.strikes) gl.uniform4fv(u.strikes,strokes);
      if(u.glide) gl.uniform4f(u.glide,phase,breath,depth,impact);
      if(u.tone) gl.uniform4f(u.tone,melody,line,air,compression);
      const scale=.91+.087*breath-.119*depth-.028*compression;
      gl.uniform4f(u.lens,w<h?.5:.5-.121*shade,w<h?.5+.14*shade:.5,scale,h);
    }
    // Keep the soft volume separate from the native-resolution dust.
    const scale=Math.min(.5,640/h);
    const fw=Math.max(1,Math.round(w*scale)),fh=Math.max(1,Math.round(h*scale));
    gl.bindFramebuffer(gl.FRAMEBUFFER,fb);
    if(width!==fw || height!==fh){
      gl.activeTexture(gl.TEXTURE3);
      gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA8,fw,fh,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
      gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,cloud,0);
      gl.activeTexture(gl.TEXTURE0);
      width=fw;height=fh;
    }
    gl.viewport(0,0,fw,fh);
    bind(fog);
    gl.drawArrays(gl.TRIANGLES,0,3);
    gl.bindFramebuffer(gl.FRAMEBUFFER,null);
    gl.viewport(0,0,w,h);
    gl.uniform1i(use(back).fog,3);
    gl.drawArrays(gl.TRIANGLES,0,3);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE,gl.ONE);
    bind(fibres);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP,0,898,464);
    bind(particles);
    gl.drawArrays(gl.POINTS,0,57344);
    if(s.snares.length){
      bind(snare);
      gl.drawArrays(gl.POINTS,0,s.snares.length*2400);
    }
    gl.disable(gl.BLEND);
  };
}
