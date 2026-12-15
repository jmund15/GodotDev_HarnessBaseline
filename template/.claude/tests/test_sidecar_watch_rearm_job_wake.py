"""Prove a Workflow run's completion notice carries the project's job wake lines through the rearm hook.

The `sidecar_watch_rearm` hook runs the `job_wake` command of `project_subsystems/adaptation.json` for the folder the
run wrote into, and prints nothing for another task, a command with no output or a project that declares none. The
host record is the captured one, `fixtures/wake_digest/workflow_host.json`, with a planted spillDir.

    python3 .claude/tests/test_sidecar_watch_rearm_job_wake.py
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
MEMBER = ROOT / "hooks" / "sidecar_watch_rearm.py"
SID = "rearmwake0-0000-0000-0000-000000000000"
GROUP = "running or queued (no live watcher):"
passed = 0


def check(ok, label, detail=""):
    global passed
    if not ok:
        raise AssertionError("%s: %s" % (label, detail))
    passed += 1
    print("PASS", label)


def process(pid):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + (
        "winpid=%d " % pid if os.name == "nt" else "") + "pid=%d" % pid


with tempfile.TemporaryDirectory(prefix="rearm_job_wake_") as temp:
    root = Path(temp)
    state = root / "state"
    state.mkdir()
    record = root / "running.record.json"
    (root / "running.record.json.pid").write_text(process(os.getpid()))
    state_file = state / (SID[:8] + ".json")
    entry = {"kind": "sidecar", "id": str(record), "record": str(record), "launched_at": time.time(),
             "jobs": [{"label": "running", "launcher": "test"}]}
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=str(state), HARNESS_PROMPT_DISPATCH_TIMING=str(root / "timing.jsonl"),
               CLAUDE_PROJECT_DIR=str(root), HARNESS_GIT_STATE_CACHE_DIR=str(root / "git-state-cache"))

    def run_hook(prompt):
        payload = {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": prompt}
        run = subprocess.run([sys.executable, str(MEMBER)], input=json.dumps(payload), text=True,
                             capture_output=True, env=env, timeout=40)
        check(run.returncode == 0 and "fault" not in run.stderr and "timeout" not in run.stderr,
              "hook stays healthy", run.stderr)
        if not run.stdout.strip():
            return ""
        return json.loads(run.stdout)["hookSpecificOutput"]["additionalContext"]

    launch = [json.loads(line) for line in (ROOT / "tests" / "fixtures" / "sidecar_watch_rearm"
                                             / "workflow_launch.jsonl").read_text(encoding="utf-8").splitlines()]
    result = next(block["content"] for row in launch for block in row["message"]["content"]
                  if isinstance(block, dict) and block.get("type") == "tool_result")
    result = result if isinstance(result, str) else result[0]["text"]
    run_id = re.search(r"Run ID: (\S+)", result).group(1)
    session_dir = root / "session"
    run_dir = session_dir / "subagents" / "workflows" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "journal.jsonl").write_text("")
    (session_dir / "workflows").mkdir()

    host = json.loads((ROOT / "tests" / "fixtures" / "wake_digest" / "workflow_host.json").read_text(encoding="utf-8"))
    host["args"] = {"spillDir": (root / "runfolder").as_posix()}
    (session_dir / "workflows" / (run_id + ".json")).write_text(json.dumps(host))
    workflow_entry = {"kind": "workflow", "id": run_id, "name": "dispatch", "run_dir": str(run_dir),
                      "launched_at": time.time(), "jobs": [], "task_id": host["taskId"]}
    state_file.write_text(json.dumps({"dispatch_table_pending": [workflow_entry]}))
    ready = "item-x: ready (job job-x)"
    stub = root / "wake_stub.py"
    stub.write_text("print(%r)" % ready)
    declared = root / ".claude" / "skills" / "project_subsystems" / "adaptation.json"
    declared.parent.mkdir(parents=True)
    declared.write_text(json.dumps({"job_wake": "python3 %s <run>" % stub.as_posix()}))
    notice = "<task-notification><task-id>%s</task-id><status>completed</status></task-notification>" % host["taskId"]
    output = run_hook(notice)
    check(ready in output.splitlines()[-1] and "Workflow dispatch returned" in output and "watch_records.py" not in output,
          "a Workflow run's completion notice lists the wake lines for its folder and asks for no arm", output)
    other = notice.replace(host["taskId"], "someothertask")
    check(run_hook(other) == "", "a notice for another task adds no wake line")
    stub.write_text("pass")
    check(run_hook(notice) == "", "a command with no output prints nothing")
    stub.write_text("print(%r)" % ready)
    declared.write_text(json.dumps({}))
    check(run_hook(notice) == "", "a project with no declaration prints nothing")
    declared.write_text(json.dumps({"job_wake": "python3 %s <run>" % stub.as_posix()}))
    state_file.write_text(json.dumps({"dispatch_table_pending": [workflow_entry, entry]}))
    output = run_hook(notice)
    check(ready in output and str(record) in output.split(GROUP, 1)[-1],
          "with a sidecar beside it, the wake line and the uncovered sidecar both print", output)

print("test_sidecar_watch_rearm_job_wake: %d passed, 0 failed" % passed)
