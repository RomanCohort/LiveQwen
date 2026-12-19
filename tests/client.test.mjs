import {test} from 'node:test'
import assert from 'node:assert/strict'
import {Avatar} from '../web/avatar.js'
import {Playback, Capture, pcm16} from '../web/sound.js'
import {createTiming} from '../web/timing.js'

function character(){
  const avatar = new Avatar(), values = {}
  avatar.params = new Map(['ParamAngleY','ParamAngleX','ParamEyeLOpen','ParamEyeROpen',
    'Param108','Param75','Param168','Param142','ParamMouthOpenY','ParamMouthForm']
    .map(id=>[id,[id,...(id.startsWith('ParamAngle') ? [-30,30] : [0,1])]]))
  avatar.core={setParameterValueByIndex(id,val){ values[id]=val }}
  avatar.nextBlink=Infinity
  avatar.dt=.033
  avatar.time=1
  return {avatar,values}
}

test('live parameters stay in range and missing or invalid controls are ignored',()=>{
  const {avatar:a,values:v}=character()
  a.set('ParamAngleX',55)
  a.set('ParamAngleY',-99)
  a.set('ParamAngleZ',19)
  a.set('Param108',NaN)
  assert.deepEqual(v,{ParamAngleX:30,ParamAngleY:-30})
})

test('maid gesture toggles are exclusive, expire and reset',()=>{
  const {avatar:a,values:v}=character()
  const keys={peace:'Param108',tea:'Param75',star:'Param168',love:'Param142'}
  for(const [action,id] of Object.entries(keys)){
    a.perform(action)
    a.time=a.actionAt+.33
    a.apply()
    for(const key of Object.values(keys))assert.equal(v[key],key===id?1:0)
    a.time+=3
    a.apply()
    assert.equal(v[id],0)
  }
  a.perform('tea')
  a.time=a.actionAt+.4
  a.reset()
  a.apply()
  assert.equal(v.Param75,0)
})

test('nod, head shake and blink move the actual rig channels',()=>{
  const {avatar:a,values:v}=character()
  a.perform('nod')
  a.time=a.actionAt+.375
  a.apply()
  assert.ok(v.ParamAngleY < -4)
  a.perform('shake')
  a.time=a.actionAt+.45
  a.blinkStart=a.time-.095
  a.apply()
  assert.ok(v.ParamAngleX < -8)
  assert.ok(v.ParamEyeLOpen<.01 && v.ParamEyeROpen<.01)
  a.time+=.2
  a.apply()
  assert.ok(v.ParamEyeLOpen>.99)
})

test('mouth reacts to voiced audio only, then closes immediately on interruption',()=>{
  const {avatar:a,values:v}=character()
  let signal=.2
  a.readLevel=()=>signal
  a.apply()
  assert.equal(v.ParamMouthOpenY,0)
  a.state='speaking'
  a.apply()
  assert.ok(v.ParamMouthOpenY>.8)
  signal=0
  a.apply()
  assert.ok(v.ParamMouthOpenY<.4)
  a.state='hearing'
  a.apply()
  assert.equal(v.ParamMouthOpenY,0)
})

test('PCM conversion saturates instead of overflowing at the rails',()=>{
  const data=pcm16(new Float32Array([-2,-1,-.5,0,.5,1,2]))
  assert.deepEqual([...new Int16Array(data)],[-32768,-32768,-16384,0,16384,32767,32767])
})

test('mouth samples device playout time, not queued future buffers',async t=>{
  const playback=new Playback({})
  await playback.decoder.ready
  t.after(()=>playback.decoder.free())
  let now=.9
  playback.ctx={currentTime:2.4,getOutputTimestamp:()=>({contextTime:now})}
  playback.timeline=[{at:1,until:1.1,rate:24000,samples:new Float32Array(2400).fill(.25)}]
  assert.equal(playback.level(),0)
  now=1.05
  assert.equal(playback.level(),.25)
  now=1.13
  assert.equal(playback.level(),0)
  assert.equal(playback.timeline.length,0)
})

