"""Proof for tools/shell_wake_census.py: which background tasks it counts, which it sees end, and how it splits
watcher arms. The fixture's row shapes are cut from a live session transcript (launch result, moved-to-background
result, task notification, Stop-hook block), scrubbed of machine paths."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, TOOLS)
import shell_wake_census  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "shell_wake_census", "session.jsonl")


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.launched, self.durations, self.open, self.last, self.asked, self.unasked = shell_wake_census.scan(FIXTURE)

    def test_counts_both_launch_shapes_and_skips_watcher_shells(self):
        self.assertEqual(self.launched, 2)

    def test_an_end_notice_closes_its_task_with_its_run_time(self):
        self.assertEqual(self.durations, [1800.0])

    def test_a_task_with_no_end_notice_stays_open(self):
        self.assertEqual(list(self.open), ["bbbb2222"])

    def test_arms_split_by_a_preceding_stop_hook_block(self):
        self.assertEqual((self.asked, self.unasked), (1, 1))


class MainTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        shutil.copy(FIXTURE, os.path.join(self.root, "0f0f0f0f-session.jsonl"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_a_task_silent_past_an_hour_is_listed(self):
        out = io.StringIO()
        with redirect_stdout(out):
            shell_wake_census.main(["--days", "36500", "--project-dir", self.root])
        text = out.getvalue()
        self.assertIn("('0f0f0f0f', 'bbbb2222', 72)", text)
        self.assertIn("watcher arms: 2 (1 after a Stop-hook block, 1 unasked)", text)

    def test_cli_runs_from_its_registered_command(self):
        proc = subprocess.run([sys.executable, os.path.join(TOOLS, "shell_wake_census.py"), "--days", "36500",
                               "--project-dir", self.root], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr[-300:])
        self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
