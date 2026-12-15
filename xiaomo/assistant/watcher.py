# -*- coding: utf-8 -*-
"""文字监视：盯着微信里的主人会话，主人发来新消息就回。

    python -m xiaomo.assistant.watcher

规矩：
- 只理主人会话（config.toml 的 owner.chat_title），只回新出现在底部的消息，不回历史。
- 本机发的（发出账里有的、自己刚回的、「发送失败」的）不当主人的话。
- 正在通话、微信正忙（别的程序在发）、通讯枢纽刚发过：这段时间出现的消息记成已见，不回。
- 主人发图片、文件等：只记进会话（带文件名），不回复，等他再说要做什么。
- 语音条：先用微信的「转文字」，不行就放一遍录下来识别，都不行照实说没听清（不瞎猜）。
  主人发语音来就用语音条回（config.toml 的 voice.reply：auto／text／voice）；语音条发不出去改发文字并说明原因。
- 某一轮出错只丢这一轮，不退出；10 分钟里连错 30 次才退出（想自动重启，就用计划任务之类定时跑 scripts/start.ps1）。
状态：<state>/text_seen.json（已见签名、可见列表、已处理语音）、日志 <state>/text_events.log。
"""
from __future__ import annotations

import json
import os
import time
import traceback

from .. import config, memory
from ..wechat import items as I

POLL = 2.5
HUB_SETTLE = 6.0
BUSY_SECS = 90
VOICE_UNHEARD = "刚才的语音我没听清，麻烦再说一遍，或者打字给我。"
VOICE_PREFIX = "【语音转写】"


def log(*a):
    line = config.now().strftime("%H:%M:%S") + " [文字监视] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        p = config.state_path("text_events.log")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _seen_path():
    return config.state_path("text_seen.json")


