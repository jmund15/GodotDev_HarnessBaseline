#!/usr/bin/env python3
"""Guard irreversible stops (class floor, T1): `pre_bash_dispatch.py`, behind the entry `pre_bash.py`, runs it for
Bash, PowerShell and TaskStop calls (a TaskStop runs it alone); a fault denies the call. It protects processes, which
are machine-wide, so isolation does not: a peer session's, a paid job, a test or gate run, the owner's.

Bash/PowerShell: a raw stop (`STOP_PROGRAMS` at command position, in the command or a body it runs, read through
`_shell_lex`) is denied and pointed at `tools/reap.py`, which reads who owns a process. Nothing about the target is
read here. What passes is what the call's own tokens show: a `kill` whose every operand is the shell's own job (`$!`,
`%n`, a variable every assignment of which is `$!`) or the shell itself (`$$`, `$BASHPID`), and a `kill -0` or `-l`
that sends no signal. A cloud session's raw stops pass: its container holds no peer's process. Accepted misses (rules/harness_tooling.md §A shell guard): every other stop route, such as
`wmic`, a Win32_Process method, an in-language `.Kill()` and a script on disk.

TaskStop decides on facts it observes in the transcript, never on owner wording (a stop verb, a keep word, an
AskUserQuestion answer): it passes a task whose completion notice is already there (it stops nothing) and an
unpaid task this session's main thread launched. "This session's" spans the transcripts of its lineage
(`_session_lineage`): a `/clear` or compaction keeps the process and its tasks but starts a new transcript, so the
walk reads the hook's file, then each earlier file of the same process, counting an ancestor's rows only when stamped
before its child began. Running paid work this session launched (a Workflow, an Agent,
a shell a delegated job runs inside) returns `ask`: the stop is the owner's call (CLAUDE.core.md §Shell Discipline),
and reading the owner's words for consent failed repeatedly, so the permission prompt asks the owner directly.
A task this session did not launch (a subagent's, a peer's) is denied: its own launcher or session stops it.

A second floor guard in the same hook denies a Bash/PowerShell command that sends a terminal window a close message,
in the command, a heredoc or a `.claude/scratch/` script a stage runs (`window_close_verdict`). It matches the call,
never a bare mention, so a close whose code is a plain decimal or is built at run time passes (accepted misses). It has
no text override: a reason the agent writes into the call proves no ownership of the window.

WHY THIS EXISTS: a process list shows command tails TRUNCATED, and a session that matched the wrong row of one
(v1's `shell_census.py`, which handed over `taskkill /PID <pid> /T /F`) killed its own paid fan-out run.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _background_tasks  # noqa: E402
import _claude_scope  # noqa: E402
import _session_lineage  # noqa: E402
import _shell_lex  # noqa: E402
from _win_path import native_path  # noqa: E402

STOP_PROGRAMS = frozenset(("kill", "pkill", "killall", "taskkill", "stop-process", "spps"))
# Programs whose operand is the program they run, beyond `_shell_lex.command_index`'s wrappers.
RUNNERS = frozenset(("xargs", "start", "call"))
INTERPRETERS = _shell_lex.SHELLS | _shell_lex.POWERSHELLS | {"node", "source", "."}
_SHELL_PID = frozenset(("$$", "$BASHPID", "${BASHPID}"))
_VARIABLE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
# Local scripts a shell command runs; `window_close_verdict` reads the ones under `.claude/scratch/`.
# Glob characters are excluded: `find -name "*.py"` names a pattern, not a script to read.
SCRIPT_REF_RE = re.compile(r"[^\s\"'|;&<>()=*?\[\]]+\.(?:sh|py|ps1|js|cmd|bat)(?![\w.])", re.I)
MAX_SCRIPT_BYTES = 512 * 1024
RAW_STOP = ("BLOCKED stop (CLAUDE.core.md §Shell Discipline) — `%s` does not show that it stops only this shell's own "
            "job (`$!`, `%%1`, a variable set from `$!`).\n"
            "Stop it with `python3 .claude/tools/reap.py <pid>`, which reads who owns the process and refuses another "
            "session's (`ps -W` lists pids by program).")
NOT_LAUNCHED = ("BLOCKED TaskStop (CLAUDE.core.md §Shell Discipline) — no launch of task %s by this session's main thread is in its "
                "transcripts (read: %d%s). A peer's or a subagent's task, or a transcript the hook cannot read, is not this "
                "session's. Stop it from the session or launcher that owns it.")
WALK_CUT = "; the walk stopped at the depth limit, so older ones went unread"
PAID_RUNNING = ("Stop running paid work %s (%s)? Its finished agents' results stay on disk; its in-flight work is lost. "
                "A stop of a running dispatch is the owner's call (CLAUDE.core.md §Shell Discipline).")


def _task_facts(transcript_path, task_id, until):
    """(the task's completion notice is in the file, the tool_use id the file's launch result names or None), one pass
    over the lines naming `task_id`.

    The launch is the tool_result row whose `toolUseResult` names the id (`_background_tasks.launched_task_id`:
    Bash/PowerShell, Monitor, Workflow, a background Agent); a sidechain row (a subagent's) is not this session's."""
    ended, use_id = False, None
    for line in _lines_holding(transcript_path, task_id):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not _session_lineage.counts(_session_lineage.row_stamp(row), until):
            continue
        if any(notice["task_id"] == task_id for notice in _background_tasks.ended_notices(row)):
            ended = True
        if row.get("isSidechain") or _background_tasks.launched_task_id(row) != task_id:
            continue
        for item in (row.get("message") or {}).get("content") or []:
            if isinstance(item, dict) and item.get("type") == "tool_result":
                use_id = item.get("tool_use_id")
    return ended, use_id


def _launch_call(transcript_path, use_id, until):
    """(tool name, tool input, the row's epoch or 0) of the main-session `tool_use` row `use_id` names, else None. A
    sidechain row is not this session's launch."""
    for line in _lines_holding(transcript_path, use_id, '"tool_use"'):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not _session_lineage.counts(_session_lineage.row_stamp(row), until):
            continue
        if row.get("isSidechain"):
            return None
        for item in (row.get("message") or {}).get("content") or []:
            if isinstance(item, dict) and item.get("type") == "tool_use" and item.get("id") == use_id:
                return item.get("name"), item.get("input") or {}, _session_lineage.row_stamp(row) or 0
    return None


def _lines_holding(transcript_path, *needles):
    """Each transcript line holding every needle, read as a stream with no size cap: a launch or completion
    notice can sit anywhere in a long session, and a fact read from a tail window misses it. Nothing when the
    file cannot be read."""
    keys = [needle.encode("utf-8") for needle in needles]
    try:
        with open(transcript_path, "rb") as fh:
            for line in fh:
                if all(key in line for key in keys):
                    yield line.decode("utf-8", errors="replace")
    except (OSError, TypeError, ValueError):
        return


def _paid(launch, sessions):
    """True when a stop of this launch loses paid work: a Workflow, an Agent, or a shell that a delegated job of
    `sessions` runs inside. A job whose driver detached outlives its caller, so a stop of the wait on it loses
    nothing. A job counts from the launch on: an older one cannot run inside this shell."""
    tool, _tool_input, began = launch
    if tool in ("Workflow", "Agent"):
        return True
    if tool not in ("Bash", "PowerShell"):
        return False
    _tools_path()
    import job_state
    return any(job.kind == "process" and (job.live or job.held) and not job.detached and job.began >= began - 1
               for session in sessions for job in job_state.jobs(session))


def taskstop_decision(transcript_path, tool_input):
    """(decision, reason), or None to pass. Walks the session's transcript lineage newest first and decides at the
    first file that settles the task: passes a task whose completion notice is there and an unpaid task this
    session's main thread launched; asks the owner for running paid work this session launched; denies a task no
    file of the lineage shows launched."""
    task_id = (tool_input or {}).get("task_id") if isinstance(tool_input, dict) else None
    walk, read = _session_lineage.lineage(transcript_path if task_id else None), 0
    for path, until in walk:
        read += 1
        ended, use_id = _task_facts(path, task_id, until)
        if ended:
            return None
        launch = _launch_call(path, use_id, until) if use_id else None
        if launch:
            # A session's transcript and job index share its id; a job may have moved to the current session's.
            sessions = {os.path.splitext(os.path.basename(str(named)))[0] for named in (path, transcript_path)}
            return ("ask", PAID_RUNNING % (task_id, launch[0])) if _paid(launch, sessions) else None
    return "deny", NOT_LAUNCHED % (task_id or "(no task id)", read, WALK_CUT if walk.cut else "")


def _tools_path():
    tools = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)


def _stages(command):
    """(segment, words, body text) for every simple command `command` runs, its substitutions and launcher bodies
    included (`_shell_lex.walk`)."""
    for _kind, text, segments, _depth in _shell_lex.walk(command):
        for seg in segments:
            yield seg, [w.value for w in seg.words], text


def _invocations(words):
    """(program, the words before it, its arguments) at each command position of one stage: past assignments and
    wrapper prefixes (`_shell_lex.command_index`, `sudo` included), then past each runner to the program it runs."""
    k = 0
    while k < len(words):
        k += _shell_lex.command_index(words[k:], through=("sudo",))
        if k >= len(words):
            return
        program = _shell_lex.base(words[k])
        yield program, words[:k], words[k + 1:]
        if program not in RUNNERS:
            return
        k += 1
        while k < len(words) and (words[k].startswith("-") or re.fullmatch(r"/[A-Za-z]+", words[k])):
            k += 2 if words[k] in _shell_lex.XARGS_VALUES else 1


def _own_jobs(stages):
    """The variables that stand for the shell's own job: a stage assigns `NAME=$!` as a prefix, every word that
    assigns the name does the same, and no word names it bare (a `read`, a `for`)."""
    words = [word for stage in stages for word in stage]
    jobs = set()
    for stage in stages:
        for word in stage[:_shell_lex.command_index(stage)]:
            name, _, value = word.partition("=")
            if value == "$!" and name not in words and all(w == word for w in words if w.startswith(name + "=")):
                jobs.add(name)
    return jobs


def _own_job_only(program, args, jobs):
    """True when a stop's own tokens show it reaches nothing but this shell and its jobs, or sends no signal."""
    if program != "kill":
        return False
    if args[:1] in (["-0"], ["-l"], ["-L"]) or args[:2] in (["-s", "0"], ["-n", "0"]):
        return True
    operands = [a for i, a in enumerate(args) if not a.startswith("-") and args[i - 1:i] not in (["-s"], ["-n"])]

    def own(operand):
        variable = _VARIABLE.fullmatch(operand)
        return (operand == "$!" or operand.startswith("%") or operand in _SHELL_PID
                or bool(variable and variable.group(1) in jobs))
    return bool(operands) and all(map(own, operands))


def stop_verdict(cmd):
    """Deny text for the first raw stop `cmd` runs whose tokens do not show it is safe, or None."""
    stages = [words for _seg, words, _text in _stages(cmd)]
    jobs = _own_jobs(stages)
    for words in stages:
        for program, prefix, args in _invocations(words):
            if (program not in STOP_PROGRAMS or _own_job_only(program, args, jobs)
                    or ("command" in prefix and {"-v", "-V"} & set(prefix))):  # `command -v kill` looks it up
                continue
            return RAW_STOP % " ".join([program, *args])[:120]
    return None


# Closing terminal windows by message. Every Windows Terminal window belongs to one WindowsTerminal.exe, and a title
# follows the foreground command, so a `python.exe` title is a live session as often as a dead launch-error window.
# The text is any language (a scratch .py or .ps1 the call runs), so this is a text match, on the shape of the call: a
# search or a note that only names these words closes nothing. A close code may sit apart from the send that uses it.
WINDOW_CLOSE_CALL_RE = re.compile(
    r"\.CloseMainWindow\b|\bCloseMainWindow\s*\(|(?:%|\bforeach(?:-object)?)\s+(?:-membername\s+)?[\"']?CloseMainWindow\b"
    r"|\b(?:Post|Send)Message\w*\s*\([^)]*0x(?:0*10|112)\b", re.I)
WINDOW_SEND_RE = re.compile(r"(?:\.|::)(?:Post|Send)\w*Message\w*|\b(?:Post|Send)\w*Message\w*\s*\(", re.I)
WINDOW_CLOSE_CODE_RE = re.compile(r"\bWM_CLOSE\b|\bSC_CLOSE\b|\b0xF060\b", re.I)


def _closes_a_window(text):
    return bool(WINDOW_CLOSE_CALL_RE.search(text)
                or WINDOW_SEND_RE.search(text) and WINDOW_CLOSE_CODE_RE.search(text))


# Reader arguments are data; `_stages` visits their executing substitutions separately.
READ_ONLY_VERBS = frozenset((
    "grep", "egrep", "fgrep", "rg", "cat", "head", "tail", "less", "more", "wc", "ls", "stat", "file", "diff",
    "select-string", "get-content", "gc"))


def _segment_verb(words):
    words = [w for w in words if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]
    return _shell_lex.base(words[0]) if words else ""


def _script_run(words):
    """The script a stage runs: its program, or the first one an interpreter is given. A stage that only names a
    script (`rm`, `sed`, `git add`) runs nothing."""
    words = words[_shell_lex.command_index(words, through=("sudo",)):]
    if not words:
        return None
    if SCRIPT_REF_RE.fullmatch(words[0]):
        return words[0]
    program = _shell_lex.base(words[0])
    if program not in INTERPRETERS and not _shell_lex.is_python(program):
        return None
    return next((m.group(0) for m in map(SCRIPT_REF_RE.search, words[1:]) if m), None)


def _read_script(token, cwd):
    """A referenced script's text, or None when it cannot be located and read."""
    path = native_path(token.strip("\"'"))
    path = path if os.path.isabs(path) else os.path.join(cwd or os.getcwd(), path)
    try:
        if os.path.getsize(path) > MAX_SCRIPT_BYTES:
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def window_close_verdict(cmd, cwd=None):
    """Deny terminal-window closes in executing stages and the scratch scripts they run, or None.

    Quoted reader arguments are data; substitutions and every non-reader stage are inspected.
    Proof and hook bodies outside `.claude/scratch/` are not scanned.
    """
    every = list(_stages(cmd))
    stages = [(seg, words, text) for seg, words, text in every if _segment_verb(words) not in READ_ONLY_VERBS]
    # A heredoc body is a program in any language (`python3 - <<EOF`), so its text is read whoever reads it.
    texts = ["\n".join([text[seg.start:seg.end] + ("|" if seg.op == "|" else "") for seg, _words, text in stages]
                       + [hd.body for seg, _words, _text in every for hd in seg.heredocs])]
    for _seg, words, _text in stages:
        token = _script_run(words)
        scratch = token and "/.claude/scratch/" in "/" + token.replace("\\", "/").lstrip("/")
        body = _read_script(token, cwd) if scratch else None
        if body:
            texts.append(body)
    if not any(map(_closes_a_window, texts)):
        return None
    return ("BLOCKED window close (CLAUDE.core.md §Shell Discipline) — terminal windows share one WindowsTerminal.exe, "
            "and a window's title follows its foreground command, so no title or process name tells a dead error "
            "window from a live session, possibly this one.\n"
            "Ask the owner to close them.")


def _output(decision, reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def check(payload):
    """The floor's verdict on one PreToolUse payload: None (allow), a deny, or an `ask` for running paid work."""
    tool = payload.get("tool_name")
    if tool == "TaskStop":
        decision = taskstop_decision(payload.get("transcript_path"), payload.get("tool_input"))
        return _output(*decision) if decision else None
    if tool not in ("Bash", "PowerShell"):
        return None
    cmd = (payload.get("tool_input") or {}).get("command") or ""
    if tool == "PowerShell":
        cmd = _shell_lex.PowerShellText(cmd)  # its here-strings are data unless a shell reads them
    # A cloud container holds no peer's process, so isolation covers a stop there, and `reap.py` reads a Windows table.
    why = window_close_verdict(cmd, payload.get("cwd")) or (None if _claude_scope.is_cloud() else stop_verdict(cmd))
    return _output("deny", why) if why else None


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = None
    out = (check(payload) if isinstance(payload, dict) else _output(
        "deny", "BLOCKED stop/kill (CLAUDE.core.md §Shell Discipline) — the hook could not read its input or "
        "transcript. Re-issue the same call; if it repeats, report it."))
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
