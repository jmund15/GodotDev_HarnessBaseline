#!/usr/bin/env python3
"""UserPromptSubmit hook — the Anthropic host plan's pace line.

Reads the Max plan's rate-limit telemetry (captured by ~/.claude/statusline.py into its
per-session state file) and prints one `[budget-posture]` line for the host route:
`anthropic (this session): 7d On pace: 45% used, resets in 3d 12h; 5h On pace: 30% used,
resets in 2h 30m`. The window wording and its own pace band come from `provider_bands.plan_entry`
and `quota_bands.py`, the shared formatter and risk reduction; this hook supplies only the
capture's windows.

A capture is the past: an owner's usage reset since it was taken leaves a spent window reading spent. So a capture
with an Exhausted window is read live (`live_capacity`, the session's own plan, at most once per prompt) and the
live reading is what prints. With no live answer the capture's figures print behind their age, as not confirmed.
A capture with no Exhausted window reads nothing live. `--band` does the same for the figures a gate acts on: a
spent week, or a 5h pace above `quota_bands.FIVE_HOUR_NARROW_PRESSURE`.

A session with no capture of its own reads the newest of any session, so the line speaks before this session's
first capture. That capture may be another plan's: it prints as another session's, with its age, and is not sampled.

A provider seat (`CLAUDE_CODE_TRANSPORT` naming another transport) emits no Anthropic pace line.
Provider rows, warm, routing advice and the lean offer live at the point of
dispatch (`model_registry.py for-role`, the launcher's preflight), not here.

The line speaks at the first prompt of a session, again after a compaction, and whenever a
window's band changes or its pressure moves by `PRESSURE_DELTA`. An unchanged posture is never
re-injected, and no turn-count heartbeat exists.

Plan-usage sampling. On every prompt whether or not the line was deduped, `sample_usage`
appends both Anthropic windows of the capture ({ts: captured_at, provider, window, used,
resets_at}) through tools/usage_samples.py, which skips a capture older than 10 minutes or no
newer than the last sample. The samples file is HARNESS_USAGE_SAMPLES, else
~/.claude/usage_samples.jsonl; tools/plan_usage_calc.py reads it. Samples land only at prompts.
The sampler runs in its own try/except and prints nothing: a failure costs only the sample.

Spend line. The owner's lean directive (tools/spend_mode.py) prints on its own path, ahead of
the rate-limits early return: `spend: lean (owner, <scope>, until <time>)` while lean is set,
`spend: lean expired <time>` once after its expiry, and `spend: normal (lean cleared)` once
after a clear. Its last value is the dedupe key `spend`, and the first prompt after a
compaction re-injects an unchanged line once. Normal says nothing; the hook does not offer lean.

Fail open, always: missing file, absent rate_limits, malformed JSON, or a reset in the past all
exit 0 silently. The `--band` CLI mode is the one exception to fail-open: it is a gate INPUT, so
an unreadable band exits 3 rather than pretending to a value.
"""

import glob
import json
import math
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hook_state import by_mtime, fire_once_since_compaction, update_json_locked  # noqa: E402
import _session_transport  # noqa: E402 - HOST_TRANSPORT/UNKNOWN are read in main()

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
# The formula and the band table, imported rather than restated. quota_bands imports nothing
# from this package, so this direction is safe.
import quota_bands  # noqa: E402
from quota_bands import BANDS, band_for  # noqa: E402,F401 - re-exported

# Windows consoles default stdout to cp1252; injected text may carry non-ASCII.
sys.stdout.reconfigure(encoding="utf-8")

SEVEN_DAY_SECONDS = 7 * 24 * 3600
FIVE_HOUR_SECONDS = quota_bands.FIVE_HOUR_SECONDS
PRESSURE_DELTA = 0.15         # within-band re-emit threshold
# Under the prompt dispatcher's budget for this member, which drops a late member's whole output.
LIVE_WAIT_SECONDS = 8.0
# `--band` runs inside a tool-call hook (`_dispatch_checks.band_run` lowers this to fit its budget).
BAND_WAIT_SECONDS = 4.0
TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")


