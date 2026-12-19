import {test} from 'node:test'
import assert from 'node:assert/strict'
import {SpeakerGate,Playback} from '../web/sound.js'
import {Monitor} from '../web/speaker.js'
const vector=n=>Array.from({length:256},(_,i)=>+(n===i))
const frame=new Float32Array(512)
test('owner only, confidence and duration, AEC, cooldown and stale speaker check',async()=>{
 let count=0,turn=0,who=0,safe=true
 const gate=new SpeakerGate({turn:()=>turn,bargeSafe:()=>safe,allow:()=>true,locked(){},hold(){},intent:async()=>"unknown",
   embed:async()=>vector(who),accept(){count++},failed(){assert.fail()}})
 const talk=async(n=32,p=.96)=>{
   gate.reset()
   for(let i=0;i<n;i++)gate.frame(frame,p)
   await Promise.resolve()
 }
 await talk(17);await talk(30,.7);assert.equal(count,0)
 await talk();assert.equal(count,1)
 turn=1;who=1;await talk();assert.equal(count,1)
 who=0;safe=false;await talk();assert.equal(count,1)
 safe=true;await talk();assert.equal(count,2)
 await talk();assert.equal(count,2)
 gate.coolUntil=0
 const checking=talk();gate.reset();await checking
 assert.equal(count,2)
 const old=talk();turn=2;await old
 assert.equal(count,2)
})
test('same segment index from a stale turn cannot set expression, decode, or finish',async t=>{
 const p=new Playback({pose(){assert.fail()},failure(){assert.fail()}})
 await p.decoder.ready
 t.after(()=>p.decoder.free())
 p.begin({turn:2,segment:1,pose:'calm'})
 await p.tasks
 const bytes=new Uint32Array([1,1,777])
 let decoded=false
 p.decoder.decode=()=>{decoded=true}
 p.feed(bytes.buffer)
 p.pose({turn:1,segment:1,pose:'sad'})
 p.end({turn:1,segment:1,silent:true})
 await p.tasks
 assert.equal(decoded,false)
 assert.equal(p.current.ended,false)
 assert.equal(p.current.pose,'calm')
 p.reset()
})
const flush=()=>new Promise(r=>setImmediate(r))
async function push(gate,n,prob=.98){
  for(let i=0;i<n;i++)gate.frame(frame,prob)
  await flush()
}
function setup(overrides={}){
  const log=[]
  const gate=new SpeakerGate({
    profile:vector(0),turn:()=>42,bargeSafe:()=>true,allow:()=>true,
    embed:async()=>vector(0),intent:async()=>'unknown',
    hold:on=>log.push(on?'pause':'resume'),
    accept:()=>log.push('accept'),failed:()=>log.push('error'),...overrides
  })
  return {gate,log}
}
test('enrollment requires three separate matching utterances and sends no call audio',async()=>{
  let who=0,saved
  const {gate,log}=setup({turn:()=>0,progress(){},register:v=>saved=v,embed:async()=>vector(who)})
  gate.enroll(true)
  await push(gate,60)
  await push(gate,80)
  assert.equal(gate.samples.length,0)
  gate.end()
  assert.equal(gate.samples.length,1)
  who=1;await push(gate,60);gate.end()
  assert.equal(gate.samples.length,1)
  who=0;await push(gate,60);gate.end()
  await push(gate,60);await push(gate,90)
  assert.equal(saved,undefined)
  gate.end()
  assert.deepEqual(saved,vector(0))
  assert.deepEqual(log,[])
})
test('backchannel, unknown or unavailable short audio resumes without turn change',async()=>{
  for(const label of ['ack','unknown','unavailable']){
    const {gate,log}=setup({intent:async()=>label})
    await push(gate,18)
    assert.deepEqual(log,['pause'])
    await push(gate,10,.01)
    assert.deepEqual(log,['pause','resume'])
    assert.equal(gate.coolUntil,0)
  }
})
test('explicit short command and sustained speech commit exactly once',async()=>{
  for(const short of [true,false]){
    const {gate,log}=setup({intent:async()=>short?'stop':'unknown'})
    await push(gate,16)
    assert.deepEqual(log,['pause'])
    await push(gate,short?4:15,short?.01:.96)
    await push(gate,50)
    assert.deepEqual(log,['pause','resume','accept'])
    assert.ok(gate.coolUntil>performance.now())
  }
})
test('late command cannot cancel after reset or on turn change',async()=>{
  let resolve,turn=42
  const {gate,log}=setup({turn:()=>turn,intent:()=>new Promise(r=>resolve=r)})
  await push(gate,17);await push(gate,5,.01)
  gate.reset();turn++
  resolve('stop');await flush()
  assert.deepEqual(log,['pause','resume'])
})
test('speaker switch drops two failed windows before forwarding their PCM',async()=>{
  let who=0,cut=0,frames=0
  const m=new Monitor({embed:async()=>vector(who),emit:()=>frames++,cut:()=>{cut++;m.stop()}},
    vector(0),Array(26).fill(frame))
  for(const id of [0,0,1,1]){
    who=id
    for(let i=0;i<9;i++)m.frame(frame,.98)
    await flush()
  }
  assert.equal(frames,9)
  assert.equal(cut,1)
})
test('slow monitor bounds pending frames and cannot leak on cancellation',async()=>{
  let resolve,requests=0
  const m=new Monitor({embed:()=>{requests++;return new Promise(r=>resolve=r)},
    emit:()=>assert.fail(),cut:()=>m.stop()},vector(0),[frame])
  for(let i=0;i<500;i++)m.frame(frame,.99)
  assert.equal(requests,1)
  assert.ok(m.req.signal.aborted)
  resolve(vector(0));await flush()
  assert.equal(m.tail.length,0)
})
test('pause freezes playout acknowledgement and mouth until resume',async t=>{
  const log=[]
  const p=new Playback({played:()=>log.push('played'),done:()=>log.push('done')})
  await p.decoder.ready
  t.after(()=>p.decoder.free())
  p.ctx={currentTime:2,suspend:async()=>log.push('pause'),resume:async()=>log.push('resume')}
  p.jobs.push({started:true,ended:true,scheduled:0,until:2})
  p.timeline.push({at:1,until:3,rate:2,samples:[1,1,1,1]})
  p.hold(true);p.finish();await p.tasks
  assert.equal(p.level(),0)
  assert.deepEqual(log,['pause'])
  p.hold(false);await flush()
  assert.deepEqual(log,['pause','resume','played','done'])
})

