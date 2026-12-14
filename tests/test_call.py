# -*- coding: utf-8 -*-
"""实时电话：通话窗判断、通话状态机、自动接听、实时语音会话事件、打电话流程、通讯枢纽和工具。
全用假的：不连微信、不连模型、不切声卡、不出声。"""
import asyncio
import base64
import json
import os
import time
import unittest

import _env
from xiaomo import config, memory
from xiaomo.call import outbound, realtime, state as S
from xiaomo.call.watcher import Tracker, try_answer
from xiaomo.hub import server
from xiaomo.wechat import voip

OWNER = config.chat_title()


class VoipTests(unittest.TestCase):
    def test_classify(self):
        W = [("mmui::VOIPWindow", "微信音视频通话")]
        self.assertIsNone(voip.classify([], []))
        self.assertEqual(voip.classify(W, ["取消", OWNER]), "ringing")
        self.assertEqual(voip.classify(W, ["挂断"]), "connected")
        self.assertEqual(voip.classify(W, ["00:12"]), "connected", "通话计时也算接通")
        self.assertEqual(voip.classify([("X", "视频通话")], []), "video")
        self.assertEqual(voip.classify(W, ["取消"]), "ringing", "标题里的「音视频通话」不能当成视频")
        self.assertIsNone(voip.classify([("X", "文件传输助手 语音通话")], []))

    def test_is_call_window(self):
        self.assertTrue(voip.is_call_window("VOIPWindow", ""))
        self.assertTrue(voip.is_call_window("Qt51514QWindowIcon", "WeChat", "mmui::VOIPTrayWindow"), "来电小窗")
        self.assertFalse(voip.is_call_window("Qt51514QWindowIcon", "WeChat", "mmui::MainWindow"))
        self.assertFalse(voip.is_call_window("ConsoleWindowClass", "语音通话"))
        self.assertFalse(voip.is_call_window("Notepad", "X:" + chr(92) + "项目" + chr(92) + "语音通话.txt"), "标题是路径的不算")

    def test_records(self):
        self.assertEqual(voip.parse_record("语音通话\n通话时长 01:08")[:2], ("connected", 68))
        self.assertEqual(voip.parse_record("语音通话 通话时长 1:02:03")[:2], ("connected", 3723))
        self.assertEqual(voip.parse_record("语音通话 对方已拒绝")[0], "declined")
        self.assertEqual(voip.parse_record("语音通话 对方无应答")[0], "no_answer")
        self.assertIsNone(voip.parse_record("你好"))
        items = [("T", "早"), ("B", "语音通话 已取消"), ("T", "好")]
        self.assertEqual(voip.last_record(items)[0], "cancelled")

    def test_caller_and_video(self):
        self.assertEqual(voip.caller_of(["微信音视频通话", OWNER, "接听"], OWNER), OWNER)
        self.assertEqual(voip.caller_of(["别人"], OWNER), "")
        self.assertTrue(voip.is_video_call(["邀请你视频通话"]))
        self.assertFalse(voip.is_video_call(["微信音视频通话"]))


class TrackerTests(unittest.TestCase):
    def run_seq(self, tr, seq):
        acts = []
        for t, st in seq:
            acts += [(t, a) for a in tr.step(st, t)]
        return acts

    def test_incoming_answered_then_hung_up(self):
        tr = Tracker()
        acts = self.run_seq(tr, [(0, "ringing")])
        self.assertEqual([a for _, a in acts], ["audio_call", "answer"])
        tr.answered("ok")
        acts = self.run_seq(tr, [(0.5, "ringing"), (1, "connected"), (1.5, "connected"), (2.1, "connected"),
                                 (3, "ringing"), (4, "connected")])
        self.assertEqual([a for _, a in acts], ["start"], "接通满 1 秒才开口；接通后读成 ringing 不算结束")
        acts = self.run_seq(tr, [(5, None), (6, None), (8.1, None)])
        self.assertEqual(sorted(a for _, a in acts), ["audio_normal", "end"])

    def test_no_answer_no_start(self):
        tr = Tracker()
        acts = self.run_seq(tr, [(0, "ringing"), (5, None), (9, None)])
        self.assertNotIn("start", [a for _, a in acts])
        self.assertNotIn("end", [a for _, a in acts])
        self.assertIn("audio_normal", [a for _, a in acts])

    def test_auto_answer_off(self):
        tr = Tracker(auto_answer=False)
        self.assertEqual(tr.step("ringing", 0), ["audio_call"])


class FakeVoip:
    def __init__(self, caller, video=False, connect_after=1):
        self.inc = {"hwnd": 1, "caller": caller, "accept": object(), "video": video, "names": []}
        self.clicks, self.connect_after = 0, connect_after

    def incoming(self):
        return self.inc

    def answer(self, inc):
        self.clicks += 1
        return True

    def state(self):
        return ("connected" if self.clicks >= self.connect_after else "ringing"), []


