"""Cross-platform unit tests for cs-truth-guard (v0.10.0) practical engineering tools:
- verify_snippet.py (syntax, imports, 1-hop attributes, zero execution, markdown blocks)
- verify_registry.py (github archived/stale/404, openalex, url SSRF blocks)
- env_snapshot.py (compact snapshot collection & markdown rendering)
- verify_cli_flags.py (git valid/invalid flags, missing binary handling)
"""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import email.message
import importlib.util
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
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
        self.assertEqual(res["issues"], [])
        # Some CPython versions do not expose the deque constructor signature.
        if res["unresolved"]:
            self.assertEqual([r["symbol"] for r in res["unresolved"]], ["collections.deque"])
            self.assertEqual(res["status"], "partially_verified")
            self.assertIsNone(res["valid"])
        else:
            self.assertTrue(res["valid"])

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
        self.assertEqual(good_res["issues"], [])
        self.assertIsNone(good_res["valid"])
        self.assertEqual(good_res["status"], "partially_verified")
        self.assertIn("forwarded_keywords_unresolved", [r["reason"] for r in good_res["unresolved"]])

    def test_required_positional_and_nested_import_calls(self) -> None:
        for code, kind in [
            ("import json; json.dumps()", "invalid_call_signature"),
            ("from math import log; log(1, 2, 3, 4)", "invalid_call_signature"),
            ("import os as o; o.path.join('x', invalid=True)", "invalid_call_keyword_argument"),
            ("import json; json.dumps(1, obj=2)", "invalid_call_signature"),
        ]:
            with self.subTest(code=code):
                result = verify_snippet.verify_python_code(code)
                self.assertIs(result["valid"], False)
                self.assertEqual(result["issues"][0]["kind"], kind)
        self.assertTrue(verify_snippet.verify_python_code("import math; math.log(8, 2)")["valid"])

    def test_builtin_literal_and_container_methods_pass_and_catch_js_hallucinations(self) -> None:
        ok = verify_snippet.verify_python_code(
            "import json\ns = ' hello '.strip()\nitems = []\nitems.append(json.dumps({'s': s}))\n",
            pure_static=True,
        )
        self.assertEqual(ok["verdict"], "PASS")
        self.assertTrue(ok["valid"])
        bad_attr = verify_snippet.verify_python_code("items = []\nitems.push(1)\n", pure_static=True)
        self.assertEqual(bad_attr["verdict"], "FAIL")
        self.assertEqual(bad_attr["issues"][0]["symbol"], "builtins.list.push")
        bad_kw = verify_snippet.verify_python_code("' hello '.strip(chars=' ')\n", pure_static=True)
        self.assertEqual(bad_kw["verdict"], "FAIL")
        self.assertEqual(bad_kw["issues"][0]["kind"], "invalid_call_keyword_argument")

    def test_static_signature_binding_and_os_path(self) -> None:
        with patch.object(verify_snippet, "_resolve_live_object_isolated", side_effect=AssertionError):
            bad = verify_snippet.verify_python_code("import json; json.dumps()", pure_static=True)
            self.assertEqual(bad["issues"][0]["kind"], "invalid_call_signature")
            good = verify_snippet.verify_python_code("import os; os.path.join('a', 'b')", pure_static=True)
            self.assertEqual(good["issues"], [])

    def test_incomplete_coverage_and_error_precedence(self) -> None:
        result = verify_snippet.verify_python_code("import json; json.dumps(1); json.dumps(**options)")
        self.assertIsNone(result["valid"])
        self.assertEqual(result["status"], "partially_verified")
        self.assertEqual(result["coverage"], {"calls_detected": 2, "calls_checked": 1, "calls_unresolved": 1})
        self.assertEqual(result["unresolved"][0]["reason"], "dynamic_argument_unpacking")
        with patch.object(verify_snippet, "_resolve_live_object_isolated", return_value=None):
            result = verify_snippet.verify_python_code("import json; json.dumps(1)")
            self.assertEqual(result["status"], "unknown")
            self.assertIsNone(result["valid"])
            self.assertEqual(result["checked_calls_count"], 0)
        mixed = verify_snippet.verify_python_code("import json; json.dumps(); json.dumps(*args)")
        self.assertIs(mixed["valid"], False)
        self.assertEqual(mixed["coverage"]["calls_unresolved"], 1)

    def test_cli_markdown_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.md"
            for calls, expected, rc in [([], None, 2), (["1"], True, 0), (["1", "**opts"], None, 2), (["", "**opts"], False, 1)]:
                path.write_text("".join(f"```python\nimport json; json.dumps({args})\n```\n" for args in calls), encoding="utf8")
                with redirect_stdout(io.StringIO()) as buf:
                    self.assertEqual(verify_snippet.main(["--markdown", str(path)]), rc)
                self.assertIs(json.loads(buf.getvalue())["all_valid"], expected)

    def test_lazy_env_discovery_skips_disk_scan_when_imports_exist_in_active_python(self) -> None:
        with patch.object(
            verify_snippet.py_inspect,
            "discover_python_envs",
            side_effect=AssertionError("discover_python_envs must NOT run when imports exist in active Python"),
        ):
            res = verify_snippet.verify_python_code("import json, pathlib\nx = json.dumps({'ok': True})\n")
        self.assertTrue(res["valid"])

        with patch.object(verify_snippet.py_inspect, "discover_python_envs", return_value=[]) as mock_disc:
            miss = verify_snippet.verify_python_code("import ghost_mod_one_999\nimport ghost_mod_two_999\n")
        self.assertFalse(miss["valid"])
        self.assertEqual(mock_disc.call_count, 1)


