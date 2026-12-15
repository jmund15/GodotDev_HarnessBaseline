"""Proof that a gate's time is not spent on work that cannot change its verdict or its environment.

- A run's alone work (SERIAL proofs and alone retries) takes the machine once: each separate take waits for
  every running proof on the machine to end, and no run there starts a proof meanwhile.
- Assertion failures retry before timeouts, shortest first; once one fails alone an unranged close cannot
  pass, so no later retry runs. A ranged close (the main check's `--range-start` mode) runs every retry, and a
  proof that times out again alone is a red the FIRST RED bisect skips. A close counts only a red that is not
  pre-existing at its base, and reruns its reds at that base side by side.
- `--also` adds named proofs to a ranged close's selection and runs each once: no timeout or alone retry.
- A proof runs on the PATH the runner gives it (`_proof_path`), the same from a session and from the main check: Git's
  binary folder is its one Git folder, so `git` spawns one process, not a launcher and the binary.
- A proof that checks every tracked row is bound to every file under `.claude/`.

A close's scheduling is decided in process: `planted_close` answers each proof's launch (a red while `unit.py` is bad, a
race that passes on its alone retry, a timeout) with no child and no sleep, through the real close checkout, slot
admission and retries. `case_a_ranged_close_runs_every_alone_retry` is the close's live end-to-end: real children in a
real private checkout.

    python3 .claude/tests/test_harness_tests_gate_time.py
"""
from collections import Counter
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

_SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_tests  # noqa: E402
from _harness_repo_case import RepoCase  # noqa: E402
from _case_pool import check, checked_cases, run_cases  # noqa: E402

