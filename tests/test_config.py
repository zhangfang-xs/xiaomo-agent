# -*- coding: utf-8 -*-
import os
import unittest

import _env
from xiaomo import config


class ConfigTests(unittest.TestCase):
    def test_file_overrides_defaults(self):
        self.assertEqual(config.owner_name(), "老板")
        self.assertEqual(config.chat_title(), "老板（备注）")
        self.assertEqual(config.assistant_name(), "阿茉")
        self.assertEqual(config.get("memory", "text_budget"), 12000, "没写的项用默认值")

    def test_state_under_home(self):
        self.assertTrue(config.state_dir().startswith(_env.HOME))
        self.assertTrue(config.state_path("x.json").endswith(os.path.join("state", "x.json")))

    def test_secret_from_env_file_not_config(self):
        self.assertEqual(config.secret("DASHSCOPE_API_KEY"), "")
        with open(os.path.join(_env.HOME, ".env"), "w", encoding="utf-8") as f:
            f.write("# 注释\nDASHSCOPE_API_KEY = 'abc123'\n")
        try:
            self.assertEqual(config.secret("DASHSCOPE_API_KEY"), "abc123")
        finally:
            os.remove(os.path.join(_env.HOME, ".env"))

    def test_time_zone(self):
        self.assertEqual(config.now().utcoffset().total_seconds(), 8 * 3600)

    def test_example_config_parses(self):
        import tomllib
        with open(os.path.join(_env.ROOT, "config.example.toml"), "rb") as f:
            data = tomllib.load(f)
        for section in ("owner", "assistant", "hub", "models"):
            self.assertIn(section, data)


class TimeTextTests(unittest.TestCase):
    def test_get_time_text(self):
        import datetime
        from xiaomo.assistant import tools
        saved = config.now
        config.now = lambda: datetime.datetime(2026, 3, 5, 9, 7, tzinfo=config.tz())   # 星期四
        try:
            self.assertEqual(tools.get_time(), "2026年03月05日 09:07，星期四 北京时间")
        finally:
            config.now = saved

    def test_no_chinese_in_strftime(self):
        """英文系统的 Windows 上，Python 3.11 的 strftime 遇到中文格式会报 UnicodeEncodeError（CI 抓到过）。"""
        import re
        hits = []
        for d, _, fs in os.walk(os.path.join(_env.ROOT, "xiaomo")):
            for f in fs:
                if f.endswith(".py"):
                    p = os.path.join(d, f)
                    with open(p, encoding="utf-8") as fh:
                        for i, line in enumerate(fh, 1):
                            if re.search(r"strftime\([^)]*[^\x00-\x7f]", line):
                                hits.append("%s:%d" % (os.path.relpath(p, _env.ROOT), i))
        self.assertEqual(hits, [], "strftime 的格式里只能有英文，中文自己拼")


if __name__ == "__main__":
    unittest.main()
