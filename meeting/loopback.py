"""Explicit WASAPI render loopback only. No physical microphone is opened on the host."""
import asyncio
import hashlib
import threading
import time

import numpy as np


def _identity(device):
    raw = f"{device['index']}|{device['name']}|{device['defaultSampleRate']}"
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def list_outputs():
    try:
        import pyaudiowpatch as pa
        with pa.PyAudio() as driver:
            return [{"id": _identity(d), "name": d["name"].replace(" [Loopback]", "")}
                    for d in driver.get_loopback_device_info_generator() if d["isLoopbackDevice"]]
    except Exception:
        return []


class Resample:
    def __init__(self, rate, channels):
        self.channels = channels
        self.rate = rate
        self.rest = np.empty(0, np.float32)
        self.output = bytearray()

    def feed(self, data):
        mono = np.frombuffer(data, "<i2").reshape(-1, self.channels).mean(axis=1, dtype=np.float32)
        raw = np.concatenate((self.rest, mono))
        # Process blocks of exactly 20 ms, including 44.1 and 48 kHz endpoints.
        block = self.rate//50
        length = len(raw)//block*block
        if not length:
            self.rest = raw
            return
        frames, self.rest = raw[:length], raw[length:]
        if self.rate%16000 == 0:
            resampled = frames.reshape(-1, self.rate//16000).mean(axis=1)
        else:
            resampled = np.interp(np.arange(length//block*320)*block/320, np.arange(length), frames)
        self.output.extend(resampled.astype("<i2").tobytes())
        while len(self.output) >= 2048:
            yield bytes(self.output[:2048])
            del self.output[:2048]


class Loopback:
    def __init__(self, device, push, lost):
        self.device, self.push, self.lost = device, push, lost
        self.stop_signal = threading.Event()
        self.loop = asyncio.get_running_loop()
        self.ready = self.loop.create_future()
        self.thread = threading.Thread(target=self._capture, name="meeting-output", daemon=True)

    def _result(self, success):
        if not self.ready.done():
            self.ready.set_result(success)
        elif not success and not self.stop_signal.is_set():
            self.lost()

    def _capture(self):
        try:
            import pyaudiowpatch as pa
            with pa.PyAudio() as driver:
                dev = next(d for d in driver.get_loopback_device_info_generator()
                           if d["isLoopbackDevice"] and _identity(d) == self.device)
                rate, channels = int(dev["defaultSampleRate"]), int(dev["maxInputChannels"])
                if not 1 <= channels <= 16 or not 16000 <= rate <= 192000:
                    raise ValueError
                converter = Resample(rate, channels)
                last = time.monotonic()

                def receive(data, frames, info, status):
                    nonlocal last
                    if self.stop_signal.is_set():
                        return None, pa.paComplete
                    last = time.monotonic()
                    for chunk in converter.feed(data):
                        self.loop.call_soon_threadsafe(self.push, chunk)
                    return None, pa.paContinue

                with driver.open(format=pa.paInt16, channels=channels, rate=rate, input=True,
                                 input_device_index=dev["index"], frames_per_buffer=rate//25,
                                 stream_callback=receive) as stream:
                    self.loop.call_soon_threadsafe(self._result, True)
                    while not self.stop_signal.wait(.064):
                        if not stream.is_active():
                            raise RuntimeError
                        # WASAPI may deliver no packets at all when the last player stops.
                        if time.monotonic()-last > .13:
                            self.loop.call_soon_threadsafe(self.push, bytes(2048))
        except Exception:
            if not self.stop_signal.is_set() and not self.loop.is_closed():
                self.loop.call_soon_threadsafe(self._result, False)

    async def start(self):
        self.thread.start()
        if not await asyncio.wait_for(self.ready, 8):
            raise ValueError("所选播放设备不可用，请重新选择，或使用浏览器共享音频。")

    async def close(self):
        self.stop_signal.set()
        if self.thread.is_alive():
            await asyncio.to_thread(self.thread.join, 2)