def pressure_for(window, window_seconds, now):
    """None when the window can't produce a trustworthy pressure.

    Adapter only: unwraps Claude's telemetry field NAMES and hands the numbers to the shared
    formula. Every provider spells the same three quantities differently, so the unwrapping
    stays with the caller that knows its own schema and the arithmetic stays in one place.
    """
    if not isinstance(window, dict):
        return None
    return quota_bands.pressure_for(
        window.get("used_percentage"), window.get("resets_at"), window_seconds, now)


# Entrypoints whose statusline payload carries no `rate_limits` block at all. The band is
# unreadable there BY CONSTRUCTION, not broken: statusline.py still runs and still writes
# cc-cachestat every turn; only the field is absent. Confirmed 2026-08-23 for claude-desktop.
TELEMETRY_LESS_ENTRYPOINTS = ("claude-desktop",)


def telemetry_gap_reason():
    """One line naming why rate_limits is absent, or None when the cause is unknown.

    Separates "this entrypoint never sends it" from "the writer stopped". Different
    problems with different fixes — the sidecar's refusal text names the wrong one
    (`restore the statusline`) whenever the writer is in fact healthy.
    """
    ep = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    if ep in TELEMETRY_LESS_ENTRYPOINTS:
        return f"entrypoint '{ep}' sends no rate_limits by design, not a broken writer"
    seat = seat_transport()
    if seat not in (_session_transport.HOST_TRANSPORT, _session_transport.UNKNOWN):
        return f"{seat} seat sends no Anthropic rate_limits by design; the host pace line is silent here"
    return None


def capture_path(session_id):
    safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")[:64]
    return os.path.join(tempfile.gettempdir(), f"cc-cachestat-{safe}.json")


def find_state(session_id):
    """The session's own capture, else the newest capture of any session, or None."""
    tmp = tempfile.gettempdir()
    if session_id:
        own = capture_path(session_id)
        if os.path.exists(own):
            return own
    candidates = by_mtime(glob.glob(os.path.join(tmp, "cc-cachestat-*.json")))
    return candidates[-1] if candidates else None


def dedupe_path(session_id):
    safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")[:64]
    return os.path.join(tempfile.gettempdir(), f"cc-budgetposture-{safe or 'unknown'}.json")


def prune_stale(keep_days=7):
    """One dedupe file per session accumulates otherwise; swept on each
    session's first write, mirroring statusline.py's cc-cachestat sweep."""
    cutoff = time.time() - keep_days * 86400
    try:
        tmp = tempfile.gettempdir()
        for name in os.listdir(tmp):
            if not (name.startswith("cc-budgetposture-") and name.endswith(".json")):
                continue
            full = os.path.join(tmp, name)
            try:
                if os.path.getmtime(full) < cutoff:
                    os.remove(full)
            except OSError:
                pass
    except Exception:
        pass


def seat_transport():
    """This session's transport, or UNKNOWN when it cannot be identified.

    UNKNOWN, never the host: `resolve()` itself already fails closed here, and converting a resolver
    crash into `anthropic` tells a provider seat its dispatches spend the host allowance. Both
    UNKNOWN and the host route count as the host seat for the pace line: an unresolvable seat
    still reads the host capture, and never prints a provider row.
    """
    try:
        return _session_transport.resolve()[0]
    except Exception:
        return _session_transport.UNKNOWN


def seat_plan():
    """The plan paying for this session (`_session_transport.session_plan`), or UNKNOWN."""
    try:
        return _session_transport.session_plan()
    except Exception:
        return _session_transport.UNKNOWN


def provider_band_live(transport):
    """(band, pressure) for a CLI caller, PROBING on a cache miss. Returns (None, None) on failure.

    A command a session is told to run for its own band has to answer, and a cold cache is the
    normal state on a seat where nothing else probes. It also warms the cache for the next turn.
    """
    try:
        sys.path.insert(0, TOOLS)
        import provider_bands
        r = provider_bands.reading(transport) or {}
        return r.get("band"), r.get("pressure")
    except Exception:
        return None, None


