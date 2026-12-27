#!/usr/bin/env python3
"""Start, watch and record one job: a `claude -p` child, behind a proxy of its own where its route needs one
(tools/job_call.py says what the child gets, tools/job_proxy.py what stands between it and the model).

    job_runner.py <plan> <launch flags...>   run the job; with -X, detach it and return once it is admitted
    job_runner.py <plan> --check [flags]     one line: can a job start on this plan now

<plan> names the paying plan, a transport of reference/external_models.json. Flags: reference/sidecar_dispatch.md.
Exit codes:
tools/sidecar_argv.py LAUNCHER_EXITS. Files beside a record `-R r`: r.pid, r.journal.jsonl, r.stream, r.out, r.err (a
detached job), r.claims.json, r.post_check.json, r, r.exit, in that order.

Every gate runs in this process before anything starts, so a refusal reaches the caller of a detached launch too. The
detached copy receives the admitted job on stdin and only waits for room, runs it and ends it.
"""
import contextlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from job_call import CLAUDE, Refused, scratch_file  # noqa: E402  -- also puts scripts/, scripts/lib/ and hooks/ on sys.path
import job_call  # noqa: E402
import job_proxy  # noqa: E402
import job_state  # noqa: E402
import _file_lock  # noqa: E402
import _hook_state  # noqa: E402
import model_registry  # noqa: E402
import sidecar_argv  # noqa: E402
import machine_slots  # noqa: E402
import sidecar_resume_check  # noqa: E402

PREPARED = "--prepared"
USAGE_LIMIT, MEMORY, DUPLICATE, PEAK, REPAID, TIMED_OUT = 10, 12, 13, 11, 15, 124


