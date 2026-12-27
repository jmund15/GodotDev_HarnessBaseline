#!/usr/bin/env python3
"""Wait for this session's jobs, and wake it when one needs it.

    watch_records.py --session --wake       every job of the session, its bench rosters and its background shells
    watch_records.py --pane                 the owner's live view: the running lines, reprinted as they change
    watch_records.py --digest <record|stream|transcript>    one job's whole course (`agent_progress.digest`)

`sidecar_fanout.py --wait` and `--wait-on` run the same wait over one fan-out's jobs (`wait_fanout`). What a job is
doing comes from `tools/job_state.py`; this file decides what is news and when to wake.

A job its fan-out may still start again is live work: one held for a plan's reset prints what it waits for and until
when, and its usage limit wakes nobody. It wakes the session when the fan-out gives it up.

A wait is a background call, and its exit is the wake. It exits on:
- a job that failed, died, was never started or whose files are gone;
- the last end of a group (`wakeWith` in the fan-out's inventory; `alone` is a group of one). A clean end while
  another job of its group runs, or while its fan-out runs a stage after its seats, is told at the next wake;
- a stall: a job's `stalled` row while its provider sends no traffic, or a Workflow agent whose transcript stopped;
- a job that compacts, reads the same files again and saved nothing; a job older than 9 in 10 of its shape;
- a check-in, CHECKIN_SECONDS after the session's last turn, inside its prompt cache.
Each event has one key, and the session's index remembers the keys it was told (`job_state.tell`), so it wakes once
whichever wait finds it. A standing condition (a wait for room, a usage limit, a stall whose provider still answers)
prints at every wake and wakes nobody. A Workflow run and a background shell bring their own notice when they end, so
here they are only live work.

A wake prints its news, a line per running job, and last the call that waits again. A second
session wait beside a live one takes over when that one ends. A wait ends as HOST GONE when no process can hear it.
"""
import collections
import glob
import json
import os
import re
import shlex
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks"))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import _hook_state  # noqa: E402
from amend_delivery import HOOK_TEXT_CAP  # noqa: E402
import adaptation  # noqa: E402
import job_state  # noqa: E402
import roster_watch  # noqa: E402

POLL_SECONDS = float(os.environ.get("WATCH_RECORDS_POLL_SEC", "0.5"))
# A dead session's wait ends within this long; one probe tests two pids (0.04 ms).
HOST_CHECK_SECONDS = float(os.environ.get("WATCH_RECORDS_HOST_SEC", "10"))
TRANSCRIPT_RETRY_SECONDS = 10.0  # the store walk that answers a missing transcript takes 0.3 s over 4,500 folders
# The orchestrator's prompt cache lives one hour: a wake after it rewrites the whole context, a wake
# before it reads the cache at a tenth of the input price. `_hook_state.ORCHESTRATOR_CHECKIN_SECONDS` owns the value.
CHECKIN_SECONDS = float(os.environ.get("WATCH_RECORDS_CHECKIN_SEC", _hook_state.ORCHESTRATOR_CHECKIN_SECONDS))
# A Workflow agent whose transcript has not grown for this long while its run is alive waits on a request that never
# returned. Basis: a completed Haiku seat compaction, the longest observed gap between rows of a healthy seat,
# took 3-6 min (A2b rail250 replay, 2026-10-14); the stalled seats of that run and of H3 sat 31+ min.
WORKFLOW_STALL_SECONDS = float(os.environ.get("WATCH_RECORDS_STALL_SEC", "600"))
# The Bash tool's longest foreground call: an agent inside one (a test run, a wait for a machine lane) is quiet that long.
SHELL_CALL_SECONDS = 600
# The proxy writes one traffic file per upstream reasoning item, every 20-40 s while a turn reasons (2026-09-30
# sol high), so a file younger than this bound means the provider is still working on the turn.
UPSTREAM_LIVE_S = 180
ARM_COMMAND = "python3 .claude/tools/watch_records.py --session --wake"
WAIT_TOOL = "python3 .claude/tools/sidecar_fanout.py --wait-on"  # a fan-out's own wait; `wait_fanout` runs it
HOST_GONE = "HOST GONE: %s; nothing can receive this wake, so the watcher exits"
ARM_CALL = "as its own Bash call with run_in_background: true and timeout 7200000"
PANE_COMMAND = "python3 .claude/tools/watch_records.py --pane"
PANE_CALL = "as its own Bash call with run_in_background: true and timeout 86400000"
PANE_KEY = "sidecar_pane"  # the live pane's process line, in session hook state
WAITS_KEY = "sidecar_watchers"  # the live waits: a session's (`session`) and a fan-out's (`waits`: its folder and labels)
SHELLS_KEY = "background_live"  # the shells the client listed at the last Stop (`record_shells`)
PANE_TITLE = "sidecar pane"
PANE_SECONDS = float(os.environ.get("WATCH_RECORDS_PANE_SEC", "20"))
PANE_HEARTBEAT_SECONDS = 600  # an unchanged pane reprints so its stamp shows it is alive
# A pane shows live work, so it ends once its frames have been idle this long. The bound reuses the heartbeat period,
# and a pane that ends early costs one restart, which the wake's pane hint asks for when work is live again.
PANE_IDLE_SECONDS = float(os.environ.get("WATCH_RECORDS_PANE_IDLE_SEC", str(PANE_HEARTBEAT_SECONDS)))
PANE_IDLE = "IDLE: no live work for %d min, so the pane exits; when work is live again, start `%s` %s."
# A wait that exits with a wake is gone before its output reaches the session, so the Stop at the end of that turn sees
# none. This mark carries the gap: written as the wait exits with work still live, cleared at the next prompt
# (hooks/sidecar_watch_rearm.py), by a new session wait, and by the first Stop it covers.
INFLIGHT_KEY = "sidecar_wake_inflight"
# The bench plugin calls these two by these names; delete them once it calls job_state.
_process_started, ended_code = job_state.process_started, job_state.ended_code
WAKE_CALL = "call"  # the group a fan-out writes on every job that names none: jobs launched together wake the session once
WAKE_ALONE = job_state.ALONE
PROJECT_ROOT = os.environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(HERE))
# Printed at every wake with work still live, before the re-arm line: a wake is where the next launch is chosen, and its
# text names only the re-arm, so the chain's next item reads as the whole next step.
OPEN_WORK_LINE = ("OPEN WORK: before re-arming, map everything else open in the session's work to jobs and launch each "
                  "item whose inputs are ready (orchestration §2).")
