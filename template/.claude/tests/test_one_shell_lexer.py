"""One shell lexer: no hook reads shell text with its own splitter (`hooks/_shell_lex.py` owns it).

An `ast` scan of `hooks/*.py` fails on `shlex.split`, and, in a module that reads a tool call's command, on `re.split`
whose pattern names a shell operator and on `str.split` of a literal `&&`, `|` or `;`. `shlex.quote` and `shlex.join`
build text and stay allowed.
"""
import ast
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))

from _shell_lex import lex, walk  # noqa: E402
OWNER = "_shell_lex.py"
# hook name -> why it still parses shell text itself; empty when every hook reads through the lexer. The loss floor
# (dangerous_shell_guard, kill_guard, _git_commit, _delete_rule, _own_worktree, _shell_writes, _command_text) reads
# only through it; these v1 chain members and helpers were not migrated by the floor port (b2), each named with why.
ALLOWED: dict[str, str] = {
    "approving_gates": "shlex-splits a gate call to approve it; a v1 approver, not a loss check",
    "compound_cd_approver": "shlex-splits each cd-compound segment; v2 migrated it with its check(payload) form "
                            "(2cacd3e), which v1's main() member does not take",
    "foreground_wait_guard": "splits commands into stages and wait conditions with re/shlex; v2 migrated it with "
                             "its check(payload) form (2cacd3e), and b1 merged two callers' contract into v1's",
    "merge_build_check": "splits the configured build command into argv to run it; it judges no tool call",
    "model_ladder_gate": "splits a Bash call at operators to find a dispatch launch (the sidecar dispatch gate)",
    "running_script_edit_guard": "splits process-table rows and their command lines; v2 migrated it (0c57747)",
}
OPERATORS = ("&&", "|", ";")


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _reads_command(tree):
    """True when the module reads a tool call's command: `x["command"]` or `x.get("command")`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _literal(node.slice) == "command":
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                and node.args and _literal(node.args[0]) == "command":
            return True
    return False


def parsers(source):
    """(line, what) of each hand-rolled shell split in `source`. `shlex.split` is shell parsing wherever it runs. A
    split at an operator is shell parsing only in a module that reads a tool call's command; one that never does
    (a markdown table row, a model list) splits some other text."""
    tree = ast.parse(source)
    shell = _reads_command(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        first = _literal(node.args[0]) if node.args else None
        if name == "shlex.split":
            found.append((node.lineno, name))
        elif name == "re.split" and shell and first is not None and any(op in first for op in OPERATORS):
            found.append((node.lineno, f"re.split({first!r})"))
        elif shell and isinstance(node.func, ast.Attribute) and node.func.attr == "split" and first in OPERATORS:
            found.append((node.lineno, f"str.split({first!r})"))
    return found


def test_scan_sees_each_banned_form():
    src = "\n".join(["import shlex, re", "shlex.split(c)", "re.split(r'[;|]', t)", "c.split('&&')", "c.split('|')",
                     "c.split(';')", "shlex.quote(c)", "shlex.join(c)", "c.split()", "c.split(',')",
                     "c = payload['tool_input']['command']"])
    assert [line for line, _ in parsers(src)] == [2, 3, 4, 5, 6]


def test_a_splitter_is_shell_parsing_only_where_a_command_is_read():
    table = "\n".join(["row = [cell for cell in line.strip('|').split('|')]", "re.split(r'[;|]', row)",
                       "parts = text.split(';')"])
    assert parsers(table) == []
    assert [what for _, what in parsers("import shlex\nshlex.split(row)\n" + table)] == ["shlex.split"]
    assert len(parsers(table + "\nc = tool_input.get('command')")) == 3


def test_no_hook_parses_shell_text_outside_the_lexer():
    offenders = {}
    for path in sorted(HOOKS.glob("*.py")):
        if path.name == OWNER or path.stem in ALLOWED:
            continue
        found = parsers(path.read_text(encoding="utf-8"))
        if found:
            offenders[path.name] = found
    assert not offenders, f"read shell text through hooks/_shell_lex.py: {offenders}"


def test_allow_list_names_live_files_that_still_offend():
    # A name whose file this checkout lacks belongs to a layer the consumer did not take (merge_build_check: godot).
    for name in ALLOWED:
        path = HOOKS / (name + ".py")
        assert not path.exists() or parsers(path.read_text(encoding="utf-8")), f"{name} is clean: drop it from ALLOWED"


# bash 5.3 runs `${ cmd; }` and `${| cmd; }` in the current shell. The lexer records each as a Substitution with
# `current` set, and its body is the text between the opener and the closing brace.
CURRENT_BODIES = [
    ("X=${ cd /; }", [(" cd /; ", True)]),
    ("echo ${| rm -rf src; }", [(" rm -rf src; ", True)]),
    ('echo "${ rm -rf src; }"', [(" rm -rf src; ", True)]),
    ("X=${\n cd /; }", [("\n cd /; ", True)]),
    ("cat <<EOF\n${ rm -rf src; }\nEOF", [(" rm -rf src; ", True)]),
    ("echo ${X:-${ rm -rf src; }}", [(" rm -rf src; ", True)]),
    ("echo ${ echo $(rm x); }", [(" echo $(rm x); ", True)]),
    ("echo ${ echo \"}\"; }", [(' echo "}"; ', True)]),
]
# Every other brace stays what it was: a parameter expansion records only the bodies in its words, a brace group is no
# substitution, and `$( )` stays a body that does not run in the current shell.
ORDINARY_BRACES = [
    ("echo ${X}", []), ("echo ${X:-y}", []), ("echo ${#X}", []), ("echo ${!X}", []), ("echo ${X/a/b}", []),
    ("echo ${X@Q}", []), ('echo "${X}"', []), ("echo ${}", []), ("echo ${X:- }", []), ("{ echo hi; }", []),
    ("echo ${X:-$(echo a)}", [("echo a", False)]), ('echo "${X:-$(echo a)}"', [("echo a", False)]),
    ("echo $(echo a)", [("echo a", False)]), ("echo `echo a`", [("echo a", False)]),
    ("cat <<EOF\n${X:-$(echo a)}\nEOF", [("echo a", False)]),
]


@pytest.mark.parametrize("command, head", [("cat < <(find .)", ["cat"]),
                                           ("while read f; do echo $f; done < <(find .)", ["done"])])
def test_a_process_substitution_after_a_redirect_is_its_target(command, head):
    from _shell_lex import parse
    last = lex(command)[-1]
    assert [w.value for w in last.words] == head
    assert [(r.op, r.target and r.target.value) for r in last.redirects] == [("<", "<(find .)")]
    assert [sub.body for sub in last.substitutions] == ["find ."]
    assert parse(command).tree is not None


def _recorded(command):
    return [(sub.body, sub.current) for segment in lex(command) for sub in segment.substitutions]


@pytest.mark.parametrize("command, expected", CURRENT_BODIES + ORDINARY_BRACES)
def test_the_lexer_records_a_current_shell_body_and_no_other_brace(command, expected):
    assert _recorded(command) == expected


# Each character of a word's value carries how the shell quoted it: `u` unquoted (split, globbed, brace- and
# tilde-expanded), `d` inside double quotes (expanded, never split), `s` literal (single quotes, `$'...'`, a backslash).
QUOTING = [
    ("a", "u"), ('"a b"', "ddd"), ("'$X'", "ss"), ("\\$X", "su"), ('"\\$X"', "sd"), ("$'\\n'", "s"),
    ('a"$X"b', "uddu"), ("$X", "uu"), ('"$(pwd)"', "dddddd"), ("${X}", "uuuu"), ("~/'a b'", "uusss"),
    ("$(pwd)/x", "uuuuuuuu"), ('"a\\b"', "ddd"), ("''", ""),
]


@pytest.mark.parametrize("raw, expected", QUOTING)
def test_each_value_character_carries_its_quoting(raw, expected):
    word = lex("echo " + raw)[0].words[1]
    assert (len(word.value), word.quoting) == (len(expected), expected)


def test_a_nested_current_shell_body_is_a_body_of_the_one_around_it():
    texts = [text.strip() for _kind, text, _segments, depth in walk("echo ${ echo ${| cd /; }; }") if depth]
    assert texts == ["echo ${| cd /; };", "cd /;"]


def test_a_repeated_command_is_lexed_once_and_each_reader_gets_its_own_list(monkeypatch):
    """Every hook of one dispatch reads the same command: the lexer reads it once, and a reader that edits the list
    it got edits no other reader's."""
    import _shell_lex
    runs = []
    real = _shell_lex._Lexer.run
    monkeypatch.setattr(_shell_lex._Lexer, "run", lambda self: runs.append(self.s) or real(self))
    command = "git status && echo lexed-once-%d" % id(runs)
    first = lex(command)
    first.append("edited by its reader")
    assert lex(command) == first[:-1]
    assert _shell_lex.parse(command) == _shell_lex.parse(command)
    assert runs == [command, command]  # one lex, one parse
    assert lex(_shell_lex.PowerShellText("@'\na\n'@")) != lex("@'\na\n'@")  # the dialect is part of the key


def test_a_memoized_segment_is_frozen_against_a_readers_edit():
    """The memo hands every reader the same segments, so each list inside one is read-only: a reader that wants to
    edit builds its own, and one reader's edit can never change the next reader's view of the command."""
    import _shell_lex
    segment = lex("git status")[0]
    assert isinstance(segment.words, tuple) and isinstance(segment.redirects, tuple)
    with pytest.raises(AttributeError):
        segment.words.append("edited by its reader")
    assert isinstance(lex("cat <<EOF\nbody\nEOF")[0].heredocs, tuple)
    assert isinstance(_shell_lex.parse("echo ${ echo a; }").segments[0].substitutions, tuple)


def test_the_lexer_memo_is_bounded():
    import _shell_lex
    for index in range(_shell_lex._MEMO_SIZE * 2):
        lex("echo bounded-%d" % index)
    assert len(_shell_lex._MEMO) <= _shell_lex._MEMO_SIZE
