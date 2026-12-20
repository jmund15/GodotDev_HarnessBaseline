#!/usr/bin/env python3
"""The main check: proves each range landed on `main`, and the whole tree nightly, and records the verdict as rows on the
`main-check-state` branch.

    python3 .claude/scripts/main_check.py close    [--run-id ID] [--dispatched | --full] [--cap-minutes M]
    python3 .claude/scripts/main_check.py gate     [--run-id ID] [--cap-minutes M]
    python3 .claude/scripts/main_check.py finalize [--run-id ID]
    python3 .claude/scripts/main_check.py --rows [--session ID] [--repo PATH]
    python3 .claude/scripts/main_check.py --status [--repo PATH]

`.github/workflows/main_check.yml` runs the three stages as one job on the self-hosted runner, in the detached worktree
`.claude/worktrees/main-check`, after each land; `.github/workflows/main_check_full.yml` runs `close --full`, `gate` and
`finalize` there each night, in the same concurrency group. Each stage keeps its records under `.claude/scratch/main_check/<run-id>/`, so
`finalize` reads only its own run's records. A stage ends 0 when it recorded what it found (a red is data); it ends
nonzero when it could not do its job, and `finalize` ends nonzero when the run reached no verdict.

close     Fetches `origin/main` and the state branch, resets the worktree to the tip, updates its submodules to the
          tip's gitlinks, writes the run's start to the state, and runs the project's pytest. A land's close runs the
          range's proofs (`harness_tests.range_selection` from `checkedTo` to the tip, with each proof this platform's
          open rows name), over `.claude/tests` with the selection in a targets file (`targets_path`); it widens to all of `.claude/tests` on a hub,
          a code module that binds no proof, an empty pass store, a failed selection, or a dispatched run. `--full` is the
          nightly pass: all of `.claude/tests` at the tip, which proves the range from `checkedTo` to it, and a tip
          already proved in full is skipped with nothing written. A full pass selects every proof a range pass would, so
          `gate` and `finalize` treat that range exactly as a land's stages do. The record's `pass` is `range` or `full`, and `selection` its counts and reasons.
          Each pass runs (`pytest -n $MAIN_CHECK_WORKERS`, half the machine's logical cores when the env sets none (`close_workers`), then
          the tip's `proof_serial` proofs alone; each pass first holds its machine lanes, `close_lanes`) with a junit file, at the priority the close was started at and in the width
          that leaves the sessions sharing the machine the other half, printing each pass's command and its exit with its last line. Beside each pass a probe
          at the same priority records the seconds the probe was held off the CPU, by higher-priority work or equal-priority load (`starvation_probe`;
          the close record's `starved`, per pass): a wall-clock bound in any proof of that pass ran that much short. The record's `laneWait` keeps the seconds the close queued for its lanes before the first pass, and the seconds per queue phase. The junit file becomes the close
          record: a file with a failing case is a red proof row (its first failing line, or `timeout` for a case that
          outran its bound), and each `proof_quarantine` entry prints with its cause and its result. A red never stops
          another test and nothing is retried or bisected, so a row carries no culprit commit. The run is killed at
          90% of the cap and then has no verdict.
          Pass reuse (`HARNESS_MAIN_CHECK` names the tip, so the bridge keys rows to it): a bridged `.py`/`.js`/`.mjs`
          proof whose observed inputs and launch profile are byte-identical to a pass an earlier main check recorded at
          an ancestor tip is reported as reused, naming that tip and run, and the verify rate `MAIN_CHECK_REUSE_VERIFY`
          (owned by `_proof_runner/evidence.py`) samples one in that many to run anyway; a sampled red evicts the pass
          and is a `reuse-escape` row. Native pytest files,
          `.sh`/`.ps1`, `proof_serial`, `proof_quarantine` and every proof whose inputs moved always run. A checkout
          with changes the tip does not hold (`HARNESS_NO_PASS_CACHE`) turns reuse off and the record says why.
gate      Runs the project's `gate_cadence.main` command (`tools/adaptation.py`; absent: no gate, never owed) when the
          range owes it (`gate_owed`) or the run was dispatched. Exit 0 passes; exit 1 fails and names each failed
          test as a `FAILED_TEST=<id>` stdout line, and a fail naming none is no verdict; an exit in `retry_exits`
          is rerun once before it is recorded; any other exit is no verdict. A fail is never rerun. A gate may also print
          a `PASSED_TEST=<id>` stdout line for each test it saw pass (not echoed to the job log): on exit 0, or on a fail naming
          its failed tests, finalize clears each open gate row whose id such a line names and no `FAILED_TEST=` line does. A test
          the run did not run or reach prints no line, so its row stays open, even on exit 0 (a land's gate may run only the
          specs its range affects). A gate that prints no `PASSED_TEST=` line at all clears every open gate row on exit 0 and none on a fail.
finalize  Moves `checkedTo` to the tip on every close that finished, green or red, once the reds
          have their open rows, and when an owed gate passed or failed naming its failed tests. Only a
          close that did not finish (killed, superseded, a checkout or submodule fault) or an owed gate with no
          verdict leaves it, and `run.outcome` says so. A finished full pass also moves `full.checkedTo` and `full.at`;
          a nightly run moves `checkedTo` by the same rule, because its full pass proved every proof the range would. It also reads the baseline repo's Linux lanes for the
          commit `baseline.lock.json`'s `synced_commit` names, and records each red proof as a `platform: linux`
          row (`read_baseline_source`). It then writes rows and pushes `main_check.json` to `main-check-state` with
          `--force-with-lease`,
          rereading the remote state and reapplying the result once when the lease is lost.
--rows    Prints the open rows of the local `origin/main-check-state` ref (fetch it first), no network, grouped by
          `cause` (a row without one is unclassified), each with the `pass` that found it, under `next_steps`: RED_NEXT when a row this machine reruns is open and LINUX_NEXT when a `lane_only` one is.
--status  Prints the health line of that ref (`status()`), or nothing when it is clean and current: the land runs'
          lag first, then the full pass's (`full_status`).

State file `main_check.json` (version 1): `checkedTo`; `run` (id, start, liveUntil, end, stage, outcome, detail,
wall, pass); `full` (checkedTo, at, and the nightly's run); `sources.baselineLinux` (readAt, status ok, pending, unreadable or none, reason, pendingSha); `rows` (name,
kind proof or gate, platform windows, linux or macos, commit, session, firstLine, firstSeen, clearedAt, clearedBy,
cause, pass range or full; a row without one predates range passes and came from a full one). A linux row's `commit` is the baseline commit its run proved, and it clears only on a successful baseline run,
never by its absence from a red one's failures. A `cause` proves only what it names: a
`timeout` row is a proof with a case that outran its bound, a `crash` row one whose worker died; neither names a
commit, and no Windows proof row does (the close runs no bisect); a red row's `session` is the one session that landed the whole range, else null. A row with no cause is unclassified until the fixer classifies it. Times are UTC ISO-8601 seconds. `outcome` is green, red or
no-verdict. A row is open while `clearedAt` is null and stays 30 days after it clears.
"""
import argparse
import calendar
import collections
import contextlib
import copy
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import time
from xml.etree import ElementTree

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "hooks"))
from _bounded_run import ProcessTree  # noqa: E402
from _hook_state import stat_present  # noqa: E402
from _checkout_root import harness_root  # noqa: E402
from _git_run import run as git_run  # noqa: E402
from _msys import resolve_argv  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "tools"))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "scripts"))
import adaptation  # noqa: E402
import baseline_linux_preview as ci_report  # noqa: E402
import gate_cadence  # noqa: E402
import machine_slots  # noqa: E402
from _proof_runner import deadline as _deadline, excerpt as _excerpt  # noqa: E402

REMOTE = "origin"
STATE_BRANCH = "main-check-state"
STATE_FILE = "main_check.json"
STATE_REF = "refs/remotes/%s/%s" % (REMOTE, STATE_BRANCH)
ORIGIN_MAIN = "refs/remotes/%s/main" % REMOTE
# The next step on a red, printed only with one (`--rows` and `tools/land_watch.py`'s red line).
RED_NEXT = ("Rerun each red proof through `python3 .claude/scripts/harness_tests.py --proofs-for <proof file name from its row>` and judge it "
            "by `change_control` §A red on main; a red that clears later with no input change is flaky: fix it, "
            "never wait it out.")
# A `linux` row's next step, printed in place of RED_NEXT for it: a local rerun passes, which RED_NEXT reads as flaky.
LINUX_NEXT = ("A `linux` row is a red in the shared baseline's Linux CI lanes, which no local run reproduces; its commit is "
              "the baseline sha. Read the failures of the newest run on the baseline's main (`gh run list --repo "
              "<baseline.lock.json baseline_repo> --workflow baseline.yml --branch main`, then `gh run view <id> "
              "--log-failed`): those are the live reds, since a linux row clears only on a green run. Fix the proof or "
              "file here, then confirm it on the next publish's PR lanes or with `baseline_linux_preview.py`.")
WORKFLOW = ".github/workflows/main_check.yml"
WORKFLOW_FULL = ".github/workflows/main_check_full.yml"
DEFAULT_CAP_MINUTES = 360
DEADLINE_SHARE, KILL_SHARE = 0.90, 0.97
GATE_ATTEMPTS = 2
ROW_KEEP_DAYS = 30
FULL_STALE_S = 30 * 3600  # the nightly cadence plus a delayed or queued start
RUN_DIR_KEEP_DAYS = 14
RETRY_SLEEP_S = 3
FIRST_LINE_MAX = 300
BASELINE_WORKFLOW = "baseline.yml"
GH_READ_TIMEOUT_S = 60

