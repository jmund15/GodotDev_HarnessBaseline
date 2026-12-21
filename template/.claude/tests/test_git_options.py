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
from _shell_walk import _UNPROVABLE  # noqa: E402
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


# What a git subcommand writes has one owner, `_git_options.WRITES`; each consumer reads the places it guards from it.
@pytest.mark.parametrize("sub", ["checkout", "switch", "restore", "reset", "rm", "mv", "clean", "stash", "merge", "pull",
                                 "rebase", "cherry-pick", "revert", "am", "apply", "read-tree", "sparse-checkout",
                                 "submodule", "bisect"])
def test_a_work_tree_writer_is_one_the_owner_names(sub):
    assert "tree" in table.writes(sub), sub


@pytest.mark.parametrize("sub", ["fetch", "push", "config", "remote", "gc", "write-tree", "commit-tree", "worktree"])
def test_a_subcommand_that_writes_no_checkout_file_is_no_work_tree_or_index_writer(sub):
    assert not table.writes(sub) & {"tree", "index", "refs"}, sub
    assert table.writes(sub), sub  # it still writes something: the floor's same-call rule counts it


def test_a_subcommand_the_owner_does_not_list_writes_every_place():
    assert table.writes("frobnicate") == table.KINDS


def test_a_read_subcommand_writes_no_place():
    for sub in ("status", "log", "diff", "show", "rev-parse", "ls-files", "merge-base", "init", "format-patch"):
        assert not table.writes(sub) - {"files"}, sub


def test_the_floor_reads_what_a_subcommand_writes_from_the_owner():
    """Each listed subcommand, in the form `git <sub> x`: the floor's same-call rule counts every place but `files`."""
    from _commit_scope import writes_git_state
    for sub in table.WRITES:
        assert writes_git_state(sub, ["x"]) is bool(table.form(sub, ["x"]).kinds - {"files"}), sub
    assert writes_git_state("frobnicate", []) is True


def test_the_write_grammar_reads_its_work_tree_rows_from_the_owner():
    for sub in table.WRITES:
        got = writes._git_writes([sub, "x"])
        if table.form(sub, ["x"]).extra == "any":
            assert got is None, sub
        else:
            assert bool(got and got[0].bound == "worktree") is ("tree" in table.form(sub, ["x"]).kinds), sub


@pytest.mark.parametrize("sub", ["stage", "notes", "patch-id"])
def test_a_subcommand_the_owner_lists_is_proved_inside_the_git_directory(sub):
    assert writes._git_writes([sub, "x"]) == [], sub


def test_every_subcommand_the_guard_denies_in_main_is_one_the_owner_says_writes_a_guarded_place():
    import sidecar_workdir_guard as guard
    main, work = "/srv/proj/repo", "/srv/proj/repo/.claude/worktrees/w1"
    for sub in table.WRITES:
        made = table.form(sub, ["x"])
        hit = guard.bash_violation("git -C %s %s x" % (main, sub), work, guard.parts(work), guard.parts(main), ())
        assert bool(hit) is bool(made.kinds & guard.GUARDED or made.files), (sub, hit)


def test_the_owner_names_the_one_object_writer_the_grammar_classifies_by_name():
    import _git_objects
    assert table.writes(_git_objects.SUBCOMMAND) == frozenset(("objects",))
    assert _git_objects.SUBCOMMAND not in table.WRITES


def test_the_same_call_index_rule_reads_the_index_writers_from_the_owner():
    """`_commit_scope.writes_index`: a later commit of the same call is judged against an index the call changes, for
    each subcommand the owner says writes the index but `commit` (judged itself), in the forms that write it."""
    import _commit_scope as scope
    for sub, kinds in table.WRITES.items():
        if sub in ("stash", "apply", "commit"):
            continue
        assert scope.writes_index([sub, "x"]) is ("index" in kinds), sub
    assert scope.writes_index(["commit", "-m", "x"]) is False
    assert scope.writes_index(["submodule", "deinit", "-f", "x"]) is False
    assert scope.writes_index(["stash"]) is True and scope.writes_index(["stash", "list"]) is False
    assert scope.writes_index(["apply", "p"]) is False and scope.writes_index(["apply", "--cached", "p"]) is True


