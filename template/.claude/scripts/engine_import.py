"""Import a checkout before the engine or a test run opens it, when its import cache lags its files.

usage: python3 .claude/scripts/engine_import.py <checkout> --timeout <s> --wait <s> [--require-import] [--force]
           [--code-current] [--no-build] [--ignore-editor] [--log <file>]
       python3 .claude/scripts/engine_import.py <checkout> --check

`.godot/` is gitignored and keyed to the tree it was made from, so a new worktree has none and a merge or a rename
leaves it behind: resource loads then fail, tests go red for no fault of the code, and a failed load can end the
process. This is the one owner of the import; every harness launcher calls it or `--check`s it.

A stale checkout with a csproj is built first (an import registers C# classes from the built assembly), then
imported; --timeout bounds the two together and --wait the wait for another caller's import of the same checkout.
The stamp in `.godot/imported/` holds a key of what an import reads, in the checkout and its initialized submodules:
asset files and their `.import` files, `project.godot` without its autoloads, root csproj files and `.uid` files by
content; a resource or scene by path and header line; a script by the global class it declares, or by having no `.uid`
yet, which the engine writes. The stamp goes with the cache folder.

--code-current is for a caller that starts the engine itself: a C# file newer than the built assembly is built too, or
the game runs the old code. A test run leaves it out, because `dotnet test` builds.

Prints one line: IMPORT=CURRENT | RAN ms=<n> | NO_PROJECT | LIVE_EDITOR (stale, and an editor owns the cache) |
NOT_BUILT (--no-build and no assembly) | BUSY | TIMEOUT | BUILD_FAILED | FAILED [exit=<engine code>] reason=<text> |
STALE (--check, which writes nothing: the import or the assembly lags). Exit 1 on BUSY, TIMEOUT, BUILD_FAILED, FAILED and STALE; --require-import
also exits 1 on every answer but CURRENT and RAN, for a caller about to launch.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "hooks"), str(ROOT / "scripts")]
import _file_lock  # noqa: E402
from _bounded_run import ProcessTree  # noqa: E402
from cli_usage import usage  # noqa: E402
import editor_live_build_guard  # noqa: E402
import engine_userdata  # noqa: E402

STAMP = ".godot/imported/harness_import.key"
LOG = ".godot/harness_import.log"
BUILT = ".godot/harness_build.stamp"
CLASS_CACHE = ".godot/global_script_class_cache.cfg"
ASSEMBLIES = ".godot/mono/temp/bin/Debug"
IMPORTED = ("IMPORT=CURRENT", "IMPORT=RAN")
NOT_OURS_TO_IMPORT = ("IMPORT=NO_PROJECT", "IMPORT=LIVE_EDITOR", "IMPORT=NOT_BUILT")
_AUTOLOADS = re.compile(rb"(?ms)^\[autoload\].*?(?=^\[|\Z)")
_CLASS_NAME = re.compile(rb"^[ \t]*(?:@\w+[ \t]+)*class_name\b[^\r\n]*", re.M)
_DECLARATION = re.compile(r"^[ \t]*((?:\[.*\]\s*)+)((?:(?:public|internal|private|protected|abstract|sealed|static|"
                          r"partial|new|file)\s+)*class\s+(\w+)[^{;]*)", re.M)


def _git(repo, *args, ok=(0,)):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, stdin=subprocess.DEVNULL)
    if done.returncode not in ok:
        raise OSError("git %s: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()))
    return [part for part in done.stdout.decode("utf-8", "surrogateescape").split("\0") if part]


def _listing(repo, pool, prefix=""):
    """(rows, dirty, scripts) of the checkout and each initialized submodule, paths from the checkout: the index id of
    every tracked file, the files git sees changed or untracked, and the C# files that can declare a global class."""
    # Side by side, with one walk for untracked files: this runs before every launch. `status` reads the worktree on
    # several threads where `ls-files -m` uses one, and without optional locks it writes nothing.
    staged = pool.submit(_git, repo, "ls-files", "-s", "-z")
    changed = pool.submit(_git, repo, "--no-optional-locks", "status", "--porcelain", "-z", "-uall", "--no-renames",
                          "--ignore-submodules=all")
    grep = pool.submit(_git, repo, "grep", "-l", "-z", "--fixed-strings", "GlobalClass", "--", "*.cs", ok=(0, 1))
    staged = staged.result()
    rows, modules = {}, []
    for entry in staged:
        facts, path = entry.split("\t", 1)
        mode, blob = facts.split()[:2]
        if mode == "160000":
            modules.append(path)
        else:
            rows[prefix + path] = blob
    # The second status column is the worktree's: a change only staged is already in the index id.
    dirty = {prefix + entry[3:] for entry in changed.result() if entry[1] != " "}
    scripts = {prefix + path for path in grep.result()} | {path for path in dirty if path.endswith(".cs")}
    for path in modules:
        if (Path(repo) / path / ".git").exists():
            sub = _listing(Path(repo) / path, pool, prefix + path + "/")
            rows.update(sub[0])
            dirty.update(sub[1])
            scripts.update(sub[2])
    return rows, dirty, scripts


