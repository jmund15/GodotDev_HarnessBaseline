"""Shared pytest setup for the harness tests: a child process never inherits the process's stale standard handles, and
every proof `scripts/harness_tests.py` discovers here runs under `python -m pytest`.

Under pytest's capture (and any runner with no console) Windows can hand a child an invalid standard handle: an
unnamed stdin fails with `[WinError 6]`, and an unnamed stdout or stderr intermittently fails with `[WinError 50]`
when `subprocess` duplicates the Win32 standard handle. Here, in one place, an unnamed stdin becomes DEVNULL (a test
that needs a payload passes `input=`), and an unnamed stdout or stderr becomes fd 1 or 2, the descriptors pytest's
capture already points at its own files, so the child's output still lands in the captured output.

The proof bridge. A pytest file in this folder (top-level `def test_` or `class Test`, no `__main__` block, and a
module body that only defines) is collected by pytest. Every other proof the runner discovers here (a script-style or
hybrid `test_*.py`, a pytest file with a script body, each `.js`, `.mjs`, `.sh` and `.ps1` proof) is one `proof` case
that runs the file the way `harness_tests.py` does
(`_proof_runner.attempt.run_proof`: its interpreter, isolated environment, temp root and timeout), so one
`pytest -n auto` run covers the battery. A pytest file collected in process gets the same environment and the same
deadline per case (`_proof_environment`). A proof's deadline is the runner's own (`_deadline.timeout_for`), and
the run's live pace stretches it while the proof runs (`_deadline.LivePace`). A run with no recorded passes and
no passing peers keeps the flat bound. Under xdist each proof item also records its own pass and is bounded from it
(`_deadline.SHARED_PASSES`), since the local runner's pass was timed unlike this run.
A proof whose file has a `proof_shards` row collects as one `proof` item per shard (`proof[2/3]`), each a child told
its `HARNESS_PROOF_SHARD` and `HARNESS_PROOF_SHARDS`, so xdist spreads a slow proof's cases over the workers.
`proof_excluded` and `proof_heavy` skip with their reason unless `--harness-all` (the runner's `--all`);
`proof_quarantine` (file name: its cause) runs a seen-flaky proof as `xfail(strict=False)`, so it still runs and reports
and its failure is no red; a
`proof_serial` proof skips while xdist workers share the machine. The pass that runs them alone is
`-p no:xdist --harness-serial` over the tree, which selects only those proofs; the main check and the baseline CI
both run it. `--harness-targets FILE` over the same tree collects only the proofs FILE names (the main check's range
pass), so a selection never costs a path argument each: pytest rescans this folder once per path argument, and the
bridge reads every file in it each time. A proof whose interpreter is missing
fails as cannot-run (v1's runner: unavailable coverage is never green). A file named with a
`::case` selector, and every pytest run inside a proof (the runner sets `HARNESS_PROOF_TIMEOUT_S` there), collects
as plain pytest. A `-k` or `::case` selector that reaches no case of a bridged proof is refused (exit 4): pytest sees
the proof as one item, so the refusal names `HARNESS_CASES_ONLY`, the filter that runs one case inside it.

A `test_*.py` (or `*_test.py`) that pytest collects and that holds no test fails its collection, naming the file:
pytest otherwise passes it silently, so a proof would read green without running.
"""
import faulthandler
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

if os.name == "nt":
    _popen_init = subprocess.Popen.__init__

    def _popen_with_handles(self, *args, **kwargs):
        if len(args) < 4 and kwargs.get("stdin") is None and kwargs.get("input") is None:
            kwargs["stdin"] = subprocess.DEVNULL
        if len(args) < 5 and kwargs.get("stdout") is None:
            kwargs["stdout"] = 1
        if len(args) < 6 and kwargs.get("stderr") is None:
            kwargs["stderr"] = 2
        _popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _popen_with_handles

HERE = Path(__file__).resolve().parent
CLAUDE = HERE.parent
_THIS = sys.modules[__name__]


def _runner_modules():
    """The runner's own modules, so the bridge discovers, classifies and runs a proof exactly as it does. The path
    entries go again after the import, so the bridge adds no folder to a test's import path; the modules it
    imported (`_proof_runner`, `adaptation`, `_git_run`, `_hook_state`, `_bounded_run`) stay loaded."""
    saved = list(sys.path)
    sys.path[:0] = [str(CLAUDE / "scripts"), str(CLAUDE / "tools"), str(CLAUDE / "hooks")]
    try:
        from _proof_runner import attempt, catalog, deadline, evidence, excerpt
        import adaptation
    finally:
        sys.path[:] = saved
    return attempt, catalog, deadline, evidence, excerpt, adaptation


