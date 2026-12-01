#!/usr/bin/env python3
"""RED-first proof: `tools/sidecar_fanout.py` refuses, in the caller's own call, a non-gate job whose declared `runs`
hold a wide test run, so a jobs file the same Bash call writes (which the PreToolUse hook cannot read) still meets the
deny. The brief's prose is never read for what it orders: a brief that names a wide runner in evidence passes.

Fakes only: `detach_driver`, `run_jobs`, the duplicate-launch scan, the capacity read and the doctrine check are
replaced, so no process is spawned and nothing is billed. The fit pin is read from the live registry.

Run: python3 .claude/tests/test_sidecar_fanout_wide_run_refusal.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
import _dispatch_checks as dc  # noqa: E402
import model_registry  # noqa: E402

spec = importlib.util.spec_from_file_location("sf_wide_run", os.path.join(CLAUDE, "tools", "sidecar_fanout.py"))
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

TMP = tempfile.mkdtemp(prefix="sfanout_wide_")
DATA = model_registry.load()
TIER = dc.kind_tiers()["reviewer"]
CALLS = {"detach": 0, "run": 0}
HEAD = "A job declares a wide run, refused at launch"


class Launched(Exception):
    pass


def _fake_detach(argv, jobs, out_dir, claim=None, log_path=None):
    CALLS["detach"] += 1
    return 0


def _fake_run(*args, **kwargs):
    CALLS["run"] += 1
    raise Launched()


sf.detach_driver = _fake_detach
sf.run_jobs = _fake_run
sf.duplicate_launches = lambda planned: ""
sf.admission_refusal = lambda jobs, data, read=None, now=None: None
sf.doctrine_refusal = lambda argv: None

FIT = sorted(row["alias"] for row in DATA["models"]
             if row.get("transport") == "anthropic" and row.get("alias")
             and model_registry.model_available(row["id"], DATA)
             and dc.tier_fit(row["alias"], TIER, "anthropic", DATA) is None)
assert FIT, "no anthropic pin fits the reviewer kind's tier"


def brief(name, text):
    path = os.path.join(TMP, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


WIDE = brief("wide.md", "Review the change, then run:\n\n```bash\npytest\n```\n")
PLAIN = brief("plain.md", "Read README and say what it is.\n")
# The onr-idle brief's evidence bullet (12-01): a run the dispatcher already made, which the prose reader took as an order.
IDLE = brief("idle.md", "## Evidence (observed 12-01 on this machine)\n"
             "- `node --test .claude/tests/test_semantic_search_idle_proxy.mjs` from the repo root: 50 tests, 50 pass.\n"
             "- `python3 .claude/scripts/harness_tests.py --proofs-for .claude/tests/test_semantic_search_idle_proxy.mjs`"
             ": FAIL, TIMEOUT after 601s. Fast failures listed: S4.8, S3.1-S3.3.\n")


def job(label, prompt, kind="reviewer", runs=None):
    out = {"label": label, "alias": FIT[0], "effort": "high", "kind": kind, "promptFile": prompt, "plan": "anthropic"}
    if runs is not None:
        out["runs"] = runs
    return out


def run(jobs, *flags):
    work = tempfile.mkdtemp(dir=TMP)
    path = os.path.join(work, "jobs.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(jobs, fh)
    CALLS.update(detach=0, run=0)
    out, err = io.StringIO(), io.StringIO()
    previous = os.getcwd()
    os.chdir(work)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = sf.main([path, "--out-dir", os.path.join(work, "out"), *flags])
            except Launched:
                code = "launched"
    finally:
        os.chdir(previous)
    return code, out.getvalue() + err.getvalue(), CALLS["detach"], CALLS["run"]


CASES = []


def case(name, fn):
    CASES.append((name, fn))


def wide_refused():
    code, text, detached, ran = run([job("wide-a", PLAIN, runs=["python3 .claude/scripts/harness_tests.py --close"]),
                                     job("plain-b", PLAIN, runs=["git log -5"])], "--detach")
    return (code == 2 and detached == 0 and ran == 0 and HEAD in text and "wide-a" in text and "`plain-b`" not in text
            and "harness_tests.py" in text)


def bare_pytest_refused():
    code, text, detached, ran = run([job("bare-pytest", PLAIN, runs=["pytest"])], "--detach")
    return code == 2 and detached == 0 and HEAD in text and "bare-pytest" in text


def plain_admitted():
    code, text, detached, ran = run([job("plain-only", PLAIN, runs=["python3", "git"])], "--detach")
    return code == 0 and detached == 1 and HEAD not in text


def evidence_line_admitted():
    code, text, detached, ran = run([job("onr-idle", IDLE, runs=["python3", "git", "node"])], "--detach")
    return code == 0 and detached == 1 and HEAD not in text


def prose_order_undeclared_admitted():
    code, text, detached, ran = run([job("prose-only", WIDE)], "--detach")
    return code == 0 and detached == 1 and HEAD not in text


def gate_kind_admitted():
    code, text, detached, ran = run([job("gate-a", PLAIN, kind="gate", runs=["pytest"])], "--dry-run")
    return HEAD not in text


case("a non-gate job whose `runs` declare a wide run is refused before detach, named alone", wide_refused)
case("a bare program name is classified as written: `pytest` alone is the wide runner", bare_pytest_refused)
case("a job set whose `runs` declare no wide runner is admitted; bare `python3`/`git` name no runner (must-allow)",
     plain_admitted)
case("a brief whose evidence bullet names a wide runner, with `runs` naming none, is admitted (onr-idle, must-allow)",
     evidence_line_admitted)
case("a job declaring no `runs` is not judged on its brief's prose: the Bash-time guard owns its calls (must-allow)",
     prose_order_undeclared_admitted)
case("a gate job may declare a wide run (must-allow)", gate_kind_admitted)

failed = 0
for name, fn in CASES:
    try:
        ok = fn()
    except Exception as exc:  # a crash is a failed case, reported with its cause
        ok, name = False, "%s (raised %r)" % (name, exc)
    print(("PASS " if ok else "FAIL ") + name)
    failed += not ok
print("%d/%d passed" % (len(CASES) - failed, len(CASES)))
sys.exit(1 if failed else 0)
