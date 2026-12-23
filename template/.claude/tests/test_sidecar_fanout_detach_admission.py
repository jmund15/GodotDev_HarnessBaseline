#!/usr/bin/env python3
"""RED-first proof: a `--detach` fan-out tells its caller, before it returns, whether each job was admitted or
refused, and a capacity refusal that only the detached child found moves the job to its next plan.

The failure this proves: a haiku job detached on plan anthropic-secondary; the detached child
refused before any model call (`.exit` 10, `[sidecar] REFUSING haiku (claude-haiku-5-5): anthropic-secondary
five_hour window 98% used, at its 98% dispatch floor`), and the caller, told only `fan-out detached`, said the
job was running. The admission observable is `<label>.stream`: the runner truncates its `-P` file right
after the last gate and before the model child, so a stream written since the launch means every pre-spend check
passed, and an `.exit` in PLAN_REFUSAL_EXITS with no such stream means nothing ran.

Fakes only: a fake runner script plants `.pid`/`.err`/`.exit`/`.stream` as a detached wrapper would, and the
driver's liveness answer is planted. No process is a real runner and nothing is billed.

Run: python3 .claude/tests/test_sidecar_fanout_detach_admission.py
"""
import contextlib
import glob
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
from unittest import mock

from _platform_skip import skip

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("sf_detach_admission", os.path.join(HERE, "..", "tools", "sidecar_fanout.py"))
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

TMP = tempfile.mkdtemp(prefix="sfanout_admit_")
REFUSAL = ("[sidecar] REFUSING haiku (claude-haiku-5-5): anthropic-secondary five_hour window 98% used, "
           "at its 98% dispatch floor")
PID_LINE = "2026-10-26T20:00:00Z launch=1 pid=4242\n"

FAKE = os.path.join(TMP, "fake_runner.py")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(
        "import json, os, sys\n"
        "a = sys.argv\n"
        "rec = a[a.index('-R') + 1]\n"
        "mode = {'anthropic-secondary': 'refuse', 'anthropic-limit': 'limit'}.get(a[1], 'admit')\n"
        "open(rec + '.pid', 'w').write('2026-10-26T20:00:00Z pid=4242\\n')\n"
        "open(os.path.join(os.path.dirname(rec), 'calls.log'), 'a').write(a[1] + ' ' + mode + '\\n')\n"
        "def row(event, **more):\n"
        "    open(rec + '.journal.jsonl', 'a').write(json.dumps(dict(event=event, **more)) + '\\n')\n"
        "if mode == 'refuse':\n"
        "    print(%r, file=sys.stderr)\n"
        "    row('ended', code=10, ran=False)\n"
        "elif mode == 'limit':\n"
        "    row('child-started'); row('ended', code=10, ran=True)\n"
        "else:\n"
        "    row('child-started'); row('ended', code=0, ran=True)\n" % REFUSAL
    )


# The plans the jobs run on; the fake runner decides what happens from the plan it is given.
REFUSER, LIMITER, SPARE = "anthropic-secondary", "anthropic-limit", "anthropic"


def job_argv(out_dir, label, plan):
    return [sys.executable, FAKE, plan, "-m", "haiku", "-e", "high", "-l", label,
            "-R", sf._posix(os.path.join(out_dir, label + ".record.json")),
            "-P", sf._posix(os.path.join(out_dir, label + ".stream")), "-X"]


def fresh():
    d = tempfile.mkdtemp(dir=TMP)
    out = os.path.join(d, "out")
    os.makedirs(out)
    return out


def drive(label, plan, fallbacks):
    """sf.run_jobs over one detached job whose runner is a fake; (result, stderr text, calls.log text)."""
    out = fresh()
    planned = [(label, job_argv(out, label, plan), os.path.join(out, label + ".out.json"))]
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, 1, out, fallbacks={label: fallbacks} if fallbacks else None)
    calls = os.path.join(out, "calls.log")
    return results[label], err.getvalue(), open(calls, encoding="utf-8").read() if os.path.exists(calls) else ""


class Driver:
    pid = 1

    def poll(self):
        return None