def registered_transports():
    """Transport names the registry knows, or None when it cannot be read.

    None is not an empty set: an unreadable registry must not turn every name into a typo.
    """
    try:
        sys.path.insert(0, TOOLS)
        import model_registry
        return set((model_registry.load().get("transports") or {}))
    except Exception:
        return None


def capture_capacity(rl, now):
    """A provider-capacity reading of the session's own capture: one window per readable `seven_day` and
    `five_hour` row, `usedPercent` the capture's used percent from 0 to 100, its pace band and
    Exhausted when the allowance is spent."""
    windows = []
    for name, seconds in (("seven_day", SEVEN_DAY_SECONDS), ("five_hour", FIVE_HOUR_SECONDS)):
        row = rl.get(name) or {}
        if not isinstance(row, dict):
            continue
        used = row.get("used_percentage")
        _, band = quota_bands.compute_band(used, row.get("resets_at"), seconds, now)
        if not band:
            continue
        if quota_bands.is_exhausted(used):
            band = quota_bands.EXHAUSTED_BAND
        windows.append({"name": name, "usedPercent": used,
                        "resetsAt": row.get("resets_at"), "windowDurationMins": seconds / 60,
                        "band": band})
    return {"quota": {"windows": windows, "routingWindow": "seven_day"}}


def live_capacity(plan, newer_than, wait=LIVE_WAIT_SECONDS, read=None):
    """`plan`'s reading observed at or after `newer_than` or confirmed live, or None when nothing answered in `wait`
    seconds, the read failed or it carries no quota. `read(plan, newer_than=...)` defaults to
    `provider_capacity.reading`."""
    got = []

    def run():
        try:
            reader = read
            if reader is None:
                import provider_capacity
                reader = provider_capacity.reading
            got.append(reader(plan, newer_than=newer_than))
        except Exception:
            pass  # an unread plan confirms nothing

    # A thread, because the read's own budget outlasts this hook's: a late one is abandoned at exit.
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(wait)
    live = got[0] if got else None
    if not isinstance(live, dict) or live.get("status") not in ("available", "exhausted", "dispatch-floor"):
        return None
    # A `liveFailure` marks a stored reading served because the probe failed.
    return live if live.get("quota") and not live.get("liveFailure") else None


def capture_time(rl):
    taken = rl.get("captured_at")
    return taken if isinstance(taken, (int, float)) else None


def taken_text(taken, now):
    """`captured 5m ago`, for a capture's `captured_at`."""
    if taken is None:
        return "captured at an unknown time"
    import provider_bands
    return "captured %s ago" % provider_bands.resets_in_text(now + max(0.0, now - taken), now)


def confirm_band(rl, own, five, now, wait):
    """(rl, note) for the figures a gate acts on. When the capture's week is spent, or (with `five`) its 5h pace
    narrows native width, the session's plan is read live and each window it carries replaces the capture's. `note`
    says when the capture was taken and whose it is while a blocking window stays unconfirmed, else None."""
    blocking = []
    seven = rl.get("seven_day")
    if isinstance(seven, dict) and quota_bands.is_exhausted(seven.get("used_percentage")) \
            and pressure_for(seven, SEVEN_DAY_SECONDS, now) is not None:
        blocking.append("seven_day")
    if five:
        pace = pressure_for(rl.get("five_hour"), FIVE_HOUR_SECONDS, now)
        if pace is not None and pace > quota_bands.FIVE_HOUR_NARROW_PRESSURE:
            blocking.append("five_hour")
    if not blocking:
        return rl, None
    taken = capture_time(rl)
    seen = set()
    # A provider seat's plan and an unidentified one read no meter: their quota says nothing about this capture.
    plan = seat_plan()
    if plan != _session_transport.UNKNOWN and seat_transport() in (
            _session_transport.HOST_TRANSPORT, _session_transport.UNKNOWN):
        live = live_capacity(plan, now if taken is None else taken, wait)
        if live:
            import provider_capacity
            rl = dict(rl)
            for window in live["quota"].get("windows") or []:
                name = window.get("name")
                if name in USAGE_WINDOWS:
                    rl[name] = {"used_percentage": window.get("usedPercent"),
                                "resets_at": provider_capacity._epoch(window.get("resetsAt"))}
                    seen.add(name)
    if seen.issuperset(blocking):
        return rl, None
    source = "" if own else " by another session"
    return rl, taken_text(taken, now) + source + ", not confirmed live"


