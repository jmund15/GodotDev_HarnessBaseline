#!/usr/bin/env python3
"""
Hook: PreToolUse on Bash|PowerShell — deny a shell command that writes a governed harness file.

Rule home: `CLAUDE.core.md` §9 Writing (agent-facing harness text uses direct Edit/Write). The Write|Edit
route carries the `instruction_quality` load gate and each file's edit notes
(`harness_edit_skill_reminder.py`); a shell write skips both, so it is denied before it runs and the deny
names the Edit/Write route.

Write forms matched (extracted by `_shell_writes.written_targets`, which `sidecar_workdir_guard` shares): `>`/`>>`
redirects, `tee`, `sed -i`/`perl -i`, `dd of=`, `cp`/`mv`/`install` destinations (a destination whose source is
itself governed authors nothing), an interpreter's inline writes (heredoc, `-c`/`-e`/`-Command`), the PowerShell
cmdlets and redirects, and a script the call writes and runs. Each path is governed when
`harness_edit_skill_reminder.is_harness_file` accepts it and it resolves inside this checkout or a registered
worktree (`_checkout_root.in_checkout`, against the session's cwd): a `.claude/<doctrine>` copy elsewhere is not this
checkout's harness text.
Reads, mentions in quoted data, git operations with no redirect into a governed file and project tools that write
their own state pass.
Coverage limit: this guard decides the paths `_shell_writes` extracts by the text each spells, a glob included. A
path holding an expansion (`$`, a backtick, `%`, a leading `~user`; a row `held` because the walk reads it through a
value), computed by code at run time, or relative after a directory move whose directory
the text does not fix (`_shell_writes` reports `base` None) is not decidable from the command text, so the guard never
decides it and adds no form for it: `harness_shell_write_check.py` owns that decision, observing which governed files
the call changed and advising after the call while `instruction_quality` is not in context. An absolute path after
such a move is still placed and judged.

Class: process guard, blocking from its first commit at the owner's request (the commit quotes it).
Fail posture: a fault here reaches `pre_bash_dispatch`, which reports the lost check and lets the call run.

Wired in: pre_bash_dispatch on Bash|PowerShell|Monitor; `main()` also supports standalone use.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _checkout_root import in_checkout  # noqa: E402
from _shell_walk import resolve_path  # noqa: E402
from _shell_writes import written_targets  # noqa: E402
from harness_edit_skill_reminder import is_harness_file  # noqa: E402


def _session_root(cwd):
    """The directory the session's checkout is read from: the payload cwd, else the project directory, else the
    checkout holding this hook."""
    return cwd or os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _governed(path, base, session):
    """The resolved path when it is this checkout's governed harness text: `is_harness_file`, resolved against `base`
    and inside `session`'s checkout or a registered worktree (`_checkout_root.in_checkout`). None for an ungoverned
    path, a copy outside the checkout, a path holding an expansion the text does not settle (`$`, a backtick, `%`), or
    a relative path after a
    directory move the extractor does not fix (`base` None: the post-call check owns what the call changed)."""
    if not path:
        return None
    path = path.strip().strip("'\"")
    if path == "~" or path.startswith("~/"):
        path = os.path.expanduser("~").replace("\\", "/") + path[1:]
    if base is None:
        resolved = resolve_path("", path)
        if not (os.path.isabs(resolved) or resolved.startswith("/")):
            return None
    else:
        resolved = resolve_path(base or session, path)
    resolved = os.path.normpath(resolved).replace("\\", "/")
    if not is_harness_file(resolved) or not in_checkout(resolved, session):
        return None
    return resolved


def written_harness_paths(command, tool, cwd=""):
    """The governed harness paths this command writes, by the forms `_shell_writes` lists."""
    session = _session_root(cwd)
    governed = set()
    for write in written_targets(command, tool, cwd or session):
        if write.held:
            continue  # a path read through a held value is the post-call check's (coverage limit above)
        dest = _governed(write.path, write.base, session)
        if not dest or (write.source and _governed(write.source, write.base, session)):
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
