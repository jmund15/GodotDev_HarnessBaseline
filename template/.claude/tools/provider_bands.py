#!/usr/bin/env python3
"""Read every plan-quota transport's OWN band and room: the facts a dispatch weighs to choose who pays.

A `free` transport spends no quota and no dollars, so it has no band, room or meter: its facts are
its slot count and its reason (`free_text`), and a placement takes its open slot ahead of any plan
(`pick_key`).

A plan's ROOM is the share of its routing window's allowance left over the share of that window's
time left: `(100 - usedPercent) / (100 x fraction of the window left)`. 1.0 is even pace, the rate
the plan can spend at until its reset. `pick` ranks a plan by its routing window's room: that
window's unused share is what expires at its reset. Every other window is a capacity gate, never a
rank: a job goes only where every window holds it (`fits`), and using a short window up early does
not lower a plan's weekly rank.
A spent window of any length drops the plan as exhausted. Unlike pace or run-out, room does not
punish an early burst:
20% used in the first 5% of a week leaves room 0.84. Bands (`quota_bands.py`) stay the pacing
signal; room is weighed with fit and cost in the model ladder's selection line, never read as a pick.

`pick(tier, session_plan)` ranks by `pick_key` every live plan that can pay for a row claiming the tier:
the row's transport and each plan whose `planOf` names it (`model_registry.plans_of`). An exhausted
or dispatch-floor plan drops out, named with why; a plan whose meter cannot be read is unknown and
decides nothing, so the launcher's own gate decides. The session's own
plan is a candidate like any other and wins a tie, since it saves a hop and a cold start. With no
plan left it names a fit free route, and the fit `marginal-usd` rows come back as `payOptions`. A
free route never outranks a plan here: the rows of a tier are no equals, and only a job that lists
both rows says they are (`sidecar_fanout.place_job`). Its top row is a computed choice,
so only a tool choosing which plan pays for one fixed row reads it (the bench's launcher choice);
a dispatch-facing caller reads `facts` (every plan in registry order, no choice): `room_facts`,
`hooks/workflow_provider_guard._cross_plan_route` and the `room` CLI.

FAIL POSTURE: every failure returns an empty/None reading. A budget advisory that raises
would block a dispatch over a hint, and a probe that spawns a subprocess has many ways to
fail that have nothing to do with the allowance it was asked about.

Provider-capacity execution, cache freshness and fallback live in `provider_capacity.py`.

Human-readable plan entries show quota left, time left, and for the routing window the share its recent
rate leaves unused at the reset (`unused_at_reset`), never a bare ratio.

CLI:
    provider_bands.py list                      each plan-quota transport's band and pressure, or the reader's stated reason
    provider_bands.py probe <transport>          one transport's routing-band view as JSON
    provider_bands.py pick <tier> --json         the most-room plan, for a tool choosing a plan for a fixed row
    provider_bands.py warm <transport>...        read each transport, refreshing a missing or expired cache entry
    provider_bands.py first [<plan> --until <ISO time with zone> | --clear]
                                                 the owner's order to put jobs on one plan first, on this machine; bare prints it

`for-role` in `model_registry.py` owns the pick-facing rows; `tier_table` here is its one facts
computation. `room` and `lean` are retired and name that command.
"""
import json
import os
import sys
import time
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cli_usage import usage  # noqa: E402
import exhausted_marker  # noqa: E402
import model_registry  # noqa: E402
import provider_capacity  # noqa: E402
import quota_bands  # noqa: E402
try:
    import usage_samples  # noqa: E402
except Exception:  # no sample reader: every projection falls back to a bound or the average
    usage_samples = None
try:
    import transcript_usage  # noqa: E402
except Exception:  # no ledger reader: every job's drain is the default
    transcript_usage = None

DEFAULT_TTL_S = 600  # compatibility parameter; provider_capacity owns freshness
USED_RESOLUTION = 1.0  # percentage points: providers report usedPercent in whole percents
RECENT_HORIZON_S = 86400.0  # recent use is the plan's last day of samples, never its early burst
RECENT_MIN_SPAN_S = 3600.0  # two samples closer than this cannot state a rate
# A day of use, to the sampler's hour, holds its rhythm of work and sleep, so a rate over that span forecasts any
# time left; a rate over less forecasts no further than its span.
RATE_FULL_SPAN_S = RECENT_HORIZON_S - RECENT_MIN_SPAN_S
RESET_TOLERANCE_S = 900.0  # samples of one period agree on its reset to within this
SAMPLES_TTL_S = 30.0  # one prompt reads many plans, so the samples file is read once per turn
_SAMPLES_CACHE = {"at": None, "rows": []}
# What one sidecar job is assumed to take from one window of its plan, in percentage points, when no history
# measures it. Room is a pace ratio and says nothing about a burst: on 2026-10-14 a 5h window at 24% left read room
# 0.97, 13 jobs went to it, and 6+ hit the limit within 15 minutes (about 4 points a job). Thin basis: one burst.
JOB_DRAIN_PCT = float(os.environ.get("SIDECAR_JOB_DRAIN_PCT") or 4)
# A job's expected drain is its plan's recorded points per list-price dollar (`plan_rate`) times what finished jobs of
# its model, effort and shape cost at DRAIN_QUANTILE (`job_usd`). Priced from only the jobs finished before it started, a
# job's list cost fell at or under the 0.75 quantile for 55% to 80% of jobs per plan on the shape group, and the median
# priced/actual ratio was 1.32, so it reads high (9,203 finished ledger jobs over six plans; commit message holds the backtest).
DRAIN_QUANTILE = 0.75
# Fewer than five jobs make the 0.75 quantile their maximum, which is an anecdote; the group widens instead.
GROUP_MIN_JOBS = 5
# A plan window is priced by what its own recent jobs of the group cost, because a plan's work changes: on
# 2026-11-08 codex five_hour priced every sol-high-author job at the lifetime 0.75 quantile ($4.25, 48.9 points)
# while the three jobs finished in the preceding five hours cost $0.32, $0.43 and $0.72 (8.3 points at the plan's
# 11.5 points/$), and a four-job wave that drew 4 to 17 points a job launched one at a time. The horizon is the
# window being priced, so a five-hour window reads five hours of finished jobs and a weekly window reads a week;
# its length is the window's own `windowDurationMins`, since the name spells no fixed one (Codex's `primary` and
# Go's `thirty_day` are 30 days).
# One finished job inside the window is a single job's anecdote; the whole history prices it until two have run.
RECENT_MIN_JOBS = 2
# A rate from fewer reset periods is one burst's rate. Thin: the plans with the fewest each have four.
RATE_MIN_PERIODS = 3
_LEDGER_CACHE = {"at": None, "rows": []}
_drain_cache = {}

def probe(transport, data=None):
    """Read normalized capacity (`provider_capacity.reading`: cache first) and return its routing-band view.

    Two pressures, because two decisions read them: `pressure` is the BINDING window's pace (the
    cap that will actually stop work) and stays the displayed number, while `routingPressure` and
    `runoutRatio` come from the window that supplied `routingBand`, which is the only window whose
    numbers a routing comparison may weigh. They are the same row on Go (its routing band follows
    its tightest window) and differ on Anthropic/Codex (weekly routing, five-hour binding).
    """
    try:
        capacity = provider_capacity.reading(transport, data=data)
    except Exception:
        return None
    quota = capacity.get("quota") if isinstance(capacity, dict) else None
    if not isinstance(quota, dict):
        return None
    view = provider_capacity.routing_view(capacity)
    if not view:
        return None
    return {
        "transport": transport,
        "band": view["band"],
        "pressure": view["binding"].get("pressure"),
        "routingWindow": quota.get("routingWindow"),
        "routingPressure": view["routing"].get("pressure"),
        "runoutRatio": view["routing"].get("runoutRatio"),
        "planType": capacity.get("planType"),
        "sourceKind": capacity.get("sourceKind"),
        "observedAt": capacity.get("observedAt"),
    }


def reading(transport, ttl=DEFAULT_TTL_S, data=None):
    """Compatibility entry point; provider_capacity owns the only cache and freshness policy."""
    _ = ttl
    return probe(transport, data)


def plan_quota_transports(data=None):
    """Plans that spend a plan allowance, whose route has at least one selectable model, whose
    own status is not unavailable.

    A plan with no available model is out of consideration entirely -- advising a route
    to it would name a launcher that refuses at its own availability gate.
    """
    data = data if data is not None else model_registry.load()
    live = {m["transport"] for m in model_registry.available_models(data)}
    out = []
    for name, cfg in (data.get("transports") or {}).items():
        if model_registry.route_of(name, data) not in live:
            continue
        if ((cfg or {}).get("status") or {}).get("state") == "unavailable":
            continue
        try:
            if model_registry.cost_model_for(name, data) == "plan-quota":
                out.append(name)
        except Exception:
            continue
    return sorted(out)


def room(window, now=None):
    """The window's room, `(100 - usedPercent) / (100 x fraction of its time left)`, or None.

    None when the window cannot say: no used share, no length, no reset, or a reset already
    passed (the reading predates the window it describes). A dormant window (0% used, no reset)
    has its whole allowance and its whole time ahead, so its room is 1.0.
    """
    if not isinstance(window, dict):
        return None
    now = time.time() if now is None else now
    used = window.get("usedPercent")
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
        return None
    reset = provider_capacity._epoch(window.get("resetsAt"))
    minutes = window.get("windowDurationMins")
    if reset is None:
        return 1.0 if used == 0 else None
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        return None
    left = (reset - now) / (minutes * 60.0)
    if left <= 0:
        return None
    return (100.0 - used) / (100.0 * min(left, 1.0))


