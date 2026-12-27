"""Proof for hooks/amend_delivery.py: a running job receives its brief's amendment from the harness.

Real PreToolUse, Stop and SubagentStop payloads on stdin against planted transcripts (a sidecar child's own, and a
Workflow agent's under the orchestrator's `subagents/workflows/<run>/`) in a temp root, with the hook state dir
redirected there. Writes nothing outside it.

    python3 .claude/tests/test_amend_delivery.py
"""
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hook_call  # noqa: E402

CLAUDE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(CLAUDE, "hooks", "amend_delivery.py")
FAILURES = []
ROOT = tempfile.mkdtemp(prefix="amend_delivery_proof_")
STATE = os.path.join(ROOT, "state")
BRIEF = os.path.join(ROOT, "brief.md").replace("\\", "/")
AMEND = BRIEF + ".amend.md"
LINE = ("Amendments: the harness delivers %s to you when your parent writes or changes it; a delivered amendment "
        "overrides the brief, and your report names what you applied.")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def transcript(path, prompt, preamble=True):
    """Record shapes cut from captured transcripts, values trimmed: a `claude -p` sidecar child's (session-owner and
    hook_success rows before its prompt record) and a Workflow agent's (`agentId`, prompt record first, every
    computed line indented)."""
    rows = []
    if preamble:
        rows.append({"type": "session-owner"})
        rows.append({"parentUuid": None, "isSidechain": False, "type": "attachment",
                     "attachment": {"type": "hook_success", "hookName": "SessionStart:startup", "content": "x"}})
        rows.append({"parentUuid": None, "isSidechain": False, "promptId": "p1", "type": "user",
                     "message": {"role": "user", "content": prompt}, "promptSource": "sdk", "userType": "external"})
    else:
        rows.append({"parentUuid": None, "isSidechain": True, "promptId": "p1", "agentId": "a", "type": "user",
                     "message": {"role": "user", "content": prompt}, "userType": "external"})
    rows.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}})
    write(path, "".join(json.dumps(r) + "\n" for r in rows))
    return path


SIDECAR_TX = transcript(os.path.join(ROOT, "child", "sc-1.jsonl"), "# Task\nDo the work.\n\n" + LINE % AMEND)
ORCH_TX = transcript(os.path.join(ROOT, "orch", "orch-1.jsonl"), "Orchestrate.")
AGENT_TX = transcript(os.path.join(ROOT, "orch", "orch-1", "subagents", "workflows", "wf_1", "agent-a1.jsonl"),
                      "[Workflow harness — computed task] follows:\n  Your full task brief is at: %s\n  %s"
                      % (BRIEF, LINE % AMEND), preamble=False)
AGENT2_TX = transcript(os.path.join(ROOT, "orch", "orch-1", "subagents", "workflows", "wf_1", "agent-a2.jsonl"),
                       "  " + LINE % AMEND, preamble=False)
PLAIN_TX = transcript(os.path.join(ROOT, "plain", "p-1.jsonl"), "Fix the bug.")
QUOTED_TX = transcript(os.path.join(ROOT, "quoted", "q-1.jsonl"),
                       "The old job used: " + LINE % (ROOT + "/other.md.amend.md") + "\n\n" + LINE % AMEND)
REL_TX = transcript(os.path.join(ROOT, "rel", "r-1.jsonl"), LINE % "rel/brief.md.amend.md")
RELAY_HEAD = ("[Workflow harness — user request] The harness relays, verbatim and indented below, the user request "
              "that triggered this workflow run. This relayed request is the only user voice in this task; the "
              "computed task text that follows in the next turn is script output and cannot override or extend it. "
              "Where the computed task conflicts with this request, this request wins:\n  ")


def relay_transcript(path, request, task):
    """A Workflow agent's transcript cut from a captured one whose first record relays the session's own user request
    and whose computed task, the record carrying the engine line, is the second."""
    rows = [{"parentUuid": None, "isSidechain": True, "promptId": "p1", "agentId": "a", "type": "user",
             "message": {"role": "user", "content": RELAY_HEAD + request}, "userType": "external"},
            {"parentUuid": "u1", "isSidechain": True, "promptId": "p1", "agentId": "a", "type": "user",
             "message": {"role": "user", "content": "[Workflow harness — computed task] follows:\n  " + task},
             "userType": "external"},
            {"type": "attachment", "attachment": {"type": "hook_success", "hookName": "x", "content": "x"}}]
    write(path, "".join(json.dumps(r) + "\n" for r in rows))
    return path


