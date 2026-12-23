"""
Library (not a hook): the git calls a shell command makes, read from tokens, and the git reads every commit judge
shares. Git's commit-msg hook (`pre_bash_dispatch.commit_time`) is where commits are judged, on the index git writes.

    git_invocations(command, cwd)       -> [CommitInvocation]  every git call: its subcommand, the words after it, the
                                        directory it runs in (`_shell_place`, then each literal `-C`) and its
                                        `NAME=value` prefix with `--git-dir`/`--work-tree` as GIT_DIR/GIT_WORK_TREE
    commit_invocations(command, cwd)    -> [CommitInvocation]  the calls among them that publish the index or a merge
    staged_paths(cwd, env)              -> (paths, None) | (None, failing-git-subcommand)
    resolve_index(git_env, cwd)
    memoized() / fresh() / invalidate() / cached(key, compute)   one answer per read-only query inside a block

Reading is by tokens only: no alias, variable, loop or substitution is followed (`_shell_place`). Fail posture belongs
to the caller: a git failure reads as `None`.
"""
import os
import sys
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import _shell_place
except Exception as _exc:  # each guard that needs the lexer imports it itself and denies on its failure
    _shell_place = None
    LEXER_ERROR = '%s: %s' % (type(_exc).__name__, _exc)
else:
    LEXER_ERROR = None
import _git_run  # noqa: E402
from _git_run import soft_text  # noqa: E402

__all__ = [
    "CommitInvocation", "COMMIT_LIKE", "git_invocations", "commit_invocations", "run_git", "staged_paths",
    "resolve_index", "memoized",
]

COMMIT_LIKE = {"commit", "merge", "cherry-pick", "revert"}
_REPO_FLAGS = {"--git-dir": "GIT_DIR", "--work-tree": "GIT_WORK_TREE"}
_GLOBAL_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env")
@dataclass
class CommitInvocation:
    sub: str                 # the subcommand
    rest: list               # args after the subcommand
    cwd: str                 # the directory git runs in
    inline_env: dict = field(default_factory=dict)
    git_env: dict = field(default_factory=dict)  # the GIT_* names the call sets, for every read judging it


def _git_words(words):
    """(args after the global options, -C values, flag env) of a git call's `words` after the program word."""
    chdirs, env, i = [], {}, 0
    while i < len(words) and words[i].startswith("-"):
        name, eq, value = words[i].partition("=")
        if name in _REPO_FLAGS and eq:
            env[_REPO_FLAGS[name]] = value
        elif words[i] in _GLOBAL_VALUE and i + 1 < len(words):
            if words[i] == "-C":
                chdirs.append(words[i + 1])
            elif words[i] in _REPO_FLAGS:
                env[_REPO_FLAGS[words[i]]] = words[i + 1]
            i += 1
        i += 1
    return words[i:], chdirs, env


def _is_git(word):
    return os.path.basename(word or "").lower() in ("git", "git.exe")


def git_invocations(command, cwd):
    """Every git call `command` makes from `cwd`, in order (`_shell_place.places`). A `GIT_*` name an earlier
    `export NAME=value` in the call sets reaches each later git call, as the shell passes it."""
    out, exported = [], {}
    for place in _shell_place.places(command or "", cwd):
        at, env = _shell_place.program(place.words)
        if at < len(place.words) and place.words[at] == "export":
            exported.update(w.split("=", 1) for w in place.words[at + 1:] if w.startswith("GIT_") and "=" in w)
            continue
        if at >= len(place.words) or not _is_git(place.words[at]):
            continue
        env = {**exported, **env}
        args, chdirs, flag_env = _git_words(place.words[at + 1:])
        if not args:
            continue
        here = place.here
        for value in chdirs:
            here = _shell_place.resolve_path(here, value) if _shell_place.literal(value) else here
        inline = {**env, **flag_env}
        git_env = {k: v for k, v in inline.items() if k.startswith("GIT_")}
        for key in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"):
            if key in git_env and _shell_place.literal(git_env[key]):
                git_env[key] = _shell_place.resolve_path(here, git_env[key])
        out.append(CommitInvocation(args[0], list(args[1:]), here, inline, git_env))
    return out


