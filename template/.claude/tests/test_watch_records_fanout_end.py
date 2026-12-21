"""A fan-out job's end and a refused call's leftover entry reach the session watcher truthfully.

Cut from the captured session 00000000 (2026-10-25): its hook state, ledger row and fan-out directories, with
paths, labels and times moved into a planted session.

  * A fan-out call was refused by `--detach`'s doctrine check and re-issued twelve seconds later. The refused
    call's pending entry never allocated a record, so the watcher woke the session with `UNRESOLVED <label>`
    for a job that was running under the second call's entry.
  * Another fan-out's launcher exited 2 five seconds after its call. The Stop hook consumed its pending entry
    (telling the user, not the model), so a watcher armed afterwards had no entry and printed nothing; the
    spend ledger's `ended-before-result` row was the only trace.

    python3 .claude/tests/test_watch_records_fanout_end.py
"""
import ctypes
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
sys.path.insert(0, TOOLS)
import _hook_state  # noqa: E402
import wake_digest  # noqa: E402
# The child's sitecustomize sets the same; the real grace is test_wake_digest.py's.
wake_digest.DELIVERABLE_GRACE_SEC = 0
import model_registry  # noqa: E402
# The transcript lookup walks every login's projects dir: the planted home holds an empty `.claude`, and the
# session's own login (the planted one) is the only provider login here.
model_registry.login_dirs = lambda data=None: [os.environ["CLAUDE_CONFIG_DIR"]]
SID = "00000000-0000-4000-8000-000000000380"
LIVE, ENDED = "derive-live", "derive-ended"
LAUNCH = "72abcd6d-439f-45d1-9d5a-aeebb937980e"
ENDED_REASON = "the launcher exited 2 before a result"
# A hang bound, never a wait: silence cases wait for two polls and exits wait for the process.
HANG_BOUND = 120


