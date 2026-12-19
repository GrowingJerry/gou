import * as T from 'three'

// A procedural studio reflection keeps the glass edges legible without external HDR assets.
const vertexShader = `
  varying vec3 n, v, p;
  void main(){
    vec4 eye=modelViewMatrix*vec4(position,1.);
    n=normalMatrix*normal;
    v=-eye.xyz;
    p=position;
    gl_Position=projectionMatrix*eye;
  }`
const fragmentShader = `
  varying vec3 n,v,p;
  uniform float kind;
  uniform float heat;
  void main(){
    vec3 N=normalize(n), V=normalize(v), R=reflect(-V,N);
    float f=pow(1.-abs(dot(N,V)),2.);
    float u=R.x*.6+R.y*.35+R.z*.34+p.x*.12;
    float band=.5+.5*sin(u*12.+p.y*1.2);
    vec3 blue=mix(vec3(.07,.2,.67),vec3(.22,.65,1.),band);
    vec3 ice=mix(vec3(.54,.72,.97),vec3(.94,.995,1.),band);
    vec3 col=kind<.5?ice:kind<1.5?blue:mix(vec3(.14,.25,.48),vec3(.92,.97,1.),band);
    col=mix(col,vec3(.53,.44,1.),.24*smoothstep(.1,.8,R.x));
    col=mix(col,vec3(.98,.36,.09),heat*.67);
    col+=.32*pow(abs(sin(u*9.)),30.)+.48*pow(abs(cos(17.*u)),75.);
    col=mix(col,vec3(.99,1.,1.),f*.78);
    gl_FragColor=vec4(col,kind<.5?.52+.4*f:1.);
  }`

