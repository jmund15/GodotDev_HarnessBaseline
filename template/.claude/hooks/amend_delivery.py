"""PreToolUse, Stop and SubagentStop: deliver a parent's amendment to the running job it amends.

A parent corrects a running author job by writing `<brief>.amend.md` (`orchestration` reference `integration.md`).
Each engine ends an author job's prompt with the line `amend_path_in` parses, naming that file; the line is the
job's key wherever a Claude transcript holds the prompt. A sidecar child is a `claude` process, so payload
`transcript_path` is its own transcript. A seat with no Claude transcript (agy through `hooks/agy_hook_bridge.py`)
is keyed by the brief its launcher exports as CLAUDE_CODE_SIDECAR_PROMPT_FILE, the same `<brief>.amend.md` the line
names. A Workflow or Agent-tool child (payload `agent_id`) shares its parent's session and transcript path; its
own transcript is `<session>/subagents/**/agent-<agent_id>.jsonl`. The key is read from the job's first prompt
record, last match, so a brief quoting another job's line keeps its own. A Workflow agent's transcript may open with
a relay of the session's user request (`RELAY_HEAD`); that record is skipped and the computed task after it is the
prompt record.

PreToolUse (every tool): when the amendment file holds text and this job has no receipt for that text's sha, the
full text arrives as `additionalContext` and the receipt records the offer under a file lock, so parallel calls
deliver once. A changed file is a new revision and arrives again. An amendment past the client's hook-text cap
(`HOOK_TEXT_CAP`) arrives in whole lines up to the cap, ending with the line to Read on from: the client would
otherwise show only a 2,000-character preview. Stop (sidecar child) and SubagentStop (Workflow or Agent-tool
child): an undelivered revision blocks the stop with the full text as its reason, so a job never ends with an
amendment it was never given.

An offer is not a delivery: the client cancels a hook past its registered timeout and drops its output, and the
hook cannot see that happen. A revision is delivered only when the job's transcript holds the client's own record of
its text (`settle`). An offer whose call has its result logged without that record was lost, and the next call or
stop delivers it again. A stop is blocked at most `STOP_OFFERS` times for one revision; past that the job ends and
the revision reads undelivered. A seat with no Claude transcript has no such record, so its offer counts.

Receipts: `<state dir>/amend_receipts/<sha of the amendment path>.json`, `{"amend": path, "jobs": {job: {"sha",
"at", "via": tool_use_id or "stop", "tx": transcript, "seen", "stops"}}}`, keyed by agent_id or session_id. One file
per amended brief: amendments are parent-paced, so the store grows with them. `tools/dispatch_result.py` reads
`delivered_shas` for its `AMEND UNREAD` check.

Fail posture: process class, never a floor. A failure delivers nothing and blocks nothing (exit 0); on PreToolUse
it reports the lost delivery once per session through `additionalContext`.
"""
import datetime
import hashlib
import json
import os
import re
import sys
from pathlib import Path

LINE_RE = re.compile(r"Amendments: the harness delivers (.+?\.amend\.md) to you when your parent writes or changes it")
HEAD_LINES = 50
# Opens the record a Workflow harness puts before the computed task when the session's user request triggered the run:
# the session's own words, never the job's brief, so it is not the job's prompt record.
RELAY_HEAD = "[Workflow harness — user request]"
# The client's cap on one hook command's text, in characters of the decoded context (additionalContext, or bare
# SessionStart stdout); past it the client shows a 2,000-character preview and a saved-file path instead. Measured
# at PreToolUse, PostToolUse and SessionStart: 10,000 characters arrive whole and 10,001 do not, and the cap counts
# neither UTF-8 bytes nor the stdout document (`work/overhaul/reference-reach-s0-probe.md`; `tools/hook_cap_probe.py`
# reruns it). Each registered command meets the cap on its own. The number is this constant's alone: every other
# file names `HOOK_TEXT_CAP`.
HOOK_TEXT_CAP = 10_000
# Opens a blocked stop's reason. `tools/dispatch_result.py` `answered_after_report` reads it: the reply after it is the
# job's full report, re-issued as the reason asks, not a trailing answer.
STOP_HEAD = "[amendment] Your parent amended your brief after your last tool call"
# Stop blocks per revision per job: a stop the client never logs must not hold a job for ever.
STOP_OFFERS = 2
# The records the client writes for hook text it took.
TAKEN = ("hook_additional_context", "hook_blocking_error")


