#!/usr/bin/env python3
"""Proof for hooks/sidecar_workdir_guard.py, the child-side floor that keeps a worktree job out of the main checkout.

Each case pipes a PreToolUse payload into the guard armed with (workdir, main checkout, spill dir):
  deny    Write/Edit/NotebookEdit whose path is in the main checkout and outside the workdir: absolute, `..`
          climb from the workdir, a relative path on a payload cwd in the main checkout, a sibling worktree
  allow   a path in the workdir; the spill dir's report; a path outside the main checkout; a main-checkout job
          (workdir is the main root); a Read; a prefix-sibling (`<workdir>-x`)
  bash    a Bash command whose redirection, tee, cp/mv/install, sed -i/perl -i, git -C index write or python path
          literal lands in the main checkout is denied; reads, workdir/spill/temp writes, quoted mentions and
          unresolvable targets are allowed
  merge   sc_settings_with_bench_guard registers the guard on the three write tools, expanded with the launcher's values
  faults  a floor guard denies on its own failure: a payload it cannot read, a run that never ends (stdin held open
          past a deadline set in the case), an armed command that exits with neither 0 nor 2; the client's timeout,
          which would let the call run, outlasts the guard's own deadline
    python3 .claude/tests/test_sidecar_workdir_guard.py      0 pass, 1 failure
"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _sidecar_launch import bash_exe  # noqa: E402
from _module_closure import copy_closure  # noqa: E402
import _hook_call  # noqa: E402

CLAUDE = Path(__file__).resolve().parents[1]
# The merge runs over a root with no adaptation.json, so the guard's registration must be the launcher's own.
MERGE = '. "$CLAUDE_DIR/scripts/lib/sidecar_common.sh" >/dev/null 2>&1; SC_ROOT="$PLANT_ROOT"; SC_PROMPT_FILE="${PLANT_PROMPT:-}"; sc_settings_with_bench_guard ""'


def bare_root(tmp):
    # The merge runs <root>/scripts/lib/launch_settings.py, which imports adaptation and tool_profiles from <root>/tools,
    # so the planted root carries them and their table; skill data stays absent, which is what this fixture is for
    # (no adaptation.json).
    bare = Path(tmp, 'bare')
    hooks, tools = bare / 'hooks', bare / 'tools'
    hooks.mkdir(parents=True)
    tools.mkdir()
    copy_closure(bare, 'scripts/lib/launch_settings.py', 'hooks/_checkout_root.py', 'hooks/_git_run.py', 'tools/adaptation.py',
                 'tools/tool_profiles.py')
    (bare / 'guards').mkdir()
    (bare / 'guards' / 'tool_profiles.json').write_bytes((CLAUDE / 'guards' / 'tool_profiles.json').read_bytes())
    return bare.as_posix()
GUARD = CLAUDE / 'hooks' / 'sidecar_workdir_guard.py'
FAILS = []


def ck(name, ok, detail=''):
    print(('  PASS  ' if ok else '  FAIL  ') + name + ('' if ok else '\n        ' + str(detail)[:400]), flush=True)
    if not ok:
        FAILS.append(name)


def run(workdir, main, spill, tool, path, cwd=None, field='file_path', prompt=None, writes=None):
    stdin = json.dumps({'cwd': str(cwd or workdir), 'hook_event_name': 'PreToolUse', 'tool_name': tool,
                        'tool_input': {field: str(path), 'content': 'x'}})
    extra = [str(prompt) if prompt else ''] if prompt or writes else []
    if writes:
        extra.append(json.dumps(writes))
    # The guard's `main()` in this process: the decision cases need no fresh interpreter. The fault cases below keep the process.
    code, _out, err, _ = _hook_call.call(GUARD, stdin, argv=[str(workdir), str(main), str(spill)] + extra)
    return code, err


def run_bash(workdir, main, spill, command, cwd=None, prompt=None, writes=None):
    stdin = json.dumps({'cwd': str(cwd or workdir), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                        'tool_input': {'command': command}})
    extra = [str(prompt) if prompt else ''] if prompt or writes else []
    if writes:
        extra.append(json.dumps(writes))
    # The guard's `main()` in this process: the decision cases need no fresh interpreter. The fault cases below keep the process.
    code, _out, err, _ = _hook_call.call(GUARD, stdin, argv=[str(workdir), str(main), str(spill)] + extra)
    return code, err


def _m2_conflict_worktree(tmp):
    """A repo and a fresh linked worktree stopped mid-merge with the conflict resolved to one parent's side: the M2
    must-allow case `_must_allow_cases` leaves to a floor proof outside `_merge_guard_cases.merge_run_for`."""
    repo, wt, spill = Path(tmp, 'm2repo'), Path(tmp, 'm2linked'), Path(tmp, 'm2spill')
    repo.mkdir()
    spill.mkdir()

    def git(*args, cwd=repo, check=True):
        r = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', *args],
                           cwd=str(cwd), capture_output=True, text=True, encoding='utf-8')
        if check and r.returncode != 0:
            raise RuntimeError('git %r failed: %s' % (args, r.stderr))
        return r

    git('init', '-q', '-b', 'trunk')
    (repo / 'conflict.txt').write_text('base\n', encoding='utf-8')
    git('add', 'conflict.txt')
    git('commit', '-q', '-m', 'base')
    git('checkout', '-q', '-b', 'feature')
    (repo / 'conflict.txt').write_text('feature\n', encoding='utf-8')
    git('commit', '-q', '-am', 'feature')
    git('checkout', '-q', 'trunk')
    (repo / 'conflict.txt').write_text('trunk\n', encoding='utf-8')
    git('commit', '-q', '-am', 'trunk')
    git('worktree', 'add', '-q', '-b', 'linked', str(wt), 'trunk')
    stopped = git('merge', 'feature', cwd=wt, check=False)
    merge_head = git('rev-parse', '--git-path', 'MERGE_HEAD', cwd=wt).stdout.strip()
    if not os.path.isabs(merge_head):
        merge_head = str(wt / merge_head)
    if stopped.returncode == 0 or not os.path.exists(merge_head):
        raise RuntimeError('M2 fixture did not stop mid-merge: %r %r' % (stopped.returncode, stopped.stderr))
    (wt / 'conflict.txt').write_text('feature\n', encoding='utf-8')  # one parent's side (MERGE_HEAD)
    git('add', 'conflict.txt', cwd=wt)
    if git('diff', '--name-only', '--diff-filter=U', cwd=wt).stdout.strip():
        raise RuntimeError('M2 fixture still has unresolved paths')
    return repo, wt, spill


def main():
    if not GUARD.exists():
        ck('guard exists', False, GUARD)
        return
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        main_root = tmp / 'repo'
        work = main_root / '.claude' / 'worktrees' / 'w1'
        sibling = main_root / '.claude' / 'worktrees' / 'w2'
        spill = main_root / '.claude' / 'scratch' / 'drive' / 'out'
        outside = tmp / 'elsewhere'
        for d in (work, sibling, spill, outside, Path(str(work) + '-x')):
            d.mkdir(parents=True)
        a = (work, main_root, spill)

        def case(name, want, tool, path, **kw):
            rc, err = run(*a, tool, path, **kw)
            ck(name, rc == want and (want == 0 or work.as_posix() in err.replace(chr(92), '/')), (rc, err))

        case('deny Write to the main tests dir', 2, 'Write', main_root / '.claude' / 'tests' / 'x.py')
        case('deny Edit to a main tracked file', 2, 'Edit', main_root / '.claude' / 'tools' / 'task_record.py')
        case('deny NotebookEdit in the main checkout', 2, 'NotebookEdit', main_root / 'n.ipynb', field='notebook_path')
        case('deny a `..` climb from the workdir', 2, 'Write', work / '..' / '..' / 'tests' / 'x.py')
        case('deny a relative path on a main-checkout cwd', 2, 'Write', 'a.py', cwd=main_root)
        case('deny a sibling worktree', 2, 'Write', sibling / 'a.py')
        case('deny a prefix-sibling-free main root file', 2, 'Write', main_root / 'README.md')
        case('allow a workdir file', 0, 'Write', work / '.claude' / 'tests' / 'x.py')
        case('allow a relative workdir path', 0, 'Edit', 'a.py')
        case('allow the spill dir report', 0, 'Write', spill / 'lane.md')
        case('allow a path outside the main checkout', 0, 'Write', outside / 'a.txt')
        case('allow `<workdir>-x` outside the main checkout rule', 0, 'Write', outside / 'b.txt')
        rc, err = run(main_root, main_root, spill, 'Write', main_root / 'a.py')
        ck('allow a main-checkout job (workdir is the main root)', rc == 0, (rc, err))
        rc, err = run(work, main_root, '', 'Write', work / 'a.py')
        ck('allow with no spill dir', rc == 0, (rc, err))
        rc, err = run(work, main_root, spill, 'Read', main_root / 'a.py')
        ck('allow a Read of the main checkout', rc == 0, (rc, err))
        r = subprocess.run([sys.executable, str(GUARD), str(work), str(main_root), str(spill)], input='not json',
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        ck('deny an unparseable payload (floor guard fails closed)', r.returncode == 2, (r.returncode, r.stderr))
        rc, err = run(work, main_root, spill, 'Write', main_root / 'a.py', field='other')
        ck('allow a payload with no path field', rc == 0, (rc, err))
        r = subprocess.run([sys.executable, str(GUARD), str(work), str(main_root), str(spill)],
                           input=json.dumps({'tool_name': 'Bash', 'tool_input': 'echo x'}),
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        ck('deny a payload the guard crashes on', r.returncode == 2, (r.returncode, r.stderr[-300:]))

        M, W, S, O = main_root.as_posix(), work.as_posix(), spill.as_posix(), outside.as_posix()
        top = work / 'top'  # a work tree's top: git runs a rebase -x body here
        (top / '.git').mkdir(parents=True)
        (top / 'sub').mkdir()

        def bash(name, want, command, cwd=None):
            rc, err = run_bash(*a, command, cwd=cwd)
            ck(name, rc == want and (want == 0 or W in err.replace(chr(92), '/')), (rc, err, command))

        bash('deny a redirect into main', 2, 'echo x > %s/.claude/tests/a.py' % M)
        bash('deny an append into main', 2, 'echo x >> %s/a.py' % M)
        bash('deny a fd redirect into main', 2, 'cat a 1> %s/a.py' % M)
        bash('deny a quoted redirect target in main', 2, 'echo x > "%s/a b.py"' % M)
        bash('deny tee into main', 2, 'echo x | tee %s/a.py' % M)
        bash('deny tee -a into main', 2, 'echo x | tee -a %s/a.py' % M)
        bash('deny cp into main', 2, 'cp a.py %s/.claude/tests/a.py' % M)
        bash('deny cp -r flags into main dir', 2, 'cp -r a %s/b' % M)
        bash('deny mv into main', 2, 'mv a.py %s/a.py' % M)
        bash('deny install into main', 2, 'install -m644 a.py %s/a.py' % M)
        bash('deny cp -t main', 2, 'cp -t %s/d a.py' % M)
        bash('deny sed -i on a main file', 2, "sed -i 's/a/b/' %s/a.py" % M)
        bash('deny perl -pi on a main file', 2, "perl -pi -e 's/a/b/' %s/a.py" % M)
        bash('deny dd of= into main', 2, 'dd if=a.py of=%s/a.py' % M)
        bash('deny cp --target-directory= main', 2, 'cp --target-directory=%s/d a.py' % M)
        bash('deny node writeFileSync into main', 2, "node -e \"require('fs').writeFileSync('%s/a.py','x')\"" % M)
        bash('deny pwsh Set-Content into main from Bash', 2, "pwsh -NoProfile -Command \"Set-Content %s/a.py 'x'\"" % M)
        bash('allow dd of= in the workdir', 0, 'dd if=%s/a.py of=%s/a.py' % (M, W))
        bash('deny git -C main add', 2, 'git -C %s add a.py' % M)
        bash('deny git -C main checkout', 2, 'git -C %s checkout -- a.py' % M)
        bash('deny git -C main commit', 2, 'git -C %s commit -m x' % M)
        bash('deny git -C main after another global option', 2, 'git -C %s -c k=v commit -m x' % M)
        bash('deny git -c then -C main', 2, 'git -c k=v -C %s commit -m x' % M)
        bash('deny git -C main after --git-dir', 2, 'git -C %s --git-dir x commit -m x' % M)
        bash('deny git -C main after --no-pager', 2, 'git -C %s --no-pager commit -m x' % M)
        bash('allow git -C main -c then a read', 0, 'git -C %s -c k=v status' % M)
        bash('deny python -c writing a main path', 2, "python3 -c \"open('%s/a.py','w').write('x')\"" % M)
        bash('deny python Path write_text into main', 2,
             "python3 -c \"from pathlib import Path; Path('%s/a.py').write_text('x')\"" % M)
        bash('deny python shutil.copy into main', 2, "python3 -c \"import shutil; shutil.copy('a.py','%s/a.py')\"" % M)
        bash('deny python os.remove of a main file', 2, "python3 -c \"import os; os.remove('%s/a.py')\"" % M)
        bash('deny python open append keyword into main', 2, "python3 -c \"open('%s/a.py', mode='a')\"" % M)
        bash('deny a python heredoc writing a main path', 2,
             "python3 - <<'EOF'\nfrom pathlib import Path\nPath('%s/a.py').write_text('x')\nEOF" % M)
        bash('deny a write after cd into main', 2, 'cd %s && echo x > a.py' % M)
        bash('deny a relative redirect on a main cwd', 2, 'echo x > a.py', cwd=main_root)
        bash('deny a write in the second segment', 2, 'cd %s && echo y > a && cp a %s/b' % (W, M))
        bash('allow a read of main', 0, 'cat %s/a.py' % M)
        bash('allow grep of main into the workdir', 0, 'grep x %s/a.py > %s/o.txt' % (M, W))
        bash('allow a redirect in the workdir', 0, 'echo x > %s/a.py' % W)
        bash('allow a relative redirect on the workdir cwd', 0, 'echo x > a.py')
        bash('allow a redirect to the spill dir', 0, 'echo x > %s/lane.md' % S)
        bash('allow a redirect to a temp dir', 0, 'echo x > %s/a.txt' % O)
        bash('allow cp from main into the workdir', 0, 'cp %s/a.py %s/a.py' % (M, W))
        bash('allow cp -t workdir from main', 0, 'cp -t %s %s/a.py' % (W, M))
        bash('allow sed -i in the workdir', 0, "sed -i 's/a/b/' %s/a.py" % W)
        bash('allow git -C main status', 0, 'git -C %s status --short' % M)
        bash('allow git -C main log', 0, 'git -C %s log -1' % M)
        bash('allow git -C workdir add', 0, 'git -C %s add a.py' % W)
        bash('allow cd main then a read', 0, 'cd %s && git status && cat a.py' % M)
        bash('allow cd main then back to workdir write', 0, 'cd %s && cat a && cd %s && echo x > a' % (M, W))
        bash('allow /dev/null and fd dups', 0, 'cat %s/a.py > /dev/null 2>&1' % M)
        bash('allow an unresolvable variable target', 0, 'echo x > $TARGET/a.py')
        bash('allow a command-substitution target', 0, 'echo x > $(mktemp)')
        # A target is the word bash passes: a name the walk holds is read through its value in every form, as a git
        # call's -C is; one it does not hold keeps the posture above.
        for form in ('echo x > $D/a.py', 'echo x >> "$D/a.py"', 'echo x | tee $D/a.py', 'cp a $D/a.py', 'mv a ${D}/a.py',
                     'install a $D/a.py', 'cp -t $D a.py', 'sed -i s/a/b/ $D/a.py', 'touch $D/a.py',
                     'dd if=a of=$D/a.py', 'C=cp; $C a $D/a.py', "python3 -c \"open('$D/a.py', 'w')\"",
                     "python3 -c \"import os; os.remove('$D/a.py')\"", "S=$D/s.sh; echo 'cp a b' > $S; bash $S"):
            bash('deny a main write through a held name: %s' % form, 2, 'D=%s; %s' % (M, form))
        bash('allow a held name that names the workdir', 0, 'D=%s; echo x > $D/a.py; cp a $D/b.py' % W)
        bash('allow a quoted $ bash passes as text', 0, "D=%s; echo x > '$D/a.py'" % M)
        # F3/F4: a program that runs a body hands it the shell's exports, so an exported repository reaches its git call.
        for form in ("xargs sh -c 'git commit -m x' < /dev/null", "find . -exec sh -c 'git commit -m x' \\;",
                     'watch git commit -m x',
                     "python3 -c \"import subprocess; subprocess.run(['git', 'commit', '-m', 'x'], env=None)\"",
                     "python3 -c \"import os, subprocess; subprocess.run(['git', 'commit', '-m', 'x'], env=os.environ)\""):
            bash('deny a main git write under an exported repository: %s' % form, 2,
                 'export GIT_DIR=%s/.git; %s' % (M, form))
        bash('allow a launch whose own environment names no repository', 0,
             "export GIT_DIR=%s/.git; python3 -c \"import subprocess; subprocess.run(['git', 'status'], env={})\"" % M)
        # `git init` with no directory writes the directory git runs in, as `git init <dir>` writes <dir>.
        bash('deny git init in main by cd', 2, 'cd %s && git init -q' % M)
        bash('deny git -C main init', 2, 'git -C %s init' % M)
        bash('deny git init of main by operand', 2, 'git init -q %s' % M)
        bash('allow git init in the workdir', 0, 'cd %s && git init -q' % W)
        bash('allow git init of a directory the walk does not hold', 0, 'd=$(cat dir.txt); git init -q "$d"')
        bash('allow git init --bare of a held-substitution path', 0, 'T=$(mktemp -d) && git init -q --bare $T/r')
        # A cd the text does not resolve leaves the base unknown: a relative target may land in the main checkout, so
        # the floor keeps it out; an absolute target is still placed, and a resolvable cd still moves the base.
        bash('deny a relative write after a cd this guard cannot resolve', 2,
             'D=%s; cd "$D"; printf x > some/file' % M)
        bash('deny a relative write after a command-substitution cd', 2, 'cd "$(mktemp -d)"; printf x > a.py')
        # `d=$(mktemp -d)` makes a fresh directory under the temp directory, never a checkout, and past `&&` the cd runs
        # only where mktemp succeeded (sidecar replay call 3068).
        bash('allow git init after a cd into a mktemp directory', 0, 'd=$(mktemp -d) && cd "$d" && git init -q')
        bash('allow a relative write after a cd into a mktemp -t assignment', 0,
             'T=$(mktemp -d -t probe.XXXXXX) && cd "$T" && printf x > a.py')
        bash('deny a relative write after a cd into a redefined mktemp', 2,
             'mktemp() { echo %s; }; d=$(mktemp -d) && cd "$d" && printf x > a.py' % M)
        bash('deny a relative write after a cd into mktemp under a TMPDIR the text exports into main', 2,
             'export TMPDIR=%s && d=$(mktemp -d) && cd "$d" && printf x > a.py' % M)
        bash('deny a relative write after a cd into mktemp -p', 2, 'd=$(mktemp -d -p %s) && cd "$d" && printf x > a.py' % M)
        bash('deny a relative write after a cd a failed mktemp may skip', 2, 'd=$(mktemp -d); cd "$d"; printf x > a.py')
        bash('deny a relative delete after a cd this guard cannot resolve', 2,
             "cd \"$D\"; python3 -c \"import os; os.remove('a.py')\"")
        bash('deny a git -C write through a relative path after a cd this guard cannot resolve', 2,
             'cd "$D"; git -C sub commit -m x')
        bash('deny an absolute write into main after a cd this guard cannot resolve', 2,
             'cd "$D" && echo x > %s/a.py' % M)
        bash('allow an absolute write into the workdir after a cd this guard cannot resolve', 0,
             'cd "$D" && echo x > %s/a.py' % W)
        bash('allow a relative write after a resolvable cd into the workdir', 0,
             'cd %s && echo x > a.py' % W)
        bash('allow a relative write after cd ~ into the home directory', 0, 'cd ~ && echo x > a.py')
        bash('allow a relative write after pushd ~ into the home directory', 0, 'pushd ~ && echo x > a.py')
        # pushd/popd and the prefixes that reach the moving builtins set the base or leave it unknown; a redirect on
        # a moving command is written before the move; eval and source change the shell's directory; a git write
        # with no `-C` acts on the repository of the base it runs in.
        bash('deny pushd into main then a relative write', 2, 'pushd %s && printf x > some/file' % M)
        bash('deny a relative write after pushd into main', 2, 'pushd %s; printf x > a.py' % M)
        bash('deny a relative write after an unresolvable pushd', 2, 'pushd "$D"; printf x > some/file')
        bash('deny a relative write after popd', 2, 'popd; printf x > a.py')
        bash('deny a relative write after pushd into main then popd', 2, 'pushd %s; popd; printf x > a.py' % M)
        bash('allow pushd into the workdir then a relative write', 0, 'pushd %s && echo x > a.py' % W)
        bash('deny builtin cd into main then a relative write', 2, 'builtin cd %s && echo x > a.py' % M)
        bash('deny command -p cd into main then a relative write', 2, 'command -p cd %s && echo x > a.py' % M)
        bash('allow builtin cd into the workdir then a relative write', 0, 'builtin cd %s && echo x > a.py' % W)
        bash('deny eval cd into main then a relative write', 2, "eval 'cd %s'; echo x > a.py" % M)
        bash('deny a relative write after an unreadable eval', 2, 'eval "$C"; echo x > a.py')
        bash('deny a relative write after source', 2, 'source ./env.sh; echo x > a.py')
        bash('deny a redirect on a cd segment into main', 2, 'cd %s > %s/a.py' % (W, M))
        bash('allow a redirect on a cd segment in the workdir', 0, 'cd %s > %s/a.py' % (M, W))
        bash('deny a bare git write after cd into main', 2, 'cd %s && git commit -m x' % M)
        # fx-wtfix (replay F1): a compound's redirect opens at its entry, a substitution body runs in a child shell, and
        # a value read as code is data: none moves the shell, so a relative write after each lands where the shell
        # stands. Into the main checkout, by a cd or an absolute path, each still denies.
        for form in ('{ echo a; } > out.txt', '( echo a ) > out.txt', 'if true; then echo a; fi > out.txt',
                     'while false; do :; done > out.txt', 'x=$(python3 -c "print(1)"); echo a > out.txt',
                     'echo "$(( 2-s ))"; echo a > out.txt', 'echo $(( n + 1 )); echo a > out.txt'):
            bash('allow a relative workdir write after: %s' % form, 0, form)
            bash('deny a relative write after cd into main then: %s' % form, 2, 'cd %s && %s' % (M, form))
            bash('deny an absolute main write after: %s' % form, 2, form.replace('out.txt', '%s/out.txt' % M))
        bash('deny a relative write after an unresolved cd', 2, 'cd "$X"; echo a > out.txt')
        bash('deny a bare git add after cd into main', 2, 'cd %s && git add a.py' % M)
        bash('deny a bare git write after pushd into main', 2, 'pushd %s && git commit -m x' % M)
        bash('deny a bare git write after an unresolvable cd', 2, 'cd "$D"; git commit -m x')
        bash('allow a bare git write in the workdir', 0, 'git commit -m x')
        bash('allow a bare git write after cd into the workdir', 0, 'cd %s && git commit -m x' % W)
        bash('allow a bare git read after cd into main', 0, 'cd %s && git status' % M)
        # A wrapped git call, repository-selecting options and an alias with no `-C` reach the same base.
        bash('deny a wrapped git write after cd into main', 2, 'cd %s && env git commit -m x' % M)
        bash('deny a command-prefixed git write after cd into main', 2, 'cd %s && command git commit -m x' % M)
        bash('deny a time-prefixed git write after cd into main', 2, 'cd %s && time git commit -m x' % M)
        bash('deny a git --git-dir write in main', 2, 'git --git-dir=%s/.git commit -m x' % M)
        bash('deny a git --work-tree write in main', 2, 'git --work-tree=%s commit -m x' % M)
        bash('deny a git --git-dir write after cd into main', 2, 'cd %s && git --git-dir=.git commit -m x' % M)
        bash('allow a git --git-dir write in the workdir', 0, 'git --git-dir=%s/.git commit -m x' % W)
        bash('allow a wrapped git write in the workdir', 0, 'env git commit -m x')
        bash('allow a command-prefixed git write in the workdir', 0, 'command git commit -m x')
        # A wrapper directory option moves the wrapped command only; a branch that does not run is no move.
        bash('deny an env -C git write into main', 2, 'env -C %s git commit -m x' % M)
        bash('deny a sudo -D git write into main', 2, 'sudo -D %s git commit -m x' % M)
        bash('allow an env -C git write in the home directory', 0, 'env -C ~ git commit -m x')
        bash('deny an env -C shell write into main', 2, "env -C %s sh -c 'echo x > a.py'" % M)
        bash('allow an env -C shell write in the workdir', 0, "env -C %s sh -c 'echo x > a.py'" % W)
        bash('deny a sudo --chdir shell write into main', 2, 'sudo --chdir %s sh -c "echo x > a.py"' % M)
        bash('deny an env -C tee write into main', 2, 'env -C %s tee a.py' % M)
        bash('deny a builtin eval write into main', 2, "builtin eval 'echo x > %s/a.py'" % M)
        bash('allow a builtin eval write in the workdir', 0, "builtin eval 'echo x > %s/a.py'" % W)
        bash('allow a write after a branch that does not run', 0, 'if false; then cd %s; fi; echo x > a.py' % M)
        bash('deny a write after a conditional cd that may fail', 2,
             'cd %s; test -d /x && cd /x; echo x > a.py' % M)
        bash('deny a bare git write after a conditional cd that may fail', 2,
             'cd %s; test -d /x && cd /x; git commit -m x' % M)
        # One reader of every git call (`_git_commit.git_invocations`): the repository comes from the environment the
        # call runs with (a prefix assignment, an export, a wrapper's `NAME=value` word), the wrappers that only move
        # the process run the call where the shell is, and a delete inside shell code is read like its writes.
        bash('deny a prefix GIT_DIR git write into main', 2, 'GIT_DIR=%s/.git git commit -m x' % M)
        bash('deny a prefix GIT_WORK_TREE git write into main', 2, 'GIT_WORK_TREE=%s git add a.py' % M)
        bash('deny an exported GIT_DIR git write into main', 2, 'export GIT_DIR=%s/.git; git commit -m x' % M)
        bash('deny an exported GIT_WORK_TREE git write into main', 2, 'export GIT_WORK_TREE=%s; git add a.py' % M)
        bash('deny an env-assigned GIT_DIR git write into main', 2, 'env GIT_DIR=%s/.git git commit -m x' % M)
        bash('allow a prefix GIT_DIR git write in the workdir', 0, 'GIT_DIR=%s/.git git commit -m x' % W)
        bash('allow an exported GIT_WORK_TREE git write in the workdir', 0, 'export GIT_WORK_TREE=%s; git add a.py' % W)
        bash('allow a GIT_DIR the shell does not hold', 0, 'export GIT_DIR="$X"; git commit -m x')
        bash('deny a timeout-wrapped git write after cd into main', 2, 'cd %s && timeout 5 git commit -m x' % M)
        bash('deny a nohup-wrapped git write after cd into main', 2, 'cd %s && nohup git commit -m x' % M)
        bash('deny an exec-wrapped git write after cd into main', 2, 'cd %s && exec git commit -m x' % M)
        bash('deny a nice-wrapped git write after cd into main', 2, 'cd %s && nice -n 5 git add a.py' % M)
        bash('allow a timeout-wrapped git write in the workdir', 0, 'timeout 5 git commit -m x')
        bash('deny an xargs git write after cd into main', 2, 'cd %s && echo a.py | xargs -i git add {}' % M)
        bash('allow an xargs git write in the workdir', 0, 'echo a.py | xargs -i git add {}')
        bash('deny an env -C git -C write through the wrapper directory', 2, 'env -C %s git -C . commit -m x' % M)
        bash('deny a sudo --chdir= git write into main', 2, 'sudo --chdir=%s git commit -m x' % M)
        bash('allow an env -C git write in the workdir', 0, 'env -C %s git commit -m x' % W)
        bash('allow an env -C git read in main', 0, 'env -C %s git status' % M)
        bash('allow a git call whose -C operand is a variable', 0, 'git -C "$D" commit -m x')
        bash('allow a wrapped git call whose directory option is a variable', 0, 'env -C "$D" git commit -m x')
        bash('deny a git write in a body that moves into main', 2, "bash -c 'cd %s && git commit -m x'" % M)
        bash('deny a git write in a substitution that moves into main', 2, "echo $(cd %s && git commit -m x)" % M)
        bash('deny a git write in an eval body that moves into main', 2, "eval 'cd %s && git commit -m x'" % M)
        bash('deny a delete inside an eval body', 2, "eval 'python3 -c \"import os; os.remove(\\\"%s/a.py\\\")\"'" % M)
        bash('deny a delete inside a builtin eval body', 2,
             "builtin eval 'python3 -c \"import os; os.remove(\\\"%s/a.py\\\")\"'" % M)
        bash('deny a delete inside a bash -c body', 2,
             "bash -c 'python3 -c \"import os; os.remove(\\\"%s/a.py\\\")\"'" % M)
        bash('deny a relative delete inside an eval body after cd into main', 2,
             "cd %s; eval 'python3 -c \"import os; os.remove(\\\"a.py\\\")\"'" % M)
        bash('deny a relative delete inside an eval body that moves into main', 2,
             "eval 'cd %s; python3 -c \"import os; os.remove(\\\"a.py\\\")\"'" % M)
        bash('allow a delete inside an eval body in the workdir', 0,
             "eval 'python3 -c \"import os; os.remove(\\\"%s/a.py\\\")\"'" % W)
        # The shell code a git call runs (`_git_options.code`) is read as a `bash -c` body is: the parent's probe table,
        # then the rest of the class, each against its workdir twin.
        for form, body in (('bisect run', "git bisect run sh -c '%s'"), ('submodule foreach', "git submodule foreach '%s'"),
                           ('rebase -x', "git rebase -x '%s' HEAD~1"), ('rebase --exec', "git rebase --exec '%s' HEAD~1"),
                           ('a -c alias', "git -c alias.z='!%s' z"), ('difftool -x', "git difftool -y -x '%s' HEAD~1"),
                           ('filter-branch', "git filter-branch --tree-filter '%s' HEAD"),
                           ('a -c pager under grep -O', "git -c core.pager='%s' grep -O x"),
                           ('a -c editor', "git -c core.editor='%s' commit"), ('an editor prefix', "GIT_EDITOR='%s' git commit"),
                           ('an exported ssh command', "export GIT_SSH_COMMAND='%s'; git fetch"),
                           ('an upload-pack', "git fetch --upload-pack '%s; git-upload-pack' o"),
                           ('a -c filter', "git -c filter.x.smudge='%s' checkout ."),
                           ('a config alias', "git config alias.z '!%s'"),
                           ('a credential helper', "git -c credential.helper='!%s' fetch"),
                           ('an environment editor pair', "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.editor "
                                                          "GIT_CONFIG_VALUE_0='%s' git commit"),
                           ('a --config-env editor a prefix sets', "E='%s' git --config-env=core.editor=E commit"),
                           ('a --config-env editor the shell exports', "export E='%s'; git --config-env=core.editor=E commit"),
                           ('a hook in a --config-env hooksPath', "mkdir h; echo '%s' > h/pre-commit; "
                                                                  "H=h git --config-env=core.hooksPath=H commit"),
                           ('a hook the command writes', "echo '%s' > .git/hooks/pre-commit; git commit -m x"),
                           ('a hook in a -c hooksPath', "mkdir h; echo '%s' > h/pre-commit; git -c core.hooksPath=h commit"),
                           ('a hook in a configured hooksPath', "git config core.hooksPath h; echo '%s' > h/post-commit; "
                                                                "git commit -m x"),
                           ('a template hook a clone copies', "mkdir -p t/hooks; echo '%s' > t/hooks/post-checkout; "
                                                              "git clone --template=t u d"),
                           ('a script the command writes', "echo '%s' > s.sh; bash -c 'bash s.sh'"),
                           # one production of the code a command holds (`_shell_code`): each form every reader reads
                           ('a substitution', "echo $(%s)"), ('a trap action', "trap '%s' EXIT"),
                           ('xargs sh -c', "echo a | xargs sh -c '%s'"), ('find -exec sh -c', "find . -exec sh -c '%s' \\;"),
                           ('a bash -c body under an exported editor', "export GIT_EDITOR='%s'; bash -c 'git commit'"),
                           ('a Python launch', "python3 -c \"import os; os.system('%s')\""),
                           ('a global config file the command writes', "printf '[core]\\n\\teditor = %s\\n' > c; "
                                                                      "GIT_CONFIG_GLOBAL=c git commit"),
                           ('the repository config the command appends to', "printf '[core]\\n\\teditor = %s\\n' >> "
                                                                           ".git/config; git commit"),
                           ('a config file an include names', "printf '[core]\\n\\teditor = %s\\n' > c; "
                                                              "git -c include.path=\"$PWD/c\" commit")):
            bash('deny a main write in the code %s runs' % form, 2, body % ('echo x > %s/f' % M))
            bash('allow a workdir write in the code %s runs' % form, 0, body % ('echo x > %s/f' % W))
        # A git call in code the command holds is read by the one git reader wherever that code runs (the parent's
        # probe table), each against its workdir twin, from a work tree's top as a linked worktree's cwd is.
        for form, body in (('a script the command writes', "echo '%s' > s.sh; bash s.sh"),
                           ('a file the command sources', "echo '%s' > s.sh; . ./s.sh"),
                           ('a hook the command writes', "echo '%s' > .git/hooks/pre-commit; git commit -m x"),
                           ('a written script a rebase -x body runs', "echo '%s' > s.sh; git rebase -x 'bash s.sh' HEAD~1"),
                           ('stdin a shell reads', "bash <<< '%s'"), ('a pipe into a shell', "echo '%s' | bash"),
                           ('a Python launch', "python3 -c \"import os; os.system('%s')\""),
                           ('a global config editor', "printf '[core]\\n\\teditor = %s\\n' > c; GIT_CONFIG_GLOBAL=c git commit")):
            bash('deny a main git write in the code %s holds' % form, 2, body % ('git -C %s reset --hard' % M), cwd=top)
            bash('allow a workdir git write in the code %s holds' % form, 0, body % ('git -C %s reset --hard' % W),
                 cwd=top)
        # An `ext::` URL runs its command with no shell between (git-remote-ext(1)): `% ` is a space; git refuses `%20`.
        for form, url in (('fetch', "git fetch 'ext::sh -c %s' main"), ('clone', "git clone 'ext::sh -c %s' d"),
                          ('push', "git push 'ext::sh -c %s' HEAD"), ('a remote add', "git remote add o 'ext::sh -c %s'"),
                          ('a -c remote url', "git -c remote.o.url='ext::sh -c %s' fetch o")):
            bash('deny a main write in the command an ext URL of %s runs' % form, 2, url % ('cp% a% ' + M + '/f'))
            bash('allow a workdir write in the command an ext URL of %s runs' % form, 0, url % ('cp% a% ' + W + '/f'))
        bash('allow an ext URL git refuses, which runs nothing', 0, "git fetch 'ext::sh -c cp%%20a%%20%s/f' main" % M)
        bash('allow a relative write where a clone runs its ext command', 0,
             "git clone 'ext::sh -c echo% x% >% f' d", cwd=top / 'sub')
        bash('allow a relative hook write at the top git runs the hook at', 0,
             "echo 'echo x > f' > ../.git/hooks/pre-commit; git commit -m x", cwd=top / 'sub')
        bash('deny a main write in a script the command writes and a rebase -x body runs at the top', 2,
             "echo 'echo x > %s/f' > s.sh; git rebase -x 'bash s.sh' HEAD~1" % M, cwd=top)
        bash('allow a workdir write in a script the command writes and a rebase -x body runs at the top', 0,
             "echo 'echo x > f' > s.sh; git rebase -x 'bash s.sh' HEAD~1", cwd=top)
        bash('allow a hook file the command writes after its git call', 0,
             "git commit -m x; echo 'echo x > %s/f' > h/pre-commit" % M)
        bash('deny a git write in the code rebase -x runs', 2, "git rebase -x 'git -C %s reset --hard' HEAD~1" % M)
        bash('allow a git write in the workdir in the code rebase -x runs', 0, "git rebase -x 'git commit -m x' HEAD~1",
             cwd=top)
        bash('allow a body the text does not hold, as a bash -c body is', 0, 'git rebase -x "$C" HEAD~1')
        bash('allow a relative body write at the top git runs it at', 0, "git rebase -x 'echo x > f' HEAD~1", cwd=top)
        # F2: a literal `-C` places the call, and git runs the body at that repository's top
        bash('allow a relative body write at the top a literal -C names', 0,
             "git -C %s rebase -x 'echo x > f' HEAD~1" % top.as_posix())
        # F5: a global option with no value (git refuses the call) after a file write reads, never crashes
        bash('allow a git call whose --git-dir has no value after a write', 0, 'echo hi > f; git --git-dir')
        # A Python launch's `cwd=` is a launcher's directory option: a literal one places the call, one the walk does
        # not hold names no target, as an unread `env -C "$X"` does.
        bash('deny a main git write a Python launch places by a literal cwd', 2,
             'python3 -c "import subprocess; subprocess.run([\'git\', \'add\', \'f\'], cwd=\'%s\')"' % M)
        bash('allow a git write a Python launch runs from a directory the walk does not hold', 0,
             'python3 -c "import subprocess, tempfile; d = tempfile.mkdtemp(); '
             'subprocess.run([\'git\', \'add\', \'f\'], cwd=d)"', cwd=main_root)
        bash('deny a relative body write from below the top git runs it at', 2,
             "git rebase -x 'echo x > f' HEAD~1", cwd=top / 'sub')
        # A submodule and filter-branch's default scratch tree lie inside the call's work tree, so a body git runs
        # there is placed as one at the top; a transport's body and a filter-branch `-d` tree are elsewhere.
        bash('allow a relative body write in each submodule of the workdir', 0, "git submodule foreach 'echo x > f'",
             cwd=top)
        bash('deny a relative body write in each submodule of main', 2, "git submodule foreach 'echo x > f'", cwd=M)
        bash('allow a relative filter-branch body write in the workdir', 0,
             "git filter-branch --tree-filter 'echo x > f' HEAD", cwd=top)
        bash('deny a relative filter-branch body write in a -d tree', 2,
             "git filter-branch -d /t --tree-filter 'echo x > f' HEAD", cwd=top)
        # A git call in such a body works in the call's own repository: under a `-C` the text does not fix, it is as
        # unplaced as the call itself, which names no target; a transport's body runs in another repository.
        bash('allow a git write in each submodule under an unread -C, as the call itself is',
             0, "git -C $d submodule foreach 'git reset --hard'")
        bash('allow a git write in a rebase -x body under an unread -C', 0, "git -C $d rebase -x 'git commit -m x' HEAD")
        bash('deny a git write in a transport body under an unread -C', 2,
             "git -C $d fetch --upload-pack 'git reset --hard; git-upload-pack' o")
        bash('deny a git write in each submodule after an unread cd in the body', 2,
             "git -C $d submodule foreach 'cd $(x); git reset --hard'")
        bash('allow data that looks like code', 0, "git commit -m 'echo x > %s/f'" % M)
        # Amendment 1. F1: a variable set after `env -i` reaches a launched body (it crashed the guard into its fault deny).
        bash('allow an env -i NAME=value launcher body in the workdir', 0,
             "env -i GIT_DIR=%s/.git bash -c 'git status'" % W)
        # F2: a wrapper option's value is no environment edit, so the conditional export still reaches the call.
        for wrapped in ('xargs -I GIT_DIR=y git', 'sudo -u GIT_DIR=y git', 'timeout -s GIT_DIR=y 5 git'):
            bash('deny a conditional export past %s' % wrapped.split()[0], 2,
                 'if c; then export GIT_DIR=%s/.git; fi; %s commit -m x' % (M, wrapped))
        # F5: an environment edit behind sudo or xargs reaches the call.
        bash('deny an env edit behind sudo', 2, 'sudo env GIT_DIR=%s/.git git commit -m x' % M)
        bash('deny an env edit behind xargs', 2, 'xargs -i env GIT_DIR=%s/.git git commit -m x' % M)
        bash('deny a sudo VAR=value edit', 2, 'sudo GIT_DIR=%s/.git git commit -m x' % M)
        bash('allow an env edit behind sudo into the workdir', 0, 'sudo env GIT_DIR=%s/.git git commit -m x' % W)
        # F3, F4: a flag git reads as a flag swallows no value word.
        bash('deny format-patch -N then -o into main', 2, 'git format-patch -N -o %s/out HEAD~1' % M)
        bash('deny format-patch -k then -o into main', 2, 'git format-patch -k -o %s/out HEAD~1' % M)
        bash('deny pack-objects --write-bitmap-index into main', 2,
             'git -C %s pack-objects --write-bitmap-index pk' % M)
        bash('deny pack-objects --path-walk into main', 2, 'git -C %s pack-objects --path-walk pk' % M)
        # A write is a form that changes a `GUARDED` place (the work tree, the index, the refs) or names a file
        # (`_git_options.form`): a list or dry-run form reads. A core command that is no builtin is no alias.
        bash('allow a branch listing in main', 0, 'git -C %s branch -a --contains abc123' % M)
        bash('allow a branch listing after cd into main', 0, 'cd %s && git branch --show-current' % M)
        bash('allow a tag listing in main', 0, 'git -C %s tag -l' % M)
        bash('allow a stash listing in main', 0, 'git -C %s stash list' % M)
        bash('allow a dry-run add in main', 0, 'git -C %s add -n a.py' % M)
        bash('deny a branch creation in main', 2, 'git -C %s branch topic' % M)
        bash('deny a tag creation in main', 2, 'git -C %s tag v1' % M)
        bash('deny a stash push in main', 2, 'git -C %s stash' % M)
        bash('allow a core command that is no builtin from an unresolvable cd', 0, 'cd "$D"; git submodule status')
        bash('deny a git write through an absolute -C after a cd this guard cannot resolve', 2,
             'cd "$D"; git -C %s add a.py' % M)
        bash('allow a git write through an absolute -C into the workdir after a cd this guard cannot resolve', 0,
             'cd "$D"; git -C %s add a.py' % W)
        if os.name == 'nt':  # Git Bash spells `C:/x` as `/c/x`
            msys = lambda path: '/' + path[0].lower() + path[2:]  # noqa: E731
            bash('deny a git write through an MSYS absolute -C after a cd this guard cannot resolve', 2,
                 'cd "$D"; git -C %s add a.py' % msys(M))
            bash('allow a git write through an MSYS absolute -C into the workdir after a cd this guard cannot resolve', 0,
                 'cd "$D"; git -C %s add a.py' % msys(W))
        # What a subcommand writes has one owner (`_git_options.WRITES`); this guard keeps the work tree, the index and
        # the refs of the checkout. A subcommand that writes none of them (fetch, push, config, gc) may run in main, and
        # one the owner does not list writes everything.
        for sub in ('read-tree HEAD', 'sparse-checkout set x', 'submodule update', 'bisect start', 'update-ref refs/heads/x HEAD',
                    'symbolic-ref HEAD refs/heads/x', 'stage a.py', 'notes add -m x', 'reflog expire --all'):
            bash('deny `git %s` in main' % sub, 2, 'git -C %s %s' % (M, sub))
            bash('allow `git %s` in the workdir' % sub, 0, 'git -C %s %s' % (W, sub))
        for sub in ('fetch', 'push origin x', 'config user.name x', 'gc', 'write-tree', 'worktree add %s/../elsewhere' % O,
                    'submodule status', 'reflog', 'reflog -8', 'reflog main -5', 'reflog --all'):
            bash('allow `git %s` in main' % sub, 0, 'git -C %s %s' % (M, sub))
        for sub in ('merge-tree HEAD x y', 'commit-graph write', 'maintenance run', 'unpack-objects',
                    'bundle verify b.bundle', 'bundle list-heads b.bundle', 'bundle unbundle b.bundle',
                    'log --output=%s/o.txt' % W, 'archive -o %s/a.tar HEAD' % W, 'archive HEAD', 'format-patch --stdout HEAD~1',
                    'format-patch -o %s/p HEAD~1' % W, 'bundle create %s/b.bundle HEAD' % W, 'pack-objects %s/pk' % O,
                    'init %s/sub' % O, 'diff --output=%s/d.txt' % O):
            bash('allow `git %s` in main' % sub, 0, 'git -C %s %s' % (M, sub))
        # A file a git call writes lands at the path its words name, or in the directory git runs in: the owner of what a
        # subcommand writes says which words name it (`_git_options.form`), and this guard places each.
        for sub in ('clone x y', 'clone x %s/y' % M, 'bundle create b.bundle HEAD', 'bundle create %s/b.bundle HEAD' % M,
                    'log --output=%s/o.txt' % M, 'log --output=o.txt', 'diff --stat --output %s/d.txt' % M,
                    'archive -o %s/a.tar HEAD' % M, 'archive --output=a.tar HEAD', 'format-patch -o %s/p HEAD~1' % M,
                    'format-patch --output-directory=p HEAD~1', 'format-patch HEAD~1', 'init %s/sub' % M, 'init sub',
                    'pack-objects p', 'pack-objects %s/pk' % M, 'worktree add %s/wt' % M):
            bash('deny `git %s` in main' % sub, 2, 'git -C %s %s' % (M, sub))
        for sub in ('clone x', 'bundle create b.bundle HEAD', 'format-patch HEAD~1', 'log --output=o.txt', 'init sub'):
            bash('allow `git %s` run in the workdir' % sub, 0, 'git -C %s %s' % (W, sub))
            bash('allow `git %s` run where the workdir is the shell\'s directory' % sub, 0, 'cd %s && git %s' % (W, sub))
        for sub in ('clone x %s/y' % M, 'bundle create %s/b.bundle HEAD' % M, 'log --output=%s/o.txt' % M):
            bash('deny `git %s` run from the workdir' % sub, 2, 'git -C %s %s' % (W, sub))
        bash('allow a clone into the workdir from the main checkout', 0, 'git clone %s %s/y' % (M, W))
        bash('allow a clone from main to a path outside', 0, 'git clone %s %s/y' % (M, O))
        bash('deny a clone into main by a relative destination from a directory the text does not fix', 2,
             'cd "$D"; git clone x y')
        bash('allow a clone to an unread destination', 0, 'git -C %s clone x "$D"' % M)
        bash('allow a git call whose output path is a variable', 0, 'git -C %s log --output="$F"' % M)
        # What a git call writes in its work tree, index and refs is read from the same form: the guard denies each.
        bash('deny a submodule add in main', 2, 'git -C %s submodule add x y' % M)
        # A repository-selecting name the text assigns more than once is read as the last assignment on each path.
        bash('deny a GIT_DIR exported to main in one branch and the workdir in the other', 2,
             'if c; then export GIT_DIR=%s/.git; else export GIT_DIR=%s/.git; fi; git commit -m x' % (M, W))
        bash('deny a GIT_DIR exported to the workdir in one branch and main in the other', 2,
             'if c; then export GIT_DIR=%s/.git; else export GIT_DIR=%s/.git; fi; git commit -m x' % (W, M))
        bash('allow a GIT_DIR exported to the workdir in both branches', 0,
             'if c; then export GIT_DIR=%s/.git; else export GIT_DIR=%s/.git; fi; git commit -m x' % (W, W))
        bash('deny a GIT_DIR exported to the workdir and then to main', 2,
             'export GIT_DIR=%s/.git; export GIT_DIR=%s/.git; git commit -m x' % (W, M))
        bash('allow a GIT_DIR exported to main and then to the workdir', 0,
             'export GIT_DIR=%s/.git; export GIT_DIR=%s/.git; git commit -m x' % (M, W))
        bash('deny a GIT_WORK_TREE exported to main in one branch of a case', 2,
             'case $x in a) export GIT_WORK_TREE=%s;; *) export GIT_WORK_TREE=%s;; esac; git add a.py' % (M, W))
        bash('allow a branch that exports a variable and one that exports the workdir', 0,
             'if c; then export GIT_DIR="$X"; else export GIT_DIR=%s/.git; fi; git commit -m x' % W)
        # An unread word that is the value of a git option, or a git option written with an unread value, leaves the
        # shell where it was.
        bash('allow a write after a substitution that reads with --git-dir and an unread value', 0,
             'cd %s; x=$(git --git-dir="$X" log); echo z > f' % W)
        bash('allow a write after a loop that reads with an unread value of --contains', 0,
             'cd %s; for b in a b; do x=$(git branch --contains "$b"); done; echo z > f' % W)
        # A body that may edit a branch or run a program runs in a child shell: it never moves this one (fx-wtfix).
        bash('allow a write after a substitution that may be a branch edit through an unquoted word', 0,
             'cd %s; for b in a b; do x=$(git branch --contains $b); done; echo z > f' % W)
        bash('allow a write after a substitution whose unread branch word may be an option', 0,
             'cd %s; x=$(git branch "$b"); echo z > f' % W)
        bash('deny a main write after a substitution whose unread branch word may be an option', 2,
             'cd %s; x=$(git branch "$b"); echo z > f' % M)
        # A path a git call removes is a delete, which this guard leaves to the delete floor; a path it creates is a write.
        bash('allow a worktree removed from the main checkout', 0,
             'git -C %s worktree remove %s/.claude/worktrees/x' % (M, M))
        bash('allow a worktree removed from the main checkout by a relative path', 0,
             'cd %s && git worktree remove .claude/worktrees/x' % M)
        bash('deny a worktree moved to a path in the main checkout', 2,
             'git -C %s worktree move %s/a %s/.claude/worktrees/b' % (W, O, M))
        bash('deny a worktree added at a path in the main checkout by a held variable', 2,
             'P=%s; git -C $P worktree add -q -b b $P/.claude/worktrees/x main' % M)
        # The index file git writes is the one `GIT_INDEX_FILE` names, a place like `GIT_DIR` (F1).
        bash('deny an index file in main named by a prefix assignment', 2,
             'GIT_INDEX_FILE=%s/.git/index git add a.py' % M)
        bash('deny an index file in main named by an export', 2,
             'export GIT_INDEX_FILE=%s/.git/index; git add a.py' % M)
        bash('deny an index file in main for a call run from the workdir with -C', 2,
             'GIT_INDEX_FILE=%s/.git/tmp-index git -C %s read-tree HEAD' % (M, W))
        bash('allow an index file in the workdir', 0, 'GIT_INDEX_FILE=%s/idx git add a.py' % W)
        bash('allow an index file outside both checkouts', 0, 'GIT_INDEX_FILE=%s/idx git add a.py' % O)
        bash('allow a list form that writes no index with an index file in main', 0,
             'GIT_INDEX_FILE=%s/.git/index git ls-files' % M)
        # A subcommand the reader cannot read writes every guarded place, wherever it runs (F3).
        bash('deny an unread subcommand run in main with -C', 2, 'git -C %s $X' % M)
        bash('deny an unread subcommand run in main after a cd', 2, 'cd %s && git $X' % M)
        bash('allow an unread subcommand run in the workdir', 0, 'git -C %s $X' % W)
        bash('allow an unread subcommand run where the workdir is the shell\'s directory', 0, 'git $X')
        # A bare `export NAME` changes no value, so the value the shell holds stays the one git reads (F12).
        bash('deny a GIT_DIR assigned to main and then exported by name', 2,
             'GIT_DIR=%s/.git; export GIT_DIR; git commit -m x' % M)
        bash('deny a GIT_DIR exported to main on one path and then exported by name', 2,
             'if c; then export GIT_DIR=%s/.git; fi; export GIT_DIR; git commit -m x' % M)
        bash('allow a GIT_DIR assigned to the workdir and then exported by name', 0,
             'GIT_DIR=%s/.git; export GIT_DIR; git commit -m x' % W)
        bash('allow a GIT_DIR exported to the workdir on one path and then exported by name', 0,
             'if c; then export GIT_DIR=%s/.git; fi; export GIT_DIR; git commit -m x' % W)
        for sub in ('merge-file a b c', 'checkout-index -a', 'filter-branch -f', 'refs migrate', 'hook run x'):
            bash('deny `git %s` in main' % sub, 2, 'git -C %s %s' % (M, sub))
        bash('deny a worktree add into the main checkout', 2, 'git -C %s worktree add %s/sub' % (M, M))
        # An option whose value the shell does not hold: the subcommand is the word after it.
        bash('deny a write after --git-dir with an unread value from an unfixed directory', 2,
             'cd "$D"; git --git-dir="$X" commit -m x')
        bash('allow a read after --git-dir with an unread value from an unfixed directory', 0,
             'cd "$D"; git --git-dir="$X" log -1')
        # A GIT_DIR the text spells only in literals is those literals; one the text spells as a variable stays allowed.
        bash('deny a conditional literal GIT_DIR export naming main', 2,
             'if c; then export GIT_DIR=%s/.git; fi; git commit -m x' % M)
        bash('deny a conditional GIT_WORK_TREE export naming main', 2,
             'if c; then export GIT_WORK_TREE=%s; fi; git add a.py' % M)
        bash('allow a conditional literal GIT_DIR export naming the workdir', 0,
             'if c; then export GIT_DIR=%s/.git; fi; git commit -m x' % W)
        bash('allow a conditional GIT_DIR export of a variable', 0, 'if c; then export GIT_DIR="$X"; fi; git commit -m x')
        # The environment a git call runs with is each exported name's value on every path to it, whichever builtin or
        # option set the value or the export attribute.
        for spelling in ('declare -x GIT_DIR=%s/.git', 'typeset -x GIT_DIR=%s/.git', 'declare -gx GIT_DIR=%s/.git',
                         'declare GIT_DIR=%s/.git; export GIT_DIR', 'readonly GIT_DIR=%s/.git; export GIT_DIR',
                         'set -a; GIT_DIR=%s/.git', 'set -o allexport; GIT_DIR=%s/.git',
                         'set -a; GIT_DIR=%s/.git; set +a', 'set -a; declare GIT_DIR=%s/.git',
                         'if c; then GIT_DIR=%s/.git; fi; export GIT_DIR', "eval 'declare -x GIT_DIR=%s/.git'",
                         'X=%s/.git; declare -x GIT_DIR=$X', 'export A=1 GIT_DIR=%s/.git'):
            bash('deny a GIT_DIR exported to main by `%s`' % spelling, 2, (spelling + '; git commit -m x') % M)
            bash('deny a git child of a shell that exported GIT_DIR to main by `%s`' % spelling, 2,
                 (spelling + "; bash -c 'git commit -m x'") % M)
        bash('deny a GIT_WORK_TREE exported to main by declare -x', 2, 'declare -x GIT_WORK_TREE=%s; git add a.py' % M)
        bash('deny an index file in main exported by declare -x', 2,
             'declare -x GIT_INDEX_FILE=%s/.git/index; git add a.py' % M)
        bash('deny an index file in main exported by allexport', 2, 'set -a; GIT_INDEX_FILE=%s/.git/index; git add a.py' % M)
        bash('deny a GIT_DIR left unexported on one path from a directory in main', 2,
             'cd %s; if c; then export GIT_DIR="$X"; fi; git commit -m x' % M)
        bash('allow a GIT_DIR assigned after allexport is off', 0, 'set -a; set +a; GIT_DIR=%s/.git; git commit -m x' % M)
        bash('allow a GIT_DIR whose export attribute declare +x removed', 0,
             'declare -x GIT_DIR=%s/.git; declare +x GIT_DIR; git commit -m x' % M)
        bash('allow a GIT_DIR env -u removes for the git call', 0,
             'export GIT_DIR=%s/.git; env -u GIT_DIR git commit -m x' % M)
        bash('allow a GIT_DIR env -i clears for the git call', 0, 'export GIT_DIR=%s/.git; env -i git commit -m x' % M)
        bash('allow a GIT_DIR read from input (a value the text does not hold)', 0,
             'read GIT_DIR < f; export GIT_DIR; git commit -m x')
        bash('deny a git child of a shell that assigned GIT_DIR to main on one path and exported it', 2,
             "if c; then GIT_DIR=%s/.git; fi; export GIT_DIR; env A=1 bash -c 'git commit -m x'" % M)
        bash('deny a GIT_DIR a bash -a body assigns to main', 2, "bash -a -c 'GIT_DIR=%s/.git; git commit -m x'" % M)
        bash('deny a GIT_DIR a bash -o allexport body assigns to main', 2,
             "bash -o allexport -c 'GIT_DIR=%s/.git; git commit -m x'" % M)
        bash('deny a GIT_DIR a substitution body assigns to main under allexport', 2,
             'set -a; x=$(GIT_DIR=%s/.git; git commit -m x)' % M)
        bash('deny a GIT_DIR prefix after the time keyword', 2, 'time GIT_DIR=%s/.git git commit -m x' % M)
        bash('allow a GIT_DIR an env -u behind command removes', 0,
             'export GIT_DIR=%s/.git; command env -u GIT_DIR git commit -m x' % M)
        bash('allow a GIT_DIR an env -u of an unread name may remove (own words a variable)', 0,
             'export GIT_DIR=%s/.git; env -u "$N" git commit -m x' % M)
        bash('deny a git child after a sourced file', 2, "source f; bash -c 'git commit -m x'")
        bash('deny a GIT_DIR a for loop binds to main among its listed words', 2,
             'for GIT_DIR in %s/.git %s/.git; do export GIT_DIR; git commit -m x; done' % (W, M))
        # A relative value is a path from the directory the call runs in, on every path to it (amendment F1).
        bash('deny a relative GIT_INDEX_FILE prefix that names the index of main', 2,
             'GIT_INDEX_FILE=../../../.git/index git add a.py')
        bash('deny a relative GIT_WORK_TREE exported on one path that names main', 2,
             'if c; then export GIT_WORK_TREE=../../..; fi; git add a.py')
        bash('deny a relative GIT_DIR exported on one path that names main', 2,
             'if c; then export GIT_DIR=../../../.git; fi; git commit -m x')
        bash('deny a relative GIT_DIR export read from the directory the call moves to', 2,
             'export GIT_DIR=../.git; cd %s/.claude && git commit -m x' % M)
        bash('allow a relative GIT_INDEX_FILE inside the workdir', 0, 'GIT_INDEX_FILE=tmp.index git add a.py')
        bash('allow a relative GIT_DIR exported on one path inside the workdir', 0,
             'if c; then export GIT_DIR=.git; fi; git commit -m x')
        # Code the walk cannot read may export any repository: the git call after it fails closed.
        for unread in ('source f', '. f', 'f() { export GIT_DIR=%s/.git; }; f' % M, "trap 'x' DEBUG", 'eval "$X"',
                       'declare -n R=GIT_DIR; R=%s/.git; export GIT_DIR' % M, 'export $N=%s/.git' % M):
            bash('deny a git write after `%s`, which the walk cannot read' % unread, 2, unread + '; git commit -m x')

        # Amendment 1 F3: an unknown target's deny names the one next step that serves the guard for its condition. A
        # git call after unread code stays denied with a literal `-C`, so its step is a command with no such code first.
        def step(name, command, wanted, unwanted):
            rc, err = run_bash(*a, command)
            ck(name, rc == 2 and wanted in err and unwanted not in err, (rc, err, command))
        step('a relative write after an unfixed move names an absolute path', 'cd "$D"; echo x > f',
             'absolute path', 'git -C')
        step('a git call from an unfixed directory names git -C', 'cd "$D"; git commit -m x', 'git -C', 'own command')
        step('a git call after unread code names neither', 'source f; git -C %s commit -m x' % W, 'own command', 'git -C')
        step('a git call after unread code from an unfixed directory names its own command', 'source f; git commit -m x',
             'own command', 'absolute path')
        # A launcher body is read where the shell is unless the program word is `trap`: an argument that is the word
        # `trap` defers nothing. A delete is read in a script the command writes and runs, as its writes are.
        bash('allow a cmd body whose argument is the word trap', 0, 'cmd /c git add trap')
        bash('allow a watch body whose argument is the word trap', 0, 'watch git add trap')
        bash('deny a cmd body git write after cd into main', 2, 'cd %s && cmd /c git add x' % M)
        bash('deny a trap action git write from an unfixed place', 2, "cd %s; trap 'git add x' EXIT" % M)
        bash('deny a delete in a heredoc-written shell script the command runs', 2,
             "cat > s.sh <<'EOF'\npython3 -c 'import os; os.remove(\"%s/a.py\")'\nEOF\nbash s.sh" % M)
        bash('deny a delete in a heredoc-written python script the command runs', 2,
             "cat > s.py <<'EOF'\nimport os\nos.remove(\"%s/a.py\")\nEOF\npython3 s.py" % M)
        bash('allow a delete in a heredoc-written shell script of the workdir', 0,
             "cat > s.sh <<'EOF'\npython3 -c 'import os; os.remove(\"%s/a.py\")'\nEOF\nbash s.sh" % W)
        bash('deny a write after a trap that may move the shell', 2, "trap 'cd %s' DEBUG; echo x > a.py" % M)
        bash('deny a write after shopt cdable_vars may move the shell', 2,
             'shopt -s cdable_vars; cd %s; echo x > a.py' % M)
        bash('allow a quoted mention of a main redirect', 0, 'echo "x > %s/a.py"' % M)
        bash('allow a heredoc body mentioning a main redirect', 0, "cat > %s/n.txt <<'EOF'\necho x > %s/a.py\nEOF" % (W, M))
        bash('allow a python read of main', 0, "python3 -c \"print(open('%s/a.py').read())\"" % M)
        bash('allow a python write to the workdir', 0, "python3 -c \"open('%s/a.py','w').write('x')\"" % W)
        bash('allow python reads of two main literals beside a workdir write', 0,
             "python3 -c \"print(open('%s/a.py').read()); print(open('%s/b.py').read()); open('%s/o.txt','w').write('x')\"" % (M, M, W))
        bash('deny python open of a name bound to a main literal', 2,
             "python3 -c \"P = '%s/a.py'; open(P, 'w').write('x')\"" % M)
        bash('deny python write_text on a Path bound to a main literal', 2,
             "python3 -c \"from pathlib import Path; p = Path('%s/a.py'); p.write_text('x')\"" % M)
        bash('deny python Path open for write into main', 2,
             "python3 -c \"from pathlib import Path; Path('%s/a.py').open('w').write('x')\"" % M)
        bash('deny python Path unlink of a main file', 2,
             "python3 -c \"from pathlib import Path; Path('%s/a.py').unlink()\"" % M)
        bash('allow python read of a name bound to a main literal', 0,
             "python3 -c \"P = '%s/a.py'; print(open(P).read())\"" % M)
        bash('allow python shutil.copy from main into the workdir', 0,
             "python3 -c \"import shutil; shutil.copy('%s/a.py','%s/b.py')\"" % (M, W))
        bash('deny a write through the second binding of a ; chain', 2,
             "python3 -c \"import os; A = '%s/x.py'; B = '%s/a.py'; open(B, 'w').write('x')\"" % (W, M))
        bash('allow a write through the workdir binding of a ; chain', 0,
             "python3 -c \"import os; A = '%s/x.py'; B = '%s/a.py'; open(A, 'w').write('x')\"" % (W, M))
        bash('deny python os.remove of a name bound to a main literal', 2,
             "python3 -c \"import os; P = '%s/a.py'; os.remove(P)\"" % M)
        bash('deny python Path rename of a main source', 2,
             "python3 -c \"from pathlib import Path; Path('%s/a.py').rename('%s/b.py')\"" % (M, W))
        bash('deny python os.rmdir of a main path', 2, "python3 -c \"import os; os.rmdir('%s/d')\"" % M)
        bash('deny python Path rmdir of a bound main path', 2,
             "python3 -c \"from pathlib import Path; p = Path('%s/d'); p.rmdir()\"" % M)
        bash('allow python os.remove inside the workdir', 0, "python3 -c \"import os; os.remove('%s/a.py')\"" % W)
        bash('allow python os.remove of a workdir name beside a main binding', 0,
             "python3 -c \"import os; Q = '%s/a.py'; P = '%s/a.py'; os.remove(P)\"" % (M, W))
        bash('allow python read of a bound main path beside a delete in the workdir', 0,
             "python3 -c \"import os; P = '%s/a.py'; print(open(P).read()); os.remove('%s/b.py')\"" % (M, W))
        rc, err = run_bash(main_root, main_root, spill, 'echo x > %s/a.py' % M)
        ck('allow a Bash write in a main-checkout job', rc == 0, (rc, err))

        deck = main_root / '.claude' / 'scratch' / 'deck'
        brief = outside / 'brief.md'
        brief.write_text('# t\n\n```task\n%s\n```\n' % json.dumps(
            {'check': ['true'], 'writeSet': [W + '/**', deck.as_posix() + '/**', M + '/notes/one.txt']}),
            encoding='utf-8')
        bare = outside / 'bare.md'
        bare.write_text('# no task block\n', encoding='utf-8')

        def declared(name, want, tool, path, prompt=brief):
            rc, err = run(work, main_root, spill, tool, path, prompt=prompt)
            ck(name, rc == want, (rc, err))

        declared('allow a Write under a declared writeSet glob', 0, 'Write', deck / 'pieces.jsonl')
        declared('allow an Edit of a declared writeSet file', 0, 'Edit', main_root / 'notes' / 'one.txt')
        declared('deny a main file the writeSet does not name', 2, 'Write', main_root / 'notes' / 'two.txt')
        declared('deny a prefix-sibling of a declared dir', 2, 'Write', main_root / '.claude' / 'scratch' / 'deck2' / 'a')
        declared('deny with a brief that declares no writeSet', 2, 'Write', deck / 'pieces.jsonl', prompt=bare)
        declared('deny with an unreadable brief', 2, 'Write', deck / 'pieces.jsonl', prompt=outside / 'gone.md')
        rc, err = run_bash(*a, 'cp a.jsonl %s/pieces.jsonl' % deck.as_posix(), prompt=brief)
        ck('allow a Bash cp into a declared writeSet dir', rc == 0, (rc, err))
        rc, err = run_bash(*a, 'cp a.jsonl %s/b.jsonl' % M, prompt=brief)
        ck('deny a Bash cp to an undeclared main path with a brief', rc == 2, (rc, err))

        # The child cannot widen its own writeSet: the brief the guard re-reads is never a path it may write,
        # wherever the dispatcher put it (the spill dir, the workdir, outside the checkout, a declared dir).
        in_spill = spill / 'job_prompt.md'
        in_work = work / 'brief.md'
        in_declared = deck / 'brief.md'
        for place in (in_spill, in_work, in_declared):
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text(brief.read_text(encoding='utf-8'), encoding='utf-8')
        for label, place in (('the spill dir', in_spill), ('the workdir', in_work), ('a declared dir', in_declared),
                             ('a folder outside the checkout', brief)):
            declared('deny a Write of the brief in ' + label, 2, 'Write', place, prompt=place)
            declared('deny an Edit of the brief in ' + label, 2, 'Edit', place, prompt=place)
            rc, err = run_bash(*a, 'echo x >> %s' % place.as_posix(), prompt=place)
            ck('deny a Bash append to the brief in ' + label, rc == 2, (rc, err))
            rc, err = run_bash(*a, 'cat %s' % place.as_posix(), prompt=place)
            ck('allow a Bash read of the brief in ' + label, rc == 0, (rc, err))
        declared('allow a report beside the brief in the spill dir', 0, 'Write', spill / 'job.md', prompt=in_spill)
        declared('allow a workdir file beside the brief', 0, 'Write', work / 'a.py', prompt=in_work)
        declared('deny the brief named by a path that climbs out of its folder', 2, 'Write',
                 spill / 'sub' / '..' / 'job_prompt.md', prompt=in_spill)

        # A job's declared return path (its jobs-file `outFile`, handed on argv) is writable by that job.
        returns = main_root / 'returns'
        returns.mkdir()
        ret = returns / 'job.return.md'
        rc, err = run(work, main_root, spill, 'Write', ret, prompt=bare, writes=[ret.as_posix()])
        ck('allow a Write to a job-declared return path', rc == 0, (rc, err))
        rc, err = run(work, main_root, spill, 'Write', ret, prompt=bare)
        ck('deny the same return path when the job declares none', rc == 2, (rc, err))
        rc, err = run_bash(*a, 'echo x > %s' % ret.as_posix(), prompt=bare, writes=[ret.as_posix()])
        ck('allow a Bash write to a job-declared return path', rc == 0, (rc, err))
        rc, err = run(work, main_root, spill, 'Write', returns / 'other.md', prompt=bare, writes=[ret.as_posix()])
        ck('deny a main path beside the declared return path', rc == 2, (rc, err))

        # The justified operations the floor guard sits in front of: a merge in a fresh worktree, the commit closing
        # a merge, and a commit in a fresh clone lacking the gitignored inputs (`_must_allow_cases`).
        from _must_allow_cases import must_allow_cases
        allow_cases, cleanup = must_allow_cases("sidecar_workdir_guard.py")
        try:
            for label, payload, case_cwd, _want in allow_cases:
                parent = Path(case_cwd).parent.as_posix()
                rc, err = run_bash(case_cwd, parent, '', payload["tool_input"]["command"], cwd=case_cwd)
                ck('must-allow: ' + label, rc == 0, (rc, err))
        finally:
            cleanup()

        with tempfile.TemporaryDirectory() as m2_tmp:
            repo, wt, spill_dir = _m2_conflict_worktree(m2_tmp)
            rc, err = run_bash(wt, repo, spill_dir, 'git merge --continue', cwd=wt)
            ck("must-allow M2: `git merge --continue` after a conflict resolved to one parent's side -> allow",
               rc == 0, (rc, err))

        with tempfile.TemporaryDirectory() as alias_tmp:
            alias_repo, alias_wt = Path(alias_tmp, 'repo'), Path(alias_tmp, 'wt')
            alias_spill = Path(alias_tmp, 'spill')
            alias_repo.mkdir()
            alias_spill.mkdir()
            git_ = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false']
            subprocess.run(git_ + ['init', '-q', '-b', 'trunk', str(alias_repo)], check=True)
            subprocess.run(git_ + ['-C', str(alias_repo), 'config', 'alias.ci', 'commit'], check=True)
            subprocess.run(git_ + ['-C', str(alias_repo), 'config', 'alias.st', 'status -s'], check=True)
            (alias_repo / 'a.txt').write_text('a\n', encoding='utf-8')
            subprocess.run(git_ + ['-C', str(alias_repo), 'add', 'a.txt'], check=True)
            subprocess.run(git_ + ['-C', str(alias_repo), 'commit', '-q', '-m', 'init'], check=True)
            subprocess.run(git_ + ['-C', str(alias_repo), 'worktree', 'add', '-q', '-b', 'w', str(alias_wt)],
                           check=True)
            A = alias_repo.as_posix()
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'cd %s && git ci -m x' % A, cwd=alias_wt)
            ck('deny a git alias write with no -C after cd into main', rc == 2, (rc, err))
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'git ci -m x', cwd=alias_wt)
            ck('allow a git alias write with no -C in the workdir', rc == 0, (rc, err))
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'cd %s && git st -s' % A, cwd=alias_wt)
            ck('allow a git alias read with no -C after cd into main', rc == 0, (rc, err))
            # From a directory the text does not fix the alias file is unreadable: a subcommand that is no builtin may
            # be a write, so it is denied, while a builtin read there keeps its answer.
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'cd "$D"; git ci -m x', cwd=alias_wt)
            ck('deny a git alias that cannot be read after a cd this guard cannot resolve', rc == 2, (rc, err))
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'cd "$D"; git status -s', cwd=alias_wt)
            ck('allow a builtin git read after a cd this guard cannot resolve', rc == 0, (rc, err))
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'env -C %s git ci -m x' % A, cwd=alias_wt)
            ck('deny a git alias write through an env -C into main', rc == 2, (rc, err))
            rc, err = run_bash(alias_wt, alias_repo, alias_spill, 'env -C %s git st -s' % A, cwd=alias_wt)
            ck('allow a git alias read through an env -C into main', rc == 0, (rc, err))
            rc, err = run_bash(alias_wt, alias_repo, alias_spill,
                               'cd %s && git -c alias.zz=commit zz -m x' % A, cwd=alias_wt)
            ck('deny a command-line alias write with no -C after cd into main', rc == 2, (rc, err))

    with tempfile.TemporaryDirectory() as tmp:
        repo, linked = Path(tmp, 'repo'), Path(tmp, 'linked')
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run(git + ['init', '-q', str(repo)], check=True)
        subprocess.run(git + ['-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'init'], check=True)
        subprocess.run(git + ['-C', str(repo), 'worktree', 'add', '-q', '-b', 'w', str(linked)], check=True)
        env = dict(os.environ, CLAUDE_DIR=CLAUDE.as_posix(), SC_WORKDIR=str(linked), SC_RECORD='', SC_PROGRESS='',
                   PLANT_ROOT=bare_root(tmp))
        r = subprocess.run([bash_exe(), '-c', MERGE], capture_output=True, text=True, encoding='utf-8', env=env, timeout=60, cwd=str(linked))
    try:
        rows = [e for e in json.loads(r.stdout)['hooks']['PreToolUse']
                if any('sidecar_workdir_guard.py' in h['command'] for h in e['hooks'])]
    except Exception as ex:
        rows = []
        r.stderr += repr(ex)
    ck('merge registers the guard once', len(rows) == 1, (r.stdout[:300], r.stderr[:200]))
    if rows:
        m = rows[0]['matcher']
        ck('matcher covers Write, Edit, NotebookEdit, Bash only',
           all(re.fullmatch(m, t) for t in ('Write', 'Edit', 'NotebookEdit', 'Bash')) and not re.fullmatch(m, 'Read'), m)

    with tempfile.TemporaryDirectory() as tmp:
        repo, linked = Path(tmp, 'my repo'), Path(tmp, 'my linked')
        subprocess.run(git + ['init', '-q', str(repo)], check=True)
        subprocess.run(git + ['-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'init'], check=True)
        subprocess.run(git + ['-C', str(repo), 'worktree', 'add', '-q', '-b', 'w', str(linked)], check=True)
        brief = Path(tmp, 'the brief.md')
        brief.write_text('# b\n', encoding='utf-8')
        env = dict(os.environ, CLAUDE_DIR=CLAUDE.as_posix(), SC_WORKDIR=str(linked), SC_RECORD='', SC_PROGRESS='',
                   PLANT_ROOT=bare_root(tmp), PLANT_PROMPT=str(brief),
                   SC_JOB_WRITES=json.dumps([str(Path(tmp, 'returns', 'job.return.md'))]))
        r = subprocess.run([bash_exe(), '-c', MERGE], capture_output=True, text=True, encoding='utf-8', env=env, timeout=60, cwd=str(linked))
    try:
        commands =[h['command'] for e in json.loads(r.stdout)['hooks']['PreToolUse'] for h in e['hooks']
                    if 'sidecar_workdir_guard.py' in h['command']]
    except Exception as ex:
        commands = []
        r.stderr += repr(ex)
    ck('merge arms the guard for a checkout path with a space',
       len(commands) == 1 and repo.as_posix() in commands[0].replace(chr(92), '/'), (commands, r.stderr[:200]))
    ck('merge hands the guard the job brief, whose writeSet it allows',
       len(commands) == 1 and brief.as_posix() in commands[0].replace(chr(92), '/'), (commands, r.stderr[:200]))
    ck("merge hands the guard the job's declared writes",
       len(commands) == 1 and 'job.return.md' in commands[0], (commands, r.stderr[:200]))
    if len(commands) == 1:
        hooks = [h for e in json.loads(r.stdout)['hooks']['PreToolUse'] for h in e['hooks']
                 if 'sidecar_workdir_guard.py' in h['command']]
        faults(commands[0], hooks[0].get('timeout'), repo, linked)


def armed(command, script, payload, hold=False):
    """The exit code of the armed hook `command` with `script` in the guard's place, run as the client runs it. `hold`
    keeps stdin open, so the run ends only by the guard's own bound."""
    command, swapped = re.subn(r'python3 \S*sidecar_workdir_guard\.py',
                               lambda _: 'python3 ' + shlex.quote(Path(script).as_posix()), command)
    assert swapped == 1, command
    p = subprocess.Popen([bash_exe(), '-c', command], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    if not hold:
        p.communicate(json.dumps(payload).encode(), timeout=60)
        return p.returncode
    try:
        return p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        return 'still running'
    finally:
        p.stdin.close()
        p.wait(timeout=60)


def faults(command, client_timeout, repo, linked):
    def write(path):
        return {'tool_name': 'Write', 'cwd': str(CLAUDE), 'tool_input': {'file_path': str(path), 'content': 'x'}}

    deadline = re.search(r'^DEADLINE_S = (\d+)', GUARD.read_text(encoding='utf-8'), re.M)
    ck("the client's timeout outlasts the guard's own deadline",
       bool(deadline) and isinstance(client_timeout, int) and client_timeout > int(deadline.group(1)),
       (client_timeout, deadline and deadline.group(1)))
    ck('armed command allows a workdir write', armed(command, GUARD, write(linked / 'a.py')) == 0)
    ck('armed command denies a main write', armed(command, GUARD, write(repo / 'a.py')) == 2)
    with tempfile.TemporaryDirectory() as tmp:
        dead = Path(tmp, 'dead.py')
        dead.write_text('raise SystemExit(66)\n', encoding='utf-8')
        rc = armed(command, dead, write(linked / 'a.py'))
        ck('armed command denies when the guard does not run', rc == 2, rc)
        broken = Path(tmp, 'broken.py')
        broken.write_text('def (\n', encoding='utf-8')
        rc = armed(command, broken, write(linked / 'a.py'))
        ck('armed command denies when the guard does not parse', rc == 2, rc)
        slow = Path(tmp, 'slow.py')
        slow.write_text('import sys\nsys.path.insert(0, %r)\nimport sidecar_workdir_guard as guard\n'
                        'guard.DEADLINE_S = 0.5\nsys.exit(guard.run())\n' % str(CLAUDE / 'hooks'), encoding='utf-8')
        rc = armed(command, slow, None, hold=True)
        ck('armed command denies a run that outlasts the deadline', rc == 2, rc)


main()
print('FAIL: %s' % FAILS if FAILS else 'ok')
sys.exit(1 if FAILS else 0)