def band_cli():
    """`--band`: print the current ANTHROPIC 7d band name for a caller with no session id.

    Callers must never re-derive pressure; `.claude/tools/quota_bands.py` owns the formula.

    Exit 0 with the band name on stdout; exit 3 printing `unknown` when no state is
    findable. Exit 3 is NOT a band — a gate treats it as not-satisfied, and says the
    band was unreadable rather than low.

    `--band --session <id>` reads that session's own capture first and falls back to the
    newest one: the fallback lists all of TEMP, which on a crowded TEMP took past the provider
    guard's 10-second budget.

    `--band --pressure` additionally prints the raw pressure as a second
    tab-separated field. Band NAMES are counterintuitive on their own: they are
    ordered by quota risk, the pace band raised when the projected run-out falls
    before reset, so `Surplus` is the LOW-risk band (plan quota is going unused)
    and `Ahead` is a HIGH-risk one (the window is spending faster than it lasts). Which
    plan pays is weighed from room, never from the band name. The pressure field
    stays the raw pace, so a headroom-raised band can print beside a modest pace.
    A refusal message quoting only the name reads as though a low band meant
    plenty of room; quoting the number with it removes the ambiguity.

    `--used` after `--five-hour` adds a fifth field, the 5h window's used percent (0 to 100, one decimal).
    The pace formula stays with `quota_bands`; a caller that prints the window's quota left reads this field and
    never inverts the pace.

    `--band --pressure --five-hour` prints four tab-separated fields: band, 7d
    pressure, 5h pressure, 5h `resets_at` (epoch seconds). An unreadable 5h window leaves its two fields
    empty; an unreadable 7d window prints `unknown` with an empty pressure and still
    exits 3, with the 5h fields filled when they are readable. A 100%-used week
    prints `Exhausted` rather than the pace band its burn rate alone would grade.

    A spent week or a narrowing 5h pace is confirmed live first (`confirm_band`), waiting at most `--wait` seconds.
    Unconfirmed, the capture's figures print, and `--five-hour --used` adds a sixth field saying when they were taken.
    """
    argv = sys.argv[1:]
    session = argv[argv.index("--session") + 1] if "--session" in argv[:-1] else None
    five = "--five-hour" in argv
    state_file = find_state(session)
    if not state_file:
        print("unknown\t\t\t" if five else "unknown")
        return 3
    now = time.time()
    rl = None
    try:
        with open(state_file, encoding="utf-8") as fh:
            rl = (json.load(fh) or {}).get("rate_limits")
    except Exception:
        rl = None
    note = None
    if isinstance(rl, dict):
        try:
            wait = float(argv[argv.index("--wait") + 1]) if "--wait" in argv[:-1] else BAND_WAIT_SECONDS
            own = bool(session) and state_file == capture_path(session)
            rl, note = confirm_band(rl, own, five, now, wait)
        except Exception:
            note = "not confirmed live"  # the capture still grades, so the gate keeps binding
    seven = rl.get("seven_day") if isinstance(rl, dict) else None
    seven = seven if isinstance(seven, dict) else {}
    try:
        p7, band = quota_bands.compute_band(seven.get("used_percentage"), seven.get("resets_at"),
                                            SEVEN_DAY_SECONDS, now)
    except Exception:
        p7, band = None, None
    if p7 is not None and quota_bands.is_exhausted(seven.get("used_percentage")):
        # A spent week grades mid-band late in its window, so the pace band reads as room left.
        # The gate is told Exhausted, which is what the injected line says too.
        band = quota_bands.EXHAUSTED_BAND
    tail = ""
    if five:
        window = rl.get("five_hour") if isinstance(rl, dict) else None
        try:
            p5 = pressure_for(window, FIVE_HOUR_SECONDS, now)
        except Exception:
            p5 = None
        reset = window.get("resets_at") if p5 is not None else None
        tail = f"\t{p5:.2f}\t{int(reset)}" if p5 is not None else "\t\t"
        if "--used" in argv:
            used = float(window["used_percentage"]) if p5 is not None else None
            tail += f"\t{used:.1f}" if used is not None else "\t"
            tail += f"\t{note}" if note else ""
    if p7 is None:
        print("unknown\t" + tail if five else "unknown")
        return 3
    if "--pressure" in argv or five:
        print(f"{band}\t{p7:.2f}{tail}")
    else:
        print(band)
    return 0


