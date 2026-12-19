#!/usr/bin/env python3
"""Re-runnable S1 proofs for the baseline sync object-store and write seams.

    python3 .claude/tests/test_baseline_sync.py
"""
from __future__ import annotations

import re
import ast
import atexit
import contextlib
import importlib.util
import io
import json
import tarfile
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parents[1] / "tools" / "baseline_sync.py"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
# The runner stores the engine and its children read (recorded durations, passes, growth) are this proof's own: the
# live ones sit under the repository's git dir, and a read there keys every pass on the whole repository state.
_STAMP_DIR = tempfile.mkdtemp(prefix="baseline_sync_stamp_")
atexit.register(shutil.rmtree, _STAMP_DIR, True)
os.environ["HARNESS_TEST_STAMP"] = os.path.join(_STAMP_DIR, "harness_tests_stamp.json")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _hook_call  # noqa: E402
from _baseline_fixture import (  # noqa: E402
    RESET_STDERR as _RESET_STDERR, adaptation_contract_scenarios as _adaptation_contract_scenarios,
    adaptation_json_path as _adaptation_json_path, baseline_one as _baseline_one,
    baseline_two as _baseline_two, clone as _clone, consumer as _consumer, env as _env, lock as _lock,
    planted_reads as _planted_reads, seed_project_subsystems as _seed_project_subsystems, sha as _sha,
    skill_md_path as _skill_md_path, write as _write, write_baseline_stubs as _write_baseline_stubs,
    write_json as _write_json,
)
from _case_pool import run_cases  # noqa: E402
from _git_fixture import (  # noqa: E402
    bare_remote as _remote, branch_sha as _branch_sha, commit_all as _commit, git as _git, init_repo as _init_repo,
    push_main as _push, scratch as _fixture,
)
import _git_fixture  # noqa: E402



def _names(token, text):
    """True when `text` names `token` as a whole word or path, so `pull` never matches inside `pulled`."""
    return re.search(r"(?<![\w-])" + re.escape(token) + r"(?![\w-])", text) is not None

def _run(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return _run_env(root, _env(root), *args)


def _run_env(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[bytes]:
    """The engine's CLI in this process: its decisions (exit code, streams, the files it writes) do not depend on a
    fresh interpreter, and the spawn was 40% of the proof's spawn time. `_run_spawned` keeps the interpreter in."""
    code, out, err, _ = _hook_call.call(ENGINE, "", env=env, cwd=root, argv=args, script=True)
    return subprocess.CompletedProcess([str(ENGINE), *args], code, out.encode("utf-8"), err.encode("utf-8"))


def _run_spawned(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """The engine as the client starts it, for a case whose subject is the process: its raw output stream."""
    return subprocess.run(
        [sys.executable, str(ENGINE), *args], cwd=root, env=_env(root),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def _json_output(result: subprocess.CompletedProcess[bytes]) -> dict:
    text = result.stdout.decode("utf-8", errors="replace")
    return json.loads(text)


def _assert_lf(path: Path) -> None:
    if path.is_file():
        assert b"\r" not in path.read_bytes(), f"CRLF in {path.name}"


def _engine_imports() -> list[Path]:
    """The `tools/` modules `baseline_sync.py` imports at module level, transitively: what a fixture holding a copy
    of the engine must hold too, for that copy to start. A fixture that copies every module instead pays the pull a
    whole-tree scan of files its rows never name (~35 ms a file, measured)."""
    modules = {path.stem: path for path in ENGINE.parent.glob("*.py")}
    found, pending = {}, ["baseline_sync"]
    while pending:
        name = pending.pop()
        path = modules.get(name)
        if name in found or path is None:
            continue
        found[name] = path
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Import):
                pending += [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                pending.append(node.module.split(".")[0])
    found.pop("baseline_sync", None)
    return sorted(found.values())


def _load_engine():
    spec = importlib.util.spec_from_file_location("baseline_sync_under_test", ENGINE)
    assert spec and spec.loader, "baseline sync target could not be loaded"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_publish():
    publish = ENGINE.parent / "baseline_publish.py"
    assert publish.is_file(), "publication target is missing"
    spec = importlib.util.spec_from_file_location("baseline_publish_under_test", publish)
    assert spec and spec.loader, "publication target could not be loaded"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_row_status_matches_a_files_key_case_insensitively() -> None:
    engine = _load_engine()
    lock = {"files": {".claude/tools/Alpha.py": {"status": "local"},
                      ".claude/tools/plain.py": {"status": "tracked"},
                      ".claude/tools/default.py": {}}}
    assert engine.row_status(lock, ".claude/tools/plain.py") == "tracked"
    assert engine.row_status(lock, ".claude/tools/default.py") == "tracked"
    assert engine.row_status(lock, ".claude/tools/alpha.py") == "local"
    assert engine.row_status(lock, ".claude/tools/unlisted.py") is None
    assert engine.row_status({"files": {}, "never_ship": [".claude/work/"]}, ".claude/work/x.py") == "local"


def test_object_store_read_ignores_worktree_deletion() -> None:
    rel = ".claude/tools/fixture.py"
    with _fixture() as path:
        remote, commit, _ = _baseline_one(path, rel, b"value = 'upstream'\n")
        checkout = _clone(remote, path / "checkout")
        (checkout / "template" / rel).unlink()
        root = _consumer(path, remote, "main", rel, b"value = 'upstream'\n")
        result = _run(root, "check", "--json", "--baseline-dir", str(checkout))
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        data = _json_output(result)
        assert data["baseline_commit"] == commit
        assert data["results"][rel] == "in-sync"


def test_shallow_clone_fetches_pinned_sha() -> None:
    rel = ".claude/tools/fixture.py"
    with _fixture() as path:
        remote, first, second = _baseline_two(
            path, rel, b"value = 'first'\n", b"value = 'second'\n"
        )
        root = _consumer(path, remote, first, rel, b"value = 'first'\n")
        cache = root / ".claude" / ".cache" / "baseline-repo"
        _clone(remote, cache, shallow=True)
        assert _git(cache, "rev-parse", "--is-shallow-repository").strip() == b"true"
        result = _run(root, "check", "--json")
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        data = _json_output(result)
        assert data["baseline_commit"] == first
        assert data["results"][rel] == "in-sync"
        assert data["baseline_commit"] != second


def test_missing_upstream_exits_nonzero() -> None:
    rel = ".claude/tools/missing.py"
    with _fixture() as path:
        remote, commit, _ = _baseline_one(path, ".claude/tools/other.py", b"other = 1\n")
        checkout = _clone(remote, path / "checkout")
        root = _consumer(path, remote, commit, rel, b"missing = 1\n")
        bare = _run(root, "update-lock", "--baseline-dir", str(checkout))
        assert bare.returncode == 2 and "relpaths" in _out(bare), _out(bare)
        for operation in (("diff", rel), ("update-lock", rel)):
            result = _run(root, *operation, "--baseline-dir", str(checkout))
            output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            assert result.returncode == 1, " ".join(operation) + ": " + output
            assert rel in output, " ".join(operation) + ": " + output
        # A tracked row the baseline never shipped is not a removal: pull keeps the project's file.
        pull = _run(root, "pull", rel, "--baseline-dir", str(checkout))
        assert pull.returncode == 0, _out(pull)
        assert (root / rel).exists() and _load_lock(root)["files"][rel]["status"] == "local", _out(pull)


def test_interrupted_lock_write_keeps_old_lock() -> None:
    with _fixture() as path:
        root = path / "consumer"
        (root / ".claude").mkdir(parents=True)
        lock_path = root / ".claude" / "baseline.lock.json"
        before = b'{"old": true}\n'
        lock_path.write_bytes(before)
        module = _load_engine()
        assert hasattr(module, "os"), "atomic lock writer has no os.replace seam"
        original = module.os.replace

        def interrupt(_source, _destination):
            raise OSError("simulated interruption")

        module.os.replace = interrupt
        try:
            try:
                module.save_lock(root, {"new": True})
            except OSError:
                pass
        finally:
            module.os.replace = original
        assert lock_path.read_bytes() == before


def test_v2_init_refuses_lock_created_during_mutex() -> None:
    rel = ".claude/tools/init_race.py"
    content = b"value = 1\n"
    with _fixture() as path:
        remote, _seed_commit, work = _baseline_one(path, rel, content)
        manifest = {"version": 2, "files": [{"path": rel, "layer": "pure", "sync": "auto"}]}
        _write(work / "baseline.manifest.json", (json.dumps(manifest) + "\n").encode())
        _commit(work, "manifest")
        _git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
        checkout = _clone(remote, path / "checkout")

        root = path / "init-race-consumer"
        _init_repo(root)
        _write(root / rel, content)

        module = _load_engine()
        init_lock = {"baseline_repo": str(remote), "baseline_ref": "main"}
        source = module.ensure_baseline(init_lock, root, str(checkout))
        lock_path = root / module.LOCK_RELPATH
        assert not lock_path.exists()
        racer_bytes = b'{"schema": 2, "files": {}, "sentinel": "racer"}\n'
        original_lock_mutex = module.lock_mutex

        def racing_lock_mutex(root_arg):
            # Simulate a peer process creating the lock between v2_init's
            # pre-check and its mutex-held write.
            if not lock_path.exists():
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                lock_path.write_bytes(racer_bytes)
            return original_lock_mutex(root_arg)

        module.lock_mutex = racing_lock_mutex
        try:
            raised = False
            try:
                module.v2_init(root, str(checkout), str(remote), "main", {}, ["pure", "coding", "godot"], source, False)
            except module.BaselineError as exc:
                raised = True
                assert "already exists" in str(exc) or "read-only" in str(exc), str(exc)
        finally:
            module.lock_mutex = original_lock_mutex
            source.close()
        assert raised, "v2_init did not refuse a lock created inside the mutex window"
        assert lock_path.read_bytes() == racer_bytes, "v2_init clobbered a racer's lock without --force"


def test_in_profile_null_project_and_v1_layer() -> None:
    module = _load_engine()
    v2_layers = ["pure", "coding", "godot"]
    # null is the only layer every profile includes, v1 or v2.
    assert module.in_profile({"layer": None}, ["pure"]) is True
    assert module.in_profile({}, ["pure"]) is True
    # A layer present in the requested profile is always included.
    assert module.in_profile({"layer": "pure"}, v2_layers) is True
    assert module.in_profile({"layer": "pure"}, ["coding"]) is False
    # "project" is a local-row marker, never a wildcard, on the v2 path
    # or the v1 path.
    assert module.in_profile({"layer": "project"}, v2_layers) is False
    assert module.in_profile({"layer": "project"}, v2_layers, legacy_v1=True) is False
    # A v1 lock's pre-v2 layer name (e.g. "universal") is excluded on the
    # default (v2) path, and included only when the caller marks the read
    # as the v1-lock path.
    assert module.in_profile({"layer": "universal"}, v2_layers) is False
    assert module.in_profile({"layer": "universal"}, v2_layers, legacy_v1=True) is True


def test_stdout_bytes_have_no_crlf() -> None:
    rel = ".claude/tools/fixture.py"
    content = b"value = 'one'\n"
    with _fixture() as path:
        remote, commit, work = _baseline_one(path, rel, content)
        manifest = {"version": 2, "files": [{"path": rel, "layer": "pure", "sync": "auto"}]}
        _write(work / "baseline.manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
        _commit(work, "manifest")
        _git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
        checkout = _clone(remote, path / "checkout")
        root = _consumer(path, remote, "main", rel, content)
        # The property is the transport: every command shares `main`'s `_force_lf_stream` prologue,
        # so one spawned run per writer family holds it for the family. The rest run in process to
        # keep their lock mutations and the lock's LF bytes, with no interpreter start each.
        spawned = {
            ("check", "--json", "--baseline-dir", str(checkout)),   # JSON on stdout
            ("diff", rel, "--baseline-dir", str(checkout)),          # sys.stdout.writelines
            ("pull", rel, "--baseline-dir", str(checkout)),          # print, then the lock writer
        }
        operations = [
            ("check", "--json", "--baseline-dir", str(checkout)),
            ("check", "--baseline-dir", str(checkout)),
            ("diff", rel, "--baseline-dir", str(checkout)),
            ("pull", rel, "--baseline-dir", str(checkout)),
            ("update-lock", rel, "--baseline-dir", str(checkout)),
            ("candidates", "--baseline-dir", str(checkout)),
            ("paths",),
            ("fork", rel),
            ("pull", rel, "--force", "--baseline-dir", str(checkout)),
            ("track", rel),
            ("ignore", rel, "--force"),
        ]
        for operation in operations:
            result = _run_spawned(root, *operation) if operation in spawned else _run(root, *operation)
            output = result.stdout + result.stderr
            if operation in spawned:
                assert b"\r" not in output, f"CRLF from {' '.join(operation)}"
            assert result.returncode == 0, output.decode("utf-8", errors="replace")
            _assert_lf(root / ".claude" / "baseline.lock.json")
        # `checkout/template/<rel>` is no longer written by any op in this list (the
        # retired `materialize` used to write it); nothing here still exercises that path.

        root2 = path / "init-consumer"
        _init_repo(root2)
        _write(root2 / rel, content)
        token = "{{" + "PROJECT_NAME" + "}}"
        result = _run_spawned(
            root2, "init", "--baseline-dir", str(checkout), "--repo", remote.as_uri(),
            "--ref", commit, "--sub", token + "=fixture",
        )
        output = result.stdout + result.stderr
        assert b"\r" not in output, "CRLF from init"
        assert result.returncode == 0, output.decode("utf-8", errors="replace")
        _assert_lf(root2 / ".claude" / "baseline.lock.json")


def test_materialize_is_retired() -> None:
    """R4: `materialize` is retired — it exits 2 naming `publish --dry-run`, before any
    lock read (the retirement is intercepted ahead of `project_root()`/`load_lock`)."""
    with _fixture() as path:
        root = path / "consumer"
        root.mkdir(parents=True, exist_ok=True)
        result = _run(root, "materialize", ".claude/tools/x.py")
        output = result.stdout + result.stderr
        assert result.returncode == 2, output.decode("utf-8", errors="replace")
        assert b"publish --dry-run" in result.stderr, output.decode("utf-8", errors="replace")
        assert b"\r" not in output


def test_author_start_cli_creates_reuses_and_refuses() -> None:
    """§5/§7 `author start`, exercised through the real CLI: a missing session id, a
    fresh worktree, reuse by the same session, and refusal for a worktree another
    session's owner file names."""
    rel = ".claude/tools/fixture.py"
    with _fixture() as path:
        remote, commit, work = _baseline_one(path, rel, b"value = 'x'\n")
        root = path / "consumer"
        _init_repo(root)
        _write(root / rel, b"value = 'x'\n")
        _lock(root, remote, "main", rel, b"value = 'x'\n")
        _commit(root, "consumer")

        env_no_session = _env(root)
        env_no_session.pop("CLAUDE_CODE_SESSION_ID", None)
        missing = subprocess.run(
            [sys.executable, str(ENGINE), "author", "start"],
            cwd=root, env=env_no_session, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert missing.returncode == 2, missing.stderr.decode("utf-8", errors="replace")

        session = "s5cli001-full-session-id"
        env = _env(root)
        env["CLAUDE_CODE_SESSION_ID"] = session
        first = subprocess.run(
            [sys.executable, str(ENGINE), "author", "start"],
            cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert first.returncode == 0, first.stderr.decode("utf-8", errors="replace")
        worktree_path = Path(first.stdout.decode("utf-8", errors="replace").strip())
        assert worktree_path.is_dir(), worktree_path
        assert b"\r" not in first.stdout + first.stderr

        second = subprocess.run(
            [sys.executable, str(ENGINE), "author", "start"],
            cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert second.returncode == 0, second.stderr.decode("utf-8", errors="replace")
        assert second.stdout.strip() == first.stdout.strip()

        # a different full session id sharing the same 8-character prefix collides on the
        # same worktree/owner-file path, and must be refused, not silently reused.
        other_env = _env(root)
        other_env["CLAUDE_CODE_SESSION_ID"] = session[:8] + "-a-different-session"
        third = subprocess.run(
            [sys.executable, str(ENGINE), "author", "start"],
            cwd=root, env=other_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        assert third.returncode == 1, third.stdout.decode("utf-8", errors="replace")


def test_publish_cli_dispatches_to_baseline_publish() -> None:
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        # A consumer has its own `.claude/`; without it the CLI found whatever `.claude/` sat above
        # the fixture (a Windows home directory has one), so this passed there and failed on Linux.
        (root / ".claude").mkdir()
        result = subprocess.run(
            [sys.executable, str(ENGINE), "publish"],
            cwd=root, env=_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        # `baseline_publish`'s own usage error names both source flags -- a shape only its
        # parser produces, proving the CLI actually delegated rather than erroring itself.
        assert result.returncode == 2, output
        assert "--from-commit" in output and "--from-worktree" in output, output


def test_cli_root_stops_at_the_git_top_level() -> None:
    # `project_root` walked up past the repository into any ancestor `.claude/` -- on Windows the
    # home directory has one -- so a command run in a repo without `.claude/` adopted the home
    # directory as the project root. It must stop at the git top level.
    with _fixture() as path:
        outer = path / "outer"
        (outer / ".claude").mkdir(parents=True)
        root = outer / "consumer"
        _init_repo(root)
        result = subprocess.run(
            [sys.executable, str(ENGINE), "check"],
            cwd=root, env=_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        assert result.returncode != 0, output
        assert "no .claude/ directory found" in output, output



def _project_root_from(root: Path, cwd: Path) -> Path:
    probe = "import sys; sys.path.insert(0, sys.argv[1]); import baseline_sync; print(baseline_sync.project_root())"
    result = subprocess.run([sys.executable, "-c", probe, str(ENGINE.parent)], cwd=cwd,
                            env=_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    assert result.returncode == 0, output
    return Path(output.strip()).resolve()


def test_cli_root_is_never_a_dot_claude_directory() -> None:
    # Run from inside `.claude/`, a stray `.claude/.claude/` made `.claude/` itself the project root.
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        (root / ".claude" / ".claude" / "scratch").mkdir(parents=True)
        assert _project_root_from(root, root / ".claude") == root.resolve()


def test_cli_root_is_never_a_stray_claude_directory_below_the_root() -> None:
    # A relative `.claude/...` write from a drifted cwd (a job run in `.claude/worktrees/` or in a source folder) leaves a
    # `.claude/` of records. The root is the checkout, or the nested root a repo declares by tracking its `.claude/`.
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        for stray in (root / ".claude" / "worktrees", root / "Scripts"):
            (stray / ".claude" / "scratch" / "x").mkdir(parents=True)
            assert _project_root_from(root, stray) == root.resolve(), stray
        nested = root / "template"
        (nested / ".claude" / "rules").mkdir(parents=True)
        (nested / ".claude" / "rules" / "a.md").write_text("one", encoding="utf-8")
        _commit(root, "nested root")
        (nested / ".claude" / "scratch" / "x").mkdir(parents=True)
        assert _project_root_from(root, nested / ".claude" / "scratch" / "x") == nested.resolve()


PROJECT_PLACEHOLDER = "{{" + "PROJECT_NAME" + "}}"  # assembled so the residual-placeholder check never flags this file


_MISSING = object()


def _v2_fixture(path: Path, rows: dict[str, dict], *, manifest: bool = True,
                baseline_root: dict[str, bytes] | None = None,
                substitutions: dict[str, str] | None = None):
    remote = _remote(path)
    baseline = path / "baseline"
    _init_repo(baseline)
    # identity's template-token read lists `template/`; a baseline without one has nothing to list.
    _write(baseline / "template" / ".gitkeep", b"")
    # A row whose `hash` names the copy it reconciled with (its `local` content, not today's
    # upstream) needs an older pin holding that copy: the row's `base`.
    base_rows = {}
    for relpath, entry in rows.items():
        if not entry.get("manifest", True):
            continue
        upstream = entry.get("upstream", ("upstream " + relpath + "\n").encode())
        local = entry.get("local", entry.get("upstream", ("upstream " + relpath + "\n").encode()))
        given = entry.get("hash", _MISSING)
        if local is not None and given not in (_MISSING, None) and given != _sha(upstream) and given == _sha(local):
            base_rows[relpath] = local
    base_commit = None
    if base_rows:
        for relpath, data in base_rows.items():
            _write(baseline / "template" / relpath, data)
        base_commit = _commit(baseline, "baseline (earlier pin)")
    manifest_rows = []
    for relpath, entry in rows.items():
        if not entry.get("manifest", True):
            continue
        upstream = entry.get("upstream", ("upstream " + relpath + "\n").encode())
        _write(baseline / "template" / relpath, upstream)
        manifest_rows.append({"path": relpath, "layer": entry.get("layer", "pure"),
                              "sync": entry.get("sync", "auto")})
    if manifest:
        _write_json(baseline / "baseline.manifest.json", {"version": 2, "files": manifest_rows})
    for relpath, data in (baseline_root or {}).items():
        _write(baseline / relpath, data)
    baseline_commit = _commit(baseline, "baseline")
    _push(baseline, remote)

    root = path / "consumer"
    _init_repo(root)
    _seed_project_subsystems(root)
    files = {}
    for relpath, entry in rows.items():
        local = entry.get("local", entry.get("upstream", ("upstream " + relpath + "\n").encode()))
        if local is not None:
            _write(root / relpath, local)
        if not entry.get("row", True):
            continue
        files[relpath] = {
            "status": entry.get("status", "tracked"),
            "layer": entry.get("layer", "pure"),
        }
        if relpath in base_rows:
            files[relpath]["base"] = base_commit
        if "judged" in entry:
            files[relpath]["judged"] = entry["judged"]
        if "base" in entry:
            files[relpath]["base"] = entry["base"]
        if "inputs" in entry:
            files[relpath]["inputs"] = entry["inputs"]
    lock = {
        "schema": 2,
        "profile": "pure,coding,godot",
        "substitutions": substitutions or {},
        "baseline_repo": str(remote).replace("\\\\", "/"),
        "baseline_ref": "main",
        "synced_commit": baseline_commit,
        "identity": {"abbreviations": []},
        "files": files,
    }
    _write_json(root / ".claude" / "baseline.lock.json", lock)
    _commit(root, "consumer")
    return root, baseline, remote, baseline_commit


def _downgrade_to_v1(root: Path) -> None:
    old = _load_lock(root)
    old["schema"] = 1
    old.pop("identity", None)
    old["profile"] = "universal,jmodot"
    for entry in old["files"].values():
        entry["layer"] = "universal"
    _write_json(root / ".claude" / "baseline.lock.json", old)


def _run_baseline(root: Path, baseline: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return _run(root, *args, "--baseline-dir", str(baseline))


def _load_lock(root: Path) -> dict:
    return json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))


def _assert_no_change(result: subprocess.CompletedProcess[bytes]) -> None:
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    assert result.returncode == 0, output
    assert "no change" in output.lower(), output


def _facts(engine, rows, *, sha="a" * 40, at=None, root_rows=None, touches=None, ancestors=None,
           exec_paths=()):
    """A baseline at one pin, as facts: each row's bytes at the pin and at named older commits, files
    outside `template/` (the manifest), the commits that touched each path on the published line
    (`touches`), and which commits are ancestors (`ancestors`, pairs). Every `BaselineSource` read is
    answered here, so a decision case needs no remote, clone, repository or child process."""
    at = at or {}
    root_rows = root_rows or {}
    ancestors = set(ancestors or ())

    class _Batch:
        def blob(self, spec):
            commit, _, path = spec.partition(":")
            held = rows if commit == sha else at.get(commit, {})
            if path.startswith("template/"):
                return held.get(path[len("template/"):])
            return root_rows.get(path)

        def close(self):
            pass

    class _Source(engine.BaselineSource):
        def __init__(self):
            super().__init__(Path("planted-baseline"), sha, _Batch())

        def read(self, relpath):
            return rows.get(relpath)

        def read_at(self, commit, relpath):
            return (rows if commit == sha else at.get(commit, {})).get(relpath)

        def exec_relpaths(self):
            return frozenset(exec_paths)

        def touches(self, *, at_pin=True):
            return dict(touches or ())

        def is_ancestor(self, older, newer):
            return (older, newer) in ancestors

    return _Source()


def _facts_manifest(files: dict[str, dict]) -> bytes:
    return (json.dumps({"version": 2, "files": [
        {"path": relpath, **item} for relpath, item in files.items()]}, indent=2) + "\n").encode()


def _planted_lock(sha, files, *, substitutions=None, identity=None, schema=2):
    return {
        "schema": schema,
        "profile": "pure,coding,godot",
        "substitutions": substitutions or {},
        "baseline_repo": "planted",
        "baseline_ref": "main",
        "synced_commit": sha,
        "identity": identity if identity is not None else {"abbreviations": []},
        "files": files,
    }


def test_check_state_vocabulary_is_a_table() -> None:
    """One row per state `check` decides, and the strict finding each yields, from planted baseline facts.

    The state is decided by the row's bytes at the pin, at its base and on disk, which this table
    states directly. Cases whose subject is a write, a merge, a conflict, a proof run, a git read or
    the CLI's own transport stay live."""
    engine = _load_engine()
    pin, base = "a" * 40, "b" * 40
    T = ".claude/tools/"
    # rel, bytes at the pin (None: absent), bytes at base (None: absent), lock entry (None: no row),
    # working bytes (None: no file), expected state, expected strict finding
    rows = [
        ("sync.py", b"same\n", b"same\n",
         {"status": "tracked", "layer": "pure", "base": base}, b"same\n", "in-sync", None),
        ("upd.py", b"new\n", b"same\n",
         {"status": "tracked", "layer": "pure", "base": base}, b"same\n", "upstream-updated", None),
        ("mod.py", b"same\n", b"same\n",
         {"status": "tracked", "layer": "pure", "base": base}, b"edited\n", "local-modified", "local-modified"),
        ("div.py", b"new\n", b"same\n",
         {"status": "tracked", "layer": "pure", "base": base}, b"mine\n", "diverged", "diverged"),
        ("removed.py", None, b"old\n",
         {"status": "tracked", "layer": "pure", "base": base}, b"old\n", "removed-upstream", "removed-upstream"),
        ("missing.py", b"new\n", b"new\n",
         {"status": "tracked", "layer": "pure", "base": base}, None, "missing-local", "missing-local"),
        ("unpublished.py", None, None,
         {"status": "tracked", "layer": "pure"}, b"v1\n", "unpublished", "unpublished"),
        ("unknown.py", b"new\n", None,
         {"status": "tracked", "layer": "pure", "base": None}, b"local\n", "base-unknown", "base-unknown"),
        ("fork.py", b"up\n", b"up\n",
         {"status": "forked", "layer": "pure", "base": base}, b"mine\n", "forked", "needs-judgment"),
        ("forkmoved.py", b"up2\n", b"up1\n",
         {"status": "forked", "layer": "pure", "base": base}, b"mine\n", "forked-upstream-moved",
         "forked-upstream-moved"),
        ("forkunknown.py", b"up\n", None,
         {"status": "forked", "layer": "pure"}, b"mine\n", "forked-base-unknown", "forked-base-unknown"),
        ("local.py", b"up\n", b"up\n",
         {"status": "local", "layer": "pure"}, b"mine\n", "local", "needs-judgment"),
        # A local row the baseline seeds or offers is the consumer's own file, never a shadow.
        ("seeded.py", b"up\n", b"up\n",
         {"status": "local", "layer": "pure"}, b"mine\n", "local", None),
        ("declined.py", b"up\n", b"up\n",
         {"status": "local", "layer": "pure"}, b"mine\n", "local", "needs-judgment"),
        # Publish ships a row by its push verdict whatever its status says, so a status that keeps the file
        # (local, forked) beside a push verdict is a disagreement `check` names before a publish ships it.
        ("pushlocal.py", b"up\n", b"up\n",
         {"status": "local", "layer": "pure", "judged": {"sha": _sha(b"mine\n"), "verdict": "push"}},
         b"mine\n", "local", "status-verdict"),
        ("pushfork.py", b"up\n", b"up\n",
         {"status": "forked", "layer": "pure", "base": base, "judged": {"sha": _sha(b"mine\n"), "verdict": "push"}},
         b"mine\n", "forked", "status-verdict"),
        ("pushtracked.py", b"up\n", b"up\n",
         {"status": "tracked", "layer": "pure", "base": base, "judged": {"sha": _sha(b"mine\n"), "verdict": "push"}},
         b"mine\n", "local-modified", "local-modified"),
        ("watch.py", b"up\n", b"up\n",
         {"status": "watch", "layer": "pure"}, b"mine\n", "watch", "watch"),
        ("shadows.py", b"up\n", b"up\n",
         {"status": "local", "layer": "pure"}, b"mine\n", "local-shadows-upstream", "local-shadows-upstream"),
        ("composed.py", b"up\n", b"up\n",
         {"status": "composed", "layer": "pure", "inputs": []}, b"mine\n", "composed-drift", "composed-drift"),
        ("judge.py", b"same\n", b"same\n",
         {"status": "tracked", "layer": "pure", "base": base,
          "judged": {"sha": _sha(b"old\n"), "verdict": "keep-local"}}, b"edited\n", "local-modified",
         "local-modified"),
        ("current.py", b"same\n", b"same\n",
         {"status": "tracked", "layer": "pure", "base": base,
          "judged": {"sha": _sha(b"edited\n"), "verdict": "keep-local"}}, b"edited\n", "local-modified", None),
    ]
    manifest = {T + rel: {"layer": "pure"} for rel in (
        "sync.py", "upd.py", "mod.py", "div.py", "removed.py", "missing.py", "fork.py",
        "forkmoved.py", "forkunknown.py", "shadows.py", "judge.py", "current.py", "new.py",
        "pushfork.py", "pushtracked.py")}
    manifest[T + "offer.py"] = {"layer": "pure", "sync": "offer"}
    manifest[T + "seeded.py"] = {"layer": "pure", "sync": "seed"}
    manifest[T + "declined.py"] = {"layer": "pure", "sync": "offer"}
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        for rel, _pin_bytes, _base_bytes, _entry, local, _state, _finding in rows:
            if local is not None:
                _write(root / T / rel, local)
        _commit(root, "consumer")
        # Committed bytes differ from the working copy only for the rows whose finding needs the index
        # (needs-judgment). `judge.py` and `local.py` are edited after the commit.
        _write(root / T / "judge.py", b"edited\n")
        _write(root / T / "local.py", b"mine\n")
        source = _facts(
            engine,
            {T + rel: pin_bytes for rel, pin_bytes, _b, _e, _l, _s, _f in rows if pin_bytes is not None},
            sha=pin,
            at={base: {T + rel: base_bytes for rel, _p, base_bytes, _e, _l, _s, _f in rows
                       if base_bytes is not None}},
            root_rows={"baseline.manifest.json": _facts_manifest(manifest)},
        )
        lock = _planted_lock(pin, {T + rel: entry for rel, _p, _b, entry, _l, _s, _f in rows
                                   if entry is not None})
        results, outside = engine._check_results(root, lock, source, ["pure", "coding", "godot"])
        assert outside == 0, outside
        got = {rel: results.get(T + rel) for rel, *_rest in rows}
        assert got == {rel: state for rel, _p, _b, _e, _l, state, _f in rows}, got
        assert results[T + "new.py"] == "new-upstream" and results[T + "offer.py"] == "offered", results
        findings = dict(engine._strict_findings(root, source, lock, results))
        expected = {T + rel: finding for rel, _p, _b, _e, _l, _s, finding in rows if finding}
        expected[T + "new.py"] = "new-upstream"
        assert findings == expected, findings
        assert engine.layer_drift(lock, source) == []


def test_check_unproven_and_closure_findings_are_a_table() -> None:
    """The shipped-proof and layer findings `check --strict` reports, from lock rows and a manifest.

    A tool counts as proven only by a shipped proof at or below its layer; a lock row whose layer
    differs from the manifest is drift; a tracked row citing a file its consumers lack is a closure
    finding. `check --strict` prints a line naming each finding and exits 1 on any, which the text arm
    drives in process over the same facts."""
    engine = _load_engine()
    pin = "c" * 40
    T = ".claude/"
    # (rel, layer, status, proof body or None, expected unproven)
    tools = [
        (T + "tools/bare.py", "pure", "tracked", None, True),
        (T + "tools/mention.py", "pure", "tracked", None, True),
        (T + "tools/proven.py", "pure", "tracked", b"import mentioned\n", False),
        (T + "tools/localproof.py", "pure", "tracked", None, True),
        (T + "tools/high.py", "pure", "tracked", None, True),
        (T + "tools/level.py", "coding", "tracked", b"pass\n", False),
    ]
    with _fixture() as path:
        root = path / "consumer"
        _init_repo(root)
        files = {}
        for rel, layer, status, proof, _unproven in tools:
            _write(root / rel, b"x = 1\n")
            files[rel] = {"status": status, "layer": layer}
        _write(root / (T + "tests/test_unrelated.py"), b"# exercises mention.py\n")
        files[T + "tests/test_unrelated.py"] = {"status": "tracked", "layer": "pure"}
        _write(root / (T + "tests/test_proven.py"), b"pass\n")
        files[T + "tests/test_proven.py"] = {"status": "tracked", "layer": "pure"}
        _write(root / (T + "tests/test_localproof.py"), b"pass\n")
        files[T + "tests/test_localproof.py"] = {"status": "local", "layer": "pure"}
        _write(root / (T + "tests/test_high.py"), b"pass\n")
        files[T + "tests/test_high.py"] = {"status": "tracked", "layer": "godot"}
        _write(root / (T + "tests/test_level.py"), b"pass\n")
        files[T + "tests/test_level.py"] = {"status": "tracked", "layer": "coding"}
        _write(root / (T + "commands/drifted.md"), b"x\n")
        files[T + "commands/drifted.md"] = {"status": "tracked", "layer": "pure"}
        skill = T + "skills/demo/SKILL.md"
        _write(root / skill, b"Read [detail](reference/detail.md) first.\n")
        files[skill] = {"status": "tracked", "layer": "pure"}
        _write(root / (T + "skills/demo/reference/detail.md"), b"detail\n")
        files[T + "skills/demo/reference/detail.md"] = {"status": "local", "layer": "pure"}
        judge = T + "commands/mine.md"
        _write(root / judge, b"mine\n")
        files[judge] = {"status": "local", "layer": "pure"}
        _commit(root, "consumer")
        manifest = {rel: {"layer": layer} for rel, layer, _s, _p, _u in tools}
        manifest[T + "commands/drifted.md"] = {"layer": "godot"}
        manifest[T + "skills/demo/SKILL.md"] = {"layer": "pure"}
        source = _facts(engine, {**{rel: (root / rel).read_bytes() for rel in files}, judge: b"up\n"}, sha=pin,
                        root_rows={"baseline.manifest.json": _facts_manifest(manifest)})
        lock = _planted_lock(pin, files)
        unproven = engine.unproven_tools(root, files, sorted(files))
        assert sorted(unproven) == sorted(rel for rel, _l, _s, _p, expected in tools if expected), unproven
        assert engine.layer_drift(lock, source) == [(T + "commands/drifted.md", "pure", "godot")]
        closure = engine.layer_closure_findings(root, lock, source)
        assert len(closure) == 1 and closure[0].startswith(skill + ": local-only"), closure
        results, _outside = engine._check_results(root, lock, source, ["pure", "coding", "godot"])
        # The drifted row is in sync with the manifest byte for byte: its only finding is the drift above.
        assert results[T + "commands/drifted.md"] == "in-sync", results
        layers = ["pure", "coding", "godot"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = engine.v2_check(root, lock, source, False, layers, strict=True)
        lines = out.getvalue().splitlines()
        assert code == 1, out.getvalue()
        named = {"needs-judgment: " + judge, "  " + closure[0],
                 f"layer-drift: {T}commands/drifted.md (lock pure, manifest godot)",
                 *("unproven: " + rel for rel in unproven)}
        assert named <= set(lines), (named - set(lines), lines)
        assert any(line.startswith("layer-closure") for line in lines), lines
        with contextlib.redirect_stdout(io.StringIO()):
            assert engine.v2_check(root, lock, source, False, layers, strict=False) == 0
        # The same citation is no finding once the cited file ships too (the negative arm).
        shipped = dict(files)
        shipped[T + "skills/demo/reference/detail.md"]["status"] = "tracked"
        manifest[T + "skills/demo/reference/detail.md"] = {"layer": "pure"}
        source = _facts(engine, {rel: (root / rel).read_bytes() for rel in shipped}, sha=pin,
                        root_rows={"baseline.manifest.json": _facts_manifest(manifest)})
        assert engine.layer_closure_findings(root, _planted_lock(pin, shipped), source) == []


PULL_REL = ".claude/tools/row.py"


def _pull_facts(engine, case, pin, root):
    """The planted source, lock and working files one pull-table row states."""
    for path, data in case.get("local", {}).items():
        _write(root / path, data)
    lock = _planted_lock(case.get("lock_pin", pin), {
        path: {key: (pin if value == "@pin" else value) for key, value in entry.items()}
        for path, entry in case.get("lock", {}).items()})
    if "never_ship" in case:
        lock["never_ship"] = case["never_ship"]
    source = _facts(engine, case["rows"], sha=pin, at=case.get("at"),
                    root_rows={"baseline.manifest.json": _facts_manifest(
                        case.get("manifest", {PULL_REL: {"layer": "pure"}}))},
                    touches=case.get("touches"), ancestors=case.get("ancestors"),
                    exec_paths=case.get("exec_paths", ()))
    return source, lock


def test_pull_plan_actions_are_a_table() -> None:
    """Every action `pull` plans and every refusal its planner raises, from planted facts.

    A row's plan is decided by its bytes at the pin, at its recorded base and on disk, its lock row,
    the manifest's sync class and the profile. This table states those combinations directly. Cases whose subject is
    a write, a 3-way merge, a conflict copy, a proof run, a git read or the CLI's own output stay live.

    `@pin` in a lock row is the row's source pin; `touches`/`ancestors` are the reconcile path's
    baseline facts, and the working tree is planted clean (`_git_clean_path`).
    """
    engine = _load_engine()
    old, mid = "b" * 40, "d" * 40
    rel = PULL_REL
    layers = ["pure", "coding", "godot"]
    tracked = {"status": "tracked", "layer": "pure", "base": old}
    auto = {rel: {"layer": "pure"}}
    cases = [
        # (bytes at the pin, bytes at `old`, lock row, working bytes) -> the plan or the refusal
        dict(label="in sync", rows={rel: b"same\n"}, at={old: {rel: b"same\n"}}, lock={rel: tracked},
             local={rel: b"same\n"}, plan=[(rel, "noop", "same\n")]),
        dict(label="upstream updated", rows={rel: b"new\n"}, at={old: {rel: b"same\n"}}, lock={rel: tracked},
             local={rel: b"same\n"}, plan=[(rel, "update", "new\n")]),
        dict(label="local copy missing", rows={rel: b"new\n"}, at={old: {rel: b"new\n"}}, lock={rel: tracked},
             plan=[(rel, "update", "new\n")]),
        dict(label="local modified needs --force", rows={rel: b"same\n"}, at={old: {rel: b"same\n"}},
             lock={rel: tracked}, local={rel: b"mine\n"},
             refuse="pull requires --force for local-modified: " + rel),
        dict(label="local modified forced", rows={rel: b"same\n"}, at={old: {rel: b"same\n"}},
             lock={rel: tracked}, local={rel: b"mine\n"}, force=True, plan=[(rel, "update", "same\n")]),
        dict(label="a named pull refuses a diverged row", rows={rel: b"new\n"}, at={old: {rel: b"same\n"}},
             lock={rel: tracked}, local={rel: b"mine\n"},
             refuse="pull requires --force for diverged: " + rel + "; a bare `pull` merges both sides"),
        dict(label="a local row needs --force", rows={rel: b"up\n"},
             lock={rel: {"status": "local", "layer": "pure"}}, local={rel: b"mine\n"},
             refuse="pull requires --force for local: " + rel),
        dict(label="a watch row needs --force", rows={rel: b"up\n"},
             lock={rel: {"status": "watch", "layer": "pure"}}, local={rel: b"mine\n"},
             refuse="pull requires --force for watch: " + rel),
        dict(label="a fork at the pin needs --force", rows={rel: b"up\n"},
             lock={rel: {"status": "forked", "layer": "pure", "base": "@pin"}}, local={rel: b"mine\n"},
             refuse="pull requires --force for forked: " + rel),
        dict(label="a fork whose base is unknown needs --force", rows={rel: b"up\n"},
             lock={rel: {"status": "forked", "layer": "pure"}}, local={rel: b"mine\n"},
             refuse="pull requires --force for forked-base-unknown: " + rel),
        dict(label="a base-unknown row takes upstream", rows={rel: b"new\n"},
             lock={rel: {"status": "tracked", "layer": "pure", "base": None}}, local={rel: b"old\n"},
             plan=[(rel, "update", "new\n")]),
        dict(label="retire an unmodified row", rows={}, at={old: {rel: b"old\n"}}, lock={rel: tracked},
             local={rel: b"old\n"}, plan=[(rel, "retire", None)]),
        dict(label="retire a row whose copy is gone", rows={}, at={old: {rel: b"old\n"}}, lock={rel: tracked},
             plan=[(rel, "retire", None)]),
        dict(label="keep a modified row local", rows={}, at={old: {rel: b"old\n"}}, lock={rel: tracked},
             local={rel: b"mine\n"}, plan=[(rel, "keep-local", None)]),
        dict(label="a bare pull leaves a never-published row alone", rows={},
             lock={rel: {"status": "tracked", "layer": "pure"}}, local={rel: b"v1\n"}, relpaths=[]),
        dict(label="keep a never-published row local", rows={},
             lock={rel: {"status": "tracked", "layer": "pure"}}, local={rel: b"v1\n"},
             plan=[(rel, "keep-local", None)]),
        dict(label="adopt a named new row", rows={rel: b"new\n"}, manifest=auto,
             plan=[(rel, None, "new\n")]),
        dict(label="adopt a named row whose local copy is equal", rows={rel: b"new\n"}, manifest=auto,
             local={rel: b"new\n"}, plan=[(rel, None, "new\n")]),
        dict(label="a named new row with a differing local refuses", rows={rel: b"new\n"}, manifest=auto,
             local={rel: b"mine\n"}, refuse="pull requires --force: " + rel),
        dict(label="a named new row with a differing local forced", rows={rel: b"new\n"}, manifest=auto,
             local={rel: b"mine\n"}, force=True, plan=[(rel, None, "new\n")]),
        dict(label="seed writes a new row", rows={rel: b"seed\n"},
             manifest={rel: {"layer": "pure", "sync": "seed"}}, plan=[(rel, "seed", "seed\n")]),
        dict(label="seed keeps an existing file", rows={rel: b"seed\n"},
             manifest={rel: {"layer": "pure", "sync": "seed"}}, local={rel: b"mine\n"},
             plan=[(rel, "seed", None)]),
        dict(label="composed drift refuses", rows={rel: b"up\n"},
             lock={rel: {"status": "composed", "layer": "pure", "inputs": ["a", "b"]}},
             refuse="pull refuses composed-drift: " + rel),
        dict(label="a row outside the profile is skipped", rows={rel: b"new\n"},
             lock={rel: {"status": "tracked", "layer": "godot"}}, layers=["pure"], skipped=1),
        dict(label="a bare pull takes only a row it settles",
             rows={".claude/tools/same.py": b"same\n", ".claude/tools/moved.py": b"new\n",
                   ".claude/tools/offer.py": b"offered\n"},
             at={old: {".claude/tools/same.py": b"same\n"}},
             lock={".claude/tools/same.py": {"status": "tracked", "layer": "pure", "base": old}},
             local={".claude/tools/same.py": b"same\n"},
             manifest={".claude/tools/same.py": {"layer": "pure"},
                       ".claude/tools/moved.py": {"layer": "pure"},
                       ".claude/tools/offer.py": {"layer": "pure", "sync": "offer"}},
             relpaths=[], plan=[(".claude/tools/moved.py", None, "new\n")],
             offered=[".claude/tools/offer.py"]),
        dict(label="never_ship hides an offer but never an auto row",
             rows={".claude/tools/offered.py": b"offered\n", ".claude/tools/shipped.py": b"up\n"},
             manifest={".claude/tools/offered.py": {"layer": "pure", "sync": "offer"},
                       ".claude/tools/shipped.py": {"layer": "pure"}},
             never_ship=[".claude/tools/"], relpaths=[], offered=[],
             plan=[(".claude/tools/shipped.py", None, "up\n")]),
        dict(label="a bare pull reports an unrowed differing local", rows={rel: b"theirs\n"},
             manifest=auto, local={rel: b"mine\n"}, relpaths=[],
             unrowed_differs=[rel]),
        dict(label="a bare pull seeds an unrowed seed row", rows={rel: b"seed\n"},
             manifest={rel: {"layer": "pure", "sync": "seed"}}, relpaths=[],
             plan=[(rel, "seed", "seed\n")]),
        dict(label="a pin copy equal to local reconciles at the pin", rows={rel: b"newest\n"},
             at={old: {rel: b"oldest\n"}, mid: {rel: b"current\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             lock_pin=mid, local={rel: b"current\n"}, plan=[(rel, "update", "newest\n")]),
        dict(label="a carried copy on the published line reconciles there", rows={rel: b"v3\n"},
             at={old: {rel: b"v1\n"}, mid: {rel: b"v2\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             touches={rel: [mid, old]}, ancestors=[(old, mid)], local={rel: b"v2\n"},
             plan=[(rel, "update", "v3\n")]),
        dict(label="a matching blob off the published line is no carry", rows={rel: b"v3\n"},
             at={old: {rel: b"v1\n"}, mid: {rel: b"v2\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             touches={rel: [old]}, local={rel: b"v2\n"},
             refuse="pull requires --force for diverged: " + rel),
    ]
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, lock = _pull_facts(engine, case, pin, root)
            try:
                with mock.patch.object(engine, "_git_clean_path", return_value=True):
                    plan = engine.plan_pull(root, source, lock, case.get("relpaths", [rel]),
                                            case.get("layers", layers), case.get("force", False))
            except engine.BaselineError as exc:
                assert "refuse" in case, (case["label"], str(exc))
                assert case["refuse"] in str(exc), (case["label"], str(exc))
                continue
            assert "refuse" not in case, (case["label"], [(r, a) for r, a, _text in plan.rows])
            got = [(r, a, text) for r, a, text in plan.rows]
            assert got == case.get("plan", []), (case["label"], got)
            assert plan.offered == case.get("offered", []), (case["label"], plan.offered)
            assert plan.unrowed_differs == case.get("unrowed_differs", []), (case["label"], plan.unrowed_differs)
            assert plan.skipped == case.get("skipped", 0), (case["label"], plan.skipped)


def test_pull_apply_actions_are_a_table() -> None:
    """Every write and lock mutation an applied pull makes, one row per action class, from planted facts.

    The plan is the planner's own where it reaches the action on planted facts; a 3-way merge runs
    `git merge-file`, so its rows state the plan the live merge cases produce. `v2_pull` keeps its
    cases for the proof run, the journal, the pin move through git and the CLI's own lines.
    """
    engine = _load_engine()
    old = "b" * 40
    rel = PULL_REL
    layers = ["pure", "coding", "godot"]
    auto = {rel: {"layer": "pure"}}
    cases = [
        dict(label="adopt", rows={rel: b"new\n"}, manifest=auto,
             files={rel: b"new\n"}, lock_after={rel: {"status": "tracked", "layer": "pure"}},
             report=dict(changed=[rel])),
        dict(label="update clears the verdict, the base and an absence", rows={rel: b"new\n"},
             at={old: {rel: b"same\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old,
                         "judged": {"sha": "c" * 64}, "absent": True}},
             local={rel: b"same\n"}, files={rel: b"new\n"},
             lock_after={rel: {"status": "tracked", "layer": "pure"}}, report=dict(changed=[rel])),
        dict(label="a forced update of a fork keeps its status and base", rows={rel: b"up\n"},
             at={old: {rel: b"base\n"}},
             lock={rel: {"status": "forked", "layer": "pure", "base": old}}, local={rel: b"mine\n"},
             force=True, files={rel: b"up\n"},
             lock_after={rel: {"status": "forked", "layer": "pure", "base": old}},
             report=dict(changed=[rel])),
        dict(label="a forced update of a local row keeps its status", rows={rel: b"up\n"},
             lock={rel: {"status": "local", "layer": "pure"}}, local={rel: b"mine\n"}, force=True,
             files={rel: b"up\n"}, lock_after={rel: {"status": "local", "layer": "pure"}},
             report=dict(changed=[rel])),
        dict(label="keep local", rows={}, at={old: {rel: b"old\n"}}, lock={rel: {"status": "tracked",
             "layer": "pure", "base": old}}, local={rel: b"mine\n"}, files={rel: b"mine\n"},
             lock_after={rel: {"status": "local", "layer": "pure"}}, report=dict(changed=[rel],
                                                                                  kept_local=[rel])),
        dict(label="retire", rows={}, at={old: {rel: b"old\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}}, local={rel: b"old\n"},
             files={rel: None}, lock_after={}, report=dict(changed=[rel], retired=[rel])),
        dict(label="noop", rows={rel: b"same\n"}, at={old: {rel: b"same\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}}, local={rel: b"same\n"},
             files={rel: b"same\n"},
             lock_after={rel: {"status": "tracked", "layer": "pure", "base": old}}),
        dict(label="seed writes", rows={rel: b"seed\n"},
             manifest={rel: {"layer": "pure", "sync": "seed"}}, files={rel: b"seed\n"},
             lock_after={rel: {"status": "local", "layer": "pure"}}, report=dict(changed=[rel])),
        dict(label="seed keeps an existing file", rows={rel: b"seed\n"},
             manifest={rel: {"layer": "pure", "sync": "seed"}}, local={rel: b"mine\n"},
             files={rel: b"mine\n"}, lock_after={rel: {"status": "local", "layer": "pure"}},
             report=dict(changed=[rel], kept_seeds=[rel])),
        dict(label="a seed composes settings.json after the same pull wrote its base",
             rows={".claude/settings.base.json": b'{"a": 1}\n', ".claude/settings.project.json": b"{}\n"},
             manifest={".claude/settings.base.json": {"layer": "pure"},
                       ".claude/settings.project.json": {"layer": "pure", "sync": "seed"}},
             relpaths=[".claude/settings.base.json", ".claude/settings.project.json"],
             files={".claude/settings.base.json": b'{"a": 1}\n', ".claude/settings.project.json": b"{}\n"},
             lock_after={".claude/settings.base.json": {"status": "tracked", "layer": "pure"},
                         ".claude/settings.project.json": {"status": "local", "layer": "pure"},
                         ".claude/settings.json": {"status": "composed", "layer": "pure",
                                                   "inputs": [".claude/settings.base.json",
                                                              ".claude/settings.project.json"]}},
             report=dict(changed=[".claude/settings.base.json", ".claude/settings.project.json"])),
        dict(label="a memory row is written without provenance keys",
             rows={".claude/auto-memory/feedback_pull.md":
                   (b"---\nname: r\nmetadata:\n  node_type: memory\n  originSessionId: s\n"
                    b"  modified: 2026-01-01T00:00:00Z\n---\nBody\n")},
             manifest={".claude/auto-memory/feedback_pull.md": {"layer": "pure"}},
             relpaths=[".claude/auto-memory/feedback_pull.md"],
             files={".claude/auto-memory/feedback_pull.md":
                    b"---\nname: r\nmetadata:\n  node_type: memory\n---\nBody\n"},
             lock_after={".claude/auto-memory/feedback_pull.md": {"status": "tracked", "layer": "pure"}},
             report=dict(changed=[".claude/auto-memory/feedback_pull.md"])),
        dict(label="a binary row is written byte for byte", rows={rel: b"\x00asm\r\n\xff\xfe"},
             manifest=auto, files={rel: b"\x00asm\r\n\xff\xfe"},
             lock_after={rel: {"status": "tracked", "layer": "pure"}}, report=dict(changed=[rel])),
        dict(label="a 100755 row is chmodded and a 100644 row is not", rows={rel: b"#!/bin/sh\n",
             ".claude/tools/plain.py": b"x = 1\n"},
             manifest={rel: {"layer": "pure"}, ".claude/tools/plain.py": {"layer": "pure"}},
             relpaths=[rel, ".claude/tools/plain.py"], exec_paths=(rel,),
             files={rel: b"#!/bin/sh\n", ".claude/tools/plain.py": b"x = 1\n"},
             lock_after={rel: {"status": "tracked", "layer": "pure"},
                         ".claude/tools/plain.py": {"status": "tracked", "layer": "pure"}},
             report=dict(changed=[rel, ".claude/tools/plain.py"]), chmods=[(rel, 0o755)]),
        # A merge is planned live (`git merge-file`); these two rows state the plan it produces.
        dict(label="a merge lands, takes the base and drops the conflict copy",
             stated=[(rel, "merge", "merged\n")], rows={},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old,
                         "judged": {"sha": "c" * 64}}},
             copy=rel, files={rel: b"merged\n"},
             lock_after={rel: {"status": "tracked", "layer": "pure", "judged": {"sha": "c" * 64}}},
             report=dict(changed=[rel], merged=[rel])),
        dict(label="a forked merge records its new base and judges the merged content",
             stated=[(rel, "merge", "merged\n")], rows={},
             lock={rel: {"status": "forked", "layer": "pure", "base": old}}, copy=rel,
             files={rel: b"merged\n"},
             lock_after={rel: {"status": "forked", "layer": "pure", "base": "@pin",
                               "judged": {"sha": _sha(b"merged\n")}}},
             report=dict(changed=[rel], merged=[rel])),
        dict(label="an unsettled plan writes nothing",
             stated=[(rel, "update", "new\n")], unsettled=[(rel, "1 hunks", None)], rows={},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             files={rel: None}, lock_after={rel: {"status": "tracked", "layer": "pure", "base": old}}),
    ]
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, lock = _pull_facts(engine, case, pin, root)
            if "copy" in case:
                _write(root / engine.MERGE_COPY_DIR / case["copy"], b"<<<<<<< local\n")
                _write(root / (str(engine.MERGE_COPY_DIR / case["copy"]) + ".base"), b"inputs\n")
            chmods = []
            real_chmod = engine.os.chmod

            def recording_chmod(target, mode, *args, **kwargs):
                chmods.append((Path(target).relative_to(root).as_posix(), mode))
                return real_chmod(target, mode, *args, **kwargs)

            with mock.patch.object(engine, "_git_clean_path", return_value=True), \
                    mock.patch.object(engine.os, "chmod", recording_chmod):
                if "stated" in case:
                    plan = engine.PullPlan(
                        rows=case["stated"], unsettled=case.get("unsettled", []), offered=[],
                        unrowed_differs=[], skipped=0,
                        manifest_layers={path: item.get("layer") for path, item in
                                         case.get("manifest", auto).items()}, layers=layers)
                else:
                    plan = engine.plan_pull(root, source, lock, case.get("relpaths", [rel]), layers,
                                            case.get("force", False))
                applied = engine.apply_pull_plan(root, lock, plan, source)
            if case.get("report") is None:
                assert applied is None, (case["label"], applied)
            else:
                assert applied is not None, case["label"]
                got = dict(changed=applied.changed, retired=applied.retired,
                           kept_local=applied.kept_local, kept_seeds=applied.kept_seeds,
                           merged=applied.merged)
                expected = {key: case["report"].get(key, []) for key in got}
                assert got == expected, (case["label"], got)
            for path, expected in case.get("files", {}).items():
                if expected is None:
                    assert not (root / path).exists(), (case["label"], path)
                else:
                    assert (root / path).is_file() and (root / path).read_bytes() == expected, \
                        (case["label"], path, (root / path).read_bytes() if (root / path).is_file() else None)
            for path, entry in case.get("lock_after", {}).items():
                entry = {key: (pin if value == "@pin" else value) for key, value in entry.items()}
                assert lock["files"][path] == entry, (case["label"], path, lock["files"].get(path))
            if case.get("report") is not None:
                assert set(lock["files"]) == set(case.get("lock_after", {})), \
                    (case["label"], sorted(lock["files"]))
                assert lock["synced_commit"] == pin, (case["label"], lock["synced_commit"])
            else:
                assert lock["synced_commit"] == case.get("lock_pin", pin), case["label"]
            if "copy" in case:
                assert not (root / engine.MERGE_COPY_DIR / case["copy"]).exists(), case["label"]
                assert not (root / (str(engine.MERGE_COPY_DIR / case["copy"]) + ".base")).exists(), case["label"]
            assert chmods == case.get("chmods", []), (case["label"], chmods)


def test_pull_source_reads_the_published_line_and_ancestry() -> None:
    """`BaselineSource.touches` and `is_ancestor` answer the reconcile path from the object store: the
    commits that changed each path newest first along the pinned first-parent line (every ref for a
    legacy hash search), and whether one commit is an ancestor of another. The pull tables above plant
    both; this keeps their real reads."""
    engine = _load_engine()
    rel = ".claude/tools/touched.py"
    with _fixture() as path:
        baseline = path / "baseline"
        _init_repo(baseline)
        _write(baseline / "template" / rel, b"v1\n")
        first = _commit(baseline, "v1")
        _write(baseline / "template" / rel, b"v2\n")
        second = _commit(baseline, "v2")
        _git(baseline, "checkout", "-q", "-b", "side")
        _write(baseline / "template" / rel, b"side\n")
        side = _commit(baseline, "a matching blob off the published line")
        _git(baseline, "checkout", "-q", "main")
        _write(baseline / "template" / rel, b"v3\n")
        third = _commit(baseline, "v3")
        source = engine.BaselineSource(baseline, third, engine._BatchReader(baseline, third))
        try:
            assert source.touches()[rel] == [third, second, first], source.touches()[rel]
            assert side not in source.touches()[rel], "a side branch commit is off the published line"
            assert side in source.touches(at_pin=False)[rel], "every ref is searched for a legacy hash"
            assert source.is_ancestor(first, third) and not source.is_ancestor(third, first)
            assert not source.is_ancestor(side, third), "a side branch commit is no ancestor of the pin"
        finally:
            source.close()



# ---------------------------------------------------------------------------
# Planted-fact tables: classify, judge, triage, forget, candidates, author start
# ---------------------------------------------------------------------------

def _planted_root(path: Path, *, files=None, lock=None, contract: bool = True) -> Path:
    """A consumer root holding the adaptation contract, planted working files and a planted lock."""
    root = path / "consumer"
    root.mkdir(parents=True, exist_ok=True)
    if contract:
        _seed_project_subsystems(root)
    for rel, data in (files or {}).items():
        if data is not None:
            _write(root / rel, data)
    if lock is not None:
        _write_json(root / ".claude" / "baseline.lock.json", lock)
    return root


def _table_source(engine, pin: str, case: dict):
    """The planted BaselineSource a table row states: rows at the pin, older commits, manifest."""
    rows = case.get("rows", {})
    if "manifest" in case:
        manifest = case["manifest"]
    elif rows and case.get("rows_in_manifest", True):
        manifest = {path: {"layer": "pure"} for path in rows}
    else:
        manifest = {}
    root_rows = {}
    if manifest is not None:
        root_rows["baseline.manifest.json"] = _facts_manifest(manifest)
    root_rows.update(case.get("root_rows", {}))
    return _facts(engine, rows, sha=pin, at=case.get("at"), root_rows=root_rows,
                  touches=case.get("touches"), ancestors=case.get("ancestors"),
                  exec_paths=case.get("exec_paths", ()))


def _table_lock(case: dict, pin: str) -> dict:
    lock = _planted_lock(
        case.get("lock_pin", pin),
        {path: {key: (pin if value == "@pin" else value) for key, value in entry.items()}
         for path, entry in case.get("lock", {}).items()},
        substitutions=case.get("substitutions"), identity=case.get("identity"),
        schema=case.get("schema", 2))
    if "never_ship" in case:
        lock["never_ship"] = case["never_ship"]
    return lock


def _read_table_lock(root: Path) -> dict:
    return json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))


def _table_unset():
    import _baseline_fixture
    return _baseline_fixture._UNSET


def _call_planted(engine, root: Path, fn, *, case: dict, committed: dict, source,
                  **planted):
    """Call one engine decision with planted reads; return `(code, exc, out)`."""
    out = io.StringIO()
    code = exc = None
    kwargs = dict(committed=committed, source=source,
                  source_error=case.get("source_error", "planted baseline unavailable"),
                  home_user=case.get("home_user"), baseline_ci=case.get("baseline_ci", False),
                  logs=case.get("logs"), objects=case.get("objects"),
                  deletions=case.get("deletions"), tracked_files=case.get("tracked_files"),
                  ls_files_fails=case.get("ls_files_fails", False),
                  head_sha=case.get("head_sha", None),
                  head_manifest=case.get("head_manifest", _table_unset()),
                  present=case.get("present", ()))
    kwargs.update(planted)
    with _planted_reads(engine, **kwargs):
        try:
            with contextlib.redirect_stdout(out):
                code = fn()
        except (engine.BaselineError, engine.UsageError) as caught:
            exc = caught
    return code, exc, out.getvalue()


def test_classify_actions_are_a_table() -> None:
    """Every classification decision from planted facts: the row's committed bytes, local bytes, lock row
    and the baseline at its pin. Cases whose subject is the CLI's argument parsing, the lock between
    processes, or a write into git stay live."""
    engine = _load_engine()
    rel = ".claude/tools/row.py"
    old = "b" * 40
    subsystem_id = "brew" + "Cauldron"
    skill = ".claude/skills/project_subsystems/SKILL.md"
    skill_text = ("# project_subsystems\n\n```yaml\nsubsystems:\n  - id: " + subsystem_id + "\n    paths: []\n```\n").encode()
    cases = [
        dict(label="a forced local status changes a tracked row",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="local", force=True), changed=[rel],
             after={rel: {"status": "local", "layer": "pure", "judged": {"sha": _sha(b"v = 1\n")}}},
             out=["classified: " + rel]),
        dict(label="a different status without --force refuses",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="local"),
             error=("BaselineError", "row has status tracked; use --force: " + rel)),
        dict(label="the matching status and layer is no change",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="tracked"), no_change=True, out=["no change"]),
        dict(label="a new tracked row records its explicit layer and judged sha",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"}, lock={},
             args=dict(status="tracked", layer_override="coding"),
             changed=[rel], after={rel: {"status": "tracked", "layer": "coding"}}),
        dict(label="a tracked scan refuses a compound topology token",
             files={skill: skill_text}, committed={rel: ("The " + subsystem_id + " owns this.\n").encode()},
             rows={}, lock={}, args=dict(status="tracked"),
             error=("BaselineError", "identity scan hit in " + rel + ":1")),
        dict(label="a tracked scan refuses a planted home path",
             home_user="claudeuser", committed={rel: b"See C:/Users/claudeuser/work for it.\n"},
             files={rel: b"See C:/Users/claudeuser/work for it.\n"}, rows={}, lock={},
             args=dict(status="tracked"),
             error=("BaselineError", "identity scan hit in " + rel + ":1")),
        dict(label="a tracked scan reads the reverse-substituted text",
             committed={rel: b"The Zorblaxian harness runs this.\n"},
             files={rel: b"The Zorblaxian harness runs this.\n"},
             substitutions={PROJECT_PLACEHOLDER: "Zorblaxian"}, rows={}, lock={},
             args=dict(status="tracked", layer_override="pure"), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure"}}),
        dict(label="an explicit layer on an existing row needs --relayer even with --force",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="local", force=True, layer_override="coding"),
             error=("BaselineError", "row has layer pure; --layer coding moves it: pass --relayer to confirm: " + rel)),
        dict(label="an explicit layer with --relayer moves the row",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="local", force=True, layer_override="coding", relayer=True),
             changed=[rel],
             after={rel: {"status": "local", "layer": "coding",
                          "judged": {"sha": _sha(b"v = 1\n")}}}),
        dict(label="--from takes the source row's layer",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             files={".claude/tools/src.py": b"s = 1\n"},
             lock={".claude/tools/src.py": {"status": "tracked", "layer": "godot"}},
             args=dict(status="local", source_relpath=".claude/tools/src.py"),
             changed=[rel], after={rel: {"status": "local", "layer": "godot",
                                         "judged": {"sha": _sha(b"v = 1\n")}}}),
        dict(label="--layer wins over --from",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             files={".claude/tools/src.py": b"s = 1\n"},
             lock={".claude/tools/src.py": {"status": "tracked", "layer": "godot"}},
             args=dict(status="local", source_relpath=".claude/tools/src.py", layer_override="pure"),
             changed=[rel], after={rel: {"status": "local", "layer": "pure",
                                         "judged": {"sha": _sha(b"v = 1\n")}}}),
        dict(label="--from an existing row is overridden by the source's layer",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             files={rel: b"v = 1\n", ".claude/tools/src.py": b"s = 1\n"},
             lock={rel: {"status": "tracked", "layer": "coding"},
                   ".claude/tools/src.py": {"status": "tracked", "layer": "godot"}},
             args=dict(status="local", source_relpath=".claude/tools/src.py", force=True),
             changed=[rel], after={rel: {"status": "local", "layer": "godot",
                                         "judged": {"sha": _sha(b"v = 1\n")}}}),
        dict(label="--from a path that is not a lock row refuses",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"}, lock={},
             args=dict(status="local", source_relpath=".claude/tools/nope.py"),
             error=("BaselineError", "--from is not a lock row: .claude/tools/nope.py")),
        dict(label="relayering a fork keeps its base",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "forked", "layer": "pure", "base": old}},
             args=dict(status="forked", layer_override="coding", relayer=True),
             changed=[rel], after={rel: {"status": "forked", "layer": "coding", "base": old,
                                         "judged": {"sha": _sha(b"v = 1\n")}}}),
        dict(label="a new fork records a null base",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="forked", force=True),
             changed=[rel], after={rel: {"status": "forked", "layer": "pure", "base": None,
                                         "judged": {"sha": _sha(b"v = 1\n")}}}),
        dict(label="a composed row records its inputs",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "local", "layer": "pure"}},
             args=dict(status="composed", force=True, inputs=[".claude/tools/a.py", ".claude/tools/b.py"]),
             changed=[rel], after={rel: {"status": "composed", "layer": "pure",
                                         "inputs": [".claude/tools/a.py", ".claude/tools/b.py"]}}),
        dict(label="a local row drops composed inputs",
             rel=".claude/commands/row.md", committed={".claude/commands/row.md": b"c\n"},
             rows={".claude/commands/row.md": b"c\n"},
             lock={".claude/commands/row.md": {"status": "composed", "layer": "pure", "inputs": [".claude/tools/a.py"]}},
             args=dict(relpaths=[".claude/commands/row.md"], status="local", force=True),
             changed=[".claude/commands/row.md"],
             after={".claude/commands/row.md": {"status": "local", "layer": "pure",
                                                "judged": {"sha": _sha(b"c\n")}}}),
        dict(label="composed without --inputs refuses",
             committed={rel: b"v = 1\n"}, rows={}, lock={},
             args=dict(status="composed"),
             error=("UsageError", "--inputs is required with --status composed")),
        dict(label="--inputs without composed refuses",
             committed={rel: b"v = 1\n"}, rows={}, lock={},
             args=dict(status="local", inputs=[".claude/tools/a.py"]),
             error=("UsageError", "--inputs is only valid with --status composed")),
        dict(label="an unknown status refuses",
             committed={rel: b"v = 1\n"}, rows={}, lock={}, args=dict(status="bogus"),
             error=("UsageError", "--status must be tracked, local, forked or composed")),
        dict(label="a missing committed path with no upstream refuses",
             committed={}, rows={}, lock={}, args=dict(status="tracked"),
             error=("BaselineError", "classify requires an index or HEAD path, or a local row for a path upstream carries: " + rel)),
        dict(label="a local status declines an upstream-only path",
             rel=".claude/commands/declined.md", committed={},
             rows={".claude/commands/declined.md": b"upstream body\n"}, lock={},
             args=dict(relpaths=[".claude/commands/declined.md"], status="local"),
             changed=[".claude/commands/declined.md"],
             after={".claude/commands/declined.md": {
                 "status": "local", "layer": None, "absent": True,
                 "judged": {"sha": _sha(b"upstream body\n")}}}),
        dict(label="a local status declines a gone tracked row without --force",
             rel=".claude/commands/declined.md", committed={},
             rows={".claude/commands/declined.md": b"upstream body\n"},
             lock={".claude/commands/declined.md": {"status": "tracked", "layer": "pure", "base": old}},
             args=dict(relpaths=[".claude/commands/declined.md"], status="local"),
             changed=[".claude/commands/declined.md"],
             after={".claude/commands/declined.md": {
                 "status": "local", "layer": "pure", "absent": True,
                 "judged": {"sha": _sha(b"upstream body\n")}}}),
        dict(label="a missing path upstream lacks refuses",
             committed={}, rows={}, lock={}, args=dict(status="local"),
             error=("BaselineError", "classify requires an index or HEAD path, or a local row for a path upstream carries: " + rel)),
        dict(label="a missing path with no readable baseline fails with its reason",
             committed={}, rows={}, lock={}, args=dict(status="local"), no_source=True,
             source_error="planted baseline unavailable",
             error=("BaselineError", "planted baseline unavailable")),
        dict(label="a matching judged local row is no change",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "local", "layer": "pure",
                         "judged": {"sha": _sha(b"v = 1\n")}}},
             args=dict(status="local"), no_change=True, out=["no change"]),
        dict(label="a changed judged local row updates its judged sha",
             committed={rel: b"v = 2\n"}, rows={rel: b"v = 2\n"},
             files={rel: b"v = 2\n"},
             lock={rel: {"status": "local", "layer": "pure",
                         "judged": {"sha": _sha(b"v = 1\n")}}},
             args=dict(status="local"), changed=[rel],
             after={rel: {"status": "local", "layer": "pure",
                          "judged": {"sha": _sha(b"v = 2\n")}}}),
        dict(label="a non-retriage local row drops its judged block",
             rel=".claude/auto-memory/note.md", committed={".claude/auto-memory/note.md": b"note\n"},
             rows={".claude/auto-memory/note.md": b"note\n"},
             lock={".claude/auto-memory/note.md": {"status": "tracked", "layer": "pure"}},
             args=dict(relpaths=[".claude/auto-memory/note.md"], status="local", force=True),
             changed=[".claude/auto-memory/note.md"],
             after={".claude/auto-memory/note.md": {"status": "local", "layer": "pure"}}),
        dict(label="a v1 lock refuses a write",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"}, schema=1,
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="local", force=True),
             error=("BaselineError", "v1 lock is read-only; run migrate first")),
        dict(label="a closure check with no readable baseline says not checked",
             committed={rel: b"v = 1\n"}, rows={}, no_source=True,
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(status="local", force=True), changed=[rel],
             out=["layer-closure: not checked (planted baseline unavailable)"]),
        dict(label="a repeated declined row is no change",
             rel=".claude/commands/declined.md", committed={},
             rows={".claude/commands/declined.md": b"upstream body\n"},
             lock={".claude/commands/declined.md": {
                 "status": "local", "layer": None, "absent": True,
                 "judged": {"sha": _sha(b"upstream body\n")}}},
             args=dict(relpaths=[".claude/commands/declined.md"], status="local"),
             no_change=True, out=["no change"]),
        dict(label="a repeated composed row with the same inputs is no change",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "composed", "layer": "pure", "inputs": [".claude/tools/a.py"]}},
             args=dict(status="composed", force=True, inputs=[".claude/tools/a.py"]),
             no_change=True, out=["no change"]),
        dict(label="an explicit layer on a layerless existing row needs no relayer",
             committed={rel: b"v = 1\n"}, rows={rel: b"v = 1\n"},
             lock={rel: {"status": "tracked", "layer": None}},
             args=dict(status="local", force=True, layer_override="coding"),
             changed=[rel], after={rel: {"status": "local", "layer": "coding",
                                         "judged": {"sha": _sha(b"v = 1\n")}}}),
    ]
    base_rel = ".claude/tools/row.py"
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        rel = case.get("rel", base_rel)
        committed = case.get("committed", {})
        files = case.get("files", {path: data for path, data in committed.items()})
        lock = _table_lock(case, pin)
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=files, lock=lock)
            before = (root / ".claude" / "baseline.lock.json").read_bytes()
            source = None if case.get("no_source") else _table_source(engine, pin, case)
            args = dict(relpaths=[rel], status="local", source_relpath=None, inputs=None,
                        force=False, layer_override=None, relayer=False)
            args.update(case.get("args", {}))
            code, exc, out = _call_planted(engine, root, lambda: engine.v2_classify(root, **args),
                                           case=case, committed=committed, source=source)
            if "error" in case:
                kind, needle = case["error"]
                assert exc is not None, (case["label"], code, out)
                assert type(exc).__name__ == kind and needle in str(exc), (case["label"], type(exc).__name__, str(exc))
                assert (root / ".claude" / "baseline.lock.json").read_bytes() == before, case["label"]
                continue
            assert exc is None, (case["label"], type(exc).__name__, str(exc))
            assert code == 0, (case["label"], code)
            for token in case.get("out", []):
                assert token in out, (case["label"], token, out)
            if case.get("no_change"):
                expected_files = _table_lock(case, pin)["files"]
                got_files = _read_table_lock(root)["files"]
                assert got_files == expected_files, (case["label"], got_files, expected_files)
                continue
            after = _read_table_lock(root)["files"]
            for path, expected in case.get("after", {}).items():
                expected = {key: (pin if value == "@pin" else value) for key, value in expected.items()}
                assert after.get(path) == expected, (case["label"], path, after.get(path))
            if "changed" in case:
                assert set(case["changed"]) <= set(after), (case["label"], after)



def test_judge_actions_are_a_table() -> None:
    """Every verdict `judge` records or refuses from planted facts: the row's bytes, its lock row and the
    baseline at its pin. Argument parsing and the shipped-set proof run keep their live cases."""
    engine = _load_engine()
    rel = ".claude/tools/row.py"
    old, current = "b" * 40, b"v = 2\n"
    subsystem_id = "brew" + "Cauldron"
    skill = ".claude/skills/project_subsystems/SKILL.md"
    skill_text = ("# project_subsystems\n\n```yaml\nsubsystems:\n  - id: " + subsystem_id + "\n    paths: []\n```\n").encode()
    proof = ".claude/tests/test_row.py"
    cases = [
        dict(label="an unknown verdict refuses",
             committed={rel: current}, rows={}, lock={},
             args=dict(verdict="nope"), error=("UsageError", "--verdict must be push, keep-local or fork")),
        dict(label="--borderline and --confirm are exclusive",
             committed={rel: current}, rows={}, lock={},
             args=dict(verdict="keep-local", borderline=True, confirm=True),
             error=("UsageError", "--borderline and --confirm are mutually exclusive")),
        dict(label="a malformed relpath refuses",
             committed={rel: current}, rows={}, lock={},
             args=dict(relpaths=["bad"], verdict="keep-local"),
             error=("UsageError", "invalid relpath: 'bad'")),
        dict(label="a path with no row refuses",
             committed={rel: current}, rows={}, lock={},
             error=("BaselineError", "not a row: " + rel)),
        dict(label="missing content refuses",
             committed={}, rows={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="keep-local"),
             error=("BaselineError", "could not read content for " + rel)),
        dict(label="missing content on a push refuses without a committed deletion",
             committed={}, rows={rel: b"v = 0\n"}, lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="push"),
             error=("BaselineError", "could not read content for " + rel)),
        dict(label="keep-local records the verdict on a tracked row",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="keep-local"), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "keep-local"}}}),
        dict(label="the same keep-local content is no change",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"sha": _sha(current), "verdict": "keep-local"}}},
             args=dict(verdict="keep-local"), no_change=True, out=["no change"]),
        dict(label="a different verdict on the same content refuses without --force",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"sha": _sha(current), "verdict": "keep-local"}}},
             args=dict(verdict="push"),
             error=("BaselineError", "different verdict for the same content; use --force: " + rel)),
        dict(label="a different verdict with --force replaces it",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"sha": _sha(current), "verdict": "keep-local"}}},
             args=dict(verdict="fork", force=True), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "fork"}}}),
        dict(label="keep-local on an unshipped tracked row makes it local",
             committed={rel: current}, rows={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="keep-local"), changed=[rel],
             after={rel: {"status": "local", "layer": "pure", "judged": {"sha": _sha(current)}}}),
        dict(label="keep-local on an unshipped row once local is no change",
             committed={rel: current}, rows={},
             lock={rel: {"status": "local", "layer": "pure", "judged": {"sha": _sha(current)}}},
             args=dict(verdict="keep-local"), no_change=True, out=["no change"]),
        dict(label="keep-local on an unknown-base tracked row clears the null base",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure", "base": None}},
             args=dict(verdict="keep-local"), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "keep-local"}}}),
        dict(label="keep-local on a local non-proof row prunes its empty judged block",
             rel=".claude/auto-memory/note.md", committed={".claude/auto-memory/note.md": current},
             rows={}, lock={".claude/auto-memory/note.md": {"status": "local", "layer": "pure"}},
             args=dict(relpaths=[".claude/auto-memory/note.md"], verdict="keep-local"),
             changed=[".claude/auto-memory/note.md"],
             after={".claude/auto-memory/note.md": {"status": "local", "layer": "pure"}}),
        dict(label="keep-local on a local proof keeps the verdict",
             rel=proof, committed={proof: b"pass\n"}, rows={},
             lock={proof: {"status": "local", "layer": "pure"}},
             args=dict(relpaths=[proof], verdict="keep-local"), changed=[proof],
             after={proof: {"status": "local", "layer": "pure",
                            "judged": {"sha": _sha(b"pass\n"), "verdict": "keep-local"}}}),
        dict(label="keep-local on a forked row records the verdict beside its status",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "forked", "layer": "pure", "base": old}},
             args=dict(verdict="keep-local"), changed=[rel],
             after={rel: {"status": "forked", "layer": "pure", "base": old,
                          "judged": {"sha": _sha(current), "verdict": "keep-local"}}}),
        dict(label="--borderline records the flag",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="keep-local", borderline=True), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "keep-local",
                                     "borderline": True}}}),
        dict(label="--confirm clears an old borderline on the same verdict",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"sha": _sha(current), "verdict": "keep-local", "borderline": True}}},
             args=dict(verdict="keep-local", confirm=True), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "keep-local"}}}),
        dict(label="--confirm without an old borderline is no change",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"sha": _sha(current), "verdict": "keep-local"}}},
             args=dict(verdict="keep-local", confirm=True), no_change=True, out=["no change"]),
        dict(label="a fork verdict records fork on a tracked row",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="fork"), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "fork"}}}),
        dict(label="a push records the verdict on a local-modified row",
             committed={rel: current}, rows={rel: b"v = 0\n"}, at={old: {rel: b"v = 0\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             args=dict(verdict="push"), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure", "base": old,
                          "judged": {"sha": _sha(current), "verdict": "push"}}}),
        dict(label="a push over a diverged upstream refuses",
             committed={rel: current}, rows={rel: b"v = 9\n"}, at={old: {rel: b"v = 0\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             args=dict(verdict="push"),
             error=("BaselineError", "upstream changed it since this row's base (diverged)"),
             error_tokens=[rel, "pull"]),
        dict(label="a push over an upstream-updated row refuses",
             committed={rel: b"v = 1\n"}, rows={rel: current}, at={old: {rel: b"v = 1\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": old}},
             args=dict(verdict="push"),
             error=("BaselineError", "upstream changed it since this row's base (upstream-updated)"),
             error_tokens=[rel, "pull"]),
        dict(label="a forked row stays out of the upstream-moved refusal",
             committed={rel: current}, rows={rel: b"v = 9\n"}, at={old: {rel: b"v = 0\n"}},
             lock={rel: {"status": "forked", "layer": "pure", "base": old}},
             args=dict(verdict="push"), changed=[rel],
             after={rel: {"status": "forked", "layer": "pure", "base": old,
                          "judged": {"sha": _sha(current), "verdict": "push"}}}),
        dict(label="a literal placeholder in a substitution refuses a push",
             committed={rel: ("name = '%s'\n" % PROJECT_PLACEHOLDER).encode()}, files={rel: ("name = '%s'\n" % PROJECT_PLACEHOLDER).encode()},
             substitutions={PROJECT_PLACEHOLDER: "Zorblaxian"}, rows={},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="push"),
             error=("BaselineError", "holds %s literally" % PROJECT_PLACEHOLDER)),
        dict(label="a placeholder-ok row may hold the token literally",
             rel=".claude/commands/sync_baseline.md",
             committed={".claude/commands/sync_baseline.md": ("name = '%s'\n" % PROJECT_PLACEHOLDER).encode()},
             files={".claude/commands/sync_baseline.md": ("name = '%s'\n" % PROJECT_PLACEHOLDER).encode()},
             substitutions={PROJECT_PLACEHOLDER: "Zorblaxian"},
             rows={".claude/commands/sync_baseline.md": b"clean\n"},
             manifest={}, lock={".claude/commands/sync_baseline.md": {"status": "tracked", "layer": "pure"}},
             args=dict(relpaths=[".claude/commands/sync_baseline.md"], verdict="push"),
             changed=[".claude/commands/sync_baseline.md"]),
        dict(label="a push identity hit refuses and names --accept-hit",
             files={skill: skill_text}, committed={rel: ("The " + subsystem_id + " owns this.\n").encode()},
             rows={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="push"),
             error=("BaselineError", "identity scan hit in " + rel + ":1")),
        dict(label="a push of a layerless row upstream carries is allowed",
             committed={rel: current}, rows={rel: current},
             lock={rel: {"status": "tracked"}},
             args=dict(verdict="push"), changed=[rel],
             after={rel: {"status": "tracked", "judged": {"sha": _sha(current), "verdict": "push"}}}),
        dict(label="a push of a layerless new row refuses",
             committed={rel: current}, rows={}, lock={rel: {"status": "tracked"}},
             args=dict(verdict="push"),
             error=("BaselineError", "new row has no layer and publish refuses it; record one first: classify " + rel)),
        dict(label="a layerless row with no readable baseline refuses",
             committed={rel: current}, rows={}, no_source=True, lock={rel: {"status": "tracked"}},
             args=dict(verdict="push"),
             error=("BaselineError", "row has no layer and the baseline cannot be read to see whether it ships")),
        dict(label="a new tool with no bound proof refuses",
             committed={rel: current}, rows={}, lock={rel: {"status": "local", "layer": "pure"}},
             args=dict(verdict="push"),
             error=("BaselineError", "new tool has no shipped proof: " + rel)),
        dict(label="a new tool whose bound proof is local refuses",
             committed={rel: current, proof: b"pass\n"}, rows={},
             lock={rel: {"status": "local", "layer": "pure"}, proof: {"status": "local", "layer": "pure"}},
             args=dict(verdict="push"),
             error=("BaselineError", "new tool has no shipped proof: " + rel)),
        dict(label="a new tool with a shipped proof publishes",
             committed={rel: current, proof: b"pass\n"}, rows={},
             lock={rel: {"status": "local", "layer": "pure"}, proof: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="push"), changed=[rel],
             after={rel: {"status": "local", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "push"}}}),
        dict(label="a new tool and its new proof judged push together publish",
             committed={rel: current, proof: b"pass\n"}, rows={}, baseline_ci=True,
             lock={rel: {"status": "local", "layer": "pure"}, proof: {"status": "local", "layer": "pure"}},
             args=dict(relpaths=[rel, proof], verdict="push"), changed=[rel, proof],
             after={rel: {"status": "local", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "push"}},
                    proof: {"status": "local", "layer": "pure",
                            "judged": {"sha": _sha(b"pass\n"), "verdict": "push"}}}),
        dict(label="a new tool whose proof was judged push at its current sha publishes",
             committed={rel: current, proof: b"pass\n"}, rows={},
             lock={rel: {"status": "local", "layer": "pure"},
                   proof: {"status": "local", "layer": "pure",
                           "judged": {"sha": _sha(b"pass\n"), "verdict": "push"}}},
             args=dict(verdict="push"), changed=[rel],
             after={rel: {"status": "local", "layer": "pure",
                          "judged": {"sha": _sha(current), "verdict": "push"}}}),
        dict(label="a new tool whose proof was judged push at a stale sha refuses",
             committed={rel: current, proof: b"pass  # edited\n"}, rows={},
             lock={rel: {"status": "local", "layer": "pure"},
                   proof: {"status": "local", "layer": "pure",
                           "judged": {"sha": _sha(b"pass\n"), "verdict": "push"}}},
             args=dict(verdict="push"),
             error=("BaselineError", "new tool has no shipped proof: " + rel)),
        dict(label="a push records a committed deletion",
             committed={}, rows={rel: b"v = 0\n"}, deletions={rel: "d" * 40},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="push"), changed=[rel],
             after={rel: {"status": "tracked", "layer": "pure",
                          "judged": {"verdict": "push", "deleted": "d" * 40}}}),
        dict(label="a repeated committed deletion is no change",
             committed={}, rows={rel: b"v = 0\n"}, deletions={rel: "d" * 40},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"verdict": "push", "deleted": "d" * 40}}},
             args=dict(verdict="push"), no_change=True, out=["no change"]),
        dict(label="a deletion of a file upstream lacks refuses",
             committed={}, rows={}, deletions={rel: "d" * 40},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(verdict="push"),
             error=("BaselineError", "could not read content for " + rel)),
        dict(label="keep-local on a composed row prunes its judged block",
             committed={rel: current}, rows={rel: b"v = 0\n"},
             lock={rel: {"status": "composed", "layer": "pure", "inputs": []}},
             args=dict(verdict="keep-local"), changed=[rel],
             after={rel: {"status": "composed", "layer": "pure", "inputs": []}}),
    ]
    base_rel = ".claude/tools/row.py"
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        row_rel = case.get("rel", base_rel)
        committed = case.get("committed", {})
        files = case.get("files", {path: data for path, data in committed.items()})
        lock = _table_lock(case, pin)
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=files, lock=lock)
            before = (root / ".claude" / "baseline.lock.json").read_bytes()
            source = None if case.get("no_source") else _table_source(engine, pin, case)
            args = dict(relpaths=[row_rel], verdict="keep-local", borderline=False, confirm=False,
                        force=False, commit=None, accept_hits=None, run_proofs=False)
            args.update(case.get("args", {}))
            code, exc, out = _call_planted(engine, root, lambda: engine.v2_judge(root, **args),
                                           case=case, committed=committed, source=source)
            if "error" in case:
                kind, needle = case["error"]
                assert exc is not None, (case["label"], code, out)
                assert type(exc).__name__ == kind and needle in str(exc), (case["label"], type(exc).__name__, str(exc))
                for token in case.get("error_tokens", []):
                    assert _names(token, str(exc)), (case["label"], token, str(exc))
                assert (root / ".claude" / "baseline.lock.json").read_bytes() == before, case["label"]
                continue
            assert exc is None, (case["label"], type(exc).__name__, str(exc))
            assert code == 0, (case["label"], code)
            for token in case.get("out", []):
                assert token in out, (case["label"], token, out)
            if case.get("no_change"):
                assert _read_table_lock(root)["files"] == _table_lock(case, pin)["files"], case["label"]
                continue
            after = _read_table_lock(root)["files"]
            for path, expected in case.get("after", {}).items():
                expected = {key: (pin if value == "@pin" else value) for key, value in expected.items()}
                assert after.get(path) == expected, (case["label"], path, after.get(path))
            if "changed" in case:
                assert set(case["changed"]) <= set(after), (case["label"], after)


def test_judge_push_identity_hit_accepts_the_named_hit_and_names_every_refused_row() -> None:
    """Planted identity hits: one row's hit id is accepted and recorded, a later line refuses; a multi-row
    push names every refused row and hit in one call and writes no verdict."""
    engine = _load_engine()
    rel = ".claude/commands/leaky.md"
    subsystem_id = "brew" + "Cauldron"
    skill = ".claude/skills/project_subsystems/SKILL.md"
    skill_text = ("# project_subsystems\n\n```yaml\nsubsystems:\n  - id: " + subsystem_id + "\n    paths: []\n```\n").encode()
    pin = "a" * 40
    lock = _planted_lock(pin, {rel: {"status": "tracked", "layer": "pure"}})
    one = ("The " + subsystem_id + " owns this.\n").encode()
    two = ("The " + subsystem_id + " owns this.\nSo does " + subsystem_id + ".\n").encode()
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={skill: skill_text, rel: one}, lock=lock)
        source = _facts(engine, {rel: b"clean\n"}, sha=pin)
        code, exc, _out = _call_planted(engine, root, lambda: engine.v2_judge(root, [rel], "push", False, False, False),
                                        case={}, committed={rel: one}, source=source)
        assert code is None and exc is not None and "identity scan hit in " + rel + ":1" in str(exc), exc
        hit_id = str(exc).split("--accept-hit ", 1)[1].split()[0]
        code, exc, out = _call_planted(
            engine, root,
            lambda: engine.v2_judge(root, [rel], "push", False, False, False, accept_hits=[hit_id]),
            case={}, committed={rel: one}, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        row = _read_table_lock(root)["files"][rel]
        assert row["judged"]["verdict"] == "push" and row["judged"]["accepted_hits"] == [hit_id], row
        _write(root / rel, two)
        code, exc, _out = _call_planted(
            engine, root,
            lambda: engine.v2_judge(root, [rel], "push", False, False, False, accept_hits=[hit_id]),
            case={}, committed={rel: two}, source=source)
        assert code is None and exc is not None and ":2:" in str(exc), exc
        code, exc, _out = _call_planted(
            engine, root,
            lambda: engine.v2_judge(root, [rel], "keep-local", False, False, True),
            case={}, committed={rel: two}, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        assert _read_table_lock(root)["files"][rel]["judged"]["verdict"] == "keep-local"

    first, second = ".claude/commands/one.md", ".claude/commands/two.md"
    lock = _planted_lock(pin, {first: {"status": "tracked", "layer": "pure"},
                               second: {"status": "tracked", "layer": "pure"}})
    texts = {first: ("The " + subsystem_id + " owns this.\nSo does " + subsystem_id + ".\n").encode(),
             second: ("The " + subsystem_id + " owns that.\n").encode()}
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={skill: skill_text, **texts}, lock=lock)
        source = _facts(engine, {first: b"clean\n", second: b"clean\n"}, sha=pin)
        code, exc, _out = _call_planted(
            engine, root,
            lambda: engine.v2_judge(root, [first, second], "push", False, False, False),
            case={}, committed=texts, source=source)
        assert code is None and exc is not None, (code, exc)
        message = str(exc)
        for where in (first + ":1:", first + ":2:", second + ":1:"):
            assert message.count("--accept-hit " + where) == 1, (where, message)
        files = _read_table_lock(root)["files"]
        assert "judged" not in files[first] and "judged" not in files[second], files


def test_judge_push_dependency_decisions_are_a_table() -> None:
    """The push dependency check from planted rows: a dependency consumers would not receive refuses,
    a shipped, forked, same-call or already-judged copy allows."""
    engine = _load_engine()
    citer, helper = _DEP_CITER, _DEP_HELPER
    layers = ["pure", "coding", "godot"]
    base_files = {citer: _DEP_CITES, helper: _DEP_NEW}
    base_lock = {citer: {"status": "local", "layer": "pure"}}
    judged_new = {"sha": _sha(_DEP_NEW), "verdict": "push", "at": "t"}
    cases = [
        dict(label="a local dependency refuses", lock={**base_lock, helper: {"status": "local", "layer": "pure"}},
             rows={}, manifest={}, files=base_files,
             error=("BaselineError", "local; it never ships")),
        dict(label="a local-modified dependency refuses",
             lock={**base_lock, helper: {"status": "tracked", "layer": "pure"}},
             rows={helper: _DEP_OLD}, manifest={helper: {"layer": "pure"}}, files=base_files,
             error=("BaselineError", "differs from the baseline copy")),
        dict(label="a local-modified dependency the baseline copy already cites allows",
             lock={citer: {"status": "tracked", "layer": "pure"}, helper: {"status": "tracked", "layer": "pure"}},
             rows={helper: _DEP_OLD, citer: _DEP_CITES + b"More.\n"},
             manifest={helper: {"layer": "pure"}, citer: {"layer": "pure"}},
             files={citer: _DEP_CITES + b"More.\n", helper: _DEP_NEW},
             changed=[citer]),
        dict(label="a citation this change adds to a local-modified dependency refuses",
             lock={citer: {"status": "tracked", "layer": "pure"}, helper: {"status": "tracked", "layer": "pure"}},
             rows={helper: _DEP_OLD, citer: b"Run nothing.\n"},
             manifest={helper: {"layer": "pure"}, citer: {"layer": "pure"}},
             files={citer: _DEP_CITES, helper: _DEP_NEW},
             error=("BaselineError", "adds the citation")),
        dict(label="a local dependency refuses even when the baseline copy cites it",
             lock={citer: {"status": "tracked", "layer": "pure"}, helper: {"status": "local", "layer": "pure"}},
             rows={citer: _DEP_CITES}, manifest={citer: {"layer": "pure"}},
             files={citer: _DEP_CITES + b"More.\n", helper: _DEP_NEW},
             error=("BaselineError", helper)),
        dict(label="an in-sync dependency allows",
             lock={**base_lock, helper: {"status": "tracked", "layer": "pure"}},
             rows={helper: _DEP_OLD}, manifest={helper: {"layer": "pure"}},
             files={citer: _DEP_CITES, helper: _DEP_OLD}, changed=[citer]),
        dict(label="a forked dependency allows",
             lock={**base_lock, helper: {"status": "forked", "layer": "pure", "base": "@pin"}},
             rows={helper: _DEP_OLD}, manifest={helper: {"layer": "pure"}}, files=base_files, changed=[citer]),
        dict(label="a local dependency the baseline ships allows",
             lock={**base_lock, helper: {"status": "local", "layer": "pure"}},
             rows={helper: _DEP_OLD}, manifest={helper: {"layer": "pure"}}, files=base_files, changed=[citer]),
        dict(label="a dependency judged push at its current sha allows",
             lock={**base_lock, helper: {"status": "tracked", "layer": "pure", "judged": judged_new}},
             rows={helper: _DEP_OLD}, manifest={helper: {"layer": "pure"}}, files=base_files, changed=[citer]),
        dict(label="a dependency judged push at its current sha while unpublished allows",
             lock={**base_lock, helper: {"status": "tracked", "layer": "pure", "judged": judged_new}},
             rows={}, manifest={}, files=base_files, changed=[citer]),
        dict(label="an unpublished dependency refuses",
             lock={**base_lock, helper: {"status": "tracked", "layer": "pure"}},
             rows={}, manifest={}, files=base_files,
             error=("BaselineError", "the baseline lacks it")),
        dict(label="a watch dependency refuses",
             lock={**base_lock, helper: {"status": "watch", "layer": "pure"}},
             rows={}, manifest={}, files=base_files,
             error=("BaselineError", "never ships")),
        dict(label="a dependency with no row refuses",
             lock=base_lock, rows={}, manifest={}, files=base_files,
             error=("BaselineError", "no lock row")),
        dict(label="a new citer with a local-modified dependency refuses",
             lock={**base_lock, helper: {"status": "tracked", "layer": "pure"}},
             rows={helper: _DEP_OLD}, manifest={helper: {"layer": "pure"}}, files=base_files,
             error=("BaselineError", "differs from the baseline copy")),
    ]
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        lock = _planted_lock(pin, {path: {key: (pin if value == "@pin" else value) for key, value in entry.items()}
                                   for path, entry in case["lock"].items()})
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=case["files"], lock=lock)
            before = (root / ".claude" / "baseline.lock.json").read_bytes()
            case_data = {"rows": case.get("rows", {}), "manifest": case.get("manifest", {})}
            source = _table_source(engine, pin, case_data)
            committed = {path: data for path, data in case["files"].items()}
            code, exc, out = _call_planted(
                engine, root, lambda: engine.v2_judge(root, [citer], "push", False, False, False),
                case={}, committed=committed, source=source)
            if "error" in case:
                kind, needle = case["error"]
                assert exc is not None, (case["label"], code, out)
                assert type(exc).__name__ == kind and needle in str(exc), (case["label"], str(exc))
                assert helper in str(exc), (case["label"], helper, str(exc))
                assert f"judge {helper} --verdict push" in str(exc), (case["label"], str(exc))
                assert (root / ".claude" / "baseline.lock.json").read_bytes() == before, case["label"]
                continue
            assert exc is None, (case["label"], type(exc).__name__, str(exc))
            assert code == 0, (case["label"], code)
            after = _read_table_lock(root)["files"]
            assert after[citer]["judged"]["verdict"] == "push", (case["label"], after[citer])

    # One judge call pushing a citer and its local dependency together publishes both.
    pin = "f" * 40
    proof = ".claude/tests/test_dep_helper.py"
    lock = _planted_lock(pin, {citer: {"status": "local", "layer": "pure"},
                               helper: {"status": "local", "layer": "pure"},
                               proof: {"status": "local", "layer": "pure"}})
    files = {citer: _DEP_CITES, helper: _DEP_NEW, proof: b"pass\n"}
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files=files, lock=lock)
        source = _table_source(engine, pin, {"rows": {}, "manifest": {}})
        code, exc, out = _call_planted(
            engine, root, lambda: engine.v2_judge(root, [citer, helper, proof], "push", False, False, False),
            case={"baseline_ci": True}, committed=files, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        files_after = _read_table_lock(root)["files"]
        assert all(files_after[path]["judged"]["verdict"] == "push" for path in (citer, helper, proof))


def test_judge_push_dependent_notes_are_a_table() -> None:
    """The advisory dependent notes one planted push prints: the removed or reshaped names and the shipped
    rows that cite them, including a row only the baseline holds."""
    engine = _load_engine()
    helper, user, other = _REV_HELPER, _REV_USER, _REV_OTHER
    v1 = _REV_V1
    rows_base = {
        helper: v1,
        user: b"import rev_helper\nrev_helper.gone()\n",
        other: b"from rev_helper import keep\nkeep(1)\n",
    }
    newcomer = ".claude/tools/rev_newcomer.py"
    cases = [
        dict(label="a removed name cites the row that calls it",
             local=b"def keep(a):\n    return a\n", expect=("gone", user), absent=(other,)),
        dict(label="a changed signature cites the row that passes it",
             local=b"def keep(a, b):\n    return a\n\n\ndef gone():\n    return 1\n",
             expect=("keep", other), absent=(user,)),
        dict(label="a citer only the baseline holds is named",
             local=b"def keep(a):\n    return a\n",
             extra_rows={newcomer: b"import rev_helper\nrev_helper.gone()\n"},
             expect=("gone", newcomer), absent=(other,)),
        dict(label="a deletion names every row that depends on the file",
             local=None, expect=("deleted", user, other), absent=()),
        dict(label="a change that only adds names no dependents",
             local=v1 + b"\n\ndef extra():\n    return 2\n", expect=(), absent=(user, other)),
    ]
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        rows = dict(rows_base)
        manifest = {path: {"layer": "pure"} for path in rows_base}
        if case.get("extra_rows"):
            rows.update(case["extra_rows"])
            manifest.update({path: {"layer": "pure"} for path in case["extra_rows"]})
        lock = _planted_lock(pin, {path: {"status": "tracked", "layer": "pure"}
                                   for path in (helper, user, other)})
        committed = {} if case["local"] is None else {helper: case["local"]}
        files = committed
        case_data = {"rows": rows, "manifest": manifest}
        if case["local"] is None:
            case_data["deletions"] = {helper: "d" * 40}
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=files, lock=lock)
            source = _table_source(engine, pin, case_data)
            code, exc, out = _call_planted(
                engine, root, lambda: engine.v2_judge(root, [helper], "push", False, False, False),
                case=case_data, committed=committed, source=source)
            assert exc is None and code == 0, (case["label"], type(exc).__name__, str(exc))
            lines = [line for line in out.splitlines() if line.startswith("dependents:")]
            if not case["expect"]:
                assert lines == [], (case["label"], lines)
                continue
            assert lines, (case["label"], out)
            assert all(token in lines[0] for token in case["expect"]), (case["label"], lines[0])
            for token in case["absent"]:
                assert token not in lines[0], (case["label"], token, lines[0])



def test_triage_decisions_are_a_table() -> None:
    """Which rows `triage` lists and the fields each carries, decided from planted facts: the row's bytes,
    its verdict history, the baseline and the proofs bound to it."""
    engine = _load_engine()
    rel = ".claude/tools/row.py"
    other_rel = ".claude/tools/other.py"
    subsystem_id = "brew" + "Cauldron"
    skill = ".claude/skills/project_subsystems/SKILL.md"
    skill_text = ("# project_subsystems\n\n```yaml\nsubsystems:\n  - id: " + subsystem_id + "\n    paths: []\n```\n").encode()
    big_up = ("\n".join("upstream %03d" % i for i in range(180)) + "\n").encode()
    big_local = ("\n".join("local %03d" % i for i in range(180)) + "\n").encode()
    cases = [
        dict(label="a tracked row's JSON fields, diff and truncation",
             committed={rel: big_local}, rows={rel: big_up},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             expect_listed=[rel],
             check={"status": "tracked", "layer": "pure", "sha": _sha(big_local),
                    "prior_verdict": None, "since_verdict": None,
                    "since_verdict_reason": "no-prior-verdict", "identity": [], "subjects": []},
             diff_suffix="... truncated "),
        dict(label="a batch lists only the sorted first row",
             committed={rel: b"local\n", other_rel: b"local\n"},
             rows={rel: b"up\n", other_rel: b"up\n"},
             lock={rel: {"status": "tracked", "layer": "pure"},
                   other_rel: {"status": "tracked", "layer": "pure"}},
             args=dict(batch=1), expect_listed=[other_rel]),
        dict(label="text output names the row, its diff and an unknown since-verdict",
             committed={rel: b"local\n"}, rows={rel: b"up\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(as_json=False),
             text=["%s status=tracked layer=pure sha=%s" % (rel, _sha(b"local\n")),
                   "since verdict: unknown (no-prior-verdict)", "+local"]),
        dict(label="an empty selection prints no change",
             committed={rel: b"same\n"}, rows={rel: b"same\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             args=dict(as_json=False), expect_listed=[], text=["no change"]),
        dict(label="only an edited local row under a retriage prefix lists",
             committed={".claude/tools/edited.py": b"value = 2\n",
                        ".claude/tools/unchanged.py": b"value = 1\n",
                        ".claude/auto-memory/note.md": b"note 2\n",
                        ".claude/tools/runs.jsonl": b"log 2\n",
                        ".claude/commands/absent.md": b"gone\n"},
             rows={},
             lock={".claude/tools/edited.py": {"status": "local", "layer": "pure",
                                               "judged": _verdict(b"value = 1\n", "keep-local")},
                   ".claude/tools/unchanged.py": {"status": "local", "layer": "pure",
                                                  "judged": _verdict(b"value = 1\n", "keep-local")},
                   ".claude/auto-memory/note.md": {"status": "local", "layer": "pure",
                                                   "judged": _verdict(b"note 1\n", "keep-local")},
                   ".claude/tools/runs.jsonl": {"status": "local", "layer": "pure",
                                                "judged": _verdict(b"log 1\n", "keep-local")},
                   ".claude/commands/absent.md": {"status": "local", "layer": "pure", "absent": True,
                                                  "judged": _verdict(b"gone 1\n", "keep-local")}},
             expect_listed=[".claude/tools/edited.py"]),
        dict(label="a local seed row stays project-owned",
             committed={".claude/reference/seeded.md": b"seed 2\n"}, rows={},
             manifest={".claude/reference/seeded.md": {"layer": "pure", "sync": "seed"}},
             lock={".claude/reference/seeded.md": {"status": "local", "layer": "pure",
                                                   "judged": _verdict(b"seed 1\n", "keep-local")}},
             expect_listed=[]),
        dict(label="a fork lists without a verdict and after an edit, not unchanged",
             committed={".claude/commands/none.md": b"fork = 1\n",
                        ".claude/commands/same.md": b"fork = 1\n",
                        ".claude/commands/edited.md": b"fork = 2\n"},
             rows={},
             lock={".claude/commands/none.md": {"status": "forked", "layer": "pure"},
                   ".claude/commands/same.md": {"status": "forked", "layer": "pure",
                                                "judged": _verdict(b"fork = 1\n", "fork")},
                   ".claude/commands/edited.md": {"status": "forked", "layer": "pure",
                                                  "judged": _verdict(b"fork = 1\n", "fork")}},
             expect_listed=[".claude/commands/edited.md", ".claude/commands/none.md"]),
        dict(label="watch and composed rows are never listed",
             committed={".claude/tools/watch.py": b"mine\n", ".claude/tools/comp.py": b"mine\n"},
             rows={},
             lock={".claude/tools/watch.py": {"status": "watch", "layer": "pure"},
                   ".claude/tools/comp.py": {"status": "composed", "layer": "pure", "inputs": []}},
             expect_listed=[]),
        dict(label="a tracked row equal to the pin is not listed",
             committed={rel: b"same\n"}, rows={rel: b"same\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             expect_listed=[]),
        dict(label="a tracked row equal to its base is not listed",
             committed={rel: b"old\n"}, rows={rel: b"new\n"}, at={"b" * 40: {rel: b"old\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": "b" * 40}},
             expect_listed=[]),
        dict(label="a tracked row equal to neither base nor pin is listed",
             committed={rel: b"mine\n"}, rows={rel: b"new\n"}, at={"b" * 40: {rel: b"old\n"}},
             lock={rel: {"status": "tracked", "layer": "pure", "base": "b" * 40}},
             expect_listed=[rel]),
        dict(label="a tracked row at its judged content is not listed",
             committed={rel: b"mine\n"}, rows={rel: b"new\n"},
             lock={rel: {"status": "tracked", "layer": "pure",
                         "judged": {"sha": _sha(b"mine\n"), "verdict": "keep-local"}}},
             expect_listed=[]),
        dict(label="a tracked row deleted here that the baseline ships is listed with no sha",
             committed={}, rows={rel: b"up\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             expect_listed=[rel],
             check={"sha": None, "diff_has": ["-up"], "identity": []}),
        dict(label="a deleted row judged push as a deletion is not listed",
             committed={}, rows={rel: b"up\n"},
             lock={rel: {"status": "tracked", "layer": "pure", "judged": {"verdict": "push", "deleted": "d" * 40}}},
             expect_listed=[]),
        dict(label="a deleted row the baseline no longer ships is not listed",
             committed={}, rows={},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             expect_listed=[]),
        dict(label="a tracked row with an unknown base is listed",
             committed={rel: b"mine\n"}, rows={rel: b"new\n"},
             lock={rel: {"status": "tracked", "layer": "pure", "base": None}},
             expect_listed=[rel]),
        dict(label="identity hits are listed on each selected row",
             files={skill: skill_text}, committed={rel: ("clean\n" + "The " + subsystem_id + " owns this.\n"
                                                         "Again " + subsystem_id + ".\n").encode()},
             rows={rel: b"clean\n"},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             expect_listed=[rel],
             check={"identity_lines": [2, 3]}),
        dict(label="since_verdict shows the change after the judged content",
             rel=".claude/commands/forked_since.md",
             committed={".claude/commands/forked_since.md": b"shared 1\nshared 2\nproject fork line\nuniversal fix\n"},
             rows={".claude/commands/forked_since.md": b"shared 1\nshared 2\n"},
             lock={".claude/commands/forked_since.md": {
                 "status": "forked", "layer": "pure",
                 "judged": _verdict(b"shared 1\nshared 2\nproject fork line\n", "fork")}},
             logs={".claude/commands/forked_since.md": ["c" * 40]},
             objects={"c" * 40 + ":.claude/commands/forked_since.md":
                      b"shared 1\nshared 2\nproject fork line\n"},
             expect_listed=[".claude/commands/forked_since.md"],
             check={"since_has": ["+universal fix"], "since_reason": None,
                    "diff_has": ["+project fork line", "+universal fix"]}),
        dict(label="since_verdict covers a tracked and a local row",
             committed={".claude/tools/t_since.py": b"a = 1\nb = 2\n",
                        ".claude/tools/l_since.py": b"a = 1\nb = 2\n"},
             rows={},
             lock={".claude/tools/t_since.py": {"status": "tracked", "layer": "pure",
                                                "judged": _verdict(b"a = 1\n", "keep-local")},
                   ".claude/tools/l_since.py": {"status": "local", "layer": "pure",
                                                "judged": _verdict(b"a = 1\n", "keep-local")}},
             logs={".claude/tools/t_since.py": ["c" * 40], ".claude/tools/l_since.py": ["c" * 40]},
             objects={"c" * 40 + ":.claude/tools/t_since.py": b"a = 1\n",
                      "c" * 40 + ":.claude/tools/l_since.py": b"a = 1\n"},
             expect_listed=[".claude/tools/l_since.py", ".claude/tools/t_since.py"],
             check_rows={".claude/tools/t_since.py": {"since_has": ["+b = 2"]},
                         ".claude/tools/l_since.py": {"since_has": ["+b = 2"]}}),
        dict(label="since_verdict truncates a long change",
             rel=".claude/commands/forked_long.md",
             committed={".claude/commands/forked_long.md": big_local},
             rows={},
             lock={".claude/commands/forked_long.md": {
                 "status": "forked", "layer": "pure",
                 "judged": _verdict(big_up, "fork")}},
             logs={".claude/commands/forked_long.md": ["c" * 40]},
             objects={"c" * 40 + ":.claude/commands/forked_long.md": big_up},
             expect_listed=[".claude/commands/forked_long.md"],
             check={"since_has": ["... truncated "]},
             since_truncated=True),
        dict(label="since_verdict is null with a reason when it cannot be read",
             committed={".claude/commands/no_verdict.md": b"fork = 1\n",
                        ".claude/commands/lost.md": b"fork = 2\n"},
             rows={},
             lock={".claude/commands/no_verdict.md": {"status": "forked", "layer": "pure"},
                   ".claude/commands/lost.md": {"status": "forked", "layer": "pure",
                                                "judged": _verdict(b"never committed\n", "fork")}},
             expect_listed=[".claude/commands/lost.md", ".claude/commands/no_verdict.md"],
             check_rows={".claude/commands/no_verdict.md": {"since_verdict": None,
                                                            "since_verdict_reason": "no-prior-verdict"},
                         ".claude/commands/lost.md": {"since_verdict": None,
                                                      "since_verdict_reason": "judged-content-unrecoverable"}}),
        dict(label="a held proof lists with its shipped subjects",
             committed={".claude/tools/alpha.py": b"x = 1\n", ".claude/tests/test_alpha.py": b"pass\n"},
             rows={".claude/tools/alpha.py": b"x = 1\n"},
             lock={".claude/tools/alpha.py": {"status": "tracked", "layer": "pure"},
                   ".claude/tests/test_alpha.py": {"status": "local", "layer": "pure",
                                                   "judged": {"sha": _sha(b"pass\n")}}},
             expect_listed=[".claude/tests/test_alpha.py"],
             check={"subjects": [{"tool": ".claude/tools/alpha.py", "status": "tracked"}]}),
        dict(label="a held proof kept-local on its current content is not listed",
             committed={".claude/tools/alpha.py": b"x = 1\n", ".claude/tests/test_alpha.py": b"pass\n"},
             rows={".claude/tools/alpha.py": b"x = 1\n"},
             lock={".claude/tools/alpha.py": {"status": "tracked", "layer": "pure"},
                   ".claude/tests/test_alpha.py": {"status": "local", "layer": "pure",
                                                   "judged": _verdict(b"pass\n", "keep-local")}},
             expect_listed=[]),
        dict(label="text output prints the since-verdict change",
             rel=".claude/commands/forked_text.md",
             committed={".claude/commands/forked_text.md": b"base\nchanged\n"},
             rows={},
             lock={".claude/commands/forked_text.md": {
                 "status": "forked", "layer": "pure",
                 "judged": _verdict(b"base\n", "fork")}},
             logs={".claude/commands/forked_text.md": ["c" * 40]},
             objects={"c" * 40 + ":.claude/commands/forked_text.md": b"base\n"},
             args=dict(as_json=False),
             expect_listed=[".claude/commands/forked_text.md"],
             text=["since verdict:", "+changed"]),
    ]
    base_rel = ".claude/tools/row.py"
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        row_rel = case.get("rel", base_rel)
        committed = case.get("committed", {})
        files = case.get("files", {path: data for path, data in committed.items()})
        lock = _table_lock(case, pin)
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=files, lock=lock)
            source = _table_source(engine, pin, case)
            args = dict(batch=20, as_json=True)
            args.update(case.get("args", {}))
            kwargs = dict(case={}, committed=committed, source=source)
            out = io.StringIO()
            with _planted_reads(engine, committed=committed, source=source,
                                home_user=case.get("home_user"), logs=case.get("logs"),
                                objects=case.get("objects")):
                with contextlib.redirect_stdout(out):
                    code = engine.v2_triage(root, lock, source, args["batch"], args["as_json"], None)
            assert code == 0, case["label"]
            output = out.getvalue()
            if args["as_json"]:
                rows = json.loads(output)
                listed = [row["relpath"] for row in rows]
                assert listed == case.get("expect_listed", []), (case["label"], listed, output)
                by_rel = {row["relpath"]: row for row in rows}
            else:
                listed = [path for path in case.get("expect_listed", [])]
                for path in listed:
                    assert path in output, (case["label"], path, output)
                for token in case.get("text", []):
                    assert token in output, (case["label"], token, output)
                rows = []
            check_one = case.get("check")
            if check_one is not None and rows:
                row = rows[0]
                assert set(row) == {"relpath", "status", "layer", "sha", "prior_verdict", "diff",
                                    "since_verdict", "since_verdict_reason", "identity", "subjects"}, row
                for key, expected in check_one.items():
                    if key == "identity_lines":
                        assert [hit["line"] for hit in row["identity"]] == expected, (case["label"], row["identity"])
                        assert all(set(hit) == {"id", "line", "kind", "excerpt"} for hit in row["identity"])
                    elif key == "since_has":
                        assert all(token in row["since_verdict"] for token in expected), (case["label"], row["since_verdict"])
                    elif key == "diff_has":
                        assert all(token in row["diff"] for token in expected), (case["label"], row["diff"])
                    elif key == "since_reason":
                        assert row["since_verdict_reason"] is expected, (case["label"], row["since_verdict_reason"])
                    else:
                        assert row[key] == expected, (case["label"], key, row.get(key), expected)
                if case.get("diff_suffix"):
                    assert row["diff"].splitlines()[-1].startswith(case["diff_suffix"]), row["diff"].splitlines()[-1]
                if case.get("since_truncated"):
                    assert row["since_verdict"].splitlines()[-1].startswith("... truncated "), row["since_verdict"]
            for path, expected in case.get("check_rows", {}).items():
                row = by_rel[path]
                for key, value in expected.items():
                    if key == "since_has":
                        assert all(token in row["since_verdict"] for token in value), (case["label"], path, row["since_verdict"])
                    else:
                        assert row[key] == value, (case["label"], path, key, row.get(key))


def test_since_verdict_empty_and_no_current_are_planted() -> None:
    """`_since_verdict`'s early outcomes that need no history: unchanged at the judged sha, no prior verdict,
    no current content."""
    engine = _load_engine()
    rel = ".claude/commands/forked_same.md"
    content = b"fork = 1\n"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "consumer"
        root.mkdir()
        _write(root / rel, content)
        with _planted_reads(engine):
            assert engine._since_verdict(root, rel, _sha(content), content) == ("", None)
            assert engine._since_verdict(root, rel, None, content) == (None, "no-prior-verdict")
            assert engine._since_verdict(root, rel, "a" * 40, None) == (None, "no-current-content")



def test_forget_decisions_are_a_table() -> None:
    """Whether `forget` drops a row or refuses it, from planted row bytes, the lock and the baseline head's
    manifest the next pull would adopt."""
    engine = _load_engine()
    rel = ".claude/tools/row.py"
    cases = [
        dict(label="a row file that exists refuses without --force",
             committed={rel: b"row\n"}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={}, error=("BaselineError", "row file exists; use --force: " + rel)),
        dict(label="a row file that exists drops with --force",
             committed={rel: b"row\n"}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={}, force=True, changed=[rel], gone=[rel], out=["forgot: " + rel]),
        dict(label="a missing row file drops",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={}, changed=[rel], gone=[rel], out=["forgot: " + rel]),
        dict(label="an unknown path is no change",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={}, relpaths=[".claude/tools/other.py"],
             out=["no change (not a row)", "not a row: .claude/tools/other.py"], gone=[]),
        dict(label="a mixed call drops the row and names the unknown path",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={}, relpaths=[rel, ".claude/tools/other.py"],
             changed=[rel], gone=[rel],
             out=["forgot: " + rel, "not a row: .claude/tools/other.py"]),
        dict(label="a row the head still ships refuses even with --force",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={rel: {"layer": "pure"}}, force=True,
             error=("BaselineError", rel),
             error_tokens=[f"judge {rel} --verdict push", f"classify {rel} --status local"]),
        dict(label="a held row refuses the whole call",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"},
                                 ".claude/tools/other.py": {"status": "tracked", "layer": "pure"}},
             head_rows={rel: {"layer": "pure"}}, relpaths=[rel, ".claude/tools/other.py"],
             error=("BaselineError", "the baseline head still ships " + rel)),
        dict(label="an offer row is not written back and may be forgotten",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={rel: {"layer": "pure", "sync": "offer"}}, changed=[rel], gone=[rel]),
        dict(label="a row outside the profile layers is not written back",
             committed={}, lock={rel: {"status": "tracked", "layer": "godot"}},
             head_rows={rel: {"layer": "godot"}}, layers=["pure"], changed=[rel], gone=[rel]),
        dict(label="a seed row the head ships refuses",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={rel: {"layer": "pure", "sync": "seed"}},
             error=("BaselineError", "the baseline head still ships " + rel)),
        dict(label="an offer under never_ship is hidden",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             never_ship=[".claude/tools/"],
             head_rows={rel: {"layer": "pure", "sync": "offer"}}, changed=[rel], gone=[rel]),
        dict(label="an auto row under never_ship is still refused",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             never_ship=[".claude/tools/"],
             head_rows={rel: {"layer": "pure", "sync": "auto"}},
             error=("BaselineError", "the baseline head still ships " + rel)),
        dict(label="a row the adopted head omits may be forgotten",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={".claude/tools/added.py": {"layer": "pure"}}, changed=[rel], gone=[rel]),
        dict(label="a row the adopted head added, not the pin, refuses",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_rows={rel: {"layer": "pure"}},
             error=("BaselineError", "the baseline head still ships " + rel)),
        dict(label="a head with no manifest fails closed",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_manifest=None,
             error=("BaselineError", "has no baseline.manifest.json")),
        dict(label="an unreadable head fails closed",
             committed={}, lock={rel: {"status": "tracked", "layer": "pure"}},
             head_unreadable=True,
             error=("BaselineError", "cannot read the baseline head")),
        dict(label="a profile with no layers resolves from the lock",
             committed={}, lock={rel: {"status": "tracked", "layer": "godot"}},
             lock_profile="pure", head_rows={rel: {"layer": "godot"}}, layers=None,
             changed=[rel], gone=[rel]),
    ]
    base_rel = ".claude/tools/row.py"
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        row_rel = case.get("rel", base_rel)
        lock_data = _table_lock(case, pin)
        if case.get("lock_profile"):
            lock_data["profile"] = case["lock_profile"]
        committed = case.get("committed", {})
        files = case.get("files", {path: data for path, data in committed.items()})
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=files, lock=lock_data, contract=False)
            before = (root / ".claude" / "baseline.lock.json").read_bytes()
            relpaths = case.get("relpaths", [row_rel])
            layers = case.get("layers", ["pure", "coding", "godot"])
            head_sha = None if case.get("head_unreadable") else pin
            if "head_manifest" in case:
                head_manifest = case["head_manifest"]
            else:
                head_manifest = _facts_manifest(case.get("head_rows", {}))
            planted = {"head_sha": head_sha, "head_manifest": head_manifest}
            args_ok = True
            out = io.StringIO()
            exc = None
            try:
                with _planted_reads(engine, committed=committed, source=None, **planted):
                    with contextlib.redirect_stdout(out):
                        code = engine.v2_forget(root, relpaths, case.get("force", False), None, layers)
            except engine.BaselineError as caught:
                exc = caught
            if "error" in case:
                kind, needle = case["error"]
                assert exc is not None, (case["label"], out.getvalue())
                assert type(exc).__name__ == kind and needle in str(exc), (case["label"], str(exc))
                for token in case.get("error_tokens", []):
                    assert _names(token, str(exc)), (case["label"], token, str(exc))
                assert (root / ".claude" / "baseline.lock.json").read_bytes() == before, case["label"]
                continue
            assert exc is None, (case["label"], type(exc).__name__, str(exc))
            assert code == 0, (case["label"], code)
            for token in case.get("out", []):
                assert token in out.getvalue(), (case["label"], token, out.getvalue())
            files_after = _read_table_lock(root)["files"]
            for path in case.get("gone", []):
                assert path not in files_after, (case["label"], path, files_after)
            for path in case.get("changed", []):
                assert path not in files_after, (case["label"], path, files_after)


def test_candidate_paths_are_a_table() -> None:
    """Which committed `.claude/` paths `candidates` lists, from planted files, lock rows and proof bindings."""
    engine = _load_engine()
    pin = "a" * 40
    shipped = ".claude/tools/shipped_tool.py"
    local_tool = ".claude/tools/local_tool.py"
    cases = [
        dict(label="an unjudged non-proof path lists", files={".claude/tools/new_tool.py": b"x = 1\n"},
             lock={}, listed=[".claude/tools/new_tool.py"]),
        dict(label="a path with a lock row is skipped", files={".claude/tools/known.py": b"x = 1\n"},
             lock={".claude/tools/known.py": {"status": "tracked", "layer": "pure"}}, listed=[]),
        dict(label="a case-variant lock row skips its path",
             files={".claude/tools/known.py": b"x = 1\n"},
             lock={".claude/tools/Known.py": {"status": "tracked", "layer": "pure"}}, listed=[]),
        dict(label="an unrowed path under never_ship is skipped",
             files={".claude/auto-memory/note.md": b"note\n"}, lock={}, never_ship=[".claude/auto-memory/"],
             listed=[]),
        dict(label="the lock file is skipped", files={}, lock={},
             relpaths=[".claude/baseline.lock.json"], listed=[]),
        dict(label="excluded prefixes and names are skipped",
             files={path: b"x\n" for path in (
                 ".claude/.cache/x.py", ".claude/logs/x.py", ".claude/scratch/x.py",
                 ".claude/tools/x.pyc", ".claude/tools/x.bak", ".claude/tools/.gitkeep",
                 ".claude/tools/self_evaluate_archive_old.md", ".claude/tools/worklog-pending-1.md",
                 ".claude/settings.local.json", ".claude/tool_resource_classes.txt")},
             lock={}, listed=[]),
        dict(label="an orphan proof is skipped",
             files={".claude/tests/test_orphan.py": b"pass\n"}, lock={}, listed=[]),
        dict(label="a proof named for a shipped tool lists",
             files={shipped: b"x = 1\n", ".claude/tests/test_shipped_tool.py": b"import shipped_tool\n"},
             lock={shipped: {"status": "tracked", "layer": "pure"}},
             listed=[".claude/tests/test_shipped_tool.py"]),
        dict(label="a proof named for a forked tool lists",
             files={shipped: b"x = 1\n", ".claude/tests/test_shipped_tool.py": b"import shipped_tool\n"},
             lock={shipped: {"status": "forked", "layer": "pure"}},
             listed=[".claude/tests/test_shipped_tool.py"]),
        dict(label="a proof named for a local tool is skipped",
             files={local_tool: b"y = 2\n", ".claude/tests/test_local_tool.py": b"import local_tool\n"},
             lock={local_tool: {"status": "local", "layer": "pure"}}, listed=[]),
        dict(label="a row-less proof with a lock row is skipped",
             files={shipped: b"x = 1\n", ".claude/tests/test_shipped_tool.py": b"import shipped_tool\n"},
             lock={shipped: {"status": "tracked", "layer": "pure"},
                   ".claude/tests/test_shipped_tool.py": {"status": "local", "layer": "pure"}}, listed=[]),
        dict(label="behavior-named proofs reaching a shipped tool list; local-only and empty ones do not",
             files={shipped: b"x = 1\n", local_tool: b"y = 2\n",
                    ".claude/tests/test_behaviour_by_import.py": b"import shipped_tool\n",
                    ".claude/tests/test_behaviour_by_load.py":
                        b"import importlib.util\nspec = importlib.util.spec_from_file_location('m', '.claude/tools/shipped_tool.py')\n",
                    ".claude/tests/test_behaviour_by_run.py":
                        b"import subprocess\nsubprocess.run(['python3', '.claude/tools/shipped_tool.py'])\n",
                    ".claude/tests/test_behaviour_only_local.py": b"import local_tool\n",
                    ".claude/tests/test_behaviour_nothing.py": b"pass\n"},
             lock={shipped: {"status": "tracked", "layer": "pure"},
                   local_tool: {"status": "local", "layer": "pure"}},
             listed=[".claude/tests/test_behaviour_by_import.py",
                     ".claude/tests/test_behaviour_by_load.py",
                     ".claude/tests/test_behaviour_by_run.py"]),
        dict(label="a non-proof test helper path lists",
             files={".claude/tests/helper.py": b"pass\n"}, lock={},
             listed=[".claude/tests/helper.py"]),
    ]
    for index, case in enumerate(cases):
        lock = _planted_lock(pin, case.get("lock", {}))
        if "never_ship" in case:
            lock["never_ship"] = case["never_ship"]
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=case["files"], lock=lock, contract=False)
            for path in case["files"]:
                _write(root / path, case["files"][path])
            relpaths = case.get("relpaths", sorted(case["files"]))
            with _planted_reads(engine, source=None):
                got = engine.candidate_paths(root, lock, relpaths)
            assert got == case["listed"], (case["label"], got)


def test_candidates_command_prints_planted_candidates_and_profile_layers() -> None:
    """`candidates` output from planted committed paths and manifest layers: candidates outside the profile
    count only in the profile line, an empty listing says so, and a non-repository refuses."""
    engine = _load_engine()
    pin = "a" * 40
    rel = ".claude/tools/new_tool.py"
    cases = [
        dict(label="a candidate in another layer counts outside the profile",
             tracked=[rel], manifest={rel: {"layer": "godot"}}, layers=["pure"],
             out=[], not_out=[rel],
             line="profile: pure — 1 candidate(s) outside profile not shown"),
        dict(label="a candidate in the profile prints",
             tracked=[rel], manifest={rel: {"layer": "pure"}}, layers=["pure"],
             out=[rel]),
        dict(label="all layers print the candidate with no profile line",
             tracked=[rel], manifest={rel: {"layer": "godot"}},
             layers=["pure", "coding", "godot"], out=[rel], not_out=["profile:"]),
        dict(label="no candidates says so",
             tracked=[], manifest={}, layers=["pure"], out=[],
             line="profile: pure — 0 candidate(s) outside profile not shown"),
        dict(label="an unreadable repository refuses",
             tracked=[], manifest={}, layers=["pure"], ls_files_fails=True,
             error="candidates requires the project to be a git repository"),
    ]
    for index, case in enumerate(cases):
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files={rel: b"x = 1\n"}, lock=_planted_lock(pin, {}), contract=False)
            baseline_dir = Path(tmp) / "baseline"
            baseline_dir.mkdir()
            _write_json(baseline_dir / "baseline.manifest.json",
                        {"version": 2, "files": [{"path": path, **item}
                                                 for path, item in case["manifest"].items()]})
            out = io.StringIO()
            exc = None
            try:
                with _planted_reads(engine, source=None, tracked_files=case["tracked"],
                                    ls_files_fails=case.get("ls_files_fails", False)):
                    with contextlib.redirect_stdout(out):
                        engine.cmd_candidates(root, _planted_lock(pin, {}), case["layers"], str(baseline_dir))
            except SystemExit as caught:
                exc = caught
            if "error" in case:
                assert exc is not None and case["error"] in str(exc), (case["label"], repr(exc))
                continue
            text = out.getvalue()
            assert exc is None, (case["label"], exc)
            for token in case.get("out", []):
                assert token in text, (case["label"], token, text)
            for token in case.get("not_out", []):
                assert token not in text, (case["label"], token, text)
            if "line" in case:
                assert case["line"] in text, (case["label"], text)
            if not case["tracked"]:
                assert "(no candidates — every committed .claude/ artifact is known to the lock)" in text, text


def test_planted_reads_refuses_an_unplanted_ls_files_call() -> None:
    """An `ls-files` read a case did not plant raises the helper's unexpected-call refusal, never a
    TypeError from iterating its unset default."""
    engine = _load_engine()
    with tempfile.TemporaryDirectory() as tmp:
        with _planted_reads(engine):
            try:
                engine._git(Path(tmp), ["ls-files", "--", ".claude"])
            except AssertionError as exc:
                assert "unexpected git call" in str(exc), str(exc)
            else:
                raise AssertionError("planted_reads answered an unplanted ls-files read")


def test_author_start_decisions_are_planted() -> None:
    """`author start`'s refusal, reuse and creation branches from a planted lock, worktree and owner file;
    the live case keeps the real worktree creation and CLI transport."""
    engine = _load_engine()
    pin = "a" * 40
    session = "s5plant1-full-session-id"
    session8 = session[:8]
    branch = "author/" + session8
    cases = [
        dict(label="no session refuses with exit 2", session=None, code=2,
             stderr="unset or shorter than 8 characters"),
        dict(label="a short session refuses with exit 2", session="abc", code=2,
             stderr="unset or shorter than 8 characters"),
        dict(label="a v1 lock refuses", session=session, schema=1,
             error=("BaselineError", "v1 lock is read-only; run migrate first")),
        dict(label="an existing worktree without an owner file refuses",
             session=session, worktree_exists=True, code=1, stderr="worktree exists without an owner file"),
        dict(label="an owner file naming another session refuses",
             session=session, worktree_exists=True, owner="other-session", branch=branch,
             code=1, stderr="owned by another session"),
        dict(label="a worktree on another branch refuses",
             session=session, worktree_exists=True, owner=session, branch="author/other",
             code=1, stderr="owned by another session"),
        dict(label="a matching owner and branch reuses the worktree",
             session=session, worktree_exists=True, owner=session, branch=branch,
             code=0, reused=True),
        dict(label="a fresh call creates the worktree and writes the owner file",
             session=session, code=0, create=True),
        dict(label="a baseline failure propagates without an owner file",
             session=session, ensure_fails=True,
             error=("BaselineError", "planted baseline failure")),
        dict(label="a worktree failure propagates without an owner file",
             session=session, add_fails=True,
             error=("BaselineError", "planted add failure")),
    ]
    for case in cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), lock=_table_lock(
                {"schema": case.get("schema", 2),
                 "lock": {".claude/tools/x.py": {"status": "tracked", "layer": "pure"}}}, pin), contract=False)
            worktrees = root / ".claude" / ".cache" / "baseline-worktrees"
            worktree = worktrees / session8
            owner_file = worktrees / (session8 + ".owner")
            if case.get("worktree_exists"):
                worktree.mkdir(parents=True)
                if "owner" in case:
                    _write(owner_file, (case["owner"] + "\n").encode())
            calls = []
            created = []

            def fake_ensure(lock, root_arg, baseline_dir):
                if case.get("ensure_fails"):
                    raise engine.BaselineError("planted baseline failure")
                class _Source:
                    sha = pin
                    def close(self): pass
                return _Source()

            def fake_add(cache, args):
                calls.append((cache, list(args)))
                if case.get("add_fails"):
                    raise engine.BaselineError("planted add failure")
                created.append(Path(args[2]))
                Path(args[2]).mkdir(parents=True, exist_ok=True)

            out, err = io.StringIO(), io.StringIO()
            exc = None
            saved_session = os.environ.get("CLAUDE_CODE_SESSION_ID")
            try:
                if case["session"] is None:
                    os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
                else:
                    os.environ["CLAUDE_CODE_SESSION_ID"] = case["session"]
                with mock.patch.object(engine, "ensure_baseline", fake_ensure), \
                        mock.patch.object(engine, "add_worktree", fake_add), \
                        mock.patch.object(engine, "_git_text", lambda repo, args: case.get("branch", "")), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = engine.cmd_author_start(root)
            except engine.BaselineError as caught:
                exc = caught
            finally:
                if saved_session is None:
                    os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
                else:
                    os.environ["CLAUDE_CODE_SESSION_ID"] = saved_session
            if "error" in case:
                kind, needle = case["error"]
                assert exc is not None, (case["label"], out.getvalue(), err.getvalue())
                assert type(exc).__name__ == kind and needle in str(exc), (case["label"], str(exc))
                assert not owner_file.exists(), (case["label"], "owner file written")
                continue
            assert exc is None, (case["label"], type(exc).__name__, str(exc))
            assert code == case["code"], (case["label"], code, err.getvalue())
            if "stderr" in case:
                assert case["stderr"] in err.getvalue(), (case["label"], err.getvalue())
            if case.get("reused"):
                assert out.getvalue().strip() == str(worktree), out.getvalue()
                assert calls == [], calls
            if case.get("create"):
                cache = (root / engine.CACHE_CLONE).resolve()
                assert calls == [(cache, ["-b", branch, str(worktree), pin])], calls
                assert owner_file.read_text(encoding="utf-8") == case["session"] + "\n"
                assert out.getvalue().strip() == str(worktree), out.getvalue()



def test_classify_closure_delta_and_held_proof_output_are_planted() -> None:
    """The layer-closure delta a classification prints and the held-proof line a local proof lands with,
    both from planted facts."""
    engine = _load_engine()
    pin = "a" * 40
    skill = ".claude/skills/demo/SKILL.md"
    detail = ".claude/skills/demo/reference/detail.md"
    skill_text = b"Read [detail](reference/detail.md) first.\n"
    lock = _planted_lock(pin, {skill: {"status": "tracked", "layer": "pure"},
                               detail: {"status": "tracked", "layer": "pure"}})
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={skill: skill_text, detail: b"detail\n"}, lock=lock)
        source = _table_source(engine, pin, {
            "rows": {skill: skill_text, detail: b"detail\n"},
            "manifest": {skill: {"layer": "pure"}}})
        code, exc, out = _call_planted(
            engine, root,
            lambda: engine.v2_classify(root, [detail], "local", None, None, True, None),
            case={}, committed={skill: skill_text, detail: b"detail\n"}, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        assert "layer-closure: this write adds 1 finding(s)" in out, out
        assert skill + ": local-only " + detail in out, out
        code, exc, out = _call_planted(
            engine, root,
            lambda: engine.v2_classify(root, [skill], "local", None, None, True, None),
            case={}, committed={skill: skill_text, detail: b"detail\n"}, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        assert skill + ": local-only" not in out, out

    tool = ".claude/tools/alpha.py"
    proof = ".claude/tests/test_alpha.py"
    content = {tool: b"x = 1\n", proof: b"pass\n"}
    lock = _planted_lock(pin, {tool: {"status": "tracked", "layer": "pure"}})
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files=content, lock=lock)
        source = _table_source(engine, pin, {"rows": {tool: b"x = 1\n", proof: b"pass\n"}, "manifest": {}})
        code, exc, out = _call_planted(
            engine, root,
            lambda: engine.v2_classify(root, [proof], "local", None, None, False, None),
            case={}, committed=content, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        assert "held-proof: " + proof + " (subjects: " + tool + " tracked)" in out, out

    lock = _planted_lock(pin, {tool: {"status": "local", "layer": "pure"}})
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={**content, tool: b"x = 2\n"}, lock=lock)
        source = _table_source(engine, pin, {"rows": {}, "manifest": {}})
        code, exc, out = _call_planted(
            engine, root,
            lambda: engine.v2_classify(root, [proof], "local", None, None, False, None),
            case={}, committed=content, source=source)
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        assert "held-proof:" not in out, out


def test_judge_notes_error_and_ci_rule_are_planted() -> None:
    """The advisory dependents scan that fails says so on planted facts; the CI hand-off decision follows a
    planted baseline workflow and `--run-proofs`."""
    engine = _load_engine()
    helper, user = _REV_HELPER, _REV_USER
    pin = "a" * 40
    local = b"def keep(a):\n    return a\n"
    rows = {helper: _REV_V1, user: b"import rev_helper\nrev_helper.goes()\n"}
    lock = _planted_lock(pin, {helper: {"status": "tracked", "layer": "pure"},
                               user: {"status": "tracked", "layer": "pure"}})
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={helper: local}, lock=lock)
        source = _table_source(engine, pin, {"rows": rows,
                                             "manifest": {path: {"layer": "pure"} for path in rows}})
        real = engine.layer_closure.dependents

        def broken(*_a, **_k):
            raise OSError("planted scan failure")

        engine.layer_closure.dependents = broken
        try:
            code, exc, out = _call_planted(
                engine, root,
                lambda: engine.v2_judge(root, [helper], "push", False, False, False),
                case={}, committed={helper: local}, source=source)
        finally:
            engine.layer_closure.dependents = real
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        assert "dependents: not checked" in out, out
        assert _read_table_lock(root)["files"][helper]["judged"]["verdict"] == "push"

    source = _facts(engine, {}, sha=pin)
    lock = {"files": {}}
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={}, lock=_planted_lock(pin, {}))
        with _planted_reads(engine, committed={}, source=source, baseline_ci=True):
            engine._PROOF_RUN.update(here=False, noted=False)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                first = engine._proofs_left_to_ci(lock, source)
                second = engine._proofs_left_to_ci(lock, source)
            assert first is True and second is True, (first, second)
            assert err.getvalue().count("publish PR's CI") == 1, err.getvalue()
            engine._PROOF_RUN.update(here=True, noted=False)
            assert engine._proofs_left_to_ci(lock, source) is False
        with _planted_reads(engine, committed={}, source=source, baseline_ci=False):
            engine._PROOF_RUN.update(here=False, noted=False)
            assert engine._proofs_left_to_ci(lock, source) is False
        assert engine._proofs_left_to_ci(lock, None) is False


def test_v2_classify_success_refusal_and_repeat() -> None:
    rel = ".claude/tools/classify.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}}
        )
        first = _run(root, "classify", rel, "--status", "local", "--force")
        assert first.returncode == 0, first.stderr.decode(errors="replace")
        assert _load_lock(root)["files"][rel]["status"] == "local"
        repeat = _run(root, "classify", rel, "--status", "local")
        _assert_no_change(repeat)
        refusal = _run(root, "classify", rel, "--status", "tracked")
        assert refusal.returncode == 1, refusal.stdout.decode(errors="replace")
        bad = _run(root, "classify", "tools/not-normalized.py", "--status", "local")
        assert bad.returncode == 2


def test_intent_to_add_path_reads_its_working_bytes() -> None:
    # `git add -N` puts the empty blob in the index; classify then judged a new file as empty content.
    engine = _load_engine()
    rel = ".claude/hooks/_new_helper.py"
    with _fixture() as path:
        root = Path(path) / "repo"
        (root / ".claude" / "hooks").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / rel).write_bytes(b"VALUE = 1\n")
        subprocess.run(["git", "-C", str(root), "add", "-N", rel], check=True)
        assert engine._git_contents(root, [rel]) == {rel: b"VALUE = 1\n"}, engine._git_contents(root, [rel])


def test_many_paths_read_without_one_oversized_command_line() -> None:
    # The intent-to-add probe once named every path on the git command line; Windows refuses a line past
    # 32,767 characters (WinError 206), which aborted `check` on the real lock's tracked-file count.
    engine = _load_engine()
    with _fixture() as path:
        root = Path(path) / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        rels = [f".claude/tools/{'long_name_' * 6}{i:04d}.py" for i in range(700)]
        (root / ".claude" / "tools").mkdir(parents=True)
        for rel in rels:
            (root / rel).write_bytes(b"VALUE = 1\n")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        got = engine._git_contents(root, rels)
        assert len(got) == len(rels) and set(got.values()) == {b"VALUE = 1\n"}, len(got)


def test_relpaths_after_an_option_parse_on_every_python() -> None:
    # Python before 3.12.7 lets the empty `relpaths` match at `op` when an option follows it, so a
    # trailing relpath is `unrecognized arguments`; Ubuntu 24.04 ships 3.12.3.
    rel = ".claude/tools/classify.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}}
        )
        result = _run(root, "classify", "--status", "local", "--force", rel)
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        assert _load_lock(root)["files"][rel]["status"] == "local"


def test_v2_classify_layer_sets_overrides_from_and_refuses_unknown() -> None:
    """The CLI grammar for classify's layer and input flags: each invalid use exits 2 before any write."""
    rel = ".claude/tools/layered.py"
    with _fixture() as path:
        root = path / "consumer"
        root.mkdir(parents=True)
        for args, token in (
            (["classify", rel, "--status", "local", "--layer", "universal"], b"--layer"),
            (["judge", rel, "--verdict", "keep-local", "--layer", "pure"], b"--layer"),
            (["classify", rel, "--status", "local", "--relayer"], b"--relayer"),
            (["classify", rel, "--status", "local", "--inputs", ".claude/tools/a.py"], b"--inputs"),
            (["classify", rel, "--status", "composed"], b"--inputs"),
            (["classify", rel, "--status", "nope"], b"--status"),
        ):
            result = _run(root, *args)
            assert result.returncode == 2, (args, _out(result))
            assert token in result.stderr, (args, result.stderr)


def test_classify_cli_wires_layer_relayer_force_and_from_through_main() -> None:
    """Valid `--layer`/`--relayer`, `--force` and `--from` reach `v2_classify`'s positional parameters
    through `main`'s parser: each moves the row layer or status it names, on planted reads."""
    engine = _load_engine()
    rel = ".claude/tools/row.py"
    src = ".claude/tools/layer_source.py"
    content = b"v = 1\n"
    cases = [
        dict(label="--layer with --relayer moves an existing row's layer",
             committed={rel: content}, rows={rel: content}, files={rel: content},
             lock={rel: {"status": "local", "layer": "pure"}},
             argv=["classify", rel, "--status", "local", "--layer", "coding", "--relayer"],
             after={rel: {"status": "local", "layer": "coding",
                          "judged": {"sha": _sha(content)}}}),
        dict(label="--force changes an existing row's status",
             committed={rel: content}, rows={rel: content}, files={rel: content},
             lock={rel: {"status": "tracked", "layer": "pure"}},
             argv=["classify", rel, "--status", "local", "--force"],
             after={rel: {"status": "local", "layer": "pure",
                          "judged": {"sha": _sha(content)}}}),
        dict(label="--from takes the source row's layer",
             committed={rel: content}, rows={rel: content}, files={rel: content, src: b"s = 1\n"},
             lock={src: {"status": "tracked", "layer": "godot"}},
             argv=["classify", rel, "--status", "local", "--from", src],
             after={rel: {"status": "local", "layer": "godot",
                          "judged": {"sha": _sha(content)}}}),
    ]
    for index, case in enumerate(cases):
        pin = "%040x" % (index + 1)
        lock = _table_lock(case, pin)
        with tempfile.TemporaryDirectory() as tmp:
            root = _planted_root(Path(tmp), files=case["files"], lock=lock)
            source = _table_source(engine, pin, case)
            with mock.patch.object(engine, "project_root", return_value=root):
                code, exc, out = _call_planted(
                    engine, root, lambda: engine.main(case["argv"]),
                    case=case, committed=case["committed"], source=source)
            assert exc is None and code == 0, (case["label"], code, type(exc).__name__, str(exc), out)
            got = _read_table_lock(root)["files"]
            for path, expected in case["after"].items():
                assert got.get(path) == expected, (case["label"], path, got.get(path))










def test_v2_judge_success_refusal_and_repeat() -> None:
    """The judge CLI's own wiring: one verdict over a real fixture, its help and usage refusals; the verdict
    decisions themselves are the planted judge table."""
    rel = ".claude/tools/judge.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}}
        )
        first = _run(root, "judge", rel, "--verdict", "keep-local")
        assert first.returncode == 0, first.stderr.decode(errors="replace")
        assert _load_lock(root)["files"][rel]["judged"]["verdict"] == "keep-local"
        invalid = _run(root, "judge", rel, "--verdict", "nope")
        assert invalid.returncode == 2, invalid.stderr.decode(errors="replace")
        assert b"accepts:" in invalid.stderr and b"example:" in invalid.stderr, \
            invalid.stderr.decode(errors="replace")
        legacy = _run(root, "--verdict", "nope", "judge", rel)
        assert legacy.returncode == 2 and b"accepts:" in legacy.stderr, \
            legacy.stderr.decode(errors="replace")
        helped = _run(root, "judge", "--help")
        posted = (helped.stdout + helped.stderr).decode(errors="replace")
        assert helped.returncode == 0 and "--verdict" in posted and "accepts:" in posted, posted
        for other_op_flag in ("--merge", "--template", "--status"):
            assert other_op_flag not in posted, posted
        short = _run(root, "judge", "-h")
        short_posted = (short.stdout + short.stderr).decode(errors="replace")
        assert short.returncode == 0 and "accepts:" in short_posted, short_posted


def test_v2_judge_commit_reads_that_commit_not_the_shared_index() -> None:
    # A peer's staged edit sits in the shared index; `publish --from-commit` compares the
    # judged sha with the commit's blob, so the judgment must read the same blob.
    rel = ".claude/tools/pinned.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}}
        )
        (root / rel).write_bytes(b"value = 2\n")
        pinned = _commit(root, "pinned content")
        (root / rel).write_bytes(b"value = 3\n")
        _git(root, "add", rel)
        result = _run(root, "judge", rel, "--verdict", "push", "--commit", pinned)
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        assert _load_lock(root)["files"][rel]["judged"]["sha"] == _sha(b"value = 2\n")
        missing = _run(root, "judge", ".claude/tools/absent.py", "--verdict", "push", "--commit", pinned)
        assert missing.returncode == 1


def test_judge_push_records_a_committed_deletion_of_a_file_upstream_carries() -> None:
    """A deliberate local deletion of a shipped file publishes as a deletion: `judge --verdict push` on the
    absent row records it once HEAD's history holds the deletion. A deleted file upstream lacks has nothing
    to publish, so its push is still refused."""
    rel = ".claude/tools/retired.py"
    other = ".claude/tools/local_only.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}, other: {"manifest": False, "local": b"value = 2\n"}}
        )
        _git(root, "rm", "-q", "--", rel, other)
        _commit(root, "retire both")
        result = _run(root, "judge", rel, "--verdict", "push")
        assert result.returncode == 0, (result.stdout + result.stderr).decode(errors="replace")
        assert _load_lock(root)["files"][rel]["judged"]["verdict"] == "push", _load_lock(root)["files"][rel]
        listed = _run(root, "paths", "--verdict", "push", "--unshipped", "--json")
        assert rel in json.loads(listed.stdout.decode()), listed.stdout.decode(errors="replace")
        local_only = _run(root, "judge", other, "--verdict", "push")
        assert local_only.returncode == 1, local_only.stdout.decode(errors="replace")


_REV_HELPER, _REV_USER, _REV_OTHER = ".claude/tools/rev_helper.py", ".claude/tools/rev_user.py", ".claude/tools/rev_other.py"
_REV_V1 = b"def keep(a):\n    return a\n\n\ndef gone():\n    return 1\n"














def test_candidates_lists_an_unjudged_path_and_skips_a_never_ship_path() -> None:
    """X2 D1: a `.claude/` path with no row is unjudged, so `candidates` lists it. A path under the
    lock's `never_ship` prefix is project-owned (`local`), so it is never a candidate."""
    unjudged = ".claude/tools/new_tool.py"
    policy = ".claude/auto-memory/note.md"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, {})
        _write(root / unjudged, b"value = 1\n")
        _write(root / policy, b"# note\n")
        _commit(root, "new files")
        lock = _load_lock(root)
        lock["never_ship"] = [".claude/auto-memory/"]
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "never_ship")
        result = _run_baseline(root, baseline, "candidates")
        out = result.stdout.decode("utf-8", errors="replace")
        assert result.returncode == 0, out + result.stderr.decode("utf-8", errors="replace")
        assert unjudged in out.splitlines(), out
        assert policy not in out, out






def test_a_never_ship_prefix_hides_an_upstream_offer_but_never_an_upstream_row_a_pull_delivers() -> None:
    """`never_ship` is the project's own directory: an upstream offer under it is no work item. An `auto` row the
    baseline delivers under it still is one, because a shipped proof may read it, and a bare pull writes it."""
    offer = ".claude/auto-memory/foreign.md"
    fixture = ".claude/tests/fixtures/rows.json"
    shipped = ".claude/tools/shipped_tool.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, {
            offer: {"row": False, "local": None, "sync": "offer", "upstream": b"upstream memory\n"},
            fixture: {"row": False, "local": None, "upstream": b"[]\n"},
            shipped: {"row": False, "local": None, "upstream": b"upstream tool\n"},
        })
        lock = _load_lock(root)
        lock["never_ship"] = [".claude/auto-memory/", ".claude/tests/fixtures/"]
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "never_ship")
        result = _run_baseline(root, baseline, "check", "--json")
        output = _out(result)
        results = json.loads(result.stdout.decode("utf-8"))["results"]
        assert results.get(shipped) == "new-upstream" and results.get(fixture) == "new-upstream", output
        assert offer not in results, results
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert (root / fixture).read_bytes() == b"[]\n" and (root / shipped).is_file(), _out(pull)
        assert not (root / offer).exists(), "an offer under a never_ship prefix was pulled"


def _proof_rows(*specs: tuple[str, str, bytes]) -> dict[str, dict]:
    return {rel: {"status": status, "upstream": body, "manifest": status != "local"} for rel, status, body in specs}

















def test_v2_triage_json_fields_and_truncation() -> None:
    rel = ".claude/tools/triage.py"
    with _fixture() as path:
        upstream = ("\n".join("upstream %03d" % i for i in range(180)) + "\n").encode()
        local = ("\n".join("local %03d" % i for i in range(180)) + "\n").encode()
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": upstream, "local": local}}
        )
        result = _run_baseline(root, baseline, "triage", "--batch", "1", "--json")
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        rows = _json_output(result)
        assert len(rows) == 1
        assert set(rows[0]) == {"relpath", "status", "layer", "sha", "prior_verdict", "diff", "since_verdict",
                                "since_verdict_reason", "identity", "subjects"}
        assert rows[0]["identity"] == []
        assert rows[0]["relpath"] == rel
        assert rows[0]["status"] == "tracked"
        assert rows[0]["sha"] == _sha(local)
        assert "... truncated " in rows[0]["diff"].splitlines()[-1]
        repeat = _run_baseline(root, baseline, "triage", "--batch", "1", "--json")
        assert repeat.returncode == 0 and repeat.stdout == result.stdout
        refusal = _run_baseline(root, baseline, "triage", "--batch", "0")
        assert refusal.returncode == 2


def _verdict(content: bytes, verdict: str) -> dict:
    return {"sha": _sha(content), "verdict": verdict, "at": "2026-01-01T00:00:00Z",
            "borderline": False, "confirmed_at": None}

















def test_v2_forget_success_refusal_and_repeat() -> None:
    rel = ".claude/tools/forget.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n", "manifest": False}}
        )
        refusal = _run_baseline(root, baseline, "forget", rel)
        assert refusal.returncode == 1
        first = _run_baseline(root, baseline, "forget", rel, "--force")
        assert first.returncode == 0, first.stderr.decode(errors="replace")
        assert rel not in _load_lock(root)["files"]
        repeat = _run_baseline(root, baseline, "forget", rel)
        assert repeat.returncode == 0
        assert "no change" in (repeat.stdout + repeat.stderr).decode().lower()






def _republish_manifest(baseline: Path, paths: list[str]) -> None:
    """A new baseline head whose manifest ships exactly `paths`, after the lock's pin."""
    _write_json(baseline / "baseline.manifest.json",
                {"version": 2, "files": [{"path": p, "layer": "pure", "sync": "auto"} for p in paths]})
    _commit(baseline, "head after the pin")






def test_v2_gc_success_refusal_and_repeat() -> None:
    drop_local = ".claude/tools/drop_local.py"
    drop_fork = ".claude/tools/drop_fork.py"
    keep = ".claude/tools/keep.py"
    with _fixture() as path:
        rows = {
            drop_local: {"status": "local", "local": None},
            drop_fork: {"status": "forked", "local": None},
            keep: {"status": "tracked", "local": None},
        }
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(path, rows)
        result = _run(root, "gc")
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        output = (result.stdout + result.stderr).decode()
        assert "drop" in output and "keep-tracked" in output
        assert f"judge {keep} --verdict push" in output and f"classify {keep} --status local" in output
        apply_result = _run(root, "gc", "--apply")
        assert apply_result.returncode == 0, apply_result.stderr.decode(errors="replace")
        lock = _load_lock(root)
        assert drop_local not in lock["files"] and drop_fork not in lock["files"]
        assert keep in lock["files"]
        repeat = _run(root, "gc", "--apply")
        _assert_no_change(repeat)
        corrupt = _load_lock(root)
        corrupt["files"][".claude/tools/bad.py"] = {"status": "unknown", "layer": "pure"}
        _write_json(root / ".claude" / "baseline.lock.json", corrupt)
        refused = _run(root, "gc", "--apply")
        assert refused.returncode == 1


def test_v2_classify_local_declines_an_upstream_only_path() -> None:
    """A consumer that deliberately does not carry an upstream file records that with
    `classify --status local`: the row keeps the path out of `new-upstream`, and `gc` keeps it
    although the local file is absent. A path upstream lacks too is still refused."""
    declined = ".claude/commands/declined.md"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {declined: {"upstream": b"upstream body\n", "local": None}}
        )
        lock = _load_lock(root)
        del lock["files"][declined]
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "no row")
        before = _json_output(_run_baseline(root, baseline, "check", "--json"))
        assert before["results"][declined] == "new-upstream"

        first = _run_baseline(root, baseline, "classify", declined, "--status", "local")
        assert first.returncode == 0, (first.stdout + first.stderr).decode(errors="replace")
        row = _load_lock(root)["files"][declined]
        assert row["status"] == "local" and row["absent"] is True
        assert "verdict" not in row["judged"]
        assert row["judged"]["sha"] == _sha(b"upstream body\n")
        _assert_no_change(_run_baseline(root, baseline, "classify", declined, "--status", "local"))

        strict = _run_baseline(root, baseline, "check", "--strict", "--json")
        assert strict.returncode == 0, strict.stdout.decode(errors="replace")
        assert _json_output(strict)["results"][declined] == "local"

        gc_result = _run(root, "gc", "--apply")
        assert gc_result.returncode == 0, gc_result.stderr.decode(errors="replace")
        assert "keep-declined: " + declined in gc_result.stdout.decode()
        assert declined in _load_lock(root)["files"]

        typo = _run_baseline(root, baseline, "classify", ".claude/commands/nowhere.md", "--status", "local")
        assert typo.returncode == 1, typo.stdout.decode(errors="replace")
        tracked = _run_baseline(root, baseline, "classify", declined, "--status", "tracked", "--force")
        assert tracked.returncode == 1, tracked.stdout.decode(errors="replace")

        adopted = _run_baseline(root, baseline, "pull", declined, "--force")
        assert adopted.returncode == 0, (adopted.stdout + adopted.stderr).decode(errors="replace")
        assert (root / declined).read_bytes() == b"upstream body\n"
        assert "absent" not in _load_lock(root)["files"][declined]




def test_pull_and_update_lock_with_layers_keep_the_lock_profile() -> None:
    """`--layers` scopes one call; it never rewrites the profile the lock adopted. A pull that saved
    it once made the next bare pull take every godot row into a pure,coding consumer."""
    taken = ".claude/commands/taken.md"
    synced = ".claude/commands/synced.md"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {taken: {"upstream": b"new body\n", "local": None, "row": False},
                   synced: {"upstream": b"same\n"}})
        lock = _load_lock(root)
        lock["profile"] = "pure,coding"
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "pure,coding profile")
        pulled = _run_baseline(root, baseline, "pull", taken, "--layers", "pure,coding,godot")
        assert pulled.returncode == 0, (pulled.stdout + pulled.stderr).decode(errors="replace")
        assert (root / taken).read_bytes() == b"new body\n"
        assert _load_lock(root)["profile"] == "pure,coding"

        _commit(root, "pulled")
        moved = _run_baseline(root, baseline, "update-lock", synced, "--layers", "pure,coding,godot")
        assert moved.returncode == 0, (moved.stdout + moved.stderr).decode(errors="replace")
        assert _load_lock(root)["profile"] == "pure,coding"


def test_a_row_upstream_relayers_out_of_the_profile_leaves_with_its_file() -> None:
    """Upstream moves a held row to a layer this profile lacks. A pull that wrote that layer into the
    lock hid the row from `check` and every later pull, so the file went stale beside its in-profile
    subject. The row reads `removed-upstream`; a bare pull retires an unmodified copy and keeps an
    edited one as the project's own."""
    clean, edited = ".claude/tests/test_clean.py", ".claude/tests/test_edited.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, {
            clean: {"layer": "coding", "upstream": b"a = 1\n"},
            edited: {"layer": "coding", "upstream": b"b = 1\n", "local": b"b = 2\n"},
        })
        lock = _load_lock(root)
        lock["profile"] = "pure,coding"
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "pure,coding profile")
        _write_json(baseline / "baseline.manifest.json", {"version": 2, "files": [
            {"path": rel, "layer": "godot", "sync": "auto"} for rel in (clean, edited)]})
        _commit(baseline, "relayer both rows to godot")

        results = _json_output(_run_baseline(root, baseline, "check", "--json"))["results"]
        assert results[clean] == "removed-upstream", results
        assert results[edited] == "removed-upstream", results

        pulled = _run_baseline(root, baseline, "pull")
        assert pulled.returncode == 0, (pulled.stdout + pulled.stderr).decode(errors="replace")
        files = _load_lock(root)["files"]
        assert clean not in files and not (root / clean).exists(), files.get(clean)
        assert files[edited]["status"] == "local" and files[edited]["layer"] == "coding", files[edited]
        assert (root / edited).read_bytes() == b"b = 2\n"


def test_v2_fork_success_and_repeat() -> None:
    rel = ".claude/tools/fork.py"
    with _fixture() as path:
        root, baseline, _remote_path, commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}}
        )
        first = _run_baseline(root, baseline, "fork", rel)
        assert first.returncode == 0, first.stderr.decode(errors="replace")
        entry = _load_lock(root)["files"][rel]
        assert entry["status"] == "forked" and entry["base"] == commit_sha
        assert "verdict" not in entry["judged"] and entry["judged"]["sha"]
        state = _run_baseline(root, baseline, "check", "--json")
        assert _json_output(state)["results"][rel] == "forked"
        repeat = _run_baseline(root, baseline, "fork", rel)
        _assert_no_change(repeat)
        refusal = _run_baseline(root, baseline, "fork", ".claude/tools/not-a-row.py")
        assert refusal.returncode == 1

def test_v2_track_success_refusal_and_repeat() -> None:
    rel = ".claude/tools/track.py"
    local = b"value = 1\n"
    advanced = ".claude/tools/track_advanced.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path,
            {
                rel: {"status": "forked", "upstream": local, "local": local},
                advanced: {"status": "forked", "upstream": local, "local": local},
            },
        )
        first = _run_baseline(root, baseline, "track", rel)
        assert first.returncode == 0, first.stderr.decode(errors="replace")
        entry = _load_lock(root)["files"][rel]
        assert entry["status"] == "tracked" and "base" not in entry and "judged" not in entry, entry
        repeat = _run_baseline(root, baseline, "track", rel)
        _assert_no_change(repeat)
        refusal = _run_baseline(root, baseline, "track", ".claude/tools/missing.py")
        assert refusal.returncode == 1
        _write(baseline / "template" / advanced, b"new upstream\n")
        _commit(baseline, "advance upstream")
        advanced_refusal = _run_baseline(root, baseline, "track", advanced)
        assert advanced_refusal.returncode == 1
        advanced_output = (advanced_refusal.stdout + advanced_refusal.stderr).decode(errors="replace")
        assert f"pull --force {advanced}" in advanced_output, advanced_output
        assert _load_lock(root)["files"][advanced]["status"] == "forked"


def test_v2_ignore_alias_success_refusal_and_repeat() -> None:
    rel = ".claude/tools/ignore.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": b"value = 1\n"}}
        )
        first = _run(root, "ignore", rel, "--force")
        assert first.returncode == 0, first.stderr.decode(errors="replace")
        assert _load_lock(root)["files"][rel]["status"] == "local"
        repeat = _run(root, "ignore", rel)
        _assert_no_change(repeat)
        refusal = _run(root, "ignore", ".claude/tools/unknown.py")
        assert refusal.returncode == 1
        no_relpaths = _run(root, "ignore")
        assert no_relpaths.returncode == 2, (no_relpaths.stdout + no_relpaths.stderr).decode(errors="replace")


def test_v2_check_strict_success_refusal_and_repeat() -> None:
    tracked = ".claude/tools/check.py"
    composed = ".claude/tools/composed.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path,
            {
                tracked: {"upstream": b"value = 1\n"},
                composed: {"status": "composed", "upstream": b"value = 2\n", "inputs": []},
            },
        )
        success = _run_baseline(root, baseline, "check", "--json")
        assert success.returncode == 0
        first = _run_baseline(root, baseline, "check", "--strict", "--json")
        assert first.returncode == 1
        data = _json_output(first)
        assert data["results"][tracked] == "in-sync"
        assert data["results"][composed] == "composed-drift"
        repeat = _run_baseline(root, baseline, "check", "--strict", "--json")
        assert repeat.returncode == 1
        assert repeat.stdout == first.stdout
        refusal = _run_baseline(root, baseline, "check", "--layers", "no-such-layer")
        assert refusal.returncode == 2




def test_v2_paths_filters_success_refusal_and_repeat() -> None:
    first = ".claude/tools/path_first.py"
    second = ".claude/tools/path_second.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path,
            {
                first: {
                    "upstream": b"one\n",
                    "judged": {"sha": _sha(b"one\n"), "verdict": "push", "at": "2026-09-14T00:00:00Z"},
                },
                second: {"upstream": b"two\n", "status": "local"},
            },
        )
        result = _run(root, "paths", "--status", "tracked", "--verdict", "push", "--json")
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        assert _json_output(result) == [first]
        repeat = _run(root, "paths", "--json")
        assert repeat.returncode == 0
        assert _json_output(repeat) == [first, second]
        refusal = _run(root, "paths", "--status", "watch")
        assert refusal.returncode == 2


def test_paths_unshipped_lists_every_push_row_the_baseline_lacks_whenever_judged() -> None:
    shipped = ".claude/tools/shipped_row.py"
    old_judged = ".claude/tools/old_judged.py"
    never = ".claude/tools/never_shipped.py"
    kept = ".claude/tools/kept_row.py"
    with _fixture() as path:
        root, _baseline, _r, _c = _v2_fixture(path, {
            shipped: {"upstream": b"one\n",
                      "judged": {"sha": _sha(b"one\n"), "verdict": "push", "at": "2026-09-14T00:00:00Z"}},
            old_judged: {"upstream": b"two\n", "local": b"two local\n",
                         "judged": {"sha": _sha(b"two local\n"), "verdict": "push", "at": "2020-01-01T00:00:00Z"}},
            never: {"manifest": False, "local": b"three\n", "hash": None,
                    "judged": {"sha": _sha(b"three\n"), "verdict": "push", "at": "2020-01-01T00:00:00Z"}},
            kept: {"upstream": b"four\n", "local": b"four local\n",
                   "judged": {"sha": _sha(b"four local\n"), "verdict": "keep-local", "at": "2026-09-14T00:00:00Z"}},
        })
        result = _run(root, "paths", "--verdict", "push", "--unshipped", "--json")
        assert result.returncode == 0, _out(result)
        assert _json_output(result) == sorted([shipped, old_judged, never]), _out(result)


def test_paths_unshipped_lists_only_push_rows_and_refuses_another_verdict() -> None:
    pushed = ".claude/tools/pushed_row.py"
    kept = ".claude/tools/kept_row.py"
    with _fixture() as path:
        root, _baseline, _r, _c = _v2_fixture(path, {
            pushed: {"upstream": b"one\n", "local": b"one local\n",
                     "judged": {"sha": _sha(b"one local\n"), "verdict": "push", "at": "2026-09-14T00:00:00Z"}},
            kept: {"upstream": b"four\n", "local": b"four local\n",
                   "judged": {"sha": _sha(b"four local\n"), "verdict": "keep-local", "at": "2026-09-14T00:00:00Z"}},
        })
        result = _run(root, "paths", "--unshipped", "--json")
        assert result.returncode == 0, _out(result)
        assert _json_output(result) == [pushed], _out(result)
        refusal = _run(root, "paths", "--verdict", "keep-local", "--unshipped")
        assert refusal.returncode == 2 and b"--unshipped" in refusal.stderr, _out(refusal)


def test_paths_unshipped_names_a_push_row_edited_after_its_verdict() -> None:
    moved = ".claude/tools/moved_row.py"
    with _fixture() as path:
        root, _baseline, _r, _c = _v2_fixture(path, {
            moved: {"upstream": b"one\n", "local": b"one edited again\n",
                    "judged": {"sha": _sha(b"one edited\n"), "verdict": "push", "at": "2026-09-14T00:00:00Z"}},
        })
        result = _run(root, "paths", "--verdict", "push", "--unshipped", "--json")
        assert result.returncode == 0, _out(result)
        assert _json_output(result) == [], _out(result)
        stderr = result.stderr.decode(errors="replace")
        assert "stale verdict" in stderr and moved in stderr, stderr
        assert "--carry" not in stderr, stderr


def test_forced_pull_refuses_a_dirty_path_and_a_repeat_writes_nothing() -> None:
    """`--force` takes upstream over a committed local edit, but never over an uncommitted one: the
    working copy is the owner's work, not a state the pull may resolve. A second pull is a no-op."""
    rel = ".claude/tools/existing.py"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, {rel: {"upstream": b"existing\n"}})
        _write(root / rel, b"uncommitted\n")
        dirty = _run_baseline(root, baseline, "pull", rel, "--force")
        assert dirty.returncode == 1 and "dirty path" in _out(dirty), _out(dirty)
        assert (root / rel).read_bytes() == b"uncommitted\n"
        _git(root, "checkout", "--", rel)
        _write(baseline / "template" / rel, b"newer\n")
        _commit(baseline, "upstream moves")
        taken = _run_baseline(root, baseline, "pull", rel)
        assert taken.returncode == 0 and (root / rel).read_bytes() == b"newer\n", _out(taken)
        _assert_no_change(_run_baseline(root, baseline, "pull", rel))


def test_v2_migrate_covers_every_status_mapping_source_row() -> None:
    explicit_local = [
        ".claude/skills/game_vision/SKILL.md",
        ".claude/worklog-titles.md",
        ".claude/commands/checklists/known_failure_modes.md",
        ".claude/auto-memory/MEMORY.md",
    ]
    other_watch = [
        ".claude/skills/_brainstorm_shared/common.md",
        ".claude/skills/architecture_brainstorm/SKILL.md",
        ".claude/skills/debugging/SKILL.md",
        ".claude/hooks/plan_memory_reminder.py",
        ".claude/skills/architecture_philosophy/structure_rules.md",
        ".claude/commands/structure_audit.md",
        ".claude/commands/agents/structure_audit_agents.md",
        ".claude/commands/session_end.md",
        ".claude/commands/pr_test_checklist.md",
        ".claude/commands/merge_pr.md",
        ".claude/commands/reindex_search.md",
        ".claude/skills/worklog_reference/SKILL.md",
        ".claude/rules/godot_files.md",
        ".claude/commands/sync_subsystems.md",
        ".claude/tools/extract_subagent_tools.py",
        ".claude/commands/sync_baseline.md",
    ]
    rels = {
        ".claude/tracked.py": {"status": "tracked"},
        ".claude/local.py": {"status": "local"},
        ".claude/forked.py": {"status": "forked"},
        ".claude/CLAUDE.md": {"status": "watch"},
        ".claude/settings.json": {"status": "watch"},
        ".claude/reference/memory_domains.md": {"status": "tracked"},
        **{rel: {"status": "watch"} for rel in explicit_local + other_watch},
        ".claude/missing-watch.md": {"status": "watch", "local": None},
        ".claude/CLAUDE.core.md": {"status": "tracked"},
        ".claude/settings.base.json": {"status": "tracked"},
        ".claude/settings.project.json": {"status": "tracked"},
        ".claude/reference/memory_domains.base.md": {"status": "tracked"},
        ".claude/skills/project_subsystems/adaptation.json": {"status": "tracked"},
    }
    with _fixture() as path:
        root, baseline, remote_path, _commit_sha = _v2_fixture(path, rels)
        _downgrade_to_v1(root)
        before = (root / ".claude" / "baseline.lock.json").read_bytes()
        token = "{{" + "PROJECT_NAME" + "}}"
        init_refusal = _run(
            root, "init", "--baseline-dir", str(baseline), "--repo", remote_path.as_uri(),
            "--sub", token + "=fixture", "--force",
        )
        assert init_refusal.returncode == 1
        assert (root / ".claude" / "baseline.lock.json").read_bytes() == before
        check = _run_baseline(root, baseline, "check", "--strict", "--json")
        assert check.returncode == 1
        assert _json_output(check)["results"][".claude/CLAUDE.md"] == "watch"
        assert (root / ".claude" / "baseline.lock.json").read_bytes() == before
        migrate = _run_baseline(root, baseline, "migrate")
        assert migrate.returncode == 0, migrate.stderr.decode(errors="replace")
        lock = _load_lock(root)
        assert lock["schema"] == 2 and lock["profile"] == "pure,coding,godot"
        assert lock["identity"]["abbreviations"] == []
        assert "judged" not in lock["files"][".claude/local.py"]
        assert lock["files"][".claude/forked.py"]["base"] is None
        assert lock["files"][".claude/settings.json"]["status"] == "composed"
        assert lock["files"][".claude/reference/memory_domains.md"]["status"] == "composed"
        assert lock["files"][".claude/CLAUDE.md"]["status"] == "local"
        assert "judged" not in lock["files"][".claude/missing-watch.md"]
        assert all(lock["files"][rel]["status"] == "forked" for rel in other_watch)
        assert lock["files"][".claude/CLAUDE.core.md"]["status"] == "tracked"
        repeat_before = (root / ".claude" / "baseline.lock.json").read_bytes()
        repeat = _run_baseline(root, baseline, "migrate")
        _assert_no_change(repeat)
        assert (root / ".claude" / "baseline.lock.json").read_bytes() == repeat_before
        refusal = _run_baseline(root, baseline, "migrate", "--layers", "unknown")
        assert refusal.returncode == 2


def test_v2_migrate_layer_for_rows_absent_from_manifest() -> None:
    forked_watch = ".claude/hooks/plan_memory_reminder.py"
    composed_watch = ".claude/settings.json"
    base_input = ".claude/settings.base.json"
    project_input = ".claude/settings.project.json"
    local_watch = ".claude/worklog-titles.md"
    rels = {
        forked_watch: {"status": "watch"},
        composed_watch: {"status": "watch"},
        base_input: {"status": "tracked"},
        project_input: {"status": "tracked"},
        local_watch: {"status": "watch"},
    }
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, rels, manifest=False)
        _downgrade_to_v1(root)
        migrate = _run_baseline(root, baseline, "migrate")
        assert migrate.returncode == 0, migrate.stderr.decode(errors="replace")
        lock = _load_lock(root)
        # A row absent from the manifest gets `layer: null` unless it lands
        # `local`, which gets the `project` local-row marker — never the
        # `local`-forced lookup a `forked`/`composed` row would wrongly
        # inherit from a watch row's migration-input status.
        assert lock["files"][forked_watch]["status"] == "forked"
        assert lock["files"][forked_watch]["layer"] is None
        assert lock["files"][composed_watch]["status"] == "composed"
        assert lock["files"][composed_watch]["layer"] is None
        assert lock["files"][base_input]["status"] == "tracked"
        assert lock["files"][base_input]["layer"] is None
        assert lock["files"][local_watch]["status"] == "local"
        assert lock["files"][local_watch]["layer"] == "project"


def test_v2_concurrent_classify_keeps_both_rows() -> None:
    first = ".claude/tools/concurrent_first.py"
    second = ".claude/tools/concurrent_second.py"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {first: {"upstream": b"one\n"}, second: {"upstream": b"two\n"}}
        )
        commands = [
            [sys.executable, str(ENGINE), "classify", first, "--status", "local", "--force"],
            [sys.executable, str(ENGINE), "classify", second, "--status", "local", "--force"],
        ]
        processes = [subprocess.Popen(command, cwd=root, env=_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE) for command in commands]
        results = []
        for process in processes:
            out, err = process.communicate()
            results.append((process.returncode, out, err))
        assert all(code == 0 for code, _out, _err in results), results
        lock = _load_lock(root)
        assert lock["files"][first]["status"] == "local"
        assert lock["files"][second]["status"] == "local"


def test_v2_classify_refuses_malformed_adaptation_contract() -> None:
    """Design §8: `classify` refuses naming the file (or the file and key) for each way the
    `project_subsystems` adaptation contract can be missing or malformed, and never writes the lock."""
    engine = _load_engine()
    rel = ".claude/tools/contract_classify.py"
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files={rel: b"value = 1\n"},
                             lock=_planted_lock("a" * 40, {rel: {"status": "tracked", "layer": "pure"}}))
        before_lock = (root / ".claude" / "baseline.lock.json").read_bytes()
        for label, corrupt, needle in _adaptation_contract_scenarios(root):
            _seed_project_subsystems(root)
            corrupt()
            exc = None
            with _planted_reads(engine, committed={rel: b"value = 1\n"}, source=None):
                try:
                    engine.v2_classify(root, [rel], "local", None, None, True, None)
                except engine.BaselineError as caught:
                    exc = caught
            assert exc is not None, label
            assert needle in str(exc), (label, str(exc))
            assert (root / ".claude" / "baseline.lock.json").read_bytes() == before_lock, label


def test_adaptation_contract_admits_a_bool_key_holding_a_bool() -> None:
    """A key the adaptation table types bool passes the contract holding true or false; the same key
    holding a string, or a str key holding a bool, is refused naming the key."""
    engine = _load_engine()
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), lock=_planted_lock("a" * 40, {}))
        path = root / ".claude" / "skills" / "project_subsystems" / "adaptation.json"
        for value in (True, False):
            _write_json(path, {"proof_skip_base_copies": value})
            engine.check_adaptation_contract(root)
        for data, key in (({"proof_skip_base_copies": "yes"}, "proof_skip_base_copies"),
                          ({"tests_root": True}, "tests_root")):
            _write_json(path, data)
            try:
                engine.check_adaptation_contract(root)
            except engine.BaselineError as exc:
                assert key in str(exc), str(exc)
            else:
                raise AssertionError(f"{data} passed the contract")


def test_v2_compose_refuses_malformed_adaptation_contract() -> None:
    """Design §8: `compose` exits 1 the same way, before writing any composed output --
    `.claude/settings.json` stays at its pre-run (uncomposed) bytes for every scenario."""
    settings_relpath = ".claude/settings.json"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path,
            {
                ".claude/settings.base.json": {
                    "status": "tracked",
                    "upstream": b'{"permissions": {"allow": ["A"]}, "hooks": {}}\n',
                },
                ".claude/settings.project.json": {
                    "status": "local",
                    "local": b'{"permissions": {"allow": ["B"]}, "hooks": {}}\n',
                },
                settings_relpath: {
                    "status": "composed",
                    "upstream": b"not composed yet\n",
                    "inputs": [".claude/settings.base.json", ".claude/settings.project.json"],
                },
            },
        )
        before_lock = (root / ".claude" / "baseline.lock.json").read_bytes()
        before_settings = (root / settings_relpath).read_bytes()
        for label, corrupt, needle in _adaptation_contract_scenarios(root):
            _seed_project_subsystems(root)  # reset to a valid pair before each scenario
            corrupt()
            result = _run(root, "compose")
            output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            assert result.returncode == 1, f"{label}: {output}"
            assert needle in output, f"{label}: {output}"
            assert (root / ".claude" / "baseline.lock.json").read_bytes() == before_lock, label
            assert (root / settings_relpath).read_bytes() == before_settings, label


def test_v2_compose_names_a_retired_adaptation_key_and_check_fails_on_it() -> None:
    """A key a shared reader stopped reading is named in the project's own data at the step a consumer runs
    after a pull: `compose` prints one line per retired key and still composes (exit 0); `compose --check` exits 1
    with the same lines; a clean file prints none and exits 0."""
    settings_relpath = ".claude/settings.json"
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path,
            {
                ".claude/settings.base.json": {"status": "tracked", "upstream": b'{"permissions": {}, "hooks": {}}\n'},
                ".claude/settings.project.json": {"status": "local", "local": b'{"permissions": {}, "hooks": {}}\n'},
                settings_relpath: {
                    "status": "composed",
                    "upstream": b"not composed yet\n",
                    "inputs": [".claude/settings.base.json", ".claude/settings.project.json"],
                },
            },
        )
        adaptation_path = _adaptation_json_path(root)
        _write_json(adaptation_path, {"memory_domains": [{"name": "Old", "triggers": ["x"], "paths": ["a/**"]}],
                                      "drive_commands": []})
        composed = _run(root, "compose")
        output = (composed.stdout + composed.stderr).decode("utf-8", errors="replace")
        assert composed.returncode == 0, output
        assert "memory_domains[].triggers" in output and "memory_domains[].paths" in output, output
        assert "drive_commands" in output, output
        checked = _run(root, "compose", "--check")
        output = (checked.stdout + checked.stderr).decode("utf-8", errors="replace")
        assert checked.returncode == 1 and "memory_domains[].triggers" in output and "no drift" not in output, output
        _write_json(adaptation_path, {"memory_domains": [{"name": "Old", "paths": ["a/**"]}]})
        clean = _run(root, "compose", "--check")
        output = (clean.stdout + clean.stderr).decode("utf-8", errors="replace")
        assert clean.returncode == 0 and "retired" not in output, output


def test_v2_many_concurrent_classifies_lose_no_row() -> None:
    # The pid-file mutex let a waiter delete a mutex whose creator had not yet written its pid,
    # so two processes held it and one lock write was lost (1 run in 5 on Linux with two
    # processes). Six writers over three rounds must keep every row.
    rels = [".claude/tools/stress_%d.py" % index for index in range(6)]
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {rel: {"upstream": ("u%d\n" % index).encode()} for index, rel in enumerate(rels)}
        )
        for round_index in range(3):
            status = "local" if round_index % 2 == 0 else "forked"
            processes = [
                subprocess.Popen([sys.executable, str(ENGINE), "classify", rel, "--status", status, "--force"],
                                 cwd=root, env=_env(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for rel in rels
            ]
            results = []
            for process in processes:
                out, err = process.communicate()
                results.append((process.returncode, out, err))
            assert all(code == 0 for code, _out, _err in results), results
            lock = _load_lock(root)
            lost = [rel for rel in rels if (lock["files"].get(rel) or {}).get("status") != status]
            assert not lost, "round %d lost rows: %s" % (round_index, lost)


def test_v2_check_strict_git_spawns_do_not_grow_with_rows() -> None:
    """`check --strict` reads every tracked row's content. One `git show` per row, index then HEAD,
    cost 2,300 process spawns and 35 s on a fresh 575-file bootstrap under Windows process creation,
    past the bootstrap proof's timeout under load. The spawn count must not grow with the rows."""
    engine = _load_engine()
    counts = []
    for n in (3, 12):
        with _fixture() as path:
            rows = {".claude/tools/spawn_%d.py" % i: {"upstream": b"value = %d\n" % i} for i in range(n)}
            rows.update({".claude/tests/test_spawn_%d.py" % i: {} for i in range(n)})
            root, baseline, _remote_path, _commit_sha = _v2_fixture(path, rows)
            spawned = []
            real_popen = engine.subprocess.Popen

            def counting_popen(args, *a, **k):
                if args and args[0] == "git":
                    spawned.append(tuple(args))
                return real_popen(args, *a, **k)

            engine.subprocess.Popen = counting_popen
            try:
                with contextlib.chdir(root), contextlib.redirect_stdout(io.StringIO()):
                    code = engine.main(["check", "--strict", "--baseline-dir", str(baseline)])
            finally:
                engine.subprocess.Popen = real_popen
            assert code == 0, "fixture rows should check clean, got exit %s" % code
            counts.append(len(spawned))
    assert counts[0] == counts[1], "git spawns grew with rows: 3 rows -> %d, 12 rows -> %d" % tuple(counts)


def _git_bounded(path: Path):
    """The in-process engine's git calls stop looking for a repository above `path`, as `_env` makes a child's."""
    return mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(path), "GIT_TERMINAL_PROMPT": "0"})


def test_open_source_tells_a_non_repository_from_a_missing_or_another_origin() -> None:
    """One `remote get-url` settles a baseline that has an origin; a failed answer still names its case. A path that
    is no repository is refused (a cache that is none is never replaced); no origin and another origin refuse a
    `--baseline-dir`, and a cache cloned from another origin is recloned from the lock's."""
    engine = _load_engine()
    with _fixture() as path, _git_bounded(path):
        remote, pin, _work = _baseline_one(path, "fixture.md", b"one\n")
        lock = {"baseline_repo": str(remote), "baseline_ref": "main"}
        plain = path / "plain"
        plain.mkdir()
        bare = path / "no-origin"
        _init_repo(bare)
        (path / "other").mkdir()
        other_remote = _remote(path / "other")
        other = path / "other-origin"
        _init_repo(other)
        _git(other, "remote", "add", "origin", str(other_remote))
        for baseline_dir, not_repository in ((plain, True), (bare, False), (other, False)):
            try:
                engine.ensure_baseline(lock, path, str(baseline_dir)).close()
            except engine.BaselineError as exc:
                assert isinstance(exc, engine._NotRepository) is not_repository, (baseline_dir, exc)
            else:
                raise AssertionError("opened a baseline at %s" % baseline_dir)
        root = path / "consumer"
        cache = root / engine.CACHE_CLONE
        cache.mkdir(parents=True)
        (cache / "keep").write_bytes(b"")
        try:
            engine.ensure_baseline(lock, root, None).close()
        except engine._NotRepository:
            pass
        else:
            raise AssertionError("opened a cache that is no repository")
        assert (cache / "keep").is_file(), "a cache that is no repository was replaced"
        shutil.rmtree(cache)
        _git(cache.parent, "clone", "-q", str(other_remote), cache.name)
        source = engine.ensure_baseline(lock, root, None)
        source.close()
        assert source.sha == pin, (source.sha, pin)
        origin = _git(cache, "remote", "get-url", "origin").decode().strip()
        assert Path(origin).resolve() == remote.resolve(), origin


def test_a_source_starts_its_reader_at_its_first_read_and_reads_its_pin_after_the_cache_moves() -> None:
    """A source opened and closed unread spawns no object reader (publish's pin reads nothing through it). One read
    after a later fetch moved the cache's refs answers at its pin: its reader names the pinned commit, never a ref."""
    engine = _load_engine()
    rel = "fixture.md"
    with _fixture() as path, _git_bounded(path):
        remote, pin, work = _baseline_one(path, rel, b"one\n")
        lock = {"baseline_repo": str(remote), "baseline_ref": "main"}
        root = path / "consumer"
        (root / ".claude").mkdir(parents=True)
        readers = []
        real_popen = engine.subprocess.Popen

        def counting_popen(args, *a, **k):
            if "cat-file" in args and "--batch" in args:
                readers.append(tuple(args))
            return real_popen(args, *a, **k)

        engine.subprocess.Popen = counting_popen
        try:
            engine.ensure_baseline(lock, root, None).close()
            assert readers == [], readers
            source = engine.ensure_baseline(lock, root, None)
            try:
                _write(work / "template" / rel, b"two\n")
                _commit(work, "second")
                _git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
                _git(source.path, "fetch", "-q", "origin", "main")
                assert source.sha == pin and source.read(rel) == b"one\n", source.read(rel)
            finally:
                source.close()
        finally:
            engine.subprocess.Popen = real_popen
        assert len(readers) == 1, readers


def test_classify_reads_its_rows_once_under_the_lock() -> None:
    """classify reads its rows once, under the lock mutex. A row a writer deletes and commits away while classify
    waits for the lock is the gone row classify then finds: a `local` classify declines it as a path only upstream
    carries. A second read before the lock had found it present and refused the row it later could not read."""
    rel = ".claude/commands/vanishing.md"
    engine = _load_engine()
    with _fixture() as path, _git_bounded(path):
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"upstream\n"}})
        real = engine.mutate_lock

        def writer_first(*args, **kwargs):
            _git(root, "rm", "-q", rel)
            _git(root, "commit", "-q", "-m", "a peer removes the row")
            return real(*args, **kwargs)

        engine.mutate_lock = writer_first
        try:
            with contextlib.chdir(root), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                code = engine.main(["classify", rel, "--status", "local", "--baseline-dir", str(baseline)])
        finally:
            engine.mutate_lock = real
        assert code == 0, err.getvalue()
        entry = _load_lock(root)["files"][rel]
        assert entry["status"] == "local" and entry.get("absent") is True, entry


def test_judge_scans_the_bytes_whose_sha_it_records() -> None:
    """A judge call reads each row once. A writer that restages a row mid-call cannot make the identity scan read
    other bytes than the ones whose sha the verdict records: with two reads a clean restage hid a planted hit and
    the push verdict recorded the sha of the leaking bytes."""
    rel = ".claude/commands/restaged.md"
    subsystem_id = "brew" + "Cauldron"
    engine = _load_engine()
    with _fixture() as path, _git_bounded(path):
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"clean\n"}})
        skill_md = "# project_subsystems\n\n```yaml\nsubsystems:\n  - id: " + subsystem_id + "\n    paths: []\n```\n"
        _write(root / ".claude" / "skills" / "project_subsystems" / "SKILL.md", skill_md.encode())
        _write(root / rel, ("The " + subsystem_id + " owns this file.\n").encode())
        _git(root, "add", "-A")
        real = engine._git_contents

        def restaging(at, relpaths):
            found = real(at, relpaths)
            _write(root / rel, b"clean now\n")
            _git(root, "add", "-A")
            return found

        engine._git_contents = restaging
        try:
            with contextlib.chdir(root), contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                code = engine.main(["judge", rel, "--verdict", "push", "--baseline-dir", str(baseline)])
        finally:
            engine._git_contents = real
        assert code == 1 and "--accept-hit" in err.getvalue(), (code, out.getvalue(), err.getvalue())
        assert "judged" not in _load_lock(root)["files"][rel], _load_lock(root)["files"][rel]


# v1 `check --json` from engine 008b8c3, recorded on `_golden_fixture` with its baseline commit
# replaced by GOLDEN_COMMIT, so neither a shallow CI checkout nor a consumer copy needs baseline history.
V1_CHECK_GOLDEN = Path(__file__).resolve().parent / "fixtures" / "v1_check_golden.json"
GOLDEN_COMMIT = "<baseline_commit>"


def _golden_fixture(path: Path) -> tuple[Path, Path, str]:
    """A v1 lock of 265 rows (tracked, local, forked, watch) over a pushed fixture baseline."""
    remote = _remote(path)
    baseline = path / "baseline"
    _init_repo(baseline)
    rows = {}
    counts = (("tracked", 100), ("local", 100), ("forked", 40), ("watch", 25))
    for status, count in counts:
        for index in range(count):
            rel = ".claude/tools/golden_%s_%03d.py" % (status, index)
            content = (status + " %03d\n" % index).encode()
            _write(baseline / "template" / rel, content)
            rows[rel] = {"status": status, "hash": _sha(content) if status == "tracked" else "stale", "layer": "pure"}
    baseline_commit = _commit(baseline, "golden baseline")
    _push(baseline, remote)
    root = path / "consumer"
    _init_repo(root)
    for rel in rows:
        index = int(rel.rsplit("_", 1)[1][:3])
        status = rel.rsplit("_", 2)[1]
        _write(root / rel, ("%s %03d\n" % (status, index)).encode())
    # Reuse exact bytes for tracked rows; non-tracked rows are opaque to v1 check.
    for rel, entry in rows.items():
        if entry["status"] == "tracked":
            _write(root / rel, ("tracked %03d\n" % int(rel.rsplit("_", 1)[1][:3])).encode())
    lock = {
        "baseline_repo": str(remote).replace("\\\\", "/"),
        "baseline_ref": "main",
        "synced_commit": baseline_commit,
        "profile": "pure,coding,godot",
        "substitutions": {},
        "files": rows,
    }
    _write_json(root / ".claude" / "baseline.lock.json", lock)
    _commit(root, "golden consumer")
    return root, baseline, baseline_commit


def test_v1_check_json_golden_is_read_only() -> None:
    golden = V1_CHECK_GOLDEN.read_text(encoding="utf-8")
    with _fixture() as path:
        root, baseline, baseline_commit = _golden_fixture(path)
        lock_path = root / ".claude" / "baseline.lock.json"
        before = lock_path.read_bytes()
        current = _run_baseline(root, baseline, "check", "--json")
        assert current.returncode == 0, current.stderr.decode(errors="replace")
        assert _json_output(current) == json.loads(golden.replace(GOLDEN_COMMIT, baseline_commit))
        assert lock_path.read_bytes() == before


def test_v2_pull_keeps_placeholder_ok_files_verbatim() -> None:
    # A file that names the substitution tokens (the engine itself) arrives byte-for-byte: forward
    # substitution rewrote a pulled engine's PROJECT_ROOT lookups into the consumer's own path.
    # A file that uses a token as a value is still substituted.
    root_token = "{{" + "PROJECT_ROOT" + "}}"
    name_token = "{{" + "PROJECT_NAME" + "}}"
    engine = ".claude/tools/baseline_sync.py"
    user = ".claude/hooks/uses_root.py"
    literal = ('if "%s" in subs:\n    name = "%s"\n' % (root_token, name_token)).encode()
    uses = ('REPO = r"%s"\nNAME = "%s"\n' % (root_token, name_token)).encode()
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, {
            engine: {"upstream": literal, "local": b"old engine\n", "hash": _sha(b"old engine\n")},
            user: {"upstream": uses, "local": b"old user\n", "hash": _sha(b"old user\n")},
        })
        lock = _load_lock(root)
        lock["substitutions"] = {root_token: "", name_token: "Game"}
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "consumer substitutions")
        pulled = _run_baseline(root, baseline, "pull", engine, user)
        assert pulled.returncode == 0, pulled.stderr.decode(errors="replace")
        assert (root / engine).read_bytes() == literal, (root / engine).read_bytes()
        used = (root / user).read_bytes()
        assert root_token.encode() not in used and b'NAME = "Game"' in used, used
        check = _run_baseline(root, baseline, "check", "--json")
        assert check.returncode == 0, check.stderr.decode(errors="replace")
        results = _json_output(check)["results"]
        assert results[engine] == "in-sync" and results[user] == "in-sync", results


def test_unimported_layer_files_names_each_overlay_claude_md_never_loads() -> None:
    engine = _load_engine()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".claude").mkdir()
        for name in ("CLAUDE.core.md", "CLAUDE.coding.md", "CLAUDE.godot.md"):
            (root / ".claude" / name).write_text("## x\n", encoding="utf-8")
        claude = root / ".claude" / "CLAUDE.md"
        claude.write_text("@CLAUDE.core.md\n\n# Project\n", encoding="utf-8")
        assert engine.unimported_layer_files(root) == [".claude/CLAUDE.coding.md", ".claude/CLAUDE.godot.md"]
        claude.write_text("@CLAUDE.core.md\n@CLAUDE.coding.md\n@CLAUDE.godot.md\n", encoding="utf-8")
        assert engine.unimported_layer_files(root) == []
        (root / ".claude" / "CLAUDE.godot.md").unlink()
        claude.write_text("@CLAUDE.core.md\n@CLAUDE.coding.md\n", encoding="utf-8")
        assert engine.unimported_layer_files(root) == []


def test_placeholder_ok_files_skip_both_substitution_directions() -> None:
    engine = _load_engine()
    name_token = "{{" + "PROJECT_NAME" + "}}"
    subs = {name_token: "Game"}
    assert engine.forward_for(".claude/tools/baseline_sync.py", name_token, subs) == name_token
    assert engine.forward_for(".claude/hooks/other.py", name_token, subs) == "Game"
    assert engine.reverse_for(".claude/tools/baseline_sync.py", 'label = "Game"\n', subs) == 'label = "Game"\n'
    assert engine.reverse_for(".claude/hooks/other.py", 'label = "Game"\n', subs) == 'label = "%s"\n' % name_token


def _slashed(path: Path) -> str:
    return str(path).replace("\\", "/")


def _worktree_roots(root: Path) -> list[str]:
    """Every checkout root git reports for `root`'s repository, in git's own spelling."""
    text = _git(root, "worktree", "list", "--porcelain").decode("utf-8", errors="replace")
    return [line[len("worktree "):].strip().replace("\\", "/")
            for line in text.splitlines() if line.startswith("worktree ")]


def _linked_checkout_fixture(path: Path, rel: str, *, judged_push: bool = False):
    """A consumer whose one row was pulled in a linked worktree, so the committed copy holds that
    worktree's root. Returns (main, sibling, baseline, token, upstream, local)."""
    token = "{{" + "PROJECT_ROOT" + "}}"
    sibling = path / "consumer-sibling"
    upstream = ("ROOT = %s/data\n" % token).encode("utf-8")
    root, baseline, _remote_path, _commit_sha = _v2_fixture(
        path, {rel: {"upstream": upstream, "local": b"ROOT = unset\n"}},
        substitutions={token: ""},
    )
    _git(root, "worktree", "add", "-q", "-b", "sibling", str(sibling))
    sibling_root = next(one for one in _worktree_roots(root) if one != _slashed(root.resolve()))
    local = ("ROOT = %s/data\n" % sibling_root).encode("utf-8")
    _write(root / rel, local)
    if judged_push:
        lock = _load_lock(root)
        lock["files"][rel]["judged"] = {"sha": _sha(local), "verdict": "push"}
        _write_json(root / ".claude" / "baseline.lock.json", lock)
    _commit(root, "row pulled in the sibling checkout")
    _git(sibling, "reset", "--hard", "main")
    return root, sibling, baseline, token, upstream, local


def test_substitution_maps_every_checkout_root_and_leaves_a_foreign_path_alone() -> None:
    """A row pulled in a linked worktree holds that checkout's root. Reverse substitution maps every
    checkout root to the placeholder, so any checkout reads it; forward substitution renders the
    running checkout's own root; a directory that is no checkout of this repository stays as it is."""
    engine = _load_engine()
    rel = ".claude/tools/sibling_root_row.py"
    with _fixture() as path:
        root, sibling, _baseline, _token, upstream, sibling_text = _linked_checkout_fixture(path, rel)
        from_main = engine.load_lock(root.resolve())["substitutions"]
        from_sibling = engine.load_lock(sibling.resolve())["substitutions"]
        main_text = "ROOT = %s/data\n" % _slashed(root.resolve())
        assert engine.forward_for(rel, upstream.decode(), from_main) == main_text
        assert engine.forward_for(rel, upstream.decode(), from_sibling) == sibling_text.decode()
        assert engine.reverse_for(rel, sibling_text.decode(), from_main) == upstream.decode()
        assert engine.reverse_for(rel, sibling_text.decode(), from_sibling) == upstream.decode()
        foreign = "ROOT = C:/Users/stranger/data\n"
        assert engine.reverse_for(rel, foreign, from_main) == foreign
        main_root = _slashed(root.resolve())
        quoted = 'ROOT = "%s"\n' % main_root
        assert engine.reverse_for(rel, quoted, from_main) == 'ROOT = "%s"\n' % _token
        assert engine.reverse_for(rel, "under %s.\n" % main_root, from_main) == "under %s.\n" % _token
        for twin in ("--twin", ".old", "-backup"):  # a directory that only begins with a checkout root
            near = "ROOT = %s%s/data\n" % (main_root, twin)
            assert engine.reverse_for(rel, near, from_main) == near, twin
            assert engine.render_local(rel, near, from_sibling) == near, twin
        unrendered = "ROOT = %s/data\n" % _token  # a forward substitution that never ran
        assert engine.render_local(rel, unrendered, from_main) == unrendered
        assert engine.render_local(rel, sibling_text.decode(), from_main) == main_text
        vault = "{{" + "VAULT" + "}}"
        for value, sep in (("C:/vault", "/"), ("C:\\vault", "\\")):
            assert engine.reverse_for(rel, "V = %s2%sx\n" % (value, sep), {vault: value}) == "V = %s2%sx\n" % (value, sep)
            assert engine.reverse_for(rel, "V = %s%sx\n" % (value, sep), {vault: value}) == "V = %s%sx\n" % (vault, sep)


def test_diff_reads_a_row_pulled_in_a_linked_worktree_clean_in_both_checkouts() -> None:
    """The same committed row read from the main checkout and from the worktree that rendered it:
    neither shows a diff, because both roots render to the same placeholder."""
    rel = ".claude/tools/sibling_root_row.py"
    with _fixture() as path:
        root, sibling, baseline, _token, _upstream, _local = _linked_checkout_fixture(path, rel)
        for checkout in (root, sibling):
            result = _run_baseline(checkout, baseline, "diff", rel)
            assert result.returncode == 0, _out(result)
            assert _out(result).strip() == "", _out(result)


def test_pull_leaves_a_row_that_differs_only_by_checkout_root_untouched_in_both_checkouts() -> None:
    """A row committed from a sibling checkout reads in sync in every checkout, so a bare pull in either
    plans nothing for it and its bytes (and so its content and judged shas) stay as committed."""
    rel = ".claude/tools/sibling_root_row.py"
    with _fixture() as path:
        root, sibling, baseline, _token, _upstream, _local = _linked_checkout_fixture(path, rel)
        for checkout in (root, sibling):
            before = (checkout / rel).read_bytes()
            pulled = _run_baseline(checkout, baseline, "pull")
            assert pulled.returncode == 0, _out(pulled)
            assert (checkout / rel).read_bytes() == before, (checkout, before, (checkout / rel).read_bytes())
            checked = _run_baseline(checkout, baseline, "check", "--json")
            assert json.loads(checked.stdout.decode("utf-8"))["results"].get(rel) == "in-sync", _out(checked)


def test_publish_materializes_a_sibling_root_and_settles_so_paths_no_longer_lists_it() -> None:
    """The publish scrub writes the baseline form from a copy that holds a sibling checkout's root,
    and step 7 settles the row: `paths --verdict push --unshipped` stops listing a shipped verdict."""
    publish = _load_publish()
    engine = _load_engine()
    rel = ".claude/tools/sibling_root_row.py"
    with _fixture() as path:
        root, _sibling, baseline, _token, upstream, local = _linked_checkout_fixture(
            path, rel, judged_push=True)
        tree = path / "publish-tree"
        _init_repo(tree)
        dest = "template/" + rel
        _write(tree / dest, local)
        records = [{"relpath": rel, "dest_path": dest, "kind": "lock", "op": "M"}]
        lock = engine.load_lock(root.resolve())
        publish._scrub(tree, records, lock, [], publish.baseline_identity.build_profile())
        assert (tree / dest).read_bytes() == upstream, (tree / dest).read_bytes()
        baseline_sha = _git(baseline, "rev-parse", "HEAD").decode().strip()
        publish._update_lock(root, records, baseline, baseline_sha, {"kind": "worktree"})
        listed = _run(root, "paths", "--verdict", "push", "--unshipped", "--json")
        assert listed.returncode == 0, _out(listed)
        assert _json_output(listed) == [], _out(listed)


def test_sub_adds_a_substitution_to_an_existing_lock() -> None:
    """`sub PLACEHOLDER=VALUE` updates only `substitutions`, leaving every judged row intact."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "consumer"
        (root / ".claude").mkdir(parents=True)
        lock = {
            "schema": 2,
            "baseline_repo": "https://example.invalid/baseline.git",
            "baseline_ref": "main",
            "synced_commit": "0" * 40,
            "profile": "pure",
            "substitutions": {PROJECT_PLACEHOLDER: "Consumer"},
            "files": {".claude/tools/kept.py": {"status": "tracked", "layer": "pure",
                                                 "hash": "a" * 64}},
        }
        _write(root / ".claude" / "baseline.lock.json",
               (json.dumps(lock, indent=2) + "\n").encode())

        result = _run(root, "sub", "--sub", "GenericWidget=FixtureWidget")
        assert result.returncode == 0, result.stdout + result.stderr

        after = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert after["substitutions"]["GenericWidget"] == "FixtureWidget", after["substitutions"]
        assert after["substitutions"][PROJECT_PLACEHOLDER] == "Consumer", "existing pair lost"
        assert list(after["files"]) == [".claude/tools/kept.py"], "rows must be untouched"
        assert after["files"][".claude/tools/kept.py"]["hash"] == "a" * 64, "row detail must survive"

        bad = _run(root, "sub", "--sub", "NO_EQUALS_SIGN")
        assert bad.returncode != 0, "a malformed PLACEHOLDER=VALUE must fail"


def test_sub_unset_removes_a_substitution() -> None:
    """`sub --unset PLACEHOLDER` drops a pair. A pair set by mistake corrupts every later pull,
    so removing one has to be a supported operation, not a hand edit of the lock."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "consumer"
        (root / ".claude").mkdir(parents=True)
        lock = {
            "schema": 2,
            "baseline_repo": "https://example.invalid/baseline.git",
            "baseline_ref": "main",
            "synced_commit": "0" * 40,
            "profile": "pure",
            "substitutions": {PROJECT_PLACEHOLDER: "Consumer", "Doomed": "RealName"},
            "files": {".claude/tools/kept.py": {"status": "tracked", "layer": "pure",
                                                 "hash": "a" * 64}},
        }
        _write(root / ".claude" / "baseline.lock.json",
               (json.dumps(lock, indent=2) + "\n").encode())

        result = _run(root, "sub", "--unset", "Doomed")
        assert result.returncode == 0, result.stdout + result.stderr
        after = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert "Doomed" not in after["substitutions"], after["substitutions"]
        assert after["substitutions"][PROJECT_PLACEHOLDER] == "Consumer", "other pairs must survive"
        assert list(after["files"]) == [".claude/tools/kept.py"], "rows must be untouched"

        missing = _run(root, "sub", "--unset", "NeverPresent")
        assert missing.returncode != 0, "unsetting an absent placeholder must fail loudly"


def test_env_strips_every_git_local_env_var() -> None:
    planted = {"GIT_CONFIG_PARAMETERS": "'core.bare=true'", "GIT_COMMON_DIR": "/elsewhere", "GIT_INDEX_FILE": "x"}
    saved = {k: os.environ.get(k) for k in planted}
    os.environ.update(planted)
    try:
        leaked = sorted(set(planted) & set(_env(Path(tempfile.gettempdir()))))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert not leaked, "scratch-repo env kept %s" % leaked


def test_never_ship_command_sets_the_policy_and_drops_local_rows_under_it() -> None:
    """X2 D2 (U1a, U1b): `never-ship PREFIX...` writes the lock's `never_ship` list through the
    lock writer. It drops every non-absent `local` row under a prefix (a `local` row there records
    no decision). A shipped row under the prefix, an absent row, and a `local` row outside it keep
    their rows."""
    shipped_in = ".claude/auto-memory/shipped.md"
    policy = {
        ".claude/auto-memory/note.md": {"status": "local"},
        ".claude/auto-memory/old_marker.md": {"status": "local", "layer": "project"},
        ".claude/auto-memory/gone.md": {"status": "local", "absent": True},
        ".claude/tools/kept.py": {"status": "local"},
    }
    with _fixture() as path:
        root, _baseline, _remote_path, _commit_sha = _v2_fixture(path, {shipped_in: {"upstream": b"x\n"}})
        lock = _load_lock(root)
        lock["files"].update(policy)
        _write_json(root / ".claude" / "baseline.lock.json", lock)

        result = _run(root, "never-ship", ".claude/auto-memory/", ".claude/scripts/benchmark_campaign/")
        assert result.returncode == 0, result.stdout + result.stderr

        after = _load_lock(root)
        assert after["never_ship"] == [".claude/auto-memory/", ".claude/scripts/benchmark_campaign/"], after.get("never_ship")
        assert "files" in after and shipped_in in after["files"], after["files"].keys()
        assert ".claude/auto-memory/note.md" not in after["files"], after["files"].keys()
        assert ".claude/auto-memory/old_marker.md" not in after["files"], after["files"].keys()
        assert ".claude/auto-memory/gone.md" in after["files"], after["files"].keys()
        assert ".claude/tools/kept.py" in after["files"], after["files"].keys()
        assert str(root).replace("\\", "/") not in (root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8")


def test_migrate_lock_drops_local_rows_under_never_ship_on_load() -> None:
    """X2 D2/D3 (U1b): a lock whose `never_ship` is already set migrates on load: the non-absent
    `local` rows under the prefix go, a shipped row under it stays, and a `local` row outside it
    stays. A lock without `never_ship` drops nothing."""
    policy = ".claude/auto-memory/note.md"
    shipped = ".claude/auto-memory/shipped.md"
    outside = ".claude/tools/kept.py"
    with _fixture() as path:
        remote, _commit_sha, work = _baseline_one(path, shipped, b"x = 1\n")
        pin = _branch_sha(work)
        root = path / "root"
        _write(root / policy, b"note\n")
        engine = _load_engine()
        rows = {
            policy: {"status": "local"},
            shipped: {"status": "tracked", "layer": "pure"},
            outside: {"status": "local"},
        }
        for never_ship, expect_policy_kept in (([".claude/auto-memory/"], False), ([], True)):
            lock = {"schema": 2, "synced_commit": pin, "substitutions": {},
                    "files": {key: dict(value) for key, value in rows.items()}}
            if never_ship:
                lock["never_ship"] = never_ship
            source = engine.BaselineSource(work, pin, engine._BatchReader(work, pin))
            try:
                engine.migrate_lock(lock, source, root)
            finally:
                source.close()
            assert (policy in lock["files"]) is expect_policy_kept, sorted(lock["files"])
            assert shipped in lock["files"] and outside in lock["files"], sorted(lock["files"])


def _out(result: subprocess.CompletedProcess[bytes]) -> str:
    return (result.stdout + result.stderr).decode("utf-8", errors="replace")


_STUB_HARNESS = """import sys, pathlib
paths = pathlib.Path(sys.argv[2][1:]).read_text(encoding='utf-8').splitlines()
pathlib.Path(__file__).with_name('seen.txt').write_text(' '.join(paths))
red = [p for p in paths if p.endswith('red.py')]
for p in red:
    print('harness_tests: unstamped %s: blocked by test_red_proof.py' % p)
sys.exit(1 if red else 0)
"""


def test_pull_runs_for_on_what_it_wrote_and_fails_on_red() -> None:
    red, green = ".claude/tools/red.py", ".claude/tools/green.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            red: {"row": False, "local": None, "upstream": b"x = 1\n"},
            green: {"row": False, "local": None, "upstream": b"y = 1\n"},
        })
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        ok = _run_baseline(root, baseline, "pull", green)
        assert ok.returncode == 0, _out(ok)
        assert green in (root / ".claude/scripts/seen.txt").read_text()
        bad = _run_baseline(root, baseline, "pull", red)
        assert bad.returncode == 1, _out(bad)
        assert "test_red_proof.py" in _out(bad) and "rerun: python3 .claude/tools/baseline_sync.py pull" in _out(bad), _out(bad)
        assert (root / red).read_bytes() == b"x = 1\n"


def _pull_proof_guard():
    spec = importlib.util.spec_from_file_location("pull_proof_under_test", ENGINE.parents[1] / "hooks" / "_pull_proof.py")
    assert spec and spec.loader, "hooks/_pull_proof.py could not be loaded"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_STUB_PASS = "import sys\nsys.exit(0)\n"


def test_pull_records_each_proof_result_and_the_commit_guard_holds_a_red_one() -> None:
    red, green = ".claude/tools/red.py", ".claude/tools/green.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            red: {"row": False, "local": None, "upstream": b"x = 1\n"},
            green: {"row": False, "local": None, "upstream": b"y = 1\n"},
        })
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        ok = _run_baseline(root, baseline, "pull", green)
        assert ok.returncode == 0, _out(ok)
        bad = _run_baseline(root, baseline, "pull", red)
        assert bad.returncode == 1, _out(bad)
        record = root / ".claude" / "logs" / "baseline_pull_proof.json"
        assert record.is_file(), "the pull wrote no proof record for the commit guard"
        results = {p: e["result"] for p, e in json.loads(record.read_text(encoding="utf-8"))["paths"].items()}
        assert results == {green: "green", red: "red"}, results
        guard = _pull_proof_guard()
        assert guard.blocked(str(root), [red, green]) == [red], "a red pulled path must block its commit"
        # The runner now passes, so a bare pull reruns the unresolved proof and the guard releases it.
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_PASS.encode())
        rerun = _run_baseline(root, baseline, "pull")
        assert rerun.returncode == 0, _out(rerun)
        assert guard.blocked(str(root), [red, green]) == [], "a green rerun must release the commit"


def test_a_red_pull_stays_in_the_journal_that_check_and_the_next_pull_read() -> None:
    """The proof record is the pull's journal: it names the pin each path came from, `check --strict` lists a path
    still red or pending and uncommitted, and the next pull names it before it reruns the proof. A commit or a
    green rerun leaves the journal."""
    red, green = ".claude/tools/red.py", ".claude/tools/green.py"
    with _fixture() as path:
        root, baseline, _r, pin = _v2_fixture(path, {
            red: {"row": False, "local": None, "upstream": b"x = 1\n"},
            green: {"row": False, "local": None, "upstream": b"y = 1\n"},
        })
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        _commit(root, "stub runner")
        bad = _run_baseline(root, baseline, "pull", red, green)
        assert bad.returncode == 1, _out(bad)
        record = json.loads((root / ".claude" / "logs" / "baseline_pull_proof.json").read_text(encoding="utf-8"))
        entry = record["paths"][red]
        assert entry["result"] == "red" and entry["pin"] == pin and entry["at"], entry
        strict = _run_baseline(root, baseline, "check", "--strict")
        out = _out(strict)
        assert strict.returncode == 1 and "unresolved-pull" in out and red in out, out
        assert "rerun: python3 .claude/tools/baseline_sync.py pull" in out, out
        assert green not in out.split("unresolved-pull", 1)[1], out
        again = _run_baseline(root, baseline, "pull")
        assert "earlier pull" in _out(again) and red in _out(again).split("earlier pull", 1)[1], _out(again)
        _commit(root, "adopt the pulled rows")
        committed = _run_baseline(root, baseline, "check", "--strict")
        assert "unresolved-pull" not in _out(committed), _out(committed)
        _write(root / red, b"x = 2\n")
        edited = _run_baseline(root, baseline, "check")
        assert "unresolved-pull" not in _out(edited), "an edit after the pull is not the pulled tree: " + _out(edited)


def test_unreadable_record_recovery_proves_every_uncommitted_pulled_path() -> None:
    """The deny's next step (`pull`) over an unreadable record keeps the record aside and proves every uncommitted
    lock path again, so a path an earlier pull wrote and this pull does not write stays blocked while red."""
    red, green = ".claude/tools/red.py", ".claude/tools/green.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            red: {"row": False, "local": None, "upstream": b"x = 1\n"},
            green: {"row": False, "local": None, "upstream": b"y = 1\n"},
        })
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        _commit(root, "stub runner")
        assert _run_baseline(root, baseline, "pull", red, green).returncode == 1
        record = root / ".claude" / "logs" / "baseline_pull_proof.json"
        record.write_text("{not json", encoding="utf-8")
        recovery = _run_baseline(root, baseline, "pull")
        out = _out(recovery)
        assert "unreadable" in out, out
        kept = [p for p in record.parent.glob("baseline_pull_proof.json.unreadable-*")]
        assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json", kept
        guard = _pull_proof_guard()
        assert guard.blocked(str(root), [red, green]) == [red], "the red path must stay blocked after recovery"
        results = {p: e["result"] for p, e in json.loads(record.read_text(encoding="utf-8"))["paths"].items()}
        assert results.get(green) == "green" and results.get(red) == "red", results


def test_pull_proves_a_path_it_retires_like_one_it_writes() -> None:
    """A deleted tool's proofs (an importer, a runner by path) stay red unseen unless the pull proves the deletion:
    the retired path goes to the runner, the journal keeps its result, and a rerun releases it."""
    green, red = ".claude/tools/retired_ok.py", ".claude/tools/retired_red.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {green: {"upstream": b"old\n"}, red: {"upstream": b"old\n"}})
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        _commit(root, "stub runner")
        for gone in (green, red):
            (baseline / "template" / gone).unlink()
        _write_json(baseline / "baseline.manifest.json", {"version": 2, "files": []})
        _commit(baseline, "upstream deletes both tools and their rows")
        bad = _run_baseline(root, baseline, "pull")
        assert not (root / green).exists() and not (root / red).exists(), _out(bad)
        seen = (root / ".claude/scripts/seen.txt").read_text().split()
        assert {green, red} <= set(seen), (seen, _out(bad))
        assert bad.returncode == 1 and "retired_red" in _out(bad), _out(bad)
        record = root / ".claude" / "logs" / "baseline_pull_proof.json"
        results = {p: e["result"] for p, e in json.loads(record.read_text(encoding="utf-8"))["paths"].items()}
        assert results == {green: "green", red: "red"}, results
        guard = _pull_proof_guard()
        assert guard.blocked(str(root), [green, red]) == [red], "a red retired path blocks its commit like a written one"
        assert guard.open_paths(str(root)) == [red], "the uncommitted deletion stays in the journal while red"
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_PASS.encode())
        rerun = _run_baseline(root, baseline, "pull")
        assert rerun.returncode == 0 and red in (root / ".claude/scripts/seen.txt").read_text(), _out(rerun)
        assert guard.blocked(str(root), [green, red]) == [], "a green rerun releases the retired path"


def test_a_committed_deletion_leaves_the_pull_journal() -> None:
    """A red or pending row for a deleted path is open while the deletion is uncommitted (unstaged or staged) and
    leaves the journal once it is committed: an absent path is never `untracked`, so it cannot stay on that account."""
    rel = ".claude/tools/gone.py"
    with _fixture() as path:
        _init_repo(path)
        _write(path / rel, b"x = 1\n")
        _commit(path, "add")
        guard = _pull_proof_guard()
        (path / rel).unlink()
        guard.write(str(path), {rel: "red"})
        assert guard.open_paths(str(path)) == [rel], "an unstaged deletion is uncommitted"
        _git(path, "rm", "-q", "--cached", rel)
        assert guard.open_paths(str(path)) == [rel], "a staged deletion is uncommitted"
        _git(path, "commit", "-q", "-m", "delete")
        assert guard.blocked(str(path), [rel]) == [rel], "the record still blocks until a proof passes"
        assert guard.open_paths(str(path)) == [], "a committed deletion leaves the journal"


def test_pull_that_wrote_nothing_runs_no_proof() -> None:
    rel = ".claude/tools/same.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"v = 1\n"}})
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        _assert_no_change(_run_baseline(root, baseline, "pull"))
        assert not (root / ".claude/scripts/seen.txt").exists()


def test_pull_reports_an_unrowed_clash_and_force_takes_it() -> None:
    """A bare pull leaves a differing local file with no lock row and reports it, beside the row it
    adopts; a named pull refuses that file, and `--force` takes upstream."""
    clash, fresh = ".claude/tools/clash.py", ".claude/tools/fresh.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            clash: {"row": False, "local": b"mine\n", "upstream": b"theirs\n"},
            fresh: {"row": False, "local": None, "upstream": b"fresh\n"},
        })
        bare = _run_baseline(root, baseline, "pull")
        assert bare.returncode == 0, _out(bare)
        out = _out(bare)
        assert "skipped (local file differs, no lock row): " + clash in out, out
        assert (root / clash).read_bytes() == b"mine\n" and clash not in _load_lock(root)["files"]
        assert (root / fresh).read_bytes() == b"fresh\n"
        _commit(root, "the bare pull")
        refusal = _run_baseline(root, baseline, "pull", clash)
        assert refusal.returncode == 1 and "--force" in _out(refusal), _out(refusal)
        assert (root / clash).read_bytes() == b"mine\n"
        forced = _run_baseline(root, baseline, "pull", clash, "--force")
        assert forced.returncode == 0, _out(forced)
        assert (root / clash).read_bytes() == b"theirs\n"


def test_pull_reports_a_local_caller_of_a_removed_module_attribute() -> None:
    mod = ".claude/tools/api.py"
    by_attr = ".claude/tools/caller.py"
    by_name = ".claude/hooks/caller_hook.py"
    guarded = ".claude/scripts/caller_guarded.py"
    stale = b"import api\napi.gone()\n"
    stale_name = b"from api import gone\n"
    guarded_stale = b"try:\n    import api\nexcept ImportError:\n    api = None\napi.gone()\n"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            mod: {"upstream": b"def gone():\n    return 1\n"},
            by_attr: {"status": "local", "local": stale, "upstream": stale},
            by_name: {"status": "local", "local": stale_name, "upstream": stale_name},
            guarded: {"status": "local", "local": guarded_stale, "upstream": guarded_stale},
        })
        _write(baseline / "template" / mod, b"def kept():\n    return 1\n")
        _commit(baseline, "remove gone")
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 1, _out(pull)
        out = _out(pull)
        assert f"{by_attr}:2 reads api.gone" in out, out
        assert f"{by_name}:1 reads api.gone" in out, out
        assert f"{guarded}:5 reads api.gone" in out, out
        assert (root / by_attr).read_bytes() == stale, "scan must never rewrite local code"


def test_pull_silent_when_the_pulled_copy_still_defines_the_name() -> None:
    mod = ".claude/tools/api.py"
    caller = ".claude/tools/caller.py"
    stale = b"import api\napi.gone()\n"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            mod: {"upstream": b"def gone():\n    return 1\n"},
            caller: {"status": "local", "local": stale, "upstream": stale},
        })
        _write(baseline / "template" / mod, b"def gone():\n    return 2\ndef added():\n    return 3\n")
        _commit(baseline, "keep gone")
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert "local reference" not in _out(pull), _out(pull)


def test_pull_silent_when_no_local_file_reads_the_removed_name() -> None:
    mod = ".claude/tools/api.py"
    caller = ".claude/tools/caller.py"
    reads_other = b"import api\napi.kept()\n"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            mod: {"upstream": b"def gone():\n    return 1\n"},
            caller: {"status": "local", "local": reads_other, "upstream": reads_other},
        })
        _write(baseline / "template" / mod, b"def kept():\n    return 1\n")
        _commit(baseline, "remove gone")
        _write(root / ".claude" / "scripts" / "harness_tests.py", _STUB_HARNESS.encode())
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert "local reference" not in _out(pull), _out(pull)


def test_migrate_core_row_absent_until_pulled() -> None:
    core = ".claude/CLAUDE.core.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            ".claude/tools/a.py": {},
            core: {"row": False, "local": None, "upstream": b"core doctrine\n"},
        })
        _downgrade_to_v1(root)
        _commit(root, "v1")
        migrate = _run_baseline(root, baseline, "migrate")
        assert migrate.returncode == 0, _out(migrate)
        assert core not in _load_lock(root)["files"]
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        check = _run_baseline(root, baseline, "check", "--json")
        assert _json_output(check)["results"][core] == "in-sync"


_REGION = (
    "# CLAUDE.md\n\n"
    "<!-- ===== BASELINE:core BEGIN =====\nsynced region\n================================== -->\n"
    "old core doctrine\n"
    "<!-- ===== BASELINE:core END ===== -->\n\n"
    "## PROJECT\nproject text\n"
)


def _v1_consumer(path: Path, *, region: bool = True, extra_permissions: dict | None = None,
                 skill: bytes | None = None, settings_text: bytes | None = None,
                 overlay_permission: str | None = None):
    base_settings = {
        "env": {"PYTHONUTF8": "1"},
        "permissions": {"allow": ["Bash(git:*)"]},
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/dispatch.py\""}]}]},
    }
    old_settings = {
        "env": {"MY_VAR": "x"},
        "permissions": {"allow": ["Bash(git:*)", "Bash(mytool:*)"]},
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "python .claude/hooks/absorbed.py"},
            {"type": "command", "command": "python .claude/hooks/optin.py"},
            {"type": "command", "command": "python .claude/hooks/mine.py"}]}]},
    }
    old_settings["permissions"].update(extra_permissions or {})
    if overlay_permission is not None:
        old_settings["permissions"]["allow"].append(overlay_permission)
    rows = {
        ".claude/CLAUDE.md": {"status": "watch", "sync": "seed",
                              "local": (_REGION if region else "# CLAUDE.md\nproject only\n").encode()},
        ".claude/settings.json": {"status": "watch", "manifest": False,
                                  "local": (json.dumps(old_settings, indent=2) + "\n").encode()},
        ".claude/hooks/dispatch.py": {"row": False, "local": None, "upstream": b"import absorbed\n"},
        ".claude/hooks/absorbed.py": {"status": "tracked"},
        ".claude/hooks/optin.py": {"status": "tracked"},
        ".claude/tests/test_dispatch.py": {"row": False, "local": None},
        ".claude/tests/test_absorbed.py": {"status": "tracked"},
        ".claude/tests/test_optin.py": {"status": "tracked"},
        ".claude/hooks/mine.py": {"status": "local", "manifest": False, "local": b"# mine\n"},
        ".claude/CLAUDE.core.md": {"row": False, "local": None},
        ".claude/CLAUDE.coding.md": {"row": False, "local": None, "layer": "coding"},
        ".claude/CLAUDE.godot.md": {"row": False, "local": None, "layer": "godot"},
        ".claude/settings.base.json": {"row": False, "local": None,
                                       "upstream": (json.dumps(base_settings, indent=2) + "\n").encode()},
        ".claude/settings.project.json": {"row": False, "local": None, "sync": "seed",
                                          "upstream": b"{}\n"},
        ".claude/auto-memory/foreign_memory.md": {"row": False, "local": None, "sync": "offer"},
        ".claude/offered/elsewhere.md": {"row": False, "local": None, "sync": "offer"},
    }
    if overlay_permission is not None:
        rows[".claude/settings.godot.json"] = {
            "row": False, "local": None, "layer": "godot",
            "upstream": (json.dumps({"permissions": {"allow": [overlay_permission]}}, indent=2) + "\n").encode()}
    if settings_text is not None:
        rows[".claude/settings.json"]["local"] = settings_text
    root, baseline, _remote, _commit_sha = _v2_fixture(path, rows)
    if skill is not None:
        _write(root / ".claude" / "skills" / "project_subsystems" / "SKILL.md", skill)
    _downgrade_to_v1(root)
    _commit(root, "v1 consumer")
    return root, baseline


def test_migrate_replaces_core_region_with_imports() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path)
        migrate = _run_baseline(root, baseline, "migrate")
        assert migrate.returncode == 0, _out(migrate)
        text = (root / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        assert "BASELINE:core" not in text and "old core doctrine" not in text, text
        assert "@CLAUDE.core.md\n@CLAUDE.coding.md\n@CLAUDE.godot.md\n" in text, text
        assert "## PROJECT\nproject text\n" in text, text


def test_migrate_leaves_regionless_claude_md() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path, region=False)
        migrate = _run_baseline(root, baseline, "migrate")
        assert migrate.returncode == 0, _out(migrate)
        assert (root / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "# CLAUDE.md\nproject only\n"


def test_upgrade_v1_fixture_leaves_only_judgment_rows() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path)
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        output = _out(result)
        lock = _load_lock(root)
        assert lock["schema"] == 2, output
        assert (root / ".claude" / "CLAUDE.core.md").exists(), output
        assert lock["files"][".claude/settings.json"]["status"] == "composed", output
        assert lock["files"][".claude/settings.project.json"]["status"] == "local", output
        settings = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        commands = [h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]]
        assert any("dispatch.py" in c for c in commands), commands
        assert any("mine.py" in c for c in commands), commands
        assert not any("absorbed.py" in c for c in commands), commands
        assert any("optin.py" in c for c in commands), commands
        assert "adopted from settings.base.json" in output, output
        assert "hook PreToolUse" in output and "dispatch.py" in output, output
        assert "Bash(git:*)" not in output, output
        assert "Bash(mytool:*)" in settings["permissions"]["allow"], settings
        assert settings["env"]["MY_VAR"] == "x" and settings["env"]["PYTHONUTF8"] == "1", settings
        text = (root / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        assert "@CLAUDE.godot.md" in text, text
        assert ".claude/auto-memory/foreign_memory.md" not in lock["files"], output
        assert not (root / ".claude" / "auto-memory" / "foreign_memory.md").exists(), output
        check = _run_baseline(root, baseline, "check", "--json")
        states = _json_output(check)["results"]
        assert set(states.values()) <= {"in-sync", "local", "composed", "offered"}, states
        assert states[".claude/auto-memory/foreign_memory.md"] == "offered", states
        assert states[".claude/offered/elsewhere.md"] == "offered", states
        assert not (root / ".claude" / "offered" / "elsewhere.md").exists(), output
        assert result.returncode == 0, output
        assert "env PYTHONUTF8" in output, output


def test_upgrade_refuses_v2_lock() -> None:
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {".claude/tools/a.py": {}})
        before = (root / ".claude" / "baseline.lock.json").read_bytes()
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        assert result.returncode != 0, _out(result)
        assert "already schema 2" in _out(result), _out(result)
        assert (root / ".claude" / "baseline.lock.json").read_bytes() == before


def test_upgrade_refuses_dirty_claude_md() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path)
        claude = root / ".claude" / "CLAUDE.md"
        claude.write_text(claude.read_text(encoding="utf-8") + "uncommitted\n", encoding="utf-8")
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        assert result.returncode != 0, _out(result)
        assert "uncommitted" in _out(result) and "CLAUDE.md" in _out(result), _out(result)
        assert _load_lock(root)["schema"] == 1


def test_upgrade_records_abbreviations() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path)
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline),
                      "--abbrev", "ZZ")
        assert _load_lock(root)["identity"]["abbreviations"] == ["ZZ"], _out(result)


def test_upgrade_refuses_dirty_lock() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path)
        lock = root / ".claude" / "baseline.lock.json"
        lock.write_text(lock.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        assert result.returncode != 0 and "baseline.lock.json" in _out(result), _out(result)
        assert _load_lock(root)["schema"] == 1


def test_migrate_refuses_dirty_claude_md() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path)
        claude = root / ".claude" / "CLAUDE.md"
        before = claude.read_text(encoding="utf-8") + "uncommitted\n"
        claude.write_text(before, encoding="utf-8")
        result = _run_baseline(root, baseline, "migrate")
        assert result.returncode != 0 and "uncommitted" in _out(result), _out(result)
        assert claude.read_text(encoding="utf-8") == before
        assert _load_lock(root)["schema"] == 1


def test_upgrade_refuses_bad_subsystems_before_writing() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path, skill=b"# project_subsystems\nno registry here\n")
        claude_before = (root / ".claude" / "CLAUDE.md").read_bytes()
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        assert result.returncode != 0 and "subsystems" in _out(result), _out(result)
        assert _load_lock(root)["schema"] == 1
        assert (root / ".claude" / "CLAUDE.md").read_bytes() == claude_before


def test_upgrade_names_unparseable_settings() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path, settings_text=b"{ not json\n")
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        output = _out(result)
        assert result.returncode == 1, output
        assert "Traceback" not in output and "settings.json" in output, output
        assert _load_lock(root)["schema"] == 1


def test_pull_seed_project_settings_records_layer_overlay_inputs() -> None:
    base = (json.dumps({"permissions": {"allow": ["A"]}}, indent=2) + "\n").encode()
    overlay = (json.dumps({"permissions": {"allow": ["G"]}}, indent=2) + "\n").encode()
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            ".claude/tools/a.py": {},
            ".claude/settings.base.json": {"row": False, "local": None, "upstream": base},
            ".claude/settings.godot.json": {"row": False, "local": None, "upstream": overlay, "layer": "godot"},
            ".claude/settings.project.json": {"row": False, "local": None, "sync": "seed",
                                              "upstream": b"{}\n"},
        })
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        files = _load_lock(root)["files"]
        assert files[".claude/settings.json"]["status"] == "composed", files
        assert files[".claude/settings.project.json"]["status"] == "local", files
        row = files[".claude/settings.json"]
        assert row["inputs"] == [".claude/settings.base.json", ".claude/settings.godot.json",
                                 ".claude/settings.project.json"], row
        compose = _run_baseline(root, baseline, "compose")
        assert compose.returncode == 0, _out(compose)
        settings = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        assert settings["permissions"]["allow"] == ["A", "G"], settings


def test_migrate_derives_project_settings_over_layer_overlays() -> None:
    with _fixture() as path:
        root, baseline = _v1_consumer(path, overlay_permission="Bash(overlay_tool:*)")
        result = _run(root.parent, "upgrade", "--project", str(root), "--baseline-dir", str(baseline))
        output = _out(result)
        assert _load_lock(root)["schema"] == 2, output
        project = json.loads((root / ".claude" / "settings.project.json").read_text(encoding="utf-8"))
        assert "Bash(overlay_tool:*)" not in project["permissions"]["allow"], project
        settings = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        assert "Bash(overlay_tool:*)" in settings["permissions"]["allow"], settings
        assert "Bash(mytool:*)" in settings["permissions"]["allow"], settings


def test_pull_keeps_existing_seed_file_says_kept() -> None:
    seed = ".claude/skills/seeded/SKILL.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            ".claude/tools/a.py": {},
            seed: {"sync": "seed", "row": False, "local": b"project text\n", "upstream": b"seed text\n"},
        })
        pull = _run_baseline(root, baseline, "pull")
        assert "kept" in _out(pull) and seed in _out(pull), _out(pull)
        assert (root / seed).read_bytes() == b"project text\n"
        row = _load_lock(root)["files"][seed]
        assert row["status"] == "local" and "judged" not in row, row


OFFER = ".claude/auto-memory/foreign_memory.md"


def test_bare_pull_skips_unrowed_offer_and_counts_it() -> None:
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            ".claude/tools/a.py": {},
            OFFER: {"sync": "offer", "row": False, "local": None},
        })
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert not (root / OFFER).exists(), _out(pull)
        assert OFFER not in _load_lock(root)["files"], _out(pull)
        assert "offered: 1 file(s)" in _out(pull), _out(pull)


def test_check_reports_offered_and_strict_passes() -> None:
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            ".claude/tools/a.py": {},
            ".claude/tests/test_a.py": {},
            OFFER: {"sync": "offer", "row": False, "local": None},
        })
        check = _run_baseline(root, baseline, "check")
        assert "offered: 1 file(s)" in _out(check), _out(check)
        assert OFFER not in _out(check), _out(check)
        states = _json_output(_run_baseline(root, baseline, "check", "--json"))["results"]
        assert states[OFFER] == "offered", states
        strict = _run_baseline(root, baseline, "check", "--strict")
        assert strict.returncode == 0, _out(strict)



def _drop_layer(root: Path, rel: str) -> None:
    lock = _load_lock(root)
    del lock["files"][rel]["layer"]
    _write_json(root / ".claude" / "baseline.lock.json", lock)
    _commit(root, "drop layer")








def test_a_row_equal_to_upstream_is_in_sync_whatever_its_pin() -> None:
    rel = ".claude/tools/stale.wasm"
    data = b"\x00asm\x01\x00\x00\x00same"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": data, "local": data}})
        assert "in-sync: 1 file(s)" in _out(_run_baseline(root, baseline, "check"))
        pulled = _run_baseline(root, baseline, "pull")
        _assert_no_change(pulled)
        assert (root / rel).read_bytes() == data






def test_closure_delta_matches_the_full_scan_for_a_relayered_and_an_unshipped_row() -> None:
    import layer_closure
    skill = ".claude/skills/demo/SKILL.md"
    detail = ".claude/skills/demo/reference/detail.md"
    other = ".claude/tools/unrelated.py"
    with _fixture() as path:
        for rel, text in ((skill, "Read [detail](reference/detail.md) first.\n"), (detail, "detail\n"), (other, "v = 1\n")):
            (path / rel).parent.mkdir(parents=True, exist_ok=True)
            (path / rel).write_text(text, encoding="utf-8")
        before = {"files": {rel: {"status": "tracked", "layer": "pure"} for rel in (skill, detail, other)}}
        relayered = json.loads(json.dumps(before))
        relayered["files"][detail]["layer"] = "godot"
        unshipped = json.loads(json.dumps(before))
        unshipped["files"][detail]["status"] = "local"

        def full(after: dict) -> set[str]:
            return {f.render() for f in layer_closure.lock_findings(path, after, None)} \
                - {f.render() for f in layer_closure.lock_findings(path, before, None)}

        for after in (relayered, unshipped):
            assert layer_closure.added_findings(path, before, after, None) == full(after)
        assert skill + ": needs-godot " + detail in layer_closure.added_findings(path, before, relayered, None)




def test_j3_relpath_with_control_or_edge_whitespace_refuses() -> None:
    rel = ".claude/tools/crlf.py"
    with _fixture() as path:
        root, _baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"v = 1\n"}})
        for bad in (rel + "\r", rel + " ", rel + "\t", "\n" + rel):
            result = _run(root, "judge", bad, "--verdict", "keep-local")
            assert result.returncode == 2, (repr(bad), _out(result))
        assert "judged" not in _load_lock(root)["files"][rel]






def _delete_upstream(baseline: Path, relpath: str) -> None:
    (baseline / "template" / relpath).unlink()
    _commit(baseline, "upstream deletes " + relpath)


def test_pull_retires_an_unmodified_row_and_keeps_a_modified_one_local() -> None:
    """A bare pull retires a row whose file upstream removed when its copy is unmodified or gone, and
    keeps a modified copy as the project's own; each path takes its own report line."""
    gone, modified, missing = (".claude/tools/gone.py", ".claude/tools/modified.py",
                               ".claude/tools/missing.py")
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            gone: {"upstream": b"old\n"}, modified: {"upstream": b"old\n"},
            missing: {"upstream": b"old\n", "local": None},
        })
        _write(root / modified, b"project edit\n")
        for rel in (gone, modified, missing):
            (baseline / "template" / rel).unlink()
        _commit(baseline, "upstream deletes three rows")
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        out = _out(pull)
        assert f"retired: {gone}" in out and f"retired: {missing}" in out, out
        assert f"kept local (modified, removed upstream): {modified}" in out, out
        assert not (root / gone).exists() and not (root / missing).exists()
        assert (root / modified).read_bytes() == b"project edit\n"
        files = _load_lock(root)["files"]
        assert gone not in files and missing not in files, sorted(files)
        assert files[modified]["status"] == "local" and "base" not in files[modified], files[modified]


def _diverge(root: Path, baseline: Path, rel: str, local: bytes, upstream: bytes) -> None:
    """Both sides edit a tracked row after its recorded base: a committed local edit, an upstream commit."""
    _write(root / rel, local)
    _commit(root, "local edit " + rel)
    _write(baseline / "template" / rel, upstream)
    _commit(baseline, "upstream edit " + rel)


def _unsettled_copy(out: str, rel: str) -> Path:
    """The conflict copy a pull named for `rel` on its `unsettled:` line."""
    line = next((l for l in out.splitlines() if l.startswith(f"unsettled: {rel} ")), "")
    assert " -> " in line, out
    return Path(line.rsplit(" -> ", 1)[-1].strip())


def _upstream_edit(baseline: Path, rel: str, content: bytes) -> None:
    _write(baseline / "template" / rel, content)
    _commit(baseline, "upstream edit " + rel)


def test_bare_pull_merges_a_diverged_row_and_a_named_pull_still_refuses_it() -> None:
    """A push over a diverged row refuses naming `pull`; the bare pull merges both sides and the next push is
    recorded, while a named pull still refuses the diverged row."""
    rel = ".claude/rules/merged.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"one\ntwo\nthree\n"}})
        _diverge(root, baseline, rel, b"ONE\ntwo\nthree\n", b"one\ntwo\nTHREE\n")
        refused_push = _run_baseline(root, baseline, "judge", rel, "--verdict", "push")
        assert refused_push.returncode == 1 and "pull" in _out(refused_push), _out(refused_push)
        assert "judged" not in _load_lock(root)["files"][rel], _load_lock(root)["files"][rel]
        refused = _run_baseline(root, baseline, "pull", rel)
        assert refused.returncode != 0 and "diverged" in _out(refused), _out(refused)
        assert (root / rel).read_bytes() == b"ONE\ntwo\nthree\n"
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert (root / rel).read_bytes() == b"ONE\ntwo\nTHREE\n", (root / rel).read_bytes()
        row = _load_lock(root)["files"][rel]
        assert "hash" not in row and "base" not in row, row
        assert _json_output(_run_baseline(root, baseline, "check", "--json"))["results"][rel] == "local-modified"
        assert f"merged: {rel}" in _out(pull), _out(pull)
        pushed = _run_baseline(root, baseline, "judge", rel, "--verdict", "push")
        assert pushed.returncode == 0, _out(pushed)
        assert _load_lock(root)["files"][rel]["judged"]["verdict"] == "push", _load_lock(root)["files"][rel]


def test_bare_pull_with_only_clean_merges_lands_every_row_in_one_run() -> None:
    first, second, updated, fresh = ".claude/rules/a.md", ".claude/rules/b.md", ".claude/rules/c.md", ".claude/rules/d.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            first: {"upstream": b"one\ntwo\nthree\n"}, second: {"upstream": b"x\ny\nz\n"},
            updated: {"upstream": b"old\n"}, fresh: {"local": None, "row": False, "upstream": b"new\n"},
        })
        _diverge(root, baseline, first, b"ONE\ntwo\nthree\n", b"one\ntwo\nTHREE\n")
        _diverge(root, baseline, second, b"X\ny\nz\n", b"x\ny\nZ\n")
        _upstream_edit(baseline, updated, b"newer\n")
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        landed = {rel: (root / rel).read_bytes() for rel in (first, second, updated, fresh)}
        assert landed == {first: b"ONE\ntwo\nTHREE\n", second: b"X\ny\nZ\n", updated: b"newer\n", fresh: b"new\n"}, landed
        again = _run_baseline(root, baseline, "pull")
        assert "unsettled" not in _out(again), _out(again)


def test_bare_pull_with_a_conflict_writes_no_live_file_and_names_it() -> None:
    clash, updated = ".claude/rules/clash.md", ".claude/rules/updated.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            clash: {"upstream": b"one\ntwo\nthree\n"}, updated: {"upstream": b"old\n"},
        })
        _diverge(root, baseline, clash, b"one\nLOCAL\nthree\n", b"one\nUPSTREAM\nthree\n")
        _upstream_edit(baseline, updated, b"newer\n")
        # A harness ignore block the post-pull render would write: an unsettled pull writes it no more than a row.
        (root / ".claude" / "searchignore.harness").write_bytes(b"planted-entry/\n")
        (root / ".searchignore").write_bytes(b"project-entry/\n")
        lock_before = (root / ".claude" / "baseline.lock.json").read_bytes()
        engine = _load_engine()
        lock = engine.load_lock(root)
        source = engine.ensure_baseline(lock, root, str(baseline))
        try:
            plan = engine.plan_pull(root, source, lock, [], engine.resolve_layers_v2(lock, None), False)
        finally:
            source.close()
        assert [rel for rel, _, _ in plan.unsettled] == [clash], plan.unsettled
        assert [rel for rel, _, _ in plan.rows] == [updated], plan.rows
        assert not (root / engine.MERGE_COPY_DIR).exists()
        assert (root / ".claude" / "baseline.lock.json").read_bytes() == lock_before
        pull = _run_baseline(root, baseline, "pull")
        out = _out(pull)
        assert pull.returncode == 1, out
        assert (root / ".searchignore").read_bytes() == b"project-entry/\n", "an unsettled pull wrote a live file: " + out
        assert (root / clash).read_bytes() == b"one\nLOCAL\nthree\n"
        assert (root / updated).read_bytes() == b"old\n", "an upstream row was written beside a row that cannot settle: " + out
        assert (root / ".claude" / "baseline.lock.json").read_bytes() == lock_before
        copy = _unsettled_copy(out, clash)
        assert copy.is_file() and b"<<<<<<< local" in copy.read_bytes() and b"UPSTREAM" in copy.read_bytes(), out


def test_a_conflict_resolved_in_its_copy_lands_with_every_other_row_on_the_next_pull() -> None:
    clash, updated = ".claude/rules/clash.md", ".claude/rules/updated.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            clash: {"upstream": b"one\ntwo\nthree\n"}, updated: {"upstream": b"old\n"},
        })
        _diverge(root, baseline, clash, b"one\nLOCAL\nthree\n", b"one\nUPSTREAM\nthree\n")
        _upstream_edit(baseline, updated, b"newer\n")
        copy = _unsettled_copy(_out(_run_baseline(root, baseline, "pull")), clash)
        marked = copy.read_bytes()
        again = _run_baseline(root, baseline, "pull")
        assert again.returncode == 1 and (root / updated).read_bytes() == b"old\n", _out(again)
        assert copy.read_bytes() == marked, "a rerun rewrote the copy the owner is resolving"
        _write(copy, b"one\nLOCAL UPSTREAM\nthree\n")
        done = _run_baseline(root, baseline, "pull")
        assert done.returncode == 0, _out(done)
        assert (root / clash).read_bytes() == b"one\nLOCAL UPSTREAM\nthree\n"
        assert (root / updated).read_bytes() == b"newer\n"
        assert not copy.exists() and not copy.with_name(copy.name + ".base").exists()
        assert "base" not in _load_lock(root)["files"][clash]
        assert _json_output(_run_baseline(root, baseline, "check", "--json"))["results"][clash] == "local-modified"


def test_a_resolved_copy_made_against_older_text_is_not_installed() -> None:
    rel = ".claude/rules/clash.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"one\ntwo\nthree\n"}})
        _diverge(root, baseline, rel, b"one\nLOCAL\nthree\n", b"one\nUPSTREAM\nthree\n")
        copy = _unsettled_copy(_out(_run_baseline(root, baseline, "pull")), rel)
        _write(copy, b"one\nLOCAL UPSTREAM\nthree\n")
        _upstream_edit(baseline, rel, b"one\nUPSTREAM\nthree\nfour\n")
        moved = _run_baseline(root, baseline, "pull")
        assert moved.returncode == 1 and (root / rel).read_bytes() == b"one\nLOCAL\nthree\n", _out(moved)
        assert b"<<<<<<< local" in _unsettled_copy(_out(moved), rel).read_bytes()


def test_bare_pull_refuses_a_diverged_binary_row_and_writes_nothing() -> None:
    rel, other = ".claude/tools/grammar.wasm", ".claude/rules/other.md"
    base, local, upstream = b"\x00asm base\n", b"\x00asm local\r\n\xff", b"\x00asm upstream\r\n\xfe"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": base}, other: {"upstream": b"old\n"}})
        _diverge(root, baseline, rel, local, upstream)
        _upstream_edit(baseline, other, b"newer\n")
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 1 and f"unsettled: {rel} " in _out(pull), _out(pull)
        assert (root / rel).read_bytes() == local and (root / other).read_bytes() == b"old\n"


def test_bare_pull_with_a_dirty_diverged_row_writes_nothing() -> None:
    dirty, other = ".claude/rules/dirty.md", ".claude/rules/other.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {dirty: {"upstream": b"one\ntwo\nthree\n"}, other: {"upstream": b"b\n"}})
        _diverge(root, baseline, dirty, b"ONE\ntwo\nthree\n", b"one\ntwo\nTHREE\n")
        _write(root / dirty, b"uncommitted\n")
        _upstream_edit(baseline, other, b"b2\n")
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 1 and f"unsettled: {dirty} " in _out(pull), _out(pull)
        assert (root / dirty).read_bytes() == b"uncommitted\n" and (root / other).read_bytes() == b"b\n"
        _write(root / dirty, b"ONE\ntwo\nthree\n")
        assert _run_baseline(root, baseline, "pull").returncode == 0
        assert (root / other).read_bytes() == b"b2\n" and (root / dirty).read_bytes() == b"ONE\ntwo\nTHREE\n"


def test_a_conflict_in_a_row_whose_base_lacks_the_file_resolves_through_the_next_pull() -> None:
    rel = ".claude/rules/rebased.md"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"upstream": b"one\ntwo\n"}})
        _delete_upstream(baseline, rel)
        absent = _branch_sha(baseline)
        lock = _load_lock(root)
        lock["files"][rel]["base"] = absent
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _diverge(root, baseline, rel, b"one\nLOCAL\n", b"one\nUPSTREAM\n")
        copy = _unsettled_copy(_out(_run_baseline(root, baseline, "pull")), rel)
        assert b"LOCAL" in copy.read_bytes() and b"UPSTREAM" in copy.read_bytes(), copy.read_bytes()
        _write(copy, b"one\nLOCAL\n")
        done = _run_baseline(root, baseline, "pull")
        assert done.returncode == 0 and (root / rel).read_bytes() == b"one\nLOCAL\n", _out(done)
        assert "base" not in _load_lock(root)["files"][rel]


def _fork_row(root: Path, rel: str, base: str) -> None:
    """Make a fixture row a fork whose recorded base is the upstream commit it last reconciled with."""
    lock = _load_lock(root)
    lock["files"][rel].update(status="forked", base=base)
    _write_json(root / ".claude" / "baseline.lock.json", lock)
    _commit(root, "fork " + rel)


def _forked_moved_fixture(path: Path, rel: str, local: bytes, upstream: bytes):
    """A forked row whose upstream file moved after its base and whose local copy was edited after it."""
    root, baseline, _r, first = _v2_fixture(path, {rel: {"upstream": b"one\ntwo\nthree\n"}})
    _fork_row(root, rel, first)
    _diverge(root, baseline, rel, local, upstream)
    return root, baseline, first


def test_bare_pull_merges_a_forked_row_whose_upstream_moved_and_keeps_it_forked() -> None:
    rel = ".claude/rules/forked_merge.md"
    with _fixture() as path:
        root, baseline, _first = _forked_moved_fixture(path, rel, b"ONE\ntwo\nthree\n", b"one\ntwo\nTHREE\n")
        assert _json_output(_run_baseline(root, baseline, "check", "--json"))["results"][rel] == "forked-upstream-moved"
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert (root / rel).read_bytes() == b"ONE\ntwo\nTHREE\n", (root / rel).read_bytes()
        row = _load_lock(root)["files"][rel]
        assert row["status"] == "forked" and row["base"] == _branch_sha(baseline), row
        assert row["judged"]["sha"] == _sha(b"ONE\ntwo\nTHREE\n"), row
        assert _json_output(_run_baseline(root, baseline, "check", "--json"))["results"][rel] == "forked"


def test_a_forked_row_with_a_conflict_keeps_its_fork_when_its_copy_is_resolved() -> None:
    rel = ".claude/rules/forked_clash.md"
    with _fixture() as path:
        root, baseline, first = _forked_moved_fixture(path, rel, b"one\nLOCAL\nthree\n", b"one\nUPSTREAM\nthree\n")
        before = _load_lock(root)["files"][rel]
        pull = _run_baseline(root, baseline, "pull")
        copy = _unsettled_copy(_out(pull), rel)
        assert pull.returncode == 1, _out(pull)
        assert (root / rel).read_bytes() == b"one\nLOCAL\nthree\n" and _load_lock(root)["files"][rel] == before
        _write(copy, b"one\nLOCAL UPSTREAM\nthree\n")
        done = _run_baseline(root, baseline, "pull")
        assert done.returncode == 0, _out(done)
        row = _load_lock(root)["files"][rel]
        assert row["status"] == "forked" and row["base"] == _branch_sha(baseline), row
        assert _json_output(_run_baseline(root, baseline, "check", "--json"))["results"][rel] == "forked"


def test_merge_and_resolve_are_retired_and_name_the_pull_that_replaces_them() -> None:
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {".claude/rules/any.md": {"upstream": b"a\n"}})
        for args in (("pull", "--merge"), ("resolve", ".claude/rules/any.md")):
            result = _run_baseline(root, baseline, *args)
            assert result.returncode == 2 and "pull" in _out(result) and "retired" in _out(result), (args, _out(result))


RED_RUN = (  # the shape `harness_tests.py --for` prints on a red run, cut from a live one and trimmed
    "harness_tests: 1 of 4 proofs reused from the pass cache (store)\n"
    "FAIL 9.8s C:\\work\\consumer\\.claude\\tests\\test_alpha.py\n"
    "    | ok   a passing check\n"
    "    | FAIL a failing check\n"
    "FAIL 0.1s C:\\work\\consumer\\.claude\\tests\\test_beta.py\n"
    "    | FAIL test_inner: AssertionError: planted\n"
    "harness_tests: scoped to 1 input(s): 4 run, 2 pass, 2 fail, 0 cannot-run, 13.6s wall, 12 jobs\n"
    "harness_tests: unstamped .claude/tools/pulled.py: blocked by test_alpha.py, test_beta.py\n"
)


def test_a_red_pull_names_each_red_proof_once_by_file_name() -> None:
    engine = _load_engine()
    with _fixture() as path:
        scripts = path / ".claude" / "scripts"
        _write(scripts / "red_run.txt", RED_RUN.encode())
        _write(scripts / "harness_tests.py",
               b"import pathlib, sys\nsys.stdout.write(pathlib.Path(__file__).with_name('red_run.txt').read_text())\nsys.exit(1)\n")
        _write(path / ".claude" / "tools" / "pulled.py", b"x = 1\n")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = engine._prove_pulled(path, [".claude/tools/pulled.py"])
        line = next(l for l in out.getvalue().splitlines() if l.startswith("red proof(s) after pull"))
        assert code == 1 and line.rsplit(": ", 1)[-1].split(", ") == ["test_alpha.py", "test_beta.py"], out.getvalue()


def test_a_pull_of_any_width_proves_every_path_in_one_run_through_an_at_file() -> None:
    """One route for one path and for more than a command line holds: the runner gets one `@file` argument, which the
    real runner's parser expands. Split runs would run a proof bound to paths in two runs twice."""
    engine = _load_engine()
    wide = [".claude/tools/%s/pulled_%04d.py" % ("deep" * 20, i) for i in range(800)]
    with _fixture() as path:
        scripts = path / ".claude" / "scripts"
        _write(scripts / "harness_tests.py",
               b"import json, pathlib, sys\n"
               b"listed = pathlib.Path(sys.argv[-1][1:])\n"
               b"paths = listed.read_text(encoding='utf-8').splitlines() if listed.is_file() else None\n"
               b"with open(pathlib.Path(__file__).with_name('calls.jsonl'), 'a') as fh:\n"
               b"    fh.write(json.dumps({'argv': sys.argv[1:], 'paths': paths}) + '\\n')\n")
        for paths in ([".claude/tools/one.py"], wide):
            (scripts / "calls.jsonl").unlink(missing_ok=True)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = engine._prove_pulled(path, paths)
            calls = [json.loads(l) for l in (scripts / "calls.jsonl").read_text().splitlines()]
            assert code == 0 and len(calls) == 1, (code, out.getvalue())
            argv = calls[0]["argv"]
            assert len(argv) == 2 and argv[0] == "--for" and argv[1].startswith("@"), argv[:3]
            assert calls[0]["paths"] == paths
            assert not Path(argv[1][1:]).exists(), "the path list outlived its run: " + argv[1]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from _proof_runner import catalog
    with tempfile.TemporaryDirectory() as tmp:
        listed = Path(tmp) / "paths.txt"
        listed.write_text("\n".join(wide[:3]) + "\n", encoding="utf-8")
        assert catalog.build_parser(tmp).parse_args(["--for", "@" + str(listed)]).for_paths == wide[:3]


_STUB_GATED = """import pathlib, sys, time
here = pathlib.Path(__file__).parent
print('runner: first line')
for _ in range(1200):  # a hang backstop: the case releases this run once it has read the line above
    if (here / 'seen').exists():
        sys.exit(0)
    time.sleep(0.05)
(here / 'gave_up').write_text('')
"""


def test_the_runners_lines_reach_the_pulls_output_while_it_still_runs() -> None:
    """A proof batch runs for an hour, so a pull that holds the runner's lines until it ends reads as hung. The stub
    prints without flushing and waits to be released; only a reader of the pull's own pipe releases it."""
    rel = ".claude/tools/slow.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {"row": False, "local": None, "upstream": b"x = 1\n"}})
        scripts = root / ".claude" / "scripts"
        _write(scripts / "harness_tests.py", _STUB_GATED.encode())
        env = _env(root)
        env.pop("PYTHONUNBUFFERED", None)  # the proof runner sets it; a session that runs a pull does not
        command = [sys.executable, str(ENGINE), "pull", rel, "--baseline-dir", str(baseline)]
        with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT) as proc:
            seen = []
            for line in proc.stdout:
                seen.append(line)
                if b"runner: first line" in line:
                    _write(scripts / "seen", b"")
                    break
            seen.append(proc.stdout.read())
        out = b"".join(seen).decode("utf-8", errors="replace")
        assert not (scripts / "gave_up").exists(), "the line arrived only after the runner stopped waiting: " + out
        assert (scripts / "seen").exists() and proc.returncode == 0, out


HELPER = ".claude/hooks/_helper.py"
USER = ".claude/tools/user.py"
HELPER_OLD, HELPER_NEW = b"def old():\n    return 1\n", b"def old():\n    return 1\n\n\ndef newer():\n    return 2\n"


def _helper_fixture(path: Path, user_old: bytes, user_new: bytes, helper_local: bytes | None):
    """A tool row whose upstream copy changed, beside a hook helper both sides changed. `helper_local` is the
    helper's committed local copy, None for an unmodified one."""
    root, baseline, _r, _c = _v2_fixture(path, {HELPER: {"upstream": HELPER_OLD}, USER: {"upstream": user_old}})
    if helper_local is not None:
        _write(root / HELPER, helper_local)
        _commit(root, "local helper edit")
    _write(baseline / "template" / HELPER, HELPER_NEW)
    _write(baseline / "template" / USER, user_new)
    _commit(baseline, "upstream moves the helper and its caller")
    return root, baseline


def test_an_upstream_tool_needing_a_name_only_a_conflicting_helper_defines_is_never_written_alone() -> None:
    old, new = b"import _helper\n_helper.old()\n", b"from _helper import newer\nimport _helper\n_helper.newer()\n"
    mine = b"def old():\n    return 0\n"
    with _fixture() as path:
        root, baseline = _helper_fixture(path, old, new, helper_local=mine)
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 1, _out(pull)
        assert (root / USER).read_bytes() == old, "a pulled importer needs a name its unsettled helper lacks"
        assert (root / HELPER).read_bytes() == mine
        copy = _unsettled_copy(_out(pull), HELPER)
        _write(copy, mine + b"\n\ndef newer():\n    return 2\n")
        done = _run_baseline(root, baseline, "pull")
        assert done.returncode == 0, _out(done)
        assert (root / USER).read_bytes() == new and b"def newer" in (root / HELPER).read_bytes(), _out(done)


def test_bare_pull_with_nothing_unsettled_writes_every_row_as_before() -> None:
    new = b"from _helper import newer\n"
    with _fixture() as path:
        root, baseline = _helper_fixture(path, b"import _helper\n_helper.old()\n", new, helper_local=None)
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert (root / USER).read_bytes() == new and b"def newer" in (root / HELPER).read_bytes(), _out(pull)


def test_engine_phase_writes_nothing_while_a_row_cannot_settle_and_the_rerun_lands_it_all() -> None:
    engine_rel, clash = ".claude/tools/baseline_sync.py", ".claude/rules/clash.md"
    old = ENGINE.read_bytes()
    new = old + b"\n# a newer engine\n"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            engine_rel: {"upstream": new, "local": old, "hash": _sha(old)},
            clash: {"upstream": b"one\ntwo\nthree\n"},
        })
        for module in _engine_imports():
            shutil.copy(module, root / ".claude" / "tools" / module.name)
        _commit(root, "engine siblings")
        _diverge(root, baseline, clash, b"one\nLOCAL\nthree\n", b"one\nUPSTREAM\nthree\n")

        def pull() -> subprocess.CompletedProcess[bytes]:
            return subprocess.run([sys.executable, str(root / engine_rel), "pull", "--baseline-dir", str(baseline)],
                                  cwd=root, env=_env(root), stdin=subprocess.DEVNULL, capture_output=True)

        first = pull()
        assert first.returncode == 1 and f"unsettled: {clash} " in _out(first), _out(first)
        assert (root / engine_rel).read_bytes() == old, "the engine row was written before the whole pull could land"
        _write(_unsettled_copy(_out(first), clash), b"one\nLOCAL UPSTREAM\nthree\n")
        done = pull()
        assert done.returncode == 0, _out(done)
        assert (root / engine_rel).read_bytes() == new and (root / clash).read_bytes() == b"one\nLOCAL UPSTREAM\nthree\n"


def _keep_local_judgment(content: bytes) -> dict:
    return {"sha": _sha(content), "verdict": "keep-local", "at": "2026-10-20T00:00:00Z",
            "borderline": False, "confirmed_at": None}



MEMORY_UPSTREAM = b"---\nname: rule\ntype: feedback\nmetadata:\n  node_type: memory\n---\nBody line\n"
MEMORY_WITH_PROVENANCE = (
    b"---\nname: rule\ntype: feedback\nmetadata:\n  node_type: memory\n"
    b"  originSessionId: session-one\n  modified: 2026-01-01T00:00:00Z\n---\nBody line\n"
)


def test_v2_memory_provenance_keys_never_make_a_row_differ() -> None:
    memory = ".claude/auto-memory/feedback_rule.md"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {memory: {"upstream": MEMORY_UPSTREAM, "local": MEMORY_WITH_PROVENANCE}},
        )
        result = _run_baseline(root, baseline, "check", "--strict", "--json")
        assert result.returncode == 0, _out(result)
        assert _json_output(result)["results"][memory] == "in-sync"


def test_v2_provenance_strip_leaves_non_memory_files_alone() -> None:
    tool = ".claude/tools/front_matter.py"
    upstream = b"---\nmodified: yes\n---\nvalue = 1\n"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(
            path, {tool: {"upstream": upstream, "local": upstream.replace(b"yes", b"no")}},
        )
        result = _run_baseline(root, baseline, "check", "--strict", "--json")
        assert _json_output(result)["results"][tool] == "local-modified"


def test_pull_prints_each_written_row_the_gitignore_matches() -> None:
    ignored = ".claude/tests/test_planted.py"
    open_row = ".claude/tools/open.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            ignored: {"local": None, "row": False},
            open_row: {"local": None, "row": False},
        })
        _write(root / ".gitignore", b".claude/tests/" + bytes([10]))
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert f"ignored: {ignored}" in _out(pull), _out(pull)
        assert f"ignored: {open_row}" not in _out(pull), _out(pull)


def test_pull_chmods_a_100755_entry_and_leaves_a_100644_entry() -> None:
    exec_row = ".claude/scripts/planted_run.sh"
    plain_row = ".claude/tools/planted_plain.py"
    engine = _load_engine()
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            exec_row: {"local": None, "row": False},
            plain_row: {"local": None, "row": False},
        })
        _git(baseline, "update-index", "--chmod=+x", "template/" + exec_row)
        _git(baseline, "commit", "-q", "-m", "exec bit")
        chmods = []
        real_chmod = engine.os.chmod

        def recording_chmod(target, mode, *a, **k):
            chmods.append((Path(target).name, mode))
            return real_chmod(target, mode, *a, **k)

        engine.os.chmod = recording_chmod
        try:
            with contextlib.chdir(root), contextlib.redirect_stdout(io.StringIO()):
                code = engine.main(["pull", "--baseline-dir", str(baseline)])
        finally:
            engine.os.chmod = real_chmod
        assert code == 0, "pull exited %s" % code
        assert ("planted_run.sh", 0o755) in chmods, chmods
        assert not [c for c in chmods if c[0] == "planted_plain.py"], chmods


def test_pull_keeps_the_posix_exec_bit_of_a_100755_entry() -> None:
    if os.name != "posix":
        return
    exec_row = ".claude/scripts/planted_run.sh"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {exec_row: {"local": None, "row": False}})
        _git(baseline, "update-index", "--chmod=+x", "template/" + exec_row)
        _git(baseline, "commit", "-q", "-m", "exec bit")
        pull = _run_baseline(root, baseline, "pull")
        assert pull.returncode == 0, _out(pull)
        assert os.stat(root / exec_row).st_mode & 0o111, "pulled 100755 file is not executable"


def _judged_push(data: bytes) -> dict:
    return {"sha": _sha(data), "verdict": "push", "at": "2026-09-14T00:00:00Z",
            "borderline": False, "confirmed_at": None}


def _head(root: Path) -> str:
    return _branch_sha(root)


def test_carry_walks_the_range_and_leaves_a_peer_row_alone() -> None:
    a, b = ".claude/tools/carry_a.py", ".claude/tools/carry_b.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            a: {"local": b"a = 0\n", "judged": _judged_push(b"a = 0\n")},
            b: {"local": b"b = 0\n", "judged": _judged_push(b"b = 0\n")},
        })
        base = _head(root)
        _write(root / a, b"a = 1\n")
        _write(root / b, b"b = 1\n")
        _commit(root, "one")
        _write(root / a, b"a = 2\nmore = 1\n")
        _commit(root, "two")
        result = _run_baseline(root, baseline, "judge", a, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 0, out
        assert "carried: " + a in out and "+2" in out and "-1" in out, out
        files = _load_lock(root)["files"]
        assert files[a]["judged"]["sha"] == _sha(b"a = 2\nmore = 1\n"), files[a]
        assert files[a]["judged"]["verdict"] == "push"
        assert files[a]["judged"]["carried_from"] == _sha(b"a = 0\n")
        assert files[b]["judged"]["sha"] == _sha(b"b = 0\n"), files[b]
        assert "carried_from" not in files[b]["judged"]


def test_carry_names_the_shipped_rows_that_cite_a_name_the_range_removes() -> None:
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            _REV_HELPER: {"upstream": _REV_V1, "local": _REV_V1, "judged": _judged_push(_REV_V1)},
            _REV_USER: {"upstream": b"import rev_helper\nrev_helper.gone()\n"},
        })
        base = _head(root)
        _write(root / _REV_HELPER, b"def keep(a):\n    return a\n")
        _commit(root, "drop gone")
        result = _run_baseline(root, baseline, "judge", _REV_HELPER, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 0 and "carried: " + _REV_HELPER in out, out
        assert "gone" in out and _REV_USER in out, out


def test_carry_lists_a_row_the_range_adds_deletes_or_leaves_alone() -> None:
    added, gone, still = ".claude/tools/c_added.py", ".claude/tools/c_gone.py", ".claude/tools/c_still.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            added: {"local": None, "judged": _judged_push(b"x = 0\n")},
            gone: {"local": b"g = 0\n", "judged": _judged_push(b"g = 0\n")},
            still: {"local": b"s = 0\n", "judged": _judged_push(b"s = 0\n")},
        })
        base = _head(root)
        _write(root / added, b"x = 0\n")
        (root / gone).unlink()
        _commit(root, "add and delete")
        result = _run_baseline(root, baseline, "judge", added, gone, still, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 0, out
        for rel in (added, gone, still):
            assert f"not carried: {rel} (" in out, out
        assert "carried: " not in out.replace("not carried: ", ""), out
        files = _load_lock(root)["files"]
        assert files[gone]["judged"]["sha"] == _sha(b"g = 0\n")
        assert files[added]["judged"]["sha"] == _sha(b"x = 0\n")


def test_carry_leaves_a_row_judged_keep_local_alone() -> None:
    rel = ".claude/tools/carry_kept.py"
    with _fixture() as path:
        kept = {**_judged_push(b"k = 0\n"), "verdict": "keep-local"}
        root, baseline, _r, _c = _v2_fixture(path, {
            rel: {"local": b"k = 0\n", "judged": kept},
        })
        base = _head(root)
        _write(root / rel, b"k = 1\n")
        _commit(root, "edit")
        result = _run_baseline(root, baseline, "judge", rel, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 0, out
        judged = _load_lock(root)["files"][rel]["judged"]
        assert judged["verdict"] == "keep-local" and judged["sha"] == _sha(b"k = 0\n"), judged


def test_carry_names_a_broken_chain() -> None:
    rel = ".claude/tools/chain.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            rel: {"local": b"v = 0\n", "judged": _judged_push(b"v = 0\n")},
        })
        _write(root / rel, b"v = 9\n")
        _commit(root, "unjudged edit")
        base = _head(root)
        _write(root / rel, b"v = 10\n")
        _commit(root, "in range")
        result = _run_baseline(root, baseline, "judge", rel, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 0, out
        assert _load_lock(root)["files"][rel]["judged"]["sha"] == _sha(b"v = 0\n")


def test_carry_starts_from_a_pulled_row_whose_judged_sha_is_older() -> None:
    rel = ".claude/tools/pulled.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            rel: {"upstream": b"p = 1\n", "local": b"p = 1\n", "judged": _judged_push(b"p = 0\n")},
        })
        base = _head(root)
        _write(root / rel, b"p = 2\n")
        _commit(root, "edit the pulled copy")
        result = _run_baseline(root, baseline, "judge", rel, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 0, out
        assert "carried: " + rel in out, out
        judged = _load_lock(root)["files"][rel]["judged"]
        assert judged["sha"] == _sha(b"p = 2\n") and judged["carried_from"] == _sha(b"p = 1\n"), judged


def test_carry_refuses_an_identity_hit_and_a_layerless_new_row() -> None:
    leaky, fresh = ".claude/commands/carry_leaky.md", ".claude/tools/carry_fresh.py"
    subsystem_id = "brew" + "Cauldron"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            leaky: {"upstream": b"clean\n", "judged": _judged_push(b"clean\n")},
            fresh: {"manifest": False, "local": b"f = 0\n", "hash": None, "judged": _judged_push(b"f = 0\n")},
        })
        _drop_layer(root, fresh)
        skill_md = "# project_subsystems\n\n```yaml\nsubsystems:\n  - id: " + subsystem_id + "\n    paths: []\n```\n"
        _write(root / ".claude" / "skills" / "project_subsystems" / "SKILL.md", skill_md.encode())
        _commit(root, "subsystem")
        base = _head(root)
        _write(root / leaky, ("The " + subsystem_id + " owns this file.\n").encode())
        _write(root / fresh, b"f = 1\n")
        _commit(root, "edits")
        rng = f"{base}..{_head(root)}"
        hit = _run_baseline(root, baseline, "judge", leaky, "--carry", rng)
        assert hit.returncode == 1 and "identity scan hit" in _out(hit), _out(hit)
        layer = _run_baseline(root, baseline, "judge", fresh, "--carry", rng)
        assert layer.returncode == 1 and "--layer pure|coding|godot" in _out(layer), _out(layer)
        files = _load_lock(root)["files"]
        assert files[leaky]["judged"]["sha"] == _sha(b"clean\n")
        assert files[fresh]["judged"]["sha"] == _sha(b"f = 0\n")


def test_carry_usage_errors_exit_two_naming_the_flag() -> None:
    rel = ".claude/tools/usage.py"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {rel: {}})
        for extra, flag in (
            (["--verdict", "push"], "--verdict"),
            (["--commit", "HEAD"], "--commit"),
            (["--borderline"], "--borderline"),
            (["--confirm"], "--confirm"),
        ):
            result = _run_baseline(root, baseline, "judge", rel, "--carry", "HEAD~1..HEAD", *extra)
            assert result.returncode == 2 and flag in _out(result), (flag, _out(result))
        other = _run_baseline(root, baseline, "check", "--carry", "HEAD~1..HEAD")
        assert other.returncode == 2 and "--carry" in _out(other), _out(other)
        for bad in ("HEAD", "a..", "..b", "a...b"):
            result = _run_baseline(root, baseline, "judge", rel, "--carry", bad)
            assert result.returncode == 2 and "--carry" in _out(result), (bad, _out(result))


_DEP_CITER = ".claude/commands/dep_citer.md"
_DEP_HELPER = ".claude/tools/dep_helper.py"
_DEP_OLD, _DEP_NEW = b"h = 0\n", b"h = 1\n"
_DEP_CITES = b"Run:\n```\npython3 \"$CLAUDE_PROJECT_DIR/.claude/tools/dep_helper.py\"\n```\n"


def _dep_rows(helper: dict) -> dict[str, dict]:
    return {
        _DEP_CITER: {"status": "local", "manifest": False, "local": _DEP_CITES},
        _DEP_HELPER: helper,
    }


def _dep_helpers() -> dict[str, dict]:
    return {
        "local": {"status": "local", "manifest": False, "local": _DEP_NEW},
        "local-modified": {"upstream": _DEP_OLD, "local": _DEP_NEW},
        "forked": {"status": "forked", "upstream": _DEP_OLD, "local": _DEP_NEW},
        "local-shipped": {"status": "local", "upstream": _DEP_OLD, "local": _DEP_NEW},
        "in-sync": {"upstream": _DEP_OLD, "local": _DEP_OLD},
        "judged-local-modified": {"upstream": _DEP_OLD, "local": _DEP_NEW, "judged": _judged_push(_DEP_NEW)},
        "judged-unpublished": {"manifest": False, "hash": None, "local": _DEP_NEW,
                               "judged": _judged_push(_DEP_NEW)},
    }


def _dep_fixture(path: Path, helper: dict):
    root, baseline, remote, commit = _v2_fixture(path, _dep_rows(helper))
    lock = _load_lock(root)
    if lock["files"][_DEP_HELPER]["status"] == "forked":
        lock["files"][_DEP_HELPER]["base"] = commit
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "fork base")
    return root, baseline












_RUN_PROOF = ".claude/tests/test_runtime_read.py"
_RUN_PROOF_JS = ".claude/tests/runtime_read_test.js"
_RUN_SIBLING = ".claude/tests/runtime_sibling.txt"
_RUN_FIXTURE = ".claude/tests/fixtures/runtime_data.txt"
_RUN_PY = (b"import os, sys\nHERE = os.path.dirname(os.path.abspath(__file__))\n"
           b"sys.exit(0 if os.path.exists(os.path.join(HERE, %s)) else 1)\n")
_RUN_JS = (b"const fs = require('fs'), path = require('path');\n"
           b"fs.readFileSync(path.join(__dirname, %s));\n")


def _runtime_proof_fixture(path: Path, proof: str, body: bytes, extra: dict[str, dict],
                           baseline_root: dict[str, bytes] | None = None):
    """A new proof row (no baseline copy) that reaches its dependency through a built path no static scan reads."""
    rows = {proof: {"manifest": False, "hash": None, "local": body, **extra.get(proof, {})}}
    rows.update({rel: row for rel, row in extra.items() if rel != proof})
    return _v2_fixture(path, rows, baseline_root=baseline_root)


def test_judge_push_refuses_a_proof_that_is_red_in_the_shipped_set() -> None:
    """A proof reading a never_ship fixture through a built path passes here and fails for a consumer."""
    cases = (
        (_RUN_PROOF, _RUN_PY % b'"fix" + "tures", "runtime_data.txt"'),
        (_RUN_PROOF_JS, _RUN_JS % b'"fix" + "tures", "runtime_data.txt"'),
    )
    for proof, body in cases:
        with _fixture() as path:
            root, baseline, _r, _c = _runtime_proof_fixture(path, proof, body, {})
            _write(root / _RUN_FIXTURE, b"data\n")
            _commit(root, "fixture")
            result = _run_baseline(root, baseline, "judge", proof, "--verdict", "push")
            out = _out(result)
            assert result.returncode == 1, (proof, out)
            assert proof in out and "shipped set" in out, (proof, out)
            assert "judged" not in _load_lock(root)["files"][proof], proof


def test_judge_push_leaves_a_proof_row_to_the_publish_ci_when_the_baseline_has_one() -> None:
    """A baseline that carries its CI workflow runs every shipped proof on the publish PR; the judge runs none of
    them here unless --run-proofs asks, so a judge of many proof rows costs no local proof time."""
    proof, body = _RUN_PROOF, _RUN_PY % b'"fix" + "tures", "runtime_data.txt"'
    ci = {".github/workflows/baseline.yml": b"name: baseline\n"}
    with _fixture() as path:
        root, baseline, _r, _c = _runtime_proof_fixture(path, proof, body, {}, baseline_root=ci)
        _write(root / _RUN_FIXTURE, b"data\n")
        _commit(root, "fixture")
        result = _run_baseline(root, baseline, "judge", proof, "--verdict", "push", "--run-proofs")
        assert result.returncode == 1 and "shipped set" in _out(result), _out(result)
        result = _run_baseline(root, baseline, "judge", proof, "--verdict", "push")
        out = _out(result)
        assert result.returncode == 0, out
        assert "shipped-set proof" not in out and "publish PR's CI" in out, out
        assert _load_lock(root)["files"][proof]["judged"]["verdict"] == "push"


def test_the_shipped_set_run_takes_its_timeout_from_the_runners_rule() -> None:
    """A slow proof the runner gives a `proof_timeouts` cap or a recorded-pass allowance gets the same time here,
    never a second constant that refuses a correct slow proof as red."""
    engine = _load_engine()
    ht = engine._harness_tests()
    proof = ".claude/tests/test_slow_proof.py"
    saved = dict(ht._PROOF_TIMEOUTS)
    durations = ht.durations_path
    with tempfile.TemporaryDirectory() as tmp:
        recorded = Path(tmp) / "durations.json"
        recorded.write_text(json.dumps({"test_slow_proof.py": 100}), encoding="utf-8")
        try:
            ht._PROOF_TIMEOUTS["test_slow_proof.py"] = 777
            assert engine._proof_timeout(proof) == 777
            ht._PROOF_TIMEOUTS.pop("test_slow_proof.py")
            ht.durations_path = lambda: str(recorded)
            assert engine._proof_timeout(proof) == ht._LOAD_FACTOR * 100
            assert engine._proof_timeout(".claude/tests/test_unrecorded.py") == ht._TIMEOUT_SEC
        finally:
            ht.durations_path = durations
            ht._PROOF_TIMEOUTS.clear()
            ht._PROOF_TIMEOUTS.update(saved)


def test_judge_push_allows_a_proof_green_in_the_shipped_set() -> None:
    """The same proof reading a file that ships (here a baseline row) passes."""
    cases = (
        (_RUN_PROOF, _RUN_PY % b'"runtime_sibling.txt"'),
        (_RUN_PROOF_JS, _RUN_JS % b'"runtime_sibling.txt"'),
    )
    for proof, body in cases:
        with _fixture() as path:
            root, baseline, _r, _c = _runtime_proof_fixture(
                path, proof, body, {_RUN_SIBLING: {"upstream": b"sibling\n"}})
            result = _run_baseline(root, baseline, "judge", proof, "--verdict", "push")
            assert result.returncode == 0, (proof, _out(result))
            assert _load_lock(root)["files"][proof]["judged"]["verdict"] == "push", proof


def test_judge_push_records_its_verdict_when_the_shipped_set_tree_is_still_held() -> None:
    """Windows refuses to remove a directory a scanner or a lingering child still holds (WinError 32). The
    shipped-set run's temporary tree is regenerable, so a held tree must not abort the judge: one held tree once
    stopped a 197-row judge before it wrote any verdict. The hold is planted as the rmdir Windows refused."""
    engine = _load_engine()
    with _fixture() as path:
        root, baseline, _r, _c = _runtime_proof_fixture(
            path, _RUN_PROOF, _RUN_PY % b'"runtime_sibling.txt"', {_RUN_SIBLING: {"upstream": b"sibling\n"}})
        real_rmdir = os.rmdir

        def held(target, *args, **kwargs):
            if os.path.basename(os.fspath(target)).startswith("shipped_set_"):
                raise PermissionError(32, "The process cannot access the file because it is being used by "
                                          "another process", os.fspath(target))
            return real_rmdir(target, *args, **kwargs)

        saved_env, saved_cwd, env = dict(os.environ), os.getcwd(), _env(root)
        try:
            os.environ.clear()
            os.environ.update(env)
            where = engine._shipped_root()
            # Another case process may hold a live shipped-set tree in this folder: the cleanup removes only
            # the trees this case made, never every name that appeared while it ran.
            sibling = where / "shipped_set_sibling"
            sibling.mkdir(exist_ok=True)
            (sibling / "keep.txt").write_text("x", encoding="utf-8")
            made = []
            real_mkdtemp = tempfile.mkdtemp

            def recording_mkdtemp(*args, **kwargs):
                created = real_mkdtemp(*args, **kwargs)
                made.append(created)
                return created

            os.chdir(root)
            os.rmdir = held
            tempfile.mkdtemp = recording_mkdtemp
            try:
                code = engine.main(["judge", _RUN_PROOF, "--verdict", "push", "--baseline-dir", str(baseline)])
            except SystemExit as exc:
                code = exc.code
        finally:
            tempfile.mkdtemp = real_mkdtemp
            os.rmdir = real_rmdir
            os.chdir(saved_cwd)
            os.environ.clear()
            os.environ.update(saved_env)
            for left in made:
                if Path(left).parent == where:
                    shutil.rmtree(left, ignore_errors=True)
        assert code in (0, None), code
        assert sibling.is_dir(), "the cleanup removed another case's shipped-set tree"
        shutil.rmtree(sibling, ignore_errors=True)
        assert _load_lock(root)["files"][_RUN_PROOF]["judged"]["verdict"] == "push"


def test_merge3_returns_its_merge_when_its_temporary_tree_is_still_held() -> None:
    """The three-way merge's scratch tree is regenerable too; a held tree must not abort the pull that merges."""
    engine = _load_engine()
    real_rmdir = os.rmdir

    def held(target, *args, **kwargs):
        if os.path.basename(os.fspath(target)).startswith("merge3_"):
            raise PermissionError(32, "The process cannot access the file because it is being used by another "
                                      "process", os.fspath(target))
        return real_rmdir(target, *args, **kwargs)

    before = set(Path(tempfile.gettempdir()).glob("merge3_*"))
    os.rmdir = held
    try:
        merged, conflicts = engine._merge3("a\nb\nc\n", "a\nb\nc\n", "a\nb\nC\n")
    finally:
        os.rmdir = real_rmdir
        for left in set(Path(tempfile.gettempdir()).glob("merge3_*")) - before:
            shutil.rmtree(left, ignore_errors=True)
    assert (merged, conflicts) == ("a\nb\nC\n", 0), (merged, conflicts)


def test_the_shipped_set_reads_the_pushed_rows_once_per_judge_call() -> None:
    """Each proof row builds its own shipped set, but the rows being pushed are the same for all of them: one git
    read per pushed row per proof row made a 226-row judge spawn git tens of thousands of times before any proof ran."""
    engine = _load_engine()
    rows = [".claude/tests/r%d.txt" % n for n in range(5)]
    reads = []
    real_contents, real_items = engine._git_contents, engine._manifest_items_v2
    engine._git_contents = lambda _root, rels: reads.append(list(rels)) or {rel: b"x\n" for rel in rels}
    engine._manifest_items_v2 = lambda _source: {}
    try:
        with _fixture() as path:
            for relpath in rows[:2]:
                with tempfile.TemporaryDirectory() as tree:
                    engine._shipped_tree(Path(path), relpath, b"x\n", {"files": {}}, None,
                                         {rel: "sha" for rel in rows}, None, Path(tree))
                    assert all((Path(tree) / rel).is_file() for rel in rows)
    finally:
        engine._git_contents, engine._manifest_items_v2 = real_contents, real_items
    assert len(reads) == 1 and sorted(reads[0]) == rows, reads


def _planted_launch(ht, answer):
    """Plant the runner's launch seam: `answer(rel, root, timeout)` is a status or an `AttemptResult`; the planted
    function records each call as (relpath in its tree, root, timeout)."""
    calls = []
    saved = ht.run_proof

    def run_proof(path, timeout=None, root=None, **_kw):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        calls.append((rel, root, timeout))
        result = answer(rel, root, timeout)
        return result if not isinstance(result, str) else ht._attempt.AttemptResult(
            result, 0.0, "" if result == "pass" else "FAIL " + rel, timeout=False)
    ht.run_proof = run_proof
    return calls, lambda: setattr(ht, "run_proof", saved)


def test_the_shipped_set_proofs_run_side_by_side_and_only_a_red_reruns_alone() -> None:
    """A judge call's proof rows run at once, one tree per layer and a line per start; a green there stands, and a
    red reruns alone before it refuses."""
    import threading
    import time
    engine = _load_engine()
    ht = engine._harness_tests()
    proofs = [".claude/tests/test_a.py", ".claude/tests/test_b.py", ".claude/tests/test_c.py"]
    lock = {"files": {rel: {"layer": "pure"} for rel in proofs}}
    trees, live, peak, guard, ran_alone = [], [0], [0], threading.Lock(), []

    def first(rel, _root, _timeout):
        with guard:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.3)
        with guard:
            live[0] -= 1
        return "fail" if rel.endswith("test_b.py") else "pass"
    calls, unplant = _planted_launch(ht, first)
    saved = (engine._shipped_tree, engine._row_bytes)
    engine._shipped_tree = lambda *a: trees.append(a[1])
    engine._row_bytes = lambda _root, _commit, rels: {rel: b"x\n" for rel in rels}
    slots = tempfile.mkdtemp(prefix="bs_slots_")
    # Extra lanes come from HARNESS_MACHINE_ROOT, which a slot-run proof inherits: unplanted, a busy machine runs
    # the three proofs one at a time.
    env = {"HARNESS_SLOT_DIR": slots, "HARNESS_MACHINE_ROOT": slots, "HARNESS_MACHINE_SLOTS": "3"}
    old_env = {k: os.environ.get(k) for k in (*env, "HARNESS_SLOT_BUDGET")}
    os.environ.update(env)
    os.environ.pop("HARNESS_SLOT_BUDGET", None)
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            engine._prerun_shipped_proofs(Path("."), proofs, lock, object(), {rel: "sha" for rel in proofs}, None)
            unplant()
            calls, unplant = _planted_launch(ht, lambda rel, _root, _timeout: ran_alone.append(rel) or "fail")
            engine._shipped_tree = lambda *a: None
            engine._refuse_proof_red_in_shipped_set(Path("."), proofs[0], b"x\n", lock, object(), {}, None)
            try:
                engine._refuse_proof_red_in_shipped_set(Path("."), proofs[1], b"x\n", lock, object(), {}, None)
                refused = False
            except engine.BaselineError:
                refused = True
    finally:
        unplant()
        engine._shipped_tree, engine._row_bytes = saved
        engine._SHIPPED_RUNS.clear()
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    out = err.getvalue()
    assert len(trees) == 1, trees
    assert peak[0] > 1, peak
    assert out.count("judge: shipped-set proof ") >= 3, out
    assert ran_alone == [proofs[1]] and refused, (ran_alone, refused)


def test_the_judge_launches_through_the_runners_attempt_in_the_shipped_tree() -> None:
    """The judge has no launcher of its own: each run is the runner's launch, rooted in the shipped tree, with the
    runner's timeout, and a rerun after a timeout gets the runner's longer retry timeout."""
    engine = _load_engine()
    ht = engine._harness_tests()
    proof = ".claude/tests/test_unrecorded_proof.py"
    lock = {"files": {proof: {"layer": "pure"}}}
    timed_out = ht._attempt.AttemptResult("fail", 1.0, "TIMEOUT after 9s", timeout=True)
    calls, unplant = _planted_launch(ht, lambda rel, _root, _timeout: timed_out if len(calls) == 1 else "pass")
    saved = (engine._shipped_tree, engine._row_bytes)
    engine._shipped_tree = lambda *a: None
    engine._row_bytes = lambda _root, _commit, rels: {rel: b"x\n" for rel in rels}
    slots = tempfile.mkdtemp(prefix="bs_slots_")
    env = {"HARNESS_SLOT_DIR": slots, "HARNESS_MACHINE_ROOT": slots, "HARNESS_MACHINE_SLOTS": "2"}
    old_env = {k: os.environ.get(k) for k in (*env, "HARNESS_SLOT_BUDGET")}
    os.environ.update(env)
    os.environ.pop("HARNESS_SLOT_BUDGET", None)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            engine._prerun_shipped_proofs(Path("."), [proof], lock, object(), {proof: "sha"}, None)
            engine._refuse_proof_red_in_shipped_set(Path("."), proof, b"x\n", lock, object(), {}, None)
    finally:
        unplant()
        engine._shipped_tree, engine._row_bytes = saved
        engine._SHIPPED_RUNS.clear()
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert [(rel, timeout) for rel, _root, timeout in calls] == [
        (proof, ht._TIMEOUT_SEC), (proof, ht._TIMEOUT_SEC * ht._LOAD_FACTOR)], calls
    assert all(root and os.path.basename(root).startswith("shipped_set_") for _rel, root, _t in calls), calls


def test_a_shipped_set_red_reruns_in_one_lane_beside_other_work() -> None:
    """A red side by side reruns to tell load from a defect, in one lane at the runner's retry timeout, as the
    runner's own confirmations do: it never takes the whole machine, so other work keeps its lanes."""
    engine = _load_engine()
    ht = engine._harness_tests()
    rel = ".claude/tests/test_b.py"
    slots = tempfile.mkdtemp(prefix="bs_slots_")
    env = {"HARNESS_SLOT_DIR": slots, "HARNESS_MACHINE_ROOT": slots, "HARNESS_MACHINE_SLOTS": "3"}
    old_env = {k: os.environ.get(k) for k in (*env, "HARNESS_SLOT_BUDGET")}
    probe = ("import sys, time; sys.path.insert(0, sys.argv[1]); import machine_slots as m; "
             "held = m.take(folder=sys.argv[2], deadline=time.time(), inherit=False); "
             "print('free' if held else 'held'); m.release_all(held or [])")
    seen = []

    def beside(_rel, _root, _timeout):
        out = subprocess.run([sys.executable, "-c", probe, str(ENGINE.parent), slots], capture_output=True,
                             text=True, env=dict(os.environ), timeout=60)
        seen.append(out.stdout.strip() or out.stderr.strip()[-300:])
        return "pass"
    calls, unplant = _planted_launch(ht, beside)
    saved = (engine._shipped_tree, engine._consumer_checkout)
    engine._shipped_tree = lambda *a: None
    engine._consumer_checkout = lambda _tree: None
    engine._SHIPPED_RUNS[rel] = ht._attempt.AttemptResult("fail", 1.0, "FAIL b")
    os.environ.update(env)
    os.environ.pop("HARNESS_SLOT_BUDGET", None)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            engine._refuse_proof_red_in_shipped_set(Path("."), rel, b"x\n", {"files": {}}, object(), {}, None)
    finally:
        unplant()
        engine._shipped_tree, engine._consumer_checkout = saved
        engine._SHIPPED_RUNS.clear()
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert seen == ["free"], seen


def test_the_shipped_set_is_built_outside_the_system_temp_folder() -> None:
    """The shell guard allows a recursive delete anywhere below the system temp folder; a consumer's checkout is not
    there, so a tree built in temp reads allow where every consumer's copy denies. Temp and home are planted apart:
    a clean runner's home sits inside its temp root."""
    engine = _load_engine()
    base = Path(tempfile.mkdtemp(prefix="bs_shipped_root_"))
    planted_temp, planted_home = base / "temp", base / "home"
    planted_temp.mkdir()
    planted_home.mkdir()
    saved_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
    saved_tempdir = tempfile.tempdir
    os.environ.update({"HOME": str(planted_home), "USERPROFILE": str(planted_home)})
    tempfile.tempdir = str(planted_temp)
    try:
        root = os.path.normcase(os.path.realpath(engine._shipped_root()))
        temp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    finally:
        tempfile.tempdir = saved_tempdir
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    assert not (root + os.sep).startswith(temp + os.sep), (root, temp)


def test_a_shipped_set_proof_that_outlives_its_timeout_ends_with_every_process_it_started() -> None:
    """A proof the judge times out can leave a child holding its output pipe (a case pool's workers): a piped run
    then waits for that child, and a 226-row judge hung 40 minutes on three such workers."""
    engine = _load_engine()
    with tempfile.TemporaryDirectory() as tree:
        proof = Path(tree) / ".claude" / "tests" / "test_holds.py"
        proof.parent.mkdir(parents=True)
        ended = Path(tree) / "child.ended"
        child = "import time; time.sleep(60); open(%r, 'w').close()" % ended.as_posix()
        proof.write_text("import subprocess, sys, time\n"
                         "subprocess.Popen([sys.executable, '-c', %r])\n"
                         "time.sleep(60)\n" % child, encoding="utf-8")
        real = engine._proof_timeout
        engine._proof_timeout = lambda _path, _timed_out=False: 3
        try:
            result = engine._judge_proof(".claude/tests/test_holds.py", Path(tree))
        finally:
            engine._proof_timeout = real
        waited = ended.exists()
    assert result.timeout and result.status == "fail", result
    assert not waited, "the judge waited for the proof's child to end on its own"


def test_the_shipped_set_is_a_committed_checkout_like_a_consumers() -> None:
    """A consumer holds the shipped files in a git checkout; a git-aware guard read the bare tree as no repository and
    allowed a delete a consumer's copy denies."""
    engine = _load_engine()
    with tempfile.TemporaryDirectory() as tree:
        (Path(tree) / ".claude").mkdir()
        (Path(tree) / ".claude" / "a.txt").write_text("a\n", encoding="utf-8")
        engine._consumer_checkout(Path(tree))
        listed = subprocess.run(["git", "-C", tree, "ls-files"], capture_output=True, text=True).stdout.split()
        dirty = subprocess.run(["git", "-C", tree, "status", "--porcelain"], capture_output=True, text=True).stdout
    assert listed == [".claude/a.txt"] and dirty == "", (listed, dirty)


def test_judge_push_counts_a_sibling_judged_push_in_the_same_call_as_shipped() -> None:
    sibling = ".claude/tests/runtime_new_sibling.txt"
    with _fixture() as path:
        root, baseline, _r, _c = _runtime_proof_fixture(
            path, _RUN_PROOF, _RUN_PY % b'"runtime_new_sibling.txt"',
            {sibling: {"manifest": False, "hash": None, "local": b"new\n"}})
        result = _run_baseline(root, baseline, "judge", _RUN_PROOF, sibling, "--verdict", "push")
        assert result.returncode == 0, _out(result)


def _shipped_citer_rows(helper: dict, *, baseline_cites: bool) -> dict[str, dict]:
    # The citer ships (a baseline copy exists); its local copy always differs by one line.
    old = _DEP_CITES if baseline_cites else b"Run nothing.\n"
    return {
        _DEP_CITER: {"upstream": old, "local": _DEP_CITES + b"More.\n"},
        _DEP_HELPER: helper,
    }












_CLOSURE_B = ".claude/tools/dep_b.py"
_CLOSURE_A_OLD = b"h = 0\n"
_CLOSURE_A_NEW = b"import dep_b\nh = 1\n"


def _closure_fixture(path: Path, *, clean: bool):
    rows = _dep_rows({"upstream": _CLOSURE_A_OLD, "local": _CLOSURE_A_OLD if clean else _CLOSURE_A_NEW})
    rows[_DEP_CITER] = {"upstream": _DEP_CITES if clean else b"Old.", "local": _DEP_CITES, "judged": _judged_push(_DEP_CITES)}
    rows[_CLOSURE_B] = {"status": "local", "manifest": False, "local": b"b = 1\n"}
    root, baseline, _r, _c = _v2_fixture(path, rows)
    peer = None
    if clean:
        _git(root, "commit", "-q", "--allow-empty", "-m", "noop")
        peer = _head(root)
    else:
        _write(root / _DEP_HELPER, _CLOSURE_A_NEW + b"# peer edit\n")
        peer = _commit(root, "peer edits the helper")
    _write(root / _DEP_CITER, _DEP_CITES + b"More.\n")
    head = _commit(root, "edit citer")
    return root, baseline, peer, head


def test_closure_names_the_whole_chain_the_backlog_and_a_peer_commit_in_one_report() -> None:
    with _fixture() as path:
        root, baseline, peer, head = _closure_fixture(path, clean=False)
        result = _run_baseline(root, baseline, "closure", _DEP_CITER, "--carry", f"{peer}..{head}")
        out = _out(result)
        assert result.returncode == 0, out
        lines = out.splitlines()
        assert any(line.startswith("dependency:") and _DEP_HELPER in line and _DEP_CITER in line for line in lines), out
        assert any(line.startswith("dependency:") and _CLOSURE_B in line and _DEP_HELPER in line for line in lines), out
        assert any(line.startswith("backlog:") for line in lines), out
        assert any(line.startswith("since baseline copy:") and _DEP_HELPER in line and peer[:7] in line
                   for line in lines), out
        assert _branch_sha(root) == head


def test_closure_prints_a_project_layer_dependency_and_does_not_walk_it() -> None:
    with _fixture() as path:
        rows = _dep_rows({"status": "local", "layer": "project", "manifest": False,
                          "local": b"import dep_b\nh = 1\n"})
        rows[_DEP_CITER]["judged"] = _judged_push(_DEP_CITES)
        rows[_CLOSURE_B] = {"status": "local", "manifest": False, "local": b"b = 1\n"}
        root, baseline, _r, _c = _v2_fixture(path, rows)
        base = _head(root)
        _write(root / _DEP_CITER, _DEP_CITES + b"More.\n")
        head = _commit(root, "edit citer")
        result = _run_baseline(root, baseline, "closure", _DEP_CITER, "--carry", f"{base}..{head}")
        out = _out(result)
        assert result.returncode == 0, out
        lines = out.splitlines()
        assert any(line.startswith("dependency:") and _DEP_HELPER in line and _DEP_CITER in line for line in lines), out
        assert not any(line.startswith("dependency:") and _CLOSURE_B in line for line in lines), out


def test_closure_prints_no_dependency_or_peer_line_for_a_clean_row() -> None:
    with _fixture() as path:
        root, baseline, peer, head = _closure_fixture(path, clean=True)
        result = _run_baseline(root, baseline, "closure", _DEP_CITER, "--carry", f"{peer}..{head}")
        out = _out(result)
        assert result.returncode == 0, out
        assert not [line for line in out.splitlines() if line.startswith(("dependency:", "since baseline copy:"))], out


def test_carry_refuses_a_row_whose_dependency_is_local() -> None:
    with _fixture() as path:
        rows = _dep_rows(_dep_helpers()["local"])
        rows[_DEP_CITER]["judged"] = _judged_push(_DEP_CITES)
        root, baseline, _r, _c = _v2_fixture(path, rows)
        base = _head(root)
        _write(root / _DEP_CITER, _DEP_CITES + b"More.\n")
        _commit(root, "edit citer")
        result = _run_baseline(root, baseline, "judge", _DEP_CITER, "--carry", f"{base}..{_head(root)}")
        out = _out(result)
        assert result.returncode == 1, out
        assert _DEP_HELPER in out and "local" in out and f"judge {_DEP_HELPER} --verdict push" in out, out
        assert _load_lock(root)["files"][_DEP_CITER]["judged"]["sha"] == _sha(_DEP_CITES)


def test_carry_refuses_a_new_tool_whose_proof_is_local() -> None:
    with _fixture() as path:
        tool, proof = ".claude/tools/fresh.py", ".claude/tests/test_fresh.py"
        rows = _proof_rows((tool, "local", b"x = 1\n"), (proof, "local", b"pass\n"))
        rows[tool]["judged"] = _judged_push(b"x = 1\n")
        root, baseline, _r, _c = _v2_fixture(path, rows)
        base = _head(root)
        _write(root / tool, b"x = 2\n")
        _commit(root, "edit tool")
        result = _run_baseline(root, baseline, "judge", tool, "--carry", f"{base}..{_head(root)}")
        assert result.returncode == 1, _out(result)
        assert "shipped proof" in _out(result), _out(result)
        assert _load_lock(root)["files"][tool]["judged"]["sha"] == _sha(b"x = 1\n")


def test_carry_refuses_a_citer_whose_named_dependency_is_not_carried() -> None:
    # A named dependency judged push at an older blob, which this range does not carry, must not pass the
    # citer's S-deps check: it is not being pushed at its current sha.
    with _fixture() as path:
        rows = _dep_rows(_dep_helpers()["local"])
        rows[_DEP_CITER]["judged"] = _judged_push(_DEP_CITES)
        rows[_DEP_HELPER]["judged"] = _judged_push(_DEP_OLD)
        root, baseline, _r, _c = _v2_fixture(path, rows)
        base = _head(root)
        _write(root / _DEP_CITER, _DEP_CITES + b"More.\n")
        _commit(root, "edit citer")
        result = _run_baseline(root, baseline, "judge", _DEP_CITER, _DEP_HELPER, "--carry", f"{base}..{_head(root)}")
        assert result.returncode == 1, _out(result)
        assert _DEP_HELPER in _out(result), _out(result)


def test_dependency_check_failure_refuses_the_push() -> None:
    # An unreadable dependency scan must refuse, never let the citer pass unchecked.
    sys.path.insert(0, str(ENGINE.parent))
    import baseline_sync as bs
    real = bs.layer_closure.row_dependencies

    def unreadable(*_args, **_kwargs):
        raise OSError("planted unreadable manifest")

    bs.layer_closure.row_dependencies = unreadable
    try:
        try:
            bs._refuse_unshipped_dependencies(Path("."), _DEP_CITER, _DEP_CITES, {"files": {}}, None, {}, None)
        except bs.BaselineError as exc:
            assert "dependency check failed" in str(exc), str(exc)
            return
        raise AssertionError("an unreadable dependency scan passed the push")
    finally:
        bs.layer_closure.row_dependencies = real


def test_unproven_tools_binds_every_tool_in_one_scan() -> None:
    engine = _load_engine()
    catalog = engine._proof_catalog()
    names = ("alpha", "beta", "gamma")
    with _fixture() as path:
        for name in names:
            _write(path / ".claude" / "tools" / (name + ".py"), b"x = 1\n")
        _write(path / ".claude" / "tests" / "test_alpha.py", b"pass\n")
        files = {".claude/tools/%s.py" % n: {"status": "tracked"} for n in names}
        files[".claude/tests/test_alpha.py"] = {"status": "tracked"}
        calls = {"discover": 0}
        real = catalog.discover

        def counted(*a, **k):
            calls["discover"] += 1
            return real(*a, **k)

        catalog.discover = counted
        try:
            got = engine.unproven_tools(path, files, list(files))
        finally:
            catalog.discover = real
        assert calls["discover"] == 1, calls
        assert got == [".claude/tools/beta.py", ".claude/tools/gamma.py"], got


def test_unproven_tools_reads_a_loss_floor_row_as_the_proof_of_a_floor_module() -> None:
    engine = _load_engine()
    with _fixture() as path:
        _write(path / ".claude" / "hooks" / "kill_guard.py", b"x = 1\n")
        _write(path / ".claude" / "hooks" / "unrelated_guard.py", b"x = 2\n")
        _write(path / ".claude" / "tests" / "floor" / "test_floor_kill.py", b"pass\n")
        files = {rel: {"status": "tracked", "layer": "pure"} for rel in (
            ".claude/hooks/kill_guard.py", ".claude/hooks/unrelated_guard.py", ".claude/tests/floor/test_floor_kill.py")}
        assert engine.unproven_tools(path, files, list(files)) == [".claude/hooks/unrelated_guard.py"]


def test_unproven_tools_never_reads_a_frozen_fixture_copy_as_a_tool() -> None:
    engine = _load_engine()
    frozen = ".claude/tests/fixtures/evidence/tree/.claude/hooks/frozen_guard.py"
    with _fixture() as path:
        _write(path / frozen, b"x = 1\n")
        files = {frozen: {"status": "tracked", "layer": "pure"}}
        assert engine.unproven_tools(path, files, list(files)) == []


def test_unproven_tools_never_reads_a_deleted_tool_awaiting_its_delete_publish() -> None:
    engine = _load_engine()
    gone = ".claude/tools/gone_probe.py"
    with _fixture() as path:
        files = {gone: {"status": "tracked", "layer": "pure", "judged": {"verdict": "push", "deleted": "abc"}}}
        assert engine.unproven_tools(path, files, list(files)) == []


def _held_proof_rows(proofs: dict[str, tuple[str, dict]], tools: dict[str, str]):
    """`_v2_fixture` rows: tool rows (`tools`: path -> status) and local proof rows (`proofs`: path -> (body, judged))."""
    rows = {}
    for rel, status in tools.items():
        rows[rel] = {"status": status, "manifest": status == "tracked", "local": b"x = 1\n", "upstream": b"x = 1\n"}
        if status == "local":
            rows[rel]["judged"] = {"sha": _sha(b"x = 1\n")}
    for rel, (body, judged) in proofs.items():
        rows[rel] = {"status": "local", "manifest": False, "local": body, "judged": judged}
    return rows


def test_a_local_proof_whose_subjects_all_ship_is_listed_until_a_verdict_settles_it() -> None:
    """A proof held local while its subjects ship surfaces in `triage` and `check --strict` as facts (the proof,
    its subjects and their status); a keep-local verdict on its current content, a local subject, or a proof
    that ships settles it. The tool never decides ship or keep, all from planted facts."""
    engine = _load_engine()
    T, P = ".claude/tools/", ".claude/tests/"
    body = b"pass\n"
    held, kept, local_subject, mixed = (P + "test_alpha_held.py", P + "test_beta_kept.py",
                                        P + "test_gamma_local.py", P + "test_delta_mixed.py")
    alpha, beta, gamma, delta, delta_mixed = (T + "alpha.py", T + "beta.py", T + "gamma.py",
                                              T + "delta.py", T + "delta_mixed.py")
    judged = {"sha": _sha(body)}
    files = {alpha: b"x = 1\n", beta: b"x = 1\n", gamma: b"x = 1\n", delta: b"x = 1\n",
             delta_mixed: b"x = 1\n", held: body, kept: body, local_subject: body, mixed: body,
             P + "test_alpha_shipped.py": body}
    lock_files = {
        alpha: {"status": "tracked", "layer": "pure"},
        beta: {"status": "tracked", "layer": "pure"},
        gamma: {"status": "local", "layer": "pure", "judged": {"sha": _sha(b"x = 1\n")}},
        delta: {"status": "tracked", "layer": "pure"},
        delta_mixed: {"status": "local", "layer": "pure", "judged": {"sha": _sha(b"x = 1\n")}},
        held: {"status": "local", "layer": "pure", "judged": dict(judged)},
        kept: {"status": "local", "layer": "pure", "judged": {**judged, "verdict": "keep-local"}},
        local_subject: {"status": "local", "layer": "pure", "judged": dict(judged)},
        mixed: {"status": "local", "layer": "pure", "judged": dict(judged)},
        P + "test_alpha_shipped.py": {"status": "tracked", "layer": "pure"},
    }
    pin = "a" * 40
    manifest_paths = [alpha, beta, delta, P + "test_alpha_shipped.py"]
    source_rows = {alpha: b"x = 1\n", beta: b"x = 1\n", delta: b"x = 1\n", P + "test_alpha_shipped.py": body}
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files=files, lock=_planted_lock(pin, lock_files))
        source = _table_source(engine, pin, {
            "rows": source_rows, "manifest": {path: {"layer": "pure"} for path in manifest_paths}})
        lock = _read_table_lock(root)
        with _planted_reads(engine, committed=files, source=source):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = engine.v2_triage(root, lock, source, 50, True, None)
            assert code == 0, out.getvalue()
            listed = {row["relpath"]: row for row in json.loads(out.getvalue())}
            assert set(listed) == {held}, set(listed)
            assert listed[held]["subjects"] == [{"tool": alpha, "status": "tracked"}], listed[held]
            strict_out = io.StringIO()
            with contextlib.redirect_stdout(strict_out):
                strict = engine.v2_check(root, lock, source, False, ["pure", "coding", "godot"], strict=True)
            text = strict_out.getvalue()
            assert strict == 1 and ("held-proof: " + held + " (subjects: " + alpha + " tracked)") in text, text
            for quiet in (kept, local_subject, mixed):
                assert ("needs-judgment: " + quiet) not in text, quiet


def test_judging_a_held_proof_keep_local_settles_it_and_shipping_it_removes_it() -> None:
    """`classify --status local` prints the facts as the row lands local; `judge --verdict keep-local` records
    the decision the row's status alone cannot say, so the row never lists again until its content moves;
    `classify --status tracked` ships it instead, all from planted facts."""
    engine = _load_engine()
    T, P = ".claude/tools/", ".claude/tests/"
    body, edited = b"pass\n", b"pass  # edited\n"
    alpha = T + "alpha.py"
    kept, shipped = P + "test_alpha_kept.py", P + "test_alpha_shipped.py"
    pin = "a" * 40
    files = {alpha: b"x = 1\n", kept: body, shipped: body}
    with tempfile.TemporaryDirectory() as tmp:
        root = _planted_root(Path(tmp), files=files,
                             lock=_planted_lock(pin, {alpha: {"status": "tracked", "layer": "pure"}}))
        source = _table_source(engine, pin, {
            "rows": {alpha: b"x = 1\n"}, "manifest": {alpha: {"layer": "pure"}}})

        def call(fn, committed=None):
            return _call_planted(engine, root, fn, case={},
                                 committed=committed if committed is not None else files, source=source)

        code, exc, out = call(lambda: engine.v2_classify(root, [kept, shipped], "local", None, None, False, None))
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        for rel in (kept, shipped):
            assert f"held-proof: {rel} (subjects: {alpha} tracked)" in out, out
        lock = _read_table_lock(root)
        out = io.StringIO()
        with _planted_reads(engine, committed=files, source=source):
            with contextlib.redirect_stdout(out):
                code = engine.v2_triage(root, lock, source, 20, True, None)
        listed = {row["relpath"] for row in json.loads(out.getvalue())}
        assert code == 0 and listed == {kept, shipped}, listed

        code, exc, out = call(lambda: engine.v2_judge(root, [kept], "keep-local", False, False, False))
        assert exc is None and code == 0 and "no change" not in out.lower(), (type(exc).__name__, str(exc), out)
        row = _read_table_lock(root)["files"][kept]
        assert row["status"] == "local" and row["judged"] == {"sha": _sha(body), "verdict": "keep-local"}, row

        code, exc, out = call(lambda: engine.v2_classify(root, [shipped], "tracked", None, None, True, None))
        assert exc is None and code == 0, (type(exc).__name__, str(exc))
        lock = _read_table_lock(root)
        out = io.StringIO()
        with _planted_reads(engine, committed=files, source=source):
            with contextlib.redirect_stdout(out):
                code = engine.v2_triage(root, lock, source, 20, True, None)
        after = {row["relpath"]: row for row in json.loads(out.getvalue())}
        assert code == 0 and set(after) == {shipped} and after[shipped]["status"] == "tracked" \
            and after[shipped]["subjects"] == [], after

        code, exc, out = call(lambda: engine.v2_judge(root, [kept], "keep-local", False, False, False))
        assert exc is None and code == 0 and out.lower().count("no change") == 1, out

        _write(root / kept, edited)
        edited_files = {**files, kept: edited}
        lock = _read_table_lock(root)
        out = io.StringIO()
        with _planted_reads(engine, committed=edited_files, source=source):
            with contextlib.redirect_stdout(out):
                code = engine.v2_triage(root, lock, source, 20, True, None)
        again = {row["relpath"]: row for row in json.loads(out.getvalue())}
        assert code == 0 and set(again) == {kept, shipped} and again[kept]["subjects"], again


def test_new_tool_with_a_row_less_proof_judged_push_in_this_call_publishes() -> None:
    engine = _load_engine()
    with _fixture() as path:
        _write(path / ".claude" / "tools" / "gamma.py", b"x = 1\n")
        _write(path / ".claude" / "tests" / "test_gamma.py", b"pass\n")
        proof = ".claude/tests/test_gamma.py"
        with _planted_reads(engine, source=None):
            engine._refuse_unproven_new_tool(path, {}, ".claude/tools/gamma.py", {proof: "sha"},
                                             {proof: "push"}, None)
            try:
                engine._refuse_unproven_new_tool(path, {}, ".claude/tools/gamma.py", {proof: "sha"}, {}, None)
            except engine.BaselineError:
                pass
            else:
                raise AssertionError("an unjudged row-less proof must not prove a new tool")


def _stub_runs(outcomes, batch_stdout=b"deadbeef commit\n"):
    """A subprocess.run stub replaying (returncode, stderr) outcomes; records each argv.

    The resolve query is one `cat-file --batch-check`; it answers with `batch_stdout` because the
    resolver reads the pinned sha and type from that line."""
    calls = []

    def _run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        code, err = outcomes[min(len(calls), len(outcomes)) - 1]
        stdout = batch_stdout if "cat-file" in cmd else b"deadbeef\n"
        return subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr=err)

    return _run, calls


def _resolve_with(outcomes, batch_stdout=b"deadbeef commit\n"):
    from unittest import mock
    engine = _load_engine()
    run, calls = _stub_runs(outcomes, batch_stdout)
    err = io.StringIO()
    with mock.patch.object(engine, "NETWORK_RETRY_DELAYS", (0, 0), create=True), \
            mock.patch.object(subprocess, "run", run), contextlib.redirect_stderr(err):
        try:
            pinned, failure = engine._resolve_default(Path("cache"), "repo", "main"), None
        except engine.BaselineError as exc:
            pinned, failure = None, exc
    return engine, calls, err.getvalue(), pinned, failure


def test_fetch_retries_a_connection_reset_then_succeeds() -> None:
    _engine, calls, err, pinned, exc = _resolve_with([(128, _RESET_STDERR), (0, b""), (0, b"")])
    assert exc is None, "a single reset must not fail the fetch: %s" % exc
    fetches = [c for c in calls if "fetch" in c]
    assert len(fetches) == 2, calls
    assert "retry" in err and "Connection was reset" in err, err


def test_fetch_does_not_retry_repository_not_found() -> None:
    _engine, calls, _err, _pinned, exc = _resolve_with(
        [(128, b"remote: Repository not found.\nfatal: repository 'x' not found\n")])
    assert exc is not None, exc
    assert len([c for c in calls if "fetch" in c]) == 1, calls


def test_a_non_network_subcommand_is_not_retried_on_reset_looking_stderr() -> None:
    from unittest import mock
    engine = _load_engine()
    run, calls = _stub_runs([(128, _RESET_STDERR)])
    with mock.patch.object(engine, "NETWORK_RETRY_DELAYS", (0, 0), create=True), \
            mock.patch.object(subprocess, "run", run):
        result = engine._git(Path("cache"), ["cat-file", "-e", "abc"], check=False)
    assert result.returncode == 128 and len(calls) == 1, calls


def test_three_transient_fetch_failures_raise_the_existing_error() -> None:
    _engine, calls, _err, _pinned, exc = _resolve_with([(128, _RESET_STDERR)])
    assert exc is not None and str(exc).startswith("could not fetch baseline ref main: "), exc
    assert "Connection was reset" in str(exc), exc
    assert len(calls) == 3, calls


def test_one_batch_check_resolves_the_fetched_commit_and_proves_it_readable() -> None:
    """The engine prologue paid two spawns for these facts: `rev-parse FETCH_HEAD^{commit}` then
    `cat-file -e <pin>^{commit}`. One `cat-file --batch-check` answers both."""
    _engine, calls, _err, pinned, exc = _resolve_with([(0, b"")])
    assert exc is None, exc
    assert pinned == "deadbeef", pinned
    queries = [c for c in calls if "cat-file" in c]
    assert len(queries) == 1 and "--batch-check" in " ".join(queries[0]), calls
    assert not [c for c in calls if "rev-parse" in c or "-e" in c], calls


def test_a_fetched_commit_the_object_store_lacks_names_the_ref() -> None:
    _engine, _calls, _err, pinned, exc = _resolve_with(
        [(0, b"")], batch_stdout=b"FETCH_HEAD^{commit} missing\n")
    assert pinned is None and exc is not None, (pinned, exc)
    assert str(exc) == "could not resolve baseline ref main", exc


def test_fetch_does_not_retry_a_permanent_tls_certificate_failure() -> None:
    for text in (b"SSL certificate problem: unable to get local issuer certificate",
                 b"SSL certificate problem: certificate verify failed"):
        err = b"fatal: unable to access 'https://example.invalid/x.git/': " + text + b"\n"
        _engine, calls, _err, _pinned, exc = _resolve_with([(128, err)])
        assert exc is not None and "could not fetch baseline ref main" in str(exc), exc
        assert len([c for c in calls if "fetch" in c]) == 1, calls


def test_fetch_still_retries_a_transient_tls_failure() -> None:
    for text in (b"Recv failure: SSL_ERROR_SYSCALL", b"OpenSSL SSL_read: Connection was reset, errno 10054",
                 b"OpenSSL SSL_read: SSL_ERROR_SYSCALL, errno 104"):
        err = b"fatal: unable to access 'https://example.invalid/x.git/': " + text + b"\n"
        _engine, calls, _err, _pinned, exc = _resolve_with([(128, err), (0, b""), (0, b"")])
        assert exc is None, (text, exc)
        assert len([c for c in calls if "fetch" in c]) == 2, (text, calls)


def test_clone_retries_a_reset_then_succeeds() -> None:
    from unittest import mock
    engine = _load_engine()
    run, calls = _stub_runs([(128, _RESET_STDERR), (0, b"")])
    with mock.patch.object(engine, "NETWORK_RETRY_DELAYS", (0, 0), create=True), \
            mock.patch.object(subprocess, "run", run), contextlib.redirect_stderr(io.StringIO()):
        engine._clone_no_checkout("https://example.invalid/x.git", Path(tempfile.gettempdir()) / "nr-clone-x")
    assert len(calls) == 2, calls


def test_network_retry_converts_a_timeout_into_a_retryable_failure() -> None:
    from unittest import mock
    engine = _load_engine()
    calls = []

    def _run():
        calls.append(1)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd=["git", "fetch"], timeout=120)
        return subprocess.CompletedProcess(["git", "fetch"], 0, stdout=b"", stderr=b"")

    with mock.patch.object(engine, "NETWORK_RETRY_DELAYS", (0, 0)), contextlib.redirect_stderr(io.StringIO()):
        result = engine.run_with_network_retry("git fetch", _run)
    assert result.returncode == 0 and len(calls) == 2, calls
    calls.clear()

    def _always():
        calls.append(1)
        raise subprocess.TimeoutExpired(cmd=["git", "fetch"], timeout=120)

    with mock.patch.object(engine, "NETWORK_RETRY_DELAYS", (0, 0)), contextlib.redirect_stderr(io.StringIO()):
        result = engine.run_with_network_retry("git fetch", _always, retryable=False)
    assert result.returncode == 124 and b"timed out after 120 s" in result.stderr and len(calls) == 1, (result, calls)


def test_remote_git_carries_the_network_timeout_and_local_git_does_not() -> None:
    from unittest import mock
    engine = _load_engine()
    seen = []

    def _run(cmd, *args, **kwargs):
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    with mock.patch.object(subprocess, "run", _run):
        engine._git(Path("cache"), ["fetch", "origin"], check=False)
        engine._git(Path("cache"), ["status"], check=False)
    assert len(seen) == 2 and seen[0] and seen[0] > 0 and seen[1] is None, seen


def test_self_pull_delivers_both_ends_of_an_api_change_before_checking() -> None:
    engine_rel = ".claude/tools/baseline_sync.py"
    provider, caller = ".claude/tools/provider.py", ".claude/hooks/caller.py"
    old = ENGINE.read_bytes()
    new = old + b"\n# a newer engine\n"
    old_provider, new_provider = b"old_api = 1\n", b"new_api = 1\n"
    old_caller, new_caller = b"import provider\nvalue = provider.old_api\n", b"from provider import new_api\n"
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            rel: {"upstream": after, "local": before, "hash": _sha(before)}
            for rel, before, after in [(engine_rel, old, new), (provider, old_provider, new_provider),
                                       (caller, old_caller, new_caller)]
        })
        for module in _engine_imports():
            shutil.copy(module, root / ".claude" / "tools" / module.name)
        _commit(root, "engine siblings")
        result = subprocess.run([sys.executable, str(root / engine_rel), "pull", "--baseline-dir", str(baseline)],
                                cwd=root, env=_env(root), stdin=subprocess.DEVNULL, capture_output=True)
        assert result.returncode == 0, _out(result)
        assert (root / engine_rel).read_bytes() == new
        assert (root / provider).read_bytes() == new_provider
        assert (root / caller).read_bytes() == new_caller
        assert _load_lock(root)["synced_commit"] == _branch_sha(baseline)


def test_pull_proves_the_engine_and_its_dependencies_together() -> None:
    # A tool can need a hook helper the same pull brings; one proof run must see both.
    engine_rel, tool, hook = ".claude/tools/baseline_sync.py", ".claude/tools/needs_hook.py", ".claude/hooks/helper.py"
    old = ENGINE.read_bytes()
    new = old + b"\n# a newer engine\n"
    runner = """import sys, pathlib
with open(pathlib.Path(__file__).with_name('runs.txt'), 'a') as out:
    out.write(' '.join(pathlib.Path(sys.argv[2][1:]).read_text(encoding='utf-8').splitlines()) + chr(10))
"""
    with _fixture() as path:
        root, baseline, _r, _c = _v2_fixture(path, {
            engine_rel: {"upstream": new, "local": old, "hash": _sha(old)},
            tool: {"upstream": b"t = 2\n", "local": b"t = 1\n", "hash": _sha(b"t = 1\n")},
            hook: {"upstream": b"h = 2\n", "local": b"h = 1\n", "hash": _sha(b"h = 1\n")},
        })
        for module in _engine_imports():
            shutil.copy(module, root / ".claude" / "tools" / module.name)
        _write(root / ".claude" / "scripts" / "harness_tests.py", runner.encode())
        _commit(root, "engine siblings and a recording runner")
        result = subprocess.run([sys.executable, str(root / engine_rel), "pull", "--baseline-dir", str(baseline)],
                                cwd=root, env=_env(root), stdin=subprocess.DEVNULL, capture_output=True)
        out = _out(result)
        assert result.returncode == 0, out
        runs = (root / ".claude" / "scripts" / "runs.txt").read_text(encoding="utf-8").splitlines()
        assert len(runs) == 1, "the pull proved in %d runs, not one over every row it wrote: %s" % (len(runs), runs)
        assert {engine_rel, tool, hook} <= set(runs[0].split()), runs


def test_pull_delivers_a_binary_row_byte_for_byte() -> None:
    # A file holding NUL bytes is binary: no line-ending rewrite, no UTF-8 round trip, no substitution.
    name_token = "{{" + "PROJECT_NAME" + "}}"
    binary = b"\x00asm\x01\x00\x00\x00\r\n\r\xff\xfe\x80" + name_token.encode() + bytes(range(256))
    rel = ".claude/tools/grammar.wasm"
    with _fixture() as path:
        root, baseline, _remote_path, _commit_sha = _v2_fixture(path, {rel: {"upstream": binary, "local": None}})
        lock = _load_lock(root)
        lock["substitutions"] = {name_token: "Game"}
        _write_json(root / ".claude" / "baseline.lock.json", lock)
        _commit(root, "consumer substitutions")
        pulled = _run_baseline(root, baseline, "pull", rel)
        assert pulled.returncode == 0, pulled.stderr.decode(errors="replace")
        assert (root / rel).read_bytes() == binary, "pull changed the bytes of a binary row"
        again = _run_baseline(root, baseline, "check")
        assert "hash" not in _load_lock(root)["files"][rel]
        strict = _run_baseline(root, baseline, "check", "--strict")
        assert b"needs-judgment" not in strict.stdout, strict.stdout
        report = again.stdout.decode(errors="replace")
        assert "in-sync: 1 file(s)" in report and "placeholder" not in report and "modified" not in report, report


# --- S2 real-input checks: historic locks and a foreign publish ------------------
#
# The spec's RED inputs are two historic locks and a 31-version sample of this repo's lock
# history, read with `git show` (`git archive` for the pre-S2 tools). They were never run by
# S2. Each case runs the pre-S2 engine (a fixed commit's `tools/` copy) and the worktree engine
# on the same input and reports both. The pre-S2 engine compares a row's stored `hash`; the S2
# shape drops it, so the historic lock is rewritten `hash` -> `base` here: the newest upstream
# commit whose rendered text hashes to the row's recorded hash. A row whose hash matches no
# upstream commit cannot carry a base, and each case names that class instead of hiding it.
#
# A historic tree is read from git, not materialized: `local_text_raw` is replaced by one
# `git cat-file --batch` over the project commit. Composed rows are left out of the state
# comparisons: their output is recomputed from inputs, not read through `hash` or `base`.

PROJECT_REPO = Path(__file__).resolve().parents[2]
BASELINE_CACHE = PROJECT_REPO / ".claude" / ".cache" / "baseline-repo"
PRE_S2_TOOLS_COMMIT = "5f483a56721253b879bdbc1a32cd433507bb4468"
HISTORIC_LOCK_817 = "817526e82b3e8555a45a58a6ec5e7f2adb5b5b6e"
HISTORIC_LOCK_240 = "2400746c82d178e35ad8ee9d188f3be618e97aa1"
SAMPLE_ONE_IN = 27

_HISTORIC_STATE_DRIVER = '''\
import importlib.util, json, subprocess, sys
from pathlib import Path
from unittest import mock
tools, repo, commit, lock_path, root = (Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(),
                                        sys.argv[3], Path(sys.argv[4]).resolve(),
                                        Path(sys.argv[5]).resolve())
sys.path.insert(0, str(tools))
spec = importlib.util.spec_from_file_location("historic_sync", tools / "baseline_sync.py")
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

process = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

def local_text_raw(_root, relpath):
    process.stdin.write(("%s:%s\\n" % (commit, relpath)).encode("utf-8"))
    process.stdin.flush()
    header = process.stdout.readline().rstrip(b"\\n").split(b" ")
    if header[-1] == b"missing":
        return None
    body = process.stdout.read(int(header[2]))
    process.stdout.read(1)
    return module.row_text(relpath, body)

# The historic engine this driver loads names its raw reader `local_text`.
setattr(module, "local_text_raw" if hasattr(module, "local_text_raw") else "local_text", local_text_raw)
lock = json.loads(lock_path.read_text(encoding="utf-8"))
source = module.BaselineSource(repo, lock["synced_commit"],
                               module._BatchReader(repo, lock["synced_commit"]))
try:
    print(json.dumps({path: module._v2_state(root, source, lock, path, row)
                      for path, row in lock["files"].items()}))
finally:
    source.close()
'''


def _historic_inputs_ready() -> str | None:
    """The reason to skip a historic-lock case, or None when its inputs are present. A fresh
    clone without the baseline cache cannot read the upstream commits these checks compare."""
    if not BASELINE_CACHE.is_dir():
        return "no baseline cache at %s" % BASELINE_CACHE
    for commit in (PRE_S2_TOOLS_COMMIT, HISTORIC_LOCK_817):
        probe = subprocess.run(["git", "-C", str(PROJECT_REPO), "cat-file", "-e", commit + "^{commit}"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if probe.returncode != 0:
            return "commit %s is not in this clone" % commit
    return None


def _baseline_has(commit: str) -> bool:
    probe = subprocess.run(["git", "-C", str(BASELINE_CACHE), "cat-file", "-e", commit + "^{commit}"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return probe.returncode == 0


def _extract_archive(data: bytes, destination: Path) -> None:
    """Extract a tar stream. `tar` unpacks many small files several times faster than Python's
    tarfile; fall back to tarfile where no `tar` is on PATH."""
    tar = shutil.which("tar")
    if tar:
        result = subprocess.run([tar, "-x", "-C", str(destination)], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode == 0:
            return
    with tarfile.open(fileobj=io.BytesIO(data)) as stream:
        stream.extractall(destination, filter="data")


def _extract_old_tools(destination: Path) -> Path:
    archive = subprocess.run(["git", "-C", str(PROJECT_REPO), "archive", PRE_S2_TOOLS_COMMIT,
                              ".claude/tools"], stdout=subprocess.PIPE, check=True)
    _extract_archive(archive.stdout, destination)
    return destination / ".claude" / "tools"


def _write_state_driver(destination: Path) -> Path:
    driver = destination / "historic_state_driver.py"
    driver.write_text(_HISTORIC_STATE_DRIVER, encoding="utf-8", newline="\n")
    return driver


def _historic_lock(commit: str, destination: Path) -> tuple[dict, Path]:
    """The lock at `commit`, written to `destination` for both engines to read."""
    path = destination / "historic.lock.json"
    path.write_bytes(_git(PROJECT_REPO, "show", commit + ":.claude/baseline.lock.json"))
    return json.loads(path.read_text(encoding="utf-8")), path


def _old_states(driver: Path, tools: Path, commit: str, lock_path: Path, root: Path) -> dict:
    result = subprocess.run([sys.executable, "-I", str(driver), str(tools), str(PROJECT_REPO),
                             commit, str(lock_path), str(root)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")[-2000:]
    return json.loads(result.stdout.decode("utf-8"))


class _GitTextReader:
    """`local_text_raw` over a project commit through one `git cat-file --batch`, so a historic
    tree is read from git instead of extracted to disk. Mirrors `row_text`'s projection."""

    def __init__(self, module, repo: Path, commit: str):
        self.module = module
        self.commit = commit
        self.process = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL)

    def local_text_raw(self, _root, relpath: str) -> str | None:
        self.process.stdin.write(("%s:%s\n" % (self.commit, relpath)).encode("utf-8"))
        self.process.stdin.flush()
        header = self.process.stdout.readline().rstrip(b"\n").split(b" ")
        if header[-1] == b"missing":
            return None
        body = self.process.stdout.read(int(header[2]))
        self.process.stdout.read(1)
        return self.module.row_text(relpath, body)

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(timeout=5)


def _template_touches() -> dict[str, list[str]]:
    """relpath -> the commits, newest first, that changed `template/<relpath>` on any ref. One
    `git log` for the whole baseline, so a lock's many unmatched hashes cost no extra spawn."""
    log = _git(BASELINE_CACHE, "log", "--all", "--format=%H", "--name-only", "--", "template/")
    touches: dict[str, list[str]] = {}
    commit = None
    for line in log.decode("utf-8").splitlines():
        if not line:
            continue
        if len(line) == 40 and all(char in "0123456789abcdef" for char in line):
            commit = line
        elif line.startswith("template/") and commit:
            touches.setdefault(line[len("template/"):], []).append(commit)
    return touches


def _legacy_lock_as_base(engine, source, lock: dict,
                         touches: dict[str, list[str]]) -> tuple[dict, list[str], list[str]]:
    """The S2 lock shape for a historic lock: every `hash` becomes the `base` commit whose
    rendered upstream text it records, where such a commit exists. Returns the rewritten lock,
    the rows whose hash matched no rendered upstream commit, and the rows that carried no hash
    (the S2 default, `synced_commit`, then stands in for a reconcile point they never had)."""
    upgraded = json.loads(json.dumps(lock))
    subs = upgraded.get("substitutions", {})
    unmatched: list[str] = []
    no_hash: list[str] = []
    for relpath, entry in upgraded["files"].items():
        if not isinstance(entry, dict):
            continue
        recorded = entry.pop("hash", None)
        if entry.get("status") in ("local", "watch", "absent"):
            continue
        if recorded is None:
            no_hash.append(relpath)
            continue
        if entry.get("base"):
            continue
        upstream = engine.upstream_text(source, relpath, subs)
        if upstream is not None and engine.sha(upstream.encode("utf-8")) == recorded:
            continue  # reconciled at the pin: the default base already holds this text
        found = None
        for commit in touches.get(relpath, ()):
            data = source.read_at(commit, relpath)
            if data is None:
                continue
            text = engine.rendered_upstream(relpath, data, subs)
            if engine.sha(text.encode("utf-8")) == recorded:
                found = commit
                break
        if found:
            entry["base"] = found
        else:
            unmatched.append(relpath)
    return upgraded, unmatched, no_hash


def _new_states(engine, root: Path, source, lock: dict, commit: str) -> dict:
    """The worktree engine's states for one historic lock, reading local text from `commit`.
    The engine migrates the raw lock itself (`migrate_lock`): no hand `hash` -> `base` rewrite."""
    reader = _GitTextReader(engine, PROJECT_REPO, commit)
    original = engine.local_text_raw
    engine.local_text_raw = reader.local_text_raw
    try:
        engine.migrate_lock(lock, source, root)
        return {relpath: engine._v2_state(root, source, lock, relpath, entry)
                for relpath, entry in lock["files"].items()}
    finally:
        engine.local_text_raw = original
        reader.close()


def _composed_rows(lock: dict) -> set[str]:
    return {relpath for relpath, entry in lock["files"].items()
            if isinstance(entry, dict) and entry.get("status") == "composed"}


def test_historic_817_lock_reads_its_twelve_upstream_updated_rows() -> None:
    """Spec `817526e82`: 12 rows the hash rule reads `upstream-updated` must keep that state
    under `base`, not fall to `local-modified`."""
    skip = _historic_inputs_ready()
    if skip:
        print("SKIP historic 817 lock: " + skip)
        return
    with _fixture() as path:
        lock, lock_path = _historic_lock(HISTORIC_LOCK_817, path)
        if not _baseline_has(lock["synced_commit"]):
            print("SKIP historic 817 lock: baseline cache lacks " + lock["synced_commit"])
            return
        root = path / "root"
        root.mkdir()
        old = _old_states(_write_state_driver(path), _extract_old_tools(path / "old-tools"),
                          HISTORIC_LOCK_817, lock_path, root)
        engine = _load_engine()
        source = engine.BaselineSource(BASELINE_CACHE, lock["synced_commit"],
                                       engine._BatchReader(BASELINE_CACHE, lock["synced_commit"]))
        try:
            # The raw lock, no `hash` -> `base` rewrite: the engine's own migration derives it.
            new = _new_states(engine, root, source, lock, HISTORIC_LOCK_817)
        finally:
            source.close()
        old_up = {relpath for relpath, state in old.items() if state == "upstream-updated"}
        new_up = {relpath for relpath, state in new.items() if state == "upstream-updated"}
        assert len(old_up) == 12, sorted(old_up)
        assert new_up == old_up, (sorted(old_up - new_up), sorted(new_up - old_up))
        assert sum(1 for state in old.values() if state == "diverged") == 4
        assert sum(1 for state in new.values() if state == "diverged") == 4


def test_historic_240_lock_reads_its_stale_rows_in_sync() -> None:
    """Spec `2400746c8`: the 49 rows the hash rule reads `in-sync-lock-stale` must read
    `in-sync`; the state existed only to name a stale stored hash."""
    skip = _historic_inputs_ready()
    if skip:
        print("SKIP historic 240 lock: " + skip)
        return
    with _fixture() as path:
        lock, lock_path = _historic_lock(HISTORIC_LOCK_240, path)
        if not _baseline_has(lock["synced_commit"]):
            print("SKIP historic 240 lock: baseline cache lacks " + lock["synced_commit"])
            return
        root = path / "root"
        root.mkdir()
        old = _old_states(_write_state_driver(path), _extract_old_tools(path / "old-tools"),
                          HISTORIC_LOCK_240, lock_path, root)
        engine = _load_engine()
        source = engine.BaselineSource(BASELINE_CACHE, lock["synced_commit"],
                                       engine._BatchReader(BASELINE_CACHE, lock["synced_commit"]))
        try:
            new = _new_states(engine, root, source, lock, HISTORIC_LOCK_240)
        finally:
            source.close()
        stale = {relpath for relpath, state in old.items() if state == "in-sync-lock-stale"}
        assert len(stale) == 49, sorted(stale)
        missed = {relpath for relpath in stale if new[relpath] != "in-sync"}
        assert not missed, sorted(missed)
        composed = _composed_rows(lock)
        old_sync = sum(1 for relpath, state in old.items()
                       if state == "in-sync" and relpath not in composed)
        new_sync = sum(1 for relpath, state in new.items()
                       if state == "in-sync" and relpath not in composed)
        assert new_sync == old_sync + 49, (old_sync, new_sync)


def test_v2_state_old_and_new_agree_over_the_sampled_lock_versions() -> None:
    """S2c's differential, re-run on the migration engine. S2c measured 462 row-versions where OLD
    and the hand-rewritten NEW disagreed. With `migrate_lock` deriving each legacy `hash` itself,
    every one of those rows must now either match OLD or read `base-unknown`: no row may carry a
    guessed state. Composed rows are excluded: their output is recomputed from inputs."""
    skip = _historic_inputs_ready()
    if skip:
        print("SKIP sampled lock versions: " + skip)
        return
    commits = _git(PROJECT_REPO, "log", "--format=%H", HISTORIC_LOCK_817,
                   "--", ".claude/baseline.lock.json").decode("utf-8").split()
    sample = commits[SAMPLE_ONE_IN - 1::SAMPLE_ONE_IN]
    assert len(sample) == 31, "the sample is one lock version in %d over the history" % SAMPLE_ONE_IN
    engine = _load_engine()
    with _fixture() as path:
        driver = _write_state_driver(path)
        old_tools = _extract_old_tools(path / "old-tools")
        touches = _template_touches()
        root = path / "root"
        root.mkdir()
        disagreements = 0
        matched = 0
        unknown = 0
        v1_rows = 0
        residual_all: list[tuple] = []
        for commit in sample:
            lock, lock_path = _historic_lock(commit, path)
            if not _baseline_has(lock["synced_commit"]):
                print("SKIP sampled lock versions: baseline cache lacks " + lock["synced_commit"])
                return
            old = _old_states(driver, old_tools, commit, lock_path, root)
            source = engine.BaselineSource(BASELINE_CACHE, lock["synced_commit"],
                                           engine._BatchReader(BASELINE_CACHE, lock["synced_commit"]))
            try:
                # S2c's reading of record: the hand rewrite, kept only to define the 462 set.
                previous_lock, _unmatched, _no_hash = _legacy_lock_as_base(engine, source, lock, touches)
                previous = _new_states(engine, root, source, previous_lock, commit)
                current = _new_states(engine, root, source, lock, commit)
            finally:
                source.close()
            composed = _composed_rows(lock)
            normalized = {relpath: ("in-sync" if state == "in-sync-lock-stale" else state)
                          for relpath, state in old.items() if relpath not in composed}
            for relpath, state in normalized.items():
                if state == "in-sync":
                    assert current[relpath] == "in-sync", ("an in-sync row gained a drift state",
                                                           commit, relpath, current[relpath])
            changed = [relpath for relpath in normalized
                       if normalized[relpath] != previous[relpath]]
            if lock.get("schema") != 2:
                # A schema-1 lock is read-only: `upgrade` migrates it, so the migration rule does
                # not reach these rows (S2c's 462 span both shapes; this is that split).
                v1_rows += len(changed)
                disagreements += len(changed)
                continue
            for relpath in changed:
                now = current[relpath]
                if now == "base-unknown":
                    unknown += 1
                elif now == normalized[relpath]:
                    matched += 1
                else:
                    residual_all.append((commit, relpath, normalized[relpath], previous[relpath], now))
            disagreements += len(changed)
        assert disagreements > 0, "the sample found no legacy row to compare"
        assert not residual_all, ("an underivable-base row reads a guessed state", residual_all[:5])
        # The S2c measurement, reproduced: 462 legacy-only row-versions.
        assert disagreements == 462, "S2c's differential moved: %d" % disagreements
        print("sampled versions: %d, %d legacy disagreements (schema-1 read-only: %d): "
              "schema-2 reads %d matching OLD, %d base-unknown"
              % (len(sample), disagreements, v1_rows, matched, unknown))


def test_legacy_lock_migrates_on_load_and_never_guesses_a_base() -> None:
    """A legacy `hash` becomes the `base` commit whose rendered upstream text it names. A row with
    no derivable base (no hash, or a hash naming no baseline commit) reads `base-unknown` and is a
    `check --strict` finding; a save writes the migrated shape."""
    rel = ".claude/tools/legacy.py"
    orphan = ".claude/tools/orphan.py"
    unmatched = ".claude/tools/unmatched.py"
    local_rel = ".claude/tools/local.py"
    first = b"value = 'first'\n"
    second = b"value = 'second'\n"
    with _fixture() as path:
        remote, first_commit, _second_commit = _baseline_two(path, rel, first, second)
        work = path / "baseline-work"
        _write(work / "template" / orphan, second)
        _commit(work, "add orphan")
        _git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
        pin = _branch_sha(work)

        root = path / "root"
        _write(root / rel, second)
        _write(root / orphan, b"value = 'own orphan'\n")
        _write(root / unmatched, b"value = 'own unmatched'\n")
        _write(root / local_rel, b"value = 'local'\n")
        engine = _load_engine()
        source = engine.BaselineSource(work, pin, engine._BatchReader(work, pin))
        lock = {
            "schema": 2, "synced_commit": pin, "substitutions": {},
            "files": {
                rel: {"status": "tracked", "layer": "pure", "hash": engine.sha(first)},
                orphan: {"status": "tracked", "layer": "pure"},
                unmatched: {"status": "tracked", "layer": "pure", "hash": "0" * 64},
                local_rel: {"status": "local", "layer": None, "hash": "1" * 64},
            },
        }
        try:
            engine.migrate_lock(lock, source, root)
            files = lock["files"]
            assert files[rel]["base"] == first_commit, files[rel]
            assert "hash" not in files[rel], files[rel]
            assert files[orphan]["base"] is None, files[orphan]
            assert files[unmatched]["base"] is None, files[unmatched]
            assert "hash" not in files[local_rel], files[local_rel]
            assert engine._v2_state(root, source, lock, rel, files[rel]) == "in-sync"
            assert engine._v2_state(root, source, lock, orphan, files[orphan]) == "base-unknown"
            assert engine._v2_state(root, source, lock, unmatched,
                                    files[unmatched]) == "base-unknown"
            findings = engine._strict_findings(
                root, source, lock,
                {orphan: "base-unknown", unmatched: "base-unknown"})
            assert (orphan, "base-unknown") in findings, findings
            assert (unmatched, "base-unknown") in findings, findings
            engine.save_lock(root, lock)
        finally:
            source.close()
        written = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert all("hash" not in row for row in written["files"].values()), written["files"]
        assert written["files"][rel]["base"] == first_commit, written["files"][rel]
        assert written["files"][orphan]["base"] is None, written["files"][orphan]


def test_base_unknown_is_listed_and_rejudged_by_keep_local_or_pull() -> None:
    """`check` lists a `base-unknown` row (strict fails). Its two named judgments settle it: a
    `keep-local` verdict clears the marker and the row's strict finding, and a named `pull` takes
    upstream and reconciles the row at the pin."""
    kept = ".claude/rules/unknown_kept.md"
    pulled = ".claude/rules/unknown_pulled.md"
    with _fixture() as path:
        root, baseline, _remote, _commit_sha = _v2_fixture(path, {
            kept: {"upstream": b"new\n", "local": b"old\n", "base": None},
            pulled: {"upstream": b"new\n", "local": b"old\n", "base": None},
        })
        check = _run_baseline(root, baseline, "check", "--json")
        assert check.returncode == 0, check.stderr.decode(errors="replace")
        results = _json_output(check)["results"]
        assert results[kept] == "base-unknown" and results[pulled] == "base-unknown", results
        strict = _run_baseline(root, baseline, "check", "--strict")
        assert strict.returncode == 1, strict.stdout.decode(errors="replace")
        assert b"base-unknown:" in strict.stdout, strict.stdout.decode(errors="replace")

        judged = _run_baseline(root, baseline, "judge", kept, "--verdict", "keep-local")
        assert judged.returncode == 0, judged.stderr.decode(errors="replace")
        _commit(root, "keep-local judgment")
        assert "base" not in _load_lock(root)["files"][kept], _load_lock(root)["files"][kept]

        taken = _run_baseline(root, baseline, "pull", pulled)
        assert taken.returncode == 0, taken.stderr.decode(errors="replace")
        _commit(root, "pulled")
        assert "base" not in _load_lock(root)["files"][pulled], _load_lock(root)["files"][pulled]

        after = _json_output(_run_baseline(root, baseline, "check", "--json"))["results"]
        assert after[kept] == "local-modified" and after[pulled] == "in-sync", after
        settled = _run_baseline(root, baseline, "check", "--strict")
        assert settled.returncode == 0, settled.stdout.decode(errors="replace")


def test_migration_drops_a_settled_push_verdict_and_keeps_an_open_one() -> None:
    """Publish settles a verdict it acted on; migration retires one a lock carried from before.
    A row whose text equals upstream at its base has nothing left to publish, so its `push` goes.
    A row whose text differs is still an open publication and keeps it."""
    settled = ".claude/tools/settled.py"
    open_rel = ".claude/tools/open.py"
    text = b"value = 'same'\n"
    with _fixture() as path:
        remote, _commit_sha, work = _baseline_one(path, settled, text)
        _write(work / "template" / open_rel, text)
        _commit(work, "add open")
        _git(work, "push", "-q", "origin", "HEAD:refs/heads/main")
        pin = _branch_sha(work)

        root = path / "root"
        _write(root / settled, text)
        _write(root / open_rel, b"value = 'mine'\n")
        engine = _load_engine()
        source = engine.BaselineSource(work, pin, engine._BatchReader(work, pin))
        judged = {"sha": engine.sha(text), "verdict": "push"}
        lock = {
            "schema": 2, "synced_commit": pin, "substitutions": {},
            "files": {
                settled: {"status": "tracked", "layer": "pure", "judged": dict(judged)},
                open_rel: {"status": "tracked", "layer": "pure", "judged": dict(judged)},
            },
        }
        try:
            engine.migrate_lock(lock, source, root)
        finally:
            source.close()
        assert "judged" not in lock["files"][settled], lock["files"][settled]
        assert lock["files"][open_rel]["judged"]["verdict"] == "push", lock["files"][open_rel]


def test_move_pin_follows_an_upstream_relayer_and_keeps_a_local_one() -> None:
    # A row whose lock layer is the old pin's manifest layer takes the new pin's layer, as a pull takes
    # upstream's bytes; a row relayered here (its layer differs from the old pin's) keeps its layer.
    followed, kept = ".claude/skills/s/reference/followed.md", ".claude/skills/s/reference/kept.md"
    engine = _load_engine()
    with _fixture() as path:
        baseline = path / "baseline"
        _init_repo(baseline)
        pins = []
        for layer in ("coding", "pure"):
            for rel in (followed, kept):
                _write(baseline / "template" / rel, f"{layer}\n".encode())
            manifest = {"version": 2, "files": [{"path": rel, "layer": layer, "sync": "auto"} for rel in (followed, kept)]}
            _write(baseline / "baseline.manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
            _commit(baseline, "layer " + layer)
            pins.append(_branch_sha(baseline))
        lock = {"schema": 2, "synced_commit": pins[0], "files": {
            followed: {"status": "tracked", "layer": "coding"},
            kept: {"status": "tracked", "layer": "godot"},
        }}
        engine.move_pin(lock, baseline, pins[1], set())
        assert lock["files"][followed]["layer"] == "pure", lock["files"][followed]
        assert lock["files"][kept]["layer"] == "godot", lock["files"][kept]


def test_move_pin_keeps_a_row_whose_upstream_relayer_leaves_the_profile() -> None:
    # A pin move writes a row's new layer only where this profile holds it: a layer outside the profile
    # would hide the row from check and pull, so it keeps the layer it was pulled at.
    stays, moves = ".claude/skills/s/reference/stays.md", ".claude/skills/s/reference/moves.md"
    engine = _load_engine()
    with _fixture() as path:
        baseline = path / "baseline"
        _init_repo(baseline)
        pins = []
        for layer in ("coding", "godot"):
            _write(baseline / "template" / stays, f"{layer}\n".encode())
            _write(baseline / "template" / moves, b"x\n")
            manifest = {"version": 2, "files": [
                {"path": stays, "layer": layer, "sync": "auto"},
                {"path": moves, "layer": "pure" if layer == "godot" else "coding", "sync": "auto"}]}
            _write(baseline / "baseline.manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
            _commit(baseline, "layer " + layer)
            pins.append(_branch_sha(baseline))
        lock = {"schema": 2, "profile": "pure,coding", "synced_commit": pins[0], "files": {
            stays: {"status": "tracked", "layer": "coding"},
            moves: {"status": "tracked", "layer": "coding"},
        }}
        engine.move_pin(lock, baseline, pins[1], set())
        assert lock["files"][stays]["layer"] == "coding", lock["files"][stays]
        assert lock["files"][moves]["layer"] == "pure", lock["files"][moves]


def test_foreign_publish_is_not_overwritten_and_move_pin_records_base() -> None:
    """Spec proof: a baseline with two pins (our lock's pin, then a foreign publish) and a
    planted foreign change. Publishing here must not overwrite it; the row it changed must
    read `upstream-updated` at the new pin; `pull <one row>` must settle both; and a stale
    `judged.sha` must still refuse."""
    import test_baseline_publish as publish_proofs

    rel = ".claude/tools/fixture.py"
    other = ".claude/tools/other.py"
    local_rel = b"value = 'fixture'\n"
    old_other = b"other = 1\n"
    foreign_other = b"other = 2\n"
    with _fixture() as path:
        remote = _remote(path)
        baseline = path / "baseline-work"
        _init_repo(baseline)
        _write(baseline / "template" / rel, b"value = 'old'\n")
        _write(baseline / "template" / other, old_other)
        _write_baseline_stubs(baseline)
        manifest = {"version": 2, "files": [
            {"path": rel, "layer": "pure", "sync": "auto"},
            {"path": other, "layer": "pure", "sync": "auto"}]}
        _write(baseline / "baseline.manifest.json",
               (json.dumps(manifest, indent=2) + "\n").encode())
        pin_a = _commit(baseline, "seed")
        _push(baseline, remote)

        root = path / "consumer"
        _init_repo(root)
        _seed_project_subsystems(root)
        _write(root / rel, local_rel)
        _write(root / other, old_other)
        lock = {
            "schema": 2,
            "baseline_repo": remote.as_uri(),
            "baseline_ref": "main",
            "synced_commit": pin_a,
            "profile": "pure",
            "substitutions": {},
            "files": {
                rel: {"status": "tracked", "layer": "pure",
                      "judged": {"sha": _sha(local_rel), "verdict": "push", "at": "t"}},
                other: {"status": "tracked", "layer": "pure"},
                ".claude/skills/project_subsystems/adaptation.json": {"status": "local", "layer": "pure", "judged": None},
                ".claude/skills/project_subsystems/SKILL.md": {"status": "local", "layer": "pure", "judged": None},
            },
        }
        _write(root / ".claude" / "baseline.lock.json",
                              (json.dumps(lock, indent=2) + "\n").encode())
        source_commit = _commit(root, "consumer")

        # The foreign publish: upstream moves from pin A to pin B, changing a row we hold.
        _write(baseline / "template" / other, foreign_other)
        _commit(baseline, "foreign publish")
        _git(baseline, "push", "-q", "origin", "HEAD:refs/heads/main")

        publish = publish_proofs._load_publish()
        stale = json.loads(json.dumps(lock))
        stale["files"][rel]["judged"]["sha"] = "0" * 64
        try:
            publish._collect(root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                             [rel], stale, None, "unused")
        except publish.PublishError:
            pass
        else:
            raise AssertionError("a stale judged.sha was published")

        # The validate step holds machine slots, and peers holding the shared ones starved this case for minutes
        # (test_baseline_publish plants its own store for the same reason). A lane this proof inherits from its
        # runner would be spent instead and the store never touched, so the publish takes its own.
        slots = path / "slots"
        env = {**publish_proofs._install_fake_gh(path), "HARNESS_SLOT_DIR": str(slots), "HARNESS_SLOT_BUDGET": ""}
        with publish_proofs._patched_env(env):
            journal = publish.run(root, {"kind": "commit", "repo": str(root), "commit": source_commit},
                                  [rel], [], False, True, None)
        assert slots.is_dir() and any(slots.iterdir()), "the publish did not admit through the planted slot store"
        assert all(step["status"] == "green" for step in journal["steps"]), journal["steps"]
        assert _git(remote, "show", "main:template/" + other) == foreign_other, (
            "publish overwrote the foreign change")
        updated = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert updated["files"][other].get("base") == pin_a, updated["files"][other]
        assert updated["files"][rel].get("base") is None, updated["files"][rel]
        engine = _load_engine()
        pin = updated["synced_commit"]
        source = engine.BaselineSource(root / ".claude" / ".cache" / "baseline-repo", pin,
                                       engine._BatchReader(root / ".claude" / ".cache" / "baseline-repo", pin))
        try:
            assert engine._v2_state(root, source, updated, other, updated["files"][other]) == "upstream-updated"
            assert engine._v2_state(root, source, updated, rel, updated["files"][rel]) == "in-sync"
        finally:
            source.close()

        pulled = _run(root, "pull", other)
        assert pulled.returncode == 0, pulled.stderr.decode("utf-8", errors="replace")[-2000:]
        updated = json.loads((root / ".claude" / "baseline.lock.json").read_text(encoding="utf-8"))
        assert updated["files"][other].get("base") is None, updated["files"][other]
        pin = updated["synced_commit"]
        source = engine.BaselineSource(root / ".claude" / ".cache" / "baseline-repo", pin,
                                       engine._BatchReader(root / ".claude" / ".cache" / "baseline-repo", pin))
        try:
            assert engine._v2_state(root, source, updated, other, updated["files"][other]) == "in-sync"
            assert engine._v2_state(root, source, updated, rel, updated["files"][rel]) == "in-sync"
        finally:
            source.close()


def test_the_runner_stores_the_engine_reads_are_planted() -> None:
    """The engine times a shipped-set proof by the runner's recorded durations. Read from the live store under the
    repository's git dir, they key every pass of this proof on the whole repository state; this proof plants its own."""
    ht = _load_engine()._harness_tests()
    temp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    for path in (ht.durations_path(), ht.passes_path(), ht.growth_path()):
        assert os.path.normcase(os.path.realpath(path)).startswith(temp + os.sep), path


def main() -> int:
    """Every case, or this shard's share when the pool selected one."""
    cases = [
        test_bare_pull_refuses_a_diverged_binary_row_and_writes_nothing,
        test_self_pull_delivers_both_ends_of_an_api_change_before_checking,
        test_pull_proves_the_engine_and_its_dependencies_together,
        test_pull_delivers_a_binary_row_byte_for_byte,
        test_unproven_tools_binds_every_tool_in_one_scan,
        test_a_local_proof_whose_subjects_all_ship_is_listed_until_a_verdict_settles_it,
        test_judging_a_held_proof_keep_local_settles_it_and_shipping_it_removes_it,
        test_unproven_tools_reads_a_loss_floor_row_as_the_proof_of_a_floor_module,
        test_unproven_tools_never_reads_a_frozen_fixture_copy_as_a_tool,
        test_unproven_tools_never_reads_a_deleted_tool_awaiting_its_delete_publish,
        test_new_tool_with_a_row_less_proof_judged_push_in_this_call_publishes,
        test_carry_refuses_a_new_tool_whose_proof_is_local,
        test_carry_refuses_a_citer_whose_named_dependency_is_not_carried,
        test_dependency_check_failure_refuses_the_push,
        test_pull_chmods_a_100755_entry_and_leaves_a_100644_entry,
        test_pull_keeps_the_posix_exec_bit_of_a_100755_entry,
        test_pull_prints_each_written_row_the_gitignore_matches,
        test_a_row_equal_to_upstream_is_in_sync_whatever_its_pin,
        test_paths_unshipped_lists_every_push_row_the_baseline_lacks_whenever_judged,
        test_paths_unshipped_lists_only_push_rows_and_refuses_another_verdict,
        test_paths_unshipped_names_a_push_row_edited_after_its_verdict,
        test_closure_delta_matches_the_full_scan_for_a_relayered_and_an_unshipped_row,
        test_j3_relpath_with_control_or_edge_whitespace_refuses,
        test_bare_pull_with_a_dirty_diverged_row_writes_nothing,
        test_a_conflict_resolved_in_its_copy_lands_with_every_other_row_on_the_next_pull,
        test_a_resolved_copy_made_against_older_text_is_not_installed,
        test_a_never_ship_prefix_hides_an_upstream_offer_but_never_an_upstream_row_a_pull_delivers,
        test_candidates_lists_an_unjudged_path_and_skips_a_never_ship_path,
        test_never_ship_command_sets_the_policy_and_drops_local_rows_under_it,
        test_migrate_lock_drops_local_rows_under_never_ship_on_load,
        test_bare_pull_merges_a_diverged_row_and_a_named_pull_still_refuses_it,
        test_bare_pull_with_a_conflict_writes_no_live_file_and_names_it,
        test_a_conflict_in_a_row_whose_base_lacks_the_file_resolves_through_the_next_pull,
        test_check_state_vocabulary_is_a_table,
        test_classify_actions_are_a_table,
        test_judge_actions_are_a_table,
        test_judge_push_identity_hit_accepts_the_named_hit_and_names_every_refused_row,
        test_judge_push_dependency_decisions_are_a_table,
        test_judge_push_dependent_notes_are_a_table,
        test_triage_decisions_are_a_table,
        test_since_verdict_empty_and_no_current_are_planted,
        test_forget_decisions_are_a_table,
        test_candidate_paths_are_a_table,
        test_candidates_command_prints_planted_candidates_and_profile_layers,
        test_planted_reads_refuses_an_unplanted_ls_files_call,
        test_author_start_decisions_are_planted,
        test_classify_closure_delta_and_held_proof_output_are_planted,
        test_judge_notes_error_and_ci_rule_are_planted,
        test_check_unproven_and_closure_findings_are_a_table,
        test_bare_pull_skips_unrowed_offer_and_counts_it,
        test_check_reports_offered_and_strict_passes,
        test_unimported_layer_files_names_each_overlay_claude_md_never_loads,
        test_env_strips_every_git_local_env_var,
        test_sub_unset_removes_a_substitution,
        test_sub_adds_a_substitution_to_an_existing_lock,
        test_object_store_read_ignores_worktree_deletion,
        test_shallow_clone_fetches_pinned_sha,
        test_missing_upstream_exits_nonzero,
        test_interrupted_lock_write_keeps_old_lock,
        test_v2_init_refuses_lock_created_during_mutex,
        test_in_profile_null_project_and_v1_layer,
        test_stdout_bytes_have_no_crlf,
        test_materialize_is_retired,
        test_author_start_cli_creates_reuses_and_refuses,
        test_publish_cli_dispatches_to_baseline_publish,
        test_cli_root_stops_at_the_git_top_level,
        test_cli_root_is_never_a_dot_claude_directory,
        test_cli_root_is_never_a_stray_claude_directory_below_the_root,
        test_v2_classify_success_refusal_and_repeat,
        test_v2_classify_layer_sets_overrides_from_and_refuses_unknown,
        test_classify_cli_wires_layer_relayer_force_and_from_through_main,
        test_v2_judge_success_refusal_and_repeat,
        test_v2_judge_commit_reads_that_commit_not_the_shared_index,
        test_judge_push_records_a_committed_deletion_of_a_file_upstream_carries,
        test_carry_names_the_shipped_rows_that_cite_a_name_the_range_removes,
        test_v2_triage_json_fields_and_truncation,
        test_v2_forget_success_refusal_and_repeat,
        test_v2_gc_success_refusal_and_repeat,
        test_v2_classify_local_declines_an_upstream_only_path,
        test_v2_fork_success_and_repeat,
        test_v2_track_success_refusal_and_repeat,
        test_v2_ignore_alias_success_refusal_and_repeat,
        test_v2_check_strict_success_refusal_and_repeat,
        test_v2_check_strict_git_spawns_do_not_grow_with_rows,
        test_open_source_tells_a_non_repository_from_a_missing_or_another_origin,
        test_a_source_starts_its_reader_at_its_first_read_and_reads_its_pin_after_the_cache_moves,
        test_classify_reads_its_rows_once_under_the_lock,
        test_judge_scans_the_bytes_whose_sha_it_records,
        test_v2_paths_filters_success_refusal_and_repeat,
        test_forced_pull_refuses_a_dirty_path_and_a_repeat_writes_nothing,
        test_pull_retires_an_unmodified_row_and_keeps_a_modified_one_local,
        test_pull_reports_an_unrowed_clash_and_force_takes_it,
        test_pull_plan_actions_are_a_table,
        test_pull_apply_actions_are_a_table,
        test_pull_source_reads_the_published_line_and_ancestry,
        test_v2_pull_keeps_placeholder_ok_files_verbatim,
        test_placeholder_ok_files_skip_both_substitution_directions,
        test_substitution_maps_every_checkout_root_and_leaves_a_foreign_path_alone,
        test_diff_reads_a_row_pulled_in_a_linked_worktree_clean_in_both_checkouts,
        test_pull_leaves_a_row_that_differs_only_by_checkout_root_untouched_in_both_checkouts,
        test_publish_materializes_a_sibling_root_and_settles_so_paths_no_longer_lists_it,
        test_v2_migrate_covers_every_status_mapping_source_row,
        test_v2_migrate_layer_for_rows_absent_from_manifest,
        test_v2_concurrent_classify_keeps_both_rows,
        test_v2_classify_refuses_malformed_adaptation_contract,
        test_adaptation_contract_admits_a_bool_key_holding_a_bool,
        test_v2_compose_refuses_malformed_adaptation_contract,
        test_v2_compose_names_a_retired_adaptation_key_and_check_fails_on_it,
        test_v2_many_concurrent_classifies_lose_no_row,
        test_v1_check_json_golden_is_read_only,
        test_bare_pull_with_only_clean_merges_lands_every_row_in_one_run,
        test_bare_pull_merges_a_forked_row_whose_upstream_moved_and_keeps_it_forked,
        test_a_forked_row_with_a_conflict_keeps_its_fork_when_its_copy_is_resolved,
        test_an_upstream_tool_needing_a_name_only_a_conflicting_helper_defines_is_never_written_alone,
        test_merge_and_resolve_are_retired_and_name_the_pull_that_replaces_them,
        test_a_red_pull_names_each_red_proof_once_by_file_name,
        test_a_pull_of_any_width_proves_every_path_in_one_run_through_an_at_file,
        test_the_runners_lines_reach_the_pulls_output_while_it_still_runs,
        test_bare_pull_with_nothing_unsettled_writes_every_row_as_before,
        test_engine_phase_writes_nothing_while_a_row_cannot_settle_and_the_rerun_lands_it_all,
        test_pull_reports_a_local_caller_of_a_removed_module_attribute,
        test_pull_silent_when_the_pulled_copy_still_defines_the_name,
        test_pull_silent_when_no_local_file_reads_the_removed_name,
        test_migrate_core_row_absent_until_pulled,
        test_migrate_replaces_core_region_with_imports,
        test_migrate_leaves_regionless_claude_md,
        test_upgrade_v1_fixture_leaves_only_judgment_rows,
        test_upgrade_refuses_v2_lock,
        test_upgrade_refuses_dirty_claude_md,
        test_upgrade_records_abbreviations,
        test_upgrade_refuses_dirty_lock,
        test_migrate_refuses_dirty_claude_md,
        test_upgrade_refuses_bad_subsystems_before_writing,
        test_upgrade_names_unparseable_settings,
        test_pull_seed_project_settings_records_layer_overlay_inputs,
        test_migrate_derives_project_settings_over_layer_overlays,
        test_pull_keeps_existing_seed_file_says_kept,
        test_v2_memory_provenance_keys_never_make_a_row_differ,
        test_v2_provenance_strip_leaves_non_memory_files_alone,
        test_carry_walks_the_range_and_leaves_a_peer_row_alone,
        test_carry_lists_a_row_the_range_adds_deletes_or_leaves_alone,
        test_carry_names_a_broken_chain,
        test_carry_refuses_an_identity_hit_and_a_layerless_new_row,
        test_carry_usage_errors_exit_two_naming_the_flag,
        test_judge_push_refuses_a_proof_that_is_red_in_the_shipped_set,
        test_judge_push_leaves_a_proof_row_to_the_publish_ci_when_the_baseline_has_one,
        test_the_shipped_set_run_takes_its_timeout_from_the_runners_rule,
        test_judge_push_allows_a_proof_green_in_the_shipped_set,
        test_judge_push_records_its_verdict_when_the_shipped_set_tree_is_still_held,
        test_merge3_returns_its_merge_when_its_temporary_tree_is_still_held,
        test_judge_push_counts_a_sibling_judged_push_in_the_same_call_as_shipped,
        test_the_shipped_set_reads_the_pushed_rows_once_per_judge_call,
        test_the_shipped_set_proofs_run_side_by_side_and_only_a_red_reruns_alone,
        test_the_judge_launches_through_the_runners_attempt_in_the_shipped_tree,
        test_a_shipped_set_red_reruns_in_one_lane_beside_other_work,
        test_the_shipped_set_is_a_committed_checkout_like_a_consumers,
        test_the_shipped_set_is_built_outside_the_system_temp_folder,
        test_a_shipped_set_proof_that_outlives_its_timeout_ends_with_every_process_it_started,
        test_closure_names_the_whole_chain_the_backlog_and_a_peer_commit_in_one_report,
        test_closure_prints_a_project_layer_dependency_and_does_not_walk_it,
        test_closure_prints_no_dependency_or_peer_line_for_a_clean_row,
        test_carry_refuses_a_row_whose_dependency_is_local,
        test_fetch_retries_a_connection_reset_then_succeeds,
        test_fetch_does_not_retry_repository_not_found,
        test_a_non_network_subcommand_is_not_retried_on_reset_looking_stderr,
        test_network_retry_converts_a_timeout_into_a_retryable_failure,
        test_remote_git_carries_the_network_timeout_and_local_git_does_not,
        test_three_transient_fetch_failures_raise_the_existing_error,
        test_one_batch_check_resolves_the_fetched_commit_and_proves_it_readable,
        test_a_fetched_commit_the_object_store_lacks_names_the_ref,
        test_clone_retries_a_reset_then_succeeds,
        test_fetch_does_not_retry_a_permanent_tls_certificate_failure,
        test_fetch_still_retries_a_transient_tls_failure,
        test_intent_to_add_path_reads_its_working_bytes,
        test_many_paths_read_without_one_oversized_command_line,
        test_relpaths_after_an_option_parse_on_every_python,
        test_carry_leaves_a_row_judged_keep_local_alone,
        test_carry_starts_from_a_pulled_row_whose_judged_sha_is_older,
        test_historic_817_lock_reads_its_twelve_upstream_updated_rows,
        test_historic_240_lock_reads_its_stale_rows_in_sync,
        test_v2_state_old_and_new_agree_over_the_sampled_lock_versions,
        test_legacy_lock_migrates_on_load_and_never_guesses_a_base,
        test_base_unknown_is_listed_and_rejudged_by_keep_local_or_pull,
        test_migration_drops_a_settled_push_verdict_and_keeps_an_open_one,
        test_move_pin_follows_an_upstream_relayer_and_keeps_a_local_one,
        test_move_pin_keeps_a_row_whose_upstream_relayer_leaves_the_profile,
        test_foreign_publish_is_not_overwritten_and_move_pin_records_base,
        test_pull_runs_for_on_what_it_wrote_and_fails_on_red,
        test_pull_records_each_proof_result_and_the_commit_guard_holds_a_red_one,
        test_unreadable_record_recovery_proves_every_uncommitted_pulled_path,
        test_pull_that_wrote_nothing_runs_no_proof,
        test_a_red_pull_stays_in_the_journal_that_check_and_the_next_pull_read,
        test_the_runner_stores_the_engine_reads_are_planted,
        test_pull_and_update_lock_with_layers_keep_the_lock_profile,
        test_a_row_upstream_relayers_out_of_the_profile_leaves_with_its_file,
        test_pull_proves_a_path_it_retires_like_one_it_writes,
        test_a_committed_deletion_leaves_the_pull_journal,
    ]
    _git_fixture.warm()  # one layout for every case process to copy
    return run_cases(cases)


if __name__ == "__main__":
    sys.exit(main())
