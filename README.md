# antigravity-codex-coder

[English](README.md) | [简体中文](README_CN.md)

An Antigravity plugin and self-contained skill wrapper that lets **Google Antigravity** act as the **Architect, Planner, and Reviewer** while delegating long-horizon, multi-file, or complex coding tasks to **OpenAI Codex CLI** (default `gpt-6.2-sol`).

```mermaid
flowchart TD
    U["User Request"] --> P["1. Antigravity: Explore & Plan\n(Read-only research, design, Task Spec)"]
    P --> C["2. Codex CLI: codex_coder.py run\n(Autonomous edit -> test -> fix loop)"]
    C --> R["3. Antigravity: Mandatory Review\n(Baseline diff + selective hunks + independent tests)"]
    R -->|Defects found| F["4. codex_coder.py resume\n(Same thread_id + [P0/P1/P2] fixes, max 3 rounds)"]
    F --> R
    R -->|Approved| D["5. Final Report to User"]
```

## Why This Exists

- **Substantial Antigravity Token Savings**: Multi-round edit → test → traceback → fix context snowballs stay inside Codex CLI's isolated session rather than bloating Antigravity's conversation history.
- **No MCP 180s Hard Timeout**: Runs via `codex exec` + native Antigravity background wakeup instead of an MCP bridge, so 10–30 minute refactors never get cut off or waste polling tokens.
- **Windows-Native & Zero `cmd.exe` Pitfalls**: Directly resolves `node.exe` + `@openai/codex/bin/codex.js` on Windows and pipes specs over UTF-8 `stdin`, avoiding `ENOENT`, 8191-char argv limits, and quoting corruption.
- **Clean `resume` & Baseline Diff Isolation**: Captures pre-run Git status/HEAD before Codex starts so `diff <run_id>` separates new changes from pre-existing dirty files; `resume` reuses the exact `thread_id` with `-c sandbox_mode=...` and subprocess `cwd` (compatible with `codex-cli >= 0.154`).
- **Custom Provider Ready**: `doctor` recognizes custom `model_providers` (`requires_openai_auth = false`) in `~/.codex/config.toml` as well as standard `codex login status`.

## Requirements

- **Google Antigravity** (2.0 app, IDE, or `agy` CLI)
- **OpenAI Codex CLI** (`npm install -g @openai/codex`, verified on `codex-cli 0.171.0`) with an active login or configured provider in `~/.codex/config.toml`
- **Python 3.9+** (standard library only, zero pip packages)
- **Node.js 18+** (for Codex CLI)

## Installation

Clone this repository:

```bash
git clone https://github.com/Phoenixlinnn/antigravity-codex-coder.git
cd antigravity-codex-coder
```

### Option A: `agy` CLI

```bash
agy plugin install ./plugins/codex-coder
```

### Option B: Global Antigravity 2.0 App / IDE

- **Windows (PowerShell)**:
  ```powershell
  New-Item -ItemType Directory -Force "$env:USERPROFILE\.gemini\config\plugins" | Out-Null
  Copy-Item -Recurse -Force ".\plugins\codex-coder" "$env:USERPROFILE\.gemini\config\plugins\codex-coder"
  ```
- **macOS / Linux**:
  ```bash
  mkdir -p ~/.gemini/config/plugins
  cp -r ./plugins/codex-coder ~/.gemini/config/plugins/codex-coder
  ```

### Option C: Single Workspace Only

Copy `plugins/codex-coder` to `<your-repo>/.agents/plugins/codex-coder`.

Restart Antigravity (or start a new conversation), then run a quick check:

```bash
python ~/.gemini/config/plugins/codex-coder/skills/codex-coder/scripts/codex_coder.py doctor
```

## Configuration (Environment Variables)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `CODEX_CODER_MODEL` | `gpt-6.2-sol` | Default Codex model slug |
| `CODEX_CODER_EFFORT` | `high` | Default reasoning effort (`low`, `medium`, `high`, `xhigh`, `max`, `ultra`) |
| `CODEX_BIN` | auto-detected | Override path to `codex`, `codex.cmd`, or `codex.js` |
| `CODEX_HOME` | `~/.codex` | Codex home directory (`runs/` state stored under `$CODEX_HOME/antigravity-codex-coder/runs/`) |

## CLI Reference

| Command | Description |
| :--- | :--- |
| `doctor` | Check Python, Node/Codex launcher, model cache, and auth/provider status |
| `run --cwd <dir> --spec-file <md> [--effort high] [--worktree]` | Start a new Codex coding run with Git baseline capture |
| `resume <run_id> --spec-file <md> [--effort ...]` | Resume the same `thread_id` with structured review feedback |
| `status [<run_id>] [--all]` | Show live progress of a run or list recent runs |
| `diff <run_id> [--patch] [--files a,b] [--max-chars 24000]` | Show baseline-isolated changes, `--stat`, and selective patches |
| `abort <run_id>` | Terminate an active Codex process tree cleanly |

## Repository Layout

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

## License

MIT — see [LICENSE](LICENSE).