USAGE_WINDOWS = ("five_hour", "seven_day")


def sample_usage(rl, now, plan=None):
    """Append this capture's Anthropic windows to the plan-usage samples, under this session's plan
    (tools/usage_samples.py); an unidentified plan reads under the provider."""
    import usage_samples  # noqa: WPS433 - late, so a broken sampler costs only the sample

    plan = plan if plan not in (None, _session_transport.UNKNOWN) else "anthropic"
    samples = []
    for window in USAGE_WINDOWS:
        w = rl.get(window)
        if isinstance(w, dict) and w.get("used_percentage") is not None:
            samples.append({"ts": rl.get("captured_at"), "provider": "anthropic", "plan": plan,
                            "window": window, "used": w.get("used_percentage"),
                            "resets_at": w.get("resets_at")})
    usage_samples.record(samples, now)


def spend_posture(session_id):
    """This session's spend posture (`spend_mode.current`). Normal when it cannot be read: a posture that
    cannot be read is never lean."""
    try:
        import spend_mode
        return spend_mode.current(session_id)
    except Exception:
        return {"mode": "normal", "scope": None, "until": None, "expired": False}


def spend_line(posture):
    """The owner's spend line for a posture, or None when it says nothing."""
    if posture.get("mode") == "lean":
        return ("spend: lean (owner, %s, until %s) — pin rule: orchestration reference spend_lean.md; "
                "rows: model_registry.py for-role <tier>" % (posture.get("scope"), posture.get("until")))
    if posture.get("expired"):
        return "spend: lean expired %s" % posture.get("until")
    return None


def emit_spend(session_id, dstate, dpath):
    """Print the spend line when it changed since the last prompt or the session compacted. Its last value is
    `dstate["spend"]`, so a set, an expiry or a clear re-injects once, with or without rate_limits telemetry;
    a compaction dropped the line from context, so the first prompt after one re-injects it unchanged."""
    line = spend_line(spend_posture(session_id))
    previous = dstate.get("spend")
    compacted = fire_once_since_compaction(session_id, "budget_posture_spend")
    if previous == line and not (line and compacted):
        return
    dstate["spend"] = line
    if str(previous or "").startswith("spend: lean (") and not str(line or "").startswith("spend: lean"):
        # The lean line already in context would keep steering pins; a clear says so once.
        print("[budget-posture] spend: normal (lean cleared)")

    def updater(state):
        state["spend"] = line

    update_json_locked(dpath, updater)
    if line:
        print("[budget-posture] " + line)


