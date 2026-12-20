#!/usr/bin/env python3
"""Explicit execution recorder. Only this CLI runs tests/builds or requests a remote observation."""

from __future__ import annotations

import argparse
from collections import deque
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

_contract_key = "_cs_truth_guard_truth_contract"
if _contract_key in sys.modules:
    contract = sys.modules[_contract_key]
else:
    _cspec = importlib.util.spec_from_file_location(_contract_key, Path(__file__).with_name("truth_contract.py"))
    assert _cspec and _cspec.loader
    contract = importlib.util.module_from_spec(_cspec)
    sys.modules[_contract_key] = contract
    _cspec.loader.exec_module(contract)

workspace = contract.load_script("verify_diff")
Unavailable = workspace.Unavailable
MAX_AGE = 24 * 3600
RUNNERS = {"pytest": "tests", "node-test": "tests", "npm-build": "build", "python-build": "build", "remote": "push"}


def _save(state: dict, key: str, record: dict) -> None:
    directory = state["store"]
    if directory.resolve() != directory:
        raise Unavailable("invalid_ledger_directory")
    directory.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as file:
        json.dump(record, file, ensure_ascii=False)
    os.replace(file.name, directory / f"{key}.json")


def _load(state: dict, key: str, *, runner: str | None = None) -> dict:
    filename = f"{key}-{runner}" if runner else key
    path = state["store"] / f"{filename}.json"
    if not path.exists():
        raise Unavailable("missing_evidence")
    if path.resolve() != path or path.stat().st_size > 512 * 1024:
        raise Unavailable("invalid_evidence")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1 or data.get("kind") != key:
            raise Unavailable("invalid_evidence")
        if runner and data.get("runner") != runner:
            raise Unavailable("different_test_runner")
        if key != "begin" and (RUNNERS.get(data.get("runner")) != key or not isinstance(data.get("scope"), str)):
            raise Unavailable("invalid_evidence")
        if data.get("workspace") != state["workspace"] or data.get("head") != state["head"]:
            raise Unavailable("workspace_or_revision_changed")
        if not 0 <= time.time() - data["started"] <= MAX_AGE:
            raise Unavailable("expired_evidence")
        return data
    except (ValueError, KeyError, TypeError) as exc:
        raise Unavailable("invalid_evidence") from exc


def baseline(state: dict, token: str) -> dict:
    record = _load(state, "begin")
    if record.get("id") != token or not isinstance(record.get("files"), dict):
        raise Unavailable("baseline_mismatch")
    return record


def test_counts(runner: str, tail: str) -> dict[str, int]:
    """Use the final runner summary, not arbitrary progress lines or draft text."""
    tail = re.sub(r"\x1b\[[0-9;]*m", "", tail)
    if runner == "pytest":
        for line in reversed(tail.splitlines()):
            if re.search(r"\bin [\d.]+s(?: |$)", line):
                values = re.findall(r"\b(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected)\b", line)
                if values:
                    return {"error" if name == "errors" else name: int(count) for count, name in values}
    if runner == "node-test":
        names = {"pass": "passed", "fail": "failed", "skipped": "skipped", "cancelled": "cancelled", "todo": "todo"}
        return {names[key]: int(n) for key, n in re.findall(r"(?m)^[#ℹ]\s+(pass|fail|skipped|cancelled|todo)\s+(\d+)\s*$", tail)}
    return {}


def _command(root: Path, runner: str, args: list[str]) -> tuple[list[str], str]:
    if runner in ("npm-build", "python-build"):
        if args:
            raise ValueError("Build runners do not accept arguments")
        if runner == "npm-build":
            return [shutil.which("npm") or "npm", "run", "build"], "default"
        return [sys.executable, "-m", "build"], "default"
    cmd = [sys.executable, "-m", "pytest"] if runner == "pytest" else ["node", "--test"]
    scope = "default"
    for arg in args:
        if runner == "pytest" and arg in ("-q", "-v", "-rs", "--tb=short", "--tb=no"):
            continue
        candidate = (root / arg.split("::", 1)[0]).resolve()
        if arg.startswith("-") or not candidate.is_relative_to(root) or not candidate.exists():
            raise ValueError("Only workspace test paths and supported pytest display flags are accepted")
        scope = "selected"
    return [*cmd, *args], scope


def _execute(root: Path, cmd: list[str]) -> tuple[int, str]:
    # Stream to the caller. Never store output, argv, or environment variables in the ledger.
    tail: deque[str] = deque(maxlen=32)
    with subprocess.Popen(cmd, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as child:
        assert child.stdout is not None
        for line in child.stdout:
            sys.stderr.write(line)
            tail.append(line[-2048:])
        return child.wait(), "".join(tail)


def record(root: Path, runner: str, args: list[str]) -> dict:
    state = workspace.snapshot(root)
    if not state["complete"]:
        raise Unavailable("incomplete_workspace_snapshot")
    kind = "begin" if runner == "begin" else RUNNERS[runner]
    event = {"version": 1, "id": uuid.uuid4().hex, "kind": kind, "started": time.time(),
             "workspace": state["workspace"], "head": state["head"], "digest": state["digest"]}
    if runner == "begin":
        if args:
            raise ValueError("begin takes no extra arguments")
        _save(state, kind, {**event, "files": state["files"]})
        return {"status": "baseline_created", "since": event["id"], "existing_changes": len(state["files"])}
    if runner == "remote":
        if args or not state["branch"] or not state["head"]:
            raise ValueError("remote requires a local branch with a commit and no extra arguments")
        scope = "origin_same_branch"
    else:
        cmd, scope = _command(state["root"], runner, args)
    event.update(runner=runner, scope=scope, status="pending")
    _save(state, kind, event)
    if kind == "tests":
        _save(state, f"tests-{runner}", event)
    if runner == "remote":
        # Read only; never push, fetch, commit, or trust a local tracking ref as remote proof.
        ref = "refs/heads/" + state["branch"]
        output = workspace.git(state["root"], "ls-remote", "--refs", "origin", ref)
        remote = next((line.split(b"\t")[0].decode() for line in output.splitlines() if line.endswith(b"\t" + ref.encode())), "")
        event.update(exit_code=0, remote_head=remote)
    else:
        rc, output = _execute(state["root"], cmd)
        event.update(exit_code=rc, counts=test_counts(runner, output))
    after = workspace.snapshot(root)
    stable = after["complete"] and state["digest"] == after["digest"]
    event.update(status="recorded" if stable else "changed_during_execution", finished=time.time())
    # A slower run must not replace the record of a newer run.
    if kind == "tests" and _load(state, kind, runner=runner).get("id") == event["id"]:
        _save(state, f"tests-{runner}", event)
    if _load(state, kind).get("id") != event["id"]:
        raise Unavailable("superseded_run")
    _save(state, kind, event)
    return event


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("runner", choices=["begin", *RUNNERS])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    opts = parser.parse_args(argv)
    try:
        event = record(opts.root, opts.runner, opts.args)
    except (Unavailable, OSError, ValueError) as exc:
        print(json.dumps({"status": "record_unavailable", "reason": str(exc) if not isinstance(exc, OSError) else "io_error"}))
        return 2
    print(json.dumps(event, ensure_ascii=False))
    if event.get("exit_code") or (opts.runner == "remote" and event["remote_head"] != event["head"]):
        return 1
    return 2 if event["status"] == "changed_during_execution" else 0


if __name__ == "__main__":
    raise SystemExit(main())