def seconds(name, default):
    text = os.environ.get(name) or default
    if not re.fullmatch(r"\d+", text):
        raise Refused(2, "[sidecar] %s='%s' is not a whole number of seconds" % (name, text))
    return int(text)


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Files:
    """The files beside a job's record, and its ledger's finish row. A job with no record writes only the row."""

    def __init__(self, job):
        self.job, self.record = job, job.record

    def say(self, line):
        print(line, file=sys.stderr, flush=True)
        if self.job.detach and self.record and self.claimed():  # the detached run appends its own stderr here
            # bare-append: only this run writes its own record's .err
            with open(self.record + ".err", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def claimed(self):
        return getattr(self.job, "claimed", False)

    def pid_line(self, pid, mode="a"):
        win = "winpid=%d " % pid if os.name == "nt" else ""
        with open(self.record + ".pid", mode, encoding="utf-8") as fh:
            fh.write("%s launch=%s %spid=%d\n" % (utc_now(), self.job.launch_id, win, pid))
        self.started(pid)

    def started(self, pid):
        self.journal("started", pid=pid, **({"winpid": pid} if os.name == "nt" else {}))

    def journal(self, event, **fields):
        if not self.record:
            return
        row = {"ts": utc_now(), "schema": 1, "event": event, "launchId": self.job.launch_id or None,
               "record": os.path.abspath(self.record), "session": self.job.parent_session or None,
               "label": self.job.label or None, **fields}
        with contextlib.suppress(OSError):  # the journal never fails a launch: a lost end reads as DIED
            # bare-append: only this run writes its own record's journal
            with open(self.record + ".journal.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")

    def replace(self, suffix, data):
        target = self.record + suffix
        try:
            with open(target + ".tmp", "wb") as fh:
                fh.write(data)
            _hook_state.replace_path(target + ".tmp", target)
        except OSError as exc:
            print("[sidecar] could not write %s (%s)" % (target, exc), file=sys.stderr)

    def ledger(self):
        import spend_ledger
        return str(spend_ledger.default_path()) if self.job.ledger == "__default__" else self.job.ledger

    def finish_row(self, code, reason):
        """A launch that published no record still leaves one ledger row. Returns the row's reason, None without one."""
        import spend_ledger
        job, ledger = self.job, self.ledger()
        if job.published or not ledger or not (job.label or self.record):
            return
        row = {"timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
               "parentSessionId": job.parent_session or None, "label": job.label or None,
               "transport": job.plan, "exitCode": code}
        if job.child_ended and not self.record and not reason:
            row["outcome"] = "finished-without-record"
        else:
            row["outcome"] = "ended-before-result"
            row["reason"] = reason or ("the run ended (exit %d) but its record did not publish" % code
                                       if job.child_ended else "the launcher exited %d before a result" % code)
        if not job.child_started:
            row["costUSD"] = 0  # a credit plan's balance refuses on an unpriced row
        spend_ledger.append(ledger, row)
        return row.get("reason")


# ------------------------------------------------------------------ gates
def new_launch_id():
    """The id the caller assigned this launch (a fan-out does), else a new one: an id a seat carries is the seat's."""
    given = os.environ.get("SIDECAR_LAUNCH_ID")
    return given if given and given != os.environ.get("SIDECAR_SEAT_LAUNCH_ID") else str(uuid.uuid4())


def captured(call, *args):
    """(answer, printed lines) of a harness function that prints its verdict."""
    import io
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = call(*args)
    return code, [line for line in out.getvalue().splitlines() if line.strip()]


def refuse_duplicate(job):
    """No job runs twice at once: the running jobs' records say what runs (`job_state.duplicates`)."""
    if not (job.prompt_file or job.resume):
        return
    hits = job_state.duplicates(job.prompt_file and os.path.abspath(job.prompt_file), job.resume, job.label,
                                job.record and os.path.abspath(job.record), job.launch_id,
                                os.environ.get("SIDECAR_FANOUT_ID"))
    if not hits:
        return
    import launch_scan
    subject = ("prompt %s%s" % (job.prompt_file, " as job %s" % (job.label or job.record)
                                if job.label or job.record else "")
               if job.prompt_file else "session %s" % job.resume)
    raise Refused(DUPLICATE, "DUPLICATE LAUNCH refused: a live launch already runs %s.\n%s\n"
                             "Stop the previous attempt's whole tree (fan-out driver, launchers, seat, servers), "
                             "confirm none remain, then relaunch." % (subject, launch_scan.describe_launches(hits)))


def register(job):
    """The job's line in its session's index, which makes it a running job to every other reader. The duplicate check
    runs again under the lock that writes the line, so of two launches of one job that both passed it, one starts."""
    with _file_lock.locked(os.path.join(_hook_state.state_dir(), "jobs.lock"), 60):
        refuse_duplicate(job)
        job_state.open_run(job.parent_session, job.launch_id, job.record, label=job.label, model=job.alias,
                           effort=job.effort, plan=job.plan, kind=job.kind, resume=job.resume,
                           writer=job.kind == "author", brief=job.prompt_file, detached=job.detach)


def git_line(workdir, *args):
    import _git_run
    done = _git_run.run(list(args), prefix=("-C", workdir), timeout=None)
    return done.text.strip() if done.returncode == 0 and done.text.strip() else "unknown"


def refuse_repaid(job):
    """Finished work is not paid for twice. A resume continues its call, so it only takes the key."""
    import work_key
    job.head = git_line(job.workdir, "rev-parse", "HEAD")
    stamp = Path(job.workdir) / ".claude" / ".bench-doctrine-sha"
    job.doctrine = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    harness = job.head + ("/" + job.doctrine if job.doctrine else "")
    path = job.prompt_file
    if not path:
        path = scratch_file(job, job.prompt)
    job.work_key = work_key.work_key(job.model, job.effort, job.label, path, harness)
    line = None if job.resume else work_key.repay_refusal(job.work_key, job.ledger if job.ledger not in
                                                          ("", "__default__") else work_key.default_ledger())
    if line:
        raise Refused(REPAID, "[sidecar] REFUSED: the re-pay check found this work finished and paid, or could not "
                              "read the spend ledger; nothing started. Finished work repeats under its own label; an "
                              "unreadable ledger is repaired first.", line)


def refuse_unavailable(job, say):
    """The registry's roster: a row it marks unavailable runs only under -U."""
    if job.facts["SC_TRANSPORT_STATE"] != "unavailable":
        return
    if job.unsuspend:
        say("[sidecar] -U: availability gate overridden for %s (%s)." % (job.alias, job.model))
        return
    raise Refused(7, "[sidecar] %s (%s) is UNAVAILABLE: %s" % (job.alias, job.model,
                                                             job.facts["SC_TRANSPORT_REASON"] or "no reason recorded"),
                  "  Not a balance refusal (6). Re-select from the available roster:",
                  "    python3 .claude/tools/model_registry.py available",
                  "  Re-enable: model_registry.py set-status %s available   ·   override once: -U" % job.plan)


def route_hint(job):
    """The plan routes that serve a refused pay-per-token row; none when it has none."""
    import provider_bands
    try:
        return provider_bands.route_hint(job.model, job.facts["SC_SEAT_PLAN"])
    except Exception:
        return []


def refuse_plan(job, say):
    """May this job start on the paying plan now (provider_bands.may_start)."""
    import provider_bands
    if job.key:
        os.environ["PROVIDER_CAPACITY_TOKEN"] = job.key  # the balance probe authenticates with it
    try:
        verdict = provider_bands.may_start(
            job.plan, floor=float(job.facts["SC_MIN_BALANCE"] or 0), cash=job.facts["SC_COST_MODEL"] != "plan-quota")
    finally:
        os.environ.pop("PROVIDER_CAPACITY_TOKEN", None)
    if verdict.warning:
        say("[sidecar] %s capacity: %s; launching with a warning (an unreadable meter is not an exhausted plan)."
            % (job.alias, verdict.warning))
    if not verdict.code:
        return
    if verdict.marker:
        raise Refused(verdict.code, *verdict.marker)
    hint = route_hint(job) if verdict.code == 6 else []
    raise Refused(verdict.code, "[sidecar] REFUSING %s (%s): %s" % (job.alias, job.model, verdict.why), *hint)


def refuse_peak(job, say, check=False):
    entry = model_registry.resolve(job.model)
    window = model_registry.price_window(entry["transport"])
    job.price_at = os.environ.get("SC_PRICE_AT") or utc_now()
    job.price_summary = ""
    if window["window"] == "flat":
        return
    until = (window.get("changesAt") or "")[11:16]
    rate = (entry.get("price") or {}).get("outputPer1M", 0) * window["multiplier"]
    job.price_summary = "window=%s until %s UTC, output $%s/1M" % (window["window"], until, rate)
    peak = window["window"] == "peak"
    if peak and (entry.get("gate") or {}).get("peakPolicy") == "refuse" and not job.peak_ok:
        if check:
            raise Refused(PEAK, "UNAVAILABLE (peak pricing window until %s UTC; -W only on the user's word)" % until,
                          *route_hint(job))
        raise Refused(PEAK, "[sidecar] REFUSING %s (%s): peak pricing window until %s UTC (%s)."
                      % (job.alias, job.model, until, job.price_summary), *route_hint(job),
                      "  The registry sets gate.peakPolicy=refuse for this model. Wait for off-peak, or re-run with -W",
                      "  ONLY if the user explicitly authorized peak pricing for this dispatch. -A does not override it.")
    say("[sidecar] %s %s%s" % (job.alias, job.price_summary, " (peak rates; -W given)" if peak else ""))


def check_files(job, say):
    if job.max_turns:
        say("[sidecar] WARNING: -n %s caps turns. Hitting it discards a paid, unfinished run (exit 1). Prefer -T for "
            "runaway protection." % job.max_turns)
    if job.long_context and job.facts["SC_WINDOW_MAX"] in (None, "", job.facts["SC_WINDOW_DEFAULT"]):
        raise Refused(2, "-M (long context) changes nothing for %s on %s: it has no long-context price step "
                         "(model_registry.py context-window <model> --max). Drop -M." % (job.model, job.plan))
    if job.format not in ("text", "json", "stream-json"):
        raise Refused(2, "-o is the OUTPUT FORMAT (text|json|stream-json; default json), not a file path. The result "
                         "payload lands in <record>.out when -R is set; do not redirect it. Got: -o %s" % job.format)
    if job.record:
        if job.format == "text":
            raise Refused(2, "-R requires -o json or stream-json (record is parsed from the result payload)")
        fresh = not os.path.exists(job.record)
        try:
            open(job.record, "ab").close()
            if fresh:
                os.unlink(job.record)
        except OSError:
            raise Refused(2, "run-record path not writable: %s" % job.record) from None
    for path in job.context_files:
        if not os.path.isfile(path):
            raise Refused(2, "context file not found: %s" % path)
    if job.schema and not os.path.isfile(job.schema):
        raise Refused(2, "schema file not found: %s" % job.schema)
    for name, value in (("-Z", job.stall), ("-T", job.timeout or "0")):
        if not re.fullmatch(r"\d+", value):
            raise Refused(2, "[sidecar] %s '%s' is not a whole number of seconds" % (name, value))


def sync_login(job):
    """A second login's user config follows ~/.claude, and a key plan's login-free folder exists."""
    if not job.anthropic or job.default_login:
        return
    if job.key:
        os.makedirs(job.config_dir, exist_ok=True)
    import sync_plan_config
    code, lines = captured(sync_plan_config.main, ["--plan", job.plan, "--files-only"])
    if code:
        raise Refused(2, "[sidecar] REFUSING: %s's user config could not be synced with ~/.claude; a child on a stale "
                         "config would not behave like one on the primary login." % job.plan, *lines)
    for line in lines:
        print(line, file=sys.stderr)


def admit(job, plan, argv, say):
    """Every check before a detach or a start, cheapest first. Fills `job` with all its client's call reads."""
    import launch_checks
    client = job_call.client(job.client)
    job_call.apply_kind(job)
    client.check_kind(job)
    refuse_duplicate(job)
    job_call.load_prompt(job)
    job.program = client.find(job)
    job_call.load_route(job, plan)
    if job.wrapper:
        job_proxy.WRAPPERS[job.wrapper].require(job)
    os.environ.pop("CLAUDE_CONFIG_DIR", None)  # the seat is read; tools and servers resolve on the default login
    code, lines = captured(launch_checks.launcher_launch,
                           shlex.join(["python3", ".claude/tools/job_runner.py", plan,
                                       *[job_call.local_path(a) for a in argv]]),
                           job.model or job_call.default_model(plan), job.kind, job.tier or None, job.label or None,
                           job.record or None, job.pin_basis.split(",")[0] == "owner")
    if code:
        raise Refused(2 if code == 1 else code, *lines)
    for line in lines:
        say(line)
    if job.route.get("planOf") and job.route.get("credentialVar"):
        # A credit plan's balance is its grant less this one ledger, so its rows go nowhere else.
        os.environ.pop("SIDECAR_LEDGER_PATH", None)
        job.ledger = os.path.join(os.path.expanduser("~"), ".claude", "sidecar_ledger.jsonl")
    refuse_repaid(job)
    refuse_unavailable(job, say)
    check_files(job, say)
    job_call.check_values(job)
    job_call.check_effort(job)
    job_call.check_window(job)
    job_call.resolve_tools(job)
    client.load_credential(job)
    preflight = os.environ.get("HARNESS_SIDECAR_PREFLIGHT") != "0"
    if job.wrapper and preflight:
        job_proxy.WRAPPERS[job.wrapper].check(job)
    sync_login(job)
    refuse_plan(job, say)
    refuse_peak(job, say)
    if preflight or job.client != "claude":  # `agy models` is a login read, never a model call
        client.prove(job)
    client.shape(job)
    if job.long_context and job.route.get("longContextTier"):
        say("[sidecar] -M: requests past the %s longContextTier threshold bill at its multipliers "
            "(external_models.json)" % job.plan)


# ------------------------------------------------------------------ waiting for room
def wait_for_room(job, files):
    """This machine's memory. A foreground launch refuses at once on low memory; a detached one waits, up to -T."""
    began, waited = time.time(), []
    bound = int(job.timeout) if job.timeout else None

    def nap(length):
        if bound is not None and time.time() - began + length > bound:
            raise Refused(MEMORY, "REFUSED memory headroom for %s: wait bound %ds reached; %s"
                          % (job.label or "sidecar", bound, waited[-1] if waited else "no reading emitted"))
        time.sleep(length)

    def log(line):
        print(line, file=sys.stderr, flush=True)
        if line.startswith(("WAIT", "STILL WAITING")):
            if not waited:
                files.journal("waiting-memory", message=line)
            waited.append(line)

    import launch_memory
    label = job.label or "sidecar"
    try:
        floors = launch_memory.floors_from_env()
    except launch_memory.ConfigError as exc:
        raise Refused(2, "launch_memory: invalid configuration: %s" % exc) from None
    if job.detached:
        launch_memory.wait_for_headroom(launch_memory.read_snapshot, nap, log, floors, label)
    else:
        lines = []
        if launch_memory.check_headroom(launch_memory.read_snapshot, lines.append, floors, label):
            raise Refused(MEMORY, *lines)
        for line in lines:
            print(line, file=sys.stderr)
    if waited:
        files.started(os.getpid())  # ends the wait row for every reader


# ------------------------------------------------------------------ the child
def end_seat(job):
    """Stop what the seat left behind, by its tag: a process whose parent exited is outside the child's tree."""
    import launch_scan
    code, lines = captured(launch_scan.main, ["end-seat", job.launch_id])
    for line in lines:
        print(line, file=sys.stderr)


def end_child(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        import _bounded_run
        _bounded_run.end_tree(proc.pid)
    else:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM)
    proc.kill()
    proc.wait()


class Watch:
    """What the child's stream has shown so far, read in steps from where the last step stopped."""

    def __init__(self, job, files, path, offset):
        self.job, self.files, self.path, self.offset = job, files, path, offset
        self.retries, self.work_at, self.result_at, self.result_code = 0, time.time(), None, None

    def step(self):
        with open(self.path, "rb") as fh:
            fh.seek(self.offset)
            raw = fh.read()
        end = raw.rfind(b"\n") + 1
        self.offset += end
        lines = raw[:end].decode("utf-8", "replace").splitlines()
        work, self.retries, limited, resets, session = sidecar_resume_check.watch(lines, self.retries)
        job = self.job
        if work:
            self.work_at = time.time()
        job.limit_reset, job.limit_session = resets or job.limit_reset, session or job.limit_session
        job.limited = job.limited or limited
        code = sidecar_resume_check.terminal_result(lines)
        if code is not None and self.result_at is None:
            self.result_at, self.result_code = time.time(), code
        if (self.retries or limited) and not job.limit_seen:
            job.limit_seen = True  # the session wakes at the first 429
            self.files.journal("usage-limit", transport=job.plan, retries=self.retries,
                               **({"resetsAt": job.limit_reset} if job.limit_reset else {}))
            if not limited:
                print("[sidecar] usage-limit retry on %s: recorded; the run keeps retrying" % job.plan, file=sys.stderr)


class Busy:
    """Whether the child's process tree is using the CPU: a silent child running a test suite is working."""

    def __init__(self, pid):
        self.pid, self.every = pid, seconds("SIDECAR_CPU_WINDOW_SEC", "60")
        self.enough = float(os.environ.get("SIDECAR_CPU_ALIVE_SEC") or 6)
        self.last, self.at, self.found = self.read(), time.time(), "unmeasured"

    def read(self):
        import tree_cpu
        with contextlib.suppress(Exception):
            return tree_cpu.tree_cpu(self.pid)

    def working(self):
        if time.time() - self.at < self.every:
            return False
        now, before = self.read(), self.last
        self.at, self.last = time.time(), now if now is not None else before
        # A process that ended drops out of the sum, so a falling total is work too.
        self.found = ("unreadable" if now is None else "unmeasured" if before is None else
                      "working" if now - before >= self.enough or now < before else "idle")
        return self.found == "working"

    def since(self, moment):
        return self.found if self.at >= moment and self.found != "working" else "unmeasured"


def queued_for_a_lane(tag):
    """Whether a process of the job tagged `tag` waits in the machine-lane queue now. An unreadable pool says no, so
    the stall watchdog stays on."""
    try:
        return tag in machine_slots.waiting_tags()
    except OSError:
        return False


def ended_under(helpers):
    """(what, exit code) of the first proxy or hold that ended under a running job, else None."""
    for running in helpers:
        code = running.died()
        if code is not None:
            return running.what, code
    return None


def run_child(job, files, resume="", helpers=()):
    """Run one child to its end. Sets `job.output` and returns the launcher's code: 0, 1, 10 or 124."""
    client = job_call.client(job.client)
    # `claude -p` stays alive after its result while a background task it started runs, and each task's end re-wakes it
    # for a billed turn: a child still alive `grace` seconds after its first result is ended, that result standing.
    poll, grace = seconds("SIDECAR_WATCH_POLL_SEC", "10"), seconds("SIDECAR_RESULT_GRACE_SEC", "30")
    stall, bound = int(job.stall), client.bound(job)
    env, argv = client.call(job, resume)
    tag = machine_slots.job_wait_tag(job.launch_id)
    machine_slots.add_wait_tag(env, tag)
    path = job.progress or scratch_file(job, "")
    watched = client.watched(job)
    code, stalled = None, False
    with open(path, "ab") as out, tempfile.TemporaryFile() as brief:
        start = out.seek(0, os.SEEK_END)
        brief.write(client.stdin(job))
        brief.seek(0)
        proc = subprocess.Popen(argv, stdin=brief, stdout=client.stdout(out), stderr=client.stderr(), cwd=job.run_cwd,
                                env=env, start_new_session=os.name != "nt")
        job.child_started, began = True, time.time()
        seen = began
        # Past every check and the wait for room: the model is being called. `stall` is the quiet time after which this
        # runner journals a stall, 0 when it watches for none.
        files.journal("child-started", stall=stall if watched else 0)
        tree = hold_child(proc)
        follower = client.follow(job, proc, path)
        try:
            watch, busy = Watch(job, files, path, start), Busy(proc.pid)
            while proc.poll() is None:
                left = poll if bound is None else max(0.1, min(poll, began + bound - time.time()))
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=left)
                    break
                now = time.time()
                # A job waiting for a machine lane is not hung and spends none of its own time: both clocks stand
                # still until the wait ends.
                queued = (stall or bound is not None) and queued_for_a_lane(tag)
                if queued:
                    began += now - seen
                seen = now
                if bound is not None and now - began >= bound:
                    code = TIMED_OUT
                    break
                gone = ended_under(helpers)
                if gone:
                    code = gone[1]
                    print("[sidecar] the %s ended (exit %d) under the running job: ending the child tree" % gone,
                          file=sys.stderr)
                    break
                if not watched:
                    continue
                watch.step()
                if job.limited:
                    print("[sidecar] usage-limit rejection in the stream — ending the child tree", file=sys.stderr)
                    break
                if busy.working() or queued:
                    watch.work_at = now
                idle = int(now - watch.work_at)
                if watch.result_at and grace and now - watch.result_at >= grace:
                    print("[sidecar] the child wrote its terminal result %ds ago and is still running (a background "
                          "task would re-wake it for another billed turn): ending the child tree"
                          % (now - watch.result_at), file=sys.stderr)
                    code = watch.result_code
                    break
                if not stall or proc.poll() is not None:
                    continue
                if idle >= stall and os.environ.get("BENCH_ARM"):
                    # A bench arm runs unattended: nobody reads a marker, so its stall ends the cell.
                    seen = {"idle": "no work events and no CPU work for %ds",
                            "unreadable": "no work events for %ds (the process tree's CPU could not be read)"}
                    print("[sidecar] STALLED: the sidecar watchdog saw %s; ending the child tree" % (
                        seen.get(busy.since(watch.work_at), "no work events for %ds (the process tree's CPU was not "
                                                            "measured in that time)") % idle), file=sys.stderr)
                    code = TIMED_OUT
                    break
                if (idle >= stall) != stalled:
                    stalled = not stalled
                    if stalled:
                        files.journal("stalled", idle=idle, cpu=busy.since(watch.work_at))
                    else:
                        files.journal("resumed", idle=idle)
        finally:
            end_child(proc)
            if follower:
                follower.join()
            if tree:
                tree.release()
    if code is None:
        code = 0 if proc.returncode == 0 and not (follower and follower.failed) else 1
    job.child_ended = True
    if watched:
        watch.step()
    files.journal("child-ended", code=code)
    with open(path, "rb") as fh:
        fh.seek(start)
        text = fh.read().decode("utf-8", "surrogateescape")
    if not watched and sidecar_resume_check.watch(text.splitlines())[2]:
        job.limited = True
    if job.limited:
        code = USAGE_LIMIT
    code, job.output = client.result(job, code, text)
    if job.limited:
        stop_on_limit(job, path)
    return code


