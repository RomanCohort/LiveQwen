"""Persist service dialogue text and incrementally organize requirements on disk."""
import asyncio
import contextlib
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
import re
import secrets

import aiohttp

from .engines import MODELS
from .service_notify import format_requirements, wants_summary_send


SUMMARY_PROMPT = """你是数字客服的需求记录员。只根据对话原文和已有台账更新记录，不臆测、不编造承诺。
只输出一个 JSON 对象，不要 Markdown 代码块或解释。结构：
{"title":"项目或会话主题","summary":"一两句话概述","requirements":[{"text":"需求内容","status":"已确认或待确认","priority":"高、中、低或未说明","deadline":"期望时间或未说明","acceptance":"验收或交付要求或未说明"}],"decisions":["已确定事项"],"questions":["仍需向对方确认的问题"],"actions":[{"task":"下一步动作","owner":"我方、对方、双方或未说明","due":"期限或未说明","status":"待办"}]}
规则：
1. 对方明确提出的功能、服务、交付物、限制、时间和验收标准写入 requirements。对方尚未确认的猜测、建议或助手提议只能标为“待确认”。
2. 对方确认、补充、纠正或否定时，更新或删除对应条目，合并重复项，不把已取消内容留在台账。
3. priority 只能是“高”“中”“低”“未说明”；未知的期限、负责人和验收标准写“未说明”，不要自行承诺。期限保留对方原话（例如“本周五”“月底前”），不要自行换算或猜测具体日期；只有原文明确写出日期时才写日期。
4. decisions 只写双方已明确同意的事；questions 写影响需求落地但还没问清的问题；actions 写已经明确的后续动作。
5. 即使本轮没有发现新需求，也要返回更新后的完整台账。"""


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _choice(value, allowed, default):
    value = _text(value, 30)
    for key in allowed:
        if value.lower() == key.lower():
            return key
    return default


def _strings(value, limit=40, width=600):
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        text = _text(item if isinstance(item, str) else "", width)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def sanitize_summary(data):
    keys = {"title", "summary", "requirements", "decisions", "questions", "actions"}
    if not isinstance(data, dict) or not keys.intersection(data):
        raise ValueError("summary must be an object with known fields")
    requirements = []
    raw = data.get("requirements", [])
    if isinstance(raw, list):
        for row in raw[:40]:
            if isinstance(row, str):
                row = {"text": row}
            if not isinstance(row, dict):
                continue
            text = _text(row.get("text") or row.get("requirement"), 500)
            if not text:
                continue
            requirements.append({
                "text": text,
                "status": _choice(row.get("status"), ("已确认", "待确认"), "待确认"),
                "priority": _choice(row.get("priority"), ("高", "中", "低", "未说明"), "未说明"),
                "deadline": _text(row.get("deadline"), 120) or "未说明",
                "acceptance": _text(row.get("acceptance"), 400) or "未说明",
            })
    actions = []
    raw = data.get("actions", [])
    if isinstance(raw, list):
        for row in raw[:40]:
            if isinstance(row, str):
                row = {"task": row}
            if not isinstance(row, dict):
                continue
            task = _text(row.get("task") or row.get("action"), 400)
            if task:
                actions.append({
                    "task": task,
                    "owner": _text(row.get("owner"), 40) or "未说明",
                    "due": _text(row.get("due"), 120) or "未说明",
                    "status": _text(row.get("status"), 40) or "待办",
                })
    return {
        "title": _text(data.get("title"), 160),
        "summary": _text(data.get("summary"), 1000),
        "requirements": requirements,
        "decisions": _strings(data.get("decisions")),
        "questions": _strings(data.get("questions")),
        "actions": actions,
    }


def parse_summary(raw):
    if not isinstance(raw, str):
        raise ValueError("empty summary")
    text = re.sub(r"<(think|analysis|reasoning)>.*?</\1>", "", raw, flags=re.I | re.S).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:] if lines and lines[0].strip().startswith("```") else lines
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("summary does not contain JSON") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("invalid summary JSON") from exc
    return sanitize_summary(data)


