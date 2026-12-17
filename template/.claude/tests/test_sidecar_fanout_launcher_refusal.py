#!/usr/bin/env python3
"""RED-first proof: `tools/sidecar_fanout.py` refuses, in the caller's own call, every job its launcher
would refuse from the job row alone, before it spawns or detaches anything.

The captured failure (session 00000000, 2026-10-25T00:55Z): one Bash call wrote a jobs file (`alias: opus`,
`shape: survey`) and ran `sidecar_fanout.py <jobs> --detach`. The PreToolUse hook could not read a file the
same call wrote, `--detach` ran only the session-state doctrine check, and the detached child's launcher
refused the pin ("Sidecar launch outside the tier its kind implies") into a `.err` file nobody read. The
caller saw `fan-out detached: driver pid ...` and waited 25 minutes.

Fakes only: `detach_driver`, `run_jobs`, the duplicate-launch scan, the capacity read and the doctrine
check are replaced, so no process is spawned and nothing is billed. The unfit and fit pins are read from the
live registry and shape tiers (a pair that is unfit today stays unfit-by-construction tomorrow), never named.

Run: python3 .claude/tests/test_sidecar_fanout_launcher_refusal.py
"""
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
# The refusal cases plant no owner text: a caller's session id would make them read its owner turns.
os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
import _dispatch_checks as dc  # noqa: E402
import model_registry  # noqa: E402
import sidecar_dispatch_context as ctx  # noqa: E402

spec = importlib.util.spec_from_file_location("sf_launcher_refusal", os.path.join(CLAUDE, "tools", "sidecar_fanout.py"))
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

TMP = tempfile.mkdtemp(prefix="sfanout_refusal_")
DATA = model_registry.load()
TIERS = dc.kind_tiers()
CALLS = {"detach": 0, "run": 0}
REFUSAL_HEAD = "Sidecar launch outside the tier its job implies"


def _fake_detach(argv, jobs, out_dir, claim=None, log_path=None):
    CALLS["detach"] += 1
    return 0


class Launched(Exception):
    """`run_jobs` was reached: the fake stops the call there, so nothing is summarized or billed."""


def _fake_run(*args, **kwargs):
    CALLS["run"] += 1
    raise Launched()


sf.detach_driver = _fake_detach
sf.run_jobs = _fake_run
sf.duplicate_launches = lambda planned: ""
sf.admission_refusal = lambda jobs, data, read=None, now=None: None
sf.doctrine_refusal = lambda argv: None


def anthropic_aliases(shape, fits):
    """Available anthropic aliases whose pin does (fits) or does not fit `shape`'s tier, per the real check."""
    tier = TIERS[shape]
    return sorted(row["alias"] for row in DATA["models"]
                  if row.get("transport") == "anthropic" and row.get("alias")
                  and model_registry.model_available(row["id"], DATA)
                  and (dc.tier_fit(row["alias"], tier, "anthropic", DATA) is None) is fits)


UNFIT = anthropic_aliases("scout", False)
FIT = anthropic_aliases("scout", True)
assert len(UNFIT) >= 2 and FIT, ("the registry no longer has two unfit and one fit anthropic pin for the survey "
                                 "shape; pick another shape", UNFIT, FIT)

PROMPT = os.path.join(TMP, "brief.md")
with open(PROMPT, "w", encoding="utf-8") as fh:
    fh.write("Read README and say what it is.\n")


def job(label, alias, kind="scout", **extra):
    return dict({"label": label, "alias": alias, "effort": "high", "kind": kind, "promptFile": PROMPT,
                 "plan": "anthropic"}, **extra)