def stop_on_limit(job, path):
    """A plan limit: a result line for the readers, the plan's marker, and no resume."""
    import exhausted_marker
    line = json.dumps({
        "type": "result", "subtype": "provider_usage_limit", "is_error": True, "synthetic": True,
        "terminal_reason": "provider-usage-limit", "session_id": job.limit_session, "resets_at": job.limit_reset,
        "num_turns": 0, "result": "PROVIDER USAGE LIMIT: the %s provider rejected this run (HTTP 429, usage limit). "
        "The launcher stopped the child and did not resume it. Salvage from the -P stream; resume deliberately with "
        "-r <session_id> after the limit resets." % job.plan}, separators=(",", ":"))
    job.output += "\n" + line
    if job.progress:
        with open(path, "ab") as fh:
            fh.write(line.encode() + b"\n")
    job.reason = ("[sidecar] PROVIDER USAGE LIMIT: %s rejected the run; stopped with exit 10, not resumed. Launches on "
                  "this provider are refused until %s expires." % (job.plan, exhausted_marker.marker_path(job.plan)))
    print(job.reason, file=sys.stderr)
    exhausted_marker.mark(job.plan, reset=job.limit_reset, label=job.label, session=job.limit_session)


def hold_child(proc):
    """The child in a Windows job object, so a runner that is killed leaves nothing running. `release` before a normal
    end: a job the seat detached on purpose outlives it (tools/launch_scan.py end-seat stops the rest)."""
    if os.name != "nt":
        return None
    import _bounded_run
    return _bounded_run.ProcessTree(proc)


