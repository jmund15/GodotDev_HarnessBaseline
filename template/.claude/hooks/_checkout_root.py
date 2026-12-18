#!/usr/bin/env python3
"""The one answer to "where is the main checkout" and "is this directory a linked worktree".

`layout(start)` is the one question all of them ask git: the git dir, the common dir, `start`'s prefix below its
toplevel and the superproject's work tree, from one `rev-parse`. `git_dirs`, `main_checkout_root` and
`linked_main_root` take an `ask` that answers it, so a tool that holds a command's answer passes its own.
`main_checkout_root(start)` is the directory holding the repository's `.git` directory, whichever
checkout `start` lies in; `start` itself when git cannot answer or the common dir is not a `.git`
directory (a submodule's gitdir). `main_root(found, start)` takes that same mapping one step further for a
harness root below the toplevel: `start`'s own depth is kept, so a linked worktree's `template/` maps to
`<main>/template`. `linked_main_root(start)` is that root only when `start` is in a linked
worktree, else ""; `linked_main_copy(start)` is the main checkout's copy of `start` itself at that depth, and
`main_homes(start)` the places a harness-root-relative path is looked for there, nearest first.
`worktree_chain(start, rev_parse)` yields each working-tree root from `start` outward
through its superprojects, nearest first (a submodule inside a linked worktree yields both).
`session_checkout(payload)` is the checkout a hook payload's `cwd` lies in, the root that
repository-relative paths resolve against. `call_root(payload)` is the harness root a hook call runs in, the root
its own files and commands resolve against. `repo_arg(argv)` pops a `--repo <path>` pair from an argv list and returns
that checkout resolved, or None. `nearest_checkout(path)` is the checkout a path lies in, found without git.
`harness_root(start)` is the harness root a run belongs to and `declares_harness(dir)` the fact it decides on (below).
`checkout_roots(start)` lists the worktree roots that count as this checkout for `start` (the checkout and every
worktree registered to it), and `in_checkout(path, start)` decides whether a resolved path lies inside them. CLI:
`_checkout_root.py <dir>` prints `linked_main_root` in posix form.
`repo_fact(folder, name, ask)` asks git once per folder and process: a fact fixed by where a repository lives (`layout`'s) is kept
while `repo_stamp(folder)`, a stat of every `.git` entry above the folder, holds, so a repository planted, moved or removed
mid-process is read again. A caller of a fact that history or refs change (HEAD, a branch) never takes it.
"""
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import _git_commit
import _git_run
from _win_path import native_path


class Layout(NamedTuple):
    git_dir: str  # absolute, as git prints it
    common_dir: str  # absolute, as git prints it
    prefix: str  # `start` below its toplevel, "" or ending in "/"
    superproject: str  # the superproject's work tree when `start` is in a submodule, else ""


LAYOUT_ARGS = ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--show-prefix",
               "--show-superproject-working-tree"]


# Variables that move where git finds a repository without touching a folder, so no stamp of the folder covers them.
_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")
_BOUNDS = ("GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM")
_FACTS = {}  # {(name, resolved folder, bounds): (stamp, answer)}
_FACTS_CAP = 512


