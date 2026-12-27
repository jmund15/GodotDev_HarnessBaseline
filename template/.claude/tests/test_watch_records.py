"""Proof cases for tools/watch_records.py: what wakes a session, that each event wakes once, and what a wake prints.

A wait runs in this process. Its sleep is the next step of the case, so an event lands between two polls, and a wait
that sleeps with no step left is `still waiting`: no case decides on elapsed time.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
import unittest.mock
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import ROOT, SID, JobPlant, process  # noqa: E402
import _hook_state  # noqa: E402
import job_state  # noqa: E402
import roster_watch  # noqa: E402
import wake_digest  # noqa: E402
import watch_records as watch  # noqa: E402

patch = unittest.mock.patch.object
BOUNDARY = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"durationMs": 30000}}
READ = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "plan.md"}}]}}
WRITE = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "o.md"}}]}}
CYCLE = [READ, BOUNDARY, READ, BOUNDARY]
PLAN = "plan-one"
REAL_ROSTERS = roster_watch.session_rosters


class StillWaiting(Exception):
    """The wait slept with nothing left to happen."""


class Base(unittest.TestCase):
    def setUp(self):
        self.plant = JobPlant()
        self.plant.__enter__()
        self.addCleanup(self.plant.__exit__)
        self.rosters = []

        def poll():
            return self.rosters
        poll.failure = None
        for stub in (patch(roster_watch, "session_rosters", lambda *_: poll),
                     patch(watch, "Lifetime", lambda session: SimpleNamespace(verdict=lambda: None, gone=None)),
                     patch(watch, "_transcript_path", lambda session: None),
                     patch(watch, "job_wake_lines", lambda folder: []),
                     patch(watch, "_past_runs", lambda progress, writer: (None, None))):
            stub.start()
            self.addCleanup(stub.stop)

    def drive(self, call, *steps):
        """What `call` prints; `steps` happen at its polls, one per sleep. None when it still waits after the last."""
        left, out = list(steps), io.StringIO()

        def sleep(_):
            if not left:
                raise StillWaiting()
            left.pop(0)()
        with patch(watch, "time", SimpleNamespace(time=time.time, sleep=sleep, strftime=time.strftime, gmtime=time.gmtime,
                                                  localtime=time.localtime)), contextlib.redirect_stdout(out):
            try:
                self.assertEqual(call(), 0)
            except StillWaiting:
                self.assertEqual(out.getvalue().replace("WAITING\n", ""), "", "a wait that stays prints nothing")
                return None
        return out.getvalue()

    def session(self, *steps, stop=True):
        """The session wait, whose Stop has listed the client's shells unless `stop` is False."""
        def armed():
            watch.record_shells(SID, {})
        return self.drive(lambda: watch.wait_session(SID), *([armed] if stop else []), *steps)

    def folder(self, *steps):
        """The wait of the one planted fan-out."""
        path, identity = watch.register_wait(self.plant.out, ["a"])
        return self.drive(lambda: watch.wait_fanout(self.plant.out, job_state.live_inventories(self.plant.out),
                                                    lambda: watch.deregister(path, identity)), *steps)

    def heads(self, text):
        """The event lines of a wake, without what it prints under and after them."""
        return [line for line in (text or "").splitlines()
                if line.split(" ")[0] in ("DONE", "ENDED", "DIED", "GONE", "STOPPED", "STALLED", "COMPACTING", "OVERDUE",
                                          "ROSTER", "NEVER", "NONE", "CHECKIN", "USAGE-LIMIT")]

    def news(self, *labels):
        """{label: whether its end wakes} of the planted jobs, absent for a job with no end to tell."""
        view = watch.View(self.plant.jobs())
        ends = {job_state.end_key(job): job.label for job in view.processes}
        return {ends[item.key]: item.wakes for item in watch.news(view) if item.key in ends}


