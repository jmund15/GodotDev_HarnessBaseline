"""The one utility-operand grammar (`hooks/_shell_writes.py`), unit by unit: each parser branch that decides whether
a command may write a path its words do not name. A parse regression here is a silent false allow at every same-call
write check, so each branch has a row on both sides.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import _shell_lex  # noqa: E402
import _shell_walk  # noqa: E402
import _shell_writes as writes  # noqa: E402


@pytest.mark.parametrize("script,runs", [
    # F13: a `w`, `W` or `e` command, an `s` flag `w` or `e`, in every addressed and delimited form
    ("w f", True), ("/x/w f", True), ("$W f", True), ("1,3w f", True), ("/a/,/b/W f", True), ("e cmd", True),
    ("y/a/b/; w f", True), ("s|a|b|w f", True), ("s/a/b/e", True), ("s/a/b/gw f", True), ("b lbl;w f", True),
    ("s/a\\/b/c/w f", True), ("\\%x%w f", True), ("/x/I w f", True), ("1!w f", True), ("{w f\n}", True),
    ("s", True), ("y\n", True), ("k", True),  # a command the reader does not parse may be any
    # reads that write nothing: an address, a comment, text commands, flags without w or e, branches and labels
    ("1,3d", False), ("#a w f", False), ("a w f", False), ("i\\\nw f", False), ("c w f", False),
    ("s/a/b/gp", False), ("s/w/e/g", False), ("y/we/ew/", False), ("p", False), ("$!N;P;D", False),
    (":a;N;ba", False), ("t lbl", False), ("=", False), ("q", False), ("r f", False), ("/w/d", False),
])
def test_a_sed_script_that_writes_or_runs_a_program_is_read_as_one(script, runs):
    assert writes._sed_runs_or_writes(script) is runs, script


@pytest.mark.parametrize("args,expected", [
    (["-n", "1p", "f"], (["1p"], False, [2])),
    (["-i", "s/a/b/", "f"], (["s/a/b/"], True, [2])),
    (["-e", "w x", "f"], (["w x"], False, [2])),
    (["--expression=p", "f"], (["p"], False, [1])),
    (["-f", "s.sed", "f"], None), (["--file=s.sed", "f"], None), ([None, "f"], None), (["-n"], None),
])
def test_a_sed_call_yields_its_scripts_and_in_place_files(args, expected):
    assert writes._sed_targets(args) == expected, args


@pytest.mark.parametrize("args,expected", [
    # F12: a dry run of clean, rm and mv writes nothing; `-n` elsewhere and an exclude value are not one
    (["clean", "-ndq", ".claude"], []), (["clean", "--dry-run", "-fd"], []), (["rm", "-n", "-r", "x"], []),
    (["mv", "-n", "a", "b"], []), (["clean", "-fdq", "-e", "n"], "worktree"), (["clean", "-fen"], "worktree"),
    (["clean", "--dry"], "worktree"), (["merge", "-n", "x"], "worktree"), (["revert", "-n", "x"], "worktree"),
    # round 7 F13: `-e` and `--exclude` take the next word as a pattern, so a `-n` there is no dry run
    (["clean", "-e", "-n"], "worktree"), (["clean", "--exclude", "-n"], "worktree"),
    (["clean", "-fe", "-n", "-d"], "worktree"), (["clean", "--exclude=x", "-n"], []),
    (["clean", "-fd"], "worktree"), (["rm", "-r", "x"], "worktree"),
    # floorg7 O1: a `git config` write of a key that may name a program; an inert key and a read stay
    (["config", "diff.external", "w.sh"], None), (["config", "core.fsmonitor", "w.sh"], None),
    (["config", "--add", "filter.x.clean", "w"], None), (["config", "set", "alias.st", "!w"], None),
    (["config", "--rename-section", "x", "diff"], None), (["config", None, "v"], None),
    (["config", "user.name", "t"], []), (["config", "User.Email", "t"], []), (["config", "core.editor"], []),
    (["config", "--get", "core.editor"], []), (["config", "--list"], []), (["config", "unset", "user.name"], []),
    (["status"], []), (["diff", "--ext-diff"], []), (["diff", "--output=x"], None),
    # rr-fixa O1: a `-c` value the lexer could not read may name a program
    (["-c", None, "status"], None),
])
def test_git_writes_reads_each_form(args, expected):
    got = writes._git_writes(args)
    if expected == "worktree":
        assert got and got[0].bound == "worktree", (args, got)
    else:
        assert got == expected, (args, got)


@pytest.mark.parametrize("env,runs", [
    # F11: the environment the call sets for git may name a program or move its configuration
    ({"GIT_EXTERNAL_DIFF": "./w.sh"}, True), ({"GIT_SSH_COMMAND": "ssh -i k"}, True),
    ({"EDITOR": _shell_walk._UNPROVABLE}, True), ({"EDITOR": None}, False), ({"GIT_CONFIG_GLOBAL": None}, False),
    ({"GIT_CONFIG_GLOBAL": "/c"}, True), ({"GIT_CONFIG_KEY_0": "diff.external"}, True), ({"HOME": "/h"}, True),
    ({"GIT_EXEC_PATH": "/x"}, True), ({"GIT_EDITOR": "cat f"}, True),
    ({"GIT_EDITOR": "true"}, False), ({"GIT_EDITOR": ":"}, False), ({"GIT_PAGER": "./w.sh"}, False), ({}, False),
    # round 8 F2: a name git appends or writes its output to holds a file; stderr and "off" values write none, and an
    # object-store name writes only content-addressed objects
    ({"GIT_TRACE": "/tmp/t"}, True), ({"GIT_TRACE": "1"}, False), ({"GIT_TRACE": "False"}, False),
    ({"GIT_TRACE": None}, False), ({"GIT_TRACE": _shell_walk._UNPROVABLE}, True), ({"GIT_TRACE_PERFORMANCE": "3"}, True),
    ({"GIT_TRACE2_EVENT": "af_unix:/tmp/s"}, True), ({"GIT_TRACE_PACKFILE": "/tmp/my.pack"}, True),
    ({"GIT_TRACE_CURL_NO_DATA": "1"}, False), ({"GIT_REDIRECT_STDERR": "/tmp/e"}, True),
    ({"GIT_REDIRECT_STDERR": "2>&1"}, False), ({"GIT_REDIRECT_STDOUT": "off"}, False),
    ({"GIT_OBJECT_DIRECTORY": "/o"}, False), ({"GIT_ALTERNATE_OBJECT_DIRECTORIES": "/o"}, False),
])
def test_a_git_environment_that_names_a_program_or_configuration_runs_one(env, runs):
    assert writes._git_env_runs(env) is runs, env
    assert (writes._git_writes(["status"], env) is None) is runs, env


@pytest.mark.parametrize("words,expected", [
    # F1: a row models a program by its name, so it reads the command only where the shell runs that program
    (["cp", "a", "b"], "rows"), (["/usr/bin/cp", "a", "b"], "rows"), (["C:/Git/usr/bin/cp.exe", "a", "b"], "rows"),
    (["./cp", "a", "b"], None), (["bin/git", "status"], None), (["env", "./cp", "a", "b"], None),
    (["./env", "cp", "a", "b"], None),
])
def test_a_row_reads_only_the_program_its_name_runs(words, expected):
    _verb, targets = writes.program_writes(words)
    assert (targets is None) is (expected is None), (words, targets)


@pytest.mark.parametrize("words", [["cp", "a", "b"], ["git", "status"], ["sed", "-n", "1p", "f"], ["cat", "f"],
                                   ["env", "git", "status"]])
def test_a_call_that_sets_path_proves_no_program_by_its_name(words):
    assert writes.program_writes(words)[1] is not None, words
    assert writes.program_writes(words, path_set=True)[1] is None, words


def test_an_env_wrapper_assignment_reaches_the_git_it_runs():
    assert writes.program_writes(["env", "GIT_EXTERNAL_DIFF=./w", "git", "diff"])[1] is None
    assert writes.program_writes(["env", "LC_ALL=C", "git", "diff"])[1] == []


@pytest.mark.parametrize("words,expected", [
    # floorg7 O3: a `find` without an action and a `sort` without `-o` only print
    (["find", ".", "-name", "*.py"], []), (["find", ".", "-type", "f", "-print0"], []),
    (["find", ".", "-delete"], None), (["find", ".", "-exec", "rm", "{}", "+"], None),
    (["find", ".", "-fprint", "x"], None), (["find", None], None),
    (["sort", "f"], []), (["sort", "-u", "-k", "2", "f"], []), (["sort", "-t", "o", "f"], []),
    (["sort", "-o", "x", "f"], ["x"]), (["sort", "-uox", "f"], ["x"]), (["sort", "--output=x", "f"], ["x"]),
    (["sort", "--out", "x", "f"], ["x"]), (["sort", "--compress-program=gzip", "f"], None),
    (["sort", "--c", "f"], None), (["sort", None, "f"], None),
])
def test_find_and_sort_name_what_they_write(words, expected):
    _verb, targets = writes.program_writes(words)
    assert (targets if targets is None else [t.path for t in targets]) == expected, (words, targets)


@pytest.mark.parametrize("words", [["break"], ["continue", "2"], ["shift", "1"]])
def test_a_builtin_that_writes_nothing_is_no_unnamed_write(words):
    """floorg7 O2: these change only the shell's control flow or positional parameters."""
    assert writes.program_writes(words, leaves=False)[1] == []


