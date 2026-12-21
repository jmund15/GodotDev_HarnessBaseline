"""Ownership of a live worktree, proven from the transcript (`_own_worktree.session_created_worktree`): the
discards and `reset --hard` a session may make in a worktree it created, and the recursive deletes of a worktree,
where ownership lets a worktree's ignored files and stored edits go. Rows of
`test_git_guardrails_checkout_own_worktree.py` (its copy in the second consumer is a subset) and of
`test_pattern_enforcer_own_worktree.py`, the delete half of the same ownership proof
(it imports `dangerous_shell_guard` as `pe`; its cases are floor cases).

`ROW` below is that live transcript row, captured from a session that ran `git worktree add`, inline.
"""
import json
import os
import shlex
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from case import bash, derived, same_state
from conftest import (LIVE_BACKGROUND_NOTICE, LIVE_LANE_CHAIN, LIVE_LANE_CREATED, LIVE_LANE_HEREDOC,
                      LIVE_TASK_NOTIFICATION, fill, write)

ROW = {"type": "assistant", "message": {"role": "assistant", "content": [{
    "type": "tool_use", "id": "toolu_01CsZ5wFhVRWCR8EetcJb7H3", "name": "Bash",
    "input": {"command": "cd \"C:/work/project\" && git status --short -- .claude/scripts/harness_tests.py "
                         ".claude/adaptation.json .claude/rules/harness_tooling.md .claude/hooks/foreground_wait_guard.py "
                         ".claude/tests/test_harness_tests_*.py .claude/tests/test_harness_close_cadence.py; git worktree "
                         "add -q -b scratch/cut-runner .claude/worktrees/cut-runner HEAD && git -C "
                         ".claude/worktrees/cut-runner log --oneline -1",
              "description": "Check runner files are clean and create the runner job's worktree"},
    "caller": {"type": "direct"}}]}}
ADD = "git worktree add .claude/worktrees/mine HEAD"
# The ownership probe: `reset --hard` of the clean worktree passes only when this session created it.
PROBE = "git -C .claude/worktrees/mine reset --hard"


def g(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          capture_output=True, text=True, check=True).stdout


