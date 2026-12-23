"""Proof cases for hooks/sidecar_watch_rearm.py: a completion notice carries its wake, and every other prompt is silent.

A wait's notice brings the wake its output holds. A Workflow run's notice brings the project's `job_wake` lines for the
folder the run wrote into, and names the check its claims still owe. The host record is the captured one under
`fixtures/wake_digest`; its index line is written by `job_state`.
"""
import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import ROOT, SID, JobPlant  # noqa: E402
import _hook_call  # noqa: E402
import _hook_state  # noqa: E402
import watch_records  # noqa: E402

HOOK = os.path.join(ROOT, "hooks", "sidecar_watch_rearm.py")
NOTICE = ("<task-notification><task-id>%s</task-id>%s<status>completed</status><summary>Background command \"Wait\" "
          "completed (exit code 0)</summary></task-notification>")
CLAIM = "```claims\n%s\n```" % json.dumps({"claim": "c", "polarity": "supports", "evidence": [{"file": "f.txt", "quote": "q"}]})


class ANotice(unittest.TestCase):
    def setUp(self):
        self.plant = JobPlant()
        self.plant.__enter__()
        self.addCleanup(self.plant.__exit__)
        with open(os.path.join(ROOT, "tests", "fixtures", "wake_digest", "workflow_host.json"), encoding="utf-8") as fh:
            self.host = {k: v for k, v in json.load(fh).items() if k not in ("runId", "status", "args", "result")}

    def write(self, name, text):
        path = os.path.join(self.plant.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def declare(self, body):
        """The project's `job_wake` command runs `body`; None declares none."""
        stub = self.write("wake_stub.py", body or "").replace("\\", "/")
        self.write(".claude/skills/project_subsystems/adaptation.json",
                   json.dumps({"job_wake": "python3 %s <run>" % stub} if body else {}))

    def returned(self, **host):
        return self.plant.workflow(status="completed", args={"spillDir": self.plant.out}, **dict(self.host, **host))

    def text(self, task, output=None):
        """The context the hook adds to the prompt that carries this notice."""
        prompt = NOTICE % (task, "<output-file>%s</output-file>" % output if output else "")
        code, _, err, out = _hook_call.call(HOOK, {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": prompt},
                                            env=dict(os.environ, CLAUDE_PROJECT_DIR=self.plant.root))
        self.assertEqual((code, err), (0, ""))
        return (out or {}).get("additionalContext", "")

    def test_a_workflows_notice_brings_the_projects_lines_for_its_folder(self):
        self.returned()
        for body, task, lines in (("import sys; print('ready', sys.argv[1])", "t-wf_1", True), ("print('ready')", "another", False),
                                  ("pass", "t-wf_1", False), (None, "t-wf_1", False)):
            with self.subTest(body=body, task=task):
                self.declare(body)
                self.assertEqual("ready" in self.text(task), lines)
        self.declare("import sys; print('ready', sys.argv[1])")
        self.assertIn(os.path.basename(self.plant.out), self.text("t-wf_1"))

    def test_a_returned_run_with_unchecked_claims_names_the_check(self):
        for result, named in (({}, True), ({"verification": {"status": "pass", "counts": {}, "verdicts": {}}}, False)):
            run = self.returned(result=result)
            with open(os.path.join(run, "journal.jsonl"), "w", encoding="utf-8") as fh:
                for row in ({"type": "started", "key": "k", "agentId": "a1", "label": "w1"},
                            {"type": "result", "key": "k", "agentId": "a1", "result": CLAIM}):
                    fh.write(json.dumps(row) + "\n")
            self.assertEqual("post_check.py claims --workflow-dir" in self.text("t-wf_1"), named, result)

    def test_a_waits_notice_brings_the_wake_its_output_holds(self):
        wake = "DONE seat exit=0\nRUNNING other for 153 min\nSTILL RUNNING 1"
        text = self.text("b1", self.write("w.output", "driver pid 7\n%s\n%s\n\n[exited with code 0]\n" % (watch_records.WAKE_HEAD, wake)))
        self.assertIn(wake, text)
        self.assertNotIn("driver pid", text)
        self.assertEqual(self.text("b1", self.write("plain.output", "12 passed\n")), "")
        self.assertEqual(self.text("b1", os.path.join(self.plant.root, "absent.output")), "")

    def test_a_wake_too_long_for_one_hook_value_says_where_to_read_on(self):
        path = self.write("w.output", "".join("DONE seat%d exit=0\n" % n for n in range(2000)) + "STILL RUNNING 0\n")
        text = self.text("b1", path)
        self.assertLessEqual(len(text), watch_records.HOOK_TEXT_CAP)
        self.assertIn(path, text)
        self.assertIn("DONE seat0 exit=0", text)

    def test_any_prompt_ends_the_cover_of_a_wake_on_its_way(self):
        watch_records.mark_inflight()
        self.assertTrue(_hook_state.read_json_salvage(_hook_state.state_path(SID)).get(watch_records.INFLIGHT_KEY))
        self.text("none")
        self.assertFalse(_hook_state.read_json_salvage(_hook_state.state_path(SID)).get(watch_records.INFLIGHT_KEY))


if __name__ == "__main__":
    unittest.main()
