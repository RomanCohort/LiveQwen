"""Multiplex the fixed meeting inference calls over one authenticated SSH process."""
import asyncio
import contextlib
import json
import subprocess


class Offline(Exception):
    pass


class Bridge:
    def __init__(self, command):
        self.command = command
        self.pending = {}
        self.streams = {}
        self.serial = 0
        self.proc = self.reader = None
        self.connect_lock = asyncio.Lock()
        self.closed = False

    async def open(self):
        async with self.connect_lock:
            if self.closed:
                raise Offline
            if self.proc is not None and self.reader and not self.reader.done():
                return
            if self.proc:
                await self._stop()
            self.proc = await asyncio.create_subprocess_exec(
                *self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                limit=6_000_000)
            self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while line := await self.proc.stdout.readline():
                answer = json.loads(line)
                index = answer["id"]
                callback = self.streams.get(index)
                if callback is not None:
                    if "stream" in answer:
                        callback(answer["stream"])
                    else:
                        callback({"type": "error", "code": str(answer.get("error", "unavailable"))[:80]})
                    continue
                f = self.pending.get(index)
                if f and not f.done():
                    if "value" in answer:
                        f.set_result(answer["value"])
                    else:
                        f.set_exception(Offline())
        except (ValueError, OSError, KeyError, TypeError):
            pass
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(Offline())
            for callback in tuple(self.streams.values()):
                with contextlib.suppress(Exception):
                    callback({"type": "error", "code": "offline"})

    async def call(self, op, timeout=55, **data):
        try:
            await self.open()
        except OSError as e:
            raise Offline from e
        self.serial += 1
        i = self.serial
        packet = json.dumps({"op": op, "id": i, **data}, ensure_ascii=False).encode() + b"\n"
        if len(packet) > 720000 or len(self.pending) >= 10:
            raise Offline
        future = self.pending[i] = asyncio.get_running_loop().create_future()
        pipe = self.proc.stdin
        try:
            async with asyncio.timeout(timeout):
                pipe.write(packet)
                await pipe.drain()
                return await future
        except (OSError, TimeoutError) as e:
            raise Offline from e
        finally:
            self.pending.pop(i, None)
            if future.cancelled() or not future.done():
                future.cancel()
                with contextlib.suppress(OSError, RuntimeError):
                    pipe.write(json.dumps({"op": "cancel", "id": i}).encode() + b"\n")
            elif not future.cancelled():
                future.exception()

    async def stream(self, op, timeout=55, **data):
        """Yield ordered server stream frames until a terminal done/error frame."""
        try:
            await self.open()
        except OSError as e:
            raise Offline from e
        self.serial += 1
        i = self.serial
        packet = json.dumps({"op": op, "id": i, **data}, ensure_ascii=False).encode() + b"\n"
        if len(packet) > 720000 or len(self.pending) + len(self.streams) >= 10:
            raise Offline
        queue = asyncio.Queue()
        self.streams[i] = queue.put_nowait
        pipe = self.proc.stdin
        finished = False
        try:
            pipe.write(packet)
            await pipe.drain()
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                item = await asyncio.wait_for(queue.get(), remaining)
                kind = item.get("type")
                if kind == "error":
                    raise Offline
                if kind == "done":
                    finished = True
                    return
                yield item
        except (OSError, TimeoutError) as e:
            raise Offline from e
        finally:
            self.streams.pop(i, None)
            if not finished:
                with contextlib.suppress(OSError, RuntimeError):
                    pipe.write(json.dumps({"op": "cancel", "id": i}).encode() + b"\n")

    async def _stop(self):
        if self.proc is None:
            return
        proc = self.proc
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            await proc.wait()
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)
        self.proc = self.reader = None

    async def close(self):
        self.closed = True
        async with self.connect_lock:
            await self._stop()
