#!/usr/bin/env python3
"""Optional Stop-lifecycle arXiv identifier ledger gate for cs-truth-guard (v0.3.1).

Scope & Guarantees:
- Acts as an **arXiv Identifier Existence & Ledger Gate** (verifying that cited
  arXiv IDs were positively returned by `verify_registry.py` with `status == "found"`).
  Note: Confirming an ID exists does not prove title/author/conclusion semantic
  alignment—use the `truth-auditor` subagent for full claim-content auditing.
- Parses structured JSON objects from tool outputs (`json.JSONDecoder.raw_decode`)
  rather than regex-scraping raw URLs or arbitrary keys, preventing failed command
  echoes (`not_found` URLs) or `read_file` drafts from polluting the verified ledger.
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
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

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


def _collect_verified_arxiv_from_obj(obj: Any, out: set[str]) -> None:
    """Recursively collect arXiv IDs ONLY from structured verify_registry `found` payloads."""
    if isinstance(obj, dict):
        if obj.get("registry") == "arxiv" and obj.get("status") == "found":
            paper = obj.get("paper")
            if isinstance(paper, dict) and isinstance(paper.get("arxiv_id"), str):
                out.add(normalize_arxiv_id(paper["arxiv_id"]))
            matches = obj.get("matches")
            if isinstance(matches, list):
                for item in matches:
                    if isinstance(item, dict) and isinstance(item.get("arxiv_id"), str):
                        out.add(normalize_arxiv_id(item["arxiv_id"]))
            return

        # Traverse wrapper dicts such as {"results": [...]}
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _collect_verified_arxiv_from_obj(val, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _collect_verified_arxiv_from_obj(item, out)


def _extract_verified_ids_from_tool_record(rec: dict[str, Any]) -> set[str]:
    """Extract arXiv IDs strictly from structured verify_registry.py `status: found` results."""
    verified: set[str] = set()
    # 1. Check if the record itself (or a dict subfield) holds structured result objects
    _collect_verified_arxiv_from_obj(rec, verified)

    # 2. Parse embedded JSON blocks inside string tool output fields (`content`, `output`, `stdout`, `result`)
    for key in ("content", "output", "stdout", "result", "text"):
        val = rec.get(key)
        if isinstance(val, str) and "arxiv" in val.lower() and "found" in val.lower():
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


def evaluate_stop_payload(payload: dict[str, Any], strict_turn_only: bool = False) -> dict[str, str]:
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

    matches = list(ARXIV_CITE_RE.finditer(last_assistant_text))
    if not matches:
        return _allow()

    evidence_scope = turn_records if strict_turn_only else records
    verified_found_ids: set[str] = set()
    for rec in evidence_scope:
        if not _is_assistant_record(rec) and not _is_user_record(rec):
            verified_found_ids.update(_extract_verified_ids_from_tool_record(rec))

    unverified_ids: list[str] = []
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

    if not unverified_ids:
        return _allow()

    ids_str = " ".join(unverified_ids)
    scope_label = "current turn" if strict_turn_only else "session ledger"
    return {
        "decision": "continue",
        "reason": (
            f"[cs-truth-guard Stop Gate] Unverified arXiv identifier(s) in final response "
            f"(not found in {scope_label}): {ids_str}. Run `verify_registry.py arxiv {ids_str}` "
            f"and confirm `status: found`, or append an immediately adjacent `[基于模型记忆，未实时核验]` tag."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Stop-lifecycle arXiv identifier ledger gate.")
    parser.add_argument(
        "--strict-turn",
        action="store_true",
        help="Require verification evidence within the current user turn rather than reusing session ledger.",
    )
    args = parser.parse_args(argv)
    strict_turn = args.strict_turn or (os.environ.get("CS_TRUTH_GUARD_STRICT_TURN") == "1")

    try:
        raw_in = sys.stdin.read()
        payload = json.loads(raw_in) if raw_in.strip() else {}
        result = evaluate_stop_payload(payload, strict_turn_only=strict_turn)
    except Exception:
        result = _allow()

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