def _signature(path):
    """What a change to `path` (created, removed, replaced, rewritten) alters, or None when it is absent."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns)


def _pointed_git_dir(here, dot):
    """The git dir a `.git` file (a linked worktree's or a submodule's) names, or None."""
    try:
        with open(dot, encoding="utf-8", errors="replace") as fh:
            first = fh.readline().strip()
    except OSError:
        return None
    return os.path.join(here, first[len("gitdir:"):].strip()) if first.startswith("gitdir:") else None


def repo_stamp(folder):
    """What the repository holding `folder` reads as, short of running git: each `.git` entry from `folder` up to the
    root (a repository created, removed, replaced or re-pointed above or at `folder`), the nearest one's config (where
    `core.worktree` lives), and each farther one's index (a submodule is a gitlink in its parent's index). `()` when
    no `.git` entry exists above `folder`: a folder in no repository, which a `git init` above or at it ends. None when
    a folder on the way holds a `HEAD` and `objects` (a bare repository, or the inside of a git dir), where only git
    can say."""
    here, found = os.path.realpath(folder), []
    while True:
        dot = os.path.join(here, ".git")
        sig = _signature(dot)
        if sig is not None:
            git_dir = dot if stat.S_ISDIR(sig[0]) else _pointed_git_dir(here, dot)
            found.append((here, sig, _signature(os.path.join(git_dir, "index" if len(found) else "config"))
                          if git_dir else None))
        elif os.path.exists(os.path.join(here, "HEAD")) and os.path.isdir(os.path.join(here, "objects")):
            return None
        parent = os.path.dirname(here)
        if parent == here:
            return tuple(found)
        here = parent


def repo_fact(folder, name, ask):
    """`ask()`, the answer to a question about the repository holding `folder`, asked of git once per `name` and folder
    for as long as `repo_stamp` and the environment git discovers by hold. A raised error is never kept, so a git that
    cannot run and a folder that vanished are asked every time; so is every ask under a `GIT_DIR`, `GIT_WORK_TREE` or
    `GIT_COMMON_DIR` redirect, which no stamp covers, and a folder with a bare-looking ancestor. An answer of None is
    kept only for a folder with no `.git` above it (in no repository), never for a repository git could not read."""
    if any(os.environ.get(var) for var in _REDIRECTS) or not os.path.isdir(folder):
        return ask()
    stamp = repo_stamp(folder)
    if stamp is None:
        return ask()
    key = (name, os.path.normcase(os.path.realpath(folder)), tuple(os.environ.get(var) for var in _BOUNDS))
    kept = _FACTS.get(key)
    if kept is not None and kept[0] == stamp:
        return kept[1]
    answer = ask()
    if answer is not None or not stamp:
        if len(_FACTS) >= _FACTS_CAP:
            _FACTS.clear()
        _FACTS[key] = (stamp, answer)
    return answer


def layout(start, timeout=10):
    """The repository `start` lies in, or None when git answers that it lies in none. Raises the launcher's
    OSError or SubprocessError when git cannot run, so each caller keeps its own failure answer. Asked of git once
    per folder while `repo_fact`'s stamp holds."""
    def ask():
        done = _git_run.run(LAYOUT_ARGS, cwd=start, timeout=timeout)
        lines = done.text.splitlines() if done.returncode == 0 else []
        if len(lines) < 2:
            return None
        lines += ["", ""]
        return Layout(*(line.strip() for line in lines[:4]))
    return repo_fact(start, "layout", ask)


def git_dirs(start, ask=layout):
    """(git-dir, git-common-dir) resolved for `start`, or None when git cannot answer."""
    try:
        found = ask(start)
    except (OSError, TypeError, subprocess.SubprocessError):
        return None
    return (Path(found.git_dir).resolve(), Path(found.common_dir).resolve()) if found else None


def main_checkout_root(start, ask=layout):
    dirs = git_dirs(start, ask)
    if dirs and dirs[1].name == ".git":
        return str(dirs[1].parent)
    return str(start)


def main_root(found, start):
    """The repository's main checkout at `start`'s depth below the git toplevel, from `start`'s `layout` answer:
    a linked worktree's `template/` harness root maps to `<main>/template`, not `<main>`. `start` when git
    answered nothing, or when the common dir is not a `.git` directory (a submodule). No git spawn: the caller
    already holds the answer."""
    if found is None:
        return str(start)
    common = Path(found.common_dir)
    if common.name != ".git":
        return str(start)
    prefix = found.prefix.strip("/\\")
    return str(common.parent / prefix) if prefix else str(common.parent)


def _linked_layout(start, ask=layout):
    """`start`'s layout answer when `start` lies in a linked worktree (its git dir is not the shared common
    dir), else None. One `ask`, so a caller holding the answer spends nothing extra."""
    try:
        found = ask(start)
    except (OSError, TypeError, subprocess.SubprocessError):
        return None
    if not found:
        return None
    git_dir, common = Path(found.git_dir).resolve(), Path(found.common_dir).resolve()
    return found if git_dir != common and common.name == ".git" else None


