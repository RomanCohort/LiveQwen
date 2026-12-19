import {Playback} from './sound.js'
import {pcm16} from './speaker.js'

export function packet(channel,floats){
  const bytes=new Uint8Array(1+floats.length*2)
  bytes[0]=channel
  bytes.set(new Uint8Array(pcm16(floats)),1)
  return bytes.buffer
}

export const virtualName=/cable|virtual|voicemeeter|transcreen|虚拟|vb-audio|blackhole/i

// An explicit, user-initiated loop test. No physical input and no server connection.
export async function testPair(output,input){
  const all=await navigator.mediaDevices.enumerateDevices()
  for(const [kind,id] of [['audiooutput',output],['audioinput',input]]){
    if(!id||id==='default'||!all.some(d=>d.kind===kind&&d.deviceId===id&&virtualName.test(d.label)))
      throw Error('未找到配对的虚拟设备。')
  }
  const ctx=new AudioContext(), player=new Audio()
  let stream
  try{
    const bus=ctx.createMediaStreamDestination()
    player.srcObject=bus.stream
    await player.setSinkId(output)
    await player.play()
    stream=await navigator.mediaDevices.getUserMedia({video:false,audio:{
      deviceId:{exact:input},noiseSuppression:false,autoGainControl:false,echoCancellation:false
    }})
    const analyzer=ctx.createAnalyser()
    analyzer.fftSize=2048
    analyzer.smoothingTimeConstant=0
    ctx.createMediaStreamSource(stream).connect(analyzer)
    const level=ctx.createGain(), tone=ctx.createOscillator()
    level.gain.value=.045
    tone.connect(level).connect(bus)
    await ctx.resume()
    const t=ctx.currentTime
    tone.frequency.setValueAtTime(640,t)
    tone.frequency.setValueAtTime(1070,t+.48)
    tone.start(t+.06)
    tone.stop(t+.90)
    const values=new Float32Array(analyzer.frequencyBinCount)
    const band=hz=>{
      const i=Math.round(hz*analyzer.fftSize/ctx.sampleRate)
      return Math.max(values[i-1],values[i],values[i+1])
    }
    let first=0, second=0
    for(let n=0;n<32;n++){
      await new Promise(resolve=>setTimeout(resolve,45))
      analyzer.getFloatFrequencyData(values)
      if(band(640)>-60&&band(640)>band(1070)+12)first++
      if(first>=2&&band(1070)>-60&&band(1070)>band(640)+12)second++
    }
    return second>=2
  }finally{
    stream?.getTracks().forEach(t=>t.stop())
    player.pause()
    player.srcObject?.getTracks().forEach(t=>t.stop())
    player.srcObject=null
    await ctx.close()
  }
}

