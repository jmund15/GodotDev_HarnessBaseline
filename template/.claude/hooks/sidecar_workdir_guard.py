#!/usr/bin/env python3
"""PreToolUse guard (class: floor) keeping a sidecar child that runs in a linked worktree out of the main checkout.

Usage: sidecar_workdir_guard.py <workdir> <main-checkout> [<spill-dir>] [<brief>] [<declared-writes-json>]
Denies Write, Edit and NotebookEdit whose resolved path is inside the main checkout and outside the child's
workdir and the brief's declared writeSet, and a Bash command with a clear write there: any form `_shell_writes` extracts (a redirect, tee, a
cp/mv/install destination, dd of=, a sed -i or perl -i file, an interpreter's inline write), a mutating
`git -C <main>`, or a python call that deletes a main-checkout path, literal or bound to a name (`_shell_writes`
`deleted_targets`: os remove, unlink, rmdir, removedirs, a rename's or replace's source; shutil move's source and
rmtree; Path unlink, rmdir, a rename's or replace's source).
The spill dir (where the launcher's -R/-P files and the job's `<label>.md` report live), each path the
brief's `task` block writeSet names, each path the job itself declares it writes (its jobs-file `outFile` and
`writes`, handed on argv 5 as a JSON list), and any path outside the main checkout stay allowed. A declared
path resolves against the workdir and the main checkout, and a glob allows the directory before its first
wildcard segment. A brief that is absent, unreadable or declares no writeSet, and a job that declares no
writes, add nothing. The brief itself is never writable,
wherever it sits (spill dir, workdir, a declared dir, outside the checkout): the guard re-reads its writeSet on
every call, so a child that could edit it would widen its own allowance. A job whose workdir is the main checkout is unaffected.
A Bash target it cannot resolve statically (variable, substitution, glob) is allowed.
Every fault of the guard denies: a payload it cannot parse, a crash, a run past DEADLINE_S. The client runs the call
of a hook it cancels, so the deadline sits under the armed row's timeout. A guard that never starts or does not parse
is denied by that row's command (`scripts/lib/launch_settings.py`).
Armed by lib/sidecar_common.sh as its own launcher row, never from a plugin registration; rule home: reference/sidecar_dispatch.md.
Channel: exit 2 + stderr.
"""
import faulthandler
import json
import os
import posixpath
import re
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _git_commit import alias_expansion, config_env
from _git_options import leading
from _shell_walk import resolve_cd
from _shell_writes import deleted_targets, segment_states, written_targets
from _win_path import drive_path

# Above the longest run the client ever cancelled here (112 s, on a loaded machine), below the armed row's timeout.
DEADLINE_S = 120
WRITE_TOOLS = ("Write", "Edit", "NotebookEdit")
PATH_FIELDS = ("file_path", "notebook_path")
GIT_WRITES = {"add", "rm", "mv", "commit", "reset", "checkout", "restore", "stash", "apply", "merge", "rebase",
              "cherry-pick", "revert", "am", "clean", "switch", "pull", "tag", "branch", "update-index"}
_UNRESOLVED = re.compile(r"[$`*?\[\]{}()~]")


BRIEF_DENY = ("Denied: %s is this job's brief, whose writeSet this guard enforces; a job never edits it "
              "(reference/sidecar_dispatch.md, worktree jobs). Write your output under the job's workdir or spill dir.\n")


def parts(p, base=""):
    p = drive_path(p.replace("\\", "/"))
    if base and not (p.startswith("/") or (len(p) > 1 and p[1] == ":")):
        p = drive_path(base.replace("\\", "/")) + "/" + p
    return tuple(x for x in posixpath.normpath(p.lower()).split("/") if x)


def inside(path, root):
    return bool(root) and path[:len(root)] == root


def _git_target(words, base=""):
    """The repository (the last `-C` value) of a git write over `words`, else None: the subcommand is read past every
    global option by `_git_options.leading`, the one reader of where a git call's subcommand starts, and as git runs
    it (`_git_commit.alias_expansion`, over the repository `-C` names and the call's own `-c` settings)."""
    if not words or posixpath.basename(words[0]) != "git":
        return None
    found, at = leading(words[1:])
    where = next((g.value for g in reversed(found) if g.name == "-C" and g.value is not None), None)
    if where is None or 1 + at >= len(words):
        return None
    sub = words[1 + at]
    if sub not in GIT_WRITES and not _UNRESOLVED.search(where):
        sub = alias_expansion(sub, resolve_cd(base, where), config_env(found))[0]
    return where if sub in GIT_WRITES else None


def declared_paths(entries, bases):
    """The path prefixes a list of declared paths names, each resolved against every base; a glob allows the
    directory before its first wildcard segment."""
    roots = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            continue
        for base in bases:
            segs = parts(entry, base)
            cut = next((i for i, seg in enumerate(segs) if re.search(r"[*?\[]", seg)), len(segs))
            if cut:
                roots.append(segs[:cut])
    return tuple(roots)


