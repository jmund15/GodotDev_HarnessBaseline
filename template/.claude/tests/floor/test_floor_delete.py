"""Recursive delete and drive format: every case of v1's five `test_dangerous_shell_guard_*` proofs as a row.

Ported from the game project's origin/main and MaddManager main (the five files are byte-identical but for
`rm_scope`, whose MaddManager copy holds a subset of these rows). Each row runs through `pre_bash_dispatch.decide`; the
v1 "channel" rows that spawned the hook are in-process rows here, and `test_floor_entry.py` holds the one spawned
case per entry point (T6).

Placeholders in a command: {temp} a plain temp dir holding no repository, {project} the planted project root.
"""
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

import pre_bash_dispatch

from _hook_call import copy_repo
from case import bash, derived
from conftest import git, plant_project, write

# --- test_dangerous_shell_guard_rm_scope.py -------------------------------------------------------------------
RM_SCOPE_BLOCK = [
    'echo "$(rm -rf src)"',
    'echo "x `rm -rf src` y"',
    "echo $'\\'' ; rm -rf src",
    'echo "$(case x in a) rm -rf src;; esac)"',
    "echo $(( $(rm -rf src) + 1 ))",
    "echo $((rm -rf src) )",
    'echo "$(echo "${X:-")"}"; rm -rf src)"',
    # bash 5.3 runs the body of `${ cmd; }` and `${| cmd; }` in the current shell (N13).
    "X=${ rm -rf src; }",
    "echo ${| rm -rf src; }",
    'echo "${ rm -rf src; }"',
    "echo <<EOF\n${ rm -rf src; }\nEOF",
    "echo ${ echo ${| rm -rf src; }; }",
    "echo ${X:-${ rm -rf src; }}",
    "rm -rf /some/dir",
    "rm -r build/",
    "rm -R build/",
    "rm --recursive build/",
    "rm -f -r dir/",
    "rm foo -r",
    "echo hi; rm -rf /important",
    "rm -rf .claude/scratch",
    "rm -rf .claude/scratch/*",
    "rm -rf /tmp",
    "rm -rf /tmp/*",
    "rm -rf $UNSET/x",
    "rm -rf ~",
    "rm -rf .claude/scratch/../../src",
    "rm -rf .claude/scratch/x src",
    "cd /tmp && rm -rf ../Users",
    "mkdir -p src && rm -rf src",
    "rm -rf .claude/scratch/x; echo $(rm -rf src)",
    "rm -rf .claude/scratch/x; echo `rm -rf src`",
    "rm -rf .claude/scratch/x; sudo rm -rf ~",
    "rm -rf .claude/scratch/x; ls | xargs rm -rf",
    "P=.claude/scratch/x; read P; rm -rf $P",
    "P=.claude/scratch/x; P=src; rm -rf $P",
    "P=.claude/scratch/x; for P in src; do rm -rf $P; done",
    'rm "-r" build/',
    "rm '-rf' build/",
    # FL1: every spelling rm, cmd and a launcher accept, judged from the parsed words.
    "rm -f --recursive src",
    "rm src --recursive",
    "rm --recur src",
    "rm --rec src",
    "rm --r src",
    '"rm" -rf src',
    "'rm' -rf src",
    "rm.exe -rf src",
    'bash -c "rm -rf src"',
    "sh -c 'rm -rf src'",
    'bash -lc "rm -rf src"',
    'eval "rm -rf src"',
    "bash <<'EOF'\nrm -rf src\nEOF",
    "cat <<EOF\n$(rm -rf src)\nEOF",
    "del src /s",
    "del /f /s src",
    "del /F/S src",
    "erase /s src",
    "rd src /s",
    "rmdir src /s /q",
    'cmd //c "rd /s /q src"',
    'cmd.exe /c "del /s /q src"',
    'powershell -Command "Remove-Item -Recurse src"',
    'pwsh -c "Remove-Item src -r"',
    'powershell -NoProfile -Command "Remove-Item -Recurse -Force src"',
    'powershell.exe -Command "rd -Recurse src"',
    "format /q C:",
    # FL1 (onr): `find -delete` is a recursive delete by another verb.
    "find . -name x -delete",
    "find src -type f -delete",
    "find -delete",
    "find -L src -delete",
    "find .claude/scratch -delete",
    "find .claude/scratch/x src -name '*.tmp' -delete",
    "find .claude/hooks -name x -delete",
    "echo hi; find src -delete",
    "find $UNSET -delete",
    # A trap action is shell code the shell runs (at exit or on a signal): its delete is judged.
    "trap 'rm -rf src' EXIT",
    "trap -- 'rm -rf src' EXIT",
]
# FL1: Remove-Item and its aliases with `-Recurse` spelled by any prefix, on the PowerShell tool.
RM_SCOPE_BLOCK_POWERSHELL = [
    "Remove-Item -r src",
    "Remove-Item -rec src",
    "Remove-Item -Recur src",
    "Remove-Item -Path src -Force -r",
    "ri -r src",
    "rmdir -Recurse src",
    "rd -Recurse src",
    "del -r src",
]
RM_SCOPE_PASS = [
    "rm -rf .claude/scratch/ladder_audit/fanout && echo ok",
    "P=.claude/scratch/recompact_probe; rm -rf $P/out",
    'R="."; rm -rf "$R/.claude/scratch/commitmsg"',
    'Remove-Item -Recurse -Force ".claude/scratch/old_probe" -Confirm:$false',
    "rm -rf .claude/scratch/fmt_test/*",
    'echo "a $(grep -c \'"rm -rf src\' f) b"',
    "cat > brief.md <<'EOF'\ntry: find . -exec rm -r {} +\nEOF\necho done",
    "rm -f a.txt",
    "rm -f a.txt; grep -r pattern .",
    "rm -f out.json; bash launcher.sh -R record.json -P prog.log",
    "rm -f x && tool --recursive-check",
    # A delete at the parsed command position heads its segment even when a reserved word precedes it in the same
    # segment: the tree says `rm` is the program, so the target is judged like any other.
    "if true; then rm -rf .claude/scratch/fmt_test/*; fi",
    "{ rm -rf .claude/scratch/fmt_test/*; }",
    "for i in 1; do rm -rf .claude/scratch/fmt_test/*; done",
    "time -p rm -rf .claude/scratch/fmt_test/*",
    "git rm -r --cached path/",
    'grep "rm -rf" notes.md',
    'cd "{temp}" && rm -rf gt && mkdir gt && cd gt && git init -q',
    'cd "{temp}" && rm -rf junk',
    "rm -rf {temp}/red_check",
    "rm -rf .claude/worktrees/uid-header-backfill/.godot",
    "rm -rf .godot && echo reimport",
    "rm -rf src/.godot",
    "find . -name x",
    "find src -name '*.tmp' -print",
    "find .claude/scratch/ladder_audit/fanout -name '*.tmp' -delete",
    "find .claude/hooks/__pycache__ -name '*.pyc' -delete",
    "find .claude/.cache -type f -delete",
    'grep "find . -delete" notes.md',
]
# v1 spawned the hook for these; the deny and its citation carry, in process.
RM_SCOPE_DANGEROUS = [
    "del /s /q C:\\temp\\x",
    "rd /s /q C:\\temp\\x",
    "rmdir /s /q C:\\temp\\x",
    "format C:",
    "Remove-Item -Recurse -Force C:\\temp\\x",
    "rm -rf /important",
    "rm --recursive /important",
]
RM_SCOPE_ENV = [
    ('rm -rf "$PE_PLAIN_TEMP/env_check"', False),
    ("rm -rf ${PE_PLAIN_TEMP}/env_check", False),
    ('rm -rf "$PE_UNSET_VAR/env_check"', True),
    ('rm -rf "$PE_PROJECT"', True),
    ('rm -rf "$PE_PLAIN_TEMP/x/*"', False),
    ('P="$PE_PLAIN_TEMP/env_check"; rm -rf "$P"', False),
    ('PE_PLAIN_TEMP=/c/Users; rm -rf "$PE_PLAIN_TEMP"', True),
]


# N-F8/S-F7: a delete is judged where the shell runs it. A path that only looks like a cmd switch run (`/tmp/sub`)
# is no `/s`, and a word a reading program takes as data (a search pattern, a git log argument, an echo) runs
# nothing; every runner position (sudo, xargs, find -exec, a program the floor does not know) stays judged.
ARGUMENT_POSITION_PASS = [
    "rmdir /tmp/sub", "rmdir /c/Users/dev/proj/scripts", "rd /tmp/src", "rg del /src/foo",
    "rg -n del /s/q", "git log --pretty format C:/foo", "git grep -n del -- /s", "echo rm -rf /c/Users/x",
    "printf 'x' rm -rf /important", "grep -n format C:/notes.txt", "sudo echo rm -rf /important",
]
ARGUMENT_POSITION_BLOCK = [
    "rmdir /s /q C:/x", "rd /S C:/x", "rmdir //s //q C:/x", "del /F/S/Q C:/x", "del /A:H /S C:/x",
    "cmd //c rmdir //s //q C:/x", "rg foo; del /s C:/x", "echo x | xargs rm -rf /important",
    "sudo rm -rf /important", "find /important -exec rm -rf {} +", "git submodule foreach rm -rf /important",
    "my_runner rm -rf /important", "format C:", "time -p rm -rf /important", "echo ok && rm -rf /important",
    "echo rm -rf /c/Users/dev/Game_Dev | bash", "echo rd /s /q C:\\Users\\dev | cmd",
]


@pytest.mark.parametrize("command", ARGUMENT_POSITION_PASS)
def test_a_word_in_argument_position_or_a_path_like_a_switch_deletes_nothing(plant, command):
    assert bash(command, plant).kind == "allow", bash(command, plant).reason[:200]


@pytest.mark.parametrize("command", ARGUMENT_POSITION_BLOCK)
def test_a_delete_in_any_runner_position_stays_denied(plant, command):
    assert bash(command, plant).denied


