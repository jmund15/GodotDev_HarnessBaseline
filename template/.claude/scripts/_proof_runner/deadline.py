"""How long a proof may run: its base — a `proof_timeouts` cap, else `LOAD_FACTOR` times its last whole pass when
that beats `DEFAULT_TIMEOUT`, else `DEFAULT_TIMEOUT` — and the live pace that stretches the base while the proof
runs, so only a proof slower than the rest of its run ever reaches the bound. The pace is a median: load that
slows most proofs of the run is absorbed, and load that hits only some of them (a spike while the rest ran
quick) barely moves it, so those proofs can still reach their bound.

A pass bounds well only a run like the one that timed it. The local runner records a whole proof run alone, with its
own case width; a shared xdist run gives each proof or shard one case job beside peers on every core, and can take
many times as long. So such a run also records its own passes (`SHARED_PASSES`, one per proof or shard) and bounds
from the longer of that pass and the local one.

Both callers make the same decisions here rather than each keeping a copy: `scripts/harness_tests.py` for a local
run, and the pytest bridge (`tests/conftest.py`) for the main check. Under xdist every worker is its own process
and the proofs with the largest bound start first, so a worker's own passes arrive too late to stretch the proof
it is already running; `LivePace` with a path reads the ratios every worker appends to one file the run shares.
"""
import json
import os
import tempfile
import threading
import time

import _git_run
from _hook_state import read_json_salvage, update_json_locked

from _proof_runner import attempt

LOAD_FACTOR = 3        # a proof's base bound is this many times its last whole pass
DEFAULT_TIMEOUT = attempt.DEFAULT_TIMEOUT  # seconds, for a proof with no cap and no recorded time
DURATIONS = "proof_durations.json"
SHARED_PASSES = "__shared_passes__"  # in the durations file: {item: seconds}, the last pass in a shared xdist run

_COMMON_DIRS = {}  # {claude dir: its repository's common git dir}
COMMON_DIR_KEY = "HARNESS_GIT_COMMON_DIR"  # JSON [claude dir, common dir]: the first answer of a run, for its children
_REDIRECTS = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")  # move a repository without moving a folder


def _handed_down(claude_dir):
    """The common dir a parent process of this run asked git for, when it was asked for this same `claude_dir`, no
    environment variable redirects the repository, and the folder still exists; else None."""
    if any(os.environ.get(var) for var in _REDIRECTS):
        return None
    try:
        held = json.loads(os.environ.get(COMMON_DIR_KEY) or "")
    except ValueError:
        return None
    if (isinstance(held, list) and len(held) == 2 and all(isinstance(part, str) and part for part in held)
            and held[0] == os.path.normcase(os.path.abspath(claude_dir)) and os.path.isdir(held[1])):
        return held[1]
    return None


def shared_path(claude_dir, name):
    """`harness_<name>` as every checkout of `claude_dir`'s repository shares it, under its common git dir; under
    `logs/` in `claude_dir` when git cannot name that dir. Shared because a recorded duration is a fact about the
    proof, so a pass recorded in one worktree bounds the next run in any other. The common dir is asked of git
    once per run, not per process: no command moves its own checkout's git dir, so the first process of a run
    exports its answer (`COMMON_DIR_KEY`) and every child that reads the same `claude_dir` takes it from there.
    An unanswered ask is not kept, and a redirected repository is never handed down."""
    common = _COMMON_DIRS.get(claude_dir) or _handed_down(claude_dir) or (_git_run.soft_text(
        ["-C", claude_dir, "rev-parse", "--path-format=absolute", "--git-common-dir"], timeout=None) or "").strip()
    if common:
        _COMMON_DIRS[claude_dir] = common
        if not os.environ.get(COMMON_DIR_KEY) and not any(os.environ.get(var) for var in _REDIRECTS):
            os.environ[COMMON_DIR_KEY] = json.dumps([os.path.normcase(os.path.abspath(claude_dir)), common])
    return (os.path.join(common, "harness", name) if common
            else os.path.join(os.path.abspath(claude_dir), "logs", "harness_" + name))


def durations_path(claude_dir, override=None):
    """The durations file both callers read: `override`, else the shared one."""
    return override or shared_path(claude_dir, DURATIONS)


def read_known(claude_dir, override=None):
    """Its rows: `{name: fastest pass}`, plus `__last_passes__` (`{name: {run_s: seconds}}`). Empty in a checkout
    with no recorded run (a fresh clone, a hosted runner), so every proof keeps `DEFAULT_TIMEOUT`."""
    return read_json_salvage(durations_path(claude_dir, override))


def recorded_time(path, known):
    """A proof's recorded seconds: its last whole pass (`known`, the durations file's `__last_passes__` receipt),
    else its fastest pass; None when it has neither. The last pass carries the load the proof meets; the
    fastest, which growth reads, carries none."""
    name = os.path.basename(path)
    receipts = known.get("__last_passes__")
    receipt = receipts.get(name) if isinstance(receipts, dict) else None
    for recorded in (receipt.get("run_s") if isinstance(receipt, dict) else None, known.get(name)):
        if isinstance(recorded, (int, float)) and not isinstance(recorded, bool) and recorded > 0:
            return float(recorded)
    return None


