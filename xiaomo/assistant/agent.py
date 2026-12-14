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
        "若消息以【语音转写】开头，那是%s发来的语音条转成的文字，按他亲口说的理解，回复里不要提「转写」。"
        "对话里标「这条不是你说的」的，是别的程序用这台微信发给%s的，他在聊天页上看得到；"
        "他问「这个」「刚才那个」「上面的文件」时，就在这些消息里找，照原文回答，找不到就说没找到，别猜。"
        "说话简洁，不列条目。" % (me, owner, owner, owner, owner, owner)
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


def chat(messages, rounds=4, log=print):
    """-> (回复文字, [(工具名, 结果)…])。模型只写「已调用」没真调用时，提醒它重来一次。"""
    msgs, used, nudged = list(messages), [], False
    content = ""
    for _ in range(rounds + 1):
        data = post({"model": config.get("models", "text", "qwen-plus"), "messages": msgs,
                     "tools": tools.schemas(), "tool_choice": "auto", "temperature": 0.4})
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        calls = msg.get("tool_calls") or []
        content = (msg.get("content") or "").strip()
        if not calls:
            if FAKE_CALL_RE.search(content) and not nudged:
                nudged = True
                log("模型只写了「已调用」没真调用，让它重来：", content[:80])
                msgs += [{"role": "assistant", "content": content},
                         {"role": "user", "content": "（系统提示，不是%s说的）你刚才只是写了「已调用」，并没有真正调用工具。"
                          "请现在真正调用需要的工具，拿到结果再回答；回复里不要写「已调用」「正在查」。" % config.owner_name()}]
                continue
            if FAKE_CALL_RE.search(content):
                return "刚才那件我没办成（没调到工具），请再说一次。", used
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
             + tools.facts_prompt() + memory.format_system(mode)}]
    msgs += memory.recent_messages(mode)
    return msgs


def reply_to(text, log=print):
    """主人说了 text（已写进会话记忆之后调）。-> 要回的一句。模型连不上时返回保守的一句，不抛异常。"""
    if memory.is_reset_command(text):
        return memory.reset()
    try:
        out, _used = chat(build_messages("text"), log=log)
    except Exception as e:
        log("模型调用失败", type(e).__name__, str(e)[:160])
        return "文字这边暂时连不上对话模型，请稍后再发一次。"
    return out.strip() or "我这边没生成出回复，请再发一次。"
