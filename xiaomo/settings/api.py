# -*- coding: utf-8 -*-
"""设置页用的接口（由通讯枢纽转过来，令牌和 Host 枢纽已经查过）。都返回 (HTTP 状态码, dict 或 bytes)。

GET  /v1/settings                 当前设置、可选模型和音色、密钥填了没有、各程序在不在跑
POST /v1/settings  {"changes": {"owner.name": "老板", ...}}
POST /v1/settings/key  {"key": "..."}        写进 .env，不回传
POST /v1/settings/preview  {"voice": "Tina", "text": "..."}   -> WAV 试听
GET  /v1/programs                 各程序在不在跑
POST /v1/programs  {"action": "start"|"stop", "parts": ["text", "call"]} ；{"action": "quit"} 全停（包括枢纽）
GET  /v1/logs?name=assistant.watcher&n=60
"""
from __future__ import annotations

import json
import os
import threading
import time

from .. import config
from . import programs, store

PREVIEW_LOCK = threading.Lock()
PREVIEW_MAX = 60
SAMPLE = "你好，我是{me}。有事在微信里跟我说就行，我会尽快办好。"


def chat_status():
    """文字助理最近一次找没找到主人的会话（state/chat_status.json）；没有记录返回 None。"""
    try:
        with open(config.state_path("chat_status.json"), encoding="utf-8") as f:
            j = json.load(f)
        return {"ok": bool(j.get("ok")), "title": str(j.get("title") or ""), "at": float(j.get("at") or 0)}
    except (OSError, ValueError, TypeError):
        return None


def _overview():
    return {"ok": True, "values": store.values(), "fields": {"%s.%s" % k: v[2] for k, v in store.FIELDS.items()},
            "models": store.MODELS, "reply_modes": store.REPLY_MODES, "voices": store.voices(),
            "key": store.key_status(), "programs": programs.status(),
            "config_exists": os.path.exists(config.config_path()), "sample": SAMPLE.format(me=config.assistant_name()),
            "chat": chat_status()}


def get(path, query):
    if path == "/v1/settings":
        return 200, _overview()
    if path == "/v1/programs":
        return 200, {"ok": True, "programs": programs.status(), "chat": chat_status()}
    if path == "/v1/logs":
        name = (query.get("name") or [""])[0]
        try:
            n = int((query.get("n") or ["60"])[0])
        except ValueError:
            n = 60
        text = programs.tail(name, n)
        if text is None:
            return 400, {"ok": False, "error": "只能看：" + "、".join(programs.LOG_NAMES)}
        return 200, {"ok": True, "name": name, "text": text}
    return 404, {"ok": False, "error": "没有这个接口"}


def post(path, body):
    if path == "/v1/settings":
        changes = body.get("changes")
        if not isinstance(changes, dict) or not changes:
            return 400, {"ok": False, "error": "需要 changes"}
        values, errors = store.update(changes)
        if errors:
            return 400, {"ok": False, "errors": errors, "values": values}
        return 200, {"ok": True, "values": values, "message": "已保存，下一条消息就按新设置来"}
    if path == "/v1/settings/key":
        err = store.set_key(body.get("key"))
        if err:
            return 400, {"ok": False, "error": err}
        return 200, {"ok": True, "key": store.key_status(), "message": "密钥已保存到 .env"}
    if path == "/v1/settings/preview":
        return preview(body)
    if path == "/v1/programs":
        action = body.get("action")
        parts = [p for p in (body.get("parts") or []) if p in ("text", "call")]
        if action == "start":
            if not store.key_status():
                return 400, {"ok": False, "error": "先填百炼 API Key 再启动"}
            return 200, {"ok": True, "messages": programs.start(parts or ["text", "call"]), "programs": programs.status()}
        if action == "stop":
            return 200, {"ok": True, "messages": programs.stop(parts or ["text", "call"]), "programs": programs.status()}
        if action == "quit":
            return 200, {"ok": True, "messages": ["小茉全部停止；设置页也会关掉，要用时再双击桌面上的「小茉」"]}
        return 400, {"ok": False, "error": "action 只能是 start、stop、quit"}
    return 404, {"ok": False, "error": "没有这个接口"}


def preview(body):
    voice = (body.get("voice") or "").strip()
    _v, err = store.check("voice.voice", voice)
    if err:
        return 400, {"ok": False, "error": err}
    text = (body.get("text") or "").strip() or SAMPLE.format(me=config.assistant_name())
    text = text[:PREVIEW_MAX]
    if not store.key_status():
        return 400, {"ok": False, "error": "先填百炼 API Key 才能试听"}
    if not PREVIEW_LOCK.acquire(timeout=1):
        return 409, {"ok": False, "error": "上一段还在合成，稍等一下"}
    try:
        from ..voice import speech
        pcm = speech.synth(text, voice=voice)
        return 200, speech.pcm_to_wav(pcm, rate=speech.PCM_RATE)
    except Exception as e:
        return 502, {"ok": False, "error": "试听没合成出来（%s）：音色名对吗？密钥能用吗？" % type(e).__name__}
    finally:
        PREVIEW_LOCK.release()


def quit_soon(delay=0.8):
    """回完话再全停：先停文字和电话程序（声卡切回），最后枢纽自己退出。"""
    def run():
        time.sleep(delay)
        try:
            programs.stop(["text", "call"])
        finally:
            os._exit(0)
    threading.Thread(target=run, daemon=True).start()