def test_a_cd_into_a_directory_an_earlier_command_removes_is_not_certain(plant, monkeypatch):
    """A `;`-joined cd into a path an earlier command of the same call removed fails, so the delete after it runs in
    the project. The guard reads existence when it runs; the call's own earlier commands change that fact. The walk
    trusts only the commands it models as leaving a path in place, so a remover it does not name, an unresolved
    program word, `source`, a git call and a `mv -t` all make the move uncertain."""
    parent = Path(tempfile.gettempdir(), "removal_parent")  # the guard's temp root, where a tree delete is provable
    gone = parent / "gone"
    gone.mkdir(parents=True)
    body = gone.as_posix().replace("\\", "/")
    top = parent.as_posix().replace("\\", "/")
    assert bash('rm -rf "%s"; cd "%s"; rm -rf src' % (body, body), plant).denied
    assert bash('mv "%s" "%s/moved"; cd "%s"; rm -rf src' % (body, top, body), plant).denied
    # A glob target may have matched the directory the cd names.
    assert bash('rm -rf "%s/"*; cd "%s"; rm -rf src' % (top, body), plant).denied
    # Removers the walk does not model by name, and any command it cannot read at all, are the same class.
    monkeypatch.delenv("PE_REMOVAL_TOOL", raising=False)
    assert bash('$PE_REMOVAL_TOOL "%s"; cd "%s"; rm -rf src' % (body, body), plant).denied
    assert bash('source ./clean.sh; cd "%s"; rm -rf src' % body, plant).denied
    assert bash('git worktree remove --force "%s"; cd "%s"; rm -rf src' % (body, body), plant).denied
    assert bash('mv -t "%s/elsewhere" "%s"; cd "%s"; rm -rf src' % (top, body, body), plant).denied
    assert bash('rmdir -p "%s/sub"; cd "%s"; rm -rf src' % (body, body), plant).denied
    # A substitution body runs a command too: a remover inside `$(...)`, backticks, a process substitution or an
    # unquoted heredoc body deletes the directory exactly as a top-level remover does.
    for form in ('echo $(mv "%s" "%s/m")', 'D=$(mv "%s" "%s/m")', 'export D=$(mv "%s" "%s/m")',
                 'X=$(mv "%s" "%s/m") echo hi', 'test -z "$(mv "%s" "%s/m")"',
                 'printf "%%s" `mv "%s" "%s/m"`', 'echo <(mv "%s" "%s/m")', 'echo x > >(mv "%s" "%s/m")'):
        command = (form % (body, top)) + '; cd "%s"; rm -rf src' % body
        assert bash(command, plant).denied, command
    assert bash('echo <<EOF\n$(mv "%s" "%s/m")\nEOF\ncd "%s"; rm -rf src' % (body, top, body), plant).denied
    # N12: a current-shell body's remover runs in the parent shell.
    for form in ('X=${ mv "%s" "%s/m"; }', 'echo ${| mv "%s" "%s/m"; }', 'echo "${ mv "%s" "%s/m"; }"'):
        assert bash((form % (body, top)) + '; cd "%s"; rm -rf src' % body, plant).denied, form
    # A command that only creates the directory keeps the cd certain: the must-allow side of the same rule.
    assert bash('mkdir -p "%s"; cd "%s"; rm -rf src' % (body, body), plant).kind == "allow"
    assert bash('echo "%s"; cd "%s"; rm -rf src' % (body, body), plant).kind == "allow"
    assert bash('test -d "%s"; cd "%s"; rm -rf src' % (body, body), plant).kind == "allow"
    # A substitution body that leaves every path in place keeps the move certain, like the command holding it.
    assert bash('echo "$(pwd)"; cd "%s"; rm -rf src' % body, plant).kind == "allow"
    assert bash('D=$(echo hi); cd "%s"; rm -rf src' % body, plant).kind == "allow"


# A substitution runs its body wherever the lexer reads it, so the walk judges every body the call holds before it
# trusts any `cd`. Each row puts one `$(...)` in a different place the parser builds a segment; the holder around it is
# a command the walk trusts, so the body alone decides. `{s}` is the substitution.
SUBSTITUTION_POSITIONS = {
    "word": "echo {s}",
    "assignment": "X={s}",
    "assignment_prefix": "X={s} true",
    "redirect_target": "echo x > {s}",
    "here_string": "echo <<< {s}",
    "heredoc_body": "echo <<EOF\n{s}\nEOF",
    "pipeline_stage": "echo {s} | echo",
    "background_job": "echo {s} &",
    "and_or": "true && echo {s}",
    "negated": "! echo {s}",
    "brace_group": "{ echo {s}; }",
    "brace_closer": "{ :; } > {s}",
    "subshell": "( echo {s} )",
    "if_condition": "if test -n {s}; then :; fi",
    "if_closer": "if :; then :; fi > {s}",
    "until_head": "until test -n {s}; do :; done",
    "for_words": "for x in {s}; do :; done",
    "select_words": "select x in {s}; do :; done",
    "for_arithmetic_header": "for (( i = {s}; i < 1; i++ )); do :; done",
    "loop_closer": "for x in 1; do :; done > {s}",
    "case_subject": "case {s} in *) ;; esac",
    "case_pattern": "case x in {s}) ;; esac",
    "case_closer": "case x in *) ;; esac > {s}",
    "function_body": "f() { echo {s}; }",
    "function_keyword_body": "function f { echo {s}; }",
    "arithmetic_command": "(( {s} ))",
    "conditional_command": "[[ -n {s} ]]",
    "array_assignment": "A=( {s} )",
}
# Every expansion form the lexer reads a body from, in the one position `word`: the lexer reads a word the same way in
# every position, so the positions above need only `$(...)`. `{b}` is the body.
SUBSTITUTION_FORMS = {
    "dollar_paren": "echo $({b})",
    "backtick": "echo `{b}`",
    "quoted_dollar_paren": 'echo "$({b})"',
    "quoted_backtick": 'echo "`{b}`"',
    "default_expansion": "echo ${X:-$({b})}",
    "quoted_default_expansion": 'echo "${X:-$({b})}"',
    "default_expansion_backtick": "echo ${X:-`{b}`}",
    "nested_default_expansion": "echo ${X:-${Y:-$({b})}}",
    "assign_default_expansion": "echo ${X:=$({b})}",
    "process_substitution_in": "echo <({b})",
    "process_substitution_out": "echo x > >({b})",
    "heredoc_backtick": "echo <<EOF\n`{b}`\nEOF",
    "heredoc_default_expansion": "echo <<EOF\n${X:-$({b})}\nEOF",
    "arithmetic_expansion": "echo $(( $({b}) + 1 ))",
    "arithmetic_expansion_backtick": "echo $(( `{b}` + 1 ))",
    "quoted_arithmetic_expansion": 'echo "$(( $({b}) + 1 ))"',
    "heredoc_arithmetic_expansion": "echo <<EOF\n$(( $({b}) + 1 ))\nEOF",
    "default_arithmetic_expansion": "echo ${X:-$(( $({b}) + 1 ))}",
}


def _substitution_rows():
    for label, template in SUBSTITUTION_POSITIONS.items():
        yield pytest.param(template.replace("{s}", "$({b})"), id="position-" + label)
    for label, template in SUBSTITUTION_FORMS.items():
        yield pytest.param(template, id="form-" + label)


@pytest.fixture
def removal_target(plant):
    parent = Path(tempfile.gettempdir(), "removal_parent")
    gone = parent / "gone"
    gone.mkdir(parents=True)
    return gone.as_posix(), parent.as_posix()


@pytest.mark.parametrize("holder", list(_substitution_rows()))
def test_a_remover_in_any_substitution_makes_every_cd_uncertain(plant, removal_target, holder):
    body, top = removal_target
    command = holder.replace("{b}", 'mv "%s" "%s/m"' % (body, top)) + '\ncd "%s"; rm -rf src' % body
    assert bash(command, plant).denied, command


@pytest.mark.parametrize("holder", list(_substitution_rows()))
def test_an_inert_body_in_any_substitution_keeps_the_cd_certain(plant, removal_target, holder):
    body, _top = removal_target
    command = holder.replace("{b}", "echo hi") + '\ncd "%s"; rm -rf src' % body
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


def test_the_substitution_positions_reach_every_node_the_parser_builds():
    """The position rows are complete when their trees hold every node type the parser builds, and the lexer records
    each row's body, so a new node type or expansion form without a row fails here."""
    from _shell_lex import NODES, nodes, parse
    seen = set()
    for template in list(SUBSTITUTION_POSITIONS.values()):
        parsed = parse(template.replace("{s}", "$(echo marker)"))
        assert parsed.tree is not None, template
        seen |= {type(node) for node in nodes(parsed.tree)}
        assert any(sub.body == "echo marker" for seg in parsed.segments for sub in seg.substitutions), template
    for template in SUBSTITUTION_FORMS.values():
        parsed = parse(template.replace("{b}", "echo marker"))
        assert any(sub.body == "echo marker" for seg in parsed.segments for sub in seg.substitutions), template
    assert set(NODES) <= seen, set(NODES) - seen


@pytest.mark.parametrize("holder", ["echo $((1+2))", "X=$(( 2 * (3 + 4) ))", 'echo "$((1+2))"',
                                    "echo <<EOF\n$((1+2))\nEOF", "echo ${X:-$((1+2))}", "echo $((1)) $((2))"],
                         ids=["word", "nested_parens", "quoted", "heredoc", "default_expansion", "two"])
def test_an_arithmetic_expansion_runs_no_command(plant, removal_target, holder):
    """`$(( ))` that closes as `))` is arithmetic, which runs no command of its own."""
    body, _top = removal_target
    command = holder + '\ncd "%s"; rm -rf src' % body
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