def run_to_result(job, files, helpers=()):
    """The child, then its session resumed while it ends on a fault a resume cures (tools/sidecar_resume_check.py).
    A resume continues a paid session; it never starts the work again."""
    code = run_child(job, files, helpers=helpers)
    if job.format != "stream-json" or not job_call.client(job.client).resumes:
        return code
    limit = int(os.environ.get("SC_COMPACT_RESUMES") or 3)
    for turn in range(1, limit + 1):
        session, reason = sidecar_resume_check.classify(job.output.splitlines())
        if job.limited or code == TIMED_OUT or not session or ended_under(helpers):
            return code
        print("[sidecar] run ended on a %s ending; resuming session %s with the brief (%d/%d)"
              % (reason, session, turn, limit), file=sys.stderr)
        code = run_child(job, files, resume=session, helpers=helpers)
        lines = job.output.splitlines()
        if (not job.limited and sidecar_resume_check.classify(lines)[1] == "compaction"
                and not sidecar_resume_check.recovery_work(lines)):
            job.reason = ("[sidecar] NO PROGRESS after resume %d: another compaction summary with no new tool work; "
                          "stopped recovery, NOT the deliverable. Inspect the session and reduce the read footprint "
                          "before deliberate recovery." % turn)
            print(job.reason, file=sys.stderr)
            return code or 1
    session, reason = sidecar_resume_check.classify(job.output.splitlines())
    if session and not job.limited:
        print("[sidecar] RESUME BUDGET EXHAUSTED after %d resumes: the run STILL ended on a %s ending, so the result "
              "below is that ending, NOT the deliverable. Raise SC_COMPACT_RESUMES, or shrink the read footprint."
              % (limit, reason), file=sys.stderr)
    return code


