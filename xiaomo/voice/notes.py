# -*- coding: utf-8 -*-
"""微信语音条：发（用真正的语音条回复）和收（听懂主人发来的语音条）。

发：先合成好声音 → 空闲时把系统默认和微信进程的声卡临时切到 Voicemeeter → 按住右 Alt＋按住「发语音」，
    把声音写进 Voicemeeter AUX Input（Voicemeeter 送到 Out B2，微信从那里收音）→ 松开 → 确认列表里出现新语音条 →
    一定切回声卡。合成失败、找不到设备时根本不切声卡。通话中、拨号中一律不动。
收：按顺序试，都只动微信界面，不读微信的数据库：
    1. 右键语音条点「转文字」，读微信转好的文字（右键和点菜单都是把消息直接投给窗口，不动真鼠标；
       微信不认时才改用真鼠标，动完光标放回原处）；
    2. 不行就点一下让它播放，系统默认声卡临时切到 Voicemeeter（不从音箱放出来），从 Out B1 录下，交给百炼识别；
    3. 都不行返回 None，由调用方照实说没听清。
微信改版后，按钮名改 wechat/ui_names.py。
"""
from __future__ import annotations

import ctypes
import os
import re
import time

from .. import config
from ..audio import devices, mode as audio_mode
from ..wechat import items as I
from ..wechat import ui
from ..wechat import ui_names as N
from . import speech

LAST_ERROR = None
VK_RMENU, SCAN_ALT = 0xA5, 0x38


def _err(msg):
    global LAST_ERROR
    LAST_ERROR = msg
    return msg


def log(*a):
    print(config.now().strftime("%H:%M:%S"), "[语音条]", *a, flush=True)


def blocked_reason():
    """现在不能动声卡、不能发／放语音条的原因。"""
    if ui.in_call() or ui.call_window_visible():
        return "正在通话中"
    lock = config.state_path("call.lock")
    if os.path.exists(lock) and time.time() - os.path.getmtime(lock) < 55 * 60:
        return "正在打电话或等对方接"
    return None


