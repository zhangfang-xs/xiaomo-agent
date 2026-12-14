# -*- coding: utf-8 -*-
import json
import os
import threading
import unittest
import urllib.error
import urllib.request

import _env
from xiaomo import config
from xiaomo.hub import registry as reg
from xiaomo.hub import server


class RegistryTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()

    def test_token_generated_once(self):
        t1 = reg.read_token()
        self.assertGreater(len(t1), 20)
        self.assertEqual(reg.read_token(), t1)

    def test_starts_empty_no_personal_defaults(self):
        self.assertEqual(reg.list_agents(), [])

    def test_upsert_find_remove(self):
        reg.upsert_agent("Claude", "cli", preset="claude-code", aliases=["克劳德", "助手甲"])
        reg.upsert_agent("报表机器人", "http", endpoint="http://127.0.0.1:9000/task", auth_header="Authorization: Bearer x")
        self.assertEqual(reg.find_agent("助手甲的")["name"], "Claude", "口语尾巴不影响")
        self.assertEqual(reg.find_agent("CLAUDE")["name"], "Claude")
        self.assertNotIn("auth_header", json.dumps(reg.list_agents(public=True)))
        self.assertTrue(reg.remove_agent("Claude"))
        self.assertIsNone(reg.find_agent("克劳德"))

    def test_bad_types(self):
        with self.assertRaises(ValueError):
            reg.upsert_agent("X", "shell")
        with self.assertRaises(ValueError):
            reg.upsert_agent("Y", "http")


class HubServerTests(unittest.TestCase):
    """真起一个 HTTP 服务（随机端口），动作换成假的：不碰微信。"""

    @classmethod
    def setUpClass(cls):
        _env.clean_state()
        cls.calls = []
        cls.saved = dict(server.ACTIONS)
        server.ACTIONS.clear()
        server.register_action("text", lambda p: cls.calls.append(("text", p)) or (True, "已发给主人"))
        server.register_action("location", lambda p: cls.calls.append(("location", server.location_text(p))) or (True, "ok"))
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.ACTIONS.clear()
        server.ACTIONS.update(cls.saved)

    def setUp(self):
        self.calls.clear()
        for f in ("in_call.flag", "wx_busy.flag"):
            p = config.state_path(f)
            if os.path.exists(p):
                os.remove(p)
        while not server.JOBS.empty():
            server.JOBS.get_nowait()

    def req(self, method, path, body=None, token=True, raw=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + reg.read_token()
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_health_without_token(self):
        code, obj = self.req("GET", "/health", token=False)
        self.assertEqual(code, 200)
        self.assertIn("阿茉", obj["name"])

    def test_needs_token(self):
        self.assertEqual(self.req("POST", "/v1/message/text", {"text": "hi"}, token=False)[0], 401)
        self.assertEqual(self.calls, [])

    def test_text_sent(self):
        code, obj = self.req("POST", "/v1/message/text", {"text": "你好", "from": "测试程序"})
        self.assertEqual((code, obj["ok"]), (200, True))
        self.assertEqual(self.calls[0][1]["from"], "测试程序")

    def test_busy_queues_instead_of_grabbing(self):
        with open(config.state_path("in_call.flag"), "w") as f:
            f.write("1")
        code, obj = self.req("POST", "/v1/message/text", {"text": "通话中别抢"})
        self.assertEqual(code, 202)
        self.assertTrue(obj["queued"])
        self.assertEqual(self.calls, [], "通话中不能动微信")

    def test_queued_job_waits_then_sends(self):
        flag = config.state_path("wx_busy.flag")
        with open(flag, "w") as f:
            f.write("1")
        slept = []

        def fake_sleep(s):
            slept.append(s)
            os.remove(flag)
        ok, _msg = server.handle_job({"id": "Q1", "kind": "text", "payload": {"text": "等一下再发"}}, sleep=fake_sleep)
        self.assertTrue(ok)
        self.assertEqual(len(slept), 1)
        self.assertEqual(self.calls[0][1]["text"], "等一下再发")

    def test_later_stage_actions_say_not_yet(self):
        code, obj = self.req("POST", "/v1/message/voice", {"text": "语音"})
        self.assertEqual(code, 501)
        self.assertEqual(self.req("POST", "/v1/dispatch", {"to": "x", "task": "y"})[0], 501)

    def test_bad_input(self):
        self.assertEqual(self.req("POST", "/v1/message/text", raw=b"{oops")[0], 400)
        self.assertEqual(self.req("POST", "/v1/message/text", {"text": "  "})[0], 400)
        self.assertEqual(self.req("POST", "/v1/nope", {})[0], 404)

    def test_location_as_text(self):
        code, _ = self.req("POST", "/v1/message/location", {"name": "公司", "address": "某路 1 号", "lat": "31.2", "lng": "121.5"})
        self.assertEqual(code, 200)
        self.assertEqual(self.calls[0][1], "位置：公司 某路 1 号 （纬度 31.2，经度 121.5）")

    def test_agents_api(self):
        code, obj = self.req("POST", "/v1/agents", {"name": "Codex", "type": "cli", "preset": "codex", "aliases": ["codex"]})
        self.assertEqual(code, 200)
        self.assertIn("Codex", self.req("GET", "/v1/agents")[1]["names"])
        self.assertEqual(self.req("DELETE", "/v1/agents/Codex")[0], 200)
        self.assertEqual(self.req("POST", "/v1/agents", {"name": "X", "type": "bad"})[0], 400)

    def test_sender_label(self):
        self.assertEqual(server.sender_label({"from": "日报"}), "通讯枢纽（日报请发）")
        self.assertEqual(server.sender_label({}), "通讯枢纽（通知等）")



class QueueIdTests(unittest.TestCase):
    def test_ids_unique_within_a_second(self):
        """真机测试：同一秒排进来的文字和附件都叫 Q…_0。"""
        ids = []
        try:
            for _ in range(3):
                ids.append(server.enqueue("text", {"text": "x", "patient": True}))
        finally:
            while not server.JOBS.empty():
                server.JOBS.get_nowait()
        self.assertEqual(len(set(ids)), 3)


if __name__ == "__main__":
    unittest.main()
