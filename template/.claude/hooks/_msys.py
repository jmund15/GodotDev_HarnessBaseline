"""Git's MSYS tools by absolute path.

A pid a Git Bash script records is an MSYS pid, which only Git's own `ps`, `bash` and `/proc` can see. A
Windows PATH can carry Git's `cmd` folder without its `usr\\bin` (a pwsh runner's does), so a bare `ps`
is then missing and every probe of such a pid reads unknown. Callers resolve the tool, Git Bash (`bash`) and
Git's install (`git_root`) here instead, so one search and one fallback list answer every caller. Git's
usr\\bin\\bash.exe does not add /usr/bin to PATH, so a `bash -c` command names its tools by absolute path.
"""
import os
import shutil
import subprocess
import threading

_GIT_ROOTS = (r"C:\Program Files\Git", r"C:\Program Files (x86)\Git")


def _is_install(folder):
    return os.path.isdir(os.path.join(folder, "usr", "bin"))


def git_root(path=None):
    """The Git for Windows install every caller uses: the one whose `git` the PATH `path` (default: this process's)
    finds first, else the first default install present, else None. The `cmd` launcher (a pwsh runner's PATH) and
    the binary in `mingw64\\bin` (Git Bash's and a proof's PATH) both name it: the folder holding `usr\\bin`."""
    git = shutil.which("git", path=path)
    folder = os.path.dirname(os.path.abspath(git)) if git else None
    for _ in range(2 if folder else 0):
        folder = os.path.dirname(folder)
        if _is_install(folder):
            return folder
    return next((root for root in _GIT_ROOTS if _is_install(root)), None)


def tool(name):
    """On Windows, `name` from Git's usr\\bin first, since a PATH hit can be another tool of the same name (System32's
    bash.exe is the WSL shim); else from PATH; else the bare name (the call then fails as it always did, and the
    caller's unknown-answer path handles it)."""
    if os.name != "nt":
        return shutil.which(name) or name
    root = git_root()
    cand = os.path.join(root, "usr", "bin", name + ".exe") if root else None
    if cand and os.path.isfile(cand):
        return cand
    return shutil.which(name) or name


def bash():
    """Git Bash, or None on Windows when none is found. A bare `bash` from Windows Python is System32's WSL shim,
    whose HOME and `/proc` belong to another filesystem, so a launcher run through it misreports logins and an MSYS
    pid reads unknown. Windows order: the path Claude Code is told (`CLAUDE_CODE_GIT_BASH_PATH`), the install's
    `bin\\bash.exe` wrapper, its raw `usr\\bin\\bash.exe`, then a PATH `bash` outside System32. Elsewhere PATH's
    `bash`, else the bare name."""
    if os.name != "nt":
        return shutil.which("bash") or "bash"
    told = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if told and os.path.isfile(told):
        return told
    root = git_root()
    for rel in (("bin", "bash.exe"), ("usr", "bin", "bash.exe")) if root else ():
        cand = os.path.join(root, *rel)
        if os.path.isfile(cand):
            return cand
    found = shutil.which("bash")
    return found if found and "system32" not in found.lower() else None


def require_bash():
    """`bash()`, else a RuntimeError naming the fix, for a caller that must not fall back to WSL's shim."""
    found = bash()
    if found:
        return found
    raise RuntimeError("no Git Bash found and the only `bash` on PATH is the WSL shim, which does not share this "
                       "user's HOME. Set CLAUDE_CODE_GIT_BASH_PATH to Git Bash.")


def ps_pid_alive(pid, timeout=10):
    """True or False for an MSYS pid through Git's `ps -p`, None when ps answered nothing (it complained, or printed
    no header line). Raises OSError or SubprocessError when ps cannot run, so a caller picks its own fallback.
    The bench plugin, outside this repository, calls it."""
    r = subprocess.run([tool("ps"), "-p", str(pid)], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    lines = r.stdout.splitlines()
    if (r.returncode != 0 and r.stderr.strip()) or not lines:
        return None
    return any(ln.split()[:1] == [str(pid)] for ln in lines[1:])


_CMD_META = set('"&|<>^%!\r\n')


def resolve_argv(argv):
    """(argv, error) for a command a caller or config names. A separator-free name PATH lacks is an error line naming
    it on every platform, so a caller reports it instead of meeting a spawn error. CreateProcess applies no PATHEXT,
    so on Windows a bare `npx` never finds `npx.cmd`: the name is replaced by its PATH hit. A bare `bash` resolves
    through `bash()` instead, since a Windows-native PATH finds System32's WSL shim first, which cannot read a
    checkout path. A .cmd/.bat target runs under cmd.exe, which re-parses its arguments, so an argument carrying a
    cmd metacharacter is an error, never a quoted pass-through (`x"&echo y` would run `echo y`)."""
    name = argv[0]
    if os.sep in name or "/" in name:
        return argv, None
    if os.name == "nt" and name.lower() in ("bash", "bash.exe"):
        found = bash()
        if not found:
            return argv, "no Git Bash for %s: System32's bash is the WSL shim" % name
        return [found, *argv[1:]], None
    found = shutil.which(name)
    if not found:
        return argv, "command not found on PATH: " + name
    if os.name != "nt":
        return argv, None
    if found.lower().endswith((".cmd", ".bat")):
        bad = [a for a in argv[1:] if _CMD_META & set(a)]
        if bad:
            return argv, "refused: %s runs under cmd.exe, which would re-parse the argument %r" % (name, bad[0])
    return [found, *argv[1:]], None


_REGION_HOLDS = {}
_REGION_LOCK = threading.Lock()
_REGION_READY_S = 30


def hold_user_region(exe=None):
    """Keep one MSYS process of this install alive, started under this process's own TMP and TEMP, and return it (None
    off Windows, with no Git Bash, or when it did not come up). Git Bash's `/tmp` is a `usertemp` mount: the first MSYS
    process to start fixes its target from that process's TMP and TEMP in a per-user region, and every MSYS process of
    the install started while any one lives joins it. So a caller that is about to hand children a temp folder it will
    delete calls this first, from an environment that still names the machine's temp: the folder then never becomes
    the `/tmp` of an unrelated shell. The holder ends with this process (its stdin is a pipe from here, and `read`
    returns when that closes), and one holder serves every later call for the same `exe`. Returns only after the
    holder is running, since a child started before it can still be first. The holder starts in the folder holding
    `exe`, never in this process's working folder: it ends a moment after this process, and a process keeps its working
    folder until it ends, so a caller that removes its own folder right after exiting would meet a sharing violation."""
    if os.name != "nt":
        return None
    exe = exe or bash()
    if not exe:
        return None
    key = os.path.normcase(os.path.abspath(exe))
    with _REGION_LOCK:
        held = _REGION_HOLDS.get(key)
        if held and held.poll() is None:
            return held
        try:
            proc = subprocess.Popen([exe, "-c", "echo up; read x"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                                    cwd=os.path.dirname(os.path.abspath(exe)))
        except OSError:
            return None
        ready = threading.Thread(target=proc.stdout.readline, daemon=True)
        ready.start()
        ready.join(_REGION_READY_S)
        if ready.is_alive() or proc.poll() is not None:
            proc.kill()
            return None
        _REGION_HOLDS[key] = proc
        return proc


def release_user_regions():
    """End every holder `hold_user_region` started."""
    with _REGION_LOCK:
        held = list(_REGION_HOLDS.values())
        _REGION_HOLDS.clear()
    for proc in held:
        proc.kill()
        proc.wait()
