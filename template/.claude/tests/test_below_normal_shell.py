"""Proof for scripts/lib/below_normal_shell.sh: it runs its one shell-string argument and passes the
command's output and exit status through, so a CLI using it as CLAUDE_CODE_SHELL_PREFIX sees every
command exactly as it would unprefixed — and it routes a hook command differently from the arm's
heavy work: a hook keeps the caller's priority (the CLI's normal class) while every other command
runs at below-normal, because a below-normal hook is starved for tens of seconds when normal-priority
work fills the CPUs, and a hook is on the per-tool-call control path.

    python3 .claude/tests/test_below_normal_shell.py
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from sidecar_launch import git_bash  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lib" / "below_normal_shell.sh"
BASH = git_bash()
failures = 0

NORMAL = "0x20"
BELOW_NORMAL = "0x4000"
PRIORITY_PROBE = """\
import ctypes
k = ctypes.WinDLL("kernel32")
k.GetCurrentProcess.restype = ctypes.c_void_p
k.GetPriorityClass.argtypes = [ctypes.c_void_p]
print(hex(k.GetPriorityClass(k.GetCurrentProcess())))
"""


def check(label, ok, detail=""):
    global failures
    print(f"{'ok' if ok else 'FAIL'} {label}" + ("" if ok else f" :: {detail}"))
    failures += not ok


def priority_of(command, caller=NORMAL):
    """The priority class the wrapper gives `command`'s child, read from inside that child.

    The caller (the bash that runs the wrapper) is launched at the class this proof sets itself, never at the
    class this process inherited, so the proof holds under any parent: the land runner runs the battery below
    normal, a session runs it at normal."""
    r = subprocess.run([BASH, str(SCRIPT), command], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       creationflags=int(caller, 16))
    return r.stdout.strip(), r


if BASH is None:
    print("CANNOT RUN: bash not on PATH")
    sys.exit(1)
r = subprocess.run([BASH, str(SCRIPT), "printf '%s|%s' one 'two words'"], capture_output=True, text=True,
                   stdin=subprocess.DEVNULL)
check("the shell string runs as one command", r.returncode == 0 and r.stdout == "one|two words", (r.returncode, r.stdout, r.stderr))
r = subprocess.run([BASH, str(SCRIPT), "echo err >&2; exit 7"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
check("exit status and stderr pass through", r.returncode == 7 and r.stderr.strip() == "err", (r.returncode, r.stderr))
r = subprocess.run([BASH, str(SCRIPT), "cat"], input="payload", capture_output=True, text=True)
check("stdin reaches the command", r.returncode == 0 and r.stdout == "payload", (r.returncode, r.stdout))
r = subprocess.run([BASH, str(SCRIPT), "cat; : \"C:/repo/.claude/hooks/probe.py\""], input="hook payload",
                   capture_output=True, text=True)
check("stdin reaches a hook command", r.returncode == 0 and r.stdout == "hook payload", (r.returncode, r.stdout))

if os.name == "nt":
    tmp = tempfile.TemporaryDirectory(prefix="below-normal-")
    probe = Path(tmp.name) / "priority_probe.py"
    probe.write_text(PRIORITY_PROBE, encoding="utf-8", newline="\n")
    plain, hook, compound = f'"{sys.executable}" "{probe}"', \
        f'"{sys.executable}" "{probe}" "C:/repo/.claude/hooks/probe.py"', \
        f'if true; then "{sys.executable}" "{probe}" "C:/repo/.claude/hooks/probe.py"; fi'
    got, r = priority_of(plain)
    check("a non-hook command runs below normal", got == BELOW_NORMAL, (got, r.stdout, r.stderr))
    got, r = priority_of(hook)
    check("a hook command keeps the caller's normal priority", got == NORMAL, (got, r.stdout, r.stderr))
    got, r = priority_of(compound)
    check("a hook inside a compound shell string is exempt too", got == NORMAL, (got, r.stdout, r.stderr))
    got, r = priority_of(f'"{sys.executable}" "{probe}" "C:\\repo\\.claude\\hooks\\probe.py"')
    check("a hook path in Windows separators is exempt too", got == NORMAL, (got, r.stdout, r.stderr))
    got, r = priority_of(hook, caller=BELOW_NORMAL)
    check("a hook from a below-normal caller stays below normal", got == BELOW_NORMAL, (got, r.stdout, r.stderr))
    got, r = priority_of(plain, caller=BELOW_NORMAL)
    check("a non-hook command from a below-normal caller keeps below normal, never idle", got == BELOW_NORMAL,
          (got, r.stdout, r.stderr))
    tmp.cleanup()
else:
    print("ok (skipped priority cases: not Windows)")
print("all ok" if not failures else f"{failures} failure(s)")
sys.exit(int(bool(failures)))
