"""Opt-in Edge QA. Synthetic streams only; never presses on the physical mic or WASAPI."""
import asyncio
import base64
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from playwright.async_api import async_playwright

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE), str(BASE/".venv/Lib/site-packages")]
import preferences
from launcher import Host

HOOK = """(()=>{
 const active=window.testStreams={}
 const make=async label=>{
   const ctx=new AudioContext({sampleRate:48000}),out=ctx.createMediaStreamDestination()
   await ctx.resume()
   active[label]={ctx,out}
   return out.stream
 }
 navigator.mediaDevices.getUserMedia=constraints=>constraints.audio?.deviceId?.exact==='qa-in'?
   Promise.resolve(window.bus.clone()):make('mic')
 navigator.mediaDevices.getDisplayMedia=()=>make('tab')
 window.inject=async([a,label])=>{
   const {ctx,out}=active[label]
   const b=await ctx.decodeAudioData(Uint8Array.from(atob(a),c=>c.charCodeAt(0)).buffer)
   const s=ctx.createBufferSource()
   s.buffer=b;s.connect(out);s.start()
 }
 window.played=0
 const start=AudioBufferSourceNode.prototype.start
 AudioBufferSourceNode.prototype.start=function(...args){
   if(this.buffer?.sampleRate===24000)window.played++
   return start.apply(this,args)
 }
})()"""

MIX = """(()=>{
 navigator.mediaDevices.enumerateDevices=async()=>[
   {kind:'audiooutput',deviceId:'qa-out',label:'QA virtual output',groupId:'out'},
   {kind:'audioinput',deviceId:'qa-in',label:'QA virtual input',groupId:'in'}]
 HTMLMediaElement.prototype.setSinkId=async function(sink){
   if(sink!=='qa-out')throw Error('unexpected QA destination')
   window.bus=this.srcObject
   const ctx=new AudioContext(),analyzer=ctx.createAnalyser()
   ctx.createMediaStreamSource(bus).connect(analyzer)
   window.peak=0
   const samples=new Float32Array(1024)
   const timer=setInterval(()=>{
     if(!bus.active){clearInterval(timer);return}
     analyzer.getFloatTimeDomainData(samples)
     window.peak=Math.max(peak,...samples)
   },25)
 }
 window.beep=async label=>{
   const {ctx,out}=testStreams[label]
   const src=ctx.createOscillator(),g=ctx.createGain()
   g.gain.value=.125
   src.connect(g).connect(out)
   src.start();src.stop(ctx.currentTime+.42)
   await new Promise(r=>setTimeout(r,650))
   return window.peak
 }
})()"""


async def mixing(page,shot):
    await page.click('[data-source=online]')
    await page.select_option('#remoteSource','tab')
    await page.click('#gearBtn')
    await page.click('#devices')
    await page.select_option('#mixDevice','qa-out')
    await page.click('#testPair')
    await page.wait_for_function("!document.getElementById('testPair').disabled")
    await shot('routing')
    assert '成功' in await page.locator('#testResult').text_content()
    await page.click('#options .close')
    await page.select_option('#mode','named')
    await page.click('#start')
    await page.locator('body[data-session=live]').wait_for()
    await page.wait_for_timeout(350)
    remote=await page.evaluate("beep('tab')")
    mic=await page.evaluate("beep('mic')")
    assert remote<.001 and mic>.09,(remote,mic)
    await page.click('#micBtn')
    await page.evaluate("peak=0")
    muted=await page.evaluate("beep('mic')")
    assert muted<.001,muted
    await page.fill('#message','你叫什么名字？只说名字。')
    await page.click('[value=ask]')
    await page.wait_for_selector('.entry.mine',timeout=80000)
    voice=await page.evaluate("peak")
    print('mix peaks (remote, mic, mute, wenzhao)',remote,mic,muted,voice,flush=True)
    assert voice>.001
    await page.click('#end')
    await page.wait_for_function("!bus.active")


