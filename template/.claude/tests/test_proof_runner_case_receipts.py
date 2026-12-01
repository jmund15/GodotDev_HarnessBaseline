"""Proof: a named unittest case's receipt reads its verdict even when the case prints.

Unbuffered, a case that writes to stdout lands its print between unittest's `name (id) ... ` and the verdict, so
the verdict arrives on a later line of its own. Captured from `test_job_brief_restore.py` run with
PYTHONUNBUFFERED=1: `test_long_brief_is_whole (...) ... {"case": "long-brief", ...}` then `ok`. Read as not
observed, that case left every scoped run incomplete.

    python3 .claude/tests/test_proof_runner_case_receipts.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from _proof_runner import attempt  # noqa: E402

PROOF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_planted.py")
CASE = {"caseId": "RestoreTests.test_long", "selector": {"type": "unittest-case"}, "inputKey": "k"}


def status(output, file_status="pass"):
    return attempt._case_receipts(PROOF, [CASE], output, file_status)[0]["status"]


class CaseReceipts(unittest.TestCase):
    def test_a_verdict_on_the_case_line_is_read(self):
        self.assertEqual(status("test_long (__main__.RestoreTests.test_long) ... ok\n"), "pass")

    def test_a_print_between_the_case_and_its_verdict_keeps_the_verdict(self):
        printed = ('test_long (__main__.RestoreTests.test_long) ... {"case": "long-brief", "hookChars": 1299}\n'
                   "ok\n"
                   "test_other (__main__.RestoreTests.test_other) ... ok\n")
        self.assertEqual(status(printed), "pass")
        self.assertEqual(status(printed.replace("\nok\n", "\nFAIL\n", 1)), "fail")
        self.assertEqual(status(printed.replace("\nok\n", "\nskipped 'no runtime'\n", 1)), "uncovered")

    def test_a_later_case_verdict_is_never_taken_for_an_earlier_case(self):
        later = ('test_long (__main__.RestoreTests.test_long) ... partial print\n'
                 "test_other (__main__.RestoreTests.test_other) ... ok\n")
        self.assertEqual(status(later), "uncovered")

    def test_a_case_never_named_stays_uncovered(self):
        self.assertEqual(status("test_other (__main__.RestoreTests.test_other) ... ok\n"), "uncovered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
