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


class OwnerNameInPromptsTests(unittest.TestCase):
    """改了主人的称呼，给模型看的所有文字都要跟着改；也不预设主人是男是女（真机全流程测试抓到：
    提示词用配置的称呼、工具说明写死「主人」，模型以为是两个人，明明点了名还回「主人没点名」）。"""
    PRONOUN = __import__("re").compile(r"(?<!其)他(?!们|人)")

    def test_tool_descriptions_use_owner_name(self):
        import json
        from xiaomo.assistant import tools
        text = json.dumps(tools.schemas(), ensure_ascii=False)
        self.assertNotIn("主人", text)
        self.assertIn("老板", text)
        self.assertIsNone(self.PRONOUN.search(text), "工具说明里不用「他」")

    def test_prompts_have_no_gendered_pronoun(self):
        from xiaomo import memory
        from xiaomo.assistant import agent
        from xiaomo.dispatch import runner
        for name, text in (("文字提示词", agent.prompt()), ("会话说明", memory.format_system("text")),
                           ("派活规矩", runner.PREAMBLE)):
            self.assertIsNone(self.PRONOUN.search(text), name)
        self.assertNotIn("主人", agent.prompt())

    def test_call_owner_default_script_uses_owner_name(self):
        from xiaomo.call import outbound
        got = []
        saved = (outbound.ready_reason, outbound.spawn)
        outbound.ready_reason = lambda: None
        outbound.spawn = lambda text, topic, src="": got.append(text)
        try:
            outbound.tool_call_owner()
        finally:
            outbound.ready_reason, outbound.spawn = saved
        self.assertIn("老板", got[0])
        self.assertNotIn("主人", got[0])


if __name__ == "__main__":
    unittest.main()
