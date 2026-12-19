import asyncio
from io import BytesIO
import json
from pathlib import Path
import time
import unittest
from unittest.mock import AsyncMock, patch
import wave
import zipfile

import aiohttp
import numpy as np

from meeting.audio import Voices, Segmenter, FRAME, analyze, PlaybackReference
from meeting.bridge import Offline
from meeting.chair import Chair, speech_parts
from meeting.cognition import address, decode, judge, Proposal, readable, review_prompt
from meeting.documents import extract
from meeting.loopback import Resample
from meeting.memory import Memory
from meeting.research import calculate, validate, result_text
from meeting.room import Room
from launcher import Host


class Mechanics(unittest.TestCase):
    def test_names_and_negation(self):
        for text in ("文昭，你怎么看？", "请文昭发言", "文昭帮我算一下", "大小姐你说",
                     "文章你怎么看", "文章你是谁", "温州你叫什么名字", "请问文召你在吗"):
            self.assertEqual(address(text), "direct", text)
        for text in ("文昭刚才说过了", "我刚才说的是文昭", "那篇文章不错", "你觉得呢",
                     "别叫文昭回答", "文章你的中心思想是什么", "这篇文章谁写的"):
            self.assertNotEqual(address(text), "direct", text)
        self.assertEqual(address("文昭，先别说话。"), "stop")
        self.assertEqual(address("菜菜，你怎么看？", "caicai"), "direct")
        self.assertEqual(address("长征你来说", "changzheng"), "direct")
        self.assertEqual(address("刚才菜菜提过这个方案。", "caicai"), "mention")
        self.assertNotEqual(address("文昭，你怎么看？", "changzheng"), "direct")
        self.assertIn("你叫长征", review_prompt("changzheng"))
        self.assertIn("你叫菜菜", review_prompt("caicai"))

    def test_proposal_evidence_and_dedup(self):
        m = Memory()
        row = m.line("现场A", "周五就批准预算", "mic")
        data = dict(act="speak", text="预算里还缺现场费用，先留出这笔钱。", reason="预算缺项", kind="风险")
        self.assertFalse(judge(data, m, "", False))
        data["refs"] = ["L404", "L1"]
        self.assertFalse(judge(data, m, "未见原文", False))
        p = judge(data, m, m.describe(row), False)
        self.assertEqual(p.refs, ["L1"])
        self.assertGreater(p.delay, 1)
        m.line("wz", p.text, "reply")
        self.assertIsNone(judge(data, m, m.describe(row), False))

    def test_no_machine_notation_in_voice(self):
        self.assertEqual(readable("文昭：D1提到的截止时间是周五。[L2]"), "会前资料提到的截止时间是周五。")
        self.assertFalse(readable("<think>private</think>"))
        self.assertFalse(decode("没有可用结果"))
        self.assertEqual(decode('markdown {"act":"listen"}...'), {"act":"listen"})
        sentence="第一项经费还没有计算，剩下两项的预算是3.14万元。请先核对一下。"
        parts=speech_parts(sentence)
        self.assertGreater(len(parts),1)
        self.assertEqual("".join(parts),sentence)
        self.assertTrue(any("3.14" in p for p in parts))

    def test_diarization_is_temporary_and_distinguishes_channels(self):
        a,b,c=np.eye(3)
        s=Voices(a)
        self.assertEqual(s.identify("mic", a,1),"self")
        self.assertEqual(s.identify("mic", b,1),"现场A")
        self.assertEqual(s.identify("mic", c,1),"现场B")
        self.assertEqual(s.identify("mic", b,1),"现场A")
        self.assertEqual(s.identify("mic", (b+c)/2**.5,1),"unknown")
        self.assertEqual(s.identify("remote", a,1),"远端A")
        self.assertEqual(s.identify("remote", a,.25),"unknown")
        self.assertFalse(Voices().groups["mic"])

    def test_resample(self):
        for rate in (44100,48000,96000):
            converter=Resample(rate,2)
            frames=[]
            x=np.tile(np.array([1234,-234],dtype="<i2"),rate)
            for block in np.array_split(x.reshape(-1,2),39):
                frames.extend(converter.feed(block.tobytes()))
            joined=b"".join(frames)+converter.output
            self.assertEqual(len(joined),32000)
            self.assertTrue(np.all(np.frombuffer(joined,"<i2")==500))

    def test_reference_subtracts_playback_and_preserves_simultaneous_speech(self):
        rng=np.random.default_rng(42)
        ref=PlaybackReference()
        speech=rng.normal(0,3300,4096).astype("<i2")
        human=rng.normal(0,1050,1024).astype("<i2")
        ref.update(speech[:2048].tobytes())
        ref.update(speech[2048:].tobytes())
        delayed=(speech[1480:2504]//2).astype("<i2")
        self.assertEqual(ref.filter(delayed.tobytes()),bytes(2048))
        self.assertEqual(ref.filter(human.tobytes()),human.tobytes())
        residual=np.frombuffer(ref.filter((human+delayed).tobytes()),"<i2")
        self.assertGreater(np.corrcoef(residual,human)[0,1],.98)

    def test_tool_boundaries(self):
        self.assertEqual(calculate("mean(1,2,3)*2"), "mean(1,2,3)*2 = 4")
        self.assertEqual(calculate("stdev(3,4,5)"), "stdev(3,4,5) = 1")
        for expression in ("__import__('os')", "1/0", "2**1000000", "().__class__", "3j", "float('inf')"):
            with self.assertRaises(ValueError):
                calculate(expression)
        for tool,query,public in [("web","meeting",False),("papers","内部会议",True),
                                  ("write","text",True),("knowledge","http://127.0.0.1",True)]:
            with self.assertRaises(ValueError):
                validate(tool,query,public)
        self.assertEqual(validate("web","speaker diarization",True),"speaker diarization")
        event={"type":"message_end","toolName":"a","result":{"content":[{"type":"text","text":"ok"}]}}
        self.assertEqual(result_text(event,"a"),"")
        event.update(type="tool_execution_end",isError=False)
        self.assertEqual(result_text(event,"unrelated"),"")
        self.assertEqual(result_text(event,"a"),"ok")
        event["isError"]=True
        self.assertFalse(result_text(event,"a"))

    def test_documents(self):
        self.assertIn("会议",extract("会议".encode("gb18030"),"txt"))
        for kind,path in (("docx","word/document.xml"),("pptx","ppt/slides/slide1.xml")):
            stream=BytesIO()
            with zipfile.ZipFile(stream,"w") as z:
                z.writestr(path,"<r><p><t>会议材料</t></p></r>")
                z.writestr("../external","no")
            self.assertIn("会议材料",extract(stream.getvalue(),kind))
        stream=BytesIO()
        with zipfile.ZipFile(stream,"w") as z:
            z.writestr("xl/worksheets/sheet1.xml",'<r><row><c r="A1"><v>31</v></c></row></r>')
        self.assertIn("A1=31",extract(stream.getvalue(),"xlsx"))
        with self.assertRaises(ValueError):
            extract(b"x","exe")
        self.assertEqual(len(extract(b"a"*121000,"md")),120001)

    @unittest.skipUnless((Path(".runtime/fixtures/8.wav")).exists(),"synthetic fixture not prepared")
    def test_vad_streaming_and_voice(self):
        with wave.open(".runtime/fixtures/8.wav") as f:
            data=bytes(FRAME*10)+f.readframes(f.getnframes())+bytes(FRAME*30)
        segmenter=Segmenter()
        result=[]
        for offset in range(0,len(data)-FRAME,FRAME):
            result.extend(segmenter.consume(data[offset:offset+FRAME]))
        self.assertEqual(sum(kind=="start" for kind,_ in result),1)
        self.assertTrue(any(kind=="partial" for kind,_ in result))
        pcm,text=next(value for kind,value in result if kind=="end")
        self.assertIn("介绍自己",text)
        pieces=analyze(pcm,text)
        self.assertEqual(len(pieces),1)
        self.assertEqual(pieces[0][3].shape,(256,))


class TestMemory(unittest.IsolatedAsyncioTestCase):
    async def test_retrieve_long_discussion_and_remove(self):
        m=Memory()
        first=m.line("现场A","蓝色印刷品定在周四交付","mic")
        for i in range(45):
            m.line("现场B",f"另外讨论题目{i}","mic")
        bridge=AsyncMock()
        bridge.call.side_effect=Offline()
        self.assertIn(first,await m.retrieve("蓝色印刷品",bridge))
        doc=m.document("预算","印刷品预算八千元")[0]
        self.assertIn(doc,await m.retrieve("印刷品预算",bridge))
        m.note("资料","需要复核",[doc.id])
        m.remove("预算")
        self.assertNotIn(doc.id,m.items)
        self.assertFalse(m.cards)
        self.assertNotIn("八千",await m.context("印刷品预算",bridge))

    async def test_retrieval_uses_embedding_order(self):
        m=Memory()
        ds=m.document("计划", "预算"*3000)
        bridge=AsyncMock()
        bridge.call.return_value=[[1.,0.]]+[[0.,1.]]*(len(ds)-1)+[[1.,0.]]
        self.assertEqual((await m.retrieve("资金",bridge))[0].id,ds[-1].id)
        self.assertTrue(bridge.call.called)


class TestFloor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.m=Memory()
        self.sent=[]
        async def emit(kind,**d):
            self.sent.append((kind,d))
        self.bridge=AsyncMock()
        self.bridge.call.return_value={"mp3":"AA","rate":1.5}
        self.c=Chair(self.m,self.bridge,emit)
        self.c.running=True
        self.c.reasoner.review=AsyncMock(return_value=Proposal("核对后再定。",["L1"],"有风险","normal",False))

    async def asyncTearDown(self):
        await self.c.close()

    async def say(self,text):
        row=self.m.line("现场A",text,"mic")
        await self.c.line(row)
        self.c.last_sound=time.monotonic()-8
        return row

    async def test_silent_and_named(self):
        self.c.mode="silent"
        await self.say("文昭，你怎么看？")
        self.assertFalse(self.c.job)
        self.c.mode="named"
        await self.say("文昭刚才说了，决定十点交。")
        self.assertFalse(self.c.job)
        await self.say("文昭，请你说。")
        await self.c.job
        self.assertTrue(self.c.speaking)
        self.assertEqual(len(self.m.lines),3)
        await self.c.played(999,True)
        self.assertEqual(len(self.m.lines),3)
        await self.c.played(self.c.speech_id,True)
        self.assertEqual(self.m.lines[-1].speaker,"wz")
        self.assertTrue(self.c.echo("核对后再定"))

    async def test_meeting_role_switch_updates_persona_and_speaker_name(self):
        for role,name in (("changzheng","长征"),("caicai","菜菜"),("qwen","文昭")):
            await self.c.configure("named",True,False,role)
            self.assertEqual(self.c.reasoner.character,role)
            self.assertEqual(self.m.names["wz"],name)
        row=self.m.line("wz","我是菜菜。","reply",0)
        row.label="菜菜"
        self.m.names["wz"]="长征"
        self.assertIn("[L1 菜菜]",self.m.describe(row))
        with self.assertRaises(ValueError):
            await self.c.configure("named",True,False,"unknown")

    async def test_human_starts_while_tts_pending(self):
        gate=asyncio.Event()
        async def wait_tts(*args,**kwargs):
            gate.set()
            await asyncio.sleep(.03)
            return {"mp3":"AA","rate":1}
        self.bridge.call.side_effect=wait_tts
        await self.say("决定明天十点交。")
        await gate.wait()
        self.c.sound("mic",True)
        await asyncio.sleep(.16)
        self.assertFalse(any(k=="say" for k,_ in self.sent))
        self.c.reasoner.review.return_value=None
        await self.say("已调整为周四十一点。")
        self.c.sound("mic",False)
        self.c.last_sound-=8
        await self.c.job
        self.assertFalse(any(k=="say" for k,_ in self.sent))

    async def test_hand_is_revoked_or_approved(self):
        self.c.mode="hand"
        await self.say("最终定了")
        await self.c.job
        self.assertTrue(self.c.holding)
        self.assertFalse(self.c.speaking)
        self.c.reasoner.review.return_value=None
        await self.say("已经调整过了")
        await self.c.job
        self.assertIsNone(self.c.holding)
        await self.c.approve()
        self.assertFalse(self.c.speaking)
        self.c.reasoner.review.return_value=Proposal("周三还没有负责人。",["L3"],"有遗漏","high",False)
        await self.say("决定周三开始")
        await self.c.job
        await self.c.approve()
        await self.c.job
        self.assertTrue(self.c.speaking)
        await self.c.stop_speech()
        await self.c.played(self.c.speech_id,True)
        self.assertNotEqual(self.m.lines[-1].speaker,"wz")

    async def test_review_without_gemma_and_cooldown(self):
        for i in range(5):
            await self.say(f"这个方案包括第{i}份材料")
        await self.c.job
        self.c.reasoner.review.assert_awaited_once()
        await self.c.played(self.c.speech_id,True)
        await self.say("决定了")
        await self.c.job
        self.c.reasoner.review.assert_awaited_once()
        await self.say("文昭，你还有意见吗")
        await self.c.job
        self.assertEqual(self.c.reasoner.review.await_count,2)

    async def test_lookup_rechecked_and_caption_only(self):
        self.c.audible=False
        self.c.reasoner.review.side_effect=[("calc","sum(12,18)"),Proposal("合计三十。",["K1"],"计算","normal",True)]
        await self.say("文昭帮忙算一下")
        await self.c.job
        self.assertIn("30",self.m.tools[0].text)
        self.assertEqual(self.c.reasoner.review.call_count,2)
        self.bridge.call.assert_not_called()
        self.assertTrue(self.c.speaking)

    async def test_voice_request_to_stop(self):
        await self.say("文昭你来说")
        await self.c.job
        await self.say("文昭先别说话")
        self.assertFalse(self.c.speaking)
        self.assertTrue(any(k=="interrupt" for k,_ in self.sent))


class TestBoundary(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(Path(".runtime/fixtures/8.wav").is_file(), "synthetic fixture not prepared")
    async def test_pause_and_end_drain_incomplete_phrase_without_reply(self):
        ws=AsyncMock()
        ws.closed=False
        room=Room(ws,AsyncMock())
        with wave.open(".runtime/fixtures/8.wav") as f:
            samples=np.frombuffer(f.readframes(f.getnframes()),"<i2").astype(np.int32)
        cut=int(np.where(abs(samples)>450)[0][-1])+1800
        data=samples[:cut].astype("<i2").tobytes()
        data+=bytes(-len(data)%FRAME)
        for i,phase in enumerate(("paused","ended"),1):
            await room.start({"source":"mic","consent":True})
            lane=room.lanes["mic"]
            for j in range(0,len(data),FRAME*4):
                lane.push(data[j:j+FRAME*4])
            await room.pause(phase)
            self.assertEqual(room.phase,phase)
            self.assertTrue(lane.closed)
            self.assertEqual(len(room.memory.lines),i)
            self.assertIn("介绍自己",room.memory.lines[-1].text)
            self.assertFalse(room.chair.busy or room.chair.work or room.transcribing)
        room.bridge.call.assert_not_called()
        events=[json.loads(c.args[0])["type"] for c in ws.send_str.await_args_list]
        self.assertNotIn("say",events)
        self.assertLess(events.index("line"),events.index("paused"))
        self.assertEqual(events[-1],"ended")

    async def test_empty_local_transcript_never_uploads_audio_without_opt_in(self):
        ws=AsyncMock()
        ws.closed=False
        room=Room(ws,AsyncMock())
        room.phase="live"
        room.bridge.call.return_value="复核结果"
        with patch("meeting.room.analyze",return_value=[(0,b"demo","",None,0)]):
            await room._analyze("x","mic",time.monotonic(),b"demo","",0)
            room.bridge.call.assert_not_called()
            self.assertFalse(room.memory.lines)
            await room.audio("mic","fallback",None)
            self.assertIn("未发送录音",ws.send_str.await_args.args[0])
            room.settings["whisper"]=True
            await room._analyze("y","mic",time.monotonic(),b"demo","",0)
            room.bridge.call.assert_awaited_once_with("asr",timeout=14,pcm="ZGVtbw==")
            self.assertEqual(room.memory.lines[-1].text,"复核结果")

    async def test_pending_whisper_cancelled_on_end_local_text_retained(self):
        ws=AsyncMock()
        ws.closed=False
        room=Room(ws,AsyncMock())
        await room.start({"source":"text","consent":True,"whisper":True})
        started=asyncio.Event()
        async def hang(*args,**kwargs):
            started.set()
            await asyncio.Event().wait()
        room.bridge.call.side_effect=hang
        with patch("meeting.room.analyze",return_value=[(0,b"demo","最后一句",None,0)]):
            await room.audio("mic","end",(b"demo","最后一句"))
            await asyncio.wait_for(started.wait(),2)
            await asyncio.wait_for(room.pause("ended"),2)
        self.assertEqual(room.memory.lines[-1].text,"最后一句")
        self.assertFalse(room.chair.busy or room.transcribing or room.chair.work)

    async def test_meeting_and_material_require_origin_and_key(self):
        with patch("preferences.load",return_value={}):
            host=Host()
            await host.open()
            try:
                async with aiohttp.ClientSession() as client:
                    for origin,key in ((host.address,"invalid"),("https://invalid.example",host.token)):
                        with self.assertRaises(aiohttp.WSServerHandshakeError):
                            await client.ws_connect(host.address+"/meeting",origin=origin,protocols=["meeting",key])
                        async with client.post(host.address+"/material",data=b"x",
                                               headers={"X-Call-Key":key,"Origin":origin}) as res:
                            self.assertIn(res.status,(403,404))
                    for path in ("/meeting/room.py","/meeting/pi_guard.mjs","/app/meeting_services.py"):
                        async with client.get(host.address+path) as res:
                            self.assertEqual(res.status,404)
                    headers={"X-Call-Key":host.token,"Origin":host.address,"X-Document-Type":"md"}
                    async with client.post(host.address+"/material",data="项目".encode(),headers=headers) as res:
                        self.assertEqual((await res.json())["text"],"项目")
            finally:
                await host.close()

    async def test_setup_and_end_do_not_collect_audio(self):
        ws=AsyncMock()
        ws.closed=False
        room=Room(ws,AsyncMock())
        with self.assertRaises(ValueError):
            await room.start({"source":"system"})
        await room.handle({"type":"note","text":"不应入库"})
        self.assertFalse(room.memory.lines)
        await room.handle({"type":"config","mode":"silent"})
        await room.start({"source":"text","consent":True})
        self.assertFalse(room.lanes)
        await room.handle({"type":"note","text":"讨论内容"})
        await room.handle({"type":"end"})
        await room.handle({"type":"note","text":"已结束"})
        self.assertEqual(len(room.memory.lines),1)
        self.assertFalse(room.chair.work)


if __name__ == "__main__":
    unittest.main()
