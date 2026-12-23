"""The baseline pair's one fixture path: the repository both `test_baseline_sync.py` and
`test_baseline_publish.py` seed, and the environment their engine calls run in.

Every tree here is built in this process: `_git_fixture` writes the objects, refs and index for
a commit and copies a pushed branch into a bare remote, so a fixture costs no spawn. A tree a
case builds is its own -- no ref, index or commit state crosses cases. A tree is small (one to
three files), so `init_repo` plus an in-process commit is cheaper than copying a built seed
(measured 24 ms against 33 ms); `baseline_seed` is the one tree large enough to build once and
copy, and it belongs to publish.

A caller with its own scenario for the `project_subsystems` pair writes over
`seed_project_subsystems` afterward, or supplies its own lock row for the exact path.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _git_fixture import (  # noqa: E402
    bare_remote, branch_sha, commit_all, git, init_repo, push_main,
)
import _git_fixture  # noqa: E402
from _hook_call import copy_repo  # noqa: E402

SUBSYSTEMS_SKILL_SEED = (
    "# project_subsystems\n\n```yaml\nsubsystems:\n"
    "  - id: fixture-subsystem\n"
    "    paths: [fixture]\n"
    "```\n"
).encode()

_GIT_REPO_ENV: tuple[str, ...] | None = None


def login_env(parent: Path) -> dict[str, str]:
    """A home and Claude login of its own under `parent`, holding nothing: the leak gate reads every login's
    transcripts and caches under the session's login folder, so a proof run directly plants these rather than
    use the caller's."""
    home = parent / "login-home"
    return {"HOME": str(home), "USERPROFILE": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude")}


def env(root: Path) -> dict[str, str]:
    """The environment an engine call runs in: no repository-local git variable, so a caller
    committing from a temporary index or another repository cannot redirect the scratch
    repositories these proofs build; the runner's quiet config, so their git starts no background work; git stops looking for a repository above `root.parent`, and
    never prompts."""
    global _GIT_REPO_ENV
    if _GIT_REPO_ENV is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        from harness_tests import GIT_REPO_ENV
        _GIT_REPO_ENV = GIT_REPO_ENV
    result = os.environ.copy()
    for key in _GIT_REPO_ENV:
        result.pop(key, None)
    from _proof_runner.attempt import QUIET_GIT_CONFIG, add_git_config
    add_git_config(result, QUIET_GIT_CONFIG)
    result["GIT_CEILING_DIRECTORIES"] = str(root.parent)
    result["GIT_TERMINAL_PROMPT"] = "0"
    result.update(login_env(root.parent))
    return result


def sha(data: bytes) -> str:
    """The engine's hash (`baseline_sync.normalize`): text loses its CRLF and lone CR; a binary
    payload (any NUL byte) is hashed raw."""
    if b"\x00" in data:
        return hashlib.sha256(data).hexdigest()
    return hashlib.sha256(data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def write_json(path: Path, value: object) -> None:
    write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())


def seed_project_subsystems(root: Path) -> None:
    """A valid `project_subsystems` adaptation contract (Design §8) -- `adaptation.json` at its
    default (an empty JSON object) plus a `SKILL.md` with a parseable `subsystems:` row -- so a
    fixture's `classify`/`ignore`/`compose`/`publish` call does not trip the refusal incidentally."""
    write(root / ".claude" / "skills" / "project_subsystems" / "adaptation.json", b"{}\n")
    write(root / ".claude" / "skills" / "project_subsystems" / "SKILL.md", SUBSYSTEMS_SKILL_SEED)


def adaptation_json_path(root: Path) -> Path:
    return root / ".claude" / "skills" / "project_subsystems" / "adaptation.json"


def skill_md_path(root: Path) -> Path:
    return root / ".claude" / "skills" / "project_subsystems" / "SKILL.md"


def adaptation_contract_scenarios(root: Path):
    """Design §8's six ways the `project_subsystems` adaptation contract can be missing or
    malformed, shared between the classify, compose and publish refusal proofs: a label, a
    zero-arg corruption that leaves the pair in that one broken state, and a substring the
    refusal message must contain (the file, or the file and the wrong-typed key)."""
    adaptation_path = adaptation_json_path(root)
    skill_path = skill_md_path(root)
    return [
        ("adaptation.json missing", lambda: adaptation_path.unlink(), "adaptation.json"),
        ("adaptation.json unparseable", lambda: write(adaptation_path, b"{not json"), "adaptation.json"),
        ("adaptation.json not a JSON object", lambda: write(adaptation_path, b"[]\n"), "adaptation.json"),
        ("adaptation.json key wrong-typed",
         lambda: write_json(adaptation_path, {"tests_root": 1}), "tests_root"),
        ("SKILL.md missing", lambda: skill_path.unlink(), "SKILL.md"),
        ("SKILL.md subsystems block unparseable",
         lambda: write(skill_path, b"# no yaml block here\n"), "SKILL.md"),
    ]


RESET_STDERR = b"fatal: unable to access 'https://example.invalid/x.git/': Recv failure: Connection was reset\n"


def remote(path: Path) -> Path:
    """An empty bare repository `remote.git` under `path`."""
    return bare_remote(path)


def baseline_one(path: Path, rel: str, content: bytes) -> tuple[Path, str, Path]:
    """A pushed baseline holding one `template/` row. Returns (remote, commit, work)."""
    remote_path = bare_remote(path)
    work = path / "baseline-work"
    init_repo(work)
    write(work / "template" / rel, content)
    commit = commit_all(work, "seed")
    push_main(work, remote_path)
    return remote_path, commit, work


def baseline_two(path: Path, rel: str, first: bytes, second: bytes) -> tuple[Path, str, str]:
    """A pushed baseline holding one `template/` row at two commits. Returns (remote, first, second)."""
    remote_path = bare_remote(path)
    work = path / "baseline-work"
    init_repo(work)
    write(work / "template" / rel, first)
    first_commit = commit_all(work, "first")
    write(work / "template" / rel, second)
    second_commit = commit_all(work, "second")
    push_main(work, remote_path)
    return remote_path, first_commit, second_commit


def clone(remote_path: Path, destination: Path, shallow: bool = False) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    args = ["clone"]
    if shallow:
        args += ["--depth", "1"]
    args += [remote_path.as_uri(), str(destination)]
    git(destination.parent, *args)
    return destination


def lock(root: Path, remote_path: Path, ref: str, rel: str, content: bytes,
         layer: str = "pure") -> None:
    """A schema-2 lock with one `tracked` row at `ref`."""
    value = str(remote_path).replace("\\", "/")
    data = {
        "schema": 2,
        "baseline_repo": value,
        "baseline_ref": ref,
        "synced_commit": ref,
        "profile": "pure,coding,godot",
        "substitutions": {},
        "files": {
            rel: {"status": "tracked", "hash": sha(content), "layer": layer}
        },
    }
    write_json(root / ".claude" / "baseline.lock.json", data)


def consumer(path: Path, remote_path: Path, ref: str, rel: str, content: bytes) -> Path:
    """A committed consumer root holding one `tracked` row at `ref`."""
    root = path / "consumer"
    init_repo(root)
    seed_project_subsystems(root)
    write(root / rel, content)
    lock(root, remote_path, ref, rel, content)
    commit_all(root, "consumer")
    return root


STUB_GEN_MANIFEST = b"#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n"
STUB_AUDIT_BASELINE = b"#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n"
STUB_HARNESS_TESTS = b"#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n"


def write_baseline_stubs(work: Path) -> None:
    """Seed a baseline `work` checkout with the minimal in-tree tools publish step 5 shells out
    to, so a fresh worktree materialized at its pinned commit can run `validate` end to end
    without a real baseline checkout."""
    write(work / "tools" / "gen_manifest.py", STUB_GEN_MANIFEST)
    write(work / "tools" / "audit_baseline.py", STUB_AUDIT_BASELINE)
    # The clone's push scan refuses a shared repo with no digest list, as the real audit does.
    write(work / "tools" / "identity_digests.json", b'{"version": 1, "sources": []}\n')
    write(work / "template" / ".claude" / "scripts" / "harness_tests.py", STUB_HARNESS_TESTS)


def baseline_seed() -> Path:
    """The baseline `work` tree publish fixtures copy per case: tool stubs and an empty manifest,
    built once per process."""
    def build(work: Path) -> None:
        init_repo(work)
        write_baseline_stubs(work)
        write(work / "baseline.manifest.json", b'{"version": 2, "files": []}\n')
        commit_all(work, "seed empty baseline")

    return _git_fixture.built("baseline_fixture.baseline_seed", build)


def seed_bare_baseline(path: Path) -> tuple[Path, str]:
    """A pushed baseline repo with tool stubs and an empty manifest, for `--from-worktree`
    fixtures that need no pre-existing lock rows. Returns (remote, baseline_sha)."""
    remote_path = bare_remote(path)
    work = path / "baseline-work"
    copy_repo(baseline_seed(), work)
    baseline_commit = branch_sha(work)
    push_main(work, remote_path)
    return remote_path, baseline_commit


def seed_worktree_root(path: Path, remote_path: Path, baseline_commit: str) -> Path:
    """A minimal consumer root for `--from-worktree` tests: a lock naming `remote_path`, no lock
    rows required (a worktree source is not driven by a consumer's own lock rows)."""
    root = path / "consumer"
    init_repo(root)
    seed_project_subsystems(root)
    data = {
        "schema": 2,
        "baseline_repo": remote_path.as_uri(),
        "baseline_ref": "main",
        "synced_commit": baseline_commit,
        "profile": "pure",
        "substitutions": {},
        "files": {},
    }
    write_json(root / ".claude" / "baseline.lock.json", data)
    commit_all(root, "consumer root")
    return root


# ---------------------------------------------------------------------------
# Planted engine reads: the git and process seams a decision case replaces
# ---------------------------------------------------------------------------

_UNSET = object()


class _RootBatch:
    """The object-store reads `_head_shipped` makes: one manifest blob at the head."""

    def __init__(self, blobs: dict[str, bytes | None]):
        self.blobs = blobs

    def blob(self, spec: str) -> bytes | None:
        return self.blobs.get(spec.partition(":")[2])

    def read(self, relpath: str, commit: str | None = None) -> bytes | None:
        return self.blobs.get("template/" + relpath)

    def close(self) -> None:
        pass


@contextlib.contextmanager
def planted_reads(engine, *, committed=None, objects=None, logs=None, deletions=None,
                  source=_UNSET, source_error="planted baseline unavailable",
                  clean=True, home_user=None, catalog_gitless=True,
                  baseline_ci=False, tracked_files=None, ls_files_fails=False,
                  head_sha=None, head_manifest=_UNSET,
                  git_replies=None, present=()):
    """Answer the engine's git, baseline and profile reads from planted facts, in process.

    `committed` maps a relpath to its index/HEAD bytes (`_git_contents`); `objects` maps a
    `<rev>:<path>` spec to its blob bytes (`_cat_file_many`); `logs` maps a relpath to the commit
    shas a `git log --format=%H -- relpath` walk returns (newest first); `deletions` maps a relpath
    (or `(relpath, rev)`) to the commit that deleted it; `tracked_files` is the `git ls-files --
    .claude` listing the candidates command reads (an `ls-files` call with no listing planted is
    unexpected, like any other unplanted read). `source` is the planted `BaselineSource` (or
    `None` with `source_error`). `head_sha`/`head_manifest` plant the baseline head `forget` reads.
    Every other git call raises, so a planted case never starts a process silently."""
    from unittest import mock
    committed = dict(committed or {})
    objects = dict(objects or {})
    logs = dict(logs or {})
    deletions = dict(deletions or {})
    present = set(present or ())
    git_replies = dict(git_replies or {})
    saved = []

    def patch(owner, name, value):
        saved.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def done(args, code=0, out=b""):
        return subprocess.CompletedProcess(args, code, out, b"")

    def fake_git(repo, args, check=True):
        args = list(args)
        reply = git_replies.get(tuple(args))
        if reply is not None:
            code, out = reply
            return done(args, code, out if isinstance(out, bytes) else out.encode("utf-8"))
        if "--diff-filter=D" in args:
            split = args.index("--")
            found = {rel: deletions.get((rel, args[split - 1]), deletions.get(rel)) for rel in args[split + 1:]}
            return done(args, 0, "".join("\0%s retire\n\n%s\n" % (sha, rel) for rel, sha in found.items() if sha).encode())
        if args and args[0] == "log":
            rel = args[-1]
            if "--format=%H" in args:
                return done(args, 0, "".join(sha + "\n" for sha in logs.get(rel, [])).encode())
        if args and args[0] == "cat-file" and "-e" in args:
            spec = args[-1]
            if spec in present or (baseline_ci and spec.endswith(":.github/workflows/baseline.yml")):
                return done(args, 0)
            if spec.partition(":")[2] in present:
                return done(args, 0)
            return done(args, 1)
        if args and args[0] == "ls-files":
            if ls_files_fails:
                return done(args, 128, b"fatal: not a git repository\n")
            if tracked_files is None:
                raise AssertionError("planted_reads: unexpected git call: %r" % (args,))
            return done(args, 0, "".join(path + "\n" for path in tracked_files).encode())
        raise AssertionError("planted_reads: unexpected git call: %r" % (args,))

    stack = contextlib.ExitStack()
    try:
        patch(engine, "_git", fake_git)
        patch(engine, "_git_contents",
              lambda root, relpaths: {r: committed[r] for r in relpaths if r in committed})
        patch(engine, "_cat_file_many", lambda repo, specs: [objects.get(spec) for spec in specs])
        src = None if source is _UNSET else source
        err = None if src is not None else source_error
        patch(engine, "_try_source", lambda root, baseline_dir: (src, err))
        patch(engine, "_git_clean_path", lambda root, relpath: clean)
        real_build = engine.baseline_identity.build_profile_for_repo

        def planted_profile(root, **kw):
            kw.pop("baseline_dir", None)
            kw.pop("source", None)
            return real_build(root, template_tokens=set(), **kw)

        patch(engine.baseline_identity, "build_profile_for_repo", planted_profile)
        if catalog_gitless:
            scripts = str(Path(engine.__file__).resolve().parent.parent / "scripts")
            if scripts not in sys.path:
                sys.path.insert(0, scripts)
            from _proof_runner import catalog
            patch(catalog.View, "_git", lambda self, args, required=False: "")
        if head_sha is None:
            patch(engine, "_adopted_head", lambda path, baseline_dir: None)
        else:
            patch(engine, "_adopted_head", lambda path, baseline_dir: head_sha)
            manifest = None if head_manifest is _UNSET else head_manifest
            patch(engine, "_BatchReader",
                  lambda path, sha: _RootBatch({"baseline.manifest.json": manifest}))
        home = "C:/Users/" + (home_user or "plantedhomeuser")
        stack.enter_context(mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}))
        yield
    finally:
        stack.close()
        for owner, name, value in reversed(saved):
            setattr(owner, name, value)
