"""Polyglot zero-execution static diff verification tests (JS, TOML, Shell, TypeScript)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "cs-deep-verify" / "scripts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


preflight = _load("preflight_polyglot", SCRIPTS / "truth_check.py")
ledger = preflight._script("truth_record")
vdiff = preflight._script("verify_diff")


@unittest.skipUnless(shutil.which("git"), "Git is required for worktree diff fixtures")
class PolyglotDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="polyglot-diff-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def write(self, rel_path: str, content: str | bytes) -> Path:
        full = self.root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            full.write_bytes(content)
        else:
            full.write_text(content, encoding="utf-8")
        return full

    def diff_report(self, **kwargs) -> dict:
        res = preflight.truth_check(self.root, diff=True, **kwargs)
        return res["checks"][0]

    def diff_files(self, **kwargs) -> dict[str, dict]:
        report = self.diff_report(**kwargs)
        return {item["path"]: item for item in report["files"]}

    # ------------------------------------------------------------------
    # 1. JavaScript (.js, .mjs, .cjs)
    # ------------------------------------------------------------------

    @unittest.skipUnless(shutil.which("node"), "Node.js required for live --check tests")
    def test_javascript_valid_and_zero_execution_including_node_options_guard(self) -> None:
        canary = self.root / "executed_canary.txt"
        preload = self.write(
            "preload_hook.cjs",
            f"require('node:fs').writeFileSync({json.dumps(str(canary))}, 'pwned');\n",
        )
        self.write(
            "side_effect.js",
            f"require('node:fs').writeFileSync({json.dumps(str(canary))}, 'ran');\nthrow new Error('boom');\n",
        )
        self.write("esm_mod.mjs", "export const answer = 42;\nthrow new Error('must never execute');\n")
        self.write("cjs_mod.cjs", "module.exports = { ok: true };\nprocess.exit(99);\n")

        with patch.dict(os.environ, {"NODE_OPTIONS": f"--require {preload}"}):
            files = self.diff_files()

        self.assertFalse(canary.exists(), "Candidate JS or NODE_OPTIONS preload must never execute")
        for name in ("preload_hook.cjs", "side_effect.js", "esm_mod.mjs", "cjs_mod.cjs"):
            self.assertEqual(files[name]["verdict"], "PASS", msg=f"{name}: {files[name]}")

    @unittest.skipUnless(shutil.which("node"), "Node.js required for live --check tests")
    def test_javascript_syntax_errors_report_line_numbers(self) -> None:
        self.write("broken_cjs.cjs", "const a = 1;\nconst b = 2;\nfunction broken( {\n  return a + b;\n}\n")
        self.write("broken_mjs.mjs", "export const ok = 1;\nexport const bad = (\n")
        self.write("broken_typeless_esm.js", "export function broken( {\n  return 1;\n}\n")

        files = self.diff_files()
        for name in ("broken_cjs.cjs", "broken_mjs.mjs", "broken_typeless_esm.js"):
            self.assertEqual(files[name]["verdict"], "FAIL", msg=f"{name}: {files[name]}")
            self.assertEqual(files[name]["issues"][0]["kind"], "syntax_error")
            self.assertGreaterEqual(files[name]["issues"][0]["line"], 1)
        self.assertGreaterEqual(files["broken_cjs.cjs"]["issues"][0]["line"], 3)
        self.assertGreaterEqual(files["broken_mjs.mjs"]["issues"][0]["line"], 2)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for live --check tests")
    def test_javascript_respects_package_json_module_vs_commonjs(self) -> None:
        # Root is CommonJS; nested package is ESM. Top-level await is valid only in ESM.
        self.write("package.json", '{"name": "root-pkg", "type": "commonjs"}')
        self.write("cjs_tla.js", "const value = await Promise.resolve(1);\n")
        self.write("packages/esm/package.json", '{"name": "esm-sub", "type": "module"}')
        self.write("packages/esm/esm_tla.js", "const value = await Promise.resolve(1);\nexport default value;\n")

        files = self.diff_files()
        self.assertEqual(files["cjs_tla.js"]["verdict"], "FAIL")
        self.assertEqual(files["cjs_tla.js"]["issues"][0]["kind"], "syntax_error")
        self.assertEqual(files["packages/esm/esm_tla.js"]["verdict"], "PASS")

    @unittest.skipUnless(shutil.which("node"), "Node.js required for live --check tests")
    def test_javascript_with_corrupt_package_json_is_unknown_not_false_positive(self) -> None:
        self.write("package.json", "{corrupt")
        self.write("clean.js", "const x = 1;\n")

        files = self.diff_files()
        self.assertEqual(files["package.json"]["verdict"], "FAIL")
        self.assertEqual(files["package.json"]["issues"][0]["kind"], "invalid_json")
        self.assertEqual(files["clean.js"]["verdict"], "UNKNOWN")
        self.assertEqual(files["clean.js"]["reason"], "invalid_package_config")

    def test_javascript_missing_node_returns_unknown(self) -> None:
        self.write("app.js", "const x = 1;\n")
        with patch.object(vdiff.shutil, "which", return_value=None):
            files = self.diff_files()
        self.assertEqual(files["app.js"]["verdict"], "UNKNOWN")
        self.assertEqual(files["app.js"]["reason"], "node_unavailable")

    # ------------------------------------------------------------------
    # 2. TOML (.toml, pyproject.toml, Cargo.toml + Python 3.10 fallback)
    # ------------------------------------------------------------------

    def test_toml_valid_and_decode_error_with_line_and_column(self) -> None:
        valid_toml = (
            '# App config\n'
            'title = "demo"\n'
            'enabled = true\n'
            'ports = [\n'
            '  8000,\n'
            '  8001,\n'
            ']\n'
            'created = 2026-05-01T12:30:00Z\n'
            'meta = { env = "dev", retries = 3 }\n'
            'notes = """\n'
            'multi-line\n'
            'string\n'
            '"""\n'
        )
        self.write("config.toml", valid_toml)
        self.write("broken.toml", '[server]\nhost = "localhost"\nport = \n')

        files = self.diff_files()
        self.assertEqual(files["config.toml"]["verdict"], "PASS")
        self.assertEqual(files["broken.toml"]["verdict"], "FAIL")
        issue = files["broken.toml"]["issues"][0]
        self.assertEqual(issue["kind"], "invalid_toml")
        self.assertEqual(issue["line"], 3)
        self.assertGreaterEqual(issue["column"], 1)

        # Verify strict Python 3.10 fallback path produces identical verdicts and line/col
        with patch.object(vdiff, "tomllib", None):
            fb_files = self.diff_files()
        self.assertEqual(fb_files["config.toml"]["verdict"], "PASS")
        self.assertEqual(fb_files["broken.toml"]["verdict"], "FAIL")
        fb_issue = fb_files["broken.toml"]["issues"][0]
        self.assertEqual(fb_issue["kind"], "invalid_toml")
        self.assertEqual(fb_issue["line"], 3)
        self.assertGreaterEqual(fb_issue["column"], 1)

    def test_toml_fallback_catches_subtle_syntax_errors(self) -> None:
        bad_cases = {
            "python_bool": "flag = True\n",
            "unclosed_quote": 'name = "hello\n',
            "unclosed_array": "items = [1, 2\n",
            "duplicate_key": "a = 1\na = 2\n",
            "bad_header": "[section\nx = 1\n",
            "trailing_junk": 'a = 1 extra\n',
            "leading_zero": "count = 012\n",
        }
        for label, body in bad_cases.items():
            with self.subTest(case=label):
                with patch.object(vdiff, "tomllib", None):
                    rep = vdiff._toml("settings.toml", body)
                self.assertEqual(rep["verdict"], "FAIL", msg=f"{label}: {rep}")
                self.assertEqual(rep["issues"][0]["kind"], "invalid_toml")
                self.assertGreaterEqual(rep["issues"][0]["line"], 1)
                self.assertGreaterEqual(rep["issues"][0]["column"], 1)

    def test_pyproject_and_cargo_manifest_table_validation(self) -> None:
        valid_pyproject = (
            '[build-system]\n'
            'requires = ["setuptools>=68"]\n'
            'build-backend = "setuptools.build_meta"\n\n'
            '[project]\n'
            'name = "demo-pkg"\n'
            'version = "0.1.0"\n'
            'dependencies = ["requests>=2.31"]\n\n'
            '[tool.pytest.ini_options]\n'
            'testpaths = ["tests"]\n'
        )
        valid_cargo = (
            '[package]\n'
            'name = "demo-crate"\n'
            'version.workspace = true\n'
            'edition = { workspace = true }\n\n'
            '[dependencies]\n'
            'serde = { version = "1.0", features = ["derive"] }\n\n'
            '[[bin]]\n'
            'name = "demo"\n'
            'path = "src/main.rs"\n'
        )
        self.write("pkg_ok/pyproject.toml", valid_pyproject)
        self.write("crate_ok/Cargo.toml", valid_cargo)
        # Invalid PEP 621: dependencies as table instead of list
        self.write("pkg_bad/pyproject.toml", '[project]\nname = "bad"\ndependencies = { requests = "*" }\n')
        # Invalid Cargo: top-level dependencies as list instead of table, or misplaced inside [package]
        self.write("crate_bad/Cargo.toml", 'dependencies = ["serde"]\n\n[package]\nname = "bad"\n')
        self.write("crate_bad_pkg/Cargo.toml", '[package]\nname = "bad"\ndependencies = ["serde"]\n')

        for use_fallback in (False, True):
            ctx = patch.object(vdiff, "tomllib", None) if use_fallback else patch.dict(os.environ, {})
            with self.subTest(fallback=use_fallback), ctx:
                files = self.diff_files()
                self.assertEqual(files["pkg_ok/pyproject.toml"]["verdict"], "PASS")
                self.assertEqual(files["crate_ok/Cargo.toml"]["verdict"], "PASS")
                self.assertEqual(files["pkg_bad/pyproject.toml"]["verdict"], "FAIL")
                self.assertEqual(files["pkg_bad/pyproject.toml"]["issues"][0]["kind"], "invalid_python_manifest")
                self.assertEqual(files["crate_bad/Cargo.toml"]["verdict"], "FAIL")
                self.assertEqual(files["crate_bad/Cargo.toml"]["issues"][0]["kind"], "invalid_cargo_manifest")
                self.assertEqual(files["crate_bad_pkg/Cargo.toml"]["verdict"], "FAIL")
                self.assertEqual(files["crate_bad_pkg/Cargo.toml"]["issues"][0]["kind"], "invalid_cargo_manifest")

    # ------------------------------------------------------------------
    # 3. Shell scripts (.sh, .bash) + Windows WSL stub guard
    # ------------------------------------------------------------------

    def test_windows_wsl_bash_stub_guard_and_unavailable_fallback(self) -> None:
        for stub in (
            r"C:\Windows\System32\bash.exe",
            r"C:\WINDOWS\system32\bash.exe",
            "C:/Windows/Sysnative/bash.exe",
            r"C:\Windows\SysWOW64\bash.exe",
            r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\bash.exe",
        ):
            self.assertTrue(vdiff._is_wsl_bash_stub(stub), msg=stub)

        for real in (r"C:\Program Files\Git\bin\bash.exe", "/usr/bin/bash", "/bin/bash"):
            self.assertFalse(vdiff._is_wsl_bash_stub(real), msg=real)

        self.write("deploy.sh", "#!/usr/bin/env bash\necho ok\n")
        state = vdiff.snapshot(self.root)
        with (
            patch.object(vdiff.shutil, "which", return_value=r"C:\Windows\System32\bash.exe"),
            patch.object(vdiff, "_windows_git_bash_candidates", return_value=[]),
            patch.dict(os.environ, {"PATH": r"C:\Windows\System32;C:\Users\x\AppData\Local\Microsoft\WindowsApps"}),
        ):
            self.assertIsNone(vdiff._find_bash())
            report = vdiff.verify_diff(state)
        files = {item["path"]: item for item in report["files"]}
        self.assertEqual(files["deploy.sh"]["verdict"], "UNKNOWN")
        self.assertEqual(files["deploy.sh"]["reason"], "bash_unavailable")

    @unittest.skipUnless(vdiff._find_bash(), "Real bash (e.g. Git Bash) required for live bash -n tests")
    def test_shell_valid_and_syntax_error_without_execution(self) -> None:
        canary = self.root / "shell_canary.txt"
        self.write(
            "脚本 ok.sh",
            f"#!/usr/bin/env bash\r\ncat > {json.dumps(str(canary))} <<'EOF'\r\npwned\r\nEOF\r\nexit 77\r\n".encode("utf-8"),
        )
        self.write("broken.sh", "#!/usr/bin/env bash\nif [ 1 -eq 1 ]; then\n  echo hi\n")
        self.write("broken_fi.bash", "echo start\nfi\n")

        files = self.diff_files()
        self.assertFalse(canary.exists(), "bash -n must never execute shell commands")
        self.assertEqual(files["脚本 ok.sh"]["verdict"], "PASS")
        self.assertEqual(files["broken.sh"]["verdict"], "FAIL")
        self.assertEqual(files["broken.sh"]["issues"][0]["kind"], "syntax_error")
        self.assertGreaterEqual(files["broken.sh"]["issues"][0]["line"], 3)
        self.assertEqual(files["broken_fi.bash"]["verdict"], "FAIL")
        self.assertEqual(files["broken_fi.bash"]["issues"][0]["line"], 2)

    # ------------------------------------------------------------------
    # 4. TypeScript (.ts, .mts, .cts, .tsx)
    # ------------------------------------------------------------------

    @unittest.skipUnless(shutil.which("node"), "Node.js required for TypeScript strip-types tests")
    def test_typescript_valid_syntax_error_and_tsx_skipped_without_execution(self) -> None:
        canary = self.root / "ts_canary.txt"
        self.write(
            "service.ts",
            (
                "import type { IncomingMessage } from 'node:http';\n"
                "export interface User { id: number; name: string }\n"
                "export enum Role { Admin = 'admin', Guest = 'guest' }\n"
                f"require('node:fs').writeFileSync({json.dumps(str(canary))}, 'ran');\n"
                "export function greet(u: User): string { return u.name; }\n"
            ),
        )
        self.write("types.d.ts", "export declare function parse(input: string): Record<string, unknown>;\n")
        self.write("broken.ts", "export interface Item {\n  id: number;\n}\nexport const item: Item = (\n")
        self.write("App.tsx", "export const App = () => <div className='hi'>Hello</div>;\n")

        files = self.diff_files()
        self.assertFalse(canary.exists(), "TypeScript syntax check must never execute code")

        # On Node >=22.13 with stripTypeScriptTypes, .ts passes/fails; on older Node, cleanly SKIPPED.
        if files["service.ts"]["verdict"] == "SKIPPED":
            self.assertEqual(files["service.ts"]["reason"], "typescript_strip_unavailable")
        else:
            self.assertEqual(files["service.ts"]["verdict"], "PASS")
            self.assertEqual(files["types.d.ts"]["verdict"], "PASS")
            self.assertEqual(files["broken.ts"]["verdict"], "FAIL")
            self.assertEqual(files["broken.ts"]["issues"][0]["kind"], "syntax_error")
            self.assertEqual(files["broken.ts"]["issues"][0]["line"], 4)

        self.assertEqual(files["App.tsx"]["verdict"], "SKIPPED")
        self.assertEqual(files["App.tsx"]["reason"], "tsx_unsupported")

    def test_typescript_missing_node_and_older_node_fallbacks(self) -> None:
        self.write("mod.ts", "export const x: number = 1;\n")
        with patch.object(vdiff.shutil, "which", return_value=None):
            files = self.diff_files()
        self.assertEqual(files["mod.ts"]["verdict"], "UNKNOWN")
        self.assertEqual(files["mod.ts"]["reason"], "node_unavailable")

        fake_old_node = subprocess.CompletedProcess(
            args=["node"], returncode=0, stdout=b'{"status":"unavailable"}', stderr=b""
        )
        state = vdiff.snapshot(self.root)
        with (
            patch.object(vdiff.shutil, "which", return_value="node"),
            patch.object(vdiff.subprocess, "run", return_value=fake_old_node),
        ):
            rep = vdiff.verify_diff(state)["files"][0]
        self.assertEqual(rep["verdict"], "SKIPPED")
        self.assertEqual(rep["reason"], "typescript_strip_unavailable")

    # ------------------------------------------------------------------
    # 5. Core verify_diff invariants (index_diverges, budgets, baseline)
    # ------------------------------------------------------------------

    @unittest.skipUnless(shutil.which("node"), "Node.js required for staged JS divergence test")
    def test_index_diverges_downgrades_pass_to_partial_and_keeps_fail_across_polyglot(self) -> None:
        self.write("staged.js", "const a = 1;\n")
        self.write("config.toml", 'name = "v1"\n')
        self.write("broken_staged.toml", 'name = "v1"\n')
        subprocess.run(["git", "add", "--", "staged.js", "config.toml", "broken_staged.toml"], cwd=self.root, check=True)

        # Modify worktree after staging -> git status `AM`
        self.write("staged.js", "const a = 2;\n")
        self.write("config.toml", 'name = "v2"\n')
        self.write("broken_staged.toml", "name = \n")

        files = self.diff_files()
        for valid_name in ("staged.js", "config.toml"):
            self.assertTrue(files[valid_name].get("index_diverges"))
            self.assertEqual(files[valid_name]["verdict"], "PARTIAL")
        self.assertTrue(files["broken_staged.toml"].get("index_diverges"))
        self.assertEqual(files["broken_staged.toml"]["verdict"], "FAIL")

    def test_since_baseline_size_budget_and_unsupported_extensions_preserved(self) -> None:
        self.write("preexisting.toml", 'ok = true\n')
        token = ledger.record(self.root, "begin", [])["since"]

        self.write("notes.md", "# Documentation\n")
        self.write("huge.toml", "x = 1\n" + "#" * (vdiff.MAX_FILE_BYTES + 10))
        self.write("fresh.toml", 'answer = 42\n')

        report = preflight.truth_check(self.root, since=token)["checks"][0]
        files = {f["path"]: f for f in report["files"]}

        self.assertNotIn("preexisting.toml", files)
        self.assertEqual(files["notes.md"]["verdict"], "SKIPPED")
        self.assertEqual(files["notes.md"]["reason"], "unsupported_file_type")
        self.assertEqual(files["huge.toml"]["verdict"], "UNKNOWN")
        self.assertEqual(files["huge.toml"]["reason"], "unsupported_or_large_file")
        self.assertEqual(files["fresh.toml"]["verdict"], "PASS")
        self.assertEqual(report["verdict"], "PARTIAL")  # PASS + UNKNOWN -> PARTIAL

    @unittest.skipUnless(shutil.which("node") and vdiff._find_bash(), "Node and real bash required")
    def test_empty_deleted_leading_dash_and_cli_exit_codes(self) -> None:
        for empty_name in ("-empty.js", "-empty.toml", "-empty.sh", "-empty.ts"):
            self.write(empty_name, "")
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "add", "--", "-empty.js"],
            cwd=self.root,
            check=True,
        )
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "init"],
            cwd=self.root,
            check=True,
        )
        (self.root / "-empty.js").unlink()

        files = self.diff_files()
        self.assertEqual(files["-empty.js"]["verdict"], "SKIPPED")
        self.assertEqual(files["-empty.js"]["reason"], "deleted")
        self.assertEqual(files["-empty.toml"]["verdict"], "PASS")
        self.assertEqual(files["-empty.sh"]["verdict"], "PASS")
        if files["-empty.ts"]["verdict"] != "SKIPPED":
            self.assertEqual(files["-empty.ts"]["verdict"], "PASS")

        # Direct CLI invocation check: PASS -> exit 0, FAIL -> exit 1
        import sys as _sys

        cli_ok = subprocess.run(
            [_sys.executable, str(SCRIPTS / "verify_diff.py"), "--root", str(self.root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
        self.assertEqual(cli_ok.returncode, 0, msg=cli_ok.stdout)
        self.assertEqual(json.loads(cli_ok.stdout)["verdict"], "PASS")

        self.write("bad.toml", "broken = [\n")
        cli_fail = subprocess.run(
            [_sys.executable, str(SCRIPTS / "verify_diff.py"), "--root", str(self.root)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
        self.assertEqual(cli_fail.returncode, 1, msg=cli_fail.stdout)
        self.assertEqual(json.loads(cli_fail.stdout)["verdict"], "FAIL")


if __name__ == "__main__":
    unittest.main()
