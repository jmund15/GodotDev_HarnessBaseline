#!/usr/bin/env python3
"""RED-first proof: a fan-out job lists the rows that meet its bar (`rows: {alias: effort}`); the fan-out ranks
the union of those rows' plans with `place_job`, then runs the cheapest listed row on the winning plan.

The failure this proves: every overnight job pinned an Anthropic row while Codex and Go read Surplus,
because a job's alias fixed its transport and so the plans `place_job` ranked. Every case plants the capacity
readings, the registry's live plans and the finished-job history; no process is a real runner and nothing is billed.
The provider_bands cases at the end prove the amendment: a rate measured over a span forecasts no further than it.

Run: python3 .claude/tests/test_sidecar_fanout_rows.py
"""
import contextlib
import copy
import importlib.util
import io
import os
import sys
import tempfile
import time
from unittest.mock import patch

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
import model_registry  # noqa: E402

spec = importlib.util.spec_from_file_location("sf_rows", os.path.join(CLAUDE, "tools", "sidecar_fanout.py"))
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)
pb = sf.provider_bands
import dispatch_size  # noqa: E402

DATA = model_registry.load()
for _row in DATA["models"]:
    _row.pop("status", None)  # a row the live table marks unavailable today is no part of these cases
NOW = time.time()
WEEK_MIN = 7 * 24 * 60
LEFT = 0.45
TMP = tempfile.mkdtemp(prefix="sfanout_rows_")
PROMPT = os.path.join(TMP, "brief.md")
with open(PROMPT, "w", encoding="utf-8") as fh:
    fh.write("Do the slice.\n")


def live(*keep):
    """The registry with only `keep` of the anthropic route's plans available."""
    data = copy.deepcopy(DATA)
    for name, cfg in data["transports"].items():
        if cfg.get("planOf") == "anthropic" and name not in keep:
            cfg["status"] = {"state": "unavailable", "reason": "planted"}
    return data


def reading(plan, room, band="Hot", left=LEFT):
    """An available reading whose 7d routing window has `room` (share of allowance left over share of time left)."""
    used = 100.0 - room * left * 100.0
    window = {"name": "seven_day", "usedPercent": used, "resetsAt": NOW + left * WEEK_MIN * 60,
              "windowDurationMins": WEEK_MIN, "pressure": 1.0, "band": band}
    return {"schemaVersion": 1, "transport": plan, "costModel": "plan-quota", "sourceKind": "live",
            "observedAt": "2027-01-15T08:00:00Z", "status": "available",
            "quota": {"windows": [window], "routingWindow": "seven_day", "bindingWindow": "seven_day",
                      "routingBand": band, "dispatchBand": band}}


def reader(readings):
    def read(plan, _data=None, **_kw):
        value = readings.get(plan)
        if isinstance(value, Exception):
            raise value
        return value
    return read


def fresh():
    sf.FALLBACKS.clear()
    sf.PLACED.clear()
    sf.SLOTS.clear()
    sf._LIVE["load"] = {}
    pb._ledger_jobs = lambda: []
    pb._samples = lambda: []
    pb.reset_drain_cache()


def job(label="j", **extra):
    return dict({"label": label, "kind": "author", "promptFile": PROMPT}, **extra)


def plan(readings, jobspec, data, samples=None):
    """(argv or the JobError text, stderr) of one `plan_job` over planted readings and, when given, usage samples."""
    fresh()
    if samples is not None:
        pb._samples = lambda: samples
    saved = pb.read_capacity
    pb.read_capacity = reader(readings)
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            try:
                got = sf.plan_job(jobspec, data, TMP)[1]
            except sf.JobError as exc:
                got = "REFUSED: " + str(exc)
    finally:
        pb.read_capacity = saved
    return got, err.getvalue()


def flag(argv, name):
    return argv[argv.index(name) + 1] if isinstance(argv, list) and name in argv[:-1] else None


def argv_plan(argv):
    return sf.plan_of(argv) if isinstance(argv, list) else None


CASES = []


def case(fn):
    CASES.append((fn.__name__.replace("_", " "), fn))
    return fn


@case
def rows_land_on_the_surplus_plan_with_that_rows_alias_and_effort():
    argv, err = plan({"anthropic": reading("anthropic", 0.8), "codex": reading("codex", 1.1, "Surplus")},
                     job(rows={"sonnet": "medium", "sol": "medium"}), live("anthropic"))
    return (flag(argv, "-m") == "sol" and flag(argv, "-e") == "medium"
            and argv_plan(argv) == "codex"), str(argv)[:300] + err[-300:]