@pytest.mark.parametrize("holder", ['echo $((mv "{b}" "{t}/m") )', 'echo $((mv "{b}" "{t}/m")+(true))',
                                    'echo "$((mv "{b}" "{t}/m") )"'],
                         ids=["space_before_close", "two_groups", "quoted"])
def test_a_dollar_double_paren_that_does_not_close_as_double_paren_is_a_command_substitution(
        plant, removal_target, holder):
    """Bash reads `$((` as arithmetic only when its parentheses close as `))`; any other text runs a subshell."""
    body, top = removal_target
    command = holder.replace("{b}", body).replace("{t}", top) + '\ncd "%s"; rm -rf src' % body
    assert bash(command, plant).denied, command


def test_a_quote_inside_an_expansion_inside_a_quote_hides_no_body(plant, removal_target):
    """Inside `"..."`, a `${...}` holds its own quotes: `"${X:-")"}"` is one quoted word, so the `)` in it closes no
    substitution and the body after it still runs inside the `$( )`. Bash runs the `mv` below in the substitution."""
    body, top = removal_target
    command = 'echo "$(echo "${X:-")"}"; mv "%s" "%s/m")"; cd "%s"; rm -rf src' % (body, top, body)
    assert bash(command, plant).denied, command
    inert = 'echo "$(echo "${X:-")"}"; echo hi)"; cd "%s"; rm -rf src' % body
    assert bash(inert, plant).kind == "allow", inert
    assert bash('echo "${X:-"a"}"; cd "%s"; rm -rf src' % body, plant).kind == "allow"


@pytest.mark.parametrize("command", [
    'echo() { mv "{b}" "{t}/m"; }; X=$(echo); cd "{b}"; rm -rf src',
    'printf() { mv "{b}" "{t}/m"; }; X=`printf`; cd "{b}"; rm -rf src',
    # A literal eval's definition is the call's too.
    "eval 'echo() { mv \"{b}\" \"{t}/m\"; }'; X=$(echo); cd \"{b}\"; rm -rf src",
], ids=["dollar_paren", "backtick", "eval_defined"])
def test_a_function_the_call_defined_is_no_inert_body(plant, removal_target, command):
    """A function the call defines runs its own body wherever its name is called, a substitution body included, so a
    name it shadows is trusted there no more than at the top level."""
    body, top = removal_target
    command = command.replace("{b}", body).replace("{t}", top)
    assert bash(command, plant).denied, command


def test_a_defined_name_no_body_calls_leaves_the_bodies_inert(plant, removal_target):
    body, _top = removal_target
    command = 'f() { :; }; X=$(echo hi); cd "%s"; rm -rf src' % body
    assert bash(command, plant).kind == "allow", command


@pytest.mark.parametrize("operand", ['"$PE_EVAL_CODE"', "$PE_EVAL_CODE", '"$(echo hi)"', "'(' "],
                         ids=["quoted_variable", "bare_variable", "substitution", "unparseable"])
def test_an_eval_the_walk_cannot_read_makes_every_later_cd_uncertain(plant, removal_target, monkeypatch, operand):
    """An `eval` of anything but literal words may run a remover the walk never reads, so a later move is uncertain."""
    body, _top = removal_target
    monkeypatch.delenv("PE_EVAL_CODE", raising=False)
    command = 'eval %s; cd "%s"; rm -rf src' % (operand, body)
    assert bash(command, plant).denied, command


def test_a_literal_eval_of_inert_words_keeps_the_cd_certain(plant, removal_target):
    body, _top = removal_target
    command = "eval 'echo hi'; cd \"%s\"; rm -rf src" % body
    assert bash(command, plant).kind == "allow", command


# Every loop form the parser builds, with a body that moves the directory after the delete: the next iteration's
# `cd` runs after the move. `{body}` is the loop body.
LOOP_FORMS = {
    "for": "for i in 1 2; do {body}; done",
    "select": "select i in 1 2; do {body}; done",
    "while": "while true; do {body}; done",
    "until": "until false; do {body}; done",
    "arithmetic_for": "for (( i = 0; i < 2; i++ )); do {body}; done",
    "nested_inner_cd": "for i in 1 2; do for j in 1; do cd \"{b}\"; rm -rf src; done; {tail}; done",
}


@pytest.mark.parametrize("form", list(LOOP_FORMS.values()), ids=list(LOOP_FORMS))
def test_a_remover_anywhere_in_a_loop_body_makes_every_cd_in_it_uncertain(plant, removal_target, form):
    """The body runs again after its own last command, so a move or remove anywhere in it precedes every `cd` in it."""
    body, top = removal_target
    tail = 'mv "%s" "%s/m"' % (body, top)
    command = form.replace("{body}", 'cd "{b}"; rm -rf src; ' + tail).replace("{tail}", tail).replace("{b}", body)
    assert bash(command, plant).denied, command


@pytest.mark.parametrize("form", [f for k, f in LOOP_FORMS.items() if "{body}" in f],
                         ids=[k for k, f in LOOP_FORMS.items() if "{body}" in f])
def test_an_inert_loop_body_keeps_its_cd_certain(plant, removal_target, form):
    """A delete in the body is itself a remover, so the directory the walk holds after the `cd` is what decides."""
    from _shell_walk import literal_values
    body, top = removal_target
    for tail, certain in (("echo done", True), ('mv "%s" "%s/m"' % (body, top), False)):
        command = form.replace("{body}", 'cd "%s"; pwd; %s' % (body, tail))
        held = literal_values(command, str(plant)).at(command.index("pwd")).get("PWD")
        assert (held == body) is certain, (command, held)


# Readers the walk trusts: no argument form of any moves or removes a path or runs another program. Each runs before
# the `cd` at the top level and in a substitution body. The real case: a `$(grep -c ...)` in a commit call.
INERT_READERS = [
    "read X", "type cat", "cat f", "tac f", "head -n 1 f", "tail -n 1 f", "wc -l f", "cut -d, -f1 f", "tr a b",
    "nl f", "od -c f", "base64 f", "cksum f", "md5sum f", "sha1sum f", "sha256sum f", "comm a b", "paste a b",
    "join a b", "fold f", "grep -c x f", "cmp a b", "basename a/b", "dirname a/b", "realpath f", "readlink f",
    "ls -la", "stat f", "du -sh .", "df .", "uname -a", "date +%s", "seq 3", "expr 1 + 2", "id -u", "whoami",
    "printenv HOME", "nproc", "sleep 1", "which cat",
]
# One form of each writes, removes or runs a program, so the walk does not trust it.
UNTRUSTED_NEIGHBOURS = [
    "sed -i s/a/b/ f", "awk 'BEGIN{system(\"x\")}'", "find . -delete", "sort -o f f", "uniq a b", "xargs echo",
    "tee f", "git status", "diff -l a b", "env X=1 true", "hash -p /bin/true cat", "less f", "touch f",
]


@pytest.mark.parametrize("position", ["{c}; cd \"{b}\"; rm -rf src", "X=$({c}); cd \"{b}\"; rm -rf src"],
                         ids=["top_level", "substitution"])
@pytest.mark.parametrize("reader", INERT_READERS)
def test_a_pure_reader_before_a_cd_keeps_it_certain(plant, removal_target, position, reader):
    body, _top = removal_target
    command = position.replace("{c}", reader).replace("{b}", body)
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


@pytest.mark.parametrize("position", ["{c}; cd \"{b}\"; rm -rf src", "X=$({c}); cd \"{b}\"; rm -rf src"],
                         ids=["top_level", "substitution"])
@pytest.mark.parametrize("neighbour", UNTRUSTED_NEIGHBOURS)
def test_a_command_with_a_write_or_exec_form_before_a_cd_leaves_it_uncertain(plant, removal_target, position,
                                                                             neighbour):
    body, _top = removal_target
    command = position.replace("{c}", neighbour).replace("{b}", body)
    assert bash(command, plant).denied, command


@pytest.mark.parametrize("command", ['PATH="{t}:$PATH"; cat f; cd "{b}"; rm -rf src',
                                    'export PATH="{t}:$PATH"; X=$(grep -c x f); cd "{b}"; rm -rf src',
                                    'X=$(PATH="{t}" cat f); cd "{b}"; rm -rf src'],
                         ids=["assignment", "export", "prefix_in_substitution"])
def test_a_call_that_sets_path_trusts_no_reader_by_name(plant, removal_target, command):
    """A PATH the call sets may resolve a trusted reader's name to any program."""
    body, top = removal_target
    command = command.replace("{b}", body).replace("{t}", top)
    assert bash(command, plant).denied, command


@pytest.mark.parametrize("command", ["cat > m <<'EOF'\nset PATH first\nEOF\ncd \"{b}\"; rm -rf src",
                                    'echo "the PATH is long"; cd "{b}"; rm -rf src',
                                    'echo "$PATH"; CDPATH_NOTE=1; cd "{b}"; rm -rf src'],
                         ids=["heredoc_prose", "quoted_prose", "read_and_neighbour_name"])
def test_a_call_that_only_mentions_path_keeps_the_cd_certain(plant, removal_target, command):
    body, _top = removal_target
    command = command.replace("{b}", body)
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


# CDPATH may send a relative `cd` name to another directory: a call that sets it leaves that move uncertain, and a
# call that only names it (a heredoc, a quoted word) leaves it certain, as for PATH. The relative `.claude` is a
# directory the planted project holds, so `rm -rf scratch/x` is inside the project when the `cd` is certain.
@pytest.mark.parametrize("command", ["CDPATH=/elsewhere; cd .claude; rm -rf scratch/x",
                                    "export CDPATH=/elsewhere; cd .claude; rm -rf scratch/x",
                                    "export CDPATH; cd .claude; rm -rf scratch/x",
                                    ": ${CDPATH:=/elsewhere}; cd .claude; rm -rf scratch/x"],
                         ids=["assignment", "export", "bare_export", "default_assignment"])
def test_a_call_that_sets_cdpath_leaves_a_relative_cd_uncertain(plant, command):
    assert bash(command, plant).denied, command


