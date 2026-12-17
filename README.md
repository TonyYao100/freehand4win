# freehand4win

**把决定权交给模型 —— 复刻微软 [FreeHand](https://github.com/microsoft/FreeHand) 核心思想的原生 Windows 极简 Agent Harness。**

> 零第三方依赖（仅 Python 3.10+ 标准库），专为原生 Windows 打造（不依赖 WSL）。

## 核心理念

微软开源的 FreeHand 遵循“苦涩的教训（The Bitter Lesson）”：**给前沿模型一个 Shell、它自己的记忆和一块计量表，其余一切由它自己决定。**

| 设计维度 | 传统 Agent 框架 | freehand4win |
|---|---|---|
| **策略** | 长系统提示词、规划模式、强制工作流 | 仅 ~160 词运行环境描述，不立规则 |
| **执行** | 几十个预设工具、固定超时 | **唯一一个 `shell` 工具**（默认 PowerShell / pwsh，支持 cmd 与 Git Bash），模型按需构造命令并自行指定 `timeout_s` |
| **记忆** | 到达阈值强制自动压缩 | **可编辑的 `transcript.json`**：每轮写入磁盘，模型可通过 `shell` 自行删减、重组或插入本地图片；若 API 拒绝编辑后的上下文，框架自动回滚到 `transcript.last_good.json` 并反馈错误 |
| **计量表** | 隐藏在框架内部 | 每轮结束后追加一行状态栏：轮次、当前上下文 token / 窗口、累计输入（含缓存）/输出 token、费用与已用时间 |

## 针对 Windows 的原生适配

FreeHand 原版依赖 Unix 原语（`bash -lc`、`os.killpg`、`fcntl.flock`、`termios` 等）。`freehand4win` 在保持极简思想的前提下，逐一做了原生 Windows 实现：

- **PowerShell / cmd / Git Bash 统一执行器（`shell.py`）**：
  - 自动优先选择 PowerShell 7（`pwsh`），否则回退到 Windows PowerShell 5.1；也可通过 `--shell` 或 `/shell` 切换为 `powershell`、`cmd` 或 `bash`（自动避开 WSL 的 `System32\bash.exe`）。
  - 通过带 UTF-8 BOM 的临时 `.ps1` / `.cmd` 脚本执行命令，避免 32K 命令行长度限制与多行/引号转义问题，并统一退出码语义（原生命令返回真实 `$LASTEXITCODE`，cmdlet 报错返回 `1`）。
  - 统一设置 UTF-8 输出，同时对仍使用本地代码页（如 GBK/CP936）的原生命令自动回退解码。
  - **进程树终止**：超时或 `Ctrl+C` 中断时，通过 `taskkill /F /T /PID` 清理整个进程树，不留孤儿后台子进程。
- **UTF-8 BOM 容错**：Windows PowerShell 5.1 的 `Set-Content -Encoding UTF8` 默认写入 BOM，框架读取 `transcript.json` 与配置文件时使用 `utf-8-sig`，防止模型编辑上下文后解析失败。
- **Windows DPAPI 凭据加密（`config.py`）**：`freehand4win login` 保存的 API Key 使用 Windows 原生 `CryptProtectData`（当前 Windows 用户绑定）加密存储于 `%USERPROFILE%\.freehand4win\auth.json`，不以明文落盘。
- **会话文件锁**：使用 `msvcrt.locking` 实现非阻塞会话锁，避免多终端并发损坏同一会话。
- **Windows 系统代理与本地回环兼容**：远程请求自动遵循环境变量与 Windows 系统代理，访问 `localhost` / `127.0.0.1`（如 Ollama）时自动绕过代理。
- **Windows 控制台 ANSI 支持**：启动时自动调用 `SetConsoleMode` 开启 `ENABLE_VIRTUAL_TERMINAL_PROCESSING` 与 UTF-8 输出。

## 安装

需要 Python 3.10+（无任何第三方依赖）：

```powershell
git clone https://github.com/TonyYao100/freehand4win.git
cd freehand4win
pip install -e .
```

安装后会注册 `freehand4win` 和简写命令 `fh4w`。

也可以不安装直接运行：

```powershell
$env:PYTHONPATH = "src"
python -m freehand4win
```

## 快速开始

### 1. 配置模型与 API Key

```powershell
# 交互式登录并保存 API Key（Windows DPAPI 加密），同时设为默认预设
freehand4win login openai       # OpenAI Responses API（默认）
freehand4win login anthropic    # Anthropic Messages API
freehand4win login deepseek     # DeepSeek（OpenAI Chat Completions）
freehand4win login kimi         # Moonshot / Kimi
freehand4win login qwen         # 通义千问 DashScope
freehand4win login glm          # 智谱 GLM
freehand4win login gemini       # Google Gemini
freehand4win login openrouter   # OpenRouter
freehand4win login ollama       # 本地 Ollama（无需 Key）
```

或者直接设置对应环境变量（如 `$env:OPENAI_API_KEY`、`$env:ANTHROPIC_API_KEY`、`$env:DEEPSEEK_API_KEY`）。

### 2. 开始使用

```powershell
cd C:\your\project

# 开启交互式会话
freehand4win

# 在浏览器中打开图形工作台（共享同一套会话、配置与 DPAPI 密钥）
freehand4win web

# 继续当前目录的上一次会话
freehand4win -c

# 恢复指定会话（支持前缀匹配）
freehand4win -r 20261217

# 无界面单次执行（过程输出到 stderr，最终回复输出到 stdout）
freehand4win -p "运行测试并修复失败的用例"

# 指定模型、服务商或 Shell
freehand4win --provider deepseek --model deepseek-v4-pro --shell pwsh
freehand4win --provider openai-chat --api-base http://localhost:11434/v1 --api-key-env "" --model qwen3
```

### 3. 浏览器工作台 UI（`freehand4win web`）

执行 `freehand4win web`（支持 `--port 8765`、`--no-browser`）即可启动纯标准库本地服务并在浏览器打开工作台：

- **三栏工作台**：左侧会话列表与 `Ctrl+K` 快捷搜索；中间流式 Markdown 对话、可折叠工具步骤卡片（显示自然语言描述、原始命令、输出与退出码）、支持粘贴/拖入图片、底部实时用量与上下文进度条；右侧三标签工作台。
- **右侧工作台**：
  - **文件**：安全边界内的目录浏览、代码/Markdown（支持渲染切换）/图片只读预览、一键 `@引用` 路径、在 **Windows 资源管理器**中定位文件。
  - **变更（Git）**：显示当前分支、未提交文件状态与彩色 Unified Diff。
  - **记忆（`transcript.json`）**：直接可视化查看与编辑模型下一轮的真实上下文。
- **内置 Windows 终端抽屉（`Ctrl+J`）**：在当前会话工作目录下直接执行 PowerShell / cmd 命令（默认私有，不自动发给模型，可按需一键引用输出到对话框）。
- **设置与 DPAPI 密钥管理**：内置 Dark / Light 主题切换、中英文界面切换，支持在页面直接加密保存 API Key（通过 Windows DPAPI）。

### 4. 常用命令与 REPL 斜杠命令

- 子命令：`freehand4win login` / `logout` / `sessions [--all]` / `config [key] [value]` / `trust [dir]`
- REPL 内置命令：
  - `/model [name]`：查看或切换模型
  - `/provider [preset]`：切换服务商预设
  - `/effort [none|low|medium|high|xhigh]`：调整推理强度
  - `/shell [auto|powershell|pwsh|cmd|bash]`：切换 Windows Shell
  - `/context`：查看当前可编辑 `transcript.json` 的路径、条目数与编辑次数
  - `/status`：查看用量、费用与会话目录
  - `/new` / `/sessions` / `/export [file.md]`：新建、列出或导出 Markdown 会话
  - `!<command>`：直接执行一条 Shell 命令，并将输出注入当前上下文
  - 行尾加 `\` 可继续多行输入；运行中按 `Ctrl+C` 可立即中断流式响应或终止正在执行的命令树

## 安全说明

> **无沙箱警告**：与原版 FreeHand 一致，`freehand4win` 不会在每次执行命令前弹窗确认。模型通过 `shell` 执行的命令拥有你当前 Windows 用户的全部权限。处理不可信代码时请在虚拟机或 Windows Sandbox 中运行。
>
> 项目内的 `AGENTS.md` 与 `SKILL.md`（位于 `.freehand4win/skills/`、`.agents/skills/` 或 `skills/`）仅在你明确信任该目录（交互提示确认或执行 `freehand4win trust`）后才会加载。

## 项目结构

```text
src/freehand4win/
├── prompt.md      # ~160 词极简系统提示词
├── shell.py       # Windows Shell 执行器（PowerShell/pwsh/cmd/Git Bash、进程树终止、编码处理）
├── config.py      # 设置、服务商预设、Windows DPAPI 密钥存储、价格与上下文窗口表
├── providers.py   # 纯标准库实现 OpenAI Responses / Anthropic Messages / OpenAI Chat Completions（支持 SSE 流式与本地图片）
├── agent.py       # 核心 ReAct 循环、transcript.json 热重载与回滚、状态计量表、msvcrt 会话锁
├── session.py     # 会话管理、信任目录、环境上下文块、AGENTS.md/SKILL.md 发现与 Markdown 导出
├── server.py      # `freehand4win web` 本地 HTTP + SSE 后端（工作台文件/Git/终端/记忆编辑 API）
├── web/           # 零构建原生前端（index.html / app.css / md.js / app.js / favicon.svg）
└── cli.py         # CLI 入口与 Windows 终端交互 REPL
tests/
├── test_shell.py
├── test_config.py
└── test_agent_and_providers.py
```

## 运行测试

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

## 致谢与许可证

灵感与核心设计源自 [microsoft/FreeHand](https://github.com/microsoft/FreeHand)（MIT License）。本项目采用 [MIT License](LICENSE)。