def plant(out, label, *, pid=True, exit_code=None, ran=True, child=False, rec=None):
    """What a runner leaves beside the record: its `started` row, `child-started` once a child runs, `ended`."""
    rec = rec or os.path.join(out, label + ".record.json")
    rows = []
    if pid:  # this process stands for the runner
        rows.append({"event": "started", "pid": os.getpid(), "winpid": os.getpid(),
                     "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    if child:
        rows.append({"event": "child-started"})
    if exit_code is not None:
        rows.append({"event": "ended", "code": exit_code, "ran": ran})
    with open(rec + ".journal.jsonl", "a") as fh:
        fh.write("".join(json.dumps(row) + "\n" for row in rows))
    return rec


def inventory(out, jobs):
    """The driver's inventory of `jobs`: (label, record path) or (label, record path, fields the driver set)."""
    path = os.path.join(out, "fanout-t.inventory.json")
    with open(path, "w") as fh:
        json.dump({"schemaVersion": 1, "fanoutId": "t", "fanoutProcess": "2026-10-26T20:00:00Z pid=1",
                   "jobs": [dict(*more, label=label, recordPath=os.path.abspath(record))
                            for label, record, *more in jobs]}, fh)
    return path


def watch(out, labels, alive=True, wait=1.5, max_parallel=None, plan=None, driver=None, **kw):
    """(printed text, outcome dict, seconds) for sf.await_admission over `labels` planted in `out`. `max_parallel`
    None is the no-flag run: the fan-out names no count."""
    planned = [(l, job_argv(out, l, plan or REFUSER), os.path.join(out, l + ".out.json")) for l in labels]
    real = sf.job_state.process_gone
    sf.job_state.process_gone = lambda pid, stamp: not alive
    buf = io.StringIO()
    t0 = time.time()
    try:
        with contextlib.redirect_stdout(buf):
            outcome = sf.await_admission(driver or Driver(), os.path.join(out, "fanout-t.inventory.json"), planned,
                                         max_parallel, wait=wait, poll=0.05, settle=0.3, **kw)
    finally:
        sf.job_state.process_gone = real
    return buf.getvalue(), outcome, time.time() - t0


CAPPED, FREE = "capped-t", "free-t"


def registry(cap=None):
    capped = {}
    if cap:
        capped["maxChildren"] = {"count": cap, "basis": "test"}
    return {"transports": {CAPPED: capped, FREE: {}}}


def run_pool(plan, count, max_parallel, cap=None, hold=0.25):
    """(peak jobs at once, results) for `count` flat jobs on `plan`, each held `hold` seconds."""
    out = fresh()
    planned = [("j%d" % n, [a for a in job_argv(out, "j%d" % n, plan) if a != "-X"], os.path.join(out, "j%d.out.json" % n))
               for n in range(count)]
    live, peak, guard = [0], [0], threading.Lock()

    def call(argv, **kwargs):
        with guard:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(hold)
        with guard:
            live[0] -= 1
        return 0

    with mock.patch.object(sf.model_registry, "load", return_value=registry(cap)), \
            mock.patch.object(sf.subprocess, "call", side_effect=call), \
            contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, max_parallel, out)
    return peak[0], results


def seven_jobs_on_an_uncapped_transport_start_at_once():
    peak, results = run_pool(FREE, 7, None)
    return peak == 7 and len(results) == 7


def a_job_moved_off_a_refusing_plan_waits_for_a_seat_on_its_new_one():
    out = fresh()
    planned = [(label, job_argv(out, label, plan), os.path.join(out, label + ".out.json"))
               for label, plan in (("holds", CAPPED), ("moved", FREE))]
    live, peak, held, guard = [0], [0], threading.Event(), threading.Lock()

    def call(argv, **kwargs):
        if FREE in argv:
            held.wait()
            return 8
        return 0

    def wait_detached(record):
        with guard:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        held.set()
        time.sleep(0.25)
        with guard:
            live[0] -= 1
        return 0, False

    with mock.patch.object(sf.model_registry, "load", return_value=registry(1)), \
            mock.patch.object(sf.subprocess, "call", side_effect=call), \
            mock.patch.object(sf, "_wait_detached", side_effect=wait_detached), \
            contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, None, out, fallbacks={"moved": [(CAPPED,)]})
    return peak[0] == 1 and [results[label].get("exit") for label in ("holds", "moved")] == [0, 0]


def jobs_beyond_a_transport_cap_wait_for_a_running_one():
    peak, results = run_pool(CAPPED, 7, None, cap=4)
    return peak == 4 and len(results) == 7 and all(r.get("exit") == 0 for r in results.values())


