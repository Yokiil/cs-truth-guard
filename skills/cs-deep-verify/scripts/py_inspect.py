#!/usr/bin/env python3
"""Deterministic Python & AI library introspection utility for cs-deep-verify.

Prevents API/signature hallucinations by inspecting the actual local Python
environment, discovering sibling Conda/.venv virtual environments, extracting
callable signatures, and fuzzy-matching real attributes when a remembered
symbol does not exist.

Usage:
  python py_inspect.py --env
  python py_inspect.py <module_or_dotted_symbol> [more_symbols...]
"""

from __future__ import annotations

import argparse
import difflib
import importlib
import importlib.metadata as metadata
import inspect
import json
import os
from pathlib import Path
import sys
from typing import Any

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
    """Discover workspace virtualenvs (.venv/venv) and local Conda environments."""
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

    # 1. Workspace local virtual environments (walk CWD + up to 2 parents)
    search_dirs = [work_dir, *list(work_dir.parents)[:2]]
    for folder in search_dirs:
        for venv_name in (".venv", "venv", ".conda", "env"):
            cand = folder / venv_name
            if cand.is_dir():
                _register("workspace_venv", f"{folder.name}/{venv_name}", cand)

    # 2. Conda roots inferred from sys.executable, CONDA_PREFIX, ~/.conda/environments.txt, and home roots
    conda_env_roots: list[Path] = []
    exe_parent = Path(sys.executable).resolve().parent
    # e.g. E:\Anaconda3\python.exe -> E:\Anaconda3\envs
    if (exe_parent / "envs").is_dir():
        conda_env_roots.append(exe_parent / "envs")
    # e.g. E:\Anaconda3\envs\myenv\python.exe -> E:\Anaconda3\envs
    if exe_parent.parent.name.lower() == "envs":
        conda_env_roots.append(exe_parent.parent)
    elif exe_parent.parent.parent.name.lower() == "envs":
        conda_env_roots.append(exe_parent.parent.parent)

    conda_prefix = os.environ.get("CONDA_PREFIX")
    if conda_prefix:
        cp = Path(conda_prefix)
        _register("conda", cp.name, cp)
        if (cp / "envs").is_dir():
            conda_env_roots.append(cp / "envs")
        if cp.parent.name.lower() == "envs":
            conda_env_roots.append(cp.parent)

    home = Path.home()
    for folder_name in ("anaconda3", "miniconda3", "miniforge3", "mambaforge"):
        for base in (home / folder_name / "envs", Path(f"C:/{folder_name}/envs"), Path(f"D:/{folder_name}/envs"), Path(f"E:/{folder_name}/envs")):
            if base.is_dir():
                conda_env_roots.append(base)

    for root in conda_env_roots:
        try:
            for child in sorted(root.iterdir()):
                if child.is_dir():
                    _register("conda", child.name, child)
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


def resolve_dotted(target: str, sibling_envs: list[dict[str, str]] | None = None) -> dict[str, Any]:
    parts = [p for p in target.strip().split(".") if p]
    if not parts:
        return {"target": target, "status": "error", "error": "Empty symbol"}

    root_version = get_pkg_version(parts[0])

    # Find deepest importable module prefix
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
        envs = sibling_envs if sibling_envs is not None else discover_python_envs()
        alt_envs = find_module_in_other_envs(parts[0], envs)
        payload: dict[str, Any] = {
            "target": target,
            "status": "not_installed_or_import_error",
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
        return payload

    # Walk remaining attributes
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

    parser = argparse.ArgumentParser(description="Inspect local Python symbols deterministically.")
    parser.add_argument("--env", action="store_true", help="List Python runtime, installed packages, and sibling envs.")
    parser.add_argument("targets", nargs="*", help="Dotted Python module/class/function paths to inspect.")
    args = parser.parse_args(argv)

    sibling_envs = discover_python_envs()
    output: dict[str, Any] = {}
    if args.env or not args.targets:
        output["environment"] = dump_env()
    if args.targets:
        output["inspections"] = [resolve_dotted(t, sibling_envs=sibling_envs) for t in args.targets]

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
