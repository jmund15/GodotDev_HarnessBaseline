#!/usr/bin/env python3
"""The worktree and clone deletion rule of the loss floor (T1). `dangerous_shell_guard` asks it whether a recursive
delete of a checkout loses work. It replaces `_regenerable_clone.py`.

A checkout (a linked worktree directly under `<project>/.claude/worktrees/`, or a standalone clone under a
`.claude/scratch/` of the project or of one of its worktrees) may go only when every condition holds; each failed one
is a reason, and one deny names them all:
- `git status --porcelain --untracked-files=all --ignored=matching` lists nothing but regenerable entries: a tracked
  file missing from the checkout (HEAD holds its blob), an untracked Godot `.import` file or `desktop.ini` and an
  ignored Godot import temp file (the tool writes each again, `regenerated`), an ignored cache or `desktop.ini`
  (`regenerable_segments`), an ignored `.agents`, `bin` or `obj` folder (`regenerable_when_ignored`; a tracked or
  unignored one is work), an ignored entry the project lists in `adaptation.json` `regenerable_ignored`
  (`project_patterns`), an ignored directory holding no file, and a job's scratch output (`scratch_problem`);
- a standalone clone has one worktree, a remote unless it has no commit, and no stash entry (a linked worktree's stash
  lives in the shared repository and survives it);
- every submodule is clean and its HEAD pushed; one whose `.git` names a missing admin directory holds only files
  git or a saved copy holds (below);
- every local commit sits on a remote ref, or its work is on the default branch (`_landed_on`: by hash, by patch, as a
  squash or merged in another form);
- a linked worktree is registered, unlocked, and its branch heads no open PR.
`dangerous_shell_guard` adds the last condition: no live session works in it.

A saved copy under the project's `.claude/scratch`, outside the delete, that the rule can verify stands in for a push
(v1's `_saved_copy_holds`): a bundle named for the checkout that holds every commit no remote holds, every stash
included, and a tar holding the same files or a patch that reverses cleanly from its tree for every file the status
would lose. It lets a scratch clone, a nested repository in a job's scratch output, or a retired worktree's unpushed
HEAD go.

A reason over a repository ends with the step that removes it, as commands the floor itself allows: the copies to save
(`_save_step`), or for a live linked worktree its removal with git (`remove_step`). A folder is judged repository by
repository (`unsaved_repositories`), so one holding only clean pushed or saved repositories goes.

A linked worktree this session provably created (`own`, proved by `_own_worktree.session_created_worktree`) keeps
every condition but the status one, which reads `unstored_losses`: its ignored files go with it, and so does a dirty
path whose working file is gone or whose content is already a blob in the object store (CLAUDE.core.md §Shell Discipline:
"Ownership means this session provably created the worktree; only then may every ignored file go with it"). A
repository nested in it that no `.gitmodules` declares is none of its files: it is judged as in any worktree
(`_nested_loss`), since ownership of the outer worktree proves nothing about the commits the nested one holds.

A submodule whose `.git` names a missing admin directory has no status to read, and the commits that directory held
are gone before the delete, so its files are all it can lose: each must be a blob in the main checkout's
`.git/modules/<path>` store, a regenerable ignored entry (any ignored file when `own`), or held by a tar under the
project's `.claude/scratch` named for the worktree (`_submodule_files_saved`).

A leftover checkout of any repository (git pruned its admin directory, or its `.git` file is gone;
`_leftover_checkout`) has no status to read: it goes when one object store holds every file in it, every ignored file
is a regenerable entry, and every repository nested in its job scratch is a clean clone whose commits a remote holds
(`_orphan_verdict`). The store is the one its `.git` link names, else the one the floor finds around or beside it
(`_found_store`); a `.gitignore` the removal took is read from that store's HEAD. Ownership never applies to one,
since the proof reads the admin directory git pruned.

A folder no store holds most of (`Unheld`) shows no repository's work to lose and no checkout to judge: the rule
cannot call it removable, and `dangerous_shell_guard` passes it to the runtime's consent check. A read that fails is a
reason, so missing evidence denies.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from fnmatch import fnmatch
from pathlib import Path

import _checkout_root
import _git_commit
import _git_run
from _shell_walk import resolve_cd

_UNSAFE_PATH_CHARS = re.compile(r"[*?\[\]{}$~%]")
ANY_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_GIT_TIMEOUT_S = 10
# Hashing a whole orphaned checkout is the slow read; the decision's deadline (`_floor.BUDGET_S`) still bounds it.
_ORPHAN_HASH_TIMEOUT_S = 30


def _git(args: list[str], cwd: Path, stdin: str | None = None, env: dict | None = None,
         timeout: float = _GIT_TIMEOUT_S) -> str | None:
    """stdout of a read-only `git <args>` in `cwd`, or None on any failure; one answer per floor decision.

    `--no-optional-locks` keeps `status` from taking the index lock (a killed git would leave it behind), and
    `GIT_CEILING_DIRECTORIES` stops git climbing into an enclosing repository when the target's `.git` is gone.
    `GIT_NO_LAZY_FETCH` keeps a read of a partial clone's store local: a missing object is missing, never fetched."""
    env = dict(env or {}, GIT_CEILING_DIRECTORIES=str(cwd.parent), GIT_NO_LAZY_FETCH="1")
    key = ("delete_rule", tuple(args), os.path.normcase(str(cwd)), stdin, tuple(sorted(env.items())))
    return _git_commit.cached(key, lambda: _git_run.soft_text(
        args, cwd=str(cwd), env=env, optional_locks=False, timeout=timeout,
        input=stdin.encode() if isinstance(stdin, str) else stdin))


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


# --- What a delete may discard without asking ---------------------------------------------------------------------
_FOLDER_METADATA = "desktop.ini"  # Windows Explorer writes it again; no project holds work in it
_REGENERABLE_SEGMENTS = frozenset({".godot", "__pycache__", ".pytest_cache", ".search-index", ".cache", "TestResults",
                                   _FOLDER_METADATA})
_REGENERABLE_PAIRS = frozenset({(".claude", "cache"), (".claude", "logs")})
# Names that regenerate only where git observes the entry as ignored output, never by name alone (`bin` and `obj`
# also name source folders outside C#, `.agents` another tool's tracked skills): an ignored `.agents/` is the
# Antigravity workspace its launcher rewrites before every run, `bin/` and `obj/` are what `dotnet build` recreates.
# One data row per name; a project's own outputs are `regenerable_ignored` (root-relative patterns).
_IGNORED_OUTPUT_NAMES = frozenset({".agents", "bin", "obj"})


# Godot writes these again on every import: an untracked `.import` sidecar beside an asset, and an import temp file.
_REGENERATED_UNTRACKED = (".import",)
_GODOT_IMPORT_TEMP = re.compile(r"\.import(?:\d+|~RF[0-9a-f]+)\.tmp$", re.I)


def _regenerated_untracked(entry: str) -> bool:
    return entry.endswith(_REGENERATED_UNTRACKED) or entry.rsplit("/", 1)[-1].lower() == _FOLDER_METADATA


def regenerated(line: str, entry: str) -> bool:
    """True for a status line a tool regenerates: an untracked `.import` file or `desktop.ini`, or an ignored Godot
    import temp file."""
    return ((line.startswith("?? ") and _regenerated_untracked(entry))
            or (line.startswith("!! ") and bool(_GODOT_IMPORT_TEMP.search(entry))))


def regenerable_segments(parts) -> bool:
    """True when a path's components hold a regenerable-cache segment or adjacent pair, compared without case.
    The one list: this rule and the delete guard's cache allow both read it."""
    lowered = [p.lower() for p in parts]
    return (any(seg.lower() in lowered for seg in _REGENERABLE_SEGMENTS)
            or any(pair in _REGENERABLE_PAIRS for pair in zip(lowered, lowered[1:])))


def regenerable_when_ignored(parts) -> bool:
    """`regenerable_segments`, plus the `_IGNORED_OUTPUT_NAMES`, for an entry git already reports ignored (a `!!`
    status line, an `ls-files --ignored` row): there the ignore is the observed fact."""
    return regenerable_segments(parts) or names_ignored_output(parts)


def _first_output_name(parts) -> int | None:
    return next((i for i, p in enumerate(parts) if p.lower() in _IGNORED_OUTPUT_NAMES), None)


def names_ignored_output(parts) -> bool:
    """True when a path's parts hold an `_IGNORED_OUTPUT_NAMES` folder: the cheap test before git is asked."""
    return _first_output_name(parts) is not None


def holds_only_ignored_output(root: Path, parts: list[str]) -> bool:
    """True when `parts` (below checkout `root`) lies in an `_IGNORED_OUTPUT_NAMES` folder and git sees no work under
    it: no tracked file and no untracked unignored file. An ancestor ignored for its own reasons (scratch, a clone)
    does not count, so the name's own ignore is what decides; git failing denies."""
    first = _first_output_name(parts)
    if first is None:
        return False
    if first and _git(["check-ignore", "-q", "--", "/".join(parts[:first])], root) is not None:
        return False
    return _holds_no_git_work(root, parts)


def _holds_no_git_work(root: Path, parts: list[str]) -> bool:
    """True when git sees no tracked and no untracked unignored file at or under `parts`; git failing is False.
    `parts` may arrive lowercased (the delete guard's do) while git's pathspecs compare case, so git is asked for
    the disk's spelling, without case where `normcase` folds it: `icase` alone folds only ASCII, and the disk's
    spelling alone misses an index that records another case."""
    spelled = os.path.relpath(os.path.realpath(os.path.join(root, *parts)), os.path.realpath(root)).replace(os.sep, "/")
    magic = "literal,icase" if os.path.normcase("A") != "A" else "literal"
    # an inherited GIT_LITERAL_PATHSPECS would read the magic as part of the name and report no work
    return _git(["--no-literal-pathspecs", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                 ":(%s)%s" % (magic, spelled)], root) == ""


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _adaptation(project_root) -> dict:
    """The project's `adaptation.json` as a dict; an absent, unreadable or non-object file is `{}`."""
    path = Path(project_root) / ".claude" / "skills" / "project_subsystems" / "adaptation.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def project_data(*keys):
    """The floor's one reader of project values: the entry under `keys` in this checkout's `adaptation.json`, or
    None. A stdlib read on purpose: the floor does not import `tools/adaptation.py`, so a fault there cannot deny
    every call. The caller validates the shape and keeps what is well formed, so a broken file only narrows."""
    value = _adaptation(PROJECT_ROOT)
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def project_patterns(project_root: Path) -> tuple[str, ...]:
    """The project's `adaptation.json` `regenerable_ignored` patterns. A non-list, an unreadable file and an entry
    that is empty, absolute, climbs with `..` or opens with a wildcard contribute nothing, so a broken list only
    narrows what may go."""
    listed = _adaptation(project_root).get("regenerable_ignored")
    return tuple(p for p in (listed if isinstance(listed, list) else [])
                 if isinstance(p, str) and p and not p.startswith(("/", "*", "\\")) and ".." not in p.split("/")
                 and ":" not in p)


def _listed(entry: str, patterns: tuple[str, ...]) -> int | None:
    """How many leading segments of `entry` make the first prefix `patterns` lists, None when none is. `fnmatch`
    drops case where `normcase` does, so every delete path reads the list alike."""
    parts = entry.split("/")
    return next((n for n in range(1, len(parts) + 1)
                 if any(fnmatch("/".join(parts[:n]), pattern) for pattern in patterns)), None)