def declared_roots(brief, work):
    """The path prefixes the brief's `task` block writeSet names; () when it names none or cannot be read."""
    if not brief:
        return ()
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    try:
        from dispatch_result import task_block
        with open(brief, encoding="utf-8") as fh:
            task = task_block(fh.read()) or {}
    except (OSError, ValueError, ImportError):
        return ()
    return declared_paths(task.get("writeSet") or [], (work,))


def declared_writes(raw, work, main_root):
    """The path prefixes the job's own declared writes name: its `outFile` and `writes`, handed on argv as JSON. A
    relative path resolves against the workdir and the main checkout, either of which is the cwd the caller meant.
    Returns () when the job declares none or the value cannot be parsed."""
    try:
        entries = json.loads(raw) if raw else []
    except ValueError:
        return ()
    return declared_paths(entries, (work, main_root)) if isinstance(entries, list) else ()


def allowed(path, work, spill, declared):
    return inside(path, work) or inside(path, spill) or any(inside(path, root) for root in declared)


def bash_violation(command, cwd, work, main_root, spill, declared=(), brief=()):
    """`(path, "brief" | "main")` for the first clear write to the brief or into the main checkout, else None."""
    def bad(path, base):
        if not path or _UNRESOLVED.search(path) or path.startswith("/dev/"):
            return None
        p = parts(resolve_cd(base, path))
        if brief and p == brief:
            return path, "brief"
        return (path, "main") if inside(p, main_root) and not allowed(p, work, spill, declared) else None

    for write in written_targets(command, "Bash", cwd) + deleted_targets(command, cwd):
        hit = bad(write.path, write.base)
        if hit:
            return hit
    for base, _segment, words in segment_states(command, cwd):
        targets = []
        where = _git_target(words, base)
        if where:
            targets.append(where)
        for target in targets:
            hit = bad(target, base)
            if hit:
                return hit
    return None


def main():
    if len(sys.argv) < 3:
        sys.stderr.write("sidecar_workdir_guard: needs <workdir> <main-checkout>; denied.\n")
        return 2
    work, main_root = parts(sys.argv[1]), parts(sys.argv[2])
    spill = parts(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else ()
    if work == main_root:
        return 0
    brief_path = sys.argv[4] if len(sys.argv) > 4 else ""
    declared = declared_roots(brief_path, sys.argv[1]) + declared_writes(
        sys.argv[5] if len(sys.argv) > 5 else "", sys.argv[1], sys.argv[2])
    brief = parts(brief_path, sys.argv[1]) if brief_path else ()
    try:
        data = json.loads(sys.stdin.read())
        tool_input = data.get("tool_input") or {}
    except (ValueError, AttributeError):
        sys.stderr.write("sidecar_workdir_guard: unreadable payload; denied.\n")
        return 2
    if data.get("tool_name") == "Bash":
        cmd = tool_input.get("command")
        hit = bash_violation(cmd, data.get("cwd") or sys.argv[1], work, main_root, spill, declared, brief) if isinstance(cmd, str) else None
        if hit and hit[1] == "brief":
            sys.stderr.write(BRIEF_DENY % hit[0])
            return 2
        if hit:
            hit = hit[0]
            sys.stderr.write(
                "Denied: this command writes %s in the main checkout, outside this job's workdir %s "
                "(reference/sidecar_dispatch.md, worktree jobs). Write under %s instead.\n"
                % (hit, sys.argv[1], sys.argv[1]))
            return 2
        return 0
    if data.get("tool_name") not in WRITE_TOOLS:
        return 0
    for field in PATH_FIELDS:
        raw = tool_input.get(field)
        if not isinstance(raw, str) or not raw:
            continue
        path = parts(raw, data.get("cwd") or sys.argv[1])
        if brief and path == brief:
            sys.stderr.write(BRIEF_DENY % raw)
            return 2
        if inside(path, main_root) and not allowed(path, work, spill, declared):
            sys.stderr.write(
                "Denied: %s is in the main checkout, outside this job's workdir %s "
                "(reference/sidecar_dispatch.md, worktree jobs). Write the file under %s instead.\n"
                % (raw, sys.argv[1], sys.argv[1]))
            return 2
    return 0


def run():
    """`main` under the deadline, every fault a deny. At the deadline the watchdog thread dumps the stack and exits 1,
    which the armed command turns into a deny; it needs no interpreter lock, so a stuck match cannot hold it off."""
    faulthandler.dump_traceback_later(DEADLINE_S, exit=True)
    try:
        return main()
    except BaseException as exc:  # noqa: BLE001 - a floor guard denies on its own failure
        traceback.print_exc()
        sys.stderr.write("Denied: sidecar_workdir_guard failed (%s), so this call was not judged. Re-issue it; if it "
                         "repeats, stop and report it.\n" % type(exc).__name__)
        return 2
    finally:
        faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    sys.exit(run())
