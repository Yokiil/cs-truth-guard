#!/usr/bin/env python3
"""Read the final worktree, including staged and new files. No checkout or candidate execution."""

from __future__ import annotations

import ast
import datetime as _dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

_contract_key = "_cs_truth_guard_truth_contract"
if _contract_key in sys.modules:
    contract = sys.modules[_contract_key]
else:
    _cspec = importlib.util.spec_from_file_location(_contract_key, Path(__file__).with_name("truth_contract.py"))
    assert _cspec and _cspec.loader
    contract = importlib.util.module_from_spec(_cspec)
    sys.modules[_contract_key] = contract
    _cspec.loader.exec_module(contract)

project = contract.load_script("verify_project")
MAX_FILES = 200
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024

_POLYGLOT_SUFFIXES = (
    ".py",
    ".pyi",
    ".json",
    ".js",
    ".mjs",
    ".cjs",
    ".toml",
    ".sh",
    ".bash",
    ".ts",
    ".mts",
    ".cts",
    ".tsx",
)

_STRIPPED_SUBPROCESS_ENV = frozenset(
    {
        "NODE_OPTIONS",
        "NODE_REPL_EXTERNAL_MODULE",
        "BASH_ENV",
        "ENV",
        "PROMPT_COMMAND",
    }
)

# Constant zero-execution probe using Node's built-in Amaro TypeScript parser (`node:module`).
# Direct `node --check <file.ts>` in Node 22/24 routes non-ESM `.ts` files into CJS `wrapSafe`
# without stripping types (false positive on `interface`/`type`) and silently exits 0 on broken
# ESM `.ts` files under `--experimental-detect-module` (false negative).
_TS_STRIP_PROBE = (
    'const fs=require("node:fs"),m=require("node:module");'
    'if(typeof m.stripTypeScriptTypes!=="function"){'
    'process.stdout.write(JSON.stringify({status:"unavailable"}));process.exit(0);}'
    'const src=fs.readFileSync(process.argv[1],"utf8").replace(/^\\uFEFF/,"");'
    'try{try{m.stripTypeScriptTypes(src,{mode:"transform",sourceUrl:"check.ts"});}'
    'catch(e){if(e&&e.code==="ERR_INVALID_ARG_VALUE"){'
    'm.stripTypeScriptTypes(src,{mode:"strip",sourceUrl:"check.ts"});}else{throw e;}}'
    'process.stdout.write(JSON.stringify({status:"ok"}));}'
    'catch(e){const code=(e&&e.code)||"",st=String((e&&e.stack)||"");'
    'const hit=st.match(/^check\\.ts:(\\d+)/m);const line=hit?Number(hit[1]):1;'
    'if(code==="ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX"){'
    'process.stdout.write(JSON.stringify({status:"unsupported"}));}'
    'else if(code==="ERR_INVALID_TYPESCRIPT_SYNTAX"||(e&&e.name==="SyntaxError")){'
    'process.stdout.write(JSON.stringify({status:"syntax_error",line}));}'
    'else{process.stdout.write(JSON.stringify({status:"unknown"}));}}'
)

_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TOML_INT_RE = re.compile(
    r"^(?:[+-]?(?:0|[1-9](?:_?[0-9])*)|0x[0-9a-fA-F](?:_?[0-9a-fA-F])*|"
    r"0o[0-7](?:_?[0-7])*|0b[01](?:_?[01])*)$"
)
_TOML_FLOAT_RE = re.compile(
    r"^[+-]?(?:(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|"
    r"[eE][+-]?[0-9](?:_?[0-9])*)|inf|nan)$"
)
_TOML_DATETIME_RE = re.compile(
    r"^(?:(\d{4})-(\d{2})-(\d{2})(?:[Tt ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})?)?|"
    r"(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?)$"
)
_TOML_BASIC_ESCAPES = frozenset({'b', 't', 'n', 'f', 'r', '"', '\\'})


class Unavailable(Exception):
    """A bounded, non-sensitive reason why we cannot certify this workspace."""


class _TomlSyntaxError(Exception):
    def __init__(self, message: str, line: int, column: int) -> None:
        super().__init__(message)
        self.lineno = max(1, line)
        self.colno = max(1, column)


def _clean_subprocess_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _STRIPPED_SUBPROCESS_ENV}
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return env


def _safe_disk_path(state: dict, name: str) -> Path:
    root = state["root"].resolve()
    path = root / name
    if path.is_symlink():
        raise Unavailable("indirect_path")
    resolved = path.resolve()
    if resolved != path or not resolved.is_relative_to(root) or not resolved.is_file():
        raise Unavailable("indirect_path")
    if resolved.stat().st_size > MAX_FILE_BYTES:
        raise Unavailable("unsupported_or_large_file")
    return resolved


def _is_wsl_bash_stub(path_str: str) -> bool:
    """Reject Windows System32 / WindowsApps WSL launcher stubs that hang or fail without a distro."""
    norm = path_str.replace("/", "\\").lower()
    return (
        "\\windows\\system32\\bash.exe" in norm
        or "\\windows\\sysnative\\bash.exe" in norm
        or "\\windows\\syswow64\\bash.exe" in norm
        or "\\windowsapps\\bash.exe" in norm
    )


