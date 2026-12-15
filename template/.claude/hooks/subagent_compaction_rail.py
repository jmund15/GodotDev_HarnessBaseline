"""Compaction rail for native Workflow subagents, and the parent's compaction-state clear.

PreCompact: print the shared rail (`_compaction_rail.rail_text`, route `subagent`) for a subagent.
`_hook_state.is_subagent_payload` also handles older PreCompact payloads without `agent_id`. That
judgment is recorded on the session (`mark_subagent_precompact`), and a parent's PreCompact drops it
(`mark_parent_precompact`), so the SessionStart(compact) hooks know the compaction is the subagent's.

SessionStart(compact): a non-empty `agent_id` gets the resume line without touching parent state.
The client sends it on Workflow subagent starts, but not on parent starts (session b9a508a5,
`logs/compaction_hooks.jsonl`, 2026-11-24). An older Workflow agent sends none; a fresh PreCompact
mark (`subagent_precompact`) is the fact that tells its start from a parent start's.

On the parent path, clear the skill and ladder markers and stamp the clear. PreCompact is too early:
the old context can keep working for up to 99 minutes. On the measured parent compactions the client
writes the boundary after SessionStart runs, so a skill re-attached in that batch counts.

The same start re-injects the `companion:` units of every skill that was in context before the clear (`_reach`),
then, while a task record is active, the `event: compact-with-record` units, in one value that `HOOK_TEXT_CAP` bounds,
whole, and writes their fresh delivery records, so a window's first call, whatever it is, finds them delivered
(`instruction_quality` section 3). The skill check runs before the clear, which wipes the markers it reads; the client
writes its boundary and re-attachment after this hook, so a skill it later evicts from its re-attach budget keeps a
harmless early copy. Nothing else the parent path prints today competes for this value.

Sidecar children (`CLAUDE_CODE_SIDECAR_PROMPT_FILE` set) still clear their own parent state but
print nothing: `sidecar_recompact_reprompt.py` owns their rail. Errors are silent (advisory).

The A2b measurement did not change the pick for a plan-check seat
(`.claude/plans/workflow-compaction-rail.md` item 1).
"""
import json
import os
import sys

from _compaction_rail import SUBAGENT_RESUME, rail_text, selected_rail
from _hook_state import (clear_compaction_keys, is_subagent_payload, mark_parent_precompact,
                         mark_subagent_precompact, skill_in_context, subagent_precompact)


def main() -> int:
    sidecar = bool(os.environ.get("CLAUDE_CODE_SIDECAR_PROMPT_FILE", "").strip())
    payload = json.load(sys.stdin)
    session_id = payload.get("session_id")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if payload.get("hook_event_name") == "PreCompact":
        if not sidecar:
            if is_subagent_payload(payload):
                mark_subagent_precompact(session_id)
                print(rail_text(selected_rail(os.environ), "subagent"))
            else:
                mark_parent_precompact(session_id)
    elif payload.get("source") == "compact":
        if str(payload.get("agent_id") or "").strip() or subagent_precompact(session_id):
            if not sidecar:
                print(SUBAGENT_RESUME)
        else:
            root, skills, fault = _skills_in_context(payload, session_id)
            clear_compaction_keys(session_id)
            if not sidecar:
                text, lost = _companions(root, skills, session_id, fault)
                from _hook_parts import join_contexts
                text, notes = join_contexts([("reach", text)] if text else [], faults=[lost] if lost else [],
                                            payload=payload)
                if text:
                    print(text)
                sys.stderr.write("".join(notes))
    return 0


def _skills_in_context(payload, session_id):
    """`(root, skills, fault)`: the skills with declared companions that this window held before the clear, and the
    fault that stopped the check (None when it ran)."""
    try:
        import _reach
        root = _reach.session_root(payload)
        return root, [name for name in _reach.companion_skills(root)
                      if skill_in_context(session_id, name, "", payload.get("transcript_path"), root)], None
    except Exception as exc:
        return None, [], exc


def _companions(root, skills, session_id, fault):
    """`(text, fault_line)`: the companion units of `skills`, then the `event:` units while a task record is active,
    emitted whole in one value with fresh records, and the fault line (`_reach.fault_text`, else "") when the check or
    the emission faulted, data for the join that fits it (`main`)."""
    try:
        import _reach
        if fault is None:
            units = _reach.units_for(root, "companion", skills, session_id, "") if skills else []
            if _reach.task_record_active(session_id, root):
                units += _reach.units_for(root, "event", "compact-with-record", session_id, "")
            if units:
                text, _kept, lost = _reach.emit(session_id, "", units, root, 0)
                return text, lost
    except Exception as exc:
        fault = exc
    if fault is None:
        return "", ""
    try:
        import _reach
        return "", _reach.fault_text(fault, "the reference units were not re-injected after the compaction")
    except Exception:
        return "", ""


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