@case
def rows_over_three_routes_land_on_go_when_go_ranks_first():
    readings = {"anthropic": reading("anthropic", 0.87), "anthropic-secondary": None,
                "codex": reading("codex", 0.98), "go": reading("go", 1.11)}
    argv, err = plan(readings, job(rows={"sonnet": "medium", "sol": "medium", "go-deepseek-flash": "high"}),
                     live("anthropic", "anthropic-secondary"))
    return (flag(argv, "-m") == "go-deepseek-flash" and flag(argv, "-e") == "high"
            and argv_plan(argv) == "go"), str(argv)[:300] + err[-300:]


@case
def a_job_carrying_window_is_refused_and_the_same_job_without_it_launches():
    readings = {"anthropic": reading("anthropic", 0.9)}
    refused, err = plan(readings, job(rows={"sonnet": "high"}, window="full"), live("anthropic"))
    launched, err2 = plan(readings, job(rows={"sonnet": "high"}), live("anthropic"))
    return (isinstance(refused, str) and refused.startswith("REFUSED") and "window" in refused
            and flag(launched, "-m") == "sonnet"), str(refused)[:300] + err[-200:] + err2[-200:]


@case
def two_rows_on_one_plan_run_the_cheaper_one():
    argv, err = plan({"anthropic": reading("anthropic", 0.9)},
                     job(rows={"sonnet": "high", "haiku": "medium"}), live("anthropic"))
    return flag(argv, "-m") == "haiku" and flag(argv, "-e") == "medium", str(argv)[:300] + err[-300:]


@case
def the_admission_line_names_the_row():
    _, err = plan({"anthropic": reading("anthropic", 0.8), "codex": reading("codex", 1.1, "Surplus")},
                  job(rows={"sonnet": "medium", "sol": "medium"}), live("anthropic"))
    return "[fanout] j: plan codex, row sol (medium) (" in err, err[-400:]


@case
def a_one_row_job_places_as_before_and_names_its_row():
    readings = {"anthropic": reading("anthropic", 0.8), "codex": reading("codex", 1.1, "Surplus")}
    argv, err = plan(readings, job(alias="sonnet", effort="medium"), live("anthropic"))
    same = plan(readings, job(rows={"sonnet": "medium"}), live("anthropic"))[0]
    return (flag(argv, "-m") == "sonnet" and flag(argv, "-e") == "medium"
            and argv_plan(argv) == "anthropic"
            and same == argv and "plan anthropic, row sonnet (medium)" in err), str(argv)[:200] + err[-300:]


@case
def a_one_row_job_prints_the_spare_plan_fact_when_another_plan_has_room():
    data = live("anthropic")
    readings = {"anthropic": reading("anthropic", 0.8), "codex": reading("codex", 1.1, "Surplus")}
    one = sf.spare_facts([job(alias="sonnet", effort="medium")], data, now=NOW, read=reader(readings))
    many = sf.spare_facts([job(rows={"sonnet": "medium", "sol": "medium"})], data, now=NOW,
                          read=reader(readings))
    quiet = sf.spare_facts([job(alias="sonnet", effort="medium")], data, now=NOW,
                           read=reader({"anthropic": reading("anthropic", 0.8)}))
    return (len(one) == 1 and "`j`" in one[0] and "on codex: 7d window, ~" in one[0] and "unused at its reset" in one[0]
            and many == [] and quiet == []), repr((one, many, quiet))


@case
def a_listed_rows_plan_refused_at_launch_moves_the_job_to_the_next_rows_plan():
    fresh()
    saved = pb.read_capacity
    pb.read_capacity = reader({"anthropic": reading("anthropic", 1.2), "codex": reading("codex", 0.9)})
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            argv = sf.plan_job(job(rows={"sonnet": "medium", "sol": "high"}), live("anthropic"), TMP)[1]
        fallbacks = list(sf.FALLBACKS.get("j") or [])
    finally:
        pb.read_capacity = saved
    first = (flag(argv, "-m"), flag(argv, "-e"))
    moved = [(entry[0], entry[1:]) for entry in fallbacks]
    return first == ("sonnet", "medium") and moved == [("codex", ("sol", "high"))], repr((first, moved))


