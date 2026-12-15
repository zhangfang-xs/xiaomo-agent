# -*- coding: utf-8 -*-
"""操作微信 4.x 桌面版：找到助理专用号的窗口、打开主人会话、发文字、发文件、拨语音电话。

只发到配置里的主人会话（config.toml 的 owner.chat_title），只打语音，不打视频。
自测时允许发「文件传输助手」。

命令行（需要 Windows + uiautomation）：
    python -m xiaomo.wechat.ui --dry                         只打开会话核对
    python -m xiaomo.wechat.ui --text-only --msg "一句话"     只发文字
    python -m xiaomo.wechat.ui --file 图.png [--msg "附言"]   发图片／文件（再发附言）
    python -m xiaomo.wechat.ui [--msg "先发的一句"]           打语音电话（要先装好声卡切换，见 README）
退出码：0 成功；2 微信抢不到前台；3 打不开主人会话；4 文字没发出；5 拨号失败；6 参数错；
7 正在通话中不动微信；8 文件没发出。

经验：Qt 要先收到鼠标移动才认点击；输入框用 ValuePattern.SetValue；「发送」要真点（Invoke 不生效）；
别的程序会抢前台，所以每次点击前都重查前台和标题。
多开微信时只认会话列表里有主人会话的那个窗口，认不出就不动任何窗口（免得把你自己的微信拉来拉去）。
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import time

from .. import config
from . import ui_names as N

if os.name == "nt":
    from ctypes import wintypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    import uiautomation as auto
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_uint]
else:                                   # 非 Windows 只能导入（跑测试、看代码），不能操作微信
    wintypes = auto = u = k = None

# 谁在发：文字监视设成 memory.ASSISTANT_SENDER，通讯枢纽按请求方设；命令行用环境变量 XIAOMO_SENDER
SENDER = os.environ.get("XIAOMO_SENDER") or "命令行程序"
RECOVER_TRIES = 2


def target():
    return config.chat_title()


def log(*a):
    print(config.now().strftime("%H:%M:%S"), "[微信]", *a, flush=True)


def record_sent(text="", kind="text", files=None, sender=None, bubble=""):
    """发成功以后记发出账（语音条连同它在列表里的名字 bubble）。记账失败只写日志，不影响发送结果。"""
    try:
        from .. import memory
        memory.record_outbound(text, kind=kind, sender=sender or SENDER, files=files, bubble=bubble)
    except Exception as e:
        log("记发出账失败（消息已发出）", type(e).__name__)


def tc(h):
    c = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, c, 256)
    t = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(h, t, 256)
    return c.value, t.value


def top_windows(pred):
    P = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    hits = []

    def cb(h, _l):
        if pred(h):
            hits.append(h)
        return True
    u.EnumWindows(P(cb), 0)
    return hits


def wx_windows():
    return top_windows(lambda h: tc(h)[0] == N.MAIN_CLASS and tc(h)[1] in N.MAIN_TITLES)


def _pid_of(h):
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return int(pid.value or 0)


def _proc_key(pid):
    """进程号＋启动时间，防止重启后别的微信碰巧拿到同一个进程号。"""
    try:
        import psutil
        return "%d %d" % (pid, int(psutil.Process(pid).create_time()))
    except Exception:
        return "%d" % pid


def _pick_file():
    return config.state_path("wx_window_pick.txt")


def _has_target(h):
    """不聚焦、不点击，只读界面：当前会话是主人，或会话列表里有主人。"""
    try:
        w = auto.ControlFromHandle(h)
        tw = w.TextControl(searchDepth=25, AutomationId=N.TITLE_AID)
        if tw.Exists(0, 0) and tw.Name == target():
            return True
        return w.ListItemControl(searchDepth=25, AutomationId=N.SESSION_ITEM_PREFIX + target()).Exists(0, 0)
    except Exception:
        return False


def find_wx():
    """找助理专用号的微信主窗口。多开时只认会话列表里有主人会话的那个，记住它；认不出就不动窗口。"""
    hs = wx_windows()
    if not hs:
        raise SystemExit("没找到微信主窗口")
    try:
        with open(_pick_file(), encoding="utf-8") as f:
            cached = f.read().strip()
    except OSError:
        cached = ""
    if cached:
        for h in hs:
            if _proc_key(_pid_of(h)) == cached:
                return h
    hits = [h for h in hs if _has_target(h)]
    if len(hits) != 1:
        raise SystemExit("开着 %d 个微信，有「%s」会话的 %d 个，认不出助理专用号（可能没登录），不动窗口"
                         % (len(hs), target(), len(hits)))
    try:
        os.makedirs(os.path.dirname(_pick_file()), exist_ok=True)
        with open(_pick_file(), "w", encoding="utf-8") as f:
            f.write(_proc_key(_pid_of(hits[0])))
    except OSError:
        pass
    return hits[0]


def focus(h):
    if u.IsIconic(h):
        u.ShowWindow(h, 9)
        time.sleep(0.5)
    fg = u.GetForegroundWindow()
    cur = k.GetCurrentThreadId()
    pid = wintypes.DWORD()
    t1 = u.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    t2 = u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    u.AttachThreadInput(cur, t1, True)
    u.AttachThreadInput(cur, t2, True)
    u.keybd_event(0x12, 0, 0, 0)
    u.SetWindowPos(h, wintypes.HWND(-1), 0, 0, 0, 0, 0x43)     # 临时置顶，结束时 untop
    u.BringWindowToTop(h)
    u.SetForegroundWindow(h)
    u.keybd_event(0x12, 0, 2, 0)
    u.AttachThreadInput(cur, t1, False)
    u.AttachThreadInput(cur, t2, False)
    time.sleep(0.15)
    return u.GetForegroundWindow() == h


def untop(h):
    u.SetWindowPos(h, wintypes.HWND(-2), 0, 0, 0, 0, 0x13)


def window_snapshot(h=None):
    """动微信之前记一下：主人是不是正在用它（微信在最前面、没最小化）。拿不到返回 None。"""
    try:
        h = h or find_wx()
        return {"h": h, "using": bool(u.GetForegroundWindow() == h and not u.IsIconic(h))}
    except BaseException:
        return None


def put_back(snap, h=None):
    """动完以后放回去（config.toml 的 [wechat] minimize_after）：
    always（默认）＝一律缩回去：助理号是小茉专用的，平时没人在电脑上看它；
    auto＝主人动之前正在用（在最前面、没最小化）的就不缩；never＝只取消置顶。
    真机测试：回复完、发完派活结果、电话挂了以后，助理的微信一直开在桌面上（电话响铃时微信自己会跳到最前面，
    auto 会以为主人在用）。"""
    if not snap:
        return
    h = h or snap.get("h")
    if not h:
        return
    try:
        untop(h)
    except Exception:
        pass
    mode = str(config.get("wechat", "minimize_after", "always") or "always").lower()
    if mode == "never":
        return
    if mode == "always" or not snap.get("using"):
        try:
            u.ShowWindow(h, 6)                      # SW_MINIMIZE
        except Exception:
            pass


def cursor_pos():
    p = wintypes.POINT()
    u.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


class keep_cursor:
    """真动了鼠标的地方用：动完把光标放回原处，不把正在用电脑的人的光标拉走。"""

    def __enter__(self):
        try:
            self.pos = cursor_pos()
        except Exception:
            self.pos = None
        return self

    def __exit__(self, *exc):
        if self.pos:
            try:
                u.SetCursorPos(*self.pos)
            except Exception:
                pass
        return False


def post_click(h, x, y, right=False):
    """不动真鼠标：把一次单击（右键 right=True）当窗口消息直接投给窗口 h，(x, y) 是屏幕坐标。
    微信 4.x 认这种消息：右键能弹出气泡菜单、菜单项能点（真机 10/10）；UIA 的 Invoke 点菜单项只会关菜单、不执行。"""
    pt = wintypes.POINT(x, y)
    u.ScreenToClient(h, ctypes.byref(pt))
    lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
    down, up, key = (0x0204, 0x0205, 0x0002) if right else (0x0201, 0x0202, 0x0001)
    u.PostMessageW(h, 0x0200, 0, lp)                 # WM_MOUSEMOVE：先让它知道指针在哪
    time.sleep(0.1)
    u.PostMessageW(h, down, key, lp)
    time.sleep(0.08)
    u.PostMessageW(h, up, 0, lp)
    return True


def click_ctrl(ctrl, owner, fg_ok=None):
    """先悬停再单击（真鼠标，点完光标放回原处）；点之前确认落点属于 owner 窗口、前台是 fg_ok（默认 owner）。
    弹出菜单不是前台窗口，点菜单时 fg_ok 传微信主窗口。"""
    with keep_cursor():
        return _click_ctrl(ctrl, owner, fg_ok)


def _click_ctrl(ctrl, owner, fg_ok=None):
    fg_ok = fg_ok or owner
    r = ctrl.BoundingRectangle
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    if u.GetAncestor(u.WindowFromPoint(wintypes.POINT(x, y)), 2) != owner:
        log("落点不在目标窗口上")
        return False
    for dx in (-20, -10, 0):
        u.SetCursorPos(x + dx, y)
        time.sleep(0.06)
    time.sleep(0.2)
    for _ in range(3):
        if u.GetForegroundWindow() in (owner, fg_ok):
            break
        log("前台被", tc(u.GetForegroundWindow()), "抢走，拉回")
        focus(fg_ok)
        u.SetCursorPos(x, y)
        time.sleep(0.2)
    else:
        log("前台拉不回来，不点")
        return False
    if u.GetAncestor(u.WindowFromPoint(wintypes.POINT(x, y)), 2) != owner:
        log("落点已不在目标窗口上")
        return False
    u.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.07)
    u.mouse_event(4, 0, 0, 0, 0)
    return True


def title(w):
    t = w.TextControl(searchDepth=25, AutomationId=N.TITLE_AID)
    return t.Name if t.Exists(1, 0.2) else None


def open_chat(h, w, name=None):
    name = name or target()
    if title(w) == name:
        return True
    item = w.ListItemControl(searchDepth=25, AutomationId=N.SESSION_ITEM_PREFIX + name)
    if not item.Exists(1, 0.2):
        log("会话列表里没看到「%s」" % name)
        return False
    click_ctrl(item, h)
    time.sleep(1.0)
    return title(w) == name


# ---- 挡路弹窗：只关明显的广告、小对话框；受保护的程序一律不碰 ----
WM_CLOSE = 0x0010
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
_PROTECTED_EXE = {
    "weixin.exe", "wechat.exe", "wechatappex.exe",
    "voicemeeterpro.exe", "voicemeeter.exe", "voicemeeter8.exe", "voicemeeter8x64.exe",
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "iexplore.exe",
    "code.exe", "cursor.exe", "explorer.exe", "searchhost.exe", "shellexperiencehost.exe",
    "todesk.exe", "sunloginclient.exe", "teamviewer.exe", "rustdesk.exe", "anydesk.exe",
    "python.exe", "pythonw.exe",
}
_PROTECTED_TITLE = ("voicemeeter", "chrome", "edge", "firefox", "visual studio code", "cursor",
                    "wechat", "weixin", "微信", "todesk", "向日葵", "teamviewer", "rustdesk", "anydesk")
_PROTECTED_CLASS = ("shell_traywnd", "progman", "workerw", "notifyiconoverflowwindow",
                    "windows.ui.core.corewindow", "dv2controlhost", "foregroundstaging")
_AD_TITLE = ("广告", "推广", "优惠", "免费领", "限时", "advertisement", "download now")


def _protected_extra():
    """config.toml 的 wechat.protected_apps：你自己不想被关掉的程序（exe 名或标题里的字）。"""
    return [str(x).lower() for x in (config.get("wechat", "protected_apps") or [])]


def in_call():
    return os.path.exists(config.state_path("in_call.flag"))


def call_window_visible():
    """有通话标记，或有可见的语音／视频通话窗口。补救时用来避免误重拨、误切声卡。"""
    if in_call():
        return True

    def pred(h):
        if not u.IsWindowVisible(h):
            return False
        cls, name = tc(h)
        return "voip" in (cls or "").lower() or "voip" in (name or "").lower() or any(
            m in (name or "") for m in N.CALL_WINDOW_MARKS)
    return bool(top_windows(pred))


def _exe_of(hwnd):
    pid = _pid_of(hwnd)
    if not pid:
        return ""
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    ph = k.OpenProcess(0x1000, False, pid)
    if not ph:
        return ""
    try:
        q = k.QueryFullProcessImageNameW
        q.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        q.restype = wintypes.BOOL
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(32768)
        return os.path.basename(buf.value or "").lower() if q(ph, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(ph)


def _is_protected_window(hwnd, cls, name):
    exe = _exe_of(hwnd)
    extra = _protected_extra()
    if exe in _PROTECTED_EXE or exe in extra:
        return True
    blob = " ".join([exe, (cls or "").lower(), (name or "").lower()])
    if any(s in blob for s in _PROTECTED_TITLE) or any(s and s in blob for s in extra):
        return True
    return (cls or "").lower() in _PROTECTED_CLASS


def _looks_like_blocking_popup(hwnd, wx_hwnd=None):
    if not u.IsWindowVisible(hwnd):
        return False
    if wx_hwnd:
        if hwnd == wx_hwnd or (_pid_of(hwnd) and _pid_of(hwnd) == _pid_of(wx_hwnd)) or u.GetAncestor(hwnd, 2) == wx_hwnd:
            return False
    cls, name = tc(hwnd)
    if _is_protected_window(hwnd, cls, name):
        return False
    rect = wintypes.RECT()
    if not u.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    ww, hh = rect.right - rect.left, rect.bottom - rect.top
    if ww < 40 or hh < 40:
        return False
    if ww >= int(u.GetSystemMetrics(0) * 0.8) and hh >= int(u.GetSystemMetrics(1) * 0.8):
        return False
    fn = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
    try:
        ex = int(fn(hwnd, GWL_EXSTYLE) or 0)
    except Exception:
        ex = 0
    ad = any(a.lower() in (name or "").lower() for a in _AD_TITLE)
    tool, topmost, dialog = bool(ex & WS_EX_TOOLWINDOW), bool(ex & WS_EX_TOPMOST), cls == "#32770"
    covers = False
    if wx_hwnd and u.IsWindow(wx_hwnd):
        wr = wintypes.RECT()
        if u.GetWindowRect(wx_hwnd, ctypes.byref(wr)):
            cx, cy = (wr.left + wr.right) // 2, (wr.top + wr.bottom) // 2
            covers = rect.left <= cx <= rect.right and rect.top <= cy <= rect.bottom
    fg = u.GetForegroundWindow() == hwnd
    return ad or (fg and (tool or topmost or dialog or covers or (ww < 900 and hh < 700))) or (
        covers and (tool or topmost or dialog))


def _dismiss_blocking_popups(wx_hwnd=None):
    """只关明显挡路的弹窗／广告，最多 3 个；发 WM_CLOSE，不杀进程。"""
    try:
        u.keybd_event(0x1B, 0, 0, 0)
        u.keybd_event(0x1B, 0, 2, 0)
    except Exception:
        pass
    closed = 0
    for hwnd in top_windows(lambda h: _looks_like_blocking_popup(h, wx_hwnd))[:3]:
        cls, name = tc(hwnd)
        log("补救：关掉挡路窗口", cls, (name or "")[:40])
        try:
            u.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            closed += 1
        except Exception:
            pass
    if closed:
        time.sleep(0.25)
    return closed


def recover_ui(h=None, why="", allow_if_in_call=False):
    """已判定失败后才调：关挡路弹窗，把微信拉回前台并打开主人会话。通话中默认不动。成功返回 (h, w)。"""
    if (in_call() or call_window_visible()) and not allow_if_in_call:
        log("补救：已在通话中，不关窗口、不重拨、不切声卡（", why, ")")
        return None
    log("补救开始：", why or "操作失败")
    _dismiss_blocking_popups(h)
    if h is None or not u.IsWindow(h):
        try:
            h = find_wx()
        except SystemExit as e:
            log("补救：", e)
            return None
    if not focus(h):
        _dismiss_blocking_popups(h)
        if not focus(h):
            log("补救：微信仍抢不到前台")
            return None
    try:
        w = auto.ControlFromHandle(h)
    except Exception as e:
        log("补救：读微信窗口失败", type(e).__name__)
        return None
    if not open_chat(h, w):
        log("补救：打不开「%s」会话" % target())
        return None
    return h, w


def ensure_text_input(h, w):
    """切到文字输入。按住「发语音」之后，输入框和「发送」按钮可能都不在。"""
    e = w.EditControl(searchDepth=25, AutomationId=N.INPUT_AID)
    if e.Exists(0.35, 0.1):
        return True
    try:
        u.keybd_event(0x1B, 0, 0, 0)
        u.keybd_event(0x1B, 0, 2, 0)
        time.sleep(0.2)
    except Exception:
        pass
    for name in N.KEYBOARD_BUTTON_NAMES:
        b = w.ButtonControl(searchDepth=25, Name=name)
        if b.Exists(0.25, 0.1) and click_ctrl(b, h):
            time.sleep(0.4)
            break
    return w.EditControl(searchDepth=25, AutomationId=N.INPUT_AID).Exists(0.8, 0.15)


def msg_tail(w, n=6):
    lst = w.ListControl(searchDepth=25, AutomationId=N.MESSAGE_LIST_AID)
    if not lst.Exists(1, 0.2):
        return []
    return [(c.ClassName or "", c.Name or "") for c in lst.GetChildren()[-n:]]


def new_since(before, after):
    """after 里排在 before 末尾之后的那些消息。用 before 最后 1～3 条做锚点，从后往前找。"""
    if not before:
        return after
    for n in (3, 2, 1):
        anchor = before[-n:]
        if len(anchor) < n:
            continue
        for j in range(len(after) - n, -1, -1):
            if after[j:j + n] == anchor:
                return after[j + n:]
    return after          # 锚点都滚出去了：新消息很多，全当新的


def same_text(name, msg):
    """气泡上的文字和要发的是不是同一条（换行、截断都算）。"""
    n = (name or "").replace("\r\n", "\n").strip()
    m = (msg or "").replace("\r\n", "\n").strip()
    return n == m or n.replace("\n", "") == m.replace("\n", "") or bool(m[:40] and m[:40] in n)


def _send_text_once(h, w, msg):
    if not ensure_text_input(h, w) or title(w) != target():
        log("没有文字输入框，发不了文字")
        return False
    e = w.EditControl(searchDepth=25, AutomationId=N.INPUT_AID)
    if not e.Exists(1, 0.2) or title(w) != target():
        return False
    before = msg_tail(w, 8)
    e.GetValuePattern().SetValue(msg)
    time.sleep(0.4)
    if e.GetValuePattern().Value != msg or title(w) != target():
        e.GetValuePattern().SetValue("")
        return False
    b = w.ButtonControl(searchDepth=25, ClassName=N.SEND_BUTTON_CLASS, Name=N.SEND_BUTTON_NAME)
    sent = b.Exists(1, 0.2) and bool(click_ctrl(b, h))
    if not sent:
        try:
            e.SetFocus()
        except Exception:
            pass
        u.keybd_event(0x0D, 0, 0, 0)
        u.keybd_event(0x0D, 0, 2, 0)
    time.sleep(1.0)
    after = msg_tail(w, 10)
    new = new_since(before, after) if before else after
    if any(same_text(x[1], msg) for x in (new or [])) or (after and same_text(after[-1][1], msg)):
        return True
    log("文字发送后列表里没对上新气泡")
    return False


def send_text(h, w, msg, sender=None):
    """先走快路径；判定没发出时才关挡路弹窗再试（最多 2 次）。发成功就记发出账。"""
    if _send_text_once(h, w, msg):
        record_sent(msg, "text", sender=sender)
        return True
    for i in range(RECOVER_TRIES):
        rec = recover_ui(h, why="文字没发出 第%s次补救" % (i + 1))
        if not rec:
            break
        h, w = rec
        if _send_text_once(h, w, msg):
            record_sent(msg, "text", sender=sender)
            return True
    log("补救仍失败：文字没发出")
    return False


def set_clipboard_files(paths):
    """把文件放进剪贴板（CF_HDROP），等同在资源管理器里复制这些文件。"""
    k.GlobalAlloc.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    k.GlobalFree.argtypes = [ctypes.c_void_p]
    u.SetClipboardData.restype = wintypes.HANDLE
    u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    files = ("\0".join(os.path.abspath(p) for p in paths) + "\0\0").encode("utf-16-le")
    data = (20).to_bytes(4, "little") + bytes(8) + bytes(4) + (1).to_bytes(4, "little") + files  # DROPFILES, fWide=1
    hmem = k.GlobalAlloc(0x0042, len(data))
    p = k.GlobalLock(hmem)
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(hmem)
    for _ in range(10):
        if u.OpenClipboard(0):
            break
        time.sleep(0.1)
    else:
        k.GlobalFree(hmem)
        return False
    try:
        u.EmptyClipboard()
        return bool(u.SetClipboardData(15, wintypes.HANDLE(hmem)))
    finally:
        u.CloseClipboard()


def allowed_sessions():
    return {target(), "文件传输助手"}


from .items import is_failed_send  # noqa: E402  气泡以「发送失败 」开头＝本机发的没发出去


def send_files(h, w, paths, session=None):
    """发一个或几个文件到当前会话（默认主人；自测可指定「文件传输助手」）。列表里看到新的图片／文件才算发出。"""
    session = session or target()
    if session not in allowed_sessions():
        log("不允许发到该会话：", session)
        return False
    for p in paths:
        if not os.path.isfile(p):
            log("找不到文件：", p)
            return False
    e = w.EditControl(searchDepth=25, AutomationId=N.INPUT_AID)
    if not e.Exists(1, 0.2) or title(w) != session:
        log("输入框不在，或标题不是「%s」，不发文件" % session)
        return False
    try:
        if e.GetValuePattern().Value:
            e.GetValuePattern().SetValue("")       # 清掉残留文字，免得一起发出去
    except Exception:
        pass
    before = msg_tail(w, 12)
    if not set_clipboard_files(paths):
        log("文件放不进剪贴板")
        return False
    focus_ok = False
    for _ in range(3):                             # 窗口刚从最小化恢复时第一下常点不进
        if not click_ctrl(e, h):
            time.sleep(0.5)
            continue
        time.sleep(0.5)
        try:
            fc = auto.GetFocusedControl()
            focus_ok = (fc is not None and (fc.AutomationId or "").startswith(N.INPUT_AID)
                        and u.GetForegroundWindow() == h and title(w) == session)
        except Exception:
            focus_ok = False
        if focus_ok:
            break
    if not focus_ok:
        log("焦点不在输入框，不按 Ctrl+V")
        return False
    u.keybd_event(0x11, 0, 0, 0)
    u.keybd_event(0x56, 0, 0, 0)
    u.keybd_event(0x56, 0, 2, 0)
    u.keybd_event(0x11, 0, 2, 0)
    time.sleep(1.5)
    b = w.ButtonControl(searchDepth=25, ClassName=N.SEND_BUTTON_CLASS, Name=N.SEND_BUTTON_NAME)
    if not b.Exists(1, 0.2) or title(w) != session or not click_ctrl(b, h):
        log("粘贴后没点成发送")
        return False
    names = [os.path.basename(p) for p in paths]
    hits, uploading = [], []
    for i in range(120):                           # 最多等 2 分钟：先等消息出现，再等「上传中」消失
        time.sleep(1)
        new = new_since(before, msg_tail(w, 12))
        hits = [x for x in new if "Image" in x[0] or x[1] == N.IMAGE_ITEM_NAME or any(n in x[1] for n in names)]
        if any(is_failed_send(x[1]) for x in hits):
            log("微信显示发送失败")
            return False
        uploading = [x for x in hits if N.UPLOADING_MARK in x[1]]
        if len(hits) >= len(paths) and not uploading:
            break
        if i == 29 and not hits:
            log("点了发送，30 秒内没看到新的图片／文件消息")
            return False
    return len(hits) >= len(paths)


def send_files_retry(h, w, paths, session=None, sender=None):
    session = session or target()
    if send_files(h, w, paths, session=session):
        if session == target():
            record_sent("", "file", files=paths, sender=sender)
        return True
    if session != target():
        return False                               # 自测会话不走补救（补救会打开主人会话）
    for i in range(RECOVER_TRIES):
        rec = recover_ui(h, why="文件没发出 第%s次补救" % (i + 1))
        if not rec:
            break
        h, w = rec
        if send_files(h, w, paths, session=session):
            record_sent("", "file", files=paths, sender=sender)
            return True
    log("补救仍失败：文件没发出")
    return False


def set_busy(on, why="发送中"):
    """给文字监视看：正在给主人发消息或拨号时，别把发出去的内容当成来信。"""
    p = config.state_path("wx_busy.flag")
    try:
        if on:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(config.now().strftime("%Y-%m-%d %H:%M:%S") + "  " + why + "\n")
        elif os.path.exists(p):
            os.remove(p)
    except OSError:
        pass


def audio_mode(mode):
    """把系统默认（和微信进程）的声卡切到通话用（call）或切回（normal）。设备名在 config.toml 的 [audio]。"""
    from ..audio import mode as am
    ok, out = am.switch(mode)
    log("声卡切到", mode, "成功" if ok else "失败", (out or "").strip().splitlines()[-1:] or "")
    return ok


def dial(h, w):
    b = w.ButtonControl(searchDepth=25, AutomationId=N.VOIP_BUTTON_AID)
    if not (b.Exists(1, 0.2) and b.Name == N.VOIP_BUTTON_NAME) or title(w) != target():
        log("没找到语音通话按钮或标题不对")
        return False
    menus = []
    for attempt in range(2):
        focus(h)
        time.sleep(0.2)                            # 切声卡时前台常被抢走，拨前重新拉回
        if title(w) != target() or not click_ctrl(b, h):
            return False
        for _ in range(15):                        # 菜单有时弹得慢，最多等 3 秒
            time.sleep(0.2)
            menus = top_windows(lambda x: u.IsWindowVisible(x) and tc(x) == N.VOIP_MENU_CLASS_TITLE)
            if menus:
                break
        if len(menus) == 1:
            break
        log("没弹出语音／视频菜单，第", attempt + 1, "次")
    if len(menus) != 1:
        return False
    it = auto.ControlFromHandle(menus[0]).MenuItemControl(searchDepth=3, Name=N.VOIP_MENU_ITEM)
    return it.Exists(1, 0.2) and click_ctrl(it, menus[0], fg_ok=h)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m xiaomo.wechat.ui")
    ap.add_argument("--msg", default="")
    ap.add_argument("--dry", action="store_true", help="只打开会话核对，不发不打")
    ap.add_argument("--text-only", action="store_true", help="只发 --msg 这句文字，不打电话")
    ap.add_argument("--file", action="append", default=[], help="发这个图片／文件（可写多次），不打电话")
    a = ap.parse_args(argv)
    if a.text_only and not a.msg:
        log("--text-only 需要 --msg")
        return 6
    for f in a.file:
        if not os.path.isfile(f):
            log("找不到文件：", f)
            return 8
    if in_call() and not a.dry:
        log("正在通话中，不动微信")
        return 7
    h = find_wx()
    set_busy(True)
    try:
        if not focus(h):
            rec = recover_ui(h, why="打开微信时没抢到前台")
            if not rec:
                return 2
            h, w = rec
        else:
            w = auto.ControlFromHandle(h)
        if not open_chat(h, w):
            rec = recover_ui(h, why="打不开主人会话")
            if not rec:
                return 3
            h, w = rec
        log("会话标题确认：", title(w))
        if a.dry:
            return 0
        if a.file:
            if not send_files_retry(h, w, a.file):
                return 8
            if a.msg and not send_text(h, w, a.msg):
                return 4
            return 0
        if a.msg and not send_text(h, w, a.msg):
            return 4
        if a.text_only:
            return 0
        audio_mode("call")
        ok = False
        try:
            ok = dial(h, w) or call_window_visible()
            for i in range(RECOVER_TRIES):
                if ok:
                    break
                rec = recover_ui(h, why="拨号失败 第%s次补救" % (i + 1))
                if not rec:
                    break
                h, w = rec
                ok = dial(h, w) or call_window_visible()
        finally:
            if not ok and not call_window_visible():
                audio_mode("normal")
        return 0 if ok else 5
    finally:
        set_busy(False)
        untop(h)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
