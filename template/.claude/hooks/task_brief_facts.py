#!/usr/bin/env python3
"""Sub-hook of post_edit_dispatch.py: what a dispatch artifact tells its author at the write, before dispatch.

Class: advisory. It never denies. A Write or Edit of a dispatch artifact, or a Bash command that writes one (the files
`_reach_artifact.shell_writes` names, read as they stand after the call), gets up to three context parts
(`_reach_artifact.fields` reads each artifact's parse: a jobs or args file, a brief holding a ```task block, a review
spec, a Workflow script). A launch (a Bash launcher or a Workflow call) gets only the first part, for the files it names
(`_reach_artifact.launch_artifacts`): late, after the launch, for an artifact no write in the window delivered (one a
generator script, an earlier window or another session wrote, or a tracked Workflow script), so the window's next
dispatch decision holds it. The observer's PreToolUse row for the launch still records the miss.
A Workflow launch the client accepted (this is its PostToolUse) also writes the run's `workflow.results.json` marker
(`_reach.mark_workflow_results`) from the `(path, text)` pairs the call already read and the args the engine ran with,
so a Read of a deliverable the marker names fires `read: workflow-result`. The marker is derived data with its own
fault handling: a failure is one stderr line and never a reach fault.
- the units its fields declare (`artifact:` keys, `_reach.units_for`), whole, once per window, within what
  `HOOK_TEXT_CAP` leaves after the contexts the dispatcher already holds (`merged_size`); the units that do not fit are
  carried to the agent's next events (`_reach.emit`, `reach_carry`), as are the units of every artifact this member
  reaches past its deadline (`_reach.defer`: recorded pending in one write, claimed by none);
- a malformed `task` block (`dispatch_result.task_block` names the defect), with `[task-brief-facts]` and a fix-it ask,
  once per brief and defect since the session started or last compacted;
- the dispatch-prep notice (`model_ladder_gate.advance_notice`, the earlier surface of the doctrine deny): the loads a
  launch is denied for while they are not in context, once per window.
A well-formed block adds no malformed line; the dispatch-prep notice does not depend on the block. A write that carries
no field adds nothing: a scratch source file that quotes a ```task fence is no brief.

Not here: a table of rows claiming the block's tier, with their price, plan room and window fit. That is delegation-plugin
machinery (model routing, `provider_bands.tier_table`); the same facts reach the pick through `model_registry.py for-role`
(which the notice names) and the launcher's `dispatch_size.fit_lines`.

Contract: `process(payload, merged_size=0, deadline=None) -> {"context": text, "fault": line, "stderr": text} | None`,
each key present only when it has a value. `merged_size` is `_hook_parts.merged_size` of the contexts the dispatcher's
value holds before this one; `deadline` is a `time.monotonic()` value past which no artifact's units are claimed: they
are recorded pending instead, so the agent's next event, whatever it is, delivers them. Past it at the first artifact, the
member also skips the malformed-block line and the dispatch-prep notice (each a locked once-per-window write): the one
pending write is all it spends, and the next write of the brief tells them. A fault (the read or launch
scan, an artifact's parse or units, a carry that could not be written) is returned as data in `fault`, the line
`_reach.fault_text` builds; the dispatcher's join tells it where it fits, once per window.
"""

import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hook_parts import CONTEXT_SEP, merged_size as size_of  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
TAG = "[task-brief-facts]"
MALFORMED_ONCE = "task_brief_facts:malformed:"
LINE_SEP = "\n"


def _malformed(session_id, path, text):
    """The fix-it line for a malformed `task` block, empty when the block is sound or the session was already told."""
    import _hook_state
    import dispatch_result
    try:
        dispatch_result.task_block(text)
    except ValueError as exc:
        key = MALFORMED_ONCE + hashlib.sha1(("%s\n%s" % (path, exc)).encode("utf-8", "replace")).hexdigest()[:16]
        if _hook_state.fire_once_since_compaction(session_id, key):
            return "%s %s; fix it before dispatch." % (TAG, exc)
    return ""


def _pinned_tiers(artifacts):
    """The sorted canonical tiers the written jobs files among `artifacts` pin (each job's written `tier`, else its
    `kind` row's, `_dispatch_checks.job_tier`), or None when none is a jobs file or a job's tier cannot be read. The
    jobs are read as the fan-out reads them (`_reach_artifact._jobs`: `jobs`, `chains` or a bare list)."""
    import json
    import _dispatch_checks
    import _reach_artifact
    tiers = set()
    for _path, text, _found, wrote in artifacts:
        if not wrote:
            continue
        try:
            jobs = _reach_artifact._jobs(json.loads(text))
        except ValueError:
            continue
        for job in jobs:
            try:
                tier = _dispatch_checks.job_tier(job.get("kind"), job.get("tier"))[0]
            except ValueError:
                return None
            if not tier:
                return None
            tiers.add(tier)
    return sorted(tiers) or None


def _due_units(payload, path, found):
    """`(root, units)`: the units the artifact at `path` declares for its `found` fields that this window does not hold.
    A write that carries `rows` while the lean condition holds also calls for the `lean` unit
    (`_reach_artifact.due_fields`)."""
    import _reach
    import _reach_artifact
    session_id, agent_id = payload.get("session_id") or "default", str(payload.get("agent_id") or "")
    root = _reach_artifact.checkout_of(path) or _reach.session_root(payload)
    due = _reach_artifact.due_fields(found, _reach_artifact.session_is_lean(session_id))
    return root, _reach.units_for(root, "artifact", sorted(due), session_id, agent_id)


