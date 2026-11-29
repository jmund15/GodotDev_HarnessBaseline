#!/usr/bin/env python3
"""Proof of the standalone suite-coverage scan used by the regression gate."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import test_suite_gate_coverage_guard as guard


class StandaloneTests(unittest.TestCase):
    def run_scan(self, namespace, suite_dir="Logic", filters=("Logic", "Integration", "Sanity"), excluded=None,
                 tests_root=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = {key: value for key, value in (("ungated_test_dirs", excluded), ("tests_root", tests_root))
                    if value is not None}
            if data:
                row = root / ".claude" / "skills" / "project_subsystems" / "adaptation.json"
                row.parent.mkdir(parents=True)
                row.write_text(json.dumps(data), encoding="utf-8")
            tests = root / (tests_root or "Tests") / suite_dir
            tests.mkdir(parents=True)
            (tests / "Example.cs").write_text(
                f"namespace {namespace};\n[TestSuite] public class Example {{}}\n", encoding="utf-8")
            for rel in guard.FILTER_SOURCES:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("\n".join(f'Run -Filter "FullyQualifiedName~Tests.{name}"' for name in filters),
                                encoding="utf-8", newline="\n")
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(guard, "REPO", root), \
                    patch.dict(os.environ, {}, clear=True), redirect_stdout(output), redirect_stderr(errors):
                result = guard.main()
            return result, output.getvalue(), errors.getvalue()

    def test_flags_ungated_suite(self):
        result, output, errors = self.run_scan("Tests.Encounter", "Encounter")
        self.assertEqual(result, 1)
        self.assertEqual(output, "")
        self.assertIn("ungated  Tests/Encounter", errors)
        self.assertIn("Tests/Encounter/Example.cs", errors)

    def test_flags_wrong_namespace_in_gated_directory(self):
        result, output, errors = self.run_scan("Tests.Encounter")
        self.assertEqual(result, 1)
        self.assertEqual(output, "")
        self.assertIn("ungated  Tests/Logic", errors)

    def test_a_suite_whose_filter_the_gate_dropped_is_ungated(self):
        result, output, errors = self.run_scan("Tests.Sanity", "Sanity", filters=("Logic", "Integration"))
        self.assertEqual(result, 1)
        self.assertEqual(output, "")
        self.assertIn("ungated  Tests/Sanity", errors)

    def test_a_dropped_filter_with_no_suite_under_it_loses_nothing(self):
        result, output, errors = self.run_scan("Tests.Logic", filters=("Logic", "Integration"))
        self.assertEqual(result, 0, errors)

    def test_the_project_tests_root_is_the_scanned_folder(self):
        result, output, errors = self.run_scan("Tests.Encounter", "Encounter", tests_root="test")
        self.assertEqual(result, 1)
        self.assertIn("ungated  test/Encounter", errors)
        self.assertIn("test/Encounter/Example.cs", errors)

    def test_passes_gated_suite(self):
        result, output, errors = self.run_scan("Tests.Logic")
        self.assertEqual(result, 0)
        self.assertIn("OK", output)
        self.assertEqual(errors, "")

    def test_passes_a_directory_the_project_excludes_with_a_rationale(self):
        result, output, errors = self.run_scan("Tests.Stress", "Stress", excluded={"Stress": "timing battery"})
        self.assertEqual(result, 0)
        self.assertIn("OK", output)
        self.assertIn("Stress", output)
        self.assertEqual(errors, "")

    def test_the_shared_guard_excludes_nothing_the_project_did_not_name(self):
        result, output, errors = self.run_scan("Tests.Stress", "Stress")
        self.assertEqual(result, 1)
        self.assertIn("ungated  Tests/Stress", errors)

    def test_an_exclusion_without_a_rationale_does_not_count(self):
        for rationale in ("", "  ", None, 3):
            result, _output, errors = self.run_scan("Tests.Stress", "Stress", excluded={"Stress": rationale})
            self.assertEqual(result, 1, rationale)
            self.assertIn("ungated  Tests/Stress", errors)


if __name__ == "__main__":
    unittest.main()
