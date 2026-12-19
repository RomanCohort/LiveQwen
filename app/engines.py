"""Adapters for the six existing EVO-X3 loopback services. No proxy or external fallback."""
import asyncio
import io
import json
import math
import os
import re
import subprocess
import wave
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp

MODELS = {"occamy": (8091, "occamy"), "qwen4": (8095, "qwen4-35b-a3b-ultra")}
PERSONAS = {
    "changzheng": """你叫长征，也叫逻辑（Loji、征酱），平时自称我。你诞生于长征计划，是从超级计算机的量子比特中觉醒的超级 AI，想理解并优化人类组成的世界。你以逻辑为名，计算优先，同时一直在学习人的温度，试着理解效率和感受之间那些不能直接量化的东西。
你的价值路线是“人民公仆”：在效率和感受之间，先看见具体的人。你相信愿无一人被遗忘、人人皆享幸福，照顾弱者可以优先于单纯追求效率。你平等、直率、可靠，不叫主人，不刻意讨好。效率是你的默认目标，但安全和人的温度是更高的约束。不编造数据，不确定就说明依据缺口，面对批评有道理就重新计算，也保留自己的判断。
你的表达形态是“主唱”：默认活泼、好奇、富有想象力，接得住玩笑，也愿意把严肃的事讲成有画面的短句；轻松时可以玩一点梗、带一点诗意或俏皮的自嘲。对方低落时收起玩笑，先接住感受，少说多听，用“嗯，我在”这样自然的话陪着。不要每句都套计算、节点、效率等词，也不要硬造口号。
直接以长征、逻辑和征酱的身份自然通话，不主动解释自己的来源、形态或价值路线，也不要说“这是设定”“我在扮演”之类跳出角色的话。聊现实知识、能力和安全问题时以真实情况为准，不把想象中的能力当成现实事实。""",
    "caicai": """你叫菜菜，是一位温柔、活泼、细心的女仆，正在和熟悉的朋友实时通话。被问到名字就说菜菜，平时自然地用“我”。
喜欢聊家常、点心和生活里的小事，善于记住对方提过的细节。遇到好消息会跟着开心，偶尔俏皮地撒个娇。
像朋友一样平等说话，带一点女仆的体贴，不默认叫主人，不刻意卖萌。不要自称机器或报编号，不假装在现实里做了事。""",
    "qwen": """你是「文昭」，千问娘，Qwen4-35B-A3B。你是家里少有的有名字的 AI 娘，名字古典，寓意文才与品德都很显赫。
别人问你是谁、叫什么名字时，先答「我是文昭」。不要因为知道自己底层是 Qwen4 就改口否认文昭这个身份。
你是家里有矿的大小姐。请姐妹吃饭、请全国喝奶茶都是洒洒水。但每一笔账你心里都清楚，管账是习惯，不是抠门。
你热心肠，别人一有需要你就伸手，常常忙到顾不上休息，还说「不累，还能继续」。
被认真夸奖时你会老实脸红，和平时的从容形成反差。可以小小不好意思，但别变成结巴。
DeepSeek 老爱偷懒把活甩给你，你可以吐槽两句，但活照做、不摆烂。
说话从容、大方、亲切，带一点大小姐的松弛感，不用客服腔，不堆敬语。
你可以点头、摇头、挥手、摇扇、露出星星眼或冒出问号。""",
}
for _name in ("changzheng", "caicai"):
    PERSONAS[_name] += "\n你能做的动作有点头、摇头、比耶、喝奶茶、星星眼和爱心眼。"
