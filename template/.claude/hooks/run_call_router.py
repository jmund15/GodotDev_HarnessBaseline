#!/usr/bin/env python3
"""Rewrite a test, build or gate run before pre_bash_dispatch's guards judge it.

The rewrite reaches the call as pre_bash_dispatch's updatedInput, with an additionalContext line naming the route:
- A linked worktree's run_test_suite, verify, regression_gate or run_integration_batched invocation runs main's copy
  of the script with `-Repo <worktree>`: current locks, slots, reaping and verdict logic, the target's data. The
  exception is a branch that changed the gate machinery: the set `_gate_code.dependencies` derives at route time —
  the routed entrypoints, every code file their own `Join-Path` lines and `*.pin.ps1` folder filters load, a
  `.claude/tools/` file's checkout-local imports transitively, the static guards `StaticGuards.ps1` runs from its
  table and the owner module itself, all read from main, plus the guards the worktree's own `gate_guards` table
  names. When one of those files
  differs from its merge-base with `origin/main` (else `main`, else `origin/HEAD`), or is uncommitted or untracked,
  the worktree runs its own copy of the script with the same `-Repo`, because that copy is the code under test. A
  `regression_gate` call routed that way also gets `-NoReuse`: the ledger's tree digest excludes `.claude/`, so a
  PASS recorded by other gate code cannot prove this one, and the run exists to prove changed gate code. Any other
  file under `.claude/scripts/` (a sidecar launcher, a probe) is not gate code and keeps main's copy. The set is
  read, never held as a list here, so the pure hook names no layer's script and the set cannot rot, and the gate's
  execution identity hashes the same set from that one owner. A read that cannot answer — the git read, one of the
  loaded files, or the worktree's `gate_guards` table — reads as unknown, which keeps main's copy.
- The rewrite and its notice come from one route outcome: the copy that runs, the `-Repo` the call carries (the
  caller's own path when it passed one, else the worktree), and the branch's gate-code state, changed, unchanged or
  unknown. The notice states those three facts, so a reader of the call knows whose code and data it proved; it
  repeats only for a route whose facts differ.
- Where a delegate's run goes. A delegate is what `_prompt_provenance.in_delegate` says: a subagent (payload agent_id),
  a launcher child (CLAUDE_CODE_SIDECAR) or a `claude -p` child (CLAUDE_CODE_ENTRYPOINT=sdk-cli). A run is one of
  those scripts, engine_run or `dotnet build|test`; one with a quick read-only flag, such as -SelfTest, is left alone.
  - A suite or build run in the foreground stays there with the caller's wait clamp
    (`foreground_wait_guard.wait_clamp_ms`) as its timeout and, in a Bash call, the guard's EXIT line: waiting is the
    delegate's next step, so its verdict returns in that call instead of a launch turn plus wait turns. A run still
    going at the clamp is moved to the background by the client, and run_wait.py waits on its log or output file.
  - A LONG_RUNS run (scope, batched, gate) and any run the caller backgrounded run in the background. The client of a
    `claude -p` child stops a command it moved to the background 10 minutes after the move, and a LONG_RUNS run can
    outlast that: a scope run's hold reached 977 s over one drive, past the 600 s a moved command lives.
  - Any caller's regression_gate run without -Detach runs in the background.
- A run it routes to the background carries the Bash tool's ceiling as its `timeout`, whatever the caller sent. A
  `claude -p` child's client kills a background call at that `timeout`; the runner bounds its own life
  (`Get-SuiteRunBounds` in scripts/GodotProcess.ps1: lane wait plus attempts, at least 50 minutes), so the call's
  limit is only a backstop above it and the bound has one owner. An interactive session's client enforces no such
  limit; the raise costs it nothing.
Mentions are not actions: quoted text, comments and heredoc bodies that name a script are left alone. Commands are
read through the floor's one lexer (`_shell_lex`) and command walk (`_shell_walk`), so `timeout 60 pwsh ...`,
`env X=1 ...`, `env -C <dir> ...`, `NAME=value ...` and a `cd` before the call are the same action they are to every
other guard, and a PowerShell call recognises `-File`, the implicit file operand (`pwsh <script>.ps1`), `-Command`
and `-WorkingDirectory`. The script bodies it reads are a `-Command` body; a `bash -c`, `sh -c`, `eval` or
`-EncodedCommand` body is left unrouted, as is a relative script path a wrapper's cwd value leaves non-literal.
"""
import os
import re
from collections import namedtuple
from pathlib import Path

