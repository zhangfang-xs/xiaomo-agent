# -*- coding: utf-8 -*-
"""合成和识别（阿里云百炼）。不打印密钥。

- synth(text)：用实时模型按配置的音色朗读，返回 24 kHz 单声道 int16 PCM。
- asr(pcm16k)：把 16 kHz 单声道 PCM 包成 WAV，交给语音识别模型，返回文字。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import urllib.request
import wave

from .. import config

PCM_RATE = 24000
MAX_VOICE_SEC = 55          # 微信语音条最长 60 秒，留点余量


def voice_name():
    return config.get("voice", "voice") or "longanlingxin"


def _key():
    k = config.secret("DASHSCOPE_API_KEY")
    if not k:
        raise RuntimeError("没有配置 DASHSCOPE_API_KEY（写在 .env 里）")
    return k


_CJK_LATIN = re.compile(r"([\u3400-\u9fff])([A-Za-z])|([A-Za-z])([\u3400-\u9fff])")


def speakable(text):
    """中文和英文词之间加空格再念。真机测试：「交给Claude」念成「克劳斯」（合成后再识别 3/3），
    「交给 Claude」念对（3/3）。"""
    return _CJK_LATIN.sub(lambda m: (m.group(1) or m.group(3)) + " " + (m.group(2) or m.group(4)), text or "")


def synth(text, voice=None):
    """-> 24 kHz 单声道 int16 PCM（超过 MAX_VOICE_SEC 截断）。"""
    text = speakable((text or "").strip())
    if not text:
        raise RuntimeError("没有要说的字")
    headers = {"Authorization": "Bearer " + _key()}     # 没密钥先报错，不连网
    import websockets
    url = config.get("voice", "realtime_url") or "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
    model = config.get("voice", "realtime_model") or "qwen3.8-omni-flash-realtime"

    async def run():
        pcm = bytearray()
        try:
            ctx = websockets.connect("%s?model=%s" % (url, model), additional_headers=headers, max_size=None)
        except TypeError:
            ctx = websockets.connect("%s?model=%s" % (url, model), extra_headers=headers, max_size=None)
        async with ctx as ws:
            await ws.send(json.dumps({"type": "session.update", "session": {
                "modalities": ["text", "audio"], "voice": voice or voice_name(), "output_audio_format": "pcm24",
                "turn_detection": None,
                "instructions": "你是朗读员。用户发来的文字，你一字不改、不加任何开场白或评论地用自然口语语气朗读出来。"}}))
            await ws.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": "请原样朗读：\n" + text}]}}))
            await ws.send(json.dumps({"type": "response.create"}))
            async for m in ws:
                e = json.loads(m)
                if e.get("type") == "response.audio.delta":
                    pcm.extend(base64.b64decode(e["delta"]))
                elif e.get("type") == "error":
                    raise RuntimeError("合成出错")
                elif e.get("type") == "response.done":
                    break
        return bytes(pcm)

    pcm = asyncio.run(run())
    if not pcm:
        raise RuntimeError("没拿到音频")
    return pcm[: MAX_VOICE_SEC * PCM_RATE * 2]


def pcm_to_wav(pcm, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def parse_asr(payload):
    out = (payload or {}).get("output") or payload or {}
    choices = out.get("choices") if isinstance(out, dict) else None
    if choices:
        content = ((choices[0] or {}).get("message") or {}).get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = [c if isinstance(c, str) else (c.get("text") or c.get("transcript") or "") for c in content]
            if "".join(parts).strip():
                return "".join(parts).strip()
    for k in ("text", "transcript", "result"):
        v = out.get(k) if isinstance(out, dict) else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


POST = None   # 测试换成假的：POST(url, body) -> payload


def asr(pcm16k):
    """16 kHz 单声道 PCM -> 文字。识别不出来抛 RuntimeError。"""
    if not pcm16k:
        raise RuntimeError("没有录到声音")
    body = {"model": config.get("voice", "asr_model") or "qwen3-asr-flash",
            "input": {"messages": [{"role": "user", "content": [
                {"audio": "data:audio/wav;base64," + base64.b64encode(pcm_to_wav(pcm16k)).decode("ascii")}]}]},
            "parameters": {"asr_options": {"enable_itn": True, "language": "zh"}}}
    url = config.get("voice", "asr_url") or \
        "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    if POST:
        payload = POST(url, body)
    else:
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": "Bearer " + _key(), "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    text = parse_asr(payload)
    if not text:
        raise RuntimeError("识别接口没有返回文字")
    return text