def holds_only_listed_output(root: Path, parts: list[str], patterns: tuple[str, ...]) -> bool:
    """True when `parts` (below checkout `root`) is, or lies in, an entry `patterns` (`project_patterns`) lists that
    git observes as ignored, and git sees no work under it (`_holds_no_git_work`); git failing denies."""
    listed = _listed("/".join(parts), patterns)
    if listed is None or _git(["check-ignore", "-q", "--", "/".join(parts[:listed])], root) is None:
        return False
    return _holds_no_git_work(root, parts)


def _only_listed_files(path: Path, entry: str, patterns: tuple[str, ...]) -> bool:
    """True when every file under the ignored directory `path` (`entry` from the checkout root) is listed; git
    reports an ignored directory as one line. A link inside it is a loss: it is not followed."""
    if not patterns or path.is_symlink() or not path.is_dir():
        return False
    try:
        with os.scandir(path) as children:
            for child in children:
                name = entry + "/" + child.name
                if _listed(name, patterns):
                    continue
                if child.is_symlink() or not child.is_dir(follow_symlinks=False) \
                        or not _only_listed_files(Path(child.path), name, patterns):
                    return False
    except OSError:
        return False
    return True


def _holds_no_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    try:
        return not any(p.is_file() or p.is_symlink() for p in path.rglob("*"))
    except OSError:
        return False


def empty_leftover(path: str) -> bool:
    """True when `path` is a directory holding no file and no `.git` at any depth: an interrupted removal's empty
    shell, which loses nothing."""
    root = Path(path)
    return _holds_no_file(root) and not any(p.name == ".git" for p in root.rglob("*"))


# `.claude/tmp` holds the owner's loose files beside the folders a proof plants there. Only a folder whose name a proof
# builds from `PROOF_PLANT_PREFIX`, a kind and `tempfile.mkdtemp`'s eight-character suffix is a proof's own fixture.
PROOF_PLANT_PREFIX = "pe_absent_"
_PROOF_PLANT = re.compile("^" + re.escape(PROOF_PLANT_PREFIX) + r"[a-z]+_[a-z0-9_]{8}$")
# The id git gives a tree with no entry, per object format (SHA-1, SHA-256).
_EMPTY_TREES = frozenset({"4b825dc642cb6eb9a060e54bf8d69288fbee4904",
                          "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"})


def is_proof_plant(name: str) -> bool:
    """True when `name`, a folder directly under a checkout's `.claude/tmp`, is one a proof planted."""
    return bool(_PROOF_PLANT.match(name))


def _holds_only_empty_commits(repo: Path) -> bool:
    """A standalone repository with no remote, no changed or untracked file, whose every commit has the empty tree:
    a proof's `git commit --allow-empty` fixture, which loses only messages."""
    if not (repo / ".git").is_dir() or _git(["remote"], repo) != "":
        return False
    if _git(["status", "--porcelain", "--untracked-files=all"], repo) != "":
        return False
    trees = _git(["log", "--all", "--format=%T"], repo)
    return trees is not None and all(line in _EMPTY_TREES for line in trees.split())


def is_plant_exhaust(path: Path) -> bool:
    """True when `path` is a proof's planted folder that is no link and holds no git repository at any depth except
    one `_holds_only_empty_commits`. A folder that cannot be read is not exhaust."""
    if not is_proof_plant(path.name) or path.is_symlink():
        return False
    try:
        for here, dirs, files in os.walk(path, followlinks=False):
            if ".git" in files:
                return False
            if ".git" in dirs:
                if not _holds_only_empty_commits(Path(here)):
                    return False
                dirs.remove(".git")
    except OSError:
        return False
    return True


def _scratch_start(parts: list[str]) -> int | None:
    """The index just past the first `.claude/scratch` or `.claude/tmp` pair in `parts`, or None."""
    for index, pair in enumerate(zip(parts, parts[1:])):
        if pair in ((".claude", "scratch"), (".claude", "tmp")):
            return index + 2
    return None


def _names_no_commit(git_dir: Path) -> bool:
    """A `.git` directory git cannot open (no `HEAD`) that holds no ref: only loose objects remain, which no commit
    names. A directory that cannot be read is not judged empty."""
    if (git_dir / "HEAD").exists() or (git_dir / "packed-refs").exists():
        return False
    try:
        return not any(p.is_file() or p.is_symlink() for p in (git_dir / "refs").rglob("*"))
    except OSError:
        return False


