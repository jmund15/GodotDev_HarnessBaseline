#!/usr/bin/env python3
"""
Hook: PreToolUse (Bash|PowerShell), run by pre_bash_dispatch — owns how a session waits on a job.

Rule homes: `CLAUDE.interactive.md` §Waits and wakes (the orchestrator's wait),
`CLAUDE.core.md` §Core Principles *What a turn costs* (no repeated status check), and
guards/common.md (one line naming a never-woken caller's wait; this hook's notes carry the recipe). Counts are per caller (the
orchestrator, or one subagent by payload `agent_id`; `session_id` is shared with the parent). The wait
a caller should use depends on whether a backgrounded job wakes it:
- woken: the interactive session (CLAUDE_CODE_ENTRYPOINT=cli, CLAUDE_CODE_SIDECAR unset) and an Agent-tool subagent,
  known by its `.meta.json` under the session's `subagents/` dir (`_agent_tool_subagent`);
- never woken: a launcher or print-mode `claude -p` child (`in_delegate`: CLAUDE_CODE_SIDECAR set, or
  CLAUDE_CODE_ENTRYPOINT=sdk-cli; the session ends at its turn's end) and a Workflow subagent (agent_type
  "workflow-subagent", or a job's own agentType such as "<job>-author", whose `.meta.json` sits under
  `subagents/workflows/<run>/`). A subagent whose kind is
  unknown counts as never woken, the safe side: one bounded foreground call, never a trap.

1. Foreground wait loop (`until`/`while`/`for` with `sleep`/`Start-Sleep` inside). An interactive
   orchestrator's timeout above SUBAGENT_WAIT_MS becomes `run_in_background: true`; a shorter loop
   stays foreground to avoid the extra dispatch and wake. That orchestrator's backgrounded Bash loop, its own or
   rewritten, runs under a `timeout` wrapper of ORCHESTRATOR_WAIT_MS whatever its timeout field says, so its wake
   lands inside the one-hour prompt cache even when the job never ends; a backgrounded job that is not a loop is
   untouched. When the loop's done-test reads a file that a still-running `run_in_background` command of this session
   writes (a `>`/`>>`/`tee` target of its command, or its task output file), that command's completion already wakes
   the orchestrator, so the conversion carries an advisory naming the task and the file (`_live_writer`); the call is
   still converted. A loop (`until`, `while !`, or a `for ... seq` that breaks) whose whole test is one `grep -q` of a
   runner's terminal words in one log is rewritten to one `tools/run_wait.py` call (`_runner_wait`): it ends at that
   runner's own terminal line, a new runner being one row of its RUNNERS, and its bound is the call's (a foreground
   call's timeout less run_wait.MARGIN_S; a never-woken caller's call runs at its clamp) or the check-in's. In a
   woken orchestrator's background check-in, a loop on a bench run's END line (or ROSTER DONE/HALT) goes to the bench
   plugin's `wait_call` instead, which owns its own deadline. Any doubt (another test or marker, an unresolvable path, a
   loop inside a quoted body) leaves the command as it was. A never-woken caller's or subagent's direct `run_wait.py`
   call gets its clamp as its timeout, the bound run_wait's default returns inside. A subagent's timeout is clamped to
   SUBAGENT_WAIT_MS (under its 5-minute prompt cache), and so is a print-mode child's unless its launcher put it on the
   1-hour cache (`CLAUDE_CODE_PROMPT_CACHE_TTL=1h`, `wait_clamp_ms`): that child's clamp is the Bash ceiling. Neither is backgrounded: its wait is bounded foreground calls (`_wait_recipe`).
2. A never-woken caller's `run_in_background` call that holds no wait loop draws an advisory naming the missing wake
   (one that holds a wait loop is item 11's deny), and its advisory names its output file: the client itself ends that
   file with `[exited with code N]` (or `[killed]`), which `run_wait.py` reads, so the hook leaves the command as sent.
   Any other tool's output file is not known to get one, so its advisory, once per window, names the tool-neutral wait
   (`_wait_recipe`).
3. Repeated status poll. A status-only command (every segment a read: date, tail, wc, ls, grep,
   Get-CimInstance, Start-Sleep …, no `>` write) whose shape (only count and delay arguments normalized) matches the caller's
   previous POLL_LIMIT - 1 consecutive Bash calls is denied: each call is a full model turn that
   re-reads the whole context. POLL_LIMIT is a litmus bound: a deliberate re-check before and after
   one action repeats a shape at most twice, so a fourth identical read with nothing run between is a
   poll. Any other command, a wait loop included, resets the count, and so does a non-Bash tool call (an LSP or
   MCP lookup) the transcript shows between two reads. The deny names that caller's wait.
4. Foreground proof batch (advisory only, woken callers only). A segment that executes the runner
   `harness_tests.py` in `--close`, `--all` or no mode, runs pytest naming no single test file (the whole battery),
   or executes proofs under a `tests/` directory directly,
   draws one `additionalContext` line when its expected time exceeds the call's own timeout (BASH_DEFAULT_MS when it
   sets none): always for the three runner modes, else the summed recorded seconds (the runner's `durations_path()`,
   the store every checkout of the repository shares) of the proofs a `--for`/`--proofs-for` run selects or
   the proofs named. An unknown or in-budget time stays silent, and so do `--help`, `--tiers` and a
   command that only names the runner. It never denies; a poll deny replaces it.
6. Raised foreground timeout (rewrite, interactive orchestrator only). A foreground call that is not a wait loop,
   whose timeout exceeds BASH_DEFAULT_MS, stays in the foreground with its timeout set to BASH_DEFAULT_MS and a
   note: a job that ends in time returns this turn with no wake, and one that runs over moves to the background by
   itself and wakes once, while a longer block holds every other wake. The one exception is a proof batch whose every proof has a
   recorded time summing within the timeout (`_timed_fit`), the only job length the harness records. A subagent's
   or print-mode child's timeout above its clamp (`wait_clamp_ms`: SUBAGENT_WAIT_MS, or the Bash ceiling on a 1-hour cache) is clamped
   to it instead (rewrite): a longer call returns to
   an expired prompt cache and rewrites the whole context. The client moves a command still running at the
   clamp to the background, names its output file, and ends that file with `[exited with code N]` (or `[killed]`), so
   `run_wait.py` reads the call's done-test from the client's own line and the hook rewrites no command for it.
5. Blind pipe (background calls only). A `run_in_background` pipeline whose producer stage (a script, a runner, any
   command that is not a short read) reaches a later `tail` or `head` unredirected and unteed is the blind pipe
   (`blind_pipe`): the task's output file already keeps every line, so the stage only holds them until the job exits
   and then drops the ones past its count. A stage that ends the command's last pipeline, outside any group,
   substitution, redirection and trailing operator, is removed for the caller and the note says so (`blind_rewrite`):
   the call's exit code is then the job's own, the failure `tail` reported as success. Every other shape is denied
   with the command to run instead. A short read (`grep`, `git status/log/diff`, `cat`,
   `sed`, `find`...) ends with the call and passes, as do `tail -f`, a `tee` stage and a `tail` of a file.
6. Loop waits are never totalled (never-woken callers). Each is bounded by its per-call clamp (item 1) and by nothing else: the job such a caller waits on is usually its own run, which ends when the caller returns (`reap.py end-seat`), so a total-time deny would force a return that kills the run. Handing a job back is for one under its own launcher and record (guards/common.md).

7. Monitor past its cap. A Monitor call whose `timeout_ms` exceeds MONITOR_CAP_MS is denied: the tool ends every watch
   at that ceiling with no wake, so the request cannot do what it says. The deny names the waiter for a detached
   job's end (the launch's printed WAIT-CMD, or the session watcher) and the Monitor's own bound. It reads the
   requested number only, never the command: a Monitor at or under the cap, or naming none, passes.
8. Session-watcher arm outside run_in_background (denies, interactive orchestrator only). A Bash call without
   `run_in_background` whose segment runs `watch_records.py` with `--session` is denied (`runs_watch_records`):
   in the foreground, or detached with `&`/`nohup`/`disown`, its wake reaches no task notification, and while it lives
   every correct arm waits to take over. Rule home: reference/sidecar_dispatch.md step 6.
9. Trailing background `&` (advises, never denies). A Bash call without `run_in_background` whose command ends a line
   in a single `&` (not `&&`, `2>&1`, `>&`) draws one advisory naming `run_in_background` (`DETACHED_ADVICE`).
   Rule home: `CLAUDE.interactive.md` §Waits and wakes. Class: process guard, advisory first.
10. Covered session-watcher arm (denies, interactive orchestrator only). A `run_in_background` call whose segment
   runs `watch_records.py --session` while the session's hook state (key `sidecar_watchers`) lists a live
   session-wide watcher is denied (`COVERED_REASON`): the redundant arm would only wait to take over. A gone watcher
   or a record watcher passes. Rule home: reference/sidecar_dispatch.md step 6. Class: process guard.
11. Wait loop nobody watches (denies). A Bash call whose wait loop closes with `done`, optional redirections or `)`,
   then a single `&` (quotes blanked, except a shell's `-c` body) is denied (`DETACHED_LOOP_REASON`): the loop runs
   detached whatever `run_in_background` says, so no foreground call or task notification waits on it. A `wait`
   later in the same call blocks the call until the loop ends, so that call passes. The deny names
   the caller's own wait: `run_in_background` and its wake for a woken caller, the foreground recipe for a never-woken
   one. A never-woken caller's `run_in_background` call that holds a wait loop is denied too
   (`BACKGROUND_LOOP_REASON`): no wake reaches it. The interactive orchestrator's own `run_in_background` loop is item 1's
   bounded check-in, which its wake watches. Class: process guard.

Matches the ACTION, never the noun: a command that only names `sleep` passes, and a Monitor (except item 7) or a
backgrounded call is never counted. Class: process guard. State: the shared per-session file
(_hook_state), key `wait_polls`, one entry per caller; an entry idle past STALE_POLL_S is swept.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _background_tasks  # noqa: E402
import _hook_state  # noqa: E402
from _hook_parts import rewrite_note_due  # noqa: E402
from _command_text import runs_script  # noqa: E402
from _prompt_provenance import in_delegate  # noqa: E402
from _win_path import drive_path  # noqa: E402

# Shell syntax, not prose: a bash `until|while <cond>; do ... sleep ... done` whose `; do` follows the
# condition on its line, or a PowerShell `while (...) { ... Start-Sleep ... }`.
_LOOP_SLEEP = re.compile(
    r"\b(?:until|while|for)\b[^\n;]*;\s*do\b(?:(?!(?-i:\bdone\b)).)*?\bsleep\b"
    r"|\bwhile\s*\([^\n]*\)\s*\{(?:(?!\}).)*?\bStart-Sleep\b",
    re.IGNORECASE | re.DOTALL,
)

# A heredoc body is stdin for the program before `<<`; only a shell runs it as code. The head is anchored at a
# line start: unanchored, the lazy `[^\n]*?` head is tried at every offset and rescans the rest of its line each
# time, which is quadratic on a long line; anchored, each line start is tried once, so the scan is linear.
_HEREDOC = re.compile(r"^(?P<head>[^\n]*?)<<-?\s*(?P<q>['\"]?)(?P<tag>\w+)(?P=q)[^\n]*\n(?P<body>.*?)^[ \t]*(?P=tag)[ \t]*$",
                      re.DOTALL | re.MULTILINE)
_SHELL_WORDS = frozenset(("bash", "sh", "zsh", "dash", "pwsh", "powershell", "su", "flock", "script"))
# A quoted `-c`/`-e`/`-p` program is code for the program before it; only a shell runs it as shell code.
_INLINE_PROGRAM = re.compile(
    r"""(?P<head>(?:^|(?<=[\s;&|(]))(?P<prog>[\w./\\:-]+)(?:\s+-[\w-]+)*?\s+-[cep]\s+)(?P<body>"(?:\\.|[^"\\])*"|'[^']*')""",
    re.DOTALL)
