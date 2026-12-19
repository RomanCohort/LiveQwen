"""Opt-in browser integration test. Use only a synthetic spoken WAV fixture, never a physical mic."""
import asyncio
import base64
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preferences
from launcher import Host, BASE
from playwright.async_api import async_playwright
from voices import prepare

HOOK = """() => {
  const log = window.events = []
  window.tracks = []
  const original = WebSocket.prototype.send
  window.upBytes = 0
  window.tStart = performance.now()
  window.record = (name,...values) => log.push([Math.round(performance.now()-tStart),name,...values])
  WebSocket.prototype.send=function(data){
    if (typeof data === 'string'){
      const e = JSON.parse(data)
      record('send', e.type, e.turn, e.segment)
    } else window.upBytes+=data.byteLength
    return original.call(this,data)
  }
  const create = AudioContext.prototype.createBufferSource
  AudioContext.prototype.createBufferSource=function(){
    const src = create.call(this)
    const start = src.start.bind(src)
    src.start=(...args)=>{
      if(src.buffer?.sampleRate===24000){
        const offset=src.buffer.getChannelData(0).findIndex(x=>Math.abs(x)>.012)
        const {contextTime,performanceTime}=this.getOutputTimestamp()
        const rate=src.playbackRate?.value||1
        const onset=performanceTime+(args[0]-contextTime+offset/(24000*rate))*1000-tStart
        record('play',Math.round(args[0]*1000),src.buffer.length,offset>=0?Math.round(onset):null)
      }
      return start(...args)
    }
    return src
  }
  document.addEventListener('DOMContentLoaded',()=>{
    new MutationObserver(()=>{
      record('state',document.body.dataset.state)
    }).observe(document.body,{attributes:true,attributeFilter:['data-state']})
  })
  navigator.mediaDevices.getUserMedia=async()=>{
    record('capture')
    const ctx=window.inputCtx=new AudioContext({sampleRate:48000})
    const dest=ctx.createMediaStreamDestination()
    // Synthetic audio has no physical echo path. Exercise the AEC-confirmed branch.
    dest.stream.getAudioTracks()[0].getSettings=()=>({echoCancellation:true})
    window.tracks.push(...dest.stream.getTracks())
    await ctx.resume()
    window.inject=async(data)=>{
      const arr=Uint8Array.from(atob(data),v=>v.charCodeAt(0))
      const buf=await ctx.decodeAudioData(arr.buffer)
      const src=ctx.createBufferSource()
      src.buffer=buf
      src.connect(dest)
      src.start()
      record('inject', Math.round(buf.duration*1000))
    }
    return dest.stream
  }
}"""

RIG = """;(() => {
  const factory=window.PIXI.live2d.Live2DModel
  const original=factory.from.bind(factory)
  factory.from=async(...args)=>{
    const model=await original(...args)
    const core=model.internalModel.coreModel
    const ids=Array.from(core._model.parameters.ids)
    const write=core.setParameterValueByIndex.bind(core)
    const traces=window.rig={mouth:[],peace:[]}
    core.setParameterValueByIndex=function(i,value,...rest){
      const name=ids[i]==='ParamMouthOpenY'?'mouth':ids[i]==='Param108'?'peace':null
      if(name)traces[name].push([Math.round(performance.now()-window.tStart),value])
      return write(i,value,...rest)
    }
    return model
  }
})();"""


async def rig_probe(page):
    script=(BASE/'public/call.js').read_text(encoding='utf8')
    await page.route('**/call.js',lambda route:route.fulfill(
        content_type='application/javascript',body=RIG+'\n'+script))


