#!/usr/bin/env python3
"""Optional Stop-lifecycle engineering & citation verification gate for cs-truth-guard (v0.10.0).

Scope & Guarantees (Practical CS Project First):
1. **Python Code Block Pre-Delivery Gate (Zero-Import Pure Static)**:
   Scans fenced ```python blocks in the assistant's final response (skipping blocks
   explicitly labeled as anti-patterns/errors) and blocks delivery if a snippet contains:
   - `SyntaxError`
   - Hallucinated Python stdlib imports/attributes (`from json import dump_string`)
   - Hallucinated Python stdlib keyword arguments (`subprocess.run(..., capture=True)`,
     `lru_cache(..., ttl=60)`, `Path("a").write_text("b", append=True)`).
   (Never blocks uninstalled third-party `ModuleNotFoundError` so code written for remote servers works cleanly.)
2. **Workspace Script & Path Grounding Gate (when `cwd` / `workspaceRoot` is supplied)**:
   Checks `npm/pnpm/yarn/bun run <script>` commands against `package.json["scripts"]` and
   backticked repo-relative paths inside existing top-level directories against the real workspace tree.
3. **Delivery statements**: compare positive claims to worktree-local records (falling back
   to provenance-authenticated current-turn test/build shell observations when `.git/cs-truth-guard/`
   lacks current evidence); balanced requests corrections for contradictions, strict also for missing evidence.
4. **Dual-Authenticated arXiv Identifier Ledger Gate**:
   When explicit `arXiv:...` identifiers are cited, verifies both structured JSON payload
   (`tool == "verify_registry"`, `registry == "arxiv"`, `status == "found"`) and transcript
   call-site provenance (blocking `read_file` / `echo` spoofing).
- Defaults to session-scoped ledger reuse so multi-turn follow-ups on an already
  verified paper do not trigger redundant network lookups; pass `--strict-turn`
  (or set `CS_TRUTH_GUARD_STRICT_TURN=1`) to restrict evidence strictly to the
  current user turn.
- Requires disclaimers (`[基于模型记忆，未实时核验]`, `[unverified]`) or non-existence
  predicates (`不存在`, `does not exist`) to be **positionally adjacent** to the
  specific arXiv citation, preventing topical prose about "non-existent APIs or
  fabricated facts" earlier in the same sentence from exempting a fake citation.
"""

from __future__ import annotations

import argparse
from functools import cache
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "cs-deep-verify" / "scripts"


@cache
def _load_helper_script(mod_name: str, filename: str):
    path = SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_verify_snippet = _load_helper_script("verify_snippet", "verify_snippet.py")
_verify_project = _load_helper_script("verify_project", "verify_project.py")

ARXIV_ID_CORE = r"(?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})"
ARXIV_STRIP_VERSION_RE = re.compile(rf"^(?:https?://(?:export\.)?arxiv\.org/(?:abs|pdf)/)?(?:arxiv:)?(?P<id>{ARXIV_ID_CORE})(?:v\d+)?(?:\.pdf)?$", re.IGNORECASE)

