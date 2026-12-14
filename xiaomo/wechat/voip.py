# -*- coding: utf-8 -*-
"""微信语音通话窗口：认状态（响铃／已接通／视频）、接听、挂断、读聊天页上的通话记录。

只管助理专用号那个微信进程的通话窗；多开时你自己微信的通话不碰。
判断接通以「挂断」按钮或通话计时为准，拨号时的「取消」不算接通。
纯判断部分（classify、parse_record）不碰界面，方便测试。
"""
from __future__ import annotations

import re
import time

from . import ui
from . import ui_names as N

TIMER_RE = re.compile(r"\d+:\d{2}")
_PATH_RE = re.compile(r"[A-Za-z]:\\")
_NOT_CALL_CLASSES = ("ConsoleWindowClass", "CabinetWClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow")


# ---- 纯判断 ----
def is_call_window(cls, title, uia_class=""):
    """这个顶层窗口像不像通话窗。控制台、资源管理器、标题是文件路径的一律不算（曾把路径里带「语音通话」的控制台当成通话窗）。"""
    c, t = cls or "", title or ""
    if c in _NOT_CALL_CLASSES or _PATH_RE.search(t):
        return False
    if N.VOIP_CLASS_MARK in c.upper() or N.VOIP_CLASS_MARK in t.upper() or any(m in t for m in N.VOIP_TITLE_MARKS):
        return True
    return c.startswith("Qt") and t in ("WeChat", "Weixin") and N.VOIP_CLASS_MARK in (uia_class or "").upper()


def classify(windows, names):
    """windows：[(类名, 标题)]；names：通话窗里所有控件的名字。-> None / ringing / connected / video。"""
    if not windows:
        return None
    text = " ".join(t + " " + c for c, t in windows)
    for m in N.CALL_WINDOW_MARKS:
        text = text.replace(m, "")             # 4.x 通话窗统一叫「微信音视频通话」，不能据此判视频
    if N.FILE_HELPER_NAME in text:
        return None
    if N.CALL_VIDEO_WORD in text and N.CALL_VOICE_WORD not in text:
        return "video"
    clean = [(n or "").strip() for n in names]
    if any(n in N.CALL_HANGUP_NAMES for n in clean) or any(TIMER_RE.search(n) for n in clean):
        return "connected"
    if any(n in N.CALL_CANCEL_NAMES for n in clean):
        return "ringing"
    return "ringing"                           # 有通话窗、还没接通


def caller_of(names, expected):
    """来电窗里有没有恰好等于主人会话名的字。"""
    return expected if expected in [(n or "").strip() for n in names] else ""


def is_video_call(names):
    return any(N.CALL_VIDEO_WORD in (n or "") and not any(m in (n or "") for m in N.CALL_WINDOW_MARKS) for n in names)


def parse_record(name):
    """一条聊天记录是不是通话记录。-> (connected/declined/no_answer/busy/cancelled/other, 秒数, 原文) 或 None。"""
    n = (name or "").replace("\n", "").strip()
    if not n.startswith(N.CALL_RECORD_PREFIX):
        return None
    m = re.search(N.CALL_RECORD_DURATION + r"\s*(\d+):(\d{2})(?::(\d{2}))?", n)
    if m:
        a, b, c = m.group(1), m.group(2), m.group(3)
        return "connected", (int(a) * 3600 + int(b) * 60 + int(c)) if c else int(a) * 60 + int(b), n
    for key, kind in N.CALL_RECORD_KINDS:
        if key in n:
            return kind, 0, n
    return "other", 0, n


def last_record(items):
    """新消息里最后一条通话记录。"""
    for _cls, name in reversed(items or []):
        r = parse_record(name)
        if r:
            return r
    return None


# ---- 读界面 ----
def _assistant_pids():
    """助理专用号的微信进程。认不出来时：只开着一个微信就用它，开着几个就谁都不管（宁可不接也不接错）。"""
    try:
        return {ui._pid_of(ui.find_wx())}
    except (SystemExit, Exception):
        pids = {ui._pid_of(h) for h in ui.wx_windows()}
        return pids if len(pids) == 1 else set()