def _blob(path):
    """The id git would give the file's content, so committing an imported asset leaves the key as it was."""
    data = path.read_bytes()
    if path.suffix in (".import", ".uid"):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def global_classes(source):
    """(declaration with its attributes, class name) for each C# class `source` declares `[GlobalClass]`."""
    source = re.sub(r"(?m)^[ \t]*//.*$", "", source)
    source = re.sub(r"(?m)\][ \t]*//.*$", "]", source)
    return [(" ".join((attributes + declaration).split()), name)
            for attributes, declaration, name in _DECLARATION.findall(source)
            if re.search(r"\bGlobalClass\b", attributes)]


def _scan(repo):
    """(key, declared, edited): the digest of everything an import reads, {class name: path} of each global class whose
    file is named like it, which is what the engine registers, and when a C# source or project file last changed."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows, dirty, scripts = _listing(repo, pool)
    names = set(rows) | dirty
    kinds = {os.path.splitext(path[:-len(".import")])[1].lower() for path in names if path.endswith(".import")}
    declared, folders = {}, {}

    def mark(path):
        """What of `path` an import reads, or "" for nothing."""
        if path == "project.godot":  # no import output depends on the autoloads, and the Godot MCP bridge adds one
            settings = _AUTOLOADS.sub(b"", (Path(repo) / path).read_bytes())
            return hashlib.sha1(b"\n".join(settings.split())).hexdigest()
        if (path.endswith((".import", ".uid")) or path + ".import" in names
                or ("/" not in path and path.endswith(".csproj"))
                # An asset with no .import yet: the engine writes one, so a checkout that has the asset is not imported.
                or (os.path.splitext(path)[1].lower() in kinds and _scanned(repo, path, folders))):
            return _blob(Path(repo) / path) if path in dirty else rows[path]
        if path.endswith((".tres", ".tscn")):
            with open(os.path.join(repo, path), "rb") as resource:
                return resource.readline().strip().decode("utf-8", "replace") or "-"  # the header holds the uid
        if path.endswith(".gd"):
            return b"\n".join(_CLASS_NAME.findall((Path(repo) / path).read_bytes())).decode("utf-8", "replace")
        # A C# file with no .uid yet: the engine writes one, as with an asset's .import.
        new = path.endswith(".cs") and path + ".uid" not in names and _scanned(repo, path, folders)
        if path in scripts:
            found = global_classes((Path(repo) / path).read_text(encoding="utf-8-sig", errors="replace"))
            declared.update((name, path) for _, name in found if name == os.path.basename(path)[:-len(".cs")])
            return "\n".join(["new"] * new + [declaration for declaration, _ in found])
        return "new" if new and os.path.exists(os.path.join(repo, path)) else ""

    digest = hashlib.sha1()
    for path in sorted(names):
        try:
            value = mark(path)
        except (FileNotFoundError, IsADirectoryError):
            continue  # deleted: the same key as once its deletion is committed
        if value:
            digest.update(("%s\0%s\n" % (path, value)).encode("utf-8", "surrogateescape"))
    edited = 0.0
    for path in names:
        if path.endswith((".cs", ".csproj")) and _scanned(repo, path, folders):
            try:
                edited = max(edited, os.stat(os.path.join(repo, path)).st_mtime)
            except OSError:
                continue  # deleted
    return digest.hexdigest(), declared, edited


def _scanned(repo, path, folders):
    """Whether the engine reads `path`: it skips dot folders, `.gdignore` folders and nested projects."""
    parts = path.split("/")[:-1]
    for depth in range(1, len(parts) + 1):
        folder = "/".join(parts[:depth])
        if folder not in folders:
            here = Path(repo) / folder
            folders[folder] = not (parts[depth - 1].startswith(".") or (here / ".gdignore").exists()
                                   or (here / "project.godot").exists())
        if not folders[folder]:
            return False
    return True


def _missing_classes(repo, declared):
    try:
        cached = set(re.findall(r'"class": &"(\w+)"', (Path(repo) / CLASS_CACHE).read_text(encoding="utf-8")))
    except FileNotFoundError:
        cached = set()
    folders = {}
    return sorted(name for name, path in declared.items() if name not in cached and _scanned(repo, path, folders))


def _stamped(repo):
    try:
        return (Path(repo) / STAMP).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _holds_code(repo, edited):
    """Whether the built assembly is as new as the last C# edit. The stamp stands in for a build that wrote no
    assembly, because the edited source is one the project leaves out."""
    projects = list(repo.glob("*.csproj"))
    if not projects:
        return True
    try:
        built = min((repo / ASSEMBLIES / (project.stem + ".dll")).stat().st_mtime for project in projects)
    except OSError:
        return False
    stamp = repo / BUILT
    return edited <= max(built, stamp.stat().st_mtime if stamp.exists() else 0.0)


def _lag(repo, code_current):
    """What the checkout needs before a launch: "import", "build" or "" for nothing."""
    key, _, edited = _scan(repo)
    if _stamped(repo) != key:
        return "import"
    return "" if not code_current or _holds_code(repo, edited) else "build"


def current(repo, code_current=True):
    """IMPORT=CURRENT, STALE, NO_PROJECT or FAILED, writing nothing: for a launcher that may not import. A caller that
    only loads scenes, and runs none of their code, passes `code_current=False`."""
    repo = Path(repo).resolve()
    if not (repo / "project.godot").is_file():
        return "IMPORT=NO_PROJECT"
    try:
        return "IMPORT=STALE" if _lag(repo, code_current) else "IMPORT=CURRENT"
    except OSError as error:
        return "IMPORT=FAILED reason=%s" % error


def _run(command, repo, out, deadline, env=None):
    """`command`'s exit code with its output in `out`, or None when the deadline passed and its processes were ended."""
    process = subprocess.Popen(command, cwd=str(repo), env=env, stdout=out, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, start_new_session=os.name != "nt")
    tree = ProcessTree(process)
    try:
        code = process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        tree.end()
        return None
    tree.release()  # the compiler server a build starts serves other sessions too
    return code


