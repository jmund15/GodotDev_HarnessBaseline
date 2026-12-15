"""Proof: a named unittest case's receipt is the verdict its result object was given, whatever the case prints.

`ResultObject` runs planted proofs through the real `run_proof`, so the recorder the runner injects is what is
proved. `Record` covers the receipts derived from records: a run that left no record (the recorder never loaded)
observed nothing, so the case reads `uncovered`; verbose text never decides a verdict.

    python3 .claude/tests/test_proof_runner_case_receipts.py
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from _proof_runner import attempt  # noqa: E402

PROOF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_planted.py")
CASE = {"caseId": "RestoreTests.test_long", "selector": {"type": "unittest-case"}, "inputKey": "k"}

PLANTED = '''
import os
import subprocess
import sys
import unittest


class Planted(unittest.TestCase):
    def test_print_without_newline(self):
        sys.stdout.write("half a line ")

    def test_print_ok_then_skip(self):
        print("ok")
        self.skipTest("no runtime")

    def test_print_fail_word_then_pass(self):
        print("FAIL")

    def test_print_the_runners_timeout_word(self):
        print("TIMEOUT")

    def test_fails(self):
        self.fail("planted")

    def test_errors(self):
        raise RuntimeError("planted")

    def test_one_subtest_fails(self):
        for n in (1, 2):
            with self.subTest(n=n):
                self.assertEqual(n, 1)

    def test_one_subtest_skips(self):
        with self.subTest("needs a runtime"):
            self.skipTest("no runtime")

    @unittest.expectedFailure
    def test_expected_failure(self):
        self.fail("planted")

    @unittest.expectedFailure
    def test_unexpected_success(self):
        pass

    def test_mutated(self):
        self.assertNotIn("PLANTED_MUTANT", os.environ)

    def test_runs_its_own_cases_against_a_mutant(self):
        os.environ["PLANTED_MUTANT"] = "1"
        try:
            result = unittest.TestResult()
            Planted("test_mutated").run(result)
            self.assertEqual(len(result.failures), 1)
            child = subprocess.run([sys.executable, __file__, "Planted.test_mutated"], capture_output=True)
            self.assertEqual(child.returncode, 1)
        finally:
            del os.environ["PLANTED_MUTANT"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
'''

PYTEST_PLANTED = '''
import unittest


class TestPlanted(unittest.TestCase):
    def test_passes(self):
        print("noise", end="")

    def test_fails(self):
        self.fail("planted")
'''


def observed(source, names, klass="Planted", **options):
    """{case name: status} from a real run of `source` planted as a proof."""
    with tempfile.TemporaryDirectory(prefix="case_receipts_") as root:
        path = os.path.join(root, "test_planted.py")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(source)
        cases = [{"caseId": klass + "." + name, "selector": {"type": "unittest-case"}, "inputKey": "k"}
                 for name in names]
        sink = []
        attempt.run_proof(path, timeout=60, root=root, behavior_cases=cases, receipt_sink=sink, **options)
        return {receipt["caseId"].split(".")[1]: receipt["status"] for receipt in sink}


class ResultObject(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.expected = {
            "test_print_without_newline": "pass",
            "test_print_ok_then_skip": "uncovered",
            "test_print_fail_word_then_pass": "pass",
            "test_print_the_runners_timeout_word": "pass",
            "test_fails": "fail",
            "test_errors": "fail",
            "test_one_subtest_fails": "fail",
            "test_one_subtest_skips": "uncovered",
            "test_expected_failure": "uncovered",
            "test_unexpected_success": "fail",
            "test_mutated": "pass",
            "test_runs_its_own_cases_against_a_mutant": "pass",
        }
        cls.seen = observed(PLANTED, cls.expected)

    def test_each_verdict_is_the_one_the_result_object_was_given(self):
        self.assertEqual(self.seen, self.expected)

    def test_a_pytest_run_case_is_observed(self):
        self.assertEqual(observed(PYTEST_PLANTED, ["test_passes", "test_fails"], "TestPlanted"),
                         {"test_passes": "pass", "test_fails": "fail"})

    def test_a_run_with_the_read_recorder_on_is_observed(self):
        self.assertEqual(observed(PLANTED, ["test_print_without_newline"], reads_sink={}),
                         {"test_print_without_newline": "pass"})


def status(output, file_status="pass", **options):
    return attempt._case_receipts(PROOF, [CASE], output, file_status, **options)[0]["status"]


def record(verdict, case="__main__.RestoreTests.test_long", path=PROOF):
    return {"case": case, "file": path, "status": verdict}


class Record(unittest.TestCase):
    def test_a_record_decides_and_the_text_is_never_read(self):
        ok = "test_long (__main__.RestoreTests.test_long) ... ok\n"
        self.assertEqual(status(ok, outcomes=[record("fail")]), "fail")
        self.assertEqual(status(ok, outcomes=[]), "uncovered")

    def test_another_files_case_of_the_same_name_is_not_this_one(self):
        other = os.path.join(os.path.dirname(PROOF), "elsewhere", "test_planted.py")
        self.assertEqual(status("", outcomes=[record("pass"), record("fail", path=other)]), "pass")

    def test_a_timed_out_run_proves_nothing(self):
        self.assertEqual(status("", "fail", outcomes=[record("pass")], timed_out=True), "uncovered")

    def test_verbose_text_without_a_record_proves_nothing(self):
        ok = "test_long (__main__.RestoreTests.test_long) ... ok\n"
        self.assertEqual(status(ok, outcomes=None), "uncovered")
        self.assertEqual(status(ok.replace("ok", "FAIL")), "uncovered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
