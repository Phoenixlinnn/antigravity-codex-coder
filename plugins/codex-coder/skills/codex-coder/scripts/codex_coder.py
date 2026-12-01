#!/usr/bin/env python3
"""codex_coder.py — Windows-safe wrapper around OpenAI Codex CLI (`codex exec`).

Provides:
  doctor   Check Node, codex.js, model availability, and provider/auth readiness.
  run      Launch a new Codex coding run with Git baseline tracking & progress.
  resume   Continue an existing run's thread_id with review feedback.
  status   Show live progress of a run or list recent runs.
  diff     Show baseline-isolated file changes, diff stat, and selective patches.
  abort    Terminate an active run's process tree cleanly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


EFFORT_CHOICES = ["low", "medium", "high", "xhigh", "max", "ultra"]
SANDBOX_CHOICES = ["read-only", "workspace-write", "danger-full-access"]
DEFAULT_MODEL = os.environ.get("CODEX_CODER_MODEL", "gpt-6.2-sol").strip() or "gpt-6.2-sol"
_ENV_EFFORT = os.environ.get("CODEX_CODER_EFFORT", "high").strip().lower()
DEFAULT_EFFORT = _ENV_EFFORT if _ENV_EFFORT in EFFORT_CHOICES else "high"
DEFAULT_SANDBOX = "workspace-write"
LOCKFILE_NAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lock",
    "bun.lockb",
    "Cargo.lock",
    "uv.lock",
    "poetry.lock",
    "Gemfile.lock",
    "composer.lock",
}


def _configure_stdio() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME")
    return Path(env_home).expanduser() if env_home else (Path.home() / ".codex")


def get_runs_dir() -> Path:
    return get_codex_home() / "antigravity-codex-coder" / "runs"


def run_dir_for(run_id: str) -> Path:
    return get_runs_dir() / run_id


def read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def toml_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)


def resolve_codex_command() -> Tuple[List[str], Dict[str, Any]]:
    """Resolve the direct command prefix to invoke Codex without cmd.exe shims on Windows."""
    info: Dict[str, Any] = {"platform": sys.platform, "mode": "direct"}
    env_bin = os.environ.get("CODEX_BIN", "").strip()
    node_exe = shutil.which("node")

    def _from_npm_shim(shim_path: Path) -> Optional[List[str]]:
        codex_js = shim_path.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        if codex_js.is_file():
            sibling_node = shim_path.parent / ("node.exe" if os.name == "nt" else "node")
            resolved_node = str(sibling_node) if sibling_node.is_file() else (node_exe or "node")
            info.update({"mode": "node_js", "node": resolved_node, "codex_js": str(codex_js), "shim": str(shim_path)})
            return [resolved_node, str(codex_js)]
        return None

    if env_bin:
        p = Path(env_bin)
        suffix = p.suffix.lower()
        if suffix in {".js", ".mjs"}:
            resolved_node = node_exe or "node"
            info.update({"mode": "node_js", "node": resolved_node, "codex_js": str(p)})
            return [resolved_node, str(p)], info
        if os.name == "nt" and suffix in {".cmd", ".bat"}:
            direct = _from_npm_shim(p)
            if direct:
                return direct, info
            info.update({"mode": "cmd_shim", "shim": str(p)})
            return ["cmd.exe", "/c", str(p)], info
        info.update({"mode": "env_bin", "bin": env_bin})
        return [env_bin], info

    if os.name == "nt":
        candidates: List[Path] = []
        for name in ("codex.cmd", "codex"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "npm" / "codex.cmd")
        for cand in candidates:
            if not cand.exists():
                continue
            if cand.suffix.lower() in {".cmd", ".bat"}:
                direct = _from_npm_shim(cand)
                if direct:
                    return direct, info
                info.update({"mode": "cmd_shim", "shim": str(cand)})
                return ["cmd.exe", "/c", str(cand)], info
            if cand.suffix.lower() == ".exe":
                info.update({"mode": "native_exe", "bin": str(cand)})
                return [str(cand)], info

    found_unix = shutil.which("codex")
    if found_unix:
        info.update({"mode": "path_bin", "bin": found_unix})
        return [found_unix], info

    for fallback in (Path.home() / ".local" / "bin" / "codex", Path("/usr/local/bin/codex"), Path("/opt/homebrew/bin/codex")):
        if fallback.is_file():
            info.update({"mode": "fallback_bin", "bin": str(fallback)})
            return [str(fallback)], info

    info.update({"mode": "missing", "bin": "codex"})
    return ["codex"], info


def run_git(cwd: Path, args: List[str], binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=not binary,
        encoding=None if binary else "utf-8",
        errors=None if binary else "replace",
    )


def parse_git_status_z(raw: bytes) -> Dict[str, str]:
    """Parse `git status --porcelain=v1 -uall -z` into {relative_path: XY_status}."""
    result: Dict[str, str] = {}
    parts = raw.split(b"\x00")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if not entry or len(entry) < 4:
            continue
        code = entry[:2].decode("ascii", errors="replace")
        path_str = entry[3:].decode("utf-8", errors="replace").replace("\\", "/")
        result[path_str] = code
        # Renames/copies emit an extra NUL-terminated original path entry.
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            i += 1
    return result


def _file_sha256(path: Path) -> Optional[str]:
    try:
        if not path.is_file():
            return None
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def list_git_worktrees(cwd: Path) -> List[str]:
    res = run_git(cwd, ["worktree", "list", "--porcelain"])
    if res.returncode != 0:
        return []
    paths: List[str] = []
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            wt = line[len("worktree "):].strip()
            if wt:
                paths.append(str(Path(wt).resolve()))
    return paths


def capture_git_baseline(cwd: Path) -> Dict[str, Any]:
    top = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        return {"git_is_repo": False, "git_root": None, "git_base_head": None, "pre_status": {}, "pre_hashes": {}}
    git_root = str(Path(top.stdout.strip()).resolve())
    head_res = run_git(cwd, ["rev-parse", "HEAD"])
    head = head_res.stdout.strip() if head_res.returncode == 0 else None
    status_res = run_git(Path(git_root), ["status", "--porcelain=v1", "-uall", "-z"], binary=True)
    pre_status = parse_git_status_z(status_res.stdout) if status_res.returncode == 0 else {}
    pre_hashes: Dict[str, str] = {}
    root_path = Path(git_root)
    for rel_path in pre_status:
        digest = _file_sha256(root_path / rel_path)
        if digest is not None:
            pre_hashes[rel_path] = digest
    return {
        "git_is_repo": True,
        "git_root": git_root,
        "git_base_head": head,
        "pre_status": pre_status,
        "pre_hashes": pre_hashes,
    }


def read_spec_text(spec_file: Optional[str]) -> str:
    if spec_file and spec_file != "-":
        p = Path(spec_file).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Spec file not found: {p}")
        return p.read_text(encoding="utf-8")
    if sys.stdin.isatty():
        raise ValueError("Provide --spec-file <path> or pipe the task spec on stdin.")
    return sys.stdin.read()


def summarize_event(event: Dict[str, Any]) -> Optional[str]:
    etype = str(event.get("type", ""))
    if etype == "thread.started":
        return f"thread started ({event.get('thread_id', '')})"
    if etype == "turn.started":
        return "turn started"
    if etype == "turn.completed":
        return "turn completed"
    if etype == "turn.failed":
        err = (event.get("error") or {}).get("message") or "turn failed"
        return f"turn failed: {err}"
    if etype == "item.completed":
        item = event.get("item") or {}
        itype = str(item.get("type", ""))
        if itype == "command_execution":
            cmd = str(item.get("command", "")).strip().replace("\n", " ")
            code = item.get("exit_code")
            return f"cmd (exit={code}): {cmd[:100]}"
        if itype == "file_change":
            changes = item.get("changes") or []
            paths = [str(c.get("path", "")) for c in changes if isinstance(c, dict)]
            return f"file_change: {', '.join(paths[:5])}" if paths else "file_change"
        if itype == "agent_message":
            return "agent_message emitted"
        if itype:
            return f"item: {itype}"
    return etype or None


def execute_codex_turn(
    *,
    cmd_args: List[str],
    cwd: Path,
    prompt_text: str,
    events_path: Path,
    stderr_path: Path,
    last_msg_path: Path,
    progress_path: Path,
    meta_path: Path,
    meta: Dict[str, Any],
    round_num: int,
    timeout_sec: int,
) -> Tuple[int, Optional[str], str, bool, Optional[str]]:
    """Run one `codex exec` or `codex exec resume` turn, streaming JSONL events."""
    events_path.parent.mkdir(parents=True, exist_ok=True)
    popen_kwargs: Dict[str, Any] = {
        "cwd": str(cwd),
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        # Isolate Codex into its own session/process group so terminate_process_tree()
        # never signals codex_coder.py or its parent shell on POSIX.
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd_args, **popen_kwargs)
    meta["pid"] = proc.pid
    meta["status"] = "running"
    meta["updated_at"] = utc_now_iso()
    atomic_write_json(meta_path, meta)

    recent_activities: List[str] = []
    progress_state: Dict[str, Any] = {
        "run_id": meta["run_id"],
        "round": round_num,
        "pid": proc.pid,
        "status": "running",
        "started_at": utc_now_iso(),
        "last_event_at": utc_now_iso(),
        "event_count": 0,
        "last_activity": "launching codex",
        "recent_activities": recent_activities,
    }
    atomic_write_json(progress_path, progress_state)

    stderr_chunks: List[bytes] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        with stderr_path.open("wb") as fh:
            for chunk in iter(lambda: proc.stderr.read(4096), b""):
                stderr_chunks.append(chunk)
                fh.write(chunk)

    def _feed_stdin() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(prompt_text.encode("utf-8"))
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    timed_out = threading.Event()

    def _watchdog() -> None:
        if timeout_sec > 0 and proc.poll() is None:
            timed_out.set()
            terminate_process_tree(proc.pid)

    timer = threading.Timer(timeout_sec, _watchdog) if timeout_sec > 0 else None
    if timer:
        timer.daemon = True
        timer.start()

    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_in = threading.Thread(target=_feed_stdin, daemon=True)
    t_err.start()
    t_in.start()

    captured_thread_id: Optional[str] = meta.get("thread_id")
    last_message_from_events = ""
    turn_error: Optional[str] = None
    turn_completed = False
    turn_failed = False
    last_progress_flush = time.monotonic()

    assert proc.stdout is not None
    with events_path.open("wb") as ev_fh:
        for raw_line in iter(proc.stdout.readline, b""):
            ev_fh.write(raw_line)
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            progress_state["event_count"] += 1
            progress_state["last_event_at"] = utc_now_iso()
            etype = str(event.get("type", ""))
            if etype == "thread.started":
                tid = event.get("thread_id")
                if tid:
                    captured_thread_id = str(tid)
                    if not meta.get("thread_id"):
                        meta["thread_id"] = captured_thread_id
                        atomic_write_json(meta_path, meta)
            elif etype == "item.completed":
                item = event.get("item") or {}
                if item.get("type") == "agent_message":
                    last_message_from_events = str(item.get("text", ""))
            elif etype == "turn.completed":
                turn_completed = True
            elif etype == "turn.failed":
                turn_failed = True
                turn_error = (event.get("error") or {}).get("message") or turn_error or "turn failed"
            elif etype == "error" and not turn_failed:
                turn_error = event.get("message") or turn_error

            activity = summarize_event(event)
            if activity:
                progress_state["last_activity"] = activity
                if not recent_activities or recent_activities[-1] != activity:
                    recent_activities.append(activity)
                    if len(recent_activities) > 12:
                        del recent_activities[:-12]

            now = time.monotonic()
            if now - last_progress_flush >= 1.5 or etype in ("thread.started", "turn.completed", "turn.failed"):
                atomic_write_json(progress_path, progress_state)
                last_progress_flush = now

    if timer:
        timer.cancel()
    exit_code = proc.wait()
    t_err.join(timeout=5)
    t_in.join(timeout=2)

    final_message = ""
    if last_msg_path.is_file():
        final_message = last_msg_path.read_text(encoding="utf-8", errors="replace").strip()
    if not final_message:
        final_message = last_message_from_events.strip()
        if final_message:
            last_msg_path.write_text(final_message + "\n", encoding="utf-8")

    if timed_out.is_set():
        final_status = "timed_out"
        turn_error = turn_error or f"Codex timed out after {timeout_sec}s"
    elif turn_failed:
        final_status = "failed"
    elif exit_code == 0 and (turn_completed or final_message):
        final_status = "completed"
        turn_error = None
    elif exit_code == 0:
        final_status = "completed"
    else:
        final_status = "failed"
        if not turn_error:
            stderr_tail = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()[-1200:]
            turn_error = stderr_tail or f"codex exited with code {exit_code}"

    progress_state["status"] = final_status
    progress_state["exit_code"] = exit_code
    progress_state["finished_at"] = utc_now_iso()
    if turn_error:
        progress_state["error"] = turn_error
    atomic_write_json(progress_path, progress_state)

    return exit_code, captured_thread_id, final_message, timed_out.is_set(), turn_error


def terminate_process_tree(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


def _repo_root_for_diff(meta: Dict[str, Any]) -> Path:
    wt = meta.get("worktree_path")
    if wt and Path(wt).is_dir():
        return Path(wt)
    return Path(meta.get("git_root") or meta["cwd"])


def compute_baseline_diff(meta: Dict[str, Any]) -> Dict[str, Any]:
    if not meta.get("git_is_repo"):
        return {"git_is_repo": False}
    repo_root = _repo_root_for_diff(meta)
    cur_res = run_git(repo_root, ["status", "--porcelain=v1", "-uall", "-z"], binary=True)
    cur_status = parse_git_status_z(cur_res.stdout) if cur_res.returncode == 0 else {}
    pre_status: Dict[str, str] = meta.get("pre_status") or {}
    pre_hashes: Dict[str, str] = meta.get("pre_hashes") or {}

    new_or_changed: List[Dict[str, str]] = []
    pre_existing: List[Dict[str, str]] = []

    for path_str, xy in sorted(cur_status.items()):
        entry: Dict[str, Any] = {"path": path_str, "status": xy}
        if path_str not in pre_status:
            new_or_changed.append(entry)
        else:
            entry["pre_status"] = pre_status[path_str]
            cur_digest = _file_sha256(repo_root / path_str)
            pre_digest = pre_hashes.get(path_str)
            if pre_status[path_str] != xy or (pre_digest is not None and cur_digest != pre_digest):
                entry["modified_on_dirty"] = True
                new_or_changed.append(entry)
            else:
                pre_existing.append(entry)

    stat_res = run_git(repo_root, ["diff", "--stat"])
    cached_stat_res = run_git(repo_root, ["diff", "--cached", "--stat"])
    return {
        "git_is_repo": True,
        "git_root": str(repo_root),
        "git_base_head": meta.get("git_base_head"),
        "new_or_changed": new_or_changed,
        "pre_existing_dirty": pre_existing,
        "diff_stat": stat_res.stdout.strip(),
        "cached_diff_stat": cached_stat_res.stdout.strip(),
    }


def _truncate(text: str, limit: int) -> Tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip() + "\n... [truncated]", True


def print_turn_summary(
    *,
    meta: Dict[str, Any],
    round_num: int,
    elapsed_sec: float,
    final_message: str,
    error: Optional[str],
    last_msg_path: Path,
    diff_info: Dict[str, Any],
    json_out: bool,
) -> None:
    if json_out:
        payload = {
            "run_id": meta["run_id"],
            "round": round_num,
            "thread_id": meta.get("thread_id"),
            "status": meta["status"],
            "exit_code": meta["exit_code"],
            "model": meta["model"],
            "effort": meta["effort"],
            "elapsed_sec": round(elapsed_sec, 1),
            "last_message_path": str(last_msg_path),
            "last_message": final_message,
            "error": error,
            "diff": diff_info,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print(f"=== codex-coder {meta['status']} ===")
    print(f"run_id:    {meta['run_id']} (round {round_num})")
    print(f"thread_id: {meta.get('thread_id') or '(none)'}")
    print(f"model:     {meta['model']} (effort={meta['effort']}, sandbox={meta['sandbox']})")
    print(f"elapsed:   {elapsed_sec:.1f}s | exit_code={meta['exit_code']}")

    if diff_info.get("git_is_repo"):
        changed = diff_info.get("new_or_changed") or []
        pre = diff_info.get("pre_existing_dirty") or []
        print(f"changes:   {len(changed)} new/modified since baseline ({len(pre)} pre-existing dirty)")
        for item in changed[:20]:
            print(f"  - [{item['status']}] {item['path']}")
        if len(changed) > 20:
            print(f"  ... (+{len(changed) - 20} more; run `diff {meta['run_id']}`)")

    if error:
        err_preview, _ = _truncate(error, 1200)
        print(f"\n[error]\n{err_preview}")

    if final_message:
        msg_preview, truncated = _truncate(final_message, 2500)
        print(f"\n[codex handoff]\n{msg_preview}")
        if truncated:
            print(f"(full handoff saved to: {last_msg_path})")

    print("\n[next]")
    print(f"  diff:   python \"{Path(__file__).resolve()}\" diff {meta['run_id']}")
    if meta.get("thread_id"):
        print(f"  resume: python \"{Path(__file__).resolve()}\" resume {meta['run_id']} --spec-file <review_md>")


def _parse_custom_provider_from_toml(raw_cfg: str) -> Tuple[bool, str]:
    """Inspect ~/.codex/config.toml for a custom provider that bypasses OpenAI OAuth."""
    if tomllib is not None:
        try:
            cfg = tomllib.loads(raw_cfg)
        except Exception as exc:
            return False, f"config.toml parse error: {exc}"
        provider_key = cfg.get("model_provider")
        providers = cfg.get("model_providers") or {}
        if provider_key and isinstance(providers, dict) and provider_key in providers:
            prov = providers[provider_key]
            requires_oauth = prov.get("requires_openai_auth", True)
            has_bearer = bool(prov.get("experimental_bearer_token") or prov.get("env_key"))
            if not requires_oauth and has_bearer:
                return True, f"custom provider '{provider_key}' configured (token present, redacted)"
            if not requires_oauth:
                return True, f"custom provider '{provider_key}' (requires_openai_auth=false)"
        return False, "unknown"

    # Python 3.9/3.10 fallback without tomllib: scope to the active [model_providers.<key>] section.
    m_prov = re.search(r'(?m)^\s*model_provider\s*=\s*["\']([^"\']+)["\']', raw_cfg)
    if not m_prov:
        return False, "unknown"
    provider_key = m_prov.group(1)
    sec_re = re.compile(
        rf'(?m)^\s*\[model_providers\.(?:{re.escape(provider_key)}|"{re.escape(provider_key)}"|\'{re.escape(provider_key)}\')\]\s*$'
    )
    m_sec = sec_re.search(raw_cfg)
    if not m_sec:
        return False, "unknown"
    next_sec = re.search(r'(?m)^\s*\[', raw_cfg[m_sec.end():])
    section_body = raw_cfg[m_sec.end():m_sec.end() + next_sec.start()] if next_sec else raw_cfg[m_sec.end():]
    if re.search(r'(?m)^\s*requires_openai_auth\s*=\s*false\b', section_body):
        return True, f"custom provider '{provider_key}' (requires_openai_auth=false)"
    return False, "unknown"


def cmd_doctor(_args: argparse.Namespace) -> int:
    cmd_prefix, cmd_info = resolve_codex_command()
    codex_home = get_codex_home()
    runs_dir = get_runs_dir()

    print("=== codex-coder doctor ===")
    print(f"python:      {sys.version.split()[0]} ({sys.executable})")
    print(f"launcher:    {cmd_info.get('mode')} -> {' '.join(cmd_prefix)}")

    ver_res = subprocess.run(
        [*cmd_prefix, "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ok_ver = ver_res.returncode == 0
    print(f"codex_cli:   {ver_res.stdout.strip() if ok_ver else 'FAILED: ' + ver_res.stderr.strip()}")

    # Check models_cache.json
    cache_path = codex_home / "models_cache.json"
    model_found = False
    efforts_str = ""
    cache_err: Optional[str] = None
    try:
        if cache_path.is_file():
            cache = read_json(cache_path)
            for m in cache.get("models") or []:
                if isinstance(m, dict) and m.get("slug") == DEFAULT_MODEL:
                    model_found = True
                    efforts = [str(x.get("effort")) for x in (m.get("supported_reasoning_levels") or []) if isinstance(x, dict)]
                    efforts_str = ", ".join(efforts)
                    break
    except OSError as exc:
        cache_err = str(exc)
    if cache_err:
        print(f"model_cache: UNREADABLE ({cache_err})")
    else:
        print(f"model_cache: {DEFAULT_MODEL} {'FOUND' if model_found else 'NOT IN CACHE'}" + (f" (efforts: {efforts_str})" if efforts_str else ""))

    # Check auth/provider without exposing any secret values
    config_path = codex_home / "config.toml"
    auth_ok = False
    auth_desc = "unknown"
    try:
        if config_path.is_file():
            raw_cfg = config_path.read_text(encoding="utf-8", errors="replace")
            auth_ok, auth_desc = _parse_custom_provider_from_toml(raw_cfg)
    except OSError as exc:
        auth_desc = f"cannot read config.toml ({exc})"

    if not auth_ok:
        login_res = subprocess.run(
            [*cmd_prefix, "login", "status"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        login_out = (login_res.stdout + login_res.stderr).strip()
        if login_res.returncode == 0 and "logged in" in login_out.lower():
            auth_ok = True
            auth_desc = login_out
        elif auth_desc == "unknown":
            auth_desc = login_out or "not authenticated"

    print(f"auth:        {'OK - ' if auth_ok else 'FAIL - '}{auth_desc}")

    runs_writable = True
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        runs_writable = False
        print(f"runs_dir:    FAIL - {runs_dir} ({exc})")
    if runs_writable:
        print(f"runs_dir:    OK ({runs_dir})")

    ready = ok_ver and auth_ok and runs_writable
    print(f"ready:       {'YES' if ready else 'NO'}")
    return 0 if ready else 1


def cmd_run(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():
        print(f"Working directory does not exist: {cwd}", file=sys.stderr)
        return 2

    spec_text = read_spec_text(args.spec_file)
    if not spec_text.strip():
        print("Task spec is empty.", file=sys.stderr)
        return 2

    cmd_prefix, _ = resolve_codex_command()
    run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    rdir = run_dir_for(run_id)
    rdir.mkdir(parents=True, exist_ok=True)

    round_num = 1
    spec_path = rdir / f"spec_r{round_num}.md"
    events_path = rdir / f"events_r{round_num}.jsonl"
    stderr_path = rdir / f"stderr_r{round_num}.log"
    last_msg_path = rdir / f"last_message_r{round_num}.md"
    progress_path = rdir / "progress.json"
    meta_path = rdir / "meta.json"

    spec_path.write_text(spec_text, encoding="utf-8")
    baseline = capture_git_baseline(cwd)

    meta: Dict[str, Any] = {
        "run_id": run_id,
        "thread_id": None,
        "cwd": str(cwd),
        "model": args.model,
        "effort": args.effort,
        "sandbox": args.sandbox,
        "worktree": bool(args.worktree),
        "status": "starting",
        "round": round_num,
        "pid": None,
        "exit_code": None,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
        "rounds": [],
        **baseline,
    }
    atomic_write_json(meta_path, meta)

    cmd_args = [
        *cmd_prefix,
        "exec",
        "--skip-git-repo-check",
        "--json",
        "-C",
        str(cwd),
        "-s",
        args.sandbox,
        "-m",
        args.model,
        "-c",
        f"model_reasoning_effort={toml_literal(args.effort)}",
        "-o",
        str(last_msg_path),
    ]
    if args.worktree:
        cmd_args.append("--worktree")
    cmd_args.append("-")

    pre_worktrees = set(list_git_worktrees(cwd)) if (args.worktree and baseline.get("git_is_repo")) else set()

    started = time.monotonic()
    exit_code, thread_id, final_message, _timed_out, error = execute_codex_turn(
        cmd_args=cmd_args,
        cwd=cwd,
        prompt_text=spec_text,
        events_path=events_path,
        stderr_path=stderr_path,
        last_msg_path=last_msg_path,
        progress_path=progress_path,
        meta_path=meta_path,
        meta=meta,
        round_num=round_num,
        timeout_sec=args.timeout,
    )
    elapsed = time.monotonic() - started

    if args.worktree and baseline.get("git_is_repo"):
        post_worktrees = [w for w in list_git_worktrees(cwd) if w not in pre_worktrees]
        if post_worktrees:
            meta["worktree_path"] = post_worktrees[-1]

    meta["thread_id"] = thread_id or meta.get("thread_id")
    meta["exit_code"] = exit_code
    meta["status"] = read_json(progress_path).get("status") or ("completed" if exit_code == 0 else "failed")
    meta["updated_at"] = utc_now_iso()
    meta["rounds"].append({
        "round": round_num,
        "effort": args.effort,
        "exit_code": exit_code,
        "status": meta["status"],
        "elapsed_sec": round(elapsed, 1),
        "finished_at": utc_now_iso(),
    })
    atomic_write_json(meta_path, meta)

    diff_info = compute_baseline_diff(meta)
    print_turn_summary(
        meta=meta,
        round_num=round_num,
        elapsed_sec=elapsed,
        final_message=final_message,
        error=error,
        last_msg_path=last_msg_path,
        diff_info=diff_info,
        json_out=args.json_out,
    )
    return 0 if meta["status"] == "completed" else (exit_code or 1)


def cmd_resume(args: argparse.Namespace) -> int:
    rdir = run_dir_for(args.run_id)
    meta_path = rdir / "meta.json"
    meta = read_json(meta_path)
    if not meta:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1

    thread_id = meta.get("thread_id")
    if not thread_id:
        print(f"Run {args.run_id} has no recorded thread_id; cannot resume.", file=sys.stderr)
        return 1

    spec_text = read_spec_text(args.spec_file)
    if not spec_text.strip():
        print("Resume spec/feedback is empty.", file=sys.stderr)
        return 2

    wt = meta.get("worktree_path")
    cwd = Path(wt) if (wt and Path(wt).is_dir()) else Path(meta["cwd"])
    model = args.model or meta.get("model") or DEFAULT_MODEL
    effort = args.effort or meta.get("effort") or DEFAULT_EFFORT
    sandbox = meta.get("sandbox") or DEFAULT_SANDBOX
    round_num = int(meta.get("round", 1)) + 1

    spec_path = rdir / f"spec_r{round_num}.md"
    events_path = rdir / f"events_r{round_num}.jsonl"
    stderr_path = rdir / f"stderr_r{round_num}.log"
    last_msg_path = rdir / f"last_message_r{round_num}.md"
    progress_path = rdir / "progress.json"

    spec_path.write_text(spec_text, encoding="utf-8")
    meta["round"] = round_num
    meta["model"] = model
    meta["effort"] = effort
    meta["status"] = "starting"
    meta["updated_at"] = utc_now_iso()
    atomic_write_json(meta_path, meta)

    cmd_prefix, _ = resolve_codex_command()
    # `codex exec resume` does not accept -C or -s; cwd is set on Popen and sandbox via -c sandbox_mode=...
    cmd_args = [
        *cmd_prefix,
        "exec",
        "resume",
        "--skip-git-repo-check",
        "--json",
        "-m",
        model,
        "-c",
        f"model_reasoning_effort={toml_literal(effort)}",
        "-c",
        f"sandbox_mode={toml_literal(sandbox)}",
        "-o",
        str(last_msg_path),
        str(thread_id),
        "-",
    ]

    started = time.monotonic()
    exit_code, new_tid, final_message, _timed_out, error = execute_codex_turn(
        cmd_args=cmd_args,
        cwd=cwd,
        prompt_text=spec_text,
        events_path=events_path,
        stderr_path=stderr_path,
        last_msg_path=last_msg_path,
        progress_path=progress_path,
        meta_path=meta_path,
        meta=meta,
        round_num=round_num,
        timeout_sec=args.timeout,
    )
    elapsed = time.monotonic() - started

    meta["thread_id"] = new_tid or thread_id
    meta["exit_code"] = exit_code
    meta["status"] = read_json(progress_path).get("status") or ("completed" if exit_code == 0 else "failed")
    meta["updated_at"] = utc_now_iso()
    meta.setdefault("rounds", []).append({
        "round": round_num,
        "effort": effort,
        "exit_code": exit_code,
        "status": meta["status"],
        "elapsed_sec": round(elapsed, 1),
        "finished_at": utc_now_iso(),
    })
    atomic_write_json(meta_path, meta)

    diff_info = compute_baseline_diff(meta)
    print_turn_summary(
        meta=meta,
        round_num=round_num,
        elapsed_sec=elapsed,
        final_message=final_message,
        error=error,
        last_msg_path=last_msg_path,
        diff_info=diff_info,
        json_out=args.json_out,
    )
    return 0 if meta["status"] == "completed" else (exit_code or 1)


def _format_untracked_file(cwd: Path, rel_path: str, remaining_budget: int) -> str:
    target = cwd / rel_path
    if not target.is_file():
        return ""
    try:
        raw = target.read_bytes()
    except OSError as exc:
        return f"--- /dev/null\n+++ b/{rel_path}\n(unreadable: {exc})\n"
    if b"\x00" in raw[:4096]:
        return f"--- /dev/null\n+++ b/{rel_path}\n(binary file, {len(raw)} bytes)\n"
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    header = f"--- /dev/null\n+++ b/{rel_path}\n@@ -0,0 +1,{len(lines)} @@\n"
    body = "\n".join(f"+{ln}" for ln in lines) + ("\n" if lines else "")
    chunk = header + body
    if len(chunk) > remaining_budget:
        return chunk[:max(0, remaining_budget)].rstrip() + "\n... [file truncated]\n"
    return chunk


def cmd_diff(args: argparse.Namespace) -> int:
    meta = read_json(run_dir_for(args.run_id) / "meta.json")
    if not meta:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    if not meta.get("git_is_repo"):
        print(f"Run {args.run_id} cwd ({meta.get('cwd')}) is not a git repository.")
        return 0

    cwd = _repo_root_for_diff(meta)
    info = compute_baseline_diff(meta)
    changed = info.get("new_or_changed") or []
    pre_dirty = info.get("pre_existing_dirty") or []

    print(f"=== codex-coder diff: {args.run_id} ===")
    print(f"cwd:       {cwd}")
    print(f"base_head: {info.get('git_base_head') or '(no commits)'}")
    print(f"new/changed since baseline ({len(changed)}):")
    for item in changed:
        print(f"  [{item['status']}] {item['path']}")
    if pre_dirty:
        print(f"pre-existing dirty before run ({len(pre_dirty)}):")
        for item in pre_dirty:
            print(f"  [{item['status']}] {item['path']} (was [{item['pre_status']}])")

    if info.get("diff_stat"):
        print(f"\n[git diff --stat]\n{info['diff_stat']}")
    if info.get("cached_diff_stat"):
        print(f"\n[git diff --cached --stat]\n{info['cached_diff_stat']}")

    if not args.patch:
        return 0

    requested_files: Optional[List[str]] = None
    if args.files:
        requested_files = []
        for entry in args.files:
            requested_files.extend([f.strip().replace("\\", "/") for f in entry.split(",") if f.strip()])

    changed_paths = [item["path"] for item in changed]
    untracked_paths = {item["path"] for item in changed if item["status"] == "??"}

    if requested_files is not None:
        target_paths = requested_files
    else:
        target_paths = changed_paths

    if not args.include_lockfiles:
        skipped = [p for p in target_paths if Path(p).name in LOCKFILE_NAMES]
        target_paths = [p for p in target_paths if Path(p).name not in LOCKFILE_NAMES]
        if skipped:
            print(f"\n(skipped lockfiles: {', '.join(skipped)}; pass --include-lockfiles to view)")

    if not target_paths:
        print("\n(no matching patches to show)")
        return 0

    budget = args.max_chars
    output_parts: List[str] = []

    tracked_targets = [p for p in target_paths if p not in untracked_paths]
    untracked_targets = [p for p in target_paths if p in untracked_paths]

    if tracked_targets and budget > 0:
        head_arg = ["HEAD"] if info.get("git_base_head") else []
        patch_res = run_git(cwd, ["diff", *head_arg, "--", *tracked_targets])
        patch_text = patch_res.stdout or ""
        if patch_text:
            snippet, was_cut = _truncate(patch_text, budget)
            output_parts.append(snippet)
            budget -= len(snippet)
            if was_cut:
                budget = 0

    for u_path in untracked_targets:
        if budget <= 200:
            output_parts.append(f"... [remaining untracked files omitted due to --max-chars={args.max_chars}]")
            break
        u_patch = _format_untracked_file(cwd, u_path, budget)
        if u_patch:
            output_parts.append(u_patch)
            budget -= len(u_patch)

    print("\n[patch]\n" + ("\n".join(output_parts) if output_parts else "(no diff hunks)"))
    return 0


def _pid_alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return str(pid) in res.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cmd_status(args: argparse.Namespace) -> int:
    if args.run_id:
        rdir = run_dir_for(args.run_id)
        meta = read_json(rdir / "meta.json")
        if not meta:
            print(f"Run not found: {args.run_id}", file=sys.stderr)
            return 1
        progress = read_json(rdir / "progress.json")
        alive = _pid_alive(meta.get("pid")) if meta.get("status") == "running" else False
        print(f"=== codex-coder status: {args.run_id} ===")
        print(f"status:    {meta.get('status')} (pid={meta.get('pid')}, alive={alive})")
        print(f"round:     {meta.get('round')} | thread_id={meta.get('thread_id') or '(pending)'}")
        print(f"model:     {meta.get('model')} (effort={meta.get('effort')})")
        print(f"cwd:       {meta.get('cwd')}")
        if progress:
            print(f"events:    {progress.get('event_count', 0)} | last_event={progress.get('last_event_at')}")
            print(f"activity:  {progress.get('last_activity')}")
            recent = progress.get("recent_activities") or []
            if recent:
                print("recent:")
                for act in recent[-6:]:
                    print(f"  - {act}")
        return 0

    runs_dir = get_runs_dir()
    if not runs_dir.is_dir():
        print("No codex-coder runs recorded yet.")
        return 0

    filter_cwd = str(Path(args.cwd).expanduser().resolve()) if args.cwd else None
    records: List[Dict[str, Any]] = []
    for d in runs_dir.iterdir():
        if not d.is_dir():
            continue
        m = read_json(d / "meta.json")
        if not m:
            continue
        if not args.all and filter_cwd and m.get("cwd") != filter_cwd:
            continue
        records.append(m)

    records.sort(key=lambda x: str(x.get("created_at", "")), reverse=True)
    records = records[: args.limit]
    if not records:
        print("No matching codex-coder runs found.")
        return 0

    print("| Run ID | Status | Round | Model / Effort | Thread ID | CWD |")
    print("|---|---|---:|---|---|---|")
    for m in records:
        print(
            f"| {m.get('run_id')} | {m.get('status')} | {m.get('round')} | "
            f"{m.get('model')}/{m.get('effort')} | {m.get('thread_id') or '-'} | {m.get('cwd')} |"
        )
    return 0


def cmd_abort(args: argparse.Namespace) -> int:
    rdir = run_dir_for(args.run_id)
    meta_path = rdir / "meta.json"
    meta = read_json(meta_path)
    if not meta:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    pid = meta.get("pid")
    if pid and _pid_alive(pid):
        terminate_process_tree(int(pid))
        meta["status"] = "aborted"
        meta["updated_at"] = utc_now_iso()
        atomic_write_json(meta_path, meta)
        print(f"Aborted run {args.run_id} (pid={pid}).")
    else:
        if meta.get("status") in ("starting", "running"):
            meta["status"] = "aborted"
            meta["updated_at"] = utc_now_iso()
            atomic_write_json(meta_path, meta)
        print(f"Run {args.run_id} is not actively running (status={meta.get('status')}).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codex_coder.py", description="Antigravity -> Codex CLI delegation helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check Codex CLI, model cache, and auth readiness")
    p_doc.set_defaults(func=cmd_doctor)

    p_run = sub.add_parser("run", help="Start a new Codex coding run")
    p_run.add_argument("--cwd", default=".", help="Target repository/workspace directory")
    p_run.add_argument("--spec-file", default=None, help="Markdown spec file (or '-' for stdin)")
    p_run.add_argument("--model", default=DEFAULT_MODEL, help=f"Codex model (default: {DEFAULT_MODEL})")
    p_run.add_argument("--effort", default=DEFAULT_EFFORT, choices=EFFORT_CHOICES, help=f"Reasoning effort (default: {DEFAULT_EFFORT})")
    p_run.add_argument("--sandbox", default=DEFAULT_SANDBOX, choices=SANDBOX_CHOICES, help=f"Sandbox mode (default: {DEFAULT_SANDBOX})")
    p_run.add_argument("--worktree", action="store_true", help="Run Codex inside a new managed git worktree")
    p_run.add_argument("--timeout", type=int, default=1800, help="Hard timeout in seconds (default: 1800)")
    p_run.add_argument("--json-out", action="store_true", help="Emit machine-readable JSON summary")
    p_run.set_defaults(func=cmd_run)

    p_res = sub.add_parser("resume", help="Resume an existing run's thread_id with review feedback")
    p_res.add_argument("run_id", help="Existing run_id")
    p_res.add_argument("--spec-file", default=None, help="Review feedback / follow-up spec file (or '-' for stdin)")
    p_res.add_argument("--model", default=None, help="Override model (default: inherit from run)")
    p_res.add_argument("--effort", default=None, choices=EFFORT_CHOICES, help="Override reasoning effort")
    p_res.add_argument("--timeout", type=int, default=1800, help="Hard timeout in seconds (default: 1800)")
    p_res.add_argument("--json-out", action="store_true", help="Emit machine-readable JSON summary")
    p_res.set_defaults(func=cmd_resume)

    p_diff = sub.add_parser("diff", help="Show baseline-isolated changes and selective patches")
    p_diff.add_argument("run_id", help="Run ID to inspect")
    p_diff.add_argument("--patch", action="store_true", help="Include unified diff patches")
    p_diff.add_argument("--files", action="append", default=None, help="Comma-separated or repeatable file paths for --patch")
    p_diff.add_argument("--include-lockfiles", action="store_true", help="Include lockfiles in patch output")
    p_diff.add_argument("--max-chars", type=int, default=24000, help="Max patch characters to print (default: 24000)")
    p_diff.set_defaults(func=cmd_diff)

    p_stat = sub.add_parser("status", help="Show live progress of a run or list recent runs")
    p_stat.add_argument("run_id", nargs="?", default=None, help="Optional run_id")
    p_stat.add_argument("--cwd", default=None, help="Filter list by cwd")
    p_stat.add_argument("--all", action="store_true", help="List runs across all directories")
    p_stat.add_argument("--limit", type=int, default=15, help="Max rows when listing (default: 15)")
    p_stat.set_defaults(func=cmd_status)

    p_abort = sub.add_parser("abort", help="Terminate an active Codex run")
    p_abort.add_argument("run_id", help="Run ID to terminate")
    p_abort.set_defaults(func=cmd_abort)

    return parser


def main() -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
