#!/usr/bin/env python3
"""Zero-execution Python code snippet syntax, import & attribute verifier (v0.5.0).

Catches common LLM code-generation hallucinations BEFORE handing a script to the user,
without executing a single line of the candidate snippet:
1. Syntax errors (`ast.parse` with exact line/column diagnostics).
2. Non-existent top-level modules or submodules (`import ghost_pkg`, `from pkg.fake import X`),
   including cross-checking sibling Conda / `.venv` environments when not in active Python.
3. Hallucinated symbols in `from module import Symbol` AND 1-hop attribute references on
   imported modules/classes (`import json; json.dump_string(...)`, `BaseModel.model_to_json`),
   returning fuzzy-matched `closest_real_attributes` suggestions.

Security:
- Never executes the candidate snippet.
- Isolates `sys.path` (excludes CWD by default unless `--allow-cwd` is set).
- Supports `--pure-static` to disable even CWD-isolated `site-packages` reflection and rely
  strictly on `PathFinder.find_spec` + target file `ast.parse`.

Usage:
  python verify_snippet.py path/to/script.py
  python verify_snippet.py --code "import json; print(json.dump_string({'a': 1}))"
  python verify_snippet.py --markdown path/to/draft_response.md
"""

from __future__ import annotations

import argparse
import ast
import difflib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PY_INSPECT_PATH = SCRIPT_DIR / "py_inspect.py"

_pi_spec = importlib.util.spec_from_file_location("py_inspect", PY_INSPECT_PATH)
assert _pi_spec is not None and _pi_spec.loader is not None
py_inspect = importlib.util.module_from_spec(_pi_spec)
_pi_spec.loader.exec_module(py_inspect)

FENCED_PYTHON_RE = re.compile(
    r"```(?:python|py)\s*\r?\n(?P<code>.*?)```",
    re.IGNORECASE | re.DOTALL,
)
STDLIB_NAMES: set[str] = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


def extract_markdown_python_blocks(md_text: str) -> list[str]:
    return [m.group("code") for m in FENCED_PYTHON_RE.finditer(md_text)]


def _static_find_spec(dotted_module: str, search_paths: list[str]) -> importlib.machinery.ModuleSpec | None:
    """Locate a module spec along explicit search_paths without importing parent packages if possible."""
    parts = dotted_module.split(".")
    if parts[0] in sys.builtin_module_names:
        return importlib.machinery.ModuleSpec(parts[0], None)

    curr_paths: list[str] | None = search_paths
    spec: importlib.machinery.ModuleSpec | None = None
    for idx, part in enumerate(parts):
        prefix = ".".join(parts[: idx + 1])
        spec = importlib.machinery.PathFinder.find_spec(prefix, curr_paths)
        if spec is None:
            return None
        if idx < len(parts) - 1:
            if spec.submodule_search_locations is None:
                return None
            curr_paths = list(spec.submodule_search_locations)
    return spec


def _static_exports_from_py_file(py_file: Path) -> set[str] | None:
    """Extract top-level defined/imported names from a .py source file without executing it."""
    if not py_file.is_file() or py_file.suffix.lower() not in (".py", ".pyi"):
        return None
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None

    names: set[str] = set()
    has_dynamic_getattr = False
    has_star_import = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == "__getattr__":
                has_dynamic_getattr = True
            names.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    has_star_import = True
                else:
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)

    if has_dynamic_getattr or has_star_import:
        return None
    return names


def _local_defined_root_modules(cwd: Path | None) -> set[str]:
    if cwd is None or not cwd.is_dir():
        return set()
    local_mods: set[str] = set()
    try:
        for child in cwd.iterdir():
            if child.is_file() and child.suffix == ".py":
                local_mods.add(child.stem)
            elif child.is_dir() and (child / "__init__.py").is_file():
                local_mods.add(child.name)
    except OSError:
        pass
    return local_mods


