# -*- coding: utf-8 -*-
"""通话监视：盯着助理微信的通话窗。

    python -m xiaomo.call.watcher

- 响铃或已接通：系统默认声卡切到 Voicemeeter（微信 4.x 通话只用系统默认），写 in_call.flag。
- 主人打来的**语音**电话自动接（config.toml 的 call.auto_answer）；别人打来的、视频电话不接。
- 以「已接通」为准（出现挂断按钮或计时）写 call_start.flag，让实时语音会话开口；窗口消失几秒后写 call_end.flag。
- 窗口消失超过宽限期、确认没有通话了才切回声卡；通话没结束绝不切回。点按钮出错不退出。
"""
from __future__ import annotations

import time

from .. import config
from . import state as S

POLL = 0.3
ARM = 1.0          # 接通迹象持续这么久才算接通
GRACE = 3.0        # 窗口消失这么久才算结束
ANSWER_TRIES = 5
ANSWER_GAP = 0.5


def log(*a):
    print(config.now().strftime("%H:%M:%S"), "[通话监视]", *a, flush=True)


class Tracker:
    """通话状态机（不碰界面）。step(状态, 现在) -> 要做的事：audio_call / answer / start / end / audio_normal。"""

    def __init__(self, auto_answer=True, arm=ARM, grace=GRACE):
        self.auto_answer, self.arm, self.grace = auto_answer, arm, grace
        self.in_call = self.audio_call = self.ring_handled = False
        self.t_seen = self.t_gone = self.t_none = 0.0

    def step(self, st, now):
        acts = []
        if st in ("ringing", "connected") and not self.audio_call:
            self.audio_call = True
            acts.append("audio_call")
        if st == "ringing" and self.auto_answer and not self.ring_handled and not self.in_call:
            acts.append("answer")
        if st is None:
            self.ring_handled = False
            if self.audio_call:
                if not self.t_none:
                    self.t_none = now
                elif now - self.t_none >= self.grace:
                    self.t_none = 0.0
                    acts.append("audio_normal")
        else:
            self.t_none = 0.0
        if st == "connected":
            self.t_gone = 0.0
            if not self.in_call:
                if not self.t_seen:
                    self.t_seen = now
                elif now - self.t_seen >= self.arm:
                    self.in_call = True
                    acts.append("start")
        else:
            self.t_seen = 0.0
            if self.in_call and st is not None:
                self.t_gone = 0.0            # 接通后偶尔读成 ringing：窗口还在就当通话继续
            elif self.in_call:
                if not self.t_gone:
                    self.t_gone = now
                elif now - self.t_gone >= self.grace:
                    self.in_call = False
                    self.t_gone = 0.0
                    acts.append("end")
        return acts

    def answered(self, result):
        if result in ("ok", "skip", "fail"):
            self.ring_handled = True

    def audio_restored(self):
        self.audio_call = False


def try_answer(voip, sleep=time.sleep):
    """只接主人的语音来电。-> ok / skip / fail / pending。点按钮出错只记日志。"""
    try:
        inc = voip.incoming()
    except Exception as e:
        log("读来电窗口失败", type(e).__name__)
        return "pending"
    if not inc:
        return "pending"
    if not inc["caller"]:
        log("来电不是主人，不接")
        return "skip"
    if inc["video"]:
        log("主人打来的是视频通话，不自动接")
        return "skip"
    sleep(1.0)                                    # 等声卡切换生效
    for attempt in range(1, ANSWER_TRIES + 1):
        try:
            if voip.state()[0] == "connected":
                log("已接通")
                return "ok"
            inc = voip.incoming() or inc
            log("自动接听", "已点" if voip.answer(inc) else "没点上", "第", attempt, "次")
        except Exception as e:
            log("点接听出错", type(e).__name__, "第", attempt, "次")
        sleep(ANSWER_GAP)
    try:
        if voip.state()[0] == "connected":
            return "ok"
    except Exception:
        pass
    log("自动接听", ANSWER_TRIES, "次仍未接通，不再点")
    return "fail"


def switch_audio(mode):
    from ..audio import mode as am
    ok, out = am.switch(mode)
    now = [x.split("|")[0] for x in out.splitlines() if x.startswith("NOW_")]
    log("声卡切到", mode, "成功" if ok else "失败", now)
    return ok


def main():
    from ..wechat import voip
    from ..assistant.watcher import _single_instance
    if not _single_instance("call_watcher"):
        log("已有通话监视在运行，本进程退出")
        return 0
    S.raise_priority()
    tr = Tracker(auto_answer=config.get("call", "auto_answer", True) is not False)
    st0, _ = voip.state()
    if st0 in ("ringing", "connected"):
        log("启动时已有通话窗（%s），保持通话声卡" % st0)
        switch_audio("call")
        tr.audio_call = True
        S.set_in_call(True)
    else:
        S.set_in_call(False)
    meta = {}                                     # 接通、结束的时间一直带在状态里
    S.set_status(st0)
    log("启动")
    last, last_beat, snap = object(), 0.0, None
    try:
        while True:
            time.sleep(POLL)
            now = time.time()
            if now - last_beat > 5:
                S.beat("call_watcher")
                if isinstance(last, str) and last:
                    S.set_status(last, connected=tr.in_call, **meta)   # 响铃久了也要让文字监视、枢纽知道还在忙
                last_beat = now
            try:
                st, wins = voip.state()
            except Exception as e:
                log("查通话窗失败", type(e).__name__)
                continue
            if st != last:
                log("状态", st, [w.get("title") or w.get("class") for w in wins])
                if st and not snap:
                    from ..wechat import ui as _ui
                    snap = _ui.window_snapshot()       # 电话来之前主人在不在用微信：挂了以后照这个放回去
                S.set_status(st, connected=tr.in_call, **meta)
                last = st
            for act in tr.step(st, now):
                if act == "audio_call":
                    S.set_in_call(True)
                    switch_audio("call")
                elif act == "answer":
                    tr.answered(try_answer(voip))
                elif act == "start":
                    S.put_flag("call_start.flag", {"t": now, "direction": "out" if S.lock_held() else "in"})
                    meta = {"connected_at": now}
                    S.set_status("connected", connected=True, **meta)
                    log("-> 已接通，通知实时语音会话开口")
                elif act == "end":
                    S.put_flag("call_end.flag", {"t": now})
                    meta["ended_at"] = now
                    S.set_status(None, connected=False, **meta)
                    log("-> 通话结束")
                elif act == "audio_normal":
                    if voip.state()[0] is None:
                        switch_audio("normal")
                        S.set_in_call(False)
                        tr.audio_restored()
                        if snap:
                            from ..wechat import ui as _ui
                            _ui.put_back(snap)
                            snap = None
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if voip.state()[0] is None and (tr.audio_call or S.in_call()):
                switch_audio("normal")
                S.set_in_call(False)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
