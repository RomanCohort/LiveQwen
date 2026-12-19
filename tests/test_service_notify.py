from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from app.service_notify import format_requirements, wants_summary_send
from app.service_record import ServiceRecorder


CLOCK = lambda: datetime(2026, 12, 18, 15, 10, tzinfo=timezone(timedelta(hours=8)))
STATE = {
    "title": "客服需求登记页面",
    "summary": "客户希望把每轮对话和需求清单保存到桌面。",
    "requirements": [
        {"text": "开发客服需求登记页面", "status": "已确认", "priority": "高",
         "deadline": "最晚本周五", "acceptance": "桌面可直接打开"},
        {"text": "保存格式待确认", "status": "待确认", "priority": "未说明",
         "deadline": "未说明", "acceptance": "未说明"},
    ],
    "decisions": ["记录放在开发机桌面"],
    "questions": ["是否导出 Word？"],
    "actions": [{"task": "确认保存格式", "owner": "对方", "due": "下一轮", "status": "待办"}],
}


class NotifyFormatTests(unittest.TestCase):
    def test_message_contains_structured_result_and_omits_unknown_fields(self):
        text = format_requirements(STATE)
        self.assertTrue(text.startswith("【菜菜客服 · 需求结果】"))
        self.assertIn("主题：客服需求登记页面", text)
        self.assertIn("1. [已确认] 开发客服需求登记页面（优先级：高；期望时间：最晚本周五；验收或交付：桌面可直接打开）", text)
        self.assertIn("2. [待确认] 保存格式待确认\n", text)
        self.assertNotIn("保存格式待确认（", text)
        self.assertIn("【已确定事项】\n- 记录放在开发机桌面", text)
        self.assertIn("【待确认问题】\n- 是否导出 Word？", text)
        self.assertIn("1. 确认保存格式（负责人：对方；期限：下一轮；状态：待办）", text)
        self.assertIn("客服记录", text)

    def test_long_result_is_truncated_with_pointer_to_desktop(self):
        state = dict(STATE, decisions=["很长的已确定事项" * 40 for _ in range(10)])
        text = format_requirements(state, max_chars=500)
        self.assertLessEqual(len(text), 500)
        self.assertIn("完整版请查看开发机桌面", text)

    def test_explicit_send_request_detection_is_conservative(self):
        for phrase in ("把需求发到微信", "菜菜，把现在整理的需求结果发到我的微信",
                       "请把需求清单发给我", "发到微信给我", "把结果发我微信"):
            self.assertTrue(wants_summary_send(phrase), phrase)
        for phrase in ("需要支持把需求结果发到微信", "以后要做一个发到微信的功能", "今天天气不错"):
            self.assertFalse(wants_summary_send(phrase), phrase)


class NotifyRecorderTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_request_sends_once_and_close_does_not_duplicate(self):
        async def summarize(system, prompt):
            return ('{"title":"客服需求登记页面","summary":"保存对话与需求。","requirements":'
                    '[{"text":"保存到桌面","status":"已确认","priority":"未说明","deadline":"未说明","acceptance":"未说明"}],'
                    '"decisions":[],"questions":[],"actions":[]}')

        sent, notices = [], []

        async def notifier(message):
            sent.append(message)

        async def notify(message):
            notices.append(message)

        with tempfile.TemporaryDirectory() as tmp:
            recorder = ServiceRecorder(Path(tmp), summarizer=summarize, clock=CLOCK, notifier=notifier)
            recorder.notify = notify
            recorder.user("把需求发到微信")
            recorder.assistant_segment(1, "好的，我把当前结果发给你。")
            recorder.finish_turn(1)
            self.assertTrue(recorder.request_send("把需求发到微信"))
            await recorder.close()
            self.assertEqual(len(sent), 1)
            self.assertIn("保存到桌面", sent[0])
            self.assertTrue(any("已发送到你的微信" in message for message in notices))

    async def test_close_auto_sends_without_an_explicit_request(self):
        async def summarize(system, prompt):
            return '{"title":"自动发送","summary":"会话结束发结果。","requirements":[],"decisions":[],"questions":[],"actions":[]}'

        sent = []

        async def notifier(message):
            sent.append(message)

        with tempfile.TemporaryDirectory() as tmp:
            recorder = ServiceRecorder(Path(tmp), summarizer=summarize, clock=CLOCK, notifier=notifier)
            recorder.user("先出一版方案。")
            recorder.assistant_segment(1, "好的。")
            recorder.finish_turn(1)
            await recorder.close()
            self.assertEqual(len(sent), 1)
            self.assertIn("自动发送", sent[0])

    async def test_send_failure_is_reported_and_files_remain(self):
        async def summarize(system, prompt):
            return '{"title":"发送失败","summary":"仍保存桌面。","requirements":[],"decisions":[],"questions":[],"actions":[]}'

        async def broken(message):
            raise RuntimeError("gateway offline")

        notices = []

        async def notify(message):
            notices.append(message)

        with tempfile.TemporaryDirectory() as tmp:
            recorder = ServiceRecorder(Path(tmp), summarizer=summarize, clock=CLOCK, notifier=broken)
            recorder.notify = notify
            recorder.user("把需求结果发给我")
            recorder.assistant_segment(1, "好的。")
            recorder.finish_turn(1)
            recorder.request_send("把需求结果发给我")
            await recorder.close()
            self.assertTrue(any("没能通过微信发出" in message for message in notices))
            self.assertIn("仍保存桌面", (recorder.session_dir / "需求与待办.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
