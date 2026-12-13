"""v0.8 integration tests: reusable contracts, scoped checks and real CLI JSON."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "skills/cs-deep-verify/scripts/truth_check.py"
spec = importlib.util.spec_from_file_location("truth_check", ENTRY)
assert spec and spec.loader
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)
contract = preflight.contract


class TruthCheckTests(unittest.TestCase):
    def test_verdict_precedence_and_exit_codes(self):
        for verdicts, expected, valid, rc in [
            ([], "SKIPPED", None, 2),
            (["UNKNOWN", "SKIPPED"], "UNKNOWN", None, 2),
            (["PARTIAL", "SKIPPED"], "PARTIAL", None, 2),
            (["PASS", "UNKNOWN"], "PARTIAL", None, 2),
            (["PASS", "SKIPPED"], "PASS", True, 0),
            (["UNKNOWN", "FAIL", "SKIPPED"], "FAIL", False, 1),
        ]:
            with self.subTest(verdicts=verdicts):
                result = contract.aggregate(verdicts)
                self.assertEqual(result["verdict"], expected)
                self.assertIs(result["valid"], valid)
                self.assertEqual(contract.exit_code(result), rc)
                self.assertEqual(sum(result["summary"].values()), len(verdicts))
        with self.assertRaises(ValueError):
            contract.aggregate(["PASS", "typo"])

    def test_factory_return_is_not_an_instance_of_the_function(self):
        for static in (True, False):
            for code in ("import json; json.loads('{}').get('x')", "from json import loads; data = loads('{}'); data.items()"):
                with self.subTest(static=static, code=code):
                    result = preflight.truth_check(ROOT, code=code, pure_static=static)
                    self.assertEqual(result["verdict"], "PARTIAL")
                    check = result["checks"][0]
                    self.assertEqual(check["issues"], [])
                    self.assertEqual(check["coverage"]["calls_checked"], 1)
                    self.assertEqual(check["unresolved"][0]["reason"], "receiver_type_unknown")

    def test_rebound_function_is_not_the_original_callable(self):
        for code in ("def f(x): pass\nf=lambda x, y: None\nf(1,2)", "def f(x): pass\ndef forward(f): return f(1, 2)"):
            result = preflight.truth_check(ROOT, code=code)
            self.assertEqual(result["verdict"], "UNKNOWN")
            self.assertFalse(result["checks"][0]["issues"])

    def test_static_wrapper_rejects_confirmed_bad_keywords(self):
        report = preflight.truth_check(ROOT, code="import json; json.dumps(1, trailing_comma=True)")
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["checks"][0]["issues"][0]["unexpected_keyword"], "trailing_comma")

    def test_shell_blocks_require_explicit_help_and_do_not_hide_behind_good_code(self):
        report = preflight.truth_check(ROOT, draft="```bash\ngit log --graph\n```", code="import json; json.dumps(1)")
        self.assertEqual(report["verdict"], "PARTIAL")
        self.assertEqual(report["checks"][1]["status"], "explicit_command_required")

    def test_static_only_does_not_confirm_uninspectable_symbols(self):
        for code in ["import sys; sys.fake_attribute", "from math import fabricated_name"]:
            self.assertEqual(preflight.truth_check(ROOT, code=code)["verdict"], "UNKNOWN")

    def test_draft_does_not_authorize_probes(self):
        cli = preflight._script("verify_cli_flags")
        registry = preflight._script("verify_registry")
        snippet = preflight._script("verify_snippet")
        with patch.object(cli, "verify_command_flags", side_effect=AssertionError), patch.object(
            registry, "_http_get", side_effect=AssertionError
        ), patch.object(snippet, "_resolve_live_object_isolated", side_effect=AssertionError):
            report = preflight.truth_check(
                ROOT, draft="Use `git log --graph` and https://example.org\n```python\nimport json; json.dumps(1)\n```"
            )
        self.assertEqual(report["verdict"], "PARTIAL")
        self.assertEqual(report["checks"][1]["status"], "explicit_command_required")

    def test_registry_unknown_is_distinct_from_absence(self):
        registry = preflight._script("verify_registry")
        absent = urllib.error.HTTPError("https://example.org", 404, "Missing", {}, None)
        with patch.object(registry, "_http_get", side_effect=[b'{"info":{"name":"demo"}}', TimeoutError(), absent]):
            report = preflight.truth_check(ROOT, registry_checks=[
                {"registry": "pypi", "query": name} for name in ("demo", "slow", "missing")
            ])
        self.assertEqual([r["verdict"] for r in report["checks"]], ["PASS", "UNKNOWN", "FAIL"])
        self.assertEqual(report["verdict"], "FAIL")
        with patch.object(registry, "_http_get", side_effect=TimeoutError()), redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(registry.main(["pypi", "slow"]), 2)
        self.assertIsNone(json.loads(buf.getvalue())["valid"])

    def test_help_unavailable_does_not_pass_batch(self):
        cli = preflight._script("verify_cli_flags")
        with patch.object(cli.shutil, "which", return_value="git"), patch.object(
            cli, "_collect_cli_help_text", side_effect=["--short", ""]
        ), redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(cli.main(["git status --short", "git status --branch"]), 2)
        report = json.loads(buf.getvalue())
        self.assertIsNone(report["all_valid"])
        self.assertEqual(report["verdict"], "PARTIAL")
        self.assertIsNone(report["results"][1]["valid"])

    def test_no_manifest_is_unknown_not_undeclared(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = preflight.truth_check(root, check_deps=["demo"], check_scripts=["test"])
            self.assertEqual(result["verdict"], "UNKNOWN")
            self.assertIsNone(result["checks"][0]["checked_dependencies"][0]["declared"])
            (root / "package.json").write_text("{}", encoding="utf-8")
            result = preflight.truth_check(root, check_deps=["demo"])
            self.assertEqual(result["verdict"], "FAIL")
            self.assertEqual(result["checks"][0]["severity"], "warning")

    def test_explicit_run_checks_project_without_executing_script(self):
        with patch.object(preflight._script("verify_cli_flags"), "verify_command_flags", side_effect=AssertionError):
            report = preflight.truth_check(ROOT, commands=["npm run test:dsh", "npm run build:prod"])
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual([c["exists"] for c in report["checks"][0]["checked_scripts"]], [True, False])

    def test_draft_advice_is_scoped_to_its_own_clause(self):
        report = preflight.truth_check(ROOT, draft="不要运行 `npm run old`，请运行 `npm run missing`。打开 `dsh/index.js`。")
        check = report["checks"][0]
        self.assertEqual([c["script"] for c in check["checked_scripts"]], ["missing"])
        self.assertEqual(check["summary"]["PASS"], 1)
        self.assertEqual(check["summary"]["SKIPPED"], 1)
        self.assertEqual(check["summary"]["FAIL"], 1)

    def test_cli_stdin_and_exit_codes_outside_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            for request, verdict, rc in [
                ({"draft": "打开 `dsh/index.js`。"}, "PASS", 0),
                ({"check_paths": ["package.json"], "code": "import json; json.dumps()"}, "FAIL", 1),
                ({"code": "import json; json.dumps(**opts)"}, "UNKNOWN", 2),
                ({"check_paths": ["README.md"], "code": "import json; json.dumps(**opts)"}, "PARTIAL", 2),
                ({"draft": "仅讨论背景。"}, "SKIPPED", 2),
                ({"commands": "not an array"}, "UNKNOWN", 2),
            ]:
                with self.subTest(request=request):
                    proc = subprocess.run([sys.executable, "-X", "utf8", str(ENTRY), "--root", str(ROOT), "--json"],
                                          input=json.dumps(request, ensure_ascii=False), cwd=tmp, encoding="utf-8",
                                          capture_output=True, timeout=15, check=False)
                    self.assertEqual(proc.returncode, rc, msg=proc.stderr)
                    self.assertEqual(json.loads(proc.stdout)["verdict"], verdict)

    def test_release_metadata(self):
        pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        plugin = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], plugin["version"])
        self.assertEqual(pkg["version"], pkg["dsh"]["version"])
        self.assertIn(f"v{pkg['version']}", (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
