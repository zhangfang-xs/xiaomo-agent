# -*- coding: utf-8 -*-
"""通话用的连续声音流：Player 往 Voicemeeter AUX Input 播（助理说话），Recorder 从 Voicemeeter Out B1 录（听微信）。

外面统一用 24 kHz（播）／16 kHz（录）单声道 int16；设备按自己的采样率，软件里流式重采样（块边界不爆音）。
往 Voicemeeter 播必须双声道（单声道音高翻倍、丢样）。播放延迟 0.2 秒：CPU 满载时更小会断音。
"""
from __future__ import annotations

import queue
import threading
import time

import numpy as np

from . import devices


class StreamResampler:
    """带余样的流式线性重采样。"""

    def __init__(self, src, dst):
        self.src, self.dst = int(src), int(dst)
        self.buf = np.zeros(0, dtype=np.float32)
        self.pos = 0.0

    def push(self, data):
        x = np.asarray(data, dtype=np.float32)
        if self.src == self.dst:
            return np.clip(x, -32768, 32767).astype(np.int16)
        self.buf = np.concatenate([self.buf, x]) if self.buf.size else x
        if self.buf.size < 2:
            return np.zeros(0, dtype=np.int16)
        step = self.src / self.dst
        n = int((self.buf.size - 1 - self.pos) / step)
        if n <= 0:
            return np.zeros(0, dtype=np.int16)
        idx = self.pos + np.arange(n) * step
        i0 = np.floor(idx).astype(np.int64)
        f = idx - i0
        y = self.buf[i0] * (1 - f) + self.buf[i0 + 1] * f
        self.pos += n * step
        drop = int(self.pos)
        if drop > 0:
            self.buf = self.buf[drop:]
            self.pos -= drop
        return np.clip(y, -32768, 32767).astype(np.int16)


class Player:
    """独立线程播放。put() 喂 24 kHz 单声道；interrupt() 立刻清空（对方开口打断时）。"""

    IN_RATE = 24000

    def __init__(self, dev_name, latency=0.2):
        self.dev, self.dev_sr = devices.find_dev(dev_name, "output")
        self.latency = latency
        self.q = queue.Queue()
        self.busy = False
        self.t_idle = time.time()
        self.stream = None
        self._lock = threading.Lock()
        self._open()
        threading.Thread(target=self._run, daemon=True).start()

    def _open(self):
        sd = devices._sd()
        with self._lock:
            try:
                if self.stream is not None:
                    self.stream.abort()
                    self.stream.close()
            except Exception:
                pass
            kw = dict(samplerate=int(self.dev_sr), channels=2, dtype="int16", device=self.dev, blocksize=0,
                      latency=self.latency)
            extra = devices.wasapi()
            if extra is not None:
                kw["extra_settings"] = extra
            self.stream = sd.RawOutputStream(**kw)
            self.stream.start()
            self._rs = StreamResampler(self.IN_RATE, int(self.dev_sr))

    def _run(self):
        while True:
            d = self.q.get()
            self.busy = True
            try:
                y = self._rs.push(np.frombuffer(d, dtype=np.int16))
                if len(y):
                    self.stream.write(np.repeat(y[:, None], 2, axis=1).tobytes())
            except Exception:
                try:
                    self._open()
                except Exception:
                    pass
            if self.q.empty():
                self.busy = False
                self.t_idle = time.time()

    def put(self, d):
        self.q.put(d)

    def idle(self):
        return not self.busy and self.q.empty()

    def interrupt(self):
        with self.q.mutex:
            self.q.queue.clear()
        try:
            self._open()
        except Exception:
            pass


class Recorder:
    """连续录音，read(n) 给 16 kHz 单声道 int16 字节。"""

    OUT_RATE = 16000

    def __init__(self, dev_name):
        sd = devices._sd()
        self.dev, self.dev_sr = devices.find_dev(dev_name, "input")
        self._rs = StreamResampler(int(self.dev_sr), self.OUT_RATE)
        self._buf = bytearray()
        self._cv = threading.Condition()
        self._closed = False
        kw = dict(samplerate=int(self.dev_sr), channels=1, dtype="int16", device=self.dev, blocksize=0,
                  latency=0.04, callback=self._cb)
        extra = devices.wasapi()
        if extra is not None:
            kw["extra_settings"] = extra
        self.stream = sd.RawInputStream(**kw)
        self.stream.start()

    def _cb(self, indata, frames, time_info, status):
        y = self._rs.push(np.frombuffer(bytes(indata), dtype=np.int16))
        if len(y):
            with self._cv:
                self._buf.extend(y.tobytes())
                if len(self._buf) > self.OUT_RATE * 2 * 10:      # 没人读时最多留 10 秒
                    del self._buf[:len(self._buf) - self.OUT_RATE * 2 * 10]
                self._cv.notify_all()

    def read(self, n):
        with self._cv:
            while len(self._buf) < n and not self._closed:
                self._cv.wait(timeout=1.0)
            if self._closed and not self._buf:
                return b""
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

    def close(self):
        self._closed = True
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
        with self._cv:
            self._cv.notify_all()
