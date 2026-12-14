# -*- coding: utf-8 -*-
"""切声卡：调 scripts/audio_mode.ps1，设备名从 config.toml 的 [audio] 取。

通话、按住发语音条时要把系统默认（和微信进程）的声卡切到 Voicemeeter；用完一定切回。
切回优先用配置里的 normal_render／normal_capture；没配就恢复切之前记下的那两个（state/audio_before.json）。
"""
from __future__ import annotations

import os
import subprocess

from .. import config

DEFAULTS = {
    "call_render": "Voicemeeter Input",      # 通话时微信的声音放到这里，助理从 Voicemeeter 的 B1 听
    "call_capture": "Voicemeeter Out B2",    # 通话时微信从这里收音（助理的声音）
    "assistant_out": "Voicemeeter AUX Input",  # 助理说话（合成的声音）往这里写，Voicemeeter 送到 B2
    "assistant_in": "Voicemeeter Out B1",    # 助理从这里听微信里的声音
    "normal_render": "",
    "normal_capture": "",
}


def name(key):
    return config.get("audio", key) or DEFAULTS[key]


RUN = None   # 测试换成假的：RUN(args) -> (returncode, stdout)
# 脚本跟代码放在一起（仓库的 scripts\），不在运行目录（XIAOMO_HOME 可以是别处）
SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                      "scripts", "audio_mode.ps1")


def _decode(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("gbk", "replace")


def _run(args):
    if RUN:
        return RUN(args)
    r = subprocess.run(args, capture_output=True, timeout=60, creationflags=0x08000000 if os.name == "nt" else 0)
    return r.returncode, _decode(r.stdout or b"") + _decode(r.stderr or b"")


def switch(mode, app_only=False):
    """mode：call／normal。-> (成功没有, 输出)。"""
    ps = SCRIPT
    if not RUN and not os.path.isfile(ps):
        return False, "找不到切声卡脚本：scripts\\audio_mode.ps1"
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps, "-Mode", mode,
            "-CallRender", name("call_render"), "-CallCapture", name("call_capture"),
            "-StateFile", config.state_path("audio_before.json")]
    if name("normal_render"):
        args += ["-NormalRender", name("normal_render")]
    if name("normal_capture"):
        args += ["-NormalCapture", name("normal_capture")]
    if app_only:
        args.append("-AppOnly")
    rc, out = _run(args)
    return rc == 0, out
