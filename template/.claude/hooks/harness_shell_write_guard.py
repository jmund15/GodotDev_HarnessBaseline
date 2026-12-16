#!/usr/bin/env python3
"""
Hook: PreToolUse on Bash|PowerShell — deny a shell command that writes a governed harness file.

Rule home: `CLAUDE.core.md` §9 Writing (agent-facing harness text uses direct Edit/Write). The Write|Edit
route carries the `instruction_quality` load gate and each file's edit notes
(`harness_edit_skill_reminder.py`); a shell write skips both, so it is denied before it runs and the deny
names the Edit/Write route.

Write forms matched (extracted by `_shell_writes`, which `sidecar_workdir_guard` shares), each on a path
`harness_edit_skill_reminder.is_harness_file` governs AND that resolves inside this checkout or a registered worktree
(`_checkout_root.in_checkout`, against the session's cwd); a `.claude/<doctrine>` copy elsewhere is not this
checkout's harness text.

A variable in a path first takes the value the command settles (`_shell_walk.literal_values`: assignments, `cd`,
`$PWD`, `$(pwd)`, the inherited environment; a name the walk loses, after a `source` or a `cd` that may fail, takes
the command's own last assignment of it, unless a `read` or a `for` sets it later), with `$(git rev-parse
--show-toplevel)` read as the checkout of the directory it runs in, `$(mktemp ...)` as the place it creates, and
`TMPDIR`/`TEMP`/`TMP` as the temp directory; PowerShell reads `$PWD`, `$HOME`, `$env:NAME` and a literal assignment.
What stays unread is judged, never passed: a `.claude/<doctrine>` path is denied below a literal directory inside the
checkout, and from an unread root. One exception: inside shell code the call runs (a script, `bash -c`), an unread
root takes the outer command's assignment; else a positional (`$1`) or a name that code sets itself is its own
argument and passes, and a named root nothing in the call sets is judged. A copy's source with an unread root is
never known to be governed.

Forms:
- shell: `>`/`>>` redirects, `tee`, `sed -i`/`perl -i`, `dd of=`, and `cp`/`mv`/`install` whose
  destination is governed and whose source is not (a move or copy between governed files authors nothing). A redirected
  `git show <rev>:<path>` is such a copy when `<path>` is governed; any other git output redirected into a governed file
  is a write;
- an interpreter's inline code (heredoc body, `-c`/`-e`/`-Command`): `open(<path>, 'w'|'a'|'x')`,
  `.write_text`/`.write_bytes` on a path literal or a name bound to one, `shutil` copy/move and
  `os.replace`/`os.rename` destinations, Node `writeFile*`, PowerShell `Set-Content`/`Add-Content`/
  `Out-File` and `[IO.File]::Write*`;
- the PowerShell tool: the same cmdlets, `Copy-Item`/`Move-Item -Destination`, and redirects;
- a script the call writes and runs, and code it pipes or redirects into an interpreter (`_shell_writes`).
Reads, mentions in quoted data, git operations with no redirect into a governed file and project tools that write their own state pass.
Coverage limit: a path interpreter code computes at run time (joined from parts, read from a file) is not decidable
from the command text, so this guard never decides it. `harness_shell_write_check.py` is its backstop: it observes which
governed files the call changed and advises after the call while `instruction_quality` is not in context. A new command
shape is never added here for that case.

Class: process guard, blocking from its first commit at the owner's request (the commit quotes it).
Fail posture: a fault here reaches `pre_bash_dispatch`, which reports the lost check and lets the call run.

Wired in: pre_bash_dispatch on Bash|PowerShell|Monitor; `main()` also supports standalone use.
"""

import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _checkout_root import in_checkout, nearest_checkout  # noqa: E402
from _shell_walk import literal_values, resolve_path  # noqa: E402
from _shell_writes import written_targets  # noqa: E402
from harness_edit_skill_reminder import is_harness_file  # noqa: E402


def _session_root(cwd):
    """The directory the session's checkout is read from: the payload cwd, else the project directory, else the
    checkout holding this hook."""
    return cwd or os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


_TEMP_NAME = "_HSW_TEMP"  # the name a substitution this guard reads as the temp directory is written as
_TOPLEVEL = re.compile(r"""(?:\$\(|`)\s*git(?:\s+-C\s+("[^"]*"|'[^']*'|[^\s)`]+))?\s+rev-parse(?:\s+--path-format=\w+)?"""
                       r"""\s+--show-toplevel(?:\s+2>\s*/dev/null)?\s*[)`]""")
