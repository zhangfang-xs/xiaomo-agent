# -*- coding: utf-8 -*-
"""会话记忆：助理和主人在微信会话里的唯一一场对话。

- 文字、语音条、电话都记进同一场，接着往下聊，不另开对话。
- 这台微信不只助理在发：别的程序（定时任务、通讯枢纽转发的通知、打电话程序）也会用它发给主人。
  凡是经本机微信发到主人会话的文字和文件都调 record_outbound 记进「发出账」，
  这样：① 读聊天页时认得出「这条是本机发的」，不会当成主人的话；
  ② 不是助理自己回的那些，以「本机」身份写进会话，助理看到的和主人在聊天页上看到的一样。
- 写文件有跨进程锁（文字监视、电话、通讯枢纽可能同时写）。
- 密码、令牌、卡号之类不记。
- 给模型看近期原文时，旧回复里的交办编号去掉（以前标明「这是回执」，模型连标注一起照抄）。

角色（存盘用固定代号，显示时换成配置里的名字）：
  owner＝主人，assistant＝助理，local＝本机别的程序，system＝系统记录。
存盘：<state>/session.json（会话）、<state>/outbound.jsonl（发出账）、<state>/session_archive/（清空前的归档）。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
import urllib.request

from . import config

ROLES = ("owner", "assistant", "local", "system")
KINDS = ("text", "voice", "call", "media", "system")

# 测试可以直接改这几个；None＝跟着配置里的 state 目录走
PATH = None
OUTBOX = None
ARCHIVE_DIR = None

OUTBOX_KEEP = 1500          # 发出账超过这么多行时只留最近这些
OUTBOX_HOURS = 72           # 认「本机发的」看最近这么久
SUMMARY_MAX = 2500
COMPACT_MIN_NEW = 8         # 摘要还没覆盖、又不在近期窗口里的轮数到这么多才压缩
LOCAL_MAX = 1500            # 本机发的长报告给模型看时最多带这么多字
CALL_LINE_MAX = 200         # 电话指令里每句最多这么多字

_LOCK = threading.RLock()


def _path():
    return PATH or config.state_path("session.json")


def _outbox():
    return OUTBOX or config.state_path("outbound.jsonl")


def _archive_dir():
    return ARCHIVE_DIR or config.state_path("session_archive")


def _budget(mode):
    key = "call_budget" if mode == "call" else "text_budget"
    return int(config.get("memory", key, 2500 if mode == "call" else 12000))


def display(role):
    return {"owner": config.owner_name(), "assistant": config.assistant_name(),
            "local": "本机", "system": "系统"}.get(role, role)


@contextlib.contextmanager
def _xlock(timeout=30.0):
    """进程内 + 跨进程写锁。等太久（30 秒）还拿不到就照常写，不让程序卡死。
    原来只等 5 秒：机器忙、几个进程同时写时会超时裸写，丢记录（测试三进程各写 25 条，偶尔只剩 70 条）。"""
    with _LOCK:
        f, got = None, False
        try:
            os.makedirs(os.path.dirname(_path()), exist_ok=True)
            f = open(_path() + ".lock", "a+b")
            if os.name == "nt":
                import msvcrt
                t0 = time.time()
                while True:
                    try:
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                        got = True
                        break
                    except OSError:
                        if time.time() - t0 > timeout:
                            break
                        time.sleep(0.05)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                got = True
        except OSError:
            pass
        try:
            yield
        finally:
            if f is not None:
                if got:
                    try:
                        if os.name == "nt":
                            import msvcrt
                            f.seek(0)
                            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                f.close()


SECRET_RE = re.compile(
    r"密码|密碼|验证码|驗證碼|支付码|支付碼|口令|卡号|卡號|身份证|身份證|"
    r"令牌|密钥|密鑰|token|secret|password|cvv|\bpin\b",
    re.I,
)
_SECRET_LIKE = re.compile(r"sk-[A-Za-z0-9_\-]{10,}|[A-Za-z0-9_\-]{32,}|\b\d{12,19}\b")

# 短句、明确要求清空这场会话；夹在别的事里不触发
RESET_RE = re.compile(
    r"^\s*(?:【语音转写】)?\s*(?:那?我们?)?(?:"
    r"从头聊|從頭聊|重新开始(?:这?[场場]对话)?|重新開始(?:這?[場场]對話)?"
    r"|忘掉刚才(?:的?(?:对话|對話|聊天))?|忘掉剛才(?:的?(?:对话|對話|聊天))?"
    r"|忘记刚才(?:的?(?:对话|對話|聊天))?|忘記剛才(?:的?(?:对话|對話|聊天))?"
    r"|清空(?:这?[场場])?(?:对话|對話|会话|會話)(?:上下文)?"
    r")\s*[。.!！吧啊呀]?\s*$"
)


def _stamp():
    return config.now().strftime("%Y-%m-%d %H:%M")


def _label():
    lab = config.time_label()
    return config.now().strftime("%Y-%m-%d %H:%M:%S") + ((" " + lab) if lab else "")


def _empty():
    return {"updated": _label(), "summary": "", "compacted_through": 0, "turns": []}


def _load_unlocked():
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return _empty()
    data.setdefault("summary", "")
    data.setdefault("compacted_through", 0)
    if not isinstance(data.get("turns"), list):
        data["turns"] = []
    return data


def _load_for_write():
    """写之前读：文件在但一时读不了（Windows 上别的进程正在替换它）就稍等重试，绝不当成空记录写回去把历史抹掉。
    读到的不是合法 JSON：先备份坏文件再从空记录开始。"""
    p = _path()
    for _ in range(40):
        if not os.path.exists(p):
            return _empty()
        try:
            with open(p, encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            time.sleep(0.05)
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            try:
                os.replace(p, p + ".bad_%d" % int(time.time()))
            except OSError:
                pass
            return _empty()
        if not isinstance(data, dict):
            return _empty()
        data.setdefault("summary", "")
        data.setdefault("compacted_through", 0)
        if not isinstance(data.get("turns"), list):
            data["turns"] = []
        return data
    raise OSError("会话文件一直读不了，这次不写，免得覆盖：" + p)


def _atomic_save(data):
    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    data["updated"] = _label()
    tmp = "%s.%d.tmp" % (_path(), os.getpid())   # 每个进程自己的临时文件
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    # Windows：别的进程正打开着文件读时 os.replace 会报 PermissionError，稍等重试
    for i in range(30):
        try:
            os.replace(tmp, _path())
            return
        except PermissionError:
            if i == 29:
                raise
            time.sleep(0.1)


def load():
    with _LOCK:
        return _load_unlocked() or _empty()


def redact(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return ""
    if SECRET_RE.search(text):
        return "（含敏感信息，已省略）"
    return text[:2000]


def redact_soft(text):
    """本机程序发的通知常带「token 用量」这类字眼，整条丢掉就没上下文了：只把像密钥、卡号的串隐去。"""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return _SECRET_LIKE.sub("（已隐去）", text)[:2000] if text else ""


def is_reset_command(text):
    return bool(RESET_RE.match(str(text or "").strip()))


def reset(reason=""):
    """归档后清空摘要和原文。"""
    with _xlock():
        data = _load_for_write()
        if data.get("turns") or data.get("summary"):
            os.makedirs(_archive_dir(), exist_ok=True)
            name = config.now().strftime("session_%Y%m%d_%H%M%S.json")
            try:
                with open(os.path.join(_archive_dir(), name), "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
            except OSError:
                pass
        fresh = _empty()
        fresh["reset_reason"] = (reason or "%s要求清空会话" % config.owner_name())[:80]
        fresh["reset_at"] = _label()
        _atomic_save(fresh)
    return "好，这场微信对话的上下文我清掉了，我们从头聊。"


def append(role, text, kind="text", src="", soft=False):
    """追加一轮。role：owner / assistant / local / system；src：local 那条是哪个程序发的。
    soft：只隐去像密钥、卡号的串（本机通知用）；默认整条含敏感词就不记。"""
    text = redact_soft(text) if soft else redact(text)
    if not text:
        return
    if role not in ROLES:
        role = "system"
    if kind not in KINDS:
        kind = "text"
    max_turns = int(config.get("memory", "max_turns", 2000))
    with _xlock():
        data = _load_for_write()
        turns = data["turns"]
        if turns:                                  # 和上一条完全一样就不重复记（重连、重试）
            last = turns[-1]
            if last.get("role") == role and last.get("text") == text and last.get("kind") == kind:
                return
        turn = {"t": _stamp(), "role": role, "kind": kind, "text": text}
        if src:
            turn["src"] = str(src)[:40]
        turns.append(turn)
        if len(turns) > max_turns:
            drop = len(turns) - max_turns
            del turns[:drop]
            data["compacted_through"] = max(0, int(data.get("compacted_through") or 0) - drop)
        _atomic_save(data)


# ---- 发出账 ----
def _norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def fingerprint(text):
    """认「这条是本机发的」用的指纹：按原文（空白差别不算）算，不受隐去密钥、截断的影响。"""
    n = _norm(text)
    h = lambda s: hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]   # noqa: E731
    return {"h": h(n), "h80": h(n[:80]), "n": len(n)}


ASSISTANT_SENDER = "assistant"


def record_outbound(text, kind="text", sender="", files=None, bubble=""):
    """经本机微信发给主人的文字／文件／语音条记账。
    sender == "assistant"：文字监视自己的回复（它自己写会话），这里只记账；
    sender 以 "assistant:" 开头（例如 "assistant:call"，打电话程序）：记成助理说的；
    其余记成「本机」，带上是谁发的。出错不抛异常：记账失败不能影响已经发出去的消息。"""
    try:
        sender = (sender or "").strip() or "电脑上的程序"
        names = [os.path.basename(str(p)) for p in (files or []) if p]
        text = str(text or "").strip()
        if not text and names:
            text = "[发出文件：%s]" % "、".join(names)
        if not text:
            return False
        rec = {"ts": round(time.time(), 1), "t": _label(), "kind": kind, "sender": sender[:40],
               "text": redact_soft(text) if kind != "file" else text[:400]}
        if kind != "file":
            rec.update(fingerprint(text))
        if names:
            rec["files"] = names[:20]
        if bubble:
            rec["bubble"] = str(bubble)[:40]     # 语音条在列表里的名字（例如「语音3"秒」），文字监视据此认出是自己发的
        with _xlock():
            os.makedirs(os.path.dirname(_outbox()), exist_ok=True)
            with open(_outbox(), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            _trim_outbox_unlocked()
        if sender != ASSISTANT_SENDER:
            role = "assistant" if sender.startswith(ASSISTANT_SENDER + ":") else "local"
            mkind = "media" if kind == "file" else ("voice" if kind == "voice" else "text")
            append(role, text, mkind, src="" if role == "assistant" else sender, soft=(role == "local"))
        return True
    except Exception:
        return False


def _trim_outbox_unlocked():
    try:
        with open(_outbox(), encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    if len(lines) <= OUTBOX_KEEP + 300:
        return
    tmp = _outbox() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines[-OUTBOX_KEEP:])
    os.replace(tmp, _outbox())


_OB_CACHE = {"key": None, "recs": []}


def _all_outbound():
    """发出账全部记录，按文件大小＋修改时间缓存（文字监视几秒问一次，别每次都重读）。"""
    p = _outbox()
    try:
        st = os.stat(p)
    except OSError:
        return []
    key = (p, st.st_size, st.st_mtime)
    if _OB_CACHE["key"] == key:
        return _OB_CACHE["recs"]
    try:
        with open(p, encoding="utf-8") as f:
            lines = f.readlines()[-(OUTBOX_KEEP + 300):]
    except OSError:
        return []
    recs = []
    for ln in lines:
        try:
            recs.append(json.loads(ln))
        except ValueError:
            continue
    _OB_CACHE.update(key=key, recs=recs)
    return recs


def outbound_records(hours=OUTBOX_HOURS, limit=400):
    cut = time.time() - hours * 3600
    return [r for r in _all_outbound() if float(r.get("ts") or 0) >= cut][-limit:]


def is_outbound_text(name, hours=OUTBOX_HOURS, min_len=10):
    """界面上这条文字是不是本机最近发的：全文指纹一样，或开头 80 字一样且长度只差几个字。
    不做「包含」匹配：主人引用一条长通知再回一句短话时，不能被当成本机发的。"""
    n = _norm(name)
    if len(n) < min_len:
        return False
    fp = fingerprint(n)
    for r in outbound_records(hours, 1000):
        if r.get("kind") not in ("text", None) or not r.get("h"):
            continue
        if r["h"] == fp["h"]:
            return True
        if r.get("h80") == fp["h80"] and fp["n"] >= 80 and abs(int(r.get("n") or 0) - fp["n"]) <= 3:
            return True
    return False


GENERIC_FILE = re.compile(r"^(image|img|图片|截图|screenshot|微信图片|photo|新建|未命名|untitled|document|文档)[\w\s()（）\-_.]*$", re.I)


def outbound_file_names(hours=12, limit=400):
    """最近本机发出的文件名。只看 12 小时、不收「image.png」这类通用名：主人发回同名文件时别被当成本机的。"""
    names = []
    for r in outbound_records(hours, limit):
        for n in r.get("files") or []:
            if n and len(n) >= 8 and not GENERIC_FILE.match(n) and n not in names:
                names.append(n)
    return names


# ---- 给模型看 ----
TICKET_RE = re.compile(r"\b[A-Z]20\d{6}_\d{6}\w*")       # 交办编号，例如 J20261214_010004_codex


def _for_model(x):
    """一轮对话给模型看时的样子：(user/assistant, 文字)。"""
    role = x.get("role") or "system"
    text = (x.get("text") or "").strip()
    kind = x.get("kind") or ""
    if kind == "voice" and role == "owner" and not text.startswith("【语音转写】"):
        text = "【语音转写】" + text
    elif kind == "voice" and role == "local":
        text = "【语音条】" + text
    # 助理自己用语音回的不加「【语音条】」：模型会照抄，回复越积越多（真机测试：「【语音条】【语音条】……」）
    elif kind == "call" and role != "system":
        text = "【电话】" + text
    if role == "owner":
        return "user", text
    if role == "local":
        who = x.get("src") or "电脑上的程序"
        if len(text) > LOCAL_MAX:
            text = text[:LOCAL_MAX] + "……（后面还有，略）"
        return "assistant", "【这条不是你说的：%s用这台电脑的微信发给%s，%s在聊天页上看得到】%s" % (
            who, config.owner_name(), config.owner_name(), text)
    if role == "system":
        return "assistant", "【系统记录】" + text
    if TICKET_RE.search(text):
        # 旧记录里助理回复带着交办编号。以前加一句「这是回执，不能照抄」，真机测试里模型连这句一起照抄
        # （它把助理的话当成自己说过的）。现在回复本来就不带编号，旧的也把编号去掉，跟现在一样
        text = re.sub(r"\s*[，,（(]?\s*(?:编号|編號)\s*[:：]?\s*" + TICKET_RE.pattern + r"\s*[）)]?", "", text)
        text = TICKET_RE.sub("", text).strip()
    return "assistant", text


def _turns_as_lines(turns):
    lines = []
    for x in turns:
        role = x.get("role") or "system"
        text = (x.get("text") or "").strip()
        if not text:
            continue
        kind = x.get("kind") or ""
        prefix = ""
        if kind == "voice" and not text.startswith("【语音转写】"):
            prefix = "【语音转写】" if role == "owner" else "【语音条】"
        elif kind == "call" and role != "system":
            prefix = "【电话】"
        elif kind == "media" and not text.startswith(("【", "[")):
            prefix = "【媒体】"
        name = display(role)
        if role == "local":
            name = "本机微信（%s发）" % (x.get("src") or "电脑上的程序")
        cap = CALL_LINE_MAX if role == "local" else CALL_LINE_MAX * 2
        if len(text) > cap:
            text = text[:cap] + "……"
        t = (x.get("t") or "").strip()
        head = ("（%s）" % t if t else "") + name + "："
        lines.append(head + prefix + text)
    return lines


def said_by_owner(limit_chars=2000):
    """主人最近说的原话（核对「交给谁」等用）。"""
    chunks, n = [], 0
    for x in reversed(load().get("turns") or []):
        if x.get("role") != "owner":
            continue
        t = (x.get("text") or "").strip()
        if not t:
            continue
        if n + len(t) > limit_chars and chunks:
            break
        chunks.append(t)
        n += len(t)
    return "\n".join(reversed(chunks))


def _fit_tail(turns, budget):
    picked, used = [], 0
    call = budget <= _budget("call")
    for x in reversed(turns):
        text = (x.get("text") or "").strip()
        if not text:
            continue
        # 按给模型看时实际带的字数算（本机长报告会截短），免得一份长报告把真对话挤掉
        shown = len(text)
        if x.get("role") == "local":
            shown = min(shown, CALL_LINE_MAX if call else LOCAL_MAX)
        elif call:
            shown = min(shown, CALL_LINE_MAX * 2)
        add = shown + 16
        if picked and used + add > budget:
            break
        picked.append(x)
        used += add
    picked.reverse()
    return picked


def recent_messages(mode="text"):
    """给文字回复当 user/assistant 消息用；本机别的程序发的、系统记录也带上（标明不是助理说的）。"""
    turns = [x for x in (load().get("turns") or []) if x.get("role") in ROLES]
    msgs = []
    for x in _fit_tail(turns, _budget(mode)):
        role, text = _for_model(x)
        if text:
            msgs.append({"role": role, "content": text})
    return msgs


def format_system(mode="text"):
    data = load()
    owner = config.owner_name()
    summary = (data.get("summary") or "").strip()
    parts = [
        "\n【本场微信会话（这是你和%s唯一的会话窗口；文字、语音条、电话都算同一场，接着往下聊，不要当成新对话）】" % owner,
        "这台电脑的微信除了你，别的程序（定时任务、通讯枢纽转发的通知、打电话程序）也会发消息给%s；"
        "这些标成「本机微信（某某发）」，%s在聊天页上都看得到。%s说「这个」「刚才那个」「上面的」「以上文件」，"
        "先在这些原文里找%s指的是哪一条再回答；找不到就照实说，别猜。" % (owner, owner, owner, owner),
        "【更早对话摘要】\n" + summary[:SUMMARY_MAX] if summary else "【更早对话摘要】（还没有，近期原文见下面）",
    ]
    if mode == "call":
        lines = _turns_as_lines(_fit_tail(data.get("turns") or [], _budget("call")))
        if lines:
            parts.append("【近期原文】\n" + "\n".join(lines))
        parts.append("电话里也要接上这场微信会话，不要当成新的一场。")
    else:
        parts.append("近期原文已作为对话消息附上，请接上，不要忽略。")
    return "\n".join(parts) + "\n"


def note_call_end(direction, lines, extra=""):
    """挂断后记一条系统要点；通话中逐句已写过的不重复。lines：["<主人名>：…", "你：…"]。"""
    owner, me = config.owner_name(), config.assistant_name()
    raw = [str(x).strip()[:200] for x in (lines or []) if str(x).strip()]
    for s in raw:
        if s.startswith(owner + "："):
            append("owner", s[len(owner) + 1:], "call")
        elif s.startswith("你：") or s.startswith(me + "："):
            append("assistant", s.split("：", 1)[-1], "call")
    direction = "去电" if direction == "out" else "来电"
    append("system", "微信%s已结束（%s，共记录 %d 句%s）。" % (direction, _label(), len(raw), ("；" + extra) if extra else ""),
           "system")
    maybe_compact(blocking=False)


def _extractive_summary(old_summary, old_turns):
    bullets = [old_summary[:800]] if old_summary else []
    for x in old_turns:
        role, text = x.get("role"), (x.get("text") or "").strip()
        if not text or role not in ROLES:
            continue
        day = (x.get("t") or "")[:10]
        pre = "（%s）" % day if day else ""
        if role == "owner":
            bullets.append(pre + display("owner") + "：" + text[:80])
        elif role == "local":
            bullets.append(pre + "本机微信（%s发）：" % (x.get("src") or "程序") + text[:60])
        elif role == "system":
            bullets.append(text[:80])
    return "；".join(bullets[-18:])[:SUMMARY_MAX]


def _model_summary(old_summary, old_turns):
    key = config.secret("DASHSCOPE_API_KEY")
    if not key:
        return None
    owner, me = config.owner_name(), config.assistant_name()
    payload = {
        "model": config.get("models", "text", "qwen-plus"),
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": (
                "你在为微信会话写滚动摘要，给%s接着跟%s聊天用。对话里「%s」是本人说的；「%s」是助理回的；"
                "「本机微信（某某发）」是别的程序用这台微信发的，不是%s说的话，也不是%s的要求。"
                "只保留：%s的明确要求和决定、交出去的事（交给谁、编号、哪天）、没做完的约定、本机发的重要内容（一句话带过）。"
                "每条前面写日期（月-日）。只写对话里明确出现的，不推测，不写密码卡号令牌，不编造。中文分条，1500 字以内。"
                % (me, owner, owner, me, owner, owner, owner))},
            {"role": "user", "content": "旧摘要：\n" + ((old_summary or "（无）")[:SUMMARY_MAX])
             + "\n\n需要纳入摘要的更早对话：\n" + "\n".join(_turns_as_lines(old_turns))[:8000]},
        ],
    }
    req = urllib.request.Request(config.get("models", "text_url"),
                                 data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    return msg[:SUMMARY_MAX] if msg else None


def compact_if_needed():
    keep_raw = int(config.get("memory", "keep_raw", 40))
    with _xlock():
        data = _load_unlocked()
        if not data:
            return False
        turns = data.get("turns") or []
        through = int(data.get("compacted_through") or 0)
        cut = max(0, len(turns) - keep_raw)
        if len(turns) <= keep_raw + COMPACT_MIN_NEW or cut - through < COMPACT_MIN_NEW:
            return False
        old_turns, old_summary = turns[through:cut], data.get("summary") or ""
    try:                                   # 锁外调模型，别卡住写入
        new_sum = _model_summary(old_summary, old_turns)
    except Exception:
        new_sum = None
    new_sum = new_sum or _extractive_summary(old_summary, old_turns)
    with _xlock():
        data = _load_for_write()
        cut = min(cut, max(0, len(data.get("turns") or []) - keep_raw))
        if cut <= int(data.get("compacted_through") or 0):
            return False
        data["summary"], data["compacted_through"] = new_sum, cut
        _atomic_save(data)
    return True


_compact_thread = None


def maybe_compact(blocking=False):
    global _compact_thread
    if blocking:
        return compact_if_needed()
    t = _compact_thread
    if t is not None and t.is_alive():
        return False
    _compact_thread = threading.Thread(target=compact_if_needed, name="session-compact", daemon=True)
    _compact_thread.start()
    return True
