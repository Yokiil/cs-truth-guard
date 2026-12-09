#!/usr/bin/env python3
"""Deterministic Python & AI library introspection utility for cs-deep-verify.

Prevents API/signature hallucinations by inspecting the actual local Python
environment, package versions, callable signatures, and fuzzy-matching real
attributes when a remembered symbol does not exist.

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


def dump_env() -> dict[str, Any]:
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
    }


def resolve_dotted(target: str) -> dict[str, Any]:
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
        return {
            "target": target,
            "status": "not_installed_or_import_error",
            "package_version": root_version,
            "error": f"{type(last_import_err).__name__}: {last_import_err}",
        }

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
    parser.add_argument("--env", action="store_true", help="List Python runtime and installed AI/CS package versions.")
    parser.add_argument("targets", nargs="*", help="Dotted Python module/class/function paths to inspect.")
    args = parser.parse_args(argv)

    output: dict[str, Any] = {}
    if args.env or not args.targets:
        output["environment"] = dump_env()
    if args.targets:
        output["inspections"] = [resolve_dotted(t) for t in args.targets]

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
