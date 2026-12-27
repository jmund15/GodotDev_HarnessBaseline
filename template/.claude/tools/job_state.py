#!/usr/bin/env python3
"""What every job a session started is doing. The one reader of job state: every tool and hook that asks, asks here.

Two files hold the facts, and the program that starts a job writes them as it starts it.

`<hook state dir>/<session id>.jobs.jsonl` is the session's index. One line per fact, only ever appended, under a lock:
    {"open": "run"}       tools/job_runner.py, once a launch passed its gates (`open_run`)
    {"open": "fanout"}    tools/sidecar_fanout.py, once its inventory is on disk
    {"open": "native"}    tools/sidecar_fanout.py, for the jobs it leaves to a Workflow call
    {"open": "workflow"}  hooks/dispatch_table.py, from that call's own result
    {"told": [key]}       an event this session was told, whoever told it (`tell`)
    {"stopped": launch}   tools/reap.py, for a job this session stopped
    {"closed": [id]}      hooks/dispatch_table.py, for an opened line that can bring no more news

`<record>.journal.jsonl` is one job's own account (`job_runner.Files.journal`). A job's state is its journal's last
word. One case needs a check: a journal with no end, whose process is gone, died.

A fan-out's inventory names its jobs, the attempt each is on and the group each wakes with, what it holds a job for
(`hold`) and the jobs it is done with (`final`, `refused`). A live fan-out may start any other again, so that job is not
over, however long ago its attempt ended. A Workflow run is read
from the files the client keeps for it. Nothing here reads a command line, and nothing here starts a process.
"""
import glob
import json
import os
import re
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks"))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import _file_lock  # noqa: E402
import _hook_state  # noqa: E402

DAY = 24 * 3600
KEEP_DAYS = 90
# How long a hand-off may wait for its Workflow call before it counts as never issued: over ten times the slowest
# fan-out preflight measured (52 s of 57), so a slow turn is not called a lost job.
HANDOFF_SECONDS = 600
# Seconds a live pid may read as created after its stamp before it counts as another process. The stamp is whole
# seconds, and Linux derives a start from a whole-second boot time that moves when the clock slews.
START_SLACK_S = 1 if os.name == "nt" else 3
USAGE_LIMIT_CODE = "10"  # the exit a fan-out answers by starting the job again (`sidecar_fanout.USAGE_LIMIT_EXIT`)
ALONE = "alone"  # a job's `wakeWith` that makes it a group of one
WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


def epoch(stamp):
    """ISO-8601 `2026-09-23T01:41:08Z` (fractional seconds allowed) as epoch seconds; 0.0 when it does not parse."""
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def read_json(path):
    """The JSON object at `path`, else None. A writer renames a new file over the old one, and Windows refuses a read
    in that instant, so a refused read is tried three times."""
    for attempt in range(3):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except (FileNotFoundError, NotADirectoryError, TypeError):
            return None
        except (OSError, ValueError):
            if attempt < 2:
                time.sleep(0.005)
    return None


def json_rows(path):
    """The JSON objects of a line file, oldest first; a line that does not parse (one still being written) is skipped."""
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for text in fh:
                try:
                    row = json.loads(text)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