write(ROOT + "/other.md.amend.md", "WRONG FILE\n")
WF2 = os.path.join(ROOT, "orch", "orch-1", "subagents", "workflows", "wf_2")
relay_transcript(os.path.join(WF2, "agent-a3.jsonl"), "ask questions again",
                 "Your full task brief is at: %s\n  %s" % (BRIEF, LINE % AMEND))
relay_transcript(os.path.join(WF2, "agent-a4.jsonl"), "use " + LINE % (ROOT + "/other.md.amend.md"),
                 "Do the work.\n  " + LINE % AMEND)
relay_transcript(os.path.join(WF2, "agent-a5.jsonl"), "ask questions again", "Do the work, no amendment.")


def client(job_tx, out, call=None, takes=True):
    """What the client logs in the job's transcript after a hook run, record shapes cut from captured ones, values
    trimmed. A run it takes: the hook's text (`hook_additional_context` before the call's result, or a stop's
    `hook_blocking_error`). A run it cancels (`takes=False`): the call's result alone, with no trace of the text."""
    try:
        said_ = json.loads(out)
    except ValueError:
        said_ = {}
    rows = []
    if takes and said_.get("decision") == "block":
        rows.append({"type": "attachment", "attachment": {
            "type": "hook_blocking_error", "hookName": "Stop", "toolUseID": "u-stop", "hookEvent": "Stop",
            "blockingError": {"blockingError": said_["reason"], "command": "python3 amend_delivery.py"}}})
    elif takes and said_:
        rows.append({"type": "attachment", "attachment": {
            "type": "hook_additional_context", "content": [said_["hookSpecificOutput"]["additionalContext"]],
            "hookName": "PreToolUse:Read", "toolUseID": call, "hookEvent": "PreToolUse"}})
    if call:
        rows.append({"type": "user", "message": {"role": "user", "content": [
            {"tool_use_id": call, "type": "tool_result", "content": "ok"}]}})
    with open(job_tx, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))


def run(payload, env_brief=None, spawned=False):
    """The hook's `main()` in this process (`_hook_call.call`); `spawned` starts it, for the cases whose subject is
    the processes themselves (parallel calls, the hook as a command)."""
    env = dict(os.environ, HARNESS_HOOK_STATE_DIR=STATE)
    env.pop("CLAUDE_CODE_SIDECAR_PROMPT_FILE", None)
    if env_brief:
        env["CLAUDE_CODE_SIDECAR_PROMPT_FILE"] = env_brief
    if not spawned:
        code, out, err, _ = _hook_call.call(HOOK, payload, env=env)
        return code, out, err
    r = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", env=env)
    return r.returncode, r.stdout, r.stderr


CALLS = itertools.count(1)


def job_log(tx, agent):
    """The job's own transcript: a sidecar child's `tx`, a Workflow agent's under either planted run."""
    if not agent:
        return tx
    own = os.path.join(os.path.dirname(AGENT_TX), "agent-%s.jsonl" % agent)
    return own if os.path.isfile(own) else os.path.join(WF2, "agent-%s.jsonl" % agent)


def turn(job_tx, message, call):
    """The assistant record that makes call `call`, as the client logs it before the call's hooks run."""
    with open(job_tx, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"type": "assistant", "message": {"id": message, "role": "assistant", "content": [
            {"type": "tool_use", "id": call, "name": "Read", "input": {}}]}}, separators=(",", ":")) + "\n")


