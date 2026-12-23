#!/usr/bin/env python3
"""UserPromptSubmit hook — census of long-running shells, with ownership (advisory).

A backgrounded Bash call that hangs produces nothing: no notification, no error, no line in any
log. Measured 2026-09-08: three shells over an hour and one over two days, every one found by the
owner. This hook finds every claude-spawned shell (`shell-snapshots` in its command line) or
delegated job's launcher (`reap.runner_launch`) older than AGE_MIN minutes.

OWNERSHIP. Not every long-running shell belongs to this session: one machine commonly runs
several Claude Code sessions at once, each spawning its own shells that match the same
selection, and a wrong ownership label invites a wrong kill
decision. Each selected root is classified by
every live registered pid on any chain above it (`reap.host_above`): "own" when every such pid's rows
name only this session, "other" when one names only other sessions, else "owner unknown", which
also covers no registered ancestor. The reaper's snapshot supplies the parent and child links,
including an MSYS link when the Windows parent is gone; an unreadable `ps -W` view selects nothing.
A process's name decides nothing.
Other sessions' shells, watchers and unknown-owner shells emit nothing: no action follows from an
owner nobody can prove, and `reap.py` refuses it.

OWN TAG. For an unknown-owner row the hook asks `reap.owner_of` for the session the process's own environment (or a
tagged ancestor's) names; this session's id makes it "own", and anything else stays unknown and silent. It stops
nothing: a detached launch, a benchmark or a long build outlives the session that started it and a later session
consumes its result, so no fact on this machine shows such a process is unwanted. The agent that decides one is
unwanted names its pid to reap.py.

EMISSION. Printing the same content every prompt after the model has already decided what to do
about it burns context for no new information. A key (own pids with their STALE flag) is stored per
session via
`_hook_state`; the hook is silent when the key repeats. At the parent's SessionStart(compact),
`subagent_compaction_rail.py` calls `_hook_state.clear_compaction_keys` to re-arm the census: the
compacted context lost the earlier delivery.

Rule home: `CLAUDE.interactive.md` §Waits and wakes (**Watching jobs**); a sidecar silent for `SIDECAR_STALL_SEC` appends a `stalled` journal row from
tools/job_runner.py `run_child` and keeps running, so a stall is a `STALLED` wake from the
session watcher, never a kill.

Fail-open: any error exits 0 with no output. A failed tag read leaves the row unknown-owner; it never blocks a
prompt.

COST. Every prompt reads `reap.snapshot` once (about 0.06 s on Windows: a Toolhelp snapshot plus
each process's own times and command line) and derives `age` from each row's `start`; there is no
cache, rescan state or second reader, because the CIM query that once justified them (1.3 s) is no
longer this hook's read. The `ps -W` link read (about 0.23 s) runs only when a candidate exists,
on the first graph read. Measured 2026-11-28, median of 3 in-process `census` calls on a busy machine
(836 processes): about 0.40 s with candidates, 0.06 s with none. The `_hook_state` emission key
still silences a repeated delivery. Each unknown row adds one environment read.
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
from _hook_state import (  # noqa: E402
    fire_once_since_compaction,
    read_json_salvage,
    state_path,
    update_json_locked,
)
import _shell_lex  # noqa: E402
import reap  # noqa: E402

AGE_MIN = 45
STALE_STREAM_MIN = 10

def _tail(cmd, n=110):
    cmd = re.sub(r"\s+", " ", cmd or "")
    # the claude wrapper prefix (snapshot source + exports) carries no information; keep the eval body
    i = cmd.find("eval '")
    if i > 0:
        cmd = cmd[i + 6:]
    cmd = re.sub(r"' < /dev/null && pwd -P >\|.*$", "", cmd)
    cmd = re.sub(r"' && pwd -P >\|.*$", "", cmd)
    return cmd[-n:] if len(cmd) > n else cmd


def _age_min(start, now):
    """Minutes since a `reap.process_table` start string (`%Y-%m-%d %H:%M:%S`, local time), None when unreadable."""
    try:
        return int((now - time.mktime(time.strptime(start, "%Y-%m-%d %H:%M:%S"))) / 60)
    except (TypeError, ValueError, OverflowError):
        return None


def watcher_pids(session_id):
    """This session's live watcher process ids, read from `sidecar_watchers`, plus its live pane
    (`watch_records.PANE_KEY`): both are the session's own view of its work, not shells to decide about.

    The liveness rule is the watcher's own (`job_state.line_gone`): a PID that was
    recycled after the stamp is not a live watcher."""
    import job_state
    import watch_records
    state = read_json_salvage(state_path(session_id)) if session_id else {}
    pids = []
    identities = [watcher.get("process") for watcher in state.get(watch_records.WAITS_KEY) or []]
    for identity in identities + [state.get(watch_records.PANE_KEY)]:
        if job_state.line_gone(identity) is not False:
            continue
        found = re.search(r"pid=(\d+)", str(identity))
        if found:
            pids.append(int(found.group(1)))
    return pids


def stop_label(stops, session_id):
    """The census owner from every registered stop above a shell (`reap.host_above`): "own" when every stop names
    only this session, "other" when a stop names only other sessions, else "unknown". Advisory: the stop path
    decides again by pid."""
    if not stops or not session_id:
        return "unknown"
    if all(sessions == {session_id} for _, sessions in stops):
        return "own"
    # A stop whose row cannot be read names no session: only a stop naming another session is "other", so a blind
    # stop leaves the owner unknown and `claim_tagged` still reads the row's own tag.
    return "other" if any(sessions and session_id not in sessions for _, sessions in stops) else "unknown"


def _job_process(pid, process):
    """True when `process` is a delegated job's launcher. Only a shell or an interpreter is asked: reading a process's
    environment on every old row of the machine would cost every prompt."""
    name = process.get("name") or ""
    return ((_shell_lex.is_python(name) or _shell_lex.base(name) == "bash")
            and not reap.is_server_image(process) and bool(reap.runner_launch(pid)))


def _job_streams(session_id):
    """{launch id: stream file} of this session's running delegated jobs, from their records."""
    if not session_id:
        return {}
    import job_state
    return {job.id.partition("#")[0]: job.stream for job in job_state.jobs(session_id)
            if job.kind == "process" and job.live}


