"""Wenzhao-only stdio worker reusing caicai-call's streaming model/TTS adapters."""
import asyncio
import base64
import json
import re
import sys

import aiohttp

from .engines import MODELS, Engines, Speakable, cut
from .meeting_services import invoke as invoke_basic

LIMIT = 720_000


async def chat_stream(http, msg):
    port, name = MODELS["qwen4"]
    body = {
        "model": name,
        "messages": [
            {"role": "system", "content": msg["system"][:5000]},
            {"role": "user", "content": msg["context"][:24000]},
        ],
        "stream": True,
        "temperature": .18,
        "max_tokens": min(900, max(64, int(msg.get("max_tokens", 420)))),
    }
    effort = msg.get("reasoning_effort")
    if effort in {"none", "off", "low", "high", "xhigh"}:
        body["reasoning_effort"] = "none" if effort == "off" else effort
    speakable, first, buf, count = Speakable(), True, "", 0
    timeout = aiohttp.ClientTimeout(total=65, sock_read=30, connect=5)
    async with http.post(f"http://127.0.0.1:{port}/v1/chat/completions", json=body,
                         timeout=timeout) as res:
        res.raise_for_status()
        async for line in res.content:
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if raw == b"[DONE]":
                break
            choices = json.loads(raw).get("choices", [])
            if not choices:
                continue
            delta = choices[0].get("delta", {}).get("content")
            if not isinstance(delta, str):
                continue
            buf += speakable.feed(delta)
            while end := cut(buf, first):
                phrase, buf = buf[:end].strip(), buf[end:]
                if re.search(r"\w", phrase):
                    yield {"type": "phrase", "text": phrase[:120]}
                    first, count = False, count + 1
                    if count >= 9:
                        yield {"type": "done", "value": {"phrases": count}}
                        return
    buf += speakable.feed("", final=True)
    if re.search(r"\w", buf):
        yield {"type": "phrase", "text": buf.strip()[:120]}
        count += 1
    if not count:
        raise ValueError
    yield {"type": "done", "value": {"phrases": count}}


async def tts_stream(engine, msg):
    text = msg.get("text", "")
    if not isinstance(text, str) or not text.strip():
        raise ValueError
    queue = asyncio.Queue()

    async def push(chunk):
        await queue.put(bytes(chunk))

    async def run():
        try:
            await engine.speak(text[:220], push)
        except Exception as exc:
            await queue.put(exc)
        finally:
            await queue.put(None)

    task = asyncio.create_task(run())
    try:
        yield {"type": "start", "rate": engine.playback_rate()}
        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, Exception):
                raise item
            yield {"type": "chunk", "data": base64.b64encode(item).decode("ascii")}
        await task
        yield {"type": "done", "value": {"rate": engine.playback_rate()}}
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def invoke_stream(engine, msg):
    if msg["op"] == "review_stream":
        async for item in chat_stream(engine.http, msg):
            yield item
        return
    if msg["op"] == "tts_stream":
        async for item in tts_stream(engine, msg):
            yield item
        return
    raise ValueError


async def main():
    tasks = {}
    write_lock = asyncio.Lock()

    async def send(reply):
        line = json.dumps(reply, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        async with write_lock:
            await asyncio.to_thread(sys.stdout.buffer.write, line.encode() + b"\n")
            await asyncio.to_thread(sys.stdout.buffer.flush)

    async def handle(i, msg):
        try:
            if msg["op"] in ("review_stream", "tts_stream"):
                async for chunk in invoke_stream(engine, msg):
                    await send({"id": i, "stream": chunk})
                return
            result = await invoke_basic(engine, msg)
            await send({"id": i, "value": result})
        except asyncio.CancelledError:
            raise
        except Exception:
            if msg.get("op") in ("review_stream", "tts_stream"):
                await send({"id": i, "stream": {"type": "error", "code": "unavailable"}})
            else:
                await send({"id": i, "error": "unavailable"})
        finally:
            tasks.pop(i, None)

    async with aiohttp.ClientSession(trust_env=False) as http:
        engine = Engines(http)
        try:
            while True:
                raw = await asyncio.to_thread(sys.stdin.buffer.readline, LIMIT + 1)
                if not raw or len(raw) > LIMIT:
                    break
                msg = json.loads(raw)
                i = msg["id"]
                if type(i) is not int:
                    break
                if msg["op"] == "cancel":
                    if msg.get("id") in tasks:
                        tasks[i].cancel()
                elif i in tasks or len(tasks) >= 10:
                    await send({"id": i, "error": "busy"})
                else:
                    tasks[i] = asyncio.create_task(handle(i, msg))
        finally:
            for task in tuple(tasks.values()):
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
