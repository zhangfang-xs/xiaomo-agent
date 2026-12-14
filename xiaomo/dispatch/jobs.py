# -*- coding: utf-8 -*-
"""交办单：主人交代的事登记成一张单（state/jobs/<编号>.json），后台按智能体一件件办。

submit() 返回给主人的话，口径固定，模型照着说：
- 含「已交给」＝真的登记上了、后台在办；
- 含「没交出去」「还没交出去」＝没交；
- 「已经交给…没有再交一次」＝重复的，没再交。
防重复：同一位手上还没办完的同一件事，6 小时内不再交；10 分钟里交了 6 件就先停（像是程序在循环交办）。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from datetime import datetime

from .. import config
from ..hub import registry as reg

DUP_HOURS = 6
BURST_MINUTES = 10
BURST_MAX = 6
PENDING = ("queued", "running", "waiting")
SPAWN = None          # 测试换成假的：SPAWN(agent_name)，不起真进程


def jobs_dir():
    return config.state_path("jobs")


def work_root():
    p = config.get("dispatch", "work_root") or os.path.join(config.state_dir(), "work")
    return p if os.path.isabs(p) else os.path.join(config.home(), p)


def _path(jid):
    return os.path.join(jobs_dir(), jid + ".json")


def save(job):
    os.makedirs(jobs_dir(), exist_ok=True)
    data = {k: v for k, v in job.items() if not k.startswith("_")}
    tmp = _path(job["id"]) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _path(job["id"]))


def load(jid):
    try:
        with open(_path(jid), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_jobs(hours=None):
    """按交办时间排好的单（带 _t）。hours：只要最近几小时的。"""
    out = []
    try:
        names = os.listdir(jobs_dir())
    except OSError:
        return out
    cut = time.time() - hours * 3600 if hours else 0
    for n in names:
        if not n.endswith(".json"):
            continue
        j = load(n[:-5])
        if not j:
            continue
        j["_t"] = float(j.get("created") or 0)
        if j["_t"] >= cut:
            out.append(j)
    out.sort(key=lambda j: j["_t"])
    return out


def _norm(s):
    return re.sub(r"[\s。.!！，,？?]+", "", (s or "").lower())


def guard(agent, task, now=None):
    """该不该交。可以交返回 None，不该交返回要回主人的话。"""
    now = now or time.time()
    recent = load_jobs(DUP_HOURS)
    want = _norm(task)
    for j in reversed(recent):
        if j.get("agent") == agent and j.get("status") in PENDING and _norm(j.get("task")) == want:
            mins = max(1, int((now - j["_t"]) // 60))
            return "这件 %d 分钟前已经交给 %s 了（编号 %s），还在办，没有再交一次。" % (mins, agent, j["id"])
    burst = [j for j in recent if j["_t"] >= now - BURST_MINUTES * 60]
    if len(burst) >= BURST_MAX:
        return ("这件还没交出去：%d 分钟里已经交了 %d 件，像是在重复交办，先停一下。真要交的话过几分钟再说一次。"
                % (BURST_MINUTES, len(burst)))
    return None


def _new_id(agent):
    base = "J" + config.now().strftime("%Y%m%d_%H%M%S") + "_" + re.sub(r"[^0-9A-Za-z]+", "", agent)[:12].lower()
    jid, i = base, 1
    while os.path.exists(_path(jid)):
        i += 1
        jid = "%s_%d" % (base, i)
    return jid


def _ticket_note(jid):
    # 编号留给模型和查状态用；主人说过不用每次报编号（12-14 真机测试时提的）
    return "（编号 %s：回复%s时不用报，问起再说）" % (jid, config.owner_name())


def submit(to, task, prompt="", callback=False, via=""):
    """交办入口。-> 给主人的话（见文件开头的口径）。"""
    task = (task or "").strip()
    if not task:
        return "还没交出去：要办的事是空的。"
    agent = reg.find_agent(to or "")
    if not agent:
        names = "、".join(reg.list_names()) or "（还没有登记任何智能体）"
        return "还没交出去：没有叫「%s」的已连接智能体。现在连着的有：%s。" % (to or "", names)
    name = agent["name"]
    stop = guard(name, task)
    if stop:
        return stop
    jid = _new_id(name)
    job = {"id": jid, "agent": name, "type": agent.get("type"), "task": task[:2000], "prompt": (prompt or "").strip()[:4000],
           "callback": bool(callback), "via": via or "", "created": time.time(),
           "created_text": config.now().strftime("%Y-%m-%d %H:%M"), "status": "queued",
           "workdir": os.path.join(work_root(), jid), "reply_token": secrets.token_urlsafe(16)}
    try:
        save(job)
    except OSError as e:
        return "没交出去：交办单写不进去（%s）。" % type(e).__name__
    try:
        (SPAWN or spawn)(name)
    except Exception as e:
        return "已交给 %s，但后台没能马上开始（%s），下次有交办时会接着办。%s" % (name, type(e).__name__, _ticket_note(jid))
    return "已交给 %s。它在后台办，办完会在微信里发结果%s。%s" % (
        name, "，再打电话告诉%s" % config.owner_name() if callback else "", _ticket_note(jid))


# 后台进程：没有窗口（CREATE_NO_WINDOW）＋自己一个进程组。不能加 DETACHED_PROCESS：它会让 NO_WINDOW 失效，
# venv 的 python.exe 只是个启动器，真正的 Python 没有控制台可继承，就会自己弹出一个空的终端窗口（真机测试时出现过）
BACKGROUND = 0x08000000 | 0x00000200
# 派活的进程再降一档优先级（它起的 claude.exe 之类会跟着降）：在 CPU 弱的电脑上，后台办事别把电话的声音挤卡（真机测试）
BELOW_NORMAL = 0x00004000


def spawn(agent_name):
    """后台起一个办事进程（不挂在当前进程下）。"""
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    os.makedirs(config.state_dir(), exist_ok=True)
    with open(config.state_path("dispatch.log"), "a", encoding="utf-8") as lf:
        subprocess.Popen([sys.executable, "-m", "xiaomo.dispatch.runner", "--drain", agent_name], cwd=root,
                         stdout=lf, stderr=subprocess.STDOUT, env=dict(os.environ),
                         creationflags=(BACKGROUND | BELOW_NORMAL) if os.name == "nt" else 0)


DESC = {"queued": "在排队，轮到就办", "running": "正在办", "waiting": "已交过去，等它回结果"}


def status_text(limit=3):
    jobs = load_jobs(72)
    if not jobs:
        return "最近三天没有交办过事。"
    out = []
    for j in jobs[-limit:][::-1]:
        st = j.get("status")
        if st == "done":
            desc = "已办完，结果发到微信了" if j.get("sent") else "已办完（微信没发出去，结果在 %s）" % j.get("workdir")
        elif st == "failed":
            desc = "没办成：%s" % (j.get("note") or "原因不明")
        else:
            desc = DESC.get(st, st or "状态不明")
        out.append("%s 交给 %s 的「%s」：%s" % (datetime.fromtimestamp(j["_t"], config.tz()).strftime("%m-%d %H:%M"),
                                         j.get("agent"), (j.get("task") or "")[:30], desc))
    return "；".join(out)


def agents_text():
    rows = reg.list_agents()
    if not rows:
        return "现在没有登记任何智能体，派不了活。"
    return "；".join("%s（%s%s）" % (a["name"], {"cli": "本机命令行", "http": "接口"}.get(a["type"], a["type"]),
                                   ("，" + a["note"]) if a.get("note") else "") for a in rows)
