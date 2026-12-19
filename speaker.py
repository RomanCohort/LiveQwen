"""Local WeSpeaker inference. No disk recording. Short commands use offline Windows speech."""
import asyncio
import base64
import subprocess
from functools import lru_cache
from pathlib import Path
import threading

_gate = threading.Lock()


@lru_cache(maxsize=1)
def _model():
    import numpy as np
    import onnxruntime as ort
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 2
    cfg.inter_op_num_threads = 1
    path = Path(__file__).parent / ".runtime/wespeaker.onnx"
    model = ort.InferenceSession(str(path), cfg, providers=["CPUExecutionProvider"])
    # 16 kHz Kaldi-style log mel features, 25 ms windows, 10 ms hop.
    mel = 1127*np.log1p(np.fft.rfftfreq(512,1/16000)/700)
    knots = np.linspace(1127*np.log1p(20/700),mel[-1],82)
    bank = np.maximum(0,1-abs(mel[:,None]-knots[None,1:-1])/(knots[1]-knots[0]))
    return model,bank,np.hanning(400)**.85


def embed(data):
    if len(data)%2 or not 16000 <= len(data) <= 64000:
        raise ValueError("invalid speaker sample")
    with _gate:
        import numpy as np
        model,bank,window = _model()
        x = np.frombuffer(data,dtype="<i2").astype(np.float32)
        if x.std()<30:
            raise ValueError("silent")
        frames = np.lib.stride_tricks.sliding_window_view(x,400)[::160]
        frames = frames - frames.mean(axis=1,keepdims=True)
        frames[:,1:] -= .97*frames[:,:-1].copy()
        frames[:,0] *= .03
        power = abs(np.fft.rfft(frames*window,512))**2
        feats = np.log(np.maximum(power@bank,1e-7))
        feats -= feats.mean(axis=0)
        v = model.run(None,{"feats":feats[None].astype(np.float32)})[0][0]
        norm = np.linalg.norm(v)
        if not np.isfinite(norm) or norm<1e-6:
            raise ValueError("invalid speaker")
        return (v/norm).tolist()


class Intent:
    """Serialize short-utterance probes, never build a recognition backlog."""
    def __init__(self):
        self.proc = None
        self.busy = False
        self.warmup = None

    def warm(self):
        if self.warmup is None:
            self.warmup = asyncio.create_task(self._open())

    async def _open(self):
        try:
            self.proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoLogo", "-NonInteractive", "-NoProfile",
                "-File", str(Path(__file__).parent / "tools/intent.ps1"),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if (await asyncio.wait_for(self.proc.stdout.readline(), 12)).strip() == b"ready":
                return True
        except (OSError, TimeoutError):
            pass
        await self._stop()
        return False

    async def detect(self, pcm):
        if len(pcm)%2 or not 16000 <= len(pcm) <= 64000:
            raise ValueError
        self.warm()
        if self.busy or not self.warmup.done() or not self.warmup.result() or not self.proc:
            return "unavailable"
        self.busy = True
        try:
            self.proc.stdin.write(base64.b64encode(pcm)+b"\n")
            result = (await asyncio.wait_for(self.proc.stdout.readline(), .55)).strip()
            if result in (b"stop", b"ack", b"unknown"):
                return result.decode()
        except (OSError, TimeoutError):
            pass
        except asyncio.CancelledError:
            await self._stop()
            raise
        finally:
            self.busy = False
        await self._stop()
        return "unavailable"

    async def _stop(self):
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()

    async def close(self):
        if self.warmup:
            await self.warmup
        await self._stop()
