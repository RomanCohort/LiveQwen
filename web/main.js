import {registration} from './registration.js'
import {terminal,showCharacter} from './visual.js'
import {Avatar} from './avatar.js'
import {Playback,Capture} from './sound.js'
import {createTiming} from './timing.js'
import {createInterview} from './interview.js'
const $=id=>document.getElementById(id)
const service=location.pathname==='/service'
const key=location.hash.slice(1) || sessionStorage.getItem('caicai-key')
if(location.hash){sessionStorage.setItem('caicai-key',key);history.replaceState(null,'',service?'/service':'/')}
if(service){document.documentElement.dataset.service='1';document.body.classList.add('service')}
terminal($('code'))
const avatar=new Avatar(), timing=createTiming($('timing'))
const transitions={
  idle:['pending','thinking','listening','hearing'],pending:['idle','listening','thinking','hearing'],
  listening:['idle','pending','hearing','thinking'],hearing:['idle','thinking','listening','pending'],
  thinking:['idle','pending','speaking','hearing','listening'],
  speaking:['idle','thinking','listening','pending','hearing']
}
let epoch=0,turnToken
let ws, ready=false, call=false, capture=null, state='idle', current=0, counter=0
let chatReply=null, display='', micProblem=false, startTime=0, muted=false
let phase='', stalled, delayed, lastOptions=''
let connectTimeout, toastTimer, subtitleTimer, generation=0, retryCount=0, autoRetry, retryTimer
let initialized=false, saveTimer, services={}, recording=false
let interviewMode=false, interview
const retrySeconds=[2.5,5,10,20,30,45]

const labels={idle:'',pending:'正在接通',listening:'正在听',hearing:'正在录音'}
function toast(text, ms=4300){
  clearTimeout(toastTimer)
  $('notice').textContent=text
  $('notice').hidden=!text
  if(ms)toastTimer=setTimeout(()=>$('notice').hidden=true,ms)
}
function status(text, style=''){
  $('connection').textContent=text
  $('dot').className=style
}
function subtitle(text='') {
  clearTimeout(subtitleTimer)
  display=text
  $('subtitle').textContent=text
  $('subtitle').hidden=!text||!$('captions').checked
}
function setState(next,version=epoch) {
  if(version!==epoch || (next!==state&&!transitions[state].includes(next)))return
  if(next==='speaking' && (!current||recording||turnToken?.signal.aborted))return
  if(next==='hearing' && !recording)return
  state=next
  avatar.state=next
  document.body.dataset.state=next
  $('stateLabel').textContent=phase && (next==='hearing'||next==='thinking') ? phase : labels[next]
  $('activity').hidden=next==='idle'
  $('timer').hidden=!call||!startTime
  $('mute').hidden=!call
  $('mute').disabled=!capture?.vad && !micProblem
  $('stop').hidden=!call&&!current
  $('stop').disabled=!current
  $('stop').title=recording?'取消本句':'打断回复（空格）'
  $('call').classList.toggle('live',call)
  const title=interviewMode&&call?'结束面试':call?'挂断':ready?'开始通话':ws?'连接中':'重新连接'
  $('call').querySelector('span').textContent=title
  $('call').setAttribute('aria-label',title)
  $('call').title=title
  $('call').disabled=(!!ws&&!ready&&!call)||interview?.busy()===true
  $('hint').textContent=call?(micProblem?'麦克风未开启，可打字或点左侧重试':muted?'麦克风已静音':
    interviewMode?'回答后停顿一下提交；可直接打字。':$('barge').checked&&capture?.aec?'说话或按空格可打断':'按空格可打断'):
    (current?'按空格可以打断':'接通后才会开启麦克风')
  $('send').disabled=!ready || recording
  $('meetingBtn').disabled=call||!!current||interviewMode
  $('interviewBtn').disabled=call||!!current||interviewMode
  $('character').disabled=!initialized||call||!!current||interviewMode
  $('retry').disabled=!!ws&&!ready
}
function line(text,who='') {
  $('empty').hidden=true
  const item=document.createElement('p')
  item.className='bubble '+who
  item.textContent=text
  $('messages').append(item)
  while($('messages').childElementCount>100)$('messages').children[1].remove()
  $('messages').scrollTop=$('messages').scrollHeight
  return item
}
function send(data) {
  if(!ready || ws?.readyState!==WebSocket.OPEN)return false
  if(ws.bufferedAmount>160000) {
    toast('网络积压，已停传。请重新接通。')
    disconnect()
    return false
  }
  ws.send(data instanceof ArrayBuffer?data:JSON.stringify(data))
  return true
}
function restState(){
  if(!call || muted || micProblem)return 'idle'
  return capture?.vad?'listening':'pending'
}
function finish(){
  clearTimeout(stalled)
  clearTimeout(delayed)
  const version=++epoch
  turnToken?.abort()
  current=0
  recording=false
  chatReply=null
  phase=''
  timing.cancel()
  setState(restState())
  subtitleTimer=setTimeout(()=>{if(version===epoch)subtitle()},3000)
}
function watchReply(){
  clearTimeout(stalled)
  clearTimeout(delayed)
  const id=current
  delayed=setTimeout(()=>{
    if(id===current && state==='thinking') $('stateLabel').textContent='还在等回复，可以继续说'
  },6500)
  stalled=setTimeout(()=>{
    if(id!==current||!current)return
    interrupt()
    toast('这轮等待太久了，已停止。可以再说一次或重新连接。',6500)
  },29000)
}
function interrupt(abortMic=true) {
  if(abortMic)capture?.cancel()
  turnToken?.abort()
  audio.reset()
  avatar.reset()
  if(current){
    if(chatReply)chatReply.classList.add('interrupted')
    send({type:'interrupt',turn:current})
  }
  subtitle()
  finish()
}
const audio=new Playback({
  start(job){
    if(job.turn!==current||job.version!==epoch||job.signal.aborted)return
    timing.audioStarted()
    if(!chatReply)chatReply=line('')
    chatReply.textContent+=job.text
    $('messages').scrollTop=$('messages').scrollHeight
    subtitle(job.text)
    avatar.react(job.pose)
    phase=job.silent?'回复已生成 · 未合成语音':''
    setState(job.silent?'thinking':'speaking')
  },
  played(job){
    if(job.turn===current)send({type:'played',turn:job.turn,segment:job.segment,silent:!!(job.silent||job.incomplete)})
  },
  pose(job){if(job.turn===current&&job.version===epoch)avatar.react(job.pose)},
  done:finish,
  decodeError(){toast('音频不完整，已保留文字。')},
  failure(){interrupt();toast('音频没有播放成功，请重新接通。')}
})
avatar.readLevel=audio.level
avatar.onError=()=>toast('Live2D 加载失败，请重新切换角色或检查 Edge 图形加速。',10000)

