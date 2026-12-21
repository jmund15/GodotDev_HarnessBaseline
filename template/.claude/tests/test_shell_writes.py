"""The one utility-operand grammar (`hooks/_shell_writes.py`), unit by unit: each parser branch that decides whether
a command may write a path its words do not name. A parse regression here is a silent false allow at every same-call
write check, so each branch has a row on both sides.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import _shell_lex  # noqa: E402
import _shell_walk  # noqa: E402
import _shell_writes as writes  # noqa: E402
from _git_options import config_form  # noqa: E402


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
    (["status"], []), (["diff", "--ext-diff"], []), (["diff", "--output=x"], "placed x"),
    # an unread word of a diff-family call is at most one output file; where a call's options run a program it may be any
    (["log", None], "file"), (["diff", "--stat", None], "file"), (["show", None, "--", "f"], "file"),
    (["branch", None], None), (["grep", None], None), (["fetch", None], None),
    (["log", None, "--output=x"], "placed x and file"),
    # a file a call writes lands at the path its words name (the owner: `_git_options.form`); where it lands in the
    # directory git runs in, or at a word the shell does not hold, the grammar names none
    (["clone", "x", "/o/y"], "placed /o/y tree"), (["clone", "x"], None), (["clone", "x", None], None),
    (["bundle", "create", "/o/b", "HEAD"], "placed /o/b"), (["bundle", "verify", "/o/b"], []),
    (["archive", "-o", "/o/a.tar", "HEAD"], "placed /o/a.tar"), (["archive", "HEAD"], []),
    (["format-patch", "-o", "/o/p", "HEAD~1"], "placed /o/p tree"), (["format-patch", "--stdout", "HEAD~1"], []),
    (["format-patch", "HEAD~1"], None), (["init", "/o/d"], "placed /o/d tree"), (["init"], []),
    (["pack-objects", "/o/p"], "placed /o/p"), (["pack-objects", "--stdout"], []),
    (["config", "-f", "/o/c", "user.name", "t"], "placed /o/c"), (["config", "-f", "/o/c", "--get", "user.name"], []),
    (["read-tree", "--index-output=/o/i", "HEAD"], "worktree"),
    # round 5 OF-2: an unread word that is the value of an option is no option, so it hides no program; a word that may
    # split, or one in a position that takes no value, still may be one
    (["branch", "--contains", None], []), (["branch", "--contains", "a", None], None),
    (["log", "--since", None], "file"), (["restore", "-s", None, "--staged", "f"], []),
    # rr-fixa O1: a `-c` value the lexer could not read may name a program
    (["-c", None, "status"], None),
])
def test_git_writes_reads_each_form(args, expected):
    got = writes._git_writes(args)
    if isinstance(expected, str) and expected.startswith("placed "):
        paths = expected.split()[1]
        files = [target for target in got or () if target.bound != "file"]
        assert [target.path for target in files] == [paths], (args, got)
        assert all(not target.removed and target.operand is not None for target in files), (args, got)
        assert files[0].subtree is (" tree" in expected), (args, got)
        assert (len(files) < len(got)) is expected.endswith(" and file"), (args, got)
    elif expected == "worktree":
        assert got and got[0].bound == "worktree", (args, got)
    elif expected == "file":
        assert got and all(target.bound == "file" and not target.removed and not target.subtree for target in got), (args, got)
    else:
        assert got == expected, (args, got)


def test_an_unread_word_that_may_split_is_no_option_value():
    """An unquoted expansion may be several words, the first the option's value and the rest any option."""
    assert writes._git_writes(["branch", "--contains", None], splits=[False, False, False]) == []
    assert writes._git_writes(["branch", "--contains", None], splits=[False, False, True]) is None
    assert writes.program_writes(["git", "branch", "--contains", None], splits=[False, False, False, False])[1] == []
    assert writes.program_writes(["git", "branch", "--contains", None], splits=[False, False, False, True])[1] is None


