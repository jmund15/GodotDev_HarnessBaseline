"""
Library (not a hook): the one git subprocess the floor hooks and the tools that import it use. Stdlib only, below shell parsing and policy; nothing here decides anything.

    run(args, *, cwd=None, env=None, input=None, timeout=30, prefix=(), optional_locks=True, creationflags=0) -> GitResult
    soft_text(call, **run_kwargs) -> str | None    stdout when git exits 0, else None
    local_env_vars(env=None) -> tuple | None       git's repository-local variable names, asked once per git binary
    deadline(seconds) -> Clock                    context: every `run` inside ends by then; `.spent` says one was cut
    remaining(default) -> float                    seconds left on the active deadline, else `default`
    git_environ(overlay) -> dict | None            os.environ with the overlay applied
    GitResult.text / .err_text / .check(args)      decoded streams; raise-on-nonzero

`timeout=30` bounds a call whose work is fixed by the answer it returns (a status, a rev, one file's diff);
a call whose work scales with the repository — `worktree add`/`remove`, `submodule update`, `clone`, `fetch`,
`checkout` of a tree, `gc` — passes `timeout=None`, because no fixed cap fits a cost that grows with the repo
(measured on a 14.7k-file repo: `worktree add` 8.7 s, `submodule update --init` 7.8 s on a quiet machine).
A hook that must answer inside its own budget keeps an explicit cap. An uncapped call still ends on a stall: its
git, and every git it starts, gets `GIT_HTTP_LOW_SPEED_LIMIT=1` and `GIT_HTTP_LOW_SPEED_TIME=STALL_SECONDS` (a
value in `env` wins), so an HTTP transfer that receives nothing for that long exits nonzero instead of hanging,
and a caller that retries a dropped connection retries it. A slow transfer that still moves is never cut. SSH
remotes are outside this bound.

`GitResult` holds bytes, so a blob is never altered by a text pipe; `.text` and `.err_text` decode them as
UTF-8 with `"replace"` and strip nothing, and `.check(args)` returns the result or raises the `CalledProcessError`
a must-succeed call raises. A launch failure raises the native
`OSError` and a timeout the native `subprocess.TimeoutExpired`; a nonzero exit is a result, not an exception.
`env` is an overlay: a `None` value unsets that variable, and an empty overlay inherits the caller's
environment unchanged. `prefix` sits between `git` and `args` in the order given; `optional_locks=False`
puts `--no-optional-locks` first, so a read-only `status` never leaves an index lock behind a killed git.
`creationflags` is passed through to `subprocess.run` for a console-less launcher that must not flash a
console window; it is 0 elsewhere.

On Windows, the `git` PATH finds first may be Git for Windows' launcher (`cmd\\git.exe`, `bin\\git.exe`; a pwsh
runner's PATH holds only `cmd`), which prepends `mingw64\\bin`, `usr\\bin` and `$HOME\\bin` to PATH, sets MSYSTEM
and spawns `mingw64\\bin\\git.exe`: one more process per call, 1.8-2.8x a direct spawn. Every call, read or write,
spawns that binary itself with that environment, so git and every program it starts (a hook, filter, alias or
credential helper) sees what it would through the launcher (`tests/test_git_run.py` compares a hook's view live).
"""
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(frozen=True)
class GitResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def text(self):
        return self.stdout.decode("utf-8", "replace")

    @property
    def err_text(self):
        return self.stderr.decode("utf-8", "replace")

    def check(self, args):
        """`self` when git exited 0; otherwise the CalledProcessError a must-succeed call raises."""
        if self.returncode:
            raise subprocess.CalledProcessError(self.returncode, ["git", *args], self.stdout, self.stderr)
        return self


def git_environ(overlay):
    """os.environ with `overlay` applied (a None value unsets), or None when `overlay` is empty."""
    if not overlay:
        return None
    env = dict(os.environ)
    for key, value in overlay.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


class Clock:
    """One decision's time budget. `spent` turns True when a git call ran out of it, so a caller that treats a
    failed read as an answer can still tell that its answer was cut short."""

    def __init__(self, seconds):
        self.ends = time.monotonic() + seconds
        self.spent = False

    def left(self):
        return self.ends - time.monotonic()