def test_the_same_call_index_rule_reads_a_subcommand_the_owner_does_not_know_as_writing_the_index():
    """An unlisted or unread subcommand writes every place (`writes`), so the same-call rule and the owner agree (F4)."""
    import _commit_scope as scope
    assert scope.writes_index(["no-such-cmd", "x"]) is True
    assert scope.writes_index(["$X"]) is True
    assert scope.writes_index(["$X", "x"]) is True


@pytest.mark.parametrize("rest,writes_state", [
    ([], False), (["show"], False), (["show", "main"], False), (["exists", "refs/heads/x"], False), (["--all"], False),
    (["-8"], False), (["--date=iso", "-n", "40"], False), (["main", "-5"], False),
    (["expire", "--all"], True), (["delete", "HEAD@{1}"], True), ([_UNPROVABLE], True),
])
def test_reflog_writes_only_where_it_expires_or_deletes(rest, writes_state):
    """`git reflog <ref>` and `git reflog <options>` are `reflog show`, a read."""
    from _commit_scope import writes_git_state
    assert writes_git_state("reflog", rest) is writes_state, rest



# The owner holds each subcommand's forms and the paths it writes: `form(sub, rest)` is what `git <sub> <rest>` writes.
UNREAD = table.UNREAD


@pytest.mark.parametrize("sub,rest,files,extra", [
    # a file named by an operand or an option value: its word's index in `rest`, whether it removes, whether it is a tree
    ("clone", ["x", "y"], [(1, False, True)], ""), ("clone", ["--depth", "1", "x", "y"], [(3, False, True)], ""),
    ("clone", ["--bare", "-b", "main", "x", "y"], [(4, False, True)], ""),
    ("clone", ["x"], [(None, False, True)], ""),                  # lands in the directory git runs in
    ("clone", ["x", UNREAD], [], "any"), ("clone", [UNREAD], [], "any"),
    ("bundle", ["create", "b", "HEAD"], [(1, False, False)], ""), ("bundle", ["create", "-", "HEAD"], [], ""),
    ("bundle", ["verify", "b"], [], ""), ("bundle", ["list-heads", "b"], [], ""),
    ("log", ["--output=o", "-1"], [(0, False, False)], ""), ("log", ["--output", "o"], [(1, False, False)], ""),
    ("diff", ["--stat", "--output", "d"], [(2, False, False)], ""), ("log", ["--out=o"], [(0, False, False)], ""),
    ("log", [UNREAD], [], "file"), ("diff", ["--output", UNREAD], [], "file"), ("log", ["-1"], [], ""),
    ("archive", ["-o", "a.tar", "HEAD"], [(1, False, False)], ""),
    ("archive", ["--output=a.tar", "HEAD"], [(0, False, False)], ""), ("archive", ["HEAD"], [], ""),
    ("format-patch", ["-o", "p", "HEAD~1"], [(1, False, True)], ""),
    ("format-patch", ["--output-directory=p"], [(0, False, True)], ""),
    ("format-patch", ["HEAD~1"], [(None, False, False)], ""), ("format-patch", ["--stdout", "HEAD~1"], [], ""),
    ("init", ["d"], [(0, False, True)], ""), ("init", ["-b", "main", "d"], [(2, False, True)], ""),
    ("init", [], [(None, False, True)], ""),  # the directory git runs in
    ("init", [UNREAD], [], "any"), ("init", ["-q", "--bare", UNREAD], [], "any"),
    ("pack-objects", ["p"], [(0, False, False)], ""), ("pack-objects", ["--stdout"], [], ""),
    ("read-tree", ["--index-output=i", "HEAD"], [(0, False, False)], ""),
    ("worktree", ["add", "w"], [(1, False, True)], ""), ("worktree", ["add", "-b", "x", "w"], [(3, False, True)], ""),
    ("worktree", ["remove", "w"], [(1, True, True)], ""),
    ("worktree", ["move", "a", "b"], [(1, True, True), (2, False, True)], ""),
    ("worktree", ["list"], [], ""), ("worktree", ["prune"], [], ""), ("worktree", ["add"], [], "any"),
    ("worktree", ["add", UNREAD], [], "any"), ("worktree", ["lock", "w"], [], "any"),
    # git's own options (`git worktree add -h`): an unread value of `-b` is one word unless it may split
    ("worktree", ["add", "--orphan", "-b", "x", "w"], [(4, False, True)], ""),
    ("worktree", ["add", "-f", "--lock", "--reason", "r", "w"], [(5, False, True)], ""),
    ("worktree", ["add", "-b", UNREAD, "w"], [(3, False, True)], ""),
    ("worktree", ["add", "w", "-b", "x"], [(1, False, True)], ""),
    ("worktree", ["remove", "-f", "w"], [(2, True, True)], ""),
    ("config", ["-f", "x", "k", "v"], [(1, False, False)], ""), ("config", ["-f", "x", "--get", "k"], [], ""),
    # what the words do not name: an unread word that may be an option, an option that runs a program, a command the
    # owner does not list, a call that moves a git directory
    ("branch", [UNREAD], [], "any"), ("branch", ["--contains", UNREAD], [], ""),
    ("branch", ["--contains", "a", UNREAD], [], "any"),
    ("grep", [UNREAD], [], "any"), ("fetch", [UNREAD], [], "any"), ("status", [UNREAD], [], ""),
    ("log", ["--output=o", UNREAD], [(0, False, False)], "file"), ("frobnicate", [], [], "any"),
    ("submodule", ["foreach", "x"], [], "any"), ("bisect", ["run", "x"], [], "any"),
    ("init", ["--separate-git-dir", "g"], [(None, False, True)], "any"), ("rebase", ["-x", "cmd"], [], "any"),
    ("commit", ["-m", UNREAD], [], ""),
])
def test_the_owner_places_each_file_a_call_writes_and_says_when_it_cannot(sub, rest, files, extra):
    form = table.form(sub, rest)
    assert ([(f.at, f.removed, f.subtree) for f in form.files], form.extra) == (files, extra), (sub, rest, form)
    assert ("files" in form.kinds) is bool(files or extra), (sub, rest, form)


