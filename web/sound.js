import {MPEGDecoder} from 'mpg123-decoder'
import {MicVAD} from '@ricky0123/vad-web'

import {SpeakerGate,Monitor,pack,pcm16} from './speaker.js'
export {SpeakerGate,cosine,pcm16} from './speaker.js'

export class Playback {
  constructor(callbacks) {
    this.cb = callbacks
    this.tasks = Promise.resolve()
    this.sources = new Set()
    this.epoch = 0
    this.volume = .82
    this.decoder = new MPEGDecoder()
    this.jobs = []
    this.timeline = []
  }

  async unlock() {
    if (!this.ctx || this.ctx.state==='closed') {
      this.ctx = new AudioContext({latencyHint:'interactive'})
      this.gain = this.ctx.createGain()
      this.gain.gain.value = this.volume
      this.gain.connect(this.ctx.destination)
      this.cursor = 0
    }
    if (this.ctx.state!=='running') await this.ctx.resume()
    await this.decoder.ready
    return this.ctx
  }

  outputTime(){
    return this.ctx.getOutputTimestamp?.().contextTime || this.ctx.currentTime
  }

  // Sampling the playout timeline also accounts for output-device buffering.
  level = () => {
    if(this.paused || !this.ctx || !this.timeline.length)return 0
    const t=this.outputTime()
    while(this.timeline.length && this.timeline[0].until<=t)this.timeline.shift()
    const p=this.timeline[0]
    if(!p || p.at>t)return 0
    const center=Math.round((t-p.at)*p.rate)
    const delta=Math.ceil(p.rate*.016)
    const left=Math.max(0,center-delta),right=Math.min(p.samples.length,center+delta)
    let sum=0
    for(let i=left;i<right;i++)sum+=p.samples[i]*p.samples[i]
    return Math.sqrt(sum/Math.max(1,right-left))
  }

  // Only the playout clock is suspended. MicVAD owns its own running context.
  hold(on) {
    const ctx=this.ctx
    if(!ctx || ctx.state==='closed' || !!this.paused===on)return
    this.paused=on
    const ticket=this.epoch
    clearTimeout(this.timer)
    const action=on ? ctx.suspend() : ctx.resume()
    action.then(()=>{
      if(ticket===this.epoch && !this.paused)this.tick()
    }).catch(()=>{
      if(ticket===this.epoch && this.ctx===ctx)this.cb.failure()
    })
  }

  gainTo(duck=false) {
    if(this.gain && this.ctx.state!=='closed'){
      this.gain.gain.setTargetAtTime(this.volume*(duck ? .18 : 1),this.ctx.currentTime,.012)
    }
  }

  // All frames, resets and ends are processed in arrival order, including async WASM setup.
  enqueue(fn) {
    const ticket=this.epoch
    this.tasks=this.tasks.then(async()=>{
      if(ticket===this.epoch) await fn(()=>ticket===this.epoch)
    }).catch(()=>{
      if(ticket===this.epoch) this.cb.failure()
    })
  }

  begin(meta) {
    this.enqueue(async valid=>{
      await this.decoder.ready
      await this.decoder.reset()
      if(!valid()) return
      const job={...meta,scheduled:0,started:false,ended:false,at:Infinity,trimmed:0}
      this.current=job
      this.jobs.push(job)
    })
  }

