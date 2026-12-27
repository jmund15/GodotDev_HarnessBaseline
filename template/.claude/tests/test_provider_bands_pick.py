#!/usr/bin/env python3
"""Proof for `provider_bands.room` and `provider_bands.pick`: the currency pick ranks plan windows by room.

Room is the share of a window's allowance left over the share of its time left. Every case plants
the registry rows (a dict, never the live registry) and the capacity readings (a reader function),
so no case depends on this machine's quota, and an empty home folder stands in for the
machine's, so none depends on the plan its owner wants first. The CLI case plants a fresh capacity cache for the
live registry's plan-quota transports and runs `provider_bands.py pick executor` as a process.
A Console credit plan (S5) is one more plan-quota window: its `credit_cycle` window takes the room
formula unchanged, and its dollars travel in `quota.credits`.

    python3 .claude/tests/test_provider_bands_pick.py
"""
import atexit
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from _display_words import banned_in

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "provider_bands.py")
HOME = tempfile.mkdtemp(prefix="pb_pick_home_")
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
os.environ.update(HOME=HOME, USERPROFILE=HOME)
spec = importlib.util.spec_from_file_location("pb_pick", TOOL)
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)

NOW = 1_800_000_000.0
WEEK_MIN = 7 * 24 * 60


def reading(transport, used, left, window="seven_day", minutes=WEEK_MIN, status="available",
            cost="plan-quota"):
    """A normalized reading whose routing window has `used`% spent and `left` of its time to go."""
    win = {"name": window, "usedPercent": used, "resetsAt": NOW + left * minutes * 60,
           "windowDurationMins": minutes, "pressure": 1.0, "band": "Hot"}
    return {"schemaVersion": 1, "transport": transport, "costModel": cost, "sourceKind": "live",
            "observedAt": "2027-01-15T08:00:00Z", "status": status,
            "quota": {"windows": [win], "routingWindow": window, "bindingWindow": window,
                      "routingBand": "Hot", "dispatchBand": "Hot"}}


def registry(plans, pay=("paid",), tier="executor"):
    """Plan-quota transports `plans` and marginal-usd transports `pay`, one `tier` row each."""
    transports = {n: {"costModel": "plan-quota"} for n in plans}
    transports.update({n: {"costModel": "marginal-usd"} for n in pay})
    models = [{"transport": n, "id": n + "-model-1", "alias": n + "-m", "roles": [tier]}
              for n in list(plans) + list(pay)]
    return {"transports": transports, "models": models}


def reader(readings):
    def read(transport, _data=None):
        value = readings.get(transport)
        if isinstance(value, Exception):
            raise value
        return value
    return read


