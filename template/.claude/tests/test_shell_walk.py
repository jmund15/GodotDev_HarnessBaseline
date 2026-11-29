"""The command walk (`hooks/_shell_walk.py`): one home for what a shell holds at each point of a command.

The walk serves the delete floor, the own-worktree proof and the commit seam, so a module named for the seam must not
keep a second path to it: a name `_shell_walk.py` defines is read from `_shell_walk` and from nowhere else.
"""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
ROOT = HOOKS.parent.parent
SEAM = "_git_commit"
sys.path.insert(0, str(HOOKS))
import _shell_walk as walk  # noqa: E402
from _shell_lex import parse, simples  # noqa: E402


def defined_names(source):
    """The names a module's top level defines: defs, classes and assignment targets (never its imports)."""
    names = set()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def second_paths(source, names):
    """(line, name) of each read of a `names` member through the seam: `from _git_commit import name`, and
    `name` as an attribute of anything bound to `_git_commit` (`import _git_commit`, `import _git_commit as seam`) or
    of an attribute spelled `_git_commit` (`pre_bash_dispatch._git_commit.name`). The parse reads aliases and
    continuation lines a line search for `_git_commit.name` misses."""
    tree = ast.parse(source)
    bound = {SEAM}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bound |= {alias.asname or alias.name for alias in node.names if alias.name == SEAM}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == SEAM:
            found += [(node.lineno, alias.name) for alias in node.names if alias.name in names]
        elif isinstance(node, ast.Attribute) and node.attr in names:
            owner = node.value
            if (isinstance(owner, ast.Name) and owner.id in bound) or (
                    isinstance(owner, ast.Attribute) and owner.attr == SEAM):
                found.append((node.lineno, node.attr))
    return sorted(set(found))


def test_the_scan_sees_each_second_path():
    names = {"resolve_cd", "_UNPROVABLE"}
    source = "\n".join([
        "import _git_commit",
        "import _git_commit as seam",
        "from _git_commit import (",
        "    run_git,",
        "    resolve_cd,",
        ")",
        "_git_commit.resolve_cd(a, b)",
        "seam._UNPROVABLE",
        "dispatch._git_commit.resolve_cd(a, b)",
        "_git_commit.run_git(a)",
        "other.resolve_cd(a, b)",
        "from _shell_walk import resolve_cd",
    ])
    assert second_paths(source, names) == [(3, "resolve_cd"), (7, "resolve_cd"), (8, "_UNPROVABLE"),
                                           (9, "resolve_cd")]


def test_the_walk_has_one_home():
    names = defined_names((HOOKS / "_shell_walk.py").read_text(encoding="utf-8"))
    assert {"LiteralValues", "literal_values", "expand_literal", "resolve_cd", "_head"} <= names
    listed = subprocess.run(["git", "grep", "-l", SEAM, "--", "*.py"], cwd=ROOT, capture_output=True, text=True,
                            encoding="utf-8", check=True).stdout.split()
    offenders = {}
    for name in listed:
        found = second_paths((ROOT / name).read_text(encoding="utf-8"), names)
        if found:
            offenders[name] = found
    assert not offenders, f"read these from hooks/_shell_walk.py, not from _git_commit: {offenders}"


# -- classify: one effect per simple command, from one table of builtin rows and one set of trusted readers --------


def effect_of(command, state=None, redefined=()):
    """The effect of `command`'s first simple command, read with no walk around it."""
    tree = parse(command).tree
    return walk.classify(next(iter(simples(tree))), state or {}, frozenset(redefined), command)


def view(effect):
    """What an effect decides, as the fields that differ from a command that does nothing."""
    fields = {"removes": effect.removes, "unread": effect.unread, "sticky": effect.sticky,
              "outcome": effect.outcome if effect.outcome != "both" else None,
              "exports": effect.exports or None, "exports_unknown": effect.exports_unknown,
              "eval_body": effect.eval_body, "assign": effect.assign,
              "move": (effect.move[0], [word.value for word in effect.move[1]]) if effect.move else None}
    return {name: value for name, value in fields.items() if value not in (False, None)}


# One row per BUILTINS name: a command that reads through it, and the effect it has. Adding a builtin is a row here
# and a row in `BUILTINS`; `test_every_builtin_row_has_a_case` fails when one is missing.
BUILTIN_CASES = {
    "cd": ("cd /x", {"move": ("cd", ["/x"])}),
    "pushd": ("pushd /x", {"move": ("pushd", ["/x"])}),
    "popd": ("popd", {"move": ("popd", [])}),
    "export": ("export A=1", {"exports": {"A": True}, "assign": ("A", "1")}),
    "unset": ("unset A", {"exports": {"A": False}}),
    "declare": ("declare -x A=1", {"removes": True, "exports": {"A": True}}),
    "typeset": ("typeset +x A", {"removes": True, "exports": {"A": False}}),
    "local": ("local -x A", {"removes": True, "exports": {"A": True}}),
    "readonly": ("readonly A=1", {"removes": True}),
    "read": ("read A", {}),
    "printf": ("printf x", {}),
    "echo": ("echo x", {}),
    "test": ("test -d x", {}),
    "[": ("[ -d x ]", {}),
    "pwd": ("pwd", {}),
    "type": ("type ls", {}),
    "true": ("true", {"outcome": "ok"}),
    ":": (":", {"outcome": "ok"}),
    "false": ("false", {"outcome": "fail"}),
    "exit": ("exit 1", {"removes": True, "outcome": "none"}),
    "eval": ("eval 'cd /x'", {"eval_body": "cd /x"}),
    "source": ("source f", {"removes": True, "unread": "source"}),
    ".": (". f", {"removes": True, "unread": "source"}),
    "trap": ("trap x DEBUG", {"removes": True, "sticky": True}),
}


