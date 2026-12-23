#!/usr/bin/env python3
"""PreToolUse guard (class: floor) keeping a job that runs in a linked worktree from editing the main checkout.

Usage: sidecar_workdir_guard.py <workdir> <main-checkout> [ignored...]
Denies a Write, Edit or NotebookEdit of a path, and a shell call that moves (`cd`) into a folder, inside the main
checkout, outside the job's workdir, and either under `.claude/worktrees/` (another job's) or not ignored by git
(`git check-ignore`). An ignored path (scratch, a report, a spill file) passes, and so does every call of a job whose
workdir is the main checkout. A shell call that names a main path without moving there passes, because reading main is
a job's right and `git -C` does it. A fault denies. Armed by `scripts/lib/launch_settings.py` as the launcher's
own row; rule home: reference/sidecar_dispatch.md. Channel: exit 2 + stderr.
"""
import json
import os
import subprocess
import sys

import _shell_place

WRITE_TOOLS = ("Write", "Edit", "NotebookEdit")
PATH_FIELDS = ("file_path", "notebook_path")
DENY = ("Denied: %s is in the main checkout %s, outside this job's workdir %s, and is not ignored scratch "
        "(reference/sidecar_dispatch.md, worktree jobs). ")
NEXT = {"Bash": "Run it in your workdir, and read main's copy with `git -C <main checkout>`.\n"}
NEXT_WRITE = "Write it in your workdir; main moves through the land.\n"


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def ignored(path, main):
    done = subprocess.run(["git", "-C", main, "check-ignore", "-q", "--", path], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=30)
    return done.returncode == 0


def _targets(payload, cwd):
    """The path a write names, or each folder a shell call moves into."""
    tool_input = payload.get("tool_input") or {}
    if payload.get("tool_name") == "Bash":
        # The last `:` reads where a closing `cd` leaves the shell, which is where the next call starts.
        return [at.here for at in _shell_place.places((tool_input.get("command") or "") + "\n:", cwd) if at.here != cwd]
    if payload.get("tool_name") not in WRITE_TOOLS:
        return []
    return [tool_input[field] for field in PATH_FIELDS if isinstance(tool_input.get(field), str) and tool_input[field]]


def violation(payload, workdir, main):
    """The deny text for `payload`, or None."""
    if not workdir or not main or _norm(workdir) == _norm(main):
        return None
    cwd = payload.get("cwd") or workdir
    for raw in _targets(payload, cwd):
        path = os.path.join(cwd, raw)
        if _inside(_norm(path), _norm(workdir)) or not _inside(_norm(path), _norm(main)):
            continue
        if _inside(_norm(path), _norm(os.path.join(main, ".claude", "worktrees"))) \
                or not ignored(os.path.abspath(path), main):
            return DENY % (raw, main, workdir) + NEXT.get(payload.get("tool_name"), NEXT_WRITE)
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        why = violation(payload if isinstance(payload, dict) else {}, *(list(argv[:2]) + ["", ""])[:2])
    except Exception as exc:  # noqa: BLE001 - a floor guard: a fault denies
        why = "Denied: sidecar_workdir_guard failed (%s: %s), so this call was not judged. Re-issue it; if it repeats, " \
              "stop and report it.\n" % (type(exc).__name__, exc)
    if why:
        sys.stderr.write(why)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