test('interrupt drops queued WASM work and prevents stale playout acknowledgements',async t=>{
  const callbacks=[]
  const playback=new Playback({start:()=>callbacks.push('start'),played:()=>callbacks.push('played'),
    done:()=>callbacks.push('done'),failure:()=>callbacks.push('failure')})
  t.after(()=>playback.decoder.free())
  await playback.decoder.ready
  const src={stop:()=>callbacks.push('stop'),disconnect:()=>callbacks.push('disconnect')}
  playback.sources.add(src)
  playback.begin({turn:1,segment:1})
  playback.end({turn:1,segment:1,silent:true})
  playback.finish()
  playback.reset()
  await playback.tasks
  assert.deepEqual(callbacks,['stop','disconnect'])
  assert.equal(playback.jobs.length,0)
  assert.equal(playback.sources.size,0)
  playback.ctx={currentTime:1}
  playback.begin({turn:2,segment:1})
  playback.end({turn:2,segment:1,silent:true})
  playback.finish()
  await playback.tasks
  assert.deepEqual(callbacks.slice(2),['start','played','done'])
})

test('mute discards unfinished capture, destroy releases the track',()=>{
  const track={enabled:true,stop(){this.stopped=true}}
  const capture=new Capture({allow:()=>true,duck(){},end(){assert.fail('cancelled utterance')}})
  capture.stream={getTracks:()=>[track]}
  capture.recent.push([1])
  capture.live=true
  capture.mute(true)
  capture.end()
  assert.equal(track.enabled,false)
  assert.equal(capture.allowed(),false)
  assert.equal(capture.recent.length,0)
  capture.destroy()
  assert.ok(track.stopped)
  assert.equal(capture.allowed(),false)
})

test('a clipped synthesis stream cannot acknowledge a full spoken line',async t=>{
  let delivered
  const player=new Playback({played:job=>{delivered=job}})
  await player.decoder.ready
  t.after(()=>player.decoder.free())
  player.ctx={currentTime:3}
  const part={turn:3,segment:1,at:1,until:2,started:true,scheduled:0}
  player.current=part
  player.jobs.push(part)
  player.end({segment:1,silent:true})
  await player.tasks
  assert.equal(delivered.incomplete,true)
})

test('streamed MP3 playback rate corrects the worker sample-rate mismatch',async t=>{
  const player=new Playback({failure(){assert.fail()}})
  await player.decoder.ready
  t.after(()=>{player.reset();player.decoder.free()})
  const source={playbackRate:{value:1},connect(){},start(at){this.at=at},disconnect(){}}
  const buffer={duration:.1,copyToChannel(){}}
  player.gain={gain:{setTargetAtTime(){}}}
  player.cursor=0
  player.ctx={state:'running',currentTime:1,createBuffer:()=>buffer,createBufferSource:()=>source}
  player.decoder.decode=()=>({samplesDecoded:2400,sampleRate:24000,channelData:[new Float32Array(2400).fill(.1)]})
  const job={turn:1,segment:1,rate:1.5,scheduled:0,started:false,ended:false,at:Infinity,trimmed:20000}
  player.current=job
  player.jobs.push(job)
  const header=new Uint32Array([1,1,0])
  player.feed(header.buffer)
  await player.tasks
  assert.equal(source.playbackRate.value,1.5)
  assert.ok(Math.abs(job.until-job.at-.1/1.5)<1e-9)
  assert.equal(player.timeline[0].rate,36000)
  player.reset()
})

test('timing separates recording from submit-to-first-speech',async()=>{
  const output={hidden:true,textContent:''}, timing=createTiming(output)
  timing.start(performance.now()-1500)
  timing.submitted()
  await new Promise(resolve=>setTimeout(resolve,20))
  timing.audioStarted()
  assert.equal(output.hidden,false)
  assert.match(output.textContent,/^已录音 1\.5 秒 · 提交到首段语音 0\.0 秒$/)
  timing.clear()
  assert.equal(output.hidden,true)
})