FAKE = os.path.join(TMP, "fake_runner.py")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(
        "import os, sys\n"
        "a = sys.argv\n"
        "rec = a[a.index('-R') + 1]\n"
        "mode = 'admit' if a[1] == 'codex' else 'refuse'\n"
        "open(rec + '.pid', 'w').write('2026-10-27T20:00:00Z pid=4242\\n')\n"
        "open(os.path.join(os.path.dirname(rec), 'calls.log'), 'a').write(\n"
        "    mode + ' ' + a[a.index('-m') + 1] + ' ' + (a[a.index('-e') + 1] if '-e' in a else '-') + '\\n')\n"
        "if mode == 'refuse':\n"
        "    open(rec + '.err', 'w').write('[sidecar] REFUSING: at its dispatch floor\\n')\n"
        "    open(rec + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": 10, \"ran\": false}\\n')\n"
        "else:\n"
        "    open(a[a.index('-P') + 1], 'w').write('{}\\n')\n"
        "    open(rec + '.journal.jsonl', 'a').write('{\"event\": \"ended\", \"code\": 0}\\n')\n"
    )


@case
def the_launch_fallback_switches_alias_and_effort_to_the_next_rows():
    out = tempfile.mkdtemp(dir=TMP)
    rec = sf._posix(os.path.join(out, "j.record.json"))
    argv = [sys.executable, FAKE, "anthropic", "-m", "sonnet", "-e", "medium", "-l", "j", "-R", rec,
            "-P", sf._posix(os.path.join(out, "j.stream")), "-X"]
    err = io.StringIO()
    with patch.dict(os.environ, {"LAUNCH_MIN_COMMIT_GIB": "0", "LAUNCH_MIN_PHYSICAL_GIB": "0"}), \
            contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs([("j", argv, os.path.join(out, "j.out.json"))], 1, out,
                              fallbacks={"j": [("codex", "sol", "high")]})
    calls = open(os.path.join(out, "calls.log"), encoding="utf-8").read().split("\n")
    return results["j"].get("exit") == 0 and calls[:2] == ["refuse sonnet medium", "admit sol high"], repr((calls, err.getvalue()))


@case
def a_waves_move_to_another_route_takes_that_plans_row_and_signature():
    fresh()
    data = live("anthropic")
    picks = {"anthropic": ("sonnet", "medium", ("claude-sonnet-5-5", "medium", "author")),
             "codex": ("sol", "high", ("gpt-6.1-sol", "high", "author"))}
    slot = sf.Slot("anthropic", picks["anthropic"][2], ("anthropic", "codex"), picks)
    spent = reading("anthropic", 0.5)
    spent["quota"]["windows"][0]["usedPercent"] = 100.0
    spent["status"] = "exhausted"
    readings = {"anthropic": spent, "codex": reading("codex", 1.1)}
    waves = sf.Waves({"j": slot}, data, reader(readings), say=lambda _line: None)
    waves.states["anthropic"] = sf._PlanWave()
    verdict = waves.decide("j")
    return (verdict.kind == "launch" and waves.plan_of("j") == "codex"
            and waves.slots["j"].signature == picks["codex"][2] and waves.row_of("j") == ("sol", "high")), repr(
        (verdict, waves.slots["j"]))


@case
def a_move_to_a_row_with_no_effort_clears_the_last_rows():
    was = sf.placed_fields([sys.executable, sf.RUNNER, "anthropic", "-m", "sonnet", "-e", "medium"])
    now = sf.placed_fields([sys.executable, sf.RUNNER, "anthropic", "-m", "bare"])
    return dict(was, **now)["effort"] is None and was["effort"] == "medium", repr((was, now))


@case
def alias_and_rows_together_are_refused_with_a_clear_message():
    got, _ = plan({"anthropic": reading("anthropic", 0.8)},
                  job(alias="sonnet", effort="medium", rows={"sonnet": "medium"}), live("anthropic"))
    dispatch = plan({"anthropic": reading("anthropic", 0.8)},
                    job(model="sonnet", rows={"sonnet": "medium"}), live("anthropic"))[0]
    return all(isinstance(g, str) and g.startswith("REFUSED:") and "`rows`" in g and "not both" in g
               for g in (got, dispatch)), repr((got, dispatch))


@case
def every_listed_row_is_validated_like_alias():
    r = {"anthropic": reading("anthropic", 0.8), "codex": reading("codex", 1.1)}
    unknown = plan(r, job(rows={"sonnet": "medium", "no-such-row": "medium"}), live("anthropic"))[0]
    effort = plan(r, job(rows={"sonnet": "medium", "sol": "bogus"}), live("anthropic"))[0]
    tier = plan(r, job(rows={"sonnet": "medium", "haiku": "medium"}, tier="architect"), live("anthropic"))[0]
    named = plan(r, job(rows={"sonnet": "medium"}, plan="codex"), live("anthropic"))[0]
    empty = plan(r, job(rows={}), live("anthropic"))[0]
    return (all(isinstance(g, str) and g.startswith("REFUSED:") for g in (unknown, effort, tier, named, empty))
            and "no-such-row" in unknown and "bogus" in effort and "haiku" in tier and "tier" in tier
            and "codex" in named), repr(
        (unknown, effort, tier, named, empty))


