#!/usr/bin/env python3
"""Proof cases for `watch_records.job_wake_lines`: the `job_wake` command of `project_subsystems/adaptation.json` runs for
the run folder a job wrote into and its lines come back; a command that fails says so. Where the lines print is
`test_watch_records.py`'s (a sidecar's end) and `test_sidecar_watch_rearm_job_wake.py`'s (a Workflow's notice).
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
import watch_records  # noqa: E402

PLANTED = "item-x: ready (job job-x)"


class Project(unittest.TestCase):
    """A planted project root with a `project_subsystems/adaptation.json`, and a run folder beside it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.run = os.path.join(self.root, "run")
        os.makedirs(self.run)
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


if __name__ == "__main__":
    unittest.main()
