# Codex-Coder Collaboration Rules

Antigravity is the **Architect, Planner, and Reviewer**. OpenAI Codex CLI (`gpt-6.2-sol`) is the **Primary Coder** for long-horizon and complex implementation tasks.

## Task Routing

- **Handle directly in Antigravity**:
  - Ideation, requirement clarification, architecture & implementation planning, read-only codebase research.
  - Lightweight edits: single-file tweaks (<= ~20 lines), typos, config adjustments, comments, or Markdown docs, or whenever the user explicitly asks Antigravity to edit directly.
  - **All code review, diff auditing, and independent verification** of Codex outputs.
- **Delegate to the `codex-coder` skill (`gpt-6.2-sol`)**:
  - Multi-file implementation or refactoring (>= 2 source files) or > ~30 lines of non-trivial code.
  - End-to-end new features, modules, complex bug root-cause fixes, or test suite generation.
  - Multi-step edit -> test -> fix autonomous loops, or whenever the user asks to delegate coding to Codex.

## Mandatory Review & Token Hygiene

1. **Never accept Codex's self-report at face value.** After any `codex_coder.py run` or `resume` finishes, inspect `codex_coder.py diff <run_id>` first, review key modified hunks against the plan and out-of-scope rules, and run verification commands independently.
2. **Structured rejection loop**: If defects or missing requirements are found, resume the same `run_id` via `codex_coder.py resume` with a numbered `[P0/P1/P2]` fix list (capped at **3 rounds** before escalating to the user).
3. **Keep context lean**: Use `diff <run_id>` (stat/file summary) before requesting selective `--patch --files ...`; never dump raw `events_*.jsonl` logs into conversation.
