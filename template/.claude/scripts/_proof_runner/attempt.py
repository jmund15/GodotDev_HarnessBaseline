"""One proof in an explicit world: its argv, environment, working directory, temp root, deadline and
lease, and the typed result.

`RunContext` is built once per run and carries the resolved checkout root, the deadline, the
slot pool's functions, a cancel check and the launch function. `run()` is one attempt after admission. It takes
and releases through the context, so no module global is mutated and two runs in one process never share an admission state. `run_proof()` runs the
child itself and keeps the three-field shape every direct caller unpacks; `run()` returns the typed
`AttemptResult`, whose `timeout` field replaces reading the detail text.
"""
import ast
import os
import re
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import NamedTuple

_SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CLAUDE_DIR = os.path.dirname(_SCRIPTS_DIR)
REPO_ROOT = os.path.dirname(_CLAUDE_DIR)

sys.path.insert(0, os.path.join(_CLAUDE_DIR, "hooks"))
sys.path.insert(0, os.path.join(_CLAUDE_DIR, "tools"))
import _msys  # noqa: E402
import _win_home  # noqa: E402
import adaptation  # noqa: E402
from _bounded_run import ProcessTree  # noqa: E402


class AttemptJob(NamedTuple):
    """What one attempt runs and the knobs it hands the launch function.

    `purpose` is `first`, `confirm` (a retry) or `judge` (the baseline shipped-set judge). `shards` is how many pool entries the proof runs as; `run()` resolves it from
    `proof_shards` so each shard takes its own machine lane. `lanes` is the lanes the take granted, at most `shards`:
    every shard still runs with the same shard count, but no more than `lanes` children run side by side (None runs
    them all at once). `usage`, when a dict, asks the launch to fill it with the attempt's counted processes and CPU
    (`run_proof` `usage`).
    """
    proof: str
    purpose: str = "first"
    timeout: object = None
    root: object = None
    shards: object = None
    usage: object = None
    lanes: object = None


class AttemptResult(NamedTuple):
    """One run's answer. The first three fields are the tuple every caller already unpacks; `timeout` is the
    typed replacement for reading the detail text. `processes` and `cpu_s` are the proof's counted
    processes and CPU seconds over its commands and shards (None where not requested or unavailable)."""
    status: str
    run_s: float
    detail: str
    timeout: bool = False
    wait_s: float = 0.0
    wait_split: object = None
    processes: object = None
    cpu_s: object = None


@dataclass
class RunContext:
    """One run's world. The launch function is looked up
    from the runner when the context is built, so a proof that stubs it still intercepts."""
    root: str
    deadline: object = None
    take: object = None
    release: object = None
    slot_error: type = Exception
    stop: object = None
    launch: object = None


SKIPPED = AttemptResult("skipped", 0.0, "not run: HARNESS_DEADLINE passed")
MOVED = AttemptResult("skipped", 0.0, "not run: a newer close superseded this one")


_PYTEST_CASE_RE = re.compile(r"^(?:async\s+)?def\s+test\w*\s*\(|^class\s+Test\w*\b", re.MULTILINE)
_MAIN_GUARD_RE = re.compile(r"""^if\s+__name__\s*==\s*['"]__main__['"]""", re.MULTILINE)
_TOP_TEST_RE = re.compile(r"^(?:async\s+)?def\s+(test\w*)\s*\(\s*(\S?)", re.MULTILINE)
_PYTEST_HANDOFF_RE = re.compile(r"pytest\.main\(\s*\[\s*__file__"
                                r"|run_sharded\(\s*(?:os\.path\.abspath\()?\s*__file__|every_test\(\s*globals\(\)")
_GLOBALS_COLLECTOR_RE = re.compile(r"globals\(\)[\s\S]{0,200}?startswith\(\s*['\"]test_")
_PLATFORM_SKIP_RE = re.compile(r"^(?:# )?PLATFORM-SKIP-PROOF ", re.M)  # tests/_platform_skip.skip_proof

