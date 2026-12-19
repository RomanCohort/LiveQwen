import {Avatar} from './avatar.js'
import {terminal} from './visual.js'
import {ConferenceAudio,testPair,virtualName} from './meeting-audio.js'
import {notes,stamp} from './meeting-notes.js'

const $=id=>document.getElementById(id)
const key=sessionStorage.getItem('caicai-key')
const avatar=new Avatar()
terminal($('code'))
const roles={
  qwen:{name:'文昭',title:'Qwen大小姐'},
  changzheng:{name:'长征',title:'长征'},
  caicai:{name:'菜菜',title:'菜菜女仆'}
}
let character='qwen'
const roleName=()=>roles[character].name
let ws,ready=false,closing=false,connecting=0,source='mic',session='setup',phase='listening'
let current=null,toastTimer,began=0,elapsed=0,starting=false,consentEpoch=0
const hearing=new Set()
function modeHelp(){
  const name=roleName()
  return {
    free:'主动指出重要遗漏和矛盾，等别人说完再开口。',
    hand:`${name}想发言时会先举手。你可以请她说，也可以略过。点名时直接回应。`,
    named:`只回应明确点名或「问${name}」，其他时候安静听。`,
    silent:'只转录和整理要点，不主动查证，也不出声。'
  }[$('mode').value]
}
function toast(text){
  clearTimeout(toastTimer)
  $('notice').textContent=text
  $('notice').hidden=!text
  if(text)toastTimer=setTimeout(()=>$('notice').hidden=true,7500)
}
function send(data){
  if(!ready||ws?.readyState!==WebSocket.OPEN)return false
  if(ws.bufferedAmount>1200000){
    toast('音频传输积压，会议已暂停。')
    pause()
    return false
  }
  ws.send(data instanceof ArrayBuffer?data:JSON.stringify(data))
  return true
}
function config(){
  $('modeHint').textContent=modeHelp()
  $('compose').querySelector('[value=ask]').disabled=$('mode').value==='silent'
  send({type:'config',mode:$('mode').value,internal:$('internal').checked,public:$('publicSearch').checked,character})
}
const notebook=notes({send,key,toast,config,getSpeaker:roleName})
const panelToggle=$('panelToggle')
function setPanel(open){
  document.body.classList.toggle('panel-hidden',!open)
  panelToggle.setAttribute('aria-expanded',String(open))
  panelToggle.title=open?'收起右侧会议面板':'展开右侧会议面板'
  $('panelToggleText').textContent=open?'收起面板':'展开面板'
  sessionStorage.setItem('caicai-meeting-panel',open?'open':'hidden')
  requestAnimationFrame(()=>avatar.size?.())
}
panelToggle.onclick=()=>setPanel(panelToggle.getAttribute('aria-expanded')!=='true')
setPanel(sessionStorage.getItem('caicai-meeting-panel')!=='hidden')
const audio=new ConferenceAudio({
  frame:send,
  lost:text=>{pause();toast(text)},
  start(job){
    if(current!==job.turn)return
    avatar.state='speaking'
    avatar.react(job.pose)
    $('mood').textContent='正在发言'
    $('caption').textContent=job.text
    $('caption').hidden=false
  },
  played(job){
    if(current===job.turn&&job.last)finish(!job.incomplete)
  },
  failure(){toast('声音播放失败，已停止本次播放。');finish(false)}
})
avatar.onError=()=>toast('形象未能加载，请检查 Edge 图形加速。会议功能仍可用。')
avatar.readLevel=audio.player.level
avatar.zoom=.95
function setCharacter(next){
  if(!roles[next])return
  character=next
  const name=roleName()
  $('meetingAvatar').value=next
  localStorage.setItem('caicai-meeting-avatar',next)
  document.documentElement.dataset.character=next
  document.title=name+' · 会议室'
  document.querySelector('.stage').setAttribute('aria-label',name)
  $('identityName').textContent=name
  $('avatar').setAttribute('aria-label',name+'的 Live2D 形象')
  $('participationLabel').textContent=name+'如何参会'
  $('message').placeholder='补充发言，或直接向'+name+'提问…'
  $('askText').textContent='问'+name
  $('read').textContent='请'+name+'预读'
  $('publicHint').textContent='开启后'+name+'可将查询词发往 OpenSearch 论文检索和 Pi Web Access 的 Exa 网页搜索。保密会议请关闭。'
  $('mixHint').textContent='仅线上模式使用。选虚拟线的播放端，在会议软件里选对应录音端。将发送你的麦克风和'+name+'的声音，不回送远端。建议佩戴耳机。'
  remoteHelp()
  avatar.select(next,$('avatar')).catch(avatar.onError)
  config()
}
function setBackground(next){
  if(!['black','regular','code'].includes(next))next='regular'
  $('meetingBackground').value=next
  document.documentElement.dataset.background=next
  $('code').hidden=next!=='code'
  localStorage.setItem('caicai-meeting-background',next)
}
$('meetingAvatar').onchange=()=>{clearSpeech();setCharacter($('meetingAvatar').value)}
$('meetingBackground').onchange=()=>setBackground($('meetingBackground').value)
setBackground(localStorage.getItem('caicai-meeting-background'))
setCharacter(localStorage.getItem('caicai-meeting-avatar')||'qwen')
$('zoom').oninput=()=>{avatar.zoom=+$('zoom').value/100;avatar.size?.()}
$('volume').oninput=()=>{audio.player.volume=+$('volume').value/100;audio.player.gainTo()}

