#!/usr/bin/env python3
"""Proof for `sidecar_fanout.py --wait` / `--wait-on`: the launch call is the wait.

One call starts the jobs in a detached driver and stays until the session is needed: the last end, a failure, or
the check-in. While it stays it covers its own jobs for the Stop hook. The cases plant the driver's files (its
inventory and each record's `.exit`) and run in process; the one case about a process's life kills a real waiter.

Run: python3 .claude/tests/test_sidecar_fanout_wait.py
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TMP = Path(tempfile.mkdtemp(prefix="fanout_wait_"))
os.environ["HARNESS_HOOK_STATE_DIR"] = str(TMP / "state")
os.environ["HOME"] = os.environ["USERPROFILE"] = str(TMP / "home")
os.environ["CLAUDE_CONFIG_DIR"] = str(TMP / "login")
os.environ["HARNESS_TASK_RECORD_DIR"] = str(TMP / "tasks")
os.environ["BENCH_ROOTS"] = json.dumps({"BenchmarkArms": str(TMP / "bench_arms")})
for folder in ("state", "home/.claude/projects", "login/projects"):
    (TMP / folder).mkdir(parents=True)
sys.path[:0] = [str(HERE), str(ROOT / "tools"), str(ROOT / "hooks")]

import _bounded_run  # noqa: E402
import _capacity_fixtures  # noqa: E402
import model_registry  # noqa: E402

os.environ["PROVIDER_CAPACITY_CACHE"] = _capacity_fixtures.write_capacity_cache(
    str(TMP / "capacity.json"), model_registry.load())

import _hook_state  # noqa: E402
import job_state  # noqa: E402
import watch_records  # noqa: E402

spec = importlib.util.spec_from_file_location("sidecar_fanout", ROOT / "tools" / "sidecar_fanout.py")
sf = importlib.util.module_from_spec(spec)
sys.modules["sidecar_fanout"] = sf
spec.loader.exec_module(sf)

SESSION = "waitproof-0000-0000-0000-000000000000"


def plant(out, jobs, *, alive=True, name="fanout-t.inventory.json"):
    """The driver's inventory for `jobs` ({label: exit code, or None while it runs}); it marks each ended job final."""
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for label, code in jobs.items():
        record = out / (label + ".record.json")
        if code is not None:
            Path(str(record) + ".journal.jsonl").write_text('{"event": "ended", "code": %s}\n' % code, encoding="utf-8")
        rows.append({"label": label, "recordPath": str(record), "wakeWith": "call", "final": code is not None})
    process = job_state.process_line() if alive else "2026-01-01T00:00:00Z pid=999999"
    path = out / name
    path.write_text(json.dumps({"schemaVersion": 1, "fanoutId": name, "fanoutProcess": process,
                                "afterSeats": False, "jobs": rows}), encoding="utf-8")
    return path


def _forget(session):
    os.remove(job_state.index_path(session))
    job_state._BOOKS.clear()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.out = self.dir / "out"
        patches = [mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "%s-%s" % (self.dir.name[-8:], SESSION)}),
                   mock.patch.object(watch_records, "POLL_SECONDS", 0.05),
                   mock.patch.object(watch_records, "CHECKIN_SECONDS", 1.0)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.session = os.environ["CLAUDE_CODE_SESSION_ID"]
        self.state = _hook_state.state_path(self.session)
        with contextlib.suppress(OSError):
            os.remove(self.state)

    def wait_on(self):
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            code = sf.main(["--wait-on", str(self.out)])
        return code, text.getvalue()

    def state_json(self):
        return _hook_state.read_json_salvage(self.state) or {}


