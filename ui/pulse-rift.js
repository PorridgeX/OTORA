'use strict';

// Plasma, shattered facets and airborne particles share one angular seam at z=18.
function createPulseRift(gl,program,screen,resources) {
  const shape = `
float tri(float y,float seed){
  float i=floor(y);
  return mix(hash2(vec2(i,seed)),hash2(vec2(i+1.,seed)),fract(y))-.5;
}
float fault(float t){
  float bend=.38*t+.076*sin(6.7*t+.65)+.032*sin(16.*t+.29);
  return bend+.255*tri(t*4.3,9.)+.137*tri(9.*t,5.)+.065*tri(t*17.,1.)+
    .039*tri(43.*t,71.)+.017*tri(93.*t,37.)+.006*tri(208.*t,33.);
}
float power(){
  return (.19+.66*sound.x+.17*sound.y+.85*drums.x+.09*drums.w+1.18*flow.z)*(1.-.61*flow.y);
}
float aperture(float t){
  float profile=sat(1.-t*t);
  float thick=.58+.16*sin(9.*t+flow.x*.77)+.19*cos(5.8*t-flow.x*.92)+
    .49*tri(t*6.6,23.)+.22*tri(t*21.,45.)+.22*bin(.36*abs(t)+.04);
  return profile*(.004+max(.07,thick)*.048*power())+.0005;
}
vec3 spectrum(float t){
  float offset=t-.08*sin(flow.x*.64+t*5.);
  vec3 c=mix(fire,steel,smoothstep(-.12,.67,offset));
  return mix(c,hot,.85*(1.-smoothstep(-.89,-.36,offset)));
}
float extent(){return 3.94+.21*sound.y+.25*drums.x+.38*flow.z-.23*flow.y;}
const float centre=4.93;
`;
  const sky = shape + `
in vec2 uv;
out vec4 frag;
float fog(vec2 p){
  mat2 m=rot(.83);
  float v=.54*noise(p);
  p=m*p*2.17; v+=.265*noise(p);
  p=m*p*2.21; v+=.13*noise(p);
  return v+.065*noise(m*p*2.47);
}
void main(){
  vec2 p=(uv-vec2(frame.y,1.-frame.z))*vec2(frame.x,1.)*18./frame.w;
  p.y-=centre-eye;
  vec2 q=p/extent();
  float y=q.y;
  float t=flow.x;
  float x=q.x-fault(y);
  float span=aperture(y);
  float edge=abs(x)-span;
  float mask=1.-smoothstep(.986,1.005,abs(y));
  float force=power();
  float aa=max(.0009,1.2*fwidth(q.x));
  float fall=max(0.,abs(y)-.84);
  float smoothX=q.x-(.4*y+.07*sin(6.7*y+.65));
  float d=length(vec2(smoothX,2.*fall));
  float glow=(1.-smoothstep(.62,1.35,abs(y)))*exp(-1.8*d);
  vec3 light=spectrum(y);
  vec2 f=vec2(smoothX,y*.63);
  vec2 drift=vec2(.06*sin(t*.42),-t*.065);
  float v=fog(f*2.9+drift);
  float wisps=fog(f*6.+vec2(v*3.,v)-drift);
  float ash=smoothstep(.24,.82,.64*v+.36*wisps);
  float dust=.05+.95*ash*ash;
  vec3 col=vec3(.012,.016,.028)+mix(light,steel,smoothstep(.7,1.6,d))*glow*dust*(.45+.67*force+.11*flow.y);
  col+=mix(steel,fire,.55)*(.015+.14*dust)*exp(-abs(p.y+2.78)*1.7)*exp(-.11*abs(p.x));
  float fade=mask*(.48+.81*force+.41*flow.y);
  col+=light*fade*exp(-d*6.)*(.19+.24*wisps);
  col+=light*fade*exp(-abs(edge)*22.)*.68;
  col+=light*fade*exp(-abs(edge)*66.)*.71;
  // Fine filaments subdivide and reunite outside the white core.
  for (int i=0;i<3;i++) {
    float k=float(i);
    float side=i==1?-1.:1.;
    float u=y+.42*k;
    float split=smoothstep(.04,.56,noise(vec2(u*4.+k,t*.46+9.*k))-.1);
    float b=abs(x-side*(span+.16*split*(1.-y*y)+.036*tri(21.*u,4.+k)));
    vec3 c=mix(light,hot,k*.33);
    col+=c*mask*split*(.21*exp(-b*107.)+.86*(1.-smoothstep(0.,aa*1.19,b)))*(.56+drums.y);
  }
  float whorl=noise(vec2(x*34.+.7*sin(y*41.+t*2.),y*8.-t*2.));
  float core=1.-smoothstep(-aa,aa,edge);
  vec3 white=mix(light,vec3(1.24),.54+.46*whorl);
  col+=mask*core*(white*(.85+.66*whorl)+light*.34);
  col+=mask*vec3(1.,.99,.97)*(.8+drums.y)*exp(-abs(x)*153.);
  float yy=y+.096+.14*sin(.51*t);
  float dx=q.x-fault(y-yy);
  float streak=exp(-abs(yy)*169.-abs(dx)*3.6);
  col+=mix(fire,vec3(1.),.32)*streak*(.19+drums.y*.87+.55*flow.z);
  float impact=drums.x+.52*flow.z;
  float foot=abs(p.x+1.18+.16*sin(p.y*24.+t*8.)+.26*tri(p.y*11.,7.));
  col+=hot*impact*exp(-foot*4.)*(1.-smoothstep(-4.6,-3.5,p.y));
  col+=hot*(.2+impact)*exp(-sq((p.y+4.78)*2.)-sq((p.x+1.15)*.52));
  frag=vec4(col,1.);
}`;

  // A continuous triangulated mesh. Each passing wave lifts the crest and
  // leaves a trough, changing the surface normal and the reflected image.
  const ground = `
out vec3 pos;
out vec4 relief;
void main(){
  float x=(float(gl_VertexID%513)-256.)*.103;
  float z=float(gl_VertexID/513)*.104+4.0;
  vec2 q=vec2(x+1.23,z-18.);
  float r=length(q);
  float grain=hash2(vec2(x,z));
  float time=flow.x;
  float ridge=noise(q*.54+vec2(.12*time,0.))*.58+noise(q*1.23-.084*time)*.26+noise(q*2.6)*.16;
  float freq=bin(.05+.84*abs(sin(q.x*.095+q.y*.041)));
  float slope=smoothstep(2.,12.,abs(x))*(1.-smoothstep(18.,32.,z));
  float y=.1*grain+.37*ridge;
  y+=slope*(.05+.9*freq+pow(sat(ridge*1.25),3.)*(1.8+1.15*sound.y));
  float peak=0.,wake=0.;
  for(int i=0;i<4;i++){
    float age=waves[i].x;
    float d=r-(14.*age+.1);
    float f=waves[i].y*exp(-1.38*age);
    float crest=exp(-sq(d*1.65));
    y+=f*(.93*crest-.36*exp(-sq((d+1.)*1.44)));
    peak+=f*exp(-sq(d*4.9));
    wake+=f*crest;
  }
  float charge=flow.y*exp(-sq((r-1.2-9.*(1.-flow.y))*2.));
  pos=vec3(x,y+.36*charge,z);
  relief=vec4(peak,wake,charge,freq);
  gl_Position=project(pos);
}`;
  const stone=`
in vec3 pos;
in vec4 relief;
out vec4 frag;
void main(){
  vec3 N=normalize(cross(dFdx(pos),dFdy(pos)));
  if (N.y<0.) N=-N;
  vec2 q=pos.xz-vec2(-1.23,18.);
  vec3 V=normalize(vec3(0.,eye,0.)-pos);
  vec3 R=reflect(-V,N);
  vec3 L=normalize(vec3(0.,3.9,18.)-pos);
  float f=noise(pos.xz*vec2(2.7,7.6));
  float spec=pow(sat(dot(R,L)),11.);
  float grit=.12+.88*f*f;
  float brightness=.56+.4*sound.x+.37*drums.x+.54*flow.z;
  float stripe=exp(-abs(pos.x+.68+.82*N.x)*.96)*exp(-abs(q.y)*.058);
  vec3 light=mix(fire,hot,exp(-length(q)*.28));
  vec3 c=vec3(.014,.022,.035);
  c+=steel*(.09+.33*relief.w)*sat(dot(N,normalize(vec3(.5,.06,.23))))*grit;
  c+=light*brightness*(.24+.4*f)*exp(-length(q)*.271);
  c+=light*(.12+.45*grit)*spec*brightness;
  c+=light*stripe*brightness*(.18+.71*grit+.58*spec);
  float rim=relief.x*(.72+.43*f)+.28*relief.y;
  c+=mix(hot,fire,smoothstep(2.,9.,length(q)))*rim*(1.34+.74*f);
  c+=vec3(1.)*.47*relief.x;
  c+=steel*relief.z*(.22+.7*f);
  c+=light*exp(-sq(q.y*.68))*exp(-abs(q.x)*.21)*(.09+drums.x*.27);
  c=mix(c,vec3(.012,.018,.028)+fire*.04,smoothstep(22.,34.,pos.z));
  frag=vec4(c,1.-smoothstep(17.,25.,pos.z));
}`;
  // Dim facets occlude the plasma. A narrow rim catches the light.
  const facets = shape + `
out vec3 world;
out vec4 tint;
out vec3 bary;
void main(){
  float i=float(gl_InstanceID);
  float a=hash2(vec2(i,27.)),b=hash2(vec2(i,18.)),c=hash2(vec2(i,8.));
  float side=mod(i,2.)<1.?-1.:1.;
  float t=flow.x;
  float y=(a-.5)*1.89+.037*sin(t*.64+i);
  float travel=pow(b,2.)*(.92+.13*sound.y+flow.z*.5-flow.y*.51);
  float x=fault(y)+side*(aperture(y)+.049+travel+.016*cos(.35*t+i));
  vec3 origin=vec3(x*extent(),centre+y*extent(),18.-b*3.9+.45*sin(i+t*.4));
  int index=int[12](0,2,1,0,3,2,0,1,3,1,2,3)[gl_VertexID];
  vec3 p=vec3[4](vec3(-.4,-.8,-.4),vec3(.65,-.4,.43),vec3(-.3,1.22,.27),vec3(.27,.19,-.72))[index];
  p*=.016+.24*pow(c,5.)*(1.24-b*.89);
  p.y*=.95+.8*hash(i);
  p.yz=rot(i+t*.22)*p.yz;
  p.xy=rot(-.47+.9*sin(i*9.+t*.22))*p.xy;
  p.xz=rot(i-t*.64)*p.xz;
  world=origin+p;
  tint=vec4(spectrum(y)*(.42+.45*power())*(1.-b*.7),side);
  bary=vec3(0.);
  bary[gl_VertexID%3]=1.;
  gl_Position=project(world);
}`;
  const crystal=`
in vec3 world;
in vec4 tint;
in vec3 bary;
out vec4 frag;
void main(){
  vec3 N=normalize(cross(dFdx(world),dFdy(world)));
  float edge=min(min(bary.x,bary.y),bary.z);
  float rim=1.-smoothstep(0.,.021,edge);
  float key=sat(dot(N,normalize(vec3(-tint.w,.45,.27))));
  frag=vec4(vec3(.015,.022,.034)+tint.rgb*(.92*key*key+.46*rim),1.);
}`;
  const motes=shape+`
uniform float density;
out vec3 color;
void main(){
  bool shock=gl_VertexID>=2600;
  float i=shock?float((gl_VertexID-2600)%320):float(gl_VertexID);
  float a=hash2(vec2(i,64.)),b=hash2(vec2(i,33.)),k=hash2(vec2(i,18.));
  float life;
  vec3 p;
  if(!shock){
    life=fract(a+flow.x*(.08+.24*k));
    float y=(b-.5)*1.91;
    float side=mod(i,2.)<1.?-1.:1.;
    float x=fault(y)+side*(aperture(y)+life*(.13+2.1*k*k)*(1.+.21*flow.z-.79*flow.y));
    p=vec3(x*extent(),centre+y*extent()+life*(1.4*b-.23),17.8-sin(i)*4.*life);
    p.y+=.32*life*sin(i+flow.x*1.3);
    color=spectrum(y)*(.28+.84*drums.z+.33*sound.z+.57*drums.y)*(.25+1.1*k);
  }else{
    vec2 wave=waves[(gl_VertexID-2600)/320];
    float age=wave.x;
    life=sat(age/(.37+k*.61));
    float radius=age*(3.+10.*k);
    float angle=tau*a;
    p=vec3(-1.23+radius*cos(angle),.38+age*(3.+6.*b)-age*age*9.,18.+radius*sin(angle));
    color=mix(hot,fire,b)*wave.y*(1.44+.65*drums.y);
  }
  color*=smoothstep(0.,.14,life)*(1.-smoothstep(.46,1.,life));
  gl_Position=project(p);
  gl_PointSize=clamp(density*(1.1+2.6*pow(b,4.))*17./max(3.,p.z),1.,9.);
}`;
  const dust=`
in vec3 color;
out vec4 frag;
void main(){
  vec2 p=gl_PointCoord-.5;
  frag=vec4(color*(1.-smoothstep(.0,.5,length(p))),1.);
}`;
  const plasma=program(screen,sky), terrain=program(ground,stone);
  const shards=program(facets,crystal), sparks=program(motes,dust);
  const indices=new Uint32Array(512*288*6);
  let i=0;
  for (let y=0;y<288;y++) for (let x=0;x<512;x++) {
    const a=y*513+x;
    indices.set([a,a+1,a+513,a+513,a+1,a+514],i);
    i+=6;
  }
  const grid=gl.createBuffer();
  resources.push(()=>gl.deleteBuffer(grid));
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,grid);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,indices,gl.STATIC_DRAW);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,null);
  return function draw(use,h,count) {
    use(plasma);
    gl.drawArrays(gl.TRIANGLES,0,3);
    gl.enable(gl.DEPTH_TEST);
    use(terrain);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,grid);
    gl.drawElements(gl.TRIANGLES,indices.length,gl.UNSIGNED_INT,0);
    gl.disable(gl.BLEND);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,null);
    use(shards);
    gl.drawArraysInstanced(gl.TRIANGLES,0,12,440);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE,gl.ONE);
    gl.depthMask(false);
    gl.uniform1f(use(sparks).density,h/1050);
    gl.drawArrays(gl.POINTS,0,2600+count*320);
    gl.depthMask(true);
    gl.disable(gl.BLEND);
  };
}
