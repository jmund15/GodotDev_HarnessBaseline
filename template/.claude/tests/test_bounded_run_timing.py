#!/usr/bin/env python3
"""The deadline cases of the `hooks/_bounded_run.py` proof: a deadline the case sets ends the whole tree.
Each case asserts the timeout decision and orders events by a marker a planted child writes at its own
end, never by a measured elapsed time; the rest of the proof is `test_bounded_run.py`.

    python3 .claude/tests/test_bounded_run_timing.py
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_bounded_run import _alive, _bounded_run, _reap

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from _proof_runner import attempt as _attempt  # noqa: E402


def _holder(ended):
    """A child that starts a grandchild, prints its pid and holds. The grandchild writes `ended` only if it
    reaches its own end, so the marker's absence orders the deadline before that end."""
    grand = "import time; time.sleep(60); open(%r, 'w').close()" % ended.as_posix()
    return ("import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', %r])\n"
            "print('started', child.pid, flush=True)\ntime.sleep(60)\n" % grand)


def _wait_dead(pid):
    for _ in range(100):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


class BoundedRunTimingTests(unittest.TestCase):
    def test_a_timed_out_command_still_reports_its_usage_and_times_out(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out = os.path.join(tmp, "out.txt")
            usage = {}
            returncode, _text = _attempt._run_child(
                [sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), 1, out, usage=usage)
        self.assertIsNone(returncode, "a child past its deadline must still return None")
        if os.name == "nt":
            self.assertGreaterEqual(usage.get("processes") or 0, 1, usage)
            self.assertIsNotNone(usage.get("cpu_s"), usage)
        else:
            self.assertEqual({"processes": None, "cpu_s": None}, usage)

    def test_deadline_holds_when_a_grandchild_holds_the_output(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ended = Path(tmp) / "grandchild.ended"
            result = _bounded_run.run_bounded([sys.executable, "-c", _holder(ended)], timeout=3)
            self.assertIsNone(result.returncode, "the timeout path did not run")
            self.assertIn("started", result.stdout)
            self.assertFalse(ended.exists(), "the run waited for the grandchild's own end")
            grandchild = int(result.stdout.split()[1])
            try:
                self.assertTrue(_wait_dead(grandchild), "the deadline left the grandchild running")
            finally:
                _reap(grandchild)

    def test_a_git_bash_grandchild_does_not_outlive_the_trees_end(self):
        # A check run through Git Bash: its grandchild escapes the Job Object unless the tree is taskkill'd first.
        # The spawner prints only once its grandchild wrote its pid, so the end always finds the grandchild running.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import sidecar_launch
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ended = Path(tmp) / "grandchild.ended"
            pid_file = Path(tmp) / "grandchild.pid"
            grand = Path(tmp) / "grand.py"
            grand.write_text("import os, time\nopen(%r, 'w').write(str(os.getpid()))\nos.replace(%r, %r)\n"
                             "time.sleep(60)\nopen(%r, 'w').close()\n"
                             % (pid_file.as_posix() + ".tmp", pid_file.as_posix() + ".tmp", pid_file.as_posix(),
                                ended.as_posix()), encoding="utf-8")
            spawner = Path(tmp) / "spawn.py"
            spawner.write_text("import os, subprocess, sys, time\n"
                               "subprocess.Popen([sys.executable, %r])\n"
                               "while not os.path.exists(%r):\n    time.sleep(0.05)\n"
                               "print('held', flush=True)\ntime.sleep(60)\n"
                               % (grand.as_posix(), pid_file.as_posix()), encoding="utf-8")
            # The session is what `ProcessTree` ends on POSIX, as `run_bounded` starts its command.
            proc = subprocess.Popen([sidecar_launch.git_bash(), "-c", 'python3 "%s"' % spawner.as_posix()],
                                    stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                                    start_new_session=(os.name != "nt"))
            tree = _bounded_run.ProcessTree(proc)
            try:
                held = proc.stdout.readline().strip()
            finally:
                tree.end()
                proc.stdout.close()
            self.assertEqual("held", held, "the spawner never saw its grandchild start")
            grandchild = int(pid_file.read_text())
            try:
                self.assertTrue(_wait_dead(grandchild), "a Git Bash grandchild outlived the tree's end")
                self.assertFalse(ended.exists(), "a Git Bash grandchild reached its own end")
            finally:
                _reap(grandchild)

    def test_the_dispatch_preflight_refuses_at_its_deadline(self):
        # sidecar_dispatch_context runs `<launcher> --check` inside the PreToolUse dispatcher, whose own
        # timeout kills the whole hook: a check that overruns its deadline takes every guard with it.
        import sidecar_dispatch_context as sdc
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            scripts = Path(tmp) / ".claude" / "scripts"
            scripts.mkdir(parents=True)
            ended = Path(tmp) / "grandchild.ended"
            holder = Path(tmp) / "holder.py"
            holder.write_text(_holder(ended), encoding="utf-8")
            (scripts / "hung_sidecar.sh").write_text(
                '"%s" "%s"\n' % (Path(sys.executable).as_posix(), holder.as_posix()), encoding="utf-8")
            real = sdc.PREFLIGHT_TIMEOUT
            sdc.PREFLIGHT_TIMEOUT = 3
            try:
                state, refusal = sdc.run_preflight("bash .claude/scripts/hung_sidecar.sh -m x", tmp)
            finally:
                sdc.PREFLIGHT_TIMEOUT = real
            waited_out = ended.exists()
        self.assertEqual("refused", state, refusal)
        self.assertIn("timed out", refusal or "")
        self.assertFalse(waited_out, "the preflight waited for its check's grandchild to end on its own")

    def test_a_launch_preflight_waits_past_the_hook_deadline(self):
        # A launcher's own launch (a fan-out job, a study ruler) runs its --check outside any PreToolUse budget: a
        # check slower than the hook's deadline under load is a slow answer, never a refusal that fails the job.
        import sidecar_dispatch_context as sdc
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            scripts = Path(tmp) / ".claude" / "scripts"
            scripts.mkdir(parents=True)
            (scripts / "slow_sidecar.sh").write_text('sleep 3\necho OK\n', encoding="utf-8")
            real = sdc.PREFLIGHT_TIMEOUT
            sdc.PREFLIGHT_TIMEOUT = 1
            try:
                hook_state, _ = sdc.run_preflight("bash .claude/scripts/slow_sidecar.sh -m x", tmp)
                launch_state, refusal, _code = sdc.launch_preflight("bash .claude/scripts/slow_sidecar.sh -m x", tmp)
            finally:
                sdc.PREFLIGHT_TIMEOUT = real
        self.assertEqual("refused", hook_state, "the planted check no longer outlasts the hook deadline")
        self.assertEqual("passed", launch_state, refusal)


if __name__ == "__main__":
    unittest.main()
