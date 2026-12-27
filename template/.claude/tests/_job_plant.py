"""A planted session with jobs in any state, for the proofs of the code that reads job state.

The files are written by the code that writes them in use: a job's journal by `job_runner.Files`, its index line by
`job_state.open_run`, an inventory row by `sidecar_fanout._inventory_job`. A live process is this proof's own, read as begun
long ago so that a start planted in the past names it; a gone one is a pid no process has.

    with JobPlant() as plant:
        plant.fanout({"label": "a"}, {"label": "b", "group": "g"})
        plant.end("a", 0)
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest.mock
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for folder in ("hooks", "tools"):
    sys.path.insert(0, os.path.join(ROOT, folder))
import _hook_state  # noqa: E402
import job_runner  # noqa: E402
import job_state  # noqa: E402
import sidecar_fanout  # noqa: E402
from _transport_fixture import planted_workstation_profile  # noqa: E402

SID = "00000000-0000-4000-8000-00000000c0de"
GONE_PID = 99999999
AMBIENT = ("SIDECAR_DISPATCH_OWNER", "SIDECAR_FANOUT_ID", "SIDECAR_LAUNCH_ID", "SIDECAR_LEDGER_PATH", "CLAUDE_PROJECTS_ROOT")


def stamp(ago=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))


def process(alive=True):
    """A process line that reads as live, or as gone."""
    return job_state.process_line().replace("pid=%d" % os.getpid(), "pid=%d" % (os.getpid() if alive else GONE_PID))


class JobPlant:
    def __init__(self, session=SID):
        self.session, self.root = session, tempfile.mkdtemp(prefix="job_plant_")
        self.out, self.launches, self.inventory, self.written = os.path.join(self.root, "out"), {}, None, 0

    def __enter__(self):
        os.makedirs(self.out)
        env = {name: value for name, value in os.environ.items() if name not in AMBIENT}
        env.update(HARNESS_HOOK_STATE_DIR=os.path.join(self.root, "state"), CLAUDE_CODE_SESSION_ID=self.session,
                   SIDECAR_EXHAUSTED_DIR=os.path.join(self.root, "exhausted"), CLAUDE_CONFIG_DIR=os.path.join(self.root, "login"),
                   WORKSTATION_PROFILE_PATH=planted_workstation_profile())
        self._env = unittest.mock.patch.dict(os.environ, env, clear=True)
        self._env.start()
        real = job_state.process_started
        self._began = unittest.mock.patch.object(job_state, "process_started",
                                                 lambda pid: 1.0 if pid == os.getpid() else real(pid))
        self._began.start()
        os.makedirs(_hook_state.state_dir())
        return self

    def __exit__(self, *_):
        self._began.stop()
        self._env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    # -------------------------------------------------------------- what the writers write
    def record(self, label, attempt=1):
        name = "%s.record.json" if attempt == 1 else "%%s.attempt%d.record.json" % attempt
        return os.path.join(self.out, name % label)

    def files(self, label, attempt=1):
        job = SimpleNamespace(record=self.record(label, attempt), label=label, launch_id=self.launches.get(label, "L-" + label),
                              parent_session=self.session, detach=True, claimed=True)
        return job_runner.Files(job)

    def journal(self, label, event, ago=0, attempt=1, **fields):
        with unittest.mock.patch.object(job_runner, "utc_now", lambda: stamp(ago)):
            self.files(label, attempt).journal(event, **fields)

    def start(self, label, ago=60, alive=True, attempt=1):
        with unittest.mock.patch.object(job_runner, "utc_now", lambda: stamp(ago)):
            self.files(label, attempt).started(os.getpid() if alive else GONE_PID)

    def end(self, label, code=0, ago=10, attempt=1, final=True, **fields):
        """The runner's end; `final` adds what its fan-out writes next when it will not start the job again."""
        self.journal(label, "ended", ago=ago, attempt=attempt, code=code, **{"ran": True, **fields})
        if final:
            self.row(label, final=True)

    def row(self, label, **fields):
        """Change `label`'s row in the planted inventory as its fan-out does; a None value drops the key."""
        doc = job_state.load_inventory(self.inventory) if self.inventory else None
        rows = [row for row in (doc or {}).get("jobs", ()) if row["label"] == label]
        if not rows:
            return
        for row in rows:
            row.update(fields)
            for name in [name for name, value in fields.items() if value is None]:
                del row[name]
        kept = os.stat(self.inventory).st_mtime
        sidecar_fanout.save_fanout_inventory(self.inventory, doc)
        os.utime(self.inventory, (kept, kept))

    def next_attempt(self, label, attempt):
        """The fan-out moves `label` onto a new record, as a continuation does."""
        self.row(label, recordPath=self.record(label, attempt), hold=None)

    def direct(self, label, detached=True, ago=60, **facts):
        """The index line of a launch from the session itself. `ago` dates it."""
        with unittest.mock.patch.object(job_state.time, "time", lambda now=time.time() - ago: now):
            job_state.open_run(self.session, "L-" + label, self.record(label), label=label, detached=detached, **facts)

    def fanout(self, *jobs, ident="F1", alive=True, after_seats=False, index=True, detached=True):
        """One fan-out's inventory, and its index line. A job is {label, group, launch, attempt, brief, workdir, refused}."""
        rows = []
        for job in jobs:
            label = job["label"]
            self.launches[label] = job.get("launch") or "L-" + label
            argv = ["bash", ".claude/scripts/anthropic_sidecar.sh", "-m", job.get("model", "model-one"), "-l", label]
            for flag, key in (("-f", "brief"), ("-d", "workdir")):
                argv += [flag, job[key]] if job.get(key) else []
            rows.append(dict(sidecar_fanout._inventory_job(label, argv, self.launches[label],
                                                           self.record(label, job.get("attempt", 1)), job.get("group", "call")),
                             plan=job.get("plan", "anthropic"), **({"refused": job["refused"]} if "refused" in job else {})))
        self.inventory = os.path.join(self.out, "fanout-%s.inventory.json" % ident)
        with open(self.inventory, "w", encoding="utf-8") as fh:
            json.dump({"schemaVersion": 1, "fanoutId": ident, "parentSessionId": self.session, "fanoutProcess": process(alive),
                       "afterSeats": after_seats, "writtenAt": stamp(60), "jobs": rows}, fh)
        self.written += 1  # two files written back to back can carry one time on Windows
        os.utime(self.inventory, (time.time() - 1000 + self.written,) * 2)
        if index:
            job_state.opened(self.session, "fanout", ident, inventory=self.inventory, labels=[job["label"] for job in jobs],
                             detached=detached)
        return self.inventory

    def stream(self, label, rows=(), quiet=0):
        """The job's stream, last written `quiet` seconds ago."""
        path = os.path.join(self.out, label + ".stream")
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(row) + "\n" for row in rows)
        os.utime(path, (time.time() - quiet,) * 2)
        return path

    def workflow(self, ident="wf_1", ago=60, asked=(), agents=(), status=None, file=None, **host):
        """A Workflow run. An agent is (id, label, done, transcript rows); `status` writes the host record of its end."""
        folder = os.path.join(self.root, "project", self.session)
        run = os.path.join(folder, "subagents", "workflows", ident)
        os.makedirs(run, exist_ok=True)
        with open(os.path.join(run, "journal.jsonl"), "w", encoding="utf-8") as fh:
            for agent, label, done, rows in agents:
                fh.write(json.dumps({"type": "started", "agentId": agent, "key": "k-" + agent, "label": label}) + "\n")
                fh.write(json.dumps({"type": "result", "agentId": agent, "key": "k-" + agent}) + "\n" if done else "")
                with open(os.path.join(run, "agent-%s.jsonl" % agent), "w", encoding="utf-8") as own:
                    own.writelines(json.dumps(row) + "\n" for row in rows)
        if status:
            os.makedirs(os.path.join(folder, "workflows"), exist_ok=True)
            with open(os.path.join(folder, "workflows", ident + ".json"), "w", encoding="utf-8") as fh:
                json.dump({"runId": ident, "status": status, **host}, fh)
        with unittest.mock.patch.object(job_state.time, "time", lambda now=time.time() - ago: now):
            job_state.opened(self.session, "workflow", ident, dir=run, name="probe", task="t-" + ident,
                             asked=[dict(job) for job in asked], file=file)
        return run

    # -------------------------------------------------------------- what the readers say
    def jobs(self, closed=False):
        return job_state.jobs(self.session, closed)

    def job(self, label):
        return next(job for job in self.jobs(True) if job.kind == "process" and job.label == label)

    def state(self):
        return _hook_state.read_json_salvage(_hook_state.state_path(self.session)) or {}

    def wait_line(self, session=False, labels=(), alive=True):
        """Register a wait of another process in this session's hook state."""
        row = {"process": process(alive), **({"session": True} if session else {
            "waits": {"dir": self.out, "labels": list(labels)}})}
        _hook_state.update_json_locked(_hook_state.state_path(self.session),
                                       lambda state: state.setdefault("sidecar_watchers", []).append(row))