async def upload(page):
    await page.click('[data-page=files]')
    await page.locator('#filesInput').set_input_files({
        'name':'排期.md', 'mimeType':'text/markdown',
        'buffer':'项目原计划周三上午十点交付初稿，十一点再审阅。审阅必须以初稿为依据，不能提前。'.encode()})
    await page.wait_for_selector('#fileList .card')
    await page.click('#read')
    await page.wait_for_function("document.getElementById('readInfo').textContent.includes('预读完成')")
    await page.click('[data-page=notes]')
    assert await page.locator('#board .card').count()
    await page.locator('#board .refs button').first.click()
    assert '初稿' in await page.locator('#refText').inner_text()
    await page.click('#evidence .close')
    await page.click('[data-page=talk]')


async def discussion(page, shot):
    await page.wait_for_selector('#health.ok')
    await upload(page)
    await page.click('[data-source=text]')
    await page.click('#start')
    await page.wait_for_selector('body[data-session=live]')
    now=time.monotonic()
    await page.fill('#message','今天先简单聊一聊。')
    await page.click('[value=note]')
    await page.wait_for_timeout(1800)
    assert not await page.locator('#caption').is_visible()
    await page.fill('#message','那就这么决定了，周三上午十点交初稿，九点就要审完这份初稿。')
    await page.click('[value=note]')
    await page.wait_for_selector('#caption:visible')
    print('autonomous first speech',round(time.monotonic()-now-1.8,2),flush=True)
    await shot('speech')
    await page.wait_for_selector('.entry.mine')
    reply=await page.locator('.entry.mine p').last.inner_text()
    print('reply',reply,flush=True)
    assert any(i in reply for i in ('时间','早','顺序','冲突','初稿','审','十点','9点'))
    assert await page.evaluate('window.played>0')
    await page.select_option('#mode','named')
    await page.fill('#message','文昭，你是谁？只说你的名字。')
    now=time.monotonic()
    await page.click('[value=note]')
    await page.wait_for_selector('#caption:visible')
    print('direct first speech',round(time.monotonic()-now,2),flush=True)
    await page.wait_for_function("document.querySelectorAll('.entry.mine').length===2")
    assert '文昭' in await page.locator('.entry.mine p').last.inner_text()
    await shot('talk')
    await page.click('[data-page=notes]')
    await shot('board')
    await page.click('#end')
    async with page.expect_download() as download:
        await page.click('#export')
    path = await (await download.value).path()
    assert '初稿' in path.read_text(encoding='utf-8-sig')
    assert not await page.evaluate('Object.keys(testStreams).length')


async def dual(page, shot):
    async def inject(i,label='mic'):
        data=(BASE/f'.runtime/fixtures/{i}.wav').read_bytes()
        await page.evaluate('input=>window.inject(input)',[base64.b64encode(data).decode(),label])

    await page.click('[data-source=online]')
    await shot('online')
    await page.select_option('#mode','silent')
    await page.select_option('#remoteSource','tab')
    await page.click('#start')
    await page.locator('body[data-session=live]').wait_for()
    await inject(8)
    await page.wait_for_timeout(800)
    await inject(9,'tab')
    await page.wait_for_function("document.querySelectorAll('.entry').length>=2",timeout=25000)
    text=await page.locator('#lines').inner_text()
    assert '现场A' in text and '远端A' in text and '介绍自己' in text and '能听见' in text,text
    assert not await page.locator('.entry.mine').count()
    print('dual input',text.splitlines(),flush=True)
    await shot('live')
    await page.locator('[data-speaker="现场A"]').first.click()
    await page.fill('#alias','测试甲')
    await page.click('#nameForm button')
    await page.wait_for_function("document.querySelector('#lines').innerText.includes('测试甲')")
    await page.click('#micBtn')
    await page.wait_for_function("!testStreams.mic.out.stream.getTracks()[0].enabled")
    await page.click('#pause')
    await page.wait_for_selector('body[data-session=paused]')
    assert await page.evaluate("Object.values(testStreams).every(s=>s.out.stream.getTracks()[0].readyState==='ended')")
    await page.click('#start')
    await page.locator('body[data-session=live]').wait_for()
    await page.click('#end')
    await page.wait_for_timeout(700)
    assert await page.evaluate("Object.values(testStreams).every(s=>s.out.stream.getTracks()[0].readyState==='ended')")


