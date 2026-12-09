"""Offline deterministic unit tests for verify_registry.py and hooks/stop_guard.py."""

from __future__ import annotations

import email.message
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

REPO_ROOT = Path(__file__).resolve().parents[1]
REGISTRY_SCRIPT = REPO_ROOT / "skills" / "cs-deep-verify" / "scripts" / "verify_registry.py"
STOP_HOOK_SCRIPT = REPO_ROOT / "hooks" / "stop_guard.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


verify_registry = _load_module("verify_registry", REGISTRY_SCRIPT)
stop_guard = _load_module("stop_guard", STOP_HOOK_SCRIPT)

SAMPLE_ARXIV_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2509.04664v1</id>
    <published>2025-09-04T17:00:00Z</published>
    <title>Why Language Models Hallucinate</title>
    <summary>Language models guess when uncertain because binary benchmarks penalize abstention.</summary>
    <author><name>Adam Tauman Kalai</name></author>
    <author><name>Ofir Nachum</name></author>
  </entry>
</feed>
"""

EMPTY_ARXIV_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
  </entry>
</feed>
"""


def _http_404() -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://example.test",
        code=404,
        msg="Not Found",
        hdrs=email.message.Message(),
        fp=None,
    )


class VerifyRegistryTests(unittest.TestCase):
    @patch.object(verify_registry, "_http_get", return_value=SAMPLE_ARXIV_XML)
    def test_verify_arxiv_id_found(self, _mock_get) -> None:
        res = verify_registry.verify_arxiv("https://arxiv.org/abs/2509.04664v1")
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["mode"], "id_lookup")
        self.assertEqual(res["paper"]["title"], "Why Language Models Hallucinate")
        self.assertIn("Adam Tauman Kalai", res["paper"]["authors"])

    @patch.object(verify_registry, "_http_get", return_value=EMPTY_ARXIV_XML)
    def test_verify_arxiv_id_not_found(self, _mock_get) -> None:
        res = verify_registry.verify_arxiv("arXiv:2503.99999")
        self.assertEqual(res["status"], "not_found")

    @patch.object(verify_registry, "_http_get", side_effect=_http_404())
    def test_verify_pypi_slopsquatting_404(self, _mock_get) -> None:
        res = verify_registry.verify_pypi("torch-nonexistent-pkg-999")
        self.assertEqual(res["status"], "not_found")
        self.assertIn("slopsquatting", res["warning"].lower())

    @patch.object(
        verify_registry,
        "_http_get",
        return_value=b'{"name": "@cloudflare/workers-types", "version": "4.2026.0", "license": "MIT"}',
    )
    def test_verify_npm_scoped_package(self, _mock_get) -> None:
        res = verify_registry.verify_npm("@cloudflare/workers-types")
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["package"]["latest_version"], "4.2026.0")


class StopGuardHookTests(unittest.TestCase):
    def test_blocks_unverified_arxiv_citation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            tp.write_text(
                '{"role":"user","text":"Recommend a paper"}\n'
                '{"role":"assistant","text":"See paper arXiv:2503.99999 for proof."}\n',
                encoding="utf-8",
            )
            res = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": str(tp),
                }
            )
            self.assertEqual(res["decision"], "continue")
            self.assertIn("2503.99999", res["reason"])

    def test_allows_verified_arxiv_citation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            tp.write_text(
                '{"tool":"run_command","cmd":"python verify_registry.py arxiv 2509.04664"}\n'
                '{"role":"assistant","text":"Verified paper arXiv:2509.04664."}\n',
                encoding="utf-8",
            )
            res = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": str(tp),
                }
            )
            self.assertEqual(res["decision"], "allow")

    def test_allows_disclaimed_citation_and_never_loops(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            tp.write_text(
                '{"role":"assistant","text":"Paper arXiv:2509.04664 [基于模型记忆，未实时核验]"}\n',
                encoding="utf-8",
            )
            res1 = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": False,
                    "transcriptPath": str(tp),
                }
            )
            self.assertEqual(res1["decision"], "allow")

            # Even without disclaimer, continuationActive=True must immediately allow
            tp.write_text('{"role":"assistant","text":"arXiv:2503.99999"}\n', encoding="utf-8")
            res2 = stop_guard.evaluate_stop_payload(
                {
                    "terminationReason": "NO_TOOL_CALL",
                    "continuationActive": True,
                    "transcriptPath": str(tp),
                }
            )
            self.assertEqual(res2["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
