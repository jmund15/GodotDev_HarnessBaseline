"""Proof of the conftest's proof bridge: under `python -m pytest`, every proof `scripts/harness_tests.py` discovers in
this folder runs, so one `pytest -n auto` run covers the whole battery.

A pytest file is collected by pytest itself. Every other proof (a script-style or hybrid `test_*.py`, and each
`.js`, `.mjs`, `.sh` and `.ps1` proof) is one `proof` case that runs the file the way `harness_tests.py` does
(`_proof_runner.attempt.run_proof`). The cases plant a folder holding a copy of the conftest and run pytest on it in
a child; the runner modules resolve through PYTHONPATH because the planted folder has none beside it.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CLAUDE = HERE.parent
sys.path[:0] = [str(CLAUDE / "scripts"), str(CLAUDE / "tools"), str(CLAUDE / "hooks")]
from _proof_runner import attempt, catalog, excerpt  # noqa: E402

SCRIPT_OK = "import sys\n\nif __name__ == '__main__':\n    print('ok ran')\n"
SCRIPT_BAD = "import sys\n\nif __name__ == '__main__':\n    print('FAIL planted script failure')\n    sys.exit(1)\n"


PACE_FILE = "".join(
    "import conftest\nimport os\n\n\ndef test_pace_%d():\n"
    "    path = conftest._PACE._path\n"
    "    assert path, 'no shared pace file: an xdist worker must see the run\\'s'\n"
    "    with open(os.path.join(os.path.dirname(__file__), 'pace_%d.txt'), 'w', encoding='utf-8') as fh:\n"
    "        fh.write(path)\n" % (index, index)
    for index in range(4))


def plant(tmp_path, files, adaptation=None):
    tests = tmp_path / ".claude" / "tests"
    tests.mkdir(parents=True)
    shutil.copy(HERE / "conftest.py", tests / "conftest.py")
    for name, text in files.items():
        (tests / name).write_text(text, encoding="utf-8", newline="\n")
    if adaptation is not None:
        folder = tmp_path / ".claude" / "skills" / "project_subsystems"
        folder.mkdir(parents=True)
        (folder / "adaptation.json").write_text(json.dumps(adaptation), encoding="utf-8")
    return tests


def run_pytest(tests, *args, env=None, targets=None):
    """pytest over the planted folder in a child (or over `targets`). `env` overrides the child's environment; a None value removes it."""
    env = {k: v for k, v in {**os.environ, **(env or {})}.items()
           if v is not None and k not in ("HARNESS_PROOF_TIMEOUT_S", "PYTEST_ADDOPTS")}
    env["PYTHONPATH"] = os.pathsep.join([str(CLAUDE / "scripts"), str(CLAUDE / "tools"), str(CLAUDE / "hooks")])
    done = subprocess.run([sys.executable, "-m", "pytest", "-v", "-rs", "-p", "no:cacheprovider", *args,
                           "--rootdir", str(tests), *(targets or [str(tests)])],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(tests), env=env,
                          timeout=240)
    return done.returncode, done.stdout + done.stderr


def test_a_script_proof_is_one_case_that_passes_or_fails_with_its_output(tmp_path):
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK, "test_bad.py": SCRIPT_BAD})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 1, out
    assert "test_ok.py::proof PASSED" in out, out
    assert "test_bad.py::proof FAILED" in out, out
    assert "FAIL planted script failure" in out, out
    assert re.search(r"^_+ test_bad\.py _+$", out, re.M), out


def test_a_failure_far_above_the_tail_is_in_the_report(tmp_path):
    early = ("import sys\n\nif __name__ == '__main__':\n    print('  FAIL  planted early case')\n"
             "    for n in range(100):\n        print('  PASS  case %d' % n)\n    sys.exit(1)\n")
    tests = plant(tmp_path, {"test_early.py": early})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 1 and "FAIL  planted early case" in out, out


def test_a_pytest_lane_failure_carries_failing_test_ids_and_assertion_lines(tmp_path):
    """A proof run through the pytest lane prints its failures the pytest way: test headers and `E` assertion lines,
    not unittest's `FAIL:` lines. The shared excerpt marks them, so the bridge's flat message (the main check's row)
    and the runner's nested report (the local red line) both keep the first failure's id and assertion above the tail."""
    many = ("print('script body')\n\n\n" + "".join(
        "def test_fail_%d():\n    assert False, 'failure number %d detail'\n\n\n" % (n, n) for n in range(30)))
    tests = plant(tmp_path, {"test_many.py": many})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 1 and re.search(r"^_+ test_fail_0 _+$", out, re.M), out
    assert re.search(r"^E\s+AssertionError: failure number 0 detail$", out, re.M), out
    lane = tmp_path / "lane"
    lane.mkdir()
    (lane / "test_many.py").write_text(many, encoding="utf-8", newline="\n")
    status, _seconds, detail = attempt.run_proof(str(lane / "test_many.py"), timeout=60, root=str(lane))
    assert status == "fail" and detail
    nested = "\n".join(excerpt.excerpt(detail, 20, nested=True))
    assert re.search(r"^_+ test_fail_0 _+$", nested, re.M), nested
    assert re.search(r"^E\s+AssertionError: failure number 0 detail$", nested, re.M), nested


COUNT_NATIVE = (
    "import atexit, os\n"
    "from _proof_runner import attempt\n"
    "_real, _calls = attempt.pytest_native, []\n\n\n"
    "def _counted(path):\n"
    "    _calls.append(os.path.basename(path))\n"
    "    return _real(path)\n\n\n"
    "attempt.pytest_native = _counted\n"
    "atexit.register(lambda: open(os.environ['NATIVE_CALLS'], 'w').write('\\n'.join(_calls)))\n")


def test_collection_reads_each_file_once_however_many_file_arguments_name_it(tmp_path):
    """pytest asks the bridge about every file of the folder once per file argument, and deciding whether a file is a
    native pytest file reads and parses it. The decision is made once per file per pytest process, and it is the
    same decision: a native file is collected as its own cases, a script-style file as one `proof` case."""
    tests = plant(tmp_path, {"test_n1.py": "def test_a():\n    pass\n", "test_n2.py": "def test_a():\n    pass\n",
                             "test_n3.py": "def test_a():\n    pass\n", "test_s.py": SCRIPT_OK})
    (tests / "count_native.py").write_text(COUNT_NATIVE, encoding="utf-8", newline="\n")
    log = tmp_path / "native_calls.txt"
    env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_PROOF_TIMEOUT_S", "PYTEST_ADDOPTS")}
    env["PYTHONPATH"] = os.pathsep.join([str(CLAUDE / "scripts"), str(CLAUDE / "tools"), str(CLAUDE / "hooks")])
    env["NATIVE_CALLS"] = str(log)
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:xdist", "-p", "no:cacheprovider",
                           "-p", "count_native", "--rootdir", str(tests), "test_n1.py", "test_n2.py", "test_s.py"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(tests), env=env,
                          timeout=120)
    out = done.stdout + done.stderr
    assert done.returncode == 0, out
    assert sorted(line for line in done.stdout.splitlines() if "::" in line) == [
        "test_n1.py::test_a", "test_n2.py::test_a", "test_s.py::proof"], out
    asked = log.read_text(encoding="utf-8").split()
    assert asked and max(asked.count(name) for name in set(asked)) == 1, asked


