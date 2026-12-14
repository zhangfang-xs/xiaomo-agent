# -*- coding: utf-8 -*-
"""聊天页上一条条气泡的认法（纯函数，不碰界面，方便测试）。

微信 4.x 的消息列表项只有 (类名, 文字)，分不清左边（主人发的）还是右边（本机发的）。所以：
- 本机发的：按发出账（memory.is_outbound_text）和最近自己回的几条认出来，不当主人的话；
- 「发送失败 」开头的：只有本机发出去的消息才会发送失败，一律不是主人的话（曾因此循环派了几十个任务）；
- 只把真正新出现在底部的当成来信：打开微信、往上翻露出来的旧气泡不回。
"""
from __future__ import annotations

import re

from . import ui_names as N

SYSTEM_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|昨天\s*\d{1,2}:\d{2}|星期[一二三四五六日天].*|"
    r"语音通话|视频通话|通话时长|邀请你语音|邀请你视频|已拒绝|已取消|"
    r"撤回了一条消息|对方撤回|以上是打招呼|消息已发出但被拒绝|没有通话权限|忙线中)$"
)
DURATION_RE = re.compile(r"^\s*(\d{1,3})\s*(秒|″|''|＂)\s*$")
PLAY_STATE_RE = re.compile(r"(未播放|已播放|已读|未读)\s*$")
_FAILED_RE = re.compile(r"^\s*(?:%s)\s" % "|".join(re.escape(p) for p in N.FAILED_SEND_PREFIXES))


def is_failed_send(name):
    """气泡文字以「发送失败 」（后面一个空格）开头＝本机发的没发出去。主人自己打「发送失败了吗」不算。"""
    return bool(_FAILED_RE.match(name or ""))


def is_system(name):
    t = (name or "").strip()
    if not t or SYSTEM_RE.match(t.replace("\n", "")):
        return True
    if t.startswith(("语音通话", "视频通话")) or "通话时长" in t:
        return True
    return t.startswith("文件\n") or t == "图片" or t.startswith("图片\n")


def is_voice_item(item):
    """像不像语音条。通话记录、文件、图片、时间、纯文字都不算。"""
    cls, name = (item[0] or ""), (item[1] or "")
    if name.startswith(("语音通话", "视频通话")) or "通话时长" in name:
        return False
    if name.startswith("文件\n") or name == "图片" or name.startswith("图片\n"):
        return False
    short = cls.split("::")[-1]
    if short == "ChatItemView" and re.fullmatch(r"\d{1,2}:\d{2}", name.strip()):
        return False
    if "ChatTextItemView" in cls or "voip" in cls.lower() or "VoiceInput" in cls:
        return False
    if "ChatVoiceItemView" in cls or re.search(r"Voice", cls, re.I):
        return True
    t = name.strip()
    if DURATION_RE.match(t):
        return True
    if re.search(r"语音", t) and "通话" not in t and "输入文字" not in t:
        return True
    return bool(re.search(r"\d{1,3}\s*(秒|″)", t))


def voice_duration_sec(name):
    m = re.search(r'(\d{1,3})\s*(秒|″|"|＂)', name or "")
    return int(m.group(1)) if m else None


_VOICE_HEAD_RE = re.compile(r'^\s*(?:语音)?\s*\d{1,3}\s*(?:"\s*秒|″|＂|秒|")')


def voice_stable_sig(cls, name):
    """只取「语音6"秒」这一段：点过以后会多出「已播放」，点了「转文字」以后会接上转写的文字，
    都不能因此当成新的一条（真机测试抓到：转写后气泡名字变了）。"""
    name = name or ""
    m = _VOICE_HEAD_RE.match(name)
    head = m.group(0).strip() if m else PLAY_STATE_RE.sub("", name).strip()
    return (cls or "") + "\n" + head


def _ctx_sig(item):
    return voice_stable_sig(*item) if is_voice_item(item) else (item[0] or "") + "\n" + (item[1] or "")


