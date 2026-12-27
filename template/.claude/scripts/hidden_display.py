#!/usr/bin/env python3
"""Run a command whose windows nobody at this machine sees: the Windows counterpart of `xvfb-run`.

    python3 .claude/scripts/hidden_display.py <command> [args...]

An agent's engine windows open over whatever the owner is doing. On Windows the command, and every process it
starts, gets a second desktop: its windows draw at full speed and are captured as usual, and never appear, take the
keyboard or hold the mouse. Elsewhere the command runs as given.
It keeps the caller's stdio and working folder, waits, and ends with the command's own exit code (a crash's NTSTATUS
included). The command ends when this process does, because nobody would see a hidden one left running. When Windows
refuses the desktop, one stderr line says so and the command runs on the visible one.
"""
import os
import subprocess
import sys

DESKTOP = "agent-runs"
GENERIC_ALL = 0x10000000
STARTF_USESTDHANDLES = 0x100
INFINITE = 0xFFFFFFFF
CREATE_SUSPENDED = 0x4
JOB_LIMITS = 9
# The command dies with the job. What it starts stays out of it, so a build server a test run starts lives on for the next.
KILL_ON_CLOSE, CHILDREN_STAY_OUT = 0x2000, 0x1000


def _run_windows(argv):
    import ctypes
    from ctypes import wintypes as w

    class StartupInfo(ctypes.Structure):
        _fields_ = ([("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR)]
                    + [(name, w.DWORD) for name in ("x", "y", "width", "height", "columns", "rows", "fill", "flags")]
                    + [("show", w.WORD), ("reserved2_size", w.WORD), ("reserved2", ctypes.c_void_p)]
                    + [(name, w.HANDLE) for name in ("stdin", "stdout", "stderr")])

    class ProcessInfo(ctypes.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

    class JobLimits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD), ("sizes", ctypes.c_size_t * 2),
                    ("processes", w.DWORD), ("affinity", ctypes.c_size_t), ("priority", w.DWORD * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel, user = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.restype = w.HANDLE
    user.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
    kernel.GetStdHandle.restype = w.HANDLE
    kernel.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.ResumeThread.argtypes = [w.HANDLE]
    # Held open until this process ends: the desktop lives as long as someone holds it.
    if not user.CreateDesktopW(DESKTOP, None, None, 0, GENERIC_ALL, None):
        print(f"hidden_display: no hidden desktop (Windows error {ctypes.get_last_error()}); its windows will show",
              file=sys.stderr, flush=True)
        return subprocess.run(argv).returncode
    start, made = StartupInfo(), ProcessInfo()
    start.cb, start.desktop, start.flags = ctypes.sizeof(start), DESKTOP, STARTF_USESTDHANDLES
    for name, number in (("stdin", -10), ("stdout", -11), ("stderr", -12)):
        handle = kernel.GetStdHandle(w.DWORD(number & 0xFFFFFFFF))
        if handle:
            kernel.SetHandleInformation(handle, 1, 1)
        setattr(start, name, handle)
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    if not kernel.CreateProcessW(None, line, None, None, True, CREATE_SUSPENDED, None, None, ctypes.byref(start),
                                 ctypes.byref(made)):
        print(f"hidden_display: cannot start {argv[0]} (Windows error {ctypes.get_last_error()})", file=sys.stderr)
        return 127
    job, limits = kernel.CreateJobObjectW(None, None), JobLimits(flags=KILL_ON_CLOSE | CHILDREN_STAY_OUT)
    if not (kernel.SetInformationJobObject(job, JOB_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, made.process)):
        print(f"hidden_display: {argv[0]} may outlive this process (Windows error {ctypes.get_last_error()})",
              file=sys.stderr, flush=True)
    kernel.ResumeThread(made.thread)
    kernel.CloseHandle(made.thread)
    kernel.WaitForSingleObject(made.process, INFINITE)
    code = w.DWORD()
    kernel.GetExitCodeProcess(made.process, ctypes.byref(code))
    return code.value


def main(argv):
    if not argv:
        print("accepts: <command> [args...]\nexample: hidden_display.py game.exe --path .", file=sys.stderr)
        return 2
    if os.name != "nt":
        os.execvp(argv[0], argv)
    return _run_windows(argv)


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code if code < 0x80000000 else code - 0x100000000)
