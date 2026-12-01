# antigravity-codex-coder

[English](README.md) | [简体中文](README_CN.md)

一个为 **Google Antigravity** 打造的本地插件与自包含 Skill：由 **Antigravity 担任架构师、规划者与代码审查者（Architect / Planner / Reviewer）**，遇到长程、多文件或复杂编码任务时，通过内置封装脚本直接委派 **OpenAI Codex CLI**（默认 `gpt-6.2-sol`）作为主力编码执行者，并在完成后强制走 Diff Review 与独立测试验收闭环。

```mermaid
flowchart TD
    U["用户提出需求"] --> P["1. Antigravity 探索与规划\n(只读调研、方案对齐、生成 Task Spec)"]
    P --> C["2. Codex CLI: codex_coder.py run\n(长程自治编码 -> 跑测试 -> 自修报错)"]
    C --> R["3. Antigravity 强制 Review\n(基线隔离 Diff + 按需看 Hunk + 独立复验)"]
    R -->|发现问题| F["4. codex_coder.py resume\n(复用原 thread_id + [P0/P1/P2] 打回清单，最多 3 轮)"]
    F --> R
    R -->|验收通过| D["5. 向用户交付改动与验证结果"]
```

## 核心特性

- **显著节省 Antigravity Token**：长程编码里最耗 Token 的「修改 → 跑测 → 报错栈 → 翻文件 → 再改」多轮雪球完全留在 Codex CLI 的独立会话中消化，Antigravity 只负责高信息密度规划与精简 Diff 审阅。
- **绕开 MCP 180 秒硬超时**：直接驱动 `codex exec` 并配合 Antigravity 原生后台任务自动唤醒机制，长任务不会被截断，也不浪费轮询 Token。
- **Windows 原生直连，无 `cmd.exe` 坑**：在 Windows 下直接解析 `node.exe` + `@openai/codex/bin/codex.js` 启动，Spec 通过 UTF-8 `stdin` 传递，彻底避免 `ENOENT`、8191 字符命令行截断与引号转义问题。
- **基线 Diff 隔离 & 精准 `resume`**：启动前记录 Git `HEAD` 与既有未提交文件，区分「本次 Codex 新增/修改」与「原本已脏文件」；打回修复时复用同一 `thread_id`，并通过子进程 `cwd` 与 `-c sandbox_mode=...` 传参（兼容 `codex-cli >= 0.154`）。
- **兼容自定义 Provider**：`doctor` 命令同时支持标准 `codex login status` 与 `~/.codex/config.toml` 中的自定义 `model_providers`（`requires_openai_auth = false`）。

## 环境要求

- **Google Antigravity**（2.0 App / IDE / `agy` CLI）
- **OpenAI Codex CLI**（`npm install -g @openai/codex`，已在 `codex-cli 0.171.0` 验证），已完成登录或在 `~/.codex/config.toml` 配好 Provider
- **Python 3.9+**（纯标准库，无需安装第三方依赖）
- **Node.js 18+**

## 安装方式

```bash
git clone https://github.com/Phoenixlinnn/antigravity-codex-coder.git
cd antigravity-codex-coder
```

### 方式 A：`agy` CLI

```bash
agy plugin install ./plugins/codex-coder
```

### 方式 B：Antigravity 2.0 App / IDE 全局安装

- **Windows (PowerShell)**：
  ```powershell
  New-Item -ItemType Directory -Force "$env:USERPROFILE\.gemini\config\plugins" | Out-Null
  Copy-Item -Recurse -Force ".\plugins\codex-coder" "$env:USERPROFILE\.gemini\config\plugins\codex-coder"
  ```
- **macOS / Linux**：
  ```bash
  mkdir -p ~/.gemini/config/plugins
  cp -r ./plugins/codex-coder ~/.gemini/config/plugins/codex-coder
  ```

### 方式 C：单项目安装

将 `plugins/codex-coder` 复制到 `<你的项目>/.agents/plugins/codex-coder`。

重启 Antigravity 或新建对话后即可生效，可先运行环境体检：

```bash
python ~/.gemini/config/plugins/codex-coder/skills/codex-coder/scripts/codex_coder.py doctor
```

## 环境变量配置

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CODEX_CODER_MODEL` | `gpt-6.2-sol` | 默认使用的 Codex 模型 |
| `CODEX_CODER_EFFORT` | `high` | 默认推理力度（`low` / `medium` / `high` / `xhigh` / `max` / `ultra`） |
| `CODEX_BIN` | 自动探测 | 手动指定 `codex`、`codex.cmd` 或 `codex.js` 路径 |
| `CODEX_HOME` | `~/.codex` | Codex 主目录（运行记录存于 `$CODEX_HOME/antigravity-codex-coder/runs/`） |

## 命令速查

| 命令 | 用途 |
| :--- | :--- |
| `doctor` | 检查 Python、Codex 启动路径、模型缓存与鉴权/Provider 状态 |
| `run --cwd <dir> --spec-file <md> [--effort high] [--worktree]` | 发起新的 Codex 编码任务并记录 Git 基线 |
| `resume <run_id> --spec-file <md> [--effort ...]` | 复用同一 `thread_id` 发送 Review 打回意见 |
| `status [<run_id>] [--all]` | 查看运行中任务的实时进度或列出历史记录 |
| `diff <run_id> [--patch] [--files a,b] [--max-chars 24000]` | 查看基线隔离的变更清单、`--stat` 与按需 Patch |
| `abort <run_id>` | 干净终止运行中或卡住的 Codex 进程树 |

## 目录结构

```text
antigravity-codex-coder/
├── README.md
├── README_CN.md
├── LICENSE
├── .gitignore
└── plugins/
    └── codex-coder/
        ├── plugin.json
        ├── rules/
        │   └── AGENTS.md
        └── skills/
            └── codex-coder/
                ├── SKILL.md
                └── scripts/
                    └── codex_coder.py
```

## 开源协议

MIT — 详见 [LICENSE](LICENSE)。