def test_a_file_that_changes_within_the_process_is_decided_again(tmp_path, bridge):
    """The per-process memory of a file's decision is keyed on the file itself: a pytest file that gains a script
    body is no longer native. The `bridge` fixture names this folder's conftest: `import conftest` names the floor's
    one when a run collects both folders, as the main check's close does."""
    path = tmp_path / "test_changing.py"
    path.write_text("def test_a():\n    pass\n", encoding="utf-8", newline="\n")
    assert bridge._native(path) is True
    path.write_text("print('runs at import')\n\n\ndef test_a():\n    pass\n", encoding="utf-8", newline="\n")
    assert bridge._native(path) is False
    assert bridge._native(tmp_path / "test_missing.py") is False


@pytest.mark.parametrize("line,marked", [
    ("FAIL: test_a (m.C)", True), ("FAILED t.py::test_x - assert 1 == 2", True), ("ERROR t.py - ImportError: x", True),
    ("not ok 2 b", True), ("AssertionError: 1 != 2", True), ("AssertionError", True),
    ("subprocess.CalledProcessError: Command failed", True), ("E       assert 1 == 2", True),
    ("____ test_x ____", True), ("t.py:3: AssertionError", True),
    ("FAILED (failures=1)", False), ("1 failed, 2 passed in 0.1s", False), ("    def test_x():", False),
    ("Error handling: the proof printed prose", False),
])
def test_the_shared_failure_line_marks_a_failure_and_never_a_count(line, marked):
    """One definition of a failure-marked line serves the runner's reports, the flaky log, the red identity and the main
    check's rows; a unittest's `FAILED (failures=N)` count names no failure."""
    assert bool(excerpt.FAILURE_LINE.search(line)) is marked


def test_red_line_names_a_red_once_for_the_reports_and_the_rows():
    """One picker names a red: a cause line first, else pytest's first short-summary line, else the last
    failure-marked line (never a run's tally), else the last line."""
    unittest_error = ("..E.\n" + "=" * 70 + "\nERROR: test_case (m.Seat.test_case)\n" + "-" * 70
                      + "\nTraceback (most recent call last):\n  KeyError: 'X'\n\n"
                      + "-" * 70 + "\nRan 4 tests in 1.000s\n\nFAILED (errors=1)")
    pytest_summary = ("___ test_a ___\nE   assert 1 == 2\nt.py:3: AssertionError\n"
                      "FAILED t.py::test_a - assert 1 == 2\nFAILED t.py::test_b - assert 2 == 3\n")
    assert excerpt.red_line(unittest_error) == "KeyError: 'X'"
    assert excerpt.red_line(pytest_summary) == "FAILED t.py::test_a - assert 1 == 2"
    assert excerpt.red_line("TIMEOUT after 120s\nFAIL: partial output") == "TIMEOUT after 120s"
    assert excerpt.red_line("worker 'gw3' crashed while running 'proof'\nFAIL: partial") \
        == "worker 'gw3' crashed while running 'proof'"
    assert excerpt.red_line("ran 3\nFAILED (failures=1)") == "ran 3"
    assert excerpt.red_line("one\ntwo") == "two"
    assert excerpt.red_line("Traceback (most recent call last):\n"
                            "subprocess.CalledProcessError: boom\nnote") == "subprocess.CalledProcessError: boom"
    assert excerpt.red_line("", None) == ""


@pytest.mark.parametrize("line,tally", [
    ("15 failed, 2083 passed, 1 skipped in 650.97s (0:10:50)", "15 failed, 2083 passed, 1 skipped"),
    ("=========== 2 passed, 1 error in 3.08s ===========", "2 passed, 1 error"),
    ("no tests ran in 0.01s", "no tests ran"),
    ("FAILED (failures=1)", None), ("Ran 4 tests in 1.000s", None),
])
def test_pytest_end_reads_the_closing_count_line_and_no_other(line, tally):
    """The main check reads a baseline lane's pytest count off this line; a unittest's count names none."""
    found = excerpt.PYTEST_END.match(line)
    assert (found.group(1) if found else None) == tally


def test_tally_counts_reads_every_outcome_the_closing_line_names():
    assert excerpt.tally_counts("15 failed, 2083 passed, 1 skipped") == {"run": 2099, "pass": 2083, "fail": 15, "cannot_run": 1}
    assert excerpt.tally_counts("2 passed, 1 error, 1 xfailed") == {"run": 4, "pass": 3, "fail": 1, "cannot_run": 0}
    assert excerpt.tally_counts("no tests ran") == {"run": 0, "pass": 0, "fail": 0, "cannot_run": 0}


def test_the_short_summary_names_each_failed_proof_file_and_not_a_unittest_count():
    assert excerpt.SUMMARY_HEAD.match("=========================== short test summary info ============================")
    assert not excerpt.SUMMARY_HEAD.match("short test summary info")
    assert excerpt.PROOF_FAIL.match("FAILED tests/test_a.py::test_x - assert 1 == 2").group(1) == "tests/test_a.py"
    assert excerpt.PROOF_FAIL.match("ERROR tests/test_b.py - ImportError").group(1) == "tests/test_b.py"
    assert not excerpt.PROOF_FAIL.match("FAILED (failures=1)")


def test_a_pytest_file_is_collected_by_pytest_and_a_hybrid_runs_whole(tmp_path):
    hybrid = ("def test_reached():\n    pass\n\n\ndef test_unreached():\n    assert False, 'unreached case ran'\n\n\n"
              "if __name__ == '__main__':\n    test_reached()\n")
    tests = plant(tmp_path, {"test_native.py": "def test_a():\n    pass\n", "test_hybrid.py": hybrid})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert "test_native.py::test_a PASSED" in out, out
    assert "test_hybrid.py::proof FAILED" in out and "unreached case ran" in out, out
    assert code == 1, out


