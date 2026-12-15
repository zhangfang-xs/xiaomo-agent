# -*- coding: utf-8 -*-
"""语音条：合成／识别的解析、切声卡的参数、发语音条的安全规矩、通讯枢纽的语音动作。
全用假的：不连网（不设密钥）、不切声卡、不碰微信。"""
import os
import unittest

import _env
from xiaomo import config
from xiaomo.audio import devices, mode as audio_mode
from xiaomo.hub import server
from xiaomo.voice import notes, speech


class SpeechTests(unittest.TestCase):
    def test_parse_asr_shapes(self):
        self.assertEqual(speech.parse_asr({"output": {"choices": [{"message": {"content": "你好"}}]}}), "你好")
        self.assertEqual(speech.parse_asr({"output": {"choices": [{"message": {"content": [{"text": "明天"}, {"text": "见"}]}}]}}), "明天见")
        self.assertEqual(speech.parse_asr({"output": {"text": " 好的 "}}), "好的")
        self.assertEqual(speech.parse_asr({}), "")
        self.assertEqual(speech.parse_asr(None), "")

    def test_wav_header(self):
        wav = speech.pcm_to_wav(b"\x00\x00" * 160)
        self.assertTrue(wav.startswith(b"RIFF") and b"WAVE" in wav[:16])
        self.assertEqual(len(wav), 44 + 320)

    def test_asr_with_fake_post(self):
        seen = {}
        speech.POST = lambda url, body: seen.update(body=body) or {"output": {"text": "收到"}}
        try:
            self.assertEqual(speech.asr(b"\x01\x00" * 100), "收到")
            self.assertTrue(seen["body"]["input"]["messages"][0]["content"][0]["audio"].startswith("data:audio/wav;base64,"))
        finally:
            speech.POST = None

    def test_english_names_get_spaces_before_speaking(self):
        self.assertEqual(speech.speakable("要不交给Claude？"), "要不交给 Claude？")
        self.assertEqual(speech.speakable("已经交给Codex了"), "已经交给 Codex 了")
        self.assertEqual(speech.speakable("用 MCP 接口"), "用 MCP 接口", "已有空格不动")
        self.assertEqual(speech.speakable("3点开会，Wi-Fi密码"), "3点开会，Wi-Fi 密码")

    def test_no_key_no_network(self):
        with self.assertRaises(RuntimeError):
            speech.synth("你好")
        with self.assertRaises(RuntimeError):
            speech.asr(b"\x01\x00" * 100)
        with self.assertRaises(RuntimeError):
            speech.asr(b"")


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        audio_mode.RUN = lambda args: self.calls.append(args) or (0, "NOW_RENDER=x")

    def tearDown(self):
        audio_mode.RUN = None

    def arg(self, args, flag):
        return args[args.index(flag) + 1] if flag in args else None

    def test_switch_uses_config_names(self):
        ok, _ = audio_mode.switch("call")
        self.assertTrue(ok)
        a = self.calls[0]
        self.assertEqual(self.arg(a, "-Mode"), "call")
        self.assertEqual(self.arg(a, "-CallRender"), "Voicemeeter Input")
        self.assertEqual(self.arg(a, "-CallCapture"), "Voicemeeter Out B2")
        self.assertTrue(self.arg(a, "-StateFile").startswith(config.state_dir()))
        self.assertEqual(self.arg(a, "-File"), os.path.join(_env.ROOT, "scripts", "audio_mode.ps1"),
                         "脚本跟代码在一起，不在运行目录（真机测试抓到过）")
        self.assertTrue(os.path.isfile(self.arg(a, "-File")))
        self.assertNotIn("-NormalRender", a, "没配就恢复切之前记下的设备")

    def test_switch_app_only_and_custom_names(self):
        conf = config.load().setdefault("audio", {})
        conf.update(normal_render="耳机", call_render="VB-Cable")
        try:
            audio_mode.switch("normal", app_only=True)
            a = self.calls[0]
            self.assertIn("-AppOnly", a)
            self.assertEqual(self.arg(a, "-NormalRender"), "耳机")
            self.assertEqual(self.arg(a, "-CallRender"), "VB-Cable")
        finally:
            config.load()["audio"].clear()

    def test_script_exists_and_has_no_fixed_device_ids(self):
        p = os.path.join(_env.ROOT, "scripts", "audio_mode.ps1")
        with open(p, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "Windows PowerShell 5.1 要带 BOM 才认中文")
        self.assertNotIn(b"{0.0.0.00000000}.{", raw, "不能写死某台电脑的设备编号")

    def test_resample_and_stereo(self):
        import numpy as np
        x = (np.arange(240) % 50).astype(np.int16)
        y = devices.resample_int16(x, 24000, 48000)
        self.assertEqual(len(y), 480)
        self.assertEqual(len(devices.to_stereo_bytes(x)), 240 * 2 * 2)
        self.assertEqual(devices.rms(b""), 0.0)
        self.assertGreater(devices.rms(x.tobytes()), 1)


class NotesTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.switched = []
        audio_mode.RUN = lambda args: self.switched.append(args) or (0, "")
        self.saved_block = notes.blocked_reason

    def tearDown(self):
        audio_mode.RUN = None
        notes.blocked_reason = self.saved_block

    def test_clean_transcript(self):
        self.assertEqual(notes.clean_transcript('语音4"秒\n明天提醒我交房租', '语音4"秒'), "明天提醒我交房租")
        self.assertEqual(notes.clean_transcript("12秒\n转文字"), None)
        self.assertEqual(notes.clean_transcript("转换中"), None)
        self.assertEqual(notes.clean_transcript("好的\n12″"), "好的")

    def test_inline_transcript(self):
        self.assertEqual(notes.inline_transcript('语音3"秒帮我记一下，明天买牛奶。'), "帮我记一下，明天买牛奶。")
        self.assertIsNone(notes.inline_transcript('语音3"秒未播放'))
        self.assertIsNone(notes.inline_transcript('语音4"秒已播放'))
        self.assertIsNone(notes.inline_transcript("你好"))

    def test_bubble_renamed_after_read(self):
        """真机全流程测试抓到：读到时叫「语音3"秒未播放」，一秒后微信把转写接上、名字变了，按原名找不到。"""
        class C:
            def __init__(self, cls, name):
                self.ClassName, self.Name = cls, name

        class L:
            def __init__(self, kids):
                self.kids = kids

            def Exists(self, *a):
                return True

            def GetChildren(self):
                return self.kids

        class W:
            def __init__(self, kids):
                self.lst = L(kids)

            def ListControl(self, **k):
                return self.lst

        V = "mmui::ChatVoiceItemView"
        old, new = C(V, '语音3"秒以前那条'), C(V, '语音3"秒帮我记一下，明天买牛奶。')
        w = W([old, C("mmui::ChatTextItemView", "好"), C(V, '语音5"秒别的'), new])
        from xiaomo.wechat import items as I
        fp = I.voice_fingerprint([("mmui::ChatTextItemView", "好"), (V, '语音5"秒'), (V, '语音3"秒未播放')], 2)    # 读到时它前面是「好」和那条 5 秒的
        self.assertIs(notes.find_item(w, V, '语音3"秒未播放', fp), new, "名字变了，按指纹找到")
        self.assertIsNone(notes.find_item(w, V, '语音3"秒未播放'), "两条 3 秒的又没指纹：不猜")
        self.assertIs(notes.find_item(w, V, '语音3"秒以前那条'), old, "名字完全一样的优先")
        self.assertIsNone(notes.find_item(w, V, '语音9"秒未播放'))
        self.assertEqual(notes.transcribe_via_wechat(None, w, V, '语音3"秒未播放', fp=fp), "帮我记一下，明天买牛奶。",
                         "微信已经转好的直接用，不点菜单")

    def test_same_length_voices_not_mixed_up(self):
        """真机测试抓到：主人 7 秒的语音后面紧跟助理 7 秒的语音，按「语音7"秒」找拿成了后一条的转写。"""
        from xiaomo.wechat import items as I
        V, T = "mmui::ChatVoiceItemView", "mmui::ChatTextItemView"
        seen_then = [(T, "好"), (V, '语音4"秒'), (V, '语音7"秒未播放')]
        fp = I.voice_fingerprint(seen_then, 2)
        now = [(T, "好"), (V, '语音4"秒1000×25'), (V, '语音7"秒让cloud帮我查一下天气'), (V, '语音7"秒语音条，25000')]
        self.assertEqual(notes.locate(now, V, '语音7"秒未播放', fp), 2, "按指纹（时长＋前一条）找准")
        self.assertIsNone(notes.locate(now, V, '语音7"秒未播放'), "两条一样长又没指纹：宁可找不到也不拿错")
        self.assertEqual(notes.locate(now[:3], V, '语音7"秒未播放'), 2, "只有一条这么长时照样找得到")

    def test_transcribe_uses_name_when_already_transcribed(self):
        self.assertEqual(notes.transcribe(None, None, "V", '语音3"秒明天买牛奶'), "明天买牛奶")

    def test_no_text_no_action(self):
        self.assertFalse(notes.send_voice(None, None, "  "))
        self.assertEqual(notes.LAST_ERROR, "没有要说的字")
        self.assertEqual(self.switched, [])

    def test_in_call_never_touches_audio(self):
        with open(config.state_path("in_call.flag"), "w") as f:
            f.write("1")
        self.assertFalse(notes.send_voice(None, None, "你好"))
        self.assertEqual(notes.LAST_ERROR, "正在通话中")
        self.assertEqual(self.switched, [], "通话中绝不切声卡")

    def test_synth_failure_never_switches_audio(self):
        notes.blocked_reason = lambda: None
        self.assertFalse(notes.send_voice(None, None, "你好"))     # 测试环境没有密钥，合成一定失败
        self.assertIn("合成失败", notes.LAST_ERROR)
        self.assertEqual(self.switched, [], "合成失败时根本不动声卡")


