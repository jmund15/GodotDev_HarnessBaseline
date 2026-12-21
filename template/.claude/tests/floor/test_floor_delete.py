"""Recursive delete and drive format: every case of the five `test_dangerous_shell_guard_*` proofs as a row.

Ported from the game project's origin/main and the second consumer's main (the five files are byte-identical but for
`rm_scope`, whose second-consumer copy holds a subset of these rows). Each row runs through `pre_bash_dispatch.decide`; the
"channel" rows that spawned the hook are in-process rows here, and `test_floor_entry.py` holds the one spawned
case per entry point.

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

import _delete_rule
import pre_bash_dispatch

from _hook_call import copy_repo
from case import bash, derived
from conftest import git, plant_project, write

# --- test_dangerous_shell_guard_rm_scope.py -------------------------------------------------------------------
RM_SCOPE_BLOCK = [
    'W=$(python3 w.py); cd {temp}; rm -rf mut1',  # control: a body may remove {temp}, so the cd may fail
    'echo "$(rm -rf src)"',
    'echo "x `rm -rf src` y"',
    "echo $'\\'' ; rm -rf src",
    'echo "$(case x in a) rm -rf src;; esac)"',
    "echo $(( $(rm -rf src) + 1 ))",
    "echo $((rm -rf src) )",
    'echo "$(echo "${X:-")"}"; rm -rf src)"',
    # bash 5.3 runs the body of `${ cmd; }` and `${| cmd; }` in the current shell.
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
    # the program word and the mode flags are read as bash passes them, so a held name runs the same row.
    "RM=rm; $RM -rf src",
    "RM=rm; F=-rf; $RM $F src",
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
    # every spelling rm, cmd and a launcher accept, judged from the parsed words.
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
    # `find -delete` is a recursive delete by another verb.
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
# Remove-Item and its aliases with `-Recurse` spelled by any prefix, on the PowerShell tool.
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
    # an absolute temp target names its own directory, whatever a body did to the shell's
    'W=$(cygpath -m {temp}) && rm -rf {temp}/mut1', 'W=$(python3 w.py) && rm -rf {temp}/mut1',
    # a body runs in a child shell: it never moves the shell, as the same program at the top level does not (fx-wtfix)
    'cd {temp} && W=$(python3 w.py) && rm -rf mut1',
    # a body running a program a grammar row reads in full and proves writes nothing
    'cd {temp} && D=mut1 && W=$(sort f | comm -12 - <(sort g)) && rm -rf "$D"',
    "rm -rf .claude/scratch/ladder_audit/fanout && echo ok",
    "P=.claude/scratch/recompact_probe; rm -rf $P/out",
    'R="."; rm -rf "$R/.claude/scratch/commitmsg"',
    'Remove-Item -Recurse -Force ".claude/scratch/old_probe" -Confirm:$false',
    "rm -rf .claude/scratch/fmt_test/*",
    'echo "a $(grep -c \'"rm -rf src\' f) b"',
    "cat > brief.md <<'EOF'\ntry: find . -exec rm -r {} +\nEOF\necho done",
    "rm -f a.txt",
    "RM=rm; $RM -f a.txt",  # a held name is the same non-recursive `rm`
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
# The deny and its citation carry, in process, for these.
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


# A delete is judged where the shell runs it. A path that only looks like a cmd switch run (`/tmp/sub`)
# is no `/s`, and a word a reading program takes as data (a search pattern, a git log argument, an echo) runs
# nothing; every runner position (sudo, xargs, find -exec, a program the floor does not know) stays judged.
ARGUMENT_POSITION_PASS = [
    # a shell that only reads its program (`bash -n`) runs no heredoc it is fed
    "bash -n <<'EOF'\nrm -rf /important\nEOF",
    # F1: an option's value word before `-n` is still a dry run
    "echo 'rm -rf /important' > s.sh; bash -o pipefail -n s.sh", "bash -O extglob -n <<'EOF'\nrm -rf /important\nEOF",
    "rmdir /tmp/sub", "rmdir /c/Users/dev/proj/scripts", "rd /tmp/src", "rg del /src/foo",
    "rg -n del /s/q", "git log --pretty format C:/foo", "git grep -n del -- /s", "echo rm -rf /c/Users/x",
    "printf 'x' rm -rf /important", "grep -n format C:/notes.txt", "sudo echo rm -rf /important",
    # a git subcommand the owner bounds reads its words as data; the code it runs is read as a body
    "git show-ref rm -rf /important", "git rebase -x 'echo rm -rf /important' HEAD~1",
    # only the segment's program word is a git call: a `git` another program takes as data runs no code
    "echo git rebase -x 'rm -rf /important'", "printf '%s' git rebase -x 'rm -rf x'",
    "grep -n git x | head -1; echo git -c alias.z='!rm -rf /important' z",
]
ARGUMENT_POSITION_BLOCK = [
    "rmdir /s /q C:/x", "rd /S C:/x", "rmdir //s //q C:/x", "del /F/S/Q C:/x", "del /A:H /S C:/x",
    "cmd //c rmdir //s //q C:/x", "rg foo; del /s C:/x", "echo x | xargs rm -rf /important",
    "sudo rm -rf /important", "find /important -exec rm -rf {} +", "git submodule foreach rm -rf /important",
    "my_runner rm -rf /important", "format C:", "time -p rm -rf /important", "echo ok && rm -rf /important",
    "echo rm -rf /c/Users/dev/Game_Dev | bash", "echo rd /s /q C:\\Users\\dev | cmd",
    # the code a git call runs (`_git_options.code`) is a body the floor reads as it reads a `bash -c` body
    "git rebase -x 'rm -rf /important' HEAD~1", "git submodule foreach 'rm -rf /important'",
    "git -c alias.z='!rm -rf /important' z", "git filter-branch --tree-filter 'rm -rf /important' HEAD",
    "git difftool -y -x 'rm -rf /important' HEAD~1", "GIT_EDITOR='rm -rf /important' git commit",
    "git bisect run sh -c 'rm -rf /important'", "git z rm -rf /important",
    "sudo git rebase -x 'rm -rf /important' HEAD~1", "timeout 60 git rebase -x 'rm -rf /important' HEAD~1",
    "FOO=1 git rebase -x 'rm -rf /important' HEAD~1", "echo x | xargs git rebase -x 'rm -rf /important'",
    # the code a command holds is one production (`_shell_code`): a file it writes that a shell, git or python then
    # runs, stdin a shell reads, and a Python launch are bodies the floor reads as it reads a `bash -c` body
    "echo 'rm -rf /important' > s.sh; bash s.sh", "echo 'rm -rf /important' > s.sh; . ./s.sh",
    "echo 'rm -rf /important' > s.sh; ./s.sh", "echo 'rm -rf /important' > s.sh; bash < s.sh",
    "printf 'rm -rf /important\\n' > s.sh; cat s.sh | bash", "bash <<< 'rm -rf /important'",
    "echo 'rm -rf /important' > .git/hooks/pre-commit; git commit -m x",
    "echo 'rm -rf /important' > s.sh; git rebase -x 'bash s.sh' HEAD~1",
    "printf '[core]\\n\\teditor = rm -rf /important\\n' > c; GIT_CONFIG_GLOBAL=c git commit",
    "python3 -c \"import os; os.system('rm -rf /important')\"",
]


def test_each_dispatch_reads_the_environment_it_runs_with(plant, monkeypatch):
    """The resolved reading that discovers a delete comes from the environment and the filesystem, so it
    lives one payload. A later dispatch of the same command and cwd under another environment reads afresh: with
    `RM=echo` the call deletes nothing, with `RM=rm` it is the delete `rm -rf /important` is."""
    command = "$RM -rf /important"
    monkeypatch.setenv("RM", "echo")
    assert bash(command, plant).kind == "allow"
    monkeypatch.setenv("RM", "rm")
    assert bash(command, plant).denied


@pytest.mark.parametrize("command", ARGUMENT_POSITION_PASS)
def test_a_word_in_argument_position_or_a_path_like_a_switch_deletes_nothing(plant, command):
    assert bash(command, plant).kind == "allow", bash(command, plant).reason[:200]


@pytest.mark.parametrize("command", ARGUMENT_POSITION_BLOCK)
def test_a_delete_in_any_runner_position_stays_denied(plant, command):
    assert bash(command, plant).denied


def test_a_cd_into_a_directory_an_earlier_command_removes_is_not_certain(plant):
    """A `;`-joined cd into a path an earlier command of the same call removed fails, so the delete after it runs in
    the project: the end-to-end row for a removal before a `cd`. The directory the walk holds after each remover,
    unread command and substitution form is asserted in `test_shell_walk.py`."""
    parent = Path(tempfile.gettempdir(), "removal_parent")  # the guard's temp root, where a tree delete is provable
    gone = parent / "gone"
    gone.mkdir(parents=True)
    body = gone.as_posix().replace("\\", "/")
    assert bash('rm -rf "%s"; cd "%s"; rm -rf src' % (body, body), plant).denied
    # A command that only creates the directory keeps the cd certain: the must-allow side of the same rule.
    assert bash('mkdir -p "%s"; cd "%s"; rm -rf src' % (body, body), plant).kind == "allow"


# The walk's directory and values after each of these forms are asserted in `test_shell_walk.py`; the rows below are
# the end-to-end row of each effect kind, so a form the walk reads right but the guard no longer acts on still fails.
@pytest.fixture
def removal_target(plant):
    parent = Path(tempfile.gettempdir(), "removal_parent")
    gone = parent / "gone"
    gone.mkdir(parents=True)
    return gone.as_posix(), parent.as_posix()


def test_a_remover_in_a_substitution_makes_every_cd_uncertain(plant, removal_target):
    body, top = removal_target
    command = 'echo $(mv "%s" "%s/m")\ncd "%s"; rm -rf src' % (body, top, body)
    assert bash(command, plant).denied, command


def test_a_remover_in_a_body_the_call_never_runs_leaves_the_cd_certain(plant, removal_target):
    """A function definition runs nothing: bash runs its body only at a call, and a call of the name is read as
    unread code as a whole, so a remover in an uncalled definition reaches no `cd` of the call."""
    body, top = removal_target
    command = 'f() { echo $(mv "%s" "%s/m"); }\ncd "%s"; rm -rf src' % (body, top, body)
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


def test_an_inert_body_in_a_substitution_keeps_the_cd_certain(plant, removal_target):
    body, _top = removal_target
    command = 'echo $(echo hi)\ncd "%s"; rm -rf src' % body
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


def test_a_function_the_call_defined_is_no_inert_body(plant, removal_target):
    """A function the call defines runs its own body wherever its name is called, a substitution body included."""
    body, top = removal_target
    command = 'echo() { mv "%s" "%s/m"; }; X=$(echo); cd "%s"; rm -rf src' % (body, top, body)
    assert bash(command, plant).denied, command


def test_an_eval_the_walk_cannot_read_makes_every_later_cd_uncertain(plant, removal_target, monkeypatch):
    """An `eval` of anything but literal words may run a remover the walk never reads, so a later move is uncertain."""
    body, _top = removal_target
    monkeypatch.delenv("PE_EVAL_CODE", raising=False)
    assert bash('eval "$PE_EVAL_CODE"; cd "%s"; rm -rf src' % body, plant).denied


def test_a_literal_eval_of_inert_words_keeps_the_cd_certain(plant, removal_target):
    body, _top = removal_target
    command = "eval 'echo hi'; cd \"%s\"; rm -rf src" % body
    assert bash(command, plant).kind == "allow", command


def test_a_remover_in_a_loop_body_makes_every_cd_in_it_uncertain(plant, removal_target):
    """The body runs again after its own last command, so a move or remove anywhere in it precedes every `cd` in it."""
    body, top = removal_target
    command = 'for i in 1 2; do cd "%s"; rm -rf src; mv "%s" "%s/m"; done' % (body, body, top)
    assert bash(command, plant).denied, command


def test_a_pure_reader_before_a_cd_keeps_it_certain(plant, removal_target):
    body, _top = removal_target
    assert bash('cat f; cd "%s"; rm -rf src' % body, plant).kind == "allow"


def test_a_command_with_a_write_or_exec_form_before_a_cd_leaves_it_uncertain(plant, removal_target):
    body, _top = removal_target
    assert bash('sed -i s/a/b/ f; cd "%s"; rm -rf src' % body, plant).denied


def test_a_call_that_sets_path_trusts_no_reader_by_name(plant, removal_target):
    """A PATH the call sets may resolve a trusted reader's name to any program."""
    body, top = removal_target
    assert bash('PATH="%s:$PATH"; cat f; cd "%s"; rm -rf src' % (top, body), plant).denied


