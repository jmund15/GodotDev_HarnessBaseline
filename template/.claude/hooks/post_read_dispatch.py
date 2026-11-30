#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: PostToolUse dispatcher for the read/search tool family.

One settings entry runs these sub-hooks in order:
  1. model_ladder_gate.mark_loaded — compaction-scoped marker after a full exact-path ladder Read
  2. runaway_scan_reaper.check — throttled orphaned-search reaper, one line per reaped pid; run
     only for tools outside the standalone reaper entry's matcher (LSP and mcp__* are inside it)
  2b. reach_carry.process — the reference units an earlier event had no room for, delivered ahead of this Read's own
  3. skill_load_marker.process — a full SKILL.md Read records that skill as loaded and injects its companion units,
     within what `HOOK_TEXT_CAP` leaves after the contexts above it (`_hook_parts.merged_size`)
  4. read_reach — a whole Read of a declared reference writes its delivery record; the units a Read's repo-relative
     path (`path:` glob) and artifact kind (`read:`) declare are injected whole, within what `HOOK_TEXT_CAP` leaves
  5. harness_read_notice — one line at the first Read of a harness-edit-governed file in a window where
     `instruction_quality` is absent. It runs after 3, so the Read that loads the skill never gets it, and after 4,
     so a Read that delivered the path's class reference is not told to read it.

Output contract:
- Reaper, skill and harness-read notes share one `hookSpecificOutput.additionalContext` payload and exit 0. The
  payload is bounded at `HOOK_TEXT_CAP` by `_hook_parts.join_contexts` (see `render`).
- A member that lost a reference delivery (`reach_carry`, `skill_load_marker`, member 4) returns the fault line as data;
  the join tells it behind the contexts where it fits, once per window, and the Read goes ahead.
- One sub-hook fault stays fail-open and does not disable later checks.

Wired in: settings.json hooks.PostToolUse with matcher
"Read|Grep|Glob|Write|WebFetch|WebSearch|LSP|mcp__plugin_semantic-search_semantic-search__search|mcp__ai-worker__write_doc".
The sub-hooks keep their own `main()` for standalone proofs.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import model_ladder_gate
from _claude_scope import harness_tail
from _hook_parts import join_contexts, merged_size
from _hook_state import _agent_suffix, fire_once_since_compaction, skill_in_context

# The matcher of the standalone runaway_scan_reaper entry in settings.base.json. A tool it covers
# is reaped there, so this dispatcher reaping it again would run the scan twice per call.
_STANDALONE_REAPER = re.compile(r"^(?:Agent|Workflow|TaskStop|TaskOutput|Skill|ToolSearch|LSP|NotebookEdit|mcp__.*)$")


def runs_reaper(tool_name):
    return not _STANDALONE_REAPER.match(tool_name or "")


def harness_read_notice(input_data, delivered=()):
    """One line at the first Read of a harness-edit-governed file in a window where `instruction_quality` is
    absent: the edit gate's requirement and the reference file the path's class matches, before the first edit.
    Silent on later Reads, once the skill is loaded, and for a path the edit gate does not govern. A subagent's
    payload `agent_id` gives it its own first notice. `delivered` holds the repo-relative paths of the `path:` units
    this Read injected; when the class reference is among them the line does not ask for it again."""
    if input_data.get("tool_name") != "Read":
        return ""
    path = str(((input_data.get("tool_input") or {}).get("file_path")) or "")
    if harness_tail(path) is None:
        return ""
    import harness_edit_skill_reminder  # imported only for a `.claude/` Read; every Read pays this hook
    if not harness_edit_skill_reminder.is_harness_file(path):
        return ""
    session_id = input_data.get("session_id") or ""
    agent_id = input_data.get("agent_id")
    import _checkout_root
    found = _checkout_root.call_root(input_data)
    root = harness_edit_skill_reminder.governing_root(path) or (str(found) if found is not None else None)
    if skill_in_context(session_id, "instruction_quality", agent_id, transcript_path=input_data.get("transcript_path"),
                        root=root):
        return ""
    if not fire_once_since_compaction(session_id, "harness_read_notice" + _agent_suffix(agent_id)):
        return ""
    decl = harness_edit_skill_reminder.class_reference(path)
    return harness_edit_skill_reminder.advance_notice(path, reference_delivered=bool(decl) and decl.path in delivered,
                                                      session_id=session_id, agent_id=agent_id or "")


