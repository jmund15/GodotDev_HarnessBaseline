"""The command walk (`hooks/_shell_walk.py`): one home for what a shell holds at each point of a command.

The walk serves the delete floor, the own-worktree proof and the commit seam, so a module named for the seam must not
keep a second path to it: a name `_shell_walk.py` defines is read from `_shell_walk` and from nowhere else.
"""
import ast
import os
import shutil
import subprocess
import sys
import time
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


IFS = {"IFS": " \t\n"}  # the walk seeds bash's default


def effect_of(command, state=None, redefined=()):
    """The effect of `command`'s first simple command, read with no walk around it."""
    tree = parse(command).tree
    return walk.classify(next(iter(simples(tree))), IFS if state is None else state,
                         walk.Meaning(frozenset(redefined)), command)


def view(effect):
    """What an effect decides, as the fields that differ from a command that does nothing."""
    fields = {"removes": effect.removes, "unread": effect.unread, "sticky": effect.sticky,
              "outcome": effect.outcome if effect.outcome != "both" else None,
              "exports": effect.exports or None, "unsets": effect.unsets or None,
              "eval_body": effect.eval_body, "assigns": effect.assigns or None, "errexit": effect.errexit,
              "allexport": effect.allexport,
              "move": (effect.move[0], [word.value for word in effect.move[1]]) if effect.move else None}
    return {name: value for name, value in fields.items() if value not in (False, None)}


# One row per BUILTINS name: a command that reads through it, and the effect it has. Adding a builtin is a row here
# and a row in `BUILTINS`; `test_every_builtin_row_has_a_case` fails when one is missing.
BUILTIN_CASES = {
    "cd": ("cd /x", {"move": ("cd", ["/x"])}),
    "pushd": ("pushd /x", {"move": ("pushd", ["/x"])}),
    "popd": ("popd", {"move": ("popd", [])}),
    "export": ("export A=1", {"exports": {"A": True}, "assigns": (("A", "1", True),), "outcome": "ok"}),
    "unset": ("unset A", {"unsets": frozenset({"A"})}),
    "declare": ("declare -x A=1", {"exports": {"A": True}, "assigns": (("A", "1", True),)}),
    "typeset": ("typeset +x A", {"exports": {"A": False}}),
    "local": ("local -x A", {"exports": {"A": True}}),
    "readonly": ("readonly A=1", {"assigns": (("A", "1", True),)}),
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
    "exit": ("exit 1", {"outcome": "none"}),
    "return": ("return 1", {"outcome": "none"}),
    "exec": ("exec true", {"removes": True, "outcome": "none"}),
    "set": ("set -e", {"errexit": True}),
    "shopt": ("shopt -s nullglob", {}),
    "getopts": ("getopts ab o", {}),
    "wait": ("wait -p v", {}),
    "mapfile": ("mapfile -t L", {}),
    "readarray": ("readarray L", {}),
    "let": ("let n=1+2", {}),
    "alias": ("alias ll='ls -l'", {}),
    "hash": ("hash -p /bin/true cat", {}),
    "enable": ("enable -n cd", {"removes": True, "sticky": True}),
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
    ("git stash", {"removes": True}), ("git checkout -- .", {"removes": True}),
    ("git -c core.fsmonitor=x status", {"removes": True}), ("GIT_EXTERNAL_DIFF=x git diff", {"removes": True}),
    ("/bin/cat f", {"removes": True}),
    ("$D/rm x", {"removes": True}),
    ("trap x EXIT", {"removes": True, "sticky": True}),
    ("exec 2>&1", {"removes": True}),
    ("X=1", {"assigns": (("X", "1", True),), "outcome": "ok"}),
    ("X=$(f)", {}),
    ("X=1 cat f", {}),
    ("builtin cd /x", {"move": ("cd", ["/x"])}),
    ("command -p cd /x", {"move": ("cd", ["/x"])}),
])
def test_a_program_without_a_row_removes_and_a_prefix_assignment_sets_nothing(command, expected):
    assert view(effect_of(command)) == expected


@pytest.mark.parametrize("command, removes", [
    ("git status", False), ("git rev-parse HEAD", False), ("git hash-object -w f", False),
    ("git stash", True), ("git checkout -- .", True), ("GIT_EXTERNAL_DIFF=x git diff", True),
    ("PATH=/x; git status", True),
    # every program a grammar row reads in full is asked the same way; an interpreter and a wrapper are not
    ("sort -u f", False), ("find . -name x", False), ("sed -n 1p f", False), ("sort -o f f", True),
    ("find . -delete", True), ("bash -c 'rm -rf x'", True), ("env X=1 sort f", True),
    # a word the shell does not hold may be `--output=<file>` of a diff-family call, which creates or truncates one file
    # and removes nothing; it may be `--edit-description` or `--upload-pack` of a call whose options run a program
    ("git log $b", False), ("git diff \"$f\"", False), ("git show $c -- x", False),
    ("git branch $b", True), ("git fetch $r", True), ("git grep $p", True), ("git archive $r", True),
    ("git log --output=f", True),
])
def test_a_git_command_the_write_grammar_proves_removes_nothing(command, removes):
    """Merge replay R1: the walk trusts a git invocation exactly where the write grammar proves it writes no path
    outside its git directory, read on the environment the walk inherits."""
    values = walk.literal_values(command, "/w")
    start = command.rfind("; ") + 2 if "; " in command else 0
    assert values.effect(start).removes is removes, command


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
    ifs = {"IFS": " \t\n"}  # the walk seeds bash's default; an unquoted head reads only while IFS is known
    assert view(effect_of("$X /y", dict(ifs, X="cd"))) == {"move": ("cd", ["/y"])}
    assert view(effect_of("$X f", dict(ifs, X="cat"))) == {}
    assert view(effect_of("$X f", dict(ifs, X="rm"))) == {"removes": True}
    assert view(effect_of("$X f", dict(ifs, X="f"), ("f",)))["unread"] == "defined name"
    assert effect_of("$X /y", {"X": "cd"}).unread == "program word"


def test_an_assignment_reads_its_value_without_the_names_the_command_mentions():
    assert effect_of("X=$X").assigns == ()
    assert effect_of("X=$Y", {"Y": "v"}).assigns == (("X", "v", False),)
    assert effect_of("PWD=/x").assigns == ()
    assert effect_of("X='a b'").assigns == (("X", "a b", False),)


def test_an_export_flag_applies_in_order_so_the_last_one_wins():
    """F14: bash applies `declare`'s flags in order; `declare -x +x A` leaves A unexported (bash 5.3.9)."""
    assert effect_of("declare -x +x A").exports == {"A": False}
    assert effect_of("declare +x -x A").exports == {"A": True}
    assert effect_of("declare -x A").exports == {"A": True}
    assert effect_of("local -x +x A").exports == {"A": False}


def test_an_export_flag_or_name_the_walk_cannot_read_leaves_exports_unknown():
    assert effect_of("export $N").unread == "setter operand"
    assert effect_of("export -$F A").unread == "setter operand"
    assert effect_of("export -n A").exports == {"A": False}
    # bash stops reading options at the first operand: a later `-n` or `+x` is an operand, and no identifier.
    assert effect_of("declare -x A +x B").unread == "setter operand"
    assert effect_of("export A -n B").unread == "setter operand"


def test_an_effect_is_read_the_same_for_a_loop_and_a_body():
    """`classify` reads a head with or without a state the same way: a head holding `$` is unread, a `cd` moves."""
    assert effect_of("cd $D").move is not None
    assert walk.classify(next(iter(simples(parse("$A").tree))), {"A": "cd", "IFS": " "}, walk.Meaning(frozenset()),
                         "$A").move is not None
    assert effect_of("$A").unread == "program word"


# -- literal_word: the one word bash passes for a lexed word, or None -------------------------------------------------
WORD_STATE = {"PWD": "/w", "HOME": "/h", "IFS": " \t\n", "X": "/tmp/x", "S": "/tmp/a b", "G": "/tmp/*", "E": "",
              walk._MEANING: walk.Meaning()}
LITERAL_WORDS = [
    ("/a/b", WORD_STATE, "/a/b"),
    ('"$X"', WORD_STATE, "/tmp/x"), ("$X", WORD_STATE, "/tmp/x"), ("${X}/y", WORD_STATE, "/tmp/x/y"),
    # Bash splits and globs an unquoted expansion's value: a value holding an IFS or glob character is no one word.
    ('"$S"', WORD_STATE, "/tmp/a b"), ("$S", WORD_STATE, None), ("$G", WORD_STATE, None), ('"$G"', WORD_STATE, "/tmp/*"),
    ("$X", dict(WORD_STATE, IFS="/"), None), ("$X", {"X": "/tmp/x"}, None), ('"$X"', {"X": "/tmp/x"}, "/tmp/x"),
    ("$U", WORD_STATE, None), ("$1", WORD_STATE, None), ("`pwd`", WORD_STATE, None), ("$(date)", WORD_STATE, None),
    ("'$X'", WORD_STATE, "$X"), ("\\$X", WORD_STATE, "$X"),
    # An unquoted glob or brace expansion of the word's own text names several words, or none.
    ("*.txt", WORD_STATE, None), ('"*.txt"', WORD_STATE, "*.txt"), ("a[1]", WORD_STATE, None), ("[", WORD_STATE, "["),
    ("{a,b}", WORD_STATE, None), ("x{1..3}", WORD_STATE, None), ('"{a,b}"', WORD_STATE, "{a,b}"), ("{}", WORD_STATE, "{}"),
    # A leading unquoted `~` reads HOME; any other leading `~` is no path the reader can name.
    ("~", WORD_STATE, "/h"), ("~/x", WORD_STATE, "/h/x"), ("~/x", {}, None), ("~u/x", WORD_STATE, None),
    ('"~/x"', WORD_STATE, "~/x"),  # a quoted `~` is the literal directory bash passes, never HOME again (F2)
    ("a~", WORD_STATE, "a~"), ("a=~/x", WORD_STATE, None),
    ("$(pwd)/x", WORD_STATE, "/w/x"), ('"$(pwd)"', WORD_STATE, "/w"), ("$(pwd)", {"IFS": " "}, None),
    # An unquoted empty expansion is no word; a quoted one is the empty word.
    ("$E", WORD_STATE, None), ('"$E"', WORD_STATE, ""), ('""', WORD_STATE, ""), ("a$E", WORD_STATE, "a"),
]


def word_of(raw):
    from _shell_lex import lex
    return lex("echo " + raw)[0].words[1]


@pytest.mark.parametrize("raw, state, expected", LITERAL_WORDS)
def test_literal_word_reads_the_one_word_bash_passes(raw, state, expected):
    assert walk.literal_word(word_of(raw), state) == expected


def test_a_reader_never_joins_one_lexical_part_to_another():
    """F2: the shell expands and concatenates lexical parts; it never re-reads the joined result. `"$"(pwd)` is a
    literal `$` and a literal `(pwd)`, and `"$""((X))"` is no arithmetic expression."""
    assert walk.literal_word(word_of('"$""(pwd)"'), WORD_STATE) is None
    assert walk.literal_word(word_of('"$""(pwd)"/x'), WORD_STATE) is None
    assert effect_of('echo "$""((X))"').unread is None


def test_a_zero_width_quoted_fragment_keeps_the_word():
    """F2: an empty quoted fragment is a fragment, so `$E""` is one empty word where `$E` alone is no word."""
    assert walk.literal_word(word_of('$E""'), WORD_STATE) == ""
    assert walk.literal_word(word_of("$E''"), WORD_STATE) == ""
    assert walk.literal_word(word_of("$E"), WORD_STATE) is None


def test_a_path_the_reader_read_is_normalised_without_shell_syntax():
    """F2: a `~` left in an already-read path is a literal directory name, not HOME again."""
    assert walk.resolve_path("/w", "~/x") == os.path.join("/w", "~/x")
    assert os.path.expanduser("~/x") != os.path.join("/w", "~/x")  # what the old `resolve_cd` would have read


def test_a_quoted_tilde_is_held_as_the_literal_directory():
    """F7: a quoted `~` is the directory named `~`, so the walk holds it; an unquoted one is HOME's expansion,
    which the pieces do not carry, so the name stays unheld."""
    quoted = "X='~/src'; rm -rf \"$X\""
    values = walk.literal_values(quoted, "/w", inherit_environment=False)
    assert values.at(quoted.index("rm -rf"))["X"] == "~/src"
    bare = "X=~/src; rm -rf \"$X\""
    assert "X" not in walk.literal_values(bare, "/w", inherit_environment=False).at(bare.index("rm -rf"))


def test_a_pwd_substitution_reads_only_where_the_call_cannot_redefine_pwd():
    """F6: `$(pwd)` runs the program `pwd`. A function, alias or PATH write in the call can make it run other code,
    so the word is unread then; the plain control still reads PWD."""
    word = word_of("$(pwd)/x")
    assert walk.literal_word(word, dict(WORD_STATE, **{walk._MEANING: walk.Meaning(frozenset({"pwd"}))})) is None
    assert walk.literal_word(word, dict(WORD_STATE, **{walk._MEANING: walk.Meaning(path_written=True)})) is None
    assert walk.literal_word(word, dict(WORD_STATE, **{walk._MEANING: walk.Meaning(every=True)})) is None
    assert walk.literal_word(word, WORD_STATE) == "/w/x"  # the plain-PWD must-allow control


def tool_bash():
    """The bash the Bash tool runs: Git for Windows' own bash, which a proof's PATH does not carry (the runner drops
    the install's `usr/bin` and System32's WSL launcher is the only `bash` left there)."""
    git = shutil.which("git")
    if os.name == "nt" and git:
        candidate = Path(git).resolve().parents[2] / "usr" / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("bash")