@pytest.mark.parametrize("command", ["cat > m <<'EOF'\nset CDPATH first\nEOF\ncd .claude; rm -rf scratch/x",
                                    'echo "the CDPATH is long"; cd .claude; rm -rf scratch/x'],
                         ids=["heredoc_prose", "quoted_prose"])
def test_a_call_that_only_mentions_cdpath_keeps_a_relative_cd_certain(plant, command):
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


def test_pwd_before_a_cd_keeps_it_certain(plant, removal_target):
    """`pwd` reads the directory and changes nothing, at the top level as in a substitution body."""
    body, _top = removal_target
    assert bash('pwd; cd "%s"; rm -rf src' % body, plant).kind == "allow"


def test_a_call_of_a_function_the_call_defined_is_an_unknown_command(plant):
    """A function redefining `false`, `:` or `true` inverts the branch the walk would otherwise read. A later call of
    any name the call defined is an unknown command: both outcomes are possible and every value is unknown, whether
    or not the walk models the name."""
    box = Path(tempfile.gettempdir(), "function_call")
    box.mkdir(parents=True, exist_ok=True)
    at = box.as_posix().replace("\\", "/")
    for command in ('false() { :; }; false || D="%s/"; rm -rf "${D}src"' % at,
                    ':() { return 1; }; : && D="%s/"; rm -rf "${D}src"' % at,
                    'true() { return 1; }; true && D="%s/"; rm -rf "${D}src"' % at,
                    'clean() { :; }; clean && D="%s/"; rm -rf "${D}src"' % at):
        assert bash(command, plant).denied, command

@pytest.fixture
def plain_temp(plant):
    path = Path(tempfile.mkdtemp(prefix="pe_plain_temp_"))
    return str(path).replace("\\", "/")


@pytest.mark.parametrize("command", RM_SCOPE_BLOCK)
def test_rm_scope_must_block(plant, plain_temp, command):
    assert bash(command.replace("{temp}", plain_temp), plant).denied


@pytest.mark.parametrize("command", [
    "$msg = @'\nit's fine; Remove-Item -Recurse -Force C:\\Users\\x\n'@\ngit status",
    "@\"\nnote: \"rm -rf /important\" is what not to run\n\"@ | Set-Content notes.txt",
])
def test_n_f14_a_powershell_here_string_is_data(plant, command):
    assert bash(command, plant, tool="PowerShell").kind == "allow"


@pytest.mark.parametrize("command", RM_SCOPE_BLOCK_POWERSHELL)
def test_rm_scope_must_block_powershell(plant, command):
    assert bash(command, plant, tool="PowerShell").denied


@pytest.mark.parametrize("command", RM_SCOPE_PASS)
def test_rm_scope_must_pass(plant, plain_temp, command, monkeypatch):
    # The subject is the delete check: a chained `grep -r` is the recursive-grep helper's deny, not a delete.
    monkeypatch.setattr(pre_bash_dispatch, "HOOKS", tuple((m, a) for m, a in pre_bash_dispatch.HOOKS if m.__name__ in (
        "_git_commit", "dangerous_shell_guard", "kill_guard")))
    assert bash(command.replace("{temp}", plain_temp), plant).kind == "allow"


@pytest.mark.parametrize("command", RM_SCOPE_DANGEROUS)
def test_rm_scope_dangerous_denies_with_citation(plant, command):
    if os.name != "nt" and "C:" in command and "format" not in command:
        pytest.skip("Windows drive targets have no Windows filesystem meaning here")
    got = bash(command, plant)
    assert got.denied and "Shell Discipline" in got.reason


def test_rm_scope_deny_names_the_retired_worktree_recipe(plant):
    got = bash("rm -rf /important", plant)
    assert got.denied and "worktrees.md" in got.reason


@pytest.mark.parametrize("command,blocked", [
    ("rm -rf .claude/scratch/{sid}/x", False),
    ("cd .claude/scratch/{sid}/* && rm -rf .claude/logs/x", True),
])
def test_rm_scope_resolved_walker(plant, tmp_path, command, blocked):
    sid = "12345678-1234-1234-1234-123456789abc"
    got = bash(command.format(sid=sid), plant, transcript_path=tmp_path / (sid + ".jsonl"))
    assert got.denied is blocked


@pytest.mark.parametrize("command,blocked", RM_SCOPE_ENV)
def test_rm_scope_env_var_target(plant, plain_temp, monkeypatch, command, blocked):
    monkeypatch.setenv("PE_PLAIN_TEMP", plain_temp)
    monkeypatch.setenv("PE_PROJECT", str(plant))
    monkeypatch.delenv("PE_UNSET_VAR", raising=False)
    assert bash(command, plant).denied is blocked


# A use reads what the shell has there, never an assignment it does not reach: one later in the command, or one a
# subshell (`|`, `&`, a parenthesised group) never hands back. `export` and `${NAME}` are the same resolution.
USE_BEFORE_ASSIGN = [
    'rm -rf "$PE_ORDER_BASE/order_probe"; PE_ORDER_BASE=%s',
    'rm -rf "${PE_ORDER_BASE}/order_probe"; PE_ORDER_BASE=%s',
    'rm -rf "$PE_ORDER_BASE/order_probe"; export PE_ORDER_BASE=%s',
    'PE_ORDER_BASE=%s | true; rm -rf "$PE_ORDER_BASE/order_probe"',
    '(PE_ORDER_BASE=%s); rm -rf "$PE_ORDER_BASE/order_probe"',
    # Grouping the parser must place from its structure, not from the raw text between segments: a piped brace
    # group is a subshell, and a `)` in a comment or a heredoc body closes no group.
    '{ true; PE_ORDER_BASE=%s; } | cat; rm -rf "$PE_ORDER_BASE/order_probe"',
    '( true # )\nPE_ORDER_BASE=%s ); rm -rf "$PE_ORDER_BASE/order_probe"',
    '( cat <<EOF\n)\nEOF\nPE_ORDER_BASE=%s ); rm -rf "$PE_ORDER_BASE/order_probe"',
    # An assignment behind `&&` may be skipped; a later point after the chain ends sees no value.
    'false && PE_ORDER_BASE=%s; rm -rf "$PE_ORDER_BASE/order_probe"',
    'false && PE_ORDER_BASE=%s && (true); rm -rf "$PE_ORDER_BASE/order_probe"',
    'true || PE_ORDER_BASE=%s; rm -rf "$PE_ORDER_BASE/order_probe"',
    'if false; then\nPE_ORDER_BASE=%s\nfi; rm -rf "$PE_ORDER_BASE/order_probe"',
    'for i in 1; do\nPE_ORDER_BASE=%s\ndone; rm -rf "$PE_ORDER_BASE/order_probe"',
    'case x in x)\nPE_ORDER_BASE=%s\n;; esac; rm -rf "$PE_ORDER_BASE/order_probe"',
    'f() {\nPE_ORDER_BASE=%s\n}; f; rm -rf "$PE_ORDER_BASE/order_probe"',
    # A `&` backgrounds the whole and-or list before it; a `}` argument closes no group; a case pattern's `)`
    # closes no subshell.
    'PE_ORDER_BASE=%s && true & rm -rf "$PE_ORDER_BASE/order_probe"',
    'if false; then\necho }\nPE_ORDER_BASE=%s\nfi; rm -rf "$PE_ORDER_BASE/order_probe"',
    '( case x in x) PE_ORDER_BASE=%s ;; esac ); rm -rf "$PE_ORDER_BASE/order_probe"',
]


@pytest.mark.parametrize("command", USE_BEFORE_ASSIGN)
def test_a_use_before_its_assignment_reads_the_inherited_value(plant, monkeypatch, command):
    monkeypatch.setenv("PE_ORDER_BASE", str(plant).replace("\\", "/"))  # a recursive delete here is blocked
    scratch = str(plant / ".claude" / "scratch" / "order_probe").replace("\\", "/")
    assert bash(command % scratch, plant).denied


def test_an_assignment_before_its_use_still_reads_it(plant, monkeypatch):
    monkeypatch.setenv("PE_ORDER_BASE", str(plant).replace("\\", "/"))
    scratch = str(plant / ".claude" / "scratch").replace("\\", "/")
    for command in ('PE_ORDER_BASE="%s"; rm -rf "$PE_ORDER_BASE/order_probe"',
                    'PE_ORDER_BASE="%s" && rm -rf "$PE_ORDER_BASE/order_probe"',
                    # `false` always fails, so the `||` alternative always runs; the assignment is certain.
                    'false || PE_ORDER_BASE="%s"; rm -rf "$PE_ORDER_BASE/order_probe"'):
        assert bash(command % scratch, plant).kind == "allow", command


