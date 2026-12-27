#!/usr/bin/env python3
"""Report a land's outcome: wait for a pushed commit's land run, or for the main check that covers a landed sha.

  python3 .claude/tools/land_watch.py watch --branch land/<name> --sha <commit> [--timeout-min 240]
  python3 .claude/tools/land_watch.py main-check --sha <landed sha> [--timeout-min 110]

`watch` waits for the land run of one pushed commit and prints one terminal line: `LANDED <sha>` (the `landed=` sha when the runner rebased, else the pushed one),
`RED <stage line>`, `CANCELLED run <id>` (cancelled on purpose), `LOST run <id> attempt <n>` (a job ended with no step run, or its checkout failed, and its log carries no LAND_RESULT line: the land script never judged the commit; nothing re-runs it, so the session lands again) or `UNREAD run <id>` (its log cannot be read or has no LAND_RESULT line, for a green run after LOG_WAIT_MIN minutes of re-reads, since GitHub publishes a log a while after its run completes: exit 2, never LANDED from the pushed sha); at `--timeout-min` it prints `TIMEOUT` and exits 2. When the branch has runs but none for `--sha`, it prints `NO RUN matches <sha> among <runs seen>` once and, if that holds for NO_MATCH_MIN minutes, prints it again and exits 2; a branch with no runs at all keeps waiting. After LANDED it moves the shared checkout onto the new `origin/<default>` when that loses nothing, then prints `MAIN CHECK PENDING <sha>` where the project declares a main check, since a land only merges.

`main-check` waits for the main check that covers a landed sha (`main_check.json` on the state branch: `checkedTo`
contains the sha; only a finished run moves it, and a no-verdict run never does) and prints one terminal line:
`NOT LANDED <sha>` (exit 2) when origin's main does not hold the sha, as when a land rebased it and the pushed sha was passed, else `MAIN CHECK green` when no open row names the sha's `Claude-Session` trailer (exit 0) or `MAIN CHECK red` naming this
session's open rows (exit 1), or `MAIN CHECK unattributed` when the sha carries no trailer and rows are open (exit 1), each followed by the count of other open rows and the `python3 .claude/scripts/main_check.py --rows`
command that lists them (no `--session`), then `main_check.next_steps` for this session's own open rows;
or `TIMEOUT` (exit 2). A run still live leaves the rows the last finished one wrote, so its
own `run` fields are never read. Its default timeout sits under one background call's ceiling; a check that outlasts it is waited for by
starting the stage again. GitHub reports a red main check as a successful run, so the state branch holds the verdict.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hooks'))
from _git_run import run as git_run  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adaptation  # noqa: E402

WORKFLOW = 'land.yml'
LAND_STEP = 'Land'
NO_MATCH_MIN = 5
LOG_WAIT_MIN = 5


def gh(*args):
    out = subprocess.run(['gh', *args], capture_output=True, text=True, encoding='utf-8', stdin=subprocess.DEVNULL)
    return out.returncode, out.stdout, out.stderr


def classify(jobs):
    """'judged' when the land script judged the commit, 'pending' while a job still runs, else 'lost'.

    GitHub can report a run completed while its job still reads in_progress with no steps; that job is not lost."""
    for job in jobs:
        steps = {s.get('name'): s.get('conclusion') for s in job.get('steps') or []}
        if steps.get(LAND_STEP) in ('success', 'failure'):
            return 'judged'
    if any(job.get('status', 'completed') != 'completed' for job in jobs):
        return 'pending'
    return 'lost'


def attempt_jobs(run, attempt, tries=3):
    """The attempt's job records; a failed read (GitHub answers 5xx under load) is retried before it raises."""
    for n in range(1, tries + 1):
        rc, out, err = gh('api', 'repos/{owner}/{repo}/actions/runs/%s/attempts/%s/jobs' % (run, attempt))
        if not rc:
            return json.loads(out).get('jobs') or []
        if n < tries:
            time.sleep(10)
    raise RuntimeError('cannot read jobs of run %s attempt %s: %s' % (run, attempt, err.strip()))


def settle(run, attempt, state):
    """A `lost` read confirmed against that attempt's log before the watch calls it lost: GitHub can leave the land step's
    conclusion unrecorded on a run land_run.ps1 judged, but the judgement always prints a LAND_RESULT line.
    An unreadable log is `unread`: the watch ends rather than call a run lost on a guess."""
    if state != 'lost':
        return state
    rc, out, _ = gh('run', 'view', str(run), '--attempt', str(attempt), '--log')
    if rc:
        return 'unread'
    return 'judged' if 'LAND_RESULT=' in out else 'lost'


