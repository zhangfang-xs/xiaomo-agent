# -*- coding: utf-8 -*-
"""设置页读写：只许改白名单里的项；改 config.toml 时只动那一行（注释、别的设置原样留着）；密钥写进 .env。

config.py 发现 config.toml 改了会自动重读，所以模型、音色、回复方式这些改完下一条消息就生效，不用重启。
密钥不进日志、不回传给页面，只说「填了没有」。
"""
from __future__ import annotations

import json
import os
import re
import shutil

from .. import config

KEY_NAME = "DASHSCOPE_API_KEY"

# 文字回复可选的模型（百炼兼容接口的名字）；也可以填别的
MODELS = [
    {"id": "qwen-plus", "label": "qwen-plus：效果和速度均衡（推荐）"},
    {"id": "qwen-max", "label": "qwen-max：最聪明，慢一点、贵一点"},
    {"id": "qwen-flash", "label": "qwen-flash：最快最省"},
]

REPLY_MODES = {"auto": "你发语音就用语音回，发文字就用文字回",
               "text": "总是用文字回", "voice": "总是用语音条回"}

# 设置页能改的项：(节, 键) -> (类型, 默认值, 说明)
FIELDS = {
    ("owner", "name"): ("text", "主人", "助理怎么称呼你"),
    ("owner", "chat_title"): ("text", "主人", "你在助理微信号里的备注名（会话标题，要一模一样）"),
    ("assistant", "name"): ("text", "小茉", "助理的名字"),
    ("models", "text"): ("model", "qwen-plus", "文字回复用的模型"),
    ("voice", "reply"): ("choice", "auto", "用语音还是文字回复"),
    ("voice", "voice"): ("voice", "longanlingxin", "语音条和电话的音色"),
    ("call", "auto_answer"): ("bool", True, "自动接你打来的微信语音电话"),
    ("call", "prompt"): ("longtext", "", "想给电话里的助理加的要求"),
}
MAX_LEN = {"text": 40, "longtext": 300}
NAME_RE = re.compile(r"^[^\W_][\w. -]{0,63}$")      # 模型名、音色名：字母（含 Eliška 这种带变音的）、数字、. _ - 空格


def voices():
    with open(os.path.join(os.path.dirname(__file__), "voices.json"), encoding="utf-8") as f:
        return json.load(f)


def values():
    """当前生效的值（配置文件 ＋ 默认值），给页面显示。"""
    conf = config.load(force=True)
    out = {}
    for (sec, key), (_kind, default, _label) in FIELDS.items():
        out["%s.%s" % (sec, key)] = conf.get(sec, {}).get(key, default)
    return out


def check(field, value):
    """检查一项改动。-> (规整后的值, 错误说明或 None)"""
    sec, _, key = field.partition(".")
    spec = FIELDS.get((sec, key))
    if not spec:
        return None, "这一项不能在设置页改：%s" % field
    kind = spec[0]
    if kind == "bool":
        if isinstance(value, bool):
            return value, None
        return None, "要选「是」或「否」"
    value = ("" if value is None else str(value)).strip()
    if kind == "choice":
        return (value, None) if value in REPLY_MODES else (None, "回复方式只能是 auto、text、voice")
    if kind in ("model", "voice"):
        return (value, None) if NAME_RE.match(value) else (None, "名字只能用字母、数字和 . _ - 空格")
    if "\n" in value and kind == "text":
        return None, "不能换行"
    if kind == "text" and not value:
        return None, "不能空着"
    if len(value) > MAX_LEN[kind]:
        return None, "太长了（最多 %d 个字）" % MAX_LEN[kind]
    return value, None


def toml_literal(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)     # JSON 字符串也是合法的 TOML 基本字符串


_SECTION_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")


def set_toml_value(text, section, key, value):
    """在 TOML 文本里把 [section] 下的 key 改成 value，只动那一行，行尾注释保留；没有就加上。"""
    lines = text.splitlines(keepends=True)
    lit = toml_literal(value)
    key_re = re.compile(r"^(\s*)" + re.escape(key) + r"(\s*=\s*)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^#\r\n]*?)(\s*#.*)?(\r?\n)?$")
    start = end = None
    for i, line in enumerate(lines):
        m = _SECTION_RE.match(line)
        if m:
            if start is not None:
                end = i
                break
            if m.group(1).strip() == section:
                start = i
    if start is None:
        sep = "" if not text or text.endswith("\n") else "\n"
        return text + "%s\n[%s]\n%s = %s\n" % (sep, section, key, lit)
    end = len(lines) if end is None else end
    for i in range(start + 1, end):
        m = key_re.match(lines[i])
        if m:
            lines[i] = "%s%s%s%s%s%s" % (m.group(1), key, m.group(2), lit, m.group(4) or "", m.group(5) or "")
            return "".join(lines)
    last = start                                      # 加在这一节最后一个非空行后面
    for i in range(start + 1, end):
        if lines[i].strip():
            last = i
    nl = "\r\n" if lines[start].endswith("\r\n") else "\n"
    if not lines[last].endswith(("\n", "\r\n")):
        lines[last] += nl
    lines.insert(last + 1, "%s = %s%s" % (key, lit, nl))
    return "".join(lines)


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def ensure_config_file():
    """没有 config.toml 就从 config.example.toml 复制一份（都没有就建个空的）。"""
    p = config.config_path()
    if not os.path.exists(p):
        example = os.path.join(config.home(), "config.example.toml")
        if os.path.exists(example):
            shutil.copyfile(example, p)
        else:
            _atomic_write(p, "")
    return p


def update(changes):
    """changes: {"owner.name": "老板", ...}。全部检查通过才写。-> (新的值, 错误 {项: 说明})"""
    clean, errors = {}, {}
    for field, value in (changes or {}).items():
        v, err = check(field, value)
        if err:
            errors[field] = err
        else:
            clean[field] = v
    if errors:
        return values(), errors
    if clean:
        p = ensure_config_file()
        with open(p, encoding="utf-8") as f:
            text = f.read()
        for field, v in clean.items():
            sec, _, key = field.partition(".")
            text = set_toml_value(text, sec, key, v)
        _atomic_write(p, text)
    return values(), {}


# ---- 密钥 ----
def env_path():
    return os.path.join(config.home(), ".env")


def key_status():
    """-> "env"（环境变量里有）、"file"（.env 里有）或 ""（没填）。不返回密钥本身。"""
    if (os.environ.get(KEY_NAME) or "").strip():
        return "env"
    try:
        with open(env_path(), encoding="utf-8") as f:
            for line in f:
                k, sep, v = line.strip().partition("=")
                if sep and k.strip() == KEY_NAME and v.strip().strip('"').strip("'"):
                    return "file"
    except OSError:
        pass
    return ""


def set_key(value):
    """把百炼密钥写进 .env（只改这一行，别的行原样留着）。-> 错误说明或 None"""
    value = (value or "").strip()
    if not value:
        return "密钥不能空着"
    if re.search(r"\s|[\"'#]", value) or not 10 <= len(value) <= 200:
        return "这不像百炼的 API Key（不能有空格、引号，长度 10～200）"
    p = env_path()
    lines = []
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            lines = f.read().splitlines()
    for i, line in enumerate(lines):
        if line.strip().partition("=")[0].strip() == KEY_NAME and not line.strip().startswith("#"):
            lines[i] = "%s=%s" % (KEY_NAME, value)
            break
    else:
        lines.append("%s=%s" % (KEY_NAME, value))
    _atomic_write(p, "\n".join(lines) + "\n")
    return None
