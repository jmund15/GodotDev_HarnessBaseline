"""The loss floor's rule table (`hooks/dangerous_shell_guard.py`): one allow and one deny row per rule, each planted in a
temp repository, read through `verdict` in process; a few rows go through the whole chain (`case.bash`).

Each row: (label, state planted in the project, command, permission mode, expected decision). The decision is "allow"
(no output), "deny" or "ask". A consent rule (a loss only the owner may approve) asks in `auto` and `default`, whatever
the allow rules say, and denies where no check runs (any other mode).
"""
import json
import os
import subprocess

import pytest

import dangerous_shell_guard as floor
import overnight_ask_guard
from _hook_call import run_main
from case import bash
from conftest import git, write


def _dirty(project):
    write(project, "README.md", "edited\n")


def _untracked(project):
    write(project, "notes/new.txt", "mine\n")


def _tracked_dir(project):
    write(project, "src/a.txt", "a\n")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "src")


def _ignored_dir(project):
    write(project, ".claude/scratch/out/run.log", "log\n")


def _branch(project, name="topic", merged=False):
    git(project, "branch", name)
    if not merged:
        git(project, "checkout", "-q", name)
        write(project, "topic.txt", "t\n")
        git(project, "add", "-A")
        git(project, "commit", "-qm", "topic")
        git(project, "checkout", "-q", "-")


def _rebased_branch(project):
    _branch(project)
    git(project, "cherry-pick", "topic")


def _stash(project, preserved=False):
    _dirty(project)
    git(project, "stash", "push", "-q", "-m", "s")
    if preserved:
        git(project, "update-ref", "refs/preserve/s", "stash@{0}")


def _standalone(project, dirty=False, unpushed=False):
    repo = project / "lib"
    os.makedirs(repo)
    git(repo, "init", "-q")
    write(repo, "a.txt", "a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a")
    if not unpushed:
        remote = project.parent / "remote.git"
        git(project.parent, "init", "-q", "--bare", str(remote))
        git(repo, "remote", "add", "origin", str(remote))
        git(repo, "push", "-q", "origin", "HEAD:main")
        git(repo, "fetch", "-q", "origin")
    if dirty:
        write(repo, "a.txt", "changed\n")
    write(project, ".gitignore", ".claude/scratch/\nlib/\n")


def _worktree(project, dirty=False):
    target = project / ".claude" / "scratch" / "wt"
    git(project, "worktree", "add", "-q", "-b", "wt", str(target))
    if dirty:
        write(target, "README.md", "edited in the worktree\n")
    return target


def _source_dir(project):
    write(project, "newdir/a.py", "mine\n")


def _detached(project, preserved=False):
    target = _worktree(project)
    git(target, "checkout", "-q", "--detach")
    write(target, "c.txt", "c\n")
    git(target, "add", "-A")
    git(target, "commit", "-qm", "c")
    if preserved:
        git(target, "update-ref", "refs/preserve/c", "HEAD")


def _temp_repo(project, dirty=False):
    """A repository under the planted `TEMP_ROOTS` root, with a commit no remote holds."""
    repo = project.parent / "guard_temp" / "t"
    os.makedirs(repo)
    git(repo, "init", "-q")
    write(repo, "a.txt", "a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a")
    if dirty:
        write(repo, "a.txt", "changed\n")


