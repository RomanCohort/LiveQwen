"""Two independent VAD/ASR streams and session-scoped speaker clustering."""
import asyncio
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import threading
import time

import numpy as np

from asr import StreamingASR
from speaker import embed

FRAME = 1024  # 512 samples, mono, 16 kHz, signed int16
RECOGNIZER_LOCK = threading.Lock()
_FINISH = object()


class PlaybackReference:
    """Reject digitally looped-back TTS without muting simultaneous participants."""
    def __init__(self):
        self.tail = bytes()
        self.last = -100.

    def update(self, data):
        if not data or len(data) > FRAME*4 or len(data)%FRAME:
            return
        now = time.monotonic()
        if now-self.last > .4:
            self.tail = bytes()
        self.last = now
        self.tail = (self.tail+data)[-FRAME*28:]

    def filter(self, pcm):
        if time.monotonic()-self.last > .45 or len(self.tail) <= len(pcm):
            return pcm
        ref = np.frombuffer(self.tail, "<i2").astype(np.float32)
        x = np.frombuffer(pcm, "<i2").astype(np.float32)
        power = float(x@x)
        if power < len(x)*30**2:
            return pcm
        # One fixed delay and gain fit per 64 ms. Overlap survives subtraction.
        scores = np.correlate(ref, x, "valid")
        integral = np.concatenate(([0.], np.cumsum(ref*ref, dtype=np.float64)))
        energy = integral[len(x):]-integral[:-len(x)]
        confidence = scores**2/np.maximum(energy*power, 1)
        index = int(np.argmax(confidence))
        if confidence[index] < .35 or energy[index] < len(x)*20**2:
            return pcm
        if confidence[index] > .965:
            return bytes(len(pcm))
        out = x-ref[index:index+len(x)]*(scores[index]/energy[index])
        return np.clip(out, -32768,32767).astype("<i2").tobytes()


@lru_cache(maxsize=1)
def vad_model():
    import onnxruntime as ort
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = cfg.inter_op_num_threads = 1
    path = Path(__file__).resolve().parents[1]/"public/audio/silero_vad_v5.onnx"
    return ort.InferenceSession(str(path), cfg, providers=["CPUExecutionProvider"])


def features(data):
    if len(data) < 16000:
        return None
    try:
        return np.asarray(embed(data[:64000]), dtype=np.float32)
    except ValueError:
        return None


