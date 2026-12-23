"""Proof cases for tools/wake_digest.py: what a wake says under the line of a job that ended.

The jobs are planted by the launcher's own writers (`_job_plant.py`); the claims file and the Workflow host record under
`fixtures/wake_digest` are trimmed captures.
"""
import json
import os
import shutil
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import ROOT, SID, JobPlant  # noqa: E402
import wake_digest  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "wake_digest")


class AnEndedJob(unittest.TestCase):
    def setUp(self):
        self.plant = JobPlant()
        self.plant.__enter__()
        self.addCleanup(self.plant.__exit__)

    def write(self, name, text):
        path = os.path.join(self.plant.out, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def ended(self, label="a", **job):
        self.plant.fanout({"label": label, **job})
        self.plant.start(label)
        self.plant.end(label)

    def lines(self, label="a"):
        return wake_digest.job_lines(self.plant.job(label))

    def test_the_claims_file_gives_the_result_the_verdict_and_the_report(self):
        with open(os.path.join(FIX, "sidecar.claims.json"), encoding="utf-8") as fh:
            claims = json.load(fh)
        self.plant.direct("a")
        self.plant.start("a")
        self.plant.end("a")
        shutil.copy(os.path.join(FIX, "sidecar.claims.json"), self.plant.record("a") + ".claims.json")
        result, verdict, report = self.lines()
        self.assertIn(claims["result"].split()[0], result)
        self.assertLessEqual(len(result), wake_digest.HEAD_CHARS + 40)
        for part in (claims["verification"]["status"], "VERIFIED %d" % claims["verification"]["counts"]["VERIFIED"]):
            self.assertIn(part, verdict)
        self.assertTrue(report.endswith(self.plant.record("a") + ".claims.json"), report)

    def test_no_claims_file_is_unchecked_and_never_a_pass(self):
        self.ended()
        result, verdict = self.lines()
        self.assertIn("none", result)
        self.assertIn("UNCHECKED", verdict)

    def test_a_fanout_jobs_report_is_the_file_this_attempt_wrote(self):
        self.ended("a+b")
        report = self.write("a_b.md", "MERGED-SEAT\n")
        self.assertIn("MERGED-SEAT", self.lines("a+b")[0])
        self.assertIn(report, "\n".join(self.lines("a+b")))
        os.utime(report, (1, 1))
        self.assertIn("none", self.lines("a+b")[0], "an earlier attempt's report is not this one's")

    def test_a_job_with_its_own_checkout_names_the_call_that_takes_its_work(self):
        self.ended(workdir=self.plant.root)
        self.assertIn("dispatch_result.py take %s --label a" % self.plant.out, "\n".join(self.lines()))

    def test_an_amendment_the_job_never_read_is_named(self):
        rows = {  # name: (an amendment, a brief in the launch, the read worked, named)
            "its read failed": (True, True, False, True), "read": (True, True, True, False),
            "no brief": (True, False, False, False), "no amendment": (False, True, False, False)}
        for name, (amend, brief_given, read_ok, named) in rows.items():
            with self.subTest(name):
                brief = self.write("%s.brief.md" % name[:4], "brief\n")
                if amend:
                    self.write(os.path.basename(brief) + ".amend.md", "amendment\n")
                self.ended(**({"brief": brief} if brief_given else {}))
                self.write("a.record.json", json.dumps({"label": "a"}))
                self.write("a.out.json", "".join(json.dumps(row) + "\n" for row in (
                    {"type": "assistant", "message": {"content": [
                        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": brief + ".amend.md"}}]}},
                    {"type": "user", "message": {"content": [
                        {"type": "tool_result", "tool_use_id": "t1", "is_error": not read_ok, "content": "x"}]}},
                    {"type": "result", "result": "done"})))
                self.assertEqual("AMEND UNREAD" in "\n".join(self.lines()), named)


if __name__ == "__main__":
    unittest.main()