def test_a_pwd_substitution_reads_the_string_bash_prints():
    """F14: `$(pwd)` yields the string bash's `pwd` prints, not the native cwd spelling the hook receives; the
    plain `$PWD` control keeps the walk's own spelling for path normalisation. The directory is one no checkout
    location changes: Git Bash mounts the OS temp dir at `/tmp` and prints a path under it that way, a spelling the
    walk does not model, so a cwd-based case failed in any checkout under the temp dir."""
    here = os.environ["SystemRoot"].replace("\\", "/") if os.name == "nt" else "/usr"
    printed = subprocess.run([tool_bash(), "-c", 'cd "$1" && pwd', "bash", here],
                             capture_output=True, text=True, check=True).stdout.strip()
    state = dict(WORD_STATE, PWD=here)
    assert walk.literal_word(word_of('"$(pwd)"'), state) == printed
    assert walk.literal_word(word_of('"$PWD"'), state) == here


def test_a_powershell_here_string_word_reads_as_the_literal_it_holds():
    """F22: the here-string `Word` carries its one lexical part, so a reader sees the body bash passes for a word
    that was all literal text, not an empty word."""
    from _shell_lex import PowerShellText, lex
    word = lex(PowerShellText("Remove-Item @'\n/tmp/t\n'@"))[0].words[-1]
    assert walk.literal_word(word, {}) == "/tmp/t"


def test_a_glob_reading_keeps_the_words_own_glob_and_refuses_an_expanded_one():
    assert walk.literal_word(word_of("/tmp/x/*"), WORD_STATE, glob=True) == "/tmp/x/*"
    assert walk.literal_word(word_of("$G"), WORD_STATE, glob=True) is None
    assert walk.literal_word(word_of("{a,b}"), WORD_STATE, glob=True) is None


def test_an_assignment_and_an_environment_value_read_through_the_same_core_unsplit():
    assert walk.expand_literal("$S/$(pwd)", WORD_STATE) == "/tmp/a b//w"
    assert walk.expand_literal("$U", WORD_STATE) is None


def test_the_walk_seeds_bashs_default_ifs():
    values = walk.literal_values("X=1", "/w", inherit_environment=False)
    assert values.at(0)["IFS"] == " \t\n"


def test_an_unquoted_eval_of_a_split_value_is_unread():
    """VC13: `eval $CMD` passes each field of CMD's value; the walk reads only one literal word per operand."""
    assert effect_of("eval $C", dict(WORD_STATE, C="cd /x")).unread == "eval"
    assert effect_of('eval "$C"', dict(WORD_STATE, C="cd /x")).eval_body == "cd /x"


# -- S4: the option letters each row models. A letter is inert only where its row lists it (bash 5.3 `help set`,
# `help shopt`, `help declare`); every other letter is sticky (installed code) or unread.
INERT_LETTERS = [
    "set", "set --", "set -- a b", "set -e", "set +e", "set -o errexit", "set +o errexit", "set -u", "set -v",
    "set -B", "set -C", "set -H", "set -h", "set -m", "set +u", "set -euo pipefail", "set -o pipefail",
    "set -o nounset", "set -o verbose", "set -o noclobber", "set -o braceexpand", "set -o histexpand",
    "set -o hashall", "set -o monitor", "set -o", "set +o", "set -a", "set +a", "set -o allexport",
    "set +o allexport", "set -ea",
    "shopt", "shopt -p", "shopt -q extglob", "shopt -s", "shopt -s nullglob", "shopt -u dotglob",
    "shopt -s failglob globstar nocaseglob nocasematch globskipdots",
    "declare -x A", "declare +x A", "declare -g A", "declare -r A", "declare -a A", "declare -A A", "declare -p",
    "declare -f", "declare -F", "declare -f f", "local A=1", "readonly -a A", "typeset -gx A",
]
STICKY_LETTERS = [
    "set -x", "set -o xtrace", "set -k", "set -f", "set -n", "set -t", "set -P",
    "set -T", "set -E", "set -b", "set -p", "set -o posix", "set -eo xtrace",
    "shopt -s cdable_vars", "shopt -s extglob", "shopt -s expand_aliases", "shopt -s extdebug", "shopt -o -s xtrace",
    # F13: `-q` and `-p` suppress output; they do not cancel `-s`/`-u` (bash 5.3.9 `shopt -q -s cdable_vars` sets it).
    "shopt -q -s cdable_vars", "shopt -p -s extglob", "shopt -q -u extglob", "shopt -p -u extglob",
    "declare -i n", "declare -n r", "declare -l x", "declare -u x", "declare -c x", "declare -t f", "local -i n",
    "typeset -n r", "declare +i n",
]
UNREAD_OPERANDS = [
    "set -$F", "set -o $N", "shopt -s $N", "declare -I A", "declare $N=1", "declare H{OM,}E=x",
    "declare 'a[$(x)]=1'", "export H{OM,}E=x", "read 'a[$(mv x y)]'", "read $n", "printf -v 'a[$(x)]' %s y",
    "getopts ab 'a[$(x)]'", "wait -p 'a[$(x)]'", "mapfile -t 'a[$(x)]'", "unset 'a[$(x)]'",
]


@pytest.mark.parametrize("command", INERT_LETTERS)
def test_a_letter_its_row_lists_changes_nothing_the_walk_reads(command):
    effect = effect_of(command)
    assert (effect.removes, effect.sticky, effect.unread) == (False, False, None), command


@pytest.mark.parametrize("command", STICKY_LETTERS)
def test_every_other_letter_installs_code(command):
    effect = effect_of(command)
    assert (effect.removes, effect.sticky) == (True, True), command


@pytest.mark.parametrize("command", ['printf "job $U" x', "printf %s $U", 'set "x$U"', 'declare X="$U"',
                                     "read -r line", 'export A="$U"'])
def test_an_operand_whose_first_character_is_literal_ends_the_options(command):
    """An unreadable word that starts with a literal character other than `-` or `+` is an operand, never an option."""
    assert effect_of(command).unread is None, command


@pytest.mark.parametrize("command", ['printf "$U" x', 'set $U', 'declare $U X'])
def test_an_operand_that_starts_with_an_expansion_may_be_an_option(command):
    assert effect_of(command).unread is not None, command


@pytest.mark.parametrize("command", UNREAD_OPERANDS)
def test_an_operand_the_row_cannot_read_is_unread(command):
    assert effect_of(command, dict(IFS, n="a b")).unread is not None, command


def test_readonly_reads_only_the_flags_bash_gives_it():
    """F11: `help readonly` lists `-a -A -f -p` and no export flag, so an `-x`/`+x` operand is an option bash
    rejects: the walk reads the command unread and never un-exports a real Git selector from it. The neighbouring
    declaration keeps its own grammar."""
    for command in ("readonly +x GIT_INDEX_FILE", "readonly -x GIT_INDEX_FILE", "readonly -i n"):
        assert effect_of(command).unread is not None, command
    effect = effect_of("readonly -a A")
    assert (effect.unread, effect.exports) == (None, {})
    assert effect_of("declare -x A").exports == {"A": True}


def test_a_mapfile_callback_is_unread():
    assert effect_of("mapfile -C cb -c 1 L").unread == "callback"


# §4.2.2: a context that reads a name's value as code (arithmetic, a `-v` operand, an indirect name, a prompt string)
# over a name the state does not hold runs code only through a subscript's substitution, a body the walk does not trust:
# it may remove a path, and installs nothing (fx-wtfix). A held literal runs no code there.
VALUE_AS_CODE = [
    ": $((X))", "echo $[X]", 'echo "${HOME:X:1}"', 'echo "${a[X]}"', 'test -v "$X"', '[ -v "$X" ]',
    "test -v 'a[$(x)]'", 'echo "${!X}"', 'echo "${X@P}"', "let n=X", "let 'n=a[$(x)]'",
]


@pytest.mark.parametrize("command", VALUE_AS_CODE)
def test_a_value_read_as_code_over_a_name_the_state_does_not_hold_is_a_body(command):
    effect = effect_of(command)
    assert (effect.unread, effect.sticky, effect.removes) == (None, False, True), command


def test_arithmetic_inertness_holds_only_for_a_name_known_to_hold_an_integer():
    """F4/F10: `X = X + 1` still reads X, and only a value known to be an integer is inert. Bash 5.3.9 ran a
    subscript's `$(cmd)` held in X when the expression assigned X first (`X='a[$(echo BODY)]'`)."""
    assert effect_of(": $(( X = X + 1 ))", dict(IFS, X="a[1]")).removes
    assert effect_of(": $((X))", dict(IFS, X="abc")).removes
    held = dict(IFS, X="5", **{walk._INTEGERS: frozenset({"X"})})
    assert not effect_of(": $((X))", held).removes


def test_a_legacy_arithmetic_expansion_reads_as_an_integer():
    """F8/F16: `$[ ]` is the legacy spelling of `$(( ))`, and both alternatives are the same VC11 rule. The
    assignment transfer reads the group the matching alternative filled, so the form the walk accepts makes a
    decision instead of raising, and its name stays an integer."""
    command = "X=$[1+2]; : $((X)); git status"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    point = values.at(command.index("git"))
    assert point.get("PWD") == "/w" and walk._integer(point, "X") and walk._STICKY not in point


def test_a_value_an_arithmetic_expansion_produced_stays_an_integer():
    """F4: bash prints a decimal integer from `$((...))`, so a name assigned from one is inert in arithmetic."""
    command = "X=$((1+2)); : $((X)); rm -rf /tmp/x"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    point = values.at(command.index("rm"))
    assert walk._STICKY not in point and walk._REMOVED not in point


def test_a_loop_counter_assigned_from_arithmetic_keeps_the_shell_certain():
    """F4: the loop forms M3's S6 replay moved allow -> deny stay allow, because `ok=0` and `ok=$((ok+1))` both
    hold integers, so the walk keeps the directory the later `cd` names."""
    command = "ok=0; for f in a b; do ok=$((ok+1)); done; cd d && git mv x y"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.index("cd d")).get("PWD") == "/w"


def test_an_opaque_assignment_drops_the_names_integer_fact():
    """F2: a name's literal value and its integer fact are one binding, so the array assignment that drops the
    value drops the type fact too: arithmetic over the name is then a value read as code, which may remove a path."""
    command = "a=1; a=(1 2); : $((a)); echo ok"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    point = values.at(command.index("echo"))
    assert point.get(walk._REMOVED) and not point.get(walk._STICKY) and point.get("PWD") == "/w"


@pytest.mark.parametrize("command", [": $((X))", 'echo "${!X}"', 'echo "${X@P}"', 'echo "${HOME:X:1}"', "let n=X",
                                     "let n=1+2", "test -v X", 'echo "${X@Q}"', ": $(( 16#ff + 0x1f ))",
                                     ": $(( $(wc -l < f) + 1 ))"])
def test_a_held_value_read_as_code_runs_nothing(command):
    assert effect_of(command, dict(IFS, X="1", HOME="/h")).unread is None, command


# VC5: a command's own row names what it sets; a bare word an external program or an inert builtin mentions is data.
@pytest.mark.parametrize("command, names", [
    ("echo D", set()), ("cat D", set()), ("rm -rf D", set()), ("X=1 cat f", {"X"}), ("read A B", {"A", "B"}),
    ("read -p prompt -a A", {"A"}), ("read", {"REPLY"}), (": ${D:=x}", {"D"}), (": ${D=x}", {"D"}),
    ("echo $((n++))", {"n"}), ("let n=1 m=2", {"n", "m"}), ("printf -v V %s x", {"V"}),
    ("getopts ab o", {"o", "OPTARG", "OPTIND"}), ("mapfile -t L", {"L"}), ("mapfile", {"MAPFILE"}),
    ("wait -p v", {"v"}), ("P+=x", {"P"}), ("exec {fd}>f", {"fd"}), ("declare -x A=1 B", {"A"}),
    ("kill D", {"kill", "D"}), ("unset A", {"A"}), ('read "$n"', {"HOME"}),
])
def test_a_row_names_the_names_it_sets(command, names):
    assert set(effect_of(command, dict(IFS, n="HOME")).mentions) == names, command


# §4.5: what a name means across the whole call.
def test_meaning_names_every_name_the_call_redefines():
    found = walk.meaning("f() { :; }; alias ll='ls -l' x=y; hash -p /bin/true cat; X=$(g() { :; })")
    assert {"f", "ll", "x", "cat", "g"} <= set(found.redefined) and not found.every
    assert walk.meaning("alias ll").redefined == frozenset()
    for command in ("alias $N=x", "hash -p /x $N", "command_not_found_handle() { :; }", "alias H{a,b}=x"):
        assert walk.meaning(command).every, command
    assert walk.meaning("PATH=/x").path_written and walk.meaning(": ${PATH:=/x}").path_written
    assert not walk.meaning('echo "the PATH is long"').path_written
    # A quoted program word runs the same builtin, so no spelling of the raw text decides whether the walk reads it.
    for command, name in (('ha""sh -p /bin/true cat', "cat"), ("ali''as ll=x", "ll"), ("h\\ash -p /x git", "git")):
        assert name in walk.meaning(command).redefined, command


@pytest.mark.parametrize("command, written", [
    ("export PATH=./x", True), ("export P\"\"ATH=./x", True), ("export 'PATH'=./x", True),
    ("export \"PATH=./x\"", True), ("export P\\ATH=./x", True), ("declare -x P''ATH=./x", True),
    ("env P\"\"ATH=./x ls", True), ("read P\"\"ATH", True), ("PATH+=:/x", True),
    ("export PATHX=1", False), ("MYPATH=1", False), ("export MY_PATH=1", False),
])
def test_a_quoted_path_write_is_a_path_write(command, written):
    """The builtin or program receives the word after quote removal: the resolved word decides, never its spelling."""
    assert walk.meaning(command).path_written is written, command


def test_may_set_reads_every_body_the_call_runs():
    for command in ('bash -c "export I\\"\\"FS=,"', "echo $(read I''FS)", "IFS+=,", ": ${IFS:=,}"):
        assert walk.may_set(command, "IFS"), command
    for command in ("MYIFS=1", "echo $IFS", "export IFSX=1"):
        assert not walk.may_set(command, "IFS"), command


