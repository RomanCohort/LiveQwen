import {contours} from './visual.js'
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x))
const mix = (a,b,k) => a+(b-a)*k

export class Avatar {
  state = 'idle'
  pose = 'calm'
  gaze = [0,0]
  pointerAt = -Infinity
  level = 0
  smile = .15
  tilt = 0
  blush = 0
  eyes = [0,0]
  nextBlink = 2.5
  blinkStart = -10
  last = 0
  zoom = 1
  nodAt = -5
  touchUntil = 0
  action = ''
  actionAt = -10
  pixelRatio = 1

  models = new Map()

  async load(kind) {
    const load = path => window.PIXI.live2d.Live2DModel.from('/assets/'+path+'.model3.json',{
      autoInteract:false, autoUpdate:false
    })
    const gl=this.app.renderer.gl
    const model = kind==='qwen' ? await load('qwen/catgirl')
      : gl.getParameter(gl.MAX_TEXTURE_SIZE)>=8192
        ? await load('maid/maid.hd').catch(()=>load('maid/maid')) : await load('maid/maid')
    model.autoUpdate=false
    model.anchor.set(.5,0)
    const core=model.internalModel.coreModel, raw=core._model.parameters
    const params=new Map(Array.from(raw.ids,(id,i)=>[id,[i,raw.minimumValues[i],raw.maximumValues[i]]]))
    model.internalModel.on('beforeModelUpdate',()=>this.apply())
    return {model,core,params,nativeHeight:model.height,kind}
  }

  async select(id,canvas) {
    if(!this.app)this.init(canvas)
    const kind=this.requested=id==='qwen'?'qwen':'maid'
    this.app.stage.filters=id==='changzheng'?[this.outline]:null
    if(this.model)this.model.visible=this.kind===kind
    if(this.kind===kind)return
    if(!this.models.has(kind))this.models.set(kind,this.load(kind))
    let rig
    try {
      rig=await this.models.get(kind)
    } catch(error) {
      this.models.delete(kind)
      if(this.requested===kind)throw error
      return
    }
    if(this.requested!==kind||this.kind===kind)return
    if(this.model)this.app.stage.removeChild(this.model)
    Object.assign(this,rig)
    this.model.visible=true
    this.app.stage.addChild(this.model)
    this.size()
  }

  init(canvas) {
    const PIXI = window.PIXI
    if (!PIXI?.live2d) throw Error('Live2D unavailable')
    this.pixelRatio = Math.min(devicePixelRatio || 1,2)
    this.app = new PIXI.Application({
      view:canvas, transparent:true, backgroundAlpha:0, autoDensity:true,
      resolution:this.pixelRatio, antialias:true, autoStart:false,
      powerPreference:'low-power', preserveDrawingBuffer:false
    })
    const outline=this.outline=contours(this.app,PIXI)
    this.size = () => {
      const model=this.model
      if(!model)return
      const w = canvas.parentElement.clientWidth, h = canvas.parentElement.clientHeight
      if (w<1 || h<1) return
      this.app.renderer.resolution = Math.min(this.pixelRatio, Math.sqrt(8294400/(w*h)))
      this.app.renderer.resize(w,h)
      outline.resolution=this.app.renderer.resolution
      // The supplied Qwen atlas packs her face into a smaller area than the maid's
      // HD sheets. Keep her closer to the sheet's native scale so the extra zoom
      // does not turn fine lashes, hair and embroidery soft.
      const base = Math.min(this.kind==='qwen'?2.02:2.48,w/h*2.5+.77)
      const factor = this.zoom<=.65 ? mix(.70,base*.65,(this.zoom-.30)/.35) : base*this.zoom
      model.scale.set(h*factor/this.nativeHeight)
      model.x = w/2
      model.y = this.kind==='qwen' ? h*(w/h<.82?.115:.043)
        : h*((w/h<.68?.115:.076) - factor*.035)
    }
    this.size()
    new ResizeObserver(this.size).observe(canvas.parentElement)
    window.addEventListener('pointermove', ev=>{
      const r=canvas.getBoundingClientRect()
      this.gaze=[clamp((ev.clientX-r.left-r.width*.5)/(r.width*.42),-1,1),
                 clamp((r.top+r.height*.39-ev.clientY)/(r.height*.38),-1,1)]
      this.pointerAt=performance.now()/1000
    },{passive:true})
    canvas.addEventListener('click', () => {
      this.nodAt=performance.now()/1000
      this.touchUntil=this.nodAt+1.8
    })
    this.loop(performance.now())
  }

  loop = stamp => {
    requestAnimationFrame(this.loop)
    const dt = stamp-this.last
    if (dt < 31 || document.hidden) return
    this.last = stamp
    this.time = stamp/1000
    this.dt = Math.min(65,dt)/1000
    if(this.model?.visible)this.model.update(this.dt*1000)
    this.app.renderer.render(this.app.stage)
  }

  set(id, value) {
    const p = this.params.get(id)
    if(p && Number.isFinite(value)) this.core.setParameterValueByIndex(p[0], clamp(value,p[1],p[2]))
  }

  react(pose) {
    this.pose = pose
    if (pose==='nod' || pose==='happy') this.nodAt=performance.now()/1000
  }