def test_a_case_named_by_its_node_id_runs_as_a_pytest_case(tmp_path):
    hybrid = "def test_unreached():\n    pass\n\n\nif __name__ == '__main__':\n    print('main')\n"
    tests = plant(tmp_path, {"test_hybrid.py": hybrid})
    env = {k: v for k, v in os.environ.items() if k != "HARNESS_PROOF_TIMEOUT_S"}
    env["PYTHONPATH"] = os.pathsep.join([str(CLAUDE / "scripts"), str(CLAUDE / "tools"), str(CLAUDE / "hooks")])
    done = subprocess.run([sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", "-p", "no:xdist",
                           "--rootdir", str(tests), "test_hybrid.py::test_unreached"],
                          capture_output=True, text=True, cwd=str(tests), env=env, timeout=120)
    assert done.returncode == 0 and "test_hybrid.py::test_unreached PASSED" in done.stdout, done.stdout + done.stderr


def test_a_main_that_hands_its_file_to_pytest_runs_its_cases_once(tmp_path):
    handoff = ("import sys\n\nimport pytest\n\n\ndef test_case():\n    print('CASE RAN')\n\n\n"
               "if __name__ == '__main__':\n    sys.exit(pytest.main([__file__, '-q', '-s', '-p', 'no:cacheprovider']))\n")
    tests = plant(tmp_path, {"test_handoff.py": handoff})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 0 and "test_handoff.py::proof PASSED" in out, out


def test_a_k_naming_a_case_of_a_bridged_proof_is_refused_with_the_form_that_runs_it(tmp_path):
    """pytest sees a bridged proof as one `proof` item, so `-k <case>` dropped it and a run with nothing else collected
    exited 5 with no reason. The refusal exits 4 and names `HARNESS_CASES_ONLY`, the one filter that runs a case alone."""
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK})
    code, out = run_pytest(tests, "-p", "no:xdist", "-k", "case_ok")
    assert code == pytest.ExitCode.USAGE_ERROR and "HARNESS_CASES_ONLY=" in out and "test_ok.py" in out, out


def test_a_case_selector_on_a_bridged_proof_is_refused_with_the_form_that_runs_it(tmp_path):
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK})
    code, out = run_pytest(tests, "-p", "no:xdist", targets=["test_ok.py::case_ok"])
    assert code == pytest.ExitCode.USAGE_ERROR and "HARNESS_CASES_ONLY=case_ok" in out, out


def test_a_k_naming_the_proof_by_its_file_still_runs_it(tmp_path):
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK})
    code, out = run_pytest(tests, "-p", "no:xdist", "-k", "test_ok")
    assert code == 0 and "test_ok.py::proof PASSED" in out, out


def test_a_k_selecting_a_pytest_case_beside_a_bridged_proof_runs_that_case(tmp_path):
    tests = plant(tmp_path, {"test_native.py": "def test_a():\n    pass\n", "test_ok.py": SCRIPT_OK})
    code, out = run_pytest(tests, "-p", "no:xdist", "-k", "test_a")
    assert code == 0 and "test_native.py::test_a PASSED" in out and "test_ok.py::proof" not in out, out


def test_a_k_matching_no_case_of_a_pytest_file_keeps_pytests_no_tests_exit(tmp_path):
    tests = plant(tmp_path, {"test_native.py": "def test_a():\n    pass\n"})
    code, out = run_pytest(tests, "-p", "no:xdist", "-k", "nothing_matches")
    assert code == pytest.ExitCode.NO_TESTS_COLLECTED and "HARNESS_CASES_ONLY" not in out, out


@pytest.mark.parametrize("name,text", [
    ("planted_test.js", "throw new Error('planted js')\n"),
    ("test_planted.sh", "echo 'FAIL planted sh'\nexit 1\n"),
    ("test_planted.ps1", "Write-Output 'FAIL planted ps1'\nexit 1\n"),
])
def test_each_script_kind_is_a_proof_case_run_by_its_interpreter(tmp_path, name, text):
    tests = plant(tmp_path, {name: text})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert f"{name}::proof FAILED" in out and ("planted" in out or "cannot-run" in out), out
    assert code == 1, out


def test_a_proof_whose_interpreter_is_missing_fails_as_cannot_run_never_green(tmp_path):
    """v1's runner: a cannot-run result is missing coverage, never green. A planted failing `.js` proof must not read
    as a skip when `node` is not on PATH."""
    path = os.pathsep.join(entry for entry in os.environ.get("PATH", "").split(os.pathsep)
                           if not shutil.which("node", path=entry))
    assert shutil.which("node", path=path) is None, path
    tests = plant(tmp_path, {"test_planted.js": "throw new Error('planted js')\n", "test_ok.py": SCRIPT_OK})
    code, out = run_pytest(tests, "-p", "no:xdist", env={"PATH": path})
    assert "test_planted.js::proof FAILED" in out and "cannot-run" in out, out
    assert "SKIPPED" not in out and code == 1, out


def test_a_platform_skip_proof_skips_and_an_exit_2_proof_fails(tmp_path):
    skip = ("import sys\n\nif __name__ == '__main__':\n    print('PLATFORM-SKIP-PROOF test_skip.py: not here')\n"
            "    sys.exit(0)\n")
    unbound = "import sys\n\nif __name__ == '__main__':\n    print('CANNOT-RUN: no target')\n    sys.exit(2)\n"
    tests = plant(tmp_path, {"test_skip.py": skip, "test_unbound.py": unbound})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert "test_skip.py::proof SKIPPED" in out and "not here" in out, out
    assert "test_unbound.py::proof FAILED" in out and "cannot-run" in out, out
    assert code == 1, out


def test_excluded_and_heavy_proofs_skip_with_their_reason_unless_harness_all(tmp_path):
    adaptation = {"proof_excluded": {"test_ok.py": "a report generator"},
                  "proof_heavy": {"test_bad.py": "minutes of real backends"}}
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK, "test_bad.py": SCRIPT_BAD}, adaptation)
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 0, out
    assert "a report generator" in out and "minutes of real backends" in out, out
    code, out = run_pytest(tests, "-p", "no:xdist", "--harness-all")
    assert "test_ok.py::proof PASSED" in out and "test_bad.py::proof FAILED" in out, out


def test_a_proof_timeout_cap_ends_the_proof(tmp_path):
    slow = "import time\n\nif __name__ == '__main__':\n    time.sleep(30)\n"
    tests = plant(tmp_path, {"test_slow.py": slow}, {"proof_timeouts": {"test_slow.py": 2}})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert "test_slow.py::proof FAILED" in out and "TIMEOUT" in out, out


