"""Cross-platform unit tests for cs-truth-guard (v0.6.1) practical engineering tools:
- verify_snippet.py (syntax, imports, 1-hop attributes, zero execution, markdown blocks)
- verify_registry.py (github archived/stale/404, openalex, url SSRF blocks)
- env_snapshot.py (compact snapshot collection & markdown rendering)
- verify_cli_flags.py (git valid/invalid flags, missing binary handling)
"""

from __future__ import annotations

import email.message
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "cs-deep-verify" / "scripts"


def _load_script(name: str):
    path = SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


verify_snippet = _load_script("verify_snippet")
verify_project = _load_script("verify_project")
verify_registry = _load_script("verify_registry")
env_snapshot = _load_script("env_snapshot")
verify_cli_flags = _load_script("verify_cli_flags")


def _http_404() -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://example.test",
        code=404,
        msg="Not Found",
        hdrs=email.message.Message(),
        fp=None,
    )


class VerifySnippetTests(unittest.TestCase):
    def test_valid_stdlib_snippet_never_executes_body(self) -> None:
        code = (
            "import json\n"
            "from collections import deque\n"
            "raise RuntimeError('SNIPPET_BODY_MUST_NEVER_RUN')\n"
            "d = deque([1, 2])\n"
            "s = json.dumps(list(d))\n"
        )
        res = verify_snippet.verify_python_code(code)
        self.assertTrue(res["valid"])
        self.assertEqual(res["issues"], [])

    def test_catches_syntax_error_with_line(self) -> None:
        res = verify_snippet.verify_python_code("def broken_fn(x:\n    return x\n")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "syntax_error")
        self.assertIsNotNone(res["syntax_error"]["line"])

    def test_catches_bad_import_symbol_and_1hop_attribute_with_suggestions(self) -> None:
        code = (
            "from json import dumps, dump_string_hallucinated\n"
            "import json as j\n"
            "j.loads_string_fake('{}')\n"
        )
        res = verify_snippet.verify_python_code(code)
        self.assertFalse(res["valid"])
        kinds = [it["kind"] for it in res["issues"]]
        self.assertIn("import_symbol_not_found", kinds)
        self.assertIn("attribute_not_found_on_imported_symbol", kinds)
        first_suggestions = res["issues"][0]["closest_real_attributes"]
        self.assertIn("dumps", first_suggestions)

    def test_markdown_fenced_blocks_extraction(self) -> None:
        md = "Here is code:\n```python\nfrom json import fake_json_fn\n```\n"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "draft.md"
            p.write_text(md, encoding="utf-8")
            rc = verify_snippet.main(["--markdown", str(p)])
            self.assertEqual(rc, 1)

    def test_pure_static_mode_never_invokes_dynamic_reflection(self) -> None:
        code = "from json import dumps, nonexistent_json_helper\n"
        with patch.object(verify_snippet.py_inspect, "resolve_dotted", side_effect=AssertionError("Dynamic import must not run in --pure-static")):
            res = verify_snippet.verify_python_code(code, pure_static=True)
        self.assertTrue(res["pure_static"])
        self.assertFalse(res["valid"])
        self.assertEqual(res["issues"][0]["missing_attribute"], "nonexistent_json_helper")

    def test_catches_hallucinated_call_kwargs_and_allows_valid_calls(self) -> None:
        bad_code = (
            "import json, subprocess\n"
            "from functools import lru_cache\n"
            "from pathlib import Path\n"
            "@lru_cache(maxsize=64, ttl=30)\n"
            "def cached(x): return x\n"
            "subprocess.run(['git', 'status'], capture=True)\n"
            "Path('out.txt').write_text('hello', append=True)\n"
            "json.dumps({'a': 1}, trailing_comma=False)\n"
        )
        bad_res = verify_snippet.verify_python_code(bad_code)
        self.assertFalse(bad_res["valid"])
        bad_kws = {it.get("unexpected_keyword") for it in bad_res["issues"] if it["kind"] == "invalid_call_keyword_argument"}
        self.assertEqual(bad_kws, {"ttl", "capture", "append", "trailing_comma"})
        sub_issue = next(it for it in bad_res["issues"] if it.get("unexpected_keyword") == "capture")
        self.assertIn("capture_output", sub_issue["closest_valid_parameters"])

        good_code = (
            "import json, subprocess\n"
            "from functools import lru_cache\n"
            "from pathlib import Path\n"
            "class CustomEnc(json.JSONEncoder):\n"
            "    def __init__(self, *, extra_flag=True, **kw): super().__init__(**kw)\n"
            "@lru_cache(maxsize=64, typed=True)\n"
            "def cached(x): return x\n"
            "subprocess.run(['git', 'status'], capture_output=True, text=True)\n"
            "p = Path('out.txt')\n"
            "p.write_text('hello', encoding='utf-8')\n"
            "json.dumps({'a': 1}, cls=CustomEnc, extra_flag=False)\n"
        )
        good_res = verify_snippet.verify_python_code(good_code)
        self.assertTrue(good_res["valid"], msg=str(good_res["issues"]))