def linked_main_root(start, ask=layout):
    found = _linked_layout(start, ask)
    return str(Path(found.common_dir).parent) if found else ""


def linked_main_copy(start, ask=layout):
    """The main checkout's copy of `start` itself, its depth below the git toplevel kept (a lane of a nested
    harness root maps `template/` to `<main>/template`), or "" when `start` is not in a linked worktree. This is
    the directory a lane reads shared, gitignored state from."""
    found = _linked_layout(start, ask)
    return main_root(found, start) if found else ""


def main_homes(start, ask=layout):
    """The homes a harness-root-relative path is looked for in, nearest first: `start`, then the main
    checkout's copy of it when `start` is in a linked worktree."""
    main = linked_main_copy(start, ask)
    return [str(start)] + ([main] if main else [])


def worktree_chain(start, rev_parse):
    """Each working-tree root from `start` outward through its superprojects, nearest first. `rev_parse(flag, cwd)`
    returns git's stdout for `git rev-parse <flag>` at `cwd`, or None when git cannot answer; the chain is read
    lazily, so a caller that matches the nearest root spawns no call for the ones above it."""
    current = rev_parse("--show-toplevel", start)
    while current and current.strip():
        root = current.strip()
        yield root
        current = rev_parse("--show-superproject-working-tree", root)


def payload_cwd(payload):
    """The hook payload's working directory as an absolute forward-slash path, or "" when it is missing,
    relative or holds a `..` segment."""
    cwd = payload.get("cwd")
    root = cwd.strip().replace("\\", "/").rstrip("/") if isinstance(cwd, str) else ""
    if not re.match(r"^([A-Za-z]:)?/", root) or re.search(r"(^|/)\.\.(/|$)", root):
        return ""
    return root