# ------------------------------------------------------------------ the end
def check_claims(job, capture):
    """The claims a result holds, checked once. A fan-out that owns the check does it after its last job."""
    if job.claims_checked or os.environ.get("SIDECAR_CHECK_OWNER") == job.launch_id:
        return
    job.claims_checked = True
    import sidecar_completion
    with contextlib.redirect_stdout(sys.stderr), contextlib.suppress(Exception):
        sidecar_completion.complete_record(os.path.abspath(job.record), root=os.path.abspath(job.workdir),
                                           capture=capture)


def publish_record(job, code):
    import run_record
    facts = job.facts
    held = facts.get("SC_AC_AUTO_COMPACT_WINDOW")
    run_record.write({
        "rec": job.record, "model": job.model, "rc": str(code), "transport": job.plan,
        "costmodel": facts["SC_COST_MODEL"], "effort": job.effort, "label": job.label, "launch_id": job.launch_id,
        "parent_session": job.parent_session, "work_key": job.work_key, "hs": job.head,
        "hb": git_line(job.workdir, "describe", "--tags", "--exact-match", "HEAD"), "dsha": job.doctrine,
        "disclosure": job.disclosure, "schema": job.schema, "progress": job.progress, "price_at": job.price_at,
        "ctxwin": job_call.client(job.client).declared_window(job),
        "proxyver": job.proxy_version, "attest": job.attested, "attest_effort": job.attested_effort,
        "ctxsource": facts.get("SC_CONTEXT_WINDOW_SOURCE") or "",
        "ctxoverride": str(held) if job.compact_at and held else "",
        "usage_limit": "1" if job.limited else "", "reset": str(job.limit_reset or ""), "perm": job.perm,
        "maxout": job.max_output, "stall": job.stall, "workpri": "tools" if os.environ.get("BENCH_ARM") else "",
        "pinbasis": job.pin_basis, "resumed": job.resume, "prof": json.dumps(job.profile), "prompt": job.prompt_file,
        "toolframe": job_call.sealed_input(job, "SC_TOOL_FRAME"), "brief_chars": len(job.prompt),
        "append_chars": job.append_chars, "ledger": job.ledger, "ledger_default": Files(job).ledger()}, job.output)
    job.published = True


