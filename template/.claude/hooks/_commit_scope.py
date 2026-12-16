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
                                                       a tracked file (the floor's same-call rule counts these)
    incoming_heads(cwd, git_env=None)       -> list    the ref holding the incoming side, or []
    merge_authored(rest, cwd, git_env=None) -> set|None  same, for a guard that scans the whole tree
    stage_record_path(index) -> Path, stage_record_base(record) -> str|None
                                            the record `tools/index_commit.py stage` writes beside a private
                                            index, and the HEAD it was staged over (None when unreadable)

`hooks/dangerous_shell_guard.py` reads this for what a merge authored.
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

__all__ = ["authored_paths", "publishes_index", "writes_index", "writes_git_state", "merge_authored",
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

    @cached_property
    def foreign_repo_env(self):
        local = run_git(["rev-parse", "--local-env-vars"], self.cwd, self.git_env)
        if local is None:
            return None
        return dict(self.git_env or {}, **dict.fromkeys([*local.split(), "GIT_WORK_TREE"]))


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


# Subcommands that change the index or HEAD a later commit publishes against. `stash list|show` and a
# plain `apply` (worktree only) read or touch nothing a commit publishes.
_INDEX_WRITERS = {"add", "stage", "rm", "mv", "reset", "restore", "update-index", "read-tree", "checkout",
                  "switch", "stash", "merge", "cherry-pick", "revert", "pull", "rebase", "am", "apply"}


def writes_index(args):
    """True when `git <args>` changes the index or HEAD, so a commit later in the same command would be
    judged by every commit guard against an index the command has not yet written."""
    if not args or args[0] not in _INDEX_WRITERS:
        return False
    if args[0] == "stash":
        return not (len(args) > 1 and args[1] in ("list", "show"))
    if args[0] == "apply":
        return any(a in ("--cached", "--index", "-3", "--3way") for a in args[1:])
    return True


# The git subcommands that change no index, ref, configuration or tracked file. `init` makes a repository or leaves
# one as it is; the floor reads a repository the call creates on its own (`dangerous_shell_guard.git_verdict`).
_READS = frozenset((
    "status", "log", "show", "diff", "rev-parse", "ls-files", "ls-tree", "cat-file", "rev-list", "describe",
    "shortlog", "blame", "grep", "for-each-ref", "show-ref", "merge-base", "name-rev", "check-ignore", "check-attr",
    "check-ref-format", "var", "version", "help", "ls-remote", "count-objects", "cherry", "range-diff", "diff-tree",
    "diff-files", "diff-index", "whatchanged", "show-branch", "verify-commit", "verify-tag", "fsck", "archive",
    "format-patch", "patch-id", "init"))
# The first words that keep a subcommand in its list or show form; no word at all lists too, except for a bare
# `git stash`, which is `git stash push`.
_LISTS = {"stash": ("list", "show"), "worktree": ("list",), "reflog": ("show", "exists"), "notes": ("list", "show"),
          "submodule": ("status", "summary"), "sparse-checkout": ("list",),
          "remote": ("show", "get-url", "-v", "--verbose")}
# The option keys (`_shell_lex.options`: a long name, or the short letter git spells it with) of each subcommand's dry
# run. `-n` is a dry run only where git means it so: `commit -n` skips the hooks and `fetch -n` fetches no tags.
_DRY_RUNS = {"add": {"n", "dry-run"}, "rm": {"n", "dry-run"}, "mv": {"n", "dry-run"}, "clean": {"n", "dry-run"},
             "push": {"n", "dry-run"}, "fetch": {"dry-run"}, "commit": {"dry-run"}}
# `git branch`'s options that write a branch, and the ones that put it in list mode.
_BRANCH_WRITES = frozenset(("d", "D", "delete", "m", "M", "move", "c", "C", "copy", "f", "force", "u",
                            "set-upstream-to", "unset-upstream", "edit-description", "track", "no-track"))
_BRANCH_LISTS = frozenset(("l", "list", "a", "all", "r", "remotes", "contains", "no-contains", "merged", "no-merged",
                           "points-at", "show-current"))
# `git tag`'s options that put it in list mode (`--sort` and `--format` do not: `git tag --sort=x v1` creates v1), and
# the ones that create, sign or delete a tag.
_TAG_LISTERS = frozenset(("l", "n", "contains", "no-contains", "points-at", "merged", "no-merged"))
_TAG_MAKERS = frozenset(("a", "s", "u", "f", "m", "F", "e", "d", "cleanup", "trailer", "create-reflog"))
_APPLY_READS = frozenset(("check", "stat", "numstat", "summary"))


def writes_git_state(sub, rest):
    """True when `git <sub> <rest>` may change the index, a ref, the configuration or a tracked file: everything but
    a read subcommand, the list or show form of one that can write, and a dry run. A word the shell does not hold is
    `_shell_walk._UNPROVABLE`; an unread or unknown subcommand writes."""
    from _git_options import GIT_OPTIONS
    from _shell_lex import options
    from _shell_walk import _UNPROVABLE
    rest = list(rest)
    if not sub or sub == _UNPROVABLE:
        return True
    if sub in _READS:
        return False
    if sub in _LISTS:
        return rest[0] not in _LISTS[sub] if rest else sub == "stash"
    if sub == "hash-object":
        return "-w" in rest or _UNPROVABLE in rest
    if sub == "symbolic-ref":
        return len([word for word in rest if not word.startswith("-")]) != 1 or bool({"-d", "--delete"} & set(rest))
    if sub == "config":
        from _shell_writes import git_config_form
        return bool(git_config_form(rest, _UNPROVABLE)[1])
    flags = options(rest, *GIT_OPTIONS[sub]) if sub in GIT_OPTIONS else None
    if sub == "add":
        return not {"-n", "--dry-run"} & set(rest)
    if flags is None:
        return True
    if flags.flags & _DRY_RUNS.get(sub, set()):
        return False
    if sub == "branch":
        return bool(flags.flags & _BRANCH_WRITES) or (bool(flags.operands) and not flags.flags & _BRANCH_LISTS)
    if sub == "tag":
        if not flags.flags & _TAG_MAKERS and flags.flags & (_TAG_LISTERS | {"v"}):
            return False
        return bool(flags.operands)
    if sub == "apply":
        return not flags.flags & _APPLY_READS or "apply" in flags.flags
    return True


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


def merge_authored(rest, cwd, git_env=None):
    """The paths a commit closing a merge, cherry-pick or revert authors, or None when none of the
    three is in progress.

    A guard whose scan is the whole tree, not a caller-supplied path list, asks this instead of
    `authored_paths`: None means "judge everything", so an ordinary commit is judged exactly as
    before, and a set means "only these paths". The set is bounded by the index -- only staged
    content can be authored -- so the per-path blob reads stay small on a large tree. An unreadable
    index returns None too: narrowing on a failed read would drop every finding, which reads as an
    allow."""
    if not incoming_heads(cwd, git_env):
        return None
    paths, _failed = staged_paths(rest, cwd, git_env)
    if paths is None:
        return None
    return set(authored_paths(paths, cwd, git_env))