class Own:
    """The `OwnWorktree` fixture: a repo with a pushed `main` and `.claude/worktrees/mine` added inside the
    [started, finished] window the transcript rows carry."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.root = tmp / "repo"
        self.root.mkdir()
        g(self.root, "init", "-q", "-b", "main")
        (self.root / ".gitignore").write_text(".claude/scratch/\nnotes/\n", encoding="utf-8")
        g(self.root, "add", ".gitignore")
        g(self.root, "commit", "-qm", "init")
        g(self.root, "remote", "add", "origin", str(tmp / "origin.git"))
        g(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        g(self.root, "config", "branch.main.remote", "origin")
        g(self.root, "config", "branch.main.merge", "refs/heads/main")
        self.started = (datetime.now(timezone.utc) - timedelta(milliseconds=100)).isoformat()
        g(self.root, "worktree", "add", "-q", "-b", "scratch/mine", ".claude/worktrees/mine", "HEAD")
        self.finished = datetime.now(timezone.utc).isoformat()
        write(self.root, ".claude/worktrees/mine/notes/evidence.txt", "a job's own scratch\n")
        self.wt = self.root / ".claude/worktrees/mine"

    def copy_to(self, tmp):
        """This fixture copied under `tmp`, `.git` included, with the worktree's two link files repointed and the
        worktree `.git` file's mtime kept (the ownership check compares it with the transcript window)."""
        import copy
        import shutil
        other = copy.copy(self)
        other.tmp, other.root = tmp, tmp / "repo"
        shutil.copytree(self.root, other.root, symlinks=True)
        other.wt = other.root / ".claude/worktrees/mine"
        link, admin = other.wt / ".git", other.root / ".git/worktrees/mine/gitdir"
        stamp = (self.wt / ".git").stat()
        for path, text in ((link, "gitdir: %s\n" % (other.root / ".git/worktrees/mine").as_posix()),
                           (admin, "%s\n" % link.as_posix())):
            with open(path, "r+", encoding="utf-8", newline="\n") as fh:  # git hides `.git`; "w" cannot open it
                fh.write(text)
                fh.truncate()
        os.utime(link, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return other

    def created_row(self, command=None):
        row = json.loads(json.dumps(ROW))
        row["cwd"] = str(self.root)
        row["timestamp"] = self.started
        block = row["message"]["content"][0]
        block["input"]["command"] = command if command is not None else block["input"]["command"].replace(
            "cut-runner", "mine").replace("C:/work/project", self.root.as_posix())
        return row

    def result_row(self, output="c85bc63ba fix(overnight): the no-regret audit call carries the drive's task and plan flags",
                   is_error=False):
        return {"type": "user", "timestamp": self.finished, "cwd": str(self.root),
                "message": {"role": "user", "content": [{"type": "tool_result",
                            "tool_use_id": ROW["message"]["content"][0]["id"], "is_error": is_error,
                            "content": output}]},
                "toolUseResult": "Error: " + output if is_error else {"stdout": "", "stderr": "", "interrupted": False}}

    def rows(self):
        return [self.created_row(), self.result_row()]

    def transcript(self, rows):
        path = self.tmp / "transcript.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def run(self, command, rows=None, cwd=None):
        rows = self.rows() if rows is None else rows
        return bash(command, cwd or self.root, session_id="own-discard", transcript_path=self.transcript(rows))

    def code(self, command, rows=None, cwd=None):
        return 2 if self.run(command, rows, cwd).denied else 0

    def dirty(self, root):
        (root / ".gitignore").write_text("dirty edit\n", encoding="utf-8")

    def blocked(self, rows, command=PROBE):
        """True when `command` (by default the ownership probe) is denied under the transcript `rows`."""
        return self.run(command, rows).denied


@pytest.fixture(scope="session")
def _own_template(tmp_path_factory):
    saved = {k: os.environ.pop(k) for k in [k for k in os.environ if k.startswith("GIT_")]}
    try:
        return Own(tmp_path_factory.mktemp("own_template"))
    finally:
        os.environ.update(saved)


@pytest.fixture
def own(tmp_path, monkeypatch, _own_template):
    """The fixture, built once and copied per case (`.git` included), so no state crosses cases."""
    elsewhere = tmp_path.parent / ("elsewhere_" + tmp_path.name)
    elsewhere.mkdir(exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    for k in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(k)
    fixture = _own_template.copy_to(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(fixture.root))
    return fixture


# --- discards in the owned worktree (test_git_guardrails_checkout_own_worktree.py) -----------------------------
def test_clean_owned_worktree_checkout_allows(own):
    own.dirty(own.wt)
    with same_state():
        for verb in ("checkout --", "restore"):
            assert own.code('git -C "%s" %s .gitignore' % (own.wt.as_posix(), verb)) == 0


def test_bare_checkout_from_inside_own_worktree_allows(own):
    own.dirty(own.wt)
    with same_state():
        for command in ("git checkout -- .gitignore", "git checkout HEAD -- .gitignore", "git restore .gitignore"):
            assert own.code(command, cwd=own.wt) == 0, command
        assert own.code('cd "%s" && git checkout -- .gitignore && git status --short' % own.wt.as_posix()) == 0
    own.dirty(own.root)
    assert own.code("git checkout HEAD -- .gitignore") == 2


def test_subdirectory_and_preceding_cd_allow(own):
    (own.wt / "nested").mkdir()
    own.dirty(own.wt)
    assert own.code('cd "%s/nested"; git restore ../.gitignore' % own.wt.as_posix()) == 0


def test_once_assigned_literal_is_checked_at_its_real_path(own):
    command = 'P=.gitignore; git restore "$P"'
    assert own.code(command) == 0
    own.dirty(own.root)
    assert own.code(command) == 2


def test_a_use_before_its_assignment_borrows_no_later_worktree(own):
    """`git -C "$W"` runs with the inherited `W`; the assignment after it names a worktree this call never reaches."""
    own.dirty(own.wt)
    target = own.wt.as_posix()
    with same_state():
        assert own.code('W="%s"; git -C "$W" restore .gitignore' % target) == 0
        for use, tail in (('"$W"', '; W="%s"'), ('"${W}"', '; W="%s"'), ('"$W"', '; export W="%s"')):
            assert own.code('git -C %s restore .gitignore%s' % (use, tail % target)) == 2


def test_repeated_chdir_uses_each_previous_directory(own):
    own.dirty(own.wt)
    own.dirty(own.root)
    peer = own.root.as_posix()
    with same_state():
        assert own.code('git -C "%s" -C . restore .gitignore' % peer, cwd=own.wt) == 2
        assert own.code('git -C "%s" -C .claude/worktrees/mine restore .gitignore' % peer, cwd=own.wt) == 0
        assert own.code('P="%s"; git -C "$P" -C "$PWD" restore .gitignore' % peer, cwd=own.wt) == 0


def _add_submodule(own, parent):
    src = own.tmp / "subsrc"
    if not src.exists():
        src.mkdir()
        g(src, "init", "-q", "-b", "main")
        (src / "lib.txt").write_text("lib\n", encoding="utf-8")
        g(src, "add", "lib.txt")
        g(src, "commit", "-qm", "init")
    g(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", src.as_posix(), "Sub")
    sub = parent / "Sub"
    (sub / "lib.txt").write_text("dirty edit\n", encoding="utf-8")
    return sub


def test_submodule_owner_resolves(own):
    sub = _add_submodule(own, own.wt)
    with same_state():
        assert own.code('git -C "%s" checkout -- lib.txt' % sub.as_posix()) == 0
        assert own.code("git -C Sub restore lib.txt", cwd=own.wt) == 0


def test_submodule_of_shared_checkout_denies(own):
    sub = _add_submodule(own, own.root)
    assert own.code('git -C "%s" checkout -- lib.txt' % sub.as_posix()) == 2


def test_orphan_worktree_uses_the_explicit_object_store(own):
    from _delete_rule import is_retired_worktree
    shutil.rmtree(own.wt / "notes", ignore_errors=True)
    own.dirty(own.wt)
    shutil.rmtree(own.root / ".git/worktrees/mine")
    lost = []
    assert not is_retired_worktree(".claude/worktrees/mine", str(own.root), str(own.root), lost)
    assert any(".gitignore" in reason for reason in lost)
    g(own.root, "hash-object", "-w", str(own.wt / ".gitignore"))
    assert is_retired_worktree(".claude/worktrees/mine", str(own.root), str(own.root))


def _tuple_loop_rows(own, command=None):
    command = command or (
        'cd "C:/work/App"; for spec in "wt1 feat/alpha" "wt2 feat/beta"; '
        'do set -- $spec; git worktree add .claude/worktrees/$1 -b $2 main 2>&1 | tail -1; '
        'git -C .claude/worktrees/$1 submodule update --init Lib 2>&1 | tail -2; done')
    command = command.replace("C:/work/App", own.root.as_posix()).replace("wt1", "mine").replace("wt2", "mine2")
    result = own.result_row(
        "HEAD is now at cf1ee7e32 merge: fix/alpha — a new batch segment runs in a batch of its own\n"
        "Cloning into 'C:/work/App/.claude/worktrees/wt1/Lib'...\n"
        "Submodule path 'Lib': checked out 'd2b1b7acdcfb98e213fffffe023c2e4bb684598a'\n"
        "HEAD is now at cf1ee7e32 merge: fix/alpha — a new batch segment runs in a batch of its own\n"
        "Cloning into 'C:/work/App/.claude/worktrees/wt2/Lib'...\n"
        "Submodule path 'Lib': checked out 'd2b1b7acdcfb98e213fffffe023c2e4bb684598a'")
    return [own.created_row(command), result]


def test_literal_tuple_loop_creation_allows_discard(own):
    from _own_worktree import _visible_adds, _unrolled_loops
    own.dirty(own.wt)
    rows = _tuple_loop_rows(own)
    with same_state():
        for verb in ("checkout --", "restore"):
            assert own.code("W=.claude/worktrees/mine; git -C $W %s .gitignore" % verb, rows) == 0
        command = rows[0]["message"]["content"][0]["input"]["command"]
        assert set(path for targets, _s, _f in _visible_adds(_unrolled_loops(command) or "", str(own.root))
                   for path in targets) == {own.wt, own.root / ".claude/worktrees/mine2"}
        assert own.code("git branch -D peer", rows) == 2


def test_loop_with_echo_between_adds_counts_every_iteration(own):
    from _own_worktree import _visible_adds, _unrolled_loops
    wt = own.root / ".claude/worktrees"

    def named(command):
        return [path for targets, _s, _f in _visible_adds(command, str(own.root)) for path in targets]

    command = ('cd "%s"; for n in mine mine2; do git worktree add -q -b fx-$n .claude/worktrees/$n HEAD && '
               'echo ok-$n; done; git worktree list' % own.root.as_posix())
    assert set(named(_unrolled_loops(command))) == {wt / "mine", wt / "mine2"}
    # A `;`-joined list runs every add; only a command that can end the shell before one takes it out.
    # `exit 0` ends every run after the first add with success; an `exit 1` would leave the call no success outcome.
    for between, want in (("exit 0", [wt / "mine"]),
                          # `cd ..` moves the add's own directory, but only a `cd` after a command the value walk
                          # models exactly stays certain: the earlier add is not one, so the second is not named.
                          ("cd ..", [wt / "mine"]),
                          ("echo $X", [wt / "mine", wt / "mine2"])):
        command = "git worktree add .claude/worktrees/mine HEAD; %s; git worktree add .claude/worktrees/mine2 HEAD" % between
        assert named(command) == want, between
    # A `cd` after a command the walk models exactly still moves the add's own directory.
    assert named("mkdir -p x; cd ..; git worktree add .claude/worktrees/mine2 HEAD") == [
        own.root.parent / ".claude/worktrees/mine2"]
    command = ("git worktree add .claude/worktrees/mine HEAD && echo ok && "
               "git worktree add .claude/worktrees/mine2 HEAD")
    # Every success path runs the second add, so its own output proves it too; a failing result needs every
    # failure path to run it, which an `&&` chain cannot promise (see the end-to-end rows).
    assert named(command) == [wt / "mine", wt / "mine2"]


def test_an_add_names_the_target_the_one_form_reader_places(own):
    """X4: the add's target is `_git_options.form`'s file, read with git's own options (`git worktree add -h`):
    `--orphan`, `-f` and `--lock` take no value, `--reason` takes one, and an unread word that may split names none."""
    from _own_worktree import _worktree_adds
    wt = own.root / ".claude/worktrees"

    def named(command):
        return [path for add in _worktree_adds(command, str(own.root)) for path in add.targets]

    for flags in ("--orphan -b x", "-f", "--lock --reason r", "--reason=r", '-b "$B"', "-q --track -b x"):
        assert named("git worktree add %s .claude/worktrees/mine" % flags) == [wt / "mine"], flags
    assert named("git worktree add -b $B .claude/worktrees/mine HEAD") == []  # `$B` may be two words


def test_tuple_loop_ambiguous_creation_stays_denied(own):
    own.dirty(own.wt)
    base = _tuple_loop_rows(own)[0]["message"]["content"][0]["input"]["command"]
    target = 'git -C "%s" restore .gitignore' % own.wt.as_posix()
    with same_state():
        for command in (base.replace("set -- $spec", "set -- $OTHER"), base.replace("feat/alpha", "feat/*"),
                        base.replace("set -- $spec;", "set -- $spec; continue;"),
                        base.replace("set -- $spec;", "set -- $spec; shift;"), base.replace("$2 main", "$3 main"),
                        base.replace("for spec", "IFS=/; for spec"), base.replace("done", "done || true"),
                        # An IFS the call writes by any spelling splits the tuple its own way.
                        base.replace("for spec", 'export I""FS=/; for spec'),
                        base.replace("for spec", "IFS+=/; for spec"),
                        base.replace("for spec", "read -r IFS <<< /; for spec")):
            assert own.code(target, _tuple_loop_rows(own, command)) == 2, command
    rows = _tuple_loop_rows(own)
    rows[1]["message"]["content"][0]["content"] = "fatal: add failed"
    assert own.code(target, rows) == 2


def test_shared_checkout_and_unknown_evidence_deny(own):
    own.dirty(own.root)
    with same_state():
        for command in ("git checkout -- .gitignore", "git restore .gitignore", "git checkout -- .",
                        "git restore --source=HEAD -- .gitignore"):
            assert own.code(command) == 2, command


@pytest.mark.parametrize("form", ["abs", "rel", "cd", "cwd"])
def test_reset_hard_of_clean_own_worktree_allows_in_every_form(own, form):
    command, cwd = {"abs": ('git -C "%s" reset --hard HEAD' % own.wt.as_posix(), None),
                    "rel": ("git -C .claude/worktrees/mine reset --hard HEAD", None),
                    "cd": ('cd "%s" && git reset --hard HEAD' % own.wt.as_posix(), None),
                    "cwd": ("git reset --hard HEAD", own.wt)}[form]
    assert own.code(command, cwd=cwd) == 0


def test_reset_hard_of_own_worktree_with_an_edit_denies(own):
    own.dirty(own.wt)
    with same_state():
        assert own.code('git -C "%s" reset --hard HEAD' % own.wt.as_posix()) == 2
        assert own.code("git reset --hard HEAD", cwd=own.wt) == 2


def test_reset_hard_in_shared_checkout_or_a_peer_worktree_denies(own):
    with same_state():
        assert own.code("git reset --hard") == 2
        assert own.code('git -C "%s" reset --hard HEAD' % own.root.as_posix(), cwd=own.wt) == 2
        assert own.code('git -C "%s" reset --hard HEAD' % own.wt.as_posix(), rows=[]) == 2
        row = own.created_row('git worktree add "%s/other/mine" HEAD' % own.tmp.as_posix())
        assert own.code('git -C "%s" reset --hard HEAD' % own.wt.as_posix(), [row, own.result_row()]) == 2


def test_same_basename_peer_and_peer_recreation_deny(own):
    own.dirty(own.wt)
    row = own.created_row('git worktree add "%s/other/mine" HEAD' % own.tmp.as_posix())
    assert own.code('git -C "%s" restore .gitignore' % own.wt.as_posix(), [row, own.result_row()]) == 2
    rows = own.rows()
    g(own.root, "worktree", "remove", "--force", ".claude/worktrees/mine")
    g(own.root, "worktree", "add", "-q", "-b", "peer", ".claude/worktrees/mine", "HEAD")
    own.dirty(own.wt)
    assert own.code('git -C "%s" checkout -- .gitignore' % own.wt.as_posix(), rows) == 2


def test_missing_failed_or_timestamp_free_creation_denies(own):
    own.dirty(own.wt)
    failed = own.result_row()
    failed["message"]["content"][0]["is_error"] = True
    no_time = own.created_row()
    no_time.pop("timestamp")
    with same_state():
        for rows in ([], [own.created_row()], [own.created_row(), failed], [no_time, own.result_row()]):
            assert own.code('git -C "%s" restore .gitignore' % own.wt.as_posix(), rows) == 2


SKIPPED_ADDS = ["false && {add}; sleep 2", "true || {add}", "if false; then {add}; fi; true",
                'false && W=.claude/worktrees/mine; git worktree add "$W" HEAD']


@pytest.mark.parametrize("shape", SKIPPED_ADDS)
def test_skipped_or_masked_add_cannot_claim_creation(own, shape):
    row = own.created_row(shape.format(add=ADD))
    own.dirty(own.wt)
    with same_state():
        assert own.code('git -C "%s" restore .gitignore' % own.wt.as_posix(), [row, own.result_row()]) == 2
        assert own.blocked([row, own.result_row()])


def test_all_must_deny_riders(own):
    own.dirty(own.wt)
    own.dirty(own.root)
    allow = 'git -C "%s" restore .gitignore' % own.wt.as_posix()
    peer = 'git -C "%s" restore .gitignore' % own.root.as_posix()
    with same_state():
        for rider in ('echo "$(%s)"' % peer, 'echo "`%s`"' % peer, "sudo " + peer, "env " + peer,
                      "printf .gitignore | xargs " + peer,
                      'W="%s"; W="%s"; git -C "$W" restore .gitignore' % (own.wt.as_posix(), own.root.as_posix()),
                      'P=other; P=.gitignore; git restore "$P"'):
            assert own.code(allow + "; " + rider) == 2, rider


def test_unresolved_mutations_cannot_lend_ownership_to_aliases(own, monkeypatch):
    own.dirty(own.wt)
    own.dirty(own.root)
    monkeypatch.setenv("PEER", own.root.as_posix())
    with same_state():
        for mutation in ("A=$PEER", "A+=$PEER", "unset A", "read A"):
            command = 'A="%s"; %s; B=$A; FINAL=$B; git -C "$FINAL" restore .gitignore' % (own.wt.as_posix(), mutation)
            assert own.code(command) == 2, mutation
            for original in (own.wt, own.root / ".claude/.cache/proof"):
                command = 'A="%s"; %s; B=$A; FINAL=$B; rm -rf "$FINAL"' % (original.as_posix(), mutation)
                assert own.run(command).denied, (mutation, original)


@pytest.mark.parametrize("command", ['printf "%s" "git restore .gitignore"', 'sudo printf "%s" git restore .gitignore',
                                     'printf input | xargs printf "%s" git restore .gitignore'])
def test_read_only_mentions_allow(own, command):
    assert own.code(command) == 0


LAUNCHERS = ("bash -c", "bash -lc", "bash -o errexit -c", "bash -O extglob -c", "sh -c", "eval", "env X=1 bash -c")


def test_shell_launcher_discards_cannot_borrow_ownership(own):
    """An owned-worktree discard inside a shell launcher does not borrow the worktree's ownership."""
    own.dirty(own.wt)
    body = 'git -C "%s" checkout -- .gitignore' % own.wt.as_posix()
    with same_state():
        for launcher in LAUNCHERS + ("sudo bash -c",):
            assert own.code(launcher + " " + shlex.quote(body)) == 2, launcher
        assert own.code("bash -c " + shlex.quote("sh -c " + shlex.quote(body))) == 2
    own.dirty(own.root)
    peer = 'git -C "%s" checkout -- .gitignore' % own.root.as_posix()
    with same_state():
        for launcher in LAUNCHERS + ("sudo bash -c",):
            assert own.code(launcher + " " + shlex.quote(peer)) == 2, launcher


def test_substitution_and_shell_heredoc_discards_cannot_borrow_ownership(own):
    """A discard in a `$(...)`, backtick or process substitution, or in a heredoc a shell reads, runs in a child
    shell like a `bash -c` body and borrows no worktree ownership."""
    own.dirty(own.wt)
    body = 'git -C "%s" restore .gitignore' % own.wt.as_posix()
    with same_state():
        for command in ('echo "$(%s)"' % body, "echo `%s`" % body, "cat <(%s)" % body, "bash <<'EOF'\n%s\nEOF" % body):
            assert own.code(command) == 2, command
        assert own.code(body) == 0


@pytest.mark.parametrize("body", ["git reset --hard", "git clean -fd", "git push --force", "git branch -D peer",
                                  "git stash clear", "git stash drop", "git reflog expire --all", "git gc --prune=now",
                                  "git filter-branch", "git filter-repo"])
def test_every_floor_git_predicate_inside_a_launcher(own, body):
    assert own.code("bash -c " + shlex.quote(body)) == 2


@pytest.mark.parametrize("command", [
    *[launcher + " " + shlex.quote("git status --short; git show HEAD:.gitignore") for launcher in LAUNCHERS + ("sudo bash -c",)],
    "bash -nc 'git checkout -- .'", "sh -n -c 'git checkout -- .'",
    "bash -c 'git clean -nd; git restore --staged file'", "printf '%s' \"bash -c 'git checkout -- .'\""])
def test_read_only_launcher_bodies_and_noexec_allow(own, command):
    assert own.code(command) == 0


def test_redirected_repository_does_not_inherit_ownership(own):
    own.dirty(own.root)
    assert own.code('git -C "%s" --work-tree="%s" restore .gitignore' % (own.wt.as_posix(), own.root.as_posix())) == 2


# --- recursive delete of the owned worktree (test_pattern_enforcer_own_worktree.py) -----------------------------
def test_created_by_this_session_owns_it_for_discards(own):
    assert not own.blocked(own.rows())


def test_an_owned_worktree_takes_its_ignored_files_with_it(own):
    """Shell discipline: "Ownership means this session provably created the worktree; only then may
    every ignored file go with it." An earlier rule made this an ask; the port keeps the allow. A transcript that
    does not prove the creation still denies, naming the ignored file."""
    assert own.run("rm -rf .claude/worktrees/mine").kind == "allow"
    got = own.run("rm -rf .claude/worktrees/mine", rows=[])
    assert got.denied and "!! notes/" in got.reason


def test_chained_delete_of_a_removable_worktree(own):
    (own.wt / "notes/evidence.txt").unlink()
    with same_state():
        for command in ('cd "%s" && rm -rf .claude/worktrees/mine' % own.root.as_posix(),
                        "rm -rf .claude/worktrees/mine; git worktree prune"):
            assert not own.blocked(own.rows(), command), command
        assert own.blocked(own.rows(), 'cd "%s" && rm -rf .claude/worktrees/mine peer' % own.root.as_posix())


def test_an_unpushed_worktree_names_failed_retirement(own):
    (own.wt / "notes/evidence.txt").unlink()
    write(own.wt, "local.txt", "local only")
    g(own.wt, "add", "local.txt")
    g(own.wt, "commit", "-qm", "local")
    head = g(own.wt, "rev-parse", "--short", "HEAD").strip()
    got = own.run("rm -rf .claude/worktrees/mine")
    assert got.denied and ("not retired: HEAD " + head + " is on no remote branch") in got.reason


def test_unowned_worktree_names_the_retirement_failure(own):
    got = own.run("rm -rf .claude/worktrees/mine", rows=[])
    assert got.denied and "is not retired" in got.reason and "worktree has local files or changes" in got.reason


@pytest.mark.parametrize("command,output", [
    ("{add} 2>&1 | tail -1; git -C .claude/worktrees/mine log --oneline -1", "HEAD is now at 0d317e543 init\n0d317e543 init"),
    ("git worktree add -q -b x .claude/worktrees/mine HEAD 2>&1 | tail -2; H=$(git rev-parse --short HEAD); echo \"$H\"",
     "0d317e5"),
    ("{add}; true", ""),
    ("cd {root}; {add} 2>&1 | tail -2; true", ""),
    # A successful result proves the `&&` link ran, and a clean text proves it did not fail.
    ("git grep -q x && {add} 2>&1 | tail -1", ""), ("set -e; {add} 2>&1 | tail -1", ""),
    ("{add} || true", ""),
])
def test_first_add_with_visible_errors_owns_whatever_follows(own, command, output):
    row = own.created_row(command.format(add=ADD, root=own.root.as_posix()))
    assert not own.blocked([row, own.result_row(output)])


@pytest.mark.parametrize("command,output", [
    ("{add} 2>&1 | tail -1; true", "fatal: '.claude/worktrees/mine' already exists"),
    ("{add}; true", "error: could not lock config file"),
    ("{add} 2>/dev/null; true", ""), ("{add} 2>&1 | grep -v fatal; true", ""), ("{add} 2>&1 | head -1; true", ""),
    ("cd elsewhere; {add} 2>&1 | tail -1; true", ""), ("exit 0; {add}", ""),
    # A silent failure before the `&&` skips the add, and the later `; true` still exits 0 with clean text.
    ("git grep -q x && {add} 2>&1 | tail -1; true", ""),
])
def test_failed_or_hidden_add_output_is_not_ours(own, command, output):
    assert own.blocked([own.created_row(command.format(add=ADD)), own.result_row(output)])


def test_an_untrusted_substitution_before_the_add_keeps_the_later_directory(own):
    """fx-wtfix: a substitution body the walk does not trust (here `tar`, a program no grammar row models) runs in a
    child shell, so it never moves the shell; a directory it removed makes the add fail, never land elsewhere. The add's
    relative target is read from the directory the `cd` named, as after the same program run at the top level."""
    for command in ("cd {root}; H=$(tar -tf a.tar); git grep -n x; {add} 2>&1 | tail -1",
                    "cd {root}; tar -tf a.tar; git grep -n x; {add} 2>&1 | tail -1"):
        row = own.created_row(command.format(add=ADD, root=own.root.as_posix()))
        assert not own.blocked([row, own.result_row("")]), command


def test_a_git_read_in_a_substitution_before_the_add_keeps_the_later_directory(own):
    """The walk of a call that already ran holds no environment baseline, so a body the grammar proves
    writes nothing (`git rev-parse`) keeps the shell's directory there as it does in a live call, and the add's
    relative target proves ownership."""
    row = own.created_row("cd {root}; H=$(git rev-parse --short HEAD); git grep -n x; {add} 2>&1 | tail -1".format(
        add=ADD, root=own.root.as_posix()))
    assert not own.blocked([row, own.result_row("")])


def test_a_later_or_turns_a_pre_add_failure_into_success(own):
    """`|| true` after the add makes the call exit 0 with clean text when a failure before the `&&` link skipped it."""
    row = own.created_row("git grep -q x && {add} 2>&1 | tail -1 || true".format(add=ADD))
    assert own.blocked([row, own.result_row("")])


def test_a_prefixed_shell_end_before_the_add_takes_it_out(own):
    """A prefixed `builtin exec` ends the shell (`_shell_walk.classify` reads it as outcome `none`), so the add runs
    on no path that reaches a later result."""
    row = own.created_row("builtin exec true; {add}; true".format(add=ADD))
    assert own.blocked([row, own.result_row("")])


def test_errexit_before_the_add_clears_the_failing_path_reading(own):
    """`set -e` ends the shell at a failing earlier command, so a failed result with no `fatal:` line does not prove
    the add ran."""
    row = own.created_row("set -e; git grep -q x; {add} 2>&1 | tail -1".format(add=ADD))
    assert own.blocked([row, own.result_row("Exit code 1", is_error=True)])


def test_a_redirect_only_exec_does_not_end_the_shell_before_the_add(own):
    """`exec 2>&1` runs the next command, so the add's success-path reading stands."""
    row = own.created_row("exec 2>&1; {add} 2>&1 | tail -1".format(add=ADD))
    assert not own.blocked([row, own.result_row("")])


def test_a_subshells_set_e_does_not_clear_the_failing_path_reading(own):
    """A subshell's options die with it, so `( set -e )` leaves the add on every failing path."""
    row = own.created_row("( set -e ); false; {add} 2>&1 | tail -1".format(add=ADD))
    assert not own.blocked([row, own.result_row("Exit code 1", is_error=True)])


@pytest.mark.parametrize("command", ["(exit 0); {add} 2>&1 | tail -1", "(exit 0) && {add} 2>&1 | tail -1",
                                     "(exit 1); {add} 2>&1 | tail -1", "(false; exit) ; {add} 2>&1 | tail -1"])
def test_a_child_shells_exit_ends_the_child_and_keeps_the_ownership_proof(own, command):
    """An `exit` in a `( )` group ends that child, and the parent sees its status (§4.4), so the add still runs
    on every path of the call and its clean result proves it."""
    row = own.created_row(command.format(add=ADD))
    assert not own.blocked([row, own.result_row("")])


def test_a_child_shells_failing_exit_under_errexit_ends_the_call_on_the_failure_path(own):
    """The other side: with errexit on in the parent, a child that exits 1 fails the group and ends the call, so a
    failed result does not prove the add ran."""
    row = own.created_row("set -e; (exit 1); {add} 2>&1 | tail -1".format(add=ADD))
    assert own.blocked([row, own.result_row("Exit code 1", is_error=True)])


def test_a_literal_evals_set_e_clears_the_failing_path_reading(own):
    """A `set -e` inside a literal `eval` runs in this shell, so a failed result proves nothing."""
    row = own.created_row("eval 'set -e'; false; {add} 2>&1 | tail -1".format(add=ADD))
    assert own.blocked([row, own.result_row("Exit code 1", is_error=True)])


def test_an_unread_point_before_the_add_leaves_errexit_possibly_on(own, create_tools):
    """Code the walk cannot read may turn errexit on, so a failed result proves nothing."""
    command = fill("source f; " + SINGLE, root=own.root.as_posix(), name="mine")
    rows = [own.created_row(command), own.result_row("Exit code 1", is_error=True)]
    assert own.blocked(rows)


OTHER_ADD = "git worktree add -q -b other .claude/worktrees/other HEAD"


@pytest.mark.parametrize("command,output,blocked", [
    # `{other}` failing skips the add and `git worktree list` still exits 0, so a success path never ran it.
    ("{other} && {add}; git worktree list", "", True), ("{other}; {add}", "", False),
    ("cd {root} && {other} && {add} 2>&1 | tail -1", "", False),
    ("{other} && {add}; git worktree list", "fatal: '.claude/worktrees/other' already exists", True),
    ("{other} && {add} 2>/dev/null; true", "", True),
    # A later `||` turns a pre-add failure into a clean success: `git grep -q x && {add} || true` exits 0 with no
    # output when grep matches nothing and the add never runs, so a clean text proves nothing about the add.
    ("{other} && {add} || true", "", True),
])
def test_each_leading_add_with_visible_errors_counts(own, command, output, blocked):
    row = own.created_row(command.format(other=OTHER_ADD, add=ADD, root=own.root.as_posix()))
    assert own.blocked([row, own.result_row(output)]) is blocked


def test_visible_add_survives_a_later_commands_exit_status(own):
    row = own.created_row("git worktree add -q -b x .claude/worktrees/mine main 2>&1 | tail -2; python3 - <<'EOF'\n"
                          "raise SystemExit(1)\nEOF")
    assert not own.blocked([row, own.result_row(
        'Exit code 1\nTraceback (most recent call last):\r\n  File "<stdin>", line 7, in <module>\r\n'
        "FileNotFoundError: [Errno 2] No such file or directory: '.claude/worktree", is_error=True)])
    for output in ("Exit code 128\nfatal: '.claude/worktrees/mine' already exists",
                   'PreToolUse:Bash hook error: [python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/pre_bash_dispatch.py"]: '
                   "BLOCKED commit (CLAUDE.core.md §Shell Discipline: an index write runs in its own Bash call)",
                   "Permission for this action was denied by the Claude Code auto mode classifier. "
                   "Reason: [Interfere With Workloads]."):
        assert own.blocked([row, own.result_row(output, is_error=True)]), output[:30]


def _loop_row(own, command, shift=0.0):
    row = own.created_row(command)
    if shift:
        row["timestamp"] = datetime.fromtimestamp(datetime.fromisoformat(row["timestamp"]).timestamp() + shift,
                                                  timezone.utc).isoformat()
    return row


@pytest.mark.parametrize("loop", [
    "for j in mine mine2; do git worktree add -q -b claude/finish-$j .claude/worktrees/$j 88bb2dea0 2>&1 | tail -1; done; "
    "git worktree list | grep -c finish-",
    "for k in mine mine2; do git worktree add -q -b claude/finish-$k .claude/worktrees/$k main; done; git worktree list",
    'for k in mine mine2\ndo\n  git worktree add -q -b x-${k} ".claude/worktrees/${k}" HEAD\ndone',
    'cd "{root}" && for k in mine mine2; do git worktree add -q -b x-$k .claude/worktrees/$k HEAD; done',
    None])
def test_literal_loop_adds_prove_every_listed_worktree(own, loop):
    g(own.root, "worktree", "add", "-q", "-b", "scratch/mine2", ".claude/worktrees/mine2", "HEAD")
    own.finished = datetime.now(timezone.utc).isoformat()
    both = PROBE + " && git -C .claude/worktrees/mine2 reset --hard"
    if loop is None:
        row = _loop_row(own, "for j in mine2; do git worktree add -q -b x-$j .claude/worktrees/$j HEAD; done")
        assert own.blocked([row, own.result_row("")], both)
    else:
        assert not own.blocked([_loop_row(own, loop.replace("{root}", own.root.as_posix())), own.result_row("")], both)


LOOP_ADD = "git worktree add -q -b x-$j .claude/worktrees/$j HEAD"


def test_a_loop_add_masked_by_its_own_or_true_still_proves(own):
    """`|| true` masks the add's status, never its own output: a clean text proves the add ran and printed no error."""
    command = "for j in mine; do git worktree add -q -b x-$j .claude/worktrees/$j HEAD || true; done"
    assert not own.blocked([_loop_row(own, command), own.result_row("")])


@pytest.mark.parametrize("command", [
    "for j in $X; do %s; done" % LOOP_ADD, "for j in $(echo mine); do %s; done" % LOOP_ADD,
    "for j in mine $(echo a); do %s; done" % LOOP_ADD, "for j in min*; do %s; done" % LOOP_ADD,
    "for j in {mine,a}; do %s; done" % LOOP_ADD, "for j in mine; do for i in a b; do %s; done; done" % LOOP_ADD,
    "for j in mine; do %s 2>/dev/null; done" % LOOP_ADD,
    "for j in mine; do %s; done || true" % LOOP_ADD, "for j in mine; do %s; done | tail -1" % LOOP_ADD,
    "for j in mine; do %s; done 2>/dev/null" % LOOP_ADD, "for j in mine; do %s & done" % LOOP_ADD,
    "for j in mine; do break; %s; done" % LOOP_ADD, 'for j in mine; do [ -z "$X" ] && continue; %s; done' % LOOP_ADD,
    "for j in mine; do %s-$OTHER; done" % LOOP_ADD, "for j in other another; do %s; done" % LOOP_ADD,
    "while true; do %s; done" % LOOP_ADD])
def test_loop_that_cannot_prove_each_add_stays_unproven(own, command):
    assert own.blocked([_loop_row(own, command), own.result_row("")])


def test_loop_with_a_failure_line_or_foreign_timestamp_stays_unproven(own):
    command = "for j in mine; do git worktree add -q -b x-$j .claude/worktrees/$j HEAD; done"
    with same_state():
        for text in ("fatal: '.claude/worktrees/mine' already exists", "error: could not lock config"):
            assert own.blocked([_loop_row(own, command), own.result_row(text)])
    early = _loop_row(own, command, shift=-7200)
    own.finished = datetime.fromtimestamp(datetime.fromisoformat(early["timestamp"]).timestamp() + 60,
                                          timezone.utc).isoformat()
    assert own.blocked([early, own.result_row("")])


def _variable_rows(own, command):
    """The creation row for `command` with `{root}` filled in, and its result, carrying the fixture's timestamps."""
    return [own.created_row(command.format(root=own.root.as_posix())), own.result_row("")]


def test_an_errexit_failure_before_the_add_clears_the_failed_result_reading(own):
    """With `set -e`, a failing command before the add ends the shell, so a failed result does not prove the add
    ran; a later `set +e` lowers the flag at the add but cannot restore the path it skipped. Without errexit an
    earlier `false` skips nothing, so the same failed result still proves the add."""
    add = "git worktree add -q -b fx .claude/worktrees/mine HEAD 2>&1 | tail -1"
    errexit = 'set -e; false; set +e; %s' % add
    control = "false; %s" % add
    got = own.result_row("Exit code 1", is_error=True)
    with same_state():
        assert own.blocked([own.created_row(errexit), got]), "errexit ended the shell before the add"
        assert not own.blocked([own.created_row(control), got])


def test_an_ordinary_add_reads_its_arguments_at_the_parsed_point(own):
    """The ordinary add path reads its target through the shared word reader with no text rewrite before it,
    and the ownership decision credits the variable target it names: the probe passes on the fixture's transcript."""
    command = 'P="{root}"; git worktree add $P/.claude/worktrees/mine HEAD'
    assert own.code(PROBE, _variable_rows(own, command)) == 0


def test_a_variable_path_loop_add_proves_ownership(own):
    """The activation shape: the worktree root and the loop word build the add's path, and the add succeeds."""
    command = ('P="{root}"; for j in mine; do git -C $P worktree add -q -b fx/$j '
               '$P/.claude/worktrees/$j HEAD && echo "$j ok"; done')
    assert own.code(PROBE, _variable_rows(own, command)) == 0


def test_a_variable_path_chain_add_proves_ownership(own):
    """The second activation shape: `$P` carries the repository through a `;` chain to a `&&` add."""
    command = ('P="{root}"; git -C $P fetch -q origin main; git -C $P worktree add -q -b fx/mine '
               '$P/.claude/worktrees/mine origin/main && echo ok; git -C $P rev-parse --short origin/main')
    assert own.code(PROBE, _variable_rows(own, command)) == 0


def test_a_variable_path_cd_prefix_add_proves_ownership(own):
    command = 'P="{root}"; cd $P && git worktree add -q -b fx .claude/worktrees/mine HEAD'
    assert own.code(PROBE, _variable_rows(own, command)) == 0


@pytest.mark.parametrize("command", [
    'P="{root}"; P="{root}"; git worktree add $P/.claude/worktrees/mine HEAD',
    'P=/elsewhere; P="{root}"; git worktree add $P/.claude/worktrees/mine HEAD',
])
def test_a_variable_assigned_again_holds_its_last_literal_on_every_path(own, command):
    """The walk is path-sensitive: a name the call assigns again holds the last literal every path assigned."""
    assert own.code(PROBE, _variable_rows(own, command)) == 0


NOT_ONE_LITERAL = [
    'if c; then P="{root}"; else P=/elsewhere; fi; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="{root}"; P+=; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="{root}"; read P; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="{root}"; unset P; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="{root}"; for j in mine; do P="$P"; git worktree add $P/.claude/worktrees/$j HEAD; done',
    'git worktree add $P/.claude/worktrees/mine HEAD; P="{root}"',
    'true || P="{root}"; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="$(printf %s "{root}")"; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="$Q"; Q="{root}"; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="{root}/*"; git worktree add $P/.claude/worktrees/mine HEAD',
    'P="{root}"; git worktree add \'$P/.claude/worktrees/mine\' HEAD',
]


@pytest.mark.parametrize("command", NOT_ONE_LITERAL)
def test_a_variable_that_is_not_one_earlier_literal_proves_nothing(own, command):
    assert own.code(PROBE, _variable_rows(own, command)) == 2


def test_an_inherited_variable_is_not_the_calls_own_assignment(own, monkeypatch):
    """The checking process's environment is no fact about a call that ran in another shell."""
    monkeypatch.setenv("WTROOT", own.root.as_posix())
    assert own.code(PROBE, _variable_rows(own, 'git worktree add "$WTROOT/.claude/worktrees/mine" HEAD')) == 2


def _lineage_blocked(own, entries=(("parent", "clear"),), parent_head=(), began=60):
    """True when the ownership probe is denied in `child.jsonl`, which lists `entries` as its `derived-from` row and
    whose first row is stamped `began` seconds after the worktree was created; `parent.jsonl` holds the creation
    (after `parent_head` rows)."""
    parent = [*parent_head, own.created_row(), own.result_row()]
    (own.tmp / "parent.jsonl").write_text("".join(json.dumps(r) + "\n" for r in parent), encoding="utf-8")
    first = datetime.fromisoformat(own.finished) + timedelta(seconds=began)
    child = [derived("child", *entries), {"type": "user", "timestamp": first.isoformat(), "message": {"role": "user", "content": "go"}}]
    (own.tmp / "child.jsonl").write_text("".join(json.dumps(r) + "\n" for r in child), encoding="utf-8")
    return bash(PROBE, own.root, session_id="own-discard", transcript_path=own.tmp / "child.jsonl").denied


def test_creation_in_the_clear_parent_transcript_counts(own):
    assert not _lineage_blocked(own)
    assert not _lineage_blocked(own, (("parent", "clear"), ("child", "compact")))


def test_an_env_var_alone_reaches_no_earlier_transcript(own, monkeypatch):
    (own.tmp / "sid-earlier.jsonl").write_text(
        json.dumps(own.created_row()) + "\n" + json.dumps(own.result_row()) + "\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sid-earlier")
    assert own.blocked([])


@pytest.mark.parametrize("label,entries,head", [
    ("a resume entry between the clear and the parent", (("parent", "clear"), ("parent", "resume"), ("child", "compact")), ()),
    ("a parent that was itself resumed", (("parent", "clear"),), [derived("parent", ("parent", "resume"))]),
    ("a parent reached by a subprocess entry", (("parent", "subprocess"), ("child", "compact")), ()),
])
def test_creation_behind_a_resume_is_another_processs(own, label, entries, head):
    assert _lineage_blocked(own, entries, head)


def test_creation_stamped_after_the_child_began_is_another_processs(own):
    assert _lineage_blocked(own, began=-60)


def test_other_full_path_with_same_basename_is_not_ours(own):
    row = own.created_row('git -C "%s" worktree add -b peer "%s" HEAD' % (own.root.as_posix(),
                                                                          (own.tmp / "other/mine").as_posix()))
    assert own.blocked([row, own.result_row()])


def test_recreated_path_does_not_inherit_ownership(own):
    rows = own.rows()
    g(own.root, "worktree", "remove", "--force", ".claude/worktrees/mine")
    g(own.root, "worktree", "add", "-q", "-b", "peer-recreated", ".claude/worktrees/mine", "HEAD")
    write(own.root, ".claude/worktrees/mine/notes/peer.txt", "peer evidence")
    assert own.blocked(rows)


@pytest.mark.parametrize("rider", ['echo "$(rm -rf peer)"', 'echo "`rm -rf peer`"', "sudo rm -rf peer",
                                   "env rm -rf peer", "printf peer | xargs rm -rf",
                                   'W=.claude/worktrees/mine; W=peer; rm -rf "$W"'])
def test_delete_riders_remain_denied(own, rider):
    assert own.run("rm -rf .claude/worktrees/mine; " + rider).denied


def test_untracked_nonworktree_scratch_directory_is_removable(own):
    write(own.root, ".claude/scratch/made/evidence", "irreplaceable")
    assert own.run("rm -rf .claude/scratch/made", rows=[]).kind == "allow"


def test_peer_worktree_in_temp_is_not_plain_temp_cleanup(own, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("TMP", str(own.tmp.parent))
    monkeypatch.setenv("TEMP", str(own.tmp.parent))
    assert bash("rm -rf .claude/worktrees/mine", own.root).denied


def test_clone_with_ignored_evidence_is_not_recoverable(own):
    clone = own.root / ".claude/scratch/probe"
    g(own.root, "clone", "-q", str(own.root), str(clone))
    write(clone, "notes/evidence", "ignored evidence")
    assert own.run("rm -rf .claude/scratch/probe", rows=[]).denied


def test_owner_answer_does_not_decide_a_scratch_delete(own):
    write(own.root, ".claude/scratch/made/evidence", "a study output")
    said = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "Should I delete .claude/scratch/made? My pick: yes."}]}}
    typed = {"type": "user", "uuid": "owner-yes", "message": {"role": "user", "content": "Yes"}}
    with same_state():
        assert own.run("rm -rf .claude/scratch/made", rows=[]).kind == "allow"
        assert own.run("rm -rf .claude/scratch/made", rows=[said, typed]).kind == "allow"


