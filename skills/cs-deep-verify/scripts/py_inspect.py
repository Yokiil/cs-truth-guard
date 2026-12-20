#!/usr/bin/env python3
"""Deterministic Python & AI library introspection utility for cs-deep-verify (v0.10.0).

Capabilities & Security Boundaries:
- By default, isolates `sys.path` by removing the current working directory (CWD)
  and script directory before importing modules, preventing accidental execution
  of untrusted workspace files (pass `--allow-cwd` only in trusted local repos).
- Note: Dynamic module import (`py_inspect.py <module>`) still executes top-level
  `__init__.py` of installed packages in `site-packages` (not a sandbox). For
  zero-execution inspection of untrusted `.py` files, use `--ast <path/to/file.py>`.
- Discovers sibling Python environments across workspace `.venv`/`venv`,
  `VIRTUAL_ENV`, `UV_PROJECT_ENVIRONMENT`, Conda, Poetry, virtualenvwrapper, and pyenv.

Usage:
  python py_inspect.py --env
  python py_inspect.py <module_or_dotted_symbol> [more_symbols...]
  python py_inspect.py --allow-cwd my_local_module.MyClass
  python py_inspect.py --ast path/to/untrusted_file.py
"""

from __future__ import annotations

import argparse
import ast
import difflib
import importlib
import importlib.metadata as metadata
import inspect
import importlib.util
import json
import os
from pathlib import Path
import sys
from typing import Any


# Standalone CLI and file-based host loaders need the same bundled contract.
_contract_spec = importlib.util.spec_from_file_location("truth_contract", Path(__file__).with_name("truth_contract.py"))
assert _contract_spec is not None and _contract_spec.loader is not None
contract = importlib.util.module_from_spec(_contract_spec)
_contract_spec.loader.exec_module(contract)

COMMON_CS_AI_PACKAGES = [
    "torch",
    "torchvision",
    "torchaudio",
    "transformers",
    "accelerate",
    "datasets",
    "tokenizers",
    "peft",
    "trl",
    "vllm",
    "sglang",
    "litellm",
    "openai",
    "anthropic",
    "google-genai",
    "google-generativeai",
    "langchain",
    "langchain-core",
    "langgraph",
    "llama-index",
    "numpy",
    "scipy",
    "pandas",
    "scikit-learn",
    "matplotlib",
    "pydantic",
    "fastapi",
    "uvicorn",
    "httpx",
    "requests",
    "aiohttp",
    "sqlalchemy",
    "pytest",
]


def isolate_sys_path(allow_cwd: bool = False, cwd: Path | None = None) -> list[str]:
    """Remove CWD and script directory from sys.path unless allow_cwd is explicitly set."""
    script_dir = Path(__file__).resolve().parent
    work_dir = (cwd or Path.cwd()).resolve()
    blocked: set[Path] = {script_dir}
    if not allow_cwd:
        blocked.add(work_dir)

    cleaned: list[str] = []
    for entry in sys.path:
        if entry in ("", ".") and not allow_cwd:
            continue
        try:
            resolved = (work_dir / entry).resolve() if entry in ("", ".") else Path(entry).resolve()
        except OSError:
            cleaned.append(entry)
            continue
        if resolved in blocked:
            continue
        cleaned.append(entry)
    sys.path[:] = cleaned
    return cleaned


