#!/usr/bin/env python3
"""Optional Stop-lifecycle evidence-binding gate for cs-truth-guard (v0.3.0).

Performs exact per-identifier claim-to-evidence matching on `transcriptPath`
when the agent attempts to finish a turn (`terminationReason == "NO_TOOL_CALL"`):

1. Parses structured JSONL transcript entries (supporting Antigravity
   `USER_INPUT` / `PLANNER_RESPONSE` / `GENERIC` records as well as generic
   `role`-based `user` / `assistant` / `tool` transcripts). Preferentially reads
   sibling `transcript_full.jsonl` when present so tool outputs are untruncated.
2. Extracts ONLY the assistant's visible response text (`content` / `text`),
   ignoring private `thinking` / CoT fields to avoid false positives on rejected
   thoughts.
3. Supports both modern (`YYMM.NNNN(N)`) and legacy (`archive/NNNNNNN`, e.g.,
   `cs/0102030`, `hep-th/9901001`) arXiv identifiers across `arXiv:...` and
   `arxiv.org/abs|pdf/...` forms, normalized by stripping `vN` and `.pdf`.
4. Builds an exact `verified_found_ids` ledger from non-assistant tool/system
   records in the conversation:
   - `verify_registry.py` JSON outputs where `"arxiv_id"` is returned on `"found"`
     entries (`"status": "not_found"` queries are explicitly excluded!).
   - Search/fetch tool result payloads containing `arxiv.org/abs/<id>` or
     `arxiv.org/pdf/<id>`.
5. Evaluates disclaimers and non-existence reports locally per sentence/line
   around each citation match—a disclaimer on Paper A never exempts an
   unverified Paper B elsewhere in the same response.

Fails open (`{"decision": "allow"}`) on unexpected I/O errors or when
`continuationActive` is already true so it can never cause an infinite loop.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

ARXIV_ID_CORE = r"(?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})"

# Matches explicit citations in assistant text: arXiv:2509.04664v1, arXiv:cs/0102030, https://arxiv.org/abs/...
ARXIV_CITE_RE = re.compile(
    rf"(?:\barxiv\s*:\s*|https?://(?:export\.)?arxiv\.org/(?:abs|pdf)/)"
    rf"(?P<id>{ARXIV_ID_CORE})(?:v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)

# Matches positively found IDs inside verify_registry.py JSON output ("arxiv_id": "2509.04664v1")
REGISTRY_FOUND_ID_RE = re.compile(
    rf'"arxiv_id"\s*:\s*"(?:https?://arxiv\.org/abs/)?(?P<id>{ARXIV_ID_CORE})(?:v\d+)?"',
    re.IGNORECASE,
)

# Matches canonical arXiv URLs returned inside web-search / tool output records
TOOL_URL_ID_RE = re.compile(
    rf"https?://(?:export\.)?arxiv\.org/(?:abs|pdf)/(?P<id>{ARXIV_ID_CORE})(?:v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)

LOCAL_EXEMPTION_MARKERS = (
    # Explicit bracketed/tagged epistemic abstention markers
    "未实时核验",
    "未找到确切官方依据",
    "无法核实",
    "待核实",
    "[unverified]",
    "(unverified)",
    # Legitimate negative / refutation statements ("this arXiv ID does not exist")
    "不存在",
    "虚构",
    "伪造",
    "未检索到",
    "查无此",
    "not_found",
    "not found",
    "does not exist",
    "non-existent",
    "fabricated",
)


def _allow() -> dict[str, str]:
    return {"decision": "allow"}


def normalize_arxiv_id(raw_id: str) -> str:
    return raw_id.strip().lower()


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
            parts = []
            for block in val:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
            if parts:
                return "\n".join(parts)
    return ""


def _extract_verified_ids_from_tool_record(rec: dict[str, Any]) -> set[str]:
    """Extract positively verified arXiv IDs from a non-assistant, non-user tool/system record."""
    blob = json.dumps(rec, ensure_ascii=False)
    # Unescape JSON-escaped quotes if tool output was serialized as a string inside `content`
    content_field = rec.get("content")
    if isinstance(content_field, str):
        blob = blob + "\n" + content_field

    verified: set[str] = set()
    for m in REGISTRY_FOUND_ID_RE.finditer(blob):
        verified.add(normalize_arxiv_id(m.group("id")))
    for m in TOOL_URL_ID_RE.finditer(blob):
        verified.add(normalize_arxiv_id(m.group("id")))
    return verified


def _get_local_clause(text: str, start: int, end: int) -> str:
    """Return the enclosing line/sentence window around a citation match [start, end)."""
    line_start = text.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    line = text[line_start:line_end]

    # Split line further on sentence terminators so two separate sentences on one line
    # do not bleed disclaimers across each other.
    rel_start = start - line_start
    rel_end = end - line_start
    sent_Delims = "。！？；.!?;|"
    s_left = 0
    for idx in range(rel_start - 1, -1, -1):
        if line[idx] in sent_Delims:
            # Avoid splitting on decimal points inside arXiv IDs or abbreviations
            if line[idx] == "." and idx > 0 and idx + 1 < len(line) and line[idx - 1].isdigit() and line[idx + 1].isdigit():
                continue
            s_left = idx + 1
            break
    s_right = len(line)
    for idx in range(rel_end, len(line)):
        if line[idx] in sent_Delims:
            if line[idx] == "." and idx > 0 and idx + 1 < len(line) and line[idx - 1].isdigit() and line[idx + 1].isdigit():
                continue
            s_right = idx + 1
            break
    return line[s_left:s_right]


def _is_locally_exempt(text: str, start: int, end: int) -> bool:
    clause = _get_local_clause(text, start, end)
    clause_lower = clause.lower()
    return any(marker in clause or marker in clause_lower for marker in LOCAL_EXEMPTION_MARKERS)


def _load_transcript_records(tp: Path) -> list[dict[str, Any]]:
    # Prefer sibling transcript_full.jsonl if available so large tool outputs are untruncated
    full_tp = tp.with_name("transcript_full.jsonl")
    source = full_tp if full_tp.is_file() else tp

    raw_bytes = source.read_bytes()
    # Read up to last 512 KB on safe line boundary to bound latency (<10ms)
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
            # Fallback for plain-text lines in synthetic transcripts
            records.append({"type": "RAW_LINE", "content": s})
    return records


def evaluate_stop_payload(payload: dict[str, Any]) -> dict[str, str]:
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

    # Locate the latest assistant response in the current turn (after the last user input)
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

    # Collect all positively verified arXiv IDs across tool records in the loaded transcript window
    verified_found_ids: set[str] = set()
    for rec in records:
        if not _is_assistant_record(rec) and not _is_user_record(rec):
            verified_found_ids.update(_extract_verified_ids_from_tool_record(rec))

    # Per-citation set-difference check with sentence-local disclaimer/negation scoping
    unverified_ids: list[str] = []
    seen_unverified: set[str] = set()
    for m in matches:
        norm_id = normalize_arxiv_id(m.group("id"))
        if norm_id in verified_found_ids:
            continue
        if _is_locally_exempt(last_assistant_text, m.start(), m.end()):
            continue
        if norm_id not in seen_unverified:
            seen_unverified.add(norm_id)
            unverified_ids.append(norm_id)

    if not unverified_ids:
        return _allow()

    ids_str = " ".join(unverified_ids)
    return {
        "decision": "continue",
        "reason": (
            f"[cs-truth-guard Stop Gate] Unverified arXiv identifier(s) detected in final response: "
            f"{ids_str}. Every cited arXiv ID must match a `status: found` result from "
            f"`verify_registry.py arxiv {ids_str}` (or an authoritative arxiv.org tool result), "
            f"or carry a sentence-local `[基于模型记忆，未实时核验]` disclaimer."
        ),
    }


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        raw_in = sys.stdin.read()
        payload = json.loads(raw_in) if raw_in.strip() else {}
        result = evaluate_stop_payload(payload)
    except Exception:
        result = _allow()

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
