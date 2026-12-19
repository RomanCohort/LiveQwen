// Registration is explicit. Only the normalized centroid leaves page memory for DPAPI.
export function registration({api,toast,getCapture,interrupt}){
  const $=id=>document.getElementById(id)
  const prompts=[
    '今天天气不错，我们一起聊一会儿吧。',
    '我刚从外面回来，想坐下来喝杯热茶。',
    '等一下，我想问你一个和刚才不一样的问题。'
  ]
  let saved=null, busy=false, warned=false, unreadable=false
  const say=text=>{$('speaker').textContent=text}
  function update(){
    const active=!!getCapture()?.gate.samples
    $('enroll').textContent=active?'取消录入':saved?'重新录入':'录入个人声纹'
    $('forgetVoice').hidden=(!saved&&!unreadable)||active
    $('relock').hidden=!!saved||active||unreadable
    for(const id of ['relock','enroll','forgetVoice'])$(id).disabled=busy
  }
  function locked(temporary){
    say(saved?'个人声纹已启用 · 仅保存在本机':temporary?'已临时锁定 · 本次通话有效':'未录入。通话时可录入三句，或独自开口临时锁定。')
    update()
  }
  async function change(op,center){
    busy=true
    update()
    try{
      const response=await api('voiceprint',{op,center})
      if(!response.ok)throw Error()
      saved=await response.json()
      unreadable=false
      return saved
    }catch(error){
      if(op==='load'){
        unreadable=true
        say('声纹无法读取，可删除后重新录入。')
      }
      throw error
    }finally{busy=false;update()}
  }
  function progress(n,problem=''){
    say(n<3?problem+' 第 '+(n+1)+'/3 句，请读完后停顿一秒。'+prompts[n]:'三句已录入，正在保存…')
    update()
  }
  $('enroll').onclick=()=>{
    const cap=getCapture()
    if(!cap?.vad||!cap.enabled)return toast('请先接通并打开麦克风，再录入声纹。')
    const start=!cap.gate.samples
    if(cap.gate.frames.length)cap.ignoring=true
    interrupt()
    cap.gate.enroll(start)
    if(start)progress(0)
    else locked(!!cap.gate.anchor)
  }
  $('relock').onclick=()=>{
    const cap=getCapture()
    if(!cap)return toast('请先开始通话。')
    interrupt()
    cap.gate.clear()
  }
  $('forgetVoice').onclick=async()=>{
    if(!confirm('删除本机保存的个人声纹，改为每次通话临时锁定？'))return
    interrupt()
    const cap=getCapture()
    if(cap)cap.enrollmentBusy=true
    try{
      await change('forget')
      getCapture()?.gate.clear()
      locked(false)
    }catch{toast('删除失败，原声纹仍保留。')}
    finally{if(cap)cap.enrollmentBusy=false}
  }
  return {
    async load(){
      if(busy)throw Error()
      const v=await change('load')
      locked(false)
      return v
    },
    reset(){locked(false)},
    locked,progress,
    async register(center){
      const cap=getCapture()
      cap.enrollmentBusy=true
      try{
        await change('save',center)
        locked(false)
        toast('个人声纹已保存，现在可以正常通话。')
      }catch{
        if(getCapture()===cap)cap.gate.anchor=saved||center
        locked(!saved)
        toast('保存失败。'+(saved?'继续使用原声纹。':'新声纹仅本次通话有效。'))
      }finally{cap.enrollmentBusy=false}
    },
    unavailable(){
      if(!warned)toast('本机短指令识别暂不可用，短句可能无法打断。可按空格打断。')
      warned=true
    }
  }
}