function renderPhase(){
  const active=session==='live'
  const labels={thinking:'独立思考中',searching:'正在查证',hand:'想补充一点',waiting:'等待发言',listening:hearing.size?'认真听着':'正在旁听'}
  $('mood').textContent=active?(labels[phase]||'正在旁听'):
    ({setup:'准备参会',paused:'已暂停',ended:'会议结束',offline:'已断开',draining:'正在收尾'}[session]||'正在准备')
  avatar.state=active?(phase==='thinking'||phase==='searching'?'thinking':hearing.size?'hearing':'listening'):'idle'
  $('hand').hidden=!active||phase!=='hand'
  $('stop').hidden=!active||(!current&&!['thinking','waiting','searching'].includes(phase))
}
function clearSpeech(){
  current=null
  audio.player.reset()
  avatar.reset()
  $('caption').hidden=true
  phase='listening'
  renderPhase()
}
function finish(heard){
  if(current)send({type:'played',ticket:current,heard})
  clearSpeech()
}
function say(e){
  if(session!=='live'||$('mode').value==='silent')return
  if(current&&e.ticket!==current)clearSpeech()
  current=e.ticket
  $('stop').hidden=false
  if(!e.audio||audio.quiet){
    $('caption').hidden=false
    $('caption').textContent=e.text
    $('mood').textContent='文字发言'
    if(!audio.quiet)toast('语音未合成，本次只显示文字。')
    if(e.last!==false)setTimeout(()=>{if(e.ticket===current)finish(true)},Math.min(9000,1500+e.text.length*100))
  }else{
    try{audio.play(e)}catch{finish(false)}
  }
}
function setSession(next){
  session=document.body.dataset.session=next
  const live=next==='live',setup=next==='setup',paused=next==='paused'
  $('export').inert=next==='draining'
  $('backBtn').disabled=next==='draining'
  $('setup').hidden=!setup
  $('session').hidden=setup
  if(!setup)$('modeSlot').append($('participation'))
  $('modeSlot').hidden=!live
  $('start').hidden=!setup&&!paused
  $('start').disabled=!ready||starting
  $('startText').textContent=starting?'正在准备…':paused?'继续会议':'开始会议'
  $('pause').hidden=!live
  $('end').hidden=!live&&!paused
  $('again').hidden=next!=='ended'&&next!=='offline'
  $('compose').hidden=!live
  $('micBtn').hidden=!live||source==='text'
  $('meters').hidden=!live||source==='text'
  document.querySelectorAll('.far').forEach(el=>el.hidden=source!=='online')
  for(const id of ['devices','inputDevice','outputDevice','mixDevice','returnDevice','testPair','useProfile','whisper','remoteSource'])
    $(id).disabled=live||starting||(id==='useProfile'&&!setup)
  document.querySelectorAll('[data-source]').forEach(b=>b.disabled=starting)
  $('guide').textContent=setup?'开始前请先告知所有参会者':live?
    (source==='text'?'仅文字 · 未开启收音':source==='online'?(audio.bus?'双路收音 · 已发送混音':'双路收音 · 未发送混音'):'现场收音 · 点击发言人编号可改名'):
    paused?'已停止收音与混音':next==='draining'?'收音已停止，正在整理最后一句…':'离开前可导出会议记录'
  renderPhase()
}
function remoteHelp(){
  $('remoteHint').textContent=$('remoteSource').value==='tab'?
    '开始时勾选共享音频。仅提取音频，不读取画面。':'请选会议软件实际使用的扬声器或耳机。会收录该设备上的所有应用声音，不采集屏幕。'
}
$('remoteSource').onchange=remoteHelp
for(const b of document.querySelectorAll('[data-source]'))b.onclick=()=>{
  source=b.dataset.source
  document.querySelectorAll('[data-source]').forEach(btn=>btn.setAttribute('aria-pressed',String(btn===b)))
  $('onlineRow').hidden=source!=='online'
  const name=roleName()
  $('inputHint').textContent={
    mic:'通过麦克风区分现场发言人。声纹只在本场使用，短句或重叠发言可能无法区分。',
    online:`同时接入你的麦克风和远端声音。默认只在本机播放${name}的回复，向会议送声需在设备设置里选择虚拟混音输出。`,
    text:`不开启麦克风或系统收音。手动记入讨论，${name}也能根据内容自主发言。`
  }[source]
  remoteHelp()
}
$('mode').onchange=()=>{clearSpeech();config()}
for(const b of document.querySelectorAll('dialog .close'))b.onclick=()=>b.closest('dialog').close()
for(const id of ['gearBtn','health','deviceLink'])$(id).onclick=()=>$('options').showModal()
$('recheck').onclick=()=>{send({type:'check'});$('services').textContent='正在检查…'}
$('devices').onclick=async()=>{
  try{
    const all=await audio.devices()
    const set=(id,list)=>{
      const sel=$(id), prior=sel.value
      for(const option of [...sel.options])if(option.value&&option.value!=='none')option.remove()
      for(const device of list)sel.add(new Option(device.label||'音频设备',device.deviceId))
      if([...sel.options].some(o=>o.value===prior))sel.value=prior
    }
    const devices=all.filter(d=>d.deviceId&&!['default','communications'].includes(d.deviceId))
    set('inputDevice',devices.filter(d=>d.kind==='audioinput'))
    set('outputDevice',devices.filter(d=>d.kind==='audiooutput'))
    set('mixDevice',devices.filter(d=>d.kind==='audiooutput'&&virtualName.test(d.label)))
    set('returnDevice',devices.filter(d=>d.kind==='audioinput'&&virtualName.test(d.label)))
    $('mixDevice').onchange()
    $('devices').textContent='已刷新 · 再次检测'
    $('mixDevice').options[0].textContent=$('mixDevice').options.length===1?'未找到虚拟线':'关闭，仅本机听见'
  }catch{$('devices').textContent='未获麦克风权限 · 重试'}
}
$('mixDevice').onchange=$('returnDevice').onchange=()=>{
  $('pair').hidden=!$('mixDevice').value
  $('testResult').textContent='请在加入线上会议前测试。只播放两声短音，检测所选虚拟录音端，不监听实体麦克风。'
}
$('testPair').onclick=async()=>{
  $('testPair').disabled=$('start').disabled=true
  $('testResult').textContent='正在确认虚拟线路…'
  try{
    const ok=await testPair($('mixDevice').value,$('returnDevice').value)
    $('testResult').textContent=ok?'确认回送成功。请在会议软件中选择上面的虚拟录音端。':'未检测到回送。请检查设备配对或使用虚拟音频线。'
  }catch{$('testResult').textContent='无法测试这对设备。请检查虚拟录音端与系统权限。'}
  finally{$('testPair').disabled=false;$('start').disabled=!ready||starting}
}
$('outputDevice').onchange=()=>{$('deviceInfo').textContent=($('outputDevice').value==='none'?'仅字幕':$('outputDevice').value?'自选设备':'默认扬声器')+' ›'}

