"""A proof's time limit: one flat bound that ends a proof that never finishes, and nothing that ends one for being
slow. `scripts/harness_tests.py` and the pytest bridge (`tests/conftest.py`) both read it from the launcher
(`_proof_runner/attempt.py` `DEFAULT_TIMEOUT`); the recorded durations still order the bridge's start and bound nothing.

RED before the flat limit: a proof bounded by three times its last pass, a cap, a shared-run pass and the run's pace
was ended by the main check for being slow, never for hanging.

    python3 .claude/tests/test_proof_deadline.py
"""
import ctypes
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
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


SLOWEST_PASS_ON_RECORD_S = 1670  # the longest single proof a main check has passed


def _bound_handed_to_the_launcher(name, known, shard=None, shards=1):
    """The `timeout` the bridge gives `run_proof` for `name` when its recorded passes are `known`."""
    seen = {}

    def fake_run_proof(proof, **kwargs):
        seen.update(kwargs)
        return bridge._attempt.AttemptResult("fail", 1.0, "")

    with patch.object(bridge._attempt, "run_proof", fake_run_proof), patch.object(bridge, "_KNOWN", known):
        bridge._run_case(Path(name), shard, shards)
    return seen


def case_a_proof_slower_than_its_old_bound_is_given_the_flat_limit(failures):
    """A proof's recorded time, a peer's pass and a shard name set no bound: each proof gets the one limit, and it is
    longer than the slowest pass on record, so a slow proof that finishes is never ended."""
    known = {"test_slow.py": 200.0, "test_quick.py": 5.0, "__last_passes__": {"test_last.py": {"run_s": 90.0}}}
    got = {name: _bound_handed_to_the_launcher(name, known) for name in
           ("test_slow.py", "test_quick.py", "test_last.py", "test_unrecorded.py")}
    got["shard"] = _bound_handed_to_the_launcher("test_slow.py", known, 1, 3)
    timeouts = {name: seen.get("timeout") for name, seen in got.items()}
    ok = (len(set(timeouts.values())) == 1 and timeouts["test_slow.py"] > SLOWEST_PASS_ON_RECORD_S
          and not any("stretch" in seen for seen in got.values()))
    print("%-4s a proof slower than its old bound is given the flat limit" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("bridge bounds: %r, stretch passed: %r" % (timeouts, [n for n, s in got.items() if "stretch" in s]))


def case_the_runner_gives_a_proof_with_no_timeout_the_flat_limit(failures):
    """`harness_tests.run_proof` with no timeout hands the launcher the same limit the bridge does, whatever the
    proof's recorded time."""
    seen = {}

    def fake_run_proof(proof, timeout=None, *args, **kwargs):
        seen.update(timeout=timeout, **kwargs)
        return ("pass", 1.0, "")

    recorded = os.path.join(tempfile.mkdtemp(prefix="proof_durations_"), "durations.json")
    with open(recorded, "w", encoding="utf-8") as fh:
        json.dump({"test_slow.py": 200.0}, fh)
    with patch.object(runner._attempt, "run_proof", fake_run_proof), patch.object(runner, "DURATIONS_PATH", recorded):
        runner.run_proof("test_slow.py")
    ok = seen.get("timeout") == bridge._attempt.DEFAULT_TIMEOUT and seen["timeout"] > SLOWEST_PASS_ON_RECORD_S \
        and "stretch" not in seen
    print("%-4s the runner gives a proof with no timeout the flat limit" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("runner bound: %r" % (seen,))


def case_a_proof_that_never_finishes_is_ended_and_reads_as_a_timeout(failures):
    """A proof that runs past its limit ends there and says so: the typed result carries `timeout`, and its detail
    opens with the runner's TIMEOUT line. The limit is set small in the case."""
    tmp = tempfile.mkdtemp(prefix="proof_hang_")
    path = os.path.join(tmp, "test_never_ends.py")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("import time\nprint('started', flush=True)\ntime.sleep(600)\n")
    result = bridge._attempt.run_proof(path, timeout=2, typed=True)
    ok = (result.timeout is True and result.status == "fail" and str(result.detail).startswith("TIMEOUT")
          and "started" in result.detail)
    print("%-4s a proof that never finishes is ended and reads as a timeout" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("hang: status=%s timeout=%s detail=%r" % (result.status, result.timeout, result.detail[:200]))


def case_the_watchdog_ends_a_case_that_never_finishes_and_spares_one_that_does(failures):
    """A pytest file's cases run in the worker's own process, where no child's wait loop can end them: the watchdog
    does, at the limit it is given, and ends nothing once the case is done."""
    fired = []
    with patch.object(bridge, "_hang", lambda item, seconds: fired.append(seconds)):
        never = threading.Event()
        watcher = threading.Thread(target=bridge._watch, args=(object(), 0.05, never), daemon=True)
        watcher.start()
        watcher.join(30)
        ended = list(fired)
        fired.clear()
        finished = threading.Event()
        finished.set()
        bridge._watch(object(), 0.05, finished)
    ok = ended == [0.05] and not fired
    print("%-4s the watchdog ends a case that never finishes and spares one that does" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("watchdog: never=%r finished=%r" % (ended, fired))


def case_the_longest_recorded_proof_starts_first(failures):
    """The recorded durations order the bridge's start, longest first, so the limit stays flat while the schedule
    still follows the record; a proof with no record sorts after every recorded one."""
    names = ("test_none.py", "test_mid.py", "test_slow.py", "test_quick.py")
    items = [SimpleNamespace(path=Path(HERE) / name, add_marker=lambda marker: None) for name in names]
    config = SimpleNamespace(getoption=lambda option, default=None: default, hook=SimpleNamespace(),
                             workerinput={"workercount": 1})
    with patch.object(bridge, "_KNOWN", {"test_slow.py": 500.0, "test_mid.py": 50.0, "test_quick.py": 2.0}):
        bridge.pytest_collection_modifyitems(config, items)
    got = [item.path.name for item in items]
    want = ["test_slow.py", "test_mid.py", "test_quick.py", "test_none.py"]
    ok = got == want
    print("%-4s the longest recorded proof starts first" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("start order: got %r want %r" % (got, want))


def case_a_recorded_pass_orders_the_next_run(failures):
    """The bridge is the durations file's writer: a whole pass it records is what the next run orders by, over an
    older receipt."""
    proof = "test_slow.py"
    with tempfile.TemporaryDirectory() as tmp:
        claude = os.path.join(tmp, ".claude")
        os.makedirs(claude)
        store = deadline.durations_path(claude)
        os.makedirs(os.path.dirname(store), exist_ok=True)
        with open(store, "w", encoding="utf-8") as fh:
            json.dump({"__last_passes__": {proof: {"run_s": 500.0}}}, fh)
        deadline.record_pass(claude, proof, 100.0)
        got = deadline.recorded_time(proof, deadline.read_known(claude))
    ok = got == 100.0
    print("%-4s a recorded pass orders the next run" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("a recorded pass of 100s reads back as %s" % got)


def case_a_run_keeps_windows_from_idle_sleep(failures):
    """A second request returns the one in force, so the prior value is what `keep_awake` set. The runner and the
    pytest bridge both ask before a proof starts."""
    held = deadline.keep_awake()
    if sys.platform == "win32":
        prior = ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint32(0x80000000)) & 0xFFFFFFFF
        if not held or prior != 0x80000001:
            failures.append("keep_awake: held=%r prior=%#x" % (held, prior))
    elif held:
        failures.append("keep_awake took a request off Windows")

    class Asked(Exception):
        pass

    def ask():
        raise Asked

    with patch.object(deadline, "keep_awake", ask):
        try:
            runner._run_proofs(os.path.dirname(CLAUDE), [])
            failures.append("the runner starts proofs without asking Windows to stay awake")
        except Asked:
            pass
        try:
            spec = importlib.util.spec_from_file_location("bridge_conftest_again", os.path.join(HERE, "conftest.py"))
            again = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, {spec.name: again}):
                spec.loader.exec_module(again)
            failures.append("the pytest bridge starts proofs without asking Windows to stay awake")
        except Asked:
            pass


CASES = (
    case_a_run_keeps_windows_from_idle_sleep,
    case_a_proof_slower_than_its_old_bound_is_given_the_flat_limit,
    case_the_runner_gives_a_proof_with_no_timeout_the_flat_limit,
    case_a_proof_that_never_finishes_is_ended_and_reads_as_a_timeout,
    case_the_watchdog_ends_a_case_that_never_finishes_and_spares_one_that_does,
    case_the_longest_recorded_proof_starts_first,
    case_a_recorded_pass_orders_the_next_run,
    case_the_bridge_reads_the_file_the_runner_writes,
    case_the_runner_reads_the_same_durations_file,
    case_a_child_process_reads_the_common_dir_its_parent_asked_for,
    case_a_handed_down_common_dir_is_asked_again_when_it_cannot_hold,
    case_an_unanswered_common_dir_is_not_handed_down,
    case_the_bridge_asks_git_for_its_variable_list_before_its_workers_start,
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
