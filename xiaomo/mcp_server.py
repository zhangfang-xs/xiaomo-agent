# -*- coding: utf-8 -*-
"""小茉的 MCP 接口：让支持 MCP 的 AI（Claude Code、Codex、Cursor……）经小茉找到主人。

    python -m xiaomo.mcp_server          # 标准输入输出（stdio）方式，由 AI 客户端拉起

工具（都只发给小茉的主人，就是在用这个 AI 的人）：
  send_text      给主人发微信文字
  send_file      给主人发图片、文件（本机路径）
  send_voice     给主人发语音条（发不出去改发文字）
  call_owner     给主人打微信电话，让小茉把一段话讲给主人听
  status         小茉在不在、忙不忙（正在通话、正在发别的）
  recent_messages  主人和小茉最近的对话——默认关着，config.toml 里 [mcp] allow_read = true 才开

只是通讯枢纽（python -m xiaomo.hub.server）外面的一层：排队、通话中不抢微信、只发给主人这些规矩都在枢纽里，
这里不另写一套。枢纽没开就照实说没发。不给「派活」工具：免得 AI 之间经小茉互相派活、绕圈子。
协议（MCP 的 stdio 方式：一行一个 JSON-RPC 2.0 消息）是这里自己写的，只用标准库：官方 mcp 库在慢电脑上光加载就要
十几二十秒，WorkBuddy 这类客户端开任务时只等二三十秒，会连不上。不用另装任何东西。
"""
from __future__ import annotations

import inspect
import json
import sys
import threading
import typing

from . import __version__, config, memory
from .hub import client

INSTRUCTIONS = (
    "这些工具经用户自己的微信助理「{me}」联系用户本人（{owner}）：发微信、发文件、发语音条、打电话。"
    "只在用户要你通知他、或者有他必须马上知道的事（长任务办完、出错要他拿主意）时用，别刷屏。"
    "结果里写了「已发」「已开始拨号」才算发出去了；写了「没发」「排队」就照实告诉用户。"
)


def _sender(sender):
    return (str(sender or "").strip() or config.get("mcp", "sender") or "AI（经 MCP）")[:20]


def _say(code, j, done):
    """枢纽的回答 -> 给 AI 看的一句话。不把排队、没发说成发了。"""
    j = j if isinstance(j, dict) else {}
    if code == 0 and j.get("timeout"):
        return "不确定发没发：%s的通讯枢纽太久没回话，可能还在发。先别重发，过一会儿用 status 看看。" % config.assistant_name()
    if code == 0:
        return "没发：连不上%s的通讯枢纽（要先运行 python -m xiaomo.hub.server）。" % config.assistant_name()
    if code == 200 and j.get("ok"):
        return "%s（%s）" % (done, j.get("message") or "完成")
    if code == 202 or j.get("queued"):
        return "还没发：%s这会儿在忙（%s），已经排上队，空了就发。" % (config.assistant_name(), j.get("reason") or "忙")
    why = j.get("message") or j.get("reason") or j.get("error") or "HTTP %s" % code
    return "没发：%s" % why


def send_text(text: str, sender: str = "") -> str:
    """给用户本人发一条微信文字。"""
    text = (text or "").strip()
    if not text:
        return "没发：内容是空的。"
    code, j = client.request("POST", "/v1/message/text", {"text": text, "from": _sender(sender), "patient": True},
                             timeout=180)
    return _say(code, j, "已发")


def send_file(paths: list[str], caption: str = "", sender: str = "") -> str:
    """给用户本人发图片或文件（这台电脑上的完整路径，可以几个）。caption 是可选的附言。"""
    paths = [p for p in (paths or []) if str(p).strip()]
    if not paths:
        return "没发：没给文件路径。"
    code, j = client.request("POST", "/v1/message/file", {"paths": paths, "text": caption or "", "from": _sender(sender)},
                             timeout=300)
    return _say(code, j, "已发")


def send_voice(text: str, sender: str = "") -> str:
    """给用户本人发一条语音条（微信助理念出来）。发不出去会改发文字，结果里会写。"""
    text = (text or "").strip()
    if not text:
        return "没发：内容是空的。"
    code, j = client.request("POST", "/v1/message/voice", {"text": text, "from": _sender(sender), "fallback_text": True},
                             timeout=180)
    return _say(code, j, "已发")


def call_owner(text: str, topic: str = "") -> str:
    """给用户本人打微信电话，微信助理在电话里把 text 讲给用户听，用户也能接着问。只在真需要马上找到用户时用。"""
    text = (text or "").strip()
    if not text:
        return "没打：没说电话里要讲什么。"
    code, j = client.request("POST", "/v1/call", {"text": text, "topic": topic or "", "from": _sender("")}, timeout=60)
    return _say(code, j, "已开始拨号（接没接要等电话打完才知道）")


def status() -> str:
    """看微信助理在不在、忙不忙（正在通话、正在发别的消息）。"""
    code, j = client.request("GET", "/v1/status", timeout=15)
    if code == 0:
        return "%s的通讯枢纽没开（要先运行 python -m xiaomo.hub.server），现在发不了。" % config.assistant_name()
    if code != 200:
        return "查不到：HTTP %s" % code
    why = j.get("busy_reason")
    return "%s在线；%s；排队 %s 件。" % (config.assistant_name(), "正忙：%s" % why if why else "现在空闲", j.get("queue", 0))


