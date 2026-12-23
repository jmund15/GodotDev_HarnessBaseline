"""Proof for how one proof attempt runs (`_proof_runner`): its environment, temp root, interpreter, verdict, counted
usage, shard width and printed excerpt, through `harness_tests.run_proof`.

    python3 .claude/tests/test_proof_attempt.py
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

_SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS_DIR)
import harness_tests  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _git_fixture  # noqa: E402


def make_repo():
    repo = tempfile.mkdtemp(prefix="harnesstests_")
    _git_fixture.init_repo(repo)
    for d in ("hooks", "tools", "scripts", "workflows", "tests"):
        os.makedirs(os.path.join(repo, ".claude", d), exist_ok=True)
    with open(os.path.join(repo, ".claude", "settings.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("{}\n")
    return repo


def seed_commit(repo):
    _git_fixture.commit_all(repo, "seed")


def case_proof_does_not_inherit_git_repo_env(failures):
    """A proof's temp-repo fixture must not see the caller's private commit index.

    With GIT_INDEX_FILE inherited, a fixture's `git add` rewrote the caller's index
    (gotcha_concurrent_session_hazards #16)."""
    repo = make_repo()
    path = os.path.join(repo, ".claude", "tests", "test_env.py")
    # The runner's own command-scope config (GIT_CONFIG_*) is no caller value; every other local name locates a repo.
    keys = tuple(k for k in (harness_tests.GIT_REPO_ENV if hasattr(harness_tests, "GIT_REPO_ENV") else (
        "GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR"))
        if not k.startswith("GIT_CONFIG"))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import os, sys\nsys.exit(1 if any(k in os.environ for k in %r) else 0)\n" % (tuple(keys),))
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["GIT_INDEX_FILE"] = os.path.join(repo, "private.index")
    os.environ["GIT_WORK_TREE"] = repo
    try:
        status, _, detail = harness_tests.run_proof(path)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    ok = status == "pass"
    print("%-4s proof runs without the caller's GIT_INDEX_FILE / GIT_WORK_TREE" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("git repo env leaked into proof: status=%s %s" % (status, detail[:200]))


def _run_proof_with_env(path, env_set):
    """run_proof with `env_set` applied to os.environ for the call, then restored."""
    saved = {k: os.environ.get(k) for k in env_set}
    for k, v in env_set.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        return harness_tests.run_proof(path)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def case_proof_drops_every_git_local_env_var(failures):
    """The stripped list is git's own (`git rev-parse --local-env-vars`), not a hand-picked five:
    GIT_CONFIG_PARAMETERS (what `git -c` exports) must not reach a proof's fixture either."""
    repo = make_repo()
    path = os.path.join(repo, ".claude", "tests", "test_cfg_env.py")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import os, sys\nsys.exit(1 if 'GIT_CONFIG_PARAMETERS' in os.environ else 0)\n")
    status, _, detail = _run_proof_with_env(path, {"GIT_CONFIG_PARAMETERS": "'core.bare=true'"})
    ok = status == "pass"
    print("%-4s proof runs without the caller's GIT_CONFIG_PARAMETERS" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("GIT_CONFIG_PARAMETERS leaked into proof: status=%s %s" % (status, detail[:200]))


def _leak_probe(repo, name, marker, tail):
    """A planted proof that creates a temp folder, records its path in `marker`, then runs `tail`."""
    path = os.path.join(repo, ".claude", "tests", name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import os, sys, tempfile, time\n"
                 "d = tempfile.mkdtemp(prefix='leakprobe_')\n"
                 "open(os.path.join(d, 'f.txt'), 'w').write('x')\n"
                 "open(%r, 'w', encoding='utf-8').write(d)\n%s\n" % (marker, tail))
    return path


def case_proof_temp_folders_do_not_reach_the_real_temp(failures):
    """A proof's mkdtemp lands in a per-proof temp root the runner deletes on every exit path,
    a timeout included, so nothing the proof created is left in the runner's own TEMP."""
    repo = make_repo()
    real_temp = tempfile.gettempdir()
    before = {n for n in os.listdir(real_temp) if n.startswith("leakprobe_")}
    passing_marker = os.path.join(repo, "passing.txt")
    hanging_marker = os.path.join(repo, "hanging.txt")
    leaky = _leak_probe(repo, "test_leaky.py", passing_marker, "sys.exit(0)")
    seed_commit(repo)
    passed, _, _ = harness_tests.run_proof(leaky)
    hanging = _leak_probe(repo, "test_hanging.py", hanging_marker, "time.sleep(60)")
    status, _, report = harness_tests.run_proof(hanging, timeout=5)
    created = []
    for marker in (passing_marker, hanging_marker):
        if os.path.isfile(marker):
            with open(marker, encoding="utf-8") as fh:
                created.append(fh.read().strip())
    after = {n for n in os.listdir(real_temp) if n.startswith("leakprobe_")}
    leaked = sorted(after - before)
    survivors = [d for d in created if os.path.exists(d)]
    shows_where = 'test_hanging.py", line' in report  # the stack of a proof ended at its limit
    ok = passed == "pass" and status == "fail" and shows_where and len(created) == 2 and not leaked and not survivors
    print("%-4s a proof's temp folder is gone after the run, a timed-out proof's too; the real TEMP gains nothing"
          % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("temp leak: passed=%s timeout_status=%s shows_where=%s created=%s leaked=%s survivors=%s"
                        % (passed, status, shows_where, created, leaked, survivors))
    for name in leaked:
        import shutil
        shutil.rmtree(os.path.join(real_temp, name), ignore_errors=True)


def case_mjs_proofs_are_discovered_and_run_by_node(failures):
    repo = make_repo()
    tests = os.path.join(repo, ".claude", "tests")
    for name, body in (("test_x.mjs", "test('x', () => {})"), ("test_y.mjs", "test('y', () => { throw new Error('planted') })")):
        with open(os.path.join(tests, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import test from 'node:test'\n%s\n" % body)
    found = sorted(os.path.basename(p) for p in harness_tests.discover(tests))
    green = harness_tests.run_proof(os.path.join(tests, "test_x.mjs"))[0] if "test_x.mjs" in found else None
    red = harness_tests.run_proof(os.path.join(tests, "test_y.mjs"))[0] if "test_y.mjs" in found else None
    ok = green == "pass" and red == "fail" and harness_tests._is_code(".claude/tools/shim.mjs")
    print("%-4s a test_*.mjs proof is discovered and run: a green one passes, a throwing one fails; .mjs is harness code"
          % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("mjs: found=%s green=%s red=%s" % (found, green, red))


def _attempt_proof(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def case_an_attempts_status_follows_its_argv_and_exit(failures):
    """The attempt backend's decision table: interpreter and exit to the status word. A pytest collection
    error is a red (pytest's exit 2), a proof's own exit 2 is cannot-run, and a passing interpreter is pass."""
    tmp = tempfile.mkdtemp(prefix="ht_attempt_table_")
    cases = {
        "pass-py": (_attempt_proof(tmp, "test_ok.py", "import sys\nsys.exit(0)\n"), "pass"),
        "fail-py": (_attempt_proof(tmp, "test_red.py", "import sys\nsys.exit(1)\n"), "fail"),
        "cannot-py": (_attempt_proof(tmp, "test_cannot.py", "import sys\nsys.exit(2)\n"), "cannot-run"),
        "pass-js": (_attempt_proof(tmp, "test_ok.js", "process.exit(0)\n"), "pass"),
        "pass-mjs": (_attempt_proof(tmp, "test_ok.mjs", "import test from 'node:test';\n"), "pass"),
        "pass-sh": (_attempt_proof(tmp, "test_ok.sh", "true\n"), "pass"),
        "pass-ps1": (_attempt_proof(tmp, "test_ok.ps1", "exit 0\n"), "pass"),
        "platform-skip": (_attempt_proof(tmp, "test_skip.py", "print('PLATFORM-SKIP-PROOF planted')\n"),
                          "platform-skip"),
        "pytest-red": (_attempt_proof(tmp, "test_pytest_red.py", "def test_x():\n    assert 0\n"), "fail"),
        "pytest-collect": (_attempt_proof(tmp, "test_pytest_collect.py", "import no_such_module_planted\n"),
                           "fail"),
    }
    seen = {}
    bad_answers = {}
    for label, (path, _want) in cases.items():
        usage = {}
        answer = harness_tests._attempt.run_proof(path, typed=True, usage=usage)
        seen[label] = answer.status
        if os.name == "nt":
            carried = (isinstance(answer.processes, int) and answer.processes >= 1
                       and isinstance(answer.cpu_s, float) and answer.cpu_s >= 0.0
                       and usage == {"processes": answer.processes, "cpu_s": answer.cpu_s})
        else:
            carried = (answer.processes is None and answer.cpu_s is None
                       and usage == {"processes": None, "cpu_s": None})
        if not carried:
            bad_answers[label] = (answer.processes, answer.cpu_s, usage)
    bad = {label: (seen[label], want) for label, (_path, want) in cases.items() if seen[label] != want}
    ok = not bad and not bad_answers
    print("%-4s an attempt's status follows its interpreter and exit, and its answer carries its usage" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("attempt status table: %s usage: %s" % (bad, bad_answers))


def case_the_timeout_is_a_field_not_a_text_match(failures):
    """`AttemptResult.timeout` is the runner's own deadline kill. A proof that raises its own
    `subprocess.TimeoutExpired`, or merely prints TIMEOUT, is a failure with timeout False."""
    tmp = tempfile.mkdtemp(prefix="ht_attempt_timeout_")
    ctx = harness_tests._run_context(root=tmp)
    own = _attempt_proof(tmp, "test_own_timeout.py",
                         "import subprocess\nraise subprocess.TimeoutExpired(['sleep'], 60)\n")
    said = _attempt_proof(tmp, "test_says_timeout.py",
                          "import sys\nprint('TIMEOUT after 1s: the proof words it')\nsys.exit(1)\n")
    slow = _attempt_proof(tmp, "test_slow.py", "import time\ntime.sleep(5)\n")
    killed = harness_tests._attempt.run(ctx, harness_tests._attempt.AttemptJob(proof=slow, timeout=1))
    raised = harness_tests._attempt.run(ctx, harness_tests._attempt.AttemptJob(proof=own))
    printed = harness_tests._attempt.run(ctx, harness_tests._attempt.AttemptJob(proof=said))
    ok = (killed.status == "fail" and killed.timeout is True and killed.detail.startswith("TIMEOUT")
          and raised.status == "fail" and raised.timeout is False
          and printed.status == "fail" and printed.timeout is False)
    print("%-4s the timeout is a typed field, not a text match" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("typed timeout: killed=%r raised=%r printed=%r"
                        % ((killed.status, killed.timeout), (raised.status, raised.timeout),
                           (printed.status, printed.timeout)))


def case_a_measured_attempt_keeps_the_childs_environment_exit_and_timeout(failures):
    """Requesting a `usage` dict changes neither what the child sees nor what the attempt decides: its
    environment reaches it, its exit code returns, and its deadline still kills it."""
    tmp = tempfile.mkdtemp(prefix="ht_usage_child_")
    out = os.path.join(tmp, "out.txt")
    env = dict(os.environ, PLANTED_CHILD_VAR="kept")
    usage = {}
    code, text = harness_tests._attempt._run_child(
        [sys.executable, "-c", "import os, sys; print(os.environ['PLANTED_CHILD_VAR']); sys.exit(5)"],
        env, 30, out, usage=usage)
    timed_usage = {}
    timed, _timed_text = harness_tests._attempt._run_child(
        [sys.executable, "-c", "import time; time.sleep(60)"], env, 1, out, usage=timed_usage)
    if os.name == "nt":
        counted = (isinstance(usage.get("processes"), int) and usage["processes"] >= 1
                   and isinstance(usage.get("cpu_s"), float)
                   and isinstance(timed_usage.get("processes"), int) and timed_usage["processes"] >= 1)
    else:
        counted = (usage == {"processes": None, "cpu_s": None}
                   and timed_usage == {"processes": None, "cpu_s": None})
    ok = text.strip() == "kept" and code == 5 and timed is None and counted
    print("%-4s a measured attempt keeps the child's environment, exit code and timeout" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("measured attempt: code=%r text=%r timed=%r usage=%r timed_usage=%r"
                        % (code, text.strip(), timed, usage, timed_usage))


def case_usage_sums_a_proofs_commands_and_shards(failures):
    """The counts on an attempt's answer are summed over every command the proof runs and every shard."""
    tmp = tempfile.mkdtemp(prefix="ht_usage_sum_")
    hybrid = _attempt_proof(tmp, "test_hybrid_usage.py",
                            "import subprocess, sys\n"
                            "def test_x():\n    assert True\n"
                            "def main():\n"
                            "    subprocess.run([sys.executable, '-c', 'pass'])\n"
                            "    return 0\n"
                            "if __name__ == '__main__':\n    sys.exit(main())\n")
    simple = _attempt_proof(tmp, "test_shard_usage.py", "import sys\nsys.exit(0)\n")
    hybrid_usage, shard_usage = {}, {}
    hybrid_answer = harness_tests._attempt.run_proof(hybrid, typed=True, usage=hybrid_usage)
    shard_answer = harness_tests._attempt.run_proof(simple, typed=True, usage=shard_usage, shards=2)
    if os.name == "nt":
        ok = (hybrid_answer.status == "pass" and shard_answer.status == "pass"
              and hybrid_usage.get("processes", 0) >= 3
              and shard_usage.get("processes", 0) >= 2
              and hybrid_usage == {"processes": hybrid_answer.processes, "cpu_s": hybrid_answer.cpu_s}
              and shard_usage == {"processes": shard_answer.processes, "cpu_s": shard_answer.cpu_s})
    else:
        ok = (hybrid_answer.status == "pass" and shard_answer.status == "pass"
              and hybrid_usage == {"processes": None, "cpu_s": None}
              and shard_usage == {"processes": None, "cpu_s": None})
    print("%-4s the attempt's usage sums a proof's commands and shards" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("usage sum: hybrid=%r %r shard=%r %r" % (
            hybrid_answer, hybrid_usage, shard_answer, shard_usage))


def case_a_sharded_run_never_runs_more_children_than_its_grant(failures):
    """A wide take that granted fewer lanes than the proof's shard count still runs every shard, each dealt the same
    `HARNESS_PROOF_SHARDS` a full-width run deals, but no more than the granted many children side by side. A grant
    of every lane, a held slot, a stub's `[]` and a non-list return keep today's full width; a broker `_Proxy`
    grants its carried lanes."""
    attempt = harness_tests._attempt
    real_pool = attempt.ThreadPoolExecutor
    shards = 4

    def run(want, granted=(), proxy_lanes=None, non_list=None):
        root = tempfile.mkdtemp(prefix="ht_shard_grant_")
        proof = _attempt_proof(root, "test_planted_shards.py", "import sys\nsys.exit(0)\n")
        seen, widths, lock = [], [], threading.Lock()

        def child(path, timeout, root_, pytest_lane, index, count, usage=None):
            with lock:
                seen.append((index, count))
            return ("pass", "", False, None)

        class Pool(real_pool):
            """The run's shard pool; its `max_workers` is how many children may run side by side."""
            def __init__(self, max_workers=None, *args, **kwargs):
                widths.append(max_workers)
                super().__init__(max_workers, *args, **kwargs)

        def take(exclusive=False, count=1, split=None):
            if non_list is not None:
                return non_list
            if proxy_lanes is not None:
                return [harness_tests._slot_pool._Proxy(None, proxy_lanes)]
            return list(granted)

        ctx = attempt.RunContext(root=root, take=take, release=lambda handles: None,
                                 launch=harness_tests._default_launch)
        resume = attempt._run_shard, attempt.ThreadPoolExecutor
        attempt._run_shard, attempt.ThreadPoolExecutor = child, Pool
        try:
            result = attempt.run(ctx, attempt.AttemptJob(proof=proof, shards=shards))
        finally:
            attempt._run_shard, attempt.ThreadPoolExecutor = resume
        return result.status, seen, widths

    cases = [
        ("two lanes of four", 2, run(2, [object(), object()])),
        ("two lanes on a broker handle", 2, run(2, proxy_lanes=2)),
        ("four lanes of four", 4, run(4, [object()] * 4)),
        ("an empty stub grant", 4, run(4)),
        ("a non-list grant", 4, run(4, non_list=True)),
    ]
    bad = []
    for label, want, (status, seen, widths) in cases:
        ok = (status == "pass" and sorted(index for index, _ in seen) == list(range(shards))
              and all(count == shards for _, count in seen) and widths == [want])
        if not ok:
            bad.append("%s: status=%s seen=%s widths=%s want=%s" % (label, status, seen, widths, want))
    ok = not bad
    print("%-4s a sharded run never runs more children at once than its take granted" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("shard grant: " + "; ".join(bad))


def case_the_flat_excerpt_caps_its_marked_lines_and_marks_the_gap(failures):
    """The pytest bridge's message keeps at most `MARKED_CAP` marked lines (judged as printed, so an indented Error
    line is no mark), a `...` line where the rest was cut, and the timeout line on top."""
    from _proof_runner import excerpt as cut
    detail = "\n".join(["TIMEOUT after 9s"] + ["FAIL case %d" % i for i in range(cut.MARKED_CAP + 5)]
                       + ["  ValueError: indented"] + ["ok   later %d" % i for i in range(60)])
    lines = cut.excerpt(detail, 60, lead=1)
    marked = [line for line in lines if line.startswith("FAIL")]
    ok = (lines[0] == "TIMEOUT after 9s" and len(marked) == cut.MARKED_CAP and lines[-61] == "..."
          and lines[-60:] == detail.splitlines()[-60:] and "  ValueError: indented" not in lines
          and cut.excerpt("ok   a\nok   b", 60) == ["ok   a", "ok   b"] and cut.excerpt(None, 60) == [])
    print("%-4s the flat excerpt caps its marked lines and marks the gap" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("flat excerpt: %r" % lines[:3])


def case_platform_skip_is_counted_not_passed(failures):
    repo = make_repo()
    tests = os.path.join(repo, ".claude", "tests")
    helper_dir = os.path.dirname(os.path.abspath(__file__))
    proofs = {
        "test_whole_skip.py": "_platform_skip.skip_proof('whole', 'planted')\n",
        "test_case_skip.py": "_platform_skip.skip('case', 'planted')\nprint('ok   other case')\n",
    }
    statuses = {}
    for name, body in proofs.items():
        with open(os.path.join(tests, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import sys\nsys.path.insert(0, %r)\nimport _platform_skip\n%s" % (helper_dir, body))
        statuses[name] = harness_tests.run_proof(os.path.join(tests, name))[0]
    ok = statuses == {"test_whole_skip.py": "platform-skip", "test_case_skip.py": "pass"}
    print("%-4s a whole-proof platform skip is reported skipped, never passed; a skipped case leaves its proof's"
          " verdict to the cases that ran" % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("platform skip: %s" % statuses)


def case_a_node_proof_platform_skip_survives_the_tap_comment_prefix(failures):
    repo = make_repo()
    path = os.path.join(repo, ".claude", "tests", "test_node_skip.mjs")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("console.log('PLATFORM-SKIP-PROOF test_node_skip.mjs: planted')\nprocess.exit(0)\n")
    status = harness_tests.run_proof(path)[0]
    ok = status == "platform-skip"
    print("%-4s a node proof's platform skip, which TAP prints as a comment line, is reported skipped"
          % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("node platform skip: %s" % status)


def case_the_shared_dir_is_asked_of_git_once_per_process(failures):
    """The durations file lives under the repository's common git
    dir, which a command's own checkout cannot change, so it is asked once. An answer git could not give is not kept,
    so a later call asks again."""
    claude_dir = os.path.join(make_repo(), ".claude")
    from _proof_runner import deadline
    real, asked = deadline._git_run.soft_text, []

    def spy(args, **kwargs):
        asked.append(args)
        return None if len(asked) == 1 else real(args, **kwargs)
    deadline._git_run.soft_text = spy
    try:
        paths = [deadline.shared_path(claude_dir, name) for name in ("a", "b", "c")]
    finally:
        deadline._git_run.soft_text = real
    common = os.path.join(os.path.dirname(claude_dir), ".git")
    ok = len(asked) == 2 and [os.path.normcase(os.path.dirname(x)) for x in paths[1:]] == \
        [os.path.normcase(os.path.join(common, "harness"))] * 2
    print("%-4s the shared dir is asked of git once per process, and an unanswered ask is not kept"
          % ("ok" if ok else "FAIL"))
    if not ok:
        failures.append("shared dir asks: %d, paths %r" % (len(asked), paths))

def case_a_proof_started_from_another_directory_runs_from_the_checkout_root(failures):
    with tempfile.TemporaryDirectory(prefix="attempt_cwd_") as tmp:
        proof = os.path.join(tmp, "test_cwd_probe.py")
        expected = os.path.normcase(os.path.abspath(harness_tests.REPO_ROOT))
        with open(proof, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import os, sys\nsys.exit(0 if os.path.normcase(os.getcwd()) == %r else 1)\n" % expected)
        start = os.getcwd()
        os.chdir(tmp)
        try:
            status, _seconds, detail = harness_tests.run_proof(proof)
        finally:
            os.chdir(start)
    if status != "pass":
        failures.append("a proof started elsewhere ran outside the checkout root: %s %s" % (status, detail))


def main():
    failures = []
    for case in (case_a_proof_started_from_another_directory_runs_from_the_checkout_root,
                 case_proof_does_not_inherit_git_repo_env,
                 case_proof_drops_every_git_local_env_var,
                 case_proof_temp_folders_do_not_reach_the_real_temp,
                 case_mjs_proofs_are_discovered_and_run_by_node,
                 case_an_attempts_status_follows_its_argv_and_exit,
                 case_the_timeout_is_a_field_not_a_text_match,
                 case_a_measured_attempt_keeps_the_childs_environment_exit_and_timeout,
                 case_usage_sums_a_proofs_commands_and_shards,
                 case_a_sharded_run_never_runs_more_children_than_its_grant,
                 case_the_flat_excerpt_caps_its_marked_lines_and_marks_the_gap,
                 case_platform_skip_is_counted_not_passed,
                 case_a_node_proof_platform_skip_survives_the_tap_comment_prefix,
                 case_the_shared_dir_is_asked_of_git_once_per_process):
        try:
            case(failures)
        except Exception as exc:  # noqa: BLE001 - a crash in one case must not hide the others
            failures.append("%s: %s: %s" % (case.__name__, type(exc).__name__, exc))
    print("\n%d failure(s)" % len(failures) if failures else "\nall ok")
    for failure in failures:
        print("  FAIL " + failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
