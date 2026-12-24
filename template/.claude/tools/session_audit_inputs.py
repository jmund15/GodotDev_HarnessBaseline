#!/usr/bin/env python3
"""Freeze /session_audit's harness-quality inputs before checking coverage or dispatching.

Usage: session_audit_inputs.py --root . --base-ref origin/main --session-base <sha>
       --roster <json> --out .claude/scratch/<run>/inputs.json [--files <paths>...]
       [--widen] [--committed-only <paths>...]

The default outgoing range matches review_ledger owed: upstream..HEAD, or origin/main..HEAD without an upstream.
An explicit --base-ref freezes <base-ref>..HEAD instead, so an owed audit of already-pushed doctrine still runs.
All doctrine commits supply their messages, transient paths and rename sources included; the reader judges the
range's net diff and opens one commit (`git show <sha>`) only where its message needs checking. --widen unions their paths into the subject. Coverage uses the ledger's
final-state check. A fresh output
folder holds the frozen IDs, blob map, every typed evidence artifact and one view per mandate.
A view lists the exact artifacts that mandate's lens reads, each once: the doctrine commits
and each admitted subject's diff. A subject's whole frozen source is written too and linked from its diff, and
only a mandate whose lens judges source text lists it (`source_required`). Every admitted
(file, mandate) pair is checked to keep an artifact in its own view before the packet is
written; the views, never a `subject-N` filename, are what a caller maps to a seat. An
existing run folder is never overwritten: the freeze writes the first free `_rN` sibling
folder, and the returned paths name it. The caller forwards head and blobs
unchanged through its review route.
"""
import argparse
import bisect
import json
import re
import subprocess
import sys
from pathlib import Path

import review_ledger as ledger
import review_snapshot
from _checkout_root import harness_root
from cli_usage import usage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _git_objects  # noqa: E402
from _git_run import run as _git_run  # noqa: E402

# Which mandates need a file's whole frozen source as a must-read input. The instruction-quality
# mandate judges the hunk and opens a file only to test consistency, so its diff carries the
# evidence; a mandate this map does not name keeps the source, so a narrowed view never drops code.
SOURCE_REQUIRED = {ledger.HARNESS_MANDATE: False}


def source_required(mandate: str) -> bool:
    """Whether a mandate's view must list a subject file's whole frozen source. Unknown mandates keep it."""
    return SOURCE_REQUIRED.get(mandate, True)


def git(root, *args, optional=False, stdin=None):
    try:
        result = _git_run(args, cwd=str(root), input=stdin)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if optional:
            return None
        raise ledger.ToolError(str(exc)) from exc
    if result.returncode:
        if optional:
            return None
        raise ledger.ToolError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout.decode("utf-8", errors="replace")


def doctrine_commits(root, base, head):
    commits = [dict(commit, files=[path for path in commit["files"] if ledger.is_doctrine_path(path)])
               for commit in review_snapshot.range_commits(root, base, head)]
    return [commit for commit in commits if commit["files"]]


ARG_CHUNK = 24000
PLAIN_PATH = re.compile(r"[ -~]+")
PATHSPEC_CHARS = frozenset("*?[]\\\"")


def git_bytes(root, args, stdin=None):
    try:
        result = _git_run(args, cwd=str(root), input=stdin)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ledger.ToolError(str(exc)) from exc
    if result.returncode:
        raise ledger.ToolError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout


def chunked(paths, limit=ARG_CHUNK):
    """Runs of `paths` whose argument list fits one Windows command line."""
    chunk, size = [], 0
    for path in paths:
        if chunk and size + len(path) + 3 > limit:
            yield chunk
            chunk, size = [], 0
        chunk.append(path)
        size += len(path) + 3
    if chunk:
        yield chunk


def plain_path(path):
    """Printable ASCII with no pathspec or quoting character: git reads it as typed, so a shared call carries it."""
    return bool(PLAIN_PATH.fullmatch(path)) and not PATHSPEC_CHARS.intersection(path) and not path.startswith(":")