def voice_fingerprint(items, idx):
    """一条语音的指纹：自己的「语音N"秒」＋前面两条消息。只带前一条不够：真机测试里
    「助理 6 秒的语音问一句 → 主人 5 秒的语音回答」隔一刻钟又出现一次，指纹一样，第二次被当成已处理没回。"""
    if idx < 0 or idx >= len(items):
        return ""
    stable = voice_stable_sig(*items[idx])
    left = [_ctx_sig(items[j]) if j >= 0 else "HEAD" for j in (idx - 2, idx - 1)]
    return "||".join(left + [stable])


MEDIA_ZH = {"image": "图片", "file": "文件", "video": "视频", "location": "位置", "link": "链接", "card": "名片",
            "miniprogram": "小程序", "chat_history": "聊天记录", "sticker": "动画表情", "money": "红包或转账"}


def classify_media(item):
    """图片、文件、视频、位置、链接、名片、小程序、聊天记录、表情、红包转账。不是这些返回 None。不看内容。"""
    cls, name = (item[0] or "") if item else "", (item[1] or "") if item else ""
    raw = name.replace("\r\n", "\n")
    first = (raw.split("\n", 1)[0] or "").strip()
    rest = raw.split("\n", 1)[1].strip() if "\n" in raw else ""
    rest = rest.split("\n", 1)[0].strip()      # 只要名字那一行，不要大小、「微信电脑版」这些
    if "ChatTextItemView" not in cls:
        head = re.split(r"[\s　]+", first, maxsplit=1)      # 「视频 下载0:03」「图片 查看原图」
        if len(head) == 2 and head[0] in ("视频", "图片", "文件", "位置"):
            kind = {"视频": "video", "图片": "image", "文件": "file", "位置": "location"}[head[0]]
            return {"kind": kind, "name": rest or (head[1].strip() if kind in ("file", "location") else "")}
    if first in ("微信红包", "红包", "转账", "待确认收款") or first.startswith(("微信红包", "转账")):
        return {"kind": "money", "name": rest}
    for kind, heads in (("image", ("图片",)), ("file", ("文件",)), ("video", ("视频", "视频文件")),
                        ("location", ("位置", "位置信息", "共享实时位置")), ("link", ("链接", "网页")),
                        ("card", ("名片", "个人名片")), ("chat_history", ("聊天记录", "合并转发的聊天记录"))):
        if first in heads or raw.startswith(heads[0] + "\n"):
            return {"kind": kind, "name": rest}
    if "小程序" in first:
        return {"kind": "miniprogram", "name": rest}
    if "动画表情" in first:
        return {"kind": "sticker", "name": rest}
    return None


def file_part(name):
    """文件气泡的文件名那一行（「文件\\n名字.docx\\n43.8K」里的第二行）。"""
    lines = [l.strip() for l in (name or "").splitlines() if l.strip()]
    if len(lines) >= 2 and lines[0] in ("文件", "图片", "视频"):
        return lines[1]
    return lines[0] if lines else ""


def is_text_item(item):
    cls, name = item[0] or "", item[1] or ""
    if is_system(name):
        return False
    short = cls.split("::")[-1]
    if short == "ChatItemView" and re.fullmatch(r"\d{1,2}:\d{2}", name.strip()):
        return False
    if "ChatTextItemView" in cls:
        return True
    if classify_media(item) or short in ("ChatItemView", "ChatBubbleItemView"):
        return False
    return bool(name.strip())             # 类名万一变了：非时间、非文件的新文字也收


def item_sig(items, i):
    """一条气泡的签名：语音按稳定签名；文字带上前一条，免得重复的短句被当成旧消息吞掉。"""
    item = items[i]
    if is_voice_item(item):
        return voice_stable_sig(*item)
    prev = items[i - 1] if i > 0 else None
    p = ((prev[0] or "") + "\n" + (prev[1] or "").strip()) if prev and (prev[1] or "").strip() else ""
    return (item[0] or "") + "\n" + (item[1] or "") + "||" + p[:120]


def snapshot(items):
    return [item_sig(items, i) for i, x in enumerate(items) if (x[1] or "").strip()]


