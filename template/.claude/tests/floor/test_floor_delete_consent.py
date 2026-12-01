"""A recursive delete the floor sees no loss in, but cannot prove regenerable, passes to the runtime's consent check.

The floor denies what it observes losing (unsaved git work, a peer's folder, the project and the roots above it, a path
it cannot read). A folder no repository holds loses nothing the floor can see, so whether the owner wants it gone is
the runtime's call: the classifier in `auto`, the prompt in `default`. Where no such check runs after the hook
(`bypassPermissions`, `dontAsk`, `acceptEdits`, `plan`, no mode), the floor still denies and names the dispatcher. An
allow rule for the delete program skips the runtime's check, so the floor forces the prompt itself (`ask`).

Placeholders: the plant is `conftest.plant` (a project with one commit); the folder is outside every repository and
outside the guard's temp dir.
"""
import json
from pathlib import Path
from unittest import mock

import pytest

from case import bash
from conftest import git, write

CONSENT_MODES = ("auto", "default")
NO_CHECK_MODES = ("bypassPermissions", "dontAsk", "acceptEdits", "plan", None, "someFutureMode")


def _posix(path):
    return str(path).replace("\\", "/")


def _mode(mode):
    return {} if mode is None else {"permission_mode": mode}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A user home with no settings: the allow rules the floor reads come only from what a case plants."""
    root = tmp_path / "home"
    (root / ".claude").mkdir(parents=True)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(root))
    return root


def _allow(settings_dir, *rules, name="settings.json"):
    settings_dir.mkdir(parents=True, exist_ok=True)
    (settings_dir / name).write_text(json.dumps({"permissions": {"allow": list(rules)}}), encoding="utf-8")


@pytest.fixture
def unheld(plant, home, tmp_path):
    """Files no repository holds, in a folder outside every checkout and outside the guard's temp dir."""
    folder = tmp_path / "downloads" / "llama.cpp-b1"
    for name in ("llama-server.exe", "ggml.dll", "README.txt"):
        write(folder, name, "binary %s\n" % name)
    return folder


@pytest.mark.parametrize("mode", CONSENT_MODES)
def test_a_folder_no_repository_holds_passes_where_the_runtime_judges_consent(plant, unheld, mode):
    got = bash("rm -rf %s" % _posix(unheld), plant, **_mode(mode))
    assert got.kind == "allow", got.reason


@pytest.mark.parametrize("mode", NO_CHECK_MODES)
def test_the_same_folder_denies_where_no_check_runs_and_names_the_dispatcher(plant, unheld, mode):
    got = bash("rm -rf %s" % _posix(unheld), plant, **_mode(mode))
    assert got.denied and "dispatcher" in got.reason
    assert "! <command>" not in got.reason


def test_two_unheld_folders_pass_together_and_a_loss_among_them_denies(plant, unheld, tmp_path):
    other = tmp_path / "downloads" / "model"
    write(other, "weights.gguf", "weights\n")
    both = "rm -rf %s %s" % (_posix(unheld), _posix(other))
    assert bash(both, plant, permission_mode="auto").kind == "allow"
    assert bash(both + " " + _posix(plant), plant, permission_mode="auto").denied


@pytest.mark.parametrize("where,rule", [
    ("home", "Bash(rm *)"), ("home", "Bash(rm:*)"), ("home", "Bash"), ("home", "Bash(*)"),
    ("project", "Bash(rm *)"), ("local", "Bash(rm *)"),
])
@pytest.mark.parametrize("mode", CONSENT_MODES)
def test_an_allow_rule_for_rm_skips_the_runtime_check_so_the_floor_asks(plant, home, unheld, mode, where, rule):
    folder = {"home": home / ".claude", "project": plant / ".claude", "local": plant / ".claude"}[where]
    _allow(folder, rule, name="settings.local.json" if where == "local" else "settings.json")
    got = bash("rm -rf %s" % _posix(unheld), plant, **_mode(mode))
    assert got.kind == "ask", got.reason


@pytest.mark.parametrize("rule", ["Bash(git status *)", "Bash(rmdir *)", "PowerShell(Remove-Item *)", "Skill(commit)"])
def test_a_rule_for_another_program_or_tool_leaves_the_runtime_check_in_place(plant, home, unheld, rule):
    _allow(home / ".claude", rule)
    assert bash("rm -rf %s" % _posix(unheld), plant, permission_mode="auto").kind == "allow"


