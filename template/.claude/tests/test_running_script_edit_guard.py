#!/usr/bin/env python3
"""Re-runnable proof for hooks/running_script_edit_guard.py.

Two failure classes it must not repeat: warning because a command line merely NAMED the script (a peer's grep,
a `bash -c` wrapper string), and going silent when the process table could not be read, which reads as
"nothing running". Planted tables and planted failed reads; the last case runs the real hook end to end.

    python3 .claude/tests/test_running_script_edit_guard.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "running_script_edit_guard.py")
spec = importlib.util.spec_from_file_location("rseg", HOOK)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

S = ".claude/scripts/opencode_sidecar.sh"
ME = os.getpid()


def rows(*pairs):
    return {pid: {"ppid": 1, "cmd": cmd} for pid, cmd in pairs}


TABLE = rows(
    (100, f'"C:\\Program Files\\Git\\usr\\bin\\bash.exe" {S} -m alpha -D pointer'),
    (101, f'"C:\\Program Files\\Git\\bin\\bash.exe" -c "source /c/u/snap.sh; bash {S} --check"'),
    (102, f"grep -n oc_live_probe {S}"),
    (103, f"python3 .claude/tools/x.py --launcher {S}"),
    (105, f"timeout 600 bash {S} -m beta"),
    (106, f"C:/repo/{S} -m gamma"),
    (107, f"git log --oneline -- {S}"),
    (ME, f"bash {S} -m self"),
)

cases = []


def case(label, decide):
    """`decide` returns (verdict, what was observed); a raise is that case's failure, not the proof's end."""
    try:
        ok, got = decide()
    except Exception as exc:  # noqa: BLE001
        ok, got = False, repr(exc)
    cases.append((label, ok, got))


def raising(exc):
    def scan():
        raise exc
    return scan


def planted_script(tmp):
    os.makedirs(os.path.join(tmp, ".claude", "scripts"), exist_ok=True)
    path = os.path.join(tmp, ".claude", "scripts", "opencode_sidecar.sh")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/bash\n")
    return path


def edit(path):
    return {"tool_name": "Edit", "tool_input": {"file_path": path}}


def lost(result):
    """The advisory of a read that failed: it names the script and says the check was lost, never a finding."""
    text = (result or {}).get("context", "")
    return "CHECK LOST" in text and "opencode_sidecar.sh" in text and "RUNNING INSTANCE DETECTED" not in text


def main():
    inv = lambda cmd: (g._is_invocation(cmd, "opencode_sidecar.sh"), cmd)  # noqa: E731
    not_inv = lambda cmd: (not g._is_invocation(cmd, "opencode_sidecar.sh"), cmd)  # noqa: E731
    case("bash <script> args IS an invocation", lambda: inv(f"bash {S} -m alpha"))
    case("a quoted absolute bash.exe path still counts",
         lambda: inv(f'"C:\\Program Files\\Git\\usr\\bin\\bash.exe" {S} -m alpha'))
    case("timeout N bash <script> passes through to the shell", lambda: inv(f"timeout 600 bash {S}"))
    case("the script run directly as the program counts", lambda: inv(f"C:/repo/{S} -m gamma"))
    case("a bash -c wrapper STRING is not an invocation", lambda: not_inv(f'bash -c "source snap; bash {S} --check"'))
    case("pwsh -Command mentioning the path is not an invocation", lambda: not_inv(f'pwsh -Command "cat {S}"'))
    case("grep on the script is a noun, not an invocation", lambda: not_inv(f"grep -n foo {S}"))
    case("git log -- <script> is a noun", lambda: not_inv(f"git log -- {S}"))
    case("an argument to a non-shell program is a mention", lambda: not_inv(f"python3 tool.py --launcher {S}"))
    case("a different script name never matches", lambda: not_inv("bash .claude/scripts/other_sidecar.sh -m beta"))

    def survivors():
        pids = sorted(int(h.split(" ", 1)[0]) for h in g.find_live_instances("opencode_sidecar.sh", scan=lambda: TABLE))
        return pids == [100, 105, 106], pids
    case("only the true invocations in a planted table are reported, never this hook's own chain", survivors)

    with tempfile.TemporaryDirectory() as tmp:
        script = planted_script(tmp)

        def warned():
            out = g.process(edit(script), scan=lambda: TABLE)
            return "RUNNING INSTANCE DETECTED" in (out or {}).get("context", ""), out
        case("an existing script with a planted live instance is warned about", warned)

        for label, exc in (("a failed process snapshot", OSError("CreateToolhelp32Snapshot failed")),
                           ("a `ps` that outran its bound", subprocess.TimeoutExpired("ps", 1)),
                           ("any other reader fault", ValueError("planted"))):
            def reported(exc=exc):
                out = g.process(edit(script), scan=raising(exc))
                return lost(out), out
            case(f"{label} is reported as the lost check, never read as nothing running", reported)

        def quiet():
            out = g.process(edit(script), scan=lambda: rows((102, f"grep x {S}")))
            return out is None, out
        case("a table read with nothing running is silent", quiet)

        def windows_read():
            real_sys, real_table = g.sys, g._win_processes.table
            g.sys, g._win_processes.table = types.SimpleNamespace(platform="win32"), lambda: TABLE
            try:
                out = g.process(edit(script))
            finally:
                g.sys, g._win_processes.table = real_sys, real_table
            return "100 " in (out or {}).get("context", ""), out
        case("on Windows the default read is the in-process reader", windows_read)

        def ps_read(returncode, stdout):
            real_sys, real_run = g.sys, g.subprocess.run
            g.sys = types.SimpleNamespace(platform="linux")
            g.subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode=returncode, stdout=stdout)
            try:
                return g.process(edit(script))
            finally:
                g.sys, g.subprocess.run = real_sys, real_run

        def ps_parsed():
            out = ps_read(0, f"    {ME}     1 python3 hook.py\n  100     1 bash {S} -m alpha\n")
            return "100 bash" in (out or {}).get("context", ""), out
        case("off Windows the `ps` rows are parsed and the live instance reported", ps_parsed)

        def ps_failed():
            outs = [ps_read(1, ""), ps_read(0, "")]
            return all(map(lost, outs)), outs
        case("a `ps` that exits non-zero or lists no row for this process is the lost check", ps_failed)

    # A file that does not exist yet has no running instance, so the table is never read for it.
    with tempfile.TemporaryDirectory() as tmp:
        def absent():
            scans = []
            g.process(edit(os.path.join(tmp, ".claude", "scripts", "opencode_sidecar.sh")),
                      scan=lambda: scans.append(1) or TABLE)
            return scans == [], scans
        case("a script that does not exist yet is never scanned for", absent)

        def not_guarded():
            out = g.process(edit("C:/repo/Source/Foo.cs"), scan=raising(OSError("never read")))
            return out is None, out
        case("a non-script edit never reads the table", not_guarded)

    # The one spawned case: the real hook imports, reads this machine's real table and, for a script nothing
    # runs, says nothing. A reader that failed would print the lost check here.
    with tempfile.TemporaryDirectory() as tmp:
        def spawned():
            os.makedirs(os.path.join(tmp, ".claude", "scripts"))
            path = os.path.join(tmp, ".claude", "scripts", "zz_nobody_runs_this_9f3.sh")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/bash\n")
            r = subprocess.run([sys.executable, HOOK], input=json.dumps(edit(path)), capture_output=True,
                               text=True, timeout=60, encoding="utf-8")
            got = (r.returncode, (r.stdout or "").strip()[:200], (r.stderr or "")[-200:])
            return r.returncode == 0 and not got[1], got
        case("e2e: a guarded script nothing runs exits 0 silently", spawned)

    def reused_ancestor():
        procs = {30: {"ppid": 20, "cmd": "hook", "start": "2026-01-01 00:00:02"},
                 20: {"ppid": 10, "cmd": "bash", "start": "2026-01-01 00:00:01"},
                 10: {"ppid": 1, "cmd": f"bash {S}", "start": "2026-01-01 00:00:03"}}
        got = g._ancestor_pids(procs, 30)
        return got == {30, 20}, got
    case("a process that started after its child holds a reused pid and is no ancestor", reused_ancestor)

    failures = [c for c in cases if not c[1]]
    for label, ok, got in cases:
        print("%-4s %s%s" % ("ok" if ok else "FAIL", label, "" if ok else "  got=%r" % (got,)))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