# Matches explicit citations in assistant visible text
ARXIV_CITE_RE = re.compile(
    rf"(?:\barxiv\s*:\s*|https?://(?:export\.)?arxiv\.org/(?:abs|pdf)/)"
    rf"(?P<id>{ARXIV_ID_CORE})(?:v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)

# Position-anchored trailing bracketed disclaimer right after the citation (e.g. `arXiv:2501.11111 [未实时核验]`)
TRAILING_DISCLAIMER_RE = re.compile(
    r"^\s*[\)\]\*`'\"》>]*\s*[\[\(（]\s*"
    r"(?:基于模型(?:预训练)?记忆[，,\s]*)?"
    r"(?:未实时核验|未找到确切官方依据|无法核实|待核实|unverified)"
    r"\s*[\]\)）]",
    re.IGNORECASE,
)

# Position-anchored trailing negation predicate directly targeting THIS citation
TRAILING_NEGATION_RE = re.compile(
    r"^\s*[\)\]\*`'\"》>]*\s*"
    r"(?:[\(（]\s*(?:not_found|not\s+found)\s*[\)）]|"
    r"(?:在[^\n，。；,;]{0,18})?(?:并|均|都|实则|其实)?(?:不存在|未检索到|未找到|查无此(?:编号|论文|文献)?|系虚构|属于虚构|是虚构)|"
    r"(?:is|was)\s+not\s+found|does\s+not\s+exist|is\s+(?:fabricated|non-existent))",
    re.IGNORECASE,
)

# Position-anchored leading negative modifier immediately preceding THIS citation
LEADING_NEGATION_RE = re.compile(
    r"(?:不存在的|虚构的|伪造的|未检索到的|non-existent|fabricated|fake)\s*"
    r"(?:论文|文献|编号|引用|预印本|arXiv|paper|citation|identifier|id)?\s*"
    r"(?:如|例如|比如|such\s+as|like)?\s*"
    r"[`'\"\(（\[《<]*\s*$",
    re.IGNORECASE,
)


def _allow() -> dict[str, str]:
    return {"decision": "allow"}


def normalize_arxiv_id(raw_id: str) -> str:
    s = raw_id.strip()
    m = ARXIV_STRIP_VERSION_RE.match(s)
    if m:
        return m.group("id").lower()
    return s.lower()


def _is_user_record(rec: dict[str, Any]) -> bool:
    content = rec.get("content")
    if isinstance(content, list) and content and all(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content
    ):
        return False
    rtype = str(rec.get("type", "")).upper()
    role = str(rec.get("role", "")).lower()
    return rtype in ("USER_INPUT", "USER") or role == "user"


def _is_assistant_record(rec: dict[str, Any]) -> bool:
    rtype = str(rec.get("type", "")).upper()
    role = str(rec.get("role", "")).lower()
    return rtype in ("PLANNER_RESPONSE", "ASSISTANT") or role == "assistant"


def _extract_assistant_visible_text(rec: dict[str, Any]) -> str:
    """Extract only user-visible text from an assistant record (never `thinking` or `tool_calls`)."""
    for key in ("content", "text", "message"):
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            return val
        if isinstance(val, list):
            parts = [
                str(block.get("text", ""))
                for block in val
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            if parts:
                return "\n".join(parts)
    return ""


def _iter_embedded_json_dicts(text: str):
    """Scan a string (such as command stdout logs) for embedded JSON objects."""
    decoder = json.JSONDecoder()
    idx = 0
    length = len(text)
    while idx < length:
        brace = text.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(text, brace)
            if isinstance(obj, dict):
                yield obj
            idx = end_idx
        except json.JSONDecodeError:
            idx = brace + 1


SHELL_TOOL_NAMES = frozenset(
    {
        "run_command",
        "bash",
        "sh",
        "zsh",
        "execute_command",
        "exec_command",
        "run_terminal_cmd",
        "shell",
        "shell_command",
        "terminal",
        "cmd",
        "powershell",
        "pwsh",
    }
)
FILE_MUTATING_TOOL_NAMES = frozenset(
    {
        "write_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
        "apply_patch",
        "str_replace_editor",
        "str_replace_based_edit_tool",
        "create_file",
        "delete_file",
        "remove_file",
        "notebook_edit",
        "write_to_file",
        "insert_edit_into_file",
    }
)
FALLBACK_ELIGIBLE_STATUSES = frozenset(
    {
        "missing_evidence",
        "workspace_changed",
        "workspace_or_revision_changed",
        "expired_evidence",
        "predates_baseline",
        "different_test_runner",
        "git_root_required",
        "workspace_unavailable",
    }
)
READ_FILE_DUMP_RE = re.compile(r"(?:^|\n)Showing lines \d+-\d+ of \d+\r?\n\d+:\s")
VERIFY_REGISTRY_ARXIV_CMD_RE = re.compile(
    r"verify_registry\.py[\"'\\]*\s+(?:--[A-Za-z0-9\-_]+(?:=\S+|\s+\S+)?\s+)*[\"'\\]*arxiv\b",
    re.IGNORECASE,
)
SPOOF_OR_FILE_READ_CMD_RE = re.compile(
    r"^\s*(?:echo|printf|write-output|write-host|cat|type|Get-Content|gc|Select-String|grep|rg|more|less|head|tail)\b",
    re.IGNORECASE,
)
SPOOF_READ_VERBS = frozenset(
    {"cat", "type", "get-content", "gc", "select-string", "grep", "rg", "more", "less", "head", "tail", "bat"}
)
SPOOF_PRINT_VERBS = frozenset({"echo", "printf", "write-output", "write-host"})
SPOOF_SUMMARY_TEXT_RE = re.compile(
    r"\b(?:pass(?:ed)?|fail(?:ed)?|skipped|errors?|exited\s+with\s+code|exit\s+code|returncode)\b",
    re.IGNORECASE,
)
EXIT_CODE_LINE_RE = re.compile(
    r"^\s*(?:(?:command|process)\s+exited\s+with\s+code|exited\s+with\s+code|exit\s+code\s*:?|return\s*code\s*[=:]?)\s*(-?\d+)\b",
    re.IGNORECASE,
)
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PYTEST_NON_EXEC_FLAGS = frozenset({"-h", "--help", "-V", "--version", "--collect-only", "--co", "--fixtures", "--markers"})
PYTEST_VALUE_FLAGS = frozenset(
    {
        "--tb",
        "--color",
        "--durations",
        "--durations-min",
        "--maxfail",
        "-W",
        "--pythonwarnings",
        "-o",
        "--override-ini",
        "--capture",
        "--basetemp",
        "--rootdir",
        "-c",
        "-p",
        "--import-mode",
        "--log-level",
        "--log-cli-level",
        "--junitxml",
        "--junit-xml",
        "-r",
    }
)
PYTEST_SELECTION_FLAGS = frozenset(
    {"-k", "-m", "--lf", "--last-failed", "--ff", "--failed-first", "--nf", "--new-first", "--sw", "--stepwise", "--deselect"}
)
NODE_NON_EXEC_FLAGS = frozenset(
    {"-e", "--eval", "-p", "--print", "-c", "--check", "-h", "--help", "-v", "--version", "-i", "--interactive"}
)
NODE_VALUE_FLAGS = frozenset(
    {
        "--test-reporter",
        "--test-reporter-destination",
        "--test-concurrency",
        "--test-timeout",
        "--test-shard",
        "--conditions",
        "-C",
        "--import",
        "--require",
        "-r",
        "--loader",
        "--experimental-loader",
        "--input-type",
        "--env-file",
        "--env-file-if-exists",
    }
)
NODE_SELECTION_PREFIXES = ("--test-name-pattern", "--test-skip-pattern", "--test-only", "--test-shard")
PKG_MGR_VALUE_FLAGS = frozenset(
    {"--prefix", "-C", "--dir", "--cwd", "--workspace", "-w", "--filter", "--loglevel", "--config"}
)


def _normalize_tool_basename(tool_name: str) -> str:
    t = tool_name.strip().lower()
    for sep in ("__", ":", "/", "."):
        if sep in t:
            t = t.rsplit(sep, 1)[-1]
    return t


def _is_direct_verify_registry_tool(tool_name: str) -> bool:
    t = tool_name.strip().lower()
    return t == "verify_registry" or t.endswith(("__verify_registry", ":verify_registry", "/verify_registry"))


def _is_authorized_verify_registry_shell_cmd(args_str: str) -> bool:
    """Verify a shell tool invocation actually executes `verify_registry.py arxiv ...`."""
    unescaped = args_str.replace('\\"', '"').replace("\\\\", "\\")
    if not VERIFY_REGISTRY_ARXIV_CMD_RE.search(unescaped):
        return False
    # Inspect each chained shell segment that mentions verify_registry.py
    for seg in re.split(r"[;&|\r\n]+", unescaped):
        if "verify_registry" in seg.lower():
            if SPOOF_OR_FILE_READ_CMD_RE.search(seg.strip().lstrip("\"'")):
                return False
            if VERIFY_REGISTRY_ARXIV_CMD_RE.search(seg):
                return True
    return False


def _correlate_tool_provenance(records: list[dict[str, Any]]) -> list[tuple[str, str] | None]:
    """Map each transcript record index to its originating `(tool_name, serialized_args)` call if present."""
    provenance: list[tuple[str, str] | None] = [None] * len(records)
    call_by_id: dict[str, tuple[str, str]] = {}
    pending_positional: list[tuple[str, str]] = []

    for idx, rec in enumerate(records):
        if _is_user_record(rec):
            pending_positional = []
            continue

        if _is_assistant_record(rec):
            pending_positional = []
            raw_calls: list[Any] = []
            if isinstance(rec.get("tool_calls"), list):
                raw_calls.extend(rec["tool_calls"])
            if isinstance(rec.get("content"), list):
                for block in rec["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        raw_calls.append(block)
            for tc in raw_calls:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                t_name = str(tc.get("name") or fn.get("name") or "").strip()
                if "args" in tc:
                    raw_args = tc.get("args")
                elif "input" in tc:
                    raw_args = tc.get("input")
                else:
                    raw_args = fn.get("arguments")
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
                entry = (t_name, args_str)
                tc_id = tc.get("id")
                if isinstance(tc_id, str) and tc_id:
                    call_by_id[tc_id] = entry
                if t_name:
                    pending_positional.append(entry)
            continue

        # Tool / generic record (also check Anthropic list `tool_result` blocks for `tool_use_id`)
        tc_id = rec.get("tool_call_id") or rec.get("tool_use_id")
        if not isinstance(tc_id, str) and isinstance(rec.get("content"), list):
            for block in rec["content"]:
                if isinstance(block, dict) and isinstance(block.get("tool_use_id"), str):
                    tc_id = block["tool_use_id"]
                    break
        if isinstance(tc_id, str) and tc_id in call_by_id:
            provenance[idx] = call_by_id[tc_id]
        elif isinstance(rec.get("tool_name"), str) and rec["tool_name"].strip():
            provenance[idx] = (rec["tool_name"].strip(), "")
        elif isinstance(rec.get("name"), str) and rec["name"].strip():
            provenance[idx] = (rec["name"].strip(), "")
        elif pending_positional:
            provenance[idx] = pending_positional.pop(0)

    return provenance


def _is_trusted_verifier_record(rec: dict[str, Any], prov: tuple[str, str] | None) -> bool:
    """Check whether a tool record originates from an authorized `verify_registry` execution."""
    for key in ("content", "output", "stdout", "result", "text"):
        val = rec.get(key)
        if isinstance(val, str) and READ_FILE_DUMP_RE.search(val):
            return False

    if prov is None:
        return True

    tool_name, args_str = prov
    if _is_direct_verify_registry_tool(tool_name):
        return True
    if _normalize_tool_basename(tool_name) in SHELL_TOOL_NAMES:
        return _is_authorized_verify_registry_shell_cmd(args_str) if args_str.strip() else True
    return False


def _exe_stem(token: str) -> str:
    base = token.strip().strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(ext) and len(base) > len(ext):
            return base[: -len(ext)]
    return base


def _split_shell_segments(cmd_str: str) -> list[tuple[str | None, list[str]]]:
    """Split a shell/PowerShell command string into `(operator_before, tokens)` preserving Windows backslashes."""
    segments: list[tuple[str | None, list[str]]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_token = False
    quote: str | None = None
    prev_op: str | None = None
    i = 0
    n = len(cmd_str)

    def flush_token() -> None:
        nonlocal in_token
        if in_token:
            tokens.append("".join(buf))
            buf.clear()
            in_token = False

    def flush_segment(next_op: str | None) -> None:
        nonlocal prev_op, tokens
        flush_token()
        if tokens:
            segments.append((prev_op, tokens))
            tokens = []
        prev_op = next_op

    while i < n:
        ch = cmd_str[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n and cmd_str[i + 1] in ('"', "\\"):
                buf.append(cmd_str[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue

        if ch in ('"', "'"):
            quote = ch
            in_token = True
            i += 1
            continue

        two = cmd_str[i : i + 2]
        if two in ("&&", "||", "|&"):
            flush_segment(two)
            i += 2
            continue
        if ch in (";", "|", "&", "\r", "\n"):
            flush_segment(";" if ch in ("\r", "\n") else ch)
            i += 1
            continue
        if ch.isspace():
            flush_token()
            i += 1
            continue

        in_token = True
        buf.append(ch)
        i += 1

    flush_segment(None)
    return segments


def _pytest_scope(args: list[str]) -> str:
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return "selected" if i + 1 < len(args) else "default"
        if tok in PYTEST_SELECTION_FLAGS or tok.startswith(("--deselect=", "--last-failed-no-failures=")):
            return "selected"
        if tok.startswith(("-k", "-m")) and len(tok) > 2 and not tok.startswith("--"):
            return "selected"
        if tok in PYTEST_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return "selected"
    return "default"


def _node_test_scope(args: list[str]) -> str:
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return "selected" if i + 1 < len(args) else "default"
        if any(tok == p or tok.startswith(p + "=") for p in NODE_SELECTION_PREFIXES):
            return "selected"
        if tok in NODE_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return "selected"
    return "default"


def _classify_runner_tokens(raw_tokens: list[str]) -> tuple[str, str, str] | None:
    """Classify a single command segment into `(kind, runner, scope)` if it is a genuine test/build invocation."""
    tokens = list(raw_tokens)
    while tokens and (tokens[0] == "env" or ENV_ASSIGN_RE.match(tokens[0])):
        tokens.pop(0)
    if not tokens:
        return None
    if tokens[0].lower().startswith("$env:"):
        return None

    exe = _exe_stem(tokens[0])
    if exe in ("uv", "poetry", "pdm", "pipenv"):
        j = 1
        while j < len(tokens) and tokens[j] != "run":
            if tokens[j] in ("--directory", "--project", "-C") and j + 1 < len(tokens):
                j += 2
            elif tokens[j].startswith("-"):
                j += 1
            else:
                return None
        if j >= len(tokens) or tokens[j] != "run" or j + 1 >= len(tokens):
            return None
        tokens = tokens[j + 1 :]
        exe = _exe_stem(tokens[0])

    if exe in ("pytest", "py.test"):
        rest = tokens[1:]
        if any(t in PYTEST_NON_EXEC_FLAGS for t in rest):
            return None
        return ("tests", "pytest", _pytest_scope(rest))

    if exe in ("python", "python3", "py") or re.fullmatch(r"python3\.\d+", exe):
        j = 1
        while j < len(tokens):
            tok = tokens[j]
            if tok == "-m" and j + 1 < len(tokens):
                mod_name = tokens[j + 1]
                mod_args = tokens[j + 2 :]
                if mod_name == "pytest":
                    if any(t in PYTEST_NON_EXEC_FLAGS for t in mod_args):
                        return None
                    return ("tests", "pytest", _pytest_scope(mod_args))
                if mod_name == "build":
                    if any(t in ("-h", "--help", "-V", "--version") for t in mod_args):
                        return None
                    return ("build", "python-build", "default")
                return None
            if tok in ("-X", "-W") and j + 1 < len(tokens):
                j += 2
                continue
            if tok in ("-c", "-h", "--help", "-V", "--version"):
                return None
            if tok.startswith("-"):
                j += 1
                continue
            return None
        return None

    if exe in ("node", "nodejs"):
        rest = tokens[1:]
        if any(t in NODE_NON_EXEC_FLAGS for t in rest):
            return None
        if "--test" not in rest:
            return None
        return ("tests", "node-test", _node_test_scope(rest))

    if exe in ("npm", "pnpm", "yarn"):
        rest = tokens[1:]
        if any(t in ("-h", "--help", "-v", "--version", "--dry-run") for t in rest):
            return None
        pos: list[str] = []
        j = 0
        while j < len(rest):
            tok = rest[j]
            if tok == "--":
                break
            if tok in PKG_MGR_VALUE_FLAGS:
                j += 2
                continue
            if tok.startswith("-"):
                j += 1
                continue
            pos.append(tok)
            j += 1
        if exe == "npm" and len(pos) >= 2 and pos[0] in ("run", "run-script") and pos[1] == "build":
            return ("build", "npm-build", "default")
        if exe in ("pnpm", "yarn"):
            if (len(pos) >= 2 and pos[0] == "run" and pos[1] == "build") or (len(pos) >= 1 and pos[0] == "build"):
                return ("build", "npm-build", "default")
        return None

    return None


def _is_ps_exit_propagation(tokens: list[str]) -> bool:
    """Recognize PowerShell 5.1 `if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` guard."""
    if not tokens or tokens[0].lower() != "if":
        return False
    joined = " ".join(tokens).lower()
    return "$lastexitcode" in joined and "exit" in joined


def _unwrap_shell_wrapper(raw_tokens: list[str]) -> str | None:
    """Unwrap `bash -lc '<cmd>'`, `cmd /c <cmd>`, or `powershell -Command '<cmd>'` so inner commands are audited."""
    tokens = list(raw_tokens)
    while tokens and (tokens[0] == "env" or ENV_ASSIGN_RE.match(tokens[0])):
        tokens.pop(0)
    if len(tokens) < 3:
        return None
    exe = _exe_stem(tokens[0])
    if exe in ("bash", "sh", "zsh"):
        j = 1
        while j < len(tokens):
            tok = tokens[j]
            if tok in ("-c", "-lc", "-cl", "-ec", "-ce", "-elc") and j + 1 < len(tokens):
                return tokens[j + 1]
            if tok == "-o" and j + 1 < len(tokens):
                j += 2
                continue
            if tok.startswith("-") and "c" not in tok:
                j += 1
                continue
            return None
    if exe == "cmd":
        for j in range(1, len(tokens) - 1):
            if tokens[j].lower() == "/c":
                rest = tokens[j + 1 :]
                return rest[0] if len(rest) == 1 else " ".join(rest)
    if exe in ("powershell", "pwsh"):
        j = 1
        while j < len(tokens):
            low = tokens[j].lower()
            if low in ("-command", "-c") and j + 1 < len(tokens):
                rest = tokens[j + 1 :]
                return rest[0] if len(rest) == 1 else " ".join(rest)
            if low in ("-executionpolicy", "-ep") and j + 1 < len(tokens):
                j += 2
                continue
            if low.startswith("-"):
                j += 1
                continue
            return None
    return None


def _parse_authenticated_runner_specs(cmd_str: str, _depth: int = 0) -> list[dict[str, Any]]:
    """Extract genuine runner invocations from a shell command while rejecting spoof/file-dump commands."""
    if _depth > 2:
        return []
    if "$(" in cmd_str or "`" in cmd_str:
        if SPOOF_SUMMARY_TEXT_RE.search(cmd_str):
            return []

    segments = _split_shell_segments(cmd_str)
    if not segments:
        return []

    if len(segments) == 1:
        unwrapped = _unwrap_shell_wrapper(segments[0][1])
        if unwrapped is not None:
            return _parse_authenticated_runner_specs(unwrapped, _depth + 1)

    classified: list[tuple[str | None, list[str], tuple[str, str, str] | None]] = []
    for op_before, toks in segments:
        verb = _exe_stem(toks[0]) if toks else ""
        if verb in SPOOF_READ_VERBS:
            return []
        if verb in SPOOF_PRINT_VERBS and SPOOF_SUMMARY_TEXT_RE.search(" ".join(toks[1:])):
            return []
        classified.append((op_before, toks, _classify_runner_tokens(toks)))

    specs: list[dict[str, Any]] = []
    for idx, (op_before, _toks, runner_info) in enumerate(classified):
        if runner_info is None:
            continue
        kind, runner, scope = runner_info
        later = [
            (op, t, r)
            for op, t, r in classified[idx + 1 :]
            if not (op == ";" and _is_ps_exit_propagation(t))
        ]
        has_or_or_pipe_mask = op_before in ("|", "|&") or any(
            op in ("||", "|", "|&") for op, _t, _r in later
        )
        owns_shell_exit = (not has_or_or_pipe_mask) and (
            not later or all(op == "&&" and r is not None for op, _t, r in later)
        )
        specs.append(
            {
                "kind": kind,
                "runner": runner,
                "scope": scope,
                "owns_shell_exit": owns_shell_exit,
                "has_or_or_pipe_mask": has_or_or_pipe_mask,
                "has_later_and_runner": bool(later) and all(op == "&&" and r is not None for op, _t, r in later),
            }
        )
    return specs


def _extract_shell_command_str(args_str: str, rec: dict[str, Any]) -> str:
    cmd_keys = ("CommandLine", "command", "cmd", "script", "command_line", "Command")

    def _from_mapping(mapping: dict[str, Any]) -> str:
        for k in cmd_keys:
            val = mapping.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, list) and val and all(isinstance(x, str) for x in val):
                return " ".join(f'"{x}"' if any(c.isspace() for c in x) else x for x in val)
        return ""

    s = args_str.strip()
    if s:
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    found = _from_mapping(parsed)
                    if found:
                        return found
            except json.JSONDecodeError:
                pass
        elif s.startswith('"'):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, str) and parsed.strip():
                    return parsed.strip()
            except json.JSONDecodeError:
                pass
        elif not s.startswith("["):
            return s

    found = _from_mapping(rec)
    if found:
        return found
    for sub_key in ("args", "input"):
        sub = rec.get(sub_key)
        if isinstance(sub, dict):
            found = _from_mapping(sub)
            if found:
                return found
    return ""


def _extract_tool_output_and_exit_code(rec: dict[str, Any]) -> tuple[str, int | None, bool] | None:
    """Return `(combined_output, raw_exit_code, is_error)` or `None` if record is a `read_file` dump."""
    chunks: list[str] = []

    def _collect_str(val: str) -> bool:
        if READ_FILE_DUMP_RE.search(val):
            return False
        chunks.append(val)
        return True

    for key in ("content", "output", "stdout", "stderr", "result", "text"):
        val = rec.get(key)
        if isinstance(val, str):
            if not _collect_str(val):
                return None
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    for sub_k in ("text", "content", "output"):
                        sub_v = item.get(sub_k)
                        if isinstance(sub_v, str) and not _collect_str(sub_v):
                            return None
        elif key == "result" and isinstance(val, dict):
            for sub_k in ("output", "stdout", "stderr", "content", "text"):
                sub_v = val.get(sub_k)
                if isinstance(sub_v, str) and not _collect_str(sub_v):
                    return None

    combined = "\n".join(chunks)
    raw_exit_code: int | None = None
    for container in (rec, rec.get("result"), rec.get("metadata")):
        if not isinstance(container, dict):
            continue
        for code_key in ("exit_code", "exitCode", "returncode", "return_code", "status_code"):
            v = container.get(code_key)
            if type(v) is int:
                raw_exit_code = v
                break
        if raw_exit_code is not None:
            break

    if raw_exit_code is None and combined:
        non_empty_lines = [ln for ln in combined.splitlines() if ln.strip()]
        if non_empty_lines:
            # Prefer host wrapper header (line 0) or footer (last 3 lines) so child stdout cannot spoof exit code
            m0 = EXIT_CODE_LINE_RE.match(non_empty_lines[0])
            if m0:
                raw_exit_code = int(m0.group(1))
            else:
                for ln in reversed(non_empty_lines[-3:]):
                    m_end = EXIT_CODE_LINE_RE.match(ln)
                    if m_end:
                        raw_exit_code = int(m_end.group(1))
                        break
                if raw_exit_code is None:
                    for ln in non_empty_lines[1:3]:
                        m_top = EXIT_CODE_LINE_RE.match(ln)
                        if m_top:
                            raw_exit_code = int(m_top.group(1))
                            break

    is_error = bool(rec.get("is_error") is True or rec.get("isError") is True)
    if is_error and raw_exit_code is None:
        raw_exit_code = 1
    return combined, raw_exit_code, is_error


def _targets_workspace(args_str: str, ws_root: Path | None) -> bool:
    if ws_root is None:
        return True
    s = args_str.strip()
    if not s.startswith("{"):
        return True
    try:
        parsed = json.loads(s)
    except json.JSONDecodeError:
        return True
    if not isinstance(parsed, dict):
        return True
    for key in ("Path", "path", "file_path", "TargetFile", "target_file", "filename"):
        raw_p = parsed.get(key)
        if isinstance(raw_p, str) and raw_p.strip():
            p = Path(raw_p.strip())
            if not p.is_absolute():
                return True
            try:
                return p.resolve().is_relative_to(ws_root.resolve())
            except OSError:
                return True
    return True


def _extract_turn_execution_observations(
    records: list[dict[str, Any]],
    provenance_map: list[tuple[str, str] | None],
    start_idx: int,
    ws_root: Path | None,
    ledger: Any,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Extract latest current-turn authenticated test/build observations from shell tool results."""
    latest: dict[str, dict[str, Any]] = {}
    by_runner: dict[str, dict[str, Any]] = {}

    def _mark_mutated() -> None:
        for obs in latest.values():
            obs["mutated_after"] = True
        for obs in by_runner.values():
            obs["mutated_after"] = True

    for idx in range(start_idx, len(records)):
        rec = records[idx]
        if _is_user_record(rec):
            continue
        if _is_assistant_record(rec):
            raw_calls: list[Any] = []
            if isinstance(rec.get("tool_calls"), list):
                raw_calls.extend(rec["tool_calls"])
            if isinstance(rec.get("content"), list):
                for block in rec["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        raw_calls.append(block)
            for tc in raw_calls:
                if isinstance(tc, dict):
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    t_name = _normalize_tool_basename(str(tc.get("name") or fn.get("name") or ""))
                    if t_name in FILE_MUTATING_TOOL_NAMES:
                        raw_a = tc.get("args") or tc.get("input") or fn.get("arguments") or {}
                        a_str = raw_a if isinstance(raw_a, str) else json.dumps(raw_a, ensure_ascii=False)
                        if _targets_workspace(a_str, ws_root):
                            _mark_mutated()
            continue

        prov = provenance_map[idx]
        raw_tool_name = prov[0] if prov else str(rec.get("tool_name") or rec.get("name") or "")
        args_str = prov[1] if prov else ""
        norm_tool = _normalize_tool_basename(raw_tool_name)

        if norm_tool in FILE_MUTATING_TOOL_NAMES:
            if _targets_workspace(args_str, ws_root):
                _mark_mutated()
            continue

        if norm_tool not in SHELL_TOOL_NAMES:
            continue

        cmd_str = _extract_shell_command_str(args_str, rec)
        if not cmd_str:
            continue

        extracted = _extract_tool_output_and_exit_code(rec)
        if extracted is None:
            continue
        output_text, raw_exit_code, is_error = extracted

        specs = _parse_authenticated_runner_specs(cmd_str)
        if not specs:
            continue

        for spec in specs:
            kind = spec["kind"]
            runner = spec["runner"]
            scope = spec["scope"]
            owns_shell_exit = spec["owns_shell_exit"]
            has_mask = spec["has_or_or_pipe_mask"]
            has_later_and_runner = spec["has_later_and_runner"]

            counts = ledger.test_counts(runner, output_text) if kind == "tests" else {}
            effective_exit: int | None = None

            if kind == "tests":
                if any(counts.get(k) for k in ("failed", "error", "cancelled")):
                    effective_exit = (
                        raw_exit_code
                        if (owns_shell_exit and type(raw_exit_code) is int and raw_exit_code != 0)
                        else 1
                    )
                elif has_later_and_runner and type(raw_exit_code) is int and raw_exit_code != 0 and counts.get("passed", 0) > 0:
                    effective_exit = 0
                elif owns_shell_exit and not has_mask and type(raw_exit_code) is int:
                    effective_exit = raw_exit_code
                elif not has_mask and not is_error and counts.get("passed", 0) > 0:
                    effective_exit = 0
            else:
                if owns_shell_exit and not has_mask and type(raw_exit_code) is int:
                    if has_later_and_runner and raw_exit_code != 0:
                        effective_exit = None
                    else:
                        effective_exit = raw_exit_code

            obs = {
                "kind": kind,
                "runner": runner,
                "scope": scope,
                "exit_code": effective_exit,
                "counts": counts,
                "mutated_after": False,
            }
            latest[kind] = obs
            by_runner[runner] = obs

    return {"latest": latest, "by_runner": by_runner}


def _evaluate_claim_with_transcript_obs(
    claim: dict[str, Any],
    turn_obs: dict[str, dict[str, dict[str, Any]]],
    delivery: Any,
    ledger: Any,
) -> tuple[str, str, dict[str, Any]] | None:
    kind = claim.get("kind")
    if kind not in ("tests", "build"):
        return None

    target_runner = claim.get("runner")
    if kind == "tests" and target_runner:
        obs = turn_obs["by_runner"].get(target_runner)
        if obs is None:
            other_obs = turn_obs["latest"].get("tests")
            if other_obs is None:
                return None
            obs = other_obs
    else:
        obs = turn_obs["latest"].get(kind)

    if obs is None:
        return None

    now = time.time()
    synth_state = {"complete": True, "digest": "transcript_turn", "head": "", "files": {}}
    synth_event = {
        "status": "recorded",
        "started": now,
        "finished": now,
        "digest": "stale_before_edit" if obs["mutated_after"] else "transcript_turn",
        "kind": obs["kind"],
        "runner": obs["runner"],
        "scope": obs["scope"],
        "exit_code": obs["exit_code"],
        "counts": obs["counts"],
    }
    verdict, status = delivery.compare(claim, synth_event, synth_state, 0)

    if kind == "tests" and claim.get("all") and not target_runner:
        other_runner = "pytest" if obs["runner"] == "node-test" else "node-test"
        other_obs = turn_obs["by_runner"].get(other_runner)
        if other_obs is not None and not other_obs["mutated_after"]:
            other_event = {
                "status": "recorded",
                "started": now,
                "finished": now,
                "digest": "transcript_turn",
                "kind": "tests",
                "runner": other_obs["runner"],
                "scope": other_obs["scope"],
                "exit_code": other_obs["exit_code"],
                "counts": other_obs["counts"],
            }
            other_verdict, other_status = delivery.compare(claim, other_event, synth_state, 0)
            if other_verdict == "FAIL":
                verdict, status = other_verdict, other_status
                obs = other_obs
            elif verdict == "PASS":
                verdict, status = "UNKNOWN", "specify_test_runner"

    observed = {
        "source": "transcript_turn",
        "runner": obs["runner"],
        "scope": obs["scope"],
        "exit_code": obs["exit_code"],
        "counts": obs["counts"],
    }
    return verdict, status, observed


def _collect_verified_arxiv_from_obj(
    obj: Any,
    out: set[str],
    inherited_tool: str | None = None,
) -> None:
    """Recursively collect arXiv IDs ONLY from `tool == 'verify_registry'` + `registry == 'arxiv'` + `status == 'found'`."""
    if isinstance(obj, dict):
        raw_tool = obj.get("tool")
        effective_tool = raw_tool if isinstance(raw_tool, str) else inherited_tool
        if (
            effective_tool == "verify_registry"
            and obj.get("registry") == "arxiv"
            and obj.get("status") == "found"
        ):
            paper = obj.get("paper")
            if isinstance(paper, dict) and isinstance(paper.get("arxiv_id"), str):
                out.add(normalize_arxiv_id(paper["arxiv_id"]))
            matches = obj.get("matches")
            if isinstance(matches, list):
                for item in matches:
                    if isinstance(item, dict) and isinstance(item.get("arxiv_id"), str):
                        out.add(normalize_arxiv_id(item["arxiv_id"]))
            return

        # Traverse wrapper dicts such as {"tool": "verify_registry", "results": [...]}
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _collect_verified_arxiv_from_obj(val, out, inherited_tool=effective_tool)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _collect_verified_arxiv_from_obj(item, out, inherited_tool=inherited_tool)


def _extract_verified_ids_from_tool_record(
    rec: dict[str, Any],
    prov: tuple[str, str] | None = None,
) -> set[str]:
    """Extract arXiv IDs strictly from authenticated verify_registry.py `status: found` results."""
    if not _is_trusted_verifier_record(rec, prov):
        return set()

    verified: set[str] = set()
    # 1. Check if the record itself (or a dict subfield) holds structured result objects
    _collect_verified_arxiv_from_obj(rec, verified)

    # 2. Parse embedded JSON blocks inside string tool output fields (`content`, `output`, `stdout`, `result`)
    for key in ("content", "output", "stdout", "result", "text"):
        val = rec.get(key)
        if (
            isinstance(val, str)
            and "verify_registry" in val
            and "arxiv" in val.lower()
            and "found" in val.lower()
        ):
            for embedded in _iter_embedded_json_dicts(val):
                _collect_verified_arxiv_from_obj(embedded, verified)
    return verified


def _is_citation_adjacent_exempt(text: str, start: int, end: int) -> bool:
    """Check only immediately adjacent tokens around [start, end) for disclaimer or negation."""
    trailing_window = text[end : min(len(text), end + 56)]
    if TRAILING_DISCLAIMER_RE.search(trailing_window):
        return True
    if TRAILING_NEGATION_RE.search(trailing_window):
        return True

    leading_window = text[max(0, start - 32) : start]
    if LEADING_NEGATION_RE.search(leading_window):
        return True

    return False


def _load_transcript_records(tp: Path) -> list[dict[str, Any]]:
    full_tp = tp.with_name("transcript_full.jsonl")
    source = full_tp if full_tp.is_file() else tp

    raw_bytes = source.read_bytes()
    if len(raw_bytes) > 524288:
        slice_bytes = raw_bytes[-524288:]
        first_nl = slice_bytes.find(b"\n")
        raw_bytes = slice_bytes[first_nl + 1 :] if first_nl != -1 else slice_bytes

    text = raw_bytes.decode("utf-8", errors="ignore")
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                records.append(obj)
        except json.JSONDecodeError:
            records.append({"type": "RAW_LINE", "content": s})
    return records


def _check_engineering_code_and_project_claims(
    assistant_text: str,
    workspace_root: Path | None,
) -> list[str]:
    """Return actionable engineering violation messages for broken Python snippets or invalid project scripts/paths."""
    problems: list[str] = []

    # 1. Pure-static Python fenced block verification (SyntaxError + stdlib bad symbols/kwargs)
    stdlib_names = _verify_snippet.STDLIB_NAMES
    for idx, code_body, skip in _verify_snippet.iter_python_blocks(assistant_text):
        if skip:
            continue
        res = _verify_snippet.verify_python_code(code_body, pure_static=True, sibling_envs=[])
        if res["status"] == "syntax_error":
            se = res["syntax_error"]
            problems.append(
                f"Python block #{idx} has SyntaxError on line {se['line']}: {se['message']} (`{se['text']}`)."
            )
            continue
        for it in res.get("issues") or []:
            kind = it.get("kind")
            sym = str(it.get("symbol") or "")
            root_mod = sym.split(".", 1)[0]
            if root_mod not in stdlib_names:
                continue
            if kind == "invalid_call_keyword_argument":
                sug = ", ".join(it.get("closest_valid_parameters") or [])
                problems.append(
                    f"Python block #{idx} passes non-existent keyword `{it.get('unexpected_keyword')}=` to `{sym}` "
                    f"(valid closest parameters: {sug})."
                )
            elif kind == "invalid_call_signature":
                problems.append(f"Python block #{idx} calls `{sym}` with invalid arguments: {it['detail']}.")
            elif kind in ("import_symbol_not_found", "attribute_not_found_on_imported_symbol"):
                sug = ", ".join(it.get("closest_real_attributes") or [])
                problems.append(
                    f"Python block #{idx} references non-existent symbol `{sym}`"
                    + (f" (closest real attributes: {sug})." if sug else ".")
                )

    # 2. Workspace `package.json` scripts & repo-relative paths check (when workspace_root is known)
    if workspace_root is not None and workspace_root.is_dir():
        proj_res = _verify_project.verify_project_claims(workspace_root, draft_text=assistant_text)
        for it in proj_res.get("issues") or []:
            if it.get("kind") == "project_script_not_found":
                avail = ", ".join(it.get("closest_valid_scripts") or []) or "(none)"
                problems.append(
                    f"Referenced package script `{it.get('script')}` does not exist in `package.json` "
                    f"(available scripts: {avail})."
                )
            elif it.get("kind") == "project_path_not_found":
                sug = ", ".join(it.get("closest_existing_paths") or [])
                problems.append(
                    f"Referenced workspace path `{it.get('path')}` does not exist in `{workspace_root.name}`"
                    + (f" (closest existing paths: {sug})." if sug else ".")
                )

    return problems


def evaluate_stop_payload(
    payload: dict[str, Any],
    strict_turn_only: bool = False,
    project_root: Path | None = None,
    policy: str = "balanced",
) -> dict[str, str]:
    if payload.get("continuationActive"):
        return _allow()

    if payload.get("terminationReason") != "NO_TOOL_CALL":
        return _allow()

    transcript_path = payload.get("transcriptPath")
    if not transcript_path:
        return _allow()

    tp = Path(transcript_path)
    if not tp.is_file():
        return _allow()

    records = _load_transcript_records(tp)
    if not records:
        return _allow()

    last_user_idx = -1
    for idx in range(len(records) - 1, -1, -1):
        if _is_user_record(records[idx]):
            last_user_idx = idx
            break

    turn_records = records[last_user_idx + 1 :] if last_user_idx >= 0 else records
    last_assistant_text = ""
    for idx in range(len(turn_records) - 1, -1, -1):
        if _is_assistant_record(turn_records[idx]):
            candidate = _extract_assistant_visible_text(turn_records[idx])
            if candidate:
                last_assistant_text = candidate
                break

    if not last_assistant_text:
        return _allow()

    raw_cwd = payload.get("cwd") or payload.get("workspaceRoot")
    ws_root = project_root or (Path(str(raw_cwd)) if isinstance(raw_cwd, str) and raw_cwd.strip() else None)
    eng_problems = _check_engineering_code_and_project_claims(last_assistant_text, ws_root)

    # Completion statements are compared with local observations (falling back to authenticated
    # current-turn shell observations when `.git/cs-truth-guard/` lacks current evidence).
    delivery = _load_helper_script("delivery_claims", "delivery_claims.py")
    matches = list(ARXIV_CITE_RE.finditer(last_assistant_text))
    parsed_claims = delivery.parse(last_assistant_text)
    provenance_map = _correlate_tool_provenance(records) if (parsed_claims or matches) else []
    turn_start_idx = (last_user_idx + 1) if last_user_idx >= 0 else 0

    delivery_problems: list[str] = []
    if parsed_claims and policy != "fast":
        ledger = _load_helper_script("truth_record", "truth_record.py")
        turn_obs = _extract_turn_execution_observations(
            records, provenance_map, turn_start_idx, ws_root, ledger
        )
        if ws_root is None or not ws_root.is_dir():
            missing_ws_reported = False
            for claim in parsed_claims:
                fb = _evaluate_claim_with_transcript_obs(claim, turn_obs, delivery, ledger)
                if fb is not None:
                    fb_verdict, fb_status, fb_observed = fb
                    chk = {
                        "check": "delivery",
                        "claim": claim,
                        "status": fb_status,
                        "observed": fb_observed,
                        **ledger.contract.result(fb_verdict),
                    }
                    if delivery.decision([chk], policy) == "revise":
                        delivery_problems.append(f"{claim['kind']}: {fb_status}")
                elif policy == "strict" and not missing_ws_reported:
                    delivery_problems.append("workspace_unavailable")
                    missing_ws_reported = True
        else:
            checks = delivery.check(ws_root, ledger=ledger, draft=last_assistant_text, policy=policy)
            for idx_c, chk in enumerate(checks):
                claim = chk["claim"]
                if claim.get("kind") in ("tests", "build") and chk["status"] in FALLBACK_ELIGIBLE_STATUSES:
                    fb = _evaluate_claim_with_transcript_obs(claim, turn_obs, delivery, ledger)
                    if fb is not None:
                        fb_verdict, fb_status, fb_observed = fb
                        checks[idx_c] = {
                            "check": "delivery",
                            "claim": claim,
                            "status": fb_status,
                            "observed": fb_observed,
                            **ledger.contract.result(fb_verdict),
                        }
            delivery_problems = [
                f"{c['claim']['kind']}: {c['status']}"
                for c in checks
                if delivery.decision([c], policy) == "revise"
            ]

    if not matches and not eng_problems and not delivery_problems:
        return _allow()

    unverified_ids: list[str] = []
    if matches:
        start_idx = turn_start_idx if strict_turn_only else 0
        verified_found_ids: set[str] = set()
        for idx in range(start_idx, len(records)):
            rec = records[idx]
            if not _is_assistant_record(rec) and not _is_user_record(rec):
                verified_found_ids.update(_extract_verified_ids_from_tool_record(rec, provenance_map[idx]))

        seen_unverified: set[str] = set()
        for m in matches:
            norm_id = normalize_arxiv_id(m.group("id"))
            if norm_id in verified_found_ids:
                continue
            if _is_citation_adjacent_exempt(last_assistant_text, m.start(), m.end()):
                continue
            if norm_id not in seen_unverified:
                seen_unverified.add(norm_id)
                unverified_ids.append(norm_id)

    if not unverified_ids and not eng_problems and not delivery_problems:
        return _allow()

    reasons: list[str] = []
    if delivery_problems:
        reasons.append("Delivery claim(s): " + ", ".join(delivery_problems) +
                       ". Correct the statement or explicitly say what was not verified.")
    if eng_problems:
        reasons.append(
            "Code/Project verification failure(s) in final response: "
            + " | ".join(eng_problems)
            + " Fix the snippet/command/path using `verify_snippet.py` or `verify_project.py` before replying."
        )
    if unverified_ids:
        ids_str = " ".join(unverified_ids)
        scope_label = "current turn" if strict_turn_only else "session ledger"
        reasons.append(
            f"Unverified arXiv identifier(s) in final response "
            f"(not found in {scope_label}): {ids_str}. Run `verify_registry.py arxiv {ids_str}` "
            f"and confirm `status: found`, or append an immediately adjacent `[基于模型记忆，未实时核验]` tag."
        )

    return {
        "decision": "continue",
        "reason": "[cs-truth-guard Stop Gate] " + " ".join(reasons),
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Stop-lifecycle engineering, delivery evidence and citation gate.")
    parser.add_argument(
        "--strict-turn",
        action="store_true",
        help="Require verification evidence within the current user turn rather than reusing session ledger.",
    )
    parser.add_argument("--policy", choices=("fast", "balanced", "strict"),
                        default=os.environ.get("CS_TRUTH_GUARD_POLICY", "balanced"))
    args = parser.parse_args(argv)
    strict_turn = args.strict_turn or (os.environ.get("CS_TRUTH_GUARD_STRICT_TURN") == "1")

    try:
        raw_in = sys.stdin.read()
        payload = json.loads(raw_in) if raw_in.strip() else {}
        result = evaluate_stop_payload(payload, strict_turn_only=strict_turn, policy=args.policy)
    except Exception:
        result = _allow()

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