class VerifyProjectWorkspaceTests(unittest.TestCase):
    def test_polyglot_manifests_scripts_paths_deps_and_secret_env_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "auth").mkdir(parents=True)
            (root / "src" / "auth" / "jwt_helper.ts").write_text("export const x = 1;\n", encoding="utf-8")
            (root / "api").mkdir()
            (root / "api" / "server.py").write_text("app = None\n", encoding="utf-8")
            (root / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "name": "demo-app",
                        "scripts": {"dev": "vite", "build:web": "vite build"},
                        "dependencies": {"zod": "^3.23.0"},
                    }
                ),
                encoding="utf-8",
            )
            (root / "pyproject.toml").write_text(
                '[project]\nname = "demo-py"\ndependencies = ["fastapi>=0.115.0", "PyYAML>=6.0"]\n',
                encoding="utf-8",
            )
            (root / ".env.example").write_text("DATABASE_URL=postgres://...\nJWT_PUBLIC_KEY=...\n", encoding="utf-8")
            (root / ".env").write_text("TOP_SECRET_PRIVATE_KEY=NEVER_EXPOSE\n", encoding="utf-8")

            report = verify_project.verify_project_claims(
                root,
                check_paths=["src/auth/jwt_helper.ts", "src/utils/jwt_helper.ts"],
                check_scripts=["dev", "build:prod"],
                check_deps=["zod", "yaml", "axios"],
                draft_text=(
                    "请请求接口 `api/v1/users` 或 `api/v2.0`，"
                    "运行 `pnpm run build:prod` 并修改 `src/auth/missing_login.ts` 与 `api/missing_router.py`，"
                    "或新建文件 `src/auth/new_guard.ts`。"
                ),
            )
            self.assertFalse(report["valid"])
            self.assertEqual(report["manifest"]["node"]["package_manager"], "pnpm")
            self.assertEqual(report["manifest"]["env_template_keys"], ["DATABASE_URL", "JWT_PUBLIC_KEY"])
            self.assertNotIn("TOP_SECRET_PRIVATE_KEY", json.dumps(report))

            dep_map = {d["dependency"]: d["declared"] for d in report["checked_dependencies"]}
            self.assertTrue(dep_map["zod"])
            self.assertTrue(dep_map["yaml"])  # alias -> pyyaml
            self.assertFalse(dep_map["axios"])

            missing_paths = [i for i in report["issues"] if i["kind"] == "project_path_not_found"]
            missing_path_names = {i["path"] for i in missing_paths}
            self.assertIn("src/utils/jwt_helper.ts", missing_path_names)
            self.assertIn("src/auth/missing_login.ts", missing_path_names)
            self.assertIn("api/missing_router.py", missing_path_names)
            self.assertNotIn("api/v1/users", missing_path_names)  # REST route without file extension ignored
            self.assertNotIn("api/v2.0", missing_path_names)      # Numeric version segment ignored
            self.assertNotIn("src/auth/new_guard.ts", missing_path_names)  # exempted by "新建文件"


