#!/usr/bin/env python3
"""An author sidecar job's prompt names its report file by absolute path, as dispatch.js names a native job's spill
file, so a job whose cwd is a worktree never resolves a relative report path inside that worktree."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

CLAUDE = Path(__file__).resolve().parents[1]
BASH = next((c for c in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe")
             if os.path.exists(c)), shutil.which("bash"))


def prompt(cwd, brief, record, label, shape="author"):
    proc = subprocess.run([BASH, "-c", 'source "$1"; cd "$2"; SC_SHAPE="$3" SC_PROMPT_FILE="$4" SC_RECORD="$5" '
                           'SC_LABEL="$6"; sc_read_prompt; printf "%s" "$SC_PROMPT"',
                           "_", (CLAUDE / "scripts/lib/sidecar_common.sh").as_posix(), cwd, shape, brief, record, label],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def report_paths(text):
    return re.findall(r"Write your full report to (\S+?\.md)\b", text)


def same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class ReportPath(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sidecar_report_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        Path(self.tmp, "spill").mkdir()
        Path(self.tmp, "brief.md").write_text("task\n", encoding="utf-8")

    def test_relative_record_names_one_absolute_report_beside_it(self):
        paths = report_paths(prompt(self.tmp, "brief.md", "spill/j-a.record.json", "j-a"))
        self.assertEqual(len(paths), 1, paths)
        self.assertTrue(Path(paths[0]).is_absolute(), paths)
        self.assertTrue(same(paths[0], Path(self.tmp, "spill", "j-a.md")), paths)

    def test_label_is_cleaned_as_dispatch_js_cleans_it(self):
        paths = report_paths(prompt(self.tmp, "brief.md", "spill/x.record.json", "fix/a b"))
        self.assertEqual(len(paths), 1, paths)
        self.assertEqual(Path(paths[0]).name, "fix_a_b.md")

    def test_no_record_names_no_report(self):
        self.assertEqual(report_paths(prompt(self.tmp, "brief.md", "", "j-a")), [])

    def test_read_only_shape_names_no_report(self):
        self.assertEqual(report_paths(prompt(self.tmp, "brief.md", "spill/j-a.record.json", "j-a", shape="survey")), [])


if __name__ == "__main__":
    unittest.main()
