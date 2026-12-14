# -*- coding: utf-8 -*-
"""通讯枢纽：已连接智能体登记表和访问令牌。不打印令牌正文。

登记表 <state>/connected_agents.json，每位：
  name（登记名）、type（http＝向 endpoint POST；cli＝本机命令行）、endpoint、aliases（别名，
  语音转写常听错的叫法也可以放进来）、note（备注）、auth_header（可选，例如 "Authorization: Bearer xxx"，不对外显示）；
  cli 类型另有 preset（claude-code／codex／codex-full，见 dispatch/presets.py）或 command（命令列表，可用 {workdir} {out_file}）。
一开始是空的：用 `python -m xiaomo.hub.client register ...` 或 POST /v1/agents 登记。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile

from .. import config

TYPES = ("http", "cli")
_PARTICLES = "的地得了啊呀吗呢吧嘛哇哟噢喔哦呵"     # 口语尾巴：「某某的」「某某啊」

# 测试可以直接改；None＝跟着配置里的 state 目录走
TOKEN_FILE = None
AGENTS_FILE = None


def token_file():
    return TOKEN_FILE or config.state_path("hub_token.txt")


def agents_file():
    return AGENTS_FILE or config.state_path("connected_agents.json")


def ensure_token():
    """没有令牌就生成一个。只返回路径，不返回令牌正文。"""
    p = token_file()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if not os.path.isfile(p) or os.path.getsize(p) < 8:
        with open(p, "w", encoding="utf-8") as f:
            f.write(secrets.token_urlsafe(32))
    return p


def read_token():
    with open(ensure_token(), encoding="utf-8") as f:
        return (f.read() or "").strip()


def _atomic_write(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="hub_", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def load_agents():
    try:
        with open(agents_file(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
        data = {"agents": []}
    return data


def save_agents(data):
    data = dict(data or {})
    data["updated"] = config.now().strftime("%Y-%m-%d %H:%M:%S")
    data["agents"] = list(data.get("agents") or [])
    _atomic_write(agents_file(), json.dumps(data, ensure_ascii=False, indent=2))
    return data


def _norm(s):
    return re.sub(r"\s+", "", (s or "").strip().lower().replace("　", ""))


def lookup_key(s):
    """查找用：不分大小写、去空白和末尾语气词。"""
    k = _norm(s)
    stripped = k.rstrip(_PARTICLES)
    return stripped if len(stripped) >= 2 else k


def aliases_of(agent):
    """登记的别名＋名字＋预设自带的别名（比如 claude-code 自带 cloud、克劳德：语音转写常这样听错）。"""
    out, seen = [], set()
    preset_aliases = []
    if agent.get("preset"):
        from ..dispatch.presets import PRESETS
        preset_aliases = list((PRESETS.get(agent["preset"]) or {}).get("aliases") or [])
    for a in list(agent.get("aliases") or []) + [agent.get("name") or ""] + preset_aliases:
        k = _norm(a)
        if k and k not in seen:
            seen.add(k)
            out.append(a)
    return out


def display_aliases(agent, limit=6):
    name_keys = {_norm(agent.get("name")), lookup_key(agent.get("name"))}
    out, seen = [], set(name_keys)
    for a in agent.get("aliases") or []:
        k = lookup_key(a)
        if k and k not in seen:
            seen.add(k)
            out.append(a)
        if len(out) >= limit:
            break
    return out


def list_agents(public=True):
    """public=True 时不带 auth_header。"""
    rows = []
    for a in load_agents()["agents"]:
        rec = {"name": a.get("name") or "", "type": a.get("type") or "", "endpoint": a.get("endpoint") or "",
               "aliases": aliases_of(a), "note": a.get("note") or ""}
        if a.get("preset"):
            rec["preset"] = a["preset"]
        if not public and a.get("auth_header"):
            rec["has_auth"] = True
        rows.append(rec)
    return rows


def list_names():
    return [a["name"] for a in list_agents() if a.get("name")]


def find_agent(name):
    n = lookup_key(name)
    if not n:
        return None
    agents = load_agents()["agents"]
    for a in agents:
        if lookup_key(a.get("name")) == n:
            return a
    for a in agents:
        for al in aliases_of(a):
            ak = lookup_key(al)
            if n == ak or (len(n) >= 2 and len(ak) >= 2 and (n in ak or ak in n)):
                return a
    return None


def upsert_agent(name, typ, endpoint="", aliases=None, note="", auth_header=None, preset="", command=None):
    name = (name or "").strip()
    typ = (typ or "").strip().lower()
    if typ in ("http_post", "webhook", "generic"):
        typ = "http"
    if not name or not typ:
        raise ValueError("需要 name 和 type")
    if typ not in TYPES:
        raise ValueError("type 只能是 " + " / ".join(TYPES))
    if typ == "http" and not (endpoint or "").strip():
        raise ValueError("http 类型要给 endpoint")
    if typ == "cli":
        from ..dispatch.presets import PRESETS
        if preset and preset not in PRESETS:
            raise ValueError("preset 只能是 " + " / ".join(PRESETS))
        if not preset and not command:
            raise ValueError("cli 类型要给 preset（%s）或 command" % " / ".join(PRESETS))
        if command is not None and (not isinstance(command, list) or not all(isinstance(x, str) for x in command)):
            raise ValueError("command 要是字符串列表")
    data = load_agents()
    rec = {"name": name, "type": typ, "endpoint": (endpoint or "").strip(),
           "aliases": [str(a) for a in (aliases or []) if str(a).strip()], "note": note or ""}
    if auth_header:
        rec["auth_header"] = auth_header
    if typ == "cli":
        if preset:
            rec["preset"] = preset
        if command:
            rec["command"] = list(command)
    agents = data["agents"]
    for i, a in enumerate(agents):
        if _norm(a.get("name")) == _norm(name):
            if not rec.get("auth_header") and a.get("auth_header"):
                rec["auth_header"] = a["auth_header"]
            agents[i] = rec
            break
    else:
        agents.append(rec)
    save_agents(data)
    return find_agent(name)


def remove_agent(name):
    data = load_agents()
    before = data["agents"]
    after = [a for a in before if _norm(a.get("name")) != _norm(name)]
    if len(after) == len(before):
        return False
    data["agents"] = after
    save_agents(data)
    return True


def mentioned_in(text, agent):
    s = _norm(text)
    return bool(s) and any(_norm(a) and _norm(a) in s for a in aliases_of(agent))
