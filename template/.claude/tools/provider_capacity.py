#!/usr/bin/env python3
"""Read a transport's capacity, cache first, and validate the shared result schema.

The reading cache and its rate-limit cooldown are one store per account, machine-wide
(`~/.claude/provider_capacity.json`, resolved from the caller's home at call time, with
`PROVIDER_CAPACITY_CACHE` overriding it): a plan's limit is per account, so every checkout and session
shares one reading and excludes the others from probing.

`reading()` returns the cached reading when it is no older than `CACHE_TTL_SECONDS` and none of its
quota windows has passed its `resetsAt` (its numbers no longer describe that window, so an
`exhausted` reading never outlives its reset). Only a miss probes live, and only one process per
transport probes at a time: the probe runs under a lock beside the cache file, and a caller that
waited on it re-reads the cache first, so a fan-out of launchers costs one usage read. A caller
that cannot take the lock within `LIVE_BUDGET_SECONDS` falls back as a failed live read does.

A usage endpoint that answers HTTP 429 is rate limiting the reader, and a second read during that
window only extends the lockout, so `http_failure(429)` is status `rate-limited` and puts its
transport in a cooldown: no probe starts until `_rateLimitedUntil[transport]`. A read that answers
clears the cooldown.

A rate limit or a network or server failure is unknown, never exhaustion: the last good reading is
served while each of its windows has not reset (`_fallback_cache`), and with none the failure is
returned as it is so every route can launch with a warning. A malformed or auth-error result is returned
as it is: a changed meter or a bad key is a fault to see, and a cached reading would hide it. Every live read's outcome is appended beside the
usage samples (`usage_samples.record_read`), since a failed read writes no sample.

A cached `exhausted` or `dispatch-floor` reading (`BLOCKING`) is the one that stops work and the one an
owner's manual quota change makes false, so `reading()` confirms it live like a miss, and never serves
it as a fallback when the confirmation fails: an unconfirmed refusal reads as a failed probe. `cached()`
still returns it, for display; a cache-only admission reader defers it to the launcher's own preflight.

A reader that knows why it cannot read emits status `unknown` with that reason, and the reading
caches and serves like any other: a consumer prints `reason_text` instead of probing again, and an
owner action that clears the reason calls `forget`."""
import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent.parent
sys.path.insert(0, str(TOOLS))
import model_registry  # noqa: E402
from cli_usage import ShapeParser  # noqa: E402

SCHEMA_VERSION = 1
CACHE_TTL_SECONDS = 600
# Measured 2026-09-29 against the Anthropic usage endpoint: two reads a few seconds apart succeed,
# then it answers HTTP 429 with `Retry-After: 0` and keeps answering 429 for about seven minutes.
RATE_LIMIT_COOLDOWN_SECONDS = 420
# Reserved top-level cache key: {transport: epoch}, never a reading.
RATE_LIMIT_KEY = "_rateLimitedUntil"
LIVE_TRIES = 3
RETRY_SLEEP_SECONDS = 2.0
# One preflight stays inside the dispatch hook's 45 s --check window, retries included.
LIVE_BUDGET_SECONDS = 40.0
STATUSES = {
    "available", "exhausted", "dispatch-floor", "insufficient", "auth-error",
    "network-error", "malformed", "rate-limited", "unknown", "unsupported",
}
SOURCE_KINDS = {"live", "cache", "unsupported"}
CACHEABLE = {"available", "exhausted", "dispatch-floor", "insufficient", "unknown"}
# A cached reading in one of these refuses work, so a reader confirms it live before acting on it: the
# plan may have been reset or topped up since it was read, and nothing in the cache says so.
BLOCKING = {"exhausted", "dispatch-floor"}
# Failure-shaped statuses: a typed error and no quota or balance. `rate-limited` is its own status so no
# consumer can read a meter refusal as an allowance fact, but it validates like a failure.
FAILURE_STATUSES = {"auth-error", "network-error", "malformed", "rate-limited"}
# A meter that could not be read is not an exhausted plan: every route launches on these with a warning
# and refuses only on a reading that shows no room (`exhausted`, `dispatch-floor`, `insufficient`,
# `auth-error`) or a reader that itself fails.
UNREADABLE = frozenset({"rate-limited", "network-error", "malformed", "unknown"})
# The failure kinds a cache fallback may carry: the live probe's fault, or the endpoint's own
# rate limit.
FALLBACK_KINDS = ("network", "server", "rate-limit")


class CapacityError(RuntimeError):
    pass


def http_failure(code, endpoint, retry_after=None):
    """The (status, error) every HTTP capacity probe returns for an HTTP error from `endpoint`.

    A 429 is the endpoint rate limiting the reader, so it is status `rate-limited` and `reading()`
    starts the transport's cooldown instead of re-probing into it; one mapping keeps that true for
    every plan. `httpStatus` and `retryAfter` ride the error so the read's recorded outcome names them.
    """
    if code in (401, 403):
        status, error = "auth-error", {"kind": "auth",
                                       "message": "%s rejected the credential (HTTP %d)" % (endpoint, code)}
    elif code == 429:
        status, error = "rate-limited", {"kind": "rate-limit",
                                         "message": "%s returned HTTP 429 (rate limited)" % endpoint}
    else:
        status, error = "network-error", {"kind": "server" if code >= 500 else "network",
                                          "message": "%s returned HTTP %d" % (endpoint, code)}
    error["httpStatus"] = code
    if retry_after is not None:
        error["retryAfter"] = retry_after
    return status, error


