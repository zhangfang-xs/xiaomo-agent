# -*- coding: utf-8 -*-
"""测试公共环境：每个测试进程用一个临时主目录（XIAOMO_HOME），配置里把主人叫「老板」、助理叫「阿茉」，
证明代码不依赖默认称呼。不连微信、不发消息、不调大模型（不设密钥）。"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
HOME = tempfile.mkdtemp(prefix="xiaomo_test_")
os.environ["XIAOMO_HOME"] = HOME
os.environ.pop("XIAOMO_CONFIG", None)
os.environ.pop("DASHSCOPE_API_KEY", None)
with open(os.path.join(HOME, "config.toml"), "w", encoding="utf-8") as f:
    f.write('[owner]\nname = "老板"\nchat_title = "老板（备注）"\n[assistant]\nname = "阿茉"\n'
            '[hub]\nport = 0\n[memory]\nkeep_raw = 6\n')

from xiaomo import config  # noqa: E402

config.load(force=True)


def clean_state():
    import shutil
    shutil.rmtree(config.state_dir(), ignore_errors=True)
    os.makedirs(config.state_dir(), exist_ok=True)
