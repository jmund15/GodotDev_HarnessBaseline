#!/usr/bin/env python3
"""Guard irreversible stops (class floor, T1): `pre_bash_dispatch.py`, behind the entry `pre_bash.py`, runs it for
Bash, PowerShell and TaskStop calls (a TaskStop runs it alone); a fault denies the call.

Bash/PowerShell kills resolve each PID before acting and refuse harness-critical processes. Every stage and each body
it runs is read through `_shell_lex`, and each kill's options as its tool reads them (`kill -s SIG -- <pid>...`,
`taskkill /PID`, `-pid`, `//PID`, `killall --regexp`, `Stop-Process -n`, any order). A kill addressed
by name or pattern (`pkill`, `killall`, `taskkill /IM` or /FI, `Stop-Process -Name` or -Id, `Get-Process <n> | Stop-Process`,
`wmic process where ... delete`, a Win32_Process Terminate, and `kill $(pgrep ...)`, `pgrep ... | xargs kill` or
`$(pidof ...)`) resolves to the live processes it would stop, read from the same process table the
KILL_GUARD_PROCESS_TABLE seam plants, and is refused when any match is protected. It is also refused when the table
cannot be read or the pattern cannot be resolved (an invalid regex, a Where-Object or unparsed /FI filter, an
`xargs kill` fed by anything but pgrep), or when the call does not name the pids it stops (a variable or a
substitution operand, `_unnamed_pid_kills`). A kill whose every match is unprotected passes, and a signal to the
shell's own pid (`$$`, `$BASHPID`) passes. An inline Python program (`-c`, a heredoc or here-string on its stdin) has
each command it launches (`_shell_lex.python_commands`) judged as a command of the call; its other string literals
are data (`_python_code_text`). Not covered: `.Kill()` and other in-language kills, a launched command the program
computes, and kills inside a script file the command runs.

TaskStop decides on facts it observes in the transcript, never on owner wording (a stop verb, a keep word, an
AskUserQuestion answer): it passes a task whose completion notice is already there (it stops nothing) and an
unpaid task this session's main thread launched. "This session's" spans the transcripts of its lineage
(`_session_lineage`): a `/clear` or compaction keeps the process and its tasks but starts a new transcript, so the
walk reads the hook's file, then each earlier file of the same process, counting an ancestor's rows only when stamped
before its child began. Running paid work this session launched (a Workflow, an Agent,
a shell running a sidecar launcher) returns `ask`: the stop is the owner's call (CLAUDE.core.md §Shell Discipline),
and reading the owner's words for consent failed repeatedly, so the permission prompt asks the owner directly.
A task this session did not launch (a subagent's, a peer's) is denied: its own launcher or session stops it.

A second floor guard in the same hook (class floor: it protects peer sessions) denies a Bash/PowerShell command
that executes a terminal-window close by handle, title or host process (`window_close_verdict`). It has no
text override: a reason the agent writes into the call proves no ownership of the window.

WHY THIS EXISTS: a process list shows command tails TRUNCATED, and a session that matched the wrong row of one
(v1's `shell_census.py`, which handed over `taskkill /PID <pid> /T /F`) killed its own paid fan-out run.

A stop is irreversible and the display is lossy, so this gate fails CLOSED (instruction_quality
section 16). Bash/PowerShell bypass, per target: `HARNESS_ALLOW_KILL=<pid> taskkill /PID <pid> /T /F`. It covers
a PID only, never a name or pattern kill. TaskStop has no text override.
"""
import io
import json
import os
import re
import subprocess
import sys
import time
import tokenize

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _background_tasks  # noqa: E402
import _delete_rule  # noqa: E402
import _git_run  # noqa: E402
import _win_processes  # noqa: E402
import _msys  # noqa: E402
import _session_lineage  # noqa: E402
import _shell_lex  # noqa: E402
import _shell_walk  # noqa: E402
from _win_path import native_path  # noqa: E402

# Killing any of these takes down work that cannot be resumed from where it stopped: a billed sidecar arm, a
# gate/suite run, or a peer's whole session. A project adds its own as `adaptation.json` `pre_bash.protected` rows
# ({pattern, why}), read by `_protected()`.
PROTECTED = (
    (r"sidecar_fanout\.py", "a sidecar fan-out — its in-flight arms are billed and unresumable"),
    # Bound to the process's script argument (after an optional interpreter and flags): a shell whose command
    # line only mentions the script name, as in `python -c "...sidecar_launch.py"`, is not a launcher.
    (r"^\"?(?:(?:[A-Za-z]:[/\\][^\"\n]*?[/\\]|[^\s\"]*[/\\])?(?:bash|sh|python3?|py)(?:\.exe)?\"?\s+(?:-\S+\s+)*)?"
     r"\"?(?:\S*[/\\])?(?:\S*_sidecar\.sh|sidecar_launch\.py)\b",
     "a sidecar launcher child — the arm dies with it"),
    (r"harness_tests\.py", "the harness proof runner"),
    (r"regression_gate|gate_chain|verify\.ps1", "a gate/verification run"),
    (r"vstest|dotnet\s+test", "a test run"),
    # NOT \bclaude\b — that matches `.claude/` (present in nearly every harness command) and
    # `claude-gpt`. Match the EXECUTABLE: `claude.exe`, or `claude` standing as the command word.
    (r"(?:^|[\s/\\\"])claude\.exe|(?:^|[\s/\\\"])claude(?:\s|$)",
     "a Claude Code session — possibly a peer's"),
    (r"claude-code-proxy", "a transport proxy other sessions may be routing through"),
    # Bound to the command word: a grid named as a proof input (`harness_tests.py --for run_grid.sh`) is data.
    (r"(?:^|[;&|(\n]\s*)(?:(?:nohup|exec|setsid)\s+)?(?:(?:bash|sh|pwsh|powershell)\s+(?:-\S+\s+)*)?[\"']?"
     r"(?:\S*[/\\])?run_grid(?:\.snapshot[\w.-]*)?\.sh",
     "a benchmark grid — its in-flight cell is a billed arm"),
)
PROJECT_ROOT_KEYS = ("pre_bash", "protected")


