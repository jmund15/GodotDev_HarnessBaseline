#!/usr/bin/env python3
"""UserPromptSubmit advisory (a `prompt_dispatch.py` CHAIN member): the session's task-record goal at each prompt.

A long run reports where its whole goal stands when the work is done, at a natural break and when the owner asks
(`CLAUDE.interactive.md` §Reporting to the owner), and each turn starts at a prompt: an owner message or a wake (a task
notification). The compaction hook re-injects the record only after a compaction, so by a later turn the goal sits far
back and its phase line has drifted.
This member prints `task_record.goal_block` for the session's active record (its title, and the goal in the owner's
words or by the messages that hold them) as additionalContext: facts only, never a standing. The block prints whole when
it changed, or first after a compaction; otherwise one line names the title, its row ids and the command that shows the
record, because the context already holds the block. A session with no active record, a payload with no session
id or an unreadable payload prints nothing; a record that cannot be read prints that it is not shown and the command
that reads it. Under the goal it prints one line per job row that names a log (`task_record.py job --log`) and
is not in a finished state: the label, the path and `run_wait.terminal_fact` of the file (its last terminal line, or the
age of its last write, or missing). It reads each file's tail and starts no process. Advisory: it never blocks the prompt.
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
sys.path.insert(0, HERE)
from _hook_state import fire_once_since_compaction  # noqa: E402


def job_lines(rec):
    import run_wait
    import task_record
    base = os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(HERE))
    lines = []
    for job in rec.get("active_jobs") or []:
        log = job.get("log")
        if not log or job.get("state") in task_record.FINISHED_JOB_STATES:
            continue
        path = log if os.path.isabs(log) else os.path.join(base, log)
        lines.append("- job %s %s: %s" % (job.get("label"), log, run_wait.terminal_fact(path)))
    return lines


def goal_text(payload):
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    if not isinstance(sid, str) or not sid.strip():
        return ""
    try:
        if TOOLS not in sys.path:
            sys.path.insert(0, TOOLS)
        import task_record
        rec = task_record.active(sid)
        if not rec:
            return ""
        goal = task_record.goal_block(rec["task_id"])
        if not goal:
            return ""
        full = task_record.load(rec["task_id"]) or {}
        if not fire_once_since_compaction(sid, "task_goal:" + hashlib.sha1(goal.encode("utf-8")).hexdigest()[:16]):
            ids = ", ".join("%s%d" % (letter, i + 1) for letter, kind in (("R", "requirements"), ("E", "exclusions"))
                            for i in range(len(full.get(kind) or [])))
            goal = "[task-goal] %s: %s (unchanged: %s; %s)" % (
                rec["task_id"], full.get("title") or "", ids, task_record.SHOW % rec["task_id"])
        return "\n".join([goal] + job_lines(full))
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
