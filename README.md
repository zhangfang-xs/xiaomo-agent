# 小茉（xiaomo-agent）

[![CI](https://github.com/zhangfang-xs/xiaomo-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangfang-xs/xiaomo-agent/actions/workflows/ci.yml)

[English](README.en.md)

跑在 Windows 电脑上的微信语音／文字智能助理：用一个**专用微信号**替你收发消息、发语音条和文件、接打微信语音电话，并把事情派给别的智能体（Claude、Codex、你自己的服务）去办，办完把结果发回微信。

> ⚠️ **仅供学习研究。** 本项目通过界面自动化操作个人微信，可能违反微信的软件许可及服务协议，有被限制或封号的风险。请只用自己的专用号、只给自己发消息，使用前自行评估。本项目不提供任何绕过检测的手段。

## 现在能做什么（开发中）

| 功能 | 状态 |
|---|---|
| 发微信文字、文件、图片给主人；多开微信时只认助理专用号 | ✅ 阶段 1 |
| 会话记忆：文字、语音、电话是同一场；认得哪些是本机程序发的；滚动摘要 | ✅ 阶段 1 |
| 通讯枢纽：本机 HTTP 接口，别的程序请助理发消息；忙时排队，通话中不抢微信 | ✅ 阶段 1 |
| 读聊天页、用大模型回复主人（可调工具：时间、记住／忘掉）；不回历史、不把本机发的当主人的话 | ✅ 阶段 1b |
| 发语音条、收语音条（微信「转文字」→ 放一遍录下来转写 → 都不行照实说没听清）；主人发语音就用语音回 | ✅ 阶段 2a（真机验过） |
| 微信实时语音电话（阿里云百炼 Qwen Omni）：自动接主人的语音来电、主动打给主人讲一段内容、电话里能用工具、说再见后挂断 | ✅ 阶段 2b（真机验过） |
| 派活给其他智能体（本机命令行 Claude Code／Codex 有预设，或任何 HTTP 接口），办完在微信里回报，可回电 | ✅ 阶段 3（真机验过） |
| MCP 接口：Claude Code、Codex、Cursor 这些 AI 经小茉给你发微信、发文件、发语音条、打电话 | ✅（真机验过） |
| 一键安装、桌面图标、设置页（称呼、密钥、模型、音色试听、电话、派活、启停、日志） | ✅ |

## 要求

- Windows 10/11，Python 3.11 以上
- 微信 4.x 桌面版，登录一个**助理专用号**，把你自己加为好友并设好备注名。这个号只给小茉用：微信不告诉程序消息是谁发的，别处用这个号发的消息会被当成你说的
- 阿里云百炼（DashScope）账号和 API Key（文字回复、摘要、语音）
- 语音条、电话还要 [Voicemeeter](https://vb-audio.com/Voicemeeter/)（免费的虚拟声卡，见下面「语音条」）

## 安装

```powershell
git clone https://github.com/zhangfang-xs/xiaomo-agent.git
cd xiaomo-agent
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

没装 git：在 GitHub 页面点 **Code → Download ZIP**，解压后在解压出来的文件夹里运行第三行。

安装脚本会建虚拟环境（`.venv`）、装依赖、准备 `config.toml` 和 `.env`、在桌面放一个「**小茉**」图标，最后打开设置页。重复运行没关系，已有的配置不会被覆盖。

<details><summary>不想用脚本，手动装</summary>

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy config.example.toml config.toml   # 改 owner.chat_title 为你在助理号里的备注名
copy .env.example .env                 # 填 DASHSCOPE_API_KEY
.venv\Scripts\python -m xiaomo.app      # 起通讯枢纽并打开设置页
```
</details>

## 设置页

双击桌面上的「小茉」：没在跑就把小茉起来（百炼 API Key 还没填时只开设置页），然后在浏览器里打开设置页。在设置页里可以：

- 填你的称呼、你在助理号里的**备注名**（要和聊天窗口标题一字不差）、助理的名字；
- 填百炼 API Key（只存在本机的 `.env`，页面不会再显示它）；
- 选文字模型、什么时候用语音回、**音色**（百炼实时语音的 56 种，普通话和各地方言，每种都能先**试听**）；
- 开关「自动接你打来的电话」，给电话里的助理加一两句要求；
- 登记派活的智能体（Claude Code、Codex）；
- 看哪些后台程序在跑，一键启动、停止、完全退出；给自己发一条测试文字或语音条；看日志。

改了设置**不用重启**，下一条消息就按新的来。设置页只在本机打开（`127.0.0.1`），要靠桌面图标带的通行码才能改设置，别的网页改不了。

## 启动

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1           # 起通讯枢纽、文字监视、通话监视、实时语音会话
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Status   # 看哪些在跑
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Stop     # 全停，并把声卡切回
```

只要文字不要电话：`-Parts hub,text`。每个程序只会跑一份，重复启动没关系。日志在 `state\logs\`。派活的后台程序不用起，派活时自己起。

## 单独运行和命令行

```powershell
python -m xiaomo.wechat.ui --dry                        # 只打开你的会话核对
python -m xiaomo.wechat.ui --text-only --msg "测试"      # 发一句文字
python -m xiaomo.hub.server                             # 起通讯枢纽（只监听 127.0.0.1）
python -m xiaomo.hub.client text "别的程序请发的话" --from 我的脚本
python -m xiaomo.assistant.watcher                     # 文字监视：主人发来消息就回（含语音条）
python -m xiaomo.hub.client voice "会议改到三点" --from 日程   # 用语音条发
python -m xiaomo.call.watcher                          # 通话监视：切声卡、自动接主人来电
python -m xiaomo.call.realtime                         # 实时语音会话：电话里听和说
python -m xiaomo.call.outbound --text "会议改到四点"      # 给主人打电话讲这段（也可以 hub.client call）
python -m xiaomo.hub.client register --name Claude --type cli --preset claude-code --alias 克劳德
python -m xiaomo.hub.client dispatch --to Claude --task "把下载文件夹里的发票整理成表"
```

运行状态（会话记忆、日志、令牌）都在 `state\`，里面有聊天内容，**不要上传**。

## 语音条

1. 装 Voicemeeter（标准版就够），装完重启。
2. 在 Voicemeeter 里：把 **AUX Input**（VAIO3/AUX 那一路）送到 **B2**；把 **Voicemeeter Input** 那一路送到 **B1**。
3. 运行 `powershell -ExecutionPolicy Bypass -File scripts\audio_mode.ps1 -Mode list` 看你电脑上的设备名，名字不一样就改 `config.toml` 的 `[audio]`。
4. `.env` 里要有 `DASHSCOPE_API_KEY`（合成和识别都用它）。

怎么工作的：
- **发**：先合成好声音；只在空闲时把系统默认和微信的声卡临时切到 Voicemeeter，按住右 Alt＋「发语音」，把声音写进 AUX，松开后确认列表里出现新语音条，**一定切回**。合成失败、找不到设备时根本不动声卡；通话中不发。发不出去就改发文字并说明原因。
- **收**：先右键语音条点微信的「语音转文字」；不行就点一下让它播放（这条语音的几秒里系统默认声卡临时切到 Voicemeeter，不从音箱放），录下来交给百炼识别；都不行就照实回「没听清」，不瞎猜。不读微信的本机数据库。

切声卡前的默认设备记在 `state\audio_before.json`，万一程序中途被关，再运行一次 `scripts\audio_mode.ps1 -Mode normal -StateFile state\audio_before.json` 就能切回。

## 微信电话

两个常驻程序：**通话监视**（`xiaomo.call.watcher`）和**实时语音会话**（`xiaomo.call.realtime`），Voicemeeter 的接法同语音条。

- **来电**：主人打来的语音电话自动接（别人打来的、视频电话不接，`call.auto_answer` 可关）；以出现「挂断」按钮或计时为接通。响铃时系统默认声卡切到 Voicemeeter，电话结束、窗口消失几秒后才切回，通话没结束绝不切回。
- **说话**：微信的声音从 Out B1 进实时模型，模型的声音写进 AUX（送到 B2 给微信）。主人一开口就停下正在播的话。文字助理能用的工具（时间、记住、派活……）电话里也能用，外加挂断。整通电话记进同一份会话记忆。
- **挂断**：主人说「挂了／再见」，助理说一句告别、播完再挂；说完再见主人又开口（「等一下」）就先不挂。挂断不用鼠标（窗口被别的程序挡住也行），实在挂不掉照实说「没挂掉，请你那边挂一下」。
- **不打架**：电话响铃、通话期间，文字监视和通讯枢纽都不碰微信。两个电话程序优先级调高，派出去的活优先级调低，电脑忙时声音不容易卡（CPU 很弱的电脑上，通话时最好别让智能体在本机办大活）。
- **去电**：`python -m xiaomo.call.outbound --text ...`，或通讯枢纽 `POST /v1/call`，或主人在微信里说「给我打个电话」（文字助理的 `call_owner` 工具）。正在通话、正在拨别的、两个常驻程序没在跑时不拨，照实说原因。接没接以聊天页上微信自己记的通话记录为准；结果记进 `state\call_results.jsonl`。

## 派活

先登记智能体（登记表一开始是空的）：
- **本机命令行**：`--type cli --preset claude-code`（只在工作文件夹里改，别处只读）、`--preset codex`（工作文件夹可写的沙盒）、`--preset codex-full`（完全权限、没有沙盒，只靠提示词里的规矩，自己掂量）；或者 `--command '["mytool", "{workdir}"]'` 自己写命令。程序会自己找 `claude`／`codex`（PATH、Claude 桌面版自带的、Codex 商店版）。
- **HTTP 接口**：`--type http --endpoint ...`。收到 `{"id","task","prompt","from","reply_url","reply_token"}`；当场回 `{"ok": true, "result": "..."}` 就算办完，或回 202 以后再 POST 到 `reply_url`（带 `reply_token`，不需要枢纽令牌）。

主人在微信或电话里说「让 Claude 把……整理一下」，助理就调 `dispatch_task` 交出去：
- 登记过的智能体和别名都写在给模型的提示词里；`claude-code` 预设自带 cloud、克劳德 这类语音常听错的叫法。主人没说交给谁、助理自己又办不了时，会问一句要不要交给谁，不替主人选。
- 只有真交出去了才说「已交给」（不念编号），没交出去照实说；同一件还在办不再交，10 分钟里交了 6 件先停。模型要是没调工具就说「已交给」「已记住」，或者自己编「【某某 办完了】」，一律拦下来重来，重来还不办就照实说没办成。
- 每件活有自己的工作文件夹（`state\work\<编号>`），办完把结果发到微信（太长的全文在 `结果.md`），要回电的再打电话；微信没发出去也会记进会话。
- **发文件**：智能体把要给主人的图片、文档放进工作文件夹里的 `要发的文件`，办完跟着结果经微信发过去（最多 5 个、每个 20 MB 以内）；SVG 会先用 Windows 自带的 Edge 画成 PNG，手机上能直接打开。
- 问「交代的事怎么样了」「Claude 在忙什么」调 `task_status`。

## MCP 接口

让支持 MCP 的 AI（Claude Code、Codex、WorkBuddy、Cursor……）经小茉找到你：长任务办完发微信告诉你、出了错要你拿主意就打电话。
不用另装东西（协议是小茉自己用标准库写的，启动只要一两秒）。

在 AI 客户端里登记（`<小茉目录>` 换成你的路径；通讯枢纽要开着）：

- **Claude Code**：`claude mcp add -s user xiaomo -e PYTHONPATH=<小茉目录> -- <小茉目录>\.venv\Scripts\python.exe -m xiaomo.mcp_server`
  （`-s user`＝所有项目都能用；不写的话只在运行这条命令的那个文件夹里能用。登记好用 `claude mcp list` 看到 `✔ Connected` 就是通了）
- **Codex**（`~/.codex/config.toml`）：
  ```toml
  [mcp_servers.xiaomo]
  command = '<小茉目录>\.venv\Scripts\python.exe'
  args = ["-m", "xiaomo.mcp_server"]
  env = { PYTHONPATH = '<小茉目录>' }
  ```
- **WorkBuddy**：「专家·技能·连接器」→ 右上角管理 → 添加 MCP，在打开的配置文件（`~/.workbuddy/mcp.json`）的 `mcpServers` 里加：
  ```json
  "xiaomo": {
    "type": "stdio",
    "command": "<小茉目录>\\.venv\\Scripts\\python.exe",
    "args": ["-m", "xiaomo.mcp_server"],
    "env": { "PYTHONPATH": "<小茉目录>" }
  }
  ```
  保存后列表里出现 `xiaomo 6/6 个工具已启用` 就是通了。（直接用别的编辑器改这个文件，WorkBuddy 不会马上重读，要在它自己的编辑器里保存一次。）
- **其他客户端**：命令 `python -m xiaomo.mcp_server`（stdio），环境变量 `PYTHONPATH=<小茉目录>`。

工具：`send_text`（发文字）、`send_file`（发图片／文件）、`send_voice`（发语音条）、`call_owner`（打电话让小茉讲给你听）、`status`（小茉忙不忙）、`recent_messages`（读你和小茉最近的对话，**默认不许**，要在 `config.toml` 的 `[mcp]` 里写 `allow_read = true`）。
都只发给你本人，排队、通话中不打扰这些规矩跟通讯枢纽一样；结果照实说（「已发」「排队」「没发」）。没有派活工具，免得 AI 之间经小茉互相派活。

## 微信窗口

- **助理号只给小茉用**：微信的界面不告诉程序一条消息是谁发的，小茉只认得自己发过的。别在手机或别的电脑上用助理号发消息；别的程序要发，经通讯枢纽发。
- **动完缩回去**：小茉回复、发结果、电话挂断以后，把助理的微信缩回去（最小化）。不想这样就改 `config.toml` 的 `[wechat] minimize_after`：`auto`＝你正开着用的时候不缩，`never`＝不管。
- **不回历史**：每次启动只处理之后的新消息；聊天页没滚到底时先点「N条新消息」再读。

## 微信改版怎么办

界面元素名（窗口类名、控件 ID、按钮名）集中在 `xiaomo/wechat/ui_names.py`，改版后一般只改这一个文件。

## 文档

- [架构](docs/架构.md)：几个程序怎么配合、代码目录、`state\` 里的文件、微信改版怎么改
- [常见问题](docs/常见问题.md)：找不到窗口、声卡没切回、派活没结果……
- [安全](SECURITY.md)：令牌、密钥、派活权限，怎么报告漏洞
- [参与开发](CONTRIBUTING.md)：环境、检查、写测试的规矩
- [更新记录](CHANGELOG.md)

## 测试

```powershell
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m unittest discover -s tests -p "test_*.py"
```

测试全在临时文件夹里跑，不连微信、不发消息、不调大模型、不碰声卡；其中一条会扫描所有会进 git 的文件，查有没有私人信息。GitHub 上每次推送都会在 Windows 上用 Python 3.11–3.13 自动跑一遍。

## 许可证

[MIT](LICENSE) © 2026 zhangfang-xs（账房先生）