async def check(asr="local"):
    host = Host()
    data = base64.b64encode((prepare()/"10.wav").read_bytes()).decode()
    followup = base64.b64encode((prepare()/"8.wav").read_bytes()).decode()
    url = await host.open()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=[
                "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader","--mute-audio",
                "--autoplay-policy=no-user-gesture-required","--disable-background-timer-throttling"
            ])
            page = await browser.new_page(viewport={"width":780, "height":620})
            page.set_default_timeout(38000)
            await page.route("**/voiceprint",lambda route:route.fulfill(status=200,body="null",content_type="application/json"))
            await page.route("**/preferences",lambda route:route.fulfill(status=200,json={"asr":asr}))
            await page.route("**/save",lambda route:route.fulfill(status=204))
            await rig_probe(page)
            errors=[]
            page.on("pageerror",lambda e: errors.append(str(e)[:200]))
            page.on("console",lambda m: print(m.type,m.text[:200],flush=True) if m.type in ("warning","error") else None)
            page.on("response",lambda r:print("speaker",r.status,flush=True) if r.url.endswith("/speaker") else None)
            page.on("response", lambda r: print("http failure",r.status,r.url.split("/")[-1][:36]) if r.status>=400 else None)
            await page.add_init_script("("+HOOK+")()")
            await page.goto(url, wait_until="load")
            try:
                await page.locator("#dot.good").wait_for()
                assert await page.evaluate("tracks.length") == 0
                await page.wait_for_function("window.rig?.mouth.length>1")
                print("connected",round(await page.evaluate("performance.now()")),flush=True)
                await page.screenshot(path=BASE/'.runtime/ready.png')
                await page.locator("#call").click()
                await page.locator('body[data-state="listening"]').wait_for(state="attached")
                print('mic ready',flush=True)
                await page.evaluate("""([first,next])=>{
                  const watcher=new MutationObserver(()=>{
                    if(document.body.dataset.state==='speaking'){
                      watcher.disconnect()
                      setTimeout(()=>inject(next),120)
                    }
                  })
                  watcher.observe(document.body,{attributes:true,attributeFilter:['data-state']})
                  return inject(first)
                }""",[data,followup])
                await page.wait_for_function("events.some(row=>row[2]==='interrupt'&&row[3]===1)")
                await page.wait_for_function("events.filter(row=>row[2]==='end').length>=2")
                await page.wait_for_function("rig.mouth.some(([at,v])=>v>.06&&at>events.find(r=>r[2]==='end'&&r[3]===2)[0])")
                await page.screenshot(path=BASE/'.runtime/speaking.png')
                timing_text=await page.locator('#timing').inner_text()
                assert '已录音' in timing_text and '提交到首段语音' in timing_text
                print('timing',timing_text,flush=True)
                await page.wait_for_function("events.some(row=>row[2]==='played'&&row[3]===2)")
                await page.locator('body[data-state="listening"]').wait_for(state="attached")
                await page.wait_for_function("rig.mouth.at(-1)[1]===0")
                assert not await page.evaluate("""events.some(row=>row[2]==='played'&&row[3]===1&&
                    row[0]>events.find(r=>r[2]==='interrupt')[0])""")
                print("mouth",await page.evaluate("""()=>{
                  const e=events.find(r=>r[2]==='end'&&r[3]===2)[0]
                  const first=events.find(r=>r[1]==='play'&&r[0]>e&&r[4]!=null)[4]
                  const opened=rig.mouth.find(([at,v])=>at>e&&v>.06)[0]
                  const played=events.filter(r=>r[2]==='played'&&r[3]===2).at(-1)[0]
                  const shut=rig.mouth.find(([at,v])=>at>=played&&v===0)?.[0]
                  const frames=new Set(rig.mouth.filter(([at])=>at>=first&&at<=played).map(r=>r[0]))
                  return {peak:Math.max(...rig.mouth.map(r=>r[1])),onsetMs:opened-first,
                    closeMs:shut==null?null:shut-played,renderFps:Math.round(frames.size*1000/(played-first))}
                }"""))
                await page.locator('#mute').click()
                assert await page.evaluate("tracks.every(t=>!t.enabled)")
                assert await page.evaluate("document.body.dataset.state==='idle'")
                await page.locator('#mute').click()
                assert await page.evaluate("tracks.every(t=>t.enabled)")
                assert await page.evaluate("document.body.dataset.state==='listening'")
                await page.locator('#chatBtn').click()
                await page.screenshot(path=BASE/'.runtime/chat.png')
                await page.locator('#close').click()
                await asyncio.wait_for(host.active.close(),8)
                await page.locator('#dot.off').wait_for()
                assert await page.evaluate("tracks.length===1&&tracks[0].readyState==='ended'")
                await page.locator('#dot.good').wait_for()
                assert await page.evaluate("tracks.length===1&&document.body.dataset.state==='idle'")
                assert await page.locator('.divider').count()==1
                await page.locator('#call').click()
                await page.locator('body[data-state="listening"]').wait_for(state="attached")
                assert await page.evaluate("tracks.length===2&&tracks[1].readyState==='live'")
                await page.locator('#call').click()
                await page.locator('body[data-state="idle"]').wait_for(state="attached")
                assert await page.evaluate("tracks.every(t=>t.readyState==='ended')")
                assert not errors
                print("PASS: synthetic mic, STT, barge, response, mouth, playout, mute, drop, reconnect & hangup")
            except Exception as exc:
                print(type(exc).__name__,str(exc)[:180])
                await page.screenshot(path=BASE/'.runtime/failure.png')
                raise
            finally:
                print("errors",errors,"ui",(await page.locator('body').inner_text())[:250])
                print("audio bytes sent",await page.evaluate("upBytes"))
                events=await page.evaluate("events")
                print([x for x in events if x[1]!='play'][-55:],flush=True)
                (BASE/'.runtime/browser-events.json').write_text(json.dumps(events))
                await browser.close()
    finally:
        await host.close()


