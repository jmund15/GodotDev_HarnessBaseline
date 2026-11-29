#!/usr/bin/env python3
"""Proof that this session created a live linked worktree, read from its transcript (`session_created_worktree`).

`dangerous_shell_guard` reads it for the git discards a session may make in its own worktree (`reset --hard` of a
clean one, a checkout or restore of an edit); a call inside a shell launcher body borrows none. The proof is the
worktree's full top-level path in an add whose execution and success follow from the call's literal control flow and
its result, with the current `.git` file's timestamp inside that call. Missing evidence fails closed.

A recursive delete reads it too: a worktree this session created lets its ignored files and stored edits go
(`_delete_rule.is_retired_worktree(own=True)`).
"""
from __future__ import annotations

import os
import re
from collections import namedtuple
from pathlib import Path

import _git_commit
import _git_run
from _delete_rule import project_data
from _shell_lex import (lex, parse, Simple, CommandList, AndOr, Pipeline, Group, If, Loop, simples)
from _git_commit import git_invocation
from _shell_walk import resolve_cd, literal_values, _head
from _transcript_calls import Call, Result, session_events

_UNSAFE_PATH_CHARS = re.compile(r"[*?\[\]{}$~%]")
_EXPANSION_REF = re.compile(r'\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)')
# A value carrying a quote or backslash would reach the recognizers through different quoting than the shell
# applied to it, so it stays written and the `$` it leaves behind fails closed.
_SUBSTITUTABLE = re.compile(r"^[^'\"\\]*$")


def _git(args: list[str], cwd: Path) -> str | None:
    """stdout of a read-only `git <args>` in `cwd`, or None (fail closed); one answer per floor decision."""
    env = {"GIT_CEILING_DIRECTORIES": str(cwd.parent)}
    return _git_commit.cached(("own", tuple(args), os.path.normcase(str(cwd))),
                              lambda: _git_run.soft_text(args, cwd=str(cwd), env=env, optional_locks=False,
                                                         timeout=10))


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


def _substituted(segment: str, assignments: dict) -> str:
    """`segment` with each `$NAME` / `${NAME}` the shell expands from `assignments` replaced by its value.

    A `$` the shell keeps literal stays as written, so the recognizers fail closed on it: one inside single quotes
    (the shell creates a directory named `$NAME`), one escaped by a backslash, and one whose name is unassigned."""
    out, pos, single = [], 0, False
    while pos < len(segment):
        char = segment[pos]
        if char == '\\' and not single:
            out.append(segment[pos:pos + 2])
            pos += 2
            continue
        if char == "'":
            single = not single
        elif char == '$' and not single:
            ref = _EXPANSION_REF.match(segment, pos)
            name = ref and (ref[1] or ref[2])
            if name in assignments:
                out.append(assignments[name])
                pos = ref.end()
                continue
        out.append(char)
        pos += 1
    return ''.join(out)


def _literalized(command: str, cwd: str) -> str:
    """`command` with each variable the call itself assigned to a literal and still certainly holds at that point
    replaced by that value, so the literal recognizers read the path the shell would create from it.

    `literal_values` also carries the checking process's environment, which is no fact about a call that ran
    in another shell, so it is asked for the call's own assignments only. The engine already withholds a value a
    subshell, a skipped `&&`/`||` alternative or a control body never hands the parent. Everything else is left as
    written: a name assigned twice or mutated, used before its assignment, or holding anything but a literal
    leaves its `$` in the text, where every recognizer below already refuses it."""
    if '$' not in command:
        return command
    values = literal_values(command, cwd, inherit_environment=False)
    out, cursor = [], 0
    for segment in lex(command):
        raw = command[segment.start:segment.end]
        gap = command[cursor:segment.start]
        assignments = {name: value for name, value in values.at(segment.start).items()
                       if isinstance(value, str) and _SUBSTITUTABLE.match(value)}
        out.append(gap + (_substituted(raw, assignments) if assignments else raw))
        cursor = segment.end
    out.append(command[cursor:])
    return ''.join(out)


