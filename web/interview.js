// Mock interview mode: setup, interviewer opening, progress and report dialog.
const STYLES={general:'综合面试',technical:'技术面',behavioral:'行为面',hr:'HR 面'}
const LEVELS={entry:'入门',mid:'进阶',senior:'高级'}

function el(tag,cls,text){
  const node=document.createElement(tag)
  if(cls)node.className=cls
  if(text!==undefined)node.textContent=text
  return node
}
function cell(text){
  return String(text||'').replace(/\|/g,'\\|').replace(/\r?\n/g,' ')
}

export function createInterview(ctx){
  const $=ctx.$
  let state='idle', current=null, preparedId=0, reportId=0, answers=0, savedModel=null
  const bar=(label,progress='')=>{
    $('interviewLabel').textContent=label
    $('interviewProgress').textContent=progress
    $('interviewBar').hidden=false
  }
  const hideBar=()=>{$('interviewBar').hidden=true}
  const styleLabel=c=>STYLES[c?.style]||'综合面试'
  const levelLabel=c=>LEVELS[c?.level]||'进阶'
  function restoreModel(){
    if(savedModel!==null){ctx.setModel(savedModel);savedModel=null}
  }
  function setBusy(next){
    state=next
    ctx.setMode(state==='preparing'||state==='active'||state==='ending')
  }
  function abort(message){
    if(ctx.isCalling())ctx.stopInterviewCall()
    restoreModel()
    hideBar()
    state='idle'
    current=null
    ctx.setMode(false)
    ctx.send({type:'interview_reset'})
    if(message)ctx.toast(message,7000)
    $('interviewSetup').showModal()
  }
  function progress(){
    if(!current)return
    bar(`${current.position} · ${styleLabel(current)}`,`已回答 ${answers} / ${current.count}`)
  }

  function openSetup(){
    if(ctx.service)return
    if(state!=='idle')return
    if(ctx.isCalling()){ctx.toast('请先结束当前通话，再开始模拟面试。');return}
    if(!ctx.isReady()){ctx.toast('仍在连接开发机，请稍候。');return}
    $('interviewSetup').showModal()
    $('ivPosition').focus()
  }

  async function begin(){
    ctx.panel('chat')
    const ok=await ctx.beginCall()
    if(state!=='preparing')return
    if(!ok){abort('麦克风没有开启，面试未开始。请检查权限后重试。');return}
    state='active'
    ctx.setMode(true)
    progress()
    if(!ctx.startOpening()){abort('连接已断开，面试未开始。')}
    else ctx.toast('模拟面试已开始 · 回答后停顿一下提交，可随时打字或点红色按钮结束。',6500)
  }

  async function submit(event){
    event.preventDefault()
    if(state!=='idle')return
    const position=$('ivPosition').value.trim()
    const jd=$('ivJd').value.trim()
    const resume=$('ivResume').value.trim()
    if(!position){ctx.toast('请填写岗位名称。');return}
    if(!jd){ctx.toast('请填写岗位描述，或从文件读取 JD。');return}
    if(!ctx.isReady()){ctx.toast('仍在连接开发机，请稍候。');return}
    current={position:position.slice(0,80),jd:jd.slice(0,4000),resume:resume.slice(0,4000),
      style:$('ivStyle').value,level:$('ivLevel').value,count:+$('ivCount').value,model:$('ivModel').value}
    savedModel=ctx.getModel()
    ctx.setModel(current.model)
    $('interviewSetup').close()
    answers=0
    preparedId++
    state='preparing'
    ctx.setMode(true)
    bar(`${current.position} · ${styleLabel(current)}`,'正在准备面试题…')
    if(!ctx.send({type:'interview',action:'prepare',requestId:preparedId,...current})){
      abort('连接已断开，无法开始面试。')
      return
    }
  }

  function finish(){
    if(state!=='active')return
    state='ending'
    answers=0
    reportId++
    ctx.stopInterviewCall()
    bar(`${current.position} · ${styleLabel(current)}`,'面试已结束 · 正在生成评估报告…')
    if(!ctx.send({type:'interview_end',requestId:reportId,model:current.model})){
      restoreModel()
      hideBar()
      state='idle'
      current=null
      ctx.setMode(false)
      ctx.toast('连接已断开，无法生成评估报告。',6500)
    }
  }

  function handleEvent(e){
    if(e.type==='interview_prepared'){
      if(state!=='preparing'||e.requestId!==preparedId)return true
      if(!e.ok){abort(e.message||'面试出题失败，请稍后重试。');return true}
      begin()
      return true
    }
    if(e.type==='interview_report'){
      if(state!=='ending'||e.requestId!==reportId)return true
      restoreModel()
      hideBar()
      state='idle'
      ctx.setMode(false)
      if(!e.ok){
        ctx.toast(e.message||'评估报告生成失败，请稍后重试。',7000)
        current=null
        return true
      }
      showReport(e.report,e.raw)
      return true
    }
    return false
  }

  function trace(e){
    if(state!=='active')return
    if(e.type==='asr'){
      answers++
      progress()
    }
  }

  function lost(){
    if(state==='idle')return
    restoreModel()
    hideBar()
    state='idle'
    current=null
    ctx.setMode(false)
  }

  function buildMarkdown(report,raw){
    const stamp=new Date().toLocaleString('zh-CN',{hour12:false})
    const lines=['# 模拟面试评估报告','',
      `- 岗位：${current?.position||'未填写'}`,
      `- 面试类型：${styleLabel(current)}`,
      `- 难度：${levelLabel(current)}`,
      `- 时间：${stamp}`,'']
    if(!report){
      lines.push(raw||'报告内容为空。')
      return lines.join('\n')
    }
    lines.push(`## 总评：${report.overall} 分 · ${report.verdict}`,'',report.summary||'','')
    if(report.dimensions?.length){
      lines.push('## 能力维度','','| 维度 | 得分 | 评语 |','|---|---|---|')
      for(const d of report.dimensions)lines.push(`| ${cell(d.name)} | ${d.score} | ${cell(d.comment)} |`)
      lines.push('')
    }
    if(report.questions?.length){
      lines.push('## 逐题反馈','')
      report.questions.forEach((q,i)=>{
        lines.push(`### 问题 ${i+1}（${q.score} 分）`,'',q.question,'',
          `- 回答要点：${q.answer_summary||'—'}`,
          `- 点评：${q.feedback||'—'}`,
          `- 更好的回答思路：${q.better||'—'}`,'')
      })
    }
    for(const [title,key] of [['优势','strengths'],['待提升','weaknesses'],
      ['改进建议','suggestions'],['下一步','next_steps']]){
      const items=report[key]||[]
      if(!items.length)continue
      lines.push(`## ${title}`,'')
      for(const item of items)lines.push(`- ${item}`)
      lines.push('')
    }
    return lines.join('\n')
  }

  function listBlock(title,items){
    if(!items?.length)return null
    const wrap=el('section','reportBlock')
    wrap.append(el('h3','',title))
    const ul=el('ul','reportList')
    for(const item of items)ul.append(el('li','',item))
    wrap.append(ul)
    return wrap
  }

  function renderReport(report,raw){
    const body=$('reportBody')
    body.replaceChildren()
    body.append(el('p','reportMeta',`${current?.position||'未填写'} · ${styleLabel(current)} · ${levelLabel(current)} · ${new Date().toLocaleString('zh-CN',{hour12:false})}`))
    if(!report){
      body.append(el('p','reportNote','模型没有返回可解析的结构化报告，以下为原始内容。'))
      body.append(el('pre','reportRaw',raw||''))
      return
    }
    const hero=el('div','reportHero')
    const score=el('div','scoreBig')
    score.append(el('b','',String(report.overall)),el('span','','分'))
    const verdictClass=report.verdict==='建议通过'?'pass':report.verdict==='待定'?'hold':'fail'
    const info=el('div','heroInfo')
    info.append(el('span','verdict '+verdictClass,report.verdict),el('p','heroSummary',report.summary||''))
    hero.append(score,info)
    body.append(hero)
    if(report.dimensions?.length){
      const section=el('section','reportBlock')
      section.append(el('h3','','能力维度'))
      for(const d of report.dimensions){
        const row=el('div','dimRow')
        row.append(el('span','dimName',d.name))
        const barEl=el('div','dimBarWrap')
        const fill=el('i','dimBar')
        fill.style.width=Math.max(0,Math.min(100,d.score))+'%'
        barEl.append(fill)
        row.append(barEl,el('span','dimScore',String(d.score)))
        if(d.comment)row.append(el('p','dimComment',d.comment))
        section.append(row)
      }
      body.append(section)
    }
    if(report.questions?.length){
      const section=el('section','reportBlock')
      section.append(el('h3','','逐题反馈'))
      report.questions.forEach((q,i)=>{
        const card=el('article','reportQ')
        const head=el('div','qHead')
        head.append(el('span','qIndex','问题 '+(i+1)),el('b','qScore',q.score+' 分'))
        card.append(head,el('p','qText',q.question))
        for(const [label,value] of [['回答要点',q.answer_summary],['点评',q.feedback],['更好的回答思路',q.better]]){
          if(!value)continue
          const row=el('p','qRow')
          row.append(el('strong','',label+'：'),document.createTextNode(value))
          card.append(row)
        }
        section.append(card)
      })
      body.append(section)
    }
    const cols=el('div','reportCols')
    for(const block of [listBlock('优势',report.strengths),listBlock('待提升',report.weaknesses)])if(block)cols.append(block)
    if(cols.childElementCount)body.append(cols)
    for(const block of [listBlock('改进建议',report.suggestions),listBlock('下一步',report.next_steps)])if(block)body.append(block)
  }

  async function showReport(report,raw){
    renderReport(report,raw)
    $('reportPath').hidden=true
    $('reportPath').textContent=''
    $('interviewReport').showModal()
    const markdown=buildMarkdown(report,raw)
    try{
      const res=await ctx.api('interview/report',{name:current?.position||'模拟面试',markdown})
      if(!res.ok)throw Error()
      const data=await res.json()
      $('reportPath').textContent='报告已保存到 '+data.path
      $('reportPath').hidden=false
    }catch{
      $('reportPath').textContent='报告未能自动保存到桌面，可重试或手动复制。'
      $('reportPath').hidden=false
    }
    current=null
  }

  $('interviewForm').addEventListener('submit',submit)
  $('ivCancel').onclick=()=>$('interviewSetup').close()
  $('interviewClose').onclick=()=>$('interviewSetup').close()
  for(const btn of document.querySelectorAll('[data-upload]')){
    btn.onclick=()=>$(btn.dataset.upload+'File').click()
  }
  for(const id of ['ivJd','ivResume']){
    const input=$(id+'File')
    input.onchange=async()=>{
      const file=input.files?.[0]
      input.value=''
      if(!file)return
      const button=document.querySelector(`[data-upload="${id}"]`)
      if(button)button.disabled=true
      try{
        const data=await ctx.material(file)
        const text=(data.text||'').trim()
        if(!text){ctx.toast('没有从文件读到文字，扫描版 PDF 需要先转成文字。');return}
        $(id).value=text.slice(0,4000)
        if(data.trimmed||text.length>4000)ctx.toast('文件较长，已截取前 4000 个字符。',5000)
      }catch(err){
        ctx.toast(err?.message||'文件读取失败，请换成 txt、md、pdf 或 docx。',6000)
      }finally{if(button)button.disabled=false}
    }
  }
  const closeReport=()=>{if($('interviewReport').open)$('interviewReport').close()}
  $('reportClose').onclick=closeReport
  $('reportDone').onclick=closeReport
  $('reportAgain').onclick=()=>{closeReport();openSetup()}
  $('interviewReport').addEventListener('cancel',()=>{/* native close */})

  return {
    openSetup,
    finish,
    handleEvent,
    trace,
    lost,
    busy:()=>state==='preparing'||state==='ending',
    active:()=>state==='preparing'||state==='active'||state==='ending',
  }
}
