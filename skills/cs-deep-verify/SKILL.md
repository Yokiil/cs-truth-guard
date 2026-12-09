---
name: cs-deep-verify
description: >-
  Enforces strict anti-hallucination verification, local Python/CLI introspection,
  executable proof checks, and primary-source grounding for computer science,
  software engineering, and AI/LLM tasks. Activate this skill when verifying
  Python/AI/LLM framework APIs (PyTorch, Transformers, vLLM, LLM SDKs), checking
  academic papers or frontier model specs, debugging complex errors, comparing
  technical architectures, or whenever strict factual rigor is requested.
---

# CS & AI Deep Verification Protocol (`cs-deep-verify`)

Prefer **deterministic retrieval and execution over pre-trained memory**. Internal model weights for library APIs, CLI flags, model specifications, and paper citations may be outdated or conflated.

## 1. Source Cascade (Execute Top-Down)

Stop at the earliest deterministic layer that resolves the technical question:

### Layer 1: Local Deterministic Oracles (Zero Network Latency, Highest Trust)
1. **Python & AI Ecosystem Introspection:**
   Before writing or recommending code using locally installed Python/AI libraries (`torch`, `transformers`, `openai`, `pydantic`, stdlib, etc.), verify real package versions and callable signatures with the bundled helper script [py_inspect.py](./scripts/py_inspect.py) (resolve `./scripts/py_inspect.py` relative to this `SKILL.md` file's directory):
   - Check active Python runtime & installed AI/CS package versions:
     `python "<this_skill_dir>/scripts/py_inspect.py" --env`
   - Verify exact function/class signature, defaults, and real attributes (auto-suggests closest real names when a remembered API does not exist):
     `python "<this_skill_dir>/scripts/py_inspect.py" <module.ClassOrFunc>`
2. **CLI & OS Command Introspection:**
   - **Windows PowerShell:** `Get-Command <cmd> -Syntax`, `Get-Help <cmd>`, or `<cmd> --help`
   - **POSIX (Linux/macOS):** `<cmd> --help`, `man <cmd> | col -b`, or `command -v <cmd>`
3. **Executable Proof for Logic, Math & Tensor Shapes:**
   Never mentally simulate complex regex edge cases, bitwise/floating-point precision, concurrency interleavings, or tensor shape operations (`einsum`, broadcasting, `view`/`reshape`/`permute`). Run a minimal verification one-liner or scratch script and base your answer on actual stdout.

### Layer 2: Workspace Ground Truth (When Inside a Codebase)
- Locate real definitions via search/read tools before asserting file paths, class hierarchies, or config keys.
- **Quote-First Anchoring:** Pull exact symbol names and `file:line` references into context first, then build analysis on top of those literal anchors to prevent paraphrase drift.

### Layer 3: Primary Authoritative Web Retrieval
- When local packages are not installed or external facts are required, query primary sources first (see [ai-cs-sources.md](./references/ai-cs-sources.md) for Tier-1 domain priorities).
- Trust **official docs, source repositories, RFCs, and arXiv/OpenReview papers** over third-party tutorials or aggregator blogs.

---

## 2. High-Risk AI / LLM Hallucination Traps

1. **Academic Papers & Citations:**
   - Never fabricate or guess arXiv IDs (e.g., `24xx.xxxxx`), author lists, venues, or publication years from memory.
   - Verify exact paper title, authors, and identifier via web search. If unverified, describe the method conceptually and explicitly mark the citation as unverified.
2. **Fast-Evolving LLM & Deep Learning SDKs:**
   - Watch for breaking generation shifts: `google-genai` vs. legacy `google-generativeai`; `openai` v1/v2+ Responses API vs. legacy `ChatCompletion.create`; `pydantic` v2 (`model_validate`, `model_dump`) vs. v1; `langchain` / `langgraph` modular imports; `vllm` engine args; `transformers` generation configs.
   - Always check the locally installed version via `py_inspect.py` or retrieve current official docs.
3. **Frontier Model Specs, Pricing & Benchmarks:**
   - Context window limits, knowledge cutoffs, token pricing, and leaderboard metrics change constantly. Always verify against official vendor docs/model cards before citing numbers.

---

## 3. Completion Gate & Epistemic Labeling

Before presenting final technical conclusions or claiming a fix works:

1. **Fresh Verification Gate:** Identify proof command -> Run command -> Read full exit code and output -> Confirm output actually proves the claim.
2. **Three-Tier Epistemic Transparency:** Clearly separate in your response:
   - **Verified Facts:** Backed by local execution output, `py_inspect.py` signature, workspace `file:line`, or cited official documentation.
   - **Engineering Trade-offs / Hypotheses:** Architectural recommendations or root-cause hypotheses awaiting reproduction.
   - **Calibrated Abstention:** Anything that could not be deterministically confirmed must carry `[未找到确切官方依据]` or `[基于模型记忆，未实时核验]`.
