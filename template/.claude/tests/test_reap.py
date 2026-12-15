#!/usr/bin/env python3
"""Proof for tools/reap.py — the sanctioned stop for a process this session owns.

The reaper decides on observed facts only: it kills a process no other session owns (no --reason needed, --why
only a ledger note), verifies a --reason class when one is named, and refuses a peer's process, a session host,
shared infra anywhere in the tree, and a kill it cannot record. Whether the owner ordered the stop is the
auto-mode classifier's to judge, so no case here reads a stop verb, a keep word, a name or a transcript.

The process table and the kill are planted, except where the OS read is the subject (13c, 14, 20). Those decide
only on processes this proof starts, so other work on the machine changes no verdict.
Nothing here stops a process it did not start.
Run: python3 .claude/tests/test_reap.py
"""
import atexit, io, json, os, re, shutil, subprocess, sys, tempfile, time, types
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
import reap  # noqa: E402
import model_registry  # noqa: E402
import _platform_skip  # noqa: E402

SCRATCH = tempfile.mkdtemp(prefix="reap_scratch_")
atexit.register(shutil.rmtree, SCRATCH, True)
# A kill now writes the session's hook state: keep every case's writes out of the real routing state.
HOOK_STATE = tempfile.mkdtemp(prefix="reap_state_", dir=SCRATCH)
os.environ["HARNESS_HOOK_STATE_DIR"] = HOOK_STATE

# The unplanted reader, kept because run() below replaces it for the decision cases.
REAL_PROCESS_TABLE = reap.process_table
REAL_ENVIRON_OF = reap.environ_of
REAL_SESSION_REGISTRY_DIRS = reap.session_registry_dirs
REAL_PS_TEXT = reap.ps_text
REAL_TASKKILL = reap.taskkill

SID = "9ecb32b6-e8a8-45d1-9f2e-8331d8d0c9f3"
SESSION_PID = 43144

def owner_row(text, sidechain=False):
    return {"type": "user", "sessionId": SID, "isSidechain": sidechain,
            "message": {"role": "user", "content": text}}




def plant_transcript(rows):
    """A projects root holding this session's transcript; rows=None plants no transcript at all."""
    root = Path(tempfile.mkdtemp(prefix="reap_projects_", dir=SCRATCH))
    if rows is not None:
        proj = root / "C--x-{{PROJECT_NAME}}"
        proj.mkdir()
        with open(proj / (SID + ".jsonl"), "w", encoding="utf-8", newline="\n") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
    return root


def last_ledger_row():
    """The ledger's newest row, or {} when the run wrote none."""
    try:
        return json.loads(open(reap.LEDGER, encoding="utf-8").read().splitlines()[-1])
    except (OSError, IndexError, ValueError):
        return {}


def row(pid, ppid, name, cmd, start="2026-09-15 14:00:00"):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "start": start}


def table(extra=()):
    rows = [
        row(SESSION_PID, 1, "claude.exe", r"C:\Users\x\claude.exe --session-id " + SID),
        row(100, SESSION_PID, "bash.exe", "bash -c \"bash scoring/worker.py opus-gaps\""),
        row(101, 100, "bash.exe", "bash scoring/worker.py opus-gaps"),
        row(102, 101, "bash.exe", "bash anthropic_sidecar.sh -m haiku -l daemon:ARM-T3-OPUS-r1"),
        row(103, 102, "claude.exe", r"C:\Users\x\claude.exe -p \"Call Workflow(score_cell.js)\""),
        # the twin: same work, still alive, not a target
        row(200, SESSION_PID, "bash.exe", "bash scoring/worker.py opus-gaps"),
        # a peer session and its child
        row(900, 1, "claude.exe", r"C:\Users\x\claude.exe --session-id 11111111-2222-3333-4444-555555555555"),
        row(901, 900, "bash.exe", "bash scoring/worker.py opus-gaps"),
        # shared infra
        row(950, SESSION_PID, "node.exe", "node semantic-search-mcp.js"),
    ]
    rows.extend(extra)
    return {r["pid"]: r for r in rows}


PEER_SID = "11111111-2222-3333-4444-555555555555"
SEAT_TAG = b"SIDECAR_SEAT_LAUNCH_ID=planted-seat\0"


def plant_host(pid, session):
    """A client registry row `<pid>.json`, cut from a captured live interactive row and trimmed."""
    return {"pid": pid, "sessionId": session, "startedAt": 1795302573945, "procStart": "134397761731500993",
            "version": "2.1.330", "kind": "interactive", "entrypoint": "cli", "pidDomain": "win32:planted"}


def plant_registry(sessions=None):
    """A session registry dir holding a `<pid>.json` row per {pid: sessionId}; empty by default."""
    root = Path(tempfile.mkdtemp(prefix="reap_sessions_", dir=SCRATCH))
    for pid, session in (sessions or {}).items():
        (root / ("%d.json" % pid)).write_text(json.dumps(plant_host(pid, session)), encoding="utf-8")
    return root


def default_environ(pid):
    """The planted environment of a pid the case gives none: a bare block, except the table's seat 103, which
    carries the seat tag a harness launcher gives every seat."""
    return b"PATH=planted\0" + (SEAT_TAG if pid == 103 else b"")


# A parsed `ps -W` view with no MSYS row: a real answer (no links). `ps=None` plants an unreadable view.
PS_HEADER = "      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"


def run(argv, tbl, env=None, ledger=None, environ=None, transcript="default", sessions=None, kill_ok=True,
        peb=None, msys=None, ps=PS_HEADER, extra_transcripts=None, real_registry=False, broken_rows=None):
    killed = []
    rows = [owner_row("carry on with the board")] if transcript == "default" else transcript
    reap.PROJECTS_ROOT = plant_transcript(rows)
    for key, sids in (extra_transcripts or {}).items():
        proj = reap.PROJECTS_ROOT / key
        proj.mkdir(exist_ok=True)
        for sid in sids:
            (proj / (sid + ".jsonl")).write_text("{}\n", encoding="utf-8")
    registry = plant_registry({SESSION_PID: SID, 900: PEER_SID, **(sessions or {})})
    for pid, text in (broken_rows or {}).items():  # an unreadable row: None plants a directory, else the raw text
        path = registry / ("%d.json" % pid)
        path.mkdir() if text is None else path.write_text(text, encoding="utf-8")
    reap.session_registry_dirs = REAL_SESSION_REGISTRY_DIRS if real_registry else (lambda: [registry])
    reap.process_table = lambda: dict(tbl)
    ok = kill_ok if callable(kill_ok) else (lambda pid: kill_ok)
    reap.taskkill = lambda pid: (killed.append(pid) or True) if ok(pid) else False
    # Nothing here may touch the OS: the environ read is planted, defaulting to "no environment
    # readable" so every case exercises the fallback proofs unless it says otherwise.
    reap.environ_of = environ or default_environ
    reap.launch_environ = peb or reap.environ_of
    reap.msys_environ = msys or (lambda pid: b"")
    reap.ps_text = lambda: ps
    reap.process_exited = lambda pid, start: False  # planted pids are not OS processes
    reap.LEDGER = Path(ledger) if ledger else Path(tempfile.mkdtemp(dir=SCRATCH)) / "reap_ledger.jsonl"
    e = {"CLAUDE_PID": str(SESSION_PID), "CLAUDE_CODE_SESSION_ID": SID}
    if env:
        e.update(env)
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            rc = reap.main(argv, env=e)
        except SystemExit as ex:
            rc = ex.code
    return rc, killed, buf.getvalue()


LEFTOVERS_PROBE = r'''
import io, json, sys
from contextlib import redirect_stdout
from pathlib import Path
tools, projects, ledger, sid, pids = sys.argv[1:6]
sys.path.insert(0, tools)
import reap
wanted = [int(p) for p in pids.split(",")]
real = reap.process_table
snapshot = real()
rows = {p: snapshot[p] for p in wanted if p in snapshot}
reap.process_table = lambda: dict(rows)
reap.ps_text = lambda: "PID PPID WINPID\n"
reap.PROJECTS_ROOT = Path(projects)
reap.LEDGER = Path(ledger)
out = io.StringIO()
with redirect_stdout(out):
    rc = reap.leftovers_main([], env={"CLAUDE_CODE_SESSION_ID": sid})
after = real()
alive = {str(p): (p in after and after[p].get("start") == rows.get(p, {}).get("start")) for p in wanted}
results = []
try:
    results = [json.loads(line).get("result") for line in Path(ledger).read_text(encoding="utf-8").splitlines()]
except (OSError, ValueError):
    pass
print(json.dumps({"rc": rc, "out": out.getvalue(), "alive": alive, "ledger": results}))
'''