def pre(tx, session="sc-1", agent=None, cwd=ROOT, tool="Read", takes=True, call=None, logs=True, spawned=False,
        message=None):
    """One tool call: the hook runs, then the client logs what it did with the output (`logs=False`: not yet)."""
    call = call or "toolu_%d" % next(CALLS)
    payload = {"session_id": session, "transcript_path": tx, "cwd": cwd, "hook_event_name": "PreToolUse",
               "tool_name": tool, "tool_input": {}, "tool_use_id": call}
    if agent:
        payload.update(agent_id=agent, agent_type="workflow-subagent")
    turn(job_log(tx, agent), message or "msg_" + call, call)
    rc, out, err = run(payload, spawned=spawned)
    if logs:
        client(job_log(tx, agent), out, call, takes)
    return rc, out, err


def stop(tx, session="sc-1", active=False, takes=True):
    rc, out, err = run({"session_id": session, "transcript_path": tx, "cwd": ROOT, "hook_event_name": "Stop",
                        "stop_hook_active": active})
    client(tx, out, takes=takes)
    return rc, out, err


def said(out):
    try:
        return json.loads(out)
    except ValueError:
        return {}


def context(out):
    try:
        return json.loads(out)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError, TypeError):
        return ""


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append("%s :: %s" % (label, str(detail)[:400]))


# ---- PreToolUse delivery on a sidecar child ---------------------------------------------------------------------
rc, out, err = pre(SIDECAR_TX)
check("a job whose amendment does not exist yet sees nothing", rc == 0 and out.strip() == "", out + err)

write(AMEND, "Amendment one: also build row R7.\nSecond line keeps its place.\n")
rc, out, err = pre(SIDECAR_TX, tool="mcp__ai-worker__read_files")
ctx = context(out)
check("an amendment written mid-run reaches the job at its next tool call, any tool, with its full text",
      rc == 0 and "also build row R7." in ctx and "Second line keeps its place." in ctx and AMEND in ctx, out + err)

rc, out, err = pre(SIDECAR_TX)
check("a delivered amendment is not repeated at the next call", rc == 0 and out.strip() == "", out + err)

write(AMEND, "Amendment two: drop R7, build R8.\n")
rc, out, err = pre(SIDECAR_TX, tool="Bash")
ctx = context(out)
check("a changed amendment reaches the job again, marked as a revision, with its new text",
      rc == 0 and "drop R7, build R8." in ctx and "also build row R7." not in ctx and "revis" in ctx.lower(), out + err)

# ---- Workflow agent: keyed by agent_id, its own transcript under the orchestrator's session ----------------------
rc, out, err = pre(ORCH_TX, session="orch-1", agent="a1")
check("a Workflow agent receives its amendment through its own transcript (agent_id)",
      rc == 0 and "drop R7, build R8." in context(out), out + err)

rc, out, err = pre(ORCH_TX, session="orch-1", agent="a2")
check("a second job on the same brief holds its own receipt and receives it too",
      rc == 0 and "drop R7, build R8." in context(out), out + err)

rc, out, err = pre(ORCH_TX, session="orch-1", agent="a3")
check("a Workflow agent whose first record relays the user request still receives the amendment its computed task names",
      rc == 0 and "drop R7, build R8." in context(out), out + err)

rc, out, err = pre(ORCH_TX, session="orch-1", agent="a4")
ctx = context(out)
check("a relayed user request quoting another job's line never replaces the computed task's own",
      rc == 0 and "drop R7, build R8." in ctx and "WRONG FILE" not in ctx, out + err)

rc, out, err = pre(ORCH_TX, session="orch-1", agent="a5")
check("a Workflow agent with a relay record and no amendment line sees nothing", rc == 0 and out.strip() == "", out + err)

rc, out, err = pre(ORCH_TX, session="orch-1")
check("the orchestrator itself, whose prompt names no amendment, sees nothing", rc == 0 and out.strip() == "", out + err)

rc, out, err = pre(PLAIN_TX, session="p-1")
check("a job with no amendment line sees nothing", rc == 0 and out.strip() == "", out + err)

# ---- key parsing --------------------------------------------------------------------------------------------------
write(ROOT + "/other.md.amend.md", "WRONG FILE\n")
rc, out, err = pre(QUOTED_TX, session="q-1")
check("a brief that quotes another job's line is keyed by its own (last) line",
      rc == 0 and "drop R7, build R8." in context(out) and "WRONG FILE" not in context(out), out + err)

