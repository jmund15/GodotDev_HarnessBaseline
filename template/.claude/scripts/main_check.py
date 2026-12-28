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
          open rows name), over `.claude/tests` with the selection in a targets file (`targets_path`); it runs all of
          `.claude/tests` only on a failed selection or a dispatched run. `--full` is the
          nightly pass: all of `.claude/tests` at the tip, which proves the range from `checkedTo` to it, and a tip
          already proved in full is skipped with nothing written. A full pass selects every proof a range pass would, so
          `gate` and `finalize` treat that range exactly as a land's stages do. The record's `pass` is `range` or `full`, and `selection` its counts and reasons.
          It runs one pytest pass (`pytest -n $MAIN_CHECK_WORKERS`, half the machine's logical cores when the env sets
          none (`close_workers`), so the sessions sharing the machine keep the other half). The pass first holds its
          machine lanes (`close_lanes`, its worker count capped to the lanes granted; past the time its proofs take one
          after another it stops waiting and runs in one process), writes a junit file and runs at
          the priority the close was started at; the close prints its command and its exit with its last line. The record's
          `laneWait` keeps the seconds the close queued for its lanes before the pass, and the seconds per queue phase. The junit
          file becomes the close record: a file with a failing case is a red proof row (its failure line (`first_failure_line`), or `timeout` for a case that
          outran its bound), and each `proof_quarantine` entry prints with its cause and its result. A red never stops
          another test and nothing is retried or bisected, so a row carries no culprit commit. The run is killed at
          90% of the cap and then has no verdict.
gate      Runs the project's `gate_cadence.main` command (`tools/adaptation.py`; absent: no gate, never owed) when the
          range owes it (`gate_owed`) or the run was dispatched. Exit 0 passes; exit 1 fails and names each failed
          test as a `FAILED_TEST=<id>` stdout line, and a fail naming none is no verdict; an exit in `retry_exits`
          is rerun once before it is recorded; any other exit is no verdict. A fail is never rerun. A gate may also print
          a `PASSED_TEST=<id>` stdout line for each test it saw pass (not echoed to the job log): on exit 0, or on a fail naming
          its failed tests, finalize clears each open gate row whose id such a line names and no `FAILED_TEST=` line does. A test
          the run did not run or reach prints no line, so its row stays open, even on exit 0 (a land's gate may run only the
          specs its range affects), unless `gate_row_gone` shows the test no longer exists by that id. A gate that prints no `PASSED_TEST=` line at all clears every open gate row on exit 0 and none on a fail.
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
commit, and no Windows proof row does (the close runs no bisect); a red row's `session` names every session that landed in the range, space-separated, or is null. A row with no cause is unclassified until the fixer classifies it. Times are UTC ISO-8601 seconds. `outcome` is green, red or
no-verdict. A row is open while `clearedAt` is null and stays 30 days after it clears.
"""
import argparse
import calendar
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
import gate_cadence  # noqa: E402
import machine_slots  # noqa: E402
from _proof_runner import excerpt as _excerpt  # noqa: E402
from _proof_runner.passes import alone_seconds, pytest_pass, targets_path, write_targets  # noqa: E402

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
              "file here, then confirm it on the next publish's PR lanes, or run the failing proof under `wsl`.")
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
CLOSE_ECHO = re.compile(r"^(FAILED |ERROR |QUARANTINE )")
PROOF_FILE = re.compile(r"^(?:test_.+|.+_test)\.(?:py|js|mjs|sh|ps1)$")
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


def run_logged(cmd, *, cwd, env, log_path, echo, cap_seconds):
    """(returncode or None when the cap ended it, output). Every line of the log that `echo` matches streams to
    stdout as it appears; the process tree ends with the cap."""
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
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=(os.name != "nt"))
        tree = ProcessTree(proc)
        began = time.monotonic()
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


def range_sessions(repo, range_start, tip):
    """Every session whose commits the range holds, space-separated, else None. The close runs no bisect, so a red belongs
    to each of them: naming none when two landed together let every one of them read its land as green. A commit with no
    trailer claims no session. One `log` reads every commit's trailer, each record opening with a NUL."""
    out = git_try(repo, "log", "--format=%x00%(trailers:key=Claude-Session,valueonly)", "%s..%s" % (range_start, tip)).text
    sessions = {next((line.strip() for line in record.splitlines() if line.strip()), None)
                for record in out.split("\0")[1:]} - {None}
    return " ".join(sorted(sessions)) or None