_INLINE_FLAGS = frozenset(("-c", "-e", "-p"))
# Only the program's own script runs; later words are its argv, except under `python -m`, whose runner
# (pytest) executes each path. These python flags take a value word.
_VALUE_FLAGS = frozenset(("-X", "-W", "-Q"))

POLL_LIMIT = 4
SUBAGENT_WAIT_MS = _hook_state.SUBAGENT_CACHE_WARM_SECONDS * 1000
BASH_DEFAULT_MS = 120000
BASH_CEILING_MS = 600000  # the Bash tool's own timeout ceiling
TIMEOUT_BIN = "/usr/bin/timeout"  # Git Bash's coreutils; a bare `timeout` can resolve to Windows' timeout.exe (a pause)
_DEADLINE = re.compile(r"^\s*(?:/usr/bin/)?timeout\s+\d")
ORCHESTRATOR_WAIT_MS = int(_hook_state.ORCHESTRATOR_CHECKIN_SECONDS * 1000)  # the watcher's check-in
MONITOR_CAP_MS = 1800000  # the Monitor tool's own ceiling: it stops a watch there whatever `timeout_ms` asks
STATE_KEY = "wait_polls"
STALE_POLL_S = 3600  # the longest prompt cache: a caller idle this long re-reads uncached either way
_STATUS_VERBS = frozenset((
    "date", "tail", "head", "wc", "cat", "ls", "stat", "test", "[", "[[", "grep", "rg", "echo", "printf",
    "sleep", "ps", "tasklist", "pgrep", "du", "sort", "uniq", "cut", "tr", "true", "cd", "pwd",
    "get-content", "gc", "get-item", "get-childitem", "get-process", "get-ciminstance", "start-sleep",
    "test-path", "select-string", "select-object", "where-object", "measure-object", "format-list",
    "out-string", "write-host", "write-output", "set-location",
))
# A loop's closing `done` (starting a command, never the word inside `echo done`), then only redirections or a
# closing `)`, then a single `&` that backgrounds the loop.
_LOOP_DETACHED = re.compile(
    r"(?:^|[;&|(\n])[ \t]*done\b(?:[ \t]*\)|[ \t]*\d*[<>]{1,2}[ \t]*&?[^\s;&|)]+)*[ \t]*(?<![&>|<])&(?!&)")
# A `wait` builtin later in the same call: the call blocks until its detached loop ends, so the loop is watched.
_WAITS_LATER = re.compile(r"(?:^|[;&|(\n])[ \t]*wait\b")
_HARMLESS_REDIRECT = re.compile(r"\d?>\s*(?:/dev/null|\$null|nul)\b|\d?>&\d", re.IGNORECASE)
_DETACHED_LINE = re.compile(r"(?<![&>|<])&[ \t]*(?=\r?\n|\Z)")

_WAIT_RECIPE = (
    "wait in foreground calls with a Bash timeout of at most %d ms in a subagent or a `claude -p` child (its cache "
    "lives %s), repeated only while the job runs: `python3 .claude/tools/run_wait.py <file>` on a run's log "
    "or a Bash call's output file, `until <done-test>; do sleep 30; done` on a job that writes neither"
)


def _wait_recipe():
    """The wait recipe with this caller's own bound and cache lifetime (`wait_clamp_ms`), so it names the one bound that
    caller's call is clamped to."""
    clamp = wait_clamp_ms()
    return _WAIT_RECIPE % (clamp, "1 hour" if clamp == BASH_CEILING_MS else "5 minutes")
