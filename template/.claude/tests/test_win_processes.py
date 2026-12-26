#!/usr/bin/env python3
"""Proof for hooks/_win_processes.py, the Windows process-table reader.

The Win32 calls are planted, so the cases decide what the reader does with their answers on any OS: the
command-line parse, a failed listing, one unopenable process, a liveness read,
and a command-line read that is broken for every process. The last case reads this machine's live table on Windows.

    python3 .claude/tests/test_win_processes.py
"""
import contextlib
import ctypes
import io
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
import _win_processes as w  # noqa: E402

cases = []


def case(label, decide):
    try:
        ok, got = decide()
    except Exception as exc:  # noqa: BLE001
        ok, got = False, repr(exc)
    cases.append((label, ok, got))


def raises_oserror(call):
    try:
        got = call()
    except OSError as exc:
        return True, str(exc)
    return False, got


class Fake:
    def __init__(self, **calls):
        self.__dict__.update(calls)


def ntdll_answering(text):
    """NtQueryInformationProcess class 60: a UNICODE_STRING whose buffer follows it, sized by a first call."""
    raw = text.encode("utf-16-le")

    def query(handle, info_class, buf, size, need):
        head = ctypes.sizeof(w.UnicodeString)
        need._obj.value = head + len(raw)
        if buf is None:
            return -1
        us = w.UnicodeString.from_buffer(buf)
        us.Length = us.MaximumLength = len(raw)
        us.Buffer = ctypes.addressof(buf) + head
        ctypes.memmove(us.Buffer, raw, len(raw))
        return 0
    return Fake(NtQueryInformationProcess=query)


def with_attrs(plant, call):
    real = {name: getattr(w, name) for name in plant}
    for name, value in plant.items():
        setattr(w, name, value)
    try:
        return call()
    finally:
        for name, value in real.items():
            setattr(w, name, value)


ME = os.getpid()
LISTED = [(4, 0, "System"), (ME, 1, "python.exe"), (900, ME, "bash.exe")]


def planted_table(commands, unopenable=()):
    return with_attrs({"listing": lambda: LISTED,
                       "open_process": lambda pid, *a: None if pid in unopenable else pid,
                       "close": lambda handle: None,
                       "times": lambda handle: (133000000000000000, 20000000, 10000000),
                       "command_line": lambda handle: commands.get(handle, "")},
                      w.table)


def main():
    text = 'bash ".claude/scripts/x.sh" -m é \U0001f600'
    case("the command line is parsed from the UNICODE_STRING the query fills",
         lambda: (with_attrs({"_API": (None, ntdll_answering(text))}, lambda: w.command_line(1)) == text, text))
    case("a query that answers no size reads as an empty command line",
         lambda: (with_attrs({"_API": (None, Fake(NtQueryInformationProcess=lambda *a: -1))},
                             lambda: w.command_line(1)) == "", None))

    def failed_snapshot():
        k32 = Fake(CreateToolhelp32Snapshot=lambda *a: ctypes.c_void_p(-1).value)
        return with_attrs({"_API": (k32, None)}, lambda: raises_oserror(w.table))
    case("a failed snapshot raises OSError, never an empty table", failed_snapshot)

    def empty_snapshot():
        k32 = Fake(CreateToolhelp32Snapshot=lambda *a: 7, Process32FirstW=lambda *a: 0, CloseHandle=lambda h: 1)
        return with_attrs({"_API": (k32, None)}, lambda: raises_oserror(w.listing))
    case("a snapshot that lists no process raises OSError", empty_snapshot)

    def unopenable():
        got = planted_table({ME: "python proof", 900: "bash x.sh"}, unopenable={4})
        return (got[4] == {"pid": 4, "ppid": 0, "name": "System", "cmd": "", "start": "", "cpu": None}
                and got[900]["cmd"] == "bash x.sh" and got[900]["ppid"] == ME and got[900]["cpu"] == 3), got
    case("a process that cannot be opened keeps an empty row and the rest are read", unopenable)
    case("a command-line read that cannot read this process itself raises OSError",
         lambda: raises_oserror(lambda: planted_table({})))

    def liveness(answered, code):
        def exit_code(handle, out):
            out._obj.value = code
            return answered
        return with_attrs({"_API": (Fake(GetExitCodeProcess=exit_code), None)}, lambda: w.running(1))
    case("a process still active is running", lambda: (liveness(1, 259) is True, None))
    case("an exited process, or one whose exit code cannot be read, is not running",
         lambda: ((liveness(1, 0), liveness(0, 259)) == (False, False), None))

    # pid: (parent pid, created). 20 names 10 as parent but started before the process now holding pid 10, so
    # pid 10 was reused and 20 (with 21 below it) is a stranger. 30 cannot be opened, so nothing proves it.
    FAMILY = {10: (1, 500), 11: (10, 600), 12: (11, 700), 20: (10, 100), 21: (20, 200), 30: (10, 900)}

    def family(call, unopenable=(30,), ended=None, closed=None):
        return with_attrs({"listing": lambda: [(pid, ppid, "x") for pid, (ppid, _) in FAMILY.items()],
                           "open_process": lambda pid, *a: None if pid in unopenable or pid not in FAMILY else pid,
                           "close": (lambda handle: None) if closed is None else closed.append,
                           "times": lambda handle: (FAMILY[handle][1], 20000000, 10000000),
                           "terminate": lambda handle: ended.append(handle)}, call)

    def walk():
        closed = []

        def members():
            with w.tree(10) as got:
                return list(got), list(closed)
        got, early = family(members, closed=closed)
        return got == [10, 11, 12] and early == [20] and sorted(closed) == [10, 11, 12, 20], (got, early, closed)
    case("a child that started before the holder of its parent pid is no descendant; handles stay open until exit", walk)

    def gone_root():
        def members():
            with w.tree(999) as got:
                return dict(got)
        return family(members) == {}, None
    case("a root nothing holds has no tree", gone_root)

    def cli():
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = family(lambda: w.main(["10"]))
        return rc == 0 and out.getvalue().split() == ["10", "11", "12"], (rc, out.getvalue())
    case("the CLI prints the verified tree, parents first", cli)

    if os.name == "nt":
        def live():
            me = w.table()[ME]
            return (me["ppid"] == os.getppid() and os.path.basename(__file__) in me["cmd"]
                    and bool(me["start"]) and me["cpu"] is not None), me
        case("the live table holds this process, its parent and its command line", live)

        def folder():
            with tempfile.TemporaryDirectory() as where:
                with subprocess.Popen([sys.executable, "-c", "input()"], cwd=where, stdin=subprocess.PIPE) as child:
                    try:
                        out = io.StringIO()
                        with contextlib.redirect_stdout(out):
                            rc = w.main(["--folder", str(child.pid)])
                        return rc == 0 and os.path.samefile(out.getvalue(), where), (rc, out.getvalue())
                    finally:
                        child.communicate(b"\n")
        case("the CLI prints the folder another process works in", folder)
        case("a process that cannot be opened has no folder", lambda: (w.folder(4) == "", w.folder(4)))

    failures = [c for c in cases if not c[1]]
    for label, ok, got in cases:
        print("%-4s %s%s" % ("ok" if ok else "FAIL", label, "" if ok else "  got=%r" % (got,)))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