def _norm_for_list(item):
    if is_voice_item(item):
        return "V\n" + voice_stable_sig(*item)
    return "O\n" + (item[0] or "") + "\n" + (item[1] or "")


def new_start_index(prev_visible, items):
    """当前列表里，上一次可见的末尾之后从哪一项开始是新的。找不到锚点返回 None。"""
    if not items:
        return None
    if not prev_visible:
        return 0
    pb = [_norm_for_list(x) for x in prev_visible]
    pa = [_norm_for_list(x) for x in items]
    for k in (3, 2, 1):
        if len(pb) < k:
            continue
        anchor = pb[-k:]
        for j in range(len(pa) - k, -1, -1):
            if pa[j:j + k] == anchor:
                return j + k
    return None


def _norm_text(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def is_recent_own(name, recent_out):
    """和助理自己最近回的某条几乎一样（全文一样或轻微截断）。引用长文里的一句不算。"""
    n = _norm_text(name)
    if len(n) < 2:
        return False
    for o in recent_out or []:
        on = _norm_text(o)
        if not on:
            continue
        if n == on:
            return True
        if len(n) < 12 or len(on) < 12:
            continue
        shorter, longer = (n, on) if len(n) <= len(on) else (on, n)
        if n[:80] == on[:80] and abs(len(n) - len(on)) <= max(20, int(0.1 * len(longer))):
            return True
        if shorter in longer and len(shorter) >= int(0.85 * len(longer)):
            return True
    return False


def _new_at_bottom(i, start, prev_visible, at_bottom, items):
    if start is not None:
        return i >= start
    if not prev_visible or at_bottom is True:
        return True
    return at_bottom is None and 0 < len(items) <= 5


def new_inbound(prev_visible, items, done_voices=(), prev_sigs=(), recent_out=(), at_bottom=None,
                out_files=(), is_outbound=None):
    """返回 (新来信列表, 本轮先别记成已见的签名)。来信是 ("text", 文字) / ("voice", 类名, 文字, 指纹) / ("media", 类名, 文字, 信息)。
    is_outbound(name)：发出账里有没有这条（memory.is_outbound_text），别的程序经本机微信发的不当来信。"""
    if not items:
        return [], []
    done, seen = set(done_voices or ()), set(prev_sigs or ())
    start = new_start_index(prev_visible, items) if prev_visible else None
    out, unknown = [], []
    for i, item in enumerate(items):
        if not (item[1] or "").strip() or is_failed_send(item[1]):
            continue
        pos_new = _new_at_bottom(i, start, prev_visible, at_bottom, items)
        if is_voice_item(item):
            fp = voice_fingerprint(items, i)
            if pos_new and fp not in done:
                out.append(("voice", item[0], item[1], fp))
        elif is_text_item(item):
            if is_recent_own(item[1], recent_out):
                continue
            if pos_new and is_outbound and is_outbound(item[1]):
                continue
            if item_sig(items, i) in seen and not pos_new:
                continue
            unknown.append(i)
        else:
            info = classify_media(item)
            if info and pos_new and not (file_part(item[1]) and file_part(item[1]) in (out_files or ())):
                out.append(("media", item[0], item[1], info))
    defer = []
    for i in unknown:
        if _new_at_bottom(i, start, prev_visible, at_bottom, items):
            out.append(("text", items[i][1]))
        else:
            defer.append(item_sig(items, i))
    return out, defer


def merge_texts(texts):
    """短时间连发的几条合成一轮，连续重复的只留一条。"""
    out = []
    for t in texts or []:
        t = (t or "").strip()
        if t and (not out or out[-1] != t):
            out.append(t)
    return "\n".join(out)


def media_turn_text(infos):
    """记进会话的那一句，带上文件名：主人之后说「以上文件」时知道是哪几个。"""
    parts = []
    for r in infos or []:
        zh = MEDIA_ZH.get(r.get("kind"), "附件")
        name = re.sub(r"\s+", " ", (r.get("name") or "")).strip()
        parts.append(zh + ("：" + name[:80] if name else ""))
    return "[发来" + "；".join(parts or ["附件"]) + "]"
