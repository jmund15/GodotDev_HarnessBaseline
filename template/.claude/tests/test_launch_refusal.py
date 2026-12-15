#!/usr/bin/env python3
"""Re-runnable proof of the project's launch-refusal command: the `launch_refusal` key of
`project_subsystems/adaptation.json` names a command whose `<jobs>` word is a JSON file `{"jobs": [...]}` of the launch's
jobs. Exit 0 means no refusal; exit 1 with text on stdout is the refusal; any other end is a command that failed. The
fan-out launch refuses on the text and the preflight prints it as `preflight: unmet:`, the same call for both
(`dispatch_size.launch_refusal`). A project that declares none has no refusal and no line. The proofs plant only the
key and a stub command; the real command is proved in `test_ui_round.py`.

    python3 .claude/tests/test_launch_refusal.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
sys.path.insert(0, TOOLS)
import dispatch_size  # noqa: E402

REFUSAL = "stub round: two pieces in one job"


class Project(unittest.TestCase):
    """A planted project root: its adaptation file, a stub command, and jobs files for the launch."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        env = unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.root})
        env.start()
        self.addCleanup(env.stop)

    def declare(self, command):
        """The planted project's `launch_refusal`; None declares no key."""
        path = os.path.join(self.root, ".claude", "skills", "project_subsystems", "adaptation.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"launch_refusal": command} if command is not None else {}, fh)

    def script(self, body):
        """A stub command: it appends the labels of the jobs file it was given to `labels.txt`, then runs `body`."""
        path = os.path.join(self.root, "refusal_stub.py").replace("\\", "/")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import json, sys\n"
                     "open(%r, 'a').write(' '.join(j['label'] for j in json.load(open(sys.argv[1]))['jobs']) + '\\n')\n"
                     "%s\n" % (os.path.join(self.root, "labels.txt"), body))
        return "python3 %s <jobs>" % path

    def seen(self):
        try:
            with open(os.path.join(self.root, "labels.txt"), encoding="utf-8") as fh:
                return fh.read().split("\n")[:-1]
        except OSError:
            return []

    def job(self, label="j1"):
        path = os.path.join(self.root, label + "-brief.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("Do the work.\n")
        return {"label": label, "kind": "author", "tier": "architect", "rows": {"opus": "high"}, "promptFile": path,
                "workdir": self.root}

    def preflight(self, *jobs):
        return dispatch_size.preflight_lines({"jobs": list(jobs)}, root=self.root, session_id="s")

    def launch(self, *jobs):
        path = os.path.join(self.root, "jobs.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"jobs": list(jobs), "spillDir": os.path.join(self.root, "out")}, fh)
        done = subprocess.run([sys.executable, os.path.join(TOOLS, "sidecar_fanout.py"), path, "--dry-run"],
                              capture_output=True, text=True, encoding="utf-8", cwd=self.root,
                              env=dict(os.environ, CLAUDE_PROJECT_DIR=self.root), stdin=subprocess.DEVNULL)
        return done, done.stdout + done.stderr


def launch_lines(lines):
    return [line for line in lines if "launch refusal" in line or REFUSAL in line]


class Declared(Project):
    def test_a_refusal_text_refuses_the_launch_and_is_the_preflights_unmet_line(self):
        self.declare(self.script("print(%r); sys.exit(1)" % REFUSAL))
        job = self.job()
        self.assertIn("preflight: unmet: " + REFUSAL, self.preflight(job))
        done, text = self.launch(job)
        self.assertEqual(done.returncode, 2, text)
        self.assertIn(REFUSAL, text)

    def test_the_command_gets_the_launchs_jobs_and_the_two_callers_ask_the_same_question(self):
        self.declare(self.script("print(%r); sys.exit(1)" % REFUSAL))
        self.preflight(self.job("p1"), self.job("p2"))
        self.assertEqual(self.seen(), ["p1 p2"])
        self.launch(self.job("l1"))
        self.assertEqual(self.seen(), ["p1 p2", "l1"])

    def test_an_exit_zero_command_is_no_refusal_for_either_caller(self):
        self.declare(self.script("print('fine')"))
        job = self.job()
        lines = self.preflight(job)
        self.assertEqual(launch_lines(lines), [])
        self.assertFalse([l for l in lines if "fine" in l], lines)
        done, text = self.launch(job)
        self.assertNotEqual(done.returncode, 2, text)
        self.assertEqual(len(self.seen()), 2)


class Undeclared(Project):
    def test_a_project_with_no_declaration_has_no_refusal_no_line_and_runs_nothing(self):
        job = self.job()
        for command in (None, "", "   "):
            self.declare(command)
            self.assertEqual(launch_lines(self.preflight(job)), [])
            done, text = self.launch(job)
            self.assertNotEqual(done.returncode, 2, text)
        self.assertEqual(self.seen(), [])

    def test_the_project_command_is_not_the_importable_module(self):
        """A declared stub refuses with `ui_round` unimportable: the shared tools read the key, never the module."""
        self.declare(self.script("print(%r); sys.exit(1)" % REFUSAL))
        with unittest.mock.patch.dict(sys.modules, {"ui_round": None}):
            self.assertIn("preflight: unmet: " + REFUSAL, self.preflight(self.job()))


class Broken(Project):
    """A command that fails never reads as a pass: the preflight says `not checked`, the launch refuses."""

    def check(self, body, expect):
        command = self.script(body)
        self.declare(command)
        job = self.job()
        every = self.preflight(job)
        lines = [l for l in every if l.startswith("preflight: not checked: launch refusal")]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(command, lines[0])
        self.assertIn(expect, lines[0])
        self.assertFalse([l for l in every if l.startswith("preflight: unmet:") and command in l], every)
        done, text = self.launch(job)
        self.assertEqual(done.returncode, 2, text)
        self.assertIn(command, text)
        self.assertIn(expect, text)

    def test_a_command_that_exits_with_another_code_says_so(self):
        self.check("sys.stderr.write('boom'); sys.exit(3)", "exited 3")

    def test_an_exit_one_with_no_text_is_a_failure_not_a_refusal(self):
        self.check("sys.exit(1)", "exited 1")

    def test_a_command_that_does_not_start_says_so(self):
        self.declare("python3 'unclosed <jobs>")
        lines = self.preflight(self.job())
        self.assertTrue(any(l.startswith("preflight: not checked: launch refusal") and "did not start" in l
                            for l in lines), lines)

    def test_a_command_that_overruns_its_bound_says_so(self):
        command = self.script("import threading; threading.Event().wait()")
        self.declare(command)
        with unittest.mock.patch.object(dispatch_size, "LAUNCH_REFUSAL_TIMEOUT_S", 1):
            lines = self.preflight(self.job())
        self.assertTrue(any(l.startswith("preflight: not checked: launch refusal") and "within 1 s" in l
                            for l in lines), lines)


if __name__ == "__main__":
    unittest.main()
