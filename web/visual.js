// The model stays rigged. Sample its premultiplied render texture, not the background.
export function contours(app,PIXI){
  const shader = `
    precision highp float;
    varying vec2 vTextureCoord;
    uniform sampler2D uSampler;
    uniform vec4 inputSize;
    uniform vec4 inputClamp;
    vec2 field(vec2 uv){
      vec4 p=texture2D(uSampler,clamp(uv,inputClamp.xy,inputClamp.zw));
      return vec2(dot(p.rgb,vec3(.30,.57,.13)),p.a);
    }
    void main(){
      vec2 uv=vTextureCoord;
      vec2 d=inputSize.zw;
      vec2 x=vec2(d.x,0.),y=vec2(0.,d.y);
      vec2 c=field(uv);
      vec2 a=field(uv-x), b=field(uv+x), l=field(uv-y), r=field(uv+y);
      vec2 edge=max(abs(a-b),abs(l-r));
      edge=max(edge,abs(c-(a+b+l+r)*.25)*1.6);
      float ink=smoothstep(.045,.43,edge.x);
      float rim=smoothstep(.04,.72,edge.y);
      float halo=max(abs(field(uv-2.3*x).y-field(uv+2.3*x).y),
                     abs(field(uv-2.3*y).y-field(uv+2.3*y).y));
      float red=max(ink*.87,rim);
      vec3 rgb=vec3(.039,.004,.012)*c.y+vec3(.93,.022,.085)*red
             +vec3(.36,.003,.018)*halo+vec3(.04,.16,.16)*max(0.,field(uv+3.*x).y-c.y);
      gl_FragColor=vec4(min(rgb,vec3(1.)),max(c.y,max(red,halo*.8)));
    }`
  const effect=new PIXI.Filter(undefined,shader)
  app.stage.filterArea=app.screen
  app.stage.filters=[effect]
  return effect
}