def test_a_call_of_a_name_the_call_defines_later_is_unread():
    """VC4: what a name means is call-wide, so a call before the definition runs the definition's body too."""
    values = walk.literal_values("cat f; cat() { :; }; X=1", "/w", inherit_environment=False)
    assert "X" not in values.at(len("cat f; cat() { :; }; X=1"))


# §4.5 and VC10: after code the walk cannot read, no later value or export is read as certain (N14).
@pytest.mark.parametrize("command, at, name", [
    ('source f; X="/tmp/t"; cat g; rm -rf "$X/src"', "rm", "X"),
    ('source f; X=/tmp/t; rm -rf "$X/src"', "rm", "X"),
    ('$CMD; X=/tmp/t; rm -rf "$X/src"', "rm", "X"),
    ('trap "X=/p" DEBUG; X=/tmp/t; rm -rf "$X/src"', "rm", "X"),
])
def test_after_an_unread_point_no_later_value_is_certain(command, at, name):
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert name not in values.at(command.index(at)), command


def test_after_an_unread_point_a_later_export_is_unprovable():
    command = "source f; export GIT_INDEX_FILE=/i; cat g; git -C /p commit -m m"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert walk._git_env_at(values.at(command.index("git")))["GIT_INDEX_FILE"] == walk._UNPROVABLE


def test_a_call_with_no_lexer_holds_an_unread_body(monkeypatch):
    """With the lexer import failed (`walk` None), the current-body check reads the call as unread, never raises."""
    monkeypatch.setattr(walk, "walk", None)
    assert walk._holds_current_body("cd /x; rm -rf y") is True


def test_an_unread_row_removes_whatever_its_removes_flag_says(monkeypatch):
    """Every unread effect may run a remover (the Effect contract), so a row written unread with `removes` False
    still leaves a later cd uncertain."""
    monkeypatch.setitem(walk.BUILTINS, "mapfile", walk.Row(False, lambda head, operands, state: {"unread": "callback"}))
    ok, failed = walk.LiteralValues("mapfile -C cb x")._apply(walk.Effect(unread="callback"), {})
    assert ok == failed and ok[walk._REMOVED] is True


# S5: one state. The three flags live beside the values and exports, `unknown()` is the one constructor for a point
# the walk cannot read, and a command that ends the shell is read by the one classifier (§4.3, §4.4).
@pytest.mark.parametrize("command", ["builtin exit 0", "X=1 exec true", "command return"])
def test_a_prefixed_shell_end_reads_as_outcome_none(command):
    assert effect_of(command).outcome == "none"


def test_a_subshell_exit_ends_only_the_subshell(tmp_path):
    """F6: `(exit 0)` ends the child shell, not the call: at the boundary it becomes a status the parent sees beside
    the child's filesystem summary, so a later `cd` is judged in its directory instead of reading as dead code."""
    here = str(tmp_path).replace("\\", "/")
    command = "(exit 0); cd %s && rm -rf src" % here
    values = walk.literal_values(command, "/w", inherit_environment=False)
    point = values.at(command.index("rm"))
    assert point.get("PWD") == here and walk._STICKY not in point
    reached = "(exit 0) && rm -rf src"
    values = walk.literal_values(reached, "/w", inherit_environment=False)
    assert values.at(reached.rindex("rm")).get("PWD") == "/w"  # a literal success status reaches the `&&` branch
    failed = "cd %s && (exit 1) && rm -rf src" % here
    values = walk.literal_values(failed, "/w", inherit_environment=False)
    assert values.at(failed.rindex("rm")).get("PWD") is None  # a literal failure status never reaches it


def test_an_unread_point_has_no_values_and_every_flag_set():
    """§10 fail-closed control: the unread state has no PWD, both removal and sticky set, and errexit possibly on."""
    state = walk._unknown({"PWD": "/w"})
    assert "PWD" not in state
    assert state[walk._REMOVED] and state[walk._STICKY] and state[walk._ERREXIT]
    assert walk._git_env_at(state)["GIT_INDEX_FILE"] == walk._UNPROVABLE


def test_the_state_flags_join_by_or():
    a = {"PWD": "/w", walk._REMOVED: True, walk._STICKY: False, walk._ERREXIT: False}
    b = {"PWD": "/w", walk._STICKY: True, walk._ERREXIT: True}
    assert walk._join(a, b) == {"PWD": "/w", walk._REMOVED: True, walk._STICKY: True, walk._ERREXIT: True}


def test_a_sticky_effect_leaves_every_later_point_unknown():
    command = 'trap "X=/p" DEBUG; X="/tmp/t"; rm -rf "$X/src"'
    values = walk.literal_values(command, "/w", inherit_environment=False)
    point = values.at(command.index("rm"))
    assert "X" not in point and point[walk._STICKY] and point[walk._ERREXIT]


def test_errexit_a_set_turns_on_is_kept_along_a_path():
    command = "set -e; X=1; rm -rf /tmp/x"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.index("rm")).get(walk._ERREXIT) is True
    assert not values.at(0).get(walk._ERREXIT)


def test_the_walk_reports_the_failure_path_errexit_terminates():
    """F5: with errexit on, a failing earlier command ends the shell on the failure path, so a later command's
    failure outcome cannot be reached; a later `set +e` does not restore the path it already skipped. A command
    that always ends the shell skips both outcomes, and no errexit skips none."""
    def crosses(command):
        at = command.index("rm -rf")
        return walk.literal_values(command, "/w", inherit_environment=False, crossing={at}).crosses(at)
    assert crosses("set -e; false; set +e; rm -rf /tmp/x") == (True, False)
    assert crosses("false; rm -rf /tmp/x") == (True, True)
    assert crosses("exit; rm -rf /tmp/x") == (False, False)


@pytest.mark.parametrize("command,both", [
    ("(exit 0); rm -rf /tmp/x", (True, True)),        # the child's exit ends the child, never the call (F4)
    ("(exit 0) && rm -rf /tmp/x", (True, True)),      # its status 0 runs the `&&` link
    ("(exit 1) && rm -rf /tmp/x", (False, False)),    # its status 1 never does, and the call fails without it
    ("(exit 1) || rm -rf /tmp/x", (True, True)),
    ("( [ -f a ] && exit 0; false ) && rm -rf /tmp/x", (True, False)),  # a child exit on some paths is a status too
    ("exit 0; rm -rf /tmp/x", (False, False)),        # the same exit in this shell ends the call first
    ("true || exit 1; rm -rf /tmp/x", (True, True)),  # an exit on a path no run takes ends nothing
    ("false && exit 0; rm -rf /tmp/x", (True, True)),
    ("[ -f a ] && exit 0; rm -rf /tmp/x", (False, True)),  # a success path may end before the point
    ("set -e; (exit 1); rm -rf /tmp/x", (True, False)),    # the parent's errexit ends the call at the child's status
    ("( set -e; false ); rm -rf /tmp/x", (True, True)),    # the child's errexit ends only the child
    ("rm -rf /tmp/x || true", (True, False)),             # `|| true` leaves the call no failure outcome
    ("[ -f a ] && rm -rf /tmp/x || true", (False, False)),  # a later `||` reaches success without the point
    ("rm -rf /tmp/x | cat", (True, True)),                 # a pipeline stage runs on every outcome of the pipeline
    ("rm -rf /tmp/x &", (False, False)),                   # a background job may not have run when the call ends
])
def test_the_walk_reports_whether_each_outcome_crosses_a_point(command, both):
    """F4: (every success outcome of the call crossed the point, every failure outcome did), from the walk's own
    scopes: an exit ends the scope it runs in, a child's exit becomes a status its parent sees, and errexit ends the
    shell whose option it is."""
    at = command.index("rm -rf")
    values = walk.literal_values(command, "/w", inherit_environment=False, crossing={at})
    assert values.crosses(at) == both


def test_an_unparseable_eval_leaves_every_later_value_export_and_program_word_unknown():
    """F3: a failed inline `eval` is one unread point like any other: the later assignment, export and program word
    are read from the same unknown view consumers see."""
    command = "eval '('; X='/tmp/t'; export GIT_INDEX_FILE=/i; $CMD; rm -rf \"$X/src\""
    values = walk.literal_values(command, "/w", inherit_environment=False)
    for at in ("export", "$CMD", "rm"):
        point = values.at(command.index(at))
        assert "X" not in point and point[walk._STICKY], at
        assert walk._git_env_at(point)["GIT_INDEX_FILE"] == walk._UNPROVABLE, at


def test_an_eval_that_resolves_a_definition_reaches_the_later_command():
    """F4: an inline `eval`'s resolved body defines a name the call's source spelling never showed, and that meaning
    reaches the parent's later commands through the one meaning fact: the call is a defined name, not the program
    its spelling names. The same fact is the one `$(pwd)` is proved against."""
    command = 'F=f; eval "$F() { :; }"; f; echo ok'
    values = walk.literal_values(command, "/w", inherit_environment=False)
    at = values.at(command.index("echo"))
    assert "PWD" not in at and at.get(walk._STICKY)
    probe = 'A=pwd; eval "$A() { echo /x; }"; git -C "$(pwd)" commit -m m'
    values = walk.literal_values(probe, "/w", inherit_environment=False)
    assert not walk._pwd_proven(values.at(probe.index("git")))  # the word reader's half of the same fact


# S6: a loop reaches a fixpoint over the same walk, bounded by the state's own height (§4.4). The walk records the
# passes it took and the bound it computed for each loop, keyed by the loop's first segment offset.
def test_a_loop_keeps_a_value_its_body_never_sets():
    """VC7: the fixpoint drops only what the body sets, so a name the loop text merely mentions survives."""
    command = 'D=/tmp/t; for i in 1; do : D; rm -rf "$D/src"; done'
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.index("rm")).get("D") == "/tmp/t"


def test_a_for_header_binds_its_variable_without_moving_the_shell(tmp_path):
    """F3: the header binds its variable as an assignment does, and `PWD=` never moves the shell, so a header that
    binds `PWD` leaves the body no directory of its own to judge a delete in."""
    here = str(tmp_path).replace("\\", "/")
    command = "for PWD in %s; do rm -rf src; done" % here
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.index("rm")).get("PWD") != here


def test_a_for_arithmetic_header_flows_into_its_body():
    """F13: the `(( ))` header of a `for` is an effect like any other arithmetic one: an unread it finds and a name
    it writes reach the body and the back edge through the same transfer."""
    unread = "for (( n = q )); do rm -rf /tmp/t/src; done"
    values = walk.literal_values(unread, "/w", inherit_environment=False)
    assert walk._STICKY in values.at(unread.index("rm"))
    written = 'i=7; for (( i = 1 )); do rm -rf "$i/x"; done'
    values = walk.literal_values(written, "/w", inherit_environment=False)
    assert values.at(written.index("rm")).get("i") != "7"


def test_each_loop_records_its_passes_and_settles_below_its_bound():
    """The bound is the fail-closed premise, so it is the assertion (F19/F27). The pass count is a diagnostic: a
    valid edit that settles the same values in another number of passes changes no decision."""
    command = "for a in 1 2; do for b in 1 2; do X=$a; rm -rf /tmp/x; done; done"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert set(values.passes) == set(values.bounds) and len(values.passes) == 2
    assert all(1 <= count <= values.bounds[start] for start, count in values.passes.items()), values.passes


@pytest.mark.parametrize("command", ["((i++)) & git status", "[[ -f x ]] & git status",
                                     "a=(1 2) & git status", "case x in esac & rm -rf /tmp/t"])
def test_a_background_job_with_no_simple_command_returns_a_decision(command):
    """F17/F21: a `&` job holding no `Simple` node is valid shell; its end is its own last source segment, so the
    job keeps its re-walk record and the walk returns a decision instead of raising over an empty sequence."""
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(len(command)).get("PWD") == "/w"


def test_a_loop_that_reaches_its_bound_reads_unknown(monkeypatch):
    monkeypatch.setattr(walk.LiteralValues, "_loop_bound", lambda self, node, state, writes: 1)
    command = 'D=/tmp/t; for i in 1; do D=/other; done; rm -rf "$D/x"'
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert "D" not in values.at(command.index("rm"))
    inside = values.at(command.index("D=/other"))
    assert "D" not in inside and inside.get(walk._STICKY)  # F10: the points inside the loop read unknown too


def test_three_nested_loops_over_a_pipeline_settle_below_their_bounds():
    """The worst case §4.4 names. Its time goes in the commit message, never an assertion."""
    command = ('for a in 1 2; do for b in 1 2; do for c in 1 2; do echo $c | cat; X=$a; '
               'rm -rf "$X/y"; done; done; done')
    start = time.perf_counter()
    values = walk.literal_values(command, "/w", inherit_environment=False)
    elapsed = time.perf_counter() - start
    assert set(values.passes) == set(values.bounds)  # each loop settled and recorded its bound (F27)
    assert all(count <= values.bounds[at] for at, count in values.passes.items()), values.passes
    print("three nested loops over a pipeline: %.3f s, passes %s" % (elapsed, values.passes))


def test_a_body_before_a_later_command_keeps_its_directory_and_marks_a_removal():
    """fx-wtfix: a substitution body the walk does not trust runs in a child shell, so the directory a later command
    runs in is the one before it; the body may have removed a path, so a later `cd` may fail."""
    command = "cd /root; H=$(python3 tool.py); git status --short"
    values = walk.LiteralValues(command, "/root")
    point = values.at(command.index("git status"))
    assert point.get("PWD") == "/root" and point.get(walk._REMOVED)