MONITOR_REASON = (
    "BLOCKED Monitor timeout_ms %d: the tool caps every Monitor at %d ms (%d minutes) and ends it there with no "
    "wake, so a longer request is a watch that dies silently. To wait on a detached job's end, use its own waiter "
    "with Bash run_in_background and a 7200000 ms timeout: the `WAIT-CMD` its launch printed, "
    "or `%s`; each checks in at %d minutes, "
    "inside the one-hour prompt cache. Keep a Monitor for intermediate events "
    "(`CLAUDE.interactive.md` §Waits and wakes), with timeout_ms at most %d."
)
POLL_REASON_MAIN = (
    "BLOCKED repeated status poll: this is the %d%s consecutive run of the same status check, and each "
    "run is a full turn that re-reads your whole context. Run the job with run_in_background: true and "
    "act on its one wake, or use a Monitor filtered to the lines that change your next action "
    "(`CLAUDE.core.md` §Core Principles *What a turn costs*)."
)
POLL_REASON_AGENT = (
    "BLOCKED repeated status poll: this is the %d%s consecutive run of the same status check, and each "
    "run is a full turn that re-reads your whole context. No completion notification reaches this "
    "session, so a backgrounded job never wakes you: %s."
)
DETACHED_LOOP_REASON = (
    "[wait] DENIED: this wait loop ends in a single `&`, so it runs detached: no foreground call and no task "
    "notification watches it, and the turn can end while it waits (`CLAUDE.interactive.md` §Waits and wakes). Re-issue it "
    "without the `&`%s"
)
_DETACHED_LOOP_WOKEN = ", with run_in_background: true: its end wakes you."
BACKGROUND_LOOP_REASON = (
    "[wait] DENIED: no completion notification reaches this session, so a wait loop in a background call waits on "
    "nothing you watch, and the turn can end before it does. Instead, %s"
)
NO_WAKE_ADVICE = (
    "[wait] No completion notification reaches this session for a backgrounded job. This call's output file ends with "
    "the client's `[exited with code <code>]` line when the job finishes (or `[killed]`): keep working, then wait with "
    "`python3 .claude/tools/run_wait.py <that file>` in foreground calls, repeated only while the job runs; never "
    "re-check it call after call."
)
NO_WAKE_SHORT = ("[wait] No wake reaches this session: wait on this call's output file with "
                 "`python3 .claude/tools/run_wait.py <that file>`, as before.")
# A PowerShell call's output file is not known to carry the closing line, so its note names the tool-neutral wait.
NO_WAKE_OTHER = (
    "[wait] No completion notification reaches this session for a backgrounded job. To wait for this one, keep "
    "working, then %s; never re-check it call after call."
)


WATCH_REASON = (
    "BLOCKED session-watcher arm outside run_in_background: a watcher started in a foreground call, or detached with "
    "&, nohup or disown, delivers its wake to no task notification, and while it lives every correct arm waits to take over. "
    "Run `%s` %s (reference/sidecar_dispatch.md step 6)."
)
COVERED_REASON = (
    "BLOCKED session-watcher arm: this session's watcher is already armed and live, and it covers every job this "
    "session launches, so this arm would only wait to take over. Launch the job without an arm "
    "(reference/sidecar_dispatch.md step 6)."
)
BATCH_ADVICE = (
    "[wait] This foreground proof batch is expected to take %s, past this call's %d s timeout. Run it with "
    "run_in_background: true and act on its one wake; a batch that ends inside its call stays in the foreground, "
    "which costs no wake (`CLAUDE.interactive.md` §Waits and wakes)."
)
RAISED_NOTE = (
    "[wait] Clamped this call's %d ms timeout to the default: a job that ends in time returns this turn with no "
    "wake, and one that runs over moves to the background by itself (`CLAUDE.interactive.md` §Waits and wakes)."
)
RUN_WAIT_RAISED = "[wait] Raised this run_wait call's %d ms timeout to the %d ms wait clamp, so it can wait its whole bound."
CLAMP_NOTE = (
    "[wait] Clamped this foreground call's timeout from %d to %d ms: a longer call returns to an expired "
    "prompt cache (5 minutes; 1 hour for a child its job put on one) and rewrites your whole context."
)
CLAMP_WAIT = (
    " If it is still running then, the client moves it to the background and names its output file; that file ends "
    "with the client's `[exited with code <code>]` line, so wait with `python3 .claude/tools/run_wait.py <that file>`, "
    "repeated only while the job runs. A `claude -p` child's client stops a moved command 10 minutes after the move: "
    "start a command that may run longer with run_in_background and a `timeout` that covers it."
)
DETACHED_ADVICE = (
    "[wait] A trailing `&` detaches this job outside the run_in_background wake (`CLAUDE.interactive.md` §Waits and wakes). "
    "Set run_in_background: true on this call instead and act on its one wake."
)
_PYTHON = re.compile(r"^(?:python[\d.]*|py)$")
_PROOF_RUNNERS = frozenset(("bash", "sh", "node", "pwsh", "powershell"))
_PROOF_NAME = re.compile(r"^(?:test_.+|.+_test)\.(?:py|sh|mjs|js|ps1)$")


def _ordinal(n):
    return "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def _segments(command):
    return [s.strip(" \t()`$") for s in re.split(r"[;&|\n]+", command) if s.strip(" \t()`$")]


def is_status_only(command):
    """True when every segment of `command` only reads state (and nothing writes through `>`)."""
    text = str(command or "")
    if not text.strip() or ">" in _HARMLESS_REDIRECT.sub("", text):
        return False
    for seg in _segments(_HARMLESS_REDIRECT.sub("", text)):
        words = seg.split()
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        if not words:
            continue
        seg = " ".join(words)
        verb = words[0].strip("'\"").lower()
        if verb.rsplit("/", 1)[-1].removesuffix(".exe") in _SHELL_WORDS:
            inner = re.split(r"\s-(?:Command|c)\s+", seg, maxsplit=1, flags=re.IGNORECASE)
            if len(inner) != 2 or not is_status_only(inner[1].strip().strip("\"'")):
                return False
            continue
        if verb not in _STATUS_VERBS:
            return False
    return True


def shell_code(command):
    """`command` with every heredoc body blanked whose reader is not a shell: that body is data."""
    def blank(m):
        words = re.findall(r"[\w.-]+", m.group("head"))
        reader = next((w.lower() for w in reversed(words) if not w.startswith("-")), "")
        if reader.rsplit("/", 1)[-1].removesuffix(".exe") in _SHELL_WORDS:
            return m.group(0)
        return m.group(0)[:m.start("body") - m.start()] + "\n" * m.group("body").count("\n") + \
            m.group(0)[m.end("body") - m.start():]
    def blank_inline(m):
        if m.group("prog").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe") in _SHELL_WORDS:
            return m.group(0)
        return m.group("head") + '""'
    text = str(command or "")
    # `_HEREDOC` is linear at every command length (its head is anchored at a line start). `_INLINE_PROGRAM` runs
    # only where an inline program can be: a quoted body and a `-c`/`-e`/`-p` word. Their absence leaves the text
    # unchanged either way.
    text = _HEREDOC.sub(blank, text)
    if ('"' in text or "'" in text) and any(flag in text for flag in ("-c", "-e", "-p")):
        text = _INLINE_PROGRAM.sub(blank_inline, text)
    return text


_QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'")


