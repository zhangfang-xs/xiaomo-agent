# -*- coding: utf-8 -*-
"""微信模块里不碰界面的部分，以及「开源代码里不许有私人信息」的检查。"""
import os
import re
import unittest

import _env


class WechatPureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.name != "nt":
            raise unittest.SkipTest("只在 Windows 上导入 uiautomation")
        from xiaomo.wechat import ui
        cls.ui = ui

    def test_target_from_config(self):
        self.assertEqual(self.ui.target(), "老板（备注）")
        self.assertEqual(self.ui.allowed_sessions(), {"老板（备注）", "文件传输助手"})

    def test_new_since_anchor(self):
        before = [("a", "1"), ("a", "2"), ("a", "3")]
        after = [("a", "2"), ("a", "3"), ("b", "新")]
        self.assertEqual(self.ui.new_since(before, after), [("b", "新")])
        self.assertEqual(self.ui.new_since([], after), after)

    def test_same_text(self):
        self.assertTrue(self.ui.same_text("第一行\n第二行", "第一行\r\n第二行"))
        self.assertFalse(self.ui.same_text("别的", "要发的"))

    def test_put_back_minimizes_unless_owner_was_using(self):
        """真机测试：回复完、发完结果、电话挂了以后，微信一直开在桌面上。主人没在用的要缩回去。"""
        ui, calls = self.ui, []

        class FakeU:
            def __init__(self, fg, iconic):
                self.fg, self.iconic = fg, iconic

            def GetForegroundWindow(self):
                return self.fg

            def IsIconic(self, h):
                return self.iconic

            def ShowWindow(self, h, cmd):
                calls.append(("show", h, cmd))

        saved_u, saved_untop = ui.u, ui.untop
        ui.untop = lambda h: calls.append(("untop", h))
        conf = _env.config.load().setdefault("wechat", {})
        conf["minimize_after"] = "auto"
        try:
            for fg, iconic, want_min in ((5, False, False), (9, False, True), (5, True, True)):
                calls.clear()
                ui.u = FakeU(fg, iconic)
                snap = ui.window_snapshot(5)
                ui.put_back(snap, 5)
                self.assertEqual(("show", 5, 6) in calls, want_min, (fg, iconic))
                self.assertIn(("untop", 5), calls)
            conf["minimize_after"] = "always"            # 默认：助理号一律缩回去，哪怕动之前它在最前面
            calls.clear()
            ui.u = FakeU(5, False)
            ui.put_back(ui.window_snapshot(5), 5)
            self.assertIn(("show", 5, 6), calls)
            conf["minimize_after"] = "never"
            calls.clear()
            ui.put_back(ui.window_snapshot(5), 5)
            self.assertNotIn(("show", 5, 6), calls)
        finally:
            ui.u, ui.untop = saved_u, saved_untop
            conf.pop("minimize_after", None)

    def test_failed_send_marker(self):
        self.assertTrue(self.ui.is_failed_send("发送失败 候选等你确认"))
        self.assertTrue(self.ui.is_failed_send("發送失敗 老板"))
        self.assertFalse(self.ui.is_failed_send("发送失败了吗？"), "主人自己问「发送失败了吗」不算")


# 开源版里不该出现的东西。这里只放通用的样子；作者自己的私人词（名字、路径、账号……）写在
# 不进 git 的本机文件里（默认 开发记录/隐私词.txt，或环境变量 XIAOMO_PRIVACY_WORDS 指定），一行一个，
# 免得这份清单本身把私人信息公开出去。
GENERIC = [
    (r"[A-Za-z]:\\\\", "本机盘符路径"),
    (r"wxid_[A-Za-z0-9]", "微信号"),
    (r"[\w.+-]+@(?!users\.noreply\.github\.com|anthropic\.com|example\.com)[\w-]+\.[A-Za-z][\w.]*", "邮箱"),
    (r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b", "IP 地址"),
    (r"(?<!\d)1[3-9]\d{9}(?!\d)", "手机号"),
    (r"sk-(?!abcdefghijklmnop)[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,}|LTAI[0-9A-Za-z]{10,}", "像密钥"),
]
HANDLE = re.compile("[账賬]房\u5148\u751f")      # 作者的开源网名（账房＋两个字），可以出现


def private_words():
    p = os.environ.get("XIAOMO_PRIVACY_WORDS") or os.path.join(_env.ROOT, "开发记录", "隐私词.txt")
    try:
        with open(p, encoding="utf-8-sig") as f:
            return [x.strip() for x in f if x.strip() and not x.lstrip().startswith("#")]
    except OSError:
        return []


SKIP_DIRS = {".git", "reference", "开发记录", "state", "venv", ".venv", "__pycache__", ".claude", ".superpowers"}
MUST_IGNORE = ["reference/x.py", "开发记录/x.md", "开发记录/隐私词.txt", "state/x.json", ".env", "config.toml", "hub_token.txt"]


def _git(*args):
    import subprocess
    try:
        r = subprocess.run(["git", *args], cwd=_env.ROOT, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r if os.path.isdir(os.path.join(_env.ROOT, ".git")) else None


def published_files():
    """会进 git 的文件：有 git 就问 git（已跟踪＋没忽略的新文件），没有就走目录、跳过忽略的文件夹。"""
    r = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if r is not None and r.returncode == 0:
        return [os.path.join(_env.ROOT, x) for x in r.stdout.decode("utf-8").split("\0") if x]
    out = []
    for d, dirs, fs in os.walk(_env.ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        out += [os.path.join(d, f) for f in fs if f != ".env" and not f.endswith((".pyc", ".log"))]
    return out


class PrivacyTests(unittest.TestCase):
    def test_no_personal_info_in_published_files(self):
        hits = []
        files = published_files()
        words = private_words()
        self.assertTrue(any(f.endswith("README.md") for f in files))
        for f in files:
            if not os.path.isfile(f):
                continue
            try:
                with open(f, encoding="utf-8") as fh:
                    text = fh.read()
            except UnicodeDecodeError:
                continue                                       # 图片之类
            text = HANDLE.sub("作者", text)
            pats = [(p, why) for p, why in GENERIC] + [(re.escape(w), "私人词") for w in words]
            for pat, why in pats:
                for m in re.finditer(pat, text, re.I if why == "私人词" else 0):
                    line = text[:m.start()].count("\n") + 1
                    hits.append("%s:%d %s" % (os.path.relpath(f, _env.ROOT), line, why))   # 不把词本身打出来
        self.assertEqual(hits, [], "开源文件里有私人信息")

    def test_private_folders_are_ignored(self):
        r = _git("-c", "core.quotepath=false", "check-ignore", "--no-index", *MUST_IGNORE)
        if r is None:
            self.skipTest("没有 git 仓库")
        ignored = set(r.stdout.decode("utf-8").split())
        self.assertEqual(sorted(set(MUST_IGNORE) - ignored), [], ".gitignore 漏了私人文件夹")


if __name__ == "__main__":
    unittest.main()