# A filter after an add that keeps every line's start, so a `fatal:` or `error:` line stays visible: a cut from
# column 1 keeps at least the six columns either marker needs.
_VISIBLE_FILTER = re.compile(r'\s*(?:tail(?:\s+-n\s*\d+|\s+-\d+)?|cut\s+-c\s*1?-(?:[6-9]|[1-9]\d+))\s*')
_FAILURE_LINE = re.compile(r'(?m)^\s*(?:fatal|error):')
# The notice's tail wording changes between client versions; its id and output path do not, and the path is
# re-checked against the completion notification's own `output-file`.
_BACKGROUND_NOTICE = re.compile(r'Command running in background with ID: (\w+)\. Output is being written to: '
                                r'(.+?\.output)')
_EXIT_CODE = re.compile(r'\(exit code (\d+)\)')
# A command that ends the shell: no later command of the call runs on that path.
_SHELL_ENDS = frozenset(("exit", "return", "exec"))


def _program(simple) -> str:
    """The word the shell runs as `simple`'s program, read where `_head` finds it."""
    words = simple.segment.words[simple.at:]
    at = _head(words)
    return words[at].value if at < len(words) else ""


def _errexit(args) -> bool | None:
    """The errexit state a `set` command leaves: True for `-e`/`-o errexit`, False for `+e`/`+o errexit`, None when it
    names neither."""
    state, pending = None, None
    for value in args:
        if pending is None and value in ("-o", "+o"):
            pending = value == "-o"
            continue
        if pending is not None:
            if value == "errexit":
                state = pending
            pending = None
            continue
        if value[:1] in ("-", "+") and not value.startswith(("--", "++")) and "e" in value[1:]:
            state = value[0] == "-"
    return state


def _errexit_before(walked, add) -> bool:
    """True when a `set` before `add` turns errexit on: a failing earlier command then ends the shell before the add,
    so no failing path is certain to run it."""
    errexit = False
    for simple in walked:
        if simple.segment.start >= add.segment.start:
            break
        if _program(simple) != "set":
            continue
        words = simple.segment.words[simple.at:]
        at = _head(words)
        state = _errexit([word.value for word in words[at + 1:]])
        if state is not None:
            errexit = state
    return errexit


def _contains(node, add) -> bool:
    return any(simple is add for simple in simples(node))


def _outcomes(node, certain) -> tuple:
    """(a success outcome is reachable from `node`, a failure outcome is), from the value engine's own reading of
    each simple command: `true`/`:` never fail, `false` never succeeds, and a `cd` to an existing directory cannot
    fail, so a `&&` or `||` behind one has no path on the other side."""
    if isinstance(node, Simple):
        return certain(node.segment.start)
    if isinstance(node, CommandList):
        outcomes = (True, False)  # an empty list succeeds
        for item, _terminator in node.items:
            outcomes = _outcomes(item, certain)
        return outcomes
    if isinstance(node, AndOr):
        ok, failed = _outcomes(node.first, certain)
        for op, pipeline in node.rest:
            then_ok, then_failed = _outcomes(pipeline, certain)
            if op == "&&":
                ok, failed = ok and then_ok, failed or then_failed
            else:
                ok, failed = ok or then_ok, then_failed
        return ok, failed
    if isinstance(node, Pipeline):
        ok, failed = _outcomes(node.commands[-1], certain)
        return (failed, ok) if node.negated else (ok, failed)
    if isinstance(node, Group):
        return _outcomes(node.body, certain)
    if isinstance(node, If):
        ok = failed = False
        for _condition, body in node.branches:
            body_ok, body_failed = _outcomes(body, certain)
            ok, failed = ok or body_ok, failed or body_failed
        if node.orelse is None:
            ok = True  # no branch matched: the shell falls through
        else:
            orelse_ok, orelse_failed = _outcomes(node.orelse, certain)
            ok, failed = ok or orelse_ok, failed or orelse_failed
        return ok, failed
    return True, True