def test_a_serial_proof_skips_when_workers_share_the_machine(tmp_path):
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK, "test_alone.py": SCRIPT_OK},
                  {"proof_serial": {"test_alone.py": "asserts a deadline another proof would stretch"}})
    code, out = run_pytest(tests, "-n", "2")
    assert code == 0, out
    assert "asserts a deadline another proof would stretch" in out and "-p no:xdist" in out, out
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert "test_alone.py::proof PASSED" in out, out


def test_a_proof_under_xdist_runs_one_case_job_at_a_time(tmp_path):
    """The runner gives a proof two case jobs (`HARNESS_CASE_JOBS`); under `-n` every worker already holds a CPU, so the
    bridge hands a worker's proofs one, and a run without xdist keeps the runner's two."""
    record = ("import os\n\nif __name__ == '__main__':\n"
              "    open(os.path.join(os.environ['PLANT_MARK'], os.path.basename(__file__)), 'w').write(os.environ['HARNESS_CASE_JOBS'])\n")
    tests = plant(tmp_path, {"test_a.py": record, "test_b.py": record})
    marks = tmp_path / "jobs"
    marks.mkdir()
    env = {"PLANT_MARK": str(marks), "HARNESS_CASE_JOBS": None}

    def recorded():
        return sorted(mark.read_text() for mark in marks.iterdir())

    code, out = run_pytest(tests, "-n", "2", env=env)
    assert code == 0 and recorded() == ["1", "1"], (recorded(), out)
    for mark in marks.iterdir():
        mark.unlink()
    code, out = run_pytest(tests, "-p", "no:xdist", env=env)
    assert code == 0 and recorded() == ["2", "2"], (recorded(), out)


def test_only_a_shared_xdist_run_records_the_passes_its_bounds_read(tmp_path):
    """The bridge under `-n` writes each proof's and each shard's pass for the next such run to bound from; a run
    without xdist writes none."""
    ok = "import sys\n\nif __name__ == '__main__':\n    sys.exit(0)\n"
    tests = plant(tmp_path, {"test_a.py": ok, "test_b.py": ok}, {"proof_shards": {"test_b.py": 2}})
    store = tests.parent / "logs" / "harness_proof_durations.json"

    def recorded():
        return sorted(json.loads(store.read_text()).get("__shared_passes__", {})) if store.exists() else []

    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 0 and recorded() == [], (recorded(), out)
    code, out = run_pytest(tests, "-n", "2")
    assert code == 0 and recorded() == ["test_a.py", "test_b.py[1/2]", "test_b.py[2/2]"], (recorded(), out)


NATIVE_ENV = (
    "import os\n\n\n"
    "def test_a_native_case_sees_the_proof_environment():\n"
    "    assert os.environ['GIT_CONFIG_GLOBAL'] == os.devnull\n"
    "    assert os.environ['HARNESS_CAPACITY_WARM'] == '0'\n"
    "    assert 'CLAUDE_CODE_SESSION_ID' not in os.environ and 'GIT_INDEX_FILE' not in os.environ\n"
    "    assert os.path.basename(os.path.dirname(os.environ['HOME'])).startswith('harness_proof_'), os.environ['HOME']\n"
    "    assert os.environ['HOME'] != os.environ['HARNESS_CALLER_HOME']\n"
    "    os.environ['PLANT_LEAK'] = '1'\n\n\n"
    "def test_a_native_case_leaves_nothing_for_the_next():\n"
    "    assert 'PLANT_LEAK' not in os.environ\n"
)
NATIVE_GIT = (
    "import os\n\nSEEN = {k: v for k, v in os.environ.items() if k.startswith('GIT_CONFIG_')}\n\n\n"
    "def test_the_callers_git_config_survives_the_conftest():\n"
    "    pairs = {(SEEN['GIT_CONFIG_KEY_%d' % n], SEEN['GIT_CONFIG_VALUE_%d' % n]) for n in range(int(SEEN['GIT_CONFIG_COUNT']))}\n"
    "    assert ('user.name', 'planted') in pairs and ('gc.auto', '0') in pairs, pairs\n"
)


def test_a_native_pytest_file_runs_in_the_proof_environment(tmp_path):
    """`run_proof` gave each pytest file a clean runner's world; a file collected in process gets the same one per case:
    no ambient `CLAUDE_*` or `GIT_*` index, no global git config, a home of its own, and nothing left behind for the
    next case. The machine's temp folder and system git config stay: the floor's delete rows judge the real temp."""
    tests = plant(tmp_path, {"test_env.py": NATIVE_ENV})
    code, out = run_pytest(tests, "-p", "no:xdist",
                           env={"CLAUDE_CODE_SESSION_ID": "planted-ambient", "GIT_INDEX_FILE": "planted-index"})
    assert code == 0 and "2 passed" in out, out


def test_the_conftest_appends_to_the_callers_git_config(tmp_path):
    tests = plant(tmp_path, {"test_git.py": NATIVE_GIT})
    env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "planted"}
    code, out = run_pytest(tests, "-p", "no:xdist", env=env)
    assert code == 0 and "1 passed" in out, out


def test_a_native_case_that_hangs_ends_the_run_at_its_files_cap(tmp_path):
    """A pytest file ran under `run_proof`'s timeout; collected in process, a hang has no one to end it. The case gets
    its file's `proof_timeouts` cap (default 120 s) and a hang names the case and ends the process, which under xdist is
    one worker that the controller reports as crashed. The hang line's `its bound 2s` shows the file's 2 s cap ended it
    rather than the 120 s default. The hang report carries what the case printed before it hung."""
    hang = "import time\n\n\ndef test_hangs():\n    print('reached the planted step')\n    time.sleep(600)\n"
    tests = plant(tmp_path, {"test_hang.py": hang}, {"proof_timeouts": {"test_hang.py": 2}})
    for args, named in ((("-p", "no:xdist"), "HANG: test_hang.py::test_hangs"),
                        (("-n", "2"), "crashed while running 'test_hang.py::test_hangs'")):
        code, out = run_pytest(tests, *args)
        assert code != 0 and named in out, out
        assert "its bound 2s" in out, (args, out)
        assert "reached the planted step" in out, (args, out)


def test_xdist_workers_share_one_pace_file(tmp_path):
    """Under xdist each worker is its own process and the longest proofs start first, so a worker's own passes
    arrive too late to stretch the proof it is running: every worker of a run opens the one file the run's uid
    names, and no worker keeps its pace in memory."""
    tests = plant(tmp_path, {"test_pace.py": PACE_FILE})
    code, out = run_pytest(tests, "-n", "2")
    written = [path.read_text(encoding="utf-8") for path in sorted(tests.glob("pace_*.txt"))]
    assert code == 0 and len(written) == 4, out
    assert len(set(written)) == 1 and "harness_proof_pace_" in written[0], out