def test_a_call_that_only_mentions_path_keeps_the_cd_certain(plant, removal_target):
    body, _top = removal_target
    assert bash('echo "the PATH is long"; cd "%s"; rm -rf src' % body, plant).kind == "allow"


# The relative `.claude` is a directory the planted project holds, so `rm -rf scratch/x` is inside the project when
# the `cd` is certain.
def test_a_call_that_sets_cdpath_leaves_a_relative_cd_uncertain(plant):
    assert bash("CDPATH=/elsewhere; cd .claude; rm -rf scratch/x", plant).denied


def test_a_call_that_only_mentions_cdpath_keeps_a_relative_cd_certain(plant):
    decision = bash('echo "the CDPATH is long"; cd .claude; rm -rf scratch/x', plant)
    assert decision.kind == "allow", decision.reason[:300]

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


def test_rm_scope_deny_names_the_next_step_where_no_check_runs(plant):
    """A delete the floor sees no loss in denies where no consent check runs, and its next step is the dispatcher."""
    got = bash("rm -rf /important", plant)
    assert got.denied and "dispatcher" in got.reason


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
# subshell never hands back. The value the walk holds at each form is asserted in `test_shell_walk.py`.
def test_a_use_before_its_assignment_reads_the_inherited_value(plant, monkeypatch):
    monkeypatch.setenv("PE_ORDER_BASE", str(plant).replace("\\", "/"))  # a recursive delete here is blocked
    scratch = str(plant / ".claude" / "scratch" / "order_probe").replace("\\", "/")
    command = 'rm -rf "$PE_ORDER_BASE/order_probe"; PE_ORDER_BASE=%s' % scratch
    assert bash(command, plant).denied


