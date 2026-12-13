#!/usr/bin/env python3
"""Offline preflight regression suite. No live model, package registry or real command probes."""

from __future__ import annotations

from collections import Counter
import importlib.util
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ENTRY = HERE.parent / "skills" / "cs-deep-verify" / "scripts" / "truth_check.py"
SUITE = HERE / "engineering_cases.json"


def run_suite() -> dict:
    spec = importlib.util.spec_from_file_location("truth_check", ENTRY)
    assert spec and spec.loader
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    cases = json.loads(SUITE.read_text(encoding="utf-8"))
    if len(cases) != len({c["id"] for c in cases}):
        raise ValueError("Repeated case id")
    benign = sum(bool(c.get("benign")) for c in cases)
    false_positives = []
    mismatches = []
    actual = Counter()
    cli = tool._script("verify_cli_flags")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "api").mkdir()
        (root / "src/app.py").write_text("pass\n", encoding="utf-8")
        (root / "package.json").write_text('{"scripts":{"test":"echo ok"},"dependencies":{"zod":"*"}}', encoding="utf-8")
        (root / "requirements.txt").write_text("PyYAML>=6\n", encoding="utf-8")
        (root / "Makefile").write_text("lint:\n\techo lint\n", encoding="utf-8")
        for case in cases:
            request = case["request"]
            if request.get("registry_checks"):
                raise ValueError("Network probes are not part of this suite")
            with patch.object(cli.shutil, "which", return_value="git"), patch.object(
                cli, "_collect_cli_help_text", return_value=case.get("help", "-s --short -b --branch")
            ):
                result = tool.truth_check(root, **request)
            verdict = result["verdict"]
            actual[verdict] += 1
            if case.get("benign") and verdict == "FAIL":
                false_positives.append(case["id"])
            diagnostics = {c["status"] for c in result["checks"]}
            diagnostics.update(item.get("kind") or item.get("reason") for c in result["checks"]
                               for key in ("issues", "warnings", "unresolved") for item in c.get(key, []))
            if verdict != case["expected"] or ("diagnostic" in case and case["diagnostic"] not in diagnostics):
                mismatches.append({"id": case["id"], "expected": case["expected"], "actual": verdict,
                                   "diagnostic": case.get("diagnostic"), "observed": sorted(filter(None, diagnostics))})
    return {"total": len(cases), "matched": len(cases) - len(mismatches), "verdicts": dict(actual),
            "benign": benign, "false_positives": false_positives, "false_positive_rate": len(false_positives) / benign,
            "mismatches": mismatches}


if __name__ == "__main__":
    report = run_suite()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(int(report["total"] < 50 or report["false_positive_rate"] >= 0.05 or bool(report["mismatches"])))