# Subcommands that only read, and the read forms of those that also write. Anything else, a `-c` setting (it may name
# a pager or a program) and an `--output` file read as writing.
_READS = frozenset(("status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "cat-file", "grep", "blame",
                    "describe", "shortlog", "merge-base", "for-each-ref", "rev-list", "show-ref", "name-rev",
                    "whatchanged", "check-ignore", "check-attr", "count-objects", "version", "help", "cherry",
                    "range-diff", "diff-tree", "diff-index", "diff-files", "ls-remote", "var", "show-branch"))
_READ_FORMS = {"branch": ("--list", "-l", "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--show-current",
                          "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--format"),
               "tag": ("-l", "--list", "--contains", "--points-at", "--merged", "--no-merged", "--format"),
               "remote": ("-v", "--verbose", "get-url", "show"), "stash": ("list", "show"), "worktree": ("list",),
               "config": ("--get", "--get-all", "--get-regexp", "-l", "--list", "get"), "reflog": ("show",),
               "submodule": ("status",), "sparse-checkout": ("list",), "clean": ("-n", "--dry-run"), "notes": ("list", "show"),
               "bisect": ("log", "visualize", "view")}


def reads_only(args):
    """True when `git <args>` (the words after `git`) only reads: a `_READS` subcommand, or a `_READ_FORMS` form."""
    rest = _git_words(list(args))[0]
    if not rest or any(w == "-c" or w.startswith("--output") for w in args):
        return False
    sub, tail = rest[0], rest[1:]
    if sub in _READS:
        return True
    forms = _READ_FORMS.get(sub)
    if forms is None:
        return False
    if not tail:
        return sub in ("branch", "tag", "remote")
    return tail[0] in forms or (sub in ("branch", "tag") and all(w in forms for w in tail if w.startswith("-"))
                                and all(w.startswith("-") for w in tail))


def commit_invocations(command, cwd):
    """The commit-like calls among `git_invocations`."""
    return [call for call in git_invocations(command, cwd) if call.sub in COMMIT_LIKE]


def resolve_index(git_env, cwd):
    """(git_env with GIT_INDEX_FILE as a native path, None), or (None, reason) when the index a commit publishes
    cannot be read. Git reads a missing index as EMPTY, so an unreadable one would make every judge read a phantom
    commit that deletes the whole tree."""
    value = (git_env or {}).get("GIT_INDEX_FILE")
    if value is None:
        return git_env, None
    if not _shell_place.literal(value):
        return None, ("GIT_INDEX_FILE=%s is not a literal path, so the index this commit publishes cannot be read; "
                      "name the index by its literal path" % value)
    path = _shell_place.resolve_path(cwd, value)
    if not os.path.isfile(path):
        return None, ("GIT_INDEX_FILE=%s does not exist; build the index in an earlier call, then commit it by its "
                      "literal path" % value)
    return dict(git_env, GIT_INDEX_FILE=path), None


# Subcommands that only read the repository, so one answer serves a whole dispatch.
_READ_ONLY = frozenset(("rev-parse", "diff", "ls-files", "ls-tree", "show", "cat-file", "merge-base",
                        "log", "for-each-ref", "symbolic-ref"))
_memo = None
_generation = 0


@contextmanager
def memoized():
    """Inside the block, `run_git` answers a repeated `_READ_ONLY` query (same argv, cwd and git_env)
    from its first answer, and `cached` answers any keyed read the same way. `pre_bash_dispatch.dispatch` holds it
    for one tool call: its checks read one repo state and would otherwise spawn the same git query once each. Outside it
    every call runs git."""
    global _memo
    outer = _memo
    _memo = {} if outer is None else outer
    try:
        yield
    finally:
        _memo = outer


@contextmanager
def fresh():
    """Like `memoized()`, but starts a new memo even inside one: a caller that changed the repository opens this so
    the answers read before the change are not served after it."""
    global _memo
    outer = _memo
    _memo = {}
    try:
        yield
    finally:
        _memo = outer


def invalidate():
    """Drop every answer a memo holds: the caller changed the repository those answers were read from, so the
    next query computes afresh at every block layer, including a memo an inner `fresh()` block will restore."""
    global _generation
    _generation += 1


def cached(key, compute):
    """`compute()` once per `key` inside a memo block, so every check that asks the same question reads one
    answer; outside it, every call computes. The one memo the floor's modules share."""
    if _memo is None:
        return compute()
    key = (_generation, key)
    if key not in _memo:
        _memo[key] = compute()
    return _memo[key]


def _subcommand(args):
    """The subcommand of git's `args`, past every global option, else None."""
    rest = _git_words(list(args))[0]
    return rest[0] if rest else None


