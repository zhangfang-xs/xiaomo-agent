# -*- coding: utf-8 -*-
"""文字回复：把主人这一轮的话 + 会话记忆交给大模型（百炼兼容接口，可调工具），得到要回的一句。

不碰微信界面：发不发、怎么发由 watcher 管。这样整段逻辑能用假模型测试。
"""
from __future__ import annotations

import json
import re
import urllib.request

from .. import config, memory
from . import tools


def prompt():
    owner, me = config.owner_name(), config.assistant_name()
    return (
        "你叫%s，是%s的助理。现在是在微信里用文字和%s说话。只用简短中文回复，一般一两句，不要每句都叫称呼。"
        "能用工具就用工具，工具没有或查不到就直说，不编。"
        "没真正调用工具，绝不能说「我这就去做」「已经办好了」「已经记下了」。回复里也不要写「已调用某工具」这类字。"
        "%s让你记住偏好时调用 remember；不要把整段聊天记进长期记忆。"
        "若消息以【语音转写】开头，那是%s发来的语音条转成的文字，按%s亲口说的理解，回复里不要提「转写」。"
        "对话里标「这条不是你说的」的，是别的程序用这台微信发给%s的，%s在聊天页上已经看到了：不要转述、复述或念给%s听，"
        "要提就一句话带过（例如「结果已经发给你了」）；"
        "%s问「这个」「刚才那个」「上面的文件」时，就在这些消息里找，照原文回答，找不到就说没找到，别猜。"
        "交出去的事，只有智能体办完后发来的「【某某 办完了】」那条才是结果；你自己绝不写这种话，也不替它说办得怎样。"
        "说话简洁，不列条目。" % (me, owner, owner, owner, owner, owner, owner, owner, owner, owner)
    )


class ModelError(RuntimeError):
    pass


