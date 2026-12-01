#!/usr/bin/env python3
"""RED-first proof: a `--detach` fan-out tells its caller, before it returns, whether each job was admitted or
refused, and a capacity refusal that only the detached child found moves the job to its next plan.

The failure this proves: a haiku job detached on plan anthropic-secondary; the detached child
refused before any model call (`.exit` 10, `[sidecar] REFUSING haiku (claude-haiku-5-5): anthropic-secondary
five_hour window 98% used, at its 98% dispatch floor`), and the caller, told only `fan-out detached`, said the
job was running. The admission observable is `<label>.stream`: every launcher truncates its `-P` file right
after the last gate and before the model child, so a stream written since the launch means every pre-spend check
passed, and an `.exit` in PLAN_REFUSAL_EXITS with no such stream means nothing ran.

Fakes only: a fake launcher script plants `.pid`/`.err`/`.exit`/`.stream` as a detached wrapper would, and the
driver's liveness answer is planted. No process is a real launcher and nothing is billed.

Run: python3 .claude/tests/test_sidecar_fanout_detach_admission.py
"""
import contextlib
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

FAKE = os.path.join(TMP, "fake_launcher.py")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(
        "import os, sys\n"
        "a = sys.argv\n"
        "rec = a[a.index('-R') + 1]\n"
        "mode = os.environ.get('FAKE_MODE') or os.path.basename(a[0]).split('.')[0]\n"
        "open(rec + '.pid', 'w').write('2026-10-26T20:00:00Z pid=4242\\n')\n"
        "open(os.path.join(os.path.dirname(rec), 'calls.log'), 'a').write(os.path.basename(a[0]) + ' ' + mode + '\\n')\n"
        "if mode == 'refuse':\n"
        "    open(rec + '.err', 'w').write(%r + '\\n')\n"
        "    open(rec + '.exit', 'w').write('10\\n')\n"
        "elif mode == 'limit':\n"
        "    open(a[a.index('-P') + 1], 'w').write('{}\\n')\n"
        "    open(rec + '.exit', 'w').write('10\\n')\n"
        "else:\n"
        "    open(a[a.index('-P') + 1], 'w').write('{}\\n')\n"
        "    open(rec + '.exit', 'w').write('0\\n')\n" % REFUSAL
    )


def launcher(name, mode):
    path = os.path.join(TMP, name + "_sidecar.sh")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("import os, runpy, sys\nos.environ['FAKE_MODE'] = %r\nsys.argv[0] = %r\nrunpy.run_path(%r, run_name='__main__')\n"
                 % (mode, path, FAKE))
    return path


REFUSER = launcher("anthropic_secondary", "refuse")
LIMITER = launcher("anthropic_limit", "limit")
SPARE = launcher("anthropic", "admit")


def job_argv(out_dir, label, script):
    return [sys.executable, script, "-m", "haiku", "-e", "high", "-l", label,
            "-R", sf._posix(os.path.join(out_dir, label + ".record.json")),
            "-P", sf._posix(os.path.join(out_dir, label + ".stream")), "-X"]


def fresh():
    d = tempfile.mkdtemp(dir=TMP)
    out = os.path.join(d, "out")
    os.makedirs(out)
    return out


def drive(label, script, fallbacks):
    """sf.run_jobs over one detached job whose launcher is a fake; (result, stderr text, calls.log text)."""
    out = fresh()
    planned = [(label, job_argv(out, label, script), os.path.join(out, label + ".out.json"))]
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, 1, out, fallbacks={label: fallbacks} if fallbacks else None)
    calls = os.path.join(out, "calls.log")
    return results[label], err.getvalue(), open(calls, encoding="utf-8").read() if os.path.exists(calls) else ""


class Driver:
    pid = 1

    def poll(self):
        return None


