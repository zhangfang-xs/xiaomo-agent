# -*- coding: utf-8 -*-
"""通讯枢纽本机客户端：别的程序、脚本用它请助理发消息、发文件、登记智能体。令牌从 <state>/hub_token.txt 读，不打印。

    python -m xiaomo.hub.client health
    python -m xiaomo.hub.client text "要发给主人的话" [--from 我的程序]
    python -m xiaomo.hub.client file 报告.pdf [--text "附言"]
    python -m xiaomo.hub.client register --name 某智能体 --type http --endpoint http://127.0.0.1:9000/task --alias 别名
    python -m xiaomo.hub.client register --name Claude --type cli --preset claude-code --alias 克劳德
    python -m xiaomo.hub.client dispatch --to Claude --task "把桌面上的报表汇总一下" [--callback]
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from .. import config
from . import registry as reg


def base_url():
    return "http://%s:%s" % (config.get("hub", "host", "127.0.0.1"), config.get("hub", "port", 8766))


def request(method, path, body=None, auth=True, timeout=60):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if auth:
        headers["Authorization"] = "Bearer " + reg.read_token()
    req = urllib.request.Request(base_url() + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw) if raw else {"ok": False, "error": "HTTP %s" % e.code}
        except ValueError:
            return e.code, {"ok": False, "error": "HTTP %s" % e.code}
    except (TimeoutError, socket.timeout) as e:
        return 0, _timed_out(timeout, e)
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            return 0, _timed_out(timeout, e.reason)
        return 0, {"ok": False, "error": "连不上枢纽（%s）。先运行 python -m xiaomo.hub.server" % type(e.reason).__name__}
    except (ConnectionError, OSError) as e:
        return 0, {"ok": False, "error": "和枢纽的连接断了（%s）" % type(e).__name__}


def _timed_out(timeout, e):
    """等太久没回话不等于没发：枢纽可能还在发（语音条要四五十秒）。照实说不确定，别让人马上重发。"""
    return {"ok": False, "timeout": True,
            "error": "等了 %d 秒枢纽还没回话（%s）：可能还在发，也可能没发成。先看 %s 再决定要不要重发"
                     % (timeout, type(e).__name__, os.path.join(config.state_path("logs"), "hub.server.log"))}


def _print(code, obj):
    print(json.dumps({"http": code, **(obj if isinstance(obj, dict) else {"data": obj})}, ensure_ascii=False, indent=2))
    return 0 if (isinstance(obj, dict) and obj.get("ok")) or code in (200, 202) else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m xiaomo.hub.client", description="通讯枢纽客户端（令牌不在此打印）")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health", help="健康检查（不要令牌）")
    sub.add_parser("status", help="忙闲与队列")
    sub.add_parser("agents", help="列出已登记的智能体")
    r = sub.add_parser("register", help="登记或更新一个智能体")
    r.add_argument("--name", required=True)
    r.add_argument("--type", required=True, choices=list(reg.TYPES))
    r.add_argument("--endpoint", default="")
    r.add_argument("--note", default="")
    r.add_argument("--alias", action="append", default=[], help="可写多次")
    r.add_argument("--preset", default="", help="cli 类型：claude-code / codex / codex-full")
    r.add_argument("--command", default="", help='cli 类型自定义命令，JSON 列表，例如 ["mytool", "--run", "{workdir}"]')
    u = sub.add_parser("unregister", help="注销一个智能体")
    u.add_argument("--name", required=True)
    for name, helptext in (("text", "给主人发微信文字"), ("voice", "给主人发语音条（发不出去改发文字）")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("text")
        s.add_argument("--from", dest="sender", default="", help="谁请发的（记进会话记忆）")
    c = sub.add_parser("call", help="给主人打微信电话，让助理讲一段话")
    c.add_argument("--topic", default="")
    c.add_argument("--text", default="", help="电话里要讲的内容")
    c.add_argument("--script", default="", help="同 --text（旧写法）")
    d = sub.add_parser("dispatch", help="向已登记智能体派活，办完在微信里回报")
    d.add_argument("--to", required=True)
    d.add_argument("--task", required=True)
    d.add_argument("--prompt", default="")
    d.add_argument("--callback", action="store_true")
    f = sub.add_parser("file", help="给主人发图片或文件（本机路径）")
    f.add_argument("paths", nargs="+")
    f.add_argument("--text", default="", help="可选附言")
    f.add_argument("--from", dest="sender", default="")
    loc = sub.add_parser("location", help="把位置当文字发给主人（不是原生位置消息）")
    for k in ("name", "address", "lat", "lng", "image"):
        loc.add_argument("--" + k, default="")
    a = p.parse_args(argv)

    if a.cmd == "health":
        return _print(*request("GET", "/health", auth=False))
    if a.cmd == "status":
        return _print(*request("GET", "/v1/status"))
    if a.cmd == "agents":
        return _print(*request("GET", "/v1/agents"))
    if a.cmd == "register":
        body = {"name": a.name, "type": a.type, "endpoint": a.endpoint, "note": a.note, "aliases": a.alias,
                "preset": a.preset}
        if a.command:
            try:
                body["command"] = json.loads(a.command)
            except ValueError:
                print("--command 要是 JSON 列表")
                return 2
        return _print(*request("POST", "/v1/agents", body))
    if a.cmd == "unregister":
        return _print(*request("DELETE", "/v1/agents/" + urllib.parse.quote(a.name)))
    if a.cmd in ("text", "voice"):     # 语音条要合成、切声卡、按住发送，四五十秒很正常
        return _print(*request("POST", "/v1/message/" + a.cmd, {"text": a.text, "from": a.sender},
                               timeout=300 if a.cmd == "voice" else 180))
    if a.cmd == "call":
        return _print(*request("POST", "/v1/call", {"topic": a.topic, "text": a.text or a.script}))
    if a.cmd == "dispatch":
        return _print(*request("POST", "/v1/dispatch", {"to": a.to, "task": a.task, "prompt": a.prompt,
                                                        "callback": bool(a.callback)}))
    if a.cmd == "file":
        return _print(*request("POST", "/v1/message/file", {"paths": a.paths, "text": a.text, "from": a.sender},
                               timeout=300))
    if a.cmd == "location":
        return _print(*request("POST", "/v1/message/location", {"name": a.name, "address": a.address, "lat": a.lat,
                                                                "lng": a.lng, "image": a.image}))
    return 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main() or 0)
