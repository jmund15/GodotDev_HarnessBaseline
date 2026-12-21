"""The one production of the code a shell command holds (`hooks/_shell_code.py`): which bodies a command holds, where
each starts, and where the reading stops. Each guard's proof asserts its own decision over this reading; this file
asserts the reading itself.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import _shell_code as sc  # noqa: E402

ROOT = "C:/root" if os.name == "nt" else "/root"


def held(command, cwd=ROOT):
    """(depth, kind, origin, text) of each piece below the command."""
    return [(p.depth, p.kind, p.origin, p.text.strip()) for p in sc.pieces(command, cwd)[1:]]


@pytest.mark.parametrize("command,origin", [
    ("echo 'rm x' > s.sh; bash s.sh", "file"),
    ("echo 'rm x' > s.sh; . ./s.sh", "file"),
    ("echo 'rm x' > s.sh; ./s.sh", "file"),
    ("echo 'rm x' > s.sh; bash < s.sh", "inline"),
    ("echo 'rm x' > s.sh; cat s.sh | bash", "inline"),
    ("echo 'rm x' > a.sh; cp a.sh b.sh; bash b.sh", "file"),
    ("bash -c \"echo 'rm x' > s.sh\"; bash s.sh", "file"),
    ("echo $(echo 'rm x' > s.sh; bash s.sh)", "file"),
    ("bash <<< 'rm x'", "inline"),
    ("echo 'rm x' > .git/hooks/pre-commit; git commit -m m", "file"),
    ("printf '[core]\\n\\teditor = rm x\\n' > c; GIT_CONFIG_GLOBAL=c git commit", "git"),
    ("python3 -c \"import os; os.system('rm x')\"", "python"),
])
def test_a_body_the_command_holds_is_a_piece(command, origin):
    assert any(found[2] == origin and found[3] == "rm x" for found in held(command)), held(command)


@pytest.mark.parametrize("command", [
    "bash s.sh",  # a file the command did not write is outside its text
    "bash s.sh; echo 'rm x' > s.sh",  # written after it runs
    "echo 'rm x' > s.sh; cd \"$D\"; bash s.sh",  # a relative name from a directory the text does not fix
    "echo 'rm x' > s.sh; bash -n s.sh",  # a shell that only reads the program
    "echo 'rm x' > s.sh; cat s.sh",  # data
    "echo 'rm x' > .git/hooks/notes; git commit -m m",  # no hook name
])
def test_code_the_text_does_not_hold_is_no_piece(command):
    assert not any(found[3] == "rm x" for found in held(command)), held(command)


def test_a_script_git_runs_is_read_from_the_top_git_runs_it_at(tmp_path):
    (tmp_path / ".git").mkdir()
    command = "echo 'rm x' > s.sh; git rebase -x 'bash s.sh' HEAD~1"
    assert ("file", "rm x") in [(found[2], found[3]) for found in held(command, tmp_path.as_posix())]
    assert "rm x" not in [found[3] for found in held(command)]  # no top here: the relative script is unread


def test_a_value_the_walk_does_not_hold_stays_its_text():
    assert ("$X",) in [(found[3],) for found in held('bash -c "$X"')]
    assert "rm x" in [found[3] for found in held("X='rm x'; bash -c \"$X\"")]


def test_each_body_starts_where_it_runs(tmp_path):
    (tmp_path / "sub").mkdir()
    root, sub = tmp_path.as_posix(), (tmp_path / "sub").as_posix()
    norm = lambda path: path and os.path.normcase(os.path.normpath(path))  # noqa: E731
    bases = {p.text: norm(p.base) for p in sc.pieces("cd sub; bash -c 'cd /; true'; bash -c 'x'; trap 'y' EXIT",
                                                     root)[1:]}
    assert bases == {"cd /; true": norm(sub), "x": norm(sub), "y": None}, bases  # a body's own move stays in it; a trap fires later


def test_a_child_shell_holds_the_exports_only():
    child = sc.pieces("export E=v; U=u; bash -c 'x'", ROOT)[1]
    assert (child.entry, child.values.at(0).get("E"), child.values.at(0).get("U")) == ("child", "v", None)
    sub = sc.pieces("U=u; echo $(x)", ROOT)[1]
    assert (sub.entry, sub.values.at(0).get("U")) == ("subshell", "u")


def test_an_unknown_directory_still_meets_a_file_by_its_relative_name():
    pieces = sc.pieces("echo 'rm x' > s.sh; bash s.sh", None)
    assert [(p.text.strip(), p.base) for p in pieces[1:]] == [("rm x", None)]


def test_the_walk_yields_shell_pieces_and_skips_another_language():
    walked = [(kind, text.strip(), depth) for kind, text, _segments, depth in
              sc.walk("python3 -c \"import os; os.system('rm x')\"", ROOT)]
    assert walked[1:] == [("sh", "rm x", 2)], walked


def test_reading_a_python_launch_raises_no_warning():
    """A hook's stderr reaches the agent beside a block, so a warning Python raises while parsing the launched program
    (an invalid escape) is no output of the reading."""
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        walked = [text.strip() for _kind, text, _segments, _depth in
                  sc.walk("python3 -c 'import os; s = \"\\d\"; os.system(\"rm x\")'", ROOT)]
    assert walked[1:] == ["rm x"], walked
    assert [str(w.message) for w in caught] == []


def test_a_hook_that_runs_git_is_read_once():
    hooks = [p for p in sc.pieces("echo 'git commit -m m' > .git/hooks/pre-commit; git commit -m m", ROOT)
             if p.origin == "file"]
    assert len(hooks) == 1, [(p.depth, p.text) for p in hooks]


def test_the_reading_stops_at_the_walk_depth():
    command = "echo $(" * 12 + "x" + ")" * 12
    assert max(p.depth for p in sc.pieces(command, ROOT)) == 8


@pytest.mark.parametrize("args,printed", [
    (["a\\tb %s|\\n", "x"], "a\tb x|\n"),
    (["%s-", "a", "b"], "a-b-"),  # the format repeats while arguments remain
    (["%b", "p\\nq"], "p\nq"),
    (["%d %%", "7"], "7 %"),
    (["-v", "V", "x"], ""),  # assigns, prints nothing
    (["\\101\\x42"], "AB"),
])
def test_printf_prints_its_format(args, printed):
    assert sc._printf(args) == printed


@pytest.mark.parametrize("args,printed", [
    (["-e", "a\\nb"], "a\nb"), (["a\\nb"], "a\\nb"), (["-n", "a"], "a"), (["-eE", "a\\nb"], "a\\nb"),
])
def test_echo_reads_escapes_only_under_e(args, printed):
    assert sc._echo(args) == printed


def test_a_configuration_file_reads_as_git_reads_it():
    text = ('[core]\n\teditor = "tee f"  # c\n\tbare\n[remote "O.x"]\n\turl = a\\\n b\n[Include]\n\tpath = /i\n'
            '[bad\n')
    assert sc.config_items(text) == ["core.editor=tee f", "core.bare=true", "remote.O.x.url=a b", "include.path=/i",
                                     sc.UNREAD]


@pytest.mark.parametrize("command", [
    "S=s.sh; echo 'rm x' > $S; bash s.sh",
    "S=s.sh; echo 'rm x' > s.sh; bash $S",
    "X='rm x'; echo \"$X\" > s.sh; bash s.sh",
    "X='rm x'; bash <<< \"$X\"",
    "S=s.sh; echo 'rm x' > s.sh; bash < $S",
    "D=d; echo 'rm x' > a.sh; cp a.sh $D.sh; bash d.sh",
])
def test_a_word_the_walk_holds_is_read_as_bash_passes_it(command):
    """The file map and the program a segment runs read each word through the walk's values."""
    assert any(found[3] == "rm x" for found in held(command)), held(command)


