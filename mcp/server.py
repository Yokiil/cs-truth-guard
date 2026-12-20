#!/usr/bin/env python3
"""Zero-dependency Model Context Protocol (MCP) JSON-RPC 2.0 stdio server for cs-truth-guard.

Supports both standard MCP newline-delimited JSON-RPC 2.0 messages (2024-11-05 / 2025-03-26)
and LSP-style ``Content-Length: <N>\\r\\n\\r\\n`` framed messages, auto-detecting framing per
incoming message and replying in matching framing while strictly isolating ``sys.stdout`` (and
OS file descriptor 1) so helper output can never corrupt protocol frames.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, BinaryIO, Callable

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
PLUGIN_JSON_PATH = REPO_ROOT / "plugin.json"
SCRIPTS_DIR = REPO_ROOT / "skills" / "cs-deep-verify" / "scripts"

# Remove mcp/ script directory from sys.path so `import server` in user snippets never resolves mcp/server.py.
def _remove_script_dir_from_sys_path() -> None:
    cleaned: list[str] = []
    for entry in sys.path:
        if not entry:
            cleaned.append(entry)
            continue
        try:
            if Path(entry).resolve() == HERE:
                continue
        except OSError:
            pass
        cleaned.append(entry)
    sys.path[:] = cleaned


_remove_script_dir_from_sys_path()

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {
        "2024-11-05",
        "2025-03-26",
        "2025-06-18",
        "2025-11-25",
    }
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_HEADER_LINE_BYTES = 8192
MAX_HEADER_COUNT = 32
_HEADER_START_RE = re.compile(rb"^(?:content-length|content-type)\s*:", re.IGNORECASE)

REGISTRIES = ("arxiv", "openalex", "doi", "pypi", "npm", "github", "url")
DELIVERY_POLICIES = ("fast", "balanced", "strict")
DELIVERY_KINDS = ("tests", "build", "push")
RECORD_RUNNERS = ("begin", "pytest", "node-test", "npm-build", "python-build", "remote")


def _load_contract():
    contract_key = "_cs_truth_guard_truth_contract"
    existing = sys.modules.get(contract_key)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(contract_key, SCRIPTS_DIR / "truth_contract.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load truth_contract.py from {SCRIPTS_DIR}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[contract_key] = mod
    spec.loader.exec_module(mod)
    return mod


contract = _load_contract()


def read_plugin_metadata() -> tuple[str, str]:
    """Read server name and version from ``../plugin.json``."""
    try:
        data = json.loads(PLUGIN_JSON_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            name = str(data.get("name") or "cs-truth-guard")
            version = str(data.get("version") or "0.10.0")
            return name, version
    except (OSError, json.JSONDecodeError):
        pass
    return "cs-truth-guard", "0.10.0"


class JsonRpcError(Exception):
    """Protocol-level JSON-RPC 2.0 error."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class ProtocolFramingError(JsonRpcError):
    """Malformed stdio framing error mapped to JSON-RPC Parse error (-32700)."""

    def __init__(self, message: str, framing: str = "content-length") -> None:
        super().__init__(PARSE_ERROR, message)
        self.framing = framing


class ToolExecutionError(Exception):
    """Runtime error inside a valid tool call, reported via ``isError: True``."""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(str(payload.get("error") or payload.get("reason") or "Tool execution failed"))
        self.payload = payload


@contextmanager
def _pushd(target: Path):
    """Python 3.10-compatible working directory context manager."""
    prev: str | None = None
    try:
        prev = os.getcwd()
    except OSError:
        prev = None
    changed = False
    if target.is_dir():
        try:
            os.chdir(target)
            changed = True
        except OSError:
            changed = False
    try:
        yield
    finally:
        if changed and prev is not None:
            try:
                os.chdir(prev)
            except OSError:
                pass