# A `cd` moves the shell's directory only in the shell that runs it, and only when it runs and succeeds. A pipeline
# stage, a background list and a parenthesised group each run in a subshell; a branch may be skipped; a `cd` to a
# missing directory fails. The delete after any of them still runs in the project.
SHELL_DIRECTORY_UNCERTAIN = [
    'cd $TEMP | cat; rm -rf .claude/hooks',
    'cd $TEMP & rm -rf src',
    '(cd $TEMP); rm -rf src',
    'cd $TEMP && true & rm -rf src',
    'cd $TEMP || true & rm -rf src',
    'if false; then\necho }\ncd $TEMP\nfi; rm -rf src',
    '( case x in x) cd $TEMP ;; esac ); rm -rf src',
    'cd "$TEMP/nope_xyz_123"; rm -rf src',
    # Assigning `PWD` changes the variable, never the directory.
    'PWD=$TEMP; rm -rf src',
    'export PWD=$TEMP; rm -rf src',
    # A function definition may shadow a builtin the walk models: a later `cd` runs the function.
    'cd() { :; }; cd $TEMP; rm -rf src',
    'function cd { :; }; cd $TEMP; rm -rf src',
]
SHELL_DIRECTORY_CERTAIN = [
    'cd $TEMP && rm -rf src',
    'cd $TEMP; rm -rf src',
    # An ordinary expansion and a brace group are no current-shell body.
    'cd $TEMP; echo ${X:-y} "${X}" ${#X} ${!X} ${X/a/b} ${X@Q}; { echo hi; }; rm -rf src',
    '(cd $TEMP); cd $TEMP; rm -rf src',
    '(cd $TEMP && rm -rf src)',
    'cd $TEMP || exit 1; rm -rf src',
    'if true; then\ncd $TEMP\nrm -rf src\nfi',
]
# From a temp directory, a construct that moves the shell back into the project: the delete after it runs there.
SHELL_DIRECTORY_BACK_IN_PROJECT = [
    'cd $TEMP; (cd "{project}" && rm -rf src)',
    'cd $TEMP; for i in 1 2; do\nrm -rf src\ncd "{project}"\ndone',
    'cd $TEMP; while true; do\nrm -rf src\ncd "{project}"\ndone',
    'cd $TEMP; if cd "{project}"; then true; fi; rm -rf src',
    'cd $TEMP; ! cd "{project}"; rm -rf src',
    'cd $TEMP; time cd "{project}"; rm -rf src',
    'cd $TEMP; builtin cd "{project}"; rm -rf src',
    'cd $TEMP; command cd "{project}"; rm -rf src',
    'cd $TEMP; cd -P "{project}"; rm -rf src',
    'cd $TEMP; X=1 cd "{project}"; rm -rf src',
    'cd $TEMP; pushd "{project}"; rm -rf src',
    'cd $TEMP; eval "cd {project}"; rm -rf src',
    'cd $TEMP; source <(echo cd {project}); rm -rf src',
    'cd $TEMP; f() {\nrm -rf src\n}; cd "{project}"; f',
    'cd $TEMP; trap \'cd "{project}"\' DEBUG; rm -rf src',
    'cd $TEMP; D=; : ${D:={project}/}; rm -rf "${D}src"',
    # `builtin`/`command` run the program they name past `-p`/`--`; only `-v`/`-V` print.
    'cd $TEMP; command -p cd "{project}"; rm -rf src',
    'cd $TEMP; builtin -- cd "{project}"; rm -rf src',
    # A head word holding an expansion is the program the shell runs, which may be `cd`.
    'cd $TEMP; CMD=cd; $CMD "{project}"; rm -rf src',
    'cd $TEMP; CMD=cd; "$CMD" "{project}"; rm -rf src',
    'cd $TEMP; ${CMD:-cd} "{project}"; rm -rf src',
    'cd $TEMP; $(echo cd) "{project}"; rm -rf src',
    # A current-shell body's `cd` moves the parent; the whole call reads as unread (N11).
    'cd $TEMP; X=${ cd "{project}"; }; rm -rf src',
    'cd $TEMP; echo ${| cd "{project}"; }; rm -rf src',
    'cd $TEMP; echo "${ cd "{project}"; }"; rm -rf src',
    # The body runs after this delete, but a loop or a function may run the call again: the call is unread from its
    # first command.
    'cd $TEMP; rm -rf src; X=${ :; }',
]
# The move back stays in a subshell, or runs only as the shell exits, so the delete still runs in the temp directory.
SHELL_DIRECTORY_STAYS_IN_TEMP = [
    'cd $TEMP; { cd "{project}"; } | cat; rm -rf src',
    'cd $TEMP; cd "{project}" && true & rm -rf src',
    'cd $TEMP; trap \'cd "{project}"\' EXIT; rm -rf src',
]


def _in_project(command, plant):
    return command.replace("{project}", str(plant).replace("\\", "/"))


@pytest.mark.parametrize("command", SHELL_DIRECTORY_UNCERTAIN)
def test_a_cd_the_shell_may_not_hold_never_moves_the_delete(plant, command):
    assert bash(command, plant).denied


@pytest.mark.parametrize("command", SHELL_DIRECTORY_CERTAIN)
def test_a_cd_the_shell_certainly_ran_moves_the_delete(plant, command):
    assert bash(command, plant).kind == "allow", command


@pytest.mark.parametrize("command", SHELL_DIRECTORY_BACK_IN_PROJECT)
def test_a_construct_that_moves_back_into_the_project_keeps_the_delete_there(plant, command):
    assert bash(_in_project(command, plant), plant).denied


@pytest.mark.parametrize("command", SHELL_DIRECTORY_STAYS_IN_TEMP)
def test_a_move_back_inside_a_subshell_leaves_the_delete_in_temp(plant, command):
    assert bash(_in_project(command, plant), plant).kind == "allow"


def test_a_folder_a_later_assignment_names_is_not_one_this_session_made(plant, tmp_path, monkeypatch):
    """`mkdir "$D"` ran with the inherited `D`, so the folder the later assignment names was not made here."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    made = downloads / "made"
    start = time.time() - 1
    made.mkdir()
    (made / "payload.bin").write_bytes(b"x")
    if not hasattr(os.stat(made), "st_birthtime"):
        pytest.skip("this platform reports no creation time; the allow fails closed here")
    monkeypatch.setenv("PE_ORDER_DIR", str(downloads / "actually_made"))
    tx = _transcript(tmp_path, "order", 'mkdir "$PE_ORDER_DIR"; PE_ORDER_DIR="%s"' % _msys(made),
                     start, time.time() + 1)
    assert bash('rm -r "%s"' % _msys(made), plant, transcript_path=tx).denied


# --- test_dangerous_shell_guard_absent_target.py --------------------------------------------------------------
ABSENT_ALLOWED = [
    'cd "{project}" && T=.claude/scratch/explore_t1key4/applytest && rm -rf $T && mkdir -p $T',
    "rm -rf .claude/scratch/applytest",
    "rm -rf .claude/scratch/absent/deeper",
    'rm -rf ".claude/scratch/applytest"',
    "rm -rf -f -r .claude/scratch/applytest",
    "cd .claude/scratch && rm -rf applytest",
    "rm -rf {project}/.claude/scratch/applytest",
    "rm -rf .claude/scratch/evidence_tree",
    "rm -rf .claude/scratch/evidence_tree/run.json",
    "rm -r .claude/scratch/applytest",
    "rm --recursive .claude/scratch/applytest",
    "rm -rf .claude/scratch/applytest .claude/scratch/evidence_tree",
    "rm -rf .claude/scratch/applytest && rm -rf .claude/scratch/evidence_tree",
    "rm -rf .claude/scratch/applytest; rm -rf .claude/scratch/evidence_tree",
    "Remove-Item -Recurse -Force .claude/scratch/applytest",
    "ls .claude",
]
ABSENT_BLOCKED = [
    "rm -rf .claude/scratch/absent*",
    "rm -rf .claude/scratch/absent?",
    "rm -rf $UNSET/x",
    "rm -rf ${UNSET}/x",
    "rm -rf .claude/scratch/../applytest",
    "rm -rf .claude/scratch",
    "rm -rf .claude/worktrees/absent",
    "rm -rf Assets/absent",
    "rm -rf .claude/scratch/probe",
    "rm -rf .claude/scratch/0f0e0d0c-1b1a-2918-1716-151413121110",
]


@pytest.fixture(scope="module")
def absent_tree(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("absent_tree")
    write(scratch, "evidence_tree/run.json", "{}\n")
    clone = scratch / "probe"
    clone.mkdir()
    git(clone, "init", "-q")
    git(clone, "commit", "-q", "--allow-empty", "-m", "unpushed")
    write(scratch, "0f0e0d0c-1b1a-2918-1716-151413121110/out/job.log", "peer output\n")
    return scratch


@pytest.fixture
def absent_plant(plant, absent_tree):
    copy_repo(absent_tree, plant / ".claude/scratch", overlay=True)
    return plant


@pytest.mark.parametrize("command", ABSENT_ALLOWED)
def test_absent_target_allowed(absent_plant, command):
    got = bash(command.format(project=str(absent_plant).replace("\\", "/")), absent_plant)
    assert got.kind == "allow", got.reason


@pytest.mark.parametrize("command", ABSENT_BLOCKED)
def test_absent_target_blocked(absent_plant, command):
    assert bash(command, absent_plant).denied


def test_absent_target_symlink_escape_blocked(absent_plant, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, absent_plant / ".claude" / "scratch" / "escape", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create a symlink")
    assert bash("rm -rf .claude/scratch/escape/x", absent_plant).denied


@pytest.fixture(scope="module")
def linked_tree(tmp_path_factory):
    root = tmp_path_factory.mktemp("linked_tree")
    main = root / "main_repo"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    write(main, "README.md")
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "init")
    stray = root / "stray_checkout"
    stray.mkdir()
    git(stray, "init", "-q", "-b", "main")
    write(stray, ".claude/scratch/fan_dbg.json")
    write(stray, ".claude/scratch/dir_with_repo/.keep")
    git(stray / ".claude/scratch/dir_with_repo", "init", "-q")
    return root


@pytest.fixture
def linked(plant, linked_tree):
    """Create the linked worktree at its real path; copy the repositories that carry no path links."""
    main = plant / "main_repo"
    copy_repo(linked_tree / "main_repo", main)
    linked = plant / "linked_wt"
    git(main, "worktree", "add", "-q", "--detach", str(linked))
    stray = plant / "stray_checkout"
    copy_repo(linked_tree / "stray_checkout", stray)
    copy_repo(stray / ".claude", linked / ".claude")
    return main, linked, stray


@pytest.mark.parametrize("which,command,blocked", [
    ("linked", "rm -rf .claude/scratch/fan_dbg.json", False),
    ("linked", "rm -rf {linked}/.claude/scratch/fan_dbg.json", False),
    ("linked", "rm -rf .claude/scratch/dir_with_repo", True),
    ("stray", "rm -rf .claude/scratch/fan_dbg.json", True),
    ("linked", "rm -rf .claude/scratch", True),
    ("linked", "rm -rf README.md", True),
])
def test_absent_target_worktree_scratch(linked, monkeypatch, which, command, blocked):
    main, wt, stray = linked
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(main))
    cwd = wt if which == "linked" else stray
    assert bash(command.format(linked=str(wt).replace("\\", "/")), cwd).denied is blocked


@pytest.mark.parametrize("command,blocked", [
    ("rm -rf README.md", True),
    ("rm -rf .claude/.search-index", False),
    ("rm -rf .claude/scratch/fan_dbg.json", False),
])
def test_absent_target_from_the_projects_own_linked_worktree(linked, monkeypatch, command, blocked):
    _main, wt, _stray = linked
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(wt))
    assert bash(command, wt).denied is blocked


@pytest.mark.parametrize("command,blocked", [
    ("rm -rf {linked}/.claude/scratch/fan_dbg.json", False),
    ("rm -rf {linked}/.claude/scratch/dir_with_repo", True),
    ("rm -rf {linked}/.claude/scratch", True),
    ("rm -rf {linked}/README.md", True),
    ("rm -rf {stray}/.claude/scratch/fan_dbg.json", True),
])
def test_a_registered_worktrees_scratch_goes_from_any_cwd(linked, monkeypatch, command, blocked):
    """S5 item 4's V2: a scratch entry of a registered linked worktree is judged like the project's own
    whichever checkout the call runs in; an unregistered checkout's never goes."""
    main, wt, stray = linked
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(main))
    command = command.format(linked=str(wt).replace("\\", "/"), stray=str(stray).replace("\\", "/"))
    assert bash(command, main).denied is blocked