def _protected():
    """`PROTECTED` plus the project's well-formed `pre_bash.protected` rows; a malformed row only narrows."""
    rows = list(PROTECTED)
    listed = _delete_rule.project_data(*PROJECT_ROOT_KEYS)
    for row in listed if isinstance(listed, list) else []:
        if isinstance(row, dict) and isinstance(row.get("pattern"), str) and isinstance(row.get("why"), str):
            try:
                re.compile(row["pattern"])
            except re.error:
                continue
            rows.append((row["pattern"], row["why"]))
    return tuple(rows)


# Local scripts a shell command runs; `window_close_verdict` reads the ones under `.claude/scratch/`.
# Glob characters are excluded: `find -name "*.py"` names a pattern, not a script to read.
SCRIPT_REF_RE = re.compile(r"[^\s\"'|;&<>()=*?\[\]]+\.(?:sh|py|ps1|js|cmd|bat)(?![\w.])", re.I)
# The process-table read runs inside HOOK_BUDGET_S below.
TABLE_TIMEOUT_S = 10
MAX_SCRIPT_BYTES = 512 * 1024
# How deep a Python program launching a command that runs a Python program is followed.
_MAX_LAUNCH_DEPTH = 4
# Every PID lookup runs inside one budget, well under the floor's `pre_bash_dispatch.BUDGET_S`; a lookup the budget
# cannot afford resolves nothing, so the kill fails closed instead of the hook timing out open.
HOOK_BUDGET_S = 15.0
SUBPROCESS_TIMEOUT_S = 5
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
    """(tool name, tool input) of the main-session `tool_use` row `use_id` names, else None. A sidechain row is not
    this session's launch."""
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
                return item.get("name"), item.get("input") or {}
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


def _local_path(token, cwd):
    path = native_path(token.strip("\"'"))
    return path if os.path.isabs(path) else os.path.join(cwd or os.getcwd(), path)


def _stages(command):
    """(segment, words, previous segment's operator, body text) for every simple command `command` runs, its
    substitutions and launcher bodies included (`_shell_lex.walk`)."""
    for _kind, text, segments, _depth in _shell_lex.walk(command):
        previous = ""
        for seg in segments:
            yield seg, [w.value for w in seg.words], previous, text
            previous = seg.op


def _run_ref(words):
    """The script a stage runs: its first script reference. Later ones are arguments."""
    return next((m.group(0) for m in map(SCRIPT_REF_RE.search, words) if m), None)