def test_creation_named_only_in_prose_stays_denied(own):
    prose = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "git worktree add -q -b scratch/mine .claude/worktrees/mine HEAD"}]}}
    assert own.blocked([prose])


def test_scratch_output_goes_with_any_pushed_worktree_but_not_a_loose_file_or_a_session_folder(own):
    """A job's output folder goes; a loose file directly in scratch is evidence."""
    delete = "rm -rf .claude/worktrees/mine"
    (own.wt / "notes/evidence.txt").unlink()
    write(own.wt, ".claude/scratch/a-job/output.txt", "a job's output")
    assert not own.blocked([], delete)
    loose = own.wt / ".claude/scratch/notes.txt"
    loose.write_text("a file nobody filed under a job", encoding="utf-8")
    assert own.blocked([], delete)
    loose.unlink()
    write(own.wt, ".claude/scratch/947c1a2b-0000-4000-8000-123456789abc/record.json", "{}")
    assert own.blocked([], delete)


def test_another_sessions_worktree_stays_denied(own):
    assert own.blocked([])


# --- an empty pipeline segment in a recorded call ------------------------------------------------------------
CREATE = "git worktree add -q -b scratch/mine .claude/worktrees/mine HEAD"


@pytest.mark.parametrize("tail,allowed", [(";\n", True), ("\n\n", True), (" ;\n# done", True),
                                          # bash refuses the whole line at a syntax error, so the add never runs
                                          (" ; ; ", False), (" && ;", False), (" |", False)])