def _build(repo, out, deadline, timeout_s, log):
    """The outcome line of a build that did not succeed, or ""."""
    projects = sorted(repo.glob("*.csproj"))
    # Named, because a folder holding a solution and projects of other names is ambiguous to MSBuild.
    target = projects[0] if len(projects) == 1 else repo
    began = time.time()  # an edit made while it builds is newer than the build
    # Absolute, because Windows finds a program in the caller's folder as `.\dotnet.CMD` and the build runs in `repo`.
    dotnet = shutil.which("dotnet")
    code = _run([os.path.abspath(dotnet) if dotnet else "dotnet", "build", str(target), "-nodeReuse:false"], repo, out,
                deadline)
    if code is None:
        return "IMPORT=TIMEOUT reason=the build outran %g s; log %s" % (timeout_s, log)
    if code:
        return "IMPORT=BUILD_FAILED reason=dotnet build exited %d; log %s" % (code, log)
    (repo / BUILT).touch()
    os.utime(repo / BUILT, (began, began))
    return ""


def _import(repo, engine_bin, out, deadline):
    """One headless import by the engine itself, not through godot_bin.sh, so the deadline ends the import."""
    engine_bin = engine_bin or os.environ.get("GODOT_BIN")
    if not engine_bin:
        raise ValueError("GODOT_BIN is unset")
    engine_userdata.require_project_engine(repo, engine_bin)
    data = engine_userdata.isolation(repo)
    engine_userdata.record_checkout(repo, data)
    env = dict(os.environ, **data)
    return _run([engine_bin, "--headless", "--path", str(repo), "--import", "--quit"], repo, out, deadline, env)


