'use strict';

// A travelling spectrum built from machined fins. Time runs down the bed,
// pitch runs across it. The history texture is written by the playback clock
// so the distance between crests doesn't depend on the display refresh rate.
function createPulseField(gl, program, screen, resources) {
  const dynamics = `
uniform highp sampler2D history;
uniform vec4 stage; // open space, bass pressure, travelling phase, history head
float trace(float freq, float age) {
  float y = fract(stage.w-clamp(age,0.,1.)*.96);
  return textureLod(history,vec2(.008+.984*sat(freq),y),0.).r;
}
float ridge(float x,float spread){return exp(-sq(x/spread));}
vec3 alloy(){return mix(vec3(.72,.81,.89),steel,.36);}
vec3 flame(){return mix(mix(steel,alloy(),.46),fire,smoothstep(.08,.74,stage.x));}
`;
  const air = dynamics + `
in vec2 uv;
out vec4 frag;
void main() {
  vec2 p=(uv-vec2(frame.y,1.-frame.z))*vec2(frame.x,1.)/frame.w;
  float front=stage.x, pressure=stage.y;
  float h=p.y+.115-.071*front-p.x*(.02+.118*front);
  float dust=noise(vec2(p.x*5.,6.*p.y)+stage.z*.054)*.59+
             noise(vec2(p.x*13.-stage.z*.15,23.*p.y))*.29+
             noise(p*42.+stage.z*.1)*.12;
  float cone=ridge(p.x-.54*h,.27+.35*front);
  float horizon=ridge(h,.084+front*.118+pressure*.042);
  float shaft=ridge(p.x-.52*h,.1)*smoothstep(-.03,.31,h);
  float back=cone*horizon*(.56+.96*dust);
  float beam=pow(sat(noise(vec2(38.*p.x-h*17.,p.y*.42+stage.z*.11))),3.);
  vec3 c=vec3(.016,.023,.035)+alloy()*(.028+.09*dust)*cone;
  c+=mix(alloy(),steel,.62)*(.18+.31*front+.13*pressure)*horizon*(.32+dust);
  c+=flame()*back*(.21+.68*front+.42*pressure+.41*flow.z);
  c+=mix(hot,vec3(1.),.21)*ridge(h,.018+.024*front)*cone*(.15+.51*front+.25*pressure+.13*flow.y);
  c=1.15*(1.-exp(-c*.99));
  c+=alloy()*(.042*shaft+.12*cone*beam*horizon*(front+.6*flow.z));
  c+=hot*.32*ridge(h-.018,.003)*cone*(.62*drums.y+flow.z);
  frag=vec4(c,1.);
}`;
  const surface = dynamics + `
out vec3 world;
out vec4 material;
out vec4 strip;
out vec3 pitch;
void main(){
  int id=gl_VertexID;
  float lane=float(id/920);
  float part=float(id%4);
  float depth=float((id%920)/4);
  float x=(lane-152.)*.128;
  float z=5.+depth*.111;
  float t=stage.z;
  float front=stage.x;
  float press=stage.y;
  float grain=hash2(vec2(lane,1.7));
  float side=part>=2.?1.:-1.;
  float cap=step(.5,part)*step(part,2.5);
  float audio=sat(.075+abs(x)*.078);
  float age=sat((22.-z)*.057);
  float lo=trace(.06+.15*abs(sin(.31*x)),age);
  float note=trace(audio,age);
  float upper=trace(.44+.54*abs(sin(.14*x+.18)),age);
  float air=bin(.67+.31*grain);
  // A bass downstroke displaces the entire bed. The short negative
  // lobe behind its front is the recoil of the suspension.
  float w=0.,shock=0.;
  float distanceDown=21.-z+.042*x*x-.28*x;
  for (int i=0;i<4;i++){
    float k=waves[i].x;
    float d=distanceDown-20.*k;
    float amp=waves[i].y*exp(-1.35*k);
    w+=amp*(ridge(d,1.27)-.49*ridge(d+1.68,1.42));
    shock+=amp*ridge(d,.49);
  }
  float flex=sin(.41*x-.28*z+t*.33);
  float sweep=cos(.25*x+.32*z-.23*t);
  float drift=.6*sin(.31*t)+.32*sin(.84*t);
  float spine=19.1+.26*x+1.43*flex;
  float crest=ridge(z-spine,2.42);
  float roll=ridge(z-(12.52-.39*x+1.17*sweep),1.56);
  float arc=ridge(z-(8.2+.44*x-.84*flex),1.24);
  float lead=ridge(x+2.86-1.48*drift,3.35);
  float wing=ridge(x-4.35+2.3*drift,3.5);
  float rise=front+.23*flow.z;
  float braced=1.-.32*flow.y;
  float lift=(.42+.75*rise+.13*sound.w)*braced;
  float base=.2+.24*flex+.14*sweep+.14*grain*upper;
  float height=base+.28*lo+.29*note+.49*upper;
  height+=crest*(1.6+.97*lo+.72*note+lift*(2.81*lead+1.68*wing+.72*flex));
  height+=roll*(.72+.53*note+lift*(1.01+.69*sweep+.46*wing));
  height+=arc*(.49+.24*note+lift*(.55-.42*flex));
  height*=.69+.31*front-.26*flow.y;
  height+=w*(.83+.66*lo+.34*front)+press*crest*(.97+.34*lead);
  height+=(.14+.31*front)*air*grain+drums.y*.45*grain*upper;
  float charge=ridge(distanceDown-12.*(1.-flow.y),.64)*flow.y;
  height+=charge*.32;
  float bend=(.72*flex+.28*sweep)*(.77+.52*rise)+.22*w;
  float skew=height*(.04+.23*front*cos(x*.21-t*.38));
  // Keep the crests under the controls, even at a coincident bass hit and drop.
  float roof=eye+z*.196;
  height=min(height,roof-1.)+1.-exp(-max(0.,height-roof+1.));
  float width=.039+.012*press+.007*note;
  float drop=1.-cap;
  world=vec3(x+bend+skew+side*width,height-.93*drop,z);
  world.x+=.054*drop;
  world.xz=rot(.12-.37*front)*(world.xz-vec2(0.,16.))+vec2(0.,16.);
  gl_Position=project(world);
  material=vec4(cap,drop,grain,side);
  strip=vec4(shock,charge,crest,roll);
  pitch=vec3(upper,note,air);
}`;
  const finish = dynamics + `
in vec3 world;
in vec4 material;
in vec4 strip;
in vec3 pitch;
out vec4 frag;
void main(){
  vec3 N=normalize(cross(dFdx(world),dFdy(world)));
  vec3 view=normalize(vec3(0.,eye,0.)-world);
  if(dot(N,view)<0.) N=-N;
  vec3 R=reflect(-view,N);
  float front=stage.x;
  float grain=material.z;
  float cap=step(.999,material.x);
  float edge=cap*smoothstep(.56,1.,abs(material.w));
  float glint=pow(sat(dot(R,normalize(vec3(-.34,.64,.79)))),8.);
  float sky=pow(sat(dot(R,normalize(vec3(.34,.78,.46)))),15.);
  float key=pow(sat(dot(R,normalize(vec3(.15,.14,1.)))),13.);
  float grazing=pow(1.-sat(dot(view,N)),3.);
  float shine=pow(sat(N.y*.79+N.x*.48+.25),3.);
  float raised=smoothstep(1.,7.,world.y);
  float shineUp=shine*cap*(.22+.5*raised);
  float depth=exp(-material.y*6.);
  float space=pow(sat(1.-abs(world.x)*.062),2.);
  float spec=.43*glint+.33*sky+.79*key+.19*grazing;
  float flick=pow(grain,7.)*(pitch.z*.65+1.42*drums.z);
  vec3 anodized=mix(vec3(.09,.12,.145),alloy(),.11+.26*raised);
  vec3 keyLight=mix(alloy(),hot,front*.43);
  vec3 c=vec3(.012,.017,.026)+anodized*(.18+.48*shineUp+.15*pitch.x);
  c+=keyLight*(.19*shineUp+spec*.68+.36*edge)*(.69+.31*grain);
  c+=alloy()*flick*.45;
  c*=.14+.86*depth;
  float ribs=step(.71,grain)*(.12+.27*pitch.x)+.72*step(.967,grain);
  float heat=.08+.21*stage.y+.5*front+.3*flow.z;
  float inner=ribs*heat+strip.x*1.11+strip.y*.87;
  float reflection=pow(sat(.72*key+.21*shine+.3*glint),2.);
  vec3 ink=mix(flame(),steel,smoothstep(-4.,5.,world.x+.51*(world.z-15.)));
  c+=ink*(.058+heat*(.17+.52*reflection+.14*strip.z+.22*raised))*depth;
  c+=ink*inner*(.24+.54*depth+.41*edge);
  c+=hot*(.33+.46*grain)*(strip.x+strip.y)*depth;
  c+=mix(hot,vec3(1.),.53)*(.17*strip.x+.38*edge*heat*reflection);
  float haze=smoothstep(13.,30.,world.z);
  c+=space*haze*mix(flame(),keyLight,.33)*(.08+.29*front+.26*stage.y);
  c*=smoothstep(5.,9.,world.z);
  frag=vec4(c,1.);
}`;
  const motes=dynamics+`
uniform float density;
out vec3 color;
void main(){
  float i=float(gl_VertexID);
  float a=hash2(vec2(i,17.)),b=hash2(vec2(i,6.)),c=hash2(vec2(i,51.));
  float t=stage.z;
  float life=fract(c+t*(.028+.17*a));
  float x=(b-.5)*(19.+stage.x*12.)*(1.-.42*flow.y);
  float z=10.+16.*a;
  float lift=trace(sat(abs(x)*.082),.51*life);
  float y=2.+(4.+4.2*lift+4.*stage.x)*life;
  x+=life*.98*sin(1.12*t+i)+.47*cos(y*.86+i);
  bool eject=gl_VertexID>=1850;
  if(eject){
    float speed=hash2(vec2(float(gl_VertexID%312),18.));
    vec2 impulse=waves[(gl_VertexID-1850)/312];
    float k=impulse.x;
    x=(speed-.5)*14.;
    z=19.+.3*x-k*(6.+13.*speed);
    y=2.9+2.6*lift+k*(4.+9.*b)-13.*k*k;
    life=sat(k/(.32+.74*c));
    color=mix(fire,hot,a)*impulse.y*1.36;
  }else{
    color=mix(steel,hot,c)*(.17+stage.x*.42+drums.y*.83+drums.z*1.06);
  }
  color*=smoothstep(0.,.16,life)*(1.-smoothstep(.54,1.,life));
  gl_Position=project(vec3(x,y,z));
  gl_PointSize=clamp((1.2+2.7*c*c)*density*15./max(z,3.),1.,8.);
}`;
  const particle=`
in vec3 color;
out vec4 frag;
void main(){
  vec2 p=gl_PointCoord-.5;
  frag=vec4(color*(1.-smoothstep(0.,.52,abs(p.x)+.8*abs(p.y))),1.);
}`;
  const atmosphere=program(screen,air), bed=program(surface,finish), dust=program(motes,particle);
  const bank=gl.createTexture(), grid=gl.createBuffer();
  resources.push(()=>{gl.deleteTexture(bank);gl.deleteBuffer(grid);});
  gl.activeTexture(gl.TEXTURE1);
  gl.bindTexture(gl.TEXTURE_2D,bank);
  gl.texStorage2D(gl.TEXTURE_2D,1,gl.R8,64,64);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
  gl.activeTexture(gl.TEXTURE0);
  const count=304*229*3*6;
  const indices=new Uint32Array(count);
  for(let i=0,n=0;i<304;i++) for(let k=0;k<229;k++) for(let j=0;j<3;j++){
    const a=i*920+k*4+j;
    indices[n++]=a;indices[n++]=a+1;indices[n++]=a+4;
    indices[n++]=a+1;indices[n++]=a+4;indices[n++]=a+5;
  }
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,grid);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,indices,gl.STATIC_DRAW);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,null);
  let last, cursor, phase, distance, pressure, trackId;
  const memory=new Uint8Array(4096);
  const row=new Uint8Array(64);
  return function draw(use,h,s,time){
    const dt=time-last;
    const seek=trackId!==s.trackId || last==null || dt<0 || dt>.22;
    const tick=Math.floor(time*40);
    const opening=Math.min(1,.04+.31*s.energy+.68*s.section+.59*s.burst+.19*s.drop)*(1-.59*s.rise);
    const target=.14*s.bass+.89*s.kick+.33*s.beat;
    if(seek){
      distance=opening;
      pressure=target;
      phase=time*.58;
      cursor=tick-64;
      trackId=s.trackId;
    }else{
      distance+=(opening-distance)*(1-Math.exp(-dt*(opening>distance?5.1:1.7)));
      pressure+=(target-pressure)*(1-Math.exp(-dt*(target>pressure?56:15)));
      phase+=dt*(s.energy*.63+s.mid*.47+pressure*1.9+distance*.49);
    }
    if(cursor<tick){
      for(let k=0;k<64;k++) row[k]=Math.round(255*s.bands[k]);
      // The history pre-roll starts at a negative tick in the first
      // 1.6 s. JS remainder keeps its sign and would write before memory.
      while(cursor<tick) memory.set(row,(++cursor & 63)*64);
      gl.activeTexture(gl.TEXTURE1);
      gl.texSubImage2D(gl.TEXTURE_2D,0,0,0,64,64,gl.RED,gl.UNSIGNED_BYTE,memory);
      gl.activeTexture(gl.TEXTURE0);
    }
    last=time;
    function bind(program){
      const u=use(program);
      if(u.history) gl.uniform1i(u.history,1);
      gl.uniform4f(u.stage,distance,pressure,phase,((time*40)%64-.5)/64);
      return u;
    }
    bind(atmosphere);
    gl.drawArrays(gl.TRIANGLES,0,3);
    gl.enable(gl.DEPTH_TEST);
    bind(bed);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,grid);
    gl.drawElements(gl.TRIANGLES,count,gl.UNSIGNED_INT,0);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,null);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE,gl.ONE);
    gl.depthMask(false);
    gl.uniform1f(bind(dust).density,h/1080);
    gl.drawArrays(gl.POINTS,0,1850+s.waves.length*312);
    gl.depthMask(true);
    gl.disable(gl.BLEND);
  };
}