class VerifyProjectWorkspaceTests(unittest.TestCase):
    def test_map_reuses_index_for_manifest_and_suggestions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.py").write_text("pass", encoding="utf8")
            for extra in [[], ["--check-paths", "man.py"]]:
                with patch.object(verify_project, "_collect_workspace_files", wraps=verify_project._collect_workspace_files) as scan:
                    with redirect_stdout(io.StringIO()) as buf:
                        verify_project.main(["--root", tmp, "--repo-map", *extra])
                    scan.assert_called_once()
                    result = json.loads(buf.getvalue())
                    self.assertEqual(result["repo_map"]["shown_files"], 1)
                    self.assertIn("python", result.get("manifest", result)["ecosystems"])

    def test_repeated_maps_refresh_by_content_and_recheck_membership(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sample.py"
            source.write_text("def before(): pass", encoding="utf-8")
            original = source.stat()
            cache = {}
            with patch.object(verify_project, "_summarize_bytes", wraps=verify_project._summarize_bytes) as parse:
                initial = verify_project.read_project(root, repo_map=True, cache=cache)
                again = verify_project.read_project(root, repo_map=True, cache=cache)
                self.assertEqual(initial, again)
                self.assertEqual(parse.call_count, 1)
                source.write_text("def edited(): pass", encoding="utf-8")
                os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
                edited = verify_project.read_project(root, repo_map=True, read_files=["sample.py"], cache=cache)
                self.assertEqual(parse.call_count, 2)
                self.assertEqual(edited["repo_map"]["files"][0]["symbols"], ["edited"])
                self.assertIn("def edited()", edited["batch_read"]["files"][0]["content"])
                source.rename(root / "renamed.py")
                (root / "new.py").write_text("pass", encoding="utf-8")
                changed = verify_project.read_project(root, repo_map=True, cache=cache)
                self.assertEqual(set(cache), {"new.py", "renamed.py"})
                self.assertEqual(changed["repo_map"]["total_files"], 2)

    def test_read_files_alone_never_enumerates_the_project(self) -> None:
        with patch.object(verify_project, "_collect_workspace_files", side_effect=AssertionError), patch.object(
            verify_project, "inspect_project_manifest", side_effect=AssertionError
        ):
            result = verify_project.read_project(REPO_ROOT, read_files=["package.json", "hooks.json"])
            self.assertEqual(result["batch_read"]["files_returned"], 2)

    def test_batch_limit_defers_ninth_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = [f"{i}.py" for i in range(9)]
            for name in paths:
                (Path(tmp) / name).write_text("pass", encoding="utf8")
            batch = verify_project.batch_read_workspace_files(Path(tmp), paths)
            self.assertEqual(batch["files_returned"], 8)
            self.assertEqual(batch["deferred_next_batch"], ["8.py"])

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

            # Panoramic repo_map extracts line counts & top-level symbols while hiding .env and .local.json
            (root / ".eval_models.local.json").write_text('{"api_key": "DO_NOT_LEAK"}\n', encoding="utf-8")
            (root / "api" / "server.py").write_text(
                '"""Core FastAPI server entrypoint."""\nclass AuthRouter:\n    pass\ndef start_server():\n    return True\n',
                encoding="utf-8",
            )
            rmap = verify_project.build_repo_map(root)
            mapped_paths = {f["path"] for f in rmap["files"]}
            self.assertIn("api/server.py", mapped_paths)
            self.assertIn("src/auth/jwt_helper.ts", mapped_paths)
            self.assertNotIn(".env", mapped_paths)
            self.assertNotIn(".eval_models.local.json", mapped_paths)
            server_entry = next(f for f in rmap["files"] if f["path"] == "api/server.py")
            self.assertEqual(server_entry["summary"], "Core FastAPI server entrypoint.")
            self.assertIn("class AuthRouter", server_entry["symbols"])
            self.assertIn("start_server", server_entry["symbols"])

            # Batch multi-file reader reads full files with line numbers while blocking .env, .local.json & path traversal
            bread = verify_project.batch_read_workspace_files(
                root,
                ["api/server.py", "src/auth/jwt_helper.ts", ".env", ".eval_models.local.json", "../outside.txt"],
            )
            by_path = {it["path"]: it for it in bread["files"]}
            self.assertEqual(by_path["api/server.py"]["status"], "ok")
            self.assertIn("2: class AuthRouter:", by_path["api/server.py"]["content"])
            self.assertEqual(by_path[".env"]["status"], "blocked_sensitive_or_ignored")
            self.assertEqual(by_path[".eval_models.local.json"]["status"], "blocked_sensitive_or_ignored")
            self.assertEqual(by_path["../outside.txt"]["status"], "blocked_outside_workspace")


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

    def test_ssl_verification_error_falls_back_to_os_curl_without_disabling_tls(self) -> None:
        ssl_err = urllib.error.URLError(ssl.SSLCertVerificationError(1, "CERTIFICATE_VERIFY_FAILED"))
        fake_curl_out = b'{"info":{"name":"pydantic","version":"2.11.0"},"releases":{}}\n__CS_TRUTH_GUARD_CURL_META__:200\t'
        completed = subprocess.CompletedProcess(args=["curl"], returncode=0, stdout=fake_curl_out, stderr=b"")
        with (
            patch.object(verify_registry.urllib.request, "urlopen", side_effect=ssl_err),
            patch.object(verify_registry, "_build_certifi_ssl_context", return_value=None),
            patch.object(verify_registry, "_assert_public_http_url", return_value=None),
            patch.object(verify_registry.shutil, "which", return_value="/usr/bin/curl"),
            patch.object(verify_registry.subprocess, "run", return_value=completed) as mock_run,
        ):
            raw = verify_registry._http_get("https://pypi.org/pypi/pydantic/json")
        self.assertEqual(json.loads(raw)["info"]["name"], "pydantic")
        called_args = mock_run.call_args[0][0]
        self.assertNotIn("-k", called_args)
        self.assertNotIn("--insecure", called_args)

    def test_github_403_rate_limit_falls_back_to_gh_api(self) -> None:
        http_403 = urllib.error.HTTPError(
            url="https://api.github.com/repos/Yokiil/cs-truth-guard",
            code=403,
            msg="rate limit exceeded",
            hdrs=email.message.Message(),
            fp=None,
        )
        gh_payload = {
            "full_name": "Yokiil/cs-truth-guard",
            "html_url": "https://github.com/Yokiil/cs-truth-guard",
            "archived": False,
            "disabled": False,
            "stargazers_count": 12,
            "default_branch": "main",
            "pushed_at": "2026-12-12T00:00:00Z",
            "license": {"spdx_id": "MIT"},
        }
        with (
            patch.object(verify_registry, "_http_get", side_effect=http_403),
            patch.object(verify_registry, "_gh_api_fetch_repo", return_value=gh_payload) as mock_gh,
        ):
            res = verify_registry.verify_github("Yokiil/cs-truth-guard")
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["repository"]["full_name"], "Yokiil/cs-truth-guard")
        self.assertEqual(mock_gh.call_count, 1)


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
