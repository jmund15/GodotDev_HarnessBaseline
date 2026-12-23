#!/usr/bin/env python3
"""Proof that a result's claims are checked in the call that hands the result over.

`dispatch_result.py consume`, `take` and `check` print each claim that is not VERIFIED before the result's own
text, exit non-zero on one, run the claim check only when the claims carry no verdict yet, and do nothing extra for
a result with no claims. Every case runs the tool's `main()` in this process over planted run folders.

Run: python3 .claude/tests/test_dispatch_claims.py
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT_DIR = HERE.parent
TMP = Path(tempfile.mkdtemp(prefix="dispatch_claims_"))
os.environ["HARNESS_HOOK_STATE_DIR"] = str(TMP / "state")
(TMP / "state").mkdir()
sys.path[:0] = [str(ROOT_DIR / "tools"), str(ROOT_DIR / "hooks")]

import dispatch_result  # noqa: E402
import post_check  # noqa: E402

RUN_ID = "wf_claims-1"
START_MS = int((time.time() - 3600) * 1000)


def claim(quote, text):
    return {"claim": text, "polarity": "supports", "evidence": [{"file": "fact.txt", "quote": quote}]}


TRUE = claim("the sky is blue", "TRUE-CLAIM the sky is blue")
FALSE = claim("the sky is green", "FALSE-CLAIM the sky is green")


def report(*claims):
    if not claims:
        return "All done, nothing to cite."
    return "Findings.\n```claims\n" + "".join(json.dumps(c) + "\n" for c in claims) + "```\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.root = self.dir / "root"
        self.root.mkdir()
        (self.root / "fact.txt").write_text("the sky is blue\n", encoding="utf-8")
        import subprocess
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.brief = self.dir / "brief.md"
        self.brief.write_text("Prose.\n```task\n{\"check\": [\"claims\"]}\n```\n", encoding="utf-8")
        stamp = START_MS / 1000 - 60
        os.utime(self.brief, (stamp, stamp))

    def tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dispatch_result.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def sidecar(self, text):
        out = self.dir / "fanout"
        out.mkdir()
        record = out / "w1.record.json"
        record.write_text(json.dumps({"label": "w1", "requestedModel": "proof-model", "effort": "low"}),
                          encoding="utf-8")
        for suffix, body in ((".journal.jsonl", '{"event": "ended", "code": 0}\n'), (".pid", "pid=1 launch=proof\n"),
                             (".out", json.dumps({"type": "result", "result": text}) + "\n")):
            Path(str(record) + suffix).write_text(body, encoding="utf-8")
        os.utime(str(record) + ".pid", (START_MS / 1000, START_MS / 1000))
        return record

    def workflow(self, text, verification=None):
        session = self.dir / "sid"
        run = session / "subagents" / "workflows" / RUN_ID
        run.mkdir(parents=True)
        events = [{"type": "launched"}, {"type": "started", "key": "k", "agentId": "a1", "label": "w1"},
                  {"type": "result", "key": "k", "agentId": "a1", "result": text}]
        (run / "journal.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        (session / "workflows").mkdir()
        host = {"runId": RUN_ID, "status": "completed",
                "result": {"verification": verification} if verification else None,
                "args": {"jobs": [{"label": "w1", "promptPath": str(self.brief)}], "spillDir": str(self.dir / "spill")},
                "workflowProgress": [{"type": "workflow_agent", "index": 1, "label": "w1", "agentId": "a1",
                                      "state": "done", "startedAt": START_MS}]}
        (session / "workflows" / (RUN_ID + ".json")).write_text(json.dumps(host), encoding="utf-8")
        return run

    def consume(self, source):
        return self.tool("consume", str(source), "--label", "w1", "--brief", str(self.brief), "--root", str(self.root))

    @staticmethod
    def no_check():
        return mock.patch.object(post_check, "main", side_effect=AssertionError("the claim check ran"))


class ConsumeOfAProcessJob(Base):
    def test_a_false_quote_is_named_before_the_result_and_fails_the_call(self):
        record = self.sidecar(report(TRUE, FALSE))
        code, out, err = self.consume(record)
        self.assertEqual(code, 1, out + err)
        self.assertIn("CLAIM UNVERIFIED", out)
        self.assertIn("FALSE-CLAIM", out)
        self.assertLess(out.index("CLAIM UNVERIFIED"), out.index("DIGEST"), "named before the claims print")
        self.assertNotIn("CLAIM VERIFIED", out)
        with self.no_check():
            again = self.consume(record)
        self.assertEqual(again[0], 1)
        self.assertIn("CLAIM UNVERIFIED", again[1])

    def test_true_quotes_pass(self):
        code, out, err = self.consume(self.sidecar(report(TRUE)))
        self.assertEqual(code, 0, out + err)
        self.assertIn("VERIFIED=1", out)
        self.assertNotIn("CLAIM UNVERIFIED", out)

    def test_the_launchers_verdicts_are_read_not_recomputed(self):
        import sidecar_completion
        record = self.sidecar(report(FALSE))
        with contextlib.redirect_stdout(io.StringIO()):
            sidecar_completion.complete_record(record, root=self.root)
        with self.no_check():
            code, out, _ = self.consume(record)
        self.assertEqual(code, 1)
        self.assertIn("CLAIM UNVERIFIED", out)

    def test_claims_the_launcher_never_saw_are_checked(self):
        """A writing job's report file holds claims its final message did not."""
        import sidecar_completion
        record = self.sidecar("See my report file.")
        with contextlib.redirect_stdout(io.StringIO()):
            sidecar_completion.complete_record(record, root=self.root)
        (record.parent / "w1.md").write_text(report(FALSE), encoding="utf-8")
        with mock.patch.object(dispatch_result, "_materialize_one",
                               return_value=("kept", record.parent / "w1.md")):
            code, out, _ = self.consume(record)
        self.assertEqual(code, 1)
        self.assertIn("CLAIM UNVERIFIED", out)

    def test_a_result_with_no_claims_costs_nothing(self):
        record = self.sidecar(report())
        self.brief.write_text("Prose.\n", encoding="utf-8")
        with self.no_check():
            _, out, _ = self.consume(record)
        self.assertNotIn("CLAIM", out)
        self.assertFalse(Path(str(record) + ".claims.json").exists())