def an_explicit_max_parallel_bounds_the_total():
    peak, results = run_pool(FREE, 5, 2)
    return peak == 2 and len(results) == 5


def every_cap_the_real_registry_declares_has_a_positive_count_and_a_basis():
    data = sf.model_registry.load()
    caps = [sf.model_registry.child_cap(name, data) for name, cfg in data["transports"].items() if cfg.get("maxChildren")]
    return all(cap and isinstance(cap[0], int) and not isinstance(cap[0], bool) and cap[0] > 0
               and str(cap[1] or "").strip() for cap in caps)


def login_registry():
    """Three buckets of one login, the shape of the Google plan: bucket-a holds the login's count and the other two
    share it (`sharedWith`). Each bucket's row names it, as the agy rows name their bucket."""
    transports = {"bucket-a": {"maxChildren": {"count": 2, "basis": "one login"}}}
    for name in ("bucket-b", "bucket-c"):
        transports[name] = {"maxChildren": {"sharedWith": "bucket-a", "basis": "the same login"}}
    models = [{"transport": name, "id": name + "/m", "alias": "row-" + name[-1]} for name in transports]
    return {"transports": transports, "models": models}


def jobs_on_three_buckets_of_one_login_never_exceed_the_login_cap():
    out = fresh()
    planned = []
    for n in range(6):
        label = "j%d" % n
        argv = [a for a in job_argv(out, label, "bucket-" + "abc"[n % 3]) if a != "-X"]
        argv[argv.index("-m") + 1] = "row-" + "abc"[n % 3]
        planned.append((label, argv, os.path.join(out, label + ".out.json")))
    live, peak, guard = [0], [0], threading.Lock()

    def call(argv, **kwargs):
        with guard:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.25)
        with guard:
            live[0] -= 1
        return 0

    with mock.patch.object(sf.model_registry, "load", return_value=login_registry()), \
            mock.patch.object(sf.subprocess, "call", side_effect=call), \
            contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, None, out)
    return peak[0] == 2 and len(results) == 6, "peak %d" % peak[0]


def a_shared_cap_resolves_to_its_owners_count_and_group():
    data = login_registry()
    mr = sf.model_registry
    return (mr.child_cap("bucket-b", data) == (2, "the same login") and mr.child_cap("bucket-a", data)[0] == 2
            and mr.child_cap_members("bucket-c", data) == ["bucket-a", "bucket-b", "bucket-c"]
            and mr.child_cap_members(FREE, registry()) == []), repr(mr.child_cap("bucket-b", data))


def the_registry_rejects_a_shared_cap_that_names_no_counted_transport():
    bad = []
    base = sf.model_registry.load()
    for cap in ({"sharedWith": "nowhere", "basis": "x"}, {"sharedWith": "antigravity-claude", "basis": "x"},
                {"sharedWith": "antigravity", "count": 2, "basis": "x"}, {"sharedWith": "antigravity"},
                {"sharedWith": "opencode", "basis": "x"}):
        data = json.loads(json.dumps(base))
        data["transports"]["antigravity-claude"]["maxChildren"] = {"sharedWith": "antigravity", "basis": "login"}
        data["transports"]["antigravity-argon"]["maxChildren"] = cap
        try:
            sf.model_registry._validate(data, "fixture")
            bad.append(cap)
        except sf.model_registry.RegistryError:
            pass
    good = json.loads(json.dumps(base))
    good["transports"]["antigravity-argon"]["maxChildren"] = {"sharedWith": "antigravity", "basis": "login"}
    try:
        sf.model_registry._validate(good, "fixture")
    except sf.model_registry.RegistryError as exc:
        bad.append("valid shared cap refused: %s" % exc)
    return not bad, repr(bad)


def the_shipped_google_buckets_share_one_login_cap_of_two():
    data = sf.model_registry.load()
    members = sf.model_registry.child_cap_members("antigravity-argon", data)
    return (set(members) == {"antigravity", "antigravity-claude", "antigravity-argon"}
            and {sf.model_registry.child_cap(m, data)[0] for m in members} == {2}), repr(members)


