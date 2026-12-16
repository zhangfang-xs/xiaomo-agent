# -*- coding: utf-8 -*-
"""MCP 接口：每个工具发到通讯枢纽对的接口；结果照实说（发了／排队／没发／枢纽没开）；读对话默认不许；
自己写的 stdio 协议：握手、列工具、调工具、出错照实说；真起一个进程，用官方 mcp 客户端（装了的话）连上来调；
启动要快（WorkBuddy 这类客户端只等二三十秒）。不连微信、不起枢纽（枢纽换成假的或者干脆没开）。"""
import asyncio
import io
import json
import os
import subprocess
import sys
import time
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


class ProtocolTests(Base):
    def call(self, method, params=None, mid=1):
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        return M.handle(msg)

    def test_initialize(self):
        r = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "t", "version": "1"}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18", "认得的版本照客户端的回")
        self.assertIn("tools", r["capabilities"])
        self.assertEqual(r["serverInfo"]["name"], "xiaomo")
        self.assertIn("阿茉", r["instructions"])
        r = self.call("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(r["protocolVersion"], M.PROTOCOLS[0], "不认得的版本回我们最新的")

    def test_tools_list_and_schema(self):
        tools = self.call("tools/list")["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools), sorted(f.__name__ for f in M.TOOLS))
        by = {t["name"]: t for t in tools}
        self.assertEqual(by["send_file"]["inputSchema"]["properties"]["paths"],
                         {"type": "array", "items": {"type": "string"}})
        self.assertEqual(by["send_file"]["inputSchema"]["required"], ["paths"])
        self.assertEqual(by["recent_messages"]["inputSchema"]["properties"]["limit"]["type"], "integer")
        self.assertNotIn("required", by["status"]["inputSchema"])
        self.assertTrue(by["send_text"]["description"])

    def test_tools_call(self):
        r = self.call("tools/call", {"name": "send_text", "arguments": {"text": "报表跑完了", "sender": "WorkBuddy"}})
        self.assertFalse(r["result"]["isError"])
        self.assertTrue(r["result"]["content"][0]["text"].startswith("已发"))
        self.assertEqual(self.reqs[-1][2]["from"], "WorkBuddy")

    def test_tools_call_problems_are_honest(self):
        r = self.call("tools/call", {"name": "send_text", "arguments": {}})["result"]
        self.assertTrue(r["isError"])
        self.assertIn("缺参数 text", r["content"][0]["text"])
        self.assertEqual(self.reqs, [], "缺参数不发")
        self.assertEqual(self.call("tools/call", {"name": "dispatch_task", "arguments": {}})["error"]["code"], -32602)
        client.request = lambda *a, **k: 1 / 0
        r = self.call("tools/call", {"name": "status", "arguments": {}})["result"]
        self.assertTrue(r["isError"])
        self.assertIn("ZeroDivisionError", r["content"][0]["text"])
        r = self.call("tools/call", {"name": "status", "arguments": {"bogus": 1}})
        self.assertIn("result", r, "多给的参数不理，不报错")

    def test_misc_messages(self):
        self.assertEqual(self.call("ping")["result"], {})
        self.assertEqual(self.call("prompts/list")["result"], {"prompts": []})
        self.assertEqual(self.call("resources/list")["result"], {"resources": []})
        self.assertEqual(self.call("no/such")["error"]["code"], -32601)
        self.assertIsNone(M.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}), "通知不回")
        self.assertIsNone(M.handle({"jsonrpc": "2.0", "id": 5, "result": {}}), "客户端回的不理")
        self.assertEqual(M.handle({"id": 3, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(self.call("ping", mid=0)["id"], 0, "id 是 0 也要回")

    def test_serve_lines(self):
        lines = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "send_text",
                                                                          "arguments": {"text": "中文 OK"}}},
            [{"jsonrpc": "2.0", "id": 3, "method": "ping"}],
        ]
        raw = "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\nnot json\n\n"
        out = io.BytesIO()
        M.serve(io.BytesIO(raw.encode("utf-8")), out)
        got = [json.loads(x) for x in out.getvalue().decode("utf-8").splitlines()]
        self.assertEqual(len(got), 4, got)
        ids = {(g["id"] if isinstance(g, dict) else "batch") for g in got}
        self.assertEqual(ids, {1, 2, None, "batch"})
        call = [g for g in got if isinstance(g, dict) and g["id"] == 2][0]
        self.assertTrue(call["result"]["content"][0]["text"].startswith("已发"))
        self.assertEqual(self.reqs[-1][2]["text"], "中文 OK")
        self.assertEqual([g for g in got if isinstance(g, dict) and g["id"] is None][0]["error"]["code"], -32700)


def _server_cmd():
    return [sys.executable, "-m", "xiaomo.mcp_server"]


def _server_env():
    env = dict(os.environ, PYTHONPATH=_env.ROOT, PYTHONUTF8="1")
    return env


class RealProcessTests(unittest.TestCase):
    def test_starts_fast(self):
        """真起进程握手要快：以前靠官方库，慢电脑上光加载就二三十秒，WorkBuddy 等不及。"""
        t = time.time()
        p = subprocess.Popen(_server_cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=_server_env(),
                             cwd=_env.ROOT)
        try:
            p.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n')
            p.stdin.flush()
            reply = json.loads(p.stdout.readline())
        finally:
            p.stdin.close()
            p.wait(timeout=30)
            p.stdout.close()
        self.assertEqual(reply["result"]["serverInfo"]["name"], "xiaomo")
        self.assertLess(time.time() - t, 10, "握手太慢")
        self.assertEqual(p.returncode, 0)

    def test_official_client(self):
        """官方 mcp 客户端（开发依赖，没装就跳过）经 stdio 连上来：握手、列工具、调 status。枢纽没开，照实说。"""
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError:
            self.skipTest("没装 mcp（开发依赖）")

        async def go():
            params = StdioServerParameters(command=sys.executable, args=["-m", "xiaomo.mcp_server"],
                                           env=_server_env(), cwd=_env.ROOT)
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    tools = await s.list_tools()
                    res = await s.call_tool("status", {})
                    return [t.name for t in tools.tools], res

        names, res = asyncio.run(asyncio.wait_for(go(), 120))
        self.assertEqual(sorted(names), sorted(f.__name__ for f in M.TOOLS))
        self.assertFalse(getattr(res, "is_error", getattr(res, "isError", None)))   # mcp 2.x / 1.x
        self.assertIn("没开", res.content[0].text)


if __name__ == "__main__":
    unittest.main()