@pytest.mark.parametrize("sub,rest,kinds", [
    ("submodule", ["add", "x", "y"], "config index tree"), ("submodule", ["status"], ""),
    ("submodule", ["update"], "config tree"), ("submodule", [], ""),
    ("stash", ["list"], ""), ("stash", ["show"], ""), ("stash", [], "index refs tree"),
    ("stash", ["pop"], "index refs tree"),
    ("reset", ["--soft"], "index refs"), ("reset", ["--hard"], "index refs tree"), ("reset", ["--ha"], "index refs tree"),
    ("reset", [UNREAD], "index refs tree"), ("reset", ["--soft", UNREAD], "index refs tree"),
    ("restore", ["--staged", "f"], "index"), ("restore", ["-s", UNREAD, "--staged", "f"], "index"),
    ("restore", [UNREAD, "--staged"], "index tree"), ("restore", ["--staged", "--worktree", "f"], "index tree"),
    ("restore", ["f"], "index tree"),
    ("apply", ["--check", "p"], ""), ("apply", ["--cached", "p"], "index"), ("apply", ["--index", "p"], "index tree"),
    ("apply", ["p"], "tree"), ("apply", ["--stat", "--apply", "p"], "tree"),
    ("apply", ["--cached", "--ind", "p"], "index tree"),
    ("branch", ["--list"], ""), ("branch", ["-r"], ""), ("branch", ["x"], "config refs"),
    ("branch", ["-d", "x"], "config refs"), ("branch", ["--contains", "x"], ""),
    ("branch", ["--list", UNREAD], "config refs"), ("branch", ["--show-current"], ""),
    ("tag", ["-l"], ""), ("tag", ["v1"], "refs"), ("tag", ["-d", "v1"], "refs"), ("tag", ["--contains", "x"], ""),
    ("clean", ["-n"], ""), ("clean", ["-fd"], "tree"), ("clean", ["-e", "-n"], "tree"), ("clean", ["-n", UNREAD], "tree"),
    ("rm", ["-n", "x"], ""), ("rm", ["--cached", "x"], "index"), ("rm", ["x"], "index tree"),
    ("mv", ["-n", "a", "b"], ""),
    ("merge", ["--quit"], "refs"), ("merge", ["--continue"], "refs"), ("merge", ["x"], "index refs tree"),
    ("merge", ["-n", "x"], "index refs tree"), ("rebase", ["--quit"], "refs"), ("revert", ["--quit"], "refs"),
    ("add", ["-n", "x"], ""), ("add", ["x"], "index"), ("add", ["--dry", "x"], "index"),
    ("push", ["-n"], ""), ("push", ["--dry-run"], ""), ("push", ["origin"], "remotes"), ("fetch", ["-n"], "remotes"),
    ("fetch", ["--dry-run"], ""), ("commit", ["--dry-run"], ""), ("commit", ["-n"], "index refs"),
    ("hash-object", ["f"], ""), ("hash-object", ["-w", "f"], "objects"), ("hash-object", [UNREAD], "objects"),
    ("config", ["--get", "k"], ""), ("config", ["k", "v"], "config"), ("config", ["k"], ""),
    ("config", ["--unset", "k"], "config"),
    ("reflog", [], ""), ("reflog", ["-8"], ""), ("reflog", ["expire"], "refs"), ("reflog", [UNREAD], "refs"),
    ("symbolic-ref", ["HEAD"], ""), ("symbolic-ref", ["HEAD", "refs/heads/x"], "refs"),
    ("symbolic-ref", ["-d", "HEAD"], "refs"),
    ("notes", ["list"], ""), ("notes", ["add"], "refs"), ("remote", [], ""), ("remote", ["-v"], ""),
    ("remote", ["add", "x", "y"], "config remotes"),
    ("sparse-checkout", ["list"], ""), ("sparse-checkout", ["check-rules"], ""),
    ("sparse-checkout", ["set", "x"], "config index tree"),
    ("status", [UNREAD], ""), ("frobnicate", [], "config index objects refs remotes tree"),
])
def test_the_owner_reads_what_each_form_writes(sub, rest, kinds):
    form = table.form(sub, rest)
    assert " ".join(sorted(form.kinds - {"files"})) == kinds, (sub, rest, sorted(form.kinds))