class ConsumeOfAWorkflowRun(Base):
    def test_a_run_with_no_verdicts_is_checked_once(self):
        run = self.workflow(report(FALSE))
        code, out, err = self.consume(run)
        self.assertEqual(code, 1, out + err)
        self.assertIn("CLAIM UNVERIFIED", out)
        self.assertLess(out.index("CLAIM UNVERIFIED"), out.index("DIGEST"))
        with self.no_check():
            again = self.consume(run)
        self.assertIn("CLAIM UNVERIFIED", again[1])

    def test_the_runs_own_verdicts_are_read(self):
        run = self.workflow(report(FALSE), verification={
            "status": "fail", "counts": {"VERIFIED": 0, "UNVERIFIED": 1, "UNCHECKED": 0},
            "verdicts": {"w1#1": "UNVERIFIED"}})
        with self.no_check():
            _, out, _ = self.consume(run)
        self.assertIn("CLAIM UNVERIFIED w1#1", out)


class TakeAndCheck(Base):
    def test_take_names_a_false_quote_before_the_report(self):
        record = self.sidecar(report(FALSE))
        code, out, err = self.tool("take", str(record), "--label", "w1", "--root", str(self.root))
        self.assertEqual(code, 1, out + err)
        self.assertLess(out.index("CLAIM UNVERIFIED"), out.index("REPORT"))

    def test_check_fails_a_report_with_a_false_quote(self):
        path = self.dir / "w1.md"
        path.write_text(report(FALSE), encoding="utf-8")
        with contextlib.chdir(self.root):
            code, out, err = self.tool("check", str(path))
        self.assertEqual(code, 1, out + err)
        self.assertIn("CLAIM UNVERIFIED", out)


if __name__ == "__main__":
    unittest.main()
