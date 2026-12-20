#!/usr/bin/env python3
"""One pre-delivery request for Python, project claims and explicitly selected probes."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys
from functools import cache
from typing import Any


_contract_path = Path(__file__).with_name("truth_contract.py")
_contract_key = "_cs_truth_guard_truth_contract"
if _contract_key in sys.modules:
    contract = sys.modules[_contract_key]
else:
    _cspec = importlib.util.spec_from_file_location(_contract_key, _contract_path)
    assert _cspec is not None and _cspec.loader is not None
    contract = importlib.util.module_from_spec(_cspec)
    sys.modules[_contract_key] = contract
    _cspec.loader.exec_module(contract)

_script = contract.load_script
REGISTRIES = {"arxiv", "openalex", "doi", "pypi", "npm", "github", "url"}
INLINE_FLAGS = re.compile(r"`(?P<command>[A-Za-z][\w.-]*[ \t]+[^`\n]+)`")


def truth_check(
    root: Path,
    *,
    draft: str = "",
    code: str = "",
    pure_static: bool = True,
    check_paths: list[str] | None = None,
    check_scripts: list[str] | None = None,
    check_deps: list[str] | None = None,
    commands: list[str] | None = None,
    registry_checks: list[dict[str, str]] | None = None,
    diff: bool = False,
    since: str | None = None,
    require: list[str] | None = None,
    policy: str = "balanced",
) -> dict[str, Any]:
    """Draft text is data, never permission to execute a command or perform a network request."""
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Project root must be a directory")
    if not isinstance(draft, str) or not isinstance(code, str) or not isinstance(pure_static, bool):
        raise ValueError("Expected string draft/code and boolean pure_static")
    for items in (check_paths, check_scripts, check_deps, commands):
        if items is not None and (not isinstance(items, list) or not all(isinstance(s, str) and s.strip() for s in items)):
            raise ValueError("Paths, scripts, dependencies and commands must be arrays of non-empty strings")
    if registry_checks is not None and (not isinstance(registry_checks, list) or not all(
        isinstance(item, dict) and isinstance(item.get("registry"), str) and item["registry"] in REGISTRIES
        and isinstance(item.get("query"), str) and item["query"].strip() for item in registry_checks
    )):
        raise ValueError("Expected registry_checks entries with a supported registry and non-empty query")

    delivery = _script("delivery_claims")
    if require is not None and not isinstance(require, list):
        raise ValueError("require must be a list of evidence kinds")
    checks = delivery.check(root, ledger=_script("truth_record"), draft=draft, require=require or [],
                            diff=diff, since=since, policy=policy)
    if draft or code:
        snippet = _script("verify_snippet")
        blocks = list(snippet.iter_python_blocks(draft))
        if code:
            blocks.append((0, code, False))
        for index, body, skip in blocks:
            if skip:
                report = {"status": "counterexample", **contract.result("SKIPPED")}
            else:
                report = snippet.verify_python_code(body, pure_static=pure_static, cwd=root, sibling_envs=[])
            checks.append({"check": "python", "source": f"block:{index}" if index else "code", **report})

    # The draft can suggest checks, but only explicit commands may launch local help probes.
    project = _script("verify_project")
    prose = project.draft_prose(draft)
    cli_commands = dict.fromkeys(command.strip() for command in commands or [])
    # An explicit `npm run ...` requests a manifest check even if it has no flags.
    script_commands = [cmd for cmd in cli_commands if project.PKG_RUN_SCRIPT_RE.match(cmd)]
    project_draft = "\n".join([draft, *script_commands])
    for match in INLINE_FLAGS.finditer(prose):
        command = match.group("command").strip()
        if command in cli_commands or not project.is_recommendation(prose, match):
            continue
        if re.search(r"\s--?[A-Za-z]", command):
            checks.append({"check": "cli", "command_line": command, **contract.result("UNKNOWN"),
                           "status": "explicit_command_required", "note": "Pass this command in commands to probe help."})

    if check_paths or check_scripts or check_deps or script_commands or project.PKG_RUN_SCRIPT_RE.search(prose) or project.BACKTICK_REL_PATH_RE.search(prose):
        report = project.verify_project_claims(root, check_paths=check_paths, check_scripts=check_scripts,
                                               check_deps=check_deps, draft_text=project_draft)
        report.pop("manifest", None)  # Do not return an entire manifest on every preflight.
        checks.append({"check": "project", **report})
    for command in cli_commands:
        if command in script_commands and not re.search(r"\s--?[A-Za-z]", command):
            continue
        report = _script("verify_cli_flags").verify_command_flags(command)
        checks.append({"check": "cli", **report})
    for item in registry_checks or []:
        registry = item["registry"]
        verify = getattr(_script("verify_registry"), "verify_" + registry)
        checks.append({"check": "registry", **verify(item["query"])})

    combined = contract.aggregate(c["verdict"] for c in checks)
    return {"tool": "truth_check", "status": combined["verdict"], **combined, "checks": checks,
            "policy": policy, "decision": delivery.decision(checks, policy)}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--diff", action="store_true", help="Check the final worktree vs HEAD, including new files.")
    parser.add_argument("--since", help="Compare to a truth_record.py begin token (implies --diff).")
    parser.add_argument("--require", choices=("tests", "build", "push"), action="append", help="Require observed evidence (repeatable).")
    parser.add_argument("--policy", choices=("fast", "balanced", "strict"), default=None)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--json", action="store_true", help="Read request object from stdin (root is supplied separately).")
    source.add_argument("--draft", help="Inline Markdown draft.")
    source.add_argument("--markdown", type=Path, help="Markdown draft file.")
    parser.add_argument("--code", default="", help="Additional Python snippet.")
    parser.add_argument("--live", action="store_true", help="Allow installed Python module imports for reflection.")
    for option in ("paths", "scripts", "deps"):
        parser.add_argument("--check-" + option, nargs="+")
    parser.add_argument("--command", dest="commands", action="append", help="Explicit local CLI help check (repeatable).")
    parser.add_argument("--registry", nargs=2, action="append", metavar=("KIND", "QUERY"), help="Explicit network lookup (repeatable).")
    args = parser.parse_args(argv)
    try:
        if args.json:
            if any((args.code, args.live, args.check_paths, args.check_scripts, args.check_deps, args.commands, args.registry,
                    args.diff, args.since, args.require, args.policy)):
                raise ValueError("Only --root may accompany --json")
            request = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON request object")
        else:
            request = {
                "draft": args.markdown.read_text(encoding="utf-8-sig") if args.markdown else args.draft or "",
                "policy": args.policy or "balanced", "diff": args.diff, "since": args.since, "require": args.require,
                "code": args.code, "pure_static": not args.live, "commands": args.commands,
                "check_paths": args.check_paths, "check_scripts": args.check_scripts, "check_deps": args.check_deps,
                "registry_checks": [{"registry": kind, "query": query} for kind, query in args.registry or []],
            }
        report = truth_check(args.root, **request)
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"tool": "truth_check", "status": "input_error", **contract.result("UNKNOWN"), "error": str(exc)}))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return contract.exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