@pytest.mark.parametrize("name", sorted(BUILTIN_CASES))
def test_a_builtin_row_has_its_effect(name):
    command, expected = BUILTIN_CASES[name]
    assert view(effect_of(command)) == expected


def test_every_builtin_row_has_a_case():
    assert set(walk.BUILTINS) == set(BUILTIN_CASES)


@pytest.mark.parametrize("name", sorted(walk.READERS))
def test_a_reader_leaves_every_path_in_place(name):
    assert view(effect_of(name + " f")) == {}


def test_a_reader_is_no_builtin_row():
    assert not set(walk.READERS) & set(walk.BUILTINS)


@pytest.mark.parametrize("command, expected", [
    ("rm -rf x", {"removes": True}),
    ("git status", {"removes": True}),
    ("/bin/cat f", {"removes": True}),
    ("$D/rm x", {"removes": True}),
    ("trap x EXIT", {"removes": True}),
    ("X=1", {"assign": ("X", "1")}),
    ("X=$(f)", {}),
    ("X=1 cat f", {}),
    ("builtin cd /x", {"move": ("cd", ["/x"])}),
    ("command -p cd /x", {"move": ("cd", ["/x"])}),
])
def test_a_program_without_a_row_removes_and_a_prefix_assignment_sets_nothing(command, expected):
    assert view(effect_of(command)) == expected


@pytest.mark.parametrize("command, state, redefined, cause", [
    ("$X f", {}, (), "program word"),
    ("`f` x", {}, (), "program word"),
    ("f x", {}, ("f",), "defined name"),
    ("source f", {}, (), "source"),
    ("eval $X", {}, (), "eval"),
    ("eval 'a' $X", {}, (), "eval"),
])
def test_each_unread_cause_marks_the_command_unread_and_removing(command, state, redefined, cause):
    effect = effect_of(command, state, redefined)
    assert (effect.unread, effect.removes) == (cause, True)


def test_a_head_the_state_holds_reads_as_that_program():
    assert view(effect_of("$X /y", {"X": "cd"})) == {"move": ("cd", ["/y"])}
    assert view(effect_of("$X f", {"X": "cat"})) == {}
    assert view(effect_of("$X f", {"X": "rm"})) == {"removes": True}
    assert view(effect_of("$X f", {"X": "f"}, ("f",)))["unread"] == "defined name"


def test_an_assignment_reads_its_value_without_the_names_the_command_mentions():
    assert effect_of("X=$X").assign is None
    assert effect_of("X=$Y", {"Y": "v"}).assign == ("X", "v")
    assert effect_of("PWD=/x").assign is None
    assert effect_of("X='a b'").assign == ("X", "a b")


def test_an_export_flag_or_name_the_walk_cannot_read_leaves_exports_unknown():
    assert effect_of("export $N").exports_unknown
    assert effect_of("export -$F A").exports_unknown
    assert not effect_of("export -n A").exports_unknown
    assert effect_of("export -n A").exports == {"A": False}
    assert effect_of("declare -x A +x B").exports == {"A": True, "B": False}
    assert effect_of("export A -n B").exports == {"A": True, "B": False}


def test_an_effect_is_read_the_same_for_a_loop_and_a_body():
    """`_writes` and `_body_inert` read heads with no state: a head holding `$` is unread, a `cd` moves."""
    assert effect_of("cd $D").move is not None
    assert walk.classify(next(iter(simples(parse("$A").tree))), {"A": "cd"}, frozenset(), "$A").move is not None
    assert effect_of("$A").unread == "program word"


def test_a_call_with_no_lexer_holds_an_unread_body(monkeypatch):
    """With the lexer import failed (`walk` None), the current-body check reads the call as unread, never raises."""
    monkeypatch.setattr(walk, "walk", None)
    assert walk._holds_current_body("cd /x; rm -rf y") is True


def test_an_unread_row_removes_whatever_its_removes_flag_says(monkeypatch):
    """Every unread effect may run a remover (the Effect contract), so a row written unread with `removes` False
    still leaves a later cd uncertain."""
    monkeypatch.setitem(walk.BUILTINS, "mapfile", walk.Row(False, lambda head, operands, state: {"unread": "callback"}))
    values = walk.LiteralValues("mapfile -C cb x")
    values._apply(walk.Effect(unread="callback"), {})
    assert values._removal_unknown is True


def test_a_body_before_a_later_command_leaves_its_directory_unknown():
    """A substitution body the walk does not trust may have removed or replaced the directory the shell stands in,
    so the directory a later command runs in is unknown — even when a `cd` to the shell's own path made both of its
    outcomes spell one path."""
    command = "cd /root; H=$(git rev-parse HEAD); git status --short"
    values = walk.LiteralValues(command, "/root")
    assert values.at(command.index("git status")).get("PWD") is None


def test_a_body_after_the_guarded_command_leaves_its_directory_certain():
    """A body runs at its own point of the call, never before an earlier list item: a `cd` to the shell's own path,
    a command, then a substitution leave that command's directory certain. (The untrusted body was read call-wide
    here, which denied a real commit whose body came after it.)"""
    command = "cd /root; git commit -q -F msg -- a; H=$(git log -1 --format=%h); true"
    values = walk.LiteralValues(command, "/root")
    assert values.at(command.index("git commit")).get("PWD") == "/root"
