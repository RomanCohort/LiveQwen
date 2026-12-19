from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from app.service_record import ServiceRecorder, parse_summary


CLOCK = lambda: datetime(2026, 12, 18, 14, 35, tzinfo=timezone(timedelta(hours=8)))


class ServiceRecorderTests(unittest.IsolatedAsyncioTestCase):
    async def test_transcript_is_immediate_and_requirements_follow_confirmed_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            async def summarize(system, prompt):
                calls.append((system, prompt))
                return """<think>整理中</think>
```json
{"title":"客服页面",
 "summary":"来访者希望客服页面自动保存需求。",
 "requirements":[
   {"text":"每轮对话保存为 Markdown","status":"已确认","priority":"高","deadline":"本周五","acceptance":"桌面可直接打开"},
   {"text":"增加导出 PDF 按钮","status":"未确认","priority":"超高","deadline":"","acceptance":""}
 ],
 "decisions":["记录放在开发机桌面"],
 "questions":["是否需要多人同时接待？"],
 "actions":[{"task":"先确认交付格式","owner":"菜菜","due":"下一轮","status":"待办"}]}
```"""

            recorder = ServiceRecorder(Path(tmp), summarizer=summarize, clock=CLOCK)
            recorder.user("我想让客服页面自动记录需求，最好本周五前能用。")
            recorder.assistant_segment(1, "好的，我先确认一下：")
            recorder.assistant_segment(1, "最重要的是保存成 Markdown 吗？")
            folder = recorder.session_dir
            self.assertEqual(folder, Path(tmp) / "2026-12-18_1435")
            raw = (folder / "对话记录.md").read_text(encoding="utf-8")
            self.assertIn("来访者", raw)
            self.assertIn("我想让客服页面自动记录需求", raw)
            self.assertIn("好的，我先确认一下：最重要的是保存成 Markdown 吗？", raw)
            self.assertIn("尚未完成第一次提炼", (folder / "需求与待办.md").read_text(encoding="utf-8"))

            recorder.finish_turn(1)
            recorder.finish_turn(1)
            await recorder.close()

            summary = (folder / "需求与待办.md").read_text(encoding="utf-8")
            self.assertEqual(len(calls), 1)
            self.assertIn("已有需求台账", calls[0][1])
            self.assertIn("期限保留对方原话", calls[0][0])
            self.assertIn("## 已确认需求", summary)
            self.assertIn("每轮对话保存为 Markdown", summary)
            self.assertIn("期望时间：本周五", summary)
            self.assertIn("桌面可直接打开", summary)
            self.assertIn("## 待确认需求", summary)
            self.assertIn("增加导出 PDF 按钮", summary)
            self.assertIn("优先级：未说明", summary)
            self.assertIn("记录放在开发机桌面", summary)
            self.assertIn("是否需要多人同时接待？", summary)
            self.assertIn("先确认交付格式（负责人：菜菜；期限：下一轮；状态：待办）", summary)

    async def test_extractor_failure_keeps_raw_text_and_notifies_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            async def broken(system, prompt):
                raise RuntimeError("model offline")

            notices = []

            async def notify(message):
                notices.append(message)

            recorder = ServiceRecorder(Path(tmp), summarizer=broken, clock=CLOCK)
            recorder.notify = notify
            recorder.user("请记下来：交付物要包含操作手册。")
            recorder.assistant_segment(1, "好的，我记下了。")
            recorder.finish_turn(1)
            await recorder.close()
            raw = (recorder.session_dir / "对话记录.md").read_text(encoding="utf-8")
            summary = (recorder.session_dir / "需求与待办.md").read_text(encoding="utf-8")
            self.assertIn("交付物要包含操作手册", raw)
            self.assertIn("对话原文已完整保留", summary)
            self.assertEqual(len(notices), 1)
            self.assertIn("需求清单", notices[0])

    async def test_extractor_retries_one_transient_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            attempts = []

            async def flaky(system, prompt):
                attempts.append(1)
                if len(attempts) == 1:
                    return "这不是合法 JSON"
                return '{"title":"交付","summary":"先出方案","requirements":[],"decisions":[],"questions":[],"actions":[]}'

            recorder = ServiceRecorder(Path(tmp), summarizer=flaky, clock=CLOCK)
            recorder.retry_delay = 0
            recorder.user("先出一版方案。")
            recorder.assistant_segment(1, "好的。")
            recorder.finish_turn(1)
            await recorder.close()
            summary = (recorder.session_dir / "需求与待办.md").read_text(encoding="utf-8")
            self.assertEqual(len(attempts), 2)
            self.assertIn("先出方案", summary)
            self.assertNotIn("暂时没有成功", summary)

    async def test_same_minute_sessions_use_distinct_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = ServiceRecorder(Path(tmp), clock=CLOCK)
            second = ServiceRecorder(Path(tmp), clock=CLOCK)
            self.assertEqual(first.session_dir.name, "2026-12-18_1435")
            self.assertEqual(second.session_dir.name, "2026-12-18_1435-2")
            await first.close()
            await second.close()

    def test_parser_rejects_non_summary(self):
        with self.assertRaises(ValueError):
            parse_summary("这不是 JSON")
        with self.assertRaises(ValueError):
            parse_summary('{"foo":"bar"}')


if __name__ == "__main__":
    unittest.main()