class WhatWakes(Base):
    def test_the_last_end_of_a_group_wakes_and_a_failure_wakes_at_once(self):
        rows = {
            "alone": ([("a", "alone", 0), ("b", "alone", None)], {"a": True}),
            "group runs": ([("a", "g", 0), ("b", "g", None)], {"a": False}),
            "last of a group": ([("a", "g", 0), ("b", "g", 0), ("c", "h", None)], {"a": True, "b": True}),
            "failure": ([("a", "g", 3), ("b", "g", None)], {"a": True}),
            "other group": ([("a", "g", 0), ("b", "h", None)], {"a": True}),
        }
        for name, (jobs, told) in rows.items():
            with self.subTest(name), JobPlant() as plant:
                plant.fanout(*({"label": label, "group": group} for label, group, _ in jobs))
                for label, _, code in jobs:
                    plant.start(label)
                    if code is not None:
                        plant.end(label, code)
                self.plant = plant
                self.assertEqual(self.news(), told)

    def test_how_each_ending_reads_and_wakes(self):
        plant = self.plant
        rows = {
            "clean": (lambda: plant.end("clean"), True, "DONE clean exit=0"),
            "failed": (lambda: plant.end("failed", 1), True, "DONE failed exit=1"),
            "refused": (lambda: plant.end("refused", 12, ran=False, reason="no memory"), True, "ENDED refused exit=12 no memory"),
            "died": (lambda: plant.start("died", alive=False), True, "DIED died"),
            "stopped": (lambda: (plant.start("stopped", alive=False), job_state.append(SID, {"stopped": "L-stopped"})), False,
                        "STOPPED stopped"),
        }
        plant.fanout(*({"label": label, "group": "alone"} for label in rows))
        for label, (act, _, _) in rows.items():
            plant.start(label)
            act()
        view = watch.View(plant.jobs())
        for item, (label, (_, wakes, head)) in zip(watch.news(view), rows.items()):
            with self.subTest(label):
                self.assertEqual((item.wakes, item.head[:len(head)]), (wakes, head))

    def test_a_job_never_started_and_a_deleted_folder_wake(self):
        self.plant.fanout({"label": "a"}, alive=False)
        self.assertEqual(self.news(), {"a": True})
        os.rename(self.plant.out, self.plant.out + "-gone")
        self.assertEqual(self.news(), {"a": True})

    def test_a_refusal_behind_a_plans_usage_limit_wakes_only_as_the_last_of_its_group(self):
        """The runner writes `limitUntil` on a refusal made while its plan's limit stood; the job that met the limit
        ran, and carries none."""
        limited = {"ran": False, "limitUntil": int(time.time()) + 3600}
        for name, end, sibling, wakes in (("behind the limit", limited, None, False), ("met the limit", {}, None, True),
                                          ("refused for another reason", {"ran": False}, None, True),
                                          ("last", limited, 0, True)):
            with self.subTest(name), JobPlant() as plant:
                plant.fanout({"label": "a"}, {"label": "b"})
                plant.end("a", 10, **end)
                plant.start("b")
                if sibling is not None:
                    plant.end("b", sibling)
                self.plant = plant
                self.assertEqual(self.news()["a"], wakes)

    def test_a_job_its_fanout_holds_for_a_reset_is_waited_on_and_wakes_only_when_given_up(self):
        plant = self.plant
        plant.fanout({"label": "a"})
        plant.start("a")
        plant.journal("a", "usage-limit", transport="codex", resetsAt=0)
        held = "until plan codex resets at 00:10Z"
        self.assertIsNone(self.session(lambda: plant.end("a", 10, final=False), lambda: plant.row("a", hold=held)),
                          "the limit itself wakes nobody")
        with patch(watch, "CHECKIN_SECONDS", 0):
            text = self.session()
        self.assertNotIn("NONE", text)
        self.assertIn("WAITING-QUOTA a: ", text)
        self.assertIn(held, text)
        self.assertIn("STILL RUNNING 1", text)
        text = self.session(lambda: plant.row("a", hold=None, final=True))
        self.assertEqual(self.heads(text)[0], "DONE a exit=10")

    def test_a_job_started_again_after_a_limit_is_still_seen_to_its_end(self):
        plant = self.plant
        plant.fanout({"label": "a"})
        plant.start("a")

        def restart():
            plant.next_attempt("a", 2)
            plant.start("a", attempt=2)
        text = self.session(lambda: plant.end("a", 10, final=False), restart, lambda: plant.end("a", 3, attempt=2))
        self.assertEqual(self.heads(text)[0], "DONE a exit=3")

    def test_a_refusal_no_one_will_retry_wakes_while_the_job_that_met_the_limit_is_held(self):
        plant = self.plant
        plant.fanout({"label": "a"}, {"label": "b"}, {"label": "c"})
        plant.end("a", 10, ran=False, limitUntil=int(time.time()) + 3600)
        plant.start("b")
        plant.start("c")
        plant.end("b", 10, final=False)
        plant.row("b", hold="until the reset")
        self.assertEqual(self.news(), {"a": True})

    def test_a_queue_read_that_fails_is_said_once_and_is_not_none(self):
        def broken():
            raise AttributeError("module '_msys' has no attribute 'gone'")
        with patch(roster_watch, "session_rosters", REAL_ROSTERS), patch(roster_watch, "_bench", broken), \
                patch(roster_watch, "RECHECK_S", 0):
            text = self.session()
            self.assertEqual(text.count("has no attribute 'gone'"), 1)
            self.assertNotIn("NONE", text)
            self.plant.fanout({"label": "a"})
            self.plant.start("a")
            text = self.session(lambda: None, lambda: self.plant.end("a", 1))
            self.assertEqual(text.count("has no attribute 'gone'"), 1)

    def test_a_launch_its_caller_waited_for_is_its_callers_news(self):
        self.plant.direct("fore", detached=False)
        self.plant.direct("back")
        for label in ("fore", "back"):
            self.plant.start(label)
            self.plant.end(label, 1)
        self.assertEqual(self.news(), {"back": True})

    def test_a_stage_after_the_seats_holds_a_clean_end_and_no_failure(self):
        """A held end that were news would be told at any other wake, and the stage's own end would then wake nobody."""
        for alive, code, news in ((True, 0, {}), (False, 0, {"a": True}), (True, 2, {"a": True})):
            with self.subTest(alive=alive, code=code), JobPlant() as plant:
                plant.fanout({"label": "a"}, alive=alive, after_seats=True)
                plant.end("a", code)
                self.plant = plant
                self.assertEqual((self.news(), watch.View(plant.jobs()).live), (news, int(alive)))

    def test_a_stall_wakes_once_the_provider_is_silent_too(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        self.plant.journal("a", "stalled", idle=900)
        for age, wakes in ((5, False), (watch.UPSTREAM_LIVE_S + 1, True), (None, True)):
            with self.subTest(age=age), patch(job_state, "upstream_age", lambda job, age=age: age):
                view = watch.View(self.plant.jobs())
                self.assertEqual([item.head for item in watch.news(view)], ["STALLED a idle=900"] if wakes else [])
                self.assertIn("STALLED a idle=900", watch.standing(view.processes[0])[0])

    def test_a_job_that_compacts_and_rereads_with_nothing_saved_wakes(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        for rows, wakes in ((CYCLE, True), ([READ, BOUNDARY], False), ([READ, BOUNDARY, READ, WRITE, BOUNDARY], False)):
            with self.subTest(len(rows)):
                self.plant.stream("a", rows)
                self.assertEqual([item.head for item in watch.news(watch.View(self.plant.jobs()))],
                                 ["COMPACTING a compacted 2, re-read plan.md"] if wakes else [])

    def test_a_job_older_than_nine_in_ten_of_its_shape_wakes(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a", ago=1200)
        self.plant.stream("a", [READ])
        for p90, wakes in ((10, True), (30, False), (None, False)):
            with self.subTest(p90), patch(watch, "_past_runs", lambda progress, writer, p90=p90: ("writer", (12, p90))):
                self.assertEqual([item.key.split(":")[0] for item in watch.news(watch.View(self.plant.jobs()))],
                                 ["overdue"] if wakes else [])

    def test_a_workflow_agent_that_stalls_or_cycles_wakes_and_a_run_that_ended_does_not(self):
        run = self.plant.workflow(agents=[("x", "one", False, CYCLE), ("y", "two", False, [BOUNDARY]), ("z", "three", True, CYCLE)])
        old = time.time() - watch.WORKFLOW_STALL_SECONDS - 60
        os.utime(os.path.join(run, "agent-y.jsonl"), (old, old))
        first = watch.news(watch.View(self.plant.jobs()))
        self.assertEqual([item.head.split(" ")[0::3][:2] for item in first], [["COMPACTING", "one"], ["STALLED", "two"]])
        with open(os.path.join(run, "agent-y.jsonl"), "a", encoding="utf-8") as fh:
            fh.write("{}\n")
        os.utime(os.path.join(run, "agent-y.jsonl"), (old, old))
        self.assertNotEqual(watch.news(watch.View(self.plant.jobs()))[1].key, first[1].key, "a later stall is a new event")
        self.plant.workflow(status="completed", agents=[("x", "one", False, CYCLE)])
        self.assertEqual([item for item in watch.news(watch.View(self.plant.jobs()[1:]))], [])

    def test_a_workflow_agent_inside_a_tool_call_is_quiet_as_long_as_one_shell_call_may_run(self):
        call = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}}
        answer = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}
        past_request = watch.WORKFLOW_STALL_SECONDS + 60
        for rows, quiet, wakes in (([call], past_request, False),
                                   ([call], past_request + watch.SHELL_CALL_SECONDS, True),
                                   ([call, answer], past_request, True)):
            with self.subTest(rows=len(rows), quiet=quiet), JobPlant() as plant:
                run = plant.workflow(agents=[("y", "two", False, rows)])
                old = time.time() - quiet
                os.utime(os.path.join(run, "agent-y.jsonl"), (old, old))
                self.assertEqual([item.head.split(" ")[0] for item in watch.news(watch.View(plant.jobs()))],
                                 ["STALLED"] if wakes else [])

    def test_a_native_hand_off_nobody_issued_wakes(self):
        job_state.opened(SID, "native", "n1", file="native.args.json", labels=["a"])
        self.assertEqual(watch.news(watch.View(self.plant.jobs())), [])
        with patch(job_state, "HANDOFF_SECONDS", 0):
            self.assertEqual([item.wakes for item in watch.news(watch.View(self.plant.jobs()))], [True])


