"""Integration and protocol compliance tests for mcp/server.py over real subprocess stdio pipes."""

from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SERVER_SCRIPT = ROOT / "mcp" / "server.py"
PLUGIN_JSON = ROOT / "plugin.json"


def _load_server_module():
    spec = importlib.util.spec_from_file_location("_test_cstg_mcp_server", SERVER_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mcp_mod = _load_server_module()


class _McpSubprocessClient:
    """Binary stdio JSON-RPC test client supporting both line and Content-Length framing."""

    def __init__(self, *args: str, cwd: Path | None = None) -> None:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        self.proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(SERVER_SCRIPT), *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd or ROOT),
            env=env,
        )
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        assert self.proc.stderr is not None
        self._frames: queue.Queue[tuple[dict[str, Any] | list[Any], str] | BaseException | None] = queue.Queue()
        self._stderr_chunks: list[bytes] = []
        self._reader_thread = threading.Thread(target=self._read_stdout_loop, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr_loop, daemon=True)
        self._reader_thread.start()
        self._stderr_thread.start()

    def _read_stdout_loop(self) -> None:
        assert self.proc.stdout is not None
        try:
            while True:
                item = mcp_mod.read_message(self.proc.stdout)
                if item is None:
                    self._frames.put(None)
                    return
                raw_bytes, framing = item
                parsed = json.loads(raw_bytes.decode("utf-8"))
                self._frames.put((parsed, framing))
        except BaseException as exc:  # pragma: no cover - surfaced on next recv()
            self._frames.put(exc)

    def _read_stderr_loop(self) -> None:
        assert self.proc.stderr is not None
        try:
            while True:
                chunk = self.proc.stderr.read(4096)
                if not chunk:
                    return
                self._stderr_chunks.append(chunk)
        except OSError:
            return

    def send_raw(self, data: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def send(self, payload: dict[str, Any] | list[Any], *, framing: str = "line") -> None:
        assert self.proc.stdin is not None
        mcp_mod.write_message(self.proc.stdin, payload, framing)

    def recv(self, timeout: float = 15.0) -> tuple[dict[str, Any] | list[Any], str]:
        item = self._frames.get(timeout=timeout)
        if item is None:
            raise AssertionError(f"Unexpected EOF from MCP server stdout. stderr={self.stderr_text()!r}")
        if isinstance(item, BaseException):
            raise item
        return item

    def close_and_wait(self, timeout: float = 10.0) -> int:
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        rc = self.proc.wait(timeout=timeout)
        self._reader_thread.join(timeout=2.0)
        self._stderr_thread.join(timeout=2.0)
        return rc

    def kill(self) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5.0)

    def stderr_text(self) -> str:
        return b"".join(self._stderr_chunks).decode("utf-8", errors="replace")