class VerifyRegistryPracticalExtensionsTests(unittest.TestCase):
    @patch.object(
        verify_registry,
        "_http_get",
        return_value=json.dumps(
            {
                "full_name": "old-org/abandoned-lib",
                "html_url": "https://github.com/old-org/abandoned-lib",
                "description": "Legacy tool",
                "archived": True,
                "disabled": False,
                "stargazers_count": 420,
                "default_branch": "master",
                "pushed_at": "2020-05-01T00:00:00Z",
                "license": {"spdx_id": "MIT"},
            }
        ).encode("utf-8"),
    )
    def test_github_detects_archived_repository(self, _mock_get) -> None:
        res = verify_registry.verify_github("https://github.com/old-org/abandoned-lib")
        self.assertEqual(res["status"], "found")
        self.assertTrue(res["repository"]["archived"])
        self.assertTrue(any("ARCHIVED" in w for w in res["maintenance_warnings"]))

    @patch.object(verify_registry, "_http_get", side_effect=_http_404())
    def test_github_detects_404_ghost_repo(self, _mock_get) -> None:
        res = verify_registry.verify_github("ghost-owner/nonexistent-repo-999")
        self.assertEqual(res["status"], "not_found")

    @patch.object(
        verify_registry,
        "_http_get",
        return_value=json.dumps(
            {
                "results": [
                    {
                        "title": "We Have a Package for You!",
                        "publication_year": 2025,
                        "doi": "https://doi.org/10.5555/usenix.2025",
                        "cited_by_count": 42,
                        "primary_location": {"source": {"display_name": "USENIX Security Symposium"}},
                        "authorships": [{"author": {"display_name": "Joseph Spracklen"}}],
                        "open_access": {"oa_url": "https://arxiv.org/pdf/2406.10279"},
                    }
                ]
            }
        ).encode("utf-8"),
    )
    def test_openalex_parses_conference_metadata(self, _mock_get) -> None:
        res = verify_registry.verify_openalex("We Have a Package for You")
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["matches"][0]["venue"], "USENIX Security Symposium")
        self.assertIn("Joseph Spracklen", res["matches"][0]["authors"])

    def test_url_ssrf_guard_blocks_loopback_private_metadata_and_file_schemes(self) -> None:
        blocked_targets = [
            "http://localhost:8080/admin",
            "http://127.0.0.1:5000/",
            "http://169.254.169.254/latest/meta-data/",
            "http://198.18.0.59/internal",
            "file:///etc/passwd",
        ]
        for url in blocked_targets:
            res = verify_registry.verify_url(url)
            self.assertEqual(res["status"], "blocked_or_invalid", msg=f"Failed to block {url}")


class EnvSnapshotAndCliFlagsTests(unittest.TestCase):
    def test_env_snapshot_renders_compact_markdown(self) -> None:
        snap = env_snapshot.collect_snapshot()
        md = env_snapshot.render_compact_markdown(snap)
        self.assertIn("Local Environment Snapshot", md)
        self.assertIn(snap["default_python"]["version"], md)
        self.assertLess(len(md.encode("utf-8")), 4096)

    @unittest.skipUnless(shutil.which("git") is not None, "git binary required")
    def test_verify_cli_flags_accepts_real_git_flags_and_catches_fake_flag(self) -> None:
        ok_res = verify_cli_flags.verify_command_flags("git status -sb")
        self.assertTrue(ok_res["valid"])
        self.assertIn("-sb", ok_res["verified_flags"])

        bad_res = verify_cli_flags.verify_command_flags("git log --only-merged-prs --format=short")
        self.assertFalse(bad_res["valid"])
        self.assertIn("--format", bad_res["verified_flags"])
        unknown_names = [u["flag"] for u in bad_res["unknown_flags"]]
        self.assertIn("--only-merged-prs", unknown_names)

    def test_verify_cli_flags_handles_missing_binary(self) -> None:
        res = verify_cli_flags.verify_command_flags("nonexistent_cli_tool_998877 --foo")
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "binary_not_installed")


if __name__ == "__main__":
    unittest.main()