@pytest.mark.parametrize("args", [
    # round 7 F11: git takes a unique prefix of a long option, so a work-tree option spelled short still writes
    ["restore", "--staged", "--wo", "f"], ["restore", "--staged", "--work", "f"], ["restore", "-S", "--wor", "f"],
    ["apply", "--cached", "--ind", "p"], ["apply", "--cached", "--i", "p"], ["apply", "--check", "--app", "p"],
    ["apply", "--stat", "--a", "p"], ["apply", "--cached", "--rej", "p"], ["apply", "--cached", "--reject", "p"],
    ["reset", "--ha"], ["reset", "--mer"], ["reset", "--hard"],
])
def test_a_prefix_of_a_work_tree_option_voids_an_index_only_form(args):
    got = writes._git_writes(args)
    assert got and got[0].bound == "worktree", (args, got)


@pytest.mark.parametrize("args", [
    ["restore", "--staged", "f"], ["restore", "-S", "f"], ["restore", "--staged", "--", "--wo"],
    ["apply", "--cached", "p"], ["apply", "--check", "p"], ["apply", "--stat", "--numstat", "p"],
    ["rm", "--cached", "f"], ["reset", "--soft", "x"], ["reset", "--mixed"], ["reset", "--", "hard"],
])
def test_an_index_only_form_spelled_in_full_stays_proved(args):
    assert writes._git_writes(args) == [], args