class NoMouseTests(unittest.TestCase):
    """读语音条不动真鼠标：右键、点「转文字」都先投窗口消息；微信不认才用真鼠标，动完光标放回原处。全是假的，不碰微信。"""

    class U:
        def __init__(self):
            self.cursor, self.moves, self.visible = (5, 5), [], set()

        def SetCursorPos(self, x, y):
            self.cursor = (x, y)
            self.moves.append((x, y))

        def mouse_event(self, *a):
            pass

        def IsWindowVisible(self, q):
            return q in self.visible

    def setUp(self):
        from xiaomo.wechat import ui
        self.ui = ui
        self.saved = {k: getattr(ui, k) for k in ("u", "post_click", "tc", "cursor_pos", "click_ctrl")}
        self.saved_notes = {k: getattr(notes, k) for k in ("_visible", "_on_window")}
        self.fu = fu = self.U()
        ui.u, ui.tc = fu, (lambda q: ("Qt51514QWindowToolSaveBits", "Weixin"))
        ui.cursor_pos = lambda: fu.cursor
        notes._on_window = lambda h, x, y: True
        self.posts = []

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.ui, k, v)
        for k, v in self.saved_notes.items():
            setattr(notes, k, v)

    def test_right_click_by_message_no_mouse(self):
        windows = {1}
        notes._visible = lambda: set(windows)
        self.ui.post_click = lambda h, x, y, right=False: self.posts.append((h, x, y, right)) or windows.add(99)
        self.assertEqual(notes._right_click_at(1, 300, 400), [99], "投递右键就弹出了菜单")
        self.assertEqual(self.posts, [(1, 300, 400, True)])
        self.assertEqual(self.fu.moves, [], "真鼠标一下没动")

    def test_right_click_falls_back_to_mouse_and_puts_cursor_back(self):
        windows = {1}
        notes._visible = lambda: set(windows)
        self.ui.post_click = lambda *a, **k: self.posts.append(a)          # 微信不认：没弹菜单
        real = self.fu.SetCursorPos
        self.fu.SetCursorPos = lambda x, y: real(x, y) or ((x, y) == (300, 400) and windows.add(77))
        self.assertEqual(notes._right_click_at(1, 300, 400), [77], "改用真鼠标弹出菜单")
        self.assertEqual(self.fu.moves[0], (300, 400))
        self.assertEqual(self.fu.cursor, (5, 5), "动完光标放回原处")

    def test_menu_item_by_message_then_mouse_fallback(self):
        class Ctl:
            BoundingRectangle = type("R", (), {"left": 10, "right": 30, "top": 40, "bottom": 60})()
        clicked = []
        self.ui.click_ctrl = lambda ctl, owner, fg_ok=None: clicked.append(owner) or True
        self.fu.visible = {50}
        self.ui.post_click = lambda h, x, y, right=False: self.posts.append((h, x, y)) or self.fu.visible.discard(50)
        self.assertTrue(notes.press_menu_item(Ctl(), 50, [50], 1))
        self.assertEqual((self.posts, clicked), ([(50, 20, 50)], []), "投递点击菜单就关了：不用鼠标")
        self.fu.visible = {50}
        self.ui.post_click = lambda *a, **k: None                          # 微信不认：菜单还开着
        self.assertTrue(notes.press_menu_item(Ctl(), 50, [50], 1))
        self.assertEqual(clicked, [50], "菜单还开着才改用鼠标点")

    def test_keep_cursor_restores(self):
        with self.ui.keep_cursor():
            self.fu.SetCursorPos(800, 600)
        self.assertEqual(self.fu.cursor, (5, 5))


class HubVoiceTests(unittest.TestCase):
    def setUp(self):
        self.saved = (server._with_owner_chat, notes.send_voice)
        self.texts = []

        class FakeUI:
            @staticmethod
            def send_text(h, w, text, sender=None):
                self.texts.append(text)
                return True
        server._with_owner_chat = lambda job: job(1, 2, FakeUI)

    def tearDown(self):
        server._with_owner_chat, notes.send_voice = self.saved

    def test_voice_registered(self):
        self.assertIn("voice", server.ACTIONS)

    def test_voice_ok(self):
        notes.send_voice = lambda h, w, text, sender=None, manage_busy=True: True
        ok, msg = server.do_send_voice({"text": "会议改到三点", "from": "日程"})
        self.assertTrue(ok)
        self.assertEqual(self.texts, [])

    def test_voice_falls_back_to_text(self):
        def fail(h, w, text, sender=None, manage_busy=True):
            notes.LAST_ERROR = "找不到播放设备"
            return False
        notes.send_voice = fail
        ok, msg = server.do_send_voice({"text": "会议改到三点"})
        self.assertTrue(ok)
        self.assertIn("找不到播放设备", msg)
        self.assertEqual(self.texts, ["会议改到三点"])
        ok, msg = server.do_send_voice({"text": "会议改到三点", "fallback_text": False})
        self.assertFalse(ok)
        self.assertEqual(len(self.texts), 1, "fallback_text=false 时不改发文字")


if __name__ == "__main__":
    unittest.main()
