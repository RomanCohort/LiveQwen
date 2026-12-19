"""Opt-in speech and turn stress test with local synthetic speech and the actual SSH backend.

No hardware microphone. For a sustained run, throttle just Live2D drawing, keeping
the VAD, Web Audio graph, callbacks, actual upstream services and real network active.
"""
import asyncio
import base64
import json
import statistics
import sys
import time
from datetime import datetime

from browser_call import BASE, HOOK, Host, async_playwright
from voices import SENTENCES, prepare, timing

AUDIT = r"""() => {
 const original = WebSocket
 window.WebSocket = class extends original {
   constructor(...args){
     super(...args)
     this.addEventListener('message',ev=>{
       if(typeof ev.data==='string'){
         const m=JSON.parse(ev.data)
         if(['segment','segment_end','done','asr','error','notice','ready'].includes(m.type)){
           record('recv',m.type,m.turn,m.segment, m.type==='asr'?m.text:m.type==='segment_end'?m.cache:m.message)
         }
       }else if(ev.data instanceof ArrayBuffer){
         const v=new DataView(ev.data)
         record('audio',v.getUint32(0,true),v.getUint32(4,true))
       }
     })
   }
 }
 const originalStart=AudioBufferSourceNode.prototype.start
 AudioBufferSourceNode.prototype.start=function(...args){
   if(this.buffer?.sampleRate===24000){
     const data=this.buffer.getChannelData(0)
     const idx=data.findIndex(s=>Math.abs(s)>.012)
     if(idx>=0)record('audible',Math.round(1000*(args[0]-this.context.currentTime+
       idx/(24000*(this.playbackRate?.value||1)))))
   }
   return originalStart.apply(this,args)
 }
 const origStop=AudioBufferSourceNode.prototype.stop
 AudioBufferSourceNode.prototype.stop=function(...args){
   if(this.buffer?.sampleRate===24000)record('cut')
   return origStop.apply(this,args)
 }
}"""


def calculate(events, start, end):
    def first(fn):
        return next((e for e in events if fn(e)),None)
    start_event=first(lambda e:e[1:3]==['send','start'])
    def event(kind,name):
        return first(lambda e:e[1:3]==[kind,name] and
            (kind!='recv' or not start_event or e[3]==start_event[3]))
    inject=first(lambda x:x[1]=="inject")
    if not inject:
        return {"failure":"no injection"}
    t0=inject[0]
    def diff(e,t):
        return round(e[0]-t) if e else None
    a=event('recv','asr')
    end_data=event('recv','segment_end')
    audible=first(lambda e:e[1]=='audible' and a and e[0]>=a[0])
    play=event('state','speaking')
    cut_positions=[i for i,e in enumerate(events) if e[1]=='cut']
    new_turn=events.index(start_event) if start_event else len(events)
    return {
        "heard": a[5] if a else None,
        "turn":start_event[3] if start_event else None,
        "starts":sum(e[1:3]==['send','start'] for e in events),
        "previews":sum(e[1:3]==['send','preview'] for e in events),
        "late_ack":sum(e[1:3]==['send','played'] and e[3]!=start_event[3] for e in events[new_turn:] if start_event),
        "cache":end_data[5] if end_data else None,
        "detect":diff(start_event,t0+start),
        "cut":diff(first(lambda e:e[1]=='cut'),t0+start),
        "clear":events[cut_positions[-1]][0]-events[cut_positions[0]][0] if cut_positions else None,
        "interrupt":diff(event('send','interrupt'),t0+start) if first(lambda e:e[1]=='cut') else None,
        "endpoint":diff(event('send','end'),t0+end),
        "asr":diff(a,t0+end),
        "text":diff(event('recv','segment'),t0+end),
        "speak":diff(play,t0+end),
        "audible":round(audible[0]+audible[2]-t0-end) if audible else None,
        "problems":[e[5] for e in events if e[1:3] in (['recv','notice'], ['recv','error'])]
    }