def _uia_class(h):
    try:
        return ui.auto.ControlFromHandle(h).ClassName or ""
    except Exception:
        return ""


def list_windows():
    """助理那个微信进程的通话窗。-> [{"hwnd", "class", "title"}]"""
    pids = _assistant_pids()
    out = []
    for h in ui.top_windows(lambda x: ui.u.IsWindowVisible(x)):
        if pids and ui._pid_of(h) not in pids:
            continue
        cls, title = ui.tc(h)
        uc = _uia_class(h) if (cls or "").startswith("Qt") and title in ("WeChat", "Weixin") else ""
        if is_call_window(cls, title, uc):
            out.append({"hwnd": h, "class": uc or cls, "title": title})
    return out


def _names(ctl, depth=0, out=None):
    out = [] if out is None else out
    if depth > 12:
        return out
    try:
        out.append((ctl.ControlTypeName, (ctl.Name or "").strip(), ctl))
        for ch in ctl.GetChildren():
            _names(ch, depth + 1, out)
    except Exception:
        pass
    return out


def state():
    """-> (None/ringing/connected/video, 窗口列表)。"""
    wins = list_windows()
    if not wins:
        return None, []
    names = []
    for w in wins:
        try:
            names += [n for _t, n, _c in _names(ui.auto.ControlFromHandle(w["hwnd"]))]
        except Exception:
            pass
    return classify([(w["class"], w["title"]) for w in wins], names), wins


def incoming():
    """有来电时 -> {"hwnd", "caller", "accept", "video", "names"}；没有 -> None。"""
    for w in list_windows():
        try:
            items = _names(ui.auto.ControlFromHandle(w["hwnd"]))
        except Exception:
            continue
        accept = next((c for t, n, c in items if t == "ButtonControl" and n in N.CALL_ACCEPT_NAMES), None)
        if accept is None:
            continue
        texts = [n for _t, n, _c in items if n]
        return {"hwnd": w["hwnd"], "caller": caller_of(texts, ui.target()), "accept": accept,
                "video": is_video_call(texts), "names": texts}
    return None


def answer(inc):
    try:
        return bool(ui.click_ctrl(inc["accept"], inc["hwnd"]))
    except Exception:
        return False


def hang_up():
    """点红色「挂断」。-> 结果文字。没有已接通的通话窗就当已挂断。"""
    st, wins = state()
    if st != "connected" or not wins:
        return "已挂断（通话窗口已经不在）" if st is None else "没找到已接通的通话窗口"
    # 先用 UIA 的 Invoke（不动鼠标、窗口被挡住也行），不行再把通话窗拉到最前面点。
    # 真机测试：Claude 桌面版之类的窗口抢了前台，直接点鼠标点到了别的窗口上，连着三次没挂掉。
    for attempt in ("invoke", "click", "click"):
        found = False
        try:
            for w in wins:
                ctl = ui.auto.ControlFromHandle(w["hwnd"])
                for name in N.CALL_HANGUP_NAMES:
                    b = ctl.ButtonControl(searchDepth=8, Name=name)
                    if not b.Exists(0, 0):
                        continue
                    found = True
                    if attempt == "invoke":
                        try:
                            b.GetInvokePattern().Invoke()
                        except Exception:
                            pass
                    else:
                        try:
                            ui.focus(w["hwnd"])
                        except Exception:
                            pass
                        b.Click()
                    break
                if found:
                    break
        except Exception as e:
            return "点挂断失败：%s" % type(e).__name__
        if not found:
            return "挂断失败：通话窗口里没找到挂断按钮"
        time.sleep(1.0)
        st2, wins2 = state()
        if st2 != "connected":
            return "已挂断"
        wins = wins2 or wins
    return "挂断失败，通话窗口还在"
