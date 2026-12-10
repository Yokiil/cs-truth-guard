---
name: cs-deep-verify
description: >-
  Practical engineering verification protocol for software development and AI/CS projects:
  workspace manifest/script/dependency/path grounding, zero-candidate-execution Python
  snippet & call-argument (`kwargs`) verifier, CWD-isolated Python introspection,
  non-destructive CLI/PowerShell flag validation, and GitHub archive/PyPI/npm/dead-link checks.
---

# CS & Engineering Deep Verification Protocol (`cs-deep-verify`)

Prefer **deterministic local & workspace verification over pre-trained memory**. Resolve `./scripts/...` relative to this `SKILL.md` directory (and `../../.local_env_snapshot.md` at the plugin root).

## 1. Practical Engineering Verification Cascade (Execute Top-Down)

### Step 0: Fast Local Environment Snapshot (<1ms)
- Check `<plugin_root>/.local_env_snapshot.md` (or run `python "<this_skill_dir>/scripts/env_snapshot.py" --write`) for instant OS, shell rules, active Python & sibling `.venv`/Conda interpreters, CLI versions, and installed packages.

### Layer 1: Current Project & Workspace Grounding ([verify_project.py](./scripts/verify_project.py))
When operating inside a software project, align with its actual tech stack BEFORE writing imports, commands, or file paths:
- **Inspect manifests (`package.json` + lockfile PM, `pyproject.toml`, `requirements*.txt`, `go.mod`, `Cargo.toml`, `Makefile`, `.env.example`):**
  `python "<this_skill_dir>/scripts/verify_project.py" --root . --summary-only`
- **Verify file paths, `npm/pnpm` scripts, and whether a library is already declared in the repo:**
  `python "<this_skill_dir>/scripts/verify_project.py" --root . --check-paths src/auth.py --check-scripts build test --check-deps httpx`
- **Scan a Markdown draft for hallucinated repo paths or `npm run` scripts:**
  `python "<this_skill_dir>/scripts/verify_project.py" --root . --markdown draft.md`

### Layer 2: Code, Call-Signature & CLI Pre-Flight Oracles (Zero Network Latency)
1. **Python Snippet & Function Call-Argument Verifier ([verify_snippet.py](./scripts/verify_snippet.py)):**
   Catches `SyntaxError`, bad imports, missing attributes, **and hallucinated function/method keyword arguments (`kwargs`) & arity mismatches** (e.g. `subprocess.run(..., capture=True)` -> suggests `capture_output`; `lru_cache(..., ttl=60)`; `BaseModel.model_dump_json(pretty=True)`) without executing a single line of candidate code:
   - Inline check: `python "<this_skill_dir>/scripts/verify_snippet.py" --code "<python_code>"`
   - Strict zero-import pure AST mode: `python "<this_skill_dir>/scripts/verify_snippet.py" --pure-static --markdown draft.md`
2. **Python & Multi-Environment Deep Introspection ([py_inspect.py](./scripts/py_inspect.py)):**
   - CWD-isolated callable signature & attribute lookup: `python "<this_skill_dir>/scripts/py_inspect.py" <module.ClassOrFunc>`
   - Zero-execution static AST inspection of untrusted `.py` files: `python "<this_skill_dir>/scripts/py_inspect.py" --ast <path/to/file.py>`
3. **CLI & PowerShell Flag Validator ([verify_cli_flags.py](./scripts/verify_cli_flags.py)):**
   Verify every `--flag` / `-Parameter` exists in the locally installed CLI (`git`, `docker`, `gh`, `pytest`, `uv`, PowerShell cmdlets) without executing destructive subcommands:
   `python "<this_skill_dir>/scripts/verify_cli_flags.py" "git log --merges --format=short"`
4. **One-Liner Execution Proof for Tricky Logic:**
   Never mentally guess regex lookaheads, bitwise/float edge cases, or tensor shapes—run a minimal local expression and cite actual stdout.

### Layer 3: External Dependency, GitHub Repo & Dead-Link Verifier ([verify_registry.py](./scripts/verify_registry.py))
- **GitHub Repository Liveness, `archived` (Abandoned) & Staleness (>2y) Check:**
  `python "<this_skill_dir>/scripts/verify_registry.py" github <owner/repo>`
- **PyPI & npm Package Existence + Slopsquatting Supply-Chain Trust Signals:**
  `python "<this_skill_dir>/scripts/verify_registry.py" pypi <pkg>` / `npm <pkg>`
  *(Inspect `trust_signals`: single-release packages with no public source repository URL require explicit caution.)*
- **Documentation URL Dead-Link Check (with SSRF private-IP protection):**
  `python "<this_skill_dir>/scripts/verify_registry.py" url https://...`
- **Optional Technical Paper Verification (when literature is explicitly requested):**
  `python "<this_skill_dir>/scripts/verify_registry.py" arxiv <id_or_title>` (or `openalex` / `doi`).

---

## 2. Practical Anti-Rationalization Matrix

| Common Agent Shortcut | Real-World Project Consequence & Fix |
| :--- | :--- |
| *"I'll tell the user to run `npm run build:prod` / edit `src/utils/auth.ts`."* | **Guessed scripts & paths waste developer time.** Check `verify_project.py` in <30ms first. |
| *"`subprocess.run` definitely exists, no need to check kwargs."* | **Fake kwargs (`capture=True`, `ttl=60`, `append=True`) crash at runtime.** `verify_snippet.py` checks `inspect.signature` automatically. |
| *"Let me `import httpx` in this project's helper module."* | **Introducing undeclared dependencies breaks CI.** Check `verify_project.py --check-deps` to use what the repo already declares. |
| *"I'm sure this `git` / `docker` `--flag` exists."* | **Flags differ across versions and OSes.** Validate with `verify_cli_flags.py` in 0.2s. |
| *"This GitHub library was popular in 2023, I'll recommend it."* | **Archived or 404 repos derail tech selection.** Check `verify_registry.py github` for `archived: true` and push staleness. |

---

## 3. Delivery Gate & Auditing

1. **Evidence Before Claims:** Run the check -> inspect full output & exit code -> present working code/command anchored in real output.
2. **Clean-Context Design Audit (`truth-auditor`):** Use `truth-auditor` for isolated `CLEAN` / `DRIFT` / `FABRICATED` review on complex architecture or migration specs.
