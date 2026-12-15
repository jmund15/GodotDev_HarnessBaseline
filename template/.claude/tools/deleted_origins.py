#!/usr/bin/env python3
"""List what a commit range or the working tree removed, with the commit that created each removed file.

    python3 .claude/tools/deleted_origins.py <base>..<head> [--shrink 0.5] [--paths P...] [--repo DIR]
    python3 .claude/tools/deleted_origins.py <base>.. --paths P... [--shrink 0.5] [--repo DIR]

Run in the repo the range lives in, or name it with `--repo`; the default root is `CLAUDE_PROJECT_DIR`,
else the harness root (`_checkout_root.harness_root`). Deleted: every path absent at the end state, a
rename's old path included (rename detection is off), with its oldest adding commit at <base> as
`git log --follow` reaches it across renames; a file renamed earlier names its original path. Gutted: a
modified file of at least 20 lines whose net lines removed exceed --shrink of its old length. A path
absent at both ends is not listed. With no <head> the end state is the working tree over the named
`--paths`. A <base> that is the empty tree (a root commit's parent) removes nothing. The reviewer reads
this list, so the acting session never curates it.
"""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS.parent / "hooks"))
from _checkout_root import harness_root  # noqa: E402

USAGE = "usage: deleted_origins.py <base>..<head> [--shrink 0.5] | <base>.. --paths P... [--repo DIR]"
ACCEPTS = "<base>..<head>, or <base>.. with --paths; optional --shrink FLOAT, --paths PATH..., --repo DIR"
EXAMPLE = "python3 .claude/tools/deleted_origins.py HEAD~3..HEAD"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
MIN_LINES = 20


def default_root():
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or harness_root())


def git(root, *args):
    return subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", check=True, stdin=subprocess.DEVNULL).stdout


def _resolves(root, rev, kind):
    try:
        git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{{kind}}}")
        return True
    except subprocess.CalledProcessError:
        return False


def _valid_base(root, base):
    if _resolves(root, base, "commit"):
        return True
    try:
        tree = git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{tree}}").strip()
    except subprocess.CalledProcessError:
        return False
    return tree == EMPTY_TREE


def origin(root, base, path):
    out = git(root, "log", "--relative", "--follow", "--diff-filter=A", "--name-status",
              "--format=%x1e%h%x1f%as%x1f%s%x1f%b%x1f", base, "--", path)
    entries = [e for e in out.split("\x1e") if e.strip()]
    if not entries:
        return "  - origin: none found"
    parts = entries[-1].split("\x1f", 4)
    parts += [""] * (5 - len(parts))
    sha, date, subject, body, rest = parts
    origin_path = ""
    for line in rest.splitlines():
        status, _, name = line.partition("\t")
        if status == "A" and name:
            origin_path = name
            break
    suffix = f" (created as {origin_path})" if origin_path and origin_path != path else ""
    lines = [f"  - origin: {sha} {date} {subject}{suffix}"]
    lines += [f"    > {b.strip()}" for b in body.splitlines() if b.strip()][:6]
    return "\n".join(lines)


def removed(base, head, shrink, root=None, paths=()):
    root = Path(root) if root is not None else default_root()
    end = ["--", *paths]
    diff_range = [base] + ([head] if head else [])
    deleted = []
    for row in git(root, "diff", "--relative", "--no-renames", "--name-status", *diff_range, *end).splitlines():
        status, _, path = row.partition("\t")
        if status == "D":
            deleted.append(path)
    deleted_set = set(deleted)
    gutted = []
    for row in git(root, "diff", "--relative", "--no-renames", "--numstat", *diff_range, *end).splitlines():
        add, rem, path = row.split("\t", 2)
        if add == "-" or rem == "0" or "=>" in path or path in deleted_set:
            continue
        try:
            old_text = git(root, "show", f"{base}:./{path}")
        except subprocess.CalledProcessError:
            continue
        old = len(old_text.splitlines())
        if old >= MIN_LINES and int(rem) - int(add) > shrink * old:
            gutted.append((path, old, old - int(rem) + int(add)))
    return sorted(deleted), sorted(gutted)


def render(base, head, shrink=0.5, root=None, paths=()):
    root = Path(root) if root is not None else default_root()
    deleted, gutted = removed(base, head, shrink, root=root, paths=paths)
    if not deleted and not gutted:
        return "nothing removed"
    unique = list(dict.fromkeys([*deleted, *(p for p, _, _ in gutted)]))
    if len(unique) > 1:
        with ThreadPoolExecutor(max_workers=min(8, len(unique))) as pool:
            found = dict(zip(unique, pool.map(lambda p: origin(root, base, p), unique)))
    else:
        found = {p: origin(root, base, p) for p in unique}
    out = [f"## Deleted ({len(deleted)})", ""]
    out += [f"- {p}\n{found[p]}" for p in deleted]
    out += ["", f"## Gutted ({len(gutted)})", ""]
    out += [f"- {p}: {old} -> {new} lines\n{found[p]}" for p, old, new in gutted]
    return "\n".join(out)


def _refuse(message):
    print(f"{USAGE}\n{message}", file=sys.stderr)
    print(f"accepts: {ACCEPTS}\nexample: {EXAMPLE}", file=sys.stderr)
    return 2


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv[1:])
    shrink = 0.5
    paths = []
    repo = None
    positional = []
    while args:
        arg = args.pop(0)
        if arg == "--shrink":
            if not args:
                return _refuse("--shrink needs a number")
            try:
                shrink = float(args.pop(0))
            except ValueError:
                return _refuse("--shrink needs a number")
        elif arg == "--paths":
            taken = 0
            while args and not args[0].startswith("--"):
                paths.append(args.pop(0))
                taken += 1
            if not taken:
                return _refuse("--paths needs at least one path")
        elif arg == "--repo":
            if not args:
                return _refuse("--repo needs a directory")
            repo = args.pop(0)
        elif arg.startswith("--"):
            return _refuse(f"unknown option {arg}")
        else:
            positional.append(arg)
    if len(positional) != 1 or ".." not in positional[0]:
        return _refuse("name one range <base>..<head> or <base>..")
    base, _, head = positional[0].partition("..")
    if not base or ".." in head:
        return _refuse("name one range <base>..<head> or <base>..")
    root = Path(repo).resolve() if repo else default_root()
    head = head or None
    if head is None and not paths:
        return _refuse("the working-tree end (<base>..) needs named --paths")
    if not _valid_base(root, base):
        return _refuse(f"base {base!r} is not a commit")
    if head is not None and not _resolves(root, head, "commit"):
        return _refuse(f"head {head!r} is not a commit")
    print(render(base, head, shrink, root=root, paths=paths))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
