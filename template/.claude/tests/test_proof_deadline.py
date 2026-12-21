"""A proof's deadline: its base — a cap, else three times its last whole pass, else the default — and the run's
live pace that stretches it while it runs. `scripts/harness_tests.py` and the pytest bridge (`tests/conftest.py`)
make the same decisions, so a proof times out only when it is slower than its peers on that run.

RED before the bridge had them: under machine load the main check killed proofs at the flat bound while its
passing proofs ran well over their recorded time.

    python3 .claude/tests/test_proof_deadline.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
for folder in ("scripts", "tools", "hooks"):
    sys.path.insert(0, os.path.join(CLAUDE, folder))
import harness_tests as runner  # noqa: E402
from _proof_runner import deadline  # noqa: E402

# The bridge is a conftest, not an importable module: loaded by path, as pytest loads it.
_spec = importlib.util.spec_from_file_location("bridge_conftest", os.path.join(HERE, "conftest.py"))
bridge = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bridge
_spec.loader.exec_module(bridge)


def case_a_peers_pass_stretches_the_proof_already_running(failures):
    """Each worker is its own process and the longest proofs start first, so a worker's own passes arrive too
    late to stretch the proof it is running. A ratio a peer wrote to the run's file is there in time."""
    tmp = tempfile.mkdtemp(prefix="proof_pace_")
    path = os.path.join(tmp, "pace.txt")
    peer, running = deadline.LivePace(path), deadline.LivePace(path)
    before = running.factor()
    peer.observe(100.0, 40.0)  # a peer's pass took 2.5x its recorded time
    ok = before == 1.0 and running.factor() == 2.5
    print("%-4s a peer's pass stretches the proof already running" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("peer pace: before=%s after=%s" % (before, running.factor()))


def case_a_line_caught_mid_append_is_not_a_ratio(failures):
    """Two workers append to the one file: a reader must not read the half line the other is still writing."""
    tmp = tempfile.mkdtemp(prefix="proof_pace_")
    path = os.path.join(tmp, "pace.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("2.0\n3.")  # the second line has no newline yet
    pace = deadline.LivePace(path)
    ok = pace.factor() == 2.0
    print("%-4s a line caught mid-append is not a ratio" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("torn line: factor=%s" % pace.factor())


def case_the_pace_is_the_runs_median_never_below_one(failures):
    """The pace is the median of the run's ratios, floored at 1: a proof faster than its recorded time never
    shortens another's deadline, and an unrecorded pass is no ratio at all."""
    tmp = tempfile.mkdtemp(prefix="proof_pace_")
    path = os.path.join(tmp, "pace.txt")
    pace = deadline.LivePace(path)
    pace.observe(1.0, 10.0)  # faster than recorded
    floored = pace.factor()
    pace.observe(10.0, 1.0)
    pace.observe(5.0, 1.0)
    pace.observe(0.0, 5.0)  # a pass with no elapsed seconds
    pace.observe(5.0, 0.0)  # a proof with no recorded time
    median = pace.factor()
    ok = floored == 1.0 and median == 5.0
    print("%-4s the pace is the run's median, never below one" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("median pace: floored=%s median=%s" % (floored, median))


def case_a_workers_own_pass_counts_once(failures):
    """A worker's pass lands in the run's file, which every worker reads: counting it again from memory would
    weigh that worker's passes twice in the median."""
    tmp = tempfile.mkdtemp(prefix="proof_pace_")
    path = os.path.join(tmp, "pace.txt")
    slow, peer = deadline.LivePace(path), deadline.LivePace(path)
    slow.observe(4.0, 1.0)
    peer.observe(1.0, 1.0)
    peer.observe(1.0, 1.0)
    ok = slow.factor() == 1.0 and peer.factor() == 1.0
    print("%-4s a worker's own pass counts once" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("own pass twice: slow=%s peer=%s" % (slow.factor(), peer.factor()))


def case_a_finished_runs_pace_file_is_swept(failures):
    """One pace file per run: a file older than any run can last has no reader left and goes; a live run's file,
    and any other file in the folder, stay."""
    tmp = tempfile.mkdtemp(prefix="proof_pace_")
    old = os.path.join(tmp, "harness_proof_pace_old.txt")
    live = os.path.join(tmp, "harness_proof_pace_live.txt")
    other = os.path.join(tmp, "unrelated_old.txt")
    for name in (old, live, other):
        with open(name, "w", encoding="utf-8") as fh:
            fh.write("1.0\n")
    aged = time.time() - deadline.STALE_PACE_S - 60
    os.utime(old, (aged, aged))
    os.utime(other, (aged, aged))
    deadline.sweep_paces(tmp)
    ok = not os.path.exists(old) and os.path.exists(live) and os.path.exists(other)
    print("%-4s a finished run's pace file is swept" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("sweep: old=%s live=%s other=%s"
                        % (os.path.exists(old), os.path.exists(live), os.path.exists(other)))


def case_a_run_with_no_peer_file_keeps_its_pace_in_memory(failures):
    """A single-process run (no xdist, so no run uid) has no file to share and keeps today's pace: its own
    passes, in memory, and no path to plant anywhere."""
    pace = deadline.LivePace(deadline.pace_path(None))
    pace.observe(4.0, 1.0)
    named = deadline.pace_path("0123456789abcdef")
    ok = deadline.pace_path(None) is None and pace.factor() == 4.0 and named.endswith("0123456789abcdef.txt")
    print("%-4s a run with no peer file keeps its pace in memory" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("no-file pace: path=%r named=%r factor=%s"
                        % (deadline.pace_path(None), named, pace.factor()))


def case_the_bridge_reads_the_file_the_runner_writes(failures):
    """The bridge and the runner must read one durations file, or the bridge's base is read from a file no run
    writes. It is the shared one under the repository's common dir, and beside the claude dir when that dir is
    outside a repository (a checkout that copies the tree somewhere else)."""
    common = subprocess.run(["git", "-C", CLAUDE, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True).stdout.strip()
    shared = deadline.durations_path(CLAUDE)
    outside = tempfile.mkdtemp(prefix="proof_no_repo_")
    planted = deadline.durations_path(os.path.join(outside, ".claude"))
    ok = (shared == os.path.join(common, "harness", "proof_durations.json")
          and planted == os.path.join(outside, ".claude", "logs", "harness_proof_durations.json"))
    print("%-4s the bridge reads the file the runner writes" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("durations path: shared=%r planted=%r common=%r" % (shared, planted, common))


def case_the_bridge_timeout_is_the_runners_decision(failures):
    """A proof's bound is its `proof_timeouts` cap, else three times its last whole pass when that beats the
    default, else the default. The bridge gives at least what the runner does."""
    caps = {"test_capped.py": 45}
    known = {"test_slow.py": 200.0, "test_quick.py": 5.0, "__last_passes__": {"test_last.py": {"run_s": 90.0}}}
    with patch.object(bridge, "_TIMEOUTS", caps), patch.object(bridge, "_KNOWN", known):
        got = {"capped": bridge._timeout(Path("test_capped.py")),
               "recorded": bridge._timeout(Path("test_slow.py")),
               "last whole pass": bridge._timeout(Path("test_last.py")),
               "quick": bridge._timeout(Path("test_quick.py")),
               "no record": bridge._timeout(Path("test_unrecorded.py"))}
    want = {"capped": 45, "recorded": 600.0, "last whole pass": 270.0, "quick": 120.0, "no record": 120}
    ok = got == want
    print("%-4s the bridge timeout is the runner's decision" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("bridge timeout: got %r want %r" % (got, want))


def case_a_malformed_cap_is_not_a_deadline(failures):
    """`proof_timeouts` is authored data: a value that is not a positive whole number of seconds is no bound at
    all, and the proof keeps the one its record gives it. The bridge reads the table as authored, so the check
    that admits a value belongs with the decision, not in one caller."""
    known = {"test_zero.py": 100.0, "test_string.py": 100.0}
    caps = {"test_zero.py": 0, "test_string.py": "300", "test_bool.py": True, "test_float.py": 45.5,
            "test_none.py": None}
    got = {name: deadline.timeout_for(name, caps, known) for name in known}
    got.update({name: deadline.timeout_for(name, caps, known) for name in ("test_bool.py", "test_float.py",
                                                                          "test_none.py")})
    want = {"test_zero.py": 300.0, "test_string.py": 300.0, "test_bool.py": 120, "test_float.py": 120,
            "test_none.py": 120}
    ok = got == want
    print("%-4s a malformed cap is not a deadline" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("malformed cap: got %r want %r" % (got, want))


def case_the_bridge_stretches_its_proof_and_feeds_the_pace(failures):
    """The bridge hands `run_proof` the run's pace, so the proof already running is stretched, and a pass feeds
    its own ratio back for the proofs that start next. A failure feeds nothing: the run's load is measured on
    proofs that finished, and a slow failure is not a load a peer answers for."""
    tmp = tempfile.mkdtemp(prefix="proof_bridge_")
    path = os.path.join(tmp, "test_paced.py")
    open(path, "w", encoding="utf-8").close()
    pace = deadline.LivePace(deadline.pace_path(None))
    answers, seen = [("pass", 10.0, "")], {}

    def fake_run_proof(proof, **kwargs):
        seen.update(kwargs)
        return bridge._attempt.AttemptResult(*answers[0]) if kwargs.get("typed") else answers[0]

    with patch.object(bridge._attempt, "run_proof", fake_run_proof), \
            patch.object(bridge, "_PACE", pace), \
            patch.object(bridge, "_KNOWN", {"test_paced.py": 5.0}), \
            patch.object(bridge, "_TIMEOUTS", {}):
        status = bridge._run_case(path)[0].status
        passed = pace.factor()
        answers[0] = ("fail", 40.0, "boom")
        bridge._run_case(path)
    ok = (status == "pass" and seen.get("stretch") == pace.factor and seen.get("timeout") == 120
          and passed == 2.0 and pace.factor() == 2.0)
    print("%-4s the bridge stretches its proof and feeds the pace" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("bridge wiring: status=%s stretch=%r timeout=%r passed=%s after=%s"
                        % (status, seen.get("stretch"), seen.get("timeout"), passed, pace.factor()))


def case_the_watchdog_ends_a_hang_at_the_stretched_bound(failures):
    """A pytest file's cases run in the worker's own process, where no child's wait loop can end them: the
    watchdog does. It ends the case at the base when the run is quiet, waits past the base when the run's pace
    says the load is shared, and ends nothing once the case is done."""
    fired = threading.Event()

    def record(item, seconds, factor):
        fired.set()

    def observed(base, factor, finish_after=None, early_window=3.0):
        """(fired within `early_window`, fired at all): `finish_after` ends the case instead."""
        fired.clear()
        pace = deadline.LivePace(deadline.pace_path(None))
        pace.observe(factor, 1.0)
        done = threading.Event()
        with patch.object(bridge, "_hang", record), patch.object(bridge, "_PACE", pace):
            thread = threading.Thread(target=bridge._watch, args=(object(), base, done), daemon=True)
            thread.start()
            if finish_after is not None:
                time.sleep(finish_after)
                done.set()
                thread.join(1.0)
                return fired.is_set(), fired.is_set()
            early = fired.wait(early_window)
            late = early or fired.wait(3.0)
            done.set()
            thread.join(1.0)
        return early, late

    # Each window leaves the watchdog's own timer a margin a loaded machine's scheduling delay cannot cross.
    quiet = observed(0.2, 1.0)
    stretched = observed(0.2, 10.0, early_window=0.5)  # the base is 0.2 s; the pace makes it 2 s
    finished = observed(5.0, 1.0, finish_after=0.05)
    ok = quiet[0] and not stretched[0] and stretched[1] and not any(finished)
    print("%-4s the watchdog ends a hang at the stretched bound" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("watchdog: quiet=%s stretched=%s finished=%s" % (quiet, stretched, finished))


def case_the_runner_reads_the_same_durations_file(failures):
    """One implementation: the runner's own `durations_path` and the bridge's resolve the same file, so a
    recorded time one run writes bounds the next."""
    saved = runner.DURATIONS_PATH
    runner.DURATIONS_PATH = None
    try:
        same = runner.durations_path() == deadline.durations_path(CLAUDE)
    finally:
        runner.DURATIONS_PATH = saved
    ok = same
    print("%-4s the runner reads the same durations file" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("durations file: runner=%r bridge=%r"
                        % (runner.durations_path(), deadline.durations_path(CLAUDE)))


def _common_dir_world(answers):
    """A process with no memory and no inherited answer; `deadline.shared_path` asks a stub git that answers from
    `{claude dir: common dir or None}` and records each ask."""
    asked = []

    def soft_text(call, **_kw):
        asked.append(call[1])
        return answers.get(call[1])

    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")}
    env.pop("HARNESS_GIT_COMMON_DIR", None)
    return asked, (patch.dict(os.environ, env, clear=True), patch.dict(deadline._COMMON_DIRS, clear=True),
                   patch.object(deadline._git_run, "soft_text", soft_text))


def case_a_child_process_reads_the_common_dir_its_parent_asked_for(failures):
    """Every proof process asks git for the common dir once, and 772 of them run in a main check. The first process
    of a run hands its answer down in the environment, so a child that reads the same checkout starts no git."""
    tmp = tempfile.mkdtemp(prefix="proof_common_")
    mine, other = os.path.join(tmp, "a", ".claude"), os.path.join(tmp, "b", ".claude")
    common_a, common_b = os.path.join(tmp, "a", ".git"), os.path.join(tmp, "b", ".git")
    for folder in (common_a, common_b):
        os.makedirs(folder)
    asked, worlds = _common_dir_world({mine: common_a, other: common_b})
    with worlds[0], worlds[1], worlds[2]:
        first = deadline.shared_path(mine, "x.json")
        deadline._COMMON_DIRS.clear()  # the child: a fresh process memory, the parent's environment
        child = deadline.shared_path(mine, "x.json")
        elsewhere = deadline.shared_path(other, "x.json")
        handed_on = deadline.shared_path(mine, "x.json")
    want = os.path.join(common_a, "harness", "x.json")
    ok = (first == child == handed_on == want and elsewhere == os.path.join(common_b, "harness", "x.json")
          and asked == [mine, other])
    print("%-4s a child process reads the common dir its parent asked for" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("common dir hand-down: paths=%r asked=%r" % ((first, child, elsewhere, handed_on), asked))


def case_a_handed_down_common_dir_is_asked_again_when_it_cannot_hold(failures):
    """The hint is for one checkout and no redirect. A git dir redirected by the environment, a hint whose folder is
    gone and a hint that is not an answer all send the process back to git."""
    tmp = tempfile.mkdtemp(prefix="proof_common_")
    mine = os.path.join(tmp, "a", ".claude")
    common = os.path.join(tmp, "a", ".git")
    os.makedirs(common)
    got = {}
    asked, worlds = _common_dir_world({mine: common})
    with worlds[0], worlds[1], worlds[2]:
        deadline.shared_path(mine, "x.json")
        hint = os.environ["HARNESS_GIT_COMMON_DIR"]
        for label, value, redirect in (("redirected", hint, "GIT_DIR"), ("folder gone", json.dumps([json.loads(hint)[0], os.path.join(tmp, "gone", ".git")]), None),
                                       ("not json", "nope", None), ("wrong shape", "[1]", None)):
            deadline._COMMON_DIRS.clear()
            with patch.dict(os.environ, {"HARNESS_GIT_COMMON_DIR": value, **({redirect: tmp} if redirect else {})}):
                before = len(asked)
                deadline.shared_path(mine, "x.json")
                got[label] = len(asked) - before
    ok = got == {"redirected": 1, "folder gone": 1, "not json": 1, "wrong shape": 1}
    print("%-4s a handed-down common dir is asked again when it cannot hold" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("hint rejected: asks per case %r" % got)


def case_an_unanswered_common_dir_is_not_handed_down(failures):
    tmp = tempfile.mkdtemp(prefix="proof_common_")
    mine = os.path.join(tmp, "a", ".claude")
    asked, worlds = _common_dir_world({})
    with worlds[0], worlds[1], worlds[2]:
        beside = deadline.shared_path(mine, "x.json")
        kept = "HARNESS_GIT_COMMON_DIR" in os.environ
        deadline.shared_path(mine, "x.json")
    ok = (beside == os.path.join(os.path.abspath(mine), "logs", "harness_x.json") and not kept and len(asked) == 2)
    print("%-4s an unanswered common dir is not handed down" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("unanswered: path=%r handed=%r asked=%r" % (beside, kept, asked))


def case_the_bridge_asks_git_for_its_variable_list_before_its_workers_start(failures):
    """The pytest master loads the bridge before it starts a worker, and every worker and proof child inherits the
    master's environment: the list git reads as a repository's own is asked there once, not by each proof that
    imports the runner."""
    code = ("import importlib.util, os, sys\n"
            "spec = importlib.util.spec_from_file_location('bridge_conftest', %r)\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "sys.modules[spec.name] = module\n"
            "spec.loader.exec_module(module)\n"
            "print(os.environ.get('HARNESS_GIT_LOCAL_ENV', ''))\n" % os.path.join(HERE, "conftest.py"))
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_GIT_LOCAL_ENV"}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    try:
        held = json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        held = None
    ok = isinstance(held, list) and len(held) == 2 and "GIT_DIR" in held[1]
    print("%-4s the bridge asks git for its variable list before its workers start" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("bridge import left no variable list: rc=%s out=%r err=%r"
                        % (done.returncode, done.stdout[-200:], done.stderr[-200:]))


def case_a_shared_runs_bound_reads_the_pass_of_its_own_item(failures):
    """A shared xdist run runs a proof unlike the local runner (one case job, peers on every core), so its bound
    comes from that item's own earlier pass there. The local pass stays a floor, a cap still wins, another shard's
    pass bounds nothing, and a run that is not shared reads none of it."""
    known = {"__last_passes__": {name: {"run_s": 26.0} for name in ("test_a.py", "test_b.py", "test_c.py")},
             "__shared_passes__": {"test_a.py": 100.0, "test_b.py": 10.0, "test_c.py": 100.0, "test_d.py[2/3]": 90.0,
                                   "test_bad.py": "100"}}
    with patch.object(bridge, "_TIMEOUTS", {"test_c.py": 45}), patch.object(bridge, "_KNOWN", known):
        def bound(name, shard=None, shards=1, shared=True):
            with patch.object(bridge, "_SHARED_RUN", shared, create=True):
                seen = {}

                def fake_run_proof(proof, **kwargs):
                    seen.update(kwargs)
                    return bridge._attempt.AttemptResult("fail", 1.0, "")

                with patch.object(bridge._attempt, "run_proof", fake_run_proof):
                    bridge._run_case(Path(name), shard, shards)
                return seen["timeout"]

        got = {"own pass": bound("test_a.py"), "local is the floor": bound("test_b.py"), "cap": bound("test_c.py"),
               "its shard": bound("test_d.py", 1, 3), "another shard": bound("test_d.py", 0, 3),
               "not a number": bound("test_bad.py"), "not shared": bound("test_a.py", shared=False)}
    want = {"own pass": 300.0, "local is the floor": 120, "cap": 45, "its shard": 270.0, "another shard": 120,
            "not a number": 120, "not shared": 120}
    ok = got == want
    print("%-4s a shared run's bound reads the pass of its own item" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("shared bound: got %r want %r" % (got, want))


def case_a_shared_runs_pass_is_recorded_for_its_item(failures):
    """Only a shared run's own whole pass is written: a failure, a reused row and a run that is not shared leave the
    store as it was, and the local runner's receipts are untouched."""
    claude = os.path.join(tempfile.mkdtemp(prefix="proof_shared_"), ".claude")

    def run(name, status, seconds, shard=None, shards=1, shared=True, row=None):
        outcome = SimpleNamespace(result=bridge._attempt.AttemptResult(status, seconds, ""), row=row, verified=False,
                                  unobserved=None, evict_failed=None, missed=None)
        with patch.object(bridge, "CLAUDE", Path(claude)), patch.object(bridge, "_KNOWN", {}), \
                patch.object(bridge, "_PACE", deadline.LivePace(None)), \
                patch.object(bridge, "_SHARED_RUN", shared, create=True), \
                patch.object(bridge._evidence, "attempt", lambda *a, **k: outcome):
            bridge._run_case(Path(name), shard, shards)

    run("test_a.py", "pass", 100.0)
    run("test_a.py", "fail", 5.0)
    run("test_a.py", "pass", 0.1, row={"tip": "t"})
    run("test_a.py", "pass", 7.0, shared=False)
    run("test_d.py", "pass", 50.0, shard=1, shards=3)
    got = deadline.read_known(claude)
    want = {"__shared_passes__": {"test_a.py": 100.0, "test_d.py[2/3]": 50.0}}
    ok = got == want
    print("%-4s a shared run's pass is recorded for its item" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("shared record: got %r want %r" % (got, want))


CASES = (
    case_a_peers_pass_stretches_the_proof_already_running,
    case_a_line_caught_mid_append_is_not_a_ratio,
    case_the_pace_is_the_runs_median_never_below_one,
    case_a_workers_own_pass_counts_once,
    case_a_finished_runs_pace_file_is_swept,
    case_a_run_with_no_peer_file_keeps_its_pace_in_memory,
    case_the_bridge_reads_the_file_the_runner_writes,
    case_the_bridge_timeout_is_the_runners_decision,
    case_a_malformed_cap_is_not_a_deadline,
    case_the_bridge_stretches_its_proof_and_feeds_the_pace,
    case_the_watchdog_ends_a_hang_at_the_stretched_bound,
    case_the_runner_reads_the_same_durations_file,
    case_a_child_process_reads_the_common_dir_its_parent_asked_for,
    case_a_handed_down_common_dir_is_asked_again_when_it_cannot_hold,
    case_an_unanswered_common_dir_is_not_handed_down,
    case_the_bridge_asks_git_for_its_variable_list_before_its_workers_start,
    case_a_shared_runs_bound_reads_the_pass_of_its_own_item,
    case_a_shared_runs_pass_is_recorded_for_its_item,
)


def main():
    failures = []
    for case in CASES:
        case(failures)
    print("\n%d/%d cases pass" % (len(CASES) - len(failures), len(CASES)))
    for failure in failures:
        print("  FAIL " + failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
