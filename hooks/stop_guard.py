#!/usr/bin/env python3
"""Optional Stop-lifecycle engineering & citation verification gate for cs-truth-guard (v0.9.0).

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
3. **Delivery statements**: compare positive claims to worktree-local records;
   balanced requests corrections for contradictions, strict also for missing evidence.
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
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "cs-deep-verify" / "scripts"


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
    {"run_command", "bash", "execute_command", "shell", "terminal", "cmd", "powershell"}
)
READ_FILE_DUMP_RE = re.compile(r"(?:^|\n)Showing lines \d+-\d+ of \d+\r?\n\d+:\s")
VERIFY_REGISTRY_ARXIV_CMD_RE = re.compile(
    r"verify_registry\.py[\"'\\]*\s+(?:--[A-Za-z0-9\-_]+(?:=\S+|\s+\S+)?\s+)*[\"'\\]*arxiv\b",
    re.IGNORECASE,
)
SPOOF_OR_FILE_READ_CMD_RE = re.compile(
    r"^\s*(?:echo|printf|cat|type|Get-Content|gc|Select-String|grep|rg|more|less|head|tail)\b",
    re.IGNORECASE,
)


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
            raw_calls = rec.get("tool_calls")
            if isinstance(raw_calls, list):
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

        # Tool / generic record
        tc_id = rec.get("tool_call_id") or rec.get("tool_use_id")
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
    if tool_name.strip().lower() in SHELL_TOOL_NAMES:
        return _is_authorized_verify_registry_shell_cmd(args_str) if args_str.strip() else True
    return False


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

    # Completion statements are compared with local observations, never assistant/tool prose.
    delivery = _load_helper_script("delivery_claims", "delivery_claims.py")
    delivery_problems = []
    if delivery.parse(last_assistant_text):
        if ws_root is None or not ws_root.is_dir():
            if policy == "strict":
                delivery_problems.append("workspace_unavailable")
        else:
            ledger = _load_helper_script("truth_record", "truth_record.py")
            claims = delivery.check(ws_root, ledger=ledger, draft=last_assistant_text, policy=policy)
            delivery_problems = [f"{c['claim']['kind']}: {c['status']}" for c in claims
                                 if delivery.decision([c], policy) == "revise"]

    matches = list(ARXIV_CITE_RE.finditer(last_assistant_text))
    if not matches and not eng_problems and not delivery_problems:
        return _allow()

    unverified_ids: list[str] = []
    if matches:
        provenance_map = _correlate_tool_provenance(records)
        start_idx = (last_user_idx + 1) if (strict_turn_only and last_user_idx >= 0) else 0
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