def test_a_blank_or_trailing_segment_after_the_add_does_not_crash_the_floor(own, tail, allowed):
    own.dirty(own.wt)
    rows = [own.created_row(CREATE + tail), own.result_row()]
    assert own.run("git -C .claude/worktrees/mine checkout HEAD -- .gitignore", rows).denied is not allowed


def test_head_checkout_of_a_file_in_the_own_worktree_allows_after_a_blank_segment(own):
    own.dirty(own.wt)
    rows = [own.created_row(CREATE + "\n\n"), own.result_row()]
    assert not own.run("git checkout HEAD -- .gitignore", rows, cwd=own.wt).denied


def test_blank_commands_name_no_add():
    import _own_worktree as ow
    for command in ("", "  ", "|", "# note", "a && # c", " && "):
        assert ow._visible_adds(command, "/x") == []


def test_a_blank_segment_does_not_hide_a_peer_checkout(own):
    own.dirty(own.root)
    rows = [own.created_row(CREATE + ";\n"), own.result_row()]
    assert own.run("git checkout HEAD -- .gitignore", rows, cwd=own.root).denied


# --- a project's create tool is one more visible add ------------------------------------------------------
# The commands, notices and result lines are the live rows `conftest` keeps; a case fills in only names and paths.
SINGLE = 'cd "<root>" && python3 .claude/tools/example_lane_tool.py create <name> --from main'


