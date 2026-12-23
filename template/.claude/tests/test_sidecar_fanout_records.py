#!/usr/bin/env python3
"""RED-first proof: `tools/sidecar_fanout.py` must not leave two full copies of one stream-json
run on disk. `-P <label>.stream` and the captured `<label>.out.json` were byte-identical for every
stream-json job (observed 2026-09-13: three pairs at 3.85 MB / 3.29 MB / 1.63 MB under
`.claude/scratch/harness-ad6ec4-finish-records/`).

The runner builds its record from the child's final stdout, which the fan-out captures into `<label>.out.json`
(`tools/ladder_ingest.py`'s documented deliverable). The `-P` stream's only job is a LIVE one: the stall check and a human
tailing a running job. Once the child exits, a second full copy earns nothing.

A fake launcher plays the same -P/stdout tee a real one does: it writes matching content to BOTH
the -P path and its own stdout, so `sf.run_jobs` exercises the real post-exit code path.

Run: python3 .claude/tests/test_sidecar_fanout_records.py
"""
import importlib.util
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "tools", "sidecar_fanout.py")
spec = importlib.util.spec_from_file_location("sf_records", MOD)
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

TMP = tempfile.mkdtemp(prefix="sfanout_rec_")

STREAM_BODY = "\n".join(
    ['{"type":"system","subtype":"init"}']
    + ['{"type":"assistant","message":{"content":[{"type":"text","text":"line %d"}]}}' % i
       for i in range(200)]
    + ['{"type":"result","subtype":"success","result":"final deliverable text","num_turns":3}']
) + "\n"


def _read(path):
    return open(path, encoding="utf-8").read() if os.path.isfile(path) else None


_FAKE_LAUNCHER = os.path.join(TMP, "fake_launcher.py")
with open(_FAKE_LAUNCHER, "w", encoding="utf-8") as _fh:
    _fh.write(
        "import sys\n"
        "body = open(sys.argv[1], encoding='utf-8').read()\n"
        "if '-P' in sys.argv:\n"
        "    open(sys.argv[sys.argv.index('-P') + 1], 'w', encoding='utf-8').write(body)\n"
        "sys.stdout.write(body)\n"
        "sys.exit(int(sys.argv[2]))\n"
    )
_BODY_FILE = os.path.join(TMP, "body.jsonl")
open(_BODY_FILE, "w", encoding="utf-8").write(STREAM_BODY)


def _fake_launcher_argv(progress_path, exit_code=0, with_progress=True):
    """Mimics a real sidecar launcher's tee: writes STREAM_BODY to -P AND to its own stdout.

    Argv[:6] is what `run_jobs` prints per dispatch -- routed through a body FILE, never inline
    code, so a printed argv stays short instead of echoing the whole payload.
    """
    argv = [sys.executable, _FAKE_LAUNCHER, _BODY_FILE, str(exit_code)]
    if with_progress:
        argv += ["-P", progress_path]
    return argv


def _run_one(label, exit_code=0, with_progress=True):
    out_dir = os.path.join(TMP, label)
    os.makedirs(out_dir, exist_ok=True)
    stream_path = os.path.join(out_dir, "%s.stream" % label)
    out_path = os.path.join(out_dir, "%s.out.json" % label)
    argv = _fake_launcher_argv(stream_path, exit_code=exit_code, with_progress=with_progress)
    results = sf.run_jobs([(label, argv, out_path)], 1, out_dir)
    return results[label], stream_path, out_path


CASES = []


def case(name, fn):
    CASES.append((name, fn))


_res, _stream_path, _out_path = _run_one("dupcheck")

case("the run exits clean",
     lambda: _res["exit"] == 0)

case("the archival copy (.out.json) keeps the FULL deliverable -- the same text "
     "sc_resume_loop's classifier and the -R record are built from",
     lambda: _read(_out_path) == STREAM_BODY)

case("the -P stream is NOT a second full copy once the run has completed",
     lambda: _read(_stream_path) != STREAM_BODY)

case("...it is bounded to a small fraction of the archival copy's size",
     lambda: len(_read(_stream_path) or "") < len(STREAM_BODY) / 4)

case("...and it points at the archival copy rather than losing the reference",
     lambda: os.path.basename(_out_path) in (_read(_stream_path) or ""))

# A failed run still leaves the FULL deliverable text in .out.json (nothing here is lost on
# failure), and the stream is bounded exactly the same as a clean run.
_res_fail, _stream_fail, _out_fail = _run_one("failcheck", exit_code=1)

case("a non-zero exit still keeps the full text in .out.json",
     lambda: _res_fail["exit"] == 1 and _read(_out_fail) == STREAM_BODY)

case("...and the stream is bounded the same way on a failed run",
     lambda: _read(_stream_fail) != STREAM_BODY
             and len(_read(_stream_fail) or "") < len(STREAM_BODY) / 4)

# Defensive: a job shape with no -P at all (no progress file ever created) must not crash the
# bounding step -- it has nothing to bound.
_res_nop, _stream_nop, _out_nop = _run_one("nopcheck", with_progress=False)