# Windows GetTempPath reads TMP first, Python's tempfile TMPDIR first, POSIX tools TMPDIR.
_TEMP_ENV = ("TMP", "TEMP", "TMPDIR")
_CALLER_RUN_ENV = ("HARNESS_DEADLINE", "HARNESS_TEST_JOBS",
                   "HARNESS_MACHINE_SLOTS", "HARNESS_CALLER_HOME", "HARNESS_PROOF_SHARD", "HARNESS_PROOF_SHARDS",
                   "PYTEST_CURRENT_TEST")
# The namespaces a launcher reserves for its job and run: a CI runner's (GitHub Actions: `GITHUB_`, `RUNNER_`, `ACTIONS_`)
# and a delegate's sidecar launcher (`SC_`, which a proof run inside a delegate inherits). They name who launched the
# proof, never its launch world, and several change every run, so a proof never inherits them.
_CALLER_JOB_PREFIXES = ("GITHUB_", "RUNNER_", "ACTIONS_", "SC_")
# Every run, local or main check, gives each proof what a clean runner has and a session does not, so a proof that
# reads the ambient environment undeclared goes red at its writer's run, and a local pass answers the main check's
# run of the same inputs. `_RUNNER_CLAUDE_DECLARED` is every `CLAUDE_*` name a proof may rely on, beside
# `CLAUDE_CODE_EXECPATH`, which `run_proof` sets where the machine has the binary.
_RUNNER_CLAUDE_DECLARED = ("CLAUDE_PROJECT_DIR",)
# `SIDECAR_*` holds a launcher's tags for its child (parent session, fan-out, launch ids, detach) and the sidecar
# tools' tunables; a clean runner has none. Only where a machine keeps its Git Bash is a fact a proof may read.
_RUNNER_SIDECAR_DECLARED = ("SIDECAR_BASH", "SIDECAR_PROOF_BASH")
_GIT_LOCAL_ENV_FALLBACK = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
)
_STAMP_INDEX_ENV = "HARNESS_STAMP_INDEX"
# The one limit every proof or shard runs under, in seconds, to end a proof that never finishes. Basis: above twice the
# slowest pass on record (1670 s, a main check's), and a hang costs one worker at most an hour of an unattended run.
DEFAULT_TIMEOUT = 3600


def _slot_root():
    """The machine pool a proof's `HARNESS_MACHINE_ROOT` names: the caller's own when set, else the default
    every checkout shares."""
    return (os.environ.get("HARNESS_MACHINE_ROOT") or os.environ.get("HARNESS_SLOT_DIR")
            or os.path.join(os.path.expanduser("~"), ".claude", ".harness_slots"))


