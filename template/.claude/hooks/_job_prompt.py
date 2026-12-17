#!/usr/bin/env python3
"""The job's own dispatch prompt: the text its parent started it with.

Two readers share it: `amend_delivery` takes the amendment line each engine ends the prompt with, and
`correction_record_guard` reads the `runs` its job file declared (`declared_runs`; a delegate holds no Skill tool, so
no Skill load can stand for the pass). The record is the launcher's, never a field the job writes. A native subagent
(payload `agent_id`) shares its parent's session and transcript path and keeps its own transcript at
`<session>/subagents/**/agent-<agent_id>.jsonl`; a sidecar child is a `claude` process whose own transcript is
`transcript_path`. A seat with no Claude transcript (agy through `hooks/agy_hook_bridge.py`) exports the brief its
launcher sent as `CLAUDE_CODE_SIDECAR_PROMPT_FILE`, the only copy such a seat has.

The first user prompt record is the dispatch. A Workflow agent's transcript may open with a relay of the session's
user request (`RELAY_HEAD`); that record is skipped, so the computed task after it is the dispatch.
"""
import glob
import json
import os
import re

HEAD_LINES = 50
# Opens the record a Workflow harness puts before the computed task when the session's user request triggered the run:
# the session's own words, never the job's brief, so it is not the job's prompt record.
RELAY_HEAD = "[Workflow harness — user request]"
# The job file's `runs`, as each launch route records them: the sidecar launchers export this variable (a JSON list),
# and the Workflow engines end a job's prompt with a line holding the same list (`engine_src/common.js` RUNS_LINE).
RUNS_ENV = "CLAUDE_CODE_SIDECAR_RUNS"
RUNS_LINE = re.compile(r"^[ \t]*Declared runs: (\[.*\])[ \t]*$", re.MULTILINE)


def job_transcript(payload):
    """The job's own transcript, else "": a sidecar child's `transcript_path` is its own, a subagent's is found under
    its parent's session directory."""
    agent = str(payload.get("agent_id") or "").strip()
    if not agent:
        return payload.get("transcript_path") or ""
    given = payload.get("agent_transcript_path")
    if given and os.path.isfile(given):
        return given
    parent = str(payload.get("transcript_path") or "")
    if not parent.endswith(".jsonl"):
        return ""
    base = glob.escape(parent[:-len(".jsonl")])
    name = "agent-%s.jsonl" % glob.escape(agent)
    for pattern in (os.path.join(base, "subagents", name), os.path.join(base, "subagents", "workflows", "*", name)):
        hits = glob.glob(pattern)
        if hits:
            return hits[0]
    return ""


def prompt_text(record):
    """The text one transcript record's message holds, "" when it holds none."""
    content = (record.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _runs_list(value):
    """`value` as a list of non-empty strings, else None."""
    if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
        return [item.strip() for item in value]
    return None


def declared_runs(payload, environ):
    """The `runs` this job's job file declared, as its launcher recorded them, else None (nothing recorded, or
    unreadable). A native agent (payload `agent_id`) reads the engine's last `Declared runs:` line of its own first
    prompt; a sidecar child reads `CLAUDE_CODE_SIDECAR_RUNS`, a JSON list its launcher exports. A sidecar child's
    first prompt is its brief, so a line quoted there is never read."""
    if str(payload.get("agent_id") or "").strip():
        found = RUNS_LINE.findall(first_prompt(payload) or "")
        raw = found[-1] if found else None
    else:
        raw = environ.get(RUNS_ENV)
    try:
        return _runs_list(json.loads(raw)) if raw else None
    except ValueError:
        return None


def first_prompt(payload):
    """The dispatch text this job was started with, else "": the first user record of its own transcript that is
    neither meta nor the Workflow relay, else the brief its launcher exported."""
    transcript = job_transcript(payload)
    if transcript and os.path.isfile(transcript):
        try:
            with open(transcript, encoding="utf-8", errors="replace") as fh:
                for _ in range(HEAD_LINES):
                    line = fh.readline()
                    if not line:
                        break
                    if '"type":"user"' not in line.replace(" ", ""):
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if record.get("type") != "user" or record.get("isMeta"):
                        continue
                    text = prompt_text(record)
                    if text.startswith(RELAY_HEAD):
                        continue
                    return text
        except OSError:
            pass
    brief = os.environ.get("CLAUDE_CODE_SIDECAR_PROMPT_FILE", "").strip()
    if not brief:
        return ""
    try:
        with open(brief, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""
