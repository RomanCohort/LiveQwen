"""Separate observation, initiative and floor control; invalidate stale speech before playback."""
import asyncio
import re
import time
from collections import deque

from .cognition import DISPLAY, Reasoner, Proposal, address, FILLER, IGNORE, TRIGGER
from .memory import normal, overlap
from .research import PUBLIC, search, validate
from app.engines import pose_for


def speech_parts(text):
    """Use a short first clause. Keep numbers, names and decimal fractions intact."""
    parts = []
    while len(text) > (23 if not parts else 45):
        punctuation = list(re.finditer(r"[，。！？；：!?](?!\d)", text))
        end = next((m.end() for m in punctuation if m.end() >= (8 if not parts else 21)), 0)
        if not end or len(text)-end < 5:
            break
        parts.append(text[:end])
        text = text[end:]
    return parts+[text]


class Chair:
    def __init__(self, memory, bridge, emit):
        self.memory, self.bridge, self.emit = memory, bridge, emit
        self.character = "qwen"
        self.reasoner = Reasoner(memory, bridge, self.character)
        self.mode = "free"
        self.internal, self.public = True, False
        self.running = False
        self.busy = set()
        self.version = 0
        self.last_sound = self.last_review = time.monotonic()
        self.last_spoke = self.last_lookup = -1000.
        self.outbox = deque()
        self.reviewed = self.significant = 0
        self.work = set()
        self.job = self.holding = self.speaking = self.manual = None
        self.speech_id = 0
        self.last_voice = ""
        self.notice_times = {}
        self.research_lock = asyncio.Lock()
        self.recent_queries = {}
        self.focus = None
        self.direct = False
        self.audible = True

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.work.add(task)
        task.add_done_callback(self.work.discard)
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return task

    async def report(self, key, text):
        now = time.monotonic()
        if now-self.notice_times.get(key, -1000) > 35:
            self.notice_times[key] = now
            await self.emit("notice", text=text)

    @property
    def allowed(self):
        tools = {"calc"}
        if self.internal:
            tools.add("knowledge")
        if self.public:
            tools.update(PUBLIC)
        return tools

    async def state(self, phase="listening", **kwargs):
        await self.emit("phase", phase=phase, **kwargs)

    def display_name(self):
        return DISPLAY[self.character]

    async def configure(self, mode, internal, public, character="qwen"):
        if mode not in ("free", "named", "hand", "silent"):
            raise ValueError("发言方式不存在。")
        if character not in DISPLAY:
            raise ValueError("Live2D 形象不存在。")
        if (self.mode, self.internal, self.public, self.character) == (mode, internal, public, character):
            return
        self.mode, self.internal, self.public, self.character = mode, internal, public, character
        self.reasoner.character = character
        self.memory.names["wz"] = DISPLAY[character]
        if self.manual:
            self.manual.cancel()
        await self.stop_speech()

    def begin(self):
        self.running = True
        self.last_review = time.monotonic()
        self.spawn(self._observe())
        self.spawn(self._periodic())

    async def close(self):
        self.running = False
        self.version += 1
        self.holding = self.speaking = None
        self.busy.clear()
        tasks = list(self.work)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.job = self.manual = None
        self.focus = None

    async def stop_speech(self):
        self.version += 1
        if self.job and self.job != asyncio.current_task():
            self.job.cancel()
        self.job = self.holding = self.focus = None
        self.reviewed = self.significant
        if self.speaking:
            await self.emit("interrupt", ticket=self.speech_id)
            self.speaking = None
            self.last_spoke = time.monotonic()
        await self.state()

    def sound(self, key, active):
        if active:
            self.busy.add(key)
        else:
            self.busy.discard(key)
        self.last_sound = time.monotonic()

    async def line(self, row, ask=False):
        self.last_sound = time.monotonic()
        how = address(row.text, self.character)
        if how == "stop":
            await self.stop_speech()
            return
        if IGNORE.fullmatch(normal(row.text)) and not ask:
            return
        self.outbox.append(row)
        if len(self.outbox) > 120:
            self.outbox.popleft()
        self.significant += 1
        direct = ask or how == "direct"
        previous = self.holding[0].text if self.holding else None
        pending = self.focus if not self.speaking else None
        was_direct = self.direct and pending is not None
        if self.speaking:
            await self.stop_speech()
        self.version += 1
        if self.holding:
            self.holding = None
            await self.state()
        if self.mode == "silent":
            return
        if direct:
            self.schedule(row, True)
        elif was_direct and row.at-pending.at < 15:
            self.schedule(pending, True)
        elif self.mode != "named":
            if previous or pending or TRIGGER.search(row.text) or self.significant-self.reviewed >= 5:
                self.schedule(row, False, previous)
        elif pending:
            await self.stop_speech()

    def schedule(self, row, direct, previous=None):
        if not self.running or self.mode == "silent":
            return
        if self.job and not self.job.done():
            self.job.cancel()
        self.focus, self.direct = row, direct
        self.job = self.spawn(self._decide(row, direct, self.version, previous))

    async def _observe(self):
        while True:
            await asyncio.sleep(1)
            if not self.outbox or (self.direct and self.focus and not self.speaking):
                continue
            rows = [self.outbox.popleft() for _ in range(min(10, len(self.outbox)))]
            try:
                review = await self.reasoner.observe(rows)
                await self.emit("board", **self.memory.snapshot())
                if (review and self.mode in ("free", "hand") and not self.focus
                        and self.significant > self.reviewed and not self.speaking):
                    self.schedule(self.memory.lines[-1], False)
            except Exception:
                await self.report("observe", f"会议要点提取暂不可用，逐句记录和{self.display_name()}的独立判断仍保留。")

    async def _periodic(self):
        while True:
            await asyncio.sleep(3)
            now = time.monotonic()
            if self.speaking and now-self.speaking[1] > 95:
                await self.stop_speech()
            if self.holding and now-self.holding[1] > 50:
                await self.stop_speech()
            if (self.mode in ("free", "hand") and self.significant > self.reviewed
                    and now-self.last_review > 68 and not self.speaking and not self.focus
                    and self.memory.lines):
                self.schedule(self.memory.lines[-1], False)

    async def _quiet(self, delay, version, deadline):
        while self.running and self.version == version and time.monotonic() < deadline:
            if not self.busy and not self.speaking and time.monotonic()-self.last_sound >= delay:
                return True
            await asyncio.sleep(.11)
        return False

    async def lookup(self, tool, query, automatic):
        if tool not in self.allowed:
            raise ValueError("该工具没有开启。")
        query = validate(tool, query, self.public)
        key = tool, normal(query)
        if key in self.recent_queries:
            row = self.recent_queries[key]
            await self.emit("lookup", state="cached", id=row.id, tool=tool, query=query,
                            text=row.text, automatic=automatic)
            return row
        async with self.research_lock:
            if tool not in self.allowed:
                raise ValueError("该工具已关闭。")
            await self.emit("lookup", state="running", tool=tool, query=query, automatic=automatic)
            try:
                result = await search(tool, query, self.public)
                row = self.memory.evidence(tool, query, result)
                self.recent_queries[key] = row
                await self.emit("lookup", state="done", id=row.id, tool=tool, query=query,
                                text=row.text, automatic=automatic)
                return row
            except asyncio.CancelledError:
                await self.emit("lookup", state="cancelled", tool=tool, query=query, automatic=automatic)
                raise
            except Exception:
                await self.emit("lookup", state="failed", tool=tool, query=query, automatic=automatic)
                raise

    async def _decide(self, focus, direct, version, previous):
        started = time.monotonic()
        try:
            if not direct and started-self.last_spoke < 30:
                return
            if not await self._quiet(.24 if direct else .85, version, started+20):
                return
            self.last_review = time.monotonic()
            self.reviewed = self.significant
            await self.state("thinking")
            allowed = self.allowed if direct or time.monotonic()-self.last_lookup > 40 else {"calc"}
            reply = await self.reasoner.review(focus, direct, allowed, previous=previous)
            if isinstance(reply, tuple):
                self.last_lookup = time.monotonic()
                await self.state("searching")
                try:
                    item = await self.lookup(*reply, automatic=True)
                    extra = self.memory.describe(item, 2500)
                except Exception:
                    extra = "本次检索未成功，不得声称已经查证。"
                if version != self.version:
                    return
                await self.state("thinking")
                reply = await self.reasoner.review(focus, direct, set(), extra)
            if not isinstance(reply, Proposal) or version != self.version:
                if direct:
                    await self.report("decline", f"{self.display_name()}没有生成可用回答，可以换个问法或稍后重试。")
                return
            if not direct and time.monotonic()-started > 48:
                return
            if self.mode == "hand" and not direct:
                self.holding = (reply, time.monotonic())
                await self.state("hand", reason=reply.reason, refs=reply.refs)
                return
            await self._deliver(reply, version, started)
        except Exception:
            await self.report("review", f"本轮没有取得可靠回复，{self.display_name()}继续旁听。请检查会议服务。")
        finally:
            if self.job is asyncio.current_task() and not self.holding:
                self.focus = None
                if not self.speaking:
                    await self.state()

    async def approve(self):
        if not self.holding or self.mode != "hand":
            return
        proposal, at = self.holding
        self.holding = None
        if time.monotonic()-at > 50:
            await self.stop_speech()
            return
        async def approved():
            try:
                await self._deliver(proposal, self.version, time.monotonic())
            finally:
                if self.job is asyncio.current_task():
                    self.focus = None
                    if not self.speaking:
                        await self.state()
        self.job = self.spawn(approved())

    async def _deliver(self, reply, version, started):
        await self.state("waiting", reason=reply.reason, refs=reply.refs)
        parts = speech_parts(reply.text) if self.audible else [reply.text]
        async def synthesize(text):
            if not self.audible:
                return None
            try:
                sound = await self.bridge.call("tts", text=text, timeout=32)
                if sound["mp3"] and len(sound["mp3"]) <= 5500000:
                    return sound
            except Exception:
                pass
            return None
        sound = await synthesize(parts[0])
        if not sound:
            parts = [reply.text]
        deadline = started+(95 if reply.direct else 58)
        delay = reply.delay
        if self.memory.lines and FILLER.search(normal(self.memory.lines[-1].text)):
            delay = max(4.0, delay)
        if not await self._quiet(delay, version, deadline):
            return
        self.speech_id += 1
        self.speaking = reply, time.monotonic()
        self.last_voice = reply.text
        for i, part in enumerate(parts):
            if i:
                sound = await synthesize(part)
            if not self.speaking or version != self.version or not self.running:
                return
            if i and not sound:
                await self.emit("notice", text="后半段语音未合成，已停止播放。")
                await self.stop_speech()
                return
            await self.emit("say", ticket=self.speech_id, segment=i+1, last=i==len(parts)-1,
                            text=part, refs=reply.refs, pose=pose_for(part), reason=reply.reason, audio=sound)

    async def played(self, ticket, heard):
        if ticket != self.speech_id or not self.speaking:
            return
        reply = self.speaking[0]
        self.speaking = None
        self.last_spoke = time.monotonic()
        if heard:
            row = self.memory.line("wz", reply.text, "reply")
            row.label = self.display_name()
            await self.emit("line", **vars(row), refs=reply.refs)
        await self.state()

    def echo(self, text):
        if not self.last_voice or (not self.speaking and time.monotonic()-self.last_spoke > 3.5):
            return False
        t, v = normal(text), normal(self.last_voice)
        return bool(t and (t in v or v in t or (len(t) >= 4 and overlap(text, self.last_voice) >= .55)))