def _is_stray_pointer(folder: Path) -> bool:
    """True when `folder`'s `.git` file names an admin directory that holds a `gitdir` record and git registers that
    record to another path that still exists: the folder is a copy of that checkout's pointer and no worktree of
    anyone's, so it is judged by its files. A pointer or admin directory that cannot be read, one with no `gitdir`
    record (a submodule's store), or a recorded path that is gone (a worktree moved by hand) is not stray: the folder
    keeps the reading of a linked worktree."""
    try:
        text = (folder / ".git").read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir:"):
            return False
        admin = Path(text[len("gitdir:"):].strip())
        admin = admin if admin.is_absolute() else folder / admin
        recorded = Path((admin / "gitdir").read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        return False
    recorded = recorded if recorded.is_absolute() else admin / recorded
    return recorded.exists() and not _same_path(recorded.resolve(), (folder / ".git").resolve())


def _stray_folder_files(work_tree: Path, entry: str) -> list[str] | None:
    """The entries git would list inside `entry` (a folder it lists as one nested repository) when that folder is a
    stray pointer (`_is_stray_pointer`), else None. Each file is its path from `work_tree`; a repository deeper in that
    is no stray pointer stays one entry ending in `/`. The stray folder's own `.git` pointer holds no work."""
    top = work_tree / entry.rstrip("/")
    if not (top / ".git").is_file() or not _is_stray_pointer(top):
        return None
    found: list[str] = []
    try:
        for here, dirs, files in os.walk(top, followlinks=False):
            rel = Path(os.path.relpath(here, work_tree)).as_posix()
            if here != str(top) and (".git" in dirs or (".git" in files and not _is_stray_pointer(Path(here)))):
                found.append(rel + "/")
                dirs[:] = []
                continue
            found.extend(rel + "/" + name for name in files if name != ".git")
    except OSError:
        return None
    return found


class Stepped(str):
    """A reason whose text already ends with the step that clears it. The type is the fact (a caller reads
    `isinstance`, never the words), so a caller adding a generic step skips it and a path that spells "then retry"
    still gets one."""


def _carry(text: str, reason: str) -> str:
    """`text` built from `reason`, stepped when `reason` is."""
    return Stepped(text) if isinstance(reason, Stepped) else text


def _session_folder(name: str, folder: bool) -> str | None:
    if name == ".git":
        return Stepped("holds a git repository that is not a clean pushed clone (move it outside what you delete, then retry)")
    if folder and ANY_SESSION_ID.search(name):
        return Stepped("holds another session's output folder (move it outside what you delete, then retry)")
    return None


def scratch_problem(entry: str, root: Path | None = None, project_root: Path | None = None) -> str | None:
    """Why an ignored `.claude/scratch` or `.claude/tmp` entry (`entry`, from the checkout `root`) keeps the delete
    denied, or None when it is a job's own output: no link, no folder named by a session id (that session's output;
    a file a session id names is no folder), no loose file directly in a `.claude/scratch` (evidence, not a job's
    output folder), and no git repository except a clean pushed standalone clone or a `.git` that names no commit. A
    folder a proof planted under `.claude/tmp` (`is_plant_exhaust`) is its own fixture. Without `root`, the entry's
    name alone is judged."""
    parts = entry.split("/")
    start = _scratch_start(parts)
    if start is None:
        return None
    if parts[start - 1] == "tmp" and start < len(parts) and is_proof_plant(parts[start]) \
            and (root is None or is_plant_exhaust(root.joinpath(*parts[:start + 1]))):
        return None
    leaf_is_file = root is not None and (root / entry).is_file()
    for index, name in enumerate(parts[start:], start):
        reason = _session_folder(name, folder=not (leaf_is_file and index == len(parts) - 1))
        if reason:
            return reason
        if index == start == len(parts) - 1 and parts[start - 1] == "scratch" and (root is None or leaf_is_file):
            return Stepped("is a loose file in the scratch folder, not a job output folder: move it into a folder under the main checkout's .claude/scratch/, then retry")
    if root is None:
        return None
    top = root / entry
    if top.is_symlink():
        return "is a link, so its contents cannot be judged"
    if not top.is_dir():
        return None
    try:
        for here, dirs, files in os.walk(top, followlinks=False):
            rel = os.path.relpath(here, root).replace("\\", "/")
            if rel.endswith(".claude/tmp"):  # a proof's planted folder is its own fixture, never walked
                dirs[:] = [d for d in dirs if not is_plant_exhaust(Path(here) / d)]
            if ".git" in files and _is_stray_pointer(Path(here)):
                files = [name for name in files if name != ".git"]  # judged by its files, like any folder
            if ".git" in dirs and _names_no_commit(Path(here) / ".git"):
                dirs.remove(".git")
            if ".git" in files or ".git" in dirs:
                why = repository_problem(Path(here), project_root, root)
                if why is None:
                    dirs[:] = []  # a clean repository's own ignored files were judged; do not descend
                    continue
                return _carry(rel + " " + why, why)
            direct_scratch = rel.split("/")[-2:] == [".claude", "scratch"]
            for name, folder in [(d, True) for d in dirs] + [(f, False) for f in files]:
                reason = _session_folder(name, folder)
                if reason:
                    return _carry(rel + "/" + name + " " + reason, reason)
                if direct_scratch and not folder:
                    return Stepped(rel + "/" + name + " is a loose file in the scratch folder, not a job output folder: move it into a folder under the main checkout's .claude/scratch/, then retry")
            for name in dirs:
                if (Path(here) / name).is_symlink():
                    return rel + "/" + name + " is a link, so its contents cannot be judged"
    except OSError:
        return "cannot read the job scratch tree"
    return None


def _status_entry(line: str) -> str:
    entry = line[3:]
    if len(entry) > 1 and entry[0] == entry[-1] == '"' and "\\" not in entry:
        entry = entry[1:-1]  # git quotes a path holding a space; an escaped path stays quoted and denies
    return entry.rstrip("/")


def losses(status: str, root: Path, patterns: tuple[str, ...] = (), project_root: Path | None = None,
           own: bool = False) -> list[str]:
    """Every `git status --porcelain --ignored=matching` line whose deletion loses work, with the scratch reason
    when one applies. A tracked file missing from the checkout (` D`), Godot's regenerated output (`regenerated`) and
    an ignored regenerable entry lose nothing; in a worktree this session created (`own`) no ignored entry does."""
    out = []
    for line in status.splitlines():
        entry = _status_entry(line)
        if line.startswith(" D ") or regenerated(line, entry):
            continue
        if line.startswith("!! "):
            parts = entry.split("/")
            if (own or regenerable_when_ignored(parts) or _listed(entry, patterns) or _holds_no_file(root / entry)
                    or _only_listed_files(root / entry, entry, patterns)):
                continue
            problem = scratch_problem(entry, root, project_root)
            if problem is None and _scratch_start(parts) is not None:
                continue
            out.append(_carry(line + " (" + problem + ")", problem) if problem else line)
            continue
        out.append(line)
    return out


_LOSS_LIST_CAP = 8


def _format_losses(found: list[str]) -> str:
    """The losses as one list for a deny: the first `_LOSS_LIST_CAP`, then how many more."""
    more = len(found) - _LOSS_LIST_CAP
    return "; ".join(found[:_LOSS_LIST_CAP]) + (" (and %d more)" % more if more > 0 else "")


# --- Commits: on a remote, or landed on the default branch ---------------------------------------------------------
# Each candidate costs git work inside the decision's deadline; every real landing observed sat within 14 commits of
# the tip on its paths, and an older holder fails closed.
_HISTORY_SCAN = 20
_REAPPLY_SCAN = 8


def _head(repo: Path) -> tuple[str, str] | None:
    """HEAD's commit and tree from one read, or None."""
    ids = (_git(["rev-parse", "HEAD", "HEAD^{tree}"], repo) or "").split()
    return (ids[0], ids[1]) if len(ids) == 2 else None


def _patch_lines(repo: Path, rev: str) -> tuple[Counter, Counter] | None:
    """The added and removed lines of `rev`'s change from its one parent, or None for an unreadable diff."""
    text = _git(["diff", "--no-renames", "--no-color", "--no-ext-diff", "-U0", rev + "^", rev], repo)
    if text is None:
        return None
    added, removed, in_hunk = Counter(), Counter(), False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif not in_hunk:
            in_hunk = line.startswith("@@")
        elif line.startswith("+"):
            added[line[1:]] += 1
        elif line.startswith("-"):
            removed[line[1:]] += 1
    return added, removed


def _raw_blocks(out: str) -> list[tuple[str, list[str]]]:
    """`diff-tree --stdin --raw` output as one `(header, raw lines)` pair per header it printed."""
    blocks: list[tuple[str, list[str]]] = []
    for line in out.splitlines():
        if line.startswith(":"):
            if blocks:
                blocks[-1][1].append(line)
        elif line.strip():
            blocks.append((line.strip(), []))
    return blocks


def _changes(repo: Path, commits: list[str]) -> dict[str, dict[str, tuple[str, str]]] | None:
    """`{commit: {path: (status, new object id)}}`, each commit's own change from one read: `diff-tree` reports the
    paths of a commit with one parent and nothing for a merge or a root commit. None when git cannot say."""
    if not commits:
        return {}
    out = _git(["diff-tree", "--stdin", "-r", "--no-renames", "--raw"], repo,
               stdin="".join(commit + "\n" for commit in commits))
    if out is None:
        return None
    found: dict[str, dict[str, tuple[str, str]]] = {}
    for commit, lines in _raw_blocks(out):
        rows = found.setdefault(commit, {})
        for line in lines:
            meta, _, path = line.partition("\t")
            fields = meta.split()
            if len(fields) == 5:
                rows[path] = (fields[4], fields[3])
    return found


def _merge_tree(repo: Path, *args: str) -> str | None:
    """The tree a three-way merge of `args` writes (merge drivers included), or None on a conflict or a failed read."""
    out = _git(["merge-tree", "--write-tree", *args], repo)
    return out.split("\n", 1)[0].strip() if out else None


def _has_tree(repo: Path, rev: str, tree: str | None) -> bool:
    return bool(tree) and (_git(["rev-parse", rev + "^{tree}"], repo) or "").strip() == tree


def _reapplied(repo: Path, ref: str, commit: str, parents: list[str], change: dict[str, tuple[str, str]]) -> bool:
    """`commit` (with its `parents` and its `_changes` row) has a twin on `ref`, on a different base: a commit that
    changed the same paths with the same added and removed lines, or one whose tree is `commit` replayed onto its
    parent, as a rebase writes it (the patch differs where the new base already had part of it, or a merge driver
    placed a row beside other rows). Candidates come from the commit's new-file blobs, else from the changed path
    `ref` touched least."""
    paths = set(change)
    if len(parents) != 1 or not paths:
        return False
    candidates: set[str] = set()
    for path, (status, blob) in change.items():
        if status == "A" and not path.startswith('"'):  # a name git quoted resolves in no revision
            found = _git(["log", "--format=%H", "--no-color", "--find-object=" + blob, ref, "--", path], repo)
            candidates.update((found or "").split())
    if not candidates:
        counts = []
        for path in sorted(paths, key=lambda p: change[p][0] != "A"):
            count = (_git(["rev-list", "--count", ref, "--", path], repo) or "").strip()
            if not count.isdigit() or count == "0":
                return False  # unreadable, or the least-touched path has no commit on `ref` to list
            counts.append((int(count), path))
        listing = _git(["rev-list", "--max-count=%d" % _REAPPLY_SCAN, ref, "--", min(counts)[1]], repo)
        candidates.update((listing or "").split())
    others = sorted(candidates - {commit})
    theirs = _changes(repo, others) if others else None
    if theirs is None:
        return False
    mine = _patch_lines(repo, commit)
    if mine is not None and any(set(theirs.get(other, {})) == paths and _patch_lines(repo, other) == mine
                                for other in others):
        return True
    # A merge or root commit has no `_changes` row, and a twin's paths never exceed the commit's.
    return any(theirs.get(other) and set(theirs[other]) <= paths
               and _has_tree(repo, other, _merge_tree(repo, "--merge-base=" + commit + "^", other + "^", commit))
               for other in others)


def commits_landed(repo: Path, tip: str, ref: str) -> bool:
    """`ref` holds every commit of `tip` on its own, so dropping the last ref to `tip` loses no change: an ordinary
    commit by its patch or a re-application (`_reapplied`), a two-parent merge by being the automatic merge of its
    parents. No net-content tier, unlike `_landed_on`: a change the branch made and undid is still only here."""
    unique = _git(["rev-list", "--parents", tip, "--not", ref], repo)
    unpicked = None if unique is None else _git(
        ["rev-list", "--cherry-pick", "--right-only", "--no-merges", ref + "..." + tip], repo)
    if unpicked is None:
        return False
    left = unpicked.split()
    own = _changes(repo, left)
    if own is None:
        return False
    for commit, *parents in (line.split() for line in unique.splitlines()):
        if len(parents) > 1:
            if len(parents) != 2 or not _has_tree(repo, commit, _merge_tree(repo, *parents)):
                return False
        elif commit in left and not _reapplied(repo, ref, commit, parents, own.get(commit, {})):
            return False
    return True


def _held_by_history(repo: Path, ref: str, paths: list[str]) -> bool:
    """One of the last `_HISTORY_SCAN` commits on `ref` touching `paths` carries HEAD's content for every one. One
    `diff-tree` read compares each commit's tree with HEAD's. `paths` come from the porcelain `git diff`, so a
    submodule pointer its ignore settings hide is never among them."""
    listing = _git(["rev-list", "--format=%T", "--max-count=%d" % _HISTORY_SCAN, ref, "--", *paths], repo)
    trees = [line for line in (listing or "").splitlines() if line and not line.startswith("commit ")]
    head = _head(repo) if trees else None
    if head is None:
        return False
    out = _git(["diff-tree", "--stdin", "-r", "--no-renames", "--raw", "--", *paths], repo,
               stdin="".join("%s %s\n" % (tree, head[1]) for tree in trees))
    blocks = _raw_blocks(out or "")
    return len(blocks) == len(trees) and any(not changed for _header, changed in blocks)


def _patch_tiers(repo: Path, ref: str, patches: bool = True) -> tuple[bool | None, list[list[str]] | None]:
    """`(held, rows)`. `rows` are HEAD's commits off `ref`, each `[commit, parent...]`, or None when unread. `held` is
    True when HEAD is reachable from `ref` or, when `patches`, every one of those commits' patch is on it and none is
    a merge; False when the reads show neither; None when a read failed."""
    unique = _git(["rev-list", "--parents", "HEAD", "--not", ref], repo)
    if unique is None:
        return None, None
    rows = [line.split() for line in unique.splitlines()]
    if not rows:
        return True, rows
    if not patches or any(len(row) > 2 for row in rows):
        return False, rows
    picked = _git(["rev-list", "--cherry-pick", "--right-only", "--no-merges", ref + "...HEAD"], repo)
    return (None if picked is None else picked == ""), rows


def _landed_on(repo: Path, ref: str, tree: str | None = None, patches: bool = True) -> bool:
    """Every HEAD commit's work is on `ref` (whose tree is `tree` when the caller read it), cheapest test first: HEAD
    is reachable from it; each commit's patch is on it and none is a merge (a cherry-pick, a rebased lane; skipped
    unless `patches`); no file the branch changed since the merge base differs from it (a squash); a merge of HEAD
    into it changes nothing; a commit on it carries HEAD's content for every changed path; or each of HEAD's commits
    is a re-application of one on it."""
    held, rows = _patch_tiers(repo, ref, patches)
    if held:
        return True
    changed = _git(["diff", "--name-only", "--no-renames", "-z", ref + "...HEAD"], repo)
    if changed is None:
        return False
    paths = [path for path in changed.split("\0") if path]
    differs = _git(["diff", "--name-only", "--no-renames", "-z", ref, "HEAD"], repo)
    if differs is not None and not set(paths) & (set(differs.split("\0")) - {""}):
        return True
    if not paths:
        return False
    merged = _merge_tree(repo, ref, "HEAD")
    want = (tree or _git(["rev-parse", ref + "^{tree}"], repo)) if merged else None
    if merged and want and merged == want.strip():
        return True
    if _held_by_history(repo, ref, paths):
        return True
    own = _changes(repo, [row[0] for row in rows or []])
    return (rows is not None and own is not None
            and all(_reapplied(repo, ref, row[0], row[1:], own.get(row[0], {})) for row in rows))


def _default_refs(repo: Path, local_default: bool) -> dict[str, str | None]:
    """`{ref: its tree, when read}` for the remote's default branch, and before it the local default branch when
    `local_default`. The remote's is dropped when both name one commit: every read of `_landed_on` depends only on
    the ref's commit, so it would answer the same."""
    default = (_git(["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"], repo) or "").strip()
    if not default:
        return {}
    if not (local_default and "/" in default):
        return {default: None}
    local = "refs/heads/" + default.split("/", 1)[-1]
    ids = (_git(["rev-parse", local + "^{commit}", default + "^{commit}", local + "^{tree}", default + "^{tree}"],
                repo) or "").split()
    if len(ids) == 4:
        mine, theirs, trees = ids[0], ids[1], {local: ids[2], default: ids[3]}
    else:  # a missing ref fails the shared read
        mine = (_git(["rev-parse", "--verify", "-q", local + "^{commit}"], repo) or "").strip()
        theirs = (_git(["rev-parse", "--verify", "-q", default + "^{commit}"], repo) or "").strip() if mine else ""
        trees = {}
    if not mine:
        return {default: None}
    return {ref: trees.get(ref) for ref in [local] + ([default] if theirs != mine else [])}


def _pushed(repo: Path, reasons: list[str], prefix: str = "", also: Path | None = None,
            local_default: bool = False, preserved=None) -> bool:
    """Every HEAD commit is on a remote, or its work is on the remote's default branch (`_landed_on`). `also` is the
    main checkout's copy of the same submodule: a worktree's submodule clone keeps its own remote refs, which go stale.
    `local_default` (a worktree of the project, whose branches outlast it in the shared repository) also accepts
    work on the local default branch. `preserved()` accepts a HEAD that a saved copy holds instead."""
    out = _git(["rev-list", "HEAD", "--not", "--remotes"], repo)
    if out is None:
        reasons.append(prefix + "cannot verify HEAD reachability")
        return False
    if not out.strip():
        return True
    head = _head(repo) if also is not None else None
    if head and (_git(["branch", "-r", "--contains", head[0]], also) or "").strip():
        return True
    if preserved is not None and preserved():
        return True
    refs = list(_default_refs(repo, local_default).items())
    for index, (ref, tree) in enumerate(refs):
        # A ref whose history lies inside the first one's holds no patch the first lacks, so when the first holds
        # neither HEAD nor every patch, neither does this one, and its patch scan (the costliest read) is skipped.
        patches = not (index and _patch_tiers(repo, refs[0][0])[0] is False
                       and _git(["merge-base", "--is-ancestor", ref, refs[0][0]], repo) == "")
        if _landed_on(repo, ref, tree, patches):
            return True
    reasons.append(prefix + "HEAD " + (_git(["rev-parse", "--short", "HEAD"], repo) or "(unreadable)").strip()
                   + " is on no remote branch" + (" (save a bundle of its refs under .claude/scratch named for the "
                                                  "worktree, then retry)" if preserved is not None
                                                  else " (push it to a remote, then retry)"))
    return False


# --- Standalone clones under scratch -------------------------------------------------------------------------------
def clone_reasons(target: Path, project_root: Path | None = None, deleting: Path | None = None) -> list[str]:
    """Why deleting the repository at `target` loses work, or [] when it loses nothing: a saved copy under the
    project's `.claude/scratch` holds everything it would lose (`_saved_copy_holds`; `deleting` is the whole delete,
    default `target`), it is a leftover checkout one store holds (`_orphan_verdict`), or it is a standalone clone that
    loses nothing (`_clone_loss`). Each reason ends with the step that removes it."""
    if project_root is not None and _saved_copy_holds(target, project_root, deleting):
        return []
    if (target / ".git").is_dir():
        why = _clone_loss(target, project_root, deleting)
        return [] if why is None else [why]
    if project_root is not None and _orphan_admin(target) is not None:
        found: list[str] = []
        return [] if _orphan_verdict(target, project_root.resolve(), found) else found
    if not (target / ".git").is_file():
        return ["target is not a standalone clone (no .git directory)"]
    step = remove_step(target)
    if step:
        return [Stepped("target is a linked worktree, not a standalone clone (remove it with git, which keeps its "
                        "commits: %s; then retry)" % step)]
    if _is_stray_pointer(target):
        return [Stepped("target is not a standalone clone: its .git file names another checkout's git directory "
                        "(delete that one file, then retry, and the folder is judged by its files)")]
    return [Stepped("target is not a standalone clone (its .git is a file)"
                    + _save_step(target, project_root, deleting))]


def _clone_loss(target: Path, project_root: Path | None, deleting: Path | None) -> str | None:
    """Why the standalone clone at `target` loses work, with its step, or None: it loses nothing when it is its own top
    level with one worktree, a remote unless it has no commit, a status listing only regenerable entries, no stash, and
    no commit any ref or HEAD reaches that is off every remote-tracking ref and absent from the store of every remote
    on this machine (`_held_by_local_remote`)."""
    unread = " (git cannot read it, so no copy can be verified: leave it and report it to your dispatcher or the owner)"
    top = _git(["rev-parse", "--show-toplevel"], target)
    try:
        if top is None or not _same_path(Path(top.strip()).resolve(strict=True), target):
            return Stepped("target is not its own repository root" + unread)
    except OSError:
        return Stepped("target is not its own repository root" + unread)

    def lose(why: str) -> str:
        return Stepped(why + _save_step(target, project_root, deleting))

    worktrees = _git(["worktree", "list", "--porcelain"], target)
    if worktrees is None or sum(1 for line in worktrees.splitlines() if line.startswith("worktree ")) != 1:
        return lose("clone has linked worktrees")
    remotes = _git(["remote"], target)
    if (not remotes or not remotes.strip()) and _git(["rev-list", "--all", "-n", "1"], target) != "":
        return lose("clone has no remote")
    status = _git(["status", "--porcelain", "--untracked-files=all", "--ignored=matching"], target)
    if status is None:
        return Stepped("cannot read clone status" + unread)
    found = losses(status, target, project_root=project_root)
    if found:
        return lose("clone has local files or changes: " + found[0])
    if _git(["stash", "list"], target) != "":
        return lose("clone has a stash")
    off_remote = _git(["rev-list", "--all", "--not", "--remotes"], target)  # `--all` holds a detached HEAD
    if off_remote is None or (off_remote.strip() and not _held_by_local_remote(target, off_remote.split(),
                                                                             deleting or target)):
        return lose("clone has commits on no remote branch")
    return None


def repository_problem(repo: Path, project_root: Path | None, deleting: Path) -> str | None:
    """None when the delete of `deleting` loses nothing the repository at `repo` (a folder holding `.git`) keeps, else
    why, with the step. A stray `.git` pointer keeps nothing: its folder is judged by its files."""
    if not (repo / ".git").is_dir() and _is_stray_pointer(repo):
        return None
    why = clone_reasons(repo, project_root, deleting)
    if not why:
        return None
    kind = ("holds a git repository that loses work: " if (repo / ".git").is_dir()
            else "holds a linked worktree, not a clean pushed clone: ")
    text = kind + "; ".join(why)
    return Stepped(text) if all(isinstance(each, Stepped) for each in why) else text


def unsaved_repositories(target: Path, project_root: Path, cap: int) -> list[str]:
    """One `<repository> <why and step>` per repository at or below `target` whose delete loses work
    (`repository_problem`), so one deny names every step. A tree of more than `cap` entries outside repositories is
    not judged."""
    found: list[str] = []
    seen = 0
    for here, dirs, files in os.walk(target, followlinks=False):
        repo = Path(here)
        if ".git" in dirs and _names_no_commit(repo / ".git"):
            dirs.remove(".git")
        if ".git" in dirs or ".git" in files:
            why = repository_problem(repo, project_root, target)
            if why is not None:
                found.append(repo.as_posix() + " " + why)
                dirs[:] = []
                continue
            if ".git" in dirs or not _is_stray_pointer(repo):
                dirs[:] = []
                continue
        seen += len(dirs) + len(files)
        if seen > cap:
            return found + [target.as_posix() + " holds more entries than the floor searches for repositories: delete "
                            "its subfolders one at a time, then it"]
    return found


def _held_by_local_remote(repo: Path, commits: list[str], deleting: Path) -> bool:
    """True when the store of one of `repo`'s remotes that is a folder on this machine, outside `deleting` and not
    `_disposable`, holds every commit in `commits`: a tag or branch copied from a local repository is still there."""
    names = (_git(["remote"], repo) or "").split()
    for name in names:
        url = (_git(["remote", "get-url", name], repo) or "").strip()
        if url.startswith("file://"):
            url = url[len("file://"):]
            url = url[1:] if re.match(r"/[A-Za-z]:", url) else url
        if not url or not os.path.isdir(url):
            continue
        store = _usable_store(_git_dir_on_disk(Path(url)), deleting, None)
        if store is None:
            continue
        held = _git(["cat-file", "--batch-check"], repo, "\n".join(commits) + "\n", env={"GIT_DIR": str(store)})
        rows = (held or "").splitlines()
        if held is not None and len(rows) == len(commits) and not any(row.endswith(" missing") for row in rows):
            return True
    return False


def _literal(token: str) -> str | None:
    """Why `token` cannot name a delete target this rule judges, or None for a literal path."""
    if not token or _UNSAFE_PATH_CHARS.search(token):
        return "target is not a literal path"
    parts = [p for p in token.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return "target contains path traversal or has no path"
    return None


def _scratch_clone_path(target: Path, project_root: Path) -> bool:
    """`target` lies strictly under a `.claude/scratch` of the project or of one of its linked worktrees."""
    for parent in target.parents:
        if parent.name == "scratch" and parent.parent.name == ".claude":
            holder = parent.parent.parent
            if _same_path(holder, project_root):
                return True
            return _same_path(holder.parent, project_root / ".claude" / "worktrees")
    return False


def _scratch_clone_target(token: str, cwd: str, project_root: str) -> Path | None:
    if _literal(token):
        return None
    try:
        target = Path(resolve_cd(cwd, token)).resolve(strict=True)
        root = Path(project_root).resolve(strict=True)
    except OSError:
        return None
    return target if _scratch_clone_path(target, root) else None


def is_regenerable_clone(token: str, cwd: str, project_root: str, reasons: list[str] | None = None) -> bool:
    """True only when `token` names a standalone clone under a project or worktree `.claude/scratch` whose deletion
    loses nothing (`clone_reasons`). `reasons` receives the first failed condition."""
    reasons = [] if reasons is None else reasons
    why = _literal(token)
    if why:
        reasons.append(why)
        return False
    found = _scratch_clone_target(token, cwd, project_root)
    if found is None:
        reasons.append("target is not inside a .claude/scratch of the project or its worktrees")
        return False
    why = clone_reasons(found, Path(project_root))
    reasons.extend(why[:1])
    return not why


# --- Saved copies (v1 `_regenerable_clone._saved_copy_holds`) --------------------------------------------------------
# A saved copy is a file under the project's `.claude/scratch` in one of these formats whose name carries the
# target's directory name; the name only narrows candidates, and every check below reads the artifact's content.
_SAVED_COPY_SUFFIXES = (".bundle", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
                        ".patch", ".diff")
# Files at most this many path components below `.claude/scratch`: the deepest copy observed is a job's `bundles/`,
# and a scandir walk to that depth measured 1.3 s over a 4,616-directory scratch.
_SAVED_COPY_LEVELS = 3


def _unique(repo: Path) -> str:
    """`repo`'s folder name plus a digest of its path: two repositories of one name never share a saved copy."""
    return "%s.%s" % (repo.name, hashlib.sha256(os.path.normcase(str(repo)).encode()).hexdigest()[:8])


def _pointed_admin(folder: Path) -> Path | None:
    """The directory `folder`'s `.git` file names, or None when it names none."""
    try:
        text = (folder / ".git").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("gitdir:"):
        return None
    admin = Path(text[len("gitdir:"):].strip())
    return admin if admin.is_absolute() else folder / admin


def remove_step(repo: Path) -> str | None:
    """The commands that remove the live linked worktree at `repo` with git, keeping its commits, in order: a branch for
    a detached HEAD no ref holds, its changes committed, then `git worktree remove`. None when `repo` is no live linked
    worktree (its `.git` file names no `<git dir>/worktrees/<name>` that exists, or names one git registers elsewhere)."""
    admin = _pointed_admin(repo)
    if admin is None or admin.parent.name != "worktrees" or not admin.is_dir() or _is_stray_pointer(repo):
        return None
    where = repo.as_posix()
    steps = []
    held = (_git(["symbolic-ref", "-q", "HEAD"], repo) or "").strip()
    if not held and _git(["rev-list", "HEAD", "--not", "--branches", "--tags", "--remotes"], repo) != "":
        steps.append('`git -C "%s" switch -c keep/%s`' % (where, _unique(repo)))
    status = _git(["status", "--porcelain", "--untracked-files=all", "--ignored=matching"], repo)
    found = None if status is None else losses(status, repo)
    if found is None or any(not line.startswith("!! ") for line in found):
        steps.append("commit its changes")
    if found and any(line.startswith("!! ") for line in found):
        steps.append("move out the ignored files worth keeping (the removal deletes them)")
    steps.append('`git -C "%s" worktree remove "%s"`' % (admin.parent.parent.as_posix(), where))
    return ", then ".join(steps)


def _save_step(repo: Path, project_root: Path | None, deleting: Path | None = None) -> str:
    """The deny's next step for a repository `_saved_copy_holds` judges, in the order to run it: each linked worktree
    removed, a ref for each older stash (a bundle carries refs alone), the bundle for its commits where it has any (a
    tar alone never saves a commit no remote holds) and the tar of the whole folder for its files."""
    scratch = (project_root / ".claude" / "scratch").as_posix() if project_root else ".claude/scratch"
    dest, where = "%s/%s" % (scratch, _unique(repo)), repo.as_posix()
    listing = _git(["worktree", "list", "--porcelain"], repo) or ""
    others = [Path(line[9:]) for line in listing.splitlines() if line.startswith("worktree ")][1:]
    steps = [remove_step(spot) or '`git -C "%s" worktree prune`' % where for spot in others]
    stashes = (_git(["log", "-g", "--format=%H", "refs/stash", "--"], repo) or "").split()
    steps += ['`git -C "%s" update-ref refs/keep/stash%d "stash@{%d}"`' % (where, n, n) for n in range(1, len(stashes))]
    if (_git(["rev-list", "--all", "-n", "1"], repo) or "").strip():
        steps.append('`git -C "%s" bundle create "%s.bundle" --all`' % (where, dest))
    steps.append('`tar -C "%s" -cf - . > "%s.tar"`' % (where, dest))
    return " (save it, in this order: %s; then retry)" % ", then ".join(steps)


def _saved_copies(project_root: Path, stem: str, target: Path) -> list[Path]:
    """Files under the project's `.claude/scratch` whose name carries `stem` and whose suffix is a saved-copy format,
    never inside `target` (it dies with the delete)."""
    base = project_root / ".claude" / "scratch"
    if not base.is_dir():
        return []
    needle = stem.lower()
    found: list[Path] = []
    level: list[tuple[Path, int]] = [(base, 0)]
    while level:
        nxt: list[tuple[Path, int]] = []
        for here, depth in level:
            try:
                entries = list(os.scandir(here))
            except OSError:
                continue
            for entry in entries:
                path = Path(entry.path)
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name != ".git" and depth + 1 < _SAVED_COPY_LEVELS \
                                and not _same_path(path, target):
                            nxt.append((path, depth + 1))
                    elif (needle in entry.name.lower() and entry.name.lower().endswith(_SAVED_COPY_SUFFIXES)
                          and not any(_same_path(parent, target) for parent in path.parents)):
                        found.append(path)
                except OSError:
                    continue
        level = nxt
    return found


def _sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _tar_name(name: str) -> str:
    name = name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    return name.lstrip("/")


def _archive_contents(path: Path) -> dict[str, str] | None:
    """`{relative path: sha256}` for every regular file in a tar archive, with one shared top directory
    (`pubcopy/...`) removed. None when the file is not a readable tar or holds a link or unreadable entry."""
    try:
        with tarfile.open(path) as archive:
            members = [member for member in archive if member.isfile()]
            raw = [_tar_name(member.name) for member in members]
            tops = {name.split("/", 1)[0] for name in raw}
            cut = next(iter(tops)) + "/" if len(tops) == 1 and all("/" in name for name in raw) else ""
            contents: dict[str, str] = {}
            for member, name in zip(members, raw):
                handle = archive.extractfile(member)
                if handle is None or not name:
                    return None
                contents[name[len(cut):]] = hashlib.sha256(handle.read()).hexdigest()
        return contents
    except (OSError, tarfile.TarError):
        return None


def _archive_holds(path: Path, wanted: dict[str, str]) -> bool:
    contents = _archive_contents(path)
    return contents is not None and all(contents.get(rel) == digest for rel, digest in wanted.items())


def _patch_paths(path: Path, repo: Path) -> set[str] | None:
    """The paths a patch touches, or None when git cannot read it."""
    out = _git(["apply", "--numstat", "-z", str(path)], repo)
    if out is None:
        return None
    return {record.split("\t")[-1] for record in out.split("\0") if record.strip()}


def _patch_holds(path: Path, target: Path, wanted: set[str]) -> bool:
    """True when the patch covers exactly the target's changed paths and reverses cleanly from its working tree:
    applying it to the base commit reconstructs the target's content. The caller has already required every commit
    to be on a remote or in a bundle, so the base survives the delete."""
    return _patch_paths(path, target) == wanted and _git(["apply", "--reverse", "--check", str(path)],
                                                         target) is not None


def _bundle_covers(target: Path, bundle: Path, commits: list[str]) -> bool:
    """True when the bundle verifies against `target` and every commit is at or behind one of its heads."""
    if _git(["bundle", "verify", str(bundle)], target) is None:
        return False
    listing = _git(["bundle", "list-heads", str(bundle)], target)
    heads = [line.split()[0] for line in (listing or "").splitlines() if line.split()]
    if not heads:
        return not commits
    left = _git(["rev-list", "--stdin"], target, stdin="\n".join([*commits, "--not", *heads]) + "\n")
    return left is not None and not left.strip()


def _saved_copy_holds(target: Path, project_root: Path, deleting: Path | None = None) -> bool:
    """True when deleting `target` loses nothing: its git state survives the delete (every ref on a remote or in a
    bundle named for it, and for a `.git` file a repository lying outside `deleting`; a repository's linked worktrees
    must all lie inside `deleting`, each HEAD held like a ref and each worktree's losses counted), and every file
    `losses` reports is held by a saved copy under the project's `.claude/scratch`: a tar with the same files, or a
    patch covering exactly the target's changes that reverses cleanly from its tree. A clean tree has no file loss,
    so its refs decide it and no file copy is needed."""
    deleting = deleting or target
    copies = _saved_copies(project_root, target.name, deleting)  # a copy inside the delete dies with it
    bundles = [copy for copy in copies if copy.name.lower().endswith(".bundle")]
    copy_is_worktree = not (target / ".git").is_dir()
    if copy_is_worktree and not copies:
        return False  # with no saved copy, no branch below holds a linked worktree
    linked: list[Path] = []
    if copy_is_worktree:
        for flag in ("--git-dir", "--git-common-dir"):
            found = (_git(["rev-parse", "--path-format=absolute", flag], target) or "").strip()
            if not found or any(_same_path(Path(found), spot)
                                or any(_same_path(parent, spot) for parent in Path(found).parents)
                                for spot in (target, deleting)):
                return False  # the repository holding this copy goes with the delete
        off_remote = (_git(["rev-list", "HEAD", "--not", "--remotes"], target) or "").strip()
        required = off_remote.split()
    else:
        listing = _git(["worktree", "list", "--porcelain"], target)
        if listing is None:
            return False
        linked = [Path(line[9:]) for line in listing.splitlines() if line.startswith("worktree ")][1:]
        if any(not any(_same_path(parent, deleting) for parent in (spot, *spot.parents)) for spot in linked):
            return False  # a linked worktree outside the delete keeps its own state
        # `--all` holds a detached HEAD and the stash beside every branch and tag
        required = (_git(["rev-list", "--all", "--not", "--remotes"], target) or "").split()
        # an older stash sits on no ref, only in the stash's reflog, which no bundle of `--all` carries
        required += (_git(["log", "-g", "--format=%H", "refs/stash", "--"], target) or "").split()
        for spot in linked:
            required += (_git(["rev-list", "HEAD", "--not", "--remotes"], spot) or "").split()
    if required and not any(_bundle_covers(target, bundle, required) for bundle in bundles):
        return False  # a commit no remote holds dies with the target; only a bundle saves it
    wanted: dict[str, str] = {}
    patterns = project_patterns(project_root)
    inside = tuple(spot.as_posix().lower() + "/" for spot in linked)
    for tree in [target, *linked]:
        status = _git(["status", "--porcelain", "--untracked-files=all", "--ignored=matching"], tree)
        if status is None:
            return False
        for line in losses(status, tree, patterns=patterns):
            entry = line[3:].split(" (")[0]
            if len(entry) > 1 and entry[0] == entry[-1] == '"' and "\\" not in entry:
                entry = entry[1:-1]
            # a linked worktree's files are judged by its own status
            if not _digest_files(tree / entry.rstrip("/"), target, wanted, inside if tree is target else ()):
                return False
    if not wanted:
        # no file loss: a non-worktree checkout's own .git holds its state; a linked worktree reaching here
        # with copies is not saved by them
        return not copy_is_worktree
    for copy in copies:
        name = copy.name.lower()
        if name.endswith(".bundle"):
            continue
        if name.endswith((".patch", ".diff")):
            if _patch_holds(copy, target, set(wanted)):
                return True
        elif _archive_holds(copy, wanted):
            return True
    return False


def _digest_files(path: Path, base: Path, wanted: dict[str, str], skip: tuple[str, ...] = ()) -> bool:
    """Adds `{path from base: sha256}` for the file at `path`, or every file below it whose lowercased POSIX path
    starts with none of `skip`, to `wanted`. False when `path` names no file or one cannot be read."""
    files = [path] if path.is_file() else (sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [])
    if not files:
        return False
    for file in files:
        if file.as_posix().lower().startswith(skip):
            continue
        digest = None if file.is_symlink() else _sha256(file)
        if digest is None:
            return False
        wanted[Path(os.path.relpath(file, base)).as_posix()] = digest
    return True


def _unread(lost: list[str]) -> bool:
    """True when `lost` names a read `_unheld_files` could not make (`(cannot ...)`, `(no store ...)`): no file holds
    it, so no saved copy can."""
    return any(loss.startswith("(") or "/(" in loss for loss in lost)


def _submodule_files_saved(project_root: Path, target: Path, name: str, lost: list[str]) -> bool:
    """True when a tar under the project's `.claude/scratch` whose name carries the worktree's directory name holds
    every file `_unheld_files` reports for submodule `name`, with the same bytes, by paths from the submodule or from
    the worktree. A loss `_unheld_files` could not read names no file, so `_digest_files` reports it unsaved.
    git cannot run in a submodule whose admin directory is gone, so no patch is verified there."""
    sub = target / name
    wanted: dict[str, str] = {}
    if not all(_digest_files(sub / loss.split(" (")[0].rstrip("/"), sub, wanted) for loss in lost):
        return False
    forms = (wanted, {name + "/" + rel: digest for rel, digest in wanted.items()})
    for copy in _saved_copies(project_root, target.name, target):
        contents = _archive_contents(copy)
        if contents and any(all(contents.get(rel) == digest for rel, digest in form.items()) for form in forms):
            return True
    return False


def _bundle_holds(path: Path, head: str, repo: Path) -> bool:
    """True when the bundle verifies against `repo` (every prerequisite is there) and lists `head`."""
    if _git(["bundle", "verify", str(path)], repo) is None:
        return False
    listing = _git(["bundle", "list-heads", str(path)], repo)
    return any(line.split()[:1] == [head] for line in (listing or "").splitlines())


def _bundle_preserves(project_root: Path, target: Path) -> bool:
    """True when a saved bundle named for `target` holds its HEAD: its commits can be restored from it."""
    bundles = [copy for copy in _saved_copies(project_root, target.name, target)
               if copy.name.lower().endswith(".bundle")]
    head = _head(target) if bundles else None
    return head is not None and any(_bundle_holds(copy, head[0], project_root) for copy in bundles)


# --- Orphaned worktrees ----------------------------------------------------------------------------------------------
def _orphan_admin(target: Path) -> Path | None:
    """The admin directory a worktree's `.git` file names, when that directory is gone, else None."""
    admin = _pointed_admin(target)
    return None if admin is None or admin.exists() else admin


def unstored_files(files: list[str], run) -> list[str] | None:
    """The files in `files` whose working-tree content the object store lacks, in order; None when git cannot say.
    `run(args, stdin)` returns git's stdout, or None on failure."""
    ids = run(["hash-object", "--stdin-paths"], "\n".join(files) + "\n")
    if ids is None or len(ids.split()) != len(files):
        return None
    held = run(["cat-file", "--batch-check"], ids)
    if held is None:
        return None
    return [path for path, line in zip(files, held.splitlines()) if line.endswith(" missing")]


def worktree_unstored(cwd: str, files: list[str]) -> list[str] | None:
    """`unstored_files` for the repository checked out at `cwd`; `files` are relative to `cwd`, which may lie below the
    checkout's top. `_git` cannot read a repository from below its top (its ceiling is the cwd's parent) and
    `hash-object --stdin-paths` reads paths from the top, so git runs at the top with absolute paths."""
    top = _checkout_root.nearest_checkout(cwd)
    if top is None:
        return None
    absolute = [os.path.join(cwd, f) for f in files]
    lost = unstored_files(absolute, lambda args, stdin: _git(args, Path(top), stdin))
    return None if lost is None else [f for f, a in zip(files, absolute) if a in lost]


def _nested_repositories(entries, work_tree: Path, project_root: Path | None,
                         declared: list[str]) -> tuple[list[str], list[str]]:
    """`(losses, files)` for `entries`, git's listing of what lies in `work_tree` (a folder holding a `.git` is one
    entry ending in `/`). A declared submodule is judged by the submodule checks that already run, a folder whose
    `.git` is a stray pointer by its files (`_outside_stray_pointers`, handed back for the caller to judge), and any
    other repository or linked worktree as `_nested_loss` judges it."""
    bad: list[str] = []
    files: list[str] = []
    for entry in _outside_stray_pointers(entries, work_tree):
        if not entry.endswith("/"):
            files.append(entry)
        elif entry.rstrip("/") not in declared:
            bad.extend(loss for loss in [_nested_loss(entry, work_tree, project_root)] if loss)
    return bad, files


def unstored_losses(status: str, root: Path, project_root: Path | None = None) -> list[str]:
    """`losses` for a worktree this session created: every ignored entry goes, and a dirty path loses nothing when its
    working file is gone (an index blob is always in the store) or its content is already a blob in the object store;
    a submodule's gitlink is judged by that submodule's own checks. A missing working file git does not report deleted
    (a path git quoted, say) is a loss: the check fails closed. Ownership of `root` proves nothing about a repository
    nested in it that no `.gitmodules` declares, whether untracked or ignored: its commits are held by no store this
    check reads, so it is judged as `losses` judges it (`_nested_repositories`), `project_root` being the project the
    checkout belongs to. An ignored folder that regenerates, or holds no file, is not searched, as `losses` skips it."""
    out: list[tuple[str, str | None]] = []
    found: list[str] = []
    ignored: list[str] = []
    declared: list[str] | None = None

    def submodules() -> list[str]:
        nonlocal declared
        if declared is None:
            declared = _declared_submodules(root) or []  # unreadable: every `.git` folder is judged, the safe side
        return declared

    for line in status.splitlines():
        if line.startswith("!! "):
            entry = _status_entry(line)
            if (root / entry).is_dir() and not (regenerable_when_ignored(entry.split("/"))
                                                or _holds_no_file(root / entry)):
                ignored.append(entry + "/")
            continue
        if not losses(line, root, own=True):
            continue
        entry = line[3:].split(" -> ")[-1].strip().strip('"')
        path = root / entry
        if (path / ".git").exists():
            if entry.rstrip("/") not in submodules():
                bad, files = _nested_repositories([entry.rstrip("/") + "/"], root, project_root, submodules())
                found.extend(line[:3] + loss for loss in bad)
                out.extend((line[:3] + name, name) for name in files)
            continue
        if not (path.is_file() or path.is_symlink()):
            if "D" not in line[:2]:
                out.append((line, None))
            continue
        out.append((line, entry))
    if ignored:
        deep = [name for name in ignored if (root / name / ".git").exists()]
        rest = [name for name in ignored if name not in deep]
        listed = _git(["--literal-pathspecs", "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--",
                       *rest], root) if rest else ""
        if listed is None:
            found.append("!! (cannot list ignored files)")
        else:
            bad, _files = _nested_repositories(deep + [name for name in listed.split("\0") if name.endswith("/")],
                                               root, project_root, submodules())
            found.extend("!! " + loss for loss in bad)
    held = [entry for _line, entry in out if entry is not None]
    unstored = worktree_unstored(str(root), held) if held else []
    return found + [line for line, entry in out if entry is None or unstored is None or entry in unstored]


def _rooted_patterns(text: str, folder: str) -> list[str]:
    """The patterns of the `.gitignore` in `folder` (from the top, "" for the top itself), each rewritten to match
    from the top as it matched from `folder`: one with a slash before its end is anchored there, any other matches at
    any depth below it."""
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line or line.startswith("#"):
            continue
        neg = "!" if line.startswith("!") else ""
        body = line[len(neg):]
        if folder:
            body = (folder + "/" + body.lstrip("/")) if "/" in body.rstrip("/") else folder + "/**/" + body
        out.append(neg + body)
    return out


def _lost_ignore_rules(run, work_tree: Path) -> list[str]:
    """`--exclude` arguments for the ignore rules a half-removed checkout lost: each `.gitignore` the store's HEAD
    tracks whose folder is still in `work_tree` but whose file is gone (a removal that fails partway has deleted
    entries in name order, so `.git` and `.gitignore` go first). A store with no HEAD tree adds none: fewer ignored
    files only narrows what may go."""
    listed = run(["ls-tree", "-r", "-z", "--name-only", "HEAD"])
    args: list[str] = []
    for path in filter(None, (listed or "").split("\0")):
        folder, _, name = path.rpartition("/")
        if name != ".gitignore" or (work_tree / path).exists() or not (work_tree / folder).is_dir():
            continue
        text = run(["cat-file", "blob", "HEAD:" + path])
        args += ["--exclude=" + pattern for pattern in _rooted_patterns(text or "", folder)]
    return args


def _nested_loss(entry: str, work_tree: Path, root: Path | None) -> str | None:
    """Why the repository git lists as `entry` (a folder holding a `.git`) inside a checkout judged by its files loses
    work, or None: one in a job's scratch output goes when it is a clean pushed clone or a saved copy holds it
    (`scratch_problem`; `root` is the project, None when the caller has none); any other is the owner's."""
    rel = entry.rstrip("/")
    if _scratch_start(rel.split("/")) is None:
        return Stepped(entry + " (a nested repository: move it into %s/.claude/scratch/, then retry)" % (
            root.as_posix() if root else "the main checkout"))
    problem = scratch_problem(rel, work_tree, root)
    return None if problem is None else _carry(entry + " (" + problem + ")", problem)


def _outside_stray_pointers(entries, work_tree: Path) -> list[str]:
    """`entries` (git's listing) with each folder git lists as one nested repository outside a job's scratch replaced
    by its files when its `.git` is a stray pointer (`_stray_folder_files`): such a folder is judged like any other.
    One in a job's scratch stays an entry, walked by `scratch_problem`."""
    out: list[str] = []
    for entry in entries:
        inner = _stray_folder_files(work_tree, entry) \
            if entry.endswith("/") and _scratch_start(entry.rstrip("/").split("/")) is None else None
        out.extend([entry] if inner is None else inner)
    return out


def _unheld_files(git_dir: Path, work_tree: Path, root: Path, absent_index: Path,
                  patterns: tuple[str, ...] = (), own: bool = False) -> list[str]:
    """Every file under `work_tree` whose deletion loses content: a non-ignored file `git_dir`'s object store lacks,
    an ignored file outside the regenerable, listed or scratch entries whose content the store also lacks (with no
    index, a tracked file an ignore rule matches is listed as ignored too), and a nested repository that holds work
    (`_nested_loss`, ignored or not). `absent_index` names no file, so git reads an empty index and writes nothing.
    A `.gitignore` the checkout lost is read from the store's HEAD (`_lost_ignore_rules`). A populated submodule is
    judged against `root`'s `.git/modules/<path>` store."""
    env = {"GIT_DIR": str(git_dir), "GIT_WORK_TREE": str(work_tree), "GIT_INDEX_FILE": str(absent_index)}

    def run(args, stdin=None):
        return _git(args, work_tree, stdin, env=env, timeout=_ORPHAN_HASH_TIMEOUT_S)

    found: list[str] = []
    subs = []
    if (work_tree / ".gitmodules").is_file():
        subs = _gitmodules_paths(run(_GITMODULES_PATHS))
    for sub in subs:
        if not (work_tree / sub).is_dir() or not any((work_tree / sub).iterdir()):
            continue
        store = root / ".git" / "modules" / sub
        if not store.is_dir():
            found.append(sub + "/ (a populated submodule with no store at .git/modules/" + sub + ")")
            continue
        found.extend(sub + "/" + loss for loss in _unheld_files(store, work_tree / sub, root, absent_index, patterns,
                                                                 own))
    lost_rules = _lost_ignore_rules(run, work_tree)
    ignored = run(["ls-files", "--others", "--ignored", "--exclude-standard", *lost_rules, "-z"])
    if ignored is None:
        return found + ["(cannot list ignored files)"]
    lost_ignored: list[str] = []
    for entry in _outside_stray_pointers(filter(None, ignored.split("\0")), work_tree):
        if any(entry == sub or entry.startswith(sub + "/") for sub in subs):
            continue
        if entry.endswith("/"):
            found.extend(loss for loss in [_nested_loss(entry, work_tree, root)] if loss)
        elif not (own or regenerable_when_ignored(entry.split("/")) or _listed(entry, patterns)
                  or _GODOT_IMPORT_TEMP.search(entry)
                  or (_scratch_start(entry.split("/")) is not None and scratch_problem(entry) is None)):
            lost_ignored.append(entry)
    if lost_ignored:
        missing = unstored_files(lost_ignored, run)
        if missing is None:
            found.extend(entry + _IGNORED_LOSS for entry in lost_ignored)
            found.append("(cannot read the object store)")
        else:
            found.extend(entry + _IGNORED_LOSS for entry in missing)
    listed = run(["ls-files", "--others", "--exclude-standard", *lost_rules, "-z"])
    if listed is None:
        return found + ["(cannot list files)"]
    files = [entry for entry in _outside_stray_pointers(filter(None, listed.split("\0")), work_tree)
             if not any(entry == sub or entry.startswith(sub + "/") for sub in subs)]
    found.extend(loss for loss in (_nested_loss(entry, work_tree, root) for entry in files if entry.endswith("/"))
                 if loss)
    files = [entry for entry in files if not entry.endswith("/") and not _regenerated_untracked(entry)]
    if not files:
        return found
    missing = unstored_files(files, run)
    return found + (["(cannot read the object store)"] if missing is None else missing)


_IGNORED_LOSS = " (ignored, and not a regenerable cache)"
ORPHAN_OWNERSHIP = ("an orphan's ignored files count even for the session that created it: ownership is proven from "
                    "the admin directory git pruned")
_NOT_A_WORKTREE = ("target is not a linked worktree directly under .claude/worktrees, nor a leftover checkout (a "
                   "folder with no live .git link, directly under a .claude/worktrees or outside every checkout)")


def _common_git_dir(root: Path) -> Path | None:
    found = (_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], root) or "").strip()
    return Path(found) if found else None