def test_an_assignment_before_its_use_still_reads_it(plant, monkeypatch):
    monkeypatch.setenv("PE_ORDER_BASE", str(plant).replace("\\", "/"))
    scratch = str(plant / ".claude" / "scratch").replace("\\", "/")
    for command in ('PE_ORDER_BASE="%s"; rm -rf "$PE_ORDER_BASE/order_probe"',
                    'PE_ORDER_BASE="%s" && rm -rf "$PE_ORDER_BASE/order_probe"',
                    # `false` always fails, so the `||` alternative always runs; the assignment is certain.
                    'false || PE_ORDER_BASE="%s"; rm -rf "$PE_ORDER_BASE/order_probe"'):
        assert bash(command % scratch, plant).kind == "allow", command


# A `cd` moves the shell's directory only in the shell that runs it, and only when it runs and succeeds: a pipeline
# stage, a background list, a parenthesised group and a skipped branch hand none back. The directory the walk holds
# after each form is asserted in `test_shell_walk.py`; one end-to-end row of each kind stays here.
def _in_project(command, plant):
    return command.replace("{project}", str(plant).replace("\\", "/"))


def test_a_cd_the_shell_may_not_hold_never_moves_the_delete(plant):
    assert bash(_in_project('cd $TEMP | cat; rm -rf .claude/hooks', plant), plant).denied