@case
def a_named_plan_of_a_listed_row_runs_that_plans_row():
    argv, _ = plan({"anthropic": reading("anthropic", 1.4), "codex": reading("codex", 0.9)},
                   job(rows={"sonnet": "medium", "sol": "high"}, plan="codex"), live("anthropic"))
    return flag(argv, "-m") == "sol" and flag(argv, "-e") == "high" and not sf.SLOTS["j"].candidates, str(argv)[:200]


@case
def the_drain_forecast_uses_the_row_that_would_run_on_each_plan():
    fresh()
    seen = []
    saved = pb.job_drain
    pb.job_drain = lambda plan_name, window, model, effort, shape: (
        seen.append((plan_name, model, effort)) or {"pct": 4.0, "basis": "default"})
    try:
        plan({"anthropic": reading("anthropic", 0.8), "codex": reading("codex", 1.1)},
             job(rows={"sonnet": "medium", "sol": "high"}), live("anthropic"))
    finally:
        pb.job_drain = saved
    ids = {m.get("alias"): m["id"] for m in DATA["models"]}
    return (("anthropic", ids["sonnet"], "medium") in seen and ("codex", ids["sol"], "high") in seen), repr(seen)


@case
def fact_lines_attach_the_spare_plan_fact_with_no_cheaper_same_transport_claimant():
    data = {"transports": {"anthropic": {"costModel": "plan-quota"}, "go": {"costModel": "plan-quota"}},
            "models": [
                {"transport": "anthropic", "id": "pin-x", "alias": "pin-a", "roles": ["executor"],
                 "limits": {"contextTokens": 1000000, "maxOutputTokens": 128000}},
                {"transport": "go", "id": "go-exec", "alias": "go-exec", "roles": ["executor"]}]}
    ladder = os.path.join(TMP, "ladder.md")
    with open(ladder, "w", encoding="utf-8") as fh:
        fh.write("# Ladder\n\n## Role guidance\n\n| model | cost | ± |\n|---|---|---|\n| pin-a | 10 | + cheapest |\n")
    prompt = os.path.join(TMP, "p.md")
    with open(prompt, "w", encoding="utf-8") as fh:
        fh.write("x" * 2048)
    one = {"label": "exec", "promptPath": prompt, "model": "pin-x", "effort": "medium", "tier": "executor"}
    now = 1_800_000_000.0
    go = {"schemaVersion": 1, "transport": "go", "costModel": "plan-quota", "sourceKind": "live",
          "observedAt": "2027-01-15T08:00:00Z", "status": "available",
          "quota": {"windows": [{"name": "seven_day", "usedPercent": 20, "resetsAt": now + 2 * 86400,
                                 "windowDurationMins": 10080}],
                    "routingWindow": "seven_day", "bindingWindow": "seven_day"}}
    lines = dispatch_size.fact_lines({"jobs": [one]}, TMP, data=data, ladder=ladder, now=now,
                                     read=lambda name, _d=None: {"go": go}.get(name))
    quiet = dispatch_size.fact_lines({"jobs": [one]}, TMP, data=data, ladder=ladder, now=now,
                                     read=lambda name, _d=None: None)
    spare = dispatch_size._dispatch_checks.spare_plan_fact("executor", "anthropic", data, now,
                                                           lambda name, _d=None: {"go": go}.get(name))
    return (spare is not None and any(spare in line and "`exec`" in line for line in lines)
            and quiet == ["pin is the cheapest claimant: exec"]), repr((lines, quiet))


def window(used, elapsed_s, minutes=WEEK_MIN):
    """A window `used`% spent, `elapsed_s` seconds into its length."""
    return {"name": "seven_day", "usedPercent": used, "resetsAt": NOW + minutes * 60 - elapsed_s,
            "windowDurationMins": minutes}


