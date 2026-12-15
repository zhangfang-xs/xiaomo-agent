# -*- coding: utf-8 -*-
"""通讯枢纽：本机 HTTP 接口，别的程序请助理给主人发消息、发文件、发语音条、打电话、派活。

只监听 127.0.0.1（config.toml 的 hub.host/port），除 /health 外都要令牌（Authorization: Bearer <state/hub_token.txt>）。
不打印令牌。微信忙（正在发别的）或正在通话时，请求排队，等空了再发；通话中绝不抢微信。

接口：
  GET  /health                         健康检查（不要令牌）
  GET  /v1/status                      忙闲、队列长度
  GET  /v1/agents                      已登记智能体
  POST /v1/agents                      登记／更新 {name, type, endpoint, aliases, note, auth_header}
  DELETE /v1/agents/<name>             注销
  POST /v1/message/text                {text, from?, patient?}
  POST /v1/message/file                {paths 或 path, text?, from?}
  POST /v1/message/location            {name, address, lat, lng, image?}（当文字发，不是原生位置消息）
  POST /v1/message/voice  {"text": "...", "fallback_text": true}  用语音条发（需要 Voicemeeter 和百炼密钥）
  POST /v1/call  {"text": "...", "topic": "...", "msg": "..."}  给主人打电话讲这段（后台拨，结果见 state/call_results.jsonl）
  POST /v1/dispatch  {"to": "登记名或别名", "task": "...", "prompt": "...", "callback": false}  派活，办完在微信里回报
  POST /v1/task/result  {"id", "reply_token", "ok", "result"}  HTTP 智能体回结果（不用枢纽令牌，用交办时给它的 reply_token）
返回：200 发了；202 排队了（{queued: true, id, reason}）；409 没发成（message 说原因）。

运行：python -m xiaomo.hub.server
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import traceback
import urllib.parse
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import config
from . import registry as reg

WX_LOCK = threading.Lock()
JOBS = queue.Queue()
JOB_MAX = 10
BUSY_SECS = 90
ACTIONS = {}          # kind -> fn(payload) -> (ok, message)


def log(*a):
    line = config.now().strftime("%H:%M:%S") + " [枢纽] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        p = config.state_path("hub.log")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def with_com(fn):
    """请求线程、队列线程里用 UIA/COM 之前要 CoInitialize，否则报 CO_E_NOTINITIALIZED。"""
    @wraps(fn)
    def wrapper(*a, **kw):
        pc = None
        try:
            import pythoncom
            pythoncom.CoInitialize()
            pc = pythoncom
        except Exception:
            pass
        try:
            return fn(*a, **kw)
        finally:
            if pc is not None:
                try:
                    pc.CoUninitialize()
                except Exception:
                    pass
    return wrapper


def register_action(kind, fn):
    """后面阶段的模块接上新动作（voice、call、dispatch…）。fn(payload) -> (ok, message)。"""
    ACTIONS[kind] = fn


def busy_reason(for_call=False):
    """现在不能动微信的原因；可以动返回 None。"""
    if os.path.exists(config.state_path("in_call.flag")):
        return "正在通话中，不能发微信或重拨"
    from ..call import state as call_state
    if call_state.call_window():
        return "微信正有电话进来或在通话，等一会再发"
    p = config.state_path("wx_busy.flag")
    try:
        if os.path.exists(p) and time.time() - os.path.getmtime(p) < BUSY_SECS:
            return "微信正忙着发消息，请稍后再试或排队"
    except OSError:
        pass
    return None


def sender_label(payload):
    """记进会话记忆时写明是谁请发的。"""
    who = str((payload or {}).get("from") or "").strip()[:20]
    return "通讯枢纽（%s请发）" % who if who else "通讯枢纽（通知等）"


def mark_hub_send():
    """枢纽发得快时，可能在文字监视两次查看之间就发完了：发送前后碰一下这个标记，文字监视据此把这段时间的新消息当成本机发的。"""
    try:
        p = config.state_path("wx_hub_sent.flag")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(config.now().strftime("%Y-%m-%d %H:%M:%S") + "\n")
    except OSError:
        pass


def _open_owner_chat():
    from ..wechat import ui
    h = ui.find_wx()
    if not ui.focus(h):
        rec = ui.recover_ui(h, why="枢纽：打开微信失败")
        if not rec:
            raise RuntimeError("微信没抢到前台")
        h, w = rec
    else:
        w = ui.auto.ControlFromHandle(h)
    if not ui.open_chat(h, w):
        rec = ui.recover_ui(h, why="枢纽：打不开主人会话")
        if not rec:
            raise RuntimeError("没能打开主人会话")
        h, w = rec
    if ui.title(w) != ui.target():
        raise RuntimeError("当前会话不是主人，已停止，没有发到别人那里")
    return h, w, ui


def _with_owner_chat(job):
    """打开主人会话 → 做 job(h, w, ui) → 收尾（取消置顶、清忙标记）。"""
    from ..wechat import ui, reader
    ui.set_busy(True, "通讯枢纽发送中")
    h = None
    snap = ui.window_snapshot()            # 主人没在用微信的，发完缩回去
    try:
        h, w, ui = _open_owner_chat()
        return job(h, w, ui)
    except SystemExit as e:
        return False, "找不到微信（%s）" % e
    except Exception as e:
        log("发送失败", type(e).__name__, str(e)[:160])
        return False, "发送失败：%s" % type(e).__name__
    finally:
        try:
            if h:
                ui.put_back(snap, h) if snap else reader.restore_window(h, False)
        except Exception:
            pass
        ui.set_busy(False)


@with_com
def do_send_text(payload):
    text = (payload.get("text") or "").strip()
    if not text:
        return False, "没有要发的文字"
    who = sender_label(payload)
    return _with_owner_chat(lambda h, w, ui: (True, f"已发给{config.owner_name()}") if ui.send_text(h, w, text, sender=who)
                            else (False, "文字没发出去"))


@with_com
def do_send_file(payload):
    paths = payload.get("paths") or payload.get("path") or []
    if isinstance(paths, str):
        paths = [paths]
    paths = [p for p in paths if p]
    if not paths:
        return False, "需要 path 或 paths（本机可读文件）"
    missing = [p for p in paths if not os.path.isfile(p)]
    if missing:
        return False, "找不到文件：%s" % "、".join(os.path.basename(m) for m in missing)
    who, caption = sender_label(payload), (payload.get("text") or payload.get("caption") or "").strip()

    def job(h, w, ui):
        if not ui.send_files_retry(h, w, paths, sender=who):
            return False, "文件没发出去"
        if caption and not ui.send_text(h, w, caption, sender=who):
            return True, "文件已发，附言没发出去"
        return True, f"已发给{config.owner_name()}"
    return _with_owner_chat(job)


def location_text(loc):
    parts = []
    if loc.get("name"):
        parts.append(str(loc["name"]))
    if loc.get("address"):
        parts.append(str(loc["address"]))
    if loc.get("lat") and loc.get("lng"):
        parts.append("（纬度 %s，经度 %s）" % (loc["lat"], loc["lng"]))
    return "位置：" + " ".join(parts) if parts else ""


def do_send_location(payload):
    text = location_text(payload)
    if not text:
        return False, "需要位置的 name / address / lat / lng"
    if payload.get("image"):
        return do_send_file({"paths": [payload["image"]], "text": text, "from": payload.get("from")})
    return do_send_text({"text": text, "from": payload.get("from")})


@with_com
def do_send_voice(payload):
    """发一条语音条。发不出去时默认改发文字（payload 里 "fallback_text": false 就不改发）。"""
    text = (payload.get("text") or "").strip()
    if not text:
        return False, "没有要说的字"
    who = sender_label(payload)
    fallback = payload.get("fallback_text", True) is not False

    def job(h, w, ui):
        from ..voice import notes
        if notes.send_voice(h, w, text, sender=who, manage_busy=False):
            return True, f"已用语音条发给{config.owner_name()}"
        why = notes.LAST_ERROR or "原因不明"
        log("语音条没发出去：%s（%s）" % (why, "改发文字" if fallback else "不改发"))   # 调用方超时走了也查得到原因
        if not fallback:
            return False, "语音条没发出去：" + why
        if ui.send_text(h, w, text, sender=who):
            return True, "语音条没发出去（%s），已改发文字" % why
        return False, "语音条和文字都没发出去：" + why
    return _with_owner_chat(job)


register_action("text", do_send_text)
register_action("file", do_send_file)
register_action("location", do_send_location)
register_action("voice", do_send_voice)


def do_call(payload):
    """给主人打微信电话，让助理把 text 讲给他听。不等电话打完：后台起打电话进程，结果记在 state/call_results.jsonl。"""
    from ..call import outbound
    text = (payload.get("text") or payload.get("script") or "").strip()
    if not text:
        return False, "需要 text（电话里要讲的内容）"
    why = outbound.ready_reason()
    if why:
        return False, "没打：" + why
    outbound.spawn(text, (payload.get("topic") or "").strip(), (payload.get("msg") or "").strip(),
                   src=str(payload.get("from") or "")[:20])
    return True, "已开始拨号，结果记在 state/call_results.jsonl"


register_action("call", do_call)


def do_dispatch(payload):
    """把一件事交给已登记的智能体。只有真登记上了才回 ok；重复的、没交出去的照实说。"""
    from ..dispatch import jobs
    to, task = (payload.get("to") or "").strip(), (payload.get("task") or payload.get("text") or "").strip()
    if not to or not task:
        return False, "需要 to（交给谁）和 task（办什么）"
    msg = jobs.submit(to, task, payload.get("prompt") or "", bool(payload.get("callback")),
                      via="通讯枢纽（%s）" % (payload.get("from") or "未署名"))
    return msg.startswith("已交给"), msg


register_action("dispatch", do_dispatch)


def run_action(kind, payload):
    fn = ACTIONS.get(kind)
    if fn is None:
        return False, "这个版本还没有「%s」功能" % kind
    mark_hub_send()
    try:
        return fn(payload)
    finally:
        mark_hub_send()


_SEQ = 0


def enqueue(kind, payload):
    if JOBS.qsize() >= JOB_MAX and not (payload or {}).get("patient"):
        return None
    global _SEQ
    _SEQ += 1                     # 同一秒排进来几件也要分得开（以前用队列长度，取走一件后会重号）
    job = {"id": "Q" + config.now().strftime("%Y%m%d_%H%M%S") + "_%d" % _SEQ, "kind": kind, "payload": payload}
    JOBS.put(job)
    log("已排队", job["id"], kind)
    return job["id"]


def handle_job(job, sleep=time.sleep):
    """发一条排队的消息：等到微信空闲（通话中绝不抢）。平时最多等约 4 分钟，patient 的最多约 2 小时。"""
    payload = job.get("payload") or {}
    for _ in range(1440 if payload.get("patient") else 120):
        reason = busy_reason(job.get("kind") == "call")
        if not reason:
            break
        sleep(5 if "通话" in reason else 2)
    else:
        log("排队任务放弃", job.get("id"), "一直忙")
        return False, "微信一直忙，没发"
    try:
        with WX_LOCK:
            ok, msg = run_action(job.get("kind"), payload)
    except Exception:
        log("排队任务异常", traceback.format_exc()[-400:])
        return False, "发的时候出错"
    log("排队任务完成" if ok else "排队任务失败", job.get("id"), (msg or "")[:120])
    return ok, msg


def worker():
    while True:
        job = JOBS.get()
        try:
            handle_job(job)
        finally:
            JOBS.task_done()


def _payload(body):
    return {"text": (body.get("text") or "").strip(), "topic": (body.get("topic") or "").strip(),
            "script": (body.get("script") or "").strip(), "paths": body.get("paths") or body.get("path"),
            "caption": (body.get("caption") or "").strip(), "image": body.get("image") or "",
            "name": body.get("name") or "", "address": body.get("address") or "",
            "lat": body.get("lat") or "", "lng": body.get("lng") or "",
            "to": (body.get("to") or "").strip(), "task": (body.get("task") or body.get("title") or "").strip(),
            "prompt": body.get("prompt") or "", "callback": bool(body.get("callback")),
            "patient": bool(body.get("patient")),
            "from": str(body.get("from") or body.get("agent") or body.get("by") or "").strip()[:20]}


ROUTES = {"/v1/message/text": "text", "/v1/message/file": "file", "/v1/message/media": "file",
          "/v1/message/location": "location", "/v1/message/voice": "voice", "/v1/call": "call",
          "/v1/dispatch": "dispatch"}
QUEUEABLE = ("text", "file", "location", "voice", "call")


class Handler(BaseHTTPRequestHandler):
    server_version = "XiaomoHub/1.0"

    def log_message(self, fmt, *args):
        try:                                       # 不把查询串和头里的令牌打进日志
            log(self.command, (self.path or "").split("?", 1)[0], self.address_string())
        except Exception:
            pass

    def _auth_ok(self, path):
        if path in ("/health", "/v1/health"):
            return True
        auth = self.headers.get("Authorization") or ""
        got = auth[7:].strip() if auth.lower().startswith("bearer ") else (self.headers.get("X-Token") or "").strip()
        try:
            import secrets as _s
            want = reg.read_token()
            return bool(got) and bool(want) and _s.compare_digest(got, want)
        except Exception:
            return False

    def _send(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _path(self):
        return (self.path or "/").split("?", 1)[0].rstrip("/") or "/"

    def _deny(self):
        self._send(401, {"ok": False, "error": "未授权：需要 Authorization: Bearer <令牌>"})

    def _host_ok(self):
        """只认 127.0.0.1／localhost 这个端口：别的网站借自己的域名指到本机（DNS 重绑定）时拦住。"""
        host = (self.headers.get("Host") or "").strip().lower()
        port = str(self.server.server_address[1])
        return host in ("127.0.0.1:" + port, "localhost:" + port, "[::1]:" + port)

    def _send_bytes(self, code, data, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _query(self):
        return urllib.parse.parse_qs((self.path or "").split("?", 1)[1] if "?" in (self.path or "") else "")

    def do_GET(self):
        path = self._path()
        if path in ("/", "/settings"):
            if not self._host_ok():
                return self._send(403, {"ok": False, "error": "只许用 127.0.0.1 打开"})
            from ..settings import page
            return self._send_bytes(200, page.html().encode("utf-8"), "text/html; charset=utf-8")
        if path in ("/health", "/v1/health"):
            self._send(200, {"ok": True, "name": "%s通讯枢纽" % config.assistant_name(),
                             "time": config.now().strftime("%Y-%m-%d %H:%M:%S")})
            return
        if not self._auth_ok(path):
            return self._deny()
        if path == "/v1/agents":
            return self._send(200, {"ok": True, "agents": reg.list_agents(public=True), "names": reg.list_names()})
        if path == "/v1/status":
            return self._send(200, {"ok": True, "busy_reason": busy_reason(), "queue": JOBS.qsize(),
                                    "actions": sorted(ACTIONS)})
        if path.startswith("/v1/settings") or path in ("/v1/programs", "/v1/logs"):
            if not self._host_ok():
                return self._send(403, {"ok": False, "error": "只许用 127.0.0.1 打开"})
            from ..settings import api
            code, obj = api.get(path, self._query())
            return self._send(code, obj)
        self._send(404, {"ok": False, "error": "没有这个接口"})

    def do_DELETE(self):
        path = self._path()
        if not self._auth_ok(path):
            return self._deny()
        if path.startswith("/v1/agents/"):
            name = urllib.parse.unquote(path[len("/v1/agents/"):])
            ok = reg.remove_agent(name)
            return self._send(200 if ok else 404, {"ok": ok, "error": None if ok else "没有这个已登记智能体"})
        self._send(404, {"ok": False, "error": "没有这个接口"})

    def do_POST(self):
        path = self._path()
        if path != "/v1/task/result" and not self._auth_ok(path):   # 交办结果靠每张单自己的 reply_token
            return self._deny()
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._send(400, {"ok": False, "error": "JSON 无效"})
        try:
            self.handle_post(path, body)
        except Exception:
            log("接口异常", traceback.format_exc()[-500:])
            self._send(500, {"ok": False, "error": "枢纽内部出错"})

    def handle_post(self, path, body):
        if path.startswith("/v1/settings") or path == "/v1/programs":
            if not self._host_ok():
                return self._send(403, {"ok": False, "error": "只许用 127.0.0.1 打开"})
            from ..settings import api
            code, obj = api.post(path, body)
            if isinstance(obj, (bytes, bytearray)):
                return self._send_bytes(code, bytes(obj), "audio/wav")
            self._send(code, obj)
            if path == "/v1/programs" and body.get("action") == "quit" and code == 200:
                api.quit_soon()
            return
        if path == "/v1/task/result":
            from ..dispatch import runner
            ok, msg = runner.accept_reply(str(body.get("id") or ""), body.get("reply_token"), body.get("ok", True),
                                          str(body.get("result") or body.get("text") or ""))
            return self._send(200 if ok else 403, {"ok": ok, "message": msg})
        if path == "/v1/agents":
            try:
                rec = reg.upsert_agent(body.get("name"), body.get("type"), endpoint=body.get("endpoint") or "",
                                       aliases=body.get("aliases") or [], note=body.get("note") or "",
                                       auth_header=body.get("auth_header"), preset=body.get("preset") or "",
                                       command=body.get("command"))
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            pub = {k: rec.get(k) for k in ("name", "type", "endpoint", "note", "preset")} if rec else None
            return self._send(200, {"ok": True, "agent": pub, "names": reg.list_names()})
        kind = ROUTES.get(path)
        if not kind:
            return self._send(404, {"ok": False, "error": "没有这个接口"})
        if kind not in ACTIONS:
            return self._send(501, {"ok": False, "error": "这个版本还没有「%s」功能" % kind})
        payload = _payload(body)
        if kind in ("text", "voice") and not payload["text"]:
            return self._send(400, {"ok": False, "error": "需要 text"})
        if kind == "file" and not payload["paths"]:
            return self._send(400, {"ok": False, "error": "需要 path 或 paths（本机可读文件）"})
        if kind == "location" and not location_text(payload):
            return self._send(400, {"ok": False, "error": "需要位置的 name / address / lat / lng"})
        reason = busy_reason(kind == "call") if kind in QUEUEABLE else None
        if reason:
            jid = enqueue(kind, payload)
            if not jid:
                return self._send(409, {"ok": False, "queued": False, "reason": reason + "；队列已满"})
            return self._send(202, {"ok": False, "queued": True, "id": jid, "reason": reason})
        with WX_LOCK:
            ok, msg = run_action(kind, payload)
        self._send(200 if ok else 409, {"ok": ok, "message": msg})


def main():
    host, port = config.get("hub", "host", "127.0.0.1"), int(config.get("hub", "port", 8766))
    if host not in ("127.0.0.1", "localhost", "::1"):
        log("只许监听本机，hub.host 改回 127.0.0.1")
        host = "127.0.0.1"
    reg.ensure_token()
    try:
        httpd = ThreadingHTTPServer((host, port), Handler)
    except OSError as e:                           # 端口被占＝已经有一个枢纽在跑
        log("起不来（%s），可能已有枢纽在运行" % type(e).__name__)
        return 1
    threading.Thread(target=worker, name="hub-queue", daemon=True).start()
    log("枢纽已在 http://%s:%s/ 监听（仅本机）" % (host, port))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("枢纽停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main() or 0)