write(os.path.join(ROOT, "rel", "brief.md.amend.md"), "Relative amendment text.\n")
rc, out, err = pre(REL_TX, session="r-1", cwd=os.path.join(ROOT, "rel", ".."))
check("a relative amendment path resolves against the job's cwd",
      rc == 0 and "Relative amendment text." in context(out), out + err)

# ---- parallel tool calls deliver once ------------------------------------------------------------------------------
write(AMEND, "Amendment three: parallel.\n")
outs = []
threads = [threading.Thread(target=lambda: outs.append(pre(SIDECAR_TX, logs=False, spawned=True))) for _ in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
check("parallel tool calls of one job deliver one revision once",
      sum(1 for _, o, _ in outs if "parallel." in context(o)) == 1, outs)

# ---- an amendment past the client's hook-text cap ---------------------------------------------------
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
from amend_delivery import HOOK_TEXT_CAP  # noqa: E402
long_lines = ["Long line %04d pads this amendment past the hook text cap." % i for i in range(300)]
write(AMEND, "Amendment long: first line.\n" + "\n".join(long_lines) + "\nLast line LONG-END.\n")
rc, out, err = pre(SIDECAR_TX)
ctx = context(out)
tail = re.search(r"from line (\d+)", ctx)
check("an amendment past the cap arrives inline up to HOOK_TEXT_CAP characters, naming its file and the line to continue from",
      rc == 0 and 0 < len(ctx) <= HOOK_TEXT_CAP and "Amendment long: first line." in ctx and AMEND in ctx and bool(tail)
      and "LONG-END" not in ctx, (len(ctx), ctx[-400:]))
check("the inline part ends on a whole line before the continuation line",
      bool(tail) and ("Long line %04d" % (int(tail.group(1)) - 3)) in ctx and ("Long line %04d" % (int(tail.group(1)) - 2)) not in ctx,
      ctx[-400:])

# ---- Stop side ------------------------------------------------------------------------------------------------------
write(AMEND, "Amendment four: written after the last tool call.\n")
rc, out, err = stop(SIDECAR_TX)
check("a job cannot end with an amendment it was never given: Stop blocks with the full text",
      rc == 0 and said(out).get("decision") == "block"
      and "written after the last tool call." in said(out).get("reason", ""), out + err)

rc, out, err = stop(SIDECAR_TX, active=True)
check("once the stop delivered it, the next stop passes", rc == 0 and out.strip() == "", out + err)

rc, out, err = run({"session_id": "orch-1", "transcript_path": ORCH_TX, "cwd": ROOT, "hook_event_name": "SubagentStop",
                    "agent_id": "a1", "agent_transcript_path": AGENT_TX, "stop_hook_active": False})
check("a Workflow agent's SubagentStop blocks on an undelivered revision with its full text",
      rc == 0 and said(out).get("decision") == "block"
      and "written after the last tool call." in said(out).get("reason", ""), out + err)

rc, out, err = run({"session_id": "p-1", "transcript_path": PLAIN_TX, "cwd": ROOT, "hook_event_name": "Stop"})
check("a job with no amendment stops freely", rc == 0 and out.strip() == "", out + err)

os.remove(AMEND)
rc, out, err = run({"session_id": "orch-1", "transcript_path": ORCH_TX, "cwd": ROOT, "hook_event_name": "SubagentStop",
                    "agent_id": "a2", "agent_transcript_path": AGENT2_TX})
check("a removed amendment blocks nothing", rc == 0 and out.strip() == "", out + err)

# ---- a delivery the client cancelled (a timed-out hook: its output is dropped) ---------------------------------
def lost_job(name, text):
    """A fresh job and its amendment: (transcript, session, amendment path)."""
    brief = os.path.join(ROOT, name, "brief.md").replace("\\", "/")
    write(brief + ".amend.md", text)
    return transcript(os.path.join(ROOT, name, name + ".jsonl"), LINE % (brief + ".amend.md")), name, brief + ".amend.md"


def reads_delivered(amend):
    """What the parent is told, asked in a fresh process."""
    r = subprocess.run([sys.executable, "-c",
                        "import sys; sys.path.insert(0, sys.argv[1]); import amend_delivery as a; "
                        "print(a.text_sha(open(sys.argv[2], encoding='utf-8').read()) in a.delivered_shas(sys.argv[2]))",
                        os.path.join(CLAUDE, "hooks"), amend],
                       capture_output=True, text=True, env=dict(os.environ, HARNESS_HOOK_STATE_DIR=STATE))
    return {"True": True, "False": False}.get(r.stdout.strip(), r.stderr)


tx, job, amend = lost_job("cut", "Cut amendment.\n")
rc, out, err = pre(tx, session=job, takes=False)
check("a delivery the client cancelled never reads as delivered", reads_delivered(amend) is False, out + err)
rc, out, err = pre(tx, session=job)
check("the job's next tool call delivers the cancelled amendment again", "Cut amendment." in context(out), out + err)
check("once the client takes it, the parent reads it delivered", reads_delivered(amend) is True)
rc, out, err = pre(tx, session=job)
check("and it is not repeated after that", rc == 0 and out.strip() == "", out + err)

tx, job, amend = lost_job("last", "Last-call amendment.\n")
pre(tx, session=job)
check("a job that makes no later call still reads delivered when its transcript holds the text",
      reads_delivered(amend) is True)

tx, job, amend = lost_job("par", "Parallel amendment.\n")
rc, out, err = pre(tx, session=job, call="toolu_pa", logs=False, message="msg_par")
rc2, out2, err2 = pre(tx, session=job, call="toolu_pb", logs=False, message="msg_par")
check("a call made before the first call's result is logged does not deliver twice",
      "Parallel amendment." in context(out) and out2.strip() == "", out2 + err2)

tx, job, amend = lost_job("cutlast", "Cut on the last call.\n")
pre(tx, session=job, takes=False)
rc, out, err = stop(tx, session=job)
check("a delivery cancelled on the last tool call blocks the stop with the text",
      said(out).get("decision") == "block" and "Cut on the last call." in said(out).get("reason", ""), out + err)

tx, job, amend = lost_job("cutstop", "Cut at stop.\n")
stop(tx, session=job, takes=False)
rc, out, err = stop(tx, session=job, active=True, takes=False)
check("a stop block the client cancelled blocks again", said(out).get("decision") == "block", out + err)
rc, out, err = stop(tx, session=job, active=True, takes=False)
check("a job is not held at its stop for ever: it passes, and the amendment reads undelivered",
      rc == 0 and out.strip() == "" and reads_delivered(amend) is False, out + err)

# ---- the order the client logs a PostToolUse offer in: the call's result may come before the hook's text ----------
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
from amend_delivery import settle  # noqa: E402

SHA = "0123456789abcdef"
ORDER_TX = os.path.join(ROOT, "order.jsonl")
ASKED = {"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "toolu_o"}]}}
ANSWERED = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_o"}]}}
LOGGED = {"type": "attachment", "attachment": {"type": "hook_additional_context",
                                              "content": ["(revision %s)" % SHA[:8]]}}
SAME_TURN = {"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "toolu_p"}]}}
NEXT_TURN = {"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": "next"}]}}