@contextmanager
def _capture_helper_stdout():
    """Capture any accidental Python stdout writes during tool execution and forward to stderr."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            yield buf
        finally:
            leaked = buf.getvalue()
            if leaked and sys.stderr is not None:
                try:
                    sys.stderr.write(leaked)
                    sys.stderr.flush()
                except OSError:
                    pass


def validate_against_schema(value: Any, schema: dict[str, Any], path: str = "arguments") -> None:
    """Validate incoming JSON arguments against the tool's MCP ``inputSchema``."""
    expected_type = schema.get("type")

    if expected_type == "object":
        if not isinstance(value, dict):
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: '{path}' must be an object")
        properties = schema.get("properties") or {}
        required = schema.get("required") or []
        for req_key in required:
            if req_key not in value or value[req_key] is None:
                raise JsonRpcError(INVALID_PARAMS, f"Invalid params: missing required field '{path}.{req_key}'")
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(value.keys()) - set(properties.keys()))
            if unknown:
                raise JsonRpcError(
                    INVALID_PARAMS,
                    f"Invalid params: unexpected field(s) in '{path}': {', '.join(unknown)}",
                )
        for key, item_val in value.items():
            if item_val is None and key not in required:
                continue
            prop_schema = properties.get(key)
            if prop_schema is not None:
                validate_against_schema(item_val, prop_schema, f"{path}.{key}")
        return

    if expected_type == "string":
        if not isinstance(value, str):
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: '{path}' must be a string")
        min_len = schema.get("minLength")
        if isinstance(min_len, int) and (len(value) < min_len or (min_len > 0 and not value.strip())):
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: '{path}' must be a non-empty string")
        allowed = schema.get("enum")
        if allowed is not None and value not in allowed:
            raise JsonRpcError(
                INVALID_PARAMS,
                f"Invalid params: '{path}' must be one of {list(allowed)}",
            )
        return

    if expected_type == "boolean":
        if not isinstance(value, bool):
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: '{path}' must be a boolean")
        return

    if expected_type == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: '{path}' must be an integer")
        return

    if expected_type == "array":
        if not isinstance(value, list):
            raise JsonRpcError(INVALID_PARAMS, f"Invalid params: '{path}' must be an array")
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(value) < min_items:
            raise JsonRpcError(
                INVALID_PARAMS,
                f"Invalid params: '{path}' must contain at least {min_items} item(s)",
            )
        max_items = schema.get("maxItems")
        if isinstance(max_items, int) and len(value) > max_items:
            raise JsonRpcError(
                INVALID_PARAMS,
                f"Invalid params: '{path}' must contain at most {max_items} item(s)",
            )
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, elem in enumerate(value):
                validate_against_schema(elem, item_schema, f"{path}[{idx}]")
        return