  feed(data) {
    const header=new DataView(data)
    const segment=header.getUint32(4,true)
    this.enqueue(()=>{
      const job=this.current
      if (!job || job.turn!==header.getUint32(0,true) || job.signal?.aborted || job.segment!==segment || job.ended) return
      const d=this.decoder.decode(new Uint8Array(data,8))
      if(!d.samplesDecoded) return
      const ctx=this.ctx
      if(!ctx || ctx.state==='closed') throw Error('audio closed')
      const rate=job.rate||1
      let samples=d.channelData[0]
      // Trim only leading near-silence. Keep an onset guard and all intra-phrase pauses.
      if (!job.until && job.trimmed<d.sampleRate*.38*rate) {
        const onset=samples.findIndex(n=>Math.abs(n)>.004)
        const skip=Math.max(0,Math.min(
          Math.floor(d.sampleRate*.38*rate-job.trimmed),
          onset<0?samples.length:onset-Math.round(d.sampleRate*.028*rate)))
        job.trimmed+=skip
        samples=samples.subarray(skip)
        if (!samples.length)return
      }
      const frame=ctx.createBuffer(1,samples.length,d.sampleRate)
      frame.copyToChannel(samples,0)
      const src=ctx.createBufferSource()
      src.buffer=frame
      src.playbackRate.value=rate
      src.connect(this.gain)
      const at = Math.max(this.cursor,ctx.currentTime+(job.scheduled ? .012 : .065))
      job.at=Math.min(job.at,at)
      job.scheduled++
      job.until=this.cursor=at+frame.duration/rate
      this.timeline.push({at,until:job.until,samples,rate:d.sampleRate*rate})
      this.sources.add(src)
      src.onended=()=>{
        if(!this.sources.delete(src)) return
        src.disconnect()
        job.scheduled--
        this.tick()
      }
      src.start(at)
      this.tick()
    })
  }

  pose(event) {
    this.enqueue(()=>{
      const job=this.jobs.find(x=>x.turn===event.turn&&x.segment===event.segment)
      if(job){
        job.pose=event.pose
        if(job.started) this.cb.pose(job)
      }
    })
  }

  end(meta) {
    this.enqueue(()=>{
      const job=this.current
      if(!job || (meta.turn!==undefined&&job.turn!==meta.turn) || job.segment!==meta.segment) return
      job.ended = true
      job.incomplete = !!meta.silent
      if(!job.until) {
        job.silent = true
        job.at = this.ctx.currentTime
        job.until = job.at
        if(!meta.silent) this.cb.decodeError()
      }
      this.current=null
      this.tick()
    })
  }

  finish() {
    this.enqueue(()=>{this.finished=true;this.tick()})
  }

  tick() {
    clearTimeout(this.timer)
    if(this.paused)return
    while (this.jobs.length) {
      const job=this.jobs[0]
      const now=this.outputTime()
      if(!job.started && now>=job.at) {
        job.started=true
        this.cb.start(job)
      }
      if(job.started && job.ended && !job.scheduled && now>=job.until-.003){
        this.jobs.shift()
        this.cb.played(job)
      } else {
        const epoch=this.epoch
        this.timer=setTimeout(()=>{if(epoch===this.epoch)this.tick()},18)
        return
      }
    }
    if(this.finished){this.finished=false;this.timeline=[];this.cb.done()}
  }

  reset() {
    this.epoch++
    this.hold(false)
    clearTimeout(this.timer)
    for(const src of this.sources) {
      src.onended=null
      try{src.stop();src.disconnect()}catch{}
    }
    this.sources.clear()
    this.current=null
    this.jobs=[]
    this.timeline=[]
    this.cursor=0
    this.finished=false
    this.gainTo()
  }

  close() {
    this.reset()
    if(this.ctx && this.ctx.state!=='closed') this.ctx.close().catch(()=>{})
    this.ctx=null
    this.gain=null
  }
}

export class Capture {
  constructor(cb) {
    this.cb=cb
    this.recent=[]
    this.live=false
    this.enabled=true
    this.disposed=false
    this.captureStarted=0
    this.gate=new SpeakerGate({...cb,accept:()=>{
      if(!this.allowed()||this.live)return
      const started=this.captureStarted
      this.captureStarted=0
      this.live=true
      this.silence=this.mark=this.total=0
      this.lastMark=-20000
      this.cb.start(started)
      if(this.live && this.recent.length){
        if(cb.filter?.()!==false && this.gate.anchor){
          this.monitor=new Monitor({
            embed:cb.embed,failed:cb.failed,
            emit:(frame,p)=>this.forward(frame,p),
            cut:()=>{this.end();this.ignoring=true}
          },this.gate.anchor,this.recent)
        }
        const buffered=pack(this.recent)
        this.total=buffered.byteLength/2
        this.cb.frame(buffered)
      }
      this.recent=[]
    }})
  }

