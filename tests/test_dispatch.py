# -*- coding: utf-8 -*-
"""派活：登记、预设、交办单口径（已交给／没交出去／不重复）、后台办事（假的命令行智能体、假的 HTTP）、回报、通讯枢纽接口。
不起真的 Claude／Codex，不发微信，不打电话。"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request

import _env
from xiaomo import config, memory
from xiaomo.dispatch import jobs as J, presets, runner
from xiaomo.hub import registry as reg, server

FAKE = os.path.join(tempfile.mkdtemp(prefix="xm_fake_"), "fake_agent.py")
with open(FAKE, "w", encoding="utf-8") as f:
    f.write('''import sys, json, time
mode = sys.argv[1]
prompt = sys.stdin.read()
if mode == "stdout":
    print("办好了：" + ("有规矩" if "规矩" in prompt else "没看到规矩"))
elif mode == "file":
    open(sys.argv[2], "w", encoding="utf-8").write("写进文件的结果")
elif mode == "claude-json":
    print(json.dumps({"type": "result", "is_error": False, "result": "Claude 的结果"}))
elif mode == "fail":
    sys.stderr.write("Error: Not logged in\\n"); sys.exit(1)
elif mode == "slow":
    time.sleep(30)
elif mode == "attach":
    import os
    d = os.path.join(os.getcwd(), "要发的文件")
    open(os.path.join(d, "电路图.png"), "wb").write(b"PNG")
    print("图画好了，在要发的文件里")
''')


def cli(name, mode, result="stdout"):
    reg.upsert_agent(name, "cli", command=[sys.executable, FAKE, mode, "{out_file}"])
    data = reg.load_agents()
    for a in data["agents"]:
        if a["name"] == name:
            a["result"] = result
    reg.save_agents(data)
    return reg.find_agent(name)


class Base(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.spawned, self.sent, self.calls = [], [], []
        self.saved = (J.SPAWN, runner.SEND, runner.CALL, runner.POST)
        J.SPAWN = lambda name: self.spawned.append(name)
        runner.SEND = lambda text, sender: self.sent.append((sender, text)) or (True, "ok")
        runner.CALL = lambda topic, text: self.calls.append((topic, text)) or (True, "ok")

    def tearDown(self):
        J.SPAWN, runner.SEND, runner.CALL, runner.POST = self.saved


class RegistryPresetTests(Base):
    def test_cli_needs_preset_or_command(self):
        with self.assertRaises(ValueError):
            reg.upsert_agent("X", "cli")
        with self.assertRaises(ValueError):
            reg.upsert_agent("X", "cli", preset="nope")
        reg.upsert_agent("Claude", "cli", preset="claude-code", aliases=["克劳德"])
        self.assertEqual(reg.find_agent("克劳德")["preset"], "claude-code")
        self.assertEqual(reg.list_agents()[0]["preset"], "claude-code")

    def test_preset_aliases_for_misheard_names(self):
        """微信把「Claude」转写成「cloud」：claude-code 预设自带这些别名。"""
        reg.upsert_agent("Claude", "cli", preset="claude-code")
        for said in ("cloud", "Cloud", "克劳德", "claude"):
            self.assertEqual((reg.find_agent(said) or {}).get("name"), "Claude", said)
        self.assertIsNone(reg.find_agent("Codex"))

    def test_agents_roster_in_prompts(self):
        """真机测试抓到：主人说「让 cloud 查天气」，模型不知道 cloud 是谁，自己答「查不到」。名单要进提示词。"""
        from xiaomo.assistant import agent, tools
        from xiaomo.call import realtime
        self.assertEqual(tools.agents_prompt(), "", "没登记就不写")
        reg.upsert_agent("Claude", "cli", preset="claude-code")
        text = tools.agents_prompt()
        self.assertIn("Claude（也叫：", text)
        self.assertIn("cloud", text)
        self.assertIn("dispatch_task", text)
        self.assertIn(text, agent.build_messages("text")[0]["content"])
        self.assertIn("cloud", realtime.instructions())
        self.assertIn("问一句要不要交给", text, "没点名、自己又办不了时要问，不是只说查不到")

    def test_reply_labels_not_copied(self):
        """真机测试抓到：回复开头越积越多「【语音条】【语音条】……」。"""
        from xiaomo.assistant import agent
        memory.append("assistant", "记住了。", "voice")
        msgs = memory.recent_messages("text")
        self.assertNotIn("【语音条】", msgs[-1]["content"], "自己的语音回复不加标签给模型看")
        self.assertEqual(agent.clean_reply("【语音条】【语音条】查不到。"), "查不到。")
        self.assertEqual(agent.clean_reply("好的【电话】里说过"), "好的【电话】里说过", "只去开头的")
        self.assertEqual(agent.clean_reply("【这条不是你说的：通讯枢纽（Claude请发）用这台电脑的微信发给老板，老板在聊天页上看得到】"
                                           "【Claude 办完了】画图"), "【Claude 办完了】画图", "内部记号不念出来")
        self.assertIn("不要转述", agent.prompt())

    def test_dispatch_reply_hides_ticket_for_owner(self):
        cli("甲", "stdout")
        out = J.submit("甲", "整理发票")
        self.assertTrue(out.startswith("已交给 甲。"))
        self.assertIn("不用报", out, "编号留给模型，回复老板时不念")

    def test_full_access_rule_uses_owner_name(self):
        job = {"workdir": "W", "task": "整理"}
        text = runner.build_prompt(job, presets.PRESETS["codex-full"]["rule"])
        self.assertIn("让老板决定", text)
        self.assertNotIn("主人", text)

    def test_spec_and_exe(self):
        spec = presets.spec_of({"preset": "codex"})
        self.assertIn("{workdir}", spec["command"])
        self.assertEqual(spec["result"], "file")
        self.assertIn("workspace-write", spec["command"], "默认的 Codex 预设带沙盒；完全权限要自己选 codex-full")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", presets.PRESETS["codex-full"]["command"])
        self.assertEqual(presets.resolve_exe(sys.executable), sys.executable)
        with self.assertRaises(RuntimeError):
            presets.resolve_exe("surely-not-installed-tool-xyz")
        with self.assertRaises(RuntimeError):
            presets.spec_of({})


class SubmitTests(Base):
    def test_unknown_and_empty(self):
        self.assertIn("还没交出去", J.submit("谁", "办事"))
        self.assertIn("还没有登记", J.submit("谁", "办事"))
        cli("报表机器人", "stdout")
        self.assertIn("还没交出去", J.submit("报表机器人", "  "))
        self.assertEqual(self.spawned, [])

    def test_submit_dedupe_and_burst(self):
        cli("报表机器人", "stdout")
        r = J.submit("报表机器人的", "汇总上月报表", callback=True)
        self.assertTrue(r.startswith("已交给 报表机器人"), r)
        self.assertIn("打电话", r)
        self.assertEqual(self.spawned, ["报表机器人"])
        self.assertIn("没有再交一次", J.submit("报表机器人", "汇总上月报表。"), "同一件还在办就不再交")
        for i in range(5):
            J.submit("报表机器人", "别的事 %d" % i)
        self.assertIn("先停一下", J.submit("报表机器人", "第七件"), "10 分钟里第 7 件先停")
        self.assertIn("在排队", J.status_text())
        self.assertIn("报表机器人（本机命令行", J.agents_text())


class RunnerCliTests(Base):
    def run_one(self, name, mode, result="stdout", task="汇总报表", callback=False):
        cli(name, mode, result)
        J.submit(name, task, callback=callback)
        runner.drain(name)
        return J.load_jobs()[-1]

    def test_stdout_result_reported(self):
        job = self.run_one("A", "stdout")
        self.assertEqual(job["status"], "done")
        self.assertTrue(job["sent"])
        sender, text = self.sent[0]
        self.assertEqual(sender, "A")
        self.assertIn("【A 办完了】", text)
        self.assertIn("有规矩", text, "提示词里带了规矩")
        self.assertTrue(os.path.isfile(os.path.join(job["workdir"], "结果.md")))

    def test_file_and_claude_json(self):
        self.assertIn("写进文件的结果", self.sent[0][1] if self.run_one("B", "file", "file") and self.sent else "")
        self.sent.clear()
        self.run_one("C", "claude-json", "claude-json")
        self.assertIn("Claude 的结果", self.sent[0][1])

    def test_failure_reason(self):
        job = self.run_one("D", "fail")
        self.assertEqual(job["status"], "failed")
        self.assertIn("登录", job["note"])
        self.assertIn("【D 没办成】", self.sent[0][1])
        self.assertNotIn(job["id"], self.sent[0][1], "没办成的消息也不报编号")

    def test_files_in_send_dir_are_sent(self):
        """真机测试：主人要 Claude 画电路图发给他——以前只发文字和路径，手机上拿不到图。"""
        got = []
        saved = runner.SEND_FILES
        runner.SEND_FILES = lambda paths, sender: got.append((sender, paths)) or (True, "ok")
        try:
            job = self.run_one("G", "attach")
        finally:
            runner.SEND_FILES = saved
        self.assertEqual(job["status"], "done")
        self.assertTrue(job.get("files_sent"))
        self.assertEqual(got[0][0], "G")
        self.assertTrue(got[0][1][0].endswith("电路图.png"))
        self.assertIn("附件 1 个", self.sent[0][1])
        self.assertIn("要发的文件", runner.build_prompt(job, "r"), "提示词告诉它往哪放")

    def test_svg_sent_as_png(self):
        """真机测试：Claude 只能做 SVG，手机微信打不开；发之前画成 PNG，只发 PNG。"""
        import tempfile as _tf
        d = _tf.mkdtemp(prefix="xm_svg_test_")
        sd = os.path.join(d, runner.SEND_DIR)
        os.makedirs(sd)
        with open(os.path.join(sd, "图.svg"), "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"></svg>')
        saved = runner.SVG_TO_PNG
        runner.SVG_TO_PNG = lambda svg, png: open(png, "wb").write(b"PNG") > 0
        try:
            send, skipped = runner.outgoing_files(d)
        finally:
            runner.SVG_TO_PNG = saved
        self.assertEqual([os.path.basename(x) for x in send], ["图.png"])
        runner.SVG_TO_PNG = lambda svg, png: False            # 画不出来：照原样发 SVG
        try:
            os.remove(os.path.join(sd, "图.png"))
            send, _ = runner.outgoing_files(d)
        finally:
            runner.SVG_TO_PNG = saved
        self.assertEqual([os.path.basename(x) for x in send], ["图.svg"])
        self.assertEqual(runner._svg_size(os.path.join(sd, "图.svg")), (300, 200))

    def test_background_spawn_has_no_window(self):
        """真机测试：派活时弹出一个空的终端窗口。DETACHED_PROCESS 会让 CREATE_NO_WINDOW 失效。"""
        self.assertTrue(J.BACKGROUND & 0x08000000, "要 CREATE_NO_WINDOW")
        self.assertFalse(J.BACKGROUND & 0x00000008, "不能 DETACHED_PROCESS")
        import inspect
        self.assertIn("BELOW_NORMAL", inspect.getsource(J.spawn), "派活降一档优先级，别把电话挤卡")
        import inspect
        from xiaomo.call import outbound
        self.assertIn("BACKGROUND", inspect.getsource(outbound.spawn))

    def test_no_files_nothing_sent(self):
        called = []
        saved = runner.SEND_FILES
        runner.SEND_FILES = lambda paths, sender: called.append(paths) or (True, "ok")
        try:
            self.run_one("H", "stdout")
        finally:
            runner.SEND_FILES = saved
        self.assertEqual(called, [])

    def test_timeout(self):
        config.load().setdefault("dispatch", {})["timeout_minutes"] = 0.03
        try:
            job = self.run_one("E", "slow")
        finally:
            config.load()["dispatch"].pop("timeout_minutes", None)
        self.assertEqual(job["status"], "failed")
        self.assertIn("已停下", job["note"])

    def test_callback_and_unsent_goes_to_memory(self):
        runner.SEND = lambda text, sender: (False, "枢纽没开")
        job = self.run_one("F", "stdout", callback=True)
        self.assertFalse(job["sent"])
        self.assertIn("【F 办完了】", memory.load()["turns"][-1]["text"], "微信没发出去也要记进会话")
        self.assertEqual(len(self.calls), 1, "要回电的打电话")

    def test_prompt(self):
        p = runner.build_prompt({"task": "办", "workdir": "W", "prompt": "细节"}, presets.PRESETS["claude-code"]["rule"])
        self.assertIn(config.owner_name(), p)
        self.assertIn("W", p)
        self.assertIn("细节", p)
        self.assertIn("WebSearch", p, "告诉 Claude 查资料用哪个工具（真机：它用 curl 下载被拦，超时没办成）")


class RunnerHelperTests(Base):
    def test_why(self):
        self.assertIn("登录", runner.why("Error: 401 Unauthorized", 1))
        self.assertIn("网络", runner.why("connect ECONNRESET", 1))
        self.assertEqual(runner.why("", 3), "出错退出（rc=3）")
        self.assertIn("最后一行", runner.why("第一行\n最后一行\n\n", 2))

    def test_clean_env(self):
        keys = ("CLAUDECODE", "HTTPS_PROXY", "GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE", "DISABLE_AUTOUPDATER")
        old = {k: os.environ.get(k) for k in keys}
        for k in keys[2:]:                         # CI 机器上本来就设了 GCM_INTERACTIVE=Never：先拿掉，测默认值
            os.environ.pop(k, None)
        os.environ["CLAUDECODE"] = "1"
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:1"
        try:
            env = runner.clean_env()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertNotIn("CLAUDECODE", env, "嵌套会话标记要去掉，不然 claude 拒绝启动")
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:1", "已有代理不覆盖")
        self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["GCM_INTERACTIVE"]), ("0", "never"),
                         "后台没人看着：git 要登录就直接失败，不弹看不见的框一直等")
        self.assertEqual(env["DISABLE_AUTOUPDATER"], "1")

    def test_agent_lock_is_exclusive(self):
        with runner.agent_lock("甲 乙") as got:
            self.assertTrue(got)
            code = ("import sys,os;sys.path.insert(0,%r);os.environ['XIAOMO_HOME']=%r;"
                    "from xiaomo import config;config.load(force=True);from xiaomo.dispatch import runner;"
                    "c=runner.agent_lock('甲 乙');print(c.__enter__())") % (_env.ROOT, _env.HOME)
            import subprocess
            out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout
            self.assertEqual(out.strip(), "False", "另一个进程拿不到同一位的锁")
        with runner.agent_lock("甲 乙") as got:
            self.assertTrue(got, "放开后能再拿")

    def test_main_status(self):
        import contextlib
        import io
        cli("甲", "stdout")
        J.submit("甲", "整理发票")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(runner.main(["--status"]), 0)
        self.assertIn("整理发票", buf.getvalue())


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        reg.upsert_agent("网页机器人", "http", endpoint="http://127.0.0.1:9/task", auth_header="Authorization: Bearer abc")

    def test_immediate_result(self):
        seen = {}
        runner.POST = lambda url, body, headers: seen.update(body=body, headers=headers) or (200, {"ok": True, "result": "查到了"})
        J.submit("网页机器人", "查个东西")
        runner.drain("网页机器人")
        self.assertEqual(J.load_jobs()[-1]["status"], "done")
        self.assertEqual(seen["headers"], {"Authorization": "Bearer abc"})
        self.assertTrue(seen["body"]["reply_url"].endswith("/v1/task/result"))

    def test_async_reply(self):
        runner.POST = lambda url, body, headers: (202, {"accepted": True})
        J.submit("网页机器人", "慢慢查")
        runner.drain("网页机器人")
        job = J.load_jobs()[-1]
        self.assertEqual(job["status"], "waiting")
        self.assertEqual(self.sent, [])
        self.assertIn("等它回结果", J.status_text())
        self.assertFalse(runner.accept_reply(job["id"], "错的", True, "x")[0])
        self.assertTrue(runner.accept_reply(job["id"], job["reply_token"], True, "查完了")[0])
        self.assertIn("查完了", self.sent[0][1])
        self.assertFalse(runner.accept_reply(job["id"], job["reply_token"], True, "又来")[0], "结了的单不再收")

    def test_http_error(self):
        runner.POST = lambda url, body, headers: (500, {"error": "坏了"})
        J.submit("网页机器人", "查")
        runner.drain("网页机器人")
        self.assertIn("HTTP 500", J.load_jobs()[-1]["note"])


class HubTests(Base):
    def test_do_dispatch_and_tools(self):
        cli("A", "stdout")
        ok, msg = server.do_dispatch({"to": "A", "task": "办一件", "from": "脚本"})
        self.assertTrue(ok, msg)
        ok, msg = server.do_dispatch({"to": "A", "task": "办一件"})
        self.assertFalse(ok, "重复的不算交上")
        self.assertFalse(server.do_dispatch({"to": "", "task": "x"})[0])
        from xiaomo.assistant import tools
        self.assertIn("已交给 A", tools.call("dispatch_task", '{"to": "A", "task": "另一件"}')[0])
        self.assertIn("交给 A", tools.call("task_status", "{}")[0])
        self.assertIn("A（本机命令行", tools.call("list_agents", "{}")[0])

    def test_task_result_endpoint_uses_reply_token(self):
        runner.POST = lambda url, body, headers: (202, {"accepted": True})
        reg.upsert_agent("网页机器人", "http", endpoint="http://127.0.0.1:9/task")
        J.submit("网页机器人", "慢慢查")
        runner.drain("网页机器人")
        job = J.load_jobs()[-1]
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(body):
                req = urllib.request.Request("http://127.0.0.1:%d/v1/task/result" % httpd.server_address[1],
                                             data=json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return r.status
                except urllib.error.HTTPError as e:
                    e.close()
                    return e.code
            self.assertEqual(post({"id": job["id"], "reply_token": "错", "result": "x"}), 403)
            self.assertEqual(post({"id": job["id"], "reply_token": job["reply_token"], "result": "查完了"}), 200,
                             "不用枢纽令牌，用这张单的 reply_token")
            self.assertEqual(J.load(job["id"])["status"], "done")
        finally:
            httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
