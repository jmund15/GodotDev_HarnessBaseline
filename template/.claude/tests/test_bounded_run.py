#!/usr/bin/env python3
"""Re-runnable proof for hooks/_bounded_run.py: the deadline holds when a grandchild keeps the
command's output open, and a command inside its deadline returns its exit code and output.

    python3 .claude/tests/test_bounded_run.py
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _bounded_run  # noqa: E402

# A parent that starts a grandchild holding the inherited stdout, then waits on it: the shape of a
# launcher `--check` whose probes start other programs.
HOLDER = ("import subprocess, sys, time; "
          "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
          "print('started', child.pid, flush=True); time.sleep(60)")


def _alive(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = wintypes.DWORD()
        ok = k32.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))
        k32.CloseHandle(wintypes.HANDLE(handle))
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _reap(pid):
    if _alive(pid):
        if os.name == "nt":
            import subprocess
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
        else:
            os.kill(pid, 9)


class BoundedRunTests(unittest.TestCase):
    def test_a_command_inside_its_deadline_returns_code_and_output(self):
        result = _bounded_run.run_bounded(
            [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)"], timeout=30)
        self.assertEqual(7, result.returncode)
        self.assertEqual("out", result.stdout.strip())
        self.assertEqual("err", result.stderr.strip())

    @unittest.skipUnless(os.name == "nt", "the Job Object path is Windows-only")
    def test_a_failed_job_assignment_closes_the_job_handle(self):
        import subprocess
        from unittest import mock
        k32 = mock.MagicMock()
        k32.CreateJobObjectW.return_value = 4242
        k32.OpenProcess.return_value = 5151
        k32.AssignProcessToJobObject.return_value = 0
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with mock.patch("ctypes.WinDLL", return_value=k32):
                tree = _bounded_run.ProcessTree(proc)
        finally:
            proc.kill()
            proc.wait()
        self.assertIsNone(tree.job)
        closed = [call.args[0].value for call in k32.CloseHandle.call_args_list]
        self.assertIn(5151, closed, "the process handle is closed")
        self.assertIn(4242, closed, "a job the process never joined leaks its handle")

    @unittest.skipUnless(os.name == "nt", "taskkill is the Windows tree kill")
    def test_the_deadline_counts_only_the_seconds_the_command_is_not_waiting(self):
        import threading
        sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
        stop = threading.Event()
        threading.Timer(3, stop.set).start()
        result = _bounded_run.run_bounded(sleeper, timeout=1, waiting=lambda: not stop.is_set())
        self.assertTrue(stop.is_set(), "the clock stood still while it waited")
        self.assertIsNone(result.returncode, "it was stopped at the cap once it stopped waiting")
        broken = _bounded_run.run_bounded(sleeper, timeout=1, waiting=lambda: 1 / 0)
        self.assertIsNone(broken.returncode, "an unreadable wait never stops the clock")

    def test_an_exited_command_costs_no_taskkill_spawn(self):
        from unittest import mock
        real_run = _bounded_run.subprocess.run
        spawned = []

        def watch(cmd, *args, **kwargs):
            spawned.append(cmd[0])
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(_bounded_run.subprocess, "run", watch):
            result = _bounded_run.run_bounded([sys.executable, "-c", "print('done')"], timeout=30)
        self.assertEqual(0, result.returncode)
        self.assertEqual([], [name for name in spawned if "taskkill" in name], "a dead process has no tree to kill")

    @unittest.skipUnless(os.name == "nt", "the pid wait is the Windows teardown")
    def test_wait_gone_blocks_while_a_process_lives_and_returns_when_it_ends(self):
        import subprocess
        proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        try:
            self.assertEqual({proc.pid}, _bounded_run._wait_gone({proc.pid}, seconds=0.2), "it is alive until stdin closes")
            proc.stdin.close()
            self.assertEqual(set(), _bounded_run._wait_gone({proc.pid}))
        finally:
            _reap(proc.pid)
            proc.wait()

    @unittest.skipUnless(os.name == "nt", "the pid wait is the Windows teardown")
    def test_ending_a_tree_waits_on_every_pid_it_started_including_a_grandchild(self):
        import subprocess
        from unittest import mock
        proc = subprocess.Popen([sys.executable, "-c", HOLDER], stdout=subprocess.PIPE, text=True)
        grandchild = int(proc.stdout.readline().split()[1])
        waited = []
        real = _bounded_run._wait_gone
        tree = _bounded_run.ProcessTree(proc)
        try:
            with mock.patch.object(_bounded_run, "_wait_gone", lambda pids, *a: (waited.append(set(pids)), real(pids, *a))[1]):
                tree.end()
        finally:
            _reap(grandchild)
            proc.stdout.close()
        self.assertEqual(1, len(waited))
        self.assertLessEqual({proc.pid, grandchild}, waited[0], "a pid the end never waits on can still hold its cwd")
        self.assertFalse(_alive(grandchild))

    @unittest.skipUnless(os.name == "nt", "the process list is read on Windows only")
    def test_an_unreadable_process_list_is_named_and_the_tree_still_ends(self):
        import contextlib
        import io
        import subprocess
        from unittest import mock
        import _win_processes
        proc = subprocess.Popen([sys.executable, "-c", HOLDER], stdout=subprocess.PIPE, text=True)
        grandchild = int(proc.stdout.readline().split()[1])
        tree = _bounded_run.ProcessTree(proc)
        said = io.StringIO()
        try:
            with mock.patch.object(_win_processes, "listing", side_effect=OSError("planted")), \
                    contextlib.redirect_stderr(said):
                tree.end()
            self.assertIn("planted", said.getvalue(), "a failed read passed as a tree with no descendants")
            self.assertIsNotNone(proc.poll())
        finally:
            _reap(grandchild)
            proc.stdout.close()

    def test_ending_a_tree_never_terminates_a_process_that_predates_its_parent_pid(self):
        from unittest import mock
        import _win_processes
        born = {10: 500, 11: 600, 20: 100}
        ended = []
        with mock.patch.multiple(_win_processes, listing=lambda: [(10, 1, "x"), (11, 10, "x"), (20, 10, "x")],
                                 open_process=lambda pid, *a: pid, close=lambda handle: None,
                                 times=lambda handle: (born[handle], 0, 0), terminate=ended.append):
            self.assertEqual({10, 11}, _bounded_run.end_tree(10))
        self.assertEqual([10, 11], ended, "parents first, and never the stranger holding the old pid")

    @unittest.skipUnless(os.name == "nt", "the Job Object accounting is Windows-only")
    def test_processes_reports_the_job_total_including_a_grandchild_before_end(self):
        import subprocess
        proc = subprocess.Popen([sys.executable, "-c", HOLDER], stdout=subprocess.PIPE, text=True)
        tree = _bounded_run.ProcessTree(proc)
        assigned = tree.job is not None
        grandchild = None
        try:
            grandchild = int(proc.stdout.readline().split()[1])
            processes = tree.processes()
            cpu_s = tree.cpu_seconds()
        finally:
            tree.end()
            if grandchild is not None:
                _reap(grandchild)
            proc.stdout.close()
        self.assertTrue(assigned, "the job was not assigned, so nothing was counted")
        self.assertGreaterEqual(processes, 2, "the job's total excludes the parent or its grandchild")
        self.assertIsNotNone(cpu_s, "the accounting read failed")
        self.assertIsNone(tree.processes(), "a closed job has no total to read")

    def test_processes_is_none_where_there_is_no_job(self):
        import subprocess
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            if os.name == "nt":
                from unittest import mock
                k32 = mock.MagicMock()
                k32.CreateJobObjectW.return_value = 4242
                k32.OpenProcess.return_value = 5151
                k32.AssignProcessToJobObject.return_value = 0
                with mock.patch("ctypes.WinDLL", return_value=k32):
                    tree = _bounded_run.ProcessTree(proc)
            else:
                tree = _bounded_run.ProcessTree(proc)
            self.assertIsNone(tree.processes())
            self.assertIsNone(tree.cpu_seconds())
            tree.end()
        finally:
            _reap(proc.pid)
            proc.wait()

    def test_a_missing_program_raises(self):
        with self.assertRaises(OSError):
            _bounded_run.run_bounded([os.path.join("no", "such", "program")], timeout=5)


if __name__ == "__main__":
    unittest.main()