_attempt, _catalog, _deadline, _evidence, _excerpt, _adaptation = _runner_modules()
DEFAULT_TIMEOUT_S = _deadline.DEFAULT_TIMEOUT
# Fixture repos are copied while their template's git may still be writing: `git commit` detaches `maintenance run --auto`
# (an `objects/maintenance.lock`, then packs), and a `copytree` racing it raises `shutil.Error`. No test wants background
# git work, so every git a test spawns (also the floor's own, and `git init` templates) starts with it off. The entries
# join the caller's `GIT_CONFIG_COUNT` list; they never replace it.
_attempt.add_git_config(os.environ, _attempt.QUIET_GIT_CONFIG)
_POLICY = _catalog.Policy.read_worktree(str(CLAUDE))
_TIMEOUTS = _adaptation.get(str(CLAUDE), "proof_timeouts")
_QUARANTINE = _adaptation.get(str(CLAUDE), "proof_quarantine")
# The recorded passes every deadline is read from: the same shared file a local run writes, and empty in a
# checkout with no recorded run, where every proof keeps the default bound.
_KNOWN = _deadline.read_known(str(CLAUDE))
# Git's list of repository-local variables belongs to the installed git. The master asks it here, before a worker
# starts, and every worker and proof child inherits the answer in its environment (`_git_run.local_env_vars`).
_deadline._git_run.local_env_vars()
# The run's pace: this worker's own passes until `pytest_configure` names the file the workers share.
_PACE = _deadline.LivePace(None)
# Whether this process is an xdist worker sharing the machine, as `pytest_configure` finds it.
_SHARED_RUN = False


def _here(path):
    return Path(path).resolve().parent == HERE


def _names_a_case(config, path):
    for arg in config.invocation_params.args:
        head, sep, _ = str(arg).partition("::")
        if sep and (Path(config.invocation_params.dir) / head).resolve() == Path(path).resolve():
            return True
    return False


_NATIVE = {}


def _native(path):
    """`_attempt.pytest_native(path)`, decided once per file per pytest process. pytest asks `_bridged` about every file of
    the folder once per file argument, and the decision reads and parses the file, so it is kept against the file's
    stamp (modified time, size): a file that changes within the process is decided again."""
    key = str(path)
    try:
        info = os.stat(key)
    except OSError:
        return _attempt.pytest_native(key)
    stamp = (info.st_mtime_ns, info.st_size)
    seen = _NATIVE.get(key)
    if seen is None or seen[0] != stamp:
        seen = _NATIVE[key] = (stamp, _attempt.pytest_native(key))
    return seen[1]


def _bridged(path, config):
    if not _here(path) or not _catalog.proof_name(path.name) or os.environ.get("HARNESS_PROOF_TIMEOUT_S"):
        return False
    if path.suffix == ".py":
        return not _native(path) and not _names_a_case(config, path)
    return True


def _timeout(path, item=None):
    """A proof's base deadline: the runner's own decision (`_deadline.timeout_for`), so a proof whose honest run
    is close to the flat bound is not timed out on a quiet machine, let alone a loaded one. `item` adds that
    child's shared pass. Collection order leaves it out: every worker must sort alike, and these passes are written
    while the run goes."""
    return _deadline.timeout_for(str(path), _TIMEOUTS, _KNOWN, item=item)


# The temp folder the run started in, before any case points TMP at its own root: a worker and its controller share it.
_RUN_TEMP = tempfile.gettempdir()


def _hang_path(uid, nodeid):
    """Where an xdist worker leaves a hung case's report for its controller. The name carries the pace files' prefix,
    so `_deadline.sweep_paces` removes one a controller never read."""
    digest = hashlib.sha1(nodeid.encode("utf-8")).hexdigest()[:16]
    return os.path.join(_RUN_TEMP, "%s%s_hang_%s.txt" % (_deadline.PACE_PREFIX, uid, digest))


