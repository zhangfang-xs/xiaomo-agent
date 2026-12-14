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