_clock = None
# A healthy fetch's longest silent phase is the server's object counting, and GitHub streams progress through
# it; two minutes with no byte is a dead connection, and the retry costs one more fetch.
STALL_SECONDS = 120


@contextmanager
def deadline(seconds):
    """Inside the block, every `run` ends by `seconds` from entry: its timeout shrinks to the time left, and a call
    started with none left times out at once. Nested blocks keep the outer, earlier deadline."""
    global _clock
    outer = _clock
    clock = Clock(seconds)
    if outer is not None and outer.ends < clock.ends:
        clock = outer
    _clock = clock
    try:
        yield clock
    finally:
        _clock = outer


def remaining(default):
    """Seconds left on the active deadline, capped at `default`; `default` when no deadline is active."""
    return default if _clock is None else max(0.0, min(default, _clock.left()))


_WINDOWS = os.name == "nt"
_launchers = {}


def _launcher_root(path_value):
    """The Git for Windows install whose launcher is the `git` `path_value` finds first, else None."""
    if path_value not in _launchers:
        found, root = shutil.which("git", path=path_value), None
        if found and os.path.basename(os.path.dirname(found)).lower() in ("cmd", "bin"):
            root = os.path.dirname(os.path.dirname(found))
            if not os.path.isfile(os.path.join(root, "mingw64", "bin", "git.exe")):
                root = None
        _launchers[path_value] = root
    return _launchers[path_value]


def _launcher_env(env, root):
    """`env` as the launcher hands it to `mingw64\\bin\\git.exe`."""
    env = dict(env)
    home = env.get("HOME")
    if not home:
        drive_home = env.get("HOMEDRIVE", "") + env.get("HOMEPATH", "")
        home = drive_home if drive_home and os.path.isdir(drive_home) else env.get("USERPROFILE")
    front = [os.path.join(root, "mingw64", "bin"), os.path.join(root, "usr", "bin")]
    env["PATH"] = os.pathsep.join(front + ([os.path.join(home, "bin")] if home else []) + [env.get("PATH", "")])
    env["MSYSTEM"] = "MINGW64"
    return env


def run(args, *, cwd=None, env=None, input=None, timeout=30, prefix=(), optional_locks=True, creationflags=0):
    argv = ["git"] + ([] if optional_locks else ["--no-optional-locks"]) + list(prefix) + list(args)
    if timeout is None:
        env = {"GIT_HTTP_LOW_SPEED_LIMIT": "1", "GIT_HTTP_LOW_SPEED_TIME": str(STALL_SECONDS), **(env or {})}
    executable, child_env = None, git_environ(env)
    root = _launcher_root(os.environ.get("PATH", "")) if _WINDOWS else None
    if root:
        executable = os.path.join(root, "mingw64", "bin", "git.exe")
        child_env = _launcher_env(os.environ if child_env is None else child_env, root)
    clock, clamped = _clock, False
    if clock is not None and clock.left() < (timeout or float("inf")):
        timeout, clamped = clock.left(), True
        if timeout <= 0:
            clock.spent = True
            raise subprocess.TimeoutExpired(argv, 0)
    try:
        done = subprocess.run(argv, executable=executable, cwd=cwd, input=input, capture_output=True,
                              stdin=None if input is not None else subprocess.DEVNULL,
                              timeout=timeout, env=child_env, creationflags=creationflags)
    except subprocess.TimeoutExpired:
        if clamped:
            clock.spent = True
        raise
    return GitResult(done.returncode, done.stdout or b"", done.stderr or b"")


def root_relative(prefix, names):
    """{name: name below `prefix`} for each toplevel-relative `names` entry inside the harness root, which may sit
    below the toplevel; `prefix` is that root's `git rev-parse --show-prefix`, fetched through the caller's own git
    seam. For output `--relative` leaves alone: a merge's combined diff (`--cc`, `--diff-merges=dense-combined`)
    names toplevel paths whatever the flag."""
    return {name: name[len(prefix):] for name in names if name.startswith(prefix)}


LOCAL_ENV_KEY = "HARNESS_GIT_LOCAL_ENV"
_local_env_names = {}  # {git binary fingerprint: its repository-local variable names}