def refusal_block(text):
    """The refusal and what follows it. Per-job effort lines (`job X: runs effort ...`) print before it for every job."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if "Launch refused" in line or REFUSAL_HEAD in line]
    return "\n".join(lines[starts[0]:]) if starts else ""


def run(jobs, *flags):
    """(exit code, stdout, stderr, detach calls, run calls, out dir) for one `main` call over `jobs`."""
    work = tempfile.mkdtemp(dir=TMP)
    jobs_path = os.path.join(work, "jobs.json")
    with open(jobs_path, "w", encoding="utf-8") as fh:
        json.dump(jobs, fh)
    out_dir = os.path.join(work, "out")
    CALLS.update(detach=0, run=0)
    out, err = io.StringIO(), io.StringIO()
    previous = os.getcwd()
    os.chdir(work)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = sf.main([jobs_path, "--out-dir", out_dir, *flags])
            except Launched:
                code = "launched"
    finally:
        os.chdir(previous)
    return code, out.getvalue(), err.getvalue(), CALLS["detach"], CALLS["run"], out_dir


CASES = []


def case(name, fn):
    CASES.append((name, fn))


mixed = [job("unfit-a", UNFIT[0]), job("fit-b", FIT[0]), job("unfit-c", UNFIT[1])]

for mode in ("--detach", "--dry-run", None):
    flags = (mode,) if mode else ()
    shown = mode or "foreground"

    def refused(flags=flags):
        code, out, err, detached, ran, out_dir = run(mixed, *flags)
        return (code == 2 and detached == 0 and ran == 0 and not os.path.exists(os.path.join(out_dir, "fanout-driver.log"))
                and "Nothing dispatched" not in out)

    def names_each(flags=flags):
        _code, out, err, *_ = run(mixed, *flags)
        text = refusal_block(out + err)
        return (REFUSAL_HEAD in text and "unfit-a" in text and "unfit-c" in text and "fit-b" not in text.replace("unfit-", ""))

    case("%s: a job set holding unfit pins exits 2 and starts nothing" % shown, refused)
    case("%s: the refusal names every unfit job with the launcher's text, and not the fit one" % shown, names_each)

    def admits(flags=flags):
        code, _out, err, detached, ran, _ = run([job("fit-only", FIT[0])], *flags)
        reached = {"--detach": (0, 1, 0), "--dry-run": (0, 0, 0)}.get(flags[0] if flags else None, ("launched", 0, 1))
        return (code, detached, ran) == reached and REFUSAL_HEAD not in err

    case("%s: a job set whose pins all fit is admitted (must-allow)" % shown, admits)


def refused_text_is_the_launchers():
    """The tool prints the text `launcher_launch` prints: one source, `sidecar_dispatch_context.dispatch_checks`."""
    expected = ctx.dispatch_checks([ctx.LaunchJob("unfit-a", UNFIT[0], "scout", "anthropic")])
    _code, out, err, *_ = run([job("unfit-a", UNFIT[0])], "--detach")
    return bool(expected) and expected in (out + err)


case("the refusal text is the launcher's own, from the one check", refused_text_is_the_launchers)


def tier_less_kind_is_never_refused():
    code, _out, err, *_ = run([job("loose", UNFIT[0], kind="arm", armDisclosure="pointer", baseBuiltins="Read")], "--dry-run")
    return code == 0 and REFUSAL_HEAD not in err


case("a kind that declares no tier is never refused for its pin", tier_less_kind_is_never_refused)

# Refusals planning already ran in the caller's own call (effort.avoid, unknown alias, unknown kind): pinned so a
# later reorder cannot move them behind `--detach`. These held before the fix; the tier fit is what moved.
avoiding = sorted((row["alias"], rung) for row in DATA["models"] if row.get("alias") and row.get("transport") == "anthropic"
                  and model_registry.model_available(row["id"], DATA) for rung in model_registry.avoided_rungs(row)
                  if dc.tier_fit(row["alias"], TIERS["scout"], "anthropic", DATA) is None)


def avoided_effort_refused():
    if not avoiding:
        return True
    alias, rung = avoiding[0]
    code, out, err, detached, ran, _ = run([job("avoided", alias, effort=rung)], "--detach")
    return code == 2 and detached == 0 and "effort.avoid" in out + err


def unknown_alias_refused():
    code, out, err, detached, ran, _ = run([job("ghost", "no-such-alias-9")], "--detach")
    return code == 2 and detached == 0 and "ghost" in out + err


def unknown_kind_refused():
    code, out, err, detached, ran, _ = run([job("odd-shape", FIT[0], kind="no-such-kind")], "--detach")
    return code == 2 and detached == 0


case("(already held) an effort the registry's effort.avoid lists is refused before detach", avoided_effort_refused)
case("(already held) an unknown alias is refused before detach", unknown_alias_refused)
case("(already held) an unknown kind is refused before detach", unknown_kind_refused)


def fold_author_pin_is_checked():
    author_unfit = anthropic_aliases("author", False)
    if not author_unfit:
        return True
    work = tempfile.mkdtemp(dir=TMP)
    jobs_path = os.path.join(work, "jobs.json")
    with open(jobs_path, "w", encoding="utf-8") as fh:
        json.dump([job("seat-1", FIT[0], kind="reviewer")], fh)
    refusal = ctx.fanout_fit_refusal([jobs_path, "--review", "--fold-alias", author_unfit[0], "--fold-effort", "high",
                                      "--fold-subject", "%s::%s::a.md" % (work, os.path.join(work, "m.json"))], work)
    return bool(refusal) and "review-fold-1" in refusal and REFUSAL_HEAD in refusal


case("a --fold author is checked beside the seats, as the PreToolUse hook checks it", fold_author_pin_is_checked)

for mode in ("--detach", "--dry-run", None):
    flags = (mode,) if mode else ()

    def prints_the_fit(flags=flags):
        code, out, _err, *_ = run([job("fit-only", FIT[0])], *flags)
        return "fit: `fit-only` (%s) reading" % FIT[0] in out and "of its compaction point" in out

    def fit_lines_are_not_a_refusal(flags=flags):
        code, out, _err, *_ = run([job("fit-only", FIT[0])], *flags)
        return code != 2 and "fit: `fit-only`" in out

    case("%s: each job's window fit is printed before it detaches or spawns, beside the tier-fit check" %
         (mode or "foreground"), prints_the_fit)
    case("%s: the fit line is advisory, never a refusal" % (mode or "foreground"), fit_lines_are_not_a_refusal)


def refused_set_prints_no_fit():
    _code, out, err, *_ = run(mixed, "--detach")
    return "fit: " not in out + err


case("a refused job set prints the refusal and no fit line", refused_set_prints_no_fit)

# A job whose reading is past the point it compacts at is refused like an unfit pin: the fit line used to print the
# overage and the launch went on (2026-11-10: 523,580 tokens against a 467,000-token window). The measure is
# `dispatch_size`'s `residentOver`, the one `lens_briefs.seat_overage` refuses a review seat on.
import dispatch_size  # noqa: E402

OVER_ALIAS = FIT[0]
WINDOW = dispatch_size.fit_tokens(OVER_ALIAS, 0, DATA)["usable"]
BIG = os.path.join(TMP, "big_brief.md")
with open(BIG, "w", encoding="utf-8") as fh:
    fh.write("x" * int((WINDOW + 30000) * dispatch_size.CHARS_PER_TOKEN))


def over_job(label="too-big", kind="reviewer"):
    """A review seat must keep its subject resident, so reading past its window refuses it; any other kind compacts
    and carries on (`dispatch_size.RESIDENT_KINDS`)."""
    return job(label, OVER_ALIAS, kind=kind, promptFile=BIG)


for mode in ("--detach", "--dry-run", None):
    flags = (mode,) if mode else ()
    shown = mode or "foreground"

    def over_is_refused(flags=flags):
        code, out, err, detached, ran, out_dir = run([over_job()], *flags)
        return code == 2 and detached == 0 and ran == 0 and not os.path.exists(os.path.join(out_dir, "fanout-driver.log"))

    def over_refusal_names_job_reading_and_window(flags=flags):
        _code, out, err, *_ = run([over_job()], *flags)
        text = out + err
        return ("`too-big`" in text and "%d tokens" % WINDOW in text and "over by" in text
                and re.search(r"reading [\d,]+ tokens", text) is not None)

    def only_the_over_job_is_refused_and_a_fitting_one_still_launches(flags=flags):
        code, out, err, *_ = run([over_job(), job("fits-b", FIT[0])], *flags)
        text = refusal_block(out + err)
        return code == 2 and "`too-big`" in text and "fits-b" not in text

    case("%s: a job reading past its window exits 2 and starts nothing" % shown, over_is_refused)
    case("%s: the refusal names the job, its reading and its window" % shown, over_refusal_names_job_reading_and_window)
    case("%s: only the over-window job is named" % shown, only_the_over_job_is_refused_and_a_fitting_one_still_launches)


def the_refusal_uses_the_seat_measure():
    """One measure: the line's overage is the number `lens_briefs.seat_overage` refuses a seat on."""
    import lens_briefs
    empty = os.path.join(TMP, "empty_context.md")
    open(empty, "w", encoding="utf-8").close()
    seat = lens_briefs.seat_reading(key="k", token=OVER_ALIAS, body=open(BIG, encoding="utf-8").read(),
                                    context_path=empty, entries=[], data=DATA)
    _code, out, err, *_ = run([over_job()], "--dry-run")
    return seat["residentOver"] > 0 and ("over by %d" % seat["residentOver"]) in out + err