class AnswerTests(unittest.TestCase):
    def test_only_owner_voice(self):
        sleep = lambda s: None
        self.assertEqual(try_answer(FakeVoip(""), sleep), "skip", "不是主人不接")
        self.assertEqual(try_answer(FakeVoip(OWNER, video=True), sleep), "skip", "视频不自动接")
        v = FakeVoip(OWNER)
        self.assertEqual(try_answer(v, sleep), "ok")
        self.assertEqual(v.clicks, 1)
        self.assertEqual(try_answer(FakeVoip(OWNER, connect_after=99), sleep), "fail")


class StateTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()

    def test_flags_lock_outbound(self):
        self.assertIsNone(S.pop_flag("call_start.flag"))
        S.put_flag("call_start.flag", {"direction": "out"})
        self.assertEqual(S.pop_flag("call_start.flag"), {"direction": "out"})
        self.assertIsNone(S.pop_flag("call_start.flag"), "读一次就删")
        self.assertTrue(S.take_lock())
        self.assertFalse(S.take_lock(), "已经在拨就不能再拨")
        S.drop_lock()
        self.assertFalse(S.lock_held())
        S.write_outbound("要讲的")
        self.assertEqual(S.outbound_script(), "要讲的")
        self.assertEqual(S.outbound_script(max_age=-1), "", "过期的外呼内容不用")
        S.retire_outbound()
        self.assertEqual(S.outbound_script(), "")
        self.assertFalse(S.alive("realtime"))
        S.beat("realtime")
        self.assertTrue(S.alive("realtime"))


class FakePlayer:
    def __init__(self):
        self.got, self.interrupts = [], 0

    def put(self, d):
        self.got.append(d)

    def interrupt(self):
        self.interrupts += 1

    def idle(self):
        return True


def run(coro):
    return asyncio.run(coro)


async def no_sleep(s):
    return None


class SessionTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.sent, self.player, self.hung, self.tools = [], FakePlayer(), [], []

        async def send(o):
            self.sent.append(o)
        self.call = realtime.Call()
        self.sess = realtime.Session(self.call, send, self.player, hang_up=lambda: self.hung.append(1) or "已挂断",
                                     run_tool=lambda n, a: (self.tools.append((n, a)) or "现在 10 点", 0.01),
                                     sleep=no_sleep, hang_delay=0)

    def types(self):
        return [o["type"] for o in self.sent]

    def test_greets_after_session_ready(self):
        run(self.sess.start_call({"direction": "in"}))
        self.assertEqual(self.sent, [], "会话没配好先不说")
        run(self.sess.on_event({"type": "session.updated"}))
        self.assertEqual(self.types(), ["input_audio_buffer.clear", "conversation.item.create", "response.create"])
        text = self.sent[1]["item"]["content"][0]["text"]
        self.assertIn(config.owner_name(), text)
        self.assertIn("打电话进来", text)

    def test_outbound_greeting_reads_script(self):
        S.write_outbound("下午的会改到四点")
        self.sess.ready = True
        run(self.sess.start_call({"direction": "out"}))
        self.assertIn("下午的会改到四点", self.sent[1]["item"]["content"][0]["text"])

    def test_silent_when_not_in_call(self):
        d = base64.b64encode(b"\x01\x00" * 10).decode()
        run(self.sess.on_event({"type": "response.audio.delta", "delta": d}))
        self.assertEqual(self.player.got, [], "不在通话里不出声")
        self.call.begin("in")
        run(self.sess.on_event({"type": "response.audio.delta", "delta": d}))
        self.assertEqual(len(self.player.got), 1)
        run(self.sess.on_event({"type": "input_audio_buffer.speech_started"}))
        self.assertEqual(self.player.interrupts, 1, "对方开口就停")

    def test_tool_call_then_continue(self):
        self.call.begin("in")
        run(self.sess.on_event({"type": "response.function_call_arguments.done", "name": "get_time",
                                "call_id": "c1", "arguments": "{}"}))
        self.assertEqual(self.tools, [("get_time", "{}")])
        self.assertEqual(self.sent[-1]["item"]["output"], "现在 10 点")
        run(self.sess.on_event({"type": "response.done"}))
        self.assertEqual(self.sent[-1]["type"], "response.create", "工具结果回传后请模型接着说")

    def test_owner_speaks_after_goodbye_cancels_hangup(self):
        """真机测试：助理说了「那我先挂了」，主人马上说「等一下，先别挂」，还是挂了。"""
        self.call.begin("in")

        async def scenario():
            await self.sess.on_event({"type": "response.audio_transcript.done", "transcript": "好嘞，那我先挂了。"})
            await self.sess.on_event({"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "h1"})
            await self.sess.on_event({"type": "response.done"})
            await self.sess.on_event({"type": "input_audio_buffer.speech_started"})
            await self.sess.settle()
        run(scenario())
        self.assertEqual(self.hung, [], "主人开口了就不挂")
        self.assertTrue(self.call.active)

        async def silent():                       # 对照：主人不出声就照常挂
            await self.sess.on_event({"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "h2"})
            await self.sess.on_event({"type": "response.done"})
            await self.sess.settle()
        run(silent())
        self.assertEqual(self.hung, [1])

    def test_failed_hangup_tells_model(self):
        """真机测试：挂断三次都没成功，模型还说「已经挂断了」。"""
        self.call.begin("in")
        self.sess.hang_up = lambda: "挂断失败，通话窗口还在"

        async def scenario():
            await self.sess.on_event({"type": "response.audio_transcript.done", "transcript": "好嘞，那我先挂了。"})
            await self.sess.on_event({"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "h1"})
            await self.sess.on_event({"type": "response.done"})
            await self.sess.settle()
        run(scenario())
        self.assertTrue(self.call.active, "没挂掉就还算在通话")
        note = json.dumps(self.sent[-1], ensure_ascii=False)
        self.assertIn("没成功", note)
        self.assertIn("不要说已经挂断了", note)

    def test_hang_up_tool_records_call(self):
        self.call.begin("in")
        run(self.sess.on_event({"type": "conversation.item.input_audio_transcription.completed", "transcript": "几点了"}))
        run(self.sess.on_event({"type": "response.audio_transcript.done", "transcript": "十点。"}))
        run(self.sess.on_event({"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "c2"}))
        self.assertEqual(self.tools, [], "挂断不走普通工具")
        async def done_then_settle():
            await self.sess.on_event({"type": "response.done"})
            await self.sess.settle()
        run(done_then_settle())
        self.assertEqual(self.hung, [1])
        self.assertFalse(self.call.active)
        self.assertEqual(self.sent[-1]["type"], "input_audio_buffer.clear", "挂断后清掉残留的声音")
        turns = [(t["role"], t["text"]) for t in memory.load()["turns"]]
        self.assertIn(("owner", "几点了"), turns)
        self.assertIn(("assistant", "十点。"), turns)
        self.assertEqual(turns[-1][0], "system")
        with open(S.path("last_call.json"), encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["lines"]), 2)

    def test_goodbye_fallbacks(self):
        self.assertTrue(realtime.wants_hangup("好，挂了吧"))
        self.assertFalse(realtime.wants_hangup("你帮我查一下昨天挂了号的那家医院地址在哪里来着"), "长句里带「挂了」不算")
        self.call.begin("in")
        run(self.sess.on_event({"type": "response.audio_transcript.done", "transcript": "好的，那先这样，再见。"}))
        run(self.sess.on_event({"type": "response.done"}))
        self.assertEqual(self.hung, [1], "自己说了告别语，播完就挂")

    def test_flags_drive_calls(self):
        self.sess.ready = True
        S.put_flag("call_start.flag", {"direction": "in"})
        run(self.sess.on_flags())
        self.assertTrue(self.call.active)
        S.put_flag("call_end.flag", {})
        run(self.sess.on_flags())
        self.assertFalse(self.call.active)

    def test_prompt_and_tools(self):
        text = realtime.instructions()
        self.assertIn(config.owner_name(), text)
        self.assertIn(config.assistant_name(), text)
        names = [t["name"] for t in realtime.realtime_tools()]
        self.assertIn("hang_up", names)
        self.assertIn("get_time", names)
        self.assertNotIn("call_owner", names, "通话里不再打电话")
        self.assertTrue(all("function" not in t for t in realtime.realtime_tools()), "实时接口要扁平格式")


class OutboundTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.saved = (outbound.chat_items, outbound.dial)
        self.pre = [("T", "早")]
        self.post = list(self.pre)
        outbound.chat_items = lambda: list(self.post)
        self.dialed = []
        outbound.dial = lambda msg="": self.dialed.append(msg) or True
        S.beat("call_watcher")
        S.beat("realtime")

    def tearDown(self):
        outbound.chat_items, outbound.dial = self.saved

    def script(self, steps, record):
        """假的 sleep：每睡一次推进一步通话监视的状态。"""
        it = iter(steps)

        def sleep(s):
            st = next(it, None)
            if st is not None:
                state, extra = st
                S.set_status(state, **extra)
            else:
                if record and record not in [x[1] for x in self.post]:
                    self.post.append(("B", record))
        return sleep

    def test_connected(self):
        now = time.time()
        sleep = self.script([("ringing", {}), ("connected", {"connected_at": now + 1}),
                             (None, {"connected_at": now + 1, "ended_at": now + 13})], "语音通话 通话时长 00:12")
        res = outbound.call_owner("会议改到四点", topic="改时间", msg="先说一声", sleep=sleep)
        self.assertEqual(res["result"], "connected")
        self.assertEqual(self.dialed, ["先说一声"])
        self.assertFalse(S.lock_held(), "打完要放锁")
        self.assertEqual(S.outbound_script(), "", "外呼内容用完收起")
        with open(S.path("call_results.jsonl"), encoding="utf-8") as f:
            self.assertEqual(json.loads(f.readline())["result"], "connected")

    def test_declined_misread_as_connected(self):
        now = time.time()
        sleep = self.script([("connected", {"connected_at": now}), (None, {"connected_at": now, "ended_at": now + 2})],
                            "语音通话 对方已拒绝")
        res = outbound.call_owner("会议改到四点", sleep=sleep)
        self.assertEqual(res["result"], "no_answer", "以微信自己的通话记录为准")
        self.assertIn("没接通", memory.load()["turns"][-1]["text"])

    def test_no_answer(self):
        sleep = self.script([("ringing", {}), (None, {})], "语音通话 对方无应答")
        self.assertEqual(outbound.call_owner("x", sleep=sleep)["result"], "no_answer")

    def test_refuses_when_programs_down_or_busy(self):
        os.remove(S.path("alive_realtime.txt"))
        res = outbound.call_owner("x", sleep=lambda s: None)
        self.assertEqual(res["result"], "failed")
        self.assertIn("实时语音会话没在运行", res["reason"])
        self.assertEqual(self.dialed, [])
        S.beat("realtime")
        S.set_in_call(True)
        res = outbound.call_owner("x", sleep=lambda s: None, wait_busy=-1)
        self.assertEqual(res["result"], "failed")
        self.assertEqual(self.dialed, [], "通话中绝不拨")
        S.set_in_call(False)

    def test_dial_failure(self):
        outbound.dial = lambda msg="": False
        res = outbound.call_owner("x", sleep=lambda s: None)
        self.assertEqual(res["result"], "failed")
        self.assertFalse(S.lock_held())


class HubAndToolTests(unittest.TestCase):
    def setUp(self):
        _env.clean_state()
        self.saved = outbound.spawn
        self.spawned = []
        outbound.spawn = lambda *a, **k: self.spawned.append((a, k)) or True

    def tearDown(self):
        outbound.spawn = self.saved

    def test_hub_call(self):
        self.assertIn("call", server.ACTIONS)
        ok, msg = server.do_call({"text": "会议改到四点"})
        self.assertFalse(ok)
        self.assertIn("没在运行", msg, "程序没跑就照实说，不假装在拨")
        S.beat("call_watcher")
        S.beat("realtime")
        ok, msg = server.do_call({"text": "会议改到四点", "from": "日程"})
        self.assertTrue(ok)
        self.assertEqual(self.spawned[0][0][0], "会议改到四点")
        self.assertFalse(server.do_call({"text": " "})[0])

    def test_tool(self):
        from xiaomo.assistant import tools
        self.assertIn("没打", tools.call("call_owner", "{}")[0])
        S.beat("call_watcher")
        S.beat("realtime")
        self.assertIn("已开始拨号", tools.call("call_owner", '{"topic": "回个电话"}')[0])
        self.assertEqual(len(self.spawned), 1)



class RingingBusyTests(unittest.TestCase):
    """真机测试：电话响铃那几秒（还没接通、没写 in_call.flag），文字监视去开主人会话、抢微信。"""

    def setUp(self):
        _env.clean_state()

    def test_ringing_counts_as_busy(self):
        from xiaomo.assistant import watcher
        from xiaomo.hub import server
        from xiaomo.call import state as S
        self.assertIsNone(watcher.busy_reason())
        S.set_status("ringing")
        self.assertEqual(watcher.busy_reason(), "call_ringing")
        self.assertIn("电话", server.busy_reason())
        S.set_status(None)
        self.assertIsNone(watcher.busy_reason())

    def test_stale_status_ignored(self):
        """通话监视没在跑时，很久以前的状态不算。"""
        import json
        import time
        from xiaomo.assistant import watcher
        with open(_env.config.state_path("call_status.json"), "w", encoding="utf-8") as f:
            json.dump({"state": "ringing", "t": time.time() - 3600}, f)
        self.assertIsNone(watcher.busy_reason())


if __name__ == "__main__":
    unittest.main()