def _git_binary():
    """The executable `run` spawns: the launcher's `mingw64` git, else the `git` PATH finds; None when none exists."""
    path_value = os.environ.get("PATH", "")
    root = _launcher_root(path_value) if _WINDOWS else None
    return os.path.join(root, "mingw64", "bin", "git.exe") if root else shutil.which("git", path=path_value)


def _git_fingerprint():
    """Which git this is, from its file alone (no spawn): path, size and mtime. An upgrade or another git on PATH
    changes it. None when no git binary is found."""
    exe = _git_binary()
    try:
        info = os.stat(exe) if exe else None
    except OSError:
        info = None
    return None if info is None else "%s|%d|%d" % (os.path.normcase(os.path.abspath(exe)), info.st_size,
                                                    info.st_mtime_ns)


def local_env_vars(env=None):
    """The names of the variables git reads as a repository's own (`git rev-parse --local-env-vars`), or None when
    git cannot answer; a None is never kept. The list belongs to the installed git, so one ask serves every
    repository and every call of the process while the binary is unchanged, and the answer is exported in
    `LOCAL_ENV_KEY` (the fingerprint and the names), so a child process of this one reads it without a spawn.
    `env` is the overlay for the one ask."""
    fingerprint = _git_fingerprint()
    if fingerprint is not None:
        if fingerprint in _local_env_names:
            return _local_env_names[fingerprint]
        try:
            held = json.loads(os.environ.get(LOCAL_ENV_KEY) or "")
        except ValueError:
            held = None
        if (isinstance(held, list) and len(held) == 2 and held[0] == fingerprint and isinstance(held[1], list)
                and held[1] and all(isinstance(n, str) and n for n in held[1])):
            _local_env_names[fingerprint] = tuple(held[1])
            return _local_env_names[fingerprint]
    text = soft_text(["rev-parse", "--local-env-vars"], timeout=None, env=env)
    names = tuple(line.strip() for line in (text or "").splitlines() if line.strip())
    if not names:
        return None
    if fingerprint is not None:
        _local_env_names[fingerprint] = names
        os.environ[LOCAL_ENV_KEY] = json.dumps([fingerprint, list(names)])
    return names


def submodules(root, timeout=15):
    """[(prefix, sha, path)] for each submodule of the checkout at `root`, nested ones too, as `git submodule status` prints
    them: '-' not checked out, '+' on another commit than the recorded one, 'U' in conflict, ' ' on it. Raises when git
    cannot answer. That command is a shell script that starts about thirty programs, 13 to 23 s on a busy Windows machine
    even in a repository with no submodule; this asks git twice, and not at all without a `.gitmodules`."""
    root = str(root)
    try:
        with open(os.path.join(root, ".gitmodules"), encoding="utf-8") as f:
            paths = [m.strip('"') for m in re.findall(r"^\s*path\s*=\s*(.+?)\s*$", f.read(), re.M)]
    except FileNotFoundError:
        return []
    listed = run(["ls-files", "-s", "-z", "--", *paths], cwd=root, timeout=timeout, optional_locks=False)
    if listed.returncode:
        raise OSError(listed.err_text)
    found = {}
    for entry in filter(None, listed.text.split("\0")):
        meta, path = entry.split("\t", 1)
        mode, sha, stage = meta.split()
        if mode == "160000":
            found.setdefault(path, (sha, stage))
    out = []
    for path, (sha, stage) in found.items():
        sub = os.path.join(root, path)
        if stage != "0":
            out.append(("U", sha, path))
        elif not os.path.exists(os.path.join(sub, ".git")):
            out.append(("-", sha, path))
        else:
            head = run(["rev-parse", "HEAD"], cwd=sub, timeout=timeout)
            if head.returncode:
                raise OSError(head.err_text)
            now = head.text.strip()
            out.append((" " if now == sha else "+", now, path))
            out += [(prefix, at, path + "/" + name) for prefix, at, name in submodules(sub, timeout)]
    return out


def soft_text(call, **run_kwargs):
    """Decoded stdout of a `GitResult`, or of `run(call, **run_kwargs)` when `call` is an argv; None for a
    nonzero exit, a missing git or a timeout. An empty success is "", never None."""
    try:
        res = call if isinstance(call, GitResult) else run(call, **run_kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.text if res.returncode == 0 else None