class McpServerSubprocessTests(unittest.TestCase):
    def _make_temp_dir(self, prefix: str) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()

    def _spawn(self, *args: str, cwd: Path | None = None) -> _McpSubprocessClient:
        client = _McpSubprocessClient(*args, cwd=cwd)
        self.addCleanup(client.kill)
        return client

    def test_newline_and_content_length_framing_handshake_ping_and_clean_eof(self) -> None:
        plugin_meta = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
        client = self._spawn("--root", str(ROOT))

        # 1. Initialize via newline-delimited JSON-RPC 2.0
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0.0"},
                },
            },
            framing="line",
        )
        resp, framing = client.recv()
        self.assertEqual(framing, "line")
        self.assertEqual(resp["id"], 1)
        self.assertEqual(
            resp["result"],
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "cs-truth-guard",
                    "version": plugin_meta["version"],
                },
            },
        )

        # 2. Notifications (without 'id') MUST NOT produce any response frame
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"}, framing="line")
        client.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}},
            framing="content-length",
        )

        # 3. Switch to Content-Length framing (including Content-Type header + multi-byte UTF-8)
        ping_body = json.dumps(
            {"jsonrpc": "2.0", "id": "ping-中文-🚀", "method": "ping", "params": {}},
            ensure_ascii=False,
        ).encode("utf-8")
        raw_cl_frame = (
            f"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
            f"Content-Length: {len(ping_body)}\r\n\r\n"
        ).encode("ascii") + ping_body
        client.send_raw(raw_cl_frame)

        ping_resp, ping_framing = client.recv()
        self.assertEqual(ping_framing, "content-length")
        self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": "ping-中文-🚀", "result": {}})

        # 4. Version negotiation: compatible 2025-03-26 echoed; unknown version falls back to 2024-11-05
        client.send(
            {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            framing="content-length",
        )
        v25_resp, v25_framing = client.recv()
        self.assertEqual(v25_framing, "content-length")
        self.assertEqual(v25_resp["result"]["protocolVersion"], "2025-03-26")

        client.send(
            {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
            framing="line",
        )
        fallback_resp, fallback_framing = client.recv()
        self.assertEqual(fallback_framing, "line")
        self.assertEqual(fallback_resp["result"]["protocolVersion"], "2024-11-05")

        # 5. Clean exit 0 on stdin EOF
        self.assertEqual(client.close_and_wait(), 0)

    def test_tools_list_schema_and_default_disable_of_truth_record(self) -> None:
        client = self._spawn("--root", str(ROOT))
        client.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, framing="line")
        resp, _ = client.recv()
        tools = resp["result"]["tools"]
        names = [t["name"] for t in tools]
        expected_default = [
            "truth_check",
            "truth_verify_diff",
            "truth_verify_project",
            "truth_verify_snippet",
            "truth_verify_cli_flags",
            "truth_verify_registry",
            "truth_env_snapshot",
        ]
        self.assertEqual(names, expected_default)
        self.assertNotIn("truth_record", names)

        for tool in tools:
            self.assertTrue(tool["description"])
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertIs(schema["additionalProperties"], False)

        # Calling truth_record without --enable-record must be rejected with -32602
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "truth_record", "arguments": {"runner": "begin"}},
            },
            framing="line",
        )
        err_resp, _ = client.recv()
        self.assertEqual(err_resp["error"]["code"], -32602)
        self.assertIn("truth_record", err_resp["error"]["message"])
        self.assertEqual(client.close_and_wait(), 0)

    @unittest.skipUnless(shutil.which("git"), "Git is required for diff and truth_record tests")
    def test_enable_record_flag_and_diff_verification_workflow(self) -> None:
        ws = self._make_temp_dir("cstg_mcp_git_")
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        (ws / "package.json").write_text(
            json.dumps({"name": "demo", "version": "1.0.0", "scripts": {"build": "echo ok"}}),
            encoding="utf-8",
        )
        (ws / "test_sample.py").write_text("def test_math():\n    assert 2 + 2 == 4\n", encoding="utf-8")

        client = self._spawn("--root", str(ws), "--enable-record", cwd=ws)

        # 1. tools/list now includes truth_record (8 tools)
        client.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, framing="content-length")
        list_resp, framing = client.recv()
        self.assertEqual(framing, "content-length")
        names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertIn("truth_record", names)
        self.assertEqual(len(names), 8)

        # 2. Record baseline via truth_record(runner="begin")
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "truth_record", "arguments": {"runner": "begin"}},
            },
            framing="content-length",
        )
        begin_resp, _ = client.recv()
        self.assertFalse(begin_resp["result"]["isError"])
        begin_data = json.loads(begin_resp["result"]["content"][0]["text"])
        self.assertEqual(begin_data["status"], "baseline_created")
        since_token = begin_data["since"]

        # 3. Introduce a broken JSON file and check via truth_verify_diff
        (ws / "broken.json").write_text("{bad json", encoding="utf-8")
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "truth_verify_diff", "arguments": {"since": since_token}},
            },
            framing="line",
        )
        diff_bad_resp, _ = client.recv()
        self.assertFalse(diff_bad_resp["result"]["isError"])
        diff_bad = json.loads(diff_bad_resp["result"]["content"][0]["text"])
        self.assertEqual(diff_bad["verdict"], "FAIL")
        self.assertEqual(diff_bad["checks"][0]["files"][0]["path"], "broken.json")

        # 4. Fix file, run truth_record(runner="pytest"), and verify delivery claim via truth_check
        (ws / "broken.json").write_text('{"ok": true}\n', encoding="utf-8")
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "truth_record", "arguments": {"runner": "pytest", "args": ["-q"]}},
            },
            framing="line",
        )
        rec_resp, _ = client.recv(timeout=30.0)
        self.assertFalse(rec_resp["result"]["isError"])
        rec_data = json.loads(rec_resp["result"]["content"][0]["text"])
        self.assertEqual(rec_data["exit_code"], 0)
        self.assertEqual(rec_data["counts"], {"passed": 1})

        client.send(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "truth_check",
                    "arguments": {"since": since_token, "draft": "All 1 tests passed."},
                },
            },
            framing="line",
        )
        check_resp, _ = client.recv()
        self.assertFalse(check_resp["result"]["isError"])
        check_data = json.loads(check_resp["result"]["content"][0]["text"])
        self.assertEqual(check_data["verdict"], "PASS")
        self.assertEqual(client.close_and_wait(), 0)

    def test_tools_call_project_snippet_cli_registry_ssrf_and_env_snapshot(self) -> None:
        ws = self._make_temp_dir("cstg_mcp_proj_")
        (ws / "package.json").write_text(
            json.dumps(
                {
                    "name": "proj-fixture",
                    "version": "0.1.0",
                    "scripts": {"test:unit": "node --test"},
                    "dependencies": {"zod": "^3.23.0"},
                }
            ),
            encoding="utf-8",
        )
        (ws / "app.py").write_text('"""Demo module."""\n\ndef greet(name: str) -> str:\n    return f"hi {name}"\n', encoding="utf-8")
        (ws / ".env").write_text("SECRET_API_KEY=DO_NOT_LEAK_THIS_VALUE_999\n", encoding="utf-8")

        client = self._spawn("--root", str(ws))

        # 1. truth_verify_project: repo_map + read_files + .env block + outside path block
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "truth_verify_project",
                    "arguments": {
                        "repo_map": True,
                        "read_files": ["app.py", ".env", "../outside.txt"],
                    },
                },
            },
            framing="content-length",
        )
        proj_resp, framing = client.recv()
        self.assertEqual(framing, "content-length")
        self.assertFalse(proj_resp["result"]["isError"])
        proj_raw_text = proj_resp["result"]["content"][0]["text"]
        self.assertNotIn("DO_NOT_LEAK_THIS_VALUE_999", proj_raw_text)
        proj_data = json.loads(proj_raw_text)
        self.assertIn("repo_map", proj_data)
        map_paths = [f["path"] for f in proj_data["repo_map"]["files"]]
        self.assertIn("app.py", map_paths)
        self.assertNotIn(".env", map_paths)

        read_by_path = {f["path"]: f for f in proj_data["batch_read"]["files"]}
        self.assertEqual(read_by_path["app.py"]["status"], "ok")
        self.assertIn("def greet", read_by_path["app.py"]["content"])
        self.assertEqual(read_by_path[".env"]["status"], "blocked_sensitive_or_ignored")
        self.assertEqual(read_by_path["../outside.txt"]["status"], "blocked_outside_workspace")

        # 1b. truth_verify_project claims mode (check_paths, check_scripts, check_deps)
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "truth_verify_project",
                    "arguments": {
                        "check_paths": ["app.py", "missing.py"],
                        "check_scripts": ["test:unit"],
                        "check_deps": ["zod"],
                    },
                },
            },
            framing="line",
        )
        claims_resp, _ = client.recv()
        claims_data = json.loads(claims_resp["result"]["content"][0]["text"])
        self.assertEqual(claims_data["verdict"], "FAIL")
        self.assertEqual(claims_data["issues"][0]["kind"], "project_path_not_found")

        # 2. truth_verify_snippet: zero candidate execution + bad keyword detection
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "truth_verify_snippet",
                    "arguments": {
                        "code": "import json\nraise RuntimeError('never executed')\njson.dumps({'a': 1}, trailing_comma=True)\n",
                        "pure_static": True,
                    },
                },
            },
            framing="line",
        )
        snip_resp, _ = client.recv()
        self.assertFalse(snip_resp["result"]["isError"])
        snip_data = json.loads(snip_resp["result"]["content"][0]["text"])
        self.assertEqual(snip_data["verdict"], "FAIL")
        self.assertEqual(snip_data["issues"][0]["unexpected_keyword"], "trailing_comma")

        # 3. truth_check: combined code + check_paths check
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "truth_check",
                    "arguments": {
                        "code": "import json\njson.dumps({'ok': True}, sort_keys=True)\n",
                        "check_paths": ["app.py"],
                    },
                },
            },
            framing="line",
        )
        tc_resp, _ = client.recv()
        self.assertFalse(tc_resp["result"]["isError"])
        tc_data = json.loads(tc_resp["result"]["content"][0]["text"])
        self.assertEqual(tc_data["verdict"], "PASS")

        # 4. truth_verify_cli_flags
        if shutil.which("git"):
            client.send(
                {
                    "jsonrpc": "2.0",
                    "id": 14,
                    "method": "tools/call",
                    "params": {
                        "name": "truth_verify_cli_flags",
                        "arguments": {"command": "git status --nonexistent-hallucinated-flag"},
                    },
                },
                framing="line",
            )
            cli_resp, _ = client.recv()
            self.assertFalse(cli_resp["result"]["isError"])
            cli_data = json.loads(cli_resp["result"]["content"][0]["text"])
            self.assertEqual(cli_data["verdict"], "FAIL")
            self.assertEqual(cli_data["status"], "unknown_flags_detected")

        # 5. truth_verify_registry: deterministic SSRF protection (loopback, localhost, non-http scheme)
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "truth_verify_registry",
                    "arguments": {
                        "registry": "url",
                        "queries": [
                            "http://127.0.0.1:8080/internal",
                            "http://localhost:9000/admin",
                            "file:///etc/passwd",
                        ],
                    },
                },
            },
            framing="line",
        )
        reg_resp, _ = client.recv()
        self.assertFalse(reg_resp["result"]["isError"])
        reg_data = json.loads(reg_resp["result"]["content"][0]["text"])
        self.assertEqual(reg_data["verdict"], "UNKNOWN")
        self.assertEqual(len(reg_data["results"]), 3)
        for item in reg_data["results"]:
            self.assertEqual(item["status"], "blocked_or_invalid")

        # 6. truth_env_snapshot
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 16,
                "method": "tools/call",
                "params": {"name": "truth_env_snapshot", "arguments": {}},
            },
            framing="line",
        )
        env_resp, _ = client.recv(timeout=20.0)
        self.assertFalse(env_resp["result"]["isError"])
        env_data = json.loads(env_resp["result"]["content"][0]["text"])
        self.assertIn("default_python", env_data)
        self.assertIn("cli_tools", env_data)
        self.assertFalse((ws / ".local_env_snapshot.md").exists())

        self.assertEqual(client.close_and_wait(), 0)

    def test_jsonrpc_error_codes_and_tool_execution_is_error(self) -> None:
        client = self._spawn("--root", str(ROOT))

        # 1. -32700 Parse error (malformed JSON in line mode)
        client.send_raw(b"{broken json: true\n")
        r1, f1 = client.recv()
        self.assertEqual(f1, "line")
        self.assertEqual(r1["error"]["code"], -32700)
        self.assertIsNone(r1["id"])

        # 1b. -32700 Parse error (invalid Content-Length header)
        client.send_raw(b"Content-Length: not_an_int\r\n\r\n")
        r1b, f1b = client.recv()
        self.assertEqual(f1b, "content-length")
        self.assertEqual(r1b["error"]["code"], -32700)

        # 2. -32600 Invalid Request (bad jsonrpc version, non-object, boolean id, empty batch)
        for bad_req in (
            {"jsonrpc": "1.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": True, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2},
            [],
        ):
            client.send(bad_req, framing="line")
            resp, _ = client.recv()
            self.assertEqual(resp["error"]["code"], -32600)

        # 3. -32601 Method not found
        client.send({"jsonrpc": "2.0", "id": 30, "method": "prompts/get_nonexistent"}, framing="line")
        r3, _ = client.recv()
        self.assertEqual(r3["id"], 30)
        self.assertEqual(r3["error"]["code"], -32601)

        # 4. -32602 Invalid params & Unknown tool
        invalid_calls = [
            {"name": "unknown_tool_xyz", "arguments": {}},
            {"name": "truth_verify_cli_flags", "arguments": {}},
            {"name": "truth_verify_cli_flags", "arguments": {"command": "   "}},
            {"name": "truth_verify_registry", "arguments": {"registry": "pypi", "queries": []}},
            {"name": "truth_verify_registry", "arguments": {"registry": "pypi", "queries": ["pkg"] * 11}},
            {"name": "truth_verify_registry", "arguments": {"registry": "invalid_reg", "queries": ["pkg"]}},
            {"name": "truth_check", "arguments": {"pure_static": "not_a_bool"}},
            {"name": "truth_check", "arguments": {"unexpected_field": 1}},
            {"name": "truth_check", "arguments": "not_a_dict"},
        ]
        for idx, params in enumerate(invalid_calls, start=40):
            client.send({"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": params}, framing="line")
            resp, _ = client.recv()
            self.assertEqual(resp["id"], idx)
            self.assertEqual(resp["error"]["code"], -32602)

        # 5. Tool runtime error (non-existent project_root) -> result with isError: True
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {
                    "name": "truth_verify_project",
                    "arguments": {"project_root": str(ROOT / "nonexistent_dir_xyz_987654")},
                },
            },
            framing="line",
        )
        r_err, _ = client.recv()
        self.assertEqual(r_err["id"], 99)
        self.assertTrue(r_err["result"]["isError"])
        err_payload = json.loads(r_err["result"]["content"][0]["text"])
        self.assertEqual(err_payload["status"], "error")

        self.assertEqual(client.close_and_wait(), 0)

    def test_stdout_strictly_protected_when_helper_prints_to_stdout(self) -> None:
        server = mcp_mod.TruthGuardMcpServer(root=ROOT)

        def noisy_handler(_args: dict[str, Any]) -> dict[str, Any]:
            print("NOISY_HELPER_STDOUT_LINE_THAT_MUST_NOT_LEAK")
            return {"status": "ok"}

        server._handlers["truth_env_snapshot"] = noisy_handler  # type: ignore[assignment]

        req = json.dumps(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "truth_env_snapshot"}},
        ).encode("utf-8") + b"\n"
        in_buf = io.BytesIO(req)
        out_buf = io.BytesIO()
        stderr_capture = io.StringIO()

        saved_stderr = sys.stderr
        try:
            sys.stderr = stderr_capture
            rc = mcp_mod.serve_stdio(server, in_stream=in_buf, out_stream=out_buf)
        finally:
            sys.stderr = saved_stderr

        self.assertEqual(rc, 0)
        raw_stdout = out_buf.getvalue().decode("utf-8")
        self.assertNotIn("NOISY_HELPER_STDOUT_LINE_THAT_MUST_NOT_LEAK", raw_stdout)
        self.assertIn("NOISY_HELPER_STDOUT_LINE_THAT_MUST_NOT_LEAK", stderr_capture.getvalue())
        parsed = json.loads(raw_stdout.strip())
        self.assertEqual(parsed["id"], 7)
        self.assertFalse(parsed["result"]["isError"])

    def test_subprocess_cwd_default_root_os_fd1_isolation_and_pipelined_frames(self) -> None:
        ws = self._make_temp_dir("cstg_mcp_fd1_")
        (ws / "noisy_local_mod.py").write_text(
            "import os\n"
            "print('PY_PRINT_NOISE_ON_IMPORT', flush=True)\n"
            "os.write(1, b'RAW_FD1_NOISE_ON_IMPORT\\n')\n"
            "def compute(limit: int = 5) -> int:\n"
            "    return limit\n",
            encoding="utf-8",
        )

        # Start WITHOUT --root so server defaults to Path.cwd() (ws)
        client = self._spawn(cwd=ws)

        # Pipeline a Content-Length frame + notification-only batch + mixed batch + line-delimited tools/call
        init_bytes = json.dumps(
            {"jsonrpc": "2.0", "id": 101, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        ).encode("utf-8")
        cl_part = f"Content-Length: {len(init_bytes)}\r\n\r\n".encode("ascii") + init_bytes
        notif_batch = json.dumps([{"jsonrpc": "2.0", "method": "notifications/initialized"}]).encode("utf-8") + b"\n"
        mixed_batch = (
            json.dumps(
                [
                    {"jsonrpc": "2.0", "id": "b1", "method": "ping"},
                    {"jsonrpc": "2.0", "method": "notifications/progress"},
                    {"jsonrpc": "2.0", "id": "b2", "method": "ping"},
                ]
            ).encode("utf-8")
            + b"\n"
        )
        call_part = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 102,
                    "method": "tools/call",
                    "params": {
                        "name": "truth_verify_snippet",
                        "arguments": {
                            "code": "from noisy_local_mod import compute\ncompute(limit=10)\n",
                            "pure_static": False,
                            "allow_cwd": True,
                        },
                    },
                }
            ).encode("utf-8")
            + b"\n"
        )
        client.send_raw(cl_part + notif_batch + mixed_batch + call_part)

        r_init, f_init = client.recv()
        self.assertEqual(f_init, "content-length")
        self.assertEqual(r_init["id"], 101)

        r_batch, f_batch = client.recv()
        self.assertEqual(f_batch, "line")
        self.assertEqual(
            r_batch,
            [
                {"jsonrpc": "2.0", "id": "b1", "result": {}},
                {"jsonrpc": "2.0", "id": "b2", "result": {}},
            ],
        )

        r_call, f_call = client.recv()
        self.assertEqual(f_call, "line")
        self.assertEqual(r_call["id"], 102)
        self.assertFalse(r_call["result"]["isError"])
        snip_report = json.loads(r_call["result"]["content"][0]["text"])
        self.assertEqual(snip_report["verdict"], "PASS")

        self.assertEqual(client.close_and_wait(), 0)
        stderr_out = client.stderr_text()
        self.assertIn("PY_PRINT_NOISE_ON_IMPORT", stderr_out)
        self.assertIn("RAW_FD1_NOISE_ON_IMPORT", stderr_out)


if __name__ == "__main__":
    unittest.main()
