#!/usr/bin/env python3
"""Optional Stop-lifecycle hard gate for cs-truth-guard.

Inspects the recent turn in `transcriptPath` when the agent attempts to finish
(`terminationReason == "NO_TOOL_CALL"`). If the final response cites concrete
arXiv IDs (e.g., `arXiv:2509.04664` or `arxiv.org/abs/2509.04664`) without any
prior verification call (`verify_registry.py` or `search_web`) in the recent
transcript tail and without an explicit unverified disclaimer tag, it blocks
premature completion once and asks the agent to verify the citation first.

Fails open (`{"decision": "allow"}`) on any I/O error or when `continuationActive`
is already true so it can never cause an infinite loop.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

ARXIV_CITE_RE = re.compile(
    r"(?:\barxiv\s*:\s*|arxiv\.org/(?:abs|pdf)/)(?P<id>\d{4}\.\d{4,5})",
    re.IGNORECASE,
)
DISCLAIMER_MARKERS = (
    "未实时核验",
    "未找到确切官方依据",
    "unverified",
)
VERIFICATION_MARKERS = (
    "verify_registry.py",
    "export.arxiv.org",
    "search_web",
)


def _allow() -> dict[str, str]:
    return {"decision": "allow"}


def evaluate_stop_payload(payload: dict[str, Any]) -> dict[str, str]:
    # Never re-trigger if a Stop hook already forced a continuation this turn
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

    # Read recent tail (~64 KB) of transcript JSONL to inspect current turn context
    raw_bytes = tp.read_bytes()
    tail_text = raw_bytes[-65536:].decode("utf-8", errors="ignore")
    lines = [ln for ln in tail_text.splitlines() if ln.strip()]
    if not lines:
        return _allow()

    # Inspect the last few entries for assistant output vs verification evidence
    recent_window = "\n".join(lines[-12:])
    last_entry = lines[-1]

    matches = list(ARXIV_CITE_RE.finditer(last_entry))
    if not matches:
        return _allow()

    if any(marker in last_entry.lower() or marker in last_entry for marker in DISCLAIMER_MARKERS):
        return _allow()

    if any(v in recent_window for v in VERIFICATION_MARKERS):
        return _allow()

    cited_ids = sorted({m.group("id") for m in matches})
    ids_str = " ".join(cited_ids)
    return {
        "decision": "continue",
        "reason": (
            f"[cs-truth-guard Stop Gate] Detected unverified arXiv ID(s) ({ids_str}) in your "
            f"response without a registry or web check in recent steps. Run "
            f"`verify_registry.py arxiv {ids_str}` to confirm existence and exact authors, "
            f"or explicitly tag the citation `[基于模型记忆，未实时核验]`."
        ),
    }


def main() -> int:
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