class WaitEndsWhenTheSessionIsNeeded(Base):
    def test_one_job_ends_and_the_call_ends_with_its_result_line(self):
        plant(self.out, {"solo": 0})
        code, text = self.wait_on()
        self.assertEqual(code, 0, text)
        self.assertIn("DONE solo exit=0", text)
        self.assertIn("STILL RUNNING 0", text)
        self.assertNotIn("CHECKIN", text)

    def test_one_of_two_fails_and_the_call_ends_while_the_other_runs(self):
        plant(self.out, {"bad": 1, "slow": None})
        with mock.patch.object(watch_records, "CHECKIN_SECONDS", 3600.0):
            code, text = self.wait_on()
        self.assertEqual(code, 0, text)
        self.assertIn("DONE bad exit=1", text)
        self.assertIn("STILL RUNNING 1", text)
        self.assertIn("sidecar_fanout.py --wait-on %s" % sf._posix(self.out.resolve()), text)
        self.assertNotIn("watch_records.py --session --wake", text)

    def test_the_check_in_ends_the_call_and_lists_the_running_jobs(self):
        plant(self.out, {"done": 0, "slow": None})
        code, text = self.wait_on()
        self.assertEqual(code, 0, text)
        self.assertIn("CHECKIN", text)
        self.assertIn("STILL RUNNING 1", text)
        self.assertIn("slow", text)

    def test_a_wake_with_a_job_still_running_covers_it_until_delivered(self):
        plant(self.out, {"bad": 1, "slow": None})
        with mock.patch.object(watch_records, "CHECKIN_SECONDS", 3600.0):
            self.wait_on()
        self.assertTrue(watch_records.wake_inflight(self.state_json()))

    def test_a_reported_end_does_not_end_the_next_wait(self):
        plant(self.out, {"bad": 1, "slow": None})
        self.wait_on()
        code, text = self.wait_on()
        self.assertEqual(code, 0, text)
        self.assertIn("CHECKIN", text, "the failure already woke the session once")

    def test_a_folder_with_no_fanout_is_an_error(self):
        self.out.mkdir(parents=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.wait_on()
        self.assertEqual(code, 2)
        self.assertIn("no fan-out", err.getvalue())

    def test_the_wait_registers_while_it_runs_and_leaves_nothing_behind(self):
        plant(self.out, {"solo": None})
        seen = []
        real = watch_records.wait

        def spy(*args):
            seen.append(self.state_json().get("sidecar_watchers"))
            return real(*args)

        with mock.patch.object(watch_records, "wait", spy):
            self.wait_on()
        self.assertEqual(seen[0][0]["waits"]["labels"], ["solo"])
        self.assertEqual(self.state_json().get("sidecar_watchers"), [])


class ALaunchWaits(Base):
    """`main([jobs, --wait])` with the driver and the plan pick planted: what the call does, not what a job does."""

    def jobs_file(self, labels):
        prompt = self.dir / "brief.md"
        prompt.write_text("lens body\n", encoding="utf-8")
        path = self.dir / "jobs.json"
        path.write_text(json.dumps({"jobs": [
            {"label": label, "alias": "faker", "effort": "high", "promptFile": str(prompt), "kind": "scout"} for label in labels]}),
            encoding="utf-8")
        return path

    def launch(self, labels, *, outcome_codes=None, session_plan=None, native=(), driver_exit=None,
               driver_alive=True, mode="--wait", admitted=None):
        """(exit code, stdout, the driver argv or None). The planted driver writes its inventory at detach."""
        data = {"transports": {"faketx": {"costModel": "plan-quota", "launcher": sf._posix(self.dir / "fake.sh")}},
                "models": [{"transport": "faketx", "id": "fake-1", "alias": "faker"}]}
        calls = []
        codes = outcome_codes or {}
        (self.dir / "fake.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8", newline="\n")

        class Driver:
            pid = 1

            def poll(self):
                return driver_exit

        def detach(argv, jobs, out_dir, **kwargs):
            calls.append(list(argv))
            if driver_exit is None:
                plant(Path(out_dir), {label: codes.get(label) for label in labels if label not in native},
                      alive=driver_alive)
            sf._LAUNCH["driver"] = (Driver(), str(Path(out_dir) / "fanout-t.inventory.json"))
            return 0

        def route(jobs, lanes, session, *args, **kwargs):
            return {job["label"]: None if job["label"] in native else "planted" for job in jobs}

        text = io.StringIO()
        with mock.patch.object(sf.model_registry, "load", return_value=data), \
                mock.patch.object(sf, "detach_driver", detach), \
                mock.patch.object(sf, "await_admission", lambda *a, **k: admitted or {}), \
                mock.patch.object(sf, "launcher_fit_refusal", return_value=None), \
                mock.patch.object(sf, "doctrine_refusal", return_value=None), \
                mock.patch.object(sf, "split_enabled", return_value=(bool(session_plan), "planted")), \
                mock.patch.object(sf, "session_split_plan", return_value=(session_plan, "planted")), \
                mock.patch.object(sf, "route_split", route), \
                mock.patch.object(sf, "native_room_now", return_value=None), \
                mock.patch.object(sf, "native_document", return_value={"jobs": []}), \
                mock.patch.object(sf, "REPO", self.dir), \
                contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = sf.main([str(self.jobs_file(labels)), "--out-dir", str(self.out), mode])
        return code, text.getvalue(), calls[0] if calls else None

    def test_the_launch_call_stays_until_its_job_ends(self):
        code, text, argv = self.launch(["solo"], outcome_codes={"solo": 0})
        self.assertEqual(code, 0, text)
        self.assertIsNotNone(argv)
        self.assertIn("DONE solo exit=0", text)

    def test_a_refusal_a_detaching_call_printed_is_known_to_the_session(self):
        """2026-12-22: a session read a refusal in its launch call's own output, and a Stop 25 minutes later blocked on
        it. A call that stays prints its own wake, so there the end is still that wake's to tell."""
        for mode, known in (("--detach", True), ("--wait", False)):
            with self.subTest(mode), mock.patch.object(watch_records, "wait_fanout", return_value=0):
                shutil.rmtree(self.out, ignore_errors=True)
                job_state.opened(self.session, "fanout", mode, inventory=str(self.out / "fanout-t.inventory.json"), labels=["solo"])
                self.launch(["solo"], outcome_codes={"solo": 15}, mode=mode, admitted={"solo": "refused"})
                job = next(job for job in job_state.jobs(self.session) if job.line == mode)
                self.assertEqual(job_state.end_key(job) in job_state.book(self.session).told, known)
                job_state.append(self.session, {"closed": [mode]})
                _forget(self.session)

    def test_a_native_job_ends_the_call_at_once_with_the_call_to_issue(self):
        with mock.patch.object(watch_records, "wait_fanout", side_effect=AssertionError("it waited")):
            code, text, argv = self.launch(["here", "there"], session_plan="anthropic", native=("here",))
        self.assertEqual(code, 0, text)
        self.assertIn("NATIVE 1 on anthropic", self.woken_with(text))
        self.assertTrue(watch_records.wake_inflight(self.state_json()), "the other job runs on with no waiter")
        self.assertIn("NATIVE 1 on anthropic", text)
        self.assertIn("--wait-on %s" % sf._posix(self.out.resolve()), text)
        self.assertIsNotNone(argv, "the other job still launches")

    def woken_with(self, output):
        """What the rearm hook brings into the session from a background call that printed `output`."""
        path = self.dir / "background.output"
        path.write_text(output, encoding="utf-8")
        return watch_records.wake_text(str(path)) or ""

    def test_an_all_native_launch_wakes_the_session_with_the_call_to_issue(self):
        code, text, _ = self.launch(["here"], session_plan="anthropic", native=("here",))
        self.assertEqual(code, 0, text)
        self.assertIn("NATIVE 1 on anthropic", self.woken_with(text))
        self.assertFalse(watch_records.wake_inflight(self.state_json()), "no job runs outside the Workflow")

    def test_a_fast_job_is_reported_beside_an_older_live_fan_out(self):
        older = plant(self.out, {"old": None}, name="fanout-old.inventory.json")
        os.utime(older, (time.time() - 3600,) * 2)
        code, text, _ = self.launch(["solo"], outcome_codes={"solo": 1}, driver_alive=False)
        self.assertIn("DONE solo exit=1", text)

    def test_a_driver_that_dies_before_its_inventory_fails_the_call(self):
        code, text, _ = self.launch(["solo"], driver_exit=2)
        self.assertNotEqual(code, 0, text)


class AKilledWaitLeavesTheJobs(Base):
    """A process's life: killing the waiter stops no job, and a second wait finds it."""

    def test_the_job_survives_its_waiter(self):
        release = self.dir / "release"
        runner = self.dir / "fake_runner.py"
        runner.write_text(
            "import os, sys, time\n"
            "record = sys.argv[sys.argv.index('-R') + 1]\n"
            "if '-X' in sys.argv:  # as the real runner: the job outlives the call that starts it\n"
            "    import subprocess\n"
            "    subprocess.Popen([sys.executable] + [a for a in sys.argv if a != '-X'], stdin=subprocess.DEVNULL,\n"
            "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "    sys.exit(0)\n"
            "open(record + '.pid', 'w').write('pid=%%d' %% os.getpid())\n"
            "deadline = time.time() + 120\n"
            "while not os.path.exists(%r) and time.time() < deadline:\n"
            "    time.sleep(0.1)\n"
            "open(record + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": 0}\\n')\n" % str(release),
            encoding="utf-8")
        prompt = self.dir / "brief.md"
        prompt.write_text("lens body\n", encoding="utf-8")
        jobs = self.dir / "jobs.json"
        jobs.write_text(json.dumps({"jobs": [{"label": "held", "alias": "faker", "promptFile": str(prompt),
                                              "kind": "scout"}]}), encoding="utf-8")
        data = {"transports": {"faketx": {"costModel": "plan-quota"}},
                "models": [{"transport": "faketx", "id": "fake-1", "alias": "faker"}]}
        # The fan-out under a planted registry: `detach_driver` reruns the module's own file, so it reruns this one.
        shim = self.dir / "shim.py"
        shim.write_text(
            "import importlib.util, json, sys\n"
            "sys.path[:0] = [%r, %r]\n"
            "spec = importlib.util.spec_from_file_location('sidecar_fanout', %r)\n"
            "sf = importlib.util.module_from_spec(spec); sys.modules['sidecar_fanout'] = sf; spec.loader.exec_module(sf)\n"
            "sf.__file__ = __file__\n"
            "sf.RUNNER = %r\n"
            "data = json.loads(%r)\n"
            "sf.model_registry.load = lambda *a, **k: data\n"
            "sf.launcher_fit_refusal = sf.doctrine_refusal = lambda argv: None\n"
            "sys.exit(sf.main())\n"
            % (str(ROOT / "tools"), str(ROOT / "hooks"), str(ROOT / "tools" / "sidecar_fanout.py"), str(runner),
               json.dumps(data)),
            encoding="utf-8")
        log = self.dir / "waiter.log"
        env = dict(os.environ, WATCH_RECORDS_POLL_SEC="0.05", SIDECAR_FANOUT_POLL_SEC="0.05",
                   SIDECAR_FANOUT_ADMIT_WAIT_SEC="0.5")
        record = self.out / "held.record.json"
        try:
            with open(log, "wb") as fh:
                waiter = subprocess.Popen([sys.executable, str(shim), str(jobs), "--out-dir", str(self.out), "--wait"],
                                          env=env, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            started = self.until(lambda: Path(str(record) + ".pid").exists() or waiter.poll() is not None)
            self.assertTrue(started and waiter.poll() is None, log.read_text(encoding="utf-8", errors="replace"))
            if os.name == "nt":  # as the client stops a background shell: the process and all it started
                _bounded_run.end_tree(waiter.pid)
            else:
                waiter.kill()
            waiter.wait()
        finally:
            release.write_text("go", encoding="utf-8")
        self.assertTrue(self.until(lambda: job_state.ended_code(str(record)) is not None),
                        "the job must end by itself after its waiter died")
        driver_log = self.out / "fanout-driver.log"
        self.assertTrue(self.until(lambda: "--- results ---" in driver_log.read_text(encoding="utf-8", errors="replace"), 30),
                        "the driver must outlive the stopped shell, since only it writes the job's report and starts the "
                        "queued ones:\n" + driver_log.read_text(encoding="utf-8", errors="replace"))
        code, text = self.wait_on()
        self.assertEqual(code, 0, text)
        self.assertIn("held", text)

    @staticmethod
    def until(predicate, bound=90):
        deadline = time.time() + bound
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()


if __name__ == "__main__":
    unittest.main()