def _pytest_cases(path):
    """The pytest node ids a run of the proof needs: the whole file for a proof with top-level pytest cases and no
    `__main__` block (`python <file>` would define its cases and run none); for a proof with one, each top-level
    `test*` function its `main` cannot reach. A `main` reaches every case when it hands the file to `pytest.main` or its
    tests to `every_test`, each no-argument case when it collects `test_` names from `globals()`, and otherwise only the
    cases the file names outside their own `def` line."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return []
    if not _MAIN_GUARD_RE.search(text):
        return [path] if _PYTEST_CASE_RE.search(text) else []
    if _PYTEST_HANDOFF_RE.search(text):
        return []
    collector = bool(_GLOBALS_COLLECTOR_RE.search(text))
    return [path + "::" + name for name, first in _TOP_TEST_RE.findall(text)
            if len(re.findall(r"\b%s\b" % name, text)) == 1 and not (collector and first == ")")]


_DEFINITIONS = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign,
                ast.AnnAssign, ast.AugAssign, ast.Pass)


def _path_edit(call):
    """`sys.path.insert(...)`, `.append(...)` or `.extend(...)`: the one call a pytest file makes at its top level."""
    func = getattr(call, "func", None)
    return (isinstance(func, ast.Attribute) and func.attr in ("insert", "append", "extend")
            and ast.unparse(func.value) == "sys.path")


def _only_defines(body):
    """True when every statement of `body` defines something: an import, a def or class, an assignment, a docstring or a
    `sys.path` edit, or an `if` or `try` holding no more. Anything else (a call, a `with`, a loop) is a script body."""
    for node in body:
        if isinstance(node, _DEFINITIONS):
            continue
        if isinstance(node, ast.Expr) and (isinstance(node.value, ast.Constant) or _path_edit(node.value)):
            continue
        if isinstance(node, ast.If) and _only_defines(node.body + node.orelse):
            continue
        if isinstance(node, ast.Try) and _only_defines(
                node.body + node.orelse + node.finalbody + [s for handler in node.handlers for s in handler.body]):
            continue
        return False
    return True


def pytest_native(path):
    """True when pytest can import `path` in its own process and lose nothing the runner's `pytest -q <file>` runs: the
    runner reads it as a pytest file (`_pytest_cases` is the file itself) and importing it only defines. A pytest file
    with a script body (a column-0 `def test_` under statements that run at import) is not native: pytest would run
    that script at collection, in the controller and in every xdist worker, while the runner runs it once in its
    own process."""
    if _pytest_cases(path) != [path]:
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return _only_defines(ast.parse(fh.read()).body)
    except (OSError, SyntaxError, ValueError):
        return False


def shard_count(path, root=None):
    """How many pool entries a run of `path` starts: `adaptation.json` `proof_shards` by file name, and 1 for a
    proof with no row. A row that is not a whole count above 1 is no shard, so a malformed value runs the proof
    whole rather than dropping its cases."""
    rows = adaptation.get(os.path.join(root or REPO_ROOT, ".claude"), "proof_shards")
    try:
        count = int(rows.get(os.path.basename(path), 1))
    except (AttributeError, TypeError, ValueError):
        return 1
    return count if count > 1 else 1


def shard_plan(path, shards=None, root=None):
    """`(index, count)` for each child a run of `path` starts: one `(None, 1)` when it is not sharded, else one pair
    per shard. The bridge and `run_proof` read this, so both deal the same cases to the same shards."""
    count = shards if shards else shard_count(path, root)
    return [(None, 1)] if count <= 1 else [(index, count) for index in range(count)]


def _runner_cmds(path):
    """The commands that run the proof, in order; the first failing one decides its result."""
    if path.endswith(".py"):
        cases = _pytest_cases(path)
        # Without a confcutdir, a proof outside the cwd has pytest walk conftests through their common ancestor.
        pytest = [[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                   "--confcutdir=" + os.path.dirname(os.path.abspath(path))] + cases] if cases else []
        return pytest if cases == [path] else [[sys.executable, path]] + pytest
    return [_runner_cmd(path)]


def _runner_cmd(path):
    if path.endswith(".py"):
        return [sys.executable, path]
    if path.endswith(".js"):
        return ["node", path]
    if path.endswith(".mjs"):
        return ["node", "--test", path]
    if path.endswith(".sh"):
        return [_msys.bash() or "bash", path]
    if path.endswith(".ps1"):
        return ["pwsh", "-NoProfile", "-File", path]
    raise ValueError("no runner for %s" % path)


# A Python script proof run as `python <file>` is, with a stack dump armed first. `-c` names no `__file__` or script
# folder, so both are set as a file run sets them.
_WITH_STACK = ("_s=__import__('sys');__import__('faulthandler').dump_traceback_later(float(_s.argv[1]));"
               "del _s.argv[:2];__file__=_s.argv[0];_o=__import__('os');_s.path[0]=_o.path.dirname(_o.path.abspath(__file__));"
               "del _s,_o;exec(compile(open(__file__,'rb').read(),__file__,'exec'))")


def _stacked(command, timeout):
    """`command` set to print its Python stacks at half of `timeout`, so a proof ended at the limit shows where it hung:
    a killed process prints nothing. Half is past the slowest pass on record (`DEFAULT_TIMEOUT`), and a passing run's
    output is dropped. Other interpreters are unchanged."""
    if command[0] != sys.executable:
        return command
    if command[1:3] == ["-m", "pytest"]:
        return command[:4] + ["-o", "faulthandler_timeout=%g" % (timeout / 2)] + command[4:]
    return [command[0], "-c", _WITH_STACK, "%g" % (timeout / 2)] + command[1:]


def _proof_path(value):
    """`value` with Git for Windows' folders replaced by its binary's folder, `mingw64/bin`, last. A session's PATH
    starts with the folders Git Bash prepends (its install's `usr/bin`, `usr/local/bin`, `mingw64/bin` and `bin`, and
    `~/bin`); the main check's, started from pwsh, holds only `cmd`, whose `git.exe` is a launcher that respawns
    `mingw64/bin/git.exe`. So a proof sees one PATH from either caller, and each `git` it spawns is one process. Placed
    last, the folder only fills names the caller's PATH lacks. The binary puts `mingw64/bin` and `usr/bin` on the PATH
    of what it runs (`sh` for a hook or a script command) only where MSYSTEM is unset, so `proof_env` unsets it too.
    The install is the one `value`'s own `git` names (`_msys.git_root`), so its launcher is the one removed; with
    no git on `value`, or one inside no install, `_msys.git_root`'s default install supplies the folder."""
    if os.name != "nt":
        return value
    git_root = _msys.git_root(value)
    if not git_root:
        return value
    binary = os.path.join(git_root, "mingw64", "bin")
    git = {os.path.normcase(os.path.normpath(os.path.join(git_root, *folder)))
           for folder in (("usr", "bin"), ("usr", "local", "bin"), ("mingw64", "bin"), ("bin",), ("cmd",))}
    git.add(os.path.normcase(os.path.normpath(os.path.join(os.path.expanduser("~"), "bin"))))
    kept = [entry for entry in value.split(os.pathsep) if entry and os.path.normcase(os.path.normpath(entry)) not in git]
    return os.pathsep.join(kept + [binary])