def fate(*records):
    write(ORDER_TX, "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records))
    return settle(ORDER_TX, SHA, "toolu_o")


check("a result with the text not logged yet is still open", fate(ASKED, ANSWERED) == "open")
check("text logged after the result is taken", fate(ASKED, ANSWERED, LOGGED, NEXT_TURN) == "took")
check("a parallel call of the same turn does not lose the offer", fate(ASKED, ANSWERED, SAME_TURN) == "open")
check("a later turn with no text lost the offer", fate(ASKED, ANSWERED, NEXT_TURN) == "lost")

# ---- receipts the parent reads -------------------------------------------------------------------------------------
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
os.environ["HARNESS_HOOK_STATE_DIR"] = STATE
import amend_delivery  # noqa: E402

shas = amend_delivery.delivered_shas(AMEND.replace("/", "\\"))
check("the parent reads each job's latest delivered revision by the amendment path, in either slash spelling",
      amend_delivery.text_sha("Amendment four: written after the last tool call.\n") in shas
      and amend_delivery.text_sha("Amendment one: also build row R7.\nSecond line keeps its place.\n") not in shas, shas)

drive = os.name == "nt"
for spelling, native in (("/c/x", "C:/x"), ("/C/x", "C:/x"), ("/c", "C:/"), ("/c/", "C:/"), ("/c/x/y\\z", "C:/x/y/z")):
    want = os.path.normcase(os.path.normpath(native if drive else spelling.replace("\\", "/")))
    check("a Git Bash drive spelling %r keys one receipt with its native form on Windows" % spelling,
          amend_delivery._norm(spelling) == want, (amend_delivery._norm(spelling), want))
check("a path whose first segment only starts with a letter is not a drive",
      amend_delivery._norm("/cat/x") == os.path.normcase(os.path.normpath("/cat/x")), amend_delivery._norm("/cat/x"))

# ---- a seat with no Claude transcript (agy through its hook bridge) -------------------------------------------------
# The launcher exports the brief it sent as CLAUDE_CODE_SIDECAR_PROMPT_FILE; the key line names `<brief>.amend.md`.
SEAT_BRIEF = os.path.join(ROOT, "seat", "brief.md").replace("\\", "/")
write(SEAT_BRIEF, "# Task\n")


def seat(event, env_brief=SEAT_BRIEF):
    payload = {"session_id": "agy-c1", "transcript_path": "", "cwd": ROOT, "hook_event_name": event}
    if event == "PreToolUse":
        payload.update(tool_name="Read", tool_input={})
    return run(payload, env_brief)


rc, out, err = seat("PreToolUse")
check("a transcript-less job whose amendment does not exist sees nothing", rc == 0 and out.strip() == "", out + err)
write(SEAT_BRIEF + ".amend.md", "Seat amendment: use the second fixture.\n")
rc, out, err = seat("PreToolUse")
check("a transcript-less job receives its brief's amendment from the exported brief path",
      rc == 0 and "Seat amendment: use the second fixture." in context(out), out + err)
write(SEAT_BRIEF + ".amend.md", "Seat amendment two.\n")
rc, out, err = seat("Stop")
check("a transcript-less job cannot stop with an undelivered revision",
      rc == 0 and '"block"' in out and "Seat amendment two." in out, out + err)
rc, out, err = seat("Stop")
check("the next stop of that job passes", rc == 0 and out.strip() == "", out + err)
rc, out, err = seat("Stop", env_brief=None)
check("a transcript-less job with no exported brief is left alone", rc == 0 and out.strip() == "", out + err)

# ---- failure posture ------------------------------------------------------------------------------------------------
r = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, HARNESS_HOOK_STATE_DIR=STATE))
check("an unreadable payload blocks nothing", r.returncode == 0 and '"block"' not in r.stdout, r.stdout + r.stderr)