def load_seen():
    try:
        with open(_seen_path(), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except (OSError, ValueError):
        pass
    return {"sigs": [], "visible": [], "done_voices": [], "recent_outbounds": []}


def save_seen(st):
    p = _seen_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def busy_reason():
    """现在不该回消息的原因，没有返回 None。"""
    if os.path.exists(config.state_path("in_call.flag")):
        return "in_call"
    from ..call import state as call_state
    if call_state.call_window():
        return "call_" + call_state.call_window()
    for name, secs, why in (("wx_hub_sent.flag", HUB_SETTLE, "hub_sent"), ("wx_busy.flag", BUSY_SECS, "wx_busy")):
        p = config.state_path(name)
        try:
            if os.path.exists(p) and time.time() - os.path.getmtime(p) < secs:
                return why
        except OSError:
            pass
    return None


def remember_visible(st, items, voices=(), mark_all=False):
    """把当前列表记成已见。mark_all：开机、忙完这类「这段时间的都不回」的场合，可见的语音也记成已处理。"""
    done = [s for s in (st.get("done_voices") or []) if "||" in s]
    for i, it in enumerate(items or []):
        if I.is_voice_item(it) and (mark_all or (it[0], it[1]) in voices):
            fp = I.voice_fingerprint(items, i)
            if fp not in done:
                done.append(fp)
    st["done_voices"] = done[-100:]
    if items is not None:
        st["visible"] = [[c, n] for c, n in items]
        cur = list(st.get("sigs") or [])
        have = set(cur)
        for s in I.snapshot(items):
            if s not in have:
                cur.append(s)
                have.add(s)
        st["sigs"] = cur[-400:]
    return st


def mark_own_voices(st, items, since_ts):
    """把 since_ts 以后助理自己发出的语音条（发出账里记了它在列表里的名字）记成已处理。
    别的都不碰：主人在这段时间发来的文字、语音条留给下一轮照常回（真机测试抓到：助理正在发结果时
    主人发来的语音条，被「这段时间的都不回」吞掉了）。"""
    heads = [I.voice_stable_sig("", r.get("bubble") or "") for r in memory.outbound_records(hours=2)
             if r.get("kind") == "voice" and r.get("bubble") and float(r.get("ts") or 0) >= since_ts - 2]
    if not heads or not items:
        return st
    done = [s for s in (st.get("done_voices") or []) if "||" in s]
    start = I.new_start_index(st.get("visible") or [], items) if st.get("visible") else None
    taken = set()
    for head in heads:
        for i in range(len(items) - 1, -1, -1):          # 从最新的往前找同名的、还没记过的
            it = items[i]
            if (start is not None and i < start) or not I.is_voice_item(it) or i in taken:
                continue
            fp = I.voice_fingerprint(items, i)
            if I.voice_stable_sig("", it[1]) == head and fp not in done:
                done.append(fp)
                taken.add(i)
                break
    st["done_voices"] = done[-100:]
    return st


def note_own(st, text):
    outs = list(st.get("recent_outbounds") or [])
    outs.append((text or "").strip())
    st["recent_outbounds"] = [x for x in outs if x][-20:]
    return st


# ---- 和界面打交道的两件事（测试换成假的）----
def read_items(open_if_needed=False):
    from ..wechat import reader
    return reader.read_items(open_if_needed, log=log)


def at_bottom(w):
    from ..wechat import reader
    return reader.at_bottom(w)


def send_reply(h, w, text, as_voice=False):
    """回一句。as_voice 时先试语音条，发不出去改发文字（说明原因）。会话不对、抢不到前台就不发。
    发成功记发出账（只记账，会话由本模块写）。"""
    from ..wechat import ui, reader
    text = (text or "").strip()
    if not text:
        return False
    if len(text) > 800:
        text = text[:780].rstrip() + "……"
    iconic = bool(ui.u.IsIconic(h))
    ui.set_busy(True, "语音条回复中" if as_voice else "文字回复中")
    try:
        if as_voice:
            from ..voice import notes
            try:
                if notes.send_voice(h, w, text, sender=memory.ASSISTANT_SENDER, manage_busy=False):
                    log("已用语音条回复：", text[:80])
                    return True
            except Exception as e:
                notes.LAST_ERROR = "%s" % type(e).__name__
            why = (notes.LAST_ERROR or "原因不明").strip()
            log("语音条没发出去，改发文字：", why)
            text = "语音条这会儿发不出去，先用文字回（%s）。\n%s" % (why, text)
            ui.set_busy(True, "文字回复中")
        ready = bool(ui.focus(h) and ui.open_chat(h, w) and ui.ensure_text_input(h, w))
        if not ready:
            rec = ui.recover_ui(h, why="回复前准备失败")
            if rec:
                h, w = rec
                ready = bool(ui.ensure_text_input(h, w))
        if not ready:
            log("回复时微信没抢到前台，或会话不对")
            return False
        ok = ui.send_text(h, w, text, sender=memory.ASSISTANT_SENDER)
        log("已回复：" if ok else "文字没发出去：", text[:80])
        return ok
    finally:
        reader.restore_window(h, iconic)
        ui.set_busy(False)


def transcribe(h, w, cls, name, fp=""):
    """听懂一条语音条。-> 文字或 None。fp：语音指纹（时长＋前一条），名字变了也能找准是哪一条。"""
    from ..voice import notes
    tx = notes.transcribe(h, w, cls, name, fp)
    if not tx:
        log("语音条没听清：", notes.LAST_ERROR or "转文字和录音识别都没拿到")
    return tx


VOICE_REPLY_MAX = 150        # 语音回复最多这么多字，再长就发文字


def reply_as_voice(owner_used_voice):
    mode = (config.get("voice", "reply") or "auto").lower()
    return mode == "voice" or (mode == "auto" and owner_used_voice)


def reply_to(text):
    from . import agent
    return agent.reply_to(text, log=log)


# ---- 一轮 ----
def handle_text(text, h, w, st):
    """主人这一轮的话（几条合并，语音条已转成文字）：记会话 → 问模型 → 回 → 记会话。"""
    kind = "voice" if VOICE_PREFIX in text else "text"
    if memory.is_reset_command(text.replace(VOICE_PREFIX, "")):
        reply = memory.reset()
    else:
        memory.append("owner", text, kind)
        reply = reply_to(text)
    as_voice = reply_as_voice(kind == "voice") and len(reply) <= VOICE_REPLY_MAX   # 太长的念出来是好几分钟的语音条，改发文字
    if send_reply(h, w, reply, as_voice=as_voice):
        if memory.is_reset_command(text.replace(VOICE_PREFIX, "")):
            memory.append("owner", text, kind)
        memory.append("assistant", reply, "voice" if as_voice else "text")
        memory.maybe_compact(blocking=False)
        note_own(st, reply)
        if as_voice:
            st["voice_replied"] = True       # 留给测试看；自己发的语音条按发出账里的名字认出（mark_own_voices）
        return True
    return False


def process(st, items, h=None, w=None, bottom=None):
    """处理一次读到的列表。-> 更新后的 st。拆出来方便测试（不碰界面，只经 send_reply / reply_to）。"""
    incoming, defer = I.new_inbound(
        st.get("visible") or [], items, st.get("done_voices") or [], st.get("sigs") or [],
        st.get("recent_outbounds") or [], at_bottom=bottom, out_files=memory.outbound_file_names(),
        is_outbound=lambda name: memory.is_outbound_text(name, min_len=10))
    if not incoming:
        st["visible"] = [[c, n] for c, n in items]
        cur, have, skip = list(st.get("sigs") or []), set(st.get("sigs") or []), set(defer)
        for s in I.snapshot(items):              # 还没确认的新文字别记成已见，免得永远不回
            if s not in have and s not in skip:
                cur.append(s)
                have.add(s)
        st["sigs"] = cur[-400:]
        return st
    incoming = _drop_own_images(incoming)
    if not incoming:
        st["visible"] = [[c, n] for c, n in items]
        return st
    texts = [ev[1] for ev in incoming if ev[0] == "text"]
    voices = [(ev[1], ev[2], ev[3] if len(ev) > 3 else "") for ev in incoming if ev[0] == "voice"]
    media = [ev[3] for ev in incoming if ev[0] == "media"]
    st = remember_visible(st, items, [(c, n) for c, n, _ in voices])    # 先记成已处理：失败也不在下一轮重复
    save_seen(st)
    snap = None
    if h:                           # 听语音（右键、播放）、回复都会把窗口调出来：开始前记下主人在不在用，结束时放回去
        from ..wechat import ui as _ui
        snap = _ui.window_snapshot(h)
    try:
        return _handle_incoming(st, texts, voices, media, h, w)
    finally:
        if snap:
            _ui.put_back(snap, h)


IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")


def _drop_own_images(incoming, secs=180):
    """图片气泡在列表里只叫「图片」，按文件名认不出是不是自己刚发的。最近 secs 秒里助理（含派活结果）
    发过几张图，就把最新的几个图片来信去掉（真机测试抓到：派活发回的电路图被记成「主人发来图片」）。"""
    sent = 0
    for r in memory.outbound_records(hours=1):
        if r.get("kind") == "file" and time.time() - float(r.get("ts") or 0) <= secs:
            sent += sum(1 for f in (r.get("files") or []) if str(f).lower().endswith(IMAGE_EXT))
    if not sent:
        return incoming
    out = list(incoming)
    for i in range(len(out) - 1, -1, -1):
        ev = out[i]
        if sent and ev[0] == "media" and (ev[3] or {}).get("kind") == "image":
            out.pop(i)
            sent -= 1
    return out


def _handle_incoming(st, texts, voices, media, h, w):
    if media:
        line = I.media_turn_text(media)
        log("收到主人媒体，只记下不回：", line[:120])
        memory.append("owner", line, "media")
    heard, unheard = [], 0
    for cls, name, fp in voices:
        tx = None
        try:
            tx = transcribe(h, w, cls, name, fp=fp)
        except Exception as e:
            log("转写出错：", type(e).__name__, str(e)[:120])
        if tx:
            heard.append(VOICE_PREFIX + tx)
        else:
            unheard += 1
    if unheard:
        memory.append("owner", "[发来语音条 %d 条，没听清]" % unheard, "voice")
        if not texts and not heard:
            if send_reply(h, w, VOICE_UNHEARD):
                memory.append("assistant", VOICE_UNHEARD, "text")
                note_own(st, VOICE_UNHEARD)
    texts = texts + heard
    if texts:
        text = I.merge_texts(texts)
        log("收到主人文字：", text[:200])
        handle_text(text, h, w, st)
    return st


_CHAT_OK = {"v": None}


def chat_status(ok, title):
    """找没找到主人的会话记进 state/chat_status.json（只在变化时写），设置页据此提示「备注名对不上」。"""
    if _CHAT_OK["v"] == (ok, title):
        return
    _CHAT_OK["v"] = (ok, title)
    try:
        tmp = config.state_path("chat_status.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ok": ok, "title": title, "at": time.time()}, f, ensure_ascii=False)
        os.replace(tmp, config.state_path("chat_status.json"))
    except OSError:
        pass


