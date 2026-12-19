"""Single-session Pipecat worker. Started on demand by the user's SSH client."""
import asyncio
import contextlib
import json
from pathlib import Path
import struct
import sys

import aiohttp
from loguru import logger

logger.remove()
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.workers.runner import WorkerRunner

from .engines import Engines
from .session import Session, Whisper, Dialogue, Synthesis
from .service_record import ServiceRecorder, qwen_summary
from .service_notify import wechat_notifier


def service_record_root(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if "--service-record-dir" not in args:
        return None
    index = args.index("--service-record-dir")
    if index + 1 >= len(args) or not args[index + 1].strip():
        raise SystemExit("missing path after --service-record-dir")
    return Path(args[index + 1]).expanduser().resolve()


def read_packet():
    raw = sys.stdin.buffer.read(4)
    if len(raw) != 4:
        raise EOFError
    length, = struct.unpack("!I", raw)
    if not 1 <= length <= 98304:
        raise ValueError
    blob = sys.stdin.buffer.read(length)
    if len(blob) != length:
        raise EOFError
    if blob[:1] == b"J":
        return json.loads(blob[1:])
    if blob[:1] == b"B":
        return blob[1:]
    raise ValueError


def send_packet(payload):
    sys.stdout.buffer.write(struct.pack("!I", len(payload)) + payload)
    sys.stdout.buffer.flush()


async def run():
    out_lock = asyncio.Lock()
    async def writer(message):
        data = (b"B" + message if isinstance(message, bytes) else
                b"J" + json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode())
        async with out_lock:
            await asyncio.to_thread(send_packet, data)

    async with aiohttp.ClientSession(trust_env=False) as http:
        root = service_record_root()
        recorder = ServiceRecorder(
            root, summarizer=lambda system, prompt: qwen_summary(http, system, prompt),
            notifier=wechat_notifier() if root is not None else None
        ) if root is not None else None
        s = Session(Engines(http), writer, recorder=recorder)
        if recorder is not None:
            recorder.notify = lambda message: s.event("notice", message=message)
        pipeline = Pipeline([Whisper(s), Dialogue(s), Synthesis(s)])
        worker = s.worker = PipelineWorker(pipeline, enable_rtvi=False, idle_timeout_secs=None,
                                         enable_turn_tracking=False, cancel_timeout_secs=5)
        runner = WorkerRunner(handle_sigint=False)
        ready = asyncio.Event()

        @worker.event_handler("on_pipeline_started")
        async def started(worker, frame):
            ready.set()

        await runner.add_workers(worker)
        task = asyncio.create_task(runner.run())
        try:
            checks = asyncio.create_task(s.engines.check())
            await asyncio.wait_for(ready.wait(), timeout=15)
            ready_fields = {"services": await checks}
            if recorder is not None:
                ready_fields["recordDir"] = str(recorder.session_dir)
            await s.event("ready", **ready_fields)
            while not task.done():
                msg = await asyncio.to_thread(read_packet)
                await s.handle(msg)
        except (EOFError, OSError, ValueError, asyncio.TimeoutError):
            pass
        finally:
            await s.close()
            if not task.done():
                await worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                await asyncio.wait_for(task, timeout=6)


if __name__ == "__main__":
    asyncio.run(run())