@contract.by_status(passed={"parsed_statically"}, failed={"file_not_found", "parse_error"})
def inspect_file_ast(file_path: str | Path) -> dict[str, Any]:
    """Zero-execution static AST signature extractor for untrusted local .py files."""
    p = Path(file_path)
    if not p.is_file():
        return {"file": str(file_path), "status": "file_not_found"}
    try:
        source = p.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(p))
    except Exception as exc:
        return {"file": str(file_path), "status": "parse_error", "error": f"{type(exc).__name__}: {exc}"}

    def _fmt_args(args: ast.arguments) -> str:
        parts: list[str] = []
        pos_args = list(args.posonlyargs) + list(args.args)
        defaults_offset = len(pos_args) - len(args.defaults)
        for idx, arg in enumerate(pos_args):
            item = arg.arg
            if arg.annotation is not None:
                item += f": {ast.unparse(arg.annotation)}"
            if idx >= defaults_offset:
                item += f" = {ast.unparse(args.defaults[idx - defaults_offset])}"
            parts.append(item)
            if args.posonlyargs and idx == len(args.posonlyargs) - 1:
                parts.append("/")
        if args.vararg:
            va = f"*{args.vararg.arg}"
            if args.vararg.annotation:
                va += f": {ast.unparse(args.vararg.annotation)}"
            parts.append(va)
        elif args.kwonlyargs:
            parts.append("*")
        for kw_arg, kw_def in zip(args.kwonlyargs, args.kw_defaults):
            item = kw_arg.arg
            if kw_arg.annotation is not None:
                item += f": {ast.unparse(kw_arg.annotation)}"
            if kw_def is not None:
                item += f" = {ast.unparse(kw_def)}"
            parts.append(item)
        if args.kwarg:
            ka = f"**{args.kwarg.arg}"
            if args.kwarg.annotation:
                ka += f": {ast.unparse(args.kwarg.annotation)}"
            parts.append(ka)
        return f"({', '.join(parts)})"

    symbols: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            symbols.append(
                {
                    "name": node.name,
                    "kind": "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function",
                    "line": node.lineno,
                    "signature": _fmt_args(node.args) + ret,
                    "doc_preview": (ast.get_docstring(node) or "").splitlines()[:5],
                }
            )
        elif isinstance(node, ast.ClassDef):
            methods: list[dict[str, Any]] = []
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    ret = f" -> {ast.unparse(item.returns)}" if item.returns else ""
                    methods.append(
                        {
                            "name": item.name,
                            "line": item.lineno,
                            "signature": _fmt_args(item.args) + ret,
                        }
                    )
            symbols.append(
                {
                    "name": node.name,
                    "kind": "class",
                    "line": node.lineno,
                    "bases": [ast.unparse(b) for b in node.bases],
                    "methods": methods,
                    "doc_preview": (ast.get_docstring(node) or "").splitlines()[:5],
                }
            )

    return {
        "file": str(p.resolve()),
        "status": "parsed_statically",
        "execution": "none (pure AST)",
        "module_doc_preview": (ast.get_docstring(tree) or "").splitlines()[:5],
        "symbols": symbols,
    }