@case
def a_week_six_hours_old_at_one_percent_projects_nothing_and_ranks_by_room():
    week = window(1, 6 * 3600)
    row = pb.plan_room("p", {}, reader({"p": {"status": "available", "quota": {
        "routingWindow": "seven_day", "windows": [week]}}}), NOW)
    got = pb.unused_at_reset("p", week, NOW, samples=[], windows=[week])
    return got is None and "unusedAtReset" not in row and pb.pick_key(row)[1] == 0, repr((got, row))


@case
def a_week_five_days_old_at_thirty_percent_still_projects():
    week = window(30, 5 * 86400)
    got = pb.unused_at_reset("p", week, NOW, samples=[], windows=[week])
    return got is not None and got["basis"] == "average" and round(got["pct"]) == 58, repr(got)


@case
def a_week_three_days_old_projects_from_its_average():
    week = window(20, 3 * 86400)
    got = pb.unused_at_reset("p", week, NOW, samples=[], windows=[week])
    return got is not None and got["basis"] == "average" and round(got["pct"]) == 53, repr(got)


@case
def a_days_samples_forecast_past_a_day():
    week = window(20, 3 * 86400)
    base = {"plan": "p", "provider": "p", "window": "seven_day", "resets_at": week["resetsAt"]}
    day = [dict(base, ts=NOW - 86000, used=15.0), dict(base, ts=NOW - 600, used=20.0)]
    got = pb.unused_at_reset("p", week, NOW, samples=day, windows=[week])
    return got is not None and got["basis"] == "recent", repr(got)


@case
def a_rate_over_less_than_a_day_forecasts_no_further_than_its_span():
    week = window(20, 5 * 86400)
    base = {"plan": "p", "provider": "p", "window": "seven_day", "resets_at": week["resetsAt"]}
    hour = [dict(base, ts=NOW - 7200, used=10.0), dict(base, ts=NOW - 3600, used=10.4)]
    short = pb.unused_at_reset("p", week, NOW, samples=hour, windows=[week])
    near = window(20, 6.5 * 86400)
    base["resets_at"] = near["resetsAt"]
    day = [dict(base, ts=NOW - 86000, used=10.0), dict(base, ts=NOW - 600, used=15.0)]
    long = pb.unused_at_reset("p", near, NOW, samples=day, windows=[near])
    return short["basis"] == "average" and long["basis"] == "recent", repr((short, long))


@case
def a_full_plan_with_no_samples_has_no_projection_and_ranks_below_a_plan_about_to_lose_quota():
    """0% used with a reset a full week away and no samples: no idle day is observed, so no forecast is made."""
    idle = pb.plan_room("idle", {}, reader({"idle": reading("idle", 1.0, left=1.0)}), NOW)
    losing = {"transport": "losing", "room": 0.7, "unusedAtReset": {"pct": 5.0, "basis": "average", "daysLeft": 1.0}}
    return ("unusedAtReset" not in idle and max([idle, losing], key=pb.pick_key)["transport"] == "losing"
            and pb.pick_key(idle)[1] == 0), repr((idle, pb.pick_key(idle), pb.pick_key(losing)))


def quiet_day(plan_name, window_name="seven_day"):
    """A day of samples, one every 37 minutes, each reading 0% used with its reset a full week after the read: the
    shape the Google plan's start-on-use window logged while idle (2026-12-21)."""
    return [{"plan": plan_name, "provider": plan_name, "window": window_name, "ts": NOW - 86000 + h * 2220,
             "used": 0.0, "resets_at": NOW - 86000 + h * 2220 + WEEK_MIN * 60} for h in range(39)]


def row_on(transport):
    """A current executor row of `transport` in the live registry, so a roster change never breaks a case."""
    return next(m["alias"] for m in DATA["models"] if m["transport"] == transport
                and m.get("lifecycle") == "current" and "executor" in (m.get("roles") or []))


@case
def an_idle_plan_takes_a_job_that_lists_it_over_a_plan_forecast_to_waste_less():
    """12-16 sprune1: anthropic-secondary (86% left, 5.3d) paid while antigravity read 7d 100% left, resets in 7.0d."""
    secondary = reading_at("anthropic-secondary", 14.0, 5.3 / 7)
    agy = reading_at("antigravity", 0.0, 1.0)
    argv, err = plan({"anthropic-secondary": secondary, "antigravity": agy},
                     job(rows={"sonnet": "high", row_on("antigravity"): "high"}), live("anthropic-secondary"),
                     samples=quiet_day("antigravity"))
    return (argv_plan(argv) == "antigravity" and flag(argv, "-m") == row_on("antigravity")
            and "plan antigravity" in err), str(argv)[:200] + err[-400:]