class OneWait(Base):
    def test_a_held_end_is_told_with_the_group_and_the_wait_ends_there(self):
        self.plant.fanout({"label": "a"}, {"label": "b"})
        self.plant.start("a")
        self.plant.start("b")
        steps = [lambda: self.plant.end("a"), lambda: None, lambda: self.plant.end("b")]
        text = self.folder(*steps)
        self.assertEqual(self.heads(text), ["DONE a exit=0", "DONE b exit=0"])
        self.assertTrue(text.rstrip().endswith("STILL RUNNING 0"))

    def test_a_failure_wakes_with_the_rest_still_running_and_names_the_call_that_waits_again(self):
        self.plant.fanout({"label": "a"}, {"label": "b"})
        self.plant.start("a")
        self.plant.start("b")
        text = self.folder(lambda: self.plant.end("a", 1))
        self.assertEqual(self.heads(text), ["DONE a exit=1"])
        self.assertIn("RUNNING b for 1 min", text)
        self.assertIn("STILL RUNNING 1\n", text)
        self.assertTrue(text.rstrip().splitlines()[-1].startswith("RE-ARM NOW: %s" % watch.wait_command(self.plant.out)))
        self.assertTrue(watch.wake_inflight(self.plant.state()) and not watch.wait_live(self.plant.state()))

    def test_no_event_is_told_twice_whichever_wait_finds_it(self):
        self.plant.fanout({"label": "a", "group": "alone"}, {"label": "b", "group": "alone"})
        self.plant.start("a")
        self.plant.start("b")
        self.plant.end("a", 1)
        self.assertEqual(self.heads(self.folder()), ["DONE a exit=1"])
        self.assertIsNone(self.folder(), "the next wait of the folder")
        self.assertIsNone(self.session(), "a session wait")
        self.assertEqual(self.heads(self.session(lambda: self.plant.end("b"))), ["DONE b exit=0"])
        self.assertEqual(self.heads(self.session()), ["NONE"])

    def test_ends_in_one_poll_arrive_in_one_wake(self):
        self.plant.fanout(*({"label": label, "group": "alone"} for label in "abc"))
        for label in "abc":
            self.plant.start(label)
        text = self.folder(lambda: [self.plant.end(label) for label in "abc"])
        self.assertEqual(self.heads(text), ["DONE %s exit=0" % label for label in "abc"])

    def test_a_job_moved_to_its_next_plan_does_not_wake(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")

        def moved():
            self.plant.fanout({"label": "a", "attempt": 2}, index=False)
            self.plant.start("a", attempt=2)
        text = self.folder(lambda: self.plant.end("a", 10, final=False), moved, lambda: self.plant.end("a", 0, attempt=2))
        self.assertEqual(self.heads(text), ["DONE a exit=0"])

    def test_the_check_in_counts_from_the_sessions_last_turn(self):
        self.plant.fanout({"label": "a"}, {"label": "b"})
        self.plant.start("a")
        self.plant.start("b")
        self.plant.end("a")
        with patch(watch, "CHECKIN_SECONDS", 0):
            text = self.folder()
        self.assertEqual([line.split(" ")[0] for line in self.heads(text)], ["DONE", "CHECKIN"])
        self.assertIn(watch.CHECKIN_RULE, text)
        now = time.time()
        with patch(watch, "_last_turn", lambda path: now), patch(watch, "CHECKIN_SECONDS", 60):
            self.assertIsNone(self.folder())

    def test_an_overdue_job_carries_the_rule_that_judges_it(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a", ago=1200)
        self.plant.stream("a", [READ])
        with patch(watch, "_past_runs", lambda progress, writer: ("writer", (12, 10))):
            text = self.folder()
            self.assertIsNone(self.folder(), "once per run")
        self.assertIn("OVERDUE a: 20 min", text)
        self.assertIn(watch.CHECKIN_RULE, text)

    def test_jobs_of_one_launch_that_run_long_wake_once(self):
        self.plant.fanout({"label": "a"}, {"label": "b"})
        for label, ago in (("a", 1200), ("b", 600)):
            self.plant.start(label, ago=ago)
            self.plant.stream(label, [READ])
        with patch(watch, "_past_runs", lambda progress, writer: ("writer", (12, 15))):
            self.assertIn("OVERDUE a: 20 min", self.folder())
        with patch(watch, "_past_runs", lambda progress, writer: ("writer", (12, 5))):
            self.assertIsNone(self.folder())

    def test_a_standing_condition_prints_at_a_wake_and_wakes_nobody(self):
        self.plant.fanout({"label": "a"}, {"label": "b"}, {"label": "c"})
        for label in "abc":
            self.plant.start(label)
        self.plant.journal("a", "waiting-memory", message="WAIT memory headroom")
        self.plant.journal("b", "usage-limit", transport="codex")
        self.assertIsNone(self.folder())
        text = self.folder(lambda: self.plant.end("c", 1))
        self.assertIn("USAGE-LIMIT b codex resets unknown", text)
        self.assertIn("WAITING-MEMORY a: WAIT memory headroom", text)

    def test_a_usage_limit_is_named_with_the_end_it_caused(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        self.plant.journal("a", "usage-limit", transport="codex", resetsAt=0)
        self.plant.end("a", 10)
        self.assertEqual(self.heads(self.folder()), ["DONE a exit=10", "USAGE-LIMIT a codex resets unknown"])

    def test_a_dead_jobs_processes_that_still_run_are_named(self):
        import reap
        self.plant.fanout({"label": "a"})
        self.plant.start("a", alive=False)
        table = {7001: {}, 7002: {}, 9: {}}
        with patch(reap, "process_table", lambda: table), patch(reap, "launch_census", lambda _: {"L-a": [7001, 7002, 9]}), \
                patch(reap, "is_server_image", lambda row: row is table[9]):
            text = self.folder()
        self.assertIn("tools/reap.py 7001 7002 --reason orphan", text)

    def test_the_projects_lines_for_the_jobs_folder_follow_its_end(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        self.plant.end("a")
        with patch(watch, "job_wake_lines", lambda folder: ["  ready: %s" % folder]):
            self.assertIn("  ready: %s" % self.plant.out, self.folder())

    def test_a_wait_outside_any_session_tells_each_event_once_itself(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        with unittest.mock.patch.dict(os.environ):
            del os.environ["CLAUDE_CODE_SESSION_ID"]
            self.assertEqual(self.heads(self.folder(lambda: self.plant.end("a"))), ["DONE a exit=0"])

    def test_a_native_call_ends_the_wait_and_leaves_the_rest_covered(self):
        path, identity = watch.register_wait(self.plant.out, ["a"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            watch.end_wait_unwaited(self.plant.out, 1, lambda: watch.deregister(path, identity))
        self.assertTrue(watch.WAKE_LINE.search(out.getvalue()) and "RE-ARM NOW" in out.getvalue())
        self.assertTrue(watch.wake_inflight(self.plant.state()))


class TheSessionWait(Base):
    def test_it_says_none_only_after_a_stop_listed_the_shells(self):
        self.assertIsNone(self.session(stop=False))
        self.assertEqual(self.session(), "NONE\n")

    def test_a_shell_is_live_work_until_the_client_lists_it_no_more(self):
        shell = lambda: watch.record_shells(SID, {"b1": "unit tests"})  # noqa: E731
        self.assertIsNone(self.session(shell, stop=False))
        self.assertEqual(self.session(shell, lambda: watch.record_shells(SID, {}), stop=False), "NONE\n")
        with patch(watch, "CHECKIN_SECONDS", 0):
            shell()
            self.assertIn("RUNNING shell b1 for 0 min: unit tests", self.session(shell, stop=False))

    def test_a_workflow_run_is_live_work_and_its_end_is_the_clients_notice(self):
        self.plant.workflow(agents=[("x", "one", False, [READ])])
        self.assertIsNone(self.session())
        self.assertEqual(self.session(lambda: self.plant.workflow(status="completed")), "NONE\n")

    def test_a_job_launched_after_the_arm_is_watched(self):
        self.assertEqual(self.heads(self.session(lambda: (self.plant.direct("late"), self.plant.start("late"),
                                                          watch.record_shells(SID, {})),
                                                 lambda: self.plant.end("late", 2), stop=False)), ["DONE late exit=2"])

    def test_the_jobs_of_a_session_taken_over_wake_the_new_one(self):
        other = "00000000-0000-4000-8000-00000000beef"
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        job_state.adopt(SID, other, lambda sid: True)
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": other}):
            text = self.drive(lambda: watch.wait_session(other), lambda: self.plant.end("a"))
        self.assertEqual(self.heads(text), ["DONE a exit=0"])

    def test_a_second_wait_stays_and_takes_over(self):
        self.plant.wait_line(session=True)

        def ended():
            _hook_state.update_json_locked(_hook_state.state_path(SID), lambda state: state.update(sidecar_watchers=[]))
        self.plant.direct("a")
        self.plant.start("a")
        self.assertIsNone(self.session(lambda: self.plant.end("a", 1), stop=False), "the first wait tells it")
        self.assertEqual(self.heads(self.session(ended, stop=False)), ["DONE a exit=1"])

    def test_a_dead_waits_registration_covers_nothing(self):
        self.plant.wait_line(session=True, alive=False)
        self.assertFalse(watch.session_armed(SID))
        self.assertEqual(self.session(), "NONE\n")

    def test_a_wake_unregisters_before_it_asks_for_the_next_wait(self):
        self.plant.direct("a")
        self.plant.start("a")
        seen = []

        class Out(io.StringIO):
            def write(self, text):
                if text.startswith("RE-ARM NOW"):
                    seen.append(watch._state(SID))
                return super().write(text)
        with patch(watch, "CHECKIN_SECONDS", 0), contextlib.redirect_stdout(Out()):
            watch.wait_session(SID)
        self.assertEqual((seen[0]["sidecar_watchers"], watch.wake_inflight(seen[0])), ([], True))
        self.assertIsNone(self.session())
        self.assertFalse(watch.wake_inflight(self.plant.state()), "a new wait ends the gap")

    def test_a_rosters_end_wakes_and_a_clean_one_waits_for_the_others(self):
        roster = lambda name, state: roster_watch.Roster({"roster": {"name": name, "state": state, "last": "x"}})  # noqa: E731

        def turn(*rosters):
            return lambda: self.rosters.__setitem__(slice(None), rosters)
        self.rosters[:] = [roster("r1", "LIVE"), roster("r2", "LIVE")]
        self.assertIsNone(self.session(turn(roster("r1", "DONE"), roster("r2", "LIVE"))))
        self.assertEqual(self.heads(self.session(turn(roster("r1", "HALTED"), roster("r2", "LIVE")))), ["ROSTER HALTED r1: x"])

    def test_a_wait_nobody_can_hear_ends(self):
        self.plant.direct("a")
        self.plant.start("a")
        with patch(watch, "Lifetime", lambda session: SimpleNamespace(verdict=lambda: "gone", gone="no host")):
            self.assertIn("HOST GONE: no host", self.session(stop=False))


class WhoHears(unittest.TestCase):
    def test_a_wait_outlives_neither_its_shell_nor_its_host(self):
        rows = {
            "both live": ({1: 5.0, 2: 6.0}, (2, 6.0), None),
            "shell gone": ({2: 6.0}, (2, 6.0), "shell"),
            "shell pid reused": ({1: 500.0, 2: 6.0}, (2, 6.0), "shell"),
            "host gone": ({1: 5.0}, (2, 6.0), "host"),
            "host pid reused": ({1: 5.0, 2: 600.0}, (2, 6.0), "host"),
            "host never seen": ({1: 5.0}, None, None),
        }
        for name, (live, anchor, reason) in rows.items():
            with self.subTest(name), patch(watch.os, "getppid", lambda: 1), patch(watch, "host_anchor", lambda sid: anchor):
                with patch(job_state, "process_started", {1: 5.0, 2: 6.0}.get):
                    life = watch.Lifetime(SID, now=0)
                with patch(job_state, "process_started", live.get):
                    self.assertIsNone(life.verdict(now=watch.HOST_CHECK_SECONDS / 2), "not yet its turn to look")
                    gone = life.verdict(now=watch.HOST_CHECK_SECONDS)
                    self.assertEqual(reason in gone if reason else gone, reason and True)

    def test_only_a_live_registry_row_of_this_session_is_its_host(self):
        ticks = lambda began: str(int((began + 11644473600) * 1e7))  # noqa: E731
        for name, row, found in (("live", {"pid": 2, "sessionId": SID, "procStart": ticks(50.0)}, (2, 50.0)),
                                 ("another session", {"pid": 2, "sessionId": "x", "procStart": ticks(50.0)}, None),
                                 ("reused", {"pid": 2, "sessionId": SID, "procStart": ticks(5.0)}, None),
                                 ("gone", {"pid": 3, "sessionId": SID, "procStart": ticks(50.0)}, None)):
            with self.subTest(name), patch(watch, "_registry_rows", lambda row=row: [row]), \
                    patch(job_state, "process_started", {2: 50.0}.get):
                self.assertEqual(watch.host_anchor(SID), found)

    def test_the_last_turn_is_the_newest_stamped_row(self):
        with JobPlant() as plant:
            path = os.path.join(plant.root, "t.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('{"timestamp": "2026-01-01T00:00:00Z"}\n{"timestamp": "2026-01-01T00:01:00Z"}\n' + '{"title": "x"}\n' * 9000)
            self.assertEqual(watch._last_turn(path), job_state.epoch("2026-01-01T00:01:00Z"))
            self.assertIsNone(watch._last_turn(path + ".absent"))


class WhoIsCovered(Base):
    def test_a_job_is_awaited_by_its_folder_and_label(self):
        out = self.plant.out
        for alive in (True, False):
            with self.subTest(alive=alive):
                _hook_state.update_json_locked(_hook_state.state_path(SID), lambda state: state.clear())
                self.plant.wait_line(labels=["a"], alive=alive)
                state = self.plant.state()
                self.assertEqual([watch.awaited(out, "a", state), watch.awaited(out + "/", "a", state), watch.awaited(out, "b", state),
                                  watch.awaited(out + "2", "a", state), watch.wait_live(state), watch.session_covered(state)],
                                 [alive, alive, False, False, alive, False])

    def test_a_wake_on_its_way_covers_the_session_for_a_day(self):
        watch.mark_inflight()
        state = self.plant.state()
        self.assertEqual([watch.session_covered(state), watch.session_watcher_live(state),
                          watch.wake_inflight(state, time.time() + job_state.DAY + 60)], [True, False, False])
        self.assertTrue(watch.clear_inflight(_hook_state.state_path(SID)))
        self.assertFalse(watch.clear_inflight(_hook_state.state_path(SID)))


class WhatALineSays(Base):
    def test_a_line_per_job_with_its_age_its_last_write_and_its_progress(self):
        self.plant.fanout({"label": "a"}, {"label": "q"}, {"label": "done"})
        self.plant.start("a", ago=1800)
        self.plant.end("done")
        self.plant.stream("a", [READ, BOUNDARY], quiet=0)
        for path in (self.plant.record("a") + ".journal.jsonl", os.path.join(self.plant.out, "a.stream")):
            os.utime(path, (time.time() - 300,) * 2)
        lines = watch.running_lines(watch.View(self.plant.jobs()))
        self.assertEqual(lines[0], "RUNNING a for 30 min, last write 5 min ago, compacted 1 (0.5 min compacting)")
        self.assertTrue(lines[1].startswith("  progress: tool calls"), lines[1])
        self.assertEqual(lines[2:], ["QUEUED q"])

    def test_a_workflow_and_a_roster_name_what_runs_inside(self):
        self.plant.workflow(ago=120, asked=[{"label": "one"}, {"label": "two"}, {"label": "three"}],
                            agents=[("x", "one", True, [READ]), ("y", "two", False, [READ, BOUNDARY])])
        roster = roster_watch.Roster({"roster": {"name": "r1", "state": "LIVE", "last": "CELL 3"},
                                      "cells": [("cell-1", self.plant.stream("cell", [READ, BOUNDARY]))]})
        lines = watch.running_lines(watch.View(self.plant.jobs(), [roster]))
        self.assertTrue(lines[0].startswith("RUNNING workflow probe wf_1 "))
        self.assertIn("for 2 min, agents 1 of 3 done; two compacted 1", lines[0])
        self.assertTrue(lines[1].startswith("  two: progress: "))
        self.assertEqual((lines[2], lines[-1]), ("RUNNING roster r1: CELL 3", "  cell-1 compacted 1 (0.5 min compacting)"))

    def test_an_unreadable_stream_says_so(self):
        self.plant.stream("a", [{"no": "type"}])
        self.assertEqual(watch.progress_clause(os.path.join(self.plant.out, "a.stream"), time.time()), "progress unreadable")


class TheNoticeText(unittest.TestCase):
    def test_only_the_wake_part_of_an_output_reaches_the_session(self):
        with JobPlant() as plant:
            path = os.path.join(plant.root, "x.output")
            rows = {"a wake": ("launch lines\nWAITING\nDONE a exit=0\nSTILL RUNNING 0\n", "DONE a exit=0\nSTILL RUNNING 0"),
                    "no wake": ("some test output\n", None)}
            for name, (text, shown) in rows.items():
                with self.subTest(name), open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                self.assertEqual(watch.wake_text(path), shown)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("WAITING\n" + "a line of news\n" * 2000 + "STILL RUNNING 1\n")
            text = watch.wake_text(path)
            self.assertTrue(len(text) <= watch.HOOK_TEXT_CAP and path in text)
            self.assertIsNone(watch.wake_text(path + ".absent"))


class ThePane(Base):
    def test_a_frame_prints_when_its_lines_change_or_its_heartbeat_is_due(self):
        self.assertEqual([watch.pane_due(("a",), None, 0, 1), watch.pane_due(("a",), ("a",), 100, 101),
                          watch.pane_due(("b",), ("a",), 100, 101),
                          watch.pane_due(("a",), ("a",), 100, 100 + watch.PANE_HEARTBEAT_SECONDS)], [True, False, True, True])

    def test_it_shows_the_running_lines_and_ends_idle(self):
        self.plant.direct("a")
        self.plant.start("a")
        with patch(watch, "PANE_IDLE_SECONDS", 0):
            text = self.drive(lambda: watch.pane_main(SID), lambda: None, lambda: self.plant.end("a"))
        self.assertEqual(text.count("RUNNING a"), 1, "an unchanged frame is not printed again")
        self.assertIn(watch.PANE_COMMAND, text.splitlines()[-1])
        self.assertNotIn(watch.PANE_KEY, self.plant.state())

    def test_a_second_pane_leaves_the_first_alone(self):
        _hook_state.update_json_locked(_hook_state.state_path(SID), lambda state: state.update({watch.PANE_KEY: process()}))
        self.assertIn("COVERED", self.drive(lambda: watch.pane_main(SID)))
        self.assertIn(watch.PANE_KEY, self.plant.state())

    def test_a_wake_asks_for_a_pane_while_work_is_live_and_none_runs(self):
        for live, pane, asks in ((1, None, True), (0, None, False), (1, process(), False), (1, process(False), True)):
            with self.subTest(live=live, pane=pane):
                _hook_state.update_json_locked(_hook_state.state_path(SID), lambda state: state.update({watch.PANE_KEY: pane}))
                self.assertEqual(any(watch.PANE_COMMAND in line for line in watch._closing(SID, live)), asks)


class TheCommandLine(unittest.TestCase):
    def test_it_runs_as_a_command(self):
        with JobPlant() as plant:
            plant.stream("a", [READ])
            tool = os.path.join(ROOT, "tools", "watch_records.py")
            run = lambda *args, **env: subprocess.run([sys.executable, tool, *args], capture_output=True, text=True,  # noqa: E731
                                                      encoding="utf-8", env={**os.environ, **env})
            digest = run("--digest", plant.record("a"))
            self.assertEqual((digest.returncode, "Traceback" in digest.stderr), (0, False), digest.stderr)
            self.assertEqual([run(*args, **env).returncode for args, env in (
                (["--session"], {}), (["--digest"], {}), (["some.record.json"], {}),
                (["--session", "--wake"], {"CLAUDE_CODE_SESSION_ID": ""}))], [2, 2, 2, 2])


if __name__ == "__main__":
    unittest.main()