def test_an_unread_worktree_add_value_that_may_split_names_no_file():
    form = table.form("worktree", ["add", "-b", UNREAD, "w"], splits=[False, False, True, False])
    assert (form.files, form.extra) == ((), "any")


def test_a_word_the_caller_marks_unread_reads_as_an_unread_word():
    assert table.form("log", ["x", "$unprovable"], unread="$unprovable").extra == "file"
    assert table.form("log", ["x", "$unprovable"]).extra == ""
    assert table.form("log", ["x", None]).extra == "file"


def test_every_key_a_file_option_names_is_one_its_table_can_produce():
    for sub, keys in table.FILE_OPTIONS.items():
        _short, long, long_values, aliases, _optional = (list(table.GIT_OPTIONS[sub]) + [None, ""])[:5]
        producible = set(long) | set(long_values) | set((aliases or {}).values()) | set(_short)
        assert set(keys) <= producible, sub


@pytest.mark.parametrize("sub,rest", [
    ("status", []), ("log", ["--output=o"]), ("log", ["--output", "o"]), ("clone", ["x", "y"]), ("clone", ["x"]),
    ("bundle", ["create", "b"]), ("bundle", ["verify", "b"]), ("format-patch", ["HEAD~1"]), ("format-patch", ["--stdout"]),
    ("submodule", ["add", "x", "y"]), ("submodule", ["status"]), ("stash", ["list"]), ("stash", []),
    ("reset", ["--soft"]), ("reset", ["--hard"]), ("restore", ["--staged", "f"]), ("apply", ["--check", "p"]),
    ("apply", ["--cached", "p"]), ("branch", ["--list"]), ("branch", ["x"]), ("tag", ["-l"]), ("tag", ["v1"]),
    ("clean", ["-n"]), ("clean", ["-f"]), ("add", ["-n", "x"]), ("add", ["x"]), ("push", ["-n"]), ("push", ["origin"]),
    ("fetch", []), ("config", ["--get", "k"]), ("config", ["k", "v"]), ("reflog", []), ("reflog", ["expire"]),
    ("worktree", ["list"]), ("worktree", ["add", "w"]), ("hash-object", ["f"]), ("hash-object", ["-w", "f"]),
    ("merge", ["--quit"]), ("merge", ["x"]), ("commit", ["-m", "x"]), ("frobnicate", []), ("symbolic-ref", ["HEAD"]),
    ("remote", []), ("remote", ["add", "x", "y"]), ("cherry", ["-v"]), ("ls-remote", []), ("fsck", []),
])
def test_every_consumer_decides_from_the_one_form(sub, rest):
    """The floor's same-call rules, the write grammar, the sidecar guard and the wait guard each read the places they
    guard from `form`: no consumer holds a list of its own, so each agrees with it on every form."""
    import _commit_scope as scope
    import foreground_wait_guard as wait
    import sidecar_workdir_guard as guard
    form = table.form(sub, rest)
    assert scope.writes_git_state(sub, rest) is bool(form.kinds - {"files"}), (sub, rest)
    assert scope.writes_index([sub, *rest]) is (sub != "commit" and "index" in form.kinds), (sub, rest)
    grammar = writes._git_writes([sub, *rest])
    if form.extra == "any":
        assert grammar is None, (sub, rest)
    elif "tree" in form.kinds:
        assert grammar and grammar[0].bound == "worktree", (sub, rest)
    elif not form.files and not form.extra and sub != "config":
        assert grammar == [], (sub, rest)
    call = _git_commit.git_invocations("git -C /m " + " ".join([sub, *rest]), "/w")[0]
    assert (guard._git_targets(call) is not None) is bool(form.kinds & guard.GUARDED or form.files), (sub, rest)
    assert wait._short_read(["git", sub, *rest]) is (not form.kinds and not form.files and not form.extra), (sub, rest)