def names_session(row, session):
    """Whether an open row's red belongs to `session`."""
    return bool(session) and session in (row.get("session") or "").split()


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
    """The sha of a commit on `parent` whose tree is the parent's with `doc` as the state file, so a file another
    writer keeps on the branch survives each write, from one `fast-import`: its working ref is reset to nothing
    before the import ends, so no ref is left behind. Author and committer are main-check at the local time and
    offset, as `commit-tree` writes them."""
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


def close_record(junit_paths, head, base, quarantine):
    """The close's record from the junit files of its pytest passes (`-o junit_family=xunit1`, which names each case's
    `file`). `proofs` are the files with a case that ran (a skip proves nothing), `red` the files with a failing or erroring case, each with its first
    failing text; a case that outran its bound names itself (`TIMEOUT after Ns`, or its worker crashing) and the red
    carries that `cause`. A case marked xfail is a
    quarantined result, never a red: `quarantine` maps each entry of the project's `proof_quarantine` to `failed` or
    `passed`."""
    ran, red, results = set(), {}, {}
    for path in junit_paths:
        for case in ElementTree.parse(path).iter("testcase"):
            name = posixpath.basename((case.get("file") or "").replace("\\", "/")) or case.get("name") or "?"
            bad = case.find("failure") if case.find("failure") is not None else case.find("error")
            skipped = case.find("skipped")
            xfailed = skipped is not None and skipped.get("type") == "pytest.xfail"
            if skipped is None:
                ran.add(name)
            if name in quarantine:
                results[name] = "failed" if xfailed or bad is not None else results.get(name, "passed")
            if bad is not None and name not in quarantine:
                text = ((bad.get("message") or "") + "\n" + (bad.text or "")).strip()
                cause = next((kind for kind, line in _excerpt.CAUSE_LINES.items() if line.search(text)), None)
                red.setdefault(name, {"proof": name, "detail": text, "cause": cause, "commit": None})
    return {"head": head, "base": base, "ts": time.time(), "verdict": "red" if red else "green",
            "red": sorted(red.values(), key=lambda r: r["proof"]), "proofs": sorted(ran),
            "quarantine": {name: results.get(name, "not run") for name in quarantine}}


def close_doc(code, text, junits, tip, range_start, quarantine, began, ended):
    """The `close` record of a run whose last pytest pass ended `code` (None: the cap killed it) with output `text` over
    the junit files of its passes. `record` is None when the run did not finish, which `finalize` reads as no verdict;
    `cause` is the last output line naming an error, else its last line."""
    finished = code in (0, 1) and all(os.path.exists(path) for path in junits)
    lines = [l for l in text.splitlines() if l.strip()]
    record = close_record(junits, tip, range_start, quarantine) if finished else None
    doc = {"exit": code, "timedOut": code is None, "startedAt": began, "endedAt": ended, "wall": ended - began,
           "record": record,
           "cause": next((l for l in reversed(lines) if CAUSE_LINE.search(l)), lines[-1] if lines else "no output")}
    return doc


def quarantine_lines(quarantine, record):
    return ["QUARANTINE %s: %s (cause: %s)" % (name, (record.get("quarantine") or {}).get(name, "not run"), cause)
            for name, cause in sorted(quarantine.items())]


def land_selection(repo, range_start, tip, rows, dispatched):
    """What the land's close runs (`harness_tests.range_selection`'s shape): a dispatched run proves the whole tree, as
    it owes the gate on any tree; else the range's selection, with each proof this platform's open rows name, so a fixed
    row clears at the land that fixed it. A selection that fails proves the whole tree: it never skips."""
    if dispatched:
        return {"pass": "full", "proofs": None, "battery": None, "changed": None, "why": ["dispatched run"]}
    names = sorted({r.get("name") for r in rows if open_row(r) and r.get("kind") == "proof"
                    and r.get("platform") == platform_name() and r.get("name")})
    try:
        import harness_tests
        return harness_tests.range_selection(repo, range_start, tip, also=names)
    except Exception as exc:  # noqa: BLE001 - an unanswered selection widens to the whole tree, never to nothing
        return {"pass": "full", "proofs": None, "battery": None, "changed": None,
                "why": ["the range selection failed: %s" % " ".join(str(exc).split())[:300]]}


