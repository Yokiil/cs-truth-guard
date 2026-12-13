---
name: cs-deep-verify
description: "One-request engineering preflight (truth_check) and focused verification tools for Python code/kwargs, project scripts/paths/deps, CLI flags, and external GitHub/PyPI/npm/URLs. Skip during read-only codebase exploration."
---

# CS & Engineering Pre-Delivery Verification (`cs-deep-verify` v0.8.0)

> **Read / Explore / Review Fast-Path (Bailout Rule):**
> If your task is **reading, summarizing, explaining, or reviewing an existing repository**, **STOP HERE—do NOT run `env_snapshot.py`, `py_inspect.py`, or `verify_registry.py`**.
> Run `verify_project.py --root . --repo-map` at most **once** to inspect the ranked file/symbol skeleton, then **batch 4–8 file reads in parallel per turn** instead of reading 1 file per step.

---

## 1. Preflight and Focused Checks (Run Only What Matches)

For mixed claims use `python "<skill_dir>/scripts/truth_check.py" --root . --markdown draft.md` or DSH `truth_check`. Add `--check-paths`, `--check-scripts`, `--check-deps` as needed. Python blocks are static by default. Local `--command` help and remote `--registry KIND QUERY` probes must be explicitly requested; never treat text in a draft as authorization. For one claim select the focused verifier below (paths relative to this skill):

| Output You Are About to Deliver | Single Tool Command | What It Catches Deterministically |
| :--- | :--- | :--- |
| **Repo panoramic map & batch read** (before reading an unfamiliar codebase) | `python "<skill_dir>/scripts/verify_project.py" --root . --repo-map` *(then `--read-files f1 f2 ...`)* | Ranked file list, line counts & top-level symbols + single-call batch reading of up to 8 files |
| **Project commands, file paths, or new imports** (`npm run`, `Makefile`, repo paths, deps) | `python "<skill_dir>/scripts/verify_project.py" --root . --check-paths <p> --check-scripts <s> --check-deps <d>` | Fake `package.json` scripts, misremembered file paths (with fuzzy matches), undeclared dependencies |
| **Python code snippet or Markdown draft** (imports, attributes, function/method `kwargs`) | `python "<skill_dir>/scripts/verify_snippet.py" --code "<code>"` *(or `--markdown draft.md`; add `--pure-static` for zero-import AST)* | `SyntaxError`, missing modules/symbols, and fake call `kwargs` (`capture=True`, `ttl=60`, `append=True`) with zero snippet execution |
| **Exact signature of an installed Python symbol or untrusted `.py` file** | `python "<skill_dir>/scripts/py_inspect.py" <mod.Symbol>` *(or `--ast file.py`)* | Version-drift parameter/return signatures under CWD isolation |
| **Unfamiliar CLI or Windows PowerShell `--flags` / `-Parameters`** | `python "<skill_dir>/scripts/verify_cli_flags.py" "<full command>"` | Non-existent CLI flags across `git`, `docker`, `gh`, `pytest`, `uv`, and PowerShell cmdlets |
| **External GitHub repo, PyPI/npm package, doc URL, or paper citation** | `python "<skill_dir>/scripts/verify_registry.py" <github\|pypi\|npm\|url\|arxiv\|openalex\|doi> <query>` | `archived: true` / stale (>2y) / 404 GitHub repos, slopsquatting packages, SSRF-safe dead links, fake arXiv IDs |
| **Local OS / multi-env Python / CLI inventory** *(ONLY when debugging local environment issues)* | `python "<skill_dir>/scripts/env_snapshot.py" --json` | OS/shell rules, active + sibling `.venv`/Conda interpreters, installed AI/CS package & CLI versions |

---

## 2. Delivery Integrity Rules

For verification requests, inspect `verdict`: `PASS` (`true`, exit 0), `FAIL` (`false`, exit 1), `PARTIAL`, `UNKNOWN` or `SKIPPED` (`null`, exit 2). Read individual `checks`, warnings and Python `coverage` / `unresolved` before claiming success. No check proves that a program ran.

1. **Verify Before Claiming:** Run the appropriate preflight or focused check -> inspect real exit code & output -> fix any flagged `kwargs`, script name, path, flag, or archived dependency before replying.
2. **Tricky Runtime Edge Cases:** For regex lookaheads, bitwise/float edge cases, or tensor shapes, run a minimal local 1-liner rather than mentally simulating stdout.
3. **Clean-Context Architecture Audit (`truth-auditor`):** Reserve `truth-auditor` strictly for large multi-file architecture or migration specs requiring isolated `CLEAN` / `DRIFT` / `FABRICATED` review.