def note_failed_login(job, code):
    """A login or key the provider refuses fails every later job on its plan: mark the plan and name the credential."""
    if not code:
        return
    import cli_envelope, exhausted_marker
    rows = cli_envelope.events(job.output)
    said = cli_envelope.result_event(rows) if rows else {"is_error": True, "result": job.output}
    if not said or said.get("type", "result") != "result" or not said.get("is_error"):
        return
    unauthorized = said.get("api_error_status") == 401
    if not unauthorized and "Failed to authenticate" not in str(said.get("result")):
        return
    exhausted_marker.mark(job.plan, label=job.label, session=said.get("session_id"), reason="auth")
    help_line = job_call.client(job.client).login_help(job, unauthorized)
    if help_line:
        print(help_line, file=sys.stderr)


def note_spent_credit(job, capture):
    """A credit plan's refusal shows only in the child's result, while its ledger may still show dollars."""
    if not (job.key and job.route.get("planOf")):
        return
    os.environ["PROVIDER_CAPACITY_TRANSPORT"] = job.plan
    import console_credit_probe
    print(console_credit_probe.note_child_result(capture)[0], file=sys.stderr)


def result_object(job):
    """`-o json` promises one result object; the stream it ran on is turned back into it."""
    import cli_envelope
    if job.caller_json:
        row = cli_envelope.result_event(cli_envelope.events(job.output))
        if isinstance(row, dict) and row.get("type") == "result":
            job.output = json.dumps(row)


def run(job, files):
    """An admitted job, from its wait for room to its published record. Returns the exit code."""
    wait_for_room(job, files)
    # The end's modules load before the child starts: a harness file being edited when a paid run ends must not cost
    # its record.
    import _bounded_run, cli_envelope, console_credit_probe, exhausted_marker  # noqa: E401,F401
    import reap, run_record, sidecar_completion, sidecar_recompact_reprompt, transcript_usage, tree_cpu  # noqa: E401,F401
    client = job_call.client(job.client)
    client.prepare(job)
    held = proxy = None
    try:
        if job.wrapper:
            held = job_proxy.WRAPPERS[job.wrapper].start(job)
            job.held_env = held.env
        if job.proxy:
            proxy = job_proxy.PROXIES[job.proxy].start(job)
            job.proxy_url, job.proxy_token = proxy.url, proxy.token
            if job_proxy.PROXIES[job.proxy].traffic:
                files.journal("upstream", traffic=job_proxy.PROXIES[job.proxy].traffic)
        if job.progress:
            open(job.progress, "wb").close()  # a stream written since the launch marks it past every gate
        elif not client.watched(job):
            print("[sidecar] no -R and no -P: the stall watchdog is off, and a run that compacts or meets an upstream "
                  "fault ends there, not resumed", file=sys.stderr)
        since = time.time()
        code = run_to_result(job, files, [running for running in (proxy, held) if running])
    finally:
        # The proxy and the hold end with the job, however it ends.
        for running in (proxy, held):
            if running:
                running.stop()
    if job.proxy:
        note_served(job, since)
    result_object(job)
    sys.stdout.buffer.write(job.output.encode("utf-8", "surrogateescape") + b"\n")
    sys.stdout.flush()
    if code == TIMED_OUT and job.timeout:
        print("sidecar timed out after %ss" % job.timeout, file=sys.stderr)
    note_failed_login(job, code)
    capture = scratch_file(job, job.output)
    if job.record:
        check_claims(job, capture)
        publish_record(job, code)
    note_spent_credit(job, capture)
    return code