# ------------------------------------------------------------------ processes
def _linux_start(pid):
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            ticks = int(fh.read().decode("utf-8", "replace").rsplit(")", 1)[1].split()[19])
        with open("/proc/stat", encoding="utf-8") as fh:
            boot = next(int(line.split()[1]) for line in fh if line.startswith("btime "))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def process_started(pid):
    """Creation epoch of a live process; None when it is gone, 0.0 when its creation time cannot be read."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except OSError:
            pass
        return _linux_start(pid) or 0.0
    import ctypes
    import _win_processes as win
    handle = win.open_process(pid)
    if not handle:
        return 0.0 if ctypes.get_last_error() == 5 else None  # access denied: it lives, its start is unread
    try:
        if win.exit_code(handle) is not None:
            return None
        read = win.times(handle)
        return read[0] / 1e7 - 11644473600 if read else 0.0
    finally:
        win.close(handle)


def process_gone(pid, stamp):
    """True when the process that wrote `pid` at `stamp` (epoch seconds) has ended, its pid reused or not."""
    started = process_started(pid)
    return started is None or (stamp > 0 and started > stamp + START_SLACK_S)


def process_line():
    """This process as `<UTC stamp> [winpid=N ]pid=N`: the identity a wait registers and an inventory names."""
    pid = os.getpid()
    return "%s %spid=%d" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "winpid=%d " % pid if os.name == "nt" else "", pid)


def line_pid(line):
    """The pid a `process_line` names on this OS, or None."""
    found = re.search(r"\b%s=(\d+)" % ("winpid" if os.name == "nt" else "pid"), str(line or ""))
    return int(found.group(1)) if found else None


def line_gone(line):
    """`process_gone` for a `process_line`; None when the line names no process."""
    pid = line_pid(line)
    return None if pid is None else process_gone(pid, epoch(str(line).split()[0]))


# ------------------------------------------------------------------ the index
class Book:
    """One session's index, read whole: the lines still open, each run by its record, and what the session was told."""

    def __init__(self, rows=()):
        self.lines, self.told, self.stopped = [], set(), set()
        still = {}  # id -> its line: a resumed Workflow keeps its id, so its later line replaces the earlier one
        for row in rows:
            if row.get("open"):
                self.lines.append(row)
                still[row.get("id")] = row
            self.told.update(row.get("told") or ())
            for ident in row.get("closed") or ():
                still.pop(ident, None)
            if row.get("stopped"):
                self.stopped.add(row["stopped"])
        self.open = list(still.values())
        self.runs = {norm(line["record"]): line for line in self.lines if line["open"] == "run"}


def index_path(session):
    return os.path.join(_hook_state.state_dir(), "%s.jobs.jsonl" % session)


_BOOKS = {}  # index path -> (size, Book): the file only grows, so its size says whether it changed


def book(session):
    if not session:
        return Book()
    path = index_path(session)
    try:
        size = os.path.getsize(path)
    except OSError:
        return Book()
    if _BOOKS.get(path, (None,))[0] != size:
        _BOOKS[path] = size, Book(json_rows(path))
    return _BOOKS[path][1]


def _append(path, rows):
    # The leading newline ends a line a crash left half written, so it costs only itself.
    # bare-append: every caller holds the index's lock.
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n" + "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def append(session, *rows):
    """Add lines to the session's index. Raises when it cannot: a paid job no reader can find must not start. A
    session's first line sweeps the indexes no session wrote to for KEEP_DAYS."""
    path = index_path(session)
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        for old, stat in _hook_state.stat_present(glob.glob(os.path.join(glob.escape(os.path.dirname(path)), "*.jobs.jsonl"))):
            if time.time() - stat.st_mtime > KEEP_DAYS * DAY:
                os.unlink(old)
    with _file_lock.locked(path + ".lock", 30):
        _append(path, rows)


def tell(session, keys):
    """The keys among `keys` this session had not been told, now recorded as told. One locked read and write, so of two
    waits that see one event only one wakes the session for it."""
    if not session:
        return set()
    path = index_path(session)
    with _file_lock.locked(path + ".lock", 30):
        told = Book(json_rows(path)).told
        fresh = [key for key in dict.fromkeys(keys) if key not in told]
        if fresh:
            _append(path, [{"told": fresh}])
    return set(fresh)


def opened(session, what, ident, **facts):
    """One opened line. A job inside a tree that tracks its own launches (`SIDECAR_DISPATCH_OWNER`) is that owner's."""
    if session and not os.environ.get("SIDECAR_DISPATCH_OWNER"):
        append(session, {"open": what, "id": ident, "at": time.time(),
                         **{name: value for name, value in facts.items() if value not in (None, "")}})


def launch_key(line):
    """The told key of one launch line shown to the owner."""
    return "launched:%s" % line


def unshown(session):
    """The open sidecar launches no hook has shown the owner yet. A taken-over job was its first session's news."""
    pages = book(session)
    fanouts = {line["id"] for line in pages.lines if line["open"] == "fanout"}
    return [line["id"] for line in pages.open if line["open"] in ("fanout", "run") and not line.get("adopted")
            and line.get("fanout") not in fanouts and launch_key(line["id"]) not in pages.told]


