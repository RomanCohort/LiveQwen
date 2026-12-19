// 32 ms frames at 16 kHz. The enrollment reference never learns from bystanders.
export const cosine=(a,b)=>a.reduce((s,x,i)=>s+x*b[i],0)
export function center(samples){
  const v=samples[0].map((_,i)=>samples.reduce((sum,x)=>sum+x[i],0))
  const norm=Math.hypot(...v)
  if(!Number.isFinite(norm)||norm<.001)throw Error('invalid voiceprint')
  return v.map(x=>x/norm)
}
export function pcm16(frame) {
  const bytes = new Int16Array(frame.length)
  for (let i=0;i<frame.length;i++) bytes[i] = Math.max(-32768, Math.min(32767, Math.round(frame[i]*32768)))
  return bytes.buffer
}
export function pack(frames){
  const samples=new Float32Array(512*frames.length)
  frames.forEach((frame,i)=>samples.set(frame,512*i))
  return pcm16(samples)
}
function valid(v){
  return Array.isArray(v)&&v.length===256&&v.every(Number.isFinite)&&Math.abs(Math.hypot(...v)-1)<.002
}

export class SpeakerGate {
  constructor(cb){
    this.cb=cb
    this.coolUntil=0
    this.anchor=cb.profile||null
    this.reset()
  }
  reset(){
    this.request?.abort()
    this.request=null
    this.release()
    this.sample=null
    this.frames=[]
    this.high=this.quiet=this.checked=this.lastVoice=0
    this.blocked=this.checking=this.classifying=false
    this.intent=null
    this.origin=0
    this.rejectedScore=false
    this.lastScore=0
    this.lastMinimum=0
  }
  release(){
    clearTimeout(this.timeout)
    if(this.held)this.cb.hold(false,this.origin)
    this.held=false
  }
  reject(){
    this.blocked=true
    this.request?.abort()
    this.release()
  }
  clear(){
    this.reset()
    this.anchor=null
    this.samples=null
    this.coolUntil=0
    this.cb.locked?.(false)
  }
  enroll(on){
    this.reset()
    this.samples=on?[]:null
    this.coolUntil=0
  }
  end(){
    // Wait for a real phrase boundary before moving to the next prompt or
    // opening the call. Never forward the end of an enrollment phrase.
    const sample=this.sample, hadAudio=this.frames.length>0
    const rejected=this.rejectedScore && !this.samples && this.anchor && this.origin===0
      && this.cb.filter?.()!==false
    const score=this.lastScore, minimum=this.lastMinimum
    this.reset()
    if(rejected)return this.cb.rejected?.(score,minimum)
    if(!this.samples||!hadAudio)return
    if(!sample)return this.cb.progress(this.samples.length,'语音太短或不清晰，请再说一句。')
    if(this.samples.some(s=>cosine(s,sample)<.38)){
      return this.cb.progress(this.samples.length,'与前面的声音差异较大，请独自重说这一句。')
    }
    this.samples.push(sample)
    this.cb.progress(this.samples.length)
    if(this.samples.length===3){
      this.anchor=center(this.samples)
      this.samples=null
      this.cb.register(this.anchor)
    }
  }
  frame(frame,prob){
    if(this.blocked)return
    if(!this.frames.length){
      if(prob<.65)return
      this.origin=this.cb.turn()
      if(this.origin && (this.samples || performance.now()<this.coolUntil ||
          (!this.anchor && this.cb.filter?.()!==false) || !this.cb.bargeSafe())){this.reject();return}
      this.request=new AbortController()
    }
    this.frames.push(frame.slice())
    if(prob>=.78)this.high++
    if(prob>=.49){this.quiet=0;this.lastVoice=this.frames.length}
    else this.quiet++
    const n=this.frames.length
    if(n>78){this.reject();return}
    if(this.samples){
      if(!this.checking && n>=60 && this.high>=40)this.verify()
      return
    }
    if(this.cb.filter?.()===false){
      // Free mode keeps VAD, AEC, duration and interruption rules but skips
      // speaker embedding, including when no voiceprint was ever enrolled.
      if(this.origin){
        if(!this.held && n>=16 && this.high>=8){
          this.held=true
          this.cb.hold(true,this.origin)
          this.timeout=setTimeout(()=>this.reject(),1250)
          this.decide()
        }
      }else if(n>=16 && this.high>=12)this.accept()
      return
    }
    if(this.origin){
      // Probe a complete short phrase only. Never mistake a truncated prefix for a command.
      if(!this.checking && !this.held && n>=16 && this.high>=8 &&
          (!this.checked || n-this.checked>=6) && n<=44)this.verify()
      this.decide()
    }else if(!this.checking &&
        ((this.anchor && n>=16 && this.high>=12) || (!this.anchor && n>=28 && this.high>=18)) &&
        (!this.checked||n-this.checked>=10) && n<=56)this.verify()
  }
  current(req){
    return req && req===this.request && !req.signal.aborted && !this.blocked &&
      this.cb.allow() && this.origin===this.cb.turn() && (!this.origin||this.cb.bargeSafe())
  }
  accept(){
    if(!this.current(this.request))return this.reject()
    if(this.origin)this.coolUntil=performance.now()+1600
    this.reject()
    this.cb.accept()
  }
  decide(){
    if(!this.held || this.blocked)return
    if(!this.current(this.request))return this.reject()
    if(this.quiet>=4 && !this.classifying && this.intent===null){
      this.classify()
      return
    }
    if(this.classifying)return
    if(this.intent==='stop')return this.accept()
    if(this.intent==='ack' && this.quiet>=4)return this.reject()
    if(this.high>=27 && this.lastVoice>=30)return this.accept()
    if(this.quiet>=9 && this.intent!==null)return this.reject()
  }
  async classify(){
    const req=this.request
    this.classifying=true
    const until=this.lastVoice
    let label
    try{label=await this.cb.intent(pack(this.frames.slice(0,62)),req.signal)}
    catch{label='unavailable'}
    if(!this.current(req))return
    this.classifying=false
    if(label==='unavailable')this.cb.unavailable?.()
    this.intent=this.lastVoice===until?label:null
    this.decide()
  }
  async verify(){
    const req=this.request
    this.checking=true
    this.checked=this.frames.length
    const data=pack(this.frames.slice(-62))
    try{
      const vec=await this.cb.embed(data,req.signal)
      if(!this.current(req))return
      this.checking=false
      if(!valid(vec))throw Error()
      if(this.samples){
        this.sample=vec
        return this.reject()
      }
      const score=this.anchor?cosine(vec,this.anchor):1
      const intent=!!this.origin
      const minimum = intent ? (this.checked<22 ? .48 : .40)
        : (this.anchor ? (this.checked<24 ? .24 : .30) : .34)
      if(score<minimum){
        this.rejectedScore=true
        this.lastScore=score
        this.lastMinimum=minimum
        return
      }
      this.rejectedScore=false
      if(!this.anchor){this.anchor=vec;this.cb.locked(true)}
      if(!intent)return this.accept()
      this.held=true
      this.cb.hold(true,this.origin)
      this.timeout=setTimeout(()=>this.reject(),1250)
      this.decide()
    }catch{
      if(!req.signal.aborted){this.reject();this.cb.failed()}
    }
  }
}