def _samples():
    """The plan-usage samples, read at most once per SAMPLES_TTL_S."""
    now = time.time()
    if _SAMPLES_CACHE["at"] is not None and now - _SAMPLES_CACHE["at"] < SAMPLES_TTL_S:
        return _SAMPLES_CACHE["rows"]
    rows = usage_samples.read()
    _SAMPLES_CACHE.update(at=now, rows=rows)
    return rows


def _recent_rate(transport, window, now, samples):
    """(rate in percentage points per second, span in seconds the samples cover) from the plan's own samples
    of `window` in the current reset period over the last day; None when the samples cannot state one.

    The rate is the least-squares slope of `used` over time. The reset filter confines the samples to one
    period, and within one a dip of up to `USED_RESOLUTION` is two writers rounding one plan apart. A fall of
    more is the plan's usage given back with its reset time unchanged (2026-11-10: 99 to 55): the samples
    before it describe a spend that no longer counts, and a slope fitted across the step reads negative and
    clamps to an idle plan, so the rate is measured from the fall on."""
    reset = provider_capacity._epoch(window.get("resetsAt"))
    rows = []
    for s in samples or []:
        if not isinstance(s, dict) or (window.get("name") and s.get("window") != window.get("name")):
            continue
        if usage_samples.plan_of(s) != transport:
            continue
        ts, used = s.get("ts"), s.get("used")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        if not now - RECENT_HORIZON_S <= ts <= now + 300:
            continue
        seen_reset = provider_capacity._epoch(s.get("resets_at"))
        if reset is None or seen_reset is None or abs(seen_reset - reset) > RESET_TOLERANCE_S:
            continue
        rows.append((float(ts), float(used)))
    rows.sort()
    peak, start = float("-inf"), 0
    for i, (_ts, used) in enumerate(rows):
        if used < peak - USED_RESOLUTION:
            start, peak = i, used
        peak = max(peak, used)
    rows = rows[start:]
    span = max(r[0] for r in rows) - min(r[0] for r in rows) if rows else 0.0
    if len(rows) < 2 or span < RECENT_MIN_SPAN_S:
        return None
    mean_ts = sum(r[0] for r in rows) / len(rows)
    mean_used = sum(r[1] for r in rows) / len(rows)
    spread = sum((r[0] - mean_ts) ** 2 for r in rows)
    return max(0.0, sum((r[0] - mean_ts) * (r[1] - mean_used) for r in rows) / spread), span


def _bound_rate(window, windows, now):
    """(rate, source window name) capped by the closest shorter window with an hour of elapsed time,
    or None. A shorter window's cap is never larger than a longer one's, so its used share over its
    elapsed time bounds how fast the longer window can be draining."""
    longer = window.get("windowDurationMins")
    if isinstance(longer, bool) or not isinstance(longer, (int, float)) or longer <= 0:
        return None
    best = None
    for other in windows or []:
        if not isinstance(other, dict) or other is window:
            continue
        minutes, used = other.get("windowDurationMins"), other.get("usedPercent")
        reset = provider_capacity._epoch(other.get("resetsAt"))
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 < minutes < longer:
            continue
        if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
            continue
        if reset is None or reset <= now:
            continue
        elapsed = minutes * 60.0 - (reset - now)
        if elapsed < RECENT_MIN_SPAN_S:
            continue
        if best is None or minutes > best[0]:
            best = (minutes, used / elapsed, other)
    return None if best is None else (best[1], window_name(best[2]))


def _idle(transport, window, now, samples):
    """True when the plan's own samples of `window` over the last day (`RECENT_HORIZON_S`, any reset period) are at
    least two, an hour or more apart (`RECENT_MIN_SPAN_S`), and every one reads 0% used: no use is observed."""
    seen = []
    for s in samples or []:
        if not isinstance(s, dict) or (window.get("name") and s.get("window") != window.get("name")):
            continue
        if usage_samples is None or usage_samples.plan_of(s) != transport:
            continue
        ts, used = s.get("ts"), s.get("used")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not now - RECENT_HORIZON_S <= ts <= now + 300:
            continue
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        if used != 0:
            return False
        seen.append(float(ts))
    return len(seen) >= 2 and max(seen) - min(seen) >= RECENT_MIN_SPAN_S


def unused_at_reset(transport, window, now=None, samples=None, windows=None):
    """{pct, basis, daysLeft} for `window`: the share of its allowance the plan's recent rate leaves
    at its reset, or None when the window cannot say (no used share, length or future reset).

    `idle`: a window at 0% used that is dormant (no reset: no use has started it) or whose plan's own samples
    show no use over the last day (`_idle`) forecasts its whole allowance unused, whatever its elapsed time. A
    window whose length starts at first use reads 0% with a reset a full window away for as long as it idles,
    and each idle day of it is allowance lost. A window that just rolled on a plan that spent in the day before
    is not idle: it has no forecast until its own elapsed time states a rate. `daysLeft` of a dormant window
    is its whole length.

    A window ahead of even pace (`ahead_of_pace`: its used share is more than the share of the window gone) leaves
    nothing, whatever its last day's rate: `pct` is 0 and `basis` `pace`. A quiet day after an early burst is a
    pause in the spend; the rate refines the plain pace and never contradicts it.

    `basis` is the shortest honest one that applies. A rate needs a span of `RATE_FULL_SPAN_S` or the time left,
    whichever is shorter: with a shorter span the next basis is tried, and with the window's own elapsed time also
    shorter the answer is None. `recent`: the plan's own samples of this window,
    in its current reset period, over the last day (`RECENT_HORIZON_S`), at least two an hour apart;
    rate is their change in `used` over time. With no such samples, `average` is the window's own
    used share over its elapsed time, and `bound` replaces it when `_bound_rate`'s cap from the
    closest shorter window (`from` names it) is lower: a cap above the average says nothing. `pct` is `left - rate x time left`, clamped to the allowance left.
    `samples` defaults to `_samples()`; `windows` defaults to the plan's cached reading."""
    if not isinstance(window, dict):
        return None
    now = time.time() if now is None else now
    used = window.get("usedPercent")
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
        return None
    reset = provider_capacity._epoch(window.get("resetsAt"))
    minutes = window.get("windowDurationMins")
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        return None
    if reset is None and quota_bands.dormant_band(used, None):
        return {"pct": 100.0, "basis": "idle", "daysLeft": minutes / 1440.0}
    if reset is None or reset <= now:
        return None
    if used == 0 and _idle(transport, window, now, _samples() if samples is None else samples):
        return {"pct": 100.0, "basis": "idle", "daysLeft": (reset - now) / 86400.0}
    if windows is None:
        try:
            windows = ((provider_capacity.cached(transport) or {}).get("quota") or {}).get("windows")
        except Exception:
            windows = None
    left = 100.0 - used
    time_left = reset - now
    if minutes * 60.0 - time_left < RECENT_MIN_SPAN_S:
        return None  # a window that just rolled says nothing about the rate it will spend at
    elapsed = minutes * 60.0 - time_left
    if ahead_of_pace(window, now):
        return {"pct": 0.0, "basis": "pace", "daysLeft": time_left / 86400.0}
    recent = _recent_rate(transport, window, now, _samples() if samples is None else samples)
    basis, source = "recent", None
    needed = min(RATE_FULL_SPAN_S, time_left)
    if recent is not None and recent[1] >= needed:
        rate = recent[0]
    elif elapsed < needed:
        return None
    else:
        rate, basis = used / elapsed, "average"
        bound = _bound_rate(window, windows, now)
        if bound is not None and bound[0] < rate:
            rate, source, basis = bound[0], bound[1], "bound"
    projection = {"pct": min(left, max(0.0, left - rate * time_left)), "basis": basis,
                  "daysLeft": time_left / 86400.0}
    if source:
        projection["from"] = source
    return projection


def spare_pct(row_or_projection):
    """The whole-percent share of a plan's allowance projected unused at its reset, or None below
    `USED_RESOLUTION`. Takes a `unused_at_reset` projection or a row carrying one as `unusedAtReset`."""
    projection = row_or_projection
    if isinstance(projection, dict) and "unusedAtReset" in projection:
        projection = projection["unusedAtReset"]
    pct = projection.get("pct") if isinstance(projection, dict) else None
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or round(pct) < USED_RESOLUTION:
        return None
    return int(round(pct))


def unused_text(projection):
    """The one clause for quota forecast to expire: `~N% on course to go unused at its reset in Dd`, or
    "" below `USED_RESOLUTION`. Every surface that says this fact calls it, so one reading reads the
    same way everywhere and the reset rides with the share."""
    pct = spare_pct(projection)
    if pct is None:
        return ""
    days = projection.get("daysLeft") if isinstance(projection, dict) else None
    when = " in %.1fd" % days if isinstance(days, (int, float)) and not isinstance(days, bool) else ""
    return "~%d%% on course to go unused at its reset%s" % (pct, when)


def _unused_clause(plan, capacity, window, now):
    """The routing window's `unused_text` clause, else ""."""
    quota = (capacity or {}).get("quota") or {}
    name = quota.get("routingWindow")
    if not name or window.get("name") != name:
        return ""
    projection = unused_at_reset(plan, window, now, windows=quota.get("windows") or [])
    text = unused_text(projection)
    return ", " + text if text else ""


