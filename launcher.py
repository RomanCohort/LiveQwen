"""Local-only web host. One binary WS message ⇔ one length-prefixed SSH packet."""
import asyncio
import contextlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import time
import webbrowser

from aiohttp import web, WSMsgType
import preferences

BASE = Path(__file__).resolve().parent
MAX_FRAME = 96 * 1024
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NO_PROXY = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=14"]
def _setting(name, fallback):
    value = os.environ.get("LIVEQWEN_" + name)
    if value and value.strip():
        return value.strip()
    path = BASE / ".runtime" / (name.lower() + ".txt")
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    return fallback

# Local deployment settings live outside Git: environment variables or
# .runtime/jump.txt and .runtime/remote.txt. Placeholders are not usable hosts.
JUMP = _setting("JUMP", "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=12 -W 127.0.0.1:2222 user@jump-host")
REMOTE = _setting("REMOTE", r"cd /d C:\path\to\caicai-call && .venv\Scripts\python.exe -s -E -u -X utf8 -m app")
MIME = {".js": "application/javascript", ".mjs": "application/javascript", ".wasm": "application/wasm",
        ".json": "application/json", ".svg": "image/svg+xml", ".css": "text/css",
        ".html": "text/html", ".png": "image/png", ".onnx": "application/octet-stream",
        ".moc3": "application/octet-stream"}


def command():
    return ["ssh.exe" if os.name == "nt" else "ssh", "-T", *NO_PROXY, "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=3", "-o", "ProxyCommand=" + JUMP, "dev", REMOTE]