def _chmod_and_retry(func, path, _exc):
    # Git fixtures leave read-only object files, which Windows refuses to unlink.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove_temp_root(root):
    """Delete a proof's temp root. A child the proof left running can still hold a file for a
    moment after a timeout kill, so retry briefly, then name what stayed on stderr."""
    for attempt in range(5):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(root, onexc=_chmod_and_retry)
            else:
                shutil.rmtree(root, onerror=lambda f, p, i: _chmod_and_retry(f, p, i[1]))
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if attempt == 4:
                print("harness_tests: could not remove proof temp root %s: %s" % (root, exc), file=sys.stderr)
                return
            time.sleep(0.5)


def _run_child(cmd, env, timeout, out_path, cwd=None, usage=None):
    """(returncode, output), returncode None on timeout. Output goes to a file, never a pipe: a
    grandchild that outlives the proof keeps a pipe open past the timeout. Every process the proof
    started ends with it, on timeout or not, so none keeps writing into the next proof's world.
    `usage`, when a dict, receives `processes` and `cpu_s` from the job object before it is closed (None where
    the platform cannot count).
    The child's stdin is DEVNULL, never this process's: a runner started with no console (a backgrounded shell)
    holds INVALID_HANDLE_VALUE there, and `CreateProcess` refuses a redirected spawn that carries it, with
    `[WinError 6] The handle is invalid`, so every proof would report cannot-run."""
    with open(out_path, "wb") as sink:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT, env=env,
                                cwd=cwd, start_new_session=(os.name != "nt"))
        tree = ProcessTree(proc)
        try:
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                returncode = None
        finally:
            if usage is not None:
                usage["processes"] = tree.processes()
                usage["cpu_s"] = tree.cpu_seconds()
            tree.end()
    with open(out_path, "rb") as fh:
        return returncode, fh.read().decode("utf-8", "replace")


def _add_usage(total, part):
    """Sum one command's or shard's `processes` and `cpu_s` into `total`; an unavailable count leaves the sum
    unavailable (None)."""
    return {key: None if total.get(key) is None or part.get(key) is None else total[key] + part[key]
            for key in ("processes", "cpu_s")}


