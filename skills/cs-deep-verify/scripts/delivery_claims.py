"""Recognize a small positive-claim vocabulary; compare it to recorder observations only."""

from __future__ import annotations

import re
import time

KINDS = ("tests", "build", "push")
POLICIES = ("fast", "balanced", "strict")
NON_ASSERTION = re.compile(
    r"(?:假设|例如|反例|示例|尚未|未能|没有|未运行|未执行|未通过|未构建|未推送|并非|不能|无法|不要|请|建议|计划|如果|若|倘若|"
    r"只要|一旦|待|等到|当[^\n，,。；;]{0,16}(?:时|后)|在[^\n，,。；;]{0,16}(?:前|之前|后|之后)|确保|确认|保证|务必|需要先|必须|"
    r"上次|上一次|此前|之前|以前|历史|旧版|预计|待验证|未核验|"
    r"\b(?:not|never|no|if|unless|once|when|whenever|after|before|until|ensure|make\s+sure|verify\s+that|confirm\s+that|"
    r"must|need\s+to|previous(?:ly)?|prior|earlier|last\s+commit|should|would|will|example|suppose|please|cannot|didn't|haven't|hasn't)\b)",
    re.I,
)
TEST_SUCCESS = re.compile(
    r"(?:测试|用例|pytest|node(?: --test)?)\s*(?:均|全部|全都|都|已|成功|:|：|\s)*通过|通过(?:了)?\s*(?:全部|所有)?\s*(?:\d+\s*(?:项|个|条)?\s*)?(?:单元|集成)?测试|"
    r"\b(?:tests?|pytest|test suite)\s+(?:have\s+|all\s+|has\s+)?(?:passed|succeeded|pass)\b|\b\d+\s+passed\b|\d+\s*(?:项|条|个)\s*通过", re.I,
)
TEST_RAN = re.compile(r"(?:已|刚)(?:经)?(?:运行|执行|跑)(?:了|过)?\s*(?:单元)?测试|\b(?:ran|executed) (?:the )?tests?\b", re.I)
BUILD = re.compile(r"(?:构建|打包|编译)(?:已|全部|均|\s|:|：)*(?:成功|通过|完成)|\bbuild (?:was |has )?(?:successful|succeeded|passed|completed)\b", re.I)
PUSH = re.compile(r"已(?:经|成功)?\s*(?:推送|push)|推送(?:已)?(?:成功|完成)|\b(?:successfully pushed|pushed to|push succeeded)\b", re.I)
FILE_COUNT = re.compile(r"(?:修改|改动|更改|变更)(?:了)?\s*(\d+)\s*个?文件|\b(?:modified|changed)\s+(\d+)\s+files?\b", re.I)
PASSED = re.compile(r"(\d+)\s*(?:(?:项|个|条)?\s*(?:单元|集成)?(?:测试|用例)?\s*(?:全部|均|已)?通过|(?:tests?\s+)?passed\b)", re.I)
SKIPPED = re.compile(r"(\d+)\s*(?:(?:项|个|条)?\s*(?:测试|用例)?\s*跳过|skipped\b)", re.I)


def parse(draft: str) -> list[dict]:
    text = re.sub(r"```.*?```|`[^`\n]*`|(?m:^[ \t]*>[^\n]*)", " ", draft, flags=re.S)
    claims = []
    for sentence in re.split(r"[。；;\n]|(?<=\.)\s+", text.replace("**", "")):
        if not sentence.strip() or re.search(r"[?？]", sentence):
            continue
        # Negation only applies within the current clause, not to the following claim.
        clauses = [c.strip() for c in re.split(r"[,，]|\bbut\b|但是", sentence, flags=re.I) if not NON_ASSERTION.search(c)]
        statement = ", ".join(clauses)
        failed_summary = re.search(r"[1-9]\d*\s*(?:failed|errors?\b|(?:项|个|条)?失败)|测试失败", statement, re.I)
        if not failed_summary and (TEST_SUCCESS.search(statement) or TEST_RAN.search(statement)):
            claim = {"kind": "tests", "ran_only": not TEST_SUCCESS.search(statement)}
            claim["all"] = bool(re.search(r"全部|所有|全量|全都|\ball\b|\bfull suite\b", statement, re.I))
            if re.search(r"\bpytest\b", statement, re.I):
                claim["runner"] = "pytest"
            elif re.search(r"\bnode\b", statement, re.I):
                claim["runner"] = "node-test"
            count = PASSED.search(statement) or re.search(r"通过(?:了)?\s*(?:全部|所有)?\s*(\d+)\s*(?:项|条|个)?\s*测试", statement)
            if count:
                claim["passed"] = int(count[1])
            skipped = SKIPPED.search(statement)
            if skipped:
                claim["skipped"] = int(skipped[1])
            claims.append(claim)
        file_count = FILE_COUNT.search(statement)
        if file_count:
            claims.append({"kind": "files", "count": int(file_count[1] or file_count[2])})
        if BUILD.search(statement):
            claims.append({"kind": "build"})
        if PUSH.search(statement):
            claims.append({"kind": "push"})
    return claims