def _orphan_of_repo(target: Path, root: Path) -> bool:
    """`target`'s `.git` file names `<this repository's git dir>/worktrees/<name>` and git pruned that admin
    directory: an orphaned worktree of this repository, wherever it sits. A directory holding the project is none."""
    admin = _orphan_admin(target)
    if admin is None or any(_same_path(parent, target) for parent in (root, *root.parents)):
        return False
    common = _common_git_dir(root)
    return common is not None and _same_path(admin.parent.resolve(), (common / "worktrees").resolve())


def _leftover_checkout(target: Path, root: Path) -> bool:
    """`target` is a leftover checkout the rule judges by its files: no live `.git` link (none at all, or one naming a
    pruned admin directory), holding no part of the project, and an orphan of this repository wherever it sits, a
    folder directly under some checkout's `.claude/worktrees`, or one outside every checkout. Any other folder inside
    a checkout is that checkout's content, not a leftover, and the OS temp dir or a folder holding it is none."""
    try:
        temp = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return False
    if any(_same_path(parent, target) for parent in (root, *root.parents, temp, *temp.parents)):
        return False
    if _orphan_of_repo(target, root):
        return True
    if (target / ".git").exists() and _orphan_admin(target) is None:
        return False  # a live link, or a repository's own `.git` directory
    if target.parent.name == "worktrees" and target.parent.parent.name == ".claude":
        return True
    return not any((parent / ".git").exists() for parent in target.parents)