def test_a_settings_file_the_floor_cannot_parse_reads_as_a_possible_skip(plant, home, unheld):
    (home / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    assert bash("rm -rf %s" % _posix(unheld), plant, permission_mode="auto").kind == "ask"


def test_the_powershell_tool_reads_its_own_rules(plant, home, unheld):
    command = "Remove-Item -Recurse -Force %s" % _posix(unheld)
    assert bash(command, plant, tool="PowerShell", permission_mode="auto").kind == "allow"
    _allow(home / ".claude", "Bash(rm *)")
    assert bash(command, plant, tool="PowerShell", permission_mode="auto").kind == "allow"
    _allow(home / ".claude", "PowerShell(Remove-Item *)")
    assert bash(command, plant, tool="PowerShell", permission_mode="auto").kind == "ask"
    assert bash(command, plant, tool="PowerShell", permission_mode="bypassPermissions").denied


# --- What the floor still denies in a mode that runs a consent check: a loss it observes ---------------------------


def _loss_denies(plant, command, token, mode="auto"):
    got = bash(command, plant, permission_mode=mode)
    assert got.denied, got.reason
    assert token in got.reason, got.reason
    assert "! <command>" not in got.reason, got.reason
    return got


def test_the_project_and_the_roots_above_it_deny_in_auto(plant, home):
    _loss_denies(plant, "rm -rf %s" % _posix(plant), "project")
    _loss_denies(plant, "rm -rf %s" % _posix(plant.parent), "project")
    _loss_denies(plant, "rm -rf %s" % _posix(home), "root")


def test_a_registered_worktree_with_unsaved_commits_denies_in_auto_and_names_the_bundle(plant, home):
    git(plant, "worktree", "add", "-q", "--detach", ".claude/worktrees/w1")
    _loss_denies(plant, "rm -rf .claude/worktrees/w1", "bundle")


def test_a_peers_worktree_denies_in_auto(plant, home):
    import peer_message_guard
    git(plant, "worktree", "add", "-q", "--detach", ".claude/worktrees/w2")
    peer = [{"cwd": _posix(plant / ".claude" / "worktrees" / "w2"), "sessionId": "5eed5eed-aaaa-4bbb-8ccc-0000000000aa",
             "name": "peer"}]
    with mock.patch.object(peer_message_guard, "live_sessions", return_value=peer):
        _loss_denies(plant, "rm -rf .claude/worktrees/w2", "live session")
        _loss_denies(plant, "rm -rf %s/.claude/worktrees/w2" % _posix(plant), "live session")


def test_a_peer_working_in_an_unheld_folder_denies_in_auto(plant, unheld):
    import peer_message_guard
    peer = [{"cwd": _posix(unheld), "sessionId": "5eed5eed-aaaa-4bbb-8ccc-0000000000bb", "name": "peer"}]
    with mock.patch.object(peer_message_guard, "live_sessions", return_value=peer):
        _loss_denies(plant, "rm -rf %s" % _posix(unheld), "live session")


def test_a_repository_outside_scratch_denies_in_auto_and_names_the_scratch_step(plant, home, tmp_path):
    repo = tmp_path / "downloads" / "clone"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    write(repo, "a.txt")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "unpushed")
    _loss_denies(plant, "rm -rf %s" % _posix(repo), ".claude/scratch")
    holder = tmp_path / "downloads"
    _loss_denies(plant, "rm -rf %s" % _posix(holder), ".claude/scratch")


def test_a_repository_in_scratch_with_unpushed_commits_denies_in_auto_and_names_the_push(plant, home):
    clone = plant / ".claude" / "scratch" / "work" / "clone"
    clone.mkdir(parents=True)
    git(clone, "init", "-q")
    write(clone, "a.txt")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "unpushed")
    _loss_denies(plant, "rm -rf .claude/scratch/work", "push")


def test_a_folder_inside_the_project_repository_denies_in_auto(plant, home):
    write(plant, "notes_old/a.txt")
    _loss_denies(plant, "rm -rf notes_old", "repository")


@pytest.mark.parametrize("command", ["rm -rf $UNSET/x", "rm -rf ~/x", "rm -rf .claude/scratch/*/x"])
def test_a_path_the_floor_cannot_read_denies_in_auto_and_says_to_spell_it_out(plant, home, command):
    _loss_denies(plant, command, "literal path")


def test_a_denied_delete_in_a_consent_mode_never_hands_the_owner_a_command(plant, home):
    got = bash("rm -rf %s" % _posix(plant), plant, permission_mode="auto")
    assert got.denied and "`!" not in got.reason


# --- A git loss the floor cannot read takes the same route; a drive format never does -------------------------------

FORCE_PUSH = "git push --force origin main"
# One call per git site whose loss the floor cannot read, and the rule that covers its program.
UNREAD_GIT = [
    (FORCE_PUSH, "Bash(git push *)"), ("git push origin --delete old", "Bash(git push *)"),
    ("git reflog expire --expire=now --all", "Bash(git reflog *)"), ("git reflog delete HEAD@{0}", "Bash(git reflog *)"),
    ("git gc --prune=now", "Bash(git gc *)"), ("git filter-branch -- --all", "Bash(git filter-branch *)"),
    ("git stash clear", "Bash(git stash *)"), ("git clean -f", "Bash(git clean *)"),
]
# A git site whose loss the floor observes keeps its agent step in every mode.
OBSERVED_GIT = [("git reset --hard", "git reset --keep"), ("git stash drop", "refs/preserve")]


