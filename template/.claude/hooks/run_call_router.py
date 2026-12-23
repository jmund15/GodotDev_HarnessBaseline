#!/usr/bin/env python3
"""Move a test, build or gate run to the background when leaving it where it is would lose the run.

The change reaches the call as pre_bash_dispatch's updatedInput. Auto mode turns every changed call into a refusal,
so the hook changes nothing else: never the command, and never a foreground call's timeout. A run is
run_test_suite, verify, regression_gate, run_integration_batched or engine_run under `.claude/scripts/`, or
`dotnet build|test`; one with a quick read-only flag, such as -SelfTest, is left alone. A delegate is what
`_prompt_provenance.in_delegate` says: a subagent, a launcher child or a `claude -p` child.

- A delegate's LONG_RUNS run (scope, batched, gate) goes to the background. The client of a `claude -p` child stops a
  command it moved to the background itself 10 minutes after the move, and a scope run's hold reached 977 s.
- Any caller's regression_gate run without -Detach goes to the background.
- A call moved there carries the Bash tool's ceiling as its `timeout`. So does a run a `claude -p` child
  backgrounded itself, because that client kills a background call at its `timeout`, and the runner already bounds
  its own life (`Get-SuiteRunBounds` in scripts/GodotProcess.ps1).

Mentions are not actions: quoted text, comments and heredoc bodies that name a script are left alone. Commands are
read through the floor's one lexer (`_shell_lex`), so `timeout 60 pwsh ...`, `env X=1 ...` and `NAME=value ...` are
the same action they are to every other guard, and a PowerShell call recognises `-File`, the implicit file operand
(`pwsh <script>.ps1`) and `-Command`.
"""
import os
from pathlib import Path

import _shell_lex
import foreground_wait_guard
from _gate_code import ENTRYPOINTS
from _hook_parts import rewrite_note_due
from _prompt_provenance import in_delegate

BACKGROUND_TIMEOUT_MS = 7200000  # the Bash tool's ceiling for a background call (the number watch_records.ARM_CALL tells callers)
RUNNERS = frozenset(ENTRYPOINTS) | {'engine_run'}
LONG_RUNS = frozenset(('verify', 'run_integration_batched', 'regression_gate'))
QUICK_FLAGS = ('help', 'selftest', 'watch', 'dryrun', 'reapreport', 'bootstrapfromtrx')
MAX_BODY_DEPTH = 8  # the lexer's own body depth
# PowerShell CLI options after `pwsh` that consume the next word, and the ones that open a body.
_PWSH_VALUE_OPTIONS = ('executionpolicy', 'windowstyle', 'workingdirectory', 'configurationname', 'custompipename',
                       'inputformat', 'outputformat', 'settingsfile', 'version', 'psconsolefile', 'configurationfile')
_PWSH_BODY_OPTIONS = ('command', 'encodedcommand')
_PLACES = (None, 'run', 'background')  # weakest first: one background run takes the whole call there


def _place(a, b):
    return max(a, b, key=_PLACES.index)


def _placement(script, args, delegate):
    """'background' for a run that must leave the foreground, 'run' for a delegate's other run, else None."""
    path = '/' + script.replace('\\', '/').lower()
    name = Path(path).stem
    if not path.endswith('.ps1') or '/.claude/scripts/' not in path or name not in RUNNERS:
        return None
    if any(_shell_lex.ps_param(word, flag) for word in args for flag in QUICK_FLAGS):
        return None
    if (name == 'regression_gate' and not any(_shell_lex.ps_param(word, 'detach') for word in args)) \
            or (delegate and name in LONG_RUNS):
        return 'background'
    return 'run' if delegate else None


def _option(values, start, name):
    """(the operand of PowerShell parameter `name` at or after `start`, the words after it), else (None, [])."""
    for at in range(start, len(values)):
        if not _shell_lex.ps_param(values[at], name):
            continue
        if ':' in values[at][1:]:
            return values[at].split(':', 1)[1] or None, values[at + 1:]
        return (values[at + 1], values[at + 2:]) if at + 1 < len(values) else (None, [])
    return None, []


def _implicit_file(values, at):
    """(the script PowerShell runs as its implicit `-File`, the words after it): the first word no option consumes.
    A body option ends the search, so a `-Command` body's mention is never mistaken for one."""
    while at < len(values):
        value = values[at]
        if not value.startswith('-'):
            return value, values[at + 1:]
        if any(_shell_lex.ps_param(value, name) for name in _PWSH_BODY_OPTIONS):
            break
        takes_value = ':' not in value and any(_shell_lex.ps_param(value, name) for name in _PWSH_VALUE_OPTIONS)
        at += 2 if takes_value else 1
    return None, []


def _segment_place(words, delegate, depth):
    """The placement of the one action a segment runs."""
    values = [word.value for word in words]
    index = _shell_lex.command_index(values)
    if index >= len(words):
        return None
    head = _shell_lex.base(values[index])
    if head == 'dotnet':
        built = index + 1 < len(values) and values[index + 1].lower() in ('build', 'test')
        return 'run' if delegate and built else None
    if head in _shell_lex.POWERSHELLS:
        script, args = _option(values, index + 1, 'file')
        if script is None:
            body, _ = _option(values, index + 1, 'command')
            if body is not None:
                return _scan(body, 'pwsh', delegate, depth + 1) if depth < MAX_BODY_DEPTH else None
            script, args = _implicit_file(values, index + 1)
        return _placement(script, args, delegate) if script is not None else None
    if values[index] == '.':  # a dot-source runs the script that follows
        index += 1
    # The program word itself: a call operator's `& <script>`, or a direct `.ps1` invocation.
    return _placement(words[index].text, values[index + 1:], delegate) if index < len(words) else None


def _scan(command, kind, delegate, depth=0):
    place = None
    for segment in _shell_lex.lex(_shell_lex.PowerShellText(command) if kind == 'pwsh' else command):
        place = _place(place, _segment_place(segment.words, delegate, depth))
    return place


def _background_advice(payload):
    if foreground_wait_guard.never_woken(payload):
        return ('[run] Started in the background; wait on it with `python3 .claude/tools/run_wait.py <the log it '
                'writes, or the output file the client names>` calls.')
    return '[run] Its exit wakes you. See `CLAUDE.interactive.md` §Waits and wakes.'


def route(payload):
    """Return (updatedInput or {}, additionalContext lines) for one Bash or PowerShell PreToolUse payload."""
    tool_input = payload.get('tool_input')
    if payload.get('tool_name') not in ('Bash', 'PowerShell') or not isinstance(tool_input, dict):
        return {}, []
    delegate = in_delegate(payload, os.environ)
    place = _scan(str(tool_input.get('command') or ''), 'pwsh' if payload.get('tool_name') == 'PowerShell' else 'sh',
                  delegate)
    backgrounded = bool(tool_input.get('run_in_background'))
    # A call the caller backgrounded changes only for the client that kills it at its `timeout`.
    if backgrounded:
        move = place is not None and os.environ.get('CLAUDE_CODE_ENTRYPOINT') == 'sdk-cli'
    else:
        move = place == 'background'
    if not move:
        return {}, []
    updated = dict(tool_input, run_in_background=True, timeout=BACKGROUND_TIMEOUT_MS)
    if updated == tool_input:
        return {}, []
    contexts = []
    if delegate and not backgrounded and rewrite_note_due(payload, 'run_call_router:background'):
        contexts.append(_background_advice(payload))
    return updated, contexts