case("a job with no -P stream does not crash the post-run bounding step",
     lambda: _res_nop["exit"] == 0 and not os.path.exists(_stream_nop)
             and _read(_out_nop) == STREAM_BODY)


def the_runner_alone_waits_for_memory():
    """The detached runner waits for room itself (`job_runner.wait_for_room`), so the fan-out starts each launch once
    and no memory step of its own; a 12 that reaches it is a wait that hit its `-T` bound, and ends the job."""
    from pathlib import Path
    from unittest.mock import patch
    folder = Path(TMP) / "memory"; folder.mkdir()
    stub = folder / "stub.py"
    stub.write_text("import sys\nfrom pathlib import Path\n"
                    "r=sys.argv[sys.argv.index('-R')+1]\n"
                    "Path(r+'.pid').write_text('claimed')\n"
                    "code=0 if '.attempt' in r else 12  # a relaunch ends, so a retrying fan-out fails here, not hangs\n"
                    "Path(r+'.journal.jsonl').write_text('{\"event\": \"ended\", \"code\": %d, \"ran\": false}\\n' % code)\n",
                    encoding="utf-8")
    started, real_call, real_run = [], sf.subprocess.call, sf.subprocess.run

    def call(argv, **kw):
        started.append("launch")
        return real_call(argv, **kw)

    def run(argv, **kw):
        if "launch_memory" in " ".join(str(a) for a in argv):
            started.append("fan-out memory step")
        return real_run(argv, **kw)
    with patch.object(sf.subprocess, "call", call), patch.object(sf.subprocess, "run", run):
        argv = [sys.executable, str(stub), "-R", str(folder / "memory.record.json"), "-X"]
        result = sf.run_jobs([("memory", argv, str(folder / "out.json"))], 1, folder)["memory"]
    assert (result["exit"], started) == (12, ["launch"]), (result["exit"], started)
    return True


case("the runner alone waits for memory: one launch, and its 12 ends the job", the_runner_alone_waits_for_memory)


def a_launch_call_holds_its_jobs_lock():
    """Two fan-outs on one out dir: the runner that loses a record's claim is alive for a moment, and the winner's
    duplicate check must not meet it, or both refuse and the job runs nowhere. One launch call per label at a time."""
    from pathlib import Path
    from unittest.mock import patch
    import _file_lock
    folder = Path(TMP) / "locked"; folder.mkdir()
    held = []

    def call(argv, **kw):
        handle = _file_lock.acquire(str(folder / "a.launch.lock"), 0)
        held.append(handle is None)
        _file_lock.release(handle)
        return 0
    with patch.object(sf.subprocess, "call", call):
        sf.run_jobs([("a", [sys.executable, "stub.py"], str(folder / "a.out.json"))], 1, folder)
    assert held == [True], held
    assert not list(folder.glob("*.lock")), "the lock leaves nothing in the out dir"
    return True


case("a job's launch call holds that job's lock, and leaves no lock file", a_launch_call_holds_its_jobs_lock)


def the_refusal_line_is_the_refusal_not_a_warning_before_it():
    path = os.path.join(TMP, "warned.err")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[sidecar] CLAUDE_CODE_SESSION_ID is unset: launch is not tracked.\n"
                 "[sidecar] REFUSED: the re-pay check found this work finished and paid\n")
    return sf._refusal_line(path).startswith("[sidecar] REFUSED")


case("the refusal line a caller prints is the refusal, not a warning printed before it",
     the_refusal_line_is_the_refusal_not_a_warning_before_it)


_BRIEF = os.path.join(TMP, "brief.md")
_with_brief = sf._inventory_job("j", ["bash", "anthropic_sidecar.sh", "-f", _BRIEF, "-R", "r.json"], "id", "r.json")
_without_brief = sf._inventory_job("j", ["bash", "anthropic_sidecar.sh", "-R", "r.json"], "id", "r.json")
case("an inventory job records the absolute path of the launcher's -f prompt file",
     lambda: _with_brief.get("brief") == os.path.abspath(_BRIEF))
case("an inventory job for a launch with no -f carries no brief",
     lambda: "brief" not in _without_brief)


_grouped = sf._inventory_job("j", ["bash", "anthropic_sidecar.sh", "-R", "r.json"], "id", "r.json", wake_with="seats")
case("an inventory job records the wake group its jobs file named as `wakeWith`",
     lambda: _grouped.get("wakeWith") == "seats")
case("an inventory job with no wake group carries no `wakeWith`",
     lambda: "wakeWith" not in _without_brief)


def _write_spec(spec):
    import json
    path = os.path.join(TMP, "spec_%d.json" % len(os.listdir(TMP)))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(spec, fh)
    return path


def _refuses(jobs):
    try:
        sf.wake_groups(jobs)
    except sf.JobError:
        return True
    return False


case("wake_groups maps each grouped label to its group and puts an ungrouped job in the call's group",
     lambda: sf.wake_groups([{"label": "a", "wakeWith": "seats"}, {"label": "b"}, {"label": "c", "wakeWith": "seats"}])
     == {"a": "seats", "b": "call", "c": "seats"})