@contextlib.contextmanager
def close_lanes(planned, deadline, split=None, alone=None):
    """The machine lanes the close's pytest pass holds (`machine_slots`, the pool every project on this machine shares).
    `planned` is `pytest_pass`'s (command, junit), or None. Yields `(loan, command)`: the environment additions that
    loan the lanes to the pass's proofs, so nothing inside queues for one, and the command with its worker count capped
    to the grant; `(None, command)` when the lanes did not come before `deadline`. After `alone` seconds in the queue the
    pass runs in one process instead, with no lane and no loan (`alone_seconds`). `split`, a dict, receives the seconds
    the take spent per queue phase (`machine_slots.take`)."""
    command = planned[0] if planned else None
    count = (machine_slots.pytest_workers(command) or 1) if command else 1
    if count == 1:  # one process: no lane, so no loan (`machine_slots`)
        yield {}, command
        return
    leave = deadline if alone is None else min(deadline, time.time() + alone)
    held = machine_slots.take(False, count, deadline=leave, notice=True, split=split, half=True)
    try:
        if held is None:
            yield (None, command) if leave == deadline else ({}, machine_slots.with_workers(command, 1))
            return
        sized = machine_slots.with_workers(command, len(held)) if held else command
        yield {"HARNESS_SLOT_BUDGET": "1", "HARNESS_MACHINE_ROOT": machine_slots.machine_root()}, sized
    finally:
        machine_slots.release_all(held)


def pass_line(code, out):
    """A pass's own verdict for the log: its exit (None: the cap killed it) and its last output line, which pytest
    ends on its summary, bare under `-q`."""
    last = next((l.strip() for l in reversed(out.splitlines()) if l.strip()), "no output")
    return "pytest pass %s: %s" % ("killed at its cap" if code is None else "exit %s" % code, last)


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
                                            "ioPriority": IO_PRIORITY, "cpuPriority": CPU_PRIORITY})
        say("full pass skipped: " + skipped)
        return 0
    range_start = state["checkedTo"]
    live_until = began + job_minutes(repo, tip, WORKFLOW_FULL if full else WORKFLOW) * 60
    put_record(repo, run_id, "start", {"tip": tip, "rangeStart": range_start, "dispatched": dispatched, "kind": kind,
                                        "startedAt": began, "liveUntil": live_until,
                                        "ioPriority": IO_PRIORITY, "cpuPriority": CPU_PRIORITY})
    run = {"id": run_id, "start": iso(began), "liveUntil": iso(live_until), "end": None, "stage": "close",
           "outcome": None, "detail": None, "wall": None}
    try:
        update_state(repo, lambda doc: with_full(doc, run=run) if full else dict(doc, run=run), held=(state_sha, state))
    except (StateError, GitError) as exc:
        say("start write failed, the run goes on: %s" % exc)

    problem = None
    try:
        git(repo, "checkout", "-q", "--force", "--detach", tip)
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
    if full:
        selection = {"pass": "full", "proofs": None, "battery": None, "changed": None, "why": ["nightly full pass"]}
    else:
        selection = land_selection(repo, range_start, tip, state["rows"], dispatched)
    proofs = selection["proofs"]
    closed = time.time()
    if proofs is None:
        say("close full %s..%s: %s" % (range_start[:12], tip[:12], "; ".join(selection["why"])))
    else:
        say("close range %s..%s: %d of %d proofs for %d changed paths" % (
            range_start[:12], tip[:12], len(proofs), selection["battery"], selection["changed"]))
        write_targets(run_dir(repo, run_id), proofs)
    claude = os.path.join(repo, ".claude")
    quarantine = adaptation.get(claude, "proof_quarantine") or {}
    deadline = began + cap_minutes * 60 * DEADLINE_SHARE
    code, text, junits = 0, "", []
    planned = pytest_pass(run_dir(repo, run_id), close_workers(env), proofs)
    queued, phases = time.time(), {}
    with close_lanes(planned, deadline, phases, alone_seconds(claude, proofs)) as (loan, command):
        lane_wait = time.time() - queued
        if command:
            junit = planned[1]
            say("pytest pass (%s): %s" % (selection["pass"], " ".join(command)))
            say("pytest pass lanes: %s after %ds" % ("none before the cap" if loan is None else "held" if loan else
                                                     "none, one process", lane_wait))
            if loan is None:
                code, out = None, "pytest pass: no machine lanes before the cap\n"
            else:
                cap = max(1, deadline - time.time())
                code, out = run_logged(command, cwd=repo, env=dict(env, **loan),
                                       log_path=junit.replace(".xml", ".log"), echo=CLOSE_ECHO, cap_seconds=cap)
            say(pass_line(code, out or ""))
            text = out or ""
            junits.append(junit)
    doc = close_doc(code, text, junits, tip, range_start, quarantine, closed, time.time())
    if doc["record"]:
        for line in quarantine_lines(quarantine, doc["record"]):
            say(line)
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
        counted = _excerpt.tally_counts(step["tally"])["fail"] if step["tally"] else None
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
        tally = _excerpt.PYTEST_END.match(line)
        if tally:
            step["tally"], step["message"] = tally.group(1), None
        elif _excerpt.SUMMARY_HEAD.match(line):
            step["summary"] = True
        elif step["summary"]:
            named = _excerpt.PROOF_FAIL.match(line)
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
    """The line that names a red (`excerpt.red_line`: a timeout or crash cause line, else pytest's first short-summary
    line, else the last failure-marked line), capped for a row's `firstLine`."""
    return _excerpt.red_line(detail, cause)[:FIRST_LINE_MAX]


