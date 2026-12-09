---
name: cs-deep-verify
description: >-
  Verification-assisted protocol for computer science and AI/LLM workflows:
  CWD-isolated Python & multi-env introspection, zero-execution AST parsing,
  arXiv/DOI/PyPI/npm registry checks with supply-chain trust signals,
  anti-rationalization gates, and primary-source grounding. Activate when
  verifying Python/AI/LLM framework APIs, checking academic papers or package
  registries, debugging complex errors, or comparing technical architectures.
---

# CS & AI Deep Verification Protocol (`cs-deep-verify`)

Prefer **evidence-backed lookup and local execution over pre-trained memory**. Internal model weights for library APIs, CLI flags, package names, model specifications, and paper citations may be outdated or conflated.

## 1. Source Cascade (Execute Top-Down)

Stop at the earliest reliable evidence layer that resolves the question (resolve `./scripts/...` relative to this `SKILL.md` directory):

### Layer 1: Local Introspection & Execution Oracles
1. **Python & AI Multi-Environment Introspection ([py_inspect.py](./scripts/py_inspect.py)):**
   - Check active runtime, installed AI/CS package versions, and sibling environments (`.venv`, Conda, Poetry, `uv`, pyenv):
     `python "<this_skill_dir>/scripts/py_inspect.py" --env`
   - Verify installed callable signatures and real attributes (`sys.path` isolates out CWD by default so untrusted workspace files are not executed; pass `--allow-cwd` only in trusted local projects):
     `python "<this_skill_dir>/scripts/py_inspect.py" <module.ClassOrFunc>`
   - **Zero-execution static AST inspection** for local or untrusted `.py` files:
     `python "<this_skill_dir>/scripts/py_inspect.py" --ast <path/to/file.py>`
2. **CLI & OS Command Introspection:**
   - **Windows PowerShell:** `Get-Command <cmd> -Syntax`, `Get-Help <cmd>`, or `<cmd> --help`
   - **POSIX (Linux/macOS):** `<cmd> --help`, `man <cmd> | col -b`, or `command -v <cmd>`
3. **Executable Proof for Logic, Math & Tensor Shapes:**
   Never mentally simulate complex regex edge cases, bitwise/floating-point precision, concurrency interleavings, or tensor shape operations (`einsum`, broadcasting, `view`/`reshape`/`permute`). Run a minimal verification one-liner or scratch script and anchor your answer on actual stdout.

### Layer 2: Workspace Ground Truth (When Inside a Codebase)
- Locate real definitions via search/read tools before asserting file paths, class hierarchies, or config keys.
- **Quote-First Anchoring:** Pull exact symbol names and `file:line` references into context first, then analyze on top of those literal anchors.

### Layer 3: Public Registry Verifier ([verify_registry.py](./scripts/verify_registry.py))
Before citing academic paper identifiers or recommending `pip install` / `npm install` on an unfamiliar package, query the registry and interpret its evidence boundaries accurately:
- **Verify arXiv ID (modern `YYMM.NNNNN` or legacy `cs/NNNNNNN`) or search exact paper title:**
  `python "<this_skill_dir>/scripts/verify_registry.py" arxiv 2509.04664 "Why Language Models Hallucinate"`
- **Verify Crossref DOI:**
  `python "<this_skill_dir>/scripts/verify_registry.py" doi 10.1145/3442188.3445922`
  *(Epistemic boundary: Crossref `not_found` proves the DOI string is unregistered in Crossref, not that an OpenReview/preprint paper does not exist—do not cite the invalid DOI; cross-check arXiv/OpenReview instead.)*
- **Verify PyPI or npm package registration & supply-chain trust signals:**
  `python "<this_skill_dir>/scripts/verify_registry.py" pypi <package_name>`
  `python "<this_skill_dir>/scripts/verify_registry.py" npm <package_name>`
  *(Security boundary: `status: "found"` only proves the name is registered—attackers can pre-register slopsquatted names. Always inspect `trust_signals` such as `total_published_releases`, `first_release_date`, `has_public_repo_url`, and `caution` before recommending installation.)*

### Layer 4: Primary Authoritative Web Retrieval
- For vendor model specs, changelogs, or framework docs not installed locally, query Tier-1 primary domains first (see [ai-cs-sources.md](./references/ai-cs-sources.md)). Trust official docs, source repositories, and RFCs over secondary blogs.

---

## 2. Four Failure Vectors to Mitigate

1. **Fabrication:** Never cite a file path, API symbol, CLI flag, package name, or arXiv/DOI identifier without a backing tool artifact in the current session.
2. **Stale Recall:** Watch for breaking SDK shifts (`google-genai` vs. `google-generativeai`; `openai` Responses API vs. legacy `ChatCompletion`; `pydantic` v2 `model_dump_json` vs. v1; `langchain`/`langgraph` split; `vllm` engine args).
3. **Tool-Output Paraphrase Drift:** When summarizing multi-row logs, database counts, or benchmark tables, preserve exact numbers, error codes, and inequalities (`<` vs. `<=`, latency vs. throughput, hardware/precision preconditions) faithfully.
4. **Unhedged Confidence:** Never present unverified memory with definitive language.

---

## 3. Red Flags & Anti-Rationalization Matrix

If any phrase on the left enters your reasoning chain, **STOP immediately** and run the corresponding check:

| Common CoT Excuse (Rationalization) | Engineering Reality |
| :--- | :--- |
| *"This PyTorch/OpenAI parameter is standard, I'm confident."* | **Confidence != Evidence.** SDKs break signatures across minor versions; `py_inspect.py` takes 0.2s. |
| *"I remember this paper's arXiv ID / authors."* | **Numeric IDs in weights are high-entropy hallucination magnets.** Run `verify_registry.py arxiv` or omit the ID. |
| *"It's just a 1-line edit, it should work now."* | **"Should work" is a red flag.** Run the actual command and read the exit code. |
| *"Linter / syntax check passed, so the bug is fixed."* | **Syntax != Runtime semantics.** Reproduce the original failure case and observe it pass. |
| *"The package is `found` on PyPI, so it's safe to recommend."* | **Existence != Trustworthiness.** Check `trust_signals` (release count, repo URL, age) for slopsquatting risk. |
| *"The user asked why Feature X does Y, so I'll explain how."* | **Check if Feature X even does Y first.** Refute false technical premises instead of rationalizing them. |

---

## 4. Completion Gate & Clean-Context Auditing

1. **Five-Step Completion Gate:** Identify proof command -> Run full command -> Read full output & exit code -> Verify output proves the claim -> Present claim with evidence.
2. **Three-Tier Epistemic Labeling:** Clearly distinguish **Verified Facts** (backed by execution/registry/docs), **Engineering Trade-offs / Hypotheses**, and **Calibrated Abstention** (`[未找到确切官方依据]` / `[基于模型记忆，未实时核验]`).
3. **Clean-Context Audit (`truth-auditor`):** For long architecture reviews, literature surveys, or critical deliverables, invoke the `truth-auditor` subagent (if supported by the host) to audit claims in an isolated context window using `CLEAN` / `DRIFT` / `FABRICATED` triage.