def _create_rows(own, command, output=None, background=False, notify=True):
    """The transcript rows of a call running `command` (live shapes), whose tool result or background
    notification carries `output`: a foreground call ends at its result, a background one at its notification."""
    command = fill(command, root=own.root.as_posix(), name="mine", first="wl-leaks")
    output = fill(LIVE_LANE_CREATED, path=own.wt, name="mine") if output is None else output
    cwd = str(own.root)
    rows = [{"type": "assistant", "timestamp": own.started, "cwd": cwd, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_create", "name": "Bash", "input": {"command": command}}]}}]
    shown = output
    if background:
        done = own.tmp / "tasks" / "blw86ytnu.output"
        write(done.parent, done.name, output + "\n\n[exited with code 0]\n")
        shown = fill(LIVE_BACKGROUND_NOTICE, task="blw86ytnu", output=done, cwd=cwd)
    rows.append({"type": "user", "timestamp": own.started if background else own.finished, "cwd": cwd,
                 "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_create",
                                                          "is_error": False, "content": shown}]},
                 "toolUseResult": {"stdout": shown, "stderr": "", "interrupted": False}})
    if background and notify:
        rows.append({"type": "user", "timestamp": own.finished, "cwd": cwd,
                     "origin": {"kind": "task-notification", "producer": "session-task"},
                     "message": {"role": "user", "content": fill(LIVE_TASK_NOTIFICATION, task="blw86ytnu",
                                                                  call="toolu_create", output=done)}})
    return rows


