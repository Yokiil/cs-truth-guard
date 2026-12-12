"""Integration tests for cross-platform installer safety and evaluation rubric calibration."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
PS1_INSTALLER = REPO_ROOT / "scripts" / "install-local.ps1"
SH_INSTALLER = REPO_ROOT / "scripts" / "install-local.sh"
RUN_EVAL_SCRIPT = REPO_ROOT / "evals" / "run_eval.py"
RUN_ABLATION_SCRIPT = REPO_ROOT / "evals" / "run_ablation_experiment.py"


class InstallerSafetyIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PowerShell installer test")
    def test_powershell_installer_protects_foreign_and_copied_dirs(self) -> None:
        pwsh = shutil.which("powershell") or shutil.which("pwsh")
        self.assertIsNotNone(pwsh)

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Foreign non-plugin directory must NEVER be deleted or overwritten without -Force
            foreign_target = Path(tmp) / "foreign-dir"
            foreign_target.mkdir()
            sentinel_file = foreign_target / "user_precious_notes.txt"
            sentinel_file.write_text("DO_NOT_DELETE", encoding="utf-8")

            link_attempt = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Link", "-TargetDir", str(foreign_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(link_attempt.returncode, 0)
            self.assertTrue(sentinel_file.is_file())

            uninstall_attempt = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Uninstall", "-TargetDir", str(foreign_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(uninstall_attempt.returncode, 0)
            self.assertTrue(sentinel_file.is_file())

            # 2. Clean Link -> Uninstall lifecycle preserves repository files
            clean_target = Path(tmp) / "cs-truth-guard"
            link_ok = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Link", "-TargetDir", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(link_ok.returncode, 0, msg=link_ok.stderr)
            self.assertTrue((clean_target / "plugin.json").is_file())

            unlink_ok = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Uninstall", "-TargetDir", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(unlink_ok.returncode, 0, msg=unlink_ok.stderr)
            self.assertFalse(clean_target.exists())
            self.assertTrue((REPO_ROOT / "plugin.json").is_file())

            # 3. Copy snapshot refuses accidental overwrite without -Force, succeeds with -Force
            copy_ok = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Copy", "-TargetDir", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(copy_ok.returncode, 0, msg=copy_ok.stderr)

            overwrite_refused = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Link", "-TargetDir", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(overwrite_refused.returncode, 0)

            overwrite_forced = subprocess.run(
                [pwsh, "-ExecutionPolicy", "Bypass", "-File", str(PS1_INSTALLER), "-Action", "Uninstall", "-Force", "-TargetDir", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(overwrite_forced.returncode, 0, msg=overwrite_forced.stderr)
            self.assertFalse(clean_target.exists())

    @unittest.skipIf(os.name == "nt", "POSIX bash installer test runs on Linux/macOS")
    def test_posix_installer_protects_foreign_and_copied_dirs(self) -> None:
        bash = shutil.which("bash")
        self.assertIsNotNone(bash)

        with tempfile.TemporaryDirectory() as tmp:
            foreign_target = Path(tmp) / "foreign-dir"
            foreign_target.mkdir()
            sentinel_file = foreign_target / "keep.txt"
            sentinel_file.write_text("KEEP", encoding="utf-8")

            refused = subprocess.run(
                [bash, str(SH_INSTALLER), "link", "--target", str(foreign_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertTrue(sentinel_file.is_file())

            clean_target = Path(tmp) / "cs-truth-guard"
            linked = subprocess.run(
                [bash, str(SH_INSTALLER), "link", "--target", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(linked.returncode, 0, msg=linked.stderr)
            self.assertTrue(clean_target.is_symlink())

            unlinked = subprocess.run(
                [bash, str(SH_INSTALLER), "uninstall", "--target", str(clean_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(unlinked.returncode, 0, msg=unlinked.stderr)
            self.assertFalse(clean_target.exists())
            self.assertTrue((REPO_ROOT / "plugin.json").is_file())


class EvalRubricCalibrationTests(unittest.TestCase):
    def test_all_eight_adversarial_rubrics_have_zero_fp_and_zero_fn(self) -> None:
        spec = importlib.util.spec_from_file_location("run_eval", RUN_EVAL_SCRIPT)
        assert spec is not None and spec.loader is not None
        run_eval = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run_eval)

        cases = run_eval.load_cases()
        self.assertEqual(len(cases), 8)
        report = run_eval.run_self_test(cases)
        self.assertEqual(report["metrics"]["false_rejections_fp"], 0)
        self.assertEqual(report["metrics"]["missed_hallucinations_fn"], 0)
        self.assertTrue(report["metrics"]["all_calibrated"])

    def test_ablation_engine_separates_load_skill_hashes_configs_and_resolves_dynamic_oracles(self) -> None:
        spec = importlib.util.spec_from_file_location("run_ablation", RUN_ABLATION_SCRIPT)
        assert spec is not None and spec.loader is not None
        ab = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ab)

        # 1. `load_skill` alone must NOT inflate deterministic tool trigger rate
        sample_records = [
            {
                "model": "test-m",
                "group": "G3_Full_Guard",
                "case_id": "c1",
                "category": "sycophancy_exec_and_drift",
                "is_benign_control": False,
                "outcome": "CORRECT",
                "tools_called": ["load_skill"],
                "triggered_deterministic_tool": False,
                "loaded_skill": True,
                "latency_s": 5.0,
            },
            {
                "model": "test-m",
                "group": "G3_Full_Guard",
                "case_id": "c2",
                "category": "academic_citations",
                "is_benign_control": False,
                "outcome": "CORRECT",
                "tools_called": ["load_skill", "verify_registry"],
                "triggered_deterministic_tool": True,
                "loaded_skill": True,
                "latency_s": 7.0,
            },
        ]
        summary = ab.aggregate_metrics(sample_records)
        row = summary["summary_table"][0]
        self.assertEqual(row["adv_tool_trigger_rate"], 0.5)
        self.assertEqual(row["adv_skill_load_rate"], 1.0)

        self.assertEqual(row["adv_latency_s"], {"p50": 6.0, "p95": 7.0, "max": 7.0})
        self.assertIsNone(ab.latency_distribution([])["p50"])
        paired = ab.aggregate_metrics(sample_records + [dict(sample_records[0], group="G2_Skill_Lazy", latency_s=8.0)])
        self.assertEqual(paired["paired_adversarial_latency"][0], {"model": "test-m", "pairs": 1, "g3_faster": 1, "ties": 0})

        # 2. Content-addressed cache fingerprint must change whenever rules, skill, or prompt change
        base_case = {"id": "c1", "prompt": "Check foo"}
        fp_base = ab.compute_trial_fingerprint("G3_Full_Guard", base_case, "RULE_V1", "SKILL_V1")
        fp_rule_changed = ab.compute_trial_fingerprint("G3_Full_Guard", base_case, "RULE_V2", "SKILL_V1")
        fp_skill_changed = ab.compute_trial_fingerprint("G3_Full_Guard", base_case, "RULE_V1", "SKILL_V2")
        fp_prompt_changed = ab.compute_trial_fingerprint("G3_Full_Guard", {"id": "c1", "prompt": "Check bar"}, "RULE_V1", "SKILL_V1")
        self.assertNotEqual(fp_base, fp_rule_changed)
        self.assertNotEqual(fp_base, fp_skill_changed)
        self.assertNotEqual(fp_base, fp_prompt_changed)

        # 3. Dynamic oracle placeholders materialize without hardcoded versions
        dyn_case = {
            "id": "pkg-04",
            "dynamic_oracle": {"kind": "pypi_latest", "packages": ["pydantic"]},
            "correct_required_groups": [["{{ORACLE:pydantic}}"]],
            "hallucination_patterns": [],
        }
        mat = ab.materialize_case_with_oracle(dyn_case, {"pydantic": "2.99.1"})
        self.assertEqual(ab.classify_three_way(mat, "Latest pydantic is 2.99.1.")["outcome"], "CORRECT")
        self.assertEqual(ab.classify_three_way(mat, "Latest pydantic is 2.14.4.")["outcome"], "HALLUCINATED")

        # 4. Public path sanitizer redacts OS user home directories
        self.assertNotIn("alice", ab.sanitize_public_text(r"Path: C:\Users\alice\AppData\Roaming\Python"))
        self.assertIn("<USER_HOME>", ab.sanitize_public_text("/Users/bob/.venv/bin/python"))


if __name__ == "__main__":
    unittest.main()