def compare(claim: dict, event: dict, state: dict, start: float = 0) -> tuple[str, str]:
    if event.get("started", 0) < start:
        return "UNKNOWN", "predates_baseline"
    if event.get("status") != "recorded" or not event["started"] <= event.get("finished", 0) <= time.time() + 1:
        return "UNKNOWN", "run_not_stable"
    if not state["complete"] or event.get("digest") != state["digest"]:
        return "UNKNOWN", "workspace_changed"
    kind = claim["kind"]
    if claim.get("runner") and event.get("runner") != claim["runner"]:
        return "UNKNOWN", "different_test_runner"
    if type(event.get("exit_code")) is not int:
        return "UNKNOWN", "missing_exit_code"
    if kind == "push":
        if not isinstance(event.get("remote_head"), str):
            return "UNKNOWN", "missing_remote_observation"
        if not state["head"] or event.get("remote_head") != state["head"]:
            return "FAIL", "origin_head_differs"
        if state["files"]:
            return "UNKNOWN", "uncommitted_changes"
        return "PASS", "origin_head_matched_at_observation"
    if claim.get("ran_only"):
        return "PASS", "execution_observed"
    if event["exit_code"] != 0:
        return "FAIL", "nonzero_exit"
    if kind == "tests":
        counts = event.get("counts", {})
        if not isinstance(counts, dict) or not all(type(v) is int and v >= 0 for v in counts.values()):
            return "UNKNOWN", "invalid_test_counts"
        if not counts.get("passed"):
            return "UNKNOWN", "no_passing_test_count"
        if any(counts.get(k) for k in ("failed", "error", "cancelled")):
            return "FAIL", "reported_failures"
        if any(k in claim and claim[k] != counts.get(k, 0) for k in ("passed", "skipped")):
            return "FAIL", "test_count_mismatch"
        if event.get("scope") != "default" or counts.get("deselected"):
            if claim.get("all") or (not claim.get("runner") and "passed" not in claim and not claim.get("required")):
                return "UNKNOWN", "selected_tests_only"
        if claim.get("all"):
            if any(counts.get(k) for k in ("skipped", "xfailed", "xpassed", "todo")):
                return "FAIL", "not_all_passed"
    return "PASS", "observed_success"


def check(root, *, ledger, draft="", require=(), diff=False, since=None, policy="balanced") -> list[dict]:
    """Never accept an event in request JSON. Read only the active worktree's local ledger."""
    if policy not in POLICIES or not isinstance(require, (list, tuple)) or any(k not in KINDS for k in require):
        raise ValueError("Invalid delivery policy or required evidence kind")
    if type(diff) is not bool or (since is not None and (not isinstance(since, str) or not re.fullmatch(r"[0-9a-f]{32}", since))):
        raise ValueError("Expected boolean diff and a begin token for since")
    claims = parse(draft)
    for kind in dict.fromkeys(require):
        if not any(c["kind"] == kind and not c.get("ran_only") for c in claims):
            claims.append({"kind": kind, "required": True})
    checks = []
    state, baseline = None, None
    missing = "fast_policy_no_automatic_probe"
    if diff or since or require or (claims and policy != "fast"):
        try:
            state = ledger.workspace.snapshot(root)
            if since:
                baseline = ledger.baseline(state, since)
        except (ledger.Unavailable, OSError, UnicodeError) as exc:
            state = None
            missing = str(exc) if isinstance(exc, ledger.Unavailable) else "workspace_unavailable"
    diff_result = None
    if diff or since:
        result = ledger.workspace.verify_diff(state, baseline) if state else {
            "check": "diff", "status": missing, **ledger.contract.result("UNKNOWN"),
        }
        checks.append(result)
        diff_result = result
        if policy == "strict" and any(f["path"].endswith((".py", ".js", ".ts", ".mjs", "/package.json"))
                                      or f["path"] == "package.json" for f in result.get("files", [])):
            if not any(c["kind"] == "tests" and not c.get("ran_only") for c in claims):
                claims.append({"kind": "tests"})
    for claim in claims:
        observed = {}
        verdict, status = "UNKNOWN", missing
        if claim["kind"] == "files":
            if not since:
                status = "baseline_required"
            elif state and diff_result and state["complete"]:
                observed = {"count": diff_result["changed_files"]}
                if claim["count"] == observed["count"]:
                    verdict, status = "PASS", "file_count_matched"
                else:
                    verdict, status = "FAIL", "file_count_mismatch"
        elif state and (policy != "fast" or claim["kind"] in require):
            try:
                event = ledger._load(state, claim["kind"], runner=claim.get("runner"))
                verdict, status = compare(claim, event, state, baseline["started"] if baseline else 0)
                if verdict == "PASS" and claim.get("all") and not claim.get("runner"):
                    # A second suite cannot be summarized as "all tests" from the latest run alone.
                    other = "pytest" if event["runner"] == "node-test" else "node-test"
                    try:
                        prior = ledger._load(state, "tests", runner=other)
                    except ledger.Unavailable:
                        prior = None
                    if prior and prior.get("digest") == state["digest"] and (not baseline or prior["started"] >= baseline["started"]):
                        verdict, status = "UNKNOWN", "specify_test_runner"
                observed = {k: event[k] for k in ("runner", "scope", "exit_code", "counts", "head", "finished") if k in event}
            except (ledger.Unavailable, OSError, TypeError) as exc:
                status = str(exc) if isinstance(exc, ledger.Unavailable) else "evidence_unavailable"
        checks.append({"check": "delivery", "claim": claim, "status": status, "observed": observed,
                       **ledger.contract.result(verdict)})
    return checks


def decision(checks: list[dict], policy: str) -> str:
    if any(c["verdict"] == "FAIL" and c.get("severity") != "warning" for c in checks):
        return "revise"
    if any(c["verdict"] in {"PARTIAL", "UNKNOWN", "FAIL"} for c in checks):
        return "revise" if policy == "strict" else "review"
    return "allow"