case("the over-window refusal's overage is the review seat's own measure", the_refusal_uses_the_seat_measure)


def the_refusal_and_seat_share_planted_harness_load():
    """Planted ledger (independent of caller HOME): fan-out and review seat add the same harness load."""
    import time
    import lens_briefs
    ledger = os.path.join(tempfile.mkdtemp(dir=TMP), "sidecar_ledger.jsonl")
    tier = dispatch_size._kind_tier("reviewer") or "full"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(ledger, "w", encoding="utf-8", newline="\n") as fh:
        for _ in range(dispatch_size.HARNESS_LOAD_MIN_ROWS):
            fh.write(json.dumps({"transport": "anthropic", "turn1ContextTokens": 31000, "timestamp": stamp,
                                 "disclosureTier": tier, "toolProfile": {"kind": "reviewer"}}) + "\n")
    empty = os.path.join(TMP, "empty_context.md")
    open(empty, "w", encoding="utf-8").close()
    near = os.path.join(TMP, "near_brief.md")
    with open(near, "w", encoding="utf-8") as fh:
        fh.write("x" * int((WINDOW - 10000) * dispatch_size.CHARS_PER_TOKEN))
    saved = os.environ.get("SIDECAR_LEDGER_PATH")
    os.environ["SIDECAR_LEDGER_PATH"] = ledger
    try:
        seat_big = lens_briefs.seat_reading(key="k", token=OVER_ALIAS, body=open(BIG, encoding="utf-8").read(),
                                            context_path=empty, entries=[], data=DATA)
        _code, out_big, err_big, *_ = run([over_job()], "--dry-run")
        over_near = lens_briefs.seat_overage(key="k", token=OVER_ALIAS, body=open(near, encoding="utf-8").read(),
                                             context_path=empty, entries=[], data=DATA)
        code_near, out_near, err_near, *_ = run([job("near-seat", OVER_ALIAS, kind="reviewer", promptFile=near)],
                                                "--dry-run")
    finally:
        if saved is None:
            os.environ.pop("SIDECAR_LEDGER_PATH", None)
        else:
            os.environ["SIDECAR_LEDGER_PATH"] = saved
    return (seat_big["load"] == 31000
            and seat_big["residentOver"] == 61000
            and "over by 61000" in out_big + err_big
            and over_near is not None and "over by 21000" in over_near
            and code_near == 2 and "over by 21000" in out_near + err_near)