def stamp(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def alive():
    """A process line the watcher reads as live: this test process, stamped now (a stamp earlier than the process's
    creation reads as a reused PID). The stamp is taken at the call, not at import: a VM wall clock that steps forward
    after the stamp moves the creation time the watcher derives, and an import-time stamp loses to that step late in the run."""
    return "%s %spid=%d" % (stamp(time.time()), "winpid=%d " % os.getpid() if os.name == "nt" else "", os.getpid())


class Session:
    """A planted login (`<config>/projects/p/<SID>.jsonl`), an empty hook state, a ledger and a fan-out directory."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="wr_fanout_end_")
        self.config = os.path.join(self.root, "config")
        project = os.path.join(self.config, "projects", "p")
        self.state = os.path.join(self.root, "state")
        self.ledger_path = os.path.join(self.root, "ledger.jsonl")
        self.dir = os.path.join(self.root, "fanout")
        for path in (project, self.state, self.dir):
            os.makedirs(path)
        with open(os.path.join(project, SID + ".jsonl"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"timestamp": stamp(time.time() - 3600)}) + "\n")
        self.now = time.time()
        # wake_digest waits DELIVERABLE_GRACE_SEC (3 s) for a fan-out deliverable before it reads none, and
        # sidecar_lines builds every DONE job's lines on every poll: a held job's line paid that wait on every
        # poll and a wake paid it per ended job (the proof ran 140 s against a 16.8 s record; at 0.2 s it still
        # paid per poll). test_wake_digest.py owns the grace; each watcher starts with it at 0 s (a sitecustomize
        # behind the read recorder).
        self.plant = os.path.join(self.root, "plant")
        os.makedirs(self.plant)
        with open(os.path.join(self.plant, "sitecustomize.py"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import sys\nsys.path.append(%r)\ntry:\n    import wake_digest\n    wake_digest.DELIVERABLE_GRACE_SEC = 0\n"
                     "except Exception:\n    pass\n" % os.path.abspath(TOOLS))
        recorder = os.environ.get("HARNESS_READ_RECORDER") if os.environ.get("HARNESS_READ_LOG") else None
        rest = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p != recorder]
        self.pythonpath = os.pathsep.join(([recorder] if recorder else []) + [self.plant] + rest)
        # The watcher reads machine state outside this session: the home login stores (the closing UNRATED line
        # and a transcript lookup walk them), the bench plugin's live roster logs, the task record store behind
        # UNRATED, and the metrics archive under CLAUDE_PROJECT_DIR. Plant each under this session's root.
        self.home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(self.home, ".claude", "projects"))

    def record(self, label):
        return os.path.join(self.dir, label + ".record.json")

    def entry(self, label, issued, record=None, **extra):
        """A pending fan-out entry as the launch hook registers it (the captured entry's keys)."""
        entry = {"kind": "sidecar", "id": "%s:%s:toolu_%d" % (self.dir, label, int(issued)), "record": record,
                 "fanout_dir": self.dir, "task_id": None, "launched_at": issued + 7.0,
                 "jobs": [{"label": label, "model": "alias-a", "effort": "high", "launcher": "anthropic",
                           "record": record, "fanout_dir": None, "kind": "sidecar"}],
                 "call": "toolu_%d" % int(issued), "writes": False, "issued_at": issued}
        entry.update(extra)
        return entry

    def inventory(self, name, label, written, with_process=True, brief=None):
        """The fan-out inventory the driver writes once, listing the job's record (the captured one, trimmed)."""
        path = os.path.join(self.dir, "fanout-%s.inventory.json" % name)
        body = {"schemaVersion": 1, "fanoutId": name, "parentSessionId": SID, "afterSeats": False,
                "jobs": [{"label": label, "launchId": LAUNCH, "recordPath": self.record(label),
                          "launcher": "anthropic", "workdir": self.root}]}
        if brief:
            body["jobs"][0]["brief"] = brief
        if with_process:
            body["fanoutProcess"] = alive()
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(body, fh)
        os.utime(path, (written, written))
        return path

    def running(self, label, launched):
        """A launched, unfinished job: the 0-byte record the launcher allocates and a `.pid` whose last line is live."""
        record = self.record(label)
        open(record, "w").close()
        with open(record + ".pid", "w", encoding="utf-8") as fh:
            fh.write("%s launch=%s winpid=0 pid=0\n%s launch=%s %s\n" % (
                stamp(launched), LAUNCH, stamp(time.time()), LAUNCH, alive().split(" ", 1)[1]))
        return record

    def ended(self, label, code, with_json=False):
        record = self.record(label)
        with open(record + ".exit", "w", encoding="utf-8") as fh:
            fh.write(str(code))
        if with_json:
            with open(record, "w", encoding="utf-8") as fh:
                json.dump({"label": label, "exitCode": code}, fh)
        return record

    def pending(self, entries):
        """Replace only the pending list, as the Stop hook does: the watcher's acknowledgments stay."""
        _hook_state.update_json_locked(os.path.join(self.state, SID[:8] + ".json"),
                                       lambda state: state.__setitem__("dispatch_table_pending", entries))

    def ledger(self, *rows):
        with open(self.ledger_path, "w", encoding="utf-8", newline="\n") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")

    def finish_row(self, label, at, outcome="ended-before-result", code=2, session=SID):
        return {"timestamp": stamp(at), "parentSessionId": session, "label": label, "transport": "anthropic",
                "exitCode": code, "outcome": outcome, "reason": ENDED_REASON, "costUSD": 0}

    def watch(self, extra_env=None, live=False):
        """Arm a session watcher: in process (`InProcessWatcher`), or as the real child process when `live`."""
        env = dict(os.environ, CLAUDE_CODE_SESSION_ID=SID, CLAUDE_CONFIG_DIR=self.config, HARNESS_HOOK_STATE_DIR=self.state,
                   SIDECAR_LEDGER_PATH=self.ledger_path, WATCH_RECORDS_POLL_SEC="0.05", PYTHONIOENCODING="utf-8",
                   WATCH_RECORDS_POLL_MARK=os.path.join(self.root, "polls.log"), PYTHONPATH=self.pythonpath,
                   CLAUDE_PROJECT_DIR=self.root, HOME=self.home, USERPROFILE=self.home,
                   BENCH_ROOTS=json.dumps({"BenchmarkArms": os.path.join(self.root, "bench_arms")}),
                   HARNESS_TASK_RECORD_DIR=os.path.join(self.root, "tasks"),
                   **(extra_env or {}))
        mark = os.path.join(self.root, "polls.log")
        open(mark, "w").close()
        if live:
            proc = subprocess.Popen([sys.executable, os.path.join(TOOLS, "watch_records.py"), "--session", "--wake"],
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            proc.mark = mark
            return proc
        self._watches = getattr(self, "_watches", 0) + 1
        proc = InProcessWatcher(env, os.path.join(self.root, "watcher%d.out" % self._watches),
                                os.path.join(self.root, "watcher%d.err" % self._watches))
        proc.mark = mark
        return proc

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


def poll_count(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return len(fh.read().splitlines())
    except OSError:
        return 0


def wait_polls(proc, polls=2, seconds=HANG_BOUND):
    """True once `polls` more polls finished with the watcher alive; False when it exited first. Never stops it."""
    target = poll_count(proc.mark) + polls
    deadline = time.time() + seconds
    while time.time() < deadline:
        if poll_count(proc.mark) >= target:
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.02)
    return poll_count(proc.mark) >= target


def outcome(proc, polls=0):
    """(text, exited): the watcher's stdout when it exits (a hang bound, not a wait); or, with `polls`, what it
    printed before it was stopped after that many finished polls. A silence verdict names the polls it read after."""
    if polls:
        deadline = time.time() + HANG_BOUND
        while time.time() < deadline and proc.poll() is None and poll_count(proc.mark) < polls:
            time.sleep(0.02)
        if proc.poll() is None:
            proc.kill()
            return proc.communicate()[0].strip(), False
        return proc.communicate()[0].strip(), True
    out, _err = proc.communicate(timeout=HANG_BOUND)
    return out.strip(), True


class _Router:
    """sys.stdout / sys.stderr while an in-process watcher runs: its thread writes to the watcher's own file, every other
    thread to the stream the proof had."""

    def __init__(self, real, slot):
        self.real, self.slot = real, slot

    def _target(self):
        return getattr(_WATCHER_IO, self.slot, None) or self.real

    def write(self, text):
        target = self._target()
        count = target.write(text)
        if target is not self.real:
            target.flush()
        return count

    def flush(self):
        self._target().flush()

    def __getattr__(self, name):
        return getattr(self.real, name)


_WATCHER_IO = threading.local()
# The process environment is one region: each watcher installs its own for its whole run and restores it after.
# A kill is asynchronous, so without this lock a killed watcher's restore lands inside the next watcher's run.
_WATCHER_ENV = threading.Lock()
sys.stdout, sys.stderr = _Router(sys.stdout, "out"), _Router(sys.stderr, "err")


class _Killed(BaseException):
    """Raised into a stopped in-process watcher, as a kill ends the child at its next instruction."""


class InProcessWatcher:
    """The watcher's `main`, run on a thread with its own copy of the module and its own environment: the stand-in
    for the child process on every case whose decision is a wake line or an exit code computed from planted records and
    hook state. It answers `poll()`, `communicate()` and `kill()` like the child it replaces. What only a real process
    shows (an OS-level start, stdout through a pipe) is the `live=True` arm's. The bench plugin is absent (the
    plugin's states are the plugin section's)."""
    count = 0

    def __init__(self, env, out, err):
        InProcessWatcher.count += 1
        self.returncode = None
        self._env, self._out_path, self._err_path = env, out, err
        self._out, self._err = open(out, "w", encoding="utf-8"), open(err, "w", encoding="utf-8")
        self._saved = {}
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._name = "watch_records_fanout%d" % InProcessWatcher.count
        self._thread.start()

    def _run(self):
        try:
            _WATCHER_ENV.acquire()
        except _Killed:
            self.returncode = -9
            return
        try:
            self._run_watcher()
        finally:
            _WATCHER_ENV.release()

    def _run_watcher(self):
        _WATCHER_IO.out, _WATCHER_IO.err = self._out, self._err
        try:
            self._saved = {key: os.environ.get(key) for key in self._env}
            os.environ.update(self._env)
            spec = importlib.util.spec_from_file_location(self._name, os.path.join(TOOLS, "watch_records.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module._bench = lambda: None  # no bench plugin: the real one polls the machine's live rosters through `ps`
            self.returncode = module.main(["--session", "--wake"])
        except SystemExit as stop:
            self.returncode = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
        except _Killed:
            self.returncode = -9
        except BaseException:  # noqa: BLE001 -- a crash fails the case through its exit code and its err text
            traceback.print_exc(file=self._err)
            self.returncode = 1
        finally:
            for key, value in self._saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            self._out.close()
            self._err.close()

    def poll(self):
        return self.returncode if not self._thread.is_alive() else None

    def wait(self, timeout=None):
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise subprocess.TimeoutExpired("watch_records --session --wake", timeout)
        return self.returncode

    def communicate(self, timeout=None):
        self.wait(timeout)
        with open(self._out_path, encoding="utf-8", errors="replace") as fh:
            out = fh.read()
        with open(self._err_path, encoding="utf-8", errors="replace") as fh:
            err = fh.read()
        return out, err

    def kill(self):
        if self._thread.is_alive():
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(self._thread.ident), ctypes.py_object(_Killed))


class FanoutEnd(unittest.TestCase):
    def setUp(self):
        self.s = Session()
        self.addCleanup(self.s.close)

    def refused_then_relaunched(self):
        """Pending as captured: the refused call's entry (no record) and the re-issued call's, running."""
        now = self.s.now
        self.s.running(LIVE, now - 470)
        self.s.inventory("72abcd6d-439f-45d1-9d5a-aeebb937980e", LIVE, now - 470, with_process=False)
        inventory = self.s.inventory("eb581e94-7e51-478f-9937-6a6eca3ca7c3", LIVE, now - 465)
        refused = self.s.entry(LIVE, now - 500)
        relaunch = self.s.entry(LIVE, now - 488, self.s.record(LIVE), inventory=inventory)
        return refused, relaunch

    def test_refused_call_leftover_does_not_wake_unresolved_for_the_live_relaunch(self):
        refused, relaunch = self.refused_then_relaunched()
        self.s.pending([refused, relaunch])
        text, exited = outcome(self.s.watch(), polls=2)
        self.assertNotIn("UNRESOLVED", text)
        self.assertFalse(exited, "the watcher must keep watching the running job, printed: %r" % text)

    def test_a_call_refused_for_its_out_dir_and_reissued_elsewhere_does_not_wake_unresolved(self):
        """Session ef516d99 (2026-10-26): `--out-dir run` was refused for differing from the jobs file's spillDir,
        so that dir was never created, and the re-issue ran in the spillDir."""
        refused, relaunch = self.refused_then_relaunched()
        refused["fanout_dir"] = os.path.join(self.s.root, "run")
        self.s.pending([refused, relaunch])
        text, exited = outcome(self.s.watch(), polls=2)
        self.assertNotIn("UNRESOLVED", text)
        self.assertFalse(exited, "the watcher must keep watching the running job, printed: %r" % text)

    def test_unresolved_still_fires_when_no_later_call_launched_the_job(self):
        self.s.pending([self.s.entry(LIVE, self.s.now - 500)])
        text, exited = outcome(self.s.watch())
        self.assertIn("UNRESOLVED " + LIVE, text)
        self.assertTrue(exited)

    def test_a_later_call_that_also_allocated_no_record_does_not_hide_it(self):
        now = self.s.now
        self.s.pending([self.s.entry(LIVE, now - 500), self.s.entry(LIVE, now - 488)])
        text, exited = outcome(self.s.watch())
        self.assertIn("UNRESOLVED " + LIVE, text)
        self.assertTrue(exited)

    def test_live_job_whose_record_json_is_empty_reads_as_running(self):
        now = self.s.now
        record = self.s.running(LIVE, now - 470)
        self.assertEqual(os.path.getsize(record), 0)
        inventory = self.s.inventory("eb581e94-7e51-478f-9937-6a6eca3ca7c3", LIVE, now - 465)
        self.s.pending([self.s.entry(LIVE, now - 488, record, inventory=inventory)])
        text, exited = outcome(self.s.watch(), polls=2)
        self.assertFalse(exited, "an empty record JSON is a running job, printed: %r" % text)
        for word in ("UNRESOLVED", "DIED", "DONE", "NO-IDENTITY", "ENDED"):
            self.assertNotIn(word, text)

    def test_end_the_stop_hook_consumed_is_reported_once_from_the_ledger(self):
        now = self.s.now
        self.s.pending([])
        self.s.ledger(self.s.finish_row(ENDED, now - 300))
        text, exited = outcome(self.s.watch())
        self.assertTrue(exited, "an unreported failed end wakes the session")
        self.assertIn("ENDED %s exit=2 %s" % (ENDED, ENDED_REASON), text)
        again, exited = outcome(self.s.watch(), polls=2)
        self.assertFalse(exited)
        self.assertNotIn("ENDED", again)
        self.assertNotIn("NONE", again)

    def test_end_reported_through_its_entry_is_not_reported_again_after_the_entry_is_consumed(self):
        now = self.s.now
        inventory = self.s.inventory("7b162c1c-72f9-4c74-9d23-226c36cd4721", ENDED, now - 290)
        with open(self.s.record(ENDED) + ".pid", "w", encoding="utf-8") as fh:
            fh.write("%s launch=%s winpid=1 pid=1\n" % (stamp(now - 280), LAUNCH))
        self.s.ended(ENDED, 2)
        entry = self.s.entry(ENDED, now - 300, self.s.record(ENDED), inventory=inventory)
        self.s.pending([entry])
        self.s.ledger(self.s.finish_row(ENDED, now - 270))
        text, exited = outcome(self.s.watch())
        self.assertTrue(exited)
        self.assertIn("ENDED %s exit=2" % ENDED, text)
        self.s.pending([])
        again, exited = outcome(self.s.watch(), polls=2)
        self.assertFalse(exited)
        self.assertNotIn("ENDED", again)

    def test_clean_old_and_foreign_rows_report_nothing(self):
        now = self.s.now
        self.s.pending([])
        self.s.ledger(self.s.finish_row("old-ended", now - 25 * 3600),
                      self.s.finish_row("clean", now - 60, outcome="finished-without-record", code=0),
                      self.s.finish_row("someone-elses", now - 60, session="00000000-0000-0000-0000-000000000000"))
        text, exited = outcome(self.s.watch(), polls=2)
        self.assertFalse(exited)
        self.assertEqual(text, "")

    def test_a_job_that_ended_nonzero_after_the_watcher_armed_wakes_with_its_exit(self):
        now = self.s.now
        inventory = self.s.inventory("7b162c1c-72f9-4c74-9d23-226c36cd4721", ENDED, now - 100)
        record = self.s.running(ENDED, now - 90)
        self.s.pending([self.s.entry(ENDED, now - 120, record, inventory=inventory)])
        proc = self.s.watch()
        self.assertTrue(wait_polls(proc, 2), "a running job keeps the watcher alive")
        self.assertIsNone(proc.poll(), "a running job keeps the watcher alive")
        self.s.ended(ENDED, 1, with_json=True)
        text, exited = outcome(proc)
        self.assertTrue(exited)
        self.assertIn("DONE %s exit=1" % ENDED, text)

    def done_digest(self, stream, amend=True):
        """The wake text of a fan-out job that ended, whose inventory names its brief and whose stream is `stream(amend_path)`."""
        now = self.s.now
        brief = os.path.join(self.s.root, "brief.md")
        with open(brief, "w", encoding="utf-8") as fh:
            fh.write("brief\n")
        if amend:
            with open(brief + ".amend.md", "w", encoding="utf-8") as fh:
                fh.write("amendment\n")
        inventory = self.s.inventory("7b162c1c-72f9-4c74-9d23-226c36cd4721", ENDED, now - 290, brief=brief)
        record = self.s.record(ENDED)
        with open(record + ".pid", "w", encoding="utf-8") as fh:
            fh.write("%s launch=%s winpid=1 pid=1\n" % (stamp(now - 280), LAUNCH))
        self.s.ended(ENDED, 1, with_json=True)
        with open(os.path.join(self.s.dir, ENDED + ".out.json"), "w", encoding="utf-8") as fh:
            fh.write(stream(brief + ".amend.md") + '{"type":"result","result":"done"}\n')
        self.s.pending([self.s.entry(ENDED, now - 300, record, inventory=inventory)])
        text, exited = outcome(self.s.watch())
        self.assertTrue(exited)
        self.assertIn("DONE %s exit=1" % ENDED, text)
        return text

    @staticmethod
    def read_events(path, ok):
        use = {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_a", "name": "Read", "input": {"file_path": path}}]}}
        res = {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_a", "is_error": not ok,
             "content": "1\tamended" if ok else "File does not exist."}]}}
        return json.dumps(use) + "\n" + json.dumps(res) + "\n"

    def test_done_digest_flags_an_amendment_whose_only_read_errored(self):
        text = self.done_digest(lambda amend: self.read_events(amend, ok=False))
        self.assertIn("AMEND UNREAD", text)
        self.assertIn(".amend.md: the job never read this amendment; its work follows the brief alone", text)

    def test_done_digest_is_quiet_when_the_amendment_was_read(self):
        self.assertNotIn("AMEND UNREAD", self.done_digest(lambda amend: self.read_events(amend, ok=True)))

    def test_done_digest_is_quiet_with_no_amend_file(self):
        self.assertNotIn("AMEND UNREAD", self.done_digest(lambda amend: self.read_events(amend, ok=False), amend=False))


class WakeUnit(unittest.TestCase):
    """The wake unit is the jobs one fan-out inventory puts in a `wakeWith` group; a job with none is its own unit.

    Failure this proves: independent fix jobs in one fan-out; three ended clean over
    40, 22 and 10 minutes and none woke the session, which woke only when a fourth job failed."""

    def setUp(self):
        self.s = Session()
        self.addCleanup(self.s.close)

    def fanout(self, groups, after_seats=False):
        """A running fan-out of one job per label of `groups` ({label: wakeWith group or None}), one call, one inventory."""
        now = self.s.now
        path = os.path.join(self.s.dir, "fanout-wake-unit.inventory.json")
        jobs = []
        for label, group in groups.items():
            job = {"label": label, "launchId": LAUNCH, "recordPath": self.s.record(label),
                   "launcher": "anthropic", "workdir": self.s.root}
            if group:
                job["wakeWith"] = group
            jobs.append(job)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schemaVersion": 1, "fanoutId": "wake-unit", "parentSessionId": SID, "afterSeats": after_seats,
                       "fanoutProcess": alive(), "jobs": jobs}, fh)
        entries = []
        for label in groups:
            record = self.s.running(label, now - 90)
            entries.append(self.s.entry(label, now - 120, record, inventory=path, call="toolu_wake_unit"))
        self.s.pending(entries)

    def finish(self, label, code=0):
        self.s.ended(label, code, with_json=True)

    def assertAsleep(self, proc, why):
        self.assertTrue(wait_polls(proc, 2), "%s: the watcher exited" % why)
        self.assertIsNone(proc.poll(), why)

    def test_ungrouped_clean_end_wakes_while_siblings_run(self):
        self.fanout({"a": None, "b": None, "c": None})
        proc = self.s.watch()
        self.assertAsleep(proc, "three running jobs keep the watcher alive")
        self.finish("a")
        text, exited = outcome(proc)
        self.assertTrue(exited, "an ungrouped clean end is its own unit and wakes; printed: %r" % text)
        self.assertIn("DONE a exit=0", text)
        self.assertIn("STILL RUNNING 2", text)
        for label in ("b", "c"):
            self.assertRegex(text, r"RUNNING %s for \d+ min" % label,
                             "every wake names each job still running with its age, not only a count")

    def test_grouped_clean_end_waits_for_its_running_group_member_then_wakes_on_the_last(self):
        self.fanout({"a": "seats", "b": "seats"})
        proc = self.s.watch()
        self.assertAsleep(proc, "running group keeps the watcher alive")
        self.finish("a")
        self.assertAsleep(proc, "a clean end must not wake while a member of its group runs")
        self.finish("b")
        text, exited = outcome(proc)
        self.assertTrue(exited, "the group's last end wakes; printed: %r" % text)
        self.assertEqual(text.count("DONE a exit=0"), 1, "the first member's end prints once; printed: %r" % text)
        self.assertEqual(text.count("DONE b exit=0"), 1, "the last member's end prints once; printed: %r" % text)

    def test_a_group_member_that_ended_before_the_first_poll_prints_once_when_the_last_ends(self):
        """`first` prints a held line at poll one, and the group's last end turns the same line into a waking one."""
        self.fanout({"a": "seats", "b": "seats"})
        self.finish("a")
        proc = self.s.watch()
        self.assertAsleep(proc, "member b still runs")
        self.finish("b")
        text, exited = outcome(proc)
        self.assertTrue(exited, "the group's last end wakes; printed: %r" % text)
        self.assertEqual(text.count("DONE a exit=0"), 1, "printed: %r" % text)
        self.assertEqual(text.count("DONE b exit=0"), 1, "printed: %r" % text)

    def test_jobs_that_say_alone_each_wake_on_their_own_end_beside_the_calls_group(self):
        """`alone` is not a shared group: two jobs that both say it hold nobody, and the call's group still waits."""
        self.fanout({"a": "alone", "b": "alone", "c": "call", "d": "call"})
        proc = self.s.watch()
        self.assertAsleep(proc, "running jobs keep the watcher alive")
        self.finish("a")
        text, exited = outcome(proc)
        self.assertTrue(exited, "a job that says alone wakes while another that says alone runs; printed: %r" % text)
        self.assertIn("DONE a exit=0", text)
        self.assertNotIn("DONE b", text)

    def test_a_held_group_end_reaches_the_session_at_the_check_in(self):
        """The default group holds a clean end until the last one, so the check-in is what bounds the wait."""
        self.fanout({"a": "call", "b": "call"})
        self.finish("a")
        # The one spawned watcher proves the CLI entry runs from its command and exits.
        proc = self.s.watch({"WATCH_RECORDS_CHECKIN_SEC": "0.3"}, live=True)
        text, exited = outcome(proc)
        self.assertTrue(exited, "the check-in wakes the session; printed: %r" % text)
        self.assertEqual(text.count("DONE a exit=0"), 1, text)
        self.assertIn("CHECKIN", text)
        self.assertIn("RUNNING b", text)

    def test_the_calls_group_wakes_once_on_its_last_end(self):
        self.fanout({"a": "call", "b": "call", "c": "call"})
        proc = self.s.watch()
        self.assertAsleep(proc, "running group keeps the watcher alive")
        self.finish("a")
        self.assertAsleep(proc, "a clean end must not wake while members of its call run")
        self.finish("b")
        self.assertAsleep(proc, "two of three ended: still asleep")
        self.finish("c")
        text, exited = outcome(proc)
        self.assertTrue(exited, "the last end wakes; printed: %r" % text)
        for label in "abc":
            self.assertEqual(text.count("DONE %s exit=0" % label), 1, text)

    def test_a_failure_inside_a_group_wakes_at_once(self):
        self.fanout({"a": "seats", "b": "seats"})
        proc = self.s.watch()
        self.assertAsleep(proc, "running group keeps the watcher alive")
        self.finish("a", 1)
        text, exited = outcome(proc)
        self.assertTrue(exited, "a failed member wakes while its group runs; printed: %r" % text)
        self.assertIn("DONE a exit=1", text)

    def test_two_groups_in_one_fanout_are_independent(self):
        self.fanout({"a": "one", "b": "one", "c": "two", "d": "two"})
        proc = self.s.watch()
        self.assertAsleep(proc, "running groups keep the watcher alive")
        self.finish("a")
        self.finish("c")
        self.assertAsleep(proc, "each group still has a running member")
        self.finish("d")
        text, exited = outcome(proc)
        self.assertTrue(exited, "group `two` ended and wakes though group `one` runs; printed: %r" % text)
        self.assertIn("DONE c exit=0", text)
        self.assertIn("DONE d exit=0", text)
        self.assertIn("STILL RUNNING 1", text)

    def test_an_ungrouped_end_wakes_while_a_group_runs(self):
        self.fanout({"a": "seats", "b": "seats", "solo": None})
        proc = self.s.watch()
        self.assertAsleep(proc, "running jobs keep the watcher alive")
        self.finish("solo")
        text, exited = outcome(proc)
        self.assertTrue(exited, "the ungrouped job wakes; printed: %r" % text)
        self.assertIn("DONE solo exit=0", text)

    def test_review_seats_ungrouped_wait_for_the_fanouts_fold_stage(self):
        self.fanout({"a": None, "b": None}, after_seats=True)
        proc = self.s.watch()
        self.assertAsleep(proc, "running seats keep the watcher alive")
        self.finish("a")
        self.finish("b")
        self.assertAsleep(proc, "ended seats of a fan-out that still runs its fold stage wake nobody")
        _, exited = outcome(proc, polls=2)
        self.assertFalse(exited)

    def test_ends_in_one_poll_arrive_in_one_wake(self):
        self.fanout({"a": None, "b": None, "c": None})
        self.finish("a")
        self.finish("b")
        text, exited = outcome(self.s.watch())
        self.assertTrue(exited)
        self.assertIn("DONE a exit=0", text)
        self.assertIn("DONE b exit=0", text)

    def test_a_clean_end_that_woke_is_not_reported_again_by_the_next_watcher(self):
        self.fanout({"a": None, "b": None})
        self.finish("a")
        first, exited = outcome(self.s.watch())
        self.assertTrue(exited)
        self.assertIn("DONE a exit=0", first)
        again, exited = outcome(self.s.watch(), polls=2)
        self.assertFalse(exited, "b still runs, so the re-armed watcher keeps watching; printed: %r" % again)
        self.assertNotIn("DONE a", again)


