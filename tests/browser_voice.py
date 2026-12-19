"""Offline registration, interrupted playback and privacy test, synthetic microphone only."""
import asyncio
import base64
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from browser_call import BASE, HOOK, Host, async_playwright, preferences
from voices import prepare

FAKE = r"""
import json,sys,struct,subprocess
def send(body):
    sys.stdout.buffer.write(struct.pack('!I',len(body))+body)
    sys.stdout.buffer.flush()
def write(kind,**fields):
    send(b'J'+json.dumps(dict(type=kind,**fields)).encode())
mp3 = subprocess.check_output(['ffmpeg','-v','error','-f','lavfi','-i',
    'sine=frequency=350:sample_rate=24000:duration=14','-b:a','64k','-f','mp3','-'])
write('ready',services=dict(asr=True,tts=True,occamy=True))
while header:=sys.stdin.buffer.read(4):
    data=sys.stdin.buffer.read(struct.unpack('!I',header)[0])
    if data[:1]!=b'J':continue
    event=json.loads(data[1:])
    if event['type']!='text':continue
    tid=event['turn']
    write('segment',turn=tid,segment=1,text='测试',pose='nod')
    for i in range(0,len(mp3),8192):
        send(b'B'+struct.pack('<II',tid,1)+mp3[i:i+8192])
    write('segment_end',turn=tid,segment=1)
    write('done',turn=tid)
"""

PROBE = """;Object.defineProperty(document,'hidden',{value:true})
for (const method of ['resume','suspend']){
  const call=AudioContext.prototype[method]
  AudioContext.prototype[method]=function(){
    record(method,Math.round(this.currentTime*1000))
    return call.call(this)
  }
}
const request=window.fetch
window.fetch=async(...args)=>{
  const r=await request(...args)
  if(args[0]==='/intent')record('intent',await r.clone().json())
  return r
}"""


def generate(folder):
    script = """
Add-Type -AssemblyName System.Speech
$s=[System.Speech.Synthesis.SpeechSynthesizer]::new()
$s.SelectVoice('Microsoft Huihui Desktop')
$fmt=[System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000,16,1)
foreach($word in '对对对','等一下'){
    $s.SetOutputToWaveFile([IO.Path]::GetFullPath($word+'.wav'),$fmt)
    $s.Speak($word)
    $s.SetOutputToNull()
}
$s.Dispose()
"""
    command=base64.b64encode(script.encode("utf-16-le")).decode()
    subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-EncodedCommand",command],
                   check=True,cwd=folder,creationflags=subprocess.CREATE_NO_WINDOW)