def _build_tool_definitions(*, enable_record: bool) -> list[dict[str, Any]]:
    non_empty_str_array: dict[str, Any] = {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
    }
    delivery_fields: dict[str, Any] = {
        "project_root": {
            "type": "string",
            "description": "Optional workspace root directory override (defaults to server --root or CWD).",
        },
        "since": {
            "type": "string",
            "description": "Optional 32-hex local truth_record begin token (implies diff).",
        },
        "require": {
            "type": "array",
            "items": {"type": "string", "enum": list(DELIVERY_KINDS)},
            "description": "Require recorded local execution evidence kinds.",
        },
        "policy": {
            "type": "string",
            "enum": list(DELIVERY_POLICIES),
            "description": "Verification policy (defaults to 'balanced').",
        },
    }

    tools: list[dict[str, Any]] = [
        {
            "name": "truth_check",
            "description": (
                "Combined zero-execution preflight for Python code, Markdown drafts, workspace "
                "paths/scripts/dependencies, Git diffs, delivery claims, and explicit local CLI "
                "or public registry checks."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **delivery_fields,
                    "diff": {
                        "type": "boolean",
                        "description": "Check the Git worktree (staged, unstaged, untracked) at the workspace root.",
                    },
                    "draft": {
                        "type": "string",
                        "description": "Markdown draft containing Python blocks, project claims, or delivery claims.",
                    },
                    "code": {
                        "type": "string",
                        "description": "Additional inline Python source snippet to verify.",
                    },
                    "pure_static": {
                        "type": "boolean",
                        "description": "Defaults to true. Set false to allow CWD-isolated installed module imports.",
                    },
                    "check_paths": {
                        **non_empty_str_array,
                        "description": "Repo-relative file or directory paths to verify.",
                    },
                    "check_scripts": {
                        **non_empty_str_array,
                        "description": "Script names in package.json or Makefile to verify.",
                    },
                    "check_deps": {
                        **non_empty_str_array,
                        "description": "Package names to verify against declared project manifests.",
                    },
                    "commands": {
                        **non_empty_str_array,
                        "description": "Explicit local CLI commands whose flags should be checked via --help.",
                    },
                    "registry_checks": {
                        "type": "array",
                        "maxItems": 10,
                        "items": {
                            "type": "object",
                            "properties": {
                                "registry": {"type": "string", "enum": list(REGISTRIES)},
                                "query": {"type": "string", "minLength": 1},
                            },
                            "required": ["registry", "query"],
                            "additionalProperties": False,
                        },
                        "description": "Explicit external registry or URL checks (up to 10).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "truth_verify_diff",
            "description": (
                "Review final Git worktree changes (staged, unstaged, and untracked), statically check "
                "changed source/manifest files, and evaluate recorded local delivery evidence without "
                "executing tests, builds, or remote checks."
            ),
            "inputSchema": {
                "type": "object",
                "properties": delivery_fields,
                "additionalProperties": False,
            },
        },
        {
            "name": "truth_verify_project",
            "description": (
                "Inspect workspace manifests (package.json, pyproject.toml, go.mod, Cargo.toml, Makefile), "
                "generate a ranked repo_map of files and symbols, batch-read up to 8 workspace text files "
                "(blocking .env and secret files), or verify repo paths, scripts, and dependencies."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": {
                        "type": "string",
                        "description": "Workspace root directory (defaults to server --root or CWD).",
                    },
                    "repo_map": {
                        "type": "boolean",
                        "description": "Include a ranked map of repository files, line counts, and top-level symbols.",
                    },
                    "read_files": {
                        "type": "array",
                        "maxItems": 64,
                        "items": {"type": "string", "minLength": 1},
                        "description": (
                            "Read up to 8 workspace-relative text files per batch with line numbers "
                            "(extra paths are returned in deferred_next_batch; blocks .env and outside paths)."
                        ),
                    },
                    "summary_only": {
                        "type": "boolean",
                        "description": "Return only the compact project manifest, scripts, and dependencies overview.",
                    },
                    "check_paths": {
                        **non_empty_str_array,
                        "description": "Repo-relative file or directory paths to verify.",
                    },
                    "check_scripts": {
                        **non_empty_str_array,
                        "description": "Script names in package.json or Makefile to verify.",
                    },
                    "check_deps": {
                        **non_empty_str_array,
                        "description": "Third-party package names to check against declared project dependencies.",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "truth_verify_snippet",
            "description": (
                "Verify Python snippet syntax, imports, 1-hop attributes, and call signatures/kwargs "
                "without executing a single line of candidate code."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Inline Python source snippet to verify.",
                    },
                    "pure_static": {
                        "type": "boolean",
                        "description": "Use pure filesystem/AST inspection with zero site-packages imports.",
                    },
                    "allow_cwd": {
                        "type": "boolean",
                        "description": "Allow resolving local modules in CWD (trusted repositories only; default false).",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Optional subproject directory (defaults to server --root or CWD).",
                    },
                },
                "required": ["code"],
                "additionalProperties": False,
            },
        },
        {
            "name": "truth_verify_cli_flags",
            "description": (
                "Non-destructively verify whether CLI or Windows PowerShell flags/parameters exist in "
                "the locally installed binary via --help or Get-Command."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Full CLI or PowerShell command line to validate.",
                    },
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        },
        {
            "name": "truth_verify_registry",
            "description": (
                "Query authoritative public registries to verify papers (arxiv, openalex, doi), "
                "packages (pypi, npm), GitHub repositories (github), or public URLs (url, with SSRF guard)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "registry": {
                        "type": "string",
                        "enum": list(REGISTRIES),
                        "description": "Target authoritative registry or URL verifier.",
                    },
                    "queries": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 10,
                        "items": {"type": "string", "minLength": 1},
                        "description": "1 to 10 IDs, paper titles, DOIs, package names, owner/repo strings, or URLs.",
                    },
                },
                "required": ["registry", "queries"],
                "additionalProperties": False,
            },
        },
        {
            "name": "truth_env_snapshot",
            "description": (
                "Collect a compact deterministic snapshot of the local OS, active Python, sibling "
                "Conda/.venv environments, core CLI tool versions, and installed AI/CS packages."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {
                        "type": "string",
                        "description": "Optional workspace directory override (defaults to server --root or CWD).",
                    },
                },
                "additionalProperties": False,
            },
        },
    ]

    if enable_record:
        tools.append(
            {
                "name": "truth_record",
                "description": (
                    "Explicitly record a local baseline token or execute an allowlisted test/build/remote "
                    "observation into .git/cs-truth-guard/ (available only when --enable-record is set)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "runner": {
                            "type": "string",
                            "enum": list(RECORD_RUNNERS),
                            "description": "Allowlisted recorder action or runner.",
                        },
                        "args": {
                            **non_empty_str_array,
                            "description": "Optional workspace-relative test paths or allowed pytest flags.",
                        },
                        "project_root": {
                            "type": "string",
                            "description": "Optional workspace root directory override (defaults to server --root or CWD).",
                        },
                    },
                    "required": ["runner"],
                    "additionalProperties": False,
                },
            }
        )

    return tools