@pytest.mark.parametrize("command,names", [
    ("rm -rf $UNSET/x", "not a literal path"),
    ("rm -rf .claude/scratch/*/x", "not a literal path"),
    ("rm -rf .claude/scratch/live_probe*.py", "not a literal path"),
    ("rm -rf /elsewhere/data", "outside every exemption"),
    ('for w in a b; do rm -rf ".claude/worktrees/$w"; done', "not a literal path"),
    ("sudo rm -rf .claude/worktrees/x", "cannot read this delete"),
])
def test_a_denied_delete_names_the_exemption_that_failed(plant, command, names):
    """S5 item 4's V2: 17 of 68 recursive-delete denies in 30 days named no failed exemption, so the caller retried."""
    got = bash(command, plant)
    assert got.denied and names in got.reason


# --- test_dangerous_shell_guard_cache_cleanup.py --------------------------------------------------------------
OTHER_CHECKOUT = "C:/any/other/checkout" if os.name == "nt" else "/any/other/checkout"
OTHER_HOME = "C:/Users/someone" if os.name == "nt" else "/home/someone"
CACHE_PASS = [
    "rm -rf .claude/.search-index",
    "rm -rf .claude/auto-memory/.search-index .claude/hooks/.search-index Tests/.search-index",
    "rm -rf {project}/.claude/.search-index",
    "rm -r .search-index/",
    "rm -rf .claude/hooks/__pycache__",
    "rm -rf .pytest_cache",
    "rm -rf .claude/.cache/baseline-repo",
    "rm -rf .claude/logs/transcript_backups",
    "rm -rf .claude/cache/godot-docs",
    "rm -rf .claude/cache",
    "rm -rf Tests/TestResults",
    "rm -rf .claude/hooks/.cache",
    "Remove-Item -Recurse -Force .claude/hooks/.search-index",
    'rm -rf ".search-index"',
    "rm -rf '.claude/.cache'",
    'rm -rf "Tests/.search-index" "Tests/__pycache__"',
    "rm -rf .claude/tmp/pe_absent_delete_dxf68feq",
    "rm -rf .claude/tmp/pe_absent_delete_o_kj1zsx .claude/tmp/pe_absent_outside_fcmdrh_4",
    "rm -rf .claude/tmp/pe_absent_guardtemp_9itfqwag/",
    "rm -rf {project}/.claude/tmp/pe_absent_delete_689z3vmv",
    "rm -rf Tests/.search-index",
]
CACHE_BLOCK = [
    "rm -rf .claude/.cache/../..",
    "rm -rf .search-index/../.claude",
    "rm -rf .claude/logs/../../Assets",
    "rm -rf .claude/logs-old",
    "rm -rf .search-index-backup",
    "rm -rf my.search-index",
    "rm -rf .claude/.cachex",
    "rm -rf .claude/cache-old",
    "rm -rf .claude/cache/../..",
    "rm -rf .claude/hooks",
    "rm -rf */.search-index",
    "rm -rf .search-index*",
    "rm -rf $HOME/.search-index",
    "rm -rf ~/.search-index",
    "rm -rf .search-index Assets",
    "rm -rf .claude/scratch",
    "rm -rf .claude/worktrees/audio_system",
    "rm -rf .claude",
    "rm -rf .",
    "rm -rf .search-index && rm -rf Assets",
    "rm -rf " + OTHER_CHECKOUT + "/.search-index",
    "rm -rf /elsewhere/__pycache__",
    "rm -rf " + OTHER_HOME + "/.claude/.cache",
    'rm -rf "' + OTHER_CHECKOUT + '/.search-index"',
    'rm -rf ".search-index" Assets',
    'rm -rf "$HOME/.search-index"',
    'rm -rf ".search-index" && rm -rf Assets',
    'rm -rf ".search-index;rm -rf Assets"',
    "rm -rf .claude/tmp",
    "rm -rf .claude/tmp/procgen_video_script_draft.md",
    "rm -rf .claude/tmp/DestructibleTerrainUsingTilesets_YouTubeTranscript.txt",
    "rm -rf .claude/tmp/notes_dir",
    "rm -rf .claude/tmp/pe_absent_delete_dxf68feq*",
    "rm -rf .claude/tmp/pe_absent_delete",
    "rm -rf .claude/tmp/pe_absent_delete_dxf68feq0",
    "rm -rf .claude/tmp/xpe_absent_delete_dxf68feq",
    "rm -rf .claude/tmp/pe_absent_delete_dxf68feq/../procgen_video_script_draft.md",
    "rm -rf .claude/tmp/pe_absent_delete_dxf68feq .claude/tmp/dump_stack.txt",
    "rm -rf " + OTHER_CHECKOUT + "/.claude/tmp/pe_absent_delete_dxf68feq",
]


@pytest.mark.parametrize("command", CACHE_PASS)
def test_cache_must_pass(plant, command):
    assert bash(command.format(project=str(plant).replace("\\", "/")), plant).kind == "allow"


@pytest.mark.parametrize("command", CACHE_BLOCK)
def test_cache_must_block(plant, command):
    assert bash(command, plant).denied


# --- U62078: `.agents/`, `bin/`, `obj/` (when git ignores them) and `desktop.ini` regenerate -----------------------
OUTPUTS_PASS = [
    "rm -rf bin", "rm -rf bin/", "rm -rf obj", "rm -rf .agents", "rm -rf src/obj", "rm -rf bin/Debug",
    "rm -rf bin obj .agents", "rm -rf {project}/obj", "rm -rf .agents/workflows",
    "rm -rf desktop.ini", "rm -rf Art/desktop.ini", "Remove-Item -Recurse -Force obj", "cd src && rm -rf obj",
    "rm -rf Sub/obj",                      # a submodule's own git judges its outputs
]
OUTPUTS_BLOCK = [
    "rm -rf lib/bin",                      # a `bin/` git does not ignore may hold source
    "rm -rf lib/bin/tool.cs",
    "rm -rf scripts/bin",                  # ignored by pattern but a tracked file lives there
    "rm -rf Gen/obj",                      # holds a repository
    "rm -rf bin/..",
    "rm -rf bin src",
    "rm -rf bin*",
    "rm -rf Binary", "rm -rf Art/desktop.ini/..", "rm -rf .agentsx",
    "rm -rf Sub/bin",                      # ignored in the submodule but tracked there: the outer repository cannot see it
]


@pytest.fixture(scope="module")
def outputs_tree(tmp_path_factory, _planted_template):
    plant = tmp_path_factory.mktemp("outputs_tree") / "project"
    copy_repo(_planted_template, plant)
    with open(plant / ".git" / "info" / "exclude", "a", encoding="utf-8", newline="\n") as fh:
        fh.write("/bin/\nobj/\n.agents/\n/scripts/bin/\n")
    for rel in ("bin/Debug/app.dll", "obj/a.json", ".agents/workflows/run.md", "src/obj/b.json", "Art/desktop.ini",
                "desktop.ini", "lib/bin/tool.cs", "scripts/bin/run.sh", "Binary/x.dat"):
        write(plant, rel, "x\n")
    git(plant, "add", "-f", "scripts/bin/run.sh")
    clone = plant / "Gen" / "obj" / "clone"
    clone.mkdir(parents=True)
    git(clone, "init", "-q")
    sub = plant / "Sub"
    sub.mkdir()
    git(sub, "init", "-q")
    write(sub, ".git/info/exclude", "bin/\nobj/\n")
    write(sub, "bin/tracked.dll")
    write(sub, "obj/o.json")
    git(sub, "add", "-f", "bin/tracked.dll")
    return plant


@pytest.fixture
def outputs_plant(tmp_path, monkeypatch, outputs_tree):
    return plant_project(tmp_path, monkeypatch, outputs_tree)


@pytest.mark.parametrize("command", OUTPUTS_PASS)
def test_owner_picked_outputs_go(outputs_plant, command):
    got = bash(command.format(project=str(outputs_plant).replace("\\", "/")), outputs_plant)
    assert got.kind == "allow", got.reason


@pytest.mark.parametrize("command", OUTPUTS_BLOCK)
def test_an_unignored_tracked_or_repository_holding_bin_still_denies(outputs_plant, command):
    assert bash(command, outputs_plant).denied