def plant(out, label, *, pid=True, exit_code=None, err=None, stream=False, rec=None):
    rec = rec or os.path.join(out, label + ".record.json")
    if pid:
        open(rec + ".pid", "w").write(PID_LINE)
    if exit_code is not None:
        open(rec + ".exit", "w").write("%s\n" % exit_code)
    if err:
        open(rec + ".err", "w").write(err + "\n")
    if stream:
        open(os.path.join(out, label + ".stream"), "w").write("{}\n")
    return rec


def inventory(out, jobs):
    with open(os.path.join(out, "fanout-t.inventory.json"), "w") as fh:
        json.dump({"schemaVersion": 1, "jobs": [{"label": l, "recordPath": os.path.abspath(r)} for l, r in jobs]}, fh)


def watch(out, labels, fallbacks=None, alive=True, wait=1.5, max_parallel=None, script=None, driver=None, **kw):
    """(printed text, outcome dict, seconds) for sf.await_admission over `labels` planted in `out`. `max_parallel`
    None is the no-flag run: the fan-out names no count."""
    planned = [(l, job_argv(out, l, script or REFUSER), os.path.join(out, l + ".out.json")) for l in labels]
    real = sf._pid_alive
    sf._pid_alive = lambda pid: alive
    buf = io.StringIO()
    t0 = time.time()
    try:
        with contextlib.redirect_stdout(buf):
            outcome = sf.await_admission(driver or Driver(), out, planned, fallbacks or {}, max_parallel, time.time() - 5,
                                         wait=wait, poll=0.05, settle=0.3, **kw)
    finally:
        sf._pid_alive = real
    return buf.getvalue(), outcome, time.time() - t0


CAPPED = launcher("capped_t", "admit")
FREE = launcher("free_t", "admit")


def registry(cap=None):
    capped = {"launcher": os.path.basename(CAPPED)}
    if cap:
        capped["maxChildren"] = {"count": cap, "basis": "test"}
    return {"transports": {"capped-t": capped, "free-t": {"launcher": os.path.basename(FREE)}}}


