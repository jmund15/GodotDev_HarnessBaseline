#!/usr/bin/env python3
"""pre_bash_dispatch sub-hook: a ledger row is written by the pass that decided it.

Class: process, blocking. `autolearn_outcomes.py record` appends the row `/codify` Step 0's history search and
`/autolearn`'s sweep read. Written by hand it reads as having handled a correction while the pass's search for a repeat
never ran (ten hand rows after four text fixes to `CLAUDE.interactive.md` §Corrections and surfaced work: `git log
--oneline -- .claude/CLAUDE.interactive.md`). The call is denied unless one of the commands that own the ledger is in
this context since the last compaction (`OWNERS`: `/codify` and `/autolearn` write their pass's row), the fact
`_hook_state.skill_in_context` records for any skill or command the dispatch gate also reads
(`instruction_quality` §3: a deny requiring a recorded load, behind the surface that names the pass). A delegate
holds no Skill tool, so its row is admitted on the `runs` its job file declared, as its launcher recorded them
(`_job_prompt.declared_runs`: the sidecar launchers' `CLAUDE_CODE_SIDECAR_RUNS`, a Workflow engine's `Declared runs:`
prompt line): one entry is `/codify` or `/autolearn`. The brief's words never admit a row, and a delegate whose runs
were not recorded is denied with the step that records them. A correction whose cause is the work writes no row. A
record to a scratch ledger (`--file`) is not the ledger Step 0 reads, and a usage read (`--help`, `-h`) writes no row:
those segments pass, and every other segment that runs `record` is judged on its own.
Residual: a delegate whose job file declares no pass returns the row to its dispatcher.
Channel: hookSpecificOutput.permissionDecision. Proof: tests/test_correction_record_guard.py.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _command_text import executable_spans, runs_script  # noqa: E402
from _hook_state import skill_in_context  # noqa: E402
from _job_prompt import declared_runs  # noqa: E402
from _prompt_provenance import in_delegate  # noqa: E402

OWNERS = ("codify", "autolearn")
# A `runs` entry that is the pass as a slash command, with or without arguments: a shell command or a path that
# mentions it (`.claude/commands/codify.md`) is not a run of it (`tool_profiles.operations_refusal` reads the same form).
PASS_RUN = re.compile(r"^/(?:%s)(?:\s|$)" % "|".join(OWNERS))
REASON = ('BLOCKED ledger row (CLAUDE.interactive.md §Corrections and surfaced work): a row is written by the pass '
          'that decided it, and no pass is in this context. Invoke Skill(skill="codify") on the correction: its '
          'Step 0 searches for a repeat and its Step 6 records the row. A correction whose cause is the work '
          'writes no row.')
DELEGATE_REASON = ('BLOCKED ledger row (CLAUDE.interactive.md §Corrections and surfaced work): a row is written by '
                   'the pass that decided it, and this job declares no /codify or /autolearn run. A delegate holds '
                   'no Skill tool: return the row to your dispatcher, whose pass writes it. A correction whose '
                   'cause is the work writes no row.')
UNRECORDED_REASON = ('BLOCKED ledger row (CLAUDE.interactive.md §Corrections and surfaced work): a row is written by '
                     'the pass that decided it, and this job\'s declared `runs` were not recorded by its launcher, '
                     'so no pass can be read. Declare the run in the job file (`runs: ["/codify"]`, '
                     'reference/sidecar_dispatch.md §Job kind) and relaunch, or return the row to your dispatcher. '
                     'A correction whose cause is the work writes no row.')


def pass_declared(runs):
    """True when a declared `runs` list holds a ledger-owning pass as a slash command."""
    return any(PASS_RUN.match(entry) for entry in runs or [])


def writes_ledger(segment):
    """True when the segment runs the ledger script's record command outside a scratch ledger and not as a help read."""
    if not runs_script(segment, "autolearn_outcomes.py", flag="record"):
        return False
    if runs_script(segment, "autolearn_outcomes.py", flag="--file"):
        return False
    return not any(runs_script(segment, "autolearn_outcomes.py", flag=flag) for flag in ("--help", "-h"))


def main():
    try:
        payload = json.load(sys.stdin)
        command = (payload.get("tool_input") or {}).get("command")
        if (payload.get("tool_name") not in ("Bash", "PowerShell") or not isinstance(command, str)
                or not any(writes_ledger(segment) for _left, _right, segment in executable_spans(command))):
            return 0
        session, agent = payload.get("session_id") or "", payload.get("agent_id") or ""
        import _checkout_root
        found = _checkout_root.call_root(payload)
        root = str(found) if found is not None else None
        if any(skill_in_context(session, name, agent_id=agent, transcript_path=payload.get("transcript_path"),
                                root=root)
               for name in OWNERS):
            return 0
        if not in_delegate(payload, os.environ):
            reason = REASON
        else:
            runs = declared_runs(payload, os.environ)
            if pass_declared(runs):
                return 0
            reason = UNRECORDED_REASON if runs is None else DELEGATE_REASON
    except Exception:
        return 0  # a process guard that cannot judge lets the call through
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                        "permissionDecision": "deny",
                                                        "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
