# -*- coding: utf-8 -*-
"""通讯枢纽客户端：每个子命令发到对的接口、带对的内容；连不上照实说；退出码。用真的枢纽（端口 0）或连不上的地址，不发微信。"""
import contextlib
import io
import threading
import unittest

import _env
from xiaomo import config
from xiaomo.hub import client, registry as reg, server


class Captured(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.reqs, self.timeouts = [], []
        self.saved = client.request
        client.request = lambda method, path, body=None, auth=True, timeout=60: (
            self.reqs.append((method, path, body, auth)) or self.timeouts.append(timeout) or (200, {"ok": True}))

    def tearDown(self):
        client.request = self.saved

    def run_cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = client.main(list(argv))
        return rc, buf.getvalue()

    def test_routes(self):
        cases = [
            (("health",), ("GET", "/health", None, False)),
            (("status",), ("GET", "/v1/status", None, True)),
            (("agents",), ("GET", "/v1/agents", None, True)),
            (("text", "你好", "--from", "脚本"), ("POST", "/v1/message/text", {"text": "你好", "from": "脚本"}, True)),
            (("voice", "三点开会"), ("POST", "/v1/message/voice", {"text": "三点开会", "from": ""}, True)),
            (("call", "--script", "旧写法"), ("POST", "/v1/call", {"topic": "", "text": "旧写法"}, True)),
            (("dispatch", "--to", "甲", "--task", "整理", "--callback"),
             ("POST", "/v1/dispatch", {"to": "甲", "task": "整理", "prompt": "", "callback": True}, True)),
            (("unregister", "--name", "某 智能体"), ("DELETE", "/v1/agents/%E6%9F%90%20%E6%99%BA%E8%83%BD%E4%BD%93",
                                                  None, True)),
        ]
        for argv, want in cases:
            self.reqs.clear()
            rc, _ = self.run_cli(*argv)
            self.assertEqual(rc, 0, argv)
            self.assertEqual(self.reqs[0], want, argv)

    def test_slow_actions_wait_long_enough(self):
        """真机端到端测试：发语音条四五十秒，命令行只等 60 秒，刚好超时、报一堆英文错。"""
        for argv, want in ((("voice", "三点开会"), 300), (("text", "你好"), 180),
                           (("file", "a.png"), 300)):
            self.timeouts.clear()
            self.run_cli(*argv)
            self.assertEqual(self.timeouts[0], want, argv)

    def test_register_command_json(self):
        rc, _ = self.run_cli("register", "--name", "工具", "--type", "cli", "--command", '["mytool", "{workdir}"]',
                             "--alias", "甲", "--alias", "乙")
        self.assertEqual(rc, 0)
        body = self.reqs[0][2]
        self.assertEqual(body["command"], ["mytool", "{workdir}"])
        self.assertEqual(body["aliases"], ["甲", "乙"])
        rc, out = self.run_cli("register", "--name", "工具", "--type", "cli", "--command", "mytool --x")
        self.assertEqual(rc, 2)
        self.assertIn("JSON", out)

    def test_exit_code_on_failure(self):
        client.request = lambda *a, **k: (400, {"ok": False, "error": "不认识"})
        rc, out = self.run_cli("dispatch", "--to", "没有", "--task", "x")
        self.assertEqual(rc, 1)
        self.assertIn("不认识", out)


class RealHubTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()

    def test_against_real_hub_and_unreachable(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        conf = config.load()
        old = conf["hub"].get("port")
        conf["hub"]["port"] = port
        try:
            code, obj = client.request("GET", "/health", auth=False)
            self.assertEqual(code, 200)
            self.assertTrue(obj.get("ok"))
            code, obj = client.request("POST", "/v1/agents", {"name": "接口甲", "type": "http",
                                                              "endpoint": "http://127.0.0.1:9/task"})
            self.assertEqual(code, 200, obj)
            self.assertIsNotNone(reg.find_agent("接口甲"))
            code, obj = client.request("GET", "/v1/agents", auth=False)     # 不带令牌
            self.assertEqual(code, 401)
            self.assertFalse(obj.get("ok", False))
        finally:
            httpd.shutdown()
            httpd.server_close()
        code, obj = client.request("GET", "/health", auth=False, timeout=3)   # 枢纽已关
        self.assertEqual(code, 0)
        self.assertIn("连不上枢纽", obj["error"])
        conf["hub"]["port"] = old

    def test_timeout_is_not_reported_as_not_sent(self):
        """枢纽接了但迟迟不回（在发语音条）：照实说不确定，不说「连不上」、不抛英文报错。"""
        import socket
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        conf = config.load()
        old = conf["hub"].get("port")
        conf["hub"]["port"] = srv.getsockname()[1]
        try:
            code, obj = client.request("POST", "/v1/message/voice", {"text": "x"}, timeout=1)
        finally:
            conf["hub"]["port"] = old
            srv.close()
        self.assertEqual(code, 0)
        self.assertTrue(obj.get("timeout"))
        self.assertIn("可能还在发", obj["error"])
        self.assertNotIn("连不上", obj["error"])
        from xiaomo import mcp_server
        self.assertIn("不确定发没发", mcp_server._say(code, obj, "已发"))


if __name__ == "__main__":
    unittest.main()
