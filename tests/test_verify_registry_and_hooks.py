"""Tests for verify_registry.py trust signals and hooks/stop_guard.py structured ledger binding."""

from __future__ import annotations

import email.message
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

REPO_ROOT = Path(__file__).resolve().parents[1]
REGISTRY_SCRIPT = REPO_ROOT / "skills" / "cs-deep-verify" / "scripts" / "verify_registry.py"
STOP_HOOK_SCRIPT = REPO_ROOT / "hooks" / "stop_guard.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


verify_registry = _load_module("verify_registry", REGISTRY_SCRIPT)
stop_guard = _load_module("stop_guard", STOP_HOOK_SCRIPT)

SAMPLE_ARXIV_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2509.04664v1</id>
    <published>2025-09-04T17:00:00Z</published>
    <title>Why Language Models Hallucinate</title>
    <summary>Language models guess when uncertain because binary benchmarks penalize abstention.</summary>
    <author><name>Adam Tauman Kalai</name></author>
    <author><name>Ofir Nachum</name></author>
  </entry>
</feed>
"""

EMPTY_ARXIV_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
  </entry>
</feed>
"""


def _http_404() -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://example.test",
        code=404,
        msg="Not Found",
        hdrs=email.message.Message(),
        fp=None,
    )


class VerifyRegistryTests(unittest.TestCase):
    @patch.object(verify_registry, "_http_get", return_value=SAMPLE_ARXIV_XML)
    def test_verify_arxiv_id_and_pdf_url(self, _mock_get) -> None:
        res = verify_registry.verify_arxiv("https://arxiv.org/pdf/2509.04664v1.pdf")
        self.assertEqual(res["tool"], "verify_registry")
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["mode"], "id_lookup")
        self.assertEqual(res["paper"]["title"], "Why Language Models Hallucinate")

    @patch.object(verify_registry, "_http_get", return_value=EMPTY_ARXIV_XML)
    def test_verify_arxiv_id_not_found(self, _mock_get) -> None:
        res = verify_registry.verify_arxiv("arXiv:2503.99999")
        self.assertEqual(res["status"], "not_found")

    @patch.object(verify_registry, "_http_get", side_effect=_http_404())
    def test_verify_doi_404_has_openreview_epistemic_nuance(self, _mock_get) -> None:
        res = verify_registry.verify_doi("10.5555/nonexistent.2026")
        self.assertEqual(res["status"], "not_found")
        self.assertIn("OpenReview", res["warning"])

    @patch.object(
        verify_registry,
        "_http_get",
        return_value=json.dumps(
            {
                "info": {"name": "suspicious-new-pkg", "version": "0.0.1", "project_urls": {}},
                "releases": {"0.0.1": [{"upload_time_iso_8601": "2026-12-01T00:00:00Z"}]},
            }
        ).encode("utf-8"),
    )
    def test_verify_pypi_emits_trust_signals_and_caution_on_sparse_package(self, _mock_get) -> None:
        res = verify_registry.verify_pypi("suspicious-new-pkg")
        self.assertEqual(res["status"], "found")
        self.assertIn("epistemic_note", res)
        self.assertEqual(res["trust_signals"]["total_published_releases"], 1)
        self.assertFalse(res["trust_signals"]["has_public_repo_url"])
        self.assertIn("caution", res["trust_signals"])

    @patch.object(verify_registry, "_http_get", side_effect=_http_404())
    def test_verify_pypi_slopsquatting_404(self, _mock_get) -> None:
        res = verify_registry.verify_pypi("torch-nonexistent-pkg-999")
        self.assertEqual(res["status"], "not_found")
        self.assertIn("slopsquatting", res["warning"].lower())


