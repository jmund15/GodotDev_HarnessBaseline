#!/usr/bin/env python3
"""RED-first proof: a row whose endpoint is unavailable right now (live probe 000, 429 or 5xx) exits a distinct
code, nothing ran, and a fan-out job moves to its next listed row on it; a malformed call does not move.

The failure this proves: nine jobs launched; s4 listed a second row with room. The live probe answered
`HTTP 429 ... [overloaded] the server is overloaded; retry shortly` (launch exit 3, the credential code), the
hook refused it generically, and the fan-out moved only exits in PLAN_REFUSAL_EXITS, so s4 died.

Fakes only: a fake runner plants `.pid`/`.err`/`.exit`/`.stream` as a detached wrapper would; the hook case runs a
fake `--check` that prints the real probe line. No process is a real launcher and nothing is billed.

Run: python3 .claude/tests/test_sidecar_endpoint_failover.py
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
TOOLS = os.path.join(HERE, "..", "tools")
HOOKS = os.path.join(HERE, "..", "hooks")
sys.path.insert(0, HOOKS)
spec = importlib.util.spec_from_file_location("sf_endpoint_failover", os.path.join(TOOLS, "sidecar_fanout.py"))
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

ENDPOINT_DOWN_EXIT = 16
# The real `--check` line for a 429 overload, as cut from .claude/scratch/ledger4/g2-kinds.err (x2b-s4.err is empty).
PROBE_LINE = ('UNAVAILABLE (live probe on synth-model-a answered HTTP 429: {"type":"error","error":'
              '{"type":"rate_limit_error","message":"Upstream request failed: [overloaded] the server is '
              'overloaded; retry shortly"}} -- the call path refuses it)')
# A malformed call: the launcher's bad-usage refusal (exit 2), as its `.err` names it.
USAGE_LINE = "[sidecar] bad usage: -e takes low, medium or high; got 'extreme'"

TMP = tempfile.mkdtemp(prefix="sfanout_failover_")
FAKE = os.path.join(TMP, "fake_launcher.py")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(
        "import json, os, sys\n"
        "a = sys.argv\n"
        "rec = a[a.index('-R') + 1]\n"
        "mode = json.loads(os.environ['FAKE_MODES'])[a[1]]\n"
        "open(rec + '.pid', 'w').write('2026-11-05T20:00:00Z pid=4242\\n')\n"
        "open(os.path.join(os.path.dirname(rec), 'calls.log'), 'a').write(a[1] + ' ' + mode + '\\n')\n"
        "if mode == 'unavailable':\n"
        "    open(rec + '.err', 'w').write(%r + '\\n')\n"
        "    open(rec + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": %d, \"ran\": false}\\n')\n"
        "elif mode == 'usage':\n"
        "    open(rec + '.err', 'w').write(%r + '\\n')\n"
        "    open(rec + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": 2, \"ran\": false}\\n')\n"
        "elif mode.startswith('exit'):\n"
        "    open(rec + '.err', 'w').write('UNAVAILABLE (synthetic launcher refusal)\\n')\n"
        "    open(rec + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": ' + mode[4:] + ', \"ran\": false}\\n')\n"
        "else:\n"
        "    open(a[a.index('-P') + 1], 'w').write('{}\\n')\n"
        "    open(rec + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": 0}\\n')\n" % (PROBE_LINE, ENDPOINT_DOWN_EXIT, USAGE_LINE)
    )


# The fake runner reads its plan from argv and that plan's behaviour from FAKE_MODES.
MODES = {"anthropic-secondary": "unavailable", "deepseek": "usage", "anthropic": "admit"}


def job_argv(out_dir, label, plan):
    return [sys.executable, FAKE, plan, "-m", "synth-model", "-e", "high", "-l", label,
            "-R", sf._posix(os.path.join(out_dir, label + ".record.json")),
            "-P", sf._posix(os.path.join(out_dir, label + ".stream")), "-X"]


def fresh():
    d = tempfile.mkdtemp(dir=TMP)
    out = os.path.join(d, "out")
    os.makedirs(out)
    return out


def drive(label, plan, fallbacks, modes=MODES):
    """sf.run_jobs over one detached job; (result, driver stderr, calls.log text, the job's .err text)."""
    out = fresh()
    planned = [(label, job_argv(out, label, plan), os.path.join(out, label + ".out.json"))]
    err = io.StringIO()
    os.environ["FAKE_MODES"] = json.dumps(modes)
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, 1, out, fallbacks={label: fallbacks} if fallbacks else None)
    calls = os.path.join(out, "calls.log")
    job_err = os.path.join(out, label + ".err")
    return (results[label], err.getvalue(),
            open(calls, encoding="utf-8").read() if os.path.exists(calls) else "",
            open(job_err, encoding="utf-8").read() if os.path.exists(job_err) else "")


CASES = []


def case(name, fn):
    CASES.append((name, fn))


def unavailable_row_moves_to_next_row():
    res, err, calls, _ = drive("job", "anthropic-secondary", [("anthropic",)])
    return (res["exit"] == 0 and "paying with plan anthropic instead" in err and calls.count("admit") == 1
            and calls.count("unavailable") == 1)


def malformed_call_does_not_move():
    res, err, calls, _ = drive("job", "deepseek", [("anthropic",)])
    return res["exit"] == 2 and "paying with" not in err and calls.count("admit") == 0


def unavailable_with_no_other_row_ends_refused_with_probe_text():
    res, _err, calls, job_err = drive("job", "anthropic-secondary", [])
    return (res["exit"] == ENDPOINT_DOWN_EXIT and res["preSpawnRefusal"] is True and calls.count("unavailable") == 1
            and "overloaded" in job_err)


case("(a) a row unavailable on its live probe (exit 16) moves the job to its next listed row and runs it",
     unavailable_row_moves_to_next_row)
case("(b) a malformed call (exit 2) with a spare row is not moved",
     malformed_call_does_not_move)
case("(c) a job with one row unavailable ends refused, exit 16, with the probe text in its .err",
     unavailable_with_no_other_row_ends_refused_with_probe_text)


def pre_spawn_refusal_moves(code):
    """A launcher refusal that starts no child bills nothing, so the job moves to its next listed row."""
    def check():
        res, err, calls, _ = drive("job", "deepseek", [("anthropic",)], dict(MODES, deepseek="exit%d" % code))
        return (res["exit"] == 0 and "paying with plan anthropic instead" in err and calls.count("admit") == 1
                and calls.count("exit%d" % code) == 1)
    return check


for _code, _what in ((3, "credential missing"), (4, "child CLI or model route missing"),
                     (7, "model unavailable in the registry")):
    case("(e%d) a pre-spawn refusal, exit %d (%s), moves the job to its next listed row" % (_code, _code, _what),
         pre_spawn_refusal_moves(_code))


failed = []
for name, fn in CASES:
    try:
        ok = bool(fn())
    except Exception as exc:  # a crash is a failure, never a pass
        ok = False
        name += "  [%s: %s]" % (type(exc).__name__, exc)
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        failed.append(name)
print("%d/%d passed" % (len(CASES) - len(failed), len(CASES)))
sys.exit(1 if failed else 0)