class TruthGuardMcpServer:
    """In-process MCP JSON-RPC 2.0 dispatcher backed by ``truth_contract.load_script``."""

    def __init__(self, *, root: Path | None = None, enable_record: bool = False) -> None:
        self.default_root = (root if root is not None else Path.cwd()).expanduser().resolve()
        self.enable_record = bool(enable_record)
        self.server_name, self.server_version = read_plugin_metadata()
        self._tools = _build_tool_definitions(enable_record=self.enable_record)
        self._tool_schemas = {t["name"]: t["inputSchema"] for t in self._tools}
        self._repo_map_caches: dict[str, dict[str, Any]] = {}

        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "truth_check": self._call_truth_check,
            "truth_verify_diff": self._call_truth_verify_diff,
            "truth_verify_project": self._call_truth_verify_project,
            "truth_verify_snippet": self._call_truth_verify_snippet,
            "truth_verify_cli_flags": self._call_truth_verify_cli_flags,
            "truth_verify_registry": self._call_truth_verify_registry,
            "truth_env_snapshot": self._call_truth_env_snapshot,
        }
        if self.enable_record:
            self._handlers["truth_record"] = self._call_truth_record

    def _resolve_workspace_root(self, explicit: str | None = None, *, tool_name: str) -> Path:
        if explicit is None or not explicit.strip():
            target = self.default_root
        else:
            raw = Path(explicit.strip()).expanduser()
            target = (raw if raw.is_absolute() else (self.default_root / raw)).resolve()
        if not target.is_dir():
            raise ToolExecutionError(
                {
                    **contract.result("FAIL"),
                    "tool": tool_name,
                    "status": "error",
                    "error": f"Workspace root directory not found: {target}",
                }
            )
        return target

    def _call_truth_check(self, args: dict[str, Any]) -> dict[str, Any]:
        ws_root = self._resolve_workspace_root(args.get("project_root"), tool_name="truth_check")
        tc = contract.load_script("truth_check")
        since = args.get("since")
        if isinstance(since, str):
            since = since.strip() or None
        try:
            return tc.truth_check(
                ws_root,
                draft=args.get("draft") or "",
                code=args.get("code") or "",
                pure_static=args.get("pure_static", True) if args.get("pure_static") is not None else True,
                check_paths=args.get("check_paths"),
                check_scripts=args.get("check_scripts"),
                check_deps=args.get("check_deps"),
                commands=args.get("commands"),
                registry_checks=args.get("registry_checks"),
                diff=bool(args.get("diff", False)),
                since=since,
                require=args.get("require"),
                policy=args.get("policy") or "balanced",
            )
        except (OSError, ValueError, TypeError) as exc:
            raise ToolExecutionError(
                {
                    "tool": "truth_check",
                    "status": "input_error",
                    **contract.result("UNKNOWN"),
                    "error": str(exc),
                }
            ) from exc

    def _call_truth_verify_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        ws_root = self._resolve_workspace_root(args.get("project_root"), tool_name="truth_verify_diff")
        tc = contract.load_script("truth_check")
        since = args.get("since")
        if isinstance(since, str):
            since = since.strip() or None
        try:
            return tc.truth_check(
                ws_root,
                diff=True,
                since=since,
                require=args.get("require"),
                policy=args.get("policy") or "balanced",
            )
        except (OSError, ValueError, TypeError) as exc:
            raise ToolExecutionError(
                {
                    "tool": "truth_verify_diff",
                    "status": "input_error",
                    **contract.result("UNKNOWN"),
                    "error": str(exc),
                }
            ) from exc

    def _call_truth_verify_project(self, args: dict[str, Any]) -> dict[str, Any]:
        ws_root = self._resolve_workspace_root(args.get("project_root"), tool_name="verify_project")
        vp = contract.load_script("verify_project")
        repo_map = args.get("repo_map") is True
        summary_only = args.get("summary_only") is True
        read_files = [p.strip() for p in (args.get("read_files") or []) if p.strip()]
        check_paths = [p.strip() for p in (args.get("check_paths") or []) if p.strip()]
        check_scripts = [s.strip() for s in (args.get("check_scripts") or []) if s.strip()]
        check_deps = [d.strip() for d in (args.get("check_deps") or []) if d.strip()]

        has_checks = bool(check_paths or check_scripts or check_deps)
        if (summary_only or repo_map or read_files) and not has_checks:
            root_key = str(ws_root)
            if root_key not in self._repo_map_caches and len(self._repo_map_caches) >= 8:
                self._repo_map_caches.pop(next(iter(self._repo_map_caches)))
            cache = self._repo_map_caches.setdefault(root_key, {})
            return vp.read_project(
                ws_root,
                repo_map=repo_map,
                summary_only=summary_only,
                read_files=read_files,
                cache=cache,
            )

        report = vp.verify_project_claims(
            ws_root,
            check_paths=check_paths or None,
            check_scripts=check_scripts or None,
            check_deps=check_deps or None,
            include_repo_map=repo_map,
        )
        if read_files:
            report["batch_read"] = vp.batch_read_workspace_files(ws_root, read_files)
        return report

    def _call_truth_verify_snippet(self, args: dict[str, Any]) -> dict[str, Any]:
        ws_root = self._resolve_workspace_root(args.get("cwd"), tool_name="verify_snippet")
        vs = contract.load_script("verify_snippet")
        allow_cwd = args.get("allow_cwd") is True
        saved_sys_path = list(sys.path)
        try:
            if allow_cwd and str(ws_root) not in sys.path:
                sys.path.insert(0, str(ws_root))
            return vs.verify_python_code(
                args["code"],
                pure_static=args.get("pure_static") is True,
                allow_cwd=allow_cwd,
                cwd=ws_root,
            )
        finally:
            sys.path[:] = saved_sys_path

    def _call_truth_verify_cli_flags(self, args: dict[str, Any]) -> dict[str, Any]:
        vcf = contract.load_script("verify_cli_flags")
        command = args["command"].strip()
        return vcf.verify_command_flags(command)

    def _call_truth_verify_registry(self, args: dict[str, Any]) -> dict[str, Any]:
        vr = contract.load_script("verify_registry")
        registry = args["registry"]
        queries = [q.strip() for q in args["queries"]]
        verify_fn = getattr(vr, f"verify_{registry}")
        results = [{"tool": "verify_registry", **verify_fn(q)} for q in queries]
        return {
            "tool": "verify_registry",
            "registry": registry,
            "results": results,
            **contract.aggregate(r["verdict"] for r in results),
        }

    def _call_truth_env_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        explicit_cwd = args.get("cwd")
        if explicit_cwd is not None and explicit_cwd.strip():
            ws_root = self._resolve_workspace_root(explicit_cwd, tool_name="env_snapshot")
        else:
            ws_root = self.default_root
        es = contract.load_script("env_snapshot")
        with _pushd(ws_root):
            return es.collect_snapshot()

    def _call_truth_record(self, args: dict[str, Any]) -> dict[str, Any]:
        ws_root = self._resolve_workspace_root(args.get("project_root"), tool_name="truth_record")
        tr = contract.load_script("truth_record")
        runner = args["runner"]
        extra_args = [a.strip() for a in (args.get("args") or [])]
        try:
            return tr.record(ws_root, runner, extra_args)
        except (tr.Unavailable, OSError, ValueError) as exc:
            reason = str(exc) if not isinstance(exc, OSError) else "io_error"
            raise ToolExecutionError(
                {
                    "tool": "truth_record",
                    "status": "record_unavailable",
                    "reason": reason,
                }
            ) from exc

    def _dispatch_method(self, method: str, params: Any) -> dict[str, Any]:
        if method == "initialize":
            if params is not None and not isinstance(params, dict):
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'initialize' params must be an object")
            req_params = params or {}
            requested_version = req_params.get("protocolVersion")
            if requested_version is not None and not isinstance(requested_version, str):
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'protocolVersion' must be a string")
            negotiated = (
                requested_version
                if isinstance(requested_version, str) and requested_version in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": self.server_name,
                    "version": self.server_version,
                },
            }

        if method == "ping":
            if params is not None and not isinstance(params, dict):
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'ping' params must be an object")
            return {}

        if method == "tools/list":
            if params is not None and not isinstance(params, dict):
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'tools/list' params must be an object")
            return {"tools": self._tools}

        if method == "tools/call":
            if not isinstance(params, dict):
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'tools/call' requires a params object")
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'tools/call' requires non-empty string 'name'")
            if tool_name not in self._handlers:
                if tool_name == "truth_record" and not self.enable_record:
                    raise JsonRpcError(
                        INVALID_PARAMS,
                        "Unknown tool: truth_record (disabled unless server is started with --enable-record)",
                    )
                raise JsonRpcError(INVALID_PARAMS, f"Unknown tool: {tool_name}")

            raw_args = params.get("arguments")
            if raw_args is None:
                tool_args: dict[str, Any] = {}
            elif isinstance(raw_args, dict):
                tool_args = raw_args
            else:
                raise JsonRpcError(INVALID_PARAMS, "Invalid params: 'arguments' must be an object")

            validate_against_schema(tool_args, self._tool_schemas[tool_name])

            handler = self._handlers[tool_name]
            is_error = False
            try:
                with _capture_helper_stdout():
                    payload = handler(tool_args)
            except JsonRpcError:
                raise
            except ToolExecutionError as exc:
                is_error = True
                payload = exc.payload
            except Exception as exc:
                is_error = True
                payload = {
                    "tool": tool_name,
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                }

            json_text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
            return {
                "content": [{"type": "text", "text": json_text}],
                "isError": is_error,
            }

        raise JsonRpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _handle_single_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return _error_response(None, INVALID_REQUEST, "Invalid Request: message must be a JSON object")

        has_id = "id" in msg
        req_id = msg.get("id")
        if has_id and req_id is not None and (not isinstance(req_id, (str, int, float)) or isinstance(req_id, bool)):
            return _error_response(None, INVALID_REQUEST, "Invalid Request: 'id' must be a string, number, or null")

        if msg.get("jsonrpc") != "2.0":
            return _error_response(req_id if has_id else None, INVALID_REQUEST, "Invalid Request: jsonrpc must be '2.0'")

        method = msg.get("method")
        if not isinstance(method, str) or not method.strip():
            return _error_response(req_id if has_id else None, INVALID_REQUEST, "Invalid Request: 'method' must be a non-empty string")

        # JSON-RPC 2.0 Notification (no 'id' member): never send a response.
        if not has_id:
            return None

        params = msg.get("params")
        try:
            result = self._dispatch_method(method, params)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except JsonRpcError as exc:
            return _error_response(req_id, exc.code, exc.message, exc.data)
        except Exception as exc:
            return _error_response(req_id, INTERNAL_ERROR, f"Internal error: {type(exc).__name__}: {exc}")

    def handle_raw_bytes(self, raw: bytes) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Parse and handle one decoded JSON-RPC 2.0 payload (single object or batch)."""
        try:
            decoded = raw.decode("utf-8")
            parsed = json.loads(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _error_response(None, PARSE_ERROR, f"Parse error: {exc}")

        if isinstance(parsed, list):
            if not parsed:
                return _error_response(None, INVALID_REQUEST, "Invalid Request: empty batch")
            responses = [resp for item in parsed if (resp := self._handle_single_message(item)) is not None]
            return responses if responses else None

        return self._handle_single_message(parsed)


def _error_response(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def read_message(stream: BinaryIO) -> tuple[bytes, str] | None:
    """Read one JSON-RPC message from ``stream``, returning ``(payload_bytes, framing)`` or ``None`` on EOF.

    ``framing`` is either ``"line"`` (newline-delimited JSON) or ``"content-length"``
    (``Content-Length: <N>\\r\\n\\r\\n``).
    """
    while True:
        line = stream.readline(MAX_FRAME_BYTES + 1)
        if not line:
            return None
        if len(line) > MAX_FRAME_BYTES:
            raise ProtocolFramingError("Incoming line exceeds maximum frame size", framing="line")

        stripped = line.strip()
        if not stripped:
            continue

        if _HEADER_START_RE.match(stripped):
            headers: dict[str, str] = {}
            curr = line
            header_count = 0
            while curr and curr not in (b"\r\n", b"\n"):
                header_count += 1
                if header_count > MAX_HEADER_COUNT:
                    raise ProtocolFramingError("Too many header lines in Content-Length frame", framing="content-length")
                if b":" not in curr:
                    raise ProtocolFramingError("Malformed header line in Content-Length frame", framing="content-length")
                name_raw, val_raw = curr.decode("ascii", errors="replace").split(":", 1)
                headers[name_raw.strip().lower()] = val_raw.strip()
                curr = stream.readline(MAX_HEADER_LINE_BYTES + 1)
                if not curr:
                    return None
                if len(curr) > MAX_HEADER_LINE_BYTES:
                    raise ProtocolFramingError("Header line too long", framing="content-length")

            if "content-length" not in headers:
                raise ProtocolFramingError("Missing Content-Length header", framing="content-length")
            try:
                length = int(headers["content-length"])
            except ValueError as exc:
                raise ProtocolFramingError("Invalid Content-Length header value", framing="content-length") from exc
            if length < 0 or length > MAX_FRAME_BYTES:
                raise ProtocolFramingError(f"Content-Length out of range: {length}", framing="content-length")

            chunks: list[bytes] = []
            remaining = length
            while remaining > 0:
                chunk = stream.read(remaining)
                if not chunk:
                    return None
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks), "content-length"

        return stripped, "line"


def write_message(stream: BinaryIO, payload: dict[str, Any] | list[dict[str, Any]], framing: str) -> None:
    """Write one JSON-RPC response in ``"line"`` or ``"content-length"`` framing."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    try:
        if framing == "content-length":
            header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
            stream.write(header + raw)
        else:
            stream.write(raw + b"\n")
        stream.flush()
    except BrokenPipeError:
        return


