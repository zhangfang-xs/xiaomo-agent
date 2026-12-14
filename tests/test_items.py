# -*- coding: utf-8 -*-
"""聊天页气泡的认法（纯函数）。"""
import unittest

import _env  # noqa: F401
from xiaomo.wechat import items as I

T = "mmui::ChatTextItemView"
V = "mmui::ChatVoiceItemView"
B = "mmui::ChatBubbleItemView"


class ClassifyTests(unittest.TestCase):
    def test_kinds(self):
        self.assertTrue(I.is_text_item((T, "明天几点开会")))
        self.assertTrue(I.is_voice_item((V, '语音3"秒未播放')))
        self.assertFalse(I.is_text_item(("mmui::ChatItemView", "12:30")), "时间分割不是文字")
        self.assertFalse(I.is_voice_item((B, "语音通话 通话时长 01:08")), "通话记录不是语音条")
        self.assertEqual(I.classify_media((B, "文件\n预算表.xlsx\n43.8K"))["kind"], "file")
        self.assertEqual(I.classify_media((B, "视频 下载0:03"))["kind"], "video")
        self.assertEqual(I.classify_media((B, "微信红包\n恭喜发财"))["kind"], "money")
        self.assertIsNone(I.classify_media((T, "普通的一句话")))

    def test_failed_send(self):
        self.assertTrue(I.is_failed_send("发送失败 候选等你确认"))
        self.assertFalse(I.is_failed_send("发送失败了吗"))

    def test_voice_fingerprint_ignores_play_state_but_keeps_neighbours(self):
        a = [(T, "第一句"), (V, '语音2"秒未播放')]
        b = [(T, "第一句"), (V, '语音2"秒已播放')]
        c = [(T, "另一句"), (V, '语音2"秒未播放')]
        self.assertEqual(I.voice_fingerprint(a, 1), I.voice_fingerprint(b, 1))
        self.assertNotEqual(I.voice_fingerprint(a, 1), I.voice_fingerprint(c, 1), "同样 2 秒的新语音不能当成旧的")

    def test_media_turn_text(self):
        self.assertEqual(I.media_turn_text([{"kind": "file", "name": "预算表.xlsx"}, {"kind": "image", "name": ""}]),
                         "[发来文件：预算表.xlsx；图片]")


class NewInboundTests(unittest.TestCase):
    old = [(T, "早上好"), (T, "早，今天有什么安排？")]

    def test_new_text_at_bottom(self):
        items = self.old + [(T, "帮我看下天气")]
        out, _ = I.new_inbound(self.old, items, prev_sigs=I.snapshot(self.old))
        self.assertEqual(out, [("text", "帮我看下天气")])

    def test_scrolled_up_history_not_new(self):
        items = [(T, "很久以前的一句"), (T, "早上好"), (T, "早，今天有什么安排？")]
        out, _ = I.new_inbound(self.old, items, prev_sigs=I.snapshot(self.old) + I.snapshot(items[:1]))
        self.assertEqual(out, [])

    def test_same_words_again_still_new(self):
        items = self.old + [(T, "早上好")]
        out, _ = I.new_inbound(self.old, items, prev_sigs=I.snapshot(self.old))
        self.assertEqual(out, [("text", "早上好")], "同一句再发一次也要回")

    def test_failed_send_own_and_ledger_skipped(self):
        items = self.old + [(T, "发送失败 日程提醒：明天截止"), (T, "早，今天有什么安排？今天下午三点开会，记得带材料。"),
                            (T, "这是别的程序发的长通知……")]
        out, _ = I.new_inbound(self.old, items, prev_sigs=I.snapshot(self.old),
                               recent_out=["早，今天有什么安排？今天下午三点开会，记得带材料。"],
                               is_outbound=lambda n: n.startswith("这是别的程序"))
        self.assertEqual(out, [])

    def test_outbound_file_not_media(self):
        items = self.old + [(B, "文件\n周报_第50周.docx\n20K")]
        out, _ = I.new_inbound(self.old, items, prev_sigs=I.snapshot(self.old), out_files=["周报_第50周.docx"])
        self.assertEqual(out, [])
        out2, _ = I.new_inbound(self.old, items, prev_sigs=I.snapshot(self.old))
        self.assertEqual(out2[0][0], "media")

    def test_done_voice_not_repeated(self):
        items = self.old + [(V, '语音4"秒未播放')]
        fp = I.voice_fingerprint(items, 2)
        self.assertEqual(I.new_inbound(self.old, items, done_voices=[fp])[0], [])
        self.assertEqual(I.new_inbound(self.old, items)[0][0][0], "voice")

    def test_merge(self):
        self.assertEqual(I.merge_texts(["a", "a", " b ", ""]), "a\nb")


class VoiceTranscribedTests(unittest.TestCase):
    def test_transcript_appended_same_voice(self):
        V = "mmui::ChatVoiceItemView"
        a = I.voice_stable_sig(V, '语音6"秒未播放')
        self.assertEqual(a, I.voice_stable_sig(V, '语音6"秒'))
        self.assertEqual(a, I.voice_stable_sig(V, '语音6"秒这是测试，听到就好，不用回复。'))
        self.assertNotEqual(a, I.voice_stable_sig(V, '语音7"秒'))

    def test_transcribed_voice_not_new_again(self):
        V, T = "mmui::ChatVoiceItemView", "mmui::ChatTextItemView"
        before = [(T, "早"), (V, '语音6"秒未播放')]
        done = [I.voice_fingerprint(before, 1)]
        after = [(T, "早"), (V, '语音6"秒明天提醒我交房租')]
        out, _ = I.new_inbound(before, after, done)
        self.assertEqual(out, [], "点了转文字以后同一条语音不能再回一次")


class VoiceFingerprintTests(unittest.TestCase):
    def test_same_pattern_later_is_new(self):
        """真机测试抓到：「助理 6 秒语音问 → 主人 5 秒语音答」隔一刻钟又来一次，第二次被当成已处理。"""
        V = "mmui::ChatVoiceItemView"
        first = [(V, '语音10"秒'), (V, '语音6"秒'), (V, '语音5"秒')]
        later = [(V, '语音10"秒'), (V, '语音6"秒'), (V, '语音5"秒'),
                 (V, '语音15"秒'), (V, '语音6"秒'), (V, '语音5"秒未播放')]
        done = [I.voice_fingerprint(first, 2)]
        self.assertNotEqual(I.voice_fingerprint(later, 5), done[0])
        inc, _ = I.new_inbound(first, later, done_voices=done)
        self.assertEqual([e[0] for e in inc].count("voice"), 3, "后面三条都是新的，主人那条 5 秒的不能被吞")


if __name__ == "__main__":
    unittest.main()
