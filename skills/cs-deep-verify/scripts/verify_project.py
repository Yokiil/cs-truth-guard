#!/usr/bin/env python3
"""Workspace & project manifest, panoramic repo-map, script, dependency & path verifier (v0.10.0).

Grounds coding agents in the ACTUAL current repository so generated commands, imports,
and file references match the project's declared tech stack rather than generic defaults:
1. Auto-detects project manifests across Node/TS (`package.json` + lockfile package manager),
   Python (`pyproject.toml`, `requirements*.txt`), Go (`go.mod`), Rust (`Cargo.toml`),
   `Makefile` targets, and `.env.example` template keys (never reads real `.env` secrets).
2. Validates `npm run` / `pnpm` / `yarn` script names against `package.json["scripts"]`
   with fuzzy suggestions.
3. Validates third-party package imports/names against project-declared dependencies
   (catching silent undeclared dependency introductions).
4. Validates repo-relative file paths against the real workspace file tree and suggests
   closest existing files when a path is misremembered.

Usage:
  python verify_project.py --root .
  python verify_project.py --root . --check-scripts build:prod test:dsh
  python verify_project.py --root . --check-paths scripts/setup.ps1 dsh/index.js
  python verify_project.py --root . --check-deps pytest axios ghost-pkg
  python verify_project.py --root . --markdown draft_answer.md
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any


# Standalone CLI and file-based host loaders need the same bundled contract.
_contract_spec = importlib.util.spec_from_file_location("truth_contract", Path(__file__).with_name("truth_contract.py"))
assert _contract_spec is not None and _contract_spec.loader is not None
contract = importlib.util.module_from_spec(_contract_spec)
_contract_spec.loader.exec_module(contract)

IGNORED_WALK_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "ENV",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
        ".nuxt",
        "target",
        ".tox",
    }
)

PYTHON_IMPORT_TO_DIST_ALIASES: dict[str, str] = {
    "pil": "pillow",
    "cv2": "opencv-python",
    "sklearn": "scikit-learn",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "genai": "google-genai",
    "jwt": "pyjwt",
    "dateutil": "python-dateutil",
}

PEP508_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)\s*(?:\[[^\]]*\])?\s*(.*)$")
PKG_RUN_SCRIPT_RE = re.compile(
    r"\b(?P<pm>npm|pnpm|yarn|bun)\s+run\s+(?P<script>[A-Za-z0-9_:\-\.]+)\b"
)
BACKTICK_REL_PATH_RE = re.compile(
    r"`(?P<path>[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)+/?)`"
)
FILE_EXTENSION_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,9}$")
EXTENSIONLESS_PROJECT_FILES = frozenset(
    {"Makefile", "Dockerfile", "Containerfile", "Procfile", "Justfile", "Vagrantfile", "LICENSE"}
)
NEW_FILE_CONTEXT_RE = re.compile(
    r"(?:新建|新增|创建|添加|生成|\bcreate|\badd|\bnew\s+(?:file|script))[^\n`。；，,;]{0,26}$", re.I,
)
NEGATION_CONTEXT_RE = re.compile(
    r"(?:不存在|没有|无效|不是|不要|别运行|切勿|禁止|编造|错误(?:示例|用法|命令|写法)|反例|"
    r"\b(?:do\s+not|don['’]t|never|avoid|no\s+such|invalid|missing|fake|incorrect|wrong|bad example|counterexample)\b)"
    r"[^\n`。；，,;]{0,28}$", re.I,
)
TRAILING_NEGATION_RE = re.compile(
    r"^[ \t]*并?(?:不存在|无效|已移除|是(?:错误|反例|虚构)|不可用|"
    r"(?:does\s+not|doesn['’]t)\s+exist\b|(?:is|was)\s+(?:not\s+(?:found|available|valid)|invalid|missing|wrong)\b)", re.I,
)
PATH_ACTION_RE = re.compile(r"(?:编辑|修改|查看|打开|读取|更新|\b(?:edit|modify|open|read|update)\b)[^\n`。；，,;]{0,20}$", re.I)
FENCE_RE = re.compile(r"```(?P<lang>[^\r\n`]*)\r?\n(?P<body>.*?)```", re.S)


def draft_prose(text: str) -> str:
    """Keep shell recommendations, not strings embedded in other source blocks."""
    def replace(match: re.Match[str]) -> str:
        lang = match.group("lang").strip().lower()
        prefix = text[max(0, match.start() - 70):match.start()].rstrip()
        if lang not in {"sh", "bash", "zsh", "shell", "console", "powershell", "pwsh", "cmd", ""} or NEGATION_CONTEXT_RE.search(prefix):
            return "\n"
        lines = (line.strip().removeprefix("$ ") for line in match.group("body").splitlines())
        return "\n" + "\n".join(f"`{line}`" for line in lines if line and not line.startswith("#")) + "\n"
    return FENCE_RE.sub(replace, text)


def is_recommendation(text: str, match: re.Match[str]) -> bool:
    # Match the clause adjacent to THIS claim. A negated example cannot excuse the next command.
    prefix = text[max(0, match.start() - 72):match.start()].rstrip("` *\t")
    suffix = text[match.end():match.end() + 60].lstrip("` *\t")
    return not (NEGATION_CONTEXT_RE.search(prefix) or NEW_FILE_CONTEXT_RE.search(prefix)
                or TRAILING_NEGATION_RE.search(suffix))


def _norm_py_pkg(name: str) -> str:
    low = name.strip().lower().replace("_", "-").replace(".", "-")
    low = re.sub(r"-+", "-", low)
    return PYTHON_IMPORT_TO_DIST_ALIASES.get(low, low)


def _parse_pep508_line(raw: str) -> tuple[str, str] | None:
    line = raw.split("#", 1)[0].strip()
    if not line or line.startswith(("-", "git+", "http://", "https://", ".")):
        return None
    line = line.split(";", 1)[0].strip()
    m = PEP508_NAME_RE.match(line)
    if not m:
        return None
    return (_norm_py_pkg(m.group(1)), m.group(2).strip() or "*")


def _fallback_parse_toml_sections(text: str) -> dict[str, Any]:
    """Minimal Python 3.10 fallback parser for common `pyproject.toml` and `Cargo.toml` fields."""
    data: dict[str, Any] = {}
    current_section = ""
    in_multiline_list: list[str] | None = None
    multiline_key = ""

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if in_multiline_list is not None:
            for m in re.finditer(r"""['"]([^'"]+)['"]""", line):
                in_multiline_list.append(m.group(1))
            if "]" in line:
                sec = data.setdefault(current_section, {})
                if isinstance(sec, dict):
                    sec[multiline_key] = list(in_multiline_list)
                in_multiline_list = None
            continue

        if line.startswith("[") and line.endswith("]"):
            current_section = line.strip("[]").strip()
            data.setdefault(current_section, {})
            continue

        if "=" in line:
            k, v = [x.strip() for x in line.split("=", 1)]
            k = k.strip("\"'")
            sec = data.setdefault(current_section, {})
            if not isinstance(sec, dict):
                continue
            if v.startswith("[") and not v.endswith("]"):
                in_multiline_list = [m.group(1) for m in re.finditer(r"""['"]([^'"]+)['"]""", v)]
                multiline_key = k
            elif v.startswith("[") and v.endswith("]"):
                sec[k] = [m.group(1) for m in re.finditer(r"""['"]([^'"]+)['"]""", v)]
            elif v.startswith("{") and v.endswith("}"):
                ver_m = re.search(r"""version\s*=\s*['"]([^'"]+)['"]""", v)
                sec[k] = {"version": ver_m.group(1)} if ver_m else {"version": "*"}
            else:
                sec[k] = v.strip("\"'")
    return data


def _load_toml_file(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    try:
        import tomllib
    except ImportError:  # Python 3.10
        return _fallback_parse_toml_sections(raw)
    try:
        return tomllib.loads(raw)
    except tomllib.TOMLDecodeError:
        return {}


def _detect_node_package_manager(root: Path, pkg_json: dict[str, Any]) -> str:
    pm_field = str(pkg_json.get("packageManager") or "").strip()
    if pm_field:
        return pm_field.split("@", 1)[0]
    if (root / "pnpm-lock.yaml").is_file():
        return "pnpm"
    if (root / "bun.lockb").is_file() or (root / "bun.lock").is_file():
        return "bun"
    if (root / "yarn.lock").is_file():
        return "yarn"
    return "npm"


ALLOWED_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
LOCKFILE_NAMES = frozenset(
    {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb", "poetry.lock", "Cargo.lock", "uv.lock"}
)
JS_TS_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("class ", re.compile(r"^(?:export\s+(?:default\s+)?)?class\s+([A-Za-z_$][\w$]*)", re.MULTILINE)),
    ("", re.compile(r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", re.MULTILINE)),
    ("", re.compile(r"^export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)", re.MULTILINE)),
)
GO_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("type ", re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b", re.MULTILINE)),
    ("", re.compile(r"^func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(", re.MULTILINE)),
)
RUST_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("type ", re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)", re.MULTILINE)),
    ("", re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)", re.MULTILINE)),
)


def _is_sensitive_or_ignored_rel_path(rel_posix: str) -> bool:
    parts = [p for p in rel_posix.split("/") if p]
    if not parts or any(p in IGNORED_WALK_DIRS for p in parts):
        return True
    name_low = parts[-1].lower()
    if name_low in ALLOWED_ENV_TEMPLATES:
        return False
    if name_low == ".env" or name_low.startswith((".env.", ".local_env", ".credentials", ".pytest")):
        return True
    if name_low.endswith((".local.json", ".pem", ".key", ".pfx", ".p12")):
        return True
    return False


def _collect_workspace_files(root: Path, max_files: int = 4000, *, files_only: bool = False) -> list[str]:
    if (root / ".git").exists():
        import subprocess
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0:
                git_files: list[str] = []
                parent_dirs: set[str] = set()
                seen: set[str] = set()
                for raw_item in proc.stdout.split(b"\x00"):
                    if not raw_item:
                        continue
                    rel = raw_item.decode("utf-8", errors="ignore").replace("\\", "/").strip("/")
                    if not rel or rel in seen or _is_sensitive_or_ignored_rel_path(rel):
                        continue
                    if not (root / rel).is_file():
                        continue
                    seen.add(rel)
                    git_files.append(rel)
                    if not files_only and "/" in rel:
                        segs = rel.split("/")
                        for idx in range(1, len(segs)):
                            parent_dirs.add("/".join(segs[:idx]))
                    if len(git_files) >= max_files:
                        break
                if files_only:
                    return sorted(git_files)
                combined = sorted(parent_dirs | set(git_files))
                return combined[:max_files]
        except Exception:
            pass

    results: list[str] = []
    stack = [root]
    while stack and len(results) < max_files:
        curr = stack.pop()
        try:
            entries = sorted(curr.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if entry.name in IGNORED_WALK_DIRS:
                continue
            rel = entry.relative_to(root).as_posix()
            if _is_sensitive_or_ignored_rel_path(rel):
                continue
            is_dir = entry.is_dir() and not entry.is_symlink()
            if not files_only or entry.is_file():
                results.append(rel)
            if is_dir:
                stack.append(entry)
            if len(results) >= max_files:
                break
    return sorted(results) if files_only else results


def _has_python_files(root: Path, max_scan: int = 600) -> bool:
    return any(rel.endswith(".py") for rel in _collect_workspace_files(root, max_files=max_scan, files_only=True))


def _repo_map_priority(rel_posix: str) -> tuple[int, str]:
    low = rel_posix.lower()
    name = low.rsplit("/", 1)[-1]
    if "/" not in rel_posix and name in {
        "readme.md",
        "package.json",
        "pyproject.toml",
        "cargo.toml",
        "go.mod",
        "plugin.json",
        "cordis.patch.yml",
        "makefile",
    }:
        return (0, low)
    if name in LOCKFILE_NAMES or low.endswith((".jsonl", ".csv", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".pdf", ".zstd")):
        return (3, low)
    if low.startswith(("tests/", "test/", "__tests__/", "evals/results/")):
        return (2, low)
    return (1, low)


def _trim_summary(raw: str, max_len: int = 96) -> str:
    clean = " ".join(raw.strip().split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3].rstrip() + "..."


def _summarize_repo_file(full_path: Path, rel_posix: str, max_symbols: int = 12, *, cache=None) -> dict[str, Any]:
    try:
        st = full_path.stat()
    except OSError:
        return {"path": rel_posix, "lines": 0}

    if st.st_size > 512_000:
        return {"path": rel_posix, "size_kb": round(st.st_size / 1024, 1)}

    try:
        with full_path.open("rb") as fh:
            raw = fh.read(262_144)
    except OSError:
        return {"path": rel_posix, "lines": 0}

    # Hash the bytes actually parsed, even when size and mtime haven't changed.
    # The cache holds summaries only, never file bodies or ASTs.
    if cache is not None:
        from hashlib import sha256
        key = (st.st_size, max_symbols, sha256(raw).digest())
        cached = cache.get(rel_posix)
        if cached and cached[0] == key:
            return cached[1]
    summary = _summarize_bytes(full_path, rel_posix, max_symbols, raw, st.st_size)
    if cache is not None:
        cache[rel_posix] = (key, summary)
    return summary


def _summarize_bytes(full_path: Path, rel_posix: str, max_symbols: int, raw: bytes, size: int) -> dict[str, Any]:
    if b"\x00" in raw[:4096]:
        return {"path": rel_posix, "binary": True}

    text = raw.decode("utf-8", errors="ignore")
    line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    entry: dict[str, Any] = {"path": rel_posix, "lines": line_count}

    suffix = full_path.suffix.lower()
    summary = ""
    symbols: list[str] = []

    if suffix in (".py", ".pyi"):
        import ast
        try:
            tree = ast.parse(text)
            doc = ast.get_docstring(tree) or ""
            for ln in doc.splitlines():
                if ln.strip():
                    summary = _trim_summary(ln)
                    break
            private_helpers: list[str] = []
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    symbols.append(f"class {node.name}")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not node.name.startswith("_"):
                        symbols.append(node.name)
                    elif not node.name.startswith("__"):
                        private_helpers.append(node.name)
            if len(symbols) < 6 and private_helpers:
                symbols.extend(private_helpers[: 6 - len(symbols)])
        except SyntaxError:
            pass
    elif suffix in (".js", ".mjs", ".cjs", ".ts", ".tsx"):
        for ln in text.splitlines()[:10]:
            s = ln.strip()
            if s.startswith(("//", "/*", "*")) and not s.startswith(("/* eslint", "// eslint", "// @ts-")):
                cand = s.lstrip("/* ").rstrip("*/ ").strip()
                if len(cand) >= 8:
                    summary = _trim_summary(cand)
                    break
        seen_sym: set[str] = set()
        for prefix, pat in JS_TS_SYMBOL_PATTERNS:
            for m in pat.finditer(text):
                label = f"{prefix}{m.group(1)}"
                if label not in seen_sym:
                    seen_sym.add(label)
                    symbols.append(label)
    elif suffix == ".go":
        seen_sym = set()
        for prefix, pat in GO_SYMBOL_PATTERNS:
            for m in pat.finditer(text):
                label = f"{prefix}{m.group(1)}"
                if label not in seen_sym:
                    seen_sym.add(label)
                    symbols.append(label)
    elif suffix == ".rs":
        seen_sym = set()
        for prefix, pat in RUST_SYMBOL_PATTERNS:
            for m in pat.finditer(text):
                label = f"{prefix}{m.group(1)}"
                if label not in seen_sym:
                    seen_sym.add(label)
                    symbols.append(label)
    elif suffix == ".md":
        lines = text.splitlines()
        idx = 0
        if lines and lines[0].strip() == "---":
            idx = 1
            while idx < len(lines) and lines[idx].strip() != "---":
                fm = lines[idx].strip()
                if fm.lower().startswith("description:"):
                    val = fm.split(":", 1)[1].strip().strip(">- '\"").strip()
                    if val:
                        summary = _trim_summary(val)
                idx += 1
            idx += 1
        if not summary:
            for ln in lines[idx : idx + 25]:
                s = ln.strip()
                if s.startswith("#"):
                    heading = s.lstrip("#").strip()
                    if heading:
                        summary = _trim_summary(heading)
                        break
    elif suffix == ".json" and size <= 32_768 and full_path.name not in LOCKFILE_NAMES:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                desc = obj.get("description")
                if isinstance(desc, str) and desc.strip():
                    summary = _trim_summary(desc)
        except json.JSONDecodeError:
            pass

    if summary:
        entry["summary"] = summary
    if symbols:
        entry["symbols"] = symbols[:max_symbols]
    return entry


def build_repo_map(root: Path, max_files: int = 80, *, files: list[str] | None = None, cache=None) -> dict[str, Any]:
    """Generate a ranked skeleton of repo files, line counts, and top-level symbols."""
    root = root.resolve()
    all_files = files if files is not None else _collect_workspace_files(root, files_only=True)
    ranked = sorted(all_files, key=_repo_map_priority)
    selected_set = set(ranked[: max(1, max_files)])
    ordered_selected = sorted(
        selected_set,
        key=lambda rel: (0 if _repo_map_priority(rel)[0] == 0 else 1, rel.lower()),
    )
    if cache is not None:
        for obsolete in cache.keys() - selected_set:
            del cache[obsolete]
    mapped_files = [_summarize_repo_file(root / rel, rel, cache=cache) for rel in ordered_selected]
    small_repo_note = (
        f"Small/medium repo ({len(all_files)} files): skip subagents/todo loops unless explicitly requested. "
        if len(all_files) <= 60
        else ""
    )
    return {
        "total_files": len(all_files),
        "shown_files": len(mapped_files),
        "omitted_files_count": max(0, len(all_files) - len(mapped_files)),
        "batch_read_hint": (
            f"{small_repo_note}FASTEST READ PATH: Call `truth_verify_project` (`verify_project.py --read-files ...`) with "
            "`read_files: [\"p1\", ...]` (up to 8 files and 40,000 content characters per batch) instead of 20+ single-file `read` turns."
        ),
        "files": mapped_files,
    }


def batch_read_workspace_files(
    root: Path,
    rel_paths: list[str],
    *,
    max_files: int = 8,
    max_chars_per_file: int = 24_000,
    max_total_chars: int = 40_000,
) -> dict[str, Any]:
    """Read up to 8 files with a default budget of 40,000 numbered content characters."""
    root = root.resolve()
    results: list[dict[str, Any]] = []
    deferred_paths: list[str] = []
    total_chars = 0

    for idx, raw_p in enumerate(rel_paths):
        if idx >= max(1, max_files):
            deferred_paths.append(raw_p)
            continue
        clean = raw_p.strip().strip("`'\" ").replace("\\", "/").removeprefix("./").strip("/")
        if not clean:
            continue
        try:
            candidate = (root / clean).resolve()
            inside = candidate.is_relative_to(root)
        except (OSError, ValueError):
            inside = False
            candidate = root / "__invalid__"

        if not inside:
            results.append({"path": raw_p, "status": "blocked_outside_workspace"})
            continue

        rel_norm = candidate.relative_to(root).as_posix()
        if _is_sensitive_or_ignored_rel_path(rel_norm):
            results.append({"path": rel_norm, "status": "blocked_sensitive_or_ignored"})
            continue
        if not candidate.is_file():
            results.append({"path": rel_norm, "status": "not_found"})
            continue

        try:
            with candidate.open("rb") as fh:
                raw_bytes = fh.read(max_chars_per_file * 4 + 4096)
        except OSError as exc:
            results.append({"path": rel_norm, "status": "read_error", "error": str(exc)})
            continue

        if b"\x00" in raw_bytes[:4096]:
            results.append({"path": rel_norm, "status": "skipped_binary"})
            continue

        text = raw_bytes.decode("utf-8", errors="replace")
        all_lines = text.splitlines()
        numbered = "\n".join(f"{lno}: {ln}" for lno, ln in enumerate(all_lines, 1))
        remaining_budget = max(0, max_total_chars - total_chars)
        if remaining_budget < min(2_000, len(numbered)) and results:
            deferred_paths.append(rel_norm)
            continue

        cap = min(max_chars_per_file, remaining_budget)
        truncated = len(numbered) > cap
        sliced = numbered[:cap]
        total_chars += len(sliced)
        results.append(
            {
                "path": rel_norm,
                "status": "ok",
                "total_lines": len(all_lines),
                "truncated": truncated,
                "content": sliced,
            }
        )

    payload: dict[str, Any] = {
        "files_requested": len(rel_paths),
        "files_returned": len(results),
        "total_chars": total_chars,
        "files": results,
    }
    if deferred_paths:
        payload["deferred_next_batch"] = deferred_paths
    return payload


def inspect_project_manifest(root: Path, *, files: list[str] | None = None) -> dict[str, Any]:
    """Extract declared dependencies, scripts, package managers, and env template keys."""
    root = root.resolve()
    ecosystems: list[str] = []
    node_info: dict[str, Any] | None = None
    python_info: dict[str, Any] | None = None
    go_info: dict[str, Any] | None = None
    rust_info: dict[str, Any] | None = None

    # 1. Node / TypeScript (`package.json`)
    pkg_json_path = root / "package.json"
    if pkg_json_path.is_file():
        try:
            pj = json.loads(pkg_json_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(pj, dict) and all(isinstance(pj.get(k, {}), dict) for k in (
                "dependencies", "devDependencies", "peerDependencies", "scripts"
            )):
                ecosystems.append("node")
                deps = {str(k): str(v) for k, v in (pj.get("dependencies") or {}).items()}
                dev_deps = {str(k): str(v) for k, v in (pj.get("devDependencies") or {}).items()}
                peer_deps = {str(k): str(v) for k, v in (pj.get("peerDependencies") or {}).items()}
                scripts = {str(k): str(v) for k, v in (pj.get("scripts") or {}).items()}
                node_info = {
                    "name": pj.get("name") or root.name,
                    "version": pj.get("version"),
                    "package_manager": _detect_node_package_manager(root, pj),
                    "scripts": sorted(scripts.keys()),
                    "dependencies": deps,
                    "dev_dependencies": dev_deps,
                    "peer_dependencies": peer_deps,
                }
        except json.JSONDecodeError:
            pass

    # 2. Python (`pyproject.toml`, `requirements*.txt`)
    py_manifests: list[str] = []
    py_deps: dict[str, str] = {}
    py_scripts: list[str] = []

    pyproject_path = root / "pyproject.toml"
    if pyproject_path.is_file():
        py_manifests.append("pyproject.toml")
        pdata = _load_toml_file(pyproject_path)
        proj_sec = pdata.get("project") if isinstance(pdata.get("project"), dict) else pdata.get("project", {})
        if isinstance(proj_sec, dict):
            for req in proj_sec.get("dependencies") or []:
                parsed = _parse_pep508_line(str(req))
                if parsed:
                    py_deps[parsed[0]] = parsed[1]
            opt_deps = proj_sec.get("optional-dependencies")
            if isinstance(opt_deps, dict):
                for group_reqs in opt_deps.values():
                    if isinstance(group_reqs, list):
                        for req in group_reqs:
                            parsed = _parse_pep508_line(str(req))
                            if parsed:
                                py_deps.setdefault(parsed[0], parsed[1])
            if isinstance(proj_sec.get("scripts"), dict):
                py_scripts.extend(sorted(str(k) for k in proj_sec["scripts"].keys()))

        # Poetry support (both tomllib nested & fallback flat section key)
        poetry_deps = (
            ((pdata.get("tool") or {}).get("poetry") or {}).get("dependencies")
            if isinstance(pdata.get("tool"), dict)
            else pdata.get("tool.poetry.dependencies")
        )
        if isinstance(poetry_deps, dict):
            for k, v in poetry_deps.items():
                if str(k).lower() != "python":
                    py_deps[_norm_py_pkg(str(k))] = str(v)

    for req_file in sorted(root.glob("requirements*.txt")):
        if req_file.is_file():
            py_manifests.append(req_file.name)
            for line in req_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                parsed = _parse_pep508_line(line)
                if parsed:
                    py_deps.setdefault(parsed[0], parsed[1])

    has_python = bool(py_manifests)
    if not has_python and files is not None:
        has_python = any(f.endswith(".py") for f in files)
    elif not has_python and ((root / "pytest.ini").is_file() or any(root.glob("*.py")) or (root / "tests").is_dir()):
        has_python = _has_python_files(root)
    if has_python:
        ecosystems.append("python")
        python_info = {
            "manifests": py_manifests,
            "dependencies": py_deps,
            "scripts": py_scripts,
        }

    # 3. Go (`go.mod`)
    gomod_path = root / "go.mod"
    if gomod_path.is_file():
        ecosystems.append("go")
        go_deps: dict[str, str] = {}
        mod_name = ""
        go_ver = ""
        in_req_block = False
        for raw_line in gomod_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.split("//", 1)[0].strip()
            if not line:
                continue
            if line.startswith("module "):
                mod_name = line.split()[1]
            elif line.startswith("go ") and len(line.split()) >= 2:
                go_ver = line.split()[1]
            elif line.startswith("require ("):
                in_req_block = True
            elif in_req_block and line == ")":
                in_req_block = False
            elif line.startswith("require "):
                parts = line[len("require ") :].strip().split()
                if len(parts) >= 2:
                    go_deps[parts[0]] = parts[1]
            elif in_req_block:
                parts = line.split()
                if len(parts) >= 2:
                    go_deps[parts[0]] = parts[1]
        go_info = {"module": mod_name, "go_version": go_ver, "dependencies": go_deps}

    # 4. Rust (`Cargo.toml`)
    cargo_path = root / "Cargo.toml"
    if cargo_path.is_file():
        ecosystems.append("rust")
        cdata = _load_toml_file(cargo_path)
        pkg_sec = cdata.get("package") if isinstance(cdata.get("package"), dict) else {}
        c_deps: dict[str, str] = {}
        for dep_sec_name in ("dependencies", "dev-dependencies"):
            dsec = cdata.get(dep_sec_name)
            if isinstance(dsec, dict):
                for k, v in dsec.items():
                    c_deps[str(k)] = str(v.get("version", "*")) if isinstance(v, dict) else str(v)
        rust_info = {
            "name": pkg_sec.get("name") or root.name,
            "edition": pkg_sec.get("edition"),
            "dependencies": c_deps,
        }

    # 5. Makefile targets & `.env.example` keys (NEVER `.env`)
    make_targets: list[str] = []
    makefile_path = root / "Makefile"
    if makefile_path.is_file():
        for line in makefile_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"^([A-Za-z0-9_.\-]+)\s*:(?!=)", line)
            if m and not m.group(1).startswith("."):
                make_targets.append(m.group(1))

    env_template_keys: list[str] = []
    for env_name in (".env.example", ".env.sample", ".env.template"):
        ep = root / env_name
        if ep.is_file():
            for line in ep.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                key = s.removeprefix("export ").split("=", 1)[0].strip()
                if re.fullmatch(r"[A-Z0-9_]+", key) and key not in env_template_keys:
                    env_template_keys.append(key)

    top_entries = sorted(
        p.name + ("/" if p.is_dir() else "")
        for p in root.iterdir()
        if p.name not in IGNORED_WALK_DIRS
        and not p.name.startswith((".pytest", ".env", ".local_env"))
        and not p.name.endswith(".local.json")
    )

    return {
        "tool": "verify_project",
        "project_root": str(root),
        "ecosystems": ecosystems,
        "top_level_entries": top_entries[:60],
        "node": node_info,
        "python": python_info,
        "go": go_info,
        "rust": rust_info,
        "make_targets": sorted(set(make_targets)),
        "env_template_keys": env_template_keys,
    }


def verify_project_claims(
    root: Path,
    *,
    check_paths: list[str] | None = None,
    check_scripts: list[str] | None = None,
    check_deps: list[str] | None = None,
    draft_text: str | None = None,
    include_repo_map: bool = False,
    max_map_files: int = 80,
) -> dict[str, Any]:
    """ Deterministically verify project paths, scripts, dependencies, or a Markdown draft against `root`."""
    import difflib

    root = root.resolve()
    indexed = _collect_workspace_files(root, files_only=True) if include_repo_map else None
    manifest = inspect_project_manifest(root, files=indexed)
    issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    workspace_files: list[str] | None = None

    def _get_files() -> list[str]:
        nonlocal workspace_files
        if workspace_files is None:
            if indexed is None:
                workspace_files = _collect_workspace_files(root)
            else:
                dirs = {d.as_posix() for f in indexed for d in Path(f).parents if d != Path(".")}
                workspace_files = sorted(dirs.union(indexed))
        return workspace_files

    def _verify_one_path(rel_str: str, source: str = "explicit") -> dict[str, Any]:
        clean = rel_str.strip().strip("`'\" ").replace("\\", "/").removeprefix("./")
        clean_no_anchor = clean.split("#", 1)[0].split(":", 1)[0].rstrip("/")
        if not clean_no_anchor:
            return {"path": rel_str, "exists": False}
        try:
            candidate = (root / clean_no_anchor).resolve()
            inside = candidate.is_relative_to(root)
        except (OSError, ValueError):
            inside = False
            candidate = root / "__invalid__"

        if inside and candidate.exists():
            return {"path": rel_str, "exists": True, "kind": "dir" if candidate.is_dir() else "file"}

        all_files = _get_files()
        basename = Path(clean_no_anchor).name.lower()
        by_basename = [f for f in all_files if Path(f).name.lower() == basename]
        fuzzy = by_basename[:5] or difflib.get_close_matches(clean_no_anchor, all_files, n=5, cutoff=0.45)
        issue = {
            "kind": "project_path_not_found",
            "source": source,
            "path": rel_str,
            "closest_existing_paths": fuzzy,
        }
        issues.append(issue)
        return {"path": rel_str, "exists": False, "closest_existing_paths": fuzzy}

    # 1. Explicit path checks
    checked_paths = [_verify_one_path(p, "check_paths") for p in (check_paths or [])]

    # 2. Explicit script checks (`package.json` scripts + `Makefile` targets)
    node_scripts = set((manifest.get("node") or {}).get("scripts") or [])
    node_pm = (manifest.get("node") or {}).get("package_manager") or "npm"
    make_targets = set(manifest.get("make_targets") or [])
    all_known_scripts = sorted(node_scripts | make_targets)

    def _verify_one_script(script_name: str, source: str = "explicit") -> dict[str, Any]:
        s = script_name.strip()
        if s in node_scripts:
            return {"script": s, "exists": True, "runner": f"{node_pm} run {s}"}
        if source != "draft_text" and s in make_targets:
            return {"script": s, "exists": True, "runner": f"make {s}"}
        if not manifest.get("node") and (source == "draft_text" or not make_targets):
            warnings.append({"kind": "script_manifest_unavailable", "script": s})
            return {"script": s, "exists": None}
        choices = sorted(node_scripts) if source == "draft_text" else all_known_scripts
        close = difflib.get_close_matches(s, choices, n=5, cutoff=0.35) or choices[:8]
        issues.append(
            {
                "kind": "project_script_not_found",
                "source": source,
                "script": s,
                "package_manager": node_pm if manifest.get("node") else None,
                "available_scripts": choices,
                "closest_valid_scripts": close,
            }
        )
        return {"script": s, "exists": False, "closest_valid_scripts": close}

    checked_scripts = [_verify_one_script(s, "check_scripts") for s in (check_scripts or [])]

    # 3. Explicit dependency checks across all detected project manifests
    declared_map: dict[str, tuple[str, str]] = {}
    if manifest.get("node"):
        for sec_key in ("dependencies", "dev_dependencies", "peer_dependencies"):
            for k, v in (manifest["node"].get(sec_key) or {}).items():
                declared_map.setdefault(k.lower(), (f"package.json ({sec_key})", v))
    if manifest.get("python"):
        for k, v in (manifest["python"].get("dependencies") or {}).items():
            declared_map.setdefault(_norm_py_pkg(k), ("python manifest", v))
    if manifest.get("go"):
        for k, v in (manifest["go"].get("dependencies") or {}).items():
            declared_map.setdefault(k.lower(), ("go.mod", v))
    if manifest.get("rust"):
        for k, v in (manifest["rust"].get("dependencies") or {}).items():
            declared_map.setdefault(k.lower().replace("_", "-"), ("Cargo.toml", v))

    has_any_dep_manifest = bool(
        manifest.get("node")
        or (manifest.get("python") and manifest["python"].get("manifests"))
        or manifest.get("go")
        or manifest.get("rust")
    )

    checked_deps: list[dict[str, Any]] = []
    for dep in check_deps or []:
        raw_dep = dep.strip()
        if not raw_dep:
            continue
        norm_py = _norm_py_pkg(raw_dep)
        low = raw_dep.lower()
        hit = declared_map.get(low) or declared_map.get(norm_py)
        if hit:
            checked_deps.append(
                {"dependency": raw_dep, "declared": True, "source": hit[0], "version_spec": hit[1]}
            )
        else:
            checked_deps.append({"dependency": raw_dep, "declared": False if has_any_dep_manifest else None})
            if not has_any_dep_manifest:
                warnings.append({"kind": "dependency_manifest_unavailable", "dependency": raw_dep})
            else:
                warnings.append(
                    {
                        "kind": "undeclared_project_dependency",
                        "dependency": raw_dep,
                        "detail": (
                            f"'{raw_dep}' is NOT declared in this project's manifests. "
                            "Check existing declared dependencies before introducing a new library."
                        ),
                        "declared_dependencies_sample": sorted(declared_map.keys())[:20],
                    }
                )

    # 4. Include confirmed draft claims in coverage, not just their errors.
    skipped = 0
    if draft_text:
        text = draft_prose(draft_text)
        seen_scripts = set()
        for m in PKG_RUN_SCRIPT_RE.finditer(text):
            name = m.group("script")
            if not is_recommendation(text, m):
                skipped += 1
            elif name not in seen_scripts:
                seen_scripts.add(name)
                checked_scripts.append(_verify_one_script(name, "draft_text"))

        existing_dirs = {e.rstrip("/") for e in manifest["top_level_entries"] if e.endswith("/")}
        seen_paths = set()
        for m in BACKTICK_REL_PATH_RE.finditer(text):
            path = m.group("path").removeprefix("./")
            last = path.rstrip("/").rsplit("/", 1)[-1]
            if not (path.endswith("/") or last in EXTENSIONLESS_PROJECT_FILES or FILE_EXTENSION_RE.search(last)):
                continue  # Extensionless API routes are not filesystem claims.
            if not is_recommendation(text, m):
                skipped += 1
                continue
            if path in seen_paths:
                continue
            seen_paths.add(path)
            prefix = text[max(0, m.start() - 48):m.start()]
            if path.split("/", 1)[0] not in existing_dirs and not PATH_ACTION_RE.search(prefix):
                warnings.append({"kind": "ambiguous_path_reference", "path": path})
                checked_paths.append({"path": path, "exists": None})
            else:
                checked_paths.append(_verify_one_path(path, "draft_text"))

    verdicts = ["SKIPPED"] * skipped
    for entries, field in [(checked_paths, "exists"), (checked_scripts, "exists"), (checked_deps, "declared")]:
        for entry in entries:
            verdict = {True: "PASS", False: "FAIL", None: "UNKNOWN"}[entry[field]]
            entry.update(contract.result(verdict))
            verdicts.append(verdict)
    summary = contract.aggregate(verdicts)
    report_out: dict[str, Any] = {
        "tool": "verify_project",
        "status": {"PASS": "ok", "FAIL": "issues_found", "UNKNOWN": "unknown",
                   "PARTIAL": "partially_verified", "SKIPPED": "no_claims"}[summary["verdict"]],
        **summary,
        "severity": "error" if issues else "warning" if warnings else "info",
        "manifest": manifest,
        "checked_paths": checked_paths,
        "checked_scripts": checked_scripts,
        "checked_dependencies": checked_deps,
        "issues": issues,
        "warnings": warnings,
    }
    if include_repo_map:
        report_out["repo_map"] = build_repo_map(root, max_files=max_map_files, files=indexed)
    return report_out


def read_project(root: Path, *, repo_map: bool = False, summary_only: bool = False,
                 read_files: list[str] | None = None, max_map_files: int = 80, cache=None) -> dict[str, Any]:
    """One read-only request, shared by the CLI and the DSH session worker."""
    if read_files and not (repo_map or summary_only):
        return {"tool": "verify_project", "project_root": str(root),
                "batch_read": batch_read_workspace_files(root, read_files)}
    indexed = _collect_workspace_files(root, files_only=True) if repo_map else None
    result = inspect_project_manifest(root, files=indexed)
    if repo_map:
        result["repo_map"] = build_repo_map(root, max_files=max_map_files, files=indexed, cache=cache)
    if read_files:
        result["batch_read"] = batch_read_workspace_files(root, read_files)
    return result


def serve_reads(root: Path) -> None:
    """Private JSON-lines transport bound to the single root supplied at startup."""
    cache = {}
    for line in sys.stdin:
        try:
            if not root.is_dir():
                raise FileNotFoundError(root)
            req = json.loads(line)
            paths = req.get("read_files", [])
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise ValueError("Expected a list of paths")
            response = {"result": read_project(
                root, repo_map=req.get("repo_map") is True, read_files=paths,
                summary_only=req.get("summary_only") is True, cache=cache,
            )}
        except (ValueError, TypeError, AttributeError, OSError, RecursionError) as exc:
            response = {"error": type(exc).__name__}
        print(json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True)
        del response


def main(argv: list[str] | None = None) -> int:
    import argparse

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Inspect workspace manifests and verify project paths, scripts, and dependencies."
    )
    parser.add_argument("--root", default=".", help="Workspace root directory (default: current directory).")
    parser.add_argument("--repo-map", action="store_true", help="Include panoramic file, line-count & top-level symbol skeleton map.")
    parser.add_argument("--max-map-files", type=int, default=80, help="Maximum files to include in --repo-map (default: 80).")
    parser.add_argument("--read-files", nargs="*", default=[], help="Batch-read up to 8 workspace-relative text files per call (blocks .env/.local.json & outside paths).")
    parser.add_argument("--summary-only", action="store_true", help="Print only project manifest & tech-stack summary.")
    parser.add_argument("--check-paths", nargs="*", default=[], help="Verify repo-relative file/directory paths exist.")
    parser.add_argument("--check-scripts", nargs="*", default=[], help="Verify package.json / Makefile script names exist.")
    parser.add_argument("--check-deps", nargs="*", default=[], help="Check if packages are declared in project manifests.")
    parser.add_argument("--markdown", default="", help="Scan a Markdown draft for non-existent project scripts & paths.")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(json.dumps({**contract.result("FAIL"), "tool": "verify_project", "status": "error", "error": f"Root directory not found: {args.root}"}))
        return 1

    has_checks = bool(args.check_paths or args.check_scripts or args.check_deps or args.markdown)
    if (args.summary_only or args.repo_map or args.read_files) and not has_checks:
        result = read_project(root, repo_map=args.repo_map, summary_only=args.summary_only,
                              read_files=args.read_files, max_map_files=args.max_map_files)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    draft_text: str | None = None
    if args.markdown:
        mp = Path(args.markdown)
        if not mp.is_file():
            print(json.dumps({**contract.result("FAIL"), "tool": "verify_project", "status": "error", "error": f"Markdown file not found: {args.markdown}"}))
            return 1
        draft_text = mp.read_text(encoding="utf-8", errors="ignore")

    report = verify_project_claims(
        root,
        check_paths=args.check_paths,
        check_scripts=args.check_scripts,
        check_deps=args.check_deps,
        draft_text=draft_text,
        include_repo_map=args.repo_map,
        max_map_files=args.max_map_files,
    )
    if args.read_files:
        report["batch_read"] = batch_read_workspace_files(root, args.read_files)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return contract.exit_code(report) if has_checks else 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--read-worker":
        serve_reads(Path(sys.argv[2]).resolve())
    else:
        raise SystemExit(main())