def verify_python_code(
    code: str,
    *,
    allow_cwd: bool = False,
    pure_static: bool = False,
    cwd: Path | None = None,
    sibling_envs: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    work_dir = (cwd or Path.cwd()).resolve()
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {
            "status": "syntax_error",
            "valid": False,
            "syntax_error": {
                "line": exc.lineno,
                "offset": exc.offset,
                "message": exc.msg,
                "text": (exc.text or "").strip(),
            },
            "issues": [
                {
                    "kind": "syntax_error",
                    "line": exc.lineno,
                    "detail": f"SyntaxError: {exc.msg}",
                }
            ],
        }

    envs = sibling_envs if sibling_envs is not None else py_inspect.discover_python_envs(work_dir)
    local_cwd_mods = _local_defined_root_modules(work_dir) if allow_cwd else set()

    saved_path = list(sys.path)
    try:
        isolated_paths = list(py_inspect.isolate_sys_path(allow_cwd=allow_cwd, cwd=work_dir))
    finally:
        sys.path[:] = saved_path

    issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    checked_imports: list[dict[str, Any]] = []

    # Map local alias -> full dotted module or imported symbol path for 1-hop attribute validation
    alias_to_target: dict[str, str] = {}
    locally_shadowed: set[str] = set()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            locally_shadowed.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    locally_shadowed.add(t.id)

    def _check_module_exists(mod_name: str, lineno: int) -> str:
        """Return 'ok', 'sibling_env', or 'missing'."""
        root = mod_name.split(".")[0]
        if root in STDLIB_NAMES and "." not in mod_name:
            return "ok"
        if allow_cwd and root in local_cwd_mods:
            return "ok"

        spec = _static_find_spec(mod_name, isolated_paths)
        if spec is not None:
            return "ok"

        if not pure_static:
            res = py_inspect.resolve_dotted(mod_name, sibling_envs=envs, allow_cwd=allow_cwd, cwd=work_dir)
            if res["status"] == "found":
                return "ok"
            if res.get("found_in_sibling_envs"):
                warnings.append(
                    {
                        "kind": "installed_in_sibling_env_only",
                        "line": lineno,
                        "symbol": mod_name,
                        "sibling_envs": res["found_in_sibling_envs"],
                        "detail": res.get("hint", ""),
                    }
                )
                return "sibling_env"
            if res["status"] == "attribute_not_found":
                issues.append(
                    {
                        "kind": "missing_submodule_or_attribute",
                        "line": lineno,
                        "symbol": mod_name,
                        "closest_real_attributes": res.get("closest_real_attributes", []),
                    }
                )
                return "missing"
        else:
            alt = py_inspect.find_module_in_other_envs(root, envs)
            if alt:
                warnings.append(
                    {
                        "kind": "installed_in_sibling_env_only",
                        "line": lineno,
                        "symbol": mod_name,
                        "sibling_envs": alt,
                    }
                )
                return "sibling_env"

        issues.append(
            {
                "kind": "module_not_found",
                "line": lineno,
                "module": mod_name,
                "detail": f"Module '{mod_name}' is not installed in active Python or discovered sibling environments.",
            }
        )
        return "missing"

    def _check_symbol_on_target(parent_dotted: str, attr_name: str, lineno: int, origin_kind: str) -> None:
        if attr_name == "*":
            return
        full_dotted = f"{parent_dotted}.{attr_name}"

        # 1. Pure static mode: inspect parent module .py AST if unambiguous
        if pure_static:
            spec = _static_find_spec(full_dotted, isolated_paths)
            if spec is not None:
                return
            parent_spec = _static_find_spec(parent_dotted, isolated_paths)
            if parent_spec and parent_spec.origin and parent_spec.origin.endswith((".py", ".pyi")):
                exports = _static_exports_from_py_file(Path(parent_spec.origin))
                if exports is not None and attr_name not in exports:
                    close = difflib.get_close_matches(attr_name, sorted(exports), n=6, cutoff=0.45)
                    issues.append(
                        {
                            "kind": origin_kind,
                            "line": lineno,
                            "symbol": full_dotted,
                            "missing_attribute": attr_name,
                            "closest_real_attributes": close,
                        }
                    )
            return

        # 2. CWD-isolated reflection via py_inspect (handles C-extensions, class methods, dynamic exports)
        res = py_inspect.resolve_dotted(full_dotted, sibling_envs=envs, allow_cwd=allow_cwd, cwd=work_dir)
        if res["status"] == "attribute_not_found":
            issues.append(
                {
                    "kind": origin_kind,
                    "line": lineno,
                    "symbol": full_dotted,
                    "failed_at_parent": res.get("failed_at_parent", parent_dotted),
                    "missing_attribute": res.get("missing_attribute", attr_name),
                    "closest_real_attributes": res.get("closest_real_attributes", []),
                }
            )

    # Pass 1: Walk all Import and ImportFrom nodes anywhere in AST
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                state = _check_module_exists(alias.name, node.lineno)
                checked_imports.append({"line": node.lineno, "import": alias.name, "state": state})
                if state == "ok":
                    bound_name = alias.asname or alias.name.split(".")[0]
                    target_mod = alias.name if alias.asname else alias.name.split(".")[0]
                    if bound_name not in locally_shadowed:
                        alias_to_target[bound_name] = target_mod
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                # Relative package import inside multi-file package
                continue
            if not node.module:
                continue
            state = _check_module_exists(node.module, node.lineno)
            checked_imports.append({"line": node.lineno, "from_module": node.module, "state": state})
            if state == "ok":
                for alias in node.names:
                    _check_symbol_on_target(node.module, alias.name, node.lineno, "import_symbol_not_found")
                    bound_name = alias.asname or alias.name
                    if alias.name != "*" and bound_name not in locally_shadowed:
                        alias_to_target[bound_name] = f"{node.module}.{alias.name}"

    # Pass 2: Check 1-hop attribute lookups on imported modules/classes (e.g., `json.dump_string`, `BaseModel.model_to_json`)
    seen_attr_checks: set[tuple[str, str, int]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            base_alias = node.value.id
            if base_alias in alias_to_target and not node.attr.startswith("_"):
                parent_target = alias_to_target[base_alias]
                dedup_key = (parent_target, node.attr, node.lineno)
                if dedup_key not in seen_attr_checks:
                    seen_attr_checks.add(dedup_key)
                    _check_symbol_on_target(parent_target, node.attr, node.lineno, "attribute_not_found_on_imported_symbol")

    return {
        "status": "ok" if not issues else "issues_found",
        "valid": len(issues) == 0,
        "execution": "none (snippet never executed)",
        "pure_static": pure_static,
        "cwd_isolated": not allow_cwd,
        "checked_imports_count": len(checked_imports),
        "issues": issues,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Verify Python snippet syntax, imports, and 1-hop API attributes without executing the snippet."
    )
    parser.add_argument("file", nargs="?", default="", help="Optional path to a Python .py file to verify.")
    parser.add_argument("--code", default="", help="Inline Python snippet string to verify.")
    parser.add_argument("--markdown", default="", help="Path to a Markdown file; verifies all ```python blocks.")
    parser.add_argument("--allow-cwd", action="store_true", help="Allow resolving local modules in CWD (trusted repos only).")
    parser.add_argument("--pure-static", action="store_true", help="Pure filesystem/AST check with zero module imports.")
    args = parser.parse_args(argv)

    if args.markdown:
        md_path = Path(args.markdown)
        if not md_path.is_file():
            print(json.dumps({"status": "error", "error": f"Markdown file not found: {args.markdown}"}))
            return 1
        blocks = extract_markdown_python_blocks(md_path.read_text(encoding="utf-8"))
        results = [
            {"block_index": idx, **verify_python_code(blk, allow_cwd=args.allow_cwd, pure_static=args.pure_static)}
            for idx, blk in enumerate(blocks)
        ]
        all_valid = all(r["valid"] for r in results)
        print(json.dumps({"markdown_file": str(md_path), "blocks_checked": len(blocks), "all_valid": all_valid, "results": results}, ensure_ascii=False, indent=2))
        return 0 if all_valid else 1

    if args.code:
        source_code = args.code
    elif args.file:
        fp = Path(args.file)
        if not fp.is_file():
            print(json.dumps({"status": "error", "error": f"File not found: {args.file}"}))
            return 1
        source_code = fp.read_text(encoding="utf-8")
    else:
        source_code = sys.stdin.read()

    report = verify_python_code(source_code, allow_cwd=args.allow_cwd, pure_static=args.pure_static)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
