"""git's options as data (`hooks/_git_options.py`): one global-option table with one reader, and subcommand tables the
write grammar, the guard and the replay read through `_shell_lex.options`. Each user of the global table must find the
same subcommand, and every option a table calls risky must be one its table can produce.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
TOOLS = HOOKS.parent / "tools"
sys.path.insert(0, str(HOOKS))
import _git_commit  # noqa: E402
import _git_options as table  # noqa: E402
import _shell_writes as writes  # noqa: E402
from _shell_lex import options  # noqa: E402


def _replay():
    spec = importlib.util.spec_from_file_location("floor_replay_under_test", TOOLS / "floor_replay.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(TOOLS))
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("args,names,at", [
    (["status"], [], 0),
    (["-C", "d", "--git-dir=g", "--bare", "log"], ["-C", "--git-dir", "--bare"], 4),
    (["--git-dir", "g", "-c", "k=v", "commit"], ["--git-dir", "-c"], 4),
    (["--exec-path", "status"], ["--exec-path"], 1),
    (["--exec-path=/x", "status"], ["--exec-path"], 1),
    (["-C"], ["-C"], 1),
    (["--attr-source", "t", "status"], ["--attr-source"], 2),
    (["-c=x", "status"], ["-c=x"], 1),
    (["--work-tree=w"], ["--work-tree"], 1),
    ([None, "status"], [None], 1),
])
def test_the_one_global_reader_finds_the_subcommand_git_finds(args, names, at):
    found, index = table.leading(args)
    assert ([option.name for option in found], index) == (names, at), args


@pytest.mark.parametrize("name", sorted(table.GLOBAL_VALUE))
def test_every_user_of_the_global_table_finds_the_same_subcommand(name):
    """The value word of a global option is never the subcommand, for the floor's parser, the write grammar and the
    replay's read targeting alike (round 7 F2: three copies of this list disagreed)."""
    value = "user.name=t" if name == "-c" else "x"
    words = [name, value, "--no-pager", "status"]
    assert table.leading(words)[1] == 3
    parsed = _git_commit.git_invocation("git " + " ".join(words))
    assert parsed is not None and parsed[0][0] == "status", name
    _effective, _git_dir, sub, _rest = _replay()._git_read_target(words)
    assert sub == "status", name
    assert _git_commit._subcommand(words) == "status", name  # the key of run_git's read-only memo
    # the grammar reads `status` as a read (`[]`); a value read as the subcommand is unknown (None), as is the one
    # global option that may name any configuration
    assert writes._git_writes(words) == (None if name == "--config-env" else []), name


@pytest.mark.parametrize("words,cwd,git_dir,sub", [
    (["-C", "d", "status"], "/w/d", None, "status"),
    (["-C", "a", "-C", "b", "log", "-1"], "/w/a/b", None, "log"),
    (["--git-dir", "g", "status"], "/w", "g", "status"),
    (["--git-dir=g", "--no-pager", "-c", "k=v", "log"], "/w", "g", "log"),
    (["--namespace", "n", "-C", "d", "--exec-path", "status"], "/w/d", None, "status"),
    (["-Cd", "status"], "/w", None, "status"),   # git rejects an attached -C: it names no directory
    (["--git-dir"], "/w", None, None),
])
def test_the_replays_read_target_is_what_the_one_global_reader_reads(words, cwd, git_dir, sub):
    effective, got_dir, got_sub, rest = _replay()._git_read_target(words, cwd="/w")
    assert (effective.replace("\\", "/"), got_dir, got_sub) == (cwd, git_dir, sub), words
    assert rest == (words[table.leading(words)[1] + 1:] if sub else []), words


# Every set of option keys the grammar tests against a parsed call, with the table row its keys come from.
KEY_SETS = ([("RISKY", sub, keys) for sub, keys in table.RISKY.items()]
            + [("WORKTREE_OPTIONS", sub, keys) for sub, keys in table.WORKTREE_OPTIONS.items()]
            + [("CONFIG_WRITE_FLAGS", "config", table.CONFIG_WRITE_FLAGS),
               ("CONFIG_READ_FLAGS", "config", table.CONFIG_READ_FLAGS)])


@pytest.mark.parametrize("name,sub,keys", KEY_SETS, ids=["%s[%s]" % (name, sub) for name, sub, _ in KEY_SETS])
def test_every_key_a_set_names_is_one_its_table_can_produce(name, sub, keys):
    """A key a renamed or dropped table entry no longer produces would silently stop matching. `options` reads any
    typed letter as a flag, so a one-letter key is always producible; a long name must be one the row lists."""
    _short, long, long_values, aliases, _optional = (list(table.GIT_OPTIONS[sub]) + [None, ""])[:5]
    producible = set(long) | set(long_values) | set((aliases or {}).values())
    assert {key for key in keys if len(key) > 1} <= producible, (name, sub)


@pytest.mark.parametrize("sub", sorted(table.RISKY))
def test_a_prefix_of_a_risky_long_option_reads_as_it(sub):
    names = table.GIT_OPTIONS[sub][1] + table.GIT_OPTIONS[sub][2]
    for name in (key for key in table.RISKY[sub] if len(key) > 1 and key in names):
        assert name in options(["--" + name[:-1]], *table.GIT_OPTIONS[sub]).flags, (sub, name)