def main():
    payload = json.load(sys.stdin)
    session_id = payload.get("session_id", "unknown")

    # Dedupe state — per session, same lifecycle as the capture files.
    dpath = dedupe_path(session_id)
    if not os.path.exists(dpath):
        prune_stale()
    try:
        with open(dpath, encoding="utf-8") as fh:
            dstate = json.load(fh)
    except Exception:
        dstate = {}
    emit_spend(session_id, dstate, dpath)

    state_file = find_state(session_id)
    rl = None
    if state_file:
        try:
            with open(state_file, encoding="utf-8") as fh:
                rl = (json.load(fh) or {}).get("rate_limits")
        except Exception:
            rl = None
    if not isinstance(rl, dict):
        return
    seat = seat_transport()
    if seat not in (_session_transport.HOST_TRANSPORT, _session_transport.UNKNOWN):
        return
    now = time.time()
    import provider_bands
    own_capacity = capture_capacity(rl, now)
    windows = provider_bands.display_windows(own_capacity, now)
    if not windows:
        return
    plan = seat_plan()
    host_plan = plan if plan != _session_transport.UNKNOWN else "anthropic"
    own = state_file == capture_path(session_id)
    taken = capture_time(rl)
    # A capture records no plan, so another session's is never named as this session's plan.
    named = host_plan if own else "anthropic"
    label = "this session" if own else "another session's capture, plan not recorded; " + taken_text(taken, now)
    # Read ahead of the dedupe, so a reset between two prompts over one capture re-emits the line.
    if any(w["band"] == quota_bands.EXHAUSTED_BAND for w in windows):
        # An unidentified plan reads no meter: another login's quota says nothing about this capture.
        live = None
        if plan != _session_transport.UNKNOWN:
            live = live_capacity(plan, now if taken is None else taken)
        live_windows = provider_bands.display_windows(live, now) if live else []
        if live_windows:
            own_capacity, windows = live, live_windows
            named, label = host_plan, "this session"
        else:
            label += ("; " + taken_text(taken, now) if own else "") + ", not confirmed live"

    bands = {w["name"]: w["band"] for w in windows}
    pressures = {w["name"]: pressure_for(
        {"used_percentage": w["usedPercent"], "resets_at": provider_bands.provider_capacity._epoch(w.get("resetsAt"))},
        w["windowDurationMins"] * 60, now) for w in windows}
    p7, p5 = pressures.get("seven_day"), pressures.get("five_hour")
    # Emit when the posture is NEW to the model: first time this session, again after a
    # compaction dropped it, and whenever a window's band changes or its pressure moves by
    # PRESSURE_DELTA. A turn-count heartbeat re-sent text the model still had.
    should_emit = fire_once_since_compaction(session_id, "budget_posture")
    if dstate.get("bands") != bands:
        should_emit = True
    for key, current in (("p7", p7), ("p5", p5)):
        last = dstate.get(key)
        if current is not None and isinstance(last, (int, float)) and abs(current - last) >= PRESSURE_DELTA:
            should_emit = True
    if should_emit:
        print("[budget-posture] " + provider_bands.plan_entry(named, own_capacity, now, label))
        wish = provider_bands.plan_first(now)
        if wish and wish[0] != host_plan:
            print("[budget-posture] the owner wants jobs on %s first until %s: the fan-out does so for each job that lists "
                  "a row this plan serves" % (wish[0], time.strftime("%Y-%m-%d %H:%M", time.localtime(wish[1]))))
        dstate.update({"bands": bands, "p7": p7, "p5": p5})

    try:
        with open(dpath, "w", encoding="utf-8") as fh:
            json.dump(dstate, fh)
    except Exception:
        pass

    # Another session samples its own capture, under its own plan.
    if own:
        try:
            sample_usage(rl, now, plan)
        except Exception:
            pass


if __name__ == "__main__":
    # --band branches BEFORE the fail-open wrapper on purpose: that wrapper
    # collapses every outcome to exit 0, which would erase the exit-3 "band
    # unreadable" signal the sidecar gate depends on. It also reads no stdin.
    if "--band" in sys.argv[1:]:
        sys.exit(band_cli())
    try:
        main()
    except Exception:
        pass  # fail open: advisory telemetry never blocks a prompt
    sys.exit(0)