# Jobs launched together wake the session once, at the last end: each wake re-reads the whole context. A job whose
# result the session needs before the others says `wakeWith: "alone"`, and no other job holds its wake. An author's
# result is always actionable on its own (merge it, launch what it gates), so an ungrouped author is alone.
case("wake_groups puts an ungrouped author alone and every other ungrouped job of one call in one group",
     lambda: sf.wake_groups([{"label": "a", "kind": "author"}, {"label": "b", "kind": "scout"}, {"label": "c"}])
     == {"a": "alone", "b": "call", "c": "call"})
case("a job that says wakeWith alone keeps the name and never joins the call's group",
     lambda: sf.wake_groups([{"label": "a", "wakeWith": "alone"}, {"label": "b"}, {"label": "c", "wakeWith": "alone"}])
     == {"a": "alone", "b": "call", "c": "alone"})
case("wake_groups refuses a blank or non-string group",
     lambda: all(_refuses([{"label": "a", "wakeWith": bad}]) for bad in ("", "  ", 3, None, ["x"])))
# Jobs that are pieces of one result wake once, at the last: a declared measurement's arms, and lenses or reviewers,
# whose findings feed one synthesis.
case("wake_groups puts every ungrouped job of a declared measurement in one group",
     lambda: sf.wake_groups([{"label": "a", "kind": "author"}, {"label": "b", "kind": "scout"}],
                            measurement="hold vs nocompact") == {"a": "measurement", "b": "measurement"})
case("wake_groups groups an ungrouped reviewer by kind, an author alone and the rest by call",
     lambda: sf.wake_groups([{"label": "r1", "kind": "reviewer"}, {"label": "s1", "kind": "scout"},
                             {"label": "w1", "kind": "author"}])
     == {"r1": "lenses", "s1": "call", "w1": "alone"})
case("a job's own wakeWith name outranks the measurement and kind defaults",
     lambda: sf.wake_groups([{"label": "a", "kind": "reviewer", "wakeWith": "solo"}, {"label": "b", "kind": "reviewer"}],
                            measurement="m") == {"a": "solo", "b": "measurement"})
case("jobs_measurement reads a jobs file's top-level measurement, and None for a bare list or a blank one",
     lambda: [sf.jobs_measurement(_write_spec(spec)) for spec in
              ({"measurement": "hold vs nocompact", "jobs": []}, [{"label": "a"}], {"measurement": "  ", "jobs": []})]
     == ["hold vs nocompact", None, None])


def _grouped_inventory():
    out_dir = os.path.join(TMP, "grouped_inventory")
    os.makedirs(out_dir, exist_ok=True)
    planned = [(label, _fake_launcher_argv(os.path.join(out_dir, label + ".stream")), os.path.join(out_dir, label + ".out.json"))
               for label in ("g1", "g2", "solo")]
    sf.run_jobs(planned, 2, out_dir, wake_groups={"g1": "seats", "g2": "seats"})
    import json
    path = next(f for f in os.listdir(out_dir) if f.endswith(".inventory.json"))
    with open(os.path.join(out_dir, path), encoding="utf-8") as fh:
        return {job["label"]: job.get("wakeWith") for job in json.load(fh)["jobs"]}


case("run_jobs writes each job's wake group into the fan-out inventory the watcher reads",
     lambda: _grouped_inventory() == {"g1": "seats", "g2": "seats", "solo": None})


# X1 S6: a real launch's journal ends the detached record; `.exit` is not needed. The copies come from
# tests/fixtures/sidecar_journal, with the named suffixes dropped and the dead launch's `.pid` kept.
JOURNAL_FIXTURES = os.path.join(HERE, "fixtures", "sidecar_journal")


def _real_launch_copy(kind, label, drop):
    root = tempfile.mkdtemp(prefix="sf_s6_")
    for name in os.listdir(os.path.join(JOURNAL_FIXTURES, kind)):
        if not name.endswith(tuple(drop)):
            with open(os.path.join(JOURNAL_FIXTURES, kind, name), "rb") as src, \
                    open(os.path.join(root, name), "wb") as dst:
                dst.write(src.read())
    return os.path.join(root, label + ".record.json")


def _s6_attempt_state():
    state, detail = sf._attempt_state(_real_launch_copy("failed_launch", "failed", (".exit",)))
    if (state, "exit=3" in detail) != ("finished", True):
        raise AssertionError((state, detail))
    return True


def _s6_wait_detached():
    got = sf._wait_detached(_real_launch_copy("failed_launch", "failed", (".exit",)), poll_interval=0.01)
    if got != (3, False):
        raise AssertionError(got)
    return True


case("S6 _attempt_state reads an ended journal row as finished", _s6_attempt_state)
case("S6 _wait_detached returns the journal's code", _s6_wait_detached)


def main():
    failed = 0
    total = 0
    for name, fn in CASES:
        try:
            ok = bool(fn())
            detail = ""
        except Exception as exc:
            ok, detail = False, "  raised %s: %s" % (type(exc).__name__, exc)
        failed += not ok
        total += 1
        print("%s %s%s" % ("ok  " if ok else "FAIL", name, detail))

    print("\n%d/%d passed" % (total - failed, total))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
