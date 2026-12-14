# -*- coding: utf-8 -*-
"""实时语音会话：通话里听主人说话、用大模型实时语音回答。

    python -m xiaomo.call.realtime

声音：Voicemeeter Out B1（微信的声音，16 kHz）→ 阿里云百炼实时模型（Qwen Omni）→ 24 kHz → Voicemeeter AUX Input（送进微信）。
- 平时连着模型待命（不出声）；通话监视写了 call_start.flag 才开口问候，call_end.flag 收尾、把这通电话记进会话。
- 主人开口就打断正在播的回答（服务端判断说话起止）。
- 工具：文字助理登记过的工具（时间、记住、派活……）这里都能用，外加 hang_up（挂断）。
- 主人说「挂了／再见」，或助理自己说了告别语：播完再挂。
- 断线自动重连；通话中重连会带上这通电话的上下文，不重新问候。空闲几分钟主动换新会话（服务端会话有时长上限）。
- 主动打过去时（state/outbound_call.md 有内容），开场说明来意并把内容讲完。
密钥：DASHSCOPE_API_KEY（.env 或环境变量），不打印。
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time

from .. import config, memory
from . import state as S

IDLE_REFRESH = 240
CHUNK = 3200                      # 16 kHz 单声道 100 毫秒
BYE_OWNER_RE = re.compile(r"(挂了|挂掉|挂吧|挂电话|再见|拜拜|没事了|先这样)")
BYE_SELF_RE = re.compile(r"(再见|拜拜|先这样)")


def log(*a):
    print(config.now().strftime("%H:%M:%S"), "[实时语音]", *a, flush=True)


def wants_hangup(text):
    t = (text or "").strip()
    return bool(t) and len(t) <= 20 and bool(BYE_OWNER_RE.search(t))


def says_goodbye(text):
    return bool(BYE_SELF_RE.search((text or "")[-20:]))


# ---- 提示词和工具 ----
def instructions():
    from ..assistant import tools
    owner, me = config.owner_name(), config.assistant_name()
    base = (
        "你叫%(me)s，是%(owner)s电脑上的电话助理，正在和%(owner)s打微信语音电话。"
        "用自然口语化的中文简短回答，一般一两句话；不列条目，不说「根据查询结果」。"
        "对方问你叫什么才报名字，平时不主动报。称呼%(owner)s最多在开场叫一次，不要每句都带。"
        "只按工具结果说事实，工具没有或查不到就直说不知道，绝不编。没调用对应工具，绝不能说「已经办了」「我这就去做」。"
        "你能做的只有：通电话和挂断，以及用下面给你的工具。"
        "%(owner)s说挂了、再见、没事了时，先说一句简短告别，再调用 hang_up。绝不说出任何密码或密钥。"
    ) % {"me": me, "owner": owner}
    extra = (config.get("call", "prompt") or "").strip()
    facts = ""
    try:
        facts = tools.facts_prompt() + tools.agents_prompt()
    except Exception:
        pass
    return base + (("\n" + extra) if extra else "") + (facts or "") + memory.format_system("call")


def realtime_tools():
    """文字助理的工具换成实时接口要的扁平格式；去掉通话里用不上的（打电话给主人）。"""
    from ..assistant import tools
    out = []
    for s in tools.schemas():
        f = s.get("function") or {}
        if f.get("name") in ("call_owner",):
            continue
        out.append({"type": "function", "name": f.get("name"), "description": f.get("description", ""),
                    "parameters": f.get("parameters") or {"type": "object", "properties": {}}})
    out.append({"type": "function", "name": "hang_up", "description": "挂断当前微信电话。先说完告别语再调用。",
                "parameters": {"type": "object", "properties": {}}})
    return out


def session_update(voice):
    return {"type": "session.update", "session": {
        "modalities": ["text", "audio"], "voice": voice, "instructions": instructions(),
        "tools": realtime_tools(), "tool_choice": "auto",
        "input_audio_format": "pcm16", "output_audio_format": "pcm24",
        "input_audio_transcription": {"model": config.get("call", "asr_model") or "gummy-realtime-v1"},
        "turn_detection": {"type": "server_vad", "threshold": float(config.get("call", "vad_threshold", 0.65)),
                           "prefix_padding_ms": 300,
                           "silence_duration_ms": int(config.get("call", "vad_silence_ms", 900))}}}


def say(text):
    """让模型照这段（系统提示）说话。"""
    return [{"type": "conversation.item.create", "item": {"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": "（系统提示，不是%s说的）%s" % (config.owner_name(), text)}]}},
        {"type": "response.create"}]


def greeting(direction, script, now_text):
    owner = config.owner_name()
    if direction == "out" and script:
        return ("现在是%s。这是你主动打给%s的电话，刚接通。先按时段简单问候一句、一句话说明来意（不自我介绍），"
                "然后用口语把下面的内容完整、简洁地讲完，数字说清楚，中途不要停下来问「听清了吗」；"
                "%s插话就停下听，答完接着讲；全部讲完再问还有什么要问的。\n%s" % (now_text, owner, owner, script))
    return ("现在是%s。%s刚打电话进来，你接起来了。按时段用一句简短口语问候（例如「喂，您好，有什么事吗？」），"
            "不报名字，然后等%s说话。" % (now_text, owner, owner))


# ---- 一通电话的状态（跨重连保留）----
class Call:
    def __init__(self):
        self.active = False
        self.direction = "in"
        self.lines = []
        self.t_start = self.t_end = 0.0

    def begin(self, direction):
        self.active, self.direction, self.lines, self.t_start = True, direction or "in", [], time.time()

    def add(self, who, text):
        text = (text or "").strip()
        if self.active and text:
            self.lines.append("%s：%s" % (who, text[:300]))
            self.lines = self.lines[-60:]

    def finish(self, why, note=None):
        """收尾：这通电话记进会话。-> 是否真的收了一通。"""
        if not self.active:
            return False
        lines, direction = list(self.lines), self.direction
        self.active, self.lines, self.t_end = False, [], time.time()
        try:
            (note or memory.note_call_end)(direction, lines)
        except Exception as e:
            log("通话记进会话失败", type(e).__name__)
        try:
            S.put_flag("last_call.json", {"direction": direction, "lines": lines, "t_start": self.t_start,
                                          "t_end": self.t_end, "why": why})
        except OSError:
            pass
        log("通话结束（%s），记了 %d 句" % (why, len(lines)))
        return True


class Session:
    """处理模型发来的事件。IO 都从外面给：send（发给模型的协程）、player、hang_up（挂断函数）。"""

    def __init__(self, call, send, player, hang_up=None, run_tool=None, sleep=asyncio.sleep, hang_delay=1.5):
        from ..assistant import tools
        self.call, self.send, self.player = call, send, player
        self.hang_up = hang_up or (lambda: __import__("xiaomo.wechat.voip", fromlist=["hang_up"]).hang_up())
        self.run_tool = run_tool or tools.call
        self.sleep, self.hang_delay = sleep, hang_delay
        self.hang = False
        self.hang_task, self.hanging_now = None, False
        self.pending = 0
        self.ready = False
        self.greet_wanted = False

    async def send_all(self, items):
        for it in items:
            await self.send(it)

    async def greet(self):
        self.greet_wanted = False
        await self.send({"type": "input_audio_buffer.clear"})
        script = S.outbound_script() if self.call.direction == "out" else ""
        from ..assistant.tools import get_time
        await self.send_all(say(greeting(self.call.direction, script, get_time())))
        log("请模型开口问候", "（外呼，带内容）" if script else "")

    async def start_call(self, info):
        if self.call.active:
            self.call.finish("新来电前收尾")
        self.call.begin((info or {}).get("direction"))
        self.player.interrupt()
        log("通话开始", self.call.direction)
        if self.ready:
            await self.greet()
        else:
            self.greet_wanted = True             # 会话还没配好：配好就问候

    async def _do_hang(self):
        """告别语播完、再等一下才挂。等的这几秒里主人一开口就取消（见 speech_started）。
        以前直接在事件处理里等，等的时候收不到主人「等一下」，真机测试里照样挂了。"""
        await self.wait_play_done()
        await self.sleep(self.hang_delay)
        await self.wait_play_done()
        self.hanging_now = True                   # 真开始挂了就不再取消
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, self.hang_up)
        finally:
            self.hanging_now = False
        log("挂断：", res)
        if str(res).startswith("已挂断"):
            self.call.finish("已挂断")
            await self.send({"type": "input_audio_buffer.clear"})   # 挂断前后残留的声音不当成新的一句（真机测试见过）
        else:                                     # 没挂掉：告诉模型，免得它说「已经挂断了」（真机测试见过）
            await self.send(say("刚才挂断没成功（%s），电话还通着。不要说已经挂断了；简短说一句「没挂掉，请你那边挂一下」。" % res)[0])

    async def settle(self):
        """等正在进行的挂断做完（测试、退出时用）。"""
        t = self.hang_task
        if t is not None:
            try:
                await t
            except asyncio.CancelledError:
                pass

    async def wait_play_done(self, tries=150):
        await self.sleep(0.3)
        for _ in range(tries):
            if self.player.idle():
                return
            await self.sleep(0.1)

    async def on_event(self, e):
        t = e.get("type")
        if t == "error":
            log("模型报错：", json.dumps(e.get("error"), ensure_ascii=False)[:300])
        elif t == "session.updated":
            self.ready = True
            if self.call.active and self.greet_wanted:
                await self.greet()
            elif self.call.active and self.call.lines:
                await self.send_all(say("连接刚重连，通话仍在进行，不要重新问候、不要重讲。最近对话：\n"
                                        + "\n".join(self.call.lines[-12:]))[:1])
                log("重连：带上这通电话的上下文")
        elif t == "input_audio_buffer.speech_started":
            if self.call.active:
                self.player.interrupt()           # 对方开口：停掉正在播的
                if self.hang_task is not None and not self.hang_task.done() and not self.hanging_now:
                    self.hang_task.cancel()       # 说了再见又开口（「等一下，先别挂」）：先不挂
                    self.hang_task = None
                    log("主人又开口了，先不挂")
        elif t == "conversation.item.input_audio_transcription.completed":
            tr = e.get("transcript") or ""
            log("听到：", tr)
            self.call.add(config.owner_name(), tr)
            if self.call.active and wants_hangup(tr):
                self.hang = True
        elif t == "response.audio.delta":
            if self.call.active:                  # 不在通话里不出声
                self.player.put(base64.b64decode(e.get("delta") or ""))
        elif t == "response.audio_transcript.done":
            tr = e.get("transcript") or ""
            log("回答：", tr)
            self.call.add("你", tr)
            if self.call.active and says_goodbye(tr):
                self.hang = True
        elif t == "response.function_call_arguments.done":
            name, cid = e.get("name"), e.get("call_id")
            if name == "hang_up":
                self.hang = True
                out = "好的，正在挂断，不要再说话"
            else:
                out, dt = await asyncio.get_running_loop().run_in_executor(None, self.run_tool, name, e.get("arguments"))
                log("工具", name, e.get("arguments"), "->", str(out)[:200], "%.0fms" % (dt * 1000))
                self.pending += 1
            await self.send({"type": "conversation.item.create",
                             "item": {"type": "function_call_output", "call_id": cid, "output": out}})
        elif t == "response.done":
            if self.hang and self.call.active:
                self.hang = False
                self.pending = 0
                if self.hang_task is None or self.hang_task.done():
                    self.hang_task = asyncio.ensure_future(self._do_hang())
                return
            self.hang = False
            if self.pending:
                self.pending = 0
                await self.send({"type": "response.create"})    # 工具结果回传了，请模型接着说

    async def on_flags(self):
        """看通话监视写的标记。"""
        if S.pop_flag("call_end.flag") is not None:
            self.call.finish("通话窗口关了")
        info = S.pop_flag("call_start.flag")
        if info is not None:
            await self.start_call(info)


# ---- 主循环 ----
async def run_once(call, rec, player):
    import websockets
    key = config.secret("DASHSCOPE_API_KEY")
    if not key:
        raise RuntimeError("没有配置 DASHSCOPE_API_KEY")
    url = config.get("call", "realtime_url") or "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
    model = config.get("call", "realtime_model") or config.get("voice", "realtime_model") or "qwen3.8-omni-flash-realtime"
    voice = config.get("call", "voice") or config.get("voice", "voice") or "longanlingxin"
    headers = {"Authorization": "Bearer " + key}
    try:
        ctx = websockets.connect("%s?model=%s" % (url, model), additional_headers=headers, max_size=None)
    except TypeError:
        ctx = websockets.connect("%s?model=%s" % (url, model), extra_headers=headers, max_size=None)
    async with ctx as ws:
        async def send(obj):
            await ws.send(json.dumps(obj, ensure_ascii=False))
        sess = Session(call, send, player)
        if call.active and not call.lines:
            sess.greet_wanted = True
        await send(session_update(voice))
        t0 = time.time()

        async def pump():
            loop = asyncio.get_running_loop()
            while True:
                b = await loop.run_in_executor(None, rec.read, CHUNK)
                if not b:
                    return
                await send({"type": "input_audio_buffer.append", "audio": base64.b64encode(b).decode()})

        async def recv():
            async for m in ws:
                await sess.on_event(json.loads(m))

        async def housekeeping():
            while True:
                await asyncio.sleep(0.5)
                S.beat("realtime")
                await sess.on_flags()
                if not call.active and time.time() - t0 > IDLE_REFRESH and player.idle():
                    log("空闲，换新会话")
                    await ws.close()
                    return

        tasks = [asyncio.create_task(x) for x in (pump(), recv(), housekeeping())]
        done, rest = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for x in rest:
            x.cancel()
        for x in done:
            if x.exception():
                raise x.exception()


async def run_forever():
    from ..audio import mode as am
    from ..audio.stream import Player, Recorder
    rec, player, call = Recorder(am.name("assistant_in")), Player(am.name("assistant_out")), Call()
    delay = 1
    while True:
        t0 = time.time()
        try:
            await run_once(call, rec, player)
            log("会话结束（换新或服务端关闭）")
        except Exception as e:
            log("会话断开：", type(e).__name__, str(e)[:120])
        if time.time() - t0 > 60:
            delay = 1
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


def main():
    from ..assistant.watcher import _single_instance
    if not _single_instance("realtime"):
        log("已有实时语音会话在运行，本进程退出（避免两个同时出声）")
        return 0
    log("启动，等电话")
    S.raise_priority()
    try:
        asyncio.run(run_forever())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