def reading_at(plan_name, used, left):
    """An available reading whose 7d routing window is `used`% spent with `left` of its time to go."""
    got = reading(plan_name, 1.0, left=left)
    got["quota"]["windows"][0]["usedPercent"] = used
    return got


@case
def a_plan_ahead_of_its_pace_never_takes_a_job_over_a_plan_with_more_room():
    """2026-11-11: anthropic at 70% used with 60% of its week to go (room 0.5) took six jobs over
    anthropic-secondary at 23% used with 84% to go (room 0.92), because a slope over samples that spanned a fall
    in its used share called all of anthropic's quota unused."""
    data = live("anthropic", "anthropic-secondary")
    readings = {"anthropic": reading_at("anthropic", 70.0, 361200 / (WEEK_MIN * 60)),
                "anthropic-secondary": reading_at("anthropic-secondary", 23.0, 0.84)}
    reset = NOW + 361200
    # Every tenth real row, 2026-11-10 14:20Z to 2026-11-11 14:20Z: used fell 99 to 55 mid-period, reset time unchanged.
    real = [(1794320583, 76.0), (1794321426, 77.0), (1794322094, 78.0), (1794323299, 78.0), (1794324117, 79.0),
            (1794324777, 81.0), (1794326124, 83.0), (1794327407, 84.0), (1794328446, 85.0),
            (1794329462, 86.0), (1794331332, 88.0), (1794331846, 88.0), (1794332725, 89.0),
            (1794333919, 91.0), (1794335187, 92.0), (1794336019, 93.0), (1794336971, 92.0),
            (1794339413, 94.0), (1794340740, 96.0), (1794341710, 97.0), (1794342550, 96.0),
            (1794343814, 97.0), (1794344974, 97.0), (1794346584, 98.0), (1794347575, 99.0),
            (1794349341, 99.0), (1794350919, 99.0), (1794352118, 55.0), (1794352900, 56.0),
            (1794355481, 57.0), (1794356672, 57.0), (1794362390, 58.0), (1794365153, 59.0),
            (1794369015, 60.0), (1794370642, 61.0), (1794372231, 63.0), (1794373465, 63.0),
            (1794375259, 65.0), (1794380630, 65.0), (1794387938, 66.0), (1794390145, 68.0),
            (1794390510, 68.0), (1794391514, 69.0), (1794402184, 70.0), (1794404604, 71.0),
            (1794406007, 72.0)]
    samples = [{"plan": "anthropic", "provider": "anthropic", "window": "seven_day",
                "ts": NOW - (1794404400 - ts), "used": used, "resets_at": reset} for ts, used in real]
    argv, err = plan(readings, job(alias="sonnet", effort="medium"), data, samples)
    return (argv_plan(argv) == "anthropic-secondary"
            and "plan anthropic-secondary" in err and "unused at reset" not in err), str(argv)[:200] + err[-400:]


def google_live():
    """The live registry with the anthropic plan and every Google bucket available."""
    data = live("anthropic")
    for name in ("antigravity", "antigravity-claude", "antigravity-argon"):
        data["transports"][name].pop("status", None)
    return data


@case
def a_full_login_cap_sends_the_next_job_to_the_plan_that_holds_it():
    """Two jobs already run on the Google login (one on each of two buckets): a job listing the third bucket's row
    goes to the next plan, because the login's cap of two counts every bucket."""
    readings = {"anthropic": reading_at("anthropic", 30.0, 0.6), "antigravity-claude": reading_at("antigravity-claude", 0.0, 1.0)}
    load = {"antigravity": [("x", "high", "author")], "antigravity-argon": [("y", "high", "author")]}
    fresh()
    pb._samples = lambda: quiet_day("antigravity-claude")
    spec = job(rows={"sonnet": "high", row_on("antigravity-claude"): "high"})
    data = google_live()
    route, legal = sf.job_routes(spec, data)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        got = sf.pick_plan("j", route, legal, data, read=reader(readings), job=spec, load=load)
    return got == "anthropic" and "antigravity-claude has no open slot" in err.getvalue(), got + err.getvalue()[-400:]


@case
def three_jobs_of_one_fan_out_put_two_on_the_idle_login_and_the_third_elsewhere():
    fresh()
    pb._samples = lambda: quiet_day("antigravity")
    data = google_live()
    readings = {"anthropic": reading_at("anthropic", 30.0, 0.6), "antigravity": reading_at("antigravity", 0.0, 1.0)}
    saved, pb.read_capacity = pb.read_capacity, reader(readings)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            got = [argv_plan(sf.plan_job(job(label, rows={"sonnet": "high", row_on("antigravity"): "high"}),
                                         data, TMP)[1]) for label in ("a", "b", "c")]
    finally:
        pb.read_capacity = saved
    agy, anth = "antigravity", "anthropic"
    return got == [agy, agy, anth], str(got)


