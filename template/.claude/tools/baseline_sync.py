#!/usr/bin/env python3
"""
baseline_sync.py — sync a project's .claude/ harness with a shared baseline repo.

Upstream content is read from one pinned commit through git's object store. The
baseline checkout is only a repository handle; its working tree is never used
for upstream comparisons.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import copy
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

# `baseline_identity` lives beside this file in the same `tools/` directory; it only imports
# `baseline_sync` back lazily, inside a function body (`_load_baseline_sync`, called from
# `_pinned_template_tokens`), never at its own module scope -- so this top-level import can
# never race a half-initialized sibling.
_TOOLS_DIR = Path(__file__).resolve().parent
_HOOKS_DIR = _TOOLS_DIR.parent / "hooks"
for _d in (_TOOLS_DIR, _HOOKS_DIR):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))
try:
    import _pull_proof  # noqa: E402
except ImportError:
    # The same temp checkout lacks the pull proof record: a pull there runs its proof with no record.
    _pull_proof = None
try:
    from _hook_state import replace_path  # noqa: E402
except ImportError:
    # A pull proof's temp checkout carries `tools/` without `hooks/`: the engine still runs there, and
    # nothing in that checkout reads concurrently, so the bare rename keeps its pre-helper behavior.
    replace_path = os.replace
import baseline_identity  # noqa: E402
import baseline_compose  # noqa: E402
import adaptation  # noqa: E402
import layer_closure  # noqa: E402
import cli_usage  # noqa: E402
import lock_merge  # noqa: E402  the lock's one serializer; the merge driver writes the same bytes
from baseline_rows import entry_status as _entry_status, row_status  # noqa: E402,F401

OPS = ("check", "diff", "pull", "update-lock", "migrate", "upgrade",
       "classify", "judge", "triage", "forget", "gc", "fork", "track",
       "ignore", "candidates", "paths", "closure", "init", "compose", "sub", "doctor", "never-ship")
RETIRED_OPS = {
    "materialize": "use publish --dry-run",
    "resolve": "resolve the markers in the conflict copy `pull` named, then pull again: it installs the copy with every other row",
}
ROOT_ACCEPTS = "<op> [relpaths] [flags]; ops: " + "|".join(OPS)
ROOT_EXAMPLE = "python3 .claude/tools/baseline_sync.py judge .claude/tools/reap.py --verdict push"
JUDGE_ACCEPTS = ("judge RELPATH [RELPATH ...] --verdict push|keep-local|fork [--accept-hit PATH] "
                 "[--borderline] [--confirm] [--carry BASE..HEAD] [--commit REV] [--run-proofs] [--json] [--baseline-dir DIR]")
JUDGE_EXAMPLE = "python3 .claude/tools/baseline_sync.py judge .claude/tools/reap.py --verdict push"
JUDGE_HELP = """\
usage: baseline_sync.py judge RELPATH [RELPATH ...] --verdict push|keep-local|fork [options]
       baseline_sync.py --verdict push|keep-local|fork judge RELPATH ...  (legacy flag order)

Record a verdict on each relpath's current bytes:
  --verdict push|keep-local|fork  the verdict (or --carry BASE..HEAD for a range)
  --accept-hit PATH               an identity hit already accepted for this verdict
  --borderline                    mark the verdict borderline
  --confirm                       confirm a push judge
  --commit REV                    judge the blob at REV, not the working copy
  --run-proofs                    run proof rows in the shipped set here, not on the publish PR's CI
  --json                          machine-readable result
  --baseline-dir DIR              the baseline checkout

""" + cli_usage.refusal(JUDGE_ACCEPTS, JUDGE_EXAMPLE)

LOCK_RELPATH = ".claude/baseline.lock.json"
CACHE_CLONE = ".claude/.cache/baseline-repo"
MANIFEST_NAME = "baseline.manifest.json"
FULL_LAYERS = ("pure", "coding", "godot")
V2_STATUSES = ("tracked", "local", "forked", "composed")
VERDICTS = ("push", "keep-local", "fork")
LOCK_MUTEX_RELPATH = ".claude/.cache/baseline-lock.mutex"
CACHE_MUTEX_RELPATH = ".claude/.cache/baseline-repo.mutex"
WATCH_LOCAL_RELPATHS = {
    ".claude/skills/game_vision/SKILL.md",
    ".claude/worklog-titles.md",
    ".claude/commands/checklists/known_failure_modes.md",
    ".claude/auto-memory/MEMORY.md",
}
WATCH_COMPOSED_INPUTS = {
    ".claude/settings.json": [".claude/settings.base.json", ".claude/settings.project.json"],
    ".claude/reference/memory_domains.md": [
        ".claude/reference/memory_domains.base.md",
        ".claude/skills/project_subsystems/adaptation.json",
    ],
}
SETTINGS_RELPATH = ".claude/settings.json"


def settings_composed_inputs(root: Path, recorded: list[str], layers: list[str]) -> list[str]:
    """The inputs of a `settings.json` row: its base first, its project file last, and between
    them each adopted layer's `settings.<layer>.json` overlay present on disk, in profile order."""
    if len(recorded) < 2:
        return list(recorded)
    overlays = [f".claude/{path.name}"
                for path in baseline_compose.settings_overlay_files(root / ".claude", layers)]
    return [recorded[0], *overlays, recorded[-1]]


class BaselineError(RuntimeError):
    """A baseline repository could not provide a usable pinned source."""


class UsageError(RuntimeError):
    """Command arguments are invalid and no repository read or write is allowed."""


def _lf(data: bytes) -> bytes:
    if is_binary(data):
        return data
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def is_binary(data: bytes) -> bool:
    return b"\x00" in data


class BinaryText(str):
    """A binary row inside the text pipeline: latin-1 text for hashing, the raw bytes for every write."""

    raw: bytes

    def __new__(cls, raw: bytes):
        text = super().__new__(cls, raw.decode("latin-1"))
        text.raw = raw
        return text

    def encode(self, *args, **kwargs) -> bytes:
        return self.raw  # every hash site encodes the text: a row's hash is the sha of its raw bytes


def normalize(data: bytes) -> bytes:
    return _lf(data)


def read_path_bytes(path: Path | str, wait_s: float = 10.0) -> bytes:
    """Path.read_bytes that waits out a writer's `replace_path` in flight.

    Windows refuses an open of a path another process is replacing (Errno 13), so a reader racing
    a lock save fails without this. Retry until `wait_s` passes, then raise.
    """
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return Path(path).read_bytes()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def sha(data: bytes) -> str:
    return hashlib.sha256(normalize(data)).hexdigest()


# Auto-memory frontmatter keys that name the writing session and its write time. They are provenance,
# never shared content: every sync reader, writer and hash, and the publish scrub, goes through this home.
MEMORY_PREFIX = ".claude/auto-memory/"
PROVENANCE_KEYS = (b"originSessionId:", b"modified:")


def strip_provenance(relpath: str, data: bytes) -> bytes:
    if not (relpath.startswith(MEMORY_PREFIX) and relpath.endswith(".md")):
        return data
    lines = data.splitlines(keepends=True)
    if not lines or lines[0].rstrip(b"\r\n") != b"---":
        return data
    close = next((i for i in range(1, len(lines)) if lines[i].rstrip(b"\r\n") == b"---"), None)
    if close is None:
        return data
    kept = [line for line in lines[1:close] if not line.lstrip(b" \t").startswith(PROVENANCE_KEYS)]
    if len(kept) == close - 1:
        return data
    return b"".join([lines[0], *kept, *lines[close:]])


def content_sha(relpath: str, data: bytes) -> str:
    return sha(strip_provenance(relpath, data))


def _write_lf(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, BinaryText):
        data = data.raw
    elif isinstance(data, str):
        data = data.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    path.write_bytes(_lf(data))


def _repo_arg(path: Path) -> str:
    return str(path)


NETWORK_RETRY_DELAYS = (2, 5)
# Far above a healthy call (cloning the baseline repo takes about 3 s); a stuck call dies here and retries.
NETWORK_CALL_TIMEOUT_S = 120.0
_TRANSIENT_NETWORK = re.compile(
    r"connection (?:was )?reset|could not resolve host|timed out|timeout|early eof|"
    r"unexpected disconnect|remote end hung up|rpc failed|failed to connect|"
    r"ssl_read|ssl_error_syscall|tls handshake timeout|gnutls_handshake\(\) failed|schannel: failed to receive|"
    r"returned error: 5\d\d|http 50\d",
    re.IGNORECASE,
)
_REMOTE_GIT = ("fetch", "push", "clone", "ls-remote", "pull")


def git_subcommand(args: list[str]) -> str:
    """The subcommand of a git argument list, past leading `-c k=v` / `-C path` options."""
    items = iter(args)
    for item in items:
        if item in ("-c", "-C"):
            next(items, None)
        elif not item.startswith("-"):
            return item
    return ""


def is_remote_git(args: list[str]) -> bool:
    return git_subcommand(args) in _REMOTE_GIT


def run_with_network_retry(label: str, run, retryable: bool = True):
    """Call `run()` (returns a CompletedProcess); rerun it after a transient network failure.

    Only stderr is matched. Anything else, and the last attempt of a transient run, returns as is.
    A `subprocess.TimeoutExpired` becomes a returncode-124 "timed out" result, so it retries like any transient failure."""
    def attempt_run():
        try:
            return run()
        except subprocess.TimeoutExpired as exc:
            return subprocess.CompletedProcess(
                args=exc.cmd, returncode=124, stdout=exc.stdout or b"",
                stderr=f"timed out after {int(exc.timeout)} s".encode())

    result = attempt_run()
    if not retryable:
        return result
    for attempt, delay in enumerate(NETWORK_RETRY_DELAYS, start=1):
        if result.returncode == 0:
            break
        stderr = result.stderr or b""
        text = stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else str(stderr)
        found = _TRANSIENT_NETWORK.search(text)
        if not found:
            break
        print(f"{label}: transient network error ({found.group(0)!r}); retry {attempt}/"
              f"{len(NETWORK_RETRY_DELAYS)} in {delay}s", file=sys.stderr)
        time.sleep(delay)
        result = attempt_run()
    return result