def cat_file(root, specs, content=False):
    """`git cat-file` on each spec (`rev:path` or an object id) in one call: (id, type, body), or None when absent.
    A gitlink reads as `submodule`; a git that prints `missing` for one is asked again through `ls-tree`."""
    if not specs:
        return []
    data = git_bytes(root, ["cat-file", "--batch" if content else "--batch-check"],
                     stdin=("\n".join(specs) + "\n").encode("utf-8"))
    found, pos = [], 0
    for _ in specs:
        end = data.index(b"\n", pos)
        line, pos = data[pos:end], end + 1
        if line.endswith((b" missing", b" ambiguous")):
            found.append(None)
            continue
        if line.endswith(b" submodule"):
            found.append((line.split()[0].decode("ascii"), "submodule", None))
            continue
        oid, kind, size = line.split()
        body = None
        if content:
            body = data[pos:pos + int(size)]
            pos += int(size) + 1
        found.append((oid.decode("ascii"), kind.decode("ascii"), body))
    absent = {}
    for at, spec in enumerate(specs):
        rev, colon, path = spec.partition(":")
        if found[at] is None and colon:
            absent.setdefault(rev, []).append((at, path.removeprefix("./")))
    for rev, rows in absent.items():
        links = {}
        for chunk in chunked([path for _, path in rows]):
            for record in (git(root, "ls-tree", "-z", rev, "--", *chunk, optional=True) or "").split("\0"):
                meta, _, path = record.partition("\t")
                if meta.startswith("160000 "):
                    links[path] = (meta.split()[2], "submodule", None)
        for at, path in rows:
            found[at] = links.get(path)
    return found


def store_paths(root, paths):
    """Store each worktree file in one call and return {path: stored blob id}."""
    if not paths:
        return {}
    try:
        return _git_objects.store_paths(root, paths)
    except OSError as exc:
        raise ledger.ToolError(str(exc)) from exc


def paths_match(root, expected):
    """Compare-only: {path: whether the worktree file still has its expected blob id}."""
    if not expected:
        return {}
    try:
        return _git_objects.matches_paths(root, expected)
    except OSError as exc:
        raise ledger.ToolError(str(exc)) from exc


def tracked_entries(root):
    return sorted(entry for entry in git(root, "ls-files", "-z").split("\0") if entry)


def tracked_path(entries, path):
    """Whether `git ls-files -- <path>` lists anything: an index entry at `path`, or one beneath it."""
    at = bisect.bisect_left(entries, path)
    if at < len(entries) and entries[at] == path:
        return True
    below = bisect.bisect_left(entries, path + "/")
    return below < len(entries) and entries[below].startswith(path + "/")