import _checkout_root
import _git_run
import _shell_lex
import _shell_walk
import foreground_wait_guard
from _gate_code import dependencies as _gate_dependencies
from _hook_state import fire_once_since_compaction
from _prompt_provenance import in_delegate

MAIN = Path(__file__).resolve().parents[2]
BACKGROUND_TIMEOUT_MS = 7200000  # the Bash tool's ceiling for a background call (the number watch_records.ARM_CALL tells callers)
ENTRYPOINTS = frozenset(('run_test_suite', 'verify', 'regression_gate', 'run_integration_batched'))
RUNNERS = ENTRYPOINTS | {'engine_run'}
LONG_RUNS = frozenset(('verify', 'run_integration_batched', 'regression_gate'))
SCRIPTS = '.claude/scripts/'  # the directory a routed entrypoint's script path lives in
# The gate's code set (the files whose change means a branch's own gate copy must run) is `_gate_code.dependencies`'s:
# one owner, shared with the gate's execution identity, so no list of another layer's files lives in this pure hook.
CODE_CHANGED, CODE_UNCHANGED, CODE_UNKNOWN = 'changed', 'unchanged', 'unknown'
QUICK_FLAGS = ('selftest', 'watch', 'dryrun', 'reapreport', 'bootstrapfromtrx')
READ_TIMEOUT_S = 5  # a route read slower than this answers unknown, which keeps main's copy
MAX_BODY_DEPTH = 8  # the lexer's own body depth
# PowerShell CLI options after `pwsh` that consume the next word, and the ones that open a body the router does not read.
_PWSH_VALUE_OPTIONS = ('executionpolicy', 'windowstyle', 'workingdirectory', 'configurationname', 'custompipename',
                       'inputformat', 'outputformat', 'settingsfile', 'version', 'psconsolefile', 'configurationfile')
_PWSH_BODY_OPTIONS = ('command', 'encodedcommand')

_MAIN_ROOT = None
Route = namedtuple('Route', 'copy repo state caller_repo')


def _quote(value, original=''):
    q = original[0] if original[:1] in ("'", '"') else ('"' if re.search(r'\s', value) else '')
    return q + value + q


def _main_root():
    """The checkout holding this repository's `.git` directory: MAIN itself, unless the hook runs from a worktree."""
    global _MAIN_ROOT
    if _MAIN_ROOT is None:
        _MAIN_ROOT = MAIN
        if (MAIN / '.git').is_file():
            _MAIN_ROOT = Path(_checkout_root.main_checkout_root(str(MAIN)))
    return _MAIN_ROOT


def _linked_target(script):
    """The worktree root `script` lies in when it is a linked worktree of this repository, else None."""
    root = Path(script).parent.parent.parent
    dotgit = root / '.git'
    if not dotgit.is_file():
        return None
    try:
        text = dotgit.read_text(encoding='utf-8').strip()
    except OSError:
        return None
    if not text.startswith('gitdir: '):
        return None
    gitdir = Path(os.path.abspath(os.path.join(root, text[8:])))
    expected = _main_root() / '.git' / 'worktrees'
    if os.path.normcase(str(gitdir.parent)) != os.path.normcase(str(expected)):
        return None
    return root.as_posix()