ROWS = [
    # push: consent
    ("plain push", None, "git push origin main", None, "allow"),
    ("force push, no check runs", None, "git push -f origin main", None, "deny"),
    ("force-with-lease, auto", None, "git push --force-with-lease origin main", "auto", "ask"),
    ("force push, default", None, "git push -f origin main", "default", "ask"),
    ("force push then --no-verify, auto", None, "git push -f origin main && git commit --no-verify -m x", "auto",
     "deny"),
    ("force push, bypassPermissions", None, "git push -f origin main", "bypassPermissions", "deny"),
    ("delete refspec", None, "git push origin :old", None, "deny"),
    ("plus refspec", None, "git push origin +main", None, "deny"),
    ("push --delete", None, "git push --delete origin old", None, "deny"),
    ("force push, dry run", None, "git push -n -f origin main", "auto", "allow"),
    ("delete push, --dry-run", None, "git push --dry-run --delete origin old", "auto", "allow"),
    ("force push with a push option spelling n", None, "git push -f -on origin main", "auto", "ask"),
    ("push src:dst is not a delete", None, "git push origin HEAD:main", None, "allow"),
    # commit --no-verify: deny
    ("commit", None, "git commit -m 'no verify needed'", None, "allow"),
    ("commit --no-verify", None, "git commit --no-verify -m x", None, "deny"),
    ("commit -n in a bundle", None, "git commit -anm x", None, "deny"),
    ("commit -m value holding n", None, "git commit -mno", None, "allow"),
    # discards in the main checkout: deny while dirty
    ("reset --hard, clean tree", None, "git reset --hard", None, "allow"),
    ("reset --hard, dirty tree", _dirty, "git reset --hard", None, "deny"),
    ("checkout -- dirty file", _dirty, "git checkout -- README.md", None, "deny"),
    ("checkout -- other file", _dirty, "git checkout -- .gitignore", None, "allow"),
    ("checkout ., dirty", _dirty, "git checkout .", None, "deny"),
    ("checkout branch, dirty", _dirty, "git checkout -b new", None, "allow"),
    ("restore, dirty", _dirty, "git restore README.md", None, "deny"),
    ("restore --staged, dirty", _dirty, "git restore --staged README.md", None, "allow"),
    ("switch -f, dirty", _dirty, "git switch -f main", None, "deny"),
    ("stash push, the step a discard's deny names", _dirty, "git stash push -m mine -- README.md", None, "allow"),
    # checkout of a path without `--`
    ("checkout of a dirty file", _dirty, "git checkout README.md", None, "deny"),
    ("checkout HEAD of a dirty file", _dirty, "git checkout HEAD README.md", None, "deny"),
    ("checkout of a dirty folder", lambda p: (_tracked_dir(p), write(p, "src/a.txt", "edited\n")),
     "git checkout src/", None, "deny"),
    ("checkout of a clean file", None, "git checkout README.md", None, "allow"),
    ("checkout of a branch, dirty", _dirty, "git checkout main", None, "allow"),
    ("checkout -b named like a file, dirty", _dirty, "git checkout -b README.md", None, "allow"),
    # worktree remove --force
    ("worktree remove --force, dirty", lambda p: _worktree(p, dirty=True),
     "git worktree remove --force .claude/scratch/wt", None, "deny"),
    ("worktree remove -f, dirty", lambda p: _worktree(p, dirty=True), "git worktree remove -f .claude/scratch/wt",
     None, "deny"),
    ("worktree remove --force, clean", _worktree, "git worktree remove --force .claude/scratch/wt", None, "allow"),
    ("worktree remove, dirty (git refuses itself)", lambda p: _worktree(p, dirty=True),
     "git worktree remove .claude/scratch/wt", None, "allow"),
    ("worktree remove --force, absent", None, "git worktree remove --force nothing_here", None, "allow"),
    ("commit -uno", None, "git commit -uno -m x", None, "allow"),
    ("cd then reset --hard in a dirty subdir repo", _dirty, "cd . && git reset --hard", None, "deny"),
    # a non-literal -C names a repository the words do not hold: only the rules that read no repo state decide
    ("reset --hard under a non-literal -C", _dirty, 'W=.; git -C "$W" reset --hard', None, "allow"),
    ("force push under a non-literal -C", None, "git -C $W push -f origin main", None, "deny"),
    ("--no-verify under a non-literal -C", None, "git -C $W commit --no-verify -m x", None, "deny"),
    # clean -f: consent, only with untracked files
    ("clean -f, nothing untracked", None, "git clean -fd", None, "allow"),
    ("clean -f, untracked, no check runs", _untracked, "git clean -fd", None, "deny"),
    ("clean -f, untracked, auto", _untracked, "git clean -fd", "auto", "ask"),
    ("clean -n, untracked", _untracked, "git clean -nd", None, "allow"),
    # preserve-step denies
    ("branch -D merged", lambda p: _branch(p, merged=True), "git branch -D topic", None, "allow"),
    ("branch -D unmerged", _branch, "git branch -D topic", None, "deny"),
    ("branch -D rebased onto HEAD", _rebased_branch, "git branch -D topic", None, "allow"),
    ("branch -d unmerged (git refuses itself)", _branch, "git branch -d topic", None, "allow"),
    ("stash drop, unpreserved", _stash, "git stash drop", None, "deny"),
    ("stash drop, preserved", lambda p: _stash(p, preserved=True), "git stash drop", None, "allow"),
    ("update-ref -d of a held ref", lambda p: git(p, "update-ref", "refs/preserve/x", "HEAD"),
     "git update-ref -d refs/preserve/x", None, "allow"),
    ("update-ref -d of the only holder", _branch, "git update-ref -d refs/heads/topic", None, "deny"),
    # always consent
    ("stash clear", None, "git stash clear", None, "deny"),
    ("stash clear, auto", None, "git stash clear", "auto", "ask"),
    ("reflog expire", None, "git reflog expire --expire=now --all", None, "deny"),
    ("reflog show", None, "git reflog show", None, "allow"),
    ("gc --prune", None, "git gc --prune=now", None, "deny"),
    ("gc", None, "git gc", None, "allow"),
    ("filter-branch", None, "git filter-branch --tree-filter true HEAD", None, "deny"),
    # rm -r
    ("rm -r of untracked output", _ignored_dir, "rm -rf .claude/scratch/out", None, "allow"),
    ("rm -r of tracked files", _tracked_dir, "rm -rf src", None, "deny"),
    ("rm of a tracked file, not recursive", _tracked_dir, "rm src/a.txt", None, "allow"),
    ("rm -r of an absent target", None, "rm -rf nothing_here", None, "allow"),
    ("rm -r of a non-literal target", _tracked_dir, "rm -rf $DIR", None, "allow"),
    ("rm -r of a clean pushed repository", _standalone, "rm -rf lib", None, "allow"),
    ("rm -r of a dirty repository", lambda p: _standalone(p, dirty=True), "rm -rf lib", None, "deny"),
    ("rm -r of a repository with unpushed commits", lambda p: _standalone(p, unpushed=True), "rm -rf lib", None,
     "deny"),
    ("rm -r of a clean linked worktree", _worktree, "rm -rf .claude/scratch/wt", None, "allow"),
    ("rm -r of a dirty linked worktree", lambda p: _worktree(p, dirty=True), "rm -rf .claude/scratch/wt", None,
     "deny"),
    ("rm -r of the folder holding a dirty worktree", lambda p: _worktree(p, dirty=True), "rm -rf .claude/scratch",
     None, "deny"),
    # unsaved files, `.git`, commits on no branch, temp repositories
    ("rm -r of uncommitted source, no check runs", _source_dir, "rm -rf newdir", None, "deny"),
    ("rm -r of uncommitted source, auto", _source_dir, "rm -rf newdir", "auto", "ask"),
    ("rm -r of .git", None, "rm -rf .git", None, "deny"),
    ("rm -r of a clean pushed repository's .git", _standalone, "rm -rf lib/.git", None, "allow"),
    ("rm -r of a worktree with commits on no branch", _detached, "rm -rf .claude/scratch/wt", None, "deny"),
    ("worktree remove --force with commits on no branch", _detached,
     "git worktree remove --force .claude/scratch/wt", None, "deny"),
    ("rm -r of a detached worktree, preserved", lambda p: _detached(p, preserved=True),
     "rm -rf .claude/scratch/wt", None, "allow"),
    ("rm -r of a temp repository", _temp_repo, "rm -rf ../guard_temp/t", None, "allow"),
    ("rm -r of a dirty temp repository", lambda p: _temp_repo(p, dirty=True), "rm -rf ../guard_temp/t", None,
     "allow"),
    ("rm -r of the project, dirty", _dirty, "rm -rf ../project", None, "deny"),
    ("rm -r of the clean project", None, "rm -rf ../project", None, "deny"),
    ("rm -r of a folder holding the project", None, "rm -rf ..", None, "deny"),
]