def land_line(run):
    """The last LAND_RESULT payload of a run's log; None when the log cannot be read or has no verdict line."""
    rc, out, _ = gh('run', 'view', str(run), '--log')
    lines = [l for l in out.splitlines() if 'LAND_RESULT=' in l] if rc == 0 else []
    return lines[-1].split('LAND_RESULT=', 1)[1] if lines else None


def unread_line(run):
    return 'UNREAD run %s: its log has no readable LAND_RESULT line' % run


def landed_of(result, sha):
    """The sha a green land put on main: its `landed=` field when the runner rebased, else the pushed commit."""
    m = re.search(r'\blanded=([0-9a-f]{40})', result)
    return m.group(1) if m else sha


def no_run_line(sha, seen):
    return 'NO RUN matches %s among %s' % (sha, ', '.join(sorted({r['headSha'] + ' (run %s)' % r['databaseId'] for r in seen})))


def git(path, *args):
    out = git_run(args, cwd=str(path), timeout=120, env={'GIT_TERMINAL_PROMPT': '0'})
    return (out.returncode, out.text.strip(), ' '.join(out.err_text.split()))


def stay_reason(path, default):
    """Why the checkout is not moved, or '' when nothing in it can be lost by moving it."""
    for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply'):
        rc, p, _ = git(path, 'rev-parse', '--git-path', name)
        if rc == 0 and os.path.exists(os.path.join(path, p)):
            return 'a %s is in progress' % name
    branch = git(path, 'symbolic-ref', '-q', '--short', 'HEAD')[1]
    if branch != default:
        return 'on %s, not %s' % (branch or 'a detached HEAD', default)
    if git(path, 'diff', '--cached', '--quiet')[0]:
        return 'the index has staged changes (a peer may be mid-commit)'
    return ''


def catch_up(path=None):
    """Move the shared checkout onto origin/<default> after a land, when that loses nothing; return a status line.

    Behind with no local commits: `merge --ff-only`. Diverged with every local commit already upstream by patch
    (`git cherry` prints only `-`, and no local merge commit): `reset --keep`. Any other local commit: a merge of
    origin/<default>, when it has no conflict, because a checkout that stays put runs an older harness with each land.
    Git refuses a move when an uncommitted file would be overwritten; the refusal is reported, never forced. A checkout
    whose merge conflicts, off the default branch, mid-merge/rebase/cherry-pick/revert or holding a staged index stays
    put."""
    path = path or primary_checkout()
    ref = git(path, 'symbolic-ref', '-q', '--short', 'refs/remotes/origin/HEAD')[1]
    default = ref.split('/', 1)[1] if ref else 'main'
    up = 'origin/' + default
    why = stay_reason(path, default)
    if not why:
        rc, _, err = git(path, 'fetch', '-q', 'origin', default)
        why = 'fetch failed: ' + err if rc else ''
    if why:
        return 'CATCH-UP not moved: ' + why
    behind, ahead = (int(n) for n in git(path, 'rev-list', '--left-right', '--count', up + '...HEAD')[1].split())
    if not behind:
        return 'CATCH-UP none: %s is current' % default
    if ahead:
        if git(path, 'rev-list', '--merges', '--count', up + '..HEAD')[1] != '0' or \
                any(l.startswith('+') for l in git(path, 'cherry', up, 'HEAD')[1].splitlines()):
            clash = git(path, 'merge-tree', '--write-tree', '--name-only', '--no-messages', 'HEAD', up)
            if clash[0]:
                return ('CATCH-UP not moved: %s behind, and its %s local commit(s) conflict with %s in %s. Merge it in '
                        'a worktree and land that.' % (behind, ahead, up, ', '.join(clash[1].splitlines()[1:]) or clash[2]))
            move = git(path, 'merge', '-q', '--no-edit', up)
            if move[0] and not git(path, 'rev-parse', '-q', '--verify', 'MERGE_HEAD')[0]:
                git(path, 'merge', '--abort')
        else:
            move = git(path, 'reset', '--keep', up)
    else:
        move = git(path, 'merge', '--ff-only', up)
    if move[0]:
        return 'CATCH-UP not moved: git refused: ' + move[2]
    line = 'CATCH-UP moved %s to %s (%s behind)' % (default, git(path, 'rev-parse', '--short', 'HEAD')[1], behind)
    subs = sync_submodules(path)
    return line + '\n' + subs if subs else line