export function terminal(canvas){
  const ctx=canvas.getContext('2d')
  const glyphs='01ABCDEF78934:<>/=+-{}[]#$%X'
  const rows=Array.from({length:160},()=>Array.from({length:132},(_,i)=>
    i%10===9?' ':glyphs[Math.floor(Math.random()*glyphs.length)]).join(''))
  let w,h
  const resize=()=>{
    w=canvas.width=canvas.clientWidth
    h=canvas.height=canvas.clientHeight
    ctx.textBaseline='top'
  }
  resize()
  new ResizeObserver(resize).observe(canvas)
  const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches
  let emblem=null, emblemShape=null
  function emblemMask(){
    if(emblem)return emblem
    const cols=34, rows=23, side=10
    const mask=document.createElement('canvas')
    mask.width=cols*side
    mask.height=rows*side
    const brush=mask.getContext('2d',{willReadFrequently:true})
    brush.fillStyle='#fff'
    // Hammer-sickle silhouette from Game Icons (Lorc, CC BY 3.0).
    const hammerSickle='M257.316 21.44C434.586 160.414 438.15 262.89 384.48 315.87l55.65 55.648c81.846-100.582 74.738-275.933-182.814-350.08zm-37.92 21.664c-16.713 4.847-34.67 7.066-50.61 6.75c-13.684-.27-25.71-1.44-34.936-6.41L21.13 156.163l55.15 55.156L231.946 55.656zm-41.29 91.85l-43.84 43.84L442 486.523c3.005 3.007 6.436 3.516 12.582 1.646s13.72-6.735 19.943-12.957s11.087-13.8 12.957-19.945c1.87-6.146 1.363-9.577-1.642-12.582L178.105 134.953zm-8.665 179.735l-40.75 37.124l50.814 50.346c59.746 49.805 126.245 53.237 182.033 29.36l-75.273-75.274c-43.74 2.716-88.647-10.463-116.823-41.557zm-58.936 45.873c-5.525 1.065-8.977 2.957-11.315 5.25c-1.957 1.922-3.25 4.556-4.25 7.564l55.19 52.844c5.467-1.007 9.262-2.795 11.278-4.687c1.997-1.872 3.096-3.863 3.096-7.53l-54-53.44zm-24.72 30.314L30.16 441.562c-16.737 27 14.694 61.2 51.094 44.66l51.53-50.28l-47-45.063v-.003z'
    emblemShape=new Path2D(hammerSickle)
    brush.scale(mask.width/512,mask.height/512)
    brush.fill(emblemShape)
    const pixels=brush.getImageData(0,0,mask.width,mask.height).data
    const raw=Array.from({length:rows},(_,r)=>Array.from({length:cols},(_,c)=>{
      const i=((r*side+side/2)*mask.width+c*side+side/2)*4+3
      return pixels[i]>24
    }))
    emblem=raw.map((row,r)=>row.map((_,c)=>
      raw.slice(Math.max(0,r-1),r+2).some(line=>line.slice(Math.max(0,c-1),c+2).some(Boolean))))
    return emblem
  }
  let flow=null
  function drawFlow(now){
    const code='0101{}/<>[]#=+01'
    if(!flow)flow=Array.from({length:240},()=>Array.from({length:200},()=>
      code[Math.floor(Math.random()*code.length)]).join(''))
    const step=9, cols=34, rows=23, mask=emblemMask()
    const off=reduced?0:Math.floor(now/18)
    ctx.save()
    ctx.font='10px Consolas, monospace'
    const advance=ctx.measureText('0').width
    const left=w-18-cols*advance, top=Math.max(124,h*.225)
    const tick=reduced?0:Math.floor(now/240)
    if(w>=760){
      // Let the broad streams flow around the silhouette, then fill it with
      // the finer stream using the same scrolling characters.
      ctx.save()
      ctx.globalCompositeOperation='destination-out'
      ctx.translate(left,top)
      ctx.scale(cols*advance/512,rows*step/512)
      ctx.fill(emblemShape)
      ctx.restore()
    }
    for(let i=0;i<h/step+3;i++){
      const j=(i+Math.floor(off/step))%flow.length
      const line=flow[j], y=step*i-(off%step), x0=-j%7*37
      ctx.fillStyle=j%8===0?'rgba(189,16,49,.10)':'rgba(126,9,34,.08)'
      ctx.fillText(line,x0,y)
    }
    if(w<760){ctx.restore();return}
    ctx.font='bold 10px Consolas, monospace'
    ctx.shadowColor='rgba(255,28,62,.9)'
    ctx.shadowBlur=2
    for(let i=0;i<h/step+3;i++){
      const j=(i+Math.floor(off/step))%flow.length
      const line=flow[j], y=step*i-(off%step), x0=-j%7*37
      const my=Math.floor((y+step/2-top)/step)
      if(my<0||my>=rows)continue
      for(let k=0;k<line.length;k++){
        const x=x0+k*advance
        if(x+advance<left||x>left+cols*advance)continue
        const mc=Math.floor((x+advance/2-left)/advance)
        if(mc<0||mc>=cols||!mask[my][mc])continue
        const hot=(k*17+my*31+tick)%23===0
        ctx.fillStyle=hot?'rgba(255,234,198,1)':'rgba(255,154,168,1)'
        ctx.fillText(line[k],x,y)
      }
    }
    ctx.restore()
  }
  function draw(){
    if(document.hidden||canvas.hidden)return
    const now=performance.now()
    ctx.clearRect(0,0,w,h)
    const step=22
    // Slow background feed plus a brighter, faster foreground layer.
    const back=reduced?0:Math.floor(now/24)
    ctx.font='13px Consolas, monospace'
    for(let i=0;i<h/step+3;i++){
      const j=(i+Math.floor(back/step))%rows.length
      const y=step*i-(back%step)
      ctx.fillStyle=j%7===0?'rgba(231,26,61,.68)':'rgba(157,13,43,.58)'
      for(let x=-j%5*34;x<w;x+=910)ctx.fillText(rows[j],x,y)
    }
    if(!reduced){
      const front=Math.floor(now/13)
      ctx.font='bold 15px Consolas, monospace'
      for(let i=0;i<h/step+3;i++){
        const j=(i*3+Math.floor(front/step)*3+2)%rows.length
        const y=step*i-(front%step)-3
        ctx.fillStyle=j%5===0?'rgba(255,116,89,.92)':j%2===0?'rgba(255,50,80,.88)':'rgba(222,28,57,.76)'
        for(let x=-j%4*42;x<w;x+=760)ctx.fillText(rows[j],x,y)
      }
    }
    drawFlow(now)
    if(reduced)return
    // A moving red scan band briefly makes the character stream glow.
    const sweep=h+100-((now*.09)%(h+200))
    const glow=ctx.createLinearGradient(0,sweep-42,0,sweep+42)
    glow.addColorStop(0,'rgba(255,24,54,0)')
    glow.addColorStop(.5,'rgba(255,50,79,.18)')
    glow.addColorStop(1,'rgba(255,24,54,0)')
    ctx.fillStyle=glow
    ctx.fillRect(0,sweep-42,w,84)
    const trace=ctx.createLinearGradient(0,sweep-1,0,sweep+1)
    trace.addColorStop(0,'rgba(255,90,105,0)')
    trace.addColorStop(.5,'rgba(255,180,170,.48)')
    trace.addColorStop(1,'rgba(255,90,105,0)')
    ctx.fillStyle=trace
    ctx.fillRect(0,sweep-1,w,2)
  }
  draw()
  if(!reduced)setInterval(draw,50)
  else new ResizeObserver(draw).observe(canvas)
}

