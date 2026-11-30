"""Parity with main: each check this batch removed or replaced in `.claude/hooks` (`git diff origin/main...HEAD --
.claude/hooks`) keeps denying the shapes main denied, spelled as main read them. A shape plan §7 lists as a
deliberate change is not here (VC6, VC8, VC39 and §4.6's `~` reading are the rows main's own floor proofs still
deny). The hook-waiver text gate's rows are `test_floor_commit_index.py`'s
`test_the_hook_waiver_holds_only_while_the_config_git_reads_is_unchanged` (round 3 F3).
"""
import tempfile
from pathlib import Path

import pytest

import _shell_writes
from case import bash
from conftest import seed_repo, write


def _work():
    """`<tmp_path>/guard_temp/work`: every caller takes `plant`, which points `tempfile` at the case's own guard temp
    dir, the temp dir whose deletes the floor allows. Call it only from a case that takes `plant`."""
    work = Path(tempfile.gettempdir()) / "work"
    (work / "src").mkdir(parents=True, exist_ok=True)
    return work.as_posix()


# --- dangerous_shell_guard: removed and replaced delete checks -------------------------------------------------------
DELETE_DENY = [
    # `_deletes` over `walk` and `_find_roots` -> the resolved discovery (`_views`, `_delete_row`)
    "find /usr/peer -delete", "find -L /usr/peer -name x -delete", "bash -c 'rm -rf /usr/peer'",
    "X=$(rm -rf /usr/peer)",
    # `_UNSAFE_PATH_CHARS`, `_GLOB_CHARS` head/tail and the `~`/`%` rule in `_delete_targets` -> `literal_word`
    "rm -rf %USERPROFILE%/peer", "rm -rf /usr/pe*", "rm -rf /usr/*/peer", "rm -rf /usr/{a,b}",
    # `seg.substitutions` skip in `_delete_targets`: a substitution other than `$(pwd)` reads as no word
    'rm -rf "$(echo /usr/peer)"',
    # `expand_literal` in `rewrite_absent_forced_deletes`: an unread target is never rewritten
    "rm -rf $NOPE/peer",
    # `expand_literal` in `_mkdir_targets`: an unread mkdir operand names no session-made directory
    'mkdir "$NOPE" && rm -rf "$NOPE"',
]


@pytest.mark.parametrize("command", DELETE_DENY)
def test_a_delete_main_denied_still_denies(plant, command):
    assert bash(command, _work()).denied


# --- _shell_walk: removed text checks, read now by the walk's own transfers ------------------------------------------
WALK_DENY = [
    "PATH+=:/x; cd {w}; rm -rf src",           # `_sets_name`'s `NAME+=` regex -> `meaning.path_written`
    ": ${{PATH:=/x}}; cd {w}; rm -rf src",     # its `${NAME:=` arm
    "unset D; : ${{D:=/usr/peer}}; rm -rf \"$D\"",  # `_DEFAULT_ASSIGN`
    "cd {w}/*; rm -rf src",                      # `_GLOB_CHARS` in a `cd` operand
    "cd $NOPE; rm -rf src",                      # `_NON_LITERAL`
    "CDPATH=/usr; cd peer && rm -rf src",        # the CDPATH regex -> in-order CDPATH
    "D=/usr/peer; rm -rf $D",                    # `_EXPANSION` -> the shared expansion core
    "D=/usr; rm -rf ${{D}}/peer",
]


@pytest.mark.parametrize("command", WALK_DENY)
def test_a_walk_shape_main_denied_still_denies(plant, command):
    assert bash(command.format(w=_work()), plant).denied


def test_the_walk_rows_reach_the_delete_they_guard(plant):
    """The control: with no earlier shape the same delete in the temp tree allows, so each row above is decided by
    the reading main gated, not by the delete itself."""
    assert bash("cd %s; rm -rf src" % _work(), plant).kind == "allow"


# --- git checks: the `_names_git` prefilter, `git_invocation`'s prefix, `scope_verdict` and `_init_target` -----------
@pytest.mark.parametrize("writer", ["GIT add new.txt", "g\\it add new.txt", 'g"i"t add new.txt', "git.exe add new.txt"])
def test_a_git_spelling_main_ran_git_for_still_counts(tmp_path, writer):
    """`_names_git` and `git_invocation` read any case, `.exe`, quotes and escapes as git: each spelling is an index
    writer before an unhooked commit, as on main."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "new.txt", "n\n")
    assert bash(writer + " && git commit -q -m x", repo, session_id="s1").denied


@pytest.mark.parametrize("command", [
    "GIT_INDEX_FILE=$NOPE git commit -q -m x",                   # `git_invocation`'s prefix-assignment regex
    "for r in a b; do git merge $r; done",                       # `scope_verdict`'s `$`-in-word test
    "for r in a b; do git cherry-pick $r; done",
    'git init -q "$NOPE" && cd "$NOPE" && git add . && git commit -q -m x',  # `_init_target`'s `expand`
])
def test_a_git_shape_main_denied_still_denies(tmp_path, command):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    assert bash(command, repo, session_id="s1").denied


# --- _shell_writes: `_copy_writes` and `_segment_writes` -> `program_writes` -----------------------------------------
@pytest.mark.parametrize("command,path", [
    ("cp a .claude/rules/x.md", ".claude/rules/x.md"),
    ("cp -t .claude/rules a.md", ".claude/rules/a.md"),
    ("cp --target-directory=.claude/rules a.md", ".claude/rules/a.md"),
    ("mv a .claude/rules/", ".claude/rules/a"),
    ("install -m 644 a .claude/rules/x.md", ".claude/rules/x.md"),
    ("tee .claude/rules/x.md", ".claude/rules/x.md"),
    ("sed -i s/a/b/ .claude/rules/x.md", ".claude/rules/x.md"),
    ("perl -pi -e s/a/b/ .claude/rules/x.md", ".claude/rules/x.md"),
    ("dd if=a of=.claude/rules/x.md", ".claude/rules/x.md"),
    ("python3 -c \"open('.claude/rules/x.md', 'w')\"", ".claude/rules/x.md"),
    ("python3 - <<'EOF'\nopen('.claude/rules/x.md', 'w')\nEOF\n", ".claude/rules/x.md"),  # the `<<` text predicate
])
def test_a_write_main_read_is_still_read(command, path):
    assert path in [row.path for row in _shell_writes.written_targets(command)]