def post(body, timeout=60):
    """调一次大模型。测试可以换掉这个函数。"""
    key = config.secret("DASHSCOPE_API_KEY")
    if not key:
        raise ModelError("没有配置 DASHSCOPE_API_KEY（写在 .env 里）")
    req = urllib.request.Request(config.get("models", "text_url"),
                                 data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


FAKE_CALL_RE = re.compile(r"【\s*([a-z_]{3,40})\s*】\s*(已|正在|将)?\s*调用|已调用\s*([a-z_]{3,40})|(已|正在)调用(工具|知识库)")

# 说「已经办了」就必须这一轮真调过对应的工具。真机全流程测试抓到：模型照着会话里上一次的回复，
# 没调 dispatch_task 就回「已交给 Claude，编号 J…」（编号是编的），没调 remember 就回「已记住」。
CLAIMS = [
    (re.compile(r"已(?:经)?(?:交给|交給|交由|派给|派給|转交|轉交)|编号\s*J\d{8}|編號\s*J\d{8}"),
     ("dispatch_task", "task_status"), "交出去"),
    (re.compile(r"已(?:经|經)?(?:帮你|幫你)?(?:记住|记下|记好|記住|記下|記好)"), ("remember",), "记下"),
    (re.compile(r"已(?:经|經)?(?:帮你|幫你)?(?:忘掉|忘了那条|删掉那条|刪掉那條)"), ("forget",), "忘掉"),
    (re.compile(r"已(?:经|經)?(?:开始|開始)?(?:拨号|撥號|拨打|撥打|给你打|給你打)"), ("call_owner",), "打电话"),
    # 「【某某 办完了】」只能是派活程序办完后发来的；模型自己写就是替智能体编结果
    # （真机测试抓到：派出去 12 秒就回「【Claude 办完了】SVG 已转成 PNG……」）
    (re.compile(r"【[^】]{1,40}(?:办完了|辦完了|没办成|沒辦成)】"), (), "办完（那是智能体办完后才会发来的）"),
    # 光说「正在查／我这就去办」却什么工具都没调：这一轮结束就没人再管了（真机测试：问「Claude 在忙什么」只回「正在查。」）
    (re.compile(r"^(?:好的?[，,。]?\s*)?(?:正在|我(?:这就|这|马上|现在)?(?:去|帮你)|马上(?:去)?|稍等|等我)(?:查|看|问|办|处理|找|确认)"),
     ("*",), "查（只说了正在查，没真去查）"),
]


TICKET_RE = re.compile(r"J\d{8}_\d{6}_[\w-]+")


def cites_real_job(content):
    """回复里提到的交办编号是真有的（以前真交过）：说「已经交给它了」不算编的。
    真机测试：主人问「怎么没回我」，模型引用了真的旧回执，被当成编的，最后回了句「其实还没交出去」——那才是假话。"""
    try:
        from ..dispatch import jobs
        return any(jobs.load(t) for t in TICKET_RE.findall(content or ""))
    except Exception:
        return False


def unbacked_claim(content, used_names):
    """回复里说「已经…」了、这一轮却没调过对应工具 -> 说的是哪件事（「交出去」等）；没有返回 None。"""
    for rx, need, what in CLAIMS:
        backed = bool(used_names) if need == ("*",) else any(n in used_names for n in need)
        if rx.search((content or "").strip()) and not backed:
            return what
    return None


def chat(messages, rounds=4, log=print):
    """-> (回复文字, [(工具名, 结果)…])。模型只写「已调用」没真调用时，提醒它重来一次。"""
    msgs, used, nudged = list(messages), [], False
    content, choice = "", "auto"
    for _ in range(rounds + 1):
        body = {"model": config.get("models", "text", "qwen-plus"), "messages": msgs,
                "tools": tools.schemas(), "tool_choice": choice, "temperature": 0.4}
        try:
            data = post(body)
        except Exception:
            if choice == "auto":
                raise
            log("模型服务不认 tool_choice=required，按 auto 重来")
            data = post(dict(body, tool_choice="auto"))
        choice = "auto"
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        calls = msg.get("tool_calls") or []
        content = (msg.get("content") or "").strip()
        if not calls:
            fake = bool(FAKE_CALL_RE.search(content))
            claim = unbacked_claim(content, {n for n, _ in used})
            if claim == "交出去" and cites_real_job(content):
                claim = None
            if (fake or claim) and not nudged:
                nudged = True
                log("模型说办了却没真调工具，让它重来：", content[:80])
                hint = ("你刚才只是写了「已调用」，并没有真正调用工具。" if fake else
                        "你刚才说已经%s了，但这一轮并没有调用对应的工具，这件事其实还没办。" % claim)
                msgs += [{"role": "assistant", "content": content},
                         {"role": "user", "content": "（系统提示，不是%s说的）%s请现在真正调用需要的工具，拿到结果再回答；"
                          "如果是以前就办过的，就说以前办过，不要说成刚办的；回复里不要写「已调用」「正在查」。"
                          % (config.owner_name(), hint)}]
                # 光提醒不够：真机测试里模型照着会话里的旧回执又抄了一遍。重来这一次必须调一个工具
                # （required 不指定哪个：真是以前办过的，它可以去调 task_status 查，不会重复派活）
                choice = "required"
                continue
            if fake or claim:
                if claim and claim.startswith("办完"):
                    return "交出去的事还在办，办完它会直接把结果发给你。", used
                if claim and claim.startswith("查（"):
                    return "这个我刚才没真去查，你再问我一次吧。", used
                return "刚才那件我其实还没%s（没调到工具），请再说一次。" % (claim or "办成"), used
            return content, used
        msgs.append({"role": "assistant", "content": content, "tool_calls": calls})
        for tc in calls:
            fn = ((tc.get("function") or {}).get("name") or "").strip()
            result, dt = tools.call(fn, (tc.get("function") or {}).get("arguments") or "{}")
            log("工具 %s 用时 %dms 结果=%s" % (fn, dt * 1000, str(result)[:160]))
            used.append((fn, result))
            msgs.append({"role": "tool", "tool_call_id": tc.get("id") or "", "content": str(result)})
    return content or "这一轮还没办完，请再发一次。", used


def build_messages(mode="text"):
    msgs = [{"role": "system", "content": prompt() + " 现在是" + tools.get_time() + "。"
             + tools.facts_prompt() + tools.agents_prompt() + memory.format_system(mode)}]
    msgs += memory.recent_messages(mode)
    return msgs


# 给模型看的记号（不是要说的话）：模型偶尔照抄到回复开头（真机测试：「【这条不是你说的：通讯枢纽……】」整段念了出来）
LABEL_RE = re.compile(r"^(?:\s*【(?:语音条|语音转写|电话|系统记录|这条不是你说的[^】]*|这是当时交办成功[^】]*)】)+")


def clean_reply(text):
    """去掉模型照抄的开头标签（「【语音条】」这类是给它看的记号，不是要说的话）和交办编号（主人说不用报）。"""
    t = LABEL_RE.sub("", text or "").strip()
    t = re.sub(r"[，,（(]?\s*编号\s*J\d{8}_\d{6}_[\w-]+\s*[）)]?", "", t)
    return t.strip()


def reply_to(text, log=print):
    """主人说了 text（已写进会话记忆之后调）。-> 要回的一句。模型连不上时返回保守的一句，不抛异常。"""
    if memory.is_reset_command(text):
        return memory.reset()
    try:
        out, _used = chat(build_messages("text"), log=log)
    except Exception as e:
        log("模型调用失败", type(e).__name__, str(e)[:160])
        return "文字这边暂时连不上对话模型，请稍后再发一次。"
    return clean_reply(out) or "我这边没生成出回复，请再发一次。"
