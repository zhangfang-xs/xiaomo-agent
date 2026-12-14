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
    """每个测试前清空 state。上一个测试起的后台摘要线程可能还开着会话文件：先等它结束；
    Windows 上文件被占着时删不掉，重试，真删不掉就报错——不能让下一个测试接着用上一个的记录（CI 上出过）。"""
    import shutil
    import time
    from xiaomo import memory
    t = getattr(memory, "_compact_thread", None)
    if t is not None and t.is_alive():
        t.join(timeout=10)
    d = config.state_dir()
    for _ in range(50):
        shutil.rmtree(d, ignore_errors=True)
        if not os.path.exists(d):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("清不掉上一个测试留下的 state：" + d)
    os.makedirs(d, exist_ok=True)