def run_git_network(cmd: list[str], args: list[str], label: str | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run git `cmd` (its subcommand and options are `args`); a remote subcommand gets the call timeout and retries."""
    remote = is_remote_git(args)
    return run_with_network_retry(
        label or f"git {' '.join(args)}",
        lambda: subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=NETWORK_CALL_TIMEOUT_S if remote else None,
            stdin=subprocess.DEVNULL,
        ),
        retryable=remote,
    )


def _git(repo: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[bytes]:
    # core.longpaths: a baseline worktree under a consumer worktree's .cache passes Windows' 260-character limit.
    try:
        result = run_git_network(["git", "-C", _repo_arg(repo), "-c", "core.longpaths=true", *args], args)
    except OSError as exc:
        raise BaselineError(f"git {' '.join(args)} failed: {exc}") from exc
    if check and result.returncode != 0:
        detail = _lf(result.stderr).decode("utf-8", errors="replace").strip()
        suffix = f": {detail}" if detail else ""
        raise BaselineError(f"git {' '.join(args)} failed{suffix}")
    return result


def _git_text(repo: Path, args: list[str]) -> str:
    return _lf(_git(repo, args).stdout).decode("utf-8", errors="replace").strip()


def _git_sha(repo: Path, rev: str) -> str:
    value = _git_text(repo, ["rev-parse", "--verify", f"{rev}^{{commit}}"])
    if not value:
        raise BaselineError(f"could not resolve baseline revision {rev}")
    return value.splitlines()[0]


def _git_repo(path: Path) -> bool:
    result = _git(path, ["rev-parse", "--git-dir"], check=False)
    return result.returncode == 0


def _normalize_repo_url(value: str) -> str:
    """Normalize URL and local-path forms returned by git on each platform."""
    text = value.strip().replace("\\", "/")
    parsed = urlsplit(text)
    if parsed.scheme.lower() == "file":
        path = unquote(parsed.path)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            path = "//" + parsed.netloc + path
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
        text = path
    text = text.rstrip("/")
    if text.lower().endswith(".git"):
        text = text[:-4]
    return text.casefold()


class _NotRepository(BaselineError):
    """A baseline path that is no git repository: never replaced like a cache with another origin."""


def _assert_origin(path: Path, expected: str, not_repository: str) -> None:
    """Raise `_NotRepository(not_repository)` when `path` is no git repository, and a BaselineError when
    its `origin` is missing or names another repository. `remote get-url` answers only inside a repository,
    so a found URL settles both; only a failed one asks which it was."""
    result = _git(path, ["remote", "get-url", "origin"], check=False)
    if result.returncode != 0:
        if not _git_repo(path):
            raise _NotRepository(not_repository)
        raise BaselineError(f"baseline checkout at {path} has no origin remote")
    actual = _lf(result.stdout).decode("utf-8", errors="replace").strip()
    if _normalize_repo_url(actual) != _normalize_repo_url(expected):
        raise BaselineError(
            f"baseline origin mismatch at {path}: expected {expected}, got {actual}"
        )


def _has_linked_worktree(path: Path) -> bool:
    result = _git(path, ["worktree", "list", "--porcelain"], check=False)
    if result.returncode != 0:
        return False
    entries = [line for line in _lf(result.stdout).decode(errors="replace").splitlines()
               if line.startswith("worktree ")]
    return len(entries) > 1


def add_worktree(repo: Path, args: list[str]) -> None:
    """`git worktree add <args>` in `repo`, with core.longpaths in the repo's own config: a publish battery's
    tests run plain git in the worktree, past the `-c` every `_git` call carries."""
    _git(repo, ["config", "core.longpaths", "true"])
    _git(repo, ["worktree", "add", *args])


def _clone_no_checkout(repo: str, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = run_git_network(
            ["git", "clone", "--no-checkout", repo, str(destination)], ["clone"], "git clone")
    except OSError as exc:
        raise BaselineError(f"could not clone baseline: {exc}") from exc
    if result.returncode != 0:
        detail = _lf(result.stderr).decode("utf-8", errors="replace").strip()
        raise BaselineError(f"could not clone baseline{(': ' + detail) if detail else ''}")


def _remove_tree(path: Path) -> None:
    def _chmod_retry(function, target, _exc_info):
        os.chmod(target, 0o700)
        function(target)

    if path.exists():
        hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(path, **{hook: _chmod_retry})
    if path.exists():
        raise BaselineError(f"could not remove {path}")


def _replace_cache(cache: Path, repo: str) -> Path:
    temporary = cache.with_name(cache.name + ".replace")
    _remove_tree(temporary)
    _clone_no_checkout(repo, temporary)
    _remove_tree(cache)
    replace_path(temporary, cache)
    return cache


def _fetched_commit(cache: Path) -> str | None:
    """`FETCH_HEAD`'s pinned commit, or None when this repository's object store cannot resolve or
    read it. One `cat-file --batch-check` peels `FETCH_HEAD` to a commit and reads that object, so it
    answers both the resolution and the readability a `rev-parse` plus `cat-file -e` pair asked for."""
    try:
        result = subprocess.run(
            ["git", "-C", _repo_arg(cache), "-c", "core.longpaths=true",
             "cat-file", "--batch-check=%(objectname) %(objecttype)"],
            input=b"FETCH_HEAD^{commit}\n",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
    except OSError as exc:
        raise BaselineError(f"git cat-file --batch-check failed: {exc}") from exc
    fields = _lf(result.stdout).decode("utf-8", errors="replace").split()
    if result.returncode == 0 and len(fields) == 2 and fields[1] == "commit":
        return fields[0]
    return None


def _resolve_default(cache: Path, repo: str, ref: str) -> str:
    fetched = _git(cache, ["fetch", "origin", ref], check=False)
    if fetched.returncode != 0:
        detail = _lf(fetched.stderr).decode("utf-8", errors="replace").strip()
        raise BaselineError(
            f"could not fetch baseline ref {ref}{(': ' + detail) if detail else ''}"
        )
    pinned = _fetched_commit(cache)
    if pinned is None:
        raise BaselineError(f"could not resolve baseline ref {ref}")
    return pinned


def _batch_header(header: bytes) -> tuple[bytes, int] | None:
    """(object type, size) from one `git cat-file --batch` header line; None for a missing object."""
    fields = header.rstrip(b"\n").split(b" ")
    if fields[-1] == b"missing":
        return None
    if len(fields) != 3 or fields[1] not in (b"blob", b"commit", b"tree"):
        detail = header.decode("utf-8", errors="replace").strip()
        raise BaselineError(f"unexpected git cat-file response: {detail}")
    try:
        return fields[1], int(fields[2])
    except ValueError as exc:
        raise BaselineError("git cat-file returned an invalid object size") from exc


class _BatchReader:
    """One persistent `git cat-file --batch` reader of `repo` for an invocation, started by its first read:
    a command that opens the baseline and reads nothing through it (a publish pin) spawns no reader."""

    def __init__(self, repo: Path, commit: str):
        self.repo = repo
        self.commit = commit
        self.process: subprocess.Popen | None = None

    def read(self, relpath: str, commit: str | None = None) -> bytes | None:
        return self.blob(f"{commit or self.commit}:template/{relpath}")

    def blob(self, spec: str) -> bytes | None:
        """The object `spec` (`<rev>:<path>`) names, None when it is missing."""
        if self.process is None:
            try:
                self.process = subprocess.Popen(
                    ["git", "-C", str(self.repo), "cat-file", "--batch"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as exc:
                raise BaselineError(f"could not start git cat-file --batch: {exc}") from exc
        if self.process.stdin is None or self.process.stdout is None:
            raise BaselineError("git cat-file --batch pipes are unavailable")
        query = f"{spec}\n".encode("utf-8")
        try:
            self.process.stdin.write(query)
            self.process.stdin.flush()
            header = self.process.stdout.readline()
        except OSError as exc:
            raise BaselineError(f"git cat-file --batch read failed: {exc}") from exc
        if not header:
            raise BaselineError("git cat-file --batch exited before returning a result")
        parsed = _batch_header(header)
        if parsed is None:
            return None
        _kind, size = parsed
        try:
            body = self.process.stdout.read(size)
            separator = self.process.stdout.read(1)
        except OSError as exc:
            raise BaselineError(f"git cat-file --batch body read failed: {exc}") from exc
        if len(body) != size or separator != b"\n":
            raise BaselineError("git cat-file returned a truncated object")
        return body

    def close(self) -> None:
        if self.process is None:
            return
        stdin = self.process.stdin
        if stdin is not None:
            try:
                stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


@dataclass
class BaselineSource:
    path: Path
    sha: str
    batch: _BatchReader
    _exec: frozenset[str] | None = None
    _touches: dict[str, dict[str, list[str]]] = field(default_factory=dict, repr=False, compare=False)

    def read(self, relpath: str) -> bytes | None:
        return self.batch.read(relpath)

    def read_repo(self, relpath: str) -> bytes | None:
        """`relpath` from the baseline repository's root at the pin (outside `template/`)."""
        return self.batch.blob(f"{self.sha}:{relpath}")

    def read_at(self, commit: str, relpath: str) -> bytes | None:
        """`relpath` at another commit of the same object store; None when absent or unreadable."""
        return self.batch.read(relpath, commit)

    def exec_relpaths(self) -> frozenset[str]:
        """Template relpaths the pinned commit stores as 100755."""
        if self._exec is None:
            out = _git(self.path, ["ls-tree", "-r", "-z", self.sha, "--", "template"], check=False).stdout
            self._exec = frozenset(path[len("template/"):] for path, mode in baseline_identity.file_modes(out).items()
                                   if mode == "100755")
        return self._exec

    def touches(self, *, at_pin: bool = True) -> dict[str, list[str]]:
        """Path-changing commits, newest first: the pin's first-parent line (the reconcile points a
        row's carried copy is found on), or every ref (`at_pin=False`, a legacy hash's search)."""
        key = self.sha if at_pin else ""
        if key not in self._touches:
            self._touches[key] = _template_touches(self.path, first_parent=self.sha if at_pin else None)
        return self._touches[key]

    def is_ancestor(self, older: str, newer: str) -> bool:
        """Whether `older` is an ancestor of `newer` in this object store."""
        return _git(self.path, ["merge-base", "--is-ancestor", older, newer], check=False).returncode == 0

    def close(self) -> None:
        self.batch.close()

    def __fspath__(self) -> str:
        return str(self.path)

    def __truediv__(self, value: str) -> Path:
        return self.path / value


def resolve_layers(lock: dict, layers_arg: str | None) -> list[str]:
    """Resolve --layers, the lock profile, or all supported layers."""
    if layers_arg:
        parts = [x.strip() for x in layers_arg.split(",")]
    else:
        profile = lock.get("profile")
        parts = [x.strip() for x in profile.split(",")] if profile else list(FULL_LAYERS)
    bad = [x for x in parts if x not in FULL_LAYERS]
    if bad:
        sys.exit("error: invalid layer value(s): %s — expected pure,coding,godot" % ", ".join(bad))
    seen, out = set(), []
    for item in parts:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    if not out:
        sys.exit("error: --layers resolved to an empty set — expected pure,coding,godot")
    return out


def in_profile(entry: dict, layers: list[str], *, legacy_v1: bool = False) -> bool:
    layer = entry.get("layer")
    if not layer or layer in layers:
        return True
    if layer == "project":
        # A v2 local-row marker, never a wildcard, on either read path.
        return False
    # A v1 lock's other layer names (e.g. "universal", "jmodot") predate the
    # v2 FULL_LAYERS vocabulary; only the v1-lock read path treats one of
    # those as a wildcard. Any other non-profile v2 layer stays excluded.
    return legacy_v1 and layer not in FULL_LAYERS


def _declares_harness(path: Path) -> bool:
    """True when the `.claude/` below `path` belongs to a project root, not to a stray tree: a relative `.claude/...` write
    from a drifted cwd leaves a `.claude/` holding only records. A root holds `.git`, or is a nested root its repo
    declares by tracking a file under its `.claude/`; a directory named `.claude` is never one. Outside any
    repository, or when git cannot run, nothing can judge, so the `.claude/` stands. `_checkout_root.declares_harness`
    answers the same for hooks; this engine runs in a checkout that carries `tools/` without `hooks/`, so it keeps its own."""
    if path.name == ".claude":
        return False
    if (path / ".git").exists():
        return True
    try:
        probe = subprocess.run(["git", "ls-files", "--", ".claude"], cwd=path, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except OSError:
        return True
    return probe.returncode != 0 or bool(probe.stdout.strip())


def project_root() -> Path:
    """The nearest directory whose `.claude/` is a project's (`_declares_harness`), searched upward from cwd but never
    above the git top level: an ancestor `.claude/` outside the repository (a home directory has one) is not
    this project's."""
    start = Path.cwd().resolve()
    path = start
    top = _UNREAD
    while True:
        if (path / ".claude").is_dir() and _declares_harness(path):
            return path
        if top is _UNREAD:  # asked only when the walk must leave cwd: a root at cwd needs no bound
            probe = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=start,
                                   capture_output=True, text=True, stdin=subprocess.DEVNULL)
            top = Path(probe.stdout.strip()).resolve() if probe.returncode == 0 and probe.stdout.strip() else None
        if path == top or path == path.parent:
            break
        path = path.parent
    sys.exit("error: no .claude/ directory found upward from cwd")


def repo_roots(root: Path) -> list[str]:
    """The running checkout's root first, then every other checkout root git reports for this
    repository (`worktree list --porcelain` holds the main checkout and each linked worktree). A
    directory that is no checkout of this repository is never a member."""
    running = str(root).replace("\\", "/")
    roots = [running]
    try:
        result = _git(root, ["worktree", "list", "--porcelain"], check=False)
    except BaselineError:
        return roots
    if result.returncode != 0:
        return roots
    for line in _lf(result.stdout).decode("utf-8", errors="replace").splitlines():
        if not line.startswith("worktree "):
            continue
        other = line[len("worktree "):].strip().replace("\\", "/")
        if other and other not in roots:
            roots.append(other)
    return roots


def load_lock(root: Path) -> dict:
    lock_path = root / LOCK_RELPATH
    if not lock_path.exists():
        sys.exit(f"error: {LOCK_RELPATH} not found — run 'init' first")
    try:
        lock = json.loads(_lf(read_path_bytes(lock_path)).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        sys.exit(f"error: could not read {LOCK_RELPATH}: {exc}")
    subs = lock.get("substitutions")
    if isinstance(subs, dict) and "{{PROJECT_ROOT}}" in subs:
        # Forward substitution renders the running checkout's root, so its tools open their own paths;
        # reverse substitution maps every checkout root, so a row committed from a sibling reads here.
        subs["{{PROJECT_ROOT}}"] = repo_roots(root)
    return lock


def save_lock(root: Path, lock: dict) -> None:
    """Write the lock through `lock_merge.dump_lock` and a same-directory atomic replace. Every row's
    `judged` block is pruned first, so no writer can re-introduce a copy of what `status` already says."""
    for relpath, entry in (lock.get("files") or {}).items():
        if isinstance(entry, dict):
            _prune_judged(entry, relpath)
    to_write = dict(lock)
    subs = lock.get("substitutions")
    if isinstance(subs, dict) and "{{PROJECT_ROOT}}" in subs:
        to_write["substitutions"] = {**subs, "{{PROJECT_ROOT}}": ""}
    payload = lock_merge.dump_lock(to_write)
    lock_path = root / LOCK_RELPATH
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=lock_path.name + ".", suffix=".tmp", dir=str(lock_path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_lf(payload))
            stream.flush()
            os.fsync(stream.fileno())
        replace_path(temporary, lock_path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass



def _try_os_lock(handle) -> bool:
    """Take an exclusive, non-blocking OS lock on the open mutex file; False when another holds it."""
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_os_lock(handle) -> None:
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _file_mutex(mutex: Path, what: str, wait_s: float):
    """Serialize on an OS file lock over a persistent mutex file.

    The OS drops the lock when its holder exits, so a crashed holder never needs a staleness
    guess. The earlier pid-file mutex had two races: a waiter deleted a mutex whose creator had
    not yet written its pid, and `os.kill(pid, 0)` is not a liveness probe on Windows."""
    mutex.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    with open(mutex, "a+b") as handle:
        while not _try_os_lock(handle):
            if time.monotonic() >= deadline:
                raise BaselineError(f"{what} mutex is held for more than {wait_s:.0f} seconds")
            time.sleep(0.05)
        try:
            yield
        finally:
            _release_os_lock(handle)


def lock_mutex(root: Path):
    """Serialize lock mutations."""
    return _file_mutex(root / LOCK_MUTEX_RELPATH, "baseline lock", 30.0)


def require_v2_lock(lock: dict) -> None:
    """Refuse nonmigration writes before creating outputs, caches or journals."""
    if lock.get("schema") != 2:
        raise BaselineError("v1 lock is read-only; run migrate first")


def mutate_lock(root: Path, mutator, *, allow_v1: bool = False,
                source: BaselineSource | Path | None = None):
    """Apply a mutation to a fresh lock snapshot under the lock mutex. With `source`, the snapshot
    is migrated first, so the save writes the S2 shape rather than a legacy one."""
    if not allow_v1:
        require_v2_lock(load_lock(root))
    with lock_mutex(root):
        lock = load_lock(root)
        if not allow_v1:
            require_v2_lock(lock)
        if source is not None:
            migrate_lock(lock, source, root)
        result = mutator(lock)
        if result is not NO_CHANGE:
            save_lock(root, lock)
        return result


NO_CHANGE = object()


def _sub_values(value) -> list[str]:
    """A substitution's values: one string, or the checkout roots a `{{PROJECT_ROOT}}` pair carries."""
    values = value if isinstance(value, (list, tuple)) else (value,)
    return [str(item) for item in values if item not in (None, "")]


def forward_sub(text: str, subs: dict) -> str:
    for placeholder, value in subs.items():
        values = _sub_values(value)
        if values:
            text = text.replace(placeholder, values[0])
    return text


_PATH_PATTERNS: dict[tuple[str, ...], re.Pattern | None] = {}


def _path_pattern(values: tuple[str, ...]) -> re.Pattern | None:
    """Any of `values`, longest first, matched only as a whole path: never inside a longer directory
    name (`<root>--twin`, `<root>.old`, `<root>-backup`), which is another directory. Cached per value set."""
    if values not in _PATH_PATTERNS:
        present = sorted({value for value in values if value}, key=len, reverse=True)
        bounded = (r"(?<![\w.-])" + re.escape(value) + r"(?![\w-]|\.\w)" for value in present)
        _PATH_PATTERNS[values] = re.compile("|".join(bounded)) if present else None
    return _PATH_PATTERNS[values]


def reverse_sub(text: str, subs: dict) -> str:
    pairs = [(placeholder, value) for placeholder, raw in subs.items() for value in _sub_values(raw)]
    for placeholder, value in sorted(pairs, key=lambda pair: -len(pair[1])):
        if value not in text:
            continue
        if re.search(r"[\\/:]", value):
            text = _path_pattern((value,)).sub(lambda _match, token=placeholder: token, text)
        else:
            text = re.sub(rf"\b{re.escape(value)}\b", placeholder, text)
    return text


def _open_source(lock: dict, root: Path, baseline_dir: str | None) -> BaselineSource:
    repo = str(lock.get("baseline_repo", ""))
    ref = str(lock.get("baseline_ref", "main"))
    if not repo:
        raise BaselineError("lock has no baseline_repo")
    if baseline_dir:
        path = Path(baseline_dir).resolve()
        _assert_origin(path, repo, f"{path} is not a git baseline repository")
        pinned = _git_sha(path, "HEAD")
    else:
        cache = (root / CACHE_CLONE).resolve()
        # Concurrent engine runs share one cache: a second clone, replace or fetch mid-way sees a
        # half-built repository, so only one process sets up and fetches it at a time.
        with _file_mutex(root / CACHE_MUTEX_RELPATH, "baseline cache", 300.0):
            if cache.exists():
                try:
                    _assert_origin(cache, repo, f"baseline cache at {cache} is not a git repository")
                except _NotRepository:
                    raise
                except BaselineError:
                    if _has_linked_worktree(cache):
                        raise BaselineError(
                            f"baseline cache origin mismatch at {cache} while linked worktrees exist"
                        )
                    path = _replace_cache(cache, repo)
                else:
                    path = cache
            else:
                path = cache
                _clone_no_checkout(repo, path)
            pinned = _resolve_default(path, repo, ref)
            # Author worktrees share this clone's config, so a direct push from any of them is scanned.
            engine = root / ".claude/tools/baseline_identity.py"
            try:
                baseline_identity.install_push_hook(
                    path, engine if engine.is_file() else Path(baseline_identity.__file__))
            except (OSError, baseline_identity.IdentityError) as exc:
                raise BaselineError(f"could not install the shared repo's push scan: {exc}") from exc
    return BaselineSource(path, pinned, _BatchReader(path, pinned))


def ensure_baseline(lock: dict, root: Path, baseline_dir: str | None) -> BaselineSource:
    """Resolve one pinned commit and open one object-store batch reader."""
    return _open_source(lock, root, baseline_dir)


def baseline_commit(baseline: BaselineSource | Path) -> str | None:
    if isinstance(baseline, BaselineSource):
        return baseline.sha
    try:
        return _git_sha(Path(baseline), "HEAD")
    except BaselineError:
        return None


def _read_upstream_bytes(baseline: BaselineSource | Path, relpath: str) -> bytes | None:
    if isinstance(baseline, BaselineSource):
        return baseline.read(relpath)
    path = Path(baseline)
    commit = baseline_commit(path)
    if not commit:
        return None
    batch = _BatchReader(path, commit)
    try:
        return batch.read(relpath)
    finally:
        batch.close()


def row_text(relpath: str, data: bytes) -> str:
    """A row's bytes as the text every hash and comparison reads: a binary row keeps its raw bytes."""
    if is_binary(data):
        return BinaryText(data)
    return strip_provenance(relpath, _lf(data)).decode("utf-8", errors="replace")


def rendered_upstream(relpath: str, data: bytes, subs: dict) -> str:
    """Baseline bytes in this project's form: placeholders substituted; a binary row is never substituted."""
    text = row_text(relpath, data)
    return text if isinstance(text, BinaryText) else forward_for(relpath, text, subs)


def rendered_for_upstream(relpath: str, data: bytes, subs: dict) -> str:
    """This project's bytes in the baseline's form: placeholders restored; a binary row is never substituted."""
    text = row_text(relpath, data)
    return text if isinstance(text, BinaryText) else reverse_for(relpath, text, subs)


def upstream_text(baseline: BaselineSource | Path, relpath: str, subs: dict) -> str | None:
    data = _read_upstream_bytes(baseline, relpath)
    return None if data is None else rendered_upstream(relpath, data, subs)


def local_text_raw(root: Path, relpath: str) -> str | None:
    """A local row's text exactly as this checkout holds it, for a read that parses the file or tests
    its own bytes. A comparison against an upstream rendering reads `local_text`."""
    path = root / relpath
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return row_text(relpath, data)


def render_local(relpath: str, text: str, subs: dict) -> str:
    """`text` as this checkout reads it: a row committed from a sibling checkout holds that checkout's
    root, which renders as this checkout's root. Only checkout roots are remapped, in one pass; a path
    no checkout of this repository has is left alone, a literal placeholder stays literal, a binary row
    keeps its raw bytes, and a PLACEHOLDER_OK row names the token rather than using it."""
    if isinstance(text, BinaryText) or relpath in PLACEHOLDER_OK:
        return text
    values = tuple(_sub_values(subs.get("{{PROJECT_ROOT}}")))
    pattern = _path_pattern(values)
    if pattern is None:
        return text
    # Roots map straight to this root: a literal placeholder already in the text never ran its forward
    # substitution, so it stays visible and compares unequal to the upstream rendering.
    return pattern.sub(lambda _match: values[0], text)


def local_text(root: Path, relpath: str, subs: dict) -> str | None:
    """A local row as this checkout reads it (`render_local`): the form every comparison against an
    upstream rendering uses, so a row committed from a sibling checkout compares equal here."""
    text = local_text_raw(root, relpath)
    return None if text is None else render_local(relpath, text, subs)


ADAPTATION_JSON_RELPATH = ".claude/skills/project_subsystems/adaptation.json"


def check_adaptation_contract(root: Path, *, missing_ok: bool = False) -> None:
    """Design §8: `classify`, `compose` and `publish` exit 1 -- naming the file, or the
    file and key -- when the consumer lock exists and the `project_subsystems` adaptation
    contract is missing or malformed:
      - `adaptation.json` is absent, unparseable, or not a JSON object;
      - a known key (`adaptation.DEFAULTS`/`_TYPES`) is wrong-typed; unknown keys are
        ignored, matching `adaptation.load()`;
      - `SKILL.md` is absent, or its `subsystems:` YAML block is absent or unparseable.

    Advisory hooks keep `adaptation.load()`'s lenient (default-plus-warning) behavior --
    this is the harder contract the three operations enforce directly, without calling
    `load()`, because a hook must never block and these three must. Called before those
    operations read or write anything else, so a refusal leaves no lock write, journal or
    output. A consumer with no lock yet is not checked here -- `load_lock` refuses that on
    its own path, with its own message, before any of the three operations run.
    """
    if not (root / LOCK_RELPATH).is_file():
        return

    adaptation_text = local_text_raw(root, ADAPTATION_JSON_RELPATH)
    if adaptation_text is None and missing_ok:
        adaptation_text = "{}"
    if adaptation_text is None:
        raise BaselineError(f"adaptation contract: {ADAPTATION_JSON_RELPATH} is missing")
    try:
        raw = json.loads(adaptation_text)
    except json.JSONDecodeError as exc:
        raise BaselineError(
            f"adaptation contract: {ADAPTATION_JSON_RELPATH} is unparseable: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise BaselineError(f"adaptation contract: {ADAPTATION_JSON_RELPATH} is not a JSON object")
    for key, expected in adaptation._TYPES.items():
        if key not in raw:
            continue
        if adaptation.wrong_type(raw[key], expected):
            raise BaselineError(
                f"adaptation contract: {ADAPTATION_JSON_RELPATH} key '{key}' is wrong-typed "
                f"(want {expected.__name__})"
            )

    skill_relpath = baseline_identity.DEFAULT_SUBSYSTEMS_PATH
    skill_text = local_text_raw(root, skill_relpath)
    if skill_text is None and missing_ok:
        return
    if skill_text is None:
        raise BaselineError(f"adaptation contract: {skill_relpath} is missing")
    if not baseline_identity.parse_subsystems_yaml(skill_text):
        raise BaselineError(
            f"adaptation contract: {skill_relpath} subsystems YAML block is absent or unparseable"
        )


def retired_key_lines(root: Path) -> list[str]:
    """One line per retired project-data key the project's `adaptation.json` still holds (`adaptation.retired_keys`)."""
    text = local_text_raw(root, ADAPTATION_JSON_RELPATH)
    try:
        data = json.loads(text) if text is not None else None
    except json.JSONDecodeError:
        data = None  # `check_adaptation_contract` refuses an unparseable file where a lock exists
    return adaptation.retired_keys(data) if isinstance(data, dict) else []


CANDIDATE_EXCLUDE_PREFIXES = (
    ".claude/.cache/", ".claude/logs/", ".claude/worktrees/",
    ".claude/sessions/", ".claude/plans/", ".claude/scratch/",
)
CANDIDATE_EXCLUDE_NAMES = (
    "baseline.lock.json", "settings.local.json", "tool_resource_classes.txt",
    "self_evaluate_archive*", "worklog-pending*",
    "*.pyc", "*.bak", ".gitkeep",
)


PLACEHOLDER_OK = {
    ".claude/commands/sync_baseline.md",
    ".claude/tools/baseline_sync.py",
    ".claude/tools/extract_subagent_tools.py",
    ".claude/tests/test_baseline_identity.py",
    ".claude/tests/test_baseline_sync_doctor.py",
    ".claude/worklog-titles.md",
}


def forward_for(relpath: str, text: str, subs: dict) -> str:
    """`forward_sub`, except a PLACEHOLDER_OK file keeps its tokens: it names them rather than uses them."""
    return text if relpath in PLACEHOLDER_OK else forward_sub(text, subs)


def reverse_for(relpath: str, text: str, subs: dict) -> str:
    """`reverse_sub`, except a PLACEHOLDER_OK file publishes byte-for-byte, as `forward_for` pulls it."""
    return text if relpath in PLACEHOLDER_OK else reverse_sub(text, subs)


def residual_placeholders(root: Path, lock: dict) -> list[tuple[str, list[str]]]:
    keys = list(lock.get("substitutions", {}))
    hits = []
    for relpath, entry in lock["files"].items():
        if entry.get("status") not in ("tracked", "watch") or relpath in PLACEHOLDER_OK:
            continue
        text = local_text_raw(root, relpath)
        if text is None or isinstance(text, BinaryText):
            continue
        found = sorted(key for key in keys if key in text)
        if found:
            hits.append((relpath, found))
    return sorted(hits)


LAYER_FILE_BY_LAYER = {"pure": "CLAUDE.core.md", "coding": "CLAUDE.coding.md", "godot": "CLAUDE.godot.md"}
LAYER_FILES = tuple(LAYER_FILE_BY_LAYER.values())


def unimported_layer_files(root: Path) -> list[str]:
    """Layer doctrine files present in `.claude/` that the project's CLAUDE.md never `@`-imports.
    A pull can deliver a new layer file; nothing loads it until CLAUDE.md names it."""
    claude = root / ".claude" / "CLAUDE.md"
    text = claude.read_text(encoding="utf-8") if claude.exists() else ""
    imported = {line.strip()[1:] for line in text.splitlines() if line.strip().startswith("@")}
    return [f".claude/{name}" for name in LAYER_FILES
            if (root / ".claude" / name).exists() and name not in imported]


def _missing_error(relpath: str) -> BaselineError:
    return BaselineError(f"missing upstream: {relpath}")


def cmd_diff(root: Path, lock: dict, baseline: BaselineSource, relpath: str,
             layers: list[str]) -> None:
    entry = lock["files"].get(relpath)
    if entry is not None and not in_profile(entry, layers, legacy_v1=lock.get("schema") != 2):
        print(f"skip (outside profile): {relpath}")
        return
    up = upstream_text(baseline, relpath, lock["substitutions"])
    if up is None:
        raise _missing_error(relpath)
    lo = local_text(root, relpath, lock["substitutions"]) or ""
    sys.stdout.writelines(difflib.unified_diff(
        up.splitlines(keepends=True), lo.splitlines(keepends=True),
        fromfile=f"baseline/{relpath}", tofile=f"local/{relpath}"
    ))


def _ignored_untracked(root: Path, relpaths: list[str]) -> list[str]:
    """The paths a `.gitignore` rule hides from `git add` and the index does not already hold."""
    found: set[str] = set()
    for start in range(0, len(relpaths), 200):
        chunk = relpaths[start:start + 200]
        result = _git(root, ["check-ignore", "--", *chunk], check=False)
        if result.returncode == 0:
            found.update(_lf(result.stdout).decode("utf-8", errors="replace").splitlines())
    return [relpath for relpath in relpaths if relpath in found]


def _manifest_layer_map(root: Path, baseline_dir: str | None) -> dict[str, str]:
    for candidate in (Path(baseline_dir).resolve() if baseline_dir else None,
                      root / CACHE_CLONE):
        if candidate is None or not (candidate / MANIFEST_NAME).is_file():
            continue
        try:
            manifest = json.loads(_lf((candidate / MANIFEST_NAME).read_bytes()).decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        return {entry["path"]: entry["layer"] for entry in manifest["files"]}
    return {}


_SHIPPED_STATUSES = ("tracked", "forked")


def _is_proof_path(relpath: str) -> bool:
    return relpath.startswith(".claude/tests/") and relpath.rsplit("/", 1)[-1].startswith("test_")


def _proof_subjects(root: Path, lock: dict) -> dict[str, dict[str, str]]:
    """`{proof: {tool row: its status}}` over every tool row of the lock, read from the proof's side: the proofs
    `_bound_proofs` binds by name, plus the proofs the runner's own selection (`Catalog.bindings`) binds to the tool
    by what the proof imports, loads or runs, so a proof named for a behavior still reaches its subject."""
    files = lock.get("files") or {}
    tools = [rel for rel, row in files.items() if _TOOL_RELPATH.search(rel)]
    subjects: dict[str, dict[str, str]] = {}
    if not tools:
        return subjects
    catalog = _proof_catalog()
    reached = catalog.Catalog.open(catalog.View.worktree(root)).bindings(tools, include_excluded=True)
    named = _bound_proofs(root, tools)
    for tool in tools:
        for proof in dict.fromkeys(named[tool] + reached[tool]):
            subjects.setdefault(proof, {})[tool] = _entry_status(files[tool])
    return subjects


def _proofs_of_shipped_tools(root: Path, lock: dict) -> set[str]:
    """Proof files bound to a shipped tool row: the only row-less tests `candidates` lists (X2 D1)."""
    return {proof for proof, tools in _proof_subjects(root, lock).items()
            if any(status in _SHIPPED_STATUSES for status in tools.values())}


def _held_proofs(root: Path, lock: dict, only: list[str] | None = None) -> dict[str, list[tuple[str, str]]]:
    """`{proof: [(subject tool, status)]}` for each `local` proof row whose every subject ships and which no
    `keep-local` verdict on its current content settles. Facts for the judge, never a verdict: whether the proof
    plants its own fixtures (ships with its subjects) or reads this project's data (stays) is the judge's."""
    files = lock.get("files") or {}
    pending = [rel for rel in (only if only is not None else files)
               if rel in files and _is_proof_path(rel) and _entry_status(files[rel]) == "local"
               and not files[rel].get("absent")]
    current = _content_shas(root, pending) if pending else {}
    pending = [rel for rel in pending if current.get(rel) is not None
               and not _keep_local_current(files[rel], current[rel])]
    if not pending:
        return {}
    subjects = _proof_subjects(root, lock)
    named_for = _proof_catalog().named_for
    held = {}
    for proof in pending:
        # A subject is a bound tool the proof is named for; a tool it reaches only through an import is a dependency.
        name = proof.rsplit("/", 1)[-1]
        tools = sorted((tool, status) for tool, status in subjects.get(proof, {}).items()
                       if named_for(name, os.path.splitext(tool.rsplit("/", 1)[-1])[0]) and (root / tool).is_file())
        if tools and all(status in _SHIPPED_STATUSES for _tool, status in tools):
            held[proof] = tools
    return held


def _held_proof_line(relpath: str, subjects: list[tuple[str, str]]) -> str:
    listed = ", ".join(f"{tool} {status}" for tool, status in subjects)
    return (f"held-proof: {relpath} (subjects: {listed}); a proof that plants its own fixtures ships with them "
            f"(`classify {relpath} --status tracked`), one that reads project data stays "
            f"(`judge {relpath} --verdict keep-local`)")


def candidate_paths(root: Path, lock: dict, relpaths: list[str]) -> list[str]:
    """The committed `.claude/` paths among `relpaths` that still need a decision: no row, not never_ship,
    not excluded, and not a row-less test of no shipped tool. `candidates` and publish's classify share it."""
    import fnmatch
    subjects = _proofs_of_shipped_tools(root, lock)
    found = []
    for relpath in sorted(relpaths):
        if relpath == LOCK_RELPATH or row_status(lock, relpath) is not None:
            continue
        if any(relpath.startswith(prefix) for prefix in CANDIDATE_EXCLUDE_PREFIXES):
            continue
        name = relpath.rsplit("/", 1)[-1]
        if _is_proof_path(relpath) and relpath not in subjects:
            continue
        if any(fnmatch.fnmatch(name, pattern) for pattern in CANDIDATE_EXCLUDE_NAMES):
            continue
        found.append(relpath)
    return found


def cmd_candidates(root: Path, lock: dict, layers: list[str], baseline_dir: str | None) -> None:
    result = _git(root, ["ls-files", "--", ".claude"], check=False)
    if result.returncode != 0:
        sys.exit("error: candidates requires the project to be a git repository "
                 "(it scans committed .claude/ files) — run git init + commit first")
    manifest_layers = _manifest_layer_map(root, baseline_dir)
    found = False
    outside = 0
    for relpath in candidate_paths(root, lock, _lf(result.stdout).decode(errors="replace").splitlines()):
        layer = manifest_layers.get(relpath)
        if layer is not None and layer not in layers:
            outside += 1
            continue
        print(relpath)
        found = True
    if not found and outside == 0:
        print("(no candidates — every committed .claude/ artifact is known to the lock)")
    if set(layers) != set(FULL_LAYERS):
        print(f"profile: {','.join(layers)} — {outside} candidate(s) outside profile not shown")


def _validate_relpath(relpath: str) -> str:
    if not isinstance(relpath, str) or not relpath.startswith(".claude/"):
        raise UsageError(f"invalid relpath: {relpath!r}")
    if relpath != relpath.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in relpath):
        raise UsageError(f"invalid relpath (edge whitespace or control character): {relpath!r}")
    if "\\" in relpath or re.match(r"^[A-Za-z]:", relpath):
        raise UsageError(f"invalid relpath: {relpath!r}")
    parts = relpath.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise UsageError(f"invalid relpath: {relpath!r}")
    normalized = "/".join(parts)
    if normalized != relpath:
        raise UsageError(f"invalid relpath: {relpath!r}")
    return relpath


def _validate_relpaths(relpaths: list[str]) -> None:
    for relpath in relpaths:
        _validate_relpath(relpath)


def resolve_layers_v2(lock: dict, layers_arg: str | None) -> list[str]:
    if layers_arg is not None:
        value = layers_arg
    else:
        profile = lock.get("profile")
        profile_parts = [part.strip() for part in str(profile).split(",")] if profile else []
        value = ",".join(profile_parts) if profile_parts and all(part in FULL_LAYERS for part in profile_parts) else ",".join(FULL_LAYERS)
    parts = [part.strip() for part in value.split(",")]
    if not parts or any(part not in FULL_LAYERS for part in parts if part):
        bad = [part for part in parts if part not in FULL_LAYERS]
        raise UsageError("invalid layer value(s): " + ", ".join(bad))
    result = []
    for part in parts:
        if part and part not in result:
            result.append(part)
    if not result:
        raise UsageError("--layers resolved to an empty set")
    return result


def _cat_file_many(repo: Path, specs: list[str]) -> list[bytes | None] | None:
    """Blob bytes for each object spec from one `git cat-file --batch` run: None for a spec that is
    missing or not a blob, and None overall when git cannot read `repo` (not a repository)."""
    if not specs:
        return []
    try:
        result = subprocess.run(
            ["git", "-C", _repo_arg(repo), "-c", "core.longpaths=true", "cat-file", "--batch"],
            input="".join(spec + "\n" for spec in specs).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise BaselineError(f"git cat-file --batch failed: {exc}") from exc
    if result.returncode != 0:
        return None
    out, pos, blobs = result.stdout, 0, []
    for _spec in specs:
        end = out.find(b"\n", pos)
        if end < 0:
            raise BaselineError("git cat-file --batch returned fewer results than queries")
        parsed = _batch_header(out[pos:end + 1])
        pos = end + 1
        if parsed is None:
            blobs.append(None)
            continue
        kind, size = parsed
        if out[pos + size:pos + size + 1] != b"\n":
            raise BaselineError("git cat-file returned a truncated object")
        blobs.append(out[pos:pos + size] if kind == b"blob" else None)
        pos += size + 1
    return blobs


def _git_contents(root: Path, relpaths: list[str]) -> dict[str, bytes]:
    """LF bytes of each path the index holds, else HEAD, from two `git cat-file --batch` runs in all.
    One `git show` per path, two for an uncommitted one, cost 2,300 spawns and 35 s on a 575-file
    bootstrap under Windows process creation."""
    found: dict[str, bytes] = {}
    pending = list(dict.fromkeys(relpaths))
    # An intent-to-add entry (`git add -N`) holds the empty blob, not the file; its content is the working copy.
    # No pathspec: a few hundred paths overrun the Windows command-line limit.
    ita = subprocess.run(["git", "-C", str(root), "diff", "--name-only", "-z", "--diff-filter=A"],
                         capture_output=True, check=False, stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace").split("\0")
    wanted = set(pending)
    for relpath in [p for p in ita if p in wanted]:
        try:
            found[relpath] = _lf((root / relpath).read_bytes())
        except OSError:
            continue
    pending = [relpath for relpath in pending if relpath not in found]
    for prefix in (":", "HEAD:"):
        if not pending:
            break
        blobs = _cat_file_many(root, [prefix + relpath for relpath in pending])
        if blobs is None:
            break
        found.update((relpath, _lf(data)) for relpath, data in zip(pending, blobs) if data is not None)
        pending = [relpath for relpath in pending if relpath not in found]
    return found


def _content_bytes_many(root: Path, relpaths: list[str]) -> dict[str, bytes | None]:
    """Read each index blob, then HEAD, then an uncommitted bootstrap copy."""
    contents: dict[str, bytes | None] = dict(_git_contents(root, relpaths))
    for relpath in relpaths:
        if relpath not in contents:
            try:
                contents[relpath] = _lf((root / relpath).read_bytes())
            except OSError:
                contents[relpath] = None
    return {relpath: (strip_provenance(relpath, data) if data is not None else None)
            for relpath, data in contents.items()}


def _content_bytes(root: Path, relpath: str) -> bytes | None:
    """Read the index blob, then HEAD, then an uncommitted bootstrap copy."""
    return _content_bytes_many(root, [relpath])[relpath]


def _content_shas(root: Path, relpaths: list[str]) -> dict[str, str | None]:
    return {relpath: (sha(data) if data is not None else None)
            for relpath, data in _content_bytes_many(root, relpaths).items()}


def _content_sha(root: Path, relpath: str) -> str | None:
    data = _content_bytes(root, relpath)
    return sha(data) if data is not None else None


def _git_clean_path(root: Path, relpath: str) -> bool:
    result = _git(root, ["--no-optional-locks", "status", "--porcelain", "--", relpath], check=False)
    return result.returncode == 0 and not result.stdout.strip()


def _source_root_bytes(source: BaselineSource | Path, relpath: str) -> bytes | None:
    if isinstance(source, BaselineSource):
        if relpath.startswith("template/"):
            spec = relpath[len("template/"):]
            return _read_upstream_bytes(source, spec)
        data = source.batch.blob(f"{source.sha}:{relpath}")
        return _lf(data) if data is not None else None
    path = Path(source)
    commit = baseline_commit(path)
    if not commit:
        return None
    result = _git(path, ["show", f"{commit}:{relpath}"], check=False)
    return _lf(result.stdout) if result.returncode == 0 else None


_MANIFEST_ITEMS: dict[tuple, dict[str, dict]] = {}


def _manifest_items_v2(source: BaselineSource | Path) -> dict[str, dict]:
    key = (id(source), getattr(source, "sha", None))
    if key in _MANIFEST_ITEMS:
        return _MANIFEST_ITEMS[key]
    raw = _source_root_bytes(source, MANIFEST_NAME)
    items: dict[str, dict] = {}
    if raw is not None:
        try:
            value = json.loads(_lf(raw).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            value = {}
        items = {
            item["path"]: item
            for item in value.get("files", [])
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        }
    if isinstance(source, BaselineSource):
        _MANIFEST_ITEMS[key] = items
    return items


def _manifest_layers_v2(source: BaselineSource | Path, root: Path) -> dict[str, str]:
    return {relpath: item.get("layer") for relpath, item in _manifest_items_v2(source).items()}


def _seed_rows(root: Path, relpath: str, layer: str | None, files: dict,
               layers: list[str]) -> dict[str, dict]:
    """A manifest `sync: seed` path is project-owned once it exists locally: a `local` row. Its
    `settings.project.json` seed also makes `.claude/settings.json` a `composed` row when both
    inputs are on disk and no row decides it yet (§9: settings.json is never a manifest entry);
    the row's inputs carry the adopted layers' settings overlays."""
    rows = {relpath: {"status": "local", "layer": layer}}
    if relpath.endswith("settings.project.json"):
        composed_relpath = str(Path(relpath).parent / "settings.json").replace("\\", "/")
        composed_inputs = settings_composed_inputs(root, WATCH_COMPOSED_INPUTS.get(composed_relpath, []), layers)
        if (composed_relpath not in files and composed_inputs
                and all((root / p).is_file() for p in composed_inputs)):
            rows[composed_relpath] = {
                "status": "composed",
                "layer": layer,
                "inputs": composed_inputs,
            }
    return rows


def _unrowed_manifest_paths(lock: dict, items: dict[str, dict], layers: list[str]) -> list[str]:
    """The manifest paths in the profile that have no lock row: what `check` lists as `new-upstream` or
    `offered` and a bare pull adopts. A `never_ship` prefix is the project's own directory, so it hides an
    `offer` or `seed` the baseline lists there, never an `auto` row: a shipped proof may read that file."""
    owned = tuple(lock.get("never_ship") or ())
    files = lock.get("files") or {}
    return sorted(relpath for relpath, item in items.items()
                  if relpath not in files and (not item.get("layer") or item["layer"] in layers)
                  and not (relpath.startswith(owned) and item.get("sync") in ("offer", "seed")))


def _upstream_sha(source: BaselineSource | Path, relpath: str, substitutions: dict) -> str | None:
    text = upstream_text(source, relpath, substitutions)
    return sha(text.encode("utf-8")) if text is not None else None


def _decision(root: Path, relpath: str, verdict: str | None, *, sha_value: str | None = None,
              borderline: bool = False, accepted_hits: list[str] | None = None) -> dict | None:
    """A judged block: the content it judged, the verdict when that says more than `status`, and the
    flags a verdict carries. `save_lock` prunes it against the row's status."""
    if sha_value is None:
        sha_value = _content_sha(root, relpath)
    if sha_value is None:
        return None
    block: dict = {"sha": sha_value}
    if verdict is not None:
        block["verdict"] = verdict
    if borderline:
        block["borderline"] = True
    if accepted_hits:
        block["accepted_hits"] = sorted(accepted_hits)
    return block


STATUS_VERDICT = {"local": "keep-local", "forked": "fork", "composed": "keep-local"}


def _status_says(relpath: str, status: str, verdict: str | None) -> bool:
    """Whether `status` already carries `verdict`. A local proof's keep-local is its judge's recorded decision
    on its shipped subjects (`_held_proofs`), which the row's status alone cannot say, so it is kept."""
    return STATUS_VERDICT.get(status) == verdict and not (status == "local" and _is_proof_path(relpath))


def _prune_judged(entry: dict, relpath: str) -> None:
    """Keep only what `status` cannot say: a verdict it does not imply, a `sha` a reader needs
    (an open verdict, a fork, a retriage-class local row), and the flags. Everything else is a copy."""
    judged = entry.get("judged")
    if not isinstance(judged, dict) or not judged:
        entry.pop("judged", None)
        return
    status = _entry_status(entry)
    verdict = judged.get("verdict")
    if verdict is not None and status != "tracked" and _status_says(relpath, status, verdict):
        judged.pop("verdict", None)
    keeps_sha = (bool(judged.get("verdict")) or status == "forked"
                 or (status == "local" and relpath.startswith(RETRIAGE_LOCAL_PREFIXES)
                     and not relpath.endswith(".jsonl")))
    if not keeps_sha:
        judged.pop("sha", None)
    if not judged.get("borderline"):
        judged.pop("borderline", None)
    if not judged:
        entry.pop("judged", None)


def _row_base(lock: dict, entry: dict) -> str | None:
    """The upstream commit a row's local copy last reconciled with: its own `base`, else the pin.
    An explicit `base: null` is a recorded unknown (a legacy `hash` naming no baseline commit),
    never a guess the pin stands in for."""
    if "base" in entry:
        return entry["base"]
    return lock.get("synced_commit")


def _reconcile_base(source: BaselineSource | Path, lock: dict, relpath: str, entry: dict,
                    local: str | None) -> str | None:
    """`_row_base`, except a copy equal to upstream at the lock's pin reconciled at the pin. A row can
    keep a `base` older than the pin its copy already matches (a hand-edited lock); read at that base,
    the copy looks diverged and a 3-way merge over it re-applies what both sides already share."""
    base = _row_base(lock, entry)
    pin = lock.get("synced_commit")
    if (base and pin and base != pin and local is not None
            and _upstream_text_at(source, relpath, pin, lock.get("substitutions", {})) == local):
        return pin
    return base


def _reconcile_text(root: Path, source: BaselineSource | Path, lock: dict, relpath: str, entry: dict,
                    local: str | None, upstream: str | None) -> str | None:
    subs = lock.get("substitutions", {})
    base = _reconcile_base(source, lock, relpath, entry, local)
    text = _upstream_text_at(source, relpath, base, subs)
    if (base and local is not None and local != text and upstream != text
            and _entry_status(entry) == "tracked" and isinstance(source, BaselineSource)):
        # Exact carried copies on the published line advance a stale row base. A side branch, a
        # version predating the recorded base, or an uncommitted copy is not evidence of a carry.
        for commit in source.touches().get(relpath, ()):
            if commit == base:
                break
            if _upstream_text_at(source, relpath, commit, subs) != local:
                continue
            if source.is_ancestor(base, commit) and _git_clean_path(root, relpath):
                return local
    return text


_PIN_BASE = object()
_TOUCHES_CACHE: dict[tuple[str, str | None], dict[str, list[str]]] = {}


def _template_touches(source: BaselineSource | Path, *, first_parent: str | None = None) -> dict[str, list[str]]:
    """Path-changing commits, newest first. One history walk for all rows at the selected pin;
    legacy hash migration (no pin argument) still searches every ref."""
    repo = str(source.path if isinstance(source, BaselineSource) else source)
    key = (repo, first_parent)
    cached = _TOUCHES_CACHE.get(key)
    if cached is None:
        revisions = ["--first-parent", "--diff-merges=first-parent", first_parent] if first_parent else ["--all"]
        log = _git(Path(repo), ["log", *revisions, "--format=%H", "--name-only", "--", "template/"],
                   check=False)
        cached = {}
        commit = None
        for line in log.stdout.decode("utf-8", errors="replace").splitlines():
            if not line:
                continue
            if len(line) == 40 and all(char in "0123456789abcdef" for char in line):
                commit = line
            elif line.startswith("template/") and commit is not None:
                cached.setdefault(line[len("template/"):], []).append(commit)
        _TOUCHES_CACHE[key] = cached
    return cached


def _legacy_base(source: BaselineSource | Path, relpath: str, recorded: str,
                 subs: dict) -> str | None | object:
    """The newest baseline commit whose rendered copy of `relpath` hashes to `recorded`; `_PIN_BASE`
    when the pin's own copy does (the default base already records it); None when no commit does."""
    upstream = upstream_text(source, relpath, subs)
    if upstream is not None and sha(upstream.encode("utf-8")) == recorded:
        return _PIN_BASE
    repo = source.path if isinstance(source, BaselineSource) else Path(source)
    reader = getattr(source, "read_at", None)
    commits = (source.touches(at_pin=False) if isinstance(source, BaselineSource)
               else _template_touches(repo))
    for commit in commits.get(relpath, ()):
        if reader is not None:
            data = reader(commit, relpath)
        else:
            result = _git(repo, ["show", f"{commit}:template/{relpath}"], check=False)
            data = _lf(result.stdout) if result.returncode == 0 else None
        if data is None:
            continue
        if sha(rendered_upstream(relpath, data, subs).encode("utf-8")) == recorded:
            return commit
    return None


def _drop_never_ship_rows(lock: dict) -> None:
    """X2 D2: a `local` row under a `never_ship` prefix records no decision, since the prefix already
    says the path never ships. Its `absent` rows (a declined upstream file) stay. Dropping it changes
    no state: `row_status` reads the same `local` from the prefix."""
    prefixes = tuple(lock.get("never_ship") or ())
    if not prefixes:
        return
    files = lock.get("files") or {}
    for relpath in [relpath for relpath in files if relpath.startswith(prefixes)]:
        entry = files[relpath]
        if (isinstance(entry, dict) and _entry_status(entry) == "local"
                and not entry.get("absent")):
            del files[relpath]


def _validate_never_ship_prefix(prefix: str) -> str:
    parts = prefix.split("/")
    if (not prefix.startswith(".claude/") or not prefix.endswith("/") or "\\" in prefix
            or "//" in prefix or ".." in parts or "." in parts or re.match(r"^[A-Za-z]:", prefix)):
        raise UsageError(f"never-ship takes a directory prefix under .claude/ ending in '/': {prefix!r}")
    return prefix


def v2_never_ship(root: Path, prefixes: list[str], source: BaselineSource) -> int:
    """Set the lock's `never_ship` prefixes (replacing them) and drop the `local` rows they now own.
    Saves through `mutate_lock` with the baseline source, like every other writer, so the save also
    migrates the lock. The one writer of that policy: a hand edit of the lock is not a supported route (X2 D2)."""
    if not prefixes:
        raise UsageError("never-ship requires at least one directory prefix under .claude/")
    policy = sorted({_validate_never_ship_prefix(prefix) for prefix in prefixes})

    def mutator(lock):
        lock["never_ship"] = policy
        _drop_never_ship_rows(lock)
        return None

    mutate_lock(root, mutator, source=source)
    for prefix in policy:
        print("never_ship: %s" % prefix)
    return 0


def _drop_settled_push(root: Path, source: BaselineSource | Path, lock: dict,
                       relpath: str, entry: dict) -> None:
    """A `push` verdict whose content already equals upstream at the row's base is settled: there is
    nothing left to publish, so the verdict goes. Publish drops its own when it settles a row; this
    retires one a lock carried from before it learned to."""
    judged = entry.get("judged")
    if not isinstance(judged, dict) or judged.get("verdict") != "push":
        return
    subs = lock.get("substitutions", {})
    local = local_text(root, relpath, subs)
    base_text = _upstream_text_at(source, relpath, _reconcile_base(source, lock, relpath, entry, local), subs)
    if base_text is not None and local == base_text:
        entry.pop("judged", None)


def migrate_lock(lock: dict, source: BaselineSource | Path, root: Path | None = None) -> None:
    """Bring a loaded schema-2 lock row to the S2 shape before any state is computed or saved.

    A legacy `hash` becomes the `base` commit whose rendered upstream text it names, or
    `base: null` when no commit does (state `base-unknown`): a row that never recorded a hash had
    no derivable reconcile point either. A settled `push` verdict is retired, so an old lock reads
    and saves without a hand rewrite. A schema-1 lock is read-only: `upgrade` migrates it."""
    if lock.get("schema") != 2:
        return
    _drop_never_ship_rows(lock)
    files = lock.get("files") or {}
    legacy = any(isinstance(entry, dict) and "hash" in entry for entry in files.values())
    subs = lock.get("substitutions", {})
    for relpath, entry in files.items():
        if not isinstance(entry, dict):
            continue
        if "hash" in entry:
            recorded = entry.pop("hash")
            status = _entry_status(entry)
            if status not in ("local", "watch", "absent", "composed") and "base" not in entry:
                derived = None if recorded is None else _legacy_base(source, relpath, recorded, subs)
                if derived is not _PIN_BASE:
                    entry["base"] = derived
        elif (legacy and _entry_status(entry) not in ("local", "watch", "absent", "composed")
              and "base" not in entry):
            entry["base"] = None
        if root is not None:
            _drop_settled_push(root, source, lock, relpath, entry)


def _upstream_text_at(source: BaselineSource | Path, relpath: str, commit: str | None,
                      subs: dict) -> str | None:
    reader = getattr(source, "read_at", None)
    data = reader(commit, relpath) if reader and commit else None
    return None if data is None else rendered_upstream(relpath, data, subs)


def _leaves_profile(source: BaselineSource | Path, relpath: str, entry: dict, layers: list[str]) -> bool:
    """A shipped row (`tracked` or `forked`) whose path the manifest now ships only to layers outside the
    profile. The lock still holds it in the profile, so the project holds a file it would never receive
    again: it reads as a row upstream removed, and a pull retires it."""
    layer = _manifest_items_v2(source).get(relpath, {}).get("layer")
    return _entry_status(entry) in ("tracked", "forked") and bool(layer) and layer not in layers


def _v2_state(root: Path, source: BaselineSource | Path, lock: dict,
              relpath: str, entry: dict, layers: list[str] | None = None) -> str:
    status = _entry_status(entry)
    if status in ("local", "watch"):
        return status
    if layers is not None and _leaves_profile(source, relpath, entry, layers):
        return "removed-upstream"
    if status == "forked":
        if lock.get("schema") != 2:
            return "forked"
        upstream = _upstream_sha(source, relpath, lock.get("substitutions", {}))
        if upstream is None:
            return "removed-upstream"
        base = entry.get("base")
        if not base:
            return "forked-base-unknown"
        if base == getattr(source, "sha", None):
            return "forked"
        # Every publish moves the pin; the fork moved only when its own upstream file did.
        reader = getattr(source, "read_at", None)
        at_base = reader(base, relpath) if reader else None
        at_pin = source.read(relpath) if reader else None
        if at_base is not None and at_pin is not None and (
                strip_provenance(relpath, _lf(at_base)) == strip_provenance(relpath, _lf(at_pin))):
            return "forked"
        return "forked-upstream-moved"
    if status == "composed":
        local = local_text_raw(root, relpath)
        try:
            expected = _compose_row_output(root, relpath, list(entry.get("inputs") or []))
        except BaselineError:
            return "composed-drift"
        if local is None or _lf(local.encode("utf-8")) != _lf(expected):
            return "composed-drift"
        return "in-sync"
    subs = lock.get("substitutions", {})
    upstream = upstream_text(source, relpath, subs)
    local = local_text(root, relpath, subs)
    if upstream is not None and local is not None and local == upstream:
        return "in-sync"
    if _row_base(lock, entry) is None:
        # No reconcile point could be derived (a legacy `hash` naming no commit, or none at all):
        # local and upstream cannot be separated, so report the unknown, never a guessed state.
        return "base-unknown"
    base_text = _reconcile_text(root, source, lock, relpath, entry, local, upstream)
    if upstream is None:
        # No upstream at the row's base either: the baseline never shipped this row, so nothing was removed.
        return "removed-upstream" if base_text is not None else "unpublished"
    if local is None:
        return "missing-local"
    if base_text is None:
        # The reconcile point is unreadable, so local and upstream cannot be separated: fail closed.
        return "diverged"
    if base_text == upstream:
        return "local-modified"
    if local == base_text:
        return "upstream-updated"
    return "diverged"


def _manifest_layers_at(source: BaselineSource | Path, commits: list[str]) -> list[dict[str, str]]:
    """Each manifest path's layer at each of `commits`, in one read of the object store; empty for a commit
    that holds no readable manifest."""
    specs = [f"{commit}:{MANIFEST_NAME}" for commit in commits]
    if isinstance(source, BaselineSource):
        blobs = [source.batch.blob(spec) for spec in specs]
    else:
        blobs = _cat_file_many(Path(source), specs) or [None] * len(specs)
    layers = []
    for blob in blobs:
        try:
            layers.append({item["path"]: item.get("layer") for item in json.loads(blob).get("files", [])
                           if isinstance(item, dict) and "path" in item} if blob is not None else {})
        except (ValueError, AttributeError):
            layers.append({})
    return layers


def move_pin(lock: dict, source: BaselineSource | Path, new_pin: str, taken: set[str]) -> None:
    """Move the lock's pin to `new_pin`. A row upstream changed between the old pin and the new one,
    that this move did not take (`taken`), records `base: <old pin>`: its reconcile point stays where
    its local copy last matched upstream. Every other row reconciles at the new pin. A shipped row whose
    layer is the old pin's takes the new pin's layer (an upstream relayer); one relayered here keeps its own.
    A new layer outside the lock's profile is not taken: the row would leave `check` and every later pull, so
    it keeps its layer until a pull retires it (`_leaves_profile`)."""
    old = lock.get("synced_commit")
    files = lock.get("files") or {}
    if old and old != new_pin:
        repo = source.path if isinstance(source, BaselineSource) else Path(source)
        diff = _git(repo, ["diff", "--name-only", old, new_pin, "--", "template/"], check=False)
        if diff.returncode != 0:
            raise BaselineError(f"cannot diff {old}..{new_pin} in the baseline; refusing to move the pin")
        changed = {line[len("template/"):] for line in
                   diff.stdout.decode("utf-8", errors="replace").splitlines()
                   if line.startswith("template/")}
        for relpath, entry in files.items():
            if relpath in taken:
                entry.pop("base", None)
            elif relpath in changed and "base" not in entry:
                # A recorded unknown base (None) stays unknown: the move is no reconcile point.
                entry["base"] = old
        before, after = _manifest_layers_at(source, [old, new_pin])
        profile = [part.strip() for part in (lock.get("profile") or "").split(",") if part.strip()]
        for relpath, entry in files.items():
            was, now = before.get(relpath), after.get(relpath)
            if (_entry_status(entry) in ("tracked", "forked") and was and now and now != was
                    and entry.get("layer") == was and (not profile or now in profile)):
                entry["layer"] = now
    else:
        for relpath in taken:
            entry = files.get(relpath)
            if entry is not None:
                entry.pop("base", None)
    lock["synced_commit"] = new_pin


_UNREAD = object()


RETRIAGE_LOCAL_PREFIXES = tuple(f".claude/{d}/" for d in (
    "tools", "hooks", "scripts", "commands", "skills", "rules", "reference",
    "agents", "workflows", "guards", "tests", "output-styles",
))


def _local_retriaged(source: BaselineSource | Path, relpath: str, entry: dict) -> bool:
    """A keep-local verdict judged one content; harness source edited since may have turned universal.
    Data logs (.jsonl), memories (shared through `offer`) and manifest seeds stay project-owned whatever
    their edits. A .json under these dirs is often a proof fixture or shipped config, so it re-lists."""
    if entry.get("absent") or not relpath.startswith(RETRIAGE_LOCAL_PREFIXES) or relpath.endswith(".jsonl"):
        return False
    return _manifest_items_v2(source).get(relpath, {}).get("sync") != "seed"


def _triage_needed(root: Path, source: BaselineSource | Path, lock: dict,
                   relpath: str, entry: dict, current_sha: object = _UNREAD,
                   held: dict | None = None) -> bool:
    """`current_sha` is the row's content sha when the caller read many rows in one batch; `held` is
    `_held_proofs`, whose rows are listed whatever their sha says."""
    if held and relpath in held:
        return True
    status = _entry_status(entry)
    judged = entry.get("judged") or {}
    if status == "forked" and not judged:
        return True
    if status in ("forked", "local"):
        if status == "local" and not _local_retriaged(source, relpath, entry):
            return False
        current = _content_sha(root, relpath) if current_sha is _UNREAD else current_sha
        return current is not None and current != judged.get("sha")
    if status != "tracked":
        return False
    current = _content_sha(root, relpath) if current_sha is _UNREAD else current_sha
    subs = lock.get("substitutions", {})
    if current is None:
        # A deletion of a file the baseline still ships awaits `judge --verdict push`, which publishes it, or
        # `classify --status local`; left unjudged, a publish never carries it and the shipped copy goes stale.
        return not judged.get("deleted") and _upstream_sha(source, relpath, subs) is not None
    if current == judged.get("sha"):
        return False
    # Any reconcile point `_reconcile_base` could pick: the row's base, or the pin when it has one.
    base = _row_base(lock, entry)
    local_now = local_text(root, relpath, subs)
    local_sha = sha(local_now.encode("utf-8")) if local_now is not None else None
    for commit in dict.fromkeys((base, lock.get("synced_commit")) if base else ()):
        base_text = _upstream_text_at(source, relpath, commit, subs)
        if base_text is not None and local_sha is not None and local_sha == sha(base_text.encode("utf-8")):
            return False
    return True


def _diff_text(root: Path, source: BaselineSource | Path, lock: dict, relpath: str) -> str:
    subs = lock.get("substitutions", {})
    upstream = upstream_text(source, relpath, subs) or ""
    local = local_text(root, relpath, subs) or ""
    lines = list(difflib.unified_diff(
        upstream.splitlines(keepends=True), local.splitlines(keepends=True),
        fromfile=f"baseline/{relpath}", tofile=f"local/{relpath}",
    ))
    if len(lines) <= 120:
        return "".join(lines)
    remaining = len(lines) - 120
    lines = lines[:120] + [f"... truncated {remaining} more lines\n"]
    return "".join(lines)


_SINCE_VERDICT_HISTORY = 400


def _since_verdict(root: Path, relpath: str, judged_sha: str | None,
                   current: bytes | None) -> tuple[str | None, str | None]:
    """`(diff, reason)`: the change to the local file since the content its verdict judged. The verdict
    records only that content's sha, so the judged bytes are the file's version in its own history whose
    sha matches. `""` is unchanged since the verdict; `None` carries the reason it is unknown."""
    if not judged_sha:
        return None, "no-prior-verdict"
    if current is None:
        return None, "no-current-content"
    if sha(current) == judged_sha:
        return "", None
    log = _git(root, ["log", f"-{_SINCE_VERDICT_HISTORY}", "--format=%H", "--", relpath], check=False)
    commits = log.stdout.decode("utf-8", errors="replace").split() if log.returncode == 0 else []
    blobs = _cat_file_many(root, [f"{commit}:{relpath}" for commit in commits]) or []
    for data in blobs:
        if data is None:
            continue
        old = strip_provenance(relpath, _lf(data))
        if sha(old) == judged_sha:
            lines = list(difflib.unified_diff(
                old.decode("utf-8", errors="replace").splitlines(keepends=True),
                current.decode("utf-8", errors="replace").splitlines(keepends=True),
                fromfile=f"verdict/{relpath}", tofile=f"local/{relpath}"))
            if len(lines) > 120:
                lines = lines[:120] + [f"... truncated {len(lines) - 120} more lines\n"]
            return "".join(lines), None
    return None, "judged-content-unrecoverable"


def _check_results(root: Path, lock: dict, source: BaselineSource,
                   layers: list[str]) -> tuple[dict[str, str], int]:
    results: dict[str, str] = {}
    outside = 0
    legacy_v1 = lock.get("schema") != 2
    for relpath, entry in sorted(lock.get("files", {}).items()):
        if not in_profile(entry, layers, legacy_v1=legacy_v1):
            outside += 1
            continue
        results[relpath] = _v2_state(root, source, lock, relpath, entry, layers)
    items = _manifest_items_v2(source)
    for relpath, state in results.items():
        item = items.get(relpath)
        # A local row hides every upstream move of a file the baseline ships; a fork records its base.
        if (state == "local" and item and item.get("sync") not in ("seed", "offer")
                and not lock["files"][relpath].get("absent") and (root / relpath).is_file()):
            results[relpath] = "local-shadows-upstream"
    for relpath in _unrowed_manifest_paths(lock, items, layers):
        results[relpath] = "offered" if items[relpath].get("sync") == "offer" else "new-upstream"
    return results, outside


def _keep_local_current(entry: dict | None, current_sha: str | None) -> bool:
    """A keep-local verdict on the content the row holds now is a decision, so `check --strict` accepts it.
    A verdict on older content (the sha moved since it was judged) stays a finding."""
    judged = (entry or {}).get("judged") or {}
    return judged.get("verdict") == "keep-local" and current_sha is not None and judged.get("sha") == current_sha


def _verdict_disagrees(entry: dict | None) -> bool:
    """Publish ships a row by its `push` verdict, whatever its status says: a row whose status keeps the
    file (`local`, `forked`, `composed`) beside that verdict would ship against its own status."""
    entry = entry or {}
    return _entry_status(entry) in STATUS_VERDICT and (entry.get("judged") or {}).get("verdict") == "push"


def _strict_findings(root: Path, source: BaselineSource, lock: dict,
                     results: dict[str, str], held: dict | None = None) -> list[tuple[str, str]]:
    files = lock.get("files", {})
    if held is None:
        held = _held_proofs(root, lock, [rel for rel in results if rel in files])
    current = _content_shas(root, [relpath for relpath in results if relpath in files
                                   and _entry_status(files[relpath]) in ("tracked", "local", "forked")])
    findings = []
    for relpath, state in sorted(results.items()):
        entry = files.get(relpath)
        if _verdict_disagrees(entry):
            findings.append((relpath, "status-verdict"))
            continue
        if state == "local-modified" and _keep_local_current(entry, current.get(relpath)):
            continue
        if state in {
            "new-upstream", "forked-upstream-moved", "forked-base-unknown",
            "composed-drift", "watch", "removed-upstream", "missing-local",
            "local-modified", "diverged", "unpublished", "local-shadows-upstream",
            "base-unknown",
        }:
            findings.append((relpath, state))
        elif relpath in held:
            findings.append((relpath, "held-proof"))
        elif entry is not None and _triage_needed(root, source, lock, relpath, entry,
                                                 current.get(relpath, _UNREAD)):
            findings.append((relpath, "needs-judgment"))
    return findings


_TOOL_RELPATH = re.compile(r"^\.claude/(hooks|tools|scripts)/(lib/)?[^/_][^/]*\.(py|sh|ps1|js|mjs)$")


def _harness_tests():
    scripts = str(_TOOLS_DIR.parent / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import harness_tests
    return harness_tests


def _bound_proofs(root: Path, tools: list[str]) -> dict[str, list[str]]:
    """Each tool's proof files bound by name or importer, never by a mention; a loss-floor module is also proved by
    the floor's table rows. A proof needs no row (D1): its status is read from its row only where one exists."""
    catalog = _proof_catalog()
    inventory = catalog.Catalog.open(catalog.View.worktree(root))
    return {tool: inventory.shipped_for(tool) + (inventory.floor if tool in catalog.FLOOR_MODULES else [])
            for tool in tools}


def _proof_catalog():
    scripts = str(_TOOLS_DIR.parent / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from _proof_runner import catalog
    return catalog


def _proves_at_layer(files: dict, tool: str, proof: str) -> bool:
    """A shipped proof counts for a tool only when every consumer of the tool's layer also receives it."""
    if proof not in files or _entry_status(files[proof]) not in ("tracked", "forked"):
        return False
    tool_layer, proof_layer = files[tool].get("layer"), files[proof].get("layer")
    if tool_layer in FULL_LAYERS and proof_layer in FULL_LAYERS:
        return FULL_LAYERS.index(proof_layer) <= FULL_LAYERS.index(tool_layer)
    return True


def unproven_tools(root: Path, files: dict, candidates: list[str]) -> list[str]:
    """The shipped (tracked or forked) tool rows among `candidates` with no shipped proof bound to them at or
    below their own layer. A tool whose file is gone awaits its delete publish and needs no proof."""
    tools = [rel for rel in candidates
             if _TOOL_RELPATH.search(rel) and rel in files and _entry_status(files[rel]) in ("tracked", "forked")
             and (root / rel).is_file()]
    bound = _bound_proofs(root, tools)
    return [tool for tool in tools if not any(_proves_at_layer(files, tool, proof) for proof in bound[tool])]


def _refuse_unproven_new_tool(root: Path, files: dict, relpath: str, shas: dict[str, str | None],
                              pushing: dict[str, str], commit: str | None) -> None:
    """A new tool row publishes with a proof: one that ships, or one judged push at its current sha."""
    bound = _bound_proofs(root, [relpath])[relpath]
    unread = [proof for proof in bound if proof not in shas]
    if unread:
        shas.update(_commit_shas(root, commit, unread) if commit else _content_shas(root, unread))
    for proof in bound:
        row = files.get(proof) or {}
        judged = row.get("judged") or {}
        if ((proof in files and _entry_status(row) in ("tracked", "forked")) or proof in pushing
                or (judged.get("verdict") == "push" and judged.get("sha") == shas.get(proof))):
            return
    raise BaselineError(
        f"new tool has no shipped proof: {relpath}; judge push, in this call, a proof named "
        f"test_{os.path.splitext(relpath.rsplit('/', 1)[1])[0]}* with it")


def _closure_manifest(source: BaselineSource | Path) -> dict:
    return {"files": list(_manifest_items_v2(source).values())}


def layer_closure_findings(root: Path, lock: dict, source: BaselineSource | Path) -> list[str]:
    """Each tracked row's citation of a file its consumers lack: the fetched manifest overlaid by this
    project's shipped rows, the view publish's `audit_baseline.py` closure step refuses."""
    return [f.render() for f in layer_closure.lock_findings(root, lock, _closure_manifest(source))]


def layer_drift(lock: dict, source: BaselineSource | Path) -> list[tuple[str, str, str]]:
    """Shipped rows whose lock layer differs from the manifest's: a local relayer, unpublished until a publish
    (a pull follows an upstream relayer only where the lock held the old pin's layer)."""
    manifest = _manifest_layers_v2(source, None)
    return [(rel, entry.get("layer"), manifest[rel]) for rel, entry in sorted(lock.get("files", {}).items())
            if _entry_status(entry) in ("tracked", "forked") and manifest.get(rel)
            and entry.get("layer") != manifest[rel]]


def v2_check(root: Path, lock: dict, source: BaselineSource, as_json: bool,
              layers: list[str], strict: bool) -> int:
    results, outside = _check_results(root, lock, source, layers)
    residual = residual_placeholders(root, lock)
    unimported = unimported_layer_files(root)
    closure = layer_closure_findings(root, lock, source)
    drift = layer_drift(lock, source)
    held = _held_proofs(root, lock, [rel for rel in results if rel in lock.get("files", {})]) if strict or not as_json else {}
    findings =_strict_findings(root, source, lock, results, held) if strict or not as_json else []
    findings = list(findings) + [(rel, "layer-drift") for rel, _lock, _manifest in drift]
    findings += [(rel, "unimported-layer-file") for rel in unimported]
    findings += [(line, "layer-closure") for line in closure]
    unproven = unproven_tools(root, lock.get("files", {}), list(results)) if strict or not as_json else []
    findings += [(rel, "unproven") for rel in unproven]
    if not _pull_proof:
        unresolved_pull = []
    else:
        state, rows = _pull_proof.record_state(root)
        # Unknown rows stay named: the record itself is the open row.
        unresolved_pull = ([_pull_proof.RECORD] if state == _pull_proof.UNREADABLE
                           else _pull_proof.open_paths(root, rows))
    findings += [(rel, "unresolved-pull") for rel in unresolved_pull]
    if as_json:
        payload = {
            "baseline_commit": baseline_commit(source),
            "results": results,
            "residual_placeholders": dict(residual),
            "profile": {"layers": layers, "files_outside": outside},
        }
        if unimported:
            payload["unimported_layer_files"] = unimported
        if closure:
            payload["layer_closure"] = closure
        if unproven:
            payload["unproven"] = unproven
        if unresolved_pull:
            payload["unresolved_pull"] = unresolved_pull
        if drift:
            payload["layer_drift"] = [{"path": rel, "lock": was, "manifest": now} for rel, was, now in drift]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        buckets: dict[str, list[str]] = {}
        for relpath, state in results.items():
            buckets.setdefault(state, []).append(relpath)
        quiet = {"in-sync", "watch", "forked", "local", "offered"}
        for state in sorted(buckets, key=lambda value: (value in quiet, value)):
            paths = buckets[state]
            if state in quiet:
                print(f"{state}: {len(paths)} file(s)")
            else:
                print(state + ":")
                for relpath in paths:
                    print("  " + relpath)
        if residual:
            print("unsubstituted-placeholder (install did not expand these tokens):")
            for relpath, keys in residual:
                print(f"  {relpath}  [{', '.join(keys)}]")
        if unimported:
            print("unimported-layer-file (CLAUDE.md never loads it; add an `@` line under `@CLAUDE.core.md`):")
            for relpath in unimported:
                print("  " + relpath)
        if closure:
            print("layer-closure (a tracked row cites a file its consumers lack; publish refuses it):")
            for line in closure:
                print("  " + line)
        for relpath in unproven:
            print("unproven: " + relpath)
        if unresolved_pull:
            print("unresolved-pull (an earlier pull wrote these paths; their proof is red or pending and they are uncommitted):")
            for relpath in unresolved_pull:
                print("  " + relpath)
            print("  rerun: python3 .claude/tools/baseline_sync.py pull (it proves these again and releases their commit)")
        for relpath, was, now in drift:
            print(f"layer-drift: {relpath} (lock {was}, manifest {now})")
        for relpath, state in findings:
            if state == "needs-judgment":
                print("needs-judgment: " + relpath)
            elif state == "held-proof":
                print(_held_proof_line(relpath, held[relpath]))
            elif state == "status-verdict":
                print(f"status-verdict: {relpath} (status keeps it, verdict is push: `classify {relpath} --status tracked` "
                      f"ships it, `judge {relpath} --verdict keep-local` keeps it)")
        print("\nclean" if not residual and not findings else "\nfindings")
        if set(layers) != set(FULL_LAYERS):
            print(f"profile: {','.join(layers)} — {outside} file(s) outside profile not shown")
    return 1 if strict and findings else 0

def _whole_file_as_added_diff(relpath: str, text: str) -> str:
    """A synthetic unified diff whose every line of `text` is an ADDED line at `relpath`, so
    `baseline_identity.scan_changed` -- built for a real diff's added lines only -- can scan a
    whole file's CURRENT content (not just what changed against some other revision)."""
    lines = text.split("\n")
    if text.endswith("\n"):
        lines = lines[:-1]
    body = ["+++ b/" + relpath, "@@ -0,0 +1,%d @@" % max(len(lines), 1)]
    body.extend("+" + ln for ln in lines)
    return "\n".join(body) + "\n"


def _classify_identity_hit(root: Path, relpath: str, profile: dict, data: bytes | None = None,
                           substitutions: dict | None = None):
    """The first identity-scan hit in `relpath`'s current content (index, else HEAD, else the
    working copy -- `_content_bytes`), scanned as if every line were newly added.

    §7 F8: a hand-rolled substring check against lock substitutions/abbreviations missed every
    other profile kind (concatenation, home path, topology token, content noun) and any hit in
    a file that already existed with different content. `baseline_identity.scan_changed` is the
    one profile-aware scanner (Design §3); running it over the whole file as added lines is how
    a `classify --status tracked` proof plants a hit and gets a real refusal. The scanned text is
    the reverse-substituted form `publish` materializes, so a lock substitution value alone is
    not a hit."""
    hits = _identity_hits(root, relpath, profile, data, substitutions)
    return hits[0] if hits else None


def _identity_hits(root: Path, relpath: str, profile: dict, data: bytes | None = None,
                   substitutions: dict | None = None) -> list:
    """Every hit `_classify_identity_hit` scans for; empty when the row has no content."""
    if data is None:
        data = _content_bytes(root, relpath)
    if data is None:
        return []
    text = reverse_for(relpath, data.decode("utf-8", errors="replace"), substitutions or {})
    return baseline_identity.scan_changed(_whole_file_as_added_diff(relpath, text), profile)


def _try_source(root: Path, baseline_dir: str | None) -> tuple[BaselineSource | None, str | None]:
    """The pinned baseline for a write's checks; a failure to open it is returned, not raised."""
    try:
        return ensure_baseline(load_lock(root), root, baseline_dir), None
    except BaselineError as exc:
        return None, str(exc)


def _print_closure_delta(root: Path, before: dict | None, after: dict | None,
                         source: BaselineSource | None, source_error: str | None) -> None:
    """Print the layer-closure findings a lock write adds (after minus before); never refuses.
    The scan is skipped when the write moved no shipped layer and no tracked row."""
    if before is None or after is None:
        return

    def shape(lock: dict):
        return layer_closure.lock_layers(lock), layer_closure.lock_checked(lock)

    if shape(before) == shape(after):
        return
    if source is None:
        print(f"layer-closure: not checked ({source_error})")
        return
    added = sorted(layer_closure.added_findings(root, before, after, _closure_manifest(source)))
    if not added:
        print("layer-closure: no new findings")
        return
    print(f"layer-closure: this write adds {len(added)} finding(s) (publish refuses them):")
    for line in added:
        print("  " + line)


def v2_classify(root: Path, relpaths: list[str], status: str, source_relpath: str | None,
                 inputs: list[str] | None, force: bool, baseline_dir: str | None = None,
                 layer_override: str | None = None, relayer: bool = False) -> int:
    check_adaptation_contract(root)
    if status not in V2_STATUSES:
        raise UsageError("--status must be tracked, local, forked or composed")
    _validate_relpaths(relpaths)
    if source_relpath:
        _validate_relpath(source_relpath)
    if status == "composed" and not inputs:
        raise UsageError("--inputs is required with --status composed")
    if status != "composed" and inputs:
        raise UsageError("--inputs is only valid with --status composed")
    if inputs:
        _validate_relpaths(inputs)
    source, source_error = _try_source(root, baseline_dir)
    snapshots: dict[str, dict] = {}

    def apply(lock: dict):
        # One read of the rows, under the lock mutex: the bytes recorded are the ones the checks below saw.
        committed = _git_contents(root, relpaths)
        # A `local` row may name a path only upstream carries: the consumer declines that file.
        absent_upstream: dict[str, str] = {}
        missing = [relpath for relpath in relpaths if relpath not in committed]
        if missing and status == "local":
            if source is None:
                raise BaselineError(source_error)
            for relpath in missing:
                upstream = _upstream_sha(source, relpath, lock.get("substitutions", {}))
                if upstream is not None:
                    absent_upstream[relpath] = upstream
        snapshots["before"] = copy.deepcopy(lock)
        files = lock.setdefault("files", {})
        source_entry = files.get(source_relpath) if source_relpath else None
        if source_relpath and source_entry is None:
            raise BaselineError(f"--from is not a lock row: {source_relpath}")
        profile = None  # built on the first tracked row: it reads the pinned template tree
        for relpath in relpaths:
            if relpath not in committed and relpath not in absent_upstream:
                raise BaselineError(
                    f"classify requires an index or HEAD path, or a local row for a path upstream carries: {relpath}")
            if status == "tracked":
                if profile is None:
                    profile = baseline_identity.build_profile_for_repo(root, baseline_dir=baseline_dir, source=source)
                hit = _classify_identity_hit(root, relpath, profile, committed[relpath],
                                             lock.get("substitutions", {}))
                if hit is not None:
                    raise BaselineError(
                        f"identity scan hit in {relpath}:{hit.line} "
                        f"({hit.token_kind}): {hit.excerpt}"
                    )
            existing = files.get(relpath)
            # A decline of a row whose file is already gone has no local content to protect: a
            # bare pull takes every new-upstream row, so a decline usually follows it.
            declines_gone = status == "local" and relpath not in committed and relpath in absent_upstream
            if (existing is not None and _entry_status(existing) != status and not force
                    and not declines_gone):
                raise BaselineError(f"row has status {_entry_status(existing)}; use --force: {relpath}")
            if (layer_override and existing is not None and existing.get("layer") is not None
                    and existing["layer"] != layer_override and not relayer):
                raise BaselineError(
                    f"row has layer {existing['layer']}; --layer {layer_override} moves it: "
                    f"pass --relayer to confirm: {relpath}")
        changed = []
        for relpath in relpaths:
            existing = files.get(relpath)
            absent = relpath not in committed
            current_sha = absent_upstream[relpath] if absent else content_sha(relpath, committed[relpath])
            # --layer records a row the baseline manifest does not list yet; publish needs it.
            layer = layer_override or (
                (source_entry or {}).get("layer") if source_entry else (existing or {}).get("layer"))
            desired_inputs = list(inputs or []) if status == "composed" else None
            # Only a fork and a retriage-class local row keep a judged sha; every other status is
            # settled by itself, so its judged block is dropped and cannot disagree with the row.
            keeps_sha = status == "forked" or (
                status == "local" and relpath.startswith(RETRIAGE_LOCAL_PREFIXES)
                and not relpath.endswith(".jsonl"))
            same = (
                existing is not None
                and _entry_status(existing) == status
                and (not keeps_sha or (existing.get("judged") or {}).get("sha") == current_sha)
                and existing.get("layer") == layer
                and existing.get("inputs") == desired_inputs
                and bool(existing.get("absent")) == absent
            )
            if same:
                continue
            entry = dict(existing or {})
            entry["status"] = status
            entry["layer"] = layer
            if status == "composed":
                entry["inputs"] = desired_inputs
            else:
                entry.pop("inputs", None)
            if status == "forked":
                already_forked = existing is not None and _entry_status(existing) == "forked"
                entry["base"] = existing.get("base") if already_forked else None
            else:
                entry.pop("base", None)
            if absent:
                entry["absent"] = True
            else:
                entry.pop("absent", None)
            entry["judged"] = _decision(root, relpath, None, sha_value=current_sha)
            files[relpath] = entry
            changed.append(relpath)
        snapshots["after"] = copy.deepcopy(lock)
        return changed or NO_CHANGE

    try:
        result = mutate_lock(root, apply, source=source)
        if result is NO_CHANGE:
            print("no change")
        else:
            for relpath in result:
                print(f"classified: {relpath}")
            if status == "local":
                held = _held_proofs(root, snapshots["after"], result)
                for relpath in result:
                    if relpath in held:
                        print(_held_proof_line(relpath, held[relpath]))
            _print_closure_delta(root, snapshots.get("before"), snapshots.get("after"), source, source_error)
    finally:
        if source is not None:
            source.close()
    return 0


def _commit_shas(root: Path, commit: str, relpaths: list[str]) -> dict[str, str | None]:
    """Each row's sha at `commit`, never the shared index: `publish --from-commit` checks the
    judged sha against that commit's blob, and a peer's staged edit would otherwise stand in."""
    blobs = _cat_file_many(root, [f"{commit}:{relpath}" for relpath in relpaths])
    if blobs is None:
        return {relpath: None for relpath in relpaths}
    return {relpath: (content_sha(relpath, data) if data is not None else None)
            for relpath, data in zip(relpaths, blobs)}


_DEPENDENCY_MEANING = {
    "local": "it never ships, so consumers lack it",
    "watch": "it never ships, so consumers lack it",
    "local-modified": "it differs from the baseline copy, so consumers get older bytes",
    "unpublished": "the baseline lacks it, so consumers lack it",
    "no-row": "it has no lock row, so no consumer receives it; classify it tracked with a layer first",
}


_ADDED_CITATION_MEANING = "this change adds the citation and consumers have older bytes"


def _dependency_states(root: Path, relpath: str, data: bytes | None, lock: dict,
                       source: BaselineSource | None, pushing: set[str],
                       commit: str | None) -> tuple[dict[str, str], set[str] | None]:
    """`({dependency: state}, the baseline copy's own dependencies)` for each dependency `relpath` would publish
    with that consumers would not receive: A row publishes with what it imports and cites: each dependency that is a lock row is in sync
    with the baseline, judged push at its current sha (here or in this call), forked, or a `local` row
    the baseline ships (a seed): a forked or shipped-local dependency reaches every consumer as the
    baseline's copy. A `local-modified` dependency (the baseline ships it, consumers hold older bytes)
    refuses only when the baseline copy of `relpath` does not already cite it: consumers already run
    that pairing, so only a citation this change adds is new. `local`, `watch` and `unpublished`
    dependencies (consumers lack the file) refuse whatever the baseline copy cites, and a row new to
    the baseline has no old citations."""
    files = lock.get("files", {})
    text = data.decode("utf-8", errors="replace") if data is not None else None
    layers = None
    shipped: dict[str, dict] = {}
    if source is not None:
        shipped = _manifest_items_v2(source)
        layers = layer_closure.consumer_layers(lock, {"files": list(shipped.values())})
        layers.setdefault(relpath, (files.get(relpath) or {}).get("layer") or "pure")
    try:
        found = layer_closure.row_dependencies(root, relpath, layers, text)
    except (OSError, ValueError) as exc:
        raise BaselineError(f"dependency check failed for {relpath}: {exc}")
    deps = [dep for dep in found if dep in files]
    # Only rows ship: a dependency with no row (a new fixture, a never_ship path) reaches no consumer
    # unless the baseline already carries it. Runtime state under the excluded prefixes is never shipped.
    rowless = [dep for dep in found if dep not in files and dep not in shipped and dep not in pushing
               and not dep.startswith(CANDIDATE_EXCLUDE_PREFIXES)]
    old_deps: set[str] | None = None
    if source is not None:
        old_bytes = _read_upstream_bytes(source, relpath)
        if old_bytes is not None:
            try:
                old_deps = set(layer_closure.row_dependencies(
                    root, relpath, layers, old_bytes.decode("utf-8", errors="replace")))
            except (OSError, ValueError) as exc:
                raise BaselineError(f"dependency check failed for {relpath}: {exc}")
    states = {}
    for dep in deps:
        if dep in pushing:
            continue
        entry = files[dep]
        state = _v2_state(root, source, lock, dep, entry) if source is not None else _entry_status(entry)
        if state in ("in-sync", "forked") or (state == "local" and dep in shipped):
            continue
        judged = entry.get("judged") or {}
        current = (_commit_shas(root, commit, [dep]) if commit else _content_shas(root, [dep])).get(dep)
        if judged.get("verdict") == "push" and judged.get("sha") == current:
            continue
        if state == "local-modified" and old_deps is not None and dep in old_deps:
            continue
        states[dep] = state
    for dep in rowless:
        states[dep] = "no-row"
    return states, old_deps


def _refuse_unshipped_dependencies(root: Path, relpath: str, data: bytes | None, lock: dict,
                                   source: BaselineSource | None, pushing: set[str],
                                   commit: str | None) -> None:
    """Refuse a row whose dependencies `_dependency_states` finds consumers would not receive, naming each."""
    states, old_deps = _dependency_states(root, relpath, data, lock, source, pushing, commit)
    if states:
        lines = [f"  {dep}: {state}; "
                 + (_ADDED_CITATION_MEANING if state == "local-modified" and old_deps is not None
                    else _DEPENDENCY_MEANING.get(state, 'it is not in sync with the baseline'))
                 + f"; run `judge {dep} --verdict push`" for dep, state in states.items()]
        raise BaselineError(f"{relpath} depends on rows consumers would not receive:\n" + "\n".join(lines))


def _since_baseline_copy(root: Path, source: BaselineSource, lock: dict, relpath: str,
                         outside: set[str]) -> list[tuple[str, str]]:
    """`(short sha, subject)` of each commit that changed `relpath` since the local copy last equalled the baseline's,
    outside the commits in `outside`. Empty for a row the baseline lacks."""
    upstream = upstream_text(source, relpath, lock.get("substitutions", {}))
    if upstream is None:
        return []
    want = content_sha(relpath, upstream.encode("utf-8"))
    listed = _git_text(root, ["log", "-n", "200", "--format=%H %s", "--", relpath]).splitlines()
    commits = [(line.split(" ", 1)[0], line.split(" ", 1)[1] if " " in line else "") for line in listed]
    blobs = _cat_file_many(root, [f"{sha_}:{relpath}" for sha_, _ in commits]) or [None] * len(commits)
    since = []
    for (sha_, subject), blob in zip(commits, blobs):
        if blob is not None and content_sha(relpath, blob) == want:
            break
        since.append((sha_, subject))
    return [(sha_[:7], subject) for sha_, subject in since if sha_ not in outside]


def v2_closure(root: Path, relpaths: list[str], carry: str | None, baseline_dir: str | None = None) -> int:
    """Print, once and from static reads only, what publishing `relpaths` pulls in: each dependency consumers would
    not receive and the row that cites it, transitively (a `project` row is printed but never walked: it ships to
    no consumer, so what it cites reaches none); the push-judged rows outside that set; and per row the commits
    since its baseline copy that `carry` (BASE..HEAD) does not cover."""
    _validate_relpaths(relpaths)
    lock = load_lock(root)
    files = lock.get("files", {})
    unknown = [relpath for relpath in relpaths if relpath not in files]
    if unknown:
        raise BaselineError("not a row: " + ", ".join(unknown))
    source, source_error = _try_source(root, baseline_dir)
    if source is None:
        raise BaselineError(f"closure needs the baseline: {source_error}")
    try:
        named = set(relpaths)
        pulled: dict[str, tuple[str, str]] = {}
        queue = list(relpaths)
        while queue:
            row = queue.pop(0)
            path = root / row
            data = path.read_bytes() if path.is_file() else None
            states, _old = _dependency_states(root, row, data, lock, source, named, None)
            for dep, state in states.items():
                if dep not in pulled and dep not in named:
                    pulled[dep] = (state, row)
                    if files[dep].get("layer") != "project":  # a project row never ships, so what it cites reaches no consumer
                        queue.append(dep)
        outside: set[str] = set()
        if carry:
            base, head = carry.split("..", 1)
            outside = set(_git_text(root, ["rev-list", f"{base}..{head}"]).split())
        judged_push = [rel for rel, entry in files.items() if (entry.get("judged") or {}).get("verdict") == "push"]
        current = _content_shas(root, judged_push)
        backlog = [rel for rel in judged_push if (files[rel].get("judged") or {}).get("sha") == current.get(rel)
                   and rel not in named and rel not in pulled]
        print(f"closure: {len(named)} named row(s), {len(pulled)} dependency(ies) pulled in, "
              f"{len(backlog)} other push-judged row(s) unshipped")
        for dep, (state, by) in pulled.items():
            print(f"dependency: {dep} [{state}] pulled in by {by}")
        print(f"backlog: {len(backlog)} (`paths --verdict push --unshipped` lists them)")
        for rel in [*relpaths, *pulled]:
            state = _v2_state(root, source, lock, rel, files.get(rel, {}))
            if state in ("diverged", "upstream-updated"):
                print(f"blocked: {rel} [{state}]: `judge` refuses it until a bare `pull` lands upstream's change")
        shipping = named | set(pulled)
        subs = lock.get("substitutions", {})
        for path in _harness_tests().select_for(str(root), sorted(shipping)):
            rel = Path(os.path.relpath(path, root)).as_posix()
            if rel in shipping or (files.get(rel) or {}).get("status", "tracked") != "tracked":
                continue
            upstream = upstream_text(source, rel, subs)
            local = root / rel
            if (upstream is not None and local.is_file()
                    and render_local(rel, row_text(rel, local.read_bytes()), subs) != upstream):
                print(f"proof: {rel} differs from the baseline's copy; publish refuses the rows without it")
        shipped_proofs = {rel for rel in shipping if _is_shipped_proof(rel)}
        for rel, entry in files.items():
            if (rel in shipping or entry.get("status", "tracked") != "tracked"
                    or (entry.get("judged") or {}).get("verdict") == "keep-local"):
                continue
            if _v2_state(root, source, lock, rel, entry) not in ("local-modified", "unpublished"):
                continue
            bound = {Path(os.path.relpath(path, root)).as_posix()
                     for path in _harness_tests().select_for(str(root), [rel])} & shipped_proofs
            if bound:
                print(f"subject: {rel} is bound to shipped proof(s) {', '.join(sorted(bound))} and does not ship; "
                      f"the shipped proof runs against the baseline's older copy")
        for rel in [*relpaths, *pulled]:
            since = _since_baseline_copy(root, source, lock, rel, outside)
            if since:
                print(f"since baseline copy: {rel} " + "; ".join(f"{sha_} {subject}" for sha_, subject in since))
    finally:
        source.close()
    return 0


def _refuse_push_over_newer_upstream(root: Path, relpath: str, entry: dict, lock: dict,
                                     source: BaselineSource | None) -> None:
    """A push publishes the local copy over the baseline's: when the baseline's copy changed since the
    row's base (`diverged`, or `upstream-updated` where local is the older bytes), the push silently
    drops that change. A forked row is a deliberate departure and stays out."""
    if source is None:
        return
    state = _v2_state(root, source, lock, relpath, entry)
    if state in ("diverged", "upstream-updated"):
        raise BaselineError(
            f"{relpath}: upstream changed it since this row's base ({state}), so a push would overwrite that "
            f"change; run a bare `pull` (or `pull --force {relpath}`), then judge again")


_SCANNED_SUFFIXES = (".py", ".md", ".sh", ".js", ".ps1")
_DEPENDENT_LIMIT = 12


def _api_surface(text: str) -> dict[str, str] | None:
    """The top-level names a module defines, each with the shape a citer binds to: a function's parameters, a class,
    a value. None when the text does not parse."""
    try:
        module = ast.parse(text)
    except SyntaxError:
        return None
    surface: dict[str, str] = {}
    for stmt in module.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            surface[stmt.name] = "def(" + ast.unparse(stmt.args) + ")"
        elif isinstance(stmt, ast.ClassDef):
            surface[stmt.name] = "class"
        else:
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [getattr(stmt, "target", None)]
            for target in targets:
                if isinstance(target, ast.Name):
                    surface[target.id] = "value"
    return surface


def _cites_name(relpath: str, text: str, names: set[str]) -> bool:
    """Whether a row's text uses one of `names`: a python row by its identifiers, attributes, imports and string
    constants, any other row by a whole word."""
    if relpath.endswith(".py"):
        try:
            module = ast.parse(text)
        except SyntaxError:
            module = None
        if module is not None:
            for node in ast.walk(module):
                used = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
                        else node.name if isinstance(node, ast.alias)
                        else node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None)
                if used in names:
                    return True
            return False
    return any(re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text) for name in names)


def _changed_surface(relpath: str, old_text: str, new_text: str) -> list[str]:
    """The names a python row's push removes or reshapes (a function's parameters changed); empty for any other row."""
    if not relpath.endswith(".py"):
        return []
    old, new = _api_surface(old_text), _api_surface(new_text)
    if old is None or new is None:
        return []
    return sorted(name for name, shape in old.items() if new.get(name) != shape and not name.startswith("__"))


def _dependent_notes(root: Path, pushed: dict[str, bytes | None], lock: dict,
                     source: BaselineSource | None) -> list[str]:
    """The reverse edge of the dependency check: for each pushed row ({relpath: its pushed bytes, None for a
    deletion}) that removes or reshapes a top-level name of a python row, or deletes a file, the shipped rows that
    still depend on it. A shipped row is read as the baseline will hold it after this push: the pushed bytes for a
    row in this push, the baseline's copy for every other, so a row only another consumer published counts. Advisory:
    a name a citer shares by accident is a false line, and a refusal over it would block justified work."""
    if source is None:
        return []
    subs = lock.get("substitutions", {})
    wanted: dict[str, list[str] | None] = {}
    for relpath, data in pushed.items():
        old = _read_upstream_bytes(source, relpath)
        if old is None:
            continue
        if data is None:
            wanted[relpath] = None
            continue
        names = _changed_surface(relpath, rendered_upstream(relpath, old, subs), str(row_text(relpath, data)))
        if names:
            wanted[relpath] = names
    if not wanted:
        return []
    shipped = _manifest_items_v2(source)
    layers = layer_closure.consumer_layers(lock, {"files": list(shipped.values())})
    texts: dict[str, str] = {}
    for path in sorted((set(shipped) | set(pushed)) & set(layers)):
        if not path.endswith(_SCANNED_SUFFIXES) or (path in pushed and pushed[path] is None):
            continue
        blob = pushed[path] if path in pushed else _read_upstream_bytes(source, path)
        if blob is None or is_binary(blob):
            continue
        texts[path] = str(row_text(path, blob) if path in pushed else rendered_upstream(path, blob, subs))
    found = layer_closure.dependents(root, layers, texts, set(wanted))
    lines = []
    for relpath, names in sorted(wanted.items()):
        citers = [path for path in found[relpath] if names is None or _cites_name(path, texts[path], set(names))]
        if not citers:
            continue
        shown = ", ".join(citers[:_DEPENDENT_LIMIT]) + (f" (+{len(citers) - _DEPENDENT_LIMIT} more)"
                                                        if len(citers) > _DEPENDENT_LIMIT else "")
        what = "is deleted" if names is None else "changes " + ", ".join(names)
        lines.append(f"dependents: {relpath} {what}; shipped rows that cite it: {shown}")
    return lines


def _print_dependent_notes(root: Path, pushed: dict[str, bytes | None], lock: dict | None,
                           source: BaselineSource | None) -> None:
    """Print `_dependent_notes`; a scan that fails says so, because a silent miss reads as no dependents."""
    if lock is None or not pushed:
        return
    try:
        for line in _dependent_notes(root, pushed, lock, source):
            print(line)
    except Exception as exc:  # noqa: BLE001 -- advisory output never fails the verdict it follows
        print(f"dependents: not checked ({type(exc).__name__}: {exc})")


def _proof_timeout(relpath: str, timed_out: bool = False) -> float:
    """The runner's own time for this proof (`harness_tests._retry_timeout`: its `proof_timeouts` cap, else its
    recorded pass times the load factor, never under the default, longer again for a rerun after a timeout), so a
    slow proof the runner passes is not refused here."""
    ht = _harness_tests()
    path = ht.durations_path()
    return ht._retry_timeout(relpath, ht.read_json_salvage(path) if os.path.exists(path) else {}, timed_out)


# One judge call's row bytes, read once: every proof row builds its own shipped set over the same pushed rows.
_ROW_BYTES: dict[tuple, dict[str, bytes | None]] = {}


def _row_bytes(root: Path, commit: str | None, relpaths) -> dict[str, bytes | None]:
    """Each row's bytes as `_shipped_tree` overlays them (the commit's blob, else `_content_bytes`), in one batch
    per judge call. Per row per proof row, a 226-row judge spawned git tens of thousands of times."""
    key = (str(root), commit, tuple(sorted(relpaths)))
    if key not in _ROW_BYTES:
        if commit:
            blobs = _cat_file_many(root, [f"{commit}:{rel}" for rel in key[2]]) or [None] * len(key[2])
            _ROW_BYTES[key] = dict(zip(key[2], blobs))
        else:
            _ROW_BYTES[key] = _content_bytes_many(root, list(key[2])) if key[2] else {}
    return _ROW_BYTES[key]


def _shipped_tree(root: Path, relpath: str, data: bytes | None, lock: dict, source: BaselineSource,
                  pushing: dict[str, str], commit: str | None, into: Path) -> None:
    """What a consumer holds once this push publishes: the baseline's files at or below the row's layer,
    rendered as a pull renders them, overlaid by every row being judged push and every row already
    judged push at its current sha. A local-only file is absent, which is the point."""
    files = lock.get("files", {})
    subs = lock.get("substitutions", {})
    layer = (files.get(relpath) or {}).get("layer")
    allowed = FULL_LAYERS[:FULL_LAYERS.index(layer) + 1] if layer in FULL_LAYERS else FULL_LAYERS
    for item_path, item in _manifest_items_v2(source).items():
        if item.get("layer") and item["layer"] not in allowed:
            continue
        raw = _read_upstream_bytes(source, item_path)
        if raw is None:
            continue
        text = rendered_upstream(item_path, raw, subs)
        target = into / item_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw if isinstance(text, BinaryText) else text.encode("utf-8"))
    overlay = dict(_row_bytes(root, commit, pushing))
    overlay[relpath] = data
    judged_rows = [rel for rel, row in files.items() if rel not in overlay
                   and (row.get("judged") or {}).get("verdict") == "push"]
    current = (_commit_shas(root, commit, judged_rows) if commit else _content_shas(root, judged_rows)) if judged_rows else {}
    shipped = [rel for rel in judged_rows if (files[rel].get("judged") or {}).get("sha") == current.get(rel)]
    overlay.update(_row_bytes(root, commit, shipped))
    for rel, blob in overlay.items():
        if blob is not None:
            target = into / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)


def _shipped_root() -> Path:
    """Where shipped-set trees are built: outside the system temp folder, since a consumer's checkout is not there and
    the shell guard allows a recursive delete anywhere below temp, so a delete-refusal proof read allow in a temp
    tree that every consumer's copy denies."""
    base = Path.home() / ".claude" / "shipped_sets"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _consumer_checkout(tree: Path) -> None:
    """Commit the shipped tree as a git checkout: a consumer holds these files in one, and a git-aware proof or
    guard (what git has, what is scratch) reads a bare folder as no repository at all. Only the repository-location
    names are dropped: the caller's git config (a clean runner's GIT_CONFIG_NOSYSTEM) is the one the proofs read the
    tree with, and a commit under another config's autocrlf leaves every file modified."""
    local = _harness_tests().GIT_REPO_ENV
    env = {key: value for key, value in os.environ.items() if key not in local}
    for argv in (["init", "-q"], ["add", "-A", "-f"],
                 ["-c", "user.email=shipped@set", "-c", "user.name=shipped set", "commit", "-q", "--no-verify", "--allow-empty",
                  "-m", "shipped set"]):
        result = subprocess.run(["git", "-C", str(tree), *argv], env=env, capture_output=True, stdin=subprocess.DEVNULL)
        if result.returncode != 0:
            detail = _lf(result.stderr).decode("utf-8", errors="replace").strip()
            raise BaselineError(
                f"git {' '.join(argv)} failed in the shipped set{(': ' + detail) if detail else ''}"
            )


@contextlib.contextmanager
def _shipped_checkout(root: Path, relpath: str, data: bytes | None, lock: dict, source: BaselineSource,
                      pushing: dict[str, str], commit: str | None):
    """The shipped set of `relpath`'s layer as a committed checkout in a scratch tree under `_shipped_root`, removed
    on exit; Windows refuses to remove a tree a scanner or a lingering child still holds, so a failed removal is
    ignored."""
    with tempfile.TemporaryDirectory(prefix="shipped_set_", dir=_shipped_root(), ignore_cleanup_errors=True) as tmp:
        tree = Path(tmp)
        _shipped_tree(root, relpath, data, lock, source, pushing, commit, tree)
        _consumer_checkout(tree)
        yield tree


def _judge_proof(relpath: str, tree: Path, timed_out: bool | None = None):
    """One attempt at the proof in `tree`, the runner's own launch (`_proof_runner.attempt.run`: its environment,
    cwd, slot admission and process-tree cleanup). `timed_out` is None for the first run, else whether the run it
    confirms timed out."""
    ht = _harness_tests()
    job = ht._attempt.AttemptJob(proof=str(tree / relpath), purpose="judge" if timed_out is None else "confirm",
                                 timeout=_proof_timeout(relpath, bool(timed_out)), root=str(tree))
    return ht._attempt.run(ht._run_context(root=str(tree)), job)


def _red_lines(result) -> list[str] | None:
    """The proof's last failing lines when the attempt is red, else None. Only a pass and a platform skip are green:
    a run that never ran (cannot-run, skipped) refuses, so a missing runner never ships a proof."""
    if result.status in ("pass", "platform-skip"):
        return None
    return (result.detail or result.status).strip().splitlines()[-6:] or [result.status]


def _is_shipped_proof(relpath: str) -> bool:
    return _proof_catalog().shipped_row(relpath)


# One judge call's shipped-set proof results run side by side: {relpath: the red attempt, or None when green}.
_SHIPPED_RUNS: dict[str, object] = {}
# One judge call's choice: run proof rows here (`--run-proofs`, or a baseline with no CI workflow), and whether the
# hand-off to CI was printed.
_PROOF_RUN = {"here": False, "noted": False}
_BASELINE_CI = ".github/workflows/baseline.yml"


def _proofs_left_to_ci(lock: dict, source: BaselineSource | None) -> bool:
    """A baseline that carries its CI workflow runs every shipped proof on the publish PR, on hosted machines, so a
    judge running them here first spends this machine's slots on a check the PR repeats; a red there leaves the
    PR open and names the proof."""
    if _PROOF_RUN["here"] or not isinstance(source, BaselineSource):
        return False
    if _git(source.path, ["cat-file", "-e", f"{source.sha}:{_BASELINE_CI}"], check=False).returncode != 0:
        return False
    if not _PROOF_RUN["noted"]:
        _PROOF_RUN["noted"] = True
        print(f"judge: proof rows are left to the publish PR's CI ({_BASELINE_CI}); --run-proofs runs them here",
              file=sys.stderr, flush=True)
    return True


def _prerun_shipped_proofs(root: Path, relpaths: list[str], lock: dict, source: BaselineSource | None,
                           pushing: dict[str, str], commit: str | None) -> None:
    """Run every proof row of this judge call in its shipped set at once, a line printed as each starts. Rows of
    one layer share one tree, since the tree depends on the row only through its layer; each proof writes only
    under its own temp root, as in the runner's pool. A proof red here reruns alone before any refusal
    (`_refuse_proof_red_in_shipped_set`): a red under load is no verdict. One proof after another, each in its own
    fresh tree, ran 115 proof rows for over an hour with no line printed."""
    _SHIPPED_RUNS.clear()
    proofs = [rel for rel in relpaths if _is_shipped_proof(rel)]
    if source is None or not proofs or _proofs_left_to_ci(lock, source):
        return
    data = _row_bytes(root, commit, pushing)
    files = lock.get("files", {})
    groups: dict[str | None, list[str]] = {}
    for rel in proofs:
        if data.get(rel) is not None:
            layer = (files.get(rel) or {}).get("layer")
            groups.setdefault(layer if layer in FULL_LAYERS else None, []).append(rel)
    jobs = [rel for rels in groups.values() for rel in rels]
    if not jobs:
        return
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from machine_slots import parallel_budget
    from concurrent.futures import ThreadPoolExecutor
    started = [0]
    with contextlib.ExitStack() as stack:
        trees = {}
        for layer, rels in groups.items():
            tree = stack.enter_context(_shipped_checkout(root, rels[0], data[rels[0]], lock, source, pushing, commit))
            trees.update((rel, tree) for rel in rels)

        def run(rel: str) -> tuple[str, object]:
            started[0] += 1
            print(f"judge: shipped-set proof {started[0]} of {len(jobs)}: {rel}", file=sys.stderr, flush=True)
            result = _judge_proof(rel, trees[rel])
            return rel, None if _red_lines(result) is None else result
        with parallel_budget(len(jobs)) as width, ThreadPoolExecutor(max_workers=width) as pool:
            _SHIPPED_RUNS.update(pool.map(run, jobs))
    red = sorted(rel for rel, result in _SHIPPED_RUNS.items() if result is not None)
    print(f"judge: shipped-set proofs: {len(jobs) - len(red)} green, {len(red)} red side by side"
          + (f"; each red reruns alone: {', '.join(red)}" if red else ""), file=sys.stderr, flush=True)


def _refuse_proof_red_in_shipped_set(root: Path, relpath: str, data: bytes | None, lock: dict,
                                     source: BaselineSource | None, pushing: dict[str, str],
                                     commit: str | None) -> None:
    """A proof that passes here may reach a file at run time (a built path, a `require`, a `sys.path`
    import) that consumers lack; no static scan sees it. Run the proof in the shipped set and refuse on red,
    naming its last failing lines: green side by side (`_prerun_shipped_proofs`) stands, and a proof red there or
    not yet run runs alone. Python and Node proofs run; any other proof is not run."""
    if source is None or not _is_shipped_proof(relpath) or data is None or _proofs_left_to_ci(lock, source):
        return
    if relpath in _SHIPPED_RUNS and _SHIPPED_RUNS[relpath] is None:
        return
    first = _SHIPPED_RUNS.get(relpath)
    if first is not None:
        print(f"judge: shipped-set proof red side by side, rerun alone: {relpath}", file=sys.stderr, flush=True)
    # Windows refuses to remove a tree a scanner or a lingering child still holds; it is regenerable scratch.
    with _shipped_checkout(root, relpath, data, lock, source, pushing, commit) as tree:
        red = _red_lines(_judge_proof(relpath, tree, timed_out=None if first is None else first.timeout))
    if red is not None:
        raise BaselineError(
            f"{relpath} is red in the shipped set (the baseline's files plus the rows judged push, which is "
            f"what a consumer holds); it reaches a file consumers lack, or the pushed rows break it:\n"
            + "\n".join(f"    {line}" for line in red))


def _push_preflight(root: Path, relpath: str, entry: dict, data: bytes | None, profile: dict,
                    subs: dict, source: BaselineSource | None, source_error: str | None,
                    accept_hits: list[str] | None, lock: dict, pushing: dict[str, str],
                    commit: str | None = None) -> list[str]:
    """Refuses every unaccepted identity hit in the row at once; returns the accepted hit ids its content
    carries, which the verdict records so `publish` honors them."""
    content = data if data is not None else _content_bytes(root, relpath)
    text = content.decode("utf-8", errors="replace") if content is not None and not is_binary(content) else ""
    literal = sorted(key for key in subs if key.startswith("{{") and key in text) if relpath not in PLACEHOLDER_OK else []
    if literal:
        raise BaselineError(
            f"{relpath} holds {', '.join(literal)} literally, which a consumer's pull renders, so the row can never "
            f"match the baseline again; build the token from parts (\"{{{{\" + name + \"}}}}\")")
    hits = _identity_hits(root, relpath, profile, data, subs)
    refused = [hit for hit in hits if hit.id not in (accept_hits or [])]
    if refused:
        raise BaselineError("\n".join(
            f"identity scan hit in {relpath}:{hit.line} ({hit.token_kind}): {hit.excerpt}; "
            f"fix the source, or pass --accept-hit {hit.id} for a legitimate generic use" for hit in refused))
    if entry.get("layer") not in FULL_LAYERS:
        if source is None:
            raise BaselineError(f"row has no layer and the baseline cannot be read to see "
                                f"whether it ships: {relpath} ({source_error})")
        if _upstream_sha(source, relpath, subs) is None:
            raise BaselineError(
                f"new row has no layer and publish refuses it; record one first: "
                f"classify {relpath} --status tracked --layer pure|coding|godot")
    _refuse_push_over_newer_upstream(root, relpath, entry, lock, source)
    _refuse_unshipped_dependencies(root, relpath, data, lock, source, pushing, commit)
    if _TOOL_RELPATH.search(relpath) and source is not None and _upstream_sha(source, relpath, subs) is None:
        _refuse_unproven_new_tool(root, lock.get("files", {}), relpath, {}, pushing, commit)
    _refuse_proof_red_in_shipped_set(root, relpath, data, lock, source, pushing, commit)
    return sorted({hit.id for hit in hits})


def _carry_walk(root: Path, base: str, head: str, relpath: str,
                start_shas: set[str]) -> tuple[str | None, bytes | str | None, bytes | None]:
    """(final sha, first carried commit's blob before it, final blob), or (None, reason, None)
    where the reason is the `not carried` text. Walks first-parent commits oldest first; the first change
    must start from one of `start_shas`."""
    commits = _git_text(root, ["rev-list", "--reverse", "--first-parent", f"{base}..{head}"]).split()
    cursor, first_before, final = None, None, None
    changed = False
    for commit in commits:
        pair = _cat_file_many(root, [f"{commit}^:{relpath}", f"{commit}:{relpath}"]) or [None, None]
        before, after = pair
        if before is None and after is not None:
            return None, "added by the range", None
        if before is not None and after is None:
            return None, "deleted by the range", None
        if before is None or after is None or content_sha(relpath, before) == content_sha(relpath, after):
            continue
        changed = True
        if content_sha(relpath, before) not in ({cursor} if first_before is not None else start_shas):
            return None, "chain broken", None
        if first_before is None:
            first_before = before
        cursor, final = content_sha(relpath, after), after
    if not changed:
        return None, "unchanged by the range", None
    return cursor, first_before, final


def _diff_stat(before: bytes, after: bytes) -> tuple[int, int]:
    added = removed = 0
    for line in difflib.ndiff(before.decode("utf-8", errors="replace").splitlines(),
                              after.decode("utf-8", errors="replace").splitlines()):
        if line.startswith("+ "):
            added += 1
        elif line.startswith("- "):
            removed += 1
    return added, removed


def v2_carry(root: Path, relpaths: list[str], carry: str, baseline_dir: str | None = None,
             accept_hits: list[str] | None = None, run_proofs: bool = False) -> int:
    _PROOF_RUN.update(here=run_proofs, noted=False)
    _validate_relpaths(relpaths)
    base, head = carry.split("..", 1)
    for rev in (base, head):
        if _git(root, ["rev-parse", "--verify", "-q", rev + "^{commit}"], check=False).returncode != 0:
            raise BaselineError(f"--carry names a revision git cannot read: {rev}")
    source, source_error = _try_source(root, baseline_dir)
    snapshots: dict[str, dict] = {}
    report: list[str] = []
    finals: dict[str, bytes | None] = {}

    def apply(lock: dict):
        snapshots["before"] = copy.deepcopy(lock)
        report.clear()
        files = lock.get("files", {})
        subs = lock.get("substitutions", {})
        profile = None
        carried = []
        walks: dict[str, tuple[str, bytes | str | None, bytes | None]] = {}
        for relpath in relpaths:
            if relpath not in files:
                raise BaselineError(f"not a row: {relpath}")
            old = files[relpath].get("judged") or {}
            if old.get("verdict") != "push":
                report.append(f"not carried: {relpath} (judged {old.get('verdict') or 'never'}, not push)")
                continue
            # A pulled row's recorded upstream copy is already published, so a chain may start
            # there too: upstream at the row's base commit.
            base_text = _upstream_text_at(source, relpath, _row_base(lock, files[relpath]), subs)
            base_sha = sha(base_text.encode("utf-8")) if base_text is not None else None
            starts = {value for value in (old.get("sha"), base_sha) if value}
            final_sha, first_before, final = _carry_walk(root, base, head, relpath, starts)
            if final_sha is None:
                report.append(f"not carried: {relpath} ({first_before})")
                continue
            walks[relpath] = (final_sha, first_before, final)
        # Only rows whose carry succeeded are being pushed at their final sha; a named dependency whose carry
        # failed is judged at its current blob like any other dependency.
        carrying = {rel: walk[0] for rel, walk in walks.items()}
        refusals = []
        for relpath, (final_sha, first_before, final) in walks.items():
            entry = files[relpath]
            old = entry.get("judged") or {}
            if profile is None:
                profile = baseline_identity.build_profile_for_repo(root, baseline_dir=baseline_dir, source=source)
            try:
                accepted = _push_preflight(root, relpath, entry, final, profile, subs, source, source_error,
                                           [*(accept_hits or []), *old.get("accepted_hits", [])], lock, carrying)
            except BaselineError as exc:
                refusals.append(str(exc))
                continue
            added, removed = _diff_stat(first_before, final)
            start = content_sha(relpath, first_before)
            report.append(f"carried: {relpath} (+{added} -{removed}) {start[:8]}..{final_sha[:8]}")
            decision = _decision(root, relpath, "push", sha_value=final_sha)
            decision["carried_from"] = start
            if accepted:
                decision["accepted_hits"] = accepted
            entry["judged"] = decision
            carried.append(relpath)
        if refusals:
            raise BaselineError("\n".join(refusals))
        snapshots["after"] = copy.deepcopy(lock)
        finals.clear()
        finals.update({relpath: walks[relpath][2] for relpath in carried})
        return carried or NO_CHANGE

    try:
        mutate_lock(root, apply, source=source)
        for line in report:
            print(line)
        _print_closure_delta(root, snapshots.get("before"), snapshots.get("after"), source, source_error)
        _print_dependent_notes(root, finals, snapshots.get("after"), source)
    finally:
        if source is not None:
            source.close()
    return 0


def _committed_deletion(root: Path, commit: str | None, relpath: str, source, lock: dict) -> str | None:
    """The commit that deleted `relpath` from this project, when upstream still carries it: a push of that
    row publishes the deletion. None for a file never committed, or one upstream lacks."""
    if source is None or _upstream_sha(source, relpath, lock.get("substitutions", {})) is None:
        return None
    found = _git(root, ["log", "-1", "--diff-filter=D", "--format=%H", commit or "HEAD", "--", relpath], check=False)
    return _lf(found.stdout).decode(errors="replace").strip() or None if found.returncode == 0 else None


def v2_judge(root: Path, relpaths: list[str], verdict: str, borderline: bool,
              confirm: bool, force: bool, commit: str | None = None,
              baseline_dir: str | None = None, accept_hits: list[str] | None = None, run_proofs: bool = False) -> int:
    _PROOF_RUN.update(here=run_proofs, noted=False)
    if verdict not in VERDICTS:
        raise UsageError("--verdict must be push, keep-local or fork")
    if borderline and confirm:
        raise UsageError("--borderline and --confirm are mutually exclusive")
    _ROW_BYTES.clear()  # a row's bytes hold for one call; the next call reads the tree it then finds
    _SHIPPED_RUNS.clear()
    _validate_relpaths(relpaths)
    source, source_error = _try_source(root, baseline_dir)
    snapshots: dict[str, dict] = {}

    def apply(lock: dict):
        snapshots["before"] = copy.deepcopy(lock)
        files = lock.get("files", {})
        decisions = {}
        current = {rel: None if data is None else content_sha(rel, data) if commit else sha(data)
                   for rel, data in _row_bytes(root, commit, relpaths).items()}
        deletions = []
        for relpath in relpaths:
            if relpath not in files:
                raise BaselineError(f"not a row: {relpath}")
            current_sha = current[relpath]
            if current_sha is None and verdict == "push" and _committed_deletion(root, commit, relpath, source, lock):
                deletions.append(relpath)
                continue
            if current_sha is None:
                raise BaselineError(f"could not read content for {relpath}")
            decisions[relpath] = current_sha
            old = files[relpath].get("judged") or {}
            if old.get("sha") == current_sha and old.get("verdict") not in (None, verdict) and not force:
                raise BaselineError(f"different verdict for the same content; use --force: {relpath}")
        subs = lock.get("substitutions", {})
        pushing = {rel: current[rel] for rel in relpaths} if verdict == "push" else {}
        if verdict == "push":
            _prerun_shipped_proofs(root, [rel for rel in decisions if (files[rel].get("judged") or {}).get("sha")
                                          != decisions[rel] or accept_hits], lock, source, pushing, commit)
        profile = None  # built on the first pushed row: it reads the pinned template tree
        changed = []
        refusals = []
        for relpath, current_sha in decisions.items():
            entry = files[relpath]
            old = entry.get("judged") or {}
            # A tracked row never shipped (upstream lacks it, and its base holds no copy) is local;
            # left tracked it reads `removed-upstream` in `check --strict`.
            unshipped = (
                verdict == "keep-local" and _entry_status(entry) == "tracked"
                and source is not None and _upstream_sha(source, relpath, subs) is None
                and _upstream_text_at(source, relpath, _row_base(lock, entry), subs) is None
            )
            # A verdict the row's status already implies is pruned by `save_lock`, so a repeat is
            # the sha plus no verdict; any other verdict is the sha plus that verdict.
            copies_status = _status_says(relpath, "local" if unshipped else _entry_status(entry), verdict)
            kept_verdict = None if copies_status else verdict
            same = (
                old.get("sha") == current_sha
                and old.get("verdict") == kept_verdict
                and (not confirm or not old.get("borderline"))
                and not unshipped
            )
            if same and not (verdict == "push" and accept_hits):
                continue
            accepted = []
            if verdict == "push":
                if profile is None:
                    profile = baseline_identity.build_profile_for_repo(root, baseline_dir=baseline_dir, source=source)
                data = _row_bytes(root, commit, relpaths)[relpath]
                try:
                    accepted = _push_preflight(root, relpath, entry, data, profile, subs, source, source_error,
                                               accept_hits, lock, pushing, commit)
                except BaselineError as exc:
                    refusals.append(str(exc))
                    continue
            entry["judged"] = _decision(
                root, relpath, verdict, sha_value=current_sha,
                borderline=borderline and not confirm, accepted_hits=accepted or None,
            )
            if unshipped:
                entry["status"] = "local"
                entry.pop("base", None)
            elif verdict == "keep-local" and "base" in entry and entry["base"] is None:
                # The judgment is the row's reconcile point: it now reads at the pin.
                entry.pop("base", None)
            changed.append(relpath)
        for relpath in deletions:
            deleted = _committed_deletion(root, commit, relpath, source, lock)
            if files[relpath].get("judged") == {"verdict": "push", "deleted": deleted}:
                continue
            files[relpath]["judged"] = {"verdict": "push", "deleted": deleted}
            changed.append(relpath)
        if refusals:
            raise BaselineError("\n".join(refusals))
        snapshots["after"] = copy.deepcopy(lock)
        return changed or NO_CHANGE

    try:
        result = mutate_lock(root, apply, source=source)
        if result is NO_CHANGE:
            print("no change")
        else:
            for relpath in result:
                print(f"judged: {relpath}")
            _print_closure_delta(root, snapshots.get("before"), snapshots.get("after"), source, source_error)
            after = snapshots.get("after") or {}
            pushed: dict[str, bytes | None] = {}
            for relpath in result if verdict == "push" else ():
                if (after.get("files", {}).get(relpath, {}).get("judged") or {}).get("deleted"):
                    pushed[relpath] = None
                else:
                    blob = _row_bytes(root, commit, relpaths)[relpath]
                    if blob is not None:
                        pushed[relpath] = blob
            _print_dependent_notes(root, pushed, after or None, source)
    finally:
        if source is not None:
            source.close()
    return 0


def v2_triage(root: Path, lock: dict, source: BaselineSource, batch: int, as_json: bool,
              baseline_dir: str | None = None) -> int:
    """Each row's `identity` lists every hit `judge --verdict push` would refuse, scanned over the
    reverse-substituted file; the diff shows substituted text, so it cannot tell a judge which
    literals ship."""
    files = lock.get("files", {})
    current = _content_shas(root, [relpath for relpath, entry in files.items()
                                   if _entry_status(entry) in ("tracked", "local", "forked")])
    held = _held_proofs(root, lock)
    selected = []
    for relpath, entry in sorted(files.items()):
        if _triage_needed(root, source, lock, relpath, entry, current.get(relpath, _UNREAD), held):
            selected.append((relpath, entry))
        if len(selected) >= batch:
            break
    rows = []
    profile = baseline_identity.build_profile_for_repo(root, baseline_dir=baseline_dir, source=source) if selected else None
    subs = lock.get("substitutions", {})
    for relpath, entry in selected:
        judged = entry.get("judged") or {}
        since = _since_verdict(root, relpath, judged.get("sha"), _content_bytes(root, relpath))
        rows.append({
            "relpath": relpath,
            "status": _entry_status(entry),
            "layer": entry.get("layer"),
            "sha": current[relpath] if relpath in current else _content_sha(root, relpath),
            "prior_verdict": judged.get("verdict"),
            "diff": _diff_text(root, source, lock, relpath),
            "since_verdict": since[0],
            "since_verdict_reason": since[1],
            "identity": [{"id": hit.id, "line": hit.line, "kind": hit.token_kind, "excerpt": hit.excerpt}
                         for hit in _identity_hits(root, relpath, profile, substitutions=subs)],
            "subjects": [{"tool": tool, "status": status} for tool, status in held.get(relpath, ())],
        })
    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        for row in rows:
            print(f"{row['relpath']} status={row['status']} layer={row['layer']} sha={row['sha']}")
            if row["subjects"]:
                print(_held_proof_line(row["relpath"], [(item["tool"], item["status"]) for item in row["subjects"]]))
            print(row["diff"], end="" if row["diff"].endswith("\n") else "\n")
            if row["since_verdict"] is None:
                print(f"since verdict: unknown ({row['since_verdict_reason']})")
            else:
                print("since verdict:" + ("" if row["since_verdict"] else " unchanged"))
                print(row["since_verdict"], end="" if row["since_verdict"].endswith("\n") else "\n")
        if not rows:
            print("no change")
    return 0


_GONE_ROW_STEP = ("`judge {relpath} --verdict push` publishes the deletion, "
                  "or `classify {relpath} --status local` declines the file")


def _adopted_head(path: Path, baseline_dir: str | None) -> str | None:
    """The commit a pull would adopt, read without a fetch the way `_open_source` resolves it: the
    checkout's `HEAD` for `--baseline-dir`, else the cache clone's `FETCH_HEAD`."""
    if not path.is_dir():
        return None
    if baseline_dir:
        result = _git(path, ["rev-parse", "--verify", "HEAD^{commit}"], check=False)
        return _lf(result.stdout).decode("utf-8", errors="replace").strip() or None if result.returncode == 0 else None
    return _fetched_commit(path)


def _head_shipped(root: Path, baseline_dir: str | None, lock: dict, layers: list[str]) -> frozenset[str]:
    """The paths a bare pull of the baseline head would write for a project holding no row of them: the head's
    manifest paths in the profile `layers`, less the `offer` rows a pull lists and never adopts (what `plan_pull`
    targets), read from the manifest in the local object store with no fetch. Raises when no head is readable."""
    path = Path(baseline_dir).resolve() if baseline_dir else (root / CACHE_CLONE).resolve()
    head = _adopted_head(path, baseline_dir)
    reason = f"no baseline head is readable in {path}"
    if head:
        source = BaselineSource(path, head, _BatchReader(path, head))
        try:
            if source.read_repo(MANIFEST_NAME) is None:
                reason = f"head {head} has no {MANIFEST_NAME}"
            else:
                items = _manifest_items_v2(source)
                unrowed = _unrowed_manifest_paths({"never_ship": lock.get("never_ship")}, items, layers)
                return frozenset(path for path in unrowed if items[path].get("sync") != "offer")
        finally:
            source.close()
    raise BaselineError(
        f"cannot read the baseline head, so forget cannot tell whether the next pull ships the row ({reason}); "
        "run `check` to fetch the baseline, or pass --baseline-dir <baseline checkout>, then retry")


def v2_forget(root: Path, relpaths: list[str], force: bool, baseline_dir: str | None = None,
              layers: list[str] | None = None) -> int:
    _validate_relpaths(relpaths)
    current = load_lock(root)
    shipped = (_head_shipped(root, baseline_dir, current, layers or resolve_layers_v2(current, None))
               if any(relpath in current.get("files", {}) for relpath in relpaths) else frozenset())

    def apply(lock: dict):
        files = lock.get("files", {})
        known = [relpath for relpath in relpaths if relpath in files]
        unknown = [relpath for relpath in relpaths if relpath not in files]
        held = [relpath for relpath in known if relpath in shipped]
        if held:
            steps = "; ".join(_GONE_ROW_STEP.format(relpath=relpath) for relpath in held)
            raise BaselineError(f"the baseline head still ships {', '.join(held)}: forgetting the row makes the "
                                f"next pull write the file back. {steps}")
        for relpath in known:
            if (root / relpath).exists() and not force:
                raise BaselineError(f"row file exists; use --force: {relpath}")
        for relpath in known:
            del files[relpath]
        return (known, unknown) if known else NO_CHANGE

    result = mutate_lock(root, apply)
    if result is NO_CHANGE:
        print("no change (not a row)")
        for relpath in relpaths:
            print(f"not a row: {relpath}")
        return 0
    known, unknown = result
    for relpath in known:
        print(f"forgot: {relpath}")
    for relpath in unknown:
        print(f"not a row: {relpath}")
    return 0


def _gc_rows(root: Path, lock: dict) -> tuple[list[tuple[str, str]], dict[str, int]]:
    rows = []
    totals = {"drop": 0, "keep-tracked": 0, "keep-declined": 0, "unreadable": 0}
    for relpath, entry in sorted(lock.get("files", {}).items()):
        if (root / relpath).exists():
            continue
        status = _entry_status(entry) if isinstance(entry, dict) else ""
        if status == "local" and entry.get("absent"):
            tag = "keep-declined"
        elif status in ("local", "forked", "watch"):
            tag = "drop"
        elif status == "tracked":
            tag = "keep-tracked"
        else:
            tag = "unreadable"
        rows.append((relpath, tag))
        totals[tag] += 1
    return rows, totals


def v2_gc(root: Path, apply_changes: bool) -> int:
    lock = load_lock(root)
    rows, totals = _gc_rows(root, lock)
    scanned = sum(totals.values())
    for relpath, tag in rows:
        if tag == "keep-tracked":
            print(f"{tag}: {relpath} (if the baseline ships it: "
                  f"{_GONE_ROW_STEP.format(relpath=relpath)}; `forget` only a row it does not ship)")
        else:
            print(f"{tag}: {relpath}")
    print("totals: scanned=%d drop=%d keep-tracked=%d keep-declined=%d unreadable=%d" % (
        scanned, totals["drop"], totals["keep-tracked"], totals["keep-declined"], totals["unreadable"]))
    if not apply_changes:
        if not rows:
            print("no change")
        return 0
    if totals["unreadable"] or sum(totals.values()) != scanned:
        raise BaselineError("gc refuses unreadable or unreconciled rows")

    def apply(lock_value: dict):
        current_rows, current_totals = _gc_rows(root, lock_value)
        if current_totals["unreadable"] or sum(current_totals.values()) != len(current_rows):
            raise BaselineError("gc refuses unreadable or unreconciled rows")
        dropped = [relpath for relpath, tag in current_rows if tag == "drop"]
        for relpath in dropped:
            lock_value["files"].pop(relpath, None)
        return dropped or NO_CHANGE

    dropped = mutate_lock(root, apply)
    if dropped is NO_CHANGE:
        print("no change")
    else:
        for relpath in dropped:
            print(f"dropped: {relpath}")
    return 0


def v2_fork(root: Path, relpaths: list[str], source: BaselineSource) -> int:
    _validate_relpaths(relpaths)

    def apply(lock_value: dict):
        changed = []
        current = _content_shas(root, relpaths)
        for relpath in relpaths:
            entry = lock_value.get("files", {}).get(relpath)
            if entry is None:
                raise BaselineError(f"not a row: {relpath}")
            current_sha = current[relpath]
            if current_sha is None:
                raise BaselineError(f"could not read content for {relpath}")
            if (
                _entry_status(entry) == "forked"
                and entry.get("base") == source.sha
                and (entry.get("judged") or {}).get("sha") == current_sha
            ):
                continue
            entry["status"] = "forked"
            entry["base"] = source.sha
            entry["judged"] = _decision(root, relpath, None, sha_value=current_sha)
            changed.append(relpath)
        return changed or NO_CHANGE

    result = mutate_lock(root, apply, source=source)
    if result is NO_CHANGE:
        print("no change")
    else:
        for relpath in result:
            print(f"forked: {relpath}")
    return 0


def v2_track(root: Path, relpaths: list[str], source: BaselineSource) -> int:
    _validate_relpaths(relpaths)

    def apply(lock_value: dict):
        changed = []
        subs = lock_value.get("substitutions", {})
        for relpath in relpaths:
            entry = lock_value.get("files", {}).get(relpath)
            if entry is None:
                raise BaselineError(f"not a row: {relpath}")
            if _entry_status(entry) not in ("forked", "tracked"):
                raise BaselineError(f"track requires a forked row: {relpath}")
            upstream = upstream_text(source, relpath, subs)
            if upstream is None:
                raise _missing_error(relpath)
            local = local_text(root, relpath, subs)
            if local is None or local != upstream:
                raise BaselineError(
                    f"track requires content equal to upstream: {relpath} — first run pull --force {relpath}"
                )
            if _entry_status(entry) == "tracked" and "base" not in entry and not entry.get("judged"):
                continue
            entry["status"] = "tracked"
            entry.pop("base", None)
            entry.pop("judged", None)
            changed.append(relpath)
        return changed or NO_CHANGE

    result = mutate_lock(root, apply, source=source)
    if result is NO_CHANGE:
        print("no change")
    else:
        for relpath in result:
            print(f"tracked: {relpath}")
    return 0


def _merge3(local: str, base: str, upstream: str) -> tuple[str, int]:
    """`git merge-file` of local and upstream over base: the merged text and its conflict count."""
    with tempfile.TemporaryDirectory(prefix="merge3_", ignore_cleanup_errors=True) as tmp:
        paths = []
        for name, text in (("local", local), ("base", base), ("upstream", upstream)):
            path = Path(tmp) / name
            path.write_bytes(text.encode("utf-8"))
            paths.append(str(path))
        result = subprocess.run(
            ["git", "merge-file", "-p", "-L", "local", "-L", "base", "-L", "upstream", *paths],
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
    if result.returncode < 0 or result.returncode > 127:
        raise BaselineError(f"git merge-file failed: {result.stderr.decode('utf-8', errors='replace')}")
    return result.stdout.decode("utf-8", errors="replace"), result.returncode


def _apply_source_mode(root: Path, source: BaselineSource, relpath: str) -> None:
    if relpath in source.exec_relpaths():
        os.chmod(root / relpath, 0o755)


def _write_row(root: Path, source: BaselineSource, relpath: str, data: bytes | str) -> None:
    """Every pull write of a delivered row: its content and the baseline's executable bit, in one call."""
    _write_lf(root / relpath, data)
    _apply_source_mode(root, source, relpath)


MERGE_COPY_DIR = Path(".claude") / "scratch" / "baseline_merge"
MERGE_MARKER_RE = re.compile(r"^(?:<{7} local|={7}|>{7} upstream)$", re.M)


def _merge_base_marker(copy_path: Path) -> Path:
    """The file beside a conflict copy holding the upstream hash that copy was merged against."""
    return copy_path.with_name(copy_path.name + ".base")


def _merge_row(root: Path, source: BaselineSource | Path, lock: dict, relpath: str, entry: dict,
               upstream: str, unsettled: list[tuple[str, str, Path | None]], *,
               write_conflicts: bool) -> str | None:
    """The 3-way merge of a row's local copy and its upstream copy over the upstream copy at its base: the
    merged text to land, or None with the reason recorded in `unsettled`. A hunk conflict leaves a marker copy
    under `MERGE_COPY_DIR` that the owner resolves in place; a later pull reads that copy as the merge while
    the local and upstream text it was made from are unchanged."""
    if not _git_clean_path(root, relpath):
        unsettled.append((relpath, "uncommitted local edits; commit or discard them", None))
        return None
    if isinstance(upstream, BinaryText):
        unsettled.append((relpath, "binary row; `fork` keeps yours, `pull --force` takes upstream", None))
        return None
    subs = lock.get("substitutions", {})
    local = local_text(root, relpath, subs) or ""
    copy_path = (root / MERGE_COPY_DIR / relpath).resolve()
    marker = _merge_base_marker(copy_path)
    inputs = sha(upstream.encode("utf-8")) + " " + sha(local.encode("utf-8"))
    if copy_path.is_file() and marker.is_file() and marker.read_text(encoding="utf-8").strip() == inputs:
        text = copy_path.read_text(encoding="utf-8")
        marks = len(MERGE_MARKER_RE.findall(text))
        hunks = max(1, marks // 3) if marks else 0
    else:
        base = _upstream_text_at(source, relpath, _reconcile_base(source, lock, relpath, entry, local), subs)
        # No upstream copy at the base: merge over an empty base, so every line the two sides
        # disagree on is a conflict hunk.
        text, hunks = _merge3(local, base or "", upstream)
        if hunks and write_conflicts:
            _write_lf(copy_path, text)
            _write_lf(marker, inputs + "\n")
    if hunks:
        unsettled.append((relpath, f"{hunks} hunks; resolve the markers in the copy, or `fork` keeps yours", copy_path))
        return None
    return text


def _drop_merge_copy(root: Path, relpath: str) -> None:
    copy_path = root / MERGE_COPY_DIR / relpath
    copy_path.unlink(missing_ok=True)
    _merge_base_marker(copy_path).unlink(missing_ok=True)


MERGEABLE_STATES = ("diverged", "forked-upstream-moved")


@dataclass
class PullPlan:
    """What a pull would do at one pin, decided without touching a live file. `rows` holds each
    target's `(relpath, action, content)`: `None` adopts a new row, `noop`, `update`, `merge`,
    `seed`, `retire` and `keep-local` are the other actions, and only a merge carries merged text."""
    rows: list[tuple[str, str | None, str | None]]
    unsettled: list[tuple[str, str, Path | None]]
    offered: list[str]
    unrowed_differs: list[str]
    skipped: int
    manifest_layers: dict[str, str | None]
    layers: list[str]


@dataclass
class AppliedPull:
    """What an applied plan wrote, by the line `v2_pull` prints for each path. `changed` holds every
    path the pull touched, in plan order; the other lists name the report class of the paths in it."""
    changed: list[str]
    retired: list[str]
    kept_local: list[str]
    kept_seeds: list[str]
    merged: list[str]


def plan_pull(root: Path, source: BaselineSource, lock: dict, relpaths: list[str], layers: list[str],
              force: bool, *, write_conflicts: bool = False) -> PullPlan:
    """Plan a pull without touching live files. Only an applying caller writes scratch conflict copies."""
    _validate_relpaths(relpaths)
    manifest_items = _manifest_items_v2(source)
    manifest_layers = {relpath: item.get("layer") for relpath, item in manifest_items.items()}
    files = lock.get("files", {})
    skipped = 0
    unrowed_differs: list[str] = []
    offered: list[str] = []
    unsettled: list[tuple[str, str, Path | None]] = []
    states = {}
    if relpaths:
        targets = []
        for path in relpaths:
            entry = files.get(path)
            layer = entry.get("layer") if entry is not None else manifest_layers.get(path)
            if layer and layer not in layers:
                skipped += 1
                continue
            targets.append(path)
    else:
        targets = []
        for path, entry in sorted(files.items()):
            if not in_profile(entry, layers):
                continue
            state = _v2_state(root, source, lock, path, entry, layers)
            if state in ("upstream-updated", "new-upstream", *MERGEABLE_STATES) or (
                state == "removed-upstream" and _entry_status(entry) == "tracked"
            ):
                targets.append(path)
                states[path] = state
        unrowed = _unrowed_manifest_paths(lock, manifest_items, layers)
        offered = [path for path in unrowed if manifest_items[path].get("sync") == "offer"]
        targets.extend(path for path in unrowed if path not in offered)
    plans = []
    subs = lock.get("substitutions", {})
    for relpath in dict.fromkeys(targets):
        entry = files.get(relpath)
        leaving = entry is not None and _leaves_profile(source, relpath, entry, layers)
        upstream = None if leaving else upstream_text(source, relpath, subs)
        if upstream is None:
            if entry is None or _entry_status(entry) != "tracked":
                raise _missing_error(relpath)
            local = local_text(root, relpath, subs)
            base_text = _reconcile_text(root, source, lock, relpath, entry, local, None)
            action = "retire" if local is None or local == base_text else "keep-local"
            plans.append((relpath, action, None))
            continue
        if entry is None:
            local = local_text(root, relpath, subs)
            if manifest_items.get(relpath, {}).get("sync") == "seed":
                plans.append((relpath, "seed", upstream if local is None else None))
                continue
            if local is not None and sha(local.encode("utf-8")) != sha(upstream.encode("utf-8")):
                if relpaths and not force:
                    raise BaselineError(f"pull requires --force: {relpath} exists locally with "
                                        "different content and no lock row")
                if not relpaths:
                    unrowed_differs.append(relpath)
                    continue
            plans.append((relpath, None, upstream))
            continue
        state = states.get(relpath) or _v2_state(root, source, lock, relpath, entry)
        if state == "in-sync":
            plans.append((relpath, "noop", upstream))
            continue
        if state == "composed-drift":
            raise BaselineError(f"pull refuses {state}: {relpath}")
        if state in MERGEABLE_STATES and not relpaths:
            text = _merge_row(root, source, lock, relpath, entry, upstream, unsettled,
                              write_conflicts=write_conflicts)
            if text is not None:
                plans.append((relpath, "merge", text))
            continue
        needs_force = state in {
            "local-modified", "diverged", "forked", "forked-upstream-moved",
            "forked-base-unknown", "local", "watch",
        }
        if needs_force and not force:
            hint = "; a bare `pull` merges both sides" if state in MERGEABLE_STATES else ""
            raise BaselineError(f"pull requires --force for {state}: {relpath}{hint}")
        if force and not _git_clean_path(root, relpath):
            raise BaselineError(f"forced pull refuses a dirty path: {relpath}")
        plans.append((relpath, "update", upstream))
    return PullPlan(plans, unsettled, offered, unrowed_differs, skipped, manifest_layers, layers)


@dataclass
class _PullApply:
    """What one applied pull carries between its row handlers: the tree, the lock rows it
    mutates, the report it fills, the rows the pin move takes, and the seed rows decided last."""
    root: Path
    source: BaselineSource
    plan: PullPlan
    files: dict
    report: AppliedPull
    taken: set[str]
    seeds: list[str]


def _apply_seed(state: _PullApply, relpath: str, content: str | None) -> None:
    """A manifest `seed` row: project-owned once it exists, so a new copy lands and an existing file
    is kept, and the row becomes `local` after every write (the seed step runs last)."""
    if content is not None:
        _write_row(state.root, state.source, relpath, content)
    else:
        state.report.kept_seeds.append(relpath)
    state.seeds.append(relpath)
    state.taken.add(relpath)


def _apply_retire(state: _PullApply, relpath: str, _content: str | None) -> None:
    """An unmodified row upstream removed: its file goes and its lock row with it."""
    (state.root / relpath).unlink(missing_ok=True)
    del state.files[relpath]
    state.report.retired.append(relpath)
    state.taken.add(relpath)


def _apply_keep_local(state: _PullApply, relpath: str, _content: str | None) -> None:
    """A modified copy upstream removed: the file stays and the row records the project's own."""
    entry = state.files[relpath]
    entry["status"] = "local"
    entry.pop("base", None)
    state.report.kept_local.append(relpath)
    state.taken.add(relpath)


def _apply_merge(state: _PullApply, relpath: str, content: str | None) -> None:
    """A 3-way merge that settled: the merged text lands, its conflict copy goes, and a fork stays a
    fork with its base moved to the upstream this merge saw and its verdict judging the merged text."""
    _write_row(state.root, state.source, relpath, content)
    _drop_merge_copy(state.root, relpath)
    state.report.merged.append(relpath)
    entry = state.files[relpath]
    if _entry_status(entry) == "forked":
        entry["base"] = state.source.sha
        entry["judged"] = _decision(
            state.root, relpath, None, sha_value=content_sha(relpath, content.encode("utf-8")))
    else:
        state.taken.add(relpath)


def _apply_adopt(state: _PullApply, relpath: str, content: str | None) -> None:
    """A path upstream ships that has no lock row: it is written and tracked at the manifest's layer."""
    _write_row(state.root, state.source, relpath, content)
    state.files[relpath] = {"status": "tracked", "layer": state.plan.manifest_layers.get(relpath)}
    state.taken.add(relpath)


def _apply_update(state: _PullApply, relpath: str, content: str | None) -> None:
    """A row that follows upstream now holds the upstream copy: any verdict it carried judged older
    content. A `forked` or `local` row keeps its status and its base."""
    _write_row(state.root, state.source, relpath, content)
    entry = state.files[relpath]
    entry.pop("judged", None)
    entry.pop("absent", None)
    if _entry_status(entry) not in ("forked", "local"):
        state.taken.add(relpath)


# One row per plan action; `noop` has no effect, so it never reaches this table.
_PULL_APPLY = {
    "seed": _apply_seed,
    "retire": _apply_retire,
    "keep-local": _apply_keep_local,
    "merge": _apply_merge,
    None: _apply_adopt,
    "update": _apply_update,
}


def apply_pull_plan(root: Path, lock: dict, plan: PullPlan, source: BaselineSource) -> AppliedPull | None:
    """Apply a planned pull: each row's write and lock mutation, the seed rows it decides last, the
    pin and the profile. None when nothing changed. The planner has already written any conflict
    copy; an unsettled plan lands nothing. The caller reports the result, runs the proofs and keeps
    the journal."""
    if plan.unsettled:
        return None
    state = _PullApply(root=root, source=source, plan=plan, files=lock.setdefault("files", {}),
                       report=AppliedPull([], [], [], [], []), taken=set(), seeds=[])
    for relpath, action, content in plan.rows:
        if action == "noop":
            continue
        _PULL_APPLY[action](state, relpath, content)
        state.report.changed.append(relpath)
    # Seed rows are decided after every write, so a composed settings.json row sees the
    # settings.base.json this same pull delivered.
    for relpath in state.seeds:
        state.files.update(_seed_rows(root, relpath, plan.manifest_layers.get(relpath),
                                      state.files, plan.layers))
    if not state.report.changed:
        return None
    move_pin(lock, source, source.sha, state.taken)
    lock.setdefault("profile", ",".join(plan.layers))
    return state.report


def v2_pull(root: Path, source: BaselineSource, relpaths: list[str], layers: list[str], force: bool) -> int:
    """Apply one row set at one pin, including engine updates. Conflicts stop live writes;
    the proofs and remaining local callers are checked against the complete delivered set."""
    def apply(lock: dict):
        nonlocal plan
        plan = plan_pull(root, source, lock, relpaths, layers, force, write_conflicts=True)
        applied = apply_pull_plan(root, lock, plan, source)
        return NO_CHANGE if applied is None else applied

    plan: PullPlan
    result = mutate_lock(root, apply, source=source)
    written = [] if result is NO_CHANGE else [
        relpath for relpath in result.changed
        if relpath not in result.retired and relpath not in result.kept_local
        and relpath not in result.kept_seeds]
    # A deleted file's importers and runners are proofs of the deletion, so a retired path is proved like a written one.
    gone = [] if result is NO_CHANGE else [relpath for relpath in result.changed if relpath in result.retired]
    if plan.unsettled:
        for relpath, reason, copy_path in plan.unsettled:
            print(f"unsettled: {relpath} ({reason})" + (f" -> {copy_path}" if copy_path else ""))
        print(f"nothing written: {len(plan.unsettled)} row(s) cannot settle; settle each, then pull again to land every row together")
    elif result is NO_CHANGE:
        print("no change")
    else:
        for relpath in result.changed:
            if relpath in result.retired:
                print(f"retired: {relpath}")
            elif relpath in result.kept_local:
                print(f"kept local (modified, removed upstream): {relpath}")
            elif relpath in result.kept_seeds:
                print(f"kept (seed, local row added): {relpath}")
            elif relpath in result.merged:
                print(f"merged: {relpath}")
            else:
                print(f"pulled: {relpath}")
        for relpath in _ignored_untracked(root, written):
            print(f"ignored: {relpath} (add with git add -f)")
    for relpath in dict.fromkeys(plan.unrowed_differs):
        print(f"skipped (local file differs, no lock row): {relpath}")
    if plan.offered:
        print(f"offered: {len(plan.offered)} file(s) — not pulled; `check --json` lists them, `pull <relpath>` adopts one")
    if plan.skipped:
        print(f"profile: {','.join(layers)} — {plan.skipped} row(s) skipped")
    if plan.unsettled:
        return 1
    render_lane_agents(root)
    write_harness_ignore_block(root)
    # A path whose proof is still pending or red is proved again, so a rerun of this pull releases its commit.
    unresolved, earlier = [], []
    if _pull_proof:
        state, rows = _pull_proof.record_state(root)
        if state == _pull_proof.UNREADABLE:
            # The lost rows held only paths a pull wrote, and a path committed since left the journal anyway,
            # so every lock row still uncommitted is proved again: none commits unproven.
            aside = _pull_proof.quarantine(root)
            unresolved = _uncommitted_lock_paths(root)
            print(f"journal: unreadable; kept as {aside}; proving {len(unresolved)} uncommitted lock path(s)")
            rows = {}
        elif state == _pull_proof.VALID:
            unresolved = _pull_proof.unresolved(root, rows)
        earlier = [relpath for relpath in _pull_proof.open_paths(root, rows) if relpath not in written]
    if earlier:
        print(f"journal: an earlier pull left {len(earlier)} path(s) uncommitted with a red or pending proof, "
              f"proved again now: {', '.join(earlier)}")
    proved = _prove_pulled(root, list(dict.fromkeys([*written, *gone, *unresolved])), source.sha)
    hits = local_attr_hits(root, written)
    _report_local_attr_hits(hits)
    return 1 if proved or hits else 0


def _uncommitted_lock_paths(root: Path) -> list[str]:
    """Lock-row paths git reports changed or untracked: every path a pull could have written and not yet
    committed. When git cannot answer, every lock row present on disk."""
    rows = sorted(load_lock(root).get("files") or {})
    try:
        out = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-z", "--untracked-files=all"],
                             capture_output=True, text=True, encoding="utf-8", timeout=60, check=True, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return [relpath for relpath in rows if (root / relpath).exists()]
    dirty = {entry[3:] for entry in out.split("\0") if len(entry) > 3}
    return [relpath for relpath in rows if relpath in dirty]


def _proof_results(paths: list[str], returncode: int, output: str) -> dict[str, str]:
    """Each pulled path's result from the runner's own output: green when the run passed, unbound when no
    proof binds any of them, else red for each path the runner names as blocked (`unstamped <path>: blocked
    by ...`). A red run that names no path marks every path red, since the cause is unknown."""
    if returncode == 0:
        return {relpath: "green" for relpath in paths}
    if "no proof is bound to" in output:
        return {relpath: "unbound" for relpath in paths}
    named = set(re.findall(r"unstamped (.+?): blocked by", output))
    if not named:
        return {relpath: "red" for relpath in paths}
    return {relpath: "red" if relpath in named else "green" for relpath in paths}


def _run_for(runner: Path, root: Path, paths: list[str]) -> subprocess.CompletedProcess:
    """`harness_tests.py --for` over `paths` in one run, each output line printed as it arrives and all of them
    returned in `stdout`. The paths go in an `@file` the runner's parser expands: a command line has a length limit,
    and split runs would run a proof bound to paths in two of them twice. `-u` keeps the runner from holding lines in
    its pipe buffer."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(paths) + "\n")
    command = [sys.executable, "-u", str(runner), "--for", "@" + fh.name]
    lines = []
    try:
        with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors="replace",
                              stdin=subprocess.DEVNULL) as child:
            try:
                for line in child.stdout:
                    lines.append(line)
                    print(line, end="", flush=True)
            except BaseException:
                child.kill()  # an interrupted pull must not leave the run going, nor wait an hour for it
                raise
    finally:
        os.unlink(fh.name)
    return subprocess.CompletedProcess(command, child.returncode, "".join(lines))


def _prove_pulled(root: Path, paths: list[str], pin: str | None = None) -> int:
    """Run the proofs bound to the paths a pull wrote or retired; name each red one and the command that reruns it.
    A retired path is absent, and the runner binds it to the proofs that import or run it. The pulled files stay
    written, and the proof record (`hooks/_pull_proof.py`) keeps each path's result and the baseline `pin` it came
    from, which `check` and the session close read. Returns 1 on any red, else 0."""
    runner = root / ".claude" / "scripts" / "harness_tests.py"
    if not paths or not runner.is_file():
        return 0
    if _pull_proof:
        _pull_proof.write(root, {relpath: "pending" for relpath in paths}, pin)
    print(f"proofs: running for {len(paths)} pulled path(s)", flush=True)
    result = _run_for(runner, root, paths)
    if _pull_proof:
        _pull_proof.write(root, _proof_results(paths, result.returncode, result.stdout), pin)
    if result.returncode == 0:
        print(f"proofs: green for {len(paths)} pulled path(s)")
        return 0
    blocked = [name for chunk in re.findall(r"blocked by ([^\r\n]+)", result.stdout) for name in chunk.split(", ")]
    # The runner's own header per red proof: `FAIL <seconds>s <path>`.
    failed = [re.split(r"[\\/]", path)[-1] for path in re.findall(r"^FAIL \d+(?:\.\d+)?s (.+?)\s*$", result.stdout, re.M)]
    names = ", ".join(sorted(set(blocked + failed))) or "see output above"
    print(f"red proof(s) after pull (exit {result.returncode}): {names}")
    print("rerun: python3 .claude/tools/baseline_sync.py pull (it proves these again and releases their commit)")
    return 1


_ATTR_SCAN_DIRS = (".claude/hooks/", ".claude/tools/", ".claude/scripts/")


class _ModuleBindings(ast.NodeVisitor):
    """Top-level names a module binds, descending through module-level control flow but not into a
    function or class body. `open_ended` when a star import or a module `__getattr__` makes the set
    unknowable, so no absent name can be called absent."""

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.open_ended = False

    def visit_FunctionDef(self, node) -> None:
        self.names.add(node.name)
        if node.name == "__getattr__":
            self.open_ended = True

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node) -> None:
        self.names.add(node.name)

    def visit_Import(self, node) -> None:
        for alias in node.names:
            self.names.add(alias.asname or alias.name.split(".")[0])

    def visit_ImportFrom(self, node) -> None:
        for alias in node.names:
            if alias.name == "*":
                self.open_ended = True
            else:
                self.names.add(alias.asname or alias.name)

    def visit_Name(self, node) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.names.add(node.id)


def _module_bindings(text: str) -> tuple[set[str], bool] | None:
    """`(names, open_ended)` for a module source, or None when it does not parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    visitor = _ModuleBindings()
    visitor.visit(tree)
    return visitor.names, visitor.open_ended


def _implicit_attr(name: str) -> bool:
    """Attributes every module answers without binding them in its source."""
    return name.startswith("__") and name.endswith("__")


def local_attr_hits(root: Path, written: list[str]) -> list[tuple[str, int, str, str]]:
    """`(importer, line, module, name)` for each static `module.name` a local hooks/tools/scripts Python
    file reads and the pulled copy of `module` no longer binds at its top level. A file the pull wrote is
    the new copy, never local code. Reads only; the local file is never rewritten."""
    root = Path(root)
    written_set = {relpath for relpath in written
                   if relpath.startswith(_ATTR_SCAN_DIRS) and relpath.endswith(".py")}
    modules: dict[str, str] = {}
    ambiguous: set[str] = set()
    for relpath in sorted(written_set):
        if not (root / relpath).is_file():
            continue
        stem = Path(relpath).stem
        if stem in modules and modules[stem] != relpath:
            ambiguous.add(stem)
        modules[stem] = relpath
    modules = {stem: rel for stem, rel in modules.items() if stem not in ambiguous}
    definitions: dict[str, set[str]] = {}
    for stem, relpath in modules.items():
        try:
            text = (root / relpath).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        parsed = _module_bindings(text)
        if parsed is None or parsed[1]:
            continue
        definitions[stem] = parsed[0]
    if not definitions:
        return []
    hits: set[tuple[str, int, str, str]] = set()
    for directory in _ATTR_SCAN_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            relpath = path.relative_to(root).as_posix()
            if relpath in written_set:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                continue
            aliases: dict[str, str] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        stem = alias.name.split(".")[0]
                        if stem in definitions:
                            aliases[alias.asname or stem] = stem
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    stem = node.module.split(".")[0]
                    if stem not in definitions:
                        continue
                    for alias in node.names:
                        if alias.name != "*" and alias.name not in definitions[stem] \
                                and not _implicit_attr(alias.name):
                            hits.add((relpath, node.lineno, modules[stem], alias.name))
            # A module alias rebound inside a function (a parameter or a local) may not name the
            # module at its use. A module-level `except: alias = None` fallback does not: the import
            # path keeps the alias bound to the module, and that guard is the common real shape.
            shadowed: set[str] = set()
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    continue
                args = func.args
                for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                    if arg is not None:
                        shadowed.add(arg.arg)
                for inner in ast.walk(func):
                    if isinstance(inner, ast.Name) and isinstance(inner.ctx, (ast.Store, ast.Del)):
                        shadowed.add(inner.id)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
                    continue
                stem = aliases.get(node.value.id)
                if stem is None or node.value.id in shadowed:
                    continue
                if node.attr not in definitions[stem] and not _implicit_attr(node.attr):
                    hits.add((relpath, node.lineno, modules[stem], node.attr))
    return sorted(hits)


def _report_local_attr_hits(hits: list[tuple[str, int, str, str]]) -> None:
    """Name each local read of an attribute the pulled module dropped. The pull stays written: the
    break is in local code, and the next step is the caller's to take."""
    if not hits:
        return
    print(f"local reference(s) to an attribute a pulled module no longer defines ({len(hits)}):")
    for importer, line, module, name in hits:
        print(f"  {importer}:{line} reads {Path(module).stem}.{name}")
    print("the pulled copy stays; fix the local call, or keep your own copy of the module")


def v2_update_lock(root: Path, source: BaselineSource, relpaths: list[str], layers: list[str]) -> int:
    """Move the pin to the baseline's commit, taking the named rows with it. A named row must already
    hold the upstream copy: the move records that this project has adopted that content."""
    _validate_relpaths(relpaths)
    if not relpaths:
        raise UsageError("update-lock needs relpaths: name the rows this move takes; a bare move would "
                         "take every row and hide upstream changes (use `pull`)")
    skipped = 0

    def apply(lock: dict):
        nonlocal skipped
        files = lock.get("files", {})
        subs = lock.get("substitutions", {})
        targets = []
        for relpath in relpaths:
            entry = files.get(relpath)
            if entry is None:
                raise BaselineError(f"not a row: {relpath}")
            if not in_profile(entry, layers):
                skipped += 1
                continue
            targets.append(relpath)
        for relpath in targets:
            upstream = upstream_text(source, relpath, subs)
            if upstream is None:
                raise _missing_error(relpath)
            local = local_text(root, relpath, subs)
            if local is None or local != upstream:
                raise BaselineError(f"update-lock takes only rows equal to upstream: {relpath} — "
                                    f"pull it, or judge its change first")
        if lock.get("synced_commit") == source.sha and not any(
                files[relpath].get("base") for relpath in targets):
            return NO_CHANGE
        move_pin(lock, source, source.sha, set(targets))
        lock.setdefault("profile", ",".join(layers))
        return targets

    result = mutate_lock(root, apply, source=source)
    if result is NO_CHANGE:
        print("no change")
    else:
        for relpath in result:
            print(f"lock updated: {relpath}")
    if skipped:
        print(f"profile: {','.join(layers)} — {skipped} row(s) skipped")
    return 0


def _migrated_layer(manifest_layers: dict[str, str], relpath: str, status: str) -> str | None:
    if relpath in manifest_layers:
        return manifest_layers[relpath]
    return "project" if status == "local" else None


def _migrated_decision(root: Path, relpath: str, verdict: str,
                       current: dict[str, str | None]) -> dict | None:
    sha_value = current[relpath] if relpath in current else _content_sha(root, relpath)
    return _decision(root, relpath, verdict, sha_value=sha_value) if sha_value is not None else None


def _migrate_row(root: Path, source_row: dict, relpath: str,
                 manifest_layers: dict[str, str], current: dict[str, str | None]) -> dict:
    old_status = source_row.get("status", "tracked")
    local_exists = (root / relpath).is_file()
    if old_status == "tracked" and relpath == ".claude/reference/memory_domains.md":
        layer = _migrated_layer(manifest_layers, relpath, "composed")
        row: dict = {"layer": layer}
        row.update({"status": "composed", "inputs": WATCH_COMPOSED_INPUTS[relpath]})
        return row
    if old_status == "watch" and relpath == ".claude/CLAUDE.md":
        layer = _migrated_layer(manifest_layers, relpath, "local")
        row = {"layer": layer}
        row.update({"status": "local", "judged": _migrated_decision(root, relpath, "keep-local", current) if local_exists else None})
        return row
    if old_status == "watch" and relpath in WATCH_COMPOSED_INPUTS:
        inputs = WATCH_COMPOSED_INPUTS[relpath]
        if all((root / item).is_file() for item in inputs):
            final_status = "composed"
            layer = _migrated_layer(manifest_layers, relpath, final_status)
            row = {"layer": layer}
            row.update({"status": "composed", "inputs": inputs})
        else:
            final_status = "forked"
            layer = _migrated_layer(manifest_layers, relpath, final_status)
            row = {"layer": layer}
            row.update({"status": "forked", "base": None, "judged": None})
        return row
    if old_status == "watch":
        if relpath in WATCH_LOCAL_RELPATHS or not local_exists:
            final_status = "local"
            layer = _migrated_layer(manifest_layers, relpath, final_status)
            row = {"layer": layer}
            row.update({"status": "local", "judged": _migrated_decision(root, relpath, "keep-local", current) if local_exists else None})
        else:
            final_status = "forked"
            layer = _migrated_layer(manifest_layers, relpath, final_status)
            row = {"layer": layer}
            row.update({"status": "forked", "base": None, "judged": None})
        return row
    layer = _migrated_layer(manifest_layers, relpath, old_status)
    row = {"layer": layer}
    if old_status == "local":
        row.update({"status": "local", "judged": _migrated_decision(root, relpath, "keep-local", current) if local_exists else None})
        return row
    if old_status == "forked":
        row.update({"status": "forked", "base": None, "judged": None})
        return row
    if old_status == "composed":
        row.update({"status": "composed", "inputs": source_row.get("inputs", [])})
        return row
    row.update({"status": "tracked"})
    return row


_CORE_REGION = re.compile(
    r"<!-- ===== BASELINE:core BEGIN.*?BASELINE:core END ===== -->\n?", re.DOTALL)


def _migrate_core_region(root: Path, layers: list[str]) -> str | None:
    """A schema-1 `CLAUDE.md` carried shared doctrine inline between BASELINE:core markers; schema 2
    carries it in the layer files. Replace the region with their imports; `None` when absent."""
    path = root / ".claude" / "CLAUDE.md"
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except UnicodeDecodeError as exc:
        raise BaselineError(f"CLAUDE.md is not UTF-8 ({exc}); convert it before migrating") from exc
    match = _CORE_REGION.search(text)
    if match is None:
        return None
    imports = "".join(f"@{LAYER_FILE_BY_LAYER[layer]}\n" for layer in FULL_LAYERS if layer in layers)
    _write_lf(path, text[:match.start()] + imports + text[match.end():])
    return f"CLAUDE.md: BASELINE:core region ({match.group(0).count(chr(10))} lines) replaced by imports"


def _base_owned_hook_files(source: BaselineSource, base_text: str, subs: dict) -> set[str]:
    """Hook files base runs: those `base_text` (settings.base.json and the layer overlays) registers, plus manifest hooks a registered
    dispatcher names in its source. A shipped hook base neither registers nor runs is opt-in."""
    registered = set(baseline_compose._HOOK_COMMAND_PATH_PATTERN.findall(base_text))
    dispatcher_text = "\n".join(upstream_text(source, ".claude/hooks/" + name, subs) or "" for name in registered)
    named = {Path(relpath).name for relpath in _manifest_items_v2(source)
             if relpath.startswith(".claude/hooks/")
             and re.search(rf"\b{re.escape(Path(relpath).stem)}\b", dispatcher_text)}
    return registered | named


def _migrate_monolithic_settings(root: Path, source: BaselineSource, lock: dict, files: dict,
                                 layers: list[str]) -> list[str]:
    """A schema-1 `settings.json` is one hand-kept file. Write `settings.project.json` with only what
    the shared input (settings.base.json plus the adopted layers' overlays) does not already provide
    and drop the settings.json row: `pull` delivers the shared input and records both rows through
    `_seed_rows`, and `compose` rebuilds settings.json."""
    composed, base_input, project_input = SETTINGS_RELPATH, *WATCH_COMPOSED_INPUTS[SETTINGS_RELPATH]
    subs = lock.get("substitutions", {})
    full_text = local_text_raw(root, composed)
    base_text = upstream_text(source, base_input, subs)
    if full_text is None or base_text is None:
        return []
    overlay_texts = [text for text in (upstream_text(source, f".claude/settings.{layer}.json", subs)
                                       for layer in layers) if text is not None]
    if (root / project_input).exists():
        status = files.get(composed, {}).get("status")
        if status == "composed":
            return []
        return [f"settings.json: NOT split, {project_input} already exists; settings.json stays {status} for triage"]
    try:
        base = baseline_compose.merge_shared_settings(
            json.loads(base_text), [json.loads(text) for text in overlay_texts])
        full = json.loads(full_text)
    except json.JSONDecodeError as exc:
        raise BaselineError(f"settings split: {composed} or an upstream settings input is unparseable JSON ({exc})") from exc
    project = baseline_compose.derive_project_settings(
        base, full, _base_owned_hook_files(source, "\n".join([base_text, *overlay_texts]), subs))
    _write_lf(root / project_input, json.dumps(project, indent=2, ensure_ascii=False) + "\n")
    files.pop(composed, None)
    adopted = baseline_compose.base_only_entries(base, full)
    return (["settings.json: split into settings.base.json (pulled) + settings.project.json (derived)"]
            + ([f"settings.json: {len(adopted)} entries adopted from settings.base.json:"] if adopted else [])
            + [f"  {line}" for line in adopted])


MIGRATE_REWRITES = (".claude/CLAUDE.md", ".claude/settings.json", ".claude/settings.project.json")


def _refuse_uncommitted(root: Path, relpaths) -> None:
    dirty = [rel for rel in relpaths if (root / rel).exists() and not _git_clean_path(root, rel)]
    if dirty:
        raise BaselineError("uncommitted changes in " + ", ".join(dirty) + ": commit or discard them first")


def v2_migrate(root: Path, source: BaselineSource, layers: list[str], abbreviations: list[str]) -> int:
    current = load_lock(root)
    if current.get("schema") == 2:
        print("no change (already v2)")
        return 0
    _refuse_uncommitted(root, MIGRATE_REWRITES)
    manifest_layers = _manifest_layers_v2(source, root)
    notes: list[str | None] = []

    def apply(lock: dict):
        if lock.get("schema") == 2:
            return NO_CHANGE
        notes.clear()
        files = {}
        current = _content_shas(root, list(lock.get("files", {})))
        for relpath, source_row in lock.get("files", {}).items():
            files[relpath] = _migrate_row(root, source_row, relpath, manifest_layers, current)
        core = ".claude/CLAUDE.core.md"
        # An absent core file stays unrowed so `pull` delivers it as a new path.
        if core not in files and _content_sha(root, core) is not None:
            files[core] = {"status": "tracked", "layer": manifest_layers.get(core)}
        if ".claude/settings.json" in files:
            notes.extend(_migrate_monolithic_settings(root, source, lock, files, layers))
        notes.append(_migrate_core_region(root, layers))
        lock["schema"] = 2
        lock["profile"] = ",".join(layers)
        lock["identity"] = {"abbreviations": list(abbreviations)}
        lock["files"] = files
        return files

    result = mutate_lock(root, apply, allow_v1=True)
    if not abbreviations:
        print("warning: identity.abbreviations defaulted to []")
    if result is NO_CHANGE:
        print("no change (already v2)")
    else:
        print(f"migrated: {len(result)} row(s)")
        for note in filter(None, notes):
            print(note)
    return 0


def v2_paths(lock: dict, status_filter: str | None, verdict_filter: str | None,
              as_json: bool, unshipped: bool = False, root: Path | None = None) -> int:
    """`unshipped` lists the push-judged rows whose current content is the judged content, so a push verdict
    an earlier publish left over stays listed; a verdict on older content is triage's, not publish's. Only a push
    verdict ships, so `unshipped` implies it."""
    if unshipped:
        verdict_filter = verdict_filter or "push"
    current = _content_shas(root, list(lock.get("files", {}))) if unshipped else {}
    if status_filter is not None and status_filter not in V2_STATUSES:
        raise UsageError("unknown status")
    if verdict_filter is not None and verdict_filter not in VERDICTS:
        raise UsageError("unknown verdict")
    paths = []
    for relpath, entry in sorted(lock.get("files", {}).items()):
        if status_filter is not None and entry.get("status") != status_filter:
            continue
        judged = entry.get("judged") or {}
        if verdict_filter is not None and judged.get("verdict") != verdict_filter:
            continue
        deletion = judged.get("deleted") and current.get(relpath) is None
        if unshipped and not deletion and (current.get(relpath) is None or judged.get("sha") != current[relpath]):
            if judged.get("verdict") == "push" and current.get(relpath) is not None:
                print(f"stale verdict: {relpath} changed since it was judged push", file=sys.stderr)
            continue
        paths.append(relpath)
    if as_json:
        print(json.dumps(paths, ensure_ascii=False))
    else:
        for relpath in paths:
            print(relpath)
    return 0


def _composed_rows(lock: dict) -> list[tuple[str, dict]]:
    return [(relpath, entry) for relpath, entry in lock.get("files", {}).items()
            if _entry_status(entry) == "composed"]


def _compose_row_output(root: Path, relpath: str, inputs: list[str]) -> bytes:
    """Dispatch by relpath shape — the same two shapes `WATCH_COMPOSED_INPUTS` enumerates."""
    if relpath.endswith("settings.json"):
        if len(inputs) < 2:
            raise BaselineError(f"compose: {relpath} needs a base and a project input, got {inputs}")
        base_relpath, *overlay_relpaths, project_relpath = inputs
        texts = {}
        for input_relpath in (base_relpath, *overlay_relpaths, project_relpath):
            texts[input_relpath] = local_text_raw(root, input_relpath)
            if texts[input_relpath] is None:
                raise BaselineError(f"compose: missing input {input_relpath} for {relpath}")
        try:
            base = json.loads(texts[base_relpath])
            overlays = [json.loads(texts[input_relpath]) for input_relpath in overlay_relpaths]
            project = json.loads(texts[project_relpath])
        except json.JSONDecodeError as exc:
            raise BaselineError(f"compose: {relpath} input is not valid JSON: {exc}") from exc
        hooks_dir = root / ".claude" / "hooks"
        try:
            merged = baseline_compose.compose_settings(base, project, hooks_dir, overlays)
        except baseline_compose.ComposeError as exc:
            raise BaselineError(f"compose: {relpath}: {exc}") from exc
        return baseline_compose.canonical_json(merged)
    if relpath.endswith("memory_domains.md"):
        base_relpath = next((p for p in inputs if p.endswith(".base.md")), None)
        adaptation_relpath = next((p for p in inputs if p.endswith("adaptation.json")), None)
        if base_relpath is None or adaptation_relpath is None:
            raise BaselineError(f"compose: {relpath} needs a *.base.md and an adaptation.json input, got {inputs}")
        base_text = local_text_raw(root, base_relpath)
        adaptation_text = local_text_raw(root, adaptation_relpath)
        if base_text is None:
            raise BaselineError(f"compose: missing input {base_relpath} for {relpath}")
        if adaptation_text is None:
            raise BaselineError(f"compose: missing input {adaptation_relpath} for {relpath}")
        try:
            adaptation = json.loads(adaptation_text)
        except json.JSONDecodeError as exc:
            raise BaselineError(f"compose: {relpath} input is not valid JSON: {exc}") from exc
        if not isinstance(adaptation.get("memory_domains", []), list):
            raise BaselineError(f"compose: {adaptation_relpath} memory_domains must be a list")
        try:
            rendered = baseline_compose.render_memory_domains(base_text, adaptation.get("memory_domains", []))
        except baseline_compose.ComposeError as exc:
            raise BaselineError(f"compose: {relpath}: {exc}") from exc
        return rendered.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    raise BaselineError(f"compose: no composition rule for {relpath}")


def _drifted_outputs(root: Path, outputs: dict[str, bytes]) -> list[str]:
    drift = []
    for relpath, output in outputs.items():
        local = local_text_raw(root, relpath)
        local_bytes = local.encode("utf-8") if local is not None else None
        if local_bytes != _lf(output):
            drift.append(relpath)
    return sorted(drift)


def v2_compose_template(root: Path, check: bool) -> int:
    """`compose --template`: render every composed output the baseline template ships from its shipped
    inputs, with every layer adopted. The template has no consumer lock, so the rows are
    `WATCH_COMPOSED_INPUTS` itself; an output the template does not ship is skipped."""
    outputs = {}
    for relpath, inputs in WATCH_COMPOSED_INPUTS.items():
        if not (root / relpath).is_file():
            continue
        if relpath.endswith("settings.json"):
            inputs = settings_composed_inputs(root, inputs, list(FULL_LAYERS))
        outputs[relpath] = _compose_row_output(root, relpath, inputs)
    drift = _drifted_outputs(root, outputs)
    if check:
        for relpath in drift:
            print(f"drift: {relpath}")
        if drift:
            return 1
        print("no drift")
        return 0
    for relpath in drift:
        _write_lf(root / relpath, outputs[relpath])
        print(f"composed: {relpath}")
    if not drift:
        print("no change")
    return 0


def v2_compose(root: Path, lock: dict, layers: list[str], check: bool) -> int:
    if not check:
        require_v2_lock(lock)
        require_v2_lock(load_lock(root))
    check_adaptation_contract(root)
    retired = retired_key_lines(root)
    for line in retired:
        print(f"retired: {ADAPTATION_JSON_RELPATH} {line}")
    rows = _composed_rows(lock)
    outputs: dict[str, bytes] = {}
    inputs_by_relpath: dict[str, list[str]] = {}
    for relpath, entry in rows:
        inputs = list(entry.get("inputs") or [])
        if relpath.endswith("settings.json"):
            inputs = settings_composed_inputs(root, inputs, layers)
        inputs_by_relpath[relpath] = inputs
        outputs[relpath] = _compose_row_output(root, relpath, inputs)

    drift = _drifted_outputs(root, outputs)

    if check:
        for relpath in drift:
            print(f"drift: {relpath}")
        if drift or retired:
            return 1
        print("no drift")
        return 0

    for relpath in drift:
        _write_lf(root / relpath, outputs[relpath])

    # A row whose file already equals its composition still records the `inputs` it composed from.
    rows_by_relpath = dict(rows)
    stale_rows = [relpath for relpath in outputs
                  if rows_by_relpath[relpath].get("inputs") != inputs_by_relpath[relpath]]
    stale_rows.sort()

    if not drift and not stale_rows:
        print("no change")
        return 0

    def mutator(current: dict):
        changed = False
        for relpath in stale_rows:
            row = current.get("files", {}).get(relpath)
            if row is None:
                continue
            new_inputs = inputs_by_relpath[relpath]
            if row.get("inputs") != new_inputs:
                row["inputs"] = new_inputs
                changed = True
        return None if changed else NO_CHANGE

    if stale_rows:
        mutate_lock(root, mutator)
    for relpath in sorted(set(drift) | set(stale_rows)):
        print(f"composed: {relpath}")
    return 0


def v2_sub(root: Path, sub_args: list[str], unset_args: list[str] | None = None) -> int:
    """Set substitution pairs on an existing lock.

    `init --sub` only runs at init time, and `init --force` rebuilds every row from the manifest,
    so this is the only route that adds a pair to a populated lock. A pair renames in both
    directions: `reverse_for` maps VALUE to PLACEHOLDER when publishing, `forward_for` maps it back
    when pulling or comparing, so a consumer keeps its own names while the baseline carries generic
    ones.
    """
    unset_args = list(unset_args or [])
    if not sub_args and not unset_args:
        raise UsageError("sub requires at least one --sub PLACEHOLDER=VALUE or --unset PLACEHOLDER")
    pairs = {}
    for item in sub_args:
        if "=" not in item:
            raise UsageError("sub requires PLACEHOLDER=VALUE")
        key, value = item.split("=", 1)
        if not key:
            raise UsageError("sub requires a non-empty PLACEHOLDER")
        pairs[key] = value

    def mutator(lock):
        substitutions = dict(lock.get("substitutions") or {})
        for key in unset_args:
            if key not in substitutions:
                raise BaselineError("no such substitution: %s" % key)
            del substitutions[key]
        substitutions.update(pairs)
        lock["substitutions"] = substitutions
        return None

    mutate_lock(root, mutator)
    for key in sorted(unset_args):
        print("substitution removed: %s" % key)
    for key, value in sorted(pairs.items()):
        print("substitution: %s -> %s" % (key, value))
    return 0


def v2_init(root: Path, baseline_dir: str, repo: str, ref: str,
            substitutions: dict[str, str], layers: list[str], source: BaselineSource,
            force: bool) -> int:
    lock_path = root / LOCK_RELPATH
    if lock_path.exists():
        existing = load_lock(root)
        if existing.get("schema") != 2:
            raise BaselineError("v1 lock is read-only; run migrate first")
        if not force:
            raise BaselineError(f"{LOCK_RELPATH} already exists; use --force")
    manifest_raw = _source_root_bytes(source, MANIFEST_NAME)
    if manifest_raw is None:
        raise BaselineError("baseline manifest is missing")
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BaselineError(f"invalid baseline manifest: {exc}") from exc
    files = {}
    for item in manifest.get("files", []):
        relpath = item.get("path")
        if not isinstance(relpath, str) or not in_profile(item, layers):
            continue
        local = local_text_raw(root, relpath)
        if local is None:
            continue
        upstream = upstream_text(source, relpath, substitutions)
        if item.get("sync") == "seed":
            files.update(_seed_rows(root, relpath, item.get("layer"), files, layers))
        elif upstream is not None:
            files[relpath] = {"status": "tracked", "layer": item.get("layer")}
    lock = {
        "schema": 2,
        "profile": ",".join(layers),
        "substitutions": substitutions,
        "baseline_repo": repo,
        "baseline_ref": ref,
        "synced_commit": source.sha,
        "identity": {"abbreviations": []},
        "files": files,
    }
    with lock_mutex(root):
        if lock_path.exists():
            existing = load_lock(root)
            if existing.get("schema") != 2:
                raise BaselineError("v1 lock is read-only; run migrate first")
            if not force:
                raise BaselineError(f"{LOCK_RELPATH} already exists; use --force")
        save_lock(root, lock)
    print(f"lock written: {len(files)} row(s)")
    render_lane_agents(root)
    write_harness_ignore_block(root)
    return 0


LANE_TABLE_RELPATH = ".claude/guards/tool_profiles.json"
LANE_AGENTS_RELPATH = ".claude/agents"


def _lane_inputs(root: Path):
    """(tool_profiles module, table, MCP registrations) for a root that ships the shape table, else None."""
    table_path = root / LANE_TABLE_RELPATH
    if not table_path.is_file():
        return None
    import tool_profiles
    return tool_profiles, tool_profiles.load_table(str(table_path)), tool_profiles.load_registrations()


def render_lane_agents(root: Path) -> list[str]:
    """Render `.claude/agents/<agentType>.md` from the shape table (`tool_profiles.sync_agents`, the one
    renderer) and record each as a `local` row. A file and its row are written only when they differ."""
    try:
        inputs = _lane_inputs(root)
        if inputs is None:
            return []
        tool_profiles, table, candidates = inputs
        rendered = tool_profiles.render_agents(table, candidates)
        tool_profiles.sync_agents(write=True, table_path=str(root / LANE_TABLE_RELPATH),
                                  agents_dir=str(root / LANE_AGENTS_RELPATH), candidates=candidates)
    except (ValueError, OSError) as exc:
        print(f"warning: lane agents not rendered: {exc}", file=sys.stderr)
        return []
    shas = {f"{LANE_AGENTS_RELPATH}/{name}": sha(text.encode("utf-8")) for name, text in rendered.items()}

    def apply(lock: dict):
        files = lock.setdefault("files", {})
        changed = []
        for relpath, digest in sorted(shas.items()):
            entry = files.get(relpath)
            if entry is not None and (_entry_status(entry) != "local"
                                      or (entry.get("judged") or {}).get("sha") == digest):
                continue
            files[relpath] = {"status": "local", "layer": None,
                              "judged": _decision(root, relpath, "keep-local", sha_value=digest)}
            changed.append(relpath)
        return changed or NO_CHANGE

    result = mutate_lock(root, apply)
    return [] if result is NO_CHANGE else result


HARNESS_BLOCK_OPEN = "# >>> harness >>>"
HARNESS_BLOCK_CLOSE = "# <<< harness <<<"
HARNESS_BLOCK_RE = re.compile(re.escape(HARNESS_BLOCK_OPEN) + r"\n.*?" + re.escape(HARNESS_BLOCK_CLOSE) + r"\n?",
                              re.DOTALL)
GITIGNORE_ENTRIES_RELPATH = ".claude/gitignore.harness"
# (shipped entries, root target, doctor item, required). The search block is optional: a baseline that
# ships no search entries leaves `.searchignore` untouched.
HARNESS_IGNORE_BLOCKS = (
    (GITIGNORE_ENTRIES_RELPATH, ".gitignore", "gitignore-block", True),
    (".claude/searchignore.harness", ".searchignore", "searchignore-block", False),
)
HOOKS_PATH = ".claude/githooks"


def with_harness_block(text: str, entries: str) -> str:
    """`text` with the harness block holding `entries`: replaced in place between its markers, else appended once."""
    entries = entries.replace("\r\n", "\n")
    block = HARNESS_BLOCK_OPEN + "\n" + entries + ("" if entries.endswith("\n") else "\n") + HARNESS_BLOCK_CLOSE + "\n"
    text = text.replace("\r\n", "\n")
    if HARNESS_BLOCK_RE.search(text):
        return HARNESS_BLOCK_RE.sub(lambda _: block, text, count=1)
    return text + ("\n" if text and not text.endswith("\n\n") else "") + block


def write_harness_ignore_block(root: Path) -> bool:
    """Write each shipped ignore-entries file into its root target's harness block; True when one changed."""
    changed = False
    for entries_rel, target, _item, _required in HARNESS_IGNORE_BLOCKS:
        entries = local_text_raw(root, entries_rel)
        if entries is None:
            continue
        current = local_text_raw(root, target) or ""
        updated = with_harness_block(current, entries)
        if updated == current:
            continue
        (root / target).write_bytes(updated.encode("utf-8"))
        print(f"root {target}: harness block written")
        changed = True
    return changed
SEED_TOKEN_RE = re.compile(r"\{\{[A-Z][A-Z0-9_]*\}\}|<[A-Za-z][^<>\n`]*[ :][^<>\n`]*>")
WORKLOG_RE = re.compile(r"`([^`\s]*Worklog\.md)`")
ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|~)")


def _doctor_row(item: str, status: str, detail: str, fix: str = "") -> dict:
    return {"item": item, "status": status, "detail": detail, "fix": fix}


def _doctor_run(root: Path, args: list[str], timeout: int = 120) -> tuple[int, str]:
    try:
        proc = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 2, str(exc)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _slashes(value: str) -> str:
    return value.replace("\\", "/")


def _doctor_substitutions(lock: dict) -> dict:
    missing = []
    checked = 0
    for key, value in sorted((lock.get("substitutions") or {}).items()):
        # A checkout-root pair carries every root for reverse substitution; only the running root
        # (the first, the one forward substitution renders) must exist for a pull to work.
        value = value[0] if isinstance(value, (list, tuple)) and value else value
        if isinstance(value, str) and ABS_PATH_RE.match(value):
            checked += 1
            if not Path(value).expanduser().exists():
                missing.append(f"{key}={value}")
    if missing:
        return _doctor_row("substitutions", "fail", "path does not exist: " + "; ".join(missing),
                           "baseline_sync.py sub --sub <PLACEHOLDER>=<existing path>, or create the directory")
    return _doctor_row("substitutions", "ok", f"{checked} path substitution(s) resolve")


def _doctor_seeds(root: Path, lock: dict) -> dict:
    hits = []
    for relpath, entry in sorted(lock.get("files", {}).items()):
        if _entry_status(entry) != "local" or entry.get("layer") not in FULL_LAYERS:
            continue
        text = local_text_raw(root, relpath)
        found = sorted(set(SEED_TOKEN_RE.findall(text))) if text else []
        if found:
            hits.append(f"{relpath} ({len(found)})")
    if hits:
        return _doctor_row("seeds", "pending", "owner content still unfilled: " + "; ".join(hits),
                           "edit each named seed file, replacing its {{...}} tokens and <placeholder> lines")
    return _doctor_row("seeds", "ok", "no placeholder survives in a seed file")


def _doctor_ignore_blocks(root: Path) -> list[dict]:
    rows = []
    for entries_rel, target, item, required in HARNESS_IGNORE_BLOCKS:
        entries = local_text_raw(root, entries_rel)
        if entries is None:
            rows.append(_doctor_row(item, "fail", f"{entries_rel} is missing",
                                    "python3 .claude/tools/baseline_sync.py pull") if required
                        else _doctor_row(item, "ok", f"{entries_rel} not shipped in this baseline"))
            continue
        text = local_text_raw(root, target) or ""
        if not HARNESS_BLOCK_RE.search(text):
            detail = f"root {target} lacks the {HARNESS_BLOCK_OPEN} ... {HARNESS_BLOCK_CLOSE} block"
        elif with_harness_block(text, entries) != text:
            detail = f"root {target}'s harness block differs from {entries_rel}"
        else:
            rows.append(_doctor_row(item, "ok", f"root {target} carries the current harness block"))
            continue
        rows.append(_doctor_row(item, "fail", detail,
                                "python3 .claude/tools/baseline_sync.py pull (rewrites the block)"))
    return rows


def _doctor_git(root: Path) -> list[dict]:
    hooks_fix = f"git config core.hooksPath {HOOKS_PATH}"
    rc, _ = _doctor_run(root, ["git", "rev-parse", "--git-dir"])
    if rc != 0:
        return [_doctor_row("git-repo", "fail", "not a git repository", "git init"),
                _doctor_row("git-hooks-path", "fail", "no repository", "git init, then " + hooks_fix),
                *_doctor_ignore_blocks(root)]
    rows = [_doctor_row("git-repo", "ok", "repository present")]
    rc, value = _doctor_run(root, ["git", "config", "--get", "core.hooksPath"])
    if not (root / HOOKS_PATH).is_dir():
        rows.append(_doctor_row("git-hooks-path", "ok", f"{HOOKS_PATH} not shipped in this profile"))
    elif rc == 0 and value == HOOKS_PATH:
        rows.append(_doctor_row("git-hooks-path", "ok", f"core.hooksPath = {HOOKS_PATH}"))
    else:
        rows.append(_doctor_row("git-hooks-path", "fail", f"core.hooksPath is {value or 'unset'}", hooks_fix))
    rows += _doctor_ignore_blocks(root)
    return rows


def _doctor_worklog(root: Path, lock: dict) -> dict:
    # /worklog acts on the path its own command names; CLAUDE.md's Worklog Location is the older home.
    sources = (".claude/commands/worklog.md", ".claude/CLAUDE.md")
    match = next(filter(None, (WORKLOG_RE.search(local_text_raw(root, rel) or "") for rel in sources)), None)
    if not match:
        return _doctor_row("worklog", "fail", " and ".join(sources) + " name no Worklog.md path",
                           "name the vault Worklog.md path in .claude/commands/worklog.md")
    named = match.group(1)
    vault = (lock.get("substitutions") or {}).get("{{VAULT_ROOT}}")
    if ABS_PATH_RE.match(named):
        target = Path(named).expanduser()
    elif vault:
        target = Path(vault) / named
    else:
        return _doctor_row("worklog", "fail", f"{named} is vault-relative and the lock has no VAULT_ROOT",
                           "baseline_sync.py sub --sub {{VAULT_ROOT}}=<vault path>")
    if target.is_file():
        return _doctor_row("worklog", "ok", _slashes(str(target)))
    return _doctor_row("worklog", "fail", f"missing: {_slashes(str(target))}",
                       "create it with a '# Worklog' heading, or rerun bootstrap.sh")


def _doctor_script(root: Path, item: str, script: str, args: list[str], ok_detail: str) -> dict:
    path = root / ".claude" / "tools" / script
    if not path.is_file():
        return _doctor_row(item, "ok", f"{script} not shipped in this profile")
    rc, out = _doctor_run(root, [sys.executable, str(path), *args])
    if rc == 0:
        return _doctor_row(item, "ok", ok_detail)
    lines = [line for line in out.splitlines() if line.strip()]
    return _doctor_row(item, "fail", f"exit {rc}: " + " | ".join(lines[:3]),
                       f"python3 .claude/tools/{script} {' '.join(args)}")


def _norm_path(value: str) -> str:
    value = _slashes(value).rstrip("/")
    return re.sub(r"^([A-Za-z]):", lambda m: m.group(1).lower() + ":", value)


def expected_auto_memory_dir(root: Path) -> str:
    """`<main checkout root>/.claude/auto-memory`: the parent of the git common dir, so a linked
    worktree names the one shared store (`commands/workstation_setup.md` Phase 2 step 1)."""
    rc, common = _doctor_run(root, ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"])
    base = Path(common).parent if rc == 0 and common else root
    return _slashes(str(base.resolve())) + "/.claude/auto-memory"


def _doctor_auto_memory(root: Path) -> dict:
    item, expected = "auto-memory-dir", expected_auto_memory_dir(root)
    fix = f'set "autoMemoryDirectory": "{expected}" in .claude/settings.local.json'
    path = root / ".claude" / "settings.local.json"
    if not path.is_file():
        return _doctor_row(item, "fail", "settings.local.json is missing", fix)
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("autoMemoryDirectory")
    except (OSError, ValueError, AttributeError) as exc:
        return _doctor_row(item, "fail", f"settings.local.json is unreadable: {exc}", "repair the JSON by hand")
    if not isinstance(value, str) or _norm_path(value) != _norm_path(expected):
        return _doctor_row(item, "fail", f"autoMemoryDirectory is {value!r}, expected {expected}", fix)
    rc, _ = _doctor_run(root, ["git", "check-ignore", "-q", ".claude/settings.local.json"])
    if rc != 0:
        return _doctor_row(item, "fail", "settings.local.json is not gitignored: it would commit a machine path",
                           "add .claude/settings.local.json to the root .gitignore")
    if not (Path(expected) / "MEMORY.md").is_file():
        return _doctor_row(item, "fail", f"{expected}/MEMORY.md is missing", "pull the auto-memory seed")
    return _doctor_row(item, "ok", expected)


def _doctor_lane_agents(root: Path) -> dict:
    item = "lane-agents"
    fix = ("python3 .claude/tools/tool_profiles.py agents --write, or baseline_sync.py pull "
           "(renders them and records the local rows)")
    try:
        inputs = _lane_inputs(root)
        if inputs is None:
            return _doctor_row(item, "ok", f"{LANE_TABLE_RELPATH} not shipped in this profile")
        tool_profiles, table, candidates = inputs
        names = sorted(tool_profiles.render_agents(table, candidates))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            drift = tool_profiles.sync_agents(check=True, table_path=str(root / LANE_TABLE_RELPATH),
                                              agents_dir=str(root / LANE_AGENTS_RELPATH), candidates=candidates)
    except (ValueError, OSError) as exc:
        return _doctor_row(item, "fail", f"cannot render: {exc}", fix)
    if drift:
        return _doctor_row(item, "fail", "; ".join(err.getvalue().strip().splitlines()[:3]), fix)
    return _doctor_row(item, "ok", f"{len(names)} lane agent file(s) current")


def _doctor_delivered_ignored(root: Path, lock: dict) -> dict:
    delivered = sorted(relpath for relpath, entry in lock["files"].items()
                       if entry.get("status") in ("tracked", "composed") and (root / relpath).is_file())
    hidden = _ignored_untracked(root, delivered)
    if not hidden:
        return _doctor_row("delivered-ignored", "ok", "every delivered file a .gitignore rule matches is tracked")
    return _doctor_row("delivered-ignored", "fail",
                       f"{len(hidden)} delivered file(s) are untracked and ignored, so a commit drops them: "
                       + ", ".join(hidden),
                       "git add -f " + " ".join(hidden))


def doctor_rows(root: Path, lock: dict) -> list[dict]:
    return [_doctor_substitutions(lock), _doctor_seeds(root, lock), *_doctor_git(root),
            _doctor_delivered_ignored(root, lock),
            _doctor_worklog(root, lock),
            _doctor_script(root, "user-scope", "user_scope.py", ["check", "--repo", str(root)],
                           "user_scope.py check is green"),
            _doctor_script(root, "lens-registry", "lens.py", ["index"], "every registered lens resolves"),
            _doctor_auto_memory(root), _doctor_lane_agents(root)]


def cmd_doctor(root: Path, lock: dict, as_json: bool) -> int:
    """What adoption left undone, one row per item. Exit 1 on any `fail`; a `pending` row is owner
    content (seed files to fill in) and does not fail."""
    rows = doctor_rows(root, lock)
    if as_json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(f"[{row['status']}] {row['item']}: {row['detail']}")
            if row["status"] != "ok":
                print(f"        fix: {row['fix']}")
    return 1 if any(row["status"] == "fail" for row in rows) else 0


AUTHOR_WORKTREES_RELPATH = ".claude/.cache/baseline-worktrees"


def cmd_author_start(root: Path) -> int:
    """§5/§7 `author start`: create or reuse this session's baseline author worktree."""
    lock = load_lock(root)
    require_v2_lock(lock)
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if len(session) < 8:
        print("error: CLAUDE_CODE_SESSION_ID is unset or shorter than 8 characters",
              file=sys.stderr)
        return 2
    session8 = session[:8]
    branch = f"author/{session8}"
    worktrees_dir = root / AUTHOR_WORKTREES_RELPATH
    worktree = worktrees_dir / session8
    owner_file = worktrees_dir / f"{session8}.owner"
    if worktree.exists():
        if not owner_file.is_file():
            print(f"error: worktree exists without an owner file: {worktree}", file=sys.stderr)
            return 1
        owner = _lf(owner_file.read_bytes()).decode("utf-8", errors="replace").strip()
        current_branch = _git_text(worktree, ["rev-parse", "--abbrev-ref", "HEAD"])
        if owner != session or current_branch != branch:
            print(f"error: worktree is owned by another session: {worktree}", file=sys.stderr)
            return 1
        print(str(worktree))
        return 0
    lock = load_lock(root)
    cache = (root / CACHE_CLONE).resolve()
    source = ensure_baseline(lock, root, None)
    try:
        pinned = source.sha
    finally:
        source.close()
    worktrees_dir.mkdir(parents=True, exist_ok=True)
    add_worktree(cache, ["-b", branch, str(worktree), pinned])
    _write_lf(owner_file, session + "\n")
    print(str(worktree))
    return 0


def _validate_cli_usage(args) -> list[str] | None:
    if args.op != "never-ship":
        _validate_relpaths(args.relpaths)
    if args.merge:
        raise UsageError("--merge is retired: a bare `pull` 3-way merges the rows both sides changed and lands "
                         "every row together")
    if args.op == "diff" and len(args.relpaths) != 1:
        raise UsageError("diff requires exactly one relpath")
    if args.op in ("classify", "judge", "forget", "gc", "fork", "track", "paths", "triage", "migrate", "ignore"):
        if args.op not in ("gc", "paths", "triage", "migrate") and not args.relpaths:
            raise UsageError(f"{args.op} requires at least one relpath")
    if args.op == "classify" and not args.status:
        raise UsageError("classify requires --status")
    if args.status is not None and args.op == "classify" and args.status not in V2_STATUSES:
        raise UsageError("--status must be tracked, local, forked or composed")
    if args.carry is not None:
        if args.op not in ("judge", "closure"):
            raise UsageError("--carry is only valid with judge or closure")
        for flag, given in (("--verdict", args.verdict), ("--commit", args.commit),
                            ("--borderline", args.borderline), ("--confirm", args.confirm)):
            if given:
                raise UsageError(f"--carry cannot be combined with {flag}")
        parts = args.carry.split("..")
        if len(parts) != 2 or not parts[0] or not parts[1] or parts[1].startswith("."):
            raise UsageError("--carry must be <base>..<head>")
    elif args.op == "judge" and not args.verdict:
        raise UsageError("judge requires --verdict or --carry")
    if args.verdict is not None and args.op == "judge" and args.verdict not in VERDICTS:
        raise UsageError("--verdict must be push, keep-local or fork")
    if args.layer is not None:
        if args.op != "classify":
            raise UsageError("--layer is only valid with classify")
        if args.layer not in FULL_LAYERS:
            raise UsageError("--layer must be pure, coding or godot")
    if args.relayer and (args.op != "classify" or args.layer is None):
        raise UsageError("--relayer is only valid with classify --layer")
    if args.accept_hit and args.op != "judge":
        raise UsageError("--accept-hit is only valid with judge")
    if args.from_relpath is not None:
        if args.op != "classify":
            raise UsageError("--from is only valid with classify")
        _validate_relpath(args.from_relpath)
    if args.inputs is not None:
        if args.op != "classify":
            raise UsageError("--inputs is only valid with classify")
        values = [value for value in args.inputs.split(",") if value]
        _validate_relpaths(values)
        if args.status == "composed" and not values:
            raise UsageError("--inputs is required with --status composed")
        if args.status != "composed" and values:
            raise UsageError("--inputs is only valid with --status composed")
    if args.op == "classify" and args.status == "composed" and not args.inputs:
        raise UsageError("--inputs is required with --status composed")
    if args.batch is not None and (args.batch <= 0 or args.batch > 100000):
        raise UsageError("--batch must be a positive integer")
    if args.status is not None and args.op != "classify" and args.op != "paths":
        raise UsageError("--status is only valid with classify or paths")
    if args.verdict is not None and args.op not in ("judge", "paths"):
        raise UsageError("--verdict is only valid with judge or paths")
    if args.check and args.op != "compose":
        raise UsageError("--check is only valid with compose")
    if args.template and args.op != "compose":
        raise UsageError("--template is only valid with compose")
    if args.layers is not None:
        resolve_layers_v2({}, args.layers)
    if args.op == "paths":
        if args.status is not None and args.status not in V2_STATUSES:
            raise UsageError("unknown status")
        if args.verdict is not None and args.verdict not in VERDICTS:
            raise UsageError("unknown verdict")
        if args.unshipped and args.verdict not in (None, "push"):
            raise UsageError("--unshipped lists push-judged rows only; drop --verdict or pass --verdict push")
    if args.op == "migrate" and args.relpaths:
        raise UsageError("migrate takes no relpaths")
    return [value for value in (args.inputs.split(",") if args.inputs else []) if value]

def _force_lf_stream(stream) -> None:
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")


def v2_upgrade(project: str, baseline_dir: str | None, layers_arg: str | None,
               abbreviations: list[str]) -> int:
    """Bring a schema-1 consumer to schema 2 in one run from a baseline checkout's engine: migrate,
    pull (a manifest `sync: offer` path, such as another project's memory, stays offered), compose,
    then report `check --strict`.
    Rows that need a verdict are reported, never forced; `/sync_baseline` triage clears them."""
    root = Path(project).resolve()
    if not (root / ".claude").is_dir():
        raise UsageError(f"--project has no .claude/ directory: {root}")
    lock = load_lock(root)
    if lock.get("schema") == 2:
        raise BaselineError("already schema 2: use /sync_baseline")
    _refuse_uncommitted(root, MIGRATE_REWRITES + (LOCK_RELPATH,))
    # compose enforces the adaptation contract after migrate and pull have written; a file the
    # project already has must pass it before the first write, or a failure strands the upgrade.
    check_adaptation_contract(root, missing_ok=True)
    layers = resolve_layers_v2({}, layers_arg)
    source = ensure_baseline(lock, root, baseline_dir)
    try:
        v2_migrate(root, source, layers, abbreviations)
        v2_pull(root, source, [], layers, force=False)
        v2_compose(root, load_lock(root), layers, check=False)
        return v2_check(root, load_lock(root), source, as_json=False, layers=layers, strict=True)
    finally:
        source.close()


def build_parser():
    """The shared relpaths-plus-flags grammar every op but `publish`/`author start` uses."""
    ap = cli_usage.ShapeParser()
    ap.accepts, ap.example = ROOT_ACCEPTS, ROOT_EXAMPLE
    ap.add_argument("op", choices=list(OPS))
    ap.add_argument("relpaths", nargs="*")
    ap.add_argument("--baseline-dir")
    ap.add_argument("--layers", metavar="PURE,CODING,GODOT")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--template", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--merge", action="store_true", help=argparse.SUPPRESS)  # retired; refused in _validate_cli_usage
    ap.add_argument("--status")
    ap.add_argument("--from", dest="from_relpath")
    ap.add_argument("--layer")
    ap.add_argument("--relayer", action="store_true")
    ap.add_argument("--accept-hit", action="append", default=[])
    ap.add_argument("--inputs")
    ap.add_argument("--verdict")
    ap.add_argument("--borderline", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--unshipped", action="store_true")
    ap.add_argument("--commit")
    ap.add_argument("--carry", metavar="BASE..HEAD")
    ap.add_argument("--run-proofs", action="store_true",
                    help="judge push: run proof rows in the shipped set here even when the baseline's CI runs them")
    ap.add_argument("--repo")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--sub", action="append", default=[], metavar="PLACEHOLDER=VALUE")
    ap.add_argument("--unset", action="append", default=[], metavar="PLACEHOLDER")
    ap.add_argument("--abbrev", action="append", default=[])
    ap.add_argument("--project")
    return ap


def main(argv=None) -> int:
    _force_lf_stream(sys.stdout)
    _force_lf_stream(sys.stderr)
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    # `publish` and `author start` take their own flag shapes (not this module's
    # relpaths-plus-flags grammar), and `materialize` is retired -- all three are
    # intercepted before the shared ArgumentParser below, so the merge here stays small.
    if raw_argv[:1] == ["publish"]:
        import baseline_publish
        rest = raw_argv[1:]
        if "--root" not in rest:
            # every other op resolves its root by walking up from cwd (`project_root()`);
            # `baseline_publish.main`'s own `--root` defaults to a bare ".", so this keeps
            # `publish` consistent when invoked from a subdirectory.
            rest = ["--root", str(project_root())] + rest
        return baseline_publish.main(rest)
    if raw_argv[:1] == ["author"]:
        if raw_argv[1:2] != ["start"]:
            print("error: author requires a subcommand: start", file=sys.stderr)
            return 2
        try:
            return cmd_author_start(project_root())
        except BaselineError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if raw_argv[:1] and raw_argv[0] in RETIRED_OPS:
        print(f"error: {raw_argv[0]} is retired; {RETIRED_OPS[raw_argv[0]]}", file=sys.stderr)
        return 2
    if ({"--help", "-h"} & set(raw_argv)) and any(tok in OPS for tok in raw_argv):
        if next(tok for tok in raw_argv if tok in OPS) == "judge":
            sys.stdout.write(JUDGE_HELP)
            return 0
    ap = build_parser()
    op = None
    try:
        args = ap.parse_intermixed_args(argv)
        op = args.op
        inputs = _validate_cli_usage(args)
        if args.op == "upgrade":
            if not args.project or args.relpaths:
                raise UsageError("upgrade takes --project <path> and no relpaths")
            return v2_upgrade(args.project, args.baseline_dir, args.layers, args.abbrev)
        root = project_root()
        if args.op == "compose" and args.template:
            return v2_compose_template(root, args.check)
        if args.op == "doctor":
            return cmd_doctor(root, load_lock(root), args.json)
        if args.op == "init":
            if (root / LOCK_RELPATH).exists():
                require_v2_lock(load_lock(root))
            if not args.baseline_dir or not args.repo or not args.sub:
                raise UsageError("init requires --baseline-dir, --repo and at least one --sub")
            try:
                substitutions = {}
                for item in args.sub:
                    if "=" not in item:
                        raise UsageError("init --sub requires PLACEHOLDER=VALUE")
                    key, value = item.split("=", 1)
                    substitutions[key] = value
            except ValueError as exc:
                raise UsageError("init --sub requires PLACEHOLDER=VALUE") from exc
            layers = resolve_layers_v2({}, args.layers)
            init_lock = {
                "baseline_repo": args.repo,
                "baseline_ref": args.ref,
            }
            source = ensure_baseline(init_lock, root, args.baseline_dir)
            try:
                return v2_init(root, args.baseline_dir, args.repo, args.ref,
                               substitutions, layers, source, args.force)
            finally:
                source.close()

        lock = load_lock(root)
        writes = args.op in {
            "pull", "update-lock", "classify", "judge", "forget", "fork", "track", "ignore",
        } or (args.op == "gc" and args.apply) or (
            args.op == "compose" and not args.check
        ) or (args.op == "sub" and bool(args.sub or args.unset))
        if writes:
            require_v2_lock(lock)
        layers = resolve_layers_v2(lock, args.layers)
        if args.op == "paths":
            return v2_paths(lock, args.status, args.verdict, args.json, args.unshipped, root)
        if args.op == "closure":
            if not args.relpaths:
                raise UsageError("closure needs the rows to publish")
            return v2_closure(root, args.relpaths, args.carry, args.baseline_dir)
        if args.op == "gc":
            return v2_gc(root, args.apply)
        if args.op == "forget":
            return v2_forget(root, args.relpaths, args.force, args.baseline_dir, layers)
        if args.op == "classify":
            return v2_classify(root, args.relpaths, args.status, args.from_relpath, inputs,
                                args.force, args.baseline_dir, args.layer, args.relayer)
        if args.op == "ignore":
            return v2_classify(root, args.relpaths, "local", None, None, args.force, args.baseline_dir)
        if args.op == "judge" and args.carry:
            return v2_carry(root, args.relpaths, args.carry, args.baseline_dir, args.accept_hit, args.run_proofs)
        if args.op == "judge":
            return v2_judge(root, args.relpaths, args.verdict, args.borderline, args.confirm, args.force,
                            args.commit, args.baseline_dir, args.accept_hit, args.run_proofs)
        if args.op == "sub":
            return v2_sub(root, args.sub, args.unset)
        if args.op == "candidates":
            cmd_candidates(root, lock, layers, args.baseline_dir)
            return 0
        if args.op == "compose":
            return v2_compose(root, lock, layers, args.check)

        source = None
        try:
            source = ensure_baseline(lock, root, args.baseline_dir)
            # An old lock migrates before any reader sees it: its legacy `hash` rows derive their
            # `base`, or record `base: null` (state `base-unknown`) when none can be derived.
            migrate_lock(lock, source, root)
            if args.op == "check":
                return v2_check(root, lock, source, args.json, layers, args.strict)
            if args.op == "diff":
                entry = lock.get("files", {}).get(args.relpaths[0])
                if entry is not None and not in_profile(entry, layers, legacy_v1=lock.get("schema") != 2):
                    print(f"skip (outside profile): {args.relpaths[0]}")
                    return 1
                cmd_diff(root, lock, source, args.relpaths[0], layers)
                return 0
            if args.op == "pull":
                return v2_pull(root, source, args.relpaths, layers, args.force)
            if args.op == "never-ship":
                return v2_never_ship(root, args.relpaths, source)
            if args.op == "migrate":
                return v2_migrate(root, source, resolve_layers_v2({}, args.layers), args.abbrev)
            if args.op == "triage":
                return v2_triage(root, lock, source, args.batch, args.json, args.baseline_dir)
            if args.op == "fork":
                return v2_fork(root, args.relpaths, source)
            if args.op == "track":
                return v2_track(root, args.relpaths, source)
            if args.op == "update-lock":
                return v2_update_lock(root, source, args.relpaths, layers)
            raise UsageError(f"unsupported operation: {args.op}")
        finally:
            if source is not None:
                source.close()
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if op == "judge":
            sys.stderr.write(cli_usage.refusal(JUDGE_ACCEPTS, JUDGE_EXAMPLE))
        return 2
    except BaselineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
