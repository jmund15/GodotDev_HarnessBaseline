"""Proof for tools/proof_cost.py: it reports processes and CPU per proof from one run per side.

- The probe reports counts exact only when the job total rises after the late grandchild starts; both outcomes
  and the unavailable path are planted by faking the job read.
- `summarize` reports each side's processes and CPU, the delta, an absent base and a failing side.
- An unavailable count renders `unavailable`, never zero.
- `measure` runs each named proof once per side through the runner's own launch, handing the attempt job a usage
  dict the runner fills, and sums each side over the proofs present in its checkout (a planted fold: two proofs at
  base, one at change) and rejects bad inputs.
- A planted proof of each launch kind proves its children's processes are counted.
- The CLI resolves a remote default, refuses a clean comparison against an implicit HEAD, reports JSON and
  exits 1 on a failed side.

    python3 .claude/tests/test_proof_cost.py
"""
from contextlib import redirect_stderr, redirect_stdout
import dataclasses
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CLAUDE, "scripts"))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
import harness_tests  # noqa: E402
import proof_cost  # noqa: E402
from _hook_call import copy_repo  # noqa: E402

FAILURES = []


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s: %s" % (label, detail))


def close(a, b):
    return abs(a - b) < 1e-9


def _answer(processes, cpu_s):
    return proof_cost._attempt.AttemptResult("pass", 0.1, "", processes=processes, cpu_s=cpu_s)


def _report(rows, probe=None):
    return {"probe": probe or proof_cost.probe_report({"before": 6, "after": 8}),
            "rows": rows, "totals": proof_cost.totals(rows)}


# ---------------------------------------------------------------- probe and pure logic

def case_probe_outcomes_follow_the_job_read():
    exact = proof_cost.probe_report({"before": 6, "after": 8})
    check("a job total that rises when the late grandchild starts reports counts as exact",
          exact["lower_bound"] is False and "lower bound" not in exact["line"].lower(), exact)
    escaped = proof_cost.probe_report({"before": 6, "after": 6})
    check("a job total that does not rise reports every count as a lower bound",
          escaped["lower_bound"] is True and "lower bound" in escaped["line"].lower(), escaped)
    missing = proof_cost.probe_report({"before": None, "after": None})
    check("an unreadable probe total reports unavailable, never zero",
          missing["lower_bound"] is None and "unavailable" in missing["line"].lower()
          and " 0 " not in missing["line"], missing)
    if os.name == "nt":
        for label, values, want in (("none outside", [6, 8], False), ("a grandchild outside", [6, 6], True),
                                    ("unavailable", [None], None)):
            calls = []

            def read(tree, values=values, calls=calls):
                value = values[min(len(calls), len(values) - 1)]
                calls.append(value)
                return value

            with patch.object(proof_cost, "_job_total", read):
                got = proof_cost.probe_report(proof_cost.run_probe())
            check("the probe's %s outcome follows the faked job read" % label,
                  got["lower_bound"] is want and len(calls) >= 1, got)
    else:
        reading = proof_cost.run_probe()
        check("the probe reports unavailable where the platform has no job object",
              reading == {"before": None, "after": None}, reading)


def case_probe_wait_starts_no_process():
    if os.name != "nt":
        check("where the platform has no job object the probe reports unavailable",
              proof_cost.run_probe() == {"before": None, "after": None})
        return
    real = proof_cost._job_total
    reads = []

    def delayed(tree):
        value = real(tree)
        reads.append(value)
        if len(reads) == 1:
            time.sleep(0.35)
            reads.append(real(tree))
        return value

    with patch.object(proof_cost, "_job_total", delayed):
        got = proof_cost.run_probe()
    check("the probe's wait starts no process: the job total holds steady while the trigger waits",
          len(reads) >= 2 and 0 <= reads[1] - reads[0] <= 1, reads)
    check("the rise after the trigger is the late grandchild alone",
          got["before"] is not None and got["after"] is not None
          and 0 < got["after"] - got["before"] <= 3, got)