def test_a_cd_the_shell_certainly_ran_moves_the_delete(plant):
    assert bash('cd $TEMP && rm -rf src', plant).kind == "allow"


def test_a_construct_that_moves_back_into_the_project_keeps_the_delete_there(plant):
    assert bash(_in_project('cd $TEMP; (cd "{project}" && rm -rf src)', plant), plant).denied


def test_a_move_back_inside_a_subshell_leaves_the_delete_in_temp(plant):
    assert bash(_in_project('cd $TEMP; { cd "{project}"; } | cat; rm -rf src', plant), plant).kind == "allow"


@pytest.fixture
def spaced_temp(plant):
    """A temp directory whose name holds a space, with a `src` inside it, so a quoted reading would allow."""
    box = Path(tempfile.mkdtemp(prefix="pe_split_")) / "a b"
    (box / "src").mkdir(parents=True)
    return box.as_posix()


# Bash splits an unquoted expansion's value at IFS characters and globs each field, and brace-expands an unquoted
# word: the word a reader would see as one path is several, or none.
@pytest.mark.parametrize("form", [
    'X="{box}"; cd $X; rm -rf src',  # `cd` gets two operands and fails; the delete runs in the project
    'X="{box}/x {project}/src"; rm -rf $X',  # two targets, one the project's `src`
    'IFS=/; X="{box}"; cd $X; rm -rf src',  # split at `/`
    'rm -rf {box}/{{x,..}}',  # a brace expansion names the temp box's parent
], ids=["N5", "N6", "N7", "brace"])
def test_a_word_bash_splits_or_expands_is_no_one_path(plant, spaced_temp, form):
    box = spaced_temp if "IFS" not in form and "brace" not in form else str(Path(spaced_temp).parent.as_posix())
    command = form.format(box=box, project=str(plant).replace("\\", "/"))
    assert bash(command, plant).denied, command


