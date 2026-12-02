from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "plugins" / "codex-coder" / "skills" / "codex-coder" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import codex_coder  # noqa: E402


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class TestHelpers(unittest.TestCase):
    def test_toml_literal(self) -> None:
        self.assertEqual(codex_coder.toml_literal(True), "true")
        self.assertEqual(codex_coder.toml_literal(False), "false")
        self.assertEqual(codex_coder.toml_literal(42), "42")
        self.assertEqual(codex_coder.toml_literal('a"b'), '"a\\"b"')

    def test_parse_git_status_z(self) -> None:
        raw = b" M src/app.py\x00R  new name.py\x00old name.py\x00?? dir/file.txt\x00"
        parsed = codex_coder.parse_git_status_z(raw)
        self.assertEqual(
            parsed,
            {
                "src/app.py": " M",
                "new name.py": "R ",
                "dir/file.txt": "??",
            },
        )

    def test_summarize_event(self) -> None:
        self.assertEqual(codex_coder.summarize_event({"type": "thread.started", "thread_id": "t1"}), "thread started (t1)")
        self.assertEqual(
            codex_coder.summarize_event({
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "pytest -q", "exit_code": 0},
            }),
            "cmd (exit=0): pytest -q",
        )
        self.assertEqual(
            codex_coder.summarize_event({
                "type": "item.completed",
                "item": {"type": "file_change", "changes": [{"path": "a.py"}, {"path": "b.py"}]},
            }),
            "file_change: a.py, b.py",
        )


class TestProviderTomlParsing(unittest.TestCase):
    def test_active_provider_without_oauth(self) -> None:
        cfg = (
            'model_provider = "custom"\n\n'
            "[model_providers.custom]\n"
            'name = "Custom"\n'
            "requires_openai_auth = false\n"
            'env_key = "CUSTOM_KEY"\n'
        )
        ok, desc = codex_coder._parse_custom_provider_from_toml(cfg)
        self.assertTrue(ok)
        self.assertIn("custom", desc)

    def test_inactive_provider_does_not_trigger_fallback_false_positive(self) -> None:
        cfg = (
            'model_provider = "official"\n\n'
            "[model_providers.official]\n"
            "requires_openai_auth = true\n\n"
            "[model_providers.unused_local]\n"
            "requires_openai_auth = false\n"
        )
        with mock.patch.object(codex_coder, "tomllib", None):
            ok, _ = codex_coder._parse_custom_provider_from_toml(cfg)
        self.assertFalse(ok)


class TestResolveCodexCommand(unittest.TestCase):
    def test_env_js_bin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            js_path = Path(td) / "codex.js"
            js_path.write_text("console.log('ok');", encoding="utf-8")
            with mock.patch.dict(os.environ, {"CODEX_BIN": str(js_path)}):
                cmd, info = codex_coder.resolve_codex_command()
        self.assertEqual(info["mode"], "node_js")
        self.assertEqual(cmd[-1], str(js_path))

    def test_windows_cmd_shim_resolves_codex_js(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-specific .cmd shim resolution")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shim = root / "codex.cmd"
            shim.write_text("@echo off\n", encoding="utf-8")
            codex_js = root / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            codex_js.parent.mkdir(parents=True, exist_ok=True)
            codex_js.write_text("// stub", encoding="utf-8")
            with mock.patch.dict(os.environ, {"CODEX_BIN": str(shim)}):
                cmd, info = codex_coder.resolve_codex_command()
        self.assertEqual(info["mode"], "node_js")
        self.assertEqual(cmd[1], str(codex_js))


class TestBaselineDiffAndSubdir(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        _git(self.repo, "init")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test User")
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "tracked.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / "dirty_untouched.py").write_text("a = 1\n", encoding="utf-8")
        (self.repo / "dirty_remodified.py").write_text("b = 1\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "init")

        # Create pre-existing dirty files before baseline
        (self.repo / "dirty_untouched.py").write_text("a = 2\n", encoding="utf-8")
        (self.repo / "dirty_remodified.py").write_text("b = 2\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_baseline_diff_isolates_and_tracks_remodified_dirty_files(self) -> None:
        subdir = self.repo / "sub"
        baseline = codex_coder.capture_git_baseline(subdir)
        meta = {"cwd": str(subdir), **baseline}

        # Simulate Codex edits
        (subdir / "tracked.py").write_text("x = 2\n", encoding="utf-8")
        (subdir / "brand_new.py").write_text("print('hi')\n", encoding="utf-8")
        (self.repo / "package-lock.json").write_text("{}\n", encoding="utf-8")
        (self.repo / "dirty_remodified.py").write_text("b = 3\n", encoding="utf-8")

        diff_info = codex_coder.compute_baseline_diff(meta)
        changed_paths = {item["path"]: item for item in diff_info["new_or_changed"]}
        pre_paths = {item["path"] for item in diff_info["pre_existing_dirty"]}

        self.assertIn("sub/tracked.py", changed_paths)
        self.assertIn("sub/brand_new.py", changed_paths)
        self.assertIn("dirty_remodified.py", changed_paths)
        self.assertTrue(changed_paths["dirty_remodified.py"].get("modified_on_dirty"))
        self.assertIn("dirty_untouched.py", pre_paths)
        self.assertNotIn("dirty_untouched.py", changed_paths)

        # Verify cmd_diff resolves untracked file in subdirectory and skips lockfiles by default
        with tempfile.TemporaryDirectory() as runs_tmp:
            with mock.patch.dict(os.environ, {"CODEX_HOME": runs_tmp}):
                run_id = "test-run-1"
                codex_coder.atomic_write_json(codex_coder.run_dir_for(run_id) / "meta.json", meta)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = codex_coder.cmd_diff(
                        argparse.Namespace(
                            run_id=run_id,
                            patch=True,
                            files=None,
                            include_lockfiles=False,
                            max_chars=24000,
                        )
                    )
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("skipped lockfiles: package-lock.json", out)
        self.assertIn("+++ b/sub/brand_new.py", out)
        self.assertIn("+print('hi')", out)


class TestDoctorResilience(unittest.TestCase):
    def test_doctor_handles_permission_error_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"CODEX_HOME": td}):
                with mock.patch.object(codex_coder, "resolve_codex_command", return_value=(["codex"], {"mode": "path_bin"})):
                    with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
                        with mock.patch("subprocess.run") as m_run:
                            m_run.return_value = subprocess.CompletedProcess(
                                ["codex", "--version"], 0, stdout="codex-cli 0.171.0\n", stderr=""
                            )
                            buf = io.StringIO()
                            with redirect_stdout(buf):
                                rc = codex_coder.cmd_doctor(argparse.Namespace())
        out = buf.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("UNREADABLE", out)
        self.assertIn("cannot read config.toml", out)


if __name__ == "__main__":
    unittest.main()
