"""Proof for hooks/sidecar_recompact_reprompt.py's save-before-compact hold.

A sidecar child's first auto-compaction is held while its model's real window has room; the next tool result
tells the child to save its findings; a Write or Edit after that releases the hold. Real hook payload shapes on
stdin, a planted transcript for the context size, state under a temp root. Writes nothing outside it.

    python3 .claude/tests/test_sidecar_save_before_compact.py
"""
import json
import os
import subprocess
import sys
import tempfile

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "sidecar_recompact_reprompt.py")
FAILURES = []
ROOT = tempfile.mkdtemp(prefix="save_before_compact_")
BRIEF = os.path.join(ROOT, "brief.md")
with open(BRIEF, "w", encoding="utf-8", newline="\n") as fh:
    fh.write("# Task\nWrite the report to report.md.\n")
SID = "6f1d2c9e-0000-4000-8000-000000000001"
POINT = 250_000      # CLAUDE_CODE_AUTO_COMPACT_WINDOW the launcher sets
HARD = 1_000_000     # the model's real window, passed as --hard-window


def transcript(tokens, name):
    path = os.path.join(ROOT, name + ".jsonl")
    row = {"type": "assistant", "isSidechain": False, "message": {"usage": {
        "input_tokens": 2, "cache_read_input_tokens": tokens, "cache_creation_input_tokens": 0}}}
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row) + "\n")
    return path


def run(payload, state, hard=HARD, window=POINT):
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SIDECAR_PROMPT_FILE", "CLAUDE_CODE_AUTO_COMPACT_WINDOW")}
    if window:
        env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(window)
    env["SIDECAR_SAVE_STATE_DIR"] = state
    args = [sys.executable, HOOK, "--prompt-file", BRIEF] + (["--hard-window", str(hard)] if hard else [])
    r = subprocess.run(args, input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=30, env=env)
    return r.returncode, r.stdout, r.stderr


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s :: %s" % (label, str(detail)[:400]))


def held(out):
    try:
        return json.loads(out).get("decision") == "block"
    except ValueError:
        return False


def nudged(out):
    try:
        return "save" in json.loads(out)["hookSpecificOutput"]["additionalContext"].lower()
    except (ValueError, KeyError, TypeError):
        return False


def pre(path, trigger="auto"):
    return {"hook_event_name": "PreCompact", "session_id": SID, "transcript_path": path, "trigger": trigger,
            "custom_instructions": None}


def post(path, tool="Read"):
    return {"hook_event_name": "PostToolUse", "session_id": SID, "transcript_path": path, "tool_name": tool,
            "tool_input": {}, "tool_response": {}}


AT_POINT = transcript(POINT, "at_point")

# The whole cycle: hold, nudge, hold until a write, release, re-arm after compaction.
state = tempfile.mkdtemp(dir=ROOT)
rc, out, err = run(post(AT_POINT), state)
check("before any hold, a tool result carries no nudge", rc == 0 and out == "", out + err)
rc, out, err = run(pre(AT_POINT), state)
check("the first auto-compaction with window room is held", rc == 0 and held(out), out + err)
rc, out, err = run(post(AT_POINT), state)
check("the next tool result tells the child to save", rc == 0 and nudged(out), out + err)
rc, out, err = run(pre(AT_POINT), state)
check("compaction stays held while no write followed the nudge", rc == 0 and held(out), out + err)
rc, out, err = run(post(AT_POINT, tool="Write"), state)
check("the save itself gets no second nudge", rc == 0 and out == "", out + err)
rc, out, err = run(pre(AT_POINT), state)
check("after the write, compaction runs with the summary rail", rc == 0 and not held(out) and "Recent results" in out, out + err)
rc, out, err = run({"hook_event_name": "SessionStart", "session_id": SID, "source": "compact"}, state)
rc, out, err = run(pre(AT_POINT), state)
check("a new context after compaction is held again", rc == 0 and held(out), out + err)

# Release valves.
state = tempfile.mkdtemp(dir=ROOT)
run(pre(AT_POINT), state)
for _ in range(2):
    run(post(AT_POINT), state)
rc, out, err = run(pre(AT_POINT), state)
check("two unanswered nudges release the hold", rc == 0 and not held(out) and "Recent results" in out, out + err)

state = tempfile.mkdtemp(dir=ROOT)
near = transcript(HARD - 30_000, "near_hard")
rc, out, err = run(pre(near), state)
check("a context near the model's real window is never held", rc == 0 and not held(out), out + err)

state = tempfile.mkdtemp(dir=ROOT)
rc, out, err = run(pre(AT_POINT), state, hard=None)
check("a launcher that passes no real window gets today's rail, no hold", rc == 0 and not held(out) and "Recent results" in out, out + err)
rc, out, err = run(post(AT_POINT), state, hard=None)
check("and no nudge", rc == 0 and out == "", out + err)

state = tempfile.mkdtemp(dir=ROOT)
rc, out, err = run(pre(AT_POINT), state, window=None)
check("a child with no auto-compact window is never held", rc == 0 and not held(out), out + err)

state = tempfile.mkdtemp(dir=ROOT)
rc, out, err = run(pre(AT_POINT, trigger="manual"), state)
check("a manual /compact is never held", rc == 0 and not held(out), out + err)

print("\n%d failure(s)" % len(FAILURES) if FAILURES else "\nall ok")
for f in FAILURES:
    print("  " + f)
sys.exit(1 if FAILURES else 0)
