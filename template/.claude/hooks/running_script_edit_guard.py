#!/usr/bin/env python3
"""
Hook: PreToolUse on Write|Edit — warn when the target script has a LIVE process.

Why:
- `bash` reads a script lazily, byte-offset by byte-offset, as it executes. Editing
  a running .sh shifts every offset after the edit point, so the live instance
  resumes mid-token and executes garbage. Observed 2026-08-04: two in-flight
  sidecar lenses corrupted by an edit to `deepseek_sidecar.sh` — the canonical
  instance of the hazard, and the highest-traffic script here, but the mechanism
  is generic to every `.sh` under `.claude/scripts/` and the guard treats them
  alike. Sanctioned fixes are (a) kill the whole subtree first, or (c) version the
  filename and point only NEW dispatches at it. Moving a copy over the live path
  is NOT a fix: it replaces the same bytes the running shell is still reading.
- SCOPE, since 2026-09-08: launchers that call `sc_reexec_snapshot` (anthropic, codex_proxy,
  deepseek) execute a $TEMP copy named `<script>.sh.<pid>.sh`, so their source file is no longer
  corruptible AND no live command line names it — this guard deliberately does not fire for them.
  It covers every other `.claude/scripts/**.sh`, including launchers that have not adopted the
  snapshot re-exec (opencode_sidecar.sh).
- The rule was already memorized (`gotcha_editing_shell_script_corrupts_running_instances.md`)
  and still violated — recall alone does not survive a routine-looking edit.
  This converts it into a call-time nudge. The rule's canonical home stays the
  memory file; this hook only enforces and cites it.

What it does:
- Gates on file_path: only `.claude/scripts/**` with a `.sh` suffix. PowerShell parses
  a running `.ps1` before executing it; an edit does not change that instance.
  Everything else exits immediately with no process scan.
- On a match, scans live processes for a command line that INVOKES that script
  (`bash <path> …`, `timeout N bash <path> …`, or the path run directly) — never
  one that merely names it: a `grep`/`cat`/`git` argument, a path inside a
  `bash -c "…"` wrapper string (a Claude Bash tool shell; its real child is
  scanned on its own), or this hook's own parent chain (a corruptible instance
  is never an ancestor). Matching the noun warned on peers' greps and on
  wrappers whose child had already exited (measured 2026-09-08, twice).
  The hook emits a hookSpecificOutput.additionalContext WARN naming the PIDs. Per the verified
  channel matrix, additionalContext is the ONLY model-visible advisory channel
  on PreToolUse (stderr on an exit-0 PreToolUse path is a dead channel).
- Never blocks. The correct action depends on intent — kill the run, or
  copy-then-edit and swap — so this advises rather than decides.

No dedupe by design: the hazard is per-edit, not per-session. The gate keeps the
cost at zero for every edit outside `.claude/scripts/`.

Boundaries:
- Always exits 0; malformed input exits 0 silently (advisory hooks fail open; only enforcement gates may fail
  closed). A process table that cannot be read is never "nothing running": the hook reports the lost check on the
  same channel.
- The table is read in process on Windows (`_win_processes.py`: no child process, no bound) and through `ps`
  elsewhere, under PS_TIMEOUT.

Wired in: settings.json hooks.PreToolUse with matcher "Write|Edit".
"""

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _win_processes  # noqa: E402

SCRIPT_DIR_MARKER = "/.claude/scripts/"
GUARDED_SUFFIXES = (".sh",)

# `ps` is a child process, and one can stall (a target in uninterruptible sleep blocks its /proc read), so it needs a
# bound: well inside the 60 s settings.json gives pre_edit_dispatch.py, the process this guard runs in.
PS_TIMEOUT = 10


def is_guarded_script(file_path: str) -> bool:
    """True for .claude/scripts/**.sh. Separators normalized — Write/Edit
    may deliver either on Windows."""
    if not file_path:
        return False
    norm = file_path.replace("\\", "/")
    if not norm.endswith(GUARDED_SUFFIXES):
        return False
    return SCRIPT_DIR_MARKER in norm or norm.startswith(".claude/scripts/")


