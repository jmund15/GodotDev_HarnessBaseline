#!/usr/bin/env python3
"""Sub-hook of the hook dispatchers: delivers the reference units an earlier event had no room for. Class: advisory.

One event's value reaches the model whole only up to `HOOK_TEXT_CAP` characters, so a jobs-file write that is due more
units than one value holds delivers the units that fit and records the rest as pending for the agent (`_reach.emit`).
This member runs at the agent's next hook events, ahead of the event's own emitters, and delivers the pending units that
fit one value, whole, each once per window (`_reach.drain`). A unit it delivers is marked late: the reach observer logs
it as in context, not missed. It adds no registered command: `post_edit_dispatch` and `post_read_dispatch` run it as a
member, and `reach_observer` runs it for the three PreToolUse dispatchers, so a launch's own PreToolUse is one of the
events that carries a unit before the launch runs.

Contract: `process(payload, merged_size=0, deadline=None) -> {"context": text, "fault": line} | None`, each key present
only when it has a value. `merged_size` is `_hook_parts.merged_size` of the contexts the dispatcher's value already holds.
`deadline` is the dispatcher's `time.monotonic()` budget end: one drain is one claim, so past it the member claims
nothing and its pending units wait for the next event. A fault (a drain that raised, or a put-back or carry that could
not be written) is returned as data in `fault`, the line `_reach.fault_text` builds; the dispatcher's join
(`_hook_parts.join_contexts`) tells it where it fits, once per window, and the call goes ahead with the pending units
still pending.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def process(payload, merged_size=0, deadline=None):
    payload = payload if isinstance(payload, dict) else {}
    if deadline is not None and time.monotonic() >= deadline:
        return None
    session_id, agent_id = str(payload.get("session_id") or ""), str(payload.get("agent_id") or "")
    try:
        import _reach
        text, _kept, fault = _reach.drain(session_id, agent_id, merged_size)
    except Exception as exc:  # noqa: BLE001 - advisory: the call goes ahead
        import _reach
        return {"fault": _reach.fault_text(exc, "the carried reference units were not delivered")}
    out = {key: value for key, value in (("context", text), ("fault", fault)) if value}
    return out or None