export class ConferenceAudio {
  streams=[]
  nodes=[]
  generation=0
  live=false
  muted=false
  constructor(events){
    this.events=events
    this.player=new Playback({
      start:job=>this.events.start(job),
      played:job=>this.events.played(job),
      failure:()=>this.events.failure(),
      decodeError:()=>this.events.failure(),
      done:()=>{}
    })
  }
  async devices(){
    const stream=await navigator.mediaDevices.getUserMedia({audio:true,video:false})
    try{return await navigator.mediaDevices.enumerateDevices()}
    finally{stream.getTracks().forEach(t=>t.stop())}
  }
  async prepare(config){
    this.close()
    const gen=this.generation
    const guard=()=>{if(gen!==this.generation)throw Error('启动已取消')}
    const {source,input,output,mix}=config
    const online=source==='tab'||source==='system'
    if(online&&mix&&mix===output)throw Error('请为混音选择单独的虚拟播放设备。')
    const keep=stream=>{
      if(gen!==this.generation){stream.getTracks().forEach(t=>t.stop());guard()}
      this.streams.push(stream)
      for(const t of stream.getTracks())t.onended=()=>{
        if(this.generation===gen)this.events.lost('收音设备或共享已停止，会议已暂停。')
      }
      return stream
    }
    // The display picker must run directly in the activation event. Video never enters the graph.
    if(source==='tab'){
      const stream=keep(await navigator.mediaDevices.getDisplayMedia({
        video:true,audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false},
        systemAudio:'include',selfBrowserSurface:'exclude'
      }))
      if(!stream.getAudioTracks().length)throw Error('没有共享音频。请勾选共享音频，或改用播放设备收音。')
      for(const t of stream.getVideoTracks())t.enabled=false
      this.remote=stream
    }
    this.player.volume=config.volume
    const ctx=await this.player.unlock()
    guard()
    this.quiet=output==='none'
    if(this.quiet){
      this.player.gain.disconnect(ctx.destination)
      if(online&&mix)throw Error('仅字幕模式不发送混音。请选择播放设备或关闭混音。')
    }else if(output){
      if(!ctx.setSinkId)throw Error('当前环境无法切换播放设备。请使用系统默认。')
      await ctx.setSinkId(output)
      guard()
    }
    if(source==='text')return
    const mic=this.mic=keep(await navigator.mediaDevices.getUserMedia({video:false,audio:{
      ...(input?{deviceId:{exact:input}}:{}),channelCount:{ideal:1},echoCancellation:true,
      noiseSuppression:true,autoGainControl:true
    }}))
    this.aec=mic.getAudioTracks()[0].getSettings().echoCancellation===true
    await ctx.audioWorklet.addModule('/audio/vad.worklet.bundle.min.js')
    guard()
    const track=(stream,channel)=>{
      const node=channel===2?this.player.gain:
        ctx.createMediaStreamSource(new MediaStream(stream.getAudioTracks()))
      const processor=new AudioWorkletNode(ctx,'vad-helper-worklet',{
        numberOfInputs:1,numberOfOutputs:0,channelCount:1,channelCountMode:'explicit',
        processorOptions:{frameSamples:1024}
      })
      processor.port.onmessage=e=>{
        if(gen!==this.generation||!this.live||(!channel&&this.muted))return
        if(channel===2&&!this.player.sources.size)return
        if(e.data.data instanceof ArrayBuffer)this.events.frame(packet(channel,new Float32Array(e.data.data)))
      }
      this.nodes.push(processor)
      if(channel!==2)this.nodes.push(node)
      node.connect(processor)
      return node
    }
    const local=track(mic,0)
    if(this.remote)track(this.remote,1)
    if(!this.quiet)track(null,2)
    if(online&&mix){
      const devices=await navigator.mediaDevices.enumerateDevices()
      guard()
      const sink=devices.find(d=>d.kind==='audiooutput'&&d.deviceId===mix)
      const defaults=devices.filter(d=>d.kind==='audiooutput'&&d.deviceId==='default')
      if(!sink||!virtualName.test(sink.label)||(!output&&defaults.some(d=>d.groupId&&d.groupId===sink.groupId)))
        throw Error('请为混音选择独立的虚拟设备，不能与监听设备相同。')
      if(config.returnId&&mic.getAudioTracks()[0].getSettings().deviceId===config.returnId)
        throw Error('当前麦克风也是混音回送端。请选择实体麦克风，避免回声。')
      if(config.remoteName&&config.remoteName===sink.label)throw Error('混音输出不能作为远端收音源。')
      const bus=this.bus=ctx.createMediaStreamDestination()
      const element=this.mixer=new Audio()
      element.srcObject=bus.stream
      if(!element.setSinkId)throw Error('当前环境无法选择虚拟混音端口。')
      await element.setSinkId(mix)
      guard()
      await element.play()
      guard()
      // Always exclude remote input. Do not transmit until the server confirms live status.
      this.mixInput=local
      this.nodes.push(bus)
      this.change=async()=>{
        const available=await navigator.mediaDevices.enumerateDevices().catch(()=>[])
        if(gen===this.generation&&!available.some(d=>d.kind==='audiooutput'&&d.deviceId===mix))
          this.events.lost('混音设备已断开，会议已暂停。')
      }
      navigator.mediaDevices.addEventListener('devicechange',this.change)
    }
  }
  begin(){
    this.live=true
    if(this.bus){
      this.mixInput.connect(this.bus)
      this.player.gain.connect(this.bus)
    }
  }
  mute(on){
    this.muted=on
    this.mic?.getAudioTracks().forEach(t=>t.enabled=!on)
  }
  play(e){
    const bytes=Uint8Array.from(atob(e.audio.mp3),c=>c.charCodeAt(0))
    const data=new ArrayBuffer(8+bytes.length),header=new DataView(data)
    const segment=e.segment||1
    header.setUint32(0,e.ticket,true)
    header.setUint32(4,segment,true)
    new Uint8Array(data,8).set(bytes)
    const meta={turn:e.ticket,segment,text:e.text,pose:e.pose,rate:e.audio.rate,last:e.last!==false}
    this.player.begin(meta)
    this.player.feed(data)
    this.player.end(meta)
  }
  close(){
    this.generation++
    this.live=false
    this.muted=false
    if(this.change)navigator.mediaDevices.removeEventListener('devicechange',this.change)
    this.change=null
    for(const node of this.nodes){
      node.port?.close()
      node.disconnect()
    }
    for(const stream of this.streams)stream.getTracks().forEach(t=>{t.onended=null;t.stop()})
    if(this.mixer){
      this.mixer.pause()
      this.mixer.srcObject=null
      this.bus.stream.getTracks().forEach(t=>t.stop())
    }
    this.nodes=[]
    this.streams=[]
    this.remote=this.mic=this.bus=this.mixInput=this.mixer=null
    this.player.close()
  }
}