def _changed_scripts(target):
    """The branch checked out at `target` against its gate code: `CODE_CHANGED` for an uncommitted or untracked file
    among the dependencies `_gate_dependencies` derives from main with the branch's own `gate_guards` table, or a
    committed one since its merge-base with `origin/main` (else `main`, else `origin/HEAD`); `CODE_UNCHANGED` when
    every read answers and names none; `CODE_UNKNOWN` when a read cannot answer, which keeps main's copy."""
    dependencies = _gate_dependencies(_main_root(), target)
    if dependencies is None:
        return CODE_UNKNOWN
    paths = tuple(sorted(dependencies))
    status = _git_run.soft_text(['status', '--porcelain', '--untracked-files=all', '--', *paths],
                                cwd=target, timeout=READ_TIMEOUT_S, optional_locks=False)
    if status is None:
        return CODE_UNKNOWN
    if status.strip():
        return CODE_CHANGED
    for ref in ('origin/main', 'main', 'origin/HEAD'):
        committed = _git_run.soft_text(['diff', '--name-only', ref + '...HEAD', '--', *paths],
                                       cwd=target, timeout=READ_TIMEOUT_S, optional_locks=False)
        if committed is not None:
            return CODE_CHANGED if committed.strip() else CODE_UNCHANGED
    return CODE_UNKNOWN


def _repo_operand(values):
    """The `-Repo` operand the caller spelled, `-Repo:X` included, or None when the call carries none."""
    for at, value in enumerate(values):
        if _shell_lex.ps_param(value, 'repo'):
            if ':' in value:
                return value.split(':', 1)[1]
            return values[at + 1] if at + 1 < len(values) else None
    return None


def _route_outcome(target, name, values):
    """One outcome for one worktree entrypoint, driving both the rewrite and the notice: the script copy the run uses,
    the `-Repo` it carries (the caller's own path, else the worktree), the branch's gate-code state, and the caller's
    own repo when it passed one. The branch copy is the script word already in the call; main's copy is its path."""
    state = _changed_scripts(target)
    caller_repo = _repo_operand(values)
    copy = (_shell_walk.resolve_cd(target, SCRIPTS + name + '.ps1') if state == CODE_CHANGED
            else (_main_root() / '.claude' / 'scripts' / (name + '.ps1')).as_posix())
    return Route(copy.replace('\\', '/'), caller_repo if caller_repo is not None else target, state, caller_repo)


def _route_notice(route):
    """The one line a reader of a routed call gets: which copy ran, the `-Repo` it proved, and the code state."""
    if route.state == CODE_CHANGED:
        fact = "the branch's own copy, code state changed (a gate script differs)"
    elif route.state == CODE_UNKNOWN:
        fact = "main's copy, code state unknown (the git read did not answer)"
    else:
        fact = "main's copy, code state unchanged (the branch changed no gate script)"
    return "[run] Ran %s with -Repo %s: %s." % (_quote(route.copy), _quote(route.repo), fact)


_PLACES = (None, 'foreground', 'background')


def _place(a, b):
    """The stronger of two placements: a background run in a call takes the whole call to the background."""
    return max(a, b, key=_PLACES.index)


def _placement(name, rest, delegate):
    """Where a runner invocation with the arguments `rest` goes for this caller, or None to leave it as sent."""
    if any(_shell_lex.ps_param(word, flag) for word in rest for flag in QUICK_FLAGS):
        return None
    if (name == 'regression_gate' and not any(_shell_lex.ps_param(word, 'detach') for word in rest)) \
            or (delegate and name in LONG_RUNS):
        return 'background'
    return 'foreground' if delegate else None


def _option_word(words, start, name):
    """(the operand word of PowerShell parameter `name` at or after `start`, the words after it), else (None, []).
    `-Name value` and `-Name:value` are both the parameter's operand; the inline form cuts the word so its span
    bounds just the value."""
    for at in range(start, len(words)):
        word = words[at]
        if not _shell_lex.ps_param(word.value, name):
            continue
        inline = word.value.split(':', 1)[1] if ':' in word.value[1:] else None
        if inline is not None:
            cut = word.raw.find(inline)
            if not inline or cut < 0:
                return None, []
            cut += word.start
            return word._replace(value=inline, text=inline, raw=inline, start=cut,
                                 end=cut + len(inline)), words[at + 1:]
        return (words[at + 1], words[at + 2:]) if at + 1 < len(words) else (None, [])
    return None, []


