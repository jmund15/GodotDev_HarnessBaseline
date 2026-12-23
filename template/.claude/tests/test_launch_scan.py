#!/usr/bin/env python3
"""Proof for tools/launch_scan.py: a launcher's stop of its ended seat over a planted process table, and the duplicate
refusal's stop line. The planting is the reaper's proof's (`test_reap.run`), with this tool's entry point. Which jobs
are duplicates is tools/job_state.py's (tests/test_job_state.py).
Run: python3 .claude/tests/test_launch_scan.py
"""
import io, sys, tempfile, time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_reap  # noqa: E402  -- sets up its scratch and state dirs, and the planted-table runner
import _platform_skip  # noqa: E402
import launch_scan  # noqa: E402
import model_registry  # noqa: E402
import reap  # noqa: E402
from test_reap import row, table  # noqa: E402

def run(argv, tbl, **planted):
    """`launch_scan.main(argv)` over the world `test_reap.run` plants."""
    with patch.object(reap, "main", launch_scan.main):
        return test_reap.run(argv, tbl, **planted)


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
        if sys.platform == "win32":
            ck(name, cond, detail)
        else:
            _platform_skip.skip(name, "Windows drive paths")

    def ck_msys(name, cond, detail=""):
        if sys.platform == "win32":
            ck(name, cond, detail)
        else:
            _platform_skip.skip(name, "MSYS links are `ps -W`, a Windows reader")

    env18 = lambda pid: b"PATH=/usr/bin\0"  # noqa: E731

    # end-seat: a seat member whose parent pid was reused by another seat member is its own root, or nothing stops it.
    tbl = {p: row(p, pp, n, c) for p, pp, n, c in (
        (7401, 4, "claude.exe", "claude.exe -p --model x"), (7402, 7401, "node.exe", "node old.js"))}
    tbl[7401]["start"], tbl[7402]["start"] = "2026-01-02 00:00:00", "2026-01-01 00:00:00"
    rc, killed, out = run(["end-seat", "L1"], tbl, peb=lambda pid: b"SIDECAR_SEAT_LAUNCH_ID=L1\0")
    ck("end-seat stops a seat member whose parent pid another seat member now holds",
       rc == 0 and sorted(killed) == [7401, 7402], f"rc={rc} killed={killed} out={out!r}")

    # 21. `end-seat <launch>` stops the seat by its tag, a process whose parent left the tree included; a dispatch
    #     server and a nested launch's launcher (with its own seat below it) are spared; another launch is untouched.
    seat_env = b"SIDECAR_SEAT_LAUNCH_ID=L1\0"
    tbl = {p: row(p, pp, n, c) for p, pp, n, c in (
        (7101, 4, "claude.exe", "claude.exe -p --model x"),
        (7102, 7101, "bash.exe", "bash -c python3 .claude/scripts/harness_tests.py --proofs-for x"),
        (7103, 7102, "python3.exe", "python3 .claude/scripts/harness_tests.py --proofs-for x"),
        (7110, 5, "python3.exe", "python3 -c sleep"),
        (7104, 7101, "claude-code-proxy.exe", "claude-code-proxy.exe"),
        (7105, 7101, "bash.exe", "python3 job_runner.py anthropic -l nested"),
        (7106, 7105, "claude.exe", "claude.exe -p --model y"),
        (7200, 6, "claude.exe", "claude.exe -p --model z"))}
    envs = {7101: seat_env, 7102: seat_env, 7103: seat_env, 7110: seat_env, 7104: seat_env, 7105: seat_env + b"SIDECAR_LAUNCH_ID=L3\0",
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

    seat_env = {7101: b"SIDECAR_SEAT_LAUNCH_ID=L1\0SIDECAR_LAUNCH_ID=L1\0"}
    seat_l1 = lambda: {p: row(p, pp, n, c) for p, pp, n, c in (
        (7101, 4, "claude.exe", "claude.exe -p --model x"), (7120, 7101, "bash.exe", "bash -c work"),
        (7500, 1, "bash.exe", "bash other.sh"))}
    joined = seat_l1()
    joined[7120]["msys_ppid"] = 7500

    def ps_view(*links):
        """`ps -W` text whose MSYS rows link each (child winpid, parent winpid) pair."""
        lines = ["      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND"]
        for i, (child, parent) in enumerate(links):
            lines.append("  %d %d %d %d ? 197609 13:00:00 /usr/bin/bash" % (60000 + 2 * i, 60001 + 2 * i, 60001, child))
            lines.append("  %d 1 %d %d ? 197609 13:00:00 /usr/bin/bash" % (60001 + 2 * i, 60001, parent))
        return "\n".join(lines) + "\n"

    rc, killed, out = run(["end-seat", "L1"], joined, peb=lambda pid: seat_env.get(pid, b""))
    ck("P15/VD9: end-seat leaves a member whose second parent sits outside the seat's tree",
       rc == 0 and killed == [7101], f"rc={rc} killed={killed} out={out!r}")
    rc, killed, out = run(["end-seat", "L1"], seat_l1(), peb=lambda pid: seat_env.get(pid, b""), ps=None)
    ck_msys("VD17: end-seat over an unreadable ps -W view stops nothing and exits 1",
            rc == 1 and killed == [], f"rc={rc} killed={killed} out={out!r}")

    run(["end-seat", "L9"], table(), environ=env18)  # plants the table, environment and registry the line reads
    hit = ({"label": "job", "record": "C:/x/r.json"}, SimpleNamespace(pid=102, launch="L-x", began=time.time() - 600),
           "runs prompt p.md")
    with patch.object(reap, "process_table", table):
        hint = launch_scan.describe_launches([hit])
    ck("the duplicate refusal names the job's pid, launch, age and a plain stop for one that is no orphan",
       all(s in hint for s in ("pid=102", "launch=L-x", "age=10m", "reap.py 102")) and "--reason orphan" not in hint,
       hint[-300:])

    with patch.object(reap, "registered_sessions", return_value=None):
        rc, killed, _ = run(["end-seat", "L1"], seat_l1(), peb=lambda pid: seat_env.get(pid, b""))
    ck("P14/V19: end-seat with the session registry unreadable stops nothing and exits 1",
       rc == 1 and killed == [], f"rc={rc} killed={killed}")
    with tempfile.TemporaryDirectory() as folder:
        broken = Path(folder) / "broken_models.json"
        broken.mkdir()
        err = io.StringIO()
        with patch.object(model_registry, "find_registry", return_value=broken), redirect_stderr(err):
            rc, killed, _ = run(["end-seat", "L1"], seat_l1(), peb=lambda pid: seat_env.get(pid, b""),
                                real_registry=True)
    ck("S11: end-seat's registry refusal names the broken path",
       rc == 1 and killed == [] and "broken_models.json" in err.getvalue(), err.getvalue()[-300:])

    print(f"\ntest_launch_scan: {n - fails} passed, {fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