def select(table, session_id=None, age_min=AGE_MIN, now=None, watcher_pids=()):
    """Long-running roots: claude-spawned shells and delegated jobs' launchers older than age_min whose
    parent is not itself selected (a `bash -c` chain shows 2-3 pids for one shell), each labeled
    with an "owner" of "own" / "other" / "unknown" by `stop_label` over every registered pid above
    the root. An unreadable `ps -W` view selects nothing: a missing MSYS edge could change a label.

    `watcher_pids` are this session's live watcher processes. A root whose own process tree contains
    one is marked `watcher`: it is the wake route, not a shell to decide about or stop."""
    now = time.time() if now is None else now
    watchers = set(watcher_pids)
    ages = {}
    for pid, process in table.items():
        age = _age_min(process.get("start"), now)
        if age is None or age < age_min:
            continue
        if "shell-snapshots" in (process.get("cmd") or "") or _job_process(pid, process):
            ages[pid] = age
    if not ages or reap.links_unknown(table):
        return []
    roots = [pid for pid in ages if not any(parent in ages for parent in reap.parents(table, table[pid]))]
    children = reap.children_of(table) if watchers else None
    streams = _job_streams(session_id)
    rows = []
    for pid in sorted(roots, key=ages.__getitem__, reverse=True):
        process = table[pid]
        cmd = process["cmd"]
        owner = stop_label(reap.host_above(table, pid), session_id)
        watcher = pid in watchers or bool(watchers and watchers.intersection(reap.descendants(table, pid, children=children)))
        row = {"pid": pid, "age": ages[pid], "tail": _tail(cmd), "stream": None,
               "owner": owner, "watcher": watcher, "cpu": process.get("cpu")}
        path = streams.get(reap.runner_launch(pid)) if streams and owner == "own" else None
        if path:
            try:
                row["stream"] = int((now - os.path.getmtime(path)) / 60)
            except OSError:
                pass
        rows.append(row)
    return rows