def _core_root(root):
    """The core a proof's plugin code reaches: the checkout it runs in, unless that holds no core (a bench checkout)."""
    if root and os.path.isfile(os.path.join(root, ".claude", "tools", "adaptation.py")):
        return root
    return REPO_ROOT


# No test wants background git work: `git commit` and `fetch` otherwise detach `maintenance run --auto`, which writes
# `objects/maintenance.lock` while a fixture copies or walks the repository.
QUIET_GIT_CONFIG = (("maintenance.auto", "false"), ("gc.auto", "0"))


def add_git_config(env, pairs):
    """`pairs` of (key, value) appended to the GIT_CONFIG_COUNT list in `env` (a dict or `os.environ`), after any entry
    already there; a pair that is there stays once."""
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    held = {(env.get("GIT_CONFIG_KEY_%d" % n), env.get("GIT_CONFIG_VALUE_%d" % n)) for n in range(count)}
    for key, value in pairs:
        if (key, value) not in held:
            env["GIT_CONFIG_KEY_%d" % count] = key
            env["GIT_CONFIG_VALUE_%d" % count] = value
            count += 1
    env["GIT_CONFIG_COUNT"] = str(count)


def proof_env(temp_root, timeout, root=None, *, pytest_lane=False):
    """The environment a proof runs in: the caller's, with the local git state (a private index, `GIT_DIR`) and the
    caller's run and identity variables removed, every temp and home variable pointed into `temp_root` (the folder
    the caller made and removes), no global or system git config, the reaper's stamp cache under `temp_root` (never the
    checkout `CLAUDE_PROJECT_DIR` names), and the `CLAUDE_*` variables a clean runner has.
    `run_proof` runs a child in it; the tests conftest gives each in-process pytest case the same one."""
    env = {k: v for k, v in os.environ.items()
           if k not in _GIT_LOCAL_ENV_FALLBACK and k != _STAMP_INDEX_ENV}
    env["HARNESS_PROOF_TIMEOUT_S"] = "%g" % timeout
    if os.environ.get("GIT_INDEX_FILE"):
        env[_STAMP_INDEX_ENV] = os.environ["GIT_INDEX_FILE"]
    env.setdefault("HARNESS_USAGE_SAMPLES", os.path.join(temp_root, "usage_samples.jsonl"))
    live_capacity = os.environ.get("PROVIDER_CAPACITY_CACHE") or os.path.expanduser(
        "~/.claude/.cache/provider_capacity.json")
    env["PROVIDER_CAPACITY_CACHE"] = os.path.join(temp_root, "provider_capacity.json")
    try:
        shutil.copyfile(live_capacity, env["PROVIDER_CAPACITY_CACHE"])
    except OSError:
        pass
    env["HARNESS_CAPACITY_WARM"] = "0"
    # A proof ended at its deadline is killed, and a Python child's buffered prints die with it.
    env["PYTHONUNBUFFERED"] = "1"
    # No proof tests this machine's free memory; a proof of the launch gate plants its own floors.
    env["LAUNCH_MIN_COMMIT_GIB"] = "0"
    env["LAUNCH_MIN_PHYSICAL_GIB"] = "0"
    env.setdefault("HARNESS_CASE_JOBS", "2")
    env.update({name: temp_root for name in _TEMP_ENV})
    if "PATH" in env:
        env["PATH"] = _proof_path(env["PATH"])
    env.pop("MSYSTEM", None)
    # A Claude session sets it and the main check's runner does not; it decides whether `shutil.which` looks in the
    # current folder first.
    env.pop("NODEFAULTCURRENTDIRECTORYINEXEPATH", None)
    sandbox_slots = os.path.join(temp_root, "slots")
    env["HARNESS_SLOT_DIR"] = sandbox_slots
    # A lane is loaned to the proof: the code it exercises (a case pool) takes none of its own.
    env["HARNESS_SLOT_BUDGET"] = "1"
    if pytest_lane:
        # A pytest run's lanes are its launcher's (`machine_slots.py run` or the main check charges its workers), so a
        # case pool borrows extras from a private folder, never from the live pool, whatever the caller's shell held.
        env["HARNESS_MACHINE_ROOT"] = sandbox_slots
        env.pop("HARNESS_LANE_CORES", None)
    else:
        env.setdefault("HARNESS_MACHINE_ROOT", _slot_root())
    for name in _CALLER_RUN_ENV:
        env.pop(name, None)
    for name in [k for k in env if k.upper().startswith(_CALLER_JOB_PREFIXES)]:
        del env[name]
    if root:
        env["CLAUDE_PROJECT_DIR"] = root
    # The reaper's cache falls back to `CLAUDE_PROJECT_DIR`, which names the live checkout: a proof that runs a real
    # dispatcher would stamp that checkout's `.claude/.cache` and race the census proof's snapshot of it.
    env["HARNESS_REAPER_CACHE_DIR"] = os.path.join(temp_root, "reaper-cache")
    env["HARNESS_CORE_ROOT"] = _core_root(root)
    home = os.path.join(temp_root, "home")
    os.makedirs(home, exist_ok=True)
    env["HARNESS_CALLER_HOME"] = os.path.expanduser("~")
    # The planted APPDATA would move Windows Python's per-user site, and a `pip install --user` package (pytest) with it.
    env.setdefault("PYTHONUSERBASE", site.getuserbase())
    env.update(_win_home.layout(home))
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    config = list(QUIET_GIT_CONFIG)
    if os.name == "nt":
        config.append(("core.fscache", "true"))
    add_git_config(env, config)
    for name in [k for k in env if k.startswith("CLAUDE_") and k not in _RUNNER_CLAUDE_DECLARED]:
        del env[name]
    for name in [k for k in env if k.upper().startswith("SIDECAR_") and k.upper() not in _RUNNER_SIDECAR_DECLARED]:
        del env[name]
    for exe in (os.environ.get("CLAUDE_CODE_EXECPATH"), os.path.expanduser("~/.local/bin/claude.exe"),
                os.path.expanduser("~/.local/bin/claude")):
        if exe and os.path.isfile(exe):
            env["CLAUDE_CODE_EXECPATH"] = exe
            break
    return env