def _utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _epoch(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if float("-inf") < float(value) < float("inf") else None
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _finite(value, low=None, high=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    value = float(value)
    if not float("-inf") < value < float("inf"):
        return False
    return (low is None or value >= low) and (high is None or value <= high)


def validate_reading(value, transport, cost_model):
    errors = []
    if not isinstance(value, dict):
        return ["reading is not an object"]
    if value.get("schemaVersion") != SCHEMA_VERSION:
        errors.append("schemaVersion must be 1")
    if value.get("transport") != transport:
        errors.append("transport mismatch")
    if value.get("costModel") != cost_model:
        errors.append("costModel mismatch")
    source = value.get("sourceKind")
    status = value.get("status")
    if source not in SOURCE_KINDS:
        errors.append("unknown sourceKind")
    if status not in STATUSES:
        errors.append("unknown status")
    if status == "dispatch-floor" and cost_model != "plan-quota":
        errors.append("dispatch-floor requires plan-quota")
    if _epoch(value.get("observedAt")) is None:
        errors.append("observedAt must be ISO-8601 or epoch")
    quota = value.get("quota")
    balance = value.get("balance")
    if quota is not None and balance is not None:
        errors.append("quota and balance are mutually exclusive")
    if status == "unsupported":
        if source != "unsupported" or quota is not None or balance is not None:
            errors.append("unsupported result shape is invalid")
    elif status == "unknown":
        # The reader cannot establish the reading and says why. Distinct from `malformed` (a source
        # that yielded nothing usable) because the reason is a fact a consumer prints and a warm
        # cannot change.
        error = value.get("error")
        if quota is not None or balance is not None:
            errors.append("unknown carries no quota or balance")
        if not isinstance(error, dict) or not isinstance(error.get("message"), str) or not error["message"]:
            errors.append("unknown needs a stated reason")
    elif status in FAILURE_STATUSES:
        error = value.get("error")
        if source != "live" or quota is not None or balance is not None:
            errors.append("failure result shape is invalid")
        if not isinstance(error, dict) or not isinstance(error.get("kind"), str):
            errors.append("failure needs typed error")
    elif cost_model == "plan-quota":
        if not isinstance(quota, dict) or balance is not None:
            errors.append("plan quota needs quota envelope")
        else:
            windows = quota.get("windows")
            names = set()
            computable = 0
            if not isinstance(windows, list) or not windows:
                errors.append("quota windows missing")
            else:
                for win in windows:
                    if not isinstance(win, dict) or not isinstance(win.get("name"), str):
                        errors.append("quota window invalid")
                        continue
                    names.add(win["name"])
                    used = win.get("usedPercent")
                    if not _finite(used, 0, 100):
                        errors.append("quota usedPercent invalid")
                    ratio = win.get("runoutRatio")
                    if ratio is not None and not _finite(ratio, 0):
                        errors.append("quota runoutRatio invalid")
                    if win.get("band") is None:
                        errors.append("quota window lacks a computable band")
                    elif not isinstance(win.get("band"), str) or not _finite(win.get("pressure"), 0):
                        errors.append("quota window band or pressure invalid")
                    elif win.get("resetsAt") is None and used != 0:
                        # Only a dormant window (0% used, no reset) is banded without a reset.
                        errors.append("quota window with use lacks a reset time")
                    else:
                        computable += 1
            if windows and computable == 0:
                errors.append("quota has no computable window")
            for key in ("dispatchBand", "routingBand", "bindingWindow"):
                if not isinstance(quota.get(key), str) or not quota.get(key):
                    errors.append("quota %s missing" % key)
            # Which window supplied `routingBand` has to be readable off the reading: a
            # consumer comparing two transports must not re-derive it from window lengths.
            if status in ("available", "exhausted", "dispatch-floor"):
                routing_window = quota.get("routingWindow")
                if not isinstance(routing_window, str) or not routing_window:
                    errors.append("quota routingWindow missing")
                elif routing_window not in names:
                    errors.append("quota routingWindow names no reported window")
                elif status == "available":
                    # Exhausted is a status-level override, so a spent capture may report a
                    # routing band no row carries; while usable, the band must be that row's.
                    row = next((w for w in windows
                                if isinstance(w, dict) and w.get("name") == routing_window), None)
                    if isinstance(row, dict) and row.get("band") != quota.get("routingBand"):
                        errors.append("quota routingBand disagrees with its routing window")
            if status == "dispatch-floor":
                row = next((w for w in (windows or []) if isinstance(w, dict)
                            and w.get("name") == quota.get("bindingWindow")), {})
                floor = row.get("dispatchFloorPercent")
                used = row.get("usedPercent")
                if (not _finite(floor, 0, 100) or floor == 100 or not _finite(used, 0, 100)
                        or not floor <= used < 100 or _epoch(row.get("resetsAt")) is None):
                    errors.append("dispatch-floor needs binding window use, floor below 100 and reset")
                if isinstance(quota.get("credits"), dict) and quota["credits"].get("available"):
                    errors.append("dispatch-floor cannot carry usable extra usage")
            credits = quota.get("credits")
            if credits is not None and not isinstance(credits, dict):
                errors.append("credits must be object or null")
    elif cost_model == "free":
        errors.append("a free transport has no amount to read")
    elif cost_model == "marginal-usd":
        if not isinstance(balance, dict) or quota is not None:
            errors.append("marginal USD needs balance envelope")
        elif not _finite(balance.get("amount"), 0) or not isinstance(balance.get("currency"), str):
            errors.append("balance envelope invalid")
    if source == "cache":
        failure = value.get("liveFailure")
        if not isinstance(failure, dict) or failure.get("kind") not in FALLBACK_KINDS:
            errors.append("cache result needs a %s liveFailure" % "/".join(FALLBACK_KINDS))
    elif value.get("liveFailure") is not None:
        errors.append("liveFailure is cache-only")
    return errors


def _cache_path():
    """The one capacity store for this machine's account: `~/.claude/provider_capacity.json`, resolved
    from the home at call time (a proof plants its own), with `PROVIDER_CAPACITY_CACHE` overriding."""
    override = os.environ.get("PROVIDER_CAPACITY_CACHE")
    return override or str(Path(os.path.expanduser("~")) / ".claude" / "provider_capacity.json")


def _load_hook_state():
    """`hooks/_hook_state.py`, the house owner of the locked read-modify-write the cache needs.

    Several probes can finish at once (a fan-out, a gate preflight, two sessions), and the cache
    holds one entry per transport: an unlocked read-modify-write drops the entries a sibling saved
    in between.
    """
    path = ROOT / ".claude" / "hooks" / "_hook_state.py"
    try:
        spec = importlib.util.spec_from_file_location("provider_capacity_hook_state", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def _read_cache(path, transport, cost_model, now, max_age=CACHE_TTL_SECONDS):
    """One transport's reading from the cache, or None when it is unreadable or older than `max_age`.

    The reserved `_rateLimitedUntil` key is not a reading: a transport's entry is looked up by the
    transport's own name, so a cooldown table is never returned as one.
    """
    try:
        entry = json.loads(Path(path).read_text(encoding="utf-8")).get(transport)
    except Exception:
        return None
    if validate_reading(entry, transport, cost_model):
        return None
    # Old Anthropic OAuth captures called a floor crossing exhausted. Re-probe rather than serve
    # that lie. A console credit capture carries `storedCostRows` in its credits block, which no
    # OAuth capture writes, so it is a real reading and is served.
    credits = ((entry.get("quota") or {}).get("credits")) if isinstance(entry.get("quota"), dict) else None
    console_credit = isinstance(credits, dict) and "storedCostRows" in credits
    if (cost_model == "plan-quota" and entry.get("status") == "exhausted"
            and model_registry.route_of(transport) == "anthropic" and not console_credit
            and any("dispatchFloorPercent" not in w for w in entry["quota"]["windows"])):
        return None
    if entry.get("status") == "dispatch-floor" and _reset_passed(entry, now):
        return None
    observed = _epoch(entry.get("observedAt"))
    if observed is None or now - observed < -300 or now - observed > max_age:
        return None
    return entry


def _reset_passed(entry, now):
    """Whether any quota window of `entry` has passed its `resetsAt`."""
    windows = ((entry.get("quota") or {}).get("windows")) or []
    for win in windows:
        reset = _epoch(win.get("resetsAt")) if isinstance(win, dict) else None
        if reset is not None and reset <= now:
            return True
    return False


def _fresh(path, transport, cost_model, now):
    """`_read_cache` within the TTL, minus a reading whose window has reset since."""
    entry = _read_cache(path, transport, cost_model, now)
    if entry is None or _reset_passed(entry, now):
        return None
    return entry


def _fallback_cache(path, transport, cost_model, now):
    """The last good reading a failed probe or a cooldown may serve, never a blocking one.

    A window's used share and reset describe one allowance period; once that reset has passed the
    share belongs to a period that no longer exists, so the window is dropped rather than served
    stale. The remaining windows still place a job (a weekly reading outlives a five-hour one across
    its reset), and a reading whose routing window has reset cannot place a job at all."""
    entry = _read_cache(path, transport, cost_model, now, max_age=float("inf"))
    if entry is None or entry.get("status") in BLOCKING:
        return None
    quota = entry.get("quota")
    if not isinstance(quota, dict):
        return entry
    windows = [w for w in (quota.get("windows") or []) if isinstance(w, dict)]
    if not windows:
        return None
    kept = [w for w in windows
            if _epoch(w.get("resetsAt")) is None or _epoch(w.get("resetsAt")) > now]
    routing = quota.get("routingWindow")
    if not kept or (routing is not None and routing not in {w.get("name") for w in kept}):
        return None
    if len(kept) == len(windows):
        return entry
    served = copy.deepcopy(entry)
    served["quota"]["windows"] = kept
    return served


def _live_lock_path(transport, cache_path):
    """The single-reader lock file for `transport`, beside the cache file."""
    return "%s.%s.lock" % (cache_path, transport)


def _load_file_lock():
    path = ROOT / ".claude" / "hooks" / "_file_lock.py"
    try:
        spec = importlib.util.spec_from_file_location("provider_capacity_file_lock", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def _rate_limited_until(path, transport):
    """The epoch `transport` may probe again after a rate-limit failure, or None."""
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8")).get(RATE_LIMIT_KEY)
    except Exception:
        return None
    if not isinstance(table, dict):
        return None
    until = table.get(transport)
    if isinstance(until, bool) or not isinstance(until, (int, float)):
        return None
    if not _finite(until, 1):
        return None
    return float(until)


def _write_cache(path, transport, reading):
    """Store one transport's reading and clear its rate-limit cooldown. False when the lock cannot
    be taken — never a racy write.

    The advisory cache is not worth a lost sibling entry, and `update_json_locked` writes nothing
    when it cannot take the lock, so this returns False and the caller keeps its live reading. Only
    a successful live read reaches here, which is why the cooldown clear rides the same locked
    read-modify-write: a transport that just answered is not rate limited.
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    state = _load_hook_state()
    if state is None:
        return False

    def store(blob):
        blob[transport] = reading
        table = blob.get(RATE_LIMIT_KEY)
        if isinstance(table, dict) and transport in table:
            del table[transport]
            if not table:
                del blob[RATE_LIMIT_KEY]
        return blob

    written, _ = state.update_json_locked(str(path), store)
    return written


def _record_rate_limit(path, transport, until):
    """Start `transport`'s cooldown through the same locked read-modify-write the cache uses."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    state = _load_hook_state()
    if state is None:
        return False

    def store(blob):
        table = blob.get(RATE_LIMIT_KEY)
        if not isinstance(table, dict):
            table = {}
        table[transport] = until
        blob[RATE_LIMIT_KEY] = table
        return blob

    written, _ = state.update_json_locked(str(path), store)
    return written


def _credential(cfg):
    name = cfg.get("credentialVar")
    if isinstance(name, str) and os.environ.get(name):
        return os.environ[name]
    path = cfg.get("credentialFile")
    if not isinstance(name, str) or not isinstance(path, str):
        return None
    try:
        text = Path(os.path.expanduser(path)).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    pattern = re.compile(r"^\s*(?:set\s+)?%s=(.*)$" % re.escape(name), re.I | re.M)
    match = pattern.search(text)
    if not match:
        return None
    return match.group(1).strip().strip('"')


PROBE_TIMEOUT_CAP_SECONDS = 35


def probe_timeout(spec):
    """The probe's `timeoutSeconds`, plus its `refresh.timeoutSeconds` when it may refresh a token
    first, capped at PROBE_TIMEOUT_CAP_SECONDS."""
    timeout = spec.get("timeoutSeconds", 30)
    refresh = spec.get("refresh")
    extra = refresh.get("timeoutSeconds") if isinstance(refresh, dict) else None
    if _finite(timeout) and _finite(extra, 0):
        timeout = min(PROBE_TIMEOUT_CAP_SECONDS, timeout + extra)
    return timeout


def _run_probe(spec, transport, token=None):
    command = spec.get("command")
    args = list(spec.get("args") or [])
    if not isinstance(command, str) or not command:
        raise CapacityError("capacity probe command is missing")
    if command in ("python", "python3"):
        command = sys.executable
    timeout = probe_timeout(spec)
    if not _finite(timeout, 1, PROBE_TIMEOUT_CAP_SECONDS + 1):
        raise CapacityError("capacity probe timeout must be 1..35 seconds")
    try:
        probe_env = dict(os.environ, PROVIDER_CAPACITY_TRANSPORT=transport)
        if token:
            probe_env["PROVIDER_CAPACITY_TOKEN"] = token
        result = subprocess.run(
            [command] + args, cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=float(timeout),
            env=probe_env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {
            "schemaVersion": 1, "transport": transport,
            "costModel": "unknown", "sourceKind": "live", "observedAt": _utc(time.time()),
            "status": "network-error", "error": {"kind": "network", "message": "probe timed out"},
            "liveFailure": None, "quota": None, "balance": None,
        }
    if result.returncode != 0:
        raise CapacityError("capacity probe exited %d: %s" % (result.returncode, result.stderr[-500:]))
    try:
        parsed = json.loads(result.stdout)
    except Exception as exc:
        raise CapacityError("capacity probe returned invalid JSON: %s" % exc)
    if not isinstance(parsed, dict):
        raise CapacityError("capacity probe returned a non-object")
    return parsed


def live_reading(spec, transport, cfg, runner=None):
    """Read live capacity once, retrying only a transient network failure.

    A single probe timeout is usually transient: measured 2026-09-15, one 15 s timeout voided
    benchmark cell ARM-T7-FLASH-r1 at $0 while the endpoint answered in 0.5 s a minute later.
    Any parsed answer - available, insufficient, exhausted, auth-error, malformed - is an answer
    and never retries, and neither does a `rate-limit` failure: the endpoint asked for less
    traffic, so another attempt would extend the lockout the caller is about to wait out. Another
    attempt runs only while it still fits LIVE_BUDGET_SECONDS, so a slow-timeout transport spends
    fewer tries rather than overrunning the preflight window.
    """
    attempt_cost = float((spec or {}).get("timeoutSeconds") or 30)
    started = time.monotonic()
    for attempt in range(1, LIVE_TRIES + 1):
        live = runner(spec, transport) if runner else _run_probe(spec, transport, _credential(cfg))
        rate_limited = (live.get("error") or {}).get("kind") == "rate-limit"
        if live.get("status") != "network-error" or rate_limited or attempt == LIVE_TRIES:
            return live
        if time.monotonic() - started + RETRY_SLEEP_SECONDS + attempt_cost > LIVE_BUDGET_SECONDS:
            return live
        time.sleep(RETRY_SLEEP_SECONDS)
    return live


def routing_view(reading):
    """Reduce a normalized reading to its routing band and the window rows behind it, or None.

    One reduction over capacity readings: `provider_bands.probe` reads live-first capacity and the
    CLI's plan view reads it through this same reduction. Both ask the same question — which band
    routes, and which window's pace that band came from — so the rule lives here, beside the
    reading shape it reads.

    Returns {"band", "binding", "routing"}: `binding` is the window that will actually stop work,
    `routing` the one whose band a routing comparison may weigh. A window the reading does not
    name is {}.
    """
    if not isinstance(reading, dict):
        return None
    quota = reading.get("quota")
    if not isinstance(quota, dict):
        quota = {}
    band = {"exhausted": "Exhausted", "dispatch-floor": "Dispatch floor"}.get(
        reading.get("status"), quota.get("routingBand"))
    if not band:
        return None
    windows = [w for w in (quota.get("windows") or []) if isinstance(w, dict)]

    def row(key):
        return next((w for w in windows if w.get("name") == quota.get(key)), None) or {}

    return {"band": band, "binding": row("bindingWindow"), "routing": row("routingWindow")}


def reason_text(reading):
    """The reading's own stated reason, one line, or None: `unknown: <message>` for an `unknown`
    status, else the failure's typed message."""
    if not isinstance(reading, dict):
        return None
    error = reading.get("error") if isinstance(reading.get("error"), dict) else {}
    message = " ".join(str(error.get("message") or "").split())
    if reading.get("status") == "unknown":
        return "unknown: " + (message or "the reader gave no reason")
    return message or None


def floor_refusal(reading, now=None):
    """The measured admission cutoff, shared by native, launcher and plan-room output."""
    quota = reading.get("quota") or {}
    name = quota.get("bindingWindow")
    row = next(w for w in quota.get("windows") or [] if w.get("name") == name)
    reset = _epoch(row["resetsAt"])
    now = time.time() if now is None else now
    when = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(reset))
    minutes = max(0, int((reset - now) / 60))
    return ("%s %s window %g%% used, at its %g%% dispatch floor "
            "(a job started here can run out mid-step); resets %s (in %d min)" %
            (reading["transport"], name, row["usedPercent"], row["dispatchFloorPercent"], when, minutes))


def host_band_fields(reading, min_band=None):
    """The host-band gate's facts, in the launcher's own band vocabulary.

    `{status, band, pressure, satisfies}`: `band` is the window that routes, `pressure` its
    number (or the word that says why a spent allowance reads Hot), and `satisfies` is the
    floor comparison -- 0 at or above, 1 below, 2 a band name the roster does not know, empty
    when the reading names no band to compare. The launcher prints its refusals; this reduces
    the reading so the shell no longer carries a copy of the schema.
    """
    quota = reading.get("quota") or {}
    windows = quota.get("windows") or []
    window = (next((w for w in windows if w.get("name") == quota.get("routingWindow")), None)
              or next((w for w in windows if w.get("name") == quota.get("bindingWindow")), {}))
    status = reading.get("status") or ""
    band = quota.get("routingBand") or ""
    pressure = window.get("pressure") if window.get("pressure") is not None else ""
    if status == "exhausted":
        band, pressure = "Hot", "spent"
    elif status == "dispatch-floor":
        band, pressure = "Hot", "dispatch-floor"
    satisfies = ""
    if min_band is not None and status in ("available", "exhausted", "dispatch-floor") and band:
        try:
            satisfies = 0 if model_registry.band_satisfies(band, min_band) else 1
        except model_registry.RegistryError:
            satisfies = 2
    return {"status": status, "band": band, "pressure": pressure, "satisfies": satisfies}


def capacity_fields(reading):
    """The amount gate's facts: `{status, band, amount, source, unreadable, detail}`.

    `detail` is the floor refusal's evidence or the unreadable meter's own reason; a malformed
    reading raises so the caller can name that, rather than reading a missing key as empty.
    """
    status = reading["status"]
    source = reading["sourceKind"]
    quota = reading.get("quota") or {}
    balance = reading.get("balance") or {}
    unreadable = 1 if status in UNREADABLE else 0
    detail = ""
    if status == "dispatch-floor":
        detail = floor_refusal(reading)
    elif unreadable:
        detail = (reading.get("error") or {}).get("message") or ""
    amount = balance.get("amount")
    # One line per read: a provider message that carried a newline would otherwise cut the line
    # protocol, and the launcher prints this text into one refusal line anyway.
    detail = " ".join(str(detail).split())
    return {"status": status, "band": quota.get("dispatchBand") or "", "amount": "" if amount is None else amount,
            "source": source, "unreadable": unreadable, "detail": detail}


def _cache_fallback(cached, kind, now, message=None):
    """The cached reading served where a live probe failed, typed with that failure."""
    fallback = copy.deepcopy(cached)
    fallback["sourceKind"] = "cache"
    observed = _epoch(cached.get("observedAt"))
    age = int(max(0.0, now - observed)) if observed is not None else 0
    detail = message or "live capacity probe failed"
    if kind != "rate-limit":
        detail = "%s; reading is %d s old" % (detail, age)
    fallback["liveFailure"] = {
        "kind": kind if kind in FALLBACK_KINDS else "network",
        "message": detail,
    }
    return fallback


def _rate_limit_message(transport, until, minutes=None):
    """`the anthropic usage meter is rate limited until <time>`; with the last reading's age when known."""
    text = "the %s usage meter is rate limited until %s" % (transport, _utc(until))
    return text + ("; last reading %d min old" % minutes if minutes is not None else "")


def _last_age_minutes(cached, now):
    observed = _epoch(cached.get("observedAt")) if isinstance(cached, dict) else None
    return None if observed is None else int(max(0.0, now - observed)) // 60


def _cooldown_reading(transport, cost_model, until, now, cache_path=None):
    """The rate-limit refusal for a transport in cooldown with no usable reading behind it.

    It is status `rate-limited`, never `network-error`: the meter answered, and what it said is that
    it will not read for this plan until `until`. The last reading's age says how far back the last
    fact about the allowance is."""
    cached = None
    if cache_path is not None:
        try:
            cached = _read_cache(cache_path, transport, cost_model, now, max_age=float("inf"))
        except Exception:
            cached = None
    return {
        "schemaVersion": 1, "transport": transport, "costModel": cost_model,
        "sourceKind": "live", "observedAt": _utc(now), "status": "rate-limited",
        "error": {"kind": "rate-limit",
                  "message": _rate_limit_message(transport, until, _last_age_minutes(cached, now))},
        "liveFailure": None, "quota": None, "balance": None,
    }


def cached(transport, data=None, now=None, cache_path=None):
    """Return a fresh normalized cached reading without starting a live probe."""
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    cfg = (data.get("transports") or {}).get(transport)
    if not isinstance(cfg, dict):
        return None
    return _fresh(cache_path or _cache_path(), transport, cfg.get("costModel"), now)


def confirmed_blocking(transport, data, timeout, run, cwd=None):
    """The cached reading, with a BLOCKING one re-read live through this CLI under `timeout` seconds.

    `run(argv, timeout, cwd=, env=)` is a bounded runner returning `returncode` and `stdout`. No cache or an
    open cached reading spawns nothing. A blocking reading the live read fails to confirm (no time, a failed
    or timed-out run, an invalid reading) returns None: an unconfirmed refusal decides nothing.
    """
    got = cached(transport, data=data)
    if got is None or got.get("status") not in BLOCKING:
        return got
    if timeout < 1:
        return None
    result = run([sys.executable, str(Path(__file__).resolve()), transport], timeout,
                 cwd=cwd or str(TOOLS), env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if result.returncode != 0:
        return None
    try:
        live = json.loads(result.stdout)
    except ValueError:
        return None
    return None if validate_reading(live, transport, model_registry.cost_model_for(transport, data)) else live


def _observed_before(entry, newer_than):
    """Whether `entry` was observed before `newer_than`: it cannot say what happened since."""
    if newer_than is None:
        return False
    observed = _epoch(entry.get("observedAt"))
    return observed is None or observed < newer_than


def last_cached(transport, data=None, now=None, cache_path=None):
    """The transport's newest cached reading whatever its age, or None when none validates or its
    window has already reset. A stale band and its age are facts a cold plan's clause prints."""
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    cfg = (data.get("transports") or {}).get(transport)
    if not isinstance(cfg, dict):
        return None
    entry = _read_cache(cache_path or _cache_path(), transport, cfg.get("costModel"), now,
                        max_age=float("inf"))
    if entry is None or _reset_passed(entry, now):
        return None
    return entry


def forget(transport, cache_path=None):
    """Drop `transport`'s cached reading after an owner action cleared its reason, so the next reader
    probes. False when the cache cannot be locked, never a racy write."""
    path = cache_path or _cache_path()
    state = _load_hook_state()
    if state is None:
        return False

    def drop(blob):
        blob.pop(transport, None)
        return blob

    try:
        written, _ = state.update_json_locked(str(path), drop)
    except Exception:
        return False
    return written


def reading(transport, data=None, now=None, cache_path=None, runner=None, newer_than=None):
    """`transport`'s reading. A caller whose decision turns on what happened after `newer_than` (an epoch)
    passes it: a cached reading observed earlier is a miss, so the answer is live or a failed read."""
    data = data if data is not None else model_registry.load()
    now = time.time() if now is None else now
    cfg = (data.get("transports") or {}).get(transport)
    if not isinstance(cfg, dict):
        raise CapacityError("unknown transport: " + transport)
    cost_model = cfg.get("costModel")
    cache_path = cache_path or _cache_path()
    fresh = _fresh(cache_path, transport, cost_model, now)
    if fresh is not None and fresh.get("status") not in BLOCKING and not _observed_before(fresh, newer_than):
        return fresh
    if cfg.get("capacityUnsupported") is not None:
        return {
            "schemaVersion": 1, "transport": transport, "costModel": cost_model,
            "sourceKind": "unsupported", "observedAt": _utc(now), "status": "unsupported",
            "error": None, "liveFailure": None, "quota": None, "balance": None,
        }
    spec = cfg.get("capacityProbe")
    if not isinstance(spec, dict):
        raise CapacityError("transport has no capacity source: " + transport)
    cooling = _cooldown_answer(cache_path, transport, cost_model, now)
    if cooling is not None:
        return cooling
    # The lock covers the recheck, the probe and its store, so a waiter that takes it next finds
    # the stored reading or cooldown. An unloadable lock module probes unlocked: more reads, never none.
    locks = _load_file_lock()
    Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
    lock_path = _live_lock_path(transport, cache_path)
    handle = locks.acquire(lock_path, 0) if locks else None
    waited = locks is not None and handle is None
    if waited:
        handle = locks.acquire(lock_path, LIVE_BUDGET_SECONDS)
    if locks is not None and handle is None:
        return _failed_read(transport, cost_model, cache_path, now, "another process is reading %s capacity" % transport)
    try:
        fresh = _fresh(cache_path, transport, cost_model, now)
        if fresh is not None and not _observed_before(fresh, newer_than) and (
                fresh.get("status") not in BLOCKING or (_epoch(fresh.get("observedAt")) or 0) >= now - 2):
            return fresh
        cooling = _cooldown_answer(cache_path, transport, cost_model, now)
        if cooling is not None:
            return cooling
        if waited:
            return _failed_read(transport, cost_model, cache_path, now,
                                "another process just read %s capacity and stored no result" % transport)
        return _settle(live_reading(spec, transport, cfg, runner), transport, cost_model, cache_path, now)
    finally:
        if handle is not None:
            locks.release(handle)


def _failed_read(transport, cost_model, cache_path, now, message):
    return _settle({
        "schemaVersion": 1, "transport": transport, "costModel": cost_model,
        "sourceKind": "live", "observedAt": _utc(now), "status": "network-error",
        "error": {"kind": "network", "message": message},
        "liveFailure": None, "quota": None, "balance": None,
    }, transport, cost_model, cache_path, now, record=False)


def _cooldown_answer(cache_path, transport, cost_model, now):
    """The reading to return while `transport` is in a rate-limit cooldown, else None.

    A rate-limited endpoint is not asked again before its cooldown ends: another read only extends
    the lockout, and every session and hook sharing this plan would pay it.
    """
    until = _rate_limited_until(cache_path, transport)
    if until is None or until <= now:
        return None
    cached = _fallback_cache(cache_path, transport, cost_model, now)
    if cached is not None:
        return _cache_fallback(cached, "rate-limit", now,
                               _rate_limit_message(transport, until, _last_age_minutes(cached, now)))
    return _cooldown_reading(transport, cost_model, until, now, cache_path)


def _record_read(transport, live, now, cache_path):
    """Append one live read's outcome beside the usage samples: time, status, HTTP code, Retry-After and
    the checkout that asked. A failed read writes no sample, so this is the only record it leaves."""
    try:
        import usage_samples
        usage_samples.record_read({
            "ts": now, "transport": transport, "status": live.get("status"),
            "httpStatus": (live.get("error") or {}).get("httpStatus"),
            "retryAfter": (live.get("error") or {}).get("retryAfter"),
            "checkout": str(ROOT), "cache": str(cache_path),
        }, now=now, path=_read_log_path(cache_path))
    except Exception:
        return


def _read_log_path(cache_path):
    """Where live read outcomes go: `HARNESS_CAPACITY_READS`, else beside the usage samples, else
    beside a planted cache (never into the account-wide file from a proof)."""
    override = os.environ.get("HARNESS_CAPACITY_READS")
    if override:
        return override
    default = _cache_path()
    if cache_path and os.path.normcase(os.path.abspath(cache_path)) != os.path.normcase(default):
        return str(cache_path) + ".reads.jsonl"
    import usage_samples
    return os.path.join(os.path.dirname(usage_samples.samples_path()), "capacity_reads.jsonl")


def _settle(live, transport, cost_model, cache_path, now, record=True):
    """Validate a live result, store it or its cooldown, and fall back to the last good reading on failure.

    `record` is False for a result a lock wait produced rather than a probe, so the read log holds
    only reads that actually reached the meter."""
    if live.get("costModel") == "unknown":
        live["costModel"] = cost_model
    errors = validate_reading(live, transport, cost_model)
    if errors:
        raise CapacityError("invalid %s capacity result: %s" % (transport, "; ".join(errors)))
    if record:
        _record_read(transport, live, now, cache_path)
    if live.get("status") in CACHEABLE and live.get("sourceKind") == "live":
        _write_cache(cache_path, transport, copy.deepcopy(live))
        _sample_usage(transport, cost_model, live, now, cache_path)
        return live
    if live.get("status") in FAILURE_STATUSES:
        kind = (live.get("error") or {}).get("kind")
        if kind in FALLBACK_KINDS:
            until = now + RATE_LIMIT_COOLDOWN_SECONDS
            if kind == "rate-limit":
                _record_rate_limit(cache_path, transport, until)
            cached = _fallback_cache(cache_path, transport, cost_model, now)
            if cached is not None:
                message = (_rate_limit_message(transport, until, _last_age_minutes(cached, now))
                           if kind == "rate-limit" else (live.get("error") or {}).get("message"))
                fallback = _cache_fallback(cached, kind, now, message)
                if validate_reading(fallback, transport, cost_model):
                    raise CapacityError("generated cache fallback is invalid")
                return fallback
            if kind == "rate-limit":
                return _cooldown_reading(transport, cost_model, until, now, cache_path)
    return live


def _sample_usage(transport, cost_model, reading, now, cache_path=None):
    """Append one plan-usage sample per window of a fresh plan-quota reading, keyed by `transport`.

    This is the one place a fresh reading is stored, so every plan's samples come from the same
    observation the cache keeps. A reading settled into a cache other than the default one is
    planted, so with no HARNESS_USAGE_SAMPLES its samples go beside that cache, never into the
    account-wide file. Never raises: a sampler failure costs only the sample."""
    if cost_model != "plan-quota":
        return
    path = None
    default = _cache_path()
    if cache_path and not os.environ.get("HARNESS_USAGE_SAMPLES") \
            and os.path.normcase(os.path.abspath(cache_path)) != os.path.normcase(default):
        path = str(cache_path) + ".usage_samples.jsonl"
    try:
        import usage_samples
        ts = _epoch(reading.get("observedAt"))
        ts = now if ts is None else ts
        rows = [{"ts": ts, "provider": transport, "plan": transport, "window": w.get("name"),
                 "used": w.get("usedPercent"), "resets_at": _epoch(w.get("resetsAt")),
                 "windowDurationMins": w.get("windowDurationMins")}
                for w in ((reading.get("quota") or {}).get("windows") or [])
                if isinstance(w, dict) and w.get("usedPercent") is not None and w.get("name")]
        if rows:
            usage_samples.record(rows, now=ts, path=path)
    except Exception:
        return


# One parser per operation, like the registry's commands: a refusal prints the shape it accepts and one
# call that works, never a hand-rolled usage line.
# ---- a planted `available` world ---------------------------------------------------------------
# A proof, a replay or a preview that must read capacity without a live probe writes one `available` reading per
# probed transport. These are the cache format's planted writer: its shapes are this module's (`SCHEMA_VERSION`,
# `costModel`, `sourceKind`, the quota windows), so no test helper re-authors them.
def available_reading(transport, cfg, now):
    """A fresh `available` reading for `transport` (registry entry `cfg`) at epoch `now`."""
    entry = {"schemaVersion": SCHEMA_VERSION, "transport": transport, "costModel": cfg.get("costModel"),
             "sourceKind": "live", "observedAt": _utc(now), "status": "available",
             "error": None, "liveFailure": None, "quota": None, "balance": None}
    if cfg.get("costModel") == "plan-quota":
        # What a real probe emits for 10% of a week used at half-week: pace 0.2, run-out 9.0.
        entry["quota"] = {"windows": [{"name": "seven_day", "usedPercent": 10.0, "resetsAt": now + 302400,
                                       "windowDurationMins": 10080, "pressure": 0.2, "band": "Surplus",
                                       "runoutRatio": 9.0}],
                          "dispatchBand": "Surplus", "routingBand": "Surplus", "routingWindow": "seven_day",
                          "bindingWindow": "seven_day", "credits": None}
    else:
        entry["balance"] = {"amount": 100.0, "currency": "USD"}
    return entry


def write_capacity_cache(path, data=None):
    """Write one `available_reading` per probed transport of registry document `data` to `path`, and return `path`.
    `data` defaults to this checkout's registry (`model_registry.load()`)."""
    data = model_registry.load() if data is None else data
    now = time.time()
    blob = {name: available_reading(name, cfg, now) for name, cfg in (data.get("transports") or {}).items()
            if isinstance(cfg, dict) and cfg.get("capacityProbe")}
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(blob, fh)
    return path


def _host_band_parser():
    ap = ShapeParser(prog="provider_capacity.py host-band", add_help=False)
    ap.accepts = "<plan> [--min-band <band>]"
    ap.example = "provider_capacity.py host-band my-plan --min-band Hot"
    ap.add_argument("plan")
    ap.add_argument("--min-band")
    return ap


def _transport_parser():
    ap = ShapeParser(prog="provider_capacity.py", add_help=False)
    ap.accepts = "<transport> [--fields]"
    ap.example = "provider_capacity.py anthropic --fields"
    ap.add_argument("transport")
    ap.add_argument("--fields", action="store_true")
    return ap


def main(argv):
    if argv[:1] == ["host-band"]:
        args = _host_band_parser().parse_args(argv[1:])
        try:
            value = reading(args.plan)
        except CapacityError as exc:
            print("provider capacity failed: %s" % exc, file=sys.stderr)
            return 2
        try:
            row = host_band_fields(value, args.min_band)
        except (AttributeError, TypeError) as exc:
            print("provider capacity output is malformed: %s" % exc, file=sys.stderr)
            return 3
        model_registry.print_launch_facts(row)
        return 0
    args = _transport_parser().parse_args(argv)
    try:
        value = reading(args.transport)
    except CapacityError as exc:
        print("provider capacity failed: %s" % exc, file=sys.stderr)
        return 2
    if args.fields:
        try:
            row = capacity_fields(value)
        except (KeyError, AttributeError, TypeError) as exc:
            print("provider capacity output is malformed: %s" % exc, file=sys.stderr)
            return 3
        model_registry.print_launch_facts(row)
        return 0
    print(json.dumps(value, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
