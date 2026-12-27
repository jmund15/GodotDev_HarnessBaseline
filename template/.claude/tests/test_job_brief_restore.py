"""Effective-brief restoration through the real compaction and continuation callers.

Run with unittest test names to retain separate RED runs. All fixtures and receipts stay in a temp root.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "hooks"))
import amend_delivery
import sidecar_fanout

HOOK = ROOT / "hooks" / "sidecar_recompact_reprompt.py"
BEGIN = "----- EFFECTIVE BRIEF -----\n"
END = "----- END EFFECTIVE BRIEF -----"


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="job_brief_restore_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.brief = self.root / "brief with spaces.md"
        self.amend = Path(str(self.brief) + ".amend.md")
        self.original = "# Task\nWrite the old report.\nKeep this base requirement.\n"
        self.correction = "Write the corrected report instead.\nKeep this final correction.\n"
        self.brief.write_text(self.original, encoding="utf-8", newline="\n")
        self.amend.write_text(self.correction, encoding="utf-8", newline="\n")
        self.env = dict(os.environ, SIDECAR_SAVE_STATE_DIR=str(self.root / "hold"),
                        HARNESS_HOOK_STATE_DIR=str(self.root / "receipts"))

    def compact(self, **payload):
        result = subprocess.run(
            [sys.executable, str(HOOK), "--prompt-file", str(self.brief)],
            input=json.dumps(dict(hook_event_name="SessionStart", source="compact", session_id="proof-job", **payload)),
            capture_output=True, text=True, encoding="utf-8", env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def continuation(self):
        return sidecar_fanout.continuation_text(
            2, "old-plan", "new-plan", str(self.brief), str(self.root), "start-commit",
            str(self.root / "report.md"), str(self.root / "salvage.jsonl"))

    def effective(self, output):
        self.assertIn(BEGIN, output)
        self.assertIn(END, output)
        return output.split(BEGIN, 1)[1].split(END, 1)[0]

    def read_sources(self, output):
        paths = [Path(json.loads(line.removeprefix("Read in full: ")))
                 for line in output.splitlines() if line.startswith("Read in full: ")]
        self.assertEqual(paths, [self.brief, self.amend])
        self.assertIn("before doing any work", output)
        self.assertIn("continue", output)
        return [path.read_text(encoding="utf-8") for path in paths]

    def test_a_job_with_no_amendment_is_told_of_none(self):
        for left in ("missing", "empty"):
            with self.subTest(left):
                self.amend.unlink(missing_ok=True)
                if left == "empty":
                    self.amend.write_text(" \n", encoding="utf-8")
                for output in (self.compact(), self.continuation()):
                    self.assertIn(self.original, self.effective(output))
                    self.assertNotIn("amendment", self.effective(output).lower())

    def test_long_brief_is_whole(self):
        self.original = "".join(f"Line {i}: preserve résumé 🧭 and every requirement.\n" for i in range(6000))
        self.correction = "".join(f"Correction {i}: preserve this amendment.\n" for i in range(400))
        self.brief.write_text(self.original, encoding="utf-8", newline="\n")
        self.amend.write_text(self.correction, encoding="utf-8", newline="\n")
        output = self.compact()
        self.assertLessEqual(len(output), 10000, f"hook emitted {len(output)} characters")
        self.assertEqual(self.read_sources(output), [self.original, self.correction])
        self.assertNotIn("Line 0:", output, "long briefs must not masquerade as an inline preview")
        self.assertIn("overrides", output)
        print(json.dumps({"case": "long-brief", "briefChars": len(self.original),
                          "amendmentChars": len(self.correction), "hookChars": len(output),
                          "wholeSourceReads": True}))

    def test_amendment_survives_compaction(self):
        with patch.dict(os.environ, self.env):
            delivered = amend_delivery.claim({"session_id": "proof-job"}, str(self.amend))
            self.assertIsNotNone(delivered)
            self.assertIsNone(amend_delivery.claim({"session_id": "proof-job"}, str(self.amend)))
            output = self.compact()
            self.assertIn(self.original, output)
            self.assertIn(self.correction, output)
            self.assertIn("overrides", output)
            self.assertIsNone(amend_delivery.claim({"session_id": "proof-job"}, str(self.amend)))
            self.assertIn(self.correction, self.compact())

    def test_callers_share_effective_brief(self):
        self.assertIn(self.original, self.continuation())
        self.assertIn(self.correction, self.continuation())
        self.assertEqual(self.effective(self.compact()), self.effective(self.continuation()))
        self.brief.write_text("long row\n" * 4000, encoding="utf-8", newline="\n")
        self.assertEqual(self.effective(self.compact()), self.effective(self.continuation()))
        self.assertEqual(self.read_sources(self.compact()), self.read_sources(self.continuation()))

    def test_missing_and_empty_amendments(self):
        self.amend.unlink()
        output = self.compact()
        self.assertIn(self.original, output)
        self.assertNotIn("Read in full:", output)
        self.amend.write_text("", encoding="utf-8")
        self.assertIn(self.original, self.compact())

    def test_amendment_revision_changes(self):
        before = self.compact()
        self.amend.write_text("Newest correction.\n", encoding="utf-8", newline="\n")
        after = self.compact()
        self.assertNotEqual(self.effective(before), self.effective(after))
        self.assertIn("Newest correction.", after)
        self.assertNotIn(self.correction, after)
        self.assertEqual(self.effective(after), self.effective(self.continuation()))

    def test_cap_boundary_preserves_both_callers_sources(self):
        for size in (8500, 9000, 9500, 10000, 10001):
            with self.subTest(size=size):
                self.original = "X" * size + "FINAL-REQUIREMENT\n"
                self.brief.write_text(self.original, encoding="utf-8", newline="\n")
                for output in (self.compact(), self.continuation()):
                    self.assertLessEqual(len(output), 10000)
                    if "Read in full:" in output:
                        self.assertEqual(self.read_sources(output), [self.original, self.correction])
                    else:
                        self.assertIn(self.original, output)
                        self.assertIn(self.correction, output)

    def test_sources_and_revisions_are_named(self):
        output = self.effective(self.compact())
        self.assertIn(self.brief.as_posix(), output)
        self.assertIn(self.amend.as_posix(), output)
        self.assertIn(hashlib.sha256(self.original.encode("utf-8")).hexdigest(), output)
        self.assertIn(hashlib.sha256(self.correction.encode("utf-8")).hexdigest(), output)

    def test_unreadable_amendment_requires_read_not_silent_omission(self):
        self.amend.unlink()
        self.amend.mkdir()
        output = self.compact()
        self.assertLessEqual(len(output), 10000)
        self.assertIn("Current amendment: is unreadable", output)
        self.assertIn("Read in full: " + json.dumps(self.amend.as_posix()), output)

    def test_long_amendment_and_single_line_brief(self):
        self.brief.write_text("x" * 180000 + "FINAL", encoding="utf-8")
        self.amend.write_text("z" * 12000 + "CORRECTION", encoding="utf-8")
        output = self.compact()
        self.assertLessEqual(len(output), 10000)
        restored = self.read_sources(output)
        self.assertTrue(restored[0].endswith("FINAL"))
        self.assertTrue(restored[1].endswith("CORRECTION"))
        self.assertIn("within a line", output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