async def qwen_summary(http, system, prompt):
    port, name = MODELS["qwen4"]
    body = {
        "model": name,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "stream": False, "temperature": 0, "max_tokens": 1800,
        "reasoning_effort": "none",
    }
    async with http.post(f"http://127.0.0.1:{port}/v1/chat/completions", json=body,
                         timeout=aiohttp.ClientTimeout(total=48, connect=4, sock_read=40)) as res:
        res.raise_for_status()
        message = (await res.json(content_type=None))["choices"][0]["message"]
        answer = message.get("content") or ""
    answer = re.sub(r"<(think|analysis|reasoning)>.*?</\1>", "", answer, flags=re.I | re.S)
    if not answer.strip() or re.search(r"</?(?:think|analysis|reasoning)>", answer, re.I):
        raise ValueError("empty summary response")
    return answer


def _atomic_write(path, text):
    tmp = path.with_name("." + path.name + "." + secrets.token_hex(4) + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fp:
            fp.write(text)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


class ServiceRecorder:
    def __init__(self, root, summarizer=None, clock=None, notifier=None):
        self.root = Path(root)
        self.summarizer = summarizer
        self.notifier = notifier
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.started = self.clock()
        self.root.mkdir(parents=True, exist_ok=True)
        base = self.started.strftime("%Y-%m-%d_%H%M")
        session, index = self.root / base, 2
        while True:
            try:
                session.mkdir()
                break
            except FileExistsError:
                session, index = self.root / f"{base}-{index}", index + 1
        self.session_dir = session
        self.transcript_path = session / "对话记录.md"
        self.summary_path = session / "需求与待办.md"
        self.messages = []
        self.state = None
        self.revision = 0
        self.scheduled_revision = -1
        self.notify = None
        self._pending = False
        self._task = None
        self._closed = False
        self._notified = False
        self._failed = False
        self._last_notified_digest = None
        self._notify_lock = asyncio.Lock()
        self._send_task = None
        self.retry_delay = .6
        self._write_transcript()
        self._write_summary()

    def _stamp(self):
        return self.clock().strftime("%H:%M:%S")

    def _render_transcript(self):
        lines = [
            "# 菜菜 · 客服对话记录", "",
            f"- 开始时间：{self.started.strftime('%Y-%m-%d %H:%M:%S %z')}",
            "- 原始语音：不保存，仅记录识别后的文字",
            "- 需求台账：[需求与待办.md](./需求与待办.md)", "", "---", "",
        ]
        for message in self.messages:
            who = "来访者" if message["role"] == "user" else "菜菜"
            lines.extend([f"### {message['time']} · {who}", "", message["text"], ""])
        return "\n".join(lines).rstrip() + "\n"

    def _write_transcript(self):
        _atomic_write(self.transcript_path, self._render_transcript())

    def _write_summary(self):
        updated = self.clock().strftime("%Y-%m-%d %H:%M:%S")
        lines = ["# 需求与待办", "", f"> 最近更新：{updated}",
                 "> 本文件由菜菜根据对话自动整理；未经确认的内容请以原文为准。", ""]
        state = self.state
        if state is None:
            notice = ("自动提炼暂时没有成功，对话原文已完整保留，下一轮会继续整理。"
                      if self._failed else "尚未完成第一次提炼。每轮回复结束后会自动更新；完整原文见"
                      " [对话记录.md](./对话记录.md)。")
            lines.extend(["## 状态", "", notice, ""])
        else:
            lines.extend(["## 项目概要", "", state["summary"] or state["title"] or "待补充", ""])
            grouped = {"已确认": [], "待确认": []}
            for item in state["requirements"]:
                grouped[item["status"]].append(item)
            for status in ("已确认", "待确认"):
                lines.extend([f"## {status}需求", ""])
                if not grouped[status]:
                    lines.extend(["- 暂无", ""])
                for item in grouped[status]:
                    lines.extend([
                        f"- **{item['text']}**",
                        f"  - 优先级：{item['priority']}；期望时间：{item['deadline']}",
                        f"  - 验收或交付：{item['acceptance']}", "",
                    ])
            for heading, key in (("已确定事项", "decisions"), ("待确认问题", "questions")):
                lines.extend([f"## {heading}", ""])
                lines.extend([f"- {value}" for value in state[key]] or ["- 暂无"])
                lines.append("")
            lines.extend(["## 下一步行动", ""])
            if not state["actions"]:
                lines.append("- 暂无")
            for action in state["actions"]:
                lines.append(f"- {action['task']}（负责人：{action['owner']}；期限：{action['due']}；"
                             f"状态：{action['status']}）")
            lines.append("")
        _atomic_write(self.summary_path, "\n".join(lines).rstrip() + "\n")

    def user(self, text):
        if self._closed or not isinstance(text, str) or not text.strip():
            return
        self.messages.append({"role": "user", "turn": None, "text": text.strip()[:4000], "time": self._stamp()})
        self.revision += 1
        self._write_transcript()

    def assistant_segment(self, turn, text):
        if self._closed or not isinstance(text, str) or not text:
            return
        last = self.messages[-1] if self.messages else None
        if last and last["role"] == "assistant" and last["turn"] == turn:
            last["text"] = (last["text"] + text)[:12000]
        else:
            self.messages.append({"role": "assistant", "turn": turn, "text": text[:12000], "time": self._stamp()})
        self.revision += 1
        self._write_transcript()

    def _prompt(self):
        transcript = self._render_transcript()
        if len(transcript) > 18000:
            transcript = transcript[-18000:]
        previous = json.dumps(self.state or {}, ensure_ascii=False, separators=(",", ":"))
        return ("已有需求台账（JSON）：\n" + previous + "\n\n对话记录（Markdown，越靠后越新）：\n" +
                transcript + "\n请返回更新后的完整需求台账 JSON。")

    async def _extract_once(self):
        state = None
        for attempt in range(2):
            try:
                raw = await self.summarizer(SUMMARY_PROMPT, self._prompt())
                state = parse_summary(raw)
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                if attempt == 0 and self.retry_delay:
                    await asyncio.sleep(self.retry_delay)
        if state is None:
            self._failed = True
            self._write_summary()
            if not self._notified:
                self._notified = True
                if self.notify is not None:
                    with contextlib.suppress(Exception):
                        await self.notify("需求清单这次没来得及更新，对话原文已保存，下一轮会继续整理。")
            return
        self.state, self._failed, self._notified = state, False, False
        self._write_summary()

    async def _run(self):
        while self._pending:
            self._pending = False
            await self._extract_once()

    def finish_turn(self, turn=None):
        if self._closed or self.summarizer is None or self.revision == self.scheduled_revision:
            return
        self.scheduled_revision = self.revision
        self._pending = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def send_summary(self):
        if self.notifier is None or self.state is None:
            return False
        async with self._notify_lock:
            digest = hashlib.sha256(
                json.dumps(self.state, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if digest == self._last_notified_digest:
                return False
            await self.notifier(format_requirements(self.state))
            self._last_notified_digest = digest
            return True

    async def _ui_notice(self, message):
        if self.notify is not None:
            with contextlib.suppress(Exception):
                await self.notify(message)

    async def _report_send(self):
        task = self._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), 42)
            except Exception:
                pass
        if self.notifier is None:
            await self._ui_notice("微信通知通道暂时不可用，需求结果仍保存在开发机桌面。")
            return
        if self.state is None:
            await self._ui_notice("需求清单还没整理好，请稍等片刻再让我发送。")
            return
        try:
            sent = await self.send_summary()
        except Exception:
            await self._ui_notice("这次没能通过微信发出，需求结果仍保存在开发机桌面。")
            return
        await self._ui_notice("当前需求结果已发送到你的微信。" if sent else "微信里已经是最新的需求结果，这次没有重复发送。")

    def request_send(self, text):
        if self._closed or not wants_summary_send(text):
            return False
        if self._send_task is None or self._send_task.done():
            self._send_task = asyncio.create_task(self._report_send())
        return True

    async def close(self, timeout=48):
        if not self._closed:
            self._closed = True
            task = self._task
            if self._pending and (task is None or task.done()):
                task = self._task = asyncio.create_task(self._run())
        else:
            task = self._task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        send_task = self._send_task
        if send_task is not None and not send_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(send_task), 25)
            except asyncio.TimeoutError:
                send_task.cancel()
                await asyncio.gather(send_task, return_exceptions=True)
        if self.notifier is None:
            return
        if self.state is not None:
            with contextlib.suppress(Exception):
                await self.send_summary()
        elif self.messages and self._send_task is None:
            with contextlib.suppress(Exception):
                await self.notifier("【菜菜客服】本次对话原文已保存在开发机桌面，但自动提炼需求暂未成功，可打开“客服记录”查看完整内容。")
