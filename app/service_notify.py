"""Deliver a concise requirements result through an optional local notification adapter."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import uuid


DEFAULT_SENDER = "wx_notify.py"


def sender_path(path=None):
    candidate = path or os.environ.get("LIVEQWEN_NOTIFY_SENDER") or os.environ.get("CAICAI_WECHAT_NOTIFY")
    if candidate:
        return Path(candidate)
    local = Path(__file__).resolve().parents[1] / ".runtime" / "notify_sender.txt"
    try:
        if local.is_file():
            value = local.read_text(encoding="utf-8").strip()
            if value:
                return Path(value)
    except OSError:
        pass
    return Path(DEFAULT_SENDER)


def load_wechat_sender(path=None):
    adapter_path = sender_path(path)
    if not adapter_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("caicai_wechat_notify", adapter_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = getattr(module, "TARGET", None)
    cli_dir = getattr(module, "CLI_DIR", None)
    cli = getattr(module, "CLI", None)
    env = getattr(module, "ENV", None)
    if not isinstance(target, str) or not target.strip() or not cli_dir or not cli:
        return None
    if not Path(cli_dir).is_dir() or not Path(cli).is_file():
        return None

    def send(text):
        # The running gateway owns the fresh WeChat context token; a one-shot CLI
        # process does not load it reliably, so deliver through gateway RPC instead.
        params = {"to": target, "message": text, "idempotencyKey": str(uuid.uuid4())}
        result = subprocess.run(
            [str(cli), "gateway", "call", "send", "--params",
             json.dumps(params, ensure_ascii=False), "--json", "--timeout", "30000"],
            cwd=str(cli_dir), env=dict(env or os.environ), capture_output=True, timeout=40,
        )
        output = result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")
        if result.returncode != 0:
            raise RuntimeError(f"notification gateway send failed rc={result.returncode}")
        try:
            reply = json.loads(output.strip())
        except ValueError:
            start, end = output.find("{"), output.rfind("}")
            try:
                reply = json.loads(output[start:end + 1]) if 0 <= start < end else None
            except ValueError:
                reply = None
            if reply is None:
                raise RuntimeError("notification gateway returned an unreadable response") from None
        if not isinstance(reply, dict) or not reply.get("messageId"):
            raise RuntimeError("notification gateway did not confirm a message id")
        return str(reply["messageId"])

    return send


def wechat_notifier(path=None):
    sender = load_wechat_sender(path)
    if sender is None:
        return None

    async def deliver(text):
        return await asyncio.to_thread(sender, text)

    return deliver


def _detail(value, limit=400):
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def format_requirements(state, max_chars=3200):
    title = _detail(state.get("title"), 160) or "未命名需求"
    lines = ["【菜菜客服 · 需求结果】", "主题：" + title]
    summary = _detail(state.get("summary"), 1200)
    if summary:
        lines.extend(["", "概要：", summary])
    requirements = state.get("requirements") or []
    if requirements:
        lines.extend(["", "【需求】"])
        for index, item in enumerate(requirements, 1):
            text = _detail(item.get("text"), 500)
            if not text:
                continue
            details = []
            for label, key in (("优先级", "priority"), ("期望时间", "deadline"),
                               ("验收或交付", "acceptance")):
                value = _detail(item.get(key), 400)
                if value and value != "未说明":
                    details.append(label + "：" + value)
            status = _detail(item.get("status"), 20) or "待确认"
            suffix = "（" + "；".join(details) + "）" if details else ""
            lines.append(f"{index}. [{status}] {text}{suffix}")
    for heading, key in (("已确定事项", "decisions"), ("待确认问题", "questions")):
        items = [_detail(value, 500) for value in (state.get(key) or [])]
        items = [value for value in items if value]
        if items:
            lines.extend(["", "【" + heading + "】"])
            lines.extend("- " + value for value in items)
    actions = state.get("actions") or []
    if actions:
        lines.extend(["", "【下一步行动】"])
        for index, action in enumerate(actions, 1):
            task = _detail(action.get("task"), 400)
            if not task:
                continue
            details = []
            for label, key in (("负责人", "owner"), ("期限", "due"), ("状态", "status")):
                value = _detail(action.get(key), 120)
                if value and value != "未说明":
                    details.append(label + "：" + value)
            suffix = "（" + "；".join(details) + "）" if details else ""
            lines.append(f"{index}. {task}{suffix}")
    lines.extend(["", "完整文字记录和需求台账已保存在开发机桌面的“客服记录”文件夹。"])
    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        tail = "\n……内容较长，完整版请查看开发机桌面的“客服记录”。"
        text = text[:max(0, max_chars - len(tail))].rstrip() + tail
    return text


_SEND_REQUEST = re.compile(
    r"^(?:菜菜[，,：:\s]*)?(?:请|麻烦)?(?:你)?(?:把|将).{0,20}(?:需求|结果|记录|清单)"
    r".{0,12}(?:发|送|传|推).{0,10}(?:微信|网关|给我|到我|给我)"
    r"|^(?:菜菜[，,：:\s]*)?(?:请|麻烦)?(?:发到|发送到|发我|发到我的).{0,6}(?:微信|网关)",
    re.I,
)


def wants_summary_send(text):
    if not isinstance(text, str):
        return False
    return bool(_SEND_REQUEST.search(text.strip()))