def make_repo(durations):
    repo = tempfile.mkdtemp(prefix="harness_gate_time_")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    os.makedirs(os.path.join(repo, ".claude", "tests"))
    harness_tests.STAMP_PATH = os.path.join(repo, "stamp.json")
    with open(os.path.join(repo, "harness_proof_durations.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(durations, fh)
    return repo


def write_proof(repo, name):
    path = os.path.join(repo, ".claude", "tests", name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import sys\nsys.exit(0)\n")
    return path


def run_stubbed(repo, paths, outcomes, options=None, serial=(), peer=False, on_launch=None):
    """Run planted proof outcomes through real slot admission. Return statuses, details, launches
    as (proof name, machine held), exclusive takes, and stdout. `on_launch(name)` runs inside each launch."""
    launches, takes, holder = [], [], {}
    real_take = harness_tests._take_slots
    real_make = harness_tests._run_context
    slots = os.path.join(repo, "slots")

    def make(*args, **kwargs):
        holder["ctx"] = ctx = real_make(*args, **kwargs)
        return ctx

    def stub(proof, timeout=None, root=None, **_):
        name = os.path.basename(proof)
        launches.append((name, holder["ctx"].held))
        if on_launch:
            on_launch(name)
        return outcomes[name].pop(0)

    def take(exclusive, count=1, split=None):
        if exclusive:
            takes.append(exclusive)
        return real_take(exclusive, count, split=split)

    statuses, details, buf = {}, {}, io.StringIO()
    options = options or harness_tests.RunOptions()
    if options.root is None:
        options = options._replace(root=repo)
    with patch.dict(os.environ, HARNESS_SLOT_DIR=slots, HARNESS_MACHINE_SLOTS="2"), \
            patch.multiple(harness_tests, run_proof=stub, _take_slots=take, _run_context=make,
                           SERIAL=dict.fromkeys(serial),
                           durations_path=lambda: os.path.join(repo, "harness_proof_durations.json")), \
            contextlib.redirect_stdout(buf):
        os.environ.pop("HARNESS_SLOT_BUDGET", None)
        os.environ.pop("HARNESS_DEADLINE", None)
        held = harness_tests._slot_pool.take(folder=slots, width=2) if peer else []
        try:
            if peer:
                assert len(held) == 1, "the planted peer must hold one lane"
                os.environ["HARNESS_DEADLINE"] = str(time.time() + 5)
            harness_tests._run_selected(paths, False, statuses, details, options)
        finally:
            harness_tests._slot_pool.release_all(held)
    names = {os.path.basename(p): s for p, s in statuses.items()}
    return names, {os.path.basename(p): d for p, d in details.items()}, launches, takes, buf.getvalue()


def confirmations(launches):
    counts = Counter()
    for name, _ in launches:
        counts[name] += 1
        if counts[name] == 2:
            yield name


FLAKY_OUTCOMES = [("fail", 1.0, "AssertionError: load"), ("pass", 1.0, "")]


def case_an_ordinary_confirmation_takes_no_exclusive_lease():
    durations = {"test_a.py": 1.0, "test_b.py": 1.0}
    with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
        repo = make_repo(durations)
        paths = [write_proof(repo, name) for name in durations]
        statuses, _, launches, takes, _ = run_stubbed(repo, paths, {name: list(FLAKY_OUTCOMES) for name in durations})
    check("ordinary confirmations take no exclusive lease",
          statuses == dict.fromkeys(durations, "pass") and sorted(confirmations(launches)) == sorted(durations)
          and len(takes) == 0, "statuses=%s exclusive takes=%d" % (statuses, len(takes)))


def case_a_peer_lane_never_stalls_a_confirmation():
    name = "test_flaky.py"
    with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
        repo = make_repo({name: 1.0})
        path = write_proof(repo, name)
        statuses, _, launches, takes, out = run_stubbed(repo, [path], {name: list(FLAKY_OUTCOMES)}, peer=True)
    check("a confirmation passes as flaky with the other lane still held",
          statuses == {name: "pass"} and list(confirmations(launches)) == [name] and "FLAKY" in out,
          "statuses=%s launches=%s exclusive takes=%d" % (statuses, launches, len(takes)))


def case_a_serial_proof_keeps_its_own_exclusive_take():
    durations = {"test_a.py": 1.0, "test_serial.py": 1.0}
    with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
        repo = make_repo(durations)
        paths = [write_proof(repo, name) for name in durations]
        statuses, _, launches, takes, _ = run_stubbed(repo, paths, {
            "test_a.py": list(FLAKY_OUTCOMES), "test_serial.py": [("pass", 1.0, "")]}, serial=("test_serial.py",))
        check("the SERIAL batch takes the machine once and releases it before the ordinary confirmation",
              statuses == dict.fromkeys(durations, "pass") and len(takes) == 1
              and launches == [("test_a.py", False), ("test_serial.py", True), ("test_a.py", False)],
              "statuses=%s launches=%s exclusive takes=%d" % (statuses, launches, len(takes)))

        repo = make_repo({"test_serial.py": 1.0})
        path = write_proof(repo, "test_serial.py")
        statuses, _, launches, takes, _ = run_stubbed(repo, [path], {
            "test_serial.py": list(FLAKY_OUTCOMES)}, serial=("test_serial.py",))
        check("a SERIAL confirmation takes its own exclusive lease by name",
              statuses == {"test_serial.py": "pass"} and list(confirmations(launches)) == ["test_serial.py"]
              and len(takes) == 2, "statuses=%s launches=%s exclusive takes=%d" % (statuses, launches, len(takes)))


def case_a_red_alone_skips_the_timeout_retries():
    durations = {"test_aslow.py": 1.0, "test_red.py": 1.0, "test_flaky.py": 1.0}
    repo = make_repo(durations)
    paths = [write_proof(repo, name) for name in sorted(durations)]
    timeout = ("fail", 3.0, "TIMEOUT after 3s")
    red = ("fail", 1.0, "FAIL: the claim\nAssertionError: real")
    outcomes = {"test_aslow.py": [timeout, ("pass", 1.0, "")],
                "test_red.py": [red, red],
                "test_flaky.py": [("fail", 1.0, "AssertionError: race"), ("pass", 1.0, "")]}
    statuses, details, launches, _, out = run_stubbed(repo, paths, outcomes)
    retries = list(confirmations(launches))
    check("assertion failures retry alone before timeouts",
          retries[:2] == ["test_flaky.py", "test_red.py"], "retries=%s" % retries)
    check("a proof that failed alone leaves the timeout retries unrun, reported skipped with the red named",
          statuses == {"test_aslow.py": "skipped", "test_red.py": "fail", "test_flaky.py": "pass"}
          and "test_red.py" in details.get("test_aslow.py", "") and "test_aslow.py" not in retries
          and "harness_tests: 1 timeout retry not run: the run is already red (test_red.py failed alone)" in out,
          "statuses=%s retries=%s detail=%r" % (statuses, retries, details.get("test_aslow.py")))

    # A fresh repo: the first run dropped test_red.py's recorded pass, and a cold assertion failure is not retried.
    repo = make_repo(durations)
    paths = [write_proof(repo, name) for name in sorted(durations)]
    outcomes = {"test_aslow.py": [timeout, ("pass", 1.0, "")], "test_red.py": [red, red],
                "test_flaky.py": [("pass", 1.0, "")]}
    seen = []

    def judge(reds):
        seen.append(sorted(os.path.basename(p) for p in reds))
        return False
    statuses, _, launches, _, _ = run_stubbed(repo, paths, outcomes, harness_tests.RunOptions(red=harness_tests.RedRule.judge(judge)))
    check("a red the run's judge excuses (pre-existing) leaves the timeout retries running",
          statuses == {"test_aslow.py": "pass", "test_red.py": "fail", "test_flaky.py": "pass"}
          and seen == [["test_red.py"]], "statuses=%s judge saw %s" % (statuses, seen))


def case_timeout_retries_confirm_side_by_side_after_the_assertion_retries():
    durations = {"test_flaky.py": 1.0, "test_slow_a.py": 1.0, "test_slow_b.py": 1.0}
    repo = make_repo(durations)
    paths = [write_proof(repo, name) for name in sorted(durations)]
    lock, seen, running, overlap = threading.Lock(), Counter(), [0], []

    def hold_the_retry(name):
        with lock:
            seen[name] += 1
            if not (name.startswith("test_slow") and seen[name] == 2):
                return
            running[0] += 1
            overlap.append(running[0])
        time.sleep(0.5)
        with lock:
            running[0] -= 1
    timeout = ("fail", 3.0, "TIMEOUT after 3s")
    outcomes = {"test_flaky.py": [("fail", 1.0, "AssertionError: race"), ("pass", 1.0, "")],
                "test_slow_a.py": [timeout, ("pass", 1.0, "")], "test_slow_b.py": [timeout, ("pass", 1.0, "")]}
    statuses, _, launches, _, _ = run_stubbed(repo, paths, outcomes, on_launch=hold_the_retry)
    retries = list(confirmations(launches))
    check("an assertion retry runs first, alone, and the timeout retries it cannot latch on run side by side",
          statuses == dict.fromkeys(durations, "pass") and retries[0] == "test_flaky.py" and max(overlap or [0]) == 2,
          "statuses=%s retries=%s overlap=%s" % (statuses, retries, overlap))


def case_a_close_judges_only_new_reds():
    reds = {"/x/test_old.py": "FAIL: same\n", "/x/test_new.py": "FAIL: mine\n"}
    calls, memo = [], {}
    real = harness_tests._reds_at

    def at_base(root, rev, failing, answers=None):
        calls.append(sorted(os.path.basename(p) for p in failing))
        if answers is not None:
            for proof in failing:
                answers[proof] = 'red' if proof == "/x/test_old.py" else 'pass'
        return {"/x/test_old.py": "FAIL: same\n"}
    harness_tests._reds_at = at_base
    try:
        new = harness_tests._new_reds("/x", "base", reds, memo)
        again = harness_tests._new_reds("/x", "base", {"/x/test_old.py": "FAIL: same\n"}, memo)
    finally:
        harness_tests._reds_at = real
    check("a close's judge counts a red pre-existing at its base as no reason to stop, and reruns base once per proof",
          new == ["/x/test_new.py"] and again == [] and calls == [["test_new.py", "test_old.py"]],
          "new=%s again=%s calls=%s" % (new, again, calls))


def case_a_red_alone_skips_the_other_assertion_retries():
    durations = {"test_along.py": 9.0, "test_zshort.py": 1.0}
    repo = make_repo(durations)
    paths = [write_proof(repo, name) for name in sorted(durations)]
    red = ("fail", 1.0, "FAIL: the claim\nAssertionError: real")
    statuses, details, launches, _, out = run_stubbed(
        repo, paths, {"test_along.py": [red, red], "test_zshort.py": [red, red]})
    retries = list(confirmations(launches))
    check("the shortest assertion failure retries alone first, and once it fails alone the rest stay red unretried",
          retries == ["test_zshort.py"] and statuses == {"test_along.py": "fail", "test_zshort.py": "fail"}
          and "not retried alone" in details.get("test_along.py", "") and "test_zshort.py" in details.get("test_along.py", "")
          and "1 assertion retry not run: the run is already red (test_zshort.py failed alone)" in out,
          "retries=%s statuses=%s detail=%r" % (retries, statuses, details.get("test_along.py")))


def case_reds_rerun_at_base_side_by_side():
    import contextlib as _cl
    import threading
    import time as _time
    root = tempfile.mkdtemp(prefix="harness_gate_time_base_")
    failing = []
    for name in ("test_a.py", "test_b.py", "test_c.py"):
        path = os.path.join(root, ".claude", "tests", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()
        failing.append(path)
    live, peak, lock = [0], [0], threading.Lock()

    @_cl.contextmanager
    def checkout(repo_root, rev, proofs=()):
        yield root

    def launch(path, timeout=None, root=None, *args, **kwargs):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        _time.sleep(0.3)
        with lock:
            live[0] -= 1
        return ("fail", 0.3, "FAIL: " + os.path.basename(path))
    real = harness_tests._revision_checkout, harness_tests._run_context

    def make(*args, **kwargs):
        ctx = real[1](*args, **kwargs)
        ctx.launch = lambda job: launch(job.proof, job.timeout, job.root)
        return ctx

    saved = dict(os.environ)
    os.environ["HARNESS_SLOT_DIR"] = os.path.join(root, "slots")
    os.environ["HARNESS_MACHINE_SLOTS"] = "3"
    os.environ["HARNESS_TEST_JOBS"] = "3"
    os.environ.pop("HARNESS_SLOT_BUDGET", None)  # a runner inside an inherited lane runs serially by design
    harness_tests._revision_checkout, harness_tests._run_context = checkout, make
    buf = io.StringIO()
    try:
        with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(buf):
            reds = harness_tests._reds_at(root, "base", failing)
    finally:
        harness_tests._revision_checkout, harness_tests._run_context = real
        os.environ.clear()
        os.environ.update(saved)
    check("a red's rerun at base runs beside the others, each start printed",
          peak[0] > 1 and sorted(os.path.basename(p) for p in reds) == ["test_a.py", "test_b.py", "test_c.py"]
          and buf.getvalue().count("classifying red") == 3,
          "peak=%d reds=%s out=%r" % (peak[0], sorted(reds), buf.getvalue()))


class _CloseRepo(RepoCase):
    """A planted repo whose range sets `.claude/hooks/unit.py` to `bad`, so a proof reading it fails at HEAD
    and passes at the range start."""

    def tmp_path(self, name):
        return os.path.join(self.tmp.name, name).replace("\\", "/")


READ_UNIT = ("from pathlib import Path\n"
             "unit = (Path(__file__).resolve().parents[1] / 'hooks/unit.py').read_text()\n")


def close_repo(proofs, durations, planted=False):
    """(case, range start) with `proofs` ({file name: source}) committed at the range start and `unit.py` set
    to `bad` by the range's one commit. Each proof's source may hold `%(log)r` and `%(marker)r`, its start log
    and its once-marker, under the case's temp root."""
    case = _CloseRepo("runTest")
    case.setUp()
    case.write(".claude/hooks/unit.py", "VALUE = 'good'\n")
    for name, source in proofs.items():
        case.write(".claude/tests/" + name,
                   source % {"log": case.tmp_path(name), "marker": case.tmp_path(name + ".marker")})
    # Only a sleeping proof is meant to time out, and its sleep outlasts the cap. A loaded machine that starts a
    # proof late must not turn it into a timeout, so every other proof gets a cap no start delay reaches.
    case.write(".claude/skills/project_subsystems/adaptation.json", json.dumps(
        {"proof_timeouts": {name: 6 if name in SLEEPERS else 60 for name in proofs}}))
    durations_path = case.tmp_path("proof_durations.json")
    with open(durations_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(durations, fh)
    patch.object(harness_tests, "durations_path", lambda: durations_path).start()
    patch.object(harness_tests, "_TIMEOUT_SEC", 1).start()
    if planted:
        planted_close(case)
    case.base = case.commit("plant the proofs")
    case.git("update-ref", "refs/remotes/origin/main", case.base)
    case.write(".claude/hooks/unit.py", "VALUE = 'bad'\n")
    case.commit("break the unit")
    return case, case.base


def close_once(case, base=None, **options):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = harness_tests._close_once(str(case.repo), base=base, **options)
    return code, out.getvalue()


def close_record(case):
    return json.loads(Path(case.stamp).read_text(encoding="utf-8"))["close"]


def starts(case, name):
    try:
        return len(Path(case.tmp_path(name)).read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0


# What each planted proof does. `unit.py` reads `bad` in the working tree and `good` at the range start, as in `RED`.
PLANTED = {"test_green.py": "ok", "test_red.py": "red", "test_red2.py": "red2", "test_flaky.py": "flaky", "test_slow.py": "slow_once",
           "test_hang.py": "hang", "test_also_hang.py": "hang"}
SLEEPERS = ("test_slow.py", "test_hang.py", "test_also_hang.py")  # the proofs that would run past their 6 s cap


def planted_close(case):
    """Replace the proof launch (`run_proof`) with planted answers keyed by proof name, each logging its start as the real
    proofs do. A red fails while the checkout it runs in reads `bad`; a flaky proof fails once; a slow-once proof times
    out once; a hanging proof always times out. Everything else, the checkout, slot admission and the retries, is real."""
    def launch(path, timeout=None, root=None, **_):
        name, kind = os.path.basename(path), PLANTED[os.path.basename(path)]
        first = starts(case, name) == 0
        with open(case.tmp_path(name), "a", encoding="utf-8") as fh:
            fh.write("x\n")
        unit = (Path(root) / ".claude" / "hooks" / "unit.py").read_text(encoding="utf-8")
        if kind in ("red", "red2"):
            return ("fail", 0.1, "FAIL: unit regressed" + (" again" if kind == "red2" else "")) if "bad" in unit \
                else ("pass", 0.1, "")
        if kind == "flaky" and first:
            return "fail", 0.1, "FAIL: shared temp race"
        if kind == "hang" or (kind == "slow_once" and first):
            return "fail", 6.0, "TIMEOUT after 6s"
        return "pass", 0.1, ""
    patcher = patch.object(harness_tests, "run_proof", launch)
    patcher.start()
    case.addCleanup(patcher.stop)


def check_close(label, ok, case, out, detail=""):
    lines = [line for line in out.splitlines() if "harness_tests:" in line or line.startswith(("FAIL", "FIRST RED"))]
    check(label, ok, "%s starts: %r; close lines: %s" % (detail, {
        name: starts(case, name) for name in ("test_red.py", "test_red2.py", "test_slow.py",
                                              "test_hang.py", "test_also_hang.py")}, lines[-6:]))


RED = READ_UNIT + ("import sys\n"
                   "with open(%(log)r, 'a') as fh:\n"
                   "    fh.write('x\\n')\n"
                   "if 'bad' in unit:\n"
                   "    print('FAIL: unit regressed')\n"
                   "    sys.exit(1)\n")
RED2 = READ_UNIT + ("import sys\n"
                    "with open(%(log)r, 'a') as fh:\n"
                    "    fh.write('x\\n')\n"
                    "if 'bad' in unit:\n"
                    "    print('FAIL: unit regressed again')\n"
                    "    sys.exit(1)\n")
FLAKY = READ_UNIT + ("import os, sys\n"
                     "with open(%(log)r, 'a') as fh:\n"
                     "    fh.write('x\\n')\n"
                     "if not os.path.exists(%(marker)r):\n"
                     "    open(%(marker)r, 'w').close()\n"
                     "    print('FAIL: shared temp race')\n"
                     "    sys.exit(1)\n")
SLOW_ONCE = READ_UNIT + ("import os, sys, time\n"
                         "with open(%(log)r, 'a') as fh:\n"
                         "    fh.write('x\\n')\n"
                         "if not os.path.exists(%(marker)r):\n"
                         "    open(%(marker)r, 'w').close()\n"
                         "    time.sleep(10)\n")
HANG = READ_UNIT + ("import time\n"
                    "with open(%(log)r, 'a') as fh:\n"
                    "    fh.write('x\\n')\n"
                    "time.sleep(30)\n")


def case_a_ranged_close_runs_the_timeout_retry_after_a_red_fails_alone():
    case, base = close_repo({"test_red.py": RED, "test_slow.py": SLOW_ONCE},
                            {"test_red.py": 1.0, "test_slow.py": 1.0}, planted=True)
    try:
        code, out = close_once(case, base, ranged=True)
        check_close("a ranged close runs the timeout retry after a red fails alone",
                    starts(case, "test_slow.py") == 2 and "not run: the run is already red" not in out
                    and [r["proof"] for r in close_record(case)["red"]] == ["test_red.py"], case, out)
    finally:
        case.doCleanups()

    case, base = close_repo({"test_red.py": RED, "test_slow.py": SLOW_ONCE},
                            {"test_red.py": 1.0, "test_slow.py": 1.0}, planted=True)
    try:
        code, out = close_once(case, ranged=False)
        check_close("an unranged close still skips the timeout retry after a red fails alone",
                    starts(case, "test_slow.py") == 1
                    and "1 timeout retry not run: the run is already red (test_red.py failed alone)" in out,
                    case, out)
    finally:
        case.doCleanups()


def case_a_green_close_prints_a_push_refspec_git_accepts_for_a_new_remote_branch():
    """`git push origin <sha>:main` is refused ("not a full refname") when the remote has no `main` yet; the full ref
    is accepted whether or not the branch exists, and the proved-push contract reads both."""
    case, base = close_repo({"test_green.py": READ_UNIT + "import sys\nsys.exit(0)\n"}, {"test_green.py": 1.0}, planted=True)
    try:
        code, out = close_once(case, ranged=False)
        head = case.git("rev-parse", "HEAD").strip()
        remote, target = harness_tests._push_range.push_destination(str(case.repo))
        printed = [line for line in out.splitlines() if "push the commit this close proved" in line]
        check_close("a green close prints `git push <remote> <sha>:refs/heads/<branch>`",
                    code == 0 and printed == ["harness_tests: push the commit this close proved: git push %s %s:refs/heads/%s"
                                              % (remote, head, target)], case, out, "printed=%r" % printed)
    finally:
        case.doCleanups()


def case_a_timeout_red_skips_the_first_red_bisect():
    case, base = close_repo({"test_red.py": RED, "test_hang.py": HANG},
                            {"test_red.py": 1.0, "test_hang.py": 1.0}, planted=True)
    try:
        code, out = close_once(case, base, ranged=True)
        reds = {r["proof"]: r for r in close_record(case)["red"]}
        check_close("a proof that times out again alone is a red the FIRST RED bisect skips",
                    reds.get("test_hang.py", {}).get("commit", "missing") is None
                    and reds.get("test_hang.py", {}).get("cause") == "timeout"
                    and starts(case, "test_hang.py") == 2, case, "")
    finally:
        case.doCleanups()


# The traceback Python 3.14 prints when a proof's own subprocess call times out, captured from a live close's red
# detail and trimmed to its frames.
OWN_SUBPROCESS_TIMEOUT = (
    "Traceback (most recent call last):\n"
    "  File \"C:\\...\\tests\\test_x.py\", line 188, in run_x\n"
    "    subprocess.run(cmd, check=True, timeout=600)\n"
    "  File \"C:\\...\\Lib\\subprocess.py\", line 1607, in _wait\n"
    "    raise TimeoutExpired(self.args, timeout)\n"
    "subprocess.TimeoutExpired: Command '['C:\\\\...\\\\python.exe', '-I', '...']' timed out after 600 seconds\n")


def case_a_proof_whose_own_subprocess_timed_out_is_a_timeout():
    details = [OWN_SUBPROCESS_TIMEOUT, "TIMEOUT after 900s", "FAIL: unit regressed\n",
               "Traceback (most recent call last):\nsubprocess.TimeoutExpired raised, then caught\nAssertionError: x\n"]
    check("a red whose detail is the runner's TIMEOUT or ends in subprocess.TimeoutExpired is a timeout; others are not",
          [harness_tests._timeout_detail(d) for d in details] == [True, True, False, False], details)


def case_a_ranged_close_runs_every_alone_retry():
    case, base = close_repo({"test_flaky.py": FLAKY, "test_red.py": RED, "test_red2.py": RED2},
                            {"test_flaky.py": 1.0, "test_red.py": 1.0, "test_red2.py": 1.0})
    try:
        code, out = close_once(case, base, ranged=True)
        reds = {r["proof"]: r for r in close_record(case)["red"]}
        check_close("a ranged close runs the second alone retry a red alone would have skipped",
                    sorted(reds) == ["test_red.py", "test_red2.py"]
                    and not any("not retried alone" in (r.get("detail") or "") for r in reds.values())
                    and "alone retries 3," in out, case, out)
    finally:
        case.doCleanups()


def case_also_runs_a_named_proof_once_in_the_pool():
    also_hang = ("import time\n"
                 "with open(%(log)r, 'a') as fh:\n"
                 "    fh.write('x\\n')\n"
                 "time.sleep(30)\n")
    case, base = close_repo({"test_red.py": RED, "test_also_hang.py": also_hang},
                            {"test_red.py": 1.0, "test_also_hang.py": 1.0}, planted=True)
    try:
        code, out = close_once(case, base, ranged=True, also=[".claude/tests/test_also_hang.py"])
        record = close_record(case)
        check_close("--also adds its proof to the close's selection and runs it once, with no retry",
                    "test_also_hang.py" in record["proofs"] and starts(case, "test_also_hang.py") == 1,
                    case, out)
    finally:
        case.doCleanups()


def case_a_proof_runs_git_the_same_from_a_session_and_the_main_check():
    if os.name != "nt":
        print("ok   (the Git Bash PATH is a Windows condition; nothing to strip here)")
        return
    root = tempfile.mkdtemp(prefix="harness_gate_git_")
    binary = os.path.join(root, "mingw64", "bin")
    git_dirs = [os.path.join(root, *parts) for parts in (("usr", "bin"), ("usr", "local", "bin"), ("bin",), ("cmd",))]
    home_bin = os.path.join(os.path.expanduser("~"), "bin")
    kept = [os.path.join(root, "other"), os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")]
    for folder in git_dirs + [binary, kept[0]]:
        os.makedirs(folder, exist_ok=True)
    for folder in (os.path.join(root, "cmd"), binary):
        open(os.path.join(folder, "git.exe"), "wb").close()
    probe = os.path.join(root, "test_path_probe.py")
    with open(probe, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import os, shutil, sys\nsys.stdout.write('%s\\n%s\\n%s' % (shutil.which('git'), "
                 "os.environ.get('MSYSTEM'), os.environ['PATH']))\nsys.exit(1)\n")
    # The planted install sits outside Program Files: the runner finds it from the `git` the caller's PATH holds.
    saved = {k: os.environ.get(k) for k in ("PATH", "MSYSTEM")}
    # A session's (Git Bash: its folders first, MSYSTEM set) and the main check's (pwsh: only Git's `cmd` launcher).
    callers = {"session": ([binary] + git_dirs + [home_bin, binary] + kept, "MINGW64"),
               "main check": ([os.path.join(root, "cmd")] + kept, None)}
    seen = {}
    try:
        for name, (entries, msystem) in callers.items():
            os.environ["PATH"] = os.pathsep.join(entries)
            os.environ.pop("MSYSTEM", None)
            if msystem:
                os.environ["MSYSTEM"] = msystem
            _, _, detail = harness_tests.run_proof(probe, 30)
            git, msys, path = [line.strip() for line in detail.strip().split("\n", 2)]
            seen[name] = (os.path.normcase(git), msys, [os.path.normcase(p) for p in path.split(os.pathsep)])
    finally:
        for key, value in saved.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
    want = [os.path.normcase(p) for p in kept + [binary]]
    check("a proof's PATH is the same from a session and from the main check: Git's binary folder once, after the "
          "caller's other folders, and none of the folders Git Bash or its launcher add",
          all(path == want for _, _, path in seen.values()), seen)
    check("`git` in a proof is the binary, never the launcher that respawns it",
          all(git == os.path.normcase(os.path.join(binary, "git.exe")) for git, _, _ in seen.values()), seen)
    # The binary sets up the folders its scripts and helpers need only where MSYSTEM is unset.
    check("a proof runs with no MSYSTEM, as from the main check, so git sets up its own folders",
          all(msys == "None" for _, msys, _ in seen.values()), seen)


def case_a_whole_tree_closure_proof_binds_every_claude_file():
    proof = os.path.join(harness_tests.REPO_ROOT, ".claude", "tests", "test_layer_closure.py")
    bound = harness_tests.bindings(harness_tests.REPO_ROOT, [".claude/tests/fixtures/zz_new_fixture.txt"], proofs=[proof])
    check("test_layer_closure.py is bound to a new file under .claude/, since its live case checks every tracked row",
          bound.get(".claude/tests/fixtures/zz_new_fixture.txt") == [proof], bound)


def case_red_rule_refuses_non_callable_judge_and_direct_init():
    for bad in (None, "not callable"):
        try:
            harness_tests.RedRule.judge(bad)
            threw = False
        except (TypeError, ValueError):
            threw = True
        check("RedRule.judge(%r) refuses a non-callable" % (bad,), threw)
    for kwargs in ({}, {"decide": lambda _: False, "never": True}):
        try:
            harness_tests.RedRule(**kwargs)
            threw = False
        except TypeError:
            threw = True
        check("RedRule(%r) refuses direct construction" % (kwargs,), threw)


def main():
    """Every `case_*` function in the pool. Each case builds its own repo and sets the runner's module state."""
    return run_cases(checked_cases(globals()))


if __name__ == "__main__":
    sys.exit(main())
