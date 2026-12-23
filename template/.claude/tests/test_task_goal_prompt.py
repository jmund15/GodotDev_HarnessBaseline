"""Prove hooks/task_goal_prompt.py: a session with a task record gets the record's goal whole when it changed or first
after a compaction, and one short line otherwise; any other prompt gets nothing."""
import json
import os
import subprocess
import sys
import tempfile
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "task_goal_prompt.py")
TOOLS = os.path.join(HERE, "..", "tools")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import _hook_call  # noqa: E402

FAILURES = []


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s :: %s" % (label, str(detail)[:400]))


def load_task_record():
    spec = importlib.util.spec_from_file_location("task_record_for_goal_prompt", os.path.join(TOOLS, "task_record.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    with tempfile.TemporaryDirectory(prefix="goal_prompt_") as root:
        records = os.path.join(root, "tasks")
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE_")}
        env.update(HARNESS_TASK_RECORD_DIR=records, CLAUDE_PROJECT_DIR=root,
                   HARNESS_HOOK_STATE_DIR=os.path.join(root, "state"))
        drive = "drivesid-0000-0000-0000-000000000001"
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(env, CLAUDE_CODE_SESSION_ID=drive)
        try:
            tr = load_task_record()
            tr.open_record("export", drive, "Ship the export feature")
            tr.add_item("export", "requirement", "Export writes every format")
            tr.add_item("export", "requirement", "Every suite stays fast")
            tr.add_item("export", "exclusion", "No new guard")
            tr.set_fields("export", phase="PHASE-MARK")
            ended_log = os.path.join(root, "bench.log")
            with open(ended_log, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("stage1 go\nEND stage1-t2e halt\n")
            live_log = os.path.join(root, "live.log")
            with open(live_log, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("still going\n")
            tr.add_job("export", run_id="d1", label="bench-roster", source="workflow", state="running", log=ended_log)
            tr.add_job("export", run_id="d2", label="live-job", source="workflow", state="running", log=live_log)
            tr.add_job("export", run_id="d3", label="gone-job", source="workflow", state="running",
                       log=os.path.join(root, "nope.log"))
            tr.add_job("export", run_id="d4", label="nolog-job", source="workflow", state="running")
            tr.add_job("export", run_id="d5", label="finished-job", source="workflow", state="done", log=ended_log)
        finally:
            os.environ.clear()
            os.environ.update(saved)

        wake = {"session_id": drive, "prompt": "<task-notification><status>completed</status></task-notification>"}
        code, out, err, output = _hook_call.call(HOOK, wake, env=env)
        context = (output or {}).get("additionalContext", "")
        check("a wake in the driving session gets every requirement and exclusion",
              code == 0 and all(t in context for t in ("Export writes every format", "Every suite stays fast",
                                                         "No new guard")), (code, out, err))
        check("the goal carries no drifting state", "PHASE-MARK" not in context, context)

        lines = context.splitlines()
        row = lambda label: next((l for l in lines if label in l), "")  # noqa: E731
        check("a running job with a log shows the log's terminal line",
              "END stage1-t2e halt" in row("bench-roster") and ended_log in row("bench-roster"), context)
        check("a log with no terminal line shows its last write age",
              "no terminal line, last write" in row("live-job"), context)
        check("a missing log is named missing", "missing" in row("gone-job"), context)
        check("a job row with no log and a finished job print no line", not row("nolog-job") and not row("finished-job"),
              context)
        check("the job lines follow the requirement lines",
              lines.index(row("bench-roster")) > lines.index(row("No new guard")), context)

        typed = dict(wake, prompt="Goal progress?")

        def prompted():
            code, out, err, output = _hook_call.call(HOOK, typed, env=env)
            return (output or {}).get("additionalContext", "")

        short = prompted()
        check("an unchanged goal is one line naming the title and its row ids, with the job lines",
              "Export writes every format" not in short and "Ship the export feature" in short
              and "R1, R2, E1" in short and "END stage1-t2e halt" in short
              and len([l for l in short.splitlines() if not l.startswith("- job ")]) == 1, short)

        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(env, CLAUDE_CODE_SESSION_ID=drive)
        try:
            tr.add_item("export", "requirement", "Exports can be resumed")
            changed = prompted()
            check("a changed goal is printed whole again",
                  "Export writes every format" in changed and "Exports can be resumed" in changed, changed)
            import _hook_state
            _hook_state.clear_compaction_keys(drive)
        finally:
            os.environ.clear()
            os.environ.update(saved)
        compacted = prompted()
        check("the first prompt after a compaction gets the goal whole",
              "Export writes every format" in compacted, compacted)

        other = dict(wake, session_id="othersid-0000-0000-0000-000000000002")
        code, out, err, output = _hook_call.call(HOOK, other, env=env)
        check("a session with no record gets nothing", code == 0 and not output and out.strip() in ("", "{}"), out)

        code, out, err, output = _hook_call.call(HOOK, {"prompt": "hi"}, env=env)
        check("a payload with no session gets nothing", code == 0 and not output, out)

        code, out, err, output = _hook_call.call(HOOK, "not json", env=env)
        check("an unreadable payload exits 0 with nothing", code == 0 and not output, (code, out, err))

        spawned = subprocess.run([sys.executable, HOOK], input=json.dumps(wake), capture_output=True, text=True,
                                 encoding="utf-8",
                                 env=dict(env, HARNESS_HOOK_STATE_DIR=os.path.join(root, "state-spawned")))
        check("the hook runs from its file and exits 0 with the goal",
              spawned.returncode == 0 and "Every suite stays fast" in spawned.stdout, (spawned.returncode,
                                                                                       spawned.stderr[-300:]))

    spec = importlib.util.spec_from_file_location("pd_for_goal_prompt", os.path.join(HERE, "..", "hooks",
                                                                                     "prompt_dispatch.py"))
    pd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pd)
    check("prompt_dispatch runs it for every prompt",
          "task_goal_prompt" in [name for name, _ in pd.CHAIN] and pd.AUDIENCE.get("task_goal_prompt") == "any",
          pd.CHAIN)

    print("\n%d failure(s)" % len(FAILURES) if FAILURES else "\nall ok")
    for f in FAILURES:
        print("  " + f)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