case("fan-out and review seat add the same planted harness load", the_refusal_and_seat_share_planted_harness_load)


def a_non_resident_kind_past_its_window_launches_with_its_overage_stated():
    code, out, err, *_ = run([over_job("big-scout", kind="scout")], "--dry-run")
    text = out + err
    return code == 0 and "Launch refused" not in text and "big-scout" in text and "fit: " in text


case("an over-window scout launches, its fit line stating the reading", a_non_resident_kind_past_its_window_launches_with_its_overage_stated)


def receipted_job_is_not_checked_twice():
    """The hook's fan-out receipt (written by the real `remember_checks`) means it already ran the tier check for
    that job, so the fan-out's own check skips it; a job with no receipt is still checked."""
    import types
    work = tempfile.mkdtemp(dir=TMP)
    jobs_path = os.path.join(work, "jobs.json")
    with open(jobs_path, "w", encoding="utf-8") as fh:
        json.dump([job("fit-r", FIT[0])], fh)
    args = [jobs_path, "--out-dir", os.path.join(work, "out")]
    env = {"HARNESS_HOOK_STATE_DIR": tempfile.mkdtemp(dir=TMP), "CLAUDE_CODE_SESSION_ID": "rcpt0001-session"}
    saved = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    calls, real = [], ctx._dispatch_checks.tier_fit
    ctx._dispatch_checks.tier_fit = lambda *a, **k: calls.append(a[0]) or real(*a, **k)
    try:
        unreceipted = (ctx.fanout_fit_refusal(args, work), len(calls))
        ctx.remember_checks({"session_id": env["CLAUDE_CODE_SESSION_ID"], "tool_use_id": "call-1", "cwd": work},
                            None, types.SimpleNamespace(args=args), work, "skipped")
        receipted = (ctx.fanout_fit_refusal(args, work), len(calls) - unreceipted[1])
    finally:
        ctx._dispatch_checks.tier_fit = real
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return unreceipted == (None, 1) and receipted == (None, 0)