def open_run(session, launch, record, brief=None, **facts):
    """The line of a launch that passed its gates. A run with no record answers its caller alone and gets none."""
    if record:
        opened(session, "run", run_id(launch, record), launch=launch, record=os.path.abspath(record),
               fanout=os.environ.get("SIDECAR_FANOUT_ID"), brief=os.path.abspath(brief) if brief else None, **facts)


# ------------------------------------------------------------------ one job's journal
def run_id(launch, record):
    """One attempt of one launch: a fan-out keeps a job's launch id when it moves the job to a new record."""
    found = re.search(r"\.attempt(\d+)\.record\.json$", str(record))
    return "%s#%s" % (launch, found.group(1) if found else 1)


class Run:
    """The latest launch on one record, from its journal. `state` is None (no launch wrote here yet), `running`,
    `waiting` (for memory or a plan's window), `ended` or `died`. `child` is True once it started a child, so a
    `running` run without it is still at its checks; `ran` is False on an end that called no model."""

    def __init__(self, record):
        self.record = str(record)
        self._read()
        if self._gone():
            self._read()  # a launcher writes its end and then exits, so a gone process may have ended since
            if self._gone():
                self.state = "died"

    def _read(self):
        self._clear()
        for row in json_rows(self.record + ".journal.jsonl"):
            self._step(row)

    def _gone(self):
        return self.state in ("running", "waiting") and process_gone(self.pid, self.stamp)

    def _clear(self):
        self.state = self.launch = self.label = self.pid = self.stamp = self.began = None
        self.code = self.reason = self.waiting = self.stalled = self.usage = self.ended = None
        self.limit_until = self.traffic = None
        self.ran, self.child, self.stall_after = True, False, 0

    def _step(self, row):
        event = row.get("event")
        if event == "started":
            waited, began = self.state == "waiting", self.began
            self._clear()
            self.state, self.launch, self.label = "running", row.get("launchId"), row.get("label")
            self.pid = int(row.get("winpid" if os.name == "nt" else "pid") or row.get("pid") or 0)
            self.stamp = epoch(row.get("ts"))
            self.began = began if waited else self.stamp  # a job's age counts its wait for room
        elif event == "child-started":
            self.child, self.stall_after = True, row.get("stall") or 0
        elif event == "ended":
            self.state, self.code, self.ended = "ended", str(row.get("code", "")), epoch(row.get("ts"))
            self.reason, self.ran = row.get("reason"), row.get("ran", True)
            self.limit_until = row.get("limitUntil")
        elif event in ("waiting-memory", "waiting-quota"):
            self.state, self.waiting = "waiting", row
        elif event in ("stalled", "resumed"):
            self.stalled = row if event == "stalled" else None
        elif event == "usage-limit":
            self.usage = row
        elif event == "upstream":
            self.traffic = row.get("traffic")


def ended_code(record):
    """The exit code a launch recorded as text, or None while none is recorded. A native Workflow seat's record holds
    its own (`review_panel.land_native_seats` writes it once the run delivered)."""
    ends = [row for row in json_rows(str(record) + ".journal.jsonl") if row.get("event") in ("started", "ended")]
    if ends:
        return str(ends[-1].get("code", "")) if ends[-1]["event"] == "ended" else None
    row = read_json(record) or {}
    code = row.get("exitCode") if row.get("native") is True else None
    return str(code) if isinstance(code, int) and not isinstance(code, bool) else None


def waiting_text(record):
    """What a launch waits for, None when it waits for nothing: `waiting-quota: <reading>`, else the memory reading."""
    row = Run(record).waiting or {}
    message = str(row.get("message") or "") or None
    return "waiting-quota: %s" % message if message and row["event"] == "waiting-quota" else message