def read_processes() -> dict:
    """{pid: {"ppid", "cmd"}} for every process; raises when the table cannot be read."""
    if sys.platform == "win32":
        return _win_processes.table()
    proc = subprocess.run(["ps", "-ww", "-eo", "pid=,ppid=,args="], capture_output=True, text=True,
                          timeout=PS_TIMEOUT, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    procs = {}
    for line in (proc.stdout or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = {"ppid": int(parts[1]), "cmd": parts[2]}
    if proc.returncode or os.getpid() not in procs:
        raise OSError(f"ps exit {proc.returncode}, {len(procs)} rows, none usable for this process")
    return procs


def _ancestor_pids(procs: dict, start_pid: int) -> set:
    """PIDs on this process's parent chain, inclusive.

    A process that would be corrupted by the edit is never an ancestor of this
    hook — the hook runs inside the Edit call, while a live script instance was
    launched by an earlier, unrelated shell. Our own ancestors, by contrast,
    routinely MENTION the script name (a Bash tool call that greps or echoes the
    path), which a substring scan cannot distinguish from executing it.
    Excluding the chain removes that entire false-positive class.
    """
    chain = set()
    pid = start_pid
    for _ in range(32):                          # cycle/corruption guard
        if pid in chain or pid not in procs:
            break
        chain.add(pid)
        parent = procs[pid]["ppid"]
        if _win_processes.starts_after(procs.get(parent), procs[pid]):
            break  # a reused number: that process is a stranger, and may be the running script
        pid = parent
    return chain


# Programs that READ a script without executing it: a command line whose program is one of
# these names the script as a noun (harness_tooling.md §A guard matches the ACTION, never the noun).
NOUN_TOOLS = frozenset({
    "grep", "rg", "cat", "sed", "awk", "wc", "head", "tail", "echo", "git", "less", "more",
    "type", "findstr", "diff", "ls", "find", "stat", "file", "cp", "mv", "python", "python3",
    "node", "code", "select-string", "get-content",
})
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "pwsh", "powershell"})
# Prefix programs that hand off to whatever follows (`timeout 600 bash x.sh`).
PASS_THROUGH = frozenset({"timeout", "env", "nohup", "time", "exec", "nice"})


def _program(token: str) -> str:
    return token.strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def _split(cmd: str) -> list:
    try:
        import shlex
        return shlex.split(cmd, posix=False)
    except ValueError:
        return cmd.split()


def _is_invocation(cmd: str, basename: str) -> bool:
    """True only when the command line RUNS the script: the script is a shell's script argument,
    or the program itself. A `-c`/`-Command` string wrapper is not an invocation (its child is a
    separate process and is judged on its own row); an argument to a noun tool is not either."""
    needle = basename.lower()
    if needle not in cmd.lower():
        return False
    toks = _split(cmd)
    for i, tok in enumerate(toks):
        prog = _program(tok)
        if prog in NOUN_TOOLS:
            return False
        if prog in PASS_THROUGH:
            continue
        if prog in SHELLS:
            for rest in toks[i + 1:]:
                if rest.lower() in ("-c", "-command"):
                    return False
                if _program(rest).endswith(needle):
                    return True
            return False
        if prog.endswith(needle):
            return True
        # Anything else in program position with the script only as an argument is a mention.
        if not tok.startswith("-") and not tok.replace(".", "").isdigit():
            return False
    return False


def find_live_instances(basename: str, scan=None) -> list:
    """Return ['<pid> <command line>', ...] for processes INVOKING basename.

    `scan` returns the process table, injectable so the proof plants one. A failed read raises.
    """
    procs = (scan or read_processes)()
    excluded = _ancestor_pids(procs, os.getpid())
    return [f"{pid} {row['cmd']}"[:200] for pid, row in procs.items()
            if pid not in excluded and _is_invocation(row["cmd"], basename)][:5]


def build_warning(basename: str, hits: list) -> str:
    listed = "\n".join(f"  • {h}" for h in hits)
    return (
        f"⚠ RUNNING INSTANCE DETECTED — `{basename}` appears in {len(hits)} live "
        "process command line(s):\n"
        f"{listed}\n"
        "\n"
        "bash reads a script lazily as it executes, so an in-place edit shifts every "
        "byte offset after the edit point and the running instance resumes mid-token. "
        "Either kill the run first, or copy-then-edit (edit a copy, swap it in once "
        "the run finishes).\n"
        "Canon: `gotcha_editing_shell_script_corrupts_running_instances.md`."
    )


def build_lost_check(basename: str, exc: Exception) -> str:
    return (
        f"⚠ RUNNING-INSTANCE CHECK LOST — the process table could not be read ({type(exc).__name__}: {exc}), "
        f"so a live `{basename}` would go unseen.\n"
        "bash reads a script lazily, so an in-place edit corrupts a running instance. Unless you know no run of "
        "it is live, copy-then-edit (edit a copy, swap it in once no run is live)."
    )


def process(input_data, scan=None):
    """Dispatcher entry: `{"context": text}` for a live instance or a lost check, else None.

    `scan` stays injectable for the proof. `main()` keeps the standalone channel.
    """
    if input_data.get("tool_name") not in ("Write", "Edit"):
        return None

    file_path = (input_data.get("tool_input") or {}).get("file_path") or ""
    if not is_guarded_script(file_path):
        return None

    # A script that does not exist yet has no running instance, so the table is never read for it.
    if not os.path.isfile(os.path.join(str(input_data.get("cwd") or ""), file_path)):
        return None

    basename = file_path.replace("\\", "/").rsplit("/", 1)[-1]
    try:
        hits = find_live_instances(basename, scan=scan)
    except Exception as exc:  # noqa: BLE001 - whatever broke the read, the check did not run
        return {"context": build_lost_check(basename, exc)}
    if not hits:
        return None

    return {"context": build_warning(basename, hits)}


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)

    result = process(input_data) or {}
    if result.get("context"):
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": result["context"],
            }
        }))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Advisory hook: never block a script edit because the guard broke.
        sys.exit(0)