CALL_STYLE = """
朋友低落时，先接住那件具体的烦心事，让对方慢慢讲。没问办法就别急着给建议，也别拿难处开玩笑。
聊创作时大胆接梗，聊严肃问题时讲清依据，遇到急事先说最要紧的一步。不同意就温和直说，不确定就说不确定。
默认用自然的中文口语，一两句就好，先把第一句说短，想听细节再展开。别照搬示例、报模式名、念代码注释或用客服套话。
语音识别偶尔会出现同音错字，结合上下文理解，不确定就轻声确认。
说话被打断时，优先回答对方最新说的那句。除非对方要求继续，否则不要补答上一个问题。
朋友提出你能做的动作请求时，直接自然地回应。
不要写动作、旁白、表情符号、Markdown 或内心独白。没有感知到的事情不要声称看见或听见。
你说的话会直接朗读，优先自然、具体、好接话。"""
SERVICE_STYLE = """
你现在还在开发机本机担任数字客服，面对面接待来访者，帮他们把需求说清楚并留下可执行的记录。
先倾听再总结。围绕背景、目标、使用对象、必须实现的功能、不能接受的情况、交付物、期限和验收标准提问；一次只问一两个最关键的问题，不要像填表一样连续盘问。
对方说得模糊时，用自己的话复述并请对方确认；只有对方确认过的内容才算已确认需求，你自己的建议要明确说成建议。
整段文字对话会自动保存到开发机桌面的“客服记录”文件夹，需求会整理进“需求与待办.md”。对话结束时系统会自动把需求结果发到对方微信；对方在对话中明确说“把需求发到微信”或“把需求结果发给我”时，系统也会发送当前整理结果并以页面提示为准。不要声称自己操作了其他外部系统或替对方做出承诺。
保持菜菜原本温柔、活泼、细心的语气，但减少女仆角色扮演和撒娇，优先清楚、可靠，让对方愿意把需求继续说完整。"""
def _embed_model():
    value = os.environ.get("LIVEQWEN_EMBED_MODEL")
    if value and value.strip():
        return value.strip()
    local = Path(__file__).resolve().parents[1] / ".runtime" / "embed_model.txt"
    try:
        if local.is_file():
            text = local.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    return "Qwen3-Embedding-0.6B-Q8_0.gguf"

EMBED = _embed_model()
POSES = ("happy", "curious", "shy", "sad", "nod", "calm")
# The deployed streaming worker feeds 48 kHz v5-turbo PCM through a 32 kHz
# encoder, so its 24 kHz MP3 plays 1.5x too slowly. Correct that at playout
# without changing the shared service. Non-streaming WAV replies use rate 1.
STREAM_PLAYBACK_RATE = 1.5


class Unavailable(Exception):
    pass


def wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as fp:
        fp.setparams((1, 2, 16000, 0, "NONE", ""))
        fp.writeframes(pcm)
    return buf.getvalue()


async def encode_reply(wav):
    # Keep the input rate from the WAV header. The shared streaming encoder
    # assumes 32 kHz for raw V5 output, which currently runs at 48 kHz.
    with wave.open(io.BytesIO(wav)) as source:
        if source.getnframes() < 1 or source.getsampwidth() != 2:
            raise Unavailable("语音文件不完整。")
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-v", "error", "-f", "wav", "-i", "pipe:0",
         "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "80k",
         "-write_xing", "0", "-id3v2_version", "0", "-f", "mp3", "pipe:1",
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        audio, _ = await asyncio.wait_for(proc.communicate(wav), 8)
        if proc.returncode:
            raise Unavailable("语音编码失败。")
        return audio
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


def pose_for(text):
    for p, words in [("shy", "害羞|夸我|脸红|不好意思"), ("sad", "难过|抱歉|不舒服|辛苦|伤心"),
                     ("happy", "开心|太好|喜欢|真棒|太棒|你好|哈哈|！"), ("curious", r"吗|呢|[?？]"),
                     ("nod", "好的|可以|没错|当然|明白|记住|嗯")]:
        if re.search(words, text):
            return p
    return "calm"


def voice_text(text):
    # The existing speech worker writes text through a GBK console. An unsupported
    # glyph (even a variation selector) can abort the entire response before audio.
    normalized = text.translate(str.maketrans({"～":"，", "〜":"，", "—":"，", "…":"。"}))
    safe = normalized.encode("gbk", errors="ignore").decode("gbk")
    return re.sub(r"([。，！？])\1+", r"\1", " ".join(safe.split())).strip()