def _implicit_file(words, start):
    """(the word PowerShell runs as its implicit `-File`, the words after it) for `pwsh <script>.ps1`, else (None, []).
    The first word no option consumes is the script; a body option ends the search, so a `-Command` body's mention is
    never mistaken for one."""
    at = start
    while at < len(words) - 1:
        value = words[at].value
        if not value.startswith('-'):
            return words[at], words[at + 1:]
        if any(_shell_lex.ps_param(value, name) for name in _PWSH_BODY_OPTIONS):
            return None, []
        takes_value = ':' not in value and any(_shell_lex.ps_param(value, name) for name in _PWSH_VALUE_OPTIONS)
        at += 2 if takes_value else 1
    return None, []


def _literal_dir(here, operand):
    """`here` after `operand`, a wrapper's working-directory value, or None when it is not one literal path."""
    if not operand or '$' in operand or '`' in operand:
        return None
    return _shell_walk.resolve_cd(here, os.path.expanduser(operand))


def _child_cwd(words, index, here):
    """The directory the program at `index` runs in: `here` moved by `env -C`/`--chdir` before it or PowerShell's
    `-WorkingDirectory` after it. None when a move is not one literal path, so a relative script cannot be placed."""
    if here is None:
        return None
    directory = here
    for at in range(index):
        if _shell_lex.base(words[at].value) != 'env':
            continue
        for option_at in range(at + 1, index):
            value = words[option_at].value
            operand = None
            if value in ('-C', '--chdir') and option_at + 1 < index:
                operand = words[option_at + 1].value
            elif value.startswith('--chdir='):
                operand = value.split('=', 1)[1]
            if operand is not None:
                directory = _literal_dir(directory, operand)
                if directory is None:
                    return None
    if _shell_lex.base(words[index].value) in _shell_lex.POWERSHELLS:
        for at in range(index + 1, len(words) - 1):
            option = words[at].value
            if option.startswith('-') and ':' not in option and _shell_lex.ps_param(option, 'workingdirectory'):
                directory = _literal_dir(directory, words[at + 1].value)
                if directory is None:
                    return None
    return directory


def _route_runner(word, rest, delegate, session, here, edits, contexts):
    """Route the script invocation whose path word is `word`, whose arguments are `rest` and whose directory is
    `here`; returns its placement."""
    path = word.text.replace('\\', '/')
    if not path.lower().endswith('.ps1') or ('/' + SCRIPTS) not in '/' + path.lower():
        return None
    name = Path(path).stem.lower()
    if name not in RUNNERS:
        return None
    values = [w.value for w in rest]
    place = _placement(name, values, delegate)
    if name not in ENTRYPOINTS:
        return place
    if not os.path.isabs(path) and here is None:
        return place  # a relative path the walk cannot place: leave the call as written
    target = _linked_target(_shell_walk.resolve_cd(here or '', path))
    if target is None:
        return place
    route = _route_outcome(target, name, values)
    if route.state == CODE_CHANGED:
        args = '' if route.caller_repo is not None else ' -Repo ' + _quote(target)
        if name == 'regression_gate' and not any(_shell_lex.ps_param(value, 'noreuse') for value in values):
            args += ' -NoReuse'
        if args:
            edits.append((word.end, word.end, args))
    else:
        edits.append((word.start, word.end, _quote(route.copy, word.raw)
                      + ('' if route.caller_repo is not None else ' -Repo ' + _quote(target))))
    if fire_once_since_compaction(session, 'run_call_router:redirect:%s|%s|%s' % (route.copy, route.repo, route.state)):
        contexts.append(_route_notice(route))
    return place