def _set_binary_mode_win32(fd: int) -> None:
    if os.name != "nt":
        return
    try:
        import msvcrt

        msvcrt.setmode(fd, os.O_BINARY)
    except (ImportError, OSError, ValueError):
        pass


def serve_stdio(
    server: TruthGuardMcpServer,
    *,
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
) -> int:
    """Run the MCP JSON-RPC 2.0 loop over binary stdio until EOF."""
    owns_dup_stream = False
    saved_py_stdout = sys.stdout

    if in_stream is None:
        in_stream = sys.stdin.buffer
        try:
            _set_binary_mode_win32(in_stream.fileno())
        except (OSError, ValueError, io.UnsupportedOperation):
            pass

    if out_stream is None:
        # Isolate OS fd 1 onto stderr so even subprocess/C-extension writes to fd 1 cannot corrupt JSON-RPC frames.
        try:
            sys.stdout.flush()
            stdout_fd = sys.stdout.fileno()
            stderr_fd = sys.stderr.fileno()
            _set_binary_mode_win32(stdout_fd)
            dup_fd = os.dup(stdout_fd)
            os.set_inheritable(dup_fd, False)
            os.dup2(stderr_fd, stdout_fd)
            _set_binary_mode_win32(dup_fd)
            out_stream = os.fdopen(dup_fd, "wb")
            owns_dup_stream = True
        except (OSError, AttributeError, ValueError, io.UnsupportedOperation):
            out_stream = sys.stdout.buffer

    sys.stdout = sys.stderr if sys.stderr is not None else io.StringIO()

    try:
        while True:
            try:
                frame = read_message(in_stream)
            except ProtocolFramingError as exc:
                write_message(out_stream, _error_response(None, exc.code, exc.message), exc.framing)
                continue
            if frame is None:
                break
            raw_payload, framing = frame
            response = server.handle_raw_bytes(raw_payload)
            if response is not None:
                write_message(out_stream, response, framing)
    except KeyboardInterrupt:
        return 0
    finally:
        sys.stdout = saved_py_stdout
        try:
            out_stream.flush()
        except OSError:
            pass
        if owns_dup_stream:
            try:
                out_stream.close()
            except OSError:
                pass
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    _, version = read_plugin_metadata()
    parser = argparse.ArgumentParser(
        prog="cs-truth-guard-mcp",
        description="Zero-dependency MCP JSON-RPC 2.0 stdio server for cs-truth-guard.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Default workspace root directory (defaults to current working directory).",
    )
    parser.add_argument(
        "--enable-record",
        action="store_true",
        help="Expose the opt-in truth_record execution evidence recorder tool.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"cs-truth-guard {version}",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    opts = parse_args(argv)
    server = TruthGuardMcpServer(root=opts.root, enable_record=opts.enable_record)
    return serve_stdio(server)


if __name__ == "__main__":
    raise SystemExit(main())