def run_pool(script, count, max_parallel, cap=None, hold=0.25):
    """(peak jobs at once, results) for `count` flat jobs on `script`, each held `hold` seconds."""
    out = fresh()
    planned = [("j%d" % n, [a for a in job_argv(out, "j%d" % n, script) if a != "-X"], os.path.join(out, "j%d.out.json" % n))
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
            mock.patch.object(sf, "supervised_launch", side_effect=lambda label, child, env, argv=None: child()), \
            contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        results = sf.run_jobs(planned, max_parallel, out)
    return peak[0], results


def seven_jobs_on_an_uncapped_transport_start_at_once():
    peak, results = run_pool(FREE, 7, None)
    return peak == 7 and len(results) == 7


def jobs_beyond_a_transport_cap_wait_for_a_running_one():
    peak, results = run_pool(CAPPED, 7, None, cap=4)
    return peak == 4 and len(results) == 7 and all(r.get("exit") == 0 for r in results.values())


def an_explicit_max_parallel_bounds_the_total():
    peak, results = run_pool(FREE, 5, 2)
    return peak == 2 and len(results) == 5


def every_cap_the_real_registry_declares_has_a_positive_count_and_a_basis():
    caps = [cfg["maxChildren"] for cfg in sf.model_registry.load()["transports"].values() if cfg.get("maxChildren")]
    return all(isinstance(cap.get("count"), int) and not isinstance(cap["count"], bool) and cap["count"] > 0
               and str(cap.get("basis") or "").strip() for cap in caps)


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
        plant(out, label, stream=True)
    inventory(out, [(l, os.path.join(out, l + ".record.json")) for l in labels])
    with mock.patch.object(sf.model_registry, "load", return_value=registry(2)):
        text, outcome, _ = watch(out, labels, wait=5, script=CAPPED)
    return outcome["c"] == "queued" and "[fanout] c: queued" in text and "capped-t cap of 2" in text and "--max-parallel" not in text


def a_recorded_winpid_answers_liveness_without_spawning_a_shell():
    """The launcher writes `winpid=` on the `.pid` line so a Windows reader needs no Git Bash; the admission wait
    and each running job's driver poll probe every job, and a bash spawn per probe is what held a launch."""
    import subprocess
    import reap  # noqa: F401 -- its import is not what is under test
    out = fresh()
    rec = os.path.join(out, "w.record.json")

    shells = []  # the shell choice is the first step of the spawn path; a leftover driver thread may spawn on its own

    def asked(winpid):
        open(rec + ".pid", "w").write("2026-10-26T20:00:00Z winpid=%s pid=4242\n" % winpid)
        with mock.patch.object(sf.sidecar_launch, "git_bash", side_effect=lambda: shells.append(1)):
            return sf._record_pid_alive(rec, 4242)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    return asked(os.getpid()) is True and asked(gone.pid) is False and not shells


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
    res, err, calls = drive("job", REFUSER, [("anthropic", SPARE)])
    return (res["exit"] == 0 and "paying with plan anthropic instead" in err and res["preSpawnRefusal"] is False
            and calls.count("admit") == 1 and calls.count("refuse") == 1)


def refused_child_without_spare_stays_refused():
    res, err, calls = drive("job", REFUSER, [])
    return res["exit"] == 10 and res["preSpawnRefusal"] is True and calls.count("refuse") == 1 and "paying with" not in err


def usage_limit_after_spend_is_never_moved():
    res, err, calls = drive("job", LIMITER, [("anthropic", SPARE)])
    return res["exit"] == 10 and "paying with" not in err and calls.count("admit") == 0


def refused_child_prints_its_refusal_line():
    out = fresh()
    plant(out, "job", exit_code=10, err=REFUSAL)
    inventory(out, [("job", os.path.join(out, "job.record.json"))])
    text, outcome, _ = watch(out, ["job"])
    return ("[fanout] job: refused on anthropic-secondary, nothing ran: " + REFUSAL) in text and outcome["job"] == "refused"


def admitted_when_stream_exists_and_pid_lives():
    out = fresh()
    plant(out, "job", stream=True)
    inventory(out, [("job", os.path.join(out, "job.record.json"))])
    text, outcome, _ = watch(out, ["job"])
    return "[fanout] job: admitted on anthropic-secondary (haiku, high)" in text and outcome["job"] == "admitted"


def undecided_job_ends_the_wait_in_bound():
    out = fresh()
    plant(out, "job")
    inventory(out, [("job", os.path.join(out, "job.record.json"))])
    text, outcome, _ = watch(out, ["job"], wait=0.6)
    return outcome["job"] == "undecided" and "admitted" not in text and "undecided" in text


def stale_stream_before_launch_is_not_admission():
    out = fresh()
    plant(out, "job", stream=True)
    os.utime(os.path.join(out, "job.stream"), (1, 1))
    inventory(out, [("job", os.path.join(out, "job.record.json"))])
    _text, outcome, _ = watch(out, ["job"], wait=0.4)
    return outcome["job"] == "undecided"


def moved_job_is_reported_refused_then_admitted():
    out = fresh()
    first = plant(out, "job", exit_code=10, err=REFUSAL)
    inventory(out, [("job", first)])
    second = os.path.join(out, "job.record.2.json")

    class Mover(Driver):
        """Relaunches the job on its first poll, which follows the watcher's first read of the refused record."""
        moved = False

        def poll(self):
            if not self.moved:
                self.moved = True
                plant(out, "job", stream=True, rec=second)
                inventory(out, [("job", second)])
            return None

    text, outcome, _ = watch(out, ["job"], fallbacks={"job": [("anthropic", SPARE)]}, wait=3, driver=Mover())
    return (("refused on anthropic-secondary, nothing ran: " + REFUSAL) in text and "moved to anthropic" in text
            and "[fanout] job: admitted on anthropic " in text and outcome["job"] == "admitted")


def queued_job_says_why():
    out = fresh()
    plant(out, "a", stream=True)
    inventory(out, [("a", os.path.join(out, "a.record.json")), ("b", os.path.join(out, "b.record.json"))])
    # `queued` comes only from the settle once every started job is decided; the bound answers `undecided`.
    text, outcome, _ = watch(out, ["a", "b"], wait=30)
    return outcome == {"a": "admitted", "b": "queued"} and "[fanout] b: queued" in text


def queued_job_behind_a_full_flag_names_the_flag():
    """The explicit bound is the reason only when it is full: one job admitted against a flag of 1."""
    out = fresh()
    plant(out, "a", stream=True)
    inventory(out, [("a", os.path.join(out, "a.record.json")), ("b", os.path.join(out, "b.record.json"))])
    text, outcome, _ = watch(out, ["a", "b"], wait=5, max_parallel=1)
    return outcome == {"a": "admitted", "b": "queued"} and "waits on --max-parallel 1" in text


def queued_job_in_a_memory_wait_names_the_memory_gate():
    """Added after the fix (order missed): a launcher waiting on memory has no claimed record, so it reads queued."""
    out = fresh()
    plant(out, "a", stream=True)
    # The launcher's one `waiting-memory` journal row (sc_journal in lib/sidecar_common.sh), before any `started`.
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
    plant(out, "a", stream=True)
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
        outcome = sf.await_admission(Dead(), out, planned, {}, 4, time.time() - 5, wait=2, poll=0.05, settle=0.1)
    return outcome["job"] == "undecided" and "driver exited 3" in buf.getvalue()


case("(b) a child refusal with no model call and a spare plan relaunches on the spare, and the driver log says so", refused_child_with_spare_moves)
case("a child refusal with no spare plan is not relaunched and stays a pre-spawn refusal", refused_child_without_spare_stays_refused)
case("exit 10 after the stream exists (usage limit mid-run) is never moved to another plan", usage_limit_after_spend_is_never_moved)
case("(a) a child's .exit 10 with a refusal in .err is reported `refused ... nothing ran: <line>`", refused_child_prints_its_refusal_line)
case("(c) a stream written since launch with a live pid is reported admitted, with plan, model and effort", admitted_when_stream_exists_and_pid_lives)
case("(d) a job that never decides ends the wait within its bound and is reported undecided, never admitted", undecided_job_ends_the_wait_in_bound)
case("a stream older than the launch is not an admission", stale_stream_before_launch_is_not_admission)
case("(b) a refused job the driver moved prints `moved to <plan>` and then its admission on the new plan", moved_job_is_reported_refused_then_admitted)
case("a job the driver has not started is reported queued with why, without waiting out the bound", queued_job_says_why)
case("a queued job behind a full --max-parallel names that flag", queued_job_behind_a_full_flag_names_the_flag)
case("a queued job in a no-flag run never names a count", queued_job_with_no_flag_never_names_a_count)
case("a queued job whose launcher waits on memory names the memory gate", queued_job_in_a_memory_wait_names_the_memory_gate)
case("a driver that exited before deciding is reported with its exit code", dead_driver_is_reported)
case("seven jobs on a transport with no cap and plan room all start at once", seven_jobs_on_an_uncapped_transport_start_at_once)
case("jobs on a capped transport beyond its cap wait for a running one", jobs_beyond_a_transport_cap_wait_for_a_running_one)
case("an explicit --max-parallel 2 still bounds the total", an_explicit_max_parallel_bounds_the_total)
case("every cap the real registry declares has a positive count and a basis",
     every_cap_the_real_registry_declares_has_a_positive_count_and_a_basis)
case("the registry rejects a cap that is not a positive integer with a basis", the_registry_rejects_a_cap_without_a_count_or_basis)
case("a queued job's line names the transport cap that held it", a_queued_job_names_the_transport_cap_that_held_it)

if os.name == 'nt':
    case("a recorded winpid answers a job's liveness without spawning a shell", a_recorded_winpid_answers_liveness_without_spawning_a_shell)
else:
    skip("a recorded winpid answers a job's liveness without spawning a shell", "winpid identifies a Windows process")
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