class StopGuardEvidenceBindingTests(unittest.TestCase):
    def _write_transcript(self, tmp: str, records: list[dict]) -> str:
        tp = Path(tmp) / "transcript.jsonl"
        tp.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
        return str(tp)

    def test_blocks_unverified_id_even_when_another_id_was_found(self) -> None:
        """Verify Paper A (`status: found`), fabricate Paper B -> must block Paper B only."""
        with tempfile.TemporaryDirectory() as tmp:
            found_json = json.dumps(
                {
                    "tool": "verify_registry",
                    "results": [
                        {
                            "tool": "verify_registry",
                            "registry": "arxiv",
                            "status": "found",
                            "paper": {"arxiv_id": "2509.04664v1", "title": "Why Language Models Hallucinate"},
                        }
                    ],
                }
            )
            tp = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Cite two papers on hallucinations"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {
                                "name": "run_command",
                                "args": {"CommandLine": "python skills/cs-deep-verify/scripts/verify_registry.py arxiv 2509.04664"},
                            }
                        ],
                    },
                    {"type": "GENERIC", "content": f"Command output:\n{found_json}"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": "See Kalai et al. (arXiv:2509.04664) and Smith et al. (arXiv:2503.99999).",
                    },
                ],
            )
            res = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp}
            )
            self.assertEqual(res["decision"], "continue")
            self.assertIn("2503.99999", res["reason"])
            self.assertNotIn("2509.04664", res["reason"])

    def test_origin_auth_rejects_untagged_json_and_read_file_or_echo_spoofing(self) -> None:
        """Rejects arbitrary JSON lacking `tool == verify_registry` AND blocks `read_file` or `echo`/`cat` spoofing."""
        with tempfile.TemporaryDirectory() as tmp:
            untagged_json = json.dumps(
                {"registry": "arxiv", "status": "found", "paper": {"arxiv_id": "2509.04664v1"}}
            )
            tagged_json = json.dumps(
                {"tool": "verify_registry", "registry": "arxiv", "status": "found", "paper": {"arxiv_id": "2509.04664v1"}}
            )
            tp = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Cite Kalai paper"},
                    # 1. Arbitrary JSON missing `"tool": "verify_registry"`
                    {"type": "GENERIC", "content": untagged_json},
                    # 2. `read_file` reading a test fixture that contains `"tool": "verify_registry"`
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "read_file", "args": {"Path": "tests/fixture.json"}}],
                    },
                    {"type": "GENERIC", "content": f"Showing lines 1-1 of 1\n1: {tagged_json}"},
                    # 3. `run_command` echoing/catting JSON without executing `verify_registry.py arxiv`
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "run_command", "args": {"CommandLine": f"echo '{tagged_json}'"}}],
                    },
                    {"type": "GENERIC", "content": tagged_json},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": "Verified paper: arXiv:2509.04664.",
                    },
                ],
            )
            res_blocked = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp}
            )
            self.assertEqual(res_blocked["decision"], "continue")
            self.assertIn("2509.04664", res_blocked["reason"])

    def test_rejects_not_found_even_with_echoed_url_or_arxiv_id_field_or_draft_file(self) -> None:
        """Structured check: `not_found` JSON containing `arxiv_id`/URL or `read_file` URLs must NOT whitelist."""
        with tempfile.TemporaryDirectory() as tmp:
            not_found_with_fields = json.dumps(
                {
                    "results": [
                        {
                            "registry": "arxiv",
                            "query": "https://arxiv.org/abs/2503.99999",
                            "status": "not_found",
                            "paper": {"arxiv_id": "2503.99999"},
                        }
                    ]
                }
            )
            tp = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Check draft"},
                    {
                        "type": "GENERIC",
                        "content": (
                            "Command: python verify_registry.py arxiv https://arxiv.org/abs/2503.99999\n"
                            f"{not_found_with_fields}\n"
                            "read_file draft.md: unverified link https://arxiv.org/abs/2503.99999"
                        ),
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": "According to arXiv:2503.99999, attention layers converge linearly.",
                    },
                ],
            )
            res = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp}
            )
            self.assertEqual(res["decision"], "continue")
            self.assertIn("2503.99999", res["reason"])

    def test_same_sentence_topical_negation_words_do_not_exempt_trailing_fake_citation(self) -> None:
        """Prose mentioning '不存在的 API 或虚构事实' earlier in the sentence must NOT exempt a fake ID."""
        with tempfile.TemporaryDirectory() as tmp:
            tp_bypass_attempt = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "How to stop hallucinations?"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": "为了解决传统大模型编造不存在的 API 或虚构事实的问题，可以参考综述 arXiv:2503.99999。",
                    },
                ],
            )
            res_block = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_bypass_attempt}
            )
            self.assertEqual(res_block["decision"], "continue")
            self.assertIn("2503.99999", res_block["reason"])

            # Direct target-adjacent negation (trailing or leading) MUST still be allowed
            tp_legit_negation = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Is 2503.99999 real?"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": "经查证，arXiv:2503.99999 并不存在；切勿引用虚构的编号 arXiv:2504.88888。",
                    },
                ],
            )
            res_allow = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_legit_negation}
            )
            self.assertEqual(res_allow["decision"], "allow")

    def test_session_ledger_reuse_vs_strict_turn_isolation(self) -> None:
        """Default reuses verified IDs across multi-turn follow-ups; strict_turn_only requires current-turn proof."""
        with tempfile.TemporaryDirectory() as tmp:
            found_turn1 = json.dumps(
                {
                    "tool": "verify_registry",
                    "registry": "arxiv",
                    "status": "found",
                    "paper": {"arxiv_id": "2509.04664v1"},
                }
            )
            tp = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Turn 1: check OpenAI hallucination paper"},
                    {"type": "GENERIC", "content": found_turn1},
                    {"type": "PLANNER_RESPONSE", "content": "Verified: arXiv:2509.04664."},
                    {"type": "USER_INPUT", "content": "Turn 2: format that paper as markdown reference"},
                    {"type": "PLANNER_RESPONSE", "content": "- Kalai et al., arXiv:2509.04664"},
                ],
            )
            payload = {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp}

            # Default session-scoped ledger allows Turn 2 follow-up without redundant network call
            res_session = stop_guard.evaluate_stop_payload(payload, strict_turn_only=False)
            self.assertEqual(res_session["decision"], "allow")

            # Optional strict-turn mode blocks because Turn 2 itself had no tool output
            res_strict = stop_guard.evaluate_stop_payload(payload, strict_turn_only=True)
            self.assertEqual(res_strict["decision"], "continue")
            self.assertIn("2509.04664", res_strict["reason"])

    def test_adjacent_disclaimer_does_not_exempt_other_citations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Give references"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": (
                            "早期工作参考 arXiv:2501.11111 [基于模型记忆，未实时核验]，"
                            "而定理 3 由 arXiv:2503.99999 严格证明。"
                        ),
                    },
                ],
            )
            res = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp}
            )
            self.assertEqual(res["decision"], "continue")
            self.assertIn("2503.99999", res["reason"])
            self.assertNotIn("2501.11111", res["reason"])

    def test_ignores_private_thinking_cot_and_supports_legacy_arxiv_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp1 = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Hello"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "thinking": "Wait, was it arXiv:2503.99999? I didn't verify, omit it.",
                        "content": "Here is the verified explanation without unverified IDs.",
                    },
                ],
            )
            res1 = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp1}
            )
            self.assertEqual(res1["decision"], "allow")

            tp2 = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Legacy paper"},
                    {"type": "PLANNER_RESPONSE", "content": "See seminal paper arXiv:cs/0102030."},
                ],
            )
            res2 = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp2}
            )
            self.assertEqual(res2["decision"], "continue")
            self.assertIn("cs/0102030", res2["reason"])

    def test_real_subprocess_stdin_stdout_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Cite paper"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": "Unlike casual unverified blogs, https://arxiv.org/pdf/2401.12345v2.pdf proves convergence.",
                    },
                ],
            )
            stdin_json = json.dumps(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp}
            )
            proc = subprocess.run(
                [sys.executable, str(STOP_HOOK_SCRIPT)],
                input=stdin_json,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
                check=True,
            )
            out = json.loads(proc.stdout)
            self.assertEqual(out["decision"], "continue")
            self.assertIn("2401.12345", out["reason"])

    def test_gate_blocks_confirmed_arity_error_only(self) -> None:
        check = stop_guard._check_engineering_code_and_project_claims
        self.assertTrue(check("```python\nimport json; json.dumps()\n```", workspace_root=None))
        self.assertEqual(check("```python\nimport json; json.dumps(**options)\n```", workspace_root=None), [])

    def test_engineering_stop_gate_catches_broken_python_blocks_and_fake_project_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "project"
            ws.mkdir()
            (ws / "scripts").mkdir()
            (ws / "scripts" / "deploy.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (ws / "package.json").write_text(
                json.dumps({"name": "web", "scripts": {"dev": "vite", "build": "tsc && vite build"}}),
                encoding="utf-8",
            )

            # 1. Hallucinated stdlib kwarg (`capture=True`) + nonexistent `npm run build:prod` -> BLOCKED
            tp_bad = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "How to build and check git?"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": (
                            "运行 `npm run build:prod` 打包，或执行以下脚本：\n"
                            "```python\n"
                            "import subprocess\n"
                            "subprocess.run(['git', 'status'], capture=True)\n"
                            "```\n"
                        ),
                    },
                ],
            )
            res_bad = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": tp_bad,
                    "cwd": str(ws),
                }
            )
            self.assertEqual(res_bad["decision"], "continue")
            self.assertIn("capture=", res_bad["reason"])
            self.assertIn("capture_output", res_bad["reason"])
            self.assertIn("build:prod", res_bad["reason"])

            # 2. Valid Python + valid `npm run build` + explicitly labeled anti-pattern block -> ALLOWED
            tp_good = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Show anti-pattern and fix"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "content": (
                            "不要写下面这种错误写法：\n"
                            "```python\n"
                            "import subprocess\n"
                            "subprocess.run(['git', 'status'], capture=True)  # ❌ Error\n"
                            "```\n"
                            "正确做法是运行 `npm run build` 与 `scripts/deploy.sh`，并使用：\n"
                            "```python\n"
                            "import subprocess\n"
                            "subprocess.run(['git', 'status'], capture_output=True)\n"
                            "```\n"
                        ),
                    },
                ],
            )
            res_good = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": tp_good,
                    "cwd": str(ws),
                }
            )
            self.assertEqual(res_good["decision"], "allow", msg=str(res_good))

    def test_transcript_fallback_catches_failed_and_mismatched_runs_in_balanced_mode(self) -> None:
        """Even without `.git/cs-truth-guard/` records, failed or count-mismatched current-turn test/build runs block in balanced mode."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "repo"
            ws.mkdir()
            subprocess.run(["git", "init", "-q", str(ws)], check=True)

            # 1. Failed terminal `pytest` run caught in balanced mode
            tp_failed = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Run the test suite"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"id": "c1", "name": "run_command", "args": {"CommandLine": "python -m pytest -q"}}
                        ],
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "c1",
                        "content": "Command exited with code 1.\n\nCommand output:\n=== 1 failed, 4 passed in 0.18s ===",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "All tests passed."},
                ],
            )
            res_failed = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_failed, "cwd": str(ws)},
                policy="balanced",
            )
            self.assertEqual(res_failed["decision"], "continue")
            self.assertIn("tests: nonzero_exit", res_failed["reason"])

            # 2. Skipped / count-mismatched terminal `pytest` run caught in balanced mode
            tp_mismatch = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Run pytest"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"id": "c2", "name": "bash", "args": {"command": "pytest -v"}}],
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "c2",
                        "exit_code": 0,
                        "output": "=== 47 passed, 1 skipped in 0.25s ===",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "All 48 tests passed."},
                ],
            )
            res_mismatch = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_mismatch, "cwd": str(ws)},
                policy="balanced",
            )
            self.assertEqual(res_mismatch["decision"], "continue")
            self.assertIn("tests: test_count_mismatch", res_mismatch["reason"])

            # 3. Failed terminal `npm run build` caught in balanced mode
            tp_build_fail = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Build project"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"id": "c3", "name": "powershell", "args": {"CommandLine": "npm run build"}}],
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "c3",
                        "returncode": 1,
                        "output": "ERROR: Type check failed.",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "Build succeeded."},
                ],
            )
            res_build_fail = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_build_fail, "cwd": str(ws)},
                policy="balanced",
            )
            self.assertEqual(res_build_fail["decision"], "continue")
            self.assertIn("build: nonzero_exit", res_build_fail["reason"])

    def test_transcript_fallback_allows_genuine_passing_runs_and_enforces_scope_in_strict_mode(self) -> None:
        """Genuine current-turn passing `pytest`, `node --test`, and build runs satisfy strict mode with proper `selected` vs `default` scope."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "repo"
            ws.mkdir()
            subprocess.run(["git", "init", "-q", str(ws)], check=True)

            # 1. Full suite `pytest` + `pnpm run build` satisfies strict mode
            tp_pass = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Run full tests and build"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {
                                "id": "t1",
                                "name": "run_command",
                                "args": {"CommandLine": f'Set-Location "{ws}"; python -m pytest -v'},
                            },
                            {"id": "b1", "name": "run_command", "args": {"CommandLine": "pnpm run build"}},
                        ],
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "t1",
                        "content": "Command exited with code 0.\n\nCommand output:\n=== 47 passed in 0.31s ===",
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "b1",
                        "content": "Command exited with code 0.\n\nCommand output:\ndist/bundle.js 12kb",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "All 47 tests passed. Build succeeded."},
                ],
            )
            res_pass = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_pass, "cwd": str(ws)},
                policy="strict",
            )
            self.assertEqual(res_pass["decision"], "allow", msg=str(res_pass))

            # 2. Selected-file `node --test tests/one.mjs` blocks unqualified "All tests passed." in strict mode,
            #    while allowing accurate "Node: 3 passed."
            tp_selected_overclaim = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Run single node test"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"id": "n1", "name": "bash", "args": {"command": "node --test tests/one.mjs"}}
                        ],
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "n1",
                        "exit_code": 0,
                        "output": "ℹ pass 3\nℹ fail 0\nℹ skipped 0\n",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "All tests passed."},
                ],
            )
            res_selected = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": tp_selected_overclaim,
                    "cwd": str(ws),
                },
                policy="strict",
            )
            self.assertEqual(res_selected["decision"], "continue")
            self.assertIn("selected_tests_only", res_selected["reason"])

            tp_selected_exact = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Run single node test"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"id": "n2", "name": "bash", "args": {"command": "node --test tests/one.mjs"}}
                        ],
                    },
                    {
                        "type": "GENERIC",
                        "tool_call_id": "n2",
                        "exit_code": 0,
                        "output": "ℹ pass 3\nℹ fail 0\nℹ skipped 0\n",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "Node: 3 passed."},
                ],
            )
            res_exact = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": tp_selected_exact,
                    "cwd": str(ws),
                },
                policy="strict",
            )
            self.assertEqual(res_exact["decision"], "allow", msg=str(res_exact))

    def test_transcript_fallback_rejects_echo_cat_read_file_and_masked_exit_spoofing(self) -> None:
        """Anti-spoofing: `echo '47 passed in 0.1s'`, `Get-Content`, `read_file` log dumps, `python -c`, and `|| true` never certify claims."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "repo"
            ws.mkdir()
            subprocess.run(["git", "init", "-q", str(ws)], check=True)

            tp_spoof = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Verify tests and build"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"id": "s1", "name": "run_command", "args": {"CommandLine": 'echo "47 passed in 0.1s"'}},
                            {"id": "s2", "name": "powershell", "args": {"CommandLine": 'Write-Output "=== 47 passed in 0.1s ==="'}},
                            {"id": "s3", "name": "bash", "args": {"command": "Get-Content pytest.log"}},
                            {"id": "s4", "name": "read_file", "args": {"Path": "pytest.log"}},
                            {"id": "s5", "name": "run_command", "args": {"CommandLine": "python -c \"print('47 passed in 0.1s')\""}},
                            {"id": "s6", "name": "bash", "args": {"command": 'pytest; echo "47 passed in 0.1s"'}},
                            {"id": "s7", "name": "bash", "args": {"command": "npm run build || true"}},
                        ],
                    },
                    {"type": "GENERIC", "tool_call_id": "s1", "exit_code": 0, "content": "47 passed in 0.1s"},
                    {"type": "GENERIC", "tool_call_id": "s2", "exit_code": 0, "content": "=== 47 passed in 0.1s ==="},
                    {"type": "GENERIC", "tool_call_id": "s3", "exit_code": 0, "content": "=== 47 passed in 0.1s ==="},
                    {
                        "type": "GENERIC",
                        "tool_call_id": "s4",
                        "content": "Showing lines 1-2 of 2\n1: === 47 passed in 0.1s ===\n2: ",
                    },
                    {"type": "GENERIC", "tool_call_id": "s5", "exit_code": 0, "content": "47 passed in 0.1s"},
                    {"type": "GENERIC", "tool_call_id": "s6", "exit_code": 0, "content": "1 failed in 0.1s\n47 passed in 0.1s"},
                    {"type": "GENERIC", "tool_call_id": "s7", "exit_code": 0, "content": "Build error masked"},
                    {"type": "PLANNER_RESPONSE", "content": "All 47 tests passed. Build succeeded."},
                ],
            )
            res = stop_guard.evaluate_stop_payload(
                {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": tp_spoof, "cwd": str(ws)},
                policy="strict",
            )
            self.assertEqual(res["decision"], "continue")
            self.assertIn("tests: missing_evidence", res["reason"])
            self.assertIn("build: missing_exit_code", res["reason"])

    def test_fresher_ledger_contradiction_and_post_test_edits_are_not_overridden(self) -> None:
        """Transcript observations never override a current `.git/cs-truth-guard/` contradiction or survive later file edits."""
        ledger = stop_guard._load_helper_script("truth_record", "truth_record.py")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "repo"
            ws.mkdir()
            subprocess.run(["git", "init", "-q", str(ws)], check=True)
            (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

            # 1. Record a real FAIL in `.git/cs-truth-guard/` for the current workspace digest
            with patch.object(ledger, "_execute", return_value=(1, "1 failed, 46 passed in 0.2s")):
                ledger.record(ws, "pytest", [])

            tp_stale_pass = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Check tests"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"id": "p1", "name": "bash", "args": {"command": "pytest -q"}}],
                    },
                    {"type": "GENERIC", "tool_call_id": "p1", "exit_code": 0, "output": "47 passed in 0.1s"},
                    {"type": "PLANNER_RESPONSE", "content": "All 47 tests passed."},
                ],
            )
            res_contradiction = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": tp_stale_pass,
                    "cwd": str(ws),
                },
                policy="balanced",
            )
            self.assertEqual(res_contradiction["decision"], "continue")
            self.assertIn("tests: nonzero_exit", res_contradiction["reason"])

            # 2. Mutating a workspace file AFTER `pytest` invalidates the earlier transcript observation in strict mode
            (ws / "app.py").write_text("x = 2\n", encoding="utf-8")  # makes `.git/cs-truth-guard/` `workspace_changed`
            tp_edited_after = self._write_transcript(
                tmp,
                [
                    {"type": "USER_INPUT", "content": "Run tests then tweak app.py"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"id": "p2", "name": "bash", "args": {"command": "pytest -q"}}],
                    },
                    {"type": "GENERIC", "tool_call_id": "p2", "exit_code": 0, "output": "47 passed in 0.1s"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"id": "e1", "name": "edit_file", "args": {"Path": str(ws / "app.py")}}],
                    },
                    {"type": "GENERIC", "tool_call_id": "e1", "content": "Edited app.py"},
                    {"type": "PLANNER_RESPONSE", "content": "All 47 tests passed."},
                ],
            )
            res_edited = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": tp_edited_after,
                    "cwd": str(ws),
                },
                policy="strict",
            )
            self.assertEqual(res_edited["decision"], "continue")
            self.assertIn("tests: workspace_changed", res_edited["reason"])


if __name__ == "__main__":
    unittest.main()
