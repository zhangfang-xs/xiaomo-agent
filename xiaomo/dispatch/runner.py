# -*- coding: utf-8 -*-
"""后台办事：把某位智能体排着的交办单一件件办完，结果发到主人微信。

    python -m xiaomo.dispatch.runner --drain <登记名>      （交办时自动起，一般不用手动跑）
    python -m xiaomo.dispatch.runner --status

- 同一位一次只办一件（文件锁）；别的进程在办就退出，它会接着办。
- 命令行智能体：按预设或登记的命令跑，提示词从标准输入喂，超时（dispatch.timeout_minutes，默认 20）就停。
- HTTP 智能体：POST {"id","task","prompt","from","reply_url","reply_token"}。当场回 {"ok": true, "result": "..."} 就算办完；
  回 {"accepted": true}（或 HTTP 202）就等它之后 POST 到 reply_url（通讯枢纽 /v1/task/result，带 reply_token）。
- 办完或没办成都在微信里告诉主人（经通讯枢纽，排队发）；要回电的再打电话。全文存在工作文件夹的 结果.md。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from .. import config
from ..hub import registry as reg
from . import jobs as J
from .presets import resolve_exe, spec_of

TEXT_MAX = 1500
SEND = None          # 测试换成假的：SEND(text, sender) -> (ok, 说明)
CALL = None          # 测试换成假的：CALL(topic, text) -> (ok, 说明)
POST = None          # 测试换成假的：POST(url, body, headers) -> (http 状态, dict)
SEND_FILES = None    # 测试换成假的：SEND_FILES(paths, sender) -> (ok, 说明)
SVG_TO_PNG = None    # 测试换成假的：SVG_TO_PNG(svg路径, png路径) -> 成功没有
SEND_DIR = "要发的文件"   # 工作文件夹里的这个子文件夹：里面的文件办完后经微信发给主人
FILES_MAX, FILE_MB_MAX = 5, 20


def log(*a):
    line = config.now().strftime("%Y-%m-%d %H:%M:%S") + " " + " ".join(str(x) for x in a)
    print(line, flush=True)


def timeout_secs():
    return int(float(config.get("dispatch", "timeout_minutes", 20)) * 60)


# ---- 同一位一次只办一件 ----
@contextlib.contextmanager
def agent_lock(name):
    os.makedirs(config.state_dir(), exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z一-鿿]+", "_", name)[:40]
    f = open(config.state_path("dispatch_%s.lock" % safe), "a+b")
    got = False
    try:
        if os.name == "nt":
            import msvcrt
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                got = True
            except OSError:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
            except OSError:
                pass
        yield got
    finally:
        if got and os.name == "nt":
            try:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        f.close()


def drain(name):
    done = 0
    for _ in range(3):                    # 放锁后再看一眼：刚放锁时又来了一件
        with agent_lock(name) as got:
            if not got:
                return done
            while True:
                job = next((j for j in J.load_jobs() if j.get("agent") == name and j.get("status") == "queued"), None)
                if not job:
                    break
                run_job(job)
                done += 1
        if not any(j.get("agent") == name and j.get("status") == "queued" for j in J.load_jobs()):
            break
    return done


# ---- 提示词 ----
PREAMBLE = (
    "这是{owner}经微信助理{me}交给你的事。你在后台无人值守地运行，不能提问，也没人批准额外权限。\n"
    "规矩：\n1. {rule}\n2. 时间一律按{tz}。\n"
    "3. 最后一段是给{owner}的结果，会原样发到{owner}的微信：简短、纯文字、不用 Markdown 表格；"
    "做了什么、结论是什么、写了或改了哪些文件（写全路径）。没办成就说清原因。\n"
    "4. 要发给{owner}的图片、文档（比如画好的图、做好的表），存进 {send_dir}，办完会自动经微信发过去"
    "（最多 {files_max} 个、每个不超过 {file_mb} MB；手机上要能直接打开，图片用 PNG 或 JPG；只能做 SVG 也行，"
    "发之前会自动转成 PNG）。别的文件留在工作文件夹里。\n\n"
    "要办的事：{task}\n"
)


def build_prompt(job, rule):
    p = PREAMBLE.format(owner=config.owner_name(), me=config.assistant_name(), tz=config.get("time", "label") or "本地时间",
                        rule=rule.format(workdir=job["workdir"], owner=config.owner_name()), task=job["task"],
                        send_dir=os.path.join(job["workdir"], SEND_DIR), files_max=FILES_MAX, file_mb=FILE_MB_MAX)
    extra = (job.get("prompt") or "").strip()
    if extra and J._norm(extra) != J._norm(job["task"]):
        p += "\n%s按%s的意思写的说明：\n%s\n" % (config.assistant_name(), config.owner_name(), extra)
    return p


def clean_env():
    """后台起的进程环境常不全：去掉嵌套会话标记，没代理设置时补上系统代理。"""
    env = {}
    for k, v in os.environ.items():
        if k.upper() not in {x.upper() for x in env}:
            env[k] = v
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"          # 中文 Windows 上 Python 写的智能体默认用 GBK 读写，提示词和结果会乱码
    env["PYTHONUTF8"] = "1"
    # 后台没人看着：git 要登录就直接失败，别弹看不见的输入框一直等；不在办事时自己升级。
    # 真机端到端测试：派给 Claude 的活 20 分钟一个字没写就超时（同样的命令事后 36 秒办完），
    # 那段时间只看到它在同步插件市场——这些等待最可疑，先堵上
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GCM_INTERACTIVE", "never")
    env.setdefault("DISABLE_AUTOUPDATER", "1")
    if not any(k.upper() == "HTTPS_PROXY" for k in env):
        proxy = system_proxy()
        if proxy:
            env["HTTPS_PROXY"] = env["HTTP_PROXY"] = proxy
            env.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
    return env


def system_proxy():
    if os.name != "nt":
        return None
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        if winreg.QueryValueEx(k, "ProxyEnable")[0]:
            s = winreg.QueryValueEx(k, "ProxyServer")[0]
            if "=" in s:
                s = dict(x.split("=", 1) for x in s.split(";") if "=" in x).get("https") or ""
            return ("http://" + s) if s and "://" not in s else s
    except Exception:
        pass
    return None


def why(text, rc):
    t = text or ""
    if re.search(r"Not logged in|Failed to authenticate|please log ?in|401|Unauthorized", t, re.I):
        return "登录过期或没登录（rc=%s），要先在电脑上重新登录" % rc
    if re.search(r"ECONNRESET|ENOTFOUND|timed out|network|proxy", t, re.I):
        return "连不上它的服务器（rc=%s），可能是网络或代理" % rc
    last = [x for x in t.strip().splitlines() if x.strip()][-1:] or [""]
    return ("出错退出（rc=%s）：%s" % (rc, last[0][:120])).rstrip("：")


def parse_result(kind, out, out_file):
    """-> 结果文字（拿不到返回空）。"""
    if kind == "file":
        try:
            with open(out_file, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""
    if kind == "claude-json":
        for line in reversed(out.splitlines()):
            try:
                j = json.loads(line)
            except ValueError:
                continue
            return "" if j.get("is_error") else (j.get("result") or "").strip()
        return ""
    return out.strip()


def _decode(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        return b.decode(locale.getpreferredencoding(False) or "gbk", "replace")


def _kill_tree(p):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, timeout=30,
                           creationflags=0x08000000)
        else:
            p.kill()
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


def execute_cli(job, agent):
    """-> (办成没有, 结果, 备注)。"""
    os.makedirs(os.path.join(job["workdir"], SEND_DIR), exist_ok=True)
    out_file = os.path.join(job["workdir"], "_最后回复.md")
    try:
        spec = spec_of(agent)
        cmd = [x.replace("{workdir}", job["workdir"]).replace("{out_file}", out_file) for x in spec["command"]]
        cmd[0] = resolve_exe(cmd[0])
    except Exception as e:
        return False, "", str(e)[:160]
    prompt = build_prompt(job, spec["rule"])
    if spec["prompt"] == "arg":
        cmd.append(prompt)
    t0 = time.time()
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             cwd=job["workdir"], env=clean_env(), creationflags=0x08000000 if os.name == "nt" else 0)
    except Exception as e:
        return False, "", "起不来（%s）" % type(e).__name__
    try:
        out, err = p.communicate(prompt.encode("utf-8") if spec["prompt"] == "stdin" else None, timeout=timeout_secs())
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        try:
            p.communicate(timeout=30)
        except Exception:
            pass
        return False, "", "超过 %d 分钟还没办完，已停下" % (timeout_secs() // 60)
    out, err = _decode(out), _decode(err)
    text = parse_result(spec["result"], out, out_file)
    secs = int(time.time() - t0)
    if p.returncode == 0 and text:
        return True, text, "用时 %d 秒" % secs
    return False, "", why(err + "\n" + out, p.returncode)


def _post(url, body, headers):
    if POST:
        return POST(url, body, headers)
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers=dict({"Content-Type": "application/json; charset=utf-8"}, **headers))
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            return e.code, {}


def execute_http(job, agent):
    """-> (办成没有／None＝等它回, 结果, 备注)。"""
    from ..hub import client
    headers = {}
    ah = agent.get("auth_header") or ""
    if ":" in ah:
        k, v = ah.split(":", 1)
        headers[k.strip()] = v.strip()
    body = {"id": job["id"], "task": job["task"], "prompt": job.get("prompt") or "",
            "from": config.assistant_name(), "reply_url": client.base_url() + "/v1/task/result",
            "reply_token": job["reply_token"]}
    try:
        code, j = _post(agent["endpoint"], body, headers)
    except Exception as e:
        return False, "", "连不上它的接口（%s）" % type(e).__name__
    j = j if isinstance(j, dict) else {}
    text = str(j.get("result") or j.get("text") or "").strip()
    if code == 200 and j.get("ok") is not False and text:
        return True, text, "当场回了结果"
    if code == 202 or j.get("accepted"):
        return None, "", "已交过去，等它回结果"
    return False, "", "它的接口回了 HTTP %s%s" % (code, ("：" + str(j.get("error"))[:80]) if j.get("error") else "")


# ---- 回报 ----
def send_text(text, sender):
    if SEND:
        return SEND(text, sender)
    from ..hub import client
    code, j = client.request("POST", "/v1/message/text", {"text": text, "from": sender, "patient": True}, timeout=120)
    return bool(j.get("ok") or j.get("queued")), str(j.get("message") or j.get("reason") or j.get("error") or code)[:80]


def place_call(topic, text):
    if CALL:
        return CALL(topic, text)
    from ..call import outbound
    why_not = outbound.ready_reason()
    if why_not:
        return False, why_not
    return outbound.spawn(text, topic, src="交办回电"), "已开始拨号"


def _browser():
    """找 Edge／Chrome（Windows 10/11 自带 Edge）。用来把 SVG 画成 PNG：手机微信打不开 SVG（真机测试）。"""
    for p in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe", r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"):
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            return p
    return shutil.which("msedge") or shutil.which("chrome")


def _svg_size(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(4000)
    except OSError:
        return 1200, 900
    w = re.search(r'<svg[^>]*?\swidth="([\d.]+)', head)
    h = re.search(r'<svg[^>]*?\sheight="([\d.]+)', head)
    if not (w and h):
        vb = re.search(r'viewBox="[\d.\-]+[ ,]+[\d.\-]+[ ,]+([\d.]+)[ ,]+([\d.]+)"', head)
        w, h = (vb.group(1), vb.group(2)) if vb else ("1200", "900")
    else:
        w, h = w.group(1), h.group(1)
    clamp = lambda v: max(200, min(4000, int(float(v))))
    return clamp(w), clamp(h)


def svg_to_png(svg, png):
    """用无头浏览器把 SVG 画成 PNG。画不出来返回 False（调用方就照原样发 SVG）。"""
    if SVG_TO_PNG:
        return SVG_TO_PNG(svg, png)
    b = _browser()
    if not b:
        return False
    import pathlib
    w, h = _svg_size(svg)
    with tempfile.TemporaryDirectory(prefix="xm_svg_") as tmp:
        out = os.path.join(tmp, "out.png")          # 先画到纯英文路径，再挪过去
        try:
            subprocess.run([b, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                            "--no-default-browser-check", "--user-data-dir=" + os.path.join(tmp, "prof"),
                            "--window-size=%d,%d" % (w, h), "--screenshot=" + out, pathlib.Path(svg).resolve().as_uri()],
                           capture_output=True, timeout=90, creationflags=0x08000000 if os.name == "nt" else 0)
        except Exception:
            return False
        if not (os.path.isfile(out) and os.path.getsize(out) > 0):
            return False
        shutil.move(out, png)
    return True


def outgoing_files(workdir):
    """工作文件夹里「要发的文件」下的文件 -> (要发的, 没发的文件名)。太多、太大的不发，告诉主人在哪。"""
    d = os.path.join(workdir, SEND_DIR)
    if not os.path.isdir(d):
        return [], []
    for f in sorted(os.listdir(d)):                  # SVG 先画成 PNG：手机微信打不开 SVG
        p = os.path.join(d, f)
        png = os.path.splitext(p)[0] + ".png"
        if f.lower().endswith(".svg") and not os.path.exists(png):
            if svg_to_png(p, png):
                log("已把", f, "画成 PNG")
    send, skipped = [], []
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if not os.path.isfile(p):
            continue
        if f.lower().endswith(".svg") and os.path.exists(os.path.splitext(p)[0] + ".png"):
            continue                                  # 有 PNG 了就只发 PNG
        if len(send) >= FILES_MAX or os.path.getsize(p) > FILE_MB_MAX * 1024 * 1024:
            skipped.append(f)
        else:
            send.append(p)
    return send, skipped


def send_files(paths, sender):
    if SEND_FILES:
        return SEND_FILES(paths, sender)
    from ..hub import client
    code, j = client.request("POST", "/v1/message/file", {"paths": paths, "from": sender}, timeout=300)
    return bool(j.get("ok") or j.get("queued")), str(j.get("message") or j.get("reason") or j.get("error") or code)[:80]


def report(job, ok, text, note):
    """办完／没办成：存结果、发微信、记会话、要回电的打电话。"""
    from .. import memory
    name = job["agent"]
    job.update(status="done" if ok else "failed", ended=time.time(), note=note)
    full, files = "", []
    if ok:
        full = os.path.join(job["workdir"], "结果.md")
        try:
            os.makedirs(job["workdir"], exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write("# %s 办的：%s\n\n编号 %s，%s 交办。\n\n%s\n" % (name, job["task"], job["id"], job["created_text"], text))
        except OSError:
            full = ""
        body = text if len(text) <= TEXT_MAX else text[:TEXT_MAX].rstrip() + "……（太长，全文在 %s）" % full
        msg = "【%s 办完了】%s\n\n%s" % (name, job["task"][:40], body)
        files, skipped = outgoing_files(job["workdir"])
        if files:
            msg += "\n\n（附件 %d 个，接着发）" % len(files)
        if skipped:
            msg += "\n（还有 %d 个文件太多或太大没发：%s，在 %s）" % (
                len(skipped), "、".join(skipped[:5]), os.path.join(job["workdir"], SEND_DIR))
    else:
        # 不带编号：主人说不用报（编号在日志和 jobs.json 里查得到）
        msg = "【%s 没办成】%s\n原因：%s" % (name, job["task"][:40], note)
    sent, why_ = send_text(msg, name)
    job.update(sent=bool(sent), sent_note=why_)
    if ok and files:
        f_ok, f_why = send_files(files, name)
        job.update(files_sent=bool(f_ok), files_note=f_why)
        log(job["id"], "附件 %d 个" % len(files), "已发" if f_ok else "没发出去：" + f_why)
        if not f_ok:
            memory.append("system", "%s 办完的附件没发出去（%s），在 %s" % (name, f_why, os.path.join(job["workdir"], SEND_DIR)),
                          "system")
    J.save(job)
    if not sent:                          # 微信没发出去：至少记进会话，助理被问到时知道
        memory.append("system", msg[:600], "system")
    log(job["id"], "办完" if ok else "没办成", "；微信", "已发" if sent else "没发出去：" + why_)
    if ok and job.get("callback"):
        c_ok, c_why = place_call("%s 办完了：%s" % (name, job["task"][:30]), text[:600])
        log(job["id"], "回电话", c_ok, c_why)
    return job


def run_job(job):
    agent = reg.find_agent(job["agent"])
    job.update(status="running", started=time.time())
    J.save(job)
    if not agent:
        return report(job, False, "", "这位智能体已经注销了")
    if agent.get("type") == "http":
        ok, text, note = execute_http(job, agent)
        if ok is None:
            job.update(status="waiting", note=note)
            J.save(job)
            log(job["id"], note)
            return job
    else:
        ok, text, note = execute_cli(job, agent)
    return report(job, ok, text, note)


def accept_reply(jid, token, ok, text):
    """HTTP 智能体之后回的结果（通讯枢纽 /v1/task/result 调）。-> (收下没有, 说明)。"""
    import secrets as _s
    job = J.load(jid or "")
    if not job:
        return False, "没有这张交办单"
    if not token or not _s.compare_digest(str(token).encode("utf-8"), str(job.get("reply_token") or "").encode("utf-8")):
        return False, "reply_token 不对"
    if job.get("status") in ("done", "failed"):
        return False, "这张单已经结了"
    text = (text or "").strip()
    report(job, bool(ok) and bool(text), text, "它回了结果" if ok else (text[:120] or "它说没办成"))
    return True, "已收下"


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(prog="python -m xiaomo.dispatch.runner")
    ap.add_argument("--drain", default="")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)
    if a.status:
        print(J.status_text(10))
        return 0
    if a.drain:
        n = drain(a.drain)
        log("办完", n, "件", a.drain)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
