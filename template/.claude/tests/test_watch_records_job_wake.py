#!/usr/bin/env python3
"""Re-runnable proof of the job wake lines: `watch_records.py` runs the `job_wake` command of
`project_subsystems/adaptation.json` for the run folder a job wrote into and prints its lines under the job's `DONE`
line (a sidecar or fan-out job), and prints nothing for a project that declares none or a command with no output. A
Workflow run's lines are not repeated under `DONE workflow`: the `sidecar_watch_rearm` hook carries them
(`test_sidecar_watch_rearm_job_wake.py`).

    python3 .claude/tests/test_watch_records_job_wake.py
"""
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
sys.path.insert(0, TOOLS)
import wake_digest  # noqa: E402
import watch_records  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "wake_digest")
PLANTED = "item-x: ready (job job-x)"


class Project(unittest.TestCase):
    """A planted project root with a `project_subsystems/adaptation.json`, and a run folder beside it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.run = os.path.join(self.root, "run")
        os.makedirs(self.run)
        patcher = unittest.mock.patch.object(wake_digest, "DELIVERABLE_GRACE_SEC", 0.1)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.root})
        env.start()
        self.addCleanup(env.stop)

    def declare(self, command):
        """The planted project's `job_wake`; None declares no key."""
        path = os.path.join(self.root, ".claude", "skills", "project_subsystems", "adaptation.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"job_wake": command} if command is not None else {}, fh)

    def script(self, body):
        """A stub project command; it writes the folder it was given to `args.txt` beside the root, then runs `body`."""
        path = os.path.join(self.root, "wake_stub.py").replace("\\", "/")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import sys\nopen(%r, 'a').write(sys.argv[1] + '\\n')\n%s\n" % (
                os.path.join(self.root, "args.txt"), body))
        return "python3 %s <run>" % path

    def asked(self):
        try:
            with open(os.path.join(self.root, "args.txt"), encoding="utf-8") as fh:
                return fh.read().split()
        except OSError:
            return []

    def done_unit(self, label="job-x"):
        """A finished fan-out job: its record and exit file in the run folder, which is the unit's fan-out dir."""
        record = os.path.join(self.run, label + ".record.json")
        for path, text in ((record, "{}"), (record + ".exit", "0")):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        return {"records": [(label, record)], "fanout_dir": self.run, "unresolved": []}

    def end_text(self, unit):
        lines, _live, _standing = watch_records._wake({"u": unit})
        return next(text for kind, _id, text, _trigger in lines if kind == "end")


class JobWakeLines(Project):
    def test_the_declared_command_runs_on_the_run_folder_and_its_lines_come_back_indented(self):
        self.declare(self.script("print(%r)" % PLANTED))
        self.assertEqual(watch_records.job_wake_lines(self.run), ["  " + PLANTED])
        self.assertEqual([os.path.normcase(a) for a in self.asked()], [os.path.normcase(self.run)])

    def test_a_relative_run_folder_is_the_project_roots(self):
        self.declare(self.script("print('x')"))
        watch_records.job_wake_lines(os.path.join("sub", "run"))
        self.assertEqual([os.path.normcase(a) for a in self.asked()],
                         [os.path.normcase(os.path.join(self.root, "sub", "run"))])

    def test_a_project_with_no_declaration_prints_nothing_and_runs_nothing(self):
        self.assertEqual(watch_records.job_wake_lines(self.run), [], "no adaptation file")
        for command in (None, "", "   "):
            self.declare(command)
            self.assertEqual(watch_records.job_wake_lines(self.run), [])
        self.assertEqual(self.asked(), [])

    def test_a_command_that_prints_nothing_gives_no_line(self):
        self.declare(self.script("pass"))
        self.assertEqual(watch_records.job_wake_lines(self.run), [])
        self.assertEqual(len(self.asked()), 1)

    def test_a_command_that_overruns_its_bound_says_so(self):
        self.declare(self.script("import threading; threading.Event().wait()"))
        with unittest.mock.patch.object(watch_records, "JOB_WAKE_TIMEOUT_S", 1):
            lines = watch_records.job_wake_lines(self.run)
        self.assertEqual(len(lines), 1)
        self.assertIn("within 1 s", lines[0])

    def test_a_command_that_fails_says_so_instead_of_reading_as_none_ready(self):
        self.declare(self.script("sys.stderr.write('boom'); sys.exit(3)"))
        lines = watch_records.job_wake_lines(self.run)
        self.assertEqual(len(lines), 1)
        self.assertIn("exited 3", lines[0])
        self.assertIn("boom", lines[0])

    def test_a_command_that_does_not_start_says_so(self):
        self.declare(os.path.join(self.root, "no-such-command").replace("\\", "/") + " <run>")
        self.assertIn("did not start", watch_records.job_wake_lines(self.run)[0])

    def test_a_command_that_does_not_parse_says_so(self):
        self.declare('python3 "unclosed <run>')
        self.assertIn("did not start", watch_records.job_wake_lines(self.run)[0])

    def test_an_unknown_run_folder_runs_nothing(self):
        self.declare(self.script("print('x')"))
        self.assertEqual(watch_records.job_wake_lines(None), [])
        self.assertEqual(self.asked(), [])


