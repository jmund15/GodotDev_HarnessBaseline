#!/usr/bin/env python3
"""Report the processes and CPU each named proof starts, base against change, from one run per side.

    python3 .claude/tools/proof_cost.py [--base REV] [--json] PROOF [PROOF ...]

Each proof runs once per side through the harness proof runner (`_proof_runner.attempt.run`), so admission,
environment isolation and timeouts match a harness proof run, and a proof takes a machine lane per attempt. The
base side is a private sparse checkout of `--base` (default: the merge-base of HEAD and the remote default
branch, or local main if there is no remote default). Each side runs the named proofs present in its checkout
and the report sums per side, so a proof folded into another keeps its base cost in the total. If that default
base equals HEAD and the named proofs are clean, pass `--base` to choose a comparison explicitly.

One probe runs before measuring: a Git Bash command starts one native grandchild at once and one after the
probe's first read of the job's class-1 process total, so the second read must rise when descendants inherit the
job. When it does not, a grandchild stayed outside the job object and every process count the report prints is a
labelled lower bound. Where the platform cannot count (POSIX has no job object), the report says unavailable,
never zero.

The report states facts only: whether the cost is worth what the cases catch is the reader's call
(`skills/instruction_quality/SKILL.md` §3). A failing run is reported failing and carries no count or delta.
See `reference/mechanism_litmus.md` L3. The tool retires once the runner records each proof's process count in its
pass record, so a change reads the recorded counts with no separate run.
"""
import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

_SCRIPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
_CLAUDE_DIR = os.path.dirname(_SCRIPTS_DIR)
_HOOKS_DIR = os.path.join(_CLAUDE_DIR, "hooks")
REPO_ROOT = os.path.dirname(_CLAUDE_DIR)
sys.path.insert(0, _SCRIPTS_DIR)
sys.path.insert(0, _HOOKS_DIR)
import harness_tests  # noqa: E402
import _bounded_run  # noqa: E402
import _git_run  # noqa: E402
import _msys  # noqa: E402
from _proof_runner import attempt as _attempt  # noqa: E402

PROBE_WAIT_S = 30


@contextlib.contextmanager
def _revision_checkout(repo_root, rev):
    """A private sparse checkout of `.claude` at `rev`, removed on exit."""
    env = {name: None for name in harness_tests.GIT_REPO_ENV}
    tmp = tempfile.mkdtemp(prefix="harness_head_")

    def git(cwd, *args):
        result = _git_run.run(["-C", cwd, *args], env=env, timeout=None)
        if result.returncode != 0:
            raise RuntimeError("git %s failed: %s" % (args[0], result.stderr.decode("utf-8", "replace").strip()))

    try:
        git(repo_root, "worktree", "add", "--detach", "--no-checkout", tmp, rev)
        git(tmp, "sparse-checkout", "set", "--cone", ".claude")
        git(tmp, "checkout", "-q", "-f", "--detach", rev)
        yield tmp
    finally:
        _git_run.run(["-C", repo_root, "worktree", "remove", "--force", tmp], env=env, timeout=None)
        _attempt._remove_temp_root(tmp)


def _soft(repo_root, *args):
    return (_git_run.soft_text(["-C", repo_root, *args], timeout=None) or "").strip()


def _unavailable_reason():
    """Why a process or CPU count could not be read on this host."""
    if os.name != "nt":
        return "this platform has no job object; a POSIX process group keeps no process count"
    return "the job object's accounting could not be read"


def _side(answer=None, failure=None, absent=False):
    if absent:
        return {"absent": True, "failed": False, "detail": None, "processes": None, "cpu_s": None, "reason": None}
    if failure is not None:
        return {"absent": False, "failed": True, "detail": failure, "processes": None, "cpu_s": None, "reason": None}
    processes = getattr(answer, "processes", None)
    cpu_s = getattr(answer, "cpu_s", None)
    reason = None if processes is not None and cpu_s is not None else _unavailable_reason()
    return {"absent": False, "failed": False, "detail": None, "processes": processes, "cpu_s": cpu_s,
            "reason": reason}


def _delta(base, change, key):
    if base["absent"] or base["failed"] or change["failed"]:
        return None
    if base[key] is None or change[key] is None:
        return None
    return change[key] - base[key]


def summarize(proof, base_answer=None, change_answer=None, base_failure=None, change_failure=None):
    """One proof's report: each side's processes and CPU, and the delta where both sides are present and
    passing. `base_answer is None` means the proof is absent at the base revision; a side with `*_failure` set
    is reported failing and carries no count and no delta."""
    base = _side(base_answer, base_failure, absent=(base_answer is None and base_failure is None))
    change = _side(change_answer, change_failure,
                   absent=(change_answer is None and change_failure is None))
    return {"proof": proof, "base": base, "change": change,
            "delta": {key: _delta(base, change, key) for key in ("processes", "cpu_s")}}