def _windows_git_bash_candidates() -> list[Path]:
    candidates: list[Path] = []
    seen: set[str] = set()
    git_hit = shutil.which("git")
    if git_hit:
        try:
            git_root = Path(git_hit).resolve().parents[1]
            for rel in ("bin/bash.exe", "usr/bin/bash.exe"):
                cand = git_root / rel
                key = str(cand).lower()
                if key not in seen:
                    seen.add(key)
                    candidates.append(cand)
        except (OSError, IndexError):
            pass
    for env_key, fallback in (
        ("ProgramFiles", r"C:\Program Files"),
        ("ProgramW6432", r"C:\Program Files"),
        ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    ):
        base = os.environ.get(env_key) or fallback
        for rel in ("Git/bin/bash.exe", "Git/usr/bin/bash.exe"):
            cand = Path(base) / rel
            key = str(cand).lower()
            if key not in seen:
                seen.add(key)
                candidates.append(cand)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        for rel in ("Programs/Git/bin/bash.exe", "Programs/Git/usr/bin/bash.exe"):
            cand = Path(local_app) / rel
            key = str(cand).lower()
            if key not in seen:
                seen.add(key)
                candidates.append(cand)
    return candidates


def _find_bash() -> str | None:
    """Locate a genuine `bash` executable, skipping Windows WSL stubs."""
    which_hit = shutil.which("bash")
    if which_hit and not _is_wsl_bash_stub(which_hit):
        return which_hit
    if os.name != "nt":
        return None
    # On Windows, System32/WindowsApps WSL stubs often precede Git Bash on PATH or Git Bash is installed off-PATH.
    for entry_dir in os.environ.get("PATH", "").split(os.pathsep):
        entry_dir = entry_dir.strip().strip('"')
        if not entry_dir:
            continue
        cand = Path(entry_dir) / "bash.exe"
        if not _is_wsl_bash_stub(str(cand)) and cand.is_file():
            return str(cand)
    for cand in _windows_git_bash_candidates():
        if not _is_wsl_bash_stub(str(cand)) and cand.is_file():
            return str(cand)
    return None


def git(root: Path, *args: str, optional: bool = False) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(root), *args],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable("git_unavailable") from exc
    if proc.returncode and not (optional and proc.returncode == 1):
        raise Unavailable("git_read_failed")
    return proc.stdout


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(root: Path) -> dict[str, Any]:
    """HEAD + index entries + contents of non-ignored changes. Never persist source bytes."""
    probe_dir = root.resolve()
    if not probe_dir.is_dir():
        raise Unavailable("git_root_required")
    if (probe_dir / ".git").exists():
        repo_root = probe_dir
    else:
        try:
            top_raw = git(probe_dir, "rev-parse", "--show-toplevel").decode("utf-8", errors="replace").strip()
        except Unavailable as exc:
            raise Unavailable("git_root_required") from exc
        if not top_raw:
            raise Unavailable("git_root_required")
        repo_root = Path(top_raw).resolve()
    root = repo_root
    git_dir_raw = Path(git(root, "rev-parse", "--git-dir").decode("utf-8", errors="replace").strip())
    git_dir = (git_dir_raw if git_dir_raw.is_absolute() else (root / git_dir_raw)).resolve()
    head = git(root, "rev-parse", "--verify", "--quiet", "HEAD", optional=True).decode().strip()
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", optional=True).decode().strip()
    raw = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    files = {}
    contents = {}
    excluded = 0
    total = 0
    complete = True
    for item in raw.split(b"\0"):
        if not item:
            continue
        xy, name = item[:2].decode(), item[3:].decode()
        if project._is_sensitive_or_ignored_rel_path(name):
            excluded += 1
            continue
        if len(files) >= MAX_FILES:
            raise Unavailable("too_many_changes")
        path = root / name
        entry = files[name] = {"xy": xy}
        if "U" in xy or xy in {"AA", "DD"}:
            entry["reason"] = "merge_conflict"
        elif path.is_symlink() or path.resolve() != path or not path.resolve().is_relative_to(root):
            entry["reason"] = "indirect_path"
        elif not path.exists():
            entry["deleted"] = True
        elif not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            entry["reason"] = "unsupported_or_large_file"
        else:
            with path.open("rb") as stream:
                data = stream.read(MAX_FILE_BYTES + 1)
            total += len(data)
            if total > MAX_TOTAL_BYTES or len(data) > MAX_FILE_BYTES:
                raise Unavailable("snapshot_budget_exceeded")
            contents[name] = data
            entry["sha256"] = digest(data)
        if "reason" in entry:
            complete = False
    index = digest(git(root, "ls-files", "--stage", "-z"))
    identity = digest(str(root).encode())
    fingerprint = digest(json.dumps([identity, head, branch, index, files], sort_keys=True).encode())
    return {"root": root, "store": git_dir / "cs-truth-guard", "workspace": identity, "head": head,
            "branch": branch, "digest": fingerprint, "files": files, "contents": contents,
            "complete": complete, "excluded": excluded}


