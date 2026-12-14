# -*- coding: utf-8 -*-
"""给主人打微信语音电话，让助理把一段内容讲给主人听，等电话结束后报告结果。

    python -m xiaomo.call.outbound --text "下午三点的会改到四点" [--topic 会议改时间] [--msg 先发的一句文字]
    python -m xiaomo.call.outbound --file 稿子.md --retries 1

做法：正在通话／正在拨号就不拨 → 确认通话监视和实时语音会话在跑（看心跳）→ 写 state/outbound_call.md →
打开主人会话（可先发一句文字）→ 切声卡、点语音通话 → 看通话监视写的状态等接通和结束 →
以聊天页上微信自己记的通话记录为准（曾把拒接读成接通）→ 报告。

最后一行固定是 `RESULT: connected|no_answer|failed`。退出码：0 接通，2 没接，3 拨不出去或程序没在跑，4 参数错。
结果也记进 state/call_results.jsonl。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .. import config
from . import state as S

RING_TIMEOUT = 100        # 拨出后这么久没接通 → 没接
MAX_CALL = 45 * 60
RECORD_WAIT = 8
RETRY_GAP = 60


def log(*a):
    print(config.now().strftime("%H:%M:%S"), "[打电话]", *a, flush=True)


# ---- 可以换成假的（测试用）----
def chat_items():
    """主人会话现在看得到的消息；读不到返回 None。只读，不抢前台。"""
    try:
        from ..wechat import ui
        h = ui.find_wx()
        w = ui.auto.ControlFromHandle(h)
        if ui.title(w) != ui.target():
            return None
        return ui.msg_tail(w, 30)
    except (Exception, SystemExit):
        return None


def dial(msg=""):
    """打开主人会话、（先发一句文字）、切声卡、拨语音通话。-> 拨出去没有。"""
    from ..wechat import ui
    return ui.main((["--msg", msg] if msg else [])) == 0


def new_items(pre, post):
    if not post:
        return []
    if not pre:
        return post[-2:]
    for k in range(min(len(pre), 8), 0, -1):
        tail = pre[-k:]
        for i in range(len(post) - k, -1, -1):
            if post[i:i + k] == tail:
                return post[i + k:]
    return post[-2:]


def settle_record(pre, sleep=time.sleep):
    from ..wechat import voip
    t0 = time.time()
    while True:
        post = chat_items()
        if post is None:
            return None
        rec = voip.last_record(new_items(pre, post))
        if rec or time.time() - t0 > RECORD_WAIT:
            return rec
        sleep(0.5)


def wait_call(t_dial, sleep=time.sleep, ring_timeout=RING_TIMEOUT, max_call=MAX_CALL):
    """看通话监视的状态。-> (接通没有, 接通秒数)。"""
    seen = connected_at = None
    while True:
        sleep(1)
        st = S.status()
        now = time.time()
        if st.get("t", 0) >= t_dial - 1:
            if st.get("state") in ("ringing", "connected"):
                seen = seen or now
            if st.get("connected_at") and st["connected_at"] >= t_dial - 1:
                connected_at = connected_at or st["connected_at"]
            if connected_at and st.get("ended_at", 0) >= connected_at:
                return True, int(st["ended_at"] - connected_at)
            if not connected_at and seen and st.get("state") is None:
                return False, 0                     # 响过铃，窗口没了
        if not connected_at and now - t_dial > ring_timeout:
            return False, 0
        if connected_at and now - connected_at > max_call:
            return True, int(now - connected_at)


def one_call(body, msg="", sleep=time.sleep):
    """拨一次。-> (connected/no_answer/failed, 接通秒数, 通话记录或 None)。"""
    S.write_outbound(body)
    pre = chat_items()
    t_dial = time.time()
    if not dial(msg):
        return "failed", 0, None
    ok, secs = wait_call(t_dial, sleep=sleep)
    if not ok:
        sleep(3)
    rec = settle_record(pre, sleep=sleep)
    if rec:
        log("微信通话记录：", rec[2])
    if ok and rec and rec[0] != "connected" and secs < 20:
        log("通话监视读成了接通，但微信记的是「%s」，按没接通算" % rec[2])
        from .. import memory
        memory.append("system", "刚才那通电话其实没接通（微信记录：%s），%s没听到。" % (rec[2], config.owner_name()), "system")
        return "no_answer", 0, rec
    return ("connected" if ok else "no_answer"), secs, rec


def last_call_lines(since):
    try:
        with open(S.path("last_call.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    return d.get("lines") or [] if d.get("t_end", 0) >= since else []


def record_result(res):
    try:
        with open(S.path("call_results.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(res, at=config.now().strftime("%Y-%m-%d %H:%M:%S")), ensure_ascii=False) + "\n")
    except OSError:
        pass


def call_owner(text, topic="", msg="", retries=0, src="", sleep=time.sleep, wait_busy=30 * 60):
    """-> {"result": connected/no_answer/failed, "seconds", "heard", "reason"}。"""
    body = (("来意：%s\n\n" % topic) if topic else "") + (text or "").strip()
    if not body.strip():
        return {"result": "failed", "reason": "没有要讲的内容"}
    t_wait = time.time()
    while S.in_call() or S.lock_held():
        if time.time() - t_wait > wait_busy:
            return {"result": "failed", "reason": "一直有通话或别的拨号在进行"}
        sleep(5)
    for role, zh in (("call_watcher", "通话监视"), ("realtime", "实时语音会话")):
        if not S.alive(role):
            return {"result": "failed", "reason": "%s没在运行（python -m xiaomo.call.%s）"
                    % (zh, "watcher" if role == "call_watcher" else "realtime")}
    if not S.take_lock():
        return {"result": "failed", "reason": "正在拨别的电话"}
    t0 = time.time()
    try:
        result, secs, rec = "failed", 0, None
        for attempt in range(retries + 1):
            if attempt:
                log("没接通，%d 秒后重拨" % RETRY_GAP)
                sleep(RETRY_GAP)
            result, secs, rec = one_call(body, msg if attempt == 0 else "", sleep=sleep)
            log("第 %d 次：%s" % (attempt + 1, result))
            if result != "no_answer":
                break
        res = {"result": result, "seconds": secs, "record": rec[2] if rec else "", "topic": topic, "src": src,
               "heard": [x for x in last_call_lines(t0) if x.startswith(config.owner_name() + "：")]}
        if result == "failed":
            res["reason"] = "拨不出去（找不到微信、打不开会话或没找到语音通话按钮）"
        record_result(res)
        return res
    finally:
        S.retire_outbound()
        S.drop_lock()


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(prog="python -m xiaomo.call.outbound")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--file")
    ap.add_argument("--topic", default="")
    ap.add_argument("--msg", default="", help="拨号前先在主人会话发的一句文字")
    ap.add_argument("--retries", type=int, default=0)
    ap.add_argument("--src", default="", help="谁要打的（记进结果）")
    a = ap.parse_args(argv)
    text = a.text
    if a.file:
        if not os.path.isfile(a.file):
            print("找不到文件"); print("RESULT: failed"); return 4
        with open(a.file, encoding="utf-8") as f:
            text = f.read()
    res = call_owner(text, a.topic, a.msg, a.retries, a.src)
    if res.get("reason"):
        log(res["reason"])
    for line in res.get("heard") or []:
        log(line)
    print("RESULT: " + res["result"])
    return {"connected": 0, "no_answer": 2}.get(res["result"], 3)


def ready_reason():
    """打电话需要的两个程序在不在跑。在跑返回 None。"""
    if not S.alive("call_watcher"):
        return "通话监视没在运行"
    if not S.alive("realtime"):
        return "实时语音会话没在运行"
    if S.in_call():
        return "正在通话中"
    if S.lock_held():
        return "正在拨别的电话"
    return None


def tool_call_owner(text="", topic=""):
    """文字助理的工具：主人要你打电话过去时才用。"""
    why = ready_reason()
    if why:
        return "没打：%s。" % why
    spawn(text or topic or "%s刚才让你打电话过来，问问有什么事。" % config.owner_name(), topic, src="文字助理")
    return "已开始拨号（结果要等电话打完才知道，不要说已经打通了）。"


def spawn(text, topic="", msg="", src=""):
    """后台起一个打电话进程（通讯枢纽、文字助理用），不等结果。"""
    import subprocess
    from ..dispatch.jobs import BACKGROUND
    args = [sys.executable, "-m", "xiaomo.call.outbound", "--text", text]
    if topic:
        args += ["--topic", topic]
    if msg:
        args += ["--msg", msg]
    if src:
        args += ["--src", src]
    log_path = S.path("outbound.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(log_path, "a", encoding="utf-8") as lf:
        subprocess.Popen(args, cwd=root, stdout=lf, stderr=subprocess.STDOUT, env=dict(os.environ),
                         creationflags=BACKGROUND if os.name == "nt" else 0)   # 不弹窗口，见 dispatch.jobs.BACKGROUND
    return True


if __name__ == "__main__":
    raise SystemExit(main())