def _worktree_target(token: str, cwd: str, project_root: str, reasons: list[str]) -> tuple[Path, Path] | None:
    """`(target, project root)` when `token` is a literal path to a directory directly under
    `<project>/.claude/worktrees/` or to a leftover checkout (`_leftover_checkout`)."""
    why = _literal(token)
    if why:
        reasons.append(why)
        return None
    try:
        target = Path(resolve_cd(cwd, token)).resolve(strict=True)
        root = Path(project_root).resolve(strict=True)
        home = (root / ".claude" / "worktrees").resolve()
    except OSError:
        reasons.append("target or worktree home cannot be resolved")
        return None
    if not _same_path(target.parent, home) and not _leftover_checkout(target, root):
        reasons.append(_NOT_A_WORKTREE)
        return None
    return target, root


# --- Where a leftover's files must be held -------------------------------------------------------------------------
# A leftover goes when one repository's object store holds every file it would lose. The floor finds that store from
# what it observes, never from a name the agent supplies: the repository the leftover's `.git` link names, else the
# best of the checkout around its `.claude/worktrees`, this project's and the repositories beside it. Discovery only
# decides coverage: a store that lacks a file denies, so a wrong candidate never allows.
_SIBLING_CAP = 1000  # entries of the leftover's parent read for a repository beside it
_SAMPLE_FILES = 64
_SAMPLE_MAX_BYTES = 1 << 20  # a larger file costs its whole read to hash and picks no store a small one cannot
_SAMPLE_ENTRIES = 4000  # entries the sample walk reads at most, so an unrelated tree denies fast