ROOT = Path("/repo/.claude/worktrees")


def _names(command, root):
    """The worktrees the parsed reader names for `command`, run in a real directory under the planted project rows."""
    import _own_worktree as ow
    command = fill(command, root=root.as_posix(), name="mine", first="wl-leaks")
    return [p.name for targets, _s, _f in ow._visible_adds(command, str(root), ROOT) for p in targets]


@pytest.mark.parametrize("command,want", [
    pytest.param(SINGLE, ["mine"], id="single"),
    pytest.param("false; " + SINGLE, ["mine"], id="after-false: a `;` never skips"),
    pytest.param(LIVE_LANE_CHAIN, ["wl-leaks", "mine"], id="chain: the second create is named too"),
    pytest.param(LIVE_LANE_HEREDOC, ["mine"], id="heredoc after the create"),
    pytest.param("false && " + SINGLE, [], id="skipped by &&"),
    pytest.param("exit 1; " + SINGLE, [], id="exit before"),
    # A later `||` turns a pre-add failure into a clean success, so the create's clean text proves nothing: the
    # visible reading is the only one this shape offers and it is not sound.
    pytest.param(SINGLE.replace('cd "<root>"', 'cd "<root>/gone"') + " || true", [],
                 id="a masked exit: a `||` can hide a skipped create"),
    # The walk proves the `cd` to an existing directory cannot fail, so every run reaches the create.
    pytest.param(SINGLE + " || true", ["mine"], id="a `||` after a create no earlier failure can skip"),
    pytest.param(SINGLE.replace("--from main", "--from $BASE"), [], id="expansion"),
    # A create tool's arguments are read as the shell passes them, so a quoted tool path and name still name it.
    pytest.param(SINGLE.replace("python3 .claude/tools/example_lane_tool.py create <name>",
                                'python3 ".claude/tools/example_lane_tool.py" create "<name>"'),
                 ["mine"], id="quoted tool and name"),
    pytest.param(SINGLE.replace("python3 ", "/usr/bin/python3.12 "), ["mine"], id="an absolute, versioned interpreter"),
    pytest.param(SINGLE + " --import 2>&1 | tail -6 | cut -c1-250", ["mine"],
                 id="tail then a cut from column 1: every line start, and so any fatal:, stays visible"),
    pytest.param(SINGLE + " 2>&1 | cut -c5-80", [], id="a cut past column 1 can hide fatal:"),
    pytest.param(SINGLE + " 2>&1 | cut -c1-3", [], id="a cut shorter than fatal: cuts the marker"),
    pytest.param(SINGLE + " 2>&1 | cut -c-5", [], id="an open-start cut shorter than error: cuts the marker"),
    pytest.param(SINGLE + " 2>&1 | tail -6 | grep created", [], id="a filter that drops lines can hide fatal:"),
])
def test_a_listed_create_is_named_by_the_one_visible_add_analysis(create_tools, tmp_path, command, want):
    root = tmp_path / "project"
    root.mkdir()
    assert _names(command, root) == want