def leftovers_stops_nothing():
    """Start a dead-tagged live launcher and its seat, run `reap.py leftovers` over exactly those
    two rows, and report whether both still run and the listing named both.

    Each child waits on its stdin, so it lives exactly as long as this case holds the pipe; nothing here stops one.
    The harness spawns them with `detach_options` so they get a hidden console."""
    sys.path.insert(0, str(HERE.parent / "hooks"))
    from _bounded_run import detach_options  # noqa: E402

    dead, sid, launch = ("deaddead-1111-2222-3333-444444444444", "leftproof-0001",
                         "leftproof-launch-0001")
    td = Path(tempfile.mkdtemp(prefix="reap_leftovers_", dir=SCRATCH))
    projects = td / "projects"
    (projects / "C--x-{{PROJECT_NAME}}").mkdir(parents=True)
    for name in (dead, sid):
        (projects / "C--x-{{PROJECT_NAME}}" / (name + ".jsonl")).write_text("{}\n", encoding="utf-8")
    script = td / "proof_sidecar.sh"
    # Absolute path: a launcher spawned outside Git Bash (the land runner's pwsh) has no /usr/bin on PATH.
    script.write_text("read -r _\n", encoding="utf-8", newline="\n")
    # The test session's own tags (this proof may run under a sidecar) would make it a launcher of
    # some other launch; only the two tags this case sets belong in these children.
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "SIDECAR", "REAP_"))}
    quiet = {"stdin": subprocess.PIPE, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    launcher = subprocess.Popen([reap.git_bash() or "bash", str(script)], **quiet,
                                **detach_options({**base, "CLAUDE_CODE_SESSION_ID": dead,
                                                  "SIDECAR_LAUNCH_ID": launch}))
    seat = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], **quiet,
                            **detach_options({**base, "SIDECAR_PARENT_SESSION_ID": dead,
                                              "SIDECAR_LAUNCH_ID": launch}))
    pids = (launcher.pid, seat.pid)
    probe = td / "probe.py"
    probe.write_text(LEFTOVERS_PROBE, encoding="utf-8", newline="\n")
    try:
        run = subprocess.run([sys.executable, str(probe), str(HERE.parent / "tools"), str(projects),
                              str(td / "ledger.jsonl"), sid, "%d,%d" % pids],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    finally:
        for child in (launcher, seat):
            child.stdin.close()
            child.wait()
    try:
        data = json.loads(run.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, "probe printed %r / stderr %r" % (run.stdout[-500:], run.stderr[-500:])
    both_listed = all(str(p) in data["out"] for p in pids)
    both_alive = all(data["alive"].values())
    return (both_listed and both_alive and data["rc"] == 0 and "killed" not in data["ledger"]), (
        "rc=%r listed=%r alive=%r ledger=%r\n%s" % (data["rc"], both_listed, data["alive"],
                                                    data["ledger"], data["out"][-900:]))


def main():
    n = fails = 0

    def ck(name, cond, detail=""):
        nonlocal n, fails
        n += 1
        if cond:
            print("  PASS ", name)
        else:
            fails += 1
            print("  FAIL ", name, ("\n        " + detail) if detail else "")

    def ck_win(name, cond, detail=""):
        # reap.py reads the Windows process table and compares drive-letter paths; a POSIX run has neither.
        if sys.platform == "win32":
            ck(name, cond, detail)
        else:
            _platform_skip.skip(name, "Windows drive paths")

    def ck_msys(name, cond, detail=""):
        # The subject is the MSYS edge `ps -W` records: a link the Windows parent does not show, or the refusal an
        # unreadable view forces. POSIX reads /proc and `reap._linked` marks the links known, so there is no MSYS
        # layer to link and no link view to fail here.
        if sys.platform == "win32":
            ck(name, cond, detail)
        else:
            _platform_skip.skip(name, "MSYS links are `ps -W`, a Windows reader; POSIX reads /proc and links nothing")

    # 1. the incident: our own duplicate daemon, twin alive -> whole tree goes, ledger written
    with tempfile.TemporaryDirectory() as td:
        ledger = os.path.join(td, "reap_ledger.jsonl")
        rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py opus-gaps",
                               "--why", "launched twice; 200 continues"], table(), ledger=ledger)
        # The verified tree goes member by member, deepest first, never by `taskkill /T` (reused parent pids).
        ck("own duplicate daemon with a live twin is killed with its verified tree, deepest first, 101/102/103 reported",
           rc == 0 and killed == [103, 102, 101] and "[101, 102, 103]" in out, f"rc={rc} killed={killed}\n{out}")
        lines = open(ledger, encoding="utf-8").read().splitlines() if os.path.exists(ledger) else []
        rec = json.loads(lines[-1]) if lines else {}
        ck("ledger row carries pid, reason, why, proof and the tree",
           rec.get("pid") == 101 and rec.get("reason") == "duplicate" and "200" in json.dumps(rec.get("evidence"))
           and rec.get("tree") == [101, 102, 103] and rec.get("session") == SID, json.dumps(rec)[:300])

    # 1b. a reused parent pid (v2 9091bba): the orphan's recorded parent is a newer process holding the old number,
    #     so it is no descendant, no ancestor and no MSYS child, and a stop of the newer process leaves it alone.
    fresh = row(7001, SESSION_PID, "bash.exe", "bash fresh.sh", start="2026-09-15 15:00:00")
    stranger = row(7002, 7001, "bash.exe", "bash old-orphan.sh", start="2026-09-15 13:00:00")
    reused = table([fresh, stranger])
    ck("a child that started before its recorded parent is not its descendant",
       7002 not in reap.descendants(reused, 7001) and 7001 not in reap.ancestors(reused, 7002)
       and 7002 not in reap.descendants(reused, SESSION_PID), str(reap.descendants(reused, 7001)))
    msys_reused = table([fresh, dict(stranger, msys_ppid=7001)])
    ck("a reused parent pid is no MSYS parent either", reap.parents(msys_reused, msys_reused[7002]) == [],
       str(reap.parents(msys_reused, msys_reused[7002])))
    rc, killed, out = run(["7001", "--why", "a fresh run of mine"], table([fresh, stranger]))
    ck("a reused parent pid does not stop the stranger with the target", 7002 not in killed and 7001 in killed,
       f"rc={rc} killed={killed}\n{out[-300:]}")
    seen_cmds = []
    real_run = reap.subprocess.run
    reap.subprocess.run = lambda cmd, **kw: seen_cmds.append(cmd) or types.SimpleNamespace(returncode=0, stdout="")
    try:
        ck("taskkill never walks the OS tree", REAL_TASKKILL(5) and seen_cmds == [["taskkill", "/PID", "5", "/F"]],
           str(seen_cmds))
    finally:
        reap.subprocess.run = real_run

    # 2. a peer's process: identical command line, other session -> denied, nothing killed
    rc, killed, out = run(["901", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"], table())
    ck("a peer session's identical daemon is denied (not ours)", rc == 2 and killed == [] and "NOT OWNED" in out, out[-300:])

    # 3. an orphan: parent gone, ownership proven through its dispatch record's parentSessionId
    with tempfile.TemporaryDirectory() as td:
        recp = os.path.join(td, "ARM-T5-OPUS-r1.daemon.record.json")
        json.dump({"parentSessionId": SID}, open(recp, "w", encoding="utf-8"))
        orphan = row(300, 7777, "bash.exe", f"bash anthropic_sidecar.sh -m haiku -R {recp} -l daemon:ARM-T5-OPUS-r1")
        rc, killed, out = run(["300", "--reason", "orphan", "--why", "parent daemon killed"], table([orphan]))
        ck("an orphan whose record names this session is ours: killed", rc == 0 and killed == [300], out[-300:])
        json.dump({"parentSessionId": "someone-else"}, open(recp, "w", encoding="utf-8"))
        rc, killed, out = run(["300", "--reason", "orphan", "--why", "x"], table([orphan]))
        ck("... and denied when the record names another session", rc == 2 and killed == [], out[-300:])

    # 3b. the -R path is any path the launcher was given, not one ending in ".record.json"
    #     (2026-09-18: every real dispatch used -R .../rec_arch.json, so the record proof never ran)
    with tempfile.TemporaryDirectory() as td:
        plain = os.path.join(td, "rec_arch.json")
        json.dump({"parentSessionId": SID}, open(plain, "w", encoding="utf-8"))
        ck("the -R matcher accepts a path that does not end in .record.json",
           reap.RECORD_RE.search(f"bash codex_proxy_sidecar.sh -R {plain} -l plc-arch") is not None,
           "a real launch command must yield its record path")
        orphan = row(301, 7777, "bash.exe", f"bash codex_proxy_sidecar.sh -m luna -R {plain} -l plc-arch")
        rc, killed, out = run(["301", "--reason", "orphan", "--why", "wrapper killed"], table([orphan]))
        ck("an orphan whose plainly-named record names this session is killed", rc == 0 and killed == [301], out[-300:])

    # 3c. the hung-run case (2026-09-18): the wrapper was killed by TaskStop, so no ancestor is
    #     left and the -R record is 0 bytes. The surviving proof is the target's OWN environment.
    with tempfile.TemporaryDirectory() as td:
        hung = row(7865, 7744, "bash.exe",
                   f'"C:/Program Files/Git/usr/bin/bash.exe" {td}/snap.sh -m luna -R {td}/rec_arch.json -l plc-arch')
        mine = lambda pid: (b"PATH=/usr/bin\0CLAUDE_CODE_SESSION_ID=" + SID.encode() + b"\0CLAUDE_PID=1\0")
        theirs = lambda pid: (b"CLAUDE_CODE_SESSION_ID=11111111-2222-3333-4444-555555555555\0")
        rc, killed, out = run(["7865", "--reason", "orphan", "--why", "wrapper killed by TaskStop"],
                              table([hung]), environ=mine)
        ck("a hung run whose own environment names this session is killed", rc == 0 and killed == [7865], out[-300:])
        rc, killed, out = run(["7865", "--reason", "orphan", "--why", "x"], table([hung]), environ=theirs)
        ck("... and denied when its environment names another session", rc == 2 and killed == [], out[-300:])
        rc, killed, out = run(["7865", "--reason", "orphan", "--why", "x"], table([hung]))
        ck("... and, with no environment readable and an empty record, nothing names another session: the orphan fact decides",
           rc == 0 and killed == [7865], out[-300:])
        json.dump({"parentSessionId": "11111111-2222-3333-4444-555555555555"},
                  open(os.path.join(td, "rec_arch.json"), "w", encoding="utf-8"))
        rc, killed, out = run(["7865", "--reason", "orphan", "--why", "x"], table([hung]))
        ck("... and denied when no environment is readable and its record names another session",
           rc == 2 and killed == [] and "DIFFERENT" in out, out[-300:])
        # The environ proof outranks the record one: a record naming another session cannot
        # authorize a process whose own environment says a different session launched it.
        plain = os.path.join(td, "rec_arch.json")
        json.dump({"parentSessionId": SID}, open(plain, "w", encoding="utf-8"))
        rc, killed, out = run(["7865", "--reason", "orphan", "--why", "x"], table([hung]), environ=theirs)
        ck("another session's process is denied even when a record on disk names ours",
           rc == 2 and killed == [], out[-300:])

    # 4. ours, but the justification does not hold: twin is dead / not an orphan / no artifact
    rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "555", "--key", "worker.py", "--why", "x"], table())
    ck("duplicate with a dead twin is denied (the work would not continue anywhere)", rc == 2 and killed == [], out[-300:])
    rc, killed, out = run(["101", "--reason", "orphan", "--why", "x"], table())
    ck("orphan claim on a process whose parent is alive is denied", rc == 2 and killed == [], out[-300:])
    # 4b. orphanhood is decided on both parents: an MSYS exec leaves the Windows parent gone while `ps -W` still
    #     names a live MSYS parent, and a stop on the Windows reading alone ends that parent's live work.
    ps_live = (PS_HEADER + "     5101    5100    5100      101  ?         197608 13:59:21 /usr/bin/bash\n"
                           "     5150    5101    5100      150  ?         197608 13:59:22 /usr/bin/bash\n")
    ps_dead = (PS_HEADER + "     5101    5100    5100      777  ?         197608 13:59:21 /usr/bin/bash\n"
                           "     5150    5101    5100      150  ?         197608 13:59:22 /usr/bin/bash\n")
    exec_child = lambda: [row(150, 7777, "bash.exe", "bash run_grid.snapshot.sh camp spec")]
    rc, killed, out = run(["150", "--reason", "orphan", "--why", "x"], table(exec_child()), ps=ps_live)
    ck_msys("an orphan claim on a process whose MSYS parent is alive is denied, though its Windows parent is gone",
            rc == 2 and killed == [] and "101" in out, f"rc={rc} killed={killed}\n{out[-300:]}")
    rc, killed, out = run(["150", "--reason", "orphan", "--why", "x"], table(exec_child()), ps=ps_dead)
    ck_msys("... and one whose MSYS parent is gone too is still an orphan",
            rc == 0 and killed == [150], f"rc={rc} killed={killed}\n{out[-300:]}")
    rc, killed, out = run(["101", "--reason", "superseded", "--artifact", "C:/nope/never.json", "--why", "x"], table())
    ck("superseded claim without the artifact on disk is denied", rc == 2 and killed == [], out[-300:])
    with tempfile.TemporaryDirectory() as td:
        own = os.path.join(td, "job.record.json"); open(own, "w").write("{}")
        other = os.path.join(td, "twin_result.json"); open(other, "w").write("{}")
        live = row(104, 100, "bash.exe", "bash codex_proxy_sidecar.sh -m luna56 -R %s -l job" % own.replace("\\", "/"))
        rc, killed, out = run(["104", "--reason", "superseded", "--artifact", own, "--why", "x"], table([live]))
        ck("superseded: the target's own in-progress output is not a superseding artifact", rc == 2 and killed == [], out[-300:])
        rc, killed, out = run(["104", "--reason", "superseded", "--artifact", other, "--why", "x"], table([live]))
        ck("superseded: another job's finished output still qualifies", rc == 0 and killed == [104], out[-300:])
        sibling = os.path.join(td, "job.out.json"); open(sibling, "w").write("{}")
        rc, killed, out = run(["104", "--reason", "superseded", "--artifact", sibling, "--why", "x"], table([live]))
        ck("superseded: a derived sibling of the target's own record is its own output", rc == 2 and killed == [], out[-300:])
        upper = os.path.join(td, "JOB.RECORD.JSON")
        rc, killed, out = run(["104", "--reason", "superseded", "--artifact", upper, "--why", "x"], table([live]))
        ck("superseded: a case-only variant of the target's own output refuses", rc == 2 and killed == [], out[-300:])
        parent = row(105, 100, "bash.exe", "bash sidecar_fanout.py jobs.json")
        child = row(106, 105, "bash.exe", "bash codex_proxy_sidecar.sh -R %s -l job" % own.replace("\\", "/"))
        rc, killed, out = run(["105", "--reason", "superseded", "--artifact", own, "--why", "x"], table([parent, child]))
        ck("superseded: an artifact named only in a descendant's command line refuses", rc == 2 and killed == [], out[-300:])
        script = os.path.join(td, "gate_run.ps1"); open(script, "w").write("x")
        gate = row(107, 100, "pwsh.exe", "pwsh -NoProfile -File gate_run.ps1 -Gate")
        rc, killed, out = run(["107", "--reason", "superseded", "--artifact", script, "--why", "x"], table([gate]))
        ck("superseded: a script the target runs is not its output, so a superseded gate is stopped",
           rc == 0 and killed == [107], out[-300:])

    # 5. stalled: a log that went quiet long enough qualifies; a fresh one does not
    with tempfile.TemporaryDirectory() as td:
        log = os.path.join(td, "job.log"); open(log, "w").write("x")
        old = time.time() - 40 * 60; os.utime(log, (old, old))
        rc, killed, out = run(["101", "--reason", "stalled", "--log", log, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: log idle beyond the threshold -> killed", rc == 0 and killed == [103, 102, 101], out[-300:])
        os.utime(log, None)
        rc, killed, out = run(["101", "--reason", "stalled", "--log", log, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: a log written just now -> denied", rc == 2 and killed == [], out[-300:])
        # A sidecar's stream keeps taking status heartbeats while the run makes no progress; its launcher
        # measures real silence and appends a `stalled` row. Silence now is that row's idle plus its age.
        journal = os.path.join(td, "job.record.json.journal.jsonl")

        def write_journal(*rows):
            open(journal, "w", encoding="utf-8").write("".join(
                json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp)), "schema": 1,
                            "event": event, "launchId": "L", "record": journal, "session": None,
                            "label": "job", "call": None, **fields}) + "\n"
                for event, stamp, fields in rows))

        write_journal(("started", time.time() - 2400, {"pid": 101}),
                      ("stalled", time.time() - 1200, {"idle": 900}))
        rc, killed, out = run(["101", "--reason", "stalled", "--log", journal, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: a 20-min-old stalled row at idle=900 s passes --idle-min 30 (idle plus the row's age)",
           rc == 0 and killed == [103, 102, 101], out[-300:])
        write_journal(("started", time.time() - 2400, {"pid": 101}),
                      ("stalled", time.time() - 1200, {"idle": 900}),
                      ("resumed", time.time() - 60, {"idle": 5}))
        rc, killed, out = run(["101", "--reason", "stalled", "--log", journal, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: a later resumed row refuses", rc == 2 and killed == [], out[-300:])
        write_journal(("started", time.time() - 2400, {"pid": 101}),
                      ("stalled", time.time() - 1200, {"idle": 900}),
                      ("ended", time.time() - 60, {"code": 0}))
        rc, killed, out = run(["101", "--reason", "stalled", "--log", journal, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: an ended row refuses", rc == 2 and killed == [], out[-300:])
        write_journal(("started", time.time() - 60, {"pid": 101}),
                      ("stalled", time.time() - 30, {"idle": 600}))
        rc, killed, out = run(["101", "--reason", "stalled", "--log", journal, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: idle plus a 30 s row age is under the threshold -> denied", rc == 2 and killed == [], out[-300:])
        open(journal, "w").write("garbage\n")
        rc, killed, out = run(["101", "--reason", "stalled", "--log", journal, "--idle-min", "30", "--why", "x"], table())
        ck("stalled: a journal with no standing stalled row -> denied", rc == 2 and killed == [], out[-300:])

    # 5z. an unreadable process table proves nothing about any session: it is unknown, never dead.
    ck("session_live over an empty process table is unknown, not dead", reap.session_live({}, SID) is None,
       repr(reap.session_live({}, SID)))
    with patch.object(reap, "process_table", return_value={}):
        ck("host_gone reads an unreadable table as no proof of a gone host", reap.host_gone(SID) is False)

    # 6. never a session host or shared infra, even under our own ancestry: refused with no --reason, too
    rc, killed, out = run([str(SESSION_PID)], table())
    ck("this session's own host is never a target", rc == 2 and killed == [] and "REFUSED" in out, out[-300:])
    # A host that DOES pass the ownership gate (a nested/peer host under our own ancestry) must be
    # stopped by the NEVER gate, not by ownership.
    host = row(940, SESSION_PID, "claude.exe", r"C:\Users\x\claude.exe --session-id 11111111-2222-3333-4444-555555555555")
    rc, killed, out = run(["940"], table([host]), sessions={940: PEER_SID})
    ck("a session host inside our own ancestry is refused by the NEVER gate",
       rc == 2 and killed == [] and "HOST" in out, out[-300:])
    rc, killed, out = run(["950", "--why", "x"], table())
    ck("shared infra (an MCP server) is never a target", rc == 2 and killed == [], out[-300:])
    envclean = row(960, SESSION_PID, "env.exe", "env.exe -u CLAUDE_CODE_CHILD_SESSION -u ENABLE_LSP_TOOL -u CLAUDE_PID claude.exe -p \"judge\"")
    rc, killed, out = run(["960"], table([envclean]))
    ck("a sidecar env wrapper naming ENABLE_LSP_TOOL is not 'infra': killable", rc == 0 and killed == [960], out[-300:])

    # 6b. a codex.exe whose parent is ChatGPT.exe belongs to that app, and is refused like any other host
    chatgpt = row(970, 1, "ChatGPT.exe", r"C:\Users\x\ChatGPT.exe")
    app_codex = row(971, 970, "codex.exe", r"C:\Users\x\codex.exe app-server")
    rc, killed, out = run(["971"], table([chatgpt, app_codex]))
    ck("a codex.exe parented by ChatGPT.exe is refused by the NEVER gate",
       rc == 2 and killed == [] and "ChatGPT" in out, out[-300:])
    own_codex = row(972, SESSION_PID, "codex.exe", r"C:\Users\x\codex.exe exec judge-brief")
    rc, killed, out = run(["972"], table([own_codex]))
    ck("a codex.exe this session launched is still killable", rc == 0 and killed == [972], out[-300:])

    # 7. no --reason: the facts decide (instruction_quality §3). A target that is not never-kill and not another
    #    session's is killed; --why is the ledger's note and never a gate, and whether the stop was ordered is the
    #    auto-mode classifier's to judge on the call. Wrong evidence reached the old owner reason's word lists on
    #    2026-10-28: "close ... (that you don't need)", "rider" for rider64.exe, a plain "Yes".
    rc, killed, out = run(["103"], table())
    ck("our own headless claude -p child is killed with no --reason and no --why", rc == 0 and killed == [103], out[-300:])
    rec = last_ledger_row()
    ck("the ledger row of a no-reason kill records the proof and no reason", rec.get("result") == "killed"
       and not rec.get("reason") and rec.get("why") == "" and rec.get("proof"), json.dumps(rec)[:300])
    # 7f. a process nobody owns: the owner's hand-launched Godot editor holding a worktree. Its environment names
    #     no session and no session host sits above it, so the kill needs no reason.
    editor = row(53844, 7777, "Godot_v4.7.1-stable_mono_win64.exe",
                 "Godot_v4.7.1-stable_mono_win64.exe --path C:/x/.claude/worktrees/sync-pr113 --editor")
    rc, killed, out = run(["53844"], table([editor]))
    ck("a process no session owns is killed with no --reason and no --why", rc == 0 and killed == [53844], out[-300:])
    rec = last_ledger_row()
    ck("the ledger records an unclaimed proof, so the kill of a process no session owns is auditable",
       "unclaimed" in (rec.get("proof") or "") and rec.get("pid") == 53844, json.dumps(rec)[:300])
    rc, killed, out = run(["53844"], table([editor]), environ=lambda pid: b"")
    ck("a target whose environment cannot be read is refused, never killed as unclaimed",
       rc == 2 and killed == [] and "unreadable" in out, out[-300:])
    note = "  the owner said: close it, (that you don't need)  "
    rc, killed, out = run(["53844", "--why", note], table([editor]))
    rec = last_ledger_row()
    ck("any --why on an allowed target is accepted, with a keep word or a whitespace edge, and logged verbatim",
       rc == 0 and rec.get("why") == note, json.dumps(rec)[:300])
    rc, killed, out = run(["53844", "--why", "x"], table([editor]), transcript=None)
    ck("a missing session transcript no longer refuses: nothing here reads it", rc == 0 and killed == [53844], out[-300:])
    # 7g. the refusals that stay: the facts the tool observes.
    rc, killed, out = run(["53844", "--reason", "orphan", "--why", "x"], table([row(53844, 100, "Godot.exe", "Godot.exe")]))
    ck("a reason you name is still verified: orphan on a process whose parent lives is refused",
       rc == 2 and killed == [] and "parent" in out, out[-300:])
    rc, killed, out = run(["53844", "--reason", "stalled", "--log", "C:/nope/none.log", "--why", "x"], table([editor]))
    ck("a named reason whose fact is missing refuses a process no session owns", rc == 2 and killed == [], out[-300:])
    rc, killed, out = run(["53844", "--reason", "owner", "--why", "x"], table([editor]))
    ck("--reason owner is retired: refused, and the deny says to omit --reason",
       rc == 2 and killed == [] and "omit --reason" in out, out[-300:])
    foreign_env = lambda pid: b"CLAUDE_CODE_SESSION_ID=11111111-2222-3333-4444-555555555555\x00"  # noqa: E731
    rc, killed, out = run(["901", "--why", "x"], table(), environ=foreign_env)
    ck("a process whose OWN environment names another session is refused with no reason",
       rc == 2 and killed == [] and "DIFFERENT session" in out, out[-300:])
    ck("... and the deny names the reason class that can prove another session's process",
       "--reason orphan" in out, out[-300:])
    rc, killed, out = run(["901"], table())
    ck("a process inside a peer session's tree is refused with no reason, naming that session",
       rc == 2 and killed == [] and "DIFFERENT session" in out and "11111111" in out, out[-300:])
    rc, killed, out = run(["901", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"], table())
    ck("a peer's process stays refused under a reason whose fact holds", rc == 2 and killed == [], out[-300:])
    # 7j. queued: an owned job with nothing in flight (no model client or sidecar launcher in its tree)
    #     loses nothing when stopped, so the fact is its own justification and needs no owner quote.
    roster = row(130, SESSION_PID, "bash.exe", "bash C:/x/BenchmarkArms/cov-sonnet-xhigh-exec-t6_20261020.sh")
    waiter = row(131, 130, "sleep.exe", "sleep 30")
    job = lambda pids: (lambda pid: b"REAP_JOB_ID=roster:cov-x.sh\0" if pid in pids else b"")  # noqa: E731
    rc, killed, out = run(["130", "--reason", "queued", "--why", "rung corrected"], table([roster, waiter]),
                          environ=job({130}))
    ck("queued: an owned roster with a job id and nothing in flight is killed", rc == 0 and killed == [131, 130],
       out[-300:])
    rc, killed, out = run(["130", "--reason", "queued", "--why", "x"], table([roster, waiter]))
    ck("queued: a target carrying no job id refuses (its detached work cannot be seen)",
       rc == 2 and killed == [] and "no job id" in out, out[-300:])
    # The live case: a roster kicks its grid off detached (parent gone), outside its tree; the grid inherits the id.
    grid = row(134, 1, "bash.exe", "bash C:/x/benchmark_campaign/run_grid.sh cov-x", start="2026-09-15 14:05:00")
    rc, killed, out = run(["130", "--reason", "queued", "--why", "x"], table([roster, waiter, grid]),
                          environ=job({130, 134}))
    ck("queued: a detached member carrying the job id is in flight, so the roster refuses",
       rc == 2 and killed == [] and "134" in out, out[-300:])
    rc, killed, out = run(["101", "--reason", "queued", "--why", "x"], table())
    ck("queued: an owned tree with a sidecar launcher and a claude child in flight is refused",
       rc == 2 and killed == [] and "in flight" in out, out[-300:])
    peer_roster = row(132, 900, "bash.exe", "bash C:/x/BenchmarkArms/peer_20261020.sh")
    rc, killed, out = run(["132", "--reason", "queued", "--why", "x"], table([peer_roster]))
    ck("queued does not stand in for ownership", rc == 2 and killed == [] and "NOT OWNED" in out, out[-300:])
    # 7k. Self-stop under a sidecar seat: every process of the seat inherits its launch id and the
    #     fan-out's REAP_JOB_ID, so the calling shell running reap.py is a sibling under the same launch,
    #     not the target's detached work. A sibling launch of the same fan-out shares only REAP_JOB_ID;
    #     a member that detached under the target's full identity still refuses.
    X = "0054bcac-5cf1-4c9a-86a2-2e05bf436896"
    target_env = (b"PATH=/usr/bin\0CLAUDE_CODE_SESSION_ID=" + SID.encode()
                  + b"\0SIDECAR_LAUNCH_ID=" + X.encode() + b"\0SIDECAR_SEAT_LAUNCH_ID=" + X.encode()
                  + b"\0REAP_JOB_ID=job-fanout\0")
    seat_root_env = (b"PATH=/usr/bin\0SIDECAR_LAUNCH_ID=" + X.encode() + b"\0SIDECAR_SEAT_LAUNCH_ID="
                     + X.encode() + b"\0REAP_JOB_ID=job-fanout\0")
    other_launch_env = (b"PATH=/usr/bin\0SIDECAR_LAUNCH_ID=other-launch\0SIDECAR_SEAT_LAUNCH_ID=other-launch"
                        b"\0REAP_JOB_ID=job-fanout\0")

    def seat_envs(extra=None):
        envs = {SESSION_PID: seat_root_env, 140: target_env, 143: target_env, 141: target_env, 142: target_env,
                150: other_launch_env}
        envs.update(extra or {})
        return lambda pid: envs.get(pid, b"")

    script = row(140, SESSION_PID, "bash.exe", "bash .claude/scratch/serial_runs.sh")
    script_kid = row(143, 140, "python3.exe", "python3 machine_slots.py run -- npm.cmd run staging:e2e",
                     start="2026-09-15 14:00:01")
    caller = row(141, SESSION_PID, "bash.exe", 'bash -c "source snapshot && python3 reap.py 140"',
                 start="2026-09-15 14:05:00")
    caller_py = row(142, 141, "python3.exe", "python3 .claude/tools/reap.py 140 --reason queued",
                    start="2026-09-15 14:05:01")
    sibling_seat = row(150, 1, "claude.exe", "claude.exe -p --model x", start="2026-09-15 14:04:00")
    house = [script, script_kid, caller, caller_py, sibling_seat]
    rc, killed, out = run(["140", "--reason", "queued", "--why", "my own background script"],
                          table(house), environ=seat_envs())
    ck("queued: a session's own background script stops while its sibling shells (the calling shell too) "
       "carry the seat's launch id",
       rc == 0 and killed == [143, 140] and 141 not in killed and 150 not in killed,
       f"rc={rc} killed={killed}\n{out[-400:]}")
    rc, killed, out = run(["140", "--reason", "queued", "--why", "wrapper exited"],
                          table([dict(script, ppid=9999), script_kid, caller, caller_py, sibling_seat]),
                          environ=seat_envs())
    ck("queued: the same stop holds when the script's wrapper exited and the seat root carries the launch id",
       rc == 0 and killed == [143, 140], f"rc={rc} killed={killed}\n{out[-400:]}")
    worker = row(160, 1, "python3.exe", "python3 worker.py", start="2026-09-15 14:06:00")
    rc, killed, out = run(["140", "--reason", "queued", "--why", "x"], table(house + [worker]),
                          environ=seat_envs({160: target_env}))
    ck("queued: a detached member carrying the target's full job identity outside the launch still refuses",
       rc == 2 and killed == [] and "detached work is live (160" in out
       and "141" not in out and "150" not in out, f"rc={rc}\n{out[-400:]}")
    with tempfile.TemporaryDirectory() as td:
        own = os.path.join(td, "job.record.json"); open(own, "w").write("{}")
        live = row(133, 100, "bash.exe", "bash codex_proxy_sidecar.sh -m m1 -R %s -l job" % own.replace("\\", "/"))
        rc, killed, out = run(["133", "--reason", "superseded", "--artifact", own, "--why", "x"], table([live]))
        ck("superseded's own-output refusal names queued as the next step, never an owner quote",
           rc == 2 and "--reason queued" in out and "--reason owner" not in out, out[-300:])

    # 7b. the NEVER gate covers the whole tree: an owned, justified root with an MCP server underneath is refused
    # The sparing contract: refusing the WHOLE kill would mean a sidecar whose tree merely contains
    # an MCP server could never be stopped at all. Infra is spared; everything else still dies.
    infra_child = row(104, 101, "node.exe", "node semantic-search-mcp.js --port 1")
    rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"], table([infra_child]))
    ck("a tree holding shared infra kills the root and its ordinary members, sparing the infra",
       rc == 0 and 101 in killed and 102 in killed and 103 in killed and 104 not in killed and "104" in out,
       f"rc={rc} killed={killed}\n{out[-300:]}")
    # ... and a spared member's own subtree goes with it: the MCP server's children are its own.
    infra_grand = row(105, 104, "python3", "python3 semantic-search/worker.py")
    rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"], table([infra_child, infra_grand]))
    ck("sparing covers the infra member's whole subtree", rc == 0 and 104 not in killed and 105 not in killed, f"killed={killed}\n{out[-300:]}")
    # 7d. no ledger, no kill: the record is part of the contract
    with tempfile.TemporaryDirectory() as td:
        blocked = os.path.join(td, "not-a-dir.txt"); open(blocked, "w").write("x")
        rc, killed, out = run(["103", "--why", "x"], table(),
                              ledger=os.path.join(blocked, "reap_ledger.jsonl"))
        ck("an unwritable ledger refuses the kill (fail closed)", rc == 2 and killed == [] and "LEDGER" in out, out[-300:])
    # 7e. a target inside another target's tree is covered once, and duplicates collapse
    rc, killed, out = run(["101", "103", "101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"], table())
    ck("a descendant of another target and a repeated pid are covered by one tree kill (exit 0)",
       rc == 0 and killed == [103, 102, 101], f"rc={rc} killed={killed}\n{out[-300:]}")
    rc, killed, out = run(["103", "101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"],
                          table())
    ck("the reversed request reaches one tree kill too: targets are decided ancestors first (G4)",
       rc == 0 and killed == [103, 102, 101] and "COVERED 103" in out, f"rc={rc} killed={killed}\n{out[-300:]}")
    # 7f. COVERED only by an admitted stop (VD15): a refused root covers nothing, so its child is decided on its own.
    rc, killed, out = run(["900", "901", "--dry-run"], table())
    ck("P17/VD15: a child of a refused root is decided on its own, never COVERED",
       rc == 2 and "COVERED 901" not in out and "REFUSED 901" in out and "NOT OWNED" in out, out[-400:])

    # 8. dry run kills nothing and prints the plan
    rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x", "--dry-run"], table())
    ck("--dry-run prints the tree and kills nothing", rc == 0 and killed == [] and "DRY" in out and "103" in out, out[-300:])

    # 9. unknown pid and MSYS pid mapping
    rc, killed, out = run(["4242", "--why", "x"], table())
    ck("a pid absent from the table is denied as gone/stale", rc == 2 and killed == [], out[-300:])
    ps = "      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n  1018021 1018020 1018009      101  ?         197608 13:59:21 /usr/bin/bash\n"
    ck("an MSYS pid maps to its WINPID through ps output", reap.winpid_from_ps(ps, 1018021) == 101 and reap.winpid_from_ps(ps, 5) is None)

    # 9b. an MSYS child whose Windows parent is gone (bash -c wrapper exec'd away) is still in the tree:
    #     2026-10-09 a reaped bench grid wrapper left its run_grid bash running cells for 10 minutes.
    ps = ("      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"
          "     5101    5100    5100      101  ?         197608 13:59:21 /usr/bin/bash\n"
          "     5150    5101    5100      150  ?         197608 13:59:22 /usr/bin/bash\n")
    grid = lambda: [row(150, 7777, "bash.exe", "bash run_grid.snapshot.sh camp spec")]
    rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"],
                          table(grid()), ps=ps)
    ck_msys("an MSYS child outside the Windows tree is killed with its MSYS parent",
            rc == 0 and sorted(killed) == [101, 102, 103, 150] and killed[-1] == 101 and "150" in out,
            f"rc={rc} killed={killed}\n{out[-400:]}")
    rc, killed, out = run(["101", "--reason", "duplicate", "--twin", "200", "--key", "worker.py", "--why", "x"],
                          table(grid()), ps=None)
    ck_msys("... and an unreadable ps view refuses the stop and kills nothing (P2c/VD17)",
            rc == 2 and killed == [] and "ps -W" in out, f"rc={rc} killed={killed}\n{out[-300:]}")

    # 10. the shell used for the environ read is Git's, never WSL's: a bare `bash` from Windows
    #     Python is System32\bash.exe, whose /proc cannot see MSYS pids at all.
    #     Planted: a Git-style usr/bin holding ps, the only Git root _msys sees, so the case runs the same on
    #     any OS. On Windows _msys reads Git's usr/bin before PATH; elsewhere PATH answers.
    real_which, real_roots = reap.shutil.which, reap._msys._GIT_ROOTS
    with tempfile.TemporaryDirectory() as git_root:
        usr_bin = os.path.join(git_root, "Git", "usr", "bin")
        os.makedirs(usr_bin)
        open(os.path.join(usr_bin, "ps.exe"), "w").close()
        reap.shutil.which = lambda name, *a, **k: (
            os.path.join(usr_bin, name + ".exe") if name in ("ps", "bash") and os.name != "nt"
            and os.path.exists(os.path.join(usr_bin, name + ".exe")) else None)
        reap._msys._GIT_ROOTS = (os.path.join(git_root, "Git"),)
        told = os.environ.pop("CLAUDE_CODE_GIT_BASH_PATH", None)
        try:
            without_bash = reap.git_bash()
            open(os.path.join(usr_bin, "bash.exe"), "w").close()
            b = reap.git_bash() or ""
        finally:
            reap.shutil.which, reap._msys._GIT_ROOTS = real_which, real_roots
            if told is not None:
                os.environ["CLAUDE_CODE_GIT_BASH_PATH"] = told
        ck("the environ read uses the bash.exe beside Git's ps, never a bare `bash` lookup",
           b == os.path.join(usr_bin, "bash.exe") and without_bash is None, f"resolved {b!r}, without {without_bash!r}")
    # 11. the reverse pid map: a Windows pid finds its MSYS row, an absent one does not
    ps = "      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n  1018021 1018020 1018009      101  ?         197608 13:59:21 /usr/bin/bash\n"
    real_run = reap.subprocess.run
    reap.subprocess.run = lambda *a, **k: type("R", (), {"returncode": 0, "stdout": ps})()
    reap.ps_text = REAL_PS_TEXT
    try:
        ck("a present WINPID maps back to its MSYS pid, an absent one gives None",
           reap.msys_pid_for_winpid(101) == 1018021 and reap.msys_pid_for_winpid(999) is None,
           f"got {reap.msys_pid_for_winpid(101)!r}")
    finally:
        reap.subprocess.run = real_run

    # 12. one process's command line carrying a raw control character (curl's \x1b, a stray \x01)
    #     must not blank the WHOLE table: an empty table refuses every kill on this machine.
    raw = '[{"ProcessId":5,"ParentProcessId":1,"Name":"node.exe","CommandLine":"node --probe \x1b[0m",'\
          '"Start":"2026-01-01 00:00:00"},{"ProcessId":6,"ParentProcessId":1,"Name":"git.exe",'\
          '"CommandLine":"git status","Start":"2026-01-01 00:00:00"}]'
    real_run = reap.subprocess.run
    reap.subprocess.run = lambda *a, **k: type("R", (), {"returncode": 0, "stdout": raw, "stderr": ""})()
    try:
        planted = reap._cim_table()
    finally:
        reap.subprocess.run = real_run
    ck("a raw control character in one command line does not blank the process table",
       len(planted) == 2 and planted.get(5, {}).get("name") == "node.exe",
       f"got {len(planted)} rows: {planted!r}")

    # 13. a command line that is not valid UTF-8 (byte 0xfa, 2026-09-24): a strict text decode fails in
    #     subprocess's reader thread and leaves stdout None, which crashed the tool mid-reap. The planted run
    #     reproduces that: a strict decode yields None, a tolerant one (errors=...) yields the table.
    def undecodable_run(*a, **k):
        out = raw if k.get("errors") in ("replace", "backslashreplace", "surrogateescape") else None
        return type("R", (), {"returncode": 0, "stdout": out, "stderr": ""})()
    reap.subprocess.run = undecodable_run
    try:
        try:
            planted = reap._cim_table()
        except Exception as exc:
            planted = {"crash": repr(exc)}
    finally:
        reap.subprocess.run = real_run
    ck("a command line that is not valid UTF-8 does not crash or blank the process table",
       len(planted) == 2 and planted.get(6, {}).get("name") == "git.exe", f"got {planted!r}")

    # 13b. off Windows the table comes from /proc without spawning PowerShell: a Linux host with pwsh installed
    #      paid a failing Get-CimInstance call per table read before the /proc fallback.
    spawned = []
    real_on_windows, real_proc_table = reap._on_windows, reap._proc_table
    reap.subprocess.run = lambda *a, **k: spawned.append(a) or real_run(*a, **k)
    reap._on_windows, reap._proc_table = (lambda: False), (lambda: {7: {"pid": 7}})
    try:
        planted = REAL_PROCESS_TABLE()
    finally:
        reap.subprocess.run, reap._on_windows, reap._proc_table = real_run, real_on_windows, real_proc_table
    ck("off Windows the process table reads /proc and spawns no CIM call",
       planted == {7: {"pid": 7}} and not spawned, f"got {planted!r}, spawned {spawned!r}")
    reap.subprocess.run = lambda *a, **k: type("R", (), {"returncode": 0, "stdout": raw, "stderr": ""})()
    reap._on_windows = lambda: True
    real_win32 = reap._win32_table
    reap._win32_table = lambda: {}
    try:
        planted = REAL_PROCESS_TABLE()
    finally:
        reap.subprocess.run, reap._on_windows, reap._win32_table = real_run, real_on_windows, real_win32
    ck("on Windows the process table falls back to CIM when the Win32 snapshot reads empty",
       len(planted) == 2, f"got {planted!r}")

    # 13c. the Windows table reads the Win32 snapshot first: a PowerShell CIM call costs 1 s or more, and every
    #      launch and kill check reads the table. The walk is the OS's, so it is read live, and decided only on
    #      processes known to be running: this one, children it holds open (the newest, so the walk reached the
    #      end) and System (pid 4, which no user can open, so an unopenable process is still listed). A comparison
    #      with a CIM listing failed on a busy machine.
    if sys.platform == "win32":
        kids = [subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", "reap-walk-%d" % i],
                                 stdin=subprocess.PIPE) for i in range(3)]
        spawned = []
        reap.subprocess.run = lambda *a, **k: spawned.append(a) or real_run(*a, **k)
        try:
            live = REAL_PROCESS_TABLE()
        finally:
            reap.subprocess.run = real_run
            for kid in kids:
                kid.stdin.close()
                kid.wait()
        me = live.get(os.getpid(), {})
        ck("on Windows the process table reads the Win32 snapshot: this process, its parent and its command line",
           not spawned and me.get("ppid") == os.getppid() and os.path.basename(sys.argv[0]) in me.get("cmd", "")
           and me.get("start") and me.get("cpu") is not None,
           f"spawned {spawned!r}, row {me!r}")
        rows = [live.get(kid.pid, {}) for kid in kids]
        ck("the Win32 snapshot lists System and every child this case holds open, with its parent and command line",
           4 in live and all(r.get("ppid") == os.getpid() and "reap-walk-%d" % i in r.get("cmd", "")
                             for i, r in enumerate(rows)),
           f"pid 4 listed {4 in live}, children {rows!r}")

    # 14. a native Windows process (Godot, python, dotnet) is invisible to MSYS /proc, so an orphan whose
    #     launcher died was unprovable and unreapable. Its environment block is read from its own PEB. This
    #     mechanism cannot be planted: the case reads a live child's block.
    if sys.platform == "win32":
        import subprocess as _sp
        child = _sp.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                          env={**os.environ, "HARNESS_REAP_PROBE": "native-ok"})
        try:
            time.sleep(0.5)
            block = REAL_ENVIRON_OF(child.pid)
        finally:
            child.kill()
            child.wait()
        ck("a native process's own environment block is read", b"HARNESS_REAP_PROBE=native-ok" in block,
           f"read {len(block)} bytes")

    # 15. a detached sidecar child: its launcher scrubs CLAUDE_* from the child's environment and the
    #     wrapper that spawned it exits, so neither ancestry nor CLAUDE_CODE_SESSION_ID can prove it.
    #     The launcher's SIDECAR_PARENT_SESSION_ID tag proves it; a tag naming another session refuses.
    child = row(400, 8888, "timeout.exe", "timeout.exe 14400 claude -p --model gpt-6-sol")
    tagged = lambda sid_: (lambda pid: b"PATH=/usr/bin\0SIDECAR_PARENT_SESSION_ID=" + sid_.encode() + b"\0")
    rc, killed, out = run(["400", "--reason", "orphan", "--why", "over-pinned fold child"], table([child]),
                          environ=tagged(SID))
    ck("a detached sidecar child tagged with this session's id is ours: killed", rc == 0 and killed == [400], out[-300:])
    rc, killed, out = run(["400", "--reason", "orphan", "--why", "x"], table([child]),
                          environ=tagged("11111111-2222-3333-4444-555555555555"))
    ck("... and refused when its tag names another session", rc == 2 and killed == [], out[-300:])

    # 16. a child launched before the tag existed: its prompt file, launched by this session's own
    #     transcript, proves it; the same env with no such launch in the transcript refuses.
    with tempfile.TemporaryDirectory() as td:
        brief = os.path.join(td, "fold_brief.md").replace("\\", "/")
        env_prompt = lambda pid: b"PATH=/usr/bin\0CLAUDE_CODE_SIDECAR_PROMPT_FILE=" + brief.encode() + b"\0"
        launch = {"type": "assistant", "sessionId": SID, "cwd": td, "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command":
             "D=%s && bash .claude/scripts/codex_proxy_sidecar.sh -m sol -e high -f $D/fold_brief.md -R $D/r.json -X" % td.replace("\\", "/")}}]}}
        rows_with_launch = [owner_row("run the sidecar")] + [launch]
        rc, killed, out = run(["400", "--reason", "orphan", "--why", "over-pinned fold child"], table([child]),
                              environ=env_prompt, transcript=rows_with_launch)
        ck("an untagged sidecar child whose prompt file this session launched is ours: killed",
           rc == 0 and killed == [400], out[-300:])
        rc, killed, out = run(["400", "--reason", "orphan", "--why", "x"], table([child]), environ=env_prompt)
        ck("... and refused when this session never launched that prompt file", rc == 2 and killed == [], out[-300:])

    # 17. dispatch servers: a sidecar starts a claude-code-proxy and a text-only shim under
    #     nohup and kills them in an exit trap, which a TerminateProcess never runs. Their SIDECAR_LAUNCH_ID
    #     ties them to the launch; a proxy with none is a shared one and stays never-kill.
    X, Y, PEER = "launch-x", "launch-y", "11111111-2222-3333-4444-555555555555"
    shim_cmd = ("C:/x/.claude/scripts/lib/text_only_shim.py --listen 50272 --upstream 50268 "
                "--log C:/Users/x/.local/state/claude-code-proxy/sidecar-serve.log.shim")
    proxy_exe = r"C:\Users\x\AppData\Local\claude-code-proxy\claude-code-proxy-0.1.39-adapterfix.exe"
    shim_nohup = row(499, 7101, "nohup.exe", r'"C:\Program Files\Git\usr\bin\nohup.exe" python3 /c/x/.claude/scripts/lib/text_only_shim.py --listen 50272')
    shim = row(500, 499, "python3.exe", r"C:\Python\python3.exe " + shim_cmd)
    proxy_nohup = row(509, 7102, "nohup.exe", r'"C:\Program Files\Git\usr\bin\nohup.exe" %s serve --no-monitor --port 50268' % proxy_exe)
    proxy = row(510, 509, "claude-code-proxy-0.1.39-adapterfix.exe", proxy_exe + " serve --no-monitor --port 50268")
    launcher = row(520, 7103, "bash.exe", "bash .claude/scripts/codex_proxy_sidecar.sh -m model-a -f brief.md -l j1")
    seat = row(521, 520, "claude.exe", r"C:\Users\x\claude.exe -p --model model-a")
    peer_server = row(530, 7104, "python3.exe", r"C:\Python\python3.exe " + shim_cmd)
    other_launch = row(531, 7105, "python3.exe", r"C:\Python\python3.exe " + shim_cmd)
    shared = row(540, 7106, "claude-code-proxy.exe", r"C:\bin\claude-code-proxy.exe serve --port 8082")
    tail = row(541, 7107, "bash.exe", "tail -f C:/Users/x/.local/state/claude-code-proxy/sidecar-serve.log")

    def env_block(launch=None, session=SID, seat=False):
        out = b"PATH=/usr/bin\0"
        if launch:
            out += b"SIDECAR_LAUNCH_ID=" + launch.encode() + b"\0"
            if seat:
                out += b"SIDECAR_SEAT_LAUNCH_ID=" + launch.encode() + b"\0"
        if session:
            out += b"CLAUDE_CODE_SESSION_ID=" + session.encode() + b"\0"
        return out

    envs = {499: env_block(X), 500: env_block(X), 509: env_block(X), 510: env_block(X),
            520: env_block(X), 521: env_block(X, session=None, seat=True), 530: env_block(X, PEER),
            531: env_block(Y), 540: env_block(), 541: env_block()}
    planted_env = lambda pid: envs.get(pid, b"")  # noqa: E731
    servers = [shim_nohup, shim, proxy_nohup, proxy]

    rc, killed, out = run(["500", "--reason", "orphan", "--why", "leaked shim"], table(servers),
                          environ=planted_env)
    ck("a dispatch shim whose launch has no live launcher or seat child is reapable as orphan",
       rc == 0 and killed == [500], out[-400:])
    rc, killed, out = run(["510", "--reason", "orphan", "--why", "leaked proxy"], table(servers),
                          environ=planted_env)
    ck("a dispatch proxy executable carrying a launch id is reapable as orphan", rc == 0 and killed == [510], out[-400:])
    rc, killed, out = run(["500", "--reason", "orphan", "--why", "x"], table(servers + [launcher]),
                          environ=planted_env)
    ck("... and refused, naming the launcher, while a launcher carrying the same id is alive",
       rc == 2 and killed == [] and "520" in out, out[-400:])
    rc, killed, out = run(["500", "--reason", "orphan", "--why", "x"], table(servers + [seat]),
                          environ=planted_env)
    ck("... and refused while the seat child carrying the same id is alive",
       rc == 2 and killed == [] and "521" in out, out[-400:])
    for argv in (["--reason", "orphan"], ["--why", "kill the duplicate judge daemon"],
                 ["--reason", "duplicate", "--twin", "200", "--key", "serve"],
                 ["--reason", "superseded", "--artifact", str(HERE)]):
        rc, killed, out = run(["540"] + argv + (["--why", "x"] if "--why" not in argv else []),
                              table([shared]), environ=planted_env)
        ck("a proxy executable with no launch id stays never-kill under %s" % (argv[1] if argv[0] == "--reason" else "no reason"),
           rc == 2 and killed == [] and "PROXY" in out, out[-300:])
    rc, killed, out = run(["541", "--reason", "orphan", "--why", "x"], table([tail]), environ=planted_env)
    ck("a process that only NAMES the proxy's log path is not a proxy", rc == 0 and killed == [541], out[-300:])
    rc, killed, out = run(["530", "--reason", "orphan", "--why", "x"], table([peer_server]), environ=planted_env)
    ck("another session's dispatch server is refused (ownership)",
       rc == 2 and killed == [] and "DIFFERENT" in out, out[-300:])

    orphan_launcher = row(520, 7777, launcher["name"], launcher["cmd"])
    everything = servers + [orphan_launcher, seat, peer_server, other_launch]
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung"], table(everything),
                          environ=planted_env)
    ck("reaping a launcher also kills its own dispatch servers and prints each",
       rc == 0 and killed[:2] == [521, 520] and sorted(killed[2:]) == [499, 500, 509, 510]
       and all("KILLED %d" % p in out for p in (499, 500, 509, 510))
       and out.count("(dispatch server of launch %s)" % X) == 4, f"rc={rc} killed={killed}\n{out[-600:]}")
    ck("... never another session's server or another launch's", 530 not in killed and 531 not in killed,
       f"killed={killed}")
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung", "--dry-run"], table(everything),
                          environ=planted_env)
    ck("--dry-run prints a launcher's dispatch servers and kills nothing",
       rc == 0 and killed == [] and all("DRY %d" % p in out for p in (499, 500, 509, 510))
       and "DRY 530" not in out, out[-600:])
    mcp_child = row(522, 520, "node.exe", "node semantic-search-mcp.js")
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung"], table(everything + [mcp_child]),
                          environ=planted_env, kill_ok=False)
    ck("a never-kill-path launcher whose kill fails keeps its dispatch servers",
       rc == 2 and "FAILED 520" in out and "dispatch server of launch" not in out, f"rc={rc}\n{out[-600:]}")
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung"], table(everything + [mcp_child]),
                          environ=planted_env, kill_ok=lambda pid: pid != 520)
    ck("... and keeps them when only its descendants die",
       rc == 2 and killed == [521] and "PARTIAL 520" in out and "dispatch server of launch" not in out,
       f"rc={rc} killed={killed}\n{out[-600:]}")

    # 17b. detached seats: the launcher detaches its claude seat, so the seat sits under its own env.exe
    #      outside the launcher's tree; taskkill /T on the launcher never reaches it (2026-10-01: six
    #      comparator seats kept running after their launchers were reaped, twice).
    def seat_block(launch, parent=SID):
        return (b"PATH=/usr/bin\0SIDECAR_LAUNCH_ID=" + launch.encode() + b"\0SIDECAR_SEAT_LAUNCH_ID="
                + launch.encode() + b"\0SIDECAR_PARENT_SESSION_ID=" + parent.encode() + b"\0")
    lone = row(520, 7777, launcher["name"], launcher["cmd"])
    d_env = row(523, 7108, "env.exe", "env -u CLAUDE_CODE_SESSION_ID -u SIDECAR_LAUNCH_ID claude.exe -p")
    d_seat = row(524, 523, "claude.exe", r"C:\Users\x\.local\bin\claude.exe -p --model model-a")
    d_mcp = row(525, 524, "node.exe", "node semantic-search-mcp.js")
    d_tool = row(526, 524, "bash.exe", "bash -c 'grep -n x y'")
    y_seat = row(527, 7109, "claude.exe", r"C:\Users\x\.local\bin\claude.exe -p --model model-a")
    peer_seat = row(528, 7110, "claude.exe", r"C:\Users\x\.local\bin\claude.exe -p --model model-a")
    seat_envs = {**envs, 524: seat_block(X), 525: seat_block(X), 526: seat_block(X),
                 527: seat_block(Y), 528: seat_block(X, PEER)}
    detached = [lone, d_env, d_seat, d_mcp, d_tool, y_seat, peer_seat]
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung"], table(detached),
                          environ=lambda pid: seat_envs.get(pid, b""))
    ck("reaping a launcher also kills its detached seat and prints it",
       rc == 0 and 524 in killed and "KILLED 524" in out and "(seat of launch %s)" % X in out,
       f"rc={rc} killed={killed}\n{out[-600:]}")
    ck("... sparing the seat's MCP server, never another launch's seat or another session's",
       525 not in killed and 527 not in killed and 528 not in killed and 526 in killed, f"killed={killed}")
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung", "--dry-run"], table(detached),
                          environ=lambda pid: seat_envs.get(pid, b""))
    ck("--dry-run prints the detached seat and kills nothing",
       rc == 0 and killed == [] and "DRY 524" in out and "(seat of launch %s)" % X in out, out[-600:])

    # A seat that exited leaves its tagged MCP server as the launch's topmost carrier: that server and its
    # children are shared infra, never a seat to kill.
    lone_mcp = row(525, 524, "node.exe", "node semantic-search-mcp.js")  # its seat 524 is gone
    mcp_kid = row(529, 525, "node.exe", "node worker.js")
    mcp_envs = {**seat_envs, 529: seat_block(X)}
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung"],
                          table([lone, d_env, lone_mcp, mcp_kid]), environ=lambda pid: mcp_envs.get(pid, b""))
    ck("a seat's surviving MCP server, now the topmost carrier, is spared with its children",
       rc == 0 and killed == [520] and "KILLED 525" not in out, f"rc={rc} killed={killed}\n{out[-600:]}")

    # Detached cleanup reads launch ids the killed tree carried: a dead launcher's environment is unreadable,
    # so discovery runs before the kill. An ancestry-owned launcher never warms its launch id beforehand.
    dead = set()
    owned_launcher = row(520, SESSION_PID, launcher["name"], launcher["cmd"])
    rc, killed, out = run(["520", "--reason", "superseded", "--artifact", str(HERE), "--why", "x"],
                          table([owned_launcher, d_env, d_seat, d_mcp, d_tool] + servers),
                          kill_ok=lambda pid: dead.add(pid) or True,
                          environ=lambda pid: b"" if pid in dead else seat_envs.get(pid, b""))
    ck("an owned launcher whose kill clears its environment still reaps its detached seat and servers",
       rc == 0 and {520, 524, 499, 500, 509, 510} <= set(killed) and 525 not in killed,
       f"rc={rc} killed={killed}\n{out[-600:]}")

    # A tree member that is no launcher never costs an MSYS `/proc` read (one bash spawn each) to find a launch id.
    msys_reads = []
    rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung", "--dry-run"],
                          table(detached + [row(540, 520, "node.exe", "node x.js"),
                                            row(541, 520, "bash.exe", "bash -c 'grep -n x y'")]),
                          environ=lambda pid: seat_envs.get(pid, b""),
                          msys=lambda pid: (msys_reads.append(pid) or b""))
    ck("seat discovery reads the MSYS block of no non-launcher tree member",
       rc == 0 and "tree: [520, 540, 541]" in out and not {540, 541} & set(msys_reads), f"rc={rc} msys={msys_reads}\n{out[-400:]}")

    # The ledger records 'killing' before every kill, the launch's strays included: a kill that is
    # not on the record first did not happen through this tool.
    with tempfile.TemporaryDirectory() as td:
        order_ledger = os.path.join(td, "reap_ledger.jsonl")
        unrecorded = []

        def recorded_first(pid):
            rows = [json.loads(x) for x in open(order_ledger, encoding="utf-8")] if os.path.exists(order_ledger) else []
            mine = [r for r in rows if r.get("pid") == pid or pid in (r.get("tree") or [])]
            if not mine or mine[-1].get("result") != "killing":
                unrecorded.append(pid)
            return True
        rc, killed, out = run(["520", "--reason", "orphan", "--why", "launcher hung"],
                              table(detached + servers), ledger=order_ledger, kill_ok=recorded_first,
                              environ=lambda pid: seat_envs.get(pid, b""))
        ck("every seat and dispatch-server kill follows its 'killing' ledger row",
           rc == 0 and 524 in killed and unrecorded == [] and "(dispatch server of launch %s)" % X in out,
           f"rc={rc} killed={killed} unrecorded={unrecorded}\n{out[-600:]}")

    # 18. orphaned seats: a seat child carries its launch id; it is orphaned when no launcher
    #     (a *_sidecar.sh bash) of that launch lives.
    S1, S2, DEAD = "launch-s1", "launch-s2", "deaddead-0000-0000-0000-000000000000"
    codex = "bash /c/x/.claude/scripts/codex_proxy_sidecar.sh -m model-a -f %s -l %s -R %s.record.json"
    seat_cmd = r"C:\Users\x\.local\bin\claude.exe -p --model model-a --output-format stream-json"

    def env18(launch=None, session=None, parent=None, prompt=None, fanout=None, label=None, seat=False):
        out = b"PATH=/usr/bin\0"
        if seat and launch:  # a harness launcher sets the seat tag beside the launch id on every seat it starts
            out += b"SIDECAR_SEAT_LAUNCH_ID=" + launch.encode() + b"\0"
        for key, value in (("SIDECAR_LAUNCH_ID", launch), ("CLAUDE_CODE_SESSION_ID", session),
                           ("SIDECAR_PARENT_SESSION_ID", parent), ("CLAUDE_CODE_SIDECAR_PROMPT_FILE", prompt),
                           ("SIDECAR_FANOUT_ID", fanout), ("CLAUDE_CODE_SIDECAR_LABEL", label)):
            if value:
                out += key.encode() + b"=" + value.encode() + b"\0"
        return out

    seat = row(621, 7201, "claude.exe", seat_cmd)                       # its launcher 7201 is gone
    fan_launcher = row(630, 7202, "bash.exe", codex % ("C:/x/brief.md", "s1", "C:/x/s1"))
    envs18 = {621: env18(S1, parent=SID, seat=True), 630: env18(S1, session=SID)}
    planted18 = lambda pid: envs18.get(pid, env18())  # noqa: E731
    rc, killed, out = run(["621", "--reason", "orphan", "--why", "seat outlived launcher"], table([seat]),
                          environ=planted18)
    ck("a seat child whose launcher is gone is reapable as orphan", rc == 0 and killed == [621], out[-400:])
    rc, killed, out = run(["621", "--reason", "orphan", "--why", "x"], table([seat, fan_launcher]), environ=planted18)
    ck("... and refused, naming it, while a launcher carrying the same launch id lives",
       rc == 2 and killed == [] and "630" in out, out[-400:])
    direct_launcher = row(640, 7203, "bash.exe", codex % ("C:/x/brief.md", "s1", "C:/x/s1"))
    fork = row(641, 640, "bash.exe", direct_launcher["cmd"])
    seat_under = row(642, 641, "claude.exe", seat_cmd)
    envs18[642] = env18(S1, parent=SID, seat=True)
    rc, killed, out = run(["642", "--reason", "orphan", "--why", "x"],
                          table([direct_launcher, fork, seat_under]), environ=planted18)
    ck("... and refused while its launcher is an ancestor, though the launcher's own block lacks the id",
       rc == 2 and killed == [] and ("640" in out or "641" in out), out[-400:])
    env_parent = row(651, 7204, "env.exe", "/usr/bin/env CLAUDE_CODE_ENTRYPOINT=cli claude -p")
    seat_env = row(652, 651, "claude.exe", seat_cmd)
    envs18[652] = env18(S1, parent=SID, seat=True)
    rc, killed, out = run(["652", "--reason", "orphan", "--why", "x"], table([env_parent, seat_env]),
                          environ=planted18)
    ck("a seat child whose parent lives but whose launcher is gone is orphan",
       rc == 0 and killed == [652], out[-400:])

    # A dead session's leftovers: nothing can consume their result, so any session may reap them.
    leftover = row(660, 7205, "claude.exe", seat_cmd)
    leftover_proxy = row(661, 7206, "claude-code-proxy-0.1.42.exe",
                         r"C:\x\claude-code-proxy-0.1.42.exe serve --no-monitor --port 51000")
    live_host = row(910, 1, "claude.exe", r'"C:\Users\x\.local\bin\claude.exe"')
    host_mcp = row(911, 910, "node.exe", "node C:/x/server.js")
    envs18.update({660: env18(S2, parent=DEAD, seat=True), 661: env18(S2, session=DEAD),
                   911: env18(session="22222222-3333-4444-5555-666666666666")})
    rc, killed, out = run(["660", "--reason", "orphan", "--why", "dead session's seat"], table([leftover, leftover_proxy]),
                          environ=planted18)
    ck("a dead session's leftover seat is reapable as orphan by another session, with its server",
       rc == 0 and sorted(killed) == [660, 661] and "dead" in out.lower(), f"rc={rc} killed={killed}\n{out[-500:]}")
    envs18[660] = env18(S2, parent="22222222-3333-4444-5555-666666666666", seat=True)
    rc, killed, out = run(["660", "--reason", "orphan", "--why", "x"], table([leftover, live_host, host_mcp]),
                          environ=planted18, sessions={910: "22222222-3333-4444-5555-666666666666"})
    ck("... and a session a live host's registry row names is live, so its seat is refused",
       rc == 2 and killed == [], out[-400:])
    ck("... and the refusal names the live host that serves the owner session",
       "22222222" in out and "live session host serves it" in out and "pid 910" in out, out[-400:])
    envs18[660] = env18(S2, parent=DEAD, seat=True)
    rc, killed, out = run(["660", "--reason", "orphan", "--why", "x"], table([leftover, live_host, host_mcp]),
                          environ=planted18)
    ck("... and a live host whose session cannot be read makes every session unknown: refused",
       rc == 2 and killed == [], out[-400:])
    rc, killed, out = run(["660", "--reason", "orphan", "--why", "x"], table([leftover, live_host, host_mcp]),
                          environ=planted18, sessions={910: "33333333-0000-0000-0000-000000000000"})
    ck("... while a host mapped to another session leaves the dead one provably dead",
       rc == 0 and killed == [660], out[-400:])
    other_launcher = row(663, 7208, "bash.exe", codex % ("C:/x/b2.md", "s2", "C:/x/s2"))
    envs18[663] = env18(S2, session=DEAD)
    rc, killed, out = run(["660", "--reason", "orphan", "--why", "x"], table([leftover, other_launcher]),
                          environ=planted18)
    ck("... and a dead session's seat whose launcher lives is refused", rc == 2 and killed == [], out[-400:])
    ck("... and the refusal names the live launcher of the launch",
       "launcher 663" in out and "is alive" in out, out[-400:])
    # A dead session's plain child (no launch id): a test runner whose parent died with the session.
    runner_cmd = (r'"C:\x\Godot_v4.7.1-stable_mono_win64.exe" --path . -s '
                  r"res://gdunit4_testadapter_v5/GdUnit4TestRunnerScene.cs --pipe-name gdunit4-x")
    runner = row(680, 7290, "Godot_v4.7.1-stable_mono_win64.exe", runner_cmd)
    runner_child = row(681, 680, "conhost.exe", "conhost.exe 0x4")
    envs18.update({680: env18(session=DEAD), 681: env18(session=DEAD)})
    rc, killed, out = run(["680", "--reason", "orphan", "--why", "x"], table([runner, runner_child]),
                          environ=planted18)
    ck("a dead session's orphaned plain child (no launch id, parent gone) is reapable as orphan",
       rc == 0 and killed == [681, 680] and "dead" in out.lower(), f"rc={rc} killed={killed}\n{out[-500:]}")
    sibling_console = row(682, 7290, "conhost.exe", r"\??\C:\WINDOWS\system32\conhost.exe 0x4")
    envs18[682] = env18(session=DEAD)
    rc, killed, out = run(["680", "--reason", "orphan", "--why", "x"], table([runner, sibling_console]),
                          environ=planted18)
    ck("... and a console host carrying the dead session's id does not read as its live host",
       rc == 0 and killed == [680], f"rc={rc} killed={killed}\n{out[-500:]}")
    runner_parent = row(7290, 1, "testhost.exe", "testhost.exe --port 1")
    rc, killed, out = run(["680", "--reason", "orphan", "--why", "x"], table([runner, runner_parent]),
                          environ=planted18)
    ck("... and a dead session's plain child is reapable while its parent lives (the dead owner settles it)",
       rc == 0 and killed == [680], out[-400:])
    rc, killed, out = run(["680", "--reason", "orphan", "--why", "x"], table([runner, live_host]),
                          environ=planted18, sessions={910: DEAD})
    ck("... and refused while a live host serves its session", rc == 2 and killed == [] and "DIFFERENT" in out,
       out[-400:])
    rc, killed, out = run(["680", "--reason", "owner", "--why", "x"], table([runner]), environ=planted18)
    ck("... and the owner reason still does not reach it", rc == 2 and killed == [], out[-400:])

    # The duplicate-launch scan: a launch refuses while a live launcher or seat child already runs
    # its prompt file (or resumes its session), naming each PID and the reap command.
    prompt = "C:/x/brief.md"
    rel_launcher = row(670, 7209, "bash.exe", codex % (".claude/scratch/j3/brief.md", "rel", "C:/x/rel"))
    resumer = row(671, 7210, "bash.exe", "bash /c/x/.claude/scripts/codex_proxy_sidecar.sh -m model-a -r sess-abc -l r1")
    resumed_seat = row(672, 7211, "claude.exe", seat_cmd + " --resume sess-xyz")
    prompt_seat = row(673, 7212, "claude.exe", seat_cmd)
    envs18.update({630: env18(S1, session=SID, fanout="fan-a"), 673: env18("launch-s3", parent=SID, prompt=prompt, seat=True),
                   672: env18("launch-s5", parent=SID, seat=True)})
    rc, killed, out = run(["live-launch", "--prompt", prompt], table([fan_launcher]), environ=planted18)
    ck_win("live-launch: a live launcher carrying the prompt file refuses (3), naming its pid and the reap command",
       rc == 3 and "630" in out and "reap.py 630" in out and "launch=%s" % S1 in out and killed == [], out[-600:])
    rc, killed, out = run(["live-launch", "--prompt", "C:/x/other.md"], table([fan_launcher]), environ=planted18)
    ck_win("live-launch: another prompt file proceeds (0)", rc == 0 and "630" not in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", str(reap.REPO / ".claude/scratch/j3/brief.md")],
                     table([rel_launcher]), environ=planted18)
    ck_win("live-launch: a relative -f resolves against the repo", rc == 3 and "670" in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", "c:\\X\\Brief.md"], table([fan_launcher]), environ=planted18)
    ck_win("live-launch: path case and separators are normalized", rc == 3 and "630" in out, out[-400:])
    rc, _, out = run(["live-launch", "--resume", "sess-abc"], table([resumer]), environ=planted18)
    ck_win("live-launch: a resume of a session a live launcher resumes refuses", rc == 3 and "671" in out, out[-400:])
    rc, _, out = run(["live-launch", "--resume", "sess-xyz"], table([resumed_seat]), environ=planted18,
                     sessions={672: "sess-xyz"})
    ck_win("live-launch: a resume of a session a live seat child runs refuses", rc == 3 and "672" in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt], table([prompt_seat]), environ=planted18)
    ck_win("live-launch: an orphaned seat child carrying the prompt refuses, and its stop command is orphan",
       rc == 3 and "673" in out and "reap.py 673 --reason orphan" in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--self", "630"], table([fan_launcher]), environ=planted18)
    ck_win("live-launch: the launch's own process is never its duplicate", rc == 0, out[-400:])
    child_of_self = row(631, 630, "bash.exe", fan_launcher["cmd"])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--self", "631"], table([fan_launcher, child_of_self]),
                     environ=planted18)
    ck_win("live-launch: nor is an ancestor of it (the re-exec stub, the -X wrapper)", rc == 0, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--fanout", "fan-a"], table([fan_launcher]),
                     environ=planted18)
    ck_win("live-launch: a sibling job of the same fan-out is not a duplicate", rc == 0, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--fanout", "fan-b"], table([fan_launcher]),
                     environ=planted18)
    ck_win("live-launch: another fan-out's job is", rc == 3, out[-400:])
    # The key is the JOB (its -l label, its -R record) on the shared prompt: an A/B shares one frozen brief
    # across arms on purpose, while a relaunch of the same job is still a duplicate.
    rc, _, out = run(["live-launch", "--prompt", prompt, "--label", "s2", "--record", "C:/x/s2.record.json"],
                     table([fan_launcher]), environ=planted18)
    ck_win("live-launch: another job on the same prompt (own label and record) is not a duplicate", rc == 0, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--label", "s1", "--record", "C:/x/new.record.json"],
                     table([fan_launcher]), environ=planted18)
    ck_win("live-launch: the same label on the same prompt is a duplicate", rc == 3 and "630" in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--label", "s2", "--record", "C:/x/s1.record.json"],
                     table([fan_launcher]), environ=planted18)
    ck_win("live-launch: the same record on the same prompt is a duplicate", rc == 3 and "630" in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", "C:/x/other.md", "--label", "s1"], table([fan_launcher]),
                     environ=planted18)
    ck_win("live-launch: the same label on another prompt is another job", rc == 0, out[-400:])
    labeled_seat = row(674, 7214, "claude.exe", seat_cmd)
    envs18[674] = env18("launch-s4", parent=SID, prompt=prompt, label="seat-lbl", seat=True)
    rc, _, out = run(["live-launch", "--prompt", prompt, "--label", "seat-lbl"], table([labeled_seat]), environ=planted18)
    ck_win("live-launch: an orphaned seat child of the same label refuses", rc == 3 and "674" in out, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--label", "other-job"], table([labeled_seat]), environ=planted18)
    ck_win("live-launch: an orphaned seat child of another label does not", rc == 0, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--label", "other-job"], table([prompt_seat]), environ=planted18)
    ck_win("live-launch: a seat child carrying no label cannot be matched to a job", rc == 0, out[-400:])
    # A launcher re-execs from a snapshot copy whose Windows block lacks the ids; its MSYS block has them.
    snap = row(632, 7213, "bash.exe", codex.replace("scripts/codex", "snap/codex") % ("C:/x/brief.md", "s1", "C:/x/s1"))
    peb_bare = lambda pid: b"PATH=/usr/bin\0" if pid == 632 else b""  # noqa: E731
    msys_ids = lambda pid: env18(S1, session=SID, fanout="fan-a") if pid == 632 else b""  # noqa: E731
    rc, _, out = run(["live-launch", "--prompt", prompt, "--fanout", "fan-a"], table([snap]),
                     environ=planted18, peb=peb_bare, msys=msys_ids)
    ck_win("live-launch: a sibling's snapshot re-exec, ids only in its MSYS block, is not a duplicate", rc == 0, out[-400:])
    rc, _, out = run(["live-launch", "--prompt", prompt, "--fanout", "fan-b"], table([snap]),
                     environ=planted18, peb=peb_bare, msys=msys_ids)
    ck_win("... while another fan-out's snapshot re-exec is", rc == 3 and "632" in out, out[-400:])
    # Tool shells predate the launch-id export and can sit outside the Windows ancestry chain.
    with tempfile.TemporaryDirectory(prefix="reap_direct_") as td:
        record = Path(td, "direct.json")
        other_record = Path(td, "other.json")
        Path(str(record) + ".pid").write_text("launch=direct-own winpid=680 pid=1000\n", encoding="utf-8")
        Path(str(other_record) + ".pid").write_text("launch=direct-other winpid=681 pid=1001\n", encoding="utf-8")
        direct_cmd = ('bash ".claude/scripts/codex_proxy_sidecar.sh" -m model-a -f %s '
                      '-l a8f-direct -R %s -e low -G survey -P stream') % (prompt, record.as_posix())
        wrappers = [
            row(35000, 7300, "bash.exe", r'"C:\Program Files\Git\bin\..\usr\bin\bash.exe" -c "source /c/Users/x/.claude/shell-snapshots/snapshot-bash-test.sh; ' + direct_cmd + '"'),
            row(62764, 7301, "bash.exe", r'"C:\Program Files\Git\bin\bash.exe" -c "source /c/Users/x/.claude/shell-snapshots/snapshot-bash-test.sh; ' + direct_cmd + '"'),
        ]
        own_launcher = row(680, 7302, "bash.exe", direct_cmd)
        scan = ["live-launch", "--prompt", prompt, "--self", "680", "--launch", "direct-own"]
        rc, killed, out = run(scan, table(wrappers + [own_launcher]))
        ck_win("live-launch: both own -c tool wrappers are skipped by their record's launch id",
           rc == 0 and killed == [], f"rc={rc}\n{out[-1000:]}")
        for peer_record in (other_record, record):
            second = row(681, 7303, "bash.exe", direct_cmd.replace(record.as_posix(), peer_record.as_posix()))
            rc, killed, out = run(scan, table(wrappers + [own_launcher, second]))
            ck_win("live-launch: a second launcher still refuses, including a reused -R (%s)" % peer_record.name,
               rc == 3 and "pid=681 " in out and "pid=35000 " not in out and "pid=62764 " not in out
               and killed == [], f"rc={rc}\n{out[-1000:]}")
        second_seat = row(682, 7304, "claude.exe", seat_cmd)
        rc, killed, out = run(scan, table(wrappers + [own_launcher, second_seat]),
                              environ=lambda pid: env18("direct-first", prompt=prompt, seat=True) if pid == 682 else b"")
        ck_win("live-launch: a prior seat still refuses when the new launch reuses its record",
           rc == 3 and "pid=682 " in out and "pid=35000 " not in out and "pid=62764 " not in out
           and killed == [], f"rc={rc}\n{out[-1000:]}")
        different_wrapper = row(683, 7305, "bash.exe", wrappers[0]["cmd"].replace(record.as_posix(), other_record.as_posix()))
        rc, _, out = run(scan, table([own_launcher, different_wrapper]))
        ck_win("live-launch: a -c wrapper with a different -R for the same prompt refuses",
           rc == 3 and "pid=683 " in out, f"rc={rc}\n{out[-600:]}")
        for stamp in (None, "garbage\n", "launch=direct-other pid=1001\n"):
            pidfile = Path(str(record) + ".pid")
            if stamp is None:
                pidfile.unlink()
            else:
                pidfile.write_text(stamp, encoding="utf-8")
            rc, _, out = run(scan, table(wrappers + [own_launcher]))
            ck_win("live-launch: own-record wrappers without this launch's id still refuse (%r)" % stamp,
               rc == 3 and "pid=35000 " in out and "pid=62764 " in out, f"rc={rc}\n{out[-600:]}")

    rc, _, out = run(["live-launch", "--prompt", prompt], {}, environ=planted18)
    ck("live-launch: an unreadable process table is unknown (4), never a refusal", rc == 4, out[-400:])

    # The owner check reads the transcript where THIS session's login writes it: a session on a second
    # login (CLAUDE_CONFIG_DIR) keeps its transcripts under that login, not under ~/.claude.
    probe = "import sys; sys.path.insert(0, %r); import reap; print(reap.PROJECTS_ROOT)" % str(HERE.parent / "tools")
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ, CLAUDE_CONFIG_DIR=td)
        got = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True)
        want = os.path.normcase(os.path.normpath(os.path.join(td, "projects")))
        ck("a second login's session reads its transcripts under that login's projects dir",
           os.path.normcase(os.path.normpath(got.stdout.strip())) == want, (got.stdout + got.stderr)[-300:])
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
    got = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True)
    ck("... and the default login still reads ~/.claude/projects",
       os.path.normcase(os.path.normpath(got.stdout.strip()))
       == os.path.normcase(os.path.normpath(os.path.expanduser("~/.claude/projects"))), (got.stdout + got.stderr)[-300:])

    # A login's session registry is found where core names the default login and CLAUDE_CONFIG_DIR and the model
    # registry declares each seat login, not by a home glob; the case reads none of this machine's real logins.
    with tempfile.TemporaryDirectory() as td:
        home, config, declared, undeclared = (Path(td, n) for n in ("home", "config", "declared", ".claude-stale"))
        for folder in (home / ".claude", config, declared, undeclared):
            (folder / "sessions").mkdir(parents=True)
        saved_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR")}
        os.environ.update(HOME=str(home), USERPROFILE=str(home), CLAUDE_CONFIG_DIR=str(config))
        real_read, real_find = model_registry._read_registry, model_registry.find_registry
        model_registry._read_registry = lambda target: {"transports": {
            "second": {"configDir": str(declared)}, "dup": {"configDir": str(config)},
            "gone": {"configDir": str(Path(td, "absent"))}}}
        model_registry.find_registry = lambda: Path(__file__)
        try:
            got = REAL_SESSION_REGISTRY_DIRS()
        finally:
            model_registry._read_registry, model_registry.find_registry = real_read, real_find
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        want = [home / ".claude" / "sessions", config / "sessions", declared / "sessions"]
        ck("session_registry_dirs reads the default login, CLAUDE_CONFIG_DIR and each declared login once by "
           "resolved path, and only those that exist",
           [os.path.normcase(str(p)) for p in got] == [os.path.normcase(str(p)) for p in want], str(got))

    # 9. a stop the session orders is remembered in its hook state (sidecar_stopped_launches), so the session
    #    watcher reads that job's end as the session's own: the launch id lands only after a kill lands, once.
    L1, L2 = "launch-stop-l1", "launch-stop-l2"

    def launch_env(launch):
        return b"PATH=/usr/bin\0SIDECAR_LAUNCH_ID=" + launch.encode() + b"\0"

    def planted(pairs):
        return lambda pid: pairs.get(pid, b"")

    def stop_case(name):
        folder = tempfile.mkdtemp(prefix="reap_stop_%s_" % name, dir=SCRATCH)
        os.environ["HARNESS_HOOK_STATE_DIR"] = folder
        return Path(folder) / (SID[:8] + ".json")

    def stopped_of(path):
        return json.loads(path.read_text(encoding="utf-8")).get("sidecar_stopped_launches") if path.exists() else None

    launcher_env = {102: launch_env(L1), 103: launch_env(L1)}
    path = stop_case("owner")
    rc, killed, out = run(["102", "--why", "x"], table(), environ=planted(launcher_env))
    ck("an owner stop of a launcher records its launch id once its kill lands",
       rc == 0 and 102 in killed and stopped_of(path) == [L1], f"rc={rc} killed={killed} state={stopped_of(path)}\n{out[-300:]}")

    # 7. control first: the same real stop records, so each refusal below is judged against a stop that lands.
    path = stop_case("control")
    rc, killed, out = run(["102", "--why", "x"], table(), environ=planted(launcher_env))
    ck("7. control: the same real stop records its launch id", 102 in killed and stopped_of(path) == [L1],
       f"killed={killed} state={stopped_of(path)}\n{out[-300:]}")
    path = stop_case("dry")
    rc, killed, out = run(["102", "--why", "x", "--dry-run"], table(), environ=planted(launcher_env))
    ck("--dry-run records no stop", killed == [] and stopped_of(path) is None, f"killed={killed} state={stopped_of(path)}")

    path = stop_case("refused")
    rc, killed, out = run(["102", "--reason", "duplicate", "--why", "no twin here"], table(), environ=planted(launcher_env))
    ck("a refused-unjustified stop records no stop", rc == 2 and killed == [] and stopped_of(path) is None, out[-300:])
    path = stop_case("foreign")
    peer_env = {901: b"CLAUDE_CODE_SESSION_ID=11111111-2222-3333-4444-555555555555\0SIDECAR_LAUNCH_ID=" + L2.encode() + b"\0"}
    rc, killed, out = run(["901", "--why", "x"], table(), environ=planted(peer_env))
    ck("a refused-foreign stop records no stop", rc == 2 and killed == [] and stopped_of(path) is None, out[-300:])
    path = stop_case("failed")
    rc, killed, out = run(["102", "--why", "x"], table(), environ=planted(launcher_env), kill_ok=False)
    ck("a kill-failed stop records no stop", rc == 2 and stopped_of(path) is None, f"rc={rc}\n{out[-300:]}")

    path = stop_case("seat")
    rc, killed, out = run(["103", "--why", "x"], table(), environ=planted({103: launch_env(L1) + SEAT_TAG}))
    ck("a seat child carrying a launch id records that id", 103 in killed and stopped_of(path) == [L1],
       f"killed={killed} state={stopped_of(path)}\n{out[-300:]}")
    path = stop_case("bare")
    rc, killed, out = run(["101", "--why", "x"], table(), environ=planted({}))
    ck("a process with no launch id records no stop", 101 in killed and stopped_of(path) is None,
       f"killed={killed} state={stopped_of(path)}")
    path = stop_case("twice")
    for _ in range(2):
        run(["102", "--why", "x"], table(), environ=planted(launcher_env))
    ck("the same launch id stopped twice is listed once", stopped_of(path) == [L1], f"state={stopped_of(path)}")
    os.environ["HARNESS_HOOK_STATE_DIR"] = HOOK_STATE

    # --- the read-only ownership report. A session may be named only where the target's own tags or
    # the returned chain carry it; `unknown` is a result, and no case here may kill anything.
    peer_sid = "11111111-2222-3333-4444-555555555555"
    grandchild = (row(104, 100, "python.exe", "python scoring/index_build.py"),)

    def inspect(extra=(), argv=None, environ=None, cpu=None, session=True, sessions=None):
        seq = iter(cpu or [])
        reap.cpu_tree_seconds = lambda pid: next(seq, None)
        reap._cpu_sleep = lambda seconds: None
        env = environ or (lambda pid: b"")
        who = None if session else {"CLAUDE_PID": "", "CLAUDE_CODE_SESSION_ID": ""}
        return run(argv or ["inspect", "104"], table(extra), env=who, environ=env, peb=env, sessions=sessions)

    rc, killed, out = inspect(grandchild, cpu=[4.0, 5.0], argv=["inspect", "104", "--sample", "1"])
    ck("inspect: a benchmark grandchild is MINE, by its chain to this session's host",
       rc == 0 and killed == [] and "owner: MINE" in out and "43144 claude.exe" in out
       and "104 python.exe" in out, f"rc={rc} killed={killed}\n{out[-600:]}")
    ck("inspect: the sample reports CPU percent over the window", "100% of one core" in out, out[-300:])

    rc, killed, out = inspect(argv=["inspect", str(SESSION_PID)])
    ck("inspect: the caller's own session host is MINE, not a peer",
       rc == 0 and "owner: MINE" in out and "PEER" not in out, out[-400:])

    own_tag = {555: b"SIDECAR_PARENT_SESSION_ID=" + SID.encode() + b"\0SIDECAR_LAUNCH_ID=L555\0"}
    rc, killed, out = inspect((row(555, 999, "python.exe", "python search_server.py"),),
                              environ=lambda pid: own_tag.get(pid, b""), argv=["inspect", "555"])
    ck("inspect: a dead launcher leaves its child MINE by the surviving sidecar tag",
       rc == 0 and killed == [] and "owner: MINE" in out and "parent 999 is gone" in out, out[-600:])

    peer_tag = {600: b"SIDECAR_PARENT_SESSION_ID=" + peer_sid.encode() + b"\0"}
    rc, killed, out = inspect((row(600, 999, "python.exe", "python search_server.py"),),
                              environ=lambda pid: peer_tag.get(pid, b""), argv=["inspect", "600"])
    ck("inspect: a peer's own sidecar tag is PEER, naming that session",
       rc == 0 and "owner: PEER" in out and peer_sid[:8] in out, out[-600:])

    no_sid = {601: b"SIDECAR_PARENT_SESSION_ID=" + peer_sid.encode() + b"\0"}
    rc, killed, out = inspect((row(601, 999, "python.exe", "python search_server.py"),),
                              environ=lambda pid: no_sid.get(pid, b""), argv=["inspect", "601"],
                              session=False)
    ck("inspect: with no session id to compare, a tagged session stays UNKNOWN",
       rc == 0 and "owner: UNKNOWN" in out and peer_sid[:8] in out and "owner: PEER" not in out,
       out[-600:])

    rc, killed, out = inspect((row(104, 900, "python.exe", "python scoring/index_build.py"),),
                              argv=["inspect", "104"])
    ck("inspect: a peer is named only together with its ancestry chain",
       rc == 0 and "owner: PEER" in out and "pid 900" in out and peer_sid[:8] in out, out[-600:])

    # A real interactive host carries a bare command line and a registry row: the row, not the text, names its session.
    bare_peer = row(920, 1, "claude.exe", r'"C:\Users\x\.local\bin\claude.exe"')
    rc, killed, out = inspect((bare_peer, row(921, 920, "python.exe", "python mystery.py")), argv=["inspect", "921"],
                              sessions={920: peer_sid})
    ck("inspect: an untagged child of a peer's registered bare host is PEER, naming that session (R2a)",
       rc == 0 and "owner: PEER" in out and "pid 920" in out and peer_sid[:8] in out, out[-600:])
    registry = plant_registry({920: peer_sid})
    reap.session_registry_dirs = lambda: [registry]
    chain = table([bare_peer, row(922, 920, "bash.exe", "bash"), row(923, 922, "python.exe", "python x.py"),
                   row(924, 1, "python.exe", "python y.py")])
    with reap.invocation():
        above, none_above = reap.host_above(chain, 923), reap.host_above(chain, 924)
    ck("host_above: the nearest live registered pid above, stepping over an unregistered ancestor; None when no "
       "registered pid sits above (R2c)", above == [(920, {peer_sid})] and none_above == [], "%r %r" % (above, none_above))

    rc, killed, out = inspect((row(700, 999, "python.exe", "python mystery.py"),), argv=["inspect", "700"])
    ck("inspect: insufficient evidence is UNKNOWN, never a peer label",
       rc == 0 and "owner: UNKNOWN" in out and "PEER" not in out, out[-600:])

    rc, killed, out = inspect(grandchild, cpu=[4.0, 5.0], argv=["inspect", "104", "--json", "--sample", "1"])
    try:
        report = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        report = {}
    ck("inspect --json returns the report a status surface can consume",
       report.get("verdict") == "mine" and (report.get("chain") or [{}])[0].get("pid") == 100
       and (report.get("cpu") or {}).get("percentOneCore") == 100.0, out[-600:])

    rc, killed, out = inspect(argv=["inspect", "4242"])
    ck("inspect: a pid absent from the table is reported, not crashed on",
       rc == 3 and "not in the process table" in out, out[-300:])

    # A recorded parent that started after its child holds a reused number: the parent is gone.
    reused = [row(5000, 4, "bash.exe", "bash x.sh"), row(5001, 5000, "node.exe", "node work.js")]
    reused[0]["start"], reused[1]["start"] = "2026-01-02 00:00:00", "2026-01-01 00:00:00"
    with reap.invocation():
        ok, why = reap.orphan_evidence({r["pid"]: r for r in reused}, 5001)
    ck("orphan: a live process that started after the target under its parent pid is no parent",
       ok and why == "parent 5000 is gone", f"ok={ok} why={why!r}")

    # end-seat: a seat member whose parent pid was reused by another seat member is its own root, or nothing stops it.
    tbl = {p: row(p, pp, n, c) for p, pp, n, c in (
        (7401, 4, "claude.exe", "claude.exe -p --model x"), (7402, 7401, "node.exe", "node old.js"))}
    tbl[7401]["start"], tbl[7402]["start"] = "2026-01-02 00:00:00", "2026-01-01 00:00:00"
    rc, killed, out = run(["end-seat", "L1"], tbl, peb=lambda pid: b"SIDECAR_SEAT_LAUNCH_ID=L1\0")
    ck("end-seat stops a seat member whose parent pid another seat member now holds",
       rc == 0 and sorted(killed) == [7401, 7402], f"rc={rc} killed={killed} out={out!r}")

    # taskkill exits nonzero for a target that already ended: the process list decides, with no tasklist spawn.
    real_run = reap.subprocess.run
    for gone, want, name in ((True, True, "a nonzero taskkill whose target is gone is a kill"),
                             (False, False, "a nonzero taskkill whose target still runs is a failure")):
        def planted_run(cmd, *a, gone=gone, **k):
            if cmd[0] == "taskkill":
                return subprocess.CompletedProcess(cmd, 128, "", "ERROR: The process \"77\" not found.")
            raise AssertionError("only taskkill is spawned, got %r" % (cmd,))
        reap.subprocess.run = planted_run
        real_listing = reap._win_processes.listing
        reap._win_processes.listing = lambda gone=gone: [(4, 0, "System")] + ([] if gone else [(77, 4, "bash.exe")])
        try:
            got = REAL_TASKKILL(77)
        finally:
            reap.subprocess.run, reap._win_processes.listing = real_run, real_listing
        ck(name, got is want, f"got={got}")

    err = io.StringIO()
    with redirect_stderr(err):
        rc, killed, out = run(["101", "--reason", "stalled", "--why", "x"], table())
    ck("a refusal missing the reason's evidence states accepts: and example: on stderr",
       rc == 2 and killed == [] and "accepts:" in err.getvalue() and "example:" in err.getvalue(),
       err.getvalue()[-400:])

    err = io.StringIO()
    with redirect_stderr(err):
        rc, killed, out = run(["999999", "--reason", "stalled", "--why", "x"], table())
    ck("a refusal on an observed fact (process gone) prints its verdict without accepts: or example:",
       rc == 2 and killed == [] and "REFUSED" in out and "accepts:" not in err.getvalue()
       and "example:" not in err.getvalue(), out[-200:] + err.getvalue()[-300:])

    # 19. the class the census could see but not prove (2026-11-10): a dead session's pane watcher
    #     under a bash wrapper that is still alive. The owner's transcript is in this project; the
    #     machine's MCP servers also carry the dead id and must not read as a live host.
    D = "deaddead-1111-2222-3333-444444444444"
    O = "0ther000-aaaa-bbbb-cccc-dddddddddddd"
    L = "11111111-2222-3333-4444-555555555555"
    PANE = ('"C:\\Program Files\\Git\\bin\\bash.exe" -c "source /c/x/.claude/shell-snapshots/snap-b.sh '
            '2>/dev/null || true && eval \'python3 .claude/tools/watch_records.py --pane\' < /dev/null"')
    # A live, unregistered bash under a gone parent holds the wrapper: case 19 pins that a live parent refuses
    # unless the dead-leftover proof holds, and no registered host sits above it.
    wrapper_parent = row(8501, 9999, "bash.exe", "bash")
    wrapper = row(501, 8501, "bash.exe", PANE)
    watcher = row(502, 501, "python3.exe", "python3 .claude/tools/watch_records.py --pane")
    dead_mcp = row(503, 9999, "python.exe", "python C:/x/semantic-search-mcp.py")
    live_host = row(910, 1, "claude.exe", '"C:\\Users\\x\\.local\\bin\\claude.exe"')
    dead_env = {501: env18(session=D), 502: env18(session=D), 503: env18(session=D)}
    sess = {SESSION_PID: SID, 910: L}
    dead_table = table([wrapper_parent, wrapper, watcher, dead_mcp, live_host])
    rc, killed, out = run(["501", "--reason", "orphan", "--dry-run"], dead_table,
                          environ=lambda pid: dead_env.get(pid, env18()), sessions=sess,
                          extra_transcripts={"C--x-{{PROJECT_NAME}}": [D]})
    ck("a dead session's leftover under a live wrapper is proven orphan (dry-run)",
       rc == 0 and killed == [] and "DRY 501" in out, out[-500:])

    # the same shape, owner transcript in ANOTHER project: controlled by that project, not us
    other_env = {521: env18(session=O)}
    other_wrapper = row(521, 9999, "bash.exe", PANE)
    rc, killed, out = run(["521", "--reason", "orphan", "--dry-run"], table([other_wrapper]),
                          environ=lambda pid: other_env.get(pid, b""), sessions=sess,
                          extra_transcripts={"C--y-OtherProject": [O]})
    ck("another project's dead leftover is refused", rc == 2 and killed == [] and "DRY" not in out, out[-400:])

    # a live session's process: its host's registry row names the session, so it is untouched
    peer_env = {511: env18(session=L)}
    peer_wrapper = row(511, 9999, "bash.exe", PANE)
    rc, killed, out = run(["511", "--reason", "orphan", "--dry-run"], table([peer_wrapper, live_host]),
                          environ=lambda pid: peer_env.get(pid, b""), sessions=sess,
                          extra_transcripts={"C--x-{{PROJECT_NAME}}": [L]})
    ck("a live session's pane watcher is never stopped", rc == 2 and killed == [] and "DRY" not in out, out[-400:])

    # Compare the explicit leftover proof with the listing on the same inputs.
    S4_KEY, S4_LAUNCH = "C--x-{{PROJECT_NAME}}", "launch-s4-dead"
    s4_pane = row(560, 9999, "bash.exe", PANE)
    s4_launcher = row(563, 7208, "bash.exe", codex % ("C:/x/b4.md", "s4", "C:/x/s4"))

    def judge(target, envs, sess=None, others=(), transcripts=(D,), other_project=()):
        """(explicit proof held, listing status or None) for `target` over this table. `envs` maps pid to block."""
        reap.PROJECTS_ROOT = plant_transcript([owner_row("carry on")])
        for key, ids in ((S4_KEY, transcripts), ("C--y-OtherProject", other_project)):
            (reap.PROJECTS_ROOT / key).mkdir(exist_ok=True)
            for each in ids:
                (reap.PROJECTS_ROOT / key / (each + ".jsonl")).write_text("{}\n", encoding="utf-8")
        reap.session_registry_dirs = lambda: [plant_registry({SESSION_PID: SID, 900: PEER_SID, **(sess or {})})]
        reap.environ_of = lambda pid: envs.get(pid, env18())
        reap.launch_environ = reap.environ_of
        reap.msys_environ = lambda pid: b""
        reap.process_exited = lambda pid, start: False
        tbl = table([target, *others])
        with reap.invocation(SID, S4_KEY):
            explicit = reap.leftover_check(tbl, target["pid"], SID)[0]
            listed = {f["pid"]: f["status"] for f in reap.leftover_findings(tbl, sid=SID, project_key=S4_KEY)}
        return bool(explicit), listed.get(target["pid"])
    s4_host = row(910, 1, "claude.exe", '"C:\\Users\\x\\.local\\bin\\claude.exe"')
    s4_blind = row(911, 1, "claude.exe", '"C:\\Users\\x\\.local\\bin\\claude.exe"')
    s4_child = row(912, 911, "python.exe", "python carrier.py")
    s4_cases = (
        ("no owner session", s4_pane, {560: env18()}, {}, (False, None)),
        ("owner is this session", s4_pane, {560: env18(session=SID)}, {}, (False, None)),
        ("a live host serves the owner", s4_pane, {560: env18(session=D)}, {"sess": {910: D}, "others": [s4_host]},
         (False, "live")),
        ("an unreadable host leaves the owner unknown", s4_pane, {560: env18(session=D), 912: env18(session=L)},
         {"others": [s4_blind, s4_child]}, (False, "unproven")),
        ("the owner's transcript is in another project", s4_pane, {560: env18(session=D)},
         {"transcripts": (), "other_project": (D,)}, (False, "other-project")),
        ("a live launcher of the target's launch", s4_pane, {560: env18(S4_LAUNCH, session=D),
                                                            563: env18(S4_LAUNCH, session=D)},
         {"others": [s4_launcher]}, (False, "unproven")),
        ("the owner's transcript is in no project: the explicit path proves it, the listing does not", s4_pane,
         {560: env18(session=D)}, {"transcripts": ()}, (True, "unproven")),
        ("a dead parent session owns the leftover despite its other live tag", s4_pane,
         {560: env18(session=L, parent=D)}, {}, (True, "dead")))
    for label, target, envs, kw, want in s4_cases:
        got = judge(target, envs, **kw)
        ck("one decider: " + label, got == want, "got %r want %r" % (got, want))

    # VD5: a dead session's launcher is its own launch's orphan, never a leftover: the listing no longer calls it dead.
    s4_dead_launcher = row(570, 7209, "bash.exe", codex % ("C:/x/b5.md", "s5", "C:/x/s5"))
    got = judge(s4_dead_launcher, {570: env18("launch-s5", session=D)})
    ck("a dead session's launcher is unproven in the listing, as the explicit path already refuses it (VD5)",
       got == (False, "unproven"), repr(got))
    got = judge(s4_dead_launcher, {570: env18("launch-s5", session=D)}, sess={910: D}, others=[s4_host])
    ck("... while a live session's launcher stays live: the owner is judged before the launcher fact",
       got == (False, "live"), repr(got))

    # VD6: a target below a live registered pid is that session's work, whatever session its own tags carry:
    # a live host's processes from before its `/clear` still name the old id.
    s4_under = row(580, 910, "bash.exe", PANE)
    got = judge(s4_under, {580: env18(session=D)}, sess={910: L}, others=[s4_host])
    ck("below a live registered host a dead owner's process is no leftover: explicit refuses, the listing says live (VD6)",
       got == (False, "live"), repr(got))
    rc, killed, out = run(["580", "--reason", "orphan", "--dry-run"], table([s4_host, s4_under]),
                          environ=lambda pid: env18(session=D) if pid == 580 else b"", sessions={910: L},
                          extra_transcripts={S4_KEY: [D]})
    ck("--reason orphan refuses a process below a live registered host, naming that host (VD6)",
       rc == 2 and killed == [] and "DRY" not in out and "910" in out, "rc=%s\n%s" % (rc, out[-300:]))

    # 19c. a host is the claude executable, never an argument ending in `claude` (2026-11-28: a floor_replay judge,
    #      `python.exe ...\floor_replay.py --judge ...\.claude`, read as an interactive host; its git child carried
    #      a live session's id, so every dead session read unknown and the handoff digest adopted nothing).
    #      The control keeps the fail-closed branch: an unregistered claude.exe with such a child is unknown.
    tool = r"C:\x\pp\.claude\tools\floor_replay.py"
    reap.launch_environ = lambda pid: env18(session=L) if pid == 601 else b""
    reap.session_registry_dirs = lambda: [plant_registry(sess)]

    def live_beside(name, cmd, session):
        """`session`'s verdict with one unregistered `name` process beside this session, its git child carrying
        L's id; one invocation each, since the verdict is cached per invocation."""
        reap.launch_environ = lambda pid: env18(session=L) if pid == 601 else b""
        with reap.invocation(SID, "C--x-{{PROJECT_NAME}}"):
            return reap.session_live({SESSION_PID: table()[SESSION_PID], 600: row(600, 1, name, cmd),
                                      601: row(601, 600, "git.exe", "git status")}, session)
    argument = live_beside("python.exe", r"C:\x\python.exe %s --judge C:\x\pp\.claude" % tool, D)
    unknown = live_beside("claude.exe", r'"C:\Users\x\.local\bin\claude.exe"', D)
    ck("a process whose argument ends in `claude` is no host: a session with no host reads dead",
       argument is False, repr(argument))
    ck("an unregistered claude.exe whose child carries a session id keeps the dead session unknown",
       unknown is None, repr(unknown))

    # 19d. a host launched through node is still a host (an npm install: the shebang shows
    #      `node <bin>/claude ...`, the Windows shim runs `node ...\claude-code\cli.js ...`); a node script that
    #      merely sits under a `.claude` folder is not; with the seat tag a node-launched `-p` is a seat.
    def kind(name, cmd, env=b"PATH=x\0", registered=False):
        """host_kind of one planted process: its environment block and, when `registered`, a registry row."""
        reap.launch_environ = lambda pid: env
        reap.session_registry_dirs = lambda: [plant_registry({600: L} if registered else {})]
        with reap.invocation():
            return reap.host_kind({600: row(600, 1, name, cmd)}, 600)
    node_hosts = [("node", "node /usr/local/bin/claude --session-id abc"),
                  ("node", "node /usr/local/bin/claude"),
                  ("node.exe", r'"C:\Program Files\nodejs\node.exe" --no-warnings "C:\Users\x\AppData\Roaming\npm'
                               r'\node_modules\@anthropic-ai\claude-code\cli.js" --session-id abc'),
                  ("node.exe", "node.exe --no-warnings C:/Users/x/npm/node_modules/@anthropic-ai/claude-code/cli.js")]
    not_hosts = [("node.exe", r"node C:\x\pp\.claude\tools\replay.mjs --session-id abc"),
                 ("node.exe", r"node C:\x\pp\.claude")]
    ck("a claude host launched through node is a host; a node script under a .claude folder is not",
       [kind(n, c) for n, c in node_hosts] == ["host"] * 4 and [kind(n, c) for n, c in not_hosts] == [None, None],
       repr([kind(n, c) for n, c in node_hosts + not_hosts]))
    ck("a node-launched `-p` with the seat tag is a seat",
       kind("node", "node /usr/local/bin/claude -p hi", env=b"SIDECAR_SEAT_LAUNCH_ID=x\0") == "seat")
    ck("an unregistered node-launched host with a session-carrying child leaves that session unknown, so it is "
       "not gone (the node row keeps liveness coverage)",
       live_beside("node", "node /usr/local/bin/claude", D) is None)

    # 19e. the host floor reads facts: an image, a registry row, the node row; the seat tag alone makes a seat.
    #      Each of these was killable on text alone (VD1): a refusal names HOST, and a readable environment names the
    #      seat tag it lacks.
    desktop = row(932, SESSION_PID, "claude.exe", r'"C:\Users\x\AppData\Local\Claude\claude.exe" --type=renderer')
    flagged = row(933, SESSION_PID, "claude.exe", r'"C:\Users\x\.local\bin\claude.exe" --resume abc-123')
    untagged_p = row(934, SESSION_PID, "claude.exe", r'"C:\Users\x\.local\bin\claude.exe" -p "x"')
    blind_p = row(935, SESSION_PID, "claude.exe", r'"C:\Users\x\.local\bin\claude.exe" -p "x"')
    sid_p = row(936, SESSION_PID, "claude.exe", r'"C:\Users\x\.local\bin\claude.exe" -p --session-id ' + L)
    node_shim = row(937, SESSION_PID, "node.exe", r'"C:\Program Files\nodejs\node.exe" --no-warnings '
                    r'C:\Users\x\npm\node_modules\@anthropic-ai\claude-code\cli.js')
    node_slash = row(938, SESSION_PID, "node.exe", "node.exe C:/Users/x/npm/node_modules/@anthropic-ai/claude-code/cli.js")
    for label, victim, kw, token in (
            ("an unregistered claude.exe --type=renderer (a desktop-app helper)", desktop, {}, True),
            ("a registered interactive claude.exe --resume host with no seat tag", flagged, {"sessions": {933: L}}, True),
            ("a registered claude.exe -p with no seat tag", untagged_p, {"sessions": {934: L}}, True),
            ("a registered claude.exe -p --session-id with no seat tag (R3d)", sid_p, {"sessions": {936: L}}, False),
            ("an unregistered node-launched cli.js host, backslash form (R3a)", node_shim, {}, False),
            ("an unregistered node-launched cli.js host, slash form (R3a)", node_slash, {}, False)):
        rc, killed, out = run([str(victim["pid"])], table([victim]), **kw)
        ck("never-kill: " + label, rc == 2 and killed == [] and "HOST" in out
           and (not token or "SIDECAR_SEAT_LAUNCH_ID" in out), "rc=%s killed=%s" % (rc, killed) + out[-300:])
    rc, killed, out = run(["935"], table([blind_p]), environ=lambda pid: b"")
    ck("never-kill: a claude.exe -p whose environment cannot be read is a host, not a seat",
       rc == 2 and killed == [] and "HOST" in out, "rc=%s killed=%s\n%s" % (rc, killed, out[-300:]))

    # R3b: a target below a peer's registered bare interactive host, its environment readable and naming no session,
    # is the peer's: the registry row names the host, since a real host carries no `--session-id` text.
    rc, killed, out = run(["921"], table([bare_peer, row(921, 920, "python.exe", "python mystery.py")]),
                          sessions={920: peer_sid})
    ck("a process under a peer's registered bare host is refused NOT OWNED (R3b)",
       rc == 2 and killed == [] and "NOT OWNED" in out, "rc=%s killed=%s\n%s" % (rc, killed, out[-300:]))

    # R3e / R3f: the registry that declares seat logins is optional. A malformed one leaves liveness unknown; a
    # missing one leaves the default logins whole.
    class Malformed(model_registry.RegistryError):
        pass

    def broken():
        raise Malformed("planted malformed registry")
    real_logins, real_find = model_registry.login_dirs, model_registry.find_registry
    here_file = Path(__file__)
    reap.session_registry_dirs = REAL_SESSION_REGISTRY_DIRS
    model_registry.login_dirs, model_registry.find_registry = broken, lambda: here_file
    try:
        with reap.invocation():
            held = {600: row(600, 1, "claude.exe", "claude.exe")}
            outcome = [reap.session_host(held, D)[0], reap.host_kind(held, 600)]
    except Exception as ex:  # base: the RegistryError escapes
        outcome = ["raised %r" % ex]
    finally:
        model_registry.login_dirs, model_registry.find_registry = real_logins, real_find
    ck("a malformed model registry: session_host is unknown and host_kind decides by image and tag (R3e)",
       outcome == [None, "host"], repr(outcome))
    with tempfile.TemporaryDirectory() as home:
        (Path(home) / ".claude" / "sessions").mkdir(parents=True)
        (Path(home) / ".claude" / "sessions" / "600.json").write_text(json.dumps(plant_host(600, L)), encoding="utf-8")
        saved_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR")}
        os.environ.update(HOME=home, USERPROFILE=home)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        model_registry.find_registry = lambda: Path(home) / "absent_registry.json"
        try:
            with reap.invocation():
                live = reap.session_host({600: row(600, 1, "claude.exe", "claude.exe")}, L)[0]
            rc, killed, out = run(["100", "--dry-run"], table(), real_registry=True)
        except Exception as ex:  # base: `registry not found`
            live, rc, out = "raised %r" % ex, None, ""
        finally:
            model_registry.find_registry = real_find
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    ck("no model registry: a host registered in the default login reads live and main reaches its verdict (R3f)",
       live is True and rc == 0 and "DRY 100" in out, "live=%r rc=%r\n%s" % (live, rc, out[-300:]))
    with tempfile.TemporaryDirectory() as home:
        sessions = Path(home) / ".claude" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "600.json").write_text(json.dumps(plant_host(600, L)), encoding="utf-8")
        (sessions / "601.json").write_text("[601]", encoding="utf-8")
        saved_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR")}
        os.environ.update(HOME=home, USERPROFILE=home)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        model_registry.find_registry = lambda: Path(home) / "absent_registry.json"
        try:
            with reap.invocation():
                live = reap.session_host({600: row(600, 1, "claude.exe", "claude.exe")}, L)[0]
        except Exception as ex:  # before: a row holding a JSON list raised in the row reader
            live = "raised %r" % ex
        finally:
            model_registry.find_registry = real_find
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    ck("a client row that is valid JSON but not an object is skipped like an unparseable one; its siblings still count",
       live is True, "live=%r" % (live,))
    declared = {"transports": {"anthropic": {}, "second": {"configDir": "~/.claude-second"}}}
    got = [model_registry.login_dir(p) for p in model_registry.login_dirs(declared)]
    core = [model_registry.login_dir(p) for p in model_registry.core_logins()]
    ck("login_dirs starts with core_logins and adds each seat login (parity)",
       got[:len(core)] == core and model_registry.login_dir("~/.claude-second") in got, repr((got, core)))

    # Review fold: exercise the decisions on planted rows, never live targets.
    nested = row(900, 100, "claude.exe", "claude.exe")
    rc, killed, out = run(["901"], table([nested]), environ=lambda pid: env18(session=SID) if pid == 901 else env18())
    ck("F1: the nearer peer host beats outer ancestry and an inherited own tag",
       rc == 2 and not killed and PEER_SID[:8] in out, f"rc={rc} killed={killed}")
    rc, _, out = run(["inspect", "901"], table([nested]))
    ck("F1: inspect also names the nearer peer", rc == 0 and "owner: PEER" in out, out[-300:])
    own_inside = {910: row(910, 900, "claude.exe", "claude.exe"), 911: row(911, 910, "bash.exe", PANE)}
    with patch.object(reap, "session_registry_dirs", return_value=[plant_registry({900: PEER_SID, 910: SID})]):
        proof, foreign = reap.ownership(table(own_inside.values()), 911, 910, SID)
    ck("F1: the nearer own host beats the outer peer (K2: the caller's CLAUDE_PID is 910)", bool(proof) and not foreign,
       repr((proof, foreign)))

    sight = {910: row(910, 1, "claude.exe", "claude.exe"), 911: row(911, 910, "bash.exe", PANE)}
    # F8: a child's unreadable environment is evidence only while the child runs. The live table's snapshot holds
    # rows of processes that exited before their PEB was read, and those rows made a fresh session's liveness
    # unknown half the time (probe, 2026-11-28: 20 of 40 reads; every decider an exited bash child).
    for label, registry_rows, child_env, child_exited, verdict in (
            ("F2: an unreadable child leaves an unregistered Claude session unknown", {}, b"", False, (None, 910)),
            ("F8: an unreadable child that has exited proves no liveness", {}, b"", True, (False, None)),
            ("F2: a readable untagged child does not prove a live session", {}, env18(), False, (False, None)),
            ("F3: a reused pid's row must not hide a child of an unresolved session", {910: L},
             env18(session=D), False, (None, 910)),
            ("F3: a different row with no contradictory child tag keeps the negative control", {910: L},
             env18(session=L), False, (False, None))):
        with (patch.object(reap, "session_registry_dirs", return_value=[plant_registry(registry_rows)]),
              patch.object(reap, "launch_environ", return_value=child_env),
              patch.object(reap, "process_exited", return_value=child_exited), reap.invocation()):
            result = reap.session_host(sight, D)
        ck(label, result == verdict, repr(result))

    with patch.object(reap, "registered_sessions", return_value=None):
        try:
            ancestor = reap.host_above(table(), 901)
            stopped, _, _ = run(["901", "--dry-run"], table())
            inspected, _, report = run(["inspect", "901"], table())
            malformed_outcome = ancestor, stopped, inspected, "owner: UNKNOWN" in report
        except TypeError as exc:
            malformed_outcome = str(exc)
    ck("F4/F20: a malformed registry leaves inspect unknown and refuses explicit stop",
       malformed_outcome == (None, 2, 0, True), repr(malformed_outcome))
    with tempfile.TemporaryDirectory() as folder:
        broken_registry = Path(folder) / "models.json"
        broken_registry.write_bytes(b"\xff")
        with patch.object(model_registry, "find_registry", return_value=broken_registry):
            try:
                stopped, killed, _ = run(["901", "--dry-run"], table(), real_registry=True)
                outcome = stopped, killed
            except UnicodeError as exc:
                outcome = str(exc)
    ck("F4/F20: invalid UTF-8 in a real registry refuses stop", outcome == (2, []), repr(outcome))

    with (patch.object(reap, "session_registry_dirs", return_value=[plant_registry({920: PEER_SID}),
                                                                 plant_registry({920: SID})]), reap.invocation()):
        result = reap.host_above(chain, 923), reap.ownership(chain, 923, SESSION_PID, SID)
    ck("F16/VD7: ancestry keeps every login's session id, and a host that is not CLAUDE_PID is refused even when a "
       "row names this session", result[0] == [(920, {PEER_SID, SID})] and not result[1][0] and bool(result[1][1]),
       repr(result))

    protected = row(561, 9999, "claude.exe", "claude.exe --type=renderer")
    got = judge(protected, {561: env18(session=D)})
    rc, killed, _ = run(["561", "--reason", "orphan", "--dry-run"], table([protected]),
                        environ=lambda pid: env18(session=D) if pid == 561 else env18())
    ck("F6: a never-kill root is not a leftover on either path", got == (False, "infra") and rc == 2 and not killed,
       repr((got, rc, killed)))
    got = judge(s4_dead_launcher, {570: env18("launch-s5", session=D)}, transcripts=(), other_project=(D,))
    ck("F7: a dead foreign-project launcher stays other-project", got == (False, "other-project"), repr(got))

    with reap.invocation():
        try:
            reap.never_reason(table()[SESSION_PID])
        except TypeError:
            missing_table_rejected = True
        else:
            missing_table_rejected = False
    ck("F15: omitting the table cannot skip the host floor", missing_table_rejected)

    infra_cases = (
        ("node.exe", "node semantic-search-mcp.js"),
        ("node.exe", "node semantic-search-mcp.js --port 2"),
        ("node.exe", "node semantic-search-mcp.js --port 1"),
        ("python3", "python3 semantic-search/worker.py"),
        ("node.exe", "node --inspect=9229 C:/x/semantic-search/server.js"),
        ("python.exe", "python C:/x/semantic-search-mcp.py"),
        ("dotnet.exe", '"C:/Program Files/dotnet/dotnet.exe" C:/x/csharp-ls.dll'),
        ("pwsh.exe", 'pwsh -File "C:/Program Files/x/mcp_server.ps1"'),
        ("python.exe", "python tools/lsp-ls"),
    )
    for image, command in infra_cases:
        process = row(940, 1, image, command)
        ck("F8/F18/F22 parity: " + command, bool(reap.never_reason(process, {940: process})))
    quoted = row(940, 1, "bash.exe", 'bash -c "node semantic-search-mcp.js"')
    ck("F8/F18/F22: a non-interpreter quoting an MCP command is not infra",
       reap.never_reason(quoted, {940: quoted}) is None)
    # VD12 (plan S10): the LSP signature `-ls` matches where it ends a non-flag token's name or an option's value
    # after `=` (before an optional extension); a literal `-ls` flag is no server. The other signatures keep matching
    # any argument token.
    for label, command, infra in (("P4: a literal -ls flag", "node worker.js -ls --x", False),
                                  ("F1: an LSP script in an option value", "node --require=C:/tools/peer-ls.js worker.js",
                                   True),
                                  ("an LSP script as the option's next word", "node --require C:/tools/peer-ls.js", True),
                                  ("a flag carrying an MCP server name (control)", "node --require=mcp-shim worker.js",
                                   True),
                                  ("lua-ls named at the end of a token", "node C:/x/lua-ls", True)):
        process = row(940, 1, "node.exe", command)
        ck("VD12: %s is %sinfra" % (label, "" if infra else "not "),
           bool(reap.never_reason(process, {940: process})) is infra, command)

    # 20. `leftovers` stops nothing. A dead session's live launcher and its seat are NOT targeted
    #     here, and nothing can prove the pane shell's job is unwanted: the launch is built to
    #     outlive its session. The case starts its own two children (they expire on their own),
    #     runs the real listing, and asks the OS afterwards whether both still run.
    ck_win("leftovers lists a dead session's launcher and its seat and stops neither", *leftovers_stops_nothing())

    # 21. `end-seat <launch>` stops the seat by its tag, a process whose parent left the tree included; a dispatch
    #     server and a nested launch's launcher (with its own seat below it) are spared; another launch is untouched.
    seat_env = b"SIDECAR_SEAT_LAUNCH_ID=L1\0"
    tbl = {p: row(p, pp, n, c) for p, pp, n, c in (
        (7101, 4, "claude.exe", "claude.exe -p --model x"),
        (7102, 7101, "bash.exe", "bash -c python3 .claude/scripts/harness_tests.py --proofs-for x"),
        (7103, 7102, "python3.exe", "python3 .claude/scripts/harness_tests.py --proofs-for x"),
        (7110, 5, "python3.exe", "python3 -c sleep"),
        (7104, 7101, "claude-code-proxy.exe", "claude-code-proxy.exe"),
        (7105, 7101, "bash.exe", "bash .claude/scripts/anthropic_sidecar.sh -l nested"),
        (7106, 7105, "claude.exe", "claude.exe -p --model y"),
        (7200, 6, "claude.exe", "claude.exe -p --model z"))}
    envs = {7101: seat_env, 7102: seat_env, 7103: seat_env, 7110: seat_env, 7104: seat_env, 7105: seat_env,
            7106: b"SIDECAR_SEAT_LAUNCH_ID=L3\0", 7200: b"SIDECAR_SEAT_LAUNCH_ID=L2\0"}
    rc, killed, out = run(["end-seat", "L1"], tbl, peb=lambda pid: envs.get(pid, b""))
    ck("end-seat stops the seat by tag, sparing a dispatch server and a nested launch, leaving another launch",
       rc == 0 and sorted(killed) == [7101, 7102, 7103, 7110], f"rc={rc} killed={killed} out={out!r}")

    # 22. A job the seat detached under its own job id (a bench roster: REAP_JOB_ID; a nested launch's proxy:
    #     another SIDECAR_LAUNCH_ID) outlives the seat by design, so end-seat spares it with its subtree even
    #     though it inherited the seat tag. The seat and its shells still die, though they carry the job id
    #     the launcher itself inherited from a detached fan-out: that id is not theirs.
    own = b"SIDECAR_SEAT_LAUNCH_ID=L1\0SIDECAR_LAUNCH_ID=L1\0REAP_JOB_ID=job-fanout\0"
    tbl = {p: row(p, pp, n, c) for p, pp, n, c in (
        (7301, 4, "claude.exe", "claude.exe -p --model x"),
        (7302, 9, "bash.exe", "bash /c/arms/roster.sh --worker"),
        (7303, 7302, "bash.exe", "bash kick_off.sh campaign arm:1"),
        (7304, 8, "python.exe", "python.exe -m litellm --port 57454"),
        (7305, 7301, "bash.exe", "bash -c work/wait.sh"))}
    roster = b"SIDECAR_SEAT_LAUNCH_ID=L1\0SIDECAR_LAUNCH_ID=L1\0REAP_JOB_ID=roster:roster.sh\0"
    envs = {7301: own, 7305: own, 7302: roster, 7303: roster,
            7304: b"SIDECAR_SEAT_LAUNCH_ID=L1\0SIDECAR_LAUNCH_ID=C9\0REAP_JOB_ID=job-fanout\0"}
    rc, killed, out = run(["end-seat", "L1"], tbl, peb=lambda pid: envs.get(pid, b""),
                          env={"REAP_JOB_ID": "job-fanout"})
    ck("end-seat spares a job the seat detached under its own job id, with its subtree",
       rc == 0 and sorted(killed) == [7301, 7305], f"rc={rc} killed={killed} out={out!r}")

    # 23. One snapshot, one graph (plan S7a). Every route reads `snapshot()`, whose `ps -W` links build on the first
    #     graph read; a parsed view with no edge is an answer, an unreadable one is unknown (VD17). A child joins a stop
    #     tree only when every parent is inside it (VD9), and upward reads every chain (VD10).
    def ps_view(*links):
        """`ps -W` text whose MSYS rows link each (child winpid, parent winpid) pair."""
        lines = ["      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND"]
        for i, (child, parent) in enumerate(links):
            lines.append("  %d %d %d %d ? 197609 13:00:00 /usr/bin/bash" % (60000 + 2 * i, 60001 + 2 * i, 60001, child))
            lines.append("  %d 1 %d %d ? 197609 13:00:00 /usr/bin/bash" % (60001 + 2 * i, 60001, parent))
        return "\n".join(lines) + "\n"

    peer_join = lambda: table([dict(row(905, 901, "python.exe", "python peer_job.py", start="2026-09-15 14:05:00"),
                                    msys_ppid=101)])
    rc, killed, out = run(["100"], peer_join())
    ck("P2/VD9: a peer's child with an MSYS edge into the stop tree is not killed with it",
       rc == 0 and 905 not in killed and sorted(killed) == [100, 101, 102, 103], f"rc={rc} killed={killed}\n{out[-300:]}")
    rc, killed, out = run(["905", "--dry-run"], peer_join())
    ck("P2 control: the joined peer child itself is refused NOT OWNED", rc == 2 and "NOT OWNED" in out, out[-300:])

    S2 = "5e2e2e2e-0000-0000-0000-000000000000"
    seat_left = lambda: [row(991, 1, "claude.exe", "claude.exe -p x", start="2026-09-15 13:00:00"),
                         row(990, 8888, "python.exe", "python leftover.py", start="2026-09-15 13:30:00")]
    kw = dict(environ=lambda pid: {990: env18(session=D), 991: env18("L9", seat=True)}.get(pid, env18()),
              sessions={991: S2}, ps=ps_view((990, 991)), extra_transcripts={"C--x-{{PROJECT_NAME}}": [D]})
    rc, _, out = run(["leftovers"], table(seat_left()), **kw)
    listed = [line for line in out.splitlines() if "pid 990" in line]
    rc2, killed, out2 = run(["990", "--reason", "orphan", "--dry-run"], table(seat_left()), **kw)
    ck_msys("P2b/VD10: the listing reads the linked snapshot, so a leftover below a live seat is live, as on the "
            "explicit path", rc == 0 and not listed and rc2 == 2 and "991" in out2 and "REFUSED 990" in out2,
            f"listed={listed} rc2={rc2}\n{out2[-300:]}")

    rc, killed, out = run(["leftovers"], table(seat_left()), **dict(kw, ps=None))
    ck_msys("P2d/VD17: an unreadable ps -W view refuses the listing", rc == 2 and "ps -W" in out,
            f"rc={rc}\n{out[-300:]}")

    def gone_of(rows, ps, envs):
        reap.process_table = lambda: {r["pid"]: dict(r) for r in rows}
        reap.ps_text = lambda: ps
        reap.launch_environ = lambda pid: envs.get(pid, env18())
        reap.session_registry_dirs = lambda: [plant_registry({SESSION_PID: SID})]
        return reap.host_gone(D)

    host_child = [row(930, 1, "claude.exe", "claude.exe", start="2026-09-15 13:00:00"),
                  row(931, 8888, "bash.exe", "bash -c work", start="2026-09-15 13:10:00")]
    ck_msys("P2e/VD10: host_gone reads the linked snapshot: a child tied to an unregistered host only by ps -W keeps "
            "its session unknown", gone_of(host_child, ps_view((931, 930)), {931: env18(session=D)}) is False)
    ck_msys("VD17: host_gone over an unreadable ps -W view is False",
            gone_of(host_child, None, {931: env18(session=D)}) is False)

    seat_l1 = lambda: {p: row(p, pp, n, c) for p, pp, n, c in (
        (7101, 4, "claude.exe", "claude.exe -p --model x"), (7120, 7101, "bash.exe", "bash -c work"),
        (7500, 1, "bash.exe", "bash other.sh"))}
    seat_env = {7101: b"SIDECAR_SEAT_LAUNCH_ID=L1\0SIDECAR_LAUNCH_ID=L1\0"}
    joined = seat_l1()
    joined[7120]["msys_ppid"] = 7500
    rc, killed, out = run(["end-seat", "L1"], joined, peb=lambda pid: seat_env.get(pid, b""))
    ck("P15/VD9: end-seat leaves a member whose second parent sits outside the seat's tree",
       rc == 0 and killed == [7101], f"rc={rc} killed={killed} out={out!r}")
    rc, killed, out = run(["end-seat", "L1"], seat_l1(), peb=lambda pid: seat_env.get(pid, b""), ps=None)
    ck_msys("VD17: end-seat over an unreadable ps -W view stops nothing and exits 1",
            rc == 1 and killed == [], f"rc={rc} killed={killed} out={out!r}")

    rc, killed, out = run(["inspect", "104", "--sample", "0"], table(grandchild), ps=None)
    ck_msys("VD17: inspect over an unreadable ps -W view is UNKNOWN, never MINE from the Windows chain alone",
            rc == 0 and "owner: UNKNOWN" in out and "ps -W" in out, out[-400:])
    msys_child = (row(104, 8888, "python.exe", "python scoring/index_build.py", start="2026-09-15 14:10:00"),)
    rc, killed, out = run(["inspect", "104", "--sample", "0"], table(msys_child), ps=ps_view((104, 100)))
    ck_msys("W3: inspect's chain is the one traversal, so a child linked only by ps -W shows its msys link",
            rc == 0 and "100 bash.exe [msys]" in out and "owner: MINE" in out, out[-400:])

    prompt = "C:/x/j2/prompt.md"
    launch_pair = lambda: table([
        row(300, 1, "bash.exe", "bash -c bash .claude/scripts/anthropic_sidecar.sh -f %s -l job" % prompt),
        row(301, 8888, "bash.exe", "bash .claude/scripts/anthropic_sidecar.sh -f %s -l job" % prompt,
            start="2026-09-15 14:30:00")])
    rc, _, _ = run(["live-launch", "--prompt", prompt, "--self", "301", "--label", "job"], launch_pair(),
                   ps=ps_view((301, 300)))
    rc2, _, out2 = run(["live-launch", "--prompt", prompt, "--self", "301", "--label", "job"], launch_pair(),
                       ps=None)
    ck_msys("VD17: live-launch skips (4) over an unreadable ps -W view instead of naming its own wrapper a duplicate",
            rc == 0 and rc2 == 4, f"linked={rc} unreadable={rc2} {out2[-300:]}")

    # Arch F1: only the reaper's snapshot carries the `ps -W` state, and a table without one reads unknown, never
    # "the view parsed": a planted dict must meet the same fail-closed check a failed read does.
    ck("a plain-dict table's ps -W view reads unknown, never parsed",
       reap.links_unknown({1: row(1, 1, "bash.exe", "bash")}) is True)
    parsed, broken = reap.Snapshot({}), reap.Snapshot({})
    parsed.links, broken.links = True, False
    ck("a snapshot's parsed view answers parsed and its unreadable one answers unknown",
       reap.links_unknown(parsed) is False and reap.links_unknown(broken) is True)

    rc, killed, out = run(["980", "--dry-run"], table([
        row(980, SESSION_PID, "bash.exe", "bash .claude/scripts/anthropic_sidecar.sh -l j", start="2026-09-15 14:01:00"),
        row(981, 7777, "env.exe", "env.exe claude.exe -p", start="2026-09-15 14:01:01"),
        dict(row(982, 981, "claude.exe", "claude.exe -p x", start="2026-09-15 14:01:01"), msys_ppid=980)]),
        environ=lambda pid: {980: env18("launch-x", session=SID),
                             982: env18("launch-x", parent=SID, seat=True)}.get(pid, env18()))
    ck("P13/V17: a launcher's stop reaches its env.exe-hosted seat", rc == 0 and "982" in out, out[-400:])
    rc, killed, out = run(["81"], table([row(80, SESSION_PID, "bash.exe", "bash outer.sh"),
                                         row(81, 80, "bash.exe", "bash inner.sh"),
                                         dict(row(82, 81, "python.exe", "python job.py"), msys_ppid=80)]))
    ck("V18: an MSYS parent already on the Windows chain adds no edge, so the child dies with its Windows parent",
       rc == 0 and sorted(killed) == [81, 82], f"rc={rc} killed={killed}")
    rc, killed, out = run(["100"], table([row(960, 101, "node.exe", "node semantic-search-mcp.js"),
                                          dict(row(961, 102, "python.exe", "python helper.py"), msys_ppid=960)]))
    ck("P16/V4: a child with a second parent under a protected server stays spared",
       960 not in killed and 961 not in killed and 103 in killed, f"rc={rc} killed={killed}")

    # 24. A stop excludes only what it kills (plan S7b, VD11): another target in the same request keeps running when
    #     it is refused, so it still counts as evidence for the session a leftover's liveness check asks about.
    unreg = lambda: table([row(940, 1, "claude.exe", "claude.exe"), row(941, 940, "bash.exe", "bash -c work"),
                           row(945, 9999, "python.exe", "python leftover.py")])
    tagged_d = lambda pid: env18(session=D) if pid in (941, 945) else env18()
    rc, killed, out = run(["945", "--reason", "orphan", "--dry-run"], unreg(), environ=tagged_d)
    ck("P3 control: a leftover whose session an unregistered host's child keeps unknown is refused",
       rc == 2 and "DRY 945" not in out, out[-300:])
    rc, killed, out = run(["945", "940", "--reason", "orphan", "--dry-run"], unreg(), environ=tagged_d)
    ck("P3/VD11: naming that refused host in the same request does not weaken the leftover's liveness check",
       rc == 2 and "DRY 945" not in out and "REFUSED 945" in out, out[-400:])

    # 25. One leftover protector (plan S7c, VD16): a live Claude host on any chain protects its work from the
    #     dead-leftover proof, registered or not, as a live registered pid does (VD6).
    under_host = lambda: table([row(991, 1, "claude.exe", "claude.exe"), row(992, 991, "bash.exe", "bash -c wrap"),
                                row(993, 992, "bash.exe", "bash -c tail -f x.log")])
    shell_d = lambda pid: env18(session=D) if pid == 993 else env18()
    host_kw = dict(environ=shell_d, extra_transcripts={"C--x-{{PROJECT_NAME}}": [D]})
    rc, killed, out = run(["993", "--reason", "orphan", "--dry-run"], under_host(), **host_kw)
    rc2, _, out2 = run(["leftovers"], under_host(), **host_kw)
    with (patch.object(reap, "session_registry_dirs", return_value=[plant_registry({SESSION_PID: SID})]),
          patch.object(reap, "launch_environ", side_effect=shell_d), reap.invocation(SID, "C--x-{{PROJECT_NAME}}")):
        stray_proof = reap._owned_proof(under_host(), 993, SESSION_PID, SID, "orphan")
        blocker = (reap.leftover_check(under_host(), 993, SID)[1] or ("none",))[0]
    ck("P18/VD16: a live unregistered Claude host above protects its work: the explicit orphan refuses host-above, "
       "the listing reads live and the stray path finds no proof",
       rc == 2 and "DRY 993" not in out and blocker == "host-above" and rc2 == 0 and "pid 993" not in out2
       and stray_proof is None, f"rc={rc} rc2={rc2} blocker={blocker} proof={stray_proof!r}{chr(10)}{out[-300:]}")
    rc, _, out = run(["inspect", "993", "--sample", "0"], under_host(), **host_kw)
    ck("P18/VD8: inspect of a worker below an unregistered Claude host is UNKNOWN, never PEER",
       rc == 0 and "owner: UNKNOWN" in out, out[-300:])

    # 26. Ownership by partition (plan S8, VD7, VD8): when any chain reaches a Claude host, structure decides by pid:
    #     own only when the first host on every chain is the caller's CLAUDE_PID. A registry row never grants it.
    OLD_ID = "0ld0ld00-0000-0000-0000-000000000000"
    two_login = lambda: table([row(500, 1, "claude.exe", "claude.exe"), row(501, 500, "bash.exe", "bash -c sleep")])
    with (patch.object(reap, "session_registry_dirs", return_value=[
            plant_registry({SESSION_PID: SID, 900: PEER_SID, 500: SID}), plant_registry({500: PEER_SID})]),
          patch.object(reap, "launch_environ", side_effect=lambda pid: env18(session=PEER_SID) if pid == 501 else env18()),
          reap.invocation()):
        proof, refusal = reap.ownership(two_login(), 501, SESSION_PID, SID)
    ck("P1/VD7: a stale row naming this session at a host that is not CLAUDE_PID never grants ownership",
       not proof and bool(refusal), repr((proof, refusal)))
    rc, killed, out = run(["501", "--dry-run"], two_login(), sessions={500: SID},
                          environ=lambda pid: env18(session=PEER_SID) if pid == 501 else env18())
    ck("P1b/VD7: a lone stale row naming this session at another host refuses the stop", rc == 2 and "DRY 501" not in out,
       out[-300:])
    rc, killed, out = run(["921", "--dry-run"], table([row(920, 1, "claude.exe", "claude.exe"),
                                                       row(921, 920, "bash.exe", "bash -c x")]), sessions={920: SID})
    ck("P10/VD7: a second registered host whose row names this session is not CLAUDE_PID: refused",
       rc == 2 and "DRY 921" not in out and "NOT OWNED" in out, out[-300:])
    nested_host = lambda: table([row(930, SESSION_PID, "claude.exe", "claude.exe"), row(931, 930, "bash.exe", "bash -c x")])
    for label, tag in (("untagged", None), ("tagged PEER", PEER_SID)):
        rc, killed, out = run(["931", "--dry-run"], nested_host(),
                              environ=lambda pid, tag=tag: env18(session=tag) if pid == 931 else env18())
        ck("P11/VD8: an unregistered Claude host between the caller's host and the target refuses it (%s)" % label,
           rc == 2 and "DRY 931" not in out, out[-300:])
    rc, _, out = run(["inspect", "931", "--sample", "0"], nested_host(),
                     environ=lambda pid: env18(session=PEER_SID) if pid == 931 else env18())
    ck("P11/VD8: inspect below an unregistered Claude host is UNKNOWN, not PEER", rc == 0 and "owner: UNKNOWN" in out,
       out[-300:])
    rc, killed, out = run(["970", "--dry-run"], table([row(970, SESSION_PID, "node.exe", "node worker.js")]),
                          environ=lambda pid: env18(session=OLD_ID) if pid == 970 else env18())
    ck("P9/V15: a child of the caller's own host carrying an earlier, pre-/clear id is the caller's",
       rc == 0 and "DRY 970" in out, out[-300:])
    rc, killed, out = run(["975", "--dry-run"], table([row(975, 9999, "python.exe", "python detached.py")]),
                          environ=lambda pid: env18("L975", session="5ea75ea7-0000-0000-0000-000000000000", parent=SID)
                          if pid == 975 else env18())
    ck("K9/V3: a detached seat child naming the seat's session and this caller as parent is the caller's",
       rc == 0 and "DRY 975" in out, out[-300:])

    # 27. One path-state rule (plan S11). A live pid whose session row cannot be read stays registered with unknown
    #     sessions (VD18, per pid): no session is proven dead while it runs, and only what its chains reach refuses.
    def gone_with_row(text):
        folder = plant_registry({SESSION_PID: SID})
        path = folder / "600.json"
        path.mkdir() if text is None else path.write_text(text, encoding="utf-8")
        reap.process_table = lambda: {600: row(600, 1, "claude.exe", "claude.exe"),
                                      SESSION_PID: row(SESSION_PID, 1, "claude.exe", "claude.exe")}
        reap.ps_text = lambda: PS_HEADER
        reap.launch_environ = lambda pid: env18()
        reap.session_registry_dirs = lambda: [folder]
        return reap.host_gone(D)
    ck("P19/VD18: a directory at a live pid's session row leaves host_gone False", gone_with_row(None) is False)
    ck("P19b/VD18: a non-object row for a live host leaves host_gone False", gone_with_row("[600]") is False)
    # F3: the state is per pid, so one login's unreadable row does not erase the names another login's readable row
    # gives the same pid: that session stays live, and every other session reads unknown.
    mixed = [plant_registry({600: SID}), plant_registry({})]
    (mixed[1] / "600.json").mkdir()
    with patch.object(reap, "session_registry_dirs", return_value=mixed), reap.invocation():
        known = reap.session_host({600: row(600, 1, "claude.exe", "claude.exe")}, SID)
        other = reap.session_host({600: row(600, 1, "claude.exe", "claude.exe")}, D)
    ck("F3/VD18: another login's readable row keeps its session live beside the same pid's unreadable row",
       known == (True, 600) and other == (None, 600), repr((known, other)))
    ck("VD18 control: a readable row naming another session leaves host_gone True",
       gone_with_row(json.dumps(plant_host(600, PEER_SID))) is True)
    rc, killed, out = run(["100", "--dry-run"], table([row(905, 1, "claude.exe", "claude.exe")]), broken_rows={905: None})
    ck("VD18 control: a peer's unreadable row refuses only its own tree; this session's child still reaches DRY",
       rc == 0 and "DRY 100" in out, out[-300:])
    with patch.object(reap, "registered_sessions", return_value=None):
        rc, killed, _ = run(["end-seat", "L1"], seat_l1(), peb=lambda pid: seat_env.get(pid, b""))
    ck("P14/V19: end-seat with the session registry unreadable stops nothing and exits 1",
       rc == 1 and killed == [], f"rc={rc} killed={killed}")
    with tempfile.TemporaryDirectory() as folder:
        broken = Path(folder) / "broken_models.json"
        broken.mkdir()
        with patch.object(model_registry, "find_registry", return_value=broken):
            rc, killed, out = run(["901", "--dry-run"], table(), real_registry=True)
            err = io.StringIO()
            with redirect_stderr(err):
                rc2, killed2, _ = run(["end-seat", "L1"], seat_l1(), peb=lambda pid: seat_env.get(pid, b""),
                                      real_registry=True)
    ck("S11: the explicit stop's and end-seat's registry refusals name the broken path",
       rc == 2 and "broken_models.json" in out and rc2 == 1 and not killed2 and "broken_models.json" in err.getvalue(),
       f"rc={rc} rc2={rc2}\n{out[-300:]}\n{err.getvalue()[-300:]}")

    helped = subprocess.run([sys.executable, str(HERE.parent / "tools" / "reap.py"), "--help"],
                            capture_output=True, text=True)
    posted = helped.stdout + helped.stderr
    ck("reap --help pairs each reason with its evidence flag",
       helped.returncode == 0 and all(re.search(pattern, posted) for pattern in
                                      (r"duplicate\s+--twin", r"stalled\s+--log",
                                       r"superseded\s+--artifact", r"queued\s+no extra flag")), posted[-400:])

    print(f"\ntest_reap: {n - fails} passed, {fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