case("a job the hook's receipt shows checked is not tier-checked again by the fan-out", receipted_job_is_not_checked_twice)


def _aliases(fits_tier, misses_tier):
    return sorted(row["alias"] for row in DATA["models"]
                  if row.get("transport") == "anthropic" and row.get("alias")
                  and model_registry.model_available(row["id"], DATA)
                  and dc.tier_fit(row["alias"], fits_tier, "anthropic", DATA) is None
                  and dc.tier_fit(row["alias"], misses_tier, "anthropic", DATA) is not None)


ARCH_NOT_SURVEY = _aliases("architect", TIERS["scout"])
REVIEW_NOT_ARCH = _aliases(TIERS["reviewer"], "architect")
assert ARCH_NOT_SURVEY and REVIEW_NOT_ARCH, ("the registry no longer separates architect from the survey and review "
                                             "tiers on anthropic", ARCH_NOT_SURVEY, REVIEW_NOT_ARCH)


def written_tier_binds():
    code, out, err, *_ = run([job("arch-read", ARCH_NOT_SURVEY[0], tier="architect")], "--dry-run")
    return code == 0 and REFUSAL_HEAD not in out + err


def written_tier_refuses_the_pin_it_does_not_fit():
    code, out, err, *_ = run([job("fan-read", ARCH_NOT_SURVEY[0], tier=TIERS["scout"])], "--dry-run")
    text = out + err
    return code == 2 and REFUSAL_HEAD in text and "fan-read" in text and "the job's `tier`" in text


def review_shape_no_longer_admits_a_cheaper_pin_for_architect_work():
    code, out, err, *_ = run([job("arch-review", REVIEW_NOT_ARCH[0], kind="reviewer", tier="architect")], "--dry-run")
    return code == 2 and REFUSAL_HEAD in out + err and "`architect`" in out + err


def no_tier_keeps_the_shape_default():
    unfit, _o, err, *_ = run([job("shape-unfit", ARCH_NOT_SURVEY[0])], "--dry-run")[:3]
    fit, *_ = run([job("shape-fit", FIT[0])], "--dry-run")
    return unfit == 2 and "from kind `scout`" in _o + err and fit == 0


