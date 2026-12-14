# -*- coding: utf-8 -*-
"""通话声音流：流式重采样（块边界连续、长度对）、播放（双声道、打断清空）、录音（回调→read、最多留 10 秒、关了返回空）。
用假的 sounddevice，不碰真声卡。"""
import threading
import time
import unittest

import numpy as np

import _env  # noqa: F401
from xiaomo.audio import devices, stream


class FakeStream:
    def __init__(self, **kw):
        self.kw = kw
        self.written = []
        self.started = self.closed = False

    def start(self):
        self.started = True

    def write(self, b):
        self.written.append(b)

    def abort(self):
        pass

    def stop(self):
        pass

    def close(self):
        self.closed = True


class FakeSd:
    def __init__(self):
        self.outs, self.ins = [], []

    def RawOutputStream(self, **kw):
        s = FakeStream(**kw)
        self.outs.append(s)
        return s

    def RawInputStream(self, **kw):
        s = FakeStream(**kw)
        self.ins.append(s)
        return s


class Base(unittest.TestCase):
    def setUp(self):
        self.sd = FakeSd()
        self.saved = (devices._sd, devices.find_dev, devices.wasapi)
        devices._sd = lambda: self.sd
        devices.find_dev = lambda name, kind: (7, 48000.0)
        devices.wasapi = lambda: None

    def tearDown(self):
        devices._sd, devices.find_dev, devices.wasapi = self.saved


def wait_until(cond, secs=3.0):
    t = time.time() + secs
    while time.time() < t:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class ResamplerTests(unittest.TestCase):
    def test_same_rate_passthrough_and_clip(self):
        rs = stream.StreamResampler(16000, 16000)
        y = rs.push(np.array([1, -2, 40000, -40000]))
        self.assertEqual(y.dtype, np.int16)
        self.assertEqual(y.tolist(), [1, -2, 32767, -32768])

    def test_chunked_equals_whole(self):
        x = (np.sin(np.arange(4800) / 7.0) * 10000).astype(np.int16)
        whole = stream.StreamResampler(24000, 48000).push(x)
        rs = stream.StreamResampler(24000, 48000)
        parts = np.concatenate([rs.push(x[i:i + 333]) for i in range(0, len(x), 333)])
        self.assertEqual(len(parts), len(whole))
        self.assertLessEqual(int(np.abs(parts.astype(int) - whole.astype(int)).max()), 1, "块边界不能有跳变")
        self.assertAlmostEqual(len(whole) / len(x), 2.0, delta=0.01)

    def test_downsample_length(self):
        rs = stream.StreamResampler(48000, 16000)
        n = sum(len(rs.push(np.zeros(480, dtype=np.int16))) for _ in range(100))
        self.assertAlmostEqual(n, 16000, delta=2)

    def test_tiny_chunks(self):
        rs = stream.StreamResampler(24000, 48000)
        self.assertEqual(len(rs.push(np.array([5]))), 0, "只有一个样本时先攒着")
        self.assertGreater(len(rs.push(np.array([6, 7]))), 0)


class PlayerTests(Base):
    def test_stereo_output_and_counts(self):
        p = stream.Player("AUX")
        out = self.sd.outs[-1]
        self.assertEqual(out.kw["channels"], 2, "往 Voicemeeter 播必须双声道")
        self.assertEqual(out.kw["samplerate"], 48000)
        pcm = (np.ones(2400, dtype=np.int16) * 1000).tobytes()
        p.put(pcm)
        self.assertTrue(wait_until(lambda: p.idle() and out.written))
        frames = np.frombuffer(b"".join(out.written), dtype=np.int16).reshape(-1, 2)
        self.assertTrue((frames[:, 0] == frames[:, 1]).all(), "左右声道一样")
        self.assertAlmostEqual(len(frames), 4800, delta=2, msg="24k 的 2400 样本到 48k 约 4800 帧")

    def test_interrupt_clears_queue_and_reopens(self):
        p = stream.Player("AUX")
        gate = threading.Event()
        first = self.sd.outs[-1]
        first.write = lambda b: gate.wait(2)          # 卡住第一块
        for _ in range(5):
            p.put(b"\x00\x00" * 2400)
        time.sleep(0.05)
        p.interrupt()
        gate.set()
        self.assertGreaterEqual(len(self.sd.outs), 2, "打断后重开设备")
        self.assertTrue(wait_until(p.idle))
        time.sleep(0.05)
        self.assertEqual(sum(len(s.written) for s in self.sd.outs[1:]), 0, "打断前排着的几块都不再播")


class RecorderTests(Base):
    def test_callback_to_read_and_close(self):
        r = stream.Recorder("B1")
        cb = self.sd.ins[-1].kw["callback"]
        cb(np.ones(4800, dtype=np.int16).tobytes(), 4800, None, None)   # 48k 的 0.1 秒 → 16k 的 ~1600 样本
        got = r.read(1000 * 2)
        self.assertEqual(len(got), 2000)
        r.close()
        rest = r.read(10 ** 6)
        self.assertLess(len(rest), 2000)
        self.assertEqual(r.read(10), b"", "关了又读空了返回空")

    def test_buffer_capped_at_ten_seconds(self):
        r = stream.Recorder("B1")
        cb = self.sd.ins[-1].kw["callback"]
        block = np.zeros(48000, dtype=np.int16).tobytes()
        for _ in range(15):
            cb(block, 48000, None, None)
        self.assertLessEqual(len(r._buf), 16000 * 2 * 10)
        r.close()


if __name__ == "__main__":
    unittest.main()
