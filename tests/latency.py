"""Measure actual call stages with synthetic audio. No writes on the dev machine.

The probe wraps this test's own SSH worker, never the shared services. Browser
and worker clocks are independent. Durations are subtracted on the same clock.
"""
import asyncio
import base64
from datetime import datetime
import json
from statistics import median
import sys
import time
import zlib

from browser_call import BASE, HOOK, Host, async_playwright
from launcher import command
from soak import AUDIT
from voices import prepare, timing

PROBE = r"""
import asyncio, time
from app import __main__ as main, engines
from app.session import Session
from app.engines import Speakable, Engines
def stamp(key):
    trace.setdefault(key,round(time.perf_counter()*1000,2))
trace={}
handle,reply=Session.handle,Session.reply
gen,say,feed=Engines.generate,Engines.speak,Speakable.feed
async def receive(self,msg):
    if isinstance(msg,dict) and msg.get('type')=='text':
        trace.clear()
        stamp('input')
    await handle(self,msg)
async def response(self,turn,kind,**fields):
    if kind=='segment_end' and fields.get('segment')==1:
        await self.event('latency',turn=turn,measure=trace.copy())
    await reply(self,turn,kind,**fields)
def token(self,*args,**kw):
    value=feed(self,*args,**kw)
    if value.strip():stamp('token')
    return value
async def generate(self,*args):
    stamp('llm')
    async for phrase in gen(self,*args):
        stamp('phrase')
        yield phrase
async def synth(self,text,push):
    stamp('tts')
    trace.setdefault('chars',len(text))
    async def data(chunk):
        stamp('packet')
        await push(chunk)
    return await say(self,text,data)
Session.handle,Session.reply=receive,response
Engines.generate,Engines.speak,Speakable.feed=generate,synth,token
asyncio.run(main.run())
"""
JS = r"""
const Socket=WebSocket
window.WebSocket=class extends Socket{
  constructor(...a){
    super(...a)
    this.addEventListener('message',ev=>{
      if(typeof ev.data!=='string')return
      const e=JSON.parse(ev.data)
      if(e.type==='latency')record('metrics',e.measure)
    })
  }
}
Object.defineProperty(document,'hidden',{value:true,configurable:true})
"""


def instrument():
    args=command()
    data=base64.b64encode(zlib.compress(PROBE.encode())).decode()
    assert args[-1].endswith('-m app')
    args[-1]=args[-1][:-6]+f'''-c "import zlib,base64;exec(zlib.decompress(base64.b64decode('{data}')))"'''
    return args


class TimedASR:
    def __init__(self, inner):
        self.inner = inner
        self.finishes = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def finish(self):
        started = time.perf_counter()
        try:
            return self.inner.finish()
        finally:
            self.finishes.append((time.perf_counter() - started) * 1000)


def stages(events, end, local_asr_ms):
    def at(kind, name=None):
        return next(row for row in events if row[1]==kind and (name is None or row[2]==name))
    t=at('metrics')[2]
    stop=at('send','end')[0]
    packet=at('audio')[0]
    last=at('inject')[0]+end
    first=at('audible')
    audible=first[0]+first[2]
    remote=t['packet']-t['input']
    m={'endwait':stop-last, 'asrFinish':local_asr_ms, 'dispatch':t['llm']-t['input'],
       'llmFirst':t['token']-t['llm'], 'toPhrase':t['phrase']-t['token'],
       'ttsDispatch':t['tts']-t['phrase'], 'ttsFirst':t['packet']-t['tts'],
       'transit':packet-stop-local_asr_ms-remote, 'play':audible-packet, 'total':audible-last,
       'chars':t['chars'],'cache':at('recv','segment_end')[5]}
    return {k:round(v) if isinstance(v,float) else v for k,v in m.items()}


async def run(indices):
    fixtures=prepare()
    report=BASE/'.runtime'/('latency-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.jsonl')
    print(report.name,flush=True)
    host=Host(worker=instrument())
    host.asr=TimedASR(host.asr)
    url=await host.open()
    rows=[]
    try:
        async with async_playwright() as pw:
            b=await pw.chromium.launch(headless=True,args=['--mute-audio','--use-fake-device-for-media-stream',
                '--enable-unsafe-swiftshader','--autoplay-policy=no-user-gesture-required'])
            page=await b.new_page(viewport={'width':640,'height':570})
            page.set_default_timeout(43000)
            await page.route('**/voiceprint',lambda r:r.fulfill(body='null',content_type='application/json'))
            await page.route('**/preferences',lambda r:r.fulfill(json={}))
            await page.route('**/save',lambda r:r.fulfill(status=204))
            await page.add_init_script('('+HOOK+')();('+AUDIT+')();'+JS)
            await page.goto(url)
            await page.locator('#dot.good').wait_for()
            await page.locator('#call').click()
            await page.wait_for_function("document.body.dataset.state==='listening'")
            for i in indices:
                clip=fixtures/f'{i}.wav'
                n=await page.evaluate('events.length')
                await page.evaluate('x=>inject(x)',base64.b64encode(clip.read_bytes()).decode())
                try:
                    await page.wait_for_function("n=>events.slice(n).some(e=>e[1]==='send'&&e[2]==='end')",arg=n,timeout=13000)
                    await page.wait_for_function("""n=>['metrics','audible'].every(k=>events.slice(n).some(e=>e[1]===k))
                        ||events.slice(n).some(e=>e[1]==='recv'&&e[2]==='error')""",arg=n)
                    ev=await page.evaluate('n=>events.slice(n)',n)
                    row={'fixture':i,**stages(ev,timing(clip)[1],host.asr.finishes[-1])}
                    rows.append(row)
                except (TimeoutError,StopIteration,KeyError,RuntimeError) as exc:
                    row={'fixture':i,'error':type(exc).__name__}
                print(row,flush=True)
                with report.open('a',encoding='utf8') as f:
                    f.write(json.dumps(row)+'\n')
                await page.wait_for_function("document.body.dataset.state==='listening'",timeout=60000)
            await page.locator('#call').click()
            await b.close()
    finally:
        await host.close()
    if rows:
        print('medians', {k:median(r[k] for r in rows) for k in rows[0] if k not in ('cache','fixture')})
    assert len(rows)==len(indices)


if __name__=='__main__':
    asyncio.run(run([int(x) for x in sys.argv[1:]] or [10,8,4,2,6,9]))
