"""
Library (not a hook): the one rule for which invocations publish the index and which paths a commit
AUTHORS.

A merge / cherry-pick / revert re-commits content that was judged where it was committed on its own
ref; only a conflict resolution or an edit differs from BOTH sides, so only those paths are this
commit's own. A path absent from both the index and the incoming head is a deletion that head made.
Every invocation that commits the index (`--continue` included) is judged, not only `git commit`.

    authored_paths(paths, cwd, git_env=None) -> list   the subset of `paths` this commit authors
    publishes_index(sub, rest)              -> bool    whether the invocation commits the index
    writes_index(args)                      -> bool    whether a git invocation changes the index or HEAD
    writes_git_state(sub, rest)             -> bool    whether it may change the index, a ref, the configuration or
                                                       a tracked file (the floor's same-call rule counts these); both
                                                       read what the call writes from `_git_options.form`
    incoming_heads(cwd, git_env=None)       -> list    the ref holding the incoming side, or []
    stage_record_path(index) -> Path, stage_record_base(record) -> str|None
                                            the record `tools/index_commit.py stage` writes beside a private
                                            index, and the HEAD it was staged over (None when unreadable)

`hooks/prototype_containment_guard.py`, `hooks/tres_nullstrip_guard.py` and `hooks/tres_script_strip_guard.py` read
`publication(...).authored(...)` for what a merge authored.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

_HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
if _HOOKS_DIR not in sys.path:
    sys.path.insert(0, _HOOKS_DIR)

from functools import cached_property

from _git_commit import (commit_source, incoming_paths, index_sourced_paths,
                         resolve_index, run_git, staged_paths)  # noqa: E402
from _git_run import run as git_run  # noqa: E402

__all__ = ["authored_paths", "publishes_index", "writes_index", "writes_git_state",
           "incoming_heads", "publication"]


class Publication:
    def __init__(self, sub, rest, cwd, git_env):
        self.publishes = publishes_index(sub, rest)
        self.sub, self.rest, self.cwd, self.git_env = sub, rest, cwd, git_env

    @cached_property
    def target(self):
        if self.cwd is None:
            return None, "unresolved repository"
        return resolve_index(self.git_env, self.cwd)

    @cached_property
    def selection(self):
        env, failed = self.target
        if failed:
            return None, failed
        if self.publishes:
            return staged_paths(self.rest, self.cwd, env)
        return incoming_paths(self.sub, self.rest, self.cwd, env)

    @cached_property
    def mode(self):
        env, failed = self.target
        if not self.publishes or failed:
            return "unknown"
        return commit_source(self.rest, self.cwd, env) or "unknown"

    @cached_property
    def sources(self):
        paths, _ = self.selection
        if paths is None:
            return {}
        env, _ = self.target
        indexed = index_sourced_paths(self.rest, self.cwd, env, paths) if self.publishes else None
        return {p: "unknown" if indexed is None else "index" if p.replace("\\", "/") in indexed else "worktree"
                for p in paths}

    def authored(self, paths):
        return authored_paths(paths, self.cwd, self.git_env)


STAGE_RECORD_SUFFIX = ".paths.json"


def stage_record_path(index):
    return Path(str(index) + STAGE_RECORD_SUFFIX)


def stage_record_base(record):
    try:
        base = json.loads(Path(record).read_text(encoding="utf-8")).get("base_head")
    except (OSError, ValueError, AttributeError):
        return None
    return base if isinstance(base, str) else None


def publication(sub, rest, cwd, git_env=None):
    return Publication(sub, rest, cwd, git_env)

# The `--continue` that finishes a stopped merge / cherry-pick / revert / rebase runs `git commit` itself;
# am's `--continue` and `--resolved` (or `-r`) commit the resolved patch the same way.
_CONTINUE_FLAGS = {"merge": ("--continue",), "cherry-pick": ("--continue",), "revert": ("--continue",),
                   "rebase": ("--continue",), "am": ("--continue", "--resolved", "-r")}

# The ref holding the incoming side of each operation: `git rev-parse <HEAD>:<path>` reads the
# version that ref already committed. One exists only while its operation is mid-flight.
_INCOMING_HEADS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")


def publishes_index(sub, rest):
    """True when this invocation publishes the index: `git commit`, or the continue form that closes a
    merge / cherry-pick / revert / rebase / am. A bare `merge`/`cherry-pick`/`revert`/`rebase`
    re-commits content judged on its own ref, or stops at a conflict for one of the forms above to finish."""
    return sub == "commit" or any(a in _CONTINUE_FLAGS.get(sub, ()) for a in rest)


# What a call writes is `_git_options.form`'s, the one reader of it: a subcommand's row (`WRITES`) reduced to the form the
# call takes (a list, dry-run or index-only form of one writes less).
def writes_index(args):
    """True when `git <args>` changes the index or HEAD, so a commit later in the same command would be judged by every
    commit guard against an index the command has not yet written: the forms the owner says write the index, but
    `commit`, which every commit guard judges itself."""
    from _git_options import form
    from _shell_walk import _UNPROVABLE
    return bool(args) and args[0] != "commit" and "index" in form(args[0], args[1:], unread=_UNPROVABLE).kinds


def writes_git_state(sub, rest):
    """True when `git <sub> <rest>` may change the index, a ref, the configuration or a tracked file: the owner's form
    (`_git_options.form`) writes a place but `files`. A word the shell does not hold is `_shell_walk._UNPROVABLE`; an
    unread or unknown subcommand writes."""
    from _git_options import form
    from _shell_walk import _UNPROVABLE
    if not sub or sub == _UNPROVABLE:
        return True
    return bool(form(sub, rest, unread=_UNPROVABLE).kinds - {"files"})


def _blobs(refs, paths, cwd, git_env):
    """One `git cat-file --batch-check` read of every (ref, path) pair: {(ref, path): blob id, or
    None when the ref or the path is absent}. None instead of a dict when the read fails."""
    pairs = [(ref, path) for path in paths for ref in refs]
    stdin = "".join("%s:%s\n" % pair for pair in pairs).encode("utf-8")
    try:
        result = git_run(["cat-file", "--batch-check"], cwd=cwd, input=stdin, timeout=60, env=git_env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = result.stdout.decode("utf-8", errors="replace").split("\n")
    if result.returncode != 0 or len(lines) < len(pairs):
        return None
    return {pair: None if line.endswith((" missing", " ambiguous")) else line.split(" ", 1)[0]
            for pair, line in zip(pairs, lines)}


def incoming_heads(cwd, git_env=None):
    """The refs holding the incoming side of the operation in progress -- `MERGE_HEAD`,
    `CHERRY_PICK_HEAD`, `REVERT_HEAD` -- or [] when none is. At most one exists at a time."""
    return [head for head in _INCOMING_HEADS
            if run_git(["rev-parse", "-q", "--verify", head], cwd, git_env) is not None]


def authored_paths(paths, cwd, git_env=None):
    """The members of `paths` this commit authors: staged content differing from BOTH sides, i.e. a
    conflict resolution or an edit made during the merge / cherry-pick / revert. A path equal to
    HEAD's or the incoming ref's version -- and a path absent from both the index and that ref (a
    deletion the incoming side made) -- arrived from a ref where it was already judged. Resolving a
    conflict to the incoming side therefore counts as authored nothing. Without an operation in
    progress every path is this commit's own, so an ordinary commit is judged exactly as before."""
    paths = list(paths)
    if not paths:
        return paths
    heads = incoming_heads(cwd, git_env)
    if not heads:
        return paths
    blobs = _blobs(["", "HEAD"] + heads, paths, cwd, git_env)
    if blobs is None:
        return paths
    return [norm for norm in paths
            if blobs[("", norm)] != blobs[("HEAD", norm)]
            and all(blobs[("", norm)] != blobs[(head, norm)] for head in heads)]