def _read_script(token, cwd):
    """A referenced script's text, or None when it cannot be located and read."""
    path = _local_path(token, cwd)
    try:
        if os.path.getsize(path) > MAX_SCRIPT_BYTES:
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _process_table():
    """{pid: row} for every live process, or {} when unreadable. KILL_GUARD_PROCESS_TABLE names a planted table
    (proofs)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
    planted = os.environ.get("KILL_GUARD_PROCESS_TABLE")
    if planted:
        try:
            with open(planted, encoding="utf-8") as fh:
                return {int(pid): row for pid, row in json.load(fh).items()}
        except (OSError, ValueError, TypeError):
            return {}
    try:
        import reap
        return reap.process_table(timeout=_git_run.remaining(TABLE_TIMEOUT_S))
    except Exception:
        return {}


def _launcher_calls(command):
    """The sidecar launcher calls `command` runs (`tools/sidecar_argv.py` owns the launcher shapes)."""
    tools = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import sidecar_argv
    return sidecar_argv.launcher_invocations(command)


def _paid(launch):
    """True when the launch spends model quota: a Workflow, an Agent, or a shell running a sidecar launcher."""
    tool, tool_input = launch[0], launch[1] if isinstance(launch[1], dict) else {}
    if tool in ("Workflow", "Agent"):
        return True
    return tool in ("Bash", "PowerShell") and bool(_launcher_calls(tool_input.get("command") or ""))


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
            return ("ask", PAID_RUNNING % (task_id, launch[0])) if _paid(launch) else None
    return "deny", NOT_LAUNCHED % (task_id or "(no task id)", read, WALK_CUT if walk.cut else "")


def pid_forms(cmd):
    """[(pid, is_kill)] for every pid a stage of `cmd` names to a kill: `is_kill` marks the Git Bash `kill <pid>`
    form (every operand, after any signal option), whose number is an MSYS pid; a `/PID <pid>` switch (taskkill, in
    any case, `-PID` and `//PID` included) is a Windows pid. A `kill` word anywhere in a stage counts (behind `xargs`,
    `sudo`, `timeout`), a quoted mention never does."""
    out = []
    for _seg, words, _previous, _text in _stages(cmd):
        for k, word in enumerate(words):
            if _shell_lex.base(word) == "kill":
                operands, sends = _kill_operands(words[k + 1:])
                out += [(o.lstrip("-"), True) for o in operands if sends and o.lstrip("-").isdigit()]
            elif re.fullmatch(r"(?:/{1,2}|-)pid", word, re.I) and k + 1 < len(words) and words[k + 1].isdigit():
                out.append((words[k + 1], False))
    return out


def _now():
    return time.monotonic()


def _win_commandline(pid):
    """"<command line>|<image>" of the live Windows pid, "" when no process holds it, None when the process table
    cannot be read."""
    try:
        row = _win_processes.table((int(pid),)).get(int(pid))
    except (OSError, ValueError):
        return None
    return ("%s|%s" % (row["cmd"], row["name"])).strip() if row else ""


def _ps_winpid(pid):
    """The WINPID Git Bash's `ps -p` reports for an MSYS pid, else None."""
    try:
        r = subprocess.run([_msys.tool("ps"), "-p", str(pid)], capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except Exception:
        return None
    return _winpid_from_ps(r.stdout, pid) if r.returncode == 0 else None


def _winpid_from_ps(text, pid):
    """The WINPID column of `ps -p <pid>` output for that MSYS pid, else None."""
    lines = [ln.split() for ln in (text or "").splitlines() if ln.strip()]
    if not lines or "WINPID" not in lines[0]:
        return None
    col = lines[0].index("WINPID")
    for row in lines[1:]:
        if row and row[0] == str(pid) and len(row) > col and row[col].isdigit():
            return row[col]
    return None


def commandline(pid, msys_first=False, deadline=None):
    """The process's full command line, or None. None is NOT 'harmless' — the caller fails closed.

    A Git Bash `kill` takes an MSYS pid (`msys_first`): it is mapped through `ps -p` to its WINPID
    BEFORE the process table is read, because the same number can also be an unrelated live Windows pid. Any other
    pid reads the table first and falls back to the mapping. A lookup the `deadline` cannot afford resolves
    nothing."""
    def affordable():
        return deadline is None or deadline - _now() >= SUBPROCESS_TIMEOUT_S

    def mapped():
        if not affordable():
            return None
        winpid = _ps_winpid(pid)
        if winpid and winpid != str(pid) and affordable():
            return _win_commandline(winpid) or None
        return None

    if msys_first:
        line = mapped()
        if line:
            return line
    if not affordable():
        return None
    line = _win_commandline(pid)
    if line:
        return line
    if not msys_first:
        remapped = mapped()
        if remapped:
            return remapped
    return line                        # "" = resolved, and the process is gone; None = unresolvable


# Prefixes after which the next word is the program a stage runs, beyond `_shell_lex.command_index`'s wrappers.
NAME_RUNNERS = ("xargs", "start", "call")
NAME_EXTRA_READERS = frozenset(("echo", "printf", "man", "which", "type", "help"))
PKILL_ARG_OPTS = "uUgGPstTFOdL"
PKILL_ARG_LONG = ("uid", "euid", "group", "pgroup", "parent", "session", "signal", "terminal", "ns", "nslist",
                  "delimiter", "pidfile", "runstates", "env", "cgroup", "older", "queue")
PKILL_LONG = ("full", "exact", "ignore-case", "inverse", "list-name", "list-full", "count", "newest", "oldest", "echo",
              "lightweight", "logpidfile", "require-handler")
KILLALL_ARG_OPTS = "suoynZ"
KILLALL_ARG_LONG = ("signal", "user", "older-than", "younger-than", "ns", "context")
KILLALL_LONG = ("regexp", "exact", "ignore-case", "process-group", "interactive", "quiet", "verbose", "wait",
                "version")
_SIGNAL_WORD = re.compile(r"-(?:\d+|(?:SIG)?[A-Z]{2,7}\d*)")
PS_NAME_FLAG_RE = re.compile(r"-n(?:a(?:m(?:e)?)?)?", re.I)
WHERE_CLAUSE_RE = re.compile(
    r"(name|commandline|executablepath|caption|processid)\s*(=|like)\s*(?:'([^']*)'|\"([^\"]*)\"|([^\s)]+))", re.I)
MAX_MATCH_LINES = 5


def _verbs(words):
    """(verb, its arguments) at each command position of one stage: its program after assignments and wrapper prefixes
    (`_shell_lex.command_index`, `sudo` included), and the program each runner (`xargs`, `start`, `call`) runs. A
    runner's arguments are its own options."""
    out, k = [], 0
    while k < len(words):
        k += _shell_lex.command_index(words[k:], through=("sudo",))
        if k >= len(words):
            break
        verb = _shell_lex.base(words[k])
        if verb not in NAME_RUNNERS:
            out.append((verb, words[k + 1:]))
            break
        j = k + 1
        while j < len(words) and words[j][:1] in ("-", "/") and len(words[j]) > 1:
            j += 2 if words[j] in _shell_lex.XARGS_VALUES else 1
        out.append((verb, words[k + 1:j]))
        k = j
    return out


def _kill_operands(args):
    """(operands, sends a signal) of `kill <args>`: `-s SIG`, `-n NUM`, `--signal SIG`, `-SIG`, `-NUM`, `--`, and
    `-l`/`-L` (a listing, no kill). Signal 0 probes and sends nothing. After the first operand a `-N` is a process
    group, read as its number."""
    operands, signal, i = [], None, 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            operands += args[i:]
            break
        if operands or not a.startswith("-") or a == "-":
            operands.append(a)
        elif a in ("-l", "-L", "--list", "--table"):
            return [], False
        elif a in ("-s", "-n", "--signal", "-q", "--queue", "--timeout"):
            signal = (args[i] if i < len(args) else "") if a in ("-s", "-n", "--signal") else signal
            i += 1
        elif a.startswith("--signal="):
            signal = a.split("=", 1)[1]
        else:
            signal = a[1:]
    return operands, (signal or "").upper().removeprefix("SIG") != "0"


def _bare(name):
    name = (name or "").lower()
    return name[:-4] if name.endswith(".exe") else name


def _name_is(*names):
    wanted = {_bare(n) for n in names}
    return lambda row: _bare(row.get("name")) in wanted


def _name_glob(globs):
    import fnmatch
    pats = [_bare(g) for g in globs]
    return lambda row: any(fnmatch.fnmatchcase(_bare(row.get("name")), p) for p in pats)


def _pid_in(pids):
    wanted = {int(p) for p in pids}
    return lambda row: row.get("pid") in wanted


def _pkill_selector(verb, args):
    """(label, predicate) for pkill/pgrep options, predicate None when the pattern is not a regex. Filters on user,
    group or parent are ignored, which only widens the match."""
    parsed = _shell_lex.options([a for a in args if not _SIGNAL_WORD.fullmatch(a)], short_values=PKILL_ARG_OPTS,
                                long=PKILL_LONG, long_values=PKILL_ARG_LONG)
    full, exact = bool(parsed.flags & {"f", "full"}), bool(parsed.flags & {"x", "exact"})
    icase, invert = bool(parsed.flags & {"i", "ignore-case"}), bool(parsed.flags & {"v", "inverse"})
    pattern = parsed.operands[0] if parsed.operands else ""
    label = "%s %s%s" % (verb, "-f " if full else "", pattern or "(no pattern)")
    try:
        rx = re.compile("^(?:%s)$" % pattern if exact else pattern, re.I if icase else 0)
    except re.error:
        return label, None

    def hit(row):
        if full:
            seen = bool(rx.search(row.get("cmd") or row.get("name") or ""))
        else:
            seen = bool(rx.search(_bare(row.get("name")))) or bool(rx.search(row.get("name") or ""))
        return seen != invert
    return label, hit


def _killall_selector(args):
    parsed = _shell_lex.options([a for a in args if not _SIGNAL_WORD.fullmatch(a)], short_values=KILLALL_ARG_OPTS,
                                long=KILLALL_LONG, long_values=KILLALL_ARG_LONG)
    regexp, names = bool(parsed.flags & {"r", "regexp"}), parsed.operands
    label = "killall %s" % (" ".join(names) or "(no name)")
    if not names:
        return label, None
    if regexp:
        try:
            rxs = [re.compile(n, re.I) for n in names]
        except re.error:
            return label, None
        return label, lambda row: any(r.search(row.get("name") or "") for r in rxs)
    return label, _name_is(*names)


def _like_regex(text):
    return re.compile("^" + "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in text) + "$", re.I)


def _where_selector(label, text):
    """A WMI `where` or `-Filter` condition as a predicate, None when any part of it is not a plain
    name, commandline or processid comparison."""
    text = text.replace("\\", "")
    clauses = WHERE_CLAUSE_RE.findall(text)
    leftover = re.sub(r"\b(?:and|or)\b|[\s()'\"]", "", WHERE_CLAUSE_RE.sub("", text), flags=re.I)
    if not clauses or leftover:
        return label, None
    preds = []
    for field, op, a, b, c in clauses:
        value, field = a or b or c, field.lower()
        if field == "processid":
            preds.append(lambda row, v=value: str(row.get("pid")) == v)
            continue
        key = "name" if field in ("name", "caption") else "cmd"
        rx = _like_regex(value) if op.lower() == "like" else re.compile("^" + re.escape(value) + "$", re.I)
        preds.append(lambda row, k=key, r=rx: bool(r.match(row.get(k) or "")))
    combine = any if re.search(r"\bor\b", text, re.I) else all
    return label, lambda row: combine(p(row) for p in preds)


def _taskkill_switch(word):
    """A taskkill switch name, lowercase (`/IM`, `//IM` from Git Bash, `-im`), or ''."""
    m = re.fullmatch(r"(?:/{1,2}|-)(\w+)", word)
    return m.group(1).lower() if m else ""


def _taskkill_selectors(args):
    out, i = [], 0
    while i < len(args):
        flag = _taskkill_switch(args[i])
        value = args[i + 1] if i + 1 < len(args) else ""
        if flag == "im":
            out.append(("taskkill /IM %s" % value, _name_glob([value])))
            i += 1
        elif flag == "fi":
            m = re.fullmatch(r"\s*(\w+)\s+(eq|ne)\s+(.*?)\s*", value, re.I)
            label = "taskkill /FI %s" % value
            if m and m.group(1).lower() == "imagename" and m.group(2).lower() == "eq":
                out.append((label, _name_glob([m.group(3)])))
            elif m and m.group(1).lower() == "pid" and m.group(2).lower() == "eq" and m.group(3).isdigit():
                out.append((label, _pid_in([m.group(3)])))
            else:
                out.append((label, None))
            i += 1
        i += 1
    return out


def _stop_process_selectors(args, producer_names):
    """Selectors for Stop-Process: -Name names, -Id or positional ids, else the names a piped Get-Process selects
    (`producer_names`, None when the pipeline holds anything this cannot read)."""
    names, ids, i, opaque = [], [], 0, False
    while i < len(args):
        tok = args[i]
        i += 1
        low = tok.lower()
        value = low.split(":", 1)[1] if ":" in low else None
        if _shell_lex.ps_param(tok, "name") or _shell_lex.ps_param(tok, "processname", 2):
            names += [n for n in (tok.split(":", 1)[1] if value is not None else args[i] if i < len(args) else "")
                      .split(",") if n]
            i += value is None
        elif _shell_lex.ps_param(tok, "id", 2):
            ids += [n for n in (value if value is not None else args[i] if i < len(args) else "").split(",") if n]
            i += value is None
        elif _shell_lex.ps_param(tok, "inputobject", 2):
            opaque = True
            i += value is None
        elif tok.startswith("-"):
            continue
        elif tok.isdigit():
            ids.append(tok)
        else:
            names.append(tok)
    out = []
    if names:
        out.append(("Stop-Process -Name %s" % ",".join(names), _name_glob(names)))
    if ids:
        out.append(("Stop-Process -Id %s" % ",".join(ids), _pid_in([n for n in ids if n.isdigit()])))
    if opaque:
        out.append(("Stop-Process -InputObject", None))
    if not out:
        if producer_names is None:
            out.append(("Stop-Process fed by a pipeline", None))
        else:
            out.append(("Get-Process %s | Stop-Process" % (",".join(producer_names) or "(all)"),
                        _name_glob(producer_names or ["*"])))
    return out


def _get_process_names(words):
    """Names a bare `Get-Process ...` pipeline head selects, or None when the stage is anything else."""
    verbs = _verbs(words)
    if not verbs or verbs[0][0] not in ("get-process", "gps"):
        return None
    args, names, i = verbs[0][1], [], 0
    while i < len(args):
        tok = args[i]
        i += 1
        if PS_NAME_FLAG_RE.fullmatch(tok.lower()):
            names += (args[i] if i < len(args) else "").split(",")
            i += 1
        elif tok.startswith("-"):
            if tok.lower() in ("-erroraction", "-ea"):
                i += 1
        else:
            names += tok.split(",")
    return [n for n in names if n]


def _producer(n, segments):
    """Names the one `Get-Process` stage piped into stage `n` selects, or None (no single readable producer)."""
    chain, j = [], n - 1
    while j >= 0 and segments[j].op == "|":
        chain.insert(0, segments[j])
        j -= 1
    return _get_process_names([w.value for w in chain[0].words]) if len(chain) == 1 else None


_SKIPPED_PYTHON_TOKENS = frozenset(token for token in (
    tokenize.STRING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
    tokenize.ENCODING, tokenize.ENDMARKER,
    getattr(tokenize, "FSTRING_START", None), getattr(tokenize, "FSTRING_MIDDLE", None),
    getattr(tokenize, "FSTRING_END", None)) if isinstance(token, int))


def _python_code_text(program):
    """A Python `-c` program's code tokens, string literals and comments dropped: its quoted data is not a kill
    command it runs. A program the tokenizer cannot read runs nothing, so its code is empty."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(program).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return ""
    return " ".join(tok.string for tok in tokens if tok.type not in _SKIPPED_PYTHON_TOKENS)


_PYTHON_C = re.compile(r"-[bBdEiIOPqsSuvx]*c")


def _python_args(words):
    """A Python stage's arguments, else None."""
    verbs = _verbs(words)
    return verbs[0][1] if verbs and _bare(verbs[0][0]) in ("python", "python3", "py") else None


def _win32_scan_text(words):
    """`words` for the Win32_Process text search; a Python `-c` program contributes its code tokens only."""
    args = _python_args(words)
    if args is None:
        return " ".join(words)
    out, i = [], 0
    while i < len(args):
        if _PYTHON_C.fullmatch(args[i]) and i + 1 < len(args):
            out.append(_python_code_text(args[i + 1]))
            i += 2
        else:
            out.append(args[i])
            i += 1
    return " ".join(out)


def _program_source(args):
    """("-c", program) or ("stdin", None) for where a Python stage with `args` reads its program; None when it runs a
    script file or a module."""
    i = 0
    while i < len(args):
        a = args[i]
        if _PYTHON_C.fullmatch(a):
            return ("-c", args[i + 1]) if i + 1 < len(args) else None
        if a == "-":
            break
        if not a.startswith("-") or a == "-m":
            return None
        i += 2 if a in ("-W", "-X") else 1
    return "stdin", None


def _inline_programs(segments):
    """The Python programs the stages of one lexed body run inline: a `-c` argument, or the heredoc or here-string a
    stage reads on stdin, its own or the one piped into it."""
    for n, seg in enumerate(segments):
        args = _python_args([w.value for w in seg.words])
        source = _program_source(args) if args is not None else None
        if source is None:
            continue
        if source[0] == "-c":
            yield source[1]
            continue
        feeders = [seg] + ([segments[n - 1]] if n and segments[n - 1].op in ("|", "|&") else [])
        yield from (hd.body for feeder in feeders for hd in feeder.heredocs)


def _commands_run(cmd, depth=0):
    """`cmd`, then each command an inline Python program in it launches, and theirs: every kill check reads each."""
    yield cmd
    if depth >= _MAX_LAUNCH_DEPTH:
        return
    for _kind, _text, segments, _depth in _shell_lex.walk(cmd):
        for program in _inline_programs(segments):
            for launched in _shell_lex.python_commands(program):
                yield from _commands_run(launched, depth + 1)


def _name_selectors(cmd):
    """[(label, predicate-or-None)] for every name- or pattern-addressed kill in the executing stages of `cmd`.
    None marks a form whose target set cannot be resolved."""
    readers = READ_ONLY_VERBS | NAME_EXTRA_READERS
    stages = []
    for _kind, _text, segments, _depth in _shell_lex.walk(cmd):
        for n, seg in enumerate(segments):
            words = [w.value for w in seg.words]
            verb = _segment_verb(words)
            if not words or verb in readers or (verb in ("python", "python3", "py")
                                                and any(_shell_lex.base(w) == "reap.py" for w in words)):
                continue
            stages.append((n, segments, words, _verbs(words)))
    verbs = [v for stage in stages for v, _args in stage[3]]
    kills = any(v in ("kill", "taskkill", "stop-process", "spps") for v in verbs)
    out = []
    for n, segments, words, chain in stages:
        piped = n > 0 and segments[n - 1].op == "|"
        for k, (verb, args) in enumerate(chain):
            if verb in ("pkill", "pgrep"):
                if verb == "pkill" or kills:
                    out.append(_pkill_selector(verb, args))
            elif verb == "killall":
                out.append(_killall_selector(args))
            elif verb == "pidof":
                if kills:
                    out.append(("pidof %s" % " ".join(args), _name_is(*args)))
            elif verb == "taskkill":
                out.extend(_taskkill_selectors(args))
            elif verb in ("stop-process", "spps") or (verb == "kill" and piped and not any(a.isdigit() for a in args)):
                out.extend(_stop_process_selectors(args, _producer(n, segments) if piped else None))
            elif verb == "wmic":
                rest = " ".join(args)
                w = re.search(r"\bprocess\b\s+where\b(?P<cond>.*?)\b(?:delete|call\s+terminate)\b", rest, re.I | re.S)
                if w:
                    out.append(_where_selector("wmic process where%s" % w.group("cond").rstrip(), w.group("cond")))
                elif re.search(r"\bprocess\b.*\b(?:delete|call\s+terminate)\b", rest, re.I | re.S):
                    out.append(("wmic process with no condition", None))
            elif verb == "xargs" and k + 1 < len(chain) and chain[k + 1][0] in ("kill", "taskkill") \
                    and not any(v in ("pkill", "pgrep") for v in verbs):
                out.append(("xargs kill fed by a pipeline", None))
    joined = " ".join(_win32_scan_text(words) for _n, _s, words, _c in stages)
    if re.search(r"win32_process", joined, re.I) and re.search(
            r"\bTerminate\b|Remove-(?:Cim|Wmi)(?:Instance|Object)", joined, re.I):
        filters = [words[k + 1] for _n, _s, words, _c in stages for k in range(len(words) - 1)
                   if _shell_lex.ps_param(words[k], "filter", 2) or _shell_lex.ps_param(words[k], "query", 2)]
        piped_where = any(v in ("where-object", "where", "?") for v in verbs)
        if filters and not piped_where:
            out.append(_where_selector("Win32_Process Terminate", filters[0]))
        else:
            out.append(("Win32_Process Terminate with no readable filter", None))
    return out


def _unnamed_pid_kills(cmd):
    """Labels of the kills whose pids the call does not name (K-XA, owner 2026-11-23): a `kill`, `taskkill /PID` or
    `Stop-Process -Id` operand read from a variable or a substitution. `$!` (the call's own background job), a
    variable every assignment of which is `$!` (`PID=$!`), a shell's own pid (`$$`, `$BASHPID`: a self-signal stops
    nothing else), a `kill -0` probe and a pgrep/pidof substitution (resolved by name in `_name_selectors`) are
    named."""
    out = []
    jobs = _job_pid_aliases(cmd)
    own = () if isinstance(cmd, _shell_lex.PowerShellText) else ("$$", "$BASHPID", "${BASHPID}")
    for _seg, words, _previous, _text in _stages(cmd):
        if _segment_verb(words) in READ_ONLY_VERBS | NAME_EXTRA_READERS:
            continue
        for verb, args in _verbs(words):
            if verb == "kill":
                operands, sends = _kill_operands(args)
                if not sends:
                    continue
            elif verb == "taskkill":
                operands = [args[i + 1] for i, a in enumerate(args[:-1]) if _taskkill_switch(a) == "pid"]
            elif verb in ("stop-process", "spps"):
                operands = [args[i + 1] for i, a in enumerate(args[:-1]) if _shell_lex.ps_param(a, "id", 2)]
            else:
                continue
            if any(_unnamed(a, jobs, own) for a in operands):
                out.append("%s %s" % (verb, " ".join(args)))
    return out


_VARIABLE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")


def _job_pid_aliases(cmd):
    """Names `cmd` uses only as a literal alias of `$!`: every bare mention, read resolved (`_shell_walk.bare_uses`), is
    a shell assignment `NAME=$!`. A `read`, a `for`, an `export` or any other assignment of the name, by any spelling,
    makes it no alias."""
    out = set()
    for name in set(m.group(1) for m in _VARIABLE.finditer(cmd)):
        uses = _shell_walk.bare_uses(cmd, name)
        if uses and all(use == "$!" for use in uses):
            out.add(name)
    return out


def _unnamed(operand, jobs=frozenset(), own=()):
    """True when a pid operand is read from a variable or a substitution, other than `$!` (the call's own job), a
    variable in `jobs` (a literal alias of `$!`), the shell's own pid in `own` (`$$`, `$BASHPID`) and a pgrep/pidof
    substitution (resolved by name in `_name_selectors`)."""
    alias = _VARIABLE.fullmatch(operand)
    if operand == "$!" or operand in own or not operand.startswith(("$", "`")) or (alias and alias.group(1) in jobs):
        return False
    body = operand[2:] if operand.startswith("$(") else operand[1:] if operand.startswith("`") else ""
    return not re.match(r"\s*(?:pgrep|pidof)\b", body)


def _protected_reason(row, protected):
    line = row.get("cmd") or row.get("name") or ""
    for pat, why in protected:
        if re.search(pat, line, re.I):
            return why
    return None


def _name_kill_problems(cmd):
    selectors = [s for command in _commands_run(cmd) for s in _name_selectors(command)]
    problems = ["  `%s`: the target set cannot be resolved. A kill is irreversible and an unresolved "
                "pattern is an unread target." % label for label, pred in selectors if pred is None]
    live = [(label, pred) for label, pred in selectors if pred is not None]
    if not live:
        return problems
    table = _process_table()
    protected = _protected()
    if not table:
        return problems + ["  cannot read the process table, so `%s` cannot be resolved to the processes "
                           "it would stop." % live[0][0]]
    for label, pred in live:
        shown = 0
        for pid, row in sorted(table.items()):
            why = _protected_reason(row, protected) if pred(row) else None
            if why and shown < MAX_MATCH_LINES:
                shown += 1
                problems.append("  `%s` matches PID %s, %s\n      %s"
                                % (label, pid, why, (row.get("cmd") or row.get("name") or "")[:160]))
    return problems


def _pid_problems(cmd, env):
    allowed = {p.strip() for p in (env.get("HARNESS_ALLOW_KILL") or "").replace(",", " ").split() if p}
    problems = []
    deadline = _now() + _git_run.remaining(HOOK_BUDGET_S)
    protected = _protected()
    for pid, is_kill in [form for command in _commands_run(cmd) for form in pid_forms(command)]:
        if pid in allowed:
            continue
        line = commandline(pid, msys_first=True, deadline=deadline) if is_kill else commandline(pid, deadline=deadline)
        if line is None:
            problems.append("  PID %s: could not resolve. A kill is irreversible and an unread "
                            "PID is an unread target." % pid)
            continue
        if line == "":
            problems.append("  PID %s: no such process — it already exited, or the number is "
                            "stale. Re-read the list before killing." % pid)
            continue
        for pat, why in protected:
            if re.search(pat, line, re.I):
                problems.append("  PID %s is %s\n      %s" % (pid, why, line[:160]))
                break
    return problems


def verdict(cmd, env):
    pid_problems = _pid_problems(cmd, env)
    name_problems = _name_kill_problems(cmd) + [
        "  `%s`: the call does not name the pids it stops, so they cannot be read before it acts." % label
        for command in _commands_run(cmd) for label in _unnamed_pid_kills(command)]
    if not pid_problems and not name_problems:
        return None
    return ("BLOCKED kill (CLAUDE.core.md §Shell Discipline) — the target is not what a truncated shell list shows.\n"
            + "\n".join(pid_problems + name_problems)
            + "\n\nStop it through the reaper (`python3 .claude/tools/reap.py --help`): it refuses shared infra and another session's process, and writes a ledger row.\n"
              "A Bash-tool background task is NOT an OS process to taskkill — stop it with "
              "KillShell/TaskStop by its task id.\n"
            + ("A kill by name or pattern stops every process that matches; `HARNESS_ALLOW_KILL` covers a PID only."
               if name_problems else
               "Deliberate raw kill: prefix `HARNESS_ALLOW_KILL=<pid>` (naming the pid a second time)."))


# Closing terminal windows by handle, title or host process. Every Windows Terminal window belongs to
# one WindowsTerminal.exe, and a title follows the foreground command, so a `python.exe` title is a
# live session as often as a dead launch-error window.
# The text is any language (a scratch .py or .ps1 the call runs), so this stays a text match; its switch spellings are
# every form taskkill (`/IM`, `//IM`, `-im`) and Stop-Process (`-Name` by any prefix, `-ProcessName`) accept.
WINDOW_CLOSE_RE = re.compile(
    r"CloseMainWindow|\bWM_CLOSE\b|\bSC_CLOSE\b|0xF060"
    r"|\b(?:Post|Send)Message\w*\s*\([^)]*0x(?:0*10|112)\b"
    r"|taskkill[^\n;|]*?(?:/{1,2}|-)IM[\s:]+['\"]?(?:WindowsTerminal|wt|OpenConsole|conhost)\b"
    r"|Stop-Process[^\n;|]*?-(?:n(?:a(?:m(?:e)?)?)?|processname)[\s:]+['\"]?(?:WindowsTerminal|wt|OpenConsole|conhost)\b"
    r"|(?:WindowsTerminal|OpenConsole|conhost)\b[^\n]*\|\s*Stop-Process", re.I)


# Reader arguments are data; `_stages` visits their executing substitutions separately.
READ_ONLY_VERBS = frozenset((
    "grep", "egrep", "fgrep", "rg", "cat", "head", "tail", "less", "more", "wc", "ls", "stat", "file", "diff",
    "select-string", "get-content", "gc"))


def _segment_verb(words):
    words = [w for w in words if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]
    return _shell_lex.base(words[0]) if words else ""


def window_close_verdict(cmd, cwd=None):
    """Deny terminal-window closes in executing stages and their scratch scripts, or None.

    Quoted reader arguments are data; substitutions and every non-reader stage are inspected.
    Proof and hook bodies outside `.claude/scratch/` are not scanned.
    """
    every = list(_stages(cmd))
    stages = [(seg, words, text) for seg, words, _previous, text in every if _segment_verb(words) not in READ_ONLY_VERBS]
    # A heredoc body is a program in any language (`python3 - <<EOF`), so its text is read whoever reads it.
    texts = ["\n".join([text[seg.start:seg.end] + ("|" if seg.op == "|" else "") for seg, _words, text in stages]
                       + [hd.body for seg, _words, _previous, _text in every for hd in seg.heredocs])]
    for _seg, words, _text in stages:
        token = _run_ref(words)
        scratch = token and "/.claude/scratch/" in "/" + token.replace("\\", "/").lstrip("/")
        body = _read_script(token, cwd) if scratch else None
        if body:
            texts.append(body)
    if not any(WINDOW_CLOSE_RE.search(t) for t in texts):
        return None
    return ("BLOCKED window close (CLAUDE.core.md §Shell Discipline) — terminal windows share one WindowsTerminal.exe, "
            "and a window's title follows its foreground command, so no title or process name tells a dead error "
            "window from a live session, possibly this one.\n"
            "Ask the owner to close them.")


def _output(decision, reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _allow_kill_prefixes(cmd):
    """The `HARNESS_ALLOW_KILL=<pid>` values `cmd` sets as a prefix of a command it runs (the documented bypass), in
    the command or a body it runs. A heredoc body, a quoted argument or a comment that spells it sets nothing. The
    value is the word's source text, as v1 read it."""
    out = []
    for _kind, _text, segments, _depth in _shell_lex.walk(cmd):
        for segment in segments:
            words = segment.words
            k = 0
            while k < len(words) and _ASSIGNMENT.match(words[k].value):
                k += 1
            if k == len(words):
                continue  # a bare assignment prefixes no command
            out += [w.raw.split("=", 1)[1] for w in words[:k] if w.value.startswith("HARNESS_ALLOW_KILL=")]
    return out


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
    inline = dict(os.environ)
    for value in _allow_kill_prefixes(cmd):
        inline["HARNESS_ALLOW_KILL"] = inline.get("HARNESS_ALLOW_KILL", "") + " " + value
    why = window_close_verdict(cmd, payload.get("cwd")) or verdict(cmd, inline)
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
