"""A delete deny over a git repository names a next step that works on its target (`_delete_rule.clone_reasons`,
`unsaved_repositories`): each case takes the deny, runs the commands it names (each one through the floor first, then in
Git Bash), and the same delete then passes. A leftover checkout whose files git holds needs no step.
"""
import re
import subprocess
import time
from pathlib import Path

from _sidecar_launch import bash_exe
from conftest import git, write
from test_floor_retire import (at, commit_file, project_tree, rm, seeded, world)  # noqa: F401 (fixtures)


def denied(command, project):
    got = rm(command, project)
    assert got.denied, (command, got.kind)
    return got.reason


def commands(reason):
    """The commands a deny names, in its order: each backticked text that opens with a program the step runs."""
    return list(dict.fromkeys(re.findall(r"`((?:git|tar) [^`]*)`", reason)))


def follow(reason, project):
    """Run every command `reason` names, as the agent would: the floor allows each, and each succeeds."""
    named = commands(reason)
    assert named, reason
    for command in named:
        verdict = rm(command, project)
        assert not verdict.denied, (command, verdict.reason)
        done = subprocess.run([bash_exe(), "-c", command], cwd=str(project.root), capture_output=True, text=True)
        assert done.returncode == 0, (command, done.stderr)


def removable(command, project):
    got = rm(command, project)
    assert got.kind == "allow", got.reason


def lonely(folder, name="probe"):
    """A repository with no remote, one commit and one untracked file. Its commit is its own: the folder is in the
    text, so no bundle saved for another row's checkout of this name holds it."""
    repo = seeded(folder, name, {"p.txt": "committed here only: %s/%s\n" % (Path(folder).name, name)})
    write(repo, "notes.txt", "untracked: %s\n" % name)
    return repo


def test_a_clone_with_no_remote_names_the_step_that_saves_it(at):
    lonely(at.scratch / "one")
    command = "rm -rf .claude/scratch/one/probe"
    reason = denied(command, at)
    assert "no remote" in reason
    follow(reason, at)
    removable(command, at)


def test_a_folder_of_repositories_names_each_ones_step_and_then_goes(at):
    names = ["plant_a", "plant_b", "plant_c"]
    for name in names:
        lonely(at.scratch / "plants", name)
    command = "rm -rf .claude/scratch/plants"
    reason = denied(command, at)
    assert all(name in reason for name in names), reason
    follow(reason, at)
    removable(command, at)


def test_a_folder_holding_only_a_clean_pushed_clone_needs_no_step(at):
    folder = at.scratch / "pushed"
    folder.mkdir()
    git(folder, "clone", "-q", str(at.base / "proj_remote.git"), "copy")
    write(folder, "log.txt", "job output\n")
    removable("rm -rf .claude/scratch/pushed", at)


def test_a_saved_copy_inside_the_delete_saves_nothing(at, monkeypatch):
    # A commit's id carries its second, so two checkouts of one name made in one second hold one commit: a fast
    # machine makes that the rule. The decoy is another checkout's bundle, saved outside the delete.
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000.0)
    decoy = lonely(at.scratch / "elsewhere")
    git(decoy, "bundle", "create", "-q", str(at.scratch / "probe.elsewhere.bundle"), "--all")
    repo = lonely(at.scratch / "inside")
    (at.scratch / "inside" / "copies").mkdir()
    git(repo, "bundle", "create", "-q", str(at.scratch / "inside" / "copies" / "probe.bundle"), "--all")
    write(repo, "notes.txt", "")
    (repo / "notes.txt").unlink()
    denied("rm -rf .claude/scratch/inside", at)


def test_every_stash_is_saved_not_only_the_newest(at):
    repo = seeded(at.scratch / "stashed", "probe", {"p.txt": "p\n"})
    for text in ("first stash\n", "second stash\n"):
        write(repo, "p.txt", text)
        git(repo, "stash", "push", "-q")
    command = "rm -rf .claude/scratch/stashed/probe"
    reason = denied(command, at)
    git(repo, "bundle", "create", "-q", str(at.scratch / "probe.newest.bundle"), "--all")
    denied(command, at)  # a bundle of the refs alone drops the older stash
    (at.scratch / "probe.newest.bundle").unlink()
    follow(reason, at)
    removable(command, at)


def test_a_repository_with_no_commit_names_a_step_without_a_bundle(at):
    repo = at.scratch / "unborn" / "probe"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    write(repo, "draft.txt", "never committed\n")
    command = "rm -rf .claude/scratch/unborn/probe"
    reason = denied(command, at)
    assert "bundle" not in reason
    follow(reason, at)
    removable(command, at)