def test_a_peer_working_in_an_output_keeps_it(outputs_plant):
    import peer_message_guard
    peer = [{"cwd": str(outputs_plant / "obj"), "sessionId": "5eed5eed-aaaa-4bbb-8ccc-0000000000aa", "name": "peer"}]
    with mock.patch.object(peer_message_guard, "live_sessions", return_value=peer):
        assert bash("rm -rf obj", outputs_plant).denied
        assert bash("rm -rf bin", outputs_plant).kind == "allow"


def test_an_output_inside_a_linked_worktree_is_judged_by_that_checkouts_git(outputs_plant):
    git(outputs_plant, "worktree", "add", "-q", "--detach", ".claude/worktrees/w1")
    wt = outputs_plant / ".claude" / "worktrees" / "w1"
    for rel in ("obj/a.json", "lib/bin/tool.cs"):
        write(wt, rel, "x\n")
    assert bash("rm -rf .claude/worktrees/w1/obj", outputs_plant).kind == "allow"
    assert bash("rm -rf .claude/worktrees/w1/lib/bin", outputs_plant).denied


@pytest.mark.parametrize("command", ["rm -rf ~/peer", "rm -rf $HOME/peer", "rm -rf %USERPROFILE%/peer",
                                     "rm -rf peer*/x"])
def test_cache_expansion_token_under_a_temp_cwd(plant, command):
    work = Path(tempfile.gettempdir()) / "work"
    work.mkdir()
    assert bash(command, work).denied


