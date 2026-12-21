#!/usr/bin/env python3
"""Proof that a red the machine had no room for is its own outcome, never FAIL, and never a pass.

The runner observes the machine's CPU share across each attempt (`machine_slots.Room`). A pool red that ran
crowded waits for room before its alone retry; a proof that fails again while crowded ends `contended` (exit 2),
and one that fails with room stays FAIL, so a proof that really hangs is still caught.

    python3 .claude/tests/test_harness_tests_contention.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.pop("HARNESS_REUSE_PASSES", None)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude/tools"))
import machine_slots as slots  # noqa: E402

spec = importlib.util.spec_from_file_location("harness_contention_subject", ROOT / ".claude/scripts/harness_tests.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CROWDED, ROOMY = 0.97, 0.20
# The runner's timeout detail: its own line, then everything the proof printed before it was ended
# (_proof_runner/attempt.py), so the last line can be a case the proof finished.
TIMEOUT = ("fail", 1.0, "TIMEOUT after 120s\nOK   a case the proof finished before it was ended")
ASSERT = ("fail", 1.0, "AssertionError: planted")
# A proof whose own subprocess call timed out: its captured traceback ends in the TimeoutExpired it raised.
RAISED = ("fail", 1.0, "Traceback (most recent call last):\n  File \"proof.py\", line 9, in <module>\nsubprocess.TimeoutExpired: Command '[\'bash\']' timed out after 60 seconds")
# A unittest proof's error, in the shape it prints: the traceback's exception line, then the run's tally last.
ERRORED = ("fail", 1.0, "..E.\n" + "=" * 70 + "\nERROR: test_case (__main__.Seat.test_case)\n" + "-" * 70
           + "\nTraceback (most recent call last):\n  File \"proof.py\", line 9, in test_case\n    env.pop(\"X\")\n"
           "KeyError: 'X'\n\n" + "-" * 70 + "\nRan 4 tests in 1.000s\n\nFAILED (errors=1)")
PASS = ("pass", 1.0, "")


class PlantedRoom:
    """The machine's reading, planted: `level` is the CPU share the attempt in flight saw (the planted proof sets
    it as it runs, one at a time), `quiet` whether a wait finds room."""

    def __init__(self, quiet=True):
        self.level, self.quiet, self.waits, self.watches = ROOMY, quiet, [], 0
        self.alive = [["bash.exe", 9.0], ["tee.exe", 0.5]]

    def mark(self):
        return None

    def busy(self, _mark):
        return self.level

    def wait(self, limit_s):
        self.waits.append(limit_s)
        return 0.0, self.quiet

    def watch(self):
        self.watches += 1
        return None

    def running(self, _watch):
        return self.alive


class Contention(unittest.TestCase):
    @contextlib.contextmanager
    def _planted(self, script, durations=None, quiet=True, inherited=False, env=None, after_first=None):
        """`script` is {proof: [(outcome, machine share), ...]}, one entry per attempt. Yields the temp root, each
        proof's attempts, the planted room and stdout. The planted room is the one the runner's own context builds; `inherited` runs the runner on a loaned lane,
        as every runner inside a proof runs. `env` joins the run's environment and `after_first` runs once the
        first attempt has started."""
        room, calls = PlantedRoom(quiet), {}

        def proof(path, _timeout=None, _root=None, **_):
            name = os.path.basename(path)
            calls[name] = calls.get(name, 0) + 1
            outcome, room.level = script[name][calls[name] - 1]
            if after_first and sum(calls.values()) == 1:
                after_first()
            return outcome

        with tempfile.TemporaryDirectory(prefix="harness-contention-") as tmp, \
                contextlib.ExitStack() as harness:
            timing = Path(tmp) / "d.json"
            timing.write_text(json.dumps(durations or {}), encoding="utf-8")
            harness.enter_context(patch.object(runner, "EXCLUDED", {}))
            harness.enter_context(patch.object(runner, "HEAVY", {}))
            harness.enter_context(patch.object(runner, "SERIAL", {}))
            harness.enter_context(patch.object(runner, "STAMP_PATH", str(Path(tmp) / "stamp.json")))
            harness.enter_context(patch.object(runner, "FLAKY_LOG", str(Path(tmp) / "flaky.jsonl")))
            harness.enter_context(patch.object(runner, "DURATIONS_PATH", str(timing)))
            harness.enter_context(patch.object(runner, "discover", return_value=sorted(script)))
            harness.enter_context(patch.object(runner, "tree_entries", return_value={".claude/tools/subject.py": "v"}))
            harness.enter_context(patch.object(runner, "_git", return_value="fixture-head"))
            harness.enter_context(patch.object(runner, "run_proof", side_effect=proof))
            harness.enter_context(patch.object(runner._slot_pool, "Room", return_value=room))
            harness.enter_context(patch.dict(os.environ, {"HARNESS_TEST_JOBS": "1",
                                                          "HARNESS_SLOT_BUDGET": "1" if inherited else "",
                                                          "HARNESS_SLOT_DIR": str(Path(tmp) / "slots"),
                                                          **(env or {})}))
            output = harness.enter_context(contextlib.redirect_stdout(io.StringIO()))
            yield tmp, calls, room, output

    def run_all(self, script, durations=None, quiet=True, env=None, after_first=None):
        """The `--all` path: runs `run_all` over the planted proofs. Returns the exit code, each proof's attempts,
        the planted room and stdout."""
        with self._planted(script, durations, quiet, env=env, after_first=after_first) as (tmp, calls, room, output):
            code = runner.run_all(tmp)
        return code, calls, room, output.getvalue()

    def run_selected(self, script, durations=None, quiet=True, no_retry=(), inherited=False):
        """The close's `_run_selected` options directly: `no_retry` is its `--also` set. Returns each proof's final
        status, its attempts and the planted room."""
        with self._planted(script, durations, quiet, inherited) as (tmp, calls, room, _):
            statuses = {}
            runner._run_selected(sorted(script), False, statuses, options=runner.RunOptions(
                cache=None, root=tmp, repo=tmp, no_retry=frozenset(no_retry)))
        return statuses, calls, room

    def test_a_timeout_that_repeats_alone_on_a_saturated_machine_is_contended_not_fail(self):
        code, calls, room, out = self.run_all({"test_hang.py": [(TIMEOUT, CROWDED), (TIMEOUT, CROWDED)]})
        self.assertEqual(code, 2, out)
        self.assertIn("CONTENDED", out)
        self.assertIn("contended (exit 2", out, "the summary names the proof among those the run could not judge")
        for attempt in ("pool:", "alone:"):
            shown = next((ln for ln in out.splitlines() if ln.split("|", 1)[-1].strip().startswith(attempt)), "")
            self.assertIn("TIMEOUT after 120s, last output: OK   a case the proof finished before it was ended", shown,
                          "each attempt's line says it was ended at its bound and where the proof stopped: %r" % shown)
        self.assertNotIn("FAIL ", out)
        self.assertEqual(calls["test_hang.py"], 2)
        self.assertEqual(len(room.waits), 1, "the alone retry waits for room once, then runs whatever it finds")

    def test_a_proof_raised_timeout_shows_its_own_timeout_line(self):
        code, _, _, out = self.run_all({"test_raised.py": [(RAISED, CROWDED), (RAISED, CROWDED)]})
        self.assertEqual(code, 2, out)
        for attempt in ("pool:", "alone:"):
            shown = next((ln for ln in out.splitlines() if ln.split("|", 1)[-1].strip().startswith(attempt)), "")
            self.assertIn("TimeoutExpired", shown, "the attempt line names the timeout the proof raised: %r" % shown)
            self.assertNotIn("Traceback", shown, "a traceback's header is not a timeout line: %r" % shown)

    def test_the_wait_for_room_ends_at_the_run_deadline(self):
        _, _, room, out = self.run_all({"test_busy.py": [(ASSERT, CROWDED), (ASSERT, CROWDED)]},
                                       env={"HARNESS_DEADLINE": str(time.time() + 60)})
        self.assertEqual(len(room.waits), 1, out)
        self.assertLessEqual(room.waits[0], 60, "the wait is cut to what the deadline leaves, not `_ROOM_WAIT_S`")

    def test_a_deadline_that_passed_during_the_pool_leaves_no_wait_and_skips_the_retry(self):
        def deadline_passes():
            os.environ["HARNESS_DEADLINE"] = str(time.time() - 1)

        code, calls, room, out = self.run_all({"test_hang.py": [(TIMEOUT, CROWDED), (TIMEOUT, CROWDED)]},
                                              env={"HARNESS_DEADLINE": str(time.time() + 3600)},
                                              after_first=deadline_passes)
        self.assertEqual(room.waits, [], "no wait runs past the deadline")
        self.assertEqual(calls["test_hang.py"], 1, "no retry starts past the deadline")
        self.assertIn("SKIPPED", out)
        self.assertNotIn("FAIL ", out)
        self.assertEqual(code, 3, out)

    def test_the_same_timeout_with_room_is_fail(self):
        code, calls, room, out = self.run_all({"test_hang.py": [(TIMEOUT, ROOMY), (TIMEOUT, ROOMY)]})
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL ", out)
        self.assertNotIn("CONTENDED", out)
        self.assertEqual(room.waits, [], "a red that ran with room has nothing to wait out")

    def test_a_contended_proof_names_what_ran_across_its_alone_run(self):
        # 12-17: hung proofs' leftover shells were the load that kept their retries crowded, and the report named
        # only a busy share, so the reader waited for a quiet machine instead of stopping them.
        code, _calls, room, out = self.run_all({"test_hang.py": [(TIMEOUT, CROWDED), (TIMEOUT, CROWDED)],
                                                 "test_red.py": [(ASSERT, ROOMY), (ASSERT, ROOMY)]})
        self.assertIn("bash.exe 9.0", out)
        self.assertEqual(room.watches, 1, "only a retry of a crowded red reads the process table")

    def test_a_contended_error_shows_the_line_that_names_it(self):
        code, _, _, out = self.run_all({"test_err.py": [(ERRORED, CROWDED), (ERRORED, CROWDED)]},
                                       durations={"test_err.py": 2.0})
        self.assertEqual(code, 2, out)
        for attempt in ("pool:", "alone:"):
            shown = next((ln for ln in out.splitlines() if ln.split("|", 1)[-1].strip().startswith(attempt)), "")
            self.assertIn("KeyError: 'X'", shown, "the attempt line names the failure, not the run's tally: %r" % shown)

    def test_an_assertion_red_that_repeats_alone_while_crowded_is_contended(self):
        code, _, _, out = self.run_all({"test_budget.py": [(ASSERT, CROWDED), (ASSERT, CROWDED)]},
                                       durations={"test_budget.py": 2.0})
        self.assertEqual(code, 2, out)
        self.assertIn("CONTENDED", out)
        self.assertNotIn("FAIL ", out)

    def test_a_red_with_no_recorded_pass_that_ran_crowded_is_still_retried(self):
        code, calls, _, out = self.run_all({"test_new.py": [(ASSERT, CROWDED), (PASS, ROOMY)]})
        self.assertEqual(code, 0, out)
        self.assertEqual(calls["test_new.py"], 2)

    def test_a_pool_red_that_ran_crowded_and_fails_alone_with_room_is_fail(self):
        code, _, _, out = self.run_all({"test_real.py": [(TIMEOUT, CROWDED), (TIMEOUT, ROOMY)]})
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL ", out)

    def test_a_pool_red_with_room_stays_fail_when_its_alone_retry_runs_crowded(self):
        code, _, _, out = self.run_all({"test_real.py": [(ASSERT, ROOMY), (ASSERT, CROWDED)]},
                                       durations={"test_real.py": 2.0})
        self.assertEqual(code, 1, out)
        self.assertNotIn("CONTENDED", out)

    def test_a_crowded_red_that_passes_alone_is_flaky_not_red(self):
        code, _, _, out = self.run_all({"test_load.py": [(ASSERT, CROWDED), (PASS, ROOMY)]},
                                       durations={"test_load.py": 2.0})
        self.assertEqual(code, 0, out)
        self.assertIn("FLAKY", out)

    def test_a_real_red_does_not_stop_the_retries_of_the_reds_that_ran_crowded(self):
        code, calls, _, out = self.run_all({
            "test_a_real.py": [(ASSERT, ROOMY), (ASSERT, ROOMY)],
            "test_b_load.py": [(ASSERT, CROWDED), (ASSERT, CROWDED)],
            "test_c_unlucky.py": [(ASSERT, ROOMY)]},
            durations={"test_a_real.py": 1.0, "test_b_load.py": 2.0, "test_c_unlucky.py": 3.0})
        self.assertEqual(code, 1, out)
        self.assertEqual(calls["test_b_load.py"], 2, "a load-suspect red is retried after the run is already red")
        self.assertEqual(calls["test_c_unlucky.py"], 1, "a red with room is not retried once the run is red")
        self.assertRegex(out, r"CONTENDED [\d.]+s \S*test_b_load\.py")
        self.assertRegex(out, r"FAIL [\d.]+s \S*test_a_real\.py")
        self.assertRegex(out, r"FAIL [\d.]+s \S*test_c_unlucky\.py")


    def test_an_also_proof_that_ran_crowded_gets_the_same_alone_retry(self):
        statuses, calls, room = self.run_selected(
            {"test_also.py": [(ASSERT, CROWDED), (ASSERT, CROWDED)]},
            durations={"test_also.py": 2.0}, no_retry=["test_also.py"])
        self.assertEqual(statuses["test_also.py"], "contended")
        self.assertEqual(calls["test_also.py"], 2, "a close's --also proof is retried alone when crowded")
        self.assertEqual(len(room.waits), 1, "the --also retry waits for room like any pool red")

    def test_an_also_proof_with_room_is_not_retried(self):
        statuses, calls, room = self.run_selected(
            {"test_also.py": [(ASSERT, ROOMY)]}, durations={"test_also.py": 2.0}, no_retry=["test_also.py"])
        self.assertEqual(statuses["test_also.py"], "fail")
        self.assertEqual(calls["test_also.py"], 1, "--also keeps its run-once shape when the machine had room")
        self.assertEqual(room.waits, [])

    def test_a_runner_inside_a_proof_leaves_the_room_judgement_to_its_parent(self):
        """A runner on a loaned lane (a proof driving the runner over its fixture) reads the battery's load, never its
        own: a wait for room spends the parent proof's deadline, and `contended` would replace the fixture's verdict."""
        statuses, calls, room = self.run_selected({"test_fixture.py": [(ASSERT, CROWDED), (ASSERT, CROWDED)]},
                                                  durations={"test_fixture.py": 2.0}, inherited=True)
        self.assertEqual(statuses["test_fixture.py"], "fail")
        self.assertEqual(room.waits, [], "a nested runner waits for no room")


class RoomReading(unittest.TestCase):
    """`machine_slots.Room` over a planted reading and clock."""

    def room(self, ticks, step=10.0):
        """A Room whose reads walk `ticks` ((busy, total) cumulative) and whose clock advances `step` per read."""
        reads, clock = iter(ticks), iter(i * step for i in range(10 ** 4))
        slept = []
        return slots.Room(read=lambda: next(reads, None), clock=lambda: next(clock), sleep=slept.append), slept

    def test_busy_is_the_cpu_share_between_the_mark_and_now(self):
        room, _ = self.room([(0, 0), (97, 100)])
        self.assertAlmostEqual(room.busy(room.mark()), 0.97)

    def test_an_unreadable_machine_or_a_window_under_the_minimum_has_no_reading(self):
        room, _ = self.room([None, (5, 10)])
        self.assertIsNone(room.busy(room.mark()))
        room, _ = self.room([(0, 0), (9, 10)], step=slots.MIN_WINDOW_S / 2)
        self.assertIsNone(room.busy(room.mark()))

    def test_wait_returns_once_a_whole_quiet_window_has_run_below_saturation(self):
        room, slept = self.room([(0, 0), (99, 100), (99, 100), (120, 200)])
        waited, found = room.wait(limit_s=600)
        self.assertTrue(found)
        self.assertEqual(len(slept), 2, "one saturated window, then one quiet window")

    def test_wait_gives_up_at_its_limit_and_says_no_room_came(self):
        room, slept = self.room([(i * 99, i * 100) for i in range(40)], step=15.0)
        waited, found = room.wait(limit_s=60)
        self.assertFalse(found)
        self.assertLessEqual(sum(slept), 60 + 15)

    def test_wait_with_no_budget_does_not_sleep(self):
        room, slept = self.room([(0, 0), (99, 100)])
        self.assertEqual(room.wait(limit_s=0), (0.0, False))
        self.assertEqual(slept, [])

    def test_a_machine_that_cannot_be_read_never_holds_a_wait(self):
        room, _ = self.room([])
        self.assertTrue(room.wait(limit_s=600)[1])

    def test_running_names_the_images_alive_from_the_watch_to_now(self):
        before = {(10, 1): ("bash.exe", 0), (11, 1): ("bash.exe", 0), (12, 1): ("MsMpEng.exe", 0),
                  (13, 1): ("python.exe", 0), (14, 1): ("git.exe", 0)}
        after = {(10, 1): ("bash.exe", 40 * 10 ** 7), (11, 1): ("bash.exe", 50 * 10 ** 7),
                 (12, 1): ("MsMpEng.exe", 20 * 10 ** 7), (14, 2): ("git.exe", 900 * 10 ** 7),
                 (15, 9): ("python.exe", 900 * 10 ** 7)}
        tables, clock = iter([before, after]), iter([0.0, 10.0])
        room = slots.Room(read=lambda: None, clock=lambda: next(clock), sleep=lambda _s: None,
                          table=lambda: next(tables))
        self.assertEqual(room.running(room.watch()), [["bash.exe", 9.0], ["MsMpEng.exe", 2.0]],
                         "a process started after the watch (the work measured, a reused pid) never counts")
        tables = iter([None, after])
        room = slots.Room(read=lambda: None, clock=lambda: 0.0, sleep=lambda _s: None, table=lambda: next(tables))
        self.assertIsNone(room.running(room.watch()), "a platform with no process table names nothing")

    def test_the_live_reading_is_a_cumulative_busy_and_total_pair(self):
        """The first step across the OS boundary: this machine answers with busy <= total, both growing."""
        first = slots.cpu_read()
        if first is None:
            self.skipTest("this platform exposes no CPU counter; the runner treats it as no reading")
        self.assertLessEqual(first[0], first[1])
        sum(range(10 ** 6))
        second = slots.cpu_read()
        self.assertGreaterEqual(second[1], first[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
