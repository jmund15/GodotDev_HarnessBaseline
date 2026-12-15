"""The index a commit publishes: the loss rows of v1's `test_git_guardrails_harness_commit.py` (both repos).

W: an index write earlier in the same command (kept, drop-list entry D-IW). G1: an index the floor cannot read.
G2: a stale index that reverts a peer's blob. G3: a private index over a moved stage base. S: staged-blob shapes
that publish no loss. M: the must-allow operations (`_must_allow_cases`). P: the harness push close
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


# --- W: same-command index writes -------------------------------------------------------------------------------
W_DENY = [
    "git add -- a.txt && git commit -q -m x", "git add -- $(cat paths) && git commit -F msg",
    "git add a.txt; git commit -q -m x", "cd sub && git add ../a.txt && cd .. && git commit -q -m x",
    "git rm -q --cached README.md && git commit -q -m x", "git reset -q --soft HEAD && git commit -q -m x",
    "git stash && git commit -q -m x", "git add a.txt && git merge --continue",
    "git apply --cached p.diff && git commit -q -m x",
]
W_ALLOW = [
    "git commit -q --allow-empty -m x && git add a.txt", "git add a.txt",
    "git stash list && git commit -q --allow-empty -m x", "git status --short && git commit -q --allow-empty -m x",
    "git apply p.diff && git commit -q --allow-empty -m x", "echo 'git add a.txt && git commit -m x'",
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


# D-IW (owner, 2026-11-23): the deny stands only where git's commit-msg hook cannot re-check the final index with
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
    # F2: a git writer counts where its index is the one the commit reads, wherever it is listed
    ("git commit -q --allow-empty -m x & git add a.txt", "deny"),     # a later `&`-job sibling runs alongside it
    ("git commit -q --allow-empty -m x | git add a.txt", "deny"),     # so does a pipeline stage
    ("GIT_INDEX_FILE=.git/index-other git add a.txt && git commit -q --allow-empty -m x", "allow"),
    ("git -C ../other add b.txt && git commit -q --allow-empty -m x", "allow"),  # another repository's index
    ("sudo git add a.txt && git commit -q --allow-empty -m x", "deny"),         # a writer whose index is unknown
])
def test_a_git_index_writer_counts_by_the_index_it_writes(wrepo, command, kind):
    other = wrepo.parent / "other"
    if not other.exists():
        seed_repo(other, (("b.txt", "b\n"),))
    got = bash(command, wrepo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


@pytest.mark.parametrize("writer,expected", [
    ('GIT_INDEX_FILE="$NO_SUCH" git add a.txt', "git add"),        # its index cannot be proved: it overlaps
    ("GIT_INDEX_FILE=.git/index-other git add a.txt", None),       # control: a proved different index
    ("git add a.txt", "git add"),                                  # control: the commit's own index
])
def test_an_index_writer_of_unknown_identity_overlaps_the_commits_index(wrepo, writer, expected):
    """Round-4 F7 at the seam `_index_git_write`: the sudo row above is refused earlier as an opaque call, so this case
    reaches the identity comparison itself. Removing the unknown-identity fallback turns the first row red."""
    import _git_commit
    import dangerous_shell_guard as guard
    calls = _git_commit.git_invocations(writer + " && git commit -q --allow-empty -m x", str(wrepo))
    commit = next(call for call in calls if call.sub == "commit")
    index = os.path.join(str(wrepo), ".git", "index")
    assert guard._index_git_write(commit, lambda: index) == expected


def _dir_alias(target, link):
    """`link` naming the directory `target`: a symlink, or a junction where Windows refuses an unprivileged symlink."""
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    return link


@pytest.mark.parametrize("writer", [
    # round-4 F6: a writer that reaches the commit's own index through a directory alias writes that index
    "GIT_INDEX_FILE={alias}/.git/index git add a.txt",
    "git -C {alias} add a.txt",
    "cat {alias}/.git/index > {alias}/.git/index",
])
def test_an_index_writer_through_a_directory_alias_writes_the_commits_index(tmp_path, writer):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    alias = posix(_dir_alias(repo, tmp_path / "alias"))
    got = bash(writer.format(alias=alias) + " && git commit -q --allow-empty -m x", repo, session_id="s1")
    assert got.denied, got.reason[:300]


def test_a_git_index_writer_counts_when_the_commits_own_index_cannot_be_named(wrepo):
    """The reader's index unknown (its repository is not on disk when the hook runs) is no proof the writer's differs,
    so the writer's deny names the step that serves it: the add in its own call."""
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
@pytest.mark.parametrize("command", [c for c in W_DENY if "merge --continue" not in c and "git stash" not in c])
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
    """D-IW's reason is "narrowed to what git's commit-msg hook cannot re-check", and the hook skips a merge."""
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
    """VC1: the shell passes `$X/f` as one held path outside the repository; an unread pathspec keeps v1 26a's pass."""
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


# --- G1: an index the floor cannot read -----------------------------------------------------------------------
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


# --- G2: a stale index reverting a peer's blob ----------------------------------------------------------------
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


# --- G3: a private index over a moved stage base ---------------------------------------------------------------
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


# --- P: the harness push close (S-F2: v1's floor guard, restored) -------------------------------------------------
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


# --- V15: a pathspec the shell expands is v1's verdict (S-F7) --------------------------------------------------------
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