def read_capacity(transport, data=None, live=True):
    """A transport's normalized reading: the fresh cache first, else `provider_capacity.reading` when `live`
    (itself cache-first, one live read per transport at a time). A cached refusal is never served from here:
    `provider_capacity.BLOCKING` readings are confirmed live, or left to the launcher's preflight when not `live`."""
    got = provider_capacity.cached(transport, data=data)
    if got is not None and got.get("status") in provider_capacity.BLOCKING:
        got = None
    if got is None and live:
        got = provider_capacity.reading(transport, data=data)
    return got


def _usable(w):
    """Points left before the launcher's dispatch floor: the launcher refuses a job once a window reaches it,
    so a window's room ends there."""
    floor = w.get("dispatchFloorPercent")
    return (floor if isinstance(floor, (int, float)) and not isinstance(floor, bool) else 100.0) - w["usedPercent"]


def _window_facts(windows):
    """Each readable window's {name, headroom, resetsAt, minutes}, the units a job's fit is priced in."""
    return [{"name": w.get("name"), "headroom": _usable(w),
             "resetsAt": provider_capacity._epoch(w.get("resetsAt")),
             "minutes": w.get("windowDurationMins")}
            for w in windows
            if isinstance(w.get("usedPercent"), (int, float)) and not isinstance(w["usedPercent"], bool)]


def _long_room(windows, now):
    """(room, name) of the plan's longest readable window, the quota that is scarce over days, or (None, None).
    A plan's routing window can be a short one; this is what survives a short window's reset."""
    timed = [w for w in windows
             if isinstance(w.get("windowDurationMins"), (int, float))
             and not isinstance(w.get("windowDurationMins"), bool) and w["windowDurationMins"] > 0]
    if not timed:
        return None, None
    longest = max(timed, key=lambda w: w["windowDurationMins"])
    return room(longest, now), longest.get("name")


def reopen(row, now=None):
    """{room, at, window} when a plan row's only shortfall is a short window that resets: every window with no
    headroom left is shorter than the row's longest window and has a future reset, and the longest window still
    has room. `room` is that longest window's room (the quota that is scarce over days) and `at` the earliest
    such reset. None when the row holds now, is unreadable, or is blocked by its longest window."""
    if not isinstance(row, dict):
        return None
    windows = row.get("windows")
    if not isinstance(windows, list) or len(windows) < 2:
        return None
    longest = max(windows, key=lambda w: w.get("minutes") or 0)
    span = longest.get("minutes") or 0
    if span <= 0:
        return None
    short = [w for w in windows
             if isinstance(w.get("headroom"), (int, float)) and not isinstance(w.get("headroom"), bool)
             and w["headroom"] <= 0]
    if not short:
        return None
    now = time.time() if now is None else now
    for w in short:
        reset = w.get("resetsAt")
        if w is longest or (w.get("minutes") or 0) >= span:
            return None
        if isinstance(reset, bool) or not isinstance(reset, (int, float)) or reset <= now:
            return None
    value = row.get("longRoom")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return {"room": value, "at": min(w["resetsAt"] for w in short),
            "window": min(short, key=lambda w: w["resetsAt"]).get("name"),
            "longWindow": row.get("longWindow")}


def is_free(transport, data):
    """True for a transport that spends neither plan quota nor dollars (registry `costModel: free`)."""
    return ((((data or {}).get("transports") or {}).get(transport)) or {}).get("costModel") == "free"


def slots_text(slots):
    return "%d job%s at a time" % (slots, "" if slots == 1 else "s")


def free_text(transport, data):
    """(slots, text) of a free transport: `maxChildren`'s count (None: no cap) and the line its limit reads as. With
    no cap the limit is the service's own, so the text carries its `capacityUnsupported` reason."""
    cap = model_registry.child_cap(transport, data)
    if cap:
        return cap[0], "free: no quota, no charge; %s (%s)" % (slots_text(cap[0]), cap[1].rstrip("."))
    cfg = ((data or {}).get("transports") or {}).get(transport) or {}
    reason = (cfg.get("capacityUnsupported") or {}).get("reason") or "no amount to read"
    return None, "free: no quota, no charge; " + reason


class Verdict(NamedTuple):
    """`may_start`'s answer. `code` 0 starts; else the launcher exit code (tools/sidecar_argv.py LAUNCHER_EXITS): 10
    spent, 6 balance, 3 login refused, 8 no reading to decide on. `why` says it, `warning` names an unreadable meter
    that lets the job start, `marker` holds a usage-limit marker's own refusal lines, `window` a spent window and
    `used` that window's share and reset."""
    code: int = 0
    why: str = ""
    warning: str = ""
    marker: tuple = ()
    window: str = ""
    used: str = ""
    floor: bool = False  # the reading is at its dispatch floor, and `why` states it whole


def _used_text(window):
    """" (<name> at N% used, resets HH:MM local)" for a spent window, "" without one."""
    if not window:
        return ""
    reset = provider_capacity._epoch(window.get("resetsAt"))
    when = time.strftime("%H:%M", time.localtime(reset)) if reset is not None else "unknown"
    return " (%s at %s%% used, resets %s local)" % (window.get("name"), window.get("usedPercent"), when)


def judge(plan, reading, floor=0.0, cash=False, now=None):
    """The `Verdict` one capacity reading gives: a spent plan refuses, and on a `cash` plan so does a balance under
    `floor`; an unreadable meter is not a spent plan."""
    try:
        status = reading["status"]
        quota = reading.get("quota") or {}
        windows = [w for w in quota.get("windows") or [] if isinstance(w, dict)]
        if status == "dispatch-floor":
            return Verdict(10, provider_capacity.floor_refusal(reading, now), floor=True)
        if status == "auth-error":
            return Verdict(3, "%s authentication failed." % plan)
        if status == "insufficient":
            return Verdict(6, "%s balance is insufficient." % plan)
        if status in provider_capacity.UNREADABLE:
            reason = " ".join(str((reading.get("error") or {}).get("message") or "").split())
            return Verdict(warning=reason or provider_capacity.reason_text(reading) or "%s capacity is %s"
                           % (plan, status))
        if status not in ("available", "exhausted", "unsupported"):
            return Verdict(8, "unknown provider capacity status '%s'." % status)
        spent = next((w for w in windows if quota_bands.is_exhausted(w.get("usedPercent"), quota.get("credits"))), None)
        if status == "exhausted" or spent:
            name = (quota.get("bindingWindow") if status == "exhausted" else None) or (spent or {}).get("name")
            return Verdict(10, "%s plan allowance is exhausted." % plan, window=name or "",
                           used=_used_text(next((w for w in windows if w.get("name") == name), None)))
        if cash and floor > 0:
            amount = (reading.get("balance") or {}).get("amount")
            if amount is None:
                return Verdict(8, "provider capacity has no required balance.")
            if float(amount) < floor:
                return Verdict(6, "balance $%s is below the $%.1f floor." % (amount, floor))
        return Verdict()
    except (KeyError, AttributeError, TypeError, ValueError, StopIteration):
        return Verdict(8, "provider capacity output is malformed.")


def may_start(plan, data=None, *, floor=0.0, cash=False, read=None):
    """May a job start on `plan` now. Every start asks this: the runner just before a child, the native Workflow route
    before a dispatch, and placement through `judge` on the reading it ranks."""
    marker = exhausted_marker.refusal(plan, data=data)
    if marker:
        return Verdict(10, marker[0], marker=tuple(marker))
    try:
        reading = read(plan, data) if read else provider_capacity.reading(plan, data=data)
    except Exception as exc:
        return Verdict(8, "the provider capacity read failed (%s)." % exc)
    return judge(plan, reading, floor, cash)


def _marked(transport, reading, now):
    """A plan row's `why` while a marker holds the plan, else ""."""
    found = exhausted_marker.standing(transport, capacity=reading, now=now)
    if not found:
        return ""
    kind = "a failed-login" if found[0].get("reason") == "auth" else "a usage-limit"
    return "%s marker holds it until %s" % (kind, reset_text(found[1], now))


