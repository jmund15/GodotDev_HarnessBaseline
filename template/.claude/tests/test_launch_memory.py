#!/usr/bin/env python3
"""Proof for the launch-memory admission guard (tools/launch_memory.py + its two wiring seams).

Case 0 plants /proc/meminfo text and calls the Linux reading in process, so it runs on any host OS;
on a non-Windows host it is the whole proof, and the Windows-only admission seams below are skipped.
Cases 1-5 drive the Python owner directly with an injected reader/sleep/log, so a low reading is
planted rather than waited for (`wait`, the benchmark grid's form). Case 5b drives `check`, the
sidecar form: one sample, exit 3 with a REFUSED line when either floor is short. The runner's own use of
both (refuse at once in the foreground, a visible wait when detached) is test_job_runner.py's.

Every case must produce output; a zero-match run is a failure, never a pass.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import _platform_skip
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import job_state  # noqa: E402

HERE = Path(__file__).resolve().parent
CLAUDE = HERE.parent
TOOL = CLAUDE / "tools" / "launch_memory.py"

fail = 0
ran = 0


def ok(label):
    global ran
    ran += 1
    print("OK   %s" % label)


def bad(label, why=""):
    global ran, fail
    ran += 1
    fail = 1
    print("FAIL %s%s" % (label, (": " + why) if why else ""))


def load():
    """The module under test, or None with the reason printed."""
    if not TOOL.is_file():
        print("     (%s does not exist)" % TOOL)
        return None
    spec = importlib.util.spec_from_file_location("launch_memory", TOOL)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        print("     (import failed: %r)" % (exc,))
        return None
    return module


def drive(mod, readings, floors, label="cell"):
    """Run wait_for_headroom over a scripted reader; return (reads, sleeps, lines)."""
    state = {"n": 0}
    sleeps, lines = [], []

    def read():
        state["n"] += 1
        value = readings[min(state["n"] - 1, len(readings) - 1)]
        if isinstance(value, Exception):
            raise value
        return value

    mod.wait_for_headroom(read, sleeps.append, lines.append, floors, label)
    return state["n"], sleeps, lines


# ---- 0. Linux reading: planted /proc/meminfo text, so the case runs on any host OS.
# MemAvailable 8 GiB, SwapFree 2 GiB, CommitLimit 20 GiB, Committed_AS 3 GiB.
LINUX_MEMINFO = ("MemTotal:       16777216 kB\n"
                 "MemFree:         1048576 kB\n"
                 "MemAvailable:    8388608 kB\n"
                 "SwapTotal:       2097152 kB\n"
                 "SwapFree:        2097152 kB\n"
                 "CommitLimit:    20971520 kB\n"
                 "Committed_AS:    3145728 kB\n")
LINUX_CASES = 7


def linux_reading(mod, text, mode):
    """(commit, physical) or the exception the reader raised."""
    try:
        return mod.read_linux_snapshot(text, mode)
    except Exception as exc:
        return exc


mod = load()
if mod is None or not hasattr(mod, "read_linux_snapshot"):
    for name in ("Linux physical reading is MemAvailable", "Linux commit floor is free RAM plus swap "
                 "under heuristic overcommit", "Linux commit floor is CommitLimit minus Committed_AS "
                 "under strict overcommit", "a commit over the strict limit reads as zero headroom",
                 "a missing meminfo field raises", "an unparseable meminfo value raises",
                 "an unknown overcommit mode raises"):
        bad(name, "launch_memory.read_linux_snapshot is missing")
else:
    heuristic = linux_reading(mod, LINUX_MEMINFO, "0")
    if heuristic == (10.0, 8.0):
        ok("Linux physical reading is MemAvailable and commit is MemAvailable + SwapFree at mode 0")
    else:
        bad("Linux physical reading is MemAvailable", repr(heuristic))
    if linux_reading(mod, LINUX_MEMINFO, "1") == (10.0, 8.0):
        ok("always-overcommit (mode 1) reports the same free RAM plus swap as the commit reading")
    else:
        bad("mode 1 reading", repr(linux_reading(mod, LINUX_MEMINFO, "1")))
    strict = linux_reading(mod, LINUX_MEMINFO, "2")
    if strict == (17.0, 8.0):
        ok("strict overcommit (mode 2) reports CommitLimit - Committed_AS as commit headroom")
    else:
        bad("mode 2 reading", repr(strict))
    over = LINUX_MEMINFO.replace("Committed_AS:    3145728", "Committed_AS:   23068672")
    if linux_reading(mod, over, "2") == (0.0, 8.0):
        ok("a commit charge over the strict limit reads as zero headroom, never negative")
    else:
        bad("commit over the strict limit", repr(linux_reading(mod, over, "2")))
    absent = "\n".join(line for line in LINUX_MEMINFO.splitlines() if not line.startswith("MemAvailable"))
    result = linux_reading(mod, absent, "0")
    if isinstance(result, RuntimeError) and "MemAvailable" in str(result):
        ok("a meminfo with no MemAvailable raises, naming the missing field")
    else:
        bad("missing meminfo field", repr(result))
    broken = LINUX_MEMINFO.replace("MemAvailable:    8388608", "MemAvailable:    plenty")
    result = linux_reading(mod, broken, "0")
    if isinstance(result, RuntimeError):
        ok("an unparseable meminfo value raises instead of reading as headroom")
    else:
        bad("unparseable meminfo value", repr(result))
    result = linux_reading(mod, LINUX_MEMINFO, "7")
    if isinstance(result, RuntimeError):
        ok("an unknown overcommit mode raises instead of picking a branch")
    else:
        bad("unknown overcommit mode", repr(result))

    if sys.platform != "win32":
        _platform_skip.skip("launch-memory Windows admission", "needs Win32 sampling and Git Bash")
        if ran < LINUX_CASES:
            bad("case coverage", "only %d Linux cases reached an assertion" % ran)
        print("%d cases, %s" % (ran, "all passed" if not fail else "FAILURES above"))
        print("PASS test_launch_memory" if not fail else "FAIL test_launch_memory")
        sys.exit(fail)


# ---- 1. sampled wait: repeated low readings, then a clear one
mod = load()
if mod is None:
    bad("sampled wait", "tools/launch_memory.py missing or unimportable")
else:
    reads, sleeps, lines = drive(mod, [(5.0, 3.0), (6.0, 4.0), (14.0, 9.0)],
                                 mod.Floors(12.0, 8.0, 20.0), "cell t4")
    if reads == 3:
        ok("sampled wait re-reads until both floors clear (3 reads)")
    else:
        bad("sampled wait read count", "got %d reads, want 3" % reads)
    if sleeps == [20.0, 20.0]:
        ok("sampled wait sleeps one poll interval per low reading")
    else:
        bad("sampled wait sleeps", "got %r, want [20.0, 20.0]" % (sleeps,))
    if len(lines) == 2:
        ok("sampled wait logs exactly WAIT then READY")
    else:
        bad("sampled wait log line count", "got %d: %r" % (len(lines), lines))
    if lines and lines[0].startswith("WAIT ") and "12.00" in lines[0] and "8.00" in lines[0]:
        ok("WAIT line names both floors")
    else:
        bad("WAIT line", repr(lines[:1]))
    if len(lines) > 1 and lines[1].startswith("READY ") and "14.00" in lines[1]:
        ok("READY line names the clearing reading")
    else:
        bad("READY line", repr(lines[1:2]))

    # ---- 1b. a healthy first sample is silent (this runs per grid cell)
    reads, sleeps, lines = drive(mod, [(100.0, 50.0)], mod.Floors(12.0, 8.0, 20.0))
    if reads == 1 and sleeps == [] and lines == []:
        ok("a clear first sample reads once, sleeps never and logs nothing")
    else:
        bad("clear first sample", "reads=%d sleeps=%r lines=%r" % (reads, sleeps, lines))

    # ---- 2. fail-open on an unreadable sample
    reads, sleeps, lines = drive(mod, [RuntimeError("planted unreadable sample")],
                                 mod.Floors(12.0, 8.0, 20.0))
    if len(lines) == 1 and lines[0].startswith("WARNING ") and "planted unreadable sample" in lines[0]:
        ok("an unreadable sample warns once, naming the cause")
    else:
        bad("fail-open warning", "%r" % (lines,))
    if sleeps == []:
        ok("an unreadable sample does not sleep")
    else:
        bad("fail-open sleeps", "%r" % (sleeps,))
    if reads == 1:
        ok("an unreadable sample returns instead of raising")
    else:
        bad("fail-open read count", "got %d" % reads)

    # ---- 4. a zero floor disables its metric (no invented headroom)
    reads, sleeps, lines = drive(mod, [(0.1, 0.1)], mod.Floors(0.0, 0.0, 1.0))
    if reads == 1 and sleeps == [] and lines == []:
        ok("zero floors disable both metrics (no wait, no log)")
    else:
        bad("zero floors", "reads=%d sleeps=%r lines=%r" % (reads, sleeps, lines))

    # ---- 4b. one disabled metric still admits the other
    reads, sleeps, lines = drive(mod, [(0.1, 99.0)], mod.Floors(0.0, 8.0, 1.0))
    if reads == 1 and lines == []:
        ok("a disabled commit floor still enforces the physical floor")
    else:
        bad("disabled commit floor with a high physical reading", "reads=%d lines=%r" % (reads, lines))

# ---- 2b. a held launch names its cause and never goes silent
if mod is not None:
    holders_calls = []

    def holders():
        holders_calls.append(1)
        return "llama-server 22.8 GiB, claude x24 12.3 GiB"

    lows = [(1.7, 2.6)] * 40 + [(14.0, 9.0)]
    state = {"n": 0}
    sleeps, lines = [], []

    def read():
        state["n"] += 1
        return lows[min(state["n"] - 1, len(lows) - 1)]

    try:
        mod.wait_for_headroom(read, sleeps.append, lines.append, mod.Floors(12.0, 8.0, 20.0), "plans",
                              read_holders=holders)
    except TypeError as exc:
        bad("a held launch names its holders", "no read_holders seam: %s" % exc)
    else:
        waits = [l for l in lines if l.startswith("WAIT") or l.startswith("STILL WAITING")]
        if waits and "llama-server 22.8 GiB" in waits[0]:
            ok("the WAIT line names the top memory holders")
        else:
            bad("the WAIT line names the top memory holders", lines)
        # 40 polls x 20 s = 800 s: one re-emit past the 10-minute mark, not one per poll.
        still = [l for l in lines if l.startswith("STILL WAITING")]
        if len(still) == 1 and "min" in still[0]:
            ok("a wait past 10 minutes re-emits once with its elapsed time")
        else:
            bad("a wait past 10 minutes re-emits once with its elapsed time", lines)
        if len(holders_calls) == 2:
            ok("holders are read only when a line is emitted")
        else:
            bad("holders are read only when a line is emitted", len(holders_calls))

    def broken_holders():
        raise OSError("no process table")

    sleeps, lines = [], []
    mod.wait_for_headroom(iter([(1.0, 1.0), (14.0, 9.0)]).__next__, sleeps.append, lines.append,
                          mod.Floors(12.0, 8.0, 20.0), "plans", read_holders=broken_holders) \
        if "read_holders" in mod.wait_for_headroom.__code__.co_varnames else None
    if lines and lines[0].startswith("WAIT") and "READY" in lines[-1]:
        ok("an unreadable holder list still waits and launches")
    else:
        bad("an unreadable holder list still waits and launches", lines)

# ---- 3. a broken override is a named configuration error, never a fake reading
if mod is None:
    bad("invalid override", "tools/launch_memory.py missing or unimportable")
else:
    bad_overrides = [("LAUNCH_MIN_COMMIT_GIB", "abc"), ("LAUNCH_MEMORY_POLL_SEC", "0"),
                     ("LAUNCH_MIN_COMMIT_GIB", "-1"), ("LAUNCH_MEMORY_POLL_SEC", "nan"),
                     ("LAUNCH_MIN_PHYSICAL_GIB", "inf")]
    saved = {k: os.environ.get(k) for k in
             ("LAUNCH_MIN_COMMIT_GIB", "LAUNCH_MIN_PHYSICAL_GIB", "LAUNCH_MEMORY_POLL_SEC")}
    for var, value in bad_overrides:
        for k, v in saved.items():
            os.environ.pop(k, None)
        os.environ[var] = value
        try:
            mod.floors_from_env()
        except mod.ConfigError as exc:
            if var in str(exc):
                ok("invalid override %s=%s names its variable" % (var, value))
            else:
                bad("invalid override %s=%s" % (var, value), "message does not name the variable: %s" % exc)
        except Exception as exc:
            bad("invalid override %s=%s" % (var, value), "raised %r instead of ConfigError" % (exc,))
        else:
            bad("invalid override %s=%s" % (var, value), "accepted as configuration")
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    # and the defaults are the plan's
    for k in saved:
        os.environ.pop(k, None)
    floors = mod.floors_from_env()
    if floors.commit_gib == floors.physical_gib == mod.JOB_FLOOR_GIB > 0 and floors.poll_sec > 0:
        ok("with nothing set, one job floor holds for commit and for physical memory")
    else:
        bad("defaults", "%r" % (tuple(floors),))

# ---- 5. production smoke: the real Windows binding, not a stub
if mod is None:
    bad("production read_snapshot", "tools/launch_memory.py missing or unimportable")
elif sys.platform != "win32" or sys.maxsize <= 2 ** 32:
    bad("production read_snapshot", "this runtime is not 64-bit Windows (platform=%s)" % sys.platform)
else:
    try:
        commit, physical = mod.read_snapshot()
    except Exception as exc:
        bad("production read_snapshot", "raised %r" % (exc,))
    else:
        if commit > 0 and physical > 0:
            ok("production read_snapshot samples positive commit (%.2f GiB) and physical (%.2f GiB)"
               % (commit, physical))
        else:
            bad("production read_snapshot", "non-positive readings %.3f / %.3f" % (commit, physical))

# ---- 5b. `check`: one sample, refuse at once (the sidecar form)
def run_check(mod, reading, floors, label="seat-a", holders=lambda: "llama-server 22.8 GiB"):
    """Drive check_headroom over one planted reading; return (code, lines, reads)."""
    state = {"n": 0}
    lines = []

    def read():
        state["n"] += 1
        if isinstance(reading, Exception):
            raise reading
        return reading

    code = mod.check_headroom(read, lines.append, floors, label, read_holders=holders)
    return code, lines, state["n"]


if mod is None or not hasattr(mod, "check_headroom"):
    for label in ("check refuses a low reading with exit 3", "check admits a high reading with exit 0",
                  "check warns and admits on an unreadable sample"):
        bad(label, "launch_memory.check_headroom is missing")
else:
    code, lines, reads = run_check(mod, (1.7, 2.6), mod.Floors(12.0, 8.0, 20.0))
    want = ("REFUSED memory headroom for seat-a: commit 1.70 GiB free, physical 2.60 GiB free; "
            "floors commit 12.00 GiB, physical 8.00 GiB; top holders llama-server 22.8 GiB")
    if code == 3 and lines == [want] and reads == 1:
        ok("check refuses a low reading with exit 3 and one REFUSED line naming both floors and holders")
    else:
        bad("check refuses a low reading with exit 3", "code=%r reads=%r lines=%r" % (code, reads, lines))
    code, lines, reads = run_check(mod, (1.7, 99.0), mod.Floors(12.0, 8.0, 20.0))
    if code == 3 and lines and lines[0].startswith("REFUSED "):
        ok("check refuses when only the commit floor is short")
    else:
        bad("check refuses when only the commit floor is short", "code=%r lines=%r" % (code, lines))
    code, lines, reads = run_check(mod, (100.0, 50.0), mod.Floors(12.0, 8.0, 20.0))
    if code == 0 and lines == [] and reads == 1:
        ok("check admits a high reading with exit 0, silently, after one sample")
    else:
        bad("check admits a high reading with exit 0", "code=%r reads=%r lines=%r" % (code, reads, lines))
    code, lines, reads = run_check(mod, RuntimeError("planted unreadable sample"), mod.Floors(12.0, 8.0, 20.0))
    if code == 0 and len(lines) == 1 and lines[0].startswith("WARNING ") and "planted unreadable sample" in lines[0]:
        ok("check warns once and admits on an unreadable sample")
    else:
        bad("check warns and admits on an unreadable sample", "code=%r lines=%r" % (code, lines))

    def broken_list():
        raise OSError("no process table")
    code, lines, reads = run_check(mod, (1.0, 1.0), mod.Floors(12.0, 8.0, 20.0), holders=broken_list)
    if code == 3 and lines and lines[0].startswith("REFUSED ") and "top holders" not in lines[0]:
        ok("check still refuses when the holder list is unreadable")
    else:
        bad("check still refuses when the holder list is unreadable", "code=%r lines=%r" % (code, lines))


def cli(args, env_extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("LAUNCH_MIN_COMMIT_GIB", "LAUNCH_MIN_PHYSICAL_GIB", "LAUNCH_MEMORY_POLL_SEC")}
    env.update(env_extra)
    return subprocess.run([sys.executable, str(TOOL)] + args, capture_output=True, text=True, env=env)


proc = cli(["check", "--label", "cli-seat"], {"LAUNCH_MIN_COMMIT_GIB": "abc"})
if proc.returncode == 2 and "LAUNCH_MIN_COMMIT_GIB" in proc.stderr:
    ok("check exits 2 on a broken override, naming the variable")
else:
    bad("check exits 2 on a broken override", "rc=%r err=%r" % (proc.returncode, proc.stderr[-300:]))
proc = cli(["check", "--label", "cli-seat"],
           {"LAUNCH_MIN_COMMIT_GIB": "1000000", "LAUNCH_MIN_PHYSICAL_GIB": "1000000"})
if proc.returncode == 3 and "REFUSED memory headroom for cli-seat:" in proc.stderr:
    ok("check CLI exits 3 with the REFUSED line under an unreachable floor")
else:
    bad("check CLI exits 3 under an unreachable floor", "rc=%r err=%r" % (proc.returncode, proc.stderr[-300:]))
proc = cli(["check", "--label", "cli-seat"], {"LAUNCH_MIN_COMMIT_GIB": "0", "LAUNCH_MIN_PHYSICAL_GIB": "0"})
if proc.returncode == 0 and proc.stderr.strip() == "":
    ok("check CLI exits 0 silently with the floors off")
else:
    bad("check CLI exits 0 with the floors off", "rc=%r err=%r" % (proc.returncode, proc.stderr[-300:]))

print("%d cases, %s" % (ran, "all passed" if not fail else "FAILURES above"))
print("PASS test_launch_memory" if not fail else "FAIL test_launch_memory")
sys.exit(fail)