def unmetered_data():
    """A planted registry with one unmetered plan (plan-quota + capacityUnsupported) and one row on it."""
    return {"transports": {"agy": {"costModel": "plan-quota", "capacityUnsupported": {"reason": "no quota reader"}}},
            "models": [{"transport": "agy", "id": "agy/m", "alias": "agy-m", "roles": ["scout"]}]}


UNSUPPORTED = {"schemaVersion": 1, "transport": "agy", "costModel": "plan-quota", "sourceKind": "unsupported",
               "observedAt": "2027-01-15T08:00:00Z", "status": "unsupported", "error": None, "liveFailure": None,
               "quota": None, "balance": None}


@case
def an_unmetered_plan_decides_nothing_so_its_runner_gate_decides():
    fresh()
    data = unmetered_data()
    placed = sf.place_job(["agy"], data, reader({"agy": UNSUPPORTED}), NOW, {}, ())
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            got = sf.pick_plan("j", "agy", ["agy"], data, read=reader({"agy": UNSUPPORTED}))
        except sf.JobError as exc:
            got = "REFUSED: " + str(exc)
    return (placed.blind and got == "agy" and "unreadable" not in err.getvalue()), f"blind={placed.blind} got={got} {err.getvalue()[-300:]}"


def free_route(data=None, **cap):
    """`data` (default: the live registry, anthropic only) with a planted one-slot free route and its row `box-m`."""
    data = copy.deepcopy(data) if data is not None else live("anthropic")
    data["transports"]["box"] = {"costModel": "free", "capacityUnsupported": {"reason": "no account"},
                                 "effortValues": ["low", "high"],
                                 "maxChildren": {"count": 1, "basis": "one GPU"}, **cap}
    data["models"].append({"transport": "box", "id": "box/m", "alias": "box-m", "family": "box", "roles": ["executor"],
                           "lifecycle": "current", "limits": {"contextTokens": 1000000, "maxOutputTokens": 32000},
                           "price": {"cacheHitPer1M": 0.0, "cacheMissPer1M": 0.0, "outputPer1M": 0.0},
                           "effort": {"evidence": "see-ladder"}, "input": ["text"]})
    return data


MIXED = {"sonnet": "medium", "box-m": "high"}


def pick(readings, rows, data, load=None, plans=None, rest=None):
    """(plan or the JobError text, stderr) of one `pick_plan` over planted readings and running jobs `load`."""
    fresh()
    err = io.StringIO()
    spec = job(rows=rows)
    route, legal = sf.job_routes(spec, data)
    with contextlib.redirect_stderr(err):
        try:
            got = sf.pick_plan("j", route, plans or legal, data, read=reader(readings), job=spec, load=load or {},
                               rest=rest)
        except sf.JobError as exc:
            got = "REFUSED: " + str(exc)
    return got, err.getvalue()


@case
def a_mixed_job_runs_on_the_free_route_while_its_slot_is_open():
    argv, err = plan({"anthropic": reading("anthropic", 1.6, "Surplus")}, job(rows=MIXED), free_route())
    return (flag(argv, "-m") == "box-m" and flag(argv, "-e") == "high" and argv_plan(argv) == "box"
            and "plan box, row box-m (high) (free: no quota, no charge; 1 job at a time (one GPU)" in err
            and "unreadable" not in err), str(argv)[:200] + err[-500:]


@case
def a_taken_slot_sends_a_mixed_job_to_the_plan_that_holds_it():
    rest = []
    got, err = pick({"anthropic": reading("anthropic", 0.8)}, MIXED, free_route(), {"box": [("box/m", "high", "arm")]},
                    rest=rest)
    return (got == "anthropic" and "box has no open slot: 1 job on it, 1 job at a time" in err
            and rest == []), str(rest) + err[-500:]


@case
def two_mixed_jobs_of_one_fan_out_take_one_slot():
    fresh()
    data = free_route()
    saved, pb.read_capacity = pb.read_capacity, reader({"anthropic": reading("anthropic", 0.8)})
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            got = [flag(sf.plan_job(job(label, rows=MIXED), data, TMP)[1], "-m") for label in ("a", "b")]
    finally:
        pb.read_capacity = saved
    return got == ["box-m", "sonnet"], str(got)