def plan_room(transport, data, read, now):
    """{transport, room, window, left, headroom, headroomWindow, headroomResetsAt, windows, longRoom, longWindow, daysLeft, planType, unusedAtReset when it projects} for a plan with allowance left, else
    {transport, room: None, why, windows, longRoom, longWindow} for a readable plan a window drops (exhausted or
    at its dispatch floor); {transport, room: None, unmetered: True, why} for a plan-quota transport that declares
    `capacityUnsupported`; {transport, room: None, free: True, slots, why} for a free one, which is never read;
    `stale: True` when the reader had no fresh reading at all. `headroom` is the window with
    the fewest points left; `windows` lists every window's own {name, headroom, resetsAt, minutes}, because points
    of two windows are different units and a job's draw is priced per window; `longRoom` is the room of the longest
    window, which survives a short window's reset."""
    cfg = ((data or {}).get("transports") or {}).get(transport) or {}
    unmetered = cfg.get("costModel") == "plan-quota" and isinstance(cfg.get("capacityUnsupported"), dict)
    got = failed = None
    if not (is_free(transport, data) or unmetered):
        try:
            got = read(transport, data)
        except Exception as exc:
            failed = str(exc)[:120] or type(exc).__name__
    if not isinstance(got, dict):
        held = _marked(transport, None, now)  # no reading: only a marker can hold it
        if held:
            return {"transport": transport, "room": None, "why": held}
        if is_free(transport, data):
            slots, why = free_text(transport, data)
            return {"transport": transport, "room": None, "free": True, "slots": slots, "why": why}
        if unmetered:
            # The registry says no reader can measure this allowance. It never ranks as roomy, and its launcher's own
            # gate decides.
            return {"transport": transport, "room": None, "unmetered": True,
                    "why": "unmetered: " + (cfg["capacityUnsupported"].get("reason") or "no quota reader")}
        if failed:
            return {"transport": transport, "room": None, "why": "unreadable: %s" % failed}
        return {"transport": transport, "room": None, "stale": True, "why": "warming: no fresh reading"}
    status = got.get("status")
    quota = got.get("quota") if isinstance(got.get("quota"), dict) else {}
    windows = [w for w in quota.get("windows") or [] if isinstance(w, dict)]
    facts = _window_facts(windows)
    long_value, long_name = _long_room(windows, now)
    name = quota.get("routingWindow")
    spent = judge(transport, got, now=now)
    refused = _marked(transport, got, now)
    if not refused and spent.code == 10:
        refused = (spent.why if status == "dispatch-floor" else
                   "exhausted" if status == "exhausted" or spent.window == name else
                   "exhausted: %s window" % spent.window)
    if not refused and spent.code in (3, 6):
        refused = spent.why
    if refused:
        return {"transport": transport, "room": None, "why": refused,
                "windows": facts, "longRoom": long_value, "longWindow": long_name}
    if status in provider_capacity.UNREADABLE:
        # The reader states why it cannot read: that reason is the whole answer, in the words every
        # other surface prints. A warm cannot change it, so it is never called `warming`.
        return {"transport": transport, "room": None,
                "why": "unreadable: " + (provider_capacity.reason_text(got) or "status %s" % status)}
    if status != "available":
        cause = str((got.get("error") or {}).get("message") or "") if isinstance(got.get("error"), dict) else ""
        return {"transport": transport, "room": None,
                "why": "unreadable: status %s" % status + (": %s" % cause if cause else "")}
    window = next((w for w in windows if w.get("name") == name), None)
    if window is None:
        return {"transport": transport, "room": None, "why": "unreadable: no routing window"}
    value = room(window, now)
    if value is None:
        return {"transport": transport, "room": None,
                "why": "unreadable: routing window %s has no used share, length or future reset" % name}
    reset = provider_capacity._epoch(window.get("resetsAt"))

    tightest_window = min((w for w in windows
                           if isinstance(w.get("usedPercent"), (int, float)) and not isinstance(w["usedPercent"], bool)),
                          key=_usable)
    row = {"transport": transport, "room": value, "window": name,
           "left": 100.0 - window["usedPercent"],
           "headroom": _usable(tightest_window), "headroomWindow": tightest_window.get("name"),
           "headroomResetsAt": provider_capacity._epoch(tightest_window.get("resetsAt")),
           "windows": facts,
           "longRoom": long_value, "longWindow": long_name,
           "daysLeft": (reset - now) / 86400.0 if reset is not None else None,
           "planType": got.get("planType")}
    projection = unused_at_reset(transport, window, now, windows=windows)
    if projection is not None:
        row["unusedAtReset"] = projection
    if isinstance(got.get("liveFailure"), dict):
        observed = provider_capacity._epoch(got.get("observedAt"))
        if observed is not None:
            row["age"] = int(max(0.0, now - observed))
    return row


def spent_reset(capacity):
    """Epoch of the latest reset among a reading's windows that are 100% used, else None: when a spent plan has
    room again."""
    windows = ((capacity or {}).get("quota") or {}).get("windows") or []
    resets = [provider_capacity._epoch(w.get("resetsAt")) for w in windows
              if isinstance(w, dict) and isinstance(w.get("usedPercent"), (int, float))
              and not isinstance(w["usedPercent"], bool) and w["usedPercent"] >= 100]
    return max((r for r in resets if r is not None), default=None)


def ahead_of_pace(window, now):
    """True when a window's allowance left falls short of its time left by more than `USED_RESOLUTION`: it has
    spent faster than time. The routing window that is ahead leaves nothing unused at its reset
    (`unused_at_reset`); any other window is a capacity gate (`fits`), never a rank."""
    value = room(window, now)
    if value is None or value >= 1.0:
        return False
    left = 100.0 - window["usedPercent"]
    return value == 0 or left / value - left > USED_RESOLUTION


def rank_room(row):
    """The room a plan ranks by: its routing window's. A short window gates the job (`fits`); using it up
    early never lowers the plan's weekly rank."""
    return row["room"]


def row_windows(row):
    """The `{name, headroom, resetsAt}` of each window a plan row can price a job on: its `windows`, else the one
    `headroom` it states, else none (the launcher's own gate decides)."""
    if isinstance(row.get("windows"), list):
        return row["windows"]
    headroom = row.get("headroom")
    if isinstance(headroom, bool) or not isinstance(headroom, (int, float)):
        return []
    return [{"name": row.get("headroomWindow"), "headroom": headroom, "resetsAt": row.get("headroomResetsAt")}]


def fits(row, committed_pct, drain_pct):
    """True while a window's `headroom` holds the `committed_pct` points of the jobs already on the plan and this
    job's `drain_pct`; a plan holds a job while each of its windows does (`row_windows`). A row with no `headroom` reading fits: its launcher's own gate decides."""
    headroom = row.get("headroom")
    return not isinstance(headroom, (int, float)) or headroom - committed_pct - drain_pct >= 0


def plan_first_path():
    return os.path.expanduser("~/.claude/plan_first.json")


def plan_first(now=None):
    """(plan, end as an epoch) while the owner wants jobs on one plan first (`first` in the CLI), else None: unset,
    unreadable or past its end. One file per machine, so every project's fan-out follows it and none has to remember
    it. It orders the plans that hold a job and admits none: a full plan is still passed over."""
    try:
        with open(plan_first_path(), encoding="utf-8") as fh:
            wish = json.load(fh)
        plan, until = str(wish["plan"]), float(wish["until"])
    except Exception:
        return None
    return (plan, until) if (time.time() if now is None else now) < until else None


def pick_key(row, now=None):
    """Sort key (best last) among the plans that hold the job (`fits`): (route group, forecast group, forecast
    unused share, room). The plan the owner wants first (`plan_first`) leads. Then a free route ranks first: it spends nothing, where unused quota is only a forecast another
    job may still spend. Then a plan whose quota projects `USED_RESOLUTION` or more unused at its reset ranks above
    one that does not: that quota is lost at the reset either way. Inside that group the plan forecast to lose the
    larger share of its allowance (`spare_pct`, whole percents) pays, so an idle plan (100%) is spent first and a
    plan in use shares work by its pace; the weekly room (`rank_room`) breaks a tie. The other plans rank by room
    alone. A plan ahead of its pace forecasts nothing unused and never joins the forecast group."""
    wish = plan_first(now)
    if wish and row.get("transport") == wish[0]:
        return (3, 0, 0, rank_room(row))
    if row.get("free"):
        return (2, 0, 0, 0.0)
    share = spare_pct(row)
    if share is not None:
        return (1, 1, share, rank_room(row))
    return (1, 0, 0, rank_room(row))


def ledger_job(row):
    """A finished job from a spend-ledger row: {plan, start, end, usd, model, effort, shape, truncated}, else None
    for a row that is not plan-quota or carries no priced list cost. `usd` is list price, which carries each token
    type's relative cost and is never spend; `truncated` marks a job a usage limit cut short."""
    if not isinstance(row, dict) or row.get("costModel") != "plan-quota" or not isinstance(row.get("transport"), str):
        return None
    usd = row.get("costUSD")
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd <= 0 or transcript_usage is None:
        return None
    end = transcript_usage.parse_ts(row.get("timestamp"))
    if end is None:
        return None
    duration = row.get("durationMs")
    span = duration / 1000.0 if isinstance(duration, (int, float)) and not isinstance(duration, bool) else 0.0
    model = next((row[k] for k in ("requestedModel", "servedModel") if isinstance(row.get(k), str)), None)
    return {"plan": row["transport"], "start": end - span, "end": end, "usd": float(usd), "model": model,
            "effort": row.get("effort"),
            "shape": (row.get("toolProfile") or {}).get("kind") or (row.get("toolProfile") or {}).get("shape"),
            "truncated": row.get("stopReason") == "provider-usage-limit"}


def _ledger_jobs():
    """Every finished plan-quota job in the sidecar spend ledger, read at most once per SAMPLES_TTL_S; [] when the
    ledger cannot be read."""
    now = time.time()
    if _LEDGER_CACHE["at"] is not None and now - _LEDGER_CACHE["at"] < SAMPLES_TTL_S:
        return _LEDGER_CACHE["rows"]
    rows = []
    if transcript_usage is not None:
        try:
            records = transcript_usage.ledger_records(transcript_usage.sidecar_ledger_path())
            rows = [job for job in map(ledger_job, records) if job]
        except Exception:
            rows = []
    _LEDGER_CACHE.update(at=now, rows=rows)
    return rows


