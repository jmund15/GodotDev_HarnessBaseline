"""A git alias runs as the subcommand it expands to, so every git check reads the call as git runs it."""
import pytest

import _git_commit
import sidecar_workdir_guard
from _shell_walk import _UNPROVABLE
from case import bash
from conftest import git, seed_repo, write

ALIASES = {"ci": "commit", "rh": "reset --hard HEAD~1", "co": "checkout", "st": "status -s", "ci2": "ci",
           "sh": "!echo shell", "loop1": "loop2", "loop2": "loop1",
           "reset": "!true"}


@pytest.fixture
def repo(tmp_path):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    for name, value in ALIASES.items():
        git(repo, "config", "alias." + name, value)
    write(repo, "new.txt", "n\n")
    return repo


@pytest.mark.parametrize("command", [
    "git add new.txt && git ci -q -m x",                       # an alias of a commit is a commit
    "git add new.txt && git ci2 -q -m x",                      # an alias of an alias
    "git add new.txt && git -c alias.zz=commit zz -q -m x",    # an alias given on the command line
    "git rh",                                                  # an alias of a discard
    "git reset --hard HEAD~1",                                 # a builtin's name is no alias, whatever is configured
])
def test_an_alias_is_judged_as_what_it_runs(repo, command):
    assert bash(command, repo, session_id="s1").denied


@pytest.mark.parametrize("alias", ["sh", "loop1"])  # a shell command, a chain git cannot resolve
def test_an_alias_the_guard_cannot_read_counts_as_a_write_before_a_commit(repo, alias):
    assert bash("git %s && git commit -q -m x" % alias, repo, session_id="s1").denied


def test_an_alias_of_a_read_is_no_write_before_a_commit(repo):
    assert not bash("git st && git commit -q -m x", repo, session_id="s1").denied


@pytest.mark.parametrize("command, sub", [
    ("xargs git rh", _UNPROVABLE),         # a wrapper owns the repository, so the alias cannot be read: unprovable
    ("env git st", _UNPROVABLE),           # an alias of a read is as unprovable as an alias of a loss
    ("sudo git ci -m x", _UNPROVABLE),
    ("xargs git reset --hard", "reset"),   # a builtin's name is never an alias, whatever the repository holds
    ("env git status", "status"),
])
def test_a_wrapped_call_reads_a_builtin_as_written_and_any_other_name_as_unprovable(repo, command, sub):
    assert [call.sub for call in _git_commit.git_invocations(command, str(repo))] == [sub]


def test_a_wrapped_alias_is_judged_as_an_unread_subcommand_is(repo):
    assert bash("xargs git rh", repo, session_id="s1").kind == bash("xargs git $SUB", repo, session_id="s1").kind


@pytest.fixture
def jail(repo, tmp_path):
    """(command -> the guard's verdict) for a job in its own workdir with `repo` as the main checkout."""
    work = tmp_path / "work"
    work.mkdir()
    return lambda command: sidecar_workdir_guard.bash_violation(
        command, str(work), sidecar_workdir_guard.parts(str(work)), sidecar_workdir_guard.parts(str(repo)), ())


@pytest.mark.parametrize("call", [
    "rh",                                     # an alias of a discard
    "co -- a.txt",
    "ci2 -m x",                               # an alias of an alias of a commit
    "-c alias.zz=checkout zz -- a.txt",       # an alias given on the command line
    "reset --hard",                           # the spelled-out form
])
def test_a_git_write_into_the_main_checkout_is_denied_by_what_it_runs(repo, jail, call):
    assert jail("git -C %s %s" % (repo.as_posix(), call)) is not None


@pytest.mark.parametrize("call", ["st", "status -s"])  # an alias of a read, a read
def test_a_git_read_of_the_main_checkout_is_allowed(repo, jail, call):
    assert jail("git -C %s %s" % (repo.as_posix(), call)) is None


@pytest.mark.parametrize("call", ["sh", "loop1"])  # a shell command, a chain git cannot resolve
def test_an_alias_the_guard_cannot_read_is_a_write_of_the_main_checkout_as_before_a_commit_it_is(repo, jail, call):
    """The same-call rule reads an alias it cannot read as a write (`test_an_alias_the_guard_cannot_read_counts_as_a_write
    _before_a_commit`), so the guard reads it so wherever the call runs (F3)."""
    assert jail("git -C %s %s" % (repo.as_posix(), call)) is not None