class SidecarEnd(Project):
    def test_a_finished_job_in_a_run_folder_with_output_carries_the_line_under_its_done(self):
        self.declare(self.script("print(%r)" % PLANTED))
        text = self.end_text(self.done_unit())
        self.assertTrue(text.startswith("DONE job-x exit=0"), text)
        self.assertIn("  " + PLANTED, text.splitlines())

    def test_a_command_with_no_output_adds_no_line(self):
        self.declare(self.script("pass"))
        text = self.end_text(self.done_unit())
        self.assertNotIn("job wake", text)
        self.assertNotIn("PUBLISH", text)

    def test_a_project_without_the_declaration_prints_the_done_digest_alone(self):
        self.declare(None)
        before = self.end_text(self.done_unit())
        self.assertEqual(before.splitlines()[0], "DONE job-x exit=0")
        self.assertNotIn("PUBLISH", before)

    def test_a_job_with_no_fan_out_dir_reads_the_folder_its_record_is_in(self):
        self.declare(self.script("print(%r)" % PLANTED))
        unit = dict(self.done_unit(), fanout_dir=None)
        self.assertIn("  " + PLANTED, self.end_text(unit).splitlines())
        self.assertEqual([os.path.normcase(a) for a in self.asked()], [os.path.normcase(self.run)])


class WorkflowEnd(Project):
    def entry(self, spill):
        """A pending Workflow entry whose run's host record is the captured one (`fixtures/wake_digest/workflow_host.json`)
        with `spill` as its args' `spillDir`."""
        session = os.path.join(self.root, "session")
        run_id = "wf_c9e94863-f44"
        os.makedirs(os.path.join(session, "subagents", "workflows", run_id), exist_ok=True)
        os.makedirs(os.path.join(session, "workflows"), exist_ok=True)
        with open(os.path.join(FIXTURES, "workflow_host.json"), encoding="utf-8") as fh:
            host = json.load(fh)
        host["args"] = {"spillDir": spill}
        with open(os.path.join(session, "workflows", run_id + ".json"), "w", encoding="utf-8") as fh:
            json.dump(host, fh)
        return {"kind": "workflow", "id": run_id, "name": "dispatch", "task_id": host["taskId"],
                "run_dir": os.path.join(session, "subagents", "workflows", run_id)}

    def test_a_workflow_return_carries_the_lines_for_the_folder_its_jobs_wrote_into(self):
        self.declare(self.script("print(%r)" % PLANTED))
        self.assertIn("  " + PLANTED, watch_records.workflow_job_wake_lines(self.entry(self.run)))
        self.assertEqual([os.path.normcase(a) for a in self.asked()], [os.path.normcase(self.run)])

    def test_the_done_workflow_text_does_not_repeat_the_wake_lines_the_hook_delivers(self):
        self.declare(self.script("print(%r)" % PLANTED))
        text = watch_records.workflow_end_text(self.entry(self.run))
        self.assertTrue(text.startswith("DONE workflow dispatch wf_c9e94863-f44 status=completed"), text)
        self.assertNotIn(PLANTED, text)

    def test_a_relative_spill_dir_is_the_project_roots(self):
        self.declare(self.script("print('x')"))
        watch_records.workflow_job_wake_lines(self.entry(".claude/scratch/runfolder"))
        self.assertEqual([os.path.normcase(a) for a in self.asked()],
                         [os.path.normcase(os.path.join(self.root, ".claude", "scratch", "runfolder"))])

    def test_a_workflow_with_no_output_or_no_declaration_adds_nothing(self):
        self.declare(self.script("pass"))
        self.assertEqual(watch_records.workflow_job_wake_lines(self.entry(self.run)), [])
        self.declare(None)
        self.assertEqual(watch_records.workflow_job_wake_lines(self.entry(self.run)), [])

    def test_a_workflow_that_names_no_spill_dir_runs_nothing(self):
        self.declare(self.script("print('x')"))
        entry = self.entry(self.run)
        host = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(entry["run_dir"]))), "workflows", entry["id"] + ".json")
        with open(host, encoding="utf-8") as fh:
            data = json.load(fh)
        del data["args"]
        with open(host, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        watch_records.workflow_job_wake_lines(entry)
        self.assertEqual(self.asked(), [])


if __name__ == "__main__":
    unittest.main()