def _runs(node, add, certain) -> tuple:
    """(every success path through `node` runs `add`, every failure path does); an outcome the node cannot reach
    is no path, so its flag is False."""
    ok, failed = _outcomes(node, certain)
    if isinstance(node, Simple):
        return (ok, failed) if node is add else (False, False)
    if isinstance(node, CommandList):
        for index, (item, _terminator) in enumerate(node.items):
            if not _contains(item, add):
                continue
            if any(any(_program(simple) in _SHELL_ENDS for simple in simples(earlier))
                   for earlier, _term in node.items[:index]):
                return False, False  # a path can end the shell before the add
            s, f = _runs(item, add, certain) if index == len(node.items) - 1 else (True, True)
            return s and ok, f and failed
        return False, False
    if isinstance(node, AndOr):
        if _contains(node.first, add):
            s, f = _runs(node.first, add, certain)
            return s and ok, f and failed
        ok_before, failed_before = _outcomes(node.first, certain)
        for position, (op, pipeline) in enumerate(node.rest):
            pipeline_ok, pipeline_failed = _outcomes(pipeline, certain)
            if _contains(pipeline, add):
                s, f = _runs(pipeline, add, certain)
                if op == "&&":
                    # A failure before the add skips it; a success before it flows through it on `&&`, unless a later
                    # `||` turns that failure into a success without running the add.
                    later_or = any(later == "||" for later, _pipeline in node.rest[position + 1:])
                    return s and ok and not later_or, f and failed and not failed_before
                return False, f and failed
            if op == "&&":
                ok_before, failed_before = ok_before and pipeline_ok, failed_before or pipeline_failed
            else:
                ok_before, failed_before = ok_before or pipeline_ok, pipeline_failed
        return False, False
    if isinstance(node, Pipeline):
        if not _contains(node, add):
            return False, False
        s, f = _runs(node.commands[0], add, certain) if len(node.commands) == 1 else (True, True)
        return s and ok, f and failed
    if isinstance(node, Group):
        s, f = _runs(node.body, add, certain) if _contains(node.body, add) else (False, False)
        return s and ok, f and failed
    if isinstance(node, If):
        if node.branches and _contains(node.branches[0][0], add):
            s, f = _runs(node.branches[0][0], add, certain)
            return s and ok, f and failed
        return False, False
    if (isinstance(node, Loop) and node.kind in ("while", "until") and node.head is not None
            and _contains(node.head, add)):
        s, f = _runs(node.head, add, certain)
        return s and ok, f and failed
    return False, False


def _flat(node) -> bool:
    """True when the call is only simple commands and `;`/`&&` chains: no `||`, pipeline, `&`, group, branch, loop,
    case, function or negation. A zero exit then means every command in the final chain succeeded."""
    if isinstance(node, Simple):
        return True
    if isinstance(node, CommandList):
        return (all(terminator in (";", "\n", "") for _item, terminator in node.items)
                and all(_flat(item) for item, _term in node.items))
    if isinstance(node, AndOr):
        return (all(op == "&&" for op, _pipeline in node.rest) and _flat(node.first)
                and all(_flat(pipeline) for _op, pipeline in node.rest))
    if isinstance(node, Pipeline):
        return not node.negated and len(node.commands) == 1 and _flat(node.commands[0])
    return False


def _pipeline_of(tree, add):
    """(the pipeline that directly runs `add`, its position among the pipeline's commands), or (None, 0)."""
    for and_or, _terminator in tree.items:
        pipelines = [and_or.first] + [pipeline for _op, pipeline in and_or.rest]
        for pipeline in pipelines:
            if any(command is add for command in pipeline.commands):
                return pipeline, pipeline.commands.index(add)
    return None, 0


def _at_end(tree, add) -> bool:
    """The add sits in the call's last list item, in its last `&&` chain: a zero exit proves it succeeded."""
    for index, (and_or, _terminator) in enumerate(tree.items):
        pipelines = [and_or.first] + [pipeline for _op, pipeline in and_or.rest]
        for position, pipeline in enumerate(pipelines):
            if not any(command is add for command in pipeline.commands):
                continue
            if index != len(tree.items) - 1:
                return False
            return all(op == "&&" for op, _pipeline in and_or.rest[position:])
    return False


def _output_visible(command, simple, pipeline, position) -> bool:
    """The add's own error lines reach the call's output: no expansion, comment or escape in its words, no redirect
    but `2>&1`, and only `_VISIBLE_FILTER` stages after it."""
    segment = simple.segment
    for word in segment.words:
        if any(char in word.raw for char in "$`\\#"):
            return False
    for redirect in segment.redirects:
        merged = re.fullmatch(r"(\d?)>&(\d+)", command[redirect.start:redirect.end])
        if not merged or (merged.group(1) or "1") != "2" or merged.group(2) != "1":
            return False
    for later in pipeline.commands[position + 1:]:
        if not isinstance(later, Simple) or later.segment.redirects or later.segment.substitutions:
            return False
        stage = command[later.segment.start:later.segment.end]
        if not _VISIBLE_FILTER.fullmatch(stage.strip()):
            return False
    return True


