#!/usr/bin/env python3
"""The Windows process table, read in process: one Toolhelp32 listing, then each process's own handle for its
times and command line. The one reader for `tools/reap.py` (every launch and kill check), `tools/tree_cpu.py`,
`runaway_scan_reaper.py` and `_bounded_run.py`. It spawns nothing, where
Get-CimInstance starts a PowerShell that takes seconds and so needs a time bound that load outruns. The listing
takes tens of milliseconds; a command line is read from its process's memory, so the whole table takes seconds on
a loaded machine. No call here waits for another process to act, so none takes a bound.

A read that fails raises OSError: a listing that cannot be taken, or a command-line read that cannot read this
process's own (with that broken, every row would read as having no command). One process that cannot be opened
(system, protected) or has exited is no failure: its row keeps an empty `cmd` and `start` and a None `cpu`. No
launcher, seat or harness-owned process is one this user cannot open.

`tree` is the one walk down from a parent pid. CLI: `python3 .claude/hooks/_win_processes.py <pid>` prints that
tree's pids, parents first, one per line (exit 1 with none when no process holds <pid> or the listing fails);
`--folder <pid>` prints the folder that process works in (exit 1 when it cannot be read).
"""
import contextlib
import ctypes
import os
import sys
import time
from ctypes import wintypes

# PROCESS_QUERY_LIMITED_INFORMATION: enough for the image path, times, memory counters and command line.
QUERY_LIMITED = 0x1000
TERMINATE = 0x0001
VM_READ = 0x0010
_PROCESS_BASIC_INFORMATION = 0
_PROCESS_COMMAND_LINE_INFORMATION = 60
# 64-bit offsets: PEB.ProcessParameters, then RTL_USER_PROCESS_PARAMETERS.CurrentDirectory.
_PEB_PARAMETERS = 0x20
_PARAMETERS_FOLDER = 0x38


class ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("ppid", wintypes.DWORD), ("pri", wintypes.LONG), ("flags", wintypes.DWORD),
                ("exe", ctypes.c_wchar * 260)]


class MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            "PrivateUsage")]


class BasicInformation(ctypes.Structure):
    _fields_ = [("ExitStatus", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
                ("AffinityMask", ctypes.c_void_p), ("BasePriority", ctypes.c_void_p),
                ("UniqueProcessId", ctypes.c_void_p), ("ParentProcessId", ctypes.c_void_p)]


class UnicodeString(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]


_API = None  # (kernel32, ntdll); a proof plants it


def _api():
    global _API
    if _API is not None:
        return _API
    if os.name != "nt":
        raise OSError("the Win32 process table exists on Windows only")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
    k32.ReadProcessMemory.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                      ctypes.c_void_p)
    k32.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    ntdll.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                ctypes.POINTER(wintypes.ULONG))
    _API = (k32, ntdll)
    return _API


def listing():
    """[(pid, ppid, image name)] for every process."""
    k32 = _api()[0]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise OSError("CreateToolhelp32Snapshot failed")
    listed = []
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(ProcessEntry)
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            listed.append((entry.pid, entry.ppid, entry.exe))
            more = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    if not listed:
        raise OSError("the process snapshot lists no process")
    return listed


def open_process(pid, access=QUERY_LIMITED):
    """A handle to close with `close`, or None."""
    return _api()[0].OpenProcess(access, False, pid) or None


def close(handle):
    if handle:
        _api()[0].CloseHandle(handle)


def terminate(handle):
    """True when the process behind a handle opened with TERMINATE was told to end."""
    return bool(_api()[0].TerminateProcess(handle, 1))


def exit_code(handle):
    """None while the process runs, else its exit code; 1 when unreadable."""
    code = wintypes.DWORD()
    if not _api()[0].GetExitCodeProcess(handle, ctypes.byref(code)):
        return 1
    return None if code.value == 259 else code.value  # STILL_ACTIVE


def running(handle):
    """False once the process has exited (its handle still opens while any other holds it) or when unreadable."""
    return exit_code(handle) is None


def times(handle):
    """(created, kernel, user) in 100 ns units, `created` since 1601; None when unreadable."""
    created, exited, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
    if not _api()[0].GetProcessTimes(handle, *(ctypes.byref(t) for t in (created, exited, kernel, user))):
        return None
    return created.value, kernel.value, user.value


def starts_after(parent, child):
    """True when the row `parent` started after the row `child`: its pid was reused, so it did not launch the
    child. Rows carry `start` as `table` writes it; a missing one rules nothing out."""
    p, c = (parent or {}).get("start") or "", (child or {}).get("start") or ""
    return bool(p and c and p > c)