def item_name(path, shard=None, shards=1):
    """The name one child of a proof records its shared pass under: the file, or one of its shards."""
    name = os.path.basename(path)
    return name if shard is None else "%s[%d/%d]" % (name, shard + 1, shards)


def record_shared_pass(claude_dir, item, seconds):
    """Keeps `item`'s pass in a shared run. A write that fails is dropped: the next run keeps the older bound."""
    def update(state):
        rows = state.get(SHARED_PASSES)
        if not isinstance(rows, dict):
            rows = state[SHARED_PASSES] = {}
        rows[item] = round(seconds, 1)
    update_json_locked(durations_path(claude_dir), update)


def timeout_for(path, caps, known, default=DEFAULT_TIMEOUT, factor=LOAD_FACTOR, item=None):
    """A proof's base deadline at recorded pace: its `proof_timeouts` cap (`caps`), else `factor` times its
    recorded seconds when that beats `default`, else `default`. Those are its `recorded_time`, or, for a child of a
    shared run (`item`, from `item_name`), the longer of that and the item's shared pass. A cap that is not a positive whole number of
    seconds is no cap: the table is authored data, and a value the child could not be bounded by must not become
    the bound. While the proof runs, the run's live pace stretches it."""
    seconds = caps.get(os.path.basename(path))
    if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0:
        return seconds
    rows = known.get(SHARED_PASSES)
    shared = rows.get(item) if item and isinstance(rows, dict) else None
    if not isinstance(shared, (int, float)) or isinstance(shared, bool):
        shared = 0
    recorded = max(recorded_time(path, known) or 0, shared)
    return max(default, factor * recorded) if recorded > 0 else default


PACE_PREFIX = "harness_proof_pace_"
STALE_PACE_S = 86400  # no proof run lasts a day, so an older pace file has no reader left


def pace_path(uid):
    """Where one run's workers share their pace: a file named by the run's uid (xdist's
    `PYTEST_XDIST_TESTRUNUID`), so two runs on the machine never mix ratios. `None` for a run with no uid."""
    return os.path.join(tempfile.gettempdir(), "%s%s.txt" % (PACE_PREFIX, uid)) if uid else None


def sweep_paces(folder=None):
    """Removes the pace files of runs that have ended (older than `STALE_PACE_S`), since each run leaves one."""
    folder = folder or tempfile.gettempdir()
    cutoff = time.time() - STALE_PACE_S
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith(PACE_PREFIX) and entry.name.endswith(".txt"):
            try:
                if entry.stat().st_mtime < cutoff:
                    os.remove(entry.path)
            except OSError:
                pass  # a peer swept it first, or it is open elsewhere: the next run tries again


def _appended(path):
    """The ratios a peer worker appended. Read on every call, since a proof's deadline is re-read while it runs.
    A last line with no newline is one a peer is still writing, and is not a ratio yet."""
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return []
    ratios = []
    for line in text.splitlines(keepends=True):
        if not line.endswith("\n"):
            break
        try:
            ratios.append(float(line))
        except ValueError:
            continue
    return ratios


def factor_of(ratios):
    """The pace a list of elapsed-over-recorded ratios names: their median, never below 1. No ratio yet (a run
    whose proofs have not finished) is a pace of 1, so every proof keeps its own base deadline."""
    if not ratios:
        return 1.0
    ordered = sorted(ratios)
    mid = len(ordered) // 2
    return max(1.0, ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2)


class LivePace:
    """How much slower than recorded this run's passing proofs ran: the median of elapsed over recorded seconds,
    never below 1. A proof's deadline stretches by it while the proof runs, so load that most proofs of the run
    share does not time one out, and a proof slower than its peers still does. Load that hits only some proofs
    moves the median little, so those proofs can time out.

    With `path` (`pace_path`), every worker of the run shares one file: each pass appends its ratio there and a
    proof still running reads the median of all of them. A pass is counted once, from the file when it reached
    the file, else from memory; with no path the pace is this process's own passes."""

    def __init__(self, path=None):
        self._lock = threading.Lock()
        self._ratios = []
        self._path = path

    def reset(self):
        with self._lock:
            self._ratios = []

    def observe(self, elapsed, recorded):
        if not (recorded and recorded > 0 and elapsed > 0):
            return
        if self._path:
            try:
                with open(self._path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write("%.6f\n" % (elapsed / recorded))
                return
            except OSError:
                pass  # an unwritable pace file keeps this pass in memory, for this worker alone
        with self._lock:
            self._ratios.append(elapsed / recorded)

    def factor(self):
        with self._lock:
            ratios = list(self._ratios)
        return factor_of(ratios + _appended(self._path))