def unknown_tier_is_refused_with_the_known_list():
    code, out, err, *_ = run([job("odd-tier", FIT[0], tier="bogus")], "--dry-run")
    text = out + err
    return code == 2 and "bogus" in text and all(t in text for t in model_registry.TIER_ORDER)


def launch_argv_carries_the_tier():
    argv = sf.plan_job(sf.normalize_job(job("argv-tier", FIT[0], tier="architect"), DATA), DATA,
                       sf.Path(tempfile.mkdtemp(dir=TMP)), False)[1]
    return "-Q" in argv and argv[argv.index("-Q") + 1] == "architect"


def launch_argv_without_a_tier_has_no_flag():
    argv = sf.plan_job(sf.normalize_job(job("argv-plain", FIT[0]), DATA), DATA,
                       sf.Path(tempfile.mkdtemp(dir=TMP)), False)[1]
    return "-Q" not in argv


case("a read-only survey job pinned to an architect-only row launches when it writes tier architect", written_tier_binds)
case("the same job writing tier fanout is refused, naming the job and the tier's source", written_tier_refuses_the_pin_it_does_not_fit)
case("a review job pinned to an executor-only row is refused when it writes tier architect",
     review_shape_no_longer_admits_a_cheaper_pin_for_architect_work)
case("a job that writes no tier keeps its shape's tier (refused when unfit, admitted when fit)", no_tier_keeps_the_shape_default)
case("an unknown written tier is refused with the known tier list", unknown_tier_is_refused_with_the_known_list)
case("a job's written tier reaches its launcher as -Q", launch_argv_carries_the_tier)
case("a job with no tier passes no -Q", launch_argv_without_a_tier_has_no_flag)


def failed_import_fails_closed():
    saved = sys.modules.get("sidecar_dispatch_context", False)
    sys.modules["sidecar_dispatch_context"] = None
    try:
        text = sf.launcher_fit_refusal([])
    finally:
        sys.modules["sidecar_dispatch_context"] = ctx if saved is False else saved
    return bool(text) and "could not load" in text and "halted" in text


case("a tier check whose module cannot import refuses, naming the cause, instead of skipping", failed_import_fails_closed)


def _call_into(out_dir, jobs, *flags):
    work = os.path.dirname(out_dir)
    jobs_path = os.path.join(work, "jobs.json")
    with open(jobs_path, "w", encoding="utf-8") as fh:
        json.dump(jobs, fh)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return sf.main([jobs_path, "--out-dir", out_dir, *flags])


def _refused_file(flags):
    work = tempfile.mkdtemp(dir=TMP)
    out_dir = os.path.join(work, "out")
    code = _call_into(out_dir, mixed, *flags)
    path = os.path.join(out_dir, "launch-refused.txt")
    text = open(path, encoding="utf-8").read() if os.path.exists(path) else None
    return code, text, out_dir