def test_a_quarantined_proof_still_runs_and_reports_but_its_failure_is_no_red(tmp_path):
    """`proof_quarantine` names a seen-flaky proof and its cause: it runs as xfail(strict=False), so a failure passes the
    run and shows as xfailed with the cause, and a proof beside it still fails the run."""
    native = "def test_a():\n    assert False\n"
    quarantine = {"proof_quarantine": {"test_flaky.py": "races its own fixture", "test_native.py": "order dependent"}}
    tests = plant(tmp_path / "quarantined", {"test_flaky.py": SCRIPT_BAD, "test_native.py": native}, quarantine)
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert "test_flaky.py::proof XFAIL" in out and "quarantined: races its own fixture" in out, out
    assert "test_native.py::test_a XFAIL" in out and code == 0, out
    tests = plant(tmp_path / "beside", {"test_flaky.py": SCRIPT_BAD, "test_steady.py": SCRIPT_BAD}, quarantine)
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert "test_steady.py::proof FAILED" in out and code == 1, out


def test_a_proof_with_a_longer_bound_starts_before_the_short_ones(tmp_path):
    """Under `-n` the workers take cases in collection order, so a long proof collected late (`test_r...`) sets the run's
    tail. The `proof_timeouts` rows name the long proofs, so their order is the start order: longest bound first."""
    tests = plant(tmp_path, {"test_a_short.py": SCRIPT_OK, "test_0_native.py": "def test_a():\n    pass\n",
                             "test_b_short.py": SCRIPT_OK, "test_z_long.py": SCRIPT_OK, "test_m_longer.py": SCRIPT_OK},
                  {"proof_timeouts": {"test_z_long.py": 300, "test_m_longer.py": 600}})
    code, out = run_pytest(tests, "-p", "no:xdist", "--collect-only", "-q")
    order = re.findall(r"<(?:ProofFile|Module) (test_\w+\.py)>", out)
    assert code == 0 and order == ["test_m_longer.py", "test_z_long.py", "test_a_short.py", "test_b_short.py",
                                   "test_0_native.py"], out


def test_under_xdist_the_longest_proofs_start_on_different_workers(tmp_path):
    """xdist's `load` schedule hands every worker two consecutive items up front (its floor), and a case once sent never
    moves: with the long proofs sorted first, the two longest both went to worker 0 and ran in series. The collection
    order puts one long proof at the head of each worker's opening pair, so the longest proofs run side by side."""
    marks = tmp_path / "marks"
    marks.mkdir()
    record = ("def test_long(request):\n    open(%r + '/' + __name__, 'w').write(request.config.workerinput['workerid'])\n"
              % str(marks).replace("\\", "/"))
    longs = {"test_long_a.py": 600, "test_long_b.py": 500, "test_long_c.py": 400, "test_long_d.py": 300}
    short = "".join("def test_short_%d():\n    pass\n\n\n" % n for n in range(20))
    tests = plant(tmp_path / "run", {**{name: record for name in longs}, "test_short.py": short},
                  {"proof_timeouts": longs})
    code, out = run_pytest(tests, "-n", "2")
    worker = {mark.name: mark.read_text() for mark in marks.iterdir()}
    assert code == 0 and len(worker) == 4, (worker, out)
    assert worker["test_long_a"] != worker["test_long_b"], (worker, out)


def test_a_script_proof_that_outruns_its_bound_is_a_named_red(tmp_path):
    """The bound is the file's `proof_timeouts` entry, else 120 s; the red names the proof and the expiry, and carries
    what the proof printed before it was ended, unflushed lines included, so the red names where it stopped. The
    expiry line survives an output longer than the excerpt's tail."""
    # The planted proof passes if it reaches its own end at 60 s, which the 120 s default would let it do: a red is
    # the 2 s entry, however far the run's pace stretched it, ending it first.
    slow = ("import time\n\nif __name__ == '__main__':\n    for n in range(80):\n        print('line %d' % n)\n"
            "    print('reached the planted step')\n    time.sleep(60)\n")
    tests = plant(tmp_path, {"test_slow.py": slow}, {"proof_timeouts": {"test_slow.py": 2}})
    code, out = run_pytest(tests, "-p", "no:xdist")
    assert code == 1 and "test_slow.py: fail" in out and re.search(r"TIMEOUT after \d+s", out), out
    assert "reached the planted step" in out, out


def test_a_run_without_workers_never_reads_a_parent_runs_pace(tmp_path):
    """Only an xdist worker's uid names its own run: a run without workers inherits its parent run's uid, and that
    run's pace must not stretch this one's bounds."""
    import uuid
    import _proof_runner.deadline as deadline
    uid = "parent-%s" % uuid.uuid4().hex
    pace = Path(deadline.pace_path(uid))
    pace.write_text("5.0\n5.0\n5.0\n", encoding="utf-8")
    try:
        # The parent's pace (5.0) would stretch the 2 s bound to 10 s, and the proof ends itself at 6 s: it passes under
        # the stretched bound, so a red is the 2 s bound having applied.
        slow = "import time\n\nif __name__ == '__main__':\n    time.sleep(6)\n"
        tests = plant(tmp_path, {"test_slow.py": slow}, {"proof_timeouts": {"test_slow.py": 2}})
        code, out = run_pytest(tests, "-p", "no:xdist", env={"PYTEST_XDIST_TESTRUNUID": uid})
        assert code == 1 and re.search(r"TIMEOUT after \d+s", out), out
    finally:
        pace.unlink(missing_ok=True)


MARK = "open(os.path.join(os.environ['PLANT_MARKS'], %r), 'a').write('x\\n')"
# Every shape the runner (`attempt._pytest_cases`) reads as more than a plain pytest file: its result, and the one
# process that may run the script or the main (a second run is an import at collection).
HYBRIDS = {
    "test_main_and_unreached_case.py": (
        "import os\n\n\ndef test_reached():\n    pass\n\n\ndef test_unreached():\n    assert False, 'unreached case ran'\n\n\n"
        "if __name__ == '__main__':\n    " + MARK % "test_main_and_unreached_case" + "\n    test_reached()\n", "FAILED"),
    "test_main_hands_the_file_to_pytest.py": (
        "import os\nimport sys\n\nimport pytest\n\n\ndef test_case():\n    pass\n\n\nif __name__ == '__main__':\n    "
        + MARK % "test_main_hands_the_file_to_pytest" + "\n    sys.exit(pytest.main([__file__, '-q', '-p', 'no:cacheprovider']))\n", "PASSED"),
    "test_main_collects_from_globals.py": (
        "import os\n\n\ndef test_plain():\n    pass\n\n\ndef test_needs_a_fixture(tmp_path):\n    assert False, 'case with an argument ran'\n\n\n"
        "def main():\n    " + MARK % "test_main_collects_from_globals" + "\n    for name, fn in sorted(globals().items()):\n"
        "        if name.startswith('test_') and callable(fn) and fn.__code__.co_argcount == 0:\n            fn()\n\n\n"
        "if __name__ == '__main__':\n    main()\n", "FAILED"),
    "test_script_body_and_a_case.py": (
        "import os\n\n" + MARK % "test_script_body_and_a_case" + "\n\n\ndef test_case():\n    pass\n", "PASSED"),
    "test_script_body_and_a_def_in_a_string.py": (
        "import os\n\nEXAMPLE = \"\"\"\ndef test_example():\n    pass\n\"\"\"\n" + MARK % "test_script_body_and_a_def_in_a_string" + "\n", "FAILED"),
}