async def edge_fallback():
    """Edge, actual services, isolated preferences. No real capture, even on test failure."""
    with tempfile.TemporaryDirectory() as tmp, patch.object(preferences,'PATH',Path(tmp)/'test.bin'):
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel="msedge",headless=True,args=[
                "--use-fake-device-for-media-stream","--mute-audio","--enable-unsafe-swiftshader"
            ])
            errors=[]
            note="我最喜欢喝茉莉花茶。"
            for restart in (False,True):
                host=Host()
                url=await host.open()
                try:
                    page=await browser.new_page(viewport={"width":1050,"height":820})
                    page.on("pageerror",lambda e:errors.append(str(e)[:120]))
                    page.set_default_timeout(48000)
                    await rig_probe(page)
                    await page.add_init_script("""window.tStart=performance.now();window.attempts=0;
                      navigator.mediaDevices.getUserMedia=async()=>{
                        window.attempts++;throw new DOMException('Test denial','NotAllowedError')
                      }""")
                    await page.goto(url)
                    await page.wait_for_function("window.rig?.mouth.length>2")
                    await page.locator('#dot.good').wait_for()
                    assert await page.evaluate("attempts===0&&!location.hash")
                    await page.locator('#settingsBtn').click()
                    if not restart:
                        assert not await page.locator('#memory').is_checked()
                        await page.locator('#memory').check()
                        await page.locator('#expressive').check()
                        await page.locator('#notes').fill(note)
                        await page.locator('#zoom').evaluate("e=>{e.value='97';e.dispatchEvent(new Event('input',{bubbles:true}))}")
                        await page.locator('#gestures [data-pose=peace]').click()
                        await page.wait_for_function("rig.peace.some(r=>r[1]>.9)")
                        await page.wait_for_timeout(650)
                        assert preferences.load().get('notes')==note
                        assert note.encode() not in preferences.PATH.read_bytes()
                        print('PASS Edge: real rig, saved settings isolated & encrypted',flush=True)
                        continue
                    assert await page.locator('#notes').input_value()==note
                    assert await page.locator('#expressive').is_checked()
                    assert await page.locator('#zoom').input_value()=='97'
                    await page.locator('#close').click()
                    await page.locator('#call').click()
                    await page.locator('#draft').wait_for()
                    assert await page.evaluate("attempts===1")
                    assert await page.locator('#mute').get_attribute('aria-label')=='重试麦克风'
                    await page.locator('#draft').fill('长征，我最喜欢喝什么茶？请比个耶。')
                    await page.locator('#send').click()
                    await page.wait_for_function("rig.peace.some(r=>r[1]>.85)")
                    await page.wait_for_function("document.querySelectorAll('.bubble').length>=2 || document.querySelector('#stop').disabled")
                    await page.wait_for_function("document.querySelector('#stop').disabled")
                    print("Edge playout",await page.evaluate("""()=>({
                      count:rig.mouth.length,peak:Math.max(...rig.mouth.map(r=>r[1])),
                      messages:document.querySelectorAll('.bubble').length,
                      notice:document.querySelector('#notice').textContent,
                      state:document.body.dataset.state
                    })"""),"errors",errors,flush=True)
                    assert await page.evaluate("rig.mouth.some(r=>r[1]>.05)")
                    assert await page.evaluate("document.body.dataset.state==='idle'")
                    text=await page.locator('#messages .bubble:not(.user)').last.inner_text()
                    print('PASS Edge: denied mic, typed response, motion and lip sync. Note recalled:', '茉莉' in text,flush=True)
                    await page.locator('#close').click()
                    first=host.active
                    await asyncio.wait_for(first.close(),8)
                    await page.locator('#dot.off').wait_for()
                    await page.locator('#dot.good').wait_for()
                    assert host.active is not None and host.active is not first
                    assert await page.evaluate("attempts===1")
                    assert await page.locator('#call').get_attribute('aria-label')=='开始通话'
                    await page.locator('#settingsBtn').click()
                    async with page.expect_response(lambda r:r.url.endswith('/save') and r.status==204):
                        await page.locator('#erase').click()
                    assert preferences.load()['notes']=='' and not preferences.load()['memory']
                    print('PASS Edge: settings restored, reconnect without mic, note deletion',flush=True)
                finally:
                    await page.close()
                    await host.close()
            await browser.close()
            assert not errors, errors