# ------------------------------------------------------------------ jobs
class Job:
    """One job a launcher runs: what was asked, and what it is doing now.

    `state`: `queued` (its fan-out has not started it), `waiting` (for room, or for what its fan-out holds it for),
    `running` (also an attempt that ended while its fan-out may still start the job again: `ended` is set), `ended`
    (with `code`), `died`, `unstarted` (its fan-out refused it, with `reason`, or will not or cannot start it) or `lost`
    (its files were deleted)."""
    kind = "process"
    limit_until = None  # set on a launch its plan's usage limit refused: when that limit lifts
    traffic = None  # the folder its proxy captures traffic under, one subfolder per session

    def __init__(self, line, row, run_line, stopped, driver=None, after_seats=False):
        self.line = line["id"]  # the index line that opened it
        self.record, self.label = row["recordPath"], row.get("label")
        run = Run(self.record)
        launch = run.launch or row.get("launchId")
        self.id = run_id(launch, self.record) if launch else self.record
        self.label = self.label or run.label or os.path.basename(self.record).replace(".record.json", "")
        for name in ("model", "effort", "plan"):  # the run knows the row it was placed on last
            setattr(self, name, run_line.get(name) or row.get(name))
        self.writer = bool(run_line.get("writer"))
        self.detached = line.get("detached", True)  # False: a caller waited for it and read its end
        self.brief, self.workdir = run_line.get("brief") or row.get("brief"), row.get("workdir")
        self.folder = os.path.dirname(os.path.abspath(self.record))
        self.fanout, self.group = "inventory" in line, row.get("wakeWith") or ALONE
        self.stopped = launch in stopped
        self.state, self.code, self.reason, self.ran, self.ended = run.state, run.code, run.reason, run.ran, run.ended
        self.waiting, self.stalled, self.usage = run.waiting, run.stalled, run.usage
        self.limit_until, self.traffic = run.limit_until, run.traffic
        driver_gone = line_gone(driver) if driver else None
        may_start = driver_gone is False and not row.get("final") and not row.get("refused")
        hold = row.get("hold") if may_start else None
        self.began = run.began or line.get("at")
        if self.state is None and row.get("refused"):  # its fan-out decided it will not run
            self.state, self.reason, self.ran = "unstarted", row["refused"], False
        elif self.state is None:
            overdue = not driver and time.time() - (self.began or 0) > HANDOFF_SECONDS
            self.state = ("lost" if overdue or not os.path.isdir(self.folder) else
                          "unstarted" if driver_gone or row.get("final") else "queued")
        if hold and self.state in ("queued", "ended"):
            self.state, self.stalled = "waiting", None
            self.waiting = {"event": "waiting-quota", "message": hold}
        elif may_start and self.state == "ended":  # a launcher that died is never started again
            self.state, self.stalled = "running", None
        # A fan-out that runs a stage after its seats (a review's check and fold) still holds their ends.
        self.held = bool(after_seats and driver_gone is False)

    @property
    def live(self):
        return self.state in ("queued", "waiting", "running")

    @property
    def failed(self):
        return not self.live and not (self.state == "ended" and self.code == "0")

    @property
    def stream(self):
        """The run's own stream: `<record>.stream`, else the `<label>.stream` a fan-out's attempts share."""
        return stream_of(self.record)


def stream_of(record):
    base = re.sub(r"(\.attempt\d+)?\.record\.json$", "", str(record))
    return next((path for path in (str(record) + ".stream", base + ".stream") if os.path.isfile(path)), None)


def load_inventory(path):
    """A fan-out's inventory: its process, its jobs and the record each is on. None when `path` is no fan-out's."""
    doc = read_json(path)
    rows = (doc or {}).get("jobs")
    return doc if (doc or {}).get("fanoutProcess") and isinstance(rows, list) and all(
        isinstance(row, dict) and row.get("label") and row.get("recordPath") for row in rows) else None


def inventories(folder):
    """The inventory files under `folder`, oldest first."""
    return _hook_state.by_mtime(glob.glob(os.path.join(glob.escape(str(folder)), "fanout-*.inventory.json")))


def fanout_jobs(line, pages):
    """The jobs of one fan-out, each on its latest attempt."""
    doc = load_inventory(line["inventory"])
    if doc is None:
        folder = os.path.dirname(line["inventory"])
        return [Job(line, {"label": label, "recordPath": os.path.join(folder, "%s.record.json" % label)}, {},
                    pages.stopped) for label in line.get("labels") or []]
    return [Job(line, row, pages.runs.get(norm(row["recordPath"])) or {}, pages.stopped, doc["fanoutProcess"],
                bool(doc.get("afterSeats"))) for row in doc["jobs"]]