def main():
    cases = []
    reasons = []
    real_pick = pb.pick

    def recorded_pick(*args, **kwargs):
        got = real_pick(*args, **kwargs)
        reasons.append(got["reason"])
        return got

    pb.pick = recorded_pick
    saved_samples = getattr(pb, "_samples", None)
    if saved_samples is not None:
        pb._samples = lambda: []  # planted readings only: the live samples file never decides a case

    def case(name, ok, detail=""):
        cases.append((name, bool(ok), detail))

    has_pick = hasattr(pb, "pick") and hasattr(pb, "room")
    case("provider_bands exposes room and pick", has_pick)
    if not has_pick:
        return report(cases)

    # D1: today's readings (2026-09-28): Anthropic 22% used 6.1d left, Go 30% 6.3d, Codex 77% 5.1d.
    today = {"anthropic": reading("anthropic", 22, 6.1 / 7),
             "go": reading("go", 30, 6.3 / 7),
             "codex": reading("codex", 77, 5.1 / 7)}
    data = registry(["anthropic", "go", "codex"], pay=("deepseek",))
    got = pb.pick("executor", "anthropic", data=data, read=reader(today), now=NOW)
    rooms = {r["transport"]: r.get("room") for r in got.get("ranked") or []}
    case("today's readings pick anthropic at room 0.90",
         got.get("transport") == "anthropic" and round(got.get("room") or 0, 2) == 0.90, repr(got))
    case("go ranks second at 0.78 and codex last near 0.31",
         [r["transport"] for r in got["ranked"]] == ["anthropic", "go", "codex"]
         and round(rooms["go"], 2) == 0.78 and 0.30 <= rooms["codex"] <= 0.32, repr(rooms))
    case("the reason is one checkable line in rank order",
         got.get("reason", "").startswith("anthropic: 7d Hot: 22% used, resets in 6d 2h")
         and " | go: 7d Hot: 30% used, resets in 6d 7h" in got["reason"]
         and " | codex: 7d Hot: 77% used, resets in 5d 2h" in got["reason"]
         and not banned_in(got["reason"])
         and "\n" not in got.get("reason", ""), repr(got.get("reason")))
    case("a plan pick leaves no pay options", got.get("payOptions") == [], repr(got.get("payOptions")))

    # A reading that names its plan size shows it in the reason, so two plans of one route differ.
    sized = {"anthropic": dict(reading("anthropic", 22, 6.1 / 7), planType="max_20x"),
             "second": dict(reading("second", 30, 6.1 / 7), planType="max_5x")}
    got = pb.pick("executor", "anthropic", data=registry(["anthropic", "second"]), read=reader(sized), now=NOW)
    case("the reason names each plan's size when its reading carries planType",
         "anthropic (max_20x): 7d Hot: 22% used" in got["reason"]
         and "second (max_5x): 7d Hot: 30% used, resets in 6d 2h" in got["reason"],
         repr(got.get("reason")))

    odd = {"anthropic": reading("anthropic", 22, 6.1 / 7)}
    odd["anthropic"]["quota"]["windows"][0]["band"] = "Mystery"
    try:
        shown = pb.display_windows(odd["anthropic"], NOW)
    except Exception as exc:  # noqa: BLE001
        shown = repr(exc)
    case("a cached band the ladder does not know sorts without raising", isinstance(shown, list) and shown, repr(shown))
    spent_w = {"band": "Hot", "resetsAt": NOW + 3600}
    case("reset_clause names a Hot window's reset and nothing for a cooler one",
         hasattr(pb, "reset_clause") and pb.reset_clause(spent_w, NOW).startswith("resets ")
         and pb.reset_clause(dict(spent_w, band="Surplus"), NOW) is None
         and pb.reset_clause({"band": "Hot"}, NOW) is None, repr(getattr(pb, "reset_clause", None)))

    # D1: an early burst is not punished; room reads what is left against the time left.
    burst = {"burst": reading("burst", 20, 0.95), "ahead": reading("ahead", 80, 0.40)}
    got = pb.pick("executor", None, data=registry(["burst", "ahead"]), read=reader(burst), now=NOW)
    case("an early burst (20% used, 95% left) outranks a plan with 20% left and 40% of its window",
         got.get("transport") == "burst" and round(got.get("room"), 2) == 0.84
         and round(next(r["room"] for r in got["ranked"] if r["transport"] == "ahead"), 2) == 0.5, repr(got))

    # D2.2: exhausted and unreadable plans drop out, named with why; unreadable is never roomy.
    mixed = {"full": reading("full", 100, 0.5), "spent": reading("spent", 60, 0.5, status="exhausted"),
             "blind": None, "broken": RuntimeError("probe failed"), "ok": reading("ok", 50, 0.5)}
    got = pb.pick("executor", None, data=registry(list(mixed)), read=reader(mixed), now=NOW)
    why = {r["transport"]: r.get("why") for r in got["ranked"] if r.get("room") is None}
    case("only the readable plan with allowance left is picked", got.get("transport") == "ok", repr(got))
    case("a 100%-used window and an exhausted status drop as exhausted",
         "exhausted" in str(why.get("full")) and "exhausted" in str(why.get("spent")), repr(why))
    case("a missing reading lands in warming and a raising reader drops as unreadable",
         "warming" in str(why.get("blind")) and "unreadable" in str(why.get("broken")), repr(why))
    case("dropped plans are named in the reason", all(n in got["reason"] for n in ("full", "blind")),
         got["reason"])
    rate_limited = {"status": "rate-limited", "sourceKind": "live", "quota": None, "balance": None,
                    "error": {"kind": "rate-limit", "message": "rate limited until 12:00Z"}}
    row = pb.plan_room("plan", registry(["plan"]), reader({"plan": rate_limited}), NOW)
    case("a rate-limited plan row reads unreadable with its rate-limit reason",
         row.get("room") is None and str(row.get("why", "")).startswith("unreadable")
         and "rate limited until 12:00Z" in str(row.get("why", "")), str(row))
    case("a spent window keeps its plain figures in the human reason",
         "full: 7d Exhausted: 100% used, resets in 3d 12h" in got["reason"], got["reason"])
    case("pick reasons contain no retired display dialect and each plan has one entry",
         not banned_in(got["reason"])
         and got["reason"].count("full: 7d Exhausted:") == 1, got["reason"])
    named = [pb.window_figures({"name": "thirty_day", "windowDurationMins": 43200, "usedPercent": 65,
                                "band": "On pace", "resetsAt": NOW + 100 * 60}, now=NOW),
             pb.window_figures({"name": "five_hour", "usedPercent": 82, "band": "Hot",
                                "resetsAt": NOW + 206 * 60}, now=NOW)]
    case("a window is named by its length and reads its own band, used share and reset time",
         named == ["30d On pace: 65% used, resets in 1h 40m", "5h Hot: 82% used, resets in 3h 26m"],
         repr(named))

    # A reset more than a day out carries its date: "resets 19:26Z" on a 30d window read as today.
    soon, far = NOW + 3 * 3600, NOW + 20 * 86400
    stamps = [pb.reset_text(soon, NOW), pb.reset_text(far, NOW)]
    case("a reset within a day reads HH:MMZ; one further out carries its date",
         stamps == [time.strftime("%H:%MZ", time.gmtime(soon)), time.strftime("%b %d %H:%MZ", time.gmtime(far))],
         repr(stamps))
    hot = pb.window_figures({"name": "thirty_day", "windowDurationMins": 43200, "usedPercent": 65,
                             "band": "Hot", "resetsAt": far}, now=NOW)
    case("a Hot window's far reset reads its time in days",
         hot == "30d Hot: 65% used, resets in 20d", hot)

    # D2 / C2: a plan with its own window name ranks with no code change.
    four = dict(today, fortnight=reading("fortnight", 10, 0.9, window="fortnight", minutes=2 * WEEK_MIN))
    got = pb.pick("executor", "anthropic", data=registry(list(four), pay=()), read=reader(four), now=NOW)
    case("a fourth plan whose routing window is named `fortnight` ranks by its own room",
         got.get("transport") == "fortnight" and round(got.get("room"), 2) == 1.0, repr(got.get("reason")))

    # D2.1: the ladder decides fitness; a plan with no row claiming the tier is no candidate.
    fit = registry(["anthropic"], pay=("deepseek",))
    fit["transports"]["idle"] = {"costModel": "plan-quota"}
    fit["models"].append({"transport": "idle", "id": "idle-1", "alias": "idle-m", "roles": ["scout"]})
    got = pb.pick("executor", "anthropic", data=fit,
                  read=reader({"anthropic": reading("anthropic", 90, 0.9), "idle": reading("idle", 0, 0.9)}),
                  now=NOW)
    case("a plan with no row serving the tier is not ranked",
         [r["transport"] for r in got["ranked"]] == ["anthropic"], repr(got["ranked"]))

    # D2.4: no plan left -> pay options, transport null.
    got = pb.pick("executor", "anthropic", data=registry(["anthropic"], pay=("deepseek",)),
                  read=reader({"anthropic": reading("anthropic", 100, 0.5)}), now=NOW)
    case("with no plan left the pick names the fit marginal-usd rows and no transport",
         got.get("transport") is None and [p.get("alias") for p in got.get("payOptions") or []] == ["deepseek-m"],
         repr(got))

    # D2.3: the session's own plan is a candidate like any other, and wins a tie.
    tie = {"a": reading("a", 50, 0.5), "b": reading("b", 50, 0.5)}
    got = pb.pick("executor", "b", data=registry(["a", "b"]), read=reader(tie), now=NOW)
    case("equal rooms rank the session's own plan first", got.get("transport") == "b", repr(got["ranked"]))

    # A list of tiers takes the union of their fit rows (a job whose shape implies no tier).
    multi = registry(["x"], pay=())
    multi["transports"]["y"] = {"costModel": "plan-quota"}
    multi["models"].append({"transport": "y", "id": "y-1", "alias": "y-m", "roles": ["fanout"]})
    got = pb.pick(["executor", "fanout"], None, data=multi,
                  read=reader({"x": reading("x", 50, 0.5), "y": reading("y", 10, 0.5)}), now=NOW)
    case("a tier list ranks every plan serving any of them", got.get("transport") == "y", repr(got))

    # D1: room itself, on the window fields a probe emits.
    win = {"usedPercent": 22, "resetsAt": NOW + 6.1 * 86400, "windowDurationMins": WEEK_MIN}
    case("room reads (100 - used) / (100 x fraction left)", round(pb.room(win, NOW), 2) == 0.90,
         repr(pb.room(win, NOW)))
    case("a window with no length has no room",
         pb.room({"usedPercent": 10, "resetsAt": NOW + 3600}, NOW) is None)
    case("a window whose reset has passed has no room (the reading predates the reset)",
         pb.room({"usedPercent": 10, "resetsAt": NOW - 60, "windowDurationMins": 300}, NOW) is None)

    spent_reset = getattr(pb, "spent_reset", None)
    both = reading("p", 100, 0.5)
    both["quota"]["windows"].append({"name": "five_hour", "usedPercent": 100, "resetsAt": NOW + 7200,
                                     "windowDurationMins": 300})
    live = reading("p", 40, 0.5)
    case("spent_reset is the latest reset among the windows that are 100% used, else None",
         callable(spent_reset) and spent_reset(both) == both["quota"]["windows"][0]["resetsAt"]
         and spent_reset(live) is None and spent_reset(None) is None and spent_reset({}) is None)

    # The projection: the share of the routing window's allowance the plan's recent rate leaves at its
    # reset. An even-pace figure hides a plan that was busy early and idles now, so recent use decides.
    projection = getattr(pb, "unused_at_reset", None)
    case("provider_bands exposes unused_at_reset and retires spare",
         callable(projection) and not hasattr(pb, "spare"))
    if callable(projection):
        week = {"name": "seven_day", "usedPercent": 20, "resetsAt": NOW + 2 * 86400,
                "windowDurationMins": WEEK_MIN}
        avg = projection("anthropic", week, NOW, samples=[])
        case("with no samples or shorter window the projection continues the window's average pace",
             avg and avg["basis"] == "average" and round(avg["pct"], 1) == 72.0
             and round(avg["daysLeft"], 2) == 2.0 and "from" not in avg, repr(avg))
        base = {"plan": "anthropic", "provider": "anthropic", "window": "seven_day",
                "resets_at": week["resetsAt"]}
        # A rate forecasts no further than the span it was measured over: recent samples decide only
        # while their span covers the time left, so the recent cases sit half a day before the reset.
        late = dict(week, resetsAt=NOW + 43200)
        late_base = dict(base, resets_at=late["resetsAt"])
        recent = [dict(late_base, ts=NOW - 86000, used=10.0), dict(late_base, ts=NOW - 600, used=15.0)]
        got_recent = projection("anthropic", late, NOW, samples=recent)
        case("two samples a day apart project the plan's own recent rate when they span the time left",
             got_recent and got_recent["basis"] == "recent" and round(got_recent["pct"], 1) == 77.5,
             repr(got_recent))
        hour = [dict(base, ts=NOW - 7200, used=10.0), dict(base, ts=NOW - 3600, used=10.4)]
        case("samples an hour apart do not forecast two days: the window's average decides",
             projection("anthropic", week, NOW, samples=hour)["basis"] == "average",
             repr(projection("anthropic", week, NOW, samples=hour)))
        # Two writers read one plan (the statusline capture and the capacity probe) and round apart, so
        # used dips a point between them inside one reset period.
        jitter = [dict(late_base, ts=NOW - h * 3600, used=u)
                  for h, u in ((20, 16.0), (10, 17.0), (2, 19.0), (1.9, 18.0), (1, 19.0), (0.9, 18.0))]
        got_jitter = projection("anthropic", late, NOW, samples=jitter)
        case("a one-point dip between two writers of one plan keeps the recent rate",
             got_jitter and got_jitter["basis"] == "recent" and 0 < got_jitter["pct"] < 81,
             repr(got_jitter))
        falling = [dict(late_base, ts=NOW - 86000, used=12.0), dict(late_base, ts=NOW - 600, used=11.0)]
        case("a used share that only falls in one reset period projects no draw",
             round(projection("anthropic", late, NOW, samples=falling)["pct"], 1) == 80.0,
             repr(projection("anthropic", late, NOW, samples=falling)))
        near = [dict(base, ts=NOW - 1800, used=10.0), dict(base, ts=NOW - 1700, used=10.4)]
        case("two samples less than an hour apart cannot state a rate",
             projection("anthropic", week, NOW, samples=near)["basis"] == "average",
             repr(projection("anthropic", week, NOW, samples=near)))
        stale = [dict(base, ts=NOW - 30 * 3600, used=10.0), dict(base, ts=NOW - 29 * 3600, used=60.0)]
        case("samples older than a day are not recent",
             projection("anthropic", week, NOW, samples=stale)["basis"] == "average",
             repr(projection("anthropic", week, NOW, samples=stale)))
        other = [dict(base, ts=NOW - 7200, used=10.0, resets_at=week["resetsAt"] + 86400),
                 dict(base, ts=NOW - 3600, used=10.4, resets_at=week["resetsAt"] + 86400)]
        case("samples from another reset period are not this window's",
             projection("anthropic", week, NOW, samples=other)["basis"] == "average",
             repr(projection("anthropic", week, NOW, samples=other)))
        stranger = [dict(base, plan="anthropic-secondary", ts=NOW - 7200, used=10.0),
                    dict(base, plan="anthropic-secondary", ts=NOW - 3600, used=10.4)]
        case("another plan's own samples never project this plan",
             projection("anthropic", week, NOW, samples=stranger)["basis"] == "average",
             repr(projection("anthropic", week, NOW, samples=stranger)))
        month = {"name": "thirty_day", "usedPercent": 50, "resetsAt": NOW + 12 * 86400,
                 "windowDurationMins": 30 * 1440}
        short = {"name": "seven_day", "usedPercent": 2, "resetsAt": NOW + 2 * 86400,
                 "windowDurationMins": WEEK_MIN}
        five = {"name": "five_hour", "usedPercent": 1, "resetsAt": NOW + 3600,
                "windowDurationMins": 300}
        bound = projection("go", month, NOW, samples=[], windows=[month, short])
        case("a shorter window's used share bounds the longer window's recent rate",
             bound and bound["basis"] == "bound" and round(bound["pct"], 1) == 45.2
             and bound.get("from") == "7d", repr(bound))
        # A shorter window caps the rate from above, so it replaces the window's own average only when
        # lower: a 5h burst stretched over days read a Surplus week as fully spent.
        surplus = {"name": "seven_day", "usedPercent": 31, "resetsAt": NOW + 3.4 * 86400,
                   "windowDurationMins": WEEK_MIN}
        burst = {"name": "five_hour", "usedPercent": 15, "resetsAt": NOW + 1.5 * 3600,
                 "windowDurationMins": 300}
        capped = projection("anthropic-secondary", surplus, NOW, samples=[], windows=[surplus, burst])
        case("a short burst above the window's own average leaves the average in charge",
             capped and capped["basis"] == "average" and round(capped["pct"]) == 40, repr(capped))
        widest = projection("go", month, NOW, samples=[], windows=[month, five, short])
        case("the closest shorter window bounds, not the shortest",
             round(widest["pct"], 1) == 45.2 and widest.get("from") == "7d", repr(widest))
        capacity_go = {"status": "available", "quota": {"routingWindow": "thirty_day",
                                                        "windows": [month, short]}}
        entry = pb.plan_entry("go", capacity_go, NOW)
        case("the plan entry appends the unused share, with its reset, to its routing window's figures",
             entry.startswith("go: 30d Surplus: 50% used, resets in 12d, "
                              "~45% on course to go unused at its reset in 12.0d")
         and "; 7d Surplus: 2% used, resets in 2d" in entry,
             entry)
        tight = {"name": "seven_day", "usedPercent": 99, "resetsAt": NOW + 3600,
                 "windowDurationMins": WEEK_MIN}
        capacity_tight = {"status": "available", "quota": {"routingWindow": "seven_day",
                                                           "windows": [tight]}}
        def entry_with(samples):
            saved = pb._samples
            pb._samples = lambda: samples
            try:
                return pb.plan_entry("anthropic", {"status": "available", "quota": {
                    "routingWindow": "seven_day", "windows": [late]}}, NOW)
            finally:
                pb._samples = saved

        case("the entry states the forecast with its share and reset, never an internal basis word",
             "~" in entry_with(recent) and "unused at its reset" in entry_with(recent)
             and "recent use" not in entry_with(recent), entry_with(recent))
        none = pb.plan_entry("x", capacity_tight, NOW)
        case("a projection under one percent adds no clause",
             "goes unused" not in none and "unused at" not in none, none)
        slow = {"transport": "slow", "room": 3.0,
                "unusedAtReset": {"pct": 40, "basis": "recent", "daysLeft": 5}}
        earlier = {"transport": "earlier", "room": 2.0,
                   "unusedAtReset": {"pct": 20, "basis": "recent", "daysLeft": 2}}
        even = {"transport": "even", "room": 9.0,
                "unusedAtReset": {"pct": 0.4, "basis": "average", "daysLeft": 1}}
        case("among plans whose quota will expire, the larger forecast unused share ranks first, not the earliest reset",
             max([slow, earlier, even], key=pb.pick_key)["transport"] == "slow",
             repr([pb.pick_key(r) for r in (slow, earlier, even)]))
        primary = {"transport": "anthropic", "room": 1.21,
                   "unusedAtReset": {"pct": 18, "basis": "recent", "daysLeft": 3.2}}
        secondary = {"transport": "anthropic-secondary", "room": 1.35,
                     "unusedAtReset": {"pct": 91, "basis": "average", "daysLeft": 4.9}}
        case("a plan with most of its week unspent outranks a thinner margin that resets sooner",
             max([primary, secondary], key=pb.pick_key)["transport"] == "anthropic-secondary",
             repr([pb.pick_key(r) for r in (primary, secondary)]))
        near = {"transport": "near", "room": 8.4,
                "unusedAtReset": {"pct": 10, "basis": "recent", "daysLeft": 0.08}}
        case("a plan forecast to waste most of its week outranks a near reset that wastes a small share, whatever its room",
             max([near, secondary], key=pb.pick_key)["transport"] == "anthropic-secondary",
             repr([pb.pick_key(r) for r in (near, secondary)]))
        twin = dict(secondary, transport="twin", room=1.9)
        case("between equal forecast shares the plan with more room pays",
             max([secondary, twin], key=pb.pick_key)["transport"] == "twin",
             repr([pb.pick_key(r) for r in (secondary, twin)]))
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, USERPROFILE=home, HOME=home)
            os.makedirs(os.path.join(home, ".claude"))
            path = os.path.join(home, ".claude", "plan_first.json")
            cli = lambda *args: subprocess.run([sys.executable, TOOL, "first", *args], capture_output=True, text=True,
                                               encoding="utf-8", env=env)
            refused = [cli("anthropic", "--until", "2020-01-01T00:00Z"), cli("anthropic", "--until", "2099-01-01"),
                       cli("no-such-plan", "--until", "2099-06-01T00:00Z")]
            case("first refuses a past end, an end with no zone and an unknown plan, and writes nothing",
                 all(r.returncode == 2 for r in refused) and not os.path.exists(path), repr(refused))
            set_it = cli("anthropic", "--until", "2099-06-01T00:00Z")
            real, pb.plan_first_path = pb.plan_first_path, lambda: path
            try:
                case("the plan the owner wants first pays ahead of any forecast, while a free route stays ahead of other plans",
                     set_it.returncode == 0 and max([primary, secondary], key=pb.pick_key)["transport"] == "anthropic"
                     and pb.pick("executor", None, registry(["anthropic", "anthropic-secondary"]),
                                 lambda t, d: reading(t, 95 if t == "anthropic" else 5, 0.5), NOW)["transport"] == "anthropic",
                     set_it.stdout + set_it.stderr)
                case("its plan line says so with the end, and no other plan's does",
                     "wants jobs here first until 2099" in pb.plan_entry("anthropic", capacity_tight, NOW)
                     and "first until" not in pb.plan_entry("anthropic-secondary", capacity_tight, NOW),
                     pb.plan_entry("anthropic", capacity_tight, NOW))
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({"plan": "anthropic", "until": NOW - 1}, fh)
                case("past its end the order is the forecast's again", pb.plan_first(NOW) is None
                     and max([dict(primary), secondary], key=lambda r: pb.pick_key(r, NOW))["transport"] == "anthropic-secondary")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("{not json")
                case("an unreadable wish is no wish", pb.plan_first(NOW) is None)
            finally:
                pb.plan_first_path = real
            cleared = cli("--clear")
            case("--clear removes it", cleared.returncode == 0 and not os.path.exists(path), cleared.stderr)
        idle_row = {"transport": "antigravity", "room": 1.0,
                    "unusedAtReset": {"pct": 100.0, "basis": "idle", "daysLeft": 7.0}}
        case("an idle plan (all of its allowance forecast unused) outranks a plan forecast to waste less",
             max([secondary, primary, idle_row], key=pb.pick_key)["transport"] == "antigravity",
             repr([pb.pick_key(r) for r in (secondary, primary, idle_row)]))
        no_forecast = {"transport": "ahead", "room": 1.8}
        forecast = {"transport": "behind", "room": 1.1,
                    "unusedAtReset": {"pct": 5, "basis": "recent", "daysLeft": 3}}
        case("a plan forecast to leave quota unused still outranks one with none, whatever its room",
             max([no_forecast, forecast], key=pb.pick_key)["transport"] == "behind",
             repr([pb.pick_key(r) for r in (no_forecast, forecast)]))
        paced = {"transport": "paced", "room": 0.6, "unusedAtReset": {"pct": 0.0, "basis": "pace", "daysLeft": 4}}
        case("a plan ahead of its pace never joins the forecast group",
             pb.pick_key(paced)[:2] == pb.pick_key({"transport": "x", "room": 0.6})[:2]
             and max([paced, forecast], key=pb.pick_key)["transport"] == "behind",
             repr([pb.pick_key(r) for r in (paced, forecast)]))
        real_facts = pb.facts
        pb.facts = lambda *a, **k: {"tiers": ["executor"],
                                    "plans": [dict(no_forecast), dict(primary), dict(secondary), dict(idle_row)],
                                    "payOptions": [], "capacities": {}}
        try:
            order = pb.pick("executor", "anthropic", now=NOW)
        finally:
            pb.facts = real_facts
        case("pick ranks the idle plan, then the forecast plans by share, then the rest by room",
             [r["transport"] for r in order["ranked"]]
             == ["antigravity", "anthropic-secondary", "anthropic", "ahead"], repr(order["ranked"]))
        pb.facts = lambda *a, **k: {"tiers": ["executor"], "plans": [dict(no_forecast), dict(forecast)],
                                    "payOptions": [], "capacities": {}}
        try:
            both = pb.pick("executor", "ahead", now=NOW)
        finally:
            pb.facts = real_facts
        case("pick names the same payer as pick_key: the forecast tier outranks room, even for the session plan",
             both["transport"] == "behind" and [r["transport"] for r in both["ranked"]] == ["behind", "ahead"],
             repr(both["ranked"]))
        plain = [{"transport": "a", "room": 1.2}, {"transport": "b", "room": 1.8}]
        case("with no projection, rank_room decides as before",
             max(plain, key=pb.pick_key)["transport"] == "b", repr(plain))
        case("pick_key ranks fitting plans only: it takes no placed count and has no overdrawn tier",
             "placed" not in inspect.signature(pb.pick_key).parameters
             and pb.pick_key({"transport": "x", "headroom": 1.0, "room": 9.0})[:2] == (1, 0),
             repr(inspect.signature(pb.pick_key)))

    # A short window binds the pick: a plan with weekly room but a nearly spent 5-hour window
    # cannot carry a job that starts now (observed: 83% of the 5-hour window used, 46% of its time left).
    five = 5 * 60

    def with_short(row, used, left):
        row["quota"]["windows"].append({"name": "five_hour", "usedPercent": used,
                                        "resetsAt": NOW + left * five * 60, "windowDurationMins": five})
        return row

    tight = {"secondary": with_short(reading("secondary", 32, 0.6), 83, 0.46),
             "codex": reading("codex", 40, 0.59)}   # weekly room 1.02, below the secondary's 1.13
    tight["secondary"]["quota"]["windows"][0]["band"] = "Surplus"
    got = pb.pick("executor", "anthropic", data=registry(["secondary", "codex"]), read=reader(tight), now=NOW)
    sec = next((r for r in got.get("ranked") or [] if r["transport"] == "secondary"), {})
    case("a nearly spent 5-hour window keeps its plan's weekly rank",
         got.get("transport") == "secondary" and sec.get("binding") is None
         and round(sec.get("room") or 0, 2) == 1.13, repr(got))
    case("the weekly room stays the plan's room, so the ahead-of-pace share still reads the weekly window",
         round(sec.get("room") or 0, 2) == 1.13, repr(sec))
    case("the pick's reason still shows the 5-hour window's figures, though it no longer binds",
         "5h Hot: 83% used, resets in 2h 18m" in (got.get("reason") or ""), got.get("reason"))
    full = {"secondary": with_short(reading("secondary", 32, 0.6), 100, 0.3),
            "codex": reading("codex", 90, 0.59)}
    got = pb.pick("executor", "anthropic", data=registry(["secondary", "codex"]), read=reader(full), now=NOW)
    sec = next((r for r in got.get("ranked") or [] if r["transport"] == "secondary"), {})
    case("a spent 5-hour window drops its plan as exhausted",
         got.get("transport") == "codex" and sec.get("room") is None and "five_hour" in (sec.get("why") or ""),
         repr(got))

    credited = {'secondary': with_short(reading('secondary', 32, 0.6), 100, 0.3),
                'codex': reading('codex', 90, 0.59)}
    credited['secondary']['quota']['credits'] = {'unlimited': True}
    try:
        got = pb.pick('executor', None, data=registry(list(credited)), read=reader(credited), now=NOW)
        sec = next(r for r in got['ranked'] if r['transport'] == 'secondary')
        ok = sec.get('room') is not None and 'bindingRoom' not in sec and sec.get('binding') is None
        detail = repr(got)
    except Exception as exc:
        ok, detail = False, repr(exc)
    case('a zero-room short window with credits does not demote the plan', ok, detail)

    # A short window at or above even pace constrains nothing (observed 2026-10-05: a dormant
    # five_hour window held a plan with 32% weekly left and 0.39d to reset below codex at 1.29).
    def with_dormant(row):
        row["quota"]["windows"].append({"name": "five_hour", "usedPercent": 0, "windowDurationMins": five})
        return row

    # The comparator is forecast to waste less of its week (room 1.02, ~2% unused) than the near-reset plan (~28%),
    # so the near-reset plan wins only while its short window demotes neither its forecast nor its room.
    for label, short in (("dormant", with_dormant), ("exactly even", lambda r: with_short(r, 50, 0.5))):
        expiring = {"secondary": short(reading("secondary", 68, 32 / 568)), "codex": reading("codex", 40, 0.59)}
        got = pb.pick("executor", "anthropic", data=registry(["secondary", "codex"]), read=reader(expiring), now=NOW)
        sec = next((r for r in got.get("ranked") or [] if r["transport"] == "secondary"), {})
        case("a plan at room 5.68 with a %s 5-hour window outranks a plan forecast to waste less" % label,
             got.get("transport") == "secondary" and round(got.get("room") or 0, 2) == 5.68
             and sec.get("binding") is None, repr(got))
    below = {"secondary": with_short(reading("secondary", 68, 32 / 568), 70, 0.5), "codex": reading("codex", 40, 0.59)}
    got = pb.pick("executor", "anthropic", data=registry(["secondary", "codex"]), read=reader(below), now=NOW)
    sec = next((r for r in got.get("ranked") or [] if r["transport"] == "secondary"), {})
    case("a 5-hour window below even pace keeps its plan's weekly rank",
         got.get("transport") == "secondary" and sec.get("binding") is None
         and round(sec.get("room") or 0, 2) == 5.68, repr(got))

    # A short window within the reading's whole-percent resolution of even pace gates nothing
    # (observed 2026-10-05: five_hour rooms 0.98 at 58% used and 0.994 bound a plan at 5.87/5.94
    # under codex at 1.30, while its weekly share expired unused within hours).
    for label, used, short_room in (("0.98 at 58% used", 58, 0.98), ("0.994", 50, 0.994)):
        near = {"secondary": with_short(reading("secondary", 68, 32 / 587), used, (100 - used) / (100 * short_room)),
                "codex": reading("codex", 40, 0.59)}
        got = pb.pick("executor", "anthropic", data=registry(["secondary", "codex"]), read=reader(near), now=NOW)
        sec = next((r for r in got.get("ranked") or [] if r["transport"] == "secondary"), {})
        case("a plan at room 5.87 with a 5-hour room of %s outranks a plan forecast to waste less" % label,
             got.get("transport") == "secondary" and round(got.get("room") or 0, 2) == 5.87
             and sec.get("binding") is None and "bound by" not in (got.get("reason") or ""), repr(got))
    late = {"secondary": with_short(reading("secondary", 68, 32 / 587), 83, 0.2), "codex": reading("codex", 40, 0.59)}
    got = pb.pick("executor", "anthropic", data=registry(["secondary", "codex"]), read=reader(late), now=NOW)
    sec = next((r for r in got.get("ranked") or [] if r["transport"] == "secondary"), {})
    case("a 5-hour window 83% used with an hour to reset keeps its plan's weekly rank",
         got.get("transport") == "secondary" and sec.get("binding") is None
         and round(sec.get("room") or 0, 2) == 5.87, repr(got))

    plan_cases(case)
    pace_cases(case)
    idle_cases(case)
    drain_cases(case)
    credit_cases(case)
    facts_cases(case)
    reopen_cases(case)
    free_cases(case)
    unmetered_cases(case)
    names = [pb.window_name(w) for w in ({"windowDurationMins": 43200}, {"windowDurationMins": 300},
                                         {"windowDurationMins": 90, "name": "ninety"}, {"name": "seven_day"},
                                         {"name": "five_hour"}, {"name": "odd"}, {})]
    case("window_name reads a whole-day or whole-hour length, else the known short name, else the name",
         names == ["30d", "5h", "ninety", "7d", "5h", "odd", "window"], repr(names))
    try:
        pb._lead({"transport": "codex", "planType": "pro"})
        lead_default = True
    except TypeError:
        lead_default = False
    case("a ranked row's lead line cannot be built without its capacity, so it never claims a cold cache",
         not lead_default)
    case("the window helpers state that left and timeLeft are percents from 0 to 100",
         all("0 to 100" in (fn.__doc__ or "")
             for fn in (pb.plan_entry, pb.window_figures, pb.display_windows)))
    cli_case(case)
    cli_plan_case(case)
    tier_table_cases(case)
    retired_cli_cases(case)
    case("every generated pick reason avoids the retired display dialects",
         all(not banned_in(reason) for reason in reasons), reasons)
    pb.pick = real_pick
    if saved_samples is not None:
        pb._samples = saved_samples
    return report(cases)


