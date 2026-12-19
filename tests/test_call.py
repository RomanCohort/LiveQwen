import asyncio
import io
import json
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import wave
import aiohttp
from loguru import logger
logger.remove()

from app.engines import Engines, Speakable, pose_for, cut, wav_bytes, voice_text, encode_reply
from app.session import Session, Whisper, Dialogue, Synthesis, Phrase, Request, Transcript
import preferences
from launcher import Host, BASE, command


class AdapterTests(unittest.TestCase):
    def test_hidden_content_across_chunks(self):
        text=Speakable()
        pieces=["<thi","nk>隐藏", "的推理</th","ink>今天", "很", "好。<tool_call>内部</tool_call>", "（眨眼）"]
        self.assertEqual("".join(text.feed(s) for s in pieces),"今天很好。")

    def test_code_and_incomplete_tag(self):
        value=Speakable()
        self.assertEqual(value.feed("试试"+chr(96)+"abc"+chr(96)+"这个。<th"),"试试这个。")
        self.assertEqual(value.feed("ink>条件</think>谢谢。"),"谢谢。")

    def test_segmentation(self):
        self.assertEqual(cut("你说得对，我们出发吧。"),5)
        self.assertEqual(cut("能听见，你那边呢？"),4)
        self.assertEqual(cut("今年有12,345人。"),len("今年有12,345人。"))
        self.assertEqual(cut("下一个问题是"),0)
        self.assertEqual(cut("三点一四",final=True),4)
        self.assertEqual(pose_for("太好了！"),"happy")

    def test_speech_worker_charset(self):
        self.assertEqual(voice_text("茉莉花茶呀～耶✌️"), "茉莉花茶呀，耶")
        self.assertEqual(voice_text("☕早安🌤️！"), "早安！")
        self.assertEqual(voice_text("你好，C++ 和 1.25。"), "你好，C++ 和 1.25。")
        self.assertEqual(voice_text("👩‍💻🫶"), "")

    def test_plain_name(self):
        self.assertEqual(voice_text("我是长征。"), "我是长征。")
        self.assertEqual(voice_text("长征和逻辑都是我的名字。"), "长征和逻辑都是我的名字。")

    def test_wav_format(self):
        pcm=struct.pack("<h",2048)*9000
        with wave.open(io.BytesIO(wav_bytes(pcm))) as wav:
            self.assertEqual((wav.getframerate(),wav.getnchannels(),wav.getsampwidth()),(16000,1,2))
            self.assertEqual(wav.readframes(9000),pcm)

    def test_voice_duration_uses_wav_header(self):
        for rate in (32000,48000):
            with self.subTest(rate=rate):
                buf=io.BytesIO()
                with wave.open(buf,"wb") as wav:
                    wav.setparams((1,2,rate,0,"NONE",""))
                    wav.writeframes(b"".join(struct.pack("<h",int(8000*math.sin(2*math.pi*270*i/rate)))
                                             for i in range(rate)))
                # 80 kbps CBR with a small amount of MP3 padding. A 48/32
                # mismatch would turn one second into 1.5 seconds.
                self.assertAlmostEqual(len(asyncio.run(encode_reply(buf.getvalue())))/10000,1,delta=.09)

    def test_settings_allowlist(self):
        opts=preferences.checked(dict(zoom=300,model="external",volume=True,expressive=True,notes="a"*3000,extra="bad"))
        self.assertEqual(opts,{"expressive":True,"notes":"a"*1800})

    def test_character_preferences(self):
        for name in ("caicai", "changzheng", "qwen"):
            self.assertEqual(preferences.checked({"character":name}),{"character":name})
        self.assertEqual(preferences.checked({"character":"other"}),{})

    def test_host_key_policies(self):
        args=" ".join(command())
        self.assertEqual(args.count("BatchMode=yes"),2)
        self.assertEqual(args.count("StrictHostKeyChecking=yes"),2)
        self.assertNotIn(" -R ",args)
        self.assertNotIn(" -L ",args)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api=Engines(None)
        self.api.asr=AsyncMock(return_value="测试")
        self.sent=[]
        async def write(value):
            self.sent.append(value)
        self.s=Session(self.api,write)
        self.s.worker=AsyncMock()

    async def asyncTearDown(self):
        await self.s.close()

    async def speech(self):
        await self.s.handle(dict(type="start",turn=1,model="occamy"))
        await self.s.handle(bytes(18000))
        await self.s.handle(dict(type="preview",turn=1,mark=9000))
        await asyncio.sleep(.01)
        self.assertFalse(self.s.worker.queue_frame.called, "interim speech must not trigger a reply")

    async def test_persona_history_and_stale_ack(self):
        captured=[]
        async def generate(model, messages):
            captured.append(messages)
            yield "你好。"
        self.api.generate=generate
        stage=Dialogue(self.s)
        stage.push_frame=AsyncMock()
        for i,who in enumerate(("caicai","changzheng","caicai","qwen"),1):
            text=f"第{i}句"
            await self.s.handle(dict(type="text",character=who,model="occamy",text=text,turn=i))
            if i==2:
                await self.s.handle(dict(type="played",turn=1,segment=1))
            await stage.process(Transcript(i,text,"occamy"))
            if i==1:
                self.s.pending[1]="旧回复"
                self.s.accepted[1]=True
        self.assertIn("你叫菜菜",captured[0][0]["content"])
        self.assertIn("你叫长征，",captured[1][0]["content"])
        self.assertEqual([m["content"] for m in captured[1][1:]],["第2句"])
        self.assertEqual([m["content"] for m in captured[2][1:]],["第1句","第3句"])
        self.assertIn("先答「我是文昭」",captured[3][0]["content"])
        self.assertIn("Qwen4-35B-A3B",captured[3][0]["content"])
        self.assertNotIn("比耶、喝奶茶",captured[3][0]["content"])
        self.assertEqual([m["content"] for m in captured[3][1:]],["第4句"])
        await self.s.handle(dict(type="start",model="occamy",turn=5,character="other"))
        self.assertEqual(self.s.turn,4)
        await self.s.handle(dict(type="start",model="occamy",turn=5))
        self.assertEqual(self.s.character,"changzheng")

    async def test_pipecat_overlaps_generation_synthesis_and_playout(self):
        from app.__main__ import Pipeline, PipelineWorker, WorkerRunner
        ready,first,second,more=[asyncio.Event() for _ in range(4)]
        trace=[]
        async def generate(model,messages):
            trace.append("phrase1")
            yield "第一句。"
            await first.wait()
            trace.append("phrase2")
            yield "第二句。"
            more.set()
        async def speak(text,push):
            if text=="第一句。":
                trace.append("tts1")
                first.set()
                await more.wait()
                await push(b"first audio")
                trace.append("complete1")
            else:
                trace.append("tts2")
                second.set()
        self.api.generate,self.api.speak=generate,speak
        pipe=Pipeline([Whisper(self.s),Dialogue(self.s),Synthesis(self.s)])
        worker=self.s.worker=PipelineWorker(pipe,enable_rtvi=False,
                                             idle_timeout_secs=None,enable_turn_tracking=False)
        runner=WorkerRunner(handle_sigint=False)
        @worker.event_handler("on_pipeline_started")
        async def started(worker,frame):
            ready.set()
        await runner.add_workers(worker)
        task=asyncio.create_task(runner.run())
        try:
            await asyncio.wait_for(ready.wait(),6)
            await self.s.handle(dict(type="start",character="caicai",model="occamy",turn=1))
            await self.s.handle(bytes(20000))
            await self.s.handle(dict(type="end",turn=1))
            await asyncio.wait_for(second.wait(),5)
            self.assertEqual(trace,["phrase1","tts1","phrase2","complete1","tts2"])
            self.assertIn(1,self.s.pending)  # no playout acknowledgement yet
            self.assertEqual(self.api.asr.await_count,1)
        finally:
            await self.s.close()
            if not task.done():
                await worker.cancel()
            await asyncio.gather(task,return_exceptions=True)
            self.s.worker=None

    async def test_preview_is_reused_once(self):
        await self.speech()
        for i in range(2):
            await self.s.handle(dict(type="end",turn=1,mark=9000))
        self.s.worker.queue_frame.assert_awaited_once()
        stage=Whisper(self.s)
        stage.push_frame=AsyncMock()
        await stage.process(self.s.worker.queue_frame.await_args.args[0])
        self.api.asr.assert_awaited_once()
        self.assertEqual(stage.push_frame.await_args.args[0].text,"测试")

    async def test_mid_sentence_pause_invalidates_preview(self):
        await self.speech()
        await self.s.handle(bytes(4800))
        await self.s.handle(dict(type="end",turn=1,mark=0))
        self.api.asr.return_value="完整一句"
        stage=Whisper(self.s)
        stage.push_frame=AsyncMock()
        await stage.process(self.s.worker.queue_frame.await_args.args[0])
        self.assertEqual(self.api.asr.await_count,2)
        self.assertEqual(len(self.api.asr.await_args.args[0]),22800)
        self.assertEqual(stage.push_frame.await_args.args[0].text,"完整一句")

    async def test_timeout_retry(self):
        await self.s.handle(dict(type="start",turn=1,model="occamy"))
        await self.s.handle(bytes(16000))
        await self.s.handle(dict(type="end",turn=1))
        self.api.asr.side_effect=[TimeoutError(),"恢复了"]
        stage=Whisper(self.s)
        stage.push_frame=AsyncMock()
        await stage.process(self.s.worker.queue_frame.await_args.args[0])
        self.assertEqual(self.api.asr.await_count,2)
        self.assertEqual([p["type"] for p in self.sent],["status","notice","asr"])
        self.assertEqual(stage.push_frame.await_args.args[0].text,"恢复了")

    async def test_timeout_after_interrupt_never_retries(self):
        await self.s.handle(dict(type="start",turn=1,model="occamy"))
        await self.s.handle(bytes(16000))
        await self.s.handle(dict(type="end",turn=1))
        async def cancelled_asr(pcm):
            await self.s.handle(dict(type="interrupt",turn=1))
            raise TimeoutError
        self.api.asr.side_effect=cancelled_asr
        stage=Whisper(self.s)
        stage.push_frame=AsyncMock()
        with self.assertRaises(TimeoutError):
            await stage.process(self.s.worker.queue_frame.await_args_list[0].args[0])
        self.api.asr.assert_awaited_once()
        stage.push_frame.assert_not_called()

    async def test_unplayed_out_of_order_and_stale_ack(self):
        await self.s.handle(dict(type="text",model="qwen4",turn=1,text="你好"))
        self.s.pending={1:"只说了这个。",2:"没说完。",3:"没听到。"}
        self.s.accepted={1:True,2:True,3:True}
        for i in [2,1,1]:
            await self.s.handle(dict(type="played",turn=1,segment=i))
        await self.s.handle(dict(type="played",turn=1,segment=2,silent=True))
        await self.s.handle(dict(type="interrupt",turn=1))
        await self.s.handle(dict(type="played",turn=1,segment=3))
        self.assertEqual(self.s.history,[dict(role="assistant",content="只说了这个。")])
        await self.s.handle(dict(type="start",model="occamy",turn=2))
        await self.s.handle(dict(type="interrupt",turn=1))
        self.assertTrue(self.s.alive(2))

    async def test_interrupt_cancels_old_tts(self):
        await self.s.handle(dict(type="start",turn=1,model="occamy"))
        running,finish,drained=asyncio.Event(),asyncio.Event(),asyncio.Event()
        async def slow_voice(text,push):
            await push(b"first")
            running.set()
            try:
                await finish.wait()
                await push(b"late")
            finally:
                drained.set()
        self.api.speak=slow_voice
        task=asyncio.create_task(self.s.audio(Phrase(1,1,"测试")))
        await asyncio.wait_for(running.wait(),2)
        await self.s.cancel()
        self.assertTrue(task.cancelled())
        finish.set()
        await asyncio.gather(task,return_exceptions=True)
        await asyncio.wait_for(drained.wait(),2)
        self.assertEqual([p[8:] for p in self.sent if isinstance(p,bytes)],[b"first"])

    async def test_backpressure_500_slow_acks(self):
        await self.s.handle(dict(type="text",turn=1,model="occamy",text="测试"))
        count=500
        generated=0
        async def stream(*args):
            nonlocal generated
            for i in range(count):
                generated+=1
                yield "短句"
        self.api.generate=stream
        self.api.speak=AsyncMock(return_value="hit")
        stage=Dialogue(self.s)
        synth=Synthesis(self.s)
        q=asyncio.Queue()
        stage.push_frame=q.put
        task=asyncio.create_task(stage.process(Transcript(1,"测试","occamy")))
        await asyncio.sleep(.05)
        self.assertEqual(q.qsize(),2)
        self.assertEqual(generated,3)
        peak=0
        for i in range(1,count+1):
            item=await asyncio.wait_for(q.get(),2)
            self.assertEqual(item.segment,i)
            await synth.process(item)
            await asyncio.sleep(.001)
            peak=max(peak,len(self.s.token.reserved))
            self.assertLessEqual(generated-i,2)
            await self.s.handle(dict(type="played",turn=1,segment=i))
        await task
        self.assertEqual(peak,2)
        self.assertEqual(q.qsize(),1)
        self.assertEqual((await q.get()).text,"")
        self.assertFalse(self.s.token.reserved)

    async def test_interrupt_closes_blocked_llm_generator(self):
        await self.s.handle(dict(type="text",turn=1,model="occamy",text="旧"))
        started,closed=asyncio.Event(),asyncio.Event()
        async def stream(*args):
            try:
                started.set()
                await asyncio.Event().wait()
                yield "过期"
            finally:
                closed.set()
        self.api.generate=stream
        stage=Dialogue(self.s)
        stage.push_frame=AsyncMock()
        old=self.s.token
        task=self.s.background(stage.process(Transcript(1,"旧","occamy")))
        await asyncio.wait_for(started.wait(),1)
        await self.s.handle(dict(type="text",turn=2,model="occamy",text="新"))
        self.assertTrue(task.cancelled() and closed.is_set() and old.cancelled.is_set())
        self.assertTrue(self.s.alive(2))
        stage.push_frame.assert_not_called()

    async def test_interrupt_closes_real_http_streams(self):
        from aiohttp import web
        opened, released = asyncio.Event(), asyncio.Event()
        async def stall(request):
            await request.read()
            transport=request.transport
            mime="text/event-stream" if request.path=="/llm" else "audio/mpeg"
            response=web.StreamResponse(headers={"Content-Type":mime})
            await response.prepare(request)
            opened.set()
            while not transport.is_closing():
                await asyncio.sleep(.01)
            released.set()
            return response
        app=web.Application()
        app.router.add_route("*", "/{kind}",stall)
        runner=web.AppRunner(app,shutdown_timeout=.2)
        await runner.setup()
        await web.TCPSite(runner,"127.0.0.1",0).start()
        self.addAsyncCleanup(runner.cleanup)
        async with aiohttp.ClientSession() as client:
            class Loopback:
                def get(_,url,**kwargs):
                    return client.get("http://127.0.0.1:"+str(runner.addresses[0][1])+
                                      "/tts",**kwargs)
                def post(_,url,**kwargs):
                    path="/tts" if url.endswith("/say") else "/llm"
                    return client.post("http://127.0.0.1:"+str(runner.addresses[0][1])+path,**kwargs)
            self.api.http=Loopback()
            for tid in (1,2):
                opened.clear()
                released.clear()
                await self.s.handle(dict(type="text",turn=tid,model="occamy",text="测试"))
                stage=Dialogue(self.s) if tid==1 else Synthesis(self.s)
                item=Transcript(tid,"测试","occamy") if tid==1 else Phrase(tid,1,"测试")
                task=self.s.background(stage.process(item))
                await asyncio.wait_for(opened.wait(),3)
                await self.s.handle(dict(type="interrupt",turn=tid))
                await asyncio.wait_for(released.wait(),2)
                self.assertTrue(task.cancelled())

    async def test_unknown_turn_and_limits(self):
        await self.s.handle(dict(type="start",model="invalid",turn=1))
        self.assertFalse(self.s.active)
        await self.s.handle(dict(type="start",model="occamy",turn=2))
        await self.s.handle(b"\0")
        self.assertEqual(len(self.s.recording),0)
        await self.s.handle(bytes(1600002))
        self.assertFalse(self.s.active)
        self.assertEqual(self.sent[-1]["type"],"error")

    async def test_synthesis_failure_can_recover(self):
        await self.s.handle(dict(type="text",turn=1,model="occamy",text="好"))
        self.api.speak=AsyncMock(side_effect=TimeoutError)
        voice=Synthesis(self.s)
        await voice.process(Phrase(1,1,"好的。"))
        self.assertTrue(self.sent[-1]["silent"])
        await self.s.handle(dict(type="played",turn=1,segment=1,silent=True))
        self.assertFalse(self.s.history)
        await self.s.handle(dict(type="text",turn=2,model="occamy",text="再试"))
        self.api.speak=AsyncMock()
        await voice.process(Phrase(2,1,"恢复。"))
        self.assertFalse(self.sent[-1]["silent"])

    async def test_notes_are_opt_in_and_bounded(self):
        self.api.relevant=AsyncMock(return_value=["喝茶"])
        await self.s.handle(dict(type="options",notes=["喝茶"]*22))
        await asyncio.sleep(.01)
        self.assertEqual(len(self.s.notes),16)
        self.assertTrue(self.api.relevant.called)
        await self.s.handle(dict(type="options",notes=[]))
        self.assertEqual(self.s.notes,[])
        self.assertEqual(self.api.vectors,{})

    async def test_deleted_note_not_in_pending_prompt(self):
        await self.s.handle(dict(type="text",model="occamy",turn=1,text="喜欢什么？"))
        self.s.notes=["旧便笺"]
        async def lookup(notes, query):
            await self.s.handle(dict(type="options",notes=[]))
            self.api.vectors[notes[0]]=[1.0]
            return notes
        prompts=[]
        async def generate(model, messages):
            prompts.extend(messages)
            yield "什么呀？"
        self.api.relevant,self.api.generate=lookup,generate
        stage=Dialogue(self.s)
        stage.push_frame=AsyncMock()
        await stage.process(Transcript(1,"喜欢什么？","occamy"))
        self.assertNotIn("旧便笺",prompts[0]["content"])
        self.assertFalse(self.api.vectors)


class LocalHostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"local.bin"
        self.patcher=patch.object(preferences,'PATH',self.path)
        self.patcher.start()
        self.host=Host(worker=[sys.executable,"-u","-c",
            "import sys;from app.__main__ import read_packet,send_packet;send_packet(b'J{}');read_packet()"])
        await self.host.open()
        self.client=aiohttp.ClientSession()
        self.url=self.host.address
        self.headers={"Origin":self.url,"X-Call-Key":self.host.token}

    async def asyncTearDown(self):
        await self.client.close()
        await self.host.close()
        self.patcher.stop()
        self.tmp.cleanup()

    async def test_origin_and_host(self):
        for headers in ({},{"Host":"invalid"},{"Origin":"http://localhost:999","X-Call-Key":self.host.token}):
            r=await self.client.post(self.url+"/preferences",headers=headers)
            self.assertIn(r.status,[403,404])
        async with self.client.get(self.url+"/",headers={"Host":"evil.invalid"}) as r:
            self.assertEqual(r.status,403)
        for origin,protocols in (("https://evil.invalid",["caicai",self.host.token]),(self.url,["caicai","bad"])):
            with self.assertRaises(aiohttp.WSServerHandshakeError):
                await self.client.ws_connect(self.url+"/ws",origin=origin,protocols=protocols)

    async def test_files(self):
        for path in ["/","/assets/maid/maid.model3.json","/assets/qwen/catgirl.model3.json",
                     "/call.js","/audio/silero_vad_v5.onnx"]:
            async with self.client.get(self.url+path) as r:
                self.assertEqual(r.status,200)
                self.assertIn("frame-ancestors 'none'",r.headers['Content-Security-Policy'])
                self.assertEqual(r.headers["Cross-Origin-Resource-Policy"],"same-origin")
                await r.read()
        for path in ["/.runtime/preferences.bin","/app/engines.py","/launcher.py","/.git/config"]:
            async with self.client.get(self.url+path) as r:
                self.assertEqual(r.status,404)

    @unittest.skipUnless(os.name=="nt","DPAPI")
    async def test_encrypted_preference_roundtrip(self):
        obj=dict(memory=True,notes="这是一条本机测试便笺",volume=72,model="occamy",asr="whisper")
        async with self.client.post(self.url+"/save",json=obj,headers=self.headers) as r:
            self.assertEqual(r.status,204)
        self.assertNotIn(obj["notes"].encode(),self.path.read_bytes())
        async with self.client.post(self.url+"/preferences",headers=self.headers) as r:
            self.assertEqual(await r.json(),obj)

    @unittest.skipUnless(os.name=="nt","DPAPI")
    async def test_voiceprint_isolated_validated_and_removable(self):
        url=self.url+"/voiceprint"
        center=[1., *([0.]*255)]
        async def post(op,v=None):
            return await self.client.post(url,headers=self.headers,json=dict(op=op,center=v))
        for route in (url,self.url+"/intent"):
            self.assertIn((await self.client.post(route)).status,(403,404))
        self.assertIsNone(await (await post("load")).json())
        for wrong in ([0.]*256,center[:-1],[True]+center[1:],["x"]*256):
            self.assertEqual((await post("save",wrong)).status,400)
        self.assertEqual(await (await post("save",center)).json(),center)
        path=self.path.with_name("voiceprint.bin")
        self.assertNotIn(b"0.0, 0.0, 0.0",path.read_bytes())
        self.assertFalse(self.path.exists())
        preferences.save(dict(volume=55))
        self.assertEqual(await (await post("load")).json(),center)
        self.assertEqual((await self.client.get(self.url+"/.runtime/voiceprint.bin")).status,404)
        self.assertIsNone(await (await post("forget")).json())
        self.assertFalse(path.exists())
        self.assertEqual(preferences.load(),dict(volume=55))
        self.assertEqual((await self.client.post(self.url+"/intent",headers=self.headers,data=b"x")).status,400)

    async def test_concurrent_window_is_refused(self):
        kwargs=dict(origin=self.url,protocols=["caicai",self.host.token])
        async with self.client.ws_connect(self.url+"/ws",**kwargs) as first:
            async with self.client.ws_connect(self.url+"/ws",**kwargs) as second:
                self.assertEqual((await second.receive_json())['type'],"error")
            await first.send_json({})
            self.assertEqual(await first.receive_json(),{})


if __name__ == "__main__":
    unittest.main()