def test_a_hybrid_runs_as_the_runner_runs_it_once_and_never_at_collection(tmp_path):
    """The runner runs a hybrid as a script, then its unreached cases, in one isolated process. Imported by pytest
    instead, its script body ran at collection in the controller and in every xdist worker: a consumer's pytest file
    with a script body raced itself there, one `PermissionError` made the workers collect different tests, and xdist
    stopped all 24. Each shape is one `proof` case, and its script or main runs once."""
    marks = tmp_path / "marks"
    marks.mkdir()
    tests = plant(tmp_path, {name: text for name, (text, _) in HYBRIDS.items()})
    code, out = run_pytest(tests, "-n", "2", env={"PLANT_MARKS": str(marks)})
    assert code == 1 and "3 failed, 2 passed in" in out, out
    for name, (_, result) in HYBRIDS.items():
        assert re.search(r"%s %s::proof" % (result, re.escape(name)), out), (name, out)
        assert (marks / name[:-3]).read_text().split() == ["x"], (name, out)


def test_the_serial_pass_runs_only_the_serial_proofs_alone(tmp_path):
    """CI's second pass: `--harness-serial` under `-p no:xdist` runs the `proof_serial` proofs and nothing else, and a
    folder with none passes (pytest's own exit 5 for an empty selection would fail every lane that has none)."""
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK, "test_alone.py": SCRIPT_OK},
                  {"proof_serial": {"test_alone.py": "asserts a deadline another proof would stretch"}})
    code, out = run_pytest(tests, "-p", "no:xdist", "--harness-serial")
    assert code == 0 and "test_alone.py::proof PASSED" in out and "test_ok.py" not in out, out
    none = plant(tmp_path / "none", {"test_ok.py": SCRIPT_OK})
    code, out = run_pytest(none, "-p", "no:xdist", "--harness-serial")
    assert code == 0 and "PASSED" not in out, out


def targets_file(tmp_path, *names):
    path = tmp_path / "targets.txt"
    path.write_text("".join(name + "\n" for name in names), encoding="utf-8", newline="\n")
    return "--harness-targets=%s" % path


UNNAMED = "raise RuntimeError('a file the targets do not name was imported')\n\n\ndef test_x():\n    pass\n"


@pytest.mark.parametrize("lanes", [("-p", "no:xdist"), ("-n", "2")], ids=["one-process", "xdist"])
def test_a_targets_file_runs_the_proofs_it_names_and_opens_no_other(tmp_path, lanes):
    """The main check's range pass: the folder once, the selection in a file. An unnamed module is never imported, so
    it can neither cost nor redden the pass, and a named row in a subfolder keeps that folder's conftest."""
    tests = plant(tmp_path, {"test_script.py": SCRIPT_OK, "test_native.py": "def test_a():\n    pass\n",
                             "test_unnamed.py": UNNAMED, "test_unnamed_script.py": SCRIPT_BAD})
    for folder, name, text in (
            ("floor", "conftest.py", "import pytest\n\n\n@pytest.fixture\ndef row():\n    return 1\n"),
            ("floor", "test_floor_row.py", "def test_row(row):\n    assert row == 1\n"),
            ("floor", "test_floor_unnamed.py", UNNAMED),
            ("fixtures", "test_planted.py", UNNAMED)):
        (tests / folder).mkdir(exist_ok=True)
        (tests / folder / name).write_text(text, encoding="utf-8", newline="\n")
    named = targets_file(tmp_path, "test_script.py", "test_native.py", "floor/test_floor_row.py")
    code, out = run_pytest(tests, *lanes, named)
    assert code == 0 and "3 passed" in out and "unnamed" not in out, out


def test_a_targets_file_holds_for_the_serial_pass(tmp_path):
    tests = plant(tmp_path, {"test_alone.py": SCRIPT_OK, "test_other_alone.py": SCRIPT_BAD},
                  {"proof_serial": {"test_alone.py": "exclusive", "test_other_alone.py": "exclusive"}})
    code, out = run_pytest(tests, "-p", "no:xdist", "--harness-serial", targets_file(tmp_path, "test_alone.py"))
    assert code == 0 and "test_alone.py::proof PASSED" in out and "test_other_alone" not in out, out


@pytest.mark.parametrize("name", ["test_gone.py", "../outside/test_out.py"], ids=["missing", "outside-the-folder"])
def test_a_target_the_folder_cannot_collect_refuses_the_run(tmp_path, name):
    """A named proof that would be dropped without a word is lost coverage, so the run has no verdict."""
    tests = plant(tmp_path, {"test_ok.py": SCRIPT_OK})
    outside = tests.parent / "outside"
    outside.mkdir()
    (outside / "test_out.py").write_text(SCRIPT_OK, encoding="utf-8", newline="\n")
    code, out = run_pytest(tests, "-p", "no:xdist", targets_file(tmp_path, "test_ok.py", name))
    assert code == pytest.ExitCode.USAGE_ERROR and os.path.basename(name) in out, out


def test_every_proof_the_runner_discovers_is_collected():
    """The real folder: each file `harness_tests.py` discovers yields at least one pytest case."""
    env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_PROOF_TIMEOUT_S", "PYTEST_ADDOPTS")}
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                           "-p", "no:xdist", "--harness-all", str(HERE)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(HERE), env=env,
                          timeout=240)
    collected = {Path(line.split("::", 1)[0]).name for line in done.stdout.splitlines() if "::" in line}
    discovered = {os.path.basename(p) for p in catalog.discover(str(HERE))}
    assert discovered and not discovered - collected, sorted(discovered - collected)[:40]


SHARDED = ("import os\n\nif __name__ == '__main__':\n"
           "    mark = os.path.join(os.environ['PLANT_MARKS'], os.environ['HARNESS_PROOF_SHARD'])\n"
           "    open(mark, 'w', encoding='utf-8').write(os.environ['HARNESS_PROOF_SHARD'] + '/'"
           " + os.environ['HARNESS_PROOF_SHARDS'])\n")


