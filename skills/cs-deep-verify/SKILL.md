---
name: cs-deep-verify
description: >-
  Verification-assisted protocol for computer science and AI/LLM workflows:
  fast local environment snapshot, zero-execution Python snippet & AST pre-check,
  CWD-isolated multi-env Python introspection, non-destructive CLI/PowerShell flag
  validation, and arXiv/OpenAlex/DOI/PyPI/npm/GitHub/URL verification. Activate
  when writing third-party Python/AI code, recommending CLI commands or GitHub
  repos, checking papers/packages/links, or debugging complex errors.
---

# CS & AI Deep Verification Protocol (`cs-deep-verify`)

Prefer **evidence-backed lookup and local pre-checks over pre-trained memory**. Resolve `./scripts/...` relative to this `SKILL.md` directory (and `../../.local_env_snapshot.md` at the plugin root).

## 1. Source Cascade & Practical Tooling (Execute Top-Down)

### Fast-Path Step 0: Cached Local Environment Snapshot (<1ms)
- Before running slow environment discovery commands, check if `<plugin_root>/.local_env_snapshot.md` exists via `read_file`.
- If present, it immediately gives you the local OS, shell constraints (e.g., Windows PowerShell 5.1 `;` chaining), default Python package versions, CLI versions, and sibling Conda/`.venv` interpreter paths (`torch`, `onnxruntime`, etc.).
- To generate or refresh it: `python "<this_skill_dir>/scripts/env_snapshot.py" --write`

### Layer 1: Local Deterministic Pre-Check Oracles (Zero Network Latency)
1. **Python Snippet Pre-Flight Check ([verify_snippet.py](./scripts/verify_snippet.py)):**
   Before handing a multi-import Python script to the user, verify syntax, `from X import Y` symbol existence, and 1-hop imported class/module attributes **without executing the snippet** (<0.2s):
   - Inline code: `python "<this_skill_dir>/scripts/verify_snippet.py" --code "<python_code>"`
   - Script or Markdown draft: `python "<this_skill_dir>/scripts/verify_snippet.py" path/to/script.py` (or `--markdown draft.md`)
2. **Python & Multi-Environment Deep Introspection ([py_inspect.py](./scripts/py_inspect.py)):**
   - Check exact callable signatures and parameter defaults (CWD-isolated by default):
     `python "<this_skill_dir>/scripts/py_inspect.py" <module.ClassOrFunc>`
   - Zero-execution static AST signature extraction for untrusted local `.py` files:
     `python "<this_skill_dir>/scripts/py_inspect.py" --ast <path/to/file.py>`
3. **CLI & PowerShell Flag Validator ([verify_cli_flags.py](./scripts/verify_cli_flags.py)):**
   Before recommending unfamiliar `git`, `docker`, `gh`, `pytest`, `uv`, or Windows PowerShell commands, verify every `--flag` / `-Param` exists in the locally installed version (never executes the target command):
   `python "<this_skill_dir>/scripts/verify_cli_flags.py" "git log --merges --format=short"`
4. **Executable Proof for Logic, Math & Tensor Shapes:**
   Never mentally simulate complex regex edge cases, bitwise/floating-point arithmetic, or tensor shape operations (`einsum`, broadcasting). Run a minimal verification one-liner and anchor your answer on actual stdout.

### Layer 2: Workspace Ground Truth (When Inside a Codebase)
- Locate real definitions via search/read tools first; use **Quote-First Anchoring** (`file:line` + exact signature) before analyzing.

### Layer 3: Public Registry, GitHub Repo & Dead-Link Verifier ([verify_registry.py](./scripts/verify_registry.py))
- **GitHub Repository Existence, Archive & Staleness Check (prevents 404 repos & abandoned libraries):**
  `python "<this_skill_dir>/scripts/verify_registry.py" github <owner/repo>`
  *(Always warn the user if `archived: true` or `maintenance_warnings` flags >2 years of inactivity.)*
- **Documentation & Reference URL Liveness Check (prevents 404 dead links; SSRF-safe):**
  `python "<this_skill_dir>/scripts/verify_registry.py" url https://...`
- **Academic Papers — arXiv Preprints + OpenAlex Full-CS Conferences/Journals + Crossref DOI:**
  - Preprints: `python "<this_skill_dir>/scripts/verify_registry.py" arxiv 2509.04664 "Paper Title"`
  - Non-arXiv CS venues (OSDI, USENIX, ICSE, NeurIPS, IEEE/ACM): `python "<this_skill_dir>/scripts/verify_registry.py" openalex "Exact Paper Title"`
  - DOIs: `python "<this_skill_dir>/scripts/verify_registry.py" doi 10.1145/...`
- **Package Registries & Supply-Chain Trust Signals (`pypi` / `npm`):**
  `python "<this_skill_dir>/scripts/verify_registry.py" pypi <pkg>`
  `python "<this_skill_dir>/scripts/verify_registry.py" npm <pkg>`
  *(Remember: `status: "found"` proves registration, not safety—always inspect `trust_signals` for single-release / repo-less slopsquatting warnings.)*

### Layer 4: Primary Authoritative Web Retrieval
- For vendor model specs, changelogs, or framework docs not installed locally, query Tier-1 primary domains first (see [ai-cs-sources.md](./references/ai-cs-sources.md)).

---

## 2. Red Flags & Anti-Rationalization Matrix

| Common CoT Excuse (Rationalization) | Engineering Reality |
| :--- | :--- |
| *"This Python snippet is simple, no need to pre-check imports."* | **Hallucinated sub-imports break on line 1.** `verify_snippet.py` checks AST + symbols in 0.2s with zero execution. |
| *"I'm sure this CLI `--flag` exists on `git`/`docker`/PowerShell."* | **CLI flags vary across OS and tool versions.** `verify_cli_flags.py` checks local `-h` / `Get-Command` in 0.2s. |
| *"I know this GitHub repo / docs URL from training."* | **Guessed URLs frequently 404 or point to archived repos.** Run `verify_registry.py github` / `url`. |
| *"I remember this paper's arXiv ID / venue."* | **Numeric IDs in weights are hallucination magnets.** Verify via `arxiv` or `openalex`, or omit the ID. |
| *"The package is `found` on PyPI, so it's safe."* | **Existence != Trustworthiness.** Inspect `trust_signals` (release count, repo URL, age) for slopsquatting risk. |
| *"The user asked why Feature X does Y, so I'll explain how."* | **Check if Feature X even does Y first.** Refute false premises instead of rationalizing them. |

---

## 3. Completion Gate & Clean-Context Auditing

1. **Five-Step Completion Gate:** Identify proof command -> Run full command -> Read full output & exit code -> Verify output proves the claim -> Present claim with evidence.
2. **Three-Tier Epistemic Labeling:** Distinguish **Verified Facts**, **Engineering Trade-offs / Hypotheses**, and **Calibrated Abstention** (`[未找到确切官方依据]` / `[基于模型记忆，未实时核验]`).
3. **Clean-Context Audit (`truth-auditor`):** Invoke the `truth-auditor` subagent for isolated `CLEAN` / `DRIFT` / `FABRICATED` review on long designs or surveys.
