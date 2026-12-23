#!/usr/bin/env python3
"""
Hook: PreToolUse - Enforce xvfb-run for dotnet test on cloud

GdUnit4 communicates with Godot via .NET Named Pipes (Unix domain sockets
on Linux at /tmp/CoreFxPipe_gdunit4-message-pipe). Godot needs an X display
to initialize, even for headless test runs. Without proper X auth, Godot
fails silently and the named pipe server never starts — causing a 10+ minute
timeout in the test adapter.

xvfb-run handles display + auth setup correctly (creates temp Xauthority,
starts Xvfb with -auth, sets both DISPLAY and XAUTHORITY). A background
Xvfb daemon without XAUTHORITY management causes auth failures.

This hook rewrites executing bare `dotnet test` segments on cloud to put
`xvfb-run --auto-servernum` directly before `dotnet test`, adding `--settings .runsettings`
when that invocation has none, and to import the checkout first (`scripts/engine_import.py`):
the import goes ahead of the whole command, so its prefixes stay on the test. After `||` the two share
one brace group, so the test still runs only when the command before it failed. A shell wrapper
before it, for example `time`, `sudo`, `env -i` or `!`, together with that wrapper's flag
arguments, does not hide the test. Quoted mentions, non-shell heredoc bodies and `dotnet test`
named as another command's argument stay unchanged.
"""

import json
import os
import sys

from _claude_scope import is_cloud
from _shell_lex import OPAQUE_WRAPPERS, command_index, lex

IMPORT = 'python3 .claude/scripts/engine_import.py . --require-import --timeout 360 --wait 360 && '
# Words that must stay ahead of the command list the import joins.
OPENERS = ('if', 'then', 'else', 'elif', 'do', 'while', 'until', '{')

def main():
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("{}")
        sys.exit(0)

    tool_name = input_data.get("tool_name", "")
    tool_input = input_data.get("tool_input", {})

    # Only intercept Bash commands
    if tool_name != "Bash":
        print("{}")
        sys.exit(0)

    # Only enforce on cloud
    if not is_cloud():
        print("{}")
        sys.exit(0)

    command = tool_input.get("command", "")

    replacements = []
    before = None
    for segment in lex(command):
        fallback, before = before == '||', segment.op
        words = segment.words
        values = [word.value for word in words]
        head = command_index(values, through=tuple(OPAQUE_WRAPPERS))
        if values[head:head + 2] != ['dotnet', 'test']:
            continue
        settings = '' if any(w == '--settings' or w.startswith('--settings=') for w in values[head:]) \
            else ' --settings .runsettings'
        start, end = words[head].start, words[head + 1].end
        first = next(word.start for word in words if word.value not in OPENERS)
        replacements.append((start, end, 'xvfb-run --auto-servernum ' + command[start:end] + settings))
        groups = [i for i in range(head) if values[i] == '{']
        if not fallback:
            replacements.append((first, first, IMPORT))
        elif groups:  # the command's own group already holds the test: the import joins it inside
            inside = words[groups[-1] + 1].start
            replacements.append((inside, inside, IMPORT))
        else:
            replacements.append((first, first, '{ ' + IMPORT))
            replacements.append((segment.end, segment.end, '; }'))
    if not replacements:
        print('{}')
        sys.exit(0)
    corrected = command
    # From the end, so earlier offsets hold; at one offset the insertion goes in after the replacement.
    for start, end, replacement in sorted(replacements, key=lambda r: (r[0], r[1]), reverse=True):
        corrected = corrected[:start] + replacement + corrected[end:]
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse',
        'updatedInput': dict(tool_input, command=corrected),
        'additionalContext': '[cloud-test] Added the checkout import, xvfb-run and any missing .runsettings for the authenticated display (testing §Quick Start).',
    }}))
    sys.exit(0)


if __name__ == "__main__":
    main()