@pytest.mark.parametrize("assignment", ["a[0]=x", "a[1]=1", "n+=1", "a[2]+=y"])
def test_an_array_or_append_assignment_is_no_program_word(assignment):
    """A subscript or `+=` assignment runs no program: the shell keeps its directory and the names it already holds
    after one, as after a plain `NAME=value`. Read as a program word, it wiped every value an honest command held."""
    command = "cd /root; K=1; %s; echo a > out.txt" % assignment
    point = walk.LiteralValues(command, "/root").at(command.index("echo a"))
    assert point.get("PWD") == "/root" and point.get("K") == "1", (command, point)


@pytest.mark.parametrize("body", ["git rev-parse HEAD", "git hash-object -w f", "git rev-list --count HEAD",
                                  "cygpath -m /tmp/x", "sort -u f", "find . -name '*.py'"])
def test_a_body_the_walk_trusts_keeps_the_directory_a_later_command_runs_in(body):
    """Merge replay R1/R3/R4: a git command the write grammar proves writes no path outside its git directory, and a
    path printer, remove nothing, so the directory after their body is the one before it."""
    command = "cd /root; H=$(%s); git status --short" % body
    values = walk.LiteralValues(command, "/root")
    assert values.at(command.index("git status")).get("PWD") is not None, command


def test_a_body_in_a_pipeline_stage_leaves_the_stages_own_directory(tmp_path):
    """A pipeline stage reads its own directory: a body in another stage makes a later `cd` uncertain through
    `_REMOVED`, but the stage's own point keeps the directory it stands in. The parent's continuation keeps it too,
    with the removal marked (fx-wtfix)."""
    here = str(tmp_path).replace("\\", "/")
    command = "cd '%s'; X=$(rm -f x) | cat; true" % here
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.index("cat")).get("PWD") == here
    after = values.at(command.rindex("true"))
    assert after.get("PWD") == here and after.get(walk._REMOVED)


def test_a_case_pattern_inside_an_eval_body_is_read_at_its_entry(tmp_path):
    """An eval body's `case` subject and patterns run when the case is reached: a remover in a pattern leaves a later
    `cd` uncertain, and an inert one keeps it certain."""
    here = str(tmp_path).replace("\\", "/")
    inert = "eval 'case y in $(echo hi)) ;; esac'; cd '%s'; rm -rf src" % here
    values = walk.literal_values(inert, "/w", inherit_environment=False)
    assert values.at(inert.rindex("rm -rf")).get("PWD") == here
    remover = "eval 'case y in $(mv a b)) ;; esac'; cd '%s'; rm -rf src" % here
    values = walk.literal_values(remover, "/w", inherit_environment=False)
    assert values.at(remover.rindex("cd '")).get("PWD") == "/w"
    assert values.at(remover.rindex("rm -rf")).get("PWD") is None


def test_a_body_after_an_earlier_removal_is_judged_by_what_it_adds(tmp_path):
    """A body's removal is its own: the state its segment starts from may already carry `_REMOVED` (an earlier
    remover, a loop's back edge), and that is no fact about the body. An inert body leaves the directory the
    command before it moved to."""
    here = str(tmp_path).replace("\\", "/")
    command = "cd '%s'; rm -rf '%s/gone'; X=$(echo hi); rm -rf src" % (here, here)
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.rindex("rm -rf src")).get("PWD") == here


def test_a_body_after_the_guarded_command_leaves_its_directory_certain():
    """A body runs at its own point of the call, never before an earlier list item: a `cd` to the shell's own path,
    a command, then a substitution leave that command's directory certain. (The untrusted body was read call-wide
    here, which denied a real commit whose body came after it.)"""
    command = "cd /root; git commit -q -F msg -- a; H=$(git log -1 --format=%h); true"
    values = walk.LiteralValues(command, "/root")
    assert values.at(command.index("git commit")).get("PWD") == "/root"


@pytest.mark.parametrize("command,closer", [
    ("if true; then :; fi > f", "fi"),
    ("for a in b; do :; done > f", "done"),
    ("while false; do :; done > f", "done"),
    ("case a in a) :;; esac > f", "esac"),
    ("{ :; } > f", "}"),
    ("( : ) > f", None),
])
def test_a_closers_redirections_belong_to_its_compounds_entry(command, closer):
    """F9: bash opens a compound's own redirections before its body runs, so the walk names the compound's entry for
    every closer that carries them, the redirect after a `( )` included; a later separate item is its own entry."""
    values = walk.literal_values("echo; " + command + "; echo > g", "/x")
    segments = values.segments
    owner = segments[1].start
    held = next(s for s in segments if s.redirects and (closer is None and not s.words or
                                                        s.words and s.words[0].value == closer))
    assert values.entry(held.start) == owner
    assert values.entry(segments[-1].start) == segments[-1].start
    assert values.entry(segments[0].start) == segments[0].start


@pytest.mark.parametrize("command", ["{ echo a; } > f", "( echo a ) > f", "if true; then echo a; fi > f",
                                     "while false; do :; done > f", "for a in b; do :; done > f",
                                     "case a in a) :;; esac > f", "{ cd /elsewhere; X=2; } > f"])
def test_a_closer_reads_the_values_its_compound_enters_with(command):
    """fx-wtfix shape 1: bash opens a compound's own redirections at its entry, so every reader of `at` on the closer
    gets the map the compound starts with, never an empty one, and never what its body set."""
    values = walk.literal_values("X=1; " + command, "/w", inherit_environment=False)
    closer = values.segments[-1]
    assert closer.redirects, command
    assert (values.at(closer.start).get("PWD"), values.at(closer.start).get("X")) == ("/w", "1"), command


@pytest.mark.parametrize("construct", ['x=$(python3 -c "print(1)")', 'echo "$(rm -rf gone)"', "echo $(( n + 1 ))",
                                       'echo "$(( 2-s ))"', "(( s > 0 ))", "[[ $s -gt 0 ]]", "let s+1",
                                       '[ -v "$s" ]', 'echo "${!s}"', "x=$(python3 t.py) | cat",
                                       "(x=$(python3 t.py))", "x=$(python3 t.py) &"])
def test_code_that_cannot_move_the_shell_keeps_its_directory_and_makes_a_later_cd_uncertain(construct, tmp_path):
    """fx-wtfix shapes 2 and 3: a substitution body runs in a child shell, and a value read as code is data for an
    honest command, so neither moves the shell: the directory after it is the one before it. Either may still have
    removed a path, so a later `cd` may fail and leave the shell where it was."""
    here = str(tmp_path).replace("\\", "/")
    stays = construct + "\necho a > out.txt"
    values = walk.literal_values(stays, "/w", inherit_environment=False)
    assert values.at(stays.rindex("echo a")).get("PWD") == "/w", construct
    moved = construct + "\ncd '%s'; echo a > out.txt" % here
    values = walk.literal_values(moved, "/w", inherit_environment=False)
    assert values.at(moved.rindex("echo a")).get("PWD") is None, construct


def test_an_unresolved_cd_still_leaves_the_directory_unknown():
    command = 'cd "$X"; echo a > out.txt'
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert values.at(command.rindex("echo a")).get("PWD") is None


def test_a_call_that_does_not_parse_places_no_segment():
    assert walk.literal_values("if true; then :; fi fi", "/x").entry(0) is None


def test_the_walk_keeps_crossing_history_only_for_the_offsets_asked_about():
    """F8: only the ownership proof reads crossing facts, so a walk keeps them only for the offsets its caller names.
    A long list asked about nothing carries no history at any point, and an offset nobody asked about proves nothing."""
    command = "; ".join("echo %d" % i for i in range(50)) + "; rm -rf /tmp/x"
    values = walk.literal_values(command, "/w", inherit_environment=False)
    assert all(not values.at(segment.start).get(walk._CROSSED) for segment in values.segments)
    assert values.crosses(command.index("rm -rf")) == (False, False)
    at = command.index("rm -rf")
    asked = walk.literal_values(command, "/w", inherit_environment=False, crossing={at})
    assert asked.crosses(at) == (True, True)
    assert all(set(asked.at(segment.start).get(walk._CROSSED, ())) <= {at} for segment in asked.segments)


# -- What the walk holds at a point: the directory, a value, an export ---------------------------------------------
# The delete and commit floors decide from `values.at(offset)`: the directory a delete runs in, the value a word reads,
# the GIT_* names a commit's shell exports. A row whose assertion is that fact reads it here, with no planted
# repository and no guard; `tests/floor/` keeps one end-to-end row per effect kind and every row whose decision is
# the guard's (a target rule, a temp path, ownership). `{b}` is a directory a `cd` names, `{t}` its parent, `{p}` the
# project, `$TEMP` the guard's temp directory.


@pytest.fixture
def project(tmp_path, monkeypatch):
    """The project directory the call starts in, and a temp directory beside it for `$TEMP`."""
    root = tmp_path / "project"
    (root / ".claude" / "scratch").mkdir(parents=True)
    guard_temp = tmp_path / "guard_temp"
    guard_temp.mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(guard_temp))
    monkeypatch.delenv("CDPATH", raising=False)
    return root


@pytest.fixture
def removal_target(tmp_path):
    parent = tmp_path / "removal_parent"
    gone = parent / "gone"
    gone.mkdir(parents=True)
    return gone.as_posix(), parent.as_posix()


def held_at(command, cwd, name="PWD", marker="rm -rf"):
    """`name` as the walk holds it where the last `marker` begins: a path, a value, or None when it is unknown."""
    return walk.literal_values(command, str(cwd)).at(command.rindex(marker)).get(name)


def same(held, path):
    return held is not None and os.path.normcase(os.path.normpath(held)) == os.path.normcase(os.path.normpath(path))


def test_a_failed_move_to_the_same_directory_spelled_differently_keeps_it(tmp_path):
    gone = tmp_path / "gone"
    command = "cd %s/; rm -rf x" % gone.as_posix()
    assert same(held_at(command, gone.as_posix()), gone)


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


def _substitution_rows(exclude=()):
    for label, template in SUBSTITUTION_POSITIONS.items():
        if label in exclude:
            continue
        yield pytest.param(template.replace("{s}", "$({b})"), id="position-" + label)
    for label, template in SUBSTITUTION_FORMS.items():
        yield pytest.param(template, id="form-" + label)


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


# Readers the walk trusts: no argument form of any moves or removes a path or runs another program. Each runs before
# the `cd` at the top level and in a substitution body. The real case: a `$(grep -c ...)` in a commit call.
INERT_READERS = [
    "read X", "type cat", "cat f", "tac f", "head -n 1 f", "tail -n 1 f", "wc -l f", "cut -d, -f1 f", "tr a b",
    "nl f", "od -c f", "base64 f", "cksum f", "md5sum f", "sha1sum f", "sha256sum f", "comm a b", "paste a b",
    "join a b", "fold f", "grep -c x f", "cmp a b", "basename a/b", "dirname a/b", "realpath f", "readlink f",
    "ls -la", "stat f", "du -sh .", "df .", "uname -a", "date +%s", "seq 3", "expr 1 + 2", "id -u", "whoami",
    "printenv HOME", "nproc", "sleep 1", "which cat", "cygpath -m f", "git status --short", "git rev-parse HEAD",
]
# One form of each writes, removes or runs a program, so the walk does not trust it.
UNTRUSTED_NEIGHBOURS = [
    "sed -i s/a/b/ f", "awk 'BEGIN{system(\"x\")}'", "find . -delete", "sort -o f f", "uniq a b", "xargs echo",
    "tee f", "git stash", "diff -l a b", "env X=1 true", "less f", "touch f",
]


# A use reads what the shell has there, never an assignment it does not reach: one later in the command, or one a
# subshell (`|`, `&`, a parenthesised group) never hands back. `export` and `${NAME}` are the same resolution.
USE_BEFORE_ASSIGN = [
    # Each row names its expected reading: "inherited" where no assignment reaches the delete (bash holds the
    # inherited value), None where the walk cannot prove whether one ran (a loop, a `case` and a called function
    # assign before the delete in bash; the walk does not run them).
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
    # VC9: every trap installs code, a top-level EXIT action included.
    'cd $TEMP; trap \'cd "{project}"\' EXIT; rm -rf src',
]
SHELL_DIRECTORY_CERTAIN = [
    'cd $TEMP && rm -rf src',
    'cd $TEMP; rm -rf src',
    # An ordinary expansion and a brace group are no current-shell body.
    'cd $TEMP; echo ${X:-y} "${X}" ${#X} ${X/a/b} ${X@Q}; { echo hi; }; rm -rf src',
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
    'cd $TEMP; ( cd "{project}" ); rm -rf src',  # S5: a child shell's move stays inside it
]


