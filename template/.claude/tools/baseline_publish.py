#!/usr/bin/env python3
"""Run the baseline publication transaction's eight steps (§6 of the sync-baseline-v2 design).

    python3 .claude/tools/baseline_sync.py publish (--from-commit SHA | --from-worktree PATH)
        [--rows FILE] [--accept-hit ID]... [--over-upstream RELPATH]... [--dry-run] [--no-ci]
    python3 .claude/tools/baseline_sync.py publish --resume ID [--accept-hit ID]... [--open-only]

One journal (`.claude/.cache/baseline-publish/<id>.json`) records every step's result,
written atomically before the next step starts, so a crash anywhere is recoverable with
`--resume`. `--from-commit` publishes a consumer's own committed rows (verdict `push` in its
lock); `--from-worktree` publishes a baseline author worktree's `HEAD` tree directly — never
its commit history, so a planted token that only ever existed in an ancestor commit never
reaches the published tree.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
SCRIPT_DIR = TOOLS_DIR.parent / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import baseline_sync as sync  # noqa: E402
import baseline_identity  # noqa: E402
import autolearn_outcomes  # noqa: E402
import _git_run  # noqa: E402  (baseline_sync put hooks/ on the path)
from _proof_runner import catalog  # noqa: E402
import machine_slots  # noqa: E402

STEP_NAMES = (
    "collect", "classify", "materialize", "scrub",
    "validate", "publish", "update-lock", "check",
)


class PublishError(RuntimeError):
    """A publication step refused to continue."""


def _lf(data: bytes) -> bytes:
    if b"\x00" in data:
        return data  # binary: line-ending rewrite would corrupt it
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _git(repo: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[bytes]:
    try:
        result = sync.run_git_network(["git", "-C", str(repo), "-c", "core.longpaths=true", *args], args)
    except OSError as exc:
        raise PublishError(f"git {' '.join(args)} failed: {exc}") from exc
    if check and result.returncode != 0:
        detail = _lf(result.stderr).decode("utf-8", errors="replace").strip()
        raise PublishError(f"git {' '.join(args)} failed{(': ' + detail) if detail else ''}")
    return result


def _git_text(repo: Path, args: list[str]) -> str:
    return _lf(_git(repo, args).stdout).decode("utf-8", errors="replace").strip()


def _git_shows(repo: Path, commit: str, relpaths) -> dict[str, bytes | None]:
    """The LF bytes of each relpath at `commit`, None where it holds none, from one `git cat-file --batch`
    run, never a `git show` per row: a publication reads every row in several steps."""
    relpaths = list(dict.fromkeys(relpaths))
    try:
        blobs = sync._cat_file_many(repo, [f"{commit}:{relpath}" for relpath in relpaths])
    except sync.BaselineError as exc:
        raise PublishError(str(exc)) from exc
    return {relpath: _lf(blob) if blob is not None else None
            for relpath, blob in zip(relpaths, blobs or [None] * len(relpaths))}


_FOUND_OBJECT = re.compile(r"[0-9a-f]{40,64} [a-z]+ \d+")  # `--batch-check`'s line for an object it holds


def _git_present(repo: Path, specs: list[str]) -> set[str]:
    """The object specs `repo` holds, from one `git cat-file --batch-check` run (what `cat-file -e` asks of one)."""
    specs = list(dict.fromkeys(specs))
    if not specs:
        return set()
    result = _git_input(repo, ["cat-file", "--batch-check"], "".join(spec + "\n" for spec in specs))
    if result.returncode != 0:
        return set()  # no repository to read: as `cat-file -e` failing on each spec
    lines = _lf(result.stdout).decode("utf-8", errors="replace").splitlines()
    return {spec for spec, line in zip(specs, lines) if _FOUND_OBJECT.fullmatch(line)}


def _git_input(repo: Path, args: list[str], text: str) -> _git_run.GitResult:
    try:
        return _git_run.run(args, prefix=("-C", str(repo), "-c", "core.longpaths=true"), input=text.encode("utf-8"),
                            timeout=None)
    except OSError as exc:
        raise PublishError(f"git {' '.join(args)} failed: {exc}") from exc


def _git_modes(repo: Path, commit: str, relpaths: list[str]) -> dict[str, str]:
    """Each relpath's tree mode at `commit`, from one `git ls-tree` per command-line-sized chunk."""
    modes: dict[str, str] = {}
    for chunk in _argv_chunks(list(dict.fromkeys(relpaths))):
        result = _git(repo, ["ls-tree", "-z", commit, "--", *chunk], check=False)
        if result.returncode == 0:
            modes.update(baseline_identity.file_modes(result.stdout))
    return modes


def _argv_chunks(paths: list[str], budget: int = 24000):
    """`paths` in runs whose joined length stays under `budget`: a Windows command line stops at 32,767 characters."""
    chunk, size = [], 0
    for path in paths:
        if chunk and size + len(path) + 1 > budget:
            yield chunk
            chunk, size = [], 0
        chunk.append(path)
        size += len(path) + 1
    if chunk:
        yield chunk


def _write_lf(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    path.write_bytes(_lf(data))


def _write_json_atomic(path: Path, value: dict) -> None:
    payload = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_lf(payload))
            stream.flush()
            os.fsync(stream.fileno())
        sync.replace_path(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _journal_dir(root: Path) -> Path:
    return root / ".claude" / ".cache" / "baseline-publish"


def _journal_path(root: Path, journal_id: str) -> Path:
    return _journal_dir(root) / f"{journal_id}.json"


def _rows_sha(rows: list[str]) -> str:
    return hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode("utf-8")).hexdigest()


def _new_journal(source: dict, rows: list[str], row_meta: dict[str, dict],
                  dry_run: bool, no_ci: bool, full_battery: bool, baseline_before: str,
                  journal_id: str, supersedes: str | None) -> dict:
    return {
        "id": journal_id,
        "source": source,
        "worktree": {"path": None, "branch": None, "head": None, "committed": False},
        "baseline_sha_before": baseline_before,
        "baseline_sha_after": None,
        "dry_run": dry_run,
        "no_ci": no_ci,
        "full_battery": full_battery,
        "supersedes": supersedes,
        "owner_confirmed_at": None,
        "ci_wait_s": 0,
        "started_at": _now(),
        "finished_at": None,
        "rows_published": rows,
        "row_meta": row_meta,
        "rows_sha256": _rows_sha(rows),
        "rows_judged_count": 0,
        "pr_url": None,
        "ci_run_url": None,
        "steps": [
            {"name": name, "status": "pending", "started_at": None,
             "finished_at": None, "evidence": ""}
            for name in STEP_NAMES
        ],
    }


def _archive_attempt(item: dict) -> None:
    if item.get("started_at"):
        item.setdefault("attempts", []).append({key: item.get(key) for key in
                                                ("status", "started_at", "finished_at", "evidence")})


def _step(journal: dict, path: Path, index: int, action) -> object:
    item = journal["steps"][index]
    if item["status"] == "green":
        return None
    _archive_attempt(item)
    item["started_at"] = _now()
    item["status"] = "pending"
    _write_json_atomic(path, journal)
    try:
        value = action()
    except Exception as exc:
        item["status"] = "red"
        item["finished_at"] = _now()
        item["evidence"] = str(exc)
        _write_json_atomic(path, journal)
        raise
    item["status"] = "green"
    item["finished_at"] = _now()
    item["evidence"] = "ok" if value is None else str(value)
    _write_json_atomic(path, journal)
    return value


# ---------------------------------------------------------------------------
# Step 1: collect
# ---------------------------------------------------------------------------

def _validate_rows(root: Path, source: dict, rows: list[str], lock: dict) -> list[tuple[str, str]]:
    """(relpath, op) per row: `A` publishes the source commit's content, `D` a push row's committed deletion."""
    if len(set(rows)) != len(rows):
        raise PublishError("rows must be unique")
    collected = []
    shown = _git_shows(Path(source["repo"]), source["commit"], rows)
    for relpath in rows:
        entry = lock.get("files", {}).get(relpath)
        if entry is None:
            raise PublishError(f"row has no lock entry: {relpath}")
        judged = entry.get("judged") or {}
        if judged.get("verdict") != "push":
            raise PublishError(f"row is not judged push: {relpath}")
        content = shown[relpath]
        if content is None:
            deleted = _git_text(Path(source["repo"]), ["log", "-1", "--diff-filter=D", "--format=%H",
                                                       source["commit"], "--", relpath])
            if not deleted:
                raise PublishError(f"source commit has no row: {relpath}")
            collected.append((relpath, "D"))
            continue
        if judged.get("sha") != sync.content_sha(relpath, content):
            raise PublishError(f"judged sha does not match source commit: {relpath}")
        collected.append((relpath, "A"))
    return collected


def _collect_commit(root: Path, source: dict, requested: list[str] | None,
                     lock: dict) -> list[dict]:
    if requested is not None:
        relpaths = _validate_rows(root, source, requested, lock)
    else:
        rows = [relpath for relpath, entry in sorted(lock.get("files", {}).items())
                if (entry.get("judged") or {}).get("verdict") == "push"]
        relpaths = _validate_rows(root, source, rows, lock)
    return [
        {"relpath": relpath, "source_path": relpath, "dest_path": "template/" + relpath,
         "kind": "lock", "op": op}
        for relpath, op in relpaths
    ]


def _worktree_record(raw_path: str, op: str) -> dict:
    """§5: every record in the worktree diff publishes -- there is no scope filter, the
    parenthetical path list there is examples. A `template/` path is a lock record; any
    other repo-root path is a root record."""
    if raw_path.startswith("template/"):
        relpath = raw_path[len("template/"):]
        kind = "lock"
    else:
        relpath = raw_path
        kind = "root"
    return {"relpath": relpath, "source_path": raw_path, "dest_path": raw_path,
            "kind": kind, "op": op}


def _parse_diff_records(raw: str) -> list[dict]:
    """Parse `git diff --name-status -z` output into worktree records. A `R` (rename)
    record removes the old path and adds the new one; a `C` (copy) record keeps its
    source untouched and only adds the new path."""
    parts = raw.split("\x00")
    records: list[dict] = []
    i = 0
    while i < len(parts):
        code = parts[i]
        if not code:
            i += 1
            continue
        if code[0] in ("R", "C"):
            old_path, new_path = parts[i + 1], parts[i + 2]
            i += 3
            if code[0] == "R":
                records.append(_worktree_record(old_path, "D"))
            records.append(_worktree_record(new_path, "A"))
        else:
            path = parts[i + 1]
            i += 2
            records.append(_worktree_record(path, code[0]))
    return records