def ensure(repo, log=None, *, wait_s, timeout_s, engine=None, engine_bin=None, build=True, force=False,
           ignore_editor=False, code_current=False):
    """The outcome line. One import per checkout at a time: a second caller waits, then reads the first one's stamp.
    `engine(repo, log) -> exit code` replaces the engine launch in proofs."""
    repo = Path(repo).resolve()
    if not (repo / "project.godot").is_file():
        return "IMPORT=NO_PROJECT"
    try:
        if not force and not _lag(repo, code_current):
            return "IMPORT=CURRENT"
        if not ignore_editor and editor_live_build_guard.is_live(str(repo)):
            return "IMPORT=LIVE_EDITOR"
        (repo / ".godot").mkdir(exist_ok=True)
        lock = _file_lock.acquire(str(repo / ".godot" / "harness_import.lock"), wait_s, "importing pid %d" % os.getpid())
        if lock is None:
            return "IMPORT=BUSY reason=another import of this checkout still runs after %g s" % wait_s
        try:
            lag = "import" if force else _lag(repo, code_current)
            if not lag:
                return "IMPORT=CURRENT"
            return _run_import(repo, Path(log) if log else repo / LOG, timeout_s, engine, engine_bin, build,
                               build_only=lag == "build")
        finally:
            _file_lock.release(lock)
    except (OSError, ValueError) as error:
        return "IMPORT=FAILED reason=%s" % error


def _run_import(repo, log, timeout_s, engine, engine_bin, build, build_only=False):
    began = time.monotonic()
    deadline = began + timeout_s
    has_csproj = any(repo.glob("*.csproj"))
    if has_csproj and not build and not any((repo / ASSEMBLIES).glob("*.dll")):
        return "IMPORT=NOT_BUILT"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out:
        if has_csproj and build:
            failed = _build(repo, out, deadline, timeout_s, log)
            if failed:
                return failed
        if build_only:
            return "IMPORT=CURRENT"
        out.flush()
        code = engine(repo, log) if engine else _import(repo, engine_bin, out, deadline)
    if code is None:
        return "IMPORT=TIMEOUT reason=the import outran %g s; log %s" % (timeout_s, log)
    cached = (repo / ".godot" / "imported").is_dir()
    if code or not cached:
        return "IMPORT=FAILED exit=%d reason=the engine import %s; log %s" % (
            code, "may have left its cache partial" if cached else "left no cache", log)
    # Read again: the import writes an .import or .uid file beside each new asset.
    key, declared, _ = _scan(repo)
    missing = _missing_classes(repo, declared)
    if missing:
        return "IMPORT=FAILED reason=the class cache lacks %d declared C# global classes (%s): build the checkout " \
               "(dotnet build), then import again; log %s" % (len(missing), ", ".join(missing[:5]), log)
    (repo / STAMP).write_bytes(key.encode())
    return "IMPORT=RAN ms=%d" % ((time.monotonic() - began) * 1000)


def main():
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("checkout")
    parser.add_argument("--log", help="where the build's and the engine's output goes (default: %s)" % LOG)
    parser.add_argument("--require-import", action="store_true", help="exit 1 unless the checkout is now imported")
    parser.add_argument("--check", action="store_true", help="answer CURRENT or STALE and write nothing")
    parser.add_argument("--force", action="store_true", help="import even when the stamp matches")
    parser.add_argument("--code-current", action="store_true", help="also build when a C# file is newer than the assembly")
    parser.add_argument("--no-build", action="store_true", help="never run dotnet build")
    parser.add_argument("--ignore-editor", action="store_true", help="only for an editor process already dead")
    parser.add_argument("--timeout", type=float, help="seconds for the build and the import together")
    parser.add_argument("--wait", type=float, help="seconds to wait for another import of this checkout")
    args = parser.parse_args()
    if args.check:
        line = current(args.checkout)
    elif args.timeout is None or args.wait is None:
        parser.error("--timeout <s> and --wait <s> are required without --check")
    else:
        line = ensure(args.checkout, args.log, wait_s=args.wait, timeout_s=args.timeout, build=not args.no_build,
                      force=args.force, ignore_editor=args.ignore_editor, code_current=args.code_current)
    print(line, flush=True)
    answer = line.split(" ")[0]
    ok = IMPORTED if args.require_import else IMPORTED + NOT_OURS_TO_IMPORT
    return 0 if answer in ok else 1


if __name__ == "__main__":
    sys.exit(main())