def test_a_tool_the_project_does_not_list_is_named_by_nothing(create_tools, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    create_tools("another_tool.py")
    assert _names(SINGLE, root) == []
    create_tools()
    assert _names(SINGLE, root) == []


def test_a_create_behind_a_cd_that_fails_proves_nothing(own, create_tools):
    """A failed `cd X && create` prints no `fatal:`/`error:` line, so the visible reading must not own the worktree:
    the add never ran, and only a concurrent creator's `.git` would fall inside the call."""
    command = 'cd "%s/missing" && python3 .claude/tools/example_lane_tool.py create mine --from main' % own.root.as_posix()
    rows = [own.created_row(command),
            own.result_row("Exit code 1\ncd: no such file or directory", is_error=True)]
    assert own.code(PROBE, rows) == 2


@pytest.mark.parametrize("command,background", [
    (LIVE_LANE_CHAIN, True), (LIVE_LANE_HEREDOC, False),
    (SINGLE.replace(" create ", " 'create' "), False)],
                         ids=["chain-backgrounded", "heredoc-foreground", "quoted-subcommand-word"])
def test_a_registered_create_proves_on_the_live_result_shapes(own, create_tools, command, background):
    assert not own.blocked(_create_rows(own, command, background=background))


@pytest.mark.parametrize("command,kwargs", [
    pytest.param(LIVE_LANE_CHAIN, {"output": "error: lane wl-leaks exists\n" + fill(LIVE_LANE_CREATED, path="x", name="mine")},
                 id="first-create-failed"),
    pytest.param(SINGLE.replace("<name>", "other"), {}, id="another-name"),
    pytest.param(SINGLE, {"background": True, "notify": False}, id="no-completion-notice"),
])
def test_a_create_that_failed_or_never_completed_proves_nothing(own, create_tools, command, kwargs):
    assert own.blocked(_create_rows(own, command, **kwargs))


# --- the delete preview reads ownership from the session, and a deny names it when it is unmet --------------------
@pytest.fixture
def preview(own, tmp_path, monkeypatch, capsys):
    """`_delete_rule.main([<own worktree>, ...])` as the session runs it: its id in the environment and its
    transcript where the client keeps it (`CLAUDE_CONFIG_DIR`)."""
    import _delete_rule as rule
    sid = "6f3a2c1e-0b7d-4e55-9a21-3c8d5e7f9a10"
    config = tmp_path / "login"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.chdir(own.root)

    def run(rows, *flags):
        write(config, "projects/p/%s.jsonl" % sid, "".join(json.dumps(r) + "\n" for r in rows))
        code = rule.main([*flags, str(own.wt)])
        return code, capsys.readouterr().out
    run.rule = rule
    return run


def test_the_preview_without_a_flag_proves_ownership_from_the_transcript(own, preview):
    code, out = preview(own.rows())
    assert code == 0 and "retired" in out


def test_the_preview_of_an_unproven_worktree_blocks_and_names_ownership(own, preview):
    code, out = preview([])
    assert code == 1 and preview.rule.OWNERSHIP_UNPROVEN in out


def test_the_created_flag_is_a_labelled_hypothetical(own, preview):
    code, out = preview([], "--created")
    assert code == 0 and "retired" in out and "--created" in out


def _take_retire_line(own, tmp_path):
    """`dispatch_result.py take`'s RETIRE line for the own worktree, from an ended job record planted in `tmp_path`."""
    import sys
    tools = str(Path(__file__).resolve().parents[2] / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import dispatch_take
    record = write(tmp_path, "out/job.record.json", '{"label": "job"}')
    for suffix, text in ((".out", ""), (".exit", "0")):
        Path(str(record) + suffix).write_text(text, encoding="utf-8")
    lines, _ = dispatch_take.take(str(record), "job", str(own.root), workdir=str(own.wt))
    return next(line for line in lines if line.startswith("RETIRE"))


def test_take_reads_ownership_from_the_session_as_the_preview_does(own, preview, tmp_path):
    with same_state():
        preview(own.rows())  # plants this session's transcript proving the create
        assert "retired: safe to delete" in _take_retire_line(own, tmp_path)
    preview([])
    with same_state():
        assert "blocked" in _take_retire_line(own, tmp_path)


def test_a_deny_names_ownership_only_when_ownership_would_have_cleared_the_loss(own):
    import _delete_rule as rule
    delete = "rm -rf .claude/worktrees/mine"
    assert rule.OWNERSHIP_UNPROVEN in own.run(delete, rows=[]).reason
    own.dirty(own.wt)  # a tracked edit no object holds is a loss for the creator too
    got = own.run(delete, rows=[])
    assert got.denied and rule.OWNERSHIP_UNPROVEN not in got.reason


# --- a deny's retry passes: an edit saved to a preserve ref discards from any directory of a peer's worktree --------
@pytest.fixture
def nested(own):
    """A peer's worktree whose tracked `sub/f.txt` carries an edit, with `sub` its cwd (the checkout's top is above
    it, as the harness's own `template/` sits below its repository)."""
    sub = own.wt / "sub"
    write(own.wt, "sub/f.txt", "tracked\n")
    g(own.wt, "add", "sub/f.txt")
    g(own.wt, "commit", "-qm", "track f")
    write(own.wt, "sub/f.txt", "edited\n")
    return sub


def _save(own, sub):
    g(sub, "update-ref", "refs/preserve/saved", g(sub, "hash-object", "-w", "f.txt").strip())


def test_the_stored_check_reads_a_path_relative_to_a_subdirectory_cwd(own, nested):
    import _delete_rule
    assert _delete_rule.worktree_unstored(str(nested), ["f.txt"]) == ["f.txt"]
    _save(own, nested)
    assert _delete_rule.worktree_unstored(str(nested), ["f.txt"]) == []


@pytest.mark.parametrize("command", ['git -C "{sub}" restore f.txt', 'cd "{sub}" && git checkout -- f.txt'],
                         ids=["dash-C", "cd"])
def test_a_saved_edit_discards_from_a_subdirectory_of_a_peers_worktree(own, nested, command):
    _save(own, nested)
    assert not own.run(command.format(sub=nested.as_posix()), rows=[]).denied


def test_an_unsaved_edit_stays_denied_from_a_subdirectory(own, nested):
    assert own.run('cd "%s" && git checkout -- f.txt' % nested.as_posix(), rows=[]).denied


# --- the transcript scan costs once per transcript, never once per call or per target ----------------------
# A session's transcript holds thousands of Bash calls and the floor reads it on every guarded delete or discard,
# so the per-call reading must be shared by every target and every read in one process, and a call that names
# no worktree word must not pay the shell walk. Cost is counted in work done (parses and walks), never seconds.
PLAIN = ["git status --short", "echo hi", "python3 tool.py --flag value", "ls -la | head -3", "cd /tmp && make all"]


def _filler(own, commands, begins=None, ends=None):
    """One finished Bash call per command, stamped `begins` to `ends` (by default before the worktree's birth)."""
    begins, ends = begins or own.started, ends or own.started
    rows = []
    for number, command in enumerate(commands):
        rows.append({"type": "assistant", "timestamp": begins, "cwd": str(own.root),
                     "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_f%d" % number,
                                                                    "name": "Bash", "input": {"command": command}}]}})
        rows.append({"type": "user", "timestamp": ends, "cwd": str(own.root),
                     "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_f%d" % number,
                                                              "is_error": False, "content": "ok"}]},
                     "toolUseResult": {"stdout": "ok", "stderr": "", "interrupted": False}})
    return rows


