#!/usr/bin/env python3
r"""pre_bash_dispatch sub-hook: keep Git Bash from rewriting a ref:path operand.

An executing git/gh segment with a ref:path operand whose text before the colon holds a slash
(`origin/main:f`) gains `MSYS_NO_PATHCONV=1` before that invocation, unless already present. Git Bash
(measured 2026-11-15) turns only such an operand into a path list (`origin\main;f`); `HEAD:f`, `main:f`
and `:f` arrive intact and are left alone, because each rewrite costs a turn under auto mode, whose
classifier gives no verdict on a call a hook changed. A drive-style POSIX path in that segment (`/c/...`)
is rewritten to its native `C:/...` spelling first (`_win_path.drive_path`), because the prefix would stop
MSYS converting it too (`git -C /c/... show origin/main:f` failed "cannot change to"). A `git push`
segment is left alone: its colon operands are refspecs, not ref:path operands, and need no prefix. Windows
drive paths, URLs and quoted mentions are excluded. The hook says nothing: the rewrite is already applied,
so a note would change no action.

It changes no backslash: the client delivers them intact and refuses a command a hook doubled.

Scope: the `command` field of Bash only. Any internal error: silent.

Channel: hookSpecificOutput.updatedInput. Registered last in pre_bash_dispatch.HOOKS, so every deny wins
before the command is rewritten.
Proof: tests/test_bash_backslash_fidelity.py.
"""
import json
import re
import sys


_COLON_OPERAND = re.compile(r'^(?![A-Za-z]:[/\\])[^:\s]*/[^:\s]*:(?!//)[^\s]+$')
_DRIVE = re.compile(r'^/[A-Za-z](?:/|\Z)')


def _drive_start(value):
    """Where a Git Bash drive path begins in `value`, or -1: at its start, after an option's `=`, or after git's
    attached `-C`. A shell assignment (`FOO=/c/x`) is not passed to the program and is not converted."""
    if _DRIVE.match(value):
        return 0
    if value.startswith("-C") and _DRIVE.match(value[2:]):
        return 2
    eq = value.find("=")
    if value.startswith("-") and eq >= 0 and _DRIVE.match(value[eq + 1:]):
        return eq + 1
    return -1


def _drive_raw(raw, value, start):
    """`raw` with the drive path at `value[start:]` in its native `C:/...` spelling, quotes kept."""
    from _win_path import drive_path
    path = value[start:]
    native = drive_path(path)
    if native == path:
        return raw
    prefix = value[:start]
    at = raw.find(prefix) if prefix else 0
    if at < 0:
        return raw
    at += len(prefix)
    while at < len(raw) and raw[at] in "'\"":
        at += 1
    if raw.startswith(path, at):
        return raw[:at] + native + raw[at + len(path):]
    match = re.match(r"/([A-Za-z])(?=/|['\"]|\Z)", raw[at:])
    if match:
        return raw[:at] + match.group(1).upper() + ":" + raw[at + 2:]
    return raw


def evaluate(payload):
    """The hookSpecificOutput dict that prefixes each colon operand's invocation, or None."""
    from _git_commit import segments, executable_text, git_invocation, join_continuations, _tokens
    from _shell_lex import lex
    if not isinstance(payload, dict) or payload.get('tool_name') != 'Bash':
        return None
    tool_input = payload.get('tool_input') or {}
    command = tool_input.get('command')
    if not isinstance(command, str):
        return None
    replacements, edits, cursor = [], [], 0
    text = executable_text(command)
    joined = join_continuations(command)
    for segment in segments(text):
        at = joined.find(segment, cursor)
        if at < 0:
            continue
        cursor = at + len(segment)
        words = _tokens(segment)
        inline = []
        while words and '=' in words[0] and not words[0].startswith('-'):
            inline.append(words.pop(0))
        if not words or words[0].replace('\\', '/').rsplit('/', 1)[-1] not in ('git', 'git.exe', 'gh', 'gh.exe'):
            continue
        if not any(not word.startswith('-') and '=' not in word and _COLON_OPERAND.match(word)
                   for word in words[1:]):
            continue
        if 'MSYS_NO_PATHCONV=1' in inline or not (text == command or joined.count(segment) == 1):
            continue
        program = words[0].replace('\\', '/').rsplit('/', 1)[-1].lower().removesuffix('.exe')
        if program == 'git':
            parsed = git_invocation(segment)
            if parsed and parsed[0] and parsed[0][0] == 'push':
                continue  # push refspecs are not ref:path operands and need no prefix
        for word in (w for seg in lex(segment) for w in seg.words):
            pos = _drive_start(word.value)
            if pos < 0:
                continue
            new_raw = _drive_raw(word.raw, word.value, pos)
            if new_raw != word.raw:
                edits.append((at + word.start, at + word.end, new_raw))
        replacements.append(at)
    if not replacements:
        return None
    changes = edits + [(start, start, 'MSYS_NO_PATHCONV=1 ') for start in replacements]
    for start, end, raw in sorted(changes, key=lambda change: change[0], reverse=True):
        command = command[:start] + raw + command[end:]
    return {'hookEventName': 'PreToolUse', 'updatedInput': dict(tool_input, command=command)}


def main():
    try:
        out = evaluate(json.load(sys.stdin))
        if out:
            sys.stdout.write(json.dumps({"hookSpecificOutput": out}))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
