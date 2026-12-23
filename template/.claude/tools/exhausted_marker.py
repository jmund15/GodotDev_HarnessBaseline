"""The sidecar usage-limit marker files: who is spent, until when, and what clears it.

Layout: <dir>/<transport>.json, and for one pool member <dir>/members/<transport>/<member>.json, which never refuses
the rest of its transport. The default folder is under the home, not the repository, so every session, worktree and
fan-out on the machine reads the same marker. `refusal` answers a launch (provider_bands.may_start), `standing` answers a
placement, `mark` records a stop (tools/job_runner.py)."""
import json
import os
import sys
import time
from pathlib import Path

# A limit whose stream named no reset time, and an unreadable marker, hold this long.
DEFAULT_SECONDS = 1800
REFUSED = 10


def exhausted_dir():
    return Path(os.environ.get("SIDECAR_EXHAUSTED_DIR") or Path.home() / ".claude" / "sidecar-exhausted")


def marker_path(transport, member=None):
    base = exhausted_dir()
    return base / "members" / transport / f"{member}.json" if member else base / f"{transport}.json"


def superseded(marker, capacity):
    """True when a live `available` reading observed after the marker was written shows every window under 100% used:
    the limit lifted early (an owner's banked reset), so the marker's 30-minute default no longer holds.
    An auth marker never lifts this way: quota room says nothing about a failed login."""
    from datetime import datetime
    if (not isinstance(marker, dict) or not isinstance(capacity, dict) or marker.get("reason") == "auth"
            or capacity.get("status") != "available" or capacity.get("liveFailure") is not None):
        return False
    try:
        written = float(marker["writtenAt"])
        observed = datetime.fromisoformat(str(capacity["observedAt"]).replace("Z", "+00:00")).timestamp()
    except (KeyError, TypeError, ValueError):
        return False
    windows = (capacity.get("quota") or {}).get("windows") or []
    used = [w.get("usedPercent") for w in windows if isinstance(w, dict)]
    return (observed > written and bool(used)
            and all(isinstance(u, (int, float)) and not isinstance(u, bool) and u < 100 for u in used))


def read(transport, member=None):
    """The marker's dict, or None when it is missing, unreadable or not an object."""
    try:
        with open(marker_path(transport, member), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def lift_if_room(transport, data=None, now=None, runner=None):
    """Delete `transport`'s live usage-limit marker when a reading taken after it says the plan has room.

    The marker records a rejection at its `writtenAt`; an owner's manual quota reset or top-up leaves
    it standing until its expiry. A reading observed after that moment is the newer fact, so the marker
    yields to it: only a live (not cooldown-fallback) `available` reading counts, a failed or rate-limited
    read keeps the refusal, and a rate-limited endpoint is not probed again before its cooldown ends
    (`provider_capacity.reading` owns that). An auth marker, an expired one and a pool member's are not
    this question's. Returns True when the marker was deleted.
    """
    import provider_capacity
    now = time.time() if now is None else now
    marker = read(transport)
    if marker is None or marker.get("reason") == "auth":
        return False
    written, expires = marker.get("writtenAt"), marker.get("expiresAt")
    if (isinstance(written, bool) or not isinstance(written, (int, float))
            or isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= now):
        return False
    try:
        got = provider_capacity.reading(transport, data=data, now=now, runner=runner, newer_than=written)
    except provider_capacity.CapacityError:
        return False
    observed = provider_capacity._epoch(got.get("observedAt"))
    if (got.get("status") != "available" or got.get("liveFailure") is not None
            or observed is None or observed <= written):
        return False
    again = read(transport)
    if again is None or again.get("writtenAt") != written:
        return False
    try:
        marker_path(transport).unlink()
    except OSError:
        return False
    return True


def standing(transport, member=None, capacity=None, now=None):
    """(marker, expiry epoch) while `transport`'s marker holds, else None. Reads only: an expired marker, and one a
    `capacity` reading taken after it shows lifted, hold nothing."""
    now = time.time() if now is None else now
    path = marker_path(transport, member)
    if not path.is_file():
        return None
    marker = read(transport, member) or {}
    try:
        expires = float(marker["expiresAt"])
    except (KeyError, TypeError, ValueError):
        try:
            marker, expires = {}, path.stat().st_mtime + DEFAULT_SECONDS
        except OSError:
            return None  # another launch lifted it
    if expires <= now or (not member and superseded(marker, capacity)):
        return None
    return marker, expires


def refusal(transport, member=None, now=None, data=None):
    """The lines that refuse a launch on `transport` while its marker holds, or None. No launch flag overrides one:
    -A spends past a band and -U lifts a registry suspension, and a spent allowance answers neither. A transport's own
    marker yields first to a reading taken after it."""
    now = time.time() if now is None else now
    path = marker_path(transport, member)
    if not path.is_file():
        return None
    if not member and lift_if_room(transport, data=data, now=now):
        return None
    found = standing(transport, member, now=now)
    if found is None:
        return None
    marker, expires = found
    when = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(expires))
    scope = "the %s member %s" % (transport, member) if member else "the %s provider" % transport
    reroute = "  Route this work to another provider: python3 .claude/tools/model_registry.py available"
    if marker.get("reason") == "auth":
        return ["[sidecar] REFUSING: %s failed to authenticate (label %s). Its marker expires %s."
                % (scope, marker.get("label") or "?", when), reroute,
                "  The owner re-logs in to this plan, then deletes %s" % path]
    basis = ("the member cooldown" if member else "the provider's reset time" if marker.get("resetsAt")
             else "the 30-minute default; the stream named no reset time")
    return ["[sidecar] REFUSING: %s hit its usage limit. Its exhausted marker expires %s (%s)." % (scope, when, basis),
            reroute, "  -A and -U do not override an exhausted provider. Owner override: delete %s" % path]


def mark(transport, member=None, reset=None, label=None, session=None, reason=None, now=None):
    """Write the marker, unless a live one stands: the first stop's reset time is the one that holds."""
    now = time.time() if now is None else now
    prior = read(transport, member) or {}
    try:
        if float(prior["expiresAt"]) > now:
            return
    except (KeyError, TypeError, ValueError):
        pass
    reset = int(reset) if str(reset or "").isdigit() and int(reset) > now else None
    data = {"schemaVersion": 1, "transport": transport, "writtenAt": now,
            "expiresAt": reset or int(now + DEFAULT_SECONDS), "resetsAt": reset, "label": label or None,
            "sessionId": session or None}
    if reason:
        data["reason"] = reason
    if member:
        data.update(member=member, failures=int(prior.get("failures") or 0) + 1)
    path = marker_path(transport, member)
    path.parent.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
    from _hook_state import replace_path
    temp = path.with_name(".exhausted-%d-%s" % (os.getpid(), path.name))
    temp.write_text(json.dumps(data), encoding="utf-8")
    replace_path(str(temp), str(path))
