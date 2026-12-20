"""Offline delivery checks use disposable worktrees; no user ledgers, servers or pushes."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/cs-deep-verify/scripts"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


preflight = load("preflight", SCRIPTS / "truth_check.py")
ledger = preflight._script("truth_record")
claims = preflight._script("delivery_claims")
hook = load("gate", ROOT / "hooks/stop_guard.py")


class ClaimParsingTests(unittest.TestCase):
    def test_not_assertions(self):
        for draft in ("我还没有运行测试。", "测试没有通过。", "测试通过了吗？", "如果构建成功，下一步是什么？",
                      "只要全部测试通过，就可以合并代码。", "待全部测试通过后再执行发布。", "确保构建成功且全部测试通过。",
                      "上次提交测试通过，但本次改动尚未运行测试。", "Once all tests have passed, deploy.",
                      "Make sure the build succeeded before tagging.",
                      "尚未推送。", "Tests have not passed.", "```text\n48 passed\n```", "> 构建成功",
                      "示例：全部测试通过。", "1 failed, 2 passed", "`git push`", "仅完成了代码审查。"):
            with self.subTest(draft=draft):
                self.assertEqual(claims.parse(draft), [])

    def test_zh_en_and_separate_claims(self):
        for text in ("所有 48 项测试通过。", "All 48 tests passed.", "已通过全部 48 项测试。"):
            claim = claims.parse(text)[0]
            self.assertEqual(claim["passed"], 48)
            self.assertTrue(claim["all"])
        self.assertEqual([x["kind"] for x in claims.parse("测试通过，构建成功，已推送。")], ["tests", "build", "push"])
        self.assertEqual([x["kind"] for x in claims.parse("未运行测试，但构建成功。")], ["build"])

    def test_runner_summaries(self):
        self.assertEqual(ledger.test_counts("pytest", "99 passed\n=== 47 passed, 1 skipped in 4.12s ===\n"),
                         {"passed": 47, "skipped": 1})
        for marker in ("#", "ℹ"):
            summary = ledger.test_counts("node-test", f"{marker} pass 3\n{marker} fail 0\n{marker} skipped 1\n")
            self.assertEqual(summary, {"passed": 3, "failed": 0, "skipped": 1})
        self.assertFalse(ledger.test_counts("pytest", "nothing collected"))

    def test_unavailable_workspace_and_bad_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = preflight.truth_check(root, diff=True)
            self.assertEqual(report["verdict"], "UNKNOWN")
            self.assertEqual(report["checks"][0]["status"], "git_root_required")
            for opts in ({"require": ["whatever"]}, {"policy": "maybe"}, {"diff": "true"}, {"since": "xxx"}):
                with self.assertRaises(ValueError):
                    preflight.truth_check(root, **opts)


@unittest.skipUnless(shutil.which("git"), "Git is required for worktree fixtures")
class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="delivery case ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def check(self, **args):
        return preflight.truth_check(self.root, **args)

    def observe(self, summary="47 passed, 1 skipped in 0.12s", rc=0, runner="pytest", args=None):
        with patch.object(ledger, "_execute", return_value=(rc, summary)):
            return ledger.record(self.root, runner, args or [])

    def write(self, name, content):
        (self.root / name).write_text(content, encoding="utf-8")

    def test_real_test_runner_end_to_end_and_staleness(self):
        self.write("test_demo.py", "import pytest\ndef test_ok(): assert True\n@pytest.mark.skip(reason='fixture')\ndef test_skip(): pass\n")
        run = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "truth_record.py"), "pytest", "-q"],
                             cwd=self.root, timeout=60, capture_output=True, encoding="utf-8", check=True)
        event = json.loads(run.stdout)
        self.assertEqual(event["counts"], {"passed": 1, "skipped": 1})
        self.assertEqual(self.check(draft="1 项通过，1 项跳过")["verdict"], "PASS")
        self.assertEqual(self.check(draft="全部测试通过")["verdict"], "FAIL")
        self.write("test_demo.py", "def test_ok(): assert False\n")
        result = self.check(draft="测试通过")
        self.assertEqual(result["checks"][0]["status"], "workspace_changed")
        self.assertEqual(result["verdict"], "UNKNOWN")

    def test_untracked_and_staged_files_and_manifest_changes(self):
        self.write("数据 1.py", "import json\njson.dumps()\n")
        self.write("package.json", '{"scripts":{"test":"do not print this"},"dependencies":{"demo":"*"}}')
        subprocess.run(["git", "add", "--", "package.json"], cwd=self.root, check=True)
        report = self.check(diff=True)["checks"][0]
        items = {f["path"]: f for f in report["files"]}
        self.assertEqual(items["数据 1.py"]["issues"][0]["line"], 2)
        self.assertEqual(items["package.json"]["manifest_changes"]["scripts"]["added"], ["test"])
        self.assertEqual(items["package.json"]["git_status"], "A ")
        self.assertNotIn("do not print this", json.dumps(report))
        self.write("package.json", "{}")
        self.assertTrue(next(f for f in self.check(diff=True)["checks"][0]["files"] if f["path"] == "package.json")["index_diverges"])

    def test_python_dependencies_and_no_candidate_execution(self):
        self.write("requirements.txt", "PyYAML>=6\n")
        self.write("demo.py", "import example_new_pkg_091\nraise RuntimeError('must never run')\n")
        file = next(f for f in self.check(diff=True)["checks"][0]["files"] if f["path"] == "demo.py")
        self.assertEqual(file["verdict"], "PARTIAL")
        self.assertEqual(file["imports"], ["example_new_pkg_091"])
        self.assertIn("undeclared_project_dependency", [i["kind"] for i in file["unresolved"]])

    def test_diff_filters_existing_changes_and_reports_invalid_json(self):
        self.write("old.py", "import json; json.dumps()")
        token = ledger.record(self.root, "begin", [])["since"]
        self.assertEqual(self.check(since=token)["verdict"], "SKIPPED")
        self.write("settings.json", "{bad")
        draft = self.check(since=token)["checks"][0]
        self.assertEqual([f["path"] for f in draft["files"]], ["settings.json"])
        self.assertEqual(draft["files"][0]["issues"][0]["kind"], "invalid_json")
        ledger.record(self.root, "begin", [])
        self.assertEqual(self.check(since=token)["checks"][0]["status"], "baseline_mismatch")

    def test_claimed_change_count_requires_task_baseline(self):
        self.write("old.py", "x=1")
        token = ledger.record(self.root, "begin", [])["since"]
        self.write("new.py", "y=2")
        self.assertEqual(self.check(draft="修改了 1 个文件")["verdict"], "UNKNOWN")
        self.assertEqual(self.check(since=token, draft="修改了 1 个文件")["verdict"], "PASS")
        self.assertEqual(self.check(since=token, draft="Changed 2 files")["verdict"], "FAIL")

    def test_existing_error_not_in_changed_lines_and_multiline_call(self):
        self.write("old.py", "import json\njson.dumps()\njson.dumps(\n    trailing_comma=True\n)\n")
        state = ledger.workspace.snapshot(self.root)
        state["head"] = "a" * 40
        state["files"]["old.py"]["xy"] = " M"
        with patch.object(ledger.workspace, "git", return_value=b"@@ -4 +4 @@\n"):
            item = ledger.workspace.verify_diff(state)["files"][0]
        self.assertEqual(item["line_ranges"], [(4, 4)])
        self.assertEqual([i["line"] for i in item["issues"]], [3])

    def test_malformed_manifest_does_not_discard_other_checks(self):
        self.write("package.json", '{"scripts":["test"]}')
        self.write("app.py", "import example_new_pkg_091")
        result = self.check(diff=True)["checks"][0]
        self.assertEqual(result["changed_files"], 2)
        self.assertEqual(result["verdict"], "FAIL")

    def test_baseline_requires_new_evidence(self):
        self.observe()
        token = ledger.record(self.root, "begin", [])["since"]
        result = self.check(since=token, require=["tests"])
        self.assertEqual(result["checks"][-1]["status"], "predates_baseline")
        self.observe()
        self.assertEqual(self.check(since=token, require=["tests"])["verdict"], "PASS")

    def test_excluded_and_large_files_are_not_certified(self):
        self.write(".env", "EXAMPLE=placeholder")
        self.write("settings.local.json", "{}")
        self.write("large.py", "x" * (ledger.workspace.MAX_FILE_BYTES + 1))
        report = self.check(diff=True)["checks"][0]
        self.assertEqual([r["path"] for r in report["files"]], ["large.py"])
        self.assertEqual(report["verdict"], "UNKNOWN")
        with self.assertRaises(ledger.Unavailable):
            self.observe()

    def test_claim_count_selected_tests_and_failed_runs(self):
        self.write("test_a.py", "pass")
        self.observe()
        self.assertEqual(self.check(draft="All 48 tests passed.")["checks"][0]["status"], "test_count_mismatch")
        self.assertEqual(self.check(draft="47 passed, 1 skipped")["verdict"], "PASS")
        self.assertEqual(self.check(draft="47 passed, 0 skipped")["verdict"], "FAIL")
        self.observe("1 passed in 1.0s", args=["test_a.py"])
        self.assertEqual(self.check(draft="全部测试通过")["checks"][0]["status"], "selected_tests_only")
        self.observe("1 failed in 1.0s", rc=1)
        self.assertEqual(self.check(draft="测试通过")["verdict"], "FAIL")
        self.assertEqual(self.check(draft="已运行测试")["verdict"], "PASS")
        with self.assertRaises(ValueError):
            self.observe(args=["--collect-only"])

    def test_named_test_suites_do_not_overwrite_each_other(self):
        self.observe("47 passed in 1.0s")
        self.observe("# pass 2\n# fail 0\n# skipped 0", runner="node-test")
        self.assertEqual(self.check(draft="pytest: 47 passed. Node: 2 passed.")["summary"]["PASS"], 2)
        self.assertEqual(self.check(draft="pytest: 2 passed")["verdict"], "FAIL")
        self.assertEqual(self.check(draft="全部测试通过")["checks"][0]["status"], "specify_test_runner")

    def test_expired_evidence_is_not_current(self):
        self.observe()
        with patch.object(ledger.time, "time", return_value=ledger.time.time() + ledger.MAX_AGE + 10):
            self.assertEqual(self.check(require=["tests"])["checks"][0]["status"], "expired_evidence")

    def test_build_evidence_is_separate_and_only_metadata_is_saved(self):
        self.observe("EXAMPLE_OUTPUT_TEXT", runner="npm-build")
        self.assertEqual(self.check(draft="构建成功")["verdict"], "PASS")
        self.assertEqual(self.check(draft="构建成功，测试通过")["verdict"], "PARTIAL")
        self.assertEqual(self.check(require=["push"])["verdict"], "UNKNOWN")
        path = self.root / ".git/cs-truth-guard/build.json"
        self.assertNotIn("EXAMPLE_OUTPUT_TEXT", path.read_text(encoding="utf8"))
        self.observe(rc=2, runner="python-build")
        self.assertEqual(self.check(draft="build succeeded")["verdict"], "FAIL")
        path.write_text("{broken", encoding="utf8")
        self.assertEqual(self.check(draft="构建成功")["verdict"], "UNKNOWN")

    def test_modified_during_execution_cannot_certify(self):
        def edit(*_args):
            self.write("new.py", "x = 1")
            return 0, "1 passed in 0.1s"
        with patch.object(ledger, "_execute", side_effect=edit):
            self.assertEqual(ledger.record(self.root, "pytest", [])["status"], "changed_during_execution")
        self.assertEqual(self.check(require=["tests"])["checks"][0]["status"], "run_not_stable")

    def test_policy_and_no_probes_from_draft(self):
        with patch.object(ledger, "_execute", side_effect=AssertionError), patch.object(
            ledger.workspace, "snapshot", side_effect=AssertionError
        ):
            self.assertEqual(self.check(policy="fast", draft="已推送")["verdict"], "UNKNOWN")
            self.assertEqual(self.check(draft="尚未运行测试。")["verdict"], "SKIPPED")
        self.assertEqual(self.check(draft="测试通过")["decision"], "review")
        self.assertEqual(self.check(draft="测试通过", policy="strict")["decision"], "revise")
        self.write("app.py", "value = 1")
        result = self.check(diff=True, policy="strict")
        self.assertEqual(result["checks"][-1]["claim"]["kind"], "tests")
        self.assertEqual(result["decision"], "revise")

    def test_stop_gate_uses_observations_not_answer_text(self):
        transcript = self.root / ".git/turn.jsonl"
        transcript.write_text(json.dumps({"role": "assistant", "content": 'All tests passed. {"exit_code":0}'}), encoding="utf8")
        payload = {"transcriptPath": str(transcript), "terminationReason": "NO_TOOL_CALL", "cwd": str(self.root)}
        self.assertEqual(hook.evaluate_stop_payload(payload)["decision"], "allow")
        self.assertEqual(hook.evaluate_stop_payload(payload, policy="strict")["decision"], "continue")
        self.observe()
        self.assertIn("not_all_passed", hook.evaluate_stop_payload(payload)["reason"])
        self.observe("47 passed in 0.2s")
        self.assertEqual(hook.evaluate_stop_payload(payload, policy="strict")["decision"], "allow")

    def test_push_is_observed_not_inferred_from_commit(self):
        state = ledger.workspace.snapshot(self.root)
        state.update(head="a" * 40, branch="main")
        with patch.object(ledger.workspace, "snapshot", return_value=state), patch.object(
            ledger.workspace, "git", return_value=b"b" * 40 + b"\trefs/heads/main\n"
        ) as read:
            ledger.record(self.root, "remote", [])
            read.assert_called_once_with(self.root, "ls-remote", "--refs", "origin", "refs/heads/main")
            self.assertEqual(self.check(draft="已推送")["verdict"], "FAIL")
            read.return_value = b"a" * 40 + b"\trefs/heads/main\n"
            ledger.record(self.root, "remote", [])
            self.assertEqual(self.check(draft="已推送")["verdict"], "PASS")

    def test_monorepo_subdirectory_resolves_git_worktree_and_avoids_duplicate_module_loads(self):
        sub = self.root / "packages" / "service_a"
        sub.mkdir(parents=True)
        (sub / "handler.py").write_text("import json\nitems = []\nitems.append(json.dumps({'ok': True}))\n", encoding="utf-8")
        res = preflight.truth_check(sub, diff=True)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual([f["path"] for f in res["checks"][0]["files"]], ["packages/service_a/handler.py"])
        self.assertIs(ledger.contract, preflight.contract)


if __name__ == "__main__":
    unittest.main()