def plan_rate(plan, window, jobs, samples):
    """(points per list-price dollar, reset periods used) of `plan`'s `window`: over each reset period of its
    samples that spans `RECENT_MIN_SPAN_S` and rose, the rise in `used` against the list cost of the plan's jobs that
    began and ended between the period's first and last sample. The rate is None below `RATE_MIN_PERIODS` periods.
    It reads high: a use of the plan with no ledger row (an interactive session) lands in the rise."""
    plan_of = usage_samples.plan_of if usage_samples is not None else (lambda s: s.get("plan") or s.get("provider"))
    points = sorted((s["ts"], s["used"], s["resets_at"]) for s in samples or []
                    if isinstance(s, dict) and s.get("window") == window and plan_of(s) == plan
                    and all(isinstance(s.get(k), (int, float)) and not isinstance(s.get(k), bool)
                            for k in ("ts", "used", "resets_at")))
    periods = []
    for ts, used, reset in points:
        if periods and abs(periods[-1]["reset"] - reset) <= RESET_TOLERANCE_S:
            periods[-1]["points"].append((ts, used))
        else:
            periods.append({"reset": reset, "points": [(ts, used)]})
    mine = [j for j in jobs or [] if j["plan"] == plan]
    rise = cost = 0.0
    counted = 0
    for period in periods:
        (first, low), (last, high) = period["points"][0], period["points"][-1]
        usd = sum(j["usd"] for j in mine if j["start"] >= first and j["end"] <= last)
        if last - first >= RECENT_MIN_SPAN_S and high > low and usd > 0:
            rise, cost, counted = rise + (high - low), cost + usd, counted + 1
    return (rise / cost if counted >= RATE_MIN_PERIODS else None), counted


def _group_quantile(model, effort, shape, jobs, value, since=None, until=None, min_jobs=GROUP_MIN_JOBS):
    """The `DRAIN_QUANTILE` of `value(job)` over finished jobs of `model`, `effort` and `shape`: the narrowest group
    of at least `min_jobs` jobs, widening to the model and effort, then the model. None when no group is that
    large. `since` and `until` (epoch seconds) keep only jobs that ended inside them. A job a usage limit cut
    short is left out: its cost and its run are the part it ran."""
    done = [j for j in jobs or [] if not j.get("truncated") and j.get("model") == model
            and (since is None or (isinstance(j.get("end"), (int, float)) and j["end"] >= since))
            and (until is None or (isinstance(j.get("end"), (int, float)) and j["end"] <= until))]
    for group in ([j for j in done if j.get("effort") == effort and j.get("shape") == shape],
                  [j for j in done if j.get("effort") == effort], done):
        if len(group) >= min_jobs:
            ordered = sorted(value(j) for j in group)
            return ordered[min(len(ordered) - 1, int(DRAIN_QUANTILE * len(ordered)))]
    return None


def job_usd(model, effort, shape, jobs, since=None, until=None, min_jobs=GROUP_MIN_JOBS):
    """The `DRAIN_QUANTILE` list-price cost of finished jobs of `model`, `effort` and `shape` (`_group_quantile`).
    `since`, `until` and `min_jobs`: see `_group_quantile`."""
    return _group_quantile(model, effort, shape, jobs, lambda j: j["usd"],
                           since=since, until=until, min_jobs=min_jobs)


def job_span(model, effort, shape, jobs):
    """The `DRAIN_QUANTILE` run time in seconds of finished jobs of `model`, `effort` and `shape`
    (`_group_quantile`): how long a job of its group spends its drain over. None when no group is that large."""
    return _group_quantile(model, effort, shape, jobs, lambda j: j["end"] - j["start"])


def charge(drain, now, resets_at=None, started=None):
    """The points of a job's `drain` ({pct, span}) that land in a window between `now` and its `resets_at`: the
    share of the job's run still ahead of it that falls before the reset. A job that `started` before `now` has
    spent its elapsed share already, and the window's reading holds it; the next window takes what it spends after
    the reset. The whole `pct` where the group has no known `span`, and the whole run counts ahead where the job's
    start or the window's future reset is unknown: nothing proves less."""
    pct, span = drain["pct"], drain.get("span")
    if not span or span <= 0:
        return pct
    ahead = span - (max(0.0, now - started) if started is not None else 0.0)
    if resets_at is not None and resets_at > now:
        ahead = min(ahead, resets_at - now)
    return pct * max(0.0, ahead) / span


def reset_drain_cache():
    _drain_cache.clear()


def _window_minutes(plan, window, windows=None):
    """The minutes `window` spans: its `windowDurationMins` in the plan's window facts (`windows`, default the
    plan's cached reading), or None when they state no positive length. The length is the plan's own fact: a
    window's name spells no fixed one (Codex's `primary` and Go's `thirty_day` are 30 days)."""
    if windows is None:
        try:
            windows = ((provider_capacity.cached(plan) or {}).get("quota") or {}).get("windows")
        except Exception:
            windows = None
    for item in windows or []:
        if isinstance(item, dict) and item.get("name") == window:
            mins = item.get("windowDurationMins")
            if isinstance(mins, (int, float)) and not isinstance(mins, bool) and mins > 0:
                return float(mins)
            return None
    return None


def job_drain(plan, window, model, effort, shape, jobs=None, samples=None, now=None, windows=None):
    """{pct, basis, usd, rate, span, why} for one job on `plan`: the percentage points it is expected to take from
    the plan's `window`, over `span` seconds (`job_span`, None with no group). basis `measured` is `plan_rate` x
    `job_usd`: the cost of the group's jobs finished inside the window being priced (its own length,
    `windowDurationMins`, at least `RECENT_MIN_JOBS`), else of its whole history. basis `default` is
    `JOB_DRAIN_PCT`, and `why` names the missing measure. `jobs` and `samples` default to the ledger and the
    samples file, each read once per SAMPLES_TTL_S; a plan's rate is computed once per reading of them.
    `windows` defaults to the plan's cached reading's windows; `now` pins the window being priced, default the
    clock."""
    explicit = jobs is not None or samples is not None
    jobs = _ledger_jobs() if jobs is None else jobs
    samples = _samples() if samples is None else samples
    if explicit:
        rate, counted = plan_rate(plan, window, jobs, samples)
    else:
        stamp = (_LEDGER_CACHE["at"], _SAMPLES_CACHE["at"])
        if _drain_cache.get("key") != stamp:
            _drain_cache.clear()
            _drain_cache["key"] = stamp
        if (plan, window) not in _drain_cache:
            _drain_cache[(plan, window)] = plan_rate(plan, window, jobs, samples)
        rate, counted = _drain_cache[(plan, window)]
    default = {"pct": JOB_DRAIN_PCT, "basis": "default", "usd": None, "rate": rate,
               "span": job_span(model, effort, shape, jobs)}
    if not window:
        return dict(default, why="no window to measure")
    if rate is None:
        return dict(default, why="%d reset period%s of %s samples with finished %s jobs, %d needed"
                    % (counted, "" if counted == 1 else "s", window, plan, RATE_MIN_PERIODS))
    usd = None
    horizon = _window_minutes(plan, window, windows)
    if horizon is not None:
        now = time.time() if now is None else now
        usd = job_usd(model, effort, shape, jobs, since=now - horizon * 60.0, until=now, min_jobs=RECENT_MIN_JOBS)
    if usd is None:
        usd = job_usd(model, effort, shape, jobs)
    if usd is None:
        return dict(default, why="fewer than %d finished jobs of %s" % (GROUP_MIN_JOBS, model))
    return dict(default, pct=rate * usd, basis="measured", usd=usd, why=None)


def plan_rows(data=None, read=None, now=None):
    """One `plan_room` row per plan-quota transport, in registry order: the owner-facing view."""
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    return [plan_room(name, data, read or read_capacity, now) for name in plan_quota_transports(data)]


def display_windows(capacity, now=None):
    """Readable windows, worst band first and the tighter window first within a band; every window keeps
    its own row, so equal-band windows each print their own figures.

    Each row is the capacity's window plus `band`, `left` (quota left, a percent from 0 to 100) and
    `timeLeft` (window time left, a percent from 0 to 100, 100 when no reset is known).
    """
    now = time.time() if now is None else now
    quota = (capacity or {}).get("quota") or {}
    rows = []
    for window in quota.get("windows") or []:
        value = room(window, now)
        if value is None:
            continue
        used = window["usedPercent"]
        reset = provider_capacity._epoch(window.get("resetsAt"))
        band = window.get("band")
        if not band:
            _, band = quota_bands.compute_band(used, reset, window.get("windowDurationMins", 0) * 60, now)
        if quota_bands.is_exhausted(used, quota.get("credits")):
            band = quota_bands.EXHAUSTED_BAND
        elif ((capacity or {}).get("status") == "dispatch-floor"
              and window.get("name") == quota.get("bindingWindow")):
            band = "Dispatch floor"
        if band is None:
            if used != 0 or reset is not None:
                continue
            band = "On pace"
        rows.append(dict(window, band=band, left=100 - used, _room=value,
                         timeLeft=100 if reset is None else min(100, max(0, (reset - now) /
                                  (window["windowDurationMins"] * 60) * 100))))
    rows.sort(key=lambda w: (-(len(quota_bands.BANDS) if w["band"] not in quota_bands.BAND_NAMES else
                              quota_bands.band_rank(w["band"])), w["_room"]))
    if rows and (capacity or {}).get("status") == "exhausted":
        rows[0]["band"] = quota_bands.EXHAUSTED_BAND
    return rows