def _add_target(args: list[str], chdir: str | None, cwd: str) -> list[Path]:
    """The resolved path a parsed `worktree add` creates, or nothing when it is not a literal."""
    base = chdir if chdir else cwd
    if base is None:
        return []
    base = resolve_cd(cwd, base) if chdir else base
    pos = 2
    while pos < len(args) and args[pos].startswith('-'):
        if args[pos] in ('-b', '-B', '--orphan'):
            pos += 2
        elif args[pos] in ('-q', '--quiet', '-d', '--detach', '--lock', '--no-checkout'):
            pos += 1
        elif args[pos] == '--':
            pos += 1
            break
        else:
            break
    if pos < len(args) and not args[pos].startswith('-'):
        value = args[pos]
        if not _UNSAFE_PATH_CHARS.search(value):
            return [Path(resolve_cd(base, value)).resolve()]
    return []


def _create_name(head: str) -> str | None:
    """The `<name>` of `python <tool> create <name> ...` for a tool the project lists in `adaptation.json`
    `worktree_create_tools`, else None. Such a tool prints `error:` on every failure, as `git worktree add` does."""
    words = head.split()
    tools = project_data('worktree_create_tools')
    if (len(words) < 4 or words[0] not in ('python', 'python3', 'py') or words[2] != 'create'
            or not isinstance(tools, list) or re.split(r'[/\\]', words[1])[-1] not in tools):
        return None
    return words[3] if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', words[3]) else None


Add = namedtuple("Add", "targets at_end every_success every_failure visible")


def _worktree_adds(command: str, cwd: str, lane_root: Path | None = None) -> list:
    """Each worktree add `command` runs, read from its parsed structure and the values the shell holds there: its
    targets, whether a zero exit proves it succeeded (`at_end`), whether every success/failure path runs it, and
    whether its errors reach the output. A command that does not parse, or an add whose directory or target is not
    literal, yields nothing."""
    parsed = parse(command)
    if parsed is None or parsed.tree is None:
        return []
    tree = parsed.tree
    values = literal_values(command, cwd, inherit_environment=False)
    commands = list(simples(tree))
    exits = {simple.segment.start for simple in commands if _program(simple) in _SHELL_ENDS}
    found = []
    for simple in commands:
        segment = simple.segment
        if simple.at >= len(segment.words):
            continue
        text = command[segment.words[simple.at].start:segment.end]
        name = _create_name(text)
        if name:
            targets = [lane_root / name] if lane_root else []
        else:
            call = git_invocation(text)
            here = values.at(segment.start).get("PWD")
            if (call is None or call[0][:2] != ["worktree", "add"] or call[2] or "$(" in text or "`" in text
                    or not here):
                continue
            targets = _add_target(call[0], call[1], here)
        if not targets:
            continue
        every_success, every_failure = _runs(tree, simple, values.certain)
        if _errexit_before(commands, simple):
            every_failure = False  # a failing earlier command ends the shell before this add
        if any(start < segment.start for start in exits):  # a path can end the shell before this add
            every_success = every_failure = False
        pipeline, position = _pipeline_of(tree, simple)
        found.append(Add(targets, bool(not name and _flat(tree) and _at_end(tree, simple)),
                         every_success, every_failure,
                         pipeline is not None and _output_visible(command, simple, pipeline, position)))
    return found


def _visible_adds(command: str, cwd: str, lane_root: Path | None = None) -> list:
    """(targets, every success path runs it, every failure path runs it) for each add whose own output reaches the
    call's output and that every success path runs (the reading a successful result supports)."""
    return [(add.targets, add.every_success, add.every_failure)
            for add in _worktree_adds(command, cwd, lane_root) if add.visible and add.every_success]


_LOOP = re.compile(r'(?P<lead>^|;\s*|\n\s*|&&\s*)for\s+(?P<var>[A-Za-z_]\w*)\s+in\s+'
                   r'(?P<words>[^;&|<>()$`\n\\*?\[\]{}~]*?)\s*[;\n]\s*do\s+(?P<body>.*?)\s*[;\n]\s*done'
                   r'(?=\s*(?:[;\n]|&&|$))', re.S)
