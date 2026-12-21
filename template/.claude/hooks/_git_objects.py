#!/usr/bin/env python3
"""The one git seam that runs `git hash-object`.

A content id a later step resolves (a review ledger blob, a fold snapshot, a frozen audit input) must be stored when
it is computed. `store_blob`, `store_paths` and `store_path` pass `-w` and return the stored id. The compare-only
calls answer a question without storing and hand back no id a caller can record as one:
- `matches_paths` returns, per path, whether the worktree file hashes to the expected id(s);
- `unstored` (with the caller's git runner) returns the paths whose content the object store lacks;
- `worktree_shas` and its CLI serve `scripts/TreeDigest.ps1`'s content digest, which hashes the ids into a digest at
  once and never records a blob manifest a later reader resolves.

`SUBCOMMAND` names the git subcommand for code that classifies git words (`_shell_writes`, `_commit_scope`); no
module outside this seam holds the word as a standalone string constant, so `tests/test_frozen_blob_ids.py` asserts
the seam is the only call site with no exception table.

CLI: `_git_objects.py --worktree-shas <root>` reads one worktree path per line on stdin and prints a JSON object
mapping each path to its blob id, or `UNHASHABLE` when git cannot hash it.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _git_run  # noqa: E402

SUBCOMMAND = "hash-object"


def _git(root, args, data=None, *, env=None):
    """Stdout of `git <args>` in `root`; raises OSError with git's message on a launch failure or nonzero exit."""
    try:
        done = _git_run.run(args, cwd=str(root), env=env, input=data)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OSError(str(exc)) from None
    if done.returncode:
        raise OSError(done.err_text.strip() or "git %s failed" % SUBCOMMAND)
    return done.text


def _absolute(root, path):
    return (Path(root) / path).as_posix()


def store_blob(root, data, *, rel=None, filters=False):
    """Store `data` as a blob in `root`'s object store and return its id. `rel` with `filters=True` applies the
    checkout's clean filters to the bytes."""
    args = [SUBCOMMAND, "-w"] + (["--path", rel] if filters and rel else []) + ["--stdin"]
    return _git(root, args, data).strip()


def store_paths(root, paths, *, raw=False):
    """Store each worktree file in `paths` (relative to `root` or absolute) in one call and return
    {path as given: stored blob id}. `raw` hashes the worktree bytes with `--no-filters`, the id a fold replays."""
    ordered = list(paths)
    if not ordered:
        return {}
    args = [SUBCOMMAND, "-w", "--stdin-paths"] + (["--no-filters"] if raw else [])
    data = ("\n".join(_absolute(root, path) for path in ordered) + "\n").encode("utf-8")
    ids = _git(root, args, data).split()
    if len(ids) != len(ordered):
        raise OSError("hash-object gave %d ids for %d files" % (len(ids), len(ordered)))
    return dict(zip(ordered, ids))


def store_path(root, path, *, raw=False):
    """Store one worktree file `path` in `root`'s object store and return its id."""
    args = [SUBCOMMAND, "-w"] + (["--no-filters"] if raw else []) + ["--", str(path)]
    return _git(root, args).strip()


def matches_paths(root, expected, *, env=None):
    """Compare-only: for each path in `expected`, whether its worktree content hashes to the expected blob id, or to
    any id in a set of accepted ids. Returns {path: bool} and never an id; the object is not stored."""
    items = list(expected.items())
    if not items:
        return {}
    data = ("\n".join(_absolute(root, path) for path, _ in items) + "\n").encode("utf-8")
    ids = _git(root, [SUBCOMMAND, "--stdin-paths"], data, env=env).split()
    if len(ids) != len(items):
        raise OSError("hash-object gave %d ids for %d files" % (len(ids), len(items)))
    return {path: (computed in {accepted} if isinstance(accepted, str) else computed in accepted)
            for (path, accepted), computed in zip(items, ids)}


def unstored(paths, run):
    """Compare-only: the paths in `paths` whose working-tree content the object store lacks, in order; None when
    git cannot say. `run(args, stdin)` returns git's stdout, or None on failure."""
    ids = run([SUBCOMMAND, "--stdin-paths"], "\n".join(paths) + "\n")
    if ids is None or len(ids.split()) != len(paths):
        return None
    held = run(["cat-file", "--batch-check"], ids)
    if held is None:
        return None
    return [path for path, line in zip(paths, held.splitlines()) if line.endswith(" missing")]


def _try_git(root, args, data):
    try:
        return _git(root, args, data)
    except OSError:
        return None


def worktree_shas(root, paths):
    """path -> worktree blob id, or `UNHASHABLE` for a path git cannot hash. One batch call; a failed or miscounted
    batch retries each path alone so one unreadable file marks only itself. For the tree digest only."""
    ordered = list(paths)
    if not ordered:
        return {}
    absolute = [_absolute(root, path) for path in ordered]
    batch = _try_git(root, [SUBCOMMAND, "--stdin-paths"], ("\n".join(absolute) + "\n").encode("utf-8"))
    if batch is not None:
        ids = batch.split()
        if len(ids) == len(ordered):
            return dict(zip(ordered, ids))
    out = {}
    for path, path_absolute in zip(ordered, absolute):
        one = _try_git(root, [SUBCOMMAND, "--stdin-paths"], (path_absolute + "\n").encode("utf-8"))
        ids = one.split() if one is not None else []
        out[path] = ids[0] if len(ids) == 1 and ids[0] else "UNHASHABLE"
    return out


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--worktree-shas"] and len(args) == 2:
        paths = [line for line in sys.stdin.read().splitlines() if line]
        print(json.dumps(worktree_shas(args[1], paths)))
        return 0
    print("usage: _git_objects.py --worktree-shas <root>  (worktree paths on stdin)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