WAKE_HEAD = "WAITING"  # the line `wait_fanout` prints between a launch's own lines and its wake text
WAKE_LINE = re.compile(r"^STILL RUNNING \d+$", re.M)  # printed by every wake (`_still_running`)
WAKE_TEXT_CAP = HOOK_TEXT_CAP - 500  # room for the line that names where to read on
# The judge-and-act rule, printed with every check-in and overdue job so it is in context where the judgment is made.
CHECKIN_RULE = (
    "Judge each job now from its progress clause. Converging: new commits, new units reached, results improving. "
    "Not converging: the same unit reworked, results flat, a new cause each cycle. Waiting on a lock, a queue or a long "
    "run is not progress either: find what holds the job and remove it. A job not converging gets, in order "
    "of cost kept: an amend file for its brief (the brief's full file name plus `.amend.md`), its finished items split off, or a stop through "
    "tools/reap.py with these facts in hand. A job still progressing stops only on the owner's word. "
    "A job can progress while the run does not: then judge the run against its goal (orchestration §10). When the "
    "rounds so far left the goal's open question unsettled, the next dispatch is the cheapest check that settles it "
    "(a probe on real answers, a measurement), not another round of the same work. "
    "`watch_records.py --digest <record or transcript>` prints a job's whole course. Then re-arm (the RE-ARM NOW line).")


# ------------------------------------------------------------------ who hears a wake
def _registry_started(row):
    """A session-registry row's process start (`procStart`, 100 ns units since 1601) as epoch seconds, or 0.0."""
    try:
        return int(row["procStart"]) / 1e7 - 11644473600
    except (KeyError, TypeError, ValueError):
        return 0.0


def _registry_rows():
    """Every session-registry row this machine's logins hold: `<login>/sessions/<pid>.json`."""
    import _logins
    try:
        logins = _logins.login_dirs()
    except Exception:  # an unreadable login source must never end a watcher: see host_anchor's posture
        return
    for login in logins:
        folder = os.path.join(login, "sessions")
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".json"):
                continue
            row = _hook_state.read_json_salvage(os.path.join(folder, name))
            if isinstance(row, dict):
                yield row


def host_anchor(session_id):
    """(pid, creation epoch) of a live process the session registry names for `session_id`, else None.

    The client writes one row per live host into its login's `sessions/` folder: the host's pid, the session id
    and its process start. A row whose pid is gone, or whose pid now runs a process that started later, anchors
    nothing. No row at all means the host is not observable (an old client, or a proof fixture), and the caller
    enforces nothing: only a positive registry row ever ends a watcher."""
    try:
        for row in _registry_rows():
            pid = row.get("pid")
            if row.get("sessionId") != session_id or not isinstance(pid, int):
                continue
            live = job_state.process_started(pid)
            if live is None:
                continue
            started = _registry_started(row)
            if started and live and abs(live - started) > job_state.START_SLACK_S:
                continue
            return pid, started or live
    except Exception:  # fail open: nothing observed means nothing enforced, never an ended watcher
        return None
    return None


