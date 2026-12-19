import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp

import preferences
from app.engines import Engines
from app.interview import Interview, parse_plan, parse_report
from app.session import Session, Whisper, Dialogue, Transcript
from launcher import Host


class InterviewParsingTests(unittest.TestCase):
    def test_plan_parses_json_fence_and_numbered_lines(self):
        self.assertEqual(parse_plan('["问题一","问题二","问题三"]', 2), ["问题一", "问题二"])
        self.assertEqual(parse_plan('```json\n["甲","乙"]\n```', 5), ["甲", "乙"])
        self.assertEqual(parse_plan("1. 介绍一个项目\n2、为什么离开\n- 期望薪资", 5),
                         ["介绍一个项目", "为什么离开", "期望薪资"])
        self.assertEqual(parse_plan("<think>先想</think>不是数组", 3), ["不是数组"])

    def test_report_normalizes_scores_verdict_and_limits(self):
        raw = '```json\n' + json.dumps({
            "overall": "82分", "verdict": "不会通过", "summary": "整体不错。",
            "dimensions": [{"name": "岗位匹配度", "score": 91, "comment": "贴合"}],
            "questions": [{"question": "介绍项目", "answer_summary": "讲了推荐系统",
                           "score": 80, "feedback": "清楚", "better": "补充指标"}],
            "strengths": ["结构清晰"], "weaknesses": "细节偏少",
            "suggestions": ["用数据说明结果"], "next_steps": ["准备两个 STAR 故事"]
        }, ensure_ascii=False) + "\n```"
        report = parse_report(raw)
        self.assertEqual(report["overall"], 82)
        self.assertEqual(report["verdict"], "暂不建议通过")
        self.assertEqual(report["weaknesses"], ["细节偏少"])
        self.assertEqual(report["dimensions"][0]["score"], 91)
        self.assertEqual(report["questions"][0]["question"], "介绍项目")
        self.assertGreaterEqual(parse_report('{"overall": 140, "verdict": "建议通过", "summary": "x"}')["overall"], 100)
        self.assertIsNone(parse_report("没有结构化内容"))
        self.assertIsNone(parse_report('{"unrelated": true}'))

    def test_interview_prompt_contains_role_context_and_limits(self):
        item = Interview({"position": "后端工程师", "jd": "负责服务" * 2000, "resume": "简历" * 3000,
                          "count": 99, "style": "technical", "level": "senior"})
        self.assertEqual(item.count, 10)
        self.assertLessEqual(len(item.jd), 4000)
        self.assertLessEqual(len(item.resume), 4000)
        item.questions = ["请介绍一个项目。"]
        prompt = item.prompt(opening=True)
        self.assertIn("面试岗位是「后端工程师」", prompt)
        self.assertIn("技术面", prompt)
        self.assertIn("请介绍一个项目。", prompt)
        self.assertIn("这是面试开场", prompt)
        item.add_user("我做过推荐系统。")
        item.add_assistant("请具体说说。")
        item.add_assistant("用了什么指标？")
        self.assertIn("候选人：我做过推荐系统。", item.transcript_text())
        self.assertIn("面试官：请具体说说。用了什么指标？", item.transcript_text())


class InterviewSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = Engines(None)
        self.sent = []

        async def write(value):
            self.sent.append(value)

        self.s = Session(self.api, write)
        self.s.worker = AsyncMock()

    async def asyncTearDown(self):
        await self.s.close()

    async def test_prepare_opening_turns_report_and_reset(self):
        self.complete_calls = []

        async def complete(model, messages, **kwargs):
            self.complete_calls.append((model, messages))
            if len(self.complete_calls) == 1:
                return '["请介绍一下自己。","说说你最有代表性的项目。"]'
            return json.dumps({
                "overall": 84, "verdict": "建议通过", "summary": "回答具体。",
                "dimensions": [{"name": "岗位匹配度", "score": 85, "comment": "贴近岗位"}],
                "questions": [{"question": "介绍项目", "answer_summary": "推荐系统",
                               "score": 84, "feedback": "清楚", "better": "补充结果数据"}],
                "strengths": ["条理清楚"], "weaknesses": ["指标不足"],
                "suggestions": ["量化结果"], "next_steps": ["准备数据"]
            }, ensure_ascii=False)

        self.api.complete = complete
        await self.s.handle(dict(type="interview", action="prepare", requestId=7, model="qwen4",
                                 position="后端工程师", jd="负责后端服务", resume="三年 Python",
                                 style="technical", level="senior", count=2))
        for _ in range(40):
            if any(m.get("type") == "interview_prepared" for m in self.sent):
                break
            await asyncio.sleep(.01)
        prepared = [m for m in self.sent if m.get("type") == "interview_prepared"][-1]
        self.assertEqual((prepared["requestId"], prepared["ok"], prepared["count"]), (7, True, 2))
        self.assertIn("后端工程师", self.complete_calls[0][1][1]["content"])
        self.assertEqual(self.s.interview.questions,
                         ["请介绍一下自己。", "说说你最有代表性的项目。"])

        await self.s.handle(dict(type="opening", turn=1, character="qwen", model="qwen4"))
        request = self.s.worker.queue_frame.await_args.args[0]
        self.assertTrue(request.opening)
        self.assertEqual(request.text, "")

        prompts = []

        async def generate(model, messages):
            prompts.append(messages)
            yield "你好，我是面试官文昭。" if len(prompts) == 1 else "请具体说说你的项目。"

        self.api.generate = generate
        whisper = Whisper(self.s)
        whisper.push_frame = AsyncMock()
        await whisper.process(request)
        frame = whisper.push_frame.await_args.args[0]
        self.assertTrue(frame.opening)
        self.assertEqual(frame.text, "")
        stage = Dialogue(self.s)
        stage.push_frame = AsyncMock()
        await stage.process(frame)
        self.assertIn("面试官", prompts[0][0]["content"])
        self.assertIn("后端工程师", prompts[0][0]["content"])
        self.assertIn("这是面试开场", prompts[0][0]["content"])
        self.assertEqual(self.s.history, [])

        self.s.pending[1] = "你好，我是面试官文昭。"
        self.s.accepted[1] = True
        await self.s.handle(dict(type="played", turn=1, segment=1))
        self.assertEqual(self.s.history[-1]["role"], "assistant")

        await self.s.handle(dict(type="text", turn=2, model="qwen4", text="我做过一个推荐系统。"))
        stage2 = Dialogue(self.s)
        stage2.push_frame = AsyncMock()
        await stage2.process(Transcript(2, "我做过一个推荐系统。", "qwen4"))
        self.assertEqual(self.s.interview.transcript,
                         [["assistant", "你好，我是面试官文昭。"], ["user", "我做过一个推荐系统。"]])
        self.s.pending[1] = "请具体说说你的项目。"
        self.s.accepted[1] = True
        await self.s.handle(dict(type="played", turn=2, segment=1))

        await self.s.handle(dict(type="interview_end", requestId=9, model="qwen4"))
        for _ in range(40):
            if any(m.get("type") == "interview_report" for m in self.sent):
                break
            await asyncio.sleep(.01)
        report = [m for m in self.sent if m.get("type") == "interview_report"][-1]
        self.assertEqual((report["requestId"], report["ok"]), (9, True))
        self.assertEqual(report["report"]["overall"], 84)
        self.assertIn("我做过一个推荐系统。", self.complete_calls[-1][1][1]["content"])
        self.assertIsNone(self.s.interview)
        self.assertEqual(self.s.histories["qwen"], [])

    async def test_opening_requires_ready_interview_and_reset_clears(self):
        await self.s.handle(dict(type="opening", turn=1, character="qwen", model="qwen4"))
        self.assertFalse(self.s.worker.queue_frame.called)
        self.s.interview = Interview({"position": "测试", "count": 2})
        self.s.interview.ready = True
        self.s.histories["qwen"] = [{"role": "user", "content": "旧对话"}]
        await self.s.handle(dict(type="opening", turn=2, character="qwen", model="qwen4"))
        self.assertEqual(self.s.histories["qwen"], [])
        await self.s.handle(dict(type="interview_reset"))
        self.assertIsNone(self.s.interview)
        self.assertEqual(self.s.histories["qwen"], [])
        await self.s.handle(dict(type="text", turn=3, model="occamy", text="普通聊天"))
        last_frame = self.s.worker.queue_frame.await_args.args[0]
        self.assertEqual(last_frame.text, "普通聊天")

    async def test_plan_and_report_failures_are_reported(self):
        async def fail(*args, **kwargs):
            raise TimeoutError

        self.api.complete = fail
        await self.s.handle(dict(type="interview", action="prepare", requestId=3, model="qwen4",
                                 position="测试", jd="描述", count=2))
        for _ in range(40):
            if any(m.get("type") == "interview_prepared" for m in self.sent):
                break
            await asyncio.sleep(.01)
        prepared = [m for m in self.sent if m.get("type") == "interview_prepared"][-1]
        self.assertFalse(prepared["ok"])
        self.assertIn("没有响应", prepared["message"])

        self.s.interview = Interview({"position": "测试", "jd": "描述", "count": 2})
        self.s.interview.ready = True
        await self.s.handle(dict(type="interview_end", requestId=4, model="qwen4"))
        for _ in range(40):
            if any(m.get("type") == "interview_report" for m in self.sent):
                break
            await asyncio.sleep(.01)
        report = [m for m in self.sent if m.get("type") == "interview_report"][-1]
        self.assertFalse(report["ok"])
        self.assertIn("失败", report["message"])
        self.assertIsNone(self.s.interview)


class InterviewHostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "local.bin"
        self.patcher = patch.object(preferences, "PATH", self.path)
        self.patcher.start()
        self.records = Path(self.tmp.name) / "records"
        self.env = patch.dict(os.environ, {"CAICAI_INTERVIEW_RECORDS": str(self.records)})
        self.env.start()
        self.host = Host(worker=[sys.executable, "-u", "-c",
            "import sys;from app.__main__ import read_packet,send_packet;send_packet(b'J{}');read_packet()"])
        await self.host.open()
        self.client = aiohttp.ClientSession()
        self.url = self.host.address
        self.headers = {"Origin": self.url, "X-Call-Key": self.host.token}

    async def asyncTearDown(self):
        await self.client.close()
        await self.host.close()
        self.env.stop()
        self.patcher.stop()
        self.tmp.cleanup()

    async def test_report_endpoint_sanitizes_and_saves(self):
        body = {"name": "后端/工程师:*?", "markdown": "# 评估报告\n\n- 通过"}
        for headers in ({}, {"Origin": "http://evil.invalid", "X-Call-Key": self.host.token},
                        {"Origin": self.url, "X-Call-Key": "bad"}):
            res = await self.client.post(self.url + "/interview/report", json=body, headers=headers)
            self.assertIn(res.status, (403, 404))
        res = await self.client.post(self.url + "/interview/report", json=body, headers=self.headers)
        self.assertEqual(res.status, 200)
        saved = Path((await res.json())["path"])
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.name, "后端_工程师_.md")
        self.assertTrue(saved.resolve().is_relative_to(self.records.resolve()))
        self.assertEqual(saved.read_text(encoding="utf-8"), "# 评估报告\n\n- 通过")
        res2 = await self.client.post(self.url + "/interview/report", json=body, headers=self.headers)
        self.assertNotEqual(Path((await res2.json())["path"]).parent, saved.parent)
        bad = await self.client.post(self.url + "/interview/report",
                                     json={"name": "x", "markdown": "  "}, headers=self.headers)
        self.assertEqual(bad.status, 400)


if __name__ == "__main__":
    unittest.main()
