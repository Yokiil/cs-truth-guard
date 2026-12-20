"""Shared fact verdicts for the standalone verifiers. No imports from the workspace."""

from __future__ import annotations

from collections import Counter
from functools import cache, wraps
import importlib.util
from pathlib import Path
import sys
from typing import Any, Iterable

VALID = {"PASS": True, "FAIL": False, "PARTIAL": None, "UNKNOWN": None, "SKIPPED": None}


@cache
def load_script(name: str):
    """Load and cache bundled sibling scripts once across all entrypoints."""
    mod_key = f"_cs_truth_guard_{name}"
    existing = sys.modules.get(mod_key)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(mod_key, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_key] = mod
    spec.loader.exec_module(mod)
    return mod


def result(verdict: str) -> dict[str, Any]:
    return {"verdict": verdict, "valid": VALID[verdict]}


def aggregate(verdicts: Iterable[str]) -> dict[str, Any]:
    """Skipped checks are out of scope. An empty set never constitutes a pass."""
    counts = Counter(verdicts)
    if counts.keys() - VALID.keys():
        raise ValueError("Invalid verification verdict")
    if counts["FAIL"]:
        verdict = "FAIL"
    elif counts["PARTIAL"] or (counts["UNKNOWN"] and counts["PASS"]):
        verdict = "PARTIAL"
    elif counts["UNKNOWN"]:
        verdict = "UNKNOWN"
    elif counts["PASS"]:
        verdict = "PASS"
    else:
        verdict = "SKIPPED"
    return {**result(verdict), "summary": {key: counts[key] for key in VALID}}


def exit_code(report: dict[str, Any]) -> int:
    return {True: 0, False: 1, None: 2}[report["valid"]]


def by_status(*, passed: set[str], failed: set[str], skipped: tuple[str, ...] = ()):
    """Retain tool-specific status and diagnostics. Unmapped statuses are unknown."""
    def decorate(fn):
        @wraps(fn)
        def checked(*args, **kwargs):
            record = fn(*args, **kwargs)
            status = record["status"]
            if status in passed:
                verdict = "PASS"
            elif status in failed:
                verdict = "FAIL"
            elif status in skipped:
                verdict = "SKIPPED"
            else:
                verdict = "UNKNOWN"
            return {**record, **result(verdict)}
        return checked
    return decorate