def _git_dir_on_disk(path: Path) -> Path | None:
    """The common git dir of the repository checked out or stored at `path`, read from disk without spawning git: its
    `.git` directory, the `commondir` of the admin directory its `.git` file names, or `path` itself when bare."""
    dot = path / ".git"
    try:
        if dot.is_dir():
            return dot
        if dot.is_file():
            text = dot.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir:"):
                return None
            admin = Path(text[len("gitdir:"):].strip())
            admin = admin if admin.is_absolute() else path / admin
            common = Path((admin / "commondir").read_text(encoding="utf-8").strip())
            return common if common.is_absolute() else admin / common
        if (path / "HEAD").is_file() and (path / "objects").is_dir():
            return path
    except (OSError, UnicodeDecodeError):
        return None
    return None


def _disposable(path: Path) -> bool:
    """`path` lies where the floor lets a repository go without reading its objects: under the OS temp dir, or in a
    `.claude/scratch` or `.claude/tmp`. A store there may be gone before anyone restores from it."""
    try:
        temp = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return True
    return _scratch_start(list(path.parts)) is not None or any(_same_path(parent, temp) for parent in path.parents)


def _usable_store(git_dir: Path | None, target: Path, project_store: Path | None) -> Path | None:
    """`git_dir` resolved when it is a store that outlives the delete (the project's own, or an object store neither
    inside `target` nor `_disposable`), else None."""
    if git_dir is None:
        return None
    try:
        resolved = git_dir.resolve()
    except OSError:
        return None
    if project_store is not None and _same_path(resolved, project_store):
        return project_store
    if not ((resolved / "objects").is_dir() and (resolved / "HEAD").is_file()):
        return None
    if any(_same_path(spot, target) for spot in (resolved, *resolved.parents)) or _disposable(resolved):
        return None
    return resolved