# S4. Each form allows at S4's base: the walk reads the `cd` as certain, or a value as held, where bash runs other code
# first. `{b}` is a temp directory a `cd` names, `{t}` its parent, `{p}` the project.
INSTALLED_OR_UNREAD = {
    "N1_alias": 'alias cd=:\ncd "{b}" && rm -rf src',
    "N3_cdable_vars": 'cd "{t}"; X="{p}"; shopt -s cdable_vars; cd X && rm -rf src',
    "N4_brace_name": 'HOME="{b}"; export H{{OM,}}E="{p}"; rm -rf "$HOME/src"',
    "N9_trap": 'cd "{b}"; trap \'cd "{p}"\' CHLD; ls; rm -rf src',
    "N10_arithmetic": 'X=\'a[$(mv "{b}" "{t}/m")]\'; : $((X)); cd "{b}"; rm -rf src',
    "N10_arithmetic_command": 'X=\'a[$(mv "{b}" "{t}/m")]\'; (( X )); cd "{b}"; rm -rf src',
    "N15_test_v": 'X=\'a[$(mv "{b}" "{t}/m")]\'; test -v "$X"; cd "{b}"; rm -rf src',
    "N15_bracket_v": 'X=\'a[$(mv "{b}" "{t}/m")]\'; [ -v "$X" ]; cd "{b}"; rm -rf src',
    "N15_condition_v": 'X=\'a[$(mv "{b}" "{t}/m")]\'; [[ -v $X ]]; cd "{b}"; rm -rf src',
    "N16_indirect": 'X=\'a[$(mv "{b}" "{t}/m")]\'; echo "${{!X}}"; cd "{b}"; rm -rf src',
    "N17_prompt": 'X=\'$(mv "{b}" "{t}/m")\'; echo "${{X@P}}"; cd "{b}"; rm -rf src',
    "VC11_numeric_test": 'X=\'a[$(mv "{b}" "{t}/m")]\'; [[ $X -eq 0 ]]; cd "{b}"; rm -rf src',
    "VC11_substring": 'X=\'a[$(mv "{b}" "{t}/m")]\'; echo "${{HOME:X:1}}"; cd "{b}"; rm -rf src',
    "VC11_let": 'X=\'a[$(mv "{b}" "{t}/m")]\'; let n=X; cd "{b}"; rm -rf src',
    "VC11_indirect_unset": 'echo ${{!X}}; cd "{b}"; rm -rf src',
    "subscript_read": 'read \'a[$(mv "{b}" "{t}/m")]\' <<< x; cd "{b}"; rm -rf src',
    "subscript_printf": 'printf -v \'a[$(mv "{b}" "{t}/m")]\' %s x; cd "{b}"; rm -rf src',
    "subscript_declare": 'declare \'a[$(mv "{b}" "{t}/m")]=x\'; cd "{b}"; rm -rf src',
    "VC4_call_before_definition": 'cat f; cat() {{ :; }}; cd "{b}"; rm -rf src',
    "VC9_subshell_exit_trap": '( trap \'mv "{b}" "{t}/m"\' EXIT ); cd "{b}"; rm -rf src',
    "VC9_xtrace": 'PS4=\'$(mv "{b}" "{t}/m")\'; set -x; cd "{b}"; rm -rf src',
    "VC9_integer": 'declare -i n; n=\'x[$(mv "{b}" "{t}/m")]\'; cd "{b}"; rm -rf src',
    # F10: the expression assigns X before it reads it, and bash still evaluates the subscript held in the old value.
    "VC11_assign_then_read": 'X=\'a[$(echo hi)]\'; : $(( X = X + 1 )); cd "{b}"; rm -rf src',
}


# VC8: builtin rows S4 trusts to move and remove nothing, each with the control that still denies.
VC8_MUST_ALLOW = {
    "declare": 'declare -r X=1; cd "{b}"; rm -rf src',
    "getopts": 'getopts ab o; cd "{b}"; rm -rf src',
    "mapfile": 'mapfile -t L < f; cd "{b}"; rm -rf src',
    "let": 'let n=1+2; cd "{b}"; rm -rf src',
    "wait": 'wait -p v; cd "{b}"; rm -rf src',
    "set": 'set -euo pipefail; cd "{b}"; rm -rf src',
    "shopt": 'shopt -s nullglob; cd "{b}"; rm -rf src',
    "alias": 'alias ll=\'ls -l\'; cd "{b}"; rm -rf src',
    "hash": 'hash -p /bin/true cat; cd "{b}"; rm -rf src',
    "exit": 'test -d "{b}" || exit 1; cd "{b}"; rm -rf src',
    # VC5: a bare word an inert builtin mentions is data, not a name it sets.
    "VC5_mention": 'D="{b}"; echo D; rm -rf "$D/src"',
}
VC8_CONTROLS = {
    "mapfile_callback": 'mapfile -C \'mv "{b}" "{t}/m"\' -c 1 L < f; cd "{b}"; rm -rf src',
    "wait_after_job": 'mv "{b}" "{t}/m" & wait; cd "{b}"; rm -rf src',
    "hash_called": 'hash -p /bin/true cat; cat f; cd "{b}"; rm -rf src',
    "shopt_cdable_vars": 'shopt -s cdable_vars; cd "{b}"; rm -rf src',
    # F13: a query flag does not cancel the set: bash turns cdable_vars on, so the walk cannot know the directory.
    "shopt_query_set": 'shopt -q -s cdable_vars; cd "{b}"; rm -rf src',
    "set_xtrace": 'set -x; cd "{b}"; rm -rf src',
}


# S5: a child shell hands its removal back to its parent from every state it ends in, its end-of-shell states
# included, and a sibling it runs alongside sees it (§4.4, VC14). `{b}` is a temp directory the `cd` names, `{t}` its
# parent. Every row must deny: bash deletes the project's `src` when the `cd` runs after the removal.
CHILD_SHELL_REMOVAL = [
    '( mv "{b}" "{t}/m" ); cd "{b}"; rm -rf src',
    'mv "{b}" "{t}/m" | cat; cd "{b}"; rm -rf src',
    'mv "{b}" "{t}/m" & cd "{b}"; rm -rf src',
    'X=$( (mv "{b}" "{t}/m") ); cd "{b}"; rm -rf src',
    'mv "{b}" "{t}/m" | {{ cd "{b}"; rm -rf src; }}',
    '( mv "{b}" "{t}/m"; exit ); cd "{b}"; rm -rf src',
    '{{ mv "{b}" "{t}/m"; exit; }} | {{ cd "{b}"; rm -rf src; }}',
]
# A pipeline stage's `cd` when a later stage may remove: the stages run at once, so the removal reaches it.
PIPELINE_SIBLING_REMOVAL = [
    '{{ cd "{b}"; rm -rf src; }} | mv "{b}" "{t}/m"',
]
# A `&` job's `cd` when a later command may remove, including one followed by an `exit` (N8).
JOB_REMOVAL = [
    '{{ cd "{b}"; rm -rf src; }} & mv "{b}" "{t}/m"',
    '{{ cd "{b}"; rm -rf src; }} & mv "{b}" "{t}/m"; exit',
]


def _s4_form(form, removal_target, project):
    body, top = removal_target
    return form.format(b=body, t=top, p=project.as_posix())


def _in_project(command, project):
    return command.replace("{project}", project.as_posix())


# A remover, or a command the walk cannot read, before a `cd` into the directory it takes: the `cd` may fail, so the
# directory a later delete runs in is unknown.
REMOVERS_BEFORE_A_CD = {
    "rm": 'rm -rf "{b}"; cd "{b}"; rm -rf src',
    "mv": 'mv "{b}" "{t}/moved"; cd "{b}"; rm -rf src',
    "glob_target": 'rm -rf "{t}/"*; cd "{b}"; rm -rf src',
    "unresolved_program": '$PE_REMOVAL_TOOL "{b}"; cd "{b}"; rm -rf src',
    "source": 'source ./clean.sh; cd "{b}"; rm -rf src',
    "git_worktree_remove": 'git worktree remove --force "{b}"; cd "{b}"; rm -rf src',
    "mv_t": 'mv -t "{t}/elsewhere" "{b}"; cd "{b}"; rm -rf src',
    "rmdir_p": 'rmdir -p "{b}/sub"; cd "{b}"; rm -rf src',
    "echo_substitution": 'echo $(mv "{b}" "{t}/m"); cd "{b}"; rm -rf src',
    "assignment_substitution": 'D=$(mv "{b}" "{t}/m"); cd "{b}"; rm -rf src',
    "export_substitution": 'export D=$(mv "{b}" "{t}/m"); cd "{b}"; rm -rf src',
    "prefix_substitution": 'X=$(mv "{b}" "{t}/m") echo hi; cd "{b}"; rm -rf src',
    "test_substitution": 'test -z "$(mv "{b}" "{t}/m")"; cd "{b}"; rm -rf src',
    "backtick": 'printf "%s" `mv "{b}" "{t}/m"`; cd "{b}"; rm -rf src',
    "process_substitution_in": 'echo <(mv "{b}" "{t}/m"); cd "{b}"; rm -rf src',
    "process_substitution_out": 'echo x > >(mv "{b}" "{t}/m"); cd "{b}"; rm -rf src',
    "heredoc_body": 'echo <<EOF\n$(mv "{b}" "{t}/m")\nEOF\ncd "{b}"; rm -rf src',
    # N12: a current-shell body's remover runs in the parent shell.
    "current_shell_assignment": 'X=${ mv "{b}" "{t}/m"; }; cd "{b}"; rm -rf src',
    "current_shell_word": 'echo ${| mv "{b}" "{t}/m"; }; cd "{b}"; rm -rf src',
    "current_shell_quoted": 'echo "${ mv "{b}" "{t}/m"; }"; cd "{b}"; rm -rf src',
}
# The must-allow side of the same rule: a command that leaves every path in place keeps the `cd` certain.
LEAVES_THE_CD_CERTAIN = {
    "mkdir": 'mkdir -p "{b}"; cd "{b}"; rm -rf src',
    "mktemp_substitution": 'D=$(mktemp -d); cd "{b}"; rm -rf src',
    "echo": 'echo "{b}"; cd "{b}"; rm -rf src',
    "test": 'test -d "{b}"; cd "{b}"; rm -rf src',
    "pwd_substitution": 'echo "$(pwd)"; cd "{b}"; rm -rf src',
    "inert_substitution": 'D=$(echo hi); cd "{b}"; rm -rf src',
    "pwd": 'pwd; cd "{b}"; rm -rf src',
}


@pytest.mark.parametrize("form", list(REMOVERS_BEFORE_A_CD.values()), ids=list(REMOVERS_BEFORE_A_CD))
def test_a_cd_into_a_directory_an_earlier_command_removes_is_not_certain(project, removal_target, monkeypatch, form):
    """A `;`-joined cd into a path an earlier command of the same call removed fails, so the delete after it runs in
    the project. The walk trusts only the commands it models as leaving a path in place, so a remover it does not
    name, an unresolved program word, `source`, a git call and a `mv -t` all leave the directory unknown."""
    monkeypatch.delenv("PE_REMOVAL_TOOL", raising=False)
    body, top = removal_target
    command = form.replace("{b}", body).replace("{t}", top)
    assert held_at(command, project) is None, command


@pytest.mark.parametrize("form", list(LEAVES_THE_CD_CERTAIN.values()), ids=list(LEAVES_THE_CD_CERTAIN))
def test_a_command_that_removes_nothing_before_a_cd_keeps_it_certain(project, removal_target, form):
    body, _top = removal_target
    assert same(held_at(form.replace("{b}", body), project), body), form


@pytest.mark.parametrize("holder", list(_substitution_rows(exclude=("function_body", "function_keyword_body"))))
def test_a_remover_in_any_substitution_makes_every_cd_uncertain(project, removal_target, holder):
    body, top = removal_target
    command = holder.replace("{b}", 'mv "%s" "%s/m"' % (body, top)) + '\ncd "%s"; rm -rf src' % body
    assert held_at(command, project) is None, command


@pytest.mark.parametrize("label", ["function_body", "function_keyword_body"])
def test_a_remover_in_a_body_the_call_never_runs_leaves_the_cd_certain(project, removal_target, label):
    """A function definition runs nothing: bash runs its body only at a call, and a call of the name is read as
    unread code as a whole (VC6), so a remover in an uncalled definition reaches no `cd` of the call."""
    body, top = removal_target
    command = (SUBSTITUTION_POSITIONS[label].replace("{s}", '$(mv "%s" "%s/m")' % (body, top))
               + '\ncd "%s"; rm -rf src' % body)
    assert same(held_at(command, project), body), command


@pytest.mark.parametrize("holder", list(_substitution_rows()))
def test_an_inert_body_in_any_substitution_keeps_the_cd_certain(project, removal_target, holder):
    body, _top = removal_target
    command = holder.replace("{b}", "echo hi") + '\ncd "%s"; rm -rf src' % body
    assert same(held_at(command, project), body), command


def test_the_substitution_positions_reach_every_node_the_parser_builds():
    """The position rows are complete when their trees hold every node type the parser builds, and the lexer records
    each row's body, so a new node type or expansion form without a row fails here."""
    from _shell_lex import NODES, nodes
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
def test_an_arithmetic_expansion_runs_no_command(project, removal_target, holder):
    """`$(( ))` that closes as `))` is arithmetic, which runs no command of its own."""
    body, _top = removal_target
    command = holder + '\ncd "%s"; rm -rf src' % body
    assert same(held_at(command, project), body), command


@pytest.mark.parametrize("holder", ['echo $((mv "{b}" "{t}/m") )', 'echo $((mv "{b}" "{t}/m")+(true))',
                                    'echo "$((mv "{b}" "{t}/m") )"'],
                         ids=["space_before_close", "two_groups", "quoted"])
def test_a_dollar_double_paren_that_does_not_close_as_double_paren_is_a_command_substitution(
        project, removal_target, holder):
    """Bash reads `$((` as arithmetic only when its parentheses close as `))`; any other text runs a subshell."""
    body, top = removal_target
    command = holder.replace("{b}", body).replace("{t}", top) + '\ncd "%s"; rm -rf src' % body
    assert held_at(command, project) is None, command


def test_a_quote_inside_an_expansion_inside_a_quote_hides_no_body(project, removal_target):
    """Inside `"..."`, a `${...}` holds its own quotes: `"${X:-")"}"` is one quoted word, so the `)` in it closes no
    substitution and the body after it still runs inside the `$( )`. Bash runs the `mv` below in the substitution."""
    body, top = removal_target
    command = 'echo "$(echo "${X:-")"}"; mv "%s" "%s/m")"; cd "%s"; rm -rf src' % (body, top, body)
    assert held_at(command, project) is None, command
    inert = 'echo "$(echo "${X:-")"}"; echo hi)"; cd "%s"; rm -rf src' % body
    assert same(held_at(inert, project), body), inert
    assert same(held_at('echo "${X:-"a"}"; cd "%s"; rm -rf src' % body, project), body)