def refusal_is_persisted():
    for flags in (("--detach",), ("--dry-run",), ()):
        code, text, _ = _refused_file(flags)
        if not (code == 2 and text and REFUSAL_HEAD in text and "unfit-a" in text and "exit 2" in text
                and re.search(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", text)):
            return False
    return True


def argument_error_is_persisted():
    work = tempfile.mkdtemp(dir=TMP)
    out_dir = os.path.join(work, "out")
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        code = sf.main([os.path.join(work, "jobs.json"), "--out-dir", out_dir, "--max-parallel", "0"])
    path = os.path.join(out_dir, "launch-refused.txt")
    return code == 2 and os.path.exists(path) and "--max-parallel" in open(path, encoding="utf-8").read()


def later_launch_removes_it():
    code, text, out_dir = _refused_file(("--dry-run",))
    ok_first = code == 2 and text is not None
    results = []
    for flags in (("--dry-run",), ("--detach",)):
        open(os.path.join(out_dir, "launch-refused.txt"), "w").write("stale")
        results.append(_call_into(out_dir, [job("fit-only", FIT[0])], *flags) == 0
                       and not os.path.exists(os.path.join(out_dir, "launch-refused.txt")))
    return ok_first and all(results)


case("a refusal before any inventory writes launch-refused.txt with message, exit code and UTC time", refusal_is_persisted)
case("an argument error writes launch-refused.txt too", argument_error_is_persisted)
case("a later dry-run or detached launch into the same out dir removes launch-refused.txt", later_launch_removes_it)


TASK_SID = "00000000-0000-4000-8000-000000000041"
ACCEPTANCE_HEAD = "## Acceptance test (task hsr)"


def with_planted_record(fn):
    """Run `fn(work)` with a record `hsr` owned by TASK_SID in a temp store and that session in the env."""
    import task_record
    work = tempfile.mkdtemp(dir=TMP)
    saved = {k: os.environ.get(k) for k in ("HARNESS_TASK_RECORD_DIR", "CLAUDE_CODE_SESSION_ID")}
    os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(work, "tasks")
    os.environ["CLAUDE_CODE_SESSION_ID"] = TASK_SID
    try:
        task_record.open_record("hsr", TASK_SID, "carry")
        task_record.add_item("hsr", "requirement", "ships the carry")
        task_record.add_item("hsr", "exclusion", "no new guard")
        return fn(work)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def prompt_file(work, name, text):
    path = os.path.join(work, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def carry_jobs(work):
    plain = prompt_file(work, "plain.md", "Review the subject.\n")
    briefed = prompt_file(work, "briefed.md", "x\n%s\n\nseat text\n" % ACCEPTANCE_HEAD)
    return [{"label": "plain", "promptFile": plain, "contextFiles": ["ctx.md"]},
            {"label": "briefed", "promptFile": briefed, "contextFiles": ["ctx.md"]}]


def carries_acceptance_first():
    def body(work):
        out_dir = os.path.join(work, "out")
        jobs = sf.carry_acceptance(carry_jobs(work), "hsr", out_dir)
        acceptance = os.path.join(out_dir, "acceptance_hsr.md")
        return (os.path.isfile(acceptance) and "ships the carry" in open(acceptance, encoding="utf-8").read()
                and jobs[0]["contextFiles"][0] == acceptance and jobs[0]["contextFiles"][1:] == ["ctx.md"])
    return with_planted_record(body)


def carries_title_record_path_and_owner_turns():
    """The carried block names the title, the record path and the owner-turns page written into the
    run directory beside it, never a raw transcript path."""
    import task_record
    from _logins import slug
    work = tempfile.mkdtemp(dir=TMP)
    proj = os.path.join(work, "proj")
    cfg = os.path.join(work, "cfg")
    os.makedirs(proj)
    store = os.path.join(cfg, "projects", slug(proj))
    os.makedirs(store)
    sentence = "Owner sentence carried beside the acceptance test."
    transcript = os.path.join(store, TASK_SID + ".jsonl")
    with open(transcript, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"type": "user", "uuid": "bu1", "timestamp": "2026-12-14T09:00:00Z",
                             "message": {"role": "user", "content": sentence}}) + "\n")
    saved = {k: os.environ.get(k) for k in ("HARNESS_TASK_RECORD_DIR", "CLAUDE_CODE_SESSION_ID",
                                            "CLAUDE_PROJECT_DIR", "CLAUDE_CONFIG_DIR")}
    os.environ["HARNESS_TASK_RECORD_DIR"] = os.path.join(work, "tasks")
    os.environ["CLAUDE_CODE_SESSION_ID"] = TASK_SID
    os.environ["CLAUDE_PROJECT_DIR"] = proj
    os.environ["CLAUDE_CONFIG_DIR"] = cfg
    try:
        task_record.open_record("hsr", TASK_SID, "Carried title")
        task_record.add_item("hsr", "requirement", "ships the carry")
        task_record.add_item("hsr", "exclusion", "no new guard")
        out_dir = os.path.join(work, "out")
        jobs = sf.carry_acceptance(carry_jobs(work), "hsr", out_dir)
        text = open(os.path.join(out_dir, "acceptance_hsr.md"), encoding="utf-8").read()
        pages = sorted(p for p in os.listdir(out_dir) if p.startswith("owner_turns_") and p.endswith(".md"))
        return ("Title: Carried title" in text and "Record: " in text and bool(pages)
                and any(sentence in open(os.path.join(out_dir, p), encoding="utf-8").read() for p in pages)
                and any(os.path.join(out_dir, p).replace("\\", "/") in text for p in pages)
                and transcript not in text and ".claude/projects" not in text
                and jobs[0]["contextFiles"][0] == os.path.join(out_dir, "acceptance_hsr.md"))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def skips_a_brief_that_holds_the_heading():
    def body(work):
        jobs = sf.carry_acceptance(carry_jobs(work), "hsr", os.path.join(work, "out"))
        return jobs[1]["contextFiles"] == ["ctx.md"]
    return with_planted_record(body)


def opt_out_carries_nothing():
    def body(work):
        out_dir = os.path.join(work, "out")
        jobs = sf.carry_acceptance(carry_jobs(work), False, out_dir)
        return (not os.path.exists(os.path.join(out_dir, "acceptance_hsr.md"))
                and all(j["contextFiles"] == ["ctx.md"] for j in jobs))
    return with_planted_record(body)


def explicit_id_without_record_refuses():
    def body(work):
        try:
            sf.carry_acceptance(carry_jobs(work), "no-such-task", os.path.join(work, "out"))
        except sf.JobError as exc:
            return "no-such-task" in str(exc)
        return False
    return with_planted_record(body)


def jobs_file_task_key_reads_as_id_or_no_carry():
    def body(work):
        def write(spec):
            path = os.path.join(work, "jobs-%d.json" % len(os.listdir(work)))
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(spec, fh)
            return path
        bare = sf.jobs_task(write([{"label": "a"}]))
        absent = sf.jobs_task(write({"jobs": [{"label": "a"}]}))
        named = sf.jobs_task(write({"jobs": [{"label": "a"}], "task": "hsr"}))
        optout = sf.jobs_task(write({"jobs": [{"label": "a"}], "task": False})) is False
        try:
            sf.jobs_task(write({"jobs": [{"label": "a"}], "task": 5}))
            refused = False
        except sf.JobError:
            refused = True
        return bare is False and absent is False and named == "hsr" and optout and refused
    return with_planted_record(body)


def no_task_key_carries_nothing():
    """The session's active record belongs to the session, not to a jobs file that named no task (linux8 O7)."""
    def body(work):
        code, _out, err, *_rest = run([job("fit-only", FIT[0], promptFile=prompt_file(work, "fit.md", "x\n"))],
                                      "--dry-run")
        return (code == 0 and not os.path.exists(os.path.join(work, "out", "acceptance_hsr.md"))
                and "acceptance carried" not in err)
    return with_planted_record(body)


def run_prints_the_carry_line():
    def body(work):
        code, _out, err, *_rest = run({"jobs": [job("fit-only", FIT[0], promptFile=prompt_file(work, "fit.md", "x\n"))],
                                       "task": "hsr"}, "--dry-run")
        return code == 0 and "[fanout] task hsr: acceptance carried to 1 job(s)" in err
    return with_planted_record(body)


case("a task record's acceptance test becomes each job's first context file", carries_acceptance_first)
case("the carried block holds the title, record path and owner-turns page, never a raw transcript path",
     carries_title_record_path_and_owner_turns)
case("a job whose prompt already holds the acceptance heading gets no second copy", skips_a_brief_that_holds_the_heading)
case("a jobs file with task false carries no acceptance test", opt_out_carries_nothing)
case("a jobs file naming a task with no record refuses by name", explicit_id_without_record_refuses)
case("the jobs file's task key reads as an id or no carry, never the session's record",
     jobs_file_task_key_reads_as_id_or_no_carry)
case("a jobs file that names no task carries no acceptance test", no_task_key_carries_nothing)
case("a launch names how many jobs carried the acceptance test", run_prints_the_carry_line)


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