def note_served(job, since):
    """The model and effort the proxy's own capture shows this run sent, where its adapter keeps one."""
    adapter = job_proxy.PROXIES[job.proxy]
    if not adapter.pins_effort:
        return
    found = adapter.served(since, job.output)
    if found:
        job.attested, job.attested_effort = found[0], found[1] or ""
        print("[sidecar] upstream attestation: model=%s effort=%s" % (found[0], found[1] or "unset"), file=sys.stderr)
    else:
        print("[sidecar] no upstream capture of this run's session (it needs -o json or stream-json); the record carries "
              "no attestation", file=sys.stderr)


def limit_until(job, code):
    """When the plan's usage limit lifts, for a launch that limit refused before it ran anything, else None. The
    job's own end carries it, so a reader of the journal needs no marker."""
    if code != USAGE_LIMIT or job.child_started or not job.plan:
        return None
    import exhausted_marker
    expires = (exhausted_marker.read(job.plan) or {}).get("expiresAt")
    return expires if isinstance(expires, (int, float)) and expires > time.time() else None


def end(job, files, code, reason=""):
    """Every launch ends here, refused, failed or done: its ledger row, then its durable files, `.exit` last."""
    if job.child_started:
        with contextlib.suppress(Exception):
            end_seat(job)
    if job.record and job.claimed:
        if not job.output and not job.child_started and not job.detached:
            job.output = job_call.client(job.client).refusal_output(code)
        if job.output and not job.detached:
            files.replace(".out", job.output.encode("utf-8", "surrogateescape"))
        if job.child_started:
            check_claims(job, None)
    why = None
    with contextlib.suppress(Exception):
        why = files.finish_row(code, reason or job.reason)
    if job.record and job.claimed:
        until = limit_until(job, code)
        files.journal("ended", code=code, ran=job.child_started, **({"reason": why} if why else {}),
                      **({"limitUntil": until} if until else {}))
        files.replace(".exit", b"%d\n" % code)
    for path in job.scratch:
        shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else Path(path).unlink(missing_ok=True)


# ------------------------------------------------------------------ entry points
def take(job, files, mode="w"):
    """A foreground run's claim on its record path. A path nobody can write is the launch checks' to name."""
    try:
        files.pid_line(os.getpid(), mode)
        job.claimed = True
    except FileExistsError:
        raise Refused(1, "record path in use by a live run; pass a new -R path (%s.pid)" % job.record) from None
    except OSError:
        pass


def held_by(record):
    """The pid of the run that holds `record` now: the last one its `.pid` names, still running, with no `.exit`."""
    if os.path.exists(record + ".exit"):
        return None
    try:
        with open(record + ".pid", encoding="utf-8", errors="replace") as fh:
            found = re.findall(r"\b%s=(\d+)" % ("winpid" if os.name == "nt" else "pid"), fh.read())
    except OSError:
        return None
    if not found:
        return None
    pid = int(found[-1])
    if os.name == "nt":
        import reap
        return None if reap.process_exited(pid, None) else pid
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        pass
    return pid


def claim(job, files):
    """Take the record path. A detached launch needs a new one, so two launches never share a record's files."""
    if not job.record:
        if job.detach:
            raise Refused(2, "-X needs -R")
        return
    if not job.detach:
        if held_by(job.record):
            raise Refused(1, "record path in use by a live run; pass a new -R path (%s.pid)" % job.record)
        if not any(os.path.exists(job.record + suffix) for suffix in (".pid", ".exit")):
            take(job, files, "x")  # else an earlier run's files: this launch takes them only once it is admitted
        return
    folder = os.path.dirname(os.path.abspath(job.record))
    if not os.path.isdir(folder):
        raise Refused(1, "record directory does not exist: %s; create it or pass an absolute -R" % folder)
    for suffix in (".out", ".err", ".exit"):
        if os.path.exists(job.record + suffix):
            raise Refused(1, "record path already used; pass a new -R path (%s exists)" % (job.record + suffix))
    try:
        files.pid_line(os.getpid(), "x")
    except FileExistsError:
        raise Refused(1, "record path already used; pass a new -R path (%s.pid exists)" % job.record) from None
    job.claimed = True


def detach(job, files, plan, argv):
    """Start the detached copy and hand it the admitted job. The key travels in the pipe, never on a command line."""
    import _bounded_run
    job.detach, job.detached = False, True
    out, err, exit_file = (job.record + suffix for suffix in (".out", ".err", ".exit"))
    with open(out, "wb") as stdout, open(err, "ab") as stderr:
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), PREPARED, plan, *[a for a in argv if a != "-X"]],
            stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, **_bounded_run.detach_options())
    files.pid_line(proc.pid)
    proc.stdin.write(json.dumps(vars(job)).encode())
    proc.stdin.close()
    print("DETACHED pid=%d\nOUT=%s\nERR=%s\nEXIT=%s\nWAIT=Monitor until EXIT exists or the -P progress file goes "
          "stale; inspect the process and record before any kill" % (proc.pid, out, err, exit_file))


def new_run_state(job, plan):
    meta = model_registry.transport_meta(plan)
    job.plan = plan if meta else None  # what a refusal before the route is read is filed under
    job.client = (meta or {}).get("client") or "claude"
    job.proxy = job.wrapper = job.proxy_version = job.attested = job.attested_effort = job.window = ""
    job.held_env, job.anthropic = {}, True
    job.launch_id, job.parent_session = new_launch_id(), os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    os.environ["SIDECAR_LAUNCH_ID"] = job.launch_id
    job.scratch, job.output, job.reason, job.key = [], "", "", ""
    job.claimed = job.detached = job.child_started = job.child_ended = job.published = job.claims_checked = False
    job.limited = job.limit_seen = False
    job.limit_reset = job.limit_session = None