def _unquoted(code):
    """`shell_code` output with each quoted string blanked unless a shell runs it (`bash -c '…'`): a loop that
    only appears inside an `echo` or a grep pattern is data."""
    keep = {m.start("body") for m in _INLINE_PROGRAM.finditer(code)
            if m.group("prog").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe") in _SHELL_WORDS}
    return _QUOTED.sub(lambda m: m.group(0) if m.start() in keep else '""', code)


# Only a display count or a delay varies between polls of one target; file names and process ids keep their digits.
_COUNT_ARG = re.compile(
    r"(?<!\S)-\d+(?![\w.])"
    r"|(?<!\S)(?P<opt>-{1,2}(?:n|c|lines|bytes|tail|last|first|totalcount|seconds|s|milliseconds|m)(?:=|\s+)?)"
    r"\d+(?:\.\d+)?(?![\w.])"
    r"|(?<![\w-])(?P<sleep>(?:start-)?sleep\s+)\d+(?:\.\d+)?(?![\w.])",
    re.IGNORECASE)


def _shape(command):
    """The poll identity: the whole command with only count and delay arguments normalized, hashed to bound state."""
    text = _COUNT_ARG.sub(lambda m: (m.group("opt") or m.group("sleep") or "-") + "N",
                          re.sub(r"\s+", " ", str(command).strip()))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _caller(payload):
    return str(payload.get("agent_id") or "").strip()


def _agent_tool_subagent(payload):
    """True when the caller's .meta.json sits where the runtime keeps an Agent-tool subagent's:
    <session>/subagents/agent-<id>.meta.json beside the orchestrator's <session>.jsonl. A Workflow job's sits under
    <session>/subagents/workflows/<run>/, and its agent_type is the job's agentType (e.g. <job>-author), so the type
    alone cannot tell the two apart."""
    transcript = str(payload.get("transcript_path") or "")
    if not transcript.endswith(".jsonl"):
        return False
    meta = os.path.join(transcript[:-len(".jsonl")], "subagents", "agent-%s.meta.json" % _caller(payload))
    return os.path.isfile(meta)


def wait_clamp_ms():
    """The longest foreground wait a never-woken caller may hold: its child's prompt-cache lifetime. A child the
    launcher started on a 1-hour cache (`CLAUDE_CODE_PROMPT_CACHE_TTL=1h`) waits to the Bash ceiling; a 5-minute or
    unknown one keeps SUBAGENT_WAIT_MS, failing toward the short cache."""
    return BASH_CEILING_MS if os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL") == "1h" else SUBAGENT_WAIT_MS


def never_woken(payload):
    """True when no completion notification reaches this caller for a backgrounded job."""
    if in_delegate({}, os.environ):  # this process is a `claude -p` child (launcher or sdk-cli): its session ends at its turn's end
        return True
    if not _caller(payload):
        return False
    kind = str(payload.get("agent_type") or "").strip()
    return kind in ("", "workflow-subagent") or not _agent_tool_subagent(payload)


def _ran_between(transcript, start, end):
    """True when the transcript between two polls' sizes holds a tool call that is not a shell row (Bash or
    PowerShell): a shell row is a status read's own call, while an LSP or MCP lookup never reaches this hook, yet
    it is work run between the reads. Unknown sizes read as nothing run, so the count still binds."""
    if not transcript or start is None or end is None or end <= start:
        return False
    try:
        with open(transcript, "rb") as fh:
            fh.seek(start)
            chunk = fh.read(end - start)
    except OSError:
        return False
    for line in chunk.splitlines():
        if b'"tool_use"' not in line:
            continue
        try:
            content = (json.loads(line).get("message") or {}).get("content")
        except ValueError:
            continue
        if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_use"
                                             and b.get("name") not in ("Bash", "PowerShell") for b in content):
            return True
    return False


def _count_poll(payload, command):
    """Record this call for its caller and return how many consecutive identical status polls it makes (0 when it
    is not one). Fails open to 0 when the state cannot be locked."""
    key = _caller(payload) or "main"
    poll = is_status_only(command) and not _LOOP_SLEEP.search(shell_code(command))
    shape = _shape(command) if poll else None
    transcript = str(payload.get("transcript_path") or "")
    try:
        size = os.path.getsize(transcript) if poll and transcript else None
    except OSError:
        size = None

    def update(state):
        polls = state.setdefault(STATE_KEY, {})
        now = time.time()
        for other in [k for k, v in polls.items() if now - float((v or {}).get("at") or 0) > STALE_POLL_S]:
            del polls[other]
        prior = polls.get(key) or {}
        if not poll:
            polls.pop(key, None)
            return 0
        repeat = prior.get("shape") == shape and not _ran_between(transcript, prior.get("offset"), size)
        count = prior.get("count", 0) + 1 if repeat else 1
        polls[key] = {"shape": shape, "count": count, "at": now, "offset": size}
        return count

    path = _hook_state.state_path(payload.get("session_id"))
    if not poll:
        existing = _hook_state.read_json_salvage(path) if os.path.exists(path) else {}
        if key not in (existing.get(STATE_KEY) or {}):
            return 0
    written, count = _hook_state.update_json_locked(path, update)
    return count if written and count else 0


def _words(segment):
    """The segment's words after any leading `NAME=value` assignments, the program name normalized."""
    return _normalized(segment.split())


def _normalized(words):
    """`words` after any leading `NAME=value` assignments, the program name normalized."""
    words = list(words)
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]
    if words:
        words[0] = words[0].strip("'\"").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    return words


_QUOTED_SPAN = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")


def runs_watch_records(command):
    """True when a segment of `command` runs `watch_records.py --session` (`_command_text.runs_script`)."""
    return runs_script(command, "watch_records.py", flag="--session")


