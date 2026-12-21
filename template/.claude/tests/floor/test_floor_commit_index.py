"""The index a commit publishes: the loss rows of v1's `test_git_guardrails_harness_commit.py` (both repos).

A git write earlier in the same command (the same-call rule). An index the floor cannot read.
A stale index that reverts a peer's blob. A private index over a moved stage base. Staged-blob shapes
that publish no loss. The must-allow operations (`_must_allow_cases`). The harness push close
(`harness_push_verdict`, v1's floor guard, from v1's `test_harness_push_land.py`). The file's proof-required,
advisory, skill, density and layer-closure sections are V1's Lost column (`test_floor_ported.md`).
"""
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from case import bash, same_state
from conftest import CLAUDE, seed_repo, write


def g(repo, *args, env=None):
    r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True,
                       env=None if env is None else dict(os.environ, **env))
    if r.returncode:
        raise AssertionError(r.stderr)
    return r.stdout


def write(repo, rel, text="x = 1\n"):
    path = Path(repo, rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def make_repo(tmp, name="repo"):
    return seed_repo(Path(tmp, name))


def alt(repo, index, *args):
    g(repo, *args, env={"GIT_INDEX_FILE": str(index)})


def hash_blob(repo, text):
    return subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(repo), input=text, capture_output=True,
                          text=True, check=True).stdout.strip()


def posix(path):
    return str(path).replace("\\", "/")


# --- same-command index writes -------------------------------------------------------------------------------
W_DENY = [
    "git add -- a.txt && git commit -q -m x", "git add -- $(cat paths) && git commit -F msg",
    "git add a.txt; git commit -q -m x", "cd sub && git add ../a.txt && cd .. && git commit -q -m x",
    "git rm -q --cached README.md && git commit -q -m x", "git reset -q --soft HEAD && git commit -q -m x",
    "git stash && git commit -q -m x", "git add a.txt && git merge --continue",
    "git apply --cached p.diff && git commit -q -m x", "git apply p.diff && git commit -q --allow-empty -m x",
]
W_ALLOW = [
    "git commit -q --allow-empty -m x && git add a.txt", "git add a.txt",
    "git stash list && git commit -q --allow-empty -m x", "git status --short && git commit -q --allow-empty -m x",
    "echo 'git add a.txt && git commit -m x'",
]


@pytest.fixture(scope="module")
def wrepo(tmp_path_factory):
    repo = make_repo(tmp_path_factory.mktemp("w"))
    write(repo, "a.txt", "a\n")
    (repo / "sub").mkdir()
    return repo


@pytest.mark.parametrize("command", W_DENY)
def test_same_command_index_write_denies(wrepo, command):
    got = bash(command, wrepo, session_id="s1")
    if command.startswith("git add -- a.txt &&"):
        # a.txt is untracked here, so the fold cannot take it: the index-write deny stands.
        pass
    assert got.denied, got.reason


@pytest.mark.parametrize("command", W_ALLOW)
def test_same_command_index_write_allows(wrepo, command):
    assert bash(command, wrepo, session_id="s1").kind == "allow"


# The deny stands only where git's commit-msg hook cannot re-check the final index with
# every check the chain ran: its commit-time entry (`pre_bash_dispatch.commit_time`) re-runs `COMMIT_JUDGES` there.
def commit_judges():
    import pre_bash_dispatch
    return [name for name, _argv in pre_bash_dispatch.COMMIT_JUDGES]


