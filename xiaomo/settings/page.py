# -*- coding: utf-8 -*-
"""设置页的网页（静态，不含任何密钥；数据都靠页面带令牌去 /v1/settings 取）。"""
from __future__ import annotations

import os


def html():
    with open(os.path.join(os.path.dirname(__file__), "page.html"), encoding="utf-8") as f:
        return f.read()