def sync_submodules(path):
    """Fast-forward each clean submodule checkout on master to the pointer the checkout now records; one line per submodule left, '' when there is nothing to move."""
    lines = []
    for entry in git(path, 'ls-tree', '-r', 'HEAD')[1].splitlines():
        meta, _, name = entry.partition('\t')
        mode, _, rest = meta.partition(' ')
        if mode != '160000':
            continue
        pin = rest.split()[1]
        line = sync_submodule(path, name, pin)
        if line:
            lines.append(line)
    return '\n'.join(lines)


def sync_submodule(path, name, pin):
    sub = os.path.join(path, name)
    if not os.path.exists(os.path.join(sub, '.git')):
        return ''
    here = git(sub, 'rev-parse', 'HEAD')[1]
    branch = git(sub, 'symbolic-ref', '-q', '--short', 'HEAD')[1]
    if here == pin:
        return ''
    if git(sub, 'status', '--porcelain')[1]:
        return '%s left: dirty' % name
    if branch != 'master':
        return '%s left: on %s, not master' % (name, branch or 'a detached HEAD')
    if git(sub, 'merge-base', '--is-ancestor', here, pin)[0]:
        return '%s left: its HEAD is not an ancestor of the pointer %s (or the commit is not fetched)' % (name, pin[:8])
    move = git(sub, 'merge', '--ff-only', pin)
    return '%s moved to %s' % (name, pin[:8]) if not move[0] else '%s left: git refused: %s' % (name, move[2])


def primary_checkout():
    """The primary checkout's path: the first entry `git worktree list` prints."""
    return git('.', 'worktree', 'list', '--porcelain')[1].splitlines()[0][len('worktree '):]


def main_check_owed(sha, claude_dir=None):
    """The line naming the check a land still owes, or None in a project that declares no main check: a land merges the
    commit, and the main check is what tests it."""
    if not adaptation.get(claude_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'main_check'):
        return None
    return ('MAIN CHECK PENDING %s: merged, not yet proven; its verdict: python3 .claude/tools/land_watch.py '
            'main-check --sha %s' % (sha[:12], sha))


def watch(branch, sha, timeout_min, no_match_min=NO_MATCH_MIN):
    deadline = time.time() + timeout_min * 60
    last = None
    unmatched_since = None
    log_wait_until = None
    while time.time() < deadline:
        rc, out, _ = gh('run', 'list', '--workflow', WORKFLOW, '--branch', branch, '-L', '20',
                        '--json', 'databaseId,headSha,status,conclusion,attempt')
        # GitHub reports the full sha; --sha may be the abbreviated one a push line or `git log --oneline` prints.
        seen = json.loads(out) if rc == 0 else []
        runs = [r for r in seen if r['headSha'].startswith(sha.lower())]
        if seen and not runs:
            if unmatched_since is None:
                unmatched_since = time.time()
                print(no_run_line(sha, seen), flush=True)
            elif time.time() - unmatched_since >= no_match_min * 60:
                print(no_run_line(sha, seen))
                return 2
        else:
            unmatched_since = None
        if runs:
            r = max(runs, key=lambda r: r['databaseId'])
            sha = r['headSha']
            state = (r['databaseId'], r['attempt'], r['status'])
            if state != last:
                print('RUN %s attempt %s %s' % state, flush=True)
                last = state
            if r['status'] == 'completed':
                if r['conclusion'] == 'success':
                    result = land_line(r['databaseId'])
                    if result is None:
                        # GitHub publishes a run's log a while after the run completes, so an empty read waits for it.
                        log_wait_until = log_wait_until or time.time() + LOG_WAIT_MIN * 60
                        if time.time() < min(log_wait_until, deadline):
                            time.sleep(30)
                            continue
                        print(unread_line(r['databaseId']))
                        return 2
                    print('LANDED %s' % landed_of(result, sha))
                    try:
                        print(catch_up())
                    except Exception as err:
                        print('CATCH-UP not moved: %s' % err)
                    pending = main_check_owed(landed_of(result, sha))
                    if pending:
                        print(pending)
                    return 0
                if r['conclusion'] == 'cancelled':
                    print('CANCELLED run %s' % r['databaseId'])
                    return 1
                try:
                    state = settle(r['databaseId'], r['attempt'],
                                   classify(attempt_jobs(r['databaseId'], r['attempt'])))
                except RuntimeError as err:
                    print('UNREAD %s; polling again' % err, flush=True)
                    state = 'pending'
                if state == 'judged':
                    result = land_line(r['databaseId'])
                    print('RED %s' % result if result is not None else unread_line(r['databaseId']))
                    return 1 if result is not None else 2
                if state == 'unread':
                    print(unread_line(r['databaseId']))
                    return 2
                if state == 'pending':
                    time.sleep(60)
                    continue
                print('LOST run %s attempt %s' % (r['databaseId'], r['attempt']))
                return 1
        time.sleep(60)
    print('TIMEOUT no terminal land run for %s after %s min' % (sha, timeout_min))
    return 2