def the_registry_rejects_a_cap_without_a_count_or_basis():
    bad = []
    for cap in ({"count": 0, "basis": "x"}, {"count": True, "basis": "x"}, {"count": 4}, {"count": 4, "basis": " "}, 4):
        data = json.loads(json.dumps(sf.model_registry.load()))
        data["transports"]["codex"]["maxChildren"] = cap
        path = os.path.join(fresh(), "reg.json")
        open(path, "w", encoding="utf-8").write(json.dumps(data))
        try:
            sf.model_registry._validate(data, path)
            bad.append(cap)
        except sf.model_registry.RegistryError:
            pass
    return not bad


def a_queued_job_names_the_transport_cap_that_held_it():
    out = fresh()
    labels = ["a", "b", "c"]
    for label in labels[:2]:
        plant(out, label, child=True)
    inventory(out, [(l, os.path.join(out, l + ".record.json")) for l in labels])
    with mock.patch.object(sf.model_registry, "load", return_value=registry(2)):
        text, outcome, _ = watch(out, labels, wait=5, plan=CAPPED)
    return outcome["c"] == "queued" and "[fanout] c: queued" in text and "capped-t cap of 2" in text and "--max-parallel" not in text


def one_spare_plan_read_serves_every_job_of_a_shape():
    seen = []
    checks = sf._dispatch_checks_module()
    jobs = [{"label": l, "alias": "haiku", "kind": "scout", "promptFile": "p.md"} for l in ("a", "b", "c")]
    with mock.patch.object(checks, "spare_plan_fact", side_effect=lambda *a, **k: seen.append(a[:2]) or "fact"):
        lines = sf.spare_facts(jobs, sf.model_registry.load())
    return len(lines) == 3 and len(seen) == 1 and all("fact" in line for line in lines)


CASES = []


def case(name, fn):
    CASES.append((name, fn))


def refused_child_with_spare_moves():
    res, err, calls = drive("job", REFUSER, [(SPARE,)])
    return (res["exit"] == 0 and "paying with plan anthropic instead" in err and res["preSpawnRefusal"] is False
            and calls.count("admit") == 1 and calls.count("refuse") == 1)


def refused_child_without_spare_stays_refused():
    res, err, calls = drive("job", REFUSER, [])
    return res["exit"] == 10 and res["preSpawnRefusal"] is True and calls.count("refuse") == 1 and "paying with" not in err


def usage_limit_after_spend_is_never_moved():
    res, err, calls = drive("job", LIMITER, [(SPARE,)])
    return res["exit"] == 10 and "paying with" not in err and calls.count("admit") == 0


def refused_child_prints_its_refusal_line():
    out = fresh()
    rec = plant(out, "job", exit_code=10, ran=False)
    inventory(out, [("job", rec, {"refused": REFUSAL})])
    text, outcome, _ = watch(out, ["job"])
    return ("[fanout] job: refused on anthropic-secondary, nothing ran: " + REFUSAL) in text and outcome["job"] == "refused"


def driven_row(fallbacks=None):
    """The inventory row `run_jobs` leaves for one refused job."""
    out = fresh()
    planned = [("job", job_argv(out, "job", REFUSER), os.path.join(out, "job.out.json"))]
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        sf.run_jobs(planned, 1, out, fallbacks=fallbacks)
    return sf.job_state.load_inventory(glob.glob(os.path.join(out, "fanout-*.inventory.json"))[0])["jobs"][0]


def the_driver_writes_a_final_refusal_on_the_jobs_row():
    """The line the caller prints is the one the driver put on the row: it decided not to move the job."""
    row = driven_row()
    return row.get("refused") == REFUSAL, row


def the_driver_writes_a_move_and_the_new_plan_on_the_jobs_row():
    row = driven_row({"job": [(SPARE,)]})
    moves = [(move["to"], move["why"]) for move in row.get("moved", [])]
    return ((row.get("plan"), moves, row.get("refused")) == ("anthropic", [("anthropic", REFUSAL)], None)
            and not row["recordPath"].endswith(os.sep + "job.record.json")), row


def admitted_when_a_child_started_and_the_runner_lives():
    out = fresh()
    inventory(out, [("job", plant(out, "job", child=True))])
    text, outcome, _ = watch(out, ["job"])
    return "[fanout] job: admitted on anthropic-secondary (haiku, high)" in text and outcome["job"] == "admitted"