def test_an_unlisted_subcommand_is_the_only_one_the_floor_cannot_bound():
    for sub in ("filter-repo", "ci", "frobnicate"):
        assert sub not in table.WRITES and table.form(sub, []).extra == "any", sub
    for sub in ("history", "replay", "fast-export", "multi-pack-index", "interpret-trailers", "show-index", "verify-pack",
                "annotate", "init-db", "stripspace", "rerere", "update-server-info", "bugreport", "credential-store"):
        assert sub in table.WRITES, sub


# A list that approves, restricts or counts git calls by subcommand keeps a policy of its own (what may run unasked, what
# the read-only server serves, what the statistics count), narrower than "writes nothing": each is held to the owner by
# this proof, so a subcommand the owner says writes cannot sit in one unless its own parser admits only a read form.
# Read and write forms of the subcommands the approving and serving lists name, fed whole to each consumer's own parser.
_FORM_BATTERY = [
    ["status"], ["log", "-1"], ["log", "--output=f"], ["show", "HEAD"], ["diff", "--stat"], ["diff", "--output", "f"],
    ["grep", "x"], ["grep", "-O", "x"], ["grep", "--open-files-in-pager=vi", "x"], ["blame", "f"], ["ls-files"],
    ["rev-parse", "HEAD"], ["describe"], ["branch"], ["branch", "-a"], ["branch", "--list"], ["branch", "-D", "x"],
    ["branch", "-d", "x"], ["branch", "-m", "a", "b"], ["branch", "-c", "a", "b"], ["branch", "x"],
    ["branch", "-u", "o/x"], ["branch", "--set-upstream-to=o/x"], ["branch", "--edit-description"],
    ["branch", "-f", "x", "HEAD"], ["worktree", "list"], ["worktree", "add", "p"], ["stash", "list"], ["stash"],
    ["rev-list", "HEAD"], ["for-each-ref"], ["merge-base", "a", "b"], ["ls-tree", "HEAD"], ["shortlog"],
    ["cat-file", "-p", "HEAD"],
]


def test_every_list_that_approves_or_serves_a_git_read_admits_only_what_the_owner_says_reads():
    """Each consumer that approves or serves a git call as a read decides on the call's form: no form its own parser
    admits is one `_git_options.form` reads as a write, and each admits a plain read (no consumer passes by refusing
    everything)."""
    sys.path.insert(0, str(TOOLS))
    import approving_gates
    import compound_cd_approver
    import dangerous_shell_guard
    import git_ro_mcp
    consumers = {
        "compound_cd_approver": lambda args: compound_cd_approver._segment_safe(["git"] + args, frozenset({"git"})),
        "approving_gates": lambda args: approving_gates._probe_git_stage(["git"] + args, None)[0],
        "git_ro_mcp": lambda args: (args[0] in set(git_ro_mcp.SUBS.values())
                                    and git_ro_mcp.refusal(args[0], args[1:]) is None),
    }
    for name, admits in consumers.items():
        assert admits(["status"]), name
        for args in _FORM_BATTERY:
            assert not (admits(args) and table.form(args[0], args[1:]).kinds), (name, args)
    assert set(dangerous_shell_guard.REF_MAKERS) <= {sub for sub in table.WRITES if table.writes(sub) & {"refs", "remotes"}}


