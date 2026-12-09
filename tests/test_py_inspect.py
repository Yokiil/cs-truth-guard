"""Unit tests for skills/cs-deep-verify/scripts/py_inspect.py."""

from __future__ import annotations

import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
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

    def test_resolve_existing_stdlib_function(self) -> None:
        res = py_inspect.resolve_dotted("json.dumps")
        self.assertEqual(res["status"], "found")
        self.assertIn("ensure_ascii", res["signature"])

    def test_catch_hallucinated_attribute_with_suggestions(self) -> None:
        res = py_inspect.resolve_dotted("json.dump_string_hallucinated")
        self.assertEqual(res["status"], "attribute_not_found")
        self.assertEqual(res["failed_at_parent"], "json")
        self.assertIn("dumps", res["closest_real_attributes"])

    def test_missing_top_level_package(self) -> None:
        res = py_inspect.resolve_dotted("nonexistent_pkg_998877. magic_fn")
        self.assertEqual(res["status"], "not_installed_or_import_error")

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