def cli_plan_case(case):
    """From a `~/.claude-secondary` session, the CLI's tie goes to the secondary plan: the session
    PLAN, not the route, is the pick's seat. Registry and cache are planted copies."""
    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import model_registry
    folder = tempfile.mkdtemp(prefix="pick_cli_plan_")
    reg = os.path.join(folder, "external_models.json")
    data = model_registry.load()
    data["transports"]["anthropic-secondary"]["status"] = {"state": "available"}
    with open(reg, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh)
    now = time.time()
    blob = {}
    for name, cfg in data["transports"].items():
        if cfg.get("costModel") != "plan-quota":
            continue
        used, left = (22, 6.1 / 7) if name.startswith("anthropic") else (99, 0.5)
        entry = reading(name, used, left)
        entry["quota"]["windows"][0]["resetsAt"] = now + left * WEEK_MIN * 60
        entry["observedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        entry.update(error=None, liveFailure=None, balance=None)
        blob[name] = entry
    cache = os.path.join(folder, "provider_capacity.json")
    with open(cache, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(blob, fh)
    env = dict(os.environ, PROVIDER_CAPACITY_CACHE=cache, HARNESS_MODEL_REGISTRY=reg,
               CLAUDE_CONFIG_DIR=os.path.join(os.path.expanduser("~"), ".claude-secondary"))
    env.pop("ANTHROPIC_BASE_URL", None)
    env.pop("CLAUDE_CODE_TRANSPORT", None)
    r = subprocess.run([sys.executable, TOOL, "pick", "executor", "--json"], capture_output=True,
                       text=True, encoding="utf-8", env=env)
    try:
        got = json.loads(r.stdout)
    except ValueError:
        got = {}
    case("CLI `pick` from a secondary session gives the secondary plan the tie",
         got.get("transport") == "anthropic-secondary", (r.stdout + r.stderr)[-400:])


def plan_registry(secondary_state="available"):
    """anthropic rows paid by either Anthropic plan; `anthropic-secondary` owns no rows (planOf)."""
    data = registry(["anthropic", "go"], pay=())
    data["transports"]["anthropic"]["launcher"] = ".claude/scripts/anthropic_sidecar.sh"
    data["transports"]["anthropic-secondary"] = {
        "costModel": "plan-quota", "planOf": "anthropic",
        "launcher": ".claude/scripts/anthropic_secondary_sidecar.sh",
        "status": {"state": secondary_state, "reason": "planted"}}
    return data


def plan_cases(case):
    """Slice 1 of the second-plan contract: a plan sharing another transport's rows ranks by its own room."""
    roomier = {"anthropic": reading("anthropic", 80, 0.9), "anthropic-secondary": reading("anthropic-secondary", 10, 0.9),
               "go": reading("go", 70, 0.9)}
    got = pb.pick("executor", "anthropic", data=plan_registry(), read=reader(roomier), now=NOW)
    case("a roomier secondary plan wins an executor pick from a primary session",
         got.get("transport") == "anthropic-secondary"
         and [r["transport"] for r in got["ranked"]][:1] == ["anthropic-secondary"], repr(got.get("reason")))

    even = {"anthropic": reading("anthropic", 50, 0.5), "anthropic-secondary": reading("anthropic-secondary", 50, 0.5)}
    got = pb.pick("executor", "anthropic", data=plan_registry(), read=reader(even), now=NOW)
    back = pb.pick("executor", "anthropic-secondary", data=plan_registry(), read=reader(even), now=NOW)
    case("equal rooms go to the session plan, from either Anthropic seat",
         got.get("transport") == "anthropic" and back.get("transport") == "anthropic-secondary",
         repr((got.get("reason"), back.get("reason"))))

    spent = dict(roomier, **{"anthropic-secondary": reading("anthropic-secondary", 60, 0.5, status="exhausted")})
    got = pb.pick("executor", "anthropic", data=plan_registry(), read=reader(spent), now=NOW)
    why = {r["transport"]: r.get("why") for r in got["ranked"] if r.get("room") is None}
    case("an exhausted secondary drops out named with why",
         got.get("transport") != "anthropic-secondary" and why.get("anthropic-secondary") == "exhausted"
         and "anthropic-secondary: 7d Exhausted:" in got["reason"], repr(got))

    got = pb.pick("executor", "anthropic", data=plan_registry("unavailable"), read=reader(roomier), now=NOW)
    case("an unavailable secondary is no candidate",
         "anthropic-secondary" not in [r["transport"] for r in got["ranked"]], repr(got["ranked"]))

    case("plan_quota_transports lists a live plan and omits an unavailable one",
         "anthropic-secondary" in pb.plan_quota_transports(plan_registry())
         and "anthropic-secondary" not in pb.plan_quota_transports(plan_registry("unavailable")),
         repr((pb.plan_quota_transports(plan_registry()), pb.plan_quota_transports(plan_registry("unavailable")))))

    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import model_registry
    import shutil
    tmp = os.path.join(tempfile.mkdtemp(prefix="pick_plan_"), "external_models.json")
    shutil.copyfile(str(model_registry.find_registry()), tmp)
    try:
        model_registry.set_transport_state("anthropic-secondary", "available", path=tmp)
        on = pb.pick("executor", "anthropic", data=model_registry.load(tmp), read=reader(roomier), now=NOW)
        model_registry.set_transport_state("anthropic-secondary", "unavailable", path=tmp, reason="planted")
        off = pb.pick("executor", "anthropic", data=model_registry.load(tmp), read=reader(roomier), now=NOW)
        ok = (on.get("transport") == "anthropic-secondary"
              and "anthropic-secondary" not in [r["transport"] for r in off["ranked"]])
        detail = repr((on.get("reason"), off.get("reason")))
    except Exception as exc:
        ok, detail = False, "raised %s: %s" % (type(exc).__name__, exc)
    case("`set-status anthropic-secondary unavailable` on the shipped registry removes it from the pick", ok, detail)


# A planted day of samples for the anthropic plan's seven_day window: `used` climbs 40 to 55, falls to 41 with the
# same reset time, then climbs to 56. The window carries 40% of the week gone, so the plan is ahead of its pace.
SAMPLE_NOW = 1_800_000_000.0
SAMPLE_RESET = SAMPLE_NOW + 361200.0
ROLL_SAMPLES = ([(SAMPLE_NOW - 86400 + h * 1800, 40.0 + h) for h in range(16)]
                + [(SAMPLE_NOW - 57600 + h * 1800, 41.0 + h) for h in range(16)])


def pace_cases(case):
    """A plan ahead of its pace, or a `used` that fell inside one reset period, never forecasts spare quota."""
    def rows(pairs, reset=SAMPLE_RESET, plan="anthropic"):
        return [{"plan": plan, "provider": plan, "window": "seven_day", "ts": float(t), "used": u,
                 "resets_at": reset} for t, u in pairs]

    week = {"name": "seven_day", "usedPercent": 70.0, "resetsAt": SAMPLE_RESET, "windowDurationMins": WEEK_MIN}
    got = pb.unused_at_reset("anthropic", week, SAMPLE_NOW, samples=rows(ROLL_SAMPLES), windows=[week])
    case("the planted samples (used fell 55 to 41 mid-period, plan at 70% with 40% of the week gone) project no spare",
         got is not None and pb.spare_pct(got) is None, repr(got))

    # Forty minutes later the plan reads 73% used: it is draining, and the posture line still called all of it spare.
    later = dict(week, usedPercent=73.0)
    drain = pb.unused_at_reset("anthropic", later, SAMPLE_NOW + 2400, samples=rows(ROLL_SAMPLES), windows=[later])
    case("a plan that drains from 70% to 73% in forty minutes projects no spare",
         drain is not None and pb.spare_pct(drain) is None, repr(drain))

    # After a fall in one reset period only the samples from the fall on describe the plan's rate: here a day-long
    # steady climb of 1 point an hour after a fall from 90, with 12h to go and 60% used.
    late = {"name": "seven_day", "usedPercent": 40.0, "resetsAt": SAMPLE_NOW + 43200, "windowDurationMins": WEEK_MIN}
    climb = [(SAMPLE_NOW - 90000, 80.0), (SAMPLE_NOW - 86000, 90.0), (SAMPLE_NOW - 82000, 20.0)] + [
        (SAMPLE_NOW - 82000 + h * 3600, 20.0 + h * 0.5) for h in range(1, 23)]
    after = pb.unused_at_reset("anthropic", late, SAMPLE_NOW, samples=rows(climb, late["resetsAt"]), windows=[late])
    case("a used share that fell inside one reset period is forecast from the samples after the fall",
         after is not None and after["basis"] == "recent" and round(after["pct"]) == 54, repr(after))
    dip = [(SAMPLE_NOW - 82000 + h * 3600, 20.0 + h * 0.5 - (1.0 if h % 2 else 0.0)) for h in range(23)]
    kept = pb.unused_at_reset("anthropic", late, SAMPLE_NOW, samples=rows(dip, late["resetsAt"]), windows=[late])
    case("a one-point dip is rounding, never a fall: the whole day still forecasts",
         kept is not None and kept["basis"] == "recent", repr(kept))

    # Ahead of pace with a flat last day (a plan left idle): the rate says spare, the pace says none.
    flat = rows([(SAMPLE_NOW - 86000 + h * 3600, 70.0) for h in range(24)])
    idle = pb.unused_at_reset("anthropic", week, SAMPLE_NOW, samples=flat, windows=[week])
    case("a plan ahead of its pace is never forecast to leave quota unused, however flat its last day",
         idle is not None and pb.spare_pct(idle) is None and idle["pct"] == 0.0, repr(idle))
    even = dict(week, usedPercent=40.0)
    # 59.7% of the week is left: 40.7% used leaves a 0.4-point shortfall, 41.5% a 1.2-point one.
    within, over = dict(week, usedPercent=40.7), dict(week, usedPercent=41.5)
    case("a plan at its pace with a flat last day still forecasts the allowance it leaves",
         pb.spare_pct(pb.unused_at_reset("anthropic", even, SAMPLE_NOW, samples=flat, windows=[even])) == 60,
         repr(pb.unused_at_reset("anthropic", even, SAMPLE_NOW, samples=flat, windows=[even])))
    verdict = lambda w: getattr(pb, "ahead_of_pace", lambda *_a: None)(w, SAMPLE_NOW)
    case("a shortfall inside the reading's whole-percent resolution is not ahead of pace",
         verdict(within) is False and verdict(over) is True and verdict(week) is True,
         repr([verdict(w) for w in (within, over, week)]))

    # Placement and every line that reports the plan.
    saved = pb._samples
    ahead = reading("anthropic", 70.0, 0.4)
    ahead["quota"]["windows"][0]["resetsAt"] = SAMPLE_NOW + 0.4 * WEEK_MIN * 60
    flat_here = rows([(SAMPLE_NOW - 86000 + h * 3600, 70.0) for h in range(24)],
                     reset=ahead["quota"]["windows"][0]["resetsAt"])
    pb._samples = lambda: flat_here
    try:
        roomy = reading("anthropic-secondary", 23.0, 0.8)
        roomy["quota"]["windows"][0]["resetsAt"] = SAMPLE_NOW + 0.8 * WEEK_MIN * 60
        ahead_window = ahead["quota"]["windows"][0]
        shifted = pb.pick("executor", "anthropic", data=plan_registry(),
                          read=reader({"anthropic": ahead, "anthropic-secondary": roomy}), now=SAMPLE_NOW)
        ranked = {r["transport"]: r for r in shifted["ranked"]}
        case("the plan with more room is picked over the plan ahead of its pace, whatever the ahead plan's samples say",
             shifted.get("transport") == "anthropic-secondary"
             and pb.spare_pct(ranked["anthropic"]) is None, repr(shifted.get("reason")))
        entry = pb.plan_entry("anthropic", {"status": "available", "quota": {
            "routingWindow": "seven_day", "windows": [ahead_window]}}, SAMPLE_NOW)
        case("the plan entry of a plan ahead of its pace has no unused-at-reset clause",
             "unused" not in entry, entry)
        table = pb.tier_table(["executor"], "anthropic", data=plan_registry(),
                              read=reader({"anthropic": ahead, "anthropic-secondary": roomy}), now=SAMPLE_NOW,
                              ladder={}, draw=lambda *_a: {})
        text = json.dumps(table)
        case("for-role's plan facts call no quota of a plan ahead of its pace unused",
             not any(spare for spare in [pb.spare_pct(p.get("unusedAtReset")) for g in table.get("groups", [])
                                         for p in g.get("plans", [])]), text[:400])
    finally:
        pb._samples = saved


def idle_cases(case):
    """A window 0% used on a plan whose own samples show no use over the last day forecasts its whole allowance
    unused: a start-on-use window (it reads 0% with a reset a full window away) loses the week it idles. A window
    that just rolled on a plan that spent in the day before keeps no forecast."""
    def rows(pairs, plan="antigravity", window="seven_day"):
        return [{"plan": plan, "provider": plan, "window": window, "ts": float(t), "used": u,
                 "resets_at": r} for t, u, r in pairs]

    # Live shape (2026-12-21 samples): antigravity seven_day read 0% every ~37 minutes for a day, and each read
    # moved its reset to a full week after the read.
    start_on_use = {"name": "seven_day", "usedPercent": 0.0, "resetsAt": SAMPLE_NOW + WEEK_MIN * 60,
                    "windowDurationMins": WEEK_MIN}
    quiet = rows([(SAMPLE_NOW - 86000 + h * 2220, 0.0, SAMPLE_NOW - 86000 + h * 2220 + WEEK_MIN * 60)
                  for h in range(39)])
    got = pb.unused_at_reset("antigravity", start_on_use, SAMPLE_NOW, samples=quiet, windows=[start_on_use])
    case("a start-on-use window at 0% on a plan idle all day forecasts its whole allowance unused",
         got is not None and got.get("basis") == "idle" and pb.spare_pct(got) == 100, repr(got))
    dormant = {"name": "seven_day", "usedPercent": 0.0, "resetsAt": None, "windowDurationMins": WEEK_MIN}
    got = pb.unused_at_reset("antigravity-claude", dormant, SAMPLE_NOW, samples=[], windows=[dormant])
    case("a dormant window (0% used, no reset) forecasts its whole allowance unused",
         got is not None and got.get("basis") == "idle" and pb.spare_pct(got) == 100, repr(got))
    rolled = dict(start_on_use, resetsAt=SAMPLE_NOW + WEEK_MIN * 60 - 600)
    busy = rows([(SAMPLE_NOW - 86000 + h * 3600, 40.0 + h, SAMPLE_NOW - 600) for h in range(24)], plan="anthropic")
    got = pb.unused_at_reset("anthropic", rolled, SAMPLE_NOW, samples=busy, windows=[rolled])
    case("a window that just rolled on a plan that spent the day before has no forecast", got is None, repr(got))
    got = pb.unused_at_reset("anthropic", rolled, SAMPLE_NOW, samples=[], windows=[rolled])
    case("a window that just rolled on a plan with no samples has no forecast: no use is not observed",
         got is None, repr(got))
    other = rows([(t, u, r) for t, u, r in ((SAMPLE_NOW - 7200, 0.0, None), (SAMPLE_NOW - 600, 0.0, None))],
                 plan="anthropic-secondary")
    got = pb.unused_at_reset("anthropic", rolled, SAMPLE_NOW, samples=other, windows=[rolled])
    case("another plan's idle samples never make this plan idle", got is None, repr(got))
    fixed = dict(start_on_use, resetsAt=SAMPLE_NOW + WEEK_MIN * 60 - 5 * 3600)
    still = rows([(SAMPLE_NOW - 86000 + h * 3600, 0.0, fixed["resetsAt"] - WEEK_MIN * 60 * (h < 19))
                  for h in range(24)], plan="go")
    got = pb.unused_at_reset("go", fixed, SAMPLE_NOW, samples=still, windows=[fixed])
    case("a fixed window five hours in at 0% on a plan idle all day forecasts its whole allowance unused",
         got is not None and got.get("basis") == "idle" and pb.spare_pct(got) == 100, repr(got))

    saved = pb._samples
    pb._samples = lambda: quiet
    try:
        row = pb.plan_room("antigravity", {}, reader({"antigravity": {
            "status": "available", "quota": {"routingWindow": "seven_day", "windows": [start_on_use]}}}), SAMPLE_NOW)
    finally:
        pb._samples = saved
    week_ahead = {"transport": "anthropic-secondary", "room": 1.6,
                  "unusedAtReset": {"pct": 45.0, "basis": "recent", "daysLeft": 5.3}}
    case("the idle plan's row outranks a plan forecast to leave 45% unused (12-16: anthropic-secondary paid instead)",
         max([week_ahead, row], key=pb.pick_key)["transport"] == "antigravity", repr((row, pb.pick_key(row))))


LEDGER_ROW = {"label": "plan-board-home", "transport": "anthropic-secondary", "costModel": "plan-quota",
              "servedModel": "claude-sonnet-5-5", "requestedModel": "claude-sonnet-5-5", "effort": "high",
              "costUSD": 2.241479, "numTurns": 76, "durationMs": 611549, "stopReason": "provider-usage-limit",
              "timestamp": "2026-10-25T17:34:33Z", "toolProfile": {"shape": "author", "tier": "executor"}}


def history(plan="p", periods=3, per_period=6, usd=(4.0,), rate=2.0, model="m-1", effort="high",
            shape="author", window="five_hour"):
    """(jobs, samples) of `periods` reset periods: each holds `per_period` finished jobs of `usd` costs, wholly inside
    two samples two hours apart that differ by `rate` points per list dollar of those jobs."""
    jobs, samples = [], []
    for k in range(periods):
        t0 = NOW - (periods - k) * 20000.0
        costs = [usd[i % len(usd)] for i in range(per_period)]
        reset = t0 + 18000
        for i, c in enumerate(costs):
            jobs.append({"plan": plan, "start": t0 + 600 + i * 600, "end": t0 + 1000 + i * 600, "usd": c,
                         "model": model, "effort": effort, "shape": shape, "truncated": False})
        for ts, used in ((t0, 0.0), (t0 + 7200, rate * sum(costs))):
            samples.append({"ts": ts, "plan": plan, "provider": plan, "window": window, "used": used,
                            "resets_at": reset})
    return jobs, samples


def drain_cases(case):
    """The expected drain of one job on one plan: the plan's recorded points per list-price dollar times the
    0.75 quantile of what finished jobs of its model, effort and shape cost inside the window being priced (the
    whole history when fewer than `RECENT_MIN_JOBS` have); `JOB_DRAIN_PCT` where no history says."""
    jobs, samples = history()
    got = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=jobs, samples=samples, now=NOW)
    case("a job's drain is the plan's recorded rate times the 0.75 quantile of its group's cost",
         got.get("basis") == "measured" and round(got["pct"], 2) == 8.0 and round(got["usd"], 2) == 4.0
         and round(got["rate"], 2) == 2.0, repr(got))
    none = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=[], samples=[])
    case("no history falls back to JOB_DRAIN_PCT and says so", none["pct"] == pb.JOB_DRAIN_PCT
         and none["basis"] == "default" and none.get("why"), repr(none))
    mixed_jobs, mixed_samples = history(per_period=8, usd=(1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0))
    mixed = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=mixed_jobs, samples=mixed_samples, now=NOW)
    case("the cost quoted is the 0.75 quantile of the group, not its mean (4.5) or its maximum (8)",
         mixed["basis"] == "measured" and mixed["usd"] == 7.0 and round(mixed["rate"], 2) == 2.0, repr(mixed))
    short_jobs, short_samples = history(periods=pb.RATE_MIN_PERIODS - 1)
    short = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=short_jobs, samples=short_samples, now=NOW)
    case("fewer reset periods than RATE_MIN_PERIODS state no rate", short["basis"] == "default"
         and "period" in short["why"], repr(short))
    other = pb.job_drain("p", "five_hour", "m-1", "high", "survey", jobs=jobs, samples=samples, now=NOW)
    case("a shape with no recorded group takes the model's wider group, never the default",
         other["basis"] == "measured" and round(other["usd"], 2) == 4.0, repr(other))
    thin_jobs = [dict(j, effort="low") for j in jobs[:pb.GROUP_MIN_JOBS - 1]] + jobs
    thin = pb.job_drain("p", "five_hour", "m-1", "low", "author", jobs=thin_jobs, samples=samples, now=NOW)
    case("a group under GROUP_MIN_JOBS widens to the next group instead of quoting an anecdote",
         thin["basis"] == "measured" and round(thin["usd"], 2) == 4.0, repr(thin))
    unknown = pb.job_drain("p", "five_hour", "m-2", "high", "author", jobs=jobs, samples=samples, now=NOW)
    case("a model with no finished jobs falls back to the default", unknown["basis"] == "default", repr(unknown))
    elsewhere = pb.job_drain("p", "seven_day", "m-1", "high", "author", jobs=jobs, samples=samples, now=NOW)
    case("a window with no samples of its own states no rate", elsewhere["basis"] == "default", repr(elsewhere))
    clipped = [dict(j, truncated=True) for j in jobs[:6]] + jobs[6:]
    case("jobs a usage limit cut short are excluded from a group's cost but not from the rate",
         pb.job_usd("m-1", "high", "author", [dict(j, usd=0.1, truncated=True) for j in jobs] + jobs) == 4.0
         and pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=clipped, samples=samples, now=NOW)["basis"] == "measured")
    case("a job whose period it never sat inside adds no cost to that period's rate",
         round(pb.plan_rate("p", "five_hour", jobs + [dict(jobs[0], start=NOW - 99999, end=NOW - 99000, usd=500)],
                            samples)[0], 2) == 2.0)

    def window_history(recent_usd=None, recent_count=3, recent_age=600.0, window="five_hour",
                       old_usd=4.0, old_age_days=30.0, rate=2.0):
        """(jobs, samples) whose rate is `rate`: three reset periods `old_age_days` back, each holding six jobs
        of `old_usd`, plus `recent_count` jobs of `recent_usd` that ended `recent_age` seconds before now."""
        base = time.time()
        jobs, samples = [], []
        for k in range(3):
            t0 = base - old_age_days * 86400.0 + k * 20000.0
            reset = t0 + 18000
            for i in range(6):
                jobs.append({"plan": "p", "start": t0 + 600 + i * 600, "end": t0 + 1000 + i * 600, "usd": old_usd,
                             "model": "m-1", "effort": "high", "shape": "author", "truncated": False})
            for ts, used in ((t0, 0.0), (t0 + 7200, rate * 6 * old_usd)):
                samples.append({"ts": ts, "plan": "p", "provider": "p", "window": window, "used": used,
                                "resets_at": reset})
        for i in range(recent_count if recent_usd is not None else 0):
            end = base - recent_age - i * 60
            jobs.append({"plan": "p", "start": end - 100, "end": end, "usd": recent_usd,
                         "model": "m-1", "effort": "high", "shape": "author", "truncated": False})
        return jobs, samples

    # A window's own length, the fact the drain horizon derives from: its `windowDurationMins`.
    five_hour = [{"name": "five_hour", "windowDurationMins": 5 * 60}]
    seven_day = [{"name": "seven_day", "windowDurationMins": 7 * 24 * 60}]
    twenty_day = [{"name": "twenty_day", "windowDurationMins": 20 * 24 * 60}]

    def priced(name, windows, recent_usd=0.5, recent_age=600.0, **kw):
        jobs, samples = window_history(recent_usd=recent_usd, recent_age=recent_age, window=name, **kw)
        return pb.job_drain("p", name, "m-1", "high", "author", jobs=jobs, samples=samples, windows=windows)

    got = priced("five_hour", five_hour)
    case("a job is priced by its group's jobs finished inside the plan window, not the whole history",
         got["basis"] == "measured" and got["usd"] == 0.5 and round(got["pct"], 2) == 1.0, repr(got))
    no_recent = window_history(recent_usd=None)
    got = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=no_recent[0], samples=no_recent[1],
                       windows=five_hour)
    case("a group with no finished job inside the window takes its whole history",
         got["basis"] == "measured" and got["usd"] == 4.0 and round(got["pct"], 2) == 8.0, repr(got))
    five = priced("five_hour", five_hour, recent_usd=1.0, recent_age=6 * 3600.0)
    seven = priced("seven_day", seven_day, recent_usd=1.0, recent_age=6 * 3600.0)
    case("the horizon is the window's own: five hours ignores a six-hour-old job that a week prices",
         five["usd"] == 4.0 and seven["usd"] == 1.0, repr((five, seven)))
    # The name spells no fixed length: Codex's `primary` and Go's `thirty_day` are 30 days.
    inside = priced("twenty_day", twenty_day, recent_usd=1.0, recent_age=10 * 86400.0)
    case("a window outside any name table prices from its own recorded length, not the whole history",
         inside["basis"] == "measured" and inside["usd"] == 1.0, repr(inside))
    unstated = priced("twenty_day", [{"name": "twenty_day"}], recent_usd=1.0, recent_age=10 * 86400.0)
    case("a window whose facts state no length keeps the whole history",
         unstated["basis"] == "measured" and unstated["usd"] == 4.0, repr(unstated))
    one = window_history(recent_usd=0.5, recent_count=1)
    got = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=one[0], samples=one[1],
                       windows=five_hour)
    case("one finished job inside the window is an anecdote: the whole history prices it",
         got["usd"] == 4.0, repr(got))
    other_shape = window_history(recent_usd=0.5)
    for job in other_shape[0][-3:]:
        job["shape"] = "survey"
    got = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=other_shape[0],
                       samples=other_shape[1], windows=five_hour)
    case("a shape with no job inside the window takes its effort's jobs there",
         got["usd"] == 0.5, repr(got))
    clipped_recent = window_history(recent_usd=0.5, recent_count=2)
    for job in clipped_recent[0][-2:]:
        job["truncated"] = True
    got = pb.job_drain("p", "five_hour", "m-1", "high", "author", jobs=clipped_recent[0],
                       samples=clipped_recent[1], windows=five_hour)
    case("a recent job a usage limit cut short does not price the group", got["usd"] == 4.0, repr(got))

    def cached_window_facts():
        """A plan with no window facts passed: its length comes from the plan's own cached reading."""
        import model_registry
        saved = {k: os.environ.get(k) for k in ("HARNESS_MODEL_REGISTRY", "PROVIDER_CAPACITY_CACHE")}
        with tempfile.TemporaryDirectory(prefix="drain_horizon_") as folder:
            now = time.time()
            reg = os.path.join(folder, "external_models.json")
            with open(reg, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(model_registry.load(), fh)
            entry = pb.provider_capacity.available_reading(
                "anthropic", model_registry.load()["transports"]["anthropic"], now)
            entry["quota"].update(routingWindow="twenty_day", bindingWindow="twenty_day",
                                  routingBand="Surplus", dispatchBand="Surplus")
            entry["quota"]["windows"] = [{"name": "twenty_day", "usedPercent": 10.0,
                                          "resetsAt": now + 10 * 86400.0,
                                          "windowDurationMins": 20 * 1440,
                                          "pressure": 0.2, "band": "Surplus", "runoutRatio": 9.0}]
            cache = os.path.join(folder, "provider_capacity.json")
            with open(cache, "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"anthropic": entry}, fh)
            os.environ["HARNESS_MODEL_REGISTRY"] = reg
            os.environ["PROVIDER_CAPACITY_CACHE"] = cache
            try:
                jobs, samples = window_history(recent_usd=1.0, recent_age=10 * 86400.0, window="twenty_day")
                for row in jobs:
                    row["plan"] = "anthropic"
                for row in samples:
                    row["plan"] = row["provider"] = "anthropic"
                return pb.job_drain("anthropic", "twenty_day", "m-1", "high", "author",
                                    jobs=jobs, samples=samples)
            finally:
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
    got = cached_window_facts()
    case("no facts passed: the window's length comes from the plan's cached reading",
         got["basis"] == "measured" and got["usd"] == 1.0, repr(got))

    def cached_drain_follows_reread():
        saved = dict(pb._LEDGER_CACHE), dict(pb._SAMPLES_CACHE), pb._samples
        pb._samples = lambda: pb._SAMPLES_CACHE["rows"]
        try:
            held_jobs, held_samples = history(rate=2.0)
            now = time.time()
            pb._LEDGER_CACHE.update(at=now, rows=held_jobs)
            pb._SAMPLES_CACHE.update(at=now, rows=held_samples)
            first = pb.job_drain("p", "five_hour", "m-1", "high", "author")["rate"]
            held_samples[:] = history(rate=3.0)[1]
            pb._SAMPLES_CACHE["at"] = now + 1
            second = pb.job_drain("p", "five_hour", "m-1", "high", "author")["rate"]
            return round(first, 2) == 2.0 and round(second, 2) == 3.0, repr((first, second))
        finally:
            pb._LEDGER_CACHE.update(saved[0])
            pb._SAMPLES_CACHE.update(saved[1])
            pb._samples = saved[2]
    ok, detail = cached_drain_follows_reread()
    case("a drain cached before the samples were re-read is recomputed after, whatever the lists' identity", ok, detail)

    row = pb.ledger_job(LEDGER_ROW)
    case("a ledger row becomes a finished job with its plan, span, list-price cost, group and truncation",
         row and row["plan"] == "anthropic-secondary" and row["truncated"] and row["shape"] == "author"
         and row["model"] == "claude-sonnet-5-5" and row["effort"] == "high" and row["usd"] == 2.241479
         and round(row["end"] - row["start"], 1) == 611.5, repr(row))
    retired = pb.ledger_job(dict(LEDGER_ROW, toolProfile={"shape": "review"}))
    case("a row recorded under a retired shape name groups under its kind", retired["shape"] == "reviewer", repr(retired))
    case("a ledger row with no priced cost or not plan-quota is no job",
         pb.ledger_job(dict(LEDGER_ROW, costUSD=None)) is None
         and pb.ledger_job(dict(LEDGER_ROW, costModel="marginal-usd")) is None)

    case("fits: a plan holds a job while its headroom covers the jobs on it and this one",
         pb.fits({"headroom": 20.0}, 8.0, 12.0) and not pb.fits({"headroom": 20.0}, 8.1, 12.0)
         and not pb.fits({"headroom": 8.0}, 0.0, 12.6) and pb.fits({"headroom": 8.0}, 4.0, 4.0))
    case("fits: a row with no headroom reading fits, so the launcher's own gate decides",
         pb.fits({"transport": "x"}, 50.0, 50.0))

    five = 5 * 60
    soon, late = NOW + 3600, NOW + 7200
    two = reading("two", 50, 0.5)
    two["quota"]["windows"].append({"name": "five_hour", "usedPercent": 92, "resetsAt": soon,
                                    "windowDurationMins": five})
    two["quota"]["windows"].append({"name": "other", "usedPercent": 60, "resetsAt": late,
                                    "windowDurationMins": five})
    row = pb.plan_room("two", registry(["two"]), reader({"two": two}), NOW)
    case("a plan row names the window its headroom comes from and when that window resets",
         row.get("headroom") == 8.0 and row.get("headroomWindow") == "five_hour"
         and row.get("headroomResetsAt") == soon, repr(row))

    week_reset = NOW + 0.5 * WEEK_MIN * 60
    case("a plan row lists every window's own headroom and reset, not only the tightest",
         {w["name"]: (w["headroom"], w["resetsAt"]) for w in row.get("windows") or []}
         == {"seven_day": (50.0, week_reset), "five_hour": (8.0, soon), "other": (40.0, late)}, repr(row))

    floored = reading("floored", 50, 0.5)
    floored["quota"]["windows"].append({"name": "five_hour", "usedPercent": 95, "resetsAt": soon,
                                        "windowDurationMins": five, "dispatchFloorPercent": 98})
    row = pb.plan_room("floored", registry(["floored"]), reader({"floored": floored}), NOW)
    case("a plan's headroom ends at its window's dispatch floor, where the launcher refuses, not at 100%",
         row.get("headroom") == 3.0 and row.get("headroomWindow") == "five_hour", repr(row))


CONSOLE = "anthropic-console"
CONSOLE_SECOND = "anthropic-console-secondary"
CYCLE_MIN = 10 * 24 * 60


def credit_reading(transport, used, left_days, days=10, status="available", has_credits=True,
                   balance=None):
    """A reading in the shape `scripts/console_credit_probe.py` emits: the credit cycle is the plan's
    ONE window and the dollars left ride in `credits` beside it."""
    win = {"name": "credit_cycle", "usedPercent": used, "resetsAt": NOW + left_days * 86400,
           "windowDurationMins": days * 24 * 60, "pressure": 1.0, "band": "Hot", "runoutRatio": 1.0}
    return {"schemaVersion": 1, "transport": transport, "costModel": "plan-quota", "sourceKind": "live",
            "observedAt": "2027-01-15T08:00:00Z", "status": status,
            "quota": {"windows": [win], "routingWindow": "credit_cycle",
                      "bindingWindow": "credit_cycle", "routingBand": "Hot", "dispatchBand": "Hot",
                      "credits": {"enabled": True, "available": has_credits,
                                  "hasCredits": has_credits,
                                  "balance": 100.0 if balance is None else balance}}}


def unknown_reading(transport):
    """The probe's fail-closed reading: no anchor, a stale cycle or unaccounted spend."""
    return {"schemaVersion": 1, "transport": transport, "costModel": "plan-quota", "sourceKind": "live",
            "observedAt": "2027-01-15T08:00:00Z", "status": "unknown", "quota": None, "balance": None,
            "error": {"kind": "unknown", "message": "no anchor recorded"}, "liveFailure": None}


def credit_registry(status="available"):
    """The anthropic route with both Console credit plans beside the login plan, plus Go."""
    data = registry(["anthropic", "go"], pay=())
    data["transports"]["anthropic"]["launcher"] = ".claude/scripts/anthropic_sidecar.sh"
    for name, launcher in ((CONSOLE, ".claude/scripts/anthropic_console_sidecar.sh"),
                           (CONSOLE_SECOND, ".claude/scripts/anthropic_console_secondary_sidecar.sh")):
        data["transports"][name] = {"costModel": "plan-quota", "planOf": "anthropic",
                                    "launcher": launcher, "status": {"state": status}}
    return data


def credit_cases(case):
    """S5: a Console credit reading enters the pick as one more plan-quota window, with no
    credit-specific rank -- room decides, and a spent or unreadable credit drops out like any other."""
    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import model_registry
    import quota_dashboard

    def with_credit(value, base=None):
        rows = dict(base or {"anthropic": reading("anthropic", 22, 6.1 / 7),
                             "go": reading("go", 30, 6.3 / 7)})
        rows[CONSOLE] = value
        return rows

    # A credit a day from its reset with 97% of a 10-day grant left: room 97 / (100 x 0.1) = 9.7.
    near = with_credit(credit_reading(CONSOLE, 3, 1.0))
    got = pb.pick("executor", "anthropic", data=credit_registry(), read=reader(near), now=NOW)
    rooms = {r["transport"]: r.get("room") for r in got.get("ranked") or []}
    case("a credit a day from its reset with 97% of its grant left outranks a Max week at 0.90",
         got.get("transport") == CONSOLE and round(got.get("room") or 0, 1) == 9.7
         and round(rooms.get("anthropic") or 0, 2) == 0.90 and rooms.get("go") is not None,
         repr(got))
    case("the reason names the credit window by its length and figures, like any other window",
         "anthropic-console: 10d Hot: 3% used, resets in 1d" in (got.get("reason") or ""),
         got.get("reason"))

    for label, spent in (("a spent status", credit_reading(CONSOLE, 60, 1.0, status="exhausted")),
                         ("a spent grant", credit_reading(CONSOLE, 100, 1.0, has_credits=False,
                                                          balance=0.0))):
        got = pb.pick("executor", "anthropic", data=credit_registry(),
                      read=reader(with_credit(spent)), now=NOW)
        why = {r["transport"]: r.get("why") for r in got.get("ranked") or [] if r.get("room") is None}
        case("a credit plan dropped by %s leaves the pick, named with why" % label,
             got.get("transport") == "anthropic" and why.get(CONSOLE) == "exhausted", repr(got))

    got = pb.pick("executor", "anthropic", data=credit_registry(),
                  read=reader(with_credit(unknown_reading(CONSOLE))), now=NOW)
    why = {r["transport"]: r.get("why") for r in got.get("ranked") or [] if r.get("room") is None}
    case("an unanchored credit reading drops out as unreadable, never ranked as room",
         got.get("transport") == "anthropic" and "unreadable" in str(why.get(CONSOLE)), repr(got))

    # Cut from `console_credit_probe.py` run on this machine 2026-11-10 (anthropic-console-secondary),
    # trimmed: the reader states a lasting reason, so every surface prints that reason and never a
    # `malformed` status it did not return.
    stated = {"schemaVersion": 1, "transport": CONSOLE_SECOND, "costModel": "plan-quota",
              "sourceKind": "live", "observedAt": "2026-11-10T05:18:23.817Z", "status": "unknown",
              "error": {"kind": "unknown",
                        "message": "credit cycle ended 2026-10-31; the owner's next re-anchor sets the new cycle"},
              "liveFailure": None, "quota": None, "balance": None}
    reason_text = getattr(pb.provider_capacity, "reason_text", None)
    reason = reason_text(stated) if reason_text else None
    row = pb.plan_room(CONSOLE_SECOND, credit_registry(), reader({CONSOLE_SECOND: stated}), NOW)
    import contextlib
    import io
    real_reading = pb.provider_capacity.reading
    pb.provider_capacity.reading = lambda name, **_kw: dict(stated, transport=name)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            pb.main(["list"])
    finally:
        pb.provider_capacity.reading = real_reading
    line = next((row_text for row_text in out.getvalue().splitlines()
                 if row_text.startswith(CONSOLE_SECOND + "\t")), "")
    case("the pick row and `list` state an unknown plan's reason in the same words, with no malformed",
         bool(reason_text) and bool(reason) and row.get("why") == "unreadable: " + reason
         and reason in line and "malformed" not in line and "malformed" not in str(row.get("why"))
         and "uncomputable" not in line, repr((row.get("why"), line)))

    # The probe's own cause (the unpriced ledger row and the step that clears it) reaches the reader's why.
    cause = ("a console-secondary ledger row after the anchor (c3-exec, 2026-10-15T02:36:09Z) carries no priced "
             "costUSD, so the credit's use is unaccounted; Read the Console balance and re-anchor past it")
    stuck = unknown_reading(CONSOLE)
    stuck["error"]["message"] = cause
    got = pb.pick("executor", "anthropic", data=credit_registry(),
                  read=reader(with_credit(stuck)), now=NOW)
    why = {r["transport"]: r.get("why") for r in got.get("ranked") or [] if r.get("room") is None}
    case("an unanchored credit's why carries the probe's cause and its re-anchor step",
         cause in str(why.get(CONSOLE)), repr(why))

    case("the shipped registry offers both Console credit plans to the pick",
         all(n in model_registry.plans_of("anthropic") for n in (CONSOLE, CONSOLE_SECOND))
         and all(n in pb.plan_quota_transports() for n in (CONSOLE, CONSOLE_SECOND)),
         repr(pb.plan_quota_transports()))

    # The owner-facing view: both credits are plans in the table, in registry order, with no rank.
    dash = credit_registry()
    view = quota_dashboard.build(data=dash, read=reader(near), session_plan="anthropic", now=NOW)
    text = quota_dashboard.render(view)
    order = pb.plan_quota_transports(dash)
    credit_row = next((p for p in view["plans"] if p["plan"] == CONSOLE), {})
    case("the master view lists both credit plans in registry order, with no ranking column",
         [p["plan"] for p in view["plans"]] == order
         and all(p["plan"] in text for p in view["plans"])
         and CONSOLE in text and CONSOLE_SECOND in text
         and [w.get("left") for w in credit_row.get("windows") or []] == [97.0],
         repr(order) + " / " + repr([p["plan"] for p in view["plans"]]))


def facts_cases(case):
    """The facts layer: `facts` returns each fit plan in registry order with no choice; `pick` ranks it, and
    `room_facts` reads it without re-ranking, so a dispatch caller never un-ranks a pick."""
    facts = getattr(pb, "facts", None)
    if facts is None:
        case("provider_bands exposes a facts(tier, ...) layer beside pick", False, "no facts function")
        return
    # Registry order is alphabetical (plan_quota_transports); secondary has the room, so the pick runs against it.
    roomy = {"secondary": reading("secondary", 32, 0.6), "codex": reading("codex", 40, 0.59)}
    data = registry(["secondary", "codex"])
    got = facts("executor", "anthropic", data=data, read=reader(roomy), now=NOW)
    picked = pb.pick("executor", "anthropic", data=data, read=reader(roomy), now=NOW)
    names = [r["transport"] for r in got.get("plans") or []]
    case("facts lists each fit plan in registry order, not in room order",
         names == ["codex", "secondary"] and picked.get("transport") == "secondary", repr(got))
    case("facts names no paying plan and no reason: the choice stays in pick",
         "transport" not in got and "reason" not in got and "ranked" not in got, repr(sorted(got)))
    facts_view = pb.room_facts(got, read=reader(roomy), now=NOW)
    case("room_facts reads facts directly, in the same registry order",
         [p["transport"] for p in facts_view["plans"]] == names and not facts_view["low"], repr(facts_view))
    late = {"secondary": reading("secondary", 40, 0.4), "codex": reading("codex", 40, 0.4)}
    got_late = facts("executor", "anthropic", data=data, read=reader(late), now=NOW)
    view_late = pb.room_facts(got_late, read=reader(late), now=NOW)
    case("facts and room_facts carry each plan's projection, a fact and no new sort",
         all(isinstance(r.get("unusedAtReset"), dict) for r in got_late["plans"])
         and all(isinstance(p.get("unusedAtReset"), dict) for p in view_late["plans"])
         and "transport" not in facts_view, repr(view_late["plans"]))
    spare = getattr(pb, "spare_pct", None)
    at = {"unusedAtReset": {"pct": pb.USED_RESOLUTION, "daysLeft": 2}}
    below = {"unusedAtReset": {"pct": pb.USED_RESOLUTION - 0.6, "daysLeft": 2}}
    case("spare_pct reads a row or a projection: whole percents at the threshold, None below it",
         callable(spare) and spare(at) == round(pb.USED_RESOLUTION) and spare(at["unusedAtReset"]) == spare(at)
         and spare(below) is None and spare({"unusedAtReset": {"pct": 7.6}}) == 8,
         repr((spare and spare(at), spare and spare(below))))
    case("spare_pct is None for a row with no projection, a malformed one or a bool",
         callable(spare) and spare({}) is None and spare(None) is None and spare({"unusedAtReset": None}) is None
         and spare({"pct": "9"}) is None and spare({"pct": True}) is None, "")


def cli_case(case):
    """`provider_bands.py room|pick executor` on the live registry against a planted fresh cache."""
    sys.path.insert(0, os.path.join(HERE, "..", "tools"))
    import model_registry
    now = time.time()
    shares = {"anthropic": (22, 6.1 / 7), "go": (30, 6.3 / 7), "codex": (77, 5.1 / 7)}
    blob = {}
    for name, cfg in (model_registry.load().get("transports") or {}).items():
        if cfg.get("costModel") != "plan-quota":
            continue
        used, left = shares.get(name, (99, 0.5))
        entry = reading(name, used, left)
        win = entry["quota"]["windows"][0]
        win["resetsAt"] = now + left * WEEK_MIN * 60
        entry["observedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        entry.update(error=None, liveFailure=None, balance=None)
        blob[name] = entry
    folder = tempfile.mkdtemp(prefix="pick_cli_")
    cache = os.path.join(folder, "provider_capacity.json")
    with open(cache, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(blob, fh)
    env = dict(os.environ, PROVIDER_CAPACITY_CACHE=cache, CLAUDE_CODE_TRANSPORT="anthropic")
    env.pop("ANTHROPIC_BASE_URL", None)
    r = subprocess.run([sys.executable, TOOL, "room", "executor"], capture_output=True, text=True,
                       encoding="utf-8", env=env)
    crashed = r.returncode not in (0, 2) or "Traceback" in (r.stderr or "")
    case("CLI `room executor` is retired, exits 2 and names `for-role`", not crashed and r.returncode == 2
         and "retired" in r.stderr and "for-role" in r.stderr and not r.stdout.strip(),
         (r.stdout + r.stderr)[-400:])
    r = subprocess.run([sys.executable, TOOL, "room", "executor", "--json"], capture_output=True,
                       text=True, encoding="utf-8", env=env)
    case("CLI `room executor --json` is retired too, naming its `plansLow` replacement",
         r.returncode == 2 and "plansLow" in r.stderr and not r.stdout.strip(),
         (r.stdout + r.stderr)[-400:])
    r = subprocess.run([sys.executable, TOOL, "pick", "executor", "--json"], capture_output=True,
                       text=True, encoding="utf-8", env=env)
    try:
        got = json.loads(r.stdout)
    except ValueError:
        got = {}
    case("CLI `pick executor --json` still serves a tool choosing a plan for a fixed row",
         got.get("transport") == "anthropic" and isinstance(got.get("ranked"), list), (r.stdout + r.stderr)[-400:])
    r = subprocess.run([sys.executable, TOOL, "pick", "executor"], capture_output=True, text=True,
                       encoding="utf-8", env=env)
    case("CLI `pick` without --json prints no pick for a reader", r.returncode == 2 and not r.stdout.strip(),
         (r.stdout + r.stderr)[-300:])
    r = subprocess.run([sys.executable, TOOL, "room", "bogus"], capture_output=True, text=True,
                       encoding="utf-8", env=env)
    case("CLI `room` names its replacement whatever the tier",
         r.returncode == 2 and "for-role" in r.stderr and "Traceback" not in r.stderr, r.stderr[-300:])


def reopen_cases(case):
    """S3: a readable plan a short window drops keeps its windows and long-window room, and `reopen` reads that
    short window's reset as a wait rather than a rejection."""
    reopen = getattr(pb, "reopen", None)
    case("provider_bands exposes reopen, a short window's reset as a wait", callable(reopen))
    if not callable(reopen):
        return

    def add_short(row, used, reset_in_s, floor=98):
        row["quota"]["windows"].append({"name": "five_hour", "usedPercent": used,
                                        "resetsAt": NOW + reset_in_s, "windowDurationMins": 5 * 60,
                                        "dispatchFloorPercent": floor})
        return row

    roomy = add_short(reading("secondary", 30, 0.5), 99, 600)   # 7d room 1.40, 5h at its floor
    row = pb.plan_room("secondary", registry(["secondary"]), reader({"secondary": roomy}), NOW)
    info = pb.reopen(row, NOW)
    case("a plan a short window blocks keeps the long window's room, and reopens at that window's reset",
         row.get("headroom") == -1.0 and round(row.get("longRoom") or 0, 2) == 1.40
         and row.get("longWindow") == "seven_day"
         and info == {"room": row["longRoom"], "at": NOW + 600, "window": "five_hour",
                      "longWindow": "seven_day"}, repr((row, info)))

    one = {"schemaVersion": 1, "transport": "one", "costModel": "plan-quota", "status": "available",
           "quota": {"windows": [{"name": "five_hour", "usedPercent": 100, "windowDurationMins": 5 * 60,
                                  "resetsAt": NOW + 600, "dispatchFloorPercent": 98}],
                     "routingWindow": "five_hour"}}
    blocked = pb.plan_room("one", registry(["one"]), reader({"one": one}), NOW)
    case("an exhausted plan keeps its windows and long-window room for a caller that may wait",
         blocked.get("why") == "exhausted" and blocked.get("windows") and blocked.get("longRoom") == 0.0,
         repr(blocked))
    case("a plan blocked by its longest window is not a wait: it has no room to reopen into",
         pb.reopen(blocked, NOW) is None, repr(blocked))

    late = add_short(reading("secondary", 30, 0.5), 99, -60)     # its reset already passed
    case("a short window whose reset already passed is not a wait",
         pb.reopen(pb.plan_room("secondary", registry(["secondary"]), reader({"secondary": late}), NOW), NOW) is None)

    case("`reopen` names no plan for a row that holds now",
         pb.reopen(pb.plan_room("ok", registry(["ok"]), reader({"ok": reading("ok", 10, 0.9)}), NOW), NOW) is None)


LEAN_LADDER = """## Role guidance

| model | cost | effort | ± |
|---|---|---|---|
| opus | 5 | `high` to start | + the strongest architect; − the most expensive |
| sonnet | 7 | `xhigh` for a plan review | + the cheap architect; − not the best |
| go-m | 8 | `medium` | − no design verdicts |
| paid-m | 1 | `low` | − pay per token |
"""


def lean_registry():
    """Anthropic and its secondary plan, Go, and a marginal-usd API route, each with an architect row. `ghost` has
    no ladder row, so its cost is unknown."""
    return {"transports": {"anthropic": {"costModel": "plan-quota"},
                           "anthropic-secondary": {"costModel": "plan-quota", "planOf": "anthropic"},
                           "go": {"costModel": "plan-quota"},
                           "paid": {"costModel": "marginal-usd"}},
            "models": [
                {"id": "opus-id", "alias": "opus", "transport": "anthropic", "roles": ["architect"],
                 "probation": [{"tier": "architect", "text": "planted mark", "evidenceRef": "planted"}]},
                {"id": "go-model", "alias": "go-m", "transport": "go", "roles": ["architect"]},
                {"id": "sonnet-id", "alias": "sonnet", "transport": "anthropic", "roles": ["architect", "executor"],
                 "probation": [{"tier": "executor", "text": "other tier", "evidenceRef": "planted"}]},
                {"id": "paid-id", "alias": "paid-m", "transport": "paid", "roles": ["architect"]},
                {"id": "ghost-id", "alias": "ghost", "transport": "go", "roles": ["architect"]}]}


def tier_table_cases(case):
    """`tier_table` is the one facts computation behind `for-role`; the drop-first
    behavior is proved in tests/test_tier_table.py, and the two retired CLIs name their replacement."""
    case("provider_bands exposes tier_table and no lean_candidates",
         callable(getattr(pb, "tier_table", None)) and not hasattr(pb, "lean_candidates"))
    folder = tempfile.mkdtemp(prefix="tier_table_")
    ladder = os.path.join(folder, "model_ladder_evidence.md")
    with open(ladder, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(LEAN_LADDER)
    data = lean_registry()
    rooms = {"anthropic": reading("anthropic", 22, 6.1 / 7),
             "anthropic-secondary": reading("anthropic-secondary", 60, 0.5, status="exhausted"),
             "go": reading("go", 30, 6.3 / 7)}
    got = pb.tier_table(["architect"], "anthropic", data=data, read=reader(rooms), now=NOW, ladder=ladder,
                        draw=lambda *_a: {})
    routes = [g["route"] for g in got["groups"]]
    rows = {r["alias"]: r for g in got["groups"] for r in g["rows"]}
    plans = [(p["plan"], p["left"]) for g in got["groups"] for p in g["plans"]]
    case("groups are one per route with a surviving plan, in registry order",
         routes == ["anthropic", "go"], repr(routes))
    case("a row carries its ladder cost, ± cell, effort cell and the owner's mark for this tier",
         rows["opus"]["cost"] == 5 and "+ the strongest architect" in (rows["opus"]["minus"] or "")
         and rows["opus"]["effort"] == "`high` to start" and rows["opus"]["probation"] == "planted mark",
         repr(rows.get("opus")))
    case("a dropped plan takes its plan line with it, and a surviving plan prints left",
         ("anthropic-secondary", None) not in [(p, None) for p, _ in plans]
         and ("anthropic", 78.0) in plans, repr(plans))
    case("marginal-usd rows stay out while a plan survives; `pay` lists them",
         got["payOptions"] == [] and [o["alias"] for o in pb.tier_table(
             ["architect"], "anthropic", data=data, read=reader(rooms), now=NOW, ladder=ladder,
             draw=lambda *_a: {}, pay=True)["payOptions"]] == ["paid-m"], repr(got["payOptions"]))
    stranger = pb.tier_table(["architect"], "nowhere", data=data, read=reader(rooms), now=NOW,
                             ladder=ladder, draw=lambda *_a: {})
    case("an unknown seat sets refused and returns no groups",
         bool(stranger.get("refused")) and stranger["groups"] == [], repr(stranger))


def retired_cli_cases(case):
    """`lean` and `room` exit 2 and name the command that replaced them."""
    folder = tempfile.mkdtemp(prefix="retired_cli_")
    for argv, replacement in ((["lean", "architect"], "for-role <tier>"),
                              (["room", "architect"], "for-role")):
        r = subprocess.run([sys.executable, TOOL, *argv], capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, PROVIDER_CAPACITY_CACHE=os.path.join(folder, "none.json")))
        case("CLI `%s` exits 2 naming its replacement" % argv[0],
             r.returncode == 2 and "retired" in r.stderr and replacement in r.stderr
             and "Traceback" not in r.stderr, (r.stdout + r.stderr)[-300:])


def unsupported_reading(transport):
    """provider_capacity's answer for a transport that declares `capacityUnsupported`."""
    return {"schemaVersion": 1, "transport": transport, "costModel": "plan-quota", "sourceKind": "unsupported",
            "observedAt": "2027-01-15T08:00:00Z", "status": "unsupported", "error": None, "liveFailure": None,
            "quota": None, "balance": None}


def free_cases(case):
    """A free route (`costModel: free`) spends no quota and no dollars. Its limit is its slot count, never a window."""
    data = registry(["go"], pay=("paid",))
    data["transports"]["box"] = {"costModel": "free", "capacityUnsupported": {"reason": "no account"},
                                 "maxChildren": {"count": 1, "basis": "one GPU"}}
    data["models"].append({"transport": "box", "id": "box-model-1", "alias": "box-m", "roles": ["executor"]})

    def no_read(transport, _data=None):
        if transport == "box":
            raise AssertionError("a free route has no meter to read")
        return reader({"go": reading("go", 30, 0.9)})(transport)
    row = pb.plan_room("box", data, no_read, NOW)
    case("a free route reads free with its slot count, no room and no meter read",
         row.get("free") is True and row.get("room") is None and row.get("slots") == 1 and not row.get("stale")
         and row.get("why") == "free: no quota, no charge; 1 job at a time (one GPU)", str(row))
    case("a free route outranks every plan that holds the job, quota going unused included",
         pb.pick_key(row) > pb.pick_key({"room": 9.0, "unusedAtReset": {"pct": 90.0, "daysLeft": 0.1}})
         and pb.pick_key(row) > pb.pick_key({"room": 99.0}), str(row))
    got = pb.pick("executor", data=data, now=NOW, read=no_read)
    case("pick keeps a plan with room for a fixed row and names the free route",
         got["transport"] == "go" and "box free: no quota, no charge" in got["reason"], str(got)[:400])
    got = pb.pick("executor", data=data, now=NOW, read=reader({"go": reading("go", 100, 0.5, status="exhausted")}))
    case("with no plan left pick names the free route ahead of a pay-per-token row",
         got["transport"] == "box" and got["reason"].startswith("box free"), str(got)[:400])
    case("a free route is no plan-quota transport", "box" not in pb.plan_quota_transports(data))


def unmetered_cases(case):
    """An unmetered plan: plan-quota plus `capacityUnsupported`. Its room is unknowable, so it never ranks as
    roomy, and it is marked so placement leaves the decision to the launcher's own gate."""
    data = registry(["go", "agy"], pay=())
    data["transports"]["agy"]["capacityUnsupported"] = {"reason": "no headless quota reader"}
    row = pb.plan_room("agy", data, reader({"agy": unsupported_reading("agy")}), NOW)
    case("an unmetered plan reads unmetered with no room",
         row.get("unmetered") is True and row.get("room") is None
         and str(row.get("why", "")).startswith("unmetered: no headless quota reader"), str(row))
    got = pb.pick("executor", data=data, now=NOW,
                  read=reader({"go": reading("go", 30, 0.9), "agy": unsupported_reading("agy")}))
    case("pick never ranks an unmetered plan over a readable one",
         got["transport"] == "go" and any(r["transport"] == "agy" and r.get("unmetered") for r in got["ranked"]),
         str(got)[:400])
    row = pb.plan_room("agy", data, reader({}), NOW)
    case("an unmetered plan reads unmetered with no cached reading (a cache-only reader)",
         row.get("unmetered") is True and not row.get("stale"), str(row))
    marginal = registry(["go"], pay=("free",))
    marginal["transports"]["free"]["capacityUnsupported"] = {"reason": "no amount endpoint"}
    row = pb.plan_room("free", marginal, reader({"free": dict(unsupported_reading("free"), costModel="marginal-usd")}), NOW)
    case("a marginal-usd capacityUnsupported transport is not an unmetered plan",
         not row.get("unmetered") and row.get("room") is None, str(row))
    data["transports"]["agy"].pop("capacityUnsupported")
    row = pb.plan_room("agy", data, reader({"agy": unknown_reading("agy")}), NOW)
    case("a plan-quota probe answering unknown still reads unreadable",
         not row.get("unmetered") and str(row.get("why", "")).startswith("unreadable"), str(row))


def report(cases):
    failed = [n for n, ok, _d in cases if not ok]
    for name, ok, detail in cases:
        print(("ok   " if ok else "FAIL ") + name + ("" if ok else "   [%s]" % detail[:500]))
    print("\n%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