def _run_shard(path, timeout, root, pytest_lane, index, count, usage=None):
    """One child's run of `path`: `(status, detail, timed_out, usage)`. `index` is this child's
    shard, or None for a whole run; `count` is the proof's shard count. `usage`, when a dict, receives `processes` and `cpu_s` summed over the proof's commands (None where
    unavailable); None when not requested, and then no `usage` keyword reaches `_run_child`."""
    # The child's TEMP is a folder this run deletes: an MSYS process of its own would fix every concurrent Git Bash's
    # `/tmp` to it, so a holder started under the caller's TEMP comes first (`_msys.hold_user_region`).
    _msys.hold_user_region()
    temp_root = tempfile.mkdtemp(prefix="harness_proof_")
    env = proof_env(temp_root, timeout, root, pytest_lane=pytest_lane)
    env.pop("HARNESS_PROOF_SHARD", None)
    env.pop("HARNESS_PROOF_SHARDS", None)
    if index is not None:
        # The shard is the parallel unit: one case process each, at most the lanes the take granted at once.
        env["HARNESS_PROOF_SHARD"], env["HARNESS_PROOF_SHARDS"] = str(index), str(count)
        env["HARNESS_CASE_JOBS"] = "1"
    out, returncode = "", None
    usage_total = {"processes": 0, "cpu_s": 0.0} if usage is not None else None
    try:
        for command in _runner_cmds(path):
            pytest_run = command[1:3] == ["-m", "pytest"]
            command = _stacked(command, timeout)
            if usage_total is None:
                returncode, part = _run_child(command, env, timeout, os.path.join(temp_root, "proof_output.txt"),
                                              cwd=root or REPO_ROOT)
            else:
                part_usage = {}
                returncode, part = _run_child(command, env, timeout, os.path.join(temp_root, "proof_output.txt"),
                                              cwd=root or REPO_ROOT, usage=part_usage)
                usage_total = _add_usage(usage_total, part_usage)
            out += part
            if returncode != 0:
                break
        if returncode is None:
            status, timed_out = "fail", True
        elif returncode == 0 and _PLATFORM_SKIP_RE.search(out):
            status, timed_out = "platform-skip", False
        elif returncode == 0:
            status, timed_out = "pass", False
        elif returncode == 2 and not pytest_run:
            status, timed_out = "cannot-run", False
        else:
            status, timed_out = "fail", False
        detail = "" if status == "pass" else out  # a green proof carries no detail
    except OSError as exc:
        status, timed_out, detail = "cannot-run", False, "runner unavailable: %s" % exc
        if usage_total is not None:
            usage_total = {"processes": None, "cpu_s": None}
    finally:
        _remove_temp_root(temp_root)
    if usage is not None:
        usage.update(usage_total)
    return status, detail, timed_out, usage_total