def _diff_records(worktree: Path, pinned_sha: str) -> list[dict]:
    """Every changed path between `pinned_sha` and `HEAD` (§5: every record publishes)."""
    result = _git(worktree, ["diff", "--name-status", "-z", f"{pinned_sha}..HEAD"])
    raw = _lf(result.stdout).decode("utf-8", errors="replace")
    return _parse_diff_records(raw)


def _collect_worktree(worktree: Path, pinned_sha: str, requested: list[str] | None) -> list[dict]:
    records = _diff_records(worktree, pinned_sha)
    if not records:
        raise PublishError("--from-worktree has no changes since the pinned baseline commit")
    if requested is not None:
        if len(set(requested)) != len(requested):
            raise PublishError("rows must be unique")
        by_relpath = {record["relpath"]: record for record in records}
        missing = [relpath for relpath in requested if relpath not in by_relpath]
        if missing:
            raise PublishError("row not found in worktree diff: " + ", ".join(missing))
        records = [by_relpath[relpath] for relpath in requested]
    return records


def _collect(root: Path, source: dict, requested: list[str] | None, lock: dict,
             worktree_source: Path | None, pinned_sha: str) -> list[dict]:
    if source["kind"] == "worktree":
        return _collect_worktree(worktree_source, pinned_sha, requested)
    return _collect_commit(root, source, requested, lock)


MOVED_STATES = ("diverged", "upstream-updated")


def _proofs_left_behind(root: Path, lock: dict, source: dict, records: list[dict], reader) -> list[str]:
    """A shipped row and its proofs travel together. Returns each proof the runner binds to a shipped row that the
    baseline holds at a copy other than the source commit's and the rows leave out; a proof the baseline lacks
    runs in no consumer lane, and one the source commit lacks has nothing to ship. A proof whose row is not
    `tracked` (a fork or a local copy) cannot travel without overwriting the baseline's copy, so it is left to the
    battery (the PR's CI, or step 5 under `--full-battery`), which runs the baseline's copy against the shipped rows."""
    shipped = {r["relpath"] for r in records if r["kind"] == "lock" and r["op"] != "D"}
    if not shipped:
        return []
    subs = lock.get("substitutions", {})
    files = lock.get("files", {})
    upstream: dict[str, str] = {}
    for path in sync._harness_tests().select_for(str(root), sorted(shipped)):
        rel = Path(os.path.relpath(path, root)).as_posix()
        if rel in shipped or (files.get(rel) or {}).get("status", "tracked") != "tracked":
            continue
        text = sync.upstream_text(reader, rel, subs)
        if text is not None:
            upstream[rel] = text
    try:
        blobs = sync._cat_file_many(Path(source["repo"]), [f"{source['commit']}:{rel}" for rel in upstream])
    except sync.BaselineError as exc:
        raise PublishError(str(exc)) from exc
    return [rel for rel, blob in zip(upstream, blobs or [None] * len(upstream))
            if blob is not None and sync.render_local(rel, sync.row_text(rel, blob), subs) != upstream[rel]]


def _read_check_states(root: Path, lock: dict, source: dict, records: list[dict], baseline_cache: Path,
                       baseline_sha: str, over_upstream: list[str]) -> str:
    """Step 1 reads `check`'s state of each row a commit source ships, against the freshly pinned baseline, and
    returns the counts as evidence. A row whose baseline copy changed since its base (`diverged`,
    `upstream-updated`) would have that change overwritten, and another consumer's published work is lost to every
    lane that pins the baseline, so it refuses unless the owner declined that exact
    upstream copy: `--over-upstream <relpath>` records the decline on the lock row (`declined.upstream` is the
    baseline copy's sha), and a later publish reads it there until the baseline moves again. A worktree source
    authors upstream first, so its rows have no consumer state to read."""
    if source["kind"] != "commit":
        return ""
    files, subs = lock.get("files", {}), lock.get("substitutions", {})
    reader = sync.BaselineSource(baseline_cache, baseline_sha, sync._BatchReader(baseline_cache, baseline_sha))
    counts: dict[str, int] = {}
    refused: list[str] = []
    declare: dict[str, str] = {}
    try:
        for record in records:
            entry = files.get(record["relpath"])
            if record["kind"] != "lock" or record["op"] != "A" or entry is None:
                continue
            state = sync._v2_state(root, reader, lock, record["relpath"], entry)
            counts[state] = counts.get(state, 0) + 1
            if state not in MOVED_STATES:
                continue
            upstream = sync._upstream_sha(reader, record["relpath"], subs)
            if upstream is not None and (entry.get("declined") or {}).get("upstream") == upstream:
                continue
            if record["relpath"] in over_upstream and upstream is not None:
                declare[record["relpath"]] = upstream
                continue
            refused.append(f"  {record['relpath']}: {state}; the baseline's copy changed since this row's base, so "
                           f"publishing overwrites that change; run a bare `pull` first, or "
                           f"publish over it with `--over-upstream {record['relpath']}`")
        left = _proofs_left_behind(root, lock, source, records, reader)
    finally:
        reader.close()
    if left:
        refused.append(f"  {len(left)} proof(s) the runner binds to a shipped row differ from the baseline's copy and "
                       f"are not in the rows; the baseline's older copy runs against the newer row in every consumer "
                       f"lane. Judge them with `judge <proof> --verdict push`, then rebuild the rows file:\n"
                       + "\n".join(f"    {rel}" for rel in left))
    if refused:
        raise PublishError("publish refused:\n" + "\n".join(refused))
    if declare:
        def apply(current: dict):
            for relpath, upstream in declare.items():
                current["files"][relpath]["declined"] = {"upstream": upstream, "at": _now()}
            return sorted(declare)
        sync.mutate_lock(root, apply)
    text = ", ".join(f"{state} {count}" for state, count in sorted(counts.items()))
    return ("; check states: " + text if text else "") + (
        "; over upstream (declined): " + ", ".join(sorted(declare)) if declare else "")


# ---------------------------------------------------------------------------
# Step 2: classify
# ---------------------------------------------------------------------------

def _candidates(source: dict, lock: dict) -> list[str]:
    repo = Path(source["repo"])
    result = _git(repo, ["ls-tree", "-r", "--name-only", source["commit"], "--", ".claude"])
    return sync.candidate_paths(repo, lock, _lf(result.stdout).decode(errors="replace").splitlines())


def _classify(source: dict, lock: dict) -> str:
    if source["kind"] == "worktree":
        return "no candidates (worktree source)"
    candidates = _candidates(source, lock)
    if candidates:
        raise PublishError("source has candidates: " + ", ".join(candidates))
    return "no candidates"


# ---------------------------------------------------------------------------
# Step 3: materialize
# ---------------------------------------------------------------------------

MANIFEST_LAYERS = ("pure", "coding", "godot")
LAYER_ENTRIES = ("tools", "layer_entries.json")  # baseline-root path parts


def _pinned_manifest_layers(cache: Path, baseline_sha: str) -> dict[str, str]:
    shown = _git(cache, ["show", f"{baseline_sha}:baseline.manifest.json"], check=False)
    if shown.returncode != 0:
        return {}
    return {entry["path"]: entry.get("layer") for entry in json.loads(shown.stdout).get("files", [])}


def _source_layers(source: dict) -> dict[str, str]:
    """A worktree source's own layers at its commit: the layer of a file only the baseline has, which no
    consumer lock row can carry. Its generated `baseline.manifest.json` holds every file's layer, the
    pattern-classified ones included; a `tools/layer_entries.json` entry outranks it, as in
    gen_manifest. A commit source has none."""
    if source.get("kind") != "worktree":
        return {}
    shown = _git_shows(Path(source["repo"]), source["commit"], ["baseline.manifest.json", "/".join(LAYER_ENTRIES)])
    manifest, entries = shown["baseline.manifest.json"], shown["/".join(LAYER_ENTRIES)]
    layers = {entry["path"]: entry.get("layer") for entry in json.loads(manifest).get("files", [])} if manifest else {}
    layers.update(json.loads(entries).get("entries") or {} if entries else {})
    return layers


def _new_row_layers(records: list[dict], lock: dict, cache: Path, baseline_sha: str,
                    source_layers: dict[str, str] | None = None) -> dict[str, str]:
    """Template relpath -> layer for each lock row the pinned baseline does not have yet, and for
    each existing row whose layer differs from the pinned manifest's (a layer move). A worktree
    source's own layers decide (it is the baseline's tree; the lock is one consumer's view), else the
    lock's; a new row with neither refuses: validate's `gen_manifest.py --check` fails on any
    unclassified file."""
    layers, missing = {}, []
    pinned = _pinned_manifest_layers(cache, baseline_sha)
    rows = [record for record in records if record.get("kind") == "lock" and record["op"] != "D"]
    present = _git_present(cache, [f"{baseline_sha}:{record['dest_path']}" for record in rows])
    for record in rows:
        layer = (source_layers or {}).get(record["relpath"]) \
            or (lock.get("files", {}).get(record["relpath"]) or {}).get("layer")
        if f"{baseline_sha}:{record['dest_path']}" in present:
            template_rel = record["dest_path"][len("template/"):]
            if layer in MANIFEST_LAYERS and pinned.get(template_rel) not in (None, layer):
                layers[template_rel] = layer
            continue
        if layer in MANIFEST_LAYERS:
            layers[record["dest_path"][len("template/"):]] = layer
        else:
            missing.append(record["relpath"])
    if missing:
        raise PublishError(
            "new row(s) have no baseline layer: " + ", ".join(missing)
            + "; record each with `baseline_sync.py classify <relpath> --status tracked --layer pure|coding|godot`"
        )
    return layers


def _record_layers_and_regenerate_manifest(worktree: Path, layers: dict[str, str]) -> None:
    """Merge new rows' layers into `tools/layer_entries.json`, then regenerate the manifest, so
    validate's `gen_manifest.py --check` sees every published file classified and the manifest current."""
    if layers:
        entries_path = worktree.joinpath(*LAYER_ENTRIES)
        data = json.loads(entries_path.read_text(encoding="utf-8")) if entries_path.exists() else {"version": 1}
        merged = dict(data.get("entries") or {})
        merged.update(layers)
        data["entries"] = dict(sorted(merged.items()))
        _write_lf(entries_path, json.dumps(data, indent=2) + "\n")
    if (worktree / "tools" / "gen_manifest.py").is_file():
        _run_python_args(worktree, ["tools/gen_manifest.py"], "gen_manifest.py")


