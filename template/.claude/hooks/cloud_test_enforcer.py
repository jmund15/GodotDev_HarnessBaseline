#!/usr/bin/env python3
"""
Hook: PreToolUse - Send a cloud session's `dotnet test` through the test runner

A bare `dotnet test` in a cloud VM opens the game in a window that the CPU draws, and plays it in real
time. `run_test_suite.ps1` runs the same tests with no window at a fixed 60 steps a second, imports the
checkout first and skips the framework's own editor pass, on Linux as on Windows.

On cloud this hook rewrites `dotnet test ... --filter <expr>`, with or without `xvfb-run` in front, to
that runner with the same filter. A test the runner cannot take keeps the plain launch: one with no
filter, its own settings file or an option in neither OPTIONS nor FLAGS, or a VM with no PowerShell.
The plain launch gets `xvfb-run --auto-servernum`, because without an authenticated X display Godot
never opens the test pipe and the adapter waits 10 minutes, plus `--settings .runsettings` when it has
none, and the checkout import (`scripts/engine_import.py`) ahead of the whole command, so its prefixes
stay on the test. After `||` the import and the test share one brace group, so the test still runs only
when the command before it failed.

A shell wrapper before the test, for example `time`, `sudo`, `env -i` or `!`, together with that
wrapper's flag arguments, does not hide it. Quoted mentions, non-shell heredoc bodies and `dotnet test`
named as another command's argument stay unchanged.
"""

import json
import os
import shutil
import sys

from _claude_scope import is_cloud
from _shell_lex import OPAQUE_WRAPPERS, command_index, lex

IMPORT = 'python3 .claude/scripts/engine_import.py . --require-import --timeout 360 --wait 360 && '
# Words that must stay ahead of the command list the import joins.
OPENERS = ('if', 'then', 'else', 'elif', 'do', 'while', 'until', '{')
RUNNER = 'pwsh -NoProfile -File .claude/scripts/run_test_suite.ps1 -Filter '
# What a `dotnet test` line may carry and still mean the runner's own run: the runner sets each of these itself.
OPTIONS = ('--settings', '-s', '--verbosity', '-v', '--logger', '-l')
FLAGS = ('--nologo', '--no-build', '--no-restore')


def runner_filter(segment, args):
    """The filter as the caller wrote it, when the runner's run is the same run; else None."""
    if not args or any(args[0].start <= r.start < args[-1].end for r in segment.redirects):
        return None
    chosen, i = None, 0
    while i < len(args):
        name, joined, value = args[i].value.partition('=')
        raw = args[i].raw.partition('=')[2]
        if args[i].value in FLAGS or args[i].value.endswith('.csproj'):
            i += 1
            continue
        if name not in OPTIONS + ('--filter',):
            return None
        if not joined:
            i += 1
            if i == len(args):
                return None
            value, raw = args[i].value, args[i].raw
        if name == '--filter':
            chosen = raw
        elif name in ('--settings', '-s') and os.path.basename(value) != '.runsettings':
            return None
        i += 1
    return chosen


RUNNER_NOTE = ('[cloud-test] Sent to run_test_suite.ps1 with the same filter: no window, fixed frame rate, import included '
               '(testing §Quick Start). Read its STATUS= line.')
PLAIN_NOTE = ('[cloud-test] Plain launch: the checkout import, xvfb-run and any missing .runsettings were added. It draws every '
              'frame on the CPU; run_test_suite.ps1 -Filter is the fast route (testing §Quick Start).')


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
    notes = set()
    before = None
    for segment in lex(command):
        fallback, before = before == '||', segment.op
        words = segment.words
        values = [word.value for word in words]
        head = command_index(values, through=tuple(OPAQUE_WRAPPERS))
        display = head
        if values[head:head + 1] == ['xvfb-run']:
            head += 1
            while head < len(values) and values[head] in ('-a', '--auto-servernum'):
                head += 1
        if values[head:head + 2] != ['dotnet', 'test']:
            continue
        chosen = runner_filter(segment, words[head + 2:]) if shutil.which('pwsh') else None
        if chosen:
            replacements.append((words[display].start, words[-1].end, RUNNER + chosen))
            notes.add(RUNNER_NOTE)
            continue
        if display != head:
            continue
        notes.add(PLAIN_NOTE)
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
        'additionalContext': ' '.join(sorted(notes)),
    }}))
    sys.exit(0)


if __name__ == "__main__":
    main()
