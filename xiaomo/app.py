# -*- coding: utf-8 -*-
"""桌面上的「小茉」图标就是运行它（pythonw -m xiaomo.app，没有黑窗口）：

1. 通讯枢纽没在跑就起来（设置页靠它）；
2. 配置文件和百炼密钥都有了，就把文字助理和电话也起来（已经在跑的不动）；
3. 用默认浏览器打开设置页，网址后面带上本机通行码（页面读到就从地址栏抹掉）。

    python -m xiaomo.app                 照上面做
    python -m xiaomo.app --settings-only 只开设置页，不起文字和电话
    python -m xiaomo.app --no-browser    不开浏览器（自动启动时用）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
import webbrowser

from . import config


def notify(text, error=False):
    """pythonw 没有控制台：出错时弹个 Windows 提示框；有控制台就打印。"""
    if sys.stdout is not None and not error:
        print(text)
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, config.assistant_name(), 0x10 if error else 0x40)
    except Exception:
        if sys.stderr is not None:
            print(text, file=sys.stderr)


def hub_url(path=""):
    port = int(config.get("hub", "port", 8766))
    return "http://127.0.0.1:%d%s" % (port, path)


def hub_alive():
    """端口上真是小茉的通讯枢纽才算（别的程序占了端口不算）。"""
    try:
        with urllib.request.urlopen(hub_url("/health"), timeout=2) as r:
            j = json.loads(r.read().decode("utf-8"))
        return bool(j.get("ok")) and "通讯枢纽" in str(j.get("name") or "")
    except Exception:
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m xiaomo.app", description="启动小茉并打开设置页")
    ap.add_argument("--settings-only", action="store_true", help="只开设置页，不起文字和电话")
    ap.add_argument("--no-browser", action="store_true", help="不打开浏览器")
    args = ap.parse_args(argv)
    from .settings import programs, store
    from .hub import registry as reg

    if not hub_alive():
        programs.start(["hub"])
        deadline = time.time() + 25
        while time.time() < deadline and not hub_alive():
            time.sleep(0.5)
        if not hub_alive():
            notify("通讯枢纽没起来。看看 %s 里的 hub.server.err.log；"
                   "也可能 config.toml 的 [hub] port（%s）被别的程序占了。"
                   % (config.state_path("logs"), config.get("hub", "port", 8766)), error=True)
            return 1
    ready = os.path.exists(config.config_path()) and bool(store.key_status())
    if ready and not args.settings_only:
        programs.start(["text", "call"])
    if not args.no_browser:
        webbrowser.open(hub_url("/settings#t=" + reg.read_token()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
