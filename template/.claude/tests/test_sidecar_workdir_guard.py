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