def _regenerate_composed_template(worktree: Path) -> None:
    """Render the template's composed outputs from the inputs this publish just wrote, and stage them:
    a row that composes one (`memory_domains.base.md`, a settings overlay) otherwise ships without the
    output that must equal it, and the baseline's root proof fails on the drift. A baseline without
    the template engine has nothing to render."""
    template = worktree / "template"
    if not (template / ".claude" / "tools" / "baseline_sync.py").is_file():
        return
    output = _run_python_args(
        template, [".claude/tools/baseline_sync.py", "compose", "--template"], "compose --template")
    written = [line.split(": ", 1)[1] for line in output.splitlines() if line.startswith("composed: ")]
    for chunk in _argv_chunks(["template/" + rel for rel in written]):
        _git(worktree, ["add", "-f", "--", *chunk])


def _materialize(root: Path, source: dict, records: list[dict], lock: dict,
                  cache: Path, baseline_sha: str, worktree: Path, branch: str) -> str:
    layers = _new_row_layers(records, lock, cache, baseline_sha, _source_layers(source))
    if worktree.exists():
        raise PublishError(f"publication worktree already exists: {worktree}")
    # A `--resume` that redoes this step (worktree lost between runs) reuses the same
    # journal id, hence the same branch name; that branch, and its administrative worktree
    # registration, may still exist from the lost attempt even though its directory is
    # gone. Prune stale registrations and reuse the branch instead of failing on "branch
    # already exists" / "missing but already registered worktree".
    _git(cache, ["worktree", "prune"])
    branch_exists = _git(
        cache, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], check=False
    ).returncode == 0
    if branch_exists:
        sync.add_worktree(cache, [str(worktree), branch])
    else:
        sync.add_worktree(cache, ["-b", branch, str(worktree), baseline_sha])
    repo, commit = Path(source["repo"]), source["commit"]
    shipped = [record["source_path"] for record in records if record["op"] != "D"]
    contents = _git_shows(repo, commit, shipped)
    modes = _git_modes(repo, commit, shipped)
    removed, staged = [], {"100755": [], "100644": []}
    for record in records:
        content = contents[record["source_path"]] if record["op"] != "D" else None
        destination = worktree / record["dest_path"]
        if content is None:
            if destination.exists():
                removed.append(record["dest_path"])
            continue
        _write_lf(destination, content)
        mode = modes.get(record["source_path"])
        if mode in staged:
            if os.name == "posix":
                os.chmod(destination, 0o755 if mode == "100755" else 0o644)
            staged[mode].append(record["dest_path"])
    for chunk in _argv_chunks(removed):
        _git(worktree, ["rm", "-q", "--", *chunk])
    for mode, paths in staged.items():
        for chunk in _argv_chunks(paths):
            _git(worktree, ["add", "-f", "--", *chunk])
            _git(worktree, ["update-index", "--chmod=+x" if mode == "100755" else "--chmod=-x", "--", *chunk])
    _record_layers_and_regenerate_manifest(worktree, layers)
    _regenerate_composed_template(worktree)
    # A new branch starts at the pin and nothing above commits: its HEAD is the pin.
    return baseline_sha if not branch_exists else _git_text(worktree, ["rev-parse", "HEAD"])


# ---------------------------------------------------------------------------
# Step 4: scrub
# ---------------------------------------------------------------------------

def _hit_id(hit) -> str:
    return getattr(hit, "id", None) or f"{hit['path']}:{hit['line']}:{hit['token_kind']}:{hit['token_digest']}"


def _judged_accepted_hits(records: list[dict], lock: dict) -> set[str]:
    """Hit ids a `judge --accept-hit` recorded on each published row, in the scan's worktree-path form."""
    files = lock.get("files", {})
    accepted = set()
    for record in records:
        judged = (files.get(record["relpath"]) or {}).get("judged") or {}
        for hit_id in judged.get("accepted_hits", []):
            if hit_id.startswith(record["relpath"] + ":"):
                accepted.add(record["dest_path"] + hit_id[len(record["relpath"]):])
    return accepted


def _scrub(worktree: Path, records: list[dict], lock: dict,
           accept_hits: list[str], profile: dict) -> str:
    for record in records:
        if record["op"] == "D":
            continue  # deletions have no content
        destination = worktree / record["dest_path"]
        if not destination.exists():
            continue
        original = destination.read_bytes()
        stripped = sync.strip_provenance(record["relpath"], original)
        if sync.is_binary(original):
            continue  # binary rows publish byte-for-byte: no provenance strip, no reverse substitution
        if record["kind"] == "lock":
            rendered = stripped.decode("utf-8", errors="replace")
            _write_lf(destination, sync.reverse_for(record["relpath"], rendered, lock.get("substitutions", {})))
        elif stripped != original:  # root files skip reverse substitution (§5)
            _write_lf(destination, stripped)
    _git(worktree, ["add", "-A"])
    diff_text = _lf(_git(worktree, ["diff", "--cached"]).stdout).decode("utf-8", errors="replace")
    # The worktree's HEAD is the shared repo's current tree: what it holds is already public.
    leaks = profile.get("leaks")
    if leaks is None:
        leaks = baseline_identity.leak_index_for_repo("HEAD", worktree)
    hits = baseline_identity.scan_changed(diff_text, {**profile, "leaks": leaks})
    accepted = set(accept_hits) | _judged_accepted_hits(records, lock)
    remaining = [hit for hit in hits if _hit_id(hit) not in accepted]
    if remaining:
        raise PublishError("identity scan found hit(s): " + ", ".join(_hit_id(h) for h in remaining))
    used = sorted(accepted & {_hit_id(hit) for hit in hits})
    unchecked = f"; leak gate: {leaks.notice} (unchecked, not clean)" if leaks.notice else ""
    return "accepted hits: " + (", ".join(used) if used else "none") + unchecked


# ---------------------------------------------------------------------------
# Step 5: validate
# ---------------------------------------------------------------------------

def _battery_counts_match(worktree: Path) -> None:
    """Require the installed worktree and the index to expose the same proof inventory."""
    template = worktree / "template"
    if not (template / ".claude/scripts/harness_tests.py").is_file():
        return
    root = str(template)
    discovered = catalog.View.worktree(root).discover()
    expected = catalog.View.index(root).discover()
    if discovered != expected:
        raise PublishError(
            f"battery discovery mismatch: worktree-only {sorted(set(discovered) - set(expected))}; "
            f"index-only {sorted(set(expected) - set(discovered))}"
        )


def _run_python_args(worktree: Path, args: list[str], label: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [sys.executable, *args], cwd=str(worktree), env=None if env is None else {**os.environ, **env},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, stdin=subprocess.DEVNULL,
    )
    out = _lf(result.stdout + result.stderr).decode("utf-8", errors="replace").strip()
    if result.returncode != 0:
        raise PublishError(f"{label} failed" + ((": " + out) if out else ""))
    return out


def _is_workflow_row(relpath: str) -> bool:
    return relpath.startswith(".github/workflows/")


def _battery_mode(records: list[dict], full_battery: bool) -> tuple[str, str]:
    """The PR's CI runs the template battery and the root proofs on Linux, and the land's main check runs the
    same proofs on Windows, so a local run repeats both on the session's path; only the flag asks for it."""
    return ("full", "flag") if full_battery else ("ci", "the PR's CI runs the battery and root proofs")