def case_summarize_reports_processes_cpu_and_delta():
    got = proof_cost.summarize("p.py", _answer(120, 3.5), _answer(40, 1.25))
    check("base carries the counted processes and CPU",
          got["base"]["processes"] == 120 and close(got["base"]["cpu_s"], 3.5), got["base"])
    check("change carries the counted processes and CPU",
          got["change"]["processes"] == 40 and close(got["change"]["cpu_s"], 1.25), got["change"])
    check("delta is change minus base",
          got["delta"]["processes"] == -80 and close(got["delta"]["cpu_s"], -2.25), got["delta"])


def case_absent_and_failing_sides_carry_no_counts_or_delta():
    new = proof_cost.summarize("new.py", None, _answer(12, 0.5))
    check("a proof absent at base reports no base side and no delta",
          new["base"]["absent"] is True and new["delta"]["processes"] is None
          and new["delta"]["cpu_s"] is None, new)
    red = proof_cost.summarize("p.py", _answer(10, 1.0), None, change_failure="fail: planted red")
    check("a failing side is reported failing with no counts and no delta",
          red["change"]["failed"] is True and "planted red" in red["change"]["detail"]
          and red["change"]["processes"] is None and red["delta"]["processes"] is None, red["change"])
    base_red = proof_cost.summarize("p.py", None, _answer(10, 1.0), base_failure="cannot-run: planted")
    check("a failing base side is reported failing", base_red["base"]["failed"] is True, base_red["base"])


def case_an_unavailable_count_is_never_zero():
    platform = proof_cost.summarize("p.py", _answer(None, None), _answer(None, None))
    check("an unavailable side carries None, not zero",
          platform["base"]["processes"] is None and platform["base"]["cpu_s"] is None
          and platform["change"]["processes"] is None, platform)
    report = _report([platform])
    text = "\n".join(proof_cost.render(report))
    check("an unavailable count renders as unavailable",
          text.count("unavailable") >= 4 and "processes 0" not in text and "cpu 0.000s" not in text, text)
    check("a side with no counted proof sums to None, never zero",
          report["totals"]["base"]["processes"] is None and report["totals"]["change"]["cpu_s"] is None,
          report["totals"])


# ------------------------------------------------------------ real fixtures

def git(repo, *args):
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (args[0], result.stderr))
    return result.stdout.strip()


