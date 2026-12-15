# -*- coding: utf-8 -*-
"""设置页上的「启动／停止」：跟 scripts\\start.ps1 同一套规矩——按命令行认程序（python ... -m xiaomo.<模块>），
每个只跑一份，日志在 <state>\\logs\\，停了电话程序把声卡切回平时的。"""
from __future__ import annotations

import os
import subprocess
import sys

from .. import config

PARTS = {
    "hub": ["xiaomo.hub.server"],
    "text": ["xiaomo.assistant.watcher"],
    "call": ["xiaomo.call.watcher", "xiaomo.call.realtime"],
}
LABELS = {
    "xiaomo.hub.server": "通讯枢纽（这个设置页也靠它）",
    "xiaomo.assistant.watcher": "文字助理（读微信、回消息、语音条）",
    "xiaomo.call.watcher": "通话监视（接你打来的电话）",
    "xiaomo.call.realtime": "实时语音（电话里听和说）",
}
LOG_NAMES = ["hub.server", "assistant.watcher", "call.watcher", "call.realtime"]
NO_WINDOW, NEW_GROUP = 0x08000000, 0x00000200


def _module_of(cmdline):
    parts = cmdline or []
    for i, a in enumerate(parts[:-1]):
        if a == "-m" and parts[i + 1].startswith("xiaomo."):
            return parts[i + 1]
    return None


def _norm(path):
    return os.path.normcase(os.path.abspath(path or ""))


def same_home(proc, home=None):
    """这个进程是不是这一份小茉的：工作文件夹是主目录，或者环境变量 XIAOMO_HOME 指着主目录。
    同一台电脑装了两份时（真机测试就这样），只认自己的——不然状态看错，「停止」还会停掉别人那份。"""
    import psutil
    home = _norm(home or config.home())
    try:
        if _norm(proc.cwd()) == home:
            return True
    except (psutil.Error, OSError):
        pass
    try:
        env_home = (proc.environ() or {}).get("XIAOMO_HOME")
        return bool(env_home) and _norm(env_home) == home
    except (psutil.Error, OSError):
        return False


def running():
    """-> {模块: [pid, ...]}。只认这一份小茉的真 python 进程（外面那层 cmd 不算）。"""
    import psutil
    out = {}
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if not (p.info["name"] or "").lower().startswith("python"):
                continue
            m = _module_of(p.info["cmdline"])
        except (psutil.Error, TypeError):
            continue
        if m in LABELS and same_home(p):
            out.setdefault(m, []).append(p.info["pid"])
    return out


def status():
    run = running()
    return [{"module": m, "part": part, "label": LABELS[m], "running": bool(run.get(m))}
            for part, mods in PARTS.items() for m in mods]


def python_exe():
    """后台程序用的 python.exe（设置页可能是 pythonw 起的，后台程序也不需要窗口）。"""
    exe = sys.executable or "python"
    d, base = os.path.split(exe)
    if base.lower() == "pythonw.exe" and os.path.exists(os.path.join(d, "python.exe")):
        return os.path.join(d, "python.exe")
    return exe


def start(parts, spawn=None):
    """起这几样里没在跑的。-> 说明列表"""
    spawn = spawn or _spawn
    run, msgs = running(), []
    logs = config.state_path("logs")
    os.makedirs(logs, exist_ok=True)
    for part in parts:
        for m in PARTS.get(part, []):
            if run.get(m):
                msgs.append("已在跑：%s" % LABELS[m])
                continue
            short = m[len("xiaomo."):]
            spawn(m, os.path.join(logs, short + ".log"), os.path.join(logs, short + ".err.log"))
            msgs.append("已启动：%s" % LABELS[m])
    return msgs


def _spawn(module, out, err):
    # 经 cmd 重定向日志（跟 start.ps1 一样）；不开窗口；设置页关了它们照样跑
    line = 'cmd /d /s /c ""%s" -m %s >> "%s" 2>> "%s""' % (python_exe(), module, out, err)
    subprocess.Popen(line, cwd=config.home(), creationflags=NO_WINDOW | NEW_GROUP if os.name == "nt" else 0,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def stop(parts):
    """停这几样。停了电话程序就把声卡切回平时的。-> 说明列表"""
    import psutil
    run, msgs = running(), []
    for part in parts:
        for m in PARTS.get(part, []):
            pids = run.get(m) or []
            for pid in pids:
                try:
                    psutil.Process(pid).kill()
                except psutil.Error:
                    pass
            msgs.append(("已停止：%s" if pids else "本来就没在跑：%s") % LABELS[m])
    if "call" in parts:
        try:
            from ..audio import mode
            ok, _out = mode.switch("normal")
            msgs.append("声卡已切回平时的" if ok else "声卡没切回去，请运行 scripts\\audio_mode.ps1 -Mode normal")
        except Exception as e:
            msgs.append("声卡没切回去（%s）" % type(e).__name__)
    return msgs


def tail(name, n=60):
    """日志最后 n 行（只许看 LOG_NAMES 里的）。"""
    if name not in LOG_NAMES:
        return None
    p = config.state_path("logs", name + ".log")
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 64 * 1024))
            data = f.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-max(1, min(int(n), 300)):])
