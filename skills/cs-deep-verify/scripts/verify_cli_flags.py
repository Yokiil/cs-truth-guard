#!/usr/bin/env python3
"""Non-destructive CLI command & PowerShell cmdlet flag verifier (v0.10.0).

Catches hallucinated command-line flags (e.g., `git log --only-merged-prs`,
`pytest --fast-fail`, or invalid PowerShell `-ParameterName`) by comparing flags
in a candidate command string against the locally installed binary's `--help` / `-h`
output or PowerShell `(Get-Command <Cmdlet>).Parameters`.

Safety:
- NEVER executes the user's full command or arguments.
- Only invokes read-only help introspection (`<binary> [subcmd] --help` / `-h` or
  PowerShell `Get-Command <Verb-Noun>`) with strict 5s timeouts and `PAGER=cat`.

Usage:
  python verify_cli_flags.py "git log --only-merged-prs --format=short"
  python verify_cli_flags.py "pytest --maxfail=1 --nonexistent-flag"
  python verify_cli_flags.py "Get-ChildItem -LiteralPath . -FakeSwitch"
"""

from __future__ import annotations

import argparse
import difflib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any


# Standalone CLI and file-based host loaders need the same bundled contract.
_contract_spec = importlib.util.spec_from_file_location("truth_contract", Path(__file__).with_name("truth_contract.py"))
assert _contract_spec is not None and _contract_spec.loader is not None
contract = importlib.util.module_from_spec(_contract_spec)
_contract_spec.loader.exec_module(contract)

POWERSHELL_CMDLET_RE = re.compile(r"^[A-Za-z]+-[A-Za-z][A-Za-z0-9]*$")
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
DOC_LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9])(--[A-Za-z0-9][A-Za-z0-9\-_]*)")
DOC_SHORT_FLAG_RE = re.compile(r"(?<![A-Za-z0-9\-])(-[A-Za-z0-9])(?![A-Za-z0-9\-])")

# Binaries that use `<binary> <subcommand> --help`
SUBCOMMAND_BINARIES = {
    "git",
    "docker",
    "gh",
    "npm",
    "pnpm",
    "cargo",
    "uv",
    "pip",
    "conda",
    "kubectl",
    "go",
}

# Git `log` / `diff` / `show` share revision/diff formatting flags not all listed in short `-h`
GIT_LOG_COMMON_EXTRAS = {
    "--merges",
    "--no-merges",
    "--first-parent",
    "--min-parents",
    "--max-parents",
    "--oneline",
    "--graph",
    "--stat",
    "--numstat",
    "--shortstat",
    "--name-only",
    "--name-status",
    "--format",
    "--pretty",
    "--abbrev-commit",
    "--since",
    "--until",
    "--author",
    "--grep",
    "--all",
    "--reverse",
    "--decorate",
    "--no-decorate",
    "--patch",
    "-p",
    "-n",
}


def _split_first_segment(command_line: str) -> list[str]:
    """Tokenize only the first command before pipes/chaining (`|`, `;`, `&&`, `||`)."""
    # Strip leading env assignments or quotes safely
    tokens = shlex.split(command_line, posix=(os.name != "nt"))
    segment: list[str] = []
    for tok in tokens:
        if tok in ("|", ";", "&&", "||"):
            break
        segment.append(tok)
    return segment


