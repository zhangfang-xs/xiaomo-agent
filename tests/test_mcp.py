# -*- coding: utf-8 -*-
"""MCP 接口：每个工具发到通讯枢纽对的接口；结果照实说（发了／排队／没发／枢纽没开）；读对话默认不许；
真建一个 MCP 服务看六个工具都登记上了。不连微信、不起枢纽（枢纽换成假的）。"""
import asyncio
import unittest

import _env
from xiaomo import config, memory
from xiaomo import mcp_server as M
from xiaomo.hub import client


class Base(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.reqs, self.reply = [], (200, {"ok": True, "message": "已发给主人"})
        self.saved = client.request
        client.request = lambda method, path, body=None, auth=True, timeout=60: (
            self.reqs.append((method, path, body)) or self.reply)

    def tearDown(self):
        client.request = self.saved
        config.load().get("mcp", {}).pop("allow_read", None)


class ToolTests(Base):
    def test_routes_and_bodies(self):
        self.assertTrue(M.send_text("报表跑完了", sender="Codex").startswith("已发"))
        self.assertEqual(self.reqs[-1][:2], ("POST", "/v1/message/text"))
        self.assertEqual(self.reqs[-1][2]["from"], "Codex")
        M.send_file(["a.png"], caption="图")
        self.assertEqual(self.reqs[-1][1], "/v1/message/file")
        self.assertEqual(self.reqs[-1][2]["paths"], ["a.png"])
        M.send_voice("三点开会")
        self.assertEqual(self.reqs[-1][1], "/v1/message/voice")
        self.assertTrue(self.reqs[-1][2]["fallback_text"])
        self.assertIn("已开始拨号", M.call_owner("构建失败了，要你拿主意"))
        self.assertEqual(self.reqs[-1][1], "/v1/call")

    def test_default_sender(self):
        M.send_text("hi")
        self.assertEqual(self.reqs[-1][2]["from"], "AI（经 MCP）")

    def test_honest_results(self):
        self.reply = (202, {"ok": False, "queued": True, "reason": "正在通话中"})
        out = M.send_text("hi")
        self.assertTrue(out.startswith("还没发"), out)
        self.assertIn("正在通话中", out)
        self.reply = (409, {"ok": False, "message": "微信没抢到前台"})
        self.assertEqual(M.send_text("hi"), "没发：微信没抢到前台")
        self.reply = (0, {"ok": False, "error": "连不上"})
        self.assertIn("连不上", M.send_text("hi"))
        self.assertIn("没开", M.status())

    def test_empty_inputs_never_sent(self):
        self.assertIn("没发", M.send_text("  "))
        self.assertIn("没发", M.send_file([]))
        self.assertIn("没打", M.call_owner(""))
        self.assertEqual(self.reqs, [])

    def test_status_text(self):
        self.reply = (200, {"ok": True, "busy_reason": None, "queue": 0})
        self.assertIn("空闲", M.status())
        self.reply = (200, {"ok": True, "busy_reason": "正在通话中", "queue": 2})
        self.assertIn("正忙：正在通话中", M.status())
        self.assertIn("阿茉", M.status(), "用配置里的助理名")

    def test_reading_chat_off_by_default(self):
        memory.append("owner", "明天三点开会")
        self.assertIn("没开放", M.recent_messages())
        config.load().setdefault("mcp", {})["allow_read"] = True
        out = M.recent_messages(5)
        self.assertIn("老板：明天三点开会", out)

    def test_no_dispatch_tool(self):
        self.assertNotIn("dispatch_task", [f.__name__ for f in M.TOOLS], "不给派活：免得 AI 之间互相派活绕圈子")


class ServerTests(unittest.TestCase):
    def test_server_registers_all_tools(self):
        try:
            server = M.build_server()
        except ImportError:
            self.skipTest("没装 mcp")
        tools = server.list_tools()
        if asyncio.iscoroutine(tools):
            tools = asyncio.run(tools)
        names = sorted(t.name for t in tools)
        self.assertEqual(names, sorted(f.__name__ for f in M.TOOLS))
        send = [t for t in tools if t.name == "send_file"][0]
        schema = getattr(send, "inputSchema", None) or getattr(send, "input_schema", None) or {}
        self.assertEqual(schema["properties"]["paths"]["type"], "array")


if __name__ == "__main__":
    unittest.main()