class GoneDirectory(unittest.TestCase):
    """A record whose directory was deleted past the launch grace (its worktree or scratch folder went) can never be
    written again: GONE, one waking end that holds no live work. Inside the grace, or in a present directory, an
    unwritten record is a launch still allocating: NO-IDENTITY and live."""

    def setUp(self):
        sys.path.insert(0, TOOLS)
        import watch_records
        self.wr = watch_records
        self.dir = tempfile.mkdtemp(prefix="gone_dir_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.old = time.time() - watch_records.UNRESOLVED_GRACE_SECONDS - 60
        self.missing = os.path.join(self.dir, "deleted", "seat.record.json")

    def test_a_present_directory_keeps_an_unwritten_record_no_identity(self):
        present = os.path.join(self.dir, "seat.record.json")
        self.assertEqual(self.wr.record_state(present, launched=self.old)[0], "NO-IDENTITY")

    def test_a_missing_directory_past_the_grace_is_gone_found_by_the_directory(self):
        self.assertEqual(self.wr.record_state(self.missing, launched=self.old)[::2], ("GONE", "directory"))

    def test_a_missing_directory_inside_the_grace_or_without_a_launch_time_is_still_allocating(self):
        self.assertEqual(self.wr.record_state(self.missing, launched=time.time())[0], "NO-IDENTITY")
        self.assertEqual(self.wr.record_state(self.missing)[0], "NO-IDENTITY")

    def test_a_gone_record_is_one_waking_end_and_holds_no_live_work(self):
        lines, live, _ = self.wr._wake({"u": {"records": [("seat", self.missing)], "launched": self.old}})
        self.assertEqual(live, 0, lines)
        self.assertTrue(any(kind == "end" and text.startswith("GONE seat") and trigger
                            for kind, _, text, trigger in lines), lines)
        lines, live, _ = self.wr._wake({"u": {"records": [("seat", self.missing)], "launched": time.time()}})
        self.assertEqual(live, 1, "a missing directory inside the grace still counts live: %r" % (lines,))


class ProcessIdentity(unittest.TestCase):
    """A live pid whose derived creation time reads a little after its stamp is the same process, not a reused pid."""

    @unittest.skipIf(os.name == "nt", "Windows reads an exact creation time; the slack covers Linux's whole-second boot time")
    def test_a_creation_time_a_second_or_two_after_the_stamp_is_not_a_reused_pid(self):
        sys.path.insert(0, TOOLS)
        import watch_records
        now = int(time.time())
        line = "%s pid=%d" % (stamp(now), os.getpid())
        for late, gone in ((1.9, False), (30.0, True)):
            with unittest.mock.patch.object(watch_records, "_process_started", return_value=now + late):
                self.assertIs(watch_records._process_line_gone(line), gone, late)


if __name__ == "__main__":
    unittest.main()