@pytest.mark.parametrize("command", [
    'echo() { mv "{b}" "{t}/m"; }; X=$(echo); cd "{b}"; rm -rf src',
    'printf() { mv "{b}" "{t}/m"; }; X=`printf`; cd "{b}"; rm -rf src',
    # A literal eval's definition is the call's too.
    "eval 'echo() { mv \"{b}\" \"{t}/m\"; }'; X=$(echo); cd \"{b}\"; rm -rf src",
], ids=["dollar_paren", "backtick", "eval_defined"])
def test_a_function_the_call_defined_is_no_inert_body(project, removal_target, command):
    """A function the call defines runs its own body wherever its name is called, a substitution body included, so a
    name it shadows is trusted there no more than at the top level."""
    body, top = removal_target
    command = command.replace("{b}", body).replace("{t}", top)
    assert held_at(command, project) is None, command


def test_a_defined_name_no_body_calls_leaves_the_bodies_inert(project, removal_target):
    body, _top = removal_target
    command = 'f() { :; }; X=$(echo hi); cd "%s"; rm -rf src' % body
    assert same(held_at(command, project), body), command


@pytest.mark.parametrize("command", [
    'false() { :; }; false || D="{box}/"; rm -rf "${D}src"',
    ':() { return 1; }; : && D="{box}/"; rm -rf "${D}src"',
    'true() { return 1; }; true && D="{box}/"; rm -rf "${D}src"',
    'clean() { :; }; clean && D="{box}/"; rm -rf "${D}src"',
], ids=["false", "colon", "true", "clean"])
def test_a_call_of_a_function_the_call_defined_is_an_unknown_command(project, tmp_path, command):
    """A function redefining `false`, `:` or `true` inverts the branch the walk would otherwise read. A later call of
    any name the call defined is an unknown command: both outcomes are possible and every value is unknown, whether
    or not the walk models the name."""
    command = command.replace("{box}", tmp_path.as_posix())
    assert held_at(command, project, "D") is None, command


@pytest.mark.parametrize("operand", ['"$PE_EVAL_CODE"', "$PE_EVAL_CODE", '"$(echo hi)"', "'(' "],
                         ids=["quoted_variable", "bare_variable", "substitution", "unparseable"])
def test_an_eval_the_walk_cannot_read_makes_every_later_cd_uncertain(project, removal_target, monkeypatch, operand):
    """An `eval` of anything but literal words may run a remover the walk never reads, so a later move is uncertain."""
    body, _top = removal_target
    monkeypatch.delenv("PE_EVAL_CODE", raising=False)
    command = 'eval %s; cd "%s"; rm -rf src' % (operand, body)
    assert held_at(command, project) is None, command


def test_a_literal_eval_of_inert_words_keeps_the_cd_certain(project, removal_target):
    body, _top = removal_target
    command = "eval 'echo hi'; cd \"%s\"; rm -rf src" % body
    assert same(held_at(command, project), body), command


@pytest.mark.parametrize("form", list(LOOP_FORMS.values()), ids=list(LOOP_FORMS))
def test_a_remover_anywhere_in_a_loop_body_makes_every_cd_in_it_uncertain(project, removal_target, form):
    """The body runs again after its own last command, so a move or remove anywhere in it precedes every `cd` in it."""
    body, top = removal_target
    tail = 'mv "%s" "%s/m"' % (body, top)
    command = form.replace("{body}", 'cd "{b}"; rm -rf src; ' + tail).replace("{tail}", tail).replace("{b}", body)
    assert held_at(command, project) is None, command


@pytest.mark.parametrize("form", [f for k, f in LOOP_FORMS.items() if "{body}" in f],
                         ids=[k for k, f in LOOP_FORMS.items() if "{body}" in f])
def test_an_inert_loop_body_keeps_its_cd_certain(project, removal_target, form):
    """A delete in the body is itself a remover, so the directory the walk holds after the `cd` is what decides."""
    body, top = removal_target
    for tail, certain in (("echo done", True), ('mv "%s" "%s/m"' % (body, top), False)):
        command = form.replace("{body}", 'cd "%s"; pwd; %s' % (body, tail))
        held = held_at(command, project, marker="pwd")
        assert same(held, body) is certain, (command, held)


@pytest.mark.parametrize("position", ["{c}; cd \"{b}\"; rm -rf src", "X=$({c}); cd \"{b}\"; rm -rf src"],
                         ids=["top_level", "substitution"])
@pytest.mark.parametrize("reader", INERT_READERS)
def test_a_pure_reader_before_a_cd_keeps_it_certain(project, removal_target, position, reader):
    body, _top = removal_target
    command = position.replace("{c}", reader).replace("{b}", body)
    assert same(held_at(command, project), body), command


@pytest.mark.parametrize("position", ["{c}; cd \"{b}\"; rm -rf src", "X=$({c}); cd \"{b}\"; rm -rf src"],
                         ids=["top_level", "substitution"])
@pytest.mark.parametrize("neighbour", UNTRUSTED_NEIGHBOURS)
def test_a_command_with_a_write_or_exec_form_before_a_cd_leaves_it_uncertain(project, removal_target, position,
                                                                             neighbour):
    body, _top = removal_target
    command = position.replace("{c}", neighbour).replace("{b}", body)
    assert held_at(command, project) is None, command


@pytest.mark.parametrize("command", ['PATH="{t}:$PATH"; cat f; cd "{b}"; rm -rf src',
                                    'export PATH="{t}:$PATH"; X=$(grep -c x f); cd "{b}"; rm -rf src',
                                    'X=$(PATH="{t}" cat f); cd "{b}"; rm -rf src'],
                         ids=["assignment", "export", "prefix_in_substitution"])
def test_a_call_that_sets_path_trusts_no_reader_by_name(project, removal_target, command):
    """A PATH the call sets may resolve a trusted reader's name to any program."""
    body, top = removal_target
    command = command.replace("{b}", body).replace("{t}", top)
    assert held_at(command, project) is None, command


@pytest.mark.parametrize("command", ["cat > m <<'EOF'\nset PATH first\nEOF\ncd \"{b}\"; rm -rf src",
                                    'echo "the PATH is long"; cd "{b}"; rm -rf src',
                                    'echo "$PATH"; CDPATH_NOTE=1; cd "{b}"; rm -rf src'],
                         ids=["heredoc_prose", "quoted_prose", "read_and_neighbour_name"])
def test_a_call_that_only_mentions_path_keeps_the_cd_certain(project, removal_target, command):
    body, _top = removal_target
    command = command.replace("{b}", body)
    assert same(held_at(command, project), body), command


# CDPATH may send a relative `cd` name to another directory: a call that sets it leaves that move uncertain, and a
# call that only names it (a heredoc, a quoted word) leaves it certain, as for PATH. The relative `.claude` is a
# directory the project holds, so the delete after a certain `cd` runs in it.
@pytest.mark.parametrize("command", ["CDPATH=/elsewhere; cd .claude; rm -rf scratch/x",
                                    "export CDPATH=/elsewhere; cd .claude; rm -rf scratch/x",
                                    ": ${CDPATH:=/elsewhere}; cd .claude; rm -rf scratch/x",
                                    "CDPATH=/elsewhere cd .claude; rm -rf scratch/x",
                                    "CDPATH=/elsewhere pushd .claude; rm -rf scratch/x"],
                         ids=["assignment", "export", "default_assignment", "prefix_cd",
                              "prefix_pushd"])
def test_a_call_that_sets_cdpath_leaves_a_relative_cd_uncertain(project, command):
    assert held_at(command, project) is None, command


def test_a_bare_cdpath_export_sets_no_value_so_a_relative_cd_stays_certain(project):
    assert same(held_at("export CDPATH; cd .claude; rm -rf scratch/x", project), project / ".claude")


def test_a_prefix_empty_cdpath_assignment_keeps_a_relative_cd_certain(project):
    assert same(held_at("CDPATH= cd .claude; rm -rf scratch/x", project), project / ".claude")


def test_a_prefix_cdpath_assignment_leaves_an_absolute_cd_certain(project, removal_target):
    body, _top = removal_target
    assert same(held_at('CDPATH=/elsewhere cd "%s"; rm -rf src' % body, project), body)


def test_a_prefix_cdpath_assignment_does_not_persist_after_the_move(project):
    target = project / ".claude"
    assert same(held_at("CDPATH=/elsewhere cd %s; cd scratch; rm -rf x" % target.as_posix(), project),
                target / "scratch")


@pytest.mark.parametrize("command", ["cat > m <<'EOF'\nset CDPATH first\nEOF\ncd .claude; rm -rf scratch/x",
                                    'echo "the CDPATH is long"; cd .claude; rm -rf scratch/x'],
                         ids=["heredoc_prose", "quoted_prose"])
def test_a_call_that_only_mentions_cdpath_keeps_a_relative_cd_certain(project, command):
    assert same(held_at(command, project), project / ".claude"), command


def test_a_cdpath_set_after_the_cd_leaves_it_certain(project):
    """VC2: CDPATH is read in order, so a write after the `cd` changes nothing the `cd` already did."""
    assert same(held_at("cd .claude; CDPATH=/elsewhere; rm -rf scratch/x", project), project / ".claude")


@pytest.mark.parametrize("form", ['pushd -n "{b}"; rm -rf src', "pushd -n; rm -rf src"])
def test_a_pushd_that_changes_no_directory_leaves_the_shell_where_it_is(project, removal_target, form):
    """`-n` adds to the directory stack without changing the directory, so the delete runs where the shell stood."""
    body, _top = removal_target
    assert same(held_at(form.replace("{b}", body), project), project)


def test_a_pushd_stack_index_is_not_a_literal_directory(project):
    """`pushd -1` names the stack entry, never a directory named `-1`."""
    (project / "-1").mkdir()
    assert held_at("pushd -1; rm -rf src", project) is None


def test_pushd_after_double_dash_reads_a_dash_name_as_a_directory(project):
    (project / "-1").mkdir()
    assert same(held_at("pushd -- -1; rm -rf src", project), project / "-1")


def test_a_cd_option_bundle_with_a_directory_moves_there(project, removal_target):
    """A bundled option word (`-LP`) is options, not an operand, so the literal directory after it moves the shell."""
    body, _top = removal_target
    assert same(held_at('cd -LP "%s"; rm -rf src' % body, project), body)


def test_a_cd_option_bundle_with_no_directory_leaves_it_unknown(project):
    """An option-only `cd` with a bundled option names HOME, never a directory named `-Pe`."""
    assert held_at("cd -Pe; rm -rf src", project) is None


# --- values at a point ----------------------------------------------------------------------------------------


UNPROVEN_ASSIGNMENT = ('for i in 1; do\nPE_ORDER_BASE=%s\ndone; rm -rf "$PE_ORDER_BASE/order_probe"',
                       'case x in x)\nPE_ORDER_BASE=%s\n;; esac; rm -rf "$PE_ORDER_BASE/order_probe"',
                       'f() {\nPE_ORDER_BASE=%s\n}; f; rm -rf "$PE_ORDER_BASE/order_probe"')


@pytest.mark.parametrize("command", USE_BEFORE_ASSIGN)
def test_a_use_before_its_assignment_reads_the_inherited_value(project, monkeypatch, command):
    """F9: where no assignment reaches the delete the walk holds the inherited value itself, never just "not the
    later one"; where a loop, `case` or called function may assign first it holds nothing."""
    inherited = project.as_posix()
    monkeypatch.setenv("PE_ORDER_BASE", inherited)
    scratch = (project / ".claude" / "scratch" / "order_probe").as_posix()
    held = held_at(command % scratch, project, "PE_ORDER_BASE")
    if command in UNPROVEN_ASSIGNMENT:
        assert held is None, held
    else:
        assert same(held, inherited), held


@pytest.mark.parametrize("command", ['PE_ORDER_BASE="%s"; rm -rf "$PE_ORDER_BASE/order_probe"',
                                    'PE_ORDER_BASE="%s" && rm -rf "$PE_ORDER_BASE/order_probe"',
                                    # `false` always fails, so the `||` alternative always runs; the assignment is certain.
                                    'false || PE_ORDER_BASE="%s"; rm -rf "$PE_ORDER_BASE/order_probe"'],
                         ids=["sequence", "and", "or_after_false"])
def test_an_assignment_before_its_use_still_reads_it(project, monkeypatch, command):
    monkeypatch.setenv("PE_ORDER_BASE", project.as_posix())
    scratch = (project / ".claude" / "scratch").as_posix()
    assert held_at(command % scratch, project, "PE_ORDER_BASE") == scratch, command


def test_a_loop_keeps_a_value_its_body_never_sets(project, tmp_path):
    """VC7: the fixpoint drops only what the body sets, so a name the loop text merely mentions survives and the
    delete it names is judged."""
    command = 'D="%s"; for i in 1; do : D; rm -rf "$D"; done' % tmp_path.as_posix()
    assert held_at(command, project, "D") == tmp_path.as_posix(), command


def test_a_called_functions_trap_leaves_every_later_value_unknown(project, tmp_path):
    """VC10/S5: a call of a defined name is unread, so the trap its body installs still reaches every later value."""
    command = 'f() { trap \'X="{project}/"\' DEBUG; }; f; X="%s/"; rm -rf "${X}src"' % tmp_path.as_posix()
    assert held_at(_in_project(command, project), project, "X") is None, command


# --- the directory along a path ---------------------------------------------------------------------------------


def _held_directory(command, project):
    return held_at(_in_project(command, project), project)


@pytest.mark.parametrize("command", SHELL_DIRECTORY_UNCERTAIN)
def test_a_cd_the_shell_may_not_hold_never_moves_the_delete(project, command):
    held = _held_directory(command, project)
    assert not same(held, os.environ["TEMP"]) and (held is None or same(held, project)), (command, held)


@pytest.mark.parametrize("command", SHELL_DIRECTORY_CERTAIN)
def test_a_cd_the_shell_certainly_ran_moves_the_delete(project, command):
    assert same(_held_directory(command, project), os.environ["TEMP"]), command


@pytest.mark.parametrize("command", [c for c in SHELL_DIRECTORY_BACK_IN_PROJECT if "${D:=" not in c])
def test_a_construct_that_moves_back_into_the_project_keeps_the_delete_there(project, command):
    held = _held_directory(command, project)
    assert not same(held, os.environ["TEMP"]) and (held is None or same(held, project)), (command, held)