def plant_entry(repo):
    """This checkout's commit-time entry in `repo`: the hook, the dispatcher and each commit judge it holds."""
    for rel in ["githooks/commit-msg", "hooks/pre_bash_dispatch.py"] + [
            "hooks/%s.py" % name for name in commit_judges() if (CLAUDE / "hooks" / (name + ".py")).is_file()]:
        target = Path(repo, ".claude", rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((CLAUDE / rel).read_bytes())
    g(repo, "config", "core.hooksPath", ".claude/githooks")


@pytest.mark.parametrize("command,kind", [
    # The rule counts a git write by its repository, never by the index it writes, and only where it runs first
    ("GIT_INDEX_FILE=.git/index-other git add a.txt && git commit -q --allow-empty -m x", "deny"),
    ("git -C ../other add b.txt && git commit -q --allow-empty -m x", "allow"),  # another repository
    ("sudo git add a.txt && git commit -q --allow-empty -m x", "deny"),         # a writer whose repository is unknown
    ("git commit -q --allow-empty -m x & git add a.txt", "allow"),     # a `&` job beside the commit: given up
    ("git commit -q --allow-empty -m x | git add a.txt", "allow"),
])
def test_an_earlier_git_write_counts_by_its_repository(wrepo, command, kind):
    other = wrepo.parent / "other"
    if not other.exists():
        seed_repo(other, (("b.txt", "b\n"),))
    got = bash(command, wrepo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


def _dir_alias(target, link):
    """`link` naming the directory `target`: a symlink, or a junction where Windows refuses an unprivileged symlink."""
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    return link


@pytest.mark.parametrize("writer", [
    # round-4 F6: a writer that reaches the commit's repository through a directory alias writes in that repository
    "GIT_INDEX_FILE={alias}/.git/index git add a.txt",
    "git -C {alias} add a.txt",
])
def test_a_git_write_through_a_directory_alias_is_in_the_commits_repository(tmp_path, writer):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    alias = posix(_dir_alias(repo, tmp_path / "alias"))
    got = bash(writer.format(alias=alias) + " && git commit -q --allow-empty -m x", repo, session_id="s1")
    assert got.denied, got.reason[:300]


def test_a_git_write_counts_when_the_commits_repository_cannot_be_named(wrepo):
    """The commit's repository unknown (it is not on disk when the hook runs) is no proof the writer's differs, so the
    writer's deny names the step that serves it: the add in its own call."""
    got = bash("git -C gone add a.txt && git -C gone commit -q -m x", wrepo, session_id="s1")
    assert got.denied and "git add" in got.reason, got.reason[:300]


@pytest.fixture(scope="module")
def hooked(tmp_path_factory):
    """`wrepo`'s shape with `core.hooksPath=.claude/githooks` and this checkout's commit-time entry in place."""
    repo = make_repo(tmp_path_factory.mktemp("hooked"))
    write(repo, "a.txt", "a\n")
    (repo / "sub").mkdir()
    plant_entry(repo)
    return repo


# `git stash` also rewrites the work tree, where the commit-time entry lives (round 6).
@pytest.mark.parametrize("command", [c for c in W_DENY if "merge --continue" not in c])
def test_an_index_write_before_a_hooked_commit_allows(hooked, command):
    assert bash(command, hooked, session_id="s1").kind == "allow"


@pytest.fixture
def merging(tmp_path):
    """`hooked`'s shape with a merge in progress: `commit-msg` is installed, but its check returns early while
    `MERGE_HEAD` exists, so it re-checks nothing for the commit that closes the merge."""
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    plant_entry(repo)
    write(repo, ".git/MERGE_HEAD", g(repo, "rev-parse", "HEAD"))
    return repo


@pytest.mark.parametrize("command", ["git add a.txt && git merge --continue", "git add a.txt && git commit -q -m x"])
def test_an_index_write_before_the_commit_that_closes_a_merge_denies_even_when_hooked(merging, command):
    """The reason is "narrowed to what git's commit-msg hook cannot re-check", and the hook skips a merge."""
    got = bash(command, merging, session_id="s1")
    assert got.denied, got.reason


@pytest.mark.parametrize("command", [
    "git add a.txt && git commit -n -m x", "git add a.txt && git commit --no-verify -q -m x",
    "git add a.txt && git commit -qnm x", "git add a.txt && git -c core.hooksPath=/dev/null commit -q -m x",
    "git stash && git cherry-pick --continue --no-verify",
])
def test_an_index_write_before_a_commit_that_skips_the_hook_denies(hooked, command):
    got = bash(command, hooked, session_id="s1")
    assert got.denied, got.reason


def test_a_head_move_before_an_amend_denies_even_when_hooked(hooked):
    """The commit-msg entry re-runs the stage-record and peer-revert checks, not the amend check, which read HEAD
    before the command moved it. The deny is the same-call index-write rule's: it names the earlier `git reset`."""
    got = bash("git reset -q --soft HEAD && git commit --amend -q -m x", hooked, session_id="s1")
    assert got.denied and "`git reset`" in got.reason, got.reason


# The port's hook re-ran only the stage-record and peer-revert checks (5ef496e `githooks/commit-msg`), so a lane still
# carrying it would let the add's content past every other commit judge.
OLDER_HOOK = """#!/bin/sh
root=$(git rev-parse --show-toplevel) || exit 1
exec python3 "$root/.claude/hooks/dangerous_shell_guard.py" --commit-msg "$1"
"""


@pytest.mark.parametrize("change", ["an older commit-msg hook", "another dispatcher", "a commit judge missing"])
def test_an_index_write_before_a_commit_whose_hook_is_not_this_harnesss_denies(tmp_path, change):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    plant_entry(repo)
    if change == "an older commit-msg hook":
        write(repo, ".claude/githooks/commit-msg", OLDER_HOOK)
    elif change == "another dispatcher":
        path = Path(repo, ".claude", "hooks", "pre_bash_dispatch.py")
        path.write_bytes(path.read_bytes() + b"\n# a lane's own edit\n")
    else:
        present = [n for n in commit_judges() if Path(repo, ".claude", "hooks", n + ".py").is_file()]
        os.remove(Path(repo, ".claude", "hooks", present[0] + ".py"))
    got = bash("git add a.txt && git commit -q -m x", repo, session_id="s1")
    assert got.denied and "commit-time entry" in got.reason, got.reason


@pytest.mark.parametrize("command", [
    "git add a.txt && git cherry-pick --continue", "git add a.txt && git revert --continue",
    "git add a.txt && git rebase --continue", "git add a.txt && git am --continue",
])
def test_an_index_write_before_a_continue_git_runs_no_commit_msg_hook_for_denies(hooked, command):
    """git runs commit-msg for `git commit` and `git merge` only (githooks(5)), and `commit_time` passes a merge."""
    got = bash(command, hooked, session_id="s1")
    assert got.denied, got.reason


def test_a_hooks_path_without_the_commit_msg_hook_denies(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    g(repo, "config", "core.hooksPath", ".claude/githooks")
    got = bash("git add a.txt && git commit -q -m x", repo, session_id="s1")
    assert got.denied, got.reason


@pytest.fixture
def probe_root(tmp_path, monkeypatch):
    root = tmp_path / "probe_root"
    for name in ("agy_harness_probe_1", "already_here", "second"):
        repo = root / name
        repo.mkdir(parents=True)
        g(repo, "init", "-q")
        write(repo, "AGENTS.md" if name.startswith("agy") else "f.txt", "prior run\n")
        g(repo, "add", "-A")
        g(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    monkeypatch.setenv("TEMP", posix(root))
    return root


def test_init_on_a_temp_named_repo_that_already_is_one_then_add_and_commit_allows(probe_root):
    command = ('P="$TEMP/agy_harness_probe_1"; mkdir "$P" && mkdir -p "$P/.agents"; cd "$P"; git init -q; '
               'printf "%s\\n" probe > AGENTS.md; git add -A; git -c user.email=t@t -c user.name=t commit -qm probe')
    assert bash(command, probe_root / "agy_harness_probe_1").kind == "allow"


@pytest.mark.parametrize("command,token", [
    ('P="$TEMP/already_here"; cd "$P"; git add -A; git -c user.email=t@t -c user.name=t commit -qm x',
     "earlier in this command"),
    # `git init` writes no path outside its git directory (the write grammar proves it), so the second `cd` is
    # certain, the add's repository is proved, and the same-command index-write rule denies.
    ('P="$TEMP/already_here"; Q="$TEMP/second"; cd "$P"; git init -q; cd "$Q"; git add -A; '
     'git -c user.email=t@t -c user.name=t commit -qm x', "earlier in this command"),
    ('git -C "$UNSET_DIR" add f; git -C "$UNSET_DIR" commit -F msg', "git -C"),
])
def test_writes_into_a_repo_the_command_never_creates_deny(probe_root, command, token):
    got = bash(command, probe_root / "already_here")
    assert got.denied and token in got.reason


# A call whose repository the parser cannot prove (an unexpanded `-C`, a call behind env or xargs) carries no cwd, and a
# member that runs git for it reads the hook process's own repository: a consumer's, in every bootstrapped profile lane.
# The floor's answer is its own, whichever repository the process runs in.
LOCK = json.dumps({"schema": 2, "synced_commit": "0" * 40, "files": {}}) + "\n"


@pytest.mark.parametrize("process_repo", ["no lock", "holds baseline.lock.json"])
@pytest.mark.parametrize("command", [
    'git -C "$UNSET_DIR" add f; git -C "$UNSET_DIR" commit -F msg', "git -C $UNSET commit -F msg",
    "printf f | xargs git commit -F msg", "env GIT_AUTHOR_NAME=x git commit -F msg",
])
def test_an_unproved_commit_target_denies_whichever_repository_the_hook_process_runs_in(
        tmp_path, monkeypatch, command, process_repo):
    files = (("README.md", "seed\n"),) + ((".claude/baseline.lock.json", LOCK),) * (process_repo != "no lock")
    monkeypatch.chdir(seed_repo(tmp_path / "hook_process", files))
    got = bash(command, make_repo(tmp_path, "target"))
    assert got.denied and "git -C" in got.reason, got.reason


# Each cause of an unproved target gets its own deny (the call's cwd is None for three reasons), and the next step it
# names is the one that serves the guard: the repository named by an absolute `-C`.
UNPROVED_CAUSES = {
    "cwd": "python3 -c 1 ; cd {repo} ; git stash push -- f",
    "cwd_relative": "source ./e.sh; git -C sub stash push -- f",
    "chdir": 'git -C "$UNSET_DIR" stash push -- f',
    "wrapper": "env GIT_AUTHOR_NAME=x git stash push -- f",
}


def test_each_cause_of_an_unproved_target_has_its_own_deny(tmp_path):
    repo = posix(make_repo(tmp_path, "target"))
    got = {name: bash(command.format(repo=repo), tmp_path) for name, command in UNPROVED_CAUSES.items()}
    assert all(d.denied and "git -C" in d.reason for d in got.values()), got
    assert len({d.reason for d in got.values()}) == 3
    # A literal relative `-C` after an unreadable command has no `$`: its cause is the unknown shell directory.
    assert got["cwd_relative"].reason == got["cwd"].reason, got["cwd_relative"].reason


def test_a_pathspec_that_reads_as_a_held_value_outside_the_repository_denies(tmp_path):
    """The shell passes `$X/f` as one held path outside the repository; an unread pathspec keeps the pass."""
    repo = make_repo(tmp_path, "target")
    write(repo, "a.txt")
    g(repo, "add", "a.txt")
    outside = posix(tmp_path / "elsewhere")
    assert bash('X=%s; git commit -q -m x -- "$X/a.txt"' % outside, repo).denied
    assert bash('X=%s; git commit -q -m x -- "$X/a.txt"' % posix(repo), repo).kind == "allow"
    assert bash('git commit -q -m x -- "$f"', repo).kind == "allow"


def test_the_step_a_wrapper_deny_names_allows_when_followed(tmp_path):
    """A git call behind a wrapper is opaque whatever its `-C`; the step is to drop the wrapper and run the call
    directly, so the same call without it allows."""
    repo = posix(make_repo(tmp_path, "target"))
    assert bash("env GIT_AUTHOR_NAME=x git -C %s stash push -- f" % repo, tmp_path).denied
    assert bash("git -C %s stash push -- f" % repo, tmp_path).kind == "allow"


@pytest.mark.parametrize("command", [
    "python3 -c 1 ; cd {repo} && git stash push -- f", "python3 -c 1 ; git -C {repo} stash push -- f",
])
def test_an_unread_command_before_the_directory_is_named_allows_when_the_call_proves_its_repository(tmp_path, command):
    repo = posix(make_repo(tmp_path, "target"))
    assert bash(command.format(repo=repo), tmp_path).kind == "allow"


@pytest.mark.parametrize("sub", ["merge", "cherry-pick"])
def test_a_ref_a_loop_sets_denies_naming_the_variable_and_one_call_per_ref(tmp_path, sub):
    repo = make_repo(tmp_path, "target")
    got = bash("for b in side other; do git %s $b; done" % sub, repo)
    assert got.denied and "$b" in got.reason, got.reason


# --- an index the floor cannot read -----------------------------------------------------------------------
@pytest.fixture
def g1(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    built = repo / "built.index"
    alt(repo, built, "read-tree", "HEAD")
    alt(repo, built, "add", "a.txt")
    return repo, posix(built)


# In v1's chain `baseline_classification_guard` judges a commit before `dangerous_shell_guard` and denies an index that
# does not exist first, with its own text; the rows assert the deny and the words both texts carry.
@pytest.mark.parametrize("command,tokens", [
    ('IDX="$PWD/alt.index" && GIT_INDEX_FILE="$IDX" git commit -F msg', ("GIT_INDEX_FILE", "does not exist")),
    ('export GIT_INDEX_FILE="$PWD/alt.index" && git commit -F msg', ("does not exist",)),
    ("GIT_INDEX_FILE={missing} git commit -F msg", ("does not exist", "build the index in an earlier call")),
])
def test_g1_unreadable_index_denies(g1, command, tokens):
    repo, _ = g1
    got = bash(command.format(missing=posix(repo / "not_built.index")), repo)
    assert got.denied and all(t in got.reason for t in tokens), got.reason


# Every builtin that exports or un-exports a name counts as `export` and `unset` do. A declaration builtin takes the
# export flag as `-x` (`-gx` and `-xr` too); a name or flag the walk cannot read leaves the exported state unknown.
@pytest.mark.parametrize("builtin", ["declare -x", "declare -gx", "declare -xr", "typeset -x", "local -x"])
def test_g1_a_declaration_builtin_exports_the_index_as_export_does(g1, builtin):
    """The walk holds an `export` value only; a declaration's value is no value it holds, so the commit denies as
    unprovable (the deny `export` reaches only for an index it cannot read)."""
    repo, _ = g1
    got = bash(builtin + ' GIT_INDEX_FILE="$PWD/alt.index" && git commit -F msg', repo)
    assert got.denied and "GIT_INDEX_FILE" in got.reason, got.reason


@pytest.mark.parametrize("command", [
    'n=GIT_INDEX_FILE; export $n="$PWD/alt.index" && git commit -F msg',
    'f=-x; declare $f GIT_INDEX_FILE="$PWD/alt.index" && git commit -F msg',
    # VC10: an unread setter leaves every later value unknown, the directory included, so the call names its repo.
    'unset $PE_UNSET_NAME; git -C {repo} commit -F msg',
    'readonly $PE_UNSET_NAME=1; git -C {repo} commit -F msg',
])
def test_g1_a_name_or_flag_the_walk_cannot_read_leaves_the_index_unprovable(g1, command, monkeypatch):
    monkeypatch.delenv("PE_UNSET_NAME", raising=False)
    repo, _ = g1
    got = bash(command.replace("{repo}", shlex.quote(posix(repo))), repo)
    assert got.denied and "GIT_INDEX_FILE" in got.reason, got.reason


@pytest.mark.parametrize("off", ["export -n GIT_INDEX_FILE", "declare +x GIT_INDEX_FILE", "typeset +x GIT_INDEX_FILE"])
def test_g1_an_unexport_is_read_the_same_whatever_builtin_spells_it(g1, off):
    """The index is exported, then un-exported: the commit reads the default index, whichever builtin did it."""
    repo, _ = g1
    exported = 'export GIT_INDEX_FILE="$PWD/alt.index"; %s; git commit -F msg'
    assert bash(exported % off, repo).kind == bash(exported % "unset GIT_INDEX_FILE", repo).kind


def test_g1_built_index_is_judged_and_allowed(g1):
    repo, built = g1
    msys = "/" + built[0].lower() + built[2:] if built[1] == ":" else built
    with same_state():
        for command in ("GIT_INDEX_FILE=%s git commit -F msg" % built,
                        'IDX=%s && GIT_INDEX_FILE="$IDX" git commit -F msg' % built,
                        "GIT_INDEX_FILE=%s git commit -F msg" % msys):
            assert bash(command, repo).kind == "allow", command


# --- a stale index reverting a peer's blob ----------------------------------------------------------------
def test_g2_temp_index_from_an_older_head(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "peer.txt", "v1\n")
    g(repo, "add", "peer.txt")
    g(repo, "commit", "-q", "-m", "v1")
    stale = repo / "stale.index"
    alt(repo, stale, "read-tree", "HEAD")
    write(repo, "peer.txt", "v2\n")
    g(repo, "commit", "-q", "-am", "v2")
    write(repo, "mine.txt", "mine\n")
    alt(repo, stale, "add", "mine.txt")
    s = posix(stale)
    with same_state():
        for command in ("GIT_INDEX_FILE=%s git commit -F msg" % s,
                        'cd "%s" && GIT_INDEX_FILE=%s git commit -F msg 2>&1 | tail -4' % (repo, s),
                        "GIT_INDEX_FILE=%s git commit -F msg > out.log" % s):
            got = bash(command, repo)
            assert got.denied and "peer.txt" in got.reason, command
    write(repo, "peer.txt", "v2\nuncommitted\n")
    got = bash("GIT_INDEX_FILE=%s git commit -F msg" % s, repo)
    assert got.denied and "peer.txt" in got.reason
    write(repo, "peer.txt", "v2\n")
    fresh = repo / "fresh.index"
    alt(repo, fresh, "read-tree", "HEAD")
    alt(repo, fresh, "add", "mine.txt")
    assert bash("GIT_INDEX_FILE=%s git commit -F msg" % posix(fresh), repo).kind == "allow"


def test_g2_head_based_blob_beside_a_peers_unstaged_hunk_allows(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "f.txt", "base\n")
    g(repo, "add", "f.txt")
    g(repo, "commit", "-q", "-m", "base")
    write(repo, "f.txt", "base\nmine\npeer\n")
    g(repo, "update-index", "--cacheinfo", "100644,%s,f.txt" % hash_blob(repo, "base\nmine\n"))
    assert bash("git commit -F msg", repo).kind == "allow"


def test_g2_default_index_staging_old_content(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "g.txt", "one\n")
    g(repo, "add", "g.txt")
    g(repo, "commit", "-q", "-m", "one")
    g(repo, "update-index", "--cacheinfo", "100644,%s,g.txt" % hash_blob(repo, "zero\n"))
    got = bash("git commit -F msg", repo)
    assert got.denied and "g.txt" in got.reason
    assert bash("git commit -F msg -- g.txt", repo).kind == "allow"


def test_g2_temp_index_re_adding_a_peer_deleted_file(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "gone.txt", "old\n")
    g(repo, "add", "gone.txt")
    g(repo, "commit", "-q", "-m", "add gone")
    stale = repo / "stale.index"
    alt(repo, stale, "read-tree", "HEAD")
    g(repo, "rm", "-q", "gone.txt")
    g(repo, "commit", "-q", "-m", "peer deletes gone")
    got = bash("GIT_INDEX_FILE=%s git commit -F msg" % posix(stale), repo)
    assert got.denied and "gone.txt" in got.reason


@pytest.mark.parametrize("trailer,kind", [("Claude-Session: https://claude.ai/code/session_OWN", "allow"),
                                          ("Claude-Session: https://claude.ai/code/session_PEER", "deny")])
def test_g2_restoring_a_blob_by_commit_trailer(tmp_path, monkeypatch, trailer, kind):
    home = tmp_path / "home"
    (home / ".claude" / "sessions").mkdir(parents=True)
    (home / ".claude" / "sessions" / "1.json").write_text(
        json.dumps({"pid": 1, "sessionId": "s1", "bridgeSessionId": "session_OWN"}), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    repo = make_repo(tmp_path)
    write(repo, "m.txt", "base\n")
    g(repo, "add", "m.txt")
    g(repo, "commit", "-q", "-m", "base")
    base = g(repo, "rev-parse", "HEAD:m.txt").strip()
    write(repo, "m.txt", "base\nadded\n")
    g(repo, "commit", "-q", "-am", "add a line\n\n" + trailer)
    write(repo, "m.txt", "base\nadded\npeer edit\n")
    g(repo, "update-index", "--cacheinfo", "100644,%s,m.txt" % base)
    got = bash("git commit -F msg", repo, session_id="s1")
    assert got.kind == kind
    if kind == "deny":
        assert "m.txt" in got.reason


@pytest.mark.parametrize("side_tip,kind", [("A\n", "allow"), ("C\n", "deny")])
def test_g2_merge_staging_a_parents_blob(tmp_path, side_tip, kind):
    repo = make_repo(tmp_path)
    write(repo, "h.txt", "A\n")
    g(repo, "add", "h.txt")
    g(repo, "commit", "-q", "-m", "A")
    g(repo, "checkout", "-q", "-b", "side")
    write(repo, "h.txt", "B\n")
    g(repo, "commit", "-q", "-am", "A to B")
    g(repo, "branch", "branch")
    write(repo, "h.txt", side_tip)
    g(repo, "commit", "-q", "-am", "side tip")
    g(repo, "checkout", "-q", "branch")
    write(repo, "other.txt", "x\n")
    g(repo, "add", "other.txt")
    g(repo, "commit", "-q", "-m", "branch work")
    subprocess.run(["git", "merge", "--no-commit", "--no-ff", "side"], cwd=str(repo), capture_output=True)
    if side_tip == "C\n":
        g(repo, "update-index", "--cacheinfo", "100644,%s,h.txt" % g(repo, "rev-parse", "HEAD~2:h.txt").strip())
    got = bash("git commit -F msg", repo)
    assert got.kind == kind
    if kind == "deny":
        assert "h.txt" in got.reason


@pytest.mark.parametrize("step", [["rm", "-q", "--cached", "README.md"], ["update-index", "--chmod=+x", "README.md"]])
def test_g2_untrack_and_mode_only_change_are_no_revert(tmp_path, step):
    repo = make_repo(tmp_path)
    g(repo, *step)
    assert bash("git commit -F msg", repo).kind == "allow"


# --- a private index over a moved stage base ---------------------------------------------------------------
def private_index(repo, name, base):
    index = repo / ".git" / ("index-" + name)
    alt(repo, index, "read-tree", base)
    Path(str(index) + ".paths.json").write_text(
        json.dumps({"name": name, "base_head": base, "index": "index-" + name, "paths": {}}), encoding="utf-8")
    return index


@pytest.mark.parametrize("peer", ["add", "modify", "delete"])
def test_g3_private_index_over_a_moved_base_denies(tmp_path, peer):
    repo = make_repo(tmp_path)
    write(repo, "peer.txt", "v1\n")
    g(repo, "add", "peer.txt")
    g(repo, "commit", "-q", "-m", "v1")
    base = g(repo, "rev-parse", "HEAD").strip()
    index = private_index(repo, "mine", base)
    if peer == "add":
        write(repo, "added.txt", "peer\n")
        g(repo, "add", "added.txt")
    elif peer == "modify":
        write(repo, "peer.txt", "v2\n")
        g(repo, "add", "peer.txt")
    else:
        g(repo, "rm", "-q", "peer.txt")
    g(repo, "commit", "-q", "-m", "peer " + peer)
    write(repo, "mine.txt", "mine\n")
    alt(repo, index, "add", "mine.txt")
    got = bash("GIT_INDEX_FILE=%s git commit -F msg" % posix(index), repo)
    assert got.denied and "index_commit" in got.reason and base[:9] in got.reason


def test_g3_current_base_allows_and_an_unreadable_record_denies(tmp_path):
    repo = make_repo(tmp_path)
    index = private_index(repo, "fresh", g(repo, "rev-parse", "HEAD").strip())
    write(repo, "mine.txt", "mine\n")
    alt(repo, index, "add", "mine.txt")
    assert bash("GIT_INDEX_FILE=%s git commit -F msg" % posix(index), repo).kind == "allow"
    Path(str(index) + ".paths.json").write_text("{not json", encoding="utf-8")
    got = bash("GIT_INDEX_FILE=%s git commit -F msg" % posix(index), repo)
    assert got.denied and "index_commit" in got.reason


# --- S: staged-blob shapes that publish no loss ---------------------------------------------------------------
def test_staged_blob_shapes_allow(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, ".claude/hooks/x.py", "x = 1\n")
    write(repo, ".claude/tests/test_x_ok.py", "print('ok')\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", "hook")
    write(repo, ".claude/hooks/x.py", "x = 2\n")
    g(repo, "add", ".claude/hooks/x.py")
    write(repo, ".claude/hooks/x.py", "x = 2\npeer = 1\n")
    with same_state():
        for command in ("git commit -F msg", "git commit -F msg -- .claude/hooks/x.py", "git commit -a -F msg"):
            assert bash(command, repo).kind == "allow", command
    write(repo, "spec.txt", ".claude/hooks/x.py\n")
    assert bash("git commit -i -F msg --pathspec-from-file=spec.txt", repo).kind == "allow"
    private = repo / "private.idx"
    alt(repo, private, "read-tree", "HEAD")
    alt(repo, private, "update-index", "--cacheinfo", "100644,%s,.claude/hooks/x.py" % hash_blob(repo, "x = 3\n"))
    assert bash('GIT_INDEX_FILE="%s" git commit -F msg' % posix(private), repo).kind == "allow"


# --- M: must-allow operations ------------------------------------------------------------------------------------
@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    repo.mkdir()
    g(repo, "init", "-q", "-b", "trunk")
    for k, v in (("user.email", "t@t.example"), ("user.name", "t"), ("commit.gpgsign", "false")):
        g(repo, "config", k, v)
    write(repo, "README.md", "seed\n")
    write(repo, ".gitignore", ".claude/tests/\n.claude/cache/\n.claude/logs/\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", "base")
    g(repo, "checkout", "-q", "-b", "feature")
    write(repo, "notes/merged.txt", "merged from feature\n")
    for rel in (".claude/tests/test_present_only_here.py", ".claude/cache/present_only_here.txt",
                ".claude/logs/harness_tests_stamp.json"):
        write(repo, rel, "{}\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", "feature")
    g(repo, "checkout", "-q", "trunk")
    return repo


def test_must_allow_merge_in_a_fresh_worktree(origin, tmp_path):
    wt = tmp_path / "merge_wt"
    g(origin, "worktree", "add", "-q", "--detach", str(wt), "trunk")
    assert bash("git merge feature", wt).kind == "allow"


def test_must_allow_the_commit_closing_a_merge_and_merge_continue(origin, tmp_path):
    wt = tmp_path / "close_wt"
    g(origin, "worktree", "add", "-q", "--detach", str(wt), "trunk")
    g(wt, "merge", "-q", "--no-commit", "--no-ff", "feature")
    assert bash("git commit -q -F m", wt).kind == "allow"
    assert bash("git merge --continue", wt).kind == "allow"


def test_must_allow_a_commit_in_a_fresh_clone_lacking_ignored_inputs(origin, tmp_path):
    clone = tmp_path / "clone"
    g(tmp_path, "clone", "-q", str(origin), str(clone))
    write(clone, "README.md", "seed\nedited in a fresh clone\n")
    g(clone, "add", "README.md")
    assert bash("git commit -q -F m", clone).kind == "allow"


def _conflict(tmp_path, verb):
    repo = make_repo(tmp_path)
    write(repo, ".claude/hooks/h.py", "h = 0\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", "base hook")
    g(repo, "checkout", "-q", "-b", "upstream")
    write(repo, ".claude/hooks/h.py", "h = 2  # upstream\n")
    g(repo, "commit", "-q", "-am", "upstream")
    g(repo, "checkout", "-q", "-")
    write(repo, ".claude/hooks/h.py", "h = 1  # work\n")
    g(repo, "commit", "-q", "-am", "work")
    subprocess.run(["git", verb, "-q", "upstream"], cwd=str(repo), capture_output=True)
    side = "--theirs" if verb == "merge" else "--ours"
    g(repo, "checkout", side, "--", ".claude/hooks/h.py")
    g(repo, "add", ".claude/hooks/h.py")
    return repo


@pytest.mark.parametrize("verb", ["merge", "rebase"])
def test_must_allow_continue_after_a_conflict_resolved_to_one_side(tmp_path, verb):
    assert bash("git %s --continue" % verb, _conflict(tmp_path, verb)).kind == "allow"


def test_must_allow_a_bare_am_of_a_missing_patch(tmp_path):
    assert bash("git am missing.mbox", make_repo(tmp_path)).kind == "allow"


def test_a_commit_in_an_unresolvable_repository_denies(tmp_path):
    """The second consumer's row: `git -C $UNSET commit` cannot be judged (v1 denied it at the scope check; v2 at the
    unproved-target check, the same deny)."""
    assert bash("git -C $UNSET commit -F msg", make_repo(tmp_path)).denied


# --- the harness push close -------------------------------------------------
@pytest.fixture(scope="module")
def pushrepo(tmp_path_factory):
    """A clone of a bare origin on `main`, one harness commit (`.claude/hooks/x.py`) ahead; returns (repo, base)."""
    tmp = tmp_path_factory.mktemp("push")
    origin, repo = tmp / "origin.git", tmp / "repo"
    g(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
    g(tmp, "clone", "-q", str(origin), str(repo))
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        g(repo, "config", key, value)
    write(repo, "README.md", "base\n")
    g(repo, "add", "README.md")
    g(repo, "commit", "-q", "-m", "base")
    g(repo, "push", "-q", "origin", "HEAD:main")
    base = g(repo, "rev-parse", "HEAD").strip()
    write(repo, ".claude/hooks/x.py", "X = 1\n")
    g(repo, "add", ".claude/hooks/x.py")
    g(repo, "commit", "-q", "-m", "harness change")
    return repo, base


@pytest.fixture
def adapted(tmp_path, monkeypatch):
    """Plant the project's `adaptation.json` the floor reads (`_delete_rule.project_data`); no close is stored."""
    import _delete_rule

    def plant(seed):
        root = tmp_path / "adapted"
        target = root / ".claude" / "skills" / "project_subsystems" / "adaptation.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(seed), encoding="utf-8")
        monkeypatch.setattr(_delete_rule, "PROJECT_ROOT", root)
    monkeypatch.setenv("HARNESS_TEST_STAMP", str(tmp_path / "no_close_stamp.json"))
    return plant


LAND = {"land_prefix": "land/"}
DECLARED = {"land_prefix": "land/", "main_check": ".github/workflows/main_check.yml"}
ZERO = "0" * 40
P_ROWS = [
    # (adaptation seed, push operands, expected kind, a token the deny names)
    ({}, "origin HEAD:main", "deny", "harness_tests.py --close"),
    (LAND, "origin HEAD:main", "deny", "git push --recurse-submodules=check origin HEAD:land/<"),
    (LAND, "origin HEAD:land/abcd1234", "allow", None),
    (LAND, "origin HEAD:refs/heads/land/abcd1234", "allow", None),
    (LAND, "origin HEAD:feature/x", "deny", "BLOCKED harness push"),
    (LAND, "origin $c:refs/heads/main", "deny", "literal hash or ref"),
    ({}, "origin HEAD:land/abcd1234", "deny", "--close"),
    ({"land_prefix": "ship/"}, "origin HEAD:ship/abcd1234", "allow", None),
    ({"land_prefix": "ship/"}, "origin HEAD:land/abcd1234", "deny", "BLOCKED harness push"),
    (DECLARED, "origin HEAD:main", "allow", None),
    (DECLARED, "origin HEAD:feature/x", "allow", None),
    (DECLARED, "origin HEAD:land/abcd1234", "allow", None),
    (DECLARED, "origin $c:refs/heads/main", "deny", "`$c`"),
    ({"main_check": ".github/workflows/main_check.yml"}, "origin HEAD:main", "allow", None),
    ({"land_prefix": "land/", "main_check": ["x"]}, "origin HEAD:main", "deny", "BLOCKED harness push"),
    ({"land_prefix": "land/", "main_check": ""}, "origin HEAD:main", "deny", "BLOCKED harness push"),
    ({}, "--dry-run origin HEAD:main", "allow", None),
    ({}, "origin BASE:main", "allow", None),
    ({}, "origin %s:main" % ZERO, "deny", "cannot resolve push source"),
    ({}, "origin HEAD:refs/heads/feature/x", "deny", "BLOCKED harness push"),
    # a value given as the next word is no remote and no refspec, however its option is spelled
    (DECLARED, "--recurse-submodules on-demand origin HEAD:main", "allow", None),
    (DECLARED, "-qo ci.skip origin HEAD:main", "allow", None),
    (DECLARED, "--push-opt ci.skip origin HEAD:main", "allow", None),
]


@pytest.mark.parametrize("seed,operands,kind,token", P_ROWS)
def test_the_harness_push_close(pushrepo, adapted, seed, operands, kind, token):
    repo, base = pushrepo
    adapted(seed)
    got = bash("git push " + operands.replace("BASE", base), repo, session_id="s1")
    assert got.kind == kind and (token is None or token in got.reason), (got.kind, got.reason[:300])


def test_a_push_from_a_repository_the_same_command_creates_is_not_checked(tmp_path, adapted):
    """`cd <new>/w && git push ...` names a repository that does not exist when the guard runs, so there is no
    harness checkout to close; the command's own `git init` proves it holds only this command's commits."""
    adapted({"land_prefix": "land/"})
    command = ("cd %s && rm -rf exp && mkdir exp && cd exp && git init -q --bare origin.git && "
               "git init -q -b main w && cd w && git commit -q --allow-empty -m one && "
               "git remote add origin ../origin.git && git push -q origin main"
               % shlex.quote(str(tmp_path)))
    got = bash(command, tmp_path, session_id="s1")
    assert got.kind == "allow", got.reason[:300]


# --- a pathspec the shell expands --------------------------------------------------------
@pytest.fixture(scope="module")
def expanded(tmp_path_factory):
    repo = seed_repo(Path(tmp_path_factory.mktemp("v15"), "repo"), (("a.txt", "a\n"), ("b.txt", "b\n")))
    write(repo, "a.txt", "a changed\n")
    write(repo, "b.txt", "b changed\n")
    return repo


@pytest.mark.parametrize("command", [
    "git commit -q -m x -- $(git diff --name-only)", "git commit -q -m x -- `git diff --name-only`",
    'FILES="a.txt b.txt"; git commit -q -m x -- $FILES', "git commit -q -m x -- a.txt b.txt",
])
def test_a_pathspec_the_shell_expands_inside_the_repository_allows_as_in_v1(expanded, command):
    got = bash(command, expanded, session_id="s1")
    assert got.kind == "allow", got.reason[:300]


def test_a_pathspec_naming_a_list_outside_the_repository_denies_as_in_v1_26a(expanded):
    got = bash("git commit -q -m m -- $(cat ../outside_paths.txt)", expanded, session_id="s1")
    assert got.denied and "$" in got.reason and "--pathspec-from-file" in got.reason, got.reason[:300]


def test_an_unread_pathspec_file_denies_naming_its_word(tmp_path):
    """F23: an attached `--pathspec-from-file=$F` loses the flag with its unread word, so the guard read the index
    and allowed; the deny tests the source spelling of the word and names it. A held file path still allows."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    write(repo, "paths.txt", "a.txt\n")
    got = bash("git commit -q -m m --pathspec-from-file=$UNSET", repo, session_id="s1")
    assert got.denied and "--pathspec-from-file" in got.reason and "$UNSET" in got.reason, got.reason[:300]
    assert bash("P=paths.txt; git commit -q -m m --pathspec-from-file=$P", repo, session_id="s1").kind == "allow"


# --- The push close and an earlier git write in the same call ------------------------------------------------
# A push is outside the same-call rule; the close, where it runs, reads an earlier git write in the push's repository
# as moving the refs it proved.


@pytest.fixture
def closed_push(pushrepo, adapted):
    """The push repository with a stored green close proving its current HEAD, its outgoing base and its paths."""
    repo, base = pushrepo
    adapted({})
    head = g(repo, "rev-parse", "HEAD").strip()
    close = {"verdict": "green", "head": head, "base": base, "red": [], "paths": [".claude/hooks/x.py"]}
    Path(os.environ["HARNESS_TEST_STAMP"]).write_text(json.dumps({"close": close}), encoding="utf-8")
    return repo, head, base


def test_a_push_the_close_proved_is_approved(closed_push):
    """The control every close reader is decided against: the stored close proves this push's commit, base and
    paths, and no earlier command of the call can move them."""
    repo, _head, _base = closed_push
    assert bash("git push origin main", repo, session_id="s1").kind == "allow"
    assert bash("git push origin HEAD:main", repo, session_id="s1").kind == "allow"


def test_a_commit_before_a_push_loses_the_proved_approval(closed_push):
    """A git write before a push moves what the close proved: the close proved the pre-commit HEAD, and the push that runs after the same call's commit
    publishes a commit no close proved. The reader takes the path it takes with no stored close."""
    repo, _head, _base = closed_push
    got = bash("git commit -q --allow-empty -m y && git push origin main", repo, session_id="s1")
    assert got.denied and "`git commit`" in got.reason and "own Bash call" in got.reason, got.reason[:300]
    assert "harness_tests.py --close" not in got.reason, "the close is stored: running it again cannot clear this deny"


def test_a_fetch_before_a_push_loses_the_proved_approval(closed_push):
    """A git write before a push moves what the close proved: the close's base is the upstream ref read when the hook runs, and a fetch in the same call moves
    the upstream before git pushes, so the range the close covers is not the one outgoing."""
    repo, _head, _base = closed_push
    got = bash("git fetch -q origin && git push origin main", repo, session_id="s1")
    assert got.denied and "`git fetch`" in got.reason and "own Bash call" in got.reason, got.reason[:300]
    assert "harness_tests.py --close" not in got.reason, "the close is stored: running it again cannot clear this deny"


def test_an_earlier_write_before_a_push_with_no_stored_close_names_the_write_and_the_close(pushrepo, adapted):
    """The close step is named only where no close is stored; the earlier write is named either way."""
    repo, _base = pushrepo
    adapted({})
    got = bash("git commit -q --allow-empty -m y && git push origin main", repo, session_id="s1")
    assert got.denied and "`git commit`" in got.reason and "harness_tests.py --close" in got.reason, got.reason[:400]


def test_a_write_after_the_push_keeps_the_proved_approval(closed_push):
    """A command after the push cannot change what the push sends: the close still covers it. (A commit there is
    the rule's: the push is an earlier git write before a commit this repository's hook does not re-check.)"""
    repo, _head, _base = closed_push
    assert bash("git push origin main && git tag after-push", repo, session_id="s1").kind == "allow"
    assert bash("git push origin main && git commit -q --allow-empty -m y", repo, session_id="s1").denied


# --- One reading per call: the rule reads every git call the shell runs (round-2 F15, F18) ---------------------------
# A substitution's, a launched body's and a quoted subcommand's git write is the one git runs, and the hook waiver reads
# the configuration git sees, never the command's text.

def _moved_head(tmp_path):
    repo = make_repo(tmp_path)
    first = g(repo, "rev-parse", "HEAD").strip()
    g(repo, "commit", "-q", "--allow-empty", "-m", "second")
    return repo, first


@pytest.mark.parametrize("shape", [
    "X=$(git update-ref HEAD {first}); git -C {repo} commit -q -n -m x",  # F15: a substitution body moves HEAD
    "bash -c 'git update-ref HEAD {first}' && git commit -q -n -m x",  # F15: so does a launched body
    'git update-r""ef HEAD {first} && git commit -q -n -m x',      # F18: a quoted subcommand is the one git runs
])
def test_a_ref_move_the_walk_reads_before_an_unhooked_commit_denies(tmp_path, shape):
    repo, first = _moved_head(tmp_path)
    got = bash(shape.format(first=first, repo=posix(repo)), repo, session_id="s1")
    assert got.denied, got.reason[:300]


def test_the_hook_waiver_reads_the_configuration_git_sees(tmp_path):
    """Design point 5: a message naming `hookspath` overrides nothing, so a git write before a hooked commit keeps
    The allow; a `-c` override and an exported GIT_CONFIG_* pair change the hooks path git runs, so no entry
    re-checks the commit and the write denies."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "new.txt", "n\n")  # untracked, so the router folds no tracked add into the commit
    plant_entry(repo)
    add = "git add new.txt && "
    assert bash(add + 'git commit -q -m "hookspath note"', repo, session_id="s1").kind == "allow"
    exported = ("export GIT_CONFIG_COUNT=1; export GIT_CONFIG_KEY_0=core.hooksPath; "
                "export GIT_CONFIG_VALUE_0=elsewhere; ")
    got = bash(exported + add + "git commit -q -m y", repo, session_id="s1")
    assert got.denied, got.reason[:300]
    got = bash(add + "git -c core.hooksPath=elsewhere commit -q -m y", repo, session_id="s1")
    assert got.denied, got.reason[:300]


@pytest.mark.parametrize("prefix,kind", [
    # round-4 F5: the waiver reads the configuration environment git runs with, inline assignments included
    ("", "allow"),                                          # control: the hook's own global config names our hooks
    ("HOME={other} ", "deny"),                              # git reads another global config
    ("HOME={other}; ", "deny"),                             # an inherited name stays exported after a plain assignment
    ("export HOME={other}; ", "deny"),
    ("GIT_CONFIG_GLOBAL={other}/.gitconfig ", "deny"),
    ("FOO={other} ", "allow"),                              # a variable git does not read for its configuration
])
def test_the_hook_waiver_reads_the_config_environment_git_runs_with(tmp_path, monkeypatch, prefix, kind):
    home, other = tmp_path / "home", tmp_path / "other"
    for root, hooks in ((home, ".claude/githooks"), (other, "elsewhere")):
        write(root, ".gitconfig", "[core]\n\thooksPath = %s\n" % hooks)
    for name in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "FOO"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "new.txt", "n\n")
    plant_entry(repo)
    g(repo, "config", "--unset", "core.hooksPath")  # the hooks path comes from the global config alone
    shown, add = prefix.format(other=posix(other)), "git add new.txt && "
    # A `; ` prefix is an earlier statement; any other is the commit's own inline assignment.
    command = (shown + add if prefix.endswith("; ") else add + shown) + "git commit -q -m y"
    got = bash(command, repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


# --- One push parse: the range resolution's records are what every push reader reads (round-2 F2, F10) -------------
def _side_copy(pushrepo, tmp_path, configured=None):
    """A copy of the push repository standing on a branch `side` at main's commit, with `remote.origin.push`
    optionally configured: a push whose source is not the current branch."""
    import shutil
    repo, base = pushrepo
    copy = tmp_path / "repo"
    shutil.copytree(repo, copy, symlinks=True)
    g(copy, "checkout", "-q", "-b", "side")
    if configured:
        g(copy, "config", "remote.origin.push", configured)
    return copy, base


def test_a_close_for_a_configured_push_source_is_read_against_that_source(pushrepo, adapted, tmp_path):
    """F2 for the close reader: the stored close proved main's commit, the configured push sends main, and a same-call
    move of main sends a commit no close proved; with no move the close still covers the push."""
    copy, base = _side_copy(pushrepo, tmp_path, "refs/heads/main:refs/heads/main")
    adapted({})
    head = g(copy, "rev-parse", "main").strip()
    close = {"verdict": "green", "head": head, "base": base, "red": [], "paths": [".claude/hooks/x.py"]}
    Path(os.environ["HARNESS_TEST_STAMP"]).write_text(json.dumps({"close": close}), encoding="utf-8")
    assert bash("git push origin", copy, session_id="s1").kind == "allow"
    assert bash("git branch -f main %s && git push origin" % base, copy, session_id="s1").denied


@pytest.mark.parametrize("call,kind", [
    # a substitution body runs in a child shell, so it never moves the shell's directory (fx-wtfix); a work-tree
    # writer there may remove a path, so a `cd` after it may fail and leave the shell where it was
    ('cd "{repo}" && B=$(git hash-object -w a.txt) && git add a.txt', "allow"),
    ('cd "{repo}" && echo "n $(git rev-list --count HEAD)" && git add a.txt', "allow"),
    ('cd "{repo}" && X=$(git stash -q) && git add a.txt', "allow"),
    ('cd "{repo}" && X=$(python3 w.py) && git add a.txt', "allow"),
    ('X=$(python3 w.py); cd "{repo}"; git add a.txt', "deny"),
])
def test_a_git_read_in_a_substitution_keeps_the_directory_a_later_git_call_names(tmp_path, call, kind):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    got = bash(call.replace("{repo}", posix(repo)), tmp_path, session_id="s1")
    assert got.kind == kind, got.reason[:300]


# --- A launched call reads its launcher's environment (round-2 F3) ---------------------------------------------------


def _plain_home(tmp_path, monkeypatch):
    """The hook process's own home, with no git configuration of its own beyond what a case writes."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.mark.parametrize("launch", ["env HOME={home} bash -c 'git status'", "HOME={home} bash -c 'git status'"])
def test_a_launched_git_call_reads_its_launchers_environment(tmp_path, launch):
    """F3 at the launcher boundary: the child runs with the value its launcher gives it, never the hook process's."""
    import _git_commit as gc
    with gc.memoized():
        calls = gc.git_invocations(launch.format(home="/elsewhere"), str(tmp_path))
    assert len(calls) == 1 and calls[0].git_env.get("HOME") == "/elsewhere", [c.git_env for c in calls]


@pytest.mark.parametrize("launch,kind", [
    ("env HOME={other} bash -c 'git commit -q -m y'", "deny"),  # the child reads another global config
    ("env FOO={other} bash -c 'git commit -q -m y'", "allow"),  # control: a name git does not read
])
def test_the_hook_waiver_reads_a_launched_commits_environment(tmp_path, monkeypatch, launch, kind):
    home = _plain_home(tmp_path, monkeypatch)
    other = tmp_path / "other"
    write(home, ".gitconfig", "[core]\n\thooksPath = .claude/githooks\n")
    write(other, ".gitconfig", "[core]\n\thooksPath = elsewhere\n")
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "new.txt", "n\n")
    plant_entry(repo)
    g(repo, "config", "--unset", "core.hooksPath")
    got = bash("git add new.txt && " + launch.format(other=posix(other)), repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


# --- one same-call rule ------------------------------------------
# A commit git's commit-msg hook will not re-check runs with no other git write before it in the same call and
# repository. Every other same-call prediction is gone: a non-git program, a path write and a push are not the rule's.
@pytest.fixture
def tracked_hooked(tmp_path):
    """A repository whose tracked `a.txt` is modified, with this checkout's commit-time entry in place."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"), ("b.txt", "b\n")))
    write(repo, "a.txt", "a changed\n")
    plant_entry(repo)
    return repo


@pytest.mark.parametrize("command", [
    "git commit -q --allow-empty -m a && git commit -q --allow-empty -m b",       # an earlier commit counts
    "git update-ref refs/preserve/pre HEAD && git commit -q --allow-empty -m x",  # any ref write, named or not
    "git branch side && git commit -q --allow-empty -m x",
    "git -C . tag v9 && git commit -q --allow-empty -m x",
])
def test_the_rule_denies_a_git_write_before_a_commit_the_hook_will_not_recheck(tmp_path, command):
    repo = make_repo(tmp_path)
    got = bash(command, repo, session_id="s1")
    assert got.denied and "own Bash call" in got.reason, got.reason[:300]


def test_the_deny_names_every_earlier_write_of_the_call_once(tmp_path):
    """A guard with several unmet conditions names all of them, so the retry meets no second deny."""
    repo = make_repo(tmp_path)
    got = bash("git branch side && git tag v9 && git branch other && git commit -q --allow-empty -m x", repo,
               session_id="s1")
    assert got.denied and "`git branch`" in got.reason and "`git tag`" in got.reason, got.reason[:400]
    assert got.reason.count("`git branch`") == got.reason.count("`git tag`"), got.reason[:400]


def test_the_rule_denies_the_second_private_index_commit_that_would_revert_the_first(tmp_path):
    """Design §1's plant: two private indexes staged from one base, each committed with `-n`. Run in one call, the
    second commit undoes the first (observed), so the earlier commit is a write the rule counts."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "base\n"), ("b.txt", "base\n")))
    for name, rel in (("index-a", "a.txt"), ("index-b", "b.txt")):
        index = Path(repo, ".git", name)
        alt(repo, index, "read-tree", "HEAD")
        alt(repo, index, "update-index", "--cacheinfo", "100644,%s,%s" % (hash_blob(repo, rel + " changed\n"), rel))
        write(repo, rel, rel + " changed\n")  # each agent's own edit, so neither commit alone is stale
    r = posix(repo)
    first = "GIT_INDEX_FILE=%s/.git/index-a git -C %s commit -n -qm a" % (r, r)
    assert bash(first, tmp_path, session_id="s1").kind == "allow"  # control: one commit per call passes
    got = bash(first + " && GIT_INDEX_FILE=%s/.git/index-b git -C %s commit -n -qm b" % (r, r), tmp_path,
               session_id="s1")
    assert got.denied and "`git commit`" in got.reason, got.reason[:300]


@pytest.mark.parametrize("command", [
    "git status --short && git log -1 --oneline && git commit -q --allow-empty -m x",   # reads
    "git branch --list && git tag -l && git stash list && git commit -q --allow-empty -m x",
    "git config --get user.name && git add -n a.txt && git commit -q --allow-empty -m x",
    "git -C ../other add b.txt && git commit -q --allow-empty -m x",                     # another repository
    "git commit -q --allow-empty -m x && git add a.txt",                                 # after it in the text
    "cat README.md > notes.txt && git commit -q --allow-empty -m x",                     # not a git write
    "timeout 9 python3 w.py && git commit -q --allow-empty -m x",
])
def test_the_rule_allows_what_is_not_an_earlier_git_write_in_the_same_repository(tmp_path, command):
    repo = make_repo(tmp_path)
    seed_repo(tmp_path / "other", (("b.txt", "b\n"),))
    write(repo, "a.txt", "a\n")
    got = bash(command, repo, session_id="s1")
    assert got.kind == "allow", got.reason[:300]


@pytest.mark.parametrize("command", [
    "python3 tool.py && git commit -q -m x -- a.txt",                                    # a non-git program before a commit the hook re-checks
    "git commit -q -m x -- $(git status --short | awk '{print $2}')",                     # B11's recorded shape
    "git status --short | awk '{print $2}' > list.txt && git commit -q -m x -- a.txt",
    "git commit -q --allow-empty -m a && git commit -q -m b -- a.txt",
    "git apply --check p.diff; git revert --no-edit --no-commit HEAD; git commit -q -m x",  # a work-tree writer before a hooked commit
    "git update-ref refs/preserve/pre HEAD && git commit -q -m x -- a.txt",
])
def test_the_rule_allows_any_earlier_write_before_a_commit_the_hook_rechecks(tracked_hooked, command):
    got = bash(command, tracked_hooked, session_id="s1")
    assert got.kind == "allow", got.reason[:300]


@pytest.mark.parametrize("seed,command", [
    # a push judged in its own call gets the verdict it gets after a same-call write
    ("DECLARED", "git update-ref refs/heads/main BASE && git push origin main"),
    ("DECLARED", "git reset -q --soft BASE && git push origin HEAD:main"),
    ("DECLARED", "git fetch -q origin && git push origin main"),
    ("LAND", "python3 .claude/tools/baseline_sync.py check --strict && git push origin HEAD:land/abcd1234"),
])
def test_the_rule_allows_any_write_before_a_push(pushrepo, adapted, seed, command):
    repo, base = pushrepo
    adapted({"DECLARED": DECLARED, "LAND": LAND}[seed])
    got = bash(command.replace("BASE", base), repo, session_id="s1")
    assert got.kind == "allow", got.reason[:300]


def test_a_close_reads_an_earlier_git_write_in_its_repository_as_moving_what_it_proved(closed_push):
    """Where the push close runs (no `main_check`), an earlier git write in the push's repository leaves the push with
    no stored close, even for a full sha the close proved; a git read keeps it."""
    import dangerous_shell_guard as guard
    repo, head, _base = closed_push
    assert bash("git status --short && git push origin main", repo, session_id="s1").kind == "allow"
    got = bash("git commit -q --allow-empty -m y && git push origin %s:main" % head, repo, session_id="s1")
    assert got.denied and "`git commit`" in got.reason and "own Bash call" in got.reason, got.reason[:300]
    assert guard.harness_push_verdict(["origin", "main"], str(repo), moved=False) is None
    assert guard.harness_push_verdict(["origin", "main"], str(repo), moved=True)


@pytest.mark.parametrize("seed,command", [(LAND, "git push origin HEAD:land/abcd1234"),
                                          (DECLARED, "git push origin HEAD:main")])
def test_a_push_decision_reads_each_git_query_once(pushrepo, adapted, git_spy, seed, command):
    """One floor decision reads each git query once: a repeat is a read the memo missed. The decision's spawn count
    is printed beside it."""
    repo, _base = pushrepo
    adapted(seed)
    got = bash(command, repo, session_id="s1")
    assert got.kind == "allow", got.reason[:300]
    print("\n%s: %d git spawns in the decision" % (command, git_spy.spawns(1)))
    assert not git_spy.repeats(), "repeated reads of one decision: %s" % (git_spy.repeats()[:5],)


@pytest.mark.parametrize("words,writes", [
    ("status", False), ("log -1", False), ("diff --stat", False), ("show HEAD", False), ("rev-parse HEAD", False),
    ("ls-files", False), ("cat-file -p HEAD", False), ("for-each-ref", False), ("init -q", False),
    ("stash list", False), ("stash show", False), ("stash", True), ("stash pop", True),
    ("branch", False), ("branch -a", False), ("branch --list x", False), ("branch x", True), ("branch -d x", True),
    ("branch -f x HEAD", True), ("tag", False), ("tag -l v*", False), ("tag --contains HEAD v1", False),
    ("tag v1", True), ("tag -d v1", True), ("tag --sort=refname v1", True),
    ("config --get user.name", False), ("config --list", False), ("config user.name x", True),
    ("config core.hooksPath", False), ("config --unset core.hooksPath", True),
    ("worktree list", False), ("worktree add ../w", True), ("remote", False), ("remote -v", False),
    ("remote add o u", True), ("reflog", False), ("reflog expire --all", True), ("notes", False),
    ("submodule status", False), ("submodule update", True), ("hash-object a.txt", False),
    ("hash-object -w a.txt", True), ("symbolic-ref HEAD", False), ("symbolic-ref HEAD refs/heads/x", True),
    ("apply --check p.diff", False), ("apply --stat p.diff", False), ("apply p.diff", True),
    # a dry run reads; `-n` is a dry run only where git spells it so (`commit -n` skips hooks, `fetch -n` no tags)
    ("add -n a.txt", False), ("add --dry-run a.txt", False), ("rm -n a.txt", False), ("mv -n a b", False),
    ("clean -n", False), ("clean -fd", True), ("push -n", False), ("push --dry-run", False), ("push", True),
    ("fetch --dry-run", False), ("fetch -n", True), ("fetch", True), ("commit --dry-run", False),
    ("commit -n -m x", True), ("commit -qnm x", True), ("add a.txt", True), ("update-ref HEAD x", True),
    ("merge --abort", True), ("frobnicate", True), (None, True), ("stash $X", True), ("config $K", True),
])
def test_writes_git_state_splits_reads_from_writes(words, writes):
    from _commit_scope import writes_git_state
    from _shell_walk import _UNPROVABLE
    if words is None:
        sub, rest = _UNPROVABLE, []
    else:
        sub, *rest = [_UNPROVABLE if word.startswith("$") else word for word in words.split()]
    assert writes_git_state(sub, rest) is writes, words


def test_an_absent_pathspec_file_denies_with_the_step_to_write_it_first(tmp_path):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    got = bash("git commit -q -m m --pathspec-from-file=later.txt", repo, session_id="s1")
    assert got.denied and "later.txt" in got.reason and "own Bash call" in got.reason, got.reason[:300]