def read_reach(input_data, size):
    """`(text, delivered, fault)`: the `path:` and `read:` units a Read calls for, whole and recorded, within what
    `HOOK_TEXT_CAP` leaves behind `size` characters, the repo-relative paths of the `path:` units among them, and the
    fault line (`_reach.fault_text`, else "") for a delivery lost: data for the dispatcher's join; `("", (), "")` for any
    other tool. A whole Read of a declared reference is recorded first, so it is never injected on top of itself. A fault
    never stops the Read."""
    if input_data.get("tool_name") != "Read":
        return "", (), ""
    session_id = input_data.get("session_id") or ""
    agent_id = input_data.get("agent_id") or ""
    try:
        import _reach
        path = _reach.read_path(input_data)
        _reach.record_read(session_id, agent_id, path, _reach.whole_read(input_data))
        root = _reach._call_root("read", input_data)
        rel = _reach.rel_path(root, path)
        kinds = _reach.read_artifact_kinds(path)
        decls = _reach.declared(root) if rel or kinds else []  # one walk serves every key; a Read naming none needs none
        path_units = _reach.units_for(root, "path", rel, session_id, agent_id, decls)
        units = list(path_units)
        for kind in kinds:  # a reference declaring two of the Read's keys is one unit
            units += [unit for unit in _reach.units_for(root, "read", kind, session_id, agent_id, decls)
                      if unit.path not in {have.path for have in units}]
        text, kept, fault = _reach.emit(session_id, agent_id, units, root, size)
        return text, tuple(unit.path for unit in kept if unit in path_units), fault
    except Exception as exc:  # noqa: BLE001 - advisory: the Read itself is allowed
        import _reach
        return "", (), _reach.fault_text(exc, "the reference units of this Read were not delivered")


def render(named, faults=(), payload=None):
    """`(stdout, stderr)` for the members' `(name, context)` pairs and the `faults` lines they returned as data: one
    `additionalContext` bounded at `HOOK_TEXT_CAP` by `_hook_parts.join_contexts`, so a member after an emitting member
    drops whole and never cuts the unit that member recorded as delivered, and a fault rides only where it fits
    (`payload` names its window). Nothing prints for no context."""
    text, notes = join_contexts(named, faults=faults, payload=payload)
    if not text:
        return "", "".join(notes)
    out = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
    return json.dumps(out), "".join(notes)


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    contexts, lost = [], []  # the members' `(name, context)` pairs and the fault lines they returned as data

    # 1. A successful full Read arms one model-ladder dispatch selection.
    try:
        model_ladder_gate.mark_loaded(input_data)
    except Exception:
        pass

    # 2. Runaway-scan reaper (throttled), for the tools the standalone reaper entry does not cover.
    if runs_reaper(input_data.get("tool_name")):
        try:
            import runaway_scan_reaper
            lines = runaway_scan_reaper.check(input_data)
            if lines:
                contexts.append(("runaway_scan_reaper", "\n".join(lines)))
        except Exception:
            pass

    # 2b. The units an earlier event had no room for come before this Read's own (`reach_carry`: one value per event).
    try:
        import reach_carry
        carried = reach_carry.process(input_data, merged_size([text for _, text in contexts])) or {}
        if carried.get("context"):
            contexts.append(("reach_carry", carried["context"]))
        if carried.get("fault"):
            lost.append(carried["fault"])
    except Exception:
        pass

    # 3. A full SKILL.md Read loads that skill, as a Skill call does (skill-gated hooks read it).
    try:
        path = str(((input_data.get("tool_input") or {}).get("file_path")) or "")
        if input_data.get("tool_name") == "Read" and path.replace("\\", "/").endswith("/SKILL.md"):
            import skill_load_marker  # imported only for a SKILL.md Read: every Read pays this hook
            note, fault = skill_load_marker.process(input_data, merged_size([text for _, text in contexts]))
        else:
            note, fault = "", ""
        if note:
            contexts.append(("skill_load_marker", note))
        if fault:
            lost.append(fault)
    except Exception:
        pass

    # 4. The Read's own delivery record and the units its path and artifact kind declare, within what the cap leaves.
    delivered = ()
    try:
        note, delivered, fault = read_reach(input_data, merged_size([text for _, text in contexts]))
        if note:
            contexts.append(("reach", note))
        if fault:
            lost.append(fault)
    except Exception:
        pass

    # 5. The harness-edit gate's advance notice, after the SKILL.md marker: the Read that loads the skill
    # never gets told to load it, and one whose class reference member 4 delivered is not told to read it.
    try:
        note = harness_read_notice(input_data, delivered)
        if note:
            contexts.append(("harness_read_notice", note))
    except Exception:
        pass

    stdout, stderr = render(contexts, lost, input_data)
    if stdout:
        sys.stdout.write(stdout)
    if stderr:
        sys.stderr.write(stderr)

    sys.exit(0)


if __name__ == "__main__":
    main()