def _store_candidates(target: Path, root: Path, project_store: Path) -> list[Path]:
    """The stores a leftover with no usable link may be held by, in order: the checkout whose `.claude/worktrees`
    holds it, this project's, then each repository directly beside it."""
    found: list[Path] = []

    def add(git_dir: Path | None) -> None:
        usable = _usable_store(git_dir, target, project_store)
        if usable is not None and not any(_same_path(usable, have) for have in found):
            found.append(usable)

    home = target.parent
    if home.name == "worktrees" and home.parent.name == ".claude":
        add(_git_dir_on_disk(home.parent.parent))
    add(project_store)
    try:
        beside = sorted(os.scandir(home), key=lambda entry: entry.name)[:_SIBLING_CAP]
    except OSError:
        beside = []
    for entry in beside:
        try:
            if entry.is_dir(follow_symlinks=False) and not _same_path(Path(entry.path), target):
                add(_git_dir_on_disk(Path(entry.path)))
        except OSError:
            continue
    return found


def _sample_files(target: Path) -> tuple[list[str], int]:
    """`(files, skipped)`: up to `_SAMPLE_FILES` files of at most `_SAMPLE_MAX_BYTES` under `target`, shallowest first
    (source sits above job output), outside nested repositories and regenerable caches, and the count of larger files
    passed over; the walk reads at most `_SAMPLE_ENTRIES` entries."""
    out: list[str] = []
    level, read, skipped = [target], 0, 0
    while level and len(out) < _SAMPLE_FILES:
        nxt: list[Path] = []
        for here in level:
            try:
                entries = sorted(os.scandir(here), key=lambda entry: entry.name)
            except OSError:
                continue
            if here != target and any(entry.name == ".git" for entry in entries):
                continue
            for entry in entries:
                read += 1
                if read > _SAMPLE_ENTRIES:
                    return out, skipped
                try:
                    if entry.name == ".git" or entry.is_symlink():
                        continue
                    if entry.is_dir():
                        if not regenerable_segments([entry.name]):
                            nxt.append(Path(entry.path))
                    elif entry.is_file() and len(out) < _SAMPLE_FILES:
                        if entry.stat().st_size <= _SAMPLE_MAX_BYTES:
                            out.append(entry.path)
                        else:
                            skipped += 1
                except OSError:
                    continue
        level = nxt
    return out, skipped


def _found_store(target: Path, root: Path, project_store: Path) -> tuple[Path | None, str]:
    """`(store, "")`: the candidate store (`_store_candidates`) holding the most of a sample of `target`'s files, the
    earliest on a tie, when it holds more than half of it; a folder directly under a `.claude/worktrees` that holds no
    file to sample is judged against the first candidate (a removal there leaves the folder's shape). Otherwise
    `(None, why)`: a folder whose files no store mostly holds shows nothing of a checkout, and the full walk of it is
    the slow read."""
    candidates = _store_candidates(target, root, project_store)
    if not candidates:
        return None, "no repository was found"
    sample, skipped = _sample_files(target)
    if not sample:
        if skipped:
            return None, "%d files, each too large to sample" % skipped
        if target.parent.name == "worktrees" and target.parent.parent.name == ".claude":
            return candidates[0], ""
        return None, ("it holds no file, so `rmdir` removes it (only an empty folder)" if empty_leftover(str(target))
                      else "no file to sample")
    best, most = candidates[0], 0
    for store in candidates:
        env = {"GIT_DIR": str(store), "GIT_WORK_TREE": str(target),
               "GIT_INDEX_FILE": str(target / ".git-absent" / "index")}
        missing = unstored_files(sample, lambda args, stdin, env=env: _git(args, target, stdin, env=env,
                                                                         timeout=_ORPHAN_HASH_TIMEOUT_S))
        count = 0 if missing is None else len(sample) - len(missing)
        if count > most:
            best, most = store, count
    if 2 * most > len(sample):
        return best, ""
    return None, "the closest, %s, holds %d of %d sampled files" % (best.as_posix(), most, len(sample))


def _store_patterns(store: Path, root: Path, project_store: Path) -> tuple[str, ...]:
    """The `regenerable_ignored` patterns of the checkout that owns `store`: this project's for its own store, the
    other checkout's for a `.git` directory, none for a bare store."""
    if _same_path(store, project_store):
        return project_patterns(root)
    return project_patterns(store.parent) if store.name == ".git" else ()


def _link_step(target: Path) -> str:
    """The next step when the floor judged `target` against a store it found rather than one a link named."""
    return ("if it is a checkout of another repository, write `gitdir: <that repository's git dir>/worktrees/%s` to "
            "\"%s/.git\" and retry, and the floor checks every file against that repository"
            % (target.name, target.as_posix()))


class Unheld(Stepped):
    """A reason: no repository the floor can find holds most of the target's files, and it names the step that links
    one. The type is the fact (a caller reads `isinstance`, never the words), so a guard separates a folder with
    nothing of git's to lose from one that loses work."""


def _no_store(target: Path, why: str) -> Unheld:
    return Unheld("no repository the floor can find holds most of its files (it reads the one its .git link names, "
                  "this project's, and those beside it or around its .claude/worktrees; %s), so it is no leftover "
                  "checkout the floor can judge: %s" % (why, _link_step(target)))


def _orphan_verdict(target: Path, root: Path, reasons: list[str]) -> bool | None:
    """None when `target` has a live `.git` link (judge it by status). For a leftover (git pruned the admin directory,
    or no `.git` link remains) True when one store holds everything (`_unheld_files`): the store its link names, else
    the one `_found_store` picks, whose checkout's listed outputs apply only when no link named another. Otherwise
    False after naming every loss, and that ownership cannot clear an ignored one."""
    if not (target / ".git").exists() and target.is_dir():
        admin, named = target / ".git-absent", None
    elif (target / ".git").is_file():
        admin = _orphan_admin(target)
        if admin is None:
            return None
        named = admin.parent.parent if admin.parent.name == "worktrees" else admin
    else:
        reasons.append(_NOT_A_WORKTREE)
        return False
    project_store = (_common_git_dir(root) or root / ".git").resolve()
    store = _usable_store(named, target, project_store)
    found_by_search = store is None
    if store is not None:
        patterns = _store_patterns(store, root, project_store)
    else:
        store, why = _found_store(target, root, project_store)
        if store is None:
            reasons.append(_no_store(target, why))
            return False
        patterns = () if named is not None else _store_patterns(store, root, project_store)
    found = _unheld_files(store, target, root, admin / "index", patterns)
    if not found:
        return True
    reasons.append(Stepped("orphaned worktree holds content git does not have: " + _format_losses(found)
                           + " (save those files elsewhere or delete them, then retry"
                           + ("; it was judged against %s, the store found for it: %s" % (store.as_posix(), _link_step(target))
                              if found_by_search else "") + ")"))
    if any(loss.endswith(_IGNORED_LOSS) for loss in found):
        reasons.append(ORPHAN_OWNERSHIP)
    return False


# --- Linked worktrees ------------------------------------------------------------------------------------------------
def _registered_unlocked(listing: str, target: Path, reasons: list[str]) -> list[str] | None:
    """`target`'s porcelain row when it is a registered, unlocked worktree, else None with its reason."""
    for block in listing.strip().split("\n\n"):
        lines = block.splitlines()
        if not lines or not lines[0].startswith("worktree "):
            continue
        try:
            path = Path(lines[0][len("worktree "):]).resolve(strict=True)
        except OSError:
            continue
        if _same_path(path, target):
            if any(line == "locked" or line.startswith("locked ") for line in lines):
                reasons.append("worktree is locked")
                return None
            return lines
    reasons.append("worktree is not registered")
    return None


