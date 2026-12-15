#!/usr/bin/env python3
"""UserPromptSubmit hook — the Anthropic host plan's pace line.

Reads the Max plan's rate-limit telemetry (captured by ~/.claude/statusline.py into its
per-session state file) and prints one `[budget-posture]` line for the host route:
`anthropic (this session): 7d On pace: 45% used, resets in 3d 12h; 5h On pace: 30% used,
resets in 2h 30m`. The window wording and its own pace band come from `provider_bands.plan_entry`
and `quota_bands.py`, the shared formatter and risk reduction; this hook supplies only the
capture's windows.

A provider seat (`CLAUDE_CODE_TRANSPORT` naming another transport) emits no Anthropic pace line.
Provider rows, warm, the free pool, routing advice and the lean offer live at the point of
dispatch (`provider_bands.py for-role`, the launcher's preflight), not here.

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
an unreadable band exits 3 rather than pretending to a value. `--why` names why a band is
unreadable for a caller that already got exit 3.
"""

import glob
import json
import math
import os
import sys
import tempfile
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


def headroom_ratio(seven, now):
    """The weekly row's projected run-out ratio when it is a HEADROOM fact, else None.

    Only a ratio below 1 is headroom: at or above it the allowance outlasts its own reset, which
    raw pace has already said, so there is nothing for a routing comparison or a warning to add.
    `quota_bands.runout_ratio_for` owns the arithmetic and every numeric guard behind it.
    """
    ratio = quota_bands.runout_ratio_for(seven.get("used_percentage"), seven.get("resets_at"),
                                         SEVEN_DAY_SECONDS, now)
    if ratio is None or not math.isfinite(ratio) or ratio >= 1.0:
        return None
    return ratio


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


def find_state(session_id):
    tmp = tempfile.gettempdir()
    if session_id:
        safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")[:64]
        own = os.path.join(tmp, f"cc-cachestat-{safe}.json")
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


def band_cli():
    """`--band`: print the current ANTHROPIC 7d band name for a caller with no session id.

    `--band --transport <name>` reads that transport through normalized live-first provider
    capacity. An unregistered name prints `unregistered`/4; an unavailable reading prints
    `unknown`/3. Bare `--band` keeps the local Anthropic telemetry compatibility contract.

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

    `--used` after `--five-hour` adds a sixth field, the 5h window's used percent (0 to 100, one decimal),
    after a fifth that is empty unless the weekly run-out ratio is present. The pace formula stays with
    `quota_bands`; a caller that prints the window's quota left reads this field and never inverts the pace.

    `--band --pressure --five-hour` prints four tab-separated fields: band, 7d
    pressure, 5h pressure, 5h `resets_at` (epoch seconds), and appends a fifth
    carrying the weekly run-out ratio when it is headroom (below 1: the week will
    not last to its own reset). An unreadable 5h window leaves its two fields
    empty; an unreadable 7d window prints `unknown` with an empty pressure and still
    exits 3, with the 5h fields filled when they are readable. A 100%-used week
    prints `Exhausted` rather than the pace band its burn rate alone would grade.
    """
    # `--band --transport <name>` reads that transport's OWN band. Bare `--band` keeps its
    # contract exactly: sc_gate_band gates ANTHROPIC-currency spend and must keep reading the
    # Anthropic band, whatever seat the calling session runs on.
    argv = sys.argv[1:]
    if "--transport" in argv:
        i = argv.index("--transport")
        name = argv[i + 1] if i + 1 < len(argv) else ""
        if not name:
            print("unknown")
            return 3
        known = registered_transports()
        if known is not None and name not in known:
            # Distinct from `unknown`: a typo cannot be fixed by warming a cache, and a caller that
            # cannot tell them apart retries the wrong one.
            print("unregistered")
            return 4
        b, p = provider_band_live(name)
        if not b:
            print("unknown")
            return 3
        print(f"{b}\t{p:.2f}" if "--pressure" in argv and p is not None else b)
        return 0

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
    seven = rl.get("seven_day") if isinstance(rl, dict) else None
    seven = seven if isinstance(seven, dict) else {}
    try:
        p7, band = quota_bands.compute_band(seven.get("used_percentage"), seven.get("resets_at"),
                                            SEVEN_DAY_SECONDS, now)
        ratio = headroom_ratio(seven, now)
    except Exception:
        p7, band, ratio = None, None, None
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
        # Field 5 is the SAME comparison input the guard needs, so a caller cannot be handed a
        # band raised by headroom with no way to weigh it. Absent when the week lasts to its reset,
        # which keeps the four-field shape every other consumer parses.
        if ratio is not None:
            tail += f"\t{ratio:.4f}"
        if "--used" in argv:
            used = float(window["used_percentage"]) if p5 is not None else None
            tail += ("\t" if ratio is None else "") + (f"\t{used:.1f}" if used is not None else "\t")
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

    bands = {w["name"]: w["band"] for w in windows}
    p7 = pressure_for(rl.get("seven_day"), SEVEN_DAY_SECONDS, now)
    p5 = pressure_for(rl.get("five_hour"), FIVE_HOUR_SECONDS, now)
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
        plan = seat_plan()
        host_plan = plan if plan != _session_transport.UNKNOWN else "anthropic"
        print("[budget-posture] " + provider_bands.plan_entry(host_plan, own_capacity, now, "this session"))
        dstate.update({"bands": bands, "p7": p7, "p5": p5})

    try:
        with open(dpath, "w", encoding="utf-8") as fh:
            json.dump(dstate, fh)
    except Exception:
        pass

    try:
        sample_usage(rl, now, seat_plan())
    except Exception:
        pass


if __name__ == "__main__":
    # --band branches BEFORE the fail-open wrapper on purpose: that wrapper
    # collapses every outcome to exit 0, which would erase the exit-3 "band
    # unreadable" signal the sidecar gate depends on. It also reads no stdin.
    if "--band" in sys.argv[1:]:
        sys.exit(band_cli())
    # `--why`: one line explaining an unreadable band, for a caller that already got
    # exit 3 from --band. Exit 1 when the cause is not one this file can name, so a
    # consumer can tell "no explanation" from an empty explanation.
    if "--why" in sys.argv[1:]:
        reason = telemetry_gap_reason()
        if not reason:
            sys.exit(1)
        print(reason)
        sys.exit(0)
    try:
        main()
    except Exception:
        pass  # fail open: advisory telemetry never blocks a prompt
    sys.exit(0)
