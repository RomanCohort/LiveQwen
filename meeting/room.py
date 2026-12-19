"""Single-window meeting session. Audio, participants and materials live only in memory."""
import asyncio
import base64
import json
import time
from contextlib import suppress

from aiohttp import web, WSMsgType

import preferences
from .audio import Lane, Voices, analyze, PlaybackReference
from .bridge import Bridge
from .chair import Chair
from .loopback import Loopback, list_outputs
from .memory import Memory, clean, normal, overlap
from .research import TITLES, local_pi

MAX_MESSAGE = 850_000


class Room:
    def __init__(self, ws, bridge):
        self.ws, self.bridge = ws, bridge
        self.memory = Memory()
        self.chair = Chair(self.memory, bridge, self.emit)
        self.lanes = {}
        self.loopback = None
        self.jobs = set()
        self.transcribing = set()
        self.preparing = self.health = None
        self.voices = Voices()
        self.speech = {}
        self.phase = "setup"
        self.settings = {}
        self.serial = self.epoch = 0
        self.session_start = 0
        self.commit_lock = asyncio.Lock()
        self.pause_lock = asyncio.Lock()
        self.draining = asyncio.Event()
        self.muted = False
        self.reference = PlaybackReference()

    async def emit(self, kind, **data):
        if not self.ws.closed:
            await self.ws.send_str(json.dumps({"type": kind, **data}, ensure_ascii=False, separators=(",", ":")))

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return task

    async def check(self):
        try:
            services = await self.bridge.call("check", timeout=23)
        except Exception:
            services = {}
        await self.emit("services", services=services)

    async def setup(self):
        try:
            pi = local_pi().is_file()
        except Exception:
            pi = False
        self.health = self.spawn(self.check())
        await self.emit("ready", pi=pi, outputs=await asyncio.to_thread(list_outputs))

    async def _analyze(self, ident, source, at, pcm, local, epoch):
        try:
            parts = await asyncio.to_thread(analyze, pcm, local)
            async with self.commit_lock:
                for offset, data, text, vector, duration in parts:
                    if epoch != self.epoch or self.phase not in ("live", "draining"):
                        return
                    if self.settings.get("whisper") is True and not self.draining.is_set():
                        request = self.spawn(self.bridge.call("asr", timeout=14,
                                                               pcm=base64.b64encode(data).decode("ascii")))
                        stop = self.spawn(self.draining.wait())
                        try:
                            done, _ = await asyncio.wait((request, stop), return_when=asyncio.FIRST_COMPLETED)
                            if request in done:
                                text = request.result() or text
                        except Exception:
                            if text:
                                await self.chair.report("asr", "Whisper 暂不可用，这一段采用本机转录。")
                        finally:
                            request.cancel()
                            stop.cancel()
                    if epoch != self.epoch or not text or self.chair.echo(text):
                        continue
                    start = max(0, at-self.memory.start+offset)
                    if any(row.source in ("mic", "remote") and row.source != source and
                           abs(start-row.at) <= 2.6 and len(normal(text)) >= 4 and
                           (normal(text) == normal(row.text) or overlap(text, row.text) > .84)
                           for row in self.memory.lines[-6:]):
                        continue
                    speaker = self.voices.identify(source, vector, duration)
                    row = self.memory.line(speaker, text, source, start)
                    await self.emit("line", **vars(row))
                    if self.phase == "live":
                        await self.chair.line(row)
                    else:
                        self.chair.outbox.append(row)
        except Exception:
            await self.chair.report("segment", "一段发言未能处理，请查看设备或改用本地识别。")
        finally:
            if epoch == self.epoch:
                self.chair.sound(ident, False)
                await self.emit("pending", count=len(self.chair.busy))

    async def audio(self, source, event, value):
        if self.phase not in ("live", "draining") or (source == "mic" and self.muted):
            return
        if event == "level":
            await self.emit("level", source=source, value=value)
        elif event == "start":
            self.speech[source] = value
            self.chair.sound(source, True)
            await self.emit("hearing", source=source, active=True)
        elif event == "partial":
            await self.emit("partial", source=source, text=value)
            if self.chair.speaking and len(normal(value)) >= 5 and not self.chair.echo(value):
                await self.chair.stop_speech()
        elif event in ("end", "drop", "overflow", "failure"):
            self.chair.sound(source, False)
            at = self.speech.pop(source, time.monotonic())
            if event == "end":
                self.serial += 1
                ident = f"asr-{self.serial}"
                if len(self.transcribing) >= 14:
                    await self.chair.report("lag", "转录积压，已跳过一段发言。建议改用本地识别。")
                else:
                    self.chair.sound(ident, True)
                    task = self.spawn(self._analyze(ident, source, at, *value, self.epoch))
                    self.transcribing.add(task)
                    task.add_done_callback(self.transcribing.discard)
            await self.emit("hearing", source=source, active=False, pending=len(self.chair.busy))
            if event == "overflow":
                await self.chair.report("overflow", "音频积压，已重新同步收音。")
            elif event == "failure":
                self.spawn(self.lost())
        elif event == "fallback":
            text = ("本机流式识别不可用，已按你的设置改用开发机 Whisper。"
                    if self.settings.get("whisper") else
                    "本机语音识别不可用，未发送录音。暂停后可在设备设置中开启 Whisper 复核。")
            await self.chair.report("fallback", text)

    async def lost(self):
        if self.phase == "live":
            await self.pause("paused")
            await self.emit("notice", text="收音设备已断开，会议已暂停。请检查设备后继续。")

    async def _start_lane(self, name):
        lane = self.lanes[name] = Lane(name, self.audio, self.reference)
        await lane.start()
        return lane

    async def start(self, msg):
        if self.phase not in ("setup", "paused"):
            return
        if msg.get("consent") is not True:
            raise ValueError("请先告知参会者并确认收音范围。")
        source = msg.get("source")
        if source not in ("mic", "system", "tab", "text"):
            raise ValueError("请选择收音方式。")
        if self.phase == "setup":
            anchor = None
            if msg.get("useProfile") is True and source != "text":
                with suppress(Exception):
                    anchor = preferences.speaker_profile({"op": "load"})
                if anchor is None:
                    await self.emit("notice", text="未读取到个人声纹，使用本场临时编号。")
            self.voices = Voices(anchor)
        self.chair.audible = msg.get("audible") is not False
        self.settings = {"source": source, "whisper": msg.get("whisper") is True}
        self.muted = False
        try:
            if source != "text":
                await self._start_lane("mic")
            if source in ("system", "tab"):
                remote = await self._start_lane("remote")
                if source == "system":
                    self.loopback = Loopback(msg.get("device"), remote.push, lambda: self.spawn(self.lost()))
                    await self.loopback.start()
        except Exception:
            await self.stop_inputs()
            await self.emit("start_failed", text="收音初始化失败，请重选播放设备或切换为浏览器共享音频。")
            return
        if self.phase == "setup":
            self.memory.start = time.monotonic()
        elif self.session_start:
            self.memory.start += time.monotonic()-self.session_start
            self.session_start = 0
        self.draining.clear()
        self.phase = "live"
        self.chair.begin()
        await self.emit("live", source=source)

    async def stop_inputs(self, flush=False):
        if self.loopback:
            await self.loopback.close()
            self.loopback = None
        if flush:
            try:
                async with asyncio.timeout(5):
                    await asyncio.gather(*(lane.drain() for lane in self.lanes.values()))
                    await asyncio.gather(*list(self.transcribing), return_exceptions=True)
            except TimeoutError:
                await self.emit("notice", text="收尾超时，末尾可能有未转录的发言。")
        self.epoch += 1
        await asyncio.gather(*(lane.stop() for lane in self.lanes.values()))
        self.lanes.clear()
        self.reference = PlaybackReference()
        self.speech.clear()
        tasks = list(self.transcribing)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.transcribing.difference_update(tasks)

    async def pause(self, phase):
        async with self.pause_lock:
            if self.phase == "ended" or self.phase == phase:
                return
            flush = self.phase == "live"
            if flush:
                self.session_start = time.monotonic()
            self.phase = "draining"
            self.draining.set()
            if self.loopback:
                self.loopback.stop_signal.set()
            if self.preparing:
                self.preparing.cancel()
            await self.chair.close()
            await self.stop_inputs(flush)
            self.chair.busy.clear()
            self.phase = phase
            if phase == "ended":
                self.voices = Voices()
            await self.emit("board", **self.memory.snapshot())
            await self.emit(phase)

    async def prepare(self):
        rows = list(self.memory.docs)
        total = len(rows)
        ok = 0
        await self.emit("reading", done=0, total=total)
        try:
            for i in range(0, total, 19):
                group = rows[i:i+19]
                if await self.chair.reasoner.read(group):
                    ok += len(group)
                await self.emit("reading", done=min(total, i+len(group)), total=total)
                await self.emit("board", **self.memory.snapshot())
        except Exception:
            pass
        finally:
            await self.emit("read_done", done=ok, total=total)

    async def manual_lookup(self, tool, query):
        try:
            await self.chair.lookup(tool, query, False)
        except (ValueError, RuntimeError) as exc:
            await self.emit("notice", text=str(exc))

    async def handle(self, msg):
        kind = msg.get("type")
        if self.phase == "ended" or (self.phase == "draining" and kind != "end"):
            return
        if kind == "config":
            await self.chair.configure(msg.get("mode"), msg.get("internal") is True, msg.get("public") is True,
                                       msg.get("character", "qwen"))
            await self.emit("board", **self.memory.snapshot())
        elif kind == "start":
            await self.start(msg)
        elif kind == "pause" and self.phase == "live":
            await self.pause("paused")
        elif kind == "end":
            await self.pause("ended")
        elif kind == "check":
            if not self.health or self.health.done():
                self.health = self.spawn(self.check())
        elif kind == "lookup":
            if self.chair.manual and not self.chair.manual.done():
                raise ValueError("上一项查证还在进行。")
            if msg.get("tool") in TITLES:
                self.chair.manual = self.chair.spawn(self.manual_lookup(msg["tool"], msg.get("query")))
        elif kind == "prepare":
            if self.memory.docs and (not self.preparing or self.preparing.done()):
                self.preparing = self.spawn(self.prepare())
        elif kind in ("doc", "remove"):
            if self.preparing and not self.preparing.done():
                self.preparing.cancel()
                await asyncio.gather(self.preparing, return_exceptions=True)
            name = clean(msg.get("name"), 90)
            if kind == "doc":
                parts = self.memory.document(name, msg.get("text"))
                await self.emit("doc", name=name, size=len(msg["text"]),
                                parts=[{"id": p.id, "text": p.text} for p in parts])
            else:
                self.memory.remove(name)
                await self.chair.stop_speech()
                await self.emit("removed", name=name)
                await self.emit("board", **self.memory.snapshot())
        elif kind == "rename":
            who, name = clean(msg.get("speaker"), 18), clean(msg.get("name"), 16)
            if name and who not in ("unknown", "wz") and any(r.speaker == who for r in self.memory.lines):
                self.memory.names[who] = name
                await self.emit("board", **self.memory.snapshot())
        elif self.phase == "live":
            if kind in ("ask", "note"):
                text = clean(msg.get("text"), 1200)
                if not text:
                    return
                row = self.memory.line("typed", text, "typed")
                await self.emit("line", **vars(row))
                await self.chair.line(row, ask=kind == "ask")
            elif kind == "mute" and "mic" in self.lanes:
                self.muted = msg.get("muted") is True
                if self.muted:
                    await self.lanes["mic"].stop()
                    self.chair.sound("mic", False)
                    await self.emit("hearing", source="mic", active=False, pending=len(self.chair.busy))
                elif self.lanes["mic"].closed:
                    await self._start_lane("mic")
            elif kind == "stop":
                await self.chair.stop_speech()
            elif kind == "approve":
                await self.chair.approve()
            elif kind == "played":
                await self.chair.played(msg.get("ticket"), msg.get("heard") is True)

    async def run(self):
        self.spawn(self.setup())
        try:
            async for packet in self.ws:
                if packet.type == WSMsgType.BINARY:
                    data = packet.data
                    if self.phase != "live" or len(data)<2:
                        continue
                    if data[0] == 0 and "mic" in self.lanes and not self.muted:
                        self.lanes["mic"].push(data[1:])
                    elif data[0] == 1 and self.settings.get("source") == "tab":
                        self.lanes["remote"].push(data[1:])
                    elif data[0] == 2 and self.chair.speaking:
                        self.reference.update(data[1:])
                elif packet.type == WSMsgType.TEXT:
                    try:
                        msg = json.loads(packet.data)
                        if isinstance(msg, dict):
                            await self.handle(msg)
                    except (TypeError, ValueError, RecursionError) as e:
                        await self.emit("notice", text=str(e)[:100] if type(e) is ValueError else "无效的会议指令。")
                else:
                    break
        finally:
            self.phase = "ended"
            await self.stop_inputs()
            await self.chair.close()
            jobs = list(self.jobs)
            for t in jobs:
                t.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await self.bridge.close()


async def socket(host, req, command):
    offered = [p.strip() for p in req.headers.get("Sec-WebSocket-Protocol", "").split(",")]
    import hmac
    if (req.headers.get("Origin") != host.address or len(offered) != 2 or offered[0] != "meeting"
            or not hmac.compare_digest(offered[1].encode(), host.token.encode())):
        raise web.HTTPForbidden()
    if host.active is not None and not host.active.closed:
        raise web.HTTPConflict()
    ws = web.WebSocketResponse(protocols=["meeting"], heartbeat=16, max_msg_size=MAX_MESSAGE, compress=False)
    host.active = ws
    try:
        await ws.prepare(req)
        await Room(ws, Bridge(command)).run()
    finally:
        if host.active is ws:
            host.active = None
        host.last_seen = time.monotonic()
        await ws.close()
    return ws
