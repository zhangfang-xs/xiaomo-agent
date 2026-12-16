# Xiaomo (xiaomo-agent)

[![CI](https://github.com/zhangfang-xs/xiaomo-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangfang-xs/xiaomo-agent/actions/workflows/ci.yml)

[中文](README.md)

A voice/text assistant for **WeChat desktop on Windows**. It uses a **dedicated WeChat account** to message you, send voice notes and files, take and place WeChat voice calls, and hand tasks to other agents (Claude, Codex, or your own services), reporting the results back in WeChat.

> ⚠️ **For learning and research only.** This project drives a personal WeChat client through UI automation, which may violate WeChat's terms of service and can get the account restricted or banned. Use a dedicated account, message only yourself, and judge the risk for yourself. No detection-evasion features are provided.

Code comments, prompts and the other docs are in Chinese; this page covers setup and usage.

## Status (work in progress)

| Feature | Status |
|---|---|
| Send text, files and images to the owner; pick the right window when several WeChat clients are open | ✅ Stage 1 |
| Conversation memory across text, voice and calls; recognises messages sent by other local programs; rolling summary | ✅ Stage 1 |
| Local HTTP hub so other programs can ask the assistant to send messages; queues while busy, never interrupts a call | ✅ Stage 1 |
| Read the chat and reply with an LLM (tools: time, remember/forget); ignores history and the assistant's own messages | ✅ Stage 1b |
| Send and receive voice notes (WeChat "convert to text", then play-and-transcribe, otherwise say it was not heard); replies by voice when the owner speaks | ✅ Stage 2a (checked on real WeChat) |
| Real-time WeChat voice calls (Alibaba Cloud Model Studio, Qwen Omni): auto-answer the owner's voice calls, call the owner to deliver a message, use tools during the call, hang up after goodbye | ✅ Stage 2b (checked on real WeChat) |
| Dispatch tasks to other agents (presets for local Claude Code / Codex CLIs, or any HTTP endpoint), report results in WeChat, optional call-back | ✅ Stage 3 (checked for real) |
| MCP server: Claude Code, Codex, Cursor and other AIs can message, send files, voice notes or call you through Xiaomo | ✅ (checked for real) |
| One-click installer, desktop icon, settings page (names, key, model, voice preview, calls, agents, start/stop, logs) | ✅ |

## Requirements

- Windows 10/11, Python 3.11+
- WeChat 4.x desktop, signed in with a dedicated assistant account that has you as a contact (with a remark name). Use that account only for Xiaomo: WeChat does not tell programs who sent a message, so anything sent from it elsewhere is read as coming from you
- Alibaba Cloud Model Studio (DashScope) API key
- [Voicemeeter](https://vb-audio.com/Voicemeeter/) (free virtual audio mixer) for voice notes and calls

## Install

```powershell
git clone https://github.com/zhangfang-xs/xiaomo-agent.git
cd xiaomo-agent
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

No git? On GitHub click **Code → Download ZIP**, unzip, and run the third line inside the unzipped folder.

The installer creates the virtual environment (`.venv`), installs the dependencies, prepares `config.toml` and `.env`, puts a **小茉** icon on your desktop and opens the settings page. Running it again is safe; existing settings are kept.

<details><summary>Manual install</summary>

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy config.example.toml config.toml   # set owner.chat_title to your remark name in the assistant account
copy .env.example .env                 # fill in DASHSCOPE_API_KEY
.venv\Scripts\python -m xiaomo.app      # start the hub and open the settings page
```
</details>

## Settings page

Double-click **小茉** on the desktop: it starts Xiaomo if it isn't running (only the settings page while the DashScope API key is still missing) and opens the settings page in your browser. There you can:

- set what the assistant calls you, your **remark name** in the assistant account (must match the chat title exactly) and the assistant's name;
- enter the DashScope API key (stored only in the local `.env`; the page never shows it again);
- pick the text model, when to reply by voice, and the **voice** (the 56 Qwen realtime voices, Mandarin and dialects, each with a **preview**);
- turn auto-answering your calls on or off, and add a line or two of instructions for calls;
- register agents for task handoff (Claude Code, Codex);
- see which background programs run, start / stop / quit with one click, send yourself a test text or voice note, and read the logs.

Changes apply from the next message, **no restart needed**. The page is local only (`127.0.0.1`), and changing settings needs the pass the desktop icon brings along, so other web pages can't change them.

## Start

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1           # hub, text watcher, call watcher, realtime voice session
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Status   # what is running
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Stop     # stop everything and restore the audio devices
```

Text only, no calls: `-Parts hub,text`. Each program runs at most once, so starting twice is harmless. Logs go to `state\logs\`. The dispatch runner starts by itself when a task is dispatched.

Runtime state (memory, logs, token) lives in `state\` and contains chat content — **do not upload it**.

## Commands

```powershell
python -m xiaomo.wechat.ui --dry                        # only open your chat, to check it is found
python -m xiaomo.wechat.ui --text-only --msg "test"     # send one text message
python -m xiaomo.hub.client text "hello" --from my-script
python -m xiaomo.hub.client voice "meeting moved to 3pm" --from calendar
python -m xiaomo.call.outbound --text "meeting moved to 4pm"   # call the owner and say this
python -m xiaomo.hub.client register --name Claude --type cli --preset claude-code
python -m xiaomo.hub.client dispatch --to Claude --task "turn the invoices in Downloads into a spreadsheet"
```

## Voice notes and calls

1. Install Voicemeeter (the standard edition is enough) and reboot.
2. In Voicemeeter, route **AUX Input** to **B2** and **Voicemeeter Input** to **B1**.
3. Run `powershell -ExecutionPolicy Bypass -File scripts\audio_mode.ps1 -Mode list` to see your device names; adjust `[audio]` in `config.toml` if they differ.

The system default audio devices are switched to Voicemeeter only while a voice note is being sent or played, or a call is active, and are always switched back. If a program is killed mid-way, run `scripts\audio_mode.ps1 -Mode normal -StateFile state\audio_before.json`.

Only the owner's voice calls are auto-answered (not video calls, not other people); `call.auto_answer = false` turns this off. After saying goodbye the assistant waits for its last words to finish before hanging up, and cancels the hang-up if you start talking again ("wait…"). Hang-up does not need the mouse; if it still fails, the assistant says so instead of claiming it hung up. While a call is ringing or active, nothing else touches WeChat. The call programs run at higher priority and dispatched agents at lower priority, so background work is less likely to make the call audio stutter.

## Dispatching tasks

Register agents first (the registry starts empty):
- **Local CLI**: `--preset claude-code` (edits only its own work folder, read-only elsewhere), `--preset codex` (sandboxed, can write its work folder), `--preset codex-full` (**full access, no sandbox** — only if you understand the consequences), or `--command '["mytool", "{workdir}"]'`.
- **HTTP**: `--type http --endpoint ...`. The endpoint receives `{"id","task","prompt","from","reply_url","reply_token"}` and either answers `{"ok": true, "result": "..."}` right away, or returns 202 and later POSTs the result to `reply_url` with the per-task `reply_token`.

Registered agents and their aliases are listed in the model's prompt; the `claude-code` preset also answers to common speech-to-text slips such as "cloud". The assistant only says a task was handed over when it really was (and does not read out job numbers); if the model claims "handed over", "remembered" or writes an agent's result itself without the matching tool call, the reply is rejected and retried, and otherwise it admits nothing was done. The same task is not sent twice while pending, and at most 6 tasks go out in 10 minutes. Results come back in WeChat (full text in `state\work\<id>\结果.md`), with an optional call-back. Files an agent puts in the job's `要发的文件` folder are sent as WeChat files afterwards (up to 5, 20 MB each); SVG images are first rendered to PNG with the built-in Edge browser, because WeChat on phones cannot open SVG.

## MCP server

Lets MCP-capable AIs (Claude Code, Codex, WorkBuddy, Cursor…) reach you through Xiaomo — e.g. message you when a long job finishes, or call you when they need a decision.
Nothing extra to install: the protocol is implemented with the standard library and starts in a second or two.

Register it in your client (replace `<xiaomo-dir>`; the hub must be running):

- **Claude Code**: `claude mcp add -s user xiaomo -e PYTHONPATH=<xiaomo-dir> -- <xiaomo-dir>\.venv\Scripts\python.exe -m xiaomo.mcp_server`
  (`-s user` makes it available in every project; without it, only in the folder where you ran the command. `claude mcp list` should show `✔ Connected`.)
- **Codex** (`~/.codex/config.toml`):
  ```toml
  [mcp_servers.xiaomo]
  command = '<xiaomo-dir>\.venv\Scripts\python.exe'
  args = ["-m", "xiaomo.mcp_server"]
  env = { PYTHONPATH = '<xiaomo-dir>' }
  ```
- **WorkBuddy**: Experts·Skills·Connectors → manage (top right) → Add MCP, then add to `mcpServers` in the config it opens (`~/.workbuddy/mcp.json`):
  ```json
  "xiaomo": {
    "type": "stdio",
    "command": "<xiaomo-dir>\\.venv\\Scripts\\python.exe",
    "args": ["-m", "xiaomo.mcp_server"],
    "env": { "PYTHONPATH": "<xiaomo-dir>" }
  }
  ```
  After saving, the list should show `xiaomo 6/6`. (If you edit the file with another editor, WorkBuddy does not reload it until you save once in its own editor.)
- **Other clients**: command `python -m xiaomo.mcp_server` (stdio) with `PYTHONPATH=<xiaomo-dir>`.

Tools: `send_text`, `send_file`, `send_voice`, `call_owner`, `status`, and `recent_messages` (reads your recent chat with Xiaomo — **off by default**, enable with `allow_read = true` under `[mcp]` in `config.toml`). Everything goes only to you and follows the hub's rules (queue while busy, never interrupt a call); results are reported honestly ("sent", "queued", "not sent"). There is no dispatch tool, so AIs cannot bounce tasks to each other through Xiaomo.

## The WeChat window

- **Use the assistant account only for Xiaomo**: WeChat's UI does not tell programs who sent a message, so anything sent from that account elsewhere is read as coming from you. Other programs should send through the hub.
- **Minimized after use**: after replying, sending results or a call, the assistant's WeChat is minimized again. Set `[wechat] minimize_after` to `auto` (leave it if you were using it) or `never`.
- **No replies to history**: on start-up only new messages are handled; if the chat is scrolled up, the "N new messages" bar is clicked first.

## Docs (Chinese)

[Architecture](docs/架构.md) · [FAQ / troubleshooting](docs/常见问题.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

UI element names live in `xiaomo/wechat/ui_names.py`, so a WeChat update usually means editing that one file.

## Tests

```powershell
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m unittest discover -s tests -p "test_*.py"
```

Tests run in a temporary folder and never touch WeChat, the network, real agents or audio devices. One test scans every file that would be committed for personal information. CI runs them on Windows with Python 3.11–3.13.

## License

[MIT](LICENSE) © 2026 zhangfang-xs
