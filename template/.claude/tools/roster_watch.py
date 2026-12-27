#!/usr/bin/env python3
"""The benchmark runs this session started, for the session watcher, the pane and the Stop hook.

A bench process tree writes no line in any session's index (`SIDECAR_DISPATCH_OWNER=bench`): the bench plugin keeps
its own logs, and a worker belongs to the session whose id its environment carries. This module is the whole of what
the harness knows about rosters, so it can move beside the plugin that owns them (`adaptation.plugin_entry`).
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE_DIR = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CLAUDE_DIR, "hooks"))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import _hook_state  # noqa: E402
import _msys  # noqa: E402
import adaptation  # noqa: E402
import job_state  # noqa: E402

RECHECK_S = float(os.environ.get("WATCH_RECORDS_ROSTER_RECHECK_SEC", "15"))
LIVE_STATES = ("LIVE", "OPEN")
OWNER_KEY = "dispatch_table_roster_owner"  # "<roster>:<pid>" -> whether this session started it, in hook state


class Roster:
    """One roster or detached bench job: the plugin's row, and the running cells with their streams."""

    def __init__(self, unit):
        row = unit["roster"]
        self.name, self.state, self.last = row["name"], row["state"], row["last"]
        self.live, self.cells = self.state in LIVE_STATES, unit.get("cells") or []


def _bench():
    return adaptation.plugin_entry(CLAUDE_DIR, "bench")


def _process_session(pid):
    """The session id in a worker's environment, None when it cannot be read. Git Bash wrote an MSYS pid, so Windows
    reads `/proc/<pid>/environ` through bash."""
    try:
        if os.name == "nt":
            import reap
            block = subprocess.run([reap.git_bash(), "-c", "/usr/bin/cat /proc/%d/environ" % pid],
                                   capture_output=True, timeout=15, stdin=subprocess.DEVNULL).stdout
        else:
            with open("/proc/%d/environ" % pid, "rb") as fh:
                block = fh.read()
    except Exception:
        return None
    return next((item.split(b"=", 1)[1].decode("utf-8", "replace") for item in block.split(b"\0")
                 if item.startswith(b"CLAUDE_CODE_SESSION_ID=")), None)


def _ps_pids():
    """The pids `ps -e` lists: a roster wrote its MSYS pid, which only `ps` lists. Raises when it prints no table, since
    an empty one would read every roster dead."""
    done = subprocess.run([_msys.tool("ps"), "-e"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    lines = done.stdout.splitlines()
    if done.returncode or not lines:
        raise OSError("ps -e printed no process table (exit %s): %s" % (done.returncode, done.stderr.strip()[:200]))
    return {int(line.split()[0]) for line in lines[1:] if line.split() and line.split()[0].isdigit()}


def _roster_probe():
    """Whether a roster's pid is alive, from one `ps -e` taken at the first pid asked."""
    table = []

    def alive(pid):
        if not table:
            table.append(_ps_pids())
        return pid in table[0]
    return alive


def _native_alive(pid):
    """Whether a detached bench job's pid is alive: its launcher wrote the OS's own pid, which `ps` does not list."""
    return job_state.process_started(pid) is not None


def session_rosters(session, verdicts=None):
    """A poll function returning this session's rosters, the one reading the session wait and the Stop hook share. One
    found live stays listed after it ends, so its end wakes the session. The logs are read at most once per RECHECK_S
    and a worker's environment once: `verdicts` keeps those answers for a caller that polls once per process. A read
    that fails keeps the last one and leaves its exception on the function's `failure`."""
    owned, checked, last = set(), {} if verdicts is None else verdicts, [None, []]

    def poll():
        now = time.monotonic()
        if last[0] is not None and now - last[0] < RECHECK_S:
            return last[1]
        last[0] = now
        try:
            bench = _bench()
            if bench is None:
                return last[1]
            units = bench.detached_units(session, _native_alive)
            # The logs are read only where some roster wrote a pid, or one of this session's has since ended.
            for row in bench.rosters(_roster_probe()) if owned or bench.has_rosters() else ():
                name, pid = row["name"], row["pid"]
                key = "%s:%s" % (name, pid)
                if name not in owned and row["state"] == "LIVE" and pid is not None:
                    owner = _process_session(pid) if key not in checked else None
                    if owner is not None:  # an unreadable owner is asked again; only a definite answer is kept
                        checked[key] = owner == session
                    if checked.get(key):
                        owned.add(name)
                if name in owned:
                    units[name] = {"roster": row, "cells": bench.running_cells(name)
                                   if row["state"] in LIVE_STATES else []}
            last[1] = [Roster(unit) for unit in units.values()]
            poll.failure = None
        except Exception as exc:  # a watch never ends on an unreadable plugin, and its caller says the read was lost
            poll.failure = exc
        return last[1]
    poll.failure = None
    return poll


def news(rosters):
    """[(key, wakes, text)] for the session watcher: a roster's end, and a cell that keeps compacting and rereading.
    A clean end waits while another roster of the session runs."""
    out = []
    for roster in rosters:
        if not roster.live:
            clean = roster.state == "DONE" and any(other.live for other in rosters)
            out.append(("roster:%s:%s" % (roster.name, roster.state), not clean,
                        "ROSTER %s %s: %s" % (roster.state, roster.name, roster.last)))
        for cell, stream in roster.cells:
            seen = job_state.compaction(stream)
            if seen["reread"] and not seen["saved"]:
                out.append(("compacting:%s" % stream, True, "COMPACTING roster %s %s compacted %d, re-read %s"
                            % (roster.name, cell, seen["count"], seen["reread"])))
    return out


def live_names(session, state):
    """The live rosters this session started, for the Stop hook. Raises what lost the read, so the hook can say the
    check did not run."""
    verdicts = dict(state.get(OWNER_KEY) or {})
    known = dict(verdicts)
    poll = session_rosters(session, verdicts)
    found = sorted(roster.name for roster in poll() if roster.live)
    if verdicts != known:
        _hook_state.update_json_locked(_hook_state.state_path(session),
                                       lambda st: st.setdefault(OWNER_KEY, {}).update(verdicts))
    if poll.failure:
        raise poll.failure
    return found