def trim(data):
    """Discard long VAD pads for speaker scoring, keep the original for ASR."""
    samples = np.frombuffer(data, "<i2").astype(np.float32)
    if samples.size < 8000:
        return data
    blocks = samples[:len(samples)//320*320].reshape(-1, 320)
    energy = np.sqrt(np.mean(blocks**2, axis=1))
    active = np.flatnonzero(energy > max(38, np.max(energy)*.055))
    if len(active) == 0:
        return data
    return data[max(0, int(active[0])-1)*640:(int(active[-1])+2)*640]


def fingerprint(pcm):
    voice = trim(pcm)
    n = len(voice)
    vectors = [features(voice[start:start+64000]) for start in sorted({0, max(0, n-64000)})]
    vectors = [v for v in vectors if v is not None]
    if not vectors:
        return None, n/32000
    if len(vectors) == 2 and vectors[0] @ vectors[1] < .12:
        return None, n/32000
    v = np.sum(vectors, axis=0)
    return v / max(1e-7, np.linalg.norm(v)), n/32000


def split_points(pcm, cap=5):
    """Find sustained identity changes, snapping cuts to nearby low-energy boundaries."""
    if len(pcm) < 70000:
        return []
    x = np.frombuffer(pcm, "<i2").astype(np.float32)
    energy = np.mean(x[:len(x)//320*320].reshape(-1, 320)**2, axis=1)
    candidates = []
    # Reuse adjacent windows: one embedding per second instead of five.
    positions = list(range(0, len(energy)-49, 42))
    if len(energy)-50-positions[-1] >= 18:
        positions.append(len(energy)-50)
    vectors = [features(pcm[pos*640:pos*640+32000]) for pos in positions]
    for i, (a, b) in enumerate(zip(vectors, vectors[1:])):
        center = (positions[i]+positions[i+1]+50)//2
        if a is None or b is None:
            continue
        similarity = float(a @ b)
        if similarity > .19:
            continue
        around = energy[center-17:center+18]
        low = np.convolve(around, np.ones(3)/3, mode="valid")
        position = center-16+int(np.argmin(low))
        if low.min() > max(900, float(around.mean())*.12) and similarity > .055:
            continue
        point = position*640
        if point < 26500 or len(pcm)-point < 26500:
            continue
        candidates.append((similarity, point))
    points = []
    for score, point in sorted(candidates):
        if all(abs(other-point) >= 33000 for other in points):
            points.append(point)
        if len(points) >= cap:
            break
    return sorted(points)


@dataclass
class Cluster:
    key: str
    vector: np.ndarray
    n: int = 1


class Voices:
    def __init__(self, anchor=None):
        self.anchor = np.asarray(anchor, dtype=np.float32) if anchor is not None else None
        self.groups = {"mic": [], "remote": []}

    def identify(self, source, vector, duration):
        if vector is None or duration < .5:
            return "unknown"
        groups = self.groups[source]
        best = sorted(((float(vector @ c.vector), c) for c in groups), reverse=True, key=lambda p:p[0])
        own = float(vector @ self.anchor) if self.anchor is not None and source == "mic" else -1
        score = best[0][0] if best else -1
        if own >= (.42 if duration < .9 else .36) and own > score+.04:
            return "self"
        if score >= (.43 if duration < .85 else .34):
            if len(best)>1 and score-best[1][0] < .055 or abs(score-own) < .04:
                return "unknown"
            item = best[0][1]
            if duration >= 1.0 and score >= .43:
                v = item.vector*min(7, item.n)+vector
                item.vector = v/max(1e-7, np.linalg.norm(v))
                item.n += 1
            return item.key
        if duration < .84 or max(score, own) > .25 or len(groups) >= 24:
            return "unknown"
        key = ("现场" if source == "mic" else "远端")+chr(65+len(groups))
        groups.append(Cluster(key, vector))
        return key


class Segmenter:
    def __init__(self):
        self.net = vad_model()
        self.rate = np.array(16000, dtype=np.int64)
        self.asr = StreamingASR()
        self.no_asr = False
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.tail = np.zeros(64, np.float32)
        self.pad = deque(maxlen=7)
        self.frames = []
        self.voiced = self.quiet = self.onset = 0
        self.partial = ""
        self.asr.cancel()

    def finish(self):
        """Finalize already received speech without waiting for the silence threshold."""
        if not self.frames:
            return []
        events = []
        if not self.no_asr:
            try:
                with RECOGNIZER_LOCK:
                    # Zipformer needs right context when pause, end or the length limit cuts speech.
                    if self.quiet < 17:
                        self.asr.feed(bytes((17-self.quiet)*FRAME))
                    self.partial = self.asr.finish() or self.partial
            except Exception:
                self.no_asr = True
                events.append(("fallback", None))
        if self.voiced >= 6:
            audio = b"".join(self.frames[:len(self.frames)-max(0,self.quiet-6)])
            events.append(("end", (audio, self.partial)))
        else:
            events.append(("drop", None))
        self.frames = []
        self.voiced = self.quiet = 0
        self.partial = ""
        return events

    def consume(self, data):
        events = []
        for offset in range(0, len(data), FRAME):
            part = data[offset:offset+FRAME]
            x = np.frombuffer(part, "<i2").astype(np.float32)/32768
            prob, self.state = self.net.run(None, {"input": np.concatenate((self.tail, x))[None],
                                                   "sr": self.rate, "state": self.state})
            self.tail = x[-64:]
            p = prob.item()
            starting = not self.frames
            if starting:
                self.pad.append(part)
                self.onset = self.onset+1 if p >= .56 else 0
                if self.onset < 2:
                    continue
                self.frames = list(self.pad)
                self.pad.clear()
                self.onset = 0
                self.voiced = 2
                events.append(("start", None))
                feed = b"".join(self.frames)
            else:
                self.frames.append(part)
                feed = part
                if p >= .46:
                    self.voiced += 1
                    self.quiet = 0
                elif p < .32:
                    self.quiet += 1
            done = self.quiet >= 17 or len(self.frames) >= 335
            if not self.no_asr:
                try:
                    with RECOGNIZER_LOCK:
                        if starting:
                            self.asr.start(1)
                        text = self.asr.feed(feed)
                        if text and text != self.partial:
                            self.partial = text
                            if not done:
                                events.append(("partial", text))
                except Exception:
                    self.no_asr = True
                    events.append(("fallback", None))
            if done:
                events.extend(self.finish())
        return events


def analyze(pcm, transcript):
    """Resolve close handoffs on each channel before assigning a speaker."""
    try:
        points = split_points(pcm)
        results = []
        start = 0
        for end in points+[len(pcm)]:
            section = pcm[start:end]
            text = transcript
            if points:
                try:
                    with RECOGNIZER_LOCK:
                        asr = StreamingASR()
                        asr.start(1)
                        asr.feed(section+bytes(17*FRAME))
                        text = asr.finish()
                except Exception:
                    text = ""
            v, duration = fingerprint(section)
            results.append((start/32000, section, text, v, duration))
            start = end
        return results
    except Exception:
        return [(0, pcm, transcript, None, 0)]


class Lane:
    """A backlogged or failed input never blocks the WebSocket or the other channel."""
    def __init__(self, source, callback, reference=None):
        self.source, self.callback = source, callback
        self.reference = reference
        self.queue = asyncio.Queue(maxsize=55)
        self.task = None
        self.closed = False

    async def start(self):
        self.vad = await asyncio.to_thread(Segmenter)
        self.task = asyncio.create_task(self._read())

    def push(self, data):
        if self.closed or not data or len(data)%FRAME or len(data) > 10*FRAME:
            return
        if self.queue.full():
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(None)
        self.queue.put_nowait((time.monotonic(), data))

    async def _read(self):
        try:
            meter = 0.
            while True:
                item = await self.queue.get()
                if item is _FINISH:
                    for kind, value in await asyncio.to_thread(self.vad.finish):
                        await self.callback(self.source, kind, value)
                    return
                if item is None:
                    self.vad.reset()
                    await self.callback(self.source, "overflow", None)
                    continue
                received, data = item
                if self.reference:
                    data = self.reference.filter(data)
                if time.monotonic()-meter >= .22:
                    meter = time.monotonic()
                    peak = np.max(np.abs(np.frombuffer(data, "<i2").astype(np.int32)))
                    await self.callback(self.source, "level", round(float(peak)/32768, 3))
                for kind, value in await asyncio.to_thread(self.vad.consume, data):
                    await self.callback(self.source, kind, received if kind == "start" else value)
        except Exception:
            self.closed = True
            await self.callback(self.source, "failure", None)

    async def drain(self):
        if self.closed or not self.task or self.task.done():
            return
        self.closed = True
        await self.queue.put(_FINISH)
        await self.task

    async def stop(self):
        self.closed = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