_LOOP_UNSAFE_BODY = re.compile(r'\b(?:for|while|until|if|case|select|break|continue|exit|return|exec|eval|trap'
                               r'|function|shift|set)\b|[(){}`]|(?<![&>])&(?!&)')


def _unrolled_loops(command: str) -> str | None:
    """`command` with each `for VAR in <literal words>; do <body>; done` replaced by its body once per
    word, or None when there is no loop or a loop it matches is not fully literal. A loop it cannot match
    stays in the text, where the parsed reader sees a loop body no path is certain to run.

    The word list holds no expansion, glob or brace. The body is straight-line: no nested or branching
    construct, no `break`/`continue`/`exit`, no background `&`, and `$VAR`/`${VAR}` is its only
    expansion. A leading `set -- $VAR` may split a quoted literal tuple into positional fields;
    changed IFS, missing fields and any other expansion fail closed. Nothing may pipe, redirect or `||`
    the finished loop, since that could hide an earlier iteration's error. The caller then treats
    each unrolled add as a literal one."""
    text, out, cursor = command.strip(), [], 0
    if re.search(r'\bIFS\s*=', text):
        return None
    for match in _LOOP.finditer(text):
        words = [w.value for seg in lex(match['words']) for w in seg.words]
        var, body = match['var'], match['body']
        split = re.match(r'\s*set\s+--\s+\$' + re.escape(var) + r'\s*;\s*', body)
        if not words or any(not re.fullmatch(r'[\w.@%+=,:/ \t-]+', w) or w.startswith('-') for w in words):
            return None
        if split:
            body = body[split.end():]
            positions = list(re.finditer(r'\$(?:\{([1-9][0-9]*)\}|([1-9])(?![0-9]))', body))
            fields = [word.split() for word in words]
            if not positions or any(int(m[1] or m[2]) > len(row) for row in fields for m in positions):
                return None
            unrolled = [re.sub(r'\$(?:\{([1-9][0-9]*)\}|([1-9])(?![0-9]))',
                               lambda m, row=row: row[int(m[1] or m[2]) - 1], body) for row in fields]
        else:
            if any(len(word.split()) != 1 for word in words):
                return None
            names = r'\$\{%s\}|\$%s(?![A-Za-z0-9_])' % (var, var)
            unrolled = [re.sub(names, lambda _m, w=w: w, body) for w in words]
        if any('$' in b or _LOOP_UNSAFE_BODY.search(b) for b in unrolled):
            return None
        out.append(text[cursor:match.start()] + match['lead'] + '; '.join(unrolled))
        cursor = match.end()
    return ''.join(out) + text[cursor:] if out else None


def _background_add_ran(visible: bool, output: str, summary: str) -> bool:
    """Whether a backgrounded add succeeded: a visible add reads its output file, any other add the exit code."""
    if visible:
        try:
            with open(output, encoding='utf-8', errors='replace') as handle:
                return not _FAILURE_LINE.search(handle.read())
        except OSError:
            return False
    code = _EXIT_CODE.search(summary)
    return code is not None and code[1] == '0'