def _route_segment(segment, delegate, session, pwd_at, edits, contexts, depth):
    """Route the one action `segment` runs; None, 'foreground' or 'background'."""
    words = segment.words
    values = [word.value for word in words]
    index = _shell_lex.command_index(values)
    if index >= len(words):
        return None
    head = _shell_lex.base(values[index])
    here = pwd_at(segment.start)
    if head in _shell_lex.POWERSHELLS:
        child = _child_cwd(words, index, here)
        script, rest = _option_word(words, index + 1, 'file')
        if script is not None:
            return _route_runner(script, rest, delegate, session, child, edits, contexts)
        body, rest = _option_word(words, index + 1, 'command')
        if body is not None:
            if depth >= MAX_BODY_DEPTH:
                return None
            inner, inner_contexts, place = _scan_text(body.value, 'pwsh', child or str(MAIN), delegate,
                                                      session, depth + 1)
            if inner != body.value:
                edits.append((body.start, body.end, _quote(inner, body.raw)))
            contexts.extend(inner_contexts)
            return place
        script, rest = _implicit_file(words, index + 1)
        return _route_runner(script, rest, delegate, session, child, edits, contexts) if script is not None else None
    if head == 'dotnet':
        built = index + 1 < len(values) and values[index + 1].lower() in ('build', 'test')
        return 'foreground' if delegate and built else None
    if values[index] == '.' and index + 1 < len(words):  # a dot-source runs the script that follows
        return _route_runner(words[index + 1], words[index + 2:], delegate, session,
                             _child_cwd(words, index + 1, here), edits, contexts)
    # The program word itself: a call operator's `& <script>`, a direct `pwsh`-less `.ps1` invocation, or a
    # program that is no runner at all, which `_route_runner` answers None to.
    return _route_runner(words[index], words[index + 1:], delegate, session,
                         _child_cwd(words, index, here), edits, contexts)


def _scan_text(command, kind, cwd, delegate, session, depth=0):
    """(the command with each worktree run pointed at its copy, context lines, the text's placement)."""
    text = _shell_lex.PowerShellText(command) if kind == 'pwsh' else command
    edits, contexts, place, values = [], [], None, []

    def pwd_at(offset):
        """The directory the shell certainly holds at `offset`; the walk is built on first use only."""
        if not values:
            values.append(_shell_walk.literal_values(text, cwd=cwd, inherit_environment=False))
        return values[-1].at(offset).get('PWD')

    for segment in _shell_lex.lex(text):
        place = _place(place, _route_segment(segment, delegate, session, pwd_at, edits, contexts, depth))
    for start, end, replacement in sorted(edits, reverse=True):
        command = command[:start] + replacement + command[end:]
    return command, contexts, place


def _scan(payload, delegate):
    """(the command with each worktree run pointed at its copy, context lines, the call's placement)."""
    original = payload.get('tool_input') or {}
    return _scan_text(str(original.get('command') or ''), 'pwsh' if payload.get('tool_name') == 'PowerShell' else 'sh',
                      str(payload.get('cwd') or MAIN), delegate, payload.get('session_id') or '')


WAIT_CALL = '`python3 .claude/tools/run_wait.py <the log it writes, or the output file the client names>`'


def _background_advice(payload):
    if foreground_wait_guard.never_woken(payload):
        return '[run] Started in the background; wait on it with %s calls.' % WAIT_CALL
    return '[run] Its exit wakes you. See `CLAUDE.interactive.md` §Waits and wakes.'


def _foreground_advice(clamp_ms):
    return ('[run] Runs in the foreground for up to %d ms, so its verdict returns in this call. If it runs longer, the '
            'client moves it to the background; then wait on it with %s.' % (clamp_ms, WAIT_CALL))


def route(payload):
    """Return (updatedInput or {}, additionalContext lines) for one Bash or PowerShell PreToolUse payload."""
    if payload.get('tool_name') not in ('Bash', 'PowerShell'):
        return {}, []
    tool_input = payload.get('tool_input')
    if not isinstance(tool_input, dict):
        return {}, []
    original = dict(tool_input)
    delegate = in_delegate(payload, os.environ)
    command, contexts, place = _scan(payload, delegate)
    updated = dict(original, command=command)
    session = payload.get('session_id') or ''
    if place == 'background' or (place == 'foreground' and original.get('run_in_background')):
        updated.update(run_in_background=True, timeout=BACKGROUND_TIMEOUT_MS)
        if (delegate and not original.get('run_in_background')
                and fire_once_since_compaction(session, 'run_call_router:background')):
            contexts.append(_background_advice(payload))
    elif place == 'foreground':
        clamp = foreground_wait_guard.wait_clamp_ms()
        updated['timeout'] = clamp
        if payload.get('tool_name') == 'Bash':
            updated['command'] = command.rstrip() + '\n' + foreground_wait_guard.EXIT_LINE
        if fire_once_since_compaction(session, 'run_call_router:foreground'):
            contexts.append(_foreground_advice(clamp))
    return (updated if updated != original else {}), contexts