def _recorded(runner):
    try:
        with open(runner.durations_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _runner_args(words):
    """The runner's arguments when `words` is `python <...>harness_tests.py ...`, else None."""
    if not words or not _PYTHON.match(words[0]):
        return None
    rest = words[1:]
    while rest and rest[0].startswith("-") and rest[0] != "-":
        rest = rest[1:]
    if rest and rest[0].replace("\\", "/").rstrip("\"'").endswith("harness_tests.py"):
        return rest[1:]
    return None


_TEST_FILE_ARG = re.compile(r"(?:^|/)test_[\w.-]+\.py(?:::|$)")


def _pytest_args(words):
    """The arguments of a pytest run (`pytest ...`, `python -m pytest ...`), else None."""
    if not words:
        return None
    program = words[0].strip("'\"").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if program in ("pytest", "py.test"):
        return words[1:]
    if _PYTHON.match(words[0]):
        rest = words[1:]
        while rest and rest[0].startswith("-") and rest[0] != "-m":
            rest = rest[1:]
        if rest[:2] == ["-m", "pytest"]:
            return rest[2:]
    return None


def _wide_pytest(words):
    """True for a pytest run that names no single test file: the whole battery, minutes long."""
    args = _pytest_args(words)
    return args is not None and not {"--help", "--collect-only"} & set(args) and not any(
        _TEST_FILE_ARG.search(arg.strip("'\"").replace("\\", "/")) for arg in args)


def _proof_names(words):
    """Basenames of the `.claude/tests/` proofs `words` executes directly, else []."""
    program = words[0] if words else ""
    if not (_PYTHON.match(program) or program in _PROOF_RUNNERS):
        return []
    found, module, rest = [], False, iter(words[1:])
    for word in rest:
        if word in _INLINE_FLAGS and program not in _SHELL_WORDS:
            return []
        if word == "-m" and _PYTHON.match(program):
            module = True
            next(rest, None)
            continue
        if word in _VALUE_FLAGS and _PYTHON.match(program):
            next(rest, None)
            continue
        if word.startswith("-") and not module:
            continue
        path = word.strip("'\"").replace("\\", "/")
        name = path.rsplit("/", 1)[-1]
        if "/tests/" in "/" + path and _PROOF_NAME.match(name):
            found.append(name)
        if not module:
            break
    return found


def _parse_runner_args(args):
    """The runner's own parse of `args`, or None when it exits (`--help`, a rejected line). A leftover
    word that is not an option (a redirection) is tolerated; an unknown option, a retired flag
    included, makes a line the runner rejects."""
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parsed, extra = _catalog().build_parser(_PROJECT_ROOT).parse_known_args(args)
    except SystemExit:
        return None
    return None if any(word.startswith("-") for word in extra) else parsed


def _selected_proofs(parsed):
    """Basenames of the proofs a parsed `--for`/`--proofs-for` runner invocation selects."""
    paths = parsed.for_paths or parsed.proofs_for_paths or []
    root = os.path.abspath(parsed.repo or _PROJECT_ROOT)
    touched = [os.path.relpath(p, root).replace(os.sep, "/") if os.path.isabs(p) else p.replace("\\", "/")
               for p in paths]
    if not touched:
        return []
    return [os.path.basename(p) for p in _runner().select_for(root, touched)]


def _catalog():
    claude = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    paths = [os.path.join(claude, name) for name in ("scripts", "tools")]
    sys.path[:0] = paths
    try:
        from _proof_runner import catalog
        return catalog
    finally:
        for path in paths:
            sys.path.remove(path)


_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _watch_records():
    """The module that owns the watcher facts and arm text, loaded only for a call that needs one."""
    tools = os.path.join(_PROJECT_ROOT, ".claude", "tools")
    sys.path.insert(0, tools)
    try:
        import watch_records
    finally:
        sys.path.remove(tools)
    return watch_records


def _runner():
    """The proof runner module, which owns proof selection and the latency budgets."""
    tools = os.path.join(_PROJECT_ROOT, ".claude", "tools")
    sys.path.insert(0, tools)
    try:
        import session_timeline
    finally:
        sys.path.remove(tools)
    return session_timeline.runner()


def _batch_estimate(command):
    """(whole battery, recorded seconds, every proof recorded) for a proof batch command, else None."""
    always, direct = False, []
    for segment in _segments(shell_code(command)):
        words = _words(segment)
        args = _runner_args(words)
        if args is not None:
            parsed = _parse_runner_args(args)
            if parsed is None or parsed.tiers:
                continue
            if parsed.for_paths or parsed.proofs_for_paths:
                direct += _selected_proofs(parsed)
            else:
                always = True
        elif _wide_pytest(words):
            always = True
        else:
            direct += _proof_names(words)
    if not always and not direct:
        return None
    recorded = _recorded(_runner())
    return always, sum(float(recorded.get(name) or 0) for name in direct), all(recorded.get(n) for n in direct)


def _batch_advice(command, timeout_ms):
    """The advisory text when a woken caller's foreground command is a proof batch that can outlast its call."""
    try:
        estimate = _batch_estimate(command)
        if estimate is None:
            return None
        always, total, _known = estimate
        budget = int(timeout_ms or BASH_DEFAULT_MS) // 1000
        if not always and total <= budget:
            return None
        return BATCH_ADVICE % ("minutes (the whole battery)" if always else "%d s from its recorded proof times" % total,
                               budget)
    except Exception:  # an advisory never costs the call
        return None


def _timed_fit(command, timeout_ms):
    """True when the command is a proof batch whose every proof has a recorded time and the sum fits the timeout."""
    try:
        estimate = _batch_estimate(command)
    except Exception:
        return False
    return bool(estimate) and not estimate[0] and estimate[2] and estimate[1] <= int(timeout_ms) // 1000


# A redirect or `tee` target in a shell command; `2>&1` and `>&2` name a descriptor, not a file.
_WRITE_TARGET = re.compile(
    r"(?:\d?>>?|&>>?)\s*(?!&)(?P<redirect>\"[^\"]+\"|'[^']+'|[^\s;&|<>()]+)"
    r"|\btee\s+(?:-\w+\s+)*(?P<tee>\"[^\"]+\"|'[^']+'|[^\s;&|<>()]+)")
_LEADING_CD = re.compile(r"^\s*cd\s+(\"[^\"]+\"|'[^']+'|\S+)\s*&&")
_LOOP_CONDITION = re.compile(r"\b(?:until|while)\b([^\n;]*);\s*do\b")
# A wait loop whose one test is a grep on a log: `until <cond>; do sleep N; done`, `while ! <cond>; ...`, or
# `for i in $(seq ...); do <cond> && break; sleep N; done`.
_RUN_LOOP = re.compile(
    r"\b(?:until|while\s+!)\s+(?P<cond>[^\n;]*?)\s*;\s*do\s+sleep\s+\d+\s*;?\s*done\b"
    r"|\bfor\s+\w+\s+in\s+(?:\$\(seq(?:\s+\d+){1,3}\)|\{\d+\.\.\d+\})\s*;\s*do\s+(?P<forcond>[^\n;]*?)\s*&&\s*break\s*;"
    r"\s*sleep\s+\d+\s*;?\s*done\b")
# A loop that is the whole single-quoted body of `[timeout N] bash -c '...'`: the wrapper goes with it.
_WRAPPED = re.compile(r"(?:(?:/usr/bin/)?timeout\s+(?P<secs>\d+)\s+)?bash\s+-c\s+'(?P<body>[^']*)'")
_BENCH_END_WORDS = frozenset(("END", "ROSTER DONE", "HALT"))
_OUTPUT_PATH = re.compile(r"written to: (\S[^\n]*?\.output)")
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024


def _resolved(path, command, cwd):
    """One comparable absolute form of a file named in `command`, run from `cwd`; None for a path that is not a plain file
    name (a variable, a substitution, /dev/null)."""
    path = path.strip().strip("\"'").replace("\\", "/")
    if not path or "$" in path or "`" in path or path == "/dev/null":
        return None
    path = drive_path(path)
    cd = _LEADING_CD.match(command)
    base = drive_path(cd.group(1).strip("\"'").replace("\\", "/")) if cd else cwd
    return os.path.normcase(os.path.abspath(os.path.join(base or "", path)))


def _live_background_writes(payload):
    """{resolved file: (task id, description)} for every file a still-running `run_in_background` command of this
    session writes: its redirect and `tee` targets and its task output file. Read from the transcript, as
    kill_guard does: a launch is the tool_use row plus the tool_result row carrying `toolUseResult.backgroundTaskId`;
    a task ended once any `<task-id>` notification names it. A sidechain row (a subagent's) is not this session's."""
    transcript = str(payload.get("transcript_path") or "")
    try:
        with open(transcript, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            if size > MAX_TRANSCRIPT_BYTES:
                fh.seek(size - MAX_TRANSCRIPT_BYTES)
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except (OSError, ValueError):
        return {}
    launches, tasks, ended = {}, {}, set()
    for line in lines:
        if "task-notification" in line:
            ended.update(_background_tasks.ENDED_RE.findall(line))
        if "run_in_background" not in line and "backgroundTaskId" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("isSidechain"):
            continue
        for item in (row.get("message") or {}).get("content") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_use" and (item.get("input") or {}).get("run_in_background"):
                launches[item.get("id")] = (item["input"], row.get("cwd"))
            elif item.get("type") == "tool_result" and _background_tasks.launched_task_id(row):
                found = _OUTPUT_PATH.search(str(item.get("content")))
                tasks[_background_tasks.launched_task_id(row)] = (item.get("tool_use_id"), found.group(1) if found else None)
    cwd = str(payload.get("cwd") or "")
    writes = {}
    for task, (use_id, output) in tasks.items():
        if task in ended or use_id not in launches:
            continue
        given, launch_cwd = launches[use_id]
        command = str(given.get("command") or "")
        named = [m.group("redirect") or m.group("tee") for m in _WRITE_TARGET.finditer(command)]
        for path in [*(_resolved(n, command, launch_cwd or cwd) for n in named), _resolved(output or "", "", cwd)]:
            if path:
                writes.setdefault(path, (task, str(given.get("description") or command)[:60]))
    return writes


def _live_writer(payload, command):
    """(task id, description, file) of a live background task of this session that writes a file `command`'s loop
    condition reads, else None. Exact on the file: a path the condition does not name, or a task that has ended, never
    matches. Fails open to None."""
    try:
        condition = _LOOP_CONDITION.search(shell_code(command))
        if not condition:
            return None
        try:
            words = shlex.split(condition.group(1).replace("\\", "/"))
        except ValueError:
            words = condition.group(1).split()
        writes = _live_background_writes(payload)
        cwd = str(payload.get("cwd") or "")
        for word in words:
            found = writes.get(_resolved(word, command, cwd) or "")
            if found:
                return found[0], found[1], word
    except Exception:  # a guard never costs the call
        pass
    return None


WAKE_NOTE = (
    "[wait] Background task %s (%s) is still running and writes %s, so its completion already wakes you and "
    "this wait is a second wake. Act on that wake (`CLAUDE.interactive.md` §Waits and wakes \"act on its one completion wake\")."
)
BENCH_NOTE = (
    "[wait] Rewrote the hand-written loop on bench log %s to the bench's own `wait` subcommand (the rewritten call), "
    "which owns the check-in deadline (its `wait --help`)."
)
RUN_WAIT_NOTE = (
    "[wait] Rewrote the loop on %s to `run_wait.py`, which ends at the run's own terminal line and prints its verdict "
    "(exit 0), returns at its bound while the run goes on (exit 3), or reports a run that ended without one (exit 2)."
)


CLAUDE_DIR = os.path.join(_PROJECT_ROOT, ".claude")


def _tool(name):
    tools = os.path.join(CLAUDE_DIR, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    return __import__(name)


def _loop_wait(code):
    """(span, grep pattern parts, log, the caller's own bound or None) when `code` holds one wait loop whose only test
    is `grep -q <pattern> <log>`, outside any quoted body or as the whole body of a `[timeout N] bash -c` wrapper (the
    span then covers the wrapper), else None."""
    loops = list(_RUN_LOOP.finditer(code))
    if len(loops) != 1 or len(_LOOP_SLEEP.findall(code)) != 1:
        return None
    match = loops[0]
    span, cap = match.span(), None
    if any(m.start() < match.start() < m.end() for m in _QUOTED.finditer(code)):
        wrap = next((w for w in _WRAPPED.finditer(code) if w.start("body") <= match.start() < w.end("body")), None)
        if not wrap or wrap.group("body").strip() != match.group(0):
            return None
        span, cap = wrap.span(), int(wrap.group("secs")) if wrap.group("secs") else None
    words = shlex.split(match.group("cond") or match.group("forcond"))
    words = [w for i, w in enumerate(words)
             if not re.match(r"^\d*>", w) and not (i and re.fullmatch(r"\d*>", words[i - 1]))]
    flags = [w for w in words[1:] if w.startswith("-")]
    rest = [w for w in words[1:] if not w.startswith("-")]
    if words[:1] != ["grep"] or len(rest) != 2 or not flags or set("".join(flags)) - set("-qEsa") or "q" not in "".join(flags):
        return None
    pattern = rest[0]
    alternatives = pattern.split("|") if "E" in "".join(flags) else pattern.split("\\|")
    parts = [p.strip("^()$\\ ") for p in alternatives]
    target = rest[1].replace("\\", "/")
    for var in set(re.findall(r"\$\{?(\w+)\}?", target)):
        assigned = re.findall(r"(?:^|[;&\n]\s*)%s=(\"[^\"$`]+\"|'[^']+'|[^\s;&|$`\"']+)\s*(?=[;&\n])" % re.escape(var), code)
        if len(assigned) != 1:
            return None
        target = re.sub(r"\$\{?%s\}?(?!\w)" % re.escape(var), lambda _m: assigned[0].strip("\"'").replace("\\", "/"), target)
    if "$" in target or "`" in target:
        return None
    return span, parts, target, cap


def _grep_word(text):
    """A terminal word or grep pattern with regex punctuation and trailing `=` stripped, so a loop written on the
    client's `[exited with code N]` or `[killed]` line (escaped brackets or plain words) names a `run_wait.py` row."""
    return re.sub(r"[\^$.*+?()[\]{}|\\]", "", text).strip("= ")


def _runner_wait(command, bound_s, check_in=False):
    """(rewritten command, log, note) when `command` holds one wait loop on a runner log, with the loop replaced by
    the call that waits on it; else None. Terminal words of a `tools/run_wait.py` row select its call: a foreground
    call returns MARGIN_S inside its `bound_s` timeout, a background check-in at `bound_s`. The bench plugin's END
    words select the plugin's `wait_call`, which owns its deadline and takes none from the caller, so only a check-in
    (a woken orchestrator's background wait) uses it. An absent or unreadable plugin and any error fail open."""
    try:
        found = _loop_wait(shell_code(command))
        if not found:
            return None
        span, parts, target, cap = found
        run_wait = _tool("run_wait")
        words = [_grep_word(r.word) for r in run_wait.RUNNERS]
        tokens = [_grep_word(p) for p in parts]
        if tokens and all(token and any(token.startswith(word) for word in words) for token in tokens):
            tool = os.path.join(CLAUDE_DIR, "tools", "run_wait.py").replace("\\", "/")
            max_s = min(bound_s if check_in else bound_s - run_wait.MARGIN_S, cap or bound_s)
            call = "python3 %s --max %d %s" % (shlex.quote(tool), max(1, int(max_s)), shlex.quote(target))
            note = RUN_WAIT_NOTE % target
        elif check_in and set(parts) <= _BENCH_END_WORDS:
            bench = _tool("adaptation").plugin_entry(CLAUDE_DIR, "bench")
            got = bench.wait_call(target) if bench else None
            if not got:
                return None
            call, target = got
            note = BENCH_NOTE % target
        else:
            return None
        return command[:span[0]] + call + command[span[1]:], target, note
    except Exception:  # a guard never costs the call
        return None


def _runs_run_wait(command):
    return any(_invoked_script(_words(seg.strip())) == "run_wait.py" for seg in _segments(shell_code(command)))


def _deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))
    return 0


def _advise(text, updated=None):
    out = {"hookEventName": "PreToolUse"}
    if text:
        out["additionalContext"] = text
    if updated:
        out["updatedInput"] = updated
    if len(out) > 1:
        print(json.dumps({"hookSpecificOutput": out}))


def _first_in_window(payload, key):
    """True the first time `key` is asked since the session started or compacted: an advisory lands once per window."""
    return _hook_state.fire_once_since_compaction(payload.get("session_id") or "", "wait:" + key)


def _note_due(payload, key):
    """True when the note saying why the guard rewrote this call goes with it (`_hook_parts.rewrite_note_due`)."""
    return rewrite_note_due(payload, "wait:" + key)


def _check_in(payload, command, tool_input, note, bounded=False):
    """A woken orchestrator's backgrounded wait loop ends by ORCHESTRATOR_WAIT_MS, so its wake lands inside the prompt
    cache even when the job it waits on never ends; the wake is the check-in. The deadline is the command's own: a
    Bash loop runs under coreutils `timeout`, exit 124, because an interactive session's client enforces no `timeout`
    on a background call. A `claude -p` child's client does kill a background call at its
    `timeout`, but that caller is never woken and its loop is denied before this point,
    so the wrapper serves only the woken callers that do not enforce it. It stays: it gives the check-in its own exit
    status where the client gives none. A runner call's `timeout` is the router's (run_call_router.BACKGROUND_TIMEOUT_MS).
    PowerShell has no such wrapper and keeps its command."""
    seconds = ORCHESTRATOR_WAIT_MS // 1000
    if payload.get("tool_name") == "Bash" and not bounded and not _DEADLINE.match(command):
        tool_input = dict(tool_input, command="%s %d bash -c %s" % (TIMEOUT_BIN, seconds, shlex.quote(command)))
        note = ((note + ' ') if note else '') + (
            '[wait] Bounded the background wait at %d s by its own command, inside the one-hour prompt cache: exit 124 '
            'is the check-in: judge the awaited job from its progress, then act or re-arm '
            '(the rule: tools/watch_records.py CHECKIN_RULE).' % seconds)
    if note is None:
        return 0
    _count_poll(payload, command)
    _advise(note, tool_input)
    return 0


BLIND_REASON = (
    "[wait] DENIED: this backgrounded %s pipes its output into `%s`, which holds every line until the job exits and "
    "drops the rest (`CLAUDE.interactive.md` §Waits and wakes), and this shape is one the guard cannot edit for you. "
    "Re-issue it without `| %s`; after the wake, Read the task's output file for the part you need."
)
BLIND_NOTE = (
    "[wait] Dropped the trailing `| %s` from this background call: the task's output file keeps every line, so a "
    "bounded Read of it after the wake takes the part you need."
)


def _invoked_script(words):
    """The basename of the script `words` execute (`python <script>`, `pwsh [-File] <script>`, `./x.ps1`), else None.
    A command that only names a script (a git pathspec, a grep target) executes none."""
    if not words:
        return None
    program = words[0].strip("'\"").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if _PYTHON.match(words[0]) or program in ("pwsh", "pwsh.exe", "powershell", "powershell.exe"):
        rest = words[1:]
        while rest and rest[0].startswith("-") and rest[0].lower() != "-file":
            rest = rest[1:]
        if rest and rest[0].lower() == "-file":
            rest = rest[1:]
        target = rest[0] if rest else None
    else:
        target = words[0] if program.endswith(".ps1") else None
    return target.strip("'\"").replace("\\", "/").rsplit("/", 1)[-1] if target else None


def _producer(words):
    """A label when `words` run a job that streams progress for as long as it runs, else None."""
    args = _runner_args(words)
    if args is not None:
        return "harness_tests.py run" if (not args or "--close" in args or "--all" in args) else None
    if _wide_pytest(words):
        return "pytest run"
    script = _invoked_script(words)
    if not script:
        return None
    flags = {w.lower() for w in words if w.startswith("-")}
    if script.lower().endswith(".ps1") and "-watch" in flags:
        return "%s -Watch" % script
    if script == "sidecar_fanout.py" and not flags & {"--detach", "--status", "--dry-run", "--review-artifact", "--help"}:
        return "sidecar_fanout.py run"
    return None


_SHORT_READS = frozenset((
    "grep", "egrep", "fgrep", "rg", "cat", "sed", "awk", "cut", "sort", "uniq", "wc", "echo", "printf", "ls", "find", "tr",
    "tail", "head", "date", "pwd", "cd", "test", "[", "[[", "true", "stat", "basename", "dirname", "realpath", "xargs",
    "ps", "pgrep", "du", "nl", "column", "paste", "rev", "tac", "jq",
))


def _short_read(words):
    """True when `words` run a short read (grep, git status/log/diff, cat, sed...), never a script or a runner: its output
    ends with the call, so a later `tail` or `head` holds nothing back."""
    program = words[0].strip("'\"").replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if program == "git":
        from _git_options import code, form, leading
        rest = words[1:]
        _globals, i = leading(rest)
        if i >= len(rest):
            return False
        # a git call is short exactly where it writes nothing (the owner's form) and runs no shell code (the owner's code)
        made, ran = form(rest[i], rest[i + 1:]), code(rest)
        return not (made.kinds or made.files or made.extra or ran.bodies or ran.unheld)
    return program in _SHORT_READS and not _invoked_script(words)


def _without_substitutions(code):
    """`code` with each `$(...)` and backtick body removed: a pipe inside one feeds a captured string."""
    out, depth, i = [], 0, 0
    while i < len(code):
        if code.startswith("$(", i):
            depth, i = depth + 1, i + 2
            continue
        if depth and code[i] == "(":
            depth += 1
        elif depth and code[i] == ")":
            depth -= 1
        elif not depth:
            out.append(code[i])
        i += 1
    return re.sub(r"`[^`]*`", "", "".join(out))


def blind_pipe(command):
    """(producer, consumer) when a backgrounded pipeline's stdout reaches a later `tail` or `head` stage unredirected
    and unteed, else None. The task's output file already keeps every line for a later bounded Read, so the pipe only
    hides progress until exit and drops the lines past its count. `tail -f` follows a file and stays live. A pipe inside
    a `do ... done` body ends with each iteration, so it streams and passes."""
    from _shell_lex import SHELLS, Loop, Pipeline, nodes, parse
    parsed, text = parse(command), str(command)
    if parsed.tree is None:
        found = _first_blind_flat(parsed.segments, text)
    else:
        found = None
        looped = {id(each) for loop in nodes(parsed.tree) if isinstance(loop, Loop) for each in nodes(loop)}
        for node in nodes(parsed.tree):
            if isinstance(node, Pipeline) and id(node) not in looped:
                found = _first_blind([_stage(parsed, stage, text) for stage in node.commands])
                if found:
                    break
    for segment in parsed.segments if not found else ():
        for heredoc in segment.heredocs:
            if heredoc.reader in SHELLS and heredoc.body:
                found = found or blind_pipe(heredoc.body)
    return found


def _first_blind(stages):
    """(producer, consumer) for the first producer stage a later `tail` or `head` reads with no `tee` between."""
    for i, (words, producer) in enumerate(stages[:-1]):
        if words and words[0] == "tee":
            break
        if not producer:
            continue
        for later, _ in stages[i + 1:]:
            if later and later[0] == "tee":
                break
            if later and later[0] in ("tail", "head") and not {"-f", "-F", "--follow"} & set(later[1:]):
                return producer, later[0]
    return None


def _first_blind_flat(segments, text):
    """`_first_blind` over a command the parser cannot structure: each run of lexed segments joined by `|`, outside
    a `do ... done` body."""
    depth, run = 0, []
    for segment in segments:
        head = segment.words[0].value if segment.words else ""
        depth += head == "do"
        if head == "done":
            depth = max(0, depth - 1)
        if not depth:
            run.append(_segment_stage(segment, 1 if head in _RESERVED else 0, text))
        if segment.op not in ("|", "|&"):
            found = _first_blind(run)
            if found:
                return found
            run = []
    return None


_RESERVED = frozenset(("do", "then", "else", "elif", "{", "!", "time"))


def _segment_stage(segment, at, text):
    """(words, producer label or None) of one simple command: none when its stdout goes elsewhere (`> f`, `&> f`,
    `>&2`), since it then feeds the next stage nothing."""
    words = _normalized([w.value for w in segment.words[at:]])
    if any(_stdout_leaves(r, text) for r in segment.redirects):
        return words, None
    return words, _producer(words) or (words[0] if words and not _short_read(words) else None)


def _stage(parsed, stage, text):
    """`_segment_stage` of one pipeline stage. A group's label is its first command that feeds the pipe and runs long,
    and a group whose own stdout goes elsewhere has none."""
    from _shell_lex import Simple, simples
    if isinstance(stage, Simple):
        return _segment_stage(stage.segment, stage.at, text)
    inner = list(simples(stage))
    closing = [r for s in parsed.segments if inner and parsed.closers.get(s.start) == inner[0].segment.start
               for r in s.redirects]
    if not inner or any(_stdout_leaves(r, text) for r in closing):
        return [], None
    return [], next((label for _, label in (_segment_stage(each.segment, each.at, text) for each in inner) if label),
                    None)


def _stdout_leaves(redirect, text):
    """True when `redirect` sends the command's stdout somewhere other than the pipe."""
    if redirect.op in ("&>", "&>>"):
        return True
    if redirect.op not in (">", ">>", ">|", ">&"):
        return False
    fd = text[redirect.start:redirect.end].split(">", 1)[0]
    return fd in ("", "1")


def blind_rewrite(command):
    """`command` with its trailing blind `| tail`/`| head` stage removed, while that stage ends the command's last
    pipeline, else None (the caller denies). A heredoc, a substitution, a quoted group, a redirection on the removed
    stage, or a second operator after it leaves the command alone: the removal would change what runs or where the
    result goes."""
    code = str(command or "").strip()
    while True:
        if shell_code(code) != code or _without_substitutions(code) != code:
            return None
        bare = _QUOTED_SPAN.sub(lambda m: " " * len(m.group(0)), code)
        if re.search(r"[`()]", bare):
            return None
        seps = list(re.finditer(r"\|\||&&|[;\n]|(?<![>&])&(?![&>])", bare))
        start = seps[-1].end() if seps else 0
        pipes = [m for m in re.finditer(r"(?<![|>])\|(?!\|)", bare) if m.start() >= start]
        if not pipes:
            return None
        cut = pipes[-1]
        words = _words(code[cut.end():].strip())
        if not words or words[0] not in ("tail", "head") or {"-f", "-F", "--follow"} & set(words[1:]):
            return None
        if ">" in re.sub(r"\d?>&\d", "", bare[cut.end():]):
            return None
        before = code[:cut.start()].rstrip()
        if not before.strip():
            return None
        if not blind_pipe(before):
            return before
        code = before


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    tool_input = payload.get("tool_input") or {}
    if payload.get("tool_name") == "Monitor":
        try:
            asked = int(tool_input.get("timeout_ms") or 0)
        except (TypeError, ValueError):
            return 0
        if asked > MONITOR_CAP_MS:
            return _deny(MONITOR_REASON % (asked, MONITOR_CAP_MS, MONITOR_CAP_MS // 60000, _watch_records().ARM_COMMAND,
                                           ORCHESTRATOR_WAIT_MS // 60000, MONITOR_CAP_MS))
        return 0
    if payload.get("tool_name") not in ("Bash", "PowerShell"):
        return 0
    command = str(tool_input.get("command") or "")
    unwoken = never_woken(payload)
    code = shell_code(command)
    bare = _unquoted(code)
    detached = _LOOP_DETACHED.search(bare) if payload.get("tool_name") == "Bash" else None
    if detached and _LOOP_SLEEP.search(bare) and not _WAITS_LATER.search(bare, detached.end()):
        return _deny(DETACHED_LOOP_REASON % (" and " + _wait_recipe() if unwoken else _DETACHED_LOOP_WOKEN))
    if unwoken and tool_input.get("run_in_background") and _LOOP_SLEEP.search(code):
        return _deny(BACKGROUND_LOOP_REASON % _wait_recipe())
    if tool_input.get("run_in_background"):
        blind = blind_pipe(command)
        note, dropped = None, False
        if blind:
            rewritten = blind_rewrite(command)
            if rewritten is None:
                return _deny(BLIND_REASON % (blind[0], blind[1], blind[1]))
            command = rewritten
            tool_input = dict(tool_input, command=command)
            dropped = True
            note = BLIND_NOTE % blind[1] if _note_due(payload, "blind") else None
        if not (unwoken or _caller(payload)) and runs_watch_records(command) and _watch_records().session_armed(payload.get("session_id")):
            return _deny(COVERED_REASON)
        if unwoken:
            agent = str(payload.get("agent_id") or "")
            if payload.get("tool_name") == "Bash":
                wake = NO_WAKE_ADVICE if _first_in_window(payload, "nowake:" + agent) else NO_WAKE_SHORT
            else:
                wake = NO_WAKE_OTHER % _wait_recipe() if _first_in_window(payload, "nowake-other:" + agent) else None
            _advise(" ".join(n for n in (note, wake) if n), tool_input if dropped else None)
        elif _LOOP_SLEEP.search(shell_code(command)):
            found = _runner_wait(command, ORCHESTRATOR_WAIT_MS // 1000, check_in=True)
            if found:
                _check_in(payload, found[0], dict(tool_input, command=found[0]),
                          " ".join(n for n in (note, found[2]) if n), bounded=True)
            else:
                _check_in(payload, command, tool_input, note if note or not dropped else "")
        elif dropped:
            _advise(note, tool_input)
        return 0
    if not (unwoken or _caller(payload)) and runs_watch_records(command):
        return _deny(WATCH_REASON % (_watch_records().ARM_COMMAND, _watch_records().ARM_CALL))
    advice = None if unwoken else _batch_advice(command, tool_input.get("timeout"))
    clamp = wait_clamp_ms()
    if _LOOP_SLEEP.search(shell_code(command)):
        try:
            budget = int(tool_input.get("timeout") or BASH_DEFAULT_MS)
        except (TypeError, ValueError):
            budget = BASH_DEFAULT_MS
        updated, note = None, None
        woken_main = not (_caller(payload) or unwoken)
        if woken_main and budget > SUBAGENT_WAIT_MS:
            writer = _live_writer(payload, command)
            notes = ['[wait] Backgrounded the long foreground wait; act on its one wake (`CLAUDE.interactive.md` §Waits and wakes).']
            if writer:
                notes.insert(0, WAKE_NOTE % writer)
            found = _runner_wait(command, ORCHESTRATOR_WAIT_MS // 1000, check_in=True)
            if found:
                command = found[0]
                notes.append(found[2])
            return _check_in(payload, command, dict(tool_input, command=command, run_in_background=True),
                             ' '.join(notes), bounded=bool(found))
        bound = budget if woken_main else clamp
        found = _runner_wait(command, bound // 1000)
        if found:
            updated = dict(tool_input, command=found[0], timeout=bound)
            note = found[2] if _note_due(payload, "runwait") else None
        elif not woken_main and budget > clamp:
            updated = dict(tool_input, timeout=clamp)
            note = '[wait] Clamped the foreground wait timeout from %d to %d ms.' % (budget, clamp)
        if updated:
            _count_poll(payload, updated["command"] if found else command)
            _advise(note, updated)
            return 0
    elif not (_caller(payload) or unwoken):
        try:
            budget = int(tool_input.get("timeout") or BASH_DEFAULT_MS)
        except (TypeError, ValueError):
            budget = BASH_DEFAULT_MS
        if budget > BASH_DEFAULT_MS and not _timed_fit(command, budget):
            _advise(RAISED_NOTE % budget if _note_due(payload, "raised") else None,
                    dict(tool_input, timeout=BASH_DEFAULT_MS))
            return 0
    else:
        try:
            budget = int(tool_input.get("timeout") or BASH_DEFAULT_MS)
        except (TypeError, ValueError):
            budget = BASH_DEFAULT_MS
        if budget < clamp and _runs_run_wait(command):
            _count_poll(payload, command)
            _advise(RUN_WAIT_RAISED % (budget, clamp) if _note_due(payload, "runwait-raised") else None,
                    dict(tool_input, timeout=clamp))
            return 0
        if budget > clamp:
            bash_tool = payload.get("tool_name") == "Bash"
            updated = dict(tool_input, timeout=clamp)
            _count_poll(payload, command)
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': updated,
                  'additionalContext': CLAMP_NOTE % (budget, clamp) + (CLAMP_WAIT if bash_tool and _first_in_window(
                      payload, "clamp-recipe:" + str(payload.get("agent_id") or "")) else "")}}))
            return 0
    count = _count_poll(payload, command)
    if count >= POLL_LIMIT:
        return _deny((POLL_REASON_AGENT % (count, _ordinal(count), _wait_recipe())) if unwoken
                     else POLL_REASON_MAIN % (count, _ordinal(count)))
    detached = payload.get("tool_name") == "Bash" and _DETACHED_LINE.search(shell_code(command))
    notes = [note for note in (advice, DETACHED_ADVICE if detached else None) if note]
    if notes:
        _advise(" ".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