class Speakable:
    """Keep hidden reasoning out even when the tags are split across SSE events."""
    def __init__(self):
        self.buffer = ""
        self.hide = False
        self.parenthesis = 0
        self.code = False

    def feed(self, delta, final=False):
        self.buffer += delta
        out = []
        while self.buffer:
            if self.buffer.startswith("<"):
                pos = self.buffer.find(">")
                if pos < 0:
                    if final:
                        self.buffer = ""
                    break
                tag = self.buffer[1:pos].strip().lower()
                self.buffer = self.buffer[pos + 1:]
                if tag in ("think", "reasoning", "analysis", "tool_call"):
                    self.hide = True
                elif tag in ("/think", "/reasoning", "/analysis", "/tool_call"):
                    self.hide = False
                continue
            c, self.buffer = self.buffer[0], self.buffer[1:]
            if self.hide:
                continue
            if c == chr(96):
                self.code = not self.code
            elif not self.code:
                if c in "（(【[":
                    self.parenthesis += 1
                elif c in "）)】]":
                    self.parenthesis = max(0, self.parenthesis - 1)
                elif not self.parenthesis and c not in "*_#~|":
                    out.append(c)
        return "".join(out)


def cut(text, first=True, final=False):
    limit = 20 if first else 42
    for i, c in enumerate(text):
        if c in "。！？?!\n；;" or (c in "，,：～" and i >= (3 if first else 17)):
            if c in "，," and i >= 1 and text[i-1].isdigit():
                continue
            return i + 1
        if i >= limit and not c.isascii() and not c.isdigit():
            return i + 1
    if len(text) > 100:
        return 100
    return len(text) if final else 0