async def relay(ws, proc, local_asr=None):
    pending = None
    local_failed = False
    fallback = bytearray()

    async def forward(data):
        proc.stdin.write(struct.pack("!I", len(data)) + data)
        await proc.stdin.drain()

    async def forward_raw_turn(original_start, original_end):
        await forward(b"J" + original_start.encode("utf-8"))
        for offset in range(0, len(fallback), 32768):
            await forward(b"B" + bytes(fallback[offset:offset + 32768]))
        await forward(b"J" + original_end.encode("utf-8"))

    async def send():
        nonlocal pending, local_failed
        async for message in ws:
            if message.type == WSMsgType.TEXT:
                event = None
                with contextlib.suppress(ValueError, TypeError):
                    event = json.loads(message.data)
                kind = event.get("type") if isinstance(event, dict) else None
                if (kind == "start" and local_asr is not None
                        and event.get("asr") == "local"):
                    turn = event.get("turn")
                    try:
                        await asyncio.to_thread(local_asr.start, turn)
                    except Exception:
                        await forward(b"J" + message.data.encode("utf-8"))
                    else:
                        pending = {"turn": turn, "start": message.data, "metadata": event}
                        fallback.clear()
                        local_failed = False
                    continue
                if kind == "preview" and pending is not None:
                    continue
                if kind == "interrupt" and pending is not None:
                    await asyncio.to_thread(local_asr.cancel)
                    pending = None
                    fallback.clear()
                    local_failed = False
                    await forward(b"J" + message.data.encode("utf-8"))
                    continue
                if kind == "end" and pending is not None and event.get("turn") == pending["turn"]:
                    text = ""
                    if not local_failed:
                        try:
                            text = await asyncio.to_thread(local_asr.finish)
                        except Exception:
                            local_failed = True
                    if text and not local_failed:
                        result = {**pending["metadata"], "type": "text", "text": text}
                        result.pop("mark", None)
                        data = b"J" + json.dumps(
                            result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                        await forward(data)
                    else:
                        with contextlib.suppress(Exception):
                            await asyncio.to_thread(local_asr.cancel)
                        await forward_raw_turn(pending["start"], message.data)
                    pending = None
                    fallback.clear()
                    local_failed = False
                    continue
                data = b"J" + message.data.encode("utf-8")
            elif message.type == WSMsgType.BINARY:
                if pending is not None:
                    fallback.extend(message.data)
                    if not local_failed:
                        try:
                            await asyncio.to_thread(local_asr.feed, message.data)
                        except Exception:
                            local_failed = True
                    continue
                data = b"B" + message.data
            else:
                return
            await forward(data)

    async def receive():
        while True:
            size = struct.unpack("!I", await proc.stdout.readexactly(4))[0]
            if not 1 <= size <= MAX_FRAME:
                raise RuntimeError("unexpected worker output")
            payload = await proc.stdout.readexactly(size)
            if payload[:1] == b"J":
                await ws.send_str(payload[1:].decode("utf-8"))
            elif payload[:1] == b"B":
                await ws.send_bytes(payload[1:])
            else:
                raise RuntimeError("invalid message type")

    tasks = [asyncio.create_task(f()) for f in (send, receive)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if local_asr is not None and pending is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(local_asr.cancel)


async def stop_process(proc):
    if proc is None:
        return
    if proc.stdin:
        proc.stdin.close()
    try:
        # EOF normally exits immediately. Let an already issued shared TTS request drain safely.
        await asyncio.wait_for(proc.wait(), 78.0)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        await proc.wait()


class Host:
    def __init__(self, worker=None, service=False):
        self.token = secrets.token_urlsafe(32)
        self.worker = worker or command()
        self.service = service
        self.address = ""
        self.last_seen = time.monotonic()
        self.active = None
        if service:
            self.intent = None
            self.asr = None
        else:
            from speaker import Intent
            from asr import StreamingASR
            self.intent = Intent()
            self.asr = StreamingASR()
        self.asr_ready = None
        self._assets = {}
        for prefix, root in [("/", BASE / "public"), ("/assets/", BASE / "assets")]:
            for file in root.rglob("*"):
                if file.suffix in MIME and file.is_file() and file.resolve().is_relative_to(root):
                    self._assets[prefix + file.relative_to(root).as_posix()] = file

    def valid(self, req):
        token = req.headers.get("X-Call-Key", "")
        return req.headers.get("Origin") == self.address and hmac.compare_digest(token.encode(), self.token.encode())

    def warm_asr(self):
        if self.asr is None:
            return
        if self.asr.available:
            return
        if self.asr_ready is not None and not self.asr_ready.done():
            return
        self.asr_ready = asyncio.create_task(asyncio.to_thread(self.asr.warm))
        self.asr_ready.add_done_callback(lambda t: None if t.cancelled() else t.exception())

    async def serve(self, req):
        if req.headers.get("Host") != self.address.split("//")[-1]:
            raise web.HTTPForbidden()
        if not self.service and req.path in ("/voiceprint", "/intent") and req.method == "POST" and self.valid(req):
            try:
                if req.path == "/voiceprint":
                    result = preferences.speaker_profile(await req.json())
                    self.intent.warm()
                else:
                    result = await self.intent.detect(await req.read())
            except (ValueError, OSError):
                raise web.HTTPBadRequest()
            return web.json_response(result, headers={"Cache-Control":"no-store"})
        if not self.service and req.path == "/speaker" and req.method == "POST" and self.valid(req):
            from speaker import embed
            data = await req.read()
            try:
                vec = await asyncio.to_thread(embed, data)
            except ValueError:
                raise web.HTTPBadRequest()
            except Exception:
                raise web.HTTPServiceUnavailable()
            return web.json_response(vec, headers={"Cache-Control":"no-store"})
        if req.path == "/ws":
            return await self.socket(req)
        if req.path == "/meeting" and not self.service:
            from meeting.room import socket
            args = command()
            args[-1] = REMOTE.replace(" -s -E", " -B -s -E") + ".meeting_services"
            return await socket(self, req, args)
        if not self.service and req.path == "/material" and req.method == "POST" and self.valid(req):
            from meeting.documents import parse_upload
            try:
                result = await parse_upload(req)
            except (OSError, TimeoutError, ValueError):
                raise web.HTTPBadRequest(text="未读到正文，请检查格式、大小或是否为扫描件。")
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        if req.path == "/interview/report" and req.method == "POST" and self.valid(req) and not self.service:
            try:
                data = await req.json()
                if not isinstance(data, dict):
                    raise ValueError
                raw_name = data.get("name") if isinstance(data.get("name"), str) else "模拟面试"
                name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", raw_name[:200]).strip(" .")[:40] or "模拟面试"
                markdown = data.get("markdown")
                if not isinstance(markdown, str) or not markdown.strip() or len(markdown) > 200000:
                    raise ValueError
                root = Path(os.environ.get("CAICAI_INTERVIEW_RECORDS") or Path.home() / "Desktop" / "面试记录")
                stamp = time.strftime("%Y-%m-%d_%H%M")
                folder, suffix = root / stamp, 2
                while folder.exists():
                    folder = root / f"{stamp}-{suffix}"
                    suffix += 1
                folder.mkdir(parents=True)
                path = folder / (name + ".md")
                path.write_text(markdown, encoding="utf-8")
            except (ValueError, OSError, UnicodeError, TypeError):
                raise web.HTTPBadRequest()
            return web.json_response({"path": str(path)}, headers={"Cache-Control": "no-store"})
        if req.path in ("/alive", "/save", "/preferences") and req.method == "POST" and self.valid(req):
            self.last_seen = time.monotonic()
            try:
                if req.path == "/preferences":
                    return web.json_response(preferences.load(), headers={"Cache-Control": "no-store"})
                if req.path == "/save":
                    settings = await req.json()
                    preferences.save(settings)
                    if settings.get("asr") == "local":
                        self.warm_asr()
            except (ValueError, OSError):
                raise web.HTTPBadRequest()
            return web.Response(status=204)
        path = "/index.html" if req.path in ("/", "/service") else req.path
        if path not in self._assets or req.method not in ("GET", "HEAD"):
            raise web.HTTPNotFound()
        f = self._assets[path]
        return web.FileResponse(f, headers={
            "Content-Type": MIME[f.suffix],
            "Cache-Control": "no-store" if path.endswith(".html") else "private, no-cache",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Referrer-Policy": "no-referrer",
            "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; "
              "script-src 'self' 'unsafe-eval' blob:; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
              "connect-src 'self' blob: data: " + self.address.replace("http:", "ws:") +
              "; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
        })

    async def socket(self, req):
        offered = [p.strip() for p in req.headers.get("Sec-WebSocket-Protocol", "").split(",")]
        if (req.headers.get("Origin") != self.address or len(offered) != 2 or offered[0] != "caicai"
                or not hmac.compare_digest(offered[1].encode(), self.token.encode())):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(protocols=["caicai"], heartbeat=18, max_msg_size=MAX_FRAME-1, compress=False)
        if self.active is not None and not self.active.closed:
            await ws.prepare(req)
            await ws.send_json({"type": "error", "message": "另一个窗口正在通话，请先关闭它。"})
            await ws.close()
            return ws
        self.active = ws
        proc = None
        try:
            await ws.prepare(req)
            proc = await asyncio.create_subprocess_exec(
                *self.worker, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, creationflags=FLAGS, cwd=BASE)
            await relay(ws, proc, self.asr)
        except (OSError, asyncio.IncompleteReadError, RuntimeError, ValueError):
            if not ws.closed:
                with contextlib.suppress(Exception):
                    message = "本地客服服务已断开，请重新连接。" if self.service else "与开发机的连接已断开，请重新连接。"
                    await ws.send_json({"type": "error", "retryable": True, "message": message})
        finally:
            if self.active is ws:
                self.active = None
            self.last_seen = time.monotonic()
            try:
                await ws.close()
            finally:
                await stop_process(proc)
        return ws

    async def open(self, port=0):
        if not self.service:
            from speaker import _model
            # Warm up locally during the SSH handshake, before the first utterance.
            self.speaker_ready = asyncio.create_task(asyncio.to_thread(_model))
            self.speaker_ready.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            try:
                saved_asr = preferences.load().get("asr")
            except (ValueError, OSError):
                saved_asr = None
            if saved_asr == "local":
                self.warm_asr()
        app = web.Application(client_max_size=MAX_FRAME)
        app.router.add_route("*", "/{path:.*}", self.serve)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=4)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        try:
            await site.start()
        except OSError:
            if not port:
                raise
            site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await site.start()
        self.address = "http://127.0.0.1:" + str(self.runner.addresses[0][1])
        return self.address + ("/service" if self.service else "/") + "#" + self.token

    async def close(self):
        if self.active is not None:
            await self.active.close()
        await self.runner.cleanup()
        if self.intent is not None:
            await self.intent.close()


async def main():
    service = "--service" in sys.argv[1:]
    if service:
        records = Path(os.environ.get("CAICAI_SERVICE_RECORDS") or Path.home() / "Desktop" / "客服记录")
        worker = [sys.executable, "-s", "-E", "-u", "-X", "utf8", "-m", "app",
                  "--service-record-dir", str(records)]
        host = Host(worker=worker, service=True)
    else:
        host = Host()
    if "/index.html" not in host._assets:
        raise RuntimeError("缺少网页文件，请先构建。")
    url = await host.open(18761)
    edge = next((p for key in ["ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"]
                 if (p := Path(os.environ.get(key, "")) / "Microsoft/Edge/Application/msedge.exe").is_file()), None)
    try:
        if edge:
            subprocess.Popen([str(edge), "--app=" + url, "--window-size=1050,820",
                              "--no-first-run", "--no-default-browser-check"], creationflags=FLAGS)
        else:
            webbrowser.open(url)
        while host.active is not None or time.monotonic() - host.last_seen < 120:
            await asyncio.sleep(5)
    finally:
        await host.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as err:
        if os.name == "nt" and not sys.stderr:
            import ctypes
            title = "菜菜客服启动失败" if "--service" in sys.argv[1:] else "长征启动失败"
            ctypes.windll.user32.MessageBoxW(0, "请检查本机程序文件和 Python 环境。", title, 16)
        else:
            raise