def main_check_verdict(sha, doc, contains, session, main=None):
    """(line, exit code) once a finished main check covers `sha`, or once `main` (origin's default branch tip) is known
    not to hold it, else None. `contains(sha, tip)` answers whether `tip` holds `sha`; `session` is the landing session's
    Claude-Session value."""
    checked = (doc or {}).get('checkedTo')
    if not checked or not contains(sha, checked):
        if main and not contains(sha, main):
            return ('NOT LANDED %s: origin\'s main does not hold it, so no main check will cover it; a land that rebased '
                    'gave it a new sha: pass the sha `watch` printed after LANDED' % sha[:12]), 2
        return None
    open_rows = [row for row in doc.get('rows', []) if row.get('clearedAt') is None]
    names_session = _main_check().names_session
    mine_rows = [row for row in open_rows if names_session(row, session)]
    mine = sorted({row['name'] for row in mine_rows})
    unattributed = bool(open_rows) and not session
    # A row naming no session (a baseline lane's, a gate row no commit claims) or another one reaches no landing
    # session through its own verdict: the verdict counts them and points at `main_check.py --rows`, which lists
    # every open row; `change_control` §A red on main says who fixes it.
    others = [row for row in open_rows if row not in mine_rows]
    if mine:
        head = ('MAIN CHECK red %s: %d proof(s) with open rows name this session: %s; list them: python3 '
                '.claude/scripts/main_check.py --rows --session %s.' % (checked[:12], len(mine), ', '.join(mine), session))
    elif unattributed:
        head = ('MAIN CHECK unattributed %s: %s names no session, so no open row can be matched to it; look for '
                'this land\'s own among the open rows.' % (checked[:12], sha[:12]))
    else:
        head = 'MAIN CHECK green %s: no open row names this session' % checked[:12]
    lines = [head]
    if others:
        lines.append('%d other open row(s) on main, which `change_control` §A red on main gives to any session working '
                     'in their area; list them: python3 .claude/scripts/main_check.py --rows.' % len(others))
    lines += _main_check().next_steps(mine_rows)
    return '\n'.join(lines), 1 if mine or unattributed else 0


def _main_check():
    """The `scripts/main_check.py` module, which owns the main check's state and its red's next step."""
    scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import main_check as mc
    return mc


def main_check(sha, timeout_min):
    mc = _main_check()
    repo = mc.repo_root(None)
    session = mc.session_of(repo, sha)
    contains = lambda a, b: mc.git_try(repo, 'merge-base', '--is-ancestor', a, b).returncode == 0
    deadline = time.time() + timeout_min * 60
    while time.time() < deadline:
        try:
            _, doc, main = mc.load_state(repo, with_main=True)
        except Exception as err:
            print('UNREAD main-check state: %s; polling again' % err, flush=True)
            doc, main = None, None
        verdict = main_check_verdict(sha, doc, contains, session, main)
        if verdict:
            print(verdict[0])
            return verdict[1]
        time.sleep(60)
    print('TIMEOUT no finished main check covers %s after %s min' % (sha, timeout_min))
    return 2


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    w = sub.add_parser('watch')
    w.add_argument('--branch', required=True)
    w.add_argument('--sha', required=True)
    w.add_argument('--timeout-min', type=int, default=240)
    m = sub.add_parser('main-check')
    m.add_argument('--sha', required=True)
    m.add_argument('--timeout-min', type=int, default=110)
    a = p.parse_args(argv)
    if a.cmd == 'main-check':
        return main_check(a.sha, a.timeout_min)
    return watch(a.branch, a.sha, a.timeout_min)


if __name__ == '__main__':
    sys.exit(main())