@pytest.mark.parametrize("env,runs", [
    # F11: the environment the call sets for git may name a program or move its configuration
    ({"GIT_EXTERNAL_DIFF": "./w.sh"}, True), ({"GIT_SSH_COMMAND": "ssh -i k"}, True),
    ({"EDITOR": _shell_walk._UNPROVABLE}, True), ({"EDITOR": None}, False), ({"GIT_CONFIG_GLOBAL": None}, False),
    ({"GIT_CONFIG_GLOBAL": "/c"}, True), ({"GIT_CONFIG_KEY_0": "diff.external"}, True), ({"HOME": "/h"}, True),
    ({"GIT_EXEC_PATH": "/x"}, True), ({"GIT_EDITOR": "cat f"}, True),
    ({"GIT_EDITOR": "true"}, False), ({"GIT_EDITOR": ":"}, False), ({}, False),
    # a pager runs without a terminal where `git grep -O` opens one, so a pager name names a program
    ({"GIT_PAGER": "./w.sh"}, True), ({"PAGER": "tee f"}, True), ({"GIT_PAGER": "cat"}, False),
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
    assert config_form(rest)[4] == expected, rest


@pytest.mark.parametrize("rest", [["--uns", "k"], ["--unset-a", "k"], ["--rename-s", "a", "b"], ["--rep", "k", "v"]])
def test_git_config_reads_a_write_option_by_any_prefix(rest):
    assert config_form(rest)[1] is True, rest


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


ROOT = "C:/root" if os.name == "nt" else "/root"
ABS = "C:/abs" if os.name == "nt" else "/abs"


@pytest.mark.parametrize("command,base", [
    # a resolvable cd moves the base a later relative write is placed against
    ("cd sub && echo x > f", os.path.join(ROOT, "sub")), ("cd %s && echo x > f" % ABS, ABS),
    ("cd -P sub && echo x > f", os.path.join(ROOT, "sub")),
    # a cd whose words fix no directory leaves the base unknown: an expansion, a substitution, a glob, no operand
    # (HOME), or `-` (OLDPWD); a leading `~` the guard can expand fixes HOME (as `resolve_cd` does)
    ('cd "$D" && echo x > f', None), ("cd $D && echo x > f", None), ("cd $(mktemp -d) && echo x > f", None),
    ("cd *.d && echo x > f", None), ("cd ~ && echo x > f", "~"), ("cd && echo x > f", None),
    ("cd - && echo x > f", None), ("cd -P && echo x > f", None), ("cd -- && echo x > f", None),
    ("cd ~/sub && echo x > f", "~/sub"),
    ("cd ~nouser_that_does_not_exist && echo x > f", None),
    # an absolute cd names the directory again; a relative one from an unknown base stays unknown
    ('cd "$D" && cd %s && echo x > f' % ABS, ABS), ('cd "$D" && cd sub && echo x > f', None),
    ('cd "$D" && cd ~ && echo x > f', "~"),
])
def test_a_cd_fixes_the_base_or_leaves_it_unknown(command, base):
    want = os.path.expanduser("~") + base[1:] if base and base.startswith("~") else base
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [want], (command, rows)


def test_a_cd_into_a_mktemp_assignment_places_the_write_under_the_temp_directory():
    """`d=$(mktemp -d)` makes a fresh directory under the TMPDIR its environment passes (else the system temp
    directory), never a checkout, and the assignment's status is mktemp's: past `&&` a relative write after `cd "$d"`
    lands there. Where the failure path runs on (`;`), where the substitution stands inline (an unquoted `cd
    $(mktemp -d)` that prints nothing is a bare `cd` to HOME), or where `mktemp` is redefined or given `-p`, the base
    stays unknown."""
    import tempfile
    temp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
    for command in ('d=$(mktemp -d) && cd "$d" && echo x > f', "T=$(mktemp -d -t probe.XXXXXX) && cd $T && echo x > f"):
        rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
        assert len(rows) == 1 and rows[0].base, (command, rows)
        assert os.path.normcase(os.path.realpath(rows[0].base)).startswith(temp + os.sep), (command, rows)
    exported = [row.base for row in writes.written_targets(
        'export TMPDIR=%s && d=$(mktemp -d) && cd "$d" && echo x > f' % ABS, "Bash", ROOT) if row.path == "f"]
    assert len(exported) == 1 and exported[0] and os.path.dirname(exported[0]) == ABS, exported
    for command in ('d=$(mktemp -d); cd "$d" && echo x > f', 'cd "$(mktemp -d)" && echo x > f',
                    'mktemp() { echo /x; }; d=$(mktemp -d) && cd "$d" && echo x > f',
                    'd=$(mktemp -d -p /x) && cd "$d" && echo x > f'):
        rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
        assert [row.base for row in rows] == [None], (command, rows)


def test_an_absolute_target_after_an_unknown_cd_is_still_reported():
    [row] = writes.written_targets('cd "$D" && echo x > %s/.claude/rules/x.md' % ABS, "Bash", ROOT)
    assert (row.path, row.base) == (ABS + "/.claude/rules/x.md", None)


def test_deleted_targets_report_an_unknown_base_after_an_unknown_cd():
    rows = writes.deleted_targets('cd "$D" && python3 -c "import os; os.remove(\'x\')"', ROOT)
    assert [(row.path, row.base) for row in rows] == [("x", None)]


@pytest.mark.parametrize("command", [
    # a delete is read wherever the same text's write is: in a script this call writes and then runs, sources or names
    "cat > s.sh <<'EOF'\npython3 -c 'import os; os.remove(\"%s/a.py\")'\nEOF\nbash s.sh" % ABS,
    "cat > s.sh <<'EOF'\npython3 -c 'import os; os.remove(\"%s/a.py\")'\nEOF\nsource s.sh" % ABS,
    "cat > s.py <<'EOF'\nimport os\nos.remove(\"%s/a.py\")\nEOF\npython3 s.py" % ABS,
    "printf '%%s\\n' 'import os' 'os.remove(\"%s/a.py\")' > s.py; python3 s.py" % ABS,
])
def test_a_delete_in_a_script_the_call_writes_and_runs_is_read(command):
    assert [row.path for row in writes.deleted_targets(command, ROOT)] == [ABS + "/a.py"], command


# The code a command holds is one production (`_shell_code`), so the writes reader reads every body the walk reads: a
# substitution, a trap's action, a program `xargs` or `find` runs, a Python launch, and a body's inherited exports.
@pytest.mark.parametrize("command", [
    "echo $(echo x > /abs/f)", "echo `echo x > /abs/f`", "trap 'echo x > /abs/f' EXIT",
    "echo a | xargs sh -c 'echo x > /abs/f'", "find . -exec sh -c 'echo x > /abs/f' \\;",
    "python3 -c \"import os; os.system('echo x > /abs/f')\"",
    "python3 -c \"import subprocess; subprocess.run(['cp', 'a', '/abs/f'])\"",
    "export GIT_EDITOR='tee /abs/f'; bash -c 'git commit'",
])
def test_a_write_in_any_body_the_command_holds_is_a_row(command):
    assert "/abs/f" in [row.path for row in writes.written_targets(command, "Bash", "/w")], command


@pytest.mark.parametrize("command", [
    # printf formats its first operand and `echo -e` reads escapes, so the script holds the path the shell writes
    "printf 'echo x > /abs/f\\n' > s.sh; bash s.sh",
    "printf 'echo x > %s\\n' /abs/f > s.sh; bash s.sh",
    "printf '%s\\n' 'echo x > /abs/f' > s.sh; bash s.sh",
    "echo -e 'echo x > /abs/f\\n' > s.sh; bash s.sh",
])
def test_a_written_script_holds_the_text_its_writer_prints(command):
    assert [row.path for row in writes.written_targets(command, "Bash", "/w") if row.path != "s.sh"] == ["/abs/f"], command
    assert writes.deleted_targets(command.replace("os.remove", "print"), ROOT) == [], command


def test_a_script_written_before_an_unknown_cd_is_not_read_as_a_script_after_it():
    """The body is keyed under the known base; after the cd a relative script name names a directory the text does
    not fix, so its body is not that earlier file's text. An absolute script path is still found."""
    command = "cat > s.py <<'EOF'\nopen('x', 'w')\nEOF\ncd \"$D\"\npython3 s.py"
    assert [row.path for row in writes.written_targets(command, "Bash", ROOT)] == ["s.py"]
    found = writes.written_targets(
        "cat > %s/s.py <<'EOF'\nopen('x', 'w')\nEOF\ncd \"$D\"\npython3 %s/s.py" % (ABS, ABS), "Bash", ROOT)
    assert [(row.path, row.base) for row in found] == [(ABS + "/s.py", ROOT), ("x", None)], found


@pytest.mark.parametrize("command,base", [
    # pushd moves the base like cd: a literal operand names the directory, an unknown one (expansion, stack
    # rotation, no operand, `-`) leaves it unknown; an absolute one restores a known base after an unknown cd.
    ("pushd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("pushd %s && echo x > f" % ABS, ABS),
    ("pushd ~ && echo x > f", "~"),
    ("pushd ~/sub && echo x > f", "~/sub"),
    ('pushd ~nouser_that_does_not_exist && echo x > f', None),
    ('pushd "$D" && echo x > f', None),
    ("pushd +1 && echo x > f", None),
    ("pushd -1 && echo x > f", None),
    ("pushd && echo x > f", None),
    ("pushd - && echo x > f", None),
    ('cd "$D" && pushd %s && echo x > f' % ABS, ABS),
    ("pushd -n sub && echo x > f", ROOT),
    ("pushd -- -dir && echo x > f", os.path.join(ROOT, "-dir")),
    # popd restores a stacked directory the text does not fix
    ("popd && echo x > f", None),
    ("pushd %s && popd && echo x > f" % ABS, None),
    # a prefix in command position still runs the builtin in this shell
    ("builtin cd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("builtin pushd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("builtin popd && echo x > f", None),
    ("command cd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("command -p cd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("time -p cd sub && echo x > f", os.path.join(ROOT, "sub")),
    # a bundled option on cd is still an option, and an option-only cd names no directory
    ("cd -LP sub && echo x > f", os.path.join(ROOT, "sub")),
    ("cd -Pe && echo x > f", None),
    # a literal eval runs in this shell; an unread eval or a sourced file may move it anywhere
    ('eval "$C"; echo x > f', None),
    ("source env.sh; echo x > f", None),
    (". env.sh; echo x > f", None),
    # a redefined name runs code the text does not name
    ("cd() { :; }; cd sub && echo x > f", None),
    ("f() { cd sub; }; f; echo x > f", None),
    # CDPATH may send a relative move to another directory: a set or unset CDPATH leaves it unknown, an empty one, a
    # bare export (it sets the attribute, no value) or a subshell's assignment leaves it known, and an absolute target
    # is never redirected
    ("CDPATH=/elsewhere; cd sub && echo x > f", None),
    ("export CDPATH; cd sub && echo x > f", os.path.join(ROOT, "sub")),
    (": ${CDPATH:=/elsewhere}; cd sub && echo x > f", None),
    ("unset CDPATH; cd sub && echo x > f", None),
    ("CDPATH=/elsewhere cd sub && echo x > f", None),
    ("CDPATH=; cd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("(CDPATH=/elsewhere); cd sub && echo x > f", os.path.join(ROOT, "sub")),
    ("CDPATH=/elsewhere; cd %s && echo x > f" % ABS, ABS),
])
def test_a_directory_moving_form_sets_the_base_or_leaves_it_unknown(command, base):
    want = os.path.expanduser("~") + base[1:] if base and base.startswith("~") else base
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [want], (command, rows)


@pytest.mark.parametrize("command,base", [
    # a literal command word that holds characters `_UNRESOLVED` also matches (the `[`/`[[` builtins, or an
    # assignment value holding parentheses after `then`) is no unresolved program word: the base stays known; an
    # unresolved command word could still name a moving builtin, so it leaves the base unknown.
    ("[ -f x ]; echo x > f", ROOT),
    ("[[ -f x ]]; echo x > f", ROOT),
    ('if [ -f x ]; then T="a (b)"; fi; echo x > f', ROOT),
    ("$CMD sub; echo x > f", None),
])
def test_a_literal_command_word_keeps_the_base_and_an_unresolved_one_leaves_it_unknown(command, base):
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [base], (command, rows)


@pytest.mark.parametrize("command,base", [
    # fx-wtfix: a compound's own redirect is opened at its entry, from the directory the shell holds there
    ("{ echo a; } > f", ROOT), ("( echo a ) > f", ROOT), ("if true; then echo a; fi > f", ROOT),
    ("while false; do :; done > f", ROOT), ("case a in a) :;; esac > f", ROOT),
    ("{ cd %s; } > f" % ABS, ROOT), ("cd %s && { echo a; } > f" % ABS, ABS),
    # a substitution body runs in a child shell and a value read as code is data: neither moves the shell
    ('x=$(python3 -c "print(1)"); echo a > f', ROOT), ('echo "$(( 2-s ))"; echo a > f', ROOT),
    ("echo $(( n + 1 )); echo a > f", ROOT), ('cd %s && x=$(python3 -c "print(1)") && echo a > f' % ABS, ABS),
    ('cd "$X"; echo a > f', None),
])
def test_a_construct_that_cannot_move_the_shell_keeps_the_base(command, base):
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [base], (command, rows)


def test_a_move_inside_a_function_body_does_not_move_the_caller():
    rows = [row for row in writes.written_targets("f() { cd sub; }; echo x > f", "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [ROOT], rows


@pytest.mark.parametrize("command", [
    "cd sub | cat; echo y > f",
    "{ cd sub; } | cat; echo y > f",
    "cd sub & echo y > f",
])
def test_a_move_that_runs_in_a_child_shell_stays_inside_it(command):
    rows = {row.path: row.base for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"}
    assert rows == {"f": ROOT}, (command, rows)


def test_a_move_in_a_subshell_is_placed_inside_it(tmp_path):
    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    command = "(cd %s; echo x > g); echo y > f" % sub.as_posix()
    rows = {row.path: row.base for row in writes.written_targets(command, "Bash", root.as_posix())
            if row.path in ("f", "g")}
    assert rows == {"g": sub.as_posix(), "f": root.as_posix()}, rows


@pytest.mark.parametrize("command", [
    "! cd {sub}; echo x > f",
    "eval 'cd {sub}'; echo x > f",
    'eval "cd {sub}"; echo x > f',
])
def test_a_move_after_negation_or_inside_eval_is_placed_where_the_existing_directory_names(tmp_path, command):
    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    rows = [row for row in writes.written_targets(command.format(sub=sub.as_posix()), "Bash", root.as_posix())
            if row.path == "f"]
    assert [row.base for row in rows] == [sub.as_posix()], rows


@pytest.mark.parametrize("command,verb", [
    ("cd %s > out" % ABS, "cd"), ("pushd %s > out" % ABS, "pushd"), ("popd > out", "popd"),
])
def test_a_redirect_on_a_directory_moving_command_lands_in_the_directory_before_the_move(command, verb):
    rows = writes.written_targets(command, "Bash", ROOT)
    assert [(row.path, row.base, row.verb) for row in rows] == [("out", ROOT, verb)], rows


@pytest.mark.parametrize("command,base", [
    # a move in a branch that does not run is no move: a literal false condition, `&&` after a failure, `||` after
    # success, a `while false` body
    ("if false; then cd %s; fi; echo x > f" % ABS, ROOT),
    ("false && cd %s; echo x > f" % ABS, ROOT),
    ("true || cd %s; echo x > f" % ABS, ROOT),
    ("while false; do cd %s; done; echo x > f" % ABS, ROOT),
    # a branch that may run leaves the base unknown when the paths reach the write from different directories
    ("if [ -f x ]; then cd %s; fi; echo x > f" % ABS, None),
    ("case x in y) cd %s;; esac; echo x > f" % ABS, None),
    ("cd %s; test -d /x && cd /x; echo x > f" % ABS, None),
])
def test_a_move_in_a_branch_sets_the_base_only_where_every_path_agrees(command, base):
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [base], (command, rows)


def test_a_write_in_a_branch_that_may_run_is_placed_where_that_path_moves(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    command = "if [ -f x ]; then cd %s; echo x > f; fi" % main.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", tmp_path.as_posix()) if row.path == "f"]
    assert [row.base for row in rows] == [main.as_posix()], rows
    after = "if true; then cd %s; fi; echo x > g" % main.as_posix()
    rows = [row for row in writes.written_targets(after, "Bash", tmp_path.as_posix()) if row.path == "g"]
    assert [row.base for row in rows] == [main.as_posix()], rows


def test_a_cd_to_a_missing_directory_leaves_the_base_unknown(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    command = "cd %s; echo x > f" % (tmp_path / "missing").as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", root.as_posix()) if row.path == "f"]
    assert [row.base for row in rows] == [None], rows


def test_a_cd_to_an_existing_directory_moves_the_base(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    sub = root / "sub"
    sub.mkdir()
    command = "cd %s; echo x > f" % sub.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", root.as_posix()) if row.path == "f"]
    assert [row.base for row in rows] == [sub.as_posix()], rows


def test_a_failed_move_to_the_working_directory_spelled_differently_keeps_the_base(tmp_path):
    gone = tmp_path / "gone"
    command = "cd %s/; echo x > f" % gone.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", gone.as_posix()) if row.path == "f"]
    assert [os.path.normcase(os.path.normpath(row.base)) for row in rows if row.base] == [
        os.path.normcase(os.path.normpath(gone.as_posix()))], rows


def test_a_cd_behind_and_names_its_directory_even_when_it_is_missing(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    target = tmp_path / "missing"
    command = "cd %s && echo x > f" % target.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", root.as_posix()) if row.path == "f"]
    assert [row.base for row in rows] == [target.as_posix()], rows


def test_deleted_targets_leaves_the_base_unknown_after_a_cd_to_a_missing_directory(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    command = 'cd %s; python3 -c "import os; os.remove(\'x\')"' % (tmp_path / "missing").as_posix()
    rows = writes.deleted_targets(command, root.as_posix())
    assert [(row.path, row.base) for row in rows] == [("x", None)], rows


@pytest.mark.parametrize("command", [
    "env -C %s sh -c 'echo x > a.py'" % ABS,
    "env --chdir=%s sh -c 'echo x > a.py'" % ABS,
    "sudo --chdir %s sh -c 'echo x > a.py'" % ABS,
    "sudo -D %s sh -c 'echo x > a.py'" % ABS,
])
def test_a_wrappers_directory_option_moves_the_wrapped_command(command):
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "a.py"]
    assert [row.base for row in rows] == [ABS], (command, rows)


@pytest.mark.parametrize("command,path", [
    ("env -C %s tee a.py" % ABS, "a.py"),
    ("sudo -D %s cp a b" % ABS, "b"),
])
def test_a_wrappers_directory_option_places_the_wrapped_commands_writes(command, path):
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == path]
    assert [row.base for row in rows] == [ABS], (command, rows)


def test_a_wrappers_directory_option_reads_the_shells_value(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    main = tmp_path / "main"
    main.mkdir()
    command = 'D=%s; env -C "$D" sh -c "echo x > a.py"' % main.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", root.as_posix()) if row.path == "a.py"]
    assert [row.base for row in rows] == [main.as_posix()], rows


def test_a_wrappers_unknown_directory_leaves_the_wrapped_write_unplaced():
    rows = [row for row in writes.written_targets("env -C \"$D\" sh -c 'echo x > a.py'", "Bash", ROOT)
            if row.path == "a.py"]
    assert [row.base for row in rows] == [None], rows


def test_a_redirect_on_a_wrapped_command_lands_in_the_shell_directory(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    main = tmp_path / "main"
    main.mkdir()
    command = "env -C %s sh -c 'echo x > a.py' > out.txt" % main.as_posix()
    rows = {row.path: row.base for row in writes.written_targets(command, "Bash", root.as_posix())
            if row.path in ("a.py", "out.txt")}
    assert rows == {"a.py": main.as_posix(), "out.txt": root.as_posix()}, rows


def test_builtin_eval_extracts_its_inner_writes():
    rows = writes.written_targets("builtin eval 'echo x > a.py'", "Bash", ROOT)
    assert [(row.path, row.base) for row in rows] == [("a.py", ROOT)], rows


def test_builtin_eval_reads_its_directory_moves(tmp_path):
    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    command = "builtin eval 'cd %s; echo x > a.py'" % sub.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", root.as_posix()) if row.path == "a.py"]
    assert [(row.path, row.base) for row in rows] == [("a.py", sub.as_posix())], rows


_REMOVE = "python3 -c \"import os; os.remove('%s')\""


@pytest.mark.parametrize("wrapper", ["eval", "builtin eval", "bash -c", "sh -c", "env -C %s eval" % ABS])
def test_deleted_targets_reads_the_delete_inside_shell_code(wrapper):
    """A delete inside an `eval` or `bash -c` body is extracted as `written_targets` extracts its writes."""
    import shlex
    command = "%s %s" % (wrapper, shlex.quote(_REMOVE % "gone.py"))
    rows = writes.deleted_targets(command, ROOT)
    assert [row.path for row in rows] == ["gone.py"], (command, rows)


def test_deleted_targets_reads_the_directory_a_shell_body_moves_into(tmp_path):
    import shlex
    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    command = "eval %s" % shlex.quote("cd %s; %s" % (sub.as_posix(), _REMOVE % "gone.py"))
    rows = writes.deleted_targets(command, root.as_posix())
    assert [(row.path, row.base) for row in rows] == [("gone.py", sub.as_posix())], rows


def test_deleted_targets_leaves_a_dry_shell_run_and_an_unread_eval_alone():
    import shlex
    assert writes.deleted_targets("bash -n -c %s" % shlex.quote(_REMOVE % "gone.py"), ROOT) == []
    assert writes.deleted_targets('eval "$BODY"', ROOT) == []


@pytest.mark.parametrize("command", [
    "enable -n cd; cd sub; echo x > f",
    "trap 'cd %s' DEBUG; echo x > f" % ABS,
    "shopt -s cdable_vars; cd sub; echo x > f",
])
def test_a_command_that_changes_what_a_later_cd_runs_leaves_the_base_unknown(command):
    rows = [row for row in writes.written_targets(command, "Bash", ROOT) if row.path == "f"]
    assert [row.base for row in rows] == [None], (command, rows)


def test_an_inert_shopt_option_keeps_the_base(tmp_path):
    root = tmp_path / "root"
    sub = root / "sub"
    sub.mkdir(parents=True)
    command = "shopt -s nullglob; cd %s; echo x > f" % sub.as_posix()
    rows = [row for row in writes.written_targets(command, "Bash", root.as_posix()) if row.path == "f"]
    assert [row.base for row in rows] == [sub.as_posix()], rows


# The shell code a git call runs (`_git_options.code`) is read as a `bash -c` body is: each write it makes is a row,
# at the directory git runs it in (the call's own where that is the top of the work tree), and the git call itself
# writes a path its words do not name unless every body is one word the walk trusts.
@pytest.mark.parametrize("command,path", [
    ("git rebase -x 'echo x > /abs/f' HEAD~1", "/abs/f"),
    ("git rebase --exec='cp a /abs/f' HEAD~1", "/abs/f"),
    ("git -c alias.z='!tee /abs/f' z", "/abs/f"),
    ("git bisect run sh -c 'echo x > /abs/f'", "/abs/f"),
    ("git submodule foreach 'echo x > /abs/f'", "/abs/f"),
    ("git difftool -y -x 'cp a /abs/f' HEAD~1", "/abs/f"),
    ("git filter-branch --tree-filter 'echo x > /abs/f' HEAD", "/abs/f"),
    ("git -c core.pager='tee /abs/f' grep -O x", "/abs/f"),
    ("GIT_EDITOR='tee /abs/f' git commit", "/abs/f"),
    ("export GIT_SSH_COMMAND='tee /abs/f'; git fetch", "/abs/f"),
    ("git fetch --upload-pack 'tee /abs/f; git-upload-pack' o", "/abs/f"),
    ("git -c filter.x.smudge='tee /abs/f' checkout .", "/abs/f"),
    ("git config alias.z '!tee /abs/f'", "/abs/f"),
    ("sudo git rebase -x 'echo x > /abs/f' HEAD~1", "/abs/f"),
    # an `ext::` URL's command, the configuration a call sets through its environment, an alias it sets for itself
    ("git fetch 'ext::sh -c cp% a% /abs/f' main", "/abs/f"),
    ("git clone 'ext::tee /abs/f' d", "/abs/f"),
    ("git -c url.'ext::tee /abs/f'.insteadOf=o: fetch o:r", "/abs/f"),
    ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.editor GIT_CONFIG_VALUE_0='tee /abs/f' git commit", "/abs/f"),
    ("git -c alias.r=\"rebase -x 'tee /abs/f'\" r HEAD~1", "/abs/f"),
    # a hook or a script the same command writes before git runs it
    ("echo 'tee /abs/f' > .git/hooks/pre-commit; git commit -m x", "/abs/f"),
    ("cat > .git/hooks/post-commit <<'EOF'\n#!/usr/bin/env python3\nopen('/abs/f', 'w')\nEOF\ngit commit -m x", "/abs/f"),
    ("echo 'tee /abs/f' > h/pre-commit; git -c core.hooksPath=h commit", "/abs/f"),
    ("echo 'tee /abs/f' > /abs/h/pre-commit; GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath "
     "GIT_CONFIG_VALUE_0=/abs/h git commit", "/abs/f"),
    ("git config core.hooksPath h && echo 'tee /abs/f' > h/reference-transaction && git branch b", "/abs/f"),
    ("echo 'tee /abs/f' > t/hooks/post-checkout; git clone --template=t u d", "/abs/f"),
    ("echo 'tee /abs/f' > /abs/s.sh; git rebase -x 'bash /abs/s.sh' HEAD~1", "/abs/f"),
    ("echo 'tee /abs/f' > s.sh; bash -c 'bash s.sh'", "/abs/f"),
    # a configuration file the same command writes, which git reads: global, system, the repository's, an include
    ("printf '[core]\\n\\teditor = tee /abs/f\\n' > c; GIT_CONFIG_GLOBAL=c git commit", "/abs/f"),
    ("printf '[core]\\n\\teditor = tee /abs/f\\n' > c; GIT_CONFIG_SYSTEM=c git commit", "/abs/f"),
    ("printf '[core]\\n\\teditor = tee /abs/f\\n' >> .git/config; git commit", "/abs/f"),
    ("printf '[core]\\n\\teditor = tee /abs/f\\n' > /abs/c; git -c include.path=/abs/c commit", "/abs/f"),
    ("printf '[include]\\n\\tpath = /abs/d\\n' > /abs/c; printf '[alias]\\n\\tz = !tee /abs/f\\n' > /abs/d; "
     "GIT_CONFIG_GLOBAL=/abs/c git z", "/abs/f"),
    ("printf '[core]\\n\\thooksPath = h\\n' > c; echo 'tee /abs/f' > h/pre-commit; GIT_CONFIG_GLOBAL=c git commit",
     "/abs/f"),
    ("printf '[sequence]\\n\\teditor = \"tee /abs/f\"\\n' > c; GIT_CONFIG_GLOBAL=c git rebase -i HEAD~1", "/abs/f"),
])
def test_a_write_in_the_code_a_git_call_runs_is_a_row(command, path):
    assert path in [row.path for row in writes.written_targets(command, "Bash", "/w")], command


@pytest.mark.parametrize("command", [
    "git log --format='echo x > /abs/f'", "git commit -m 'echo x > /abs/f'", "git -c user.name='tee /abs/f' log",
    "echo git", "git grep 'git rebase -x \"echo x > /abs/f\"'",
    "git fetch 'ext::sh -c echo%20x%20>%20/abs/f' main",  # git refuses the placeholder `%2`
    "echo 'tee /abs/f' > .git/hooks/notes; git commit -m x",  # no hook name
    "git commit -m x; echo 'tee /abs/f' > .git/hooks/pre-commit",  # written after the call
    "echo 'tee /abs/f' > other/pre-commit; git commit -m x",  # no hooks directory the call reads
    "printf '[core]\\n\\teditor = tee /abs/f\\n' > c; git commit",  # a file git does not read
    "git commit; printf '[core]\\n\\teditor = tee /abs/f\\n' > c; GIT_CONFIG_GLOBAL=c true",  # read by no git call
    "printf '[user]\\n\\tname = tee /abs/f\\n' > c; GIT_CONFIG_GLOBAL=c git commit",  # a key that names no program
])
def test_a_git_word_that_is_data_is_no_row(command):
    assert "/abs/f" not in [row.path for row in writes.written_targets(command, "Bash", "/w")], command


def test_a_body_git_runs_at_the_top_is_placed_from_the_call_only_where_the_call_runs_there(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "sub").mkdir()
    top, sub = tmp_path.as_posix(), (tmp_path / "sub").as_posix()
    rows = lambda command, cwd: [(row.path, row.base) for row in writes.written_targets(command, "Bash", cwd)]
    assert rows("git rebase -x 'echo x > f' HEAD~1", top) == [("f", top)]
    assert rows("git rebase -x 'echo x > f' HEAD~1", sub) == [("f", None)]  # git runs it at the top, not here
    # a literal `-C` places the call, and git runs the body at that repository's top (one reading with `_git_commit`);
    # an unread one, a `--git-dir` or a `--work-tree` leaves it unknown
    assert rows("git -C %s rebase -x 'echo x > f' HEAD~1" % top, sub) == [("f", top)]
    assert rows("git -C \"$D\" rebase -x 'echo x > f' HEAD~1", top) == [("f", None)]
    assert rows("git --work-tree=%s rebase -x 'echo x > f' HEAD~1" % top, top) == [("f", None)]
    # inside the top (each submodule, filter-branch's scratch tree): placed at the top that holds it
    assert rows("git submodule foreach 'echo x > f'", top) == [("f", top)]
    assert rows("git filter-branch --tree-filter 'echo x > f' HEAD", top) == [("f", top)]
    # away: a `-d` scratch tree, the remote repository
    assert rows("git filter-branch -d /t --tree-filter 'echo x > f' HEAD", top) == [("f", None)]
    assert rows("git fetch --upload-pack 'echo x > f; git-upload-pack' o", top) == [("f", None)]
    # a clone runs its `ext::` command where the call runs; a fetch runs it at the top
    assert rows("git clone 'ext::tee f' d", sub) == [("f", sub)]
    assert rows("git fetch 'ext::tee f' main", sub) == [("f", None)]
    # a hook runs at the top whose hooks directory holds the file the command wrote
    hook = [r for r in rows("echo 'echo x > f' > ../.git/hooks/pre-commit; git commit -m x", sub) if r[0] == "f"]
    assert hook == [("f", top)], hook


@pytest.mark.parametrize("args,proved", [
    (["filter-branch", "--tree-filter", "rm -rf x", "HEAD"], False),
    (["filter-branch", "--subdirectory-filter", "d", "HEAD"], True),
    (["-c", "core.editor=true", "commit", "-m", "x"], True),
    (["-c", "core.editor=vi", "commit", "-m", "x"], False),
    (["-c", "sequence.editor=:", "rebase", "-i", "HEAD~1"], True),
    (["config", "core.editor", "true"], True),
    (["config", "core.editor", "vi"], False),
    (["config", "--unset", "core.editor"], True),
    (["-c", "alias.z=!true", "status"], True),
    (["-c", "alias.ci=commit", "ci", "-m", "x"], True),  # the alias the call sets is the commit git runs
    (["-c", "alias.ci=-c core.editor=vi commit", "ci"], False),
    (["fetch", "ext::sh -c cp% a% f", "main"], False),
])
def test_a_git_call_whose_code_the_walk_trusts_writes_only_what_its_form_names(args, proved):
    assert (writes._git_writes(args) is not None) is proved, args


def test_the_first_target_a_body_binds_does_not_depend_on_hash_order():
    """O1: the targets a python body binds come back in the order the body binds them, whatever PYTHONHASHSEED is."""
    import subprocess
    code = ("import sys; sys.path.insert(0, %r); import _shell_writes as w; "
            "print(w._body_targets(\"a = 'p1'; b = 'p2'; c = 'p3'\\nopen(c, 'w'); open(a, 'w'); open(b, 'w')\"))"
            % str(Path(writes.__file__).parent))
    seen = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env=dict(os.environ, PYTHONHASHSEED=str(seed))).stdout.strip() for seed in range(6)}
    assert seen == {"['p1', 'p2', 'p3']"}, seen


@pytest.mark.parametrize("command,path", [
    ("D=%s; echo x > $D/f", "%s/f"),
    ("D=%s; echo x >> \"$D/f\"", "%s/f"),
    ("D=%s; echo x | tee $D/f", "%s/f"),
    ("D=%s; cp a $D/f", "%s/f"),
    ("D=%s; mv a ${D}/f", "%s/f"),
    ("D=%s; install a $D/f", "%s/f"),
    ("D=%s; ln -s a $D/f", "%s/f"),
    ("D=%s; cp -t $D a", "%s/a"),
    ("D=%s; sed -i s/a/b/ $D/f", "%s/f"),
    ("D=%s; touch $D/f", "%s/f"),
    ("D=%s; truncate -s 0 $D/f", "%s/f"),
    ("D=%s; dd if=a of=$D/f", "%s/f"),
    ("D=%s; sort -o $D/f a", "%s/f"),
    ("D=%s; F=f; echo x > \"$D/$F\"", "%s/f"),
    ("D=%s; python3 -c \"open('$D/f', 'w')\"", "%s/f"),
    ("D=%s; C=cp; $C a $D/f", "%s/f"),
    ("D=%s; bash -c \"echo x > $D/f\"", "%s/f"),
])
def test_a_target_the_walk_holds_is_read_as_bash_passes_it(command, path):
    """A write target is the word bash passes: a name the walk holds is read through its value, in every form the
    reader names, as the git reader reads `-C`."""
    rows = writes.written_targets(command % ABS, "Bash", ROOT)
    assert path % ABS in [row.path for row in rows], rows


@pytest.mark.parametrize("command,path", [
    ("echo x > $UNSET/f", "$UNSET/f"),
    ("D=%s; echo x > '$D/f'" % ABS, "$D/f"),
    ("D='a b'; echo x > $D/f", "$D/f"),
])
def test_a_target_the_walk_does_not_hold_stays_as_typed(command, path):
    """A word the walk does not hold (an unset name, a quoted `$`, a value bash would split) keeps its text, so each
    caller keeps the posture it documents for it."""
    assert [row.path for row in writes.written_targets(command, "Bash", ROOT)] == [path]


def test_a_delete_the_walk_holds_is_read_as_bash_passes_it():
    command = "D=%s; python3 -c \"import os; os.remove('$D/f')\"" % ABS
    assert [row.path for row in writes.deleted_targets(command, ROOT)] == [ABS + "/f"]


def test_a_row_says_whether_its_path_reads_a_held_value():
    """`held` marks a path the walk reads through a value, which the text alone does not spell: the harness-write guard
    leaves those rows to its post-call check."""
    command = "D=%s; echo x > $D/f; echo y > %s/g; cp a $D/h; C=cp; $C a %s/i" % (ABS, ABS, ABS)
    rows = {(row.path, row.held) for row in writes.written_targets(command, "Bash", ROOT)}
    assert rows == {(ABS + "/f", True), (ABS + "/g", False), (ABS + "/h", True), (ABS + "/i", False)}, rows


@pytest.mark.parametrize("args,reads_only", [
    (["-n", "s.sh"], True), (["-xn", "s.sh"], True), (["-o", "pipefail", "-n", "s.sh"], True),
    (["-O", "extglob", "-n", "s.sh"], True), (["--rcfile", "r", "-n"], True), (["-o", "pipefail", "s.sh"], False),
    (["s.sh", "-n"], False), (["-c", "x", "-n"], False), (["-o", "noexec"], False),
])
def test_a_shell_that_only_reads_its_program_is_read_past_its_option_values(args, reads_only):
    """F1: `-n` among a shell's leading options, past an option's value word (`-o pipefail`), runs nothing."""
    assert writes._reads_only(args) is reads_only, args
