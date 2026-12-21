#!/usr/bin/env python3
"""PreToolUse guard (class: floor) keeping a sidecar child that runs in a linked worktree out of the main checkout.

Usage: sidecar_workdir_guard.py <workdir> <main-checkout> [<spill-dir>] [<brief>] [<declared-writes-json>]
Denies Write, Edit and NotebookEdit whose resolved path is inside the main checkout and outside the child's
workdir and the brief's declared writeSet, and a Bash command with a clear write there: any form `_shell_writes` extracts (a redirect, tee, a
cp/mv/install destination, dd of=, a sed -i or perl -i file, an interpreter's inline write), a mutating git call
whose repository or work tree is the main checkout, or a python call that deletes a main-checkout path, literal or
bound to a name (`_shell_writes` `deleted_targets`: os remove, unlink, rmdir, removedirs, a rename's or replace's
source; shutil move's source and rmtree; Path unlink, rmdir, a rename's or replace's source), in the command or in
any code it holds (`_shell_code`, the one production both readers consume: `eval`, `bash -c`, a substitution, stdin or
a pipe a shell reads, a Python launch, the code a git call runs (`_git_options.code`: `rebase -x`, `bisect run`,
`submodule foreach`, a `-c` alias or editor, an exported editor or ssh command, an `ext::` URL, ...), and a script, hook
or configuration file the command wrote before a program runs or reads it; a body git runs elsewhere than the directory
the text fixes places a relative target nowhere). Every git call is read by `_git_commit.git_invocations`, the one reader of
a git call: its directory (the shell's, every `cd`, a wrapper's directory option, `-C`), the subcommand git runs
after alias expansion, and the environment it runs with (`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` from a prefix
assignment, an export, a wrapper's `NAME=value` word, `--git-dir`, `--work-tree`); this guard keeps only which of the
places a call writes it guards (`GUARDED`: the work tree, the index and the refs) and where a write may land.
`_git_options.form` is the one owner of what a call writes: the places for its subcommand and form, and the files it
names. A subcommand it does not list, or the text does not fix, writes every place; a list or dry-run form writes none.
A command whose places are none of `GUARDED` (`fetch`, `push`, `config`, `gc`, `worktree list`) may run in the main
checkout, and a file a call writes is judged at the path it lands at.
The spill dir (where the launcher's -R/-P files and the job's `<label>.md` report live), each path the
brief's `task` block writeSet names, each path the job itself declares it writes (its jobs-file `outFile` and
`writes`, handed on argv 5 as a JSON list), and any path outside the main checkout stay allowed. A declared
path resolves against the workdir and the main checkout, and a glob allows the directory before its first
wildcard segment. A brief that is absent, unreadable or declares no writeSet, and a job that declares no
writes, add nothing. The brief itself is never writable,
wherever it sits (spill dir, workdir, a declared dir, outside the checkout): the guard re-reads its writeSet on
every call, so a child that could edit it would widen its own allowance. A job whose workdir is the main checkout is unaffected.
A Bash target is read as bash passes it, through the values the walk holds (`D=<dir>; echo x > $D/f` writes
`<dir>/f`); a target the walk does not hold (an unset or computed variable, a substitution, a glob) is allowed. A
relative target after a
directory move whose directory the text does not fix (`cd`, `pushd`, `popd`, `eval`, `source`; `_shell_writes`
reports `base` None) is denied: it may land in the main checkout, and the floor keeps the loss out; an absolute
target after such a move is still placed.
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
from _git_commit import git_invocations
from _git_options import form
from _shell_walk import _UNPROVABLE, resolve_cd, resolve_path
from _shell_writes import deleted_targets, written_targets
from _win_path import drive_path

# Above the longest run the client ever cancelled here (112 s, on a loaded machine), below the armed row's timeout.
DEADLINE_S = 120
WRITE_TOOLS = ("Write", "Edit", "NotebookEdit")
PATH_FIELDS = ("file_path", "notebook_path")
# The places a call writes (`_git_options.form`) that a job must not change in the main checkout.
GUARDED = frozenset(("tree", "index", "refs"))
_UNRESOLVED = re.compile(r"[$`*?\[\]{}()~]")
# The targets `bad` reads as an unknown base, each with the deny's one next step: a git call's repository that no
# directory or literal fixes (a literal `-C` fixes it), and the repository code the walk cannot read may export before
# the call (a literal `-C` does not: that code may set `GIT_DIR`, so the call runs with none of it first). Each path
# is what its deny names.
_UNKNOWN_TARGET = ("the repository of a git call", None)
_EXPORTED_TARGET = ("the repository of a git call after code the guard cannot read", None)


# The deny for each unknown target (`bash_violation`'s "unknown"), by the path it names; None is a relative write.
_WHERE = ("may land in the main checkout or the job's brief, outside this job's workdir {work} "
          "(reference/sidecar_dispatch.md, worktree jobs). ")
UNKNOWN_DENY = {
    None: "Denied: this command writes {path} after a directory change its text does not fix, so the write " + _WHERE
          + "Write it under an absolute path in {work}.\n",
    _UNKNOWN_TARGET[0]: "Denied: this command writes {path} from a directory its text does not fix, so the write "
                        + _WHERE + "Name the repository with `git -C <absolute path in {work}>`.\n",
    _EXPORTED_TARGET[0]: "Denied: this command writes {path}, and code before it that the guard cannot read (`source`, "
                         "a function call, `eval` of a value) may export any `GIT_DIR` or `GIT_WORK_TREE`, so the "
                         "write " + _WHERE + "Run the git call as its own command, with none of that code before it.\n",
}

BRIEF_DENY = ("Denied: %s is this job's brief, whose writeSet this guard enforces; a job never edits it "
              "(reference/sidecar_dispatch.md, worktree jobs). Write your output under the job's workdir or spill dir.\n")


def parts(p, base=""):
    p = drive_path(p.replace("\\", "/"))
    if base and not (p.startswith("/") or (len(p) > 1 and p[1] == ":")):
        p = drive_path(base.replace("\\", "/")) + "/" + p
    return tuple(x for x in posixpath.normpath(p.lower()).split("/") if x)


def inside(path, root):
    return bool(root) and path[:len(root)] == root


def _git_targets(call):
    """The targets of the git call `call` (`_git_commit.git_invocations`) as `[(path, path_base)]` for `bad`, or None when
    it writes nothing here: a form that writes none of the `GUARDED` places and names no file (`_git_options.form`: a
    subcommand's row reduced to the form the call takes; an unlisted or unread subcommand writes every place). The
    repository comes from that one reader: the call's directory (the shell's, every `cd`, a wrapper's directory option,
    `-C`) and the environment it runs with (`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` from a prefix assignment, an
    export or `--git-dir`/`--work-tree`). A call behind `env`, `sudo` or `xargs` is read as the wrapper placed it
    (`unwrapped`). A directory the shell does not fix (`opaque` "cwd") is `_UNKNOWN_TARGET`. For a form that writes a
    guarded place, the call's directory is a target whenever `GIT_DIR` or `GIT_WORK_TREE` is unset: its path when
    fixed, the unknown target when unknown, and none after a `-C` or wrapper directory operand that is not a literal
    path (`opaque` "chdir"). Each of `GIT_DIR` and `GIT_WORK_TREE` set to a literal path is a target (a relative one from
    the call's directory, where git reads it), and one whose own words are a variable names none, which `bad` leaves
    allowed; one the paths to the call disagree on is a target at
    each literal a path passes, the call's directory where a path passes none (`git_env_maybe`), and the unknown target
    where code the walk cannot read ran first. A form that writes the index also writes the file `GIT_INDEX_FILE`
    names, a target read the same way. Each file the form names is a target too: an absolute path as it is, a relative
    one from the call's directory, and the call's directory itself where the form writes into it; a file the words
    leave unnamed (an unread word) is none, and so is a path the form removes (a delete, which the delete floor judges)."""
    while call.opaque == "wrapper" and call.unwrapped is not None:
        call = call.unwrapped
    made = form(call.sub, call.rest, unread=_UNPROVABLE)
    guarded = bool(made.kinds & GUARDED)
    if not guarded and not made.files:
        return None
    if call.cwd is not None:
        here = [(call.cwd, "")]
    else:
        here = [] if call.opaque == "chdir" else [_UNKNOWN_TARGET]

    def place(value):
        """A repository-selecting value: a path from the directory the call runs in, where git reads it."""
        if os.path.isabs(value) or value.startswith("/"):
            return [(value, "")]
        if call.cwd is not None:
            return [(value, call.cwd)]
        return [] if call.opaque == "chdir" else [_UNKNOWN_TARGET]

    def file_target(file):
        return here if file.at is None else place(file.path)

    files = [target for file in made.files if not file.removed for target in file_target(file)]
    if not guarded:
        return files

    def named(name):
        value = call.git_env.get(name)
        if value is None:
            return None
        if value == _UNPROVABLE and name in call.git_env_maybe:
            paths = call.git_env_maybe[name]
            if paths is None:
                return [_EXPORTED_TARGET]  # code the walk cannot read ran first: any repository may be exported
            return [target for each in paths
                    for target in (here if each is None else [] if each == _UNPROVABLE else place(each))]
        if value == _UNPROVABLE or _UNRESOLVED.search(value):
            return []
        return place(value)

    git_dir, work_tree = named("GIT_DIR"), named("GIT_WORK_TREE")
    targets = here if git_dir is None else git_dir
    if work_tree is not None:
        targets = targets + work_tree
    elif git_dir is not None:
        targets = targets + here
    if "index" in made.kinds:
        targets = targets + (named("GIT_INDEX_FILE") or [])
    return targets + files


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
    """`(path, "brief" | "main" | "unknown")` for the first clear write to the brief or into the main checkout, else
    None. `"unknown"` is a relative target after a directory move whose directory the text does not fix (`base`
    None), or a git call's repository after code the walk cannot read: it may land in the main checkout, so the floor
    keeps it out."""
    def bad(path, base):
        if not path or _UNRESOLVED.search(path) or path.startswith("/dev/"):
            return None
        if base is None:
            resolved = resolve_path("", path)
            if not (os.path.isabs(resolved) or resolved.startswith("/")):
                return path, "unknown"
            p = parts(resolved)
        else:
            p = parts(resolve_cd(base, path))
        if brief and p == brief:
            return path, "brief"
        return (path, "main") if inside(p, main_root) and not allowed(p, work, spill, declared) else None

    for write in written_targets(command, "Bash", cwd) + deleted_targets(command, cwd):
        hit = bad(write.path, write.base)
        if hit:
            return hit
    for call in git_invocations(command, cwd):
        hit = next((found for found in (bad(path, path_base) for path, path_base in _git_targets(call) or ()) if found),
                   None)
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
        if hit and hit[1] == "unknown":
            sys.stderr.write(UNKNOWN_DENY.get(hit[0], UNKNOWN_DENY[None]).format(path=hit[0], work=sys.argv[1]))
            return 2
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