def _kind(found):
    return "allow" if found is None else found[0]


@pytest.mark.parametrize("label,setup,command,mode,expected", ROWS, ids=[row[0] for row in ROWS])
def test_rule(plant, label, setup, command, mode, expected):
    if setup:
        setup(plant)
    assert _kind(floor.verdict(command, str(plant), mode=mode)) == expected, label


def test_a_discard_in_a_linked_worktree_passes(plant):
    target = _worktree(plant, dirty=True)
    assert floor.verdict("git reset --hard", str(target)) is None
    assert floor.verdict("git -C %s reset --hard" % target.as_posix(), str(plant)) is None


def _submodule(project):
    """`Sub` as a committed submodule of the project."""
    source = project.parent / "subsrc"
    os.makedirs(source)
    git(source, "init", "-q")
    write(source, "s.txt", "s\n")
    git(source, "add", "-A")
    git(source, "commit", "-qm", "s")
    git(project, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", source.as_posix(), "Sub")
    git(project, "commit", "-qm", "sub")


def test_a_submodule_of_a_linked_worktree_passes_and_one_of_the_main_checkout_does_not(plant):
    _submodule(plant)
    target = _worktree(plant)
    git(target, "-c", "protocol.file.allow=always", "submodule", "--quiet", "update", "--init")
    write(target, "Sub/s.txt", "edited\n")
    write(plant, "Sub/s.txt", "edited\n")
    assert floor.verdict("cd Sub && git checkout -- s.txt", str(target)) is None
    assert floor.verdict("git -C Sub restore s.txt", str(target)) is None
    assert _kind(floor.verdict("git -C Sub restore s.txt", str(plant))) == "deny"


def test_git_dash_c_places_the_call(plant):
    target = _worktree(plant)
    _dirty(plant)
    assert _kind(floor.verdict("git -C %s reset --hard" % plant.as_posix(), str(target))) == "deny"


def test_a_discard_in_a_temp_clone_passes(plant, monkeypatch):
    _dirty(plant)
    monkeypatch.setattr(floor, "TEMP_ROOTS", (str(plant.parent),))
    assert floor.verdict("git reset --hard", str(plant)) is None


def test_powershell_remove_item_recurse_of_tracked_files_denies(plant):
    _tracked_dir(plant)
    assert _kind(floor.verdict("Remove-Item -Recurse -Force src", str(plant), kind="pwsh")) == "deny"
    assert floor.verdict("Remove-Item src/a.txt", str(plant), kind="pwsh") is None


def test_the_chain_denies_a_loss_and_allows_a_read(plant):
    _dirty(plant)
    assert bash("git reset --hard", plant).kind == "deny"
    assert bash("git status --short", plant).kind == "allow"


@pytest.mark.parametrize("armed,expected", [(False, "ask"), (True, "deny")], ids=["owner there", "owner away"])
def test_an_armed_overnight_run_parks_the_prompt(monkeypatch, armed, expected):
    """Stubs the armed marker: `overnight_ask_guard.armed` reads a live session's state."""
    monkeypatch.setattr(overnight_ask_guard, "armed", lambda sid=None, root=None: armed)
    payload = {"tool_name": "Bash", "tool_input": {"command": "git stash clear"}, "permission_mode": "auto",
               "session_id": "00000000-0000-4000-8000-000000000001"}
    done = run_main(floor, payload=json.dumps(payload))
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == expected, done.stdout


def test_the_entry_runs_from_its_registered_command(plant):
    _dirty(plant)
    entry = floor.__file__.replace("dangerous_shell_guard.py", "pre_bash.py")
    payload = {"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}, "cwd": str(plant),
               "hook_event_name": "PreToolUse"}
    done = subprocess.run(["python3", entry], input=json.dumps(payload), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