def _validate(worktree: Path, records: list[dict], full_battery: bool) -> str:
    """Run every check without stopping at a red: manifest, audit and the battery count; with
    `--full-battery`, the root proofs and the whole template battery too. All reds go into one
    PublishError. Each check takes a machine lane; the battery is a coordinator whose proofs take
    their own lanes in the same pool."""
    mode, reason = _battery_mode(records, full_battery)
    reds: list[str] = []
    outputs: list[str] = []
    harness_script = worktree / "template" / ".claude" / "scripts" / "harness_tests.py"
    has_battery = harness_script.is_file()

    def run_check(args: list[str], label: str) -> str:
        env = machine_slots.proof_environment(dict(os.environ, HARNESS_SLOT_BUDGET="1"))
        return _run_python_args(worktree, args, label, env)

    def counts_check() -> str:
        _battery_counts_match(worktree)
        return ""

    # (label, callable, is_battery) in the order reds and outputs are reported.
    tasks: list[tuple[str, object, bool]] = [
        ("gen_manifest.py --check", lambda: run_check(["tools/gen_manifest.py", "--check"], "gen_manifest.py --check"), False),
        ("audit_baseline.py --strict",
         lambda: run_check(["tools/audit_baseline.py", "--strict"], "audit_baseline.py --strict"), False),
    ]
    tests_root = worktree / "tests"
    if tests_root.is_dir() and mode == "full":
        for test_path in sorted(tests_root.glob("test_*.py")):
            rel, name = str(test_path.relative_to(worktree)), f"tests/{test_path.name}"
            tasks.append((name, lambda rel=rel, name=name: run_check([rel], name), False))
    battery_label = ""
    if has_battery:
        tasks.append(("battery counts", counts_check, False))
    if has_battery and mode == "full":
        args, battery_label, battery_cwd = ["template/.claude/scripts/harness_tests.py"], "harness_tests.py", worktree
        battery_env = machine_slots.proof_environment(os.environ)
        battery_env["HARNESS_REUSE_PASSES"] = "1"
        tasks.append((battery_label, lambda: _run_python_args(battery_cwd, args, battery_label, battery_env), True))

    # Longest known first, so the pool's start order puts the long tasks ahead of the short ones.
    head = (battery_label, "tests/test_bootstrap.py", "tests/test_audit_baseline.py", "audit_baseline.py --strict")
    submit_order = sorted(range(len(tasks)), key=lambda i: head.index(tasks[i][0]) if tasks[i][0] in head else len(head))
    spans: dict[int, tuple[float, float]] = {}
    results: dict[int, tuple[str, str]] = {}

    def run_task(index: int) -> None:
        start = time.monotonic()
        try:
            with contextlib.nullcontext() if tasks[index][2] else machine_slots.guard(notice=True):
                results[index] = (tasks[index][1](), "")
        except machine_slots.SlotStoreError as exc:
            results[index] = ("", "machine slots unavailable: %s" % exc)
        except Exception as exc:
            results[index] = ("", str(exc))
        spans[index] = (start, time.monotonic())

    windows_start = time.monotonic()
    workers = 1 if machine_slots.inherited() else max(1, machine_slots.capacity(machine_slots.slot_dir()) + 1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for future in [pool.submit(run_task, i) for i in submit_order]:
            future.result()
    windows_elapsed = time.monotonic() - windows_start

    battery_elapsed = 0.0
    battery_output = "no harness runner"
    battery_failed = False
    check_spans = [spans[i] for i, task in enumerate(tasks) if not task[2]]
    checks_elapsed = max(e for _, e in check_spans) - min(s for s, _ in check_spans) if check_spans else 0.0
    task_times: list[str] = []
    for index, (label, _, is_battery) in enumerate(tasks):
        output, red = results[index]
        task_times.append(f"{label}={spans[index][1] - spans[index][0]:.3f}s")
        if red:
            reds.append(red)
        if is_battery:
            battery_elapsed = spans[index][1] - spans[index][0]
            battery_failed = bool(red)
            battery_output = red or output
        elif output:
            outputs.append(output)
    selected = [line.strip() for line in battery_output.splitlines()
                if battery_failed and line.startswith(("OK ", "FAIL ", "CANNOT-RUN "))]
    proofs = ", ".join(selected) or ("full battery" if mode == "full" else "the PR's CI")
    header = (f"mode={mode}; reason={reason}; proofs={proofs}; checks={checks_elapsed:.3f}s; "
              f"battery={battery_elapsed:.3f}s; windows={windows_elapsed:.3f}s; {'; '.join(task_times)}")
    if reds:
        raise PublishError(f"{header}; {len(reds)} red(s):\n" + "\n".join(f"RED {r}" for r in reds))
    return header + "; " + "; ".join(o for o in outputs if o)


# ---------------------------------------------------------------------------
# Step 6: publish (push, PR, checks, merge)
# ---------------------------------------------------------------------------

def _resolve_gh() -> str:
    found = shutil.which("gh")
    if not found:
        raise PublishError("gh is not on PATH")
    return found


_GH_READ_ONLY = {("pr", "checks"), ("pr", "view"), ("pr", "list"), ("run", "view"),
                 ("run", "list"), ("repo", "view")}


def _gh_reads_only(args: list[str]) -> bool:
    """True for a gh call that cannot change remote state, so a rerun after a reset is safe."""
    if args[:1] == ["api"]:
        for index, item in enumerate(args):
            if item in ("-X", "--method") and args[index + 1:index + 2] and args[index + 1].upper() != "GET":
                return False
            if item.upper().startswith(("-XPOST", "-XPATCH", "-XPUT", "-XDELETE")):
                return False
            if item.startswith("--method=") and item.split("=", 1)[1].upper() != "GET":
                return False
        return not any(item in ("-f", "-F", "--field", "--raw-field", "--input") for item in args)
    return tuple(args[:2]) in _GH_READ_ONLY


def _gh_run(cmd: list[str], cwd: Path, use_shell: bool) -> subprocess.CompletedProcess[bytes]:
    """One `gh` invocation as the process runs it. The one seam a proof replaces to answer a poll from
    planted state without an interpreter start; every retry, timeout and argv decision stays in `_gh`."""
    if use_shell:
        return subprocess.run(
            subprocess.list2cmdline(cmd), cwd=str(cwd), shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            timeout=sync.NETWORK_CALL_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
        )
    return subprocess.run(
        cmd, cwd=str(cwd),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        timeout=sync.NETWORK_CALL_TIMEOUT_S,
        stdin=subprocess.DEVNULL,
    )


def _gh(cwd: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    exe = _resolve_gh()
    cmd = [exe, *args]
    use_shell = os.name == "nt" and exe.lower().endswith((".cmd", ".bat"))

    def _once() -> subprocess.CompletedProcess[bytes]:
        return _gh_run(cmd, cwd, use_shell)

    try:
        result = sync.run_with_network_retry(
            f"gh {' '.join(args[:2])}", _once, retryable=_gh_reads_only(args))
    except OSError as exc:
        raise PublishError(f"gh {' '.join(args)} failed: {exc}") from exc
    return result


def _gh_text(cwd: Path, args: list[str]) -> str:
    result = _gh(cwd, args)
    if result.returncode != 0:
        detail = _lf(result.stderr).decode("utf-8", errors="replace").strip()
        raise PublishError(f"gh {' '.join(args)} failed" + ((": " + detail) if detail else ""))
    return _lf(result.stdout).decode("utf-8", errors="replace").strip()


def _carried_rows(lock: dict, rows: list[str]) -> list[str]:
    carried = []
    for relpath in rows:
        judged = (lock.get("files", {}).get(relpath) or {}).get("judged") or {}
        if judged.get("carried_from"):
            carried.append(f"- {relpath}: judged {judged['carried_from'][:8]}, carried to {judged['sha'][:8]}")
    return carried


def _row_lines(rows: list[str], row_meta: dict[str, dict] | None = None) -> list[str]:
    """One line per published row, naming its op: the PR body and the commit message share it."""
    meta = row_meta or {}
    return [f"- {relpath} ({meta.get(relpath, {}).get('op', 'A')})" for relpath in rows]


def _source_subject(source: dict) -> str:
    return _git_text(Path(source["repo"]), ["log", "-1", "--format=%s", source["commit"]])


def _row_reasons(root: Path, rows: list[str]) -> list[tuple[str, str]]:
    """The newest `autolearn_outcomes.jsonl` reason per row whose target is a published relpath, in
    publication order, read from rows that landed a change (`outcome: applied`): a later row that recorded a
    slip and landed nothing is not why the published text changed. A row with no such ledger row gets no line."""
    records, _bad = autolearn_outcomes.read_rows(str(root / ".claude" / "autolearn_outcomes.jsonl"))
    newest: dict[str, str] = {}
    for record in records:
        target = str(record.get("target") or "")
        reason = str(record.get("reason") or "").strip()
        if target and reason and record.get("outcome") == "applied":
            newest[target] = reason
    return [(relpath, newest[relpath]) for relpath in rows if relpath in newest]


_WITHHELD_WHY = "withheld by the identity profile or the leak gate"


def _message_hits(profile: dict, texts: list[str]) -> list[list]:
    """Per-text identity and leak hits, through the same engine `_scrub` uses: one synthetic added-line
    diff, so each hit's line number is its text's 1-based index. A text's own line breaks fold to spaces."""
    flat = [" ".join(text.splitlines()) for text in texts]
    diff = "--- a/message\n+++ b/message\n@@ -0,0 +1,%d @@\n" % len(flat)
    diff += "".join(f"+{text}\n" for text in flat)
    per_text: list[list] = [[] for _ in texts]
    for hit in baseline_identity.scan_changed(diff, profile):
        line = getattr(hit, "line", 0)
        if isinstance(line, int) and 1 <= line <= len(texts):
            per_text[line - 1].append(hit)
    return per_text


def _withhold_identity_lines(profile: dict, entries: list[tuple[str, str, str]]
                             ) -> tuple[list[tuple[str, str, str]], list[dict]]:
    """Split `(part, row, text)` lines into kept and withheld, rescanning what is kept until it is clean: a
    leak run that crossed a withheld line's neighbours is judged again as the text the commit will hold. A
    withheld line is named in the journal by its part, row and hit kinds only: the text itself never enters
    the shared baseline. `profile["leaks"]` is the pre-push gate's index, so a line it refuses is withheld
    here instead of at the push."""
    kept = list(entries)
    withheld: list[dict] = []
    while kept:
        flagged = {index: hits for index, hits in enumerate(_message_hits(profile, [text for *_head, text in kept]))
                   if hits}
        if not flagged:
            break
        for index, hits in flagged.items():
            part, row, _text = kept[index]
            withheld.append({"part": part, "row": row, "hit_kinds": sorted({hit.token_kind for hit in hits})})
        kept = [entry for index, entry in enumerate(kept) if index not in flagged]
    return kept, withheld


def _count_line(withheld: list[dict], part: str, noun: str) -> list[str]:
    """The one line that stands where `part` lines were withheld, so the text still accounts for every one."""
    count = sum(1 for entry in withheld if entry["part"] == part)
    return [f"- {count} {noun} {_WITHHELD_WHY}"] if count else []


def _publish_message(root: Path, journal: dict, profile: dict, label: str) -> tuple[str, str]:
    """The publish commit's title and body: what shipped, from where, and why. The body is what a
    consumer's `git log --grep` finds when it looks for a fix's origin in the baseline clone, so the
    source is the hashed consumer label -- never the local checkout path -- and a line the identity profile
    or the leak index in `profile` flags (a session id, an owner's words) is left out and recorded on the
    journal instead. Withheld row lines leave one count line."""
    source = journal["source"]
    rows = journal["rows_published"]
    subject = _source_subject(source)
    entries = [("subject", "source_subject", subject),
               *(("row", relpath, line) for relpath, line in zip(rows, _row_lines(rows, journal.get("row_meta")))),
               *(("why", relpath, f"- {relpath}: {reason}") for relpath, reason in _row_reasons(root, rows))]
    kept, withheld = _withhold_identity_lines(profile, entries)

    def text_of(part: str) -> list[str]:
        return [text for kept_part, _row, text in kept if kept_part == part]

    lines = [f"Source: {source['kind']} {label} @ {source['commit']}"]
    if text_of("subject"):
        lines.append(f"Source subject: {subject}")
    lines.append("Rows:")
    lines.extend(text_of("row"))
    lines.extend(_count_line(withheld, "row", "row line(s)"))
    if text_of("why"):
        lines.append("Why:")
        lines.extend(text_of("why"))
    journal["message_withheld"] = withheld
    return f"feat(baseline): publish {journal['id']}", "\n".join(lines)


def _write_pr_body(path: Path, journal_id: str, source: dict, rows: list[str],
                    step_evidence: list[dict], carried: list[str] | None = None,
                    row_meta: dict[str, dict] | None = None, label: str = "",
                    withheld: list[dict] | None = None, *, profile: dict) -> list[dict]:
    """Write the PR body and return the lines `profile` withheld from it, by part, row and hit kinds. Every
    line that names a row or carries journal text passes the same screen as the commit message; a withheld
    line leaves a count line, and a withheld row's name is never listed under the withheld message lines."""
    withheld = withheld or []
    carried = carried or []
    named = [entry["row"] for entry in withheld]
    kept, dropped = _withhold_identity_lines(profile, [
        *(("row", relpath, line) for relpath, line in zip(rows, _row_lines(rows, row_meta))),
        *(("carried", str(index), line) for index, line in enumerate(carried)),
        *(("name", row, f"- {row}") for row in named),
        *(("step", step["name"], f"- {step['name']}: {step['evidence']}") for step in step_evidence),
    ])

    def text_of(part: str) -> list[str]:
        return [text for kept_part, _row, text in kept if kept_part == part]

    kept_by_key = {(part, row): text for part, row, text in kept}
    names = [text[2:] for text in text_of("name")]
    lines = [
        f"# baseline publish {journal_id}",
        "",
        f"Source: {source['kind']} `{label}` @ `{source['commit']}`",
        "",
        "## Rows",
        *text_of("row"),
        *_count_line(dropped, "row", "row line(s)"),
        "",
        *(["## Carried rows", *text_of("carried"), *_count_line(dropped, "carried", "carried row(s)"), ""]
          if carried else []),
        *(["## Withheld message lines",
           f"- {len(withheld)} withheld: " + ", ".join(names)
           + (f" ({len(named) - len(names)} not named)" if len(names) < len(named) else ""), ""]
          if withheld else []),
        "## Steps 1-5",
        *(kept_by_key.get(("step", step["name"]), f"- {step['name']}: {_WITHHELD_WHY}") for step in step_evidence),
    ]
    _write_lf(path, "\n".join(lines) + "\n")
    return dropped


def _pinned_has_ci_workflow(baseline_cache: Path, pinned_sha: str) -> bool:
    workflow = ".github/workflows/baseline.yml"
    return _git_shows(baseline_cache, pinned_sha, [workflow])[workflow] is not None


# GitHub registers a pull request's workflow run a few seconds after `pr create`; until then
# `gh pr checks` exits 1 with "no checks reported". Step 6 polls until checks exist, and gives up
# when no check registers, or no answer is readable, for this long.
CHECKS_REGISTER_WAIT_S = 180.0
CHECKS_POLL_S = 10.0  # gh's own watch default interval


def _wait_for_checks(worktree: Path, pr_url: str) -> tuple[bool, str]:
    """Poll `gh pr checks --required --json` with short calls. Returns (green, detail); detail names the failed
    required checks. A lane no ruleset requires (the Linux lanes) reports after the merge, as a main-check row."""
    began = time.monotonic()
    seen_checks = False
    unreadable_since: float | None = None
    while True:
        polled = _gh(worktree, ["pr", "checks", pr_url, "--required", "--json", "name,state,bucket"])
        out = _lf(polled.stdout).decode("utf-8", errors="replace")
        err = _lf(polled.stderr).decode("utf-8", errors="replace")
        try:
            checks = json.loads(out or "[]")
        except json.JSONDecodeError:
            checks = None
        if isinstance(checks, list) and checks:
            seen_checks = True
            unreadable_since = None
            failed = [c for c in checks if c.get("bucket") not in ("pass", "skipping", "pending")]
            if failed:
                return False, ", ".join(f"{c.get('name')}: {c.get('state')}" for c in failed)
            if not any(c.get("bucket") == "pending" for c in checks):
                return True, ""
        elif "checks reported" in out + err:
            unreadable_since = None
            if not seen_checks and time.monotonic() - began >= CHECKS_REGISTER_WAIT_S:
                raise PublishError(
                    f"no required CI checks registered on {pr_url} within {int(CHECKS_REGISTER_WAIT_S)} s"
                )
        else:
            if unreadable_since is None:
                unreadable_since = time.monotonic()
            elif time.monotonic() - unreadable_since > CHECKS_REGISTER_WAIT_S:
                raise PublishError(
                    f"no readable CI answer on {pr_url} for {int(CHECKS_REGISTER_WAIT_S)} s: {err.strip()}"
                )
        time.sleep(CHECKS_POLL_S)


def _ci_run_url(worktree: Path, pr_url: str) -> str | None:
    """The workflow run behind the PR's checks, green or red: `gh pr checks --json` gives each check's job
    link (`.../actions/runs/<run>/job/<job>`); the run URL is that link without its job segment."""
    listed = _gh(worktree, ["pr", "checks", pr_url, "--json", "name,state,link"])
    try:  # gh exits non-zero on a red or pending check and still prints the JSON
        checks = json.loads(_lf(listed.stdout).decode("utf-8", errors="replace") or "[]")
    except json.JSONDecodeError:
        return None
    for check in checks:
        link = str(check.get("link") or "")
        if "/actions/runs/" in link:
            return link.split("/job/", 1)[0]
    return None


def _consumer_label_for(root: Path) -> str:
    """The hashed consumer id the baseline already uses in place of a local checkout path."""
    lock = sync.load_lock(root)
    return baseline_identity._consumer_label(lock.get("baseline_repo") or "", root.name)


def _commit_publication(worktree: Path, title: str, message: str) -> None:
    """Commit the staged publication as the publisher identity, passed on the command, never written to
    the config a linked worktree shares with the cache clone. The message goes through a file: its row
    list outgrows the OS command-line limit."""
    with tempfile.TemporaryDirectory(prefix="publish_msg_") as tmp:
        message_file = Path(tmp) / "message.txt"
        _write_lf(message_file, title + "\n\n" + message + "\n")
        _git(worktree, ["-c", "user.name=baseline-publisher", "-c", "user.email=baseline@invalid",
                         "commit", "-q", "-F", str(message_file)])


def _open_pr(worktree: Path, journal: dict, journal_path: Path, root: Path,
             branch: str, journal_id: str, profile: dict) -> str:
    """Commit the publication, push `branch` and open its PR (or find the one already open); records `pr_url`."""
    if not journal["worktree"].get("committed"):
        _git(worktree, ["add", "-A"])
        status = _git(worktree, ["status", "--porcelain"])
        if not status.stdout:
            raise PublishError("publication has no changes")
        # A linked worktree shares `.git/config` with the cache clone and every other
        # author worktree off it -- `git config user.*` here would alter their identity.
        # Pass the identity on the commit command instead of writing shared config.
        title, message = _publish_message(root, journal, profile, _consumer_label_for(root))
        _commit_publication(worktree, title, message)
        journal["worktree"]["committed"] = True
    head = _git_text(worktree, ["rev-parse", "HEAD"])
    journal["worktree"]["head"] = head
    _write_json_atomic(journal_path, journal)

    pr_url = journal.get("pr_url")
    if not pr_url:
        _git(worktree, ["push", "-q", "-f", "origin", f"HEAD:refs/heads/{branch}"])
        body_path = _journal_dir(root) / f"{journal_id}.pr.md"
        lock = sync.load_lock(root)
        label = baseline_identity._consumer_label(lock.get("baseline_repo") or "", root.name)
        journal["pr_body_withheld"] = _write_pr_body(
            body_path, journal_id, journal["source"], journal["rows_published"], journal["steps"][:5],
            _carried_rows(lock, journal["rows_published"]), journal.get("row_meta"), label,
            journal.get("message_withheld"), profile=profile)
        listed = _gh_text(worktree, ["pr", "list", "--head", branch, "--state", "all",
                                      "--json", "url,state"])
        matches = []
        if listed:
            try:
                matches = json.loads(listed)
            except json.JSONDecodeError:
                matches = []
        if matches:
            pr_url = matches[0]["url"]
        else:
            # The branch has no upstream (pushed as HEAD:refs/heads/<branch>), so gh cannot
            # infer the head; name it and the base explicitly.
            created = _gh_text(worktree, ["pr", "create", "--head", branch, "--base", "main",
                                           "--title", f"baseline publish {journal_id}",
                                           "--body-file", str(body_path)])
            candidates = [line.strip() for line in created.splitlines() if line.strip()]
            pr_url = candidates[-1] if candidates else ""
            if not pr_url:
                raise PublishError("gh pr create did not return a PR URL")
        journal["pr_url"] = pr_url
        _write_json_atomic(journal_path, journal)
    return pr_url


def _landing_refusal(source: dict) -> str | None:
    """Why the source commit is not on the project's `origin/main`, or None when it is. A worktree source is a
    baseline author's own tree and a repository with no `origin` has nothing to land onto: neither is checked."""
    if source["kind"] != "commit":
        return None
    repo = Path(source["repo"])
    if _git(repo, ["remote", "get-url", "origin"], check=False).returncode != 0:
        return None
    if _git(repo, ["fetch", "-q", "origin", "main"], check=False).returncode != 0:
        return "origin/main could not be fetched, so the landing is unknown"
    landed = _git(repo, ["merge-base", "--is-ancestor", source["commit"], "origin/main"], check=False)
    return None if landed.returncode == 0 else f"source commit {source['commit'][:12]} is not on origin/main yet"


def _publish(worktree: Path, journal: dict, journal_path: Path, root: Path,
             no_ci: bool, branch: str, journal_id: str, profile: dict) -> str:
    pr_url = _open_pr(worktree, journal, journal_path, root, branch, journal_id, profile)
    head = journal["worktree"]["head"]
    refusal = _landing_refusal(journal["source"])
    if refusal:
        raise PublishError(f"{refusal}; the PR is open at {pr_url}. Land the source commit, then "
                           f"`publish --resume {journal_id}` waits for CI and merges")

    view = _gh_text(worktree, ["pr", "view", pr_url, "--json", "state,mergeCommit"])
    info = json.loads(view) if view else {}
    if info.get("state") == "MERGED":
        merge_commit = (info.get("mergeCommit") or {}).get("oid")
        if not merge_commit:
            raise PublishError("merged PR has no recorded merge commit")
        journal["baseline_sha_after"] = merge_commit
        return f"pr {pr_url} already merged as {merge_commit}"

    if not no_ci:
        start = time.monotonic()
        green, detail = _wait_for_checks(worktree, pr_url)
        journal["ci_wait_s"] = round(journal.get("ci_wait_s", 0) + (time.monotonic() - start), 3)
        journal["ci_run_url"] = _ci_run_url(worktree, pr_url)
        _write_json_atomic(journal_path, journal)
        if not green:
            raise PublishError("gh pr checks failed" + ((": " + detail) if detail else ""))

    _git(worktree, ["fetch", "origin", "main"])
    current_main = _git_text(worktree, ["rev-parse", "origin/main"])
    if current_main != journal["baseline_sha_before"]:
        raise PublishError(f"baseline moved: its main is {current_main[:12]}, this publication was rendered over "
                           f"{journal['baseline_sha_before'][:12]}; publish the same rows again from their source, "
                           f"which renders them over the new main and supersedes {journal['id']}")

    merged = _gh(worktree, ["pr", "merge", pr_url, "--merge", "--match-head-commit", head])
    if merged.returncode != 0:
        detail = _lf(merged.stdout + merged.stderr).decode("utf-8", errors="replace").strip()
        raise PublishError("gh pr merge failed" + ((": " + detail) if detail else ""))

    view2 = _gh_text(worktree, ["pr", "view", pr_url, "--json", "state,mergeCommit"])
    info2 = json.loads(view2) if view2 else {}
    merge_commit = (info2.get("mergeCommit") or {}).get("oid")
    if not merge_commit:
        raise PublishError("gh pr view did not report a merge commit after merging")
    journal["baseline_sha_after"] = merge_commit
    evidence = f"pushed {head}; pr {pr_url}; merged {merge_commit}"
    if no_ci:
        evidence += "; ci: skipped (no workflow at pinned sha)"
    return evidence


# ---------------------------------------------------------------------------
# Steps 7-8: update-lock, check
# ---------------------------------------------------------------------------

def _update_lock(root: Path, records: list[dict], baseline_repo: Path,
                  baseline_sha_after: str, source: dict) -> str:
    # The lock is read here, under its mutex, not at publish start: a `judge` during the
    # publish's minutes writes verdicts a saved start-time snapshot would erase.
    return sync.mutate_lock(root, lambda lock: _apply_published_rows(
        root, lock, records, baseline_repo, baseline_sha_after, source))


def _apply_published_rows(root: Path, lock: dict, records: list[dict], baseline_repo: Path,
                          baseline_sha_after: str, source: dict) -> str:
    # §5: a `--from-worktree` publication authors upstream first, so the consumer's local
    # copy of an existing tracked row still holds the pre-publication content until the
    # consumer's own `pull`. Only settle a row there when local content already equals the
    # forward-substituted merged content -- otherwise leave it, so `check` reports the row as
    # needing `pull`. `--from-commit` settles unconditionally: the consumer is the source.
    from_worktree = source["kind"] == "worktree"
    substitutions = lock.get("substitutions", {})
    updated = 0
    taken: set[str] = set()
    merged = _git_shows(baseline_repo, baseline_sha_after, [
        "template/" + record["relpath"] for record in records
        if record["kind"] == "lock" and record["op"] != "D" and record["relpath"] in lock.get("files", {})])
    for record in records:
        if record["kind"] != "lock":
            continue  # root files carry no lock row
        relpath = record["relpath"]
        if record["op"] == "D":
            entry = lock.get("files", {}).get(relpath)
            if entry is None or from_worktree:
                # A `--from-worktree` deletion leaves the row for the consumer's own `pull`,
                # which retires an unmodified file and keeps a modified one as `local`.
                continue
            # --from-commit: the consumer already removed its own copy, so a surviving file is
            # this project's own and becomes `local`.
            if (root / relpath).exists():
                if sync._entry_status(entry) != "local":
                    entry["status"] = "local"
                    entry.pop("base", None)
                    entry.pop("judged", None)
                    updated += 1
                continue
            del lock["files"][relpath]
            updated += 1
            continue
        entry = lock.get("files", {}).get(relpath)
        if entry is None:
            continue  # new upstream file — the consumer's own `pull` creates its row (§5)
        content = merged["template/" + relpath]
        if content is None:
            raise PublishError(f"merged baseline is missing: {relpath}")
        merged_text = sync.rendered_upstream(relpath, content, substitutions)
        if from_worktree and sync.local_text(root, relpath, substitutions) != merged_text:
            continue  # leave the row; the consumer's `pull` catches up (§5)
        # The row reached upstream: its open verdict is settled, and a fork or local row now
        # follows upstream. Its reconcile point is the new pin, so any `base` goes.
        if sync._entry_status(entry) in ("forked", "local"):
            entry["status"] = "tracked"
        entry.pop("judged", None)
        entry.pop("declined", None)
        taken.add(relpath)
        updated += 1
    sync.move_pin(lock, baseline_repo, baseline_sha_after, taken)
    return f"lock updated ({updated} row(s))"


def _check(root: Path, lock: dict, records: list[dict], baseline_repo: Path,
           baseline_sha_after: str, source: dict) -> str:
    # §5: for `--from-worktree`, the consumer's local copy is not required to be in sync
    # yet -- step 8 instead verifies the merged tree holds each published path's bytes
    # from the source commit (reproducing the same reverse-substitution `scrub` applied),
    # and names the rows the consumer must pull. `--from-commit` compares the merged row with
    # the source commit's bytes, never the working tree: a peer edit made after the source
    # commit is new local work for `triage`, not a failed publication.
    from_worktree = source["kind"] == "worktree"
    subs = lock.get("substitutions", {})
    needs_pull: list[str] = []

    def merged_path(record: dict) -> str:
        return record["source_path"] if record["kind"] == "root" else "template/" + record["relpath"]
    merged = _git_shows(baseline_repo, baseline_sha_after, [merged_path(record) for record in records])
    sources = _git_shows(Path(source["repo"]), source["commit"], [
        record["source_path"] for record in records if record["kind"] != "root" and record["op"] != "D"])
    for record in records:
        content = merged[merged_path(record)]
        if record["op"] == "D":
            if content is not None:
                raise PublishError(f"check failed (still present after deletion): {record['relpath']}")
            continue
        if content is None:
            raise PublishError(f"check missing merged row: {record['relpath']}")
        if record["kind"] == "root":
            continue  # no local counterpart to compare against in a consumer checkout
        if from_worktree:
            source_content = sources[record["source_path"]]
            if source_content is None:
                raise PublishError(f"check missing source row: {record['relpath']}")
            expected_merged = sync.rendered_for_upstream(
                record["relpath"], source_content, subs
            ).encode("utf-8")
            if sync.content_sha(record["relpath"], content) != sync.content_sha(record["relpath"], expected_merged):
                raise PublishError(
                    f"check failed (merged tree does not hold source bytes): {record['relpath']}"
                )
            needs_pull.append(record["relpath"])
            continue
        if record["relpath"] not in lock.get("files", {}):
            continue  # new upstream row — no local counterpart until the consumer's own `pull` (§5)
        expected = sync.rendered_upstream(record["relpath"], content, subs)
        published = sources[record["source_path"]]
        published_text = (sync.render_local(record["relpath"], sync.row_text(record["relpath"], published), subs)
                          if published is not None else None)
        if published_text is None or (
                sync.content_sha(record["relpath"], published_text.encode("utf-8"))
                != sync.content_sha(record["relpath"], expected.encode("utf-8"))):
            raise PublishError(f"check failed: {record['relpath']}")
    if from_worktree and needs_pull:
        return "all published rows verified; pull needed: " + ", ".join(sorted(needs_pull))
    return "all published rows in sync"


# ---------------------------------------------------------------------------
# Repeat rule (§7) and journal discovery
# ---------------------------------------------------------------------------

def _load_journal_file(path: Path) -> dict | None:
    try:
        return json.loads(_lf(path.read_bytes()).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _journal_complete(journal: dict) -> bool:
    return all(step.get("status") == "green" for step in journal.get("steps", []))


def _find_matching_journal(root: Path, source_commit: str, collected: list[str],
                            exclude_id: str | None = None) -> dict | None:
    directory = _journal_dir(root)
    if not directory.is_dir():
        return None
    wanted = set(collected)
    best = None
    for path in sorted(directory.glob("*.json")):
        data = _load_journal_file(path)
        if data is None:
            continue
        if exclude_id is not None and data.get("id") == exclude_id:
            continue
        if data.get("abandoned_at"):  # ended for good: `--resume` refuses it, so it never matches
            continue
        if data.get("source", {}).get("commit") != source_commit:
            continue
        if set(data.get("rows_published", [])) != wanted:
            continue
        if best is None or data.get("id", "") > best.get("id", ""):
            best = data
    return best


def _pin(root: Path, lock: dict) -> tuple[Path, str]:
    source = sync.ensure_baseline(lock, root, None)
    try:
        return source.path, source.sha
    finally:
        source.close()


# ---------------------------------------------------------------------------
# --from-worktree checks (§5)
# ---------------------------------------------------------------------------

def _linked_worktree_paths(cache: Path) -> list[Path]:
    listed = _git_text(cache, ["worktree", "list", "--porcelain"])
    paths = []
    for line in listed.splitlines():
        if line.startswith("worktree "):
            paths.append(Path(line[len("worktree "):]).resolve())
    return paths


def _validate_worktree_source(root: Path, cache: Path, worktree: Path, pinned_sha: str) -> None:
    worktrees_root = (root / ".claude" / ".cache" / "baseline-worktrees").resolve()
    try:
        resolved = worktree.resolve()
    except OSError as exc:
        raise PublishError(f"--from-worktree path does not resolve: {exc}") from exc
    try:
        resolved.relative_to(worktrees_root)
    except ValueError:
        raise PublishError(f"--from-worktree must be under {worktrees_root}")
    linked = _linked_worktree_paths(cache)
    if resolved not in linked:
        raise PublishError("--from-worktree is not a linked worktree of the baseline cache clone")
    for other in linked:
        if other != resolved:
            try:
                resolved.relative_to(other)
            except ValueError:
                continue
            raise PublishError("--from-worktree is nested inside another worktree")
    status = _git(resolved, ["status", "--porcelain"])
    if status.stdout.strip():
        raise PublishError("--from-worktree has uncommitted changes")
    if _git(resolved, ["merge-base", "--is-ancestor", pinned_sha, "HEAD"], check=False).returncode != 0:
        _absorb_pinned(resolved, pinned_sha)


_PUBLISH_SUBJECT = "feat(baseline): publish "
_PUBLISH_SOURCE = re.compile(r"^Source: worktree \S+ @ ([0-9a-f]{40})$", re.MULTILINE)


def _squash_source_base(worktree: Path, pinned_sha: str) -> str | None:
    """The author commit the newest publish squash in `HEAD..pinned_sha` was cut from, when `HEAD` holds it.
    That commit, not the old shared main, is the merge base that leaves the squash's own delta."""
    log = _git_text(worktree, ["log", "--format=%x1e%B", f"HEAD..{pinned_sha}"])
    for message in log.split("\x1e")[1:]:
        found = _PUBLISH_SOURCE.search(message) if message.startswith(_PUBLISH_SUBJECT) else None
        if found and _git(worktree, ["merge-base", "--is-ancestor", found.group(1), "HEAD"], check=False).returncode == 0:
            return found.group(1)
    return None


def _absorb_pinned(worktree: Path, pinned_sha: str) -> None:
    """Make `HEAD` descend from the pinned commit without taking the squash whole. A publish squashes the author
    tree onto shared main, which breaks ancestry: a merge from the old shared main re-applies the author line's
    own earlier edits and deletions, and `-s ours` drops what the publish added. The pinned tree is committed
    over the squash's source commit and the pinned commit, so an ordinary merge of it has the source commit as
    its base: only the squash's delta applies, later author edits and deletions stand, and the merge records the
    pinned commit as an ancestor. A path the delta and a later edit both change stays conflicted in the worktree."""
    base = _squash_source_base(worktree, pinned_sha)
    identity = ["-c", "user.name=baseline-publisher", "-c", "user.email=baseline@invalid"]
    theirs = pinned_sha
    if base:
        theirs = _git_text(worktree, [*identity, "commit-tree", f"{pinned_sha}^{{tree}}", "-p", base, "-p", pinned_sha,
                                      "-m", f"baseline publication {pinned_sha[:12]}"])
    merged = _git(worktree, [*identity, "merge", "-q", "--no-edit", "-m", f"absorb baseline {pinned_sha[:12]}", theirs],
                  check=False)
    if merged.returncode != 0:
        paths = _git_text(worktree, ["diff", "--name-only", "--diff-filter=U"]).splitlines()
        raise PublishError(
            f"--from-worktree HEAD does not descend from the pinned baseline commit {pinned_sha[:12]}, and what that "
            f"commit's publish changed conflicts with this line's later edits at: {', '.join(paths) or '(none named)'}. "
            f"The merge is open in {worktree}: resolve those paths, `git commit`, and publish again")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _resolve_source(root: Path, source: dict) -> dict:
    """Resolve both fields. An abbreviated commit becomes its full sha, and a worktree source becomes its HEAD as
    validation's absorb left it, so the journal records the source `_resume` and `_find_matching_journal` match."""
    repo = Path(source["repo"]).resolve()
    return {"kind": source["kind"], "repo": str(repo),
            "commit": _current_source_commit({**source, "repo": str(repo)})}


def _current_source_commit(source: dict) -> str:
    repo = Path(source["repo"])
    if source["kind"] == "worktree":
        return _git_text(repo, ["rev-parse", "HEAD"])
    return _git_text(repo, ["rev-parse", source["commit"]])


def _steps_from_index(journal: dict, journal_path: Path, root: Path, lock: dict,
                       source: dict, records: list[dict], worktree: Path, branch: str,
                       baseline_cache: Path, baseline_before: str, accept_hits: list[str],
                       no_ci: bool, full_battery: bool, dry_run: bool, start: int,
                       open_only: bool = False) -> None:
    # One profile for the published diff, the commit message and the PR body: the same identity facts
    # govern what a consumer pulls and what its history records.
    reader = sync.BaselineSource(baseline_cache, baseline_before, sync._BatchReader(baseline_cache, baseline_before))
    try:
        profile = baseline_identity.build_profile_for_repo(root, source=reader)
    finally:
        reader.close()
    # The pre-push gate's own index, over the pinned tree the push compares against: built once, read by the
    # scrub, the commit message and the PR body.
    profile["leaks"] = baseline_identity.leak_index_for_repo(baseline_before, baseline_cache)
    if start <= 2:
        materialized_head = _step(journal, journal_path, 2, lambda: _materialize(
            root, source, records, lock, baseline_cache, baseline_before, worktree, branch
        ))
        if materialized_head:
            journal["worktree"]["head"] = materialized_head
            _write_json_atomic(journal_path, journal)
    if start <= 3:
        _step(journal, journal_path, 3, lambda: _scrub(
            worktree, records, lock, accept_hits, profile
        ))
    if start <= 4:
        _step(journal, journal_path, 4, lambda: _validate(worktree, records, full_battery))

    if dry_run:
        return

    if open_only:
        # Step 5 stays pending: a plain resume checks the landing, waits for CI and merges.
        pr_url = _open_pr(worktree, journal, journal_path, root, branch, journal["id"], profile)
        journal["steps"][5]["evidence"] = f"pr opened, not merged: {pr_url}"
        _write_json_atomic(journal_path, journal)
        return

    _step(journal, journal_path, 5, lambda: _publish(
        worktree, journal, journal_path, root, no_ci, branch, journal["id"], profile
    ))
    after = journal["baseline_sha_after"]
    _git(baseline_cache, ["fetch", "origin", "main"])
    lock_records = [r for r in records if r["kind"] == "lock"]
    _step(journal, journal_path, 6, lambda: _update_lock(root, lock_records, baseline_cache, after, source))
    _step(journal, journal_path, 7, lambda: _check(root, sync.load_lock(root), records, baseline_cache, after, source))
    journal["finished_at"] = _now()
    _write_json_atomic(journal_path, journal)
    _release_worktree(root, worktree, branch)


def _resume(root: Path, resume_id: str, accept_hits: list[str], dry_run: bool = False,
            full_battery: bool = False, open_only: bool = False) -> dict:
    try:
        sync.require_v2_lock(sync.load_lock(root))
    except sync.BaselineError as exc:
        raise PublishError(str(exc)) from exc
    journal_path = _journal_path(root, resume_id)
    journal = _load_journal_file(journal_path)
    if journal is None:
        raise PublishError(f"unreadable publication journal {resume_id}")
    if journal.get("abandoned_at"):
        raise PublishError(f"publication {resume_id} was abandoned; run a fresh publish")
    upgraded = bool(full_battery and not journal.get("full_battery"))
    if upgraded and (_journal_complete(journal) or journal["steps"][5].get("status") == "green"):
        raise PublishError(f"{resume_id} is already published; --full-battery upgrades only an "
                           "unpublished journal -- run a fresh `publish --full-battery`")
    if upgraded:
        journal["full_battery"] = True
        for index in range(4, len(journal["steps"])):
            step = journal["steps"][index]
            _archive_attempt(step)
            step.update(status="pending", started_at=None, finished_at=None, evidence="")
        _write_json_atomic(journal_path, journal)
    if _journal_complete(journal):
        print("complete")
        return journal

    source = journal["source"]
    # Resolve BOTH sides. A commit source is immutable, so this only ever refuses a worktree
    # source whose HEAD moved, or a commit that no longer resolves. Comparing a resolved sha
    # against the caller's own unresolved string refused every abbreviated source, and the same
    # recorded string then matched `_find_matching_journal`, so the identical fresh run refused
    # too -- a publication with no open door.
    try:
        recorded = _git_text(Path(source["repo"]), ["rev-parse", source["commit"]])
        current = _current_source_commit(source)
    except PublishError:
        recorded = current = None
    if recorded is None or current != recorded:
        raise PublishError("source commit changed since publish started; run a fresh publish")

    lock = sync.load_lock(root)
    baseline_cache, _current_pinned = _pin(root, lock)
    baseline_before = journal["baseline_sha_before"]

    was_dry_run = bool(journal.get("dry_run"))
    # The owner confirms a GREEN dry run: a dry-run journal red in steps 1-5 is redone as a dry
    # run (`--resume <id> --dry-run`) and shown again before any plain resume may publish it.
    dry_green = all(step.get("status") == "green" for step in journal["steps"][:5])
    if dry_run and not was_dry_run:
        raise PublishError(f"--dry-run resumes only a dry-run journal; {resume_id} is not one")
    if was_dry_run and not dry_green and not dry_run and not upgraded:
        raise PublishError(
            f"dry-run journal {resume_id} is not green through step 5; run "
            f"`publish --resume {resume_id} --dry-run` and confirm its evidence first")
    if was_dry_run and not dry_run:
        journal["dry_run"] = False
        journal["owner_confirmed_at"] = _now()
        _write_json_atomic(journal_path, journal)

    steps = journal["steps"]
    if steps[0].get("status") != "green":
        raise PublishError(f"journal {resume_id} stopped at collect; run a fresh publish")
    # A fresh run with the same inputs refuses in favor of --resume, so a journal that stopped
    # at classify resumes here: re-run the gate, then make the worktree record step 3 needs.
    if steps[1].get("status") != "green":
        _step(journal, journal_path, 1, lambda: _classify(source, lock))
    if not (journal.get("worktree") or {}).get("path"):
        journal["worktree"] = {"path": str(_journal_dir(root) / (journal["id"] + "-worktree")),
                               "branch": "publish/" + journal["id"], "head": None, "committed": False}
        _write_json_atomic(journal_path, journal)

    worktree = Path(journal["worktree"]["path"])
    branch = journal["worktree"]["branch"]
    recorded_head = journal["worktree"].get("head")

    worktree_ok = worktree.exists()
    if worktree_ok:
        actual_head = _git_text(worktree, ["rev-parse", "HEAD"], ) if _git(worktree, ["rev-parse", "HEAD"], check=False).returncode == 0 else None
        worktree_ok = actual_head is not None and actual_head == recorded_head
    if not worktree_ok:
        if worktree.exists():
            _remove_dir(worktree)
        for index in (2, 3, 4):
            _archive_attempt(steps[index])
            steps[index] = {"name": steps[index]["name"], "status": "pending",
                             "started_at": None, "finished_at": None, "evidence": "",
                             **({"attempts": steps[index]["attempts"]} if "attempts" in steps[index] else {})}
        journal["worktree"]["committed"] = False
        _write_json_atomic(journal_path, journal)

    records = _records_from_meta(journal["rows_published"], journal.get("row_meta", {}))
    start = next((i for i, s in enumerate(steps) if s.get("status") != "green"), len(steps))
    start = max(start, 0)
    if start < 2:
        start = 2  # collect/classify are re-derived facts, not re-run on resume

    _steps_from_index(journal, journal_path, root, lock, source, records, worktree, branch,
                       baseline_cache, baseline_before, accept_hits,
                       bool(journal.get("no_ci")), bool(journal.get("full_battery")),
                       bool(dry_run), start, open_only)
    return journal


def _release_worktree(root: Path, worktree: Path, branch: str | None) -> None:
    """Remove a publication's worktree, its registration in the cache clone and its local branch. Only a journal
    in a terminal state (complete or abandoned) calls this: `--resume` of a live one needs the worktree."""
    cache = root / sync.CACHE_CLONE
    if cache.is_dir():
        _git(cache, ["worktree", "remove", "--force", str(worktree)], check=False)
    if worktree.exists():
        _remove_dir(worktree)
    if cache.is_dir():
        _git(cache, ["worktree", "prune"], check=False)
        if branch:
            _git(cache, ["branch", "-D", branch], check=False)


def abandon(root: Path, journal_id: str) -> str | None:
    """End a publication that will not be resumed: record `abandoned_at`, close its PR while open (it would read as live
    work to the next session) and release its worktree. Returns a line naming what happened to the PR, or None."""
    path = _journal_path(Path(root).resolve(), journal_id)
    journal = _load_journal_file(path)
    if journal is None:
        raise PublishError(f"unreadable publication journal {journal_id}")
    journal["abandoned_at"] = journal.get("abandoned_at") or _now()
    _write_json_atomic(path, journal)
    note = _close_abandoned_pr(Path(root).resolve(), journal_id, journal.get("pr_url"))
    kept = journal.get("worktree") or {}
    _release_worktree(Path(root).resolve(), Path(kept.get("path") or _journal_dir(Path(root).resolve()) / (journal_id + "-worktree")),
                      kept.get("branch"))
    return note


def _close_abandoned_pr(root: Path, journal_id: str, pr_url: str | None) -> str | None:
    """Close an abandoned publication's PR while it is open; a gh failure is reported, never raised, because the
    abandon itself already stands."""
    if not pr_url:
        return None
    state = _gh(root, ["pr", "view", pr_url, "--json", "state", "-q", ".state"])
    current = state.stdout.decode("utf-8", errors="replace").strip() if state.returncode == 0 else ""
    if current and current != "OPEN":
        return f"PR {pr_url} left {current.lower()}"
    closed = _gh(root, ["pr", "close", pr_url, "--comment", f"Publication {journal_id} was abandoned; it will not be resumed."])
    if closed.returncode != 0:
        detail = (closed.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
        return f"PR {pr_url} not closed: {detail[-1] if detail else 'gh exit %d' % closed.returncode}"
    return f"closed PR {pr_url}"


def sweep_worktrees(root: Path) -> list[str]:
    """Remove every publication worktree whose journal is complete, abandoned or missing, and return their names.
    A journal that exists and is neither keeps its worktree: `--resume` needs it."""
    root = Path(root).resolve()
    directory = _journal_dir(root)
    removed = []
    for worktree in sorted(directory.glob("*-worktree")) if directory.is_dir() else []:
        journal_id = worktree.name[: -len("-worktree")]
        journal_path = _journal_path(root, journal_id)
        if journal_path.exists():
            journal = _load_journal_file(journal_path)
            if journal is None or not (_journal_complete(journal) or journal.get("abandoned_at")):
                continue
        _release_worktree(root, worktree, "publish/" + journal_id)
        removed.append(worktree.name)
    return removed


def _remove_dir(path: Path) -> None:
    def _chmod_retry(function, target, _exc_info):
        os.chmod(target, 0o700)
        function(target)
    hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(path, **{hook: _chmod_retry})


def _records_from_meta(rows: list[str], row_meta: dict[str, dict]) -> list[dict]:
    records = []
    for relpath in rows:
        meta = row_meta.get(relpath, {})
        records.append({
            "relpath": relpath,
            "source_path": meta.get("source_path", relpath),
            "dest_path": meta.get("dest_path", "template/" + relpath),
            "kind": meta.get("kind", "lock"),
            "op": meta.get("op", "A"),
        })
    return records


def _make_journal_id(root: Path, commit: str) -> str:
    """`<UTC yyyymmddTHHMMSSZ>-<first 8 hex of commit>` (§6), disambiguated with a `-N`
    suffix on the rare same-second collision (two attempts at the identical source
    commit within one UTC second -- exactly what the §7 repeat rule exists to reconcile,
    but two runs must not clobber the same journal FILE before that rule can compare
    them)."""
    base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + commit[:8]
    candidate = base
    suffix = 2
    while _journal_path(root, candidate).exists():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _delete_journal(journal_path: Path) -> None:
    try:
        journal_path.unlink()
    except FileNotFoundError:
        pass


def run(root, source: dict | None, rows: list[str] | None, accept_hits: list[str],
        dry_run, no_ci, resume_id, full_battery=False, open_only=False, over_upstream=None):
    root = Path(root).resolve()
    try:
        sync.require_v2_lock(sync.load_lock(root))
    except sync.BaselineError as exc:
        raise PublishError(str(exc)) from exc
    # Design §8: refuse a missing/malformed `project_subsystems` adaptation contract before
    # step 1 on a fresh run, and before touching an existing journal on `--resume` -- so a
    # refusal here creates no journal and advances no step.
    try:
        sync.check_adaptation_contract(root)
    except sync.BaselineError as exc:
        raise PublishError(str(exc)) from exc
    if resume_id:
        return _resume(root, resume_id, accept_hits, bool(dry_run), bool(full_battery), bool(open_only))
    if source is None:
        raise PublishError("a source commit or worktree is required")
    lock = sync.load_lock(root)
    baseline_cache, baseline_before = _pin(root, lock)

    if no_ci and _pinned_has_ci_workflow(baseline_cache, baseline_before):
        raise PublishError("--no-ci requires no baseline workflow at the pinned commit")

    # Validation may absorb the pinned commit into the worktree, moving its HEAD, so the source resolves after it.
    if source["kind"] == "worktree":
        _validate_worktree_source(root, baseline_cache, Path(source["repo"]), baseline_before)
    source = _resolve_source(root, source)
    worktree_source = Path(source["repo"]) if source["kind"] == "worktree" else None

    requested = list(rows) if rows is not None else None

    journal_id = _make_journal_id(root, source["commit"])
    journal_path = _journal_path(root, journal_id)
    journal = _new_journal(source, [], {}, bool(dry_run), bool(no_ci), bool(full_battery), baseline_before,
                            journal_id, None)
    _write_json_atomic(journal_path, journal)

    # A finished publication leaves its rows settled at upstream, so their push verdicts are
    # gone: match a named row set against a complete journal before collect requires a verdict.
    if requested is not None:
        repeat = _find_matching_journal(root, source["commit"], requested, exclude_id=journal_id)
        if repeat is not None and _journal_complete(repeat):
            _delete_journal(journal_path)
            print("already published " + repeat["id"])
            return repeat

    # Step 1 (collect) runs inside the journal from the start: a collect failure (a bad
    # `--rows` entry, an unjudged row) is a real step result, not a pre-journal crash.
    box: list[list[dict]] = []

    def _do_collect() -> str:
        found = _collect(root, source, requested, lock, worktree_source, baseline_before)
        states = _read_check_states(root, lock, source, found, baseline_cache, baseline_before,
                                    list(over_upstream or []))
        box.append(found)
        return f"{len(found)} row(s): " + ", ".join(r["relpath"] for r in found) + states

    _step(journal, journal_path, 0, _do_collect)
    records = box[0]
    collected = [record["relpath"] for record in records]
    journal["rows_published"] = collected
    journal["row_meta"] = {record["relpath"]: record for record in records}
    journal["rows_sha256"] = _rows_sha(collected)
    journal["rows_judged_count"] = sum(
        1 for record in records
        if record["kind"] == "lock"
        and (lock.get("files", {}).get(record["relpath"], {}).get("judged") or {}).get("sha")
    )
    _write_json_atomic(journal_path, journal)

    # §7 repeat rule, evaluated once collection is known.
    existing = _find_matching_journal(root, source["commit"], collected, exclude_id=journal_id)
    if existing is not None:
        if _journal_complete(existing):
            _delete_journal(journal_path)
            print("already published " + existing["id"])
            return existing
        if existing["baseline_sha_before"] == baseline_before:
            _delete_journal(journal_path)
            raise PublishError(
                f"an incomplete publication with the same inputs exists; use --resume {existing['id']}"
            )
        journal["supersedes"] = existing["id"]
        _write_json_atomic(journal_path, journal)
        note = abandon(root, existing["id"])
        if note:
            print(f"superseded {existing['id']}: {note}")

    _step(journal, journal_path, 1, lambda: _classify(source, lock))

    branch = "publish/" + journal_id
    worktree = _journal_dir(root) / (journal_id + "-worktree")
    journal["worktree"] = {"path": str(worktree), "branch": branch, "head": None, "committed": False}
    _write_json_atomic(journal_path, journal)

    _steps_from_index(journal, journal_path, root, lock, source, records, worktree, branch,
                       baseline_cache, baseline_before, accept_hits, bool(no_ci), bool(full_battery),
                       bool(dry_run), 2)
    return journal


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", help="the project root (default: the nearest directory holding .claude/)")
    parser.add_argument("--from-commit")
    parser.add_argument("--from-worktree")
    parser.add_argument("--rows")
    parser.add_argument("--accept-hit", action="append", default=[])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-ci", action="store_true")
    parser.add_argument("--full-battery", action="store_true")
    parser.add_argument("--resume")
    parser.add_argument("--abandon", metavar="ID", help="end a publication that will not be resumed and remove its worktree")
    parser.add_argument("--sweep", action="store_true",
                        help="remove the worktree of every complete, abandoned or journal-less publication")
    parser.add_argument("--open-only", action="store_true")
    parser.add_argument("--over-upstream", action="append", default=[], metavar="RELPATH",
                        help="publish this row over the baseline copy that changed since its base; recorded on the row")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else sync.project_root()
    if args.sweep or args.abandon:
        if args.from_commit or args.from_worktree or args.resume or args.rows or (args.sweep and args.abandon):
            parser.error("--sweep and --abandon take no source, rows or --resume, and not together")
        try:
            if args.abandon:
                note = abandon(root, args.abandon)
                print("abandoned " + args.abandon + (f"; {note}" if note else ""))
            else:
                print("swept %d worktree(s)" % len(sweep_worktrees(root)))
        except PublishError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.resume:
        if args.from_commit or args.from_worktree or args.rows or args.no_ci or args.over_upstream:
            parser.error("--resume takes its source, rows, --no-ci and --over-upstream from the journal and the lock")
        if args.open_only and args.dry_run:
            parser.error("--open-only and --dry-run are mutually exclusive")
    elif args.open_only:
        parser.error("--open-only needs --resume")
    elif bool(args.from_commit) == bool(args.from_worktree):
        parser.error("exactly one of --from-commit and --from-worktree is required")
    source = None
    if args.from_commit:
        source = {"kind": "commit", "repo": str(root), "commit": args.from_commit}
    elif args.from_worktree:
        worktree = Path(args.from_worktree).resolve()
        source = {"kind": "worktree", "repo": str(worktree),
                  "commit": _git_text(worktree, ["rev-parse", "HEAD"])}
    selected = None
    if args.rows:
        try:
            selected = json.loads(Path(args.rows).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            parser.error(f"invalid rows file: {exc}")
        if not isinstance(selected, list) or not all(isinstance(item, str) for item in selected):
            parser.error("rows file must be a JSON list of strings")
        if len(set(selected)) != len(selected):
            parser.error("rows file must be a JSON list of unique relpath strings")
    try:
        journal = run(root, source, selected, args.accept_hit, args.dry_run, args.no_ci,
                      args.resume, args.full_battery, args.open_only, args.over_upstream)
    except PublishError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(journal, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