async def main(count,interval,barge):
    path=prepare()
    host=Host()
    # Work with the defaults and do not touch the user's saved notes/preferences.
    url=await host.open()
    tag=datetime.now().strftime('%Y%m%d-%H%M%S')
    report=BASE/".runtime"/("soak-"+tag+".jsonl")
    print(report.name,flush=True)
    rows=[]
    try:
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(headless=True,args=[
                "--use-fake-device-for-media-stream","--enable-unsafe-swiftshader","--mute-audio",
                "--autoplay-policy=no-user-gesture-required","--disable-background-timer-throttling",
                "--enable-precise-memory-info"
            ])
            page=await browser.new_page(viewport={"width":640,"height":570})
            await page.route("**/voiceprint",lambda route:route.fulfill(status=200,body="null",content_type="application/json"))
            await page.route("**/preferences",lambda route:route.fulfill(status=200,json={}))
            await page.route("**/save",lambda route:route.fulfill(status=204))
            await page.add_init_script("("+HOOK+")();("+AUDIT+")()")
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)[:120]))
            page.set_default_timeout(45000)
            await page.goto(url)
            await page.locator('#dot.good').wait_for()
            await page.locator('#call').click()
            await page.wait_for_function("document.body.dataset.state==='listening'")
            await page.evaluate("Object.defineProperty(document,'hidden',{value:true,configurable:true})")
            started=time.monotonic()
            async def speak(i,cut=False):
                if await page.evaluate("tracks.every(t=>t.readyState==='ended')"):
                    # Explicit test-harness rejoin after a relay failure. The app must
                    # never re-open the user's microphone without a new click.
                    print('disconnected, waiting to rejoin',flush=True)
                    await page.locator('#dot.good').wait_for(timeout=210000)
                    assert await page.evaluate("tracks.every(t=>t.readyState==='ended')")
                    await page.locator('#call').click()
                    await page.wait_for_function("document.body.dataset.state==='listening'")
                f=path/(str(i%len(SENTENCES))+'.wav')
                data=base64.b64encode(f.read_bytes()).decode()
                a,b=timing(f)
                n=await page.evaluate("events.length")
                await page.evaluate("d=>inject(d)",data)
                try:
                    await page.wait_for_function("""n=>events.slice(n).some(r=>r[1]==='send'&&r[2]==='end')""",arg=n,timeout=11000)
                    await page.wait_for_function("""n=>events.slice(n).some(r=>
                            (r[1]==='state' && r[2]==='speaking')||
                            (r[1]==='recv' && r[2]==='error'))""",arg=n,timeout=37000)
                    if cut:
                        await asyncio.sleep(.15)
                    else:
                        await page.wait_for_function("""document.body.dataset.state==='listening' ||
                            tracks.every(t=>t.readyState==='ended')""",timeout=65000)
                except Exception as e:
                    print('wait',type(e).__name__,i,flush=True)
                    await page.evaluate("document.querySelector('#stop').click()")
                ev=await page.evaluate("n=>events.slice(n)",n)
                info=calculate(ev,a,b)
                info.update(fixture=i%len(SENTENCES),elapsed=round(time.monotonic()-started,2),cut_next=cut,
                            jsheap=await page.evaluate("performance.memory?.usedJSHeapSize || 0"))
                rows.append(info)
                with report.open("a",encoding="utf8") as fp:
                    fp.write(json.dumps(info,ensure_ascii=False)+"\n")
                print(len(rows),info['fixture'],info['audible'],info['interrupt'],len(info['problems']),flush=True)
            for i in range(count):
                await asyncio.sleep(max(0,started+i*interval-time.monotonic()))
                do_cut=i<barge
                await speak(i,do_cut)
                if do_cut:
                    await speak(i+7)
                if len(rows)>=3 and all(x.get("audible") is None for x in rows[-3:]):
                    raise RuntimeError("Three consecutive failed responses")
            await asyncio.sleep(max(0,started+count*interval-time.monotonic()))
            totals = await page.evaluate("""()=>({
              starts:events.filter(e=>e[1]==='send' && e[2]==='start').length,
              ready:events.filter(e=>e[1]==='recv' && e[2]==='ready').length,
              bytes:upBytes, state:document.body.dataset.state
            })""")
            print('totals',totals)
            await page.evaluate("document.querySelector('#call').click()")
            assert await page.evaluate("tracks.every(t=>t.readyState==='ended')")
            print("elapsed",round(time.monotonic()-started,2),"JS errors",errors)
            for name in ("detect","interrupt","cut","clear","endpoint","asr","text","audible"):
                values=sorted(x[name] for x in rows if x.get(name) is not None)
                if values: print(name,len(values),statistics.median(values),values[int(.95*len(values)-.0001)])
            for cache in ("hit","miss",None):
                times=[r["audible"] for r in rows if r.get("cache")==cache and r.get("audible") is not None]
                if times: print("first segment cache",cache,len(times),statistics.median(times))
            await browser.close()
            assert not errors and totals["ready"]==1 and totals["state"]=="listening"
            assert all(r["late_ack"]==0 for r in rows)
            assert totals["starts"]==len(rows) and all(r["audible"] is not None for r in rows)
    finally:
        await host.close()

if __name__=="__main__":
    asyncio.run(main(*(int(s) for s in sys.argv[1:])))