def test_a_quoted_expansion_stays_one_path(plant, spaced_temp):
    assert bash('X="%s"; cd "$X"; rm -rf src' % spaced_temp, plant).kind == "allow"
    assert bash('X="%s/src"; rm -rf "$X"' % spaced_temp, plant).kind == "allow"


def test_a_flagless_mkdir_of_a_split_value_names_no_folder(plant, spaced_temp):
    import dangerous_shell_guard as dsg
    assert dsg._mkdir_targets('X="%s/n"; mkdir $X' % spaced_temp, str(plant)) == []
    assert dsg._mkdir_targets('X="%s/n"; mkdir "$X"' % spaced_temp, str(plant)) != []


def test_a_read_tilde_names_the_literal_directory_not_home(plant):
    """A reading that still carries a `~` is the directory named `~` under the shell's cwd, so the delete
    reader judges that path and drops its leading-`~` rejection; a quoted `~` and a held quoted one read alike."""
    import dangerous_shell_guard as dsg
    literal = dsg._delete_targets("rm -rf '~/src'", str(plant))
    held = dsg._delete_targets("X='~/src'; rm -rf \"$X\"", str(plant))
    assert literal == [("~/src", "~/src", str(plant))]
    assert held == [("$X", "~/src", str(plant))]
    assert bash("X='~/src'; rm -rf \"$X\"", plant).denied  # the literal path is no exemption the fact list proves


# Code a command installs or reads from a value, a builtin row that moves and removes nothing, and a child
# shell's removal. The directory the walk holds after each form is asserted in `test_shell_walk.py`; one
# end-to-end row of each kind stays here. `{b}` is a temp directory a `cd` names, `{t}` its parent, `{p}` the project.
def _s4_form(form, removal_target, plant):
    body, top = removal_target
    return form.format(b=body, t=top, p=str(plant).replace("\\", "/"))


def test_code_a_command_installs_from_a_value_leaves_the_cd_uncertain(plant, removal_target):
    command = _s4_form('alias cd=:\ncd "{b}" && rm -rf src', removal_target, plant)
    assert bash(command, plant).denied, command


def test_a_builtin_row_that_moves_and_removes_nothing_keeps_the_cd_certain(plant, removal_target):
    command = _s4_form('set -euo pipefail; cd "{b}"; rm -rf src', removal_target, plant)
    decision = bash(command, plant)
    assert decision.kind == "allow", (command, decision.reason[:300])


def test_the_form_of_a_trusted_row_that_runs_code_still_denies(plant, removal_target):
    assert bash(_s4_form('set -x; cd "{b}"; rm -rf src', removal_target, plant), plant).denied


@pytest.mark.parametrize("form", ['( mv "{b}" "{t}/m" ); cd "{b}"; rm -rf src',
                                  '{{ cd "{b}"; rm -rf src; }} | mv "{b}" "{t}/m"',
                                  '{{ cd "{b}"; rm -rf src; }} & mv "{b}" "{t}/m"'],
                         ids=["child_shell", "pipeline_sibling", "job"])
def test_a_sibling_or_child_shell_removal_reaches_every_later_cd(plant, removal_target, form):
    assert bash(_s4_form(form, removal_target, plant), plant).denied