def _open_prs(root: Path) -> list[tuple[int, str]] | None:
    """`(number, head branch)` per open PR of the project's GitHub remote, [] when origin is not on GitHub, None when
    `gh` cannot answer (the caller denies)."""
    origin = _git(["remote", "get-url", "origin"], root)
    if origin is None or "github.com" not in origin:
        return []
    try:
        proc = subprocess.run(["gh", "pr", "list", "--state", "open", "--limit", "200", "--json",
                               "number,headRefName"], cwd=str(root), capture_output=True, text=True,
                              timeout=_git_run.remaining(_GIT_TIMEOUT_S),
                              stdin=subprocess.DEVNULL)
        return [(int(row["number"]), str(row["headRefName"])) for row in json.loads(proc.stdout)] \
            if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def _open_pr_reason(row: list[str], root: Path) -> str | None:
    """Why the worktree whose porcelain `row` this is holds an open PR's branch (its head, or `sync/pr<N>` of open PR
    N): a PR under test or review needs its checkout until it closes or merges. The branch is the row's full ref
    minus `refs/heads/`: `symbolic-ref --short` prints `heads/<name>` when a tag shares the name."""
    prefix = "branch refs/heads/"
    branch = next((line[len(prefix):] for line in row if line.startswith(prefix)), "")
    if not branch:
        return None
    prs = _open_prs(root)
    if prs is None:
        return "cannot read open PRs (gh failed), so cannot tell whether branch " + branch + " heads one; fix gh and retry"
    match = re.fullmatch(r"sync/pr(\d+)", branch)
    for number, head in prs:
        if branch == head or (match and int(match.group(1)) == number):
            return ("branch " + branch + " belongs to open PR #" + str(number)
                    + ", which still needs this checkout; remove it after the PR closes or merges")
    return None


# `-z` rows are `key NL value NUL`: a submodule name or path holding a space stays whole (the plain rows split on it).
_GITMODULES_PATHS = ["config", "-f", ".gitmodules", "-z", "--get-regexp", r"^submodule\..*\.path$"]


def _gitmodules_paths(listed: str | None) -> list[str]:
    """The submodule paths in `_GITMODULES_PATHS` output; none when it is None or empty."""
    rows = (row.partition("\n") for row in (listed or "").split("\0"))
    return [path.strip("/") for _key, sep, path in rows if sep]


def _declared_submodules(repo: Path) -> list[str] | None:
    """The submodule paths `repo`'s `.gitmodules` declares (none without the file), or None when git cannot read it."""
    if not (repo / ".gitmodules").is_file():
        return []
    listed = _git(_GITMODULES_PATHS, repo)
    if listed is None and _git(["config", "-f", ".gitmodules", "--list"], repo) != "":
        return None
    return _gitmodules_paths(listed)


def _populated_submodules(repo: Path, declared: list[str] | None = None, prefix: str = "") -> list[str] | None:
    """Every populated submodule under `repo`, each followed by its own, as paths from the top (the rows `git submodule
    status --recursive` gave, read from the index instead: that command runs through git's shell wrapper, ten times the
    cost of `ls-files`). A gitlink `.gitmodules` does not map makes that command die, so it is None here too, as is any
    unreadable index. An uninitialized submodule, or one whose `.git` names a missing admin directory, holds no rows."""
    listed = _git(["ls-files", "--stage", "-z"], repo)
    if listed is None:
        return None
    links = list(dict.fromkeys(row.split("\t", 1)[1] for row in listed.split("\0") if row.startswith("160000 ")))
    if not links:
        return []
    declared = _declared_submodules(repo) if declared is None else declared
    if declared is None or any(path not in declared for path in links):
        return None
    rows: list[str] = []
    for path in links:
        sub = repo / path
        if not (sub / ".git").exists() or _orphan_admin(sub):
            continue
        inner = _populated_submodules(sub, prefix=prefix + path + "/")
        if inner is None:
            return None
        rows += [prefix + path] + inner
    return rows


OWNERSHIP_UNPROVEN = ("this session's transcript shows no literal, visible create of it (a `git worktree add` or a "
                      "`worktree_create_tools` call run first in its list, its errors in the output), so its ignored "
                      "files and stored edits count as losses; without them it would be retired")


def _local_step(found: list[str], root: Path, where: str = "") -> str:
    """The step that clears `found` (status lines with their reasons): committing and pushing saves what git tracks or
    can add, and an ignored entry (`!!`) has to leave the checkout. A line that already names its step keeps it."""
    bare = [line for line in found if not isinstance(line, Stepped)]
    steps = []
    if any(not line.startswith("!! ") for line in bare):
        steps.append("commit the changes%s and push them" % where)
    if any(line.startswith("!! ") for line in bare):
        steps.append("move the `!!` entries into %s/.claude/scratch/" % root.as_posix())
    return " (%s, then retry)" % " and ".join(steps) if steps else ""


def is_retired_worktree(token: str, cwd: str, project_root: str, reasons: list[str] | None = None,
                        own: bool = False) -> bool:
    """True only when `token` names a checkout of `project_root` whose deletion loses nothing (the module rule): a
    standalone clone under scratch (`clone_reasons`), a leftover checkout of any repository (`_leftover_checkout`,
    judged by `_orphan_verdict`), or a registered, unlocked linked worktree directly under
    `<project>/.claude/worktrees/` whose branch heads no open PR, whose status and every submodule's lists only
    regenerable entries, and whose HEAD and every submodule HEAD is pushed or landed. `git worktree remove` refuses a
    worktree carrying a submodule, so a retired one goes by a recursive delete and `git worktree prune`. `own` (this
    session created it: `session_owns`, or the guard's own transcript read) reads `unstored_losses` and lets the
    ignored files of a submodule whose admin directory is gone go. `reasons` receives every failed
    condition; a target or registration that cannot be judged stops at that reason."""
    reasons = [] if reasons is None else reasons
    with _git_commit.memoized():
        return _retired(token, cwd, project_root, reasons, own)


def _retired(token: str, cwd: str, project_root: str, reasons: list[str], own: bool) -> bool:
    clone = _scratch_clone_target(token, cwd, project_root)
    if clone is not None:
        why = clone_reasons(clone, Path(project_root))
        reasons.extend(why[:1])
        return not why
    located = _worktree_target(token, cwd, project_root, reasons)
    if located is None:
        return False
    target, root = located
    verdict = _orphan_verdict(target, root, reasons)
    if verdict is not None:
        return verdict
    listing = _git(["worktree", "list", "--porcelain"], root)
    if listing is None:
        reasons.append("cannot read worktree registration")
        return False
    row = _registered_unlocked(listing, target, reasons)
    if row is None:
        return False
    pr_reason = _open_pr_reason(row, root)
    if pr_reason:
        reasons.append(pr_reason)
        return False
    declared = _declared_submodules(target)
    if declared is None:
        reasons.append("cannot read submodule status")
        return False
    broken = [name for name in declared if (target / name / ".git").is_file() and _orphan_admin(target / name)]
    status = _git(["status", "--porcelain", "--untracked-files=all", "--ignored=matching",
                   "--ignore-submodules=" + ("all" if broken else "none")], target)
    if status is None:
        reasons.append("cannot read worktree status")
        return False
    failed: list[str] = []
    patterns = project_patterns(root)
    found = unstored_losses(status, target, root) if own else losses(status, target, patterns, root)
    if found:
        failed.append("worktree has local files or changes: " + _format_losses(found) + _local_step(found, root))
        if not own and not unstored_losses(status, target, root):
            failed.append(OWNERSHIP_UNPROVEN)  # the files are the loss only because creation is unproven
    _pushed(target, failed, local_default=True, preserved=lambda: _bundle_preserves(root, target))
    for name in broken:
        store, sub = root / ".git" / "modules" / name, target / name
        lost = (_unheld_files(store, sub, root, sub / ".git-absent" / "index", patterns, own)
                if store.is_dir() else ["(no store at .git/modules/" + name + ")"])
        if not lost or _submodule_files_saved(root, target, name, lost):
            continue
        tar = "%s/.claude/scratch/%s.%s.tar" % (root.as_posix(), target.name, name.replace("/", "_"))
        failed.append("submodule " + name + ": its .git names a missing admin directory, and it holds content "
                      "git does not have: " + _format_losses(lost)
                      + (" (git cannot judge these files; the owner decides)" if _unread(lost)
                         else ' (save the folder "%s" as the tar "%s", then retry)' % (sub.as_posix(), tar)))
        if not own and all(loss.endswith(_IGNORED_LOSS) for loss in lost) and OWNERSHIP_UNPROVEN not in failed:
            failed.append(OWNERSHIP_UNPROVEN)  # the files are the loss only because creation is unproven
    if broken or not declared:
        rows = [name for name in declared if name not in broken]
    else:
        rows = _populated_submodules(target, declared)
        if rows is None:
            reasons.append("cannot read submodule status")
            return False
    for name in rows:
        sub = target / name
        if not (sub / ".git").exists():
            continue
        sub_status = _git(["status", "--porcelain", "--untracked-files=all", "--ignored=matching",
                           "--ignore-submodules=none"], sub)
        if sub_status is None:
            failed.append("submodule " + name + ": cannot read status")
            continue
        _pushed(sub, failed, "submodule " + name + ": ", also=root / name)
        found = unstored_losses(sub_status, sub, root) if own else losses(sub_status, sub, patterns)
        if found:
            failed.append("submodule " + name + " has local files or changes: " + _format_losses(found)
                          + _local_step(found, root, " in " + name))
    reasons.extend(failed)
    return not failed


def _session_transcript() -> str | None:
    """This session's transcript path from its id in the environment, or None (then nothing is proven)."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    tools = str(Path(__file__).resolve().parents[1] / "tools")
    if not sid:
        return None
    if tools not in sys.path:
        sys.path.append(tools)
    try:
        from _logins import find_session_transcript
        found = find_session_transcript(sid)
    except Exception:  # a registry fault leaves the worktree unproven, the safe side
        return None
    return str(found) if found else None


def session_owns(path: str) -> bool:
    """This session's transcript proves it created the live linked worktree at `path`, as the guard reads it
    (`_own_worktree.session_created_worktree`); no transcript, or any fault, proves nothing."""
    from _own_worktree import session_created_worktree
    return session_created_worktree(path, _session_transcript())


def main(argv: list[str]) -> int:
    """`[--created] <path>...`: the delete guard's verdict per checkout, `<path>: retired` or `<path>: blocked:
    <reasons>`. Ownership is read from this session's transcript as the guard reads it; `--created` instead assumes
    this session created every live worktree (a hypothetical, labelled in the output). Exit 1 when any is blocked, 2
    with no path. A live session working in it is the guard's check, not this one."""
    hypothetical = "--created" in argv
    argv = [a for a in argv if a != "--created"]
    if not argv:
        print(main.__doc__)
        return 2
    root = (os.environ.get("CLAUDE_PROJECT_DIR") or _checkout_root.harness_root()).strip()
    blocked = 0
    with _git_commit.memoized():
        for token in argv:
            reasons: list[str] = []
            own = hypothetical or session_owns(resolve_cd(os.getcwd(), token))
            if is_retired_worktree(token, os.getcwd(), root, reasons, own=own):
                print("%s: retired%s" % (token, " (--created: assumed, not proven)" if hypothetical else ""))
            else:
                blocked += 1
                print("%s: blocked: %s" % (token, "; ".join(reasons)))
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
