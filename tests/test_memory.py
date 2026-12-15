# -*- coding: utf-8 -*-
import os
import subprocess
import sys
import unittest

import _env
from xiaomo import memory


class MemoryTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()

    def test_append_and_dedupe(self):
        memory.append("owner", "明天几点开会？")
        memory.append("owner", "明天几点开会？")
        memory.append("assistant", "下午三点。")
        turns = memory.load()["turns"]
        self.assertEqual([(t["role"], t["text"]) for t in turns],
                         [("owner", "明天几点开会？"), ("assistant", "下午三点。")])

    def test_secrets_not_stored(self):
        memory.append("owner", "我的密码是 123456")
        self.assertEqual(memory.load()["turns"][-1]["text"], "（含敏感信息，已省略）")
        self.assertEqual(memory.redact_soft("本周 token 用量 12 万，密钥 sk-abcdefghijklmnop1234"),
                         "本周 token 用量 12 万，密钥 （已隐去）")

    def test_reset_archives(self):
        memory.append("owner", "随便聊聊")
        self.assertTrue(memory.is_reset_command("我们从头聊吧"))
        self.assertFalse(memory.is_reset_command("从头聊一下这个项目的历史"))
        memory.reset()
        self.assertEqual(memory.load()["turns"], [])
        self.assertEqual(len(os.listdir(memory._archive_dir())), 1)

    def test_outbound_ledger_and_roles(self):
        report = "今日早报：美股三大指数收涨，纳指涨 1.2%，科技股领涨；国债收益率小幅回落。"
        memory.record_outbound(report, sender="定时任务")
        memory.record_outbound("好的，收到。", sender=memory.ASSISTANT_SENDER)
        memory.record_outbound("电话没打通，内容已发文字。", sender="assistant:call")
        roles = [(t["role"], t.get("src", "")) for t in memory.load()["turns"]]
        self.assertEqual(roles, [("local", "定时任务"), ("assistant", "")],
                         "文字监视自己的回复只记账不写会话；打电话程序记成助理说的")
        self.assertTrue(memory.is_outbound_text(report))
        self.assertTrue(memory.is_outbound_text("  " + report + "\n"), "前后空白不算差别")

    def test_outbound_match_is_not_contains(self):
        long_notice = "提醒：" + "这是一条很长的系统通知，" * 10
        memory.record_outbound(long_notice, sender="通知")
        self.assertTrue(memory.is_outbound_text(long_notice))
        self.assertFalse(memory.is_outbound_text("这是一条很长的系统通知，我看到了"), "主人引用一句再回话，不能算本机发的")
        self.assertFalse(memory.is_outbound_text("好的"), "太短的不拿来比")

    def test_outbound_file_names_skip_generic(self):
        memory.record_outbound("", kind="file", sender="通知", files=[r"C:\x\image.png", r"C:\x\2026年度预算表.xlsx"])
        self.assertEqual(memory.outbound_file_names(), ["2026年度预算表.xlsx"])

    def test_model_view_uses_configured_names(self):
        memory.record_outbound("早报：今天大盘震荡，成交额略有放大，北向资金小幅净流入。", sender="定时任务")
        memory.append("assistant", "已交给 Codex，编号 J20261214_010004_codex，办完发你。")
        msgs = memory.recent_messages()
        self.assertIn("老板", msgs[0]["content"])
        self.assertIn("不是你说的", msgs[0]["content"])
        self.assertEqual(msgs[1]["content"], "已交给 Codex，办完发你。",
                         "旧回复里的编号去掉、不加「这是回执」的标注（真机测试：模型连标注一起照抄）")
        system = memory.format_system()
        self.assertIn("老板", system)
        self.assertNotIn("先" + "生", system, "不能残留原作者的称呼")

    def test_call_mode_budget_and_lines(self):
        for i in range(30):
            memory.append("owner" if i % 2 == 0 else "assistant", "第 %d 句：" % i + "内容" * 40)
        call = memory.format_system("call")
        self.assertIn("【近期原文】", call)
        self.assertLess(len(call), 4000)
        self.assertIn("老板：", call)

    def test_note_call_end(self):
        memory.note_call_end("out", ["老板：喂", "你：老板好，汇报一下今天的事"])
        roles = [(t["role"], t["kind"]) for t in memory.load()["turns"]]
        self.assertEqual(roles, [("owner", "call"), ("assistant", "call"), ("system", "system")])

    def test_compact_without_model_key(self):
        for i in range(20):
            memory.append("owner", "第 %d 件事" % i)
        self.assertTrue(memory.compact_if_needed())
        data = memory.load()
        self.assertIn("第 0 件事", data["summary"])
        self.assertGreater(data["compacted_through"], 0)

    def _with_fake_model(self, reply=None, error=None):
        import io
        import json as _json
        seen = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=0):
            seen.append(_json.loads(req.data.decode("utf-8")))
            if error:
                raise error
            return Resp(_json.dumps({"choices": [{"message": {"content": reply}}]}, ensure_ascii=False).encode("utf-8"))

        saved = memory.urllib.request.urlopen
        memory.urllib.request.urlopen = fake_urlopen
        os.environ["DASHSCOPE_API_KEY"] = "test-key-not-real"
        self.addCleanup(lambda: os.environ.pop("DASHSCOPE_API_KEY", None))
        self.addCleanup(setattr, memory.urllib.request, "urlopen", saved)
        return seen

    def test_compact_with_model_summary(self):
        seen = self._with_fake_model(reply="12-14 老板要求每天提醒喝水")
        for i in range(20):
            memory.append("owner", "第 %d 件事" % i)
        memory.append("local", "日报已发", src="日程脚本")
        self.assertTrue(memory.compact_if_needed())
        self.assertEqual(memory.load()["summary"], "12-14 老板要求每天提醒喝水")
        prompt = seen[0]["messages"][0]["content"]
        self.assertIn("老板", prompt, "提示词用配置里的称呼")
        self.assertIn("阿茉", prompt)
        self.assertNotIn("test-key-not-real", str(seen), "密钥只在请求头里，不进内容")

    def test_compact_model_error_falls_back(self):
        self._with_fake_model(error=OSError("网络断了"))
        for i in range(20):
            memory.append("owner", "第 %d 件事" % i)
        self.assertTrue(memory.compact_if_needed())
        self.assertIn("第 0 件事", memory.load()["summary"], "模型失败就用摘句的办法，不丢")
        self.assertFalse(memory.compact_if_needed(), "没有新内容不再压缩")

    def test_cross_process_writes_not_lost(self):
        code = ("import sys,os;sys.path.insert(0,%r);os.environ['XIAOMO_HOME']=%r;"
                "from xiaomo import memory;[memory.append('system','进程%%s第%%d条'%%(sys.argv[1],i),'system') for i in range(25)]"
                ) % (_env.ROOT, _env.HOME)
        ps = [subprocess.Popen([sys.executable, "-c", code, str(n)]) for n in range(3)]
        for p in ps:
            p.wait(timeout=120)
        self.assertEqual(len(memory.load()["turns"]), 75)


if __name__ == "__main__":
    unittest.main()