function startTurn(text, spokenAt=0, opening=false) {
  interrupt(false)
  options()
  if(!ready)return false
  epoch++
  turnToken=new AbortController()
  current=++counter
  recording=!text&&!opening
  phase=opening?'面试官正在提问':recording?'正在录音 · 说完后停顿一下':'正在思考'
  if(recording)timing.start(spokenAt)
  else timing.clear()
  setState(text||opening?'thinking':'hearing')
  if(text||opening)watchReply()
  const kind=opening?'opening':text?'text':'start'
  return send({type:kind,turn:current,character:$('character').value,model:$('model').value,
    asr:$('asr').value,text})
}
function prefs() {
  return {character:$('character').value,background:$('background').value,model:$('model').value,asr:$('asr').value,volume:+$('volume').value,zoom:+$('zoom').value,
    captions:$('captions').checked,barge:$('barge').checked,expressive:$('expressive').checked,
    voiceFilter:$('voiceFilter').checked,memory:$('memory').checked,notes:$('notes').value}
}
function options() {
  const p=prefs()
  const payload={type:'options',notes:p.memory?p.notes.split('\n'):[],expressive:p.expressive}
  const value=JSON.stringify(payload)
  if(lastOptions!==value && send(payload))lastOptions=value
}
function api(path,body) {
  return fetch('/'+path,{method:'POST',headers:{'X-Call-Key':key,'Content-Type':'application/json'},
    body:JSON.stringify(body || {}),keepalive:true,cache:'no-store'})
}
function applySettings() {
  audio.volume=+$('volume').value/100
  audio.gainTo()
  avatar.zoom=+$('zoom').value/100
  avatar.size?.()
  $('subtitle').hidden=!display||!$('captions').checked
  $('notes').disabled=!$('memory').checked
  setState(state)
}
async function save(){
  clearTimeout(saveTimer)
  saveTimer=null
  options()
  try{if(!(await api('save',prefs())).ok)throw Error()}catch{toast('本机设置未能保存。')}
}
const voice=registration({api,toast,getCapture:()=>capture,interrupt}); let profileReady
function loadVoice(){
  return voice.load().catch(()=>{toast('无法读取本机声纹，请检查本机设置后重试。');return undefined})
}
async function hydrate(){
  try {
    const p=await (await api('preferences')).json()
    if(p.background===undefined)p.background=(p.character||$('character').value)==='changzheng'?'code':'regular'
    for(const name of Object.keys(prefs())) {
      if(p[name]===undefined)continue
      if($(name).type==='checkbox')$(name).checked=!!p[name]
      else $(name).value=p[name]
    }
  }catch{toast('暂时无法读取本机设置')}
  if(service){
    $('character').value='caicai'
    $('background').value='regular'
    $('asr').value='whisper'
    $('voiceFilter').checked=false
    for(const option of $('asr').options)if(option.value==='local')option.remove()
  }
  initialized=true
  showCharacter(avatar,labels)
  $('character').disabled=false
  applySettings()
  options()
}
function message(data){
  if(data instanceof ArrayBuffer) {
    if(data.byteLength>8 && current && new DataView(data).getUint32(0,true)===current){
      watchReply()
      audio.feed(data)
    }
    return
  }
  const e=JSON.parse(data)
  if(interview?.handleEvent(e))return
  if(e.type==='ready') {
    ready=true
    clearTimeout(connectTimeout)
    retryCount=0
    services=e.services||{}
    const ns={asr:'Whisper',tts:'GPT-SoVITS',occamy:'Qwen-Sydney',qwen4:'Qwen4',gemma:'Gemma 4',memory:'语义检索'}
    $('services').textContent=Object.entries(ns).map(([k,v])=>v+(services[k]?'　可连接':'　未连接')).join('\n')
    status('已就绪','good')
    if(service)toast('客服模式已就绪 · 对话与需求会保存到开发机桌面的“客服记录”文件夹',7000)
    if($('messages').querySelector('.bubble:not(.divider)'))line('已重新连接，开始新对话','divider')
    options()
    setState(state)
    if(!services.tts||!services.asr||!services[$('model').value])toast('部分服务不可用，请查看通话设置。')
    return
  }
  if(e.turn!==undefined && e.turn!==current)return
  interview?.trace(e)
  if(current && !recording)watchReply()
  switch(e.type) {
    case 'asr':
      line(e.text,'user')
      avatar.gesture(e.text)
      subtitle(e.text)
      phase='已识别 · 正在生成回复'
      setState('thinking')
      break
    case 'segment':
      if(state==='thinking'){phase='回复已生成 · 等待语音';setState('thinking')}
      audio.begin({...e,version:epoch,signal:turnToken.signal})
      break
    case 'pose':audio.pose(e);break
    case 'segment_end':audio.end(e);break
    case 'done':audio.finish();break
    case 'error':
      toast(e.message)
      if(!e.turn){
        autoRetry=!!e.retryable
        lost(ws)
        break
      }
      interrupt(false)
      break
    case 'notice':toast(e.message);break
  }
}
function lost(socket){
  if(!socket || ws!==socket)return
  const wasCall=call
  disconnect()
  $('services').textContent=service?'本地客服服务已断开':'与开发机的连接已断开'
  if(wasCall)toast('连接断开，麦克风已关闭。恢复后请重新接通。',6500)
  if(autoRetry && retryCount<retrySeconds.length){
    const delay=retrySeconds[retryCount++]
    status('等待重连 '+retryCount+'/'+retrySeconds.length,'off')
    retryTimer=setTimeout(connect,delay*1000)
  }
}
function connect(){
  if(ws)return
  clearTimeout(retryTimer)
  autoRetry=true
  status(retryCount?'正在重连 '+retryCount+'/'+retrySeconds.length:'正在连接')
  const socket=ws=new WebSocket('ws://'+location.host+'/ws',['caicai',key])
  socket.binaryType='arraybuffer'
  socket.onmessage=e=>{if(ws===socket)message(e.data)}
  socket.onclose=()=>lost(socket)
  connectTimeout=setTimeout(()=>{if(!ready)lost(socket)},43000)
  setState('idle')
}
function disconnect(){
  clearTimeout(retryTimer)
  clearTimeout(connectTimeout)
  interview?.lost()
  generation++
  ready=false
  lastOptions=''
  avatar.reset()
  call=false
  micProblem=false
  muted=false
  startTime=0
  recording=false
  timing.clear()
  capture?.destroy()
  capture=null
  voice.reset()
  audio.close()
  ws?.close()
  ws=null
  finish()
  subtitle()
  status('未连接','off')
  $('services').textContent='未连接'
  $('timer').textContent='00:00'
}
function muteIcon(){
  $('mute').classList.toggle('muted',muted||micProblem)
  $('mute').querySelector('use').setAttribute('href',muted||micProblem?'#i-off':'#i-mic')
  $('mute').setAttribute('aria-label',micProblem?'重试麦克风':muted?'开启麦克风':'关闭麦克风')
  $('mute').title=$('mute').getAttribute('aria-label')
  setState(state)
}
function micUnavailable(){
  if(audio.paused){audio.hold(false);setState(state)}
  generation++
  if(recording)interrupt()
  capture?.destroy()
  capture=null
  micProblem=true
  muteIcon()
  setState(current?state:'idle')
  toast('没有接入麦克风，请检查权限或输入设备。仍可打字。',6900)
  panel('chat')
}
let voiceWarnAt=0
function voiceBlocked(message){
  const now=Date.now()
  if(now-voiceWarnAt<4200)return
  voiceWarnAt=now
  toast(message,6500)
}
async function beginCall(){
  if(!ready){retryCount=0;connect();return false}
  interrupt()
  const ticket=++generation
  call=true
  muted=false
  micProblem=false
  setState('pending')
  muteIcon()
  try{
    await audio.unlock()
    if(ticket!==generation)return false
    let profile=null
    if(!service){
      await profileReady
      profile=await loadVoice()
      if(ticket!==generation)return false
      if(profile===undefined){
        call=false
        setState('idle')
        return false
      }
    }
    const probe=async(path,body,signal)=>{
      const res=await fetch('/'+path,{method:'POST',body,signal,headers:{'X-Call-Key':key}})
      if(!res.ok)throw Error()
      return res.json()
    }
    capture=new Capture({
      allow:()=>call&&ready&&!muted&&($('barge').checked||!current||recording),
      turn:()=>current,
      bargeSafe:()=>capture?.aec===true && $('barge').checked,
      ...voice,profile,
      filter:()=>$('voiceFilter').checked,
      rejected:(score,minimum)=>voiceBlocked(
        `声纹未匹配（相似度 ${Number(score).toFixed(2)}，门槛 ${Number(minimum).toFixed(2)}），这句话没有提交。`+
        '可在设置里重新录入，或关闭“声纹过滤”。'),
      short:()=>voiceBlocked('这句话太短，没听清。请稍微多说一点，或关闭“声纹过滤”后重试。'),
      embed:(body,signal)=>probe('speaker',body,signal),
      intent:(body,signal)=>probe('intent',body,signal),
      hold:(on,turn)=>{
        if(turn!==current||ticket!==generation)return
        audio.hold(on)
        if(on){avatar.state='listening';$('stateLabel').textContent='正在听你说'}
        else setState(state)
      },
      failed:()=>toast('本机声纹校验失败，已拦截这句话。可改用打字。'),
      start:spokenAt=>startTurn('',spokenAt),
      frame:buffer=>{if(recording)send(buffer)},
      preview:mark=>{if(recording)send({type:'preview',turn:current,mark})},
      end:mark=>{
        if(!recording)return
        recording=false
        timing.submitted()
        phase=$('asr').value==='whisper'?'录音完成 · 正在提交开发机':'录音完成 · 正在本地收尾'
        watchReply()
        send({type:'end',turn:current,mark})
        setState('thinking')
      },
      lost:micUnavailable
    })
    const settings=await capture.init()
    if(ticket!==generation)return false
    if(settings?.echoCancellation!==true)toast('无法确认回声消除，已关闭语音打断。可用空格打断。')
    if(!service&&capture.aec&&!profile)toast('建议在设置中录入三句声纹，也可以先独自说一句临时锁定。',5600)
    startTime=Date.now()
    status('通话中','good')
    setState(current?state:'listening')
    return true
  }catch{if(ticket===generation)micUnavailable();return false}
}
function stopInterviewCall(){
  autoRetry=false
  interrupt()
  generation++
  capture?.destroy()
  capture=null
  audio.close()
  call=false
  muted=false
  micProblem=false
  startTime=0
  recording=false
  timing.clear()
  voice.reset()
  finish()
  status('已就绪','good')
  $('services').textContent=Object.entries({asr:'Whisper',tts:'GPT-SoVITS',occamy:'Qwen-Sydney',qwen4:'Qwen4',gemma:'Gemma 4',memory:'语义检索'}).map(([k,v])=>v+(services[k]?'　可连接':'　未连接')).join('\n')
  setState('idle')
}
function uploadMaterial(file){
  const name=(file?.name||'').toLowerCase()
  const kind=name.endsWith('.markdown')?'md':name.split('.').pop()
  return fetch('/material',{method:'POST',headers:{'X-Call-Key':key,'X-Document-Type':kind},
    body:file,cache:'no-store'}).then(res=>{
    if(!res.ok)throw Error('文件未能读取，请检查格式和大小。')
    return res.json()
  })
}
function panel(name='') {
  $('panel').hidden=!name
  document.body.classList.toggle('open',!!name)
  $('title').textContent=name==='settings'?'通话设置':interviewMode?'面试记录':'对话记录'
  for(const p of ['chat','settings']){
    $(p).hidden=p!==name
    $(p+'Btn').classList.toggle('selected',p===name)
    $(p+'Btn').setAttribute('aria-expanded',String(p===name))
  }
  if(name==='chat'){$('messages').scrollTop=$('messages').scrollHeight;$('draft').focus()}
}
$('settingsBtn').onclick=()=>panel($('settings').hidden||$('panel').hidden?'settings':'')
$('meetingBtn').onclick=()=>{if(!call&&!current)location.assign('/meeting.html')}
$('interviewBtn').onclick=()=>interview.openSetup()
$('chatBtn').onclick=()=>panel($('chat').hidden||$('panel').hidden?'chat':'')
$('close').onclick=()=>panel()
$('call').onclick=()=>{
  if(interviewMode){
    if(call)interview.finish()
    else if(ready)beginCall()
    return
  }
  if(call){autoRetry=false;disconnect();toast('通话已结束',1600)}else beginCall()
}
$('mute').onclick=()=>{
  if(micProblem){beginCall();return}
  if(recording)interrupt()
  muted=!muted
  capture?.mute(muted)
  muteIcon()
  if(!current)setState(restState())
}
$('stop').onclick=()=>interrupt()
$('gestures').onclick=e=>{
  const name=e.target.dataset.pose
  if(!name)return
  if(innerWidth<=760)panel()
  avatar.perform(name)
}
$('retry').onclick=()=>{disconnect();retryCount=0;connect()}
$('write').onsubmit=async e=>{
  e.preventDefault()
  const text=$('draft').value.trim()
  if(!text||!ready||recording)return
  const before=epoch, channel=ws
  try {await audio.unlock()}catch{toast('请检查设备声音设置。');return}
  if(!ready||before!==epoch||channel!==ws||recording)return
  capture?.cancel()
  $('draft').value=''
  startTurn(text)
}
$('character').onchange=()=>{
  interrupt()
  showCharacter(avatar,labels)
  save()
}
$('settings').oninput=e=>{
  if(e.target.id==='background')showCharacter(avatar,labels)
  if(e.target.id==='voiceFilter'&&!e.target.checked){
    voiceWarnAt=0
    if($('notice').textContent.startsWith('声纹')){
      clearTimeout(toastTimer)
      $('notice').hidden=true
    }
  }
  if(!initialized)return
  applySettings()
  clearTimeout(saveTimer)
  saveTimer=setTimeout(save,400)
}
$('erase').onclick=()=>{
  $('notes').value=''
  $('memory').checked=false
  applySettings()
  save()
}
window.addEventListener('keydown', e=>{
  if(e.key==='Escape')panel()
  if(e.code==='Space' && current && !e.repeat && !['TEXTAREA','INPUT','SELECT'].includes(e.target.tagName)){
    e.preventDefault();interrupt()
  }
})
window.addEventListener('pagehide',()=>{if(saveTimer)save();autoRetry=false;disconnect()})
setInterval(()=>{
  if(startTime){
    const s=Math.floor((Date.now()-startTime)/1000)
    $('timer').textContent=[Math.floor(s/60),s%60].map(x=>String(x).padStart(2,'0')).join(':')
  }
},500)
setInterval(()=>{api('alive').catch(()=>{})},30000)
function setInterviewMode(on){
  interviewMode=!!on
  document.body.classList.toggle('interview',interviewMode)
  if(!$('panel').hidden&&$('settings').hidden)$('title').textContent=interviewMode?'面试记录':'对话记录'
  setState(state)
}
interview=createInterview({
  $, service, api, toast, send,
  material:uploadMaterial,
  isReady:()=>ready,
  isCalling:()=>call,
  beginCall,
  startOpening:()=>startTurn('',0,true),
  stopInterviewCall,
  setMode:setInterviewMode,
  panel,
  getModel:()=>$('model').value,
  setModel:value=>{$('model').value=value},
})
if(key){
  profileReady=service?Promise.resolve(null):loadVoice()
  hydrate()
  connect()
}else{showCharacter(avatar,labels);status('请从启动器打开','off');$('call').disabled=true}