def diff_block_path(block):
    """The path a block's `diff --git a/<p> b/<p>` header names; None for any other header, quoted names included."""
    header = block.split("\n", 1)[0]
    prefix = "diff --git a/"
    if not header.startswith(prefix):
        return None
    body = header[len(prefix):]
    name = body[:(len(body) - 3) // 2]
    return name if body == f"{name} b/{name}" else None


def per_path_diffs(root, args, paths):
    """`git diff <args> -- <path>` text for each path. Plain paths share one call per argument chunk; each patch
    block goes to every subject its pathspec would have matched (the file itself, or a directory above it).
    Any other path keeps its own call, since git reads its pathspec or quoting differently."""
    texts = {path: git(root, "diff", "--relative", *args, "--", path) for path in paths if not plain_path(path)}
    for chunk in chunked([path for path in paths if plain_path(path)]):
        owned = {path: [] for path in chunk}
        patch = git(root, "diff", "--relative", *args, "--", *chunk)
        for block in re.split(r"(?m)^(?=diff --git )", patch):
            if not block:
                continue
            name = diff_block_path(block)
            if name is None:
                raise ledger.ToolError(f"cannot attribute a diff block: {block.splitlines()[0]}")
            owners = [name] + [name[:at] for at, char in enumerate(name) if char == "/"]
            matched = [owner for owner in owners if owner in owned]
            if not matched:
                raise ledger.ToolError(f"diff block {name} matches no subject")
            for owner in matched:
                owned[owner].append(block)
        texts.update({path: "".join(blocks) for path, blocks in owned.items()})
    return texts


def committed_objects(root, head, paths):
    """{path: (blob id, `git show` text)} for each path `head` holds, as `rev-parse --verify head:path` answers.
    Plain paths share one `ls-tree` per chunk and one `cat-file` for their blobs. A gitlink (a submodule pointer)
    holds no content here and is left out, as an unfrozen working-tree directory is."""
    entries = {}
    for chunk in chunked([path for path in paths if plain_path(path)]):
        for record in git(root, "ls-tree", "-z", head, "--", *chunk).split("\0"):
            if record:
                meta, _, path = record.partition("\t")
                entries[path] = tuple(meta.split()[1:])
    blob_ids = [oid for kind, oid in entries.values() if kind == "blob"]
    bodies = {}
    for oid, entry in zip(blob_ids, cat_file(root, blob_ids, content=True)):
        if entry is None:
            raise ledger.ToolError(f"blob {oid} is missing from the object store")
        bodies[oid] = entry[2]
    found = {}
    for path, (kind, oid) in entries.items():
        if kind == "commit":
            continue
        text = bodies[oid].decode("utf-8", errors="replace") if kind == "blob" else git(root, "show", f"{head}:./{path}")
        found[path] = (oid, text)
    for path in paths:
        if not plain_path(path):
            oid = git(root, "rev-parse", "--verify", f"{head}:./{path}", optional=True)
            if oid and (cat_file(root, [f"{head}:./{path}"]) or [(None, None)])[0][1] != "submodule":
                found[path] = (oid.strip(), git(root, "show", f"{head}:./{path}"))
    return found


def next_free_out(out: Path) -> Path:
    """`out` when its folder is free, else the first free `_rN` sibling: a finished run's inputs stay put."""
    if not out.parent.exists():
        return out
    parent, stem = out.parent.parent, out.parent.name
    n = 2
    while (parent / f"{stem}_r{n}").exists():
        n += 1
    return parent / f"{stem}_r{n}" / out.name


def freeze(**request):
    """Freeze the audit's inputs under `out`'s folder and return the packet dict `main` prints. The freeze is one
    command: the repository facts the ledger asks of git are asked once (`review_snapshot.repo_facts`)."""
    with review_snapshot.repo_facts():
        return _freeze(**request)


def _freeze(*, root, out, roster, session_base, base_ref=None, files=(), widen=False, committed_only=()):
    root = Path(root).resolve()
    out = Path(out)
    out = (root / out).resolve() if not out.is_absolute() else out.resolve()
    out = next_free_out(out)
    out.relative_to(root)
    head = git(root, "rev-parse", "HEAD").strip()
    # An explicit --base-ref names the range to audit, pushed or not; without one the outgoing range is upstream..HEAD.
    upstream = None if base_ref else git(root, "rev-parse", "--verify", "-q", "@{u}", optional=True)
    base_ref = base_ref or "origin/main"
    base = upstream.strip() if upstream else git(root, "rev-parse", base_ref).strip()
    commits = doctrine_commits(root, base, head)
    # The commits above can predate the session; a diff from the session's base alone would show none of their change.
    since = (git(root, "merge-base", session_base, base, optional=True) or "").strip() or session_base
    files_in = ledger.normalize_files(root, list(files or []))
    if files_in and not widen:
        # A batch reviews the doctrine commits of its own files; another batch's files carry the rest.
        named = set(files_in)
        commits = [c for c in (dict(c, files=[p for p in c["files"] if p in named]) for c in commits) if c["files"]]
    doctrine_files = sorted({path for commit in commits for path in commit["files"]})
    files = sorted(set(files_in) | set(doctrine_files)) if widen else files_in
    catalog = ledger.load_catalog()
    roster = ledger._load_roster(roster, catalog)
    ctx = ledger.Ctx(root, snapshot=head)
    blobs, deleted = {}, {}
    committed_only = set(ledger.normalize_files(root, list(committed_only or [])))
    committed_objs = committed_objects(root, head, [path for path in files if path in committed_only])
    # The seam stores the frozen bytes: the recorder resolves this id after later edits move the file on.
    stored = store_paths(root, [path for path in files if path not in committed_only and (root / path).is_file()])
    for path in files:
        blob = committed_objs.get(path, (None,))[0] if path in committed_only else stored.get(path)
        if blob:
            blobs[path] = blob
        elif state := ctx.deleted_hash(path):
            deleted[path] = state
    held = ledger.open_ledger(root)
    frozen = blobs | deleted
    text = [(path, ledger.HARNESS_MANDATE) for path in files
            if ledger._owes(path, ledger.HARNESS_MANDATE)
            and held.covered(ledger.HARNESS_MANDATE, path, frozen.get(path)) is None]
    messages = [git(root, "show", "-s", "--format=%H%n%s%n%b", commit["sha"]) for commit in commits]
    committed_text = per_path_diffs(root, ["--no-renames", f"{since}..{head}"], files)
    dirty_text = per_path_diffs(root, ["--no-renames", "HEAD"], [path for path in files if path not in committed_only])
    base_state = cat_file(root, [f"{since}:./{path}" for path in files])
    head_state = cat_file(root, [f"{head}:./{path}" for path in files])
    index_paths = tracked_entries(root)
    subjects = []
    changed = []
    for index, path in enumerate(files):
        committed_diff = committed_text[path]
        dirty = "" if path in committed_only else dirty_text[path]
        deleted = base_state[index] is not None and head_state[index] is None
        if plain_path(path):
            tracked = tracked_path(index_paths, path)
        else:
            tracked = bool(git(root, "ls-files", "--", path).strip())
        if path not in committed_only and not deleted and not tracked and (root / path).is_file():
            dirty = (root / path).read_text(encoding="utf-8", errors="replace")
        content = None
        if path in blobs:
            content = (committed_objs[path][1] if path in committed_only
                       else (root / path).read_text(encoding="utf-8", errors="replace"))
        subjects.append((index, path, f"{path}\n{committed_diff}\n{dirty}", content))
        if committed_diff.strip() or dirty.strip() or deleted or path in doctrine_files:
            changed.append(path)
    if files and not changed:
        raise ledger.ToolError(
            f"no change to review: every subject file is identical at {since}, {head} and in the working "
            f"tree ({', '.join(files[:5])}{', ...' if len(files) > 5 else ''}); a seat over empty diffs cannot "
            "cover anything. Freeze after the range has landed, or name the range's head as --base-ref's partner")
    expected = {path: blobs[path] for path in blobs if path not in committed_only}
    worktree_now = paths_match(root, expected)
    for path in expected:
        if not worktree_now[path]:
            raise ledger.ToolError(f"{path} changed while freezing inputs; retry with a fresh run path")
    if git(root, "rev-parse", "HEAD").strip() != head:
        raise ledger.ToolError("HEAD changed while freezing inputs; retry with a fresh run path")
    out.parent.mkdir(parents=True)

    def write(name, value, structured=False):
        target = out.parent / name
        target.write_text(json.dumps(value, indent=2) + "\n" if structured else value,
                          encoding="utf-8", newline="\n")
        return target.relative_to(root).as_posix()

    artifacts = []

    def emit(kind, name, body, **meta):
        rel = write(name, body)
        entry = {"kind": kind, "artifact": rel, "bytes": len(body.encode("utf-8")), **meta}
        artifacts.append(entry)
        return entry

    blob_path = write("blobs.json", blobs, True)
    payload = "\n".join(messages)
    doctrine_artifact = emit("doctrine", "doctrine-commits.md",
                             "\n".join("> " + line for line in payload.splitlines()) + "\n")
    subject_artifacts, source_artifacts = {}, {}
    for index, path, diff, content in subjects:
        entry = emit("subject-diff", f"subject-{index}.diff", diff, file=path)
        subject_artifacts[path] = entry
        if content is not None:
            source = emit("source", f"subject-{index}.txt", content, file=path)
            source_artifacts[path] = source
            entry["source"] = source["artifact"]
    # The admitted coverage map: each (file, mandate) pair this audit still owes evidence for, from the
    # ledger's uncovered text pairs.
    admitted = {}
    for pair in text:
        admitted.setdefault(pair[1], [])
        if pair[0] not in admitted[pair[1]]:
            admitted[pair[1]].append(pair[0])
    # A view exists only for the harness mandate and mandates the packet admitted files for: a code seat
    # with no admitted pair reads the packet's frozen diff of each of its files (lens_briefs._must_read_for
    # reads any view first).
    mandates = [ledger.HARNESS_MANDATE] + [mandate for mandate in admitted if mandate != ledger.HARNESS_MANDATE]
    views = {}
    for mandate in mandates:
        listed, seen = [], set()
        artifacts_for_view = [doctrine_artifact] + [subject_artifacts[path] for path in admitted.get(mandate, [])
                                       if path in subject_artifacts]
        if source_required(mandate):
            artifacts_for_view += [source_artifacts[path] for path in admitted.get(mandate, [])
                                   if path in source_artifacts]
        for artifact in artifacts_for_view:
            if artifact["artifact"] in seen:
                continue
            seen.add(artifact["artifact"])
            listed.append(artifact)
        views[mandate] = {"artifacts": listed, "mustRead": [a["artifact"] for a in listed],
                          "bytes": sum(a["bytes"] for a in listed),
                          "admittedFiles": len(admitted.get(mandate, []))}
    for mandate, view in views.items():
        named = set()
        for artifact in view["artifacts"]:
            if artifact.get("file"):
                named.add(artifact["file"])
        for path in admitted.get(mandate, []):
            if path not in named:
                raise ledger.ToolError(
                    f"admitted pair {path} / {mandate} has no artifact in its view; refusing a packet "
                    "whose dispatch view cannot cover it")
    seat_mandates = [list(dict.fromkeys(seat.get("mandates") or [])) for seat in roster]
    if seat_mandates:
        must_read = list(dict.fromkeys(
            path for carried in seat_mandates for mandate in carried
            for path in (views.get(mandate) or {}).get("mustRead", [])))
    else:
        must_read = list(dict.fromkeys(path for view in views.values() for path in view["mustRead"]))
    sizes = {"artifacts": {a["artifact"]: a["bytes"] for a in artifacts},
             "views": {mandate: {"bytes": view["bytes"], "artifacts": len(view["mustRead"]),
                                 "admittedFiles": view["admittedFiles"]}
                       for mandate, view in views.items()}}
    print("session_audit inputs: " + "; ".join(
        f"{mandate} view {view['bytes']:,}B / {len(view['mustRead'])} artifacts"
        for mandate, view in views.items()), file=sys.stderr)
    result = {"head": head, "base": base, "sessionBase": session_base, "files": files, "commits": commits,
              "blobs": blob_path, "doctrineCommits": doctrine_artifact["artifact"],
              "mustRead": must_read, "artifacts": artifacts, "views": views, "sizes": sizes,
              "uncoveredText": text}
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=None, help="the harness root (default: the nearest ancestor of the cwd holding .claude/)")
    parser.add_argument("--base-ref")
    parser.add_argument("--session-base", required=True)
    parser.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--roster", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--widen", action="store_true")
    parser.add_argument("--committed-only", nargs="*", default=[],
                        help="peer-dirty widened paths: freeze HEAD, never their uncommitted hunks")
    try:
        a = parser.parse_args()
        result = freeze(root=a.root or harness_root(), out=a.out, roster=a.roster, session_base=a.session_base, base_ref=a.base_ref,
                        files=a.files, widen=a.widen, committed_only=a.committed_only)
        print(json.dumps(result))
        return 0
    except (ledger.ToolError, OSError, ValueError) as exc:
        print(f"session_audit inputs: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