def _ranges(state: dict, name: str, entry: dict) -> list[tuple[int, int]]:
    if not state["head"] or entry["xy"] in {"??", "A ", "AM"}:
        return [(1, len(state["contents"][name].splitlines()))]
    patch = git(state["root"], "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color",
                "--unified=0", state["head"], "--", name)
    return [(int(start), int(start) + int(n or 1) - 1)
            for start, n in re.findall(rb"^@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", patch, re.M) if n != b"0"]


def _python(state: dict, name: str, text: str, spans: list[tuple[int, int]]) -> dict:
    snippet = contract.load_script("verify_snippet")
    root = state["root"]
    result = snippet.verify_python_code(text, pure_static=True, cwd=root, sibling_envs=[])
    if result["status"] == "syntax_error":
        error = result["syntax_error"]
        return {**contract.result("FAIL"), "issues": [{"kind": "syntax_error", "line": error["line"]}]}
    # Parse the whole module for alias context, but report only changed call/import sites.
    nodes = list(ast.walk(ast.parse(text)))
    touched = set()
    imports = set()
    for node in nodes:
        if not isinstance(node, (ast.Call, ast.Attribute, ast.Import, ast.ImportFrom)):
            continue
        if any(start <= (node.end_lineno or node.lineno) and end >= node.lineno for start, end in spans):
            touched.add(node.lineno)
            if isinstance(node, ast.Import):
                imports.update(a.name.split('.')[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                imports.add(node.module.split('.')[0])
    issues, uncertain = [], []
    for finding in result.get("issues", []):
        if finding.get("line") not in touched:
            continue
        # A package absent from this interpreter may be a workspace module or remote-only dependency.
        if finding["kind"] == "module_not_found":
            uncertain.append(finding)
        else:
            issues.append(finding)
    for item in result.get("unresolved", []) + result.get("warnings", []):
        if item.get("line") in touched:
            uncertain.append(item)
    external = sorted(m for m in imports - snippet.STDLIB_NAMES if not any(
        (base / (m + ".py")).is_file() or (base / m).is_dir() for base in (root, root / "src")
    ))
    if external:
        declared = project.verify_project_claims(root, check_deps=external)
        uncertain.extend(declared["warnings"])
    if result["verdict"] == "SKIPPED":
        uncertain.append({"kind": "no_supported_calls"})
    verdict = "FAIL" if issues else "PARTIAL" if uncertain else "PASS"
    return {**contract.result(verdict), "imports": sorted(imports),
            "issue_count": len(issues), "issues": issues[:12],
            "unresolved_count": len(uncertain), "unresolved": uncertain[:6]}


def _json(state: dict, name: str, text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {**contract.result("FAIL"), "issues": [{"kind": "invalid_json", "line": exc.lineno}]}
    if Path(name).name != "package.json":
        return contract.result("PASS")
    keys = ("scripts", "dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
    if not isinstance(data, dict) or any(not isinstance(data.get(k, {}), dict) for k in keys):
        return {**contract.result("FAIL"), "issues": [{"kind": "invalid_node_manifest"}]}
    previous = {}
    if state["head"] and state["files"][name]["xy"] not in {"??", "A ", "AM"}:
        ref = f"{state['head']}:{name}"
        try:
            if int(git(state["root"], "cat-file", "-s", ref)) > MAX_FILE_BYTES:
                raise Unavailable("old_manifest_too_large")
            previous = json.loads(git(state["root"], "cat-file", "blob", ref))
        except (ValueError, Unavailable):
            return {**contract.result("PARTIAL"), "reason": "previous_manifest_unavailable"}
    changes = {}
    for section in keys:
        old = previous.get(section) if isinstance(previous, dict) else None
        old = old if isinstance(old, dict) else {}
        new = data.get(section, {})
        if old != new:
            changes[section] = {"added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
                                "modified": sorted(k for k in old.keys() & new.keys() if old[k] != new[k])}
    return {**contract.result("PASS"), "manifest_changes": changes}


def _parse_node_syntax_line(stderr: str, target: Path) -> int:
    header = stderr.split("SyntaxError", 1)[0]
    escaped_name = re.escape(target.name)
    for raw_line in reversed(header.splitlines()):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(("(node:", "(Use ", "at ")):
            continue
        match = re.search(rf"(?:^|[\\/]){escaped_name}:(\d+)(?::\d+)?\s*$", stripped)
        if match:
            return int(match.group(1))
    for raw_line in reversed(header.splitlines()):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(("(node:", "(Use ", "at ")):
            continue
        match = re.search(r":(\d+)(?::\d+)?\s*$", stripped)
        if match:
            return int(match.group(1))
    return 1


def _nearest_package_type(root: Path, target: Path) -> str | None:
    cur = target.parent
    while cur == root or cur.is_relative_to(root):
        pkg = cur / "package.json"
        if pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                return None
            pkg_type = data.get("type") if isinstance(data, dict) else None
            return pkg_type if pkg_type in ("module", "commonjs") else None
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return None


def _javascript(state: dict, name: str, text: str) -> dict:
    """Syntax-check `.js`/`.mjs`/`.cjs` on disk via `node --check` without executing user code."""
    node_bin = shutil.which("node")
    if not node_bin:
        return {**contract.result("UNKNOWN"), "reason": "node_unavailable"}
    target = _safe_disk_path(state, name)
    env = _clean_subprocess_env()
    try:
        proc = subprocess.run(
            [node_bin, "--check", str(target)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {**contract.result("UNKNOWN"), "reason": "node_unavailable"}
    if proc.returncode == 0:
        # Work around Node 22.12+/24 `--experimental-detect-module` bug where `node --check`
        # exits 0 on broken ESM `.js` files when nearest `package.json` omits `"type"`.
        if (
            target.suffix.lower() == ".js"
            and _nearest_package_type(state["root"].resolve(), target) is None
            and re.search(r"(?m)^\s*(?:import|export)\b", text)
        ):
            raw = state["contents"][name]
            try:
                esm = subprocess.run(
                    [node_bin, "--input-type=module", "--check"],
                    input=raw, capture_output=True, timeout=5, check=False, env=env,
                )
                if esm.returncode != 0:
                    cjs = subprocess.run(
                        [node_bin, "--input-type=commonjs", "--check"],
                        input=raw, capture_output=True, timeout=5, check=False, env=env,
                    )
                    if cjs.returncode != 0:
                        esm_err = esm.stderr.decode("utf-8", errors="replace")
                        if "SyntaxError" in esm_err:
                            line = _parse_node_syntax_line(esm_err, target)
                            return {**contract.result("FAIL"), "issues": [{"kind": "syntax_error", "line": line}]}
            except (OSError, subprocess.TimeoutExpired):
                return {**contract.result("UNKNOWN"), "reason": "node_unavailable"}
        return contract.result("PASS")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if "ERR_INVALID_PACKAGE_CONFIG" in stderr and "SyntaxError" not in stderr:
        return {**contract.result("UNKNOWN"), "reason": "invalid_package_config"}
    if "SyntaxError" not in stderr:
        return {**contract.result("UNKNOWN"), "reason": "analysis_unavailable"}
    line = _parse_node_syntax_line(stderr, target)
    return {**contract.result("FAIL"), "issues": [{"kind": "syntax_error", "line": line}]}


def _typescript(state: dict, name: str) -> dict:
    """Syntax-check `.ts`/`.mts`/`.cts` via Node's built-in Amaro strip-types parser; skip `.tsx`."""
    if name.lower().endswith(".tsx"):
        return {**contract.result("SKIPPED"), "reason": "tsx_unsupported"}
    node_bin = shutil.which("node")
    if not node_bin:
        return {**contract.result("UNKNOWN"), "reason": "node_unavailable"}
    target = _safe_disk_path(state, name)
    try:
        proc = subprocess.run(
            [node_bin, "--no-warnings", "-e", _TS_STRIP_PROBE, "--", str(target)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
            env=_clean_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {**contract.result("UNKNOWN"), "reason": "node_unavailable"}
    if proc.returncode != 0:
        return {**contract.result("UNKNOWN"), "reason": "analysis_unavailable"}
    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {**contract.result("UNKNOWN"), "reason": "analysis_unavailable"}
    status = payload.get("status")
    if status == "ok":
        return contract.result("PASS")
    if status == "syntax_error":
        line = payload.get("line")
        return {**contract.result("FAIL"), "issues": [{"kind": "syntax_error", "line": int(line) if isinstance(line, int) and line > 0 else 1}]}
    if status == "unavailable":
        return {**contract.result("SKIPPED"), "reason": "typescript_strip_unavailable"}
    if status == "unsupported":
        return {**contract.result("SKIPPED"), "reason": "unsupported_typescript_syntax"}
    return {**contract.result("UNKNOWN"), "reason": "analysis_unavailable"}


def _shell(state: dict, name: str) -> dict:
    """Syntax-check `.sh`/`.bash` via `bash -n` without executing commands; guard against WSL stubs."""
    bash_bin = _find_bash()
    if not bash_bin:
        return {**contract.result("UNKNOWN"), "reason": "bash_unavailable"}
    target = _safe_disk_path(state, name)
    try:
        proc = subprocess.run(
            [bash_bin, "-n", "--", str(target)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
            env=_clean_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {**contract.result("UNKNOWN"), "reason": "bash_unavailable"}
    if proc.returncode == 0:
        return contract.result("PASS")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    line_match = re.search(r":\s*line\s+(\d+):", stderr, re.I)
    stderr_low = stderr.lower()
    if proc.returncode in (1, 2) and (
        line_match or "syntax error" in stderr_low or "unexpected eof" in stderr_low
    ):
        line = int(line_match.group(1)) if line_match else 1
        return {**contract.result("FAIL"), "issues": [{"kind": "syntax_error", "line": line}]}
    return {**contract.result("UNKNOWN"), "reason": "bash_unavailable"}


class _FallbackTomlScanner:
    """Strict zero-dependency TOML 1.0 syntax & structure parser for Python 3.10."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.length = len(text)
        self.pos = 0
        self.line = 1
        self.col = 1

    def _err(self, msg: str, line: int | None = None, col: int | None = None) -> _TomlSyntaxError:
        return _TomlSyntaxError(msg, self.line if line is None else line, self.col if col is None else col)

    def _peek(self, count: int = 1) -> str:
        return self.text[self.pos : self.pos + count]

    def _advance(self, count: int = 1) -> str:
        out = self.text[self.pos : self.pos + count]
        for ch in out:
            if ch == "\n":
                self.line += 1
                self.col = 1
            else:
                self.col += 1
        self.pos += len(out)
        return out

    def _skip_ws(self, *, allow_newlines: bool = False) -> None:
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch in (" ", "\t") or (allow_newlines and ch in ("\r", "\n")):
                if ch == "\r" and self._peek(2) != "\r\n":
                    raise self._err("Bare CR is not allowed in TOML")
                self._advance()
            elif allow_newlines and ch == "#":
                self._skip_comment()
            else:
                break

    def _skip_comment(self) -> None:
        while self.pos < self.length and self.text[self.pos] != "\n":
            ch = self.text[self.pos]
            if ch == "\r" and self._peek(2) != "\r\n":
                raise self._err("Bare CR is not allowed in comment")
            if ("\x00" <= ch <= "\x08") or ("\x0a" < ch <= "\x1f" and ch != "\r") or ch == "\x7f":
                raise self._err("Invalid control character in comment")
            self._advance()

    def _expect_line_end(self) -> None:
        self._skip_ws()
        if self.pos >= self.length:
            return
        if self.text[self.pos] == "#":
            self._skip_comment()
        if self.pos < self.length:
            if self._peek(2) == "\r\n":
                self._advance(2)
            elif self.text[self.pos] == "\n":
                self._advance()
            else:
                raise self._err("Unexpected trailing characters after statement")

    def _read_string(self) -> str:
        start_line, start_col = self.line, self.col
        if self._peek(3) == '"""':
            self._advance(3)
            buf: list[str] = []
            while self.pos < self.length:
                if self._peek(3) == '"""':
                    self._advance(3)
                    extra = 0
                    while extra < 2 and self._peek() == '"':
                        buf.append('"')
                        self._advance()
                        extra += 1
                    return "".join(buf)
                ch = self._advance()
                if ch == "\\":
                    if self.pos >= self.length:
                        raise self._err("Unterminated escape", start_line, start_col)
                    nxt = self.text[self.pos]
                    if nxt in (" ", "\t", "\r", "\n"):
                        self._skip_ws(allow_newlines=True)
                        continue
                    self._read_escape_after_backslash(buf)
                else:
                    buf.append(ch)
            raise self._err("Unterminated multiline basic string", start_line, start_col)

        if self._peek(3) == "'''":
            self._advance(3)
            buf = []
            while self.pos < self.length:
                if self._peek(3) == "'''":
                    self._advance(3)
                    extra = 0
                    while extra < 2 and self._peek() == "'":
                        buf.append("'")
                        self._advance()
                        extra += 1
                    return "".join(buf)
                buf.append(self._advance())
            raise self._err("Unterminated multiline literal string", start_line, start_col)

        quote = self._advance()
        buf = []
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch in ("\r", "\n"):
                raise self._err("Unterminated string literal")
            if ("\x00" <= ch <= "\x08") or ("\x0a" < ch <= "\x1f") or ch == "\x7f":
                raise self._err("Invalid control character in string")
            self._advance()
            if ch == quote:
                return "".join(buf)
            if quote == '"' and ch == "\\":
                self._read_escape_after_backslash(buf)
            else:
                buf.append(ch)
        raise self._err("Unterminated string literal", start_line, start_col)

    def _read_escape_after_backslash(self, buf: list[str]) -> None:
        if self.pos >= self.length:
            raise self._err("Unterminated escape sequence")
        esc = self._advance()
        if esc in _TOML_BASIC_ESCAPES:
            buf.append(esc)
            return
        if esc in ("u", "U"):
            digits = 4 if esc == "u" else 8
            hex_part = self._peek(digits)
            if len(hex_part) != digits or not all(c in "0123456789abcdefABCDEF" for c in hex_part):
                raise self._err("Invalid unicode escape")
            codepoint = int(hex_part, 16)
            if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
                raise self._err("Invalid unicode scalar value")
            self._advance(digits)
            buf.append(chr(codepoint))
            return
        raise self._err("Invalid escape sequence")

    def _read_key_segment(self) -> str:
        self._skip_ws()
        if self.pos >= self.length:
            raise self._err("Expected key")
        ch = self.text[self.pos]
        if ch in ('"', "'"):
            if self._peek(3) in ('"""', "'''"):
                raise self._err("Multiline strings cannot be keys")
            return self._read_string()
        start = self.pos
        start_line, start_col = self.line, self.col
        while self.pos < self.length and self.text[self.pos] not in (" ", "\t", ".", "=", "]", "}", "\r", "\n", "#"):
            self._advance()
        seg = self.text[start : self.pos]
        if not seg or not _TOML_BARE_KEY_RE.match(seg):
            raise self._err("Invalid bare key", start_line, start_col)
        return seg

    def _read_dotted_key(self) -> list[str]:
        parts = [self._read_key_segment()]
        while True:
            self._skip_ws()
            if self._peek() == ".":
                self._advance()
                parts.append(self._read_key_segment())
            else:
                break
        return parts

    def _read_value(self) -> Any:
        self._skip_ws()
        if self.pos >= self.length:
            raise self._err("Expected value")
        ch = self.text[self.pos]
        if ch in ('"', "'"):
            return self._read_string()
        if ch == "[":
            return self._read_array()
        if ch == "{":
            return self._read_inline_table()
        return self._read_scalar()

    def _read_array(self) -> list[Any]:
        start_line, start_col = self.line, self.col
        self._advance()  # '['
        items: list[Any] = []
        while True:
            self._skip_ws(allow_newlines=True)
            if self.pos >= self.length:
                raise self._err("Unclosed array", start_line, start_col)
            if self._peek() == "]":
                self._advance()
                return items
            items.append(self._read_value())
            self._skip_ws(allow_newlines=True)
            if self.pos >= self.length:
                raise self._err("Unclosed array", start_line, start_col)
            nxt = self._peek()
            if nxt == ",":
                self._advance()
            elif nxt == "]":
                self._advance()
                return items
            else:
                raise self._err("Expected ',' or ']' in array")

    def _read_inline_table(self) -> dict[str, Any]:
        start_line, start_col = self.line, self.col
        self._advance()  # '{'
        table: dict[str, Any] = {}
        defined_scalars: set[tuple[str, ...]] = set()
        self._skip_ws()
        if self._peek() == "}":
            self._advance()
            return table
        while True:
            self._skip_ws()
            if self.pos >= self.length:
                raise self._err("Unclosed inline table", start_line, start_col)
            if self.text[self.pos] in ("\r", "\n"):
                raise self._err("Newlines are not allowed in TOML 1.0 inline tables")
            key_line, key_col = self.line, self.col
            keys = self._read_dotted_key()
            self._skip_ws()
            if self._peek() != "=":
                raise self._err("Expected '=' in inline table")
            self._advance()
            val = self._read_value()
            _assign_dotted(table, keys, val, defined_scalars, (), key_line, key_col)
            self._skip_ws()
            if self.pos >= self.length:
                raise self._err("Unclosed inline table", start_line, start_col)
            nxt = self._peek()
            if nxt == ",":
                self._advance()
                self._skip_ws()
                if self._peek() == "}":
                    raise self._err("Trailing comma is not allowed in TOML 1.0 inline tables")
            elif nxt == "}":
                self._advance()
                return table
            else:
                raise self._err("Expected ',' or '}' in inline table")

    def _read_scalar(self) -> Any:
        start = self.pos
        start_line, start_col = self.line, self.col
        # Allow a single space inside ISO datetime `YYYY-MM-DD HH:MM:SS`
        while self.pos < self.length and self.text[self.pos] not in ("\r", "\n", ",", "]", "}", "#"):
            self._advance()
        raw = self.text[start : self.pos].strip()
        if not raw:
            raise self._err("Expected value", start_line, start_col)
        if raw == "true":
            return True
        if raw == "false":
            return False
        if _TOML_INT_RE.match(raw):
            clean = raw.replace("_", "")
            base = 16 if clean.startswith("0x") else 8 if clean.startswith("0o") else 2 if clean.startswith("0b") else 10
            return int(clean, base)
        if _TOML_FLOAT_RE.match(raw):
            return float(raw.replace("_", ""))
        dt_match = _TOML_DATETIME_RE.match(raw)
        if dt_match:
            try:
                if dt_match.group(1):
                    _dt.date(int(dt_match.group(1)), int(dt_match.group(2)), int(dt_match.group(3)))
                if dt_match.group(4):
                    _dt.time(int(dt_match.group(4)), int(dt_match.group(5)), int(dt_match.group(6)))
                if dt_match.group(7):
                    _dt.time(int(dt_match.group(7)), int(dt_match.group(8)), int(dt_match.group(9)))
            except ValueError as exc:
                raise self._err("Invalid datetime literal", start_line, start_col) from exc
            return raw
        raise self._err("Invalid TOML value", start_line, start_col)

    def parse(self) -> dict[str, Any]:
        root: dict[str, Any] = {}
        current = root
        prefix: tuple[str, ...] = ()
        explicit_tables: set[tuple[str, ...]] = set()
        defined_scalars: set[tuple[str, ...]] = set()

        while self.pos < self.length:
            self._skip_ws(allow_newlines=True)
            if self.pos >= self.length:
                break
            line, col = self.line, self.col
            if self._peek(2) == "[[":
                self._advance(2)
                keys = self._read_dotted_key()
                self._skip_ws()
                if self._peek(2) != "]]":
                    raise self._err("Expected ']]' to close array of tables", line, col)
                self._advance(2)
                self._expect_line_end()
                current, prefix = _enter_array_table(root, keys, explicit_tables, defined_scalars, line, col)
            elif self._peek() == "[":
                self._advance()
                keys = self._read_dotted_key()
                self._skip_ws()
                if self._peek() != "]":
                    raise self._err("Expected ']' to close table header", line, col)
                self._advance()
                self._expect_line_end()
                current, prefix = _enter_table(root, keys, explicit_tables, defined_scalars, line, col)
            else:
                keys = self._read_dotted_key()
                self._skip_ws()
                if self._peek() != "=":
                    raise self._err("Expected '=' after key")
                self._advance()
                val = self._read_value()
                self._expect_line_end()
                _assign_dotted(current, keys, val, defined_scalars, prefix, line, col, explicit_tables)
        return root


def _assign_dotted(
    target: dict[str, Any],
    keys: list[str],
    val: Any,
    defined_scalars: set[tuple[str, ...]],
    prefix: tuple[str, ...],
    line: int,
    col: int,
    explicit_tables: set[tuple[str, ...]] | None = None,
) -> None:
    cur = target
    for idx, seg in enumerate(keys[:-1]):
        path = (*prefix, *keys[: idx + 1])
        if path in defined_scalars or (explicit_tables is not None and path in explicit_tables):
            raise _TomlSyntaxError("Cannot redefine key or table", line, col)
        nxt = cur.get(seg)
        if nxt is None:
            nxt = {}
            cur[seg] = nxt
        elif not isinstance(nxt, dict):
            raise _TomlSyntaxError("Cannot overwrite non-table key", line, col)
        cur = nxt
    leaf = keys[-1]
    leaf_path = (*prefix, *keys)
    if leaf in cur or leaf_path in defined_scalars:
        raise _TomlSyntaxError("Duplicate key", line, col)
    cur[leaf] = val
    defined_scalars.add(leaf_path)


def _enter_table(
    root: dict[str, Any],
    keys: list[str],
    explicit_tables: set[tuple[str, ...]],
    defined_scalars: set[tuple[str, ...]],
    line: int,
    col: int,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    cur = root
    built: list[str] = []
    for seg in keys[:-1]:
        built.append(seg)
        tpath = tuple(built)
        if tpath in defined_scalars:
            raise _TomlSyntaxError("Cannot overwrite scalar with table", line, col)
        nxt = cur.get(seg)
        if nxt is None:
            nxt = {}
            cur[seg] = nxt
        elif isinstance(nxt, list):
            if not nxt or not isinstance(nxt[-1], dict):
                raise _TomlSyntaxError("Cannot extend non-table array", line, col)
            nxt = nxt[-1]
            built.append(str(len(cur[seg]) - 1))
        elif not isinstance(nxt, dict):
            raise _TomlSyntaxError("Cannot overwrite non-table key", line, col)
        cur = nxt
    leaf = keys[-1]
    built.append(leaf)
    full = tuple(built)
    if full in explicit_tables or full in defined_scalars:
        raise _TomlSyntaxError("Duplicate table header", line, col)
    existing = cur.get(leaf)
    if existing is None:
        existing = {}
        cur[leaf] = existing
    elif not isinstance(existing, dict):
        raise _TomlSyntaxError("Cannot overwrite non-table with table", line, col)
    explicit_tables.add(full)
    return existing, full


def _enter_array_table(
    root: dict[str, Any],
    keys: list[str],
    explicit_tables: set[tuple[str, ...]],
    defined_scalars: set[tuple[str, ...]],
    line: int,
    col: int,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    cur = root
    built: list[str] = []
    for seg in keys[:-1]:
        built.append(seg)
        tpath = tuple(built)
        if tpath in defined_scalars:
            raise _TomlSyntaxError("Cannot overwrite scalar with table", line, col)
        nxt = cur.get(seg)
        if nxt is None:
            nxt = {}
            cur[seg] = nxt
        elif isinstance(nxt, list):
            if not nxt or not isinstance(nxt[-1], dict):
                raise _TomlSyntaxError("Cannot extend non-table array", line, col)
            nxt = nxt[-1]
            built.append(str(len(cur[seg]) - 1))
        elif not isinstance(nxt, dict):
            raise _TomlSyntaxError("Cannot overwrite non-table key", line, col)
        cur = nxt
    leaf = keys[-1]
    built.append(leaf)
    arr_path = tuple(built)
    if arr_path in explicit_tables or arr_path in defined_scalars:
        raise _TomlSyntaxError("Cannot overwrite table or scalar with array of tables", line, col)
    arr = cur.get(leaf)
    if arr is None:
        arr = []
        cur[leaf] = arr
    elif not isinstance(arr, list):
        raise _TomlSyntaxError("Cannot overwrite non-array with array of tables", line, col)
    entry: dict[str, Any] = {}
    arr.append(entry)
    return entry, (*arr_path, str(len(arr) - 1))


def _parse_toml_fallback(text: str) -> dict[str, Any]:
    return _FallbackTomlScanner(text).parse()


def _parse_toml_document(text: str) -> dict[str, Any]:
    if tomllib is None:
        return _parse_toml_fallback(text)
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        lineno = getattr(exc, "lineno", None)
        colno = getattr(exc, "colno", None)
        if not isinstance(lineno, int) or not isinstance(colno, int):
            match = re.search(r"\(at line (\d+),\s*column (\d+)\)", str(exc))
            if match:
                lineno, colno = int(match.group(1)), int(match.group(2))
            else:
                lines = text.splitlines()
                lineno = max(1, len(lines))
                colno = (len(lines[-1]) + 1) if lines else 1
        raise _TomlSyntaxError(str(exc), lineno, colno) from exc


def _valid_pyproject_manifest(data: dict[str, Any]) -> bool:
    if not isinstance(data, dict):
        return False
    for top_key in ("build-system", "project", "tool", "dependency-groups"):
        if top_key in data and not isinstance(data[top_key], dict):
            return False
    proj = data.get("project")
    if isinstance(proj, dict):
        for str_key in ("name", "version", "description", "requires-python"):
            if str_key in proj and not isinstance(proj[str_key], str):
                return False
        for list_key in ("dependencies", "dynamic"):
            if list_key in proj and (
                not isinstance(proj[list_key], list) or not all(isinstance(x, str) for x in proj[list_key])
            ):
                return False
        for dict_key in ("optional-dependencies", "scripts", "gui-scripts", "entry-points", "urls"):
            if dict_key in proj and not isinstance(proj[dict_key], dict):
                return False
    build_sys = data.get("build-system")
    if isinstance(build_sys, dict):
        if "requires" in build_sys and (
            not isinstance(build_sys["requires"], list) or not all(isinstance(x, str) for x in build_sys["requires"])
        ):
            return False
        if "build-backend" in build_sys and not isinstance(build_sys["build-backend"], str):
            return False
    return True


def _valid_cargo_manifest(data: dict[str, Any]) -> bool:
    if not isinstance(data, dict):
        return False
    table_keys = (
        "package",
        "workspace",
        "dependencies",
        "dev-dependencies",
        "build-dependencies",
        "target",
        "features",
        "profile",
        "patch",
        "replace",
        "badges",
        "lints",
        "lib",
    )
    for key in table_keys:
        if key in data and not isinstance(data[key], dict):
            return False
    for arr_key in ("bin", "example", "test", "bench"):
        if arr_key in data and (
            not isinstance(data[arr_key], list) or not all(isinstance(x, dict) for x in data[arr_key])
        ):
            return False
    for dep_key in ("dependencies", "dev-dependencies", "build-dependencies"):
        dep_sec = data.get(dep_key)
        if isinstance(dep_sec, dict) and not all(isinstance(v, (str, dict)) for v in dep_sec.values()):
            return False
    pkg = data.get("package")
    if isinstance(pkg, dict):
        if "dependencies" in pkg:
            return False
        if "name" in pkg and not isinstance(pkg["name"], str):
            return False
        for inheritable in ("version", "edition", "rust-version", "license", "description"):
            if inheritable in pkg and not isinstance(pkg[inheritable], (str, dict)):
                return False
    return True


def _toml(name: str, text: str) -> dict:
    try:
        data = _parse_toml_document(text)
    except _TomlSyntaxError as exc:
        return {
            **contract.result("FAIL"),
            "issues": [{"kind": "invalid_toml", "line": exc.lineno, "column": exc.colno}],
        }
    basename = Path(name).name
    if basename == "pyproject.toml" and not _valid_pyproject_manifest(data):
        return {**contract.result("FAIL"), "issues": [{"kind": "invalid_python_manifest"}]}
    if basename in {"Cargo.toml", "cargo.toml"} and not _valid_cargo_manifest(data):
        return {**contract.result("FAIL"), "issues": [{"kind": "invalid_cargo_manifest"}]}
    return contract.result("PASS")


def verify_diff(state: dict, baseline: dict | None = None) -> dict:
    files = state["files"]
    before = baseline["files"] if baseline else {}
    reports = []
    for name in sorted(set(before) | set(files)):
        entry = files.get(name)
        if entry == before.get(name):
            continue
        low = name.lower()
        if entry is None:
            report = {**contract.result("SKIPPED"), "reason": "restored_to_head"}
        elif "reason" in entry:
            report = {**contract.result("UNKNOWN"), "reason": entry["reason"]}
        elif entry.get("deleted"):
            report = {**contract.result("SKIPPED"), "reason": "deleted"}
        elif low.endswith(_POLYGLOT_SUFFIXES):
            try:
                text = state["contents"][name].decode("utf-8-sig")
                if low.endswith(".json"):
                    report = _json(state, name, text)
                elif low.endswith((".py", ".pyi")):
                    spans = _ranges(state, name, entry)
                    report = _python(state, name, text, spans)
                    report["line_ranges"] = spans
                elif low.endswith((".js", ".mjs", ".cjs")):
                    report = _javascript(state, name, text)
                elif low.endswith(".toml"):
                    report = _toml(name, text)
                elif low.endswith((".sh", ".bash")):
                    report = _shell(state, name)
                else:
                    report = _typescript(state, name)
                if name in before:
                    report["scope"] = "touched_preexisting_change_vs_head"
                if entry["xy"] != "??" and " " not in entry["xy"]:
                    report["index_diverges"] = True
                    if report["verdict"] == "PASS":
                        report.update(contract.result("PARTIAL"))
            except (UnicodeError, Unavailable, RecursionError, ValueError):
                report = {**contract.result("UNKNOWN"), "reason": "analysis_unavailable"}
        else:
            report = {**contract.result("SKIPPED"), "reason": "unsupported_file_type"}
        reports.append({"path": name, "git_status": entry["xy"] if entry else "  ", **report})
    return {"check": "diff", "status": "worktree_diff", "head": state["head"], "digest": state["digest"],
            "scope": "since_begin" if baseline else "worktree_vs_head", "changed_files": len(reports),
            "excluded": state["excluded"], "files": reports, **contract.aggregate(r["verdict"] for r in reports)}


if __name__ == "__main__":
    raise SystemExit(contract.load_script("truth_check").main(["--diff", *sys.argv[1:]]))