HARNESS_PATH = re.compile(r"^\.claude/|^\.github/|\.md$|^\.gitignore$|^\.searchignore$", re.IGNORECASE)
# A line that names a red: the shared failure-marked line (`excerpt.FAILURE_LINE`, which holds pytest's forms) or, broader than
# the report's keep-set, any line that mentions an error or exception, such as a dotted `subprocess.CalledProcessError:`.
FAILURE_MARK = re.compile(r"^(FAIL|not ok)\b|Error|Exception", re.IGNORECASE)
CLOSE_ECHO = re.compile(r"^(FAILED |ERROR |QUARANTINE )")
PROOF_FILE = re.compile(r"^(?:test_.+|.+_test)\.(?:py|js|mjs|sh|ps1)$")
TIMEOUT_LINE = re.compile(r"TIMEOUT after \d+s")
CRASH_LINE = re.compile(r"worker '\S+' crashed while running")
CAUSE_LINES = {"timeout": TIMEOUT_LINE, "crash": CRASH_LINE}  # a case that outran its bound, in the order a red is classified
CLOSE_TESTS = ".claude/tests"
GATE_STREAM = ("STAGE", "FAILED_TEST", "VERDICT", "BUSY", "WAIT", "LOCKED")
GATE_PROJECT_STREAM = ("BUILD", "IMPORT_GATE", "SUITE", "BATCH", "DIAGNOSE", "DETAIL", "GATE_ERROR", "TREE_CHANGED", "MANIFEST",
                       "TOTAL", "LOCKWAIT")
GATE_ECHO = re.compile("^(%s)" % "|".join(GATE_STREAM + GATE_PROJECT_STREAM))
FAILED_TEST_LINE = re.compile(r"^FAILED_TEST=(.+)$", re.MULTILINE)
PASSED_TEST_LINE = re.compile(r"^PASSED_TEST=(.+)$", re.MULTILINE)
PLAYWRIGHT_ID = re.compile(r"^(\[[^\]]+\] \u203a ([^\u203a:]+?)):\d+:\d+ \u203a ")
VITEST_ID = re.compile(r"^(\S+) > ")
CAUSE_LINE = re.compile(r"INTERNALERROR|\bERROR\b|[Ee]rror")
GHA_LINE_PREFIX = re.compile("^[^\\t]*\\t[^\\t]*\\t\\ufeff?\\d{4}-\\d\\d-\\d\\dT[\\d:.]+Z ?")


class StateError(RuntimeError):
    """The state branch is missing, unreadable or malformed."""


class GitError(RuntimeError):
    pass


def say(message):
    print("main_check: " + message, flush=True)


def iso(seconds=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if seconds is None else seconds))


