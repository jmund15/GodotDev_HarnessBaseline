#!/usr/bin/env python3
"""Sub-hook of the hook dispatchers: delivers the reference units an earlier event had no room for. Class: advisory:
it never denies and never changes the call.

One event's value reaches the model whole only up to `HOOK_TEXT_CAP` characters, so a jobs-file write that is due more
units than one value holds delivers the units that fit and records the rest as pending for the agent (`_reach.emit`).
This member runs at the agent's next hook events, ahead of the event's own emitters, and delivers the pending units that
fit one value, whole, each once per window (`_reach.drain`). It has no entry of its own in settings.json:
`post_edit_dispatch`, `post_read_dispatch` and `pre_edit_dispatch` call `process`, and `pre_bash_dispatch` and
`pre_workflow_dispatch` run `main`, so a launch's own PreToolUse carries a unit before the launch runs. A PreToolUse
dispatcher runs it after its last deny member and before any member that rewrites the call, so no deny drops the units
it delivered.

Contract: `process(payload, merged_size=None, deadline=None) -> {"context": text, "fault": line} | None`, each key
present only when it has a value. `merged_size` is `_hook_parts.merged_size` of the contexts the dispatcher's value
already holds; a PreToolUse dispatcher passes it in the payload's `_hook_parts.HELD_FIELD` instead. `deadline` is the
dispatcher's `time.monotonic()` budget end: one drain is one claim, so past it the member claims nothing and its pending
units wait for the next event. A fault (a drain that raised, or a put-back or carry that could not be written) is
returned as data in `fault`, the line `_reach.fault_text` builds; `main` prints it as `FAULT_FIELD` of the hook output,
and the dispatcher's join (`_hook_parts.join_contexts`) tells it where it fits, once per window, and the call goes ahead
with the pending units still pending.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def process(payload, merged_size=None, deadline=None):
    payload = payload if isinstance(payload, dict) else {}
    if merged_size is None:
        from _hook_parts import HELD_FIELD, HOOK_TEXT_CAP
        try:
            merged_size = int(payload.get(HELD_FIELD) or 0)
        except (TypeError, ValueError):
            merged_size = HOOK_TEXT_CAP  # a held size that cannot be read leaves no room: nothing delivered, nothing lost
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


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if isinstance(payload, dict):
        from _hook_parts import FAULT_FIELD
        result = process(payload) or {}
        fields = {"hookEventName": "PreToolUse"}
        if result.get("context"):
            fields["additionalContext"] = result["context"]
        if result.get("fault"):
            fields[FAULT_FIELD] = result["fault"]
        if len(fields) > 1:
            sys.stdout.write(json.dumps({"hookSpecificOutput": fields}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
