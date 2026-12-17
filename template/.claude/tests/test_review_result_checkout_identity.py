"""A must-read entry is credited only by a read of its own checkout: another checkout's file of the same
relative path never credits it, and a linked worktree's own read still credits that worktree's row."""
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / ".claude" / "hooks"))
sys.path.insert(0, str(REPO / ".claude" / "tools"))
import review_result as rr  # noqa: E402

WORKTREE = REPO / ".claude" / "worktrees" / "x3-s1"


class CheckoutCreditTests(unittest.TestCase):
    def test_a_foreign_checkouts_read_does_not_credit_a_repo_relative_entry(self):
        # The real input: same_path("plans/x.md", "/other/checkout/plans/x.md") was True before this change.
        must_read = [{"path": "plans/x.md", "lines": 10}]
        reads = [("/other/checkout/plans/x.md", [(1, 10)])]
        _, _, unread, _ = rr.gap_verdict([], must_read, reads)
        self.assertEqual(unread, ["plans/x.md"])

    def test_a_worktree_row_is_credited_by_a_read_of_its_worktree_file(self):
        must_read = [{"path": "plans/x.md", "lines": 10}]
        reads = [("plans/x.md", [(1, 10)])]
        _, _, unread, _ = rr.gap_verdict([], must_read, reads, root=WORKTREE)
        self.assertEqual(unread, [])

    def test_a_main_row_is_not_credited_by_a_worktree_file_it_does_not_hold(self):
        must_read = [{"path": "plans/x.md", "lines": 10}]
        reads = [(".claude/worktrees/x3-s1/plans/x.md", [(1, 10)])]
        _, _, unread, _ = rr.gap_verdict([], must_read, reads)
        self.assertEqual(unread, ["plans/x.md"])

    def test_the_same_repo_in_two_spellings_still_credits(self):
        must_read = [{"path": "Plans/X.md", "lines": 10}]
        spellings = [REPO.as_posix()]
        if os.name == "nt":
            # A Git Bash drive spelling names the same checkout only where drive letters exist.
            spellings.append("/c" + REPO.as_posix()[2:])
        for spelling in spellings:
            reads = [(rr.target_path("Read:" + spelling + "/Plans/X.MD", REPO), [(1, 10)])]
            _, _, unread, _ = rr.gap_verdict([], must_read, reads)
            self.assertEqual(unread, [], spelling)


if __name__ == "__main__":
    unittest.main()