def new_row(name, kind, commit, session, first_line, now, cause=None, platform=None, proof_pass="full"):
    """A fresh open row. `pass` names what found it: `range` (a land's selection) or `full` (the whole battery, the
    whole gate, or a baseline lane)."""
    row = {"name": name, "kind": kind, "platform": platform or platform_name(), "commit": commit, "session": session,
           "firstLine": first_line, "firstSeen": now, "clearedAt": None, "clearedBy": None, "cause": cause,
           "pass": proof_pass}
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
    session = range_sessions(repo, range_start, tip) if reds else None
    for red in reds:
        name, detail = red.get("proof"), red.get("detail")
        cause = red.get("cause")  # `timeout` or `crash`: a case that outran its bound
        rows.append(new_row(name, "proof", None, session, first_failure_line(detail, cause), now, cause=cause,
                            proof_pass=proof_pass))
        if cause is None:
            new_reds.add(name)
    if failed:
        commit = non_harness_commit(repo, range_start, tip)
        # With no one culprit the red belongs to every session in the range: a row naming nobody reads as green to all of them.
        whose = session_of(repo, commit) if commit else range_sessions(repo, range_start, tip)
        for test_id in failed:
            rows.append(new_row(test_id, "gate", commit, whose, "gate FAIL: " + test_id, now))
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
        if open_row(row) and (not session or names_session(row, session)):
            groups.setdefault(row.get("cause") or "unclassified", []).append(row)
    for line in next_steps([row for rows in groups.values() for row in rows]):
        print(line)
    for cause in sorted(groups):
        print("cause=%s" % cause)
        for row in groups[cause]:
            print("  %s %s kind=%s pass=%s commit=%s session=%s %s" % (
                row.get("name"), row.get("platform"), row.get("kind"), row.get("pass") or "full",
                (row.get("commit") or "-")[:8], row.get("session") or "-", row.get("firstLine") or ""))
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
                        help="close: the nightly full pass, which proves the whole tree and, finished, moves checkedTo to the tip")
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
# The Windows priority classes below Normal. A scheduled task also starts its process below Normal, where Normal work that fills
# the cores leaves every pass almost no CPU: the check yields by its width (`close_workers`), never by its class.
CPU_BELOW_NORMAL = (0x40, 0x4000)
CPU_NORMAL = 0x20
CPU_PRIORITY = None


def raise_io_priority(ntdll=None):
    """Raises this process's I/O priority to normal when it is lower; page priority stays as it is.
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


def raise_cpu_priority(kernel=None):
    """Raises this process's CPU priority class to Normal when it is lower, never lowers it. Returns what `raise_io_priority`
    returns, and never raises."""
    if sys.platform != "win32":
        return None
    import ctypes
    got = {"before": None, "after": None}
    try:
        me = None
        if kernel is None:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            kernel.GetPriorityClass.argtypes = [ctypes.c_void_p]
            kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            me = kernel.GetCurrentProcess()

        def read():
            value = kernel.GetPriorityClass(me)
            if not value:
                raise OSError("GetPriorityClass failed %d" % ctypes.get_last_error())
            return value

        got["before"] = read()
        if got["before"] in CPU_BELOW_NORMAL and not kernel.SetPriorityClass(me, CPU_NORMAL):
            raise OSError("SetPriorityClass failed %d" % ctypes.get_last_error())
        got["after"] = read()
    except Exception as exc:
        got["error"] = "%s: %s" % (type(exc).__name__, exc)
    return got


def main(argv=None):
    # The runner's console may be cp1252 while the gate's log is UTF-8: an echoed test title must never crash the run.
    for channel in (sys.stdout, sys.stderr):
        channel.reconfigure(errors="replace")
    global IO_PRIORITY, CPU_PRIORITY
    IO_PRIORITY, CPU_PRIORITY = raise_io_priority(), raise_cpu_priority()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.session and not args.rows:
        parser.error("--session requires --rows")
    if (args.full or args.dispatched) and args.stage != "close":
        parser.error("--full and --dispatched are close flags")
    if args.full and args.dispatched:
        parser.error("--full is the nightly pass and --dispatched a land run that forces the gate: pass one of them")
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
