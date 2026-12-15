# -*- coding: utf-8 -*-
"""设置页：改 config.toml 只动那一行、检查输入、密钥写进 .env 且不回传、通讯枢纽上的页面和接口、桌面图标的启动器。
全是假的：不碰微信、不起后台程序、不连网（试听用假的合成）。"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import _env
from xiaomo import config
from xiaomo.hub import registry as reg
from xiaomo.hub import server
from xiaomo.settings import api, programs, store

def rd(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


EXAMPLE = ('# 顶部注释\n[owner]\nname = "主人"          # 助理怎么称呼你\nchat_title = "主人"\n\n'
           '[voice]\nreply = "auto"   # 回复方式\n# voice = "x"\n\n[call]\nauto_answer = true\n')


class TempConfig(unittest.TestCase):
    """每个测试用自己的 config.toml，不影响别的测试（它们靠「老板」「阿茉」这套配置）。"""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="xiaomo_settings_")
        self.cfg = os.path.join(self.dir, "config.toml")
        with open(self.cfg, "w", encoding="utf-8") as f:
            f.write(EXAMPLE)
        os.environ["XIAOMO_CONFIG"] = self.cfg
        config.load(force=True)
        self.env = store.env_path()
        self.env_before = rd(self.env) if os.path.exists(self.env) else None
        os.environ.pop(store.KEY_NAME, None)

    def tearDown(self):
        os.environ.pop("XIAOMO_CONFIG", None)
        os.environ.pop(store.KEY_NAME, None)
        if self.env_before is None:
            if os.path.exists(self.env):
                os.remove(self.env)
        else:
            with open(self.env, "w", encoding="utf-8") as f:
                f.write(self.env_before)
        config.load(force=True)


class TomlEditTests(unittest.TestCase):
    def test_changes_only_that_line_and_keeps_comment(self):
        out = store.set_toml_value(EXAMPLE, "owner", "name", "老板")
        self.assertIn('name = "老板"          # 助理怎么称呼你\n', out)
        self.assertEqual(out.replace('name = "老板"', 'name = "主人"', 1), EXAMPLE, "别的行一个字都不变")

    def test_adds_missing_key_and_section(self):
        out = store.set_toml_value(EXAMPLE, "voice", "voice", "Tina")
        self.assertIn('reply = "auto"   # 回复方式\n# voice = "x"\nvoice = "Tina"\n', out, "加在这一节末尾，注释掉的那行不当真")
        out = store.set_toml_value(EXAMPLE, "models", "text", "qwen-max")
        self.assertTrue(out.endswith('\n[models]\ntext = "qwen-max"\n'))

    def test_quotes_bools_and_crlf(self):
        out = store.set_toml_value(EXAMPLE.replace("\n", "\r\n"), "call", "auto_answer", False)
        self.assertIn("auto_answer = false\r\n", out)
        out = store.set_toml_value(EXAMPLE, "owner", "name", '老"板\\')
        import tomllib
        self.assertEqual(tomllib.loads(out)["owner"]["name"], '老"板\\', "引号、反斜杠转义后读回来一样")


class StoreTests(TempConfig):
    def test_update_writes_and_takes_effect(self):
        vals, errs = store.update({"owner.name": "老板", "voice.voice": "Tina", "call.auto_answer": False})
        self.assertEqual(errs, {})
        self.assertEqual((vals["owner.name"], vals["voice.voice"], vals["call.auto_answer"]), ("老板", "Tina", False))
        self.assertEqual(config.get("voice", "voice"), "Tina", "config 自己发现文件改了，下一条就生效")
        self.assertIn("# 顶部注释", rd(self.cfg))

    def test_bad_input_writes_nothing(self):
        before = rd(self.cfg)
        _vals, errs = store.update({"owner.name": "", "voice.reply": "loud", "hub.port": 1, "voice.voice": "Tina"})
        self.assertEqual(set(errs), {"owner.name", "voice.reply", "hub.port"})
        self.assertEqual(rd(self.cfg), before, "有一项不对就全不写")
        self.assertIsNotNone(store.check("voice.voice", "Tina; rm -rf")[1])
        self.assertIsNotNone(store.check("owner.chat_title", "a\nb")[1])

    def test_missing_config_copied_from_example(self):
        os.remove(self.cfg)
        example = os.path.join(config.home(), "config.example.toml")
        made = not os.path.exists(example)
        if made:
            with open(example, "w", encoding="utf-8") as f:
                f.write(EXAMPLE)
        try:
            store.update({"assistant.name": "阿茉"})
            text = rd(self.cfg)
            self.assertIn("[owner]", text)
            self.assertIn('[assistant]\nname = "阿茉"', text)
        finally:
            if made:
                os.remove(example)

    def test_key_goes_to_env_file_only(self):
        self.assertEqual(store.key_status(), "")
        with open(self.env, "w", encoding="utf-8") as f:
            f.write("# 说明\nOTHER=1\nDASHSCOPE_API_KEY=\n")
        self.assertEqual(store.key_status(), "", "空的不算填了")
        self.assertIsNone(store.set_key("sk-test0123456789"))
        text = rd(self.env)
        self.assertEqual(text, "# 说明\nOTHER=1\nDASHSCOPE_API_KEY=sk-test0123456789\n", "别的行原样留着")
        self.assertEqual(store.key_status(), "file")
        self.assertEqual(config.secret(store.KEY_NAME), "sk-test0123456789")
        self.assertIsNotNone(store.set_key("有 空格"))
        self.assertIsNotNone(store.set_key(""))

    def test_voices_list(self):
        vs = store.voices()
        ids = [v["voice"] for v in vs]
        self.assertIn("Tina", ids)
        self.assertIn("longanlingxin", ids, "默认音色在列表里")
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(store.check("voice.voice", v)[1] is None for v in ids), "列表里的音色名都能通过检查")


class ApiTests(TempConfig):
    def test_overview_has_no_secret(self):
        store.set_key("fake-key-0123456789")
        code, j = api.get("/v1/settings", {})
        self.assertEqual(code, 200)
        self.assertEqual(j["key"], "file")
        self.assertNotIn("fake-key", json.dumps(j, ensure_ascii=False), "密钥不回传给页面")
        self.assertGreaterEqual(len(j["voices"]), 50)

    def test_preview_needs_key_and_returns_wav(self):
        code, j = api.post("/v1/settings/preview", {"voice": "Tina"})
        self.assertEqual(code, 400)
        store.set_key("fake-key-0123456789")
        from xiaomo.voice import speech
        saved = speech.synth
        seen = {}
        speech.synth = lambda text, voice=None: seen.update(text=text, voice=voice) or b"\x00\x00" * 2400
        try:
            code, wav = api.post("/v1/settings/preview", {"voice": "Tina", "text": "长" * 200})
        finally:
            speech.synth = saved
        self.assertEqual(code, 200)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertEqual((seen["voice"], len(seen["text"])), ("Tina", api.PREVIEW_MAX), "试听的字数有上限")

    def test_start_needs_key(self):
        code, j = api.post("/v1/programs", {"action": "start", "parts": ["text"]})
        self.assertEqual(code, 400)
        self.assertIn("API Key", j["error"])
        code, j = api.post("/v1/programs", {"action": "explode"})
        self.assertEqual(code, 400)

    def test_logs_only_known_names(self):
        self.assertEqual(api.get("/v1/logs", {"name": ["../../.env"]})[0], 400)
        os.makedirs(config.state_path("logs"), exist_ok=True)
        with open(config.state_path("logs", "hub.server.log"), "w", encoding="utf-8") as f:
            f.write("\n".join("第%d行" % i for i in range(100)))
        code, j = api.get("/v1/logs", {"name": ["hub.server"], "n": ["3"]})
        self.assertEqual(j["text"], "第97行\n第98行\n第99行")


class ChatStatusTests(unittest.TestCase):
    """真机端到端测试：备注名还是默认的「主人」时，文字助理在后台一直打不开会话，设置页上却看不出来。"""

    def setUp(self):
        _env.clean_state()
        from xiaomo.assistant import watcher
        self.w = watcher
        watcher._CHAT_OK["v"] = None

    def test_written_on_change_and_read_by_api(self):
        self.assertIsNone(api.chat_status())
        self.w.chat_status(False, "主人")
        p = config.state_path("chat_status.json")
        first = os.path.getmtime(p)
        os.utime(p, (first - 100, first - 100))
        self.w.chat_status(False, "主人")
        self.assertEqual(os.path.getmtime(p), first - 100, "没变化就不重写")
        c = api.chat_status()
        self.assertEqual((c["ok"], c["title"]), (False, "主人"))
        self.w.chat_status(True, "老板（备注）")
        self.assertEqual(api.chat_status()["title"], "老板（备注）")
        self.assertIn("chat", api.get("/v1/programs", {})[1])

    def test_page_warns(self):
        from xiaomo.settings import page
        html = page.html()
        self.assertIn("找不到「", html)
        self.assertIn('rel="icon"', html, "有网页小图标")


class ProgramsTests(unittest.TestCase):
    def test_start_skips_running_and_spawns_rest(self):
        saved = programs.running
        programs.running = lambda: {"xiaomo.call.watcher": [1]}
        spawned = []
        try:
            msgs = programs.start(["text", "call"], spawn=lambda m, out, err: spawned.append((m, os.path.basename(out))))
        finally:
            programs.running = saved
        self.assertEqual(spawned, [("xiaomo.assistant.watcher", "assistant.watcher.log"),
                                   ("xiaomo.call.realtime", "call.realtime.log")])
        self.assertEqual(sum("已在跑" in m for m in msgs), 1)

    def test_only_counts_this_copy(self):
        """同一台电脑装了两份：只认工作文件夹或 XIAOMO_HOME 是自己主目录的进程。"""
        import psutil

        class P:
            def __init__(self, cwd, env=None, err=False):
                self._cwd, self._env, self._err = cwd, env or {}, err

            def cwd(self):
                if self._err:
                    raise psutil.AccessDenied()
                return self._cwd

            def environ(self):
                if self._err:
                    raise psutil.AccessDenied()
                return self._env
        home = config.home()
        self.assertTrue(programs.same_home(P(home)))
        self.assertTrue(programs.same_home(P(r"C:\elsewhere", {"XIAOMO_HOME": home + os.sep})))
        self.assertFalse(programs.same_home(P(r"D:\another\xiaomo-agent")), "别的那份不算")
        self.assertFalse(programs.same_home(P(home, err=True)), "看不到就不算，不去停它")

    def test_module_from_cmdline(self):
        self.assertEqual(programs._module_of(["python.exe", "-m", "xiaomo.hub.server"]), "xiaomo.hub.server")
        self.assertIsNone(programs._module_of(["python.exe", "-m", "other.thing"]))
        self.assertIsNone(programs._module_of(None))


class HubPageTests(unittest.TestCase):
    """真起通讯枢纽（随机端口）：页面不要令牌但要本机地址；设置接口要令牌。"""

    @classmethod
    def setUpClass(cls):
        _env.clean_state()
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, path, token=True, host=None, method="GET", body=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + reg.read_token()
        if host:
            headers["Host"] = host
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.headers.get("Content-Type"), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    def test_page_served_without_token(self):
        code, ctype, raw = self.req("/settings", token=False)
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        page = raw.decode("utf-8")
        self.assertIn("小茉 <span>· 微信智能助理</span>", page)
        self.assertNotIn(reg.read_token(), page, "页面里没有令牌")
        self.assertNotIn("innerHTML", page, "动态内容一律当文字放，不当 HTML")

    def test_foreign_host_refused(self):
        self.assertEqual(self.req("/settings", token=False, host="evil.example:%d" % self.port)[0], 403)
        self.assertEqual(self.req("/v1/settings", host="evil.example")[0], 403)

    def test_settings_api_needs_token(self):
        self.assertEqual(self.req("/v1/settings", token=False)[0], 401)
        code, _c, raw = self.req("/v1/settings")
        self.assertEqual(code, 200)
        j = json.loads(raw)
        self.assertEqual(j["values"]["owner.name"], "老板")
        self.assertEqual(self.req("/v1/settings/key", token=False, method="POST", body={"key": "sk-x0123456789"})[0], 401)


class AppTests(unittest.TestCase):
    def test_opens_settings_with_token_and_starts_hub_if_needed(self):
        from xiaomo import app
        import webbrowser
        saved = (app.hub_alive, webbrowser.open, programs.start, store.key_status)
        alive, opened, started = [False], [], []
        app.hub_alive = lambda: alive[0]
        webbrowser.open = lambda url: opened.append(url)
        programs.start = lambda parts, spawn=None: started.append(list(parts)) or alive.__setitem__(0, True) or []
        store.key_status = lambda: ""
        try:
            self.assertEqual(app.main([]), 0)
        finally:
            app.hub_alive, webbrowser.open, programs.start, store.key_status = saved
        self.assertEqual(started, [["hub"]], "没填密钥：只起枢纽，不起文字和电话")
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("http://127.0.0.1:"))
        self.assertIn("/settings#t=" + reg.read_token(), opened[0], "通行码放在 # 后面，不发给服务器、不进日志")


if __name__ == "__main__":
    unittest.main()