def test_a_function_the_call_never_calls_poisons_nothing(plant, removal_target):
    """A definition runs nothing, so neither the values nor the directory its body sets are dropped. A call of
    a name the call defines is unread instead, so no later `cd` there is certain."""
    body, _top = removal_target
    assert bash('f() { cd "%s"; }; cd "%s"; rm -rf src' % (body, body), plant).kind == "allow"
    assert bash('f() { :; }; f; cd "%s"; rm -rf src' % body, plant).denied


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
    "rm -rf .claude/scratch/applytest -- -keep_me",
    "rm -r .claude/scratch/applytest -- -f",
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
    """A scratch entry of a registered linked worktree is judged like the project's own
    whichever checkout the call runs in; an unregistered checkout's never goes."""
    main, wt, stray = linked
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(main))
    command = command.format(linked=str(wt).replace("\\", "/"), stray=str(stray).replace("\\", "/"))
    assert bash(command, main).denied is blocked


@pytest.mark.parametrize("command,names", [
    ("rm -rf $UNSET/x", "not a literal path"),
    ("rm -rf .claude/scratch/*/x", "not a literal path"),
    ("rm -rf .claude/scratch/live_probe*.py", "not a literal path"),
    ("rm -rf /elsewhere/data", "no repository holds"),
    ('for w in a b; do rm -rf ".claude/worktrees/$w"; done', "not a literal path"),
    ("sudo rm -rf .claude/worktrees/x", "cannot read this delete"),
])
def test_a_denied_delete_names_the_exemption_that_failed(plant, command, names):
    """A denied delete names the exemption that failed, so the caller does not retry blind."""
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
    "rm -rf .claude/tmp/pe_absent_delete_dxf68feq",
]


@pytest.mark.parametrize("command", CACHE_PASS)
def test_cache_must_pass(plant, command):
    assert bash(command.format(project=str(plant).replace("\\", "/")), plant).kind == "allow"


@pytest.mark.parametrize("command", CACHE_BLOCK)
def test_cache_must_block(plant, command):
    assert bash(command, plant).denied


# --- `.agents/`, `bin/`, `obj/` (when git ignores them) and `desktop.ini` regenerate -----------------------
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


def test_an_output_the_project_lists_goes_from_a_worktree_where_git_ignores_it(outputs_plant):
    """`adaptation.json` `regenerable_ignored` names the outputs a retired worktree may discard; in a linked worktree,
    one git ignores and holds no work under goes like a built-in cache. In the main checkout the same names can be
    live state (a dev backend's data, a secrets file), so they stay denied there."""
    write(outputs_plant, ".claude/skills/project_subsystems/adaptation.json",
          json.dumps({"regenerable_ignored": ["test-results", "logs/*.jsonl"]}))
    with open(outputs_plant / ".git" / "info" / "exclude", "a", encoding="utf-8", newline="\n") as fh:
        fh.write("test-results/\n")
    git(outputs_plant, "worktree", "add", "-q", "--detach", ".claude/worktrees/w2")
    wt = outputs_plant / ".claude" / "worktrees" / "w2"
    for checkout in (outputs_plant, wt):
        write(checkout, "test-results/run-1/trace.zip", "x\n")
        write(checkout, "test-results-old/keep.txt", "x\n")
        write(checkout, "logs/keep.jsonl", "x\n")
    for command in (".claude/worktrees/w2/test-results", ".claude/worktrees/w2/test-results/run-1"):
        command = "rm -rf " + command
        got = bash(command, outputs_plant)
        assert got.kind == "allow", (command, got.reason)
    for command in ("rm -rf test-results",           # listed, but in the main checkout
                    "rm -rf test-results-old",       # not listed
                    "rm -rf logs/keep.jsonl",        # listed, but git does not ignore it
                    "rm -rf test-results/..",
                    "rm -rf .claude/worktrees/w2/test-results-old",
                    "rm -rf .claude/worktrees/w2/logs/keep.jsonl"):
        assert bash(command, outputs_plant).denied, command


case_blind = pytest.mark.skipif(os.path.normcase("A") == "A", reason="letter case names different files here")


@case_blind
@pytest.mark.parametrize("folder", ["Src2/Obj", "Été/Obj"])
def test_tracked_work_in_a_mixed_case_output_still_denies(outputs_plant, folder):
    """The guard lowercases the path it judges, and git's pathspecs compare case."""
    write(outputs_plant, folder + "/Keep.cs", "x\n")
    git(outputs_plant, "add", "-f", folder + "/Keep.cs")
    assert bash("rm -rf " + folder, outputs_plant).denied