async def offline_recovery():
    """Local protocol double. The first reply stalls and its frames arrive one turn late."""
    fake = """
import json,sys,struct
def write(kind,**fields):
    body=b'J'+json.dumps(dict(type=kind,**fields)).encode()
    sys.stdout.buffer.write(struct.pack('!I',len(body))+body)
    sys.stdout.buffer.flush()
write('ready',services=dict(asr=True,tts=True,occamy=True))
while header:=sys.stdin.buffer.read(4):
    data=sys.stdin.buffer.read(struct.unpack('!I',header)[0])
    if data[:1]!=b'J':continue
    event=json.loads(data[1:])
    if event['type']!='text':continue
    tid=event['turn']
    write('asr',turn=tid,text=event['text'])
    if tid==2:
        for n,text in [(1,'STALE'),(2,'RECOVERED')]:
            write('segment',turn=n,segment=1,text=text,pose='nod')
            write('segment_end',turn=n,segment=1,silent=True)
            write('done',turn=n)
"""
    host=Host(worker=[sys.executable,"-s","-E","-u","-c",fake])
    url=await host.open()
    try:
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(headless=True,args=[
                "--use-fake-device-for-media-stream","--mute-audio","--enable-unsafe-swiftshader"])
            page=await browser.new_page(viewport={"width":800,"height":610})
            page.set_default_timeout(38000)
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)[:120]))
            await page.route("**/voiceprint",lambda route:route.fulfill(status=200,body="null",content_type="application/json"))
            await page.add_init_script("("+HOOK+")();Object.defineProperty(document,'hidden',{value:true})")
            await page.route("**/preferences",lambda route:route.fulfill(status=200,json={}))
            await page.route("**/save",lambda route:route.fulfill(status=204))
            await page.goto(url)
            await page.locator("#dot.good").wait_for()
            await page.locator("#chatBtn").click()
            async def submit(text):
                await page.locator("#draft").fill(text)
                await page.locator("#send").click()
            await submit("等候超时")
            await page.wait_for_function("events.some(r=>r[2]==='interrupt'&&r[3]===1)")
            assert '等待太久' in await page.locator('#notice').inner_text()
            await submit("断音后保留文字")
            await page.wait_for_function("events.some(r=>r[2]==='played'&&r[3]===2)")
            messages=await page.locator('#messages').inner_text()
            assert 'RECOVERED' in messages and 'STALE' not in messages
            await submit("手动结束")
            await page.wait_for_function("document.body.dataset.state==='thinking'")
            await page.locator('#close').click()
            await page.keyboard.press("Space")
            await page.wait_for_function("events.some(r=>r[2]==='interrupt'&&r[3]===3)")
            assert await page.evaluate("tracks.length===0&&document.body.dataset.state==='idle'")
            good=host.worker
            host.worker=[sys.executable,"-s","-E","-c","pass"]
            await asyncio.wait_for(host.active.close(),8)
            await page.wait_for_function("document.querySelector('#connection').textContent==='等待重连 3/6'")
            host.worker=good
            await page.locator('#dot.good').wait_for()
            assert await page.evaluate("tracks.length===0&&document.body.dataset.state==='idle'")
            assert await page.locator('.divider').count()==1
            assert not errors,errors
            print("PASS: timeout, stale frames, text fallback, space, two failed reconnects then recovery, no mic")
            await browser.close()
    finally:
        await host.close()