function resetAudio(){
  consentEpoch++
  starting=false
  if(began)elapsed+=performance.now()-began
  began=0
  clearSpeech()
  audio.close()
  hearing.clear()
  $('micPartial').textContent=$('remotePartial').textContent=''
  $('micLevel').value=$('remoteLevel').value=0
  $('micBtn').classList.remove('muted')
  $('micBtn').title='将麦克风静音'
  $('micBtn').setAttribute('aria-label',$('micBtn').title)
}
function settle(type){
  if(session!=='live'&&!(type==='end'&&session==='paused'))return
  resetAudio()
  setSession('draining')
  if(ws?.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type}))
  else setSession('offline')
}
function pause(){settle('pause')}
$('pause').onclick=pause
$('end').onclick=()=>{
  settle('end')
  notebook.show('talk')
}
$('micBtn').onclick=()=>{
  audio.mute(!audio.muted)
  $('micBtn').classList.toggle('muted',audio.muted)
  $('micBtn').title=audio.muted?'恢复麦克风':'将麦克风静音'
  $('micBtn').setAttribute('aria-label',$('micBtn').title)
  if(audio.muted)$('micLevel').value=0
  send({type:'mute',muted:audio.muted})
}
$('start').onclick=async()=>{
  if(starting||!ready)return
  const ticket=++consentEpoch
  starting=true
  setSession(session)
  const remote=$('remoteSource').value
  const kind=source!=='online'?source:remote==='tab'?'tab':'system'
  try{
    await audio.prepare({source:kind,input:$('inputDevice').value,output:$('outputDevice').value,
      mix:$('mixDevice').value,returnId:$('returnDevice').value,volume:+$('volume').value/100,
      remoteName:kind==='system'?$('remoteSource').selectedOptions[0].textContent:''})
    if(ticket!==consentEpoch)return
    if(!send({type:'start',source:kind,device:remote,consent:true,useProfile:$('useProfile').checked,audible:!audio.quiet,
      whisper:$('whisper').checked}))throw Error('会议连接已中断。')
  }catch(err){
    if(ticket!==consentEpoch)return
    resetAudio()
    setSession(session)
    toast(err instanceof DOMException?'未能启用所选设备或共享音频，请检查授权后重试。':err.message)
  }
}
$('approve').onclick=()=>send({type:'approve'})
$('dismiss').onclick=$('stop').onclick=()=>{clearSpeech();send({type:'stop'})}
$('compose').onsubmit=e=>{
  e.preventDefault()
  const text=$('message').value.trim()
  if(text&&send({type:e.submitter?.value||'note',text}))$('message').value=''
}
$('message').onkeydown=e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){
    e.preventDefault()
    $('compose').requestSubmit($('compose').querySelector('[value=note]'))
  }
}
window.addEventListener('keydown',e=>{
  if(e.code==='Space'&&!e.repeat&&!$('stop').hidden&&!e.target.closest('button,textarea,input,select,dialog')){
    e.preventDefault()
    $('stop').click()
  }
})
function leave(path){
  if(notebook.hasWork()&&!confirm('离开后将清空本场记录和资料。已导出需要保留的内容吗？'))return
  closing=true
  resetAudio()
  ws?.close()
  location.replace(path)
}
$('backBtn').onclick=()=>leave('/')
$('again').onclick=()=>leave('/meeting.html')
function receive(e){
  notebook.receive(e)
  switch(e.type){
    case 'ready':
      ready=true
      $('piState').textContent=e.pi?'本机 Pi · 非交互 MCP 检索已配置，实际可用性以查证结果为准。':'未找到本机 Pi，仍可使用本机计算。'
      for(const d of e.outputs)$('remoteSource').add(new Option(d.name,d.id))
      const preferred=e.outputs.find(d=>!/transcreen|virtual|cable|虚拟/i.test(d.name))
      if(preferred)$('remoteSource').value=preferred.id
      remoteHelp()
      config()
      setSession('setup')
      $('connection').textContent='检查服务中'
      break
    case 'services':{
      const svc=e.services
      const names={qwen4:roleName()+' · Qwen4',gemma:'要点 · Gemma 4',tts:'语音合成',asr:'Whisper',memory:'向量检索'}
      $('services').textContent=Object.entries(names).map(([k,v])=>v+'　'+(svc[k]?'可用':'未连接')).join('\n')
      $('health').className=svc.qwen4&&svc.tts?'ok':'warn'
      $('connection').textContent=svc.qwen4?(svc.tts?'已就绪':'语音不可用'):'仅本地转录'
      break
    }
    case 'live':
      if(!starting){send({type:'pause'});break}
      starting=false
      audio.begin()
      began=performance.now()
      setSession('live')
      notebook.show('talk')
      break
    case 'start_failed':resetAudio();setSession(session);toast(e.text);break
    case 'paused':case 'ended':resetAudio();setSession(e.type);break
    case 'level':$(e.source+'Level').value=Math.min(1,Math.sqrt(e.value));break
    case 'hearing':
      if(e.active)hearing.add(e.source)
      else{hearing.delete(e.source);$(e.source+'Partial').textContent=''}
      if(!current)renderPhase()
      break
    case 'partial':$(e.source+'Partial').textContent=(e.source==='mic'?'现场　':'远端　')+e.text;break
    case 'notice':toast(e.text);break
    case 'phase':
      phase=e.phase
      if(phase==='hand'||phase==='waiting')avatar.perform('wave')
      if(phase==='hand')$('reason').textContent=e.reason
      if(!current)renderPhase()
      break
    case 'say':say(e);break
    case 'interrupt':if(current===e.ticket)clearSpeech();break
  }
}
function connect(){
  if(!key){toast('请从桌面「长征-0」打开会议。');return}
  const socket=ws=new WebSocket('ws://'+location.host+'/meeting',['meeting',key])
  socket.onmessage=ev=>receive(JSON.parse(ev.data))
  socket.onclose=()=>{
    if(closing)return
    if(!ready&&connecting++<2){setTimeout(connect,700);return}
    ready=false
    resetAudio()
    setSession('offline')
    $('connection').textContent='连接已断开'
    $('health').className='warn'
    toast('会议连接已中断，收音已停止。可以先导出记录。')
  }
}
window.addEventListener('pagehide',()=>{closing=true;resetAudio();ws?.close()})
setInterval(()=>{$('duration').textContent=stamp((elapsed+(began?performance.now()-began:0))/1000)},500)
connect()