def _hang(item, seconds, factor):
    """The watchdog of a case that outran its deadline. A hung test has no one to end it, so this names the case on the
    real stderr with what it printed so far and every thread's stack and ends the process: under `-p no:xdist` the
    run, under xdist one worker, which the controller reports as crashed while running the case. A worker's stderr
    never reaches its controller, so a worker also leaves the report in `_hang_path`, which the controller adds to the
    crash report (`pytest_handlecrashitem`)."""
    try:
        capture = item.config.pluginmanager.getplugin("capturemanager")
        printed = ""
        if capture:
            capture.suspend_global_capture()
            out, err = capture.read_global_capture()
            printed = (out or "") + (err or "")
        text = ("\nHANG: %s ran past %gs (its bound %gs, x%.1f at the run's pace); ending the process\n"
                % (item.nodeid, seconds * factor, seconds, factor))
        if printed:
            text += "HANG output so far:\n%s\n" % printed.rstrip("\n")
        sys.__stderr__.write(text)
        sys.__stderr__.flush()
        faulthandler.dump_traceback(file=sys.__stderr__, all_threads=True)
        uid = getattr(item.config, "workerinput", {}).get("testrunuid")
        if uid:
            with open(_hang_path(uid, item.nodeid), "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                faulthandler.dump_traceback(file=fh, all_threads=True)
    finally:
        os._exit(1)


@pytest.hookimpl(optionalhook=True)
def pytest_handlecrashitem(crashitem, report, sched):
    """xdist's report of a worker that died running `crashitem`: the hang report its watchdog left, when there is one."""
    uid = getattr(getattr(report, "node", None), "workerinput", {}).get("testrunuid")
    if not uid:
        return
    path = _hang_path(uid, crashitem)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        os.remove(path)
    except OSError:
        return
    report.longrepr = "%s\n%s" % (report.longrepr, text.strip("\n"))


def _watch(item, seconds, done):
    """Ends the process when `item` runs past `seconds` stretched by the run's pace, read again every
    `STRETCH_RECHECK_S` while the case runs: load that most cases of the run share does not end one, a case slower
    than its peers still ends, and load that hits only some cases moves the pace little, so those can end too. A case that ends first is left alone."""
    began = time.monotonic()
    while True:
        factor = _PACE.factor()
        left = began + seconds * factor - time.monotonic()
        if left <= 0:
            _hang(item, seconds, factor)
        if done.wait(min(left, _attempt._STRETCH_RECHECK_S)):
            return


@pytest.fixture(autouse=True)
def _proof_environment(request):
    """A pytest file ran under `run_proof`: a clean runner's environment, a temp root and home of its own, and its file's
    deadline. Collected in process it gets the same for each case: the environment `proof_env` builds is applied
    around the case and the caller's put back, and a watchdog ends a hang past the deadline, stretched by the run's
    pace. Inside a proof the runner already did both, so nothing is applied twice."""
    if os.environ.get("HARNESS_PROOF_TIMEOUT_S"):
        yield
        return
    timeout = _timeout(Path(str(request.node.path)))
    temp_root = tempfile.mkdtemp(prefix="harness_proof_")
    caller = dict(os.environ)

    def become(env):
        for name in set(os.environ) - set(env):
            del os.environ[name]
        os.environ.update(env)

    env = _attempt.proof_env(temp_root, timeout, root=str(CLAUDE.parent), pytest_lane=True)
    # The machine's temp folder and system git config stay: pytest's tmp_path holds a case's own folders, and the floor's
    # delete rows judge the real temp. A module-scoped fixture builds its repositories before the first case, so a case
    # that saw another system config (Git for Windows sets `core.autocrlf=true`) would read them as dirty, which is how
    # the floor's clone rows failed. The session's identity, index, global config and home are what leak.
    for name in (*_attempt._TEMP_ENV, "GIT_CONFIG_NOSYSTEM"):
        if name in caller:
            env[name] = caller[name]
        else:
            env.pop(name, None)
    become(env)
    done = threading.Event()
    watchdog = threading.Thread(target=_watch, args=(request.node, timeout, done), daemon=True)
    watchdog.start()
    try:
        yield
    finally:
        done.set()
        watchdog.join(1.0)
        become(caller)
        _attempt._remove_temp_root(temp_root)


@pytest.fixture(scope="session")
def bridge():
    """This module. `import conftest` names whichever conftest pytest loaded last (the floor's one beside this folder's)."""
    return _THIS


class ProofFailed(Exception):
    pass


_REUSE = {"cache": None, "built": False}


def _pass_cache():
    """The main-check profile's pass cache, built once per worker (D2): None unless this run is the main check
    (`HARNESS_MAIN_CHECK` carries the landed tip) and the run may reuse (`HARNESS_NO_PASS_CACHE` is unset)."""
    if not _REUSE["built"]:
        _REUSE["built"] = True
        tip = os.environ.get("HARNESS_MAIN_CHECK")
        if tip and not os.environ.get("HARNESS_NO_PASS_CACHE"):
            saved = list(sys.path)
            sys.path[:0] = [str(CLAUDE / "scripts")]
            try:
                import harness_tests
                _REUSE["cache"] = harness_tests._PassCache(str(CLAUDE.parent), profile=True, tip=tip, lane=True)
            except (ImportError, RuntimeError, OSError):
                _REUSE["cache"] = None
            finally:
                sys.path[:] = saved
    return _REUSE["cache"]


def _reusable(path):
    """Whether the main check may reuse this proof at all (D1): `evidence.eligible` owns the rule and its reasons."""
    return _evidence.eligible(str(path), _POLICY.serial, _QUARANTINE)


def _run_case(path, shard=None, shards=1):
    """One bridged proof (or one of its shards): the run's pace stretches its deadline while it runs, and a pass
    feeds its own ratio back for the proofs that start next. A failure feeds nothing, since a slow failure is no
    load a peer answers for. In the main check the proof goes through the pass cache: a would-hit pass reuses the
    row it stands on, and about one in five runs anyway (`evidence.attempt`). Returns `(result, row, verified)`."""
    cache = _pass_cache() if _reusable(path) else None
    item = _deadline.item_name(str(path), shard, shards) if _SHARED_RUN else None

    def launch(recheck, sink):
        return _attempt.run_proof(str(path), timeout=_timeout(path, item), root=str(CLAUDE.parent), pytest_lane=True,
                                  stretch=_PACE.factor, shard=shard, shards=shards, typed=True, reads_sink=sink)

    outcome = _evidence.attempt(cache, str(path), launch, verify=cache is not None,
                                tip=cache.tip if cache else None,
                                run_id=os.environ.get("HARNESS_MAIN_CHECK_RUN"),
                                shard=shard, shards=shards)
    if outcome.result.status == "pass":
        _PACE.observe(outcome.result.run_s, _deadline.recorded_time(str(path), _KNOWN))
        if item and outcome.row is None:
            _deadline.record_shared_pass(str(CLAUDE), item, outcome.result.run_s)
    return outcome.result, outcome.row, outcome.verified, outcome.unobserved, outcome.evict_failed, outcome.missed


class ProofItem(pytest.Item):
    def __init__(self, *, shard=None, shards=1, **kwargs):
        super().__init__(**kwargs)
        self.shard, self.shards = shard, shards

    def runtest(self):
        result, row, verified, unobserved, evict_failed, missed = _run_case(self.path, self.shard, self.shards)
        if row is not None:
            # D8: a reuse names the tip and run its byte-identical pass stands on, in the junit the close reads.
            self.user_properties.append(("reused", "%s:%s" % (row.get("tip") or "-", row.get("run") or "-")))
        elif verified and result.status in ("pass", "fail"):
            # Only a run that reached a verdict is a verify result: a skip or a cannot-run proves nothing.
            self.user_properties.append(("reuse_verify", "pass" if result.status == "pass" else "red"))
        if missed is not None:
            # Why the profile cache ran the proof (the parts that moved), so the close can tally why nothing reused.
            self.user_properties.append(("reuse_miss", ",".join(missed) or "no row"))
        if unobserved:
            # A profile run that recorded no pass names why, so the close's `0 reused` never reads as normal.
            self.user_properties.append(("unobserved", unobserved))
        if evict_failed:
            # A sampled red whose row could not be deleted names why, so a stranded pass never reads as normal.
            self.user_properties.append(("reuse_evict", evict_failed))
        if result.status == "platform-skip":
            found = re.search(r"^(?:# )?PLATFORM-SKIP-PROOF (.*)$", result.detail, re.M)
            pytest.skip(found.group(1) if found else "platform skip")
        if result.status != "pass":
            excerpt = "\n".join(_excerpt.excerpt(result.detail, 60, lead=1 if result.timeout else 0))
            raise ProofFailed(f"{self.path.name}: {result.status}\n{excerpt}")

    def repr_failure(self, excinfo):
        if isinstance(excinfo.value, ProofFailed):
            return str(excinfo.value)
        return super().repr_failure(excinfo)

    def reportinfo(self):
        # The failure header names the file (every case is `proof`); a line number, since pytest's skip report
        # asserts one for every item a skip mark reaches.
        return self.path, 0, self.path.name


class ProofFile(pytest.File):
    def collect(self):
        for index, count in _attempt.shard_plan(self.path, root=str(CLAUDE.parent)):
            yield ProofItem.from_parent(
                self, name="proof" if count == 1 else "proof[%d/%d]" % (index + 1, count),
                shard=index, shards=count)


def pytest_addoption(parser):
    parser.addoption("--harness-all", action="store_true",
                     help="also run adaptation.json's proof_excluded and proof_heavy proofs (harness_tests.py --all)")
    parser.addoption("--harness-serial", action="store_true",
                     help="run only adaptation.json's proof_serial proofs, alone (-p no:xdist); none is a pass")
    parser.addoption("--harness-targets", metavar="FILE",
                     help="collect only the proofs FILE names, one path per line (main_check.py's range pass)")


_TARGETS = pytest.StashKey()


def _named_targets(config, listing):
    """What `--harness-targets` keeps: each file `listing` names and the folders that hold one. A name this folder cannot
    collect refuses the run, since dropping it would lose its coverage with no red."""
    base = Path(config.invocation_params.dir)
    with open(base / listing, encoding="utf-8") as fh:
        files = [(base / line).resolve() for line in fh.read().splitlines() if line]
    lost = [str(path) for path in files if HERE not in path.parents or not path.is_file()]
    if lost:
        raise pytest.UsageError("--harness-targets names no proof file under %s: %s" % (HERE, ", ".join(lost)))
    return {entry for path in files for entry in (path, *path.parents)}


def pytest_ignore_collect(collection_path, config):
    """Under `--harness-targets` pytest opens nothing in this folder that the file does not name, so an unnamed proof is
    neither read by the bridge nor imported."""
    wanted = config.stash.get(_TARGETS, None)
    if wanted is None:
        return None
    path = collection_path.resolve()
    return True if HERE in path.parents and path not in wanted else None


def pytest_pycollect_makemodule(module_path, parent):
    if _bridged(module_path, parent.config):
        return ProofFile.from_parent(parent, path=module_path)
    return None


def pytest_collect_file(file_path, parent):
    if file_path.suffix != ".py" and _bridged(file_path, parent.config):
        return ProofFile.from_parent(parent, path=file_path)
    return None


def _shared(config):
    """True inside an xdist worker that shares the machine with others."""
    return getattr(config, "workerinput", {}).get("workercount", 1) > 1


def pytest_configure(config):
    global _PACE, _SHARED_RUN
    _SHARED_RUN = _shared(config)
    # xdist sets the run's uid in every worker's environment, so the workers of one run share one pace file and two
    # runs on the machine never mix. Only a worker's uid is its own run's: a run with no workers inherits a parent
    # run's uid, so it keeps its pace in memory, and so does a proof's own nested pytest (`HARNESS_PROOF_TIMEOUT_S`).
    nested = os.environ.get("HARNESS_PROOF_TIMEOUT_S")
    worker = hasattr(config, "workerinput") and not nested
    _PACE = _deadline.LivePace(_deadline.pace_path(os.environ.get("PYTEST_XDIST_TESTRUNUID") if worker else None))
    if not nested and not hasattr(config, "workerinput"):
        _deadline.sweep_paces()  # once per run, from the controller: each run leaves one pace file behind
    if config.getoption("harness_serial") and config.getoption("numprocesses", default=0):
        raise pytest.UsageError("--harness-serial requires -p no:xdist (or -n 0)")
    if config.getoption("harness_targets"):
        config.stash[_TARGETS] = _named_targets(config, config.getoption("harness_targets"))
    # `run_proof` gives a proof two case jobs (HARNESS_CASE_JOBS). Under `-n` each worker already holds a CPU, so those
    # jobs would oversubscribe the machine (b3 measured five proofs red only at 24 workers); a worker's proofs run one
    # case at a time. A value the caller set stays.
    if _shared(config):
        os.environ.setdefault("HARNESS_CASE_JOBS", "1")
    # After the opening pair every worker holds (xdist's floor, `_spread_opening_pairs`), `load` tops a worker up by this
    # many cases as it frees, so the next long proof goes to the first worker to finish. A chunk the caller set stays.
    if getattr(config.option, "maxschedchunk", 0) is None:
        config.option.maxschedchunk = 1


def _spread_opening_pairs(items, workers):
    """`items` (longest first) reordered so each worker's opening pair holds one long proof and one from the short end.
    xdist's `load` schedule sends every worker two consecutive items before any case runs (its floor, whatever
    `maxschedchunk` says) and a sent case never moves, so with the longest proofs sorted first the two longest both went
    to worker 0 and ran in series. Fewer than two items per worker are sent one each, and the sort already spreads them."""
    if len(items) < 2 * workers:
        return items
    heads, fillers = items[:workers], items[-workers:]
    pairs = [case for pair in zip(heads, reversed(fillers)) for case in pair]
    return pairs + items[workers:-workers]


def pytest_collection_modifyitems(config, items):
    every = config.getoption("harness_all", default=False)
    shared = _shared(config)
    if config.getoption("harness_serial", default=False):
        kept = [item for item in items if _here(item.path) and Path(str(item.path)).name in _POLICY.serial]
        config.hook.pytest_deselected(items=[item for item in items if item not in kept])
        items[:] = kept
    # Workers take cases in collection order: the proofs with a named bound are the long ones, so they start first, and
    # within a bound a bridged proof (a whole file) starts before a single pytest case.
    items.sort(key=lambda item: (-_timeout(Path(str(item.path))), not isinstance(item, ProofItem)) if _here(item.path)
               else (0, True))
    if shared:
        items[:] = _spread_opening_pairs(items, config.workerinput["workercount"])
    for item in items:
        path = Path(str(item.path))
        if not _here(path):
            continue
        name, reason = path.name, None
        if not every and name in _POLICY.excluded:
            reason = f"proof_excluded: {_POLICY.excluded[name]} (--harness-all runs it)"
        elif not every and name in _POLICY.heavy:
            reason = f"proof_heavy: {_POLICY.heavy[name]} (--harness-all runs it)"
        elif shared and name in _POLICY.serial:
            reason = f"proof_serial: {_POLICY.serial[name]}; it runs alone: python -m pytest -p no:xdist {name}"
        if reason:
            item.add_marker(pytest.mark.skip(reason=reason))
        elif name in _QUARANTINE:
            item.add_marker(pytest.mark.xfail(strict=False, reason=f"quarantined: {_QUARANTINE[name]}"))


def pytest_sessionfinish(session, exitstatus):
    if session.config.getoption("harness_serial", default=False) and exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
        session.exitstatus = pytest.ExitCode.OK


_DESELECTED_PROOFS = []


def pytest_deselected(items):
    _DESELECTED_PROOFS.extend(item for item in items if isinstance(item, ProofItem))


def _refusal(path, selector, case):
    rel = path.relative_to(CLAUDE.parent).as_posix()
    return ("pytest sees `%s` as one `proof` item, so %s cannot reach its cases. Run one case alone: "
            "`HARNESS_CASES_ONLY=%s python3 %s`. A test function the file defines: `python3 -m pytest %s::<test>`."
            % (rel, selector, case, rel, rel))


def _named_hybrid_refusal(config):
    """The refusal for a `file::case` argument that names a hybrid proof (pytest finds no such node in it), or None."""
    for arg in config.invocation_params.args:
        head, sep, name = str(arg).partition("::")
        if not sep:
            continue
        path = (Path(config.invocation_params.dir) / head).resolve()
        if _here(path) and path.suffix == ".py" and path.is_file() and not _attempt.pytest_native(str(path)):
            return _refusal(path, "`%s`" % arg, name)
    return None


@pytest.hookimpl(wrapper=True)
def pytest_collection(session):
    """Refuses a selector that reaches no case of a bridged proof: a `file::case` that finds nothing (pytest's `not found`),
    or a `-k` that drops the proof and leaves nothing collected (exit 5, no reason). A run that collects another item
    keeps its `-k` as pytest reads it."""
    config = session.config
    _DESELECTED_PROOFS.clear()
    try:
        result = yield
    except pytest.UsageError as exc:
        refusal = _named_hybrid_refusal(config)
        if refusal is None:
            raise
        raise pytest.UsageError(*exc.args, refusal) from exc
    if config.option.keyword and not session.items and _DESELECTED_PROOFS:
        path = Path(str(_DESELECTED_PROOFS[0].path))
        raise pytest.UsageError(_refusal(path, "`-k`", "<name part>"))
    return result


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    report = (yield).get_result()
    path = getattr(collector, "path", None)
    if (isinstance(collector, pytest.Module) and path is not None and report.outcome == "passed" and not report.result
            and (path.name.startswith("test_") or path.name.endswith("_test.py"))):
        report.outcome = "failed"
        report.longrepr = ("%s collects no test: a pytest file defines a `def test_` or a `class Test`; a script-style "
                           "proof runs from its `if __name__ == \"__main__\":` block, which the proof bridge runs as one "
                           "case." % path.name)