def _combine_shards(parts):
    """The whole proof's `(status, detail, timed_out)` from its children's: a timeout outranks a failure, a failure
    a missing interpreter, which outranks a platform skip; otherwise every child passed."""
    for status, timed in (("fail", True), ("fail", False), ("cannot-run", False), ("platform-skip", False)):
        hit = [part for part in parts if part[0] == status and part[2] == timed]
        if hit:
            return status, "\n".join(part[1] for part in hit), timed
    return "pass", "", False


def run_proof(path, timeout=None, root=None, *, typed=False, pytest_lane=False, shard=None, shards=None,
              usage=None, lanes=None):
    """(status, seconds, detail) — status is "pass", "cannot-run", "platform-skip" or "fail"; `typed=True`
    returns the same answer as an `AttemptResult` carrying the runner's own timeout as a field. A timeout's detail
    is `TIMEOUT after Ns` followed by everything the proof printed before it was ended (Python unbuffered).

    `usage`, when a dict, turns on process and CPU counting: each command runs under a Windows job object and
    the attempt's `processes` and `cpu_s` (summed over its commands and shards, None where unavailable) are put
    into `usage` and on the `AttemptResult`. With no dict, `_run_child` is called without a `usage` keyword.

    A proof with a `proof_shards` row runs as that many children, side by side, each with `HARNESS_PROOF_SHARD` and
    `HARNESS_PROOF_SHARDS`, and `shard`/`shards` run one of them alone (the bridge's per-shard item). The children's
    answers combine, so a pass covers every case. A direct run of the proof with no shard selected runs every case.
    `lanes`, the lanes a take granted, caps how many of those children run at once; every child still runs, dealt
    the same shard and shard count.


    Each proof runs with TMP, TEMP and TMPDIR pointed at its own temp root, deleted when the
    proof ends on every exit path, so fixture folders a proof never removes do not pile up in
    the machine's TEMP. Its PROVIDER_CAPACITY_CACHE is a snapshot of the live capacity cache in that root, and
    HARNESS_CAPACITY_WARM=0 keeps it from starting warm probes.

    Exit 2 is unavailable coverage, not a passed or failed assertion, and so is a proof whose
    interpreter cannot launch: it asserted nothing. Its reason is reported.
    Proofs run without the caller's GIT_REPO_ENV: a private commit index must not reach a
    proof's temp-repo fixture. The
    caller's GIT_INDEX_FILE reaches the proof as HARNESS_STAMP_INDEX, so a proof that reads
    the real repo's index passes it back as GIT_INDEX_FILE for that one call. A `root` runs the
    proof from that checkout: its cwd and CLAUDE_PROJECT_DIR, which about a third of proofs resolve
    the repo from.
    """
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    plan = [(shard, shards or shard_count(path, root))] if shard is not None else shard_plan(path, shards, root)
    start = time.time()
    shard_usages = [{} for _ in plan] if usage is not None else [None for _ in plan]
    if len(plan) == 1:
        index, count = plan[0]
        status, detail, timed_out, used = _run_shard(
            path, timeout, root, pytest_lane, index, count, shard_usages[0])
        usage_parts = [used]
    else:
        width = min(len(plan), lanes) if lanes else len(plan)
        with ThreadPoolExecutor(max_workers=max(1, width)) as pool:
            futures = [pool.submit(_run_shard, path, timeout, root, pytest_lane, index, count, shard_usage)
                       for (index, count), shard_usage in zip(plan, shard_usages)]
            parts = [future.result() for future in futures]
        status, detail, timed_out = _combine_shards(parts)
        usage_parts = [part[3] for part in parts]
    usage_total = None
    if usage is not None:
        usage_total = {"processes": 0, "cpu_s": 0.0}
        for part in usage_parts:
            usage_total = _add_usage(usage_total, part or {})
        usage.update(usage_total)
    if timed_out:
        # The output the proof printed before it was ended follows the runner's line, so the red names where it stopped.
        detail = "TIMEOUT after %ds\n%s" % (time.time() - start, detail)
    elapsed = time.time() - start
    result = AttemptResult(status, elapsed, detail, timeout=timed_out,
                           processes=None if usage_total is None else usage_total.get("processes"),
                           cpu_s=None if usage_total is None else usage_total.get("cpu_s"))
    return result if typed else (status, elapsed, detail)