def window_name(window):
    """A window's display name, by its length: 30d, 7d, 5h."""
    mins = window.get("windowDurationMins") or 0
    if mins and mins % 1440 == 0:
        return "%dd" % (mins // 1440)
    if mins and mins % 60 == 0:
        return "%dh" % (mins // 60)
    return {"seven_day": "7d", "five_hour": "5h"}.get(window.get("name"), window.get("name", "window"))


def reset_text(reset, now=None):
    """HH:MMZ for a reset within a day; one further out carries its date (Oct 26 19:26Z)."""
    now = time.time() if now is None else now
    return time.strftime("%H:%MZ" if reset - now < 86400 else "%b %d %H:%MZ", time.gmtime(reset))


def reset_clause(window, now=None):
    """`resets <time>` for a Hot or Exhausted window with a known reset, else None."""
    reset = provider_capacity._epoch(window.get("resetsAt"))
    if window.get("band") not in ("Hot", "Dispatch floor", quota_bands.EXHAUSTED_BAND) or reset is None:
        return None
    return "resets " + reset_text(reset, now)


def resets_in_text(reset, now=None):
    """How long until `reset`: `3d 12h`, `3h 26m`, `22h` or `42m`, rounded to the nearest minute."""
    now = time.time() if now is None else now
    minutes = max(0, int(round((reset - now) / 60.0)))
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return "%dd %dh" % (days, hours) if hours else "%dd" % days
    if hours:
        return "%dh %dm" % (hours, mins) if mins else "%dh" % hours
    return "%dm" % mins


def window_figures(window, now=None):
    """One window's figures: `<name> <band>: <used>% used, resets in <time>`. `window` carries `usedPercent`
    as a percent from 0 to 100 (or `left`, its complement), `band`, `resetsAt` and a name or
    `windowDurationMins`; a `display_windows` row has them all."""
    now = time.time() if now is None else now
    used = window.get("usedPercent")
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        left = window.get("left")
        used = 100.0 - left if isinstance(left, (int, float)) and not isinstance(left, bool) else 0.0
    reset = provider_capacity._epoch(window.get("resetsAt"))
    band = window.get("band")
    if not band and reset is not None:
        minutes = window.get("windowDurationMins") or 0
        if minutes > 0:
            _, band = quota_bands.compute_band(used, reset, minutes * 60, now)
    if quota_bands.is_exhausted(used):
        band = quota_bands.EXHAUSTED_BAND
    text = "%s %s: %.0f%% used" % (window_name(window), band or "unknown", used)
    return text + (", resets in " + resets_in_text(reset, now) if reset is not None else "")


def plan_entry(plan, capacity, now=None, label=None):
    """`<plan> (<label>): <window figures>` for a plan's capacity reading: each `display_windows` row's
    `window_figures` (`usedPercent`, or `left` and `timeLeft`, are percents from 0 to 100). The routing
    window's figures carry `_unused_clause` when its projection reaches `USED_RESOLUTION`. A reading with no
    readable window is `band unknown`, naming the cold cache."""
    windows = display_windows(capacity, now)
    heading = plan + (" (%s)" % label if label else "")
    if (capacity or {}).get("status") == "dispatch-floor":
        return provider_capacity.floor_refusal(capacity, now) + (" (%s)" % label if label else "")
    if not windows:
        return heading + ": band unknown (cache cold; preflight probes before spend)"
    wish = plan_first(now)
    return heading + ": " + "; ".join(window_figures(w, now) + _unused_clause(plan, capacity, w, now)
                                      for w in windows) + (
        "; the owner wants jobs here first until %s" % time.strftime("%Y-%m-%d %H:%M", time.localtime(wish[1]))
        if wish and wish[0] == plan else "")


def _lead(row, capacity, now=None):
    return plan_entry(row["transport"], capacity, now, row.get("planType"))


# The cost models a job is placed on without spending dollars; `marginal-usd` rows are the pay options.
PLACED_COST_MODELS = ("plan-quota", "free")


def facts(tier, session_plan=None, data=None, read=None, now=None):
    """{tiers, plans, payOptions, capacities}: every plan that can pay for a `tier` job, in registry order, with its
    room facts and no choice among them. `tier` is a tier name or a list of them (their union: a job whose shape
    implies no tier is fit wherever its row's claimed tiers are served).

    Candidates are the live plans able to pay for an available row whose `roles` claim it, availability judged from
    `session_plan`'s route. `plans` holds each readable plan's `plan_room` row, each free route's, and each dropped
    plan with `why` (`room` None). `payOptions` lists the fit marginal-usd rows as {alias, id, transport}, and only
    when no plan has room. `read(transport, data)` returns a normalized reading; the default is `read_capacity`.
    """
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    read = read or read_capacity
    tiers = [tier] if isinstance(tier, str) else [t for t in (tier or []) if t]
    transports = data.get("transports") or {}
    seat = model_registry.route_of(session_plan, data) if session_plan in transports else None
    fit = []
    for name in tiers:
        fit += model_registry.rows_for_tier(name, data, seat=seat)
    plans, pay = [], []
    for row in fit:
        cost = (transports.get(row.get("transport")) or {}).get("costModel")
        if cost == "marginal-usd" and row not in pay:
            pay.append(row)
        if cost not in PLACED_COST_MODELS:
            continue
        for plan in model_registry.plans_of(row["transport"], data):
            if (transports.get(plan) or {}).get("costModel") == cost and plan not in plans:
                plans.append(plan)
    capacities = {}

    def captured_read(name, _data=None):
        capacities[name] = read(name, data)
        return capacities[name]

    rows = registry_order([plan_room(name, data, captured_read, now) for name in plans], data)
    options = [] if any(r["room"] is not None for r in rows) else [
        {"alias": r.get("alias"), "id": r.get("id"), "transport": r.get("transport")} for r in pay]
    return {"tiers": tiers, "plans": rows, "payOptions": options, "capacities": capacities}


def pick(tier, session_plan=None, data=None, read=None, now=None):
    """{transport, room, ranked, payOptions, reason}: which plan pays for a `tier` job, the computed choice over `facts`.

    `ranked` holds every fit plan, readable ones in the fan-out's order (`pick_key`), then the
    free routes and the dropped ones with `why`. The returned `transport` is the PAYING PLAN, which can
    differ from the row's transport: a free route when no fit plan has room, None when there is none either.
    """
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    got = facts(tier, session_plan, data=data, read=read, now=now)
    capacities = got["capacities"]
    ready = sorted((r for r in got["plans"] if r["room"] is not None),
                   key=lambda r: (*(-part for part in pick_key(r)[:3]), -round(rank_room(r), 2),
                                  r["transport"] != session_plan, r["transport"]))
    dropped = sorted((r for r in got["plans"] if r["room"] is None), key=lambda r: not r.get("free"))
    top = ready[0] if ready else next((r for r in dropped if r.get("free")), None)
    dropped_text = "".join(" | " + (plan_entry(r["transport"], capacities.get(r["transport"]), now)
                                  if r["why"].startswith("exhausted") else
                                  "%s %s" % (r["transport"], r["why"])) for r in dropped if r is not top)
    if top and top.get("free"):
        reason = "%s %s" % (top["transport"], top["why"])
    elif top:
        reason = " | ".join([_lead(top, capacities.get(top["transport"]), now)] +
                            [_lead(r, capacities.get(r["transport"]), now) for r in ready[1:]])
    else:
        reason = "no fit plan has quota for %s" % "/".join(got["tiers"])
        if got["payOptions"]:
            reason += "; pay per token: " + ", ".join(o["alias"] or o["id"] for o in got["payOptions"])
    return {"transport": top["transport"] if top else None, "room": top["room"] if top else None,
            "ranked": ready + dropped, "payOptions": got["payOptions"], "reason": reason + dropped_text}


def registry_order(rows, data=None):
    """`rows` (plan rows with a `transport`) in registry order: a dispatch-facing list never ranks plans."""
    order = {name: i for i, name in enumerate(plan_quota_transports(data))}
    return sorted(rows, key=lambda r: order.get(r.get("transport"), len(order)))


def room_facts(got, read=None, now=None):
    """{plans, entries, low, payOptions} from a `facts` result: each plan's room facts and its owner-facing
    entry in registry order, with no choice among them. `low` is True when no plan paying for the tier's rows
    has allowance."""
    read = read or (lambda name: read_capacity(name, live=False))
    rows = got.get("plans") or []
    plans = [{k: r.get(k) for k in ("transport", "room", "left", "daysLeft", "why",
                                    "unusedAtReset") if k in r} for r in rows]
    entries = [plan_entry(r["transport"], read(r["transport"]), now, r.get("planType")) if r.get("room") is not None
               else "%s %s" % (r["transport"], r.get("why")) for r in rows]
    return {"plans": plans, "entries": entries, "low": not any(r.get("room") is not None for r in plans),
            "payOptions": got.get("payOptions") or []}


def _ladder_cells(column, data, ladder=None):
    """{registry id: the ladder's `column` cell} for every row a ladder row covers; {} when the ladder cannot be read."""
    try:
        with open(ladder or model_registry.ladder_path(), encoding="utf-8") as fh:
            rows = model_registry.parse_ladder_rows(fh, ("model", column))
    except OSError:
        return {}
    out = {}
    for row in rows:
        for m in model_registry.ladder_rows(row["model"], data):
            out.setdefault(m["id"], row[column.lower()])
    return out


def _owner_mark(row, tier):
    """The owner's probation text for `tier` on this row, or None: reported as a fact, never an exclusion."""
    for mark in row.get("probation") or []:
        if isinstance(mark, dict) and mark.get("tier") == tier:
            return mark.get("text")
    return None


def _plan_facts(row, launchers=None, entry=None):
    """One plan's pick facts: its `plan_entry` line (every window, quota left, time to reset and the
    forecast) plus the launchers running jobs. The JSON keeps the raw fields beside it."""
    days = row.get("daysLeft")
    for kind in ("unmetered", "free"):
        if row.get(kind):
            return {"plan": row["transport"], kind: row.get("why"), "left": None, "timeLeft": None,
                    "unusedAtReset": None, "launchers": launchers, "entry": entry}
    return {"plan": row["transport"], "left": round(float(row.get("left") or 0.0), 1),
            "timeLeft": round(float(days), 2) if days is not None else None,
            "unusedAtReset": row.get("unusedAtReset"), "launchers": launchers, "entry": entry}


def _read_plans(names, data, read, now, live):
    """{plan: `plan_room` row}, read in parallel on the live path: the table and the fan-out's pick
    rest on the same readings, so one slow plan does not serialize the rest."""
    if not names:
        return {}
    if live and len(names) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            return dict(zip(names, pool.map(lambda name: plan_room(name, data, read, now), names)))
    return {name: plan_room(name, data, read, now) for name in names}


def _route_plans(route, data):
    """The plans that can place a job on `route` without spending dollars."""
    transports = data.get("transports") or {}
    return [name for name in model_registry.plans_of(route, data)
            if (transports.get(name) or {}).get("costModel") in PLACED_COST_MODELS]


def _plan_texts(rows, session_plan, data, read=None, now=None):
    """(models, texts) for registry `rows` as `session_plan` sees them. `models` is (row, plan names) for each
    dispatchable row, where a marginal-usd row's plans read `pay per token`. `texts` is {plan: (line, room, has_room)} for each
    plan named, in registry order: `line` is the plan's `plan <entry>` line (a dropped plan keeps its line with why,
    so a caller listing rows never loses one to room) and `room` is that line without its `plan <name>` lead.
    `has_room` is False for a plan a window drops or one with no reading; a free or unmetered plan is True even with
    no readable allowance, since a free route spends no quota."""
    now = time.time() if now is None else now
    live = read is None
    read = read or read_capacity
    transports = data.get("transports") or {}
    seat = model_registry.route_of(session_plan, data)
    models, names = [], []
    for row in rows:
        if not model_registry.dispatchable(row, seat, data):
            continue
        if (transports.get(row.get("transport")) or {}).get("costModel") == "marginal-usd":
            models.append((row, ["pay per token"]))
            continue
        plans = _route_plans(row["transport"], data)
        if not plans:
            continue
        models.append((row, plans))
        names += [name for name in plans if name not in names]
    captured = {}

    def capture(name, _data=None):
        captured[name] = read(name, data)
        return captured[name]
    rooms = _read_plans(names, data, capture, now, live)
    texts = {}
    for got in registry_order([rooms[name] for name in names], data):
        plan, why = got["transport"], got.get("why")
        dropped = got.get("room") is None
        if got.get("free") or got.get("unmetered") or (dropped and not why.startswith("exhausted")):
            texts[plan] = ("plan %s %s" % (plan, why), why, not dropped or bool(got.get("free") or got.get("unmetered")))
            continue
        lead = plan + (" (this session)" if plan == session_plan else "")
        entry = plan_entry(plan, captured.get(plan), now, "this session" if plan == session_plan else None)
        age = got.get("age")
        tail = "%s%s" % (", %s" % why if dropped else "", ", reading %d s old" % age if age is not None else "")
        room = entry[len(lead) + 2:] if entry.startswith(lead + ": ") else entry
        texts[plan] = ("plan %s%s" % (entry, tail), room + tail, not dropped)
    return models, texts


def model_plans(rows, session_plan, data, read=None, now=None):
    """(models, lines) for registry `rows` as `session_plan` sees them: `models` is (row, plan names) for each
    dispatchable row, where a marginal-usd row's plans read `pay per token`; `lines` is one live room line per
    plan named. A dropped plan keeps its line with why, so a caller listing rows never loses one to room."""
    models, texts = _plan_texts(rows, session_plan, data, read=read, now=now)
    return models, [line for line, _room, _has in texts.values()]


def cached_reader(now=None):
    """A reader that never probes: the fresh cache, else the newest reading the cache holds whatever its age
    (typed with a `liveFailure` so the room line prints its age), else None, which reads `warming: no fresh reading`.
    A refusal path that must answer at once reads through it."""
    import copy
    now = time.time() if now is None else now

    def read(transport, data=None):
        got = read_capacity(transport, data, live=False)
        if got is not None:
            return got
        held = provider_capacity.last_cached(transport, data=data, now=now)
        if held is None:
            return None
        held = copy.deepcopy(held)
        held["liveFailure"] = {"kind": "network", "message": "not read live"}
        return held
    return read


def route_hint(model, session_plan, data=None, read=None, now=None, ladder=None):
    """Lines naming the plan routes that serve `model`'s ladder row, or [] when the answer is not a pay-per-token
    refusal's: `model` (alias or id) runs on a marginal-usd route, and another current row of its ladder row
    runs on a plan or free route. Each line is `plan <plan> as <alias>: <room>`,
    with the room in the words `for-role` prints, in registry order and never ranked; a closing line names the
    plan route as the next step only when one of them has room. Raises `model_registry.UnknownModel` for a name
    the registry lacks. It reads the capacity cache only (`cached_reader`), never a live probe, because a launcher
    asks it on its refusal path."""
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    read = read or cached_reader(now)
    entry = model_registry.resolve(model, data)
    transports = data.get("transports") or {}
    if (transports.get(entry["transport"]) or {}).get("costModel") != "marginal-usd":
        return []
    cells = _ladder_cells("model", data, ladder)
    cell = cells.get(entry["id"])
    if not cell:
        return []
    alternatives = [m for m in data["models"]
                    if m["id"] != entry["id"] and cells.get(m["id"]) == cell and m.get("lifecycle") == "current"
                    and (transports.get(m["transport"]) or {}).get("costModel") != "marginal-usd"]
    models, texts = _plan_texts(alternatives, session_plan, data, read=read, now=now)
    lines, any_room = [], False
    for row, plans in models:
        for plan in plans:
            if plan not in texts:
                continue
            lines.append("    plan %s as %s: %s" % (plan, row.get("alias") or row["id"], texts[plan][1]))
            any_room = any_room or texts[plan][2]
    if not lines:
        return []
    out = ["  The same ladder row (%s) also runs on a plan route:" % cell] + lines
    if any_room:
        out.append("  Relaunch on a plan and alias above to spend plan quota first.")
    return out


def _standing_of(row, tiers):
    """{requested tier: "qualified"|"supplementary"} for this row, only where it holds one."""
    roles = set(model_registry.entry_tiers(row))
    supplementary = set(model_registry.supplementary_tiers(row))
    found = {}
    for tier in tiers:
        if tier in roles:
            found[tier] = "qualified"
        elif tier in supplementary:
            found[tier] = "supplementary"
    return found


def _draw_cells(draw, alias, effort, plans):
    """{plan: the `draw(plan, alias, effort)` result} for the plans that can pay this row."""
    out = {}
    for plan in plans:
        try:
            out[plan] = draw(plan, alias, effort) if draw else {}
        except Exception:
            out[plan] = {}
    return out


def tier_table(tier, session_plan, data=None, read=None, now=None, ladder=None, draw=None, pay=False):
    """{tiers, seat, sessionPlan, groups, payOptions, plansLow, warming, ages, refused}: the one facts computation
    behind `for-role`.

    A plan `plan_room` drops (`room: None`) is absent from every group and takes
    its route with it; a plan whose reader returned nothing fresh is named in `warming`, never dropped; a
    reading served from the cache after a failed live read keeps its `age`. A free route is a group of its own,
    never read; `plansLow` says no plan-quota plan survived, whatever is free. Rows are grouped by route in
    registry order, never sorted, each row once with its standing per requested tier, ladder cells, owner
    probation mark and its draw per surviving plan. `read` is the capacity reader (default: the live,
    cache-first `read_capacity`); `pay` lists the marginal-usd rows even when a plan survived. An unknown
    seat is refused so it fails closed."""
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    tiers = [model_registry.canonical_tier(t) for t in
             ([tier] if isinstance(tier, str) else list(tier or [])) if t]
    tiers = list(dict.fromkeys(tiers))
    live = read is None
    read = read or read_capacity
    transports = data.get("transports") or {}
    out = {"tiers": tiers, "seat": None, "sessionPlan": session_plan, "groups": [], "payOptions": [],
           "plansLow": False, "warming": [], "ages": {}, "refused": None}
    if session_plan not in transports:
        out["refused"] = ("unknown seat: CLAUDE_CODE_TRANSPORT names no plan and CLAUDE_CONFIG_DIR matches no plan's "
                          "configDir, so this session's route is unreadable")
        return out
    seat = model_registry.route_of(session_plan, data)
    out["seat"] = seat
    cost_model_of = lambda row: (transports.get(row.get("transport")) or {}).get("costModel")
    rows, marginal = {}, []
    marginal_ids = set()
    for wanted in tiers:
        qualified = model_registry.rows_for_tier(wanted, data, seat=seat)
        qualified_ids = {r["id"] for r in qualified}
        listed = qualified + [r for r in model_registry.supplementary_rows(wanted, data, seat=seat)
                              if r["id"] not in qualified_ids]
        for row in listed:
            if cost_model_of(row) == "marginal-usd":
                if row["id"] in qualified_ids and row["id"] not in marginal_ids:
                    marginal.append(row)
                    marginal_ids.add(row["id"])
                continue
            if cost_model_of(row) not in PLACED_COST_MODELS:
                continue
            if row["id"] not in rows:
                rows[row["id"]] = {"row": row, "standing": _standing_of(row, tiers)}
    route_plans = {}
    for info in rows.values():
        route = info["row"]["transport"]
        if route not in route_plans:
            route_plans[route] = _route_plans(route, data)
    names = []
    for info in rows.values():
        for name in route_plans[info["row"]["transport"]]:
            if name not in names:
                names.append(name)
    captured = {}

    def capture(name, _data=None):
        captured[name] = read(name, data)
        return captured[name]
    rooms = _read_plans(names, data, capture, now, live)
    launchers = {}
    if live:
        try:
            import sidecar_fanout
            launchers = sidecar_fanout.plan_load(data)
        except Exception:
            launchers = {}
    order = {name: i for i, name in enumerate(plan_quota_transports(data))}
    cells = {"cost": model_registry.ladder_costs(data, ladder), "speed": _ladder_cells("speed", data, ladder),
             "intel": _ladder_cells("intel", data, ladder), "minus": _ladder_cells("±", data, ladder),
             "effort": _ladder_cells("effort", data, ladder), "ladder": _ladder_cells("model", data, ladder)}
    groups = []
    for route in sorted(route_plans, key=lambda name: order.get(name, len(order))):
        surviving = [rooms[name] for name in route_plans[route]
                     if rooms[name].get("room") is not None or rooms[name].get("unmetered") or rooms[name].get("free")]
        for name in route_plans[route]:
            if rooms[name].get("stale") and name not in out["warming"]:
                out["warming"].append(name)
            if rooms[name].get("age") is not None:
                out["ages"][name] = rooms[name]["age"]
        if not surviving:
            continue
        plans = [_plan_facts(room, None if not live else len(launchers.get(room["transport"]) or []),
                             plan_entry(room["transport"], captured.get(room["transport"]), now,
                                        "this session" if room["transport"] == session_plan else None))
                 for room in surviving]
        group_rows = []
        for rid, info in rows.items():
            row = info["row"]
            if row["transport"] != route:
                continue
            effort = cells["effort"].get(rid)
            probation = next((_owner_mark(row, wanted) for wanted in tiers
                              if info["standing"].get(wanted) and _owner_mark(row, wanted)), None)
            group_rows.append({
                "alias": row.get("alias"), "id": rid, "ladder": cells["ladder"].get(rid),
                "standing": dict(info["standing"]),
                "cost": cells["cost"].get(rid), "speed": cells["speed"].get(rid),
                "intel": cells["intel"].get(rid), "minus": cells["minus"].get(rid), "effort": effort,
                "probation": probation, "input": model_registry.input_types(row),
                "imageRoute": model_registry.image_route(row, data),
                "draw": _draw_cells(draw, row.get("alias"), effort, [room["transport"] for room in surviving])})
        groups.append({"route": route, "seat": route == seat, "plans": plans, "rows": group_rows})
    out["groups"] = groups
    out["plansLow"] = all(plan.get("free") for group in groups for plan in group["plans"])
    if out["plansLow"] or pay:
        out["payOptions"] = [{"alias": row.get("alias"), "id": row["id"], "transport": row.get("transport"),
                              "standing": _standing_of(row, tiers)} for row in marginal]
    return out


def _input_text(row):
    return ",".join(row.get("input") or []) or "unknown"


def _image_text(row):
    route = row.get("imageRoute") or {}
    state = route.get("state") or "unstated"
    return "%s (%s probe)" % (state, route["row"]) if state == "verified" and route.get("row") else state


COMPUTED_EFFORT_READINGS = (("author", "tight"), ("scout", "tight"), ("lens", "checklist"))


def _computed_efforts(alias):
    """Each reading's computed rung for a row (`model_registry.effort_for`), `-` where the ladder computes none."""
    import model_registry                                                # noqa: E402
    cells = []
    for kind, reading in COMPUTED_EFFORT_READINGS:
        try:
            effort, status = model_registry.effort_for(alias, kind, reading)
        except (model_registry.RegistryError, model_registry.UnknownModel):
            effort, status = None, "unchecked"
        cells.append("%s %s %s" % (kind, reading, effort if status == "computed" else "-"))
    return ", ".join(cells)


def render_tier_table(got):
    """The `for-role` text: ladder doctrine is printed ahead of it; every line here is a pick fact, and no
    dropped plan, hop recipe, transport label or pin spelling appears."""
    if got.get("refused"):
        return got["refused"]
    session_plan = got.get("sessionPlan")
    lines = ["for-role: tiers %s; session plan %s" % (
        ", ".join(got.get("tiers") or []), session_plan)]
    for group in got.get("groups") or []:
        lines.append("route %s%s" % (group["route"], " (session route)" if group.get("seat") else ""))
        for plan in group["plans"]:
            age = got.get("ages", {}).get(plan["plan"])
            count = ("launchers unknown" if plan["launchers"] is None else
                     "%d launcher%s" % (plan["launchers"], "" if plan["launchers"] == 1 else "s"))
            if plan.get("unmetered"):
                lines.append("  plan %s: unmetered, no quota reading; %s" % (plan["plan"], count))
                continue
            if plan.get("free"):
                lines.append("  plan %s %s; %s" % (plan["plan"], plan["free"], count))
                continue
            lines.append("  plan %s, %s%s" % (
                plan.get("entry") or plan["plan"], count,
                ", reading %d s old" % age if age is not None else ""))
        for row in group["rows"]:
            draw = ", ".join("%s %s" % (plan, ", ".join(
                "%s %.1f%%/job" % (window, pct) for window, (pct, _basis) in cell.items()))
                             for plan, cell in (row.get("draw") or {}).items() if cell)
            # Its cost, speed, intel, ± and effort cells print once, in the ladder table above, under `ladder`.
            name = row.get("alias") or row["id"]
            ladder = row.get("ladder")
            lines.append("  %s%s %s%s%s%s%s" % (
                name, "" if ladder == name else " (ladder %s)" % (ladder or "none"),
                ", ".join("%s:%s" % (tier, kind) for tier, kind in row["standing"].items()),
                " | input %s | image route %s" % (_input_text(row), _image_text(row)),
                " | draw %s" % draw if draw else "",
                ' | probation "%s"' % row["probation"] if row.get("probation") else "",
                " | effort %s" % _computed_efforts(row.get("alias") or row["id"])))
    for plan in got.get("warming") or []:
        lines.append("  %s warming" % plan)
    for option in got.get("payOptions") or []:
        lines.append("pay per token: %s (%s)" % (option["alias"] or option["id"], option["id"]))
    return "\n".join(lines)


def session_plan():
    """This session's paying plan through `hooks/_session_transport.py`, or None when unreadable."""
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                        "hooks"))
        import _session_transport
        name = _session_transport.session_plan()
        return None if name == _session_transport.UNKNOWN else name
    except Exception:
        return None


