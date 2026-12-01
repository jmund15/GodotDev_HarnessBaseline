#!/usr/bin/env python3
"""pre_bash_dispatch sub-hook: deny a Bash command longer than the tool's 8191-character cut.

Class: process, blocking. The Bash tool runs only the first 8191 characters of a command: the cut lands inside a
quote or heredoc as `unexpected EOF while looking for matching`, or inside a heredoc body and runs silently short.
A call over it is wrong in every case, so none runs (measured: `git log -- .claude/hooks/bash_length_guard.py`).
The rule's home is `CLAUDE.core.md` §Shell Discipline (Bash calls).

The deny names the route the caller can take. A caller holding the Write tool writes the file with it; one without
it (a review or survey kind) appends the content to the file in parts, each call under the cap. Whether the caller
holds Write is read from its tool list: a sidecar's kind row in `guards/tool_profiles.json`
(CLAUDE_CODE_SIDECAR_KIND), a native subagent's `agents/<agent_type>.md` `tools:` line, and the main session, which
holds every tool. A delegate no fact places gets both routes.
Channel: hookSpecificOutput.permissionDecision.
Proof: tests/test_bash_length_guard.py.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _prompt_provenance import in_delegate  # noqa: E402

LIMIT = 8191
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(_ROOT, "guards", "tool_profiles.json")
AGENTS_DIR = os.path.join(_ROOT, "agents")
ALL_TOOLS_AGENT = "general-purpose"


def _kind_builtins(kind):
    """The builtins a sidecar kind's row lists, or None for an unknown kind or an unreadable table."""
    try:
        with open(TABLE, encoding="utf-8") as handle:
            row = (json.load(handle).get("kinds") or {}).get(kind)
    except (OSError, ValueError):
        return None
    return None if not isinstance(row, dict) else list(row.get("builtins") or ())


def _agent_tools(agent_type):
    """The `tools:` list of a native agent's file, or None when the file or the line is absent."""
    if not agent_type or os.sep in agent_type or "/" in agent_type:
        return None
    try:
        with open(os.path.join(AGENTS_DIR, agent_type + ".md"), encoding="utf-8") as handle:
            lines = handle.read().split("\n")
    except OSError:
        return None
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        if line.startswith("tools:"):
            return [t.strip() for t in line[len("tools:"):].split(",") if t.strip()]
    return None


def holds_write(payload, environ):
    """True or False when a fact shows whether the caller holds the Write tool, None when none does."""
    kind = str(environ.get("CLAUDE_CODE_SIDECAR_KIND") or "").strip().lower()
    if str(environ.get("CLAUDE_CODE_SIDECAR") or "").strip() and kind:
        tools = _kind_builtins(kind)
        return None if tools is None else "Write" in tools
    if str(payload.get("agent_id") or "").strip():
        agent_type = str(payload.get("agent_type") or "").strip()
        if agent_type == ALL_TOOLS_AGENT:
            return True
        tools = _agent_tools(agent_type)
        return None if tools is None else "Write" in tools
    if in_delegate(payload, environ):
        return None
    return True


def reason(length, write=True):
    head = ("BLOCKED Bash command (CLAUDE.core.md §Shell Discipline): it is %d characters, and the Bash tool cuts a "
            "command past %d, so it would run short or fail. " % (length, LIMIT))
    with_write = "Write the program to a file under .claude/scratch/ with the Write tool, then run that file."
    in_parts = ("append the content to a file under .claude/scratch/ in parts, each Bash call under %d characters "
                "(`cat >> <file> <<'EOF'` ... `EOF`), then run that file." % LIMIT)
    if write is True:
        return head + with_write
    if write is False:
        return head + "Your tools hold no Write tool, so " + in_parts
    return head + with_write + " Without the Write tool, " + in_parts


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
            return 0
        command = (payload.get("tool_input") or {}).get("command")
        if not isinstance(command, str) or len(command) <= LIMIT:
            return 0
    except Exception:
        return 0
    try:
        write = holds_write(payload, os.environ)
    except Exception:
        write = None
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                        "permissionDecision": "deny",
                                                        "permissionDecisionReason": reason(len(command), write)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
