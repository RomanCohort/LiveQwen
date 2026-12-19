import asyncio
import json
from pathlib import Path
import sys
import unittest
import wave

import aiohttp
from aiohttp import web

from app.engines import Engines
from asr import MODEL_FILES, StreamingASR, normalize_transcript
from launcher import Host
import preferences
sys.path.insert(0, str(Path(__file__).resolve().parent))
from voices import prepare


FAKE_WORKER = """
import json,struct,sys
def send(event_type,**fields):
    body=b"J"+json.dumps(dict(type=event_type,**fields),ensure_ascii=False).encode()
    sys.stdout.buffer.write(struct.pack("!I",len(body))+body)
    sys.stdout.buffer.flush()
send("ready",services={})
while True:
    raw=sys.stdin.buffer.read(4)
    if len(raw)<4: break
    data=sys.stdin.buffer.read(struct.unpack("!I",raw)[0])
    if data[:1]==b"B":
        send("seen",kind="binary",size=len(data)-1)
    else:
        event=json.loads(data[1:])
        send("seen",kind=event.get("type"),event=event)
"""


def pcm_fixture(index, limit=None):
    file = prepare() / f"{index}.wav"
    with wave.open(str(file)) as wav:
        pcm = wav.readframes(wav.getnframes())
    return pcm[:limit] if limit else pcm


class TranscriptTests(unittest.TestCase):
    def test_normalize_chinese_and_bilingual(self):
        self.assertEqual(normalize_transcript(" 你 好 呀 \n 今天 "), "你好呀今天")
        self.assertEqual(normalize_transcript("我 今天 参加 了 ONLINE MEETING 能 帮 我"),
                         "我今天参加了ONLINE MEETING 能帮我")
        self.assertEqual(normalize_transcript("  "), "")

    def test_asr_engine_preference_is_validated(self):
        self.assertEqual(preferences.checked({"asr": "local", "volume": 60}),
                         {"asr": "local", "volume": 60})
        self.assertEqual(preferences.checked({"asr": "whisper"}),
                         {"asr": "whisper"})
        self.assertEqual(preferences.checked({"asr": "other"}), {})
        self.assertEqual(preferences.checked({"voiceFilter": False}), {"voiceFilter": False})


@unittest.skipUnless(all((Path(__file__).resolve().parents[1] / ".runtime" / "zipformer" /
                          name).is_file() for name in MODEL_FILES.values()),
                     "local Zipformer model is not installed")
class LocalASRTests(unittest.TestCase):
    def setUp(self):
        self.asr = StreamingASR()

    def test_incremental_partial_and_final_without_waiting_for_upload(self):
        pcm = pcm_fixture(8)
        self.asr.start(1)
        partials = []
        for offset in range(0, len(pcm), 2048):
            partials.append(self.asr.feed(pcm[offset:offset + 2048]))
        self.assertTrue(any(partials))
        self.assertEqual(self.asr.finish(), "请用一句话介绍自己")
        self.asr.start(2)
        pcm = pcm_fixture(9)
        for offset in range(0, len(pcm), 2048):
            self.asr.feed(pcm[offset:offset + 2048])
        self.assertEqual(self.asr.finish(), "能听见我说话吗")

    def test_cancel_drops_unfinished_audio(self):
        self.asr.start(1)
        self.asr.feed(pcm_fixture(8, 9000))
        self.asr.cancel()
        self.assertEqual(self.asr.finish(), "")
        self.assertEqual(self.asr.partial, "")


class StreamingSynthesisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.first, self.release = asyncio.Event(), asyncio.Event()
        self.queries = []

        async def stream(request):
            self.queries.append(dict(request.query))
            response = web.StreamResponse(headers={"Content-Type": "audio/mpeg",
                                                   "X-Cache": "miss"})
            await response.prepare(request)
            await response.write(b"a" * 1024)
            self.first.set()
            await self.release.wait()
            await response.write(b"b" * 1024)
            await response.write_eof()
            return response

        app = web.Application()
        app.router.add_get("/api/say_stream", stream)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        self.addAsyncCleanup(runner.cleanup)
        self.http = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.base = "http://127.0.0.1:" + str(runner.addresses[0][1])
        base, client = self.base, self.http

        class Loopback:
            def get(self, url, **kwargs):
                return client.get(base + "/api/say_stream", **kwargs)

        self.engine = Engines(Loopback())

    async def test_first_audio_is_forwarded_before_synthesis_finishes(self):
        sent = []

        async def push(chunk):
            sent.append(chunk)

        async def run():
            return await self.engine.speak("你好。", push)

        task = asyncio.create_task(run())
        await asyncio.wait_for(self.first.wait(), 2)
        await asyncio.sleep(0.03)
        self.assertTrue(sent, "first MP3 bytes must arrive before server completion")
        self.assertFalse(task.done())
        self.release.set()
        self.assertEqual(await asyncio.wait_for(task, 2), "miss")
        self.assertEqual(b"".join(sent), b"a" * 1024 + b"b" * 1024)
        self.assertEqual(self.queries, [{"text": "你好。", "voice": "mansui"}])


class WhisperEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_uses_dev_fastflowlm_transcription_endpoint(self):
        class Reply:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def raise_for_status(self):
                pass

            async def json(self, content_type=None):
                return {"model": "", "text": " 你好呀,今天心情怎么样? "}

        class FakeHTTP:
            def post(self, url, **kwargs):
                self.url, self.kwargs = url, kwargs
                return Reply()

        http = FakeHTTP()
        text = await Engines(http).asr(b"\0\0" * 8000)
        self.assertEqual(http.url, "http://127.0.0.1:8123/v1/audio/transcriptions")
        self.assertEqual(text, "你好呀,今天心情怎么样?")


class ASRBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = Host(worker=[sys.executable, "-u", "-c", FAKE_WORKER])
        self.url = await self.host.open()
        self.client = aiohttp.ClientSession()
        self.addAsyncCleanup(self.client.close)
        self.addAsyncCleanup(self.host.close)

    async def connect(self):
        return await self.client.ws_connect(
            self.host.address + "/ws", origin=self.host.address,
            protocols=["caicai", self.host.token])

    @unittest.skipUnless(all((Path(__file__).resolve().parents[1] / ".runtime" / "zipformer" /
                              name).is_file() for name in MODEL_FILES.values()),
                         "local Zipformer model is not installed")
    async def test_only_final_transcript_crosses_tunnel(self):
        pcm = pcm_fixture(8)
        async with await self.connect() as ws:
            self.assertEqual((await ws.receive_json())["type"], "ready")
            await ws.send_json(dict(type="start", turn=1, model="occamy", character="caicai", asr="local"))
            for offset in range(0, len(pcm), 2048):
                await ws.send_bytes(pcm[offset:offset + 2048])
            await ws.send_json(dict(type="preview", turn=1, mark=9000))
            await ws.send_json(dict(type="end", turn=1, mark=9000))
            seen = await asyncio.wait_for(ws.receive_json(), 8)
            self.assertEqual(seen["kind"], "text")
            event = seen["event"]
            self.assertEqual(event["text"], "请用一句话介绍自己")
            self.assertEqual(event["character"], "caicai")
            self.assertEqual(event["turn"], 1)
            self.assertNotIn("mark", event)

    async def test_unavailable_local_asr_falls_back_to_original_audio(self):
        class FailingASR(StreamingASR):
            def warm(self):
                raise RuntimeError("unavailable")
            def start(self, turn):
                raise RuntimeError("unavailable")

        self.host.asr = FailingASR()
        async with await self.connect() as ws:
            self.assertEqual((await ws.receive_json())["type"], "ready")
            await ws.send_json(dict(type="start", turn=2, model="occamy", asr="local"))
            await ws.send_bytes(b"\0" * 2048)
            await ws.send_json(dict(type="end", turn=2))
            first = await asyncio.wait_for(ws.receive_json(), 3)
            second = await asyncio.wait_for(ws.receive_json(), 3)
            third = await asyncio.wait_for(ws.receive_json(), 3)
            self.assertEqual((first["kind"], second["kind"], third["kind"]),
                             ("start", "binary", "end"))
            self.assertEqual(second["size"], 2048)
            self.assertEqual(first["event"]["turn"], 2)

    async def test_explicit_whisper_mode_bypasses_local_recognizer(self):
        async with await self.connect() as ws:
            self.assertEqual((await ws.receive_json())["type"], "ready")
            await ws.send_json(dict(type="start", turn=3, model="occamy", asr="whisper"))
            await ws.send_bytes(b"\1\0" * 1024)
            await ws.send_json(dict(type="end", turn=3, mark=0))
            seen = [await asyncio.wait_for(ws.receive_json(), 3) for _ in range(3)]
            self.assertEqual([item["kind"] for item in seen], ["start", "binary", "end"])
            self.assertEqual(seen[0]["event"]["asr"], "whisper")

    async def test_missing_asr_field_defaults_to_whisper(self):
        async with await self.connect() as ws:
            self.assertEqual((await ws.receive_json())["type"], "ready")
            await ws.send_json(dict(type="start", turn=4, model="occamy"))
            await ws.send_bytes(b"\1\0" * 1024)
            await ws.send_json(dict(type="end", turn=4))
            seen = [await asyncio.wait_for(ws.receive_json(), 3) for _ in range(3)]
            self.assertEqual([item["kind"] for item in seen], ["start", "binary", "end"])


if __name__ == "__main__":
    unittest.main()
