#!/usr/bin/env python3
"""Read the final worktree, including staged and new files. No checkout or candidate execution."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

_contract_key = "_cs_truth_guard_truth_contract"
if _contract_key in sys.modules:
    contract = sys.modules[_contract_key]
else:
    _cspec = importlib.util.spec_from_file_location(_contract_key, Path(__file__).with_name("truth_contract.py"))
    assert _cspec and _cspec.loader
    contract = importlib.util.module_from_spec(_cspec)
    sys.modules[_contract_key] = contract
    _cspec.loader.exec_module(contract)

project = contract.load_script("verify_project")
MAX_FILES = 200
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024


class Unavailable(Exception):
    """A bounded, non-sensitive reason why we cannot certify this workspace."""


def git(root: Path, *args: str, optional: bool = False) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(root), *args],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable("git_unavailable") from exc
    if proc.returncode and not (optional and proc.returncode == 1):
        raise Unavailable("git_read_failed")
    return proc.stdout


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(root: Path) -> dict[str, Any]:
    """HEAD + index entries + contents of non-ignored changes. Never persist source bytes."""
    probe_dir = root.resolve()
    if not probe_dir.is_dir():
        raise Unavailable("git_root_required")
    if (probe_dir / ".git").exists():
        repo_root = probe_dir
    else:
        try:
            top_raw = git(probe_dir, "rev-parse", "--show-toplevel").decode("utf-8", errors="replace").strip()
        except Unavailable as exc:
            raise Unavailable("git_root_required") from exc
        if not top_raw:
            raise Unavailable("git_root_required")
        repo_root = Path(top_raw).resolve()
    root = repo_root
    git_dir_raw = Path(git(root, "rev-parse", "--git-dir").decode("utf-8", errors="replace").strip())
    git_dir = (git_dir_raw if git_dir_raw.is_absolute() else (root / git_dir_raw)).resolve()
    head = git(root, "rev-parse", "--verify", "--quiet", "HEAD", optional=True).decode().strip()
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", optional=True).decode().strip()
    raw = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    files = {}
    contents = {}
    excluded = 0
    total = 0
    complete = True
    for item in raw.split(b"\0"):
        if not item:
            continue
        xy, name = item[:2].decode(), item[3:].decode()
        if project._is_sensitive_or_ignored_rel_path(name):
            excluded += 1
            continue
        if len(files) >= MAX_FILES:
            raise Unavailable("too_many_changes")
        path = root / name
        entry = files[name] = {"xy": xy}
        if "U" in xy or xy in {"AA", "DD"}:
            entry["reason"] = "merge_conflict"
        elif path.is_symlink() or path.resolve() != path or not path.resolve().is_relative_to(root):
            entry["reason"] = "indirect_path"
        elif not path.exists():
            entry["deleted"] = True
        elif not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            entry["reason"] = "unsupported_or_large_file"
        else:
            with path.open("rb") as stream:
                data = stream.read(MAX_FILE_BYTES + 1)
            total += len(data)
            if total > MAX_TOTAL_BYTES or len(data) > MAX_FILE_BYTES:
                raise Unavailable("snapshot_budget_exceeded")
            contents[name] = data
            entry["sha256"] = digest(data)
        if "reason" in entry:
            complete = False
    index = digest(git(root, "ls-files", "--stage", "-z"))
    identity = digest(str(root).encode())
    fingerprint = digest(json.dumps([identity, head, branch, index, files], sort_keys=True).encode())
    return {"root": root, "store": git_dir / "cs-truth-guard", "workspace": identity, "head": head,
            "branch": branch, "digest": fingerprint, "files": files, "contents": contents,
            "complete": complete, "excluded": excluded}


def _ranges(state: dict, name: str, entry: dict) -> list[tuple[int, int]]:
    if not state["head"] or entry["xy"] in {"??", "A ", "AM"}:
        return [(1, len(state["contents"][name].splitlines()))]
    patch = git(state["root"], "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color",
                "--unified=0", state["head"], "--", name)
    return [(int(start), int(start) + int(n or 1) - 1)
            for start, n in re.findall(rb"^@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", patch, re.M) if n != b"0"]


def _python(state: dict, name: str, text: str, spans: list[tuple[int, int]]) -> dict:
    snippet = contract.load_script("verify_snippet")
    root = state["root"]
    result = snippet.verify_python_code(text, pure_static=True, cwd=root, sibling_envs=[])
    if result["status"] == "syntax_error":
        error = result["syntax_error"]
        return {**contract.result("FAIL"), "issues": [{"kind": "syntax_error", "line": error["line"]}]}
    # Parse the whole module for alias context, but report only changed call/import sites.
    nodes = list(ast.walk(ast.parse(text)))
    touched = set()
    imports = set()
    for node in nodes:
        if not isinstance(node, (ast.Call, ast.Attribute, ast.Import, ast.ImportFrom)):
            continue
        if any(start <= (node.end_lineno or node.lineno) and end >= node.lineno for start, end in spans):
            touched.add(node.lineno)
            if isinstance(node, ast.Import):
                imports.update(a.name.split('.')[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                imports.add(node.module.split('.')[0])
    issues, uncertain = [], []
    for finding in result.get("issues", []):
        if finding.get("line") not in touched:
            continue
        # A package absent from this interpreter may be a workspace module or remote-only dependency.
        if finding["kind"] == "module_not_found":
            uncertain.append(finding)
        else:
            issues.append(finding)
    for item in result.get("unresolved", []) + result.get("warnings", []):
        if item.get("line") in touched:
            uncertain.append(item)
    external = sorted(m for m in imports - snippet.STDLIB_NAMES if not any(
        (base / (m + ".py")).is_file() or (base / m).is_dir() for base in (root, root / "src")
    ))
    if external:
        declared = project.verify_project_claims(root, check_deps=external)
        uncertain.extend(declared["warnings"])
    if result["verdict"] == "SKIPPED":
        uncertain.append({"kind": "no_supported_calls"})
    verdict = "FAIL" if issues else "PARTIAL" if uncertain else "PASS"
    return {**contract.result(verdict), "imports": sorted(imports),
            "issue_count": len(issues), "issues": issues[:12],
            "unresolved_count": len(uncertain), "unresolved": uncertain[:6]}


def _json(state: dict, name: str, text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {**contract.result("FAIL"), "issues": [{"kind": "invalid_json", "line": exc.lineno}]}
    if Path(name).name != "package.json":
        return contract.result("PASS")
    keys = ("scripts", "dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
    if not isinstance(data, dict) or any(not isinstance(data.get(k, {}), dict) for k in keys):
        return {**contract.result("FAIL"), "issues": [{"kind": "invalid_node_manifest"}]}
    previous = {}
    if state["head"] and state["files"][name]["xy"] not in {"??", "A ", "AM"}:
        ref = f"{state['head']}:{name}"
        try:
            if int(git(state["root"], "cat-file", "-s", ref)) > MAX_FILE_BYTES:
                raise Unavailable("old_manifest_too_large")
            previous = json.loads(git(state["root"], "cat-file", "blob", ref))
        except (ValueError, Unavailable):
            return {**contract.result("PARTIAL"), "reason": "previous_manifest_unavailable"}
    changes = {}
    for section in keys:
        old = previous.get(section) if isinstance(previous, dict) else None
        old = old if isinstance(old, dict) else {}
        new = data.get(section, {})
        if old != new:
            changes[section] = {"added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
                                "modified": sorted(k for k in old.keys() & new.keys() if old[k] != new[k])}
    return {**contract.result("PASS"), "manifest_changes": changes}


def verify_diff(state: dict, baseline: dict | None = None) -> dict:
    files = state["files"]
    before = baseline["files"] if baseline else {}
    reports = []
    for name in sorted(set(before) | set(files)):
        entry = files.get(name)
        if entry == before.get(name):
            continue
        if entry is None:
            report = {**contract.result("SKIPPED"), "reason": "restored_to_head"}
        elif "reason" in entry:
            report = {**contract.result("UNKNOWN"), "reason": entry["reason"]}
        elif entry.get("deleted"):
            report = {**contract.result("SKIPPED"), "reason": "deleted"}
        elif name.endswith((".py", ".pyi", ".json")):
            try:
                text = state["contents"][name].decode("utf-8-sig")
                if name.endswith(".json"):
                    report = _json(state, name, text)
                else:
                    spans = _ranges(state, name, entry)
                    report = _python(state, name, text, spans)
                    report["line_ranges"] = spans
                if name in before:
                    report["scope"] = "touched_preexisting_change_vs_head"
                if entry["xy"] != "??" and " " not in entry["xy"]:
                    report["index_diverges"] = True
                    if report["verdict"] == "PASS":
                        report.update(contract.result("PARTIAL"))
            except (UnicodeError, Unavailable, RecursionError, ValueError):
                report = {**contract.result("UNKNOWN"), "reason": "analysis_unavailable"}
        else:
            report = {**contract.result("SKIPPED"), "reason": "unsupported_file_type"}
        reports.append({"path": name, "git_status": entry["xy"] if entry else "  ", **report})
    return {"check": "diff", "status": "worktree_diff", "head": state["head"], "digest": state["digest"],
            "scope": "since_begin" if baseline else "worktree_vs_head", "changed_files": len(reports),
            "excluded": state["excluded"], "files": reports, **contract.aggregate(r["verdict"] for r in reports)}


if __name__ == "__main__":
    raise SystemExit(contract.load_script("truth_check").main(["--diff", *sys.argv[1:]]))