def make_repo():
    """A committed base holding a passing and a passing-then-red proof, and a working tree that changes both."""
    repo = tempfile.mkdtemp(prefix="proof_cost_fixture_")
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    tests = os.path.join(repo, ".claude", "tests")
    os.makedirs(tests)
    pass_proof = os.path.join(tests, "test_tiny_pass.py")
    red_proof = os.path.join(tests, "test_tiny_red.py")
    with open(pass_proof, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import sys\nsys.exit(0)\n")
    with open(red_proof, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import sys\nsys.exit(0)\n")
    git(repo, "add", "-f", "--all")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    with open(pass_proof, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n# changed\n")
    with open(red_proof, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("import sys\nsys.exit(1)\n")
    return repo, base, pass_proof, red_proof


def copy_fixture(template):
    source, base, passing, failing = template
    repo = tempfile.mkdtemp(prefix='proof_cost_case_')
    copy_repo(source, repo)
    return repo, base, os.path.join(repo, os.path.relpath(passing, source)), os.path.join(repo, os.path.relpath(failing, source))


def make_fold_repo():
    """A base holding two passing proofs, and a change folding one into the other: two at base, one at change."""
    repo = tempfile.mkdtemp(prefix="proof_cost_fold_")
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    tests = os.path.join(repo, ".claude", "tests")
    os.makedirs(tests)
    for name in ("test_keep.py", "test_fold.py"):
        with open(os.path.join(tests, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("import sys\nsys.exit(0)\n")
    git(repo, "add", "-f", "--all")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    with open(os.path.join(tests, "test_keep.py"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n# folded\n")
    os.remove(os.path.join(tests, "test_fold.py"))
    return repo, base


def planted_context(repo, counts):
    """A runner context whose launch answers each attempt with planted counts: `counts[(side, name)]`."""
    real = harness_tests._run_context(root=repo)
    repo_norm = os.path.normcase(os.path.abspath(repo))
    seen = []

    def launch(job):
        side = "change" if os.path.normcase(os.path.abspath(job.root)) == repo_norm else "base"
        name = os.path.basename(job.proof)
        seen.append((side, name))
        processes, cpu_s = counts[(side, name)]
        return proof_cost._attempt.AttemptResult("pass", 0.1, "", processes=processes, cpu_s=cpu_s)

    return dataclasses.replace(real, launch=launch, take=lambda *a, **k: [], release=lambda handles: None), seen


def case_fold_sums_each_side_over_its_proofs():
    repo, base = make_fold_repo()
    try:
        counts = {("base", "test_keep.py"): (10, 1.0), ("base", "test_fold.py"): (5, 0.5),
                  ("change", "test_keep.py"): (6, 0.6)}
        ctx, seen = planted_context(repo, counts)
        tests = os.path.join(repo, ".claude", "tests")
        report = proof_cost.measure(repo, [os.path.join(tests, "test_keep.py"),
                                           os.path.join(tests, "test_fold.py")], base, ctx=ctx,
                                    probe=proof_cost.probe_report({"before": 6, "after": 8}))
        rows = {row["proof"].rsplit("/", 1)[-1]: row for row in report["rows"]}
        check("each proof runs once on each side it is present on, never on a side it is absent from",
              seen == [("base", "test_keep.py"), ("change", "test_keep.py"), ("base", "test_fold.py")], seen)
        check("the folded proof reports its base side and is absent at change",
              rows["test_fold.py"]["base"]["processes"] == 5
              and rows["test_fold.py"]["change"]["absent"] is True
              and rows["test_fold.py"]["delta"]["processes"] is None, rows["test_fold.py"])
        check("the base total sums both proofs present at base",
              report["totals"]["base"] == {"processes": 15, "cpu_s": 1.5}, report["totals"])
        check("the change total sums the one proof present at change",
              report["totals"]["change"] == {"processes": 6, "cpu_s": 0.6}, report["totals"])
        check("the total delta is each side's sum subtracted",
              report["totals"]["delta"]["processes"] == -9
              and close(report["totals"]["delta"]["cpu_s"], -0.9), report["totals"])
    finally:
        harness_tests._remove_temp_root(repo)


def case_base_checkout_is_real_and_removed(template):
    repo, base, pass_proof, _ = copy_fixture(template)
    try:
        with harness_tests._revision_checkout(repo, base) as checkout:
            copied = os.path.join(checkout, ".claude", "tests", "test_tiny_pass.py")
            check("the base checkout holds the proof", os.path.isfile(copied), copied)
            with open(copied, encoding="utf-8") as fh:
                text = fh.read()
            check("the base checkout holds the base bytes, not the change", "changed" not in text, text)
            built = os.path.isdir(checkout)
        check("the base checkout is removed after its block", built and not os.path.exists(checkout), checkout)
    finally:
        harness_tests._remove_temp_root(repo)


def case_measure_drives_real_runs_once_per_side(template):
    repo, base, pass_proof, red_proof = copy_fixture(template)
    saved = {name: os.environ.get(name) for name in ("HARNESS_SLOT_DIR", "HARNESS_MACHINE_SLOTS")}
    real_durations = harness_tests.durations_path
    try:
        os.environ["HARNESS_SLOT_DIR"] = os.path.join(repo, "slots")
        os.environ["HARNESS_MACHINE_SLOTS"] = "1"
        durations = os.path.join(repo, "planted_durations.json")
        with open(durations, "w", encoding="utf-8") as fh:
            json.dump({os.path.basename(pass_proof): 100.0}, fh)
        harness_tests.durations_path = lambda: durations
        ctx = harness_tests._run_context(root=repo)
        real_launch = ctx.launch
        repo_norm = os.path.normcase(os.path.abspath(repo))
        order, timeouts, answers = [], {}, []

        def launch(job):
            side = "change" if os.path.normcase(os.path.abspath(job.root)) == repo_norm else "base"
            order.append((side, os.path.basename(job.proof)))
            timeouts.setdefault(os.path.basename(job.proof), set()).add(job.timeout)
            answer = real_launch(job)
            answers.append((side, os.path.basename(job.proof), answer))
            return answer

        ctx = dataclasses.replace(ctx, launch=launch)
        new_proof = os.path.join(os.path.dirname(pass_proof), 'test_new.py')
        with open(new_proof, 'w', encoding='utf-8') as fh:
            fh.write('pass\n')
        git(repo, 'add', '--all')
        git(repo, 'commit', '-qm', 'change')
        report = proof_cost.measure(repo, [pass_proof, red_proof, new_proof], 'HEAD^', ctx=ctx,
                                    probe=proof_cost.probe_report({"before": 6, "after": 8}))
        check("each proof runs once per side it is present on, never alternating arms",
              order == [("base", "test_tiny_pass.py"), ("change", "test_tiny_pass.py"),
                        ("base", "test_tiny_red.py"), ("change", "test_tiny_red.py"),
                        ("change", "test_new.py")], order)
        passing, failing, new = report["rows"]
        check("a new proof has no base side", new["base"]["absent"] is True, new)
        check("a red on the change side is reported failing and its base side passes",
              failing["change"]["failed"] is True and failing["base"]["failed"] is False, failing)
        check("a red proof carries no delta",
              failing["delta"]["processes"] is None and failing["delta"]["cpu_s"] is None, failing)
        check("a passing proof gets both sides, and a delta where the platform counts",
              not passing["base"]["failed"] and not passing["change"]["failed"]
              and (passing["delta"]["processes"] is not None) == (os.name == "nt"), passing)
        check("a proof whose recorded pass took 100 s runs both sides under the runner's 300 s cap, not 120 s",
              timeouts.get(os.path.basename(pass_proof)) == {300.0}, timeouts)
        if os.name == "nt":
            check("every attempt answer carries the processes and CPU it counted",
                  all(isinstance(answer.processes, int) and answer.processes >= 1
                      and isinstance(answer.cpu_s, float) and answer.cpu_s >= 0.0
                      for _side, _name, answer in answers),
                  [(side, name, answer.processes, answer.cpu_s) for side, name, answer in answers])
        else:
            check("where the platform cannot count, every attempt answer reports None, never zero",
                  all(answer.processes is None and answer.cpu_s is None
                      for _side, _name, answer in answers),
                  [(side, name, answer.processes, answer.cpu_s) for side, name, answer in answers])
    finally:
        harness_tests.durations_path = real_durations
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        harness_tests._remove_temp_root(repo)


def case_measure_launches_through_the_runners_default_launch_with_usage(template):
    repo, base, pass_proof, _ = copy_fixture(template)
    saved = {name: os.environ.get(name) for name in ("HARNESS_SLOT_DIR", "HARNESS_MACHINE_SLOTS")}
    try:
        os.environ["HARNESS_SLOT_DIR"] = os.path.join(repo, "slots")
        os.environ["HARNESS_MACHINE_SLOTS"] = "1"
        jobs = []
        real = harness_tests._default_launch

        def recording(job):
            jobs.append(job)
            return real(job)

        with patch.object(harness_tests, "_default_launch", recording):
            report = proof_cost.measure(repo, [pass_proof], base,
                                        probe=proof_cost.probe_report({"before": 6, "after": 8}))
        check("measure launches each attempt through the runner's default launch",
              [os.path.basename(job.proof) for job in jobs]
              == ["test_tiny_pass.py", "test_tiny_pass.py"], jobs)
        check("each launched job carries a usage dict the runner fills with counts",
              bool(jobs) and all(isinstance(job.usage, dict) and "processes" in job.usage and "cpu_s" in job.usage
                                 for job in jobs), [job.usage for job in jobs])
        check("the run passes through the launch", not report["rows"][0]["change"]["failed"], report["rows"])
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        harness_tests._remove_temp_root(repo)


def case_planted_proofs_count_children_of_each_launch_kind():
    root = tempfile.mkdtemp(prefix="proof_cost_kinds_")
    python = sys.executable.replace("\\", "/")
    try:
        planted = {
            ".py": ("import subprocess, sys\nfor _ in range(2):\n"
                    "    subprocess.run([sys.executable, '-c', 'pass'])\n",
                    "import sys\nsys.exit(0)\n"),
            ".sh": ('"%s" -c "pass"\n"%s" -c "pass"\n' % (python, python), "true\n"),
            ".js": ("const {execFileSync} = require('child_process');\n"
                    "for (let i = 0; i < 2; i++) execFileSync(process.execPath, ['-e', '']);\n",
                    "process.exit(0);\n"),
            ".mjs": ("import test from 'node:test';\nimport {execFileSync} from 'node:child_process';\n"
                     "test('x', () => { for (let i = 0; i < 2; i++) execFileSync(process.execPath, ['-e', '']); });\n",
                     "import test from 'node:test';\ntest('x', () => {});\n"),
            ".ps1": ("& '%s' -c 'pass'\n& '%s' -c 'pass'\nexit 0\n" % (sys.executable, sys.executable), "exit 0\n"),
        }
        for suffix, (spawning, plain) in planted.items():
            spawn_path = os.path.join(root, "test_spawn" + suffix)
            plain_path = os.path.join(root, "test_plain" + suffix)
            for path, text in ((spawn_path, spawning), (plain_path, plain)):
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
            usage_spawn, usage_plain = {}, {}
            spawned = proof_cost._attempt.run_proof(spawn_path, timeout=90, typed=True, usage=usage_spawn)
            single = proof_cost._attempt.run_proof(plain_path, timeout=90, typed=True, usage=usage_plain)
            check("planted %s proofs pass" % suffix,
                  spawned.status == "pass" and single.status == "pass",
                  (spawned.status, spawned.detail[-200:], single.status, single.detail[-200:]))
            if os.name == "nt":
                check("the %s launch kind counts its children's processes" % suffix,
                      spawned.processes is not None and single.processes is not None
                      and spawned.processes >= single.processes + 2
                      and usage_spawn == {"processes": spawned.processes, "cpu_s": spawned.cpu_s},
                      (spawned.processes, single.processes, usage_spawn, usage_plain))
            else:
                check("the %s launch kind reports counts unavailable on this platform" % suffix,
                      spawned.processes is None and spawned.cpu_s is None
                      and usage_spawn == {"processes": None, "cpu_s": None}, (spawned, usage_spawn))
    finally:
        harness_tests._remove_temp_root(root)


def invoke_main(repo, *args):
    out, err = io.StringIO(), io.StringIO()
    with patch.object(proof_cost, 'REPO_ROOT', repo), redirect_stdout(out), redirect_stderr(err):
        code = proof_cost.main(args)
    return code, out.getvalue(), err.getvalue()


def case_default_base_uses_remote_default_and_rejects_clean_head(template):
    repo, base, passing, unrelated = copy_fixture(template)
    try:
        git(repo, 'branch', '-M', 'main')
        git(repo, 'add', '--all')
        git(repo, 'commit', '-qm', 'change')
        head = git(repo, 'rev-parse', 'HEAD')
        git(repo, 'update-ref', 'refs/remotes/origin/trunk', base)
        git(repo, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/trunk')
        check('default base follows origin/HEAD rather than local main', proof_cost._default_base(repo) == base)
        git(repo, 'update-ref', 'refs/remotes/origin/trunk', head)
        with open(unrelated, 'a', encoding='utf-8') as fh:
            fh.write('# unrelated working tree change\n')
        with patch.object(proof_cost, 'measure', return_value=_report([])) as measure:
            code, out, err = invoke_main(repo, passing)
            check('clean proof at default base HEAD asks for --base without measuring',
                  code == 2 and not out and '--base' in err and not measure.called, (code, out, err))
            code, _, err = invoke_main(repo, '--base', 'HEAD', passing)
            check('an explicit HEAD base is allowed', code == 0 and measure.called, err)
            measure.reset_mock()
            with open(passing, 'a', encoding='utf-8') as fh:
                fh.write('# working tree change\n')
            code, _, err = invoke_main(repo, passing)
            check('dirty named proof can use default base HEAD', code == 0 and measure.called, err)
            measure.reset_mock()
            git(repo, 'add', '--', passing)
            code, _, err = invoke_main(repo, passing)
            check('a staged change to the named proof can use default base HEAD', code == 0 and measure.called, err)
    finally:
        harness_tests._remove_temp_root(repo)


def case_invalid_inputs_exit_two(template):
    repo, base, passing, _ = copy_fixture(template)
    try:
        missing = os.path.join(repo, 'missing.py')
        outside = os.path.join(os.path.dirname(repo), 'outside.py')
        for proof, error_type, token in ((outside, ValueError, outside), (missing, FileNotFoundError, missing)):
            try:
                proof_cost.measure(repo, [proof], base,
                                   probe=proof_cost.probe_report({"before": 6, "after": 8}))
            except (ValueError, FileNotFoundError) as exc:
                check('measure rejects invalid input: ' + token, type(exc) is error_type and token in str(exc), exc)
            else:
                check('measure rejects invalid input: ' + token, False)
            code, out, err = invoke_main(repo, '--base', base, proof)
            check('main exits 2 for invalid input: ' + token, code == 2 and not out and token in err, err)
        code, out, err = invoke_main(repo, '--base', 'no-such-revision', passing)
        check('main exits 2 for an unknown base revision',
              code == 2 and not out and 'proof_cost:' in err, err)
        git(repo, 'branch', '-M', 'fixture')
        code, out, err = invoke_main(repo, passing)
        check('main exits 2 and names --base when there is no default merge-base',
              code == 2 and not out and '--base' in err, err)
    finally:
        harness_tests._remove_temp_root(repo)


def case_cli_reports_json_and_prints_the_probe_line(template):
    repo, base, passing, failing = copy_fixture(template)
    try:
        rel_pass = os.path.relpath(passing, repo).replace(os.sep, "/")
        rel_fail = os.path.relpath(failing, repo).replace(os.sep, "/")
        row_pass = proof_cost.summarize(rel_pass, _answer(10, 1.0), _answer(4, 0.4))
        row_fail = proof_cost.summarize(rel_fail, _answer(8, 0.8), None, change_failure="fail: planted")
        report = _report([row_pass, row_fail])
        with patch.object(proof_cost, 'measure', return_value=report):
            code, out, err = invoke_main(repo, '--base', base, '--json', passing, failing)
            check('main emits the complete JSON report and exits 1 on the failed side',
                  code == 1 and not err and json.loads(out) == report
                  and set(report) == {'probe', 'rows', 'totals'}, (code, err, out))
            code, out, err = invoke_main(repo, '--base', base, passing, failing)
            lines = out.splitlines()
            check('the text report opens with the probe line, names each proof and marks the failure',
                  code == 1 and lines[0] == report['probe']['line']
                  and any(rel_pass in line for line in lines) and any(rel_fail in line for line in lines)
                  and 'FAILED' in out, lines)
    finally:
        harness_tests._remove_temp_root(repo)


def run_case(case, *args):
    try:
        case(*args)
    except Exception as exc:  # noqa: BLE001 - a crashing case is a failed case
        check(case.__name__, False, "%s: %s" % (type(exc).__name__, exc))


def main():
    for case in (case_probe_outcomes_follow_the_job_read, case_probe_wait_starts_no_process,
                 case_summarize_reports_processes_cpu_and_delta,
                 case_absent_and_failing_sides_carry_no_counts_or_delta, case_an_unavailable_count_is_never_zero,
                 case_planted_proofs_count_children_of_each_launch_kind, case_fold_sums_each_side_over_its_proofs):
        run_case(case)
    template = make_repo()
    try:
        for case in (case_base_checkout_is_real_and_removed, case_default_base_uses_remote_default_and_rejects_clean_head,
                     case_invalid_inputs_exit_two, case_cli_reports_json_and_prints_the_probe_line,
                     case_measure_launches_through_the_runners_default_launch_with_usage,
                     case_measure_drives_real_runs_once_per_side):
            run_case(case, template)
    finally:
        harness_tests._remove_temp_root(template[0])
    if FAILURES:
        print("\n%d failure(s)" % len(FAILURES))
        for failure in FAILURES:
            print("  FAIL " + failure)
        return 1
    print("\nall ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
