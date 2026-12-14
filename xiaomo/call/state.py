# -*- coding: utf-8 -*-
"""通话相关的标记文件，几个进程之间靠它们说话（都在 state 目录）：

- in_call.flag       通话窗在（响铃或已接通）：别的程序别动微信、别切声卡
- call_start.flag    已接通：实时语音会话开始说话
- call_end.flag      已结束：实时语音会话收尾、记会话
- call_status.json   通话监视看到的最新状态（拨号程序据此判断接没接）
- call.lock          正在拨号或等对方接：别再拨一个
- outbound_call.md   主动打过去时要讲的内容
- alive_<角色>.txt   心跳：通话监视、实时语音会话每几秒写一次
"""
from __future__ import annotations

import json
import os
import time

from .. import config


def path(name):
    return config.state_path(name)


def _write(name, text):
    p = path(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)


def set_in_call(on):
    try:
        if on:
            _write("in_call.flag", config.now().strftime("%Y-%m-%d %H:%M:%S") + " 通话中\n")
        elif os.path.exists(path("in_call.flag")):
            os.remove(path("in_call.flag"))
    except OSError:
        pass


def in_call():
    return os.path.exists(path("in_call.flag"))


def put_flag(name, data):
    _write(name, json.dumps(data, ensure_ascii=False))


def pop_flag(name):
    """有这个标记就读出来并删掉。-> dict 或 None。"""
    p = path(name)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        raw = ""
    try:
        os.remove(p)
    except OSError:
        pass
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}


def set_status(st, **extra):
    put_flag("call_status.json", dict(extra, state=st, t=time.time()))


def raise_priority():
    """电话两个程序提高优先级：CPU 忙（比如后台在派活）时声音也别卡（真机测试：CPU 100% 时主人说声音卡）。"""
    try:
        import psutil
        psutil.Process().nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS if os.name == "nt" else -5)
    except Exception:
        pass


def call_window(max_age=10):
    """通话监视最近 max_age 秒里看到通话窗口（响铃、接通……）就返回那个状态，没有返回 None。
    in_call.flag 要接通才写；响铃那几秒文字监视、枢纽也不能去抢微信（真机测试：响铃时文字监视去开会话）。"""
    s = status()
    try:
        if s.get("state") and time.time() - float(s.get("t") or 0) < max_age:
            return s["state"]
    except (TypeError, ValueError):
        pass
    return None


def status():
    try:
        with open(path("call_status.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def beat(role):
    try:
        _write("alive_%s.txt" % role, "%f\n" % time.time())
    except OSError:
        pass


def alive(role, secs=30):
    try:
        return time.time() - os.path.getmtime(path("alive_%s.txt" % role)) < secs
    except OSError:
        return False


def lock_held(max_age=55 * 60):
    p = path("call.lock")
    return os.path.exists(p) and time.time() - os.path.getmtime(p) < max_age


def take_lock():
    """拿拨号锁：已有人拿着（且没过期）返回 False。"""
    if lock_held():
        return False
    _write("call.lock", "%f\n" % time.time())
    return True


def drop_lock():
    try:
        os.remove(path("call.lock"))
    except OSError:
        pass


def outbound_script(max_age=900):
    """还新鲜的外呼内容；没有返回空字符串。"""
    p = path("outbound_call.md")
    try:
        if time.time() - os.path.getmtime(p) > max_age:
            return ""
        with open(p, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def write_outbound(text):
    _write("outbound_call.md", text.strip() + "\n")


def retire_outbound():
    p = path("outbound_call.md")
    if os.path.exists(p):
        try:
            os.replace(p, p + ".used")
        except OSError:
            pass