# The shell code a git call runs from its own words has one owner (`_git_options.code`): an option's value, the words
# after `bisect run` or `submodule foreach`, a `-c` or `git config` value of a key that names a command, an environment
# value that names one. Each body is `(text, place)`: "top" where git runs it at the top of the work tree, "inside"
# where it runs below that top (each submodule, filter-branch's scratch tree), "away" where it runs in a directory the
# call does not fix (a `-d` scratch tree, the remote repository, a new clone, each listed repository).
U = _UNPROVABLE


@pytest.mark.parametrize("args,env,bodies,unheld", [
    (["bisect", "run", "sh", "-c", "echo x > f"], None, [("sh -c 'echo x > f'", "top")], False),
    (["submodule", "foreach", "echo x > f"], None, [("echo x > f", "inside")], False),
    (["submodule", "--quiet", "foreach", "--recursive", "echo", "a;b"], None, [("echo 'a;b'", "inside")], False),
    (["rebase", "-x", "echo x > f", "HEAD~1"], None, [("echo x > f", "top")], False),
    (["rebase", "--exec=echo x > f", "HEAD~1"], None, [("echo x > f", "top")], False),
    (["rebase", "--ex", "echo x > f", "HEAD~1"], None, [("echo x > f", "top")], False),
    (["-c", "alias.z=!echo x > f", "z"], None, [("echo x > f", "top")], False),
    (["-c", "Alias.Z=!echo x > f", "-c", "user.name=a", "log"], None, [("echo x > f", "top")], False),
    (["difftool", "-y", "-x", "cp a f", "HEAD~1"], None, [("cp a f", "top")], False),
    (["filter-branch", "--tree-filter", "echo x > f", "HEAD"], None, [("echo x > f", "inside")], False),
    (["filter-branch", "-d", "/t", "--msg-filter=cat", "HEAD"], None, [("cat", "away")], False),
    (["-c", "core.pager=tee f", "log"], None, [("tee f", "top")], False),
    (["-c", "core.editor=vi", "commit"], None, [("vi", "top")], False),
    (["-c", "credential.https://x.y.helper=!echo x > f", "fetch"], None, [("echo x > f", "top")], False),
    (["-c", "credential.helper=store --file=f", "fetch"], None, [("git credential-store --file=f", "top")], False),
    (["-c", "filter.lfs.smudge=rm -rf x", "checkout", "."], None, [("rm -rf x", "top")], False),
    (["fetch", "--upload-pack", "tee f; git-upload-pack", "o"], None, [("tee f; git-upload-pack", "away")], False),
    (["clone", "-u", "tee f", "src", "dst"], None, [("tee f", "away")], False),
    (["clone", "-c", "core.fsmonitor=tee f", "src"], None, [("tee f", "away")], False),
    (["grep", "-Otee f", "pat"], None, [("tee f", "top")], False),
    (["grep", "--open-files-in-pager=tee f", "pat"], None, [("tee f", "top")], False),
    (["config", "core.sshCommand", "ssh -i k"], None, [("ssh -i k", "top")], False),
    (["config", "alias.z", "!rm -rf x"], None, [("rm -rf x", "top")], False),
    (["for-each-repo", "--config=k", "gc", "--auto"], None, [("git gc --auto", "away")], False),
    (["commit", "-m", "x"], {"GIT_EDITOR": "echo x > f"}, [("echo x > f", "top")], False),
    (["grep", "-O", "x"], {"GIT_PAGER": "tee f", "LC_ALL": "C"}, [("tee f", "top")], False),
    # nothing runs: an inert key, a subcommand with no code word, a git-words alias git expands itself, data words
    (["-c", "user.name=a", "log", "-x", "rm"], None, [], False),
    (["status"], None, [], False),
    (["commit", "-m", "rm -rf x"], {"GIT_EDITOR": None}, [], False),
    (["config", "user.name", "rm -rf x"], None, [], False),
    # held nowhere: an unread value, key or word where a code option or the run word may stand, an unknown key, a
    # global option that may name any configuration
    (["rebase", "-x", None], None, [], True),
    (["rebase", None, "HEAD"], None, [], True),
    (["-c", None, "log"], None, [], True),
    (["-c", "foo.bar=x", "log"], None, [], True),
    (["--config-env=core.editor=E", "commit"], None, [], True),
    (["commit"], {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.editor", "GIT_CONFIG_VALUE_0": U}, [], True),
    (["commit"], {"GIT_CONFIG_COUNT": U}, [], True),
    (["-c", "alias.ci=-c core.editor=x commit", "ci"], None, [], True),  # an alias's `-c` of a code key
    # an `ext::` URL runs its command with no shell between (git-remote-ext(1)): at the top, or a clone's where the
    # call runs; `% ` is a space, `%s` the service, a `%G` argument is none, any other placeholder git refuses
    (["fetch", "ext::sh -c cp% a% f", "main"], None, [("sh -c 'cp a f'", "top")], False),
    (["clone", "ext::sh -c cp% a% f", "d"], None, [("sh -c 'cp a f'", "here")], False),
    (["push", "ext::helper %s", "HEAD"], None, [("helper receive-pack", "top")], False),
    (["ls-remote", "ext::socat - X %G/repo"], None, [("socat - X", "top")], False),
    (["archive", "--remote=ext::sh -c x", "HEAD"], None, [("sh -c x", "top")], False),
    (["remote", "add", "o", "ext::sh -c x"], None, [("sh -c x", "top")], False),
    (["-c", "remote.o.url=ext::sh -c x", "fetch", "o"], None, [("sh -c x", "top")], False),
    (["-c", "url.ext::sh -c x.insteadOf=o:", "fetch", "o:r"], None, [("sh -c x", "top")], False),
    (["fetch", "ext::sh -c echo%20x", "main"], None, [], False),
    (["fetch", "origin"], None, [], False),
    (["fetch", "--", U], None, [], False),  # an unread URL is a remote's name or URL, held in its configuration
    (["-c", "remote.o.url=https://h/r", "fetch", "o"], None, [], False),
    # the configuration a call sets through its environment, and an alias it sets for itself, read as git runs them
    (["commit"], {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.editor", "GIT_CONFIG_VALUE_0": "cp a f"},
     [("cp a f", "top")], False),
    (["commit"], {"GIT_CONFIG_PARAMETERS": "'core.editor=cp a f'"}, [("cp a f", "top")], False),
    (["--config-env=core.editor=E", "commit"], {"E": "cp a f"}, [("cp a f", "top")], False),
    (["-c", "alias.ci=commit", "ci"], None, [], False),
    (["-c", "alias.r=rebase -x 'cp a f'", "r", "HEAD~1"], None, [("cp a f", "top")], False),
    (["-c", "alias.r=-p rebase -x 'cp a f'", "r", "HEAD~1"], None, [("cp a f", "top")], False),
    (["-c", "alias.status=rebase -x 'cp a f'", "status"], None, [], False),  # git owns the name: no alias
    (["bisect", None, "x"], None, [], True),
    (["submodule", "foreach", None], None, [], True),
    ([None, "status"], None, [], True),
    (["commit"], {"EDITOR": U}, [], True),
    (["config", "core.editor", None], None, [], True),
])
def test_the_one_owner_names_the_shell_code_a_call_runs(args, env, bodies, unheld):
    found = table.code(args, env, unread=U)
    assert ([(body.text, body.place) for body in found.bodies], found.unheld) == (bodies, unheld), args


@pytest.mark.parametrize("value,words", [
    ("status -s", ["status", "-s"]), ("-p status", ["status"]), ("-c core.quotepath=off status", ["status"]),
    ("--no-pager status", None), ("-C .. status", None), ("-c core.editor=x commit", None),
    ("--config-env=core.editor=E commit", None), ("!rm -rf x", None), ("log; rm x", None),
])
def test_an_alias_of_git_words_reads_as_git_reads_it(value, words):
    """git takes only `-p`, `-c` and `--config-env` ahead of an alias's subcommand (observed on git 2.54); the reader
    takes the ones that change nothing it reads."""
    assert table.alias_words(value) == words, value


@pytest.mark.parametrize("args,env,persisted,dirs", [
    (["commit"], None, (), [(".git/hooks", "top", "top")]),
    (["-c", "core.hooksPath=h", "commit"], None, (), [(".git/hooks", "top", "top"), ("h", "top", "top")]),
    (["commit"], None, [("core.hooksPath", "h")], [(".git/hooks", "top", "top"), ("h", "top", "top")]),
    (["commit"], {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/abs/h"}, (),
     [(".git/hooks", "top", "top"), ("/abs/h", "top", "top")]),
    (["--git-dir=g", "commit"], None, (), [("g/hooks", "here", "top")]),
    (["commit"], {"GIT_DIR": U}, (), [(None, "here", "top")]),
    (["-c", "core.hooksPath=" + U, "commit"], None, (), [(".git/hooks", "top", "top"), (None, "top", "top")]),
    (["clone", "--template=t", "u", "d"], None, (), [(".git/hooks", "top", "top"), ("t/hooks", "here", "away")]),
    (["init"], {"GIT_TEMPLATE_DIR": "t"}, (), [(".git/hooks", "top", "top"), ("t/hooks", "here", "away")]),
    # F5: an option with no value (git refuses the call) names no directory, as an unread value does
    (["--git-dir"], None, (), [(None, "here", "top")]),
    (["clone", "--template"], None, (), [(".git/hooks", "top", "top")]),
])
def test_the_owner_names_each_hook_directory_a_call_may_run(args, env, persisted, dirs):
    found = table.hook_dirs(args, env, persisted, unread=U)
    assert [tuple(each) for each in found] == dirs, args


@pytest.mark.parametrize("args,sets", [
    (["config", "core.hooksPath", "h"], [("core.hooksPath", "h")]),
    (["config", "set", "core.hooksPath", "h"], [("core.hooksPath", "h")]),
    (["-C", "x", "config", "--local", "core.hooksPath", U], [("core.hooksPath", table.UNREAD)]),
    (["config", "--get", "core.hooksPath"], []), (["commit"], []),
])
def test_a_git_config_write_is_read_by_the_later_calls_of_the_same_command(args, sets):
    assert table.config_sets(args, unread=U) == sets, args


def test_a_body_runs_in_the_call_directory_only_where_that_is_the_top_git_runs_it_at(tmp_path):
    (tmp_path / "top" / ".git").mkdir(parents=True)
    (tmp_path / "top" / "sub").mkdir()
    top = str(tmp_path / "top")
    assert table.code_directory("top", top, False) == top
    assert table.code_directory("inside", top, False) == top  # below the top, so placed as the top is
    assert table.code_directory("top", str(tmp_path / "top" / "sub"), False) is None  # git runs it at the top
    assert table.code_directory("top", top, True) is None  # `-C`, `--git-dir`, GIT_WORK_TREE move the top
    assert table.code_directory("away", top, False) is None  # a remote's directory, a `-d` tree, a new clone
    assert table.code_directory("top", None, False) is None
    sub = str(tmp_path / "top" / "sub")
    assert table.code_directory("here", sub, False) == sub  # a clone's `ext::` command runs where the call runs
    assert table.code_directory("here", sub, True) is None


@pytest.mark.parametrize("sub,rest", [
    ("filter-branch", ["--tree-filter", "x", "HEAD"]), ("filter-branch", ["--index-filter=x", "HEAD"]),
    ("difftool", ["-x", "x"]), ("send-email", ["--to-cmd=x", "p"]), ("for-each-repo", ["--config=k", "gc"]),
])
def test_a_form_that_runs_code_writes_anywhere(sub, rest):
    assert table.form(sub, rest).extra == "any", (sub, rest)


def test_a_filter_branch_without_a_filter_writes_no_unnamed_path():
    assert table.form("filter-branch", ["--subdirectory-filter", "d", "HEAD"]).extra == ""


@pytest.mark.parametrize("rest,index", [(["set", "x"], True), (["init"], True), (["reapply"], True),
                                        (["disable"], True), (["list"], False), (["check-rules"], False)])
def test_a_sparse_checkout_that_rewrites_skip_worktree_bits_writes_the_index(rest, index):
    assert ("index" in table.form("sparse-checkout", rest).kinds) is index, rest


@pytest.mark.parametrize("sub,bounded", [
    ("commit", True), ("log", True), ("rebase", True), ("bisect", True), ("submodule", True), ("filter-branch", True),
    ("z", False), ("ci", False), (U, False), ("difftool", False), ("for-each-repo", False), ("remote-ext", False),
])
def test_a_known_bounded_subcommand_reads_its_words_as_data_but_the_code_the_owner_names(sub, bounded):
    assert table.bounded(sub) is bounded, sub
