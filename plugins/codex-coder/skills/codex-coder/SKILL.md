---
name: codex-coder
description: >-
  Delegate long-horizon, multi-file, or complex coding tasks to OpenAI Codex CLI
  (default: gpt-6.2-sol) via the bundled Python wrapper, followed by mandatory
  Antigravity diff review and independent verification. Use when implementing
  non-trivial features, multi-file refactors, complex bug fixes, test suites,
  edit-test-fix loops, or when the user says "交给codex", "用codex写",
  "codex编程", "delegate to codex", or "codex-coder".
---

# Codex-Coder Workflow

Antigravity handles ideation, codebase research, planning, and mandatory final review.
Codex CLI handles heavy/long-horizon implementation via the bundled script
[`codex_coder.py`](./scripts/codex_coder.py).

## Script Location

Resolve the script path once (global plugin install first, then workspace fallback):

- **Windows (PowerShell)**:
  1. `$env:USERPROFILE\.gemini\config\plugins\codex-coder\skills\codex-coder\scripts\codex_coder.py`
  2. `.agents\plugins\codex-coder\skills\codex-coder\scripts\codex_coder.py`
  3. `.agents\skills\codex-coder\scripts\codex_coder.py`
- **macOS / Linux**:
  1. `~/.gemini/config/plugins/codex-coder/skills/codex-coder/scripts/codex_coder.py`
  2. `.agents/plugins/codex-coder/skills/codex-coder/scripts/codex_coder.py`
  3. `.agents/skills/codex-coder/scripts/codex_coder.py`

Invoke with Python:

```bash
python "<script_path>" <subcommand> [args...]
```

## Model & Reasoning Effort Tiers

Defaults can be overridden via environment variables `CODEX_CODER_MODEL` (default `gpt-6.2-sol`) and `CODEX_CODER_EFFORT` (default `high`), or per-call with `--model` and `--effort`:

- `medium`: Straightforward multi-file wiring, CRUD endpoints, or unit test generation.
- `high` (**default**): Complex feature implementation, multi-module refactoring, non-trivial bug fixes.
- `xhigh`: Hardest architectural overhauls, subtle concurrency/state-machine bugs, or tricky algorithms.

## Standard 5-Step SOP

### 1. Plan & Anchor (Antigravity)
- Explore the relevant files read-only and align on the implementation plan with the user for non-trivial changes.
- Identify exact entry points, existing conventions/helpers to reuse, and files that must NOT be modified.

### 2. Write a Structured Task Spec (outside the target repo)
Write the spec to a temporary file in the conversation scratch directory or system temp dir, **never** inside the target repository:

```markdown
# Task Spec

## Goal
<Clear objective and definition of done>

## Context & Anchors
- Entry points: <exact file paths & symbols>
- Conventions: <existing helpers, patterns, error handling style to follow>

## Implementation Plan
1. <Concrete step / contract>
2. <Concrete step / contract>

## Out of Scope / Do Not Touch
- <Files, modules, or behaviors Codex must leave untouched>

## Verification Commands
- `<test / typecheck / build command Codex must run before finishing>`

## Handoff Format
Report: (1) files changed and why, (2) exact commands run and pass/fail results, (3) any assumptions or unverified gaps.
```

### 3. Run Codex
Launch `run` via `run_command` (`WaitMsBeforeAsync: 5000`, `NotificationTimeoutSeconds: 300`).
Note: `doctor`, `run`, and `resume` require network access (to reach OpenAI/your custom provider) and read/write access to `~/.codex`; when `run_command` is sandboxed, pass `BypassSandbox: true` (or run unsandboxed) so Codex CLI is not blocked.
Default mode is in-place `--sandbox workspace-write` with pre-run Git baseline tracking. Add `--worktree` only for high-risk broad refactors or parallel isolated tasks.

```bash
python "<script_path>" run --cwd "<repo_path>" --spec-file "<spec_path>" --effort high
```

- **Do NOT poll in a loop.** Rely on Antigravity's native background completion wakeup.
- Only if a `NotificationTimeoutSeconds` notice fires while the command is still running, run `status <run_id>` once to check live progress. If genuinely hung, call `abort <run_id>`.

### 4. Mandatory Review & Independent Verification (Antigravity)
Never trust Codex's final message alone:

1. Run baseline-isolated diff summary first (saves context tokens):
   ```bash
   python "<script_path>" diff <run_id>
   ```
2. Selectively inspect key changed files with `--patch --files`:
   ```bash
   python "<script_path>" diff <run_id> --patch --files path/a.py,path/b.py
   ```
   (Or read specific ranges directly with `read_file`.)
3. Check against the checklist:
   - Plan completeness: were all requirements implemented without silent shortcuts?
   - Scope discipline: did Codex touch any `Out of Scope` file or add unrelated churn?
   - Correctness & quality: edge cases, error handling, resource cleanup, no duplicated logic.
4. **Independently run** the build/test/lint commands yourself via `run_command` (do not rely solely on Codex claiming tests passed).

### 5. Approve or Resume Loop (Max 3 Rounds)
- **If defects remain**: write a concise fix spec listing `[P0/P1/P2] file:line — issue — expected fix` and resume the same Codex thread (preserves full context):
  ```bash
  python "<script_path>" resume <run_id> --spec-file "<review_spec_path>"
  ```
  Then repeat Step 4. Stop and escalate to the user if unresolved after **3 review rounds**.
- **If approved**: summarize the verified changes, review fixes, and test results cleanly for the user.

## Command Reference

| Command | Purpose |
| :--- | :--- |
| `doctor` | Verify Node/Codex CLI, model cache, and auth/provider readiness |
| `run --cwd <dir> --spec-file <md> [--effort medium\|high\|xhigh] [--worktree]` | Start a new Codex coding session with Git baseline tracking |
| `resume <run_id> --spec-file <md> [--effort ...]` | Continue the same `thread_id` with Review feedback |
| `status [<run_id>] [--all]` | Inspect live progress or list recent runs |
| `diff <run_id> [--patch] [--files a,b] [--max-chars 24000]` | Baseline-isolated change list, `--stat`, and selective patches |
| `abort <run_id>` | Terminate a running/stuck Codex process tree |