def launch(plan, argv):
    try:
        job, bad = job_call.parse(argv), None
    except Refused as exc:
        job, bad = exc.job, exc
    new_run_state(job, plan)
    files, code, handed_off = Files(job), 1, False
    try:
        claim(job, files)
        job_call.client(job.client).refuse_flags(argv)
        if bad:
            raise bad
        admit(job, plan, argv, files.say)
        if job.record and not job.claimed and not job.detach:
            take(job, files)
        register(job)
        if job.detach:
            detach(job, files, plan, argv)
            handed_off = True
            return 0
        code = run(job, files)
    except Refused as exc:
        code, job.reason = exc.code, str(exc)
        for line in exc.lines:
            files.say(line)
    finally:
        if not handed_off:
            end(job, files, code)
    return code


def run_prepared():
    job = SimpleNamespace(**json.loads(sys.stdin.buffer.read()))
    files, code = Files(job), 1
    try:
        code = run(job, files)
    except Refused as exc:
        code, job.reason = exc.code, str(exc)
        print("\n".join(exc.lines), file=sys.stderr)
    finally:
        end(job, files, code)
    return code


def check(plan, argv):
    """`--check`: the gates a launch meets, one line, nothing started. `--deep` spends one turn to prove the login."""
    import dispatch_facts
    deep = "--deep" in argv
    given = [a for a in argv if a != "--check"]
    argv = [a for a in given if a != "--deep"]
    say = lambda line: print(line, file=sys.stderr)  # noqa: E731
    try:
        job = job_call.parse(argv)
        new_run_state(job, plan)
        client = job_call.client(job.client)
        client.refuse_flags(given, check=True)
        if job.kind:
            job_call.apply_kind(job)
        job_call.check_values(job)
        for line in dispatch_facts.fact_lines(CLAUDE, job.model or job_call.default_model(plan), job.effort,
                                              job.kind, job.tier, job.prompt_file):
            print(line)
        try:
            job.program = client.find(job)
            job_call.load_route(job, plan)
            if job.facts["SC_TRANSPORT_STATE"] == "unavailable" and not job.unsuspend:
                raise Refused(7, "excluded from the roster; see model_registry.py available")
            client.load_credential(job, check=True)
            if job.wrapper:
                job_proxy.WRAPPERS[job.wrapper].check(job)
        except Refused as exc:
            print("UNAVAILABLE (%s)" % exc.lines[0])
            return exc.code
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        client.prove(job, check=True)
        refuse_unavailable(job, say)
        refuse_plan(job, say)
        refuse_peak(job, say, check=True)
        probed = "probe=skipped; --deep to dispatch one"
        if deep and not job.proxy:
            probed = prove_login(job)
    except Refused as exc:
        print(str(exc), file=sys.stdout if str(exc).startswith("UNAVAILABLE") else sys.stderr)
        for line in exc.lines[1:]:
            say(line)
        return exc.code
    print(client.ok_line(job, probed) + (" " + job.price_summary if job.price_summary else ""))
    return 0


def prove_login(job):
    """One real turn: a credential file that exists can still be revoked. A credit plan's turn is priced like any run."""
    if job.key and job.route.get("planOf"):
        os.makedirs(job.config_dir, exist_ok=True)
        job.ledger = os.path.join(os.path.expanduser("~"), ".claude", "sidecar_ledger.jsonl")
        job.label = job.label or "console-credit-probe"
    else:
        job.ledger = ""
    folder = tempfile.mkdtemp(prefix="job-check-")
    job.scratch.append(folder)
    job.record = os.path.join(folder, "probe.record.json")
    job.format, job.kind, job.disclosure, job.cache_ttl, job.persist = "stream-json", "", "full", "5m", False
    job.prompt, job.settings, job.tool_spec, job.mcp_config = "Reply with the single word OK.", "", "", {"mcpServers": {}}
    job.profile, job.max_output, job.disallowed = {"builtins": []}, job_call.output_cap(job), "Task,Agent"
    # Outside any repository: from one, the child would load its hooks, which dwarf a one-turn probe.
    job.run_cwd = job.workdir = folder
    job.append_file, job.append_chars = scratch_file(job, ""), 0
    job.work_key, job.head, job.doctrine = "", "unknown", ""
    job_call.check_window(job)
    try:
        code = run_child(job, Files(SimpleNamespace(**dict(vars(job), record=""))))
        publish_record(job, code)
        import cli_envelope
        row = cli_envelope.result_event(cli_envelope.events(job.output))
        if not job.output or code or not row or row.get("is_error"):
            raise Refused(3, "UNAVAILABLE (credential present at %s but the probe dispatch failed — re-login)"
                          % job.credential_source)
        served, usage = next(iter((row.get("modelUsage") or {}).items()), ("unknown", {}))
        return "servedModel=%s reportedWindow=%s probe=dispatched" % (served, usage.get("contextWindow") or "unknown")
    finally:
        end_seat(job)
        for path in job.scratch:
            shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else Path(path).unlink(missing_ok=True)


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    if len(argv) < 1 or argv[0] in ("-h", "--help"):
        import cli_usage
        print(cli_usage.usage(__doc__))
        return 2
    if os.name != "nt":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if argv[0] == PREPARED:
        return run_prepared()
    if argv[1:2] == ["--check"]:
        return check(argv[0], argv[1:])
    return launch(argv[0], argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
