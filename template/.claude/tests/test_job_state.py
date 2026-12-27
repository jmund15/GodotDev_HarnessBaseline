"""Proof cases for tools/job_state.py: what each job a session started is doing, from the files its launcher wrote."""
import json
import os
import sys
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _job_plant import SID, JobPlant, process  # noqa: E402
import _hook_state  # noqa: E402
import job_state  # noqa: E402

OTHER = "00000000-0000-4000-8000-00000000beef"
BOUNDARY = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"durationMs": 30000}}


def read(path):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": path}}]}}


WRITE = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "o.md"}}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.plant = JobPlant()
        self.plant.__enter__()
        self.addCleanup(self.plant.__exit__)


class AJobsState(Base):
    def test_a_fanout_jobs_state_is_its_journals_last_word(self):
        plant = self.plant
        rows = {
            "queued": (lambda label: None, "queued", None),
            "running": (lambda label: plant.start(label), "running", None),
            "waiting": (lambda label: (plant.start(label), plant.journal(label, "waiting-memory", message="WAIT")), "waiting", None),
            "admitted": (lambda label: (plant.start(label), plant.journal(label, "waiting-memory", message="WAIT"),
                                        plant.start(label)), "running", None),
            "clean": (lambda label: (plant.start(label), plant.end(label, 0)), "ended", "0"),
            "failed": (lambda label: (plant.start(label), plant.end(label, 3)), "ended", "3"),
            "refused": (lambda label: plant.end(label, 15, ran=False, reason="paid already"), "ended", "15"),
            "relaunched": (lambda label: (plant.start(label), plant.end(label, 1), plant.start(label)), "running", None),
            "died": (lambda label: plant.start(label, alive=False), "died", None),
        }
        plant.fanout(*({"label": label} for label in rows))
        for label, (act, _, _) in rows.items():
            act(label)
        for label, (_, state, code) in rows.items():
            with self.subTest(label):
                job = plant.job(label)
                self.assertEqual((job.state, job.code), (state, code))
        self.assertEqual({job.label for job in plant.jobs() if job.failed}, {"failed", "refused", "died"})
        self.assertEqual((plant.job("refused").ran, plant.job("refused").reason), (False, "paid already"))

    def test_a_running_job_has_a_child_only_once_its_runner_started_one(self):
        plant = self.plant
        plant.fanout({"label": "a"})
        plant.start("a")
        record = plant.job("a").record
        self.assertFalse(job_state.Run(record).child, "a runner at its checks is not past them")
        plant.journal("a", "child-started")
        self.assertTrue(job_state.Run(record).child)
        plant.start("a")  # a relaunch on the same record starts at its checks again
        self.assertFalse(job_state.Run(record).child)

    def test_a_job_a_gone_fanout_never_started_is_unstarted(self):
        self.plant.fanout({"label": "a"}, {"label": "b"}, alive=False)
        self.plant.start("a")
        self.assertEqual([job.state for job in self.plant.jobs()], ["running", "unstarted"])

    def test_a_job_its_fanout_decided_not_to_run_ends_with_that_reason_while_the_fanout_lives(self):
        self.plant.fanout({"label": "a", "refused": "not run: plan p has no room"}, {"label": "b"})
        a, b = self.plant.jobs()
        self.assertEqual((a.state, a.reason, a.ran, a.failed), ("unstarted", "not run: plan p has no room", False, True))
        self.assertEqual(b.state, "queued")
        job_state.heard(SID, a.record)
        self.assertEqual(job_state.book(SID).told, {job_state.end_key(a)})

    def test_a_job_whose_folder_was_deleted_is_lost(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        os.rename(self.plant.out, self.plant.out + "-gone")
        self.assertEqual([(job.label, job.state) for job in self.plant.jobs()], [("a", "lost")])

    def test_a_direct_launch_with_no_journal_is_queued_then_lost(self):
        self.plant.direct("new", ago=5)
        self.plant.direct("old", ago=job_state.HANDOFF_SECONDS + 5)
        self.assertEqual([job.state for job in self.plant.jobs()], ["queued", "lost"])

    def test_an_end_is_over_only_once_nothing_will_start_the_job_again(self):
        """However long ago it ended: a fan-out holds a limited job for hours."""
        hold = "until plan p resets"
        for name, alive, final, held, state in (
                ("its fan-out has not said", True, False, None, "running"),
                ("its fan-out holds it", True, False, hold, "waiting"),
                ("its fan-out is done with it", True, True, None, "ended"),
                ("its fan-out is gone", False, False, hold, "ended")):
            with self.subTest(name), JobPlant() as plant:
                plant.fanout({"label": "a"}, alive=alive)
                plant.start("a", ago=40000)
                plant.end("a", 10, ago=36000, final=final)
                plant.row("a", hold=held)
                job = plant.job("a")
                self.assertEqual((job.state, job.live), (state, state != "ended"))
                if state == "waiting":
                    self.assertIn(hold, job.waiting["message"])

    def test_a_held_job_stays_in_sight_through_every_limit(self):
        plant = self.plant
        plant.fanout({"label": "a"})
        plant.start("a")
        for attempt in (1, 2, 3):
            with self.subTest(attempt=attempt):
                plant.end("a", 10, attempt=attempt, final=False)
                plant.row("a", hold="until the reset")
                self.assertEqual(plant.job("a").state, "waiting")
                plant.next_attempt("a", attempt + 1)
                self.assertEqual(plant.job("a").state, "queued")
                plant.start("a", attempt=attempt + 1)
                self.assertEqual(plant.job("a").state, "running")
        plant.end("a", 10, attempt=4)
        self.assertEqual((plant.job("a").state, plant.job("a").id), ("ended", "L-a#4"))

    def test_a_job_held_before_it_ever_started_waits_and_one_given_up_unrun_is_unstarted(self):
        plant = self.plant
        plant.fanout({"label": "a"}, {"label": "b"})
        plant.row("a", hold="until plan p resets")
        plant.row("b", final=True)
        self.assertEqual([job.state for job in plant.jobs()], ["waiting", "unstarted"])

    def test_a_record_read_while_its_job_may_start_again_is_not_the_jobs_end(self):
        """`heard` marks an end told; told early, the fan-out giving up would wake nobody."""
        for code, told in ((10, False), (0, True), (1, True)):
            with self.subTest(code=code), JobPlant() as plant:
                plant.fanout({"label": "a"})
                plant.start("a")
                plant.end("a", code, final=False)
                job_state.heard(SID, plant.record("a"))
                self.assertEqual(bool(job_state.book(SID).told), told)

    def test_a_stage_after_the_seats_holds_their_ends_while_the_fanout_lives(self):
        for alive in (True, False):
            with self.subTest(alive=alive), JobPlant() as plant:
                plant.fanout({"label": "a"}, alive=alive, after_seats=True)
                plant.start("a")
                plant.end("a")
                self.assertEqual(plant.job("a").held, alive)

    def test_a_jobs_age_counts_from_its_start_and_includes_its_wait_for_room(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a", ago=900)
        self.plant.journal("a", "waiting-memory", ago=890, message="WAIT")
        self.plant.start("a", ago=100)
        self.assertAlmostEqual(time.time() - self.plant.job("a").began, 900, delta=5)

    def test_a_job_on_a_new_attempt_reads_its_new_record_and_is_a_new_end(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        self.plant.end("a", 10)
        first = job_state.end_key(self.plant.job("a"))
        self.plant.fanout({"label": "a", "attempt": 2}, index=False)
        self.plant.start("a", attempt=2)
        job = self.plant.job("a")
        self.assertEqual((job.state, len(self.plant.jobs())), ("running", 1))
        self.assertNotEqual(job_state.end_key(job), first)

    def test_stall_and_usage_rows_stand_until_the_run_resumes_or_starts_again(self):
        self.plant.fanout({"label": "a"})
        self.plant.start("a")
        self.plant.journal("a", "stalled", idle=900)
        self.plant.journal("a", "usage-limit", transport="codex")
        self.assertEqual((self.plant.job("a").stalled["idle"], self.plant.job("a").usage["transport"]), (900, "codex"))
        self.plant.journal("a", "resumed", idle=901)
        self.assertIsNone(self.plant.job("a").stalled)
        self.plant.start("a")
        self.assertIsNone(self.plant.job("a").usage)

    def test_a_reused_pid_is_not_the_launcher(self):
        now = time.time()
        for began, gone in ((None, True), (0.0, False), (now - 9, False), (now, False), (now + 30, True)):
            with self.subTest(began=began), unittest.mock.patch.object(job_state, "process_started", lambda pid: began):
                self.assertEqual(job_state.process_gone(1, now), gone)

    def test_a_line_that_names_no_process_is_unknown(self):
        self.assertEqual([job_state.line_gone(line) for line in (process(), process(False), "", None, "2026-01-01T00:00:00Z")],
                         [False, True, None, None, None])

    def test_ended_code(self):
        self.plant.start("run")
        self.plant.start("done")
        self.plant.end("done", 7)
        self.plant.start("again")
        self.plant.end("again", 1)
        self.plant.start("again")
        for name, row in (("native", {"native": True, "exitCode": 0}), ("plain", {"exitCode": 0})):
            with open(self.plant.record(name), "w", encoding="utf-8") as fh:
                json.dump(row, fh)
        self.assertEqual([job_state.ended_code(self.plant.record(name)) for name in
                          ("run", "done", "again", "native", "plain", "absent")], [None, "7", None, "0", None, None])

    def test_what_a_launch_waits_for(self):
        self.plant.start("m")
        self.plant.journal("m", "waiting-memory", message="WAIT memory headroom")
        self.plant.start("q")
        self.plant.journal("q", "waiting-quota", message="resets in 3600s")
        self.plant.start("r")
        self.assertEqual([job_state.waiting_text(self.plant.record(name)) for name in "mqr"],
                         ["WAIT memory headroom", "waiting-quota: resets in 3600s", None])


class TheIndex(Base):
    def test_a_line_opens_once_per_launch_and_closes(self):
        self.plant.direct("a")
        self.plant.direct("b")
        self.plant.start("a")
        job_state.append(SID, {"closed": [self.plant.job("a").line]})
        self.assertEqual(([job.label for job in self.plant.jobs()], [job.label for job in self.plant.jobs(True)]),
                         (["b"], ["a", "b"]))

    def test_a_fanouts_job_is_listed_once_though_its_launch_wrote_a_line_too(self):
        self.plant.fanout({"label": "a"})
        with unittest.mock.patch.dict(os.environ, {"SIDECAR_FANOUT_ID": "F1"}):
            job_state.open_run(SID, "L-a", self.plant.record("a"), label="a", model="model-two", effort="low", plan="codex", writer=True)
        self.plant.start("a")
        job = self.plant.job("a")
        self.assertEqual((len(self.plant.jobs()), job.model, job.effort, job.plan, job.writer), (1, "model-two", "low", "codex", True))

    def test_no_line_for_a_launch_with_no_record_no_session_or_an_owner_of_its_own(self):
        job_state.open_run(SID, "L", "", label="a")
        job_state.open_run("", "L", self.plant.record("a"), label="a")
        with unittest.mock.patch.dict(os.environ, {"SIDECAR_DISPATCH_OWNER": "bench"}):
            job_state.open_run(SID, "L", self.plant.record("a"), label="a")
        self.assertEqual(self.plant.jobs(True), [])

    def test_each_key_is_told_to_one_reader(self):
        self.assertEqual(job_state.tell(SID, ["x", "y", "x"]), {"x", "y"})
        self.assertEqual(job_state.tell(SID, ["y", "z"]), {"z"})
        self.assertEqual(job_state.book(SID).told, {"x", "y", "z"})

    def test_a_session_that_read_an_end_itself_is_not_told_it(self):
        self.plant.direct("a")
        self.plant.start("a")
        job_state.heard(SID, self.plant.record("a"))
        self.assertEqual(job_state.book(SID).told, set())
        self.plant.end("a")
        job_state.heard(SID, self.plant.record("a"))
        self.assertEqual(job_state.book(SID).told, {job_state.end_key(self.plant.job("a"))})

    def test_a_refusal_its_launch_call_printed_is_known_at_once(self):
        """The call prints it while the fan-out still lives and has not yet said it is done with the job."""
        self.plant.fanout({"label": "a"})
        self.plant.end("a", 15, ago=0, ran=False, final=False)
        self.assertTrue(self.plant.job("a").live)
        job_state.heard(SID, self.plant.record("a"))
        self.assertIn(job_state.end_key(self.plant.job("a")), job_state.book(SID).told)

    def test_a_job_the_session_stopped_says_so(self):
        self.plant.fanout({"label": "a"}, {"label": "b"})
        job_state.append(SID, {"stopped": "L-a"})
        self.assertEqual([job.stopped for job in self.plant.jobs()], [True, False])

    def test_a_half_written_line_costs_only_itself(self):
        self.plant.direct("a")
        with open(job_state.index_path(SID), "a", encoding="utf-8") as fh:
            fh.write('{"open": "run", "id": "cut')
        self.plant.direct("b")
        self.assertEqual([job.label for job in self.plant.jobs()], ["a", "b"])

    def test_a_fanouts_own_jobs_are_never_launches_to_show(self):
        self.plant.fanout({"label": "a"})
        with unittest.mock.patch.dict(os.environ, SIDECAR_FANOUT_ID="F1"):
            self.plant.direct("a")
        self.assertEqual(job_state.unshown(SID), ["F1"])
        job_state.append(SID, {"closed": ["F1"]})
        self.assertEqual(job_state.unshown(SID), [])

    def test_an_event_of_no_session_is_nobodys_news(self):
        self.assertEqual((job_state.tell(None, ["end:x"]), os.listdir(_hook_state.state_dir())), (set(), []))

    def test_the_ratings_read_every_run_this_session_started_and_no_adopted_one(self):
        self.plant.direct("a")
        job_state.append(SID, {"open": "run", "id": "b", "record": self.plant.record("b"), "adopted": OTHER})
        self.assertEqual([line["label"] for line in job_state.launches(SID).values()], ["a"])

    def test_an_index_no_session_wrote_to_for_a_season_is_swept(self):
        old = job_state.index_path(OTHER)
        job_state.append(OTHER, {"told": ["x"]})
        os.utime(old, (time.time() - (job_state.KEEP_DAYS + 1) * job_state.DAY,) * 2)
        self.plant.direct("a")
        self.assertEqual((os.path.exists(old), os.path.exists(job_state.index_path(SID))), (False, True))


class ATakeOver(Base):
    def setUp(self):
        super().setUp()
        self.plant.fanout({"label": "a"}, {"label": "b"})
        self.plant.start("a")
        self.plant.start("b")
        self.plant.end("b", 1)
        self.plant.direct("c")
        self.plant.start("c")
        self.plant.direct("d")
        self.plant.start("d")
        self.plant.end("d")

    def test_a_gone_sessions_running_jobs_move_and_what_was_over_is_not_news(self):
        moved = job_state.adopt(SID, OTHER, lambda sid: sid == SID)
        self.assertEqual([job.label for job in moved], ["a", "c"])
        self.assertEqual({job.label for job in job_state.jobs(OTHER) if job.live}, {"a", "c"})
        told = job_state.book(OTHER).told
        self.assertEqual(("end:L-b#1" in told, "end:L-d#1" in told), (False, True), "b's fan-out moved, d was over")
        self.assertEqual([job.label for job in self.plant.jobs()], ["d"])
        self.assertEqual(job_state.launches(OTHER), {}, "the launching session rates them")
        self.assertEqual(job_state.adopt(SID, OTHER, lambda sid: True), [], "nothing is left to move")

    def test_a_fanout_moves_whole_with_the_ends_nobody_heard(self):
        self.plant.fanout({"label": "s", "group": "g"}, {"label": "t", "group": "g"}, ident="F2")
        self.plant.end("s")
        self.plant.start("t")
        self.plant.fanout({"label": "seat"}, ident="F3", after_seats=True)
        self.plant.end("seat")
        self.assertLessEqual({"t", "seat"}, {job.label for job in job_state.adopt(SID, OTHER, lambda sid: True)})
        self.assertFalse(job_state.book(OTHER).told & {"end:L-s#1", "end:L-seat#1"}, "the new session has them to hear")

    def test_a_session_with_a_live_host_keeps_its_jobs(self):
        self.assertEqual(job_state.adopt(SID, OTHER, lambda sid: False), [])
        self.assertEqual(job_state.adopt(SID, SID, lambda sid: True), [])
        self.assertEqual(job_state.jobs(OTHER), [])


class OtherKinds(Base):
    def test_a_folders_live_fanouts_else_its_newest(self):
        for ident, alive in (("F1", False), ("F2", False), ("F3", True)):
            self.plant.fanout({"label": ident}, ident=ident, alive=alive)
        with open(os.path.join(self.plant.out, "fanout-x.inventory.json"), "w", encoding="utf-8") as fh:
            json.dump({"fanoutId": "x", "jobs": [{"label": "stub", "recordPath": "stub"}]}, fh)  # one launch's own stub
        shown = lambda: [doc["fanoutId"] for _, doc in job_state.live_inventories(self.plant.out)]  # noqa: E731
        self.assertEqual(shown(), ["F3"])
        self.plant.start("F1")
        self.assertEqual(sorted(shown()), ["F1", "F3"])
        self.plant.end("F1")
        self.plant.fanout({"label": "F3"}, ident="F3", alive=False)
        self.assertEqual(shown(), ["F3"])

    def test_a_native_hand_off_loses_the_labels_a_later_launch_took(self):
        args = os.path.join(self.plant.out, "native.args.json")
        job_state.opened(SID, "native", "n1", file=args, labels=["a", "b", "c"])
        native = lambda: next(job for job in self.plant.jobs() if job.kind == "native")  # noqa: E731
        self.assertEqual((native().labels, native().lapsed), (["a", "b", "c"], False))
        self.plant.direct("a", ago=-1)
        self.assertEqual(native().labels, ["b", "c"])
        self.plant.workflow("wf_other", asked=[{"label": "b"}], ago=-1)
        self.assertEqual(native().labels, ["c"])
        self.plant.workflow("wf_taken", file=args, ago=-1)
        self.assertEqual(native().labels, [])

    def test_a_native_hand_off_lapses(self):
        with unittest.mock.patch.object(job_state.time, "time", lambda now=time.time() - job_state.HANDOFF_SECONDS - 1: now):
            job_state.opened(SID, "native", "n1", file="native.args.json", labels=["a"])
        self.assertTrue(self.plant.jobs()[0].lapsed)

    def test_a_workflow_run(self):
        self.plant.workflow("live", agents=[("x", "one", True, []), ("y", "two", False, [])])
        self.plant.workflow("done", status="completed", result={"spillDir": "spill"})
        silent = self.plant.workflow("silent", ago=2 * job_state.DAY)
        os.utime(os.path.join(silent, "journal.jsonl"), (time.time() - 2 * job_state.DAY,) * 2)
        live, done, silent = self.plant.jobs()
        self.assertEqual((live.live, done.live, silent.live), (True, False, False))
        self.assertEqual((live.agents(), live.folder(), done.folder()),
                         ([("x", "one", True), ("y", "two", False)], None, "spill"))

    def test_a_retried_workflow_job_is_one_job_on_its_latest_attempt(self):
        folder = self.plant.workflow("wf")
        rows = [{"type": "started", "key": "k", "agentId": "a1", "label": "one"}, {"type": "failed", "key": "k", "agentId": "a1"},
                {"type": "started", "key": "k", "agentId": "a2", "label": "one"}, {"type": "result", "key": "k", "agentId": "a2"}]
        for count, expected in ((2, ("a1", "one", True)), (3, ("a2", "one", False)), (4, ("a2", "one", True))):
            with open(os.path.join(folder, "journal.jsonl"), "w", encoding="utf-8") as fh:
                fh.writelines(json.dumps(row) + "\n" for row in rows[:count])
            self.assertEqual(self.plant.jobs()[0].agents(), [expected])

    def test_a_compaction_that_gained_no_ground_names_what_was_read_again(self):
        rows = {
            "none": ([read("a.md")], 0, None, False),
            "once": ([read("a.md"), BOUNDARY], 1, None, False),
            "ground": ([read("a.md"), BOUNDARY, read("a.md"), read("new.md"), BOUNDARY], 2, None, False),
            "cycle": ([read("a.md"), BOUNDARY, read("a.md"), BOUNDARY], 2, "a.md", False),
            "saved": ([read("a.md"), BOUNDARY, read("a.md"), WRITE, BOUNDARY], 2, "a.md", True),
        }
        for name, (stream, count, again, saved) in rows.items():
            with self.subTest(name):
                seen = job_state.compaction(self.plant.stream(name, stream))
                self.assertEqual((seen["count"], seen["reread"], seen["saved"], seen["minutes"]),
                                 (count, again, saved, count / 2 if count else None))

    def test_the_providers_last_traffic_belongs_to_this_run(self):
        root = os.path.join(self.plant.root, "traffic")
        for session, ago in (("s-old", 5), ("s-new", 30)):
            os.makedirs(os.path.join(root, session, "0001"))
            path = os.path.join(root, session, "0001", "x.json")
            open(path, "w").close()
            os.utime(path, (time.time() - ago,) * 2)
        self.plant.fanout({"label": "a"})
        self.plant.start("a", ago=60)
        self.plant.stream("a", [{"session_id": "s-old"}, {"session_id": "s-new"}])
        self.assertIsNone(job_state.upstream_age(self.plant.job("a")), "a run that journaled no capture has none")
        self.plant.journal("a", "upstream", traffic=root)
        self.assertAlmostEqual(job_state.upstream_age(self.plant.job("a")), 30, delta=5)
        self.plant.stream("a", [{"session_id": "s-old"}], quiet=600)
        self.assertIsNone(job_state.upstream_age(self.plant.job("a")), "an earlier attempt's stream")

    def test_a_shared_stream_is_found_from_any_attempts_record(self):
        path = self.plant.stream("a")
        self.assertEqual([job_state.stream_of(self.plant.record("a", n)) for n in (1, 2)], [path, path])


class RunningJobs(Base):
    """The machine's running jobs, over every session's index: what a plan's load and the duplicate refusal read."""

    def job(self, label, session=SID, state="running", **facts):
        """One direct launch: its index line in `session`, its journal in `state`."""
        record = self.plant.record(label)
        job_state.open_run(session, "L-" + label, record, label=label, brief=self.brief(), **facts)
        if state != "queued":
            self.plant.start(label, alive=state != "died")
        if state == "ended":
            self.plant.end(label, 0)
        if state == "waiting":
            self.plant.journal(label, "waiting-memory", message="WAIT")
        return record

    def brief(self, name="brief.md"):
        return os.path.join(self.plant.root, name)

    def labels(self, hits):
        return sorted(line["label"] for line, *_ in hits)

    def test_a_job_runs_until_its_journal_ends_it_or_its_process_is_gone(self):
        for label, state in (("a", "running"), ("b", "waiting"), ("c", "ended"), ("d", "died"), ("e", "queued")):
            self.job(label, state=state)
        self.job("peer", session=OTHER)
        self.assertEqual(self.labels(job_state.running()), ["a", "b", "peer"])

    def test_a_job_two_indexes_name_runs_once(self):
        record = self.job("a")
        job_state.open_run(OTHER, "L-a", record, label="a")
        self.assertEqual(self.labels(job_state.running()), ["a"])

    def test_a_duplicate_is_the_same_job_on_the_same_prompt(self):
        record = self.job("a", session=OTHER)
        for name, key, want in (
                ("the prompt alone", {}, ["a"]),
                ("the same label", {"label": "a", "record": self.plant.record("new")}, ["a"]),
                ("the same record", {"label": "b", "record": record}, ["a"]),
                ("another job sharing the brief", {"label": "b", "record": self.plant.record("b")}, []),
                ("another prompt", {"prompt": self.brief("other.md"), "label": "a"}, []),
                ("its own launch", {"label": "a", "launch": "L-a"}, [])):
            with self.subTest(name):
                self.assertEqual(self.labels(job_state.duplicates(**{"prompt": self.brief(), **key})), want)

    @unittest.skipUnless(os.name == "nt", "path case and separators are Windows'")
    def test_a_prompt_is_one_file_however_its_path_is_spelled(self):
        self.job("a")
        self.assertEqual(self.labels(job_state.duplicates(self.brief().upper().replace("\\", "/"))), ["a"])

    def test_a_finished_or_dead_job_is_no_duplicate(self):
        self.job("done", state="ended")
        self.job("gone", state="died")
        self.assertEqual(job_state.duplicates(self.brief()), [])

    def test_a_resume_of_a_session_a_running_job_resumes_is_a_duplicate(self):
        self.job("a", resume="sess-abc")
        self.assertEqual(self.labels(job_state.duplicates(resume="sess-abc", label="other")), ["a"])
        self.assertEqual(job_state.duplicates(resume="sess-xyz"), [])

    def test_a_fanouts_siblings_are_no_duplicates(self):
        with unittest.mock.patch.dict(os.environ, {"SIDECAR_FANOUT_ID": "fan-a"}):
            self.job("a")
        self.assertEqual(job_state.duplicates(self.brief(), fanout="fan-a"), [])
        self.assertEqual(self.labels(job_state.duplicates(self.brief(), fanout="fan-b")), ["a"])



if __name__ == "__main__":
    unittest.main()
