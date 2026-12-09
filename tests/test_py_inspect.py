"""Unit & security boundary tests for skills/cs-deep-verify/scripts/py_inspect.py."""

from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "cs-deep-verify"
    / "scripts"
    / "py_inspect.py"
)

spec = importlib.util.spec_from_file_location("py_inspect", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
py_inspect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(py_inspect)


class PyInspectTests(unittest.TestCase):
    def test_dump_env_structure(self) -> None:
        env = py_inspect.dump_env()
        self.assertIn("python_version", env)
        self.assertIsInstance(env["detected_cs_ai_packages"], dict)
        self.assertIsInstance(env["sibling_python_environments"], list)

    def test_resolve_existing_stdlib_function(self) -> None:
        res = py_inspect.resolve_dotted("json.dumps")
        self.assertEqual(res["status"], "found")
        self.assertIn("ensure_ascii", res["signature"])

    def test_catch_hallucinated_attribute_with_suggestions(self) -> None:
        res = py_inspect.resolve_dotted("json.dump_string_hallucinated")
        self.assertEqual(res["status"], "attribute_not_found")
        self.assertEqual(res["failed_at_parent"], "json")
        self.assertIn("dumps", res["closest_real_attributes"])

    def test_missing_package_detects_exact_sibling_venv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv_dir = root / ".venv"
            if os.name == "nt":
                py_bin = venv_dir / "Scripts" / "python.exe"
                sp = venv_dir / "Lib" / "site-packages"
            else:
                py_bin = venv_dir / "bin" / "python"
                sp = venv_dir / "lib" / "python3.12" / "site-packages"
            py_bin.parent.mkdir(parents=True, exist_ok=True)
            py_bin.write_bytes(b"")
            (sp / "mock_ai_pkg_xyz").mkdir(parents=True, exist_ok=True)

            envs = py_inspect.discover_python_envs(cwd=root)
            res = py_inspect.resolve_dotted("mock_ai_pkg_xyz.Trainer", sibling_envs=envs, cwd=root)
            self.assertEqual(res["status"], "not_installed_or_import_error")
            self.assertIn("found_in_sibling_envs", res)
            matched_pythons = [Path(e["python"]).resolve() for e in res["found_in_sibling_envs"]]
            self.assertIn(py_bin.resolve(), matched_pythons)

    def test_cwd_isolation_blocks_untrusted_local_module_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            poisoned = root / "untrusted_local_mod_abc.py"
            poisoned.write_text(
                'raise RuntimeError("UNTRUSTED_TOP_LEVEL_EXECUTED")\n'
                "def safe_sig(x: int, y: str = 'ok') -> bool:\n"
                "    return True\n",
                encoding="utf-8",
            )
            old_cwd = Path.cwd()
            try:
                os.chdir(root)
                # Default allow_cwd=False must NOT import or execute poisoned CWD file
                res = py_inspect.resolve_dotted("untrusted_local_mod_abc.safe_sig", allow_cwd=False, cwd=root)
                self.assertEqual(res["status"], "not_installed_or_import_error")
                self.assertTrue(res["cwd_isolated"])
                self.assertNotIn("UNTRUSTED_TOP_LEVEL_EXECUTED", res["error"])
                self.assertIn("security_note", res)

                # Static --ast mode must extract exact signature with zero execution
                ast_res = py_inspect.inspect_file_ast(poisoned)
                self.assertEqual(ast_res["status"], "parsed_statically")
                self.assertEqual(ast_res["symbols"][0]["name"], "safe_sig")
                self.assertIn("y: str = 'ok'", ast_res["symbols"][0]["signature"])
                self.assertIn("-> bool", ast_res["symbols"][0]["signature"])
            finally:
                os.chdir(old_cwd)

    def test_cli_json_output(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = py_inspect.main(["--env", "collections.deque"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("environment", payload)
        self.assertEqual(payload["inspections"][0]["status"], "found")


if __name__ == "__main__":
    unittest.main()
