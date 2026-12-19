"""Meeting-only stdio worker. No listening socket, file paths or user-selected endpoints."""
import asyncio
import base64
import json
import re
import sys

import aiohttp

from .engines import EMBED, MODELS, Engines

LIMIT = 720_000


async def chat(http, msg):
    port, name = {
        "review": MODELS["qwen4"],
        "observe": (18091, "gemma4-mtp:e4b"),
    }[msg["op"]]
    body = {
        "model": name,
        "messages": [{"role": "system", "content": msg["system"][:5000]},
                     {"role": "user", "content": msg["context"][:24000]}],
        "stream": False, "temperature": .18,
        "max_tokens": 1350 if msg["op"] == "review" else 550,
    }
    # Optional per-request Qwen4 effort.  Existing call, meeting and game
    # clients omit this field and keep their configured behaviour unchanged.
    effort = msg.get("reasoning_effort")
    if port == MODELS["qwen4"][0] and effort in {"none", "off", "low", "high", "xhigh"}:
        body["reasoning_effort"] = "none" if effort == "off" else effort
    async with http.post(f"http://127.0.0.1:{port}/v1/chat/completions", json=body,
                         timeout=aiohttp.ClientTimeout(total=52, connect=4)) as res:
        res.raise_for_status()
        answer = (await res.json(content_type=None))["choices"][0]["message"].get("content") or ""
        answer = re.sub(r"<(think|analysis|reasoning)>.*?</\1>", "", answer, flags=re.I | re.S)
        if not answer.strip() or re.search(r"</?(?:think|analysis|reasoning)>", answer, re.I):
            raise ValueError
        return answer.strip()[:6000]


async def invoke(engine, msg):
    op = msg["op"]
    if op == "check":
        return await engine.check()
    if op in ("review", "observe"):
        return await chat(engine.http, msg)
    if op == "asr":
        data = base64.b64decode(msg["pcm"], validate=True)
        if not 6000 <= len(data) <= 480000 or len(data) % 2:
            raise ValueError
        return await engine.asr(data)
    if op == "tts":
        buf = bytearray()

        async def receive(chunk):
            buf.extend(chunk)

        await engine.speak(msg["text"][:220], receive)
        return {"mp3": base64.b64encode(buf).decode("ascii"), "rate": engine.playback_rate()}
    if op == "embed":
        items = msg["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 12:
            raise ValueError
        body = {"model": EMBED, "input": [str(text)[:900] for text in items],
                "encoding_format": "float"}
        async with engine.http.post("http://127.0.0.1:8092/v1/embeddings", json=body,
                                    timeout=aiohttp.ClientTimeout(total=14)) as res:
            res.raise_for_status()
            data = sorted((await res.json())["data"], key=lambda row: row["index"])
            if len(data) != len(items):
                raise ValueError
            return [row["embedding"] for row in data]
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
            result = await invoke(engine, msg)
            await send({"id": i, "value": result})
        except Exception:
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
                    if i in tasks:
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
