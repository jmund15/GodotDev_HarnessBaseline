#!/usr/bin/env python3
"""UserPromptSubmit advisory (a `prompt_dispatch.py` CHAIN member): the session's task-record goal at every prompt.

A long run reports where its whole goal stands at each turn end (`CLAUDE.interactive.md` §Reporting to the owner), and
each turn starts at a prompt: an owner message or a wake (a task notification). The compaction hook re-injects the
record only after a compaction, so by a later turn's reply the goal sits far back and its phase line has drifted.
This member prints `task_record.goal_block` for the session's active record (title, every requirement and exclusion,
whole) as additionalContext: facts only, never a standing. A session with no active record, a payload with no session
id or an unreadable payload prints nothing; a record that cannot be read prints that it is not shown and the command
that reads it. Advisory: it never blocks the prompt.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")


def goal_text(payload):
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    if not isinstance(sid, str) or not sid.strip():
        return ""
    try:
        if TOOLS not in sys.path:
            sys.path.insert(0, TOOLS)
        import task_record
        rec = task_record.active(sid)
        return task_record.goal_block(rec["task_id"]) if rec else ""
    except Exception as exc:
        return ("[task-goal] the task record could not be read (%s: %s); its goal is not shown here: "
                "python3 .claude/tools/task_record.py active --session %s" % (type(exc).__name__, exc, sid))


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    text = goal_text(payload)
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
