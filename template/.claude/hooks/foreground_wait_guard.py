#!/usr/bin/env python3
"""
Hook: PreToolUse (Bash|PowerShell), run by pre_bash_dispatch. Two token rules on how a session waits on a job
(`CLAUDE.interactive.md` §Waits and wakes). Class: process guard.

1. A `run_in_background` call pipes a job into `tail` or `head`: the output file stays empty until the job exits,
   and the lines past the count are lost. A pipe whose earlier stages all only read (_READERS) passes, as does
   `tail -f`.
2. A foreground `sleep` or `Start-Sleep` longer than LONG_SLEEP_S.

Words come from `_shell_lex`'s top-level commands. A body (`bash -c '...'`, a heredoc) is not read: these rules accept
a rare miss. A false deny is fixed by a simpler rule, never by more parsing.

`never_woken` is also read by run_call_router, `wait_clamp_ms` by tools/run_wait.py.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _hook_state  # noqa: E402
from _prompt_provenance import in_delegate  # noqa: E402
from _shell_lex import base, command_index, lex  # noqa: E402

LONG_SLEEP_S = 60  # twice the 30 s step of the `until <test>; do sleep 30; done` wait that guards/common.md gives
SUBAGENT_WAIT_MS = _hook_state.SUBAGENT_CACHE_WARM_SECONDS * 1000
BASH_CEILING_MS = 600000  # the Bash tool's own timeout ceiling
_READERS = frozenset((  # short, so a `head` after them holds nothing back
    "date", "tail", "head", "wc", "cat", "ls", "stat", "test", "[", "[[", "grep", "rg", "echo", "printf",
    "sleep", "ps", "tasklist", "pgrep", "du", "sort", "uniq", "cut", "tr", "true", "cd", "pwd",
    "get-content", "gc", "get-item", "get-childitem", "get-process", "get-ciminstance", "start-sleep",
    "test-path", "select-string", "select-object", "where-object", "measure-object", "format-list",
    "out-string", "write-host", "write-output", "set-location", "git", "sed", "awk", "find", "jq",
))
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}

PIPE_REASON = (
    "[wait] DENIED: this background call pipes into `%s`, which leaves its output file empty until the job exits and "
    "drops the other lines (`CLAUDE.interactive.md` §Waits and wakes). Re-issue it without `| %s`."
)
SLEEP_REASON = (
    "[wait] DENIED: a foreground sleep of %d s (limit %d s) holds the turn with nothing to act on "
    "(`CLAUDE.interactive.md` §Waits and wakes). %s"
)
_SLEEP_WOKEN = "Re-issue it with run_in_background: true; its end wakes you."
_UNWOKEN = ("No wake reaches this session: wait with `python3 .claude/tools/run_wait.py <the job's log or output "
            "file>`, and call it again while it exits 3.")


def _caller(payload):
    return str(payload.get("agent_id") or "").strip()


def _agent_tool_subagent(payload):
    """True when the caller's .meta.json sits where the runtime keeps an Agent-tool subagent's:
    <session>/subagents/agent-<id>.meta.json beside the orchestrator's <session>.jsonl. A Workflow job's sits under
    <session>/subagents/workflows/<run>/, and its agent_type is the job's agentType (e.g. <job>-author), so the type
    alone cannot tell the two apart."""
    transcript = str(payload.get("transcript_path") or "")
    if not transcript.endswith(".jsonl"):
        return False
    meta = os.path.join(transcript[:-len(".jsonl")], "subagents", "agent-%s.meta.json" % _caller(payload))
    return os.path.isfile(meta)


def never_woken(payload):
    """True when no completion notification reaches this caller for a backgrounded job. A subagent whose kind is
    unknown counts as never woken, the safe side."""
    if in_delegate({}, os.environ):  # a `claude -p` child: its session ends at its turn's end
        return True
    if not _caller(payload):
        return False
    kind = str(payload.get("agent_type") or "").strip()
    return kind in ("", "workflow-subagent") or not _agent_tool_subagent(payload)


def wait_clamp_ms():
    """The longest foreground wait a never-woken caller may hold: its prompt-cache lifetime."""
    return BASH_CEILING_MS if os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL") == "1h" else SUBAGENT_WAIT_MS


def _commands(command, tool):
    """(segment, program name, its arguments, whether a pipe feeds it) for each top-level command."""
    op = None
    for segment in lex(command, "pwsh" if tool == "PowerShell" else None):
        values = [word.value for word in segment.words]
        at = command_index(values)  # past `do`, `NAME=value`, `timeout 600`, `env`, `nohup`
        yield segment, base(values[at]) if at < len(values) else "", values[at + 1:], op in ("|", "|&")
        op = segment.op


def _blind_pipe(commands):
    """`tail` or `head` when a pipe feeds one from a job and it does not follow, else None."""
    reads = True  # every stage of the current pipeline so far only reads
    for _segment, program, args, piped in commands:
        if piped and not reads and program in ("tail", "head") and not {"-f", "-F", "--follow"} & set(args):
            return program
        reads = (reads or not piped) and program in _READERS
    return None


def _long_sleep(commands):
    """The seconds of the first blocking sleep longer than LONG_SLEEP_S, else None."""
    for segment, program, args, _piped in commands:
        if program not in ("sleep", "start-sleep") or segment.op == "&" or any(a.lower().startswith("-m") for a in args):
            continue
        found = [re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", arg) for arg in args]
        seconds = sum(float(m.group(1)) * _UNITS[m.group(2)] for m in found if m)
        if seconds > LONG_SLEEP_S:
            return seconds
    return None


def _deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))
    return 0


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    tool = payload.get("tool_name")
    if tool not in ("Bash", "PowerShell"):
        return 0
    tool_input = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "")
    commands = list(_commands(command, tool))
    background = bool(tool_input.get("run_in_background"))
    if background:
        consumer = _blind_pipe(commands)
        if consumer:
            return _deny(PIPE_REASON % (consumer, consumer))
    else:
        seconds = _long_sleep(commands)
        if seconds:
            step = _UNWOKEN if never_woken(payload) else _SLEEP_WOKEN
            return _deny(SLEEP_REASON % (seconds, LONG_SLEEP_S, step))
    return 0


if __name__ == "__main__":
    sys.exit(main())