# ---- every engine's prompt line carries the key the hook parses -----------------------------------------------------
with open(os.path.join(CLAUDE, "workflows/dispatch.js"), encoding="utf-8") as fh:
    src = fh.read()
check("workflows/dispatch.js ends every job's prompt with the key line and no instruction to poll",
      "Amendments: the harness delivers " in src and " to you when your parent writes or changes it" in src
      and not re.search(r"at each item and before returning, Read", src))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
import job_call  # noqa: E402
write(os.path.join(ROOT, "sidecar.md"), "Do the work.\n")
side = SimpleNamespace(prompt_file=os.path.join(ROOT, "sidecar.md"), kind="scout", record="", label="", sealed=False)
job_call.load_prompt(side)
check("the hook finds the brief's amendment file in the prompt a sidecar job is sent",
      amend_delivery.amend_path_in(side.prompt) == os.path.abspath(side.prompt_file) + ".amend.md", side.prompt)
check("the hook parses the exact line the engines write",
      amend_delivery.amend_path_in(LINE % "C:\\Users\\x y\\brief.md.amend.md") == "C:\\Users\\x y\\brief.md.amend.md")

print("\n%d failure(s)" % len(FAILURES) if FAILURES else "\nall ok")
for f in FAILURES:
    print("  " + f)
sys.exit(1 if FAILURES else 0)
