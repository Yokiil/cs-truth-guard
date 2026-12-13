"""Shared fact verdicts for the standalone verifiers. No imports from the workspace."""

from __future__ import annotations

from collections import Counter
from functools import wraps
from typing import Any, Iterable

VALID = {"PASS": True, "FAIL": False, "PARTIAL": None, "UNKNOWN": None, "SKIPPED": None}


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