class Workflow:
    """One Workflow run, from the client's files: `<session>/subagents/workflows/<id>/` from its start, and
    `<session>/workflows/<id>.json` once it ends."""
    kind = "workflow"

    def __init__(self, line):
        self.id = self.line = line["id"]
        self.dir, self.name, self.task = str(line.get("dir")), line.get("name") or "Workflow", line.get("task")
        self.asked, self.at = line.get("asked") or [], float(line.get("at") or time.time())
        self.efforts = line.get("efforts") or {}
        self.host = read_json(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(self.dir))), "workflows",
                                           "%s.json" % self.id)) or {}
        import model_registry
        self.live = (self.host.get("status") not in model_registry.WORKFLOW_TERMINAL_STATES
                     and time.time() - max(self.at, self._written()) < DAY)

    def _written(self):
        stamps = [stat.st_mtime for _, stat in _hook_state.stat_present(
            [os.path.join(self.dir, "journal.jsonl"), *glob.glob(os.path.join(glob.escape(self.dir), "agent-*.jsonl"))])]
        return max(stamps, default=0)

    def transcript(self, agent):
        return os.path.join(self.dir, "agent-%s.jsonl" % agent)

    def agents(self):
        """[(agent id, label, True once it returned)] in start order, each job on its latest attempt: a retry is a new
        agent under the job's own `key`."""
        latest, done = {}, set()
        for row in json_rows(os.path.join(self.dir, "journal.jsonl")):
            key = row.get("key") or row.get("agentId")
            if row.get("type") == "started" and row.get("agentId"):
                latest[key] = row
                done.discard(key)
            elif row.get("type") in ("result", "failed"):
                done.add(key)
        out = []
        for key, row in latest.items():
            agent = row["agentId"]
            label = row.get("label") or (read_json(os.path.join(self.dir, "agent-%s.meta.json" % agent)) or {}).get("description")
            out.append((agent, str(label or agent), key in done))
        return out

    def folder(self):
        """The `spillDir` its result or its args name: the folder its jobs wrote into; None when neither names one."""
        for source in (self.host.get("result"), self.host.get("args")):
            if isinstance(source, str):
                try:
                    source = json.loads(source)
                except ValueError:
                    continue
            value = source.get("spillDir") if isinstance(source, dict) else None
            if isinstance(value, str) and value.strip():
                return value
        return None


class Native:
    """Jobs a fan-out left to a Workflow call. `labels` are those no later launch took."""
    kind = "native"

    def __init__(self, line, lines):
        self.id = self.line = line["id"]
        self.file, self.at = line["file"], float(line.get("at") or time.time())
        taken = set()
        for later in lines:
            if (later.get("at") or 0) < self.at or later is line:
                continue
            if later["open"] == "workflow":
                if later.get("file") and norm(later["file"]) == norm(self.file):
                    taken.update(line["labels"])
                taken.update(job.get("label") for job in later.get("asked") or [])
            taken.update(later.get("labels") or [later.get("label")])
        self.labels = [label for label in line["labels"] if label not in taken]
        self.lapsed = time.time() - self.at >= HANDOFF_SECONDS


def jobs(session, closed=False):
    """Every job of the session's open index lines, in launch order (`closed` adds the closed ones)."""
    pages, out = book(session), []
    fanouts = {line["id"] for line in pages.lines if line["open"] == "fanout"}
    for line in pages.lines if closed else pages.open:
        if line["open"] == "fanout":
            out += fanout_jobs(line, pages)
        elif line["open"] == "run" and line.get("fanout") not in fanouts:
            out.append(Job(line, {"recordPath": line["record"], "label": line.get("label")}, line, pages.stopped))
        elif line["open"] == "workflow":
            out.append(Workflow(line))
        elif line["open"] == "native":
            out.append(Native(line, pages.lines))
    return out


def live_inventories(folder):
    """[(path, document)] of the fan-outs under `folder` that still run or have a job that does, else of its newest
    one, so a wait that starts after the last end still reports it."""
    found = [(path, doc) for path, doc in ((path, load_inventory(path)) for path in inventories(folder)) if doc]
    live = [(path, doc) for path, doc in found
            if line_gone(doc["fanoutProcess"]) is False or any(job.live for job in inventory_jobs(path, doc))]
    return live or found[-1:]