async def tools(page):
    await page.click('[data-page=tools]')
    assert await page.locator('#tool option[value=web]').is_disabled()
    await page.select_option('#tool','calc')
    await page.fill('#query','mean(1,2,3)')
    await page.click('#go')
    await page.wait_for_selector('#research details')
    assert '= 2' in await page.locator('#research details p').text_content()
    await page.select_option('#tool','knowledge')
    await page.fill('#query','会议音频示例归档检查')
    await page.click('#go')
    await page.wait_for_function("document.querySelectorAll('#research details').length===2")
    print('Pi and local arithmetic passed',flush=True)
    await page.click('[data-page=talk]')


def speak(text):
    script = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Huihui Desktop'); $s.Rate=1
$fmt=[System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
$buf=New-Object System.IO.MemoryStream
$s.SetOutputToWaveStream($buf); $s.Speak('__TEXT__'); $s.SetOutputToNull(); $s.Dispose()
[Console]::Write([Convert]::ToBase64String($buf.ToArray()))
""".replace('__TEXT__', text.replace("'", "''"))
    command=['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',
             base64.b64encode(script.encode('utf-16-le')).decode()]
    return base64.b64decode(subprocess.check_output(
        command,creationflags=subprocess.CREATE_NO_WINDOW,stderr=subprocess.DEVNULL,timeout=18))


async def speaking(page, shot):
    await page.click('#gearBtn')
    await page.uncheck('#useProfile')
    await page.click('#options .close')
    await page.wait_for_selector('#health.ok')
    await page.select_option('#mode','named')
    await page.click('#start')
    await page.locator('body[data-session=live]').wait_for()
    await page.wait_for_timeout(800)
    async def inject(text):
        await page.evaluate('input=>window.inject(input)',[base64.b64encode(speak(text)).decode(),'mic'])
    await inject('刚才文昭说的方案是可以的。')
    await page.wait_for_function("document.querySelectorAll('.entry').length>=1",timeout=25000)
    await page.wait_for_timeout(2400)
    mention=await page.locator('#lines').inner_text()
    print('named-voice mention',mention.splitlines(),flush=True)
    assert not await page.locator('.entry.mine').count()
    started=time.monotonic()
    await inject('文昭你是谁。')
    await page.wait_for_function("document.querySelectorAll('.entry').length>=2",timeout=25000)
    await page.wait_for_selector('#caption:visible',timeout=85000)
    await page.wait_for_selector('.entry.mine',timeout=35000)
    reply=await page.locator('.entry.mine p').last.inner_text()
    print('named-voice reply',reply,'seconds',round(time.monotonic()-started,2),flush=True)
    assert '文昭' in reply
    await shot('voice-name')
    await page.click('#end')


async def roles(page, shot):
    await page.wait_for_selector('#health.ok')
    await page.click('#gearBtn')
    await page.select_option('#meetingAvatar','caicai')
    await page.select_option('#meetingBackground','black')
    await page.click('#options .close')
    await page.wait_for_timeout(450)
    await page.click('[data-source=text]')
    await page.click('#start')
    await page.locator('body[data-session=live]').wait_for()
    await page.fill('#message','菜菜，你是谁？只说名字。')
    await page.click('[value=ask]')
    await page.wait_for_selector('.entry.mine',timeout=85000)
    reply=await page.locator('.entry.mine p').last.inner_text()
    print('meeting caicai',reply,flush=True)
    assert '菜菜' in reply
    await shot('roles-caicai')
    await page.click('#gearBtn')
    await page.select_option('#meetingAvatar','changzheng')
    await page.select_option('#meetingBackground','code')
    await page.click('#options .close')
    assert await page.locator('#identityName').inner_text()=='长征'
    await page.fill('#message','长征，你是谁？只说名字。')
    await page.click('[value=ask]')
    await page.wait_for_function("document.querySelectorAll('.entry.mine').length===2",timeout=85000)
    reply=await page.locator('.entry.mine p').last.inner_text()
    print('meeting changzheng',reply,flush=True)
    assert any(name in reply for name in ('长征','征酱','逻辑'))
    await shot('roles-changzheng')
    await page.click('#end')


async def run():
    with tempfile.TemporaryDirectory() as td, patch.object(preferences,'PATH',Path(td)/'test.bin'):
        host=Host()
        url=await host.open()
        try:
            async with async_playwright() as pw:
                b=await pw.chromium.launch(channel='msedge',headless=True,args=[
                    '--mute-audio','--use-fake-device-for-media-stream','--enable-unsafe-swiftshader',
                    '--autoplay-policy=no-user-gesture-required'])
                p=await b.new_page(viewport={'width':1050,'height':760})
                p.set_default_timeout(80000 if '--discussion' in sys.argv else 38000)
                errors=[]
                p.on('pageerror',lambda e:errors.append(type(e).__name__))
                await p.add_init_script(HOOK+(";\n"+MIX if '--mix' in sys.argv else ''))
                async def shot(name):
                    if '--shots' in sys.argv:
                        await p.screenshot(path=BASE/'.runtime'/('meet-'+name+'.png'))
                try:
                    await p.goto(url)
                    await p.wait_for_function("!document.querySelector('#character').disabled")
                    await p.wait_for_timeout(1200)
                    await shot('home')
                    await p.click('#meetingBtn')
                    await p.wait_for_function("!document.querySelector('#start').disabled && document.querySelector('#avatar').width>350")
                    await p.click('#gearBtn')
                    await p.uncheck('#useProfile')
                    assert await p.locator('#meetingAvatar').input_value()=='qwen'
                    assert await p.locator('#identityName').inner_text()=='文昭'
                    await p.select_option('#meetingAvatar','caicai')
                    assert await p.locator('#identityName').inner_text()=='菜菜'
                    assert await p.locator('#askText').inner_text()=='问菜菜'
                    assert await p.locator('#message').get_attribute('placeholder')=='补充发言，或直接向菜菜提问…'
                    assert await p.evaluate("document.documentElement.dataset.character==='caicai'")
                    await p.select_option('#meetingBackground','black')
                    assert await p.evaluate("document.documentElement.dataset.background==='black'")
                    assert await p.locator('#code').is_hidden()
                    await p.click('#options .close')
                    await p.wait_for_timeout(650)
                    await shot('black-caicai')
                    await p.click('#gearBtn')
                    await p.select_option('#meetingAvatar','changzheng')
                    assert await p.locator('#identityName').inner_text()=='长征'
                    await p.wait_for_timeout(450)
                    await p.select_option('#meetingBackground','code')
                    assert await p.locator('#code').is_visible()
                    await p.click('#options .close')
                    await p.wait_for_timeout(450)
                    await shot('code-changzheng')
                    await p.click('#gearBtn')
                    await p.select_option('#meetingAvatar','qwen')
                    await p.select_option('#meetingBackground','regular')
                    assert await p.locator('#identityName').inner_text()=='文昭'
                    assert await p.locator('#code').is_hidden()
                    await p.click('#options .close')
                    await p.wait_for_timeout(700)
                    await shot('setup')
                    await p.click('#panelToggle')
                    await p.wait_for_function("document.body.classList.contains('panel-hidden')")
                    assert await p.locator('#desk').is_hidden()
                    assert await p.locator('#panelToggleText').inner_text()=='展开面板'
                    assert (await p.locator('#avatar').bounding_box())['width']>900
                    await shot('collapsed')
                    await p.click('#panelToggle')
                    await p.wait_for_function("!document.body.classList.contains('panel-hidden')")
                    assert await p.locator('#desk').is_visible()
                    assert await p.locator('#panelToggleText').inner_text()=='收起面板'
                    if '--tools' in sys.argv:
                        await tools(p)
                    if '--mix' in sys.argv:
                        await mixing(p,shot)
                    elif '--voice-name' in sys.argv:
                        await speaking(p,shot)
                    elif '--roles' in sys.argv:
                        await roles(p,shot)
                    elif '--discussion' in sys.argv:
                        await discussion(p,shot)
                    else:
                        await dual(p,shot)
                    await p.wait_for_selector('body[data-session=ended]')
                    await shot('ended')
                    p.on('dialog',lambda d:d.accept())
                    await p.click('#backBtn')
                    await p.wait_for_function("!document.querySelector('#character').disabled")
                    assert await p.locator('#character option').count()==3
                    await p.wait_for_selector('#dot.good')
                    assert not errors,errors
                    print('PASS meeting and return to call',flush=True)
                finally:
                    if 'meeting.html' in p.url:
                        print('last UI status',await p.locator('#mood').text_content(),
                              await p.locator('#notice').text_content(),flush=True)
                        await shot('last')
                    await p.close()
                    await b.close()
        finally:
            await asyncio.sleep(.4)
            await host.close()


if __name__=='__main__':
    asyncio.run(run())