  forward(frame,isSpeech){
    if(!this.live)return
    this.cb.frame(pcm16(frame))
    this.total+=frame.length
    if(isSpeech>=.49){
      this.silence=0
      this.mark=0
    } else if(isSpeech<.35) {
      this.silence+=frame.length
      if(!this.mark && this.silence>=2560 && this.total>=6000 && this.total-this.lastMark>19200){
        this.lastMark=this.mark=this.total
        this.cb.preview(this.mark)
      }
    }
    if(this.total>=16000*43){this.end();this.ignoring=true}
  }

  async init() {
    const stream = await navigator.mediaDevices.getUserMedia({video:false,audio:{
      channelCount:{ideal:1},echoCancellation:true,noiseSuppression:true,autoGainControl:true
    }})
    if(this.disposed){stream.getTracks().forEach(t=>t.stop());return}
    this.stream=stream
    const track=stream.getAudioTracks()[0]
    this.aec=track.getSettings().echoCancellation===true
    track.onended=()=>{if(!this.disposed)this.cb.lost()}
    const vad=await MicVAD.new({
      model:'v5',startOnLoad:false,
      baseAssetPath:location.origin+'/audio/',onnxWASMBasePath:location.origin+'/audio/',
      ortConfig(ort){ort.env.wasm.numThreads=1;ort.env.wasm.proxy=false;ort.env.logLevel='error'},
      getStream:async()=>stream, pauseStream:async()=>{},resumeStream:async()=>stream,
      positiveSpeechThreshold:.65,negativeSpeechThreshold:.35,
      preSpeechPadMs:224,redemptionMs:640,minSpeechMs:288,submitUserSpeechOnPause:false,
      onFrameProcessed:({isSpeech},frame)=>{
        if(!this.allowed()){this.gate.reset();this.captureStarted=0;this.recent=[];return}
        if(this.live){
          if(this.cb.filter?.()===false){
            this.monitor?.stop()
            this.monitor=null
            this.forward(frame.slice(),isSpeech)
          }else this.monitor?.frame(frame.slice(),isSpeech)
        }else{
          if(!this.gate.frames.length && isSpeech>=.65)this.captureStarted=performance.now()
          this.recent.push(frame.slice())
          const keep=this.gate.frames.length ? 84 : 10
          if(this.recent.length>keep)this.recent.splice(0,this.recent.length-keep)
          this.gate.frame(frame,isSpeech)
        }
      },
      onVADMisfire:()=>{this.ignoring=false;this.end()},
      onSpeechEnd:()=>{this.ignoring=false;this.end()}
    })
    if (this.disposed){await vad.destroy();return}
    this.vad=vad
    await vad.start()
    if (vad.errored || !vad.listening) throw Error('VAD')
    return track.getSettings()
  }

  allowed(){return !this.disposed && !this.enrollmentBusy && this.enabled && !this.ignoring && this.cb.allow()}

  end(){
    this.monitor?.stop()
    this.monitor=null
    if(!this.live && this.gate.frames.length && !this.gate.samples && !this.gate.checked
        && this.cb.filter?.()!==false)this.cb.short?.()
    this.gate.end()
    if(this.live){this.live=false;this.captureStarted=0;this.cb.end(this.mark)}
    this.recent=[]
  }

  cancel(){
    this.monitor?.stop()
    this.monitor=null
    this.gate.reset()
    if(this.live)this.ignoring=true
    this.live=false
    this.captureStarted=0
    this.recent=[]

  }

  mute(off) {
    this.enabled=!off
    for(const t of this.stream?.getTracks()||[])t.enabled=!off
    if(off)this.cancel()
  }

  destroy() {
    this.disposed=true
    this.cancel()
    this.gate.clear()
    for(const t of this.stream?.getTracks()||[])t.stop()
    this.vad?.destroy().catch(()=>{})
  }
}