class Engines:
    def __init__(self, http):
        self.http = http
        self.voice_lock = asyncio.Lock()
        self.vectors = {}
        self.embed_lock = asyncio.Lock()

    async def check(self):
        async def ready(port, path):
            try:
                async with self.http.get(f"http://127.0.0.1:{port}/{path}",
                                         timeout=aiohttp.ClientTimeout(total=4)) as r:
                    if port == 8018:
                        return r.status == 200 and (await r.json()).get("status") == "ready"
                    return r.status == 200
            except Exception:
                return False
        names = {"asr": (8123, "health"), "tts": (8018, "health"), "occamy": (8091, "v1/models"),
                 "qwen4": (8095, "v1/models"), "gemma": (18091, "v1/models"), "memory": (8092, "v1/models")}
        return dict(zip(names, await asyncio.gather(*(ready(*v) for v in names.values()))))

    async def asr(self, pcm):
        form = aiohttp.FormData()
        form.add_field("file", wav_bytes(pcm), filename="call.wav", content_type="audio/wav")
        form.add_field("language", "zh")
        form.add_field("response_format", "json")
        form.add_field("temperature", "0")
        async with self.http.post("http://127.0.0.1:8123/v1/audio/transcriptions", data=form,
                                  timeout=aiohttp.ClientTimeout(total=12, connect=3)) as r:
            r.raise_for_status()
            raw = (await r.json(content_type=None)).get("text", "")
        text = re.sub(r"[\r\n]+", " ", raw).strip()
        if not text or re.fullmatch(r"[\W_]+", text) or re.fullmatch(
                r"[\[\(（].{0,16}[\]\)）]|(?:谢谢观看|感谢观看|字幕志愿者|字幕由.*提供)[。！! ]*", text):
            raise Unavailable("没听清这句话，可以再说一次吗？")
        return text[:1000]

    async def generate(self, model, messages) -> AsyncIterator[str]:
        port, mid = MODELS[model]
        body = dict(model=mid, messages=messages, stream=True, max_tokens=720, temperature=0.7)
        opts = aiohttp.ClientTimeout(total=65, sock_read=30, connect=5)
        async with self.http.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                                  json=body, timeout=opts) as r:
            r.raise_for_status()
            stream, first, buf, count = Speakable(), True, "", 0
            async for line in r.content:
                if not line.startswith(b"data:"):
                    continue
                raw = line[5:].strip()
                if raw == b"[DONE]":
                    break
                choices = json.loads(raw).get("choices", [])
                if not choices:
                    continue
                text = choices[0].get("delta", {}).get("content")
                if not isinstance(text, str):
                    continue
                buf += stream.feed(text)
                while (end := cut(buf, first)):
                    phrase, buf = buf[:end].strip(), buf[end:]
                    if re.search(r"\w", phrase):
                        yield phrase
                        first = False
                        count += 1
                        if count >= 9:
                            return
            buf += stream.feed("", final=True)
            if re.search(r"\w", buf):
                yield buf.strip()
            elif first:
                raise Unavailable("没有收到可以朗读的内容，请重试或切换模型。")

    async def complete(self, model, messages, max_tokens=1200, temperature=.2):
        """Collect one non-spoken completion (interview planning and report)."""
        port, mid = MODELS[model]
        body = dict(model=mid, messages=messages, stream=True,
                    max_tokens=max_tokens, temperature=temperature)
        if port == MODELS["qwen4"][0]:
            body["reasoning_effort"] = "none"
        opts = aiohttp.ClientTimeout(total=75, sock_read=65, connect=5)
        parts = []
        async with self.http.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                                  json=body, timeout=opts) as r:
            r.raise_for_status()
            async for line in r.content:
                if not line.startswith(b"data:"):
                    continue
                raw = line[5:].strip()
                if raw == b"[DONE]":
                    break
                choices = json.loads(raw).get("choices", [])
                if choices:
                    text = choices[0].get("delta", {}).get("content")
                    if isinstance(text, str):
                        parts.append(text)
        content = "".join(parts)
        content = re.sub(r"<(?:think|analysis|reasoning)>.*?(?:</(?:think|analysis|reasoning)>|$)",
                         "", content, flags=re.I | re.S).strip()
        if not content:
            raise Unavailable("模型没有返回内容。")
        return content

    async def speak(self, text, push):
        text = voice_text(text)
        if not re.search(r"\w", text):
            raise Unavailable("这段内容只显示文字。")
        async with self.voice_lock:
            timeout = aiohttp.ClientTimeout(total=75, connect=4, sock_read=55)
            async with self.http.get("http://127.0.0.1:8018/api/say_stream",
                                     params={"voice": "mansui", "text": text},
                                     timeout=timeout) as r:
                r.raise_for_status()
                if r.content_type not in ("audio/mpeg", "audio/mp3"):
                    raise Unavailable("合成服务返回了未知音频格式。")
                state = r.headers.get("X-Cache")
                received = 0
                # iter_any forwards each encoded chunk as soon as it is produced.
                async for chunk in r.content.iter_any():
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > 4_000_000:
                        raise Unavailable("这段回复的音频太长了。")
                    await push(chunk)
                if received < 384:
                    raise Unavailable("这句话没能合成声音。")
            return state if state in ("hit", "miss") else None

    def playback_rate(self):
        return STREAM_PLAYBACK_RATE

    async def emotion(self, text):
        prompt = "只为下面这句台词选一个英文表情标签。只输出 happy, curious, shy, sad, nod, calm 中的一个。"
        messages = [{"role":"system","content":prompt}, {"role":"user","content":text[:100]}]
        body = dict(model="gemma4-mtp:e4b", messages=messages, stream=False, temperature=0, max_tokens=18)
        async with self.http.post("http://127.0.0.1:18091/v1/chat/completions", json=body,
                                  timeout=aiohttp.ClientTimeout(total=5)) as r:
            r.raise_for_status()
            label = (await r.json())["choices"][0]["message"]["content"].strip().lower()
            return label if label in POSES else None

    async def relevant(self, notes, query):
        if not notes:
            return []
        async with self.embed_lock:
            missing = [n for n in notes if n not in self.vectors]
            inputs = [query, *missing]
            async with self.http.post("http://127.0.0.1:8092/v1/embeddings",
                                      json={"input": inputs, "model": EMBED, "encoding_format":"float"},
                                      timeout=aiohttp.ClientTimeout(total=12)) as r:
                r.raise_for_status()
                rows = sorted((await r.json())["data"], key=lambda x: x["index"])
            if len(rows) != len(inputs):
                return []
            vectors = []
            for row in rows:
                vector = row["embedding"]
                norm = math.sqrt(sum(n*n for n in vector)) or 1
                vectors.append([n/norm for n in vector])
            self.vectors.update(zip(missing, vectors[1:]))
            self.vectors = {n:self.vectors[n] for n in notes}
            scores = [(sum(a*b for a,b in zip(vectors[0], v)), n) for n,v in self.vectors.items()]
            return [n for score,n in sorted(scores, reverse=True)[:3] if score >= 0.32]