def test_a_pathspec_file_written_earlier_in_the_call_denies(tmp_path):
    """R1: the guard reads the pathspec file when the hook runs, so a write earlier in the same call replaces the
    content it judged before git reads it; the deny names the next step. A write to another file, and the same
    commit with no earlier write, allow."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"), ("b.txt", "b\n")))
    write(repo, "a.txt", "a changed\n")
    write(repo, "paths.txt", "a.txt\n")
    rewrite = ("cat > paths.txt <<'EOF'\nb.txt\nEOF\n"
               "git commit -q -m m --pathspec-from-file=paths.txt")
    got = bash(rewrite, repo, session_id="s1")
    assert got.denied and "own Bash call" in got.reason, got.reason[:300]
    assert bash("printf x > log.txt; git commit -q -m m --pathspec-from-file=paths.txt", repo,
                session_id="s1").kind == "allow"
    assert bash("git commit -q -m m --pathspec-from-file=paths.txt", repo, session_id="s1").kind == "allow"


# --- R1's class: the index, the stage record, the hook file and the refs, written earlier in the same call ---------
# Every guard reads these when the hook runs; an earlier command of the same call that writes one makes the guard
# judge a state the command never acts on. The commit-msg entry re-runs the commit checks against the index git
# writes, so an index or ref write before a hooked commit passes exactly where D-IW already allows it; the entry
# itself is what that re-check runs, so a same-call write to it can never be re-checked.

def test_a_write_to_the_index_the_commit_reads_denies(tmp_path):
    """R1 for the index: a copy over `.git/index` earlier in the call replaces the bytes every commit guard read.
    A write to another file allows, and so does the same copy on a hooked commit (its entry re-runs them)."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    index = Path(repo, ".git", "index")
    alt(repo, Path(str(index) + "-other"), "read-tree", "HEAD")
    command = "cat .git/index-other > .git/index && git commit -q -m x"
    got = bash(command, repo, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("printf x > log.txt; git commit -q -m x", repo, session_id="s1").kind == "allow"
    write(repo, "a.txt", "c\n")
    plant_entry(repo)
    assert bash(command, repo, session_id="s1").kind == "allow"


def test_a_program_run_against_the_index_denies(tmp_path):
    """A non-git program the call runs with GIT_INDEX_FILE naming the commit's index may write it."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    alt(repo, Path(repo, ".git", "index-x"), "read-tree", "HEAD")
    got = bash("GIT_INDEX_FILE=.git/index-x python3 tool.py; GIT_INDEX_FILE=.git/index-x git commit -q -m x",
               repo, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("GIT_INDEX_FILE=.git/index-other cat a.txt; "
                "GIT_INDEX_FILE=.git/index-x git commit -q -m x", repo, session_id="s1").kind == "allow"
    # round 6: a script is code the walk does not read, so it may write the index whatever GIT_INDEX_FILE names
    assert bash("GIT_INDEX_FILE=.git/index-other python3 tool.py; "
                "GIT_INDEX_FILE=.git/index-x git commit -q -m x", repo, session_id="s1").denied


def test_a_stage_tool_building_the_committed_private_index_denies(tmp_path):
    """`index_commit.py stage --name n` builds `.git/index-n`, the index the printed commit line publishes; the
    guards read the old index and its record. A stage for another name allows."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    alt(repo, Path(repo, ".git", "index-x"), "read-tree", "HEAD")
    got = bash("python3 .claude/tools/index_commit.py stage --name x -- a.txt; "
               "GIT_INDEX_FILE=.git/index-x git commit -q -m x", repo, session_id="s1")
    assert got.denied, got.reason[:300]
    # round 6: the tool is a script the walk does not read, so a stage for another name may write this index too
    assert bash("python3 .claude/tools/index_commit.py stage --name y -- a.txt; "
                "GIT_INDEX_FILE=.git/index-x git commit -q -m x", repo, session_id="s1").denied


def test_a_change_to_the_stage_record_denies(tmp_path):
    """R1 for the stage record `base_verdict` trusts: a rewrite, a removal or a move of it earlier in the call
    changes the base HEAD the guard read. A write to another file allows."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    head = g(repo, "rev-parse", "HEAD").strip()
    index = Path(repo, ".git", "index-x")
    alt(repo, index, "read-tree", "HEAD")
    record = Path(str(index) + ".paths.json")
    record.write_text(json.dumps({"base_head": head}), encoding="utf-8")
    commit = "GIT_INDEX_FILE=.git/index-x git commit -q -m x"
    rewrite = "printf '{\"base_head\": \"%s\"}' > .git/index-x.paths.json && %s" % (ZERO, commit)
    assert bash(rewrite, repo, session_id="s1").denied
    assert bash("rm -f .git/index-x.paths.json && " + commit, repo, session_id="s1").denied
    assert bash("mv .git/index-x.paths.json aside.json && " + commit, repo, session_id="s1").denied
    assert bash("printf x > other.json && " + commit, repo, session_id="s1").kind == "allow"


def test_a_write_to_the_commit_time_hook_denies(tmp_path):
    """R1 for the hook file git runs: it is what re-runs every commit judge at commit time, so a same-call rewrite
    leaves a check neither the guard nor git's hook ran. A write to another file allows."""
    repo = make_repo(tmp_path)
    plant_entry(repo)
    plant = ("printf '#!/bin/sh\\nexit 0\\n' > .claude/githooks/commit-msg && git commit -q -m x")
    got = bash(plant, repo, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("printf x > .claude/notes.txt && git commit -q -m x", repo, session_id="s1").kind == "allow"
    assert bash("printf '#!/bin/sh\\nexit 0\\n' > .claude/githooks/commit-msg && git commit -q -n -m x",
                repo, session_id="s1").kind == "allow"


def test_a_ref_write_before_an_unhooked_commit_denies(tmp_path):
    """R1 for HEAD: the guards read it when the hook runs, and no commit-msg entry re-runs them for a commit without
    this harness's hook. A ref the commit does not act on is no change."""
    repo = make_repo(tmp_path)
    first = g(repo, "rev-parse", "HEAD").strip()
    g(repo, "commit", "-q", "--allow-empty", "-m", "second")
    got = bash("git update-ref HEAD %s && git commit -q -m x" % first, repo, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("git update-ref refs/preserve/pre %s && git commit -q -m x" % first,
                repo, session_id="s1").kind == "allow"
    assert bash("git symbolic-ref HEAD refs/heads/side && git commit -q -m x", repo, session_id="s1").denied


def test_a_ref_write_before_a_hooked_commit_allows(tmp_path):
    """D-IW: the commit-msg entry re-runs every commit judge against the index git writes, reading HEAD at commit
    time, so a ref write before a hooked commit is no loss."""
    repo = make_repo(tmp_path)
    first = g(repo, "rev-parse", "HEAD").strip()
    g(repo, "commit", "-q", "--allow-empty", "-m", "second")
    plant_entry(repo)
    assert bash("git update-ref HEAD %s && git commit -q -m x" % first, repo, session_id="s1").kind == "allow"


def test_a_ref_write_before_a_push_of_that_ref_denies(pushrepo, adapted):
    """R1 for a push: the guard resolves the outgoing range and the green close against the refs when the hook
    runs; a same-call write to the pushed ref changes the commit the push sends. A ref the push does not name and
    a branch switch with the push targeting another branch are no change."""
    repo, base = pushrepo
    adapted(DECLARED)
    got = bash("git update-ref refs/heads/main %s && git push origin main" % base, repo, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("git update-ref refs/preserve/pre %s && git push origin main" % base,
                repo, session_id="s1").kind == "allow"
    assert bash("git checkout -q -b side && git push origin main", repo, session_id="s1").kind == "allow"
    # `checkout -b` starts the branch at HEAD, so a push of HEAD sends the commit the guard read.
    assert bash("git checkout -q -b side && git push origin HEAD", repo, session_id="s1").kind == "allow"
    # A start operand moves HEAD to another commit; the push then sends what the guard never read.
    assert bash("git checkout -q -b side origin/main && git push origin HEAD", repo, session_id="s1").denied


def test_a_head_move_before_a_push_denies(pushrepo, adapted):
    repo, base = pushrepo
    adapted(DECLARED)
    got = bash("git reset -q --soft %s && git push origin HEAD:main" % base, repo, session_id="s1")
    assert got.denied, got.reason[:300]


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
    """R1's class: the close proved the pre-commit HEAD, and the push that runs after the same call's commit
    publishes a commit no close proved. The reader takes the path it takes with no stored close."""
    repo, _head, _base = closed_push
    got = bash("git commit -q --allow-empty -m y && git push origin main", repo, session_id="s1")
    assert got.denied and "harness_tests.py --close" in got.reason, got.reason[:300]


def test_a_fetch_before_a_push_loses_the_proved_approval(closed_push):
    """R1's class: the close's base is the upstream ref read when the hook runs, and a fetch in the same call moves
    the upstream before git pushes, so the range the close covers is not the one outgoing."""
    repo, _head, _base = closed_push
    got = bash("git fetch -q origin && git push origin main", repo, session_id="s1")
    assert got.denied and "harness_tests.py --close" in got.reason, got.reason[:300]


def test_a_commit_after_the_push_keeps_the_proved_approval(closed_push):
    """A command after the push cannot change what the push sends: the close still covers it."""
    repo, _head, _base = closed_push
    assert bash("git push origin main && git commit -q --allow-empty -m y", repo, session_id="s1").kind == "allow"


def test_a_commit_before_a_push_of_a_proved_sha_keeps_the_approval(closed_push):
    """A push of a full sha sends that commit whatever the same call's commit does to the branch, and no fetch
    moves the range: the close still covers it."""
    repo, head, _base = closed_push
    assert bash("git commit -q --allow-empty -m y && git push origin %s:main" % head,
                repo, session_id="s1").kind == "allow"


# --- One reading per call: every same-call check queries the call's own walk (round-2 F1, F3, F11, F14, F15, F18) ---
# The walk runs from the call's start directory with its inherited environment, reads every segment (a body's at the
# place it runs), and reports what each may write or move. No raw-text prefilter decides whether a check runs, and the
# hook-config waiver reads the configuration git sees, never the command's text.

def _moved_head(tmp_path):
    repo = make_repo(tmp_path)
    first = g(repo, "rev-parse", "HEAD").strip()
    g(repo, "commit", "-q", "--allow-empty", "-m", "second")
    return repo, first


@pytest.mark.parametrize("command", [
    'r""m .git/index && git commit -q -n -m x',           # F18: a quoted program word is the program bash runs
    "cp -t .git other/index && git commit -q -n -m x",   # F3: a target-directory copy lands on the index
    "git commit -q -n -m x 2> .git/index",               # the commit's own redirect runs before git reads the index
    'git commit -q -n -m "$(rm .git/index)"',            # so does a body in its own words
    "bash -c 'rm .git/index' && git commit -q -n -m x",  # a launched body's command
])
def test_a_same_call_index_change_the_walk_reads_denies(tmp_path, command):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    got = bash(command, repo, session_id="s1")
    assert got.denied, got.reason[:300]


@pytest.mark.parametrize("command", [
    "if true; then git commit -q -n -m x; fi > .git/index",              # F9: bash opens a closer's redirect at entry
    "for a in b; do git commit -q -n -m x; done > .git/index",
    "while true; do git commit -q -n -m x; break; done > .git/index",
    "case a in a) git commit -q -n -m x;; esac > .git/index",
    "( git commit -q -n -m x ) > .git/index",
    "{ if true; then git commit -q -n -m x; fi; } > .git/index",         # the outer owner holds the inner one
    "printf x; if true; then git commit -q -n -m x; fi > .git/index",
])
def test_a_compound_redirect_runs_at_the_compounds_entry(tmp_path, command):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    got = bash(command, repo, session_id="s1")
    assert got.denied, got.reason[:300]


@pytest.mark.parametrize("command", [
    "if true; then git commit -q -n -m x; fi; printf x > .git/index",    # F9: a later separate item runs after it
    "if true; then git commit -q -n -m x; fi; if true; then :; fi > .git/index",
    "( git commit -q -n -m x ); ( : ) > .git/index",
    "if true; then git commit -q -n -m x; fi > notes.txt",
])
def test_a_later_items_redirect_is_not_the_compounds_entry(tmp_path, command):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    got = bash(command, repo, session_id="s1")
    assert got.kind == "allow", got.reason[:300]


@pytest.mark.parametrize("copy,kind", [
    ("cp -t .git elsewhere/*", "deny"),           # F4: the copy lands in `.git`, whatever directory its source is in
    ("cp --target-directory=.git elsewhere/*", "deny"),
    ("cp elsewhere/* .git/", "deny"),
    ("cp -t .git $SRC", "deny"),
    ("cp -t notes elsewhere/*", "allow"),        # a known target directory the protected file is not in
    ("cp elsewhere/* notes/", "allow"),
    ("cp -t notes $SRC", "allow"),
])
def test_a_copys_destination_is_its_target_directory_never_its_sources(tmp_path, copy, kind):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    got = bash(copy + " && git commit -q -n -m x", repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


def test_a_same_call_write_is_placed_from_the_calls_start_directory(tmp_path):
    """F1: the earlier command runs where the shell started, not where `git -C` points the commit, so its relative
    target is read from the call's own directory. A write elsewhere allows."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    got = bash("printf x > repo/.git/index && git -C repo commit -q -n -m x", tmp_path, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("printf x > repo/notes.txt && git -C repo commit -q -n -m x", tmp_path,
                session_id="s1").kind == "allow"


@pytest.mark.parametrize("shape", [
    "X=$(git update-ref HEAD {first}); git -C {repo} commit -q -n -m x",  # F15: a substitution body moves HEAD
    "bash -c 'git update-ref HEAD {first}' && git commit -q -n -m x",  # F15: so does a launched body
    'git update-r""ef HEAD {first} && git commit -q -n -m x',      # F18: a quoted subcommand is the one git runs
])
def test_a_ref_move_the_walk_reads_before_an_unhooked_commit_denies(tmp_path, shape):
    repo, first = _moved_head(tmp_path)
    got = bash(shape.format(first=first, repo=posix(repo)), repo, session_id="s1")
    assert got.denied, got.reason[:300]


def test_a_quoted_ref_writer_before_a_push_denies(pushrepo, adapted):
    """F18 for a push: `git update-r""ef` is `update-ref` as git reads it."""
    repo, base = pushrepo
    adapted(DECLARED)
    got = bash('git update-r""ef refs/heads/main %s && git push origin main' % base, repo, session_id="s1")
    assert got.denied, got.reason[:300]


@pytest.mark.parametrize("move,kind", [
    # round 8 F4: checkout and switch read through their option rows, so every spelling that moves `main` is the move
    ("git checkout -B main", "deny"), ("git checkout -Bmain", "deny"), ("git checkout --orphan x -B main", "deny"),
    ("git switch -C main", "deny"), ("git switch -Cmain", "deny"), ("git switch --force-create main", "deny"),
    ("git switch --force-create=main", "deny"), ("git switch --force-c main", "deny"),
    ("git update-ref -m why refs/heads/main HEAD", "deny"), ("git symbolic-ref -m why refs/heads/main x", "deny"),
    ("git branch -f main HEAD~1", "deny"), ("git branch -u origin/x -f main", "deny"),
    ("git checkout -b feature", "allow"), ("git checkout -bfeature", "allow"), ("git switch --create feature", "allow"),
    ("git branch -u origin/main -f feature", "allow"),
])
def test_a_branch_move_before_a_push_is_read_through_the_option_rows(pushrepo, adapted, move, kind):
    repo, _base = pushrepo
    adapted(DECLARED)
    got = bash("%s && git push origin main" % move, repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


@pytest.mark.parametrize("command", [
    'H=.claude/githooks/commit; H=$H-msg; printf x > "$H" && git commit -q -m y',  # F11: a held spelling
    'printf x > ".claude/githooks/commit"-msg && git commit -q -m y',              # F11: a quoted one
    'printf x > .claude/githooks/commit-msg && git commit -q -m "fix hookspath handling"',  # F14: a message is data
])
def test_a_same_call_write_to_the_hook_entry_denies_however_it_is_spelled(tmp_path, command):
    repo = make_repo(tmp_path)
    plant_entry(repo)
    got = bash(command, repo, session_id="s1")
    assert got.denied, got.reason[:300]


def test_the_hook_waiver_reads_the_configuration_git_sees(tmp_path):
    """Design point 5: a message naming `hookspath` overrides nothing, so an index write before a hooked commit keeps
    D-IW's allow; a `-c` override and an exported GIT_CONFIG_* pair change the hooks path git runs, so the hook
    write passes (no entry of ours runs) and the index write denies (no entry re-checks it)."""
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    alt(repo, Path(repo, ".git", "index-other"), "read-tree", "HEAD")
    plant_entry(repo)
    write_index = "cat .git/index-other > .git/index && "
    assert bash(write_index + 'git commit -q -m "hookspath note"', repo, session_id="s1").kind == "allow"
    assert bash("printf x > .claude/githooks/commit-msg && git -c core.hooksPath=elsewhere commit -q -m y",
                repo, session_id="s1").kind == "allow"
    exported = ("export GIT_CONFIG_COUNT=1; export GIT_CONFIG_KEY_0=core.hooksPath; "
                "export GIT_CONFIG_VALUE_0=elsewhere; ")
    got = bash(exported + write_index + "git commit -q -m y", repo, session_id="s1")
    assert got.denied, got.reason[:300]
    got = bash(write_index + "git -c core.hooksPath=elsewhere commit -q -m y", repo, session_id="s1")
    assert got.denied, got.reason[:300]


@pytest.mark.parametrize("prefix,kind", [
    # round-4 F5: the waiver reads the configuration environment git runs with, inline assignments included
    ("", "allow"),                                          # control: the hook's own global config names our hooks
    ("HOME={other} ", "deny"),                              # git reads another global config
    ("XDG_CONFIG_HOME={other}/.config ", "deny"),
    ("HOME={other}; ", "deny"),                             # an inherited name stays exported after a plain assignment
    ("export XDG_CONFIG_HOME={other}/.config; ", "deny"),
    ("XDG_CONFIG_HOME={other}/.config; ", "allow"),         # never exported: git never sees it
    ("FOO={other} ", "allow"),                              # a variable git does not read for its configuration
])
def test_the_hook_waiver_reads_the_config_environment_git_runs_with(tmp_path, monkeypatch, prefix, kind):
    home, other = tmp_path / "home", tmp_path / "other"
    for root, hooks in ((home, ".claude/githooks"), (other, "elsewhere")):
        write(root, ".gitconfig", "[core]\n\thooksPath = %s\n" % hooks)
        write(root, ".config/git/config", "[core]\n\thooksPath = %s\n" % hooks)
    for name in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "FOO"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    write(repo, "a.txt", "b\n")
    alt(repo, Path(repo, ".git", "index-other"), "read-tree", "HEAD")
    plant_entry(repo)
    g(repo, "config", "--unset", "core.hooksPath")  # the hooks path comes from the global config alone
    shown, write_index = prefix.format(other=posix(other)), "cat .git/index-other > .git/index && "
    # A `; ` prefix is an earlier statement; any other is the commit's own inline assignment.
    command = (shown + write_index if prefix.endswith("; ") else write_index + shown) + "git commit -q -m y"
    got = bash(command, repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


@pytest.mark.parametrize("change,kind", [
    # F3: the waiver needs the hook to recheck the commit, so it holds only while nothing earlier in the call may
    # change the configuration git reads for the hooks path
    ("git config core.hooksPath elsewhere", "deny"),
    ("git config set core.hookspath elsewhere", "deny"),
    ("git config --unset core.hooksPath", "deny"),
    ("git config --global core.hooksPath elsewhere", "deny"),
    ("git config include.path extra.cfg", "deny"),
    ("git config $KEY elsewhere", "deny"),
    ("git config --file .git/config core.hooksPath elsewhere", "deny"),
    ("printf '[core]\\n\\thooksPath = elsewhere\\n' >> .git/config", "deny"),
    ("export HOME=/elsewhere", "deny"),
    ("export GIT_CONFIG_PARAMETERS=\"'core.hookspath=elsewhere'\"", "deny"),  # main's text gate's other spellings
    ("export GIT_CONFIG_COUNT=0", "deny"),
    # round-5 F14: a section rename is judged on both names; one into an include makes git read another file
    ("git config --rename-section foo include", "deny"),
    ("git config rename-section foo include", "deny"),
    ("git config --rename-section foo includeIf.gitdir:/x/", "deny"),
    ("git config --rename-section foo $NEW", "deny"),       # an unread destination may be any section
    ("git config --add includeIf.gitdir:/x/.path extra.cfg", "deny"),
    # floorg7 O1: a rename may move keys into a section that names a program, and a write of a key that may name one
    # installs code a later git command of the call runs, whichever repository's configuration it writes
    ("git config --rename-section foo bar", "deny"),
    ("git config user.name x", "allow"),                    # an unrelated key
    ("git config --get core.hooksPath", "allow"),           # a read
    ("git -C ../other config core.hooksPath elsewhere", "deny"),
])
def test_the_hook_waiver_holds_only_while_the_config_git_reads_is_unchanged(tmp_path, change, kind):
    repo = seed_repo(tmp_path / "repo", (("a.txt", "a\n"),))
    seed_repo(tmp_path / "other", (("b.txt", "b\n"),))
    write(repo, "new.txt", "n\n")  # untracked, so the router folds no tracked add into the commit
    plant_entry(repo)
    got = bash(change + " && git add new.txt && git commit -q -m y", repo, session_id="s1")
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


@pytest.mark.parametrize("push,configured", [
    ("git push --repo=origin main", None),           # F10: `--repo` names the remote, so `main` is the source
    ("git push --repo origin main", None),
    ("git push origin", "refs/heads/main:refs/heads/main"),  # F2: the configured source, not the current branch
])
def test_a_same_call_move_of_the_ref_a_push_resolves_denies(pushrepo, adapted, tmp_path, push, configured):
    copy, base = _side_copy(pushrepo, tmp_path, configured)
    adapted(DECLARED)
    got = bash("git update-ref refs/heads/main %s && %s" % (base, push), copy, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("git update-ref refs/heads/side %s && %s" % (base, push), copy, session_id="s1").kind == "allow"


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


def test_a_write_whose_name_the_words_fix_is_no_write_to_the_hook_entry(tmp_path):
    """Replay row 93 (VC40): a commit message written to `"$TMPDIR/m2.txt"` lands at a file named `m2.txt` whatever
    the directory holds, so it is no write to the commit-time entry; a target the words do not name still denies."""
    repo = make_repo(tmp_path)
    plant_entry(repo)
    assert bash('printf x > "$NO_SUCH_DIR/m2.txt"; git commit -q -m y', repo, session_id="s1").kind == "allow"
    got = bash('printf x > "$NO_SUCH_DIR/$NAME"; git commit -q -m y', repo, session_id="s1")
    assert got.denied, got.reason[:300]


@pytest.mark.parametrize("writer,kind", [
    # round-4 F10: only facts about the destination confine it; a word that may split yields no directory
    ("touch tmp/$NO_SUCH", "deny"),                      # may split into `tmp/a .claude/githooks/commit-msg`
    ("cp a.txt tmp/$NO_SUCH", "deny"),
    ("cp $NO_SUCH tmp/", "deny"),                        # a split source may carry `-t <dir>`
    # round-5 F1: one word is not one directory; an expansion after the literal head may carry `/` and `..`
    ('touch "tmp/$NO_SUCH"', "deny"),                    # `NO_SUCH=../.claude/githooks/commit-msg`
    ('cp a.txt "tmp/$NO_SUCH"', "deny"),
    ('cp a.txt "tmp/x$NO_SUCH"', "deny"),
    ('cp a.txt "tmp/x"', "allow"),                       # control: a literal destination stays where it says
    ('cp "$NO_SUCH" tmp/', "allow"),                     # lands at tmp/<the source's name>, which holds no `/`
    ("cp -t tmp $NO_SUCH", "allow"),                     # the target directory is fixed; sources land there
    ("touch {tmp,.claude/githooks}/commit-msg", "deny"),  # brace expansion makes several words
    ("cp {src}/commit-msg .claude/githooks", "deny"),     # a copy into an existing directory lands inside it
    ("cp {src}/commit-msg {src}/other .claude/githooks", "deny"),
    ("cp {src}/other .claude/githooks", "allow"),         # lands at githooks/other, not the entry
])
def test_a_destination_word_that_may_split_is_not_confined(tmp_path, writer, kind):
    repo = make_repo(tmp_path)
    plant_entry(repo)
    write(repo, "a.txt", "a\n")
    (repo / "tmp").mkdir()
    src = tmp_path / "src"
    write(src, "commit-msg", "x\n")
    write(src, "other", "x\n")
    got = bash(writer.replace("{src}", posix(src)) + "; git commit -q --allow-empty -m y", repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


@pytest.mark.parametrize("writer,kind", [
    # round 6: a command whose writes the grammar does not read is no proof it writes nothing (O1's git writers and
    # archive tools, and each other member: a mode change, code the reader does not hold or reads only in part,
    # a script command that writes or runs a program, an installed trap, a git option that runs a program)
    ("git checkout -q -- .claude", "deny"),
    ("git rm -r -q .claude/githooks", "deny"),
    ("git clean -fdq .claude", "deny"),
    ("git restore .claude", "deny"),
    ("tar -xf {src}/a.tar", "deny"),
    ("unzip -oq {src}/a.zip", "deny"),
    ("rsync -a {src}/ .claude/githooks/", "deny"),
    ("chmod -x .claude/githooks/commit-msg", "deny"),       # git skips a hook it cannot execute
    ("python3 {src}/w.py", "deny"),
    ("python3 -c 'import subprocess'", "deny"),
    ("perl -e 'unlink q(.claude/githooks/commit-msg)'", "deny"),
    ("sed -n 'w .claude/githooks/commit-msg' a.txt", "deny"),
    ("sed 's/a/b/e' a.txt", "deny"),
    ("trap 'rm -f .claude/githooks/commit-msg' DEBUG", "deny"),
    ("git -c core.fsmonitor={src}/w.sh status", "deny"),
    ("git stash -q", "deny"), ("git apply {src}/p.diff", "deny"),
    ("bash -c 'tar -xf {src}/a.tar'", "deny"),               # a literal shell body's commands are read one by one
    ("python3 - <<'EOF'\nimport subprocess\nEOF\ntrue", "deny"),
    ("bash -c 'cat a.txt'", "allow"), ("if true; then cat a.txt; fi > tmp/n.txt", "allow"),
    ("(( n = 1 ))", "allow"), ("f() { cat a.txt; }", "allow"), ("git init -q", "allow"),
    ("git -C {other} merge -q --ff-only HEAD", "allow"),     # another repository's work tree holds no entry here
    ("git worktree remove -f .claude", "deny"), ("git worktree remove -f ../elsewhere", "allow"),
    ("git cherry-pick --quit", "allow"),
    ("PATH={src}:$PATH; cat a.txt", "deny"),                # a PATH the call sets may resolve `cat` to any program
    ("export PATH={src}; cat a.txt", "deny"), ("PATH={src}:$PATH; echo hi", "allow"),  # a builtin is no lookup
    # round-6 F1: a row models a program by name, so it narrows only where the shell runs the program the name says
    ("PATH={src}:$PATH; cp a.txt tmp/x", "deny"), ("PATH={src}:$PATH; git status", "deny"),
    ("export PATH={src}; sed -n 1p a.txt", "deny"),
    ("./cp a.txt tmp/x", "deny"), ("tmp/git status", "deny"),   # a relative path runs the file there, not the program
    ("cp a.txt tmp/x", "allow"), ("/usr/bin/cp a.txt tmp/x", "allow"),
    # round-6 F11 and floorg7 O1: git runs a program its words do not name when the call sets the environment or
    # configuration that names it; a configuration git already held when the hook ran is the state the floor reads
    ("GIT_EXTERNAL_DIFF={src}/w.sh git diff --ext-diff", "deny"),
    ("export GIT_EXTERNAL_DIFF={src}/w.sh; git diff", "deny"),
    ("env GIT_EXTERNAL_DIFF={src}/w.sh git log -p -1 --ext-diff", "deny"),
    ("GIT_SSH_COMMAND={src}/w.sh git ls-remote origin", "deny"), ("GIT_EDITOR={src}/w.sh git status", "deny"),
    ("GIT_CONFIG_GLOBAL={src}/c git status", "deny"),
    # round 8 F2: a GIT_TRACE* name holds a file git appends to; the values that print to stderr or disable it stay
    ("GIT_TRACE={src}/t.log git status", "deny"), ("export GIT_TRACE2_EVENT={src}/t.json; git status", "deny"),
    ("GIT_TRACE=1 git status", "allow"), ("GIT_TRACE=0 git status", "allow"), ("GIT_TRACE=false git status", "allow"),
    ("git config diff.external {src}/w.sh && git diff", "deny"), ("git config core.fsmonitor {src}/w.sh", "deny"),
    ("git diff --ext-diff", "allow"), ("git diff --textconv", "allow"), ("GIT_EDITOR=true git status", "allow"),
    ("git config user.name t", "allow"), ("git config --get core.editor", "allow"),
    # round-6 F12: a dry run lists what it would change and changes nothing
    ("git clean -ndq .claude", "allow"), ("git clean --dry-run -fd .claude", "allow"),
    ("git rm -n -r -q .claude/githooks", "allow"), ("git mv -n a.txt b.txt", "allow"),
    ("git clean -fdq -e n .claude", "deny"),                 # `n` is the exclude pattern, not the dry-run letter
    # floorg7 O3: a `find` without an action and a `sort` without `-o` only print
    ("find . -name '*.txt'", "allow"), ("sort a.txt", "allow"), ("sort -u -k 2 a.txt", "allow"),
    ("find . -name x -delete", "deny"), ("find . -exec rm {} +", "deny"), ("find . -fprint .claude/x", "deny"),
    ("sort -o .claude/githooks/commit-msg a.txt", "deny"),
    # floorg7 O2 and the merge replay's R5: builtins and a path printer that leave every path in place
    ("for f in a; do break; done", "allow"), ("shift", "allow"), ("cygpath -w a.txt", "allow"),
    # controls: programs the walk trusts to leave every path in place, git reads, and modeled writes elsewhere
    ("cat a.txt", "allow"), ("grep -n a a.txt", "allow"), ("echo hi", "allow"), ("mkdir -p tmp/x", "allow"),
    ("git status --short", "allow"), ("git log -1 --oneline", "allow"), ("git diff --stat", "allow"),
    ("git -c user.name=t status", "allow"), ("git rm -q --cached a.txt", "allow"),
    ("sed -n 1p a.txt", "allow"), ("sed -i s/a/b/ a.txt", "allow"),
])
def test_a_command_whose_writes_the_grammar_does_not_read_may_write_the_entry(tmp_path, writer, kind):
    repo = make_repo(tmp_path)
    plant_entry(repo)
    write(repo, "a.txt", "a\n")
    (repo / "tmp").mkdir()
    src = tmp_path / "src"
    write(src, "w.py", "x\n")
    other = make_repo(tmp_path, "other")
    command = writer.replace("{src}", posix(src)).replace("{other}", posix(other))
    got = bash(command + "; git commit -q --allow-empty -m y", repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


@pytest.mark.parametrize("call,kind", [
    # merge replay R1/R4: a git command the grammar proves writes no work-tree path, in a substitution, leaves the
    # shell's directory where it was; a work-tree writer there may remove it
    ('cd "{repo}" && B=$(git hash-object -w a.txt) && git add a.txt', "allow"),
    ('cd "{repo}" && echo "n $(git rev-list --count HEAD)" && git add a.txt', "allow"),
    ('cd "{repo}" && X=$(git stash -q) && git add a.txt', "deny"),
    ('cd "{repo}" && X=$(python3 w.py) && git add a.txt', "deny"),
])
def test_a_git_read_in_a_substitution_keeps_the_directory_a_later_git_call_names(tmp_path, call, kind):
    repo = make_repo(tmp_path)
    write(repo, "a.txt", "a\n")
    got = bash(call.replace("{repo}", posix(repo)), tmp_path, session_id="s1")
    assert got.kind == kind, got.reason[:300]


def test_an_unread_command_in_a_loop_is_named_by_its_own_words(tmp_path):
    """Merge replay R6: a deny names the command the walk could not read as its own words, never the loop keyword
    the lexer's segment starts with."""
    repo = make_repo(tmp_path)
    got = bash("for t in a; do timeout 9 python3 w.py; done; git commit -q --allow-empty -m y", repo,
               session_id="s1")
    assert got.denied and "`timeout 9 python3 w.py`" in got.reason and "`do " not in got.reason, got.reason[:300]


def _store_close(repo, base, rev="main"):
    head = g(repo, "rev-parse", rev).strip()
    close = {"verdict": "green", "head": head, "base": base, "red": [], "paths": [".claude/hooks/x.py"]}
    Path(os.environ["HARNESS_TEST_STAMP"]).write_text(json.dumps({"close": close}), encoding="utf-8")


def test_the_close_decision_reads_the_moved_refs_against_the_resolved_push(pushrepo, adapted, tmp_path):
    """F7: the close reader itself, driven with a supplied moved-ref set, so removing its invalidation turns this red
    (the full-entry rows above also meet the same-call ref check). The configured push sends main: a move of main or
    of its upstream invalidates the close, a move of the branch the shell stands on does not."""
    import dangerous_shell_guard as guard
    copy, base = _side_copy(pushrepo, tmp_path, "refs/heads/main:refs/heads/main")
    adapted({})
    _store_close(copy, base)
    assert guard.harness_push_verdict([], str(copy)) is None
    assert guard.harness_push_verdict([], str(copy), moved=frozenset({"heads/side"})) is None
    assert guard.harness_push_verdict([], str(copy), moved=frozenset({"heads/main"}))
    assert guard.harness_push_verdict([], str(copy), moved=frozenset({"remotes/origin/main"}))


def test_a_push_source_reads_as_the_ref_git_resolves_it_to(pushrepo, adapted, tmp_path):
    """F6: `v1` names only a tag here, so git pushes refs/tags/v1; a same-call move of that tag changes what the push
    sends, for the same-call ref check and for the close reader alike. A move of an unrelated ref does not."""
    import dangerous_shell_guard as guard
    copy, base = _side_copy(pushrepo, tmp_path)
    g(copy, "tag", "v1", "main")
    adapted(DECLARED)
    got = bash("git update-ref refs/tags/v1 %s && git push origin v1" % base, copy, session_id="s1")
    assert got.denied, got.reason[:300]
    got = bash("git tag -f v1 %s && git push origin v1" % base, copy, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash("git update-ref refs/heads/v2 %s && git push origin v1" % base, copy, session_id="s1").kind == "allow"
    adapted({})
    _store_close(copy, base)
    assert guard.harness_push_verdict(["origin", "v1:main"], str(copy)) is None
    assert guard.harness_push_verdict(["origin", "v1:main"], str(copy), moved=frozenset({"tags/v1"}))
    assert guard.harness_push_verdict(["origin", "v1:main"], str(copy), moved=frozenset({"heads/v1"})) is None


@pytest.mark.parametrize("command,kind", [
    # round-4 F9: a push source is ref-independent only as an object name; a pseudoref may depend on any ref
    ("git fetch origin main && git push origin FETCH_HEAD:main", "deny"),
    ("git update-ref refs/heads/side HEAD && git push origin ORIG_HEAD:main", "deny"),
    ("git push origin FETCH_HEAD:main", "allow"),                       # control: nothing earlier moves a ref
    ("git update-ref refs/heads/side HEAD && git push origin SHA7:main", "allow"),  # an abbreviated object name
    # a fetch writes each local ref its refspecs name as a destination
    ("git fetch origin main:main && git push origin main", "deny"),
    ("git fetch origin +refs/heads/main:refs/heads/main && git push origin main", "deny"),
    ("git fetch --depth 1 origin main:main && git push origin main", "deny"),
    ("git fetch origin main:other && git push origin main", "allow"),
    ("git fetch origin && git push origin main", "allow"),
])
def test_a_push_source_no_ref_answers_depends_on_any_ref(pushrepo, adapted, tmp_path, command, kind):
    copy, base = _side_copy(pushrepo, tmp_path)
    g(copy, "fetch", "-q", "origin", "main")
    g(copy, "update-ref", "ORIG_HEAD", "main")
    adapted(DECLARED)
    got = bash(command.replace("SHA7", g(copy, "rev-parse", "--short=7", "main").strip()), copy, session_id="s1")
    assert got.kind == kind, got.reason[:300]


def test_the_push_source_record_reads_a_pseudoref_as_any_ref(pushrepo, tmp_path):
    """F9 at the shared record (`_resolve_source`): FETCH_HEAD and ORIG_HEAD resolve to a commit, yet no `refs/` entry
    answers them, so they depend on any ref; a full or abbreviated sha depends on none."""
    import dangerous_shell_guard as guard
    copy, _base = _side_copy(pushrepo, tmp_path)
    g(copy, "fetch", "-q", "origin", "main")
    g(copy, "update-ref", "ORIG_HEAD", "main")
    sha = g(copy, "rev-parse", "main").strip()
    for name in ("FETCH_HEAD", "ORIG_HEAD"):
        commit, refs = guard._resolve_source(name, str(copy), {})
        assert commit and refs == frozenset({"*"}), (name, refs)
    for name in (sha, sha[:7]):
        assert guard._resolve_source(name, str(copy), {}) == (sha, frozenset()), name


@pytest.mark.parametrize("tag,kind", [
    # round-4 F17: an option that puts `git tag` in list mode makes it a read, whatever operand it consumes
    ("git tag --contains main", "allow"),
    ("git tag --contains v1", "allow"),
    ("git tag -n v1", "allow"),
    ("git tag -n5 v1", "allow"),
    ("git tag -l v1", "allow"),
    ("git tag --points-at HEAD v1", "allow"),
    ("git tag --no-merged main v1", "allow"),
    ("git tag --cont main v1", "allow"),                 # git's unique prefix of --contains
    ("git tag v1", "deny"),                              # a writer of the tag the push sends
    ("git tag --sort=refname v1", "deny"),               # --sort and --format leave git in create mode (git 2.54)
    ("git tag --format=x v1", "deny"),
    ("git tag -f --contains main v1", "deny"),           # a creating option: git refuses, the guard keeps the write
    # an option's value is never the tag: git's option grammar names the operand
    ("git tag --sort refname v1", "deny"),
    ("git tag -f --trailer k=v -m m v1", "deny"),
    ("git tag -d v2 v1", "deny"),                        # a delete writes every tag it names
])
def test_a_tag_listing_is_no_write_of_the_tag_a_push_sends(pushrepo, adapted, tmp_path, tag, kind):
    copy, _base = _side_copy(pushrepo, tmp_path)
    g(copy, "tag", "v1", "main")
    adapted(DECLARED)
    got = bash(tag + " && git push origin v1", copy, session_id="s1")
    assert got.kind == kind, got.reason[:300]


# --- round 5: one effect model per invocation, read by every consumer ------------------------------------------------
@pytest.mark.parametrize("writer,kind", [
    # F2: a removal or move of a directory reaches every input under it, though the input's path never appears
    ("mv .claude/githooks {tmp}/moved", "deny"),
    ("mv .claude {tmp}/moved", "deny"),
    ("rm -r .claude/githooks", "deny"),
    ("rmdir .claude/githooks", "deny"),
    ('mv "$NO_SUCH_DIR/githooks" {tmp}/moved', "deny"),   # its name is an ancestor's name, wherever its directory is
    ("cp -r {src}/githooks .claude/", "deny"),            # a recursive copy writes the subtree it lands in
    ("python3 -c \"import shutil; shutil.rmtree('.claude/githooks')\"", "deny"),
    ("printf x > tmp/a.txt", "allow"),                    # control: a disjoint file write
    ("mv tmp/a.txt tmp/b.txt", "allow"),
    ("rm -r tmp/sub", "allow"),
    ("cp -r {src}/githooks tmp/", "allow"),
    ("mv .claude/githooks-old {tmp}/moved", "allow"),     # a sibling whose name only starts like the input's directory
])
def test_a_subtree_effect_reaches_every_input_under_it(tmp_path, writer, kind):
    repo = make_repo(tmp_path)
    plant_entry(repo)
    write(repo, "tmp/a.txt", "a\n")
    (repo / "tmp" / "sub").mkdir()
    src = tmp_path / "src"
    write(src, "githooks/commit-msg", "x\n")
    command = writer.replace("{src}", posix(src)).replace("{tmp}", posix(tmp_path))
    got = bash(command + "; git commit -q --allow-empty -m y", repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


def _plain_home(tmp_path, monkeypatch):
    """The hook process's own home, with no git configuration of its own beyond what a case writes."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    return home


def test_an_inline_home_changes_what_the_push_sends(pushrepo, adapted, tmp_path, monkeypatch):
    """F3: push planning reads the configuration git runs with. Another HOME's gitconfig makes `git push origin`
    send main rather than the branch the shell stands on, so a same-call move of main changes what it sends."""
    _plain_home(tmp_path, monkeypatch)
    copy, base = _side_copy(pushrepo, tmp_path)
    other = tmp_path / "other"
    write(other, ".gitconfig", '[remote "origin"]\n\tpush = refs/heads/main:refs/heads/main\n')
    adapted(DECLARED)
    move = "git update-ref refs/heads/main %s && " % base
    got = bash(move + "HOME=%s git push origin" % posix(other), copy, session_id="s1")
    assert got.denied, got.reason[:300]
    assert bash(move + "git push origin", copy, session_id="s1").kind == "allow"  # control: it sends side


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
    write(repo, "a.txt", "b\n")
    alt(repo, Path(repo, ".git", "index-other"), "read-tree", "HEAD")
    plant_entry(repo)
    g(repo, "config", "--unset", "core.hooksPath")
    command = "cat .git/index-other > .git/index && " + launch.format(other=posix(other))
    got = bash(command, repo, session_id="s1")
    assert got.kind == kind, got.reason[:300]


@pytest.mark.parametrize("command,kind", [
    # F4: both push checks read one ref-effect set through one symmetric overlap
    ("git update-ref refs/remotes/origin/main BASE && git push origin main", "deny"),  # the upstream the range reads
    ("git fetch -q --tags origin && git push origin v1", "deny"),     # a write into the tag namespace
    ("git fetch -q origin 'refs/tags/*:refs/tags/*' && git push origin v1", "deny"),
    ("git update-ref refs/remotes/origin/other BASE && git push origin main", "allow"),  # disjoint controls
    ("git fetch -q --tags origin && git push origin main", "allow"),
])
def test_both_push_checks_read_one_ref_effect_set(pushrepo, adapted, tmp_path, command, kind):
    copy, base = _side_copy(pushrepo, tmp_path)
    g(copy, "tag", "v1", "main")
    adapted(DECLARED)
    got = bash(command.replace("BASE", base), copy, session_id="s1")
    assert got.kind == kind, got.reason[:300]


def _config_write_reaches(tmp_path, rest, other=False):
    """Whether the guard reads `git config <rest>` (run in another repository when `other`) as a write that may change
    the hooks path the commit in the first repository runs."""
    import _git_commit
    import dangerous_shell_guard as guard
    repo, elsewhere = make_repo(tmp_path), make_repo(tmp_path, "other")
    command = "git %s config %s" % ("-C " + posix(elsewhere) if other else "", rest)
    call = _git_commit.git_invocations(command, str(repo))[0]
    return bool(guard._config_write(call, str(repo), {}, []))


@pytest.mark.parametrize("flag,reaches", [
    # round 7 F2: git reads an option by its unique prefix, so a scope typed short is the scope
    ("--global", True), ("--glob", True), ("--syst", True), ("--local", False), ("--lo", False),
])
def test_a_config_scope_reaches_every_repository_by_any_prefix(tmp_path, flag, reaches):
    assert _config_write_reaches(tmp_path, flag + " core.hooksPath elsewhere", other=True) is reaches, flag


@pytest.mark.parametrize("rest", ["--edit", "--ed", "--rename-sec foo include", "--remove-sec include",
                                  "--unset-a core.hooksPath"])
def test_a_config_write_option_reads_by_any_prefix(tmp_path, rest):
    assert _config_write_reaches(tmp_path, rest) is True, rest
