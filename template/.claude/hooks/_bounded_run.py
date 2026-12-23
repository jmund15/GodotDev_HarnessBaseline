"""
Library (not a hook): run a command under a deadline that actually holds.

`subprocess.run(..., capture_output=True, timeout=N)` does not bound a command whose children outlive
it: on timeout it kills the direct child, then waits for end-of-file on pipes a grandchild still holds,
so a launcher script whose probes start other programs overruns its timeout by as long as they run.
Here output goes to files, never pipes, and when the call returns (in time or not) every process
the command started ends with it (a Windows Job Object with kill-on-close; a POSIX process group).

  run_bounded(cmd, timeout, cwd=None, env=None, waiting=None)
      -> SimpleNamespace(returncode, stdout, stderr); returncode None when the deadline passed. `waiting`, a
         callable, says whether the command is blocked on something outside it (a queue it joined); the seconds it
         answers true for do not count toward `timeout`.
  ProcessTree(proc).end()   ends a Popen and every process it started, and returns only once each is gone: on
                            Windows a terminated process still holds its cwd and handles until its teardown
                            finishes, so a caller that removes the command's directory right after must wait for
                            the pid to end, not for the kill call to return.
  detach_options(env=None)  Popen keywords for a worker that outlives the hook that starts it: its console shape
                            and its environment (`job_env(env)`, carrying the REAP_JOB_ID launch_scan.py's `end-seat` reads).
  start_outside_tree(cmd, log, env=None)
                            Starts `cmd` as such a worker that a stop of the caller's process tree does not reach either,
                            its output in the open file `log`; returns an `Outside` (`pid`, `poll()`).
  end_tree(pid)              Windows: ends `pid` and every process it started; returns their pids.
"""

import os
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _win_processes  # noqa: E402

__all__ = ["run_bounded", "ProcessTree", "detach_options", "start_outside_tree", "end_tree"]

CLEANUP_SECONDS = 10  # the most `end()` spends on each pid's final wait


def detach_options(env=None):
    """Windows: a hidden console the worker's children share; DETACHED_PROCESS (console-less) makes each
    child allocate its own through the default terminal (test_hook_detach_console). POSIX: its own session.
    `env` is the worker's base environment (default: this process's); the result carries it with a job id."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP, "env": job_env(env)}
    return {"start_new_session": True, "env": job_env(env)}


class Outside:
    """A worker that is no child of this process: its pid, and `poll()` (None while it runs, else its exit code, 1 where
    the system keeps that code for the parent alone)."""

    def __init__(self, pid):
        self.pid, self.code = pid, None
        self.handle = _win_processes.open_process(pid) if os.name == "nt" else None

    def poll(self):
        if self.code is None:
            if os.name == "nt":
                self.code = _win_processes.exit_code(self.handle) if self.handle else 1
            else:
                try:
                    os.kill(self.pid, 0)
                except OSError:
                    self.code = 1
        return self.code


def start_outside_tree(cmd, log, env=None):
    """A tree stop (the client's, for a background shell) follows live parents down, and a detached worker still has
    one: its starter. So a relay starts the worker and exits, and no live process above it leads there."""
    relay = subprocess.run([sys.executable, os.path.abspath(__file__), *cmd], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=log, env=job_env(env))
    if relay.returncode:
        raise OSError("the relay that starts %s exited %d (its output is in the worker's log)" % (cmd[:2], relay.returncode))
    return Outside(int(relay.stdout))


def job_env(env=None):
    """A detached worker's environment carrying REAP_JOB_ID: every process it starts, detached ones included,
    inherits it, so launch_scan.py's `end-seat` tells a job the seat detached on purpose from the seat's own processes. A
    worker started inside a job keeps that job's id, so nested detached work counts toward its root."""
    import uuid
    env = dict(os.environ if env is None else env)
    env.setdefault("REAP_JOB_ID", "job-" + uuid.uuid4().hex[:12])
    return env


class ProcessTree:
    """Every process a command starts, ended together. Windows: a Job Object with kill-on-close;
    POSIX: the command's own session. On Windows the process joins the job only after Popen returns,
    so a grandchild it starts before that assignment stays outside the job; `end()` ends it through the root's process tree (`end_tree`)."""

    def __init__(self, proc):
        self.proc, self.job = proc, None
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.OpenProcess.restype = wintypes.HANDLE
            job = k32.CreateJobObjectW(None, None)

            class _Limits(ctypes.Structure):
                _fields_ = [("a", ctypes.c_int64 * 2), ("LimitFlags", wintypes.DWORD),
                            ("b", ctypes.c_size_t * 2), ("c", wintypes.DWORD), ("d", ctypes.c_size_t),
                            ("e", wintypes.DWORD), ("f", wintypes.DWORD), ("io", ctypes.c_uint64 * 6),
                            ("g", ctypes.c_size_t * 4)]
            limits = _Limits()
            limits.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(limits), ctypes.sizeof(limits))
            handle = k32.OpenProcess(0x0001 | 0x0100, False, proc.pid)  # TERMINATE | SET_QUOTA
            if job and handle and k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle)):
                self.job = (k32, wintypes.HANDLE(job))
            if handle:
                k32.CloseHandle(wintypes.HANDLE(handle))
            if job and self.job is None:
                k32.CloseHandle(wintypes.HANDLE(job))

    def _accounting(self):
        """The job's class-1 accounting box while the job is open, else None."""
        if not self.job:
            return None
        import ctypes
        from ctypes import wintypes
        k32, job = self.job

        class _Accounting(ctypes.Structure):
            _fields_ = [("user", ctypes.c_longlong), ("kernel", ctypes.c_longlong), ("period_user", ctypes.c_longlong),
                        ("period_kernel", ctypes.c_longlong), ("faults", wintypes.DWORD), ("total", wintypes.DWORD),
                        ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]
        box = _Accounting()
        if not k32.QueryInformationJobObject(job, 1, ctypes.byref(box), ctypes.sizeof(box), None):
            return None
        return box

    def cpu_seconds(self):
        """The CPU seconds (user plus kernel) every process of the tree has used, exited ones included, or None where
        the tree has no job (POSIX, or an assignment that failed). Read before `end()`, which closes the job."""
        box = self._accounting()
        return None if box is None else (box.user + box.kernel) / 1e7

    def processes(self):
        """The job's cumulative process total, exited ones included, or None where the tree has no job (POSIX, or
        an assignment that failed) or the accounting cannot be read. Read before `end()`, which closes the job."""
        box = self._accounting()
        return None if box is None else int(box.total)

    def release(self):
        """Close the job without ending what is in it: the kill-on-close limit is for a holder that dies."""
        if not self.job:
            return
        import ctypes
        from ctypes import wintypes
        k32, job = self.job
        limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, every limit off
        if k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            k32.CloseHandle(job)
            self.job = None

    def end(self):
        gone = {self.proc.pid}
        if os.name == "nt" and self.proc.poll() is None:
            # Before the job termination: a grandchild started through Git Bash escapes the job object.
            gone |= end_tree(self.proc.pid)
        if self.job:
            k32, job = self.job
            gone |= _job_pids(k32, job)
            k32.TerminateJobObject(job, 1)
            k32.CloseHandle(job)
            self.job = None
        elif os.name != "nt":
            try:
                os.killpg(self.proc.pid, 9)
            except OSError:
                pass
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=CLEANUP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        if os.name == "nt":
            _wait_gone(gone)