# ---- 按键：右 Alt＋鼠标左键（实测能让微信开始录音的按法）----
_ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
if os.name == "nt":
    from ctypes import wintypes

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = (("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR))

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = (("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR))

    class _HW(ctypes.Structure):
        _fields_ = (("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD))

    class _U(ctypes.Union):
        _fields_ = (("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HW))

    class _INPUT(ctypes.Structure):
        _fields_ = (("type", wintypes.DWORD), ("u", _U))


def _send_mouse(flags):
    inp = _INPUT()
    inp.type = 0
    inp.u.mi.dwFlags = flags
    return ui.u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _send_ralt(down):
    inp = _INPUT()
    inp.type = 1
    inp.u.ki.wVk, inp.u.ki.wScan = VK_RMENU, SCAN_ALT
    inp.u.ki.dwFlags = 0x0001 | (0 if down else 0x0002)     # EXTENDEDKEY (+ KEYUP)
    return ui.u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def release_ralt():
    try:
        _send_ralt(False)
    except Exception:
        pass


def _center(ctrl):
    r = ctrl.BoundingRectangle
    return (r.left + r.right) // 2, (r.top + r.bottom) // 2


def _on_window(h, x, y):
    return ui.u.GetAncestor(ui.u.WindowFromPoint(wintypes.POINT(x, y)), 2) == h


# ---- 发 ----
def has_preview(w):
    """录音预览条（取消／播放录音／发送语音）在的时候没有「发语音」按钮。"""
    return (w.Control(searchDepth=25, Name=N.VOICE_PREVIEW_SEND).Exists(0.2, 0.08)
            or w.Control(searchDepth=25, Name=N.VOICE_PREVIEW_PLAY).Exists(0, 0.08)
            or (w.Control(searchDepth=25, ClassName=N.VOICE_RECORD_VIEW_CLASS).Exists(0, 0.08)
                and w.ButtonControl(searchDepth=25, Name=N.VOICE_PREVIEW_CANCEL).Exists(0, 0.08)))


def cancel_preview(h, w):
    """点「取消」丢掉没发出去的录音预览。绝不点「发送语音」。"""
    if has_preview(w):
        c = w.ButtonControl(searchDepth=25, Name=N.VOICE_PREVIEW_CANCEL)
        if c.Exists(0.5, 0.1) and ui.click_ctrl(c, h):
            time.sleep(0.6)
    return ui.auto.ControlFromHandle(h)


def find_voice_button(w):
    b = w.ButtonControl(searchDepth=25, Name=N.VOICE_BUTTON_NAME)
    return b if b.Exists(0.6, 0.2) else None


def ensure_hold_button(h, w):
    if not ui.focus(h) or not ui.open_chat(h, w):
        return None, w
    time.sleep(0.4)
    w = cancel_preview(h, ui.auto.ControlFromHandle(h))
    return find_voice_button(w), w


def hold_and_play(btn, h, pcm):
    """先打开 AUX 流，再按住右 Alt＋按住按钮，写完声音后松开。finally 里一定抬起右 Alt 和鼠标。"""
    stream, down = None, False
    try:
        stream, data = devices.open_output(audio_mode.name("assistant_out"), speech.PCM_RATE, pcm)
        if not ui.focus(h):
            return False
        x, y = _center(btn)
        if not _on_window(h, x, y):
            log("发语音按钮落点不在微信窗口")
            return False
        for dx in (-20, -10, 0):
            ui.u.SetCursorPos(x + dx, y)
            time.sleep(0.06)
        time.sleep(0.2)
        _send_ralt(True)
        time.sleep(0.08)
        _send_mouse(0x0002)                      # 左键按下
        down = True
        time.sleep(0.45)
        if ui.in_call():
            log("按下后出现通话，松开、不播放")
            return False
        stream.write(data)
        time.sleep(0.45)
        return True
    except Exception as e:
        _err("打不开或写不进 %s（%s）" % (audio_mode.name("assistant_out"), type(e).__name__))
        return False
    finally:
        if down:
            _send_mouse(0x0004)                  # 左键抬起
        release_ralt()
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


def confirm_sent(h, before):
    """松开后：列表里出现新语音条才算发出（返回它在列表里的名字，例如「语音3"秒」）；出现录音预览就点「发送语音」再等。"""
    deadline, clicked = time.time() + 12, False
    while time.time() < deadline:
        time.sleep(0.35)
        w = ui.auto.ControlFromHandle(h)
        new = ui.new_since(before, ui.msg_tail(w, 12))
        for x in new:
            if I.is_voice_item(x):
                return x[1] or True
        if not clicked and has_preview(w):
            s = w.Control(searchDepth=25, Name=N.VOICE_PREVIEW_SEND)
            if s.Exists(0.4, 0.1) and ui.click_ctrl(s, h):
                clicked = True
    return False


def send_voice(h, w, text, sender=None, manage_busy=True):
    """给主人发一条真正的语音条。成功 True；失败原因在 LAST_ERROR（调用方决定要不要改发文字）。"""
    global LAST_ERROR
    LAST_ERROR = None
    text = (text or "").strip()
    if not text:
        _err("没有要说的字")
        return False
    if len(text) > 500:
        text = text[:480].rstrip() + "……"
    if blocked_reason():
        _err(blocked_reason())
        return False
    try:
        pcm = speech.synth(text)                 # 先合成：合成失败就根本不动声卡
    except Exception as e:
        _err("语音合成失败（%s）" % type(e).__name__)
        return False
    try:
        devices.find_dev(audio_mode.name("assistant_out"), "output")
    except Exception as e:
        _err(str(e)[:80])
        return False
    switched = False
    if manage_busy:
        ui.set_busy(True, "语音条发送中")
    try:
        btn, w = ensure_hold_button(h, w)
        if not btn:
            _err("没找到「发语音」按钮")
            return False
        before = ui.msg_tail(w, 12)
        ok, out = audio_mode.switch("call")
        switched = True
        if not ok:
            _err("声卡没切过去：" + out[-120:])
            return False
        time.sleep(0.5)
        btn, w = ensure_hold_button(h, w)        # 切声卡常抢前台，重新定位按钮
        if not btn or blocked_reason():
            _err(blocked_reason() or "切声卡后没找到「发语音」按钮")
            return False
        with ui.keep_cursor():
            played = hold_and_play(btn, h, pcm)
        if not played:
            return False
        bubble = confirm_sent(h, before)
        if not bubble:
            _err("按完以后列表里没看到新语音条")
            return False
        ui.record_sent(text, "voice", sender=sender, bubble=bubble if isinstance(bubble, str) else "")
        return True
    finally:
        if switched:
            audio_mode.switch("normal")
        release_ralt()
        if manage_busy:
            ui.set_busy(False)


# ---- 收 ----
def clean_transcript(raw, before=""):
    """从气泡文字里拿出转写结果：去掉时长、「转文字」「转换中」这些。"""
    tx = (raw or "").strip()
    if before and tx.startswith(before):
        tx = tx[len(before):].strip()
    keep = []
    for ln in re.split(r"[\r\n]+", tx):
        ln = ln.strip()
        if not ln or I.DURATION_RE.match(ln) or ln in N.TRANSCRIBE_NAMES or ln in N.TRANSCRIBE_BUSY_NAMES:
            continue
        if ln.startswith("语音") and (I.voice_duration_sec(ln) or "通话" in ln):
            continue
        keep.append(ln)
    tx = "\n".join(keep).strip()
    return tx or None


def same_voice(cls, name, c_cls, c_name):
    """是不是同一条语音：名字一样，或「语音N"秒」开头一样。气泡名字会变——「未播放」会没、
    微信会自己把转写接在后面（真机全流程测试抓到：读到时还是「语音3"秒未播放」，一秒后就变了）。"""
    return (c_cls or "") == (cls or "") and (
        (c_name or "") == (name or "") or I.voice_stable_sig(cls, c_name) == I.voice_stable_sig(cls, name))


def inline_transcript(name):
    """微信已经把转写接在气泡名字后面（例如「语音3"秒帮我记一下」）时，直接拿出来；没有返回 None。"""
    m = I._VOICE_HEAD_RE.match(name or "")
    if not m:
        return None
    rest = I.PLAY_STATE_RE.sub("", (name or "")[m.end():]).strip()
    return clean_transcript(rest) if rest else None


def locate(pairs, cls, name, fp=""):
    """在 [(类名, 名字)…]（就是聊天列表的子项）里找这条语音，返回下标或 None。
    先找名字完全一样的；名字变了（「未播放」没了、微信接上了转写）就按指纹找：「语音N"秒」＋前一条消息。
    同样时长的语音不止一条、指纹又对不上时，宁可找不到，也不拿别的语音顶替
    （真机测试抓到过：两条 7 秒的语音，拿了后一条的转写当前一条的话）。"""
    exact = [i for i, (c, n) in enumerate(pairs) if c == cls and n == name]
    if exact:
        return exact[-1]
    if fp:
        hits = [i for i, (c, n) in enumerate(pairs) if c == cls and I.voice_fingerprint(pairs, i) == fp]
        if hits:
            return hits[-1]
    same = [i for i, (c, n) in enumerate(pairs) if same_voice(cls, name, c, n)]
    return same[0] if len(same) == 1 else None


def _list_kids(w):
    lst = w.ListControl(searchDepth=25, AutomationId=N.MESSAGE_LIST_AID)
    return list(lst.GetChildren()) if lst.Exists(0, 0.3) else []


def find_item(w, cls, name, fp=""):
    """在聊天列表里找这条语音（找法见 locate）。"""
    kids = _list_kids(w)
    i = locate([(c.ClassName or "", c.Name or "") for c in kids], cls, name, fp)
    return kids[i] if i is not None else None


BUBBLE_HALF = 35        # 语音泡中线离消息行上边的距离
BUBBLE_INSET = 110      # 气泡离消息行左右边的距离（主人的在左，自己的在右；整行中间是空白）


def _visible():
    return set(ui.top_windows(lambda x: ui.u.IsWindowVisible(x)))


def _new_popups(before, wait):
    deadline = time.time() + wait
    while True:
        pp = [q for q in _visible() if q not in before and "Qt" in ui.tc(q)[0]]
        if pp or time.time() >= deadline:
            return pp
        time.sleep(0.1)


def _right_click_at(h, x, y):
    """在 (x, y) 右键，返回新出现的弹出窗口。先投窗口消息（不动真鼠标），没弹出菜单再用真鼠标（动完放回）。"""
    if not _on_window(h, x, y):
        return []
    before = _visible()
    ui.post_click(h, x, y, right=True)
    pp = _new_popups(before, 1.5)
    if pp:
        return pp
    log("投递右键没弹出菜单，改用鼠标")
    with ui.keep_cursor():
        ui.u.SetCursorPos(x, y)
        time.sleep(0.15)
        ui.u.mouse_event(0x0008, 0, 0, 0, 0)
        time.sleep(0.05)
        ui.u.mouse_event(0x0010, 0, 0, 0, 0)
        return _new_popups(before, 0.7)


def _close_menu(popups):
    """只在菜单真开着时按 Esc：微信 4.x 没有菜单时按 Esc 会关掉当前会话（真机测试踩到）。"""
    if any(ui.u.IsWindowVisible(q) for q in popups):
        ui.u.keybd_event(0x1B, 0, 0, 0)
        ui.u.keybd_event(0x1B, 0, 2, 0)
        time.sleep(0.3)


def bubble_menu(h, item):
    """找到语音气泡真正的位置并打开它的右键菜单。-> ((x, y), 弹出窗口列表)；找不到 -> (None, [])。"""
    r = item.BoundingRectangle
    y = r.top + min(BUBBLE_HALF, (r.bottom - r.top) // 2)    # 转过文字的行更高，中间是文字，不是语音泡
    if not ui.focus(h):
        return None, []
    for x in (r.left + BUBBLE_INSET, r.right - BUBBLE_INSET):      # 先试主人那边
        popups = _right_click_at(h, x, y)
        if popups:
            return (x, y), popups
    return None, []


def _menu_item(popups, names):
    for mh in popups:
        try:
            root = ui.auto.ControlFromHandle(mh)
        except Exception:
            continue
        for name in names:
            for ctl in (root.MenuItemControl(searchDepth=8, Name=name), root.ButtonControl(searchDepth=8, Name=name)):
                try:
                    if ctl.Exists(0, 0.12):
                        return ctl, mh
                except Exception:
                    pass
    return None, None


def press_menu_item(ctl, owner, popups, h):
    """点弹出菜单里的一项：先投窗口消息（不动真鼠标），菜单还开着说明微信没认，再用真鼠标（动完放回）。"""
    r = ctl.BoundingRectangle
    ui.post_click(owner, (r.left + r.right) // 2, (r.top + r.bottom) // 2)
    deadline = time.time() + 0.8
    while time.time() < deadline:
        time.sleep(0.1)
        if not any(ui.u.IsWindowVisible(q) for q in popups):
            return True
    log("投递点击后菜单还开着，改用鼠标")
    return bool(ui.click_ctrl(ctl, owner, fg_ok=h))


def _transcript_of(h, cls, name, fp=""):
    kids = _list_kids(ui.auto.ControlFromHandle(h))
    i = locate([(c.ClassName or "", c.Name or "") for c in kids], cls, name, fp)
    if i is None:
        return None
    c = kids[i]
    n = c.Name or ""
    tx = inline_transcript(n) or clean_transcript(n, name)
    if tx:
        return tx
    for x in c.GetChildren():
        tx = clean_transcript(x.Name or "")
        if tx:
            return tx
    if i + 1 < len(kids) and "TextItemView" in (kids[i + 1].ClassName or ""):
        return clean_transcript(kids[i + 1].Name or "")     # 有的版本把转写放在下一条
    return None


def transcribe_via_wechat(h, w, cls, name, timeout=15, fp=""):
    """右键语音条 → 点「语音转文字」→ 等微信把文字写出来。拿不到返回 None。"""
    item = find_item(w, cls, name, fp)
    if item is None:
        _err("列表里找不到这条语音")
        return None
    already = inline_transcript(item.Name) or clean_transcript(item.Name or "", name)
    if already:
        return already
    pt, popups = bubble_menu(h, item)
    if not pt:
        _err("右键这条语音没弹出菜单")
        return None
    ctl, owner = _menu_item(popups, N.TRANSCRIBE_NAMES)
    if ctl is None:
        _close_menu(popups)
        _err("右键菜单里没有「转文字」")
        return None
    if not press_menu_item(ctl, owner, popups, h):
        _close_menu(popups)
        _err("点不到「转文字」")
        return None
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.6)
        tx = _transcript_of(h, cls, name, fp)
        if tx:
            return tx
    _err("点了「转文字」，%d 秒内没出文字" % timeout)
    return None


def transcribe_by_playing(h, w, cls, name, fp=""):
    """点一下语音条让它播放：系统默认播放设备临时切到 Voicemeeter（不从音箱放），从 assistant_in 录下来交给百炼识别。
    微信放语音跟系统默认走，只改微信进程的设备没用（真机测试实测）；切换只持续这条语音的长度，finally 一定切回。"""
    item = find_item(w, cls, name, fp)
    secs = I.voice_duration_sec(name) or 10
    if item is None:
        _err("列表里找不到这条语音")
        return None
    if blocked_reason():
        _err(blocked_reason())
        return None
    pt, popups = bubble_menu(h, item)         # 用右键找准气泡位置，再收起菜单
    _close_menu(popups)
    if not pt:
        _err("找不到这条语音气泡的位置")
        return None
    switched = False
    try:
        ok, out = audio_mode.switch("call")
        switched = True
        if not ok:
            _err("声卡没切过去：" + out[-120:])
            return None
        import threading
        box = {}

        def rec():
            try:
                box["pcm"] = devices.record(audio_mode.name("assistant_in"), secs + 1.5)
            except Exception as e:
                box["err"] = type(e).__name__
        t = threading.Thread(target=rec)
        t.start()
        time.sleep(0.3)
        ui.focus(h)
        with ui.keep_cursor():
            ui.u.SetCursorPos(*pt)
            time.sleep(0.1)
            ui.u.mouse_event(0x0002, 0, 0, 0, 0)
            ui.u.mouse_event(0x0004, 0, 0, 0, 0)
        t.join(secs + 10)
        pcm = box.get("pcm") or b""
        if box.get("err"):
            _err("录不了 %s（%s）" % (audio_mode.name("assistant_in"), box["err"]))
            return None
        if devices.rms(pcm) < 30:
            _err("放的时候没录到声音（Voicemeeter 里 Voicemeeter Input 送到 B1 了吗？）")
            return None
        return speech.asr(pcm)
    except Exception as e:
        _err("放一遍录下来没成（%s）" % type(e).__name__)
        return None
    finally:
        if switched:
            audio_mode.switch("normal")


def transcribe(h, w, cls, name, fp=""):
    """听懂一条语音条：先「转文字」，再放一遍录下来。都不行返回 None（LAST_ERROR 里有原因）。"""
    global LAST_ERROR
    LAST_ERROR = None
    ui.set_busy(True, "语音条转写中")
    try:
        tx = inline_transcript(name)
        if tx:
            return tx                         # 读到时微信就已经转好了
        try:
            tx = transcribe_via_wechat(h, w, cls, name, fp=fp)
        except Exception as e:
            log("转文字出错", type(e).__name__)
        if tx:
            return tx
        log("「转文字」没拿到，改放一遍录下来")
        return transcribe_by_playing(h, ui.auto.ControlFromHandle(h), cls, name, fp)
    finally:
        ui.set_busy(False)