export function optics(canvas, onEnd, locate) {
  const renderer = new T.WebGLRenderer({ canvas, alpha:true, antialias:true })
  const scene = new T.Scene(), camera = new T.PerspectiveCamera(32,1,.1,80)
  const rig = new T.Group(), pieces = new T.Group()
  scene.add(rig)
  rig.add(pieces)
  const add = (parent, shape, material) => {
    const mesh = new T.Mesh(shape,material)
    parent.add(mesh)
    return mesh
  }
  const studio = (kind, heat = 0) => new T.ShaderMaterial({
    vertexShader, fragmentShader, uniforms:{ kind:{value:kind}, heat:{value:heat} },
    transparent:kind === 0, depthWrite:kind !== 0,
  })
  const flat = color => new T.MeshBasicMaterial({ color })
  const glass = studio(0), chrome = studio(2), core = studio(1)
  const shape = new T.Shape()
  const a = 1.28, r = .31, b = a-r
  shape.moveTo(-b,-a)
  shape.lineTo(b,-a).quadraticCurveTo(a,-a,a,-b)
  shape.lineTo(a,b).quadraticCurveTo(a,a,b,a)
  shape.lineTo(-b,a).quadraticCurveTo(-a,a,-a,b)
  shape.lineTo(-a,-b).quadraticCurveTo(-a,-a,-b,-a)
  const tile = new T.ExtrudeGeometry(shape,{ depth:.095,bevelSegments:5,bevelSize:.058,bevelThickness:.055 })
  tile.center()
  const layers = [chrome,glass,core,glass,glass].map((mat,i) => {
    const m = add(pieces,tile,mat)
    m.renderOrder = i+1
    const rim = new T.LineLoop(new T.BufferGeometry().setFromPoints(shape.getPoints(16)),new T.LineBasicMaterial({color:0xffffff}))
    rim.position.z = .102
    rim.renderOrder = i+1
    m.add(rim)
    return m
  })
  const lens = add(layers[4],new T.TorusGeometry(.63,.033,12,100),chrome)
  lens.position.z = .13
  const disk = add(layers[4],new T.CylinderGeometry(.57,.57,.045,96),core)
  disk.rotation.x = Math.PI/2
  disk.position.z = .13
  const mark = new T.CatmullRomCurve3([[-.26,0,.17],[-.07,-.19,.17],[.3,.2,.17]].map(q => new T.Vector3(...q)),false,'catmullrom',0)
  add(layers[4],new T.TubeGeometry(mark,20,.044,10),flat(0xffffff))
  const track = new T.Group()
  rig.add(track)
  const orbit = (radius, width, color) => add(track,new T.TorusGeometry(radius,width,6,180),flat(color))
  orbit(2.5,.008,0x85a5e9)
  orbit(2.53,.009,0xffffff)
  orbit(2.94,.006,0xffffff)
  const ticks = new T.InstancedMesh(new T.BoxGeometry(.008,.052,.01),flat(0x6891d7),144)
  const dummy = new T.Object3D()
  for (let i=0;i<144;i++) {
    const t=i*Math.PI/72
    dummy.position.set(2.85*Math.sin(t),2.85*Math.cos(t),0)
    dummy.rotation.z=-t
    dummy.scale.y=i%6 ? .65 : 1.8
    dummy.updateMatrix()
    ticks.setMatrixAt(i,dummy.matrix)
  }
  track.add(ticks)
  const dot = add(track,new T.SphereGeometry(.085,24,12),flat(0xff6827))
  dot.position.set(2.5,0,0)
  const pods = Array.from({length:6},(_,i) => {
    const m = add(rig,new T.IcosahedronGeometry(.18,1),studio(1,i<2 ? 1 : 0))
    const t = Math.PI*2*i/6 + .18
    m.position.set(3.7*Math.cos(t),2.06*Math.sin(t),.35*Math.cos(t))
    return m
  })
  const surface = new T.PlaneGeometry(19,8,110,54)
  const xyz = surface.attributes.position
  for (let i=0;i<xyz.count;i++) {
    const a=xyz.getX(i), b=xyz.getY(i)
    xyz.setXYZ(i,a,-2.25+.23*Math.sin(2*a+b)+.45*Math.cos(1.4*b)+.7*Math.sin(a*.56-b*.6),b-3)
  }
  const lines=[]
  for (let j=0;j<=54;j++) {
    for (let i=0;i<110;i++) lines.push(j*111+i,j*111+i+1)
  }
  surface.setIndex(lines)
  const terrain=new T.LineSegments(surface,new T.LineBasicMaterial({color:0x749ae5,transparent:true,opacity:.42}))
  scene.add(terrain)
  let raf=0, start=0, duration=0, x=0, y=0, tx=0, ty=0, zoom=0, target=0, focus=-1
  let visible=true, ended=false, released=false, indices=[]
  const run = () => {
    if (!raf && visible && !document.hidden && !released) raf=requestAnimationFrame(draw)
  }
  function draw(now) {
    raf=0
    if (!visible || released || document.hidden) return
    const phase=duration ? Math.min(1,Math.max(0,(now-start)/duration)) : 1
    const k=(1-phase)**3
    x+=(tx-x)*.15
    y+=(ty-y)*.15
    zoom+=(target-zoom)*.12
    const pod=pods[focus]?.position
    camera.position.set((pod?.x||0)*zoom*.26, .42*zoom,(10.3+3*k-zoom*1.2)*Math.max(1,1.52/camera.aspect))
    terrain.rotation.set(.06+y*.56,x+.14*k,-.05)
    rig.rotation.set(.06+y,-.1+x,-.09)
    pieces.rotation.set(-1.02+.38*k,.08,.68-k*1.9+zoom*.32)
    layers.forEach((m,i) => { m.position.z=(i-2)*(.43+.55*k+.055*zoom) })
    track.rotation.set(-1.16,.13,.3-k*3.6+zoom*.52)
    pods.forEach((m,i) => {
      m.visible=focus>=0 && indices.includes(i)
      m.scale.setScalar(i===focus ? 1.6 : .85)
      m.rotation.y=x+zoom*3
    })
    renderer.render(scene,camera)
    if (focus>=0) pods.forEach((m,i) => locate(i,m.getWorldPosition(dummy.position).project(camera)))
    if (phase===1 && !ended) { ended=true; onEnd() }
    if (phase<1 || Math.abs(x-tx)+Math.abs(y-ty)+Math.abs(target-zoom)>.001) run()
  }
  function resize() {
    const {clientWidth:w,clientHeight:h}=canvas
    if (!w || !h) return
    renderer.setPixelRatio(Math.min(devicePixelRatio,1.6))
    renderer.setSize(w,h,false)
    camera.aspect=w/h
    camera.updateProjectionMatrix()
    run()
  }
  const size=new ResizeObserver(resize)
  size.observe(canvas)
  const view=new IntersectionObserver(([entry]) => { visible=entry.isIntersecting; run() })
  view.observe(canvas)
  document.addEventListener('visibilitychange',run)
  resize()
  return {
    play(ms) { duration=ms; start=performance.now(); ended=false; run() },
    aim(a,b) { tx=a*.21; ty=b*.13; run() },
    select(index, visibleIndices) { focus=index; indices=visibleIndices; run() },
    focus(on) { target=on ? 1 : 0; run() },
    dispose() {
      released=true
      cancelAnimationFrame(raf)
      size.disconnect()
      view.disconnect()
      document.removeEventListener('visibilitychange',run)
      const resources=new Set()
      scene.traverse(obj => {
        if (obj.geometry) resources.add(obj.geometry)
        if (obj.material) resources.add(obj.material)
        if (obj.isInstancedMesh) resources.add(obj)
      })
      resources.forEach(o=>o.dispose())
      renderer.dispose()
    },
  }
}
