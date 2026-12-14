# -*- coding: utf-8 -*-
"""配置：所有路径、称呼、名字、模型都从这里取，代码里不写死。

读取顺序（后面的覆盖前面的）：
1. 本文件里的 DEFAULTS；
2. 配置文件 config.toml（位置：环境变量 XIAOMO_CONFIG，否则 <主目录>/config.toml）；
3. 密钥只从环境变量或 <主目录>/.env 读（例如 DASHSCOPE_API_KEY），不写进 config.toml。

主目录：环境变量 XIAOMO_HOME，否则是本包的上一级目录。运行状态（会话记忆、日志、令牌）都在 <主目录>/state/，
别把 state 传到网上，里面有聊天内容。
"""
from __future__ import annotations

import copy
import os
from datetime import datetime

try:
    import tomllib                     # Python 3.11+
except ModuleNotFoundError:            # pragma: no cover
    tomllib = None

DEFAULTS = {
    "owner": {
        "name": "主人",          # 助理怎么称呼你（提示词、记忆里都用它）
        "chat_title": "主人",    # 微信里和你的会话标题（就是你在助理微信号里的备注名）
    },
    "assistant": {
        "name": "小茉",          # 助理的名字
    },
    "time": {
        "zone": "Asia/Shanghai",  # 记录和说话用的时区
        "label": "北京时间",
    },
    "paths": {
        "state": "state",         # 相对主目录，也可写绝对路径
    },
    "hub": {
        "host": "127.0.0.1",
        "port": 8766,
    },
    "models": {
        "text": "qwen-plus",
        "text_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    },
    "memory": {
        "text_budget": 12000,     # 文字回复时带多少字的近期原文
        "call_budget": 2500,      # 电话里带多少字
        "keep_raw": 40,
        "max_turns": 2000,
    },
}

_CACHE = {"key": None, "conf": None}


def home():
    return os.path.abspath(os.environ.get("XIAOMO_HOME") or os.path.join(os.path.dirname(__file__), os.pardir))


def config_path():
    return os.environ.get("XIAOMO_CONFIG") or os.path.join(home(), "config.toml")


def _merge(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load(force=False):
    """返回合并后的配置（dict）。配置文件改了会自动重读。"""
    p = config_path()
    try:
        st = os.stat(p)
        key = (p, st.st_mtime, st.st_size)
    except OSError:
        key = (p, None, None)
    if not force and _CACHE["key"] == key and _CACHE["conf"] is not None:
        return _CACHE["conf"]
    conf = copy.deepcopy(DEFAULTS)
    if key[1] is not None:
        if tomllib is None:
            raise RuntimeError("需要 Python 3.11 以上才能读 config.toml")
        with open(p, "rb") as f:
            _merge(conf, tomllib.load(f))
    _CACHE.update(key=key, conf=conf)
    return conf


def get(section, name, default=None):
    return load().get(section, {}).get(name, default)


def owner_name():
    return get("owner", "name") or "主人"


def chat_title():
    return get("owner", "chat_title") or owner_name()


def assistant_name():
    return get("assistant", "name") or "小茉"


def state_dir():
    p = get("paths", "state") or "state"
    return p if os.path.isabs(p) else os.path.join(home(), p)


def state_path(*parts):
    return os.path.join(state_dir(), *parts)


def tz():
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    name = get("time", "zone") or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as e:   # Windows 自己没有时区库，要装 tzdata
        raise RuntimeError(f"找不到时区「{name}」：Windows 要先装 tzdata（pip install -r requirements.txt），"
                           "或检查 config.toml 里 [time] zone 的写法") from e


def time_label():
    return get("time", "label") or ""


def now():
    return datetime.now(tz())


def secret(name):
    """密钥：先看环境变量，再看 <主目录>/.env。找不到返回空字符串。不打印、不记日志。"""
    v = (os.environ.get(name) or "").strip()
    if v:
        return v
    try:
        with open(os.path.join(home(), ".env"), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, val = line.split("=", 1)
                if k.strip() == name:
                    return val.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""