def _verify_powershell_cmdlet(cmdlet: str, tokens: list[str]) -> dict[str, Any]:
    pwsh = shutil.which("powershell") or shutil.which("pwsh")
    if not pwsh:
        return {"command": cmdlet, "status": "powershell_unavailable"}

    used_params: list[str] = []
    for tok in tokens[1:]:
        if tok.startswith("-") and len(tok) > 1 and not tok[1].isdigit():
            clean = tok.lstrip("-").split(":", 1)[0]
            used_params.append(clean)

    ps_script = (
        f"$c = Get-Command -Name '{cmdlet}' -ErrorAction SilentlyContinue; "
        "if (-not $c) { Write-Output 'NOT_FOUND'; exit 0 }; "
        "$names = @($c.Parameters.Keys); "
        "foreach ($p in $c.Parameters.Values) { $names += $p.Aliases }; "
        "$names | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        [pwsh, "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=6,
        check=False,
    )
    out = (proc.stdout or "").strip()
    if not out or proc.returncode != 0:
        return {"command": cmdlet, "status": "help_unavailable"}
    if out == "NOT_FOUND":
        return {
            "command": cmdlet,
            "kind": "powershell_cmdlet",
            "status": "command_not_found",
        }

    if not used_params:
        return {"command": cmdlet, "status": "ok_no_flags_used"}
    raw_list = json.loads(out)
    if isinstance(raw_list, str):
        raw_list = [raw_list]
    known_lower = {str(p).lower(): str(p) for p in raw_list}

    verified: list[str] = []
    unknown: list[dict[str, Any]] = []
    for p in used_params:
        pl = p.lower()
        # PowerShell also supports unambiguous parameter prefix matching, check exact first
        if pl in known_lower:
            verified.append(f"-{known_lower[pl]}")
        else:
            close = difflib.get_close_matches(pl, list(known_lower.keys()), n=5, cutoff=0.45)
            unknown.append(
                {
                    "flag": f"-{p}",
                    "closest_real_flags": [f"-{known_lower[c]}" for c in close],
                }
            )

    return {
        "command": cmdlet,
        "kind": "powershell_cmdlet",
        "status": "ok" if not unknown else "unknown_flags_detected",
        "verified_flags": verified,
        "unknown_flags": unknown,
    }


def _collect_cli_help_text(binary: str, subcmd: str | None) -> str:
    env = dict(os.environ)
    env["PAGER"] = "cat"
    env["GIT_PAGER"] = "cat"
    env["NO_COLOR"] = "1"

    base = [binary] + ([subcmd] if subcmd else [])
    collected: list[str] = []
    for help_flag in ("-h", "--help"):
        try:
            # For git on Windows, `git <subcmd> --help` opens HTML browser unless `-h` is used!
            if Path(binary).stem.lower() == "git" and help_flag == "--help" and os.name == "nt":
                continue
            proc = subprocess.run(
                [*base, help_flag],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                env=env,
                timeout=5,
                check=False,
            )
            txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if txt.strip():
                collected.append(txt)
                # If `-h` already produced rich option docs (>10 `--` flags), skip `--help`
                if len(DOC_LONG_FLAG_RE.findall(txt)) >= 8:
                    break
        except Exception:
            continue
    return "\n".join(collected)