def undecided_job_ends_the_wait_in_bound():
    """A runner with no child yet is not an admission, whatever stream an earlier attempt left."""
    out = fresh()
    inventory(out, [("job", plant(out, "job"))])
    open(os.path.join(out, "job.stream"), "w").write("{}\n")
    text, outcome, _ = watch(out, ["job"], wait=0.6)
    return outcome["job"] == "undecided" and "admitted" not in text and "undecided" in text


def moved_job_is_reported_refused_then_admitted():
    out = fresh()
    first = plant(out, "job", exit_code=10, ran=False)
    inventory(out, [("job", first)])
    second = os.path.join(out, "job.record.2.json")

    class Mover(Driver):
        """Moves the job on its second poll, as the driver does: the row's record, plan and move, in one write."""
        polls = 0

        def poll(self):
            self.polls += 1
            if self.polls == 2:
                plant(out, "job", child=True, rec=second)
                inventory(out, [("job", second, {"plan": "anthropic", "moved": [
                    {"from": "anthropic-secondary", "to": "anthropic", "why": REFUSAL}]})])
            return None

    text, outcome, _ = watch(out, ["job"], wait=3, driver=Mover())
    return (("refused on anthropic-secondary, nothing ran: " + REFUSAL + "; moved to anthropic") in text
            and "[fanout] job: admitted on anthropic " in text and outcome["job"] == "admitted")


def queued_job_says_why():
    out = fresh()
    plant(out, "a", child=True)
    inventory(out, [("a", os.path.join(out, "a.record.json")), ("b", os.path.join(out, "b.record.json"))])
    # `queued` comes only from the settle once every started job is decided; the bound answers `undecided`.
    text, outcome, _ = watch(out, ["a", "b"], wait=30)
    return outcome == {"a": "admitted", "b": "queued"} and "[fanout] b: queued" in text


def queued_job_behind_a_full_flag_names_the_flag():
    """The explicit bound is the reason only when it is full: one job admitted against a flag of 1."""
    out = fresh()
    plant(out, "a", child=True)
    inventory(out, [("a", os.path.join(out, "a.record.json")), ("b", os.path.join(out, "b.record.json"))])
    text, outcome, _ = watch(out, ["a", "b"], wait=5, max_parallel=1)
    return outcome == {"a": "admitted", "b": "queued"} and "waits on --max-parallel 1" in text


def queued_job_in_a_memory_wait_names_the_memory_gate():
    """Added after the fix (order missed): a launcher waiting on memory has no claimed record, so it reads queued."""
    out = fresh()
    plant(out, "a", child=True)
    # The launcher's one `waiting-memory` journal row, before any `started`.
    record_b = os.path.join(out, "b.record.json")
    with open(record_b + ".journal.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": "2026-11-08T12:00:00Z", "schema": 1, "event": "waiting-memory", "launchId": None,
                             "record": record_b, "session": None, "label": "b", "call": None,
                             "message": "WAIT memory headroom 1.2 GB free, 2.0 GB needed"}) + "\n")
    inventory(out, [("a", os.path.join(out, "a.record.json")), ("b", os.path.join(out, "b.record.json"))])
    text, outcome, _ = watch(out, ["a", "b"], wait=5, max_parallel=None)
    return outcome == {"a": "admitted", "b": "queued"} and "waits on memory headroom (WAIT memory headroom" in text


def queued_job_with_no_flag_never_names_a_count():
    out = fresh()
    plant(out, "a", child=True)
    inventory(out, [("a", os.path.join(out, "a.record.json")), ("b", os.path.join(out, "b.record.json"))])
    text, outcome, _ = watch(out, ["a", "b"], wait=5, max_parallel=None)
    return outcome == {"a": "admitted", "b": "queued"} and "--max-parallel" not in text


def dead_driver_is_reported():
    out = fresh()

    class Dead(Driver):
        def poll(self):
            return 3

    planned = [("job", job_argv(out, "job", REFUSER), os.path.join(out, "job.out.json"))]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        outcome = sf.await_admission(Dead(), os.path.join(out, "fanout-none.inventory.json"), planned, 4,
                                     wait=2, poll=0.05, settle=0.1)
    return outcome["job"] == "undecided" and "driver exited 3" in buf.getvalue()