test('saved voiceprint accepts a 512ms phrase and reports a mismatch',async()=>{
  let accept=0,rejected=0,who=0
  const gate=new SpeakerGate({profile:vector(0),turn:()=>0,bargeSafe:()=>true,allow:()=>true,
    embed:async()=>vector(who),accept:()=>accept++,rejected:()=>rejected++,failed(){assert.fail()}})
  await push(gate,15,.98)
  assert.equal(accept,0)
  await push(gate,1,.98)
  assert.equal(accept,1)
  gate.reset();who=1
  await push(gate,32,.98)
  assert.equal(rejected,0)
  gate.end()
  assert.equal(rejected,1)
  assert.equal(accept,1)
})

test('free voice mode skips embeddings but keeps interruption and replay rules',async()=>{
  let accept=0,embedded=0,held=[],turn=0
  const gate=new SpeakerGate({profile:vector(0),turn:()=>turn,bargeSafe:()=>true,allow:()=>true,
    filter:()=>false,embed:async()=>{embedded++;return vector(0)},hold:on=>held.push(on),
    intent:async()=>'unknown',accept:()=>accept++,failed(){assert.fail()}})
  await push(gate,15,.98)
  assert.equal(accept,0)
  await push(gate,1,.98)
  assert.equal(accept,1)
  gate.reset();turn=1
  await push(gate,16,.98)
  assert.deepEqual(held,[true])
  gate.reject()
  assert.deepEqual(held,[true,false])
  assert.equal(embedded,0)
})