def recent_messages(limit: int = 10) -> str:
    """用户本人和微信助理最近的对话（默认不开放：要在 config.toml 的 [mcp] 里写 allow_read = true）。"""
    if config.get("mcp", "allow_read") is not True:
        return "没开放：读聊天记录要主人在 config.toml 的 [mcp] 里写 allow_read = true。"
    n = max(1, min(int(limit or 10), 50))
    lines = []
    for t in (memory.load().get("turns") or [])[-n:]:
        who = {"owner": config.owner_name(), "assistant": config.assistant_name()}.get(t.get("role"), "记录")
        lines.append("%s %s：%s" % ((t.get("t") or "")[5:16], who, memory.redact(t.get("text") or "")[:300]))
    return "\n".join(lines) or "还没有对话。"


TOOLS = [send_text, send_file, send_voice, call_owner, status, recent_messages]


# ---------------- MCP 协议（stdio，一行一个 JSON-RPC 消息） ----------------

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")   # 认得的版本，新的在前
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _type_schema(tp):
    if typing.get_origin(tp) in (list, tuple):
        args = typing.get_args(tp)
        return {"type": "array", "items": _type_schema(args[0]) if args else {}}
    return {"type": _JSON_TYPES.get(tp, "string")}


def tool_schema(fn):
    """按函数签名生成 MCP 的 inputSchema：有默认值的参数是可选的。"""
    hints = typing.get_type_hints(fn)
    props, required = {}, []
    for name, p in inspect.signature(fn).parameters.items():
        props[name] = _type_schema(hints.get(name, str))
        if p.default is inspect.Parameter.empty:
            required.append(name)
    schema = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


def tool_list():
    return [{"name": fn.__name__, "description": (fn.__doc__ or "").strip(), "inputSchema": tool_schema(fn)}
            for fn in TOOLS]


def call_tool(name, args):
    """调一个工具 -> MCP 的 tools/call 结果。出错也照实写进结果（isError），不让客户端以为成功了。"""
    fn = {f.__name__: f for f in TOOLS}.get(name)
    if fn is None:
        return None
    args = args if isinstance(args, dict) else {}
    params = inspect.signature(fn).parameters
    missing = [k for k, p in params.items() if p.default is inspect.Parameter.empty and k not in args]
    if missing:
        return {"content": [{"type": "text", "text": "没办：缺参数 %s。" % "、".join(missing)}], "isError": True}
    try:
        text = fn(**{k: v for k, v in args.items() if k in params})
    except Exception as e:  # noqa: BLE001 —— 工具出错要告诉 AI，不能让整个服务退出
        return {"content": [{"type": "text", "text": "没办成：%s: %s" % (type(e).__name__, e)}], "isError": True}
    return {"content": [{"type": "text", "text": str(text)}], "isError": False}


def _error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(msg):
    """处理一条 JSON-RPC 消息，返回要回的消息；通知（没有 id）返回 None。"""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        if isinstance(msg, dict) and "method" not in msg and ("result" in msg or "error" in msg):
            return None                                  # 客户端回给我们的（我们不发请求），不理
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
    method, mid, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:
        return None                                      # 通知：initialized、cancelled 等，不用回
    if method == "initialize":
        want = params.get("protocolVersion")
        result = {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                  "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": "xiaomo", "version": __version__},
                  "instructions": INSTRUCTIONS.format(me=config.assistant_name(), owner=config.owner_name())}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        result = call_tool(params.get("name"), params.get("arguments"))
        if result is None:
            return _error(mid, -32602, "Unknown tool: %s" % params.get("name"))
    elif method in ("resources/list", "resources/templates/list", "prompts/list"):
        key = {"resources/list": "resources", "resources/templates/list": "resourceTemplates"}.get(method, "prompts")
        result = {key: []}
    elif method == "logging/setLevel":
        result = {}
    else:
        return _error(mid, -32601, "Method not found: %s" % method)
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(inp=None, out=None):
    """读 inp 一行一条，回到 out。工具调用放到线程里跑（发文件要等几分钟），期间照样回 ping。
    stdout 只能走协议：别的模块要是 print 了，改道到 stderr，免得把客户端搞乱。"""
    inp = inp or sys.stdin.buffer
    out = out or sys.stdout.buffer
    if out is getattr(sys.stdout, "buffer", None):
        sys.stdout = sys.stderr
    lock = threading.Lock()

    def send(reply):
        if reply is None:
            return
        data = (json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8")
        with lock:
            out.write(data)
            out.flush()

    def run(msg):
        if isinstance(msg, list):                        # 2025-03-26 版允许一次发一批
            replies = [r for r in (handle(m) for m in msg) if r is not None]
            send(replies or None)
        else:
            send(handle(msg))

    threads = []
    for raw in iter(inp.readline, b""):
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send(_error(None, -32700, "Parse error"))
            continue
        if isinstance(msg, dict) and msg.get("method") == "tools/call":
            t = threading.Thread(target=run, args=(msg,), daemon=True)
            t.start()
            threads.append(t)
        else:
            run(msg)
    for t in threads:                                    # 客户端关了输入：等手上的发完再走
        t.join(timeout=300)


def main():
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