case("(b) a child refusal with no model call and a spare plan relaunches on the spare, and the driver log says so", refused_child_with_spare_moves)
case("a child refusal with no spare plan is not relaunched and stays a pre-spawn refusal", refused_child_without_spare_stays_refused)
case("exit 10 after the stream exists (usage limit mid-run) is never moved to another plan", usage_limit_after_spend_is_never_moved)
case("(a) a row the driver marked refused is reported `refused ... nothing ran: <line>`", refused_child_prints_its_refusal_line)
case("the driver writes a job's final refusal on its inventory row", the_driver_writes_a_final_refusal_on_the_jobs_row)
case("the driver writes a move, its reason and the new plan on the job's inventory row",
     the_driver_writes_a_move_and_the_new_plan_on_the_jobs_row)
case("(c) a started child with a live runner is reported admitted, with plan, model and effort",
     admitted_when_a_child_started_and_the_runner_lives)
case("(d) a job with no child yet ends the wait within its bound and is reported undecided, never admitted",
     undecided_job_ends_the_wait_in_bound)
case("(b) a refused job the driver moved prints `moved to <plan>` and then its admission on the new plan",
     moved_job_is_reported_refused_then_admitted)
case("a job the driver has not started is reported queued with why, without waiting out the bound", queued_job_says_why)
case("a queued job behind a full --max-parallel names that flag", queued_job_behind_a_full_flag_names_the_flag)
case("a queued job in a no-flag run never names a count", queued_job_with_no_flag_never_names_a_count)
case("a queued job whose launcher waits on memory names the memory gate", queued_job_in_a_memory_wait_names_the_memory_gate)
case("a driver that exited before deciding is reported with its exit code", dead_driver_is_reported)
case("seven jobs on a transport with no cap and plan room all start at once", seven_jobs_on_an_uncapped_transport_start_at_once)
case("jobs on a capped transport beyond its cap wait for a running one", jobs_beyond_a_transport_cap_wait_for_a_running_one)
case("a job moved off a refusing plan waits for a seat on its new one", a_job_moved_off_a_refusing_plan_waits_for_a_seat_on_its_new_one)
case("an explicit --max-parallel 2 still bounds the total", an_explicit_max_parallel_bounds_the_total)
case("every cap the real registry declares has a positive count and a basis",
     every_cap_the_real_registry_declares_has_a_positive_count_and_a_basis)
case("the registry rejects a cap that is not a positive integer with a basis", the_registry_rejects_a_cap_without_a_count_or_basis)
case("a queued job's line names the transport cap that held it", a_queued_job_names_the_transport_cap_that_held_it)
case("jobs on three buckets of one login never run more children than the login cap",
     jobs_on_three_buckets_of_one_login_never_exceed_the_login_cap)
case("a shared cap resolves to its owner's count, its group and each launch's bucket",
     a_shared_cap_resolves_to_its_owners_count_and_group)
case("the registry rejects a shared cap that names no transport with its own count",
     the_registry_rejects_a_shared_cap_that_names_no_counted_transport)
case("the shipped Google buckets share one login cap of two", the_shipped_google_buckets_share_one_login_cap_of_two)

case("one spare-plan read serves every job of the same tier and transport", one_spare_plan_read_serves_every_job_of_a_shape)


def case_outcome(fn):
    """`(ok, detail)` for a case's return: a `(ok, detail)` tuple unpacked, any other value as `(bool(value), "")`."""
    got = fn()
    return got if isinstance(got, tuple) else (bool(got), "")


def the_runner_reads_a_cases_verdict_and_its_detail():
    """A case may return `(ok, detail)`; a non-empty tuple must not read as a pass by its truthiness."""
    return (case_outcome(lambda: (False, "why it failed")) == (False, "why it failed")
            and case_outcome(lambda: (True, "")) == (True, "")
            and case_outcome(lambda: True) == (True, "") and case_outcome(lambda: 0) == (False, ""))


case("the runner reads a case's verdict, unpacking its `(ok, detail)` tuple", the_runner_reads_a_cases_verdict_and_its_detail)

failed = []
for name, fn in CASES:
    try:
        ok, detail = case_outcome(fn)
    except Exception as exc:  # a crash is a failure, never a pass
        ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "   [%s]" % str(detail)[:400]))
    if not ok:
        failed.append(name)
print("%d/%d passed" % (len(CASES) - len(failed), len(CASES)))
sys.exit(1 if failed else 0)