def session_created_worktree(path: str, transcript_path: str | None) -> bool:
    """Prove ownership of this live linked worktree, not just its name (`orchestration` reference `worktrees.md`).

    Its full top-level path must occur in an add that the call's parsed structure and values prove ran, two ways:
    the exit-code reading (the add sits in the call's final all-`&&` chain, so a zero exit proves it succeeded) or
    the visible reading (every success path runs the add, its errors reach the output, and — for a failed result —
    every failure path runs it too, so a clean text means it did not fail). The current .git file's timestamp must
    lie inside that call; removal/recreation cannot inherit old ownership.
    A variable the same call assigned once to a literal before the add is read at its value (`_literalized`), and a
    fully literal `for` loop counts as its unrolled adds (`_unrolled_loops`). A call of a create tool the project
    lists (`adaptation.json` `worktree_create_tools`) counts as a visible add of `<main>/.claude/worktrees/<name>`.
    A backgrounded add's result is the background notice; its call ends at the completed `<task-notification>`
    for that task id, and success reads the output file (visible add) or the notice's exit code (other add).
    Missing timestamps, results or provable control flow fail closed.
    """
    if not path or not transcript_path or _UNSAFE_PATH_CHARS.search(path):
        return False
    try:
        target = Path(path).resolve(strict=True)
        if not (target / '.git').is_file():
            return False
        paths = (_git(['rev-parse', '--path-format=absolute', '--show-toplevel', '--absolute-git-dir',
                       '--git-common-dir'], target) or '').splitlines()
        top, gitdir, common = paths if len(paths) == 3 and all(p.strip() for p in paths) else ('', '', '')
        if (not top or not gitdir or not common
                or not _same_path(Path(top.strip()).resolve(), target)
                or _same_path(Path(gitdir.strip()).resolve(), Path(common.strip()).resolve())):
            return False
        born = (target / '.git').stat().st_mtime
    except (OSError, ValueError):
        return False
    lane_root = Path(common.strip()).resolve().parent / '.claude' / 'worktrees'
    for events in session_events(transcript_path):
        pending = {}
        # task id -> (start, by_exit, every_success, every_failure, output file) of an add awaiting its notification
        backgrounded = {}
        for event in events:
            if isinstance(event, Call):
                command, cwd, stamp = event.command, event.cwd, event.stamp
                if stamp is not None and cwd and ('worktree' in command or ' create ' in command):
                    command = _literalized(command, cwd)
                    unrolled = _unrolled_loops(command)
                    # Each reading proves the add on its own, so either one owns it: the exit code (every later list
                    # joins by `&&`) or the add's own visible output. When the add is the call's last command, its
                    # exit status is the call's, and that status decides.
                    adds = _worktree_adds(command, cwd, lane_root)
                    by_exit = unrolled is None and any(add.at_end and _same_path(p, target)
                                                       for add in adds for p in add.targets)
                    shown = _worktree_adds(command if unrolled is None else unrolled, cwd, lane_root)
                    ours = [add for add in shown if any(_same_path(p, target) for p in add.targets)]
                    visible_ok = any(add.visible and add.every_success for add in ours)
                    visible_failed = any(add.visible and add.every_failure for add in ours)
                    last = lex(command)[-1:]
                    if by_exit and last and (git_invocation(command[last[0].start:last[0].end])
                                             or [[]])[0][:2] == ['worktree', 'add']:
                        visible_ok = visible_failed = False
                    if by_exit or visible_ok or visible_failed:
                        pending[event.id] = (stamp, by_exit, visible_ok, visible_failed)
            elif isinstance(event, Result):
                start, by_exit, visible_ok, visible_failed = pending.pop(event.id, (None, False, False, False))
                notice = _BACKGROUND_NOTICE.search(event.text)
                if notice and start is not None and not event.is_error:
                    # The notice is the result, not git's output: the call ends at its notification. A backgrounded
                    # add proves its own success from the output file only when its path and the file's are clean.
                    backgrounded[notice[1]] = (start, by_exit, visible_ok, visible_failed, notice[2])
                    continue
                # A visible add's success is read from the text, so a later command's exit
                # status cannot void it; a denial never ran and carries no `Exit code` line. A failed
                # result is proof only when every failing path ran the add, so its own marker would show.
                visible = visible_ok if not event.is_error else visible_failed
                ran = ((by_exit and not event.is_error)
                       or (visible and (not event.is_error or event.text.startswith('Exit code '))
                           and not _FAILURE_LINE.search(event.text)))
                if (start is not None and event.stamp is not None and ran and not event.interrupted
                        and start <= born <= event.stamp):
                    return True
            elif event.task in backgrounded and event.stamp is not None and event.status == 'completed':
                start, by_exit, visible_ok, visible_failed, notice_output = backgrounded[event.task]
                code = _EXIT_CODE.search(event.summary)
                # A completed job's own exit code says whether every `&&` link ran; a nonzero one needs the add on
                # every failing path before a clean output file proves it.
                visible = visible_ok if code is not None and code[1] == '0' else visible_failed
                if (start <= born <= event.stamp and _same_path(Path(event.output), Path(notice_output))
                        and ((visible and _background_add_ran(True, event.output, event.summary))
                             or (by_exit and _background_add_ran(False, event.output, event.summary)))):
                    return True
    return False