class Lifetime:
    """Whether anything can still receive this watcher's wake.

    A wake lands only if two processes live: the shell that caught this watcher's output (its parent, opened by
    the session's Bash tool) and the session host behind that shell. The host is read once from the session
    registry at arm, then both are tested for liveness `HOST_CHECK_SECONDS` apart. A live pid whose process
    start no longer matches is a reused pid, not a survivor.
    """

    def __init__(self, session_id, now=None):
        self.session = session_id
        self.parent = os.getppid()
        self.parent_start = job_state.process_started(self.parent) if self.parent else None
        self.anchor = host_anchor(session_id)
        self.checked = time.time() if now is None else now
        self.gone = None

    def verdict(self, now=None):
        """None while a receiver may still exist, else the reason this watcher cannot be heard."""
        now = time.time() if now is None else now
        if self.gone is None and now - self.checked >= HOST_CHECK_SECONDS:
            self.checked = now
            self.gone = self._check()
        return self.gone

    def _check(self):
        if self.parent:
            started = job_state.process_started(self.parent)
            if started is None or (self.parent_start and started
                                   and abs(started - self.parent_start) > job_state.START_SLACK_S):
                return "the shell that carries its output is gone (pid %d)" % self.parent
        if self.anchor is None:
            self.anchor = host_anchor(self.session)
            return None
        pid, started = self.anchor
        live = job_state.process_started(pid)
        if live is None or (started and live and abs(live - started) > job_state.START_SLACK_S):
            return "no live session host serves session %s (host pid %d)" % (self.session[:8], pid)
        return None


_TRANSCRIPTS = {}  # session id -> (path or None, the time a miss may be retried)


def _transcript_path(session):
    """The session's transcript, found once and kept; a miss is retried TRANSCRIPT_RETRY_SECONDS apart."""
    path, retry = _TRANSCRIPTS.get(session, (None, 0.0))
    if not (path and os.path.isfile(path)) and time.time() >= retry:
        import _logins
        found = _logins.find_session_transcript(session)
        path = str(found) if found else None
        _TRANSCRIPTS[session] = path, time.time() + TRANSCRIPT_RETRY_SECONDS
    return path


_TURN_CACHE = {}