def _cpu_note(row):
    """The CPU the row has used, the cost that decides whether a long shell matters. Empty when the
    OS gave no reading or the process is young and cheap."""
    cpu = row.get("cpu")
    if not isinstance(cpu, (int, float)):
        return ""
    if cpu >= 3600:
        return " | %.1f CPU-hours" % (cpu / 3600.0)
    if cpu >= 60:
        return " | %d CPU-min" % int(cpu // 60)
    return ""


def claim_tagged(rows, table, session_id):
    """Mark "own" each unknown-owner row whose environment tag names this session: a detached shell's ancestry no
    longer reaches the session that started it."""
    try:
        for r in rows:
            if r["owner"] == "unknown" and not r["watcher"] and reap.owner_of(table, r["pid"])[0] == session_id:
                r["owner"] = "own"
    except Exception:
        pass  # fail-open: an unproved row stays unknown and silent


def _row(r, extra=""):
    return "  pid %d  age %dh%02dm%s%s | %s" % (r["pid"], r["age"] // 60, r["age"] % 60, _cpu_note(r), extra, r["tail"])


def render(rows):
    """Own shells render; an unknown owner, a peer and a watcher stay silent, since no action follows from them
    (`reap` refuses what it cannot prove)."""
    own = [r for r in rows if r.get("owner") == "own" and not r.get("watcher")]
    if not own:
        return ""
    lines = ["[shells] %d long-running shell(s) of this session: still wanted? Stop one with "
             "`python3 .claude/tools/reap.py <pid> --dry-run`." % len(own)]
    for r in own:
        stream = r["stream"]
        lines.append(_row(r, "" if stream is None else " | -P stream idle %d min%s"
                          % (stream, " (STALE)" if stream >= STALE_STREAM_MIN else "")))
    return "\n".join(lines)


def emission_key(rows):
    """Only facts present in the rendered output can re-arm it."""
    # Lists, not tuples: the key is compared with its JSON round trip, and a tuple never equals the list it loads back as.
    return sorted(
        [r["pid"], bool(r["stream"] is not None and r["stream"] >= STALE_STREAM_MIN)]
        for r in rows if r.get("owner") == "own" and not r.get("watcher")
    )


def should_emit(session_id, key, since_compaction=None):
    """True the first time this session sees `key`, or the first ask since a compaction dropped
    the earlier delivery from context. False (silent) when `key` repeats. `census` passes the
    compaction answer it already took; a direct caller leaves it to be asked here."""
    if since_compaction is None:
        since_compaction = fire_once_since_compaction(session_id, "shell_census")

    def claim(state):
        if not since_compaction and key == state.get("shell_census_last_key"):
            return False
        state["shell_census_last_key"] = key
        return True

    written, emit = update_json_locked(state_path(session_id), claim)
    return emit if written else True


def run(payload, table, now=None, watchers=None, since_compaction=None):
    """Core logic, injectable for tests: no process read, no stdin, no stop. Returns the text to
    print, or "" when there is nothing to show or the dedupe key repeats."""
    session_id = (payload or {}).get("session_id") or "unknown"
    if watchers is None:
        watchers = watcher_pids(session_id)
    with reap.invocation(session_id):
        rows = select(table, session_id=session_id, now=now, watcher_pids=watchers)
        claim_tagged(rows, table, session_id)
    text = render(rows)
    if not text:
        return ""
    if not should_emit(session_id, emission_key(rows), since_compaction):
        return ""
    return text


def census(payload, now=None):
    """One prompt's census: `reap.snapshot` read once, every long shell classified and the delivery
    deduplicated per session."""
    now = time.time() if now is None else now
    session_id = (payload or {}).get("session_id") or "unknown"
    since_compaction = fire_once_since_compaction(session_id, "shell_census")
    return run(payload, reap.snapshot(), now=now, since_compaction=since_compaction)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    try:
        text = census(payload)
        if text:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            print(text)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