@pytest.fixture
def dirty(plant, home):
    """A clone with an uncommitted edit and an unreferenced stash entry: the two losses the floor observes."""
    write(plant, "README.md", "edited\n")
    write(plant, "scratch_note.txt", "x\n")
    git(plant, "add", "scratch_note.txt")
    git(plant, "stash", "push", "-q", "-m", "wip")
    git(plant, "update-ref", "-d", "refs/stash")
    write(plant, "README.md", "edited again\n")
    return plant


@pytest.mark.parametrize("command,rule", UNREAD_GIT)
@pytest.mark.parametrize("mode", CONSENT_MODES)
def test_a_git_loss_the_floor_cannot_read_passes_where_the_runtime_judges_consent(plant, home, command, rule, mode):
    got = bash(command, plant, **_mode(mode))
    assert got.kind == "allow", got.reason


@pytest.mark.parametrize("command,rule", UNREAD_GIT)
@pytest.mark.parametrize("mode", CONSENT_MODES)
def test_an_allow_rule_for_the_git_subcommand_skips_the_runtime_check_so_the_floor_asks(plant, home, command, rule,
                                                                                         mode):
    _allow(home / ".claude", rule)
    got = bash(command, plant, **_mode(mode))
    assert got.kind == "ask", got.reason


@pytest.mark.parametrize("rule", ["Bash(git status *)", "Bash(git push *)", "Bash(rm *)", "PowerShell(git push *)"])
def test_a_rule_for_another_subcommand_or_tool_leaves_the_runtime_check_in_place(plant, home, rule):
    _allow(home / ".claude", rule)
    command = "git gc --prune=now"
    assert bash(command, plant, permission_mode="auto").kind == "allow"


def test_a_rule_naming_git_whole_or_with_an_option_skips_the_runtime_check(plant, home):
    for rule in ("Bash(git *)", "Bash(git:*)", "Bash", "Bash(git -C * push *)"):
        _allow(home / ".claude", rule)
        assert bash(FORCE_PUSH, plant, permission_mode="auto").kind == "ask", rule


@pytest.mark.parametrize("command,rule", UNREAD_GIT)
@pytest.mark.parametrize("mode", NO_CHECK_MODES)
def test_the_same_git_loss_denies_where_no_check_runs_and_names_the_dispatcher(plant, home, command, rule, mode):
    got = bash(command, plant, **_mode(mode))
    assert got.denied and "dispatcher" in got.reason, got.reason
    assert "! <command>" not in got.reason, got.reason


def test_a_force_push_in_auto_with_a_push_rule_asks_and_in_bypass_denies_naming_the_dispatcher(plant, home):
    _allow(home / ".claude", "Bash(git push *)")
    assert bash(FORCE_PUSH, plant, permission_mode="auto").kind == "ask"
    got = bash(FORCE_PUSH, plant, permission_mode="bypassPermissions")
    assert got.denied and "dispatcher" in got.reason


def test_a_drive_format_denies_in_every_mode_even_with_an_allow_rule(plant, home):
    _allow(home / ".claude", "Bash(format *)", "Bash")
    for mode in CONSENT_MODES + NO_CHECK_MODES:
        got = bash("format D: /q", plant, **_mode(mode))
        assert got.denied, (mode, got.reason)


@pytest.mark.parametrize("command,step", OBSERVED_GIT)
@pytest.mark.parametrize("mode", CONSENT_MODES)
def test_a_git_loss_the_floor_observes_denies_in_a_consent_mode_with_its_agent_step(dirty, home, command, step, mode):
    _allow(home / ".claude", "Bash(git *)")
    got = bash(command, dirty, **_mode(mode))
    assert got.denied and step in got.reason, got.reason
    assert "dispatcher" not in got.reason, got.reason


def test_a_git_ask_in_one_call_does_not_hide_a_deny_in_the_same_call(plant, home):
    _allow(home / ".claude", "Bash(git push *)")
    got = bash("git push --force origin main && rm -rf %s" % _posix(plant), plant, permission_mode="auto")
    assert got.denied


@pytest.fixture
def away(plant, monkeypatch):
    """An armed `/overnight` run for this session: the owner is away, so no one answers a prompt."""
    import time
    sid = "overnight-session-0001"
    marker = plant / ".claude" / "scratch" / "overnight" / ("active-%s.json" % sid)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"session_id": sid, "armed_at": time.time() - 60, "goal": "run unattended"}),
                      encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(plant))
    return sid


def test_an_ask_while_the_owner_is_away_denies_so_the_run_parks_it(plant, home, unheld, away):
    _allow(home / ".claude", "Bash(rm *)")
    got = bash("rm -rf %s" % _posix(unheld), plant, permission_mode="auto", session_id=away)
    assert got.denied, got.reason


def test_another_session_s_overnight_run_leaves_this_session_s_ask(plant, home, unheld, away):
    _allow(home / ".claude", "Bash(rm *)")
    got = bash("rm -rf %s" % _posix(unheld), plant, permission_mode="auto", session_id="interactive-session-0002")
    assert got.kind == "ask", got.reason
