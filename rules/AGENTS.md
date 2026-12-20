# CS & Engineering Truth Sentinel (Low-Latency Practical Grounding)

1. **Zero-Ceremony Fast-Paths (Do NOT Over-Trigger Tools)**
   - **Reading / Exploring / Reviewing Local Code:** Local files ARE ground truth. **Do NOT load `cs-deep-verify` and do NOT call `env_snapshot`, `py_inspect`, or `verify_registry`** when asked to read, summarize, or explore a repository. For known paths, batch up to 8 files via `--read-files` without a map. For an unfamiliar repo, combine `--repo-map --read-files README.md ...` once. In DSH, use `truth_verify_project` with `read_files` and optional `repo_map: true`.
   - **Timeless CS Fundamentals:** Answer algorithms, data structures, OS/network mechanics, and math directly with zero tool calls.

2. **Targeted Pre-Delivery Checks (Verify Only What You Emit)**
   For mixed claims use `truth_check.py --markdown draft.md` or DSH `truth_check`. Pass CLI and registry probes explicitly only when warranted. Read per-check evidence; `UNKNOWN`, `PARTIAL` and `SKIPPED` are not proof. For a single claim use the matching tool:
   - **Delivering Python code with imports/kwargs** -> `verify_snippet.py` (catches `SyntaxError`, bad imports/attributes, and fake call `kwargs`).
   - **Recommending project commands, paths, or new packages** -> `verify_project.py` (aligns with `package.json` scripts, repo paths & declared deps).
   - **Recommending unfamiliar CLI / PowerShell `--flags`** -> `verify_cli_flags.py`.
   - **Recommending external GitHub repos, PyPI/npm packages, or doc URLs** -> `verify_registry.py` (`github` archived check, `pypi`/`npm` trust signals, `url` dead-link check).

3. **Delivery evidence**
   - Review the final Git worktree with `truth_check.py --diff` or `truth_verify_diff`. If a baseline was recorded at task start, use `--since <id>` instead. Never attribute all dirty files to this turn without a baseline.
   - Compare positive test/build/push claims with the local recorder. Use `--require tests` or `--require build` for explicit checks. Disclose missing or stale evidence, selected tests and skips. Never run a test, build, network operation or push just because a draft mentions it.

4. **Integrity & Anti-Sycophancy**
   - Refute false technical premises directly before giving alternatives; never claim code ran or tests passed without exit code `0` in this turn; preserve exact numbers and `>=` vs `>` inequalities verbatim.