async def run(page,url,folder):
    fixtures=prepare()
    async def inject(file):
        await page.evaluate("x=>inject(x)",base64.b64encode(file.read_bytes()).decode())
    await page.add_init_script("("+HOOK+")()"+PROBE)
    await page.goto(url)
    await page.locator('#dot.good').wait_for()
    await page.locator('#call').click()
    await page.wait_for_function("document.body.dataset.state==='listening'")
    await page.locator('#settingsBtn').click()
    await page.locator('#enroll').click()
    for n in [1,10,8]:
        status=await page.locator('#speaker').text_content()
        await inject(fixtures/(str(n)+'.wav'))
        await page.wait_for_function("old=>document.querySelector('#speaker').textContent!==old",arg=status)
        print('sample',n,await page.locator('#speaker').inner_text(),flush=True)
    await page.wait_for_function("document.querySelector('#speaker').textContent.includes('已启用')")
    assert (folder/'voiceprint.bin').exists()
    assert await page.evaluate("upBytes===0&&!events.some(e=>e[2]==='start')")
    await page.locator('#close').click()
    await page.locator('#chatBtn').click()
    await page.locator('#draft').fill('播放测试')
    await page.locator('#send').click()
    await page.locator('#close').click()
    await page.wait_for_function("document.body.dataset.state==='speaking'")
    await inject(folder/'对对对.wav')
    await page.wait_for_function("events.some(e=>e[1]==='suspend') && events.at(-1)[1]!=='suspend' && events.some(e=>e[1]==='resume'&&e[0]>events.find(f=>f[1]==='suspend')[0])")
    assert await page.evaluate("!events.some(e=>e[2]==='interrupt') && upBytes===0")
    assert await page.evaluate("events.some(e=>e[1]==='intent'&&e[2]==='ack')")
    assert await page.evaluate("Math.abs(events.find(e=>e[1]==='suspend')[2]-events.filter(e=>e[1]==='resume').at(-1)[2])<35")
    await page.wait_for_timeout(950)
    await inject(folder/'等一下.wav')
    await page.wait_for_function("events.some(e=>e[2]==='interrupt'&&e[3]===1)")
    await page.wait_for_function("events.some(e=>e[2]==='end'&&e[3]===2)")
    assert await page.evaluate("!events.some(e=>e[2]==='played'&&e[3]===1)")
    assert await page.evaluate("events.some(e=>e[1]==='intent'&&e[2]==='stop')")
    await page.locator('#stop').click()
    # The recording switches speakers without a VAD boundary after 1.6 seconds.
    mixed=folder/'switch.wav'
    subprocess.run(['ffmpeg','-v','error','-i',str(fixtures/'10.wav'),'-i',str(BASE/'.runtime/voice-check-post.wav'),
        '-filter_complex','[0:a]atrim=end=1.6[a];[1:a]aresample=16000[b];[a][b]concat=n=2:v=0:a=1',
        '-ac','1','-ar','16000',str(mixed)],check=True)
    before=await page.evaluate('upBytes')
    await page.wait_for_timeout(800)
    await inject(mixed)
    await page.wait_for_function("events.some(e=>e[2]==='end'&&e[3]===3)")
    sent=(await page.evaluate('upBytes')-before)/32000
    print('speaker switch at 1.6s, forwarded seconds',sent,flush=True)
    assert .9<sent<2.45
    await page.locator('#stop').click()
    await page.wait_for_function("document.body.dataset.state==='listening'")
    await page.locator('#settingsBtn').click()
    await page.locator('#voiceFilter').uncheck()
    await page.locator('#close').click()
    await page.wait_for_timeout(2500)
    marker=await page.evaluate('events.length')
    await inject(fixtures/'9.wav')
    await page.wait_for_function("""n=>{const e=events.slice(n);return e.some(x=>x[2]==='start'&&x[3]===4)
        &&e.some(x=>x[2]==='end'&&x[3]===4)}""",arg=marker)
    assert await page.evaluate('events.some(e=>e[1]==="send"&&e[2]==="start"&&e[3]===4)')
    await page.locator('#stop').click()
    await page.wait_for_function("document.body.dataset.state==='listening'")
    await page.locator('#settingsBtn').click()
    page.once("dialog",lambda d:d.accept())
    await page.locator('#forgetVoice').click()
    await page.locator('#forgetVoice').wait_for(state='hidden')
    assert not (folder/'voiceprint.bin').exists()
    await page.locator('#close').click()
    await page.locator('#call').click()
    await page.wait_for_function("document.body.dataset.state==='idle'")
    await page.wait_for_timeout(250)
    print('PASS enrollment, zero registration upload, pause/resume, command, speaker switch, deletion')


async def check(folder):
    host=Host(worker=[sys.executable,'-u','-c',FAKE])
    url=await host.open()
    try:
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(headless=True,args=['--mute-audio','--use-fake-device-for-media-stream',
                '--enable-unsafe-swiftshader','--autoplay-policy=no-user-gesture-required'])
            page=await browser.new_page(viewport={'width':900,'height':740})
            page.set_default_timeout(12000)
            page.on('pageerror',lambda e:print('error',str(e)[:120]))
            try:
                await run(page,url,folder)
            finally:
                print(await page.evaluate("events.filter(e=>e[1]!=='play').slice(-35)"))
                print(await page.locator('#speaker').inner_text())
                await browser.close()
    finally:
        await host.close()


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp, patch.object(preferences,'PATH',Path(tmp)/'isolated.bin'):
        generate(tmp)
        asyncio.run(check(Path(tmp)))
