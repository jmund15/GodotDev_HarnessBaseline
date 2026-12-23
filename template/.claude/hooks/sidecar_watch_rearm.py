#!/usr/bin/env python3
"""UserPromptSubmit: what a session owes at the turn boundary a wake arrives on.

Every prompt clears the in-flight wake mark a session watcher leaves as it exits, because a prompt is the turn
boundary at which its wake has been delivered. A background call's notice carries only the path of its output, so the
notice of a watcher or a fan-out wait adds the wake text that output holds (`watch_records.wake_text`): without it a
session acts on the notice and never sees which jobs still run, or for how long. The completion notice of a Workflow run
of this session adds the project's job wake lines for the folder the run wrote into (`watch_records.job_wake_lines`;
nothing when the project declares no `job_wake` command), and, when the run returned claims with no verdict, the call that checks them: the
result reaches the session with its claims, so this line arrives with it. Nothing here asks for a watcher: a fan-out's launch is its own wait
(`sidecar_fanout.py --wait`), and the Stop hook (`dispatch_table.py`) blocks on a job nothing waits on. Every other
prompt is silent. An error logs to stderr and never blocks the prompt.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
sys.path.insert(0, HERE)
from _hook_state import state_path  # noqa: E402
import _background_tasks  # noqa: E402
import watch_records  # noqa: E402
import job_state  # noqa: E402


def unchecked_claims(run_dir):
    """The line naming the check for a returned run whose claims carry no verdict, else None. Runs no check."""
    from pathlib import Path
    import dispatch_result
    import post_check
    run = Path(str(run_dir))
    if not run_dir or dispatch_result._run_verdicts(run) is not None:
        return None
    args = post_check.build_parser().parse_args(["claims", "--workflow-dir", str(run), "--out", "unused"])
    try:
        rows = post_check.claims_rows(args)[0]
    except (post_check.Unusable, OSError, ValueError):
        return None
    if not rows:
        return None
    shown = run.as_posix()
    return ("[claims] %d claim(s) in this result carry no verdict. Before you use one, run: python3 "
            ".claude/tools/post_check.py claims --workflow-dir \"%s\" --out \"%s/verification_rerun.json\""
            % (len(rows), shown, shown))


def advice(payload):
    """The wake text of each watcher or wait whose notice the prompt carries. For each Workflow run of this session
    whose completion notice it carries: a heading naming the run with its job wake lines, and `unchecked_claims`. None
    when none has a line."""
    prompt, sid = payload.get("prompt") or "", payload.get("session_id")
    if not sid or not isinstance(prompt, str) or "<task-notification" not in prompt:
        return None
    notices = _background_tasks.ended_notices({"content": prompt})
    lines = [text for text in (watch_records.wake_text(n.get("output_file")) for n in notices) if text]
    done = {n["task_id"] for n in notices if n.get("status") == "completed"}
    for line in job_state.book(sid).lines:
        if line["open"] == "workflow" and line.get("task") in done:
            run = job_state.Workflow(line)
            found = watch_records.job_wake_lines(run.folder())
            if found:
                lines += ["[sidecar-watch-rearm] Workflow %s returned:" % run.name] + found
            unchecked = unchecked_claims(run.dir)
            if unchecked:
                lines.append(unchecked)
    return "\n".join(lines) or None


def main():
    try:
        payload = json.load(sys.stdin)
        sid = payload.get("session_id")
        if sid:
            watch_records.clear_inflight(state_path(sid))
        text = advice(payload)
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                    "additionalContext": text}}))
    except Exception as exc:
        print("[sidecar-watch-rearm] %s: %s" % (type(exc).__name__, exc), file=sys.stderr)


if __name__ == "__main__":
    main()