def inventory_jobs(path, doc, session=None):
    """The jobs of one inventory, for a caller that holds its path and not the session's index line."""
    return fanout_jobs({"id": doc["fanoutId"], "inventory": path, "at": epoch(doc.get("writtenAt")),
                        "labels": [job["label"] for job in doc["jobs"]]}, book(session))


def indexed_runs():
    """(session, run line, Run) for every job any session's index names, one line per record. A plan's quota, a prompt
    and a process are the machine's, so their readers ask across sessions."""
    for path in glob.glob(os.path.join(glob.escape(_hook_state.state_dir()), "*.jobs.jsonl")):
        session = os.path.basename(path)[:-len(".jobs.jsonl")]
        for line in Book(json_rows(path)).runs.values():
            yield session, line, Run(line["record"])


def running():
    """[(run line, Run)] of the jobs under way or waiting to start, one per record (a taken-over job is in two
    indexes)."""
    return list({norm(line["record"]): (line, run) for _session, line, run in indexed_runs()
                 if run.state in ("running", "waiting")}.values())


def duplicates(prompt=None, resume=None, label=None, record=None, launch=None, fanout=None):
    """[(run line, Run, what)] of the running jobs that already run `prompt` as this job (its `label` or its `record`;
    with neither the prompt alone is the key, so jobs sharing a brief under their own label and record, an A/B's arms,
    are no duplicates) or resume session `resume`. Never launch `launch`, nor a job of fan-out `fanout`, whose siblings
    share a brief by design."""
    hits = []
    for line, run in running():
        if (launch and run.launch == launch) or (fanout and line.get("fanout") == fanout):
            continue
        same_job = (not (label or record) or bool(label and line.get("label") == label)
                    or bool(record and norm(line["record"]) == norm(record)))
        if prompt and same_job and line.get("brief") and norm(line["brief"]) == norm(prompt):
            hits.append((line, run, "runs prompt %s" % line["brief"]))
        elif resume and line.get("resume") == resume:
            hits.append((line, run, "resumes session %s" % resume))
    return hits


def launches(session):
    """{record path: its latest index line} for every run this session started, for the ratings."""
    return {os.path.abspath(line["record"]): line for line in book(session).lines
            if line["open"] == "run" and not line.get("adopted")}


def heard(session, record):
    """The session read this record's end itself (it took the work, waited on the file, or its launch call printed the
    refusal), so nothing tells it again. A usage-limit end its fan-out may still answer is not yet the job's."""
    keys = [end_key(job) for job in jobs(session) if job.kind == "process" and norm(job.record) == norm(record)
            and (not job.live or ended_code(record) not in (None, USAGE_LIMIT_CODE))]
    if keys:
        tell(session, keys)


def adopt(source, target, host_gone):
    """Copy the running jobs of session `source` into `target`'s index and close them in `source`'s. Returns the jobs.
    Only from a session no live host serves (`host_gone(source)`): a live one still gets its own wakes. A fan-out moves
    whole while a job of it, or the stage after its seats, still runs. Any other job that ended is not news to carry
    over: the digest reports its result."""
    if not source or not target or source == target:
        return []
    found = [job for job in jobs(source) if job.kind == "process"]
    running = [job for job in found if job.live or job.held]
    moving = {job.line for job in running}
    if not moving or not host_gone(source):
        return []
    pages = book(source)
    keep = {norm(job.record) for job in found if job.line in moving}
    lines = [dict(line, adopted=line.get("adopted") or source) for line in pages.lines
             if line["id"] in moving or (line["open"] == "run" and norm(line["record"]) in keep)]
    append(target, *lines, {"told": sorted(pages.told | {end_key(job) for job in found if job.line not in moving})},
           *[{"stopped": launch} for launch in sorted(pages.stopped)])
    append(source, {"closed": sorted(moving)})
    return running


def end_key(job):
    """The one name of a job's end, whoever finds it first."""
    return "end:%s" % job.id


# ------------------------------------------------------------------ what a job's transcript shows
_COMPACTIONS = {}


