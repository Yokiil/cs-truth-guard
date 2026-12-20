#!/usr/bin/env python3
"""Compact (<1KB) local developer environment snapshot generator (v0.10.0).

Eliminates the 15-20s first-turn "probe environment" round-trip by caching a lightweight,
secret-free summary of the local OS, shell syntax constraints, Python + sibling Conda/.venv
runtimes (with key AI package versions read statically from `.dist-info`), and CLI tool versions.

Privacy & Git Safety:
- Reads ONLY version strings and environment names (never reads env vars or secret files).
- Default output path is `.local_env_snapshot.md` at repository root (git-ignored).

Usage:
  python env_snapshot.py
  python env_snapshot.py --write
  python env_snapshot.py --json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
DEFAULT_SNAPSHOT_PATH = REPO_ROOT / ".local_env_snapshot.md"

_pi_spec = importlib.util.spec_from_file_location("py_inspect", SCRIPT_DIR / "py_inspect.py")
assert _pi_spec is not None and _pi_spec.loader is not None
py_inspect = importlib.util.module_from_spec(_pi_spec)
_pi_spec.loader.exec_module(py_inspect)

SIBLING_KEY_PACKAGES = (
    "torch",
    "transformers",
    "vllm",
    "sglang",
    "openai",
    "anthropic",
    "google_genai",
    "ultralytics",
    "onnxruntime",
    "numpy",
    "pydantic",
    "fastapi",
)

CLI_PROBES: list[tuple[str, list[str]]] = [
    ("git", ["git", "--version"]),
    ("gh", ["gh", "--version"]),
    ("node", ["node", "--version"]),
    ("npm", ["npm", "--version"]),
    ("uv", ["uv", "--version"]),
    ("docker", ["docker", "--version"]),
    ("go", ["go", "version"]),
    ("rustc", ["rustc", "--version"]),
]

VERSION_RE = re.compile(r"v?(\d+\.\d+(?:\.\d+[a-zA-Z0-9.\-]*)?)")


def _peek_sibling_env_packages(env_dir: Path) -> dict[str, str]:
    """Read key package versions from `*.dist-info/METADATA` without spawning Python (<5ms)."""
    found: dict[str, str] = {}
    for sp in py_inspect._resolve_site_packages(env_dir):
        for pkg in SIBLING_KEY_PACKAGES:
            if pkg in found:
                continue
            matches = list(sp.glob(f"{pkg}-*.dist-info"))
            if not matches:
                continue
            dist_name = matches[0].name[: -len(".dist-info")]
            ver = dist_name[len(pkg) + 1 :] if dist_name.lower().startswith(pkg.lower() + "-") else ""
            if ver:
                found[pkg.replace("_", "-")] = ver
    return found


def _probe_single_cli(label: str, cmd: list[str]) -> tuple[str, str] | None:
    resolved = shutil.which(cmd[0])
    if not resolved:
        return None
    exec_cmd = (
        ["cmd.exe", "/d", "/c", resolved, *cmd[1:]]
        if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat"))
        else [resolved, *cmd[1:]]
    )
    try:
        proc = subprocess.run(
            exec_cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=3,
            check=False,
        )
        lines = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()
        if not lines:
            return None
        first_line = lines[0]
        m = VERSION_RE.search(first_line)
        return (label, m.group(1) if m else first_line[:32])
    except Exception:
        return None


def _probe_cli_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=len(CLI_PROBES)) as pool:
        futures = [pool.submit(_probe_single_cli, label, cmd) for label, cmd in CLI_PROBES]
        for fut in futures:
            res = fut.result()
            if res is not None:
                versions[res[0]] = res[1]
    return versions


def collect_snapshot() -> dict[str, Any]:
    env_data = py_inspect.dump_env()
    sibling_summaries: list[dict[str, Any]] = []
    for sib in env_data.get("sibling_python_environments", [])[:8]:
        pkgs = _peek_sibling_env_packages(Path(sib["env_dir"]))
        sibling_summaries.append(
            {
                "name": sib["name"],
                "kind": sib["kind"],
                "python": sib["python"],
                "key_packages": pkgs,
            }
        )

    shell_hint = (
        "Windows PowerShell 5.1 default (`;` to chain, NOT `&&`; use cmdlets instead of POSIX `head/grep/rm -rf`)"
        if os.name == "nt"
        else "POSIX shell (`bash`/`zsh`)"
    )

    return {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "shell_note": shell_hint,
        "default_python": {
            "version": env_data["python_version"],
            "executable": env_data["executable"],
            "packages": env_data["detected_cs_ai_packages"],
        },
        "sibling_envs": sibling_summaries,
        "cli_tools": _probe_cli_versions(),
    }


def render_compact_markdown(snap: dict[str, Any]) -> str:
    py_info = snap["default_python"]
    pkgs_str = ", ".join(f"`{k}=={v}`" for k, v in list(py_info["packages"].items())[:14]) or "stdlib only"
    cli_str = ", ".join(f"`{k} {v}`" for k, v in snap["cli_tools"].items()) or "none probed"

    lines = [
        f"# Local Environment Snapshot (cached `{snap['generated_utc']}`)",
        "",
        f"- **OS & Shell**: {snap['os']} — {snap['shell_note']}",
        f"- **Default Python**: `{py_info['version']}` (`{py_info['executable']}`)",
        f"- **Default Python Packages**: {pkgs_str}",
        f"- **CLI Tools**: {cli_str}",
    ]

    if snap["sibling_envs"]:
        lines.append("- **Sibling Virtual/Conda Environments**:")
        for sib in snap["sibling_envs"]:
            kp = ", ".join(f"{k} {v}" for k, v in list(sib["key_packages"].items())[:6]) or "no AI packages indexed"
            lines.append(f"  - `{sib['name']}` ({sib['kind']}, `{sib['python']}`): {kp}")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Generate compact (<1KB) local environment snapshot card.")
    parser.add_argument("--json", action="store_true", help="Output structured JSON instead of Markdown.")
    parser.add_argument("--write", action="store_true", help="Write snapshot to .local_env_snapshot.md.")
    parser.add_argument("--out", default="", help="Custom output file path.")
    args = parser.parse_args(argv)

    snap = collect_snapshot()
    rendered = json.dumps(snap, ensure_ascii=False, indent=2) + "\n" if args.json else render_compact_markdown(snap)

    if args.write or args.out:
        out_path = Path(args.out) if args.out else DEFAULT_SNAPSHOT_PATH
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")

    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
