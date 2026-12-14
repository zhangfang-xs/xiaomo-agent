# -*- coding: utf-8 -*-
"""给模型调用的工具：登记表 + 内置的几个。后面的阶段（打电话、派活）用 register() 加进来。

内置：
  get_time   现在几点（按配置的时区）
  remember   记住主人的一条偏好或事实（存 <state>/long_memory.json，回复时附进系统提示）
  forget     忘掉一条
"""
from __future__ import annotations

import json
import os
import time

from .. import config

TOOLS = {}            # name -> {"schema": {...}, "fn": callable(**args) -> str}


def register(name, description, parameters, fn):
    TOOLS[name] = {"fn": fn, "schema": {"type": "function", "function": {
        "name": name, "description": description, "parameters": parameters}}}


def schemas():
    """给模型的工具说明。说明里写的「主人」换成配置里的称呼：提示词用配置的称呼、工具说明却写死「主人」时，
    模型会以为是两个人（真机全流程测试抓到：明明点了名，它回「主人没点名交给谁」）。"""
    import json
    owner = json.dumps(config.owner_name(), ensure_ascii=False)[1:-1]
    raw = json.dumps([t["schema"] for t in TOOLS.values()], ensure_ascii=False)
    return json.loads(raw.replace("主人", owner))


def call(name, raw_args):
    """执行一个工具。-> (结果文字, 用时秒)。参数坏了、工具出错都返回说明，不抛异常。"""
    t0 = time.time()
    tool = TOOLS.get(name)
    if not tool:
        return "没有这个工具：%s" % name, 0.0
    try:
        args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else dict(raw_args or {})
    except ValueError:
        return "工具参数不是合法 JSON，没有执行。", 0.0
    try:
        return str(tool["fn"](**args)), time.time() - t0
    except TypeError as e:
        return "工具参数不对（%s），没有执行。" % e, time.time() - t0
    except Exception as e:
        return "工具出错（%s），没办成。" % type(e).__name__, time.time() - t0


# ---- 内置工具 ----
def get_time():
    lab = config.time_label()
    n = config.now()
    wd = "一二三四五六日"[n.weekday()]
    # 不把中文放进 strftime：英文系统的 Windows 上 Python 3.11 会报 UnicodeEncodeError
    return "%d年%02d月%02d日 %s，星期%s" % (n.year, n.month, n.day, n.strftime("%H:%M"), wd) + ((" " + lab) if lab else "")


def _mem_path():
    return config.state_path("long_memory.json")


def load_facts():
    try:
        with open(_mem_path(), encoding="utf-8") as f:
            data = json.load(f)
        return [x for x in data.get("facts", []) if isinstance(x, dict) and x.get("text")]
    except (OSError, ValueError, AttributeError):
        return []


def _save_facts(facts):
    p = _mem_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"facts": facts}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def remember(text=""):
    from ..memory import SECRET_RE
    text = " ".join(str(text or "").split())[:300]
    if not text:
        return "没有要记的内容。"
    if SECRET_RE.search(text):
        return "这条像密码、令牌、卡号之类，不记。"
    facts = load_facts()
    if any(f["text"] == text for f in facts):
        return "这条之前就记着了。"
    facts.append({"text": text, "t": config.now().strftime("%Y-%m-%d %H:%M")})
    _save_facts(facts[-200:])
    return "记住了：" + text


def forget(text=""):
    text = " ".join(str(text or "").split())
    facts = load_facts()
    keep = [f for f in facts if text not in f["text"]] if text else facts
    if len(keep) == len(facts):
        return "没找到要忘掉的那条。"
    _save_facts(keep)
    return "忘掉了 %d 条。" % (len(facts) - len(keep))


def _call_owner(text="", topic=""):
    from ..call import outbound
    return outbound.tool_call_owner(text, topic)


def agents_prompt():
    """登记过的智能体名单（含别名）放进提示词。不然主人说「让 cloud 查天气」时，模型不知道 cloud 是谁，
    自己答一句「查不到」就完了（真机测试抓到）。没登记任何智能体时返回空。"""
    try:
        from ..hub import registry as reg
        agents = reg.load_agents()["agents"]
    except Exception:
        return ""
    if not agents:
        return ""
    names = []
    for a in agents:
        als = [x for x in reg.aliases_of(a) if reg.lookup_key(x) != reg.lookup_key(a.get("name"))]
        names.append(a.get("name", "") + ("（也叫：%s）" % "、".join(als) if als else ""))
    owner = config.owner_name()
    return ("\n【能派活的智能体】%s。%s说「让某某……」「叫某某……」「交给某某……」时，某某和这里的名字或别名对得上"
            "（大小写不论；语音转写可能把名字听错，读音相近也算），就调用 dispatch_task 交给它办，"
            "不要自己回答，也不要说做不到。%s要查网上的信息、要在电脑上办事，却没说交给谁、你自己又没有能办的工具时，"
            "不要只回「查不到」：问一句要不要交给名单里的某一位（说出名字），%s答应了再派。\n"
            % ("；".join(names), owner, owner, owner))


def facts_prompt(limit=40):
    facts = load_facts()[-limit:]
    if not facts:
        return ""
    return "\n【%s让你长期记住的】\n" % config.owner_name() + "\n".join("- " + f["text"] for f in facts) + "\n"


register("get_time", "查现在的日期和时间。", {"type": "object", "properties": {}}, get_time)
register("remember", "主人明确让你记住某个偏好或事实时调用。不要把整段聊天记进来。",
         {"type": "object", "properties": {"text": {"type": "string", "description": "要记住的一句话"}},
          "required": ["text"]}, remember)
register("forget", "主人让你忘掉某条记住的事时调用。",
         {"type": "object", "properties": {"text": {"type": "string", "description": "那条里的关键词"}},
          "required": ["text"]}, forget)
register("call_owner", "主人明确要你打微信电话过去时才调用（例如「给我打个电话」）。别的情况不要打。",
         {"type": "object", "properties": {
             "text": {"type": "string", "description": "电话里要讲的内容；只是让你回个电话就写一句来意"},
             "topic": {"type": "string", "description": "一句话来意"}}}, _call_owner)


# ---- 派活（阶段 3）----
def _list_agents():
    from ..dispatch import jobs
    return jobs.agents_text()


def _dispatch(to="", task="", prompt="", callback=False):
    from ..dispatch import jobs
    return jobs.submit(to, task, prompt, bool(callback), via="助理")


def _task_status():
    from ..dispatch import jobs
    return jobs.status_text()


register("list_agents", "看现在连着哪些能派活的智能体。主人已经点名交给谁时不用先看，直接派。", {"type": "object", "properties": {}},
         _list_agents)
register("dispatch_task",
         "把主人交代的、要在电脑上动手的事交给主人点名的智能体（登记名或别名都行，不分大小写）。只有结果里写了「已交给」才能说交出去了；"
         "写了「没交出去」就照实告诉主人。主人这句话里没说交给谁时，先问一句交给哪一位，不要自己选。",
         {"type": "object", "properties": {
             "to": {"type": "string", "description": "交给谁（登记名或别名）"},
             "task": {"type": "string", "description": "一句话说清要办什么"},
             "prompt": {"type": "string", "description": "给对方的详细说明：要做到什么程度、有哪些限制、结果怎么交"},
             "callback": {"type": "boolean", "description": "主人要求办完打电话告知时为 true"}},
          "required": ["to", "task"]}, _dispatch)
register("task_status", "主人问交代的事办得怎么样了、某个智能体在忙什么、结果出来没有时调用。", {"type": "object", "properties": {}},
         _task_status)
