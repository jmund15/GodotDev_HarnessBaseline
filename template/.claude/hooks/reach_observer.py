#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook: PreToolUse observer for reference reach. Class: process: it logs and never denies. It speaks only to deliver the
reference units an earlier event had no room for (`reach_carry`), which it does first, so the row it logs counts them.

At each committing call a key family covers, it appends one row to `<state_dir>/reach_log.jsonl` saying which declared
units were in context (`_reach.observe`): `launch` (a Workflow call, a sidecar or fan-out launcher), `harness-edit` (a
Write or Edit of a file `instruction_quality` governs) and `worktree-retire` (a `git worktree remove`). A call whose keys
declare no unit logs no row, and a row lists only keys some declared unit holds. The census reads the rows; the call is
never changed. Before logging, and at every call the dispatcher admits (a family or not), it
delivers the agent's pending units that fit one value behind the notes the dispatcher's earlier members hold (the
payload's `_hook_parts.HELD_FIELD`): a launch's own PreToolUse is one of the events that carries them, ahead of the launch.

It writes nothing else on the launch path. The Workflow launch's `workflow.results.json` marker is written at the
call's PostToolUse (`task_brief_facts`), once the client has accepted the launch.

It runs after the last deny member of each dispatcher and before any member that rewrites the call, so a call a guard
denied is never logged as committing and no deny drops the units it delivered: `pre_edit_dispatch` (CHAIN, `process`),
`pre_bash_dispatch` and `pre_workflow_dispatch` (HOOKS, `main`; pre_bash runs the fidelity probe's deny ahead of it). The
Workflow dispatcher collects every deny before it decides, so it skips this member once any member denied. Each
dispatcher joins its contexts through `_hook_parts.join_contexts`, so a member after this one cannot push the delivered
units past the cap. A fault in the log is returned as data, not told here: `process` returns `{"fault": line}` beside
its context, `main` prints it as `FAULT_FIELD` of the hook output, and the dispatcher's join tells the window once, where
it fits, and allows the call.

Wired in: the three dispatchers above; it has no entry of its own in settings.json.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))


def _worktree_remove(command, cwd):
    import _git_commit
    return any(call.sub == "worktree" and list(call.rest[:1]) == ["remove"]
               for call in _git_commit.git_invocations(command, cwd))


def family_of(payload):
    """The key family of the committing call in `payload`, or None for a call no family covers. Read from the parsed
    call: a Workflow call, the shell's own launcher and git invocations (a quoted or echoed mention is no call), and a
    harness file's path."""
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input") or {}
    if tool in ("Write", "Edit"):
        import harness_edit_skill_reminder
        return "harness-edit" if harness_edit_skill_reminder.is_harness_file(
            str(tool_input.get("file_path") or "")) else None
    if tool == "Workflow":
        return "launch"
    if tool == "Bash":
        command, cwd = str(tool_input.get("command") or ""), payload.get("cwd") or "."
        if _worktree_remove(command, cwd):
            return "worktree-retire"
        import sidecar_argv
        return "launch" if sidecar_argv.launcher_invocations(command, cwd) else None
    return None


def process(payload):
    """Dispatcher entry: deliver the agent's pending units (`reach_carry`), then log the call's row. `{"context": text}`
    holds the carried units that fit what the dispatcher's earlier members left of the cap; `{"fault": line}` is a lost
    delivery (the carry's, else the log's) as data for the dispatcher's join. None when there is neither."""
    import reach_carry
    from _hook_parts import HELD_FIELD, HOOK_TEXT_CAP
    try:
        held = int(payload.get(HELD_FIELD) or 0)
    except (TypeError, ValueError):
        held = HOOK_TEXT_CAP  # a held size that cannot be read leaves no room: nothing is delivered, nothing is lost
    out = dict(reach_carry.process(payload, held) or {})
    try:
        family = family_of(payload)
        if family is not None:
            import _reach
            _reach.observe(family, payload)
    except Exception as exc:  # noqa: BLE001 - advisory: the call goes ahead
        import _reach
        out.setdefault("fault", _reach.fault_text(exc, "the reach observer could not log this call"))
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
