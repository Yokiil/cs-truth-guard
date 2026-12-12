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
from functools import cache
import os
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
    if dotted_module == "os.path":
        dotted_module = os.path.__name__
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

    # Build an inspect.Signature without evaluating defaults or annotations.
    # Unknown decorators can change a callable's public signature.
    if any(not isinstance(d, ast.Name) or d.id not in {"classmethod", "staticmethod"}
           for d in target_fn.decorator_list):
        return None
    args = target_fn.args
    param = inspect.Parameter
    params = []
    positional = args.posonlyargs + args.args
    required = len(positional) - len(args.defaults)
    for i, arg in enumerate(positional):
        kind = param.POSITIONAL_ONLY if i < len(args.posonlyargs) else param.POSITIONAL_OR_KEYWORD
        params.append(param(arg.arg, kind, default=param.empty if i < required else Ellipsis))
    if args.vararg:
        params.append(param(args.vararg.arg, param.VAR_POSITIONAL))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        params.append(param(arg.arg, param.KEYWORD_ONLY, default=param.empty if default is None else Ellipsis))
    if args.kwarg:
        params.append(param(args.kwarg.arg, param.VAR_KEYWORD))
    if is_method_on_class and not is_staticmethod and (method_name is None or is_classmethod) and positional:
        params.pop(0)
    return {
        "is_unbound_instance_method": is_method_on_class and method_name is not None and not is_staticmethod and not is_classmethod,
        "signature": inspect.Signature(params),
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

    @cache
    def _exports(path: Path) -> set[str] | None:
        return _static_exports_from_py_file(path)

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
                exports = _exports(Path(parent_spec.origin))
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

    nodes = list(ast.walk(tree))
    # Pass 1: Walk all Import and ImportFrom nodes anywhere in AST
    for node in nodes:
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
    for node in nodes:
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
    for node in nodes:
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
    for node in nodes:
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

    @cache
    def _signature(target: str, implicit_self: bool = False) -> tuple[inspect.Signature, bool] | None:
        if pure_static:
            parts = target.split(".")
            for idx in range(len(parts) - 1, max(0, len(parts) - 3), -1):
                spec = _static_find_spec(".".join(parts[:idx]), isolated_paths)
                if spec and spec.origin and spec.origin.endswith((".py", ".pyi")):
                    info = _static_callable_spec_from_py_file(Path(spec.origin), *parts[idx:])
                    if info:
                        return info["signature"], implicit_self and info["is_unbound_instance_method"]
            return None

        resolved = _resolve_live_object_isolated(target, allow_cwd=allow_cwd, cwd=work_dir)
        if resolved is None:
            return None
        parent, obj, attr = resolved
        if implicit_self and isinstance(parent, type):
            descriptor = inspect.getattr_static(parent, attr, None)
            if isinstance(descriptor, (staticmethod, classmethod)):
                implicit_self = False
        try:
            return inspect.signature(obj), implicit_self and not isinstance(obj, type)
        except (ValueError, TypeError):
            # CPython's math.log has no inspectable signature on some releases.
            if target == "math.log" and inspect.isbuiltin(obj) and obj.__module__ == "math":
                param = inspect.Parameter
                return inspect.Signature([
                    param("x", param.POSITIONAL_ONLY),
                    param("base", param.POSITIONAL_ONLY, default=Ellipsis),
                ]), False
            return None

    def _check_call(target: str, call: ast.Call, implicit_self: bool) -> str | None:
        resolved = _signature(target, implicit_self)
        if resolved is None:
            return "signature_unavailable"
        sig, bind_self = resolved
        param = inspect.Parameter
        accepted = {p.name for p in sig.parameters.values()
                    if p.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)}
        if bind_self and sig.parameters:
            accepted.discard(next(iter(sig.parameters)))
        open_kwargs = any(p.kind == param.VAR_KEYWORD for p in sig.parameters.values())
        explicit = [kw.arg for kw in call.keywords if kw.arg is not None]
        reason = None
        if open_kwargs and target in FORWARDED_KWARGS_TARGETS:
            delegate, bypass = FORWARDED_KWARGS_TARGETS[target]
            forwarded = None if bypass.intersection(explicit) else _signature(delegate)
            if forwarded is not None:
                params = forwarded[0].parameters.values()
                accepted.update(p.name for p in params if p.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY))
                open_kwargs = any(p.kind == param.VAR_KEYWORD for p in params)
        if open_kwargs and set(explicit) - accepted:
            reason = "forwarded_keywords_unresolved"

        before = len(issues)
        if not open_kwargs:
            for name in explicit:
                if name not in accepted:
                    suggestions = difflib.get_close_matches(name, sorted(accepted), n=5, cutoff=0.4)
                    issues.append({
                        "kind": "invalid_call_keyword_argument", "line": call.lineno, "symbol": target,
                        "unexpected_keyword": name, "signature": str(sig),
                        "closest_valid_parameters": suggestions or sorted(accepted)[:6],
                    })
        if len(issues) != before:
            return None
        unpacked = any(isinstance(arg, ast.Starred) for arg in call.args) or len(explicit) != len(call.keywords)
        if len(set(explicit)) != len(explicit):
            error = "repeated keyword argument"
        elif unpacked:
            return "dynamic_argument_unpacking"
        else:
            # **kwargs does not waive required arguments or positional limits.
            try:
                sig.bind(*([None] * (len(call.args) + int(bind_self))), **dict.fromkeys(explicit))
                return reason
            except TypeError as exc:
                error = str(exc)
        issues.append({
            "kind": "invalid_call_signature", "line": call.lineno, "symbol": target,
            "signature": str(sig), "detail": f"TypeError: {error}",
        })
        return None

    # Pass 3: Validate `ast.Call` keyword arguments & arity on imported functions, classes, and instances
    checked_calls_count = 0
    unresolved: list[dict[str, Any]] = []
    for node in nodes:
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
            elif isinstance(node.func.value, ast.Attribute):
                # Resolve module chains such as os.path.join or np.linalg.norm.
                chain = []
                base = node.func
                while isinstance(base, ast.Attribute):
                    chain.append(base.attr)
                    base = base.value
                if isinstance(base, ast.Name) and base.id in alias_to_target:
                    call_target = ".".join([alias_to_target[base.id], *reversed(chain)])
            elif isinstance(node.func.value, ast.Call):
                cls_info = _resolve_constructor_class(node.func.value.func)
                if cls_info is not None and node.func.attr not in cls_info[1]:
                    _check_symbol_on_target(cls_info[0], node.func.attr, node.lineno, "attribute_not_found_on_imported_symbol")
                    call_target = f"{cls_info[0]}.{node.func.attr}"
                    implicit_self = True

        if not call_target:
            continue
        if call_target in already_missing_symbols or any(
            it.get("symbol") == call_target and it.get("kind") == "attribute_not_found_on_imported_symbol"
            for it in issues
        ):
            # A known missing symbol already has a definitive diagnostic.
            checked_calls_count += 1
            continue
        reason = _check_call(call_target, node, implicit_self)
        if reason:
            unresolved.append({"symbol": call_target, "line": node.lineno, "reason": reason})
        else:
            checked_calls_count += 1

    if issues:
        status, valid = "issues_found", False
    elif unresolved or warnings:
        status, valid = ("partially_verified" if checked_calls_count else "unknown"), None
    else:
        status, valid = "ok", True
    return {
        "status": status,
        "valid": valid,
        "coverage": {
            "calls_detected": checked_calls_count + len(unresolved),
            "calls_checked": checked_calls_count,
            "calls_unresolved": len(unresolved),
        },
        "unresolved": unresolved,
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
        description="Verify Python syntax, imports and API calls without executing the snippet.",
        epilog="Exit 0: checks passed. Exit 1: issues or input error. Exit 2: incomplete verification or CLI usage error."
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
        verdicts = [r["valid"] for r in results]
        all_valid = False if False in verdicts else (True if verdicts and all(verdicts) else None)
        print(json.dumps({"markdown_file": str(md_path), "blocks_checked": len(blocks), "all_valid": all_valid, "results": results}, ensure_ascii=False, indent=2))
        return 2 if all_valid is None else int(not all_valid)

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
    return 2 if report["valid"] is None else int(not report["valid"])


if __name__ == "__main__":
    raise SystemExit(main())