// Verify the current speaker repeatedly. Keep only a bounded, uncommitted tail.
// A mismatch stops forwarding new audio before ending the accepted phrase.
export class Monitor {
  constructor(cb,anchor,frames){
    this.cb=cb
    this.anchor=anchor
    this.window=frames.slice(-26)
    this.tail=[]
    this.req=new AbortController()
    this.busy=false
    this.misses=0
    this.voiced=this.quiet=0
  }
  stop(){
    this.req.abort()
    this.tail=[]
  }
  frame(frame,prob){
    if(this.req.signal.aborted)return
    this.window.push(frame)
    if(this.window.length>26)this.window.shift()
    this.tail.push([frame,prob])
    if(prob>=.49){this.voiced++;this.quiet=0}
    else this.quiet++
    if(this.tail.length>=32)return this.cb.cut()
    if(this.busy)return
    if(this.voiced>=9 || (this.misses && this.quiet>=6 && this.tail.length>=19))this.check()
    else if(!this.voiced && !this.misses && this.quiet>=5)this.flush(this.tail.length)
    else if(this.voiced && this.quiet>=4 && !this.misses)this.check()
  }
  flush(n){
    for(const pair of this.tail.splice(0,n)){
      if(this.req.signal.aborted)return
      this.cb.emit(...pair)
    }
  }
  async check(){
    const {signal}=this.req
    // A matching rolling window can still contain the first few syllables of
    // a different speaker. Keep the latest hop until the following check.
    const count=this.quiet>=4 ? this.tail.length : Math.max(0,this.tail.length-9)
    this.voiced=0
    this.busy=true
    try{
      const v=await this.cb.embed(pack(this.window),signal)
      if(signal.aborted)return
      if(!valid(v))throw Error()
      if(cosine(this.anchor,v)<.31){
        if(++this.misses>=2)return this.cb.cut()
      }else{
        this.misses=0
        this.flush(count)
      }
    }catch{
      if(!signal.aborted){this.cb.failed();this.cb.cut()}
    }finally{this.busy=false}
  }
}