_MKTEMP = re.compile(r"(?:\$\(|`)\s*mktemp\b([^()`]*)[)`]")
_TEMP_DEFAULT = re.compile(r"\$\{(?:TMPDIR|TEMP|TMP):?-[^{}]*\}")
_REFERENCE = re.compile(r"\$\{(\w+)\}|\$(\w+)|\$\(\s*pwd\s*\)")
# `NAME=word` where a command may start, the word in its quoted, `$(pwd)` and bare pieces.
_ASSIGNED = re.compile(
    r"""(?:^|[;&|\n({]|\b(?:then|do|else|export|local)[ \t])[ \t]*(\w+)="""
    r"""((?:"[^"\n]*"|'[^'\n]*'|\$\(\s*pwd\s*\)|\$\{\w+\}|[^\s;&|()<>"'])*)""", re.MULTILINE)
# A command that sets names from data: every word after it is a name whose earlier assignment no longer holds.
_SET_FROM_DATA = re.compile(r"\b(?:read|mapfile|readarray|getopts|for|printf[ \t]+-v)\b([^;&|\n<>]*)")
_PS_REFERENCE = re.compile(r"\$\{?(env:\w+|\w+)\}?|\$\(\s*(?:pwd|Get-Location)\s*\)", re.IGNORECASE)
_PS_ASSIGNMENT = re.compile(
    r"""(?:^|[;\n{])[ \t]*\$(\w+)[ \t]*=[ \t]*(?:'([^'\n]*)'|"([^"\n]*)"|(\$env:\w+))[ \t]*(?=;|\r?$)""",
    re.MULTILINE)


def _mktemp_place(match):
    """What `$(mktemp ...)` names, as text the shell reads: a file in its `-p` directory, else its template operand
    (which `-t` and `--tmpdir` place in the temp directory), else one in the temp directory."""
    words = [w for w in match.group(1).split() if not re.match(r"\d?>", w)]
    held = "${%s}/mktemp-held" % _TEMP_NAME
    for at, word in enumerate(words):
        if word.startswith("--tmpdir="):
            return word.partition("=")[2] + "/mktemp-held"
        if word == "-p" and at + 1 < len(words):
            return words[at + 1] + "/mktemp-held"
    if any(word in ("-t", "--tmpdir") for word in words):
        return held
    return next((word for word in words if not word.startswith("-")), held)


def _settled(command, session):
    """(command, known): `command` with the substitutions this guard reads written as their places, and the values the
    walk starts from."""
    temp = tempfile.gettempdir().replace("\\", "/")
    known = {name: os.environ.get(name) or temp for name in ("TMPDIR", "TEMP", "TMP")}
    known[_TEMP_NAME] = temp
    known["CLAUDE_PROJECT_DIR"] = os.environ.get("CLAUDE_PROJECT_DIR") or session
    known["HOME"] = os.environ.get("HOME") or os.path.expanduser("~")
    command = _TEMP_DEFAULT.sub(lambda _m: "${%s}" % _TEMP_NAME, command)
    command = _MKTEMP.sub(_mktemp_place, command)
    found = list(_TOPLEVEL.finditer(command))
    if found:
        walk = literal_values(command, cwd=session, known=known)
        # from the last, so the offsets of those before it still hold
        for index, match in reversed(list(enumerate(found))):
            held = walk.at(match.start())
            where = held.get("PWD") or session
            if match.group(1):
                where = resolve_path(where, _expand(match.group(1).strip("'\""), held))
            name = "_HSW_TOP%d" % index
            known[name] = (nearest_checkout(where) or os.path.abspath(where)).replace("\\", "/")
            command = command[:match.start()] + "${%s}" % name + command[match.end():]
    return command, known


def _expand(path, values):
    """`path` with every `$NAME`, `${NAME}` and `$(pwd)` that `values` holds replaced; the others stay as typed."""
    def held(match):
        value = values.get(match.group(1) or match.group(2) or "PWD")
        return value if isinstance(value, str) else match.group(0)
    return _REFERENCE.sub(held, path)


def _from_text(path, text, at, values):
    """`path` with each name it still holds given the last assignment `text` makes of it before `at`, over `values`; a
    name `read`, `for` and the like set later holds none."""
    values = dict(values)
    events = [(m.start(), m) for rx in (_ASSIGNED, _SET_FROM_DATA) for m in rx.finditer(text, 0, at)]
    for _start, match in sorted(events, key=lambda event: event[0]):
        if match.re is _SET_FROM_DATA:
            for name in re.findall(r"\w+", match.group(1)):
                values.pop(name, None)
            continue
        value = _expand(match.group(2).replace('"', "").replace("'", ""), values)
        if re.search(r"[$`]", value):
            values.pop(match.group(1), None)
        else:
            values[match.group(1)] = value
    return _expand(path, values)