def first(args):
    path = plan_first_path()
    if args == ["--clear"]:
        if os.path.exists(path):
            os.remove(path)
    elif args:
        import datetime
        try:
            plan, flag, text = args
            until = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if (flag != "--until" or plan not in plan_quota_transports() or until.tzinfo is None
                    or until.timestamp() <= time.time()):
                raise ValueError
        except ValueError:
            print("accepts: first <plan> --until <a coming ISO time with zone>, plan one of %s\nexample: provider_bands.py "
                  "first %s --until 2099-01-31T00:00-06:00" % (", ".join(plan_quota_transports()), plan_quota_transports()[0]),
                  file=sys.stderr)
            return 2
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"plan": plan, "until": until.timestamp()}, fh)
    wish = plan_first()
    print("jobs go first to %s until %s" % (wish[0], time.strftime("%Y-%m-%d %H:%M", time.localtime(wish[1])))
          if wish else "no plan is set first")
    return 0


def main(argv):
    if not argv or argv[0] == "list":
        for name in plan_quota_transports():
            try:
                capacity = provider_capacity.reading(name) or {}
            except Exception:
                capacity = {}
            view = provider_capacity.routing_view(capacity)
            band = view["band"] if view else (
                provider_capacity.reason_text(capacity) or "uncomputable")
            pressure = view["binding"].get("pressure") if view else None
            observed = provider_capacity._epoch(capacity.get("observedAt"))
            age = "?" if observed is None else f"{max(0, int(time.time() - observed))}s"
            failure = (capacity.get("liveFailure") or {}).get("message")
            reading_age = f"{age}: {failure}" if failure else age
            print(f"{name}\t{band}\t{pressure}\t{capacity.get('planType') or '?'}\t{reading_age}")
        return 0
    if argv[0] == "room":
        print("provider_bands.py room is retired: run "
              "`python3 .claude/tools/model_registry.py for-role <tier> --json` (its `plansLow` is the old `low`)",
              file=sys.stderr)
        return 2
    if argv[0] == "lean":
        print("provider_bands.py lean is retired: run "
              "`python3 .claude/tools/model_registry.py for-role <tier>`", file=sys.stderr)
        return 2
    if argv[0] == "pick":
        rest = [a for a in argv[1:] if a != "--json"]
        if len(rest) != 1 or "--json" not in argv:
            print("usage: provider_bands.py pick <tier> --json", file=sys.stderr)
            return 2
        try:
            tier = model_registry.canonical_tier(rest[0])
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(pick(tier, session_plan()), indent=2))
        return 0
    if argv[0] == "warm":
        for name in argv[1:]:
            try:
                provider_capacity.reading(name)
            except Exception:
                continue
        return 0
    if argv[0] == "first":
        return first(argv[1:])
    if argv[0] == "probe":
        if len(argv) != 2:
            print("usage: provider_bands.py probe <transport>", file=sys.stderr)
            return 2
        got = probe(argv[1])
        print(json.dumps(got, indent=2) if got else "null")
        return 0 if got else 1
    print(usage(__doc__), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
