#!/usr/bin/env python3
"""Executed J8 authority/recovery cases; no destructive cleanup or model calls."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

CLAUDE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CLAUDE / "tools"), str(CLAUDE / "hooks")]
import triage
import overnight_ask_guard as overnight
import denial_coach

TRAILER = "Triage: reach=local design=settled grounding=verified oracle=gate size=one-context"
Q = ("**Q1 — Which option? Options: A or B. Park: owner-domain — owner preference. "
     "Recommendation: A{suffix}. Default: nothing merged.")


class Conformance(unittest.TestCase):
    def test_rv6_optional_trailer(self):
        fields, error = triage.parse_trailer(TRAILER)
        self.assertIsNone(error)
        self.assertNotIn("reversibility", fields)
        self.assertEqual(triage.parse_trailer(TRAILER + " reversibility=residue")[0]["reversibility"], "residue")
        for extra in (" reversibility=invalid", " reach=shared", " surprise=clean"):
            self.assertIsNotNone(triage.parse_trailer(TRAILER + extra)[1])
        for key in ("reach", "design", "grounding", "oracle", "size"):
            incomplete = " ".join(t for t in TRAILER.split() if not t.startswith(key + "="))
            self.assertIsNotNone(triage.parse_trailer(incomplete)[1])

    def test_v25_only_off_or_review_disarms(self):
        for text in ("/overnight", "/overnight   ",
                     "<command-message>overnight</command-message>\n<command-name>/overnight</command-name>"):
            self.assertIsNone(overnight._owner_body(text), text)
        for text in ("/overnight a new goal", "/overnight\nnew goal",
                     "<command-message>overnight</command-message>\n<command-name>/overnight</command-name>\n<command-args>new goal</command-args>"):
            self.assertIsNotNone(overnight._owner_body(text), text)

        def armed_after(text):
            with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "j8"}):
                with contextlib.redirect_stdout(io.StringIO()):
                    overnight.arm("old goal", root)
                    overnight.owner_return({"session_id": "j8", "cwd": root, "prompt": text})
                return overnight.armed(root, "j8")
        # overnight.md Owner stop: only `/overnight off` or `/overnight_review` ends the run; any other owner
        # message, a new goal included, leaves it armed.
        for text in ("/overnight a new goal", "/overnight\nnew goal",
                     "<command-message>overnight</command-message>\n<command-name>/overnight</command-name>\n<command-args>new goal</command-args>"):
            self.assertTrue(armed_after(text), text)
        for text in ("/overnight off", "/overnight_review",
                     "<command-message>overnight</command-message>\n<command-name>/overnight</command-name>\n<command-args>off</command-args>",
                     "<command-name>/overnight_review</command-name>\n<command-args>notes</command-args>"):
            self.assertFalse(armed_after(text), text)
        self.assertIsNone(overnight._owner_body('<agent-message>/overnight new goal</agent-message>'))

    def test_rv4_default_independent(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "j8"}):
            with contextlib.redirect_stdout(io.StringIO()):
                overnight.arm("goal", root)
            doc = Path(root, "close-j8.md")
            # overnight.md §Step 2: an open Q row carries the `Evidence:` line a VERIFIED check settled.
            Path(root, "settled.txt").write_text("the check settled it", encoding="utf-8")
            evidence = 'Evidence: {"file": "settled.txt", "quote": "the check settled it"}'
            def write(row):
                doc.write_text("## Outcome\nNext session: USD · model\n## Decisions for you\n" + row + "\n" + evidence +
                               "\n## Left undone\n- None.\n", encoding="utf-8")
            for suffix in ("", ". Reversibility: residue"):
                write(Q.format(suffix=suffix))
                with contextlib.redirect_stdout(io.StringIO()):
                    overnight.validate_close(doc, root)
                self.assertEqual(len(overnight.open_questions(root)["open"]), 1)
            for row in (Q.format(suffix=". Reversibility: invalid"),
                        Q.format(suffix="").replace(". Default: nothing merged", ""),
                        Q.format(suffix=". Reversibility: clean").replace(". Default: nothing merged", "")):
                write(row)
                with self.assertRaises(ValueError):
                    overnight.validate_close(doc, root)
                found = overnight.open_questions(root)
                self.assertEqual(len(found["open"]) + len(found["malformed"]), 1)
                self.assertEqual(overnight.archive_closed(root, root)["archived"], [])

    def test_rv7_denial_command_and_authority(self):
        state = {}
        def update(_path, mutate):
            return state, mutate(state)
        commands = ["python3 .claude/tests/test_triage.py", "python3 .claude/tests/test_citers.py"]
        with patch.object(denial_coach, "update_json_locked", update), patch.object(denial_coach, "_overnight_armed", return_value=True):
            for command in commands:
                denial_coach._record({"session_id": "j8", "tool_name": "Bash", "tool_input": {"command": command},
                                      "reason": "[Security Test Removal] denied"})
            out = denial_coach._coach({"session_id": "j8"})
        self.assertEqual(out["decision"], "block")
        self.assertIn("Step 2", out["reason"])
        self.assertNotIn("Park: irreversible", out["reason"])
        for command in commands:
            self.assertIn(command, out["reason"])
        self.assertNotIn(denial_coach.KEY, state)


if __name__ == "__main__":
    unittest.main(verbosity=2)