@contextlib.contextmanager
def tree(root, access=QUERY_LIMITED):
    """{pid: handle} for `root` and every process below it, parents first. Each handle stays open until exit, so no
    member's pid can be reused meanwhile. Windows keeps a dead parent's number on its children and hands it to a new
    process, so a listed child joins only when it was created no earlier than the process holding its parent pid;
    one that cannot be opened or timed is not proven and stays out with all below it. Empty when nothing holds
    `root`; raises OSError when the listing cannot be taken."""
    children = {}
    for pid, ppid, _name in listing():
        children.setdefault(ppid, []).append(pid)
    members, born = {}, {}

    def join(pid, parent_born):
        handle = open_process(pid, access)
        if not handle:
            return False
        read = times(handle)
        if not read or read[0] < parent_born:
            close(handle)
            return False
        members[pid], born[pid] = handle, read[0]
        return True

    try:
        queue = [root] if join(root, 0) else []
        for parent in queue:  # grows while walked: breadth first
            queue += [pid for pid in children.get(parent, ()) if pid not in members and join(pid, born[parent])]
        yield members
    finally:
        for handle in members.values():
            close(handle)


def command_line(handle):
    """The process's command line, or ''."""
    query = _api()[1].NtQueryInformationProcess
    need = wintypes.ULONG(0)
    query(handle, _PROCESS_COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(need))
    if not need.value:
        return ""
    raw = ctypes.create_string_buffer(need.value)
    if query(handle, _PROCESS_COMMAND_LINE_INFORMATION, raw, need.value, ctypes.byref(need)) != 0:
        return ""
    us = UnicodeString.from_buffer(raw)
    return ctypes.string_at(us.Buffer, us.Length).decode("utf-16-le", "replace") if us.Buffer else ""


def folder(pid):
    """The folder a 64-bit process works in now, or '' when it cannot be read."""
    handle = open_process(pid, QUERY_LIMITED | VM_READ)
    if not handle:
        return ""

    def read(address, into):
        return address and _api()[0].ReadProcessMemory(handle, address, ctypes.byref(into), ctypes.sizeof(into), None)

    try:
        basic, parameters, name = BasicInformation(), ctypes.c_void_p(), UnicodeString()
        if _api()[1].NtQueryInformationProcess(handle, _PROCESS_BASIC_INFORMATION, ctypes.byref(basic),
                                               ctypes.sizeof(basic), None) != 0:
            return ""
        if not read(basic.PebBaseAddress and basic.PebBaseAddress + _PEB_PARAMETERS, parameters) \
                or not read(parameters.value and parameters.value + _PARAMETERS_FOLDER, name) or not name.Length:
            return ""
        text = ctypes.create_string_buffer(name.Length)
        return text.raw.decode("utf-16-le", "replace") if read(name.Buffer, text) else ""
    finally:
        close(handle)


def image_path(handle):
    """The full path of the process's image, or ''."""
    size = wintypes.DWORD(1024)
    buf = ctypes.create_unicode_buffer(size.value)
    return buf.value if _api()[0].QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""


def private_bytes(handle):
    """Private memory in bytes, or None."""
    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not _api()[0].K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return None
    return counters.PrivateUsage


def table():
    """{pid: {pid, ppid, name, cmd, start, cpu}} for every process: `start` local '%Y-%m-%d %H:%M:%S', `cpu`
    the cumulative user+kernel seconds."""
    out = {}
    for pid, ppid, name in listing():
        cmd, start, cpu = "", "", None
        handle = open_process(pid)
        if handle:
            try:
                read = times(handle)
                if read:
                    created, kernel, user = read
                    start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created / 1e7 - 11644473600))
                    cpu = int((kernel + user) / 10000000)
                cmd = command_line(handle)
            finally:
                close(handle)
        out[pid] = {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "start": start, "cpu": cpu}
    if not out.get(os.getpid(), {}).get("cmd"):
        raise OSError("this process's own command line cannot be read")
    return out


def main(argv):
    wants_folder = argv[:1] == ["--folder"]
    argv = argv[1:] if wants_folder else argv
    if len(argv) != 1 or not argv[0].isdigit():
        print("accepts: [--folder] and one Windows pid\nexample: python3 .claude/hooks/_win_processes.py 4242",
              file=sys.stderr)
        return 2
    if wants_folder:
        found = folder(int(argv[0]))
        print(found, end="")
        return 0 if found else 1
    try:
        with tree(int(argv[0])) as members:
            pids = list(members)
    except OSError as exc:
        print("_win_processes: process list unreadable (%s)" % exc, file=sys.stderr)
        return 1
    for pid in pids:
        print(pid)
    return 0 if pids else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