def _adaptation(root, rows):
    folder = root / ".claude" / "skills" / "project_subsystems"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "adaptation.json").write_text(json.dumps(rows), encoding="utf-8")


def test_a_shard_row_runs_the_proof_as_one_bridged_item_per_shard(tmp_path):
    """The bridge reads `proof_shards`: one `proof` item per shard, each a child told its `HARNESS_PROOF_SHARD` and
    `HARNESS_PROOF_SHARDS`, so xdist spreads a slow proof's cases over the workers without a part file."""
    marks = tmp_path / "marks"
    marks.mkdir()
    tests = plant(tmp_path, {"test_sharded.py": SHARDED}, {"proof_shards": {"test_sharded.py": 2}})
    code, out = run_pytest(tests, "-n", "2", env={"PLANT_MARKS": str(marks)})
    assert code == 0, out
    assert re.search(r"PASSED test_sharded\.py::proof\[1/2\]", out) and \
        re.search(r"PASSED test_sharded\.py::proof\[2/2\]", out), out
    assert sorted(p.read_text() for p in marks.iterdir()) == ["0/2", "1/2"], sorted(p.name for p in marks.iterdir())


def test_an_unsharded_proof_runs_once_with_no_shard(tmp_path):
    """A proof with no `proof_shards` row is one child, and that child sees no shard, so it runs every case."""
    path = tmp_path / "test_plain.py"
    path.write_text("import os\n\nif __name__ == '__main__':\n"
                    "    assert 'HARNESS_PROOF_SHARD' not in os.environ\n"
                    "    open(os.path.join(os.environ['PLANT_MARKS'], 'once'), 'w', encoding='utf-8').write('x')\n",
                    encoding="utf-8", newline="\n")
    marks = tmp_path / "marks"
    marks.mkdir()
    saved = os.environ.get("PLANT_MARKS")
    os.environ["PLANT_MARKS"] = str(marks)
    try:
        status, _seconds, detail = attempt.run_proof(str(path), timeout=30, root=str(tmp_path))
    finally:
        if saved is None:
            os.environ.pop("PLANT_MARKS", None)
        else:
            os.environ["PLANT_MARKS"] = saved
    assert status == "pass" and [p.name for p in marks.iterdir()] == ["once"], detail


def test_run_proof_reads_the_shard_row_and_runs_each_shard_once(tmp_path):
    """The runner's route (`harness_tests.py` launches `run_proof`) reads the same row: a proof with none selected
    runs all its shards side by side, each told its index and count."""
    marks = tmp_path / "marks"
    marks.mkdir()
    path = tmp_path / "test_sharded.py"
    path.write_text(SHARDED, encoding="utf-8", newline="\n")
    _adaptation(tmp_path, {"proof_shards": {"test_sharded.py": 3}})
    saved = os.environ.get("PLANT_MARKS")
    os.environ["PLANT_MARKS"] = str(marks)
    try:
        assert attempt.shard_count(str(path), str(tmp_path)) == 3
        status, _seconds, detail = attempt.run_proof(str(path), timeout=60, root=str(tmp_path))
    finally:
        if saved is None:
            os.environ.pop("PLANT_MARKS", None)
        else:
            os.environ["PLANT_MARKS"] = saved
    assert status == "pass" and sorted(p.read_text() for p in marks.iterdir()) == ["0/3", "1/3", "2/3"], detail
    assert attempt.shard_count(str(tmp_path / "test_absent.py"), str(tmp_path)) == 1
    _adaptation(tmp_path, {"proof_shards": {"test_sharded.py": "many"}})
    assert attempt.shard_count(str(path), str(tmp_path)) == 1


def test_a_proof_that_hands_its_file_to_the_case_pool_gets_no_extra_pytest_pass(tmp_path):
    """A `main` that hands its file to `run_sharded` runs every case there; the runner must not add a second pytest
    pass over the same cases, which would run each twice under the bridge and the runner."""
    shapes = ("sys.exit(run_sharded(__file__))", "sys.exit(run_sharded(os.path.abspath(__file__), jobs=1))")
    for index, tail in enumerate(shapes):
        path = tmp_path / ("test_handoff_%d.py" % index)
        path.write_text("import os\nimport sys\n\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                        "from _case_pool import run_sharded  # noqa: E402\n\n\ndef test_case():\n    pass\n\n\n"
                        "if __name__ == '__main__':\n    " + tail + "\n", encoding="utf-8", newline="\n")
        assert attempt._pytest_cases(str(path)) == [], tail


def test_pytest_proofs_take_no_lane_and_never_borrow_the_live_pool(tmp_path):
    # A malformed pool path makes any attempt to take or borrow a lane observable without taking a live lane.
    blocker = tmp_path / "not-a-pool"
    blocker.write_text("not a directory")
    check = """
import os
from _case_pool import _budget

def check():
    # A pytest run's lanes are its launcher's and the code a proof exercises must take none (RuntimeSlots.ps1 queues for one when the
    # budget is not '1'), so the proof's environment says a lane is loaned, whatever the caller held.
    assert os.environ['HARNESS_SLOT_BUDGET'] == '1'
    assert 'HARNESS_LANE_CORES' not in os.environ
    assert os.environ['HARNESS_MACHINE_ROOT'] != os.environ['PLANT_LIVE_POOL']
    with _budget(2) as width:
        assert width == 2

"""
    tests = plant(tmp_path, {"test_native.py": check + "def test_slots():\n    check()\n",
                            "test_script.py": check + "if __name__ == '__main__':\n    check()\n"})
    shutil.copy(HERE / "_case_pool.py", tests / "_case_pool.py")
    code, out = run_pytest(tests, "-p", "no:xdist", env={
        "HARNESS_MACHINE_ROOT": str(blocker), "HARNESS_SLOT_DIR": str(blocker),
        "HARNESS_SLOT_BUDGET": None, "HARNESS_LANE_CORES": "1", "PLANT_LIVE_POOL": str(blocker),
    })
    assert code == 0 and "2 passed" in out, out


def test_pytest_default_bound_uses_the_120_second_proof_limit(bridge):
    assert bridge._timeout(Path("test_no_override.py")) == 120


def test_serial_pass_rejects_xdist_instead_of_reporting_an_empty_green(tmp_path):
    tests = plant(tmp_path, {"test_alone.py": SCRIPT_OK}, {"proof_serial": {"test_alone.py": "exclusive fixture"}})
    code, out = run_pytest(tests, "-n", "2", "--harness-serial")
    assert code == pytest.ExitCode.USAGE_ERROR and "--harness-serial" in out, out