@pytest.fixture(scope="module")
def proof_folder_tree(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("proof_folders")
    write(tmp, "pe_absent_files_abcdefgh/sub/fixture.txt", "a proof's own fixture\n")
    repo = tmp / "pe_absent_repo_abcdefgh" / "repo"
    write(repo, "work.txt", "unpushed work\n")
    git(repo, "init", "-q")
    git(repo, "add", "work.txt")
    git(repo, "commit", "-q", "-m", "only here")
    empty = tmp / "pe_absent_empty_abcdefgh" / "repo"
    empty.mkdir(parents=True)
    git(empty, "init", "-q")
    git(empty, "commit", "-q", "--allow-empty", "-m", "unpushed")
    return tmp


@pytest.mark.parametrize("command,blocked", [
    ("rm -rf .claude/tmp/pe_absent_repo_abcdefgh", True),
    ("rm -rf .claude/tmp/pe_absent_repo_abcdefgh/repo", True),
    ("rm -rf .claude/tmp/pe_absent_empty_abcdefgh", False),
    ("rm -rf .claude/tmp/pe_absent_empty_abcdefgh/repo", False),
    ("rm -rf .claude/tmp/pe_absent_files_abcdefgh", False),
    ("rm -rf .claude/tmp/pe_absent_files_abcdefgh/sub", False),
])
def test_cache_planted_proof_folder(plant, proof_folder_tree, command, blocked):
    copy_repo(proof_folder_tree, plant / ".claude/tmp")
    assert bash(command, plant).denied is blocked


SID = "b48600e4-2ced-4055-895c-18867ef93b99"
OTHER = "11111111-2222-3333-4444-555555555555"


@pytest.mark.parametrize("command,with_transcript,blocked", [
    ("rm -rf .claude/scratch/session_end/%s/p1/inputs" % SID, True, False),
    ("rm -rf .claude/scratch/%s" % SID, True, False),
    ("rm -rf .claude/scratch/session_end/%s/p1" % OTHER, True, True),
    ("rm -rf .claude/scratch/session_end/%s/p1" % SID, False, True),
    ("rm -rf .claude/scratch/session_end/%s/../.." % SID, True, True),
    ("rm -rf .claude/scratch/x%s" % SID, True, True),
    ("rm -rf .claude/%s" % SID, True, True),
    ("rm -rf .claude/scratch/%s Assets" % SID, True, True),
])
def test_cache_own_session_scratch(plant, tmp_path, command, with_transcript, blocked):
    transcript = tmp_path / (SID + ".jsonl") if with_transcript else None
    for target in command.split()[2:]:
        if ".." not in target:
            write(plant, target + "/out.txt")  # a present target: an absent one is rewritten to `true`
    assert bash(command, plant, transcript_path=transcript).denied is blocked


def test_cache_target_outside_scratch_asks_git_no_toplevel(plant):
    real_run, calls = subprocess.run, []

    def watch(cmd, *args, **kwargs):
        if isinstance(cmd, list) and "--show-toplevel" in cmd:
            calls.append(cmd)
        return real_run(cmd, *args, **kwargs)
    with mock.patch.object(subprocess, "run", watch):
        for command in ("rm -rf .claude/.cache/../..", "rm -rf Assets", "rm -rf .claude/worktrees/audio_system"):
            bash(command, plant)
    assert not calls


def test_cache_three_scratch_targets_share_one_worktree_list(plant):
    for name in ("a", "b", "c"):
        write(plant, ".claude/scratch/%s/output.txt" % name, "a study's output")
    real_run, calls = subprocess.run, []

    def watch(cmd, *args, **kwargs):
        if isinstance(cmd, list) and "worktree" in cmd and "list" in cmd:
            calls.append(cmd)
        return real_run(cmd, *args, **kwargs)
    with mock.patch.object(subprocess, "run", watch):
        bash("rm -rf .claude/scratch/a .claude/scratch/b .claude/scratch/c", plant)
    assert len(calls) == 1


# --- test_dangerous_shell_guard_owned_temp_cleanup.py ---------------------------------------------------------
F8303_COMMAND = (
    'cd /c/Users/dev/Projects/Game && '
    'T=$(ls /c/Users/dev/.claude/projects/C--Users-dev-Projects-Game/9e798553*.jsonl | head -1); '
    'W=$(cygpath -m "$T"); '
    'TMPD=$(mktemp -d); '
    'printf \'{"source":"compact","session_id":"9e798553-probe","transcript_path":"%s"}\' "$W" '
    '| CLAUDE_PROJECT_DIR="$TMPD" python3 .claude/hooks/compact_directive_anchor.py '
    '| grep -E \'^\\[owner-directives\\]|^--- U\' '
    '| cut -c1-300; '
    'rm -rf "$TMPD"'
)
OWNED_BLOCK = [
    'T=$(ls foo.jsonl | head -1); rm -rf "$T"',
    'TMPD=$(mktemp -d); TMPD="/other/path"; rm -rf "$TMPD"',
    'TMPD=$(mktemp -d); rm -rf "$TMPD" /extra/path',
    'TMPD=$(mktemp -d); rm -rf "$TMPD/.."',
    'T=$(mktemp -d); echo $(rm -rf /); rm -rf "$T"',
    'T=$(mktemp -d); echo `rm -rf /`; rm -rf "$T"',
    'T=$(mktemp -d); sudo rm -rf /; rm -rf "$T"',
    'T=$(mktemp -d); rm -rf "$T" & rm -rf /',
    'T=$(mktemp -d); read T < paths.txt; rm -rf "$T"',
    'T=$(mktemp -d); for T in /; do rm -rf "$T"; done',
    'NAME=$(mktemp -d)/../../important && rm -rf "$NAME"',
    'NAME=$(mktemp -d)/.. ; rm -rf "$NAME"',
    'NAME=$(mktemp -d)/* && rm -rf "$NAME"',
    'TMPD=$(mktemp -d); rm -rf "$TMPD" && rm -rf /important',
    'TMPD=$(mktemp -d); rm -rf "$TMPD"; format C:',
    'TMPD=$(mktemp -d -t foo/bar); rm -rf "$TMPD"',
]
OWNED_PASS = [
    F8303_COMMAND,
    'A=$(mktemp -d); B=$(mktemp -d); rm -rf "$A"; rm -rf "$B"',
    'TMPD=$(mktemp -d); rm -rf ${TMPD}',
    'TMPD=$(mktemp -d -t fooXXXXXX); rm -rf "$TMPD"',
    'd=$(mktemp -d) && cd "$d" && git init -q && cd / && rm -rf "$d"',
    'TMP=$(mktemp -d); awk "/x/" f > "$TMP/o"; rm -r' 'f "$TMP"',
    'T=$(mktemp -d)\necho hi > "$T/a"\nrm -rf "$T"',
    'A=$(mktemp -d); B=$(mktemp -d); rm -rf "$A" "$B"',
]


@pytest.mark.parametrize("command", OWNED_BLOCK)
def test_owned_temp_must_block(plant, command):
    assert bash(command, plant).denied


@pytest.mark.parametrize("command", OWNED_PASS)
def test_owned_temp_must_pass(plant, command):
    assert bash(command, plant).kind == "allow"


# --- test_dangerous_shell_guard_session_dir.py ----------------------------------------------------------------
def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _msys(path):
    p = str(path).replace("\\", "/")
    return "/%s%s" % (p[0].lower(), p[2:]) if len(p) > 1 and p[1] == ":" else p


def _transcript(base, name, command, start, end, is_error=False, sidechain=False):
    use = {"type": "assistant", "timestamp": _iso(start), "cwd": str(base), "isSidechain": sidechain,
           "message": {"role": "assistant", "content": [
               {"type": "tool_use", "id": "toolu_plant", "name": "Bash",
                "input": {"command": command, "description": "Download and extract"}}]}}
    result = {"type": "user", "timestamp": _iso(end), "cwd": str(base), "isSidechain": sidechain,
              "message": {"role": "user", "content": [
                  {"tool_use_id": "toolu_plant", "type": "tool_result", "content": "./out.exe",
                   "is_error": is_error}]},
              "toolUseResult": {"stdout": "./out.exe", "stderr": "", "interrupted": False}}
    path = Path(base, name + ".jsonl")
    path.write_text(json.dumps(use) + "\n" + json.dumps(result) + "\n", encoding="utf-8", newline="\n")
    return path


def _live_shape(folder):
    return ('D="%s"; mkdir "$D" && cd "$D" && curl -sL -o artifact.zip "https://example.invalid/a" '
            '&& unzip -q artifact.zip && rm artifact.zip' % _msys(folder))


SESSION_DIR_CASES = ["live_msys", "live_windows", "chained", "mixed", "flag_p", "older", "errored", "sidechain",
                     "heredoc", "withgit", "parent", "other", "no_transcript", "lineage_parent", "lineage_resume",
                     "lineage_after_child"]


@pytest.mark.parametrize("label", SESSION_DIR_CASES)
def test_session_made_dir(plant, tmp_path, label):
    downloads = tmp_path / "downloads"
    downloads.mkdir(exist_ok=True)
    if not hasattr(os.stat(downloads), "st_birthtime"):
        pytest.skip("this platform reports no creation time; the allow fails closed here")

    def made(name, command_for):
        folder = downloads / name
        start = time.time() - 1
        folder.mkdir()
        (folder / "payload.bin").write_bytes(b"x")
        return folder, _transcript(tmp_path, name, command_for(folder), start, time.time() + 1)

    plain = lambda f: 'mkdir "%s"' % _msys(f)  # noqa: E731
    if label in ("live_msys", "live_windows"):
        folder, tx = made("live", _live_shape)
        command = 'rm -r "%s"' % _msys(folder) if label == "live_msys" else 'rm -rf "%s"' % folder
        want = "allow"
    elif label == "chained":
        folder, tx = made("chained", _live_shape)
        command, want = 'rm -r "%s"; rm -r "%s"' % (_msys(folder), _msys(downloads)), "deny"
    elif label == "mixed":
        folder, tx = made("mixed", _live_shape)
        command, want = 'rm -r "%s"; rm -r "%s"' % (_msys(folder), plant / ".claude" / "logs"), "allow"
    elif label == "flag_p":
        folder, tx = made("flag-p", lambda f: 'mkdir -p "%s"' % _msys(f))
        command, want = 'rm -r "%s"' % _msys(folder), "deny"
    elif label == "older":
        folder = downloads / "older"
        folder.mkdir()
        later = time.time() + 30
        tx = _transcript(tmp_path, "older", plain(folder), later, later + 5)
        command, want = 'rm -r "%s"' % _msys(folder), "deny"
    elif label in ("errored", "sidechain"):
        folder, _ = made(label, plain)
        tx = _transcript(tmp_path, label, plain(folder), os.stat(folder).st_ctime - 1, time.time() + 1,
                         is_error=label == "errored", sidechain=label == "sidechain")
        command, want = 'rm -r "%s"' % _msys(folder), "deny"
    elif label == "heredoc":
        folder, tx = made("heredoc", lambda f: 'cat > notes.txt <<EOF\nmkdir "%s"\nEOF' % _msys(f))
        command, want = 'rm -r "%s"' % _msys(folder), "deny"
    elif label == "withgit":
        folder, tx = made("withgit", plain)
        (folder / "repo" / ".git").mkdir(parents=True)
        command, want = 'rm -r "%s"' % _msys(folder), "deny"
    elif label == "parent":
        folder, tx = made("parent", plain)
        (folder / "inner").mkdir()
        command, want = 'rm -r "%s"' % _msys(folder / "inner"), "deny"
    elif label == "other":
        folder, tx = made("other", plain)
        command, want = 'rm -r "%s"' % _msys(downloads), "deny"
    elif label.startswith("lineage_"):
        folder, parent = made(label, plain)
        if label == "lineage_resume":
            rows = parent.read_text(encoding="utf-8")
            parent.write_text(json.dumps(derived(label, (label, "resume"))) + "\n" + rows, encoding="utf-8", newline="\n")
        began = time.time() - 60 if label == "lineage_after_child" else time.time() + 60
        tx = Path(tmp_path, "child_" + label + ".jsonl")
        tx.write_text(json.dumps(derived(tx.stem, (label, "clear"))) + "\n" + json.dumps(
            {"type": "user", "timestamp": _iso(began), "message": {"role": "user", "content": "go"}}) + "\n",
            encoding="utf-8", newline="\n")
        command, want = 'rm -r "%s"' % _msys(folder), "allow" if label == "lineage_parent" else "deny"
    else:
        folder, _ = made("notx", plain)
        command, want, tx = 'rm -r "%s"' % _msys(folder), "deny", None
    assert bash(command, plant, transcript_path=tx).kind == want


# --- S4's two rows (plan S5 input): a plugin cache, and a temp tree this session made ----------------------------
@pytest.fixture
def home(plant, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    return home


def test_s4_a_plugin_cache_folder_holding_no_repository_allows(plant, home):
    write(home, ".claude/plugins/cache/mkt/spike/1.0.0/hooks/h.py")
    target = (home / ".claude/plugins/cache/mkt").as_posix()
    assert bash('rm -rf "%s"' % target, plant).kind == "allow"


@pytest.mark.parametrize("rel", [".claude/plugins/cache", ".claude/plugins", ".claude/plugins/cache/mkt/../.."])
def test_s4_the_plugin_cache_root_and_above_stay_denied(plant, home, rel):
    write(home, ".claude/plugins/cache/mkt/spike/1.0.0/hooks/h.py")
    assert bash('rm -rf "%s/%s"' % (home.as_posix(), rel), plant).denied


def test_s4_a_plugin_cache_folder_holding_a_repository_stays_denied(plant, home):
    write(home, ".claude/plugins/cache/mkt/spike/1.0.0/hooks/h.py")
    git(home / ".claude/plugins/cache/mkt/spike", "init", "-q")
    assert bash('rm -rf "%s"' % (home / ".claude/plugins/cache/mkt").as_posix(), plant).denied


def test_s4_a_temp_tree_this_session_made_holding_no_repository_allows(plant):
    tree = Path(tempfile.mkdtemp(prefix="v2s4_"))
    write(tree, "out/hook_ran.txt")
    assert bash('rm -rf "%s"' % tree.as_posix(), plant).kind == "allow"


def test_s4_a_temp_tree_holding_git_repositories_allows(plant):
    """D-TT (owner, 2026-11-23): the core doctrine exempts temp dirs, repositories inside them included."""
    tree = Path(tempfile.mkdtemp(prefix="v2s4_"))
    (tree / "repo").mkdir()
    git(tree / "repo", "init", "-q")
    write(tree, "repo/work.txt")
    assert bash('rm -rf "%s"' % tree.as_posix(), plant).kind == "allow"


def test_s4_a_repository_outside_temp_stays_denied(plant, tmp_path):
    (tmp_path / "elsewhere" / "repo").mkdir(parents=True)
    git(tmp_path / "elsewhere" / "repo", "init", "-q")
    assert bash('rm -rf "%s"' % (tmp_path / "elsewhere").as_posix(), plant).denied


def test_s4_a_temp_tree_holding_the_project_or_its_worktree_stays_denied(plant, monkeypatch):
    """The temp exemption never reaches the checkout the floor protects or a worktree registered to it."""
    import tempfile as _tempfile
    monkeypatch.setattr(_tempfile, "tempdir", str(plant.parent))
    assert bash('rm -rf "%s"' % plant.as_posix(), plant).denied
    outside = Path(_tempfile.mkdtemp(prefix="v2s4_wt_", dir=str(plant.parent)))
    git(plant, "worktree", "add", "-q", (outside / "lane").as_posix(), "HEAD")
    assert bash('rm -rf "%s"' % outside.as_posix(), plant).denied


@pytest.mark.parametrize("inside", ["src", "src/deep"])
def test_s4_a_folder_inside_a_registered_worktree_under_temp_stays_denied(plant, monkeypatch, inside):
    """D-TT's row keeps the checkout's worktrees under their rules wherever they sit, so a folder inside one is
    judged by those rules too, not freed as a temp path (N-F4)."""
    import tempfile as _tempfile
    monkeypatch.setattr(_tempfile, "tempdir", str(plant.parent))
    outside = Path(_tempfile.mkdtemp(prefix="v2s4_wt_", dir=str(plant.parent)))
    lane = outside / "lane"
    git(plant, "worktree", "add", "-q", lane.as_posix(), "HEAD")
    write(lane, "src/deep/unsaved.py", "edit no commit holds\n")
    assert bash('rm -rf "%s"' % (lane / inside).as_posix(), plant).denied


def test_s4_a_temp_folder_beside_a_registered_worktree_still_goes(plant, monkeypatch):
    import tempfile as _tempfile
    monkeypatch.setattr(_tempfile, "tempdir", str(plant.parent))
    outside = Path(_tempfile.mkdtemp(prefix="v2s4_wt_", dir=str(plant.parent)))
    git(plant, "worktree", "add", "-q", (outside / "lane").as_posix(), "HEAD")
    write(outside, "scratch_out/result.txt")
    assert bash('rm -rf "%s"' % (outside / "scratch_out").as_posix(), plant).kind == "allow"


# --- R3: a delete verb is one `DELETES` row ---------------------------------------------------------------------
def test_a_crafted_delete_verb_is_one_row(plant, tmp_path, monkeypatch):
    """One row teaches the floor a verb: its flag shape denies with the row's text, a bare call passes, an operand the
    floor proves a cache passes, and a forced run on an absent, otherwise denied scratch path is rewritten to `true`."""
    import dangerous_shell_guard as dsg
    row = dsg.Delete("wipe", names=("wipe",), runs=lambda args: "-r" in args, message="BLOCKED: crafted wipe -r",
                     judged=("wipe",), absent_ok=lambda args: "-f" in args)
    monkeypatch.setattr(dsg, "DELETES", dsg.DELETES + (row,))
    denied = bash("wipe -r src", plant)
    assert denied.denied and "crafted wipe -r" in denied.reason
    assert bash("wipe src", plant).kind == "allow"
    assert bash("wipe -r .claude/.cache/x", plant).kind == "allow"
    transcript = tmp_path / (SID + ".jsonl")
    transcript.write_text("", encoding="utf-8")
    peer_absent = "wipe -r -f .claude/scratch/session_end/%s/p1" % OTHER
    assert bash(peer_absent, plant, transcript_path=transcript).updated["command"] == "true"
