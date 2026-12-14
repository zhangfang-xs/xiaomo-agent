# -*- coding: utf-8 -*-
"""声音设备：按名字找设备（WASAPI 优先）、重采样、往 Voicemeeter 的某个输入写声音、从某个输出录声音。

设备一般只认 44.1/48 kHz；合成的语音是 24 kHz、识别要 16 kHz，都在软件里重采样。
往 Voicemeeter 写声音必须开双声道（单声道会音高翻倍、丢样，实测踩过）。
"""
from __future__ import annotations

import numpy as np


def _sd():
    import sounddevice as sd
    return sd


def wasapi():
    try:
        return _sd().WasapiSettings(exclusive=False)
    except Exception:
        return None


def find_dev(name, kind):
    """kind：input／output。名字包含即可，WASAPI 的、名字开头一样的优先。-> (设备号, 默认采样率)。"""
    sd = _sd()
    name = (name or "").strip()
    if not name:
        raise RuntimeError("设备名为空")
    cands = []
    for i, d in enumerate(sd.query_devices()):
        nm = d.get("name") or ""
        if name.lower() not in nm.lower():
            continue
        if kind == "input" and d.get("max_input_channels", 0) <= 0:
            continue
        if kind == "output" and d.get("max_output_channels", 0) <= 0:
            continue
        try:
            host = sd.query_hostapis()[d["hostapi"]]["name"]
        except Exception:
            host = ""
        score = (2 if "wasapi" in host.lower() else 0) + (1 if nm.lower().startswith(name.lower()) else 0)
        cands.append((score, i, float(d.get("default_samplerate") or 48000)))
    if not cands:
        raise RuntimeError("找不到%s设备：%s（装好 Voicemeeter 了吗？）" % ("录音" if kind == "input" else "播放", name))
    cands.sort(reverse=True)
    return cands[0][1], cands[0][2]


def resample_int16(data, src, dst):
    """整段线性重采样。"""
    src, dst = int(src), int(dst)
    x = np.asarray(data, dtype=np.float32)
    if src == dst or x.size == 0:
        return x.astype(np.int16)
    n = int(round(len(x) * dst / src))
    if n <= 0:
        return np.zeros(0, dtype=np.int16)
    y = np.interp(np.linspace(0, 1, n, endpoint=False), np.linspace(0, 1, len(x), endpoint=False), x)
    return np.clip(y, -32768, 32767).astype(np.int16)


def to_stereo_bytes(pcm_mono_int16):
    a = np.asarray(pcm_mono_int16, dtype=np.int16)
    return np.repeat(a[:, None], 2, axis=1).tobytes()


def open_output(name, src_rate, pcm):
    """打开名字为 name 的播放设备，把 src_rate 的单声道 PCM 转成它要的双声道。-> (已开始的流, 要写的字节)。"""
    sd = _sd()
    dev, sr = find_dev(name, "output")
    data = to_stereo_bytes(resample_int16(np.frombuffer(pcm, dtype=np.int16), src_rate, int(sr)))
    kw = dict(samplerate=int(sr), channels=2, dtype="int16", device=dev, blocksize=0, latency=0.2)
    extra = wasapi()
    if extra is not None:
        kw["extra_settings"] = extra
    stream = sd.RawOutputStream(**kw)
    stream.start()
    return stream, data


def record(name, seconds, dst_rate=16000):
    """从名字为 name 的录音设备录 seconds 秒，转成 dst_rate 单声道 int16 字节。"""
    sd = _sd()
    dev, sr = find_dev(name, "input")
    frames = int(seconds * sr)
    kw = dict(samplerate=int(sr), channels=1, dtype="int16", device=dev)
    extra = wasapi()
    if extra is not None:
        kw["extra_settings"] = extra
    data = sd.rec(frames, **kw)
    sd.wait()
    return resample_int16(data[:, 0], int(sr), dst_rate).tobytes()


def rms(pcm):
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if a.size else 0.0