def test_a_proof_never_waits_on_this_machines_free_memory(tmp_path):
    # A proof that launches a real child through the sidecar launchers met the live memory floors: with a local model
    # server holding 19 GiB, test_sidecar_fanout.py waited out its timeout. No proof tests this machine's memory; a proof
    # of the gate itself sets its own floors.
    from _proof_runner import attempt
    env = attempt.proof_env(str(tmp_path), 60, root=str(CLAUDE.parent))
    assert env.get("LAUNCH_MIN_COMMIT_GIB") == "0" and env.get("LAUNCH_MIN_PHYSICAL_GIB") == "0", env.get("LAUNCH_MIN_COMMIT_GIB")


def test_a_proof_stamps_the_reaper_under_its_own_temp_root(tmp_path, monkeypatch):
    """`proof_env` names the checkout as `CLAUDE_PROJECT_DIR`, which the reaper's cache falls back to, so a proof that ran a
    real dispatcher stamped the live `.claude/.cache/runaway-scan-reaper.stamp` and moved it under the census proof's
    snapshot of it (main check 46258198639). The runner plants the reaper's cache under the proof's temp root: the cache
    resolves there, and a real dispatcher run in that environment stamps there."""
    import runaway_scan_reaper
    env = attempt.proof_env(str(tmp_path), 60, root=str(CLAUDE.parent))
    for name in ("HARNESS_REAPER_CACHE_DIR", "CLAUDE_PROJECT_DIR"):
        if name in env:
            monkeypatch.setenv(name, env[name])
        else:
            monkeypatch.delenv(name, raising=False)
    cache = Path(runaway_scan_reaper.cache_dir()).resolve()
    assert tmp_path.resolve() in cache.parents, cache
    if os.name != "nt":
        return
    payload = {"hook_event_name": "PostToolUse", "tool_name": "Write", "session_id": "reaper-stamp-proof",
               "cwd": str(tmp_path), "tool_input": {"file_path": str(tmp_path / "note.md"), "content": "x"},
               "tool_response": {"success": True}}
    child = dict(env, HARNESS_HOOK_STATE_DIR=str(tmp_path / "state"), PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, str(CLAUDE / "hooks" / "post_edit_dispatch.py")], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=child,
                          cwd=str(tmp_path), timeout=120)
    assert done.returncode == 0, done.stderr
    assert (cache / runaway_scan_reaper.STAMP_NAME).is_file(), sorted(p.name for p in tmp_path.rglob("*stamp*"))


# Git Bash's `/tmp` is a `usertemp` mount: the first MSYS process to start fixes its target from its own TMP/TEMP in a
# per-user region that every later MSYS process joins until the last one exits. A proof child's TEMP is its own temp
# root, which the runner deletes, so a proof's bash that started first made every concurrent bash's `/tmp` a folder that
# then vanished ("could not find /tmp"). The proof plants a copy of Git's MSYS binaries: a copy has its own region, so
# the case never touches the machine's.
_MSYS_COPY = ("bash.exe", "mount.exe", "sleep.exe", "msys-2.0.dll", "msys-readline8.dll", "msys-ncursesw6.dll",
              "msys-iconv-2.dll", "msys-intl-8.dll")
_HOLDING_PROOF = (
    "import os, subprocess, time\n\n"
    "if __name__ == '__main__':\n"
    "    marks = os.environ['PLANT_MARKS']\n"
    "    first = subprocess.Popen([os.path.join(os.environ['PLANT_MSYS'], 'usr', 'bin', 'sleep.exe'), '120'])\n"
    "    time.sleep(1.5)\n"
    "    open(os.path.join(marks, 'up'), 'w').write('x')\n"
    "    for _ in range(600):\n"
    "        if os.path.exists(os.path.join(marks, 'go')):\n"
    "            break\n"
    "        time.sleep(0.1)\n"
    "    first.kill()\n")


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows' MSYS runtime")
def test_a_proofs_temp_root_never_becomes_a_concurrent_bashs_tmp(tmp_path, monkeypatch):
    import tempfile
    import threading
    import _msys
    root = _msys.git_root()
    assert root, "Git for Windows is not installed"
    msys = tmp_path / "msys"
    (msys / "usr" / "bin").mkdir(parents=True)
    (msys / "etc").mkdir()
    for name in _MSYS_COPY:
        shutil.copy(os.path.join(root, "usr", "bin", name), msys / "usr" / "bin" / name)
    shutil.copy(os.path.join(root, "etc", "fstab"), msys / "etc" / "fstab")
    machine_temp = tmp_path / "machine_temp"
    machine_temp.mkdir()
    marks = tmp_path / "marks"
    marks.mkdir()
    path = tmp_path / "test_holds_msys.py"
    path.write_text(_HOLDING_PROOF, encoding="utf-8", newline="\n")
    for name, value in (("TMP", machine_temp), ("TEMP", machine_temp), ("PLANT_MARKS", marks), ("PLANT_MSYS", msys),
                        ("CLAUDE_CODE_GIT_BASH_PATH", msys / "usr" / "bin" / "bash.exe")):
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(machine_temp))
    seen = {}
    unrelated = None
    runner = threading.Thread(target=lambda: seen.update(
        done=attempt.run_proof(str(path), timeout=60, root=str(tmp_path))))
    try:
        runner.start()
        for _ in range(300):
            if (marks / "up").exists():
                break
            time.sleep(0.1)
        assert (marks / "up").exists(), seen
        # An unrelated MSYS process (a session's shell, a watcher) starts while the proof runs and outlives it.
        unrelated = subprocess.Popen([str(msys / "usr" / "bin" / "sleep.exe"), "120"])
        time.sleep(1.5)
        (marks / "go").write_text("x")
        runner.join(60)
        status, _seconds, detail = seen["done"]
        assert status == "pass", detail
        mounts = subprocess.run([str(msys / "usr" / "bin" / "mount.exe")], capture_output=True, text=True,
                                timeout=30).stdout.splitlines()
        temp_mount = [line for line in mounts if " on /tmp " in line]
        shell = subprocess.run([str(msys / "usr" / "bin" / "bash.exe"), "-c", "true"], capture_output=True, text=True,
                               timeout=30)
        assert len(temp_mount) == 1 and temp_mount[0].split(" on /tmp ")[0].replace("\\", "/").rstrip("/") == \
            machine_temp.as_posix(), temp_mount
        assert shell.stderr == "", shell.stderr
    finally:
        (marks / "go").write_text("x")
        runner.join(60)
        if unrelated:
            unrelated.kill()
            unrelated.wait()
        _msys.release_user_regions()
