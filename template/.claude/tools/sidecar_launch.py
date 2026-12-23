#!/usr/bin/env python3
"""Git Bash for Python callers, and one job run from Python with the memory retry.

`git_bash` exists because `subprocess.run(["bash", ...])` is WRONG on this machine and fails in a way that blames the
script. Windows Python resolves a bare `bash` against the Windows PATH, where the first hit is
`C:\\Windows\\System32\\bash.exe` -- **WSL's** bash, a different filesystem namespace. Measured 2026-08-20: it
reports a WSL-side `HOME=/home/<user>`, so every `$HOME`-relative credential path misses and a script claims the
account is not logged in, on a machine that is logged in. Nothing errors at the shell level; the symptom names the
wrong subsystem entirely. Every Python caller that needs a bash routes through here.
"""
import os
import subprocess
import sys

from _supervised_launch import launch as supervised_launch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))
import _msys  # noqa: E402


def git_bash():
    """A POSIX bash that shares the user's Windows HOME: `SIDECAR_BASH` when set, else `_msys.bash()`, which
    never returns the System32 WSL shim. Raises when neither names one, since a launch must not fall back to it."""
    if os.environ.get("SIDECAR_BASH"):
        return os.environ["SIDECAR_BASH"]
    found = _msys.bash()
    if found:
        return found
    raise RuntimeError(
        "no Git Bash found and the only `bash` on PATH is the WSL shim, which does not share "
        "this user's HOME. Set SIDECAR_BASH to a POSIX bash that does."
    )


RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "job_runner.py")


def run_launcher(plan, args, cwd, timeout=1800, env=None):
    """Run one job on `plan` through the runner: wait for memory, retry exit 12, and return the final
    CompletedProcess."""
    cmd = [sys.executable, RUNNER, str(plan)] + [str(a) for a in args]
    merged = dict(os.environ)
    if env:
        merged.update(env)
    label = str(plan)
    for index in range(3, len(cmd) - 1):
        if cmd[index] == '-l':
            label = cmd[index + 1]
            break
    result = None

    def child():
        nonlocal result
        result = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                                timeout=timeout, env=merged, stdin=subprocess.DEVNULL)
        return result.returncode

    supervised_launch(label, child, merged)
    return result


if __name__ == "__main__":
    print(git_bash())
