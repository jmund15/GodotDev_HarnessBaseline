#!/usr/bin/env python3
"""The duplicate-launch refusal's text, and a launcher's stop of its ended seat. Which jobs run is read from their
records (`tools/job_state.py`); a process is known by its own tags (`tools/reap.py` `runner_launch`).

    python3 .claude/tools/launch_scan.py end-seat <launch id>

A launcher's own stop of its ended seat (tools/job_runner.py, after the terminal-result grace): every process
carrying SIDECAR_SEAT_LAUNCH_ID=<launch id> dies, with a ledger row; never-kill members, dispatch servers and a
nested launch's runner (its own job) are spared with their subtrees. It finds the seat by tag, not by tree: a seat
process whose Windows parent exited (claude.exe after the subshell that ran env) is outside every tree walk. Exit 0
none left, 1 a kill failed or the table is unreadable, 2 bad usage.
"""
import datetime
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reap  # noqa: E402

LAUNCH_ENV = reap.LAUNCH_ENV


def describe_launches(hits):
    """Each duplicate (`job_state.duplicates`) with its pid, launch id and age, then each one's reap command. The
    process table is read only here, to say whether the stop needs `--reason orphan`."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    with reap.invocation(sid) as invocation:
        invocation["project_key"] = reap.project_key_of_session(sid) if sid else None
        table = reap.process_table()
        lines = ["  pid=%d launch=%s age=%s %s (%s) :: %s" % (run.pid, run.launch or "unknown", _age(run.began),
                                                           line.get("label") or "-", what, line["record"])
                 for line, run, what in hits]
        for _line, run, _what in hits:
            orphan = run.pid in table and reap.orphan_evidence(table, run.pid)[0]
            lines.append("  stop: python3 .claude/tools/reap.py %d%s" % (
                run.pid, ' --reason orphan --why "a relaunch replaces this run"' if orphan else ""))
    return "\n".join(lines)


def _age(began):
    minutes = max(0, int((time.time() - began) // 60))
    return "%dm" % minutes if minutes < 120 else "%dh%02dm" % divmod(minutes, 60)


def end_seat_main(argv, env=None, run=None):
    """`end-seat <launch>` (module docstring): stop every process carrying SIDECAR_SEAT_LAUNCH_ID=<launch>.
    The launcher runs it, so `env` holds the job id the launcher inherited; a seat member carrying another is a job
    the seat detached on purpose (a bench roster, a nested launch's proxy) and outlives the seat."""
    if len(argv) != 1 or not argv[0]:
        print("usage: launch_scan.py end-seat <launch id>", file=sys.stderr)
        return 2
    launch = argv[0]
    table = reap.snapshot()
    if not table:
        print("end-seat: the process table is unreadable", file=sys.stderr)
        return 1
    if reap.links_unknown(table):
        print("end-seat: the ps -W link view is unreadable, so the seat's tree cannot be bounded; nothing stopped",
              file=sys.stderr)
        return 1
    if reap.registered_sessions(table) is None:
        why = (run or {}).get("registry_error")
        print("end-seat: the session registry is unreadable%s; nothing stopped" % (" (%s)" % why if why else ""),
              file=sys.stderr)
        return 1
    seat = {p for p in table if reap._env_value(reap.launch_block(p), reap.SEAT_ENV) == launch}
    killed, failed, spared = [], [], []
    inherited = (os.environ if env is None else env).get("REAP_JOB_ID")

    def own_job(pid):
        block = reap.launch_block(pid)
        return (reap._env_value(block, b"REAP_JOB_ID=") not in (None, inherited)
                or reap._env_value(block, LAUNCH_ENV) not in (None, launch))

    def kept(pid):  # shared infra, a dispatch server, or a nested launch (its own job, ended by its own runner)
        row = table[pid]
        return (bool(reap.never_reason(row, table)) or reap.is_server_image(row)
                or reap.runner_launch(pid) not in (None, launch))

    roots = [p for p in seat if table[p].get("ppid") not in seat
             or reap._starts_after(table[table[p]["ppid"]], table[p])]  # a reused number is no parent
    for root in sorted(roots):
        if kept(root) or own_job(root):
            spared.append(root)
            continue
        never = [m for m in reap.descendants(table, root) if kept(m)]
        k, f, s = reap.kill_subtree_sparing_infra(table, root, never)
        killed += k
        failed += f
        spared += s
    if seat:
        reap.record({"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "reason": "end-seat",
                     "launch": launch, "result": "kill-failed" if failed else "killed",
                     "killed": sorted(killed), "spared": sorted(spared)})
    print("end-seat %s: killed %s; failed %s; spared %s" % (launch, sorted(killed), sorted(failed), sorted(spared)))
    return 1 if failed else 0


def main(argv=None, env=None):
    env = os.environ if env is None else env
    argv = list(sys.argv[1:] if argv is None else argv)
    sid = env.get("CLAUDE_CODE_SESSION_ID") or None
    with reap.invocation(sid) as run:
        run["project_key"] = reap.project_key_of_session(sid) if sid else None
        if argv and argv[0] == "end-seat":
            return end_seat_main(argv[1:], env, run)
    print("usage: launch_scan.py end-seat <launch id>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
