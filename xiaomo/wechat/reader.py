# -*- coding: utf-8 -*-
"""读主人会话的消息列表（只读界面；打不开时才去抢前台）。"""
from __future__ import annotations

from . import ui
from . import ui_names as N


def read_items(open_if_needed=False, log=print):
    """-> (hwnd, window, items, title)。items 是 [(类名, 文字)]；读不到时 items 为 None。"""
    try:
        h = ui.find_wx()
    except SystemExit:
        return None, None, None, None
    except Exception as e:
        log("找不到微信", type(e).__name__)
        return None, None, None, None
    try:
        w = ui.auto.ControlFromHandle(h)
        tit = ui.title(w)
    except Exception as e:                     # UIA 偶尔报 COMError，这一轮跳过，下一轮再读
        log("读微信窗口出错，下一轮再试", type(e).__name__)
        return h, None, None, None
    if tit != ui.target() and open_if_needed:
        iconic = bool(ui.u.IsIconic(h))
        try:
            if ui.focus(h):
                ui.open_chat(h, w)
            tit = ui.title(w)
        finally:
            restore_window(h, iconic)
    if tit != ui.target():
        return h, w, None, tit
    try:
        lst = w.ListControl(searchDepth=25, AutomationId=N.MESSAGE_LIST_AID)
        if not lst.Exists(0, 0.2):
            return h, w, None, tit
        return h, w, [(c.ClassName or "", c.Name or "") for c in lst.GetChildren()], tit
    except Exception as e:
        log("读消息列表失败", type(e).__name__)
        return h, w, None, tit


def jump_to_new(h, w, log=print):
    """聊天页没滚到底、下面有「N条新消息」时点一下，让新消息出现在列表里（微信只把画出来的消息给程序看）。
    点了返回 True。真机测试：长消息把聊天页顶上去以后，主人发的语音条在屏幕下面，文字监视看不到、不回。"""
    try:
        btn = w.ButtonControl(searchDepth=25, ClassName=N.UNREAD_BAR_CLASS)
        if not btn.Exists(0, 0.2):
            return False
    except Exception:
        return False
    snap = ui.window_snapshot(h)
    try:
        if not ui.focus(h):
            return False
        ok = ui.click_ctrl(btn, h)
        log("下面有新消息（%s），点了一下滚到底" % (btn.Name or ""), "成功" if ok else "没点上")
        import time
        time.sleep(0.8)
        return bool(ok)
    except Exception as e:
        log("点「新消息」出错", type(e).__name__)
        return False
    finally:
        ui.put_back(snap, h)


def restore_window(h, iconic):
    try:
        ui.untop(h)
    except Exception:
        pass
    if iconic:
        try:
            ui.u.ShowWindow(h, 6)              # SW_MINIMIZE：原来最小化的放回去
        except Exception:
            pass


def at_bottom(w):
    """消息列表是否滚在最底下。判断不了返回 None。不滚动、不抢前台。"""
    if w is None:
        return None
    try:
        lst = w.ListControl(searchDepth=25, AutomationId=N.MESSAGE_LIST_AID)
        if not lst.Exists(0, 0.2):
            return None
        pat = lst.GetScrollPattern() if hasattr(lst, "GetScrollPattern") else None
        perc = getattr(pat, "VerticalScrollPercent", None) if pat is not None else None
        if perc is not None:
            perc = float(perc)
            return True if perc < 0 else perc >= 99.0          # -1＝内容不用滚，算在底部
        lr, children = lst.BoundingRectangle, lst.GetChildren()
        if not children:
            return None
        br = children[-1].BoundingRectangle
        if br.bottom >= lr.bottom - 80:
            return True
        if br.bottom < lr.bottom - 120:
            return False
    except Exception:
        pass
    return None