def totals(rows):
    """Each side's summed processes and CPU over the proofs present in that side's checkout and passing; a side
    with no counted proof, or one unavailable count, sums to None."""
    out = {}
    for side in ("base", "change"):
        present = [row[side] for row in rows if not row[side]["absent"] and not row[side]["failed"]]
        out[side] = {}
        for key in ("processes", "cpu_s"):
            values = [entry[key] for entry in present]
            out[side][key] = None if not values or any(value is None for value in values) else sum(values)
    out["delta"] = {key: None if out["base"][key] is None or out["change"][key] is None
                    else out["change"][key] - out["base"][key] for key in ("processes", "cpu_s")}
    return out


def _job_total(tree):
    """The job's cumulative process total while the tree's job is open."""
    return tree.processes()


def _wait_for_marker(path, proc, timeout=PROBE_WAIT_S):
    end = time.monotonic() + timeout
    while not os.path.exists(path):
        if proc.poll() is not None or time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def run_probe():
    """Run the early/late grandchild probe once and return the two class-1 process totals read before `end()`:
    `{"before": int|None, "after": int|None}`. The probe's bash starts one native grandchild at once; the second
    starts only after the probe has written the trigger after its first `_job_total` read, so a job that counts
    descendants shows a rise in the second total. None means the platform cannot count."""
    if os.name != "nt":
        return {"before": None, "after": None}
    bash = _msys.bash()
    if not bash:
        return {"before": None, "after": None}
    root = tempfile.mkdtemp(prefix="proof_cost_probe_")
    try:
        early = os.path.join(root, "early").replace(os.sep, "/")
        trigger = os.path.join(root, "trigger").replace(os.sep, "/")
        late = os.path.join(root, "late").replace(os.sep, "/")
        python = sys.executable.replace(os.sep, "/")
        early_code = "open(r'%s','w').close(); import time; time.sleep(60)" % early
        late_code = "open(r'%s','w').close(); import time; time.sleep(60)" % late
        tick = os.path.join(root, "tick").replace(os.sep, "/")
        # The wait times out on an idle fifo, so polling starts no process that would count toward the rise. Only
        # this one bash reads the fifo (its children are native Windows programs), unlike the shell proofs, where
        # every child shared one and hung at exit; tests/lib/tick.sh is theirs.
        script = ('mkfifo "%s" || exit 1\n'
                  'exec 9<>"%s"\n'
                  '"%s" -c "%s" &\n'
                  'while [ ! -f "%s" ]; do read -t 0.05 -u 9 2>/dev/null || :; done\n'
                  '"%s" -c "%s" &\n'
                  'wait\n' % (tick, tick, python, early_code, trigger, python, late_code))
        proc = subprocess.Popen([bash, "-c", script], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tree = _bounded_run.ProcessTree(proc)
        try:
            if not _wait_for_marker(early, proc):
                return {"before": None, "after": None}
            before = _job_total(tree)
            with open(trigger, "w", encoding="utf-8"):
                pass
            if before is None:
                return {"before": None, "after": None}
            if not _wait_for_marker(late, proc):
                return {"before": before, "after": None}
            after = _job_total(tree)
            return {"before": before, "after": after}
        finally:
            tree.end()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def probe_report(reading):
    """The report-level probe verdict and line from the probe's two reads: counts are a lower bound when the
    job total did not rise after the late grandchild started, exact when it did, unavailable when unreadable."""
    before, after = reading.get("before"), reading.get("after")
    if before is None or after is None:
        line = "probe: process counts unavailable (%s)" % _unavailable_reason()
        return {"lower_bound": None, "before": before, "after": after, "line": line}
    if after <= before:
        line = ("probe: a grandchild stayed outside the job object (job total %d -> %d); "
                "every process count below is a lower bound" % (before, after))
        return {"lower_bound": True, "before": before, "after": after, "line": line}
    line = ("probe: no grandchild stayed outside the job object (job total %d -> %d); "
            "every process count below is exact" % (before, after))
    return {"lower_bound": False, "before": before, "after": after, "line": line}


def _failure_detail(answer):
    lines = [line.strip() for line in (answer.detail or "").splitlines() if line.strip()]
    return "%s: %s" % (answer.status, lines[-1] if lines else "no output")


def _proof_paths(repo_root, proofs):
    """Repo-relative POSIX paths for `proofs`, rejecting a path outside the repository. Whether a proof exists
    on each side is checked once both checkouts are open, so a proof folded away at change keeps its base row."""
    rels = []
    for proof in proofs:
        rel = os.path.relpath(os.path.abspath(proof), repo_root)
        if rel == ".." or rel.startswith(".." + os.sep):
            raise ValueError("proof outside the repository: %s" % proof)
        rels.append(rel.replace(os.sep, "/"))
    return rels


def measure(repo_root, proofs, base_rev, ctx=None, probe=None):
    """The report for `proofs`: the probe's verdict, one row per proof, and each side's totals. `proofs` are
    repo-relative or absolute paths. Each side runs each proof present in its checkout once through
    `_proof_runner.attempt.run`, which takes and releases a machine lane per attempt, asking the runner's own
    launch for each attempt's process and CPU counts (`usage={}`). `ctx` overrides the runner context (a proof's
    test drives it); `probe` overrides the probe verdict."""
    rels = _proof_paths(repo_root, proofs)
    originals = dict(zip(rels, proofs))
    base_commit = harness_tests._git(repo_root, ["rev-parse", "--verify", "--end-of-options",
                                                base_rev + "^{commit}"]).strip()
    ctx = ctx or harness_tests._run_context(root=repo_root)
    with _revision_checkout(repo_root, base_commit) as base_root:
        present = {}
        for rel in rels:
            at_base = os.path.isfile(os.path.join(base_root, rel))
            at_change = os.path.isfile(os.path.join(repo_root, rel))
            if not at_base and not at_change:
                raise FileNotFoundError("proof not found: %s" % originals[rel])
            present[rel] = {"base": at_base, "change": at_change}
        probe = probe if probe is not None else probe_report(run_probe())
        rows = []
        for rel in rels:
            sides, failures = {"base": None, "change": None}, {"base": None, "change": None}
            for side in ("base", "change"):
                if not present[rel][side]:
                    continue
                root = base_root if side == "base" else repo_root
                proof = os.path.join(root, rel)
                answer = _attempt.run(ctx, _attempt.AttemptJob(
                    proof=proof, purpose="diagnostic", root=root, usage={}))
                if answer.status == "pass":
                    sides[side] = answer
                else:
                    failures[side] = _failure_detail(answer)
            rows.append(summarize(rel, sides["base"], sides["change"],
                                  failures["base"], failures["change"]))
    return {"probe": probe, "rows": rows, "totals": totals(rows)}


def _count(value, pattern):
    return "unavailable" if value is None else pattern % value


def _side_line(side):
    if side["absent"]:
        return "absent at this revision"
    if side["failed"]:
        return "FAILED (%s)" % side["detail"]
    processes = ("unavailable (%s)" % side["reason"]) if side["processes"] is None else "%d" % side["processes"]
    return "processes %s  cpu %s" % (processes, _count(side["cpu_s"], "%.3fs"))


def render(report):
    """A report's lines: the probe's line, one block per proof, and the per-side totals."""
    lines = [report["probe"]["line"]]
    for row in report["rows"]:
        lines.append("")
        lines.append(row["proof"])
        for name in ("base", "change"):
            lines.append("  %-6s %s" % (name, _side_line(row[name])))
        delta = row["delta"]
        lines.append("  delta  processes %s  cpu %s"
                     % (_count(delta["processes"], "%+d"), _count(delta["cpu_s"], "%+.3fs")))
    lines.append("")
    lines.append("total")
    for name in ("base", "change"):
        side = report["totals"][name]
        lines.append("  %-6s processes %s  cpu %s"
                     % (name, _count(side["processes"], "%d"), _count(side["cpu_s"], "%.3fs")))
    delta = report["totals"]["delta"]
    lines.append("  delta  processes %s  cpu %s"
                 % (_count(delta["processes"], "%+d"), _count(delta["cpu_s"], "%+.3fs")))
    return lines


def _default_base(repo_root):
    ref = next((ref for ref in ("origin/HEAD", "origin/main", "origin/master")
                if _soft(repo_root, "rev-parse", "--verify", "-q", ref + "^{commit}")), "main")
    return _soft(repo_root, "merge-base", "HEAD", ref)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Report the processes and CPU a change adds to proof files.")
    parser.add_argument("proofs", nargs="+", help="proof files to measure, repo-relative or absolute")
    parser.add_argument("--base", default=None, help="base revision (default: merge-base with the default branch)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    base = args.base or _default_base(REPO_ROOT)
    if not base:
        print("proof_cost: no merge-base with the default branch; pass --base REV", file=sys.stderr)
        return 2
    try:
        if args.base is None and base == _soft(REPO_ROOT, "rev-parse", "--verify", "--quiet", "HEAD"):
            paths = _proof_paths(REPO_ROOT, args.proofs)
            dirty = harness_tests._git(REPO_ROOT, ["--literal-pathspecs", "status", "--porcelain",
                                                   "--untracked-files=all", "--ignored=matching", "--", *paths])
            if not dirty:
                raise ValueError("base equals HEAD and the named proofs are clean; pass --base REV")
        report = measure(REPO_ROOT, args.proofs, base)
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        print("proof_cost: %s" % exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("\n".join(render(report)))
    return 1 if any(row["base"]["failed"] or row["change"]["failed"] for row in report["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