@pytest.mark.parametrize("command", ["sort -o", "sort --output", "sort -uo", "sort -k 1 -o", "sort --out"])
def test_a_sort_output_option_with_no_value_names_no_file(command):
    """round 7 F12: sort refuses it and writes nothing, so the grammar holds no target and no operand index past the
    words."""
    assert writes.segment_writes(_shell_lex.lex(command)[0], {}) == [], command


@pytest.mark.parametrize("rest,expected", [
    # round 7 F2: git config reads its options by git's own rule, a unique prefix included
    (["--fil", "/h/.gitconfig", "core.hooksPath", "x"], "/h/.gitconfig"),
    (["--file=/h/.gitconfig", "core.hooksPath", "x"], "/h/.gitconfig"),
    (["-f", "/h/.gitconfig", "core.hooksPath", "x"], "/h/.gitconfig"),
    (["core.hooksPath", "x"], None),
])
def test_git_config_names_the_file_it_writes_by_any_prefix(rest, expected):
    assert writes.git_config_form(rest)[4] == expected, rest


@pytest.mark.parametrize("rest", [["--uns", "k"], ["--unset-a", "k"], ["--rename-s", "a", "b"], ["--rep", "k", "v"]])
def test_git_config_reads_a_write_option_by_any_prefix(rest):
    assert writes.git_config_form(rest)[1] is True, rest


@pytest.mark.parametrize("words,expected", [
    # round 7 F2: one reader gives each program's options: bundles, prefixes, values, `--`
    (["rm", "--", "-f"], ["-f"]), (["touch", "-r", "ref", "f"], ["f"]), (["truncate", "-s", "10", "f"], ["f"]),
    (["cp", "--target-dir", "d", "a"], ["d/a"]), (["cp", "-at", "d", "a"], ["d/a"]), (["cp", "-r", "-t", "d", "a"], ["d/a"]),
    (["cp", "--suffix", "~", "a", "b"], ["b"]),
])
def test_an_option_reader_gives_each_program_its_operands(words, expected):
    _verb, targets = writes.program_writes(words)
    assert [t.path for t in targets if t.path is not None] == expected, (words, targets)


def test_the_ownership_walk_of_a_foreign_shell_holds_no_environment_baseline():
    """round 7 F1: a walk built with `inherit_environment=False` is a shell that ran elsewhere, so the hook process's
    HOME is no fact about it and a `git status` there still writes no path."""
    values = _shell_walk.literal_values("git status", "/w", inherit_environment=False)
    assert values.effect(0).removes is False


@pytest.mark.parametrize("command,source", [
    # round 7 F2: git's global options are one table with one reader, `git show`'s blob read included
    ("git show HEAD:a.py > b.py", "a.py"), ("git -C d show HEAD:a.py > b.py", "a.py"),
    ("git --git-dir=g show HEAD:a.py > b.py", "a.py"), ("git --no-pager cat-file -p HEAD:a.py > b.py", "a.py"),
    ("git --attr-source t -C d show HEAD:a.py > b.py", "a.py"), ("git log HEAD:a.py > b.py", None),
])
def test_a_redirected_blob_read_names_its_source_past_any_global_option(command, source):
    assert [row.source for row in writes.written_targets(command)] == [source], command


@pytest.mark.parametrize("program", ["python3.12", "/usr/bin/python3.12", "C:/Python312/python3.12.exe", "python3", "py"])
def test_every_python_spelling_is_read_as_the_interpreter_for_its_inline_code(program):
    """jD: a versioned interpreter's inline write and removal are read as `python3`'s are, not left as an unread program
    whose writes no path names."""
    body = "import os; open('x','w').write('y'); os.remove('z')"
    _verb, targets = writes.program_writes([program, "-c", body])
    assert targets is not None, program
    assert {(t.path, t.removed) for t in targets if t.path} == {("x", False), ("z", True)}, (program, targets)
    assert [row.path for row in writes.deleted_targets(f"{program} -c \"{body}\"")] == ["z"], program
    assert [row.path for row in writes.written_targets(f"{program} -c \"{body}\"")] == ["x"], program
