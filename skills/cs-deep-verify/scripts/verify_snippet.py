#!/usr/bin/env python3
"""Zero-candidate-execution Python snippet syntax, import, attribute & call-signature verifier (v0.7.0).

Catches common LLM code-generation hallucinations BEFORE handing a script to the user,
without executing a single line of the candidate snippet:
1. Syntax errors (`ast.parse` with exact line/column diagnostics).
2. Non-existent top-level modules or submodules (`import ghost_pkg`, `from pkg.fake import X`),
   including cross-checking sibling Conda / `.venv` environments when not in active Python.
3. Hallucinated symbols in `from module import Symbol` AND 1-hop attribute references on
   imported modules/classes/instances (`json.dump_string(...)`, `BaseModel.model_to_json`).
4. Hallucinated function/method keyword arguments & arity mismatches (`subprocess.run(cmd, capture=True)`,
   `Path("a.txt").write_text("hi", append=True)`, `lru_cache(maxsize=128, ttl=60)`,
   `json.dumps(obj, trailing_comma=False)`), returning `closest_valid_parameters` suggestions.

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
import importlib
import importlib.machinery
import importlib.util
import inspect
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

# Stdlib wrappers that accept `**kwargs` purely to forward them to a closed-signature target class.
# Entry format: callable_dotted -> (delegate_dotted, bypass_keywords_that_allow_custom_kwargs)
FORWARDED_KWARGS_TARGETS: dict[str, tuple[str, set[str]]] = {
    "json.dumps": ("json.JSONEncoder", {"cls"}),
    "json.dump": ("json.JSONEncoder", {"cls"}),
    "subprocess.run": ("subprocess.Popen", set()),
    "subprocess.call": ("subprocess.Popen", set()),
    "subprocess.check_call": ("subprocess.Popen", set()),
    "subprocess.check_output": ("subprocess.Popen", set()),
}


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


def _static_callable_spec_from_py_file(
    py_file: Path,
    symbol_name: str,
    method_name: str | None = None,
) -> dict[str, Any] | None:
    """Extract parameter spec from a pure-Python `.py`/`.pyi` file AST without importing it."""
    if not py_file.is_file() or py_file.suffix.lower() not in (".py", ".pyi"):
        return None
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None

    target_fn: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    is_method_on_class = False
    is_staticmethod = False
    is_classmethod = False

    for node in tree.body:
        if method_name is None and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol_name:
            target_fn = node
            break
        if isinstance(node, ast.ClassDef) and node.name == symbol_name:
            target_method = method_name or "__init__"
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == target_method:
                    target_fn = item
                    is_method_on_class = True
                    decs = {
                        (d.id if isinstance(d, ast.Name) else (d.attr if isinstance(d, ast.Attribute) else ""))
                        for d in item.decorator_list
                    }
                    is_staticmethod = "staticmethod" in decs
                    is_classmethod = "classmethod" in decs
                    break
            break

    if target_fn is None:
        return None

    fn_args = target_fn.args
    posonly = [a.arg for a in getattr(fn_args, "posonlyargs", [])]
    normal = [a.arg for a in fn_args.args]
    kwonly = [a.arg for a in fn_args.kwonlyargs]
    all_pos = posonly + normal

    strip_first = is_method_on_class and not is_staticmethod and (method_name is None or is_classmethod)
    effective_pos = all_pos[1:] if (strip_first and all_pos) else all_pos
    effective_normal = normal[1:] if (strip_first and not posonly and normal) else normal

    return {
        "has_var_keyword": fn_args.kwarg is not None,
        "has_var_positional": fn_args.vararg is not None,
        "accepted_keywords": set(effective_normal) | set(kwonly),
        "all_positional_names": effective_pos,
        "posonly_names": set(posonly[1:] if (strip_first and posonly) else posonly),
        "is_unbound_instance_method": is_method_on_class and method_name is not None and not is_staticmethod and not is_classmethod,
        "signature": f"({', '.join(effective_pos + (['*' + fn_args.vararg.arg] if fn_args.vararg else (['*'] if kwonly else [])) + kwonly + (['**' + fn_args.kwarg.arg] if fn_args.kwarg else []))})",
    }


def _resolve_live_object_isolated(
    dotted_path: str,
    *,
    allow_cwd: bool,
    cwd: Path,
) -> tuple[Any, Any, str] | None:
    """Import and traverse `dotted_path` under CWD isolation, returning `(parent_obj, target_obj, last_attr)`."""
    parts = [p for p in dotted_path.split(".") if p]
    if not parts:
        return None
    saved = list(sys.path)
    try:
        sys.path[:] = py_inspect.isolate_sys_path(allow_cwd=allow_cwd, cwd=cwd)
        mod_obj = None
        split_idx = 0
        for idx in range(len(parts), 0, -1):
            cand = ".".join(parts[:idx])
            try:
                mod_obj = importlib.import_module(cand)
                split_idx = idx
                break
            except Exception:
                continue
        if mod_obj is None:
            return None
        curr = mod_obj
        parent = None
        last_attr = parts[-1]
        for attr in parts[split_idx:]:
            parent = curr
            if not hasattr(curr, attr):
                return None
            curr = getattr(curr, attr)
            last_attr = attr
        return (parent, curr, last_attr)
    finally:
        sys.path[:] = saved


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

    cached_envs: list[dict[str, str]] | None = sibling_envs

    def _get_sibling_envs() -> list[dict[str, str]]:
        nonlocal cached_envs
        if cached_envs is None:
            cached_envs = py_inspect.discover_python_envs(work_dir)
        return cached_envs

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
            res = py_inspect.resolve_dotted(mod_name, sibling_envs=_get_sibling_envs(), allow_cwd=allow_cwd, cwd=work_dir)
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
            alt = py_inspect.find_module_in_other_envs(root, _get_sibling_envs())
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
        res = py_inspect.resolve_dotted(full_dotted, sibling_envs=cached_envs, allow_cwd=allow_cwd, cwd=work_dir)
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

    # Pass 2.5: Track local subclasses of imported classes & unambiguous single-assigned local instances
    # Example: `class User(BaseModel): ...; u = User(id=1); u.model_dump_json(pretty=True)`
    # Example: `p = Path("a.txt"); p.write_text("hi", append=True)`
    local_subclass_map: dict[str, tuple[str, set[str]]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            defined_methods = {
                item.name
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Assign, ast.AnnAssign))
                and hasattr(item, "name")
            }
            for item in node.body:
                if isinstance(item, ast.Assign):
                    for t in item.targets:
                        if isinstance(t, ast.Name):
                            defined_methods.add(t.id)
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    defined_methods.add(item.target.id)
            for base in node.bases:
                base_dotted: str | None = None
                if isinstance(base, ast.Name) and base.id in alias_to_target:
                    base_dotted = alias_to_target[base.id]
                elif isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and base.value.id in alias_to_target:
                    base_dotted = f"{alias_to_target[base.value.id]}.{base.attr}"
                if base_dotted:
                    local_subclass_map[node.name] = (base_dotted, defined_methods)
                    break

    def _resolve_constructor_class(call_func: ast.AST) -> tuple[str, set[str]] | None:
        if isinstance(call_func, ast.Name):
            if call_func.id in local_subclass_map:
                return local_subclass_map[call_func.id]
            if call_func.id in alias_to_target:
                return (alias_to_target[call_func.id], set())
        elif isinstance(call_func, ast.Attribute) and isinstance(call_func.value, ast.Name):
            if call_func.value.id in alias_to_target:
                return (f"{alias_to_target[call_func.value.id]}.{call_func.attr}", set())
        return None

    assign_counts: dict[str, int] = {}
    candidate_instances: dict[str, tuple[str, set[str]]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            var_name = node.targets[0].id
            assign_counts[var_name] = assign_counts.get(var_name, 0) + 1
            if isinstance(node.value, ast.Call):
                cls_info = _resolve_constructor_class(node.value.func)
                if cls_info is not None:
                    candidate_instances[var_name] = cls_info
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            var_name = node.target.id
            assign_counts[var_name] = assign_counts.get(var_name, 0) + 1
            if isinstance(node.value, ast.Call):
                cls_info = _resolve_constructor_class(node.value.func)
                if cls_info is not None:
                    candidate_instances[var_name] = cls_info

    instance_var_to_class: dict[str, tuple[str, set[str]]] = {
        k: v for k, v in candidate_instances.items() if assign_counts.get(k, 0) == 1
    }

    already_missing_symbols = {
        str(it.get("symbol") or it.get("module") or "")
        for it in issues
    }

    def _check_call_arguments_pure_static(
        callable_dotted: str,
        call_node: ast.Call,
        *,
        implicit_self: bool,
    ) -> None:
        explicit_kws = [kw.arg for kw in call_node.keywords if kw.arg is not None]
        if not explicit_kws:
            return
        parts = callable_dotted.split(".")
        spec_info: dict[str, Any] | None = None
        for idx in range(len(parts) - 1, 0, -1):
            mod_cand = ".".join(parts[:idx])
            rem = parts[idx:]
            if len(rem) not in (1, 2):
                continue
            mspec = _static_find_spec(mod_cand, isolated_paths)
            if mspec and mspec.origin and mspec.origin.endswith((".py", ".pyi")):
                spec_info = _static_callable_spec_from_py_file(
                    Path(mspec.origin),
                    rem[0],
                    rem[1] if len(rem) == 2 else None,
                )
                if spec_info is not None:
                    break

        if spec_info is None:
            return

        accepted_kws = set(spec_info["accepted_keywords"])
        if implicit_self and spec_info.get("is_unbound_instance_method") and spec_info["all_positional_names"]:
            accepted_kws.discard(spec_info["all_positional_names"][0])

        has_varkw = bool(spec_info["has_var_keyword"])
        if has_varkw and callable_dotted in FORWARDED_KWARGS_TARGETS:
            delegate_dotted, bypass_kws = FORWARDED_KWARGS_TARGETS[callable_dotted]
            if not (set(explicit_kws) & bypass_kws):
                d_parts = delegate_dotted.split(".")
                d_mspec = _static_find_spec(".".join(d_parts[:-1]), isolated_paths)
                if d_mspec and d_mspec.origin and d_mspec.origin.endswith((".py", ".pyi")):
                    d_spec = _static_callable_spec_from_py_file(Path(d_mspec.origin), d_parts[-1], None)
                    if d_spec and not d_spec["has_var_keyword"]:
                        accepted_kws |= set(d_spec["accepted_keywords"])
                        has_varkw = False

        if has_varkw:
            return

        for kw_name in explicit_kws:
            if kw_name not in accepted_kws:
                suggestions = difflib.get_close_matches(kw_name, sorted(accepted_kws), n=5, cutoff=0.4)
                issues.append(
                    {
                        "kind": "invalid_call_keyword_argument",
                        "line": call_node.lineno,
                        "symbol": callable_dotted,
                        "unexpected_keyword": kw_name,
                        "signature": spec_info["signature"],
                        "closest_valid_parameters": suggestions or sorted(accepted_kws)[:6],
                    }
                )

    def _check_call_arguments_live(
        callable_dotted: str,
        call_node: ast.Call,
        *,
        implicit_self: bool,
    ) -> None:
        resolved = _resolve_live_object_isolated(callable_dotted, allow_cwd=allow_cwd, cwd=work_dir)
        if resolved is None:
            return
        parent_obj, target_obj, last_attr = resolved
        if not callable(target_obj):
            return

        effective_implicit_self = implicit_self
        if implicit_self and isinstance(parent_obj, type):
            raw_attr = inspect.getattr_static(parent_obj, last_attr, None)
            if isinstance(raw_attr, (staticmethod, classmethod)):
                effective_implicit_self = False
        elif isinstance(target_obj, type):
            effective_implicit_self = False

        try:
            sig = inspect.signature(target_obj)
        except (ValueError, TypeError):
            return

        params = list(sig.parameters.values())
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        accepted_kws = {
            p.name
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        if effective_implicit_self and params and params[0].kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            accepted_kws.discard(params[0].name)

        explicit_kws = [kw.arg for kw in call_node.keywords if kw.arg is not None]

        # Handle stdlib wrappers (`json.dumps`, `subprocess.run`) that forward `**kwargs` to a closed target
        enforced_closed_kwargs = not has_var_kw
        if has_var_kw and callable_dotted in FORWARDED_KWARGS_TARGETS:
            delegate_dotted, bypass_kws = FORWARDED_KWARGS_TARGETS[callable_dotted]
            if not (set(explicit_kws) & bypass_kws):
                del_res = _resolve_live_object_isolated(delegate_dotted, allow_cwd=allow_cwd, cwd=work_dir)
                if del_res is not None:
                    try:
                        del_sig = inspect.signature(del_res[1])
                        del_params = list(del_sig.parameters.values())
                        if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in del_params):
                            accepted_kws |= {
                                p.name
                                for p in del_params
                                if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                            }
                            enforced_closed_kwargs = True
                    except (ValueError, TypeError):
                        pass

        bad_kw_found = False
        if enforced_closed_kwargs:
            for kw_name in explicit_kws:
                if kw_name not in accepted_kws:
                    bad_kw_found = True
                    suggestions = difflib.get_close_matches(kw_name, sorted(accepted_kws), n=5, cutoff=0.4)
                    issues.append(
                        {
                            "kind": "invalid_call_keyword_argument",
                            "line": call_node.lineno,
                            "symbol": callable_dotted,
                            "unexpected_keyword": kw_name,
                            "signature": str(sig),
                            "closest_valid_parameters": suggestions or sorted(accepted_kws)[:6],
                        }
                    )

        # Positional / required-argument arity check when no `*args` / `**kwargs` unpacking is used at call site
        has_starred_pos = any(isinstance(a, ast.Starred) for a in call_node.args)
        has_unpacked_kw = any(kw.arg is None for kw in call_node.keywords)
        if not bad_kw_found and not has_starred_pos and not has_unpacked_kw and not has_var_kw:
            dummy_pos = ([object()] if effective_implicit_self else []) + [object() for _ in call_node.args]
            dummy_kws = {kw.arg: object() for kw in call_node.keywords if kw.arg is not None}
            try:
                sig.bind(*dummy_pos, **dummy_kws)
            except TypeError as exc:
                issues.append(
                    {
                        "kind": "invalid_call_signature",
                        "line": call_node.lineno,
                        "symbol": callable_dotted,
                        "signature": str(sig),
                        "detail": f"TypeError: {exc}",
                    }
                )

    # Pass 3: Validate `ast.Call` keyword arguments & arity on imported functions, classes, and instances
    checked_calls_count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call_target: str | None = None
        implicit_self = False

        if isinstance(node.func, ast.Name) and node.func.id in alias_to_target:
            call_target = alias_to_target[node.func.id]
        elif isinstance(node.func, ast.Attribute) and not node.func.attr.startswith("_"):
            if isinstance(node.func.value, ast.Name):
                base_id = node.func.value.id
                if base_id in alias_to_target:
                    call_target = f"{alias_to_target[base_id]}.{node.func.attr}"
                elif base_id in instance_var_to_class:
                    cls_dotted, overridden = instance_var_to_class[base_id]
                    if node.func.attr not in overridden:
                        _check_symbol_on_target(cls_dotted, node.func.attr, node.lineno, "attribute_not_found_on_imported_symbol")
                        call_target = f"{cls_dotted}.{node.func.attr}"
                        implicit_self = True
            elif isinstance(node.func.value, ast.Call):
                cls_info = _resolve_constructor_class(node.func.value.func)
                if cls_info is not None and node.func.attr not in cls_info[1]:
                    _check_symbol_on_target(cls_info[0], node.func.attr, node.lineno, "attribute_not_found_on_imported_symbol")
                    call_target = f"{cls_info[0]}.{node.func.attr}"
                    implicit_self = True

        if not call_target or call_target in already_missing_symbols:
            continue
        if any(it.get("symbol") == call_target and it.get("line") == node.lineno for it in issues):
            continue

        checked_calls_count += 1
        if pure_static:
            _check_call_arguments_pure_static(call_target, node, implicit_self=implicit_self)
        else:
            _check_call_arguments_live(call_target, node, implicit_self=implicit_self)

    return {
        "status": "ok" if not issues else "issues_found",
        "valid": len(issues) == 0,
        "execution": "none (snippet never executed)",
        "pure_static": pure_static,
        "cwd_isolated": not allow_cwd,
        "checked_imports_count": len(checked_imports),
        "checked_calls_count": checked_calls_count,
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