def _units(payload, path, found, merged_size):
    """`(text, fault)`: the text of the units `found` declares that fit what `HOOK_TEXT_CAP` leaves behind
    `merged_size`, and the fault line (else "") for a carry that could not be written."""
    import _reach
    root, units = _due_units(payload, path, found)
    text, _kept, fault = _reach.emit(payload.get("session_id") or "default", str(payload.get("agent_id") or ""),
                                     units, root, merged_size)
    return text, fault


def _defer(payload, pending):
    """The fault line (else "") for the units of the `(path, found)` artifacts this member reached past its deadline,
    recorded as pending in one write and claimed by none (`_reach.defer`)."""
    import _reach
    units, roots = [], {}
    for path, found in pending:
        root, due = _due_units(payload, path, found)
        for unit in due:
            if unit.path not in roots:
                units.append(unit)
                roots[unit.path] = str(root)
    return _reach.defer(payload.get("session_id") or "default", str(payload.get("agent_id") or ""), units, roots)


def _fault(exc):
    import _reach
    return _reach.fault_text(exc, "the artifact's reference units were not delivered")


def _mark_results(payload, pairs):
    """The stderr line (else "") for a Workflow launch whose results marker could not be written. The marker names the
    deliverables of the run this call started (`_reach_artifact.launch_results`, from the `pairs` this event already
    read), so a Read of one fires `read: workflow-result`. It is derived data: its fault is its own line, never a reach
    fault."""
    if payload.get("tool_name") != "Workflow":
        return ""
    try:
        import _reach
        import _reach_artifact
        for directory, labels in _reach_artifact.launch_results(payload, pairs):
            _reach.mark_workflow_results(directory, labels)
    except Exception as exc:  # noqa: BLE001 - the marker only speeds a trigger
        return "marker-unwritten: %s: %s\n" % (type(exc).__name__, exc)
    return ""


def _written(payload):
    """The paths the call wrote that can hold an artifact: a Write's or Edit's file, or each file a Bash command writes
    (`_reach_artifact.shell_writes`)."""
    import _reach
    import _reach_artifact
    tool_input = payload.get("tool_input") or {}
    if payload.get("tool_name") == "Bash":
        cwd = payload.get("cwd") or _reach.session_root(payload)
        return [path for path, _heredocs in _reach_artifact.shell_writes(tool_input.get("command"), cwd)]
    if payload.get("tool_name") == "Workflow":
        return []
    path = tool_input.get("file_path")
    return [path] if isinstance(path, str) and _reach_artifact.is_candidate(path) else []


def _norm(path):
    return os.path.normcase(os.path.normpath(str(path)))


def _read(path):
    import _reach
    return _reach.read_text(path, errors="replace")


def process(payload, merged_size=0, deadline=None):
    payload = payload if isinstance(payload, dict) else {}
    if payload.get("tool_name") not in ("Write", "Edit", "Bash", "Workflow"):
        return None
    for where in (TOOLS, HERE):
        if where not in sys.path:
            sys.path.insert(0, where)
    import _reach_artifact
    session_id = payload.get("session_id") or "default"
    artifacts, fault, pairs = [], "", None  # artifacts: (path, text, found, written)
    try:
        written = [(path, _read(path), True) for path in _written(payload)]
        named = {_norm(path) for path, _text, _w in written}
        pairs = _reach_artifact.launch_artifacts(payload)
        launched = [(path, text, False) for path, text in pairs if _norm(path) not in named]
    except Exception as exc:  # noqa: BLE001 - advisory: the call went ahead
        written, launched, fault = [], [], _fault(exc)
    stderr = _mark_results(payload, pairs)
    for path, text, wrote in written + launched:
        if text is None:
            continue
        try:
            found = _reach_artifact.fields(path, text)
        except Exception as exc:  # noqa: BLE001 - advisory: the call went ahead
            fault = fault or _fault(exc)
            continue
        if found:
            artifacts.append((path, text, found, wrote))
    parts, pending = [], []
    if artifacts:
        late = deadline is not None and time.monotonic() >= deadline  # checked once, before any advisory side write
        if not late:
            import model_ladder_gate
            malformed = [_malformed(session_id, path, text) for path, text, found, wrote in artifacts
                         if wrote and "brief" in found]
            notice = (model_ladder_gate.advance_notice(payload, _pinned_tiers(artifacts))
                      if any(wrote for *_rest, wrote in artifacts) else "")
            lines = [line for line in malformed + [notice] if line]
            parts = [LINE_SEP.join(lines)] if lines else []
        for path, _text, found, _wrote in artifacts:
            if late:
                pending.append((path, found))  # no unit is claimed past the deadline: the next event delivers it
                continue
            try:
                unit, lost = _units(payload, path, found, merged_size + size_of(parts))
            except Exception as exc:  # noqa: BLE001 - advisory: the write goes ahead
                fault = fault or _fault(exc)
                continue
            fault = fault or lost
            if unit:
                parts.append(unit)
            late = deadline is not None and time.monotonic() >= deadline
        if pending:
            try:
                fault = fault or _defer(payload, pending)
            except Exception as exc:  # noqa: BLE001 - advisory: the write goes ahead
                fault = fault or _fault(exc)
    out = {key: value for key, value in (("context", CONTEXT_SEP.join(parts)), ("fault", fault), ("stderr", stderr))
           if value}
    return out or None