def test_a_clone_with_a_worktree_outside_the_delete_names_its_removal_first(at):
    repo = seeded(at.scratch / "main_of", "probe", {"p.txt": "p\n"})
    git(repo, "worktree", "add", "-q", "-b", "side", str(at.scratch / "side_of" / "wt"))
    command = "rm -rf .claude/scratch/main_of/probe"
    reason = denied(command, at)
    follow(reason, at)
    removable(command, at)


def linked(project, name):
    repo = seeded(project.base, "src_" + name, {"n.txt": "n\n"})
    nested = project.scratch / name / "wt"
    git(repo, "worktree", "add", "-q", "--detach", str(nested))
    return repo, nested


def test_a_clean_linked_worktree_names_its_removal(at):
    _repo, _nested = linked(at, "linked_clean")
    for command in ("rm -rf .claude/scratch/linked_clean/wt", "rm -rf .claude/scratch/linked_clean"):
        assert "worktree remove" in denied(command, at)
    follow(denied("rm -rf .claude/scratch/linked_clean", at), at)
    removable("rm -rf .claude/scratch/linked_clean", at)


def test_a_detached_linked_worktree_with_its_own_commit_keeps_it_on_a_branch(at):
    repo, nested = linked(at, "linked_detached")
    commit_file(nested, "only.txt", "only in the nested worktree\n")
    head = git(nested, "rev-parse", "HEAD").strip()
    reason = denied("rm -rf .claude/scratch/linked_detached", at)
    follow(reason, at)
    removable("rm -rf .claude/scratch/linked_detached", at)
    assert head in git(repo, "for-each-ref", "--format=%(objectname)")


def test_an_orphan_in_scratch_whose_files_git_holds_is_removable(at):
    path = at.orphan("held", where=at.scratch / "probes")
    for command in ("rm -rf .claude/scratch/probes/held", "rm -rf .claude/scratch/probes"):
        removable(command, at)
    assert at.retired(path)[0]


def test_an_orphan_in_scratch_with_work_git_lacks_names_the_file_not_a_push(at):
    at.orphan("lost", where=at.scratch / "drafts", edit=lambda p: write(p, "draft.md", "only in this folder\n"))
    for command in ("rm -rf .claude/scratch/drafts/lost", "rm -rf .claude/scratch/drafts"):
        reason = denied(command, at)
        assert "draft.md" in reason and "push its commits" not in reason, reason
    (at.scratch / "drafts" / "lost" / "draft.md").unlink()
    removable("rm -rf .claude/scratch/drafts", at)


def test_an_orphan_whose_tracked_file_gitignores_needs_no_step(at):
    """A tracked file that matches an ignore rule (as `.claude/plans/archive` does in this project) is listed as
    ignored once the orphan's index is gone; its content is in the store, so the folder needs no step."""
    write(at.root, "dist-preview/kept.txt", "tracked before the ignore rule\n")
    git(at.root, "add", "-f", "dist-preview/kept.txt")
    git(at.root, "commit", "-qm", "tracked ignored file")
    at.orphan("kept", where=at.scratch / "kept_probe")
    removable("rm -rf .claude/scratch/kept_probe", at)


def test_an_orphan_with_an_ignored_untracked_file_names_the_file(at):
    at.orphan("draft", where=at.scratch / "draft_probe",
              edit=lambda p: write(p, "dist-preview/draft.txt", "never committed\n"))
    reason = denied("rm -rf .claude/scratch/draft_probe", at)
    assert "dist-preview/draft.txt" in reason and "push its commits" not in reason, reason


def test_the_cli_judges_against_the_project_from_a_subdirectory(at, monkeypatch):
    import os
    import shutil
    import sys
    from pathlib import Path

    import _delete_rule
    at.orphan("cli_held", where=at.scratch / "cli")
    hooks = at.root / ".claude" / "hooks"
    shutil.copytree(Path(_delete_rule.__file__).parent, hooks, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    write(at.root, ".claude/CLAUDE.md", "planted harness root\n")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    got = subprocess.run([sys.executable, str(hooks / "_delete_rule.py"), "scratch/cli/cli_held"],
                         cwd=str(at.root / ".claude"), env=env, capture_output=True, text=True)
    assert got.returncode == 0, got.stdout + got.stderr
    shutil.rmtree(hooks)
    (at.root / ".claude" / "CLAUDE.md").unlink()