const chats=new Map()
export function showCharacter(avatar,labels){
  const $=id=>document.getElementById(id)
  const root=document.documentElement, id=$('character').value, red=id==='changzheng'
  const background=$('background').value, code=background==='code'
  const qwen=id==='qwen', title=$('character').selectedOptions[0].textContent
  const name=id==='caicai'?'菜菜':title
  const service=root.dataset.service==='1'&&id==='caicai'
  const messages=$('messages')
  chats.set(root.dataset.character,{lines:[...messages.querySelectorAll('.bubble')],draft:$('draft').value})
  root.dataset.character=id
  root.dataset.background=background
  document.title=service?'菜菜 · 数字客服':title+' · 语音通话'
  document.querySelector('meta[name=theme-color]').content=code?'#090507':background==='black'?'#000000':'#f3efdd'
  document.querySelector('h1').textContent=service?'菜菜':title
  document.querySelector('.unit').hidden=!red
  $('cup').hidden=red||qwen
  $('code').hidden=!code
  $('sunroom').hidden=code||background==='black'
  avatar.select(id,$('avatar')).catch(avatar.onError)
  $('avatar').setAttribute('aria-label',name+'的 Live2D 形象')
  labels.thinking=name+'在想'
  labels.speaking=name+'在说话'
  const chat=chats.get(id)
  messages.replaceChildren($('empty'),...(chat?.lines||[]))
  $('empty').textContent=service?'可以接通后直接说话，也可以在这里打字。对话会自动整理成客服记录。':'可以在这里打字，'+name+'会用语音回复。'
  $('empty').hidden=!!chat?.lines.length
  $('draft').value=chat?.draft||''
  $('draft').placeholder=service?'和菜菜说说你的需求…':'和'+name+'说点什么…'
  const actions=qwen ? [['wave','挥手'],['fan','摇扇'],['star','星星眼'],['question','问号']]
                     : [['peace','比耶'],['tea','喝奶茶'],['star','星星眼'],['love','爱心眼']]
  const buttons=$('gestures').querySelectorAll('button')
  actions.forEach(([pose,text],i)=>{
    buttons[i+2].dataset.pose=pose
    buttons[i+2].textContent=text
  })
  $('gestureTip').textContent=qwen?'也可以直接说“大小姐，挥挥手”。':'也可以直接说“'+(red?'征酱':'菜菜')+'，比个耶”。'
  messages.scrollTop=messages.scrollHeight
}