def _git_line(cwd, *argv):
    try:
        done = _git_run.run(["-C", cwd, *argv], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.text.strip().replace("\\", "/").rstrip("/") if done.returncode == 0 else ""


def session_checkout(payload):
    """The checkout the payload cwd belongs to, absolute with forward slashes: the superproject working tree
    when the cwd sits inside a submodule, else the cwd's own top level (a linked worktree is its own root).
    "" when git cannot answer. Repository-relative paths resolve against this, never the raw cwd: the session's
    shell drifts into subdirectories. One `rev-parse` prints the top level, then the superproject when there is
    one. Git's own "not a repository" exit (128) is the answer "" and costs no second ask; any other failure
    (a git that rejects the combined call) is asked the two single questions."""
    cwd = payload_cwd(payload)
    if not cwd:
        return ""
    try:
        done = _git_run.run(["-C", cwd, "rev-parse", "--show-toplevel", "--show-superproject-working-tree"], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode == 128:
        return ""
    lines = [line.strip().replace("\\", "/").rstrip("/") for line in done.text.splitlines() if line.strip()]
    if done.returncode == 0 and not any(line.startswith("--") for line in lines):
        return lines[-1] if lines else ""
    return (_git_line(cwd, "rev-parse", "--show-superproject-working-tree")
            or _git_line(cwd, "rev-parse", "--show-toplevel"))


def call_root(payload):
    """The harness root a hook payload's call runs in: the root its `cwd` lies in (`harness_root`), when that
    directory holds `.claude/`; None when the payload carries no usable `cwd` or the cwd lies in no harness root,
    so a caller keeps its own fallback; `call_root_or_env` is the fallback that takes `CLAUDE_PROJECT_DIR` next. A session started in one checkout and run from another (a worktree)
    carries the first in `CLAUDE_PROJECT_DIR`, so a hook that judges or reads the call's own files reads through
    this, never the environment."""
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    if not isinstance(cwd, str) or not cwd.strip():
        return None
    try:
        found = Path(harness_root(cwd))
    except (OSError, ValueError):
        return None
    return found if (found / ".claude").is_dir() else None


def call_root_or_env(payload):
    """`call_root` as a string, else `CLAUDE_PROJECT_DIR`, else None: the root a hook reads the call's files in when it
    falls back to the session's checkout once the call's cwd names no harness root. A caller that needs an answer
    supplies its own last resort for None."""
    found = call_root(payload)
    return str(found) if found is not None else (os.environ.get("CLAUDE_PROJECT_DIR") or None)


def nearest_checkout(path):
    """The nearest ancestor of `path` (made absolute, itself included) holding a `.git` file or folder, or None. No git
    spawn: for a caller that needs only which checkout a path lies in, never its layout."""
    here = os.path.abspath(path)
    while True:
        if os.path.exists(os.path.join(here, ".git")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def declares_harness(found):
    """True when the `.claude/` below `found` belongs to a harness root, not to a stray tree. A relative `.claude/...`
    write from a drifted cwd (a job run in `.claude/worktrees/` or `.claude/scratch/x`) leaves a `.claude/` holding only
    records, which no root carries. A real root is a checkout root (holds `.git`) or the nested root a repo declares
    by tracking a file under its `.claude/` (the baseline's `template/`). Outside any repository, or when git cannot
    run, nothing can judge, so the `.claude/` stands. A directory named `.claude` is never a root."""
    found = Path(found)
    if found.name == ".claude":
        return False
    if (found / ".git").exists():
        return True
    try:
        done = _git_run.run(["ls-files", "--", ".claude"], cwd=str(found), timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode != 0 or bool(done.text.strip())


def harness_root(start=None):
    """The harness root a run belongs to: the nearest ancestor of `start` (default: the cwd) whose `.claude/` is one
    (`declares_harness`), which is the git toplevel in most projects and a directory below it in a nested one (the
    baseline's own `template/`). The walk stops at the directory holding `.git`, so a `.claude/` above the repository
    (a user's `~/.claude`) never answers for it; `start` itself when none is found. A shell's cwd drifts into
    subdirectories, so a tool whose default root is the cwd calls this, never `Path.cwd()`."""
    here = Path(start or os.getcwd()).resolve()
    home = Path.home().resolve()
    for found in (here, *here.parents):
        if found == home and found != here:
            break
        if (found / ".claude").is_dir() and declares_harness(found):
            return str(found)
        if (found / ".git").exists():
            break
    return str(here)


def checkout_roots(start):
    """Resolved working-tree roots that count as this checkout for `start`: every worktree git registers to the
    repository holding `start`, the main checkout included, or the harness root alone when git answers that no
    repository holds it. None when git cannot be read, so a caller keeps its guard binding."""
    start = native_path(str(start or ""))
    root = harness_root(start)
    try:
        done = _git_commit.git_result(["-C", root, "worktree", "list", "--porcelain"], None, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return (os.path.normcase(os.path.realpath(root)),)
    found = tuple(os.path.normcase(os.path.realpath(line[len("worktree "):]))
                  for line in done.text.splitlines() if line.startswith("worktree "))
    return found or (os.path.normcase(os.path.realpath(root)),)


def in_checkout(path, start):
    """True when `path`, resolved against `start` when relative and links followed, lies inside the checkout that
    holds `start` or one of that checkout's registered worktrees (`checkout_roots`). A `start` in no repository is
    its own root. A path carrying a shell expansion the command text does not settle (`$`, a backtick, a leading
    `~` or `%`) cannot be placed, so it is outside; an unreadable worktree list keeps the path inside."""
    text = native_path(str(path or "").strip())
    if not text or re.search(r"[$`%]", text) or text.replace("\\", "/").startswith("~"):
        return False
    base = native_path(str(start or "")) or os.getcwd()
    joined = text if os.path.isabs(text) else os.path.join(base, text)
    target = os.path.normcase(os.path.realpath(joined))
    roots = checkout_roots(base)
    if roots is None:
        return True
    for root in roots:
        try:
            if os.path.commonpath([root, target]) == root:
                return True
        except ValueError:  # different drives
            continue
    return False


def repo_arg(argv):
    """Pop `--repo <path>` from `argv` in place; the resolved path, or None when the flag is absent."""
    if "--repo" not in argv:
        return None
    i = argv.index("--repo")
    path = Path(argv.pop(i + 1)).resolve()
    argv.pop(i)
    return path


if __name__ == "__main__":
    root = linked_main_root(sys.argv[1])
    print(Path(root).as_posix() if root else "")