  gesture(text) {
    if(/不要|不想|别|不用|停止|取消/.test(text))return
    const special=this.requested==='qwen' ? [
      [/挥.{0,3}手|招.{0,2}手/,'wave'],[/[摇扇展开拿].{0,3}扇/,'fan'],[/问号/,'question']
    ] : [
      [/比(一?个|一下)?(耶|夜|叶|也|[vV耶✌])|剪刀手/,'peace'],
      [/喝.{0,4}奶茶|拿.{0,4}奶茶/,'tea'],[/爱心眼|桃心眼/,'love']
    ]
    for(const [test,name] of [...special,[/星星眼|星光眼/,'star'],
      [/点(个|一?点|一下)?头/,'nod'],[/摇(个|一?摇|一下)?头/,'shake']]){
      if(test.test(text)){this.perform(name);return}
    }
  }

  perform(action) {
    const t=performance.now()/1000
    this.action=action
    this.actionAt=t
    if(this.kind==='qwen'&&this.model.visible&&(action==='wave'||action==='fan')){
      this.model.motion(action==='wave'?'greeting_wave':'fan_open_sway',0,3).catch(this.onError)
    }
    if(action==='nod') this.nodAt=t
    if(['peace','star','love'].includes(action)) this.touchUntil=t+2.25
  }

  reset() {
    if(this.kind==='qwen')this.model.internalModel.motionManager.stopAllMotions()
    this.action=''
    this.touchUntil=0
    this.nodAt=-10
    this.pose='calm'
    this.level=0
  }

  apply() {
    const t=this.time, dt=this.dt, k=1-Math.exp(-dt*5)
    const speaking=this.state==='speaking', listening=this.state==='hearing', thinking=this.state==='thinking'
    const touched=t<this.touchUntil
    const age = t-this.actionAt
    const strength=clamp(Math.min(age/.18,(2.65-age)/.28),0,1)
    if(this.kind==='qwen'){
      // Both clips end with the prop or raised arm still visible.
      if(this.action!=='wave'||age>=3.5){
        this.set('ParamPoseWaveL',0)
        this.set('ParamHideArmL',0)
      }
      if(this.action!=='fan'||age>=4)this.set('ParamPoseFanR',0)
      this.set('ParamExpStar',this.action==='star'?strength:0)
      this.set('ParamExpQuestion',this.action==='question'?strength:0)
    }else{
      for(const [name,id] of [['peace','Param108'],['tea','Param75'],['star','Param168'],['love','Param142']]){
        this.set(id,this.action===name?strength:0)
      }
    }
    const shake=this.action==='shake' && age<1.2 ? 15*Math.sin(age*10.47)*Math.sin(age*2.618) : 0
    const look=t-this.pointerAt<2.2
    const pose = touched ? 'happy' : speaking ? this.pose : 'calm'
    const happy=pose==='happy', shy=pose==='shy', sad=pose==='sad', curious=pose==='curious'
    if(t>=this.nextBlink) {
      this.blinkStart=t
      this.nextBlink=t+2.4+Math.random()*4.4
    }
    const blink=clamp((t-this.blinkStart)/.19,0,1)
    const open=1-Math.sin(blink*Math.PI)**1.35
    const x=thinking ? .38 : look ? this.gaze[0]*.5 : Math.sin(t*.63)*.085
    const y=thinking ? .26 : look ? this.gaze[1]*.45 : Math.sin(t*.92)*.045
    this.eyes=[mix(this.eyes[0],x,k*1.55),mix(this.eyes[1],y,k*1.55)]
    this.smile = mix(this.smile, happy?.86:shy?.45:sad?-.43:thinking?.03:.22,k)
    this.blush = mix(this.blush,shy?.84:happy?.42:0,k)
    this.tilt = mix(this.tilt,thinking?-7:listening?4:curious?6:shy?-4:0,k)
    const since = clamp((t-this.nodAt)/.75,0,1)
    const nod = -7*Math.sin(since*Math.PI)**2
    const breath = Math.sin(t*1.8)
    const angX = this.eyes[0]*15+Math.sin(t*.72)*2+shake
    const angY = this.eyes[1]*12+nod+breath*1.1+(listening?2:0)
    this.set('ParamBreath',.5+.46*breath)
    this.set('ParamAngleX',angX)
    this.set('ParamAngleY',angY)
    this.set('ParamAngleX3',angX*.82)
    this.set('ParamAngleY2',angY*.86)
    this.set('ParamAngleZ',this.tilt+Math.sin(t*.86)*1.6)
    this.set('ParamBodyAngleX',angX*.26)
    this.set('ParamBodyAngleY',angY*.21)
    this.set('ParamBodyAngleZ',this.tilt*.26+breath*.7)
    this.set('ParamEyeBallX',this.eyes[0])
    this.set('ParamEyeBallY',this.eyes[1])
    for(const side of ['L','R']){
      this.set('ParamEye'+side+'Open',open*(happy?.87:sad?.84:1))
      this.set('ParamEye'+side+'Smile',Math.max(0,this.smile)*.8)
      this.set('ParamBrow'+side+'Y',curious?.25:sad?-.23:this.smile*.12)
    }
    this.set(this.kind==='qwen'?'ParamCheek':'Param141',this.blush)
    this.set('ParamMouthForm',this.smile)
    const rms=speaking ? this.readLevel?.()||0 : 0
    const target = clamp((rms-.008)*6.7,0,1)
    this.level = speaking ? mix(this.level,target,target>this.level?.86:.57) : 0
    this.set('ParamMouthOpenY',this.level)
  }
}