def _resolve_env_python(env_dir: Path) -> Path | None:
    """Return the Python executable inside a venv/Conda directory if present."""
    candidates = (
        [env_dir / "Scripts" / "python.exe", env_dir / "python.exe"]
        if os.name == "nt"
        else [env_dir / "bin" / "python", env_dir / "bin" / "python3"]
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _resolve_site_packages(env_dir: Path) -> list[Path]:
    """Locate site-packages folders inside an environment directory without spawning Python."""
    found: list[Path] = []
    win_sp = env_dir / "Lib" / "site-packages"
    if win_sp.is_dir():
        found.append(win_sp)
    lib_dir = env_dir / "lib"
    if lib_dir.is_dir():
        for child in lib_dir.glob("python*/site-packages"):
            if child.is_dir():
                found.append(child)
    return found


def discover_python_envs(cwd: Path | None = None) -> list[dict[str, str]]:
    """Discover virtualenvs across workspace, env vars, Conda, Poetry, virtualenvwrapper, and pyenv."""
    work_dir = (cwd or Path.cwd()).resolve()
    seen_exes: set[str] = set()
    try:
        seen_exes.add(str(Path(sys.executable).resolve()).lower())
    except OSError:
        pass

    discovered: list[dict[str, str]] = []

    def _register(kind: str, name: str, env_path: Path) -> None:
        py_exe = _resolve_env_python(env_path)
        if py_exe is None:
            return
        try:
            norm = str(py_exe.resolve()).lower()
        except OSError:
            norm = str(py_exe).lower()
        if norm in seen_exes:
            return
        seen_exes.add(norm)
        discovered.append(
            {
                "kind": kind,
                "name": name,
                "env_dir": str(env_path),
                "python": str(py_exe),
            }
        )

    # 1. Explicit environment variables (VIRTUAL_ENV, UV_PROJECT_ENVIRONMENT, CONDA_PREFIX)
    for env_var, kind in (
        ("VIRTUAL_ENV", "active_venv"),
        ("UV_PROJECT_ENVIRONMENT", "uv_env"),
        ("CONDA_PREFIX", "conda"),
    ):
        val = os.environ.get(env_var)
        if val:
            p = Path(val)
            if p.is_dir():
                _register(kind, p.name, p)

    # 2. Workspace local virtual environments (walk CWD + up to 2 parents)
    search_dirs = [work_dir, *list(work_dir.parents)[:2]]
    for folder in search_dirs:
        for venv_name in (".venv", "venv", ".conda", "env"):
            cand = folder / venv_name
            if cand.is_dir():
                _register("workspace_venv", f"{folder.name}/{venv_name}", cand)

    # 3. Conda, Poetry, virtualenvwrapper, and pyenv roots
    home = Path.home()
    multi_env_roots: list[tuple[str, Path]] = []

    exe_parent = Path(sys.executable).resolve().parent
    if (exe_parent / "envs").is_dir():
        multi_env_roots.append(("conda", exe_parent / "envs"))
    if exe_parent.parent.name.lower() == "envs":
        multi_env_roots.append(("conda", exe_parent.parent))
    elif exe_parent.parent.parent.name.lower() == "envs":
        multi_env_roots.append(("conda", exe_parent.parent.parent))

    for folder_name in ("anaconda3", "miniconda3", "miniforge3", "mambaforge"):
        for base in (
            home / folder_name / "envs",
            Path(f"C:/{folder_name}/envs"),
            Path(f"D:/{folder_name}/envs"),
            Path(f"E:/{folder_name}/envs"),
        ):
            if base.is_dir():
                multi_env_roots.append(("conda", base))

    # Poetry, virtualenvwrapper, pyenv
    poetry_custom = os.environ.get("POETRY_VIRTUALENVS_PATH")
    if poetry_custom and Path(poetry_custom).is_dir():
        multi_env_roots.append(("poetry", Path(poetry_custom)))
    for kind, candidate_root in (
        ("poetry", home / ".cache" / "pypoetry" / "virtualenvs"),
        ("poetry", home / "AppData" / "Local" / "pypoetry" / "Cache" / "virtualenvs"),
        ("poetry", home / "Library" / "Caches" / "pypoetry" / "virtualenvs"),
        ("virtualenvwrapper", home / ".virtualenvs"),
        ("pyenv", home / ".pyenv" / "versions"),
    ):
        if candidate_root.is_dir():
            multi_env_roots.append((kind, candidate_root))

    for kind, root in multi_env_roots:
        try:
            for child in sorted(root.iterdir()):
                if child.is_dir():
                    _register(kind, child.name, child)
        except OSError:
            continue

    env_txt = home / ".conda" / "environments.txt"
    if env_txt.is_file():
        try:
            for raw_line in env_txt.read_text(encoding="utf-8", errors="ignore").splitlines():
                p = Path(raw_line.strip())
                if p.is_dir():
                    _register("conda", p.name, p)
        except OSError:
            pass

    return discovered


def find_module_in_other_envs(root_mod: str, envs: list[dict[str, str]]) -> list[dict[str, str]]:
    """Fast filesystem check (<5ms) to see which sibling envs have `root_mod` installed."""
    hits: list[dict[str, str]] = []
    norm_dist = root_mod.lower().replace("-", "_")
    for env in envs:
        for sp in _resolve_site_packages(Path(env["env_dir"])):
            has_mod = (
                (sp / root_mod).is_dir()
                or (sp / f"{root_mod}.py").is_file()
                or any(sp.glob(f"{norm_dist}-*.dist-info"))
            )
            if has_mod:
                hits.append({"name": env["name"], "kind": env["kind"], "python": env["python"]})
                break
    return hits


def get_pkg_version(root_mod: str) -> str | None:
    candidates = [root_mod, root_mod.replace("_", "-")]
    pkg_map = {
        "sklearn": "scikit-learn",
        "cv2": "opencv-python",
        "PIL": "Pillow",
        "yaml": "PyYAML",
        "google": "google-genai",
    }
    if root_mod in pkg_map:
        candidates.insert(0, pkg_map[root_mod])
    for name in candidates:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return None


def dump_env(cwd: Path | None = None) -> dict[str, Any]:
    installed: dict[str, str] = {}
    for pkg in COMMON_CS_AI_PACKAGES:
        try:
            installed[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            continue
    return {
        "python_version": sys.version.split()[0],
        "executable": sys.executable,
        "detected_cs_ai_packages": installed,
        "sibling_python_environments": discover_python_envs(cwd),
    }


@contract.by_status(passed={"found"}, failed={"attribute_not_found", "error"})
def resolve_dotted(
    target: str,
    sibling_envs: list[dict[str, str]] | None = None,
    allow_cwd: bool = False,
    cwd: Path | None = None,
) -> dict[str, Any]:
    parts = [p for p in target.strip().split(".") if p]
    if not parts:
        return {"target": target, "status": "error", "error": "Empty symbol"}

    saved_sys_path = list(sys.path)
    try:
        isolate_sys_path(allow_cwd=allow_cwd, cwd=cwd)
        root_version = get_pkg_version(parts[0])

        obj: Any = None
        consumed = 0
        last_import_err: Exception | None = None
        for idx in range(len(parts), 0, -1):
            mod_name = ".".join(parts[:idx])
            try:
                obj = importlib.import_module(mod_name)
                consumed = idx
                break
            except Exception as exc:
                last_import_err = exc

        if obj is None:
            envs = sibling_envs if sibling_envs is not None else discover_python_envs(cwd)
            alt_envs = find_module_in_other_envs(parts[0], envs)
            payload: dict[str, Any] = {
                "target": target,
                "status": "not_installed_or_import_error",
                "cwd_isolated": not allow_cwd,
                "package_version": root_version,
                "error": f"{type(last_import_err).__name__}: {last_import_err}",
            }
            if alt_envs:
                payload["found_in_sibling_envs"] = alt_envs
                payload["hint"] = (
                    f"Module '{parts[0]}' is not in current Python ({sys.executable}), "
                    f"but IS installed in sibling env '{alt_envs[0]['name']}'. "
                    f"Re-run py_inspect.py using: \"{alt_envs[0]['python']}\""
                )
            elif not allow_cwd and ((cwd or Path.cwd()) / f"{parts[0]}.py").is_file() or (
                not allow_cwd and ((cwd or Path.cwd()) / parts[0]).is_dir()
            ):
                payload["security_note"] = (
                    f"Local workspace path matching '{parts[0]}' was skipped because CWD import "
                    f"isolation is active by default. Use `--ast {parts[0]}.py` for zero-execution "
                    f"static inspection, or pass `--allow-cwd` if you trust this repository."
                )
            return payload

        traversed = ".".join(parts[:consumed])
        for attr in parts[consumed:]:
            if hasattr(obj, attr):
                obj = getattr(obj, attr)
                traversed = f"{traversed}.{attr}"
            else:
                submod_candidate = f"{traversed}.{attr}"
                try:
                    obj = importlib.import_module(submod_candidate)
                    traversed = submod_candidate
                    continue
                except Exception:
                    pass

                public_names = [n for n in dir(obj) if not n.startswith("_")]
                close = difflib.get_close_matches(attr, public_names, n=8, cutoff=0.45)
                tokens = [t for t in attr.lower().split("_") if len(t) >= 3]
                if tokens:
                    for cand in public_names:
                        cl = cand.lower()
                        if cand not in close and any(t in cl for t in tokens):
                            close.append(cand)
                            if len(close) >= 10:
                                break
                return {
                    "target": target,
                    "status": "attribute_not_found",
                    "package_version": root_version,
                    "failed_at_parent": traversed,
                    "missing_attribute": attr,
                    "closest_real_attributes": close,
                    "sample_public_attributes": public_names[:30],
                }
    finally:
        sys.path[:] = saved_sys_path

    result: dict[str, Any] = {
        "target": target,
        "status": "found",
        "package_version": root_version,
        "object_type": type(obj).__name__,
    }

    try:
        sig = str(inspect.signature(obj))
        result["signature"] = sig
    except (ValueError, TypeError):
        if inspect.isclass(obj):
            try:
                result["init_signature"] = str(inspect.signature(obj.__init__))
            except (ValueError, TypeError):
                pass

    try:
        src_file = inspect.getsourcefile(obj) or inspect.getfile(obj)
        result["source_file"] = src_file
        try:
            _, line_no = inspect.getsourcelines(obj)
            result["source_line"] = line_no
        except (OSError, TypeError):
            pass
    except (OSError, TypeError):
        pass

    doc = inspect.getdoc(obj)
    if doc:
        lines = [ln for ln in doc.splitlines() if ln.strip()][:15]
        result["doc_preview"] = "\n".join(lines)

    if inspect.ismodule(obj) or inspect.isclass(obj):
        members = [n for n in dir(obj) if not n.startswith("_")]
        result["public_members_count"] = len(members)
        result["public_members_preview"] = members[:40]

    return result


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Inspect Python symbols deterministically (CWD-isolated by default; supports pure --ast mode)."
    )
    parser.add_argument("--env", action="store_true", help="List Python runtime, installed packages, and sibling envs.")
    parser.add_argument(
        "--allow-cwd",
        action="store_true",
        help="Allow importing modules from current working directory (use ONLY in trusted repositories).",
    )
    parser.add_argument(
        "--ast",
        metavar="FILE",
        action="append",
        default=[],
        help="Zero-execution static AST inspection of a local .py file (safe for untrusted code).",
    )
    parser.add_argument("targets", nargs="*", help="Dotted Python module/class/function paths to inspect.")
    args = parser.parse_args(argv)

    cached_envs: list[dict[str, str]] | None = None
    output: dict[str, Any] = {}
    if args.env or (not args.targets and not args.ast):
        env_info = dump_env()
        cached_envs = env_info.get("sibling_python_environments")
        output["environment"] = env_info
    if args.ast:
        output["ast_inspections"] = [inspect_file_ast(p) for p in args.ast]
    if args.targets:
        inspections: list[dict[str, Any]] = []
        for t in args.targets:
            res = resolve_dotted(t, sibling_envs=cached_envs, allow_cwd=args.allow_cwd)
            if cached_envs is None and res.get("status") == "not_installed_or_import_error":
                cached_envs = discover_python_envs()
            inspections.append(res)
        output["inspections"] = inspections

    checks = output.get("ast_inspections", []) + output.get("inspections", [])
    if checks:
        output.update(contract.aggregate(r["verdict"] for r in checks))
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return contract.exit_code(output) if checks else 0


if __name__ == "__main__":
    raise SystemExit(main())