def parse_iso(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def platform_name():
    return {"win32": "windows", "linux": "linux", "darwin": "macos"}.get(sys.platform, sys.platform)


def lane_only(row):
    """A `linux` row read off Linux: only the baseline's Linux lanes rerun it. On Linux it is this machine's own row."""
    return row.get("platform") == "linux" and platform_name() != "linux"


def next_steps(rows):
    """The next-step lines for open `rows`: RED_NEXT when one reruns here, LINUX_NEXT when one is `lane_only`."""
    return ([RED_NEXT] if any(not lane_only(row) for row in rows) else []) + (
        [LINUX_NEXT] if any(lane_only(row) for row in rows) else [])


def git_try(repo, *args, input=None):
    """The GitResult of a git call. `input` goes in as bytes: a text-mode pipe would turn its newlines into CRLF
    on Windows, which breaks the byte counts of a `git fast-import` stream. No fixed cap: this check fetches, checks
    out the landed tree and updates submodules, and each cost grows with the repository."""
    return git_run(args, cwd=str(repo), input=b"" if input is None else input.encode("utf-8"), timeout=None)


def git(repo, *args, input=None):
    """The stdout of a git call that must succeed; GitError names the call and its stderr otherwise."""
    result = git_try(repo, *args, input=input)
    if result.returncode != 0:
        raise GitError("git %s failed (%d): %s" % (args[0], result.returncode, (result.err_text or result.text).strip()))
    return result.text.strip()


def remote_git(repo, *args, tries=3):
    """A call that reaches the remote: a dropped connection (exit 128) is retried; a rejection (exit 1) is returned."""
    for attempt in range(1, tries + 1):
        result = git_try(repo, *args)
        text = result.err_text + result.text
        gone = "couldn't find remote ref" in text or "did not contain" in text
        if result.returncode in (0, 1) or attempt == tries or gone:
            return result
        say("retry git %s (try %d of %d)" % (args[0], attempt + 1, tries))
        time.sleep(RETRY_SLEEP_S)


def write_json(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=1)
        fh.write("\n")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def repo_root(arg):
    return os.path.abspath(arg) if arg else harness_root()


def runs_root(repo):
    return os.path.join(repo, ".claude", "scratch", "main_check")


def run_dir(repo, run_id):
    return os.path.join(runs_root(repo), run_id)


def record(repo, run_id, name):
    return read_json(os.path.join(run_dir(repo, run_id), name + ".json"))


def put_record(repo, run_id, name, doc):
    write_json(os.path.join(run_dir(repo, run_id), name + ".json"), dict(doc, runId=run_id))


def sweep_run_dirs(repo, keep):
    root = runs_root(repo)
    if not os.path.isdir(root):
        return
    cutoff = time.time() - RUN_DIR_KEEP_DAYS * 86400
    for path, st in stat_present(e.path for e in os.scandir(root) if e.is_dir() and e.name != keep):
        if st.st_mtime < cutoff:
            shutil.rmtree(path, ignore_errors=True)


def settings_env(repo):
    """The environment the runner service lacks: the `env` blocks of the user, project and local Claude settings
    (later overriding earlier) and the HOME that Git Bash sets, as the old land runner gave its close."""
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or repo
    env = dict(os.environ)
    for path in (os.path.join(home, ".claude", "settings.json"), os.path.join(repo, ".claude", "settings.json"),
                 os.path.join(repo, ".claude", "settings.local.json")):
        doc = read_json(path)
        block = doc.get("env") if isinstance(doc, dict) else None
        if isinstance(block, dict):
            env.update({key: str(value) for key, value in block.items()})
    env.setdefault("HOME", home)
    return env


def close_workers(env):
    """The pytest width of the close's parallel pass: `MAIN_CHECK_WORKERS` when the env sets it, else half the
    machine's logical cores (never below 1). The half is a stand-in for D2's width trial (`work/overhaul/
    speed-round-2026-11-27.md`), which measures the width in a quiet window and replaces this default. Passes run at
    their caller's priority, since a lower one is starved whenever other work fills the cores and every proof that
    decides on a wall-clock bound then turns red; the width is what leaves the sessions part of the machine."""
    return env.get("MAIN_CHECK_WORKERS") or str(max(1, (os.cpu_count() or 2) // 2))


# A slice of the probe's own CPU work that took this much more wall than CPU was held off the CPU, by higher-priority
# work or equal-priority load. The slice outlasts the priority boost a waking thread gets, so the probe reads what a
# CPU-bound proof gets, not what a sleeper gets.
STALL_S = 1.0
_PROBE = """import sys, time
with open(sys.argv[1], 'a', encoding='utf-8') as out:
    out.write('start %.1f\\n' % time.time()); out.flush()
    stop = time.monotonic() + float(sys.argv[2])
    while time.monotonic() < stop:
        wall, cpu = time.monotonic(), time.thread_time()
        while time.thread_time() - cpu < 0.1: pass
        held = time.monotonic() - wall - (time.thread_time() - cpu)
        out.write('%.1f %.2f\\n' % (time.time(), held)); out.flush()
        time.sleep(0.4)
"""


@contextlib.contextmanager
def starvation_probe(path, cap_seconds):
    """For the block, a child at the priority the pass runs at (this process's, which the pass inherits) that does 0.1 s of CPU work every half
    second and appends to `path` each slice's end time and the wall it ran past its CPU: the seconds a probe
    at the pass's priority was held off the CPU, by higher-priority work or equal-priority load, which no proof's own
    deadline sees. Once the child is gone the
    block appends `end <time>`, so a stall still open when the pass ended is read too (`starvation`). The child
    ends by itself after `cap_seconds`, the pass's own deadline, so one whose parent was killed outside the `finally`
    does not run on."""
    proc = subprocess.Popen([sys.executable, "-c", _PROBE, path, str(cap_seconds)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield
    finally:
        proc.kill()
        proc.wait()
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("end %.1f\n" % time.time())


def starvation(path):
    """`{"stalls", "seconds", "longest"}` over the probe's slices held STALL_S or more, plus the gap from its last
    slice (or its start) to its `end` when that gap reaches STALL_S: a probe held off the CPU until the pass ended.
    None when the probe never started (no file, or no start line), since a probe that never ran measured nothing.
    A row it cannot parse is skipped."""
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [row.split() for row in fh.read().splitlines()]
    except OSError:
        return None
    marks, held = {}, []
    last = None
    for parts in rows:
        try:
            if len(parts) == 2 and parts[0] in ("start", "end"):
                marks[parts[0]] = float(parts[1])
                last = marks["start"] if parts[0] == "start" else last
            elif len(parts) == 2:
                at, late = float(parts[0]), float(parts[1])
                last = at
                if late >= STALL_S:
                    held.append(late)
        except ValueError:
            continue
    if "start" not in marks:
        return None
    if "end" in marks and last is not None and marks["end"] - last >= STALL_S:
        held.append(round(marks["end"] - last, 2))
    return {"stalls": len(held), "seconds": round(sum(held), 2), "longest": max(held, default=0.0)}


def load_summary(wall_s, before, after, pass_cpu_s, cores, alive=None):
    """What the machine was doing around one pass, from the machine's cumulative `(busy, total)` CPU time before
    and after it (`machine_slots.cpu_read`) and the CPU the pass's own tree used: the machine's busy share, the
    pass's cores, the cores that ran outside it (Defender, an indexer, a peer's work, a leftover process), and
    `alive`, `machine_slots.running_across`'s images for that outside load, so a crowded pass names what crowded
    it. A reading the platform does not give is None, never zero, so a slow close that could not be read says so."""
    busy = None
    if before and after and after[1] > before[1]:
        busy = (after[0] - before[0]) / (after[1] - before[1])
    pass_cores = None if pass_cpu_s is None or wall_s <= 0 else pass_cpu_s / wall_s
    outside = None if busy is None or pass_cores is None else max(0.0, busy * cores - pass_cores)
    rounded = lambda value, places: None if value is None else round(value, places)  # noqa: E731
    summary = {"cores": cores, "wall_s": round(wall_s, 1), "machine_busy": rounded(busy, 3),
               "pass_cores": rounded(pass_cores, 2), "outside_cores": rounded(outside, 2)}
    if alive:
        summary["outside_alive"] = alive
    return summary


def load_line(load):
    """`load_summary` as the pass's exit-line suffix."""
    if not load or load.get("machine_busy") is None or load.get("pass_cores") is None:
        return "load: unreadable"
    line = "load: machine %d%% busy, the pass %.1f cores, outside it %.1f of %d cores" % (
        round(load["machine_busy"] * 100), load["pass_cores"], load["outside_cores"], load["cores"])
    if load.get("outside_alive"):
        line += " (running across the pass: %s)" % machine_slots.running_text(load["outside_alive"])
    return line


def run_logged(cmd, *, cwd, env, log_path, echo, cap_seconds, load=None):
    """(returncode or None when the cap ended it, output). Every line of the log that `echo` matches streams to
    stdout as it appears; the process tree ends with the cap. A `load` dict is filled with `load_summary` of the run."""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    shown = 0

    def stream(final=False):
        nonlocal shown
        with open(log_path, "rb") as fh:
            fh.seek(shown)
            chunk = fh.read()
        end = len(chunk) if final else chunk.rfind(b"\n") + 1
        for line in chunk[:end].decode("utf-8", "replace").splitlines():
            if echo.match(line):
                print("  " + line, flush=True)
        shown += end

    with open(log_path, "wb") as sink:
        processes = machine_slots.process_cpu() if load is not None else None
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=(os.name != "nt"))
        tree = ProcessTree(proc)
        began = time.monotonic()
        machine = machine_slots.cpu_read()
        try:
            while True:
                try:
                    code = proc.wait(timeout=2)
                    break
                except subprocess.TimeoutExpired:
                    stream()
                    if time.monotonic() - began >= cap_seconds:
                        code = None
                        break
            if load is not None:
                wall = time.monotonic() - began
                load.update(load_summary(wall, machine, machine_slots.cpu_read(), tree.cpu_seconds(),
                                         os.cpu_count() or 1,
                                         machine_slots.running_across(processes, machine_slots.process_cpu(), wall)))
        finally:
            tree.end()
    stream(final=True)
    with open(log_path, encoding="utf-8", errors="replace") as fh:
        return code, fh.read()


def parse_job_minutes(text):
    """The job-level `timeout-minutes` of the workflow text (four-space indent), else GitHub's job default."""
    found = re.search(r"^    timeout-minutes:\s*(\d+)\s*$", text, re.MULTILINE)
    return int(found.group(1)) if found else DEFAULT_CAP_MINUTES


def job_minutes(repo, tip, workflow=WORKFLOW):
    return parse_job_minutes(git_try(repo, "show", "%s:%s" % (tip, workflow)).text)


# ---- the gate-owed predicate (ported from the old land runner's `LAND stage=gate` branch) --------------------------

def gate_declaration(repo):
    """(`gate_cadence.main` of the repo's adaptation files, why it is unusable): (None, None) when the project declares
    no gate, (None, reason) when it declares one the validator rejects."""
    main = adaptation.get(os.path.join(repo, ".claude"), "gate_cadence").get("main")
    if main is None:
        return None, None
    errors = gate_cadence.errors({"main": main})
    return (None, "gate_cadence." + "; ".join(errors)) if errors else (main, None)


def gate_outputs(repo):
    main, _problem = gate_declaration(repo)
    return tuple(p.lower() for p in (main or {}).get("outputs", []))


def paths_owe_gate(changed, attribute_lines, outputs=()):
    """True when a changed path outside the harness set (`.claude/`, `.github/`, Markdown, the root `.gitignore` and
    `.searchignore`, which no build or test reads) and outside the gate's declared outputs exists. A `.gitattributes` edit
    whose every changed line names a `.claude/` pattern changes no byte a build checks out."""
    attrs_harness_only = all(line.startswith(".claude/") for line in attribute_lines)
    for path in changed:
        if HARNESS_PATH.search(path) or path.lower() in outputs:
            continue
        if path == ".gitattributes" and attrs_harness_only:
            continue
        return True
    return False


def diff_owes_gate(repo, older, newer):
    changed = [p for p in git(repo, "diff", "--name-only", "--no-renames", "-z", older, newer).split("\0") if p]
    attrs = []
    if ".gitattributes" in changed:
        for line in git(repo, "diff", "-U0", older, newer, "--", ".gitattributes").splitlines():
            if line[:1] in "+-" and not line.startswith(("+++", "---")):
                body = line[1:].strip()
                if body and not body.startswith("#"):
                    attrs.append(body)
    return paths_owe_gate(changed, attrs, gate_outputs(repo))


def gate_owed(repo, range_start, tip, dispatched=False):
    """(owed, reason): a dispatched run owes the gate on any tree; else the range changes a path the gate covers."""
    if dispatched:
        return True, "dispatched run"
    if diff_owes_gate(repo, range_start, tip):
        return True, "range changes a path outside the harness set"
    return False, "range changes only harness paths and the gate's declared outputs"


def non_harness_commit(repo, range_start, tip):
    """The range's one commit that owes the gate, else None."""
    owing = []
    for commit in git(repo, "rev-list", "--first-parent", "%s..%s" % (range_start, tip)).split():
        parent = git_try(repo, "rev-parse", commit + "^1").text.strip()
        if parent and diff_owes_gate(repo, parent, commit):
            owing.append(commit)
    return owing[0] if len(owing) == 1 else None


def session_of(repo, commit):
    if not commit:
        return None
    out = git_try(repo, "show", "-s", "--format=%(trailers:key=Claude-Session,valueonly)", commit).text
    return next((line.strip() for line in out.splitlines() if line.strip()), None)


def range_session(repo, range_start, tip):
    """The one session that landed every claimed commit of the range, else None. The close runs no bisect, so a red belongs
    to a session only when no other session landed beside it. A commit with no trailer (a cherry-picked delegate commit)
    claims no session and never hides the red from the one that landed the rest. One `log` reads every commit's
    trailer, each record opening with a NUL."""
    out = git_try(repo, "log", "--format=%x00%(trailers:key=Claude-Session,valueonly)", "%s..%s" % (range_start, tip)).text
    sessions = {next((line.strip() for line in record.splitlines() if line.strip()), None)
                for record in out.split("\0")[1:]} - {None}
    return sessions.pop() if len(sessions) == 1 else None


# ---- the state branch --------------------------------------------------------------------------------------------

def parse_state(text):
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise StateError("unreadable: %s" % exc)
    if not (isinstance(doc, dict) and isinstance(doc.get("checkedTo"), str) and isinstance(doc.get("rows"), list)):
        raise StateError("unreadable: no checkedTo or rows")
    return doc


def load_state(repo, with_main=False):
    """(sha, doc, main) of the remote state branch after one fetch; with `with_main` the same fetch takes `main` too and
    `main` is its sha, else None. StateError when the state branch is missing or malformed; GitError when the fetch
    fails otherwise."""
    branches = ("main", STATE_BRANCH) if with_main else (STATE_BRANCH,)
    refs = ["refs/remotes/%s/%s" % (REMOTE, branch) for branch in branches]
    result = remote_git(repo, "fetch", "-q", REMOTE, *("+refs/heads/%s:%s" % pair for pair in zip(branches, refs)))
    if result.returncode != 0:
        if "couldn't find remote ref refs/heads/" + STATE_BRANCH in result.err_text:
            raise StateError("no state branch %s on %s: S1m seeds it" % (STATE_BRANCH, REMOTE))
        raise GitError("git fetch %s failed: %s" % (" ".join(branches), result.err_text.strip()))
    shas = git(repo, "rev-parse", *refs).split()
    return shas[-1], parse_state(git(repo, "show", "%s:%s" % (shas[-1], STATE_FILE))), shas[0] if with_main else None


def state_commit(repo, parent, doc):
    """The sha of a commit on `parent` whose tree is the parent's with `doc` as the state file, so the branch's other
    files (the monthly `mechanism_census.json`) survive each write, from one `fast-import`: its
    working ref is reset to nothing before the import ends, so no ref is left behind. Author and committer are
    main-check at the local time and offset, as `commit-tree` writes them."""
    text, message = json.dumps(doc, indent=1) + "\n", "main check state\n"
    now = int(time.time())
    offset = (time.localtime(now).tm_gmtoff or 0) // 60
    who = "main-check <main-check@localhost> %d %s%02d%02d" % (now, "-" if offset < 0 else "+", abs(offset) // 60,
                                                              abs(offset) % 60)
    ref = "refs/main-check/state-commit"
    stream = ("commit {ref}\nmark :1\nauthor {who}\ncommitter {who}\ndata {mlen}\n{message}from {parent}\n"
              "M 100644 inline {file}\ndata {tlen}\n{text}\nget-mark :1\nreset {ref}\nfrom {null}\n\n").format(
        ref=ref, who=who, mlen=len(message.encode("utf-8")), message=message, parent=parent, file=STATE_FILE,
        tlen=len(text.encode("utf-8")), text=text, null="0" * len(parent))
    return git(repo, "fast-import", "--quiet", input=stream)


def update_state(repo, mutate, held=None):
    """Applies `mutate` (a pure function of the state) to the remote state and pushes it with a lease on the sha it
    read. `held` is a (sha, doc) this run already read, which the first try uses in place of a fresh read. A lost lease
    rereads the remote state and reapplies once more; a second loss raises."""
    for attempt in (1, 2):
        old, doc = held if attempt == 1 and held else load_state(repo)[:2]
        new = mutate(copy.deepcopy(doc))
        commit = state_commit(repo, old, new)
        result = remote_git(repo, "push", "-q", "--force-with-lease=refs/heads/%s:%s" % (STATE_BRANCH, old), REMOTE,
                            "%s:refs/heads/%s" % (commit, STATE_BRANCH))
        if result.returncode == 0:
            return new
        say("state push rejected (try %d of 2): %s" % (attempt, " ".join(result.err_text.split())[-200:]))
    raise StateError("the state push lost its lease twice")


def open_row(row):
    return row.get("clearedAt") is None


def has_open_row(rows, name, platform, first_line=None):
    """True when an open row of this platform names `name`; with `first_line`, only one whose line matches."""
    return any(open_row(r) and r.get("name") == name and r.get("platform") == platform
               and (first_line is None or r.get("firstLine") == first_line) for r in rows)


# ---- stage close -------------------------------------------------------------------------------------------------

def tracked_proofs(repo, tip):
    """{proof file name: path} the tip tracks in the tests folder and its `floor/` folder."""
    listing = git(repo, "ls-tree", "-r", "--name-only", tip, "--", CLOSE_TESTS).splitlines()
    return {os.path.basename(path): path for path in listing
            if os.path.dirname(path) in (CLOSE_TESTS, CLOSE_TESTS + "/floor") and PROOF_FILE.match(os.path.basename(path))}


def checkout_reuse(repo):
    """Why pass reuse is off for this close, or None when the checkout is exactly the landed tree (D6). A tracked
    file the checkout modified, or a submodule not at the tip's gitlink, means the proofs would read bytes the tip
    does not hold, and an unreadable checkout is unknown. Ignored and untracked files are the close's own exhaust,
    not input: the status read drops untracked files (`--untracked-files=no`), so one never turns reuse off."""
    try:
        dirty = git(repo, "status", "--porcelain", "--untracked-files=no").splitlines()
        subs = git_try(repo, "submodule", "status").text.splitlines() \
            if os.path.exists(os.path.join(repo, ".gitmodules")) else []
    except GitError as exc:
        return "the checkout could not be read: %s" % exc
    off = [line for line in subs if line[:1] in "-+U"]
    if dirty:
        return "the checkout holds changes the tip does not: %s" % "; ".join(dirty[:3])
    if off:
        return "a submodule is not at the tip's gitlink: %s" % "; ".join(off[:3])
    return None


def case_marks(case):
    """The junit `properties` of one test case: the reuse facts `conftest` writes (`reused`, `reuse_verify`,
    `unobserved`, `reuse_evict`, `reuse_miss`)."""
    return {prop.get("name"): prop.get("value") or "" for prop in case.iter("property")}


def close_record(junit_paths, head, base, quarantine):
    """The close's record from the junit files of its pytest passes (`-o junit_family=xunit1`, which names each case's
    `file`). `proofs` are the files with a case that ran (a skip proves nothing), `red` the files with a failing or erroring case, each with its first
    failing text; a case that outran its bound names itself (`TIMEOUT after Ns`, or its worker crashing) and the red
    carries that `cause`; a sampled reuse that came back red is a `reuse-escape` (D7). A case marked xfail is a
    quarantined result, never a red: `quarantine` maps each entry of the project's `proof_quarantine` to `failed` or
    `passed`. `reused` is the pass each reused proof stands on ({proof, earnedAt, run}, none of them ran),
    `verified` the sampled would-hit proofs with their outcome {proof: pass|red}, `unobserved` the proofs whose
    profile run recorded no pass, with the reason ({proof: why}), and `un_evicted` the sampled reds whose row the
    store could not delete, with the reason ({proof: why}), and `missed` the proofs the pass cache ran because no row
    held, with the parts that moved ({proof: comma-joined parts, or `no row`})."""
    ran, red, results, reused, verified = set(), {}, {}, [], {}
    unobserved, un_evicted, missed = {}, {}, {}
    for path in junit_paths:
        for case in ElementTree.parse(path).iter("testcase"):
            name = posixpath.basename((case.get("file") or "").replace("\\", "/")) or case.get("name") or "?"
            marks = case_marks(case)
            bad = case.find("failure") if case.find("failure") is not None else case.find("error")
            skipped = case.find("skipped")
            xfailed = skipped is not None and skipped.get("type") == "pytest.xfail"
            if "reused" in marks and bad is None and skipped is None:
                earned, _, run = marks["reused"].partition(":")
                reused.append({"proof": name, "earnedAt": earned or None, "run": run or None})
                continue
            if "reuse_verify" in marks:
                verified[name] = marks["reuse_verify"]
            if "unobserved" in marks:
                unobserved[name] = marks["unobserved"]
            if "reuse_evict" in marks:
                un_evicted[name] = marks["reuse_evict"]
            if "reuse_miss" in marks:
                missed[name] = marks["reuse_miss"]
            if skipped is None:
                ran.add(name)
            if name in quarantine:
                results[name] = "failed" if xfailed or bad is not None else results.get(name, "passed")
            if bad is not None and name not in quarantine:
                text = ((bad.get("message") or "") + "\n" + (bad.text or "")).strip()
                cause = next((kind for kind, line in CAUSE_LINES.items() if line.search(text)), None)
                if cause is None and verified.get(name) == "red":
                    cause = "reuse-escape"
                red.setdefault(name, {"proof": name, "detail": text, "cause": cause, "commit": None})
    return {"head": head, "base": base, "ts": time.time(), "verdict": "red" if red else "green",
            "red": sorted(red.values(), key=lambda r: r["proof"]), "proofs": sorted(ran),
            "reused": reused, "verified": verified, "unobserved": unobserved, "un_evicted": un_evicted,
            "missed": missed,
            "quarantine": {name: results.get(name, "not run") for name in quarantine}}


def close_doc(code, text, junits, tip, range_start, quarantine, began, ended, reuse_disabled=None):
    """The `close` record of a run whose last pytest pass ended `code` (None: the cap killed it) with output `text` over
    the junit files of its passes. `record` is None when the run did not finish, which `finalize` reads as no verdict;
    `cause` is the last output line naming an error, else its last line. `reuse` counts the passes the close reused,
    the sampled ones it verified, and why reuse was off when it was (`reuse_disabled`)."""
    finished = code in (0, 1) and all(os.path.exists(path) for path in junits)
    lines = [l for l in text.splitlines() if l.strip()]
    record = close_record(junits, tip, range_start, quarantine) if finished else None
    doc = {"exit": code, "timedOut": code is None, "startedAt": began, "endedAt": ended, "wall": ended - began,
           "record": record,
           "cause": next((l for l in reversed(lines) if CAUSE_LINE.search(l)), lines[-1] if lines else "no output")}
    if record is not None:
        doc["reuse"] = {"hits": len(record["reused"]), "verified": record["verified"], "disabled": reuse_disabled}
    return doc


def reuse_line(reuse, record, saved):
    """The close's `reuse:` line: the passes it reused and the recorded seconds they saved, the sampled ones it
    verified, why reuse was off, and each proof whose run recorded no pass or whose sampled red left its row in the
    store, and why the proofs that ran missed (a tally of the parts that moved) — a count of zero never hides one."""
    line = "reuse: %d reused (%ds recorded), %d verified" % (reuse["hits"], round(saved), len(reuse["verified"]))
    if reuse["disabled"]:
        line += "; disabled: " + reuse["disabled"]
    for label, reasons in (("unobserved", record.get("unobserved") or {}),
                           ("not evicted", record.get("un_evicted") or {})):
        if reasons:
            line += "; %d %s (%s)" % (len(reasons), label, sorted(reasons.items())[0][1])
    missed = record.get("missed") or {}
    if missed:
        parts = collections.Counter(part for why in missed.values() for part in why.split(",") if part)
        tally = ", ".join("%s %d" % (part, n) for part, n in sorted(parts.items(), key=lambda kv: (-kv[1], kv[0])))
        line += "; %d missed (%s)" % (len(missed), tally)
    return line


def quarantine_lines(quarantine, record):
    return ["QUARANTINE %s: %s (cause: %s)" % (name, (record.get("quarantine") or {}).get(name, "not run"), cause)
            for name, cause in sorted(quarantine.items())]


def targets_path(run_folder):
    """The file a range pass names its proofs in, one repository path per line."""
    return os.path.join(run_folder, "close_targets.txt")


def pytest_passes(run_folder, serial, workers, proofs=None):
    """[(command, junit path)] for the close's pytest passes: the parallel pass at `workers` (a count, or `auto`), then
    one pass that runs the tip's `serial` (`proof_serial`) proofs alone: the tests conftest's `--harness-serial` selects
    them, as it does for the baseline CI. `proofs` None is the full pass over the tests folder, with the serial pass when
    `serial` names any proof; a list is a range pass over those proofs, with the serial pass only when it holds a serial
    proof, and no pass when empty. A range pass names the folder once and the conftest keeps what `targets_path` lists
    (`--harness-targets`): pytest rescans the folder once per path argument, and no command line outgrows the OS limit."""
    if proofs is not None and not proofs:
        return []
    base = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "junit_family=xunit1", "-rfE",
            "--continue-on-collection-errors", "--durations=20"]
    targets = ([] if proofs is None else ["--harness-targets=" + targets_path(run_folder)]) + [CLOSE_TESTS]
    alone = bool(serial) if proofs is None else any(posixpath.basename(p) in serial for p in proofs)

    def one(label, *mode):
        junit = os.path.join(run_folder, "close_%s.xml" % label)
        return base + list(mode) + ["--junitxml=" + junit, *targets], junit

    passes = [one("parallel", "-n", workers)]
    return passes + [one("serial", "-p", "no:xdist", "--harness-serial")] * alone


def land_selection(repo, range_start, tip, rows, dispatched):
    """What the land's close runs (`harness_tests.range_selection`'s shape): a dispatched run proves the whole tree, as
    it owes the gate on any tree; else the range's selection, with each proof this platform's open rows name, so a fixed
    row clears at the land that fixed it. The `proof_skip_base_copies` adaptation key enables the base-copy skip. A
    selection that fails proves the whole tree: it never skips."""
    if dispatched:
        return {"pass": "full", "proofs": None, "battery": None, "changed": None, "why": ["dispatched run"]}
    names = sorted({r.get("name") for r in rows if open_row(r) and r.get("kind") == "proof"
                    and r.get("platform") == platform_name() and r.get("name")})
    try:
        import harness_tests
        skip_base_copies = bool(adaptation.get(os.path.join(repo, ".claude"), "proof_skip_base_copies"))
        return harness_tests.range_selection(repo, range_start, tip, also=names,
                                             skip_base_copies=skip_base_copies)
    except Exception as exc:  # noqa: BLE001 - an unanswered selection widens to the whole tree, never to nothing
        return {"pass": "full", "proofs": None, "battery": None, "changed": None,
                "why": ["the range selection failed: %s" % " ".join(str(exc).split())[:300]]}


@contextlib.contextmanager
def close_lanes(commands, deadline, split=None):
    """The machine lanes the close's passes hold (`machine_slots`, the pool every project on this machine shares),
    taken once and returned after the last pass, so no pass queues behind work admitted between passes: the parallel
    pass's worker count, or every lane but the reserve when a serial pass follows, since that pass runs alone. Yields
    the passes' environment additions, which loan the lanes to their proofs so nothing inside queues for one, or None
    when the lanes did not come before `deadline`. `split`, a dict, receives the seconds the take spent per queue phase
    (`machine_slots.take`)."""
    if not commands:
        yield {}
        return
    count = max(machine_slots.pytest_workers(command) or 1 for command in commands)
    if any("--harness-serial" in command for command in commands):
        count = max(count, machine_slots.capacity())
    held = machine_slots.take(False, count, deadline=deadline, notice=True, reserve=False, split=split)
    try:
        yield None if held is None else {"HARNESS_SLOT_BUDGET": "1", "HARNESS_MACHINE_ROOT": machine_slots.machine_root()}
    finally:
        machine_slots.release_all(held)


def pass_line(label, code, out, load=None):
    """A pass's own verdict for the log: its exit (None: the cap killed it) and its last output line, which pytest
    ends on its summary, bare under `-q`, then the load around it (`load_line`) when the pass ran."""
    last = next((l.strip() for l in reversed(out.splitlines()) if l.strip()), "no output")
    line = "pytest %s pass %s: %s" % (label, "killed at its cap" if code is None else "exit %s" % code, last)
    return line if load is None else "%s; %s" % (line, load_line(load))


def with_full(doc, **fields):
    """`doc` with its `full` record (the last full pass: `checkedTo`, `at`, and the nightly's `run`) updated."""
    full = {"checkedTo": None, "at": None, "run": None}
    full.update(doc.get("full") or {})
    full.update(fields)
    return dict(doc, full=full)


def run_close(repo, run_id, dispatched=False, cap_minutes=DEFAULT_CAP_MINUTES, full=False):
    began = time.time()
    sweep_run_dirs(repo, run_id)
    try:
        state_sha, state, tip = load_state(repo, with_main=True)
    except GitError as exc:
        say(str(exc))
        return 1
    except StateError as exc:
        say("state branch: %s" % exc)
        return 3
    kind = "nightly" if full else "land"
    proved_full = (state.get("full") or {}).get("checkedTo")
    if full and proved_full == tip:
        skipped = "the tip %s is already proved in full" % tip[:12]
        put_record(repo, run_id, "start", {"tip": tip, "kind": kind, "skipped": skipped, "startedAt": began,
                                            "ioPriority": IO_PRIORITY})
        say("full pass skipped: " + skipped)
        return 0
    range_start = state["checkedTo"]
    live_until = began + job_minutes(repo, tip, WORKFLOW_FULL if full else WORKFLOW) * 60
    put_record(repo, run_id, "start", {"tip": tip, "rangeStart": range_start, "dispatched": dispatched, "kind": kind,
                                        "startedAt": began, "liveUntil": live_until,
                                        "ioPriority": IO_PRIORITY})
    run = {"id": run_id, "start": iso(began), "liveUntil": iso(live_until), "end": None, "stage": "close",
           "outcome": None, "detail": None, "wall": None}
    try:
        update_state(repo, lambda doc: with_full(doc, run=run) if full else dict(doc, run=run), held=(state_sha, state))
    except (StateError, GitError) as exc:
        say("start write failed, the run goes on: %s" % exc)

    problem, present = None, {}
    try:
        git(repo, "checkout", "-q", "--force", "--detach", tip)
        present = tracked_proofs(repo, tip)
        result = remote_git(repo, "submodule", "update", "-q", "--init", "--recursive")
        if result.returncode != 0:
            problem = "submodule: git submodule update failed: " + (result.err_text or result.text).strip()
        elif not full and git_try(repo, "merge-base", "--is-ancestor", range_start, tip).returncode != 0:
            problem = "checkedTo %s is not an ancestor of origin/main %s" % (range_start[:12], tip[:12])
    except GitError as exc:
        problem = "checkout: %s" % exc
    if problem:
        say(problem)
        put_record(repo, run_id, "close", {"error": problem, "startedAt": time.time(), "endedAt": time.time(), "wall": 0})
        return 1

    env = settings_env(repo)
    reuse_disabled = checkout_reuse(repo)
    if not reuse_disabled and os.environ.get("HARNESS_NO_PASS_CACHE"):
        reuse_disabled = "the caller set HARNESS_NO_PASS_CACHE"
    # The bridge reads these: the tip it proves (a pass from another history never reuses), the run its rows name,
    # and a disable the dirty check above owns.
    env["HARNESS_MAIN_CHECK"] = tip
    env["HARNESS_MAIN_CHECK_RUN"] = run_id
    if reuse_disabled:
        env["HARNESS_NO_PASS_CACHE"] = "1"
        say("reuse disabled: " + reuse_disabled)
    if full:
        selection = {"pass": "full", "proofs": None, "battery": None, "changed": None, "why": ["nightly full pass"]}
    else:
        selection = land_selection(repo, range_start, tip, state["rows"], dispatched)
    skipped = selection.get("skipped") or []
    proofs = selection["proofs"] if selection["pass"] == "range" or skipped else None
    closed = time.time()
    if proofs is None:
        say("close full %s..%s: %s" % (range_start[:12], tip[:12], "; ".join(selection["why"])))
    else:
        if selection["pass"] == "full":
            say("close full, skipped %d: %s" % (len(skipped), "; ".join(selection["why"])))
        else:
            say("close range %s..%s: %d of %d proofs for %d changed paths" % (
                range_start[:12], tip[:12], len(proofs), selection["battery"], selection["changed"]))
        os.makedirs(run_dir(repo, run_id), exist_ok=True)
        with open(targets_path(run_dir(repo, run_id)), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(p + "\n" for p in proofs))
    claude = os.path.join(repo, ".claude")
    quarantine = adaptation.get(claude, "proof_quarantine") or {}
    deadline = began + cap_minutes * 60 * DEADLINE_SHARE
    code, text, junits, starved, loads = 0, "", [], {}, {}
    passes = pytest_passes(run_dir(repo, run_id), adaptation.get(claude, "proof_serial"), close_workers(env), proofs)
    queued, phases = time.time(), {}
    with close_lanes([command for command, _ in passes], deadline, phases) as loan:
        waited = lane_wait = time.time() - queued
        for command, junit in passes:
            label = os.path.basename(junit)[len("close_"):-len(".xml")]
            say("pytest %s pass (%s): %s" % (label, selection["pass"], " ".join(command)))
            probe = junit.replace(".xml", ".starvation.txt")
            say("pytest %s pass lanes: %s after %ds" % (label, "none before the cap" if loan is None else "held", waited))
            waited = 0  # a later pass runs on the lanes the first one waited for
            if loan is None:
                code, out = None, "pytest %s pass: no machine lanes before the cap\n" % label
            else:
                cap = max(1, deadline - time.time())
                loads[label] = {}
                with starvation_probe(probe, cap):
                    code, out = run_logged(command, cwd=repo, env=dict(env, **loan),
                                           log_path=junit.replace(".xml", ".log"), echo=CLOSE_ECHO, cap_seconds=cap,
                                           load=loads[label])
            say(pass_line(label, code, out or "", loads.get(label)))
            starved[label] = starvation(probe)
            say("pytest %s pass starvation: %s" % (label, json.dumps(starved[label])))
            text += out or ""
            junits.append(junit)
            if code not in (0, 1):
                break
    doc = close_doc(code, text, junits, tip, range_start, quarantine, closed, time.time(), reuse_disabled)
    if doc["record"]:
        for line in quarantine_lines(quarantine, doc["record"]):
            say(line)
        reuse, known = doc["reuse"], _deadline.read_known(claude)
        saved = sum(_deadline.recorded_time(present.get(item["proof"], item["proof"]), known) or 0.0
                    for item in doc["record"]["reused"])
        say(reuse_line(reuse, doc["record"], saved))
    doc["starved"] = starved
    doc["load"] = loads
    doc["laneWait"] = {"seconds": round(lane_wait, 1), "split": {k: round(v, 1) for k, v in phases.items()}}
    doc["pass"] = selection["pass"]
    doc["selection"] = {"proofs": None if proofs is None else len(proofs), "battery": selection["battery"],
                        "changed": selection["changed"], "why": selection["why"]}
    put_record(repo, run_id, "close", doc)
    return 0


def settled_by(record_):
    """Names of the proofs the close ran to a pass, and of those it ended red."""
    if not record_:
        return set(), set()
    red = {r.get("proof") for r in record_.get("red") or []}
    return set(record_.get("proofs") or []) - red, red


# ---- stage gate --------------------------------------------------------------------------------------------------

def run_gate(repo, run_id, cap_minutes=DEFAULT_CAP_MINUTES):
    start = record(repo, run_id, "start")
    if not start:
        say("no start record for run %s: nothing to gate" % run_id)
        return 1
    if start.get("skipped"):
        say("run %s: nothing to gate: %s" % (run_id, start["skipped"]))
        return 0
    main, problem = gate_declaration(repo)
    if main is None and not problem:
        put_record(repo, run_id, "gate", {"owed": False, "reason": "the project declares no gate_cadence.main", "wall": None})
        say("gate not owed: the project declares no gate_cadence.main")
        return 0
    owed, reason = gate_owed(repo, start["rangeStart"], start["tip"], start.get("dispatched", False))
    if not owed:
        put_record(repo, run_id, "gate", {"owed": False, "reason": reason, "wall": None})
        say("gate not owed: " + reason)
        return 0
    closed = record(repo, run_id, "close")
    skip = None
    if problem:
        skip = problem
    elif not closed or closed.get("error") or git_try(repo, "rev-parse", "HEAD").text.strip() != start["tip"]:
        skip = "the close stage left no checkout at the tip"
    if skip:
        put_record(repo, run_id, "gate", {"owed": True, "reason": reason, "skipped": skip, "wall": None})
        say("gate skipped: " + skip)
        return 1
    env = settings_env(repo)
    gate = list(main["command"])
    gate[0] = shutil.which(gate[0]) or gate[0]
    retry_exits = set(main.get("retry_exits", []))
    attempts, began = [], time.time()
    for attempt in range(1, GATE_ATTEMPTS + 1):
        say("gate attempt %d" % attempt)
        t0 = time.time()
        code, text = run_logged(gate, cwd=repo, env=env, log_path=os.path.join(run_dir(repo, run_id), "gate_%d.log" % attempt),
                                echo=GATE_ECHO, cap_seconds=max(cap_minutes * 60 * KILL_SHARE - (t0 - began), 1))
        passed_tests = [m.strip() for m in PASSED_TEST_LINE.findall(text)]
        attempts.append({"exit": code, "failedTests": [m.strip() for m in FAILED_TEST_LINE.findall(text)],
                         "seconds": time.time() - t0, "timedOut": code is None})
        if code is None or code not in retry_exits:
            break
    last = attempts[-1]
    ended = time.time()
    put_record(repo, run_id, "gate", {"owed": True, "reason": reason, "attempts": attempts, "exit": last["exit"],
                                      "failedTests": last["failedTests"], "passedTests": passed_tests,
                                      "timedOut": last["timedOut"], "startedAt": began,
                                      "endedAt": ended, "wall": ended - began})
    return 0


# ---- the linux row source ----------------------------------------------------------------------------------------

def repo_slug(url):
    text = (url or "").strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    parts = [p for p in text.replace("\\", "/").split("/") if p]
    return "/".join(parts[-2:]) if len(parts) >= 2 else ""


def gh_read(args, timeout=GH_READ_TIMEOUT_S):
    """(returncode or None, stdout, stderr) of a bounded `gh` call; a missing gh, a spawn fault or the timeout is
    None, so an unreadable source never stops the main check."""
    cmd, problem = resolve_argv(["gh", *args])
    if problem:
        return None, "", problem
    try:
        done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, "", str(exc)
    return (done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))


def read_proof_failures(log_text):
    """({proof file: its failure message}, problems) from a run's `gh run view --log`: in each job step, the files
    pytest's short test summary names, held to the failure count of the step's closing line. A step where the two differ
    is a problem, so a report in a form not read here never passes for a clean one."""
    found, problems, steps = {}, [], {}

    def end_step(job):
        step = steps.pop(job, None)
        if not step:
            return
        for (_word, node), message in step["named"].items():
            found.setdefault(posixpath.basename(node.split("::")[0]), "\n".join(message))
        counted = ci_report.tally_counts(step["tally"])["fail"] if step["tally"] else None
        if (step["summary"] or counted) and counted != len(step["named"]):
            problems.append("job %s: pytest counted %s failure(s), its summary names %d"
                            % (job, "no" if counted is None else counted, len(step["named"])))

    for raw in log_text.splitlines():
        job = raw.split("\t", 1)[0]
        line = GHA_LINE_PREFIX.sub("", raw)
        if line.startswith("##["):
            end_step(job)
            continue
        step = steps.setdefault(job, {"summary": False, "named": {}, "message": None, "tally": None})
        tally = ci_report.PYTEST_END.match(line)
        if tally:
            step["tally"], step["message"] = tally.group(1), None
        elif ci_report.SUMMARY_HEAD.match(line):
            step["summary"] = True
        elif step["summary"]:
            named = ci_report.PROOF_FAIL.match(line)
            if named and PROOF_FILE.match(posixpath.basename(named.group(1))):
                word, _, rest = line.partition(" ")
                node, _, message = rest.partition(" - ")
                step["message"] = step["named"].setdefault((word, node), [message])
            elif step["message"] is not None:
                step["message"].append(line)
    for job in list(steps):
        end_step(job)
    return found, problems


def baseline_session(slug, sha):
    code, out, _err = gh_read(["api", "repos/%s/commits/%s" % (slug, sha), "--jq", ".commit.message"])
    if code != 0:
        return None
    for line in out.splitlines():
        key, _, value = line.partition(":")
        if key.strip().lower() == "claude-session" and value.strip():
            return value.strip()
    return None


def read_baseline_source(repo, tip, present):
    """(source, rows) for the baseline's Linux lanes at the pin `tip` carries.

    `source` is `{readAt, status, reason, pendingSha, sha, green}`. `status` is `ok` only when the run's conclusion is
    success, or its log gave every failed proof (`read_proof_failures`) and at least one; any other finished run is
    `unreadable`. `green` is a successful run, the only thing that clears an older row. `rows` are the fresh
    `platform: linux` proof rows of the failed proofs in `present` (those `tip` tracks): a proof the project lacks is a
    row nobody there can fix."""
    now = iso()
    source = {"readAt": now, "status": "unreadable", "reason": "", "pendingSha": None, "sha": None, "green": False}

    def unreadable(reason):
        source["reason"] = reason
        return source, []

    shown = git_try(repo, "show", "%s:.claude/baseline.lock.json" % tip)
    if shown.returncode != 0:
        source.update(status="none", reason="no baseline.lock.json at the tip")
        return source, []
    try:
        lock = json.loads(shown.text)
    except ValueError:
        return unreadable("baseline.lock.json is not JSON")
    sha, slug = lock.get("synced_commit"), repo_slug(lock.get("baseline_repo"))
    if not sha or not slug:
        return unreadable("baseline.lock.json names no synced_commit or baseline_repo")

    code, out, err = gh_read(["run", "list", "--repo", slug, "--workflow", BASELINE_WORKFLOW, "--branch", "main",
                              "--limit", "30", "--json", "databaseId,headSha,status,conclusion,event"])
    try:
        runs = json.loads(out) if code == 0 else None
    except ValueError:
        runs = None
    if not isinstance(runs, list):
        return unreadable("gh run list: " + " ".join(err.split())[-200:])
    mine = [r for r in runs if r.get("headSha") == sha and r.get("event") == "push"]
    if not mine:
        source.update(status="pending", reason="no baseline push run for " + sha[:8] + " yet", pendingSha=sha)
        return source, []
    run = max(mine, key=lambda r: int(r.get("databaseId") or 0))
    if run.get("status") != "completed":
        source.update(status="pending", reason="baseline run %s is %s" % (run.get("databaseId"), run.get("status")),
                      pendingSha=sha)
        return source, []

    said = "baseline run %s %s" % (run.get("databaseId"), run.get("conclusion"))
    source["sha"] = sha
    if run.get("conclusion") == "success":
        source.update(status="ok", green=True, reason=said)
        return source, []
    code, out, err = gh_read(["run", "view", str(run.get("databaseId")), "--repo", slug, "--log"])
    if code != 0:
        return unreadable("gh run view %s: %s" % (run.get("databaseId"), " ".join(err.split())[-200:]))
    failed, problems = read_proof_failures(out)
    if not failed:
        problems.append("its log names no failed proof")
    source.update(status="unreadable" if problems else "ok",
                  reason=said + (": " + "; ".join(problems) if problems else ""))
    if not failed:
        return source, []
    session = baseline_session(slug, sha)
    rows = [new_row(name, "proof", sha, session, first_failure_line(detail), now, platform="linux")
            for name, detail in sorted(failed.items()) if name in present]
    return source, rows


# ---- stage finalize ----------------------------------------------------------------------------------------------

def failed_test_ids(ids):
    """The failing test ids of a gate's `FAILED_TEST=` lines: a bare name that a full id in the list ends with is its
    duplicate (the gate lists both forms) and collapses into the full id."""
    ids = [i for i in dict.fromkeys(ids or []) if isinstance(i, str) and i]
    return [i for i in ids if not any(other != i and other.endswith("." + i) for other in ids)]


def judge_close(start, closed):
    """(complete, reason, record): whether the run's close finished, why not, and the runner's record when it is
    this run's own. A close that ran to a record finished, green or red: its reds become
    rows, never a reason to leave `checkedTo` behind. A killed, superseded or faulted close leaves no record."""
    if not closed:
        return False, "close: no record of this run", None
    if closed.get("error"):
        return False, "close: " + closed["error"], None
    if closed.get("timedOut"):
        return False, "close: killed by its cap", None
    rec = closed.get("record")
    if not rec:
        return False, "close: no close record from the runner (exit %s): %s" % (closed.get("exit"), closed.get("cause")), None
    if rec.get("head") != start["tip"] or rec.get("base") != start["rangeStart"]:
        return False, "close: the runner's record is not this run's range", None
    return True, None, rec


def judge_gate(gate, owed):
    """(ok, reason, failed ids, passed): an owed gate is a verdict only as exit 0 or as exit 1 naming its failed
    tests. `owed` is the gate stage's own when it recorded one, so a stage and finalize never disagree."""
    if not owed:
        return True, None, [], False
    if not gate:
        return False, "gate: no record of this run", [], False
    if gate.get("skipped"):
        return False, "gate: not run: " + gate["skipped"], [], False
    if gate.get("timedOut"):
        return False, "gate: killed by its cap", [], False
    code = gate.get("exit")
    if code == 0:
        return True, None, [], True
    if code == 1:
        ids = failed_test_ids(gate.get("failedTests"))
        if ids:
            return True, None, ids, False
        return False, "gate: failed naming no failed test", [], False
    return False, "gate: exit %s is no verdict" % code, [], False


def gate_passed_ids(gate, failed):
    """The ids a gate's `PASSED_TEST=` lines clear, under a verdict only: exit 0, or exit 1 naming `failed`. Never an id
    a `FAILED_TEST=` line also names (a flaky row is listed failed and may be listed passed too)."""
    code = (gate or {}).get("exit")
    if code not in (0, 1) or (code == 1 and not failed):
        return set()
    ids = {i for i in (gate.get("passedTests") or []) if isinstance(i, str) and i}
    return ids - set(failed) - set(gate.get("failedTests") or [])


def gate_id_scope(test_id):
    """(scope, file) of a gate test id, or None for an id that names no test of a file. A Playwright id
    (`[project] \u203a file:line:col \u203a title`) scopes to its project and file; a vitest id (`file > full name`) to its
    file. A stage's own id (`typecheck`, `vitest`, a bare file) names no test."""
    match = PLAYWRIGHT_ID.match(test_id or "")
    if match:
        return match.group(1), match.group(2)
    match = VITEST_ID.match(test_id or "")
    return (match.group(1), match.group(1)) if match else None


def gate_scopes(gate, failed):
    """The scopes whose tests a gate's lists show it ran: those of every listed passed or failed test id."""
    ids = [i for i in list((gate or {}).get("passedTests") or []) + list(failed) if isinstance(i, str)]
    return {scope[0] for scope in map(gate_id_scope, ids) if scope}


def gate_row_gone(name, res):
    """Whether a green gate shows the test a gate row names no longer exists by that id: it ran the id's project and file
    (`res["gate_scopes"]`) and listed no such id, or the file is no longer tracked at the tip (`res["tracked"]`, None when
    unread). A Playwright id carries the test's line, so a moved, renamed, split or deleted test never appears by its old
    id again. A gate that ran other specs only proves nothing about this one. A red gate proves nothing either: it may
    have stopped early or left a serial group's tests unrun."""
    scope = gate_id_scope(name)
    if not scope or not res.get("gate_pass"):
        return False
    key, file = scope[0], scope[1].replace("\\", "/")
    tracked = res.get("tracked")
    return key in res.get("gate_scopes", ()) or (
        tracked is not None and not any(path == file or path.endswith("/" + file) for path in tracked))


def first_failure_line(detail, cause=None):
    """The line that names a red: a timeout or crash names itself (`TIMEOUT after Ns`), whatever the proof printed
    before it was ended; any other red names the first failed test's own summary line when the output has one (pytest's
    `FAILED t.py::test_x - assert 1 == 2` holds the id and the assertion), else its first failure-marked line, else
    its first line."""
    lines = [l.strip() for l in (detail or "").splitlines() if l.strip()]
    cause_mark = CAUSE_LINES.get(cause)
    if cause_mark:
        line = next((l for l in lines if cause_mark.search(l)), None)
    else:
        line = (next((l for l in lines if _excerpt.TEST_VERDICT_LINE.match(l)), None)
                or next((l for l in lines if _excerpt.FAILURE_LINE.search(l) or FAILURE_MARK.search(l)), None))
    return (line or (lines[0] if lines else ""))[:FIRST_LINE_MAX]


def new_row(name, kind, commit, session, first_line, now, cause=None, platform=None, proof_pass="full", load=None):
    """A fresh open row. `pass` names what found it: `range` (a land's selection) or `full` (the whole battery, the
    whole gate, or a baseline lane). A timeout row keeps the `load` of the pass that ran it (`load_line`): a timeout
    can be the machine's, and its reader judges which from the row."""
    row = {"name": name, "kind": kind, "platform": platform or platform_name(), "commit": commit, "session": session,
           "firstLine": first_line, "firstSeen": now, "clearedAt": None, "clearedBy": None, "cause": cause,
           "pass": proof_pass}
    if load:
        row["load"] = load
    return row


def apply_result(doc, res):
    """The state after one run's result: this platform's rows clear or open, and the run's own record updates: a land
    run's `checkedTo` and `run`, also `full.checkedTo` and `full.at` when its pass was full; a nightly run's `full.run`,
    `full.checkedTo` and `full.at`, and `checkedTo` too when the run advanced, since its full pass proved that range.
    A fresh red whose first failing line differs from an open row's is a second row, so a new break never
    hides behind an old one. Off Linux, a Linux row is the baseline lane's and clears only on a successful baseline run
    (`green`): a red run does not list what passed, and absence from its failures is not a pass. A main check that runs
    on Linux proves Linux itself, so its Linux rows clear like any own-platform row. A gate row clears when the gate's own
    pass list names it (`res["gate_passed"]`, `gate_passed_ids`), green or red: a green run may have run only some of the
    tests, so it proves only the rows it names. A green gate that listed no pass at all (`res["gate_listed"]` false: a gate
    that keeps no list) clears every open gate row. A green gate also clears a row whose test is gone (`gate_row_gone`): it
    ran the test's project and file without that id, or the file left the tree."""
    now, tip, platform = res["now"], res["tip"], platform_name()
    linux = res.get("linux") or {}
    rows = doc["rows"]
    for row in rows:
        if not open_row(row):
            continue
        if lane_only(row):
            if linux.get("green") and row.get("kind") == "proof":
                row["clearedAt"], row["clearedBy"] = now, linux["sha"]
            continue
        if row.get("platform") != platform:
            continue
        if (row.get("kind") == "proof" and (row["name"] not in res["present"] or row["name"] in res["passed"])) or (
                row.get("kind") == "gate" and (row["name"] in res.get("gate_passed", ())
                                               or (res["gate_pass"] and not res.get("gate_listed"))
                                               or gate_row_gone(row["name"], res))):
            row["clearedAt"], row["clearedBy"] = now, tip
    for fresh in res["rows"]:
        line = fresh.get("firstLine") if fresh["name"] in res["new_reds"] else None
        if not has_open_row(rows, fresh["name"], platform, line):
            rows.append(fresh)
    for fresh in res.get("linux_rows") or []:
        if not has_open_row(rows, fresh["name"], "linux"):
            rows.append(fresh)
    cutoff = parse_iso(now) - ROW_KEEP_DAYS * 86400
    doc["rows"] = [r for r in rows if open_row(r) or parse_iso(r["clearedAt"]) >= cutoff]
    run = dict(res["run"], end=now, stage="finalize")
    proved = {"checkedTo": tip, "at": now} if res["advance"] and res.get("pass", "full") == "full" else {}
    if res.get("kind") == "nightly":
        doc = with_full(doc, run=run, **proved)
        if res["advance"]:
            doc["checkedTo"] = tip
    else:
        if res["advance"]:
            doc["checkedTo"] = tip
        doc["run"] = run
        if proved:
            doc = with_full(doc, **proved)
    doc.setdefault("sources", {"baselineLinux": {"readAt": None, "status": "pending", "reason": "not read yet", "pendingSha": None}})
    if linux:
        doc["sources"]["baselineLinux"] = {key: linux.get(key) for key in ("readAt", "status", "reason", "pendingSha")}
    return doc


def run_finalize(repo, run_id):
    began = time.time()
    start = record(repo, run_id, "start")
    if not start:
        say("no start record for run %s: nothing to record" % run_id)
        return 1
    if start.get("skipped"):
        say("run %s: nothing to record: %s" % (run_id, start["skipped"]))
        return 0
    tip, range_start, kind = start["tip"], start["rangeStart"], start.get("kind", "land")
    closed, gate = record(repo, run_id, "close"), record(repo, run_id, "gate")
    proof_pass = (closed or {}).get("pass") or "full"
    owed = gate["owed"] if isinstance((gate or {}).get("owed"), bool) else gate_owed(
        repo, range_start, tip, start.get("dispatched", False))[0]
    close_ok, close_why, rec = judge_close(start, closed)
    gate_ok, gate_why, failed, gate_pass = judge_gate(gate, owed)
    gate_passed = gate_passed_ids(gate, failed)
    listing = git_try(repo, "ls-tree", "-r", "--name-only", tip) if gate_pass else None
    now = iso()
    passed, _failing = settled_by(rec)
    present = tracked_proofs(repo, tip)
    rows, new_reds = [], set()
    reds = (rec or {}).get("red") or []
    session = range_session(repo, range_start, tip) if reds else None
    loads = (closed or {}).get("load") or {}
    serial = adaptation.get(os.path.join(repo, ".claude"), "proof_serial") if reds else {}
    for red in reds:
        name, detail = red.get("proof"), red.get("detail")
        cause = red.get("cause")  # `timeout` or `crash`: a case that outran its bound
        load = load_line(loads.get("serial" if name in (serial or {}) else "parallel")) if cause == "timeout" else None
        rows.append(new_row(name, "proof", None, session, first_failure_line(detail, cause), now, cause=cause,
                            proof_pass=proof_pass, load=load))
        if cause is None:
            new_reds.add(name)
    if failed:
        commit = non_harness_commit(repo, range_start, tip)
        for test_id in failed:
            rows.append(new_row(test_id, "gate", commit, session_of(repo, commit), "gate FAIL: " + test_id, now))
    advance = close_ok and gate_ok
    reasons = [why for why in (close_why, gate_why) if why]
    outcome = "no-verdict" if not advance else "red" if (rec.get("red") or failed) else "green"
    wall = {"close": (closed or {}).get("wall"), "gate": (gate or {}).get("wall"), "finalize": None}
    linux, linux_rows = read_baseline_source(repo, tip, present)
    res = {"now": now, "tip": tip, "advance": advance, "rows": rows, "passed": passed, "gate_pass": gate_pass,
           "gate_passed": gate_passed, "gate_listed": bool((gate or {}).get("passedTests")),
           "gate_scopes": gate_scopes(gate, failed) if gate_pass else set(),
           "tracked": listing.text.splitlines() if listing and listing.returncode == 0 else None,
           "present": set(present), "new_reds": new_reds, "linux": linux, "linux_rows": linux_rows, "kind": kind,
           "pass": proof_pass}
    wall["finalize"] = time.time() - began
    res["run"] = {"id": run_id, "start": iso(start["startedAt"]), "liveUntil": iso(start["liveUntil"]), "outcome": outcome,
                  "detail": "; ".join(reasons) or None, "wall": wall, "pass": proof_pass}
    try:
        update_state(repo, lambda doc: apply_result(doc, res))
    except (StateError, GitError) as exc:
        say("state not written: %s" % exc)
        return 1
    moved = "moved to " + tip[:12] if advance else "stays"
    say("run %s (%s %s pass): %s%s; %s %s" % (
        run_id, kind, proof_pass, outcome, " (" + res["run"]["detail"] + ")" if res["run"]["detail"] else "",
        "full.checkedTo" if kind == "nightly" else "checkedTo", moved))
    return 0 if advance else 1


# ---- --rows ------------------------------------------------------------------------------------------------------

def print_rows(repo, session):
    """Open rows of the local state ref; a missing or malformed ref prints nothing and ends 2."""
    shown = git_try(repo, "show", "%s:%s" % (STATE_REF, STATE_FILE))
    if shown.returncode != 0:
        print("main_check: %s is not readable here: fetch it first (git fetch %s %s)" % (STATE_BRANCH, REMOTE, STATE_BRANCH),
              file=sys.stderr)
        return 2
    try:
        doc = parse_state(shown.text)
    except StateError as exc:
        print("main_check: %s: %s" % (STATE_BRANCH, exc), file=sys.stderr)
        return 2
    groups = {}
    for row in doc["rows"]:
        if open_row(row) and (not session or row.get("session") == session):
            groups.setdefault(row.get("cause") or "unclassified", []).append(row)
    for line in next_steps([row for rows in groups.values() for row in rows]):
        print(line)
    for cause in sorted(groups):
        print("cause=%s" % cause)
        for row in groups[cause]:
            print("  %s %s kind=%s pass=%s commit=%s session=%s %s%s" % (
                row.get("name"), row.get("platform"), row.get("kind"), row.get("pass") or "full",
                (row.get("commit") or "-")[:8], row.get("session") or "-", row.get("firstLine") or "",
                " (%s)" % row["load"] if row.get("load") else ""))
    return 0


def _unchecked(repo, checked):
    """(commits on origin/main past `checked`, the committer time of the oldest one). Either is None when git cannot
    read the range, which the health line counts as overdue. One `log` lists each commit's committer time; the oldest
    is its last line, as `rev-list` orders the range."""
    listed = git_try(repo, "log", "--format=%ct", "%s..%s" % (checked, ORIGIN_MAIN))
    if listed.returncode != 0:
        return None, None
    times = listed.text.split()
    if not times:
        return 0, None
    return len(times), int(times[-1]) if times[-1].isdigit() else None


def run_cap(run):
    """The last run's cap in seconds: its job's timeout, from its start and liveUntil."""
    try:
        return parse_iso(run["liveUntil"]) - parse_iso(run["start"])
    except (KeyError, TypeError, ValueError):
        return DEFAULT_CAP_MINUTES * 60


def full_status(repo, full, now):
    """The full pass's health line when no full pass has proved any tip, the nightly run is unended past its
    `liveUntil`, or the last tip proved in full is older than `FULL_STALE_S` with commits past it (a range pass never
    proves what crosses ranges); else None."""
    if not isinstance(full, dict) or not full.get("checkedTo"):
        return "main: no full pass yet"
    run = full.get("run") or {}
    if run.get("end") is None and run.get("liveUntil") and now > parse_iso(run["liveUntil"]):
        return "main: full check stopped at %s" % run.get("stage")
    try:
        age = now - parse_iso(full["at"])
    except (KeyError, TypeError, ValueError):
        age = None
    if age is not None and age <= FULL_STALE_S:
        return None
    count, _oldest = _unchecked(repo, full["checkedTo"])
    if count == 0:
        return None
    return "main: full pass last proved %s %s ago, %s behind origin/main" % (
        full["checkedTo"][:8], "%dh" % (age // 3600) if age is not None else "unknown time",
        "unknown" if count is None else str(count))


def status(repo, now=None):
    """The one health line `/session_end` prints (plan §5), or None when the state is clean and current. Reads the
    local state ref only: the caller fetches the branch first."""
    now = time.time() if now is None else now
    shown = git_try(repo, "show", "%s:%s" % (STATE_REF, STATE_FILE))
    if shown.returncode != 0:
        return "main: never checked"
    try:
        doc = parse_state(shown.text)
    except StateError as exc:
        return "main: check state unreadable (%s)" % str(exc).replace("unreadable: ", "", 1)
    run = doc.get("run") or {}
    unended = run.get("end") is None and bool(run.get("liveUntil"))
    if unended and now > parse_iso(run["liveUntil"]):
        return "main: check stopped at %s" % run.get("stage")
    checked = doc["checkedTo"]
    count, oldest = _unchecked(repo, checked)
    overdue = count is None or (oldest is not None and now - oldest > run_cap(run))
    if not unended and count != 0 and (run.get("outcome") == "no-verdict" or overdue):
        behind = "unknown" if count is None else str(count)
        return "main: checked to %s, %s behind origin/main; last run %s" % (checked[:8], behind, run.get("outcome") or "none")
    line = full_status(repo, doc.get("full"), now)
    if line:
        return line
    source = (doc.get("sources") or {}).get("baselineLinux") or {}
    if source.get("status") == "unreadable":
        return "main: linux lanes unreadable (%s)" % (source.get("reason") or "no reason")
    return None


def build_parser():
    parser = argparse.ArgumentParser(description="Prove the landed range on main and record the verdict as state rows.")
    parser.add_argument("stage", nargs="?", choices=("close", "gate", "finalize"))
    parser.add_argument("--repo", help="the main-check worktree (default: the current repository)")
    parser.add_argument("--run-id", help="keys this run's records (default: a timestamp)")
    parser.add_argument("--dispatched", action="store_true",
                        help="close: a manual run, which proves the whole tree and owes the gate on any tree")
    parser.add_argument("--full", action="store_true",
                        help="close: the nightly full pass, which proves the whole tree and leaves checkedTo to the land runs")
    parser.add_argument("--cap-minutes", type=float, default=DEFAULT_CAP_MINUTES, help="the step's timeout-minutes")
    parser.add_argument("--rows", action="store_true", help="print the open rows of the local state ref")
    parser.add_argument("--session", help="with --rows, only this session's rows")
    parser.add_argument("--status", action="store_true", help="print the health line of the local state ref, if any")
    return parser


# The I/O priority classes the process attribute holds: 0 very low, 1 low, 2 normal. A scheduled task starts its process at low,
# and every process the check starts inherits it; synchronous writers at low wait each other out in whole timer ticks (15.6 ms),
# which froze a gate's databases. Set at the top of `main` and kept in the close's start record.
IO_PRIORITY_CLASS = 33
IO_NORMAL = 2
IO_PRIORITY = None


def raise_io_priority(ntdll=None):
    """Raises this process's I/O priority to normal when it is lower; CPU class and page priority stay as they are.
    Returns `{"before", "after"}` (`after` is None where it could not be read) with an `error` when a read or the set failed, and never raises.
    None off Windows."""
    if sys.platform != "win32":
        return None
    import ctypes
    got = {"before": None, "after": None}
    try:
        if ntdll is None:
            ntdll = ctypes.WinDLL("ntdll")
            kernel = ctypes.WinDLL("kernel32")
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            ntdll.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
            ntdll.NtSetInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong]
            me = kernel.GetCurrentProcess()
        else:
            me = -1

        def read():
            value = ctypes.c_ulong()
            status = ntdll.NtQueryInformationProcess(me, IO_PRIORITY_CLASS, ctypes.byref(value), 4, None)
            if status:
                raise OSError("NtQueryInformationProcess failed %#x" % (status & 0xFFFFFFFF))
            return value.value

        got["before"] = got["after"] = read()
        if got["before"] < IO_NORMAL:
            value = ctypes.c_ulong(IO_NORMAL)
            status = ntdll.NtSetInformationProcess(me, IO_PRIORITY_CLASS, ctypes.byref(value), 4)
            if status:
                raise OSError("NtSetInformationProcess failed %#x" % (status & 0xFFFFFFFF))
            got["after"] = read()
    except Exception as exc:
        got["error"] = "%s: %s" % (type(exc).__name__, exc)
        if got["before"] is not None:
            got["after"] = None
    return got


def main(argv=None):
    # The runner's console may be cp1252 while the gate's log is UTF-8: an echoed test title must never crash the run.
    for channel in (sys.stdout, sys.stderr):
        channel.reconfigure(errors="replace")
    global IO_PRIORITY
    IO_PRIORITY = raise_io_priority()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.session and not args.rows:
        parser.error("--session requires --rows")
    if (args.full or args.dispatched) and args.stage != "close":
        parser.error("--full and --dispatched are close flags")
    if args.full and args.dispatched:
        parser.error("--full is the nightly pass, which owes no gate: pass one of --full and --dispatched")
    if sum([bool(args.stage), args.rows, args.status]) != 1:
        parser.error("pass a stage (close, gate, finalize), --rows or --status")
    repo = repo_root(args.repo)
    if args.status:
        line = status(repo)
        if line:
            print(line)
        return 0
    if args.rows:
        return print_rows(repo, args.session)
    run_id = args.run_id or time.strftime("%Y%m%d-%H%M%S")
    if args.stage == "close":
        return run_close(repo, run_id, args.dispatched, args.cap_minutes, full=args.full)
    if args.stage == "gate":
        return run_gate(repo, run_id, args.cap_minutes)
    return run_finalize(repo, run_id)


if __name__ == "__main__":
    sys.exit(main())
