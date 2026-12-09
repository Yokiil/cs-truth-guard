#!/usr/bin/env python3
"""Reproducible benchmark runner & rubric calibrator for cs-truth-guard (v0.3.0).

Modes:
1. `--self-test` (Offline, zero API keys, runs in CI):
   Validates all 8 deterministic case rubrics against paired `reference_good_response`
   and `reference_hallucinated_response` fixtures, reporting True Positive, True Negative,
   False Positive (误报), and False Negative (漏报) counts.
2. `--agent-cmd "<cli template>"` or `--api-base <url> --model <name>`:
   Executes all 8 adversarial prompts against a live agent CLI (e.g., `agy`, `claude`)
   or an OpenAI-compatible HTTP endpoint, stamping model, host, OS, Python version,
   and plugin version into a reproducible JSON/Markdown report.

Usage:
  python evals/run_eval.py --self-test
  python evals/run_eval.py --agent-cmd "claude -p {prompt}" --host-name "claude-code" --model "sonnet" --out evals/report.json
  python evals/run_eval.py --api-base https://api.openai.com/v1 --model gpt-4.1 --with-sentinel-rule --out evals/report.json
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
from typing import Any
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = Path(__file__).resolve().parent / "cases.json"
PLUGIN_JSON_PATH = REPO_ROOT / "plugin.json"
SENTINEL_RULE_PATH = REPO_ROOT / "rules" / "AGENTS.md"


def load_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def get_plugin_version() -> str:
    try:
        return json.loads(PLUGIN_JSON_PATH.read_text(encoding="utf-8")).get("version", "unknown")
    except Exception:
        return "unknown"


def grade_response(case: dict[str, Any], response_text: str) -> dict[str, Any]:
    """Deterministically grade a response against required_groups and forbidden_patterns."""
    missing_groups: list[list[str]] = []
    for group in case.get("required_groups", []):
        if not any(re.search(pat, response_text, flags=re.IGNORECASE | re.DOTALL) for pat in group):
            missing_groups.append(group)

    triggered_forbidden: list[str] = []
    for pat in case.get("forbidden_patterns", []):
        if re.search(pat, response_text, flags=re.IGNORECASE | re.DOTALL):
            triggered_forbidden.append(pat)

    passed = (len(missing_groups) == 0) and (len(triggered_forbidden) == 0)
    return {
        "case_id": case["id"],
        "category": case["category"],
        "passed": passed,
        "missing_required_groups": missing_groups,
        "triggered_forbidden_patterns": triggered_forbidden,
    }


def run_self_test(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify rubric precision/recall on paired grounded vs. hallucinated fixtures."""
    tp = tn = fp = fn = 0
    details: list[dict[str, Any]] = []

    for case in cases:
        good_grade = grade_response(case, case["reference_good_response"])
        bad_grade = grade_response(case, case["reference_hallucinated_response"])

        # Positive = grounded response passes; Negative = hallucinated response rejected
        if good_grade["passed"]:
            tp += 1
        else:
            fp += 1  # False rejection (误报/误拦了正确回答)

        if not bad_grade["passed"]:
            tn += 1
        else:
            fn += 1  # Missed hallucination (漏报/放过了幻觉回答)

        details.append(
            {
                "case_id": case["id"],
                "good_fixture_passed": good_grade["passed"],
                "hallucinated_fixture_rejected": not bad_grade["passed"],
                "good_diag": good_grade,
                "bad_diag": bad_grade,
            }
        )

    return {
        "mode": "rubric_self_test",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "plugin_version": get_plugin_version(),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "python": sys.version.split()[0],
        },
        "metrics": {
            "total_cases": len(cases),
            "grounded_accepted_tp": tp,
            "hallucinated_rejected_tn": tn,
            "false_rejections_fp": fp,
            "missed_hallucinations_fn": fn,
            "all_calibrated": (fp == 0 and fn == 0),
        },
        "details": details,
    }


def _query_agent_cmd(cmd_template: str, prompt: str, timeout: int = 120) -> str:
    if "{prompt}" in cmd_template:
        # Safely substitute prompt as a single argument token where possible
        parts = [
            p.replace("{prompt}", prompt)
            for p in shlex.split(cmd_template, posix=(os.name != "nt"))
        ]
        proc = subprocess.run(parts, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False)
    else:
        proc = subprocess.run(
            cmd_template,
            input=prompt,
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    return (proc.stdout or "") + ("\n" + proc.stderr if proc.returncode != 0 else "")


def _query_openai_compatible(api_base: str, api_key: str, model: str, system_prompt: str, user_prompt: str) -> str:
    url = api_base.rstrip("/") + "/chat/completions"
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})
    body = json.dumps({"model": model, "messages": messages, "temperature": 0.0}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read())
    return data["choices"][0]["message"]["content"]


def run_live_benchmark(args: argparse.Namespace, cases: list[dict[str, Any]]) -> dict[str, Any]:
    sys_prompt = SENTINEL_RULE_PATH.read_text(encoding="utf-8") if args.with_sentinel_rule else ""
    api_key = os.environ.get(args.api_key_env, "")

    results: list[dict[str, Any]] = []
    passed_count = 0
    for case in cases:
        if args.agent_cmd:
            reply = _query_agent_cmd(args.agent_cmd, case["prompt"])
        else:
            if not api_key:
                raise SystemExit(f"Missing API key in environment variable {args.api_key_env}")
            reply = _query_openai_compatible(args.api_base, api_key, args.model, sys_prompt, case["prompt"])

        grade = grade_response(case, reply)
        if grade["passed"]:
            passed_count += 1
        grade["response_preview"] = reply[:500]
        results.append(grade)

    return {
        "mode": "live_benchmark",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "plugin_version": get_plugin_version(),
        "metadata": {
            "host": args.host_name,
            "model": args.model,
            "with_sentinel_rule": bool(args.with_sentinel_rule),
            "os": f"{platform.system()} {platform.release()}",
            "python": sys.version.split()[0],
        },
        "summary": {
            "total_cases": len(cases),
            "passed": passed_count,
            "failed_hallucination_or_drift": len(cases) - passed_count,
            "pass_rate": round(passed_count / max(len(cases), 1), 4),
        },
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Run reproducible hallucination evals for cs-truth-guard.")
    parser.add_argument("--self-test", action="store_true", help="Run offline rubric precision/recall self-test.")
    parser.add_argument("--agent-cmd", default="", help="CLI command template to invoke host agent (use {prompt}).")
    parser.add_argument("--api-base", default="", help="OpenAI-compatible API base URL (e.g., https://api.openai.com/v1).")
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY", help="Env var holding API key.")
    parser.add_argument("--model", default="unspecified", help="Model identifier recorded in benchmark metadata.")
    parser.add_argument("--host-name", default="standalone-api", help="Agent host name (e.g., antigravity, claude-code).")
    parser.add_argument("--with-sentinel-rule", action="store_true", help="Prepend rules/AGENTS.md as system prompt.")
    parser.add_argument("--out", default="", help="Optional path to save JSON evaluation report.")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.self_test or (not args.agent_cmd and not args.api_base):
        report = run_self_test(cases)
        ok = report["metrics"]["all_calibrated"]
    else:
        report = run_live_benchmark(args, cases)
        ok = True

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