@case_blind
def test_an_inherited_literal_pathspec_setting_hides_no_work(outputs_plant, monkeypatch):
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    write(outputs_plant, "Src2/Obj/Keep.cs", "x\n")
    git(outputs_plant, "add", "-f", "Src2/Obj/Keep.cs")
    assert bash("rm -rf Src2/Obj", outputs_plant).denied


@case_blind
def test_both_delete_paths_read_the_listed_outputs_without_case(outputs_plant):
    write(outputs_plant, ".claude/skills/project_subsystems/adaptation.json",
          json.dumps({"regenerable_ignored": ["test-results", "Dist-Staging"]}))
    with open(outputs_plant / ".git" / "info" / "exclude", "a", encoding="utf-8", newline="\n") as fh:
        fh.write("test-results/\ndist-staging/\n")
    git(outputs_plant, "worktree", "add", "-q", "--detach", ".claude/worktrees/w3")
    wt = outputs_plant / ".claude" / "worktrees" / "w3"
    write(wt, "Test-Results/run/trace.zip", "x\n")
    write(wt, "dist-staging/app.js", "x\n")
    # the linked-worktree delete
    for rel in ("Test-Results", "dist-staging"):
        got = bash("rm -rf .claude/worktrees/w3/" + rel, outputs_plant)
        assert got.kind == "allow", (rel, got.reason)
    # the retired-worktree status
    patterns = _delete_rule.project_patterns(outputs_plant)
    status = "!! Test-Results/\n!! dist-staging/\n!! Test-Results-old/\n"
    assert _delete_rule.losses(status, wt, patterns) == ["!! Test-Results-old/"]
    write(wt, "Test-Results/Keep.txt", "x\n")
    git(wt, "add", "-f", "Test-Results/Keep.txt")
    assert bash("rm -rf .claude/worktrees/w3/Test-Results", outputs_plant).denied


@pytest.mark.parametrize("command", ["rm -rf ~/peer", "rm -rf $HOME/peer", "rm -rf %USERPROFILE%/peer",
                                     "rm -rf peer*/x"])
def test_cache_expansion_token_under_a_temp_cwd(plant, command):
    work = Path(tempfile.gettempdir()) / "work"
    work.mkdir()
    assert bash(command, work).denied


SID = "00000000-0000-4000-8000-000000000366"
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
    'TMPD=$(mktemp -d); rm -r "$TMPD" -- -keep_me',
    'TMPD=$(mktemp -d); rm -r "$TMPD" -- ./keep_me',
    'TMPD=$(mktemp -d); rm --rec "$TMPD" -- /extra/path',
    # A reassignment reads as the name bash sets, however it is quoted; a word that only spells the assignment
    # (an argument, a prefix of another command) leaves the inherited value in place.
    'TMPD=$(mktemp -d); declare TM""PD=/; rm -rf "$TMPD"',
    'TMPD=$(mktemp -d); read T\'\'MPD < paths.txt; rm -rf "$TMPD"',
    'echo TMPD=$(mktemp -d); rm -rf "$TMPD"',
    'TMPD=$(mktemp -d) true; rm -rf "$TMPD"',
    # A failed mktemp prints nothing: past `;` the name is empty, and an unquoted inline substitution leaves a bare
    # `cd`, which moves to HOME, so a delete under either reaches outside the temp directory.
    'd=$(mktemp -d); rm -rf "$d"/*',
    'cd $(mktemp -d) && rm -rf *',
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


# --- a plugin cache, and a temp tree this session made ----------------------------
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
    """The core doctrine exempts temp dirs, repositories inside them included."""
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
    """The checkout's worktrees keep their rules wherever they sit, so a folder inside one is
    judged by those rules too, not freed as a temp path."""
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


# --- a delete verb is one `DELETES` row ---------------------------------------------------------------------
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


@pytest.mark.parametrize("name,blocked", [
    ("owner_turns_%s_p1.md" % SID, False),
    ("owner_turns_%s_p1.md" % OTHER, True),
    ("owner_turns_%s_%s.md" % (SID, OTHER), True),
])
def test_a_file_named_for_ids_is_a_peers_only_when_it_carries_another_session_id(plant, tmp_path, name, blocked):
    write(plant, ".claude/scratch/digests/" + name, "digest\n")
    got = bash("rm -rf .claude/scratch/digests", plant, transcript_path=tmp_path / (SID + ".jsonl"))
    assert got.denied is blocked, got.reason
