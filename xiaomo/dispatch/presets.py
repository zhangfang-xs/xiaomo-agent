# -*- coding: utf-8 -*-
"""本机命令行智能体的预设。登记时 `--preset claude-code` 就不用自己写命令。

命令里可用的占位：{workdir}（这件活的工作文件夹）、{out_file}（让它把最后回复写到这个文件）。
prompt：stdin＝提示词从标准输入喂；result：stdout＝标准输出就是结果；file＝读 {out_file}；claude-json＝Claude 的 JSON 输出。
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess

PRESETS = {
    # Claude Code：只读别处、只在工作文件夹里改（acceptEdits 只放行工作文件夹里的编辑）
    "claude-code": {
        "command": ["claude", "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
                    "--allowedTools", "Read", "Glob", "Grep", "WebSearch", "WebFetch"],
        "prompt": "stdin", "result": "claude-json",
        # 语音转写常把 Claude 听成 cloud、克劳德（真机测试：微信转写成「让cloud帮我查一下」）
        "aliases": ["claude", "cloud", "克劳德", "克劳"],
        "rule": "只能在当前工作文件夹（{workdir}）里新建或修改文件；别处的文件只读不改。不装软件、不改系统设置、不发消息或邮件、不删任何东西。"
                # 真机测试：查「美国哪些地区在下雪」时它用 curl、PowerShell 下载气象数据，没人批准全被拦，10 分钟超时没办成
                "查网上的资料用 WebSearch、WebFetch；用 curl、PowerShell、python 等命令联网下载会因为没人批准被拦住，别在上面耗时间。",
    },
    # Codex：工作文件夹可写的沙盒。Windows 上沙盒有时会拦住后台命令，那就换 codex-full（见下）
    "codex": {
        "command": ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "workspace-write",
                    "-C", "{workdir}", "-o", "{out_file}", "-"],
        "prompt": "stdin", "result": "file",
        "rule": "新文件写在当前工作文件夹（{workdir}）。不删除或覆盖别处的文件、不装软件、不改系统设置、不发消息或邮件。",
    },
    # Codex 完全权限（没有沙盒、不请示）：能改哪里全靠提示词里的规矩。只在你明白风险时用
    "codex-full": {
        "command": ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--dangerously-bypass-approvals-and-sandbox",
                    "-C", "{workdir}", "-o", "{out_file}", "-"],
        "prompt": "stdin", "result": "file",
        "rule": ("你有这台电脑的完全权限（没有沙盒）。只做这件事需要的操作；新文件默认写在当前工作文件夹（{workdir}）。"
                 "没明确要求的，不要删除或覆盖文件（要删的列出来让{owner}定）、不装或卸软件、不改系统设置和注册表、"
                 "不结束别的程序、不发消息或邮件、不碰密码和密钥。拿不准会不会出事的，先不做，写清楚让{owner}决定。"),
    },
}


def _claude_desktop_bundled():
    """Claude 桌面版自带的 claude.exe（商店版的 AppData 被虚拟化，要看 Packages 里的真实位置）。"""
    roaming, local = os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")
    pats = [os.path.join(roaming, "Claude", "claude-code", "*", "*", "claude.exe"),
            os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude", "claude-code", "*", "*", "claude.exe")]
    found = [p for pat in pats for p in glob.glob(pat)]

    def ver(p):
        return [int(x) if x.isdigit() else 0 for x in os.path.basename(os.path.dirname(os.path.dirname(p))).split(".")]
    return sorted(found, key=ver)[-1] if found else None


def _codex_store_app():
    """Codex 桌面版（微软商店）里的 codex.exe。"""
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"],
                           capture_output=True, timeout=60, creationflags=0x08000000)
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            exe = os.path.join(line.strip(), "app", "resources", "codex.exe")
            if line.strip() and os.path.isfile(exe):
                return exe
    except Exception:
        pass
    return None


FINDERS = {"claude": _claude_desktop_bundled, "codex": _codex_store_app}


def resolve_exe(name):
    """命令的第一个词 -> 可执行文件路径。找不到抛 RuntimeError。"""
    if os.path.isabs(name) and os.path.isfile(name):
        return name
    p = shutil.which(name)
    if p:
        return p
    finder = FINDERS.get(os.path.splitext(os.path.basename(name))[0].lower())
    p = finder() if finder else None
    if p:
        return p
    raise RuntimeError("本机找不到 %s（装好了吗？或者登记时用 --command 写全路径）" % name)


def spec_of(agent):
    """登记表里一位命令行智能体 -> {"command", "prompt", "result", "rule"}。"""
    base = dict(PRESETS.get(agent.get("preset") or "", {}))
    if agent.get("command"):
        base["command"] = list(agent["command"])
    for k in ("prompt", "result", "rule"):
        if agent.get(k):
            base[k] = agent[k]
    base.setdefault("prompt", "stdin")
    base.setdefault("result", "stdout")
    base.setdefault("rule", PRESETS["claude-code"]["rule"])
    if not base.get("command"):
        raise RuntimeError("这位命令行智能体没有命令（登记时给 --preset 或 --command）")
    return base
