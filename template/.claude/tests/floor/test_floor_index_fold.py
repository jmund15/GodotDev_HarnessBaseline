"""The commit fold and the same-command index-write deny: rows of the game project's
`test_git_guardrails_index_fold.py`.

The floor folds a tracked `git add -- <paths> && git commit` into a pathspec commit before any check judges it,
and judges the folded command; an index write it cannot fold still denies the commit after it (the index-write
deny stays until the owner rules on its drop-list entry, D-IW).
"""
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

import _git_commit as seam
import _shell_walk as walk
from case import bash


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture(scope="module")
def committed(tmp_path_factory):
    root = tmp_path_factory.mktemp("fold_tpl")
    git(root, "init", "-q")
    git(root, "config", "user.name", "Proof")
    git(root, "config", "user.email", "proof@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    (root / "tracked file.txt").write_text("before\n", encoding="utf-8")
    (root / ".claude").mkdir()
    (root / ".claude" / "a.json").write_text("{}\n", encoding="utf-8")
    (root / ".claude" / "baseline.lock.json").write_text("{}\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    return root


@pytest.fixture
def repo(tmp_path, monkeypatch, committed):
    shutil.copytree(committed, tmp_path, dirs_exist_ok=True)
    (tmp_path / "tracked file.txt").write_text("after\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("prefix", ["", "printf '%s' x; ", "printf '%s' x > message.txt; ",
                                    "cat > message.txt <<'EOF'\nbody: git add fake && git commit -m fake\nEOF\n"])
def test_tracked_add_folds_before_the_checks(repo, prefix):
    got = bash(prefix + "git add -- 'tracked file.txt' && git commit -m change", repo, timeout=120000)
    assert got.kind == "rewrite", got.reason
    command = got.updated["command"]
    assert "git add" not in seam.executable_text(command)
    assert seam.parse_commit_args(seam.commit_invocations(command, str(repo))[0].rest)[2] == ["tracked file.txt"]
    assert got.updated.get("timeout") is None or got.updated["timeout"] == 120000
    assert git(repo, "diff", "--cached", "--name-only") == ""


def test_the_rewrite_keeps_every_other_tool_input_key(repo):
    from case import decide
    got = decide({"tool_name": "Bash", "cwd": str(repo), "session_id": "s",
                  "tool_input": {"command": "git add -- 'tracked file.txt' && git commit -m change", "timeout": 120000}})
    assert got.kind == "rewrite" and got.updated["timeout"] == 120000


@pytest.mark.parametrize("write", ["git add new.txt", "git add -A", "git reset -- tracked\\ file.txt", "git rm missing",
                                   "git stash push"])
def test_nonfoldable_index_writes_stay_denied(repo, write):
    (repo / "new.txt").write_text("new", encoding="utf-8")
    got = bash(write + " && git commit -m change", repo)
    assert got.denied and ("runs earlier" in got.reason or "BLOCKED" in got.reason)


def test_read_only_mention_is_unchanged(repo):
    assert bash("printf '%s' 'git add x && git commit -m x'", repo).kind == "allow"


def test_distinct_repositories_do_not_fold(repo):
    assert seam.fold_tracked_adds("git add -- 'tracked file.txt' && git -C elsewhere commit -m change", str(repo)) is None


def test_pwd_resolves_after_cd_and_in_the_check(repo):
    command = 'git -C "$PWD" commit -m change -- "tracked file.txt"'
    assert Path(seam.commit_invocations(command, str(repo))[0].cwd).resolve() == repo.resolve()
    assert bash(command, repo).kind == "allow"
    command = "cd " + shlex.quote(str(repo)) + ' && M=$(pwd) && W=$M && git -C "$W" commit -m change'
    assert Path(seam.commit_invocations(command, "/")[0].cwd).resolve() == repo.resolve()


@pytest.mark.parametrize("use", ('"$W"', '"${W}"'))
def test_a_variable_assigned_after_the_git_call_does_not_name_its_repo(repo, use):
    """`git -C` runs before the assignment, so the shell's `-C` operand is the inherited value, not the repo."""
    target = shlex.quote(str(repo))
    assert seam.commit_invocations('git -C %s commit -m change; W=%s' % (use, target), "/")[0].cwd is None
    assert Path(seam.commit_invocations('W=%s; git -C %s commit -m change' % (target, use), "/")[0].cwd).resolve() == repo.resolve()


# `git -C` reads the same engine: an assignment in a subshell never reaches the parent, and one behind `&&`,
# `||` or a control-flow body may be skipped, so the checkout stays unresolved.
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
def test_a_subshell_or_skipped_assignment_never_names_the_git_checkout(repo, command, monkeypatch):
    monkeypatch.delenv("W", raising=False)
    call = seam.git_invocations(command, str(repo))[0]
    assert call.cwd is None, call.cwd


# A GIT_* export reaches a commit only from the shell that runs the commit: a subshell, a background list and a
# skipped `||` alternative hand it nothing.
EXPORT_OUTSIDE_THE_COMMITS_SHELL = [
    "(export GIT_INDEX_FILE=/alt.index); git commit -m x",
    "export GIT_INDEX_FILE=/alt.index & git commit -m x",
    "true || export GIT_INDEX_FILE=/alt.index; git commit -m x",
]


@pytest.mark.parametrize("command", EXPORT_OUTSIDE_THE_COMMITS_SHELL)
def test_a_git_export_outside_the_commits_shell_never_reaches_it(repo, command, monkeypatch):
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    call = seam.git_invocations(command, str(repo))[0]
    assert call.git_env == {}, call.git_env


def test_an_unconditional_git_export_still_reaches_the_commit(repo, monkeypatch):
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    call = seam.git_invocations("export GIT_INDEX_FILE=/alt.index; git commit -m x", str(repo))[0]
    assert call.git_env == {"GIT_INDEX_FILE": "/alt.index"}, call.git_env


# A point the walk cannot read (a sourced file, an unresolved program word, an `eval` of a value, a DEBUG trap, a
# function or loop body that may set anything) drops every value. The names the shell had exported stay unprovable
# rather than vanishing: an absent GIT_INDEX_FILE reads as the default index, which judges content the commit never
# had. Each row is one unknown kind the engine names.
UNKNOWN_VALUE_POINTS = [
    "source ./env.sh",
    "$PE_UNSET_TOOL --check",
    'eval "$PE_UNSET_SETUP"',
    "trap 'echo hi' DEBUG",
    "f() { $1; }",
    "f() { :; }; f",
    'for t in a b; do "$t"; done',
]


@pytest.mark.parametrize("unknown", UNKNOWN_VALUE_POINTS)
def test_a_known_git_export_stays_unprovable_after_a_point_the_walk_cannot_read(repo, unknown, monkeypatch):
    for name in ("GIT_INDEX_FILE", "PE_UNSET_TOOL", "PE_UNSET_SETUP"):
        monkeypatch.delenv(name, raising=False)
    command = "export GIT_INDEX_FILE=/alt.index; %s; git commit -m x" % unknown
    call = seam.git_invocations(command, str(repo))[-1]
    assert call.git_env["GIT_INDEX_FILE"] == walk._UNPROVABLE, call.git_env
    assert seam.resolve_index(call.git_env, call.cwd)[0] is None


def test_a_function_call_may_export_the_index_so_an_absolute_dash_C_commit_denies(repo):
    """A later call of a function the call defined runs a body the walk does not read there, so the index it may
    export stays unprovable; the absolute `-C` names the repository, so the commit reaches that check."""
    command = "f() { export GIT_INDEX_FILE=/alt.index; }; f; git -C %s commit -m x" % shlex.quote(str(repo))
    call = seam.git_invocations(command, "/")[-1]
    assert call.git_env["GIT_INDEX_FILE"] == walk._UNPROVABLE, call.git_env
    got = bash(command, repo)
    assert got.denied and "GIT_INDEX_FILE" in got.reason, got.reason


def test_a_sourced_files_own_export_is_unprovable_too(repo, monkeypatch):
    """The call cannot read a sourced file, so a GIT_* name it never exported is no more provable than one it did."""
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    call = seam.git_invocations("source ./env.sh; git commit -m x", str(repo))[-1]
    assert call.git_env["GIT_INDEX_FILE"] == walk._UNPROVABLE, call.git_env


def test_an_absolute_dash_C_names_its_repo_without_the_shells_directory(repo):
    """A point the walk cannot read leaves no PWD; an absolute `-C` names its repository anyway, as the shell runs
    it, so the commit guards can still read the repo it targets."""
    call = seam.commit_invocations("source ./env.sh; git -C %s commit -m x" % shlex.quote(str(repo)), "/")[0]
    assert Path(call.cwd).resolve() == repo.resolve(), call.cwd


@pytest.mark.parametrize("command", ['cd $NOPE_X; echo $(git restore .)', 'cd $NOPE_X; git restore .',
                                     'cd "$TEMP/nope_xyz_123"; git restore .'])
def test_an_unknown_directory_never_reads_the_checking_process_pwd(repo, command, monkeypatch):
    monkeypatch.delenv("NOPE_X", raising=False)
    monkeypatch.setenv("PWD", str(repo))
    calls = seam.git_invocations(command, str(repo))
    assert calls and all(call.cwd is None for call in calls), [call.cwd for call in calls]


def test_a_certain_assignment_still_names_the_git_checkout(repo):
    target = shlex.quote(str(repo))
    for command in ('W=%s; git -C "$W" status', 'W=%s && git -C "$W" status',
                    'false || W=%s; git -C "$W" status',  # `false` always fails, so the alternative always runs
                    'if true; then\nW=%s\ngit -C "$W" status\nfi', '(W=%s; git -C "$W" status)'):
        assert Path(seam.git_invocations(command % target, "/")[0].cwd).resolve() == repo.resolve(), command


@pytest.mark.parametrize("command", [
    "git add -- 'tracked file.txt' && git commit -m change -- .claude/baseline.lock.json",
    "git -c core.autocrlf=true add -- 'tracked file.txt' && git commit -m change",
    "NOTE='please add data' git add -- 'tracked file.txt' && git commit -m change",
    "NOTE='git add -- tracked' git add -- 'tracked file.txt' && git commit -m change",
    "git add -- 'tracked file.txt' && git commit -F \"$(cat <<'EOF'\nmessage\nEOF\n)\"",
])
def test_fold_preserves_staging_intent_config_assignments_and_captured_heredocs(repo, command):
    assert seam.fold_tracked_adds(command, str(repo)) is None


@pytest.mark.parametrize("suffix", [" # note", " 2>&1 # note"])
def test_comment_fold_never_publishes_a_peers_index(repo, suffix):
    (repo / "peer.txt").write_text("peer\n", encoding="utf-8")
    git(repo, "add", "peer.txt")
    command = seam.fold_tracked_adds("git add -- 'tracked file.txt' && git commit -m change" + suffix, str(repo))
    assert command is not None
    assert seam.parse_commit_args(seam.commit_invocations(command, str(repo))[0].rest)[2] == ["tracked file.txt"]
    shell = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else "bash"
    proc = subprocess.run([shell, "-c", command], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD") == "tracked file.txt"
    assert git(repo, "diff", "--cached", "--name-only") == "peer.txt"


def test_fold_of_a_quoted_glob_uses_a_git_pathspec(repo):
    folded = seam.fold_tracked_adds("git add -- '.claude/*.json' && git commit -m change", str(repo))
    assert seam.parse_commit_args(seam.commit_invocations(folded, str(repo))[0].rest)[2] == [".claude/*.json"]


@pytest.mark.parametrize("command,expected", [
    ("git -C /peer -C . commit -m x", "/peer"), ("git -C relative -C nested commit -m x", "relative/nested"),
    ('git -C /peer -C "$PWD" commit -m x', "."), ('git -C relative -C "" commit -m x', "relative"),
])
def test_commit_repeated_chdir_resolves_in_order(repo, command, expected):
    invocation = seam.commit_invocations(command, str(repo))[0]
    assert Path(invocation.cwd).resolve() == Path(walk.resolve_cd(str(repo), expected)).resolve()


def nested(body):
    return "bash -c " + shlex.quote(body)


STORED = "git checkout -- 'tracked file.txt'"


@pytest.fixture
def stored(repo):
    git(repo, "hash-object", "-w", "--", "tracked file.txt")
    return repo


def test_nested_checkout_with_stored_evidence_is_judged_on_resolved_facts(stored):
    assert bash(STORED, stored).kind == "allow"
    assert bash(nested(nested(STORED)), stored).kind == "allow"


def test_unresolved_target_borrows_no_evidence(stored, monkeypatch):
    monkeypatch.delenv("S2_UNKNOWN_REPO", raising=False)
    target = stored / "$S2_UNKNOWN_REPO"
    shutil.copytree(stored, target, ignore=shutil.ignore_patterns(target.name))
    assert bash(STORED, target).kind == "allow"
    assert bash('git -C "$S2_UNKNOWN_REPO" restore "tracked file.txt"', stored).denied


def test_launcher_body_is_walked_once(repo, monkeypatch):
    walked = []
    original = seam.literal_launcher_body

    def count(tokens, index):
        body = original(tokens, index)
        if body is not None:
            walked.append(body.body)
        return body
    monkeypatch.setattr(seam, "literal_launcher_body", count)
    import dangerous_shell_guard as dsg
    if getattr(dsg, "literal_launcher_body", None) is original:
        monkeypatch.setattr(dsg, "literal_launcher_body", count)
    assert dsg.git_verdict(nested("git status"), str(repo)) is None  # v1 measured the git check alone
    assert walked == ["git status"]


@pytest.mark.parametrize("rider", [
    'printf "%s" "$(git restore -- peer.txt)"', 'printf "%s" "`git restore -- peer.txt`"', "sudo git restore -- peer.txt",
    "env git restore -- peer.txt", "printf peer.txt | xargs git restore --",
    'S2_TARGET=missing; S2_TARGET=peer.txt; git restore -- "$S2_TARGET"',
], ids=["dollar-substitution", "backticks", "sudo", "env", "xargs", "reassignment"])
def test_hidden_discard_in_a_nested_checkout_still_denies(stored, rider):
    (stored / "peer.txt").write_text("saved base\n", encoding="utf-8")
    git(stored, "add", "--", "peer.txt")
    (stored / "peer.txt").write_text("unsaved edit\n", encoding="utf-8")
    got = bash(nested(STORED + "; " + rider), stored)
    assert got.denied and "`git restore`" in got.reason
