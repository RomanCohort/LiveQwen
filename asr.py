"""Local-only streaming Zipformer ASR for the live call.

Audio is accepted in 16 kHz signed PCM chunks. A turn is decoded incrementally
on the launcher machine; only the final text needs to cross the SSH tunnel.
"""
from pathlib import Path
import re
import sys
import threading


class ASRUnavailable(Exception):
    """The optional local recognizer cannot be loaded."""


ROOT = Path(__file__).resolve().parent / ".runtime" / "zipformer"
MODEL_FILES = {
    "tokens": "tokens.txt",
    "encoder": "encoder-epoch-99-avg-1.int8.onnx",
    "decoder": "decoder-epoch-99-avg-1.onnx",
    "joiner": "joiner-epoch-99-avg-1.int8.onnx",
}
SAMPLE_RATE = 16000
CHUNK_SAMPLES = 1024
_MODELS = {}
_MODEL_LOCK = threading.Lock()


def normalize_transcript(text):
    """Keep English word spacing while removing spaces between CJK tokens."""
    value = re.sub(r"\s+", " ", text).strip()
    if not value:
        return ""
    value = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", value)
    value = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[A-Za-z0-9])", "", value)
    value = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u3400-\u9fff])", " ", value)
    return value[:1000]


class StreamingASR:
    """One active utterance; serialized inference and bounded memory."""

    def __init__(self, root=ROOT):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._recognizer = None
        self._np = None
        self._stream = None
        self._turn = None
        self._audio_bytes = 0
        self.partial = ""

    @property
    def available(self):
        return self._recognizer is not None

    def warm(self):
        with self._lock:
            self._load()

    def _load(self):
        if self._recognizer is not None:
            return
        key = str(self.root.resolve())
        with _MODEL_LOCK:
            if key in _MODELS:
                self._recognizer, self._np = _MODELS[key]
                return
            missing = [name for name in MODEL_FILES.values()
                       if not (self.root / name).is_file()]
            lib = self.root / "lib"
            if missing or not (lib / "sherpa_onnx").exists():
                raise ASRUnavailable("本地流式语音识别模型未安装")
            if str(lib) not in sys.path:
                sys.path.insert(0, str(lib))
            try:
                import numpy as np
                import sherpa_onnx
                paths = {k: str(self.root / name) for k, name in MODEL_FILES.items()}
                recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                    **paths, num_threads=2, sample_rate=SAMPLE_RATE, feature_dim=80,
                    enable_endpoint_detection=False, decoding_method="greedy_search",
                    max_active_paths=4,
                )
            except Exception as exc:
                raise ASRUnavailable("本地流式语音识别模型加载失败") from exc
            _MODELS[key] = (recognizer, np)
            self._recognizer, self._np = _MODELS[key]

    def start(self, turn):
        with self._lock:
            self._load()
            self._stream = self._recognizer.create_stream()
            self._turn = turn
            self._audio_bytes = 0
            self.partial = ""

    def feed(self, pcm):
        """Consume one PCM chunk and return the current partial transcript."""
        if not isinstance(pcm, (bytes, bytearray)) or len(pcm) % 2:
            raise ValueError("invalid PCM chunk")
        with self._lock:
            if self._stream is None:
                raise ASRUnavailable("没有正在进行的语音回合")
            self._audio_bytes += len(pcm)
            if self._audio_bytes > SAMPLE_RATE * 2 * 50:
                raise ValueError("utterance is too long")
            if not pcm:
                return self.partial
            samples = self._np.frombuffer(pcm, dtype="<i2").astype(self._np.float32)
            samples *= self._np.float32(1.0 / 32768.0)
            self._stream.accept_waveform(SAMPLE_RATE, samples)
            while self._recognizer.is_ready(self._stream):
                self._recognizer.decode_stream(self._stream)
            self.partial = normalize_transcript(self._recognizer.get_result(self._stream))
            return self.partial

    def finish(self):
        """Flush the last frames and release the turn; return final text."""
        with self._lock:
            stream, self._stream = self._stream, None
            if stream is None:
                return ""
            stream.input_finished()
            while self._recognizer.is_ready(stream):
                self._recognizer.decode_stream(stream)
            text = normalize_transcript(self._recognizer.get_result(stream))
            self.partial = ""
            self._turn = None
            return text

    def cancel(self):
        with self._lock:
            self._stream = None
            self._turn = None
            self._audio_bytes = 0
            self.partial = ""
