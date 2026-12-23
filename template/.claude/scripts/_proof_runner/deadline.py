"""Where a proof's recorded time lives, shared by both callers: `scripts/harness_tests.py` for a local run and the
pytest bridge (`tests/conftest.py`) for the main check.

A proof's time limit is one flat number (`attempt.DEFAULT_TIMEOUT`) that exists to end a proof that never finishes. It is
no estimate of how long a proof takes: a bound computed from recorded passes, a per-proof cap or the run's load ended
proofs that were only slow. The recorded durations order the start and fill `--tiers`, and bound nothing.
"""
import ctypes
import json
import os
import sys

import _git_run
from _hook_state import read_json_salvage, update_json_locked

DURATIONS = "proof_durations.json"

_COMMON_DIRS = {}  # {claude dir: its repository's common git dir}
COMMON_DIR_KEY = "HARNESS_GIT_COMMON_DIR"  # JSON [claude dir, common dir]: the first answer of a run, for its children
_REDIRECTS = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")  # move a repository without moving a folder


def keep_awake():
    """Ask Windows not to idle-sleep while the calling thread lives: a proof's limit is wall-clock time, so a sleep
    mid-proof reads as a timeout. Call it from the main thread. The display still turns off and locks, and a lid
    close or the power button still sleeps the machine. Returns whether Windows took the request."""
    if sys.platform != "win32":
        return False
    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint32(0x80000001)))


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
    proof, so a pass recorded in one worktree orders the next run in any other. The common dir is asked of git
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
    with no recorded run (a fresh clone, a hosted runner)."""
    return read_json_salvage(durations_path(claude_dir, override))


def record_pass(claude_dir, path, seconds):
    """Keeps a whole proof's passing `seconds`: the start order and `--tiers` read them."""
    name = os.path.basename(path)

    def update(state):
        state[name] = round(seconds, 1)
        receipts = state.get("__last_passes__")
        if isinstance(receipts, dict):
            receipts.pop(name, None)  # an older receipt would outrank this pass in `recorded_time`
    update_json_locked(durations_path(claude_dir), update)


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