def test_a_launch_after_os_chdir_is_unplaced_unless_its_cwd_is_absolute():
    """F2: after `os.chdir` a relative `cwd=` is read from the directory the program moved to, which the walk does not
    hold; an absolute one still places the launch."""
    import _shell_lex
    program = "import os, subprocess; os.chdir('/x'); subprocess.run(['git', 'status'], cwd=%r)"
    assert [launch.cwd for launch in _shell_lex.python_launches(program % ".")] == [None]
    assert [launch.cwd for launch in _shell_lex.python_launches(program % "/y")] == ["/y"]


@pytest.mark.parametrize("env,owned", [
    ("", False), (", env=None", False), (", env=os.environ", False), (", env={}", True), (", env={'A': '1'}", True),
])
def test_a_launch_owns_its_environment_only_where_it_passes_another(env, owned):
    """F4: `env=None` and `env=os.environ` hand the launched command the program's own environment, which holds the
    shell's exports; any other value is an environment the program builds."""
    import _shell_lex
    program = "import os, subprocess; subprocess.run(['git', 'status']%s)" % env
    assert [launch.env for launch in _shell_lex.python_launches(program)] == [owned]


@pytest.mark.parametrize("command", [
    "export G=x; xargs sh -c 'echo $G' < /dev/null",
    "export G=x; find . -exec sh -c 'echo $G' \\;",
    "export G=x; watch 'echo $G'",
    "export G=x; git rebase -x 'echo $G' HEAD~1",
    "export G=x; pwsh -Command 'echo $env:G'",
])
def test_a_body_a_program_runs_holds_the_shells_exports(command):
    """F3: a program that runs a body (`xargs`, `find -exec`, `watch`, `pwsh -Command`, git's code) hands it the
    environment it inherits, so the body holds the shell's exports."""
    body = [p for p in sc.pieces(command, ROOT)[1:] if p.depth == 1 and p.entry == "owned"]
    assert body and all(p.values.at(0).get("G") == "x" for p in body), [(p.text, p.known) for p in body]
