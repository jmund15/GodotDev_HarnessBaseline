#!/usr/bin/env python3
"""Re-runnable S1 proof for the eight-step local publication tracer.

    python3 .claude/tests/test_baseline_publish.py
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _baseline_fixture import (  # noqa: E402
    RESET_STDERR as _RESET_STDERR, STUB_AUDIT_BASELINE, STUB_GEN_MANIFEST, STUB_HARNESS_TESTS,
    SUBSYSTEMS_SKILL_SEED as _SUBSYSTEMS_SKILL_SEED,
    adaptation_contract_scenarios as _adaptation_contract_scenarios,
    adaptation_json_path as _adaptation_json_path, baseline_seed as _baseline_seed,
    env as _env, login_env as _login_env, seed_bare_baseline as _seed_bare_baseline,
    seed_project_subsystems as _seed_project_subsystems, seed_worktree_root as _seed_worktree_root,
    sha as _sha, skill_md_path as _skill_md_path, write as _write,
    write_baseline_stubs as _write_baseline_stubs,
)
from _case_pool import run_cases  # noqa: E402
from _git_fixture import (  # noqa: E402
    bare_remote as _remote, branch_sha as _branch_sha, commit_all as _commit, git as _git, init_repo as _init_repo,
    push_main as _push_main, remove as _remove, scratch,
)
import _git_fixture  # noqa: E402
from _hook_call import copy_repo  # noqa: E402
from _runner_fixture import copy_runner_deps  # noqa: E402

PUBLISH = Path(__file__).resolve().parents[1] / "tools" / "baseline_publish.py"
SYNC = PUBLISH.parent / "baseline_sync.py"


def _run_sync(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Invoke the real `baseline_sync.py` engine CLI (`check`/`pull`) against `root`,
    for defect-2 proofs that a `--from-worktree` publication's step 7/8 behavior is
    visible through the consumer-facing engine commands, not just the journal."""
    return subprocess.run(
        [sys.executable, str(SYNC), *args], cwd=root, env=_env(root),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def _fixture():
    return scratch("baseline_publish_")


def _field(value, key):
    return value.get(key) if isinstance(value, dict) else getattr(value, key)


def _load_fake_gh(script: Path):
    """Load the executable's own implementation without an interpreter start per poll."""
    spec = importlib.util.spec_from_file_location("fake_gh_in_process", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_publish():
    assert PUBLISH.exists(), "publication target is missing"
    spec = importlib.util.spec_from_file_location("baseline_publish_under_test", PUBLISH)
    assert spec and spec.loader, "publication target could not be loaded"
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise AssertionError("publication target failed to load: %s" % exc) from exc
    # A planted `gh` answers in this process: `_gh`'s retry, timeout and argv decisions still run, and
    # the poll no longer pays an interpreter start. `HARNESS_FAKE_GH_SUBPROCESS=1` keeps the real
    # child, for the case that proves the executable transport itself.
    real_gh_run = module._gh_run

    def gh_run(cmd, cwd, use_shell):
        state = os.environ.get("GH_FAKE_STATE")
        script = Path(state).parent / "bin" / "fake_gh.py" if state else None
        if os.environ.get("HARNESS_FAKE_GH_SUBPROCESS") == "1" or script is None or not script.is_file():
            return real_gh_run(cmd, cwd, use_shell)
        out, err = io.StringIO(), io.StringIO()
        argv = [str(item) for item in cmd[1:]]
        with contextlib.chdir(Path(cwd)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = _load_fake_gh(script).main(argv)
        return subprocess.CompletedProcess(argv, code, out.getvalue().encode("utf-8"), err.getvalue().encode("utf-8"))

    module._gh_run = gh_run
    return module


# ---------------------------------------------------------------------------
# S5 fixture helpers: a local bare remote, a fake `gh` on PATH, and the minimal
# in-tree tool stubs step 5 (validate) shells out to.
# ---------------------------------------------------------------------------
# The tool stubs, the baseline seed and `--from-worktree` roots live in `_baseline_fixture`;
# the fake `gh` and the in-process transport are this proof's own.


@contextlib.contextmanager
def _patched_env(overrides: dict[str, str]):
    saved = os.environ.copy()
    os.environ.update(overrides)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


FAKE_GH_SOURCE = '''#!/usr/bin/env python3
"""Fake `gh` for baseline publish proofs. It stores PR state in `GH_FAKE_STATE`
and merges pushed branches directly in the local bare remote. Env toggles simulate
specific failure shapes a real GitHub PR lifecycle can produce:

    GH_FAKE_FAIL_STEP=create|checks|merge   that gh subcommand exits 1 immediately (`pr checks --json` reports the
                                            required `root` check FAILURE)
    GH_FAKE_LANE_RED=1                      the non-required `baseline` lane reports FAILURE; `root` stays green
    GH_FAKE_MAIN_MOVE_ON_CHECKS=1           the first readable `pr checks` poll pushes a peer commit to main
    GH_FAKE_NO_CHECKS_CALLS=N               the first N `pr checks --json` polls report no checks yet (exit 1)
    GH_FAKE_UNREADABLE_POLLS=N              the next N polls (after any no-checks polls) lose the connection (exit 1)
    GH_FAKE_PENDING_POLLS=N                 the first N readable polls report the check PENDING (exit 8)
    GH_FAKE_FAIL_AFTER_MERGE=1              `pr merge` performs the real merge, then exits 1
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.request import url2pathname

STATE_PATH = Path(os.environ["GH_FAKE_STATE"])


def _load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"prs": {}, "next_number": 1}


def _save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state), encoding="utf-8")


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def _current_branch(cwd) -> str:
    return _git(cwd, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def _merge_local(repo, branch, expected_head):
    remote = Path(url2pathname(repo[7:])) if repo.startswith("file:///") else Path(repo)
    if not remote.is_dir():
        raise ValueError("fake gh merge requires a local bare repository")

    def git(*args):
        result = _git(remote, *args)
        if result.returncode != 0:
            raise ValueError(result.stderr.strip())
        return result.stdout.strip()

    main_ref, branch_ref = "refs/heads/main", "refs/heads/" + branch
    base, head = git("rev-parse", main_ref, branch_ref).splitlines()
    if head != expected_head:
        raise ValueError("published branch moved before merge")
    tree = git("merge-tree", "--write-tree", base, head)
    merged = git("-c", "user.email=baseline@invalid", "-c", "user.name=baseline-publisher",
                 "commit-tree", tree, "-p", base, "-p", head, "-m", "merge baseline publication")
    git("update-ref", main_ref, merged, base)
    return merged


def _find(state, url):
    return next((r for r in state["prs"].values() if r["url"] == url), None)


def main(argv):
    cwd = os.getcwd()
    if argv[:1] != ["pr"]:
        print("fake gh: unsupported command: " + " ".join(argv), file=sys.stderr)
        return 1
    sub = argv[1] if len(argv) > 1 else ""
    state = _load_state()

    if sub == "create":
        if os.environ.get("GH_FAKE_FAIL_STEP") == "create":
            print("fake gh: injected create failure", file=sys.stderr)
            return 1
        # Real gh infers the head from the local branch's upstream. A publish worktree's
        # branch has none (it pushes HEAD:refs/heads/<branch>), so real gh aborts here.
        if "--head" not in argv or "--base" not in argv:
            print("aborted: you must first push the current branch to a remote, or use the --head flag",
                  file=sys.stderr)
            return 1
        branch = argv[argv.index("--head") + 1]
        number = state["next_number"]
        url = "https://example.invalid/pr/%d" % number
        state["prs"][branch] = {
            "url": url, "state": "OPEN", "mergeCommit": None,
            "number": number, "branch": branch,
        }
        state["next_number"] = number + 1
        _save_state(state)
        print(url)
        return 0

    if sub == "list":
        head = argv[argv.index("--head") + 1] if "--head" in argv else None
        matches = [
            {"url": r["url"], "state": r["state"]}
            for r in state["prs"].values() if head is None or r["branch"] == head
        ]
        print(json.dumps(matches))
        return 0

    if sub == "view":
        url = argv[2] if len(argv) > 2 else None
        record = _find(state, url)
        if record is None:
            print("fake gh: no such PR: %s" % url, file=sys.stderr)
            return 1
        merge_commit = {"oid": record["mergeCommit"]} if record["mergeCommit"] else None
        print(json.dumps({"state": record["state"], "mergeCommit": merge_commit, "url": record["url"]}))
        return 0

    if sub == "checks":
        if "--json" not in argv:
            print("fake gh: pr checks requires --json", file=sys.stderr)
            return 1
        fields = argv[argv.index("--json") + 1].split(",")
        state["checks_calls"] = state.get("checks_calls", 0) + 1
        calls = state["checks_calls"]
        no_checks = int(os.environ.get("GH_FAKE_NO_CHECKS_CALLS", "0") or 0)
        unreadable = int(os.environ.get("GH_FAKE_UNREADABLE_POLLS", "0") or 0)
        _save_state(state)
        if calls <= no_checks:
            # Real gh right after `pr create`: the workflow run is not registered yet.
            print("no checks reported on the '%s' branch" % _current_branch(cwd), file=sys.stderr)
            return 1
        if calls <= no_checks + unreadable:
            print('Post "https://api.github.com/graphql": read tcp: connection timed out', file=sys.stderr)
            return 1
        state["readable_polls"] = state.get("readable_polls", 0) + 1
        _save_state(state)
        required_failed = os.environ.get("GH_FAKE_FAIL_STEP") == "checks"
        lane_failed = os.environ.get("GH_FAKE_LANE_RED") == "1"
        pending = state["readable_polls"] <= int(os.environ.get("GH_FAKE_PENDING_POLLS", "0") or 0)

        def verdict(failed):
            return ("PENDING", "pending") if pending else (("FAILURE", "fail") if failed else ("SUCCESS", "pass"))

        # Real gh shape (read from a live `gh pr checks` and `--required` on the baseline PR): one object per check,
        # `link` is the job URL; `--required` returns the ruleset's `root` check alone.
        records = [
            dict({"name": "baseline", "required": False, "workflow": "baseline",
                  "link": "https://example.invalid/actions/runs/77/job/2"}, state=verdict(lane_failed)[0],
                 bucket=verdict(lane_failed)[1]),
            dict({"name": "root", "required": True, "workflow": "baseline",
                  "link": "https://example.invalid/actions/runs/77/job/1"}, state=verdict(required_failed)[0],
                 bucket=verdict(required_failed)[1]),
        ]
        shown = [r for r in records if "--required" not in argv or r["required"]]
        print(json.dumps([{k: v for k, v in r.items() if k in fields} for r in shown]))
        if any(r["bucket"] == "pending" for r in shown):
            return 8
        if any(r["bucket"] == "fail" for r in shown):
            return 1
        if os.environ.get("GH_FAKE_MAIN_MOVE_ON_CHECKS") == "1" and not state.get("main_moved"):
            state["main_moved"] = True
            _save_state(state)
            remote = _git(cwd, "remote", "get-url", "origin").stdout.strip()
            scratch = STATE_PATH.parent / "gh-fake-peer-clone"
            subprocess.run(["git", "clone", "-q", remote, str(scratch)], check=True)
            subprocess.run(["git", "-C", str(scratch), "config", "user.email", "peer@invalid"], check=True)
            subprocess.run(["git", "-C", str(scratch), "config", "user.name", "peer"], check=True)
            (scratch / "PEER_MOVE.txt").write_text("peer\\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(scratch), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(scratch), "commit", "-q", "-m", "peer publish"], check=True)
            subprocess.run(["git", "-C", str(scratch), "push", "-q", "origin", "HEAD:refs/heads/main"], check=True)
        return 0

    if sub == "merge":
        url = argv[2] if len(argv) > 2 else None
        record = _find(state, url)
        if record is None:
            print("fake gh: no such PR: %s" % url, file=sys.stderr)
            return 1
        if os.environ.get("GH_FAKE_FAIL_STEP") == "merge":
            print("fake gh: injected merge failure", file=sys.stderr)
            return 1
        expected_head = argv[argv.index("--match-head-commit") + 1] if "--match-head-commit" in argv else None
        remote = _git(cwd, "remote", "get-url", "origin").stdout.strip()
        try:
            merged_sha = _merge_local(remote, record["branch"], expected_head)
        except ValueError as exc:
            print("fake gh: %s" % exc, file=sys.stderr)
            return 1
        record["state"] = "MERGED"
        record["mergeCommit"] = merged_sha
        _save_state(state)
        if os.environ.get("GH_FAKE_FAIL_AFTER_MERGE") == "1":
            print("fake gh: injected post-merge failure", file=sys.stderr)
            return 1
        return 0

    print("fake gh: unsupported pr subcommand: %s" % sub, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def _install_fake_gh(path: Path) -> dict[str, str]:
    """Write a fake `gh` (plus a Windows `.cmd`/POSIX shell launcher) into `path/bin`, and
    return the environment overrides the test installs before calling publish in process."""
    bin_dir = path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    script_path = bin_dir / "fake_gh.py"
    _write(script_path, FAKE_GH_SOURCE.encode("utf-8"))
    if os.name == "nt":
        launcher = bin_dir / "gh.cmd"
        content = "@echo off\r\n\"%s\" \"%s\" %%*\r\n" % (sys.executable, script_path)
        launcher.write_bytes(content.encode("utf-8"))
    else:
        launcher = bin_dir / "gh"
        content = "#!/bin/sh\nexec \"%s\" \"%s\" \"$@\"\n" % (sys.executable, script_path)
        launcher.write_bytes(content.encode("utf-8"))
        os.chmod(launcher, 0o755)
    state_path = path / "gh_state.json"
    return {
        "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
        "GH_FAKE_STATE": str(state_path),
        **_login_env(path),
    }


def _remote_main_sha(remote: Path) -> str:
    return _git(remote, "show-ref", "-s", "refs/heads/main").decode().strip()


def _seed_commit_fixture(path: Path, rel: str, baseline_content: bytes, local_content: bytes,
                          *, placeholder_value: str = "fixture") -> tuple[Path, str, Path]:
    """A pushed baseline (with tool stubs) plus a consumer with one `push`-judged row,
    ready for `--from-commit`. Returns (remote, baseline_sha, consumer_root)."""
    placeholder = "{{" + "PROJECT_NAME" + "}}"
    remote = _remote(path)
    baseline = path / "baseline-work"
    copy_repo(_baseline_seed(), baseline)
    _write(baseline / "template" / rel, baseline_content)
    manifest = {"version": 2, "files": [{"path": rel, "layer": "pure", "sync": "auto"}]}
    _write(baseline / "baseline.manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
    baseline_commit = _commit(baseline, "seed")
    _push_main(baseline, remote)

    root = path / "consumer"
    _init_repo(root)
    _seed_project_subsystems(root)
    _write(root / rel, local_content)
    lock = {
        "schema": 2,
        "baseline_repo": remote.as_uri(),
        "baseline_ref": "main",
        "synced_commit": baseline_commit,
        "profile": "pure",
        "substitutions": {placeholder: placeholder_value},
        "files": {
            rel: {
                "status": "tracked",
                "hash": _sha(local_content),
                "layer": "pure",
                "judged": {
                    "sha": _sha(local_content),
                    "verdict": "push",
                    "at": "2026-01-01T00:00:00Z",
                },
            },
            # The `_seed_project_subsystems` pair above is a committed, consumer-local file
            # pair -- a "commit" source's step-1 classify (`_candidates`) flags any committed
            # `.claude/` path with no lock row, so both need one to keep these fixtures a
            # clean baseline for step-1 rather than a pre-existing candidates failure.
            ".claude/skills/project_subsystems/adaptation.json": {"status": "local", "layer": "pure", "judged": None},
            ".claude/skills/project_subsystems/SKILL.md": {"status": "local", "layer": "pure", "judged": None},
        },
    }
    _write(root / ".claude" / "baseline.lock.json", (json.dumps(lock, indent=2) + "\n").encode())
    _commit(root, "consumer")
    return remote, baseline_commit, root


def _classify_rows(root: Path, relpaths: list[str], layer: str = "pure") -> None:
    """A new template row needs a consumer lock layer before publish, from either source kind
    (`_new_row_layers`). `baseline_sync.py classify` writes it; this does the same."""
    lock_path = root / ".claude" / "baseline.lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    for relpath in relpaths:
        lock["files"][relpath] = {"status": "tracked", "layer": layer, "judged": None}
    _write(lock_path, (json.dumps(lock, indent=2) + "\n").encode())
    _commit(root, "classify new rows")


def _make_author_worktree(path: Path, root: Path, remote: Path, name: str) -> tuple[Path, Path, str]:
    """Clone `remote` into `root`'s baseline cache (reusing it across calls for the same
    root) and add a linked worktree at the resolved pinned sha, mirroring `author start`
    without needing a real session id."""
    cache = root / ".claude" / ".cache" / "baseline-repo"
    if not cache.exists():
        _git(root.parent, "clone", "--no-checkout", "-q", str(remote.as_uri()), str(cache))
        _git(cache, "config", "user.email", "author@invalid")
        _git(cache, "config", "user.name", "author")
    _git(cache, "fetch", "-q", "origin", "main")
    pinned = _git(cache, "rev-parse", "FETCH_HEAD").decode().strip()
    worktree_dir = root / ".claude" / ".cache" / "baseline-worktrees"
    worktree_dir.mkdir(parents=True, exist_ok=True)
    worktree = worktree_dir / name
    branch = "author/" + name
    _git(cache, "worktree", "add", "-q", "-b", branch, str(worktree), pinned)
    return cache, worktree, pinned


# ---------------------------------------------------------------------------
# Planted facts: the git, gh, clock, source and profile seams a publish decision case replaces
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _stub(owner, **attributes):
    saved = {name: getattr(owner, name) for name in attributes}
    for name, value in attributes.items():
        setattr(owner, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(owner, name, value)


@contextlib.contextmanager
def _planted_git(publish, *, replies=None, shas=None, objects=None, defaults=None):
    """Answer `publish._git`, `publish.sync._git` and `publish.sync._cat_file_many` from planted facts.

    `replies` maps a git argv tuple to `(code, stdout)` or a callable returning it; `shas` maps a
    `rev-parse` argument to its sha; `objects` maps a `<rev>:<path>` spec to its bytes; `defaults`
    answers a whole subcommand (`args[0]`) when no exact reply names it. Any other call raises, so
    a planted case never starts a git process silently."""
    replies = dict(replies or {})
    shas = dict(shas or {})
    objects = dict(objects or {})
    defaults = dict(defaults or {})

    def pair(value):
        if callable(value):
            value = value()
        if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], int):
            return value
        return 0, value

    def answer(args):
        key = tuple(args)
        if key in replies:
            return pair(replies[key])
        if args and args[0] == "rev-parse" and len(args) == 2 and args[1] in shas:
            return 0, shas[args[1]]
        if args and args[0] in defaults:
            value = defaults[args[0]]
            return pair(value(args) if callable(value) else value)
        raise AssertionError("planted git: unexpected call %r" % (key,))

    def result(args, code, out):
        out = out if isinstance(out, bytes) else str(out).encode("utf-8")
        return subprocess.CompletedProcess([str(a) for a in args], code, out, b"")

    def fake_git(repo, args, check=True):
        code, out = answer(list(args))
        if check and code != 0:
            raise publish.PublishError("git %s failed" % " ".join(str(a) for a in args))
        return result(args, code, out)

    def fake_sync_git(repo, args, check=True):
        code, out = answer(list(args))
        if check and code != 0:
            raise publish.sync.BaselineError("git %s failed" % " ".join(str(a) for a in args))
        return result(args, code, out)

    def fake_cat(_repo, specs):
        return [objects.get(spec) for spec in specs]

    with _stub(publish, _git=fake_git), \
            _stub(publish.sync, _git=fake_sync_git, _cat_file_many=fake_cat):
        yield


class _PlantedBatch:
    """A `_BatchReader` over planted object bytes."""

    def __init__(self, repo, commit, objects):
        self.repo, self.commit, self.objects = repo, commit, objects

    def blob(self, spec):
        return self.objects.get(spec)

    def read(self, relpath, commit=None):
        return self.objects.get("%s:template/%s" % (commit or self.commit, relpath))

    def close(self):
        pass


@contextlib.contextmanager
def _gitless_catalog(publish):
    """Answer the runner catalog's git listing empty: its worktree view reads real files on disk."""
    with _stub(publish.catalog.View, _git=lambda self, args, required=False: ""):
        yield


@contextlib.contextmanager
def _planted_gh(publish, handler):
    """Answer `publish._gh(cwd, args)` from planted replies: `handler(args)` returns a CompletedProcess
    or `(code, stdout, stderr)`. Yields the list of every argv asked."""
    calls = []

    def fake_gh(cwd, args):
        calls.append(list(args))
        out = handler(list(args))
        if isinstance(out, subprocess.CompletedProcess):
            return out
        code, stdout, stderr = out
        stdout = stdout.encode("utf-8") if isinstance(stdout, str) else stdout
        stderr = stderr.encode("utf-8") if isinstance(stderr, str) else stderr
        return subprocess.CompletedProcess(["gh", *args], code, stdout, stderr)

    with _stub(publish, _gh=fake_gh):
        yield calls


@contextlib.contextmanager
def _fake_clock(publish, start=0.0):
    """A monotonic clock whose `sleep` advances time without waiting."""
    class _Clock:
        def __init__(self):
            self.now, self.sleeps = start, []

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.now += seconds

    clock = _Clock()
    with _stub(publish, time=clock):
        yield clock


@contextlib.contextmanager
def _planted_blob_reader(publish, objects):
    """Make `BaselineSource`'s batch reader answer from `objects` (`<rev>:<path>` -> bytes)."""
    with _stub(publish.sync, _BatchReader=lambda repo, commit: _PlantedBatch(repo, commit, dict(objects))):
        yield


@contextlib.contextmanager
def _planted_source(publish, rows, *, sha="a" * 40, at=None, root_rows=None, ancestors=(),
                    touches=None, exec_paths=()):
    """A `BaselineSource` over planted facts: `rows` at the pin, `at[commit]` at older commits,
    `root_rows` outside `template/`, the ancestor pairs and touched paths."""
    at = at or {}
    root_rows = root_rows or {}
    ancestors = set(ancestors)
    touches = dict(touches or {})

    class _Batch:
        def blob(self, spec):
            commit, _, path = spec.partition(":")
            held = rows if commit == sha else at.get(commit, {})
            if path.startswith("template/"):
                return held.get(path[len("template/"):])
            return root_rows.get(path) if commit == sha else None

        def close(self):
            pass

    class _Source(publish.sync.BaselineSource):
        def __init__(self, *args, **kwargs):
            super().__init__(Path("planted-baseline"), sha, _Batch())

        def read(self, relpath):
            return rows.get(relpath)

        def read_at(self, commit, relpath):
            return (rows if commit == sha else at.get(commit, {})).get(relpath)

        def exec_relpaths(self):
            return frozenset(exec_paths)

        def touches(self, *, at_pin=True):
            return dict(touches)

        def is_ancestor(self, older, newer):
            return (older, newer) in ancestors

    with _stub(publish.sync, BaselineSource=_Source):
        yield


@contextlib.contextmanager
def _planted_run(publish, root: Path, pin: str, *, objects=None, replies=None, shas=None,
                 published_sha=None, overrides=None):
    """Drive `publish.run`/`_resume` with no child process: the pin, profile, steps and worktree
    release are planted, and git answers from `replies`/`shas`/`objects`. Yields the recorded step calls."""
    calls = []
    published = published_sha or ("c" * 40)

    def record(name, result):
        def call(*args, **kwargs):
            calls.append((name, args))
            return result(*args, **kwargs) if callable(result) else result
        return call

    def publish_step(worktree, journal, *_args, **_kwargs):
        calls.append(("publish", (worktree,)))
        journal["baseline_sha_after"] = published
        return "pushed"

    steps = {
        "_pin": lambda _root, _lock: (Path(root), pin),
        "_materialize": record("materialize", None),
        "_scrub": record("scrub", "ok"),
        "_validate": record("validate", "ok"),
        "_publish": publish_step,
        "_update_lock": record("update_lock", "lock updated"),
        "_check": record("check", "all published rows in sync"),
        "_release_worktree": record("release", None),
    }
    steps.update(overrides or {})
    with contextlib.ExitStack() as stack:
        stack.enter_context(_stub(publish, **steps))
        stack.enter_context(_stub(
            publish.baseline_identity,
            build_profile_for_repo=lambda _root, **kw: {"topology": [], "identity": [], "leaks": None},
            leak_index_for_repo=lambda _rev, _cache: None,
        ))
        stack.enter_context(_planted_blob_reader(publish, objects))
        stack.enter_context(_gitless_catalog(publish))
        stack.enter_context(_planted_git(publish, replies=replies, shas=shas, objects=objects,
                                         defaults={"fetch": b"", "ls-tree": b"", "log": b""}))
        yield calls


def _planted_lock_doc(sha: str, files: dict, *, remote: str = "https://example.invalid/org/baseline.git",
                      substitutions=None) -> dict:
    return {
        "schema": 2,
        "baseline_repo": remote,
        "baseline_ref": "main",
        "synced_commit": sha,
        "profile": "pure",
        "substitutions": dict(substitutions or {}),
        "files": files,
    }


def _write_consumer_root(path: Path, lock: dict, *, files=None) -> Path:
    """A consumer root holding the adaptation contract, a planted lock and planted working files."""
    root = path / "consumer"
    root.mkdir(parents=True, exist_ok=True)
    _seed_project_subsystems(root)
    for rel, data in (files or {}).items():
        _write(root / rel, data)
    _write(root / ".claude" / "baseline.lock.json", (json.dumps(lock, indent=2) + "\n").encode())
    return root


def _message_profile(publish, root: Path, *, public_text: str = "") -> dict:
    """A real identity profile built from `root`'s lock and planted login transcripts, whose leak index
    reads planted `public_text` instead of a baseline tree."""
    identity = publish.baseline_identity
    profile = identity.build_profile_for_repo(root, template_tokens=set())
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or _login_env(root.parent)["CLAUDE_CONFIG_DIR"])
    projects = config / "projects"
    profile["leaks"] = identity.LeakIndex([projects] if projects.is_dir() else [], lambda: public_text)
    return profile


def _run_planted_scrub(publish, root: Path, path: Path, records: list[dict], lock: dict, *,
                       public_text: str = ""):
    """Run `_scrub` over planted worktree files and lock substitutions; the staged diff git shows is the
    files' bytes after the scrub. Returns `(evidence, worktree)`."""
    worktree = path / "publish-worktree"

    def staged_diff():
        lines = []
        for record in records:
            destination = worktree / record["dest_path"]
            if record["op"] != "D" and destination.exists():
                for line in destination.read_bytes().decode("utf-8", errors="replace").splitlines():
                    lines.append("+" + line)
        body = "--- a/row\n+++ b/row\n@@ -0,0 +1,%d @@\n%s\n" % (len(lines), "\n".join(lines))
        return 0, body.encode("utf-8") if lines else b""

    for record in records:
        if record["op"] != "D" and "content" in record:
            _write(worktree / record["dest_path"], record["content"])
    with _planted_git(publish, replies={("add", "-A"): b"", ("diff", "--cached"): staged_diff}):
        profile = _message_profile(publish, root, public_text=public_text)
        evidence = publish._scrub(worktree, records, lock, [], profile)
    return evidence, worktree


def _run_publish_cli(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """Invoke the real publication CLI in a child process against `root`."""
    return subprocess.run(
        [sys.executable, str(PUBLISH), "--root", str(root), *args],
        cwd=str(root), env={**_env(root), **(env or {})},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def _rows_file(path: Path, rows: list[str]) -> Path:
    rows_path = path / "rows.json"
    rows_path.write_text(json.dumps(rows), encoding="utf-8", newline="\n")
    return rows_path


def _cli_journal(result: subprocess.CompletedProcess) -> dict:
    output = result.stdout.decode("utf-8", errors="replace")
    assert result.returncode == 0, output + result.stderr.decode("utf-8", errors="replace")
    return json.loads(output)


def test_tracer_publishes_one_row_to_fixture_remote() -> None:
    """One green publication, read for every fact it settles: the eight steps and their order, the remote's merged
    tree, the lock, the journal, the PR and CI run urls, and the working-tree edit a peer makes after the source commit.
    It runs as a spawned CLI case, proving the fresh-run entry's wiring and the `gh` executable boundary."""
    rel = ".claude/tools/fixture.py"
    placeholder = "{{" + "PROJECT_NAME" + "}}"
    baseline_content = b"value = 'old'\n"
    published_content = ("value = '" + placeholder + "'\n").encode()
    local_content = b"value = 'fixture'\n"
    peer_content = b"value = 'a peer edited this after the commit'\n"
    with _fixture() as path:
        remote, baseline_commit, root = _seed_commit_fixture(path, rel, baseline_content, local_content)
        source_commit = _branch_sha(root)
        # A peer edits the published row after the source commit: step 8 checks the commit's bytes, not the tree.
        _write(root / rel, peer_content)
        gh_env = _install_fake_gh(path)
        result = _run_publish_cli(root, "--from-commit", source_commit, "--rows",
                                  str(_rows_file(path, [rel])), env=gh_env)
        journal = _cli_journal(result)
        steps = _field(journal, "steps")
        assert [step["name"] for step in steps] == [
            "collect", "classify", "materialize", "scrub",
            "validate", "publish", "update-lock", "check",
        ]
        assert all(step["status"] == "green" for step in steps), steps
        assert _git(remote, "show", "main:" + "template/" + rel) == published_content
        merged, base, head = _git(remote, "rev-list", "--parents", "-n", "1", "main").decode().split()
        assert (merged, base, head) == (journal["baseline_sha_after"], baseline_commit, journal["worktree"]["head"])

        updated = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert updated["files"][rel]["hash"] == _sha(local_content)
        assert updated["synced_commit"] == _field(journal, "baseline_sha_after")
        journals = sorted((root / ".claude" / ".cache" / "baseline-publish").glob("*.json"))
        assert journals, "publication journal was not written"
        for journal_path in journals:
            assert b"\r" not in journal_path.read_bytes()
        assert _field(journal, "pr_url"), "step 6 did not record a PR url"
        assert journal["ci_run_url"] == "https://example.invalid/actions/runs/77", journal["ci_run_url"]
        # The peer's edit is new local work, not a red step, and the pull side still reads the source commit.
        assert (root / rel).read_bytes() == peer_content
        refs = _git(remote, "for-each-ref", "--format=%(refname)", "refs/heads/").decode().split()
        assert any(ref.startswith("refs/heads/publish/") for ref in refs), refs


def test_collect_without_rows_takes_only_push_verdicts() -> None:
    pushed = ".claude/tools/pushed.py"
    unjudged = ".claude/tools/unjudged.py"
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        _write(root / pushed, b"pushed = 1\n")
        _write(root / unjudged, b"unjudged = 1\n")
        commit = _commit(root, "consumer")
        lock = {"files": {
            pushed: {"status": "tracked", "hash": "x",
                     "judged": {"sha": _sha(b"pushed = 1\n"), "verdict": "push", "at": "t"}},
            unjudged: {"status": "tracked", "hash": "y"},
        }}
        publish = _load_publish()
        source = {"kind": "commit", "repo": str(root), "commit": commit}
        records = publish._collect(root, source, None, lock, None, "unused")
        assert [r["relpath"] for r in records] == [pushed]
        try:
            publish._collect(root, source, [unjudged], lock, None, "unused")
        except publish.PublishError:
            pass
        else:
            raise AssertionError("a listed row without a push verdict was collected")


def test_collect_publishes_a_committed_deletion_of_a_push_row() -> None:
    gone = ".claude/tests/test_gone.py"
    never = ".claude/tests/test_never.py"
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        _write(root / gone, b"gone = 1\n")
        _write(root / ".claude/tools/keep.py", b"keep = 1\n")
        _commit(root, "add")
        _git(root, "rm", "-q", "--", gone)
        commit = _commit(root, "retire the proof")
        lock = {"files": {
            gone: {"status": "tracked", "hash": "x",
                   "judged": {"sha": _sha(b"gone = 1\n"), "verdict": "push", "at": "t"}},
            never: {"status": "tracked", "hash": "y",
                    "judged": {"sha": "z", "verdict": "push", "at": "t"}},
        }}
        publish = _load_publish()
        source = {"kind": "commit", "repo": str(root), "commit": commit}
        records = publish._collect(root, source, [gone], lock, None, "unused")
        assert [(r["relpath"], r["op"]) for r in records] == [(gone, "D")], records
        try:
            publish._collect(root, source, [never], lock, None, "unused")
        except publish.PublishError:
            pass
        else:
            raise AssertionError("a push row no commit ever held was collected")


def test_publish_classify_lists_exactly_what_the_candidates_command_lists() -> None:
    """`_candidates` filters a commit source's unrowed `.claude/` paths by the candidates command's own
    predicate: a never_ship path and a row-less test of no shipped tool are no candidate, a new tool is,
    and `_classify` refuses exactly that candidate."""
    publish = _load_publish()
    with _fixture() as path:
        root = path / "consumer"
        root.mkdir(parents=True)
        note = ".claude/auto-memory/note.md"
        orphan = ".claude/tests/test_orphan.py"
        tool = ".claude/tools/new_tool.py"
        for rel, data in ((note, b"note\n"), (orphan, b"pass\n"), (tool, b"pass\n")):
            _write(root / rel, data)
        commit = "a" * 40
        lock = {"never_ship": [".claude/auto-memory/"], "files": {}}
        source = {"kind": "commit", "repo": str(root), "commit": commit}
        listing = ["ls-tree", "-r", "--name-only", commit, "--", ".claude"]
        reply = "".join(rel + "\n" for rel in (note, orphan, tool)).encode()
        with _planted_git(publish, replies={tuple(listing): reply}):
            found = publish._candidates(source, lock)
            assert found == [tool], found
            try:
                publish._classify(source, lock)
            except publish.PublishError as exc:
                assert "source has candidates" in str(exc) and tool in str(exc), str(exc)
            else:
                raise AssertionError("_classify accepted a commit source with candidates")
        skipped = "".join(rel + "\n" for rel in (note, orphan)).encode()
        with _planted_git(publish, replies={tuple(listing): skipped}):
            assert publish._candidates(source, lock) == [], "a skipped path listed as a candidate"
            assert publish._classify(source, lock) == "no candidates"


def test_materialize_keeps_a_100755_source_entry_executable() -> None:
    exec_rel = ".claude/scripts/fixture_run.sh"
    plain_rel = ".claude/tools/fixture_plain.py"
    with _fixture() as path:
        cache = path / "cache"
        _init_repo(cache)
        _write(cache / "template" / ".gitkeep", b"")
        baseline_sha = _commit(cache, "seed")
        root = path / "consumer"
        _init_repo(root)
        _write(root / exec_rel, b"#!/bin/sh\ntrue\n")
        _write(root / plain_rel, b"value = 1\n")
        _git(root, "add", "-A")
        _git(root, "update-index", "--chmod=+x", exec_rel)
        _git(root, "commit", "-q", "-m", "consumer")
        commit = _branch_sha(root)
        publish = _load_publish()
        worktree = path / "publish-worktree"
        records = [{"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                    "kind": "lock", "op": "A"} for rel in (exec_rel, plain_rel)]
        publish._materialize(
            root, {"kind": "commit", "repo": str(root), "commit": commit}, records,
            {"substitutions": {}, "files": {rel: {"layer": "pure"} for rel in (exec_rel, plain_rel)}},
            cache, baseline_sha, worktree, "publish/x",
        )

        def staged_mode(rel: str) -> str:
            return _git(worktree, "ls-files", "-s", "template/" + rel).decode().split()[0]

        _git(worktree, "add", "-A")
        assert staged_mode(exec_rel) == "100755", staged_mode(exec_rel)
        assert staged_mode(plain_rel) == "100644", staged_mode(plain_rel)


def test_materialize_writes_removes_and_stages_every_row_in_one_call_and_returns_its_head() -> None:
    """Materialize reads every row's bytes and mode in one call each and stages them by mode, so a deleted row, an
    executable one and a plain one land together. The head it returns is the worktree's on a new branch (the pin) and
    on the branch a lost attempt left (a resume)."""
    exec_rel, plain_rel, gone_rel = ".claude/scripts/run_all.sh", ".claude/tools/plain_all.py", ".claude/tools/gone.py"
    with _fixture() as path:
        cache = path / "cache"
        _init_repo(cache)
        _write(cache / "template" / gone_rel, b"gone = 1\n")
        baseline_sha = _commit(cache, "seed")
        root = path / "consumer"
        _init_repo(root)
        _write(root / exec_rel, b"#!/bin/sh\ntrue\n")
        _write(root / plain_rel, b"value = 1\n")
        _git(root, "add", "-A")
        _git(root, "update-index", "--chmod=+x", exec_rel)
        _git(root, "commit", "-q", "-m", "consumer")
        source = {"kind": "commit", "repo": str(root), "commit": _branch_sha(root)}
        records = [{"relpath": rel, "source_path": rel, "dest_path": "template/" + rel, "kind": "lock", "op": op}
                   for rel, op in ((exec_rel, "A"), (gone_rel, "D"), (plain_rel, "A"))]
        lock = {"substitutions": {}, "files": {rel: {"layer": "pure"} for rel in (exec_rel, plain_rel, gone_rel)}}
        publish = _load_publish()
        worktree = path / "publish-worktree"
        for attempt in ("new branch", "resumed branch"):
            head = publish._materialize(root, source, records, lock, cache, baseline_sha, worktree, "publish/x")
            assert head == _git(worktree, "rev-parse", "HEAD").decode().strip(), (attempt, head)
            staged = {line.split("\t", 1)[1]: line.split()[0]
                      for line in _git(worktree, "ls-files", "-s", "template").decode().splitlines()}
            assert staged == {"template/" + exec_rel: "100755", "template/" + plain_rel: "100644"}, (attempt, staged)
            assert (worktree / "template" / plain_rel).read_bytes() == b"value = 1\n", attempt
            shutil.rmtree(worktree)


def test_materialize_stages_a_judged_row_the_baseline_gitignore_matches() -> None:
    rel = ".claude/tests/fixtures/run/tree/.claude/plans/plan.md"
    with _fixture() as path:
        cache = path / "cache"
        _init_repo(cache)
        _write(cache / ".gitignore", b"plans/\n")
        baseline_sha = _commit(cache, "seed")
        root = path / "consumer"
        _init_repo(root)
        _write(root / rel, b"# plan\n")
        commit = _commit(root, "consumer")
        publish = _load_publish()
        worktree = path / "publish-worktree"
        record = {"relpath": rel, "source_path": rel, "dest_path": "template/" + rel, "kind": "lock", "op": "A"}
        publish._materialize(
            root, {"kind": "commit", "repo": str(root), "commit": commit}, [record],
            {"substitutions": {}, "files": {rel: {"layer": "pure"}}}, cache, baseline_sha, worktree, "publish/x",
        )
        staged = _git(worktree, "ls-files", "--", "template/" + rel).decode().strip()
        assert staged == "template/" + rel, staged


def test_materialize_writes_source_bytes_unsubstituted() -> None:
    rel = ".claude/tools/fixture.py"
    local_content = b"value = 'fixture'\n"
    with _fixture() as path:
        cache = path / "cache"
        _init_repo(cache)
        _write(cache / "template" / rel, b"value = 'old'\n")
        baseline_sha = _commit(cache, "seed")
        root = path / "consumer"
        _init_repo(root)
        _write(root / rel, local_content)
        commit = _commit(root, "consumer")
        publish = _load_publish()
        worktree = path / "publish-worktree"
        record = {"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                  "kind": "lock", "op": "A"}
        publish._materialize(
            root, {"kind": "commit", "repo": str(root), "commit": commit}, [record],
            {"substitutions": {}}, cache, baseline_sha, worktree, "publish/x",
        )
        assert (worktree / "template" / rel).read_bytes() == local_content


def test_materialize_renders_the_template_composed_output_after_its_input() -> None:
    """A publish that changes a composition input ships the rendered output too: the materialized
    baseline's own `compose --template` runs there, so a stale committed output is fixed before the
    PR instead of failing the baseline's root proof. The stub reads and writes from its cwd, so a
    wrong working directory leaves the output absent."""
    base_rel = ".claude/reference/memory_domains.base.md"
    composed_rel = ".claude/reference/memory_domains.md"
    stub = (
        b"from pathlib import Path\n"
        b"base = Path('.claude/reference/memory_domains.base.md').read_text()\n"
        b"Path('.claude/reference/memory_domains.md').write_text('RENDERED\\n' + base)\n"
    )
    with _fixture() as path:
        cache = path / "cache"
        _init_repo(cache)
        _write(cache / "template" / ".claude" / "tools" / "baseline_sync.py", stub)
        _write(cache / "template" / composed_rel, b"stale\n")
        baseline_sha = _commit(cache, "seed")
        root = path / "consumer"
        _init_repo(root)
        _write(root / base_rel, b"new base\n")
        commit = _commit(root, "consumer")
        publish = _load_publish()
        worktree = path / "publish-worktree"
        record = {"relpath": base_rel, "source_path": base_rel, "dest_path": "template/" + base_rel,
                  "kind": "lock", "op": "M"}
        publish._materialize(
            root, {"kind": "commit", "repo": str(root), "commit": commit}, [record],
            {"substitutions": {}, "files": {base_rel: {"layer": "pure"}}}, cache, baseline_sha, worktree, "publish/x",
        )
        rendered = worktree / "template" / composed_rel
        assert rendered.read_text() == "RENDERED\nnew base\n", rendered.read_text()
        staged = _git(worktree, "ls-files", "--", "template/" + composed_rel).decode().strip()
        assert staged == "template/" + composed_rel, staged


def test_a_direct_run_plants_its_own_login_and_home() -> None:
    """The leak gate reads every login's transcripts and caches under the session's login folder, so a proof run
    directly (which keeps the caller's environment) plants a login of its own beside its fixture."""
    with _fixture() as path:
        for planted in (_install_fake_gh(path), _env(path / "consumer")):
            for key in ("CLAUDE_CONFIG_DIR", "HOME", "USERPROFILE"):
                assert key in planted and Path(planted[key]).resolve().is_relative_to(path.resolve()), (key, planted.get(key))


def test_scrub_honors_the_hits_a_judge_accepted_on_each_row() -> None:
    publish = _load_publish()
    rel = ".claude/tests/test_tag.py"
    records = [{"relpath": rel, "dest_path": "template/" + rel}, {"relpath": ".claude/x.md", "dest_path": "template/.claude/x.md"}]
    lock = {"files": {rel: {"judged": {"verdict": "push", "accepted_hits": [rel + ":58:topology:04c54b07470c"]}},
                      ".claude/x.md": {"judged": {"verdict": "push", "accepted_hits": [".claude/other.md:1:topology:aa"]}}}}
    assert publish._judged_accepted_hits(records, lock) == {"template/" + rel + ":58:topology:04c54b07470c"}
    assert publish._judged_accepted_hits(records, {"files": {}}) == set()


def test_local_merge_refuses_remote_url() -> None:
    with _fixture() as path, _patched_env(_install_fake_gh(path)):
        fake_gh = _load_fake_gh(path / "bin" / "fake_gh.py")
        for remote in ("https://example.invalid/baseline.git", "git@example.invalid:o/baseline.git"):
            try:
                fake_gh._merge_local(remote, "publish/x", "0" * 40)
            except ValueError as exc:
                assert "local" in str(exc), str(exc)
            else:
                raise AssertionError("local merge accepted a network remote: " + remote)


def test_no_ci_refuses_when_workflow_exists() -> None:
    rel = ".claude/tools/fixture.py"
    local, pin, source_commit = b"value = 'fixture'\n", "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        objects = {f"{pin}:.github/workflows/baseline.yml": b"name: baseline\n",
                   f"{pin}:template/{rel}": b"value = 'old'\n", f"{source_commit}:{rel}": local}
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}):
            try:
                publish.run(root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                            [rel], [], False, True, None)
            except publish.PublishError as exc:
                assert "--no-ci" in str(exc), str(exc)
            else:
                raise AssertionError("expected --no-ci to refuse when a workflow exists at the pinned commit")
        assert not list((root / ".claude" / ".cache" / "baseline-publish").glob("*.json")), (
            "a refused --no-ci should not even start a journal"
        )


def test_step_failures_1_through_5_leave_fixture_main_unchanged() -> None:
    rel = ".claude/tools/fixture.py"
    local, old, pin, source_commit = b"value = 'fixture'\n", b"value = 'old'\n", "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        objects = {f"{pin}:template/{rel}": old, f"{source_commit}:{rel}": local}
        journal_dir = root / ".claude" / ".cache" / "baseline-publish"
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}

        def _reset_journal_dir() -> None:
            for entry in journal_dir.iterdir():
                if entry.is_dir():
                    _remove(entry)
                else:
                    entry.unlink()

        def _assert_red_and_clean(step_index: int, dry_run: bool, calls) -> None:
            journals = sorted(journal_dir.glob("*.json"))
            assert journals, "no journal written for step %d" % step_index
            data = json.loads(journals[-1].read_text(encoding="utf-8"))
            assert data["steps"][step_index]["status"] == "red", data["steps"]
            for prior in data["steps"][:step_index]:
                assert prior["status"] == "green", data["steps"]
            assert data["dry_run"] is dry_run, data["dry_run"]
            assert not [name for name, _args in calls if name == "publish"], "a failed publish reached step 6"
            _reset_journal_dir()

        # step 0 (collect): a requested row with no lock entry at all.
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}) as calls:
            try:
                publish.run(root, source, [".claude/tools/does_not_exist.py"], [], False, True, None)
            except publish.PublishError:
                pass
            else:
                raise AssertionError("expected step 0 (collect) to fail")
        _assert_red_and_clean(0, dry_run=False, calls=calls)

        # steps 1-4 (classify/materialize/scrub/validate): inject a failure into each
        # step's own worker function, one at a time. The scrub failure runs as the dry run
        # `test_a_red_dry_run...` plants, so that combination stays live: a failed dry run
        # leaves a red step and `dry_run: true`.
        for step_index, attr in ((1, "_classify"), (2, "_materialize"), (3, "_scrub"), (4, "_validate")):
            dry_run = step_index == 3

            def _boom(*_a, _step_index=step_index, **_k):
                raise publish.PublishError("injected failure at step %d" % _step_index)

            with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit},
                              overrides={attr: _boom}) as calls:
                try:
                    publish.run(root, source, [rel], [], dry_run, True, None)
                except publish.PublishError:
                    pass
                else:
                    raise AssertionError("expected step %d to fail" % step_index)
            _assert_red_and_clean(step_index, dry_run, calls)


def test_dry_run_then_resume_continues_at_step_six_and_records_owner_confirmed() -> None:
    rel = ".claude/commands/fixture.md"
    with _fixture() as path:
        remote, baseline_commit, root = _seed_commit_fixture(path, rel, b"value = 'old'\n", b"value = 'fixture'\n")
        commit = _branch_sha(root)
        gh_env = _install_fake_gh(path)
        rows_path = _rows_file(path, [rel])
        journal = _cli_journal(_run_publish_cli(
            root, "--from-commit", commit, "--rows", str(rows_path), "--dry-run", "--no-ci", env=gh_env))
        assert journal["dry_run"] is True
        for step in journal["steps"][:5]:
            assert step["status"] == "green", journal["steps"]
        for step in journal["steps"][5:]:
            assert step["status"] == "pending", journal["steps"]
        assert journal["owner_confirmed_at"] is None

        resumed = _cli_journal(_run_publish_cli(
            root, "--resume", journal["id"], "--full-battery", env=gh_env))
        assert all(s["status"] == "green" for s in resumed["steps"]), resumed["steps"]
        assert resumed["full_battery"] is True
        assert "mode=full" in resumed["steps"][4]["evidence"]
        assert "reason=flag" in resumed["steps"][4]["evidence"]
        assert resumed["dry_run"] is False
        assert resumed["owner_confirmed_at"] is not None
        kept = resumed["steps"][4].get("attempts", [])
        assert len(kept) == 1 and kept[0]["status"] == "green", resumed["steps"][4]
        assert kept[0]["started_at"] and kept[0]["finished_at"] and kept[0]["evidence"], kept
        assert _git(remote, "show", "main:template/" + rel)


def test_full_battery_upgrade_refuses_a_published_journal() -> None:
    """`--resume <id> --full-battery` resets step 5 onward, so on a journal that already
    published it would push, merge and move the lock a second time. It refuses instead."""
    rel = ".claude/commands/fixture.md"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000001Z-published")
        assert journal["full_battery"] is False
        try:
            publish.run(root, None, None, [], False, False, journal["id"], True)
        except publish.PublishError as exc:
            assert "already published" in str(exc), exc
        else:
            raise AssertionError("--full-battery must not reopen a published journal")


def test_a_red_dry_run_is_redone_as_a_dry_run_before_the_owner_confirms() -> None:
    """The owner confirms a GREEN dry run. A dry-run journal red at steps 1-5 must not publish
    on `--resume`: plain resume refuses it, and `--resume --dry-run` redoes steps 1-5 and stops,
    still a dry run with no confirmation recorded. The next plain resume publishes."""
    rel = ".claude/tools/fixture.py"
    local, old, pin, source_commit = b"value = 'fixture'\n", b"value = 'old'\n", "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        objects = {f"{pin}:template/{rel}": old, f"{source_commit}:{rel}": local}
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-reddry",
                                 red_at=3, dry_run=True, worktree_head="e" * 40)
        worktree = Path(journal["worktree"]["path"])
        worktree.mkdir(parents=True, exist_ok=True)
        replies = {("rev-parse", "HEAD"): ("e" * 40).encode()}
        shas = {source_commit: source_commit}

        with _planted_run(publish, root, pin, objects=objects, replies=replies, shas=shas) as calls:
            try:
                publish.run(root, None, None, [], False, False, journal["id"])
            except publish.PublishError as exc:
                assert "--dry-run" in str(exc), exc
            else:
                raise AssertionError("a red dry-run journal published on plain --resume")
        assert not [name for name, _args in calls if name == "publish"], calls

        with _planted_run(publish, root, pin, objects=objects, replies=replies, shas=shas):
            redone = publish.run(root, None, None, [], True, False, journal["id"])
        assert all(s["status"] == "green" for s in redone["steps"][:5]), redone["steps"]
        assert all(s["status"] == "pending" for s in redone["steps"][5:]), redone["steps"]
        assert redone["dry_run"] is True and redone["owner_confirmed_at"] is None

        with _planted_run(publish, root, pin, objects=objects, replies=replies, shas=shas) as calls:
            published = publish.run(root, None, None, [], False, False, journal["id"])
        assert all(s["status"] == "green" for s in published["steps"]), published["steps"]
        assert published["owner_confirmed_at"] is not None
        assert [name for name, _args in calls if name == "publish"], calls


def test_a_journal_red_at_classify_resumes_through_classify() -> None:
    """A fresh run with the same inputs refuses and names `--resume`, so a journal that stopped
    at step 2 (classify: an unrowed candidate) must resume. Resume re-runs the failed classify
    gate and makes the worktree step 3 needs; it never skips the gate."""
    rel = ".claude/tools/fixture.py"
    local, old, pin, source_commit = b"value = 'fixture'\n", b"value = 'old'\n", "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        objects = {f"{pin}:template/{rel}": old, f"{source_commit}:{rel}": local}
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-classify",
                                 red_at=1, dry_run=True)
        journal["worktree"] = {"path": None, "branch": None, "head": None, "committed": False}
        publish._write_json_atomic(publish._journal_path(root, journal["id"]), journal)
        shas = {source_commit: source_commit}

        def _red(*_a, **_k):
            raise publish.PublishError("source has candidates: injected")

        with _planted_run(publish, root, pin, objects=objects, shas=shas, overrides={"_classify": _red}):
            try:
                publish.run(root, None, None, [], True, False, journal["id"])
            except publish.PublishError:
                pass
            else:
                raise AssertionError("resume skipped a red classify gate")

        classified = []
        with _planted_run(publish, root, pin, objects=objects, shas=shas,
                          overrides={"_classify": lambda source, lock: classified.append("classify") or "no candidates"}):
            redone = publish.run(root, None, None, [], True, False, journal["id"])
        assert classified == ["classify"], classified
        assert all(s["status"] == "green" for s in redone["steps"][:5]), redone["steps"]
        assert redone["dry_run"] is True
        assert (redone.get("worktree") or {}).get("path"), redone["worktree"]


def test_abbreviated_commit_source_resumes_instead_of_deadlocking() -> None:
    """A source given a short SHA -- the form the CLI is actually typed with -- must resume.

    The journal recorded the caller's commit string verbatim while `_current_source_commit`
    resolved it, so the guard compared `rev-parse(X)` against `X` and refused every abbreviated
    source. The same recorded string then matched `_find_matching_journal`, so the identical fresh
    run refused too, naming a resume that could not run: the publication had no open door. Every
    other case here passes `rev-parse HEAD`, which is why this never surfaced.
    """
    rel = ".claude/tools/fixture.py"
    local, old, pin, full, short = (b"value = 'fixture'\n", b"value = 'old'\n", "b" * 40,
                                    "f" * 40, "abc1234")
    assert short != full
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        objects = {f"{pin}:template/{rel}": old, f"{full}:{rel}": local}
        shas = {short: full, full: full}
        with _planted_run(publish, root, pin, objects=objects, shas=shas):
            journal = publish.run(root, {"kind": "commit", "repo": str(root), "commit": short},
                                  [rel], [], True, True, None)
        assert journal["dry_run"] is True
        assert journal["source"]["commit"] == full, journal["source"]

        # A journal written before this fix holds the abbreviation verbatim. The resume guard
        # resolves the recorded side too, so an already-stranded publication opens rather than
        # needing a hand-edited journal.
        journal_path = publish._journal_path(root, journal["id"])
        stored = json.loads(journal_path.read_text(encoding="utf-8"))
        stored["source"]["commit"] = short
        journal_path.write_text(json.dumps(stored, indent=2), encoding="utf-8", newline="\n")

        with _planted_run(publish, root, pin, objects=objects, shas=shas, published_sha="c" * 40) as calls:
            resumed = publish.run(root, None, None, [], False, False, journal["id"])
        assert all(s["status"] == "green" for s in resumed["steps"]), resumed["steps"]
        assert resumed["baseline_sha_after"] == "c" * 40, resumed
        assert [name for name, _args in calls if name == "publish"], calls


def _plant_journal(publish, root: Path, source: dict, rows: list[str],
                   baseline_before: str, journal_id: str, *, red_at: int | None = None,
                   dry_run: bool = False, no_ci: bool = True, worktree_head: str | None = None,
                   green_steps: int | None = None) -> dict:
    """A journal file as a publication leaves one: `_new_journal`'s own construction with steps
    past the green limit (`green_steps`, else `red_at`, else none) pending, a `red_at` step red,
    `dry_run` and `no_ci` as the run's, and a `worktree` record whose `head` is `worktree_head`;
    a complete non-dry-run also records `baseline_sha_after`, `owner_confirmed_at` and
    `finished_at`. A case whose decision is what a later run reads from a journal plants it
    instead of paying a publication to produce it, a red step's materialized state (classify's
    worktree record, scrub's retained worktree) included; the tracer proves a publication writes
    this shape."""
    journal = publish._new_journal(source, list(rows), {rel: {"relpath": rel} for rel in rows},
                                   dry_run, no_ci, False, baseline_before, journal_id, None)
    if green_steps is not None:
        limit = green_steps
    elif red_at is not None:
        limit = red_at
    else:
        limit = len(journal["steps"])
    for index, step in enumerate(journal["steps"]):
        if red_at is not None and index == red_at:
            step.update(status="red", started_at=journal["started_at"],
                        finished_at=journal["started_at"], evidence="injected")
        elif index < limit:
            step.update(status="green", started_at=journal["started_at"],
                        finished_at=journal["started_at"], evidence="ok")
    complete = all(step["status"] == "green" for step in journal["steps"])
    journal["baseline_sha_after"] = journal["baseline_sha_before"] if complete and not dry_run else None
    journal["worktree"] = {"path": str(publish._journal_dir(root) / (journal_id + "-worktree")),
                           "branch": "publish/" + journal_id, "head": worktree_head, "committed": False}
    if complete and not dry_run:
        journal["owner_confirmed_at"] = journal["started_at"]
        journal["finished_at"] = journal["started_at"]
    path = publish._journal_path(root, journal_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    publish._write_json_atomic(path, journal)
    return journal


def _repeat_root(path: Path):
    rel, local, old = ".claude/tools/fixture.py", b"value = 'fixture'\n", b"value = 'old'\n"
    pin, source_commit = "b" * 40, "f" * 40
    root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
    objects = {f"{pin}:template/{rel}": old, f"{source_commit}:{rel}": local}
    return root, rel, pin, source_commit, objects


def test_repeat_publish_prints_already_published() -> None:
    publish = _load_publish()
    with _fixture() as path:
        root, rel, pin, source_commit, objects = _repeat_root(path)
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        first = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-planted")
        buffer = io.StringIO()
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}):
            with contextlib.redirect_stdout(buffer):
                second = publish.run(root, source, [rel], [], False, True, None)
        assert ("already published " + first["id"]) in buffer.getvalue(), buffer.getvalue()
        assert second["id"] == first["id"]
        journals = [entry.stem for entry in publish._journal_dir(root).glob("*.json")]
        assert journals == [first["id"]], journals


def test_open_only_opens_the_pr_before_the_land_and_the_merge_waits_for_it() -> None:
    rel = ".claude/tools/fixture.py"
    with _fixture() as path:
        remote, baseline_commit, root = _seed_commit_fixture(path, rel, b"value = 'old'\n", b"value = 'fixture'\n")
        commit = _branch_sha(root)
        # The project's own origin holds history without the source commit: the land has not happened.
        (path / "project").mkdir()
        project = _remote(path / "project")
        other = path / "project-work"
        _init_repo(other)
        _write(other / "README.md", b"project\n")
        _commit(other, "project main")
        _push_main(other, project)
        _git(root, "remote", "add", "origin", project.as_uri())
        _git(root, "fetch", "-q", "origin", "main")
        gh_env = _install_fake_gh(path)
        rows_path = _rows_file(path, [rel])
        dry = _cli_journal(_run_publish_cli(
            root, "--from-commit", commit, "--rows", str(rows_path), "--dry-run", "--no-ci", env=gh_env))
        opened = _cli_journal(_run_publish_cli(root, "--resume", dry["id"], "--open-only", env=gh_env))
        assert opened["pr_url"], "--open-only recorded no PR"
        assert opened["steps"][5]["status"] != "green", opened["steps"]
        assert _remote_main_sha(remote) == baseline_commit, "--open-only merged"
        refused = _run_publish_cli(root, "--resume", dry["id"], env=gh_env)
        output = (refused.stdout + refused.stderr).decode("utf-8", errors="replace")
        assert refused.returncode == 1 and "not on origin/main" in output, output
        assert _remote_main_sha(remote) == baseline_commit, "the merge preceded the land"
        _git(root, "push", "-q", "-f", "origin", "HEAD:refs/heads/main")
        done = _cli_journal(_run_publish_cli(root, "--resume", dry["id"], env=gh_env))
        assert all(step["status"] == "green" for step in done["steps"]), done["steps"]
        assert done["pr_url"] == opened["pr_url"]
        assert _remote_main_sha(remote) != baseline_commit


def test_open_only_is_a_resume_flag_and_excludes_dry_run() -> None:
    publish = _load_publish()
    for argv in (["--open-only", "--from-commit", "HEAD"], ["--resume", "x", "--open-only", "--dry-run"]):
        errors = io.StringIO()
        try:
            with contextlib.redirect_stderr(errors):
                publish.main(argv)
        except SystemExit as exc:
            assert exc.code == 2, (argv, exc.code)
            assert "unrecognized" not in errors.getvalue() and "--open-only" in errors.getvalue(), errors.getvalue()
        else:
            raise AssertionError(f"{argv} was accepted")


def test_repeat_incomplete_same_baseline_refuses_naming_resume() -> None:
    publish = _load_publish()
    with _fixture() as path:
        root, rel, pin, source_commit, objects = _repeat_root(path)
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        first = _plant_journal(publish, root, source, [rel], pin,
                               "20260101T000003Z-incomplete", red_at=5)
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}):
            try:
                publish.run(root, source, [rel], [], False, True, None)
            except publish.PublishError as exc:
                assert first["id"] in str(exc), str(exc)
                assert "--resume" in str(exc), str(exc)
            else:
                raise AssertionError("expected the repeat rule to refuse a same-baseline incomplete match")
        journals = [entry.stem for entry in publish._journal_dir(root).glob("*.json")]
        assert journals == [first["id"]], journals


def test_repeat_incomplete_older_baseline_records_supersedes() -> None:
    publish = _load_publish()
    with _fixture() as path:
        root, rel, pin, source_commit, objects = _repeat_root(path)
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        first = _plant_journal(publish, root, source, [rel], "0" * 40,
                               "20260101T000004Z-older-baseline", red_at=5)
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit},
                          published_sha="c" * 40):
            second = publish.run(root, source, [rel], [], False, True, None)
        assert second.get("supersedes") == first["id"], second
        abandoned = json.loads(publish._journal_path(root, first["id"]).read_text(encoding="utf-8"))
        assert abandoned.get("abandoned_at"), abandoned


def _planted_open_pr(publish, path: Path, existing: list[str]):
    """Call `_open_pr` against planted gh and git; returns (url, journal, journal_path, asked)."""
    rel, pin = ".claude/tools/fixture.py", "b" * 40
    root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
    worktree = path / "publish-worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    branch = "publish/crash-fixture"
    source = {"kind": "commit", "repo": str(root), "commit": "a" * 40}
    journal = publish._new_journal(source, [rel], {}, False, False, False, pin, "20260101T000000Z-crash", None)
    journal["worktree"] = {"path": str(worktree), "branch": branch, "head": None, "committed": True}
    journal_path = publish._journal_path(root, journal["id"])
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    def handler(args):
        if args[:2] == ["pr", "list"]:
            return 0, json.dumps([{"url": url, "state": "OPEN"} for url in existing]), ""
        if args[:2] == ["pr", "create"]:
            return 0, "https://example.invalid/pr/9", ""
        raise AssertionError("unexpected gh call: %r" % (args,))

    replies = {("rev-parse", "HEAD"): ("9" * 40).encode(),
               ("push", "-q", "-f", "origin", "HEAD:refs/heads/" + branch): b""}
    with _planted_gh(publish, handler) as asked, _planted_git(publish, replies=replies), \
            _stub(publish, _write_pr_body=lambda *_a, **_k: []):
        url = publish._open_pr(worktree, journal, journal_path, root, branch, journal["id"], {})
    return url, journal, journal_path, asked


def test_resume_finds_and_reuses_pr_after_crash_before_pr_url_written() -> None:
    publish = _load_publish()
    with _fixture() as path:
        # Simulate a crash between `gh pr create` returning and the journal write that records
        # `pr_url`: the journal holds no url, while the PR already exists server-side.
        url, journal, journal_path, asked = _planted_open_pr(publish, path / "arm-reuse", ["https://example.invalid/pr/7"])
        assert url == "https://example.invalid/pr/7", "resume did not reuse the existing PR"
        assert not [args for args in asked if args[:2] == ["pr", "create"]], asked
        assert journal["pr_url"] == url, journal
        saved = json.loads(journal_path.read_text(encoding="utf-8"))
        assert saved["pr_url"] == url, saved

        created_url, _journal, _path, asked = _planted_open_pr(publish, path / "arm-create", [])
        assert created_url == "https://example.invalid/pr/9", created_url
        creates = [args for args in asked if args[:2] == ["pr", "create"]]
        assert len(creates) == 1 and "--head" in creates[0], creates


def test_gh_pr_merge_then_fail_marks_step_red_then_resume_completes() -> None:
    rel = ".claude/tools/fixture.py"
    local, old, pin, source_commit = b"value = 'fixture'\n", b"value = 'old'\n", "b" * 40, "f" * 40
    head, merged_sha = "9" * 40, "e" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-mergefail",
                                 red_at=5, no_ci=True)
        journal_path = publish._journal_path(root, journal["id"])
        journal["steps"][5].update(status="pending", started_at=None, finished_at=None, evidence="")
        publish._write_json_atomic(journal_path, journal)
        wip_worktree = Path(journal["worktree"]["path"])
        wip_worktree.mkdir(parents=True, exist_ok=True)
        state = {"merged": False, "merges": 0}

        def handler(args):
            if args[:2] == ["pr", "view"]:
                return 0, json.dumps({"state": "MERGED" if state["merged"] else "OPEN",
                                      "mergeCommit": {"oid": merged_sha} if state["merged"] else None}), ""
            if args[:2] == ["pr", "checks"] and "--required" in args:
                return _gh_checks_result("green")
            if args[:2] == ["pr", "checks"] and args[-1] == "name,state,link":
                return 0, json.dumps([{"name": "root", "state": "SUCCESS", "link": RUN_URL + "/job/1"}]), ""
            if args[:2] == ["pr", "merge"]:
                state["merges"] += 1
                state["merged"] = True
                return 1, "", "fake gh: injected post-merge failure"
            raise AssertionError("unexpected gh call: %r" % (args,))

        def open_pr(_worktree, jam, jpath, _root, _branch, _jid, _profile):
            jam["pr_url"] = PR_URL
            jam["worktree"]["head"] = head
            jam["worktree"]["committed"] = True
            publish._write_json_atomic(jpath, jam)
            return PR_URL

        replies = {("fetch", "origin", "main"): b"", ("rev-parse", "origin/main"): pin.encode()}
        with _planted_gh(publish, handler), _planted_git(publish, replies=replies), \
                _fake_clock(publish), _stub(publish, _open_pr=open_pr, _landing_refusal=lambda _s: None):
            try:
                publish._step(journal, journal_path, 5, lambda: publish._publish(
                    wip_worktree, journal, journal_path, root, True, "publish/" + journal["id"],
                    journal["id"], {}))
            except publish.PublishError:
                pass
            else:
                raise AssertionError("expected step 6 to fail after a successful server-side merge")
        saved = json.loads(journal_path.read_text(encoding="utf-8"))
        assert saved["steps"][5]["status"] == "red", saved["steps"]
        assert state["merges"] == 1, state

        real_publish = publish._publish
        with _planted_run(publish, root, pin, objects={}, shas={source_commit: source_commit},
                          overrides={"_publish": real_publish}) as calls:
            with _planted_gh(publish, handler), _planted_git(
                    publish, replies={**replies, ("rev-parse", "HEAD"): head.encode()},
                    shas={source_commit: source_commit}), \
                    _fake_clock(publish), _stub(publish, _open_pr=open_pr, _landing_refusal=lambda _s: None):
                resumed = publish.run(root, None, None, [], False, False, journal["id"])
        assert all(s["status"] == "green" for s in resumed["steps"]), resumed["steps"]
        assert resumed["baseline_sha_after"] == merged_sha, resumed["baseline_sha_after"]
        assert state["merges"] == 1, "resume merged an already-merged PR again"
        assert resumed["steps"][5]["evidence"].startswith("pr "), resumed["steps"][5]


PR_URL = "https://example.invalid/pr/1"
RUN_URL = "https://example.invalid/actions/runs/77"


def _gh_checks_result(state):
    """`(code, stdout, stderr)` for one `gh pr checks --required --json name,state,bucket` poll answer."""
    if state == "unregistered":
        return 1, "", "no checks reported on the 'publish/six-fixture' branch"
    if state == "unreadable":
        return 1, "", 'Post "https://api.github.com/graphql": read tcp: connection timed out'
    bucket, name = {"green": ("pass", "SUCCESS"), "red": ("fail", "FAILURE"),
                    "pending": ("pending", "PENDING")}[state]
    return (1 if state == "red" else 0), json.dumps(
        [{"name": "root", "state": name, "bucket": bucket}]), ""


def _wait_checks(publish, states):
    """Call `_wait_for_checks` over planted poll answers; the last answer repeats once the list runs out."""
    queue = list(states)

    def handler(args):
        assert args[:2] == ["pr", "checks"] and "--required" in args, args
        return _gh_checks_result(queue.pop(0) if len(queue) > 1 else states[-1])

    with _fake_clock(publish) as clock, _planted_gh(publish, handler) as asked:
        result = publish._wait_for_checks(Path("wt"), PR_URL)
    return result, asked, clock


@contextlib.contextmanager
def _planted_step_six(publish, path: Path, *, gh, replies=None, no_ci=False, baseline_before="b" * 40,
                      pr_url=PR_URL):
    """Start at step 6 with planted git, gh and clock; yields `(journal, journal_path, asked, run)` where
    `run()` executes step 5 through `_step`."""
    root = path / "consumer"
    root.mkdir(parents=True, exist_ok=True)
    worktree = path / "publish-worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    source = {"kind": "commit", "repo": str(root), "commit": "a" * 40}
    journal = publish._new_journal(source, [".claude/tools/fixture.py"], {}, False, no_ci, False,
                                   baseline_before, "six-fixture", None)
    journal_path = publish._journal_path(root, journal["id"])
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    def run() -> None:
        publish._step(journal, journal_path, 5, lambda: publish._publish(
            worktree, journal, journal_path, root, no_ci, "publish/" + journal["id"], journal["id"], {}))

    with contextlib.ExitStack() as stack:
        stack.enter_context(_fake_clock(publish))
        asked = stack.enter_context(_planted_gh(publish, gh))
        stack.enter_context(_planted_git(publish, replies=replies or {}))
        stack.enter_context(_stub(publish, _open_pr=lambda *_a, **_k: pr_url,
                                  _landing_refusal=lambda _source: None))
        yield journal, journal_path, asked, run


def test_ci_checks_not_yet_registered_are_waited_for() -> None:
    publish = _load_publish()
    result, asked, clock = _wait_checks(publish, ["unregistered", "unregistered", "green"])
    assert result == (True, ""), result
    assert len(asked) == 3, asked
    assert clock.sleeps, "the poll never waited between answers"


def test_pending_checks_are_polled_until_green() -> None:
    publish = _load_publish()
    result, asked, clock = _wait_checks(publish, ["pending", "pending", "green"])
    assert result == (True, ""), result
    assert len(asked) == 3, asked
    assert clock.sleeps, "the poll never waited between answers"


def test_unreadable_poll_answers_are_polled_again() -> None:
    publish = _load_publish()
    result, asked, _clock = _wait_checks(publish, ["unreadable", "unreadable", "green"])
    assert result == (True, ""), result
    assert len(asked) == 3, asked


def test_unreadable_poll_answers_fail_step_six_after_the_wait() -> None:
    publish = _load_publish()
    with _fake_clock(publish) as clock, _planted_gh(publish, lambda args: _gh_checks_result("unreadable")) as asked:
        try:
            publish._wait_for_checks(Path("wt"), PR_URL)
        except publish.PublishError as exc:
            assert PR_URL in str(exc), exc
        else:
            raise AssertionError("expected step 6 to fail when no poll answer is readable")
    assert len(asked) > 1, asked
    assert clock.now >= publish.CHECKS_REGISTER_WAIT_S, clock.now


def test_ci_red_checks_record_the_ci_run_url() -> None:
    publish = _load_publish()

    def handler(args):
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"state": "OPEN", "mergeCommit": None}), ""
        if args[:2] == ["pr", "checks"] and "--required" in args:
            return _gh_checks_result("red")
        if args[:2] == ["pr", "checks"] and args[-1] == "name,state,link":
            return 1, json.dumps([{"name": "root", "state": "FAILURE", "link": RUN_URL + "/job/1"}]), ""
        raise AssertionError("unexpected gh call: %r" % (args,))

    with _fixture() as path, _planted_step_six(publish, path, gh=handler) as (journal, journal_path, _asked, run):
        try:
            run()
        except publish.PublishError:
            pass
        else:
            raise AssertionError("red checks must stop step 6")
        saved = json.loads(journal_path.read_text(encoding="utf-8"))
    assert saved["steps"][5]["status"] == "red", saved["steps"]
    assert saved["ci_run_url"] == RUN_URL, saved["ci_run_url"]


def test_ci_checks_that_never_register_fail_step_six_after_the_wait() -> None:
    publish = _load_publish()
    with _fake_clock(publish) as clock, \
            _planted_gh(publish, lambda args: _gh_checks_result("unregistered")) as asked:
        try:
            publish._wait_for_checks(Path("wt"), PR_URL)
        except publish.PublishError as exc:
            assert PR_URL in str(exc), exc
        else:
            raise AssertionError("expected step 6 to fail when checks never register")
    assert len(asked) > 1, asked
    assert clock.now >= publish.CHECKS_REGISTER_WAIT_S, clock.now


def test_a_red_non_required_lane_does_not_refuse_the_merge() -> None:
    # PR #128: the required `root` check passed while five Linux lanes went red. The poll asks `--required`,
    # so a red non-required lane never reaches the verdict; the required check's green one merges.
    publish = _load_publish()
    merged_sha = "e" * 40
    state = {"merged": False}

    def handler(args):
        if args[:2] == ["pr", "view"]:
            if not state["merged"]:
                return 0, json.dumps({"state": "OPEN", "mergeCommit": None}), ""
            return 0, json.dumps({"state": "MERGED", "mergeCommit": {"oid": merged_sha}}), ""
        if args[:2] == ["pr", "checks"] and "--required" in args:
            return _gh_checks_result("green")
        if args[:2] == ["pr", "checks"] and args[-1] == "name,state,link":
            return 0, json.dumps([{"name": "root", "state": "SUCCESS", "link": RUN_URL + "/job/1"}]), ""
        if args[:2] == ["pr", "merge"]:
            state["merged"] = True
            return 0, "", ""
        raise AssertionError("unexpected gh call: %r" % (args,))

    replies = {("fetch", "origin", "main"): b"", ("rev-parse", "origin/main"): b"b" * 40}
    with _fixture() as path, \
            _planted_step_six(publish, path, gh=handler, replies=replies) as (journal, _path, asked, run):
        run()
    assert journal["steps"][5]["status"] == "green", journal["steps"]
    assert journal["baseline_sha_after"] == merged_sha != journal["baseline_sha_before"]
    checks = [args for args in asked if args[:2] == ["pr", "checks"] and "--required" in args]
    assert checks and all("--required" in args for args in checks), asked


def test_a_red_required_check_still_refuses_the_merge() -> None:
    publish = _load_publish()

    def handler(args):
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"state": "OPEN", "mergeCommit": None}), ""
        if args[:2] == ["pr", "checks"] and "--required" in args:
            return _gh_checks_result("red")
        if args[:2] == ["pr", "merge"]:
            raise AssertionError("a red required check must not reach the merge")
        if args[:2] == ["pr", "checks"] and args[-1] == "name,state,link":
            return 1, json.dumps([{"name": "root", "state": "FAILURE", "link": RUN_URL + "/job/1"}]), ""
        raise AssertionError("unexpected gh call: %r" % (args,))

    with _fixture() as path, _planted_step_six(publish, path, gh=handler) as (journal, _path, _asked, run):
        try:
            run()
        except publish.PublishError as exc:
            assert "root" in str(exc), exc
        else:
            raise AssertionError("a red required check must stop step 6")
    assert journal["steps"][5]["status"] == "red", journal["steps"]
    assert journal["baseline_sha_after"] is None


def test_baseline_moved_before_merge_marks_step_red_and_fresh_publish_supersedes() -> None:
    publish = _load_publish()
    rel = ".claude/tools/fixture.py"
    base_sha, pin, moved_pin, source_sha = "a" * 40, "b" * 40, "d" * 40, "f" * 40
    local = b"value = 'fixture'\n"
    old = b"value = 'old'\n"

    def handler(args):
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"state": "OPEN", "mergeCommit": None}), ""
        if args[:2] == ["pr", "checks"] and "--required" in args:
            return _gh_checks_result("green")
        if args[:2] == ["pr", "checks"] and args[-1] == "name,state,link":
            return 0, json.dumps([{"name": "root", "state": "SUCCESS", "link": RUN_URL + "/job/1"}]), ""
        if args[:2] == ["pr", "merge"]:
            raise AssertionError("a moved baseline must not reach the merge")
        raise AssertionError("unexpected gh call: %r" % (args,))

    replies = {("fetch", "origin", "main"): b"", ("rev-parse", "origin/main"): moved_pin.encode()}
    with _fixture() as path, \
            _planted_step_six(publish, path, gh=handler, replies=replies, baseline_before=pin) as (
                    journal, _journal_path, _asked, run):
        try:
            run()
        except publish.PublishError as exc:
            assert "baseline moved" in str(exc), str(exc)
        else:
            raise AssertionError("expected step 6 to detect the moved baseline")
        assert journal["steps"][5]["status"] == "red", journal["steps"]
        assert journal["baseline_sha_after"] is None

    with _fixture() as path:
        root = _write_consumer_root(
            path,
            _planted_lock_doc(pin, {rel: {"status": "tracked", "layer": "pure",
                                          "judged": {"sha": _sha(local), "verdict": "push"}}}),
            files={rel: local})
        first = _plant_journal(publish, root, {"kind": "commit", "repo": str(root), "commit": source_sha},
                               [rel], pin, "20260101T000000Z-moved", red_at=5)
        first_id = first["id"]
        objects = {f"{pin}:template/{rel}": old, f"{moved_pin}:template/{rel}": old,
                   f"{source_sha}:{rel}": local}
        with _planted_run(publish, root, moved_pin, objects=objects, shas={source_sha: source_sha},
                          published_sha="c" * 40) as _calls:
            second = publish.run(root, {"kind": "commit", "repo": str(root), "commit": source_sha},
                                 [rel], [], False, True, None)
        assert second.get("supersedes") == first_id, second
        assert all(s["status"] == "green" for s in second["steps"]), second["steps"]
        abandoned = json.loads(publish._journal_path(root, first_id).read_text(encoding="utf-8"))
        assert abandoned.get("abandoned_at"), abandoned


def _shipped_root(path: Path, *, rel: str = ".claude/tools/fixture.py",
                  local: bytes = b"value = 'fixture'\n", lock_pin: str = "b" * 40,
                  extra_files=None, extra_lock=None, substitutions=None) -> Path:
    """A consumer root with one `push`-judged row and the adaptation contract pair."""
    files = {rel: local, **(extra_files or {})}
    lock_files = {
        rel: {"status": "tracked", "layer": "pure", "hash": _sha(local),
              "judged": {"sha": _sha(local), "verdict": "push", "at": "2026-01-01T00:00:00Z"}},
        ".claude/skills/project_subsystems/adaptation.json": {"status": "local", "layer": "pure", "judged": None},
        ".claude/skills/project_subsystems/SKILL.md": {"status": "local", "layer": "pure", "judged": None},
        **(extra_lock or {}),
    }
    return _write_consumer_root(path, _planted_lock_doc(lock_pin, lock_files, substitutions=substitutions),
                                files=files)


def _planted_collect_check(publish, root: Path, rel: str, *, source_commit: str, rows: dict,
                           at=None, objects=None, over_upstream=(), pin="b" * 40,
                           root_rows=None) -> str:
    """Run `_collect` + `_read_check_states` over planted baseline facts; returns the evidence string."""
    lock = publish.sync.load_lock(root)
    source = {"kind": "commit", "repo": str(root), "commit": source_commit}
    with _planted_source(publish, rows, sha=pin, at=at, root_rows=root_rows), \
            _planted_blob_reader(publish, objects or {}), \
            _gitless_catalog(publish), \
            _planted_git(publish, objects=objects or {}, defaults={"log": b"", "ls-tree": b""}):
        records = publish._collect(root, source, [rel], lock, None, pin)
        return publish._read_check_states(root, lock, source, records, Path(root), pin, list(over_upstream))


def test_publish_reads_the_check_state_of_the_rows_it_ships() -> None:
    """Step 1's evidence names each shipped row's check state, so a publish is never blind to the baseline."""
    rel = ".claude/tools/fixture.py"
    local, old = b"value = 'fixture'\n", b"value = 'old'\n"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin)
        objects = {f"{pin}:template/{rel}": old, f"{source_commit}:{rel}": local}
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}):
            journal = publish.run(root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                                  [rel], [], True, True, None)
        evidence = _field(journal, "steps")[0]["evidence"]
        assert "local-modified" in evidence and rel in evidence, evidence


def test_publish_refuses_a_shipped_row_the_baseline_moved_since_its_base() -> None:
    """A row whose upstream copy changed since its base (another consumer published it) would be overwritten, losing
    that consumer's change for every lane that pins the baseline: step 1 refuses, names the state and both ways out,
    and writes no decline."""
    rel = ".claude/tools/fixture.py"
    local, old, theirs = b"value = 'fixture'\n", b"value = 'old'\n", b"value = 'theirs'\n"
    base_pin, pin, source_commit = "0" * 40, "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=base_pin)
        objects = {f"{pin}:template/{rel}": theirs, f"{base_pin}:template/{rel}": old,
                   f"{source_commit}:{rel}": local}
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}):
            try:
                publish.run(root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                            [rel], [], True, True, None)
            except publish.PublishError as exc:
                text = str(exc)
            else:
                raise AssertionError("a publish over a moved upstream row must refuse")
        assert rel in text and "diverged" in text and "`pull`" in text and "--over-upstream " + rel in text, text
        journals = list((root / ".claude" / ".cache" / "baseline-publish").glob("*.json"))
        assert json.loads(journals[0].read_text(encoding="utf-8"))["steps"][0]["status"] == "red"
        lock = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert "declined" not in lock["files"][rel], lock["files"][rel]


def test_publish_refuses_a_shipped_row_whose_bound_proof_stays_behind() -> None:
    """The baseline's older copy of a bound proof would run against the newer row: step 1 names the proof; once the
    baseline's copy matches the source's, step 1 passes."""
    rel, proof = ".claude/tools/fixture.py", ".claude/tests/test_fixture.py"
    local, old = b"value = 'fixture'\n", b"value = 'old'\n"
    new_proof = b"import fixture  # fixture.py\nassert True\n"
    old_proof = b"import fixture  # fixture.py\nassert False\n"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin, extra_files={proof: new_proof},
                             extra_lock={proof: {"status": "tracked", "layer": "pure", "judged": None}})
        objects = {f"{pin}:template/{rel}": old, f"{source_commit}:{rel}": local,
                   f"{source_commit}:{proof}": new_proof}
        rows = {rel: old, proof: old_proof}
        try:
            _planted_collect_check(publish, root, rel, source_commit=source_commit, rows=rows,
                                   objects=objects, pin=pin)
        except publish.PublishError as exc:
            assert proof in str(exc), exc
        else:
            raise AssertionError("a publish that leaves a differing bound proof behind must refuse")
        rows[proof] = new_proof
        assert "local-modified" in _planted_collect_check(
            publish, root, rel, source_commit=source_commit, rows=rows, objects=objects, pin=pin)


def test_a_forked_bound_proof_left_behind_passes_step_one() -> None:
    """A forked proof records a deliberate divergence and cannot travel by `judge --verdict push` without overwriting
    the baseline's copy, so step 1 leaves it to the battery, which runs the baseline's copy against the shipped rows."""
    rel, proof = ".claude/tools/fixture.py", ".claude/tests/test_fixture.py"
    local, old = b"value = 'fixture'\n", b"value = 'old'\n"
    ours = b"import fixture  # fixture.py\nassert True  # ours\n"
    theirs = b"import fixture  # fixture.py\nassert True  # theirs\n"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=pin, extra_files={proof: ours},
                             extra_lock={proof: {"status": "forked", "layer": "pure", "judged": None}})
        objects = {f"{pin}:template/{rel}": old, f"{pin}:template/{proof}": theirs,
                   f"{source_commit}:{rel}": local, f"{source_commit}:{proof}": ours}
        evidence = _planted_collect_check(publish, root, rel, source_commit=source_commit,
                                          rows={rel: old, proof: theirs}, objects=objects, pin=pin)
        assert "local-modified" in evidence, evidence


def test_a_decline_is_recorded_where_a_later_publish_reads_it_and_holds_for_that_upstream_only() -> None:
    rel = ".claude/tools/fixture.py"
    local, old, theirs, again = (b"value = 'fixture'\n", b"value = 'old'\n",
                                 b"value = 'theirs'\n", b"value = 'theirs, again'\n")
    base_pin, pin, source_commit = "0" * 40, "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=base_pin)
        objects = {f"{base_pin}:template/{rel}": old, f"{source_commit}:{rel}": local}
        declined = _planted_collect_check(publish, root, rel, source_commit=source_commit,
                                          rows={rel: theirs}, at={base_pin: {rel: old}}, objects=objects,
                                          over_upstream=[rel], pin=pin)
        assert "diverged" in declined, declined
        lock = publish.sync.load_lock(root)
        entry = lock["files"][rel]["declined"]
        assert entry["upstream"] and entry["at"], entry
        assert "diverged" in _planted_collect_check(
            publish, root, rel, source_commit=source_commit, rows={rel: theirs},
            at={base_pin: {rel: old}}, objects=objects, pin=pin)
        try:
            _planted_collect_check(publish, root, rel, source_commit=source_commit, rows={rel: again},
                                   at={base_pin: {rel: old}}, objects=objects, pin=pin)
        except publish.PublishError as exc:
            assert "diverged" in str(exc) and rel in str(exc), exc
        else:
            raise AssertionError("a decline of one upstream copy must not cover a later one")


def test_a_publish_that_reaches_upstream_clears_the_decline() -> None:
    rel = ".claude/tools/fixture.py"
    local, old, theirs = b"value = 'fixture'\n", b"value = 'old'\n", b"value = 'theirs'\n"
    base_pin, pin, source_commit, after = "0" * 40, "b" * 40, "f" * 40, "c" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _shipped_root(path, rel=rel, local=local, lock_pin=base_pin)
        objects = {f"{base_pin}:template/{rel}": old, f"{pin}:template/{rel}": theirs,
                   f"{source_commit}:{rel}": local, f"{after}:template/{rel}": theirs}
        _planted_collect_check(publish, root, rel, source_commit=source_commit, rows={rel: theirs},
                               at={base_pin: {rel: old}}, objects=objects, over_upstream=[rel], pin=pin)
        assert "declined" in publish.sync.load_lock(root)["files"][rel]
        records = [{"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                    "kind": "lock", "op": "A"}]
        with _planted_git(publish, objects=objects, defaults={"log": b"", "ls-tree": b""},
                          replies={("diff", "--name-only", base_pin, after, "--", "template/"):
                                   ("template/" + rel + "\n").encode()}):
            publish._update_lock(root, records, Path(root), after, {"kind": "commit"})
        lock = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert "declined" not in lock["files"][rel], lock["files"][rel]
        assert lock["synced_commit"] == after, lock


def _registered_worktrees(root: Path) -> set[str]:
    listed = _git(root / ".claude" / ".cache" / "baseline-repo", "worktree", "list", "--porcelain").decode()
    return {Path(line[len("worktree "):]).name for line in listed.splitlines() if line.startswith("worktree ")}


def test_a_finished_publish_removes_its_worktree_and_a_dry_run_keeps_it() -> None:
    rel = ".claude/tools/fixture.py"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {rel: {"status": "tracked", "layer": "pure"}}))

        def run(dry_run: bool):
            worktree = path / ("worktree-dry" if dry_run else "worktree-done")
            worktree.mkdir(parents=True, exist_ok=True)
            journal_id = "dry-fixture" if dry_run else "done-fixture"
            source = {"kind": "commit", "repo": str(root), "commit": source_commit}
            journal = publish._new_journal(source, [rel], {}, dry_run, True, False, pin, journal_id, None)
            journal["worktree"] = {"path": str(worktree), "branch": "publish/" + journal_id,
                                   "head": None, "committed": False}
            records = [{"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                        "kind": "lock", "op": "A"}]
            lock = {"substitutions": {}, "files": {rel: {"layer": "pure"}}}
            with _planted_run(publish, root, pin, objects={}, shas={}, published_sha="c" * 40) as calls:
                publish._steps_from_index(journal, publish._journal_path(root, journal_id), root, lock, source,
                                          records, worktree, "publish/" + journal_id, Path(root), pin, [],
                                          True, False, dry_run, 2)
            return worktree, calls

        dry_tree, dry_calls = run(True)
        assert not [name for name, _args in dry_calls if name == "release"], dry_calls
        assert dry_tree.exists(), "a dry run removed its worktree"
        done_tree, done_calls = run(False)
        released = [args for name, args in done_calls if name == "release"]
        assert released and released[0][1] == done_tree and released[0][2] == "publish/done-fixture", released
        assert all(name in [n for n, _ in done_calls] for name in ("materialize", "publish", "update_lock", "check"))


def test_sweep_removes_terminal_and_journalless_worktrees_and_keeps_a_live_one() -> None:
    rel = ".claude/tools/fixture.py"
    with _fixture() as path:
        remote, baseline_commit, root = _seed_commit_fixture(path, rel, b"value = 'old'\n", b"value = 'fixture'\n")
        publish = _load_publish()
        cache = root / ".claude" / ".cache" / "baseline-repo"
        _git(root.parent, "clone", "--no-checkout", "-q", str(remote.as_uri()), str(cache))
        journals = root / ".claude" / ".cache" / "baseline-publish"
        names = ("20260101T000000Z-aaaaaaaa", "20260101T000001Z-bbbbbbbb", "20260101T000002Z-cccccccc",
                 "20260101T000003Z-dddddddd")
        planted = {}
        for name in names:
            worktree = journals / (name + "-worktree")
            _git(cache, "worktree", "add", "-q", "-b", "publish/" + name, str(worktree), baseline_commit)
            planted[name] = worktree
        done_id, abandoned_id, _missing_id, live_id = names
        done = {"id": done_id, "steps": [{"status": "green"}] * 8}
        abandoned = {"id": abandoned_id, "abandoned_at": "2026-01-02T00:00:00Z",
                     "steps": [{"status": "red"}] * 8}
        live = {"id": live_id, "steps": [{"status": "pending"}] * 8}
        for record in (done, abandoned, live):
            publish._write_json_atomic(journals / (record["id"] + ".json"), record)
        removed = publish.sweep_worktrees(root)
        expected_removed = {done_id, abandoned_id, names[2]}
        assert sorted(removed) == sorted(name + "-worktree" for name in expected_removed), removed
        assert not any(planted[name].exists() for name in expected_removed)
        assert not (_registered_worktrees(root) & {name + "-worktree" for name in expected_removed})
        assert planted[live_id].exists(), "a live journal's worktree was swept"
        assert publish.sweep_worktrees(root) == []


def test_abandon_releases_the_worktree_and_resume_refuses_the_journal() -> None:
    rel = ".claude/tools/fixture.py"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-abandon")
        worktree = Path(journal["worktree"]["path"])
        worktree.mkdir(parents=True, exist_ok=True)
        with _planted_run(publish, root, pin) as calls:
            publish.abandon(root, journal["id"])
        released = [args for name, args in calls if name == "release"]
        assert released and released[0][1] == worktree and released[0][2] == "publish/" + journal["id"], released
        record = json.loads(publish._journal_path(root, journal["id"]).read_text(encoding="utf-8"))
        assert record["abandoned_at"], record
        try:
            publish.run(root, None, None, [], False, False, journal["id"])
        except publish.PublishError as exc:
            assert journal["id"] in str(exc), str(exc)
        else:
            raise AssertionError("resume took an abandoned journal")


def test_abandon_closes_the_journals_open_pr_and_leaves_a_closed_one() -> None:
    """An abandoned publication is never resumed, so its open PR would read as live work to the next session."""
    rel = ".claude/tools/fixture.py"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        for state, closes in (("OPEN", True), ("MERGED", False)):
            journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-pr-" + state.lower())
            journal["pr_url"] = "https://example.invalid/org/baseline/pull/7"
            publish._write_json_atomic(publish._journal_path(root, journal["id"]), journal)
            with _planted_run(publish, root, pin), \
                    _planted_gh(publish, lambda args, state=state: (0, state + "\n", "") if args[:2] == ["pr", "view"]
                                else (0, "", "")) as asked:
                publish.abandon(root, journal["id"])
            closed = [a for a in asked if a[:2] == ["pr", "close"]]
            assert (closed and closed[0][2] == journal["pr_url"]) if closes else not closed, (state, asked)
            record = json.loads(publish._journal_path(root, journal["id"]).read_text(encoding="utf-8"))
            assert record["abandoned_at"], record
        bare = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-no-pr")
        with _planted_run(publish, root, pin), _planted_gh(publish, lambda args: (0, "", "")) as asked:
            publish.abandon(root, bare["id"])
        assert asked == [], asked


def test_cli_abandon_marks_the_journal_and_removes_its_worktree() -> None:
    rel = ".claude/tools/fixture.py"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        journal = _plant_journal(publish, root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                                 [rel], pin, "20260101T000000Z-cli-abandon")
        worktree = Path(journal["worktree"]["path"])
        worktree.mkdir(parents=True, exist_ok=True)
        result = _run_publish_cli(root, "--abandon", journal["id"])
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        assert result.returncode == 0 and ("abandoned " + journal["id"]) in output, output
        assert not worktree.exists(), "the CLI abandon left the worktree in place"
        record = json.loads(publish._journal_path(root, journal["id"]).read_text(encoding="utf-8"))
        assert record.get("abandoned_at"), record


def test_cli_sweep_removes_terminal_journalless_worktrees() -> None:
    rel = ".claude/tools/fixture.py"
    pin, source_commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        journals = publish._journal_dir(root)
        terminal_id, live_id = "20260101T000000Z-terminal", "20260101T000001Z-live"
        terminal = journals / (terminal_id + "-worktree")
        live = journals / (live_id + "-worktree")
        for tree in (terminal, live):
            tree.mkdir(parents=True, exist_ok=True)
        publish._write_json_atomic(journals / (terminal_id + ".json"),
                                   {"id": terminal_id, "steps": [{"status": "green"}] * 8})
        publish._write_json_atomic(journals / (live_id + ".json"),
                                   {"id": live_id, "steps": [{"status": "pending"}] * 8})
        result = _run_publish_cli(root, "--sweep")
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        assert result.returncode == 0 and "swept 1 worktree(s)" in output, output
        assert not terminal.exists(), "the CLI sweep left a terminal worktree"
        assert live.exists(), "the CLI sweep removed a live journal's worktree"


def test_an_abandoned_journal_never_blocks_a_fresh_publication() -> None:
    # `publish --abandon` ends a journal for good; a fresh publish of the same inputs must start its own
    # journal, not be sent back to `--resume` the abandoned one (which resume refuses).
    publish = _load_publish()
    with _fixture() as path:
        root, rel, pin, source_commit, objects = _repeat_root(path)
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        first = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-planted")
        first["abandoned_at"] = "2026-01-02T00:00:00Z"
        publish._write_json_atomic(publish._journal_path(root, first["id"]), first)
        with _planted_run(publish, root, pin, objects=objects, shas={source_commit: source_commit}):
            again = publish.run(root, source, [rel], [], True, True, None)
        assert again["id"] != first["id"], again["id"]
        assert all(step["status"] == "green" for step in again["steps"][:5]), again["steps"]


def test_resume_redoes_steps_after_deleted_worktree() -> None:
    rel = ".claude/tools/fixture.py"
    pin, source_commit, head = "b" * 40, "f" * 40, "9" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        source = {"kind": "commit", "repo": str(root), "commit": source_commit}
        journal = _plant_journal(publish, root, source, [rel], pin, "20260101T000000Z-deleted",
                                 dry_run=True, green_steps=5, worktree_head=head)
        worktree = Path(journal["worktree"]["path"])
        assert not worktree.exists()
        with _planted_run(publish, root, pin, objects={}, shas={source_commit: source_commit},
                          published_sha="c" * 40):
            resumed = publish.run(root, None, None, [], False, False, journal["id"])
        assert all(s["status"] == "green" for s in resumed["steps"]), resumed["steps"]
        assert not Path(resumed["worktree"]["path"]).exists()
        for index in (2, 3, 4):
            kept = resumed["steps"][index].get("attempts", [])
            assert len(kept) == 1 and kept[0]["status"] == "green", (index, resumed["steps"][index])


def test_step_keeps_the_red_attempt_when_it_reruns_green() -> None:
    publish = _load_publish()
    with _fixture() as path:
        journal_path = path / "journal.json"
        journal = {"steps": [{"name": "s", "status": "pending", "started_at": None,
                              "finished_at": None, "evidence": ""}]}

        def boom() -> None:
            raise RuntimeError("red evidence")

        try:
            publish._step(journal, journal_path, 0, boom)
        except RuntimeError:
            pass
        item = journal["steps"][0]
        assert "attempts" not in item, item
        first_start = item["started_at"]
        publish._step(journal, journal_path, 0, lambda: None)
        item = journal["steps"][0]
        assert item["status"] == "green", item
        assert len(item["attempts"]) == 1, item
        attempt = item["attempts"][0]
        assert attempt["status"] == "red" and attempt["evidence"] == "red evidence", attempt
        assert attempt["started_at"] == first_start and attempt["finished_at"], attempt
        saved = json.loads(journal_path.read_text(encoding="utf-8"))
        assert len(saved["steps"][0]["attempts"]) == 1, saved


def test_corrupt_journal_resume_exits_nonzero() -> None:
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        _seed_project_subsystems(root)
        _write(root / ".claude" / "baseline.lock.json", b'{"schema": 2, "files": {}}\n')
        journal_dir = root / ".claude" / ".cache" / "baseline-publish"
        journal_dir.mkdir(parents=True, exist_ok=True)
        (journal_dir / "20260101T000000Z-deadbeef.json").write_bytes(b"{not json")
        result = subprocess.run(
            [sys.executable, str(PUBLISH), "--root", str(root),
             "--resume", "20260101T000000Z-deadbeef"],
            cwd=root, env=_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        assert result.returncode == 1, output
        assert "unreadable" in output.lower(), output


def test_from_worktree_refuses_dirty_foreign_sibling_and_nested() -> None:
    publish = _load_publish()
    with _fixture() as path:
        root = path / "consumer"
        worktrees = root / ".claude" / ".cache" / "baseline-worktrees"
        cache = root / ".claude" / ".cache" / "baseline-repo"
        pinned = "b" * 40

        def porcelain(*paths):
            return "".join("worktree %s\n" % item.resolve() for item in paths).encode()

        def check(worktree: Path, error: str, replies: dict | None = None) -> None:
            with _planted_git(publish, replies=replies or {}):
                try:
                    publish._validate_worktree_source(root, cache, worktree, pinned)
                except publish.PublishError as exc:
                    assert error in str(exc), str(exc)
                else:
                    raise AssertionError("expected %s to be refused" % worktree)

        # dirty: an uncommitted change in the worktree
        dirty = worktrees / "s5-dirty"
        dirty.mkdir(parents=True, exist_ok=True)
        check(dirty, "uncommitted", {("worktree", "list", "--porcelain"): porcelain(dirty),
                                     ("status", "--porcelain"): b" M template/x.py\n"})

        # foreign: a plain clone, never registered as a worktree of the cache clone
        foreign = path / "foreign-checkout"
        foreign.mkdir(parents=True, exist_ok=True)
        check(foreign, "must be under")

        # sibling-prefix path: `baseline-worktrees-x/` is not `baseline-worktrees/`
        sibling = root / ".claude" / ".cache" / "baseline-worktrees-x" / "s5-sibling"
        sibling.mkdir(parents=True, exist_ok=True)
        check(sibling, "must be under")

        # nested inside another worktree
        outer = worktrees / "s5-outer"
        nested = outer / ".claude" / ".cache" / "baseline-worktrees" / "s5-inner"
        nested.mkdir(parents=True, exist_ok=True)
        check(nested, "nested", {("worktree", "list", "--porcelain"): porcelain(outer, nested)})


def test_a_behind_author_worktree_absorbs_the_pinned_baseline() -> None:
    """A worktree whose HEAD is an ancestor of the freshly resolved pin absorbs it and has nothing to publish."""
    with _fixture() as path:
        remote, baseline_commit = _seed_bare_baseline(path)
        root = _seed_worktree_root(path, remote, baseline_commit)
        cache, behind_wt, pinned = _make_author_worktree(path, root, remote, "s5-behind")
        advance = path / "advance-clone"
        _git(path, "clone", "-q", str(remote), str(advance))
        _write(advance / "template" / ".claude" / "tools" / "advance.py", b"x = 1\n")
        _git(advance, "config", "user.email", "x@invalid")
        _git(advance, "config", "user.name", "x")
        _commit(advance, "advance baseline")
        _git(advance, "push", "-q", "origin", "HEAD:refs/heads/main")
        publish = _load_publish()
        try:
            publish.run(root, {"kind": "worktree", "repo": str(behind_wt), "commit": pinned},
                        None, [], True, True, None)
        except publish.PublishError as exc:
            assert "no changes" in str(exc), str(exc)  # absorbed, not refused: nothing of its own to publish
        else:
            raise AssertionError("expected a worktree with nothing past the advanced baseline to have no changes")
        assert _branch_sha(behind_wt) == _branch_sha(advance)


def test_a_worktree_publish_records_the_head_its_absorb_left() -> None:
    """A publish that absorbs an advanced pin into an author worktree records the HEAD the absorb left as its
    source, so its own resume does not read the absorb as the source moving."""
    with _fixture() as path:
        remote, baseline_commit = _seed_bare_baseline(path)
        root = _seed_worktree_root(path, remote, baseline_commit)
        cache, line, _pinned = _make_author_worktree(path, root, remote, "absorb-resume")
        _classify_rows(root, [".claude/tools/mine.py"])
        _write(line / "template" / ".claude" / "tools" / "mine.py", b"x = 1\n")
        before = _commit(line, "author change")
        advance = path / "advance-clone"
        _git(path, "clone", "-q", str(remote), str(advance))
        _write(advance / "template" / ".claude" / "tools" / "advance.py", b"x = 1\n")
        _git(advance, "config", "user.email", "x@invalid")
        _git(advance, "config", "user.name", "x")
        _commit(advance, "advance baseline")
        _git(advance, "push", "-q", "origin", "HEAD:refs/heads/main")
        publish = _load_publish()
        journal = publish.run(root, {"kind": "worktree", "repo": str(line), "commit": before},
                              None, [], True, True, None)
        head = _branch_sha(line)
        assert head != before, "the advanced pin was not absorbed"
        assert journal["source"]["commit"] == head, (journal["source"]["commit"], head)


LAYER_FILE = "tools/layer_entries.json"
LAYER_SEED = b'{\n  "version": 1,\n  "entries": {\n    "a": "pure"\n  }\n}\n'
LAYER_EDIT = b'{\n  "version": 1,\n  "entries": {\n    "a": "forked"\n  }\n}\n'


def _squash_published_line(path: Path):
    """An author worktree whose publish squashed its rows onto shared main through the fake gh, so the
    squash message and the layer rows are the tool's own output. Returns (publish, root, cache, line);
    `line` is that worktree, left at the author commit the squash was cut from."""
    remote, baseline_commit = _seed_bare_baseline(path)
    root = _seed_worktree_root(path, remote, baseline_commit)
    cache, line, _pinned = _make_author_worktree(path, root, remote, "absorb-line")
    rows = [".claude/tools/doomed.py", ".claude/tools/kept.py"]
    _classify_rows(root, rows)
    _write(line / LAYER_FILE, LAYER_SEED)
    for row in rows:
        _write(line / "template" / row, b"x = 1\n")
    source = _commit(line, "author change")
    publish = _load_publish()
    with _patched_env(_install_fake_gh(path)):
        journal = publish.run(root, {"kind": "worktree", "repo": str(line), "commit": source},
                              None, [], False, True, None)
    assert all(step["status"] == "green" for step in journal["steps"]), journal["steps"]
    return publish, root, cache, line


def _absorb(publish, root: Path, cache: Path, line: Path) -> str:
    """The descent step a second `--from-worktree` publish runs, at the pin the first publish left."""
    pinned = publish._pin(root, publish.sync.load_lock(root))[1]
    publish._validate_worktree_source(root, cache, line, pinned)
    return pinned


def _is_ancestor(repo: Path, ancestor: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, "HEAD"]).returncode == 0


def test_absorb_keeps_a_later_author_edit_and_deletion_and_carries_the_publish_rows() -> None:
    """One absorb over both kinds of author change after a publication: the edited row keeps the author's bytes, the
    deleted one stays deleted, both keep their layer rows, and the only record left to publish is the deletion."""
    with _fixture() as path:
        publish, root, cache, line = _squash_published_line(path)
        _git(line, "rm", "-q", "template/.claude/tools/doomed.py")
        _write(line / "template" / ".claude" / "tools" / "kept.py", b"x = 2\n")
        _commit(line, "author edits one file and deletes another")
        pinned = _absorb(publish, root, cache, line)
        assert _is_ancestor(line, pinned)
        assert not (line / "template" / ".claude" / "tools" / "doomed.py").exists()
        assert (line / "template" / ".claude" / "tools" / "kept.py").read_bytes() == b"x = 2\n"
        carried = json.loads((line / LAYER_FILE).read_text(encoding="utf-8"))["entries"]
        assert ".claude/tools/doomed.py" in carried and ".claude/tools/kept.py" in carried, carried
        records = publish._diff_records(line, pinned)
        assert sorted((r["relpath"], r["op"]) for r in records) == [
            (".claude/tools/doomed.py", "D"), (".claude/tools/kept.py", "M"),
        ], records


def test_absorb_stops_on_a_publish_change_that_conflicts_with_a_later_author_edit() -> None:
    with _fixture() as path:
        publish, root, cache, line = _squash_published_line(path)
        # the publish added its rows beside "a"; the author line edits that same line afterwards
        _write(line / LAYER_FILE, LAYER_EDIT)
        _commit(line, "author edits the layer row")
        try:
            _absorb(publish, root, cache, line)
        except publish.PublishError as exc:
            assert LAYER_FILE in str(exc), str(exc)
        else:
            raise AssertionError("expected a conflicting publish change to stop the absorb")


def test_author_history_never_publishes_ancestor_token() -> None:
    with _fixture() as path:
        remote, baseline_commit = _seed_bare_baseline(path)
        root = _seed_worktree_root(path, remote, baseline_commit)
        cache, worktree, pinned = _make_author_worktree(path, root, remote, "s5-history")
        _classify_rows(root, [".claude/tools/secret_bearer.py"])

        token = "planted" + "-token" + "-ancestor-only"
        target = worktree / "template" / ".claude" / "tools" / "secret_bearer.py"
        _write(target, ("value = '" + token + "'\n").encode())
        _commit(worktree, "add token")
        _write(target, b"value = 'clean'\n")
        _commit(worktree, "remove token")
        commit = _branch_sha(worktree)

        # the token really is in the author branch's history, so the assertion below is
        # not vacuously true.
        log = _git(worktree, "log", "--all", "-p", "--", "template/.claude/tools/secret_bearer.py")
        assert token.encode() in log

        publish = _load_publish()
        env = _install_fake_gh(path)
        with _patched_env(env):
            journal = publish.run(root, {"kind": "worktree", "repo": str(worktree), "commit": commit},
                                   None, [], False, True, None)
        assert all(s["status"] == "green" for s in journal["steps"]), journal["steps"]
        published = _git(remote, "show", "main:template/.claude/tools/secret_bearer.py")
        assert token.encode() not in published
        assert b"clean" in published


def test_from_worktree_publishes_root_files_and_lock_rows() -> None:
    with _fixture() as path:
        remote, baseline_commit = _seed_bare_baseline(path)
        root = _seed_worktree_root(path, remote, baseline_commit)
        cache, worktree, pinned = _make_author_worktree(path, root, remote, "s5-rootfiles")
        _classify_rows(root, [".claude/tools/newthing.py", ".claude/tests/test_newthing.py"])

        _write(worktree / "template" / ".claude" / "tools" / "newthing.py", b"x = 1\n")
        _write(worktree / "template" / ".claude" / "tests" / "test_newthing.py",
               b"import sys\nsys.exit(0)\n")
        _write(worktree / "tools" / "newtool.py", b"print('hi')\n")
        _commit(worktree, "author change")
        commit = _branch_sha(worktree)

        publish = _load_publish()
        env = _install_fake_gh(path)
        with _patched_env(env):
            journal = publish.run(root, {"kind": "worktree", "repo": str(worktree), "commit": commit},
                                   None, [], False, True, None)
        assert all(s["status"] == "green" for s in journal["steps"]), journal["steps"]
        assert sorted(journal["rows_published"]) == sorted(
            [".claude/tools/newthing.py", ".claude/tests/test_newthing.py", "tools/newtool.py"]
        )
        assert _git(remote, "show", "main:template/.claude/tools/newthing.py") == b"x = 1\n"
        assert _git(remote, "show", "main:tools/newtool.py") == b"print('hi')\n"

        # root files carry no lock row; `publish` adds no row beyond the consumer's classified ones (§5).
        lock = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert sorted(lock["files"]) == [".claude/tests/test_newthing.py", ".claude/tools/newthing.py"], lock["files"]
        assert "tools/newtool.py" not in lock["files"]


def test_publish_strips_memory_provenance_keys_from_the_published_file() -> None:
    memory = ".claude/auto-memory/feedback_publish.md"
    content = (b"---\nname: rule\ntype: feedback\nmetadata:\n  node_type: memory\n"
               b"  originSessionId: session-one\n  modified: 2026-01-01T00:00:00Z\n---\nBody line\n")
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc("b" * 40, {}))
        record = {"relpath": memory, "source_path": memory, "dest_path": "template/" + memory,
                  "kind": "lock", "op": "A", "content": content}
        _evidence, worktree = _run_planted_scrub(publish, root, path, [record],
                                                 {"substitutions": {}, "files": {}})
        published = (worktree / "template" / memory).read_text(encoding="utf-8")
    assert "originSessionId" not in published and "modified:" not in published, published
    assert "name: rule" in published and "type: feedback" in published, published


def test_battery_count_mismatch_is_detected() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = path / ".claude" / ".cache" / "baseline-publish" / "s5-battery"
        template = worktree / "template"
        tests = template / ".claude" / "tests"
        _write(template / ".claude" / "scripts" / "harness_tests.py", STUB_HARNESS_TESTS)
        _write(tests / "test_a.py", b"import sys\nsys.exit(0)\n")
        tracked = [".claude/tests/test_a.py"]

        def fake_git(self, args, required=False):
            if args and args[0] == "ls-files":
                return "\0".join(tracked) + "\0"
            raise AssertionError("unexpected catalog git call: %r" % (args,))

        with _stub(publish.catalog.View, _git=fake_git):
            # Discovery must not void inside the nested `.claude/.cache/` checkout a publish builds in.
            assert publish.catalog.View.worktree(str(template)).discover() == [".claude/tests/test_a.py"]
            publish._battery_counts_match(worktree)

            _write(tests / "test_stray.py", b"import sys\nsys.exit(0)\n")
            try:
                publish._battery_counts_match(worktree)
            except publish.PublishError as exc:
                assert "battery discovery mismatch" in str(exc), str(exc)
                assert "worktree-only ['.claude/tests/test_stray.py']" in str(exc), str(exc)
            else:
                raise AssertionError("expected an untracked proof on disk to be caught")

            (tests / "test_stray.py").unlink()
            (tests / "test_a.py").unlink()
            try:
                publish._battery_counts_match(worktree)
            except publish.PublishError as exc:
                assert "index-only ['.claude/tests/test_a.py']" in str(exc), str(exc)
            else:
                raise AssertionError("expected a tracked proof missing on disk to be caught")


def test_diff_records_parses_copy_as_addition_only() -> None:
    publish = _load_publish()
    raw = "\x00".join([
        "C100", "template/.claude/tools/orig.py", "template/.claude/tools/copy.py",
        "R100", "template/.claude/tools/old.py", "template/.claude/tools/new.py",
        "M", "tools/plain.py",
        "",
    ])
    records = publish._parse_diff_records(raw)
    by_key = {(r["relpath"], r["op"]) for r in records}
    assert (".claude/tools/orig.py", "D") not in by_key, "a copy must not delete its source"
    assert (".claude/tools/copy.py", "A") in by_key
    assert (".claude/tools/old.py", "D") in by_key
    assert (".claude/tools/new.py", "A") in by_key
    assert ("tools/plain.py", "M") in by_key
    assert len(records) == 4, records


def test_from_worktree_publishes_every_diff_record_including_root_config_files() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = path / "author-worktree"
        worktree.mkdir(parents=True, exist_ok=True)
        pinned, after = "b" * 40, "c" * 40
        raw = "\x00".join(["M", ".gitattributes", "M", "baseline.manifest.json", ""])
        with _planted_git(publish, replies={("diff", "--name-status", "-z", f"{pinned}..HEAD"): raw.encode()}):
            records = publish._collect_worktree(worktree, pinned, None)
        assert sorted((record["relpath"], record["kind"], record["op"]) for record in records) == [
            (".gitattributes", "root", "M"), ("baseline.manifest.json", "root", "M")], records
        root = _write_consumer_root(
            path, _planted_lock_doc(pinned, {".claude/tools/keep.py": {"status": "tracked", "layer": "pure"}}))
        with _planted_git(publish, replies={("diff", "--name-only", pinned, after, "--", "template/"): b""}):
            publish._update_lock(root, records, Path(root), after, {"kind": "worktree"})
        lock = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
    assert sorted(lock["files"]) == [".claude/tools/keep.py"], lock["files"]


def test_publish_does_not_alter_cache_clone_shared_identity() -> None:
    with _fixture() as path:
        remote, baseline_commit = _seed_bare_baseline(path)
        root = _seed_worktree_root(path, remote, baseline_commit)
        cache, worktree, pinned = _make_author_worktree(path, root, remote, "s5-identity")
        _classify_rows(root, [".claude/tools/identity_check.py"])

        # An author's own identity, already configured on the shared cache clone (which
        # every linked worktree, including the one `_materialize` creates, shares
        # `.git/config` with).
        _git(cache, "config", "user.name", "author-identity")
        _git(cache, "config", "user.email", "author@example.invalid")
        before_name = _git(cache, "config", "--get", "user.name").decode().strip()
        before_email = _git(cache, "config", "--get", "user.email").decode().strip()

        _write(worktree / "template" / ".claude" / "tools" / "identity_check.py", b"x = 1\n")
        _commit(worktree, "author change")
        commit = _branch_sha(worktree)

        publish = _load_publish()
        env = _install_fake_gh(path)
        with _patched_env(env):
            journal = publish.run(root, {"kind": "worktree", "repo": str(worktree), "commit": commit},
                                   None, [], False, True, None)
        assert all(s["status"] == "green" for s in journal["steps"]), journal["steps"]

        after_name = _git(cache, "config", "--get", "user.name").decode().strip()
        after_email = _git(cache, "config", "--get", "user.email").decode().strip()
        assert after_name == before_name, (before_name, after_name)
        assert after_email == before_email, (before_email, after_email)


def test_worktree_source_leaves_hash_for_consumer_pull_when_out_of_sync() -> None:
    rel = ".claude/tools/existing.py"
    old_content = b"value = 'old'\n"
    new_content = b"value = 'new'\n"
    with _fixture() as path:
        remote = _remote(path)
        work = path / "baseline-work"
        _init_repo(work)
        _write(work / "template" / rel, old_content)
        _write_baseline_stubs(work)
        manifest = {"version": 2, "files": [{"path": rel, "layer": "pure", "sync": "auto"}]}
        _write(work / "baseline.manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
        baseline_commit = _commit(work, "seed")
        _push_main(work, remote)

        root = path / "consumer"
        _init_repo(root)
        _seed_project_subsystems(root)
        _write(root / rel, old_content)
        lock = {
            "schema": 2,
            "baseline_repo": remote.as_uri(),
            "baseline_ref": "main",
            "synced_commit": baseline_commit,
            "profile": "pure",
            "substitutions": {},
            "files": {
                rel: {
                    "status": "tracked",
                    "hash": _sha(old_content),
                    "layer": "pure",
                    "judged": {"sha": _sha(old_content), "verdict": "push",
                               "at": "2026-01-01T00:00:00Z"},
                }
            },
        }
        _write(root / ".claude" / "baseline.lock.json", (json.dumps(lock, indent=2) + "\n").encode())
        _commit(root, "consumer")

        cache, worktree, pinned = _make_author_worktree(path, root, remote, "s5-defect2")
        assert pinned == baseline_commit
        _write(worktree / "template" / rel, new_content)
        _commit(worktree, "author change: update existing row")
        author_commit = _branch_sha(worktree)

        publish = _load_publish()
        env = _install_fake_gh(path)
        with _patched_env(env):
            journal = publish.run(root, {"kind": "worktree", "repo": str(worktree), "commit": author_commit},
                                   None, [], False, True, None)
        assert all(s["status"] == "green" for s in journal["steps"]), journal["steps"]
        assert _git(remote, "show", "main:template/" + rel) == new_content

        updated_lock = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert updated_lock["files"][rel]["hash"] == _sha(old_content), (
            "step 7 must not rewrite hash for a row the consumer has not pulled yet"
        )
        assert updated_lock["synced_commit"] == journal["baseline_sha_after"]

        report = _run_sync(root, "check", "--json")
        assert report.returncode in (0, 1), (report.stdout + report.stderr).decode(errors="replace")
        results = json.loads(report.stdout.decode("utf-8"))["results"]
        assert results[rel] == "upstream-updated", results

        pulled = _run_sync(root, "pull", rel)
        assert pulled.returncode == 0, (pulled.stdout + pulled.stderr).decode(errors="replace")
        assert (root / rel).read_bytes() == new_content

        report2 = _run_sync(root, "check", "--json")
        results2 = json.loads(report2.stdout.decode("utf-8"))["results"]
        assert results2[rel] == "in-sync", results2


def test_publish_refuses_malformed_adaptation_contract_fresh_run() -> None:
    """Design §8: a fresh `publish` exits 1, naming the file (or file and key), for each way
    the adaptation contract can be broken, and creates no journal for any of them."""
    rel = ".claude/tools/contract_publish.py"
    with _fixture() as path:
        remote, _baseline_commit, root = _seed_commit_fixture(
            path, rel, b"value = 'old'\n", b"value = 'fixture'\n"
        )
        commit = _branch_sha(root)
        publish = _load_publish()
        journal_dir = root / ".claude" / ".cache" / "baseline-publish"
        for label, corrupt, needle in _adaptation_contract_scenarios(root):
            _seed_project_subsystems(root)  # reset to a valid pair before each scenario
            corrupt()
            try:
                publish.run(root, {"kind": "commit", "repo": str(root), "commit": commit},
                            [rel], [], False, True, None)
                raise AssertionError(f"{label}: publish did not refuse")
            except publish.PublishError as exc:
                assert needle in str(exc), f"{label}: {exc}"
            assert not journal_dir.exists() or not list(journal_dir.glob("*.json")), label


def test_publish_resume_refuses_malformed_adaptation_contract() -> None:
    """Design §8: `--resume` refuses the same way -- naming the file or key -- without
    advancing or rewriting the already-started journal from its dry-run state."""
    rel = ".claude/tools/contract_publish_resume.py"
    pin, commit = "b" * 40, "f" * 40
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(path, _planted_lock_doc(pin, {}))
        journal = _plant_journal(publish, root, {"kind": "commit", "repo": str(root), "commit": commit},
                                 [rel], pin, "20260101T000000Z-contract", dry_run=True, green_steps=5)
        journal_path = publish._journal_path(root, journal["id"])
        before = journal_path.read_bytes()

        for label, corrupt, needle in _adaptation_contract_scenarios(root):
            _seed_project_subsystems(root)  # reset to a valid pair before each scenario
            corrupt()
            try:
                publish.run(root, None, None, [], False, False, journal["id"])
                raise AssertionError(f"{label}: resume did not refuse")
            except publish.PublishError as exc:
                assert needle in str(exc), f"{label}: {exc}"
            assert journal_path.read_bytes() == before, label


def test_journal_and_lock_writes_wait_out_a_reader_holding_the_target() -> None:
    # Windows refuses os.replace onto a file another process holds open (WinError 5): an
    # indexer or scanner reading the journal crashed a real publication mid-scrub. The write
    # must wait the reader out. On POSIX the rename succeeds at once, so this passes trivially.
    publish = _load_publish()
    with tempfile.TemporaryDirectory(prefix="baseline_publish_replace_") as tmp:
        root = Path(tmp)
        journal = root / "journal.json"
        lock = root / ".claude" / "baseline.lock.json"
        lock.parent.mkdir(parents=True)
        for target, write in (
            (journal, lambda: publish._write_json_atomic(journal, {"id": "held"})),
            (lock, lambda: publish.sync.save_lock(root, {"version": 1, "files": {}})),
        ):
            target.write_bytes(b"{}\n")
            holder = open(target, "rb")
            timer = threading.Timer(0.5, holder.close)
            timer.start()
            try:
                write()
            finally:
                timer.join()
                holder.close()
            assert json.loads(target.read_bytes()) != {}, "%s was not replaced" % target.name
        leftovers = sorted(p.name for p in root.rglob("*.tmp"))
        assert not leftovers, "temporary files left behind: %s" % leftovers


# Records each run of the baseline's manifest generator: its argv and the exact layer entries it saw.
EXISTING_ROW = ".claude/tools/fixture.py"
FRESH_ROW = ".claude/tools/fresh_row.py"
LAYER_PIN = "b" * 40
LAYER_SOURCE = "f" * 40


def _layer_case(path: Path, *, fresh_layer, existing_layer="pure", pinned_existing="pure",
                present_existing=True, source_kind="commit", source_manifest=None, source_entries=None):
    records = [{"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                "kind": "lock", "op": "A"} for rel in (EXISTING_ROW, FRESH_ROW)]
    lock = {"substitutions": {}, "files": {
        EXISTING_ROW: {"status": "tracked", "layer": existing_layer},
        FRESH_ROW: {"status": "tracked", "layer": fresh_layer},
    }}
    source = {"kind": source_kind, "repo": str(path / "source"), "commit": LAYER_SOURCE}
    pinned = {EXISTING_ROW: pinned_existing} if pinned_existing else {}
    objects = {}
    if source_kind == "worktree":
        if source_manifest is not None:
            objects[f"{LAYER_SOURCE}:baseline.manifest.json"] = json.dumps(source_manifest).encode()
        if source_entries is not None:
            objects[f"{LAYER_SOURCE}:tools/layer_entries.json"] = json.dumps(
                {"version": 1, "entries": source_entries}).encode()
    return records, lock, source, bool(present_existing), pinned, objects


@contextlib.contextmanager
def _layer_planted(publish, *, pinned_manifest, present_existing, objects):
    present = {f"{LAYER_PIN}:template/{EXISTING_ROW}"} if present_existing else set()
    with _planted_git(publish, objects=objects, defaults={"log": b"", "ls-tree": b""}), \
            _stub(publish,
                  _pinned_manifest_layers=lambda cache, sha: dict(pinned_manifest),
                  _git_present=lambda cache, specs: {spec for spec in specs if spec in present}):
        yield


def _materialized_layers(publish, path: Path, case):
    records, lock, source, present_existing, pinned, objects = case
    with _layer_planted(publish, pinned_manifest=pinned, present_existing=present_existing, objects=objects):
        layers = publish._new_row_layers(records, lock, Path("cache"), LAYER_PIN, publish._source_layers(source))
        worktree = path / "publish-worktree"
        (worktree / "tools").mkdir(parents=True, exist_ok=True)
        (worktree / "tools" / "gen_manifest.py").write_bytes(b"")
        calls = []
        with _stub(publish, _run_python_args=lambda wt, args, label, env=None: calls.append((args, label)) or ""):
            publish._record_layers_and_regenerate_manifest(worktree, layers)
        entries = json.loads((worktree / "tools" / "layer_entries.json").read_text(encoding="utf-8"))["entries"]
    return entries, calls


def _materialize_refusal(publish, path: Path, case):
    records, lock, source, present_existing, pinned, objects = case
    worktree = path / "publish-worktree"
    with _layer_planted(publish, pinned_manifest=pinned, present_existing=present_existing, objects=objects):
        try:
            publish._materialize(path / "consumer", source, records, lock, Path("cache"), LAYER_PIN,
                                 worktree, "publish/x")
        except publish.PublishError as exc:
            message = str(exc)
        else:
            raise AssertionError("materialize accepted a new row without a layer")
    return message, worktree.exists()


def test_materialize_records_new_row_layers_and_regenerates_manifest() -> None:
    # Validate's `gen_manifest.py --check` fails on a template file no layer list names, and on a
    # stale manifest. A commit source cannot edit baseline-root tools, so materialize must carry
    # each new row's layer as data and regenerate the manifest before validate runs.
    publish = _load_publish()
    with _fixture() as path:
        entries, calls = _materialized_layers(publish, path, _layer_case(path, fresh_layer="coding"))
    assert entries == {FRESH_ROW: "coding"}, entries
    assert len(calls) == 1 and calls[0][0] == ["tools/gen_manifest.py"] and calls[0][1] == "gen_manifest.py", calls


def test_materialize_records_a_layer_move_for_an_existing_row() -> None:
    # Re-layering a shipped row (the lock says pure, the pinned manifest says coding) must reach
    # the baseline too, or pure consumers never receive the file the move was for.
    publish = _load_publish()
    with _fixture() as path:
        entries, _calls = _materialized_layers(
            publish, path, _layer_case(path, fresh_layer="coding", pinned_existing="coding"))
    assert entries == {FRESH_ROW: "coding", EXISTING_ROW: "pure"}, entries


def test_materialize_records_no_entry_for_an_unmoved_existing_row() -> None:
    publish = _load_publish()
    with _fixture() as path:
        entries, _calls = _materialized_layers(
            publish, path, _layer_case(path, fresh_layer="coding", pinned_existing="pure"))
    assert entries == {FRESH_ROW: "coding"}, entries


def test_materialize_refuses_a_new_row_without_a_layer_before_creating_the_worktree() -> None:
    publish = _load_publish()
    with _fixture() as path:
        message, exists = _materialize_refusal(publish, path, _layer_case(path, fresh_layer=None))
    assert FRESH_ROW in message and "--layer" in message, message
    assert not exists, "the refusal must come before the worktree exists"


def test_worktree_source_refuses_a_new_row_without_a_layer_before_creating_the_worktree() -> None:
    publish = _load_publish()
    with _fixture() as path:
        message, exists = _materialize_refusal(
            publish, path, _layer_case(path, fresh_layer=None, source_kind="worktree"))
    assert FRESH_ROW in message and "--layer" in message, message
    assert not exists, "the refusal must come before the worktree exists"


def test_worktree_source_records_a_layered_new_row() -> None:
    publish = _load_publish()
    with _fixture() as path:
        entries, _calls = _materialized_layers(
            publish, path, _layer_case(path, fresh_layer="coding", source_kind="worktree"))
    assert entries == {FRESH_ROW: "coding"}, entries


def test_worktree_source_takes_a_new_row_layer_its_own_layer_entries_record() -> None:
    # A file only the baseline worktree has can get no consumer lock row (`classify` needs a consumer
    # path), so the worktree's own `tools/layer_entries.json` at the source commit is its layer.
    publish = _load_publish()
    with _fixture() as path:
        entries, _calls = _materialized_layers(
            publish, path, _layer_case(path, fresh_layer=None, source_kind="worktree",
                                       source_entries={FRESH_ROW: "godot"}))
    assert entries == {FRESH_ROW: "godot"}, entries


def test_worktree_source_takes_a_new_row_layer_its_manifest_records() -> None:
    # Most baseline files take their layer from gen_manifest.py's pattern lists, never an entry in
    # `tools/layer_entries.json`; the worktree's generated `baseline.manifest.json` at the source commit
    # holds every file's layer, so a pattern-classified new file is not refused as unlayered.
    publish = _load_publish()
    with _fixture() as path:
        manifest = {"version": 1, "files": [{"path": FRESH_ROW, "layer": "coding", "sync": "auto"}]}
        entries, _calls = _materialized_layers(
            publish, path, _layer_case(path, fresh_layer=None, source_kind="worktree", source_manifest=manifest))
    assert entries == {FRESH_ROW: "coding"}, entries


def test_worktree_source_layers_outrank_the_consumer_lock() -> None:
    # A worktree source is the baseline's own tree, so its manifest decides each row's layer; the
    # publishing consumer's lock row (a composed file's local layer, or a layer the source has since
    # moved) never re-layers the baseline.
    publish = _load_publish()
    with _fixture() as path:
        manifest = {"version": 1, "files": [
            {"path": EXISTING_ROW, "layer": "coding", "sync": "auto"},
            {"path": FRESH_ROW, "layer": "pure", "sync": "auto"}]}
        entries, _calls = _materialized_layers(
            publish, path, _layer_case(path, fresh_layer="godot", existing_layer="pure",
                                       pinned_existing="coding", source_kind="worktree",
                                       source_manifest=manifest))
    assert entries == {FRESH_ROW: "pure"}, entries


def test_publication_commit_carries_a_message_past_the_command_line_limit() -> None:
    # A publication's body lists every row with its `Why:` line; a large one passed with `-m` overran
    # the OS command-line limit (WinError 206 on Windows, one argument's 128 KiB cap on Linux).
    with _fixture() as path:
        repo = path / "publication"
        _init_repo(repo)
        _write(repo / "seed.txt", b"seed\n")
        _commit(repo, "seed")
        _write(repo / "template" / "row.md", b"row\n")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        body = "\n".join("- .claude/tools/row_%05d.py: why %s" % (i, "x" * 60) for i in range(3000))
        publish = _load_publish()
        publish._commit_publication(repo, "feat(baseline): publish big", body)
        logged = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%B"],
                                check=True, capture_output=True).stdout.decode("utf-8")
        assert logged.startswith("feat(baseline): publish big\n\n"), logged[:80]
        assert logged.rstrip("\n").endswith(body.splitlines()[-1]), logged[-120:]


def test_validate_leaves_the_battery_to_ci_unless_the_flag_asks() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = path / "worktree"
        _write(worktree / "tools/gen_manifest.py", STUB_GEN_MANIFEST)
        _write(worktree / "tools/audit_baseline.py", STUB_AUDIT_BASELINE)
        template = worktree / "template"
        _write(template / ".claude/scripts/harness_tests.py", PUBLISH.parents[1].joinpath("scripts/harness_tests.py").read_bytes())
        copy_runner_deps(template / ".claude")
        _write(template / ".claude/skills/project_subsystems/adaptation.json", b"{}\n")
        proof = template / ".claude/tests/test_bound.py"
        _write(proof, b"DOC = 'fixture.md'\nraise SystemExit(1)\n")
        row = ".claude/commands/fixture.md"
        _write(template / row, b"# fixture\n")
        _init_repo(worktree)
        _commit(worktree, "fixture")
        record = {"kind": "lock", "op": "M", "relpath": row}
        evidence = publish._validate(worktree, [record], False)
        assert "mode=ci" in evidence and "harness_tests.py=" not in evidence, evidence
        try:
            publish._validate(worktree, [record], True)
        except publish.PublishError as exc:
            assert "test_bound.py" in str(exc), str(exc)
        else:
            raise AssertionError("a red proof passed the flagged full battery")


def test_battery_mode_is_full_only_on_the_flag() -> None:
    publish = _load_publish()
    for relpath, kind, op in [(".claude/hooks/tool.py", "lock", "M"), ("tools/a.py", "root", "M"),
                              (".claude/settings.base.json", "lock", "M"), (".claude/tests/test_gone.py", "lock", "D"),
                              (".claude/commands/doc.md", "lock", "M")]:
        assert publish._battery_mode([{"relpath": relpath, "kind": kind, "op": op}], False)[0] == "ci", relpath
    assert publish._battery_mode([], True) == ("full", "flag")


def test_unflagged_validate_runs_no_root_proof_and_no_battery() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = _validate_fixture(path, with_tests=True)
        _stub_validate_seams(publish, {"tests/test_a.py": "BOOTHIT", "harness_tests.py": "BATTERYHIT"})
        evidence = publish._validate(worktree, [_hook_record()], False)
    assert "mode=ci" in evidence and "tests/test_a.py=" not in evidence, evidence


def _validate_fixture(path: Path, with_tests: bool = False) -> Path:
    worktree = path / "worktree"
    _write(worktree / "template/.claude/scripts/harness_tests.py", b"# stand-in runner\n")
    _write(worktree / ".github/workflows/baseline.yml", b"name: baseline\n")
    if with_tests:
        _write(worktree / "tests/test_a.py", b"raise SystemExit(0)\n")
    return worktree


def _stub_validate_seams(publish, red_labels):
    """Stub only the subprocess seams: each python child (by label) and the count check."""

    def fake_run(worktree, args, label, env=None):
        if label in red_labels:
            raise publish.PublishError(f"{label} failed: {red_labels[label]}")
        return f"{label} ok"

    publish._run_python_args = fake_run
    publish._battery_counts_match = lambda worktree: None


def _hook_record() -> dict:
    return {"relpath": ".claude/hooks/x.py", "kind": "lock", "op": "M"}


def _validate_error(publish, worktree, records) -> str:
    try:
        publish._validate(worktree, records, True)
    except publish.PublishError as exc:
        return str(exc)
    raise AssertionError("validate passed; expected a red")


def test_validate_reports_every_red_in_one_evidence_string() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = _validate_fixture(path, with_tests=True)
        reds = {"gen_manifest.py --check": "manifest drift", "audit_baseline.py --strict": "audit hit AUDITHIT",
                "tests/test_a.py": "bootstrap crash BOOTHIT", "harness_tests.py": "FAIL BATTERYHIT"}
        _stub_validate_seams(publish, reds)
        message = _validate_error(publish, worktree, [_hook_record()])
        for needle in ("manifest drift", "AUDITHIT", "BOOTHIT", "BATTERYHIT"):
            assert needle in message, (needle, message)


def test_validate_shares_slots_with_battery_and_times_each_task() -> None:
    """The battery coordinates its own admitted proofs; checks share their pool, and every task is timed."""
    publish = _load_publish()
    with _fixture() as path:
        worktree = _validate_fixture(path, with_tests=True)
        spans: list[tuple[str, float, float]] = []
        lock = threading.Lock()
        battery_up, check_up = threading.Event(), threading.Event()
        real_guard = publish.machine_slots.guard
        active, peak, asked = 0, 0, []

        @contextlib.contextmanager
        def check_guard(*args, **kwargs):
            asked.append(kwargs.get("notice"))
            assert battery_up.wait(10), "battery coordinator did not start its proof"
            with real_guard(*args, **kwargs) as held:
                yield held

        def fake_run(worktree, args, label, env=None):
            nonlocal active, peak
            # This stands for the battery's child proof, not a reservation by _validate.
            with real_guard() if label == "harness_tests.py" else contextlib.nullcontext():
                start = time.monotonic()
                with lock:
                    active += 1
                    peak = max(peak, active)
                assert env["HARNESS_MACHINE_ROOT"] == pool, env
                if label == "harness_tests.py":
                    battery_up.set()
                    assert check_up.wait(10), "checks were barred behind the coordinator"
                else:
                    assert env["HARNESS_SLOT_BUDGET"] == "1", env
                    check_up.set()
                with lock:
                    active -= 1
                    spans.append((label, start, time.monotonic()))
            return f"{label} ok"

        publish._run_python_args = fake_run
        publish._battery_counts_match = lambda worktree: None
        publish.machine_slots.guard = check_guard
        pool = str(path / "slots")
        try:
            with _patched_env({"HARNESS_MACHINE_SLOTS": "2", "HARNESS_SLOT_BUDGET": "",
                               "HARNESS_SLOT_DIR": pool, "HARNESS_MACHINE_ROOT": pool}):
                evidence = publish._validate(worktree, [_hook_record()], True)
        finally:
            publish.machine_slots.guard = real_guard
        labels = [label for label, _, _ in spans]
        assert "windows=" in evidence and "checks=" in evidence and "battery=" in evidence, evidence
        assert asked and all(asked), ("publish admits each check through the pool with its queue notice", asked)
        for label in ("harness_tests.py", "gen_manifest.py --check", "audit_baseline.py --strict", "tests/test_a.py"):
            assert label in labels, labels
            assert f"{label}=" in evidence, (label, evidence)
        _, battery_start, battery_end = next(s for s in spans if s[0] == "harness_tests.py")
        beside = [label for label, start, end in spans
                  if label != "harness_tests.py" and start < battery_end and end > battery_start]
        assert beside, ("checks must be able to share free capacity beside a battery proof", spans)
        assert peak == 2, ("battery proof and checks share the two-slot cap", peak)


def test_validate_lists_two_red_checks_and_a_red_battery_in_one_error() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = _validate_fixture(path, with_tests=True)
        reds = {"audit_baseline.py --strict": "AUDITHIT", "tests/test_a.py": "BOOTHIT", "harness_tests.py": "BATTERYHIT"}
        _stub_validate_seams(publish, reds)
        message = _validate_error(publish, worktree, [_hook_record()])
        assert "3 red(s)" in message, message
        for needle in ("AUDITHIT", "BOOTHIT", "BATTERYHIT"):
            assert needle in message, (needle, message)


def test_pr_body_lists_each_carried_row() -> None:
    publish = _load_publish()
    lock = {"files": {
        ".claude/tools/a.py": {"judged": {"sha": "b" * 64, "verdict": "push", "carried_from": "a" * 64}},
        ".claude/tools/b.py": {"judged": {"sha": "c" * 64, "verdict": "push"}},
    }}
    rows = [".claude/tools/a.py", ".claude/tools/b.py"]
    with tempfile.TemporaryDirectory() as tmp:
        body = Path(tmp) / "pr.md"
        publish._write_pr_body(body, "id1", {"kind": "commit", "repo": "r", "commit": "x"}, rows, [],
                               publish._carried_rows(lock, rows), profile=publish.baseline_identity.build_profile())
        text = body.read_text(encoding="utf-8")
        plain = Path(tmp) / "plain.md"
        publish._write_pr_body(plain, "id2", {"kind": "commit", "repo": "r", "commit": "x"}, rows[1:], [],
                               publish._carried_rows(lock, rows[1:]), profile=publish.baseline_identity.build_profile())
        plain_text = plain.read_text(encoding="utf-8")
    assert "## Carried rows" in text and "- .claude/tools/a.py: judged aaaaaaaa, carried to bbbbbbbb" in text, text
    assert ".claude/tools/b.py: judged" not in text, text
    assert "## Carried rows" not in plain_text, plain_text

def test_publish_commit_message_names_rows_subject_and_ledger_reason() -> None:
    publish = _load_publish()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sha = "f" * 40
        repo = str(root / "source")
        ledger = root / ".claude" / "autolearn_outcomes.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"date": "2026-11-01", "session": "s", "target": ".claude/tools/a.py",
             "signal": "old", "recommended": "apply", "outcome": "applied", "reason": "old reason"},
            {"date": "2026-11-02", "session": "s", "target": ".claude/tools/a.py",
             "signal": "new", "recommended": "apply", "outcome": "applied", "reason": "newest reason"},
            {"date": "2026-11-03", "session": "s", "target": ".claude/tools/a.py",
             "signal": "later", "recommended": "apply", "outcome": "recorded", "reason": "recorded, land nothing"},
            {"date": "2026-11-02", "session": "s", "target": ".claude/tools/elsewhere.py",
             "signal": "x", "recommended": "apply", "outcome": "applied", "reason": "not published"},
        ]
        ledger.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")
        journal = {
            "id": "20260101T000000Z-aaaaaaaa",
            "source": {"kind": "commit", "repo": repo, "commit": sha},
            "rows_published": [".claude/tools/a.py", ".claude/tools/b.py"],
            "row_meta": {".claude/tools/a.py": {"op": "M"}, ".claude/tools/b.py": {"op": "A"}},
        }
        profile = publish.baseline_identity.build_profile()
        label = publish.baseline_identity._consumer_label("", root.name)
        with _planted_git(publish, replies={("log", "-1", "--format=%s", sha): b"feat: seed the source commit"}):
            title, body = publish._publish_message(root, journal, profile, label)
            ledger.unlink()
            _title2, body2 = publish._publish_message(root, journal, profile, label)
        with _planted_git(publish, replies={("add", "-A"): b"", ("status", "--porcelain"): b""}):
            try:
                publish._publish(root / "empty", {"id": "x", "source": journal["source"],
                                                  "worktree": {"committed": False},
                                                  "rows_published": [], "row_meta": {}},
                                 root / "journal.json", root, False, "b", "x", profile)
            except publish.PublishError:
                pass
            else:
                raise AssertionError("expected an empty publication to be refused")
    assert "20260101T000000Z-aaaaaaaa" in title, title
    assert label in body and sha in body, body
    assert repo not in body, body
    assert "feat: seed the source commit" in body, body
    assert "- .claude/tools/a.py (M)" in body and "- .claude/tools/b.py (A)" in body, body
    assert ".claude/tools/a.py: newest reason" in body, body
    assert body.count("Why:") == 1 and "old reason" not in body and "elsewhere" not in body, body
    assert "land nothing" not in body, body  # the Why is the newest row that landed the change, not a later record
    assert "Why:" not in body2, body2


def _publication_profile(publish, path: Path, shared_files: dict[str, bytes] | None = None):
    """The profile `_steps_from_index` hands the scrub and the message for a pinned baseline whose tree holds
    `shared_files` and a detached cache HEAD that holds something else. Returns (profile, root, cache, old_head)."""
    root = path / "consumer"
    cache = root / publish.sync.CACHE_CLONE
    _init_repo(cache)
    _git(cache, "remote", "add", "origin", str(path / "remote.git"))
    shared = cache / "template" / "shared.txt"
    _write(shared, b"old-vocabulary\n")
    old = _commit(cache, "old detached cache")
    _write(shared, b"FixtureSubsystem\n")
    for relpath, data in (shared_files or {}).items():
        _write(cache / relpath, data)
    pin = _commit(cache, "transaction pin")
    _git(cache, "checkout", "--detach", old)
    _seed_project_subsystems(root)
    _write(root / publish.baseline_identity.DEFAULT_SUBSYSTEMS_PATH,
           _SUBSYSTEMS_SKILL_SEED.replace(b"fixture-subsystem", b"FixtureSubsystem"))
    lock = {"baseline_repo": str(path / "remote.git")}
    _write(root / publish.sync.LOCK_RELPATH, json.dumps(lock).encode())
    profiles = []
    original_scrub, original_step = publish._scrub, publish._step
    publish._scrub = lambda _tree, _rows, _lock, _hits, profile: profiles.append(profile)
    publish._step = lambda _journal, _path, step, run: run() if step == 3 else None
    try:
        publish._steps_from_index({}, path / "journal", root, lock, {}, [], path, "publish",
                                  cache, pin, [], False, False, True, 3)
    finally:
        publish._scrub, publish._step = original_scrub, original_step
    assert len(profiles) == 1
    return profiles[0], root, cache, old


def test_publish_identity_uses_transaction_pin_not_cache_head() -> None:
    publish = _load_publish()
    with _fixture() as path:
        profile, _root, cache, old = _publication_profile(publish, path)
        assert "FixtureSubsystem" not in profile["topology"], profile["topology"]
        assert _git(cache, "rev-parse", "HEAD").decode().strip() == old


PLANTED_SESSION = "9d2c4b6a-3e1f-4a7b-8c5d-0e1f2a3b4c5d"
PLANTED_PATH = ".claude/scripts/profile_functions_for_the_publish_proof.ps1"
PLANTED_PROSE = "send the amber ledger to the north archive before the lamps are trimmed tonight"
PLANTED_PROMPT = f"please open {PLANTED_PATH} and then {PLANTED_PROSE}"


@contextlib.contextmanager
def _planted_login(publish, parent: Path):
    """A login home under `parent` whose one transcript is `PLANTED_SESSION`, holding the owner prompt
    `PLANTED_PROMPT`; the leak index the publish builds reads it and nothing of the caller's."""
    config = Path(_login_env(parent)["CLAUDE_CONFIG_DIR"])
    folder = config / "projects" / "-planted"
    folder.mkdir(parents=True)
    row = {"type": "user", "uuid": "u1", "origin": {"kind": "human"}, "entrypoint": "cli",
           "message": {"role": "user", "content": PLANTED_PROMPT}}
    (folder / (PLANTED_SESSION + ".jsonl")).write_text(json.dumps(row, separators=(",", ":")) + "\n", encoding="utf-8")
    identity = publish.baseline_identity
    real_projects = identity._login_projects
    saved_env = {key: os.environ.get(key) for key in ("CLAUDE_CONFIG_DIR", "HOME", "USERPROFILE")}
    identity._login_projects = lambda: [config / "projects"]
    os.environ["CLAUDE_CONFIG_DIR"] = str(config)
    os.environ["HOME"] = os.environ["USERPROFILE"] = _login_env(parent)["HOME"]
    try:
        yield
    finally:
        identity._login_projects = real_projects
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _message_for(publish, path: Path, rows: list[str], ops: dict[str, str], reasons: dict[str, str],
                 shared_files: dict[str, bytes] | None = None):
    """The body `_publish_message` writes for `rows`, under the profile a publish builds, with the planted
    login's transcript on the machine and the shared tree's public text supplied as facts."""
    with _planted_login(publish, path):
        root = path / "consumer"
        root.mkdir(parents=True, exist_ok=True)
        _seed_project_subsystems(root)
        lock = {"schema": 2, "baseline_repo": "git@example.invalid:org/baseline.git",
                "baseline_ref": "main", "synced_commit": "b" * 40, "profile": "pure",
                "substitutions": {}, "files": {}}
        _write(root / ".claude" / "baseline.lock.json", json.dumps(lock).encode())
        shared = shared_files or {}
        public_text = "\n".join([rel for rel in shared]
                                + [data.decode("utf-8", errors="replace") for data in shared.values()])
        profile = _message_profile(publish, root, public_text=public_text)
    repo = path / "source"
    sha = "f" * 40
    ledger = root / ".claude" / "autolearn_outcomes.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("".join(json.dumps({
        "date": "2026-11-02", "session": "s", "target": row, "signal": "x", "recommended": "apply",
        "outcome": "applied", "reason": reason}) + "\n" for row, reason in reasons.items()),
        encoding="utf-8", newline="\n")
    journal = {"id": "20260101T000000Z-cccccccc", "source": {"kind": "commit", "repo": str(repo), "commit": sha},
               "rows_published": rows, "row_meta": {row: {"op": ops.get(row, "M")} for row in rows}}
    with _planted_git(publish, replies={("log", "-1", "--format=%s", sha): b"feat: seed the source commit"}):
        _title, body = publish._publish_message(root, journal, profile, "label")
    return body, journal


def test_publish_profile_carries_the_leak_index_over_the_pinned_public_tree() -> None:
    publish = _load_publish()
    with _fixture() as path:
        with _planted_login(publish, path):
            profile, _root, _cache, _old = _publication_profile(publish, path)
        index = profile["leaks"]
        assert index.ran and index.ids, index.notice
        assert "FixtureSubsystem" in index._public_text() and "old-vocabulary" not in index._public_text()


def test_a_why_line_naming_a_session_id_is_withheld_and_journaled() -> None:
    publish = _load_publish()
    with _fixture() as path:
        body, journal = _message_for(
            publish, path, [".claude/tools/a.py", ".claude/tools/b.py"], {},
            {".claude/tools/a.py": f"repeat of {PLANTED_SESSION[:8]} on 2026-11-25", ".claude/tools/b.py": "clean reason"})
    assert PLANTED_SESSION[:8] not in body, body
    assert ".claude/tools/b.py: clean reason" in body, body
    assert [(e["part"], e["row"], e["hit_kinds"]) for e in journal["message_withheld"]] == [
        ("why", ".claude/tools/a.py", ["session_id"])], journal["message_withheld"]


def test_a_deleted_row_named_by_a_session_id_is_withheld_and_counted() -> None:
    publish = _load_publish()
    named = f".claude/tests/fixtures/session_lineage/{PLANTED_SESSION}.jsonl"
    with _fixture() as path:
        body, journal = _message_for(publish, path, [named, ".claude/tools/b.py"], {named: "D"}, {})
    assert PLANTED_SESSION not in body and PLANTED_SESSION[:8] not in body, body
    assert "- .claude/tools/b.py (M)" in body, body
    assert [(e["part"], e["row"]) for e in journal["message_withheld"]] == [("row", named)], journal["message_withheld"]
    assert any(line.startswith("- 1 ") for line in body.splitlines()), body


def test_a_row_path_the_public_tree_holds_is_no_owner_words_hit() -> None:
    publish = _load_publish()
    rows = [PLANTED_PATH, ".claude/tools/b.py"]
    with _fixture() as path:
        body, journal = _message_for(publish, path, rows, {}, {}, shared_files={PLANTED_PATH: b"echo ok\n"})
    assert f"- {PLANTED_PATH} (M)" in body, body
    assert journal["message_withheld"] == [], journal["message_withheld"]
    with _fixture() as path:  # the same row with the path absent from the shared tree is the owner's text
        body, journal = _message_for(publish, path, rows, {}, {})
    assert PLANTED_PATH not in body, body
    assert [(e["part"], e["hit_kinds"]) for e in journal["message_withheld"]] == [("row", ["owner_words"])]


def test_an_owner_prompt_run_in_a_why_line_stays_withheld_when_the_tree_holds_paths() -> None:
    publish = _load_publish()
    with _fixture() as path:
        body, journal = _message_for(
            publish, path, [PLANTED_PATH, ".claude/tools/b.py"], {},
            {".claude/tools/b.py": PLANTED_PROSE}, shared_files={PLANTED_PATH: b"echo ok\n"})
    assert PLANTED_PROSE not in body, body
    assert f"- {PLANTED_PATH} (M)" in body, body
    assert [(e["part"], e["row"], e["hit_kinds"]) for e in journal["message_withheld"]] == [
        ("why", ".claude/tools/b.py", ["owner_words"])], journal["message_withheld"]


def test_the_pr_body_withholds_what_the_leak_gate_refuses_and_returns_what_it_dropped() -> None:
    publish = _load_publish()
    named = f".claude/tests/fixtures/session_lineage/{PLANTED_SESSION}.jsonl"
    rows = [named, ".claude/tools/b.py"]
    with _fixture() as path:
        with _planted_login(publish, path):
            root = path / "consumer"
            root.mkdir(parents=True, exist_ok=True)
            _seed_project_subsystems(root)
            _write(root / ".claude" / "baseline.lock.json", json.dumps({"baseline_repo": "", "files": {}}).encode())
            profile = _message_profile(publish, root, public_text="")
        body = path / "pr.md"
        steps = [{"name": "scrub", "evidence": f"hit in {PLANTED_SESSION[:8]}"},
                 {"name": "validate", "evidence": "ok"}]
        carried = [f"- {named}: judged aaaaaaaa, carried to bbbbbbbb"]
        dropped = publish._write_pr_body(body, "id1", {"kind": "commit", "repo": "r", "commit": "x"}, rows, steps,
                                         carried, {named: {"op": "D"}, ".claude/tools/b.py": {"op": "M"}}, "label",
                                         [{"part": "row", "row": named, "hit_kinds": ["session_id"]}], profile=profile)
        text = body.read_text(encoding="utf-8")
    assert PLANTED_SESSION not in text and PLANTED_SESSION[:8] not in text, text
    assert "- .claude/tools/b.py (M)" in text and "- validate: ok" in text, text
    assert sorted(e["part"] for e in dropped) == ["carried", "name", "row", "step"], dropped


def test_publish_message_withholds_identity_lines_and_names_the_consumer_label() -> None:
    """The message enters the shared baseline's history: the source is the hashed consumer label,
    never the local checkout path, and any free-text line the identity profile flags is left out
    and recorded in the journal -- its text never reaching either the commit body or the PR body."""
    publish = _load_publish()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _planted_login(publish, root):
            _seed_project_subsystems(root)
            lock = {"baseline_repo": "git@example.invalid:org/baseline.git",
                    "substitutions": {"acme": "ZenithOrb"}}
            _write(root / ".claude" / "baseline.lock.json", json.dumps(lock).encode())
            profile = _message_profile(publish, root, public_text="")
            label = publish.baseline_identity._consumer_label(lock["baseline_repo"], root.name)
        sha = "f" * 40
        repo = str(root / "source")
        ledger = root / ".claude" / "autolearn_outcomes.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"date": "2026-11-02", "session": "s", "target": ".claude/tools/a.py",
             "signal": "x", "recommended": "apply", "outcome": "applied",
             "reason": "rename ZenithOrb everywhere"},
            {"date": "2026-11-02", "session": "s", "target": ".claude/tools/b.py",
             "signal": "y", "recommended": "apply", "outcome": "applied",
             "reason": "clean reason"},
        ]
        ledger.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")
        journal = {
            "id": "20260101T000000Z-bbbbbbbb",
            "source": {"kind": "commit", "repo": repo, "commit": sha},
            "rows_published": [".claude/tools/a.py", ".claude/tools/b.py"],
            "row_meta": {".claude/tools/a.py": {"op": "M"}, ".claude/tools/b.py": {"op": "A"}},
        }
        with _planted_git(publish, replies={("log", "-1", "--format=%s", sha): b"feat: ship ZenithOrb to the guild"}):
            title, body = publish._publish_message(root, journal, profile, label)
            pr_body = root / "pr.md"
            publish._write_pr_body(pr_body, journal["id"], journal["source"], journal["rows_published"],
                                   [], [], journal["row_meta"], label, journal["message_withheld"], profile=profile)
            text = pr_body.read_text(encoding="utf-8")
    assert f"commit {label} @ {sha}" in body, body
    assert repo not in body, body
    assert "ZenithOrb" not in body, body
    assert "Source subject:" not in body, body
    assert "- .claude/tools/a.py (M)" in body and "- .claude/tools/b.py (A)" in body, body
    assert ".claude/tools/b.py: clean reason" in body, body
    assert "rename" not in body, body
    assert [entry["row"] for entry in journal["message_withheld"]] == [
        "source_subject", ".claude/tools/a.py"], journal["message_withheld"]
    assert all(entry["hit_kinds"] for entry in journal["message_withheld"]), journal["message_withheld"]
    assert label in text and repo not in text and "ZenithOrb" not in text, text
    assert "2 withheld" in text and "source_subject" in text and ".claude/tools/a.py" in text, text


def _replay_runs(outcomes):
    calls = []

    def _run(cmd, *args, **kwargs):
        calls.append(cmd if isinstance(cmd, str) else list(cmd))
        code, err = outcomes[min(len(calls), len(outcomes)) - 1]
        return subprocess.CompletedProcess(cmd, code, stdout=b"[]", stderr=err)

    return _run, calls


def _with_replay(outcomes, call):
    from unittest import mock
    publish = _load_publish()
    run, calls = _replay_runs(outcomes)
    with mock.patch.object(publish.sync, "NETWORK_RETRY_DELAYS", (0, 0), create=True), \
            mock.patch.object(subprocess, "run", run), \
            mock.patch.object(publish, "_resolve_gh", lambda: "gh"), \
            contextlib.redirect_stderr(io.StringIO()):
        return publish, calls, call(publish)


def test_a_push_that_resets_once_is_retried() -> None:
    _p, calls, result = _with_replay(
        [(128, _RESET_STDERR), (0, b"")],
        lambda publish: publish._git(Path("wt"), ["push", "-q", "-f", "origin", "HEAD:refs/heads/b"]))
    assert result.returncode == 0 and len(calls) == 2, calls


def test_gh_pr_create_is_never_retried() -> None:
    _p, calls, result = _with_replay(
        [(1, _RESET_STDERR)],
        lambda publish: publish._gh(Path("wt"), ["pr", "create", "--head", "b", "--base", "main"]))
    assert result.returncode == 1 and len(calls) == 1, calls


def test_gh_pr_checks_is_retried_on_a_reset() -> None:
    _p, calls, result = _with_replay(
        [(1, _RESET_STDERR), (0, b"")],
        lambda publish: publish._gh(Path("wt"), ["pr", "checks", "url", "--json", "name,state"]))
    assert result.returncode == 0 and len(calls) == 2, calls


def test_a_gh_read_that_times_out_is_retried() -> None:
    from unittest import mock
    publish = _load_publish()
    calls = []

    def _run(cmd, *args, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"[]", stderr=b"")

    with mock.patch.object(publish.sync, "NETWORK_RETRY_DELAYS", (0, 0)), \
            mock.patch.object(subprocess, "run", _run), \
            mock.patch.object(publish, "_resolve_gh", lambda: "gh"), \
            contextlib.redirect_stderr(io.StringIO()):
        result = publish._gh(Path("wt"), ["pr", "checks", "url", "--json", "name,state"])
    assert result.returncode == 0 and len(calls) == 2, calls


def test_gh_carries_the_network_timeout() -> None:
    from unittest import mock
    seen = []

    def _run(cmd, *args, **kwargs):
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    publish = _load_publish()
    with mock.patch.object(subprocess, "run", _run), mock.patch.object(publish, "_resolve_gh", lambda: "gh"):
        publish._gh(Path("wt"), ["pr", "view", "url"])
    assert len(seen) == 1 and seen[0] and seen[0] > 0, seen


def test_gh_api_post_is_never_retried_and_api_get_is() -> None:
    _p, calls, result = _with_replay(
        [(1, _RESET_STDERR)],
        lambda publish: publish._gh(Path("wt"), ["api", "-X", "POST", "repos/o/r/x"]))
    assert len(calls) == 1, calls
    _p, calls, result = _with_replay(
        [(1, _RESET_STDERR), (0, b"")],
        lambda publish: publish._gh(Path("wt"), ["api", "repos/o/r/x"]))
    assert len(calls) == 2, calls


def test_unknown_check_bucket_fails_step_six_closed() -> None:
    # A bucket outside pass/skipping/pending (missing, or one gh adds later) is not a green verdict.
    publish = _load_publish()
    for record in ({"name": "baseline", "state": "ODD", "bucket": "mystery"}, {"name": "baseline", "state": "ODD"}):
        answer = subprocess.CompletedProcess([], 0, json.dumps([record]).encode(), b"")
        original = publish._gh
        publish._gh = lambda _cwd, _args, answer=answer: answer
        try:
            green, detail = publish._wait_for_checks(Path("."), "https://example.invalid/pr/1")
        finally:
            publish._gh = original
        assert green is False and "baseline" in detail, (record, green, detail)


def test_publishing_a_binary_row_records_the_sha_of_its_bytes() -> None:
    """update-lock and check read a binary row through the engine's binary reader, never a UTF-8 decode."""
    rel = ".claude/tools/grammar.wasm"
    old = b"\x00asm\x01\x00\x00\x00old"
    new = b"\x00asm\x01\x00\x00\x00\r\n\r\xff\xfe\x80" + bytes(range(256))
    with _fixture() as path:
        remote, _baseline_commit, root = _seed_commit_fixture(path, rel, old, new)
        source_commit = _branch_sha(root)
        publish = _load_publish()
        env = _install_fake_gh(path)
        with _patched_env(env):
            journal = publish.run(root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                                  [rel], [], False, True, None)
        steps = _field(journal, "steps")
        assert all(step["status"] == "green" for step in steps), steps
        assert _git(remote, "show", "main:template/" + rel) == new
        row = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))["files"][rel]
        assert row["hash"] == hashlib.sha256(new).hexdigest(), row


def test_binary_bytes_survive_the_publish_copy() -> None:
    # The first binary row (a WASM grammar) grew 5.35 MB to 6.19 MB: line endings and UTF-8 replacement
    # rewrote it, and the consumer's checksum then failed.
    publish = _load_publish()
    binary = b"\x00asm\x01\x00\x00\x00\r\n\r\xff\xfe\x80" + bytes(range(256))
    assert publish._lf(binary) == binary
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "grammar.wasm"
        publish._write_lf(target, binary)
        assert target.read_bytes() == binary
    assert publish._lf(b"a\r\nb\rc") == b"a\nb\nc"


def test_only_the_full_battery_child_asks_for_reused_passes() -> None:
    publish = _load_publish()
    with _fixture() as path:
        worktree = _validate_fixture(path, with_tests=True)
        seen: dict[str, dict] = {}

        def fake_run(_worktree, _args, label, env=None):
            seen[label] = dict(env or {})
            return f"{label} ok"

        publish._run_python_args = fake_run
        publish._battery_counts_match = lambda worktree: None
        publish._validate(worktree, [], True)
        assert seen["harness_tests.py"].get("HARNESS_REUSE_PASSES") == "1", seen
        seen.clear()
        publish._validate(worktree, [{"relpath": ".claude/commands/doc.md", "kind": "lock", "op": "M"}], False)
        assert not [label for label in seen if label.startswith("harness_tests.py")], seen


def main() -> int:
    """Every case, or this shard's share when the pool selected one."""
    cases = [
        test_open_only_opens_the_pr_before_the_land_and_the_merge_waits_for_it,
        test_open_only_is_a_resume_flag_and_excludes_dry_run,
        test_only_the_full_battery_child_asks_for_reused_passes,
        test_binary_bytes_survive_the_publish_copy,
        test_publishing_a_binary_row_records_the_sha_of_its_bytes,
        test_unknown_check_bucket_fails_step_six_closed,
        test_pr_body_lists_each_carried_row,
        test_publish_commit_message_names_rows_subject_and_ledger_reason,
        test_publish_identity_uses_transaction_pin_not_cache_head,
        test_publish_profile_carries_the_leak_index_over_the_pinned_public_tree,
        test_a_why_line_naming_a_session_id_is_withheld_and_journaled,
        test_a_deleted_row_named_by_a_session_id_is_withheld_and_counted,
        test_a_row_path_the_public_tree_holds_is_no_owner_words_hit,
        test_an_owner_prompt_run_in_a_why_line_stays_withheld_when_the_tree_holds_paths,
        test_the_pr_body_withholds_what_the_leak_gate_refuses_and_returns_what_it_dropped,
        test_publish_message_withholds_identity_lines_and_names_the_consumer_label,
        test_validate_leaves_the_battery_to_ci_unless_the_flag_asks,
        test_battery_mode_is_full_only_on_the_flag,
        test_unflagged_validate_runs_no_root_proof_and_no_battery,
        test_validate_reports_every_red_in_one_evidence_string,
        test_validate_shares_slots_with_battery_and_times_each_task,
        test_validate_lists_two_red_checks_and_a_red_battery_in_one_error,
        test_a_finished_publish_removes_its_worktree_and_a_dry_run_keeps_it,
        test_sweep_removes_terminal_and_journalless_worktrees_and_keeps_a_live_one,
        test_abandon_releases_the_worktree_and_resume_refuses_the_journal,
        test_an_abandoned_journal_never_blocks_a_fresh_publication,
        test_abandon_closes_the_journals_open_pr_and_leaves_a_closed_one,
        test_cli_abandon_marks_the_journal_and_removes_its_worktree,
        test_cli_sweep_removes_terminal_journalless_worktrees,
        test_publish_renames_project_identifiers_without_touching_the_local_file,
        test_journal_and_lock_writes_wait_out_a_reader_holding_the_target,
        test_tracer_publishes_one_row_to_fixture_remote,
        test_collect_without_rows_takes_only_push_verdicts,
        test_collect_publishes_a_committed_deletion_of_a_push_row,
        test_publish_classify_lists_exactly_what_the_candidates_command_lists,
        test_materialize_keeps_a_100755_source_entry_executable,
        test_materialize_writes_removes_and_stages_every_row_in_one_call_and_returns_its_head,
        test_materialize_stages_a_judged_row_the_baseline_gitignore_matches,
        test_materialize_writes_source_bytes_unsubstituted,
        test_materialize_renders_the_template_composed_output_after_its_input,
        test_materialize_records_new_row_layers_and_regenerates_manifest,
        test_materialize_records_a_layer_move_for_an_existing_row,
        test_materialize_records_no_entry_for_an_unmoved_existing_row,
        test_materialize_refuses_a_new_row_without_a_layer_before_creating_the_worktree,
        test_worktree_source_refuses_a_new_row_without_a_layer_before_creating_the_worktree,
        test_worktree_source_records_a_layered_new_row,
        test_worktree_source_takes_a_new_row_layer_its_own_layer_entries_record,
        test_worktree_source_takes_a_new_row_layer_its_manifest_records,
        test_worktree_source_layers_outrank_the_consumer_lock,
        test_a_behind_author_worktree_absorbs_the_pinned_baseline,
        test_a_worktree_publish_records_the_head_its_absorb_left,
        test_publication_commit_carries_a_message_past_the_command_line_limit,
        test_local_merge_refuses_remote_url,
        test_no_ci_refuses_when_workflow_exists,
        test_step_failures_1_through_5_leave_fixture_main_unchanged,
        test_dry_run_then_resume_continues_at_step_six_and_records_owner_confirmed,
        test_a_red_dry_run_is_redone_as_a_dry_run_before_the_owner_confirms,
        test_a_journal_red_at_classify_resumes_through_classify,
        test_abbreviated_commit_source_resumes_instead_of_deadlocking,
        test_repeat_publish_prints_already_published,
        test_repeat_incomplete_same_baseline_refuses_naming_resume,
        test_repeat_incomplete_older_baseline_records_supersedes,
        test_resume_finds_and_reuses_pr_after_crash_before_pr_url_written,
        test_gh_pr_merge_then_fail_marks_step_red_then_resume_completes,
        test_ci_checks_not_yet_registered_are_waited_for,
        test_pending_checks_are_polled_until_green,
        test_unreadable_poll_answers_are_polled_again,
        test_unreadable_poll_answers_fail_step_six_after_the_wait,
        test_ci_red_checks_record_the_ci_run_url,
        test_a_red_non_required_lane_does_not_refuse_the_merge,
        test_a_red_required_check_still_refuses_the_merge,
        test_ci_checks_that_never_register_fail_step_six_after_the_wait,
        test_baseline_moved_before_merge_marks_step_red_and_fresh_publish_supersedes,
        test_publish_reads_the_check_state_of_the_rows_it_ships,
        test_publish_refuses_a_shipped_row_the_baseline_moved_since_its_base,
        test_publish_refuses_a_shipped_row_whose_bound_proof_stays_behind,
        test_a_forked_bound_proof_left_behind_passes_step_one,
        test_a_decline_is_recorded_where_a_later_publish_reads_it_and_holds_for_that_upstream_only,
        test_a_publish_that_reaches_upstream_clears_the_decline,
        test_resume_redoes_steps_after_deleted_worktree,
        test_step_keeps_the_red_attempt_when_it_reruns_green,
        test_corrupt_journal_resume_exits_nonzero,
        test_from_worktree_refuses_dirty_foreign_sibling_and_nested,
        test_absorb_keeps_a_later_author_edit_and_deletion_and_carries_the_publish_rows,
        test_absorb_stops_on_a_publish_change_that_conflicts_with_a_later_author_edit,
        test_author_history_never_publishes_ancestor_token,
        test_from_worktree_publishes_root_files_and_lock_rows,
        test_publish_strips_memory_provenance_keys_from_the_published_file,
        test_battery_count_mismatch_is_detected,
        test_diff_records_parses_copy_as_addition_only,
        test_from_worktree_publishes_every_diff_record_including_root_config_files,
        test_publish_does_not_alter_cache_clone_shared_identity,
        test_worktree_source_leaves_hash_for_consumer_pull_when_out_of_sync,
        test_publish_refuses_malformed_adaptation_contract_fresh_run,
        test_publish_resume_refuses_malformed_adaptation_contract,
        test_published_forked_row_records_tracked_not_forked,
        test_published_local_row_records_tracked_not_local,
        test_a_direct_run_plants_its_own_login_and_home,
        test_scrub_honors_the_hits_a_judge_accepted_on_each_row,
        test_upstream_deletion_keeps_the_row_of_a_file_the_consumer_still_holds,
        test_update_lock_keeps_a_verdict_judged_while_the_publish_ran,
        test_worktree_deletion_leaves_every_row_for_the_consumer_pull,
        test_full_battery_upgrade_refuses_a_published_journal,
        test_a_push_that_resets_once_is_retried,
        test_gh_pr_create_is_never_retried,
        test_gh_pr_checks_is_retried_on_a_reset,
        test_a_gh_read_that_times_out_is_retried,
        test_gh_carries_the_network_timeout,
        test_gh_api_post_is_never_retried_and_api_get_is,
    ]
    # The fixtures run a copied harness_tests.py, which takes machine slots; peers holding the shared
    # ones starved a case for minutes. Case processes inherit this slot dir.
    slots = tempfile.mkdtemp(prefix="publish_slots_")
    os.environ["HARNESS_SLOT_DIR"] = slots
    try:
        _baseline_seed()  # case processes copy the committed baseline and the Git layout it warms
        return run_cases(cases)
    finally:
        shutil.rmtree(slots, ignore_errors=True)



def test_upstream_deletion_keeps_the_row_of_a_file_the_consumer_still_holds() -> None:
    """An upstream `D` drops the lock row only when the consumer's file is gone too.

    A file the baseline stops shipping stays this project's own while it exists here: a row
    already `local` keeps its fields, and a `tracked` row becomes `local`. Dropping either leaves
    an on-disk `.claude/` file with no row, which the commit guard refuses.
    """
    publish = _load_publish()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        held_local = ".claude/commands/held_local.md"
        held_tracked = ".claude/commands/held_tracked.md"
        gone = ".claude/commands/gone.md"
        for rel in (held_local, held_tracked):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x\n", encoding="utf-8")
        _write_lock(root, {"schema": 2, "files": {
            held_local: {"status": "local", "layer": "coding"},
            held_tracked: {"status": "tracked", "layer": "pure"},
            gone: {"status": "tracked", "layer": "pure"},
        }})
        records = [{"kind": "lock", "relpath": rel, "op": "D"} for rel in (held_local, held_tracked, gone)]
        publish._update_lock(root, records, root, "after", {"kind": "commit"})
        files = _read_lock(root)["files"]
        assert files.get(held_local) == {"status": "local", "layer": "coding"}, files.get(held_local)
        assert files.get(held_tracked, {}).get("status") == "local", files.get(held_tracked)
        assert "hash" not in files.get(held_tracked, {}), files.get(held_tracked)
        assert gone not in files, files.get(gone)


def _write_lock(root: Path, lock: dict) -> None:
    path = root / ".claude" / "baseline.lock.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lock), encoding="utf-8")


def _read_lock(root: Path) -> dict:
    return json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))


def test_update_lock_keeps_a_verdict_judged_while_the_publish_ran() -> None:
    """The lock step applies its rows to the lock as it is on disk when the step runs.

    A publish runs for many minutes; a `judge` in that window writes the lock. A step that saves
    the snapshot it loaded at publish start erases that verdict.
    """
    publish = _load_publish()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gone, other = ".claude/commands/gone.md", ".claude/commands/other.md"
        at_start = {"schema": 2, "files": {
            gone: {"status": "tracked", "layer": "pure", "hash": "h", "judged": None},
            other: {"status": "tracked", "layer": "pure", "hash": "h", "judged": None},
        }}
        _write_lock(root, at_start)
        judged = json.loads(json.dumps(at_start))
        judged["files"][other]["judged"] = {"verdict": "push", "sha": "s2"}
        _write_lock(root, judged)
        records = [{"kind": "lock", "relpath": gone, "op": "D"}]
        publish._update_lock(root, records, root, "after", {"kind": "commit"})
        files = _read_lock(root)["files"]
        assert gone not in files, files
        assert files[other]["judged"] == {"verdict": "push", "sha": "s2"}, files[other]


def test_worktree_deletion_leaves_every_row_for_the_consumer_pull() -> None:
    """A `--from-worktree` upstream `D` changes no lock row.

    The consumer's copy is pre-publication content, so its own `pull` decides: an unmodified file
    is retired (file and row), a modified one is kept as `local`, and a missing one loses its row.
    Rewriting the row here would hide the deletion from that pull.
    """
    publish = _load_publish()

    def rows() -> dict:
        return {"files": {
            ".claude/commands/held_local.md": {"status": "local", "layer": "coding"},
            ".claude/commands/held_tracked.md": {"status": "tracked", "layer": "pure"},
            ".claude/commands/gone.md": {"status": "tracked", "layer": "pure"},
        }}

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for rel in (".claude/commands/held_local.md", ".claude/commands/held_tracked.md"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x\n", encoding="utf-8")
        _write_lock(root, {"schema": 2, **rows()})
        records = [{"kind": "lock", "relpath": rel, "op": "D"} for rel in rows()["files"]]
        publish._update_lock(root, records, root, "after", {"kind": "worktree"})
        assert _read_lock(root)["files"] == rows()["files"], _read_lock(root)


def test_publish_renames_project_identifiers_without_touching_the_local_file() -> None:
    """A lock substitution renames an identifier in the PUBLISHED copy while the source keeps it.

    This is the mechanism that makes genericising the source unnecessary: `reverse_for` maps the
    real name to the published one on the way up, `forward_for` maps it back on the way down, so
    the consumer's own rules keep citing classes that exist.
    """
    rel = ".claude/tools/fixture_rename.py"
    local_content = b"# FixtureWidget is the family root\nvalue = 'fixture'\n"
    substitutions = {"GenericWidget": "FixtureWidget"}
    publish = _load_publish()
    with _fixture() as path:
        root = _write_consumer_root(
            path, _planted_lock_doc("b" * 40, {rel: {"status": "tracked", "layer": "pure"}},
                                    substitutions=substitutions),
            files={rel: local_content})
        record = {"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                  "kind": "lock", "op": "A", "content": local_content}
        evidence, worktree = _run_planted_scrub(publish, root, path, [record],
                                                {"substitutions": substitutions, "files": {}})
        published = (worktree / "template" / rel).read_bytes()
        assert b"GenericWidget" in published, published
        assert b"FixtureWidget" not in published, published
        assert (root / rel).read_bytes() == local_content, "the local file must keep the real name"
        assert "identity scan" not in evidence, evidence


def test_published_forked_row_records_tracked_not_forked() -> None:
    """A forked row judged `push` is upstream's content once step 7 has rewritten its hash,
    so the row is no longer a fork. Leaving `status: forked` there makes the next
    `check --strict` report `forked-upstream-moved`: the recorded `base` can no longer match a
    baseline that now carries this very content -- a clean publication that reads as drift."""
    _assert_published_row_records_tracked("forked")


def test_published_local_row_records_tracked_not_local() -> None:
    """A `local` row judged `push` ships upstream; left `local`, the next `check --strict`
    reads it as local-shadows-upstream against the baseline that now carries it."""
    _assert_published_row_records_tracked("local")


def _assert_published_row_records_tracked(status: str) -> None:
    rel = ".claude/tools/fixture_%s.py" % status
    local = b"value = 'fixture'\n"
    base_pin, source_sha, after = "b" * 40, "f" * 40, "c" * 40
    publish = _load_publish()
    with _fixture() as path:
        entry = {"status": status, "layer": "pure", "hash": _sha(local),
                 "judged": {"sha": _sha(local), "verdict": "push", "at": "t"}}
        if status == "forked":
            entry["base"] = base_pin
        root = _write_consumer_root(path, _planted_lock_doc(base_pin, {rel: entry}), files={rel: local})
        records = [{"relpath": rel, "source_path": rel, "dest_path": "template/" + rel,
                    "kind": "lock", "op": "A"}]
        objects = {f"{after}:template/{rel}": local, f"{source_sha}:{rel}": local}
        with _planted_git(publish, objects=objects,
                          replies={("diff", "--name-only", base_pin, after, "--", "template/"):
                                   ("template/" + rel + "\n").encode()}):
            publish._update_lock(root, records, Path(root), after, {"kind": "commit"})
        updated = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        row = updated["files"][rel]
        assert row["status"] == "tracked", (
            "a published row now holds upstream's content; leaving it `%s` makes the "
            "next check read it as drift: %r" % (status, row)
        )
        assert "base" not in row, row
        # Publish is the one tool that knows the row settled: its `push` verdict goes, so the
        # next publish does not collect the same row again.
        assert (row.get("judged") or {}).get("verdict") != "push", row
        again = publish._collect(
            root, {"kind": "commit", "repo": str(root), "commit": source_sha},
            None, updated, None, "unused")
        assert again == [], again


if __name__ == "__main__":
    sys.exit(main())