async def characters():
    """Real Pipecat roles, switching during TTS, separate histories and encrypted restart."""
    with tempfile.TemporaryDirectory() as tmp, patch.object(preferences,'PATH',Path(tmp)/'test.bin'):
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel='msedge',headless=True,args=[
                '--mute-audio','--use-fake-device-for-media-stream','--enable-unsafe-swiftshader',
                '--autoplay-policy=no-user-gesture-required'])
            errors=[]
            for restart in (False,True):
                host=Host()
                url=await host.open()
                page=await browser.new_page(viewport={'width':930,'height':700})
                page.set_default_timeout(50000)
                page.on('pageerror',lambda e:errors.append(str(e)[:100]))
                await page.add_init_script('('+HOOK+')()')
                try:
                    await page.goto(url)
                    await page.wait_for_function("!document.querySelector('#character').disabled")
                    await page.locator('#dot.good').wait_for()
                    if restart:
                        assert await page.locator('h1').inner_text()=='菜菜女仆'
                        assert await page.locator('#character').input_value()=='caicai'
                        assert await page.locator('#background').input_value()=='black'
                        assert not await page.locator('.bubble').count()
                        print('PASS saved character, no persisted chat')
                        continue
                    await page.wait_for_function("document.querySelector('#avatar').width>=900")
                    await page.wait_for_timeout(650)
                    await page.screenshot(path=BASE/'.runtime/changzheng-mode.png')
                    assert await page.locator('h1').inner_text()=='长征'
                    async def ask(query):
                        await page.locator('#draft').fill(query)
                        await page.locator('#send').click()
                        await page.wait_for_function("document.body.dataset.state==='speaking'")
                    role=page.locator('#character')
                    await page.locator('#chatBtn').click()
                    await ask('请先说出你的完整名字，再讲一个三句话的小故事。')
                    await role.select_option('caicai')
                    await page.wait_for_function("events.some(r=>r[2]==='interrupt'&&r[3]===1)")
                    assert not await page.locator('.bubble').count()
                    assert await page.locator('#subtitle').is_hidden()
                    assert await page.locator('#code').is_visible()
                    assert await page.locator('#sunroom').is_hidden()
                    await page.locator('#settingsBtn').click()
                    await page.locator('#background').select_option('regular')
                    await page.locator('#close').click()
                    assert await page.locator('#code').is_hidden()
                    assert await page.locator('#sunroom').is_visible()
                    await page.wait_for_timeout(650)
                    await page.screenshot(path=BASE/'.runtime/caicai-mode.png')
                    await page.locator('#chatBtn').click()
                    await ask('你叫什么名字？只说你的名字。')
                    await page.wait_for_function("events.some(r=>r[2]==='played'&&r[3]===2)")
                    await page.wait_for_function("document.body.dataset.state==='idle'")
                    reply=await page.locator('.bubble:not(.user)').last.inner_text()
                    print('caicai',reply,flush=True)
                    assert '菜菜' in reply
                    await page.locator('#draft').fill('茶点')
                    await role.select_option('changzheng')
                    assert await page.locator('#draft').input_value()==''
                    assert '小故事' in await page.locator('#messages').inner_text()
                    assert '菜菜' not in await page.locator('#messages').inner_text()
                    await ask('先别讲故事，告诉我你的完整名字，只说名字。')
                    await page.wait_for_function("events.some(r=>r[2]==='played'&&r[3]===3)")
                    await page.wait_for_function("document.body.dataset.state==='idle'")
                    reply=await page.locator('.bubble:not(.user)').last.inner_text()
                    print('changzheng',reply,flush=True)
                    assert '长征' in reply
                    await role.select_option('caicai')
                    assert await page.locator('#draft').input_value()=='茶点'
                    await page.locator('#settingsBtn').click()
                    await page.locator('#model').select_option('qwen4')
                    await page.locator('#background').select_option('black')
                    await page.locator('#close').click()
                    await role.select_option('qwen')
                    assert await page.locator('h1').inner_text()=='Qwen大小姐'
                    assert await page.locator('#code').is_hidden()
                    assert await page.locator('#sunroom').is_hidden()
                    assert await page.evaluate("document.documentElement.dataset.background==='black'")
                    actions=await page.locator('#gestures button').all_inner_texts()
                    assert actions[2:]==['挥手','摇扇','星星眼','问号'],actions
                    assert not await page.locator('.bubble').count()
                    await page.locator('#chatBtn').click()
                    await ask('你叫什么名字？只说你的名字。')
                    await page.wait_for_function("events.some(r=>r[2]==='played'&&r[3]===4)")
                    await page.wait_for_function("document.body.dataset.state==='idle'")
                    reply=await page.locator('.bubble:not(.user)').last.inner_text()
                    print('qwen',reply,flush=True)
                    assert '文昭' in reply
                    await page.screenshot(path=BASE/'.runtime/qwen-mode.png')
                    await page.locator('#draft').fill('预算')
                    await role.select_option('caicai')
                    assert await page.locator('#draft').input_value()=='茶点'
                    assert '文昭' not in await page.locator('#messages').inner_text()
                    assert not await page.evaluate("""events.some(r=>r[2]==='played'&&r[3]===1&&
                        r[0]>events.find(q=>q[2]==='interrupt')[0])""")
                    assert await page.evaluate('tracks.length===0')
                    await page.wait_for_timeout(500)
                    assert preferences.load()['character']=='caicai'
                    print('PASS three characters, separate chats and live switch',flush=True)
                finally:
                    # Close the session before tearing down the Edge network process.
                    await host.close()
                    await page.close()
            assert not errors,errors
            await browser.close()


if __name__ == "__main__":
    if "--characters" in sys.argv:
        asyncio.run(characters())
    elif "--offline" in sys.argv:
        asyncio.run(offline_recovery())
    elif "--edge" in sys.argv:
        asyncio.run(edge_fallback())
    elif "--whisper" in sys.argv:
        asyncio.run(check("whisper"))
    else:
        asyncio.run(check())