def compaction(path):
    """{'count', 'minutes', 'reread', 'saved'} of one transcript or stream.

    'minutes' is the compactions' summed time, None when no boundary carries one. 'reread' names a file read before the
    previous compaction and read again after it, when the stretch the last compaction closed read nothing new: the
    agent lost its subject, fetched it again and gained no ground. 'saved' says that stretch wrote a file, so what it
    found was kept. Read again only when the file changed."""
    out = {"count": 0, "minutes": None, "reread": None, "saved": False}
    try:
        stat = os.stat(path)
    except (OSError, TypeError):
        return out
    stamp = (stat.st_size, stat.st_mtime_ns)
    if _COMPACTIONS.get(path, (None,))[0] == stamp:
        return _COMPACTIONS[path][1]
    earlier, stretch, again, wrote, spent = set(), set(), None, False, None
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                if b"compact_boundary" not in raw and b'"tool_use"' not in raw:
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("subtype") == "compact_boundary":
                    meta = row.get("compactMetadata") or row.get("compact_metadata") or {}
                    ms = meta.get("durationMs", meta.get("duration_ms"))
                    spent = (spent or 0) + ms if isinstance(ms, (int, float)) else spent
                    out.update(count=out["count"] + 1, reread=again if stretch <= earlier else None, saved=wrote)
                    earlier |= stretch
                    stretch, again, wrote = set(), None, False
                elif row.get("type") == "assistant":
                    content = (row.get("message") or {}).get("content")
                    for block in content if isinstance(content, list) else ():
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        path_read = (block.get("input") or {}).get("file_path") if block.get("name") == "Read" else None
                        if path_read:
                            key = os.path.normcase(str(path_read).replace("\\", "/"))
                            again = again or (os.path.basename(key) if key in earlier else None)
                            stretch.add(key)
                        wrote = wrote or block.get("name") in WRITE_TOOLS
    except OSError:
        return out
    out["minutes"] = None if spent is None else spent / 60000.0
    _COMPACTIONS[path] = stamp, out
    return out


def child_transcript(stream, plan):
    """A child's own transcript, under its plan's login, named by its stream's `init` row; None when there is none. A
    proxied child's stream reports no usage, while its transcript holds the real counts."""
    import model_registry
    with open(stream, encoding="utf-8", errors="replace") as fh:
        for _ in range(200):  # the hook rows a child's stream opens with come before `init`
            line = fh.readline()
            if not line:
                return None
            if '"init"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            sid, cwd = (row.get("session_id"), row.get("cwd")) if row.get("subtype") == "init" else (None, None)
            if isinstance(sid, str) and isinstance(cwd, str) and os.path.basename(sid) == sid:
                path = os.path.join(str(model_registry.transport_projects_root(plan)),
                                    re.sub(r"[^A-Za-z0-9]", "-", cwd), sid + ".jsonl")
                return path if os.path.isfile(path) else None
    return None


def gauge(path):
    """(prompt tokens of the latest request or None, compactions) of one transcript or stream."""
    import agent_progress
    progress = agent_progress.read(path)
    return progress.contexts[-1][1] if progress and progress.contexts else None, compaction(path)["count"]


def job_gauge(job):
    """`gauge` of a process job: its child's own transcript when that holds counts, else its stream."""
    stream = job.stream
    if not stream:
        return None, 0
    transcript = child_transcript(stream, job.plan) if job.plan else None
    tokens, compactions = gauge(transcript) if transcript else (None, 0)
    return (tokens, compactions) if tokens is not None else gauge(stream)


def upstream_age(job):
    """Seconds since the proxy last wrote traffic for this run's session; None when unknown. The stream names the
    session; one last written before the run began still holds an earlier attempt's."""
    stream, root = job.stream, job.traffic
    try:
        if not root or not stream or os.path.getmtime(stream) < (job.began or 0):
            return None
        with open(stream, "rb") as fh:
            fh.seek(max(0, os.path.getsize(stream) - 65536))
            named = re.findall(rb'"session_id"\s*:\s*"([^"]+)"', fh.read())
    except OSError:
        return None
    if not named:
        return None
    base = os.path.join(root, named[-1].decode("utf-8", "replace"))
    try:
        newest = os.path.join(base, max(os.listdir(base)))
    except (OSError, ValueError):
        return None
    stamps = [stat.st_mtime for _, stat in _hook_state.stat_present(
        os.path.join(folder, name) for folder, _, names in os.walk(newest) for name in names)]
    return time.time() - max(stamps) if stamps else None