@contract.by_status(
    passed={"ok"},
    failed={"unknown_flags_detected", "binary_not_installed", "command_not_found", "empty_command", "parse_error"},
    skipped=("ok_no_flags_used",),
)
def verify_command_flags(command_line: str) -> dict[str, Any]:
    try:
        tokens = _split_first_segment(command_line)
    except ValueError as exc:
        return {"command_line": command_line, "status": "parse_error", "error": str(exc)}

    if not tokens:
        return {"command_line": command_line, "status": "empty_command"}

    cmd0 = tokens[0].strip("\"'")
    if os.name == "nt" and POWERSHELL_CMDLET_RE.match(cmd0) and not shutil.which(cmd0):
        try:
            return _verify_powershell_cmdlet(cmd0, tokens)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return {"command": cmd0, "status": "help_unavailable"}

    resolved_bin = shutil.which(cmd0)
    if not resolved_bin:
        return {
            "command_line": command_line,
            "binary": cmd0,
            "status": "binary_not_installed",
            "warning": f"Executable '{cmd0}' was not found on local PATH.",
        }

    bin_stem = Path(resolved_bin).stem.lower()
    subcmd: str | None = None
    flag_start_idx = 1
    if (
        bin_stem in SUBCOMMAND_BINARIES
        and len(tokens) >= 2
        and not tokens[1].startswith("-")
        and SAFE_TOKEN_RE.match(tokens[1])
    ):
        subcmd = tokens[1]
        flag_start_idx = 2

    used_long: list[str] = []
    used_short: list[str] = []
    for tok in tokens[flag_start_idx:]:
        if tok == "--":
            break
        if tok.startswith("--") and len(tok) > 2:
            flag_name = tok.split("=", 1)[0]
            used_long.append(flag_name)
        elif tok.startswith("-") and len(tok) > 1 and not tok[1].isdigit():
            # Could be bundled short flags like `-la` or `-n` or `-format`
            short_body = tok[1:].split("=", 1)[0]
            if len(short_body) == 1:
                used_short.append(f"-{short_body}")
            else:
                # Single-dash word flag (e.g. PowerShell/Go/java/ffmpeg style) or bundled short flags
                used_short.append(f"-{short_body}")

    if not used_long and not used_short:
        return {
            "command_line": command_line,
            "binary": bin_stem,
            "subcommand": subcmd,
            "status": "ok_no_flags_used",
            "verified_flags": [],
            "unknown_flags": [],
        }

    help_text = _collect_cli_help_text(resolved_bin, subcmd)
    if not (DOC_LONG_FLAG_RE.search(help_text) or DOC_SHORT_FLAG_RE.search(help_text) or re.search(r"(?<!\w)-[A-Za-z]{2,}", help_text)):
        return {
            "command_line": command_line,
            "binary": bin_stem,
            "subcommand": subcmd,
            "status": "help_unavailable",
            "note": "Help contained no recognizable option list; flags could not be statically cross-checked.",
        }

    known_long = set(DOC_LONG_FLAG_RE.findall(help_text))
    known_short = set(DOC_SHORT_FLAG_RE.findall(help_text))
    # Also capture single-dash multi-char options like `-File` or `-ExecutionPolicy` if documented
    for m in re.finditer(r"(?<![A-Za-z0-9\-])(-[A-Za-z][A-Za-z0-9\-_]+)", help_text):
        known_short.add(m.group(1))

    if bin_stem == "git" and subcmd in ("log", "show", "diff"):
        known_long |= {f for f in GIT_LOG_COMMON_EXTRAS if f.startswith("--")}
        known_short |= {f for f in GIT_LOG_COMMON_EXTRAS if not f.startswith("--")}

    # Expand `--[no-]foo` patterns commonly printed in git/pytest help!
    for m in re.finditer(r"--\[no-\]([A-Za-z0-9][A-Za-z0-9\-_]*)", help_text):
        stem = m.group(1)
        known_long.add(f"--{stem}")
        known_long.add(f"--no-{stem}")

    verified: list[str] = []
    unknown: list[dict[str, Any]] = []

    for lf in used_long:
        if lf in known_long or (lf.startswith("--no-") and f"--{lf[5:]}" in known_long):
            verified.append(lf)
        else:
            close = difflib.get_close_matches(lf, sorted(known_long), n=5, cutoff=0.45)
            unknown.append({"flag": lf, "closest_real_flags": close})

    for sf in used_short:
        if sf in known_short:
            verified.append(sf)
        elif len(sf) > 2 and all(f"-{ch}" in known_short for ch in sf[1:]):
            # Bundled POSIX short flags like `-la` or `-sb` (`git status -sb`)
            verified.append(sf)
        else:
            pool = sorted(known_short | known_long)
            close = difflib.get_close_matches(sf, pool, n=5, cutoff=0.45)
            unknown.append({"flag": sf, "closest_real_flags": close})

    return {
        "command_line": command_line,
        "binary": bin_stem,
        "subcommand": subcmd,
        "status": "ok" if not unknown else "unknown_flags_detected",
        "known_option_count": len(known_long) + len(known_short),
        "verified_flags": verified,
        "unknown_flags": unknown,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Verify CLI / PowerShell command flags against local help docs.")
    parser.add_argument("commands", nargs="+", help="One or more candidate command strings to validate.")
    args = parser.parse_args(argv)

    results = [verify_command_flags(c) for c in args.commands]
    report = contract.aggregate(r["verdict"] for r in results)
    print(json.dumps({**report, "all_valid": report["valid"], "results": results}, ensure_ascii=False, indent=2))
    return contract.exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