sys.path.insert(0, str(Path(__file__).resolve().parent))
from _job_prompt import job_transcript  # noqa: E402
from _win_path import native_path  # noqa: E402


def _state():
    """`_hook_state`, imported on use: a job whose prompt names no amendment, the common case, never needs it."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _hook_state
    return _hook_state


def amend_path_in(text):
    """The amendment path the last engine line in `text` names, else None."""
    found = LINE_RE.findall(text or "")
    return found[-1].strip() if found else None


def text_sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm(path):
    return os.path.normcase(os.path.normpath(native_path(str(path).replace("\\", "/"))))


def receipt_path(amend):
    key = hashlib.sha256(_norm(amend).encode("utf-8")).hexdigest()[:16]
    return os.path.join(_state().state_dir(), "amend_receipts", key + ".json")


def _mark(sha):
    """The revision token every delivery's head carries."""
    return "(revision %s)" % sha[:8]


def settle(transcript, sha, via):
    """What became of an offer of revision `sha`, read from the job's transcript: "took" when the client logged its
    text; else "lost" when it was made at a stop or the result of its call `via` is logged (the client logs hook
    context before the result); else "open", the call still running."""
    mark, answered = _mark(sha), False
    try:
        with open(transcript, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if mark not in line and not (via and via in line):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                attached = record.get("attachment")
                if isinstance(attached, dict):
                    if attached.get("type") in TAKEN and mark in json.dumps(attached):
                        return "took"
                    continue
                content = (record.get("message") or {}).get("content")
                if isinstance(content, list):
                    answered = answered or any(isinstance(b, dict) and b.get("type") == "tool_result"
                                               and b.get("tool_use_id") == via for b in content)
    except OSError:
        pass
    return "lost" if via == "stop" or answered else "open"


def delivered_shas(amend):
    """Every revision sha the client is recorded to have given some job; an offer it cancelled is none."""
    state = _state().read_json_salvage(receipt_path(amend))
    return {row.get("sha") for row in (state.get("jobs") or {}).values()
            if isinstance(row, dict) and (row.get("seen") or (
                row.get("tx") and settle(row["tx"], str(row.get("sha")), row.get("via")) == "took"))}


def _prompt_text(record):
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def job_amend_path(payload):
    """The amendment file the job's own first prompt names, absolute, else None; a transcript-less seat's comes from
    its exported brief (module docstring)."""
    if not payload.get("transcript_path") and not payload.get("agent_id"):
        brief = os.environ.get("CLAUDE_CODE_SIDECAR_PROMPT_FILE")
        return brief + ".amend.md" if brief else None
    transcript = job_transcript(payload)
    if not transcript or not os.path.isfile(transcript):
        return None
    with open(transcript, encoding="utf-8", errors="replace") as fh:
        for _ in range(HEAD_LINES):
            line = fh.readline()
            if not line:
                return None
            if '"type":"user"' not in line.replace(" ", ""):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("type") != "user" or record.get("isMeta"):
                continue
            text = _prompt_text(record)
            if text.startswith(RELAY_HEAD):
                continue
            path = amend_path_in(text)
            if not path:
                return None
            if not os.path.isabs(path.replace("\\", "/")) and not re.match(r"^[a-zA-Z]:", path):
                path = os.path.join(payload.get("cwd") or os.getcwd(), path)
            return path
    return None


def claim(payload, amend):
    """(text, revised, sha, lost) when this job is owed the amendment's current text, after recording the offer; else
    None. `lost`: an earlier offer of this text never reached the job."""
    try:
        with open(amend, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    if not text.strip():
        return None
    sha = text_sha(text)
    job = str(payload.get("agent_id") or "").strip() or str(payload.get("session_id") or "")
    transcript = job_transcript(payload).replace("\\", "/")
    at_stop = payload.get("hook_event_name") in ("Stop", "SubagentStop")

    def update(state):
        state["amend"] = amend.replace("\\", "/")
        jobs = state.setdefault("jobs", {})
        prior = jobs.get(job) or {}
        again = prior.get("sha") == sha
        stops = prior.get("stops", 0) if again else 0
        if again:
            if prior.get("seen"):
                return None
            fate = settle(transcript, sha, prior.get("via")) if transcript else "took"
            if fate == "took":
                prior["seen"] = True
                return None
            if (fate == "open" and not at_stop) or (at_stop and stops >= STOP_OFFERS):
                return None
        jobs[job] = {"sha": sha, "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "via": "stop" if at_stop else payload.get("tool_use_id"), "tx": transcript,
                     "seen": not transcript, "stops": stops + at_stop}
        return bool(prior.get("sha")) and not again, again

    path = receipt_path(amend)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    written, offer = _state().update_json_locked(path, update, raising=True)
    if not written or offer is None:
        return None
    return text, offer[0], sha, offer[1]


def message(amend, text, revised, sha, at_stop, lost=False):
    rev = _mark(sha)
    if at_stop:
        head = (STOP_HEAD + ": %s %s. Apply it now; it overrides the brief where they differ. Then end with "
                "your full report again, naming what you applied." % (amend, rev))
    elif revised:
        head = ("[amendment] Your parent revised the amendment to your brief: %s %s. This text replaces the "
                "earlier revision and overrides the brief where they differ; your report names what you applied."
                % (amend, rev))
    else:
        head = ("[amendment] Your parent amended your brief: %s %s. It overrides the brief where they "
                "differ; your report names what you applied." % (amend, rev))
    if lost:
        head += " An earlier delivery of it was cut off before it reached you."
    whole = head + " Full text:\n\n" + text
    if len(whole) <= HOOK_TEXT_CAP:
        return whole
    lines = text.splitlines(keepends=True)
    tail = ("\n\n[amendment] The text above stops at line %d of %d: the client caps hook text at %d characters. "
            "Read %s from line %d to the end before your next action; it is the rest of this amendment.")
    widest = len(tail % (len(lines), len(lines), HOOK_TEXT_CAP, amend, len(lines)))
    room = HOOK_TEXT_CAP - len(head) - len(" Text:\n\n") - widest
    kept, size = 0, 0
    while kept < len(lines) and size + len(lines[kept]) <= room:
        size += len(lines[kept])
        kept += 1
    return (head + " Text:\n\n" + "".join(lines[:kept]).rstrip("\n")
            + tail % (kept, len(lines), HOOK_TEXT_CAP, amend, kept + 1))


def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    event = payload.get("hook_event_name")
    try:
        amend = job_amend_path(payload)
        got = claim(payload, amend) if amend else None
    except Exception as exc:  # noqa: BLE001
        if event == "PreToolUse" and _state().fire_once(payload.get("session_id"), "amend_delivery_failed"):
            emit_pre("[amendment] The amendment delivery check failed (%s: %s): an amendment your parent writes may "
                     "not reach you; repair .claude/hooks/amend_delivery.py." % (type(exc).__name__, exc))
        return 0
    if not got:
        return 0
    text, revised, sha, lost = got
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if event in ("Stop", "SubagentStop"):
        print(json.dumps({"decision": "block", "reason": message(amend, text, revised, sha, True, lost)}))
    elif event == "PreToolUse":
        emit_pre(message(amend, text, revised, sha, False, lost))
    return 0


def emit_pre(text):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}))


if __name__ == "__main__":
    sys.exit(main())
