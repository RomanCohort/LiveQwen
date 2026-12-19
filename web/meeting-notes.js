const $=id=>document.getElementById(id)
const el=(tag,text='',cls='')=>{
  const node=document.createElement(tag)
  node.textContent=text
  if(cls)node.className=cls
  return node
}
const tools={calc:'本机计算',knowledge:'内部知识库',papers:'公开论文',web:'公开网页'}
export function stamp(s){
  const pad=n=>String(Math.floor(n)).padStart(2,'0')
  return (s>=3600?pad(s/3600)+':':'')+pad((s/60)%60)+':'+pad(s%60)
}

export function notes({send,key,toast,config,getSpeaker=()=> '文昭'}){
  const docs=new Map(), index=new Map(), history=[], jobs=new Map()
  let cards=[],topic='',who,reading=false,ended=false
  let names={self:'我',typed:'我',wz:getSpeaker(),unknown:'说话人待确认'}
  const display=row=>row.label||names[row.speaker]||row.speaker||row.title
  function show(page){
    for(const b of document.querySelectorAll('[data-page]')){
      const active=b.dataset.page===page
      b.classList.toggle('active',active)
      b.setAttribute('aria-pressed',String(active))
      $(b.dataset.page).hidden=!active
    }
    if(page==='talk')$('lines').scrollTop=$('lines').scrollHeight
  }
  for(const b of document.querySelectorAll('[data-page]'))b.onclick=()=>show(b.dataset.page)
  $('addLink').onclick=()=>show('files')

  function evidence(title,text){
    $('refTitle').textContent=title
    $('refText').textContent=text
    $('evidence').showModal()
  }
  function refs(ids=[]){
    const wrap=el('span','','refs')
    for(const id of ids){
      const button=el('button',id)
      button.title='核对原文'
      button.onclick=()=>{
        const r=index.get(id)
        if(!r)return toast('资料已移除。')
        evidence(id+' · '+display(r)+(r.at!=null?' · '+stamp(r.at):''),r.text)
      }
      wrap.append(button)
    }
    return wrap
  }
  function line(row){
    if(index.has(row.id))return
    index.set(row.id,row)
    $('export').disabled=false
    $('waiting').hidden=true
    const list=$('lines'), near=list.scrollHeight-list.scrollTop-list.clientHeight<75
    const entry=el('article','','entry'+(row.speaker==='wz'?' mine':''))
    const bar=el('div','','byline'), button=el('button',display(row))
    button.dataset.speaker=row.speaker
    button.disabled=['wz','unknown'].includes(row.speaker)||ended
    if(!button.disabled)button.title='修改本场称呼'
    button.onclick=()=>{
      who=row.speaker
      $('alias').value=display(row)
      $('nameDialog').showModal()
      $('alias').select()
    }
    bar.append(button,el('span',row.id),el('time',stamp(row.at)))
    entry.append(bar,el('p',row.text))
    if(row.refs?.length)entry.append(refs(row.refs))
    const next=history.findIndex(x=>x.at>row.at)
    if(next<0){history.push(row);list.append(entry)}
    else{
      list.insertBefore(entry,list.querySelectorAll('article')[next]||null)
      history.splice(next,0,row)
    }
    if(near)list.scrollTop=list.scrollHeight
  }
  $('nameForm').onsubmit=e=>{
    e.preventDefault()
    send({type:'rename',speaker:who,name:$('alias').value})
    $('nameDialog').close()
  }

  function board(e){
    names=e.names
    for(const b of document.querySelectorAll('[data-speaker]'))
      if(b.dataset.speaker!=='wz')b.textContent=names[b.dataset.speaker]||b.dataset.speaker
    topic=e.topic
    $('topic').textContent=topic||'会议要点'
    cards=e.cards
    $('noteCount').textContent=cards.length||''
    $('board').replaceChildren()
    if(!cards.length)$('board').append(el('p','发言中的决策、任务和疑问会记录在这里。','empty'))
    for(const c of cards.slice().reverse()){
      const box=el('article','','card'), title=el('div','','cardTitle')
      title.append(el('b',c.resolved?'疑问 · 已解决':c.kind),el('span',c.id))
      box.append(title,el('p',c.text),refs(c.refs))
      $('board').append(box)
    }
    $('export').disabled=!history.length&&!cards.length
  }

  function files(){
    $('fileCount').textContent=docs.size||''
    $('fileLink').textContent=docs.size?'已添加 '+docs.size+' 份 ›':'添加资料 ›'
    $('read').disabled=!docs.size||reading||ended
    $('fileList').replaceChildren()
    for(const d of docs.values()){
      const card=el('article','','card'), title=el('div','','cardTitle')
      const peek=el('button','查看'), remove=el('button','移除')
      peek.onclick=()=>evidence(d.name,d.parts.map(x=>'['+x.id+'] '+x.text).join('\n\n'))
      remove.onclick=()=>send({type:'remove',name:d.name})
      remove.disabled=ended
      title.append(el('b',d.name),peek,remove)
      card.append(title,el('small',d.parts.length+' 段 · '+d.size+' 字'))
      $('fileList').append(card)
    }
  }
  async function importFiles(selected){
    if(ended)return
    $('pick').disabled=true
    try{
      for(const file of selected){
        if(!file.size||file.size>16*1024*1024)throw Error('每份资料需有正文，且不超过 16 MB。')
        const type=file.name.split('.').pop().toLowerCase()
        if(!/^(pdf|docx|pptx|xlsx|txt|md|csv|json)$/.test(type))throw Error('请选择支持的文档格式。')
        const res=await fetch('/material',{method:'POST',headers:{'X-Call-Key':key,'X-Document-Type':type},body:file,cache:'no-store'})
        if(!res.ok)throw Error('无法读取 '+file.name+'。请检查是否加密或仅有扫描图。')
        const {text,trimmed}=await res.json()
        if(trimmed)toast(file.name+' 仅导入前 12 万字。')
        send({type:'doc',name:file.name,text})
      }
    }catch(err){toast(err.message)}
    finally{$('pick').disabled=ended;$('filesInput').value=''}
  }
  $('pick').onclick=()=>$('filesInput').click()
  $('filesInput').onchange=e=>importFiles([...e.target.files])
  $('pick').ondragover=e=>{e.preventDefault();$('pick').classList.add('over')}
  $('pick').ondragleave=()=>$('pick').classList.remove('over')
  $('pick').ondrop=e=>{e.preventDefault();$('pick').classList.remove('over');importFiles([...e.dataTransfer.files])}
  $('read').onclick=()=>send({type:'prepare'})

  function updateTools(){
    const options=$('tool').options
    options[0].disabled=!$('internal').checked
    options[2].disabled=options[3].disabled=!$('publicSearch').checked
    if($('tool').selectedOptions[0]?.disabled)$('tool').value='calc'
    $('query').placeholder=$('tool').value==='calc'?'例如 mean(4,5,6)':'输入检索关键词'
  }
  $('publicSearch').onchange=$('internal').onchange=()=>{updateTools();config()}
  $('tool').onchange=updateTools
  updateTools()
  $('lookupForm').onsubmit=e=>{
    e.preventDefault()
    const query=$('query').value.trim()
    if(query)send({type:'lookup',tool:$('tool').value,query})
  }
  function lookup(e){
    const id=e.tool+' '+e.query
    let card=jobs.get(id)
    if(!card){
      card=el('article','','card')
      jobs.set(id,card)
    }
    $('research').prepend(card)
    $('toolCount').textContent=jobs.size
    const status={running:'查证中',cached:'本场已查',done:'已完成',cancelled:'已撤回',failed:'查证失败'}
    const tag=el('div','','cardTitle')
    tag.append(el('b',tools[e.tool]),el('span',e.automatic?getSpeaker()+'发起':'手动'),el('span',status[e.state]))
    card.replaceChildren(tag,el('p',e.query))
    if(e.id){
      index.set(e.id,{title:e.query,text:e.text})
      const detail=el('details')
      detail.append(el('summary',e.id+' · 查看工具原文'),el('p',e.text))
      card.append(detail)
    }
  }
  function receive(e){
    switch(e.type){
      case 'line':line(e);break
      case 'board':board(e);break
      case 'doc':
        docs.set(e.name,e)
        for(const part of e.parts)index.set(part.id,{...part,title:e.name})
        $('readInfo').textContent='已加入本场资料。可以直接提问或先预读。'
        files();break
      case 'removed':
        for(const p of docs.get(e.name)?.parts||[])index.delete(p.id)
        docs.delete(e.name);$('readInfo').textContent='';files();break
      case 'reading':
        reading=true;$('readInfo').textContent=getSpeaker()+'正在阅读 · '+e.done+' / '+e.total+' 段';files();break
      case 'read_done':
        reading=false
        $('readInfo').textContent=e.done===e.total?'预读完成，已整理到「要点」。':'已读 '+e.done+' / '+e.total+' 段，原文仍可用于检索。'
        files();break
      case 'lookup':lookup(e);break
      case 'ended':
        ended=true
        for(const n of document.querySelectorAll('#pick,#read,#lookupForm button,#tools input,[data-speaker]'))n.disabled=true
        files()
    }
  }

  $('export').onclick=()=>{
    const date=new Date().toLocaleString('zh-CN',{hour12:false})
    const sourceIds=new Set([...cards,...history].flatMap(c=>c.refs||[]))
    const text=['# '+(topic||getSpeaker()+'会议记录'),date,'','## 要点（自动整理，请核对原话）',
      ...cards.map(c=>'- '+c.kind+(c.resolved?'（已解决）':'')+' · '+c.text+' ['+c.refs.join(', ')+']'),
      '','## 讨论',...history.map(r=>'['+r.id+' '+stamp(r.at)+'] '+display(r)+'　'+r.text+(r.refs?.length?' ['+r.refs.join(', ')+']':'')),
      '','## 已引用资料',...[...sourceIds].filter(k=>!k.startsWith('L')).map(k=>'['+k+'] '+(index.get(k)?.title||'已移除'))].join('\n')
    const safe=text.replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('](','] (')
    const url=URL.createObjectURL(new Blob(['\ufeff',safe],{type:'text/markdown;charset=utf-8'}))
    const link=el('a')
    link.href=url
    link.download=getSpeaker()+'会议记录-'+date.replace(/[^0-9]/g,'')+'.md'
    link.click()
    setTimeout(()=>URL.revokeObjectURL(url),5000)
  }
  return {receive,show,hasWork:()=>!!(history.length||cards.length||docs.size)}
}