@pytest.fixture
def walks(monkeypatch):
    """Counts of the shell parses and walks `_own_worktree` runs."""
    import _own_worktree as ow
    count = {"parse": 0, "walk": 0}

    def counted(name, key):
        real = getattr(ow, name)

        def wrapper(*args, **kwargs):
            count[key] += 1
            return real(*args, **kwargs)
        monkeypatch.setattr(ow, name, wrapper)
    counted("parse", "parse")
    counted("literal_values", "walk")
    return count


def test_a_call_outside_the_worktrees_birth_is_never_read(own, walks):
    """Ownership needs a call that began no later than the worktree's birth and ended no earlier, so a call wholly
    before or wholly after it proves nothing and costs no parse."""
    import _own_worktree as ow
    later = (datetime.fromisoformat(own.finished) + timedelta(seconds=5)).isoformat()
    rows = _filler(own, PLAIN * 4) + _filler(own, PLAIN * 4, begins=later, ends=later)
    assert not ow.session_created_worktree(str(own.wt), str(own.transcript(rows)))
    assert walks == {"parse": 0, "walk": 0}


def test_a_second_target_or_read_of_one_transcript_reads_no_call_again(own, walks):
    import _git_commit
    import _own_worktree as ow
    g(own.root, "worktree", "add", "-q", "-b", "scratch/other", ".claude/worktrees/other", "HEAD")
    transcript = own.transcript(_filler(own, PLAIN * 4, ends=own.finished) + own.rows())
    with _git_commit.memoized():  # one floor decision
        assert ow.session_created_worktree(str(own.wt), str(transcript))
        first = dict(walks)
        assert first["parse"] > 0
        assert ow.session_created_worktree(str(own.wt), str(transcript))
        assert not ow.session_created_worktree(str(own.root / ".claude/worktrees/other"), str(transcript))
        assert walks == first


@pytest.mark.parametrize("command,owned", [
    pytest.param(CREATE, True, id="plain"),
    pytest.param(CREATE.replace("worktree", 'wor""ktree'), True, id="empty quote pair inside the subcommand"),
    pytest.param(CREATE.replace("worktree", '"worktree"'), True, id="quoted subcommand"),
    pytest.param("W=worktree; " + CREATE.replace(" worktree ", " $W "), True, id="subcommand held in a variable"),
    pytest.param('G=git; ' + CREATE.replace("git ", "$G ", 1), True, id="program held in a variable"),
    pytest.param("P=.claude/worktrees/mine; " + CREATE.replace(".claude/worktrees/mine", '"$P"'), True,
                 id="target held in a variable"),
    pytest.param(CREATE.replace("worktree", "$UNSET"), False, id="subcommand from an unassigned name"),
    pytest.param("echo " + CREATE, False, id="named by an echo"),
    pytest.param("git worktree list", False, id="a different subcommand"),
])
def test_a_respelled_add_is_owned_exactly_as_the_plain_one_is(own, command, owned):
    import _own_worktree as ow
    transcript = own.transcript(_filler(own, PLAIN) + [own.created_row(command), own.result_row()])
    assert ow.session_created_worktree(str(own.wt), str(transcript)) is owned