@case
def a_free_only_job_queues_on_a_taken_slot():
    got, err = pick({}, {"box-m": "high"}, free_route(), {"box": [("box/m", "high", "arm")]})
    refused = sf.admission_refusal([job(alias="box-m", effort="high")], free_route(), read=reader({}), now=NOW,
                                   load={"box": [("box/m", "high", "arm")]})
    return got == "box" and "waits for the slot" in err and refused is None, str(refused) + err[-400:]


@case
def a_mixed_job_queues_on_a_taken_slot_when_no_plan_has_room():
    readings = {"anthropic": dict(reading("anthropic", 0.0), status="exhausted")}
    got, err = pick(readings, MIXED, free_route(), {"box": [("box/m", "high", "arm")]})
    return got == "box", got + err[-400:]


@case
def a_free_route_with_no_cap_always_has_room():
    data = free_route()
    data["transports"]["box"].pop("maxChildren")
    got, err = pick({"anthropic": reading("anthropic", 0.8)}, MIXED, data, {"box": [("box/m", "high", "arm")] * 9})
    return got == "box", got + err[-300:]


@case
def a_named_plan_still_overrides_the_free_route():
    argv, err = plan({"anthropic": reading("anthropic", 0.8)}, job(rows=MIXED, plan="anthropic"), free_route())
    return flag(argv, "-m") == "sonnet", str(argv)[:200] + err[-300:]


@case
def a_free_placement_never_reads_a_meter_or_warns_that_capacity_is_unreadable():
    seen = []

    def read(name, _data=None, **_kw):
        seen.append(name)
        return None
    fresh()
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        sf.pick_plan("j", "box", ["box"], free_route(), read=read, job=job(alias="box-m", effort="high"), load={})
    return "box" not in seen and "cannot be read" not in err.getvalue(), str(seen) + err.getvalue()


@case
def each_capped_free_route_in_the_live_registry_takes_a_job_while_a_slot_is_open():
    """The live registry's own free rows, whichever they are: an open slot takes the job over a plan with room,
    and a full one leaves it to the plan."""
    data = live("anthropic")
    transports = data["transports"]
    rows = [model for model in data["models"] if model.get("lifecycle") == "current"
            and transports[model["transport"]].get("costModel") == "free"
            and transports[model["transport"]].get("maxChildren")
            and (transports[model["transport"]].get("status") or {}).get("state") != "unavailable"]
    if not rows:
        return True, "the live registry declares no capped free route"
    wrong = []
    for model in rows:
        transport = model["transport"]
        efforts = transports[transport].get("effortValues") or ["high"]
        offer = {"sonnet": "high", model["alias"]: "high" if "high" in efforts else efforts[0]}
        full = {transport: [(transport + "/x", "high", "arm")] * transports[transport]["maxChildren"]["count"]}
        room = {"anthropic": reading("anthropic", 1.6, "Surplus")}
        got, err = pick(room, offer, data)
        busy, _ = pick(room, offer, data, full)
        if (got, busy) != (transport, "anthropic"):
            wrong.append("%s: %s %s %s" % (model["alias"], got, busy, err[-200:]))
    return not wrong, "; ".join(wrong)


@case
def a_row_that_charges_per_token_runs_on_the_same_models_plan_while_one_has_room():
    data = live("anthropic")
    readings = {"go": reading("go", 1.1, "Surplus"), "anthropic": reading("anthropic", 0.8)}
    one = plan(readings, sf.with_plan_rows(job(alias="flash", effort="max"), data), data)[0]
    many = plan(readings, sf.with_plan_rows(job(rows={"flash": "max", "sonnet": "high"}), data), data)[0]
    kept = [job(alias="flash", effort="max", plan="deepseek"), job(alias="flash", effort="max", pick="owner"),
            job(alias="sonnet", effort="high")]
    return (argv_plan(one) == "go" and flag(one, "-m") == "go-deepseek-flash" and flag(one, "-e") == "max"
            and argv_plan(many) == "go"
            and [sf.with_plan_rows(j, data) for j in kept] == kept), str((one, many))[:600]


failed = []
for name, fn in CASES:
    try:
        got = fn()
        ok, detail = got if isinstance(got, tuple) else (bool(got), "")
    except Exception as exc:  # a crash is a failure, never a pass
        ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "   [%s]" % str(detail)[:400]))
    if not ok:
        failed.append(name)
print("%d/%d passed" % (len(CASES) - len(failed), len(CASES)))
sys.exit(1 if failed else 0)