def run(ctx, job):
    """One attempt after admission: take, recheck, cap by the deadline, launch, release. The result is a
    typed `AttemptResult`; a missing slot store is cannot-run, an expired deadline or a cancel is skipped."""
    asked = time.time()
    split = {}
    count = job.shards if job.shards else shard_count(job.proof, job.root or ctx.root)
    try:
        # One process takes no slot (`machine_slots`); shards side by side take one each.
        handles = [] if count == 1 else ctx.take(False, count=count, split=split)
    except ctx.slot_error as exc:
        return AttemptResult("cannot-run", 0.0, str(exc), wait_s=round(time.time() - asked, 2), wait_split=split)
    wait = round(time.time() - asked, 2)
    if handles is None:
        return SKIPPED._replace(wait_s=wait, wait_split=split)
    try:
        if ctx.stop is not None and ctx.stop():
            return MOVED._replace(wait_s=wait, wait_split=split)
        result = _admitted_run(ctx, job._replace(shards=count, lanes=_granted(handles, count)))
        return result._replace(wait_s=wait, wait_split=split)
    finally:
        ctx.release(handles)


def _granted(handles, count):
    """How many shard children may run at once: `count`, narrowed to the lanes `handles` grants when it is a
    non-empty list. Each handle grants one lane, except the WSL broker's `_Proxy`, which carries its grant on
    `.lanes`. An empty list is no grant to read — the real `take` returns it for an inherited lane or a zero-width
    pool, and a stub returns it — so the run keeps today's `count`; any non-list value never comes from `take` and
    keeps `count` too."""
    if not isinstance(handles, list) or not handles:
        return count
    lanes = sum(max(1, int(getattr(handle, "lanes", 1) or 1)) for handle in handles)
    return max(1, min(lanes, count))


def _admitted_run(ctx, job):
    """`run`'s body once its slot is held: the deadline caps the
    timeout or refuses the run. A run the cap cut short is skipped."""
    cut, deadline = False, ctx.deadline() if callable(ctx.deadline) else ctx.deadline
    timeout = job.timeout
    if deadline is not None:
        left = deadline - time.time()
        if left <= 0:
            return SKIPPED
        if timeout is None:
            timeout = DEFAULT_TIMEOUT
        cut, timeout = left < timeout, min(timeout, left)
    result = _as_result(ctx.launch(job._replace(timeout=timeout, root=job.root or ctx.root)))
    return SKIPPED if cut and result.timeout else result


def _as_result(value):
    """`value` as an `AttemptResult`; a three-field tuple from a stubbed launch keeps its words and gets its
    timeout read from the detail, the way every call read it before the field existed."""
    if isinstance(value, AttemptResult):
        return value
    status, run_s, detail = value[0], value[1], value[2]
    return AttemptResult(status, run_s, detail,
                         timeout=(status == "fail" and str(detail or "").startswith("TIMEOUT")))