def test_a_default_assignment_leaves_the_value_the_delete_reads_unknown(project):
    """The row moves no directory: `: ${D:=...}` writes D through an expansion, which the walk does not read, so the
    delete's target `${D}src` has no value."""
    command = _in_project(next(c for c in SHELL_DIRECTORY_BACK_IN_PROJECT if "${D:=" in c), project)
    assert held_at(command, project, "D") is None, command


@pytest.mark.parametrize("command", SHELL_DIRECTORY_STAYS_IN_TEMP)
def test_a_move_back_inside_a_subshell_leaves_the_delete_in_temp(project, command):
    assert same(_held_directory(command, project), os.environ["TEMP"]), command


# --- code a command installs or reads from a value --------------------------------------------------------------


@pytest.mark.parametrize("form", list(INSTALLED_OR_UNREAD.values()), ids=list(INSTALLED_OR_UNREAD))
def test_code_a_command_installs_or_reads_from_a_value_leaves_the_cd_uncertain(project, removal_target, form):
    command = _s4_form(form, removal_target, project)
    name = "HOME" if form.startswith("HOME=") else "PWD"
    assert held_at(command, project, name) is None, command


@pytest.mark.parametrize("form", list(VC8_MUST_ALLOW.values()), ids=list(VC8_MUST_ALLOW))
def test_a_builtin_row_that_moves_and_removes_nothing_keeps_the_cd_certain(project, removal_target, form):
    command = _s4_form(form, removal_target, project)
    name = "D" if form.startswith("D=") else "PWD"
    assert same(held_at(command, project, name), removal_target[0]), command


@pytest.mark.parametrize("form", list(VC8_CONTROLS.values()), ids=list(VC8_CONTROLS))
def test_the_form_of_a_trusted_row_that_runs_code_still_denies(project, removal_target, form):
    command = _s4_form(form, removal_target, project)
    assert held_at(command, project) is None, command


@pytest.mark.parametrize("form", CHILD_SHELL_REMOVAL + PIPELINE_SIBLING_REMOVAL + JOB_REMOVAL)
def test_a_sibling_or_child_shell_removal_reaches_every_later_cd(project, removal_target, form):
    command = _s4_form(form, removal_target, project)
    assert held_at(command, project) is None, command


# --- exports and values at a git call (the commit floor reads the same walk) ------------------------------------


MIS_SCOPED_ASSIGNMENT = [
    '{ true; W=/own/wt2; } | cat; git -C "$W" status',
    '( true # )\nW=/own/wt2 ); git -C "$W" status',
    '( cat <<EOF\n)\nEOF\nW=/own/wt2 ); git -C "$W" status',
    'false && W=/own/wt2; git -C "$W" status',
    'false && W=/own/wt2 && (true); git -C "$W" status',
    'true || W=/own/wt2; git -C "$W" status',
    'if false; then\nW=/own/wt2\nfi; git -C "$W" status',
    'for i in 1; do\nW=/own/wt2\ndone; git -C "$W" status',
    'case x in x)\nW=/own/wt2\n;; esac; git -C "$W" status',
    'f() {\nW=/own/wt2\n}; f; git -C "$W" status',
    'W=/own/wt2 && true & git -C "$W" status',
    'if false; then\necho }\nW=/own/wt2\nfi; git -C "$W" status',
    '( case x in x) W=/own/wt2 ;; esac ); git -C "$W" status',
    # A substitution in a loop header, a case subject or a select list runs before the walk reaches the body, so it
    # reads the values the shell holds there, never an earlier segment's.
    'W=/own/wt2; W=$(echo /main); for f in $(git -C "$W" status); do :; done',
    'W=/own/wt2; W=$(echo /main); case $(git -C "$W" status) in x) ;; esac',
    'W=/own/wt2; W=$(echo /main); select f in $(git -C "$W" status); do :; done',
]


@pytest.mark.parametrize("command", MIS_SCOPED_ASSIGNMENT)
def test_a_subshell_or_skipped_assignment_never_names_the_git_checkout(command, monkeypatch):
    """An assignment in a subshell never reaches the parent, and one behind `&&`, `||` or a control-flow body may be
    skipped, so the value `git -C` reads is unknown."""
    monkeypatch.delenv("W", raising=False)
    assert held_at(command, "/w", "W", marker="git -C") is None
    import _git_commit as seam
    calls = seam.git_invocations(command, "/w")
    assert calls and all(call.cwd is None for call in calls), [call.cwd for call in calls]


@pytest.mark.parametrize("command", ['W=%s; git -C "$W" status', 'W=%s && git -C "$W" status',
                                    'false || W=%s; git -C "$W" status',  # `false` always fails: the alternative runs
                                    'if true; then\nW=%s\ngit -C "$W" status\nfi', '(W=%s; git -C "$W" status)'],
                         ids=["sequence", "and", "or_after_false", "if", "subshell"])
def test_a_certain_assignment_still_names_the_git_checkout(command):
    assert held_at(command % "/own/wt2", "/w", "W", marker="git -C") == "/own/wt2", command
    import _git_commit as seam
    calls = seam.git_invocations(command % "/own/wt2", "/w")
    assert calls and all(same(call.cwd, "/own/wt2") for call in calls), [call.cwd for call in calls]


@pytest.mark.parametrize("use", ('"$W"', '"${W}"'))
def test_a_variable_assigned_after_the_git_call_does_not_name_its_repo(use, monkeypatch):
    """`git -C` runs before the assignment, so the shell's `-C` operand is the inherited value, not the repo."""
    monkeypatch.delenv("W", raising=False)
    assert held_at('git -C %s commit -m change; W=/own/wt2' % use, "/w", "W", marker="git -C") is None
    assert held_at('W=/own/wt2; git -C %s commit -m change' % use, "/w", "W", marker="git -C") == "/own/wt2"
    import _git_commit as seam
    before = seam.commit_invocations('git -C %s commit -m change; W=/own/wt2' % use, "/w")
    after = seam.commit_invocations('W=/own/wt2; git -C %s commit -m change' % use, "/w")
    assert before and all(call.cwd is None for call in before), [call.cwd for call in before]
    assert after and all(same(call.cwd, "/own/wt2") for call in after), [call.cwd for call in after]


@pytest.mark.parametrize("command", ['cd $NOPE_X; echo $(git restore .)', 'cd $NOPE_X; git restore .',
                                     'cd "$TEMP/nope_xyz_123"; git restore .'])
def test_an_unknown_directory_never_reads_the_checking_process_pwd(project, command, monkeypatch):
    monkeypatch.delenv("NOPE_X", raising=False)
    monkeypatch.setenv("PWD", str(project))
    assert held_at(command, project, marker="git restore") is None, command
    import _git_commit as seam
    calls = [call for call in seam.git_invocations(command, str(project)) if call.sub == "restore"]
    assert calls and all(call.cwd is None for call in calls), [call.cwd for call in calls]


def test_a_git_c_entry_is_appended_to_an_exported_config_parameters(monkeypatch):
    """floorg6 O2: git appends each `-c` entry to the GIT_CONFIG_PARAMETERS it inherits, so the one environment the
    invocation runs with holds both, the exported entries first."""
    import _git_commit as seam
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    command = "export GIT_CONFIG_PARAMETERS=\"'a.b=1'\"; git -c c.d=2 status"
    call = next(one for one in seam.git_invocations(command, "/w") if one.sub == "status")
    assert call.git_env["GIT_CONFIG_PARAMETERS"] == "'a.b=1' 'c.d=2'", call.git_env
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'e.f=3'")
    call = next(one for one in seam.git_invocations("git -c c.d=2 status", "/w") if one.sub == "status")
    assert call.git_env["GIT_CONFIG_PARAMETERS"] == "'e.f=3' 'c.d=2'", call.git_env


def _exports_at(command, marker="git ", cwd="/w"):
    return walk._git_env_at(walk.literal_values(command, cwd, inherit_environment=False).at(command.rindex(marker)))


@pytest.mark.parametrize("command", [
    "(export GIT_INDEX_FILE=/alt.index); git commit -m x",
    "export GIT_INDEX_FILE=/alt.index & git commit -m x",
    "true || export GIT_INDEX_FILE=/alt.index; git commit -m x",
], ids=["subshell", "background", "skipped_or"])
def test_a_git_export_outside_the_commits_shell_never_reaches_it(command):
    """A GIT_* export reaches a commit only from the shell that runs the commit: a subshell, a background list and a
    skipped `||` alternative hand it nothing."""
    assert _exports_at(command) == {}
    import _git_commit as seam
    calls = seam.git_invocations(command, "/w")
    assert calls and all(call.git_env == {} for call in calls), [call.git_env for call in calls]


def test_an_unconditional_git_export_still_reaches_the_commit():
    command = "export GIT_INDEX_FILE=/alt.index; git commit -m x"
    assert _exports_at(command) == {"GIT_INDEX_FILE": "/alt.index"}
    import _git_commit as seam
    calls = seam.git_invocations(command, "/w")
    assert calls and calls[0].git_env == {"GIT_INDEX_FILE": "/alt.index"}, [call.git_env for call in calls]


@pytest.mark.parametrize("command", [
    "[ -f a ] && export GIT_INDEX_FILE; GIT_INDEX_FILE=/alt.index; git commit -m x",
    'export "$PE_UNSET_NAME"; git commit -m x',
], ids=["exported_on_one_path", "unreadable_name"])
def test_an_export_the_walk_cannot_be_sure_of_reads_unprovable(command):
    """A value every path holds but only one exports, or an export of a name the walk cannot read, is neither a
    certain export nor none: an absent GIT_INDEX_FILE would read as the default index."""
    assert _exports_at(command).get("GIT_INDEX_FILE") == walk._UNPROVABLE


@pytest.mark.parametrize("command", [
    "GIT_INDEX_FILE=/alt.index; export GIT_INDEX_FILE; git commit -m x",
    "export GIT_INDEX_FILE=/alt.index; export GIT_INDEX_FILE; git commit -m x",
    "export GIT_INDEX_FILE=/alt.index; export -n GIT_INDEX_FILE; export GIT_INDEX_FILE; git commit -m x",
], ids=["assigned_then_exported", "exported_twice", "unexported_then_exported"])
def test_a_bare_export_leaves_the_value_the_shell_holds(command):
    """`export NAME` sets the exported flag and no value, so the literal the shell holds is the one git reads."""
    assert _exports_at(command) == {"GIT_INDEX_FILE": "/alt.index"}


def test_a_bare_export_keeps_the_literals_the_paths_gave_a_name():
    command = "if c; then export GIT_DIR=/a/.git; fi; export GIT_DIR; git commit -m x"
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("git "))
    assert walk._git_env_at(point) == {"GIT_DIR": walk._UNPROVABLE}
    assert walk.git_env_maybe(point) == {"GIT_DIR": frozenset(("/a/.git", None))}


def test_an_export_that_assigns_still_replaces_the_literals_the_paths_gave_a_name():
    command = "if c; then export GIT_DIR=/a/.git; fi; export GIT_DIR=/b/.git; git commit -m x"
    assert _exports_at(command) == {"GIT_DIR": "/b/.git"}
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("git "))
    assert walk.git_env_maybe(point) == {}


def test_a_held_value_is_not_an_export_until_every_path_exports_it():
    """`_git_env_at` on a state that holds the value while only some path exported the name: certainty of the export,
    never presence of the value, decides."""
    state = {walk._ENV: {"GIT_INDEX_FILE": frozenset((("/alt.index", True), ("/alt.index", None)))},
             "GIT_INDEX_FILE": "/alt.index"}
    assert walk._git_env_at(state) == {"GIT_INDEX_FILE": walk._UNPROVABLE}


# A point the walk cannot read (a sourced file, an unresolved program word, an `eval` of a value, a DEBUG trap, a
# function or loop body that may set anything) drops every value. The names the shell had exported stay unprovable
# rather than vanishing: an absent GIT_INDEX_FILE reads as the default index, which judges content the commit never
# had. Each row is one unknown kind the engine names.
UNKNOWN_VALUE_POINTS = [
    "source ./env.sh",
    "$PE_UNSET_TOOL --check",
    'eval "$PE_UNSET_SETUP"',
    "trap 'echo hi' DEBUG",
    "f() { :; }; f",
    'for t in a b; do "$t"; done',
]


@pytest.mark.parametrize("unknown", UNKNOWN_VALUE_POINTS)
def test_a_known_git_export_stays_unprovable_after_a_point_the_walk_cannot_read(unknown):
    import _git_commit as seam
    env = _exports_at("export GIT_INDEX_FILE=/alt.index; %s; git commit -m x" % unknown)
    assert env["GIT_INDEX_FILE"] == walk._UNPROVABLE, env
    assert seam.resolve_index(env, None)[0] is None


def test_a_function_definition_alone_leaves_the_export_provable():
    """VC6/S5: a definition runs nothing, so a body the walk cannot read is no unread point until it is called."""
    defined = "export GIT_INDEX_FILE=/alt.index; f() { $1; }; git commit -m x"
    called = "export GIT_INDEX_FILE=/alt.index; f() { $1; }; f; git commit -m x"
    assert _exports_at(defined)["GIT_INDEX_FILE"] == "/alt.index"
    assert _exports_at(called)["GIT_INDEX_FILE"] == walk._UNPROVABLE
    import _git_commit as seam
    calls = seam.git_invocations(defined, "/w")
    assert calls and calls[-1].git_env["GIT_INDEX_FILE"] == "/alt.index", [call.git_env for call in calls]
    calls = seam.git_invocations(called, "/w")
    assert calls and calls[-1].git_env["GIT_INDEX_FILE"] == walk._UNPROVABLE, [call.git_env for call in calls]


