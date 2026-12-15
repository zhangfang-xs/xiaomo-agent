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
需要另装：pip install -r requirements-mcp.txt
"""
from __future__ import annotations

from . import config, memory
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


def build_server():
    try:
        from mcp.server.mcpserver import MCPServer          # mcp 2.x
    except ImportError:
        from mcp.server.fastmcp import FastMCP as MCPServer  # mcp 1.x
    me, owner = config.assistant_name(), config.owner_name()
    server = MCPServer(name="xiaomo", instructions=INSTRUCTIONS.format(me=me, owner=owner))
    for fn in TOOLS:
        server.tool(name=fn.__name__, description=(fn.__doc__ or "").strip())(fn)
    return server


def main():
    try:
        server = build_server()
    except ImportError:
        import sys
        sys.stderr.write("没装 MCP 库：pip install -r requirements-mcp.txt\n")
        return 2
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