def main():
    from ..wechat import ui
    os.makedirs(config.state_dir(), exist_ok=True)
    if os.path.exists(config.state_path("pause_text_watcher.flag")):
        log("暂停中（state/pause_text_watcher.flag），不读不回")
        return 0
    if not _single_instance("text_watcher"):
        log("已有文字监视在运行，本进程退出")
        return 0
    log("启动：只处理「%s」会话的新消息，不回历史" % ui.target())
    st = load_seen()
    h, w, items, tit = read_items(open_if_needed=False)
    baseline = bool(items and tit == ui.target())     # 开机时可见的记成已见了没有；没读到就在第一次读到时补
    if baseline:
        # 每次启动都把当前可见的记成已见：停着的这段时间里出现的消息（可能是别的程序、别的设备用助理号发的）
        # 不当成主人刚说的话（真机测试抓到：重启后把一整段旧消息、连助理自己的语音条都当成新来信回了）
        st = remember_visible(st, items, mark_all=True)
        save_seen(st)
        log("已把当前可见的 %d 条记成历史，不回" % len(items))
    last_busy, last_open_fail, errors, pause_start = None, 0.0, [], time.time()
    while True:
        time.sleep(POLL)
        try:
            reason = busy_reason()
            if reason or last_busy:
                if reason != last_busy:
                    log("暂停收发：" + reason if reason else "恢复收发（此前：%s），先认出自己这段时间发的，主人的照常回" % last_busy)
                if reason and not last_busy:
                    pause_start = time.time()
                if not reason:                        # 刚恢复：只把自己这段时间发的语音条记成已处理
                    _, _, items, tit = read_items(open_if_needed=False)
                    if items and tit == ui.target():
                        save_seen(mark_own_voices(load_seen(), items, pause_start))
                last_busy = reason
                continue
            st = load_seen()
            h, w, items, tit = read_items(open_if_needed=False)
            if tit != ui.target() or not items:
                if time.time() - last_open_fail < 60:
                    continue
                if busy_reason():                     # 抢前台之前再看一眼：电话可能这几秒刚响（真机测试：响铃时去开会话）
                    continue
                h, w, items, tit = read_items(open_if_needed=True)
                if tit != ui.target() or not items:
                    last_open_fail = time.time()
                    log("打不开「%s」会话，60 秒内不再抢前台" % ui.target())
                    chat_status(False, ui.target())
                    continue
                last_open_fail = 0.0
            chat_status(True, ui.target())
            from ..wechat import reader as _reader
            if not busy_reason() and _reader.jump_to_new(h, w, log=log):   # 新消息在屏幕下面：先滚到底再读
                h, w, items, tit = read_items(open_if_needed=False)
                if tit != ui.target() or not items:
                    continue
            if not baseline:
                save_seen(remember_visible(st, items, mark_all=True))
                baseline = True
                log("已把当前可见的 %d 条记成历史，不回" % len(items))
                continue
            t_round = time.time()
            st = process(st, items, h, w, at_bottom(w))
            st.pop("voice_replied", None)
            _, _, items2, tit2 = read_items(open_if_needed=False)
            if items2 and tit2 == ui.target():
                # 不把回复时新出现的整屏记成已见：自己的文字回复靠发出账认出，自己的语音条在这里记掉，
                # 主人在回复那几十秒里又发来的，下一轮照常回
                st = mark_own_voices(st, items2, t_round)
            save_seen(st)
        except Exception as e:
            log("本轮出错，已跳过：", type(e).__name__, str(e)[:120], traceback.format_exc()[-300:].replace("\n", " | "))
            errors = [t for t in errors if time.time() - t < 600] + [time.time()]
            try:                                   # 当前列表记成已见：宁可这一轮不回，也不要下一轮重复回
                _, _, items_e, tit_e = read_items(open_if_needed=False)
                if items_e and tit_e == ui.target():
                    save_seen(remember_visible(load_seen(), items_e, mark_all=True))
            except Exception:
                pass
            if len(errors) >= 30:
                log("10 分钟内连续出错 30 次，退出")
                return 1


_HANDLES = []


def _single_instance(role):
    """Windows 命名互斥体：同一角色只跑一份。"""
    if os.name != "nt":
        return True
    import ctypes
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    h = k.CreateMutexW(None, True, "Local\\xiaomo_" + role)
    if not h or k.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
        return False
    _HANDLES.append(h)
    return True


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
