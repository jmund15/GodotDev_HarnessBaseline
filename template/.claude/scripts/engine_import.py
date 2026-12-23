"""Import a checkout's assets before the engine or a test run opens it, when its import cache lags its files.

usage: python3 .claude/scripts/engine_import.py <checkout> [--log <file>]

`.godot/` is gitignored, so a new worktree has no imported assets and a merge leaves the new ones out: resource loads
then fail, tests go red for no fault of the code, and each failed load costs seconds. `godot_bin.sh` and
`run_test_suite.ps1` run this first, so no launch has to remember it.

The stamp in `.godot/imported/` holds a key of what the import read: the project file, the csproj engine pin, every
`.import` file and its source, uncommitted edits included. A checkout with that key imports nothing. The stamp goes
with the cache folder, so a deleted cache is never read as current.

Prints IMPORT=CURRENT | IMPORT=RAN ms=<n> | IMPORT=SKIPPED reason=<text>, or, with exit 1, IMPORT=BUSY reason=<text>
(another import of the checkout outlasted the wait) | IMPORT=FAILED reason=<text>.
"""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "hooks")]
import _file_lock  # noqa: E402
from _msys import tool as msys_tool  # noqa: E402
from cli_usage import usage  # noqa: E402

STAMP = ".godot/imported/harness_import.key"
LOCK_WAIT_S = 600


def _git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise OSError("git %s: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()))
    return [part for part in done.stdout.decode("utf-8", "surrogateescape").split("\0") if part]


def _blob(path):
    """The id git would give the file's content, so committing an imported asset leaves the key as it was."""
    data = path.read_bytes()
    if path.suffix == ".import":
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def import_key(repo):
    """The digest of every file an import reads, by content id: from the index, or from disk where git sees a change."""
    rows = {}
    for entry in _git(repo, "ls-files", "-s", "-z"):
        facts, path = entry.split("\t", 1)
        rows[path] = facts.split()[1]
    dirty = set(_git(repo, "ls-files", "-m", "-o", "--exclude-standard", "-z"))
    names = set(rows) | dirty
    kinds = {os.path.splitext(path[:-len(".import")])[1].lower() for path in names if path.endswith(".import")}

    def read_by_import(path):
        return (path.endswith(".import") or path + ".import" in names or path == "project.godot"
                or ("/" not in path and path.endswith(".csproj"))
                or (path in dirty and os.path.splitext(path)[1].lower() in kinds))  # a new asset with no .import yet

    digest = hashlib.sha1()
    for path in sorted(filter(read_by_import, names)):
        mark = rows.get(path, "")
        if path in dirty:
            try:
                mark = _blob(Path(repo) / path)
            except OSError:
                continue  # deleted: the same key as once its deletion is committed
        digest.update(("%s\0%s\n" % (path, mark)).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def _stamped(repo):
    try:
        return (Path(repo) / STAMP).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def run_engine(repo, log):
    """One headless import through the engine wrapper; its exit code."""
    command = [msys_tool("bash"), str(ROOT / "scripts" / "godot_bin.sh"), "--headless", "--path", str(repo), "--import", "--quit"]
    with open(log, "wb") if log else open(os.devnull, "wb") as out:
        return subprocess.run(command, cwd=str(repo), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode


def ensure(repo, log=None, engine=run_engine, wait_s=LOCK_WAIT_S):
    """The outcome line. One import per checkout at a time: a second caller waits, then reads the first one's stamp."""
    repo = Path(repo).resolve()
    if not (repo / "project.godot").is_file():
        return "IMPORT=SKIPPED reason=no project.godot"
    try:
        if _stamped(repo) == import_key(repo):
            return "IMPORT=CURRENT"
        (repo / ".godot").mkdir(exist_ok=True)
        lock = _file_lock.acquire(str(repo / ".godot" / "harness_import.lock"), wait_s, "importing pid %d" % os.getpid())
        if lock is None:
            return "IMPORT=BUSY reason=another import of this checkout still runs after %g s" % wait_s
        try:
            if _stamped(repo) == import_key(repo):
                return "IMPORT=CURRENT"
            began = time.monotonic()
            code = engine(repo, log)
            if code or not (repo / ".godot" / "imported").is_dir():
                return "IMPORT=FAILED reason=the engine import exited %s and %s" % (
                    code, "left no cache" if not (repo / ".godot" / "imported").is_dir() else "its cache may be partial")
            # Read again: the import writes an .import file beside each new asset.
            (repo / STAMP).write_bytes(import_key(repo).encode())
            return "IMPORT=RAN ms=%d" % ((time.monotonic() - began) * 1000)
        finally:
            _file_lock.release(lock)
    except OSError as error:
        return "IMPORT=FAILED reason=%s" % error


def main():
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("checkout")
    parser.add_argument("--log", help="where the engine's output goes")
    args = parser.parse_args()
    line = ensure(args.checkout, args.log)
    print(line, flush=True)
    return 1 if line.startswith(("IMPORT=FAILED", "IMPORT=BUSY")) else 0


if __name__ == "__main__":
    sys.exit(main())