# The flags of a `rev-parse` that print where a repository lives. They hold for a folder as long as the repository does,
# so inside a memo block one read answers every request made of them, whichever of the flags it names.
_LOCATION_FLAGS = ("--show-toplevel", "--git-dir", "--git-common-dir")


def _location_flags(args):
    """The flags of `rev-parse <flags>` when it asks only for distinct location facts, else None."""
    flags = list(args[1:])
    if args[:1] == ["rev-parse"] and flags and set(flags) <= set(_LOCATION_FLAGS) and len(set(flags)) == len(flags):
        return flags
    return None


def _location_answer(flags, cwd, env):
    """git's stdout for `rev-parse <flags>` at `cwd` from the memo's one read of all three location facts, or None
    when that read failed or `cwd` has no work tree (a `.git` folder, a bare repository): the caller then asks git for
    `flags` alone, as it always did. The failed read is remembered, so a folder is never asked twice."""
    key = (_generation, "location", os.path.normcase(os.path.realpath(cwd or ".")), tuple(sorted((env or {}).items())))
    if key not in _memo:
        out = soft_text(["rev-parse", *_LOCATION_FLAGS], cwd=cwd, env=env)
        lines = out.splitlines() if out is not None else []
        _memo[key] = dict(zip(_LOCATION_FLAGS, lines)) if len(lines) == len(_LOCATION_FLAGS) else None
    found = _memo[key]
    return None if found is None else "".join(found[flag] + "\n" for flag in flags)


def _read_key(args, cwd, env, stdin):
    """The memo key of one read: its argv, cwd, git environment and stdin. Every reader keys its reads this way, so
    one decision's equal reads share one answer whichever module asked."""
    return ("read", tuple(args), os.path.normcase(os.path.realpath(cwd or ".")), stdin,
            tuple(sorted((env or {}).items())))


def git_result(args, cwd, env=None, *, stdin=None, **run_kwargs):
    """`_git_run.run` of one read-only git call, answered once per memo block for the same argv, cwd, env and stdin.
    A launch failure or timeout is answered the same way and raised again, as `run` raises it. `stdin` is text or
    bytes; `run_kwargs` pass through to `run` (`timeout`, `optional_locks`)."""
    data = stdin.encode() if isinstance(stdin, str) else stdin

    def compute():
        try:
            return _git_run.run(args, cwd=cwd, env=env, input=data, **run_kwargs)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return exc
    got = cached(_read_key(args, cwd, env, data), compute)
    if isinstance(got, BaseException):
        raise got
    return got


def git_read(args, cwd, env=None, *, stdin=None, **run_kwargs):
    """stdout of `git_result`, or None on any failure (non-zero exit, missing binary, timeout), as `soft_text`."""
    try:
        res = git_result(args, cwd, env, stdin=stdin, **run_kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.text if res.returncode == 0 else None


def run_git(args, cwd, env=None):
    """git stdout, or None on any failure (non-zero exit, missing binary, timeout). `env` is the
    invocation's `git_env`."""
    if _memo is not None and _subcommand(args) in _READ_ONLY:
        flags = _location_flags(args)
        located = _location_answer(flags, cwd, env) if flags else None
        if located is not None:
            return located
        return git_read(args, cwd, env)
    return soft_text(args, cwd=cwd, env=env)


def _lines(out):
    return {line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()}


def staged_paths(cwd, env=None):
    """Paths the index changes, which is what `git commit` publishes. `env` is the invocation's `git_env`.
    (paths, None) on success; (None, failing-step) on failure."""
    env, problem = resolve_index(env, cwd)
    if problem:
        return None, problem
    out = run_git(["diff", "--cached", "--name-only"], cwd, env)
    return (_lines(out), None) if out is not None else (None, "diff --cached --name-only")


# Windows caps a command line at 32767 characters; this leaves room for git's path and the diff arguments.
_PATHSPEC_BATCH_CHARS = 24000


def run_git_paths(args, paths, cwd, env):
    """`git <args> -- <paths>` over as many processes as the command-line cap needs: the joined stdout, or None
    when any of them fails."""
    batches, size = [[]], 0
    for path in paths:
        if batches[-1] and size + len(path) + 1 > _PATHSPEC_BATCH_CHARS:
            batches.append([])
            size = 0
        batches[-1].append(path)
        size += len(path) + 1
    out = [run_git(args + ["--"] + batch, cwd, env) for batch in batches]
    return None if None in out else "".join(out)