def _expand_powershell(path, values):
    return _PS_REFERENCE.sub(lambda m: values.get((m.group(1) or "pwd").lower(), m.group(0)), path)


def _powershell_values(command, session):
    values = {"env:%s" % name.lower(): value for name, value in os.environ.items()}
    values.setdefault("env:claude_project_dir", session)
    values.update(pwd=session, home=os.path.expanduser("~"))
    for match in _PS_ASSIGNMENT.finditer(command):
        value = next(g for g in match.groups()[1:] if g is not None)
        values[match.group(1).lower()] = _expand_powershell(value, values)
    return values


def _governed(path, base, session, *, source=False):
    """The path when it is this checkout's governed harness text: `is_harness_file`, resolved against `base` and inside
    `session`'s checkout or a registered worktree (`_checkout_root.in_checkout`). A path still holding an expansion is
    judged by what is literal: the directory before it, or with no literal head the `.claude/` tail it names. A copy's
    `source` with no literal head is not known to be governed. None for an ungoverned path or one outside the
    checkout."""
    if not path:
        return None
    unread = re.search(r"[$`]", path)
    if unread and unread.start() == 0:
        return path.replace("\\", "/") if is_harness_file(path) and not source else None
    resolved = os.path.normpath(resolve_path(base or session, path)).replace("\\", "/")
    if not is_harness_file(resolved):
        return None
    head = re.split(r"[$`]", resolved, maxsplit=1)[0]
    placed = resolved if head == resolved else os.path.dirname(head + "_")
    return resolved if in_checkout(placed, session) else None


def written_harness_paths(command, tool, cwd=""):
    """The governed harness paths this command writes, by the forms `_shell_writes` lists."""
    session = _session_root(cwd)
    known, walks = None, {}
    if tool != "PowerShell" and ("$" in command or "`" in command):
        command, known = _settled(command, session)

    def judged(path, write, source=False):
        """`_governed` of `path` as the shell holds it where `write` stands."""
        path = path.strip().strip("'\"")
        base = write.base
        if tool == "PowerShell" or write.verb in ("pwsh", "powershell"):
            path = _expand_powershell(path, _powershell_values(command, session))
        elif known is not None:
            scope = write.scope or (command, session)
            if scope not in walks:
                walks[scope] = literal_values(scope[0], cwd=scope[1], known=known)
            held = walks[scope].at(write.at or 0)
            base = held.get("PWD") or base
            path = _expand(path, held)
            if "$" in path:
                path = _from_text(path, scope[0], write.at or 0, dict(known, PWD=base))
            if write.scope and path[:1] in ("$", "`"):
                # the outer shell expands a double-quoted body, and exports reach a script
                path = _from_text(path, command, len(command), dict(known, PWD=session))
                root = re.match(r"\$\{?(\w+|[@*#])", path)
                # a positional is the caller's own argument, and so is a name the code sets from one; a name nothing
                # in the call sets is judged
                if root and (root.group(1)[0] in "0123456789@*#" or re.search(
                        r"(?:^|[\s;&|({])%s=" % re.escape(root.group(1)), scope[0][:write.at or 0])):
                    return None
        if path == "~" or path.startswith("~/"):
            path = os.path.expanduser("~").replace("\\", "/") + path[1:]
        return _governed(path, base, session, source=source)

    governed = set()
    for write in written_targets(command, tool, cwd or session):
        dest = judged(write.path, write)
        if not dest or (write.source and judged(write.source, write, source=True)):
            continue
        governed.add(dest)
    return sorted(governed)


def deny_reason(paths):
    shown = ", ".join("`%s`" % p for p in paths)
    return ("Shell write to harness file %s DENIED: agent-facing harness text is authored with the Edit or Write tool "
            "(CLAUDE.core.md §9 Writing), where the instruction_quality gate and the file's edit notes run. "
            "Make this change with Edit or Write." % shown)


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)
    tool = payload.get("tool_name")
    if tool not in ("Bash", "PowerShell"):
        sys.exit(0)
    command = (payload.get("tool_input") or {}).get("command") or ""
    paths = written_harness_paths(command, tool, payload.get("cwd") or "")
    if paths:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": deny_reason(paths),
        }}))
    sys.exit(0)


if __name__ == "__main__":
    main()