def _job_pids(k32, job):
    """The pids the job holds now (up to 256)."""
    import ctypes
    from ctypes import wintypes

    class _PidList(ctypes.Structure):
        _fields_ = [("assigned", wintypes.DWORD), ("listed", wintypes.DWORD), ("pids", ctypes.c_size_t * 256)]
    box = _PidList()
    if not k32.QueryInformationJobObject(job, 3, ctypes.byref(box), ctypes.sizeof(box), None) and not box.listed:
        return set()
    return set(box.pids[:box.listed])


def end_tree(root_pid):
    """Windows: terminate `root_pid` and every process it started (`_win_processes.tree`), joined a job or not,
    parents first; returns their pids. Never `taskkill /T`, which follows parent pids without asking whether one was
    reused. An unreadable table is named on stderr and yields none: the caller still ends the root and its job."""
    try:
        with _win_processes.tree(root_pid, _win_processes.QUERY_LIMITED | _win_processes.TERMINATE) as members:
            for handle in members.values():
                _win_processes.terminate(handle)
            return set(members)
    except OSError as exc:
        print("_bounded_run: process list unreadable (%s); only pid %d and its job are ended" % (exc, root_pid),
              file=sys.stderr)
        return set()


def _wait_gone(pids, seconds=CLEANUP_SECONDS):
    """Windows: block until every pid has ended (its process object signals) or `seconds` pass per pid.
    Returns the pids still running."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    running = set()
    for pid in pids:
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE; absent pid: nothing to wait for
        if not handle:
            continue
        if k32.WaitForSingleObject(wintypes.HANDLE(handle), int(seconds * 1000)) != 0:
            running.add(pid)
        k32.CloseHandle(wintypes.HANDLE(handle))
    return running


def _read(fh):
    fh.seek(0)
    return fh.read().decode("utf-8", "replace")


WAIT_POLL_SECONDS = 0.5


def _wait_counting_runs(proc, timeout, waiting):
    """`proc`'s return code, or None once it has run `timeout` seconds not counting those `waiting()` answered true for.
    A `waiting` that raises answers false: an unreadable wait never stops the clock."""
    spent, last = 0.0, time.monotonic()
    while True:
        try:
            return proc.wait(timeout=WAIT_POLL_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        now = time.monotonic()
        try:
            stopped = bool(waiting())
        except Exception:
            stopped = False
        if not stopped:
            spent += now - last
        last = now
        if spent >= timeout:
            return None


def run_bounded(cmd, timeout, cwd=None, env=None, waiting=None):
    """Run `cmd` for at most `timeout` seconds (those `waiting` reports it blocked do not count), plus a cleanup
    bounded by CLEANUP_SECONDS per step; its whole process tree ends by then. Raises what Popen
    raises when the command cannot start (FileNotFoundError, OSError)."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=out, stderr=err, stdin=subprocess.DEVNULL, cwd=cwd, env=env,
                                start_new_session=(os.name != "nt"))
        tree = ProcessTree(proc)
        try:
            returncode = proc.wait(timeout=timeout) if waiting is None else _wait_counting_runs(proc, timeout, waiting)
        except subprocess.TimeoutExpired:
            returncode = None
        finally:
            tree.end()
        return SimpleNamespace(returncode=returncode, stdout=_read(out), stderr=_read(err))


if __name__ == "__main__":  # the relay of `start_outside_tree`: its stderr is the worker's log
    print(subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=subprocess.STDOUT,
                           close_fds=True, **detach_options()).pid)
