#!/usr/bin/env python3
"""Re-runnable proof for hooks/_git_commit.py — the one commit parser every commit guard
imports. Each case plants a bypass shape that used to slip past at least one guard.

    python3 .claude/tests/test_git_commit_seam.py
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks"))
import _git_commit as gc  # noqa: E402
import _shell_walk as sw  # noqa: E402
from _git_options import GIT_OPTIONS  # noqa: E402
from _shell_lex import options  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


_REPOS_TO_CLEAN = []


def make_repo():
    repo = tempfile.mkdtemp(prefix="gcseam_")
    _REPOS_TO_CLEAN.append(repo)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    with open(os.path.join(repo, "a.txt"), "w") as fh:
        fh.write("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    return repo


_WORKTREES = []


def _record(cases, label, compute):
    """One case on its own: an exception is that row's crash, named in its label, and the rest still run.
    `label` is a string, or a callable evaluated after `compute` for a case that reports a value it computed."""
    try:
        ok = bool(compute())
    except Exception as exc:
        shown = label() if callable(label) else label
        cases.append(("%s [CRASH %s: %s]" % (shown, type(exc).__name__, exc), False))
    else:
        cases.append((label() if callable(label) else label, ok))


def _run():
    cases = []
    cwd = "/work"

    # --- detection ---------------------------------------------------------------
    def _unresolved_target():
        found = gc.git_invocations('git -C "$S2_UNKNOWN_REPO" restore file.txt', cwd)
        return (len(found) == 1 and found[0].sub == 'restore' and found[0].rest == ['file.txt']
                and getattr(found[0], 'cwd', None) is None and not getattr(found[0], 'git_env', None))
    _record(cases, 'case_unresolved_target_is_conservative_and_borrows_no_evidence', _unresolved_target)

    def _heredoc_mentions():
        found = gc.git_invocations("cat <<'EOF'\ngit restore file.txt\nEOF\n"
                                   "printf '%s' 'git checkout -- file.txt'; git status", cwd)
        return [call.sub for call in found] == ['status']
    _record(cases, 'case_heredoc_and_readonly_mentions_do_not_match', _heredoc_mentions)

    # F1: the subcommand role is assigned on the resolved words, so a commit behind a variable is judged as one.
    def _subcommand_from_variable():
        found = gc.commit_invocations("S=commit; git $S -m x", cwd)
        return len(found) == 1 and found[0].sub == "commit"
    _record(cases, "a subcommand the walk reads names the git subcommand it runs", _subcommand_from_variable)

    # F7: a Git selector's read value is normalised once with `resolve_path`: a `~` it still carries is the literal
    # directory `~` under the repository, never HOME again.
    def _selector_tilde():
        selector_repo = make_repo()
        found = gc.git_invocations("git --git-dir='~/x' status", selector_repo)
        want = os.path.normcase(os.path.abspath(os.path.join(selector_repo, "~", "x")))
        return len(found) == 1 and os.path.normcase(found[0].git_env.get("GIT_DIR", "")) == want
    _record(cases, "a git selector keeps a literal tilde relative to the repository", _selector_tilde)

    # A `;`-joined cd moves the shell only into a directory that exists: a missing one fails and leaves it.
    def _cwd_drift():
        drift = tempfile.mkdtemp(prefix="gcseam_drift_")
        _REPOS_TO_CLEAN.append(drift)
        os.makedirs(os.path.join(drift, 'child', 'inner'))
        found = gc.git_invocations("cd child; bash -c 'cd inner; git -C leaf -C .. status'; git status", drift)
        return [os.path.normpath(call.cwd or '') for call in found] == [
            os.path.normpath(os.path.join(drift, 'child', 'inner')),
            os.path.normpath(os.path.join(drift, 'child'))]
    _record(cases, 'case_multiple_dash_C_and_cwd_drift', _cwd_drift)

    _record(cases, "a `git commit` inside a heredoc body is not an invocation",
            lambda: gc.commit_invocations("cat > m <<'EOF'\ngit commit -am x\nEOF\ngit status", cwd) == [])

    def _commit_after_and_and():
        found = gc.commit_invocations("git add -A && git commit -F msg -- .claude", cwd)
        return (len(found) == 1 and found[0].sub == "commit"
                and found[0].rest == ["-F", "msg", "--", ".claude"])
    _record(cases, "a real commit after && is found with its rest", _commit_after_and_and)

    def _dash_c_retargets():
        found = gc.commit_invocations('git -C "/repo/wt" commit -m x', cwd)
        return bool(found and (found[0].cwd.replace("\\", "/") == "/work/repo/wt"
                               or found[0].cwd.replace("\\", "/").endswith("/repo/wt")))
    _record(cases, "-C retargets the repo", _dash_c_retargets)

    def _cd_retargets():
        found = gc.commit_invocations("cd /elsewhere && git commit -m x", cwd)
        return bool(found and found[0].cwd.replace("\\", "/").endswith("/elsewhere"))
    _record(cases, "a preceding cd retargets the repo", _cd_retargets)

    def _inline_env():
        found = gc.commit_invocations("HARNESS_ALLOW_X=1 git commit -m x", cwd)
        return bool(found and found[0].inline_env.get("HARNESS_ALLOW_X") == "1")
    _record(cases, "inline env prefix is captured", _inline_env)

    # One program-position reader (`_head`): a `command`/`builtin` prefix runs its operand, so the git call is real.
    def _command_prefix():
        found = gc.git_invocations("command git status", cwd)
        return [call.sub for call in found] == ["status"]
    _record(cases, "a `command` prefix runs its operand: the git call is found", _command_prefix)

    def _builtin_prefix():
        found = gc.git_invocations("builtin git status", cwd)
        return [call.sub for call in found] == ["status"]
    _record(cases, "a `builtin` prefix runs its operand: the git call is found", _builtin_prefix)

    # One reader for the shell code a command runs (`_shell_lex.bodies`): a trap's action, `watch` and a
    # PowerShell command string are walked like `eval` and `bash -c`. Their cwd and environment cannot be proved.
    for command in ("trap 'git commit -m x' EXIT", "trap -- 'git commit -am x' EXIT",
                    "watch -n 5 git commit -m x", 'pwsh -Command "git commit -m x"'):
        def _opaque_body(command=command):
            found = gc.commit_invocations(command, cwd)
            return len(found) == 1 and found[0].sub == "commit" and found[0].cwd is None
        _record(cases, "a commit inside %r is found and opaque" % command.split()[0], _opaque_body)

    # The shell code a git call runs (`_git_options.code`) is a body too: each git call in it is found, opaque, and
    # placed where git runs the body (the call's own directory where that is the work tree's top and the body runs at
    # it or inside it; else unknown).
    top = tempfile.mkdtemp(prefix="gcseam top ")
    _REPOS_TO_CLEAN.append(top)
    os.mkdir(os.path.join(top, ".git"))
    for command, where in (("git rebase -x 'git commit -m x' HEAD~1", top), ("git -c alias.z='!git commit -m x' z", top),
                           ("git submodule foreach 'git commit -m x'", top),
                           ("git fetch --upload-pack 'git commit -m x; git-upload-pack' o", None),
                           ("GIT_EDITOR='git commit -m x' git tag -a v", top),
                           ('C="git commit -m x"; git rebase -x "$C" HEAD~1', top)):
        def _code_body(command=command, where=where):
            found = gc.commit_invocations(command, top)
            placed = found[0].unwrapped.cwd if len(found) == 1 and found[0].opaque == "wrapper" else "missing"
            return placed == where if where is None or placed in (None, "missing") else (
                os.path.normcase(os.path.abspath(placed)) == os.path.normcase(os.path.abspath(where)))
        _record(cases, "a commit inside the code %r runs is found, opaque and placed where git runs it" % command,
                _code_body)

    # A body git runs in the call's own repository is as unplaced as the call under a `-C` the text does not fix
    # ("chdir"); a transport's body, which runs in another repository, and a body whose own `cd` is unread are not.
    for command, cause in (("git -C $d submodule foreach 'git commit -m x'", "chdir"),
                           ("git -C $d rebase -x 'git commit -m x' HEAD", "chdir"),
                           ("git -C $d fetch --upload-pack 'git commit -m x; git-upload-pack' o", "cwd"),
                           ("git -C $d submodule foreach 'cd $(x); git commit -m x'", "cwd")):
        def _unplaced(command=command, cause=cause):
            found = gc.commit_invocations(command, top)
            inner = found[0].unwrapped if len(found) == 1 and found[0].opaque == "wrapper" else None
            return inner is not None and inner.cwd is None and inner.opaque == cause
        _record(cases, "a commit inside the code %r runs is unplaced as %s" % (command, cause), _unplaced)

    # One production of the code a command holds (`_shell_code`): a git call in a script, a sourced file or a hook the
    # command wrote, in stdin a shell reads, and in a Python launch is found as one in a `bash -c` body is. A shell
    # runs a script, a source or stdin where it stands (placed); git runs a hook with an environment it owns (opaque).
    # A Python launch inherits the shell's directory and exports as `bash -c` does, unless it passes `env=` (opaque).
    for command, opaque in (("echo 'git commit -m x' > s.sh; bash s.sh", False),
                            ("echo 'git commit -m x' > s.sh; . ./s.sh", False),
                            ("echo 'git commit -m x' > s.sh; ./s.sh", False),
                            ("echo 'git commit -m x' > s.sh; bash < s.sh", False),
                            ("bash <<< 'git commit -m x'", False),
                            ("echo 'git commit -m x' | bash", False),
                            ("echo 'git commit -m x' > .git/hooks/pre-commit; git status", True),
                            ("echo 'git commit -m x' > s.sh; git rebase -x 'bash s.sh' HEAD~1", True),
                            ('python3 -c "import os; os.system(\'git commit -m x\')"', False),
                            ('python3 -c "import subprocess; subprocess.run([\'git\', \'commit\', \'-m\', \'x\'], '
                             'env={})"', True)):
        def _held(command=command, opaque=opaque):
            found = [call for call in gc.git_invocations(command, top) if (call.unwrapped or call).sub == "commit"]
            if len(found) != 1 or (found[0].opaque == "wrapper") is not opaque:
                return False
            placed = (found[0].unwrapped or found[0]).cwd
            return placed is not None and os.path.normcase(os.path.abspath(placed)) == os.path.normcase(
                os.path.abspath(top))
        _record(cases, "a commit in the code %r holds is found where it runs" % command, _held)
    _record(cases, "a script the command never wrote holds no call it reads",
            lambda: [call.sub for call in gc.git_invocations("bash s.sh", top)] == [])
    # A Python launch's `cwd=` is a launcher's directory option: a literal one places the call there, and one the reader
    # does not hold (or an `os.chdir` in the program) leaves it unplaced as an unread `env -C "$X"` does ("chdir").
    elsewhere = os.path.join(top, "elsewhere").replace("\\", "/")
    for command, where in (('python3 -c "import subprocess; subprocess.run([\'git\', \'commit\', \'-m\', \'x\'], '
                            'cwd=\'%s\')"' % elsewhere, elsewhere),
                           ('python3 -c "import subprocess, tempfile; d = tempfile.mkdtemp(); '
                            'subprocess.run([\'git\', \'commit\', \'-m\', \'x\'], cwd=d)"', None),
                           ('python3 -c "import os; os.chdir(os.environ[\'X\']); os.system(\'git commit -m x\')"', None)):
        def _moved(command=command, where=where):
            found = [call for call in gc.git_invocations(command, top) if (call.unwrapped or call).sub == "commit"]
            if len(found) != 1:
                return False
            inner = found[0].unwrapped or found[0]
            if where is None:
                return inner.cwd is None and inner.opaque == "chdir"
            return inner.cwd is not None and os.path.normcase(os.path.abspath(inner.cwd)) == os.path.normcase(
                os.path.abspath(where))
        _record(cases, "a Python launch's directory option places its call: %r" % command, _moved)

    # Amendment 1. F1: `env -i` then `NAME=value` before a launcher reads, never raises.
    _record(cases, "env -i then NAME=value before a bash -c body is read",
            lambda: [call.sub for call in gc.git_invocations("env -i GIT_DIR=/w/.git bash -c 'git status'", cwd)]
            == ["status"])
    # F2: a wrapper option's value is no prefix assignment; F5: an edit behind sudo or xargs is one.
    for command, name, want in (("xargs -I GIT_DIR=y git commit -m x", "GIT_DIR", None),
                                ("sudo -u GIT_DIR=y git commit -m x", "GIT_DIR", None),
                                ("timeout -s GIT_DIR=y 5 git commit -m x", "GIT_DIR", None),
                                ("sudo env GIT_DIR=/m/.git git commit -m x", "GIT_DIR", "/m/.git"),
                                ("xargs -i env GIT_DIR=/m/.git git commit -m x", "GIT_DIR", "/m/.git"),
                                ("sudo GIT_DIR=/m/.git git commit -m x", "GIT_DIR", "/m/.git")):
        def _prefix(command=command, name=name, want=want):
            found = gc.commit_invocations(command, cwd)
            placed = found[0].unwrapped or found[0] if len(found) == 1 else None
            got = None if placed is None else placed.git_env.get(name)
            got = got if got is None else got.replace("\\", "/")
            if want is None:  # an option's value is neither the environment nor the call's prefix
                return placed is not None and got is None and name not in placed.inline_env
            return placed is not None and bool(got) and placed.inline_env.get(name) == want  # git_env holds it resolved
        _record(cases, "the one prefix reading gives %r its environment" % command, _prefix)

    def _merge_and_cherry_pick():
        found = gc.commit_invocations("git merge feature && git cherry-pick abc123", cwd)
        return [f.sub for f in found] == ["merge", "cherry-pick"]
    _record(cases, "merge and cherry-pick are commit-like", _merge_and_cherry_pick)

    def _redirect_merged():
        found = gc.commit_invocations("GIT_INDEX_FILE=i git commit -F msg 2>&1 | tail -4", cwd)
        return (len(found) == 1 and found[0].rest == ["-F", "msg"]
                and found[0].git_env.get("GIT_INDEX_FILE") == "i")
    _record(cases, "`2>&1` is a redirect, not a separator or a pathspec", _redirect_merged)

    for shape in ("> out.log", ">out.log", "2>/dev/null", "&> log", ">> log 2>&1", "< /dev/null"):
        def _redirect_shape(shape=shape):
            found = gc.commit_invocations("git commit -m x %s" % shape, cwd)
            return bool(found and found[0].rest == ["-m", "x"])
        _record(cases, "redirect `%s` is not a pathspec" % shape, _redirect_shape)

    def _heredoc_operator():
        found = gc.commit_invocations("git commit -F - <<'EOF'\nmsg\nEOF", cwd)
        return bool(found and found[0].rest == ["-F", "-"])
    _record(cases, "a heredoc operator is not a pathspec", _heredoc_operator)

    def _quoted_gt():
        found = gc.commit_invocations('git commit -m "a > b" -- p', cwd)
        return bool(found and found[0].rest == ["-m", "a > b", "--", "p"])
    _record(cases, "a quoted `>` stays in its argument", _quoted_gt)

    def _bare_ampersand():
        found = gc.commit_invocations("git status & git commit -m x", cwd)
        return bool(found and found[0].rest == ["-m", "x"])
    _record(cases, "a bare `&` still separates commands", _bare_ampersand)

    def _same_line_then():
        found = gc.commit_invocations("if true; then git commit -m x; fi", cwd)
        return len(found) == 1 and found[0].rest == ["-m", "x"]
    _record(cases, "a git call on the same line as `then` is read", _same_line_then)

    def _same_line_do():
        found = gc.commit_invocations("for i in 1; do git commit -m x; done", cwd)
        return len(found) == 1 and found[0].rest == ["-m", "x"]
    _record(cases, "a git call on the same line as `do` is read", _same_line_do)

    def _same_line_brace():
        found = gc.commit_invocations("{ git commit -m x; }", cwd)
        return len(found) == 1
    _record(cases, "a git call on the same line as `{` is read", _same_line_brace)

    _record(cases, "a quoted mention inside another git command is not a commit",
            lambda: gc.commit_invocations('git log --grep="git commit -am"', cwd) == [])

    # Live misfire 2026-09-14: a quoted `|` split `rg -c 'git stash|git checkout --|git restore'`
    # into a `git checkout --` segment, and the git guard denied a read-only search.
    _record(cases, "a separator inside single quotes does not split a segment",
            lambda: list(gc.segments("rg -c 'git stash|git checkout --|git restore' f.txt"))
            == ["rg -c 'git stash|git checkout --|git restore' f.txt"])
    _record(cases, "a separator inside double quotes does not split a segment",
            lambda: list(gc.segments('grep "a && git reset --hard" f && git status'))
            == ['grep "a && git reset --hard" f', "git status"])
    _record(cases, "an unquoted pipe still splits a segment",
            lambda: list(gc.segments("echo a | git checkout -- x")) == ["echo a", "git checkout -- x"])
    _record(cases, "an unbalanced quote falls back to splitting every separator",
            lambda: list(gc.segments("echo 'a | git checkout -- x")) == ["echo 'a", "git checkout -- x"])
    _record(cases, "a backslash-newline continues the commit line, so every pathspec after it is read",
            lambda: [f.rest for f in gc.commit_invocations("git commit -F m -- a \\\n  b", cwd)]
            == [["-F", "m", "--", "a", "b"]])
    _record(cases, "a backslash-newline continuation leaves no lone backslash pathspec",
            lambda: "\\" not in [w for f in gc.commit_invocations("git commit -F m -- a \\\n  b", cwd)
                                 for w in f.rest])

    # A `;`-joined `cd child` moves the shell only where `child` exists.
    launch_cwd = tempfile.mkdtemp(prefix="gcseam_launch_")
    _REPOS_TO_CLEAN.append(launch_cwd)
    os.makedirs(os.path.join(launch_cwd, 'child'))
    launchers = ("bash -c", "sh -c", "bash -lc", "bash -o pipefail -c", "eval")
    for launcher in launchers:
        body = 'cd child; export GIT_INDEX_FILE=alt.index; git -C deeper commit -m x'
        def _launcher_body(launcher=launcher, body=body):
            found = gc.commit_invocations(launcher + ' ' + shlex.quote(body), launch_cwd)
            return (len(found) == 1
                    and found[0].cwd == sw.resolve_cd(sw.resolve_cd(launch_cwd, 'child'), 'deeper')
                    and found[0].git_env == {'GIT_INDEX_FILE': 'alt.index'})
        _record(cases, launcher + ' finds the commit and its body cwd/env', _launcher_body)
        _record(cases, launcher + ' read-only body commits nothing',
                lambda launcher=launcher: gc.commit_invocations(
                    launcher + ' ' + shlex.quote('git status --short'), launch_cwd) == [])

    def _env_launcher():
        found = gc.commit_invocations(
            "export GIT_INDEX_FILE=outer; env -u GIT_INDEX_FILE -C child bash -c 'git commit -m x'", launch_cwd)
        return (len(found) == 1 and found[0].cwd == sw.resolve_cd(launch_cwd, 'child')
                and found[0].git_env == {'GIT_INDEX_FILE': None})
    _record(cases, 'env launcher cwd/unset selects the body context', _env_launcher)

    def _non_exported_variable():
        found = gc.commit_invocations("IDX=outer; bash -c 'GIT_INDEX_FILE=$IDX git commit -m x'", launch_cwd)
        return len(found) == 1 and found[0].git_env == {'GIT_INDEX_FILE': sw._UNPROVABLE}
    _record(cases, 'a non-exported variable is not inherited by a shell', _non_exported_variable)

    def _inherited_export():
        found = gc.commit_invocations("export GIT_INDEX_FILE=outer; bash -c 'git commit -m x'", launch_cwd)
        return len(found) == 1 and found[0].git_env == {'GIT_INDEX_FILE': 'outer'}
    _record(cases, 'a shell body inherits exported git env', _inherited_export)

    def _inline_env_no_leak():
        found = gc.commit_invocations("GIT_INDEX_FILE=inner bash -c 'git commit -m x'; git commit -m y", launch_cwd)
        return (len(found) == 2 and found[0].git_env == {'GIT_INDEX_FILE': 'inner'}
                and found[1].git_env == {})
    _record(cases, 'a shell inline env does not leak back to its parent', _inline_env_no_leak)

    def _child_export_no_leak():
        found = gc.commit_invocations("bash -c 'cd child; export GIT_INDEX_FILE=inner'; git commit -m x", launch_cwd)
        return len(found) == 1 and found[0].cwd == launch_cwd and found[0].git_env == {}
    _record(cases, 'a child shell cwd/export does not leak back', _child_export_no_leak)

    def _eval_export_persists():
        found = gc.commit_invocations("eval 'cd child; export GIT_INDEX_FILE=inner'; git commit -m x", launch_cwd)
        return (len(found) == 1 and found[0].cwd == sw.resolve_cd(launch_cwd, 'child')
                and found[0].git_env == {'GIT_INDEX_FILE': 'inner'})
    _record(cases, 'eval cwd/export changes persist in its parent', _eval_export_persists)

    _record(cases, 'bash -n body executes no commit',
            lambda: gc.commit_invocations("bash -nc 'git commit -m x'", launch_cwd) == [])

    fold_repo = make_repo()
    for launcher in launchers:
        command = launcher + ' ' + shlex.quote('git add a.txt && git commit -m x')
        def _folds_in_body(launcher=launcher, command=command):
            folded = gc.fold_tracked_adds(command, fold_repo)
            calls = gc.commit_invocations(folded or command, fold_repo)
            return (folded is not None and len(calls) == 1
                    and calls[0].rest == ['-m', 'x', '--', 'a.txt'])
        _record(cases, launcher + ' folds tracked add inside its body', _folds_in_body)

    _record(cases, 'folding does not move outer double-quoted expansion into a child shell',
            lambda: gc.fold_tracked_adds('bash -c "git add a.txt && git commit -m $MESSAGE"', fold_repo) is None)

    def _outer_expansion_resolves():
        found = gc.commit_invocations('IDX=outer; bash -c "GIT_INDEX_FILE=$IDX git commit -m x"', cwd)
        return len(found) == 1 and found[0].git_env == {'GIT_INDEX_FILE': 'outer'}
    _record(cases, 'a known outer double-quoted expansion resolves before launching the shell',
            _outer_expansion_resolves)

    # --- rewrite coordinates ---------------------------------------------------------
    def _direct_offset():
        command = "echo before; git -c core.editor=x commit -m direct"
        call, = gc.commit_invocations(command, cwd)
        return (getattr(call, 'subcommand_end', None) == command.index('commit') + len('commit')
                and getattr(call, 'body_path', None) == ())
    _record(cases, 'direct invocation carries its outer source offset and empty body path', _direct_offset)

    def _nested_offsets():
        command = 'bash -c "sh -c \'git commit -m nested\'"; git commit -m direct'
        nested, direct = gc.commit_invocations(command, cwd)
        path = getattr(nested, 'body_path', None)
        return (getattr(nested, 'subcommand_end', None) == command.index('commit') + len('commit')
                and path is not None and [(w.start, w.end, w.quote) for w in path] == [
                    (command.index('"'), command.index('"', command.index('"') + 1) + 1, '"'),
                    (command.index("'"), command.index("'", command.index("'") + 1) + 1, "'")]
                and getattr(direct, 'subcommand_end', None) == command.rindex('commit') + len('commit')
                and getattr(direct, 'body_path', None) == ())
    _record(cases, 'nested invocation carries enclosing source word spans and quote styles', _nested_offsets)

    def _unsafe_body_offsets():
        command = "bash -c 'git com'\"mit -m nested\"; git commit -m direct"
        nested, direct = gc.commit_invocations(command, cwd)
        return (getattr(nested, 'subcommand_end', 'missing') is None
                and getattr(nested, 'body_path', 'missing') is None
                and getattr(direct, 'subcommand_end', None) == command.rindex('commit') + len('commit'))
    _record(cases, 'unsafe body has no rewrite coordinates without losing the later direct offset',
            _unsafe_body_offsets)

    def _legacy_construction():
        direct = gc.commit_invocations("bash -c 'git com'\"mit -m nested\"; git commit -m direct", cwd)[1]
        legacy = gc.CommitInvocation(direct.sub, direct.rest, direct.cwd, direct.inline_env,
                                     direct.git_env, direct.assignments)
        return legacy.subcommand_end is None and legacy.body_path is None and legacy == direct
    _record(cases, 'rewrite metadata defaults preserve legacy construction and equality', _legacy_construction)

    # --- parse_commit_args ------------------------------------------------------------
    _record(cases, "-am reads as -a + -m <msg>",
            lambda: gc.parse_commit_args(["-am", "x"]) == (True, False, []))
    _record(cases, "--amend is read",
            lambda: gc.parse_commit_args(["--amend", "--no-edit"]) == (False, True, []))
    _record(cases, "pathspec after -- is read",
            lambda: gc.parse_commit_args(["-F", "m", "--", "a", "b"]) == (False, False, ["a", "b"]))

    # --- staged_paths / incoming_paths against a real repo ------------------------------
    repo = make_repo()
    with open(os.path.join(repo, "a.txt"), "a") as fh:
        fh.write("dirty\n")

    def _empty_index():
        paths, err = gc.staged_paths([], repo)
        return paths == set() and err is None
    _record(cases, "empty index, plain commit -> no paths", _empty_index)

    def _include_dirty():
        paths, _ = gc.staged_paths(["-a", "-m", "x"], repo)
        return paths == {"a.txt"}
    _record(cases, "-a includes the dirty tracked file", _include_dirty)

    def _amend_paths():
        paths, _ = gc.staged_paths(["--amend", "--no-edit"], repo)
        return "a.txt" in paths
    _record(cases, "--amend republishes HEAD's paths", _amend_paths)

    def _git_failure():
        paths, err = gc.staged_paths([], tempfile.mkdtemp(prefix="gcseam_norepo_"))
        return paths is None and "diff --cached" in err
    _record(cases, "git failure reports the failing subcommand", _git_failure)

    with open(os.path.join(repo, "b.txt"), "w") as fh:
        fh.write("staged elsewhere\n")
    git(repo, "add", "b.txt")

    def _pathspec_only():
        paths, _ = gc.staged_paths(["-m", "x", "--", "a.txt"], repo)
        return paths == {"a.txt"}
    _record(cases, "pathspec-only commit publishes only its pathspec", _pathspec_only)

    def _include_index():
        paths, _ = gc.staged_paths(["-i", "-m", "x", "--", "a.txt"], repo)
        return paths == {"a.txt", "b.txt"}
    _record(cases, "-i adds the index to the pathspec", _include_index)

    with open(os.path.join(repo, "spec.txt"), "w") as fh:
        fh.write("a.txt\n")

    def _pathspec_file():
        paths, _ = gc.staged_paths(["-m", "x", "--pathspec-from-file=spec.txt"], repo)
        return paths == {"a.txt"}
    _record(cases, "--pathspec-from-file is read as the pathspec", _pathspec_file)

    def _pathspec_file_stdin():
        paths, err = gc.staged_paths(["-m", "x", "--pathspec-from-file=-"], repo)
        return paths is None and "pathspec-from-file" in err
    _record(cases, "--pathspec-from-file=- cannot be read -> failure", _pathspec_file_stdin)

    # --- S4: staged_paths' pathspec scope -- fixes the known defect where another session's
    # staged files block or stale a pathspec commit -------------------------------------
    repo2 = make_repo()
    with open(os.path.join(repo2, "other.txt"), "w") as fh:
        fh.write("other\n")
    git(repo2, "add", "other.txt")
    with open(os.path.join(repo2, "mine.txt"), "w") as fh:
        fh.write("mine\n")
    git(repo2, "add", "mine.txt")

    def _s4_excludes():
        paths, _ = gc.staged_paths(["-m", "x", "--", "mine.txt"], repo2)
        return paths == {"mine.txt"}
    _record(cases, "S4: a pathspec commit excludes another staged file", _s4_excludes)

    def _s4_reports_added():
        paths, _ = gc.staged_paths(["-m", "x", "--", "mine.txt"], repo2)
        return "mine.txt" in paths
    _record(cases, "S4: an added file outside .claude/ still appears here -- this seam does not "
                   "judge SCOPE, only the committed set; the guard judges .claude/ scope", _s4_reports_added)

    def _s4_keeps_index():
        paths, _ = gc.staged_paths(["-i", "-m", "x", "--", "mine.txt"], repo2)
        return paths == {"mine.txt", "other.txt"}
    _record(cases, "S4: -i keeps the whole index despite the pathspec", _s4_keeps_index)

    def _s4_include_alias():
        paths, _ = gc.staged_paths(["--include", "-m", "x", "--", "mine.txt"], repo2)
        return paths == {"mine.txt", "other.txt"}
    _record(cases, "S4: --include is the same flag as -i", _s4_include_alias)

    git(repo, "checkout", "-q", "-b", "feature")
    with open(os.path.join(repo, ".claude", "hooks", "h.py") if os.makedirs(os.path.join(repo, ".claude", "hooks"), exist_ok=True) is None else "", "w") as fh:
        fh.write("h = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feature hook")
    git(repo, "checkout", "-q", "master") if subprocess.run(["git", "rev-parse", "--verify", "master"], cwd=repo, capture_output=True).returncode == 0 else git(repo, "checkout", "-q", "main")

    def _merge_paths():
        paths, _ = gc.incoming_paths("merge", ["feature"], repo)
        return paths is not None and ".claude/hooks/h.py" in paths
    _record(cases, "merge <branch> reports the branch's changed paths", _merge_paths)
    _record(cases, "merge --no-commit reports nothing (the later commit is judged)",
            lambda: gc.incoming_paths("merge", ["--no-commit", "feature"], repo)[0] == set())

    def _cherry_pick_paths():
        paths, _ = gc.incoming_paths("cherry-pick", ["feature"], repo)
        return paths is not None and ".claude/hooks/h.py" in paths
    _record(cases, "cherry-pick <rev> reports the rev's paths", _cherry_pick_paths)

    for flags in (["-F", "msg.txt"], ["--file", "msg.txt"], ["-m", "a message"], ["-s", "ort"],
                  ["--strategy", "ort"], ["-X", "theirs"], ["--strategy-option", "theirs"]):
        def _merge_option(flags=flags):
            paths, failed = gc.incoming_paths("merge", flags + ["feature"], repo)
            return failed is None and paths is not None and ".claude/hooks/h.py" in paths
        _record(cases, "merge %s <value> <branch> reads the branch, not the option's value" % flags[0],
                _merge_option)

    def _revert_mainline():
        paths, failed = gc.incoming_paths("revert", ["-m", "1", "feature"], repo)
        return failed is None and paths is not None and ".claude/hooks/h.py" in paths
    _record(cases, "revert -m <parent> <rev> reads the rev, not the mainline number", _revert_mainline)

    # A lone `-` is git's `@{-1}`, the previous branch: `git merge -`, `git cherry-pick -` and `git revert -` act on it.
    dash_repo = make_repo()
    origin_branch = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=dash_repo,
                                   capture_output=True, text=True, check=True).stdout.strip()
    git(dash_repo, "checkout", "-q", "-b", "prevbranch")
    os.makedirs(os.path.join(dash_repo, ".claude", "hooks"), exist_ok=True)
    with open(os.path.join(dash_repo, ".claude", "hooks", "dash.py"), "w") as fh:
        fh.write("h = 1\n")
    git(dash_repo, "add", "-A")
    git(dash_repo, "commit", "-q", "-m", "previous branch change")
    git(dash_repo, "checkout", "-q", origin_branch)
    for sub in ("merge", "cherry-pick", "revert"):
        def _dash_ref(sub=sub):
            paths, failed = gc.incoming_paths(sub, ["-"], dash_repo)
            return failed is None and paths is not None and ".claude/hooks/dash.py" in paths
        _record(cases, "git %s - reads the previous branch's paths" % sub, _dash_ref)
    _record(cases, "a lone - resolves as the previous branch ref",
            lambda: gc.ref_resolves("merge", ["-"], dash_repo))

    # round 8 F7: each subcommand's own option row says which words carry a value, so `-s` is cherry-pick's signoff
    # (no value) but merge's strategy (one), and `--mainline` and `--cleanup` take theirs
    for sub, flags in (("merge", ["--cleanup", "strip"]), ("merge", ["--into-name", "x"]),
                       ("merge", ["--no-ff", "-Sabc"]), ("cherry-pick", ["--mainline", "1"]),
                       ("cherry-pick", ["-s"]), ("cherry-pick", ["--cleanup", "strip", "-x"]),
                       ("cherry-pick", ["--strategy", "ort"]), ("revert", ["--mainline", "1"]),
                       ("revert", ["-s", "--cleanup", "strip"])):
        def _subcommand_option(sub=sub, flags=flags):
            paths, failed = gc.incoming_paths(sub, flags + ["feature"], repo)
            return failed is None and paths is not None and ".claude/hooks/h.py" in paths
        _record(cases, "%s %s <branch> reads the branch" % (sub, " ".join(flags)), _subcommand_option)

    _record(cases, "merge <branch> resolves as a ref",
            lambda: gc.ref_resolves("merge", ["--cleanup", "strip", "feature"], repo))
    _record(cases, "a cherry-pick's mainline value is no ref",
            lambda: not gc.ref_resolves("cherry-pick", ["-m", "1"], repo))

    def _revert_ref_created():
        return (gc.ref_names_created({"feature"}, "revert", ["--mainline", "1", "feature"])
                and not gc.ref_names_created({"1"}, "revert", ["--mainline", "1", "feature"]))
    _record(cases, "the ref a revert names is the one created", _revert_ref_created)

    # round 8 F8: the invocation's third item is the prefix assignments with git's own flags on top, each built once
    _record(cases, "git's repository flags and -c ride the invocation's environment",
            lambda: gc.git_invocation("A=1 git -c a.b=c --git-dir d --work-tree w status")[2]
            == {"A": "1", "GIT_CONFIG_PARAMETERS": "'a.b=c'", "GIT_DIR": "d", "GIT_WORK_TREE": "w"})
    _record(cases, "a plain call sets nothing",
            lambda: gc.git_invocation("git -C x status")[2] == {})

    # refs_created and the push plan read operands through each subcommand's option table, so a value is no operand
    for sub, rest, want in (("fetch", ["--depth", "1", "origin"], {"origin/"}),
                            ("fetch", ["-j", "4", "origin"], {"origin/"}),
                            ("fetch", ["--dep", "1", "origin", "main:side"], {"side"}),
                            ("branch", ["-u", "origin/main"], set()),
                            ("tag", ["-m", "msg", "v1"], {"v1"})):
        _record(cases, "%s %s creates %s" % (sub, " ".join(rest), sorted(want)),
                lambda sub=sub, rest=rest, want=want: gc.refs_created(sub, rest) == want)

    # The class, against git's own grammar: `git <sub> -h` shows `--name <v>` for a value that may be the next word
    # and `--name[=<v>]` for an attached one only.
    def _wrong_options(sub, usage):
        """The option words of `usage` (a `git <sub> -h` text) the table reads with the wrong value shape, or None for no rows."""
        rows = re.findall(r"^\s+(?:-(\w), )?--(?:\[no-\])?([\w-]+)( <| \(|\[=)", usage, re.M)
        wrong = []
        for short, name, shape in rows:
            want = ["V", "R"] if shape == "[=" else ["R"]
            wrong += [word for word in ["--" + name] + (["-" + short] if short else [])
                      if options([word, "V", "R"], *GIT_OPTIONS[sub]).operands != want]
        return wrong if rows else None

    for sub in ("fetch", "push", "pull"):
        wrong = []
        def _option_grammar(sub=sub, wrong=wrong):
            usage = subprocess.run(["git", sub, "-h"], capture_output=True, text=True, cwd=repo).stdout
            found = _wrong_options(sub, usage)
            wrong[:] = found or []
            return found == []
        _record(cases, lambda sub=sub, wrong=wrong:
                "git %s -h: every option takes its value as git does (wrong: %s)" % (sub, wrong),
                _option_grammar)

    # The installed git shows only its own options, so a release newer than the machine's is proved from its rows:
    # git 2.56 `fetch -h` (builtin/fetch.c) adds these two value options, and `pull` takes them from fetch.
    newer_rows = ("    --negotiation-restrict <revision>\n                          report that we have only objects "
                  "reachable from this object\n    --negotiation-include <revision>\n                          "
                  "ensure this ref is always sent as a negotiation have\n")
    for sub in ("fetch", "pull"):
        _record(cases, lambda sub=sub: "git %s as git 2.56 prints it: every option takes its value (wrong: %s)"
                % (sub, _wrong_options(sub, newer_rows)),
                lambda sub=sub: _wrong_options(sub, newer_rows) == [])

    # --- bypass_declared ----------------------------------------------------------------
    os.environ.pop("HARNESS_X_TEST", None)
    _record(cases, "bypass: inline VAR=1",
            lambda: gc.bypass_declared({"HARNESS_X_TEST": "1"}, "HARNESS_X_TEST"))
    _record(cases, "bypass: absent -> False", lambda: not gc.bypass_declared({}, "HARNESS_X_TEST"))
    os.environ["HARNESS_X_TEST"] = "1"
    _record(cases, "bypass: hook env VAR=1", lambda: gc.bypass_declared({}, "HARNESS_X_TEST"))

    # --- the command's GIT_* environment ----------------------------------------------
    # A commit through another index (`GIT_INDEX_FILE=<f> git commit`, or an earlier `export`)
    # publishes THAT index. Guards that read the default index judged content the commit never had.
    def _exported_index():
        found = gc.commit_invocations("export GIT_INDEX_FILE=/tmp/alt.index && git commit -m x", cwd)
        git_env = getattr(found[0], "git_env", {}) if found else {}
        return git_env.get("GIT_INDEX_FILE") == "/tmp/alt.index"
    _record(cases, "an exported GIT_INDEX_FILE reaches a later commit", _exported_index)

    def _inline_index():
        found = gc.commit_invocations("GIT_INDEX_FILE=/tmp/alt.index git commit -m x", cwd)
        git_env = getattr(found[0], "git_env", {}) if found else {}
        return git_env.get("GIT_INDEX_FILE") == "/tmp/alt.index"
    _record(cases, "an inline GIT_INDEX_FILE is part of the commit's git env", _inline_index)

    def _unset_index():
        found = gc.commit_invocations(
            "export GIT_INDEX_FILE=/tmp/alt.index; unset GIT_INDEX_FILE; git commit -m x", cwd)
        git_env = getattr(found[0], "git_env", None) if found else None
        return git_env == {"GIT_INDEX_FILE": None}
    _record(cases, "unset GIT_INDEX_FILE clears it for a later commit", _unset_index)

    def _non_git_export():
        found = gc.commit_invocations("export HARNESS_ALLOW_X=1 && git commit -m x", cwd)
        return bool(found and getattr(found[0], "git_env", None) == {} and found[0].inline_env == {})
    _record(cases, "a non-git export is neither git env nor an inline bypass", _non_git_export)

    alt_repo = make_repo()
    alt_index = os.path.join(alt_repo, "alt.index")
    alt_env = dict(os.environ, GIT_INDEX_FILE=alt_index)
    subprocess.run(["git", "read-tree", "HEAD"], cwd=alt_repo, env=alt_env, check=True, capture_output=True)
    with open(os.path.join(alt_repo, "alt_only.txt"), "w") as fh:
        fh.write("alt\n")
    subprocess.run(["git", "add", "alt_only.txt"], cwd=alt_repo, env=alt_env, check=True, capture_output=True)

    def _staged_named_index():
        try:
            paths, _ = gc.staged_paths([], alt_repo, env={"GIT_INDEX_FILE": alt_index})
        except TypeError:
            paths = None
        return paths == {"alt_only.txt"}
    _record(cases, "staged_paths reads the index the command names", _staged_named_index)

    def _staged_default_index():
        paths, _ = gc.staged_paths([], alt_repo)
        return paths == set()
    _record(cases, "staged_paths without it still reads the default index", _staged_default_index)

    def _assigned_literal_variable():
        found = gc.commit_invocations('IDX=/tmp/alt.index && GIT_INDEX_FILE="$IDX" git commit -m x', cwd)
        return bool(found and found[0].git_env.get("GIT_INDEX_FILE") == "/tmp/alt.index")
    _record(cases, "a once-assigned literal variable expands into the git env", _assigned_literal_variable)

    def _unexpandable_index():
        paths, problem = gc.staged_paths([], alt_repo, env={"GIT_INDEX_FILE": "$IDX"})
        return paths is None and "not a literal path" in (problem or "")
    _record(cases, "an unexpandable index fails instead of reading an empty index", _unexpandable_index)

    def _missing_index():
        paths, problem = gc.staged_paths([], alt_repo, env={"GIT_INDEX_FILE": os.path.join(alt_repo, "none.index")})
        return paths is None and "does not exist" in (problem or "")
    _record(cases, "a missing index fails instead of reading an empty index", _missing_index)

    # --- commit_message: the message a commit carries, read through the same parser ------------
    def message(rest, cwd="/work"):
        return gc.commit_message(rest, cwd)

    _record(cases, "commit_message joins repeated -m as paragraphs",
            lambda: message(["-m", "subject", "-m", "Triage: reach=local"])
            == "subject\n\nTriage: reach=local")
    _record(cases, "commit_message reads --message=<text> and an attached -m<text>",
            lambda: message(["--message=one"]) == "one" and message(["-mtwo"]) == "two")
    _record(cases, "commit_message reads the -m of a combined -am",
            lambda: message(["-am", "combined"]) == "combined")

    msg_repo = tempfile.mkdtemp(prefix="gcmsg_")
    with open(os.path.join(msg_repo, "msg.txt"), "w", encoding="utf-8") as fh:
        fh.write("from file\n\nTriage: reach=shared\n")
    _record(cases, "commit_message reads -F <file> relative to the commit's cwd",
            lambda: (message(["-F", "msg.txt"], msg_repo) or "").startswith("from file")
            and "Triage: reach=shared" in (message(["--file=msg.txt"], msg_repo) or ""))
    _record(cases, "commit_message reads --trailer as a trailer line",
            lambda: message(["-m", "s", "--trailer", "Triage: reach=local"]) == "s\n\nTriage: reach=local"
            and message(["-m", "s", "--trailer", "Reviewed-by=Z"]) == "s\n\nReviewed-by: Z")
    _record(cases, "commit_message is None for -F - (stdin)", lambda: message(["-F", "-"]) is None)
    _record(cases, "commit_message is None for an editor commit",
            lambda: message([]) is None and message(["-a"]) is None)
    _record(cases, "commit_message is None for an unreadable -F file",
            lambda: message(["-F", "absent.txt"], msg_repo) is None)

    # --- in_project: the one home for "does this commit belong to this project" -------------------
    # `dangerous_shell_guard` gates on it; a second copy would drift.
    def in_project(cwd_path, root):
        return gc.in_project(cwd_path, root)

    own = make_repo()
    os.makedirs(os.path.join(own, "sub"))
    _record(cases, "in_project: the project's own root is in the project",
            lambda: in_project(own, own) is True)
    _record(cases, "in_project: a subdirectory of the project is in the project",
            lambda: in_project(os.path.join(own, "sub"), own) is True)
    foreign = make_repo()
    _record(cases, "in_project: another repo is not the project", lambda: in_project(foreign, own) is False)
    _record(cases, "in_project: a directory that is no repo is not the project",
            lambda: in_project(tempfile.mkdtemp(prefix="gcseam_norepo_"), own) is False)

    def _linked_worktree_project():
        wt = os.path.join(own, "..", "gcseam_wt%s" % os.path.basename(own))
        git(own, "worktree", "add", "-q", os.path.abspath(wt))
        _WORKTREES.append((own, os.path.abspath(wt)))
        return in_project(os.path.abspath(wt), own) is True
    _record(cases, "in_project: a linked worktree shares the project's common dir", _linked_worktree_project)

    # --- repository-selecting globals: the commit targets the repo they name, not the caller's cwd --------
    own, foreign = own.replace("\\", "/"), foreign.replace("\\", "/")
    own_git, foreign_git = own + "/.git", foreign + "/.git"

    def targeted(command, base):
        found = gc.commit_invocations(command, base)
        return found[0] if found else None

    for label, command, base, expected in (
            ("--git-dir from an outside cwd", "git --git-dir=%s commit -m x" % own_git, foreign, True),
            ("--git-dir with a separate value token", "git --git-dir %s commit -m x" % own_git, foreign, True),
            ("a GIT_DIR prefix from an outside cwd", "GIT_DIR=%s git commit -m x" % own_git, foreign, True),
            ("a relative --git-dir under -C", "git -C %s --git-dir=.git commit -m x" % own, foreign, True),
            ("--git-dir naming a foreign repo from the project cwd",
             "git --git-dir=%s commit -m x" % foreign_git, own, False)):
        got = {}
        def _targeted(command=command, base=base, expected=expected, got=got):
            inv = targeted(command, base)
            got["value"] = inv is not None and gc.in_project(inv.cwd, own, inv.git_env)
            return got["value"] is expected
        _record(cases, lambda label=label, got=got: "in_project follows %s (got %r)" % (label, got.get("value")),
                _targeted)

    def _work_tree_travels():
        inv = targeted("git --git-dir=%s --work-tree=%s commit -m x" % (own_git, own), foreign)
        return (inv is not None and inv.git_env.get("GIT_WORK_TREE") == own
                and inv.git_env.get("GIT_DIR") == own_git)
    _record(cases, "--work-tree travels in git_env beside --git-dir", _work_tree_travels)

    # --- memoized: one dispatch reads one repo state, so a repeated read-only query runs once ---------
    spawned = []
    real_run = subprocess.run

    def counting_run(argv, *a, **k):
        spawned.append(list(argv))
        return real_run(argv, *a, **k)

    def spawns(fn):
        spawned[:] = []
        subprocess.run = counting_run
        try:
            fn()
        finally:
            subprocess.run = real_run
        return len(spawned)

    memoized = getattr(gc, "memoized", None)
    if memoized is None:
        _record(cases, "memoized: _git_commit offers a per-dispatch query cache", lambda: False)
    else:
        def twice_inside():
            with memoized():
                first = gc.run_git(["rev-parse", "HEAD"], own)
                second = gc.run_git(["rev-parse", "HEAD"], own)
                assert first and first == second
        _record(cases, "memoized: a repeated read-only query inside the block runs git once",
                lambda: spawns(twice_inside) == 1)
        _record(cases, "memoized: outside the block every query runs git",
                lambda: spawns(lambda: [gc.run_git(["rev-parse", "HEAD"], own) for _ in range(2)]) == 2)

        def other_env():
            with memoized():
                gc.run_git(["rev-parse", "HEAD"], own)
                gc.run_git(["rev-parse", "HEAD"], own, {"GIT_INDEX_FILE": os.path.join(own, ".git", "index")})
        _record(cases, "memoized: a query under another git environment runs again",
                lambda: spawns(other_env) == 2)

        def writes():
            with memoized():
                gc.run_git(["tag", "-f", "memo-probe"], own)
                gc.run_git(["tag", "-f", "memo-probe"], own)
        _record(cases, "memoized: a command outside the read-only set always runs",
                lambda: spawns(writes) == 2)

        fresh = getattr(gc, "fresh", None)
        invalidate = getattr(gc, "invalidate", None)
        if fresh is None or invalidate is None:
            _record(cases, "memoized: _git_commit offers fresh() and invalidate()", lambda: False)
        else:
            def invalidated():
                with memoized():
                    gc.run_git(["rev-parse", "HEAD"], own)
                    gc.invalidate()
                    gc.run_git(["rev-parse", "HEAD"], own)
            _record(cases, "memoized: invalidate() drops every answer the block held",
                    lambda: spawns(invalidated) == 2)

            def invalidated_nested():
                with memoized():
                    gc.run_git(["rev-parse", "HEAD"], own)
                    with fresh():
                        gc.run_git(["rev-parse", "HEAD"], own)
                        gc.invalidate()
                    gc.run_git(["rev-parse", "HEAD"], own)
            _record(cases, "memoized: invalidate() drops an outer block's answer from inside a fresh() block",
                    lambda: spawns(invalidated_nested) == 3)

        def options_first():
            with memoized():
                gc.run_git(["-c", "core.quotepath=off", "diff", "--name-only", "HEAD"], own)
                gc.run_git(["-c", "core.quotepath=off", "diff", "--name-only", "HEAD"], own)
        _record(cases, "memoized: a read-only subcommand after -c options is still cached",
                lambda: spawns(options_first) == 1)

        # The three facts a repository's location fixes (top level, git dir, common dir) are one read per folder.
        direct = {flags: gc.run_git(["rev-parse", *flags], own)
                  for flags in (("--show-toplevel",), ("--git-dir",), ("--git-common-dir",),
                                ("--git-dir", "--git-common-dir"), ("--git-common-dir", "--show-toplevel"))}

        def location_facts():
            with memoized():
                return {flags: gc.run_git(["rev-parse", *flags], own) for flags in direct}
        _record(cases, "memoized: the location facts of one folder cost one git read whatever flags ask for them",
                lambda: spawns(location_facts) == 1)
        _record(cases, "memoized: each location answer is byte-equal to what its own rev-parse prints",
                lambda: location_facts() == direct and all(direct.values()))

        def location_facts_per_folder():
            with memoized():
                for folder in (own, foreign, own, foreign):
                    gc.run_git(["rev-parse", "--show-toplevel"], folder)
                    gc.run_git(["rev-parse", "--git-common-dir"], folder)
        _record(cases, "memoized: the location facts are read once for each folder, not once for the block",
                lambda: spawns(location_facts_per_folder) == 2)

        def location_facts_per_env():
            with memoized():
                gc.run_git(["rev-parse", "--git-dir"], own)
                gc.run_git(["rev-parse", "--git-common-dir"], own, {"GIT_DIR": os.path.join(foreign, ".git")})
        _record(cases, "memoized: the location facts under another git environment are read again",
                lambda: spawns(location_facts_per_env) == 2)

        def location_facts_after_invalidate():
            with memoized():
                gc.run_git(["rev-parse", "--git-dir"], own)
                gc.invalidate()
                gc.run_git(["rev-parse", "--show-toplevel"], own)
        _record(cases, "memoized: invalidate() drops the location facts too",
                lambda: spawns(location_facts_after_invalidate) == 2)

        def location_facts_outside():
            for flag in ("--git-dir", "--git-common-dir", "--show-toplevel"):
                gc.run_git(["rev-parse", flag], own)
        _record(cases, "memoized: outside the block each location query runs git",
                lambda: spawns(location_facts_outside) == 3)

        inside_git_dir = os.path.join(own, ".git")
        direct_in_git_dir = gc.run_git(["rev-parse", "--git-dir"], inside_git_dir)

        def location_facts_where_toplevel_fails():
            with memoized():
                got = (gc.run_git(["rev-parse", "--show-toplevel"], inside_git_dir),
                       gc.run_git(["rev-parse", "--git-dir"], inside_git_dir))
            return got
        _record(cases, "memoized: a folder whose top level git cannot name still answers --git-dir as git does",
                lambda: location_facts_where_toplevel_fails() == (None, direct_in_git_dir) and direct_in_git_dir)

        def env_overlays():
            with memoized():
                a = gc.run_git(["rev-parse", "--git-dir"], own, {"GIT_DIR": os.path.join(foreign, ".git")})
                b = gc.run_git(["rev-parse", "--git-dir"], own)
                return a, b

        def _memo_env_overlays():
            a_top, b_top = env_overlays()
            return (a_top is not None and b_top is not None
                    and a_top.strip() != b_top.strip())
        _record(cases, "memoized: case_memo_key_separates_env_overlays -- another GIT_DIR never shares an answer",
                _memo_env_overlays)

        def _memo_linked_worktrees():
            linked = tempfile.mkdtemp(prefix="gcseam_linked_")
            shutil.rmtree(linked)
            git(own, "worktree", "add", "-q", "--detach", linked)
            _WORKTREES.append((own, linked))
            with memoized():
                main_top = gc.run_git(["rev-parse", "--show-toplevel"], own)
                linked_top = gc.run_git(["rev-parse", "--show-toplevel"], linked)
            return (main_top and linked_top
                    and os.path.normcase(os.path.realpath(main_top.strip()))
                    != os.path.normcase(os.path.realpath(linked_top.strip())))
        _record(cases, "memoized: case_memo_key_separates_linked_worktrees", _memo_linked_worktrees)

        _record(cases, "memoized: case_memo_never_caches_a_non_read_only_subcommand",
                lambda: spawns(writes) == 2)

        def _commit_msg_entry_is_never_memoized():
            import inspect
            import dangerous_shell_guard as _floor_git  # noqa: E402
            return "memoized" not in inspect.getsource(_floor_git.commit_msg_check) and gc._memo is None
        _record(cases, "memoized: case_commit_msg_entry_is_never_memoized",
                _commit_msg_entry_is_never_memoized)

    _record(cases, "run_git: a nonzero exit is None",
            lambda: gc.run_git(["config", "--get", "no.such.key"], own) is None)
    _record(cases, "run_git: an empty success is '' not None",
            lambda: gc.run_git(["tag", "-l", "no-such-tag"], own) == "")
    _record(cases, "run_git: a missing cwd is None",
            lambda: gc.run_git(["rev-parse", "HEAD"], os.path.join(own, "nope")) is None)
    _record(cases, "run_git: a None value in the overlay unsets the variable",
            lambda: gc.run_git(["rev-parse", "--git-dir"], own, {"GIT_DIR": None}) == ".git\n")

    mixed = make_repo()
    for name in ("b.txt", "c.txt"):
        with open(os.path.join(mixed, name), "w") as fh:
            fh.write("one\n")
    git(mixed, "add", "b.txt", "c.txt")
    git(mixed, "commit", "-q", "-m", "more")
    for name in ("a.txt", "b.txt"):
        with open(os.path.join(mixed, name), "a") as fh:
            fh.write("two\n")
    git(mixed, "add", "b.txt")
    include = ["-i", "--", "a.txt"]
    _record(cases, "commit_source: -i with every other staged path equal to its working copy reads the worktree",
            lambda: gc.commit_source(include, mixed) == "worktree")
    with open(os.path.join(mixed, "b.txt"), "a") as fh:
        fh.write("three\n")
    _record(cases, "commit_source: -i with another staged path that differs from its working copy is unreadable",
            lambda: gc.commit_source(include, mixed) is None)
    _record(cases, "commit_source: without a repo to read the legacy answer stands",
            lambda: gc.commit_source(include) == "worktree")
    _record(cases, "commit_source: a commit with no -i is judged on its own rule beside the same dirty file",
            lambda: gc.commit_source(["--", "a.txt"], mixed) == "worktree"
            and gc.commit_source(["-m", "x"], mixed) == "index")
    with open(os.path.join(mixed, "spec.txt"), "w") as fh:
        fh.write("a.txt\n")

    def _index_sourced_paths():
        return (gc.index_sourced_paths(["-i", "--pathspec-from-file=spec.txt"], mixed, None, ["a.txt", "b.txt"])
                == {"b.txt"}
                and gc.index_sourced_paths(["-m", "x"], mixed, None, ["a.txt"]) == {"a.txt"}
                and gc.index_sourced_paths(["--", "a.txt"], mixed, None, ["b.txt"]) == set())
    _record(cases, "index_sourced_paths: -i takes from the index only the paths its --pathspec-from-file does not name",
            _index_sourced_paths)

    reverted = make_repo()
    with open(os.path.join(reverted, "a.txt"), "a") as fh:
        fh.write("staged\n")
    git(reverted, "add", "a.txt")
    with open(os.path.join(reverted, "a.txt"), "w") as fh:
        fh.write("a\n")
    _record(cases, "commit_source: -i whose only staged path is its pathspec path, reverted in the worktree, reads the worktree",
            lambda: gc.commit_source(["-i", "--", "a.txt"], reverted) == "worktree")

    unborn = tempfile.mkdtemp(prefix="gcseam_unborn_")
    _REPOS_TO_CLEAN.append(unborn)
    git(unborn, "init", "-q")
    os.makedirs(os.path.join(unborn, ".claude", "commands"))
    with open(os.path.join(unborn, ".claude", "commands", "x.md"), "w") as fh:
        fh.write("x\n")
    git(unborn, "add", "-A")
    _record(cases, "a pathspec commit in a repo with no HEAD reads its staged path, not a failed diff",
            lambda: gc.staged_paths(["-m", "x", "--", ".claude/commands/x.md"], unborn)
            == ({".claude/commands/x.md"}, None))
    _record(cases, "an index commit in a repo with no HEAD reads its staged path",
            lambda: gc.staged_paths(["-m", "x"], unborn) == ({".claude/commands/x.md"}, None))

    # VC1: an `env -C`/`--chdir` operand and a launcher argv word read as the one word bash passes, or not at all.
    spaced = tempfile.mkdtemp(prefix="gcseam split ")
    _REPOS_TO_CLEAN.append(spaced)

    def _split_env_c():
        found = gc.commit_invocations('X="%s"; env -C $X bash -c "git commit -m x"' % spaced, cwd)
        return len(found) == 1 and found[0].cwd is None
    _record(cases, "an env -C operand bash splits leaves the launched body's directory unknown", _split_env_c)

    def _quoted_env_chdir():
        found = gc.commit_invocations('X="%s"; env --chdir="$X" bash -c "git commit -m x"' % spaced, cwd)
        return (len(found) == 1 and found[0].cwd is not None
                and os.path.normcase(os.path.abspath(found[0].cwd)) == os.path.normcase(os.path.abspath(spaced)))
    _record(cases, "a quoted env --chdir operand names the launched body's directory", _quoted_env_chdir)

    def _split_body_word():
        found = gc.commit_invocations('C="git -C /peer commit -m x"; bash -c $C', cwd)
        return all(call.cwd is None for call in found)
    _record(cases, "a launcher body word bash splits is no body the seam reads as one", _split_body_word)

    def _literal_body():
        found = gc.commit_invocations("bash -c 'git -C /peer commit -m $X'", cwd)
        return (len(found) == 1 and found[0].read_rest == ['-m', None]
                and found[0].raw_rest == ['-m', '$X'])
    _record(cases, "a single-quoted launcher body stays literal text", _literal_body)

    # VC16: a body the seam walks reads the names its parent redefines, as the top level does.
    shadowed = tempfile.mkdtemp(prefix="gcseam_vc16_")
    _REPOS_TO_CLEAN.append(shadowed)

    def _shadowed_body():
        found = gc.commit_invocations('cd() { builtin cd /; }; X=$(cd "%s" && git commit -m m)' % shadowed, cwd)
        return len(found) == 1 and found[0].cwd is None
    _record(cases, "a substitution body's commit reads the parent's redefined cd as unread", _shadowed_body)

    # F5: a body the seam resolves from a variable is walked under the parent's meaning plus its own redefinitions.
    body = 'alias cd=:; cd /tmp; git commit -m m'

    def _resolved_body(body=body):
        found = gc.commit_invocations('B=%s; bash -c "$B"' % shlex.quote(body), cwd)
        return len(found) == 1 and found[0].cwd is None
    _record(cases, "a resolved launcher body reads the name its own text redefines", _resolved_body)

    body = 'cd /tmp; git commit -m m'

    def _plain_resolved_body(body=body):
        found = gc.commit_invocations('B=%s; bash -c "$B"' % shlex.quote(body), cwd)
        return len(found) == 1 and found[0].cwd is not None
    _record(cases, "the plain resolved launcher body control still reads its directory", _plain_resolved_body)

    # F6: `$(pwd)` runs the program `pwd`; a function, alias or PATH write in the call can make it run other code.
    def _redefined_pwd():
        found = gc.commit_invocations('pwd() { echo /peer; }; git -C "$(pwd)" commit -m x', cwd)
        return len(found) == 1 and found[0].cwd is None
    _record(cases, "a $(pwd) the call can redefine names no repository", _redefined_pwd)

    def _path_written_pwd():
        found = gc.commit_invocations('PATH=/x; git -C "$(pwd)" commit -m x', cwd)
        return len(found) == 1 and found[0].cwd is None
    _record(cases, "a PATH the call writes leaves $(pwd) unread", _path_written_pwd)

    def _plain_pwd():
        found = gc.commit_invocations('git -C "$(pwd)" commit -m x', cwd)
        return len(found) == 1 and found[0].cwd is not None
    _record(cases, "the plain $(pwd) control still reads the shell's directory", _plain_pwd)

    # One program-position reader for a wrapped call: a wrapper that only moves the process (`timeout`, `nohup`, `nice`,
    # `exec`, `stdbuf`) runs its operand in the shell's directory and environment, so the call is proved like a bare one;
    # `env`, `sudo` and `xargs` own the environment or the arguments, so the call stays opaque, and `unwrapped` is the
    # call as the shell and the wrapper's own literal options place it (its directory option, `NAME=value` words).
    def _norm(path):
        return None if path is None else os.path.normcase(os.path.normpath(path))

    base_dir = tempfile.gettempdir().replace("\\", "/")
    target = base_dir + "/wrapped_target"
    for spelling in ("timeout 5 git commit -m x", "nohup git commit -m x", "exec git commit -m x",
                     "nice -n 5 git commit -m x", "stdbuf -o0 git commit -m x"):
        def _transparent(spelling=spelling):
            found = gc.git_invocations(spelling, cwd)
            return (len(found) == 1 and found[0].sub == "commit" and _norm(found[0].cwd) == _norm(cwd)
                    and found[0].opaque == "")
        _record(cases, "%r runs the commit in the shell's directory: a proved call" % spelling.split()[0], _transparent)

    def _unwrapped(command):
        found = gc.git_invocations(command, cwd)
        return found[0] if len(found) == 1 and found[0].cwd is None and found[0].opaque == "wrapper" else None

    def _env_dir():
        call = _unwrapped("env -C %s git commit -m x" % target)
        return bool(call and call.unwrapped and _norm(call.unwrapped.cwd) == _norm(target))
    _record(cases, "an env -C directory places the wrapped call; the call stays opaque", _env_dir)

    def _sudo_dir():
        call = _unwrapped("sudo -D %s git commit -m x" % target)
        return bool(call and call.sub == "commit" and call.unwrapped and _norm(call.unwrapped.cwd) == _norm(target))
    _record(cases, "a sudo -D directory places the wrapped call; the call stays opaque", _sudo_dir)

    def _sudo_chdir_long():
        call = _unwrapped("sudo --chdir=%s git commit -m x" % target)
        return bool(call and call.unwrapped and _norm(call.unwrapped.cwd) == _norm(target))
    _record(cases, "a sudo --chdir= directory places the wrapped call", _sudo_chdir_long)

    def _env_dir_then_c():
        call = _unwrapped("env -C %s git -C sub commit -m x" % target)
        return bool(call and call.unwrapped and _norm(call.unwrapped.cwd) == _norm(target + "/sub"))
    _record(cases, "the git -C operand resolves from the wrapper's directory", _env_dir_then_c)

    def _env_unread_dir():
        call = _unwrapped('env -C "$D" git commit -m x')
        return bool(call and call.unwrapped and call.unwrapped.cwd is None and call.unwrapped.opaque == "chdir")
    _record(cases, "an env -C directory the shell does not hold reads as a chdir the call cannot place", _env_unread_dir)

    def _env_plain():
        call = _unwrapped("env git commit -m x")
        return bool(call and call.unwrapped and _norm(call.unwrapped.cwd) == _norm(cwd))
    _record(cases, "an env with no directory option leaves the call in the shell's directory", _env_plain)

    def _env_assignment():
        call = _unwrapped("env GIT_DIR=%s/.git git commit -m x" % target)
        return bool(call and call.unwrapped and _norm(call.unwrapped.git_env.get("GIT_DIR")) == _norm(target + "/.git"))
    _record(cases, "an env NAME=value word is in the wrapped call's environment", _env_assignment)

    def _xargs():
        call = _unwrapped("xargs -i git add {}")
        return bool(call and call.sub == "add" and call.unwrapped and _norm(call.unwrapped.cwd) == _norm(cwd))
    _record(cases, "an xargs call whose option takes no next word finds its git call", _xargs)

    def _bare_has_none():
        found = gc.git_invocations("git commit -m x", cwd)
        return len(found) == 1 and found[0].unwrapped is None
    _record(cases, "a call behind no wrapper has no unwrapped reading", _bare_has_none)

    # An absolute `-C` names its repository whatever directory the shell holds, in the spelling the shell takes
    # (`/c/...` and `/tmp/...` under Git Bash); a core command that is no builtin (`submodule`) is never an alias.
    def _msys_absolute_c():
        found = gc.git_invocations('cd "$D"; git -C /tmp/wrapped_target commit -m x', cwd)
        return len(found) == 1 and found[0].cwd is not None and found[0].opaque == ""
    _record(cases, "an absolute -C in the shell's own spelling places the call from an unknown directory", _msys_absolute_c)

    def _relative_c_unknown():
        found = gc.git_invocations('cd "$D"; git -C sub commit -m x', cwd)
        return len(found) == 1 and found[0].cwd is None and found[0].opaque == "cwd"
    _record(cases, "a relative -C from an unknown directory stays unplaced", _relative_c_unknown)

    def _core_command_unknown_directory():
        found = gc.git_invocations('cd "$D"; git submodule status', cwd)
        return [call.sub for call in found] == ["submodule"]
    _record(cases, "a core command that is no builtin reads as itself from an unknown directory", _core_command_unknown_directory)

    def _alias_unknown_directory():
        found = gc.git_invocations('cd "$D"; git ci -m x', cwd)
        return [call.sub for call in found] == [sw._UNPROVABLE]
    _record(cases, "a name no command owns stays unread from an unknown directory", _alias_unknown_directory)

    # git takes `-p` and `-c` ahead of an alias's subcommand (observed on git 2.54), so an installed alias that leads
    # with one runs that subcommand; a `-c` of a key that may name a program stays unread, as `git $SUB` does.
    alias_repo = make_repo()
    git(alias_repo, "config", "alias.hr", "-p reset --hard")
    git(alias_repo, "config", "alias.qr", "-c core.quotepath=off reset --hard")
    git(alias_repo, "config", "alias.er", "-c core.editor=x commit")

    def _alias_with_leading_options():
        found = [(call.sub, call.rest) for name in ("hr", "qr", "er")
                 for call in gc.git_invocations("git %s HEAD" % name, alias_repo)]
        return found == [("reset", ["--hard", "HEAD"]), ("reset", ["--hard", "HEAD"]), (sw._UNPROVABLE, ["HEAD"])]
    _record(cases, "an installed alias that leads with -p or an inert -c runs its subcommand", _alias_with_leading_options)

    # A global option whose value the shell does not hold is still the option its own words name: the subcommand is the
    # word after it, and the repository the option selects is a value the shell does not hold.
    def _unread_option_value_keeps_the_subcommand():
        found = gc.git_invocations('git --git-dir="$X" log -1', cwd)
        return (len(found) == 1 and found[0].sub == "log" and found[0].rest == ["-1"]
                and found[0].git_env.get("GIT_DIR") == sw._UNPROVABLE)
    _record(cases, "--git-dir with a value the shell does not hold keeps the subcommand after it",
            _unread_option_value_keeps_the_subcommand)

    def _unread_work_tree_option_value():
        found = gc.git_invocations('git --work-tree="$W"/x commit -m y', cwd)
        return (len(found) == 1 and found[0].sub == "commit"
                and found[0].git_env.get("GIT_WORK_TREE") == sw._UNPROVABLE)
    _record(cases, "a --work-tree value with a quoted expansion keeps the subcommand after it",
            _unread_work_tree_option_value)

    def _unquoted_option_value_may_split():
        found = gc.git_invocations('git --git-dir=$X log', cwd)
        return [call.sub for call in found] == [sw._UNPROVABLE]
    _record(cases, "an unquoted expansion in an option value may split into the subcommand, so it stays unread",
            _unquoted_option_value_may_split)

    def _unread_word_stays_the_subcommand():
        found = gc.git_invocations('git $X log', cwd)
        return [call.sub for call in found] == [sw._UNPROVABLE]
    _record(cases, "a bare word the shell does not hold still reads as an unread subcommand",
            _unread_word_stays_the_subcommand)

    def _unread_dash_c_value_stays_unread():
        found = gc.git_invocations('git -$X log', cwd)
        return [call.sub for call in found] == [sw._UNPROVABLE]
    _record(cases, "an option word with an unread name still reads as an unread subcommand",
            _unread_dash_c_value_stays_unread)

    # A GIT_* name the shell exports on some paths holds, for the call, each literal a path gives it: the call keeps the
    # set where it keeps `$unprovable`, and only where every path's value is a literal (or no export).
    def _conditional_literal_export_keeps_its_values():
        found = gc.git_invocations('if c; then export GIT_DIR=/m/.git; fi; git commit -m x', cwd)
        return (len(found) == 1 and found[0].git_env.get("GIT_DIR") == sw._UNPROVABLE
                and found[0].git_env_maybe.get("GIT_DIR") == frozenset({"/m/.git", None}))
    _record(cases, "a conditional literal export keeps the literal beside its absence", _conditional_literal_export_keeps_its_values)

    def _one_path_exports_one_literal_and_one_another_name():
        found = gc.git_invocations('if c; then export GIT_WORK_TREE=/m; fi; git add a', cwd)
        return len(found) == 1 and found[0].git_env_maybe.get("GIT_WORK_TREE") == frozenset({"/m", None})
    _record(cases, "a conditional literal GIT_WORK_TREE export keeps its literal",
            _one_path_exports_one_literal_and_one_another_name)

    def _unread_export_is_one_paths_value():
        found = gc.git_invocations('if c; then export GIT_DIR="$X"; fi; git commit -m x', cwd)
        return (len(found) == 1 and found[0].git_env.get("GIT_DIR") == sw._UNPROVABLE
                and found[0].git_env_maybe.get("GIT_DIR") == frozenset({sw._UNPROVABLE, None}))
    _record(cases, "an export the shell does not hold is that path's value beside the other path's none",
            _unread_export_is_one_paths_value)

    def _later_assignment_drops_the_values():
        found = gc.git_invocations('if c; then export GIT_DIR=/m/.git; fi; export GIT_DIR=/w/.git; git commit -m x', cwd)
        return len(found) == 1 and not found[0].git_env_maybe
    _record(cases, "a later assignment of the name leaves no set of the earlier path's value", _later_assignment_drops_the_values)

    # The text assigns a name more than once: each path holds the last literal it assigned, so the paths' literals are
    # the set, and a straight run holds the last one.
    def _two_branches_assign_two_literals():
        found = gc.git_invocations('if c; then export GIT_DIR=/m/.git; else export GIT_DIR=/w/.git; fi; git commit -m x', cwd)
        return (len(found) == 1 and found[0].git_env.get("GIT_DIR") == sw._UNPROVABLE
                and found[0].git_env_maybe.get("GIT_DIR") == frozenset({"/m/.git", "/w/.git"}))
    _record(cases, "a name each branch exports with its own literal keeps both literals", _two_branches_assign_two_literals)

    def _two_branches_assign_one_literal():
        found = gc.git_invocations('if c; then export GIT_DIR=/proj/w/.git; else export GIT_DIR=/proj/w/.git; fi; git commit -m x', cwd)
        return (len(found) == 1 and found[0].git_env.get("GIT_DIR", "").replace("\\", "/").endswith("/proj/w/.git")
                and not found[0].git_env_maybe)
    _record(cases, "a name both branches export with one literal holds it", _two_branches_assign_one_literal)

    def _a_straight_run_holds_the_last_literal():
        found = gc.git_invocations('export GIT_DIR=/proj/m/.git; export GIT_DIR=/proj/w/.git; git commit -m x', cwd)
        return len(found) == 1 and found[0].git_env.get("GIT_DIR", "").replace("\\", "/").endswith("/proj/w/.git")
    _record(cases, "a name exported twice in a straight run holds the last literal", _a_straight_run_holds_the_last_literal)

    def _a_case_clause_set():
        found = gc.git_invocations('case $x in a) export GIT_WORK_TREE=/m;; *) export GIT_WORK_TREE=/w;; esac; git add a', cwd)
        return len(found) == 1 and found[0].git_env_maybe.get("GIT_WORK_TREE", frozenset()) >= frozenset({"/m", "/w"})
    _record(cases, "a name each case clause exports keeps each literal", _a_case_clause_set)

    def _another_name_holds_its_last_literal():
        found = gc.git_invocations('D=/m; D=/w; git -C "$D" add a', cwd)
        return len(found) == 1 and (found[0].cwd or "").replace("\\", "/").replace(":", "").rstrip("/").lower() == "w"
    _record(cases, "a name the text sets twice holds the last literal it assigned", _another_name_holds_its_last_literal)

    def _own_assignment_overrides_the_values():
        found = gc.git_invocations('if c; then export GIT_DIR=/m/.git; fi; GIT_DIR="$X" git commit -m x', cwd)
        return len(found) == 1 and "GIT_DIR" not in found[0].git_env_maybe
    _record(cases, "the call's own assignment is no set of the shell's paths", _own_assignment_overrides_the_values)

    # `env` edits the environment of the program it runs: `-u NAME` and `--unset=NAME` remove a name, `-i` and `-`
    # start from an empty one, and `NAME=value` sets one, in order.
    def _env_edits_the_wrapped_calls_environment():
        cases = {
            'export GIT_DIR=/m/.git; env -u GIT_DIR git commit -m x': None,
            'export GIT_DIR=/m/.git; env --unset=GIT_DIR git commit -m x': None,
            'export GIT_DIR=/m/.git; env -i git commit -m x': None,
            'export GIT_DIR=/m/.git; env - git commit -m x': None,
            'export GIT_DIR=/m/.git; env -i GIT_DIR=/w/.git git commit -m x': "w/.git",
        }
        got = {}
        for command, want in cases.items():
            found = gc.git_invocations(command, cwd)
            call = found[0].unwrapped if found and found[0].unwrapped is not None else (found[0] if found else None)
            value = "<no git call>" if call is None else call.git_env.get("GIT_DIR")
            got[command] = value if value is None else value.replace("\\", "/").replace(":", "").lower()
        seen.update(got)
        return all(got[command] is None if want is None else (got[command] or "").endswith(want)
                   for command, want in cases.items())
    seen = {}
    _record(cases, lambda: "env -u, --unset, -i and - edit the wrapped git call's environment in order %s" % seen,
            _env_edits_the_wrapped_calls_environment)

    def _launcher_argument_trap():
        found = gc.git_invocations('cmd /c git add trap', cwd)
        return len(found) == 1 and found[0].unwrapped is not None and found[0].unwrapped.cwd == cwd
    _record(cases, "a launcher body whose argument is the word trap runs where the shell is", _launcher_argument_trap)

    def _trap_action_directory():
        found = gc.git_invocations("trap 'git add x' EXIT", cwd)
        return len(found) == 1 and found[0].unwrapped is not None and found[0].unwrapped.cwd is None
    _record(cases, "a trap action runs where the shell is when it fires, so its directory is unknown", _trap_action_directory)

    failures = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failures), len(cases)))
    return 1 if failures else 0


def main():
    try:
        return _run()
    finally:
        for repo, wt in _WORKTREES:
            subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", wt], capture_output=True)
            shutil.rmtree(wt, ignore_errors=True)
        for repo in _REPOS_TO_CLEAN:
            shutil.rmtree(repo, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