def _last_turn(path, chunk=65536):
    """Epoch seconds of the transcript's newest timestamped row, or None. Read backward from the end, and once per
    (size, mtime). The client also appends untimestamped metadata rows (an artifact view, the title, the bridge row)
    while the session is idle; they move the file's mtime but spend no prompt cache, so mtime is not the clock."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (stat.st_size, stat.st_mtime_ns)
    if _TURN_CACHE.get(path, (None,))[0] == key:
        return _TURN_CACHE[path][1]
    found, carry = None, b""
    try:
        with open(path, "rb") as fh:
            end = stat.st_size
            while end > 0 and found is None:
                start = max(0, end - chunk)
                fh.seek(start)
                lines = (fh.read(end - start) + carry).split(b"\n")
                carry, lines = (lines[0], lines[1:]) if start else (b"", lines)
                for line in reversed(lines):
                    if b'"timestamp"' not in line:
                        continue
                    try:
                        stamp = json.loads(line).get("timestamp")
                    except (ValueError, AttributeError):
                        continue
                    if stamp:
                        found = job_state.epoch(stamp) or None
                        break
                end = start
    except OSError:
        return None
    _TURN_CACHE[path] = (key, found)
    return found


# ------------------------------------------------------------------ the waits a session has
def _session():
    return os.environ.get("CLAUDE_CODE_SESSION_ID")


def _state(session):
    return (_hook_state.read_json_salvage(_hook_state.state_path(session)) if session else None) or {}


def _live(wait):
    return job_state.line_gone(wait.get("process")) is False


def session_watcher_live(state):
    """True when `state` (a session's hook state) lists a live session wait. An in-flight wake is never an answer."""
    return any(wait.get("session") and _live(wait) for wait in state.get(WAITS_KEY) or [])


def session_armed(session):
    return session_watcher_live(_state(session))


def wake_inflight(state, now=None):
    """True while a wait that exited with a wake has not had it delivered. A day bounds a wake that never arrives."""
    at = (state.get(INFLIGHT_KEY) or {}).get("at")
    return isinstance(at, (int, float)) and (time.time() if now is None else now) - at <= job_state.DAY


def session_covered(state):
    """True when the session is watched: a live session wait, or a wake on its way."""
    return session_watcher_live(state) or wake_inflight(state)


def wait_live(state):
    """True while any fan-out wait of the session is live: it wakes the session by the check-in at the latest."""
    return any(wait.get("waits") and _live(wait) for wait in state.get(WAITS_KEY) or [])


def awaited(folder, label, state):
    """True when a live fan-out wait waits on this job, named by its folder and label: an attempt on another plan
    writes a new record in the same folder."""
    return any(job_state.norm(wait["waits"].get("dir")) == job_state.norm(folder)
               and label in wait["waits"].get("labels", ()) and _live(wait)
               for wait in state.get(WAITS_KEY) or [] if wait.get("waits"))


def _register(**what):
    """(state path, this process's line, the live session wait that keeps a new one out). The check and the add share
    one locked update."""
    session, identity, covering = _session(), job_state.process_line(), []
    if not session:
        return None, identity, None

    def add(state):
        if what.get("session"):
            state.pop(INFLIGHT_KEY, None)
            covering.extend(wait["process"] for wait in state.get(WAITS_KEY) or [] if wait.get("session") and _live(wait))
            if covering:
                return
        state[WAITS_KEY] = [*(state.get(WAITS_KEY) or []), {"process": identity, **what}][-50:]

    path = _hook_state.state_path(session)
    _hook_state.update_json_locked(path, add)
    return path, identity, covering[0] if covering else None


def register_wait(folder, labels):
    """(state path, identity) of this process registered as the wait on `labels` under `folder`."""
    return _register(waits={"dir": str(folder), "labels": sorted(labels)})[:2]


def deregister(path, identity):
    if path:
        _hook_state.update_json_locked(path, lambda state: state.__setitem__(
            WAITS_KEY, [wait for wait in state.get(WAITS_KEY) or [] if wait.get("process") != identity]))


def mark_inflight():
    """Cover the jobs a wait leaves running until its notice reaches the session."""
    if _session():
        _hook_state.update_json_locked(_hook_state.state_path(_session()),
                                       lambda state: state.__setitem__(INFLIGHT_KEY, {"at": time.time()}))


def clear_inflight(path):
    """Drop the in-flight wake mark, when one is set. Returns whether it cleared one."""
    if not path or INFLIGHT_KEY not in (_hook_state.read_json_salvage(path) or {}):
        return False
    _hook_state.update_json_locked(path, lambda state: state.pop(INFLIGHT_KEY, None))
    return True


# ------------------------------------------------------------------ what is live
class View:
    """What a wait watches, at one poll. `settled` is False while the wait cannot know the session's shells yet."""

    def __init__(self, jobs, rosters=(), shells=(), settled=True, unread=None):
        self.jobs, self.rosters, self.shells, self.settled = jobs, list(rosters), list(shells), settled
        self.unread = unread  # what lost the latest roster read, so no rosters is not read as none
        self.processes = [job for job in jobs if job.kind == "process"]
        self.workflows = [job for job in jobs if job.kind == "workflow" and job.live]

    @property
    def live(self):
        return (sum(1 for job in self.processes if job.live or job.held) + len(self.workflows) + len(self.shells)
                + sum(1 for roster in self.rosters if roster.live))


def record_shells(session, shells):
    """Keep the shells the client lists as running, `{id: what each does}` from a Stop payload: a wait gets no payload.
    A shell keeps the time it was first listed."""
    def change(state):
        listed = state.get(SHELLS_KEY)
        known, now = listed.get("shells") if isinstance(listed, dict) else {}, time.time()
        state[SHELLS_KEY] = {"at": now, "shells": {
            ident: {"what": what, "since": (known.get(ident) or {}).get("since") or now} for ident, what in shells.items()}}
    _hook_state.update_json_locked(_hook_state.state_path(session), change)


def session_view(session):
    """A function reading all of the session's live work. A shell started in this turn is known at the turn's Stop, so
    a wait armed before that Stop is not settled until it."""
    armed, rosters = time.time(), roster_watch.session_rosters(session)

    def read():
        listed = _state(session).get(SHELLS_KEY)
        listed = listed if isinstance(listed, dict) else {}
        shells = [(ident, row["what"], row["since"]) for ident, row in (listed.get("shells") or {}).items()]
        return View(job_state.jobs(session), rosters(), shells, (listed.get("at") or 0) >= armed, rosters.failure)
    return read


# ------------------------------------------------------------------ what is news
News = collections.namedtuple("News", "key wakes head more", defaults=(list,))


def news(view, now=None):
    """Every event of `view`, told or not: a `News` whose `wakes` says whether it alone is worth a wake now and whose
    `more()` reads the lines printed under it."""
    now, out = time.time() if now is None else now, []
    for job in view.jobs:
        if job.kind == "process":
            out += _running_news(job, now) if job.live else end_news(job, view.processes)
        elif job.kind == "workflow" and job.live:
            out += _workflow_news(job, now)
        elif job.kind == "native" and job.labels and job.lapsed:
            out.append(News("native:%s" % job.id, True, "NEVER STARTED %s: the Workflow call for %s was not issued"
                            % (", ".join(job.labels), job.file)))
    return out + [News(*row) for row in roster_watch.news(view.rosters)]


def end_news(job, processes):
    """A job's end. It wakes at once when the job failed, else when no job of its group runs. A clean end its fan-out
    holds for a later stage is news once that stage ends. A launch its own caller waited for is that caller's news, and
    one this session stopped is no news to it. A launch its plan's usage limit refused wakes only as the last of its
    group: the job that met the limit spent and woke the session, and each refusal behind it repeats that one fact.
    While the fan-out may still start again a job of its own that met the limit mid-run, that job woke nobody, so the
    refusal does."""
    key = job_state.end_key(job)
    if job.stopped:
        return [News(key, False, "STOPPED %s (stopped by this session)" % job.label)]
    if not job.detached and not job.fanout or job.held and not job.failed:
        return []
    last = not any(other.live for other in processes if other.line == job.line and other.group == job.group
                   and job.group != job_state.ALONE)
    repeat = job.limit_until and not any(other.live and other.code == job_state.USAGE_LIMIT_CODE and not other.limit_until
                                         for other in processes if other.line == job.line)
    return [News(key, last or job.failed and not repeat, _end_head(job), lambda: _end_lines(job))]


def _end_head(job):
    return {"died": "DIED %s: its launcher is gone and wrote no end" % job.label,
            "unstarted": "NEVER STARTED %s: %s" % (job.label, job.reason or "its fan-out ended before launching it"),
            "lost": "GONE %s: its files were deleted, so its result and dispatch row are lost; note the loss where its "
                    "result was due" % job.label}.get(job.state) or (
        "ENDED %s exit=%s %s" % (job.label, job.code, job.reason) if job.reason else
        "DONE %s exit=%s" % (job.label, job.code))


def _end_lines(job):
    if job.state == "died":
        import reap
        table = reap.process_table()
        pids = [pid for pid in reap.launch_census(table).get(job.id.partition("#")[0], [])
                if pid in table and not reap.is_server_image(table[pid])]
        return ["  still running and spending: %s; stop them with tools/reap.py %s --reason orphan"
                % (", ".join(map(str, pids)), " ".join(map(str, pids)))] if pids else []
    return usage_lines(job) + result_lines(job) + (job_wake_lines(job.folder) if job.state == "ended" and not job.reason else [])


def result_lines(job):
    """What a job that reached an end of its own left behind (`wake_digest.job_lines`)."""
    import wake_digest
    return wake_digest.job_lines(job) if job.state == "ended" and not job.reason else []


def _cycling(seen):
    """A job that compacted, read the same files again, gained no ground and saved nothing."""
    return seen["reread"] and not seen["saved"]


def _running_news(job, now):
    out, stream = [], job.stream
    if job.stalled and _still_reasoning(job) is None:
        out.append(News("stall:%s:%s" % (job.id, job.stalled.get("ts")), True, _stall_text(job)))
    if not stream or job.state != "running" or job.ended:
        return out
    seen = job_state.compaction(stream)
    if _cycling(seen):
        out.append(News("compacting:%s" % job.id, True,
                        "COMPACTING %s compacted %d, re-read %s" % (job.label, seen["count"], seen["reread"])))
    shape, past = _past_runs(_progress(stream), job.writer)
    age = (now - (job.began or now)) / 60.0
    if past and past[1] is not None and age > past[1]:
        # Keyed by launch: jobs started together pass the same mark a minute apart, and each wake already shows them all.
        out.append(News("overdue:%s:%s" % (job.line, shape), True,
                        "OVERDUE %s: %d min, longer than 9 in 10 finished %s jobs took (%d min, n=%d)"
                        % (job.label, age, shape, round(past[1]), past[0])))
    return out


def _still_reasoning(job):
    """Seconds since a stalled job's provider last sent traffic, None when that is too long ago or unknown."""
    age = job_state.upstream_age(job)
    return age if age is not None and age < UPSTREAM_LIVE_S else None


def _stall_text(job, age=None):
    return "STALLED %s idle=%s%s" % (job.label, job.stalled.get("idle", "?"), "" if age is None else
                                     " (upstream traffic %ds ago: the provider is still reasoning this turn)" % age)


def _open_call(transcript):
    """The tool an agent waits on: its last call with no result yet, None when the provider holds the turn."""
    calls = {}
    for row in job_state.json_rows(transcript):
        content = (row.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_use":
                calls[block.get("id")] = block.get("name")
            elif isinstance(block, dict) and block.get("type") == "tool_result":
                calls.pop(block.get("tool_use_id"), None)
    return list(calls.values())[-1] if calls else None


def _workflow_news(run, now):
    out = []
    for agent, label, done in run.agents():
        path = run.transcript(agent)
        if done or not os.path.isfile(path):
            continue
        seen, stat = job_state.compaction(path), os.stat(path)
        if _cycling(seen):
            out.append(News("compacting:%s:%s" % (run.id, agent), True, "COMPACTING workflow %s %s compacted %d, re-read %s"
                            % (run.id, label, seen["count"], seen["reread"])))
        idle = now - stat.st_mtime
        call = _open_call(path) if idle >= WORKFLOW_STALL_SECONDS else None
        if idle >= WORKFLOW_STALL_SECONDS + (SHELL_CALL_SECONDS if call else 0):
            # The key carries the size: an agent that grows and stalls again is a new event.
            out.append(News("stall:%s:%s:%d" % (run.id, agent, stat.st_size), True,
                            "STALLED workflow %s %s idle=%d min: its transcript stopped growing while the run is alive, so "
                            "%s; stop it with tools/reap.py or wait for the client's retry"
                            % (run.id, label, idle // 60, "its %s call has not returned" % call if call
                               else "its request has not returned")))
    return out


def usage_lines(job):
    """The usage limit a job's provider answered with, for its end and for every wake while it retries."""
    reset = (job.usage or {}).get("resetsAt")
    return ["USAGE-LIMIT %s %s resets %s" % (
        job.label, job.usage.get("transport") or "unknown", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(reset))
        if isinstance(reset, (int, float)) and reset > 0 else "unknown")] if job.usage else []


def standing(job):
    """The conditions a running job stands in, printed at every wake. A wait for room is its running line."""
    return usage_lines(job) + ([_stall_text(job, _still_reasoning(job))] if job.stalled else [])


# The bound on the project's `job_wake` command. The slowest measured one took 1.0-1.3 s (three runs); ten times
# that keeps a loaded machine green and holds a wake back at most 15 s per ended job.
JOB_WAKE_TIMEOUT_S = 15


def job_wake_lines(run_dir, root=None):
    """The indented lines the project's `job_wake` command (`adaptation.py`) prints for `run_dir`, the run folder a
    job that just ended wrote into; the command's `<run>` word is that folder. Nothing when the project declares no
    command, `run_dir` is unknown, or the command prints nothing; a command that fails, does not start or overruns
    says so in one line, so a broken command never reads as a silent one. A relative `run_dir` is the project root's."""
    if not run_dir:
        return []
    root = root or os.environ.get("CLAUDE_PROJECT_DIR") or PROJECT_ROOT
    command = adaptation.get(os.path.join(root, ".claude"), "job_wake").strip()
    if not command:
        return []
    import shlex
    import _bounded_run
    try:
        words = [word.replace("<run>", os.path.join(root, str(run_dir))) for word in shlex.split(command)]
        if words[0] in ("python3", "python"):
            words[0] = sys.executable
        done = _bounded_run.run_bounded(words, JOB_WAKE_TIMEOUT_S, cwd=root, env=dict(os.environ, CLAUDE_PROJECT_DIR=root))
    except (OSError, ValueError) as err:
        return ["  job wake: `%s` did not start (%s)" % (command, err)]
    if done.returncode is None:
        return ["  job wake: `%s` did not return within %d s" % (command, JOB_WAKE_TIMEOUT_S)]
    if done.returncode:
        return ["  job wake: `%s` exited %d: %s" % (command, done.returncode, " ".join((done.stderr or "").split())[-300:])]
    return ["  " + line for line in done.stdout.splitlines() if line.strip()]


# ------------------------------------------------------------------ a line per running job
def _progress(stream):
    import agent_progress
    return agent_progress.read(stream) if stream else None


def _past_runs(progress, writer):
    """`(shape, (n, p90 minutes))` of the finished jobs shaped like this one, or (None, None)."""
    if progress is None or not progress.readable:
        return None, None
    import agent_progress
    shape = "writer" if (progress.writer if progress.writer is not None else writer) else "read-only"
    return shape, agent_progress.history(shape)


def progress_clause(stream, now, job=None):
    """`progress: ...` for one stream (`agent_progress.clause`), None when it is absent or empty. A job's carries how
    long the finished jobs of its shape took."""
    import agent_progress
    progress = _progress(stream)
    if progress is None:
        return None
    shape, past = _past_runs(progress, job.writer) if job else (None, None)
    return agent_progress.clause(progress, now=now, window=CHECKIN_SECONDS, shape=shape, history=past,
                                 age_min=(now - (job.began or now)) / 60.0 if job else None,
                                 writes=job.writer if job else None)


def compaction_clause(compaction):
    """`compacted <n> (<m> min compacting)`; the parenthesis is absent when no boundary carried a duration."""
    text = "compacted %d" % compaction["count"]
    if compaction["minutes"] is not None:
        text += " (%s min compacting)" % ("%.1f" % compaction["minutes"]).rstrip("0").rstrip(".")
    return text


def wait_line(job):
    kind = "QUOTA" if job.waiting.get("event") == "waiting-quota" else "MEMORY"
    return "WAITING-%s %s: %s" % (kind, job.label, job.waiting.get("message") or "")


def _process_line(job, now):
    if job.state != "running":
        return [wait_line(job) if job.state == "waiting" else "QUEUED %s" % job.label]
    if job.ended:
        return ["RUNNING %s: ended, and its fan-out has not finished with it" % job.label]
    stream = job.stream
    wrote = max([stat.st_mtime for _, stat in _hook_state.stat_present(
        [path for path in glob.glob(glob.escape(job.record) + ".*") + [stream] if path])], default=job.began)
    seen = job_state.compaction(stream)
    clause = progress_clause(stream, now, job)
    return ["RUNNING %s for %d min, last write %d min ago%s" % (
        job.label, (now - job.began) // 60, max(now - wrote, 0) // 60,
        ", " + compaction_clause(seen) if seen["count"] else "")] + (["  " + clause] if clause else [])


def _workflow_line(run, now):
    import dispatch_table
    agents = run.agents()
    pins, total = dispatch_table.workflow_pins(run.asked), max(len(run.asked), len(agents))
    head = " ".join(filter(None, ["RUNNING workflow %s %s" % (run.name, run.id), pins, "for %d min, agents %d%s done" % (
        max(now - run.at, 0) // 60, sum(done for _, _, done in agents), " of %d" % total if total else "")]))
    lines = []
    for agent, label, done in agents:
        if done:
            continue
        seen, clause = job_state.compaction(run.transcript(agent)), progress_clause(run.transcript(agent), now)
        head += "; %s %s" % (label, compaction_clause(seen)) if seen["count"] else ""
        lines += ["  %s: %s" % (label, clause)] if clause else []
    return [head] + lines


def _roster_line(roster, now):
    out = ["RUNNING roster %s: %s" % (roster.name, roster.last)]
    for cell, stream in roster.cells:
        clause, seen = progress_clause(stream, now), job_state.compaction(stream)
        out += ["  %s: %s" % (cell, clause)] if clause else []
        out += ["  %s %s" % (cell, compaction_clause(seen))] if seen["count"] else []
    return out


def _shell_line(ident, what, since, now):
    minutes = int((now - since) // 60)
    return "RUNNING shell %s for %s: %s" % (ident, "%dh%02dm" % divmod(minutes, 60) if minutes >= 60
                                            else "%d min" % minutes, what)


def running_lines(view, now=None):
    """What each live job, run, roster and shell of `view` is doing, for a wake and for the pane."""
    now, out = time.time() if now is None else now, []
    for job in view.processes:
        if job.live:
            out += _process_line(job, now)
        elif job.held:
            out.append("RUNNING %s: ended, and its fan-out runs the stage after it" % job.label)
    for run in view.workflows:
        out += _workflow_line(run, now)
    for roster in view.rosters:
        out += _roster_line(roster, now) if roster.live else []
    return out + [_shell_line(*shell, now) for shell in view.shells]


# ------------------------------------------------------------------ the wait
def _still_running(live, settle, arm):
    """A wake's last lines. The wait exits as it wakes, so with work still live nothing waits until the session makes
    the next call: that call closes the text. `settle` ends this wait's registration before the call is asked for."""
    print("STILL RUNNING %d" % live, flush=True)
    settle()
    if live:
        print(OPEN_WORK_LINE, flush=True)
        print("RE-ARM NOW: %s %s" % arm, flush=True)


def _tell(session, keys, told):
    """The keys not told before. A wait with no session keeps its own list."""
    fresh = job_state.tell(session, keys) if session and keys else {key for key in keys if key not in told}
    told.update(keys)
    return fresh


def wait(read, session, unregister, arm):
    """Poll `read()` (a `View`) until the session is needed, then print why and return 0."""
    armed, lifetime, told = time.time(), Lifetime(session) if session else None, set()
    while True:
        if lifetime and lifetime.verdict():
            print(HOST_GONE % lifetime.gone, flush=True)
            return 0
        view, now = read(), time.time()
        known = told | (job_state.book(session).told if session else set())
        found = [item for item in news(view, now) if item.key not in known]
        # A turn the session took since the arm read its prompt cache, so the check-in counts from that turn.
        since = now - max(armed, _last_turn(_transcript_path(session) or "") or 0) if session else now - armed
        woke = _tell(session, [item.key for item in found if item.wakes], told)
        due = view.live and since >= CHECKIN_SECONDS
        if not (woke or due or (not view.live and view.settled)):
            time.sleep(POLL_SECONDS)
            continue
        fresh = woke | _tell(session, [item.key for item in found if not item.wakes], told)
        told_now = [item for item in found if item.key in fresh]
        for item in told_now:
            print("\n".join([item.head] + item.more()), flush=True)
        heads = {item.head for item in told_now}
        lost = ["ROSTERS UNREAD (%s: %s): a bench queue this session started may be running unseen"
                % (type(view.unread).__name__, view.unread)] if view.unread else []
        stands = [line for job in view.processes if job.live for line in standing(job)]
        for line in stands + lost + _closing(session, view.live):
            if line not in heads:
                print(line, flush=True)
        if not (woke or due):
            if not view.unread:
                print("NONE", flush=True)
            return 0
        for line in running_lines(view):
            print(line, flush=True)
        if not woke:
            print("CHECKIN after %d min: %s" % (since // 60, CHECKIN_RULE), flush=True)
        elif any(key.startswith("overdue:") for key in woke):
            print(CHECKIN_RULE, flush=True)
        _still_running(view.live, _leave(unregister, view.live), arm)
        return 0


def _leave(unregister, live):
    def settle():
        unregister()
        if live:
            mark_inflight()
    return settle


def _closing(session, live):
    """The line before a wake's running lines: the call that starts a pane while none runs."""
    if not session or not live or _pane_live(_state(session)):
        return []
    return ["PANE none: the owner has no live progress view. Start `%s` %s; never read its output."
            % (PANE_COMMAND, PANE_CALL)]


def wait_session(session):
    """`--session --wake`. Beside a live session wait it stays, and takes over when that one ends."""
    lifetime = Lifetime(session)
    path, identity, covering = _register(session=True)
    while covering:
        time.sleep(POLL_SECONDS)
        if lifetime.verdict():
            print(HOST_GONE % lifetime.gone, flush=True)
            return 0
        if not session_armed(session):  # a read, since the locked update rewrites the state file
            path, identity, covering = _register(session=True)
    try:
        return wait(session_view(session), session, lambda: deregister(path, identity), (ARM_COMMAND, ARM_CALL))
    finally:
        deregister(path, identity)


def wait_command(out_dir):
    """The call that attaches again to the fan-out jobs under `out_dir`."""
    return "%s %s" % (WAIT_TOOL, shlex.quote(str(out_dir).replace("\\", "/")))


def wait_fanout(folder, inventories, unregister):
    """Stay until these fan-outs' jobs need the session, then print its wake text. `--wait` and `--wait-on` end here.
    An inventory is read at each poll, so a job's latest attempt is the one judged; one that will not read keeps its
    last good reading."""
    session, last = _session(), dict(inventories)

    def read():
        for path in last:
            last[path] = job_state.load_inventory(path) or last[path]
        return View([job for path, doc in last.items() for job in job_state.inventory_jobs(path, doc, session)])
    print(WAKE_HEAD, flush=True)
    return wait(read, session, unregister, (wait_command(folder), ARM_CALL))


def end_wait_unwaited(folder, live, unregister):
    """End a `--wait` that does not stay, because the NATIVE call it printed is the session's to issue now: the same
    last lines as a wake, so `wake_text` brings that call into the session. `live` jobs run on with no waiter."""
    _still_running(live, _leave(unregister, live), (wait_command(folder), ARM_CALL))


def wake_text(path):
    """The wake text in the background output at `path`, None when that call printed no wake. A background call's
    notice carries only this path, so `hooks/sidecar_watch_rearm.py` brings the text into the session with it. Whole
    lines within one hook value; a longer text ends with where to read on."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            output = fh.read()
    except (OSError, TypeError):
        return None
    if not WAKE_LINE.search(output):
        return None
    text = output.rpartition("\n%s\n" % WAKE_HEAD)[2].strip()
    if len(text) <= WAKE_TEXT_CAP:
        return text
    whole = text[:WAKE_TEXT_CAP].rpartition("\n")[0]
    return "%s\nThe rest is in %s, after the line: %s" % (whole, path, whole.rpartition("\n")[2][:120])


# ------------------------------------------------------------------ the pane
def pane_frame(lines, now=None):
    """One frame: the check-in lines, or idle, closed by a stamp line counting the running jobs. The stamp closes the
    frame because a viewer shows the output's tail."""
    now = time.time() if now is None else now
    lines = list(lines)
    jobs = sum(1 for line in lines if line and not line[0].isspace())
    stamp = "%s %s: %s" % (PANE_TITLE, time.strftime("%H:%M:%S", time.localtime(now)),
                           "%d running" % jobs if lines else "idle")
    return "\n" + "\n".join((lines or ["idle: no sidecar, Workflow, roster or shell running"]) + [stamp]) + "\n"


def pane_due(key, last_key, last_at, now):
    """True when a frame prints: its lines changed, or PANE_HEARTBEAT_SECONDS passed since the last frame."""
    return key != last_key or now - last_at >= PANE_HEARTBEAT_SECONDS


def pane_idle_over(lines, idle_since, now):
    """True when the pane has shown no live work since `idle_since` for PANE_IDLE_SECONDS."""
    return not lines and idle_since is not None and now - idle_since >= PANE_IDLE_SECONDS


def _pane_live(state):
    return job_state.line_gone(state.get(PANE_KEY)) is False


def pane_main(session):
    """Append a frame of `running_lines` when `pane_due`, never a rewrite: the desktop client reads only the bytes past
    its saved offset. Exits COVERED beside a live pane, IDLE once the work is over, and HOST GONE when no session can
    read its frames."""
    path, identity, covering = _hook_state.state_path(session), job_state.process_line(), []

    def claim(state):
        if _pane_live(state):
            covering.append(state[PANE_KEY])
        else:
            state[PANE_KEY] = identity

    _hook_state.update_json_locked(path, claim)
    if covering:
        print("COVERED by %s: a live pane is registered" % covering[0], flush=True)
        return 0
    read, last_key, last_at, idle_since = session_view(session), None, 0.0, None
    lifetime = Lifetime(session)
    try:
        while True:
            if lifetime.verdict():
                print(HOST_GONE % lifetime.gone, flush=True)
                return 0
            try:
                lines = running_lines(read())
            except Exception as exc:
                lines = ["pane read failed: %s: %s" % (type(exc).__name__, exc)]
            now = time.time()
            if pane_due(tuple(lines), last_key, last_at, now):
                sys.stdout.write(pane_frame(lines, now))
                sys.stdout.flush()
                last_key, last_at = tuple(lines), now
            idle_since = None if lines else (now if idle_since is None else idle_since)
            if pane_idle_over(lines, idle_since, now):
                print(PANE_IDLE % (PANE_IDLE_SECONDS // 60, PANE_COMMAND, PANE_CALL), flush=True)
                return 0
            time.sleep(PANE_SECONDS)
    finally:
        _hook_state.update_json_locked(
            path, lambda state: state.pop(PANE_KEY, None) if state.get(PANE_KEY) == identity else None)


# ------------------------------------------------------------------ the command line
def digest_main(target):
    """Print `agent_progress.digest` of a record's stream, a stream or a transcript; 1 when unreadable."""
    import agent_progress
    path = job_state.stream_of(target) if target.endswith(".record.json") else target
    progress = _progress(path)
    if progress is None or not progress.readable:
        print("progress unreadable %s" % target, flush=True)
        return 1
    print(agent_progress.digest(progress, label=os.path.basename(path)), flush=True)
    return 0


def main(args=None):
    argv = list(sys.argv[1:] if args is None else args)
    if len(argv) == 2 and argv[0] == "--digest" and not argv[1].startswith("--"):
        return digest_main(argv[1])
    run = {("--session", "--wake"): wait_session, ("--pane",): pane_main}.get(tuple(sorted(argv)))
    if run and _session():
        return run(_session())
    print("Usage: watch_records.py --session --wake | --pane | --digest <record|stream|transcript>%s"
          % (" (it needs CLAUDE_CODE_SESSION_ID)" if run else ""), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
