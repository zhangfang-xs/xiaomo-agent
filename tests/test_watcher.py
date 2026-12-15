# -*- coding: utf-8 -*-
"""文字监视和回复：假模型、假界面，不连微信、不调大模型。"""
import json
import os
import unittest

import _env
from xiaomo import config, memory
from xiaomo.assistant import agent, tools, watcher

T = "mmui::ChatTextItemView"
V = "mmui::ChatVoiceItemView"
B = "mmui::ChatBubbleItemView"


class FakeModel:
    """按顺序吐出预先写好的回复；记下每次收到的消息。"""

    def __init__(self, *replies):
        self.replies, self.bodies = list(replies), []

    def __call__(self, body, timeout=60):
        self.bodies.append(body)
        r = self.replies.pop(0)
        if isinstance(r, dict):
            return {"choices": [{"message": r}]}
        return {"choices": [{"message": {"content": r}}]}


class Base(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.sent, self.voiced, self.heard = [], [], {}
        self.saved = (watcher.send_reply, agent.post, watcher.transcribe)
        watcher.send_reply = self.fake_send
        watcher.transcribe = lambda h, w, cls, name, fp="": self.heard.get(name)

    def fake_send(self, h, w, text, as_voice=False):
        (self.voiced if as_voice else self.sent).append(text)
        return True

    def tearDown(self):
        watcher.send_reply, agent.post, watcher.transcribe = self.saved


class AgentTests(Base):
    def test_plain_reply_uses_memory_and_names(self):
        agent.post = model = FakeModel("下午三点。")
        memory.append("owner", "明天几点开会？")
        self.assertEqual(agent.reply_to("明天几点开会？"), "下午三点。")
        sys_prompt = model.bodies[0]["messages"][0]["content"]
        self.assertIn("阿茉", sys_prompt)
        self.assertIn("老板", sys_prompt)
        self.assertEqual(model.bodies[0]["messages"][-1], {"role": "user", "content": "明天几点开会？"})

    def test_tool_call_then_answer(self):
        agent.post = FakeModel({"content": "", "tool_calls": [{"id": "1", "function": {"name": "remember",
                                "arguments": json.dumps({"text": "老板不吃香菜"}, ensure_ascii=False)}}]},
                               "好，记住了。")
        self.assertEqual(agent.reply_to("记住我不吃香菜"), "好，记住了。")
        self.assertEqual([f["text"] for f in tools.load_facts()], ["老板不吃香菜"])
        self.assertIn("老板不吃香菜", tools.facts_prompt())

    def test_fake_call_nudged_once(self):
        agent.post = model = FakeModel("【get_time】已调用", {"content": "", "tool_calls": [
            {"id": "1", "function": {"name": "get_time", "arguments": "{}"}}]}, "现在下午两点。")
        self.assertEqual(agent.reply_to("几点了"), "现在下午两点。")
        self.assertEqual(len(model.bodies), 3)

    def test_fake_call_twice_admits_failure(self):
        agent.post = FakeModel("已调用 get_time", "已调用 get_time")
        self.assertIn("没办成", agent.reply_to("几点了"))

    def test_claimed_dispatch_without_tool_is_nudged(self):
        """真机全流程测试抓到：没调 dispatch_task 就回「已交给 Claude，编号 J…」。"""
        from xiaomo.hub import registry as reg
        reg.upsert_agent("Claude", "cli", preset="claude-code")
        saved = __import__("xiaomo.dispatch.jobs", fromlist=["x"]).SPAWN
        from xiaomo.dispatch import jobs
        jobs.SPAWN = lambda name: None
        try:
            agent.post = model = FakeModel(
                "已交给Claude，编号J20261214_203328_claude，结果会直接发给你。",
                {"content": "", "tool_calls": [{"id": "1", "function": {
                    "name": "dispatch_task", "arguments": '{"to": "Claude", "task": "算19×21"}'}}]},
                "已交给 Claude，办完发你。")
            self.assertEqual(agent.reply_to("让 Claude 算一下 19 乘以 21"), "已交给 Claude，办完发你。")
        finally:
            jobs.SPAWN = saved
        self.assertEqual(len(model.bodies), 3)
        self.assertTrue(any("还没办" in (m.get("content") or "") for m in model.bodies[1]["messages"]), "追问过一次")
        self.assertEqual(len(jobs.load_jobs()), 1, "真交出去了一件")

    def test_claimed_remember_twice_admits(self):
        agent.post = FakeModel("已记住：明天买牛奶。", "好的，已经记下了。")
        out = agent.reply_to("帮我记一下明天买牛奶")
        self.assertIn("还没记下", out)
        self.assertEqual(tools.load_facts(), [])

    def test_real_tool_backs_claim(self):
        agent.post = model = FakeModel(
            {"content": "", "tool_calls": [{"id": "1", "function": {"name": "remember", "arguments": '{"text": "明天买牛奶"}'}}]},
            "已记住：明天买牛奶。")
        self.assertEqual(agent.reply_to("帮我记一下明天买牛奶"), "已记住：明天买牛奶。")
        self.assertEqual(len(model.bodies), 2, "真调过工具就不再追问")

    def test_fake_agent_result_blocked(self):
        """真机测试抓到：派出去 12 秒，模型自己回「【Claude 办完了】SVG 已转成 PNG……」。"""
        agent.post = FakeModel("【Claude 办完了】转成PNG 老板，已转好。", "【Claude 办完了】已转好。")
        out = agent.reply_to("好了没")
        self.assertNotIn("办完了】", out)
        self.assertEqual(out, "交出去的事还在办，办完它会直接把结果发给你。")
        self.assertEqual(agent.unbacked_claim("【Claude 办完了】x", {"dispatch_task"}), "办完（那是智能体办完后才会发来的）",
                         "就算这一轮真派过活，也不能自己写结果")

    def test_empty_promise_needs_a_tool(self):
        """真机测试：问「Claude 在忙什么」只回「正在查。」，什么都没调，之后也没人再管。"""
        self.assertTrue(agent.unbacked_claim("正在查。", set()))
        self.assertTrue(agent.unbacked_claim("好的，我这就去查", set()))
        self.assertIsNone(agent.unbacked_claim("正在查。", {"task_status"}))
        self.assertIsNone(agent.unbacked_claim("Claude 现在没有在办的事。", set()))
        agent.post = model = FakeModel("正在查。", {"content": "", "tool_calls": [
            {"id": "1", "function": {"name": "task_status", "arguments": "{}"}}]}, "它手上没事，交代的都办完了。")
        self.assertEqual(agent.reply_to("Claude 在忙什么"), "它手上没事，交代的都办完了。")
        self.assertEqual(len(model.bodies), 3)

    def test_citing_a_real_old_job_is_not_fake(self):
        """真机测试：主人问「怎么没回我」，模型引用了真的旧回执，被当成编的，最后回「其实还没交出去」。"""
        from xiaomo.dispatch import jobs
        jobs.save({"id": "J20261215_001237_claude", "agent": "Claude", "task": "查", "status": "done", "created": 0})
        agent.post = FakeModel("【这是当时交办成功后工具给的回执；以后要交办必须重新调用工具，不能照抄这句或编号】"
                               "已交给 Claude，编号 J20261215_001237_claude。")
        out = agent.reply_to("怎么没回我")
        self.assertEqual(out, "已交给 Claude。")
        self.assertNotIn("J2026", out, "不报编号")
        agent.post = FakeModel("已交给Claude，编号J20991231_000000_claude。", "已交给Claude，编号J20991231_000000_claude。")
        self.assertIn("还没交出去", agent.reply_to("交了吗"), "编出来的编号照样拦")

    def test_redo_must_call_a_tool(self):
        """真机测试：模型照抄旧回执说「已交给 Claude」，提醒一次后又抄一遍，事情没交出去。重来那一次必须调工具。"""
        agent.post = model = FakeModel(
            "已交给 Claude，编号 J20261215_130219_claude。",
            {"content": "", "tool_calls": [{"id": "1", "function": {"name": "task_status", "arguments": "{}"}}]},
            "它手上没有在办的事。")
        self.assertEqual(agent.reply_to("好的"), "它手上没有在办的事。")
        self.assertEqual([b["tool_choice"] for b in model.bodies], ["auto", "required", "auto"],
                         "只有重来那一次强制调工具，拿到结果后放开，不然会一直调工具")

    def test_redo_falls_back_when_required_not_supported(self):
        class Picky(FakeModel):
            def __call__(self, body, timeout=60):
                if body["tool_choice"] == "required":
                    self.bodies.append(body)
                    raise RuntimeError("400 tool_choice not supported")
                return super().__call__(body, timeout)
        agent.post = model = Picky("已交给 Claude。", "已交给 Claude。")
        self.assertIn("还没交出去", agent.reply_to("交了吗"), "不认 required 就照旧提醒，最后照实说")
        self.assertEqual([b["tool_choice"] for b in model.bodies], ["auto", "required", "auto"])

    def test_unbacked_claim_patterns(self):
        self.assertEqual(agent.unbacked_claim("已交给Claude，编号J20261214_203328_claude", set()), "交出去")
        self.assertIsNone(agent.unbacked_claim("已交给Claude", {"dispatch_task"}))
        self.assertIsNone(agent.unbacked_claim("交代给 Claude 的那件正在办", set()))
        self.assertEqual(agent.unbacked_claim("好的，已經記下了", set()), "记下")
        self.assertIsNone(agent.unbacked_claim("现在下午两点。", set()))

    def test_model_down_safe_reply(self):
        def down(body, timeout=60):
            raise agent.ModelError("没有配置")
        agent.post = down
        self.assertIn("连不上", agent.reply_to("在吗"))

    def test_secret_not_remembered(self):
        self.assertIn("不记", tools.remember("我的银行卡密码是 123456"))
        self.assertEqual(tools.load_facts(), [])

    def test_bad_tool_args(self):
        self.assertIn("不是合法 JSON", tools.call("remember", "{oops")[0])
        self.assertIn("没有这个工具", tools.call("nope", "{}")[0])


class WatcherTests(Base):
    history = [(T, "早上好"), (T, "早，今天有什么安排？")]

    def first_seen(self):
        return watcher.remember_visible({}, list(self.history), mark_all=True)

    def test_new_message_replied_and_recorded(self):
        agent.post = FakeModel("今天晴，22 度。")
        st = watcher.process(self.first_seen(), self.history + [(T, "帮我看下天气")])
        self.assertEqual(self.sent, ["今天晴，22 度。"])
        turns = [(t["role"], t["text"]) for t in memory.load()["turns"]]
        self.assertEqual(turns, [("owner", "帮我看下天气"), ("assistant", "今天晴，22 度。")])
        self.assertIn("今天晴，22 度。", st["recent_outbounds"])

    def test_history_not_replied(self):
        agent.post = FakeModel()
        watcher.process(self.first_seen(), list(self.history))
        self.assertEqual(self.sent, [])

    def test_own_reply_not_answered_again(self):
        agent.post = FakeModel("今天晴，22 度。")
        st = watcher.process(self.first_seen(), self.history + [(T, "帮我看下天气")])
        items = self.history + [(T, "帮我看下天气"), (T, "今天晴，22 度。")]
        watcher.process(st, items)
        self.assertEqual(self.sent, ["今天晴，22 度。"], "自己回的那句出现在聊天页上，不能当成主人又说了一句")

    def test_other_program_message_not_answered(self):
        notice = "提醒：明天 9 点有个会，地点在三楼会议室，记得带上周报和预算表。"
        memory.record_outbound(notice, sender="通知程序")
        agent.post = FakeModel()
        watcher.process(self.first_seen(), self.history + [(T, notice)])
        self.assertEqual(self.sent, [])

    def test_failed_send_not_answered(self):
        agent.post = FakeModel()
        watcher.process(self.first_seen(), self.history + [(T, "发送失败 日程提醒：明天截止")])
        self.assertEqual(self.sent, [], "本机没发出去的消息不是主人的话（曾因此循环派活）")

    def test_media_recorded_not_replied(self):
        agent.post = FakeModel()
        watcher.process(self.first_seen(), self.history + [(B, "文件\n预算表.xlsx\n43.8K")])
        self.assertEqual(self.sent, [])
        self.assertEqual(memory.load()["turns"][-1]["text"], "[发来文件：预算表.xlsx]")

    def test_voice_unheard_says_so_once(self):
        agent.post = FakeModel()
        st = watcher.process(self.first_seen(), self.history + [(V, '语音3"秒未播放')])
        self.assertEqual(self.sent, [watcher.VOICE_UNHEARD], "听不清就照实说，不瞎猜")
        self.assertEqual(memory.load()["turns"][0]["text"], "[发来语音条 1 条，没听清]")
        watcher.process(st, self.history + [(V, '语音3"秒已播放')])
        self.assertEqual(len(self.sent), 1, "同一条语音点开以后不能再回一次")

    def test_voice_heard_replied_by_voice(self):
        self.heard['语音4"秒未播放'] = "明天提醒我交房租"
        agent.post = model = FakeModel("好，明天早上提醒你。")
        st = watcher.process(self.first_seen(), self.history + [(V, '语音4"秒未播放')])
        self.assertEqual(self.voiced, ["好，明天早上提醒你。"], "主人发语音就用语音回")
        self.assertEqual(self.sent, [])
        self.assertIn("明天提醒我交房租", model.bodies[0]["messages"][-1]["content"])
        turns = memory.load()["turns"]
        self.assertEqual((turns[0]["kind"], turns[1]["kind"]), ("voice", "voice"))
        self.assertTrue(st.get("voice_replied"), "下一次查看要把自己发的语音条记成已处理")

    def test_owner_voice_while_assistant_sends_is_answered(self):
        """真机测试抓到：助理正在发结果时主人发来语音条，恢复后「这段时间的都不回」把它吞了。
        现在只把发出账里记着的、助理自己发的那条语音记成已处理，主人的照常回。"""
        import time as _t
        st = self.first_seen()
        memory.record_outbound("天气结果", kind="voice", sender="Claude", bubble='语音3"秒')
        items = self.history + [(V, '语音5"秒未播放'), (V, '语音3"秒')]
        st = watcher.mark_own_voices(st, items, _t.time() - 60)
        self.heard['语音5"秒未播放'] = "在吗"
        self.heard['语音3"秒'] = "不该被当成主人说的"
        agent.post = model = FakeModel("在。")
        watcher.process(st, items)
        self.assertEqual(self.voiced, ["在。"], "主人的语音照常回，而且只回一次")
        last = model.bodies[0]["messages"][-1]["content"]
        self.assertIn("在吗", last)
        self.assertNotIn("不该被当成主人说的", last)

    def test_own_image_not_taken_as_owners(self):
        """真机测试：派活发回的电路图 PNG 被记成「主人发来图片」。"""
        memory.record_outbound("", kind="file", sender="Claude", files=["电路图.png"])
        st = self.first_seen()
        watcher.process(st, self.history + [("mmui::ChatImageItemView", "图片")])
        turns = memory.load()["turns"]
        self.assertFalse(any("发来图片" in (t.get("text") or "") for t in turns), turns)

    def test_voice_bubble_name_recorded(self):
        memory.record_outbound("好的", kind="voice", sender="assistant", bubble='语音2"秒')
        rec = memory.outbound_records(hours=1)[-1]
        self.assertEqual((rec["kind"], rec["bubble"]), ("voice", '语音2"秒'))

    def test_long_reply_to_voice_goes_as_text(self):
        """真机测试：主人发语音，模型回了一大段（还是转述 Claude 的结果），念出来是好几分钟的语音条。"""
        self.heard['语音4"秒未播放'] = "图画好了吗"
        agent.post = FakeModel("好。" * 120)
        watcher.process(self.first_seen(), self.history + [(V, '语音4"秒未播放')])
        self.assertEqual(self.voiced, [])
        self.assertEqual(len(self.sent), 1)

    def test_voice_reply_mode_text(self):
        config.load().setdefault("voice", {})["reply"] = "text"
        try:
            self.heard['语音2"秒未播放'] = "在吗"
            agent.post = FakeModel("在。")
            watcher.process(self.first_seen(), self.history + [(V, '语音2"秒未播放')])
            self.assertEqual((self.sent, self.voiced), (["在。"], []))
        finally:
            config.load()["voice"].pop("reply", None)

    def test_text_and_voice_merged(self):
        self.heard['语音2"秒未播放'] = "还有牛奶"
        agent.post = model = FakeModel("记下了。")
        watcher.process(self.first_seen(), self.history + [(T, "帮我记一下买面包"), (V, '语音2"秒未播放')])
        self.assertEqual(len(self.sent) + len(self.voiced), 1, "一轮只回一次")
        last = model.bodies[0]["messages"][-1]["content"]
        self.assertIn("买面包", last)
        self.assertIn("还有牛奶", last)

    def test_own_voice_reply_marked_done(self):
        items = self.history + [(V, '语音4"秒未播放'), (V, '语音5"秒')]
        st = watcher.remember_visible({"voice_replied": True}, items, mark_all=True)
        incoming, _ = watcher.I.new_inbound(items, items, st["done_voices"])
        self.assertEqual(incoming, [])

    def test_reset_command(self):
        memory.append("owner", "以前聊的")
        agent.post = FakeModel()
        watcher.process(self.first_seen(), self.history + [(T, "我们从头聊吧")])
        self.assertIn("清掉了", self.sent[0])
        self.assertEqual([t["text"] for t in memory.load()["turns"]], ["我们从头聊吧", self.sent[0]])

    def test_two_messages_merged_one_reply(self):
        agent.post = model = FakeModel("好的。")
        watcher.process(self.first_seen(), self.history + [(T, "帮我记一下"), (T, "明天买牛奶")])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(model.bodies[0]["messages"][-1]["content"], "帮我记一下 明天买牛奶", "会话记忆里换行折成空格")

    def test_send_failure_not_recorded_as_said(self):
        agent.post = FakeModel("今天晴。")
        watcher.send_reply = lambda h, w, text, as_voice=False: False
        watcher.process(self.first_seen(), self.history + [(T, "天气怎么样")])
        self.assertEqual([t["role"] for t in memory.load()["turns"]], ["owner"], "没发出去的回复不能记成说过")

    def test_busy_flags(self):
        self.assertIsNone(watcher.busy_reason())
        with open(config.state_path("in_call.flag"), "w") as f:
            f.write("1")
        self.assertEqual(watcher.busy_reason(), "in_call")
        os.remove(config.state_path("in_call.flag"))
        with open(config.state_path("wx_hub_sent.flag"), "w") as f:
            f.write("1")
        self.assertEqual(watcher.busy_reason(), "hub_sent")

    def test_seen_state_roundtrip(self):
        st = self.first_seen()
        watcher.save_seen(st)
        self.assertEqual(watcher.load_seen()["visible"], [list(x) for x in self.history])


if __name__ == "__main__":
    unittest.main()