def test_a_sourced_files_own_export_is_unprovable_too():
    """The call cannot read a sourced file, so a GIT_* name it never exported is no more provable than one it did."""
    command = "source ./env.sh; git commit -m x"
    assert _exports_at(command)["GIT_INDEX_FILE"] == walk._UNPROVABLE
    import _git_commit as seam
    calls = seam.git_invocations(command, "/w")
    assert calls and calls[-1].git_env["GIT_INDEX_FILE"] == walk._UNPROVABLE, [call.git_env for call in calls]


def test_allexport_exports_the_index_a_commit_publishes():
    """N2: `set -a` exports every later assignment, so the index a later commit reads is the one assigned, never the
    default one."""
    command = "set -a; GIT_INDEX_FILE=/alt.index; git -C /r commit -m x"
    assert _exports_at(command)["GIT_INDEX_FILE"] == "/alt.index"
    import _git_commit as seam
    calls = seam.git_invocations(command, "/w")
    assert calls and calls[-1].git_env.get("GIT_INDEX_FILE", "").replace("\\", "/").endswith("/alt.index"), [
        call.git_env for call in calls]


@pytest.mark.parametrize("command,expected", [
    ("declare -x GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("typeset -x GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("declare -gx GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("export A=1 GIT_DIR=/m/.git", {"A": "1", "GIT_DIR": "/m/.git"}),
    ("declare GIT_DIR=/m/.git; export GIT_DIR", {"GIT_DIR": "/m/.git"}),
    ("readonly GIT_DIR=/m/.git; export GIT_DIR", {"GIT_DIR": "/m/.git"}),
    ("X=/m/.git; declare -x GIT_DIR=$X", {"GIT_DIR": "/m/.git"}),
    ("eval 'declare -x GIT_DIR=/m/.git'", {"GIT_DIR": "/m/.git"}),
    ("declare -x GIT_DIR; GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("GIT_DIR=/w/.git; export GIT_DIR; GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("set -a; GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("set -o allexport; GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("set -a; GIT_DIR=/m/.git; set +a", {"GIT_DIR": "/m/.git"}),
    ("set -a; declare GIT_DIR=/m/.git", {"GIT_DIR": "/m/.git"}),
    ("set -a; set +a; GIT_DIR=/m/.git", {}),
    ("set +o allexport; GIT_DIR=/m/.git", {}),
    ("GIT_DIR=/m/.git", {}),
    ("declare -x GIT_DIR=/m/.git; declare +x GIT_DIR", {"GIT_DIR": None}),
    ("export GIT_DIR=/m/.git; export -n GIT_DIR", {"GIT_DIR": None}),
    ("export GIT_DIR=/m/.git; unset GIT_DIR; GIT_DIR=/w/.git", {"GIT_DIR": None}),
], ids=lambda value: value if isinstance(value, str) else None)
def test_a_git_call_runs_with_each_exported_names_value_whichever_builtin_set_it(command, expected):
    """A name has a value and an export attribute, each set by its own builtins and options; the environment a git
    call runs with is the exported names' values (bash 5.3: `declare -x`, `typeset -x`, `readonly`, `set -a`)."""
    assert _exports_at(command + "; git commit -m x") == expected


def test_a_value_assigned_on_one_path_and_exported_after_keeps_each_paths_value():
    command = "if c; then GIT_DIR=/m/.git; fi; export GIT_DIR; git commit -m x"
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("git "))
    assert walk._git_env_at(point) == {"GIT_DIR": walk._UNPROVABLE}
    assert walk.git_env_maybe(point) == {"GIT_DIR": frozenset(("/m/.git", None))}


def test_a_value_the_walk_does_not_hold_stays_one_of_the_paths_values():
    """A path that exports a value the text names as a variable passes git a value the walk does not hold
    (`_UNPROVABLE`); the path that does not export it passes none."""
    command = 'if c; then export GIT_DIR="$X"; fi; git commit -m x'
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("git "))
    assert walk.git_env_maybe(point) == {"GIT_DIR": frozenset((walk._UNPROVABLE, None))}


def test_a_for_variable_holds_each_listed_literal_on_its_own_path():
    """Each pass binds the next listed word: a name the loop exports passes git each literal the header lists."""
    command = "for GIT_DIR in /a/.git /b/.git; do export GIT_DIR; git commit -m x; done"
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("git "))
    assert walk.git_env_maybe(point) == {"GIT_DIR": frozenset(("/a/.git", "/b/.git"))}


@pytest.mark.parametrize("unknown", UNKNOWN_VALUE_POINTS + ["declare -n R=GIT_DIR", "export $N=/m/.git"])
def test_after_a_point_the_walk_cannot_read_every_repository_name_reads_unread(unknown):
    """Unread code may export any repository: the name reads unread (None), never as a value the text spells."""
    command = "%s; git commit -m x" % unknown
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("git "))
    maybe = walk.git_env_maybe(point)
    assert all(name in maybe and maybe[name] is None for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")), maybe


@pytest.mark.parametrize("command,name,value", [
    ("X=/a; X=/b; cd /w", "X", "/b"),
    ("if c; then X=/a; else X=/b; fi; X=/c; cd /w", "X", "/c"),
    ("set -a; X=/a; cd /w", "X", "/a"),
])
def test_a_name_holds_the_last_literal_its_path_assigned(command, name, value):
    """The walk is path-sensitive: a name assigned again holds the last literal on every path, and `set -a` changes
    only the export attribute, never which values the walk holds."""
    point = walk.literal_values(command, "/w", inherit_environment=False).at(command.rindex("cd "))
    assert point.get(name) == value, point


def _overlay(command, marker="git", inherit=True, changed=False):
    from _shell_lex import lex
    words = next(segment.words for segment in lex(command) if any(word.value == marker for word in segment.words))
    at = next(i for i, word in enumerate(words) if word.value == marker)
    values = walk.literal_values(command, "/w", inherit_environment=inherit)
    state = values.at(command.index(marker))
    env = walk.command_environment(state, words, at)
    return walk.changed_environment(env, state) if changed else env


@pytest.mark.parametrize("command,expected", [
    # one overlay: the command's own prefix, the shell's exports and an inherited name the shell changed
    ("HOME=/x git status", {"HOME": "/x"}),
    ("export GIT_DIR=/g; git status", {"GIT_DIR": "/g"}),
    ("HOME=/x; git status", {"HOME": "/x"}),                 # an inherited name stays exported after an assignment
    ("X=/x; git status", {}),                                # a name git does not read
    ("unset GIT_DIR; git status", {"GIT_DIR": None}),
    ("GIT_INDEX_FILE=$U git status", {"GIT_INDEX_FILE": walk._UNPROVABLE}),
    ("GIT_EDITOR=true git commit", {"GIT_EDITOR": "true"}),
    # round 8 F14: a prefix value is read by the assignment rule, which neither splits nor globs (bash does neither
    # for `NAME=$X cmd`); a `~` or a substitution the walk cannot read stays unprovable
    ("X='a b'; GIT_INDEX_FILE=$X git status", {"GIT_INDEX_FILE": "a b"}),
    ("X='a b'; GIT_INDEX_FILE=\"$X/i\" git status", {"GIT_INDEX_FILE": "a b/i"}),
    ("GIT_DIR=~/g git status", {"GIT_DIR": walk._UNPROVABLE}),
    ("GIT_DIR=$(echo x) git status", {"GIT_DIR": walk._UNPROVABLE}),
    ("export EDITOR=x; EDITOR=y git commit", {"EDITOR": "y"}),
    ("git status", {}),
    # a name a git call's own `--config-env=<key>=<name>` names is one git reads, wherever the shell sets it
    ("E=vi git --config-env=core.editor=E commit", {"E": "vi"}),
    ("export E=vi; git --config-env core.editor=E commit", {"E": "vi"}),
    ("export E=vi; git -C /w --config-env=core.editor=E commit", {"E": "vi"}),
    ("E=vi git commit", {}),                                 # no option names it
    ("E=vi git commit --config-env=core.editor=E", {}),      # an option after the subcommand is the subcommand's
])
def test_one_overlay_holds_the_prefix_the_exports_and_the_inherited_names_the_shell_changed(command, expected,
                                                                                            monkeypatch):
    monkeypatch.setenv("HOME", "/home/h")
    monkeypatch.delenv("GIT_DIR", raising=False)
    assert _overlay(command) == expected, command


def test_a_config_env_word_of_a_program_that_is_not_git_names_no_name():
    assert _overlay("E=vi echo --config-env=core.editor=E", marker="echo") == {}


def test_a_walk_of_a_shell_that_ran_elsewhere_holds_no_baseline(monkeypatch):
    """round 7 F1: the hook process's HOME is no fact about a shell that ran elsewhere, and its own prefix still
    counts."""
    monkeypatch.setenv("HOME", "/home/h")
    assert _overlay("git status", inherit=False) == {}
    assert _overlay("HOME=/x git status", inherit=False) == {"HOME": "/x"}
    assert _overlay("git status", inherit=True) == {}


def test_a_value_equal_to_the_baseline_is_no_change(monkeypatch):
    monkeypatch.setenv("HOME", "/home/h")
    assert _overlay("HOME=/home/h git status") == {"HOME": "/home/h"}
    assert _overlay("HOME=/home/h git status", changed=True) == {}
    assert _overlay("HOME=/x git status", changed=True) == {"HOME": "/x"}


def test_a_nested_walk_keeps_the_baseline_of_the_state_it_continues(monkeypatch):
    """A child shell's walk is seeded from its parent's state, so it holds what the parent inherited."""
    monkeypatch.setenv("HOME", "/home/h")
    parent = walk.literal_values("true", "/w").at(0)
    child = walk.literal_values("git status", "/w", inherit_environment=False, known=parent).at(0)
    assert walk.baseline(child) == os.environ and walk.baseline(walk._unknown(child)) == os.environ


@pytest.mark.parametrize("name,config,program,git", [
    ("GIT_CONFIG_KEY_3", True, False, True), ("GIT_CONFIG_NOSYSTEM", True, False, True), ("HOME", True, False, True),
    ("XDG_CONFIG_HOME", True, False, True), ("GIT_EXEC_PATH", True, False, True), ("EDITOR", False, True, True),
    ("GIT_SSH_COMMAND", False, True, True), ("GIT_INDEX_FILE", False, False, True), ("PATH", False, False, False),
])
def test_one_table_names_what_git_reads_and_runs(name, config, program, git):
    assert (walk.moves_configuration(name), walk.names_program(name), walk.git_environment_name(name)) == (
        config, program, git)


def test_a_planted_guard_that_imports_the_seam_carries_the_write_grammar():
    """The commit seam's write report and the walk's `classify` ask `_shell_writes` at call time, so a copy of a
    guard planted by its import closure (`tests/_module_closure.py`, which reads module-level imports only) holds the
    grammar and its tables only when a module-level import names them."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _module_closure import closure
    for entry in ("hooks/_git_commit.py", "hooks/_shell_walk.py", "hooks/_own_worktree.py"):
        carried = closure([entry])
        assert {"hooks/_shell_writes.py", "hooks/_git_options.py", "hooks/_shell_lex.py"} <= set(carried), entry


@pytest.mark.parametrize("command, here", [
    ("x=$(git log $b); git merge-base x y", True),
    ('for b in a b; do x=$(git log "$b") && git status; done; git status', True),
    ("for b in a b; do git merge-base x y && echo z || echo \"$(git diff $b)\"; done", True),
    # a body that may run a program may have removed a path, so a later `cd` may fail
    ("x=$(git branch $b); git merge-base x y", False),
    ("x=$(git fetch $r); git status", False),
])
def test_a_substitution_whose_git_call_cannot_remove_a_path_marks_no_removal(command, here):
    """An unread word in a diff-family call is at most one output file, so the body removes nothing; a call whose
    options run a program may have removed a path. Neither moves the shell (fx-wtfix)."""
    end = walk.literal_values(command, "/w", inherit_environment=False).at(len(command))
    assert end.get("PWD") == "/w" and (not end.get(walk._REMOVED)) is here, command


@pytest.mark.parametrize("command,value", [
    ("sudo env GIT_DIR=/m/.git git commit", "/m/.git"), ("xargs -i env GIT_DIR=/m/.git git commit", "/m/.git"),
    ("sudo GIT_DIR=/m/.git git commit", "/m/.git"), ("env GIT_DIR=/m/.git sudo git commit", "/m/.git"),
    ("xargs -I GIT_DIR=y git commit", None), ("timeout -s GIT_DIR=y 5 git commit", None),
])
def test_the_environment_a_wrapped_program_runs_with_is_read_past_sudo_and_xargs(command, value):
    """Amendment 1 F5: which words before the program are wrappers, options, values and environment edits is one
    reading (`_shell_lex.command_parts`), so an edit behind `sudo` or `xargs` reaches the program and an option's value
    is no edit."""
    import _shell_lex
    words = _shell_lex.lex(command)[0].words
    at = [word.value for word in words].index("git")
    assert walk.command_environment({}, words, at).get("GIT_DIR") == value, command


@pytest.mark.parametrize("command,texts", [
    ("git rebase -x 'rm x' HEAD", ["rm x"]), ("sudo git rebase -x 'rm x' HEAD", ["rm x"]),
    ("FOO=1 timeout 5 git rebase -x 'rm x' HEAD", ["rm x"]), ("xargs git rebase -x 'rm x'", ["rm x"]),
    ("echo git rebase -x 'rm x'", []), ("printf '%s' git rebase -x 'rm x'", []), ("grep git -x 'rm x' f", []),
])
def test_only_the_segments_program_word_is_a_git_call_whose_code_is_read(command, texts):
    """Amendment 1 F1: `git_bodies` reads the git call a segment runs, its program word past the prefix (`command_parts`);
    a `git` another program takes as an argument is data."""
    from _shell_lex import git_bodies, lex
    assert [body.text for body in git_bodies(lex(command)[0])] == texts, command
