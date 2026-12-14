# 参与开发

欢迎提问题、提改进。先看 [架构](docs/架构.md) 了解各部分怎么配合。

## 准备环境

```powershell
git clone https://github.com/zhangfang-xs/xiaomo-agent.git
cd xiaomo-agent
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

## 改完要过的检查（和 CI 一样）

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m unittest discover -s tests -p "test_*.py"
```

CI 在 Windows 上用 Python 3.11、3.12、3.13 各跑一遍，还会检查 `scripts\*.ps1` 能被 Windows PowerShell 5.1 读懂（要带 UTF-8 BOM）。

## 写测试的规矩

- **不碰真东西**：不连微信、不发消息、不打电话、不调大模型、不起真的 Claude／Codex、不碰真声卡。模块里大写的 `SEND`、`POST`、`RUN`、`SPAWN` 这类是留给测试换掉的口子；界面相关的用假窗口对象。
- 测试从 `tests/_env.py` 开始：每个测试进程一个临时主目录，主人叫「老板」、助理叫「阿茉」，用来证明代码没写死默认称呼。
- 修毛病时先写一条修之前会失败的测试。

## 隐私

`tests/test_wechat_and_privacy.py` 会扫描所有会进 git 的文件，发现本机路径、微信号、邮箱、IP、手机号、像密钥的字符串就失败。你自己的私人词（名字、用户名、私人系统的叫法……）写进一个不进 git 的文本文件，一行一个，用环境变量 `XIAOMO_PRIVACY_WORDS` 指向它，测试会一起查——别把这些词写进测试本身。别把你自己的聊天内容、`state\` 里的东西、真实的设备 ID、密钥写进代码、测试或文档。提交日志、截图前也看一眼。

## 微信改版

界面元素名都在 `xiaomo/wechat/ui_names.py`。提改版适配时请写明微信版本号，并说明在真微信上核对过哪些（`--dry`、给自己发文字、语音条、电话）。

## 提交

- 一个提交做一件事，说明写清楚为什么改。
- 新功能先开 issue 说一下想法，免得白做。
- 提交即同意以 [MIT](LICENSE) 许可发布你的改动。
